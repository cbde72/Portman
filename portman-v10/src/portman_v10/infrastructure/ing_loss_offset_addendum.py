"""Ordnet belegte ING-Einzelvorgänge zu, ohne Geld- oder Depotbuchungen anzulegen."""

import json
import re
from collections import Counter
from uuid import uuid4

from portman_v10.domain.values import canonical_decimal

ADDENDUM = "ing_loss_offset_items"
ADVANCE_BASIS = "ing_advance_basis:"


def _account(connection, identifier_type, identifier, kind):
    rows = connection.execute(
        "SELECT DISTINCT a.account_id,a.reference_account_id FROM account_identifiers ai JOIN accounts a USING(account_id) "
        "WHERE ai.identifier_type=? AND ai.value=? AND a.kind=? AND lower(trim(a.institution))='ing'",
        (identifier_type, identifier, kind),
    ).fetchall()
    return tuple(rows[0]) if len(rows) == 1 else (None, None)


def _security(connection, wkn):
    rows = connection.execute(
        "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE lower(identifier_type)='wkn' AND value=?", (wkn,)
    ).fetchall()
    if len(rows) != 1:
        return None, (wkn,)
    instrument = rows[0][0]
    names = (wkn, *(r[0] for r in connection.execute(
        "SELECT DISTINCT value FROM instrument_identifiers WHERE instrument_id=? AND lower(identifier_type)='isin'", (instrument,))))
    return instrument, names


def _event_matches(connection, row, account, cash_account, instrument, names):
    kind, booked = row["kind"], row["date"]
    if kind == "INTEREST":
        return connection.execute(
            "SELECT DISTINCT e.event_id FROM events e JOIN positions p USING(event_id) "
            "JOIN position_cash_types ct USING(position_id) WHERE p.account_id=? "
            "AND p.currency='EUR' AND ct.movement_type='INTEREST_CREDIT' AND (e.booking_date=? OR e.value_date=?) "
            "AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL", (account, booked, booked, canonical_decimal(row["amount"])),
        ).fetchall()
    if kind == "SELL":
        if not instrument:
            return ()
        return connection.execute(
            "SELECT DISTINCT e.event_id FROM events e JOIN positions p USING(event_id) WHERE e.kind='SELL' "
            "AND e.bank_reference=? AND p.account_id=? AND p.instrument_id=? AND substr(e.booking_date,1,4)=?",
            (row["reference"], account, instrument, str(row["tax_year"])),
        ).fetchall()
    candidates = connection.execute(
        "SELECT e.event_id,e.purpose,e.original_text,p.account_id,p.instrument_id FROM events e JOIN positions p USING(event_id) "
        "WHERE e.kind IN ('DIVIDEND','DISTRIBUTION') AND (e.booking_date=? OR e.value_date=?) "
        "AND p.account_id IN (?,?) AND NOT EXISTS "
        "(SELECT 1 FROM dividend_reversal_links r WHERE r.original_event_id=e.event_id)",
        (booked, booked, account, cash_account),
    ).fetchall()
    security = re.compile(r"(?<![A-Z0-9])(?:" + "|".join(map(re.escape, names)) + r")(?![A-Z0-9])", re.IGNORECASE)
    return tuple((event_id,) for event_id in sorted({
        r[0] for r in candidates if (instrument and r[3] == account and r[4] == instrument)
        or (r[3] == cash_account and security.search(f"{r[1] or ''} {r[2] or ''}"))
    }))


def _record_notice_basis(connection, item, import_id, now, row, account, instrument, amount, evidence):
    if not instrument:
        return False
    notices = connection.execute(
        "SELECT n.notice_id,n.components_json FROM instrument_tax_notices n JOIN imports i USING(import_id) "
        "WHERE i.status='committed' AND n.notice_kind='ADVANCE_TAX' AND n.depot_account_id=? AND n.instrument_id=? AND n.tax_year=?",
        (account, instrument, row["tax_year"]),
    ).fetchall()
    matching = []
    for notice_id, raw in notices:
        parts = json.loads(raw)
        taxable = {canonical_decimal(p["amount"]) for p in parts if p["kind"] == "taxable_amount"
                   and p.get("currency") == "EUR" and p.get("amount") is not None}
        if taxable == {amount}:
            matching.append((notice_id, parts))
    if len(matching) != 1:
        return False
    notice_id, parts = matching[0]
    if any(p["kind"] == "assessment_basis" and p.get("amount") is not None for p in parts):
        return False
    return _record_account_proof(connection, item, import_id, now, account, ADVANCE_BASIS + notice_id, amount, evidence)


