"""Parserauftrag 4.55 (Nutzerentscheidung 25. November 2026 „Vollständig“): Verlustverrechnung bankneutral.

Der Adapter legt jede vom Parser gelieferte Verlustverrechnung (ING), Steuerausgleichsrechnung (Baader) bzw. jeden
Jahresstand einer Steuermitteilung (comdirect, ING, Baader) als Informationskandidat mit den Belegangaben ab; die
Übernahme speichert ihn in derselben Transaktion. Die Werte sind kumulierte Bankstände: sie werden nie summiert, nur
angezeigt. Fehlende Angaben bleiben unbekannt (``None``), nie 0. Rücknahme über den Import (Abfragen sehen nur
übernommene Importe; ``ON DELETE CASCADE`` beim Löschen).
"""
from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256

LOSS_OFFSET_REFERENCE = "loss_offset_json"


def _text(value) -> str | None:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and value and value not in {"UNKNOWN", "NOT_FOUND", "NOT_APPLICABLE"}:
        return value
    return None


def statement_payload(statement, account_id: str | None, depot_account_id: str | None) -> str:
    """Belegangaben einer Verlustverrechnung als JSON-Referenz des Informationskandidaten."""
    return json.dumps({
        "statement_id": statement.statement_id,
        "bank": statement.bank_id,
        "source": statement.source.value,
        "tax_year": statement.tax_year,
        "as_of": statement.as_of.isoformat(),
        "value_date": _text(statement.value_date),
        "reference": _text(statement.reference),
        "account_reference": _text(statement.account_iban) or _text(statement.account_number),
        "account_id": account_id,
        "depot_account_id": depot_account_id,
        "refund_total": _text(statement.refund_total),
        "currency": statement.currency,
        "pots": [{"pot": state.pot.value, "before": _text(state.before), "after": _text(state.after)} for state in statement.pots],
        "taxes": [{"kind": tax.kind, "holder": tax.holder, "share": _text(tax.share), "before": _text(tax.before),
                   "after": _text(tax.after), "refund": _text(tax.refund)} for tax in statement.taxes],
        "evidence_ids": list(statement.evidence_ids),
    }, sort_keys=True, ensure_ascii=False)


def record_loss_offsets(connection, import_id: str, items, *, enrich: bool = False) -> int:
    """Speichert die Verlustverrechnungen übernommener Informationskandidaten (in der Übernahmetransaktion)."""
    now = datetime.now().astimezone().isoformat()
    count = 0
    for item in items:
        payload = dict(item.references).get(LOSS_OFFSET_REFERENCE)
        if not payload:
            continue
        data = json.loads(payload)
        accounts = {row[0] for row in connection.execute(
            "SELECT account_id FROM accounts WHERE account_id IN (?,?)", (data.get("account_id"), data.get("depot_account_id")))}
        inserted = connection.execute(
            "INSERT OR IGNORE INTO loss_offset_statements(record_id,import_id,document_id,statement_id,bank,source,tax_year,as_of,"
            "value_date,reference,account_id,depot_account_id,account_reference,refund_total_decimal,currency,pots_json,taxes_json,"
            "evidence_ids_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sha256(f"{import_id}:{data['statement_id']}".encode()).hexdigest()[:32], import_id, item.document_id or None,
             data["statement_id"], data["bank"], data["source"], int(data["tax_year"]), data["as_of"], data.get("value_date"),
             data.get("reference"), data.get("account_id") if data.get("account_id") in accounts else None,
             data.get("depot_account_id") if data.get("depot_account_id") in accounts else None, data.get("account_reference"),
             _canonical(data.get("refund_total")), data.get("currency") or "EUR",
             json.dumps(data.get("pots", []), sort_keys=True), json.dumps(data.get("taxes", []), sort_keys=True),
             json.dumps(data.get("evidence_ids", [])), now))
        count += inserted.rowcount
        if enrich and not inserted.rowcount:
            row = connection.execute(
                "SELECT record_id,pots_json,value_date,evidence_ids_json,account_id,depot_account_id FROM loss_offset_statements "
                "WHERE import_id=? AND document_id=? AND statement_id=? AND bank=? AND source=? AND tax_year=? AND as_of=? AND currency=?",
                (import_id, item.document_id, data["statement_id"], data["bank"], data["source"],
                 int(data["tax_year"]), data["as_of"], data.get("currency") or "EUR"),
            ).fetchone()
            if row is not None and _enrich_loss_offset(connection, row, data, accounts):
                count += 1
    return count


