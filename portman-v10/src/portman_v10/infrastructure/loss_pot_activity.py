"""Vorgänge für die Verlusttöpfe, einschließlich Buchungen mit unbekannter Steuerbasis."""
import json
from contextlib import closing
from datetime import date
from decimal import Decimal
from uuid import uuid4

from portman_v10.application.contracts import LossPotActivity
from portman_v10.domain.values import ExactValue, canonical_decimal
from portman_v10.infrastructure.ing_loss_offset_addendum import ADDENDUM, advance_components_from_addenda, record_ing_addendum
from portman_v10.infrastructure.tax_notices import EVENT_TAX_DAY, REVERSED_IN_SAME_YEAR, distinct_notices, holders, later_reversals

_KINDS = ("SELL", "REDEMPTION", "INTEREST", "DIVIDEND", "DISTRIBUTION", "INCOME", "ADVANCE_TAX")
ITEMIZED_TAX_BASES = "itemized_tax_bases"
_TAX_INFORMATION = "itemized_tax_information:"


def first_loss_pot_reference_year(store, through_year: int) -> int:
    with closing(store.connect()) as connection:
        year, = connection.execute(
            "SELECT min(s.tax_year) FROM loss_offset_statements s JOIN imports i USING(import_id) "
            "WHERE i.status='committed' AND s.tax_year<=? AND EXISTS (SELECT 1 FROM json_each(s.pots_json) p "
            "WHERE json_extract(p.value,'$.pot') IN ('STOCK_LOSSES','STOCK_BALANCE','OTHER_LOSSES','OTHER_BALANCE'))",
            (through_year,),
        ).fetchone()
    return max(1900, year) if year is not None else through_year


def _basis(values):
    """Mehrere identische Belegangaben zählen einmal. Andere Währungen oder Widersprüche bleiben offen."""
    known = {(currency, canonical_decimal(amount)) for currency, amount in values if amount is not None}
    if len(known) == 1:
        currency, amount = next(iter(known))
        if currency == "EUR":
            return ExactValue(amount)
    return None


