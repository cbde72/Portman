"""Einzelheiten für „Stände vergleichen“ (V10-438): Welche Buchungen, Konten und Einstellungen unterscheiden sich?

Beide Seiten bilden je Bereich eine Liste (Kennung, Kurzprüfsumme); verglichen wird auf dem PC. Texte zu einzelnen Einträgen
liefert jede Seite nur für die angefragten Kennungen. Alles hier liest nur."""
from __future__ import annotations

import hashlib
import json
from contextlib import closing
from pathlib import Path

from portman_v10.application.server_sync import AREAS, MAX_ITEMS, SyncError, SyncItem, group_of, is_local
from portman_v10.infrastructure.last_change import CHANGE_NAME
from portman_v10.infrastructure.sqlite_store import SQLiteStore

_TEXT = 140
_SUBTYPE = "coalesce((SELECT x.subtype FROM account_subtype_extensions x WHERE x.account_id=a.account_id),a.subtype)"

# Nur feste Spalten, die beide Programmstände kennen: Kennung zuerst, der Rest geht in die Prüfsumme ein. Neueste zuerst.
_ROWS = {
    "event": "SELECT event_id,kind,booking_date,value_date,counterparty,purpose FROM events ORDER BY booking_date DESC,event_id",
    "document": "SELECT sha256 FROM documents ORDER BY imported_at DESC,sha256",
    "account": f"SELECT a.account_id,a.name,a.kind,{_SUBTYPE},a.institution,a.currency,a.active,a.include_in_total FROM accounts a ORDER BY a.name,a.account_id",
    "instrument": "SELECT instrument_id,name,asset_type FROM instruments ORDER BY name,instrument_id",
    "classification": "SELECT c.event_id,c.classification,c.linked_event_id FROM cash_flow_classifications c JOIN events e ON e.event_id=c.event_id "
                      "ORDER BY e.booking_date DESC,c.event_id",
    "category": "SELECT c.event_id,k.name FROM event_category_assignments c JOIN events e ON e.event_id=c.event_id "
                "JOIN cash_flow_categories k ON k.category_id=c.category_id ORDER BY e.booking_date DESC,c.event_id",
    "rule": "SELECT r.rule_id,r.counterparty,r.search_pattern,r.enabled,k.name FROM cash_flow_category_rules r "
            "JOIN cash_flow_categories k ON k.category_id=r.category_id ORDER BY r.counterparty,r.rule_id",
    "exemption": "SELECT order_id,tax_subject_id,tax_year,valid_from,valid_to,amount_decimal FROM exemption_orders ORDER BY tax_year DESC,order_id",
}
# Weitere Zeilen, die zum Eintrag gehören: Eine geänderte Teilbuchung ändert die Buchung, eine geänderte Kennung das Konto.
_PARTS = {
    "event": "SELECT event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date FROM positions ORDER BY position_id",
    "account": "SELECT account_id,identifier_type,context,value FROM account_identifiers ORDER BY identifier_type,context,value",
    "instrument": "SELECT instrument_id,identifier_type,value FROM instrument_identifiers WHERE identifier_type IN ('ISIN','WKN') ORDER BY identifier_type,value",
}


def _digest(value) -> str:
    return hashlib.blake2b(json.dumps(value, ensure_ascii=False).encode(), digest_size=6).hexdigest()


def inventory(store: SQLiteStore) -> dict:
    """{„bereiche“: {Bereich: [[Kennung, Prüfsumme], …]}, „einstellungen“: {Datei: Prüfsumme}} eines Profils."""
    areas = {}
    with closing(store.connect()) as connection:
        connection.execute("BEGIN")
        for area in AREAS:
            entries: dict[str, list] = {}
            for row in connection.execute(_ROWS[area]):
                entries.setdefault(row[0], []).append(list(row)[1:])
            for row in connection.execute(_PARTS[area]) if area in _PARTS else ():
                if row[0] in entries:
                    entries[row[0]].append(list(row)[1:])
            areas[area] = [[key, _digest(values)] for key, values in entries.items()]
    return {"bereiche": areas, "einstellungen": settings_inventory(store.path.parent)}


def settings_inventory(folder: Path) -> dict[str, str]:
    """Prüfsumme je Einstellungsdatei nach Inhalt, nicht nach Schreibweise; das Datum der letzten Änderung zählt nicht."""
    found = {}
    for path in sorted(folder.glob("*.json")):
        if path.name == CHANGE_NAME or is_local(path.name) or group_of(path.name) != "einstellungen" or not path.is_file():
            continue
        try:
            found[path.name] = _digest(json.dumps(json.loads(path.read_text(encoding="utf-8")), sort_keys=True))
        except (OSError, ValueError):
            found[path.name] = "unlesbar"
    return found


