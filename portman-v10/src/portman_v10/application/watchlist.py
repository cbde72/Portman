"""Watchlist (V10-461): beobachtete Wertpapiere ohne Bestand. Sie zählen in keiner Summe und keiner Rendite mit."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from portman_v10.application.price_development import END_LOOKBACK_DAYS, PERIODS, START_LOOKBACK_DAYS, PriceDevelopment, months_before, price_development
from portman_v10.application.volatility import PriceVolatility, price_volatility
from portman_v10.domain.identifiers import isin_checksum_valid
from portman_v10.domain.rational import RationalAmount

MAX_ITEMS = 50
MAX_NAME = 120
KEY_PREFIX = "watch:"        # Kennung in gemeinsamen Auswertungen, unterscheidbar von gehaltenen Wertpapieren
ZERO, ONE = RationalAmount(0), RationalAmount(1)


@dataclass(frozen=True, slots=True)
class WatchItem:
    isin: str
    name: str
    added: date
    target: RationalAmount | None = None      # Wunschkurs in EUR: höchstens so viel soll das Papier kosten

    @property
    def key(self) -> str:
        return KEY_PREFIX + self.isin

    def problem(self) -> str | None:
        if not isin_checksum_valid(self.isin):
            return "Diese ISIN ist ungültig. Sie hat zwölf Stellen, zum Beispiel US0378331005."
        if not self.name.strip() or len(self.name) > MAX_NAME:
            return f"Der Name fehlt oder ist länger als {MAX_NAME} Zeichen."
        if self.target is not None and not ZERO < self.target:
            return "Der Wunschkurs muss über 0 € liegen."
        return None


@dataclass(frozen=True, slots=True)
class WatchRow:
    item: WatchItem
    price: RationalAmount | None               # letzter Schlusskurs in EUR
    day: date | None
    developments: dict[int, PriceDevelopment]  # je Zeitraum in Monaten, mit Ausschüttungen
    volatility: PriceVolatility
    distance: RationalAmount | None            # Kurs ÷ Wunschkurs − 1
    reached: bool


def _last(rows: list[tuple[date, Decimal]], until: date, days: int) -> tuple[date, RationalAmount] | None:
    found = next((row for row in reversed(rows) if row[0] <= until), None)
    if found is None or found[0] < until - timedelta(days=days):
        return None
    return found[0], RationalAmount.from_decimal(format(found[1], "f"))


def watch_row(item: WatchItem, as_of: date, closes: list[tuple[date, Decimal]], adjusted: list[tuple[date, Decimal]]) -> WatchRow:
    """``closes``: Schlusskurse, ``adjusted``: um Splits und Ausschüttungen bereinigt; beide in EUR und aufsteigend."""
    quote, end = _last(closes, as_of, END_LOOKBACK_DAYS), _last(adjusted, as_of, END_LOOKBACK_DAYS)
    price = quote[1] if quote else None
    distance = price / item.target - ONE if price is not None and item.target is not None else None
    return WatchRow(item, price, quote[0] if quote else None,
                    {months: price_development(as_of, months, _last(adjusted, months_before(as_of, months), START_LOOKBACK_DAYS), end) for months in PERIODS},
                    price_volatility(as_of, adjusted), distance, distance is not None and not ZERO < distance)


__all__ = ["KEY_PREFIX", "MAX_ITEMS", "WatchItem", "WatchRow", "watch_row"]