def record_itemized_tax_bases(connection, import_id, items, now):
    """Ergänzt belegte Steuervorgänge über Referenz, Depot und ISIN, unabhängig vom Geldbetrag."""
    events, changed = set(), 0
    for item in items:
        references = dict(item.references)
        if ADDENDUM in references:
            updates, event_ids = record_ing_addendum(connection, import_id, item, now)
            changed += updates
            events.update(event_ids)
        raw = references.get(ITEMIZED_TAX_BASES)
        if not raw:
            continue
        data = json.loads(raw)
        depot = data["depot"]
        rows = data["rows"]
        for row in rows:
            if sum(other["reference"] == row["reference"] for other in rows) != 1:
                continue
            kind = row["kind"]
            amount = canonical_decimal(row["amount"])
            evidence = json.dumps(row["evidence_ids"])
            if kind in {"CORRECTION", "ADVANCE"}:
                instruments = connection.execute(
                    "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE lower(identifier_type)='isin' AND value=?", (row["isin"],)
                ).fetchall()
                if len(instruments) != 1:
                    continue
                instrument_id = instruments[0][0]
                if kind == "ADVANCE":
                    notices = connection.execute(
                        "SELECT notice_id,components_json,accrual_date FROM instrument_tax_notices "
                        "WHERE notice_kind='ADVANCE_TAX' AND document_id=? AND instrument_id=? AND tax_year=? AND (depot_account_id=? OR depot_account_id IS NULL)",
                        (item.document_id, instrument_id, int(row["date"][:4]), depot)
                    ).fetchall()
                    if notices:
                        if len(notices) == 1 and notices[0]["accrual_date"] == row["date"]:
                            components = json.loads(notices[0]["components_json"])
                            if not any(value["kind"] == "assessment_basis" and value.get("amount") is not None for value in components):
                                components.append({"category": "tax_detail", "kind": "assessment_basis", "amount": amount,
                                                   "currency": "EUR", "evidence_ids": row["evidence_ids"]})
                                connection.execute("UPDATE instrument_tax_notices SET components_json=? WHERE notice_id=?",
                                                   (json.dumps(components, sort_keys=True), notices[0]["notice_id"]))
                                changed += 1
                        continue
                key = _TAX_INFORMATION + row["reference"]
                if connection.execute(
                    "SELECT 1 FROM import_contributions c JOIN imports i USING(import_id) "
                    "WHERE c.account_id=? AND c.field_name=? AND (i.status='committed' OR c.import_id=?)", (depot, key, import_id)
                ).fetchone():
                    continue
                connection.execute(
                    "INSERT INTO import_contributions(contribution_id,import_id,account_id,document_id,source_kind,target_type,"
                    "field_name,action,value_text,created_at,source_evidence_ids_json) VALUES(?,?,?,?,'import','account',?,'link',?,?,?)",
                    (uuid4().hex, import_id, depot, item.document_id, key,
                     json.dumps({"kind": kind, "date": row["date"], "amount": amount, "instrument_id": instrument_id}), now, evidence),
                )
                changed += 1
                continue
            # Parser 0.70.0: ältere FNZ-Buchungen tragen die Referenz ohne führende Null („400…/TTMMJJJJ“).
            matches = connection.execute(
                "SELECT DISTINCT e.event_id FROM events e JOIN positions p USING(event_id) "
                "JOIN instrument_identifiers i ON i.instrument_id=p.instrument_id WHERE e.kind=? AND ltrim(e.bank_reference,'0')=ltrim(?,'0') "
                "AND p.account_id=? AND lower(i.identifier_type)='isin' AND i.value=? AND substr(e.booking_date,1,4)=?",
                (kind, row["reference"], depot, row["isin"], row["date"][:4]),
            ).fetchall()
            if len(matches) != 1:
                continue
            event_id = matches[0][0]
            additions = []
            if not connection.execute(
                "SELECT 1 FROM event_components WHERE event_id=? AND component_type='other' "
                "AND component_subtype='assessment_basis' AND amount_decimal IS NOT NULL", (event_id,)
            ).fetchone():
                additions.append(("other", "assessment_basis", amount, evidence))
            # Parser 0.70.0 (Nutzerauftrag 19.12.2026): Die Zeile belegt, dass Verlusttopf und Sparerpauschbetrag den Ertrag
            # vollständig decken → KapSt und Soli belegt 0, nur wenn der Vorgang noch keine Steuerbestandteile hat.
            if row.get("zero_tax_evidence_ids") and not connection.execute(
                "SELECT 1 FROM event_components WHERE event_id=? AND component_type='tax'", (event_id,)
            ).fetchone():
                zero_evidence = json.dumps(row["zero_tax_evidence_ids"])
                additions += [("tax", "CAPITAL_GAINS_TAX", "0", zero_evidence), ("tax", "SOLIDARITY_SURCHARGE", "0", zero_evidence)]
            for component_type, subtype, value, source in additions:
                component_id = uuid4().hex
                connection.execute(
                    "INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype,"
                    "source_evidence_ids_json) VALUES(?,?,?,?,'EUR',?,?)", (component_id, event_id, component_type, value, subtype, source),
                )
                connection.execute(
                    "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,"
                    "field_name,action,value_text,created_at,source_evidence_ids_json) VALUES(?,?,?,?,'import','event',?,'create',?,?,?)",
                    (uuid4().hex, import_id, event_id, item.document_id, f"component:{component_id}", f"{value}|EUR", now, source),
                )
            if additions:
                events.add(event_id)
                changed += 1
    return changed, events


