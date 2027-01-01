"""Eindeutige Wiederanlagen aus Geldbuchungen und belegten Depotbeständen.

Die Geldbuchung bleibt derselbe Vorgang. Stückzahl und Gesamteinstand werden
aus den vorhandenen Belegen ergänzt; die Gebühr bleibt ohne Abrechnung offen.
"""
from datetime import date, timedelta
from decimal import Decimal
import json
from uuid import uuid4

from portman_v10.application.online_banking import ing_security_movement
from portman_v10.domain.values import canonical_decimal
from portman_v10.infrastructure.online_purchases import CARRIES


def _open_online_trades(store, connection):
    rows = connection.execute(
        "SELECT e.event_id,e.original_text,e.purpose,p.position_id,p.account_id cash_account_id,p.currency,"
        "p.amount_decimal,p.effective_date,c.import_id,c.document_id "
        "FROM events e JOIN positions p ON p.event_id=e.event_id AND p.currency IS NOT NULL "
        "JOIN import_contributions c ON c.event_id=e.event_id AND c.field_name='position:'||p.position_id "
        "AND " + CARRIES + " JOIN imports i ON i.import_id=c.import_id AND i.status='committed' "
        "JOIN documents d ON d.document_id=c.document_id "
        "WHERE e.kind='CASH_BOOKING' AND d.media_type='application/vnd.portman.online+json' "
        "AND d.original_name='ING-Onlineabruf.bank.json' "
        "AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id)=1 "
        "AND (e.original_text LIKE '%WP.ABRECHNUNG%' OR e.purpose LIKE '%WP.ABRECHNUNG%')"
    ).fetchall()
    result = []
    for row in {row["position_id"]: row for row in rows}.values():  # mehrere Abrufe derselben Zeile zählen einmal
        kind, isin = ing_security_movement(row["original_text"] or row["purpose"])
        if kind not in {"SECURITY_BUY", "SECURITY_SELL"}:
            continue
        identifiers = connection.execute(
            "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE identifier_type='ISIN' AND value=?", (isin,)
        ).fetchall()
        if len(identifiers) != 1:
            continue
        instrument = identifiers[0][0]
        depot = store._attribution_depot(connection, instrument, (), (),
                                         [(row["cash_account_id"], date.fromisoformat(row["effective_date"]))])
        if not depot or not connection.execute(
            "SELECT 1 FROM accounts WHERE account_id=? AND kind='position' AND subtype='depot' AND active=1", (depot,)
        ).fetchone():
            continue
        result.append(dict(row, instrument_id=instrument, depot_account_id=depot, isin=isin, movement_type=kind))
    counts = {}
    for row in result:
        counts[row["event_id"]] = counts.get(row["event_id"], 0) + 1
    return [row for row in result if counts[row["event_id"]] == 1]


