"""V10-502: eingetragene Monatswerte der Vermögenstabelle (``vermoegen-verlauf.json`` im Datenordner) und Portmans Monatswerte."""
from __future__ import annotations

import json
import os
from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.application.wealth_table import FIELDS, MonthEntry, MonthValue, build_table, months_to_compute

WEALTH_TABLE_NAME = "vermoegen-verlauf.json"
_NAMES = (*FIELDS, "other")


def load_entries(folder: Path) -> dict:
    """Fehlende Datei: keine Einträge. Eine beschädigte Datei wird gemeldet, damit Speichern sie nicht überschreibt."""
    try:
        raw = json.loads((folder / WEALTH_TABLE_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ApplicationError(ErrorCode.STORAGE_ERROR, f"Die Datei {WEALTH_TABLE_NAME} ist nicht lesbar.") from None
    try:
        return {(int(key[:4]), int(key[5:7])): MonthEntry(**{name: Decimal(values[name]) for name in _NAMES if values.get(name) is not None})
                for key, values in raw["months"].items()}
    except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation):
        raise ApplicationError(ErrorCode.STORAGE_ERROR, f"Die Datei {WEALTH_TABLE_NAME} ist beschädigt.") from None


def save_entries(folder: Path, changes: dict, *, replace: bool = False) -> None:
    """Monate übernehmen; ``None`` oder ein leerer Eintrag entfernt den Monat. ``replace`` ersetzt alle Einträge."""
    for (year, month), entry in changes.items():
        if not (1900 <= year <= 2200 and 1 <= month <= 12):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Der Monat ist ungültig.")
        if entry is not None and (problem := entry.problem()):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, problem)
    merged = {**({} if replace else load_entries(folder)), **changes}
    raw = {"months": {f"{year:04}-{month:02}": {name: format(getattr(entry, name), "f") for name in _NAMES if getattr(entry, name) is not None}
                      for (year, month), entry in sorted(merged.items()) if entry is not None and entry != MonthEntry()}}
    target = folder / WEALTH_TABLE_NAME
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, target)


def _euro(totals) -> tuple[Decimal | None, bool]:
    euro = next((item for item in totals if item.currency == "EUR"), None)
    if euro is None:
        return (None, False) if totals else (Decimal(0), True)
    return (Decimal(euro.amount.text) if euro.amount is not None else None), not any(item.unavailable_count for item in totals)


def build_wealth_table(service, today: date):
    entries = load_entries(service.store.path.parent)
    values, revision = {}, None
    for year, month in months_to_compute(entries, today):
        totals = service.get_wealth_by_institution(min(date(year, month, monthrange(year, month)[1]), today))
        (cash, cash_complete), (wealth, complete) = _euro(totals.cash), _euro(totals.wealth)
        values[year, month] = MonthValue(cash, wealth - cash if cash is not None and wealth is not None else None, cash_complete and complete)
        revision = totals.data_revision
    return build_table(entries, values, today, revision)
