"""Ablage der Angaben von Hand (V10-392) als ``wertpapier-angaben.json`` im Datenordner; Teil der Profilsicherung."""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Lock

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.application.security_details import FIELDS, SecurityDetails

DETAILS_NAME = "wertpapier-angaben.json"
_lock = Lock()


def _read(folder: Path) -> dict:
    try:
        raw = json.loads((folder / DETAILS_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Die Datei enthält keine Angaben.")
    return raw


def load_details(folder: Path) -> dict[str, SecurityDetails]:
    """Fehlende Datei: keine Angaben. Unlesbare oder unbekannte Einträge gelten als nicht gesetzt."""
    try:
        raw = _read(folder)
    except (OSError, ValueError):
        return {}
    result = {}
    for key, item in raw.items():
        if isinstance(item, dict) and all(isinstance(item.get(field), (str, type(None))) for field in ("name", *FIELDS)):
            value = SecurityDetails(item.get("name") or key, **{field: item.get(field) or None for field in FIELDS})
            if not value.is_empty() and value.problem() is None:
                result[key] = value
    return result


def save_details(folder: Path, key: str, value: SecurityDetails) -> None:
    """Speichert oder entfernt (alle Felder leer) genau einen Eintrag; alle anderen bleiben unverändert."""
    problem = value.problem() if key else "ISIN oder Name fehlt."
    if problem:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, problem)
    with _lock:
        try:
            raw = _read(folder)
        except (OSError, ValueError) as failure:
            # Nicht überschreiben: sonst gingen die übrigen Angaben verloren.
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"{DETAILS_NAME} ist nicht lesbar und wurde nicht verändert.") from failure
        raw.pop(key, None)
        if not value.is_empty():
            raw[key] = {"name": value.name, **{field: getattr(value, field) for field in FIELDS if getattr(value, field)}}
        temporary = (folder / DETAILS_NAME).with_suffix(".tmp")
        temporary.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, folder / DETAILS_NAME)
