"""Hinweise auf verstummte Kursquellen des Kursservers (V10-459); reine Regeln, Abruf in der Infrastruktur."""
from __future__ import annotations

from datetime import date, timedelta

from portman_v10.application.everyday import Hint

# Nur Quellen, die an jedem Handelstag Neues bringen; Firmendaten und Terminkalender ändern sich seltener.
MAIN_SOURCES = {"yahoo": "Yahoo Finance", "ecb": "EZB-Wechselkurse"}      # damit bewertet Portman
OTHER_SOURCES = {"alpha_vantage": "Alpha Vantage", "eodhd": "EODHD", "leeway": "Leeway", "sifting": "SiftingIO", "finnhub": "Finnhub",
                 "tiingo": "Tiingo", "twelve_data": "Twelve Data", "fmp": "Financial Modeling Prep", "marketstack": "Marketstack",
                 "coingecko": "CoinGecko", "fonds_nav": "Fonds-Rücknahmepreise"}
MISSED_WEEKDAYS = 4      # Ostern und Weihnachten samt Wochenende bleiben darunter
UNREACHABLE_DAYS = 2


def missed_weekdays(last: date, as_of: date) -> int:
    """Montage bis Freitage zwischen dem letzten Stand und heute; beide Randtage zählen nicht."""
    return sum((last + timedelta(days=step)).weekday() < 5 for step in range(1, (as_of - last).days))


def silent_source_hints(latest: dict[str, date], as_of: date) -> tuple[Hint, ...]:
    """latest: Quelle → letzter Kurstag. Eine Quelle, die nie etwas geliefert hat, fehlt darin und wird nicht gemeldet."""
    silent = {name: day for name, day in latest.items() if missed_weekdays(day, as_of) >= MISSED_WEEKDAYS}
    hints = [Hint("kursquelle", True, name, silent[name], days=(as_of - silent[name]).days, note=label)
             for name, label in MAIN_SOURCES.items() if name in silent]
    others = [name for name in OTHER_SOURCES if name in silent]
    if others:
        oldest = min(silent[name] for name in others)
        hints.append(Hint("kursquelle", False, "weitere", oldest, days=(as_of - oldest).days,
                          note=", ".join(f"{OTHER_SOURCES[name]} ({silent[name]:%d.%m.})" for name in others)))
    return tuple(hints)


def unreachable_hints(last_contact: date, as_of: date) -> tuple[Hint, ...]:
    days = (as_of - last_contact).days
    return (Hint("kursquelle", True, "server", last_contact, days=days),) if days >= UNREACHABLE_DAYS else ()


def price_issue_hints(count: int, as_of: date) -> tuple[Hint, ...]:
    """Auffällige Kurse aus dem Quellenvergleich des Kursservers (V10-460)."""
    return (Hint("kursquelle", False, "abweichung", as_of, days=count),) if count > 0 else ()