def _dividend(connection, row, own_event=None):
    first_day = (date.fromisoformat(row["effective_date"]) - timedelta(days=7)).isoformat()
    amount = canonical_decimal(str(-Decimal(row["amount_decimal"])))
    candidates = connection.execute(
        "SELECT DISTINCT e.event_id,e.kind,e.original_text,e.purpose,p.position_id,p.effective_date "
        "FROM events e JOIN positions p ON p.event_id=e.event_id AND p.currency IS NOT NULL "
        "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
        "AND p.effective_date BETWEEN ? AND ? AND e.kind IN ('CASH_BOOKING','DIVIDEND')",
        (row["cash_account_id"], row["currency"], amount, first_day, row["effective_date"])).fetchall()
    matches = []
    for candidate in candidates:
        kind, isin = ing_security_movement(candidate["original_text"] or candidate["purpose"])
        attributed = connection.execute(
            "SELECT 1 FROM event_instrument_attributions WHERE event_id=? AND instrument_id=? AND depot_account_id=?",
            (candidate["event_id"], row["instrument_id"], row["depot_account_id"])).fetchone()
        typed = connection.execute(
            "SELECT 1 FROM position_cash_types WHERE position_id=? AND movement_type='DIVIDEND_CREDIT'",
            (candidate["position_id"],)).fetchone()
        if (kind == "DIVIDEND_CREDIT" and isin == row.get("isin")) or (attributed and (candidate["kind"] == "DIVIDEND" or typed)):
            matches.append(candidate)
    if len(matches) != 1:
        return None
    dividend = matches[0]
    last_day = (date.fromisoformat(dividend["effective_date"]) + timedelta(days=7)).isoformat()
    # Eine bereits vollständig gebuchte Wiederanlage darf nicht ein zweites Mal aus derselben Gutschrift abgeleitet werden.
    if connection.execute(
        "SELECT 1 FROM events e JOIN positions p ON p.event_id=e.event_id AND p.currency IS NOT NULL "
        "JOIN positions q ON q.event_id=e.event_id AND q.instrument_id=? AND q.account_id=? "
        "WHERE e.kind='BUY' AND p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
        "AND p.effective_date BETWEEN ? AND ? AND e.event_id IS NOT ? LIMIT 1",
        (row["instrument_id"], row["depot_account_id"], row["cash_account_id"], row["currency"],
         row["amount_decimal"], dividend["effective_date"], last_day, own_event)).fetchone():
        return None
    origins = tuple(r[0] for r in connection.execute(
        "SELECT DISTINCT c.import_id FROM import_contributions c JOIN imports i ON i.import_id=c.import_id "
        "WHERE c.event_id=? AND c.field_name=? AND i.status='committed'",
        (dividend["event_id"], f"position:{dividend['position_id']}")))
    return (dividend["event_id"], origins) if origins else None


def _report_source(connection, depot, instrument, day, quantity):
    """Ein vollständiger aktiver Report mit der governing Stückzahl."""
    rows = connection.execute(
        "SELECT s.report_id,s.document_id,src.import_id, "
        "(SELECT portman_sum_decimal(p.quantity_decimal) FROM depot_report_positions p WHERE p.report_id=s.report_id "
        "AND p.instrument_id=?) AS quantity "
        "FROM depot_report_snapshots s JOIN depot_report_snapshot_sources src ON src.report_id=s.report_id "
        "JOIN imports i ON i.import_id=src.import_id AND i.status='committed' "
        "WHERE s.depot_account_id=? AND s.as_of=? AND s.complete=1 ORDER BY s.report_id,src.import_id",
        (instrument, depot, day)).fetchall()
    return next((row for row in rows if row["quantity"] is not None
                 and Decimal(row["quantity"]) == Decimal(quantity)), None)


def _typed_open_purchases(store, connection):
    """Bankübergreifend belegte Kaufart und eindeutige Wertpapier-/Depotzuordnung."""
    result = []
    for row in store._unknown_quantity_rows(connection):
        sources = connection.execute(
            "SELECT DISTINCT p.position_id,c.import_id,c.document_id FROM positions p JOIN events e ON e.event_id=p.event_id "
            "JOIN import_contributions c ON c.event_id=p.event_id AND c.field_name='position:'||p.position_id "
            "AND " + CARRIES + " JOIN imports i ON i.import_id=c.import_id AND i.status='committed' "
            "WHERE p.event_id=? AND e.kind='CASH_BOOKING' AND p.currency IS NOT NULL AND c.document_id IS NOT NULL",
            (row["event_id"],)).fetchall()
        sources = tuple({source["position_id"]: source for source in sources}.values())
        if len(sources) == 1:
            source = sources[0]
            result.append(dict(row, position_id=source["position_id"], import_id=source["import_id"],
                               document_id=source["document_id"], isin=None, movement_type="SECURITY_BUY"))
    return result


