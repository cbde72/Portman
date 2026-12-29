"""Kreditkarte ausgleichen (V10-413): Lesen, Buchen, Verknüpfen und Zurücknehmen; Zuordnung in application/card_settlement.py.

Zahlungen werden an der vollständigen Kartennummer im Buchungstext erkannt; sie wird nicht angezeigt. Eine
Gegenbuchung ist eine gewöhnliche manuelle Geldbuchung mit fester Kennung je Zahlung und damit gegen Doppelbuchung
geschützt. Alle gewählten Zahlungen werden in einer Transaktion gebucht oder gar nicht."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

from portman_v10.application.card_settlement import (CREDIT_DAYS, CardCredit, CardPayment, CardSettlement, CardSettlementPlan, CardStatement, card_numbers, is_card_payment_text, match_payments,
                                                     statement_fits)
from portman_v10.application.contracts import ApplicationError, CashFlowClassificationInput, ErrorCode, ManualCashBookingInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.manual_cash_bookings import EVENT_PREFIX, delete_booking, insert_booking

BOOKING_PREFIX = "karte-"
CARD_HANDLERS = frozenset({("miles-and-more.kreditkarte", "umsatzabrechnung")})
ZERO = Decimal(0)


def _booking_id(payment_event_id: str) -> str:
    return BOOKING_PREFIX + sha256(payment_event_id.encode("utf-8")).hexdigest()[:32]


def settlement_credit_targets(connection, item, handlers=CARD_HANDLERS) -> list[dict]:
    """V10-447: Vom Kartenausgleich gebuchte Gutschriften, die diese Zeile der Kartenabrechnung belegt.

    Der Ausgleich bucht am Zahltag des Girokontos, die Abrechnung nennt den Umsatztag der Karte bis CREDIT_DAYS später."""
    movements = [value for value in item.movements if value.movement_type == "cash"]
    if (item.kind != "CASH_BOOKING" or (item.plugin_id, item.handler_id) not in handlers or len(movements) != 1
            or not is_card_payment_text(item.purpose, item.original_text, item.counterparty)):
        return []
    value = movements[0]
    if not value.account_id or not value.currency or value.amount is None or value.date is None or value.amount.text.startswith("-"):
        return []
    prefix = EVENT_PREFIX + BOOKING_PREFIX
    return [dict(row) for row in connection.execute(
        "SELECT e.event_id,(SELECT count(*) FROM event_documents d WHERE d.event_id=e.event_id AND d.document_id<>?) documents FROM events e "
        "JOIN positions p ON p.event_id=e.event_id WHERE substr(e.event_id,1,?)=? AND p.account_id=? AND p.currency=? "
        "AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL AND p.effective_date BETWEEN ? AND ? ORDER BY e.event_id",
        (item.document_id, len(prefix), prefix, value.account_id, value.currency, value.amount.text,
         (value.date - timedelta(days=CREDIT_DAYS)).isoformat(), value.date.isoformat()))]


def _text(row) -> str:
    return " ".join((row["purpose"] or row["counterparty"] or "").split()).casefold()


def _revision(connection) -> int:
    return connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]


def _decided(event: str) -> str:
    """Verknüpfte oder vom Nutzer bewusst eingeordnete Buchung."""
    return (f"EXISTS (SELECT 1 FROM cash_flow_classifications c WHERE c.event_id={event} "
            "AND (c.linked_event_id IS NOT NULL OR (c.source_kind='manual' AND c.classification<>'unknown')))")


_SINGLE = "(SELECT count(*) FROM positions s WHERE s.event_id=e.event_id)=1"


def _payments(connection, account, numbers) -> list:
    text = "coalesce(e.original_text,'')||'|'||coalesce(e.counterparty,'')||'|'||coalesce(e.purpose,'')"
    for space in ("' '", "char(10)", "char(13)", "char(9)"):   # Auszüge trennen Nummern durch Leerzeichen und Umbrüche
        text = f"replace({text},{space},'')"
    found = " OR ".join(["instr(x.text,?)>0"] * len(numbers))
    return connection.execute(
        "SELECT x.*,(SELECT c.linked_event_id FROM cash_flow_classifications c WHERE c.event_id=x.event_id AND c.linked_event_id IS NOT NULL LIMIT 1) linked "
        f"FROM (SELECT e.event_id,p.account_id,a.name,p.effective_date,p.amount_decimal,{_decided('e.event_id')} decided,{text} text "
        "FROM events e JOIN positions p ON p.event_id=e.event_id JOIN accounts a ON a.account_id=p.account_id "
        f"WHERE e.kind='CASH_BOOKING' AND a.kind='cash' AND a.account_id<>? AND p.currency=? AND p.amount_decimal LIKE '-%' "
        f"AND p.effective_date IS NOT NULL AND {_SINGLE}) x WHERE {found} ORDER BY x.effective_date,x.event_id",
        (account.account_id, account.currency, *numbers)).fetchall()


def _statements(connection, account) -> list[CardStatement]:
    """Saldo je Abrechnung = gedruckter Saldoübertrag + Umsätze; der Übertrag steht auch ohne eigene Eröffnungsbuchung im Beleg."""
    totals: dict[str, list] = {}
    for row in connection.execute(
            "SELECT DISTINCT d.document_id,p.position_id,p.effective_date,p.amount_decimal FROM positions p JOIN events e ON e.event_id=p.event_id "
            "JOIN event_documents d ON d.event_id=e.event_id WHERE p.account_id=? AND p.currency=? AND e.kind='CASH_BOOKING' "
            "AND p.amount_decimal IS NOT NULL AND p.effective_date IS NOT NULL", (account.account_id, account.currency)):
        entry = totals.setdefault(row["document_id"], [row["effective_date"], ZERO])
        entry[0], entry[1] = max(entry[0], row["effective_date"]), entry[1] + Decimal(row["amount_decimal"])
    for row in connection.execute(
            "SELECT DISTINCT b.document_id,b.opening_balance_decimal FROM report_section_balances b JOIN imports i ON i.import_id=b.import_id "
            "AND i.status='committed' WHERE b.account_id=? AND b.currency=?", (account.account_id, account.currency)):
        if row["document_id"] in totals:
            totals[row["document_id"]][1] += Decimal(row["opening_balance_decimal"])
    return sorted((CardStatement(key, date.fromisoformat(day), balance) for key, (day, balance) in totals.items()), key=lambda item: (item.day, item.document_id))


def _plan(store, connection, account_id: str) -> CardSettlementPlan:
    row = connection.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
    account = store._account_from_row(connection, row) if row else None
    if account is None or account.subtype != "credit_card":
        raise ApplicationError(ErrorCode.NOT_FOUND, "Kreditkartenkonto nicht gefunden")
    numbers = card_numbers(account)
    cards = connection.execute(
        f"SELECT e.event_id,e.kind,e.purpose,e.original_text,e.counterparty,p.effective_date,p.amount_decimal,{_SINGLE} single,{_decided('e.event_id')} decided FROM positions p "
        "JOIN events e ON e.event_id=p.event_id WHERE p.account_id=? AND p.currency=? AND p.amount_decimal IS NOT NULL AND p.effective_date IS NOT NULL",
        (account_id, account.currency)).fetchall()
    stand = connection.execute("SELECT value_decimal,completeness FROM balance_index WHERE account_id=? AND asset_key=? ORDER BY as_of DESC LIMIT 1",
                               (account_id, f"CURRENCY:{account.currency}")).fetchone()
    balance = Decimal(stand["value_decimal"]) if stand and stand["completeness"] == "complete" and stand["value_decimal"] is not None else None
    rows = _payments(connection, account, numbers) if numbers else []
    statements = _statements(connection, account)
    bookings = {item["event_id"]: item for item in cards if item["kind"] == "CASH_BOOKING"}
    first = min((item["effective_date"] for item in bookings.values()), default=None)

    settled, payments, earlier = [], [], 0
    open_statements = list(statements)
    for item in rows:
        payment = CardPayment(item["event_id"], item["account_id"], item["name"], date.fromisoformat(item["effective_date"]), -Decimal(item["amount_decimal"]))
        if item["linked"] in bookings:
            own = item["linked"].startswith(EVENT_PREFIX + BOOKING_PREFIX)
            statement = next((entry for entry in open_statements if own and statement_fits(payment, entry)), None)
            if statement is not None:
                open_statements.remove(statement)
            day = statement.day if statement else date.fromisoformat(bookings[item["linked"]]["effective_date"])
            settled.append(CardSettlement(payment, "book" if own else "link", day, item["linked"], statement.document_id if statement else None))
        elif item["decided"]:
            continue
        elif first is None or item["effective_date"] < first:
            earlier += 1
        else:
            payments.append(payment)
    # Derselbe Text wie bei einem Einkauf auf dieser Karte: Erstattung dieses Händlers.
    merchants = {_text(item) for item in bookings.values() if item["amount_decimal"].startswith("-")} - {""}
    credits = [CardCredit(key, date.fromisoformat(item["effective_date"]), Decimal(item["amount_decimal"]),
                          True if key.startswith(EVENT_PREFIX) else False if _text(item) in merchants
                          else is_card_payment_text(item["purpose"], item["original_text"], item["counterparty"]) or None)
               for key, item in bookings.items()
               if item["single"] and not item["decided"] and not item["amount_decimal"].startswith("-")]
    proposals, unmatched = match_payments(payments, credits, [item for item in open_statements if item.balance < 0])
    used = {item.document_id for item in proposals if item.kind == "book"}
    after = None if balance is None else balance + sum((item.payment.amount for item in proposals if item.kind == "book"), ZERO)
    return CardSettlementPlan(
        account_id, account.name, account.currency, bool(numbers), proposals, tuple(settled), unmatched, earlier,
        tuple(item for item in open_statements if item.balance < 0 and item.document_id not in used) if numbers else (),
        balance, after, _revision(connection))


def plan_card_settlement(store, account_id: str) -> CardSettlementPlan:
    connection = store.connect()
    try:
        connection.execute("BEGIN")
        return _plan(store, connection, account_id)
    finally:
        connection.close()


def _state(connection, event_id: str) -> dict | None:
    row = connection.execute("SELECT classification,source_kind,linked_event_id,revision FROM cash_flow_classifications WHERE event_id=? "
                             "AND source_kind='manual'", (event_id,)).fetchone()
    return dict(row) if row else None


def _link(store, connection, left: str, right: str, revision: int) -> None:
    store._validate_cash_flow_classification(connection, CashFlowClassificationInput(left, "internal_transfer", revision, right))
    for event_id, other in ((left, right), (right, left)):
        before = _state(connection, event_id)
        connection.execute("DELETE FROM cash_flow_classifications WHERE event_id=? AND source_kind='manual'", (event_id,))
        number = connection.execute("SELECT COALESCE(MAX(revision),0)+1 FROM cash_flow_classifications WHERE event_id=?", (event_id,)).fetchone()[0]
        connection.execute("INSERT INTO cash_flow_classifications(classification_id,event_id,classification,linked_event_id,source_kind,revision) "
                           "VALUES(?,?,'internal_transfer',?,'manual',?)", (uuid4().hex, event_id, other, number))
        connection.execute("UPDATE events SET revision=revision+1 WHERE event_id=?", (event_id,))
        store._record_manual_change(connection, revision, "cash_flow_classification", event_id, "update" if before else "decision", before, _state(connection, event_id))


def _checked_revision(connection, expected: int) -> None:
    if _revision(connection) != expected:
        raise ApplicationError(ErrorCode.STALE_REVISION, "Die Daten wurden inzwischen geändert. Bitte die Liste neu prüfen.")


def settle_card(store, account_id: str, payment_event_ids: tuple[str, ...], expected_data_revision: int) -> int:
    """Bucht und verknüpft die gewählten Vorschläge; liefert ihre Anzahl."""
    chosen = set(payment_event_ids)
    with store.transaction() as connection:
        _checked_revision(connection, expected_data_revision)
        plan = _plan(store, connection, account_id)
        items = [item for item in plan.proposals if item.payment.event_id in chosen]
        if len(items) != len(chosen):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Eine gewählte Zahlung lässt sich nicht mehr eindeutig zuordnen. Es wurde nichts gebucht.")
        if not items:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Es ist keine Zahlung ausgewählt.")
        revision = store._bump_metadata_revision(connection)
        for item in items:
            credit = item.credit_event_id
            if item.kind == "book":
                credit = insert_booking(store, connection, ManualCashBookingInput(
                    _booking_id(item.payment.event_id), account_id, item.payment.day, ExactValue(format(item.payment.amount, "f")), plan.currency,
                    expected_data_revision, f"Ausgleich der Kartenabrechnung bis {item.day:%d.%m.%Y}", item.payment.account_name), revision)
            _link(store, connection, item.payment.event_id, credit, revision)
        store._refresh_balance_index_assets(connection, {(account_id, f"CURRENCY:{plan.currency}", plan.currency, None)}, revision)
        return len(items)


def unsettle_card(store, account_id: str, payment_event_id: str, expected_data_revision: int) -> None:
    """Löst eine Zuordnung; eine von settle_card gebuchte Gutschrift wird wieder entfernt, außer eine Abrechnung belegt sie."""
    with store.transaction() as connection:
        _checked_revision(connection, expected_data_revision)
        plan = _plan(store, connection, account_id)
        item = next((item for item in plan.settled if item.payment.event_id == payment_event_id), None)
        if item is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Diese Zuordnung gibt es nicht mehr.")
        pair = (item.payment.event_id, item.credit_event_id)
        states = {event_id: _state(connection, event_id) for event_id in pair}
        if any(state is None for state in states.values()):
            raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT, "Diese Verknüpfung stammt aus einem Beleg und lässt sich hier nicht lösen.")
        revision = store._bump_metadata_revision(connection)
        for event_id, before in states.items():
            connection.execute("DELETE FROM cash_flow_classifications WHERE event_id=? AND source_kind='manual'", (event_id,))
            connection.execute("UPDATE events SET revision=revision+1 WHERE event_id=?", (event_id,))
            store._record_manual_change(connection, revision, "cash_flow_classification", event_id, "delete", before, None)
        printed = connection.execute("SELECT c.import_id,c.document_id FROM import_contributions c JOIN imports i ON i.import_id=c.import_id "
                                     "WHERE c.event_id=? AND i.status='committed' LIMIT 1", (item.credit_event_id,)).fetchone()
        if printed and item.credit_event_id.startswith(EVENT_PREFIX + BOOKING_PREFIX):
            # V10-447: Ab jetzt trägt allein die Abrechnung diese Gutschrift; mit ihrer Rücknahme entfällt sie.
            connection.execute("UPDATE import_contributions SET source_kind='import',import_id=?,document_id=? WHERE event_id=? "
                               "AND source_kind='manual' AND field_name='event' AND action='create'",
                               (printed["import_id"], printed["document_id"], item.credit_event_id))
        if item.kind == "book" and not printed:
            delete_booking(store, connection, item.credit_event_id[len(EVENT_PREFIX):], revision)
            store._refresh_balance_index_assets(connection, {(account_id, f"CURRENCY:{plan.currency}", plan.currency, None)}, revision)


__all__ = ["plan_card_settlement", "settle_card", "unsettle_card"]
