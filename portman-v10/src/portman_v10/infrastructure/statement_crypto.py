"""Parserauftrag 4.71: Krypto-Kauf laut Baader-Perioden-Kontoauszug mit gedruckter Stückzahl buchen.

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
"""
from __future__ import annotations

import json
from uuid import uuid4

from portman_v10.domain.values import canonical_decimal

QUANTITY_REFERENCE = "statement_crypto_quantity"
NAME_REFERENCE = "statement_crypto_name"


def _cash_movement(item):
    cash = [movement for movement in item.movements if movement.movement_type == "cash"]
    if len(cash) != 1:
        return None
    movement = cash[0]
    if not (movement.account_id and movement.currency and movement.amount is not None and movement.date):
        return None
    return movement


def _event_of(connection, import_id, item, movement):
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
    return next(iter(matches)) if len(matches) == 1 else None


def book_statement_crypto_purchases(connection, import_id: str, items, now: str) -> tuple[dict[str, int], set]:
    """Bucht die Stückzahl belegter Krypto-Käufe; Rückgabe: Zählung und berührte Bestandsreihen (Bestandsindex)."""
    counts: dict[str, int] = {}
    touched: set = set()

    def bump(key):
        counts[key] = counts.get(key, 0) + 1

    for item in items:
        references = dict(item.references)
        printed, name = references.get(QUANTITY_REFERENCE), references.get(NAME_REFERENCE)
        if not printed or not name:
            continue
        movement = _cash_movement(item)
        event_id = _event_of(connection, import_id, item, movement) if movement else None
        if event_id is None or not movement.amount.text.startswith("-"):
            bump("Krypto-Kauf: Buchung nicht eindeutig")
            continue
        quantity = canonical_decimal(printed)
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
                    and canonical_decimal(held[0]["quantity_decimal"]) == quantity)
            bump("Krypto-Kauf: Stückzahl bereits gleich" if same else "Krypto-Kauf: Stückzahl abweichend")
            continue
        if event["kind"] != "CASH_BOOKING" or len(positions) != 1:
            bump("Krypto-Kauf: Buchung nicht eindeutig")
            continue
        if len(accounts) != 1:
            bump("Krypto-Kauf: kein eindeutiges Kryptokonto")
            continue
        if len(instruments) != 1:
            bump("Krypto-Kauf: kein eindeutiges Instrument")
            continue
        cash = positions[0]
        account_id, instrument_id, day = accounts[0], instruments[0], cash["effective_date"]
        position_id = uuid4().hex
        connection.execute(
            "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) "
            "VALUES(?,?,?,NULL,NULL,?,?,?)", (position_id, event_id, account_id, instrument_id, quantity, day))
        signature = json.dumps({"account_id": account_id, "currency": None, "amount": None, "instrument_id": instrument_id,
                                "quantity": quantity, "effective_date": day}, sort_keys=True)
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
            "VALUES(?,?,?,?,'import','event',?,'create',?,?)",
            (uuid4().hex, import_id, event_id, item.document_id, f"position:{position_id}", signature, now))
        cost = cash["amount_decimal"][1:]
        connection.execute(
            "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,original_cost_decimal,"
            "cost_currency,origin_position_id,fee_decimal,fee_currency) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uuid4().hex, instrument_id, account_id, quantity, day, cost, cash["currency"], position_id, "0", cash["currency"]))
        connection.execute("UPDATE events SET kind='BUY',revision=revision+1 WHERE event_id=?", (event_id,))
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at) "
            "VALUES(?,?,?,?,'import','event','kind','set','CASH_BOOKING','BUY',?)", (uuid4().hex, import_id, event_id, item.document_id, now))
        connection.execute(
            "INSERT OR IGNORE INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
            (event_id, import_id, account_id, instrument_id))
        touched.add((account_id, f"INSTRUMENT:{instrument_id}", None, instrument_id))
        bump("Krypto-Kauf: Stückzahl aus Kontoauszug gebucht")
    return counts, touched