def find_reinvestments(store, connection, *, event_ids=None, trigger_import=None):
    """Nur eine Kaufposition, eine passende Ausschüttung und eindeutige Bestandsdifferenz."""
    trades = {row["event_id"]: row for row in _typed_open_purchases(store, connection)}
    trades.update((row["event_id"], row) for row in _open_online_trades(store, connection))
    pending = {row["event_id"]: row for row in store._unknown_quantity_rows(connection)}
    pending.update(trades)
    # Auch ein belegter Verkauf ohne Stückzahl könnte die Bestandsdifferenz verändern.
    for row in connection.execute(
        "SELECT DISTINCT e.event_id,p.effective_date,a.depot_account_id,a.instrument_id FROM events e "
        "JOIN positions p ON p.event_id=e.event_id AND p.currency IS NOT NULL "
        "JOIN position_cash_types t ON t.position_id=p.position_id AND t.movement_type='SECURITY_SELL' "
        "JOIN event_instrument_attributions a ON a.event_id=e.event_id AND a.depot_account_id IS NOT NULL "
        "WHERE NOT EXISTS (SELECT 1 FROM positions q WHERE q.event_id=e.event_id AND q.instrument_id IS NOT NULL)"):
        pending.setdefault(row["event_id"], row)
    proposed = []
    for row in trades.values():
        if row["movement_type"] != "SECURITY_BUY" or Decimal(row["amount_decimal"]) >= 0:
            continue
        dividend = _dividend(connection, row)
        if dividend is None:
            continue
        quantity, basis, previous, following = store._unknown_quantity_suggestion(connection, row, pending.values())
        if quantity is None:
            continue
        quantities = store._governing_report_quantities(connection, row["depot_account_id"], row["instrument_id"])
        previous_quantity = quantities[previous.isoformat()][0]
        following_quantity = quantities[following.isoformat()][0]
        if Decimal(previous_quantity) <= 0:
            continue
        previous_source = _report_source(connection, row["depot_account_id"], row["instrument_id"],
                                         previous.isoformat(), previous_quantity)
        following_source = _report_source(connection, row["depot_account_id"], row["instrument_id"],
                                          following.isoformat(), following_quantity)
        if previous_source is None or following_source is None:
            continue
        source_imports = {previous_source["import_id"], following_source["import_id"], *dividend[1]}
        proposed.append(dict(row, quantity=quantity.text, basis=basis, dividend_event_id=dividend[0],
                             previous_report_id=previous_source["report_id"], following_report_id=following_source["report_id"],
                             basis_import_ids=tuple(sorted(source_imports))))
    # Eine Ausschüttung darf nicht mehreren Käufen zugerechnet werden.
    used = {}
    for row in proposed:
        used[row["dividend_event_id"]] = used.get(row["dividend_event_id"], 0) + 1
    return [row for row in proposed
            if (event_ids is None or row["event_id"] in event_ids)
            and (trigger_import is None or trigger_import in set(row["basis_import_ids"]) | {row["import_id"]})
            and used[row["dividend_event_id"]] == 1 and not _dividend_already_used(connection, row)]


def _dividend_already_used(connection, row):
    return connection.execute(
        "SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id AND i.status='committed' "
        "WHERE c.field_name LIKE 'position:%' AND CASE WHEN json_valid(c.value_text) "
        "THEN json_extract(c.value_text,'$.reinvestment_basis.dividend_event_id') END=? LIMIT 1",
        (row["dividend_event_id"],)).fetchone() is not None


