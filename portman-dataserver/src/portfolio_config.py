"""Bestandsbezogene Zuordnungen (ISIN-Listen, Anbietersymbole, Quellen-URLs, Kurskorrekturen).

Die Werte beschreiben den eigenen Bestand und liegen deshalb nicht im Repository, sondern in
data/portfolio_config.json (Pfad änderbar über PORTMAN_PORTFOLIO_CONFIG). Vorlage mit Platzhaltern:
portfolio_config.example.json. Fehlt die Datei, liefern alle Abschnitte ihren leeren Standardwert.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
CONFIG_FILE = Path(os.environ.get("PORTMAN_PORTFOLIO_CONFIG", DATA_DIR / "portfolio_config.json"))
LOG = logging.getLogger("portman.config")
_CACHE: dict[str, Any] | None = None


def _load() -> dict[str, Any]:
    global _CACHE
    if _CACHE is None:
        try:
            _CACHE = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            LOG.warning("Keine Bestandskonfiguration unter %s; Zuordnungen bleiben leer.", CONFIG_FILE)
            _CACHE = {}
    return _CACHE


def config_section(name: str, default: Any) -> Any:
    """Abschnitt der Bestandskonfiguration oder default, wenn er fehlt."""
    return _load().get(name, default)
