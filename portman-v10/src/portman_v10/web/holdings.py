"""Depot- und Wertpapierstände der Web-Testoberfläche: nur Darstellung von get_overview-Zeilen, keine Bestandsberechnung."""
from datetime import date

COMPLETENESS_TEXT = {"complete": "vollständig", "incomplete": "unvollständig", "unknown": "unbekannt"}


def parse_as_of(raw: str | None, today: date) -> tuple[date, str | None]:
    """Stichtag aus ?date=; ungültig oder leer → heute (mit Hinweis bei ungültig)."""
    if not raw:
        return today, None
    try:
        return date.fromisoformat(raw), None
    except ValueError:
        return today, "Ungültiges Datum; es wird heute angezeigt."


def is_zero(line) -> bool:
    """Bestand exakt null (ausgebucht); unbekannt ist nicht null."""
    text = line.value.text if line.value is not None else None
    return bool(text) and text.lstrip("-").strip("0.") == ""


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
