"""V10-474: Käufe aus dem Baader-Onlineabruf (Wertpapiere und Krypto) und Zugänge, die erst der Depotbestand nennt.

Der Abruf liefert Käufe als reine Geldbuchung ohne Vorgangsart. Der Buchungstext ist trotzdem eindeutig:
- Wertpapierkauf: Belastung, „‹Name› ISIN ‹ISIN› STK ‹Stück›“, Valuta nicht vor dem Buchungstag.
- Kryptokauf: Belastung, „KRY ‹Nr.› ‹Name› STK ‹Stück› Kurs EUR ‹Kurs›“ und Stück × Kurs = Belastung (±0,01).
Dividenden und ihre Stornos tragen hinter der Stückzahl eine Vorgangsnummer und eine frühere Valuta; sie passen nicht.

Gebucht wird wie aus dem Perioden-Kontoauszug (statement_crypto): Die Geldbuchung wird zum Kauf mit Stückposition. Der
Einstand eines Wertpapierkaufs bleibt bis zur Abrechnung offen, der eines Kryptokaufs ist belegt. Herkunft ist der Import
der Geldbuchung; seine Rücknahme entfernt auch die Stücke. Nicht eindeutige Buchungen bleiben unverändert.
"""
from datetime import date, timedelta
from decimal import Decimal
import json
import re
from uuid import uuid4

from portman_v10.application.contracts import UnbookedStockChange
from portman_v10.domain.values import ExactValue, canonical_decimal

PLUGIN = "online.baader"
_NUMBER = r"\d[\d.]*(?:,\d+)?"
_SECURITY = re.compile(rf"(?P<name>.+?)\s?ISIN\s?(?P<isin>[A-Z]{{2}}[A-Z0-9]{{9}}\d)\s?STK\s?(?P<quantity>{_NUMBER})")
_CRYPTO = re.compile(rf"KRY\s?\d+ (?P<name>.+?) STK\s?(?P<quantity>{_NUMBER}) Kurs (?P<currency>[A-Z]{{3}}) (?P<price>{_NUMBER})")
_DUPLICATE_DAYS = 10
CHANGE_WINDOW_DAYS = 45  # so lange bleibt ein nicht gebuchter Zugang sichtbar; bis dahin liegt der Monatsauszug vor
_REPORT_LAG_DAYS = 4     # so spät kann der Depotbestand einen gebuchten Kauf erst zeigen


def _decimal(text):
    return Decimal(text.replace(".", "").replace(",", "."))


def purchase_of(text, amount, currency, booked, value_date):
    """(Art, ISIN oder Kryptoname, Stück) einer eindeutig als Kauf lesbaren Geldbuchung, sonst None."""
    text = " ".join((text or "").split())
    if Decimal(amount) >= 0:
        return None
    match = _CRYPTO.fullmatch(text)
    if match:
        quantity = _decimal(match["quantity"])
        if quantity > 0 and match["currency"] == currency and abs(quantity * _decimal(match["price"]) + Decimal(amount)) <= Decimal("0.01"):
            return "crypto", match["name"], canonical_decimal(format(quantity, "f"))
        return None
    match = _SECURITY.fullmatch(text)
    if match and value_date and value_date >= booked and _decimal(match["quantity"]) > 0:
        return "security", match["isin"], canonical_decimal(format(_decimal(match["quantity"]), "f"))
    return None


def _target(store, connection, row, kind, name):
    """Eindeutiges Instrument und Bestandskonto; None, wenn eines fehlt oder mehrdeutig ist."""
    if kind == "crypto":
        instruments = connection.execute("SELECT instrument_id FROM instruments WHERE asset_type='crypto' AND name=?", (name,)).fetchall()
    else:
        instruments = connection.execute(
            "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE identifier_type='ISIN' AND value=?", (name,)).fetchall()
    accounts = {value[0] for value in connection.execute(
        "SELECT account_id FROM accounts WHERE kind='position' AND subtype=? AND active=1 AND reference_account_id=?",
        ("crypto" if kind == "crypto" else "depot", row["account_id"]))}
    if len(instruments) != 1:
        return None
    if kind == "security" and len(accounts) != 1:
        accounts = {store._attribution_depot(connection, instruments[0][0], (), (),
                                             [(row["account_id"], date.fromisoformat(row["effective_date"]))])}
    account = next(iter(accounts)) if len(accounts) == 1 else None
    return (instruments[0][0], account) if account else None


