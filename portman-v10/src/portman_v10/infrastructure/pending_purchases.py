"""V10-475: Käufe, deren Abrechnung vorliegt, deren Belastung die Bank aber noch nicht gebucht hat.

Quelle sind offene Belege (``document_assignments``). Sie werden nur gelesen: Es entsteht keine Buchung, Kontostand und
Stückbestand bleiben unverändert. Der Einstand folgt derselben Regel wie bei der späteren Buchung (``_purchase_lot_cost``).
"""
from datetime import date, timedelta
from decimal import Decimal
from itertools import combinations

from portman_v10.application.contracts import PendingPurchase
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import compare_decimal_text
from portman_v10.infrastructure.online_purchases import lag_options

_BOOKED_DAYS = 10
_MAX_OPEN = 8
_SETTLEMENT_DAYS = 60  # so lange vor der angekündigten Belastung kann der Handelstag höchstens liegen
DEBIT_DELAY_DAYS = 10  # so spät nach dem angekündigten Tag darf der Umsatz der Bank noch fehlen (V10-478)


def pending_purchases(store, connection, as_of, account_ids=()):
    """Offene Kaufabrechnungen mit Handelstag bis ``as_of``; nur eindeutig lesbare, noch nicht gebuchte Käufe."""
    result, seen, booked = [], set(), []
    for row in connection.execute(
            "SELECT document_id,candidate_json FROM document_assignments WHERE status='open' AND kind='BUY' "
            "AND match_amount LIKE '-%' AND julianday(match_date)<=julianday(?)+? ORDER BY match_date,assignment_id",
            (as_of.isoformat(), _SETTLEMENT_DAYS)).fetchall():
        item = store._decode_assignment_item(row["candidate_json"])
        cash = [value for value in item.movements if value.movement_type == "cash"]
        stock = [value for value in item.movements if value.movement_type == "quantity"]
        if len(cash) != 1 or len(stock) != 1:
            continue
        cash, stock = cash[0], stock[0]
        if (cash.amount is None or not cash.currency or not stock.account_id or not stock.instrument_id or stock.amount is None
                or stock.date is None or stock.date > as_of or compare_decimal_text(stock.amount.text, "0") <= 0
                or (account_ids and stock.account_id not in account_ids)):
            continue
        key = (stock.account_id, stock.instrument_id, stock.date, stock.amount.text, cash.amount.text, item.references)
        around = [(stock.date + timedelta(days=offset)).isoformat() for offset in (-_BOOKED_DAYS, _BOOKED_DAYS)]
        if key in seen:
            continue
        seen.add(key)
        # V10-480: Stücke, die schon eine andere Abrechnung mit anderem Handelstag trägt, gehören nicht zu diesem Kauf.
        booked.extend((abs((date.fromisoformat(position["effective_date"]) - stock.date).days), len(result), position["position_id"])
                      for position in connection.execute(
            "SELECT p.position_id,p.effective_date FROM positions p WHERE p.account_id=? AND p.instrument_id=? "
            "AND p.quantity_decimal=? COLLATE PORTMAN_DECIMAL AND p.effective_date BETWEEN ? AND ? AND (p.effective_date=? OR NOT EXISTS "
            "(SELECT 1 FROM document_assignments a WHERE a.assigned_event_id=p.event_id AND a.status='assigned' AND a.kind='BUY'))",
            (stock.account_id, stock.instrument_id, stock.amount.text, *around, stock.date.isoformat())))
        cost, fee = store._purchase_lot_cost(item, cash.amount.text, cash.currency)
        result.append(PendingPurchase(stock.account_id, stock.instrument_id, stock.date, stock.amount, cash.amount,
                                      cash.currency, cost, fee, row["document_id"], cash.account_id, cash.date))
    done, used = set(), set()
    for _distance, index, position_id in sorted(booked):  # je gebuchter Stückposition höchstens eine Abrechnung, die nächste zuerst
        if index not in done and position_id not in used:
            done.add(index)
            used.add(position_id)
    return tuple(item for index, item in enumerate(result) if index not in done)


