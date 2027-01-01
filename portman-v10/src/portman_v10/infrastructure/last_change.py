"""Letzte vom Nutzer veranlasste Änderung (V10-396): Änderungsprotokoll der Datenbank und Einstellungsdateien.

Automatisch abgerufene Kurse und Wechselkurse sowie Entscheidungen innerhalb eines Imports zählen nicht."""

from __future__ import annotations

import json
import os
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

CHANGE_NAME = "letzte-aenderung.json"
LABELS = {"account": "Konto", "opening": "Eröffnungsbestand", "position": "Position", "event": "Buchung", "manual_cash_booking": "Geldbuchung",
          "cash_flow_category": "Kategorie", "cash_flow_category_rule": "Kategorieregel", "cash_flow_classification": "Umbuchung", "event_category": "Kategorie",
          "document_assignment": "Belegzuordnung", "security_delivery": "Lieferung", "exemption_order": "Freistellungsauftrag",
          "income_tax_confirmation": "Steuerangabe", "acquisition_lot": "Einstand", "tax_subject": "Steuersubjekt", "capital_action": "Kapitalmaßnahme",
          "instrument": "Wertpapier", "loss_pot_opening": "Verlusttopf", "fund_characteristic": "Fondsangabe", "market_price": "Kurs", "exchange_rate": "Wechselkurs"}


# Eigene Änderung: gelöschte, danach wiederhergestellte (gleiche Kennung) und von Hand erfasste Kurse, nicht die abgerufenen.
OWN_CHANGE = ("entity_type<>'import_review_decision' AND (entity_type NOT IN ('market_price','exchange_rate') OR operation='delete' "
              "OR json_extract(coalesce(after_json,before_json),'$.source') LIKE 'manuell%' OR (operation='create' AND entity_id IN "
              "(SELECT entity_id FROM manual_change_log WHERE entity_type='market_price' AND operation='delete')))")


def record_setting(folder: Path, label: str) -> None:
    """Merkt eine gespeicherte Einstellung; ein Fehler hier darf das Speichern selbst nicht scheitern lassen."""
    temporary = (folder / CHANGE_NAME).with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps({"at": datetime.now(UTC).isoformat(), "label": label}, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, folder / CHANGE_NAME)
    except OSError:
        pass


def last_setting(folder: Path) -> tuple[datetime, str] | None:
    try:
        raw = json.loads((folder / CHANGE_NAME).read_text(encoding="utf-8"))
        at = datetime.fromisoformat(raw["at"])
        return (at, str(raw["label"])) if at.tzinfo else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def last_change(store, folder: Path) -> tuple[datetime, str] | None:
    """Zeitpunkt in Ortszeit und Art der jüngsten Änderung; None ohne protokollierte Änderung."""
    with closing(store.connect()) as connection:
        row = connection.execute(
            f"SELECT occurred_at,entity_type FROM manual_change_log WHERE {OWN_CHANGE} "
            "ORDER BY audit_id DESC LIMIT 1").fetchone()
    found = [last_setting(folder)]
    if row:
        at = datetime.fromisoformat(row[0])
        found.append((at if at.tzinfo else at.replace(tzinfo=UTC), LABELS.get(row[1], "Daten")))   # CURRENT_TIMESTAMP ist UTC
    found = [item for item in found if item]
    if not found:
        return None
    at, label = max(found, key=lambda item: item[0])
    return at.astimezone(), label
