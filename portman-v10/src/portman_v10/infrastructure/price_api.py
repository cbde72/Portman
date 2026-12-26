"""Lesender Abruf von Schlusskursen aus der lokalen Kurs-API (``…/api/v1``, Endpunkt ``prices``).

Nutzerentscheidung 8. Dezember 2026: Kurse nur auf Knopfdruck abrufen (kein Netzverkehr ohne Klick). Die API liefert
Schlusskurse als JSON-Zahlen mit Gleitkomma-Rauschen (z. B. 113.9800033569336); sie werden exakt aus dem JSON-Text
gelesen und auf 4 Nachkommastellen gerundet. Kurse in Pence (``GBp``) werden in GBP umgerechnet (÷ 100).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from http.client import HTTPException
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from portman_v10.infrastructure.ecb_rates import FX_API_URL_ENV

# Schlusskurs höchstens so viele Tage vor dem Stichtag (Wochenenden, Feiertage, Börsenpausen).
PRICE_LOOKBACK_DAYS = 10
_PRICE_SCALE = Decimal("0.0001")
# Zeilen je Abruf im Kursverlauf (die API liefert höchstens 5000).
_PAGE = 5000


@dataclass(frozen=True, slots=True)
class ApiClose:
    day: date
    price: Decimal
    currency: str
    provider: str
    symbol: str
    quote_time: str | None = None


def _decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f")


class SecurityPriceApi:
    """Liest den letzten Schlusskurs je ISIN bis zum Stichtag; ``None`` bei Ausfall, fehlender oder unklarer Notierung."""

    def __init__(self, api_url: str | None = None, timeout_seconds: float = 10.0, opener: Callable = urlopen):
        configured = api_url if api_url is not None else os.environ.get(FX_API_URL_ENV, "")
        self.api_url = configured.strip().rstrip("/") or None
        self._timeout_seconds = timeout_seconds
        self._opener = opener
        # True nach Zeitüberschreitung oder Verbindungsfehler (nicht bei einer Fehlerantwort wie „ISIN nicht gefunden“):
        # der Kursverlauf bricht dann ab, statt jedes weitere Wertpapier in die Zeitüberschreitung laufen zu lassen.
        self.unreachable = False

    def _get(self, path: str, params: dict) -> dict | None:
        if self.api_url is None:
            return None
        request = Request(f"{self.api_url}/{path}?{urlencode(params)}",
                          headers={"Accept": "application/json", "User-Agent": "PortmanV10/0.1"})
        try:
            with self._opener(request, timeout=self._timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"), parse_float=Decimal, parse_int=Decimal)
        except HTTPError:
            return None
        except (OSError, URLError, TimeoutError):
            self.unreachable = True
            return None
        except (ValueError, HTTPException):  # unlesbare oder abgebrochene Antwort: nur diese Abfrage entfällt
            return None

    def refresh_online(self, today: date | None = None) -> dict[str, ApiClose]:
        """Löst einen Yahoo-Abruf auf dem Datenserver aus und liefert nur heutige tatsächlich notierte Kurse."""
        if self.api_url is None:
            return {}
        today = today or date.today()
        request = Request(f"{self.api_url}/yahoo/refresh", data=b"", method="POST",
                          headers={"Accept": "application/json", "User-Agent": "PortmanV10/0.1"})
        try:
            with self._opener(request, timeout=150.0) as response:
                payload = json.loads(response.read().decode("utf-8"), parse_float=Decimal, parse_int=Decimal)
        except (OSError, URLError, ValueError, HTTPException):
            return {}
        quotes = {}
        for isin, row in (payload.get("data") or {}).items():
            try:
                if row.get("source") != "Yahoo Finance":
                    continue
                stamp = datetime.fromtimestamp(int(row["timestamp"]), timezone.utc).astimezone(ZoneInfo("Europe/Berlin"))
                if stamp.date() != today:
                    continue
                currency = row["currency"]
                divisor = Decimal(100) if currency in {"GBp", "GBX"} else Decimal(1)
                currency = "GBP" if divisor != 1 else currency.upper()
                price = Decimal(row["price"]).quantize(_PRICE_SCALE, rounding=ROUND_HALF_EVEN) / divisor
                if len(currency) != 3 or not currency.isalpha() or not price.is_finite() or price <= 0:
                    continue
                quotes[isin] = ApiClose(today, price.normalize(), currency, "yahoo-live", row["symbol"],
                                        stamp.isoformat(timespec="seconds"))
            except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError, OSError):
                continue
        return quotes

    def latest_close(self, symbol: str, as_of: date, today: date | None = None,
                     include_today: bool = False) -> ApiClose | None:
        """Letzter Schlusskurs mit Datum ≤ ``as_of`` (höchstens ``PRICE_LOOKBACK_DAYS`` Tage davor). Der laufende Tag
        zählt nicht: sein Tageswert ist noch kein Schlusskurs. Ausnahme ``include_today`` (Krypto, Nutzerauftrag
        21.12.2026: Wert „jetzt“ wie bei der Bank): der Tageswert des laufenden Tages ist der aktuelle Kurs."""
        today = today or date.today()
        as_of = min(as_of, today if include_today else today - timedelta(days=1))
        payload = self._get("prices", {"isin": symbol, "from": (as_of - timedelta(days=PRICE_LOOKBACK_DAYS)).isoformat(),
                                       "to": as_of.isoformat(), "limit": 100})
        closes = self._closes(payload, symbol, as_of)
        return closes[-1] if closes else None

    def fund_close(self, symbol: str, as_of: date) -> ApiClose | None:
        """Belegter Fonds-Rücknahmepreis des Datenservers, falls die Yahoo-Notierung älter ist."""
        payload = self._get("prices", {"isin": symbol, "provider": "fonds_nav",
                                       "from": (as_of - timedelta(days=PRICE_LOOKBACK_DAYS)).isoformat(),
                                       "to": as_of.isoformat(), "limit": 100})
        closes = self._closes(payload, symbol, as_of)
        return closes[-1] if closes else None

    def history(self, symbol: str, date_from: date, date_to: date, today: date | None = None) -> tuple[ApiClose, ...]:
        """Alle Schlusskurse im Zeitraum, aufsteigend nach Datum (seitenweise, je Seite höchstens ``_PAGE`` Zeilen).
        Der laufende Tag zählt nicht. Leer bei Ausfall oder unklarer Notierung."""
        date_to = min(date_to, (today or date.today()) - timedelta(days=1))
        if date_from > date_to:
            return ()
        result: dict[date, ApiClose] = {}
        offset = 0
        while True:
            payload = self._get("prices", {"isin": symbol, "from": date_from.isoformat(), "to": date_to.isoformat(),
                                           "limit": _PAGE, "offset": offset})
            closes = self._closes(payload, symbol, date_to)
            if closes is None:
                return ()
            for close in closes:
                result[close.day] = close
            rows = len(payload.get("data") or ())
            total = (payload.get("meta") or {}).get("total")
            offset += rows
            if rows < _PAGE or (total is not None and offset >= int(total)):
                break
        return tuple(result[day] for day in sorted(result) if day >= date_from)

    @staticmethod
    def _closes(payload, symbol: str, as_of: date) -> list[ApiClose] | None:
        """Gültige Schlusskurse ≤ ``as_of`` aus einer Antwort (je Tag einer, aufsteigend); ``None`` bei Fehlerantwort."""
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            return None
        currency = str(payload.get("currency") or "").strip()
        divisor = Decimal(1)
        if currency == "GBp" or currency == "GBX":
            currency, divisor = "GBP", Decimal(100)
        currency = currency.upper()
        if len(currency) != 3 or not currency.isalpha():
            return None
        by_day: dict[date, Decimal] = {}
        for row in payload.get("data") or ():
            try:
                day = date.fromisoformat(str(row.get("date"))[:10])
                close = row.get("close")
                value = close if isinstance(close, Decimal) else None
            except (TypeError, ValueError, AttributeError):
                continue
            if value is None or not value.is_finite() or value <= 0 or day > as_of:
                continue
            by_day[day] = value
        provider = str(payload.get("provider") or "api")
        quoted = str(payload.get("symbol") or symbol)
        result = []
        for day in sorted(by_day):
            try:
                price = (by_day[day].quantize(_PRICE_SCALE, rounding=ROUND_HALF_EVEN) / divisor).normalize()
            except InvalidOperation:
                continue
            if price > 0:
                result.append(ApiClose(day, Decimal(_decimal_text(price)), currency, provider, quoted))
        return result

    def crypto_symbol(self, name: str) -> str | None:
        """Kryptowert ohne Börsen-ISIN: eindeutiger Treffer der API-Suche nach dem Namen mit Typ ``crypto``."""
        if not name.strip():
            return None
        payload = self._get("securities", {"q": name.strip(), "limit": 20})
        rows = payload.get("data") if isinstance(payload, dict) else None
        hits = {str(row.get("isin")) for row in rows or () if isinstance(row, dict)
                and row.get("asset_type") == "crypto" and row.get("status", "ok") == "ok" and row.get("isin")}
        return hits.pop() if len(hits) == 1 else None


def price_source(close: ApiClose) -> str:
    """Quellenname in ``market_prices``; ``kurs-api:`` kennzeichnet abgerufene Kurse für die Bewertung."""
    return f"kurs-api:{close.provider}"


__all__ = ["ApiClose", "SecurityPriceApi", "price_source", "PRICE_LOOKBACK_DAYS"]