def _held_before(connection, account_id, instrument_id, as_of, first_trade):
    """V10-478: Bestand ohne die offenen Käufe: (sicherer Wert, mögliche Werte bei nachhinkendem Bestand) oder None.

    Sonst könnten gleich viele alte Stücke mit unbekanntem Einstand die Kosten der neuen Abrechnung erhalten. Maßstab ist
    der letzte vollständige Depotbestand vor dem Handelstag, fortgeschrieben mit den seitdem gebuchten Bewegungen."""
    report = connection.execute(
        "SELECT s.report_id,s.as_of FROM depot_report_snapshots s WHERE s.depot_account_id=? AND s.complete=1 AND s.as_of<? "
        "ORDER BY s.as_of DESC,s.report_id DESC LIMIT 1", (account_id, first_trade.isoformat())).fetchone()
    if report is None:
        return None
    rows = [*connection.execute("SELECT quantity_decimal FROM depot_report_positions WHERE report_id=? AND instrument_id=?",
                                (report["report_id"], instrument_id)),
            *connection.execute("SELECT quantity_decimal FROM positions WHERE account_id=? AND instrument_id=? AND effective_date>? "
                                "AND effective_date<=?", (account_id, instrument_id, report["as_of"], as_of.isoformat()))]
    if any(row[0] is None for row in rows):
        return None
    held = sum((RationalAmount.from_decimal(row[0]) for row in rows), RationalAmount(0))
    # Der Bestand kann eine Buchung um wenige Tage verpassen oder vorwegnehmen.
    moves = [(row[0], Decimal(row[1])) for row in connection.execute(
        "SELECT effective_date,quantity_decimal FROM positions WHERE account_id=? AND instrument_id=? AND quantity_decimal IS NOT NULL "
        "AND effective_date<=?", (account_id, instrument_id, as_of.isoformat()))]
    return held, {*(held + RationalAmount.from_decimal(format(value, "f")) for value in lag_options(moves, report["as_of"]))}


def with_pending_cost(store, connection, account_id, instrument_id, as_of, quantity, pending):
    """(Einstand, Währung, Gebühren, enthaltene Abrechnungen) des Bestands laut Bank: gebuchte Tranchen plus offene Abrechnungen.

    Nur wenn genau eine Auswahl der offenen Abrechnungen ``quantity`` ergibt und alle Kosten in einer Währung bekannt sind,
    sonst None. V10-480: Die Bank kann von mehreren offenen Käufen erst einen Teil im Bestand zeigen."""
    if quantity is None or not 0 < len(pending) <= _MAX_OPEN:
        return None
    before = _held_before(connection, account_id, instrument_id, as_of, min(item.trade_date for item in pending))
    if before is None:
        return None
    choices = [chosen for count in range(len(pending) + 1) for chosen in combinations(pending, count)]
    rest = {chosen: quantity - sum((RationalAmount.from_decimal(item.quantity.text) for item in chosen), RationalAmount(0))
            for chosen in choices}
    found = [chosen for chosen in choices if rest[chosen] == before[0]] or [chosen for chosen in choices if rest[chosen] in before[1]]
    if len(found) != 1 or not found[0]:
        return None
    pending, booked = found[0], rest[found[0]]
    if booked.numerator < 0 or any(item.cost is None for item in pending) or len({item.currency for item in pending}) != 1:
        return None
    currency = pending[0].currency
    cost, fees = RationalAmount(0), RationalAmount(0)
    if booked.numerator:
        cost, cost_currency, status, fees, fee_currency = store._fifo_cost_basis(connection, account_id, instrument_id, as_of, booked)
        if status != "known" or cost_currency != currency:
            return None
        fees = fees if fee_currency == currency else None
    elif connection.execute("SELECT 1 FROM acquisition_lots WHERE account_id=? AND instrument_id=? AND (acquired_on IS NULL OR acquired_on>=?) "
                            "LIMIT 1", (account_id, instrument_id, min(item.trade_date for item in pending).isoformat())).fetchone():
        return None
    for item in pending:
        cost += RationalAmount.from_decimal(item.cost.text)
        fees = fees + RationalAmount.from_decimal(item.fee.text) if fees is not None and item.fee is not None else None
    return cost, currency, fees, pending


def without_pending(changes, pending):
    """Stückänderungen laut Bank, die keine offene Abrechnung erklärt; sonst stünde derselbe Kauf zweimal da.

    ``pending`` enthält nur kürzliche Käufe, die auch selbst angezeigt werden; ein Kauf nach der Änderung erklärt sie nicht."""
    result = []
    for change in changes:
        values = [RationalAmount.from_decimal(item.quantity.text) for item in pending
                  if (item.depot_account_id, item.instrument_id) == (change.depot_account_id, change.instrument_id)
                  and item.trade_date <= change.as_of]
        quantity = RationalAmount.from_decimal(change.quantity.text)
        if not values or quantity not in (*values, sum(values, RationalAmount(0))):
            result.append(change)
    return tuple(result)


def expected_debit(item, day):
    """Ob der Umsatz der Bank am ``day`` noch fehlen darf; danach ist die Lücke eine echte Abweichung."""
    return (day - (item.debit_date or item.trade_date)).days <= DEBIT_DELAY_DAYS


def recent(pending, as_of, days):
    return tuple(item for item in pending if (as_of - item.trade_date).days < days)
