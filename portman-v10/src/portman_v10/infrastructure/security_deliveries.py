"""V10-209: Ein-/Auslieferungen und Überträge zwischen eigenen Depots nachträglich einbuchen.

Reine Stückvorgänge ohne Geld. Einlieferung legt eine Tranche (Lot) mit optionalen Anschaffungsdaten an; Auslieferung
und Übertrag verbrauchen vorhandene Tranchen FIFO (``lot_quantity_consumptions``), ein Übertrag legt im Zieldepot
Tranchen mit übernommenem Anschaffungsdatum und anteiligen Kosten an. Ohne Tranchendeckung bleibt der Rest ohne
Kosten (unbekannt). Bestandsindex, Datenrevision und Änderungsprotokoll werden atomar fortgeschrieben.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from uuid import uuid4

from portman_v10.application.contracts import ApplicationError, ErrorCode, SecurityDelivery, SecurityDeliveryInput
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.lot_openings import LOT_ORDER_DAY_SQL, SUPERSEDED_LOT_SQL

KIND_EVENT = {"inbound": "DELIVERY_INBOUND", "outbound": "DELIVERY_OUTBOUND", "transfer": "DEPOT_TRANSFER"}
EVENT_KIND = {value: key for key, value in KIND_EVENT.items()}
_ZERO = RationalAmount(0)
_SQL_EVENT_EXCLUSION_LIMIT = 900
_ROLLBACK_EXCLUDED_EVENTS = "rollback_excluded_events"


def _prepare_rollback_exclusions(connection, events):
    """Große Rücknahmemengen temporär ablegen, statt SQLite-Parameterlimits zu überschreiten."""
    connection.execute(f"CREATE TEMP TABLE IF NOT EXISTS {_ROLLBACK_EXCLUDED_EVENTS}(event_id TEXT PRIMARY KEY)")
    connection.execute(f"DELETE FROM {_ROLLBACK_EXCLUDED_EVENTS}")
    connection.executemany(f"INSERT OR IGNORE INTO {_ROLLBACK_EXCLUDED_EVENTS}(event_id) VALUES(?)",
                           ((event_id,) for event_id in events))


def _event_exclusion(connection, events, column):
    if not events:
        return "", ()
    if len(events) > _SQL_EVENT_EXCLUSION_LIMIT:
        # removal_conflicts bereitet die Tabelle einmal für die komplette Rücknahmevorschau vor.
        return (f" AND NOT EXISTS (SELECT 1 FROM {_ROLLBACK_EXCLUDED_EVENTS} excluded "
                f"WHERE excluded.event_id={column})"), ()
    return f" AND {column} NOT IN ({','.join('?' for _ in events)})", tuple(events)


def _event_id(delivery_id: str) -> str:
    return f"delivery-{delivery_id}"


def _decimal_text(store, value: RationalAmount) -> str:
    return store._rational_decimal_text(value)


def _next_report_day(connection, account_id: str, day: str) -> str | None:
    """Stichtag des nächsten vollständigen Reports des Depots nach ``day`` (oder None)."""
    row = connection.execute(
        "SELECT min(as_of) FROM depot_report_snapshots WHERE depot_account_id=? AND complete=1 AND as_of>?",
        (account_id, day)).fetchone()
    return row[0] if row is not None else None


def _index_quantity(connection, account_id: str, instrument_id: str, day: str, *, after: bool = False):
    """Gebuchter Bestand laut Index am Tag bzw. (after=True) die späteren berechneten Indexpunkte.

    Ein vollständiger Report ist der belegte Bestand an seinem Stichtag und setzt die Fortschreibung neu; ein Vorgang
    davor ändert Indexpunkte ab diesem Report nicht. Sie werden daher nicht geprüft (Auftrag 4.42: der spätere
    Finanzreport enthält den Abgang bereits)."""
    key = f"INSTRUMENT:{instrument_id}"
    if after:
        until = _next_report_day(connection, account_id, day)
        rows = connection.execute(
            "SELECT * FROM balance_index WHERE account_id=? AND asset_key=? AND as_of>? AND (? IS NULL OR as_of<?) "
            "ORDER BY as_of", (account_id, key, day, until, until)).fetchall()
        return [_quantity(row) for row in rows]
    row = connection.execute(
        "SELECT * FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? ORDER BY as_of DESC LIMIT 1",
        (account_id, key, day)).fetchone()
    return _quantity(row) if row is not None else _ZERO


def _quantity(row):
    if row is None or row["completeness"] != "complete":
        return None
    if row["value_rational"] is not None:
        return RationalAmount.from_storage_text(row["value_rational"])
    return RationalAmount.from_decimal(row["value_decimal"]) if row["value_decimal"] is not None else None


def _report_on_day(connection, account_id: str, day: str) -> bool:
    """Vollständiger Report des Depots genau an diesem Tag (Bewegungen am Stichtag zählen zum Report)."""
    return connection.execute("SELECT 1 FROM depot_report_snapshots WHERE depot_account_id=? AND complete=1 AND as_of=? LIMIT 1",
                              (account_id, day)).fetchone() is not None


def _available(connection, account_id: str, instrument_id: str, day: str) -> RationalAmount | None:
    """Bestand, aus dem am Tag geliefert wird.

    Liegt am Tag ein vollständiger Report vor, enthält er den Vorgang bereits (Datenregel: Bewegungen am Stichtag zählen
    zum Report); maßgeblich ist dann der Bestand am Vortag. Sonst der gebuchte Bestand am Tag."""
    if _report_on_day(connection, account_id, day):
        previous = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        if connection.execute("SELECT 1 FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? LIMIT 1",
                              (account_id, f"INSTRUMENT:{instrument_id}", previous)).fetchone() is None:
            return None  # Prüfbefund B9: vor dem ersten Report ist der Bestand unbekannt, nicht 0
        return _index_quantity(connection, account_id, instrument_id, previous)
    return _index_quantity(connection, account_id, instrument_id, day)


def _later_points(connection, account_id: str, instrument_id: str, day: str) -> list:
    """Spätere berechnete Indexpunkte, die der Vorgang verändert; keine, wenn ein Report am Tag den Bestand neu setzt."""
    if _report_on_day(connection, account_id, day):
        return []
    return _index_quantity(connection, account_id, instrument_id, day, after=True)


def _lots_used_after(connection, account_id: str, instrument_id: str, day: str, exclude_events=()) -> bool:
    """Hat ein Vorgang nach ``day`` bereits Tranchen dieses Depots und Wertpapiers verbraucht (FIFO-Zuordnung)?

    ``exclude_events``: Vorgänge, die in derselben Rücknahme mit entfernt werden."""
    exclude = tuple(exclude_events)
    exclusion, exclusion_values = _event_exclusion(connection, exclude, "p.event_id")
    return connection.execute(
        "SELECT 1 FROM acquisition_lots l JOIN ("
        "SELECT lot_id,position_id FROM sale_lot_allocations UNION ALL "
        "SELECT lot_id,position_id FROM lot_quantity_consumptions UNION ALL "
        "SELECT lot_id,position_id FROM lot_allocations UNION ALL "
        "SELECT lot_id,source_position_id FROM corporate_action_lot_sources) used ON used.lot_id=l.lot_id "
        "JOIN positions p ON p.position_id=used.position_id "
        "WHERE l.account_id=? AND l.instrument_id=? AND p.effective_date>?"
        + exclusion + " LIMIT 1",
        (account_id, instrument_id, day, *exclusion_values)).fetchone() is not None


def _younger_lots_used_from(connection, account_id: str, instrument_id: str, day: str, acquired_on, lot_id: str) -> bool:
    """V10-214 (Nutzerentscheidung 21. November 2026): Hat ein Vorgang ab ``day`` eine Tranche verbraucht, die in der
    FIFO-Reihenfolge (``LOT_ORDER_DAY_SQL``, lot_id) nach einer neuen Tranche mit ``acquired_on``
    und ``lot_id`` liegt? Dann hätte FIFO die neue Tranche zuerst verbraucht. Ab ``day`` (nicht danach), weil die
    Tranche wie bei der Verkaufszuordnung schon am Liefertag verfügbar ist."""
    key = acquired_on or "9999-12-31"
    return connection.execute(
        "SELECT 1 FROM acquisition_lots l JOIN ("
        "SELECT lot_id,position_id FROM sale_lot_allocations UNION ALL "
        "SELECT lot_id,position_id FROM lot_quantity_consumptions UNION ALL "
        "SELECT lot_id,position_id FROM lot_allocations UNION ALL "
        "SELECT lot_id,source_position_id FROM corporate_action_lot_sources) used ON used.lot_id=l.lot_id "
        "JOIN positions p ON p.position_id=used.position_id "
        "WHERE l.account_id=? AND l.instrument_id=? AND p.effective_date>=? "
        f"AND ({LOT_ORDER_DAY_SQL}>? OR ({LOT_ORDER_DAY_SQL}=? AND l.lot_id>?)) LIMIT 1",
        (account_id, instrument_id, day, key, key, lot_id)).fetchone() is not None


def opening_conflict(connection, account_id: str, instrument_id: str, day: str, order_day: str, lot_id: str) -> bool:
    """V10-473: Verbrauchen Vorgänge ab ``day`` Tranchen, die eine Eröffnung an diesem Tag ersetzt, oder jüngere Tranchen?"""
    return (_younger_lots_used_from(connection, account_id, instrument_id, day, order_day, lot_id)
            or opening_replaces_used(connection, account_id, instrument_id, day))


def opening_replaces_used(connection, account_id: str, instrument_id: str, day: str) -> bool:
    """Verbrauchen Vorgänge ab ``day`` Tranchen, die eine Eröffnung an diesem Tag ersetzt? V10-497: gilt auch für 0 Stück."""
    return connection.execute(
        "SELECT 1 FROM acquisition_lots l LEFT JOIN positions origin ON origin.position_id=l.origin_position_id "
        "LEFT JOIN opening_entries opening ON opening.lot_id=l.lot_id JOIN ("
        "SELECT lot_id,position_id FROM sale_lot_allocations UNION ALL "
        "SELECT lot_id,position_id FROM lot_quantity_consumptions UNION ALL "
        "SELECT lot_id,position_id FROM lot_allocations UNION ALL "
        "SELECT lot_id,source_position_id FROM corporate_action_lot_sources) used ON used.lot_id=l.lot_id "
        "JOIN positions p ON p.position_id=used.position_id WHERE l.account_id=? AND l.instrument_id=? AND p.effective_date>=? "
        "AND COALESCE(origin.effective_date,opening.effective_date,l.acquired_on)<? LIMIT 1",
        (account_id, instrument_id, day, day)).fetchone() is not None


def lots_used_after_delivery(connection, delivery_id: str, exclude_events=()) -> bool:
    """Prüfbefund B4: Haben spätere Vorgänge im Quelldepot Tranchen verbraucht, die ohne diese Aus-/Umlieferung
    anders (FIFO) zugeordnet wären?"""
    row = connection.execute("SELECT account_id,instrument_id,effective_date FROM positions WHERE position_id=?",
                             (f"{_event_id(delivery_id)}-out",)).fetchone()
    return row is not None and _lots_used_after(connection, row["account_id"], row["instrument_id"],
                                                row["effective_date"], exclude_events)


def _lot_candidates(connection, account_id: str, instrument_id: str, day: str):
    """Tranchen des Depots mit Restmenge am Tag, FIFO sortiert (gleiche Restmengenregel wie Verkaufszuordnung)."""
    rows = connection.execute(
        "SELECT l.* FROM acquisition_lots l LEFT JOIN positions origin ON origin.position_id=l.origin_position_id "
        "LEFT JOIN opening_entries opening ON opening.lot_id=l.lot_id WHERE l.account_id=? AND l.instrument_id=? "
        f"AND COALESCE(origin.effective_date,opening.effective_date,l.acquired_on)<=? AND NOT {SUPERSEDED_LOT_SQL} "
        f"ORDER BY {LOT_ORDER_DAY_SQL},l.lot_id", (account_id, instrument_id, day, day)).fetchall()
    candidates = []
    for row in rows:
        consumed = _ZERO
        for used in connection.execute(
                "SELECT a.quantity_decimal FROM lot_allocations a JOIN events e ON e.event_id=a.event_id "
                "WHERE a.lot_id=? AND e.kind<>'capital_spin_off' UNION ALL "
                "SELECT quantity_decimal FROM lot_quantity_consumptions WHERE lot_id=? UNION ALL "
                "SELECT s.allocation_quantity FROM corporate_action_lot_sources s JOIN events e ON e.event_id=s.event_id "
                "WHERE s.lot_id=? AND e.kind<>'capital_spin_off'", (row["lot_id"], row["lot_id"], row["lot_id"])):
            consumed = consumed + RationalAmount.from_decimal(used[0])
        remaining = RationalAmount.from_decimal(row["original_quantity_decimal"]) - consumed
        if _ZERO < remaining:
            candidates.append((row, remaining))
    return candidates


def record_security_delivery(store, value: SecurityDeliveryInput) -> SecurityDelivery:
    if not isinstance(value, SecurityDeliveryInput):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Lieferung hat den falschen Vertragstyp")
    with store.transaction() as connection:
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        if revision != value.expected_data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Lieferung neu prüfen")
        if value.kind == "inbound" and not value.separate_from_purchase:
            from portman_v10.infrastructure.online_purchases import booked_purchase_day
            bought = booked_purchase_day(connection, value.account_id, value.instrument_id, value.quantity.text, value.effective_date)
            if bought is not None:
                raise ApplicationError(ErrorCode.POSSIBLE_DUPLICATE,
                                       f"Dieselbe Stückzahl ist schon als Kauf vom {bought:%d.%m.%Y} gebucht; die Stücke würden doppelt zählen. "
                                       "Ist es ein weiterer Zugang, bitte „Eigener Zugang“ ankreuzen")
        new_revision = write_delivery(connection, store, value)
        if value.kind == "inbound" and value.separate_from_purchase:
            from portman_v10.infrastructure.online_purchases import mark_own_addition
            mark_own_addition(connection, f"{_event_id(value.delivery_id)}-in", datetime.now().astimezone().isoformat())
        store._sync_online_purchases(connection, new_revision, datetime.now().astimezone().isoformat())  # V10-483: Hinweise und wartende Käufe
        return _delivery(connection, store, value.delivery_id, new_revision)


def write_delivery(connection, store, value: SecurityDeliveryInput) -> int:
    """Bucht eine Lieferung in einer offenen Transaktion (ohne Revisionsprüfung); liefert die neue Datenrevision.

    Alle Prüfungen laufen vor dem ersten Schreibzugriff (für Savepoints bei der Belegpaarung, Auftrag 4.42)."""
    event_id = _event_id(value.delivery_id)
    day = value.effective_date.isoformat()
    quantity = RationalAmount.from_decimal(value.quantity.text)
    if connection.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone():
        raise ApplicationError(ErrorCode.POSSIBLE_DUPLICATE, "Lieferungs-ID ist bereits vergeben")
    accounts = {row["account_id"]: row["kind"] for row in connection.execute(
        "SELECT account_id,kind FROM accounts WHERE account_id IN (?,?)",
        (value.account_id, value.destination_account_id or value.account_id))}
    if accounts.get(value.account_id) != "position" or (
            value.destination_account_id and accounts.get(value.destination_account_id) != "position"):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Lieferungen benötigen Depot- bzw. Bestandskonten")
    if connection.execute("SELECT 1 FROM instruments WHERE instrument_id=?", (value.instrument_id,)).fetchone() is None:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Wertpapier nicht gefunden")
    if value.kind in ("outbound", "transfer"):
        available = _available(connection, value.account_id, value.instrument_id, day)
        later = _later_points(connection, value.account_id, value.instrument_id, day)
        if available is None and _report_on_day(connection, value.account_id, day):
            # Prüfbefund B9: Bewegungen am Stichtag zählen zum Report; maßgeblich ist der Vortag, der hier unbelegt ist.
            raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                   "Am Liefertag liegt ein Finanzreport, der die Lieferung bereits enthält; der Bestand am "
                                   "Vortag ist ohne früheren Report oder Eröffnung unbekannt")
        # Unvollständige spätere Indexpunkte sind unbekannt, nicht negativ (Datenregel) und sperren daher nicht.
        if available is None or available < quantity or any(point is not None and point < quantity for point in later):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                   "Auslieferung übersteigt den bekannten Bestand des Depots am Tag oder danach "
                                   "(ohne Eröffnung oder Report ist der Bestand unbekannt)")
        if _lots_used_after(connection, value.account_id, value.instrument_id, day):
            # Nutzerentscheidung 19. November 2026 (Prüfbefund E): keine rückwirkende Neuzuordnung, sondern ablehnen.
            raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT,
                                   "Nach diesem Tag wurden aus dem Depot bereits Tranchen dieses Wertpapiers verkauft oder "
                                   "ausgeliefert; eine rückwirkende Lieferung würde deren FIFO-Zuordnung verfälschen. "
                                   "Bitte die späteren Vorgänge prüfen")
    if value.kind == "transfer" and _lots_used_after(connection, value.destination_account_id, value.instrument_id, day):
        # Prüfbefund B2: die übertragene (ältere) Tranche hätte spätere Verbräuche im Zieldepot nach FIFO bedient.
        raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT,
                               "Nach diesem Tag wurden im Zieldepot bereits Tranchen dieses Wertpapiers verkauft oder "
                               "ausgeliefert; ein rückwirkender Übertrag würde deren FIFO-Zuordnung verfälschen. "
                               "Bitte die späteren Vorgänge prüfen")
    if value.kind == "inbound" and _younger_lots_used_from(
            connection, value.account_id, value.instrument_id, day,
            value.acquired_on.isoformat() if value.acquired_on else None, f"{event_id}:lot:0"):
        # V10-214 (Nutzerentscheidung 21. November 2026): sperren statt späterer Verkäufe stillschweigend falsch zu lassen;
        # automatische FIFO-Neuzuordnung ist Folgeauftrag V10-215.
        raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT,
                               "Ab diesem Tag wurden aus dem Depot bereits jüngere Tranchen dieses Wertpapiers verkauft oder "
                               "ausgeliefert; nach FIFO wäre die eingelieferte ältere Tranche zuerst verbraucht worden. "
                               "Bitte die späteren Vorgänge zurücknehmen, die Einlieferung erfassen und sie danach erneut buchen")
    positions = []
    if value.kind in ("outbound", "transfer"):
        positions.append((f"{event_id}-out", value.account_id, "-" + value.quantity.text))
    if value.kind == "inbound":
        positions.append((f"{event_id}-in", value.account_id, value.quantity.text))
    if value.kind == "transfer":
        positions.append((f"{event_id}-in", value.destination_account_id, value.quantity.text))
    connection.execute(
        "INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES(?,?,?,?,?,1)",
        (event_id, KIND_EVENT[value.kind], day, value.note, "complete"))
    for position_id, account_id, quantity_text in positions:
        connection.execute(
            "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) "
            "VALUES(?,?,?,NULL,NULL,?,?,?)", (position_id, event_id, account_id, value.instrument_id, quantity_text, day))
    connection.execute(
        "INSERT INTO import_contributions(contribution_id,source_kind,target_type,event_id,field_name,action,created_at,value_text) "
        "VALUES(?, 'manual','event',?,'event','create',?,?)",
        (uuid4().hex, event_id, datetime.now().astimezone().isoformat(), KIND_EVENT[value.kind]))
    if value.kind == "inbound":
        lot_id = f"{event_id}:lot:0"
        connection.execute(
            "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,original_cost_decimal,"
            "cost_currency,origin_position_id) VALUES(?,?,?,?,?,?,?,?)",
            (lot_id, value.instrument_id, value.account_id, value.quantity.text,
             value.acquired_on.isoformat() if value.acquired_on else None,
             value.acquisition_cost.text if value.acquisition_cost is not None else None, value.cost_currency, f"{event_id}-in"))
    else:
        remaining = quantity
        for index, (lot, available_quantity) in enumerate(_lot_candidates(connection, value.account_id, value.instrument_id, day)):
            if remaining == _ZERO:
                break
            used = available_quantity if available_quantity < remaining else remaining
            remaining = remaining - used
            used_text = _decimal_text(store, used)
            connection.execute(
                "INSERT INTO lot_quantity_consumptions(event_id,position_id,lot_id,quantity_decimal) VALUES(?,?,?,?)",
                (event_id, f"{event_id}-out", lot["lot_id"], used_text))
            if value.kind == "transfer":
                original = RationalAmount.from_decimal(lot["original_quantity_decimal"])
                share = used / original
                lot_cost, lot_fee = store._lot_cost(lot), store._lot_fee(lot)
                cost = lot_cost * share if lot_cost is not None else None
                fee = lot_fee * share if lot_fee is not None else None
                # Nutzerentscheidung 20.11.2026: nicht endlich darstellbare Anteile exakt als Bruch (Migration 0052).
                cost_decimal, cost_rational = store._exact_storage(cost)
                fee_decimal, fee_rational = store._exact_storage(fee)
                cost_currency = store._lot_cost_currency(lot) if cost is not None else None
                lot_id = f"{event_id}:lot:{index}"
                connection.execute(
                    "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,"
                    "original_cost_decimal,cost_currency,original_cost_rational,rational_cost_currency,origin_position_id,"
                    "fee_decimal,fee_rational,fee_currency) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (lot_id, value.instrument_id, value.destination_account_id, used_text, lot["acquired_on"],
                     cost_decimal, cost_currency if cost_decimal is not None else None,
                     cost_rational, cost_currency if cost_rational is not None else None,
                     f"{event_id}-in", fee_decimal, fee_rational, lot["fee_currency"] if fee is not None else None))
    new_revision = store._bump_metadata_revision(connection, refresh_index_revision=False)
    touched = {(account_id, f"INSTRUMENT:{value.instrument_id}", None, value.instrument_id)
               for _position, account_id, _quantity in positions}
    store._refresh_balance_index_assets(connection, touched, new_revision)
    store._record_manual_change(connection, new_revision, "security_delivery", value.delivery_id, "create", None, {
        "kind": value.kind, "account_id": value.account_id, "destination_account_id": value.destination_account_id,
        "instrument_id": value.instrument_id, "quantity": value.quantity.text, "effective_date": day,
        "acquired_on": value.acquired_on.isoformat() if value.acquired_on else None,
        "acquisition_cost": value.acquisition_cost.text if value.acquisition_cost is not None else None,
        "cost_currency": value.cost_currency, "note": value.note,
    })
    return new_revision


def _delivery(connection, store, delivery_id: str, revision: int) -> SecurityDelivery:
    event_id = _event_id(delivery_id)
    event = connection.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
    if event is None or event["kind"] not in EVENT_KIND:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Lieferung nicht gefunden")
    kind = EVENT_KIND[event["kind"]]
    positions = {row["position_id"]: row for row in connection.execute(
        "SELECT * FROM positions WHERE event_id=? ORDER BY position_id", (event_id,))}
    outgoing = positions.get(f"{event_id}-out")
    incoming = positions.get(f"{event_id}-in")
    source = outgoing if outgoing is not None else incoming
    quantity = (outgoing or incoming)["quantity_decimal"].lstrip("-")
    lots = connection.execute("SELECT lot_id,original_cost_decimal,original_cost_rational FROM acquisition_lots "
                              "WHERE origin_position_id=? ORDER BY lot_id", (f"{event_id}-in",)).fetchall()
    uncovered = None
    if outgoing is not None:
        consumed = _ZERO
        for row in connection.execute("SELECT quantity_decimal FROM lot_quantity_consumptions WHERE position_id=?",
                                      (outgoing["position_id"],)):
            consumed = consumed + RationalAmount.from_decimal(row[0])
        uncovered = ExactValue(_decimal_text(store, RationalAmount.from_decimal(quantity) - consumed))
    if kind == "outbound":
        status = "not_applicable"
    else:
        status = "known" if lots and all(store._lot_cost(row) is not None for row in lots) \
            and (uncovered is None or uncovered.text == "0") else "unknown"
    return SecurityDelivery(
        delivery_id, event_id, kind, source["account_id"], incoming["account_id"] if kind == "transfer" else None,
        source["instrument_id"], ExactValue(quantity), date.fromisoformat(source["effective_date"]),
        tuple(row["lot_id"] for row in lots), uncovered, status, event["original_text"], revision)


def list_security_deliveries(store, account_id: str | None = None) -> tuple[SecurityDelivery, ...]:
    connection = store.connect()
    try:
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        marks = ",".join("?" for _ in EVENT_KIND)
        sql = (f"SELECT DISTINCT e.event_id,e.booking_date FROM events e JOIN positions p ON p.event_id=e.event_id "
               f"WHERE e.kind IN ({marks})")
        params: list = list(EVENT_KIND)
        if account_id is not None:
            sql += " AND p.account_id=?"
            params.append(account_id)
        rows = connection.execute(sql + " ORDER BY e.booking_date DESC,e.event_id DESC", params).fetchall()
        return tuple(_delivery(connection, store, row["event_id"][len("delivery-"):], revision) for row in rows)
    finally:
        connection.close()


def delete_security_delivery(store, delivery_id: str, expected_data_revision: int) -> int:
    """Nimmt eine Lieferung zurück, solange ihre Tranchen nicht weiterverwendet und spätere Bestände nicht negativ werden."""
    with store.transaction() as connection:
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        if revision != expected_data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Rücknahme neu prüfen")
        delivery = remove_delivery(connection, store, delivery_id, revision)
        new_revision = store._bump_metadata_revision(connection, refresh_index_revision=False)
        store._refresh_balance_index_assets(
            connection, {(account, f"INSTRUMENT:{delivery.instrument_id}", None, delivery.instrument_id)
                         for account in (delivery.account_id, delivery.destination_account_id) if account},
            new_revision)
        store._sync_online_purchases(connection, new_revision, datetime.now().astimezone().isoformat())  # V10-481: der verdeckte Onlinekauf gilt jetzt
        store._record_manual_change(connection, new_revision, "security_delivery", delivery_id, "delete", {
            "kind": delivery.kind, "account_id": delivery.account_id, "destination_account_id": delivery.destination_account_id,
            "instrument_id": delivery.instrument_id, "quantity": delivery.quantity.text,
            "effective_date": delivery.effective_date.isoformat(),
        }, None)
        # Belegseiten eines Übertrags (4.42) bleiben offen und werden nicht erneut automatisch gepaart.
        from portman_v10.infrastructure.transfer_legs import release_manually_deleted
        release_manually_deleted(connection, delivery_id)
        return new_revision


def delivery_lots_in_use(connection, delivery_id: str, exclude_events=()) -> bool:
    """Wird eine durch die Lieferung angelegte Tranche bereits von einem späteren Vorgang verwendet?

    ``exclude_events``: Vorgänge, die in derselben Rücknahme mit entfernt werden (Prüfbefund B5)."""
    exclude = tuple(exclude_events)
    predicates, parameters = [], []
    tables = ("sale_lot_allocations", "lot_quantity_consumptions", "lot_allocations", "corporate_action_lot_sources")
    for index, table in enumerate(tables):
        alias = f"used_{index}"
        clause, values = _event_exclusion(connection, exclude, f"{alias}.event_id")
        predicates.append(f"EXISTS (SELECT 1 FROM {table} {alias} WHERE {alias}.lot_id=l.lot_id{clause})")
        parameters.extend(values)
    used = " OR ".join(predicates)
    return connection.execute(
        f"SELECT 1 FROM acquisition_lots l WHERE l.origin_position_id=? AND ({used}) LIMIT 1",
        (f"{_event_id(delivery_id)}-in", *parameters)).fetchone() is not None


def removal_conflicts(connection, delivery_id: str, exclude_events=(), *, exclusions_prepared=False) -> list[str]:
    """Sperrgründe einer Rücknahme; dieselben Prüfungen für Rücknahmevorschau und Ausführung (Prüfbefund B7).

    Mit ``exclude_events`` (Vorschau einer Importrücknahme) zählen deren Vorgänge nicht; berühren sie Depot und
    Wertpapier des Eingangs, entscheidet die Bestandsprüfung erst die Ausführung nach dem Neuaufbau des Index."""
    event_id = _event_id(delivery_id)
    exclude = tuple(exclude_events)
    if len(exclude) > _SQL_EVENT_EXCLUSION_LIMIT and not exclusions_prepared:
        _prepare_rollback_exclusions(connection, exclude)
    conflicts = []
    if delivery_lots_in_use(connection, delivery_id, exclude):
        conflicts.append("Die eingelieferte Tranche wird bereits von einem späteren Vorgang verwendet")
    if lots_used_after_delivery(connection, delivery_id, exclude):
        conflicts.append("Nach diesem Tag wurden aus dem Depot weitere Tranchen verkauft oder ausgeliefert; "
                         "eine Rücknahme würde deren FIFO-Zuordnung verfälschen")
    incoming = connection.execute("SELECT account_id,instrument_id,quantity_decimal,effective_date FROM positions "
                                  "WHERE position_id=?", (f"{event_id}-in",)).fetchone()
    if incoming is not None and exclude:
        if len(exclude) > _SQL_EVENT_EXCLUSION_LIMIT:
            excluded = connection.execute(
                f"SELECT 1 FROM {_ROLLBACK_EXCLUDED_EVENTS} excluded JOIN positions p ON p.event_id=excluded.event_id "
                "WHERE p.account_id=? AND p.instrument_id=? LIMIT 1",
                (incoming["account_id"], incoming["instrument_id"])).fetchone()
        else:
            excluded = connection.execute(
                f"SELECT 1 FROM positions p WHERE p.account_id=? AND p.instrument_id=? "
                f"AND p.event_id IN ({','.join('?' for _ in exclude)}) LIMIT 1",
                (incoming["account_id"], incoming["instrument_id"], *exclude)).fetchone()
        if excluded:
            incoming = None
    if incoming is not None:
        quantity = RationalAmount.from_decimal(incoming["quantity_decimal"])
        points = _later_points(connection, incoming["account_id"], incoming["instrument_id"], incoming["effective_date"])
        if not _report_on_day(connection, incoming["account_id"], incoming["effective_date"]):
            points.append(_index_quantity(connection, incoming["account_id"], incoming["instrument_id"],
                                          incoming["effective_date"]))
        if any(point is not None and point < quantity for point in points):
            conflicts.append("Ohne diese Einlieferung würde der Bestand später negativ")
    return conflicts


def remove_delivery(connection, store, delivery_id: str, revision: int) -> SecurityDelivery:
    """Entfernt eine Lieferung in einer offenen Transaktion; Index und Revision fortschreiben bleibt beim Aufrufer."""
    event_id = _event_id(delivery_id)
    delivery = _delivery(connection, store, delivery_id, revision)
    conflicts = removal_conflicts(connection, delivery_id)
    if conflicts:
        raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT, conflicts[0])
    connection.execute("DELETE FROM lot_quantity_consumptions WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM event_documents WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM acquisition_lots WHERE origin_position_id=?", (f"{event_id}-in",))
    connection.execute("DELETE FROM import_contributions WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM positions WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM events WHERE event_id=?", (event_id,))
    return delivery