def book_online_purchases(store, connection, revision, now):
    """Bucht alle eindeutigen, noch als Geldbuchung geführten Käufe; auch solche aus früheren Abrufen."""
    rows = connection.execute(
        "SELECT DISTINCT e.event_id,e.original_text,e.purpose,e.booking_date,e.value_date,p.position_id,p.account_id,p.currency,"
        "p.amount_decimal,p.effective_date,c.import_id,c.document_id FROM events e "
        "JOIN positions p ON p.event_id=e.event_id AND p.currency IS NOT NULL AND p.amount_decimal LIKE '-%' "
        "JOIN import_contributions c ON c.event_id=e.event_id AND c.field_name='position:'||p.position_id AND c.action='create' "
        "JOIN imports i ON i.import_id=c.import_id AND i.status='committed' "
        "JOIN import_jobs j ON j.import_id=c.import_id "
        "JOIN import_job_documents d ON d.job_id=j.job_id AND d.document_id=c.document_id AND d.plugin_id=? "
        "WHERE e.kind='CASH_BOOKING' AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id)=1", (PLUGIN,)).fetchall()
    touched = set()
    for row in rows:
        purchase = purchase_of(row["purpose"] or row["original_text"], row["amount_decimal"], row["currency"],
                               row["booking_date"], row["value_date"])
        target = _target(store, connection, row, *purchase[:2]) if purchase else None
        if target is None:
            continue
        kind, _name, quantity = purchase
        instrument, account = target
        event_id, origin, document, day = row["event_id"], row["import_id"], row["document_id"], row["effective_date"]
        around = [(date.fromisoformat(day) + timedelta(days=offset)).isoformat() for offset in (-_DUPLICATE_DAYS, _DUPLICATE_DAYS)]
        if connection.execute(
                # Dieselben Stücke sind schon ohne Geldbuchung erfasst (z. B. als Einlieferung von Hand): nicht doppelt zählen.
                "SELECT 1 FROM positions p WHERE p.account_id=? AND p.instrument_id=? AND p.quantity_decimal=? COLLATE PORTMAN_DECIMAL "
                "AND p.effective_date BETWEEN ? AND ? AND NOT EXISTS (SELECT 1 FROM positions q WHERE q.event_id=p.event_id "
                "AND q.currency IS NOT NULL) LIMIT 1", (account, instrument, quantity, *around)).fetchone():
            continue
        position_id = uuid4().hex
        connection.execute(
            "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) "
            "VALUES(?,?,?,NULL,NULL,?,?,?)", (position_id, event_id, account, instrument, quantity, day))
        cost, currency, fee = (row["amount_decimal"][1:], row["currency"], "0") if kind == "crypto" else (None, None, None)
        connection.execute(
            "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,original_cost_decimal,"
            "cost_currency,origin_position_id,fee_decimal,fee_currency) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uuid4().hex, instrument, account, quantity, day, cost, currency, position_id, fee, currency))
        connection.execute("UPDATE events SET kind='BUY',revision=revision+1 WHERE event_id=?", (event_id,))
        signature = json.dumps({"account_id": account, "currency": None, "amount": None, "instrument_id": instrument,
                                "quantity": quantity, "effective_date": day}, sort_keys=True)
        for field, action, previous, value in ((f"position:{position_id}", "create", None, signature),
                                               ("kind", "set", "CASH_BOOKING", "BUY")):
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,"
                "field_name,action,previous_value_text,value_text,created_at) VALUES(?,?,?,?,'import','event',?,?,?,?,?)",
                (uuid4().hex, origin, event_id, document, field, action, previous, value, now))
        connection.execute("DELETE FROM event_instrument_attributions WHERE event_id=? AND import_id=? AND instrument_id=? "
                           "AND depot_account_id IS NULL", (event_id, origin, instrument))
        connection.execute(
            "INSERT OR IGNORE INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
            (event_id, origin, account, instrument))
        connection.execute(
            "INSERT OR IGNORE INTO position_cash_types(position_id,movement_type,import_id,document_id,source_kind,recorded_at) "
            "VALUES(?,'SECURITY_BUY',?,?,'import',?)", (row["position_id"], origin, document, now))
        connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) VALUES(?,'transaction',?,?)",
                           (revision, event_id, origin))
        touched.add((account, f"INSTRUMENT:{instrument}", None, instrument))
    return touched


