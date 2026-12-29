"""Vergleichsreihen für das Diagramm „Performance“ (V10-356): Index, Wertpapier oder eigenes Depot.

Nur Rechnung: Kursreihen und Depotrenditen werden auf die Stichtage der Hauptreihe gelegt und auf deren Beginn bezogen.
Ein fehlender Wert bleibt unbekannt (``None``), nie 0 %.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from portman_v10.application.contracts import CumulativeReturn
from portman_v10.domain.rational import RationalAmount

# Wochenenden und Feiertage: letzter Schlusskurs höchstens so viele Tage vor dem Stichtag.
CLOSE_LOOKBACK_DAYS = 10


@dataclass(frozen=True, slots=True)
class ComparisonOption:
    """Auswählbarer Vergleich. ``key``: ``index:<ID>`` oder ``wertpapier:<ISIN>``."""

    key: str
    name: str
    detail: str


@dataclass(frozen=True, slots=True)
class ComparisonOptions:
    indices: tuple[ComparisonOption, ...] = ()
    securities: tuple[ComparisonOption, ...] = ()
    short_indices: int = 0  # Indizes ohne nutzbare Historie auf dem Datenserver
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ComparisonSeries:
    """Kumulierte Entwicklung je Stichtag der Hauptreihe. ``since``: Bezugstag, falls erst nach deren Beginn belegt.
    ``ratio``/``until``: letzter bekannter Wert und sein Stichtag."""

    key: str
    name: str
    points: tuple[tuple[date, RationalAmount | None], ...] = ()
    ratio: RationalAmount | None = None
    until: date | None = None
    since: date | None = None
    last_value: Decimal | None = None
    last_day: date | None = None
    unit: str = ""
    error: str | None = None


def _exact(value: Decimal) -> RationalAmount:
    return RationalAmount.from_decimal(format(value, "f"))


def _series(key, name, points, **extra) -> ComparisonSeries:
    known = [(day, ratio) for day, ratio in points if ratio is not None]
    if len(known) < 2:
        return ComparisonSeries(key, name, error="Im gewählten Zeitraum nicht genug Werte vorhanden.", **extra)
    return ComparisonSeries(key, name, tuple(points), known[-1][1], known[-1][0],
                            known[0][0] if known[0][0] != points[0][0] else None, **extra)


def series_from_closes(key: str, name: str, closes: tuple[tuple[date, Decimal], ...], days: tuple[date, ...],
                       unit: str) -> ComparisonSeries:
    """Kursentwicklung ohne Dividenden. ``days`` wie in ``CumulativeReturn``: jeweils der Tag nach dem Stichtag."""
    ordered = sorted(closes)
    dates = [day for day, _value in ordered]
    values = []
    for day in days:
        target = day - timedelta(days=1)
        index = bisect_right(dates, target) - 1
        values.append(ordered[index][1] if index >= 0 and (target - dates[index]).days <= CLOSE_LOOKBACK_DAYS else None)
    base = next((value for value in values if value is not None), None)
    points = tuple((day, None if value is None else _exact(value) / _exact(base)
                    - RationalAmount(1)) for day, value in zip(days, values))
    if not ordered:
        return ComparisonSeries(key, name, unit=unit, error="Keine Kurse im gewählten Zeitraum.")
    return _series(key, name, points, last_value=ordered[-1][1], last_day=ordered[-1][0], unit=unit)


def series_from_cumulative(key: str, name: str, cumulative: CumulativeReturn | None, days: tuple[date, ...]) -> ComparisonSeries:
    """Zeitgewichtete Depotrendite auf den Beginn der Hauptreihe umbasiert: (1 + r) ÷ (1 + r am Beginn) − 1.
    Eine einfache Rendite lässt sich nur mit gleichem Beginn vergleichen; dafür berechnet der Aufrufer sie ab ``days[0]``."""
    if cumulative is None:
        return ComparisonSeries(key, name, error="Keine lückenlose Rendite bis zum Stichtag.")
    known = dict(cumulative.points)
    base = next((known[day] for day in days if day in known), None)
    if base is None or base == RationalAmount(-1):
        return ComparisonSeries(key, name, error="Im gewählten Zeitraum nicht genug Werte vorhanden.")
    one = RationalAmount(1)
    return _series(key, name, tuple((day, (one + known[day]) / (one + base) - one if day in known else None) for day in days))


__all__ = ["ComparisonOption", "ComparisonOptions", "ComparisonSeries", "series_from_closes", "series_from_cumulative"]
