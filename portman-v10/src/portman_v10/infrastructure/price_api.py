"""Lesender Abruf von Schlusskursen aus der lokalen Kurs-API (``…/api/v1``, Endpunkt ``prices``).

Nutzerentscheidung 8. Dezember 2026: Kurse nur auf Knopfdruck abrufen (kein Netzverkehr ohne Klick). Die API liefert
Schlusskurse als JSON-Zahlen mit Gleitkomma-Rauschen (z. B. 113.9800033569336); sie werden exakt aus dem JSON-Text
gelesen und auf 4 Nachkommastellen gerundet. Kurse in Pence (``GBp``) werden in GBP umgerechnet (÷ 100).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Callable
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from portman_v10.infrastructure.ecb_rates import FX_API_URL_ENV

# Schlusskurs höchstens so viele Tage vor dem Stichtag (Wochenenden, Feiertage, Börsenpausen).
PRICE_LOOKBACK_DAYS = 10
_PRICE_SCALE = Decimal("0.0001")


@dataclass(frozen=True, slots=True)
class ApiClose:
    day: date
    price: Decimal
    currency: str
    provider: str
    symbol: str


def _decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f")


class SecurityPriceApi:
    """Liest den letzten Schlusskurs je ISIN bis zum Stichtag; ``None`` bei Ausfall, fehlender oder unklarer Notierung."""

    def __init__(self, api_url: str | None = None, timeout_seconds: float = 10.0, opener: Callable = urlopen):
        configured = api_url if api_url is not None else os.environ.get(FX_API_URL_ENV, "")
        self.api_url = configured.strip().rstrip("/") or None
        self._timeout_seconds = timeout_seconds
        self._opener = opener

    def _get(self, path: str, params: dict) -> dict | None:
        if self.api_url is None:
            return None
        request = Request(f"{self.api_url}/{path}?{urlencode(params)}",
                          headers={"Accept": "application/json", "User-Agent": "PortmanV10/0.1"})
        try:
            with self._opener(request, timeout=self._timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"), parse_float=Decimal, parse_int=Decimal)
        except (OSError, URLError, TimeoutError, ValueError):
            return None

    def latest_close(self, symbol: str, as_of: date, today: date | None = None) -> ApiClose | None:
        """Letzter Schlusskurs mit Datum ≤ ``as_of`` (höchstens ``PRICE_LOOKBACK_DAYS`` Tage davor). Der laufende Tag
        zählt nicht: sein Tageswert ist noch kein Schlusskurs (z. B. Krypto rund um die Uhr)."""
        as_of = min(as_of, (today or date.today()) - timedelta(days=1))
        payload = self._get("prices", {"isin": symbol, "from": (as_of - timedelta(days=PRICE_LOOKBACK_DAYS)).isoformat(),
                                       "to": as_of.isoformat(), "limit": 100})
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            return None
        currency = str(payload.get("currency") or "").strip()
        divisor = Decimal(1)
        if currency == "GBp" or currency == "GBX":
            currency, divisor = "GBP", Decimal(100)
        currency = currency.upper()
        if len(currency) != 3 or not currency.isalpha():
            return None
        best = None
        for row in payload.get("data") or ():
            try:
                day = date.fromisoformat(str(row.get("date"))[:10])
                close = row.get("close")
                value = close if isinstance(close, Decimal) else None
            except (TypeError, ValueError, AttributeError):
                continue
            if value is None or not value.is_finite() or value <= 0 or day > as_of:
                continue
            if best is None or day > best[0]:
                best = (day, value)
        if best is None:
            return None
        try:
            price = (best[1].quantize(_PRICE_SCALE, rounding=ROUND_HALF_EVEN) / divisor).normalize()
        except InvalidOperation:
            return None
        if price <= 0:
            return None
        return ApiClose(best[0], Decimal(_decimal_text(price)), currency, str(payload.get("provider") or "api"),
                        str(payload.get("symbol") or symbol))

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
