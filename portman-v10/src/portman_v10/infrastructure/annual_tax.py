"""Baader-Prüfbefund B6 (11. Dezember 2026): Jahressummen laut Bank aus der Erträgnisaufstellung (Summennachweis).

Der Adapter legt jede vom Parser gelieferte Jahressumme als Informationskandidat mit den Belegangaben ab; die Übernahme
speichert sie in derselben Transaktion. Bankwerte werden nie summiert und nie gebucht, nur angezeigt und im Kern mit den
Portman-Summen abgeglichen. Nicht gedruckte Zeilen fehlen (unbekannt, nie 0). Rücknahme über den Import.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from hashlib import sha256

from portman_v10.infrastructure.loss_offsets import _canonical, _text

ANNUAL_TAX_REFERENCE = "annual_tax_json"


def statement_payload(statement, depot_account_id: str | None) -> str:
    """Belegangaben einer Jahressumme als JSON-Referenz des Informationskandidaten."""
    return json.dumps({
        "statement_id": statement.statement_id,
        "bank": statement.bank_id,
        "tax_year": statement.tax_year,
        "period_start": statement.period_start.isoformat(),
        "period_end": statement.period_end.isoformat(),
        "depot_reference": _text(statement.depot_number),
        "depot_account_id": depot_account_id,
        # P5 (14.12.2026): belegte Kundennummer (Renault, Bank of Scotland: Bescheinigung je Kunde, ohne Depot).
        "customer_reference": _text(getattr(statement, "customer_number", None)),
        "currency": statement.currency,
        "values": [{"key": value.key, "amount": _text(value.amount), "label": value.label,
                    "form_line": value.form_line if isinstance(value.form_line, int) else None,
                    "evidence_ids": list(value.evidence_ids)} for value in statement.values],
        "evidence_ids": list(statement.evidence_ids),
    }, sort_keys=True, ensure_ascii=False)


def record_annual_tax_statements(connection, import_id: str, items) -> int:
    """Speichert die Jahressummen übernommener Informationskandidaten (in der Übernahmetransaktion)."""
    now = datetime.now().astimezone().isoformat()
    count = 0
    for item in items:
        payload = dict(item.references).get(ANNUAL_TAX_REFERENCE)
        if not payload:
            continue
        data = json.loads(payload)
        depot = data.get("depot_account_id")
        if depot and connection.execute("SELECT 1 FROM accounts WHERE account_id=?", (depot,)).fetchone() is None:
            depot = None
        values = [dict(value, amount=_canonical(value.get("amount"))) for value in data.get("values", [])]
        connection.execute(
            "INSERT OR IGNORE INTO annual_tax_statements(record_id,import_id,document_id,statement_id,bank,tax_year,period_start,"
            "period_end,depot_account_id,depot_reference,currency,values_json,evidence_ids_json,created_at,customer_reference) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sha256(f"{import_id}:{data['statement_id']}".encode()).hexdigest()[:32], import_id, item.document_id or None,
             data["statement_id"], data["bank"], int(data["tax_year"]), data["period_start"], data["period_end"], depot,
             data.get("depot_reference"), data.get("currency") or "EUR", json.dumps(values, sort_keys=True, ensure_ascii=False),
             json.dumps(data.get("evidence_ids", [])), now, data.get("customer_reference")))
        count += 1
    return count


def complete_annual_tax_statements(connection, import_id: str, items) -> int:
    """Deka D7 (13. Dezember 2026): Nachauswertung – Zeilen, die ein neuerer Parser in einer bereits gespeicherten
    Jahressumme desselben Imports und Vorgangs zusätzlich findet (z. B. die Kirchensteuer der Deka-Bescheinigung), werden
    ergänzt. Vorhandene Werte bleiben unverändert, auch wenn der Parser jetzt anders liest (kein stilles Überschreiben).
    P5 (14.12.2026): eine noch fehlende belegte Kundennummer wird ebenso nachgetragen (nie überschrieben).
    Liefert die Anzahl ergänzter Jahressummen."""
    count = 0
    for item in items:
        payload = dict(item.references).get(ANNUAL_TAX_REFERENCE)
        if not payload:
            continue
        data = json.loads(payload)
        record_id = sha256(f"{import_id}:{data['statement_id']}".encode()).hexdigest()[:32]
        row = connection.execute("SELECT values_json,evidence_ids_json,customer_reference FROM annual_tax_statements "
                                 "WHERE record_id=?", (record_id,)).fetchone()
        if row is None:
            continue
        customer = data.get("customer_reference")
        if customer and row[2] is None:
            connection.execute("UPDATE annual_tax_statements SET customer_reference=? WHERE record_id=?", (customer, record_id))
            count += 1
        stored = json.loads(row[0])
        known = {value["key"] for value in stored}
        added = [dict(value, amount=_canonical(value.get("amount"))) for value in data.get("values", [])
                 if value["key"] not in known]
        if not added:
            continue
        evidence = list(json.loads(row[1] or "[]"))
        evidence += [eid for value in added for eid in value.get("evidence_ids", []) if eid not in evidence]
        connection.execute("UPDATE annual_tax_statements SET values_json=?,evidence_ids_json=? WHERE record_id=?",
                           (json.dumps([*stored, *added], sort_keys=True, ensure_ascii=False), json.dumps(evidence), record_id))
        count += 1
    return count


def list_annual_tax_statements(connection, tax_year: int, account_ids: tuple[str, ...] | None = None):
    """Jahressummen eines Steuerjahres aus übernommenen Importen; derselbe Bankvorgang (statement_id) einmal, aus dem
    zuletzt übernommenen Import. Mit ``account_ids`` nur die Jahressummen dieser Depots (ohne Depotzuordnung keine).

    P5 (14.12.2026): Eine Jahressumme ohne Depot, aber mit belegter Kundennummer gehört zu ``account_ids``, wenn eines
    dieser Konten die Kennung ``customer_number`` mit diesem Wert trägt. ``covers_subject`` ist wahr, wenn alle Konten
    sie tragen: Die Bescheinigung gilt dann genau für diesen Steuerbezug und ist abgleichbar."""
    from portman_v10.application.contracts import AnnualTaxRecord, AnnualTaxValueRecord
    from portman_v10.domain.values import ExactValue

    rows = connection.execute(
        "SELECT s.* FROM annual_tax_statements s JOIN imports i ON i.import_id=s.import_id AND i.status='committed' "
        "WHERE s.tax_year=? ORDER BY s.statement_id, i.started_at DESC, s.created_at DESC", (tax_year,)).fetchall()
    latest = {}
    for row in rows:
        latest.setdefault(row["statement_id"], row)
    customers = {}
    if account_ids is not None:
        for account_id in account_ids:
            customers[account_id] = {row[0] for row in connection.execute(
                "SELECT value FROM account_identifiers WHERE account_id=? AND lower(identifier_type)='customer_number'",
                (account_id,))}
    records = []
    for row in sorted(latest.values(), key=lambda value: (value["bank"], value["depot_reference"] or "", value["record_id"])):
        customer = row["customer_reference"]
        covers = False
        if account_ids is not None and row["depot_account_id"] not in account_ids:
            holders = [account_id for account_id, values in customers.items() if customer in values]
            if row["depot_account_id"] is not None or not customer or not holders:
                continue
            covers = len(holders) == len(account_ids)
        records.append(AnnualTaxRecord(
            row["record_id"], row["import_id"], row["document_id"], row["bank"], row["tax_year"],
            date.fromisoformat(row["period_start"]), date.fromisoformat(row["period_end"]), row["depot_account_id"],
            row["depot_reference"], row["currency"],
            tuple(AnnualTaxValueRecord(value["key"], ExactValue(value["amount"]), value.get("label") or value["key"],
                                       value.get("form_line"))
                  for value in json.loads(row["values_json"]) if value.get("amount") is not None),
            customer, covers))
    return tuple(records)
