"""Kursentwicklung eines Wertpapiers über 3 Monate bis 10 Jahre (V10-429, V10-433): Kurs in EUR am Stichtag gegenüber damals.

Reine Kursbewegung des Papiers, ohne Dividenden und unabhängig davon, wann es gekauft wurde. Fehlt ein Kurs, bleibt der
Wert unbekannt."""
from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from portman_v10.domain.rational import RationalAmount

PERIODS = (3, 12, 36, 60, 120)   # Monate
START_LOOKBACK_DAYS = 10     # letzter Schlusskurs vor dem Jahrestag (Feiertage, Fonds)
END_LOOKBACK_DAYS = 14
SCALE_LIMIT = RationalAmount(3)   # stärkere Abweichung derselben Tage zwischen zwei Quellen: verschiedene Notierung
ZERO, ONE = RationalAmount(0), RationalAmount(1)


@dataclass(frozen=True, slots=True)
class PriceDevelopment:
    ratio: RationalAmount | None       # Endkurs ÷ Anfangskurs − 1
    target: date                       # derselbe Tag vor N Monaten
    start: date | None = None          # Tag des Anfangskurses
    end: date | None = None            # Tag des Endkurses
    reason: str | None = None          # warum unbekannt


def months_before(day: date, months: int) -> date:
    """Derselbe Kalendertag vor N Monaten; gibt es ihn dort nicht, der Monatsletzte."""
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def same_scale(first: RationalAmount, second: RationalAmount, limit: RationalAmount = SCALE_LIMIT) -> bool:
    """Gleiche Notierungsart? Zertifikate stehen je Quelle auch in verschiedenen Maßstäben, Splits fehlen mitunter."""
    return ZERO < first and ZERO < second and first < second * limit and second < first * limit


def price_development(as_of: date, months: int, start: tuple[date, RationalAmount] | None, end: tuple[date, RationalAmount] | None,
                      check: RationalAmount | None = None) -> PriceDevelopment:
    """``check``: jüngster Kurs aus der Quelle des Anfangskurses, zum Vergleich mit dem Endkurs."""
    target = months_before(as_of, months)
    if end is None or not ZERO < end[1]:
        return PriceDevelopment(None, target, reason="kein aktueller Kurs")
    if start is None or not ZERO < start[1]:
        return PriceDevelopment(None, target, None, end[0], "kein Kurs von damals im Kurscache")
    if check is not None and not same_scale(end[1], check):
        return PriceDevelopment(None, target, start[0], end[0], "Kursquellen passen nicht zusammen")
    return PriceDevelopment(end[1] / start[1] - ONE, target, start[0], end[0])


__all__ = ["END_LOOKBACK_DAYS", "PriceDevelopment", "START_LOOKBACK_DAYS", "PERIODS", "months_before", "price_development", "same_scale"]
