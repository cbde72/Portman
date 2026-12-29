"""TARGET-Schließtage für unverbindliche Prüfhilfen."""
from datetime import date, timedelta
from functools import lru_cache


def _easter_sunday(year: int) -> date:
    """Gregorian Easter date (Meeus/Jones/Butcher algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return date(year, month, day)


@lru_cache(maxsize=256)
def target_closing_reason(day: date) -> str | None:
    if day.weekday() >= 5:
        return "Wochenende"
    easter = _easter_sunday(day.year)
    closures = {
        date(day.year, 1, 1): "Neujahr",
        easter - timedelta(days=2): "Karfreitag",
        easter + timedelta(days=1): "Ostermontag",
        date(day.year, 5, 1): "Tag der Arbeit",
        date(day.year, 12, 25): "1. Weihnachtstag",
        date(day.year, 12, 26): "2. Weihnachtstag",
    }
    return closures.get(day)
