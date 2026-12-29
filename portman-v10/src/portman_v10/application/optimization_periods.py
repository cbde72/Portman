"""Zeiträume der Portfoliooptimierung (V10-395)."""

from __future__ import annotations

from datetime import date, timedelta

PERIODS = (("1y", "1 Jahr"), ("3y", "3 Jahre"), ("5y", "5 Jahre"), ("10y", "10 Jahre"),
           ("max", "Längster gemeinsamer Zeitraum"), ("custom", "Eigene Daten"))


def period_range(period: str, today: date) -> tuple[date, date]:
    """Mitlaufender Zeitraum bis gestern; „max“ reicht zunächst so weit zurück wie erlaubt."""
    end = today - timedelta(days=1)
    if period == "max":
        return end - timedelta(days=36525), end
    if period not in {"1y", "3y", "5y", "10y"}:
        raise ValueError("Bitte einen angebotenen Zeitraum wählen.")
    year = end.year - int(period[:-1])
    try:
        return end.replace(year=year), end
    except ValueError:                       # 29. Februar
        return end.replace(year=year, day=28), end
