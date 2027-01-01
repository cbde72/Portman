"""Belegte Kaufstückzahlen aus dem Baader-Perioden-Kontoauszug buchen.

Bei Wertpapierkäufen muss die Buchung genau einem Instrument und Depot zugeordnet sein.
Die Kostenbasis bleibt bis zur Abrechnung offen.

Der Parser liefert zur Auszugszeile „Krypto Kauf …“ Stück und Namen nur, wenn Stück × Kurs zur Belastung passt (±0,01)
und Kurs- und Kontowährung gleich sind. Der Adapter legt beides als Referenz ``statement_crypto_quantity`` /
``statement_crypto_name`` an den Kandidaten. Nutzerentscheidung 4. Dezember 2026: automatisch buchen.

Gebucht wird nur eindeutig, sonst bleibt die Geldbuchung unverändert (gezählt):
- Ziel ist die von diesem Import angelegte oder verknüpfte reine Geldbuchung (eine Position, Vorgangsart CASH_BOOKING).
- Bestandskonto: das einzige aktive Kryptokonto mit dem belasteten Konto als Referenzkonto.
- Instrument: das einzige Instrument der Anlageart ``crypto`` mit genau dem gedruckten Namen.
Die Buchung wird zum Kauf mit Stückposition (Buchungstag der Geldposition) und Tranche: Einstand = Belastung, Gebühr 0
(Stück × Kurs = Belastung ist belegt). Herkunft ist der Auszugsimport; seine Rücknahme entfernt die Buchung samt Stück.
Ist die Buchung schon ein Kauf (Kryptoabrechnung als Zweitbeleg), wird nur verglichen: gleiche Stückzahl im selben
Kryptokonto = „bereits gleich“, sonst „abweichend“ (keine Änderung, keine Korrekturbuchung).
V10-492: Steht schon eine Einlieferung von Hand für den Kauf, bleibt er Geldbuchung mit Hinweis statt die Stücke doppelt zu zählen.
"""
from __future__ import annotations

import json
from uuid import uuid4

from portman_v10.domain.values import canonical_decimal
from portman_v10.infrastructure.online_purchases import hold_statement_purchase

QUANTITY_REFERENCE = "statement_crypto_quantity"
NAME_REFERENCE = "statement_crypto_name"
SECURITY_QUANTITY_REFERENCE = "statement_security_quantity"
HELD_COUNT = "Stücke schon von Hand eingeliefert"


def _cash_movement(item):
    cash = [movement for movement in item.movements if movement.movement_type == "cash"]
    if len(cash) != 1:
        return None
    movement = cash[0]
    if not (movement.account_id and movement.currency and movement.amount is not None and movement.date):
        return None
    return movement


def _event_of(connection, import_id, item, movement, bank_reference=None):
    """Ereignis der Geldposition, die dieser Import für die Auszugszeile angelegt oder verknüpft hat."""
    amount = canonical_decimal(movement.amount.text)
    matches = set()
    for row in connection.execute(
            "SELECT c.event_id,c.value_text FROM import_contributions c WHERE c.import_id=? AND c.document_id IS ? "
            "AND c.field_name LIKE 'position:%' AND c.action IN ('create','link')", (import_id, item.document_id)):
        try:
            signature = json.loads(row["value_text"] or "")
        except ValueError:
            continue
        if not isinstance(signature, dict) or signature.get("amount") is None:
            continue
        if (signature.get("account_id") == movement.account_id and signature.get("currency") == movement.currency
                and signature.get("effective_date") == movement.date.isoformat()
                and canonical_decimal(signature["amount"]) == amount):
            matches.add(row["event_id"])
    if bank_reference:
        named = {event_id for event_id in matches if connection.execute(
            "SELECT 1 FROM events WHERE event_id=? AND bank_reference=? AND reference_context=?",
            (event_id, bank_reference, movement.account_id)).fetchone() is not None}
        # V10-481: Nach Abruf und Abrechnung trägt der Kauf deren Referenz. Ist er der einzige Treffer dieses Auszugs und hat
        # schon Stücke, bestätigt der Auszug ihn trotzdem; sonst fehlte dieser Nachweis nach einer Rücknahme der beiden.
        if named or len(matches) != 1 or connection.execute(
                "SELECT 1 FROM events e JOIN positions p ON p.event_id=e.event_id AND p.instrument_id IS NOT NULL "
                "WHERE e.event_id=? AND e.kind='BUY'", tuple(matches)).fetchone() is None:
            matches = named
    if len(matches) > 1 and item.purpose:
        # Am selben Tag können mehrere gleich hohe Lastschriften aus dem Auszug stammen.
        # Der übereinstimmende Buchungstext muss genau eine davon identifizieren.
        purpose = " ".join(item.purpose.split())
        matches = {event_id for event_id in matches if purpose == " ".join((connection.execute(
            "SELECT purpose FROM events WHERE event_id=?", (event_id,)).fetchone()[0] or "").split())}
    return next(iter(matches)) if len(matches) == 1 else None