def renew_basis(connection, import_id):
    """V10-504: Ein neuer Abruf belegt einen Kauf wieder, dessen früherer Abruf zurückgenommen wurde. Auch die Grundlage der
    Wiederanlage gehört dann wieder dazu; sonst fände die Kaufabrechnung ihn nicht und die Depotstände wären nicht mehr geschützt."""
    rows = connection.execute(
        "SELECT c.contribution_id,c.value_text,c.event_id,q.instrument_id,q.account_id depot_account_id,p.account_id cash_account_id,"
        "p.currency,p.amount_decimal,p.effective_date,e.original_text,e.purpose,(SELECT o.value_text FROM import_contributions o "
        "JOIN imports r ON r.import_id=o.import_id AND r.status='rolled_back' WHERE o.event_id=c.event_id AND o.field_name=c.field_name "
        "AND CASE WHEN json_valid(o.value_text) THEN json_type(o.value_text,'$.reinvestment_basis') END='object' "
        "ORDER BY o.created_at DESC LIMIT 1) former FROM import_contributions c JOIN events e ON e.event_id=c.event_id AND e.kind='BUY' "
        "JOIN positions q ON q.event_id=c.event_id AND c.field_name='position:'||q.position_id AND q.instrument_id IS NOT NULL "
        "JOIN positions p ON p.event_id=c.event_id AND p.currency IS NOT NULL "
        "WHERE c.import_id=? AND c.action='create' AND CASE WHEN json_valid(c.value_text) "
        "THEN json_type(c.value_text,'$.reinvestment_basis') IS NULL END", (import_id,)).fetchall()
    for row in rows:
        if row["former"] is None:
            continue
        basis = json.loads(row["former"])["reinvestment_basis"]
        dividend = _dividend(connection, dict(row, isin=ing_security_movement(row["original_text"] or row["purpose"])[1]), row["event_id"])
        sources = [connection.execute(
            "SELECT s.import_id FROM depot_report_snapshot_sources s JOIN imports i ON i.import_id=s.import_id AND i.status='committed' "
            "WHERE s.report_id=? ORDER BY s.import_id LIMIT 1", (basis[key],)).fetchone() for key in ("previous_report_id", "following_report_id")]
        if dividend is None or None in sources or _dividend_already_used(connection, {"dividend_event_id": dividend[0]}):
            continue
        basis.update(dividend_event_id=dividend[0], basis_import_ids=sorted({*(source[0] for source in sources), *dividend[1]}))
        connection.execute("UPDATE import_contributions SET value_text=? WHERE contribution_id=?",
                           (json.dumps(dict(json.loads(row["value_text"]), reinvestment_basis=basis), sort_keys=True), row["contribution_id"]))


def book_reinvestments(connection, plans, revision, now):
    """Die belegte Ergänzung erhält dieselbe Importherkunft wie ihre Geldbuchung."""
    touched = set()
    for row in plans:
        event_id, instrument, depot = row["event_id"], row["instrument_id"], row["depot_account_id"]
        origin, document, day = row["import_id"], row["document_id"], row["effective_date"]
        quantity = canonical_decimal(row["quantity"])
        cost = canonical_decimal(str(-Decimal(row["amount_decimal"])))
        position_id = uuid4().hex
        connection.execute(
            "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) "
            "VALUES(?,?,?,NULL,NULL,?,?,?)", (position_id, event_id, depot, instrument, quantity, day))
        signature = {"account_id": depot, "currency": None, "amount": None, "instrument_id": instrument,
                     "quantity": quantity, "effective_date": day,
                     "reinvestment_basis": {key: row[key] for key in ("basis", "dividend_event_id",
                        "previous_report_id", "following_report_id", "basis_import_ids")}}
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,"
            "field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event',?,'create',?,?)",
            (uuid4().hex, origin, event_id, document, f"position:{position_id}", json.dumps(signature, sort_keys=True), now))
        connection.execute(
            "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,"
            "original_cost_decimal,cost_currency,origin_position_id) VALUES(?,?,?,?,?,?,?,?)",
            (uuid4().hex, instrument, depot, quantity, day, cost, row["currency"], position_id))
        connection.execute("UPDATE events SET kind='BUY',revision=revision+1 WHERE event_id=?", (event_id,))
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,"
            "field_name,action,previous_value_text,value_text,created_at) VALUES(?,?,?,?,'import','event','kind','set','CASH_BOOKING','BUY',?)",
            (uuid4().hex, origin, event_id, document, now))
        connection.execute(
            "INSERT OR IGNORE INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
            (event_id, origin, depot, instrument))
        connection.execute(
            "INSERT OR IGNORE INTO position_cash_types(position_id,movement_type,import_id,document_id,source_kind,recorded_at) "
            "VALUES(?,'SECURITY_BUY',?,?,'import',?)", (row["position_id"], origin, document, now))
        connection.execute(
            "INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) VALUES(?,'transaction',?,?)",
            (revision, event_id, origin))
        touched.add((depot, f"INSTRUMENT:{instrument}", None, instrument))
    return touched


