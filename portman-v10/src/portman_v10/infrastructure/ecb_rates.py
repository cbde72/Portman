"""Lesender Abgleich belegter Wechselkurse mit EZB-Referenzwerten."""

from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from io import StringIO
from threading import RLock
from time import monotonic, sleep
from typing import Callable, Literal
from urllib.error import URLError
from urllib.parse import urlencode
from http.client import HTTPException
from urllib.request import Request, urlopen


ECB_DATA_URL = "https://data-api.ecb.europa.eu/service/data/EXR/"
# Optional: lokale Kurs-API mit gespiegelten EZB-Referenzkursen (``…/api/v1``, Endpunkt ``fx``). Sie wird zuerst
# gefragt; liefert sie nichts oder fällt aus, gilt weiter der EZB-Datendienst.
FX_API_URL_ENV = "PORTMAN_V10_FX_API_URL"
ECB_REFERENCE_THRESHOLD_PERCENT = Decimal("2")
# Wochenenden und TARGET-Feiertage: letzter Referenzkurs bis zu dieser Zahl von Tagen vor dem Stichtag.
ECB_REFERENCE_LOOKBACK_DAYS = 7


@dataclass(frozen=True, slots=True)
class EcbRateCheck:
    status: Literal["within_tolerance", "deviation", "unavailable"]


