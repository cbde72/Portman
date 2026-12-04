"""Depot- und Wertpapierstände der Web-Testoberfläche: nur Darstellung von get_overview-Zeilen, keine Bestandsberechnung."""
from datetime import date

COMPLETENESS_TEXT = {"complete": "vollständig", "incomplete": "unvollständig", "unknown": "unbekannt"}


def parse_as_of(raw: str | None, today: date) -> tuple[date, str | None]:
    """Stichtag aus ?date=; ungültig oder leer → heute (mit Hinweis bei ungültig)."""
    if not raw:
        return today, None
    raw = raw.strip()
    try:
        return date.fromisoformat(raw), None
    except ValueError:
        pass
    # Deutsche Eingabe der neuen Oberfläche: TT.MM.JJJJ oder TT.MM.JJ (4. Dezember 2026).
    day, _, rest = raw.partition(".")
    month, _, year = rest.partition(".")
    if day.isdigit() and month.isdigit() and year.isdigit() and len(year) in (2, 4):
        try:
            return date(int(year) + (2000 if len(year) == 2 else 0), int(month), int(day)), None
        except ValueError:
            pass
    return today, "Ungültiges Datum; es wird heute angezeigt."


def line_view(line, unit: str) -> dict:
    """Eine Indexzeile zur Anzeige; fehlender Wert bleibt „Unbekannt“, nicht 0."""
    value = line.value.text if line.value is not None else None
    return {
        "value": value if value is not None else "Unbekannt",
        "unit": unit,
        "tone": "negative" if value and value.startswith("-") else "",
        "completeness": COMPLETENESS_TEXT.get(line.completeness, line.completeness),
        "flag": line.completeness != "complete",
    }
