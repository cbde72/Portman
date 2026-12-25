"""Kursverlauf eines Wertpapiers (V10-401): gleitende Durchschnitte, Höchststand und Abstände. Nur Rechnung.

Der gleitende Durchschnitt über n Kurstage ist erst ab dem n-ten Kurs belegt; davor bleibt er None."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from portman_v10.domain.rational import RationalAmount

WINDOWS = (50, 200)


@dataclass(frozen=True, slots=True)
class PricePoint:
    day: date
    close: Decimal
    averages: tuple[Decimal | None, ...]   # je Fenster in WINDOWS


@dataclass(frozen=True, slots=True)
class PriceHistory:
    points: tuple[PricePoint, ...] = ()
    high: Decimal | None = None            # höchster Schlusskurs der belegten Historie
    high_day: date | None = None
    from_high: RationalAmount | None = None            # letzter Kurs ÷ Höchststand − 1
    from_averages: tuple[RationalAmount | None, ...] = (None,) * len(WINDOWS)
    error: str | None = None


def _ratio(value: Decimal, base: Decimal) -> RationalAmount:
    return RationalAmount.from_decimal(format(value, "f")) / RationalAmount.from_decimal(format(base, "f")) - RationalAmount(1)


def moving_average(values, window: int) -> tuple[Decimal | None, ...]:
    result, total = [], Decimal(0)
    for index, value in enumerate(values):
        total += value
        if index >= window:
            total -= values[index - window]
        result.append(total / window if index + 1 >= window else None)
    return tuple(result)


def price_history(closes, error: str | None = None) -> PriceHistory:
    ordered = sorted(closes)
    if not ordered:
        return PriceHistory(error=error)
    values = [close for _day, close in ordered]
    averages = [moving_average(values, window) for window in WINDOWS]
    points = tuple(PricePoint(day, close, tuple(column[index] for column in averages)) for index, (day, close) in enumerate(ordered))
    high_day, high = max(ordered, key=lambda item: (item[1], item[0]))
    last = points[-1]
    return PriceHistory(points, high, high_day, _ratio(last.close, high),
                        tuple(None if value is None else _ratio(last.close, value) for value in last.averages), error)


__all__ = ["PriceHistory", "PricePoint", "WINDOWS", "moving_average", "price_history"]
