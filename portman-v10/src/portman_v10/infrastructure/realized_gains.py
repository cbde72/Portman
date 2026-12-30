"""Übersicht realisierte Gewinne: Verkäufe je Depot mit FIFO-Einstand aus den Kaufposten (23. November 2026).

Gelesen wird nur; die FIFO-Regel steht in ``domain.realized``. Die Zuordnung wird bei jeder Abfrage aus Kaufposten,
Überträgen, Kapitalmaßnahmen und Verkäufen neu gebildet, damit nachgereichte Kaufposten sofort wirken.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from portman_v10.application.contracts import (
    ApplicationError, ErrorCode, RealizedGain, RealizedGainLot, RealizedGainTotal, RealizedGainsReport,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.realized import ZERO, DepotLotFifo, FifoLot
from portman_v10.infrastructure.lot_openings import opening_days
from portman_v10.infrastructure.manual_amounts import unique_printed_settlement

SALE_KINDS = ("SELL", "REDEMPTION")
_ACCOUNT_FEES = ("account_fee", "vl_contract_fee")  # Entgelt für Depot oder Vertrag, keine Verkaufskosten
_ACTION_KINDS = ("capital_split", "capital_reverse_split", "capital_exchange", "capital_merger")


def _amount(text):
    return RationalAmount.from_decimal(text) if text is not None else None


def _day(text) -> date:
    return date.fromisoformat(text) if text else date.min


def costs_before_spin_off(connection, instrument_id: str):
    """V10-473: Eine Abspaltung setzt die Kosten der Quelltranche herab. Für Tage davor gelten die Kosten vor der Maßnahme.

    Ergebnis: Funktion (Tranche, Tag) → Tranche mit den an diesem Tag gültigen Kosten; ``None`` als Tag = heute."""
    changes: dict[str, list] = defaultdict(list)
    for row in connection.execute(
            "SELECT s.lot_id,s.original_cost_decimal,s.cost_currency,s.original_fee_decimal,s.original_fee_currency,e.booking_date "
            "FROM corporate_action_lot_sources s JOIN events e ON e.event_id=s.event_id "
            "WHERE e.kind='capital_spin_off' AND s.instrument_id=? ORDER BY e.booking_date,e.event_id", (instrument_id,)):
        changes[row["lot_id"]].append((date.fromisoformat(row["booking_date"]), row))

    def valid(row, day: date):
        for changed_on, before in changes.get(row["lot_id"], ()):
            if day < changed_on:
                return {**{key: row[key] for key in row.keys()}, "original_cost_decimal": before["original_cost_decimal"],
                        "cost_currency": before["cost_currency"], "fee_decimal": before["original_fee_decimal"],
                        "fee_currency": before["original_fee_currency"]}
        return row

    valid.days = {lot_id: tuple(day for day, _row in entries) for lot_id, entries in changes.items()}
    return valid


def _lot(row) -> FifoLot:
    from portman_v10.infrastructure.sqlite_store import SQLiteStore

    return FifoLot(row["lot_id"], date.fromisoformat(row["acquired_on"]) if row["acquired_on"] else None,
                   RationalAmount.from_decimal(row["original_quantity_decimal"]), SQLiteStore._lot_cost(row),
                   SQLiteStore._lot_fee(row) if row["fee_currency"] else None, SQLiteStore._lot_cost_currency(row),
                   date.fromisoformat(row["opening_on"]) if row["opening_on"] else None)


def _proceeds(connection, event_id: str, sale_positions: int):
    """Gutschrift, Steuern, Verkaufskosten, Erlös, Währung und ggf. Grund für Unsicherheit/Unbekannt."""
    if sale_positions != 1:
        return None, None, None, None, None, "unknown", "Mehrere Wertpapiere in einem Vorgang; Gutschrift nicht aufteilbar."
    cash = connection.execute("SELECT currency,amount_decimal FROM positions WHERE event_id=? AND currency IS NOT NULL",
                              (event_id,)).fetchall()
    fee_sale = False
    if not cash:
        # Ohne Geldbuchung gilt der eindeutige gedruckte Abrechnungsbetrag, wie bei Kapital und Rendite: 0,00 bei einem
        # Stückabgang für Entgelt oder Steuer, sonst eine Auszahlung, die der Kontoauszug bucht (V10-437: FNZ-Fondsauflösung).
        printed = unique_printed_settlement(connection.execute(
            "SELECT component_type,component_subtype,currency,amount_decimal FROM event_components WHERE event_id=?",
            (event_id,)).fetchall())
        if printed is not None:
            cash = [{"amount_decimal": printed[0], "currency": printed[1]}]
            fee_sale = _amount(printed[0]) == ZERO
    currencies = {row["currency"] for row in cash}
    if not cash or len(currencies) != 1 or any(row["amount_decimal"] is None for row in cash):
        return None, None, None, None, None, "unknown", "Gutschrift fehlt oder liegt in mehreren Währungen vor."
    currency = currencies.pop()
    credited = sum((RationalAmount.from_decimal(row["amount_decimal"]) for row in cash), ZERO)
    components = connection.execute(
        "SELECT component_type,component_subtype,amount_decimal,currency FROM event_components WHERE event_id=? "
        "AND (component_type IN ('tax','fee') OR (component_type='other' AND component_subtype='actually_withheld_tax'))",
        (event_id,)).fetchall()
    taxes = [row for row in components if row["component_type"] == "tax"]
    fees = [row for row in components if row["component_type"] == "fee"]
    sale_fees = None
    if fees and all(row["amount_decimal"] is not None and row["currency"] == currency for row in fees):
        sale_fees = sum((RationalAmount.from_decimal(row["amount_decimal"]) for row in fees), ZERO)
    if fee_sale and sale_fees is not None and all(row["component_subtype"] in _ACCOUNT_FEES for row in fees):
        # V10-431: Anteilsverkauf für ein Depot- oder Vertragsentgelt (FNZ). Ausgezahlt wird nichts, der Erlös ist das bezahlte
        # Entgelt; es gehört nicht zu den Verkaufskosten. Ohne diese Regel zählte der ganze Einstand als Verlust.
        credited, sale_fees = sale_fees, None
    if not taxes:
        withheld = [row for row in components if row["component_type"] == "other"]
        if len(withheld) == 1 and withheld[0]["currency"] == currency and _amount(withheld[0]["amount_decimal"]) == ZERO:
            return credited, ZERO, sale_fees, credited, currency, "known", None
        return credited, None, sale_fees, credited, currency, "uncertain", \
            "Steuerabzug laut Beleg nicht erfasst; Erlös = Gutschrift."
    if any(row["amount_decimal"] is None or row["currency"] != currency for row in taxes):
        return credited, None, sale_fees, None, currency, "unknown", "Steuerabzug laut Beleg unvollständig."
    tax = sum((RationalAmount.from_decimal(row["amount_decimal"]) for row in taxes), ZERO)
    return credited, tax, sale_fees, credited + tax, currency, "known", None


def _index_quantity(connection, account_id: str, instrument_id: str, day: date):
    row = connection.execute(
        "SELECT value_decimal,completeness FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? "
        "ORDER BY as_of DESC LIMIT 1", (account_id, f"INSTRUMENT:{instrument_id}", day.isoformat())).fetchone()
    if row is None:
        return ZERO
    return _amount(row["value_decimal"]) if row["completeness"] != "unknown" else None


def _pair_operations(connection, account_id: str, instrument_id: str, sales):
    """Kaufposten und chronologische Zu- und Abgänge eines Wertpapiers in einem Depot."""
    lots = {row["lot_id"]: row for row in connection.execute(
        "SELECT l.*,o.effective_date AS opening_on,"
        "COALESCE(p.effective_date,o.effective_date,l.acquired_on,e.booking_date) AS available_on "
        "FROM acquisition_lots l LEFT JOIN positions p ON p.position_id=l.origin_position_id "
        "LEFT JOIN opening_entries o ON o.lot_id=l.lot_id LEFT JOIN events e ON e.event_id=COALESCE(p.event_id,o.event_id) "
        "WHERE l.instrument_id=? AND (l.account_id=? OR l.lot_id IN (SELECT lot_id FROM lot_allocations "
        "WHERE source_account_id=? OR destination_account_id=?))",
        (instrument_id, account_id, account_id, account_id))}
    lots = _LotsByDay(lots, costs_before_spin_off(connection, instrument_id))
    # (Tag, Rang, Art, Daten): Zugänge vor gezielten Abgängen vor Verkäufen; ein Anfangsbestand löst davor alle früheren Posten ab.
    operations = [(_day(day), -1, "reset", ("",)) for day in opening_days(connection, account_id, instrument_id)]
    for row in lots.values():
        if row["account_id"] == account_id:
            operations.append((_day(row["available_on"]), 0, "add", (row["lot_id"], row["original_quantity_decimal"])))
    for row in connection.execute(
            "SELECT a.lot_id,a.source_account_id,a.destination_account_id,a.quantity_decimal,e.booking_date "
            "FROM lot_allocations a JOIN events e ON e.event_id=a.event_id WHERE a.lot_id IN (SELECT lot_id FROM acquisition_lots "
            "WHERE instrument_id=?)", (instrument_id,)):
        if row["destination_account_id"] == account_id and row["source_account_id"] != account_id:
            operations.append((_day(row["booking_date"]), 0, "add", (row["lot_id"], row["quantity_decimal"])))
        elif row["source_account_id"] == account_id and row["destination_account_id"] not in (None, account_id):
            operations.append((_day(row["booking_date"]), 1, "remove", (row["lot_id"], row["quantity_decimal"])))
    # Verkaufsverbrauch wird unten chronologisch neu berechnet. Nur sonstige belegte Stückabgänge werden hier übernommen.
    sale_marks = ",".join("?" for _ in SALE_KINDS)
    for row in connection.execute(
            "SELECT c.lot_id,c.quantity_decimal,p.effective_date FROM lot_quantity_consumptions c "
            "JOIN positions p ON p.position_id=c.position_id JOIN events e ON e.event_id=p.event_id "
            f"WHERE p.account_id=? AND p.instrument_id=? AND e.kind NOT IN ({sale_marks})",
            (account_id, instrument_id, *SALE_KINDS)):
        operations.append((_day(row["effective_date"]), 1, "remove", (row["lot_id"], row["quantity_decimal"], "consumption")))
    marks = ",".join("?" for _ in _ACTION_KINDS)
    for row in connection.execute(
            "SELECT s.lot_id,s.allocation_quantity,e.booking_date FROM corporate_action_lot_sources s "
            f"JOIN events e ON e.event_id=s.event_id WHERE s.account_id=? AND s.instrument_id=? AND e.kind IN ({marks})",
            (account_id, instrument_id, *_ACTION_KINDS)):
        operations.append((_day(row["booking_date"]), 1, "remove", (row["lot_id"], row["allocation_quantity"])))
    for sale in sales:
        operations.append((sale["day"], 2, "sell", sale))
    for lot_id, days in lots.valid.days.items():
        if lot_id in lots:  # Die Abspaltung teilt die Kosten des Rests nach den Verkäufen des Tages.
            operations.extend((day, 3, "recost", (lot_id,)) for day in days)
    # V10-431: Am selben Tag verkauft die Bank zuerst die ganzen Stücke, danach den Bruchteil (belegt durch die
    # Bemessungsgrundlagen der ING-Abrechnungen).
    operations.sort(key=lambda item: (item[0], item[1], item[2] == "sell" and item[3]["quantity"].denominator != 1,
                                      item[3]["position_id"] if item[2] == "sell" else item[3][0]))
    return lots, operations


class _LotsByDay(dict):
    """Kaufposten eines Wertpapiers; ``at`` liefert sie mit den am Tag gültigen Kosten."""

    def __init__(self, lots, valid):
        super().__init__(lots)
        self.valid = valid

    def at(self, lot_id: str, day: date) -> FifoLot:
        return _lot(self.valid(self[lot_id], day))


def _booked_sales(connection, account_id: str, instrument_id: str, booked_by: date | None = None) -> list[dict]:
    marks = ",".join("?" for _ in SALE_KINDS)
    late = " AND (p.depot_booked_on IS NULL OR p.depot_booked_on<=?)" if booked_by is not None else ""
    sales = []
    for row in connection.execute(
            "SELECT p.event_id,p.position_id,p.quantity_decimal,p.effective_date FROM positions p JOIN events e ON e.event_id=p.event_id "
            f"WHERE e.kind IN ({marks}) AND p.account_id=? AND p.instrument_id=?{late}",
            (*SALE_KINDS, account_id, instrument_id, *((booked_by.isoformat(),) if booked_by is not None else ()))):
        quantity = _amount(row["quantity_decimal"])
        if quantity is not None and quantity < ZERO:
            sales.append({"event_id": row["event_id"], "position_id": row["position_id"], "day": _day(row["effective_date"]),
                          "quantity": ZERO - quantity})
    return sales


def sale_consumption(connection, account_id: str, instrument_id: str, as_of: date, skip_late: bool = False):
    """V10-473: Verbrauch je Kaufposten bis zum Stichtag, Verkäufe FIFO nach Verkaufstag statt nach Importreihenfolge.

    Enthält auch die übrigen gespeicherten Stückabgänge (Auslieferung, Übertrag). None = keine Verkäufe oder die Posten
    decken die Abgänge nicht; dann gilt die gespeicherte Zuordnung. ``skip_late``: Reportsicht ohne Verkäufe, die das
    Depot erst nach dem Stichtag bucht."""
    sales = [sale for sale in _booked_sales(connection, account_id, instrument_id, as_of if skip_late else None) if sale["day"] <= as_of]
    if not sales:
        return None
    lots, operations = _pair_operations(connection, account_id, instrument_id, sales)
    fifo, used = DepotLotFifo(), defaultdict(lambda: ZERO)
    for day, _rank, kind, data in operations:
        if day > as_of:
            break
        if kind == "reset":
            fifo, used = DepotLotFifo(), defaultdict(lambda: ZERO)
        elif kind == "add":
            fifo.add(lots.at(data[0], day), RationalAmount.from_decimal(data[1]))
        elif kind == "sell":
            sale = fifo.sell(data["quantity"])
            if sale.uncovered != ZERO:
                return None
            for part in sale.parts:
                used[part.lot.lot_id] += part.quantity
        elif kind == "remove" and data[0] in lots:
            quantity = RationalAmount.from_decimal(data[1])
            if not fifo.remove(data[0], quantity):
                return None
            if data[2:] == ("consumption",):
                used[data[0]] += quantity
    return dict(used)


def open_lots(connection, account_id: str, instrument_id: str, as_of: date):
    """Offene Kaufposten zum Stichtag (FIFO) und ob ein gezielter Abgang mehr verbrauchte, als vorhanden war."""
    sales = _booked_sales(connection, account_id, instrument_id)
    lots, operations = _pair_operations(connection, account_id, instrument_id, sales)
    fifo, broken = DepotLotFifo(), False
    for day, _rank, kind, data in operations:
        if day > as_of:
            break
        if kind == "reset":
            fifo, broken = DepotLotFifo(), False
        elif kind == "add":
            fifo.add(lots.at(data[0], day), RationalAmount.from_decimal(data[1]))
        elif kind == "recost":
            fifo.add(lots.at(data[0], day), ZERO)
        elif kind == "sell":
            broken = fifo.sell(data["quantity"]).uncovered != ZERO or broken
        elif data[0] in lots:
            broken = not fifo.remove(data[0], RationalAmount.from_decimal(data[1])) or broken
    return fifo.open_parts(), broken


def _pair_gains(connection, account_id: str, instrument_id: str, sales) -> list[RealizedGain]:
    lots, operations = _pair_operations(connection, account_id, instrument_id, sales)
    fifo = DepotLotFifo()
    gains: list[RealizedGain] = []
    by_day: dict[date, list[int]] = defaultdict(list)
    broken_days: set[date] = set()
    for day, _rank, kind, data in operations:
        if kind == "reset":
            fifo = DepotLotFifo()
        elif kind == "add":
            fifo.add(lots.at(data[0], day), RationalAmount.from_decimal(data[1]))
        elif kind == "recost":
            fifo.add(lots.at(data[0], day), ZERO)
        elif kind == "remove":
            if data[0] in lots and not fifo.remove(data[0], RationalAmount.from_decimal(data[1])):
                broken_days.add(day)
        else:
            allocation = fifo.sell(data["quantity"])
            credited, taxes, sale_fees, proceeds, currency, status, reason = _proceeds(
                connection, data["event_id"], data["positions_in_event"])
            cost = allocation.cost(currency)
            if allocation.uncovered != ZERO:
                status, reason = "unknown", f"{allocation.uncovered.display(6).rstrip('0').rstrip('.')} Stück ohne Kaufposten."
            elif cost is None:
                status, reason = "unknown", "Mindestens ein Kaufposten hat keinen Einstand in der Erlöswährung."
            result = proceeds - cost if proceeds is not None and cost is not None and status != "unknown" else None
            by_day[day].append(len(gains))
            gains.append(RealizedGain(
                data["event_id"], day, account_id, instrument_id, data["quantity"], currency, credited, taxes, sale_fees,
                proceeds, cost, allocation.fees(), result, status, reason,
                tuple(RealizedGainLot(part.lot.lot_id, part.lot.acquired_on, part.quantity, part.cost, part.lot.currency)
                      for part in allocation.parts),
                allocation.uncovered))
    # Bestandsprobe: Nach jedem Verkaufstag müssen die Restposten dem Bestand laut Buchungen entsprechen. Sonst gibt es
    # Stücke ohne Kaufposten (oder fehlende Abgänge) und die FIFO-Reihenfolge ist nicht gesichert.
    replay = DepotLotFifo()
    position = 0
    for day in sorted(by_day):
        while position < len(operations) and operations[position][0] <= day:
            _day_of, _rank, kind, data = operations[position]
            if kind == "reset":
                replay = DepotLotFifo()
            elif kind == "add":
                replay.add(lots.at(data[0], _day_of), RationalAmount.from_decimal(data[1]))
            elif kind == "remove" and data[0] in lots:
                replay.remove(data[0], RationalAmount.from_decimal(data[1]))
            elif kind == "sell":
                replay.sell(data["quantity"])
            position += 1
        booked = _index_quantity(connection, account_id, instrument_id, day)
        left = replay.remaining()
        problem = None
        if day in broken_days:
            problem = "Ein Übertrag oder eine Kapitalmaßnahme verbraucht mehr, als der Kaufposten noch hat."
        elif booked is None:
            problem = "Bestand laut Buchungen an diesem Tag unbekannt; FIFO-Zuordnung ungesichert."
        elif booked != left:
            problem = (f"Kaufposten nach dem Verkauf {left.display(6).rstrip('0').rstrip('.')} Stück, Bestand laut "
                       f"Buchungen {booked.display(6).rstrip('0').rstrip('.')} Stück; FIFO-Zuordnung ungesichert.")
        if problem:
            for index in by_day[day]:
                gain = gains[index]
                if gain.status == "known" or (gain.status == "uncertain" and gain.reason != problem):
                    gains[index] = _with(gain, "uncertain", problem if gain.status == "known" else f"{gain.reason} {problem}")
    return gains


def _with(gain: RealizedGain, status: str, reason: str) -> RealizedGain:
    from dataclasses import replace

    return replace(gain, status=status, reason=reason)


def get_realized_gains(store, year: int | None = None, account_ids: tuple[str, ...] = ()) -> RealizedGainsReport:
    if year is not None and not 1900 <= year <= 9999:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Jahr ungültig")
    connection = store.connect()
    try:
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        depots = {row[0] for row in connection.execute("SELECT account_id FROM accounts WHERE kind='position'")}
        unknown = [value for value in account_ids if value not in depots and connection.execute(
            "SELECT 1 FROM accounts WHERE account_id=?", (value,)).fetchone() is None]
        if unknown:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden")
        chosen = depots & set(account_ids) if account_ids else depots
        marks = ",".join("?" for _ in SALE_KINDS)
        rows = connection.execute(
            "SELECT p.event_id,p.position_id,p.account_id,p.instrument_id,p.quantity_decimal,p.effective_date,"
            "(SELECT count(*) FROM positions q WHERE q.event_id=p.event_id AND q.instrument_id IS NOT NULL) AS positions_in_event "
            f"FROM positions p JOIN events e ON e.event_id=p.event_id WHERE e.kind IN ({marks}) AND p.instrument_id IS NOT NULL",
            SALE_KINDS).fetchall()
        pairs: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for row in rows:
            quantity = _amount(row["quantity_decimal"])
            if row["account_id"] not in chosen or quantity is None or not quantity < ZERO:
                continue
            pairs[(row["account_id"], row["instrument_id"])].append({
                "event_id": row["event_id"], "position_id": row["position_id"], "day": _day(row["effective_date"]),
                "quantity": ZERO - quantity, "positions_in_event": row["positions_in_event"]})
        items = []
        for (account_id, instrument_id), sales in sorted(pairs.items()):
            items.extend(_pair_gains(connection, account_id, instrument_id, sales))
    finally:
        connection.close()
    years = tuple(sorted({item.sale_date.year for item in items}, reverse=True))
    if year is not None:
        items = [item for item in items if item.sale_date.year == year]
    items.sort(key=lambda item: (item.sale_date, item.account_id, item.instrument_id, item.event_id), reverse=True)
    totals = {}
    for item in items:
        if item.currency is None:
            continue
        bucket = totals.setdefault(item.currency, [ZERO, ZERO, ZERO, ZERO, ZERO, 0, 0])
        if item.status != "known" or item.result is None:
            bucket[6] += 1
            continue
        bucket[0] += item.proceeds
        bucket[1] += item.cost
        bucket[2] += item.result
        if ZERO < item.result:
            bucket[3] += item.result
        else:
            bucket[4] += item.result
        bucket[5] += 1
    return RealizedGainsReport(
        year, tuple(account_ids), revision, years, tuple(items),
        tuple(RealizedGainTotal(currency, *values) for currency, values in sorted(totals.items())))
