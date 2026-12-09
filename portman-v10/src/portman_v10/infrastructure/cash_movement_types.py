"""V10-208: belegte Parser-Buchungsart je Geldposition speichern und lesen.

Zuordnung Parserbewegung → gespeicherte Position ausschließlich über die Positionsbeiträge desselben Imports und Belegs
(``import_contributions`` ``position:<id>``) mit gleicher Währung, gleichem Betrag, gleichem Datum und – falls
bekannt – gleichem Konto. Mehrdeutige Treffer werden nicht zugeordnet. Vorhandene Werte werden nie überschrieben.
"""
from __future__ import annotations

from datetime import datetime
import json

from portman_v10.domain.values import canonical_decimal

INFORMATIVE_TYPES = frozenset({
    "DEPOSIT", "WITHDRAWAL", "TRANSFER", "STANDING_ORDER", "DIRECT_DEBIT", "CARD_PAYMENT", "INTERNAL_TRANSFER",
    "INTEREST_CREDIT", "INTEREST_DEBIT", "DIVIDEND_CREDIT", "SECURITY_BUY", "SECURITY_SELL", "TAX_DEBIT", "TAX_REFUND",
    "FEE_DEBIT", "FEE_REFUND", "REVERSAL",
})


def _signature(value_text: str | None) -> dict | None:
    try:
        data = json.loads(value_text or "")
        if isinstance(data, dict) and "incoming" in data:
            data = json.loads(data["incoming"])
        return data if isinstance(data, dict) else None
    except (TypeError, ValueError):
        return None


def fill_cash_movement_types(connection, import_id: str, items, source_kind: str) -> dict[str, int]:
    """Speichert die Buchungsart der Geldbewegungen ``items`` (Vorschaukandidaten) an ihren Positionen.

    Rückgabe: Zählung „Buchungsart ergänzt“, „Buchungsart bereits gleich“, „Buchungsart abweichend“,
    „Buchungsart nicht eindeutig zuordenbar“."""
    counts: dict[str, int] = {}

    def bump(key):
        counts[key] = counts.get(key, 0) + 1

    now = datetime.now().astimezone().isoformat()
    contributions: dict[str, list] = {}
    for item in items:
        for movement in item.movements:
            if movement.movement_type != "cash" or movement.direction not in INFORMATIVE_TYPES:
                continue
            if movement.amount is None or movement.date is None or not movement.currency:
                continue
            document_id = item.document_id
            if document_id not in contributions:
                contributions[document_id] = connection.execute(
                    "SELECT c.field_name,c.value_text FROM import_contributions c JOIN positions p "
                    "ON p.position_id=substr(c.field_name,10) WHERE c.import_id=? AND c.document_id IS ? "
                    "AND c.field_name LIKE 'position:%' AND c.action IN ('create','link') AND p.currency IS NOT NULL",
                    (import_id, document_id)).fetchall()
            amount = canonical_decimal(movement.amount.text)
            matches = set()
            for row in contributions[document_id]:
                signature = _signature(row["value_text"])
                if signature is None or signature.get("currency") != movement.currency \
                        or signature.get("effective_date") != movement.date.isoformat() \
                        or signature.get("amount") is None or canonical_decimal(signature["amount"]) != amount:
                    continue
                if movement.account_id and signature.get("account_id") != movement.account_id:
                    continue
                matches.add(row["field_name"][len("position:"):])
            if len(matches) != 1:
                bump("Buchungsart nicht eindeutig zuordenbar")
                continue
            position_id = next(iter(matches))
            existing = connection.execute("SELECT movement_type FROM position_cash_types WHERE position_id=?",
                                          (position_id,)).fetchone()
            if existing is None:
                connection.execute(
                    "INSERT INTO position_cash_types(position_id,movement_type,import_id,document_id,source_kind,recorded_at) "
                    "VALUES(?,?,?,?,?,?)", (position_id, movement.direction, import_id, document_id or None, source_kind, now))
                bump("Buchungsart ergänzt")
            elif existing["movement_type"] == movement.direction:
                bump("Buchungsart bereits gleich")
            else:
                bump("Buchungsart abweichend")
    return counts


def cash_types_by_event(connection, event_ids) -> dict[str, frozenset[str]]:
    """Buchungsarten je Vorgang aus nicht zurückgenommenen Importen."""
    result: dict[str, set[str]] = {}
    ids = list(event_ids)
    for index in range(0, len(ids), 500):
        chunk = ids[index:index + 500]
        marks = ",".join("?" for _ in chunk)
        for row in connection.execute(
                f"SELECT p.event_id,t.movement_type FROM position_cash_types t JOIN positions p ON p.position_id=t.position_id "
                f"JOIN imports i ON i.import_id=t.import_id WHERE p.event_id IN ({marks}) AND i.status<>'rolled_back'", chunk):
            result.setdefault(row["event_id"], set()).add(row["movement_type"])
    return {key: frozenset(value) for key, value in result.items()}
