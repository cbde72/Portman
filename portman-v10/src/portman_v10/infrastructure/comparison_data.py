"""Vergleichskurse für das Dashboard (V10-356) vom Datenserver: Indexhistorien und Wertpapierkurse, nur lesend.

Abgerufen wird erst, wenn der Nutzer die Auswahl öffnet oder ein Vergleich gewählt ist. Es werden keine Bestände
übermittelt. Antworten gelten je Prozess eine Stunde; Fehler werden nicht gemerkt.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import date, timedelta
from decimal import Decimal
from typing import Callable
from urllib.parse import quote
from urllib.request import urlopen

from portman_v10.application.comparison import (
    CLOSE_LOOKBACK_DAYS, ComparisonOption, ComparisonOptions, ComparisonSeries, series_from_closes)
from portman_v10.infrastructure.ecb_rates import FX_API_URL_ENV, EcbReferenceRateCache
from portman_v10.infrastructure.price_api import SecurityPriceApi

_TTL_SECONDS = 3600
_PAGE = 5000
# Kürzere Indexhistorien (der Datenserver führt einige nur mit ein oder zwei Tageskursen) ergeben keine Linie.
MIN_INDEX_QUOTES = 30
UNREACHABLE = "Datenserver nicht erreichbar oder nicht eingerichtet."


class ComparisonData:
    def __init__(self, api_url: str | None = None, opener: Callable = urlopen, timeout_seconds: float = 10.0):
        if api_url is None:
            api_url = os.environ.get("PORTMAN_V10_DATASERVER_URL", "").strip() or os.environ.get(FX_API_URL_ENV, "")
        api_url = api_url.strip().rstrip("/")
        if api_url and not api_url.endswith("/api/v1"):
            api_url += "/api/v1"
        self.api_url = api_url
        self._opener = opener
        self._timeout_seconds = timeout_seconds
        self._cache: dict = {}
        self._lock = threading.Lock()

    def _api(self) -> SecurityPriceApi:
        return SecurityPriceApi(self.api_url, self._timeout_seconds, self._opener)

    def _remember(self, key, load):
        now = time.monotonic()
        with self._lock:
            entry = self._cache.get(key)
        if entry is not None and entry[1] > now:
            return entry[0]
        value = load()
        if value:
            with self._lock:
                self._cache[key] = (value, now + _TTL_SECONDS)
                while len(self._cache) > 60:
                    self._cache.pop(next(iter(self._cache)))
        return value

    def _index_rows(self, api: SecurityPriceApi | None = None) -> tuple[dict, ...]:
        def load():
            payload = (api or self._api())._get("indices", {})
            rows = payload.get("indices") if isinstance(payload, dict) else None
            return tuple(row for row in rows or () if isinstance(row, dict) and row.get("id") and row.get("name"))
        return self._remember("indices", load)

    def _security_rows(self) -> tuple[dict, ...]:
        def load():
            payload = self._api()._get("securities", {"provider": "yahoo", "limit": 1000})
            rows = payload.get("data") if isinstance(payload, dict) else None
            return tuple(row for row in rows or () if isinstance(row, dict) and row.get("isin") and row.get("status") == "ok"
                         and int(row.get("quote_count") or 0) > 1)
        return self._remember("securities", load)

    def options(self, names: dict[str, str]) -> ComparisonOptions:
        """``names``: ISIN → Name aus den eigenen Stammdaten (Vorrang vor dem Namen des Datenservers)."""
        api = self._api()
        indices = self._index_rows(api)
        # V10-445: Hat der Datenserver gerade nicht geantwortet, nicht ein zweites Mal auf die Zeitüberschreitung warten.
        securities = () if api.unreachable else self._security_rows()
        if not indices and not securities:
            return ComparisonOptions(error=UNREACHABLE)
        usable = [row for row in indices if int(row.get("quote_count") or 0) >= MIN_INDEX_QUOTES]
        return ComparisonOptions(
            tuple(sorted((ComparisonOption(f"index:{row['id']}", str(row["name"]), str(row.get("symbol") or ""))
                          for row in usable), key=lambda item: item.name.casefold())),
            tuple(sorted((ComparisonOption(f"wertpapier:{row['isin']}", names.get(row["isin"]) or str(row["name"]), str(row["isin"]))
                          for row in securities), key=lambda item: item.name.casefold())),
            len(indices) - len(usable))

    def series(self, key: str, days: tuple[date, ...], names: dict[str, str], today: date | None = None) -> ComparisonSeries:
        kind, _separator, identifier = key.partition(":")
        start = days[0] - timedelta(days=CLOSE_LOOKBACK_DAYS + 1)
        end = min(days[-1], today or date.today()) - timedelta(days=1)  # der laufende Tag hat noch keinen Schlusskurs
        if kind == "index":
            row = next((value for value in self._index_rows() if value["id"] == identifier), None)
            if row is None:
                return ComparisonSeries(key, identifier, error=UNREACHABLE if not self._index_rows() else "Index nicht gefunden.")
            closes = self._remember((key, start, end), lambda: self._index_closes(identifier, start, end))
            return series_from_closes(key, str(row["name"]), closes, days, "Punkte")
        row = next((value for value in self._security_rows() if value["isin"] == identifier), None)
        name = names.get(identifier) or (str(row["name"]) if row else identifier)
        api = self._api()
        closes = self._remember((key, start, end), lambda: self._security_closes(api, identifier, start, end))
        if not closes and (api.unreachable or not self.api_url):
            return ComparisonSeries(key, name, error=UNREACHABLE)
        return series_from_closes(key, name, closes, days, "EUR")

    def daily_closes(self, isin: str, today: date | None = None) -> tuple[tuple[tuple[date, Decimal], ...], str | None]:
        """Alle Tagesschlusskurse in EUR (V10-401) und eine Fehlermeldung, falls der Datenserver nicht antwortet."""
        end = (today or date.today()) - timedelta(days=1)
        api = self._api()
        closes = self._remember(("kurse", isin, end), lambda: self._security_closes(api, isin, date(1990, 1, 1), end))
        return closes, UNREACHABLE if not closes and (api.unreachable or not self.api_url) else None

    def _index_closes(self, identifier: str, start: date, end: date) -> tuple[tuple[date, Decimal], ...]:
        closes: dict[date, Decimal] = {}
        offset = 0
        api = self._api()
        while True:
            payload = api._get(f"indices/{quote(identifier, safe='')}", {
                "from": start.isoformat(), "to": end.isoformat(), "limit": _PAGE, "offset": offset})
            if not isinstance(payload, dict) or not isinstance(payload.get("quotes"), list):
                return ()
            for row in payload["quotes"]:
                try:
                    day, value = date.fromisoformat(str(row["date"])[:10]), row["close"]
                except (KeyError, TypeError, ValueError):
                    continue
                if isinstance(value, Decimal) and value.is_finite() and value > 0 and start <= day <= end:
                    closes[day] = value
            offset += len(payload["quotes"])
            total = (payload.get("pagination") or {}).get("total")
            if len(payload["quotes"]) < _PAGE or (total is not None and offset >= int(total)):
                return tuple(sorted(closes.items()))

    def _security_closes(self, api: SecurityPriceApi, isin: str, start: date, end: date) -> tuple[tuple[date, Decimal], ...]:
        """Splitbereinigte Schlusskurse in EUR; Fremdwährung mit dem EZB-Kurs des Tages (höchstens sieben Tage davor)."""
        closes = api.history(isin, start, end)
        if not closes or closes[0].currency == "EUR":
            return tuple((close.day, close.price) for close in closes)
        rates = EcbReferenceRateCache(self._timeout_seconds, opener=self._opener, api_url=self.api_url).reference_rate_series(
            closes[0].currency, start - timedelta(days=7), end)
        result = []
        rate_days = sorted(rates)
        index = 0
        for close in closes:
            while index < len(rate_days) and rate_days[index] <= close.day:
                index += 1
            if index and (close.day - rate_days[index - 1]).days <= 7:
                result.append((close.day, close.price / rates[rate_days[index - 1]]))
        return tuple(result)


__all__ = ["ComparisonData", "MIN_INDEX_QUOTES"]