class EcbReferenceRateCache:
    """Hält Tageskurse nur im Prozess; ein Ausfall ändert keine Importdaten."""

    def __init__(self, timeout_seconds: float = 6.0, cache_seconds: float = 21600.0,
                 opener: Callable = urlopen, pause: Callable[[float], None] = sleep, api_url: str | None = None):
        if timeout_seconds <= 0 or cache_seconds <= 0:
            raise ValueError("Zeitlimits müssen positiv sein")
        self._timeout_seconds = timeout_seconds
        self._cache_seconds = cache_seconds
        self._opener = opener
        self._pause = pause
        configured = api_url if api_url is not None else os.environ.get(FX_API_URL_ENV, "")
        self._api_url = configured.strip().rstrip("/") or None
        self._cache: dict[tuple[date, str], tuple[Decimal | None, float]] = {}
        self._latest_cache: dict[tuple[date, str], tuple[tuple[Decimal, date] | None, float]] = {}
        self._lock = RLock()

    def compare(self, base_currency: str, quote_currency: str, rate_date: date,
                printed_rate: Decimal) -> EcbRateCheck:
        base, quote = base_currency.strip().upper(), quote_currency.strip().upper()
        if (len(base) != 3 or not base.isalpha() or len(quote) != 3 or not quote.isalpha()
                or base == quote or not printed_rate.is_finite() or printed_rate <= 0):
            return EcbRateCheck("unavailable")

        euro_rates = self._get_euro_rates(rate_date, {base, quote} - {"EUR"})
        if euro_rates is None:
            return EcbRateCheck("unavailable")
        base_per_eur = Decimal(1) if base == "EUR" else euro_rates.get(base)
        quote_per_eur = Decimal(1) if quote == "EUR" else euro_rates.get(quote)
        if base_per_eur is None or quote_per_eur is None:
            return EcbRateCheck("unavailable")

        # ECB gives quote-currency units per EUR. Cross-multiplication avoids
        # rounding a potentially recurring cross-rate before applying the limit.
        scaled_difference = abs(printed_rate * base_per_eur - quote_per_eur) * Decimal(100)
        if scaled_difference > ECB_REFERENCE_THRESHOLD_PERCENT * quote_per_eur:
            return EcbRateCheck("deviation")
        return EcbRateCheck("within_tolerance")

    def latest_reference_rate(self, quote_currency: str, on_or_before: date) -> tuple[Decimal, date] | None:
        """EZB-Referenzkurs (Einheiten ``quote_currency`` je EUR) am Stichtag oder am letzten Veröffentlichungstag davor
        (höchstens ``ECB_REFERENCE_LOOKBACK_DAYS`` Tage); ``None`` bei Ausfall, fehlender oder mehrdeutiger Notierung."""
        quote = quote_currency.strip().upper()
        if len(quote) != 3 or not quote.isalpha() or quote == "EUR":
            return None
        now = monotonic()
        with self._lock:
            entry = self._latest_cache.get((on_or_before, quote))
            if entry is not None and entry[1] > now:
                return entry[0]
        found, failed = None, True
        # Der Dienst antwortet zeitweise mit 503 oder Zeitüberschreitung: bis zu drei Versuche mit kurzer Pause, dann unbekannt.
        for attempt in range(3):
            if attempt:
                self._pause(1.0 * attempt)
            try:
                found = self._fetch_latest(quote, on_or_before)
            except (OSError, HTTPException, URLError, TimeoutError, ValueError, InvalidOperation, csv.Error):
                continue
            failed = False
            break
        with self._lock:
            self._latest_cache[(on_or_before, quote)] = (found, now + (min(self._cache_seconds, 60.0) if failed else self._cache_seconds))
        return found

    def _fetch_latest(self, quote: str, on_or_before: date) -> tuple[Decimal, date] | None:
        start = on_or_before - timedelta(days=ECB_REFERENCE_LOOKBACK_DAYS)
        from_api = self._api_observations({quote}, start, on_or_before)
        if from_api is not None:
            return self._latest_of(from_api[quote])
        query = urlencode({"startPeriod": start.isoformat(), "endPeriod": on_or_before.isoformat(), "format": "csvdata"})
        request = Request(f"{ECB_DATA_URL}D.{quote}.EUR.SP00.A?{query}",
                          headers={"Accept": "text/csv", "User-Agent": "PortmanV10/0.1"})
        with self._opener(request, timeout=2 * self._timeout_seconds) as response:
            payload = response.read().decode("utf-8-sig")
        by_day: dict[date, set[Decimal]] = {}
        for row in csv.DictReader(StringIO(payload)):
            if (row.get("CURRENCY") or "").strip().upper() != quote:
                continue
            day = date.fromisoformat((row.get("TIME_PERIOD") or "").strip())
            value = Decimal((row.get("OBS_VALUE") or "").strip())
            if start <= day <= on_or_before and value.is_finite() and value > 0:
                by_day.setdefault(day, set()).add(value)
        return self._latest_of(by_day)

    def reference_rate_series(self, quote_currency: str, start: date, end: date) -> dict[date, Decimal]:
        """EZB-Referenzkurse (``quote_currency`` je EUR) aller Veröffentlichungstage im Zeitraum, nur aus der lokalen
        Kurs-API (für den Kursverlauf). Tage mit mehrdeutigem Wert fehlen; leer bei Ausfall. Die API liefert höchstens
        5000 Zeilen je Abruf, deshalb ein Abruf je zehn Jahre (sonst endete die Reihe seit 1999 im Jahr 2018)."""
        quote = quote_currency.strip().upper()
        if len(quote) != 3 or not quote.isalpha() or quote == "EUR" or start > end:
            return {}
        found: dict[date, set[Decimal]] = {}
        while start <= end:
            until = min(end, start + timedelta(days=3650))
            observations = self._api_observations({quote}, start, until)
            if observations is None and found:
                return {}  # Ausfall mitten in der Reihe: lieber keine als eine still verkürzte
            found.update(observations[quote] if observations else {})
            start = until + timedelta(days=1)
        return {day: next(iter(values)) for day, values in found.items() if len(values) == 1}

    @staticmethod
    def _latest_of(by_day: dict[date, set[Decimal]]) -> tuple[Decimal, date] | None:
        if not by_day:
            return None
        day = max(by_day)
        values = by_day[day]
        return (next(iter(values)), day) if len(values) == 1 else None

    def _api_observations(self, currencies: set[str], start: date, end: date) -> dict[str, dict[date, set[Decimal]]] | None:
        """EZB-Referenzkurse aus der lokalen Kurs-API (Fremdwährung je EUR, Werte exakt aus dem JSON-Text).

        ``None``, wenn keine API eingerichtet ist, sie ausfällt, eine andere Quelle oder Basis meldet oder für eine
        Währung im Zeitraum keinen Kurs hat; dann fragt der Aufrufer den EZB-Datendienst."""
        if self._api_url is None:
            return None
        result: dict[str, dict[date, set[Decimal]]] = {}
        try:
            for currency in sorted(currencies):
                query = urlencode({"currency": currency, "from": start.isoformat(), "to": end.isoformat(), "limit": "5000"})
                request = Request(f"{self._api_url}/fx?{query}", headers={"Accept": "application/json", "User-Agent": "PortmanV10/0.1"})
                with self._opener(request, timeout=self._timeout_seconds) as response:
                    payload = json.loads(response.read().decode("utf-8-sig"), parse_float=Decimal, parse_int=Decimal)
                if payload.get("provider") != "ecb" or payload.get("base") != "EUR":
                    return None
                by_day: dict[date, set[Decimal]] = {}
                for row in payload.get("data") or ():
                    if str(row.get("currency") or "").strip().upper() != currency or row.get("base", "EUR") != "EUR":
                        continue
                    day = date.fromisoformat(str(row.get("date") or "").strip())
                    value = Decimal(str(row.get("rate")))
                    if start <= day <= end and value.is_finite() and value > 0:
                        by_day.setdefault(day, set()).add(value)
                if not by_day:
                    return None
                result[currency] = by_day
        except (OSError, HTTPException, URLError, TimeoutError, ValueError, TypeError, AttributeError, InvalidOperation):
            return None
        return result

    def _get_euro_rates(self, rate_date: date, currencies: set[str]) -> dict[str, Decimal] | None:
        if not currencies:
            return {}
        now = monotonic()
        missing = set()
        cached: dict[str, Decimal | None] = {}
        with self._lock:
            for currency in currencies:
                entry = self._cache.get((rate_date, currency))
                if entry is None or entry[1] <= now:
                    missing.add(currency)
                else:
                    cached[currency] = entry[0]

        if missing:
            try:
                fetched = self._fetch_euro_rates(rate_date, missing)
            except (OSError, HTTPException, URLError, TimeoutError, ValueError, InvalidOperation, csv.Error):
                fetched = None
            expiry = now + min(self._cache_seconds, 60.0) if fetched is None else now + self._cache_seconds
            with self._lock:
                for currency in missing:
                    value = fetched.get(currency) if fetched is not None else None
                    self._cache[(rate_date, currency)] = (value, expiry)
                    cached[currency] = value

        if any(value is None for value in cached.values()):
            return None
        return {currency: value for currency, value in cached.items() if value is not None}

    def _fetch_euro_rates(self, rate_date: date, currencies: set[str]) -> dict[str, Decimal]:
        codes = sorted(currencies)
        if any(len(code) != 3 or not code.isalpha() for code in codes):
            raise ValueError("Ungültiger Währungscode")
        from_api = self._api_observations(set(codes), rate_date, rate_date)
        if from_api is not None:
            exact = {code: from_api[code].get(rate_date, set()) for code in codes}
            return {code: next(iter(values)) for code, values in exact.items() if len(values) == 1}
        series_key = f"D.{'+'.join(codes)}.EUR.SP00.A"
        query = urlencode({"startPeriod": rate_date.isoformat(), "endPeriod": rate_date.isoformat(), "format": "csvdata"})
        request = Request(
            f"{ECB_DATA_URL}{series_key}?{query}",
            headers={"Accept": "text/csv", "User-Agent": "PortmanV10/0.1"},
        )
        with self._opener(request, timeout=self._timeout_seconds) as response:
            payload = response.read().decode("utf-8-sig")

        result: dict[str, Decimal] = {}
        ambiguous: set[str] = set()
        for row in csv.DictReader(StringIO(payload)):
            if row.get("TIME_PERIOD") != rate_date.isoformat():
                continue
            currency = (row.get("CURRENCY") or "").strip().upper()
            if currency not in currencies or currency in ambiguous:
                continue
            value = Decimal((row.get("OBS_VALUE") or "").strip())
            if not value.is_finite() or value <= 0:
                continue
            if currency in result and result[currency] != value:
                result.pop(currency)
                ambiguous.add(currency)
                continue
            result[currency] = value
        return result