def inferred_position(connection, event_id):
    """Stückposition, die bereits aus der belegten Wiederanlage abgeleitet wurde."""
    rows = connection.execute(
        "SELECT DISTINCT p.* FROM positions p JOIN import_contributions c ON c.event_id=p.event_id "
        "AND c.field_name='position:'||p.position_id JOIN imports i ON i.import_id=c.import_id "
        "WHERE p.event_id=? AND p.instrument_id IS NOT NULL AND i.status='committed' "
        "AND CASE WHEN json_valid(c.value_text) THEN json_type(c.value_text,'$.reinvestment_basis') END='object'",
        (event_id,)).fetchall()
    return rows[0] if len(rows) == 1 else None


def matching_trade_document(connection, item, event_id):
    """Eine nachfolgende Kaufabrechnung bestätigt genau die schon gebuchte Wiederanlage."""
    if item.kind != "BUY":
        return None
    existing = inferred_position(connection, event_id)
    quantity = [movement for movement in item.movements if movement.movement_type == "quantity"]
    cash = [movement for movement in item.movements if movement.movement_type == "cash"]
    if existing is None or len(quantity) != 1 or len(cash) != 1:
        return None
    movement = quantity[0]
    payment = cash[0]
    if (movement.account_id != existing["account_id"] or movement.instrument_id != existing["instrument_id"]
            or movement.amount is None or Decimal(movement.amount.text) != Decimal(existing["quantity_decimal"])
            or payment.amount is None or payment.date is None or not payment.account_id or not payment.currency):
        return None
    matches = connection.execute(
        "SELECT position_id FROM positions WHERE event_id=? AND account_id=? AND currency=? "
        "AND amount_decimal=? COLLATE PORTMAN_DECIMAL AND effective_date BETWEEN ? AND ?",
        (event_id, payment.account_id, payment.currency, payment.amount.text,
         (payment.date - timedelta(days=10)).isoformat(), (payment.date + timedelta(days=10)).isoformat())).fetchall()
    return existing if len(matches) == 1 else None


def rollback_dependencies(connection, import_ids):
    """Die belegenden Quellen einer noch aktiven abgeleiteten Stückbuchung erhalten."""
    selected = set(import_ids)
    dependencies = []
    rows = connection.execute(
        "SELECT c.import_id,c.event_id,c.field_name,c.value_text FROM import_contributions c "
        "JOIN imports i ON i.import_id=c.import_id AND i.status='committed' "
        "WHERE c.field_name LIKE 'position:%' AND CASE WHEN json_valid(c.value_text) "
        "THEN json_type(c.value_text,'$.reinvestment_basis') END='object'").fetchall()
    for row in rows:
        if row["import_id"] in selected:
            continue
        basis = json.loads(row["value_text"])["reinvestment_basis"]
        if selected.intersection(basis["basis_import_ids"]):
            independent = connection.execute(
                "SELECT c.import_id,c.source_kind FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id "
                "WHERE c.event_id=? AND c.field_name=? AND (c.source_kind='manual' OR "
                "(c.import_id<>? AND i.status='committed'))",
                (row["event_id"], row["field_name"], row["import_id"])).fetchall()
            if not any(other["source_kind"] == "manual" or other["import_id"] not in selected for other in independent):
                dependencies.append(f"Wiederanlage {row['event_id']}: belegender Import wird noch benötigt")
    return dependencies