def _enrich_loss_offset(connection, row, data, accounts) -> bool:
    """Bewahrt bekannte Referenzwerte und ergänzt nur fehlende Felder desselben Bankstands."""
    pots = {pot["pot"]: pot for pot in json.loads(row["pots_json"])}
    original = json.dumps(list(pots.values()), sort_keys=True)
    for incoming in data.get("pots", ()):
        pot = pots.setdefault(incoming["pot"], {"pot": incoming["pot"], "before": None, "after": None})
        if any(pot.get(field) is not None and incoming.get(field) is not None
               and _canonical(pot[field]) != _canonical(incoming[field]) for field in ("before", "after")):
            continue
        for field in ("before", "after"):
            if pot.get(field) is None:
                pot[field] = incoming.get(field)
    updated = json.dumps(list(pots.values()), sort_keys=True)
    value_date = row["value_date"] or data.get("value_date")
    # V10-492: Konto und Depot, die erst ein neuerer Parser erkennt, werden nachgetragen; vorhandene bleiben.
    owners = tuple(row[key] or (data.get(key) if data.get(key) in accounts else None) for key in ("account_id", "depot_account_id"))
    if updated == original and value_date == row["value_date"] and owners == (row["account_id"], row["depot_account_id"]):
        return False
    sources = tuple(dict.fromkeys((*json.loads(row["evidence_ids_json"]), *data.get("evidence_ids", ()))))
    connection.execute("UPDATE loss_offset_statements SET pots_json=?,value_date=?,evidence_ids_json=?,account_id=?,depot_account_id=? WHERE record_id=?",
                       (updated, value_date, json.dumps(sources), *owners, row["record_id"]))
    return True


def _canonical(value: str | None) -> str | None:
    from portman_v10.domain.values import canonical_decimal
    return canonical_decimal(value) if value is not None else None


def list_loss_offsets(connection, tax_year: int):
    """Verlustverrechnungen eines Steuerjahres aus übernommenen Importen; derselbe Bankvorgang (statement_id) einmal,
    aus dem zuletzt übernommenen Import. Sortiert nach Bank, Stichtag, Erfassung."""
    from portman_v10.application.contracts import LossOffsetPotRecord, LossOffsetRecord, LossOffsetTaxRecord
    from portman_v10.domain.values import ExactValue

    def exact(value):
        return ExactValue(_canonical(value)) if value is not None else None

    rows = connection.execute(
        "SELECT s.* FROM loss_offset_statements s JOIN imports i ON i.import_id=s.import_id AND i.status='committed' "
        "WHERE s.tax_year=? ORDER BY s.statement_id, i.started_at DESC, s.created_at DESC", (tax_year,)).fetchall()
    latest = {}
    for row in rows:
        latest.setdefault(row["statement_id"], row)
    records = []
    for row in sorted(latest.values(), key=lambda value: (value["bank"], value["as_of"], value["created_at"], value["record_id"])):
        records.append(LossOffsetRecord(
            row["record_id"], row["import_id"], row["document_id"], row["bank"], row["source"], row["tax_year"],
            date.fromisoformat(row["as_of"]), date.fromisoformat(row["value_date"]) if row["value_date"] else None,
            row["reference"], row["account_id"], row["depot_account_id"], row["account_reference"],
            exact(row["refund_total_decimal"]), row["currency"],
            tuple(LossOffsetPotRecord(value["pot"], exact(value.get("before")), exact(value.get("after")))
                  for value in json.loads(row["pots_json"])),
            tuple(LossOffsetTaxRecord(value["kind"], int(value.get("holder") or 0), exact(value.get("share")), exact(value.get("before")),
                                      exact(value.get("after")), exact(value.get("refund")))
                  for value in json.loads(row["taxes_json"]))))
    return tuple(records)
