"""Ablage des Zielschemas (V10-405) als ``zielschema.json`` im Datenordner."""
from __future__ import annotations

import json
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.application.target_scheme import SchemeSettings

SCHEME_NAME = "zielschema.json"


def load_scheme(folder: Path) -> SchemeSettings:
    """Fehlende Datei: Vorgabe. Eine unlesbare Datei wird gemeldet, damit Speichern keine Zuordnungen verwirft."""
    try:
        raw = json.loads((folder / SCHEME_NAME).read_text(encoding="utf-8"))
        value = SchemeSettings(tuple((key, Decimal(text)) for key, text in raw["prozente"].items()),
                               tuple((key, tuple((leaf, Decimal(text)) for leaf, text in parts)) for key, parts in raw["zuordnung"].items()))
    except FileNotFoundError:
        return SchemeSettings()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation) as failure:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"{SCHEME_NAME} ist nicht lesbar.") from failure
    if value.problem():
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"{SCHEME_NAME} enthält ungültige Werte.")
    return value


def save_scheme(folder: Path, value: SchemeSettings) -> None:
    if problem := value.problem():
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, problem)
    raw = {"prozente": {key: format(number, "f") for key, number in value.percents},
           "zuordnung": {key: [[leaf, format(number, "f")] for leaf, number in parts] for key, parts in value.assignments}}
    temporary = folder / f"{SCHEME_NAME}.tmp"
    temporary.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, folder / SCHEME_NAME)