def _record_quantity_source(connection, import_id, item, event_id, position, action, now):
    field_name = f"position:{position['position_id']}"
    if connection.execute(
            "SELECT 1 FROM import_contributions WHERE import_id=? AND document_id=? AND event_id=? AND field_name=?",
            (import_id, item.document_id, event_id, field_name)).fetchone() is not None:
        return
    signature = json.dumps({"account_id": position["account_id"], "currency": None, "amount": None,
                            "instrument_id": position["instrument_id"], "quantity": position["quantity_decimal"],
                            "effective_date": position["effective_date"]}, sort_keys=True)
    connection.execute(
        "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,"
        "field_name,action,value_text,created_at,source_evidence_ids_json) VALUES(?,?,?,?,'import','event',?,?,?,?,?)",
        (uuid4().hex, import_id, event_id, item.document_id, field_name, action, signature, now,
         json.dumps(item.purpose_evidence_ids)))


def keep_purchase_evidence(connection, event_ids, now: str) -> None:
    """V10-507: Jeder aktive Import, der die Stücke eines Kaufs belegt, trägt auch dessen Wertpapierzuordnung; fehlt die Buchungsart
    der Geldposition, belegt er sie ebenfalls. Sonst gingen beide mit der Rücknahme des zuerst gelesenen Belegs verloren."""
    for event_id in sorted(event_ids):
        positions = connection.execute(
            "SELECT p.position_id,p.account_id,p.currency,p.amount_decimal,p.instrument_id FROM positions p "
            "JOIN events e ON e.event_id=p.event_id AND e.kind='BUY' WHERE p.event_id=?", (event_id,)).fetchall()
        cash = [row for row in positions if row["instrument_id"] is None and row["currency"]]
        held = [row for row in positions if row["instrument_id"] is not None]
        if len(cash) != 1 or len(held) != 1 or not (cash[0]["amount_decimal"] or "").startswith("-"):
            continue
        sources = connection.execute(
            "SELECT c.import_id,c.document_id FROM import_contributions c JOIN imports i ON i.import_id=c.import_id AND i.status<>'rolled_back' "
            "WHERE c.event_id=? AND c.field_name=? AND c.action IN ('create','link') ORDER BY c.created_at,c.contribution_id",
            (event_id, f"position:{held[0]['position_id']}")).fetchall()
        for import_id in dict.fromkeys(row["import_id"] for row in sources):
            connection.execute("DELETE FROM event_instrument_attributions WHERE event_id=? AND import_id=? AND instrument_id=? "
                               "AND depot_account_id IS NULL", (event_id, import_id, held[0]["instrument_id"]))
            connection.execute(
                "INSERT OR IGNORE INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                (event_id, import_id, held[0]["account_id"], held[0]["instrument_id"]))
        if sources:
            connection.execute(
                "INSERT OR IGNORE INTO position_cash_types(position_id,movement_type,import_id,document_id,source_kind,recorded_at) "
                "VALUES(?,'SECURITY_BUY',?,?,'import',?)", (cash[0]["position_id"], sources[0]["import_id"], sources[0]["document_id"], now))


def book_statement_purchases(store, connection, import_id: str, items, now: str, *, securities=False) -> tuple[dict[str, int], set]:
    """Bucht belegte Kaufstückzahlen und liefert die berührten Bestandsreihen."""
    counts: dict[str, int] = {}
    touched: set = set()

    def bump(key):
        counts[key] = counts.get(key, 0) + 1

    for item in items:
        references = dict(item.references)
        printed = references.get(SECURITY_QUANTITY_REFERENCE if securities else QUANTITY_REFERENCE)
        name = references.get(NAME_REFERENCE)
        if not printed or (not securities and not name):
            continue
        label = "Wertpapierkauf" if securities else "Krypto-Kauf"
        movement = _cash_movement(item)
        bank_reference = references.get("bank_reference") if securities else None
        event_id = _event_of(connection, import_id, item, movement, bank_reference) if movement else None
        if event_id is None or not movement.amount.text.startswith("-"):
            bump(f"{label}: Buchung nicht eindeutig")
            continue
        quantity = canonical_decimal(printed)
        if securities:
            attributions = connection.execute(
                "SELECT DISTINCT a.depot_account_id,a.instrument_id FROM event_instrument_attributions a "
                "JOIN accounts d ON d.account_id=a.depot_account_id "
                "LEFT JOIN account_subtype_extensions ext ON ext.account_id=d.account_id "
                "WHERE a.event_id=? AND a.import_id=? AND COALESCE(ext.subtype,d.subtype)='depot'",
                (event_id, import_id)).fetchall()
            accounts, instruments = ([attributions[0][0]], [attributions[0][1]]) if len(attributions) == 1 else ([], [])
        else:
            accounts = [row[0] for row in connection.execute(
                "SELECT account_id FROM accounts WHERE kind='position' AND subtype='crypto' AND active=1 AND reference_account_id=?",
                (movement.account_id,))]
            instruments = [row[0] for row in connection.execute(
                "SELECT instrument_id FROM instruments WHERE asset_type='crypto' AND name=?", (name,))]
        event = connection.execute("SELECT kind FROM events WHERE event_id=?", (event_id,)).fetchone()
        positions = connection.execute(
            "SELECT position_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date "
            "FROM positions WHERE event_id=?", (event_id,)).fetchall()
        held = [row for row in positions if row["instrument_id"] is not None]
        if event["kind"] == "BUY" and held:
            same = (len(held) == 1 and len(accounts) == 1 and held[0]["account_id"] == accounts[0]
                    and canonical_decimal(held[0]["quantity_decimal"]) == quantity
                    and (not securities or instruments == [held[0]["instrument_id"]]))
            # V10-504: auch bei Krypto; sonst verschwänden die Stücke mit der Abrechnung, obwohl der Auszug sie noch nennt.
            if same and (securities or held[0]["instrument_id"] in instruments):
                _record_quantity_source(connection, import_id, item, event_id, held[0], "link", now)
                keep_purchase_evidence(connection, (event_id,), now)
            bump(f"{label}: Stückzahl bereits gleich" if same else f"{label}: Stückzahl abweichend")
            continue
        if event["kind"] != "CASH_BOOKING" or len(positions) != 1:
            bump(f"{label}: Buchung nicht eindeutig")
            continue
        if len(accounts) != 1:
            bump(f"{label}: kein eindeutiges Bestandskonto" if securities else "Krypto-Kauf: kein eindeutiges Kryptokonto")
            continue
        if len(instruments) != 1:
            bump(f"{label}: kein eindeutiges Instrument")
            continue
        cash = positions[0]
        account_id, instrument_id, day = accounts[0], instruments[0], cash["effective_date"]
        if hold_statement_purchase(store, connection, import_id, item.document_id, event_id, cash, "security" if securities else "crypto",
                                   quantity, instrument_id, account_id, now):
            bump(f"{label}: {HELD_COUNT}")
            continue
        position_id = uuid4().hex
        connection.execute(
            "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) "
            "VALUES(?,?,?,NULL,NULL,?,?,?)", (position_id, event_id, account_id, instrument_id, quantity, day))
        _record_quantity_source(connection, import_id, item, event_id, {
            "position_id": position_id, "account_id": account_id, "instrument_id": instrument_id,
            "quantity_decimal": quantity, "effective_date": day,
        }, "create", now)
        cost = None if securities else cash["amount_decimal"][1:]
        fee = None if securities else "0"
        cost_currency = None if securities else cash["currency"]
        connection.execute(
            "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,original_cost_decimal,"
            "cost_currency,origin_position_id,fee_decimal,fee_currency) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uuid4().hex, instrument_id, account_id, quantity, day, cost, cost_currency, position_id, fee, cost_currency))
        connection.execute("UPDATE events SET kind='BUY',revision=revision+1 WHERE event_id=?", (event_id,))
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at) "
            "VALUES(?,?,?,?,'import','event','kind','set','CASH_BOOKING','BUY',?)", (uuid4().hex, import_id, event_id, item.document_id, now))
        keep_purchase_evidence(connection, (event_id,), now)
        touched.add((account_id, f"INSTRUMENT:{instrument_id}", None, instrument_id))
        bump(f"{label}: Stückzahl aus Kontoauszug gebucht")
    return counts, touched