def unbooked_stock_changes(connection, depot_id, as_of):
    """Stückänderungen laut vollständigem Depotbestand ohne passende Buchung; nur Anzeige, keine Korrekturbuchung.

    Verglichen wird der Unterschied zwischen Bestand laut Bank und gebuchten Stücken am Anfang und am Ende des Fensters.
    Ein alter, gleich gebliebener Unterschied zählt daher nicht. Kapitalmaßnahmen, Eröffnungen und Käufe mit noch
    unbekannter Stückzahl im Fenster lassen keine sichere Aussage zu; das Papier entfällt dann.
    """
    last_day, start = as_of.isoformat(), (as_of - timedelta(days=CHANGE_WINDOW_DAYS)).isoformat()
    reports = connection.execute(
        "SELECT report_id,as_of FROM depot_report_snapshots WHERE depot_account_id=? AND complete=1 AND as_of<=? AND as_of>="
        "COALESCE((SELECT MAX(as_of) FROM depot_report_snapshots WHERE depot_account_id=? AND complete=1 AND as_of<=?),'') "
        "ORDER BY as_of,report_id", (depot_id, last_day, depot_id, start)).fetchall()
    days = {}
    for report in reports:
        quantities = days.setdefault(report["as_of"], {})
        found = {}
        for row in connection.execute("SELECT instrument_id,quantity_decimal FROM depot_report_positions WHERE report_id=? "
                                      "AND instrument_id IS NOT NULL", (report["report_id"],)):
            known = found.get(row["instrument_id"], Decimal(0))
            found[row["instrument_id"]] = None if known is None or row["quantity_decimal"] is None else known + Decimal(row["quantity_decimal"])
        quantities.setdefault("reports", []).append(found)
    ordered = sorted(days)
    if len(ordered) < 2:
        return ()
    base = ordered[0]
    held = {day: days[day]["reports"] for day in ordered}

    def reported(day, instrument):
        values = {found.get(instrument, Decimal(0)) for found in held[day]}
        return next(iter(values)) if len(values) == 1 else None

    unclear = {row[0] for row in connection.execute(
        "SELECT instrument_id FROM corporate_action_resets WHERE account_id=? AND effective_date>? AND effective_date<=? "
        "UNION SELECT p.instrument_id FROM opening_entries o JOIN positions p ON p.position_id=o.position_id "
        "WHERE p.account_id=? AND p.instrument_id IS NOT NULL AND p.effective_date>? AND p.effective_date<=? "
        "UNION SELECT a.instrument_id FROM event_instrument_attributions a JOIN events e ON e.event_id=a.event_id "
        "JOIN positions c ON c.event_id=e.event_id AND c.amount_decimal LIKE '-%' WHERE a.depot_account_id=? AND e.booking_date>? "
        "AND e.booking_date<=? AND NOT EXISTS (SELECT 1 FROM positions q WHERE q.event_id=e.event_id AND q.instrument_id IS NOT NULL)",
        (depot_id, base, last_day) * 3)}
    booked = {}
    for row in connection.execute(
            "SELECT instrument_id,quantity_decimal,effective_date FROM positions WHERE account_id=? AND instrument_id IS NOT NULL "
            "AND quantity_decimal IS NOT NULL AND effective_date>? AND effective_date<=?", (depot_id, base, last_day)):
        booked.setdefault(row["instrument_id"], []).append((row["effective_date"], Decimal(row["quantity_decimal"])))
    result = []
    for instrument in sorted({key for reports in held.values() for found in reports for key in found} - unclear):
        moves, opening = booked.get(instrument, ()), reported(base, instrument)

        def difference(day):
            quantity = reported(day, instrument)
            return None if quantity is None or opening is None else quantity - opening - sum(value for moved, value in moves if moved <= day)

        final = difference(ordered[-1])
        if not final:
            continue
        lag = [(date.fromisoformat(ordered[-1]) - timedelta(days=offset)).isoformat() for offset in range(_REPORT_LAG_DAYS)]
        if any(final + sum(value for moved, value in moves if day <= moved <= ordered[-1]) == 0 for day in lag):
            continue  # Die Buchung liegt vor, der Depotbestand hinkt nach.
        first = ordered[-1]
        for day in reversed(ordered[1:]):
            if difference(day) != final:
                break
            first = day
        if first > start:
            result.append(UnbookedStockChange(depot_id, instrument, date.fromisoformat(first), ExactValue(canonical_decimal(format(final, "f")))))
    return tuple(result)