def missing_document_bytes(store: SQLiteStore, digests) -> int:
    """Größe der Belegdateien mit diesen Prüfsummen auf diesem Gerät."""
    wanted, total = set(digests), 0
    with closing(store.connect()) as connection:
        rows = connection.execute("SELECT sha256,relative_path FROM documents").fetchall() if wanted else ()
    for digest, name in rows:
        if digest in wanted:
            try:
                total += (store.path.parent / name).stat().st_size
            except OSError:
                continue
    return total


def checked_request(raw) -> dict[str, list[str]]:
    if not isinstance(raw, dict) or any(area not in AREAS or not isinstance(keys, list) or len(keys) > 2 * MAX_ITEMS
                                        or any(not isinstance(key, str) or len(key) > 200 for key in keys) for area, keys in raw.items()):
        raise SyncError("Die Anfrage nach Einzelheiten ist ungültig.")
    return raw


def items(store: SQLiteStore, wanted: dict[str, list[str]]) -> dict[str, dict[str, SyncItem]]:
    """Lesbare Angaben zu den genannten Kennungen; unbekannte fehlen im Ergebnis."""
    with closing(store.connect()) as connection:
        connection.execute("BEGIN")
        return {area: {key: found for key in keys if (found := _item(connection, area, key)) is not None} for area, keys in wanted.items()}


def _short(*parts) -> str:
    text = " · ".join(dict.fromkeys(" ".join(str(part).split()) for part in parts if part))
    return text if len(text) <= _TEXT else text[:_TEXT - 1] + "…"


def _event(connection, key: str) -> SyncItem | None:
    event = connection.execute("SELECT kind,booking_date,counterparty,purpose FROM events WHERE event_id=?", (key,)).fetchone()
    if event is None:
        return None
    positions = connection.execute(
        "SELECT a.name AS account,i.name AS instrument,p.currency,p.amount_decimal,p.quantity_decimal FROM positions p "
        "JOIN accounts a ON a.account_id=p.account_id LEFT JOIN instruments i ON i.instrument_id=p.instrument_id WHERE p.event_id=? ORDER BY p.position_id",
        (key,)).fetchall()
    cash = next((row for row in positions if row["amount_decimal"] is not None), None)
    shares = next((row for row in positions if row["quantity_decimal"] is not None), None)
    amount, unit = (cash["amount_decimal"], cash["currency"]) if cash else (shares["quantity_decimal"], "Stück") if shares else (None, None)
    return SyncItem(_short(*(row["account"] for row in positions), *(row["instrument"] for row in positions), event["counterparty"], event["purpose"]),
                    event["booking_date"], event["kind"], amount, unit)


def _item(connection, area: str, key: str) -> SyncItem | None:
    def one(sql):
        return connection.execute(sql, (key,)).fetchone()
    if area == "event":
        return _event(connection, key)
    if area in ("classification", "category"):
        event = _event(connection, key)
        row = one("SELECT classification FROM cash_flow_classifications WHERE event_id=?" if area == "classification" else
                  "SELECT group_concat(k.name,', ') FROM event_category_assignments c JOIN cash_flow_categories k ON k.category_id=c.category_id WHERE c.event_id=?")
        return None if event is None or row is None else SyncItem(event.text, event.day, row[0], event.amount, event.unit)
    if area == "document":
        row = one("SELECT original_name,substr(imported_at,1,10) FROM documents WHERE sha256=?")
        return None if row is None else SyncItem(_short(row[0]), row[1])
    if area == "account":
        row = one(f"SELECT a.name,a.institution,{_SUBTYPE} FROM accounts a WHERE a.account_id=?")
        return None if row is None else SyncItem(_short(row[0], row[1]), kind=row[2])
    if area == "instrument":
        row = one("SELECT name,asset_type FROM instruments WHERE instrument_id=?")
        return None if row is None else SyncItem(_short(row[0]), kind=row[1])
    if area == "rule":
        row = one("SELECT r.counterparty,r.search_pattern,k.name FROM cash_flow_category_rules r "
                  "JOIN cash_flow_categories k ON k.category_id=r.category_id WHERE r.rule_id=?")
        return None if row is None else SyncItem(_short(row[0], row[1]), kind=row[2])
    row = one("SELECT s.bank_owner_context,o.tax_year,o.amount_decimal FROM exemption_orders o "
              "JOIN tax_subjects s ON s.tax_subject_id=o.tax_subject_id WHERE o.order_id=?")
    return None if row is None else SyncItem(_short(row[0], row[1]), amount=row[2], unit="EUR")


__all__ = ["checked_request", "inventory", "items", "missing_document_bytes"]
