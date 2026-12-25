"""Zuletzt genutzte Einstellungen der Portfoliooptimierung (V10-395) als ``optimierung.json`` im Datenordner; Teil der Profilsicherung."""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Lock

OPTIMIZATION_NAME = "optimierung.json"
TEXTS = ("period", "start", "end", "provider", "method", "cap", "minimum")
LISTS = ("depots", "off", "extra")       # off: gehalten, aber abgewählt; extra: gewählt, aber nicht gehalten
FLAGS = ("no_sales", "show_all")
MAPS = ("parameters", "risk_budgets")
_lock = Lock()


def clean(raw) -> dict:
    """Nur bekannte Felder mit passendem Typ; alles andere gilt als nicht gesetzt."""
    raw = raw if isinstance(raw, dict) else {}
    result = {key: raw[key] for key in TEXTS if isinstance(raw.get(key), str)}
    for key in LISTS:
        result[key] = [item for item in raw.get(key, ()) if isinstance(item, str)] if isinstance(raw.get(key), list) else []
    for key in MAPS:
        result[key] = {name: value for name, value in raw[key].items() if isinstance(value, str)} if isinstance(raw.get(key), dict) else {}
    result.update({key: raw.get(key) is True for key in FLAGS})
    return result


def load_optimization(folder: Path) -> dict:
    try:
        return clean(json.loads((folder / OPTIMIZATION_NAME).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return clean({})


def save_optimization(folder: Path, value: dict) -> None:
    with _lock:
        temporary = (folder / OPTIMIZATION_NAME).with_suffix(".tmp")
        temporary.write_text(json.dumps(clean(value), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, folder / OPTIMIZATION_NAME)