def _record_account_proof(connection, item, import_id, now, account, field, value, evidence):
    if connection.execute(
        "SELECT 1 FROM import_contributions c JOIN imports i USING(import_id) WHERE c.account_id=? AND c.document_id=? "
        "AND c.field_name=? AND (i.status='committed' OR c.import_id=?)", (account, item.document_id, field, import_id),
    ).fetchone():
        return False
    connection.execute(
        "INSERT INTO import_contributions(contribution_id,import_id,account_id,document_id,source_kind,target_type,"
        "field_name,action,value_text,created_at,source_evidence_ids_json) VALUES(?,?,?,?,'import','account',?,'link',?,?,?)",
        (uuid4().hex, import_id, account, item.document_id, field, value, now, evidence),
    )
    return True


def record_ing_addendum(connection, import_id, item, now):
    rows = json.loads(dict(item.references)[ADDENDUM])
    keys = [(r["kind"], r["date"], r["wkn"], r["depot_number"], r["account_number"], r["reference"]) for r in rows]
    counts = Counter(keys)
    changed, events = 0, set()
    for key, row in zip(keys, rows):
        if counts[key] != 1:
            continue
        if row["kind"] == "INTEREST":
            account, cash_account = _account(connection, "account_number", row["account_number"], "cash")
        else:
            account, cash_account = _account(connection, "depot_number", row["depot_number"], "position")
        if not account:
            continue
        amount = canonical_decimal(row["amount"])
        evidence = json.dumps(row["evidence_ids"])
        instrument, names = _security(connection, row["wkn"]) if row["wkn"] else (None, ())
        if row["kind"] == "ADVANCE":
            changed += _record_notice_basis(connection, item, import_id, now, row, account, instrument, amount, evidence)
            continue
        matches = _event_matches(connection, row, account, cash_account, instrument, names)
        if len(matches) != 1:
            continue
        event_id = matches[0][0]
        if connection.execute(
            "SELECT 1 FROM event_components WHERE event_id=? AND component_type='other' "
            "AND component_subtype='assessment_basis' AND amount_decimal IS NOT NULL", (event_id,),
        ).fetchone():
            continue
        component_id = uuid4().hex
        connection.execute(
            "INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype,"
            "source_evidence_ids_json) VALUES(?,?,'other',?,'EUR','assessment_basis',?)", (component_id, event_id, amount, evidence),
        )
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,"
            "field_name,action,value_text,created_at,source_evidence_ids_json) VALUES(?,?,?,?,'import','event',?,'create',?,?,?)",
            (uuid4().hex, import_id, event_id, item.document_id, f"component:{component_id}", f"{amount}|EUR", now, evidence),
        )
        changed += 1
        events.add(event_id)
    return changed, events


def advance_components_from_addenda(connection, notice_id, components):
    if any(p.get("kind") == "assessment_basis" and p.get("amount") is not None for p in components):
        return components
    values = connection.execute(
        "SELECT c.value_text,c.source_evidence_ids_json FROM import_contributions c JOIN imports i USING(import_id) "
        "WHERE i.status='committed' AND c.field_name=?", (ADVANCE_BASIS + notice_id,),
    ).fetchall()
    if not values or len({r[0] for r in values}) != 1:
        return components
    evidence = list(dict.fromkeys(ev for _, raw in values for ev in json.loads(raw)))
    return [p for p in components if p.get("kind") != "assessment_basis"] + [
        {"category": "tax_detail", "kind": "assessment_basis", "amount": values[0][0], "currency": "EUR", "evidence_ids": evidence}
    ]