def list_loss_pot_activity(store, year: int) -> tuple[LossPotActivity, ...]:
    result = []
    with closing(store.connect()) as connection:
        connection.execute("BEGIN")
        # Wertpapierabrechnungen und Bankstände beziehen sich auf den Geschäftstag, Erträge auf den Zufluss.
        day = EVENT_TAX_DAY
        marks = ",".join("?" for _ in _KINDS)
        events = connection.execute(
            f"SELECT e.event_id,e.kind,{day} AS day FROM events e WHERE (e.kind IN ({marks}) OR (e.kind='CASH_BOOKING' "
            "AND EXISTS (SELECT 1 FROM positions p JOIN position_cash_types ct USING(position_id) WHERE p.event_id=e.event_id "
            "AND ct.movement_type IN ('INTEREST_CREDIT','DIVIDEND_CREDIT','SECURITY_SELL')))) "
            f"AND {day} BETWEEN ? AND ? "
            "AND NOT " + REVERSED_IN_SAME_YEAR + " "
            "ORDER BY day,e.event_id", (*_KINDS, f"{year:04d}-01-01", f"{year:04d}-12-31"),
        ).fetchall()
        # Storno einer Abrechnung aus einem früheren Jahr: Es mindert den Ertrag erst jetzt (§ 43a Abs. 3 Satz 7 EStG).
        reversals = later_reversals(connection, year)
        for event, reversal in (*((row, False) for row in events), *((row, True) for row in reversals)):
            event_id = event["event_id"]
            positions = connection.execute(
                "SELECT p.account_id,p.instrument_id,ct.movement_type FROM positions p "
                "LEFT JOIN position_cash_types ct USING(position_id) WHERE p.event_id=?", (event_id,)
            ).fetchall()
            # Das Depot bestimmt bei Wertpapierbewegungen den Steuerbezug. Ein abweichendes Auszahlungskonto bleibt getrennt.
            securities = [row for row in positions if row["instrument_id"]]
            accounts = tuple(sorted({row["account_id"] for row in securities or positions}))
            instruments = tuple(sorted({row["instrument_id"] for row in securities}))
            documents = tuple(row[0] for row in connection.execute(
                "SELECT document_id FROM event_documents WHERE event_id=? ORDER BY document_id", (event_id,)))
            basis = _basis(connection.execute(
                "SELECT currency,amount_decimal FROM event_components WHERE event_id=? AND component_type='other' "
                "AND component_subtype='assessment_basis'", (event_id,)))
            if reversal:
                documents = (event["document_id"],)
                basis = ExactValue(canonical_decimal(format(-Decimal(basis.text), "f"))) if basis is not None else None
            kind = event["kind"]
            if kind == "CASH_BOOKING" and any(row["movement_type"] == "SECURITY_SELL" for row in positions):
                kind = "SELL"
            result.append(LossPotActivity(date.fromisoformat(event["reversal_day" if reversal else "day"]), kind, accounts, instruments, documents, basis))
        # Steuermitteilungen ohne eigene Buchung (fiktiver Verkauf, Korrektur, Thesaurierung) wie in den Jahressummen.
        for entry in store._tax_only_notice_entries(connection, year, None):
            if entry.offsets_missing_original:
                continue
            basis = _basis((value.currency, value.amount.text if value.amount else None) for value in entry.components
                           if value.subtype == "assessment_basis") if entry.counted else None
            result.append(LossPotActivity(entry.accrual_date, entry.notice_kind, (entry.depot_account_id,) if entry.depot_account_id else holders(connection, entry.instrument_id),
                                          (entry.instrument_id,), (entry.document_id,) if entry.document_id else (), basis))
        for notice in distinct_notices(connection.execute(
            "SELECT * FROM instrument_tax_notices WHERE notice_kind='ADVANCE_TAX' AND tax_year=? ORDER BY accrual_date,created_at,notice_id", (year,),
        )):
            components = advance_components_from_addenda(connection, notice["notice_id"], json.loads(notice["components_json"]))
            basis = _basis((row.get("currency"), row.get("amount")) for row in components if row.get("kind") == "assessment_basis")
            day = date.fromisoformat(notice["accrual_date"]) if notice["accrual_date"] else None
            result.append(LossPotActivity(day, "ADVANCE", (notice["depot_account_id"],) if notice["depot_account_id"] else holders(connection, notice["instrument_id"]),
                                          (notice["instrument_id"],), (notice["document_id"],) if notice["document_id"] else (), basis))
        for row in connection.execute(
            # 19.12.2026 (Ladezeit /neu/analyse?tab=steuern): Die Belegstellen schreibt nur record_itemized_tax_bases als
            # Kontobeitrag ohne Buchung; die beiden Bedingungen nutzen den Index statt alle Beiträge je Jahr zu lesen.
            "SELECT c.account_id,c.document_id,c.value_text FROM import_contributions c JOIN imports i USING(import_id) "
            "WHERE c.target_type='account' AND c.event_id IS NULL AND i.status='committed' AND c.field_name LIKE ? "
            "AND substr(json_extract(CASE WHEN json_valid(c.value_text) THEN c.value_text END,'$.date'),1,4)=? "
            "ORDER BY c.created_at,c.contribution_id", (_TAX_INFORMATION + "%", f"{year:04d}"),
        ):
            proof = json.loads(row["value_text"])
            day = date.fromisoformat(proof["date"])
            if proof["kind"] == "ADVANCE" and any(
                entry.kind == "ADVANCE" and entry.day == day and row["account_id"] in entry.account_ids
                and proof["instrument_id"] in entry.instrument_ids for entry in result
            ):
                continue
            result.append(LossPotActivity(day, proof["kind"], (row["account_id"],), (proof["instrument_id"],),
                                          (row["document_id"],), ExactValue(proof["amount"])))
    return tuple(result)
