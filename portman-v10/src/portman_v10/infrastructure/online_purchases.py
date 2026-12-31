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
_NUMBER = r"(?:[1-9]\d{0,2}(?:\.\d{3})+|\d+)(?:,\d+)?"  # Punkt nur vor Dreiergruppen; „0.608“ bleibt unlesbar
_SECURITY = re.compile(rf"(?P<name>.+?)\s?ISIN\s?(?P<isin>[A-Z]{{2}}[A-Z0-9]{{9}}\d)\s?STK\s?(?P<quantity>{_NUMBER})")
_CRYPTO = re.compile(rf"KRY\s?\d+ (?P<name>.+?) STK\s?(?P<quantity>{_NUMBER}) Kurs (?P<currency>[A-Z]{{3}}) (?P<price>{_NUMBER})")
_DUPLICATE_DAYS = 10
CHANGE_WINDOW_DAYS = 45  # so lange bleibt ein nicht gebuchter Zugang sichtbar; bis dahin liegt der Monatsauszug vor
_BASE_AHEAD_DAYS = 10    # so lange vor der Buchung kann der erste Bestand einen Kauf schon zeigen
_REPORT_LAG_DAYS = 4     # so spät kann der Depotbestand einen gebuchten Kauf erst zeigen


# V10-493: Der Import einer Belastung oder Gutschrift ist auch der Abruf, der eine nach der Rücknahme stehen gebliebene
# (von Hand eingeordnete) Buchung wieder belegt.
_CARRIES = ("(c.action='create' OR c.action='link' AND EXISTS (SELECT 1 FROM import_contributions o JOIN imports r ON r.import_id=o.import_id "
            "AND r.status='rolled_back' WHERE o.event_id=c.event_id AND o.field_name='event' AND o.action='create') "
            "AND NOT EXISTS (SELECT 1 FROM import_contributions o JOIN imports r ON r.import_id=o.import_id AND r.status='committed' "
            "WHERE o.event_id=c.event_id AND o.action='create' AND o.field_name IN ('event',c.field_name)))")


def _decimal(text):
    return Decimal(text.replace(".", "").replace(",", "."))


def _security_or_coin(text, amount, currency):
    """(Art, ISIN oder Kryptoname, Stück) aus dem Buchungstext, ohne Rücksicht auf Kauf oder Gutschrift."""
    text, amount = " ".join((text or "").split()), abs(Decimal(amount))
    match = _CRYPTO.fullmatch(text)
    if match:
        quantity = _decimal(match["quantity"])
        if quantity > 0 and match["currency"] == currency and abs(quantity * _decimal(match["price"]) - amount) <= Decimal("0.01"):
            return "crypto", match["name"], canonical_decimal(format(quantity, "f"))
        return None
    match = _SECURITY.fullmatch(text)
    if match and _decimal(match["quantity"]) > 0:
        return "security", match["isin"], canonical_decimal(format(_decimal(match["quantity"]), "f"))
    return None


def purchase_of(text, amount, currency, booked, value_date):
    """(Art, ISIN oder Kryptoname, Stück) einer eindeutig als Kauf lesbaren Geldbuchung, sonst None."""
    if Decimal(amount) >= 0:
        return None
    found = _security_or_coin(text, amount, currency)
    return found if found and (found[0] == "crypto" or (value_date and value_date >= booked)) else None


def _cancelled(connection, without_event=None):
    """V10-480: Geldpositionen von Belastungen, zu denen eine gleich hohe Gutschrift mit gleichem Papier und gleicher Stückzahl gehört.

    Das ist die Stornierung eines Kaufs oder der Storno eines Verkaufs; beides ändert den Bestand nicht. Jede Gutschrift
    zählt für höchstens eine Belastung, zuerst für die letzte davor. V10-481: Eine Gutschrift mit Verkaufsbeleg ist kein
    Storno. Ergebnis: Geldposition → (Tag, Import) der Gutschrift; ``without_event`` lässt eine Gutschrift aus."""
    credits, debits, result, seen = [], {}, {}, set()
    for row in connection.execute(
            "SELECT DISTINCT p.position_id,p.account_id,p.currency,p.amount_decimal,p.effective_date,e.purpose,e.original_text,"
            "e.event_id,c.import_id,e.kind='CASH_BOOKING' AND NOT EXISTS (SELECT 1 FROM positions q WHERE q.event_id=e.event_id "
            "AND q.instrument_id IS NOT NULL) AS plain "
            "FROM import_job_documents d JOIN import_jobs j ON j.job_id=d.job_id JOIN imports i ON i.import_id=j.import_id AND i.status='committed' "
            "JOIN import_contributions c ON c.import_id=j.import_id AND c.document_id=d.document_id AND " + _CARRIES + " "
            "JOIN events e ON e.event_id=c.event_id JOIN positions p ON p.event_id=e.event_id AND c.field_name='position:'||p.position_id "
            "AND p.currency IS NOT NULL WHERE d.plugin_id=? ORDER BY p.effective_date,p.position_id", (PLUGIN,)):
        found = _security_or_coin(row["purpose"] or row["original_text"], row["amount_decimal"], row["currency"])
        if found and row["position_id"] not in seen:
            seen.add(row["position_id"])
            key = (row["account_id"], row["currency"], abs(Decimal(row["amount_decimal"])), found)
            entry = (date.fromisoformat(row["effective_date"]), row["position_id"])
            if Decimal(row["amount_decimal"]) < 0:
                debits.setdefault(key, []).append(entry)
            elif row["plain"] and row["event_id"] != without_event:
                credits.append((key, entry[0], row["import_id"]))
    for key, day, origin in credits:
        near = [entry for entry in debits.get(key, ()) if abs((entry[0] - day).days) <= _DUPLICATE_DAYS and entry[1] not in result]
        if near:
            result[min(near, key=lambda entry: (entry[0] > day, abs((entry[0] - day).days)))[1]] = (day, origin)
    return result


def _release_cancelled(connection, cancelled, revision):
    """Nimmt die Stücke eines stornierten Onlinekaufs zurück, solange kein Beleg und keine Verwendung an ihnen hängt."""
    touched = set()
    for cash_id in sorted(cancelled):
        for row in connection.execute(
                "SELECT q.position_id,q.event_id,q.account_id,q.instrument_id,c.import_id FROM positions p "
                "JOIN events e ON e.event_id=p.event_id AND e.kind='BUY' "
                "JOIN positions q ON q.event_id=p.event_id AND q.instrument_id IS NOT NULL "
                "JOIN import_contributions c ON c.event_id=q.event_id AND c.field_name='position:'||q.position_id AND c.action='create' "
                "JOIN import_jobs j ON j.import_id=c.import_id "
                "JOIN import_job_documents d ON d.job_id=j.job_id AND d.document_id=c.document_id AND d.plugin_id=? WHERE p.position_id=? "
                "AND (SELECT count(*) FROM import_contributions o WHERE o.event_id=q.event_id AND o.field_name=c.field_name)=1 "
                "AND NOT EXISTS (SELECT 1 FROM document_assignments a WHERE a.assigned_event_id=q.event_id) "
                "AND NOT EXISTS (SELECT 1 FROM acquisition_lots l WHERE l.origin_position_id=q.position_id AND ("
                "EXISTS (SELECT 1 FROM sale_lot_allocations s WHERE s.lot_id=l.lot_id) "
                "OR EXISTS (SELECT 1 FROM lot_quantity_consumptions s WHERE s.lot_id=l.lot_id) "
                "OR EXISTS (SELECT 1 FROM lot_allocations s WHERE s.lot_id=l.lot_id) "
                "OR EXISTS (SELECT 1 FROM corporate_action_lot_sources s WHERE s.lot_id=l.lot_id)))", (PLUGIN, cash_id)).fetchall():
            connection.execute("DELETE FROM positions WHERE position_id=?", (row["position_id"],))
            connection.execute("DELETE FROM import_contributions WHERE event_id=? AND (field_name=? OR (field_name='kind' AND import_id=? "
                               "AND action='set' AND previous_value_text='CASH_BOOKING'))",
                               (row["event_id"], f"position:{row['position_id']}", row["import_id"]))
            connection.execute("UPDATE events SET kind='CASH_BOOKING',revision=revision+1 WHERE event_id=?", (row["event_id"],))
            connection.execute("DELETE FROM position_cash_types WHERE position_id=? AND movement_type='SECURITY_BUY' AND source_kind='import'",
                               (cash_id,))
            connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) VALUES(?,'transaction',?,?)",
                               (revision, row["event_id"], row["import_id"]))
            touched.add((row["account_id"], f"INSTRUMENT:{row['instrument_id']}", None, row["instrument_id"]))
    return touched


_NOTICE = "Mögliches Storno: "


def _doubtful(store, connection, cancelled):
    """V10-481: Käufe, deren Stücke trotz einer gleich hohen Gutschrift gebucht sind: Vorgang → (Tag, Import, Tag der Einlieferung).

    Die Stücke trägt ein Beleg oder (V10-492) eine Einlieferung von Hand, die für den wartenden Kauf steht; im ersten Fall ist
    der letzte Wert None. V10-483: Sind dieselben Stücke als Auslieferung erfasst, ist das Storno erledigt; je Auslieferung ein
    Kauf. V10-492: Das gilt nur nahe der Gutschrift, eine spätere Auslieferung ist ein anderer Vorgang."""
    result, used = {}, set()
    delivered = {}
    open_purchases = _open_purchases(store, connection, {}) if cancelled else ()
    waiting = [value for value in open_purchases if value[0]["position_id"] in cancelled]
    if waiting:
        taken = {found[2] for found in _covered(
            connection, [value for value in open_purchases if value[0]["position_id"] not in cancelled]).values()}
        covered = _covered(connection, waiting, taken)
        for row, _kind, quantity, instrument, account in waiting:
            if covered.get(row["position_id"], (None, False))[1]:
                delivered[row["position_id"]] = ({"event_id": row["event_id"], "account_id": account, "instrument_id": instrument,
                                                  "quantity_decimal": quantity, "effective_date": row["effective_date"]},
                                                 covered[row["position_id"]][0])
    for cash_id, (credited, origin) in cancelled.items():
        row = connection.execute("SELECT e.event_id,q.account_id,q.instrument_id,q.quantity_decimal,q.effective_date FROM positions p "
                                 "JOIN events e ON e.event_id=p.event_id AND e.kind='BUY' "
                                 "JOIN positions q ON q.event_id=e.event_id AND q.instrument_id IS NOT NULL WHERE p.position_id=? LIMIT 1",
                                 (cash_id,)).fetchone()
        by_hand = None
        if row is None and cash_id in delivered:
            row, by_hand = delivered[cash_id]
        if row is None:
            continue
        first = min(date.fromisoformat(row["effective_date"]), by_hand or credited, credited)
        removed = next((value[0] for value in connection.execute(
            "SELECT p.position_id FROM positions p JOIN events e ON e.event_id=p.event_id AND e.kind='DELIVERY_OUTBOUND' "
            "WHERE p.account_id=? AND p.instrument_id=? AND p.quantity_decimal=? COLLATE PORTMAN_DECIMAL AND p.effective_date>=? "
            "AND julianday(p.effective_date)-julianday(?)<=? "
            "ORDER BY abs(julianday(p.effective_date)-julianday(?)),p.effective_date,p.position_id",
            (row["account_id"], row["instrument_id"], "-" + row["quantity_decimal"], first.isoformat(), credited.isoformat(),
             _DUPLICATE_DAYS, credited.isoformat())) if value[0] not in used), None)
        if removed is None:
            result[row["event_id"]] = (credited, origin, by_hand)
        else:
            used.add(removed)
    return result


def doubtful_purchases(store, connection):
    return _doubtful(store, connection, _cancelled(connection))


_WAITING = "Stücke schon eingeliefert: "


def _note_open_questions(store, connection, cancelled, waiting):
    """Hinweis am Vorgang statt stiller Korrektur; er entfällt, sobald die Frage geklärt ist.

    V10-483: Auch ein Kauf, der wegen einer Einlieferung von Hand nur als Geldbuchung geführt wird, trägt einen Hinweis."""
    wanted = {(event_id, f"{_NOTICE}Gutschrift in gleicher Höhe am {day:%d.%m.%Y}. Wurde der Kauf storniert, "
               + ("die Kaufabrechnung zurücknehmen " if by_hand is None else f"die Einlieferung vom {by_hand:%d.%m.%Y} von Hand löschen ")
               + "oder die Stücke zum Tag der Gutschrift als Auslieferung erfassen; bei einem Verkauf fehlt die Verkaufsabrechnung."): origin
              for event_id, (day, origin, by_hand) in _doubtful(store, connection, cancelled).items()}
    wanted.update({(event_id, f"{_WAITING}Die Einlieferung vom {day:%d.%m.%Y} von Hand gilt als dieser Kauf. Ist sie ein anderer Zugang, "
                    "beim Zuordnen der Kaufabrechnung „Eigener Kauf“ ankreuzen; sonst nach Eingang der Abrechnung die Einlieferung löschen."): origin
                   for event_id, (day, origin) in waiting.items()})
    for row in connection.execute("SELECT item_id,event_id,item_text FROM event_completeness_items WHERE item_kind='notice' AND (item_text LIKE ? OR item_text LIKE ?)",
                                  (_NOTICE + "%", _WAITING + "%")).fetchall():
        if wanted.pop((row["event_id"], row["item_text"]), None) is None:
            connection.execute("DELETE FROM event_completeness_items WHERE item_id=?", (row["item_id"],))
    for (event_id, text), origin in wanted.items():
        connection.execute("INSERT OR IGNORE INTO event_completeness_items(item_id,event_id,item_text,item_kind,source_import_id) "
                           "VALUES(?,?,?,'notice',?)", (uuid4().hex, event_id, text, origin))


def nearest_pairs(purchases, deliveries, fits):
    """Eine Zuordnung für alle Wege: jede Erfassung steht für höchstens einen Kauf, das zeitlich nächste Paar zuerst.

    ``purchases`` und ``deliveries``: Schlüssel → Tag; bei gleichem Abstand gilt der frühere Kauf. Ergebnis: Kauf → Erfassung."""
    result, used = {}, set()
    for _distance, _day, purchase, delivery in sorted(
            (abs((delivered - day).days), day, purchase, delivery) for purchase, day in purchases.items()
            for delivery, delivered in deliveries.items() if abs((delivered - day).days) <= _DUPLICATE_DAYS and fits(purchase, delivery)):
        if purchase not in result and delivery not in used:
            result[purchase] = delivery
            used.add(delivery)
    return result


def booked_purchase_day(connection, account_id, instrument_id, quantity, day):
    """V10-483: Tag des nächsten schon mit Stücken gebuchten Kaufs derselben Stückzahl nahe ``day``, sonst None."""
    around = [(day + timedelta(days=offset)).isoformat() for offset in (-_DUPLICATE_DAYS, _DUPLICATE_DAYS)]
    row = connection.execute(
        "SELECT p.effective_date FROM positions p JOIN events e ON e.event_id=p.event_id AND e.kind='BUY' WHERE p.account_id=? "
        "AND p.instrument_id=? AND p.quantity_decimal=? COLLATE PORTMAN_DECIMAL AND p.effective_date BETWEEN ? AND ? "
        "ORDER BY abs(julianday(p.effective_date)-julianday(?)),p.effective_date LIMIT 1",
        (account_id, instrument_id, quantity, *around, day.isoformat())).fetchone()
    return date.fromisoformat(row[0]) if row else None


OWN_ADDITION = "own_addition"
_NOT_OWN = (f"AND NOT EXISTS (SELECT 1 FROM import_contributions own WHERE own.event_id=p.event_id AND own.source_kind='manual' "
            f"AND own.field_name='{OWN_ADDITION}') ")


def mark_own_addition(connection, position_id, now):
    """V10-492: Die Einlieferung ist laut Nutzer ein eigener Zugang („Eigener Zugang“, „Eigener Kauf“); sie steht für keinen Kauf mehr."""
    connection.execute(
        "INSERT INTO import_contributions(contribution_id,event_id,source_kind,target_type,field_name,action,value_text,created_at) "
        f"SELECT ?,p.event_id,'manual','event','{OWN_ADDITION}','set','1',? FROM positions p WHERE p.position_id=? {_NOT_OWN}",
        (uuid4().hex, now, position_id))


def loose_delivery(connection, account_id, instrument_id, quantity, day, rivals=()):
    """V10-480: (Tag, Position) einer von Hand erfassten Einlieferung derselben Stücke nahe ``day``, sonst None.

    V10-481: Jede Einlieferung steht für höchstens einen Kauf, den zeitlich nächsten; ``rivals`` sind die Handelstage der
    anderen Käufe über dieselben Stücke, die ebenfalls noch keine Stücke haben."""
    around = [(day + timedelta(days=offset)).isoformat() for offset in (-_DUPLICATE_DAYS, _DUPLICATE_DAYS)]
    deliveries = {row["position_id"]: date.fromisoformat(row["effective_date"]) for row in connection.execute(
        "SELECT p.position_id,p.effective_date FROM positions p JOIN events e ON e.event_id=p.event_id AND e.kind='DELIVERY_INBOUND' "
        "WHERE p.account_id=? AND p.instrument_id=? AND p.quantity_decimal=? COLLATE PORTMAN_DECIMAL AND p.effective_date BETWEEN ? AND ? "
        "AND NOT EXISTS (SELECT 1 FROM import_contributions c WHERE c.event_id=e.event_id AND c.source_kind='import') "
        f"{_NOT_OWN}ORDER BY p.position_id", (account_id, instrument_id, quantity, *around))}
    # Der eigene Kauf hat Nummer 0; bei gleichem Abstand gilt der frühere Handelstag, dann der andere Beleg.
    pairs = nearest_pairs({-number: traded for number, traded in enumerate((day, *rivals))}, deliveries, lambda *_: True)
    return (deliveries[pairs[0]], pairs[0]) if 0 in pairs else None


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


def _open_purchases(store, connection, cancelled):
    """Eindeutig lesbare, noch als Geldbuchung geführte Onlinekäufe: (Zeile, Art, Stück, Instrument, Depot)."""
    rows = connection.execute(
        "SELECT DISTINCT e.event_id,e.original_text,e.purpose,e.booking_date,e.value_date,p.position_id,p.account_id,p.currency,"
        "p.amount_decimal,p.effective_date,c.import_id,c.document_id FROM events e "
        "JOIN positions p ON p.event_id=e.event_id AND p.currency IS NOT NULL AND p.amount_decimal LIKE '-%' "
        "JOIN import_contributions c ON c.event_id=e.event_id AND c.field_name='position:'||p.position_id AND " + _CARRIES + " "
        "JOIN imports i ON i.import_id=c.import_id AND i.status='committed' "
        "JOIN import_jobs j ON j.import_id=c.import_id "
        "JOIN import_job_documents d ON d.job_id=j.job_id AND d.document_id=c.document_id AND d.plugin_id=? "
        "WHERE e.kind='CASH_BOOKING' AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id)=1 "
        "ORDER BY p.effective_date,e.event_id", (PLUGIN,)).fetchall()
    result, seen = [], set()
    for row in rows:
        if row["position_id"] in cancelled or row["position_id"] in seen:
            continue
        seen.add(row["position_id"])
        purchase = purchase_of(row["purpose"] or row["original_text"], row["amount_decimal"], row["currency"],
                               row["booking_date"], row["value_date"])
        target = _target(store, connection, row, *purchase[:2]) if purchase else None
        if target is not None:
            result.append((row, purchase[0], purchase[2], *target))
    known = {value[0]["position_id"] for value in result} | set(cancelled)
    for row in connection.execute(
            "SELECT e.event_id,p.position_id,p.account_id,p.currency,p.amount_decimal,p.effective_date,c.import_id,c.document_id,c.value_text "
            "FROM import_contributions c JOIN imports i ON i.import_id=c.import_id AND i.status<>'rolled_back' "
            "JOIN events e ON e.event_id=c.event_id AND e.kind='CASH_BOOKING' JOIN positions p ON p.event_id=e.event_id AND p.currency IS NOT NULL "
            "WHERE c.field_name=? AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id)=1 "
            "ORDER BY p.effective_date,e.event_id,c.created_at", (HELD_PURCHASE,)):
        if row["position_id"] not in known:
            known.add(row["position_id"])
            held = json.loads(row["value_text"])
            result.append((row, held["kind"], held["quantity"], held["instrument_id"], held["account_id"]))
    return result


HELD_PURCHASE = "held_purchase"


def hold_statement_purchase(store, connection, import_id, document_id, event_id, cash, kind, quantity, instrument, account, now):
    """V10-492: Steht eine Einlieferung von Hand für diesen Kauf laut Kontoauszug? Dann bleibt er Geldbuchung und wird vorgemerkt.

    Dieselbe Zuordnung wie beim Onlineabruf; entfällt die Einlieferung, bucht ``book_online_purchases`` die Stücke nach."""
    others = [value for value in _open_purchases(store, connection, _cancelled(connection)) if value[0]["position_id"] != cash["position_id"]]
    if not _covered(connection, [*others, (cash, kind, quantity, instrument, account)]).get(cash["position_id"], (None, False))[1]:
        return False
    if connection.execute("SELECT 1 FROM import_contributions WHERE event_id=? AND import_id=? AND document_id IS ? AND field_name=?",
                          (event_id, import_id, document_id, HELD_PURCHASE)).fetchone() is None:
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,"
            "value_text,created_at) VALUES(?,?,?,?,'import','event',?,'link',?,?)",
            (uuid4().hex, import_id, event_id, document_id, HELD_PURCHASE,
             json.dumps({"kind": kind, "quantity": quantity, "instrument_id": instrument, "account_id": account}, sort_keys=True), now))
    return True


def _covered(connection, purchases, taken=frozenset()):
    """Geldpositionen der Käufe, deren Stücke schon ohne Geldbuchung erfasst sind (z. B. als Einlieferung von Hand).

    V10-478: je Erfassung höchstens ein Kauf; eine Eröffnung enthält nur Käufe bis zu ihrem Tag. V10-483: Unter mehreren
    Käufen gilt der zeitlich nächste, wie bei den Abrechnungen. Ergebnis: Geldposition → (Tag, ob Einlieferung von Hand, Erfassung).
    ``taken``: schon vergebene Erfassungen. V10-492: Ein eigener Zugang laut Nutzer steht für keinen Kauf."""
    groups, result = {}, {}
    for row, _kind, quantity, instrument, account in purchases:
        groups.setdefault((account, instrument, quantity), {})[row["position_id"]] = date.fromisoformat(row["effective_date"])
    for (account, instrument, quantity), days in groups.items():
        found = {value["position_id"]: value for value in connection.execute(
            "SELECT p.position_id,p.effective_date,EXISTS (SELECT 1 FROM opening_entries o WHERE o.position_id=p.position_id) AS opening,"
            "EXISTS (SELECT 1 FROM events e WHERE e.event_id=p.event_id AND e.kind='DELIVERY_INBOUND' AND NOT EXISTS "
            "(SELECT 1 FROM import_contributions c WHERE c.event_id=e.event_id AND c.source_kind='import')) AS by_hand "
            "FROM positions p WHERE p.account_id=? AND p.instrument_id=? AND p.quantity_decimal=? COLLATE PORTMAN_DECIMAL "
            "AND p.effective_date BETWEEN ? AND ? AND NOT EXISTS (SELECT 1 FROM positions q WHERE q.event_id=p.event_id AND q.currency IS NOT NULL) " + _NOT_OWN,
            (account, instrument, quantity, (min(days.values()) - timedelta(days=_DUPLICATE_DAYS)).isoformat(),
             (max(days.values()) + timedelta(days=_DUPLICATE_DAYS)).isoformat())) if value["position_id"] not in taken}
        recorded = {key: date.fromisoformat(value["effective_date"]) for key, value in found.items()}
        pairs = nearest_pairs(days, recorded, lambda purchase, key: not found[key]["opening"] or recorded[key] >= days[purchase])
        result.update({purchase: (recorded[key], bool(found[key]["by_hand"]), key) for purchase, key in pairs.items()})
    return result


def waiting_purchases(store, connection):
    """V10-483: Onlinekäufe, für die eine Einlieferung von Hand steht: Vorgang → ((Tag, Position) der Einlieferung, Depot, Instrument, Stück, Kauftag, Betrag)."""
    purchases = _open_purchases(store, connection, _cancelled(connection))
    covered = _covered(connection, purchases)
    return {row["event_id"]: (covered[row["position_id"]][::2], account, instrument, quantity, date.fromisoformat(row["effective_date"]),
                              row["amount_decimal"])
            for row, _kind, quantity, instrument, account in purchases if covered.get(row["position_id"], (None, False))[1]}


def book_online_purchases(store, connection, revision, now, *, sold_event=None):
    """Bucht alle eindeutigen, noch als Geldbuchung geführten Käufe; auch solche aus früheren Abrufen.

    V10-481: ``sold_event`` ist eine Gutschrift, die gerade ihren Verkaufsbeleg erhält. Dann wird nur der Kauf gebucht, den
    sie bisher als vermeintliches Storno aufgehoben hat, damit der Verkauf dessen Tranche verbrauchen kann."""
    cancelled = _cancelled(connection)
    only = None
    if sold_event is not None:
        remaining = _cancelled(connection, sold_event)
        only, cancelled = set(cancelled) - set(remaining), remaining
        if not only:
            return set()
    else:
        # Kauf ohne Stücke, dessen Vorgangsart kein Beleg mehr trägt (Abrechnung und Auszug zurückgenommen): wieder Geldbuchung.
        connection.execute(
            "UPDATE events SET kind='CASH_BOOKING',revision=revision+1 WHERE kind='BUY' "
            "AND NOT EXISTS (SELECT 1 FROM positions q WHERE q.event_id=events.event_id AND q.instrument_id IS NOT NULL) "
            "AND NOT EXISTS (SELECT 1 FROM import_contributions k WHERE k.event_id=events.event_id AND k.field_name='kind') "
            "AND EXISTS (SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id AND i.status='committed' "
            "JOIN import_jobs j ON j.import_id=c.import_id JOIN import_job_documents d ON d.job_id=j.job_id AND d.document_id=c.document_id "
            "WHERE c.event_id=events.event_id AND (c.field_name='event' AND c.action='create' OR c.field_name LIKE 'position:%' "
            "AND c.action='link' AND " + _CARRIES + ") AND d.plugin_id=?)", (PLUGIN,))
    touched = _release_cancelled(connection, cancelled, revision) if only is None else set()
    purchases = _open_purchases(store, connection, cancelled)
    covered = _covered(connection, purchases)
    for row, kind, quantity, instrument, account in purchases:
        event_id, origin, document, day = row["event_id"], row["import_id"], row["document_id"], row["effective_date"]
        if row["position_id"] in covered or (only is not None and row["position_id"] not in only):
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
    if only is None:
        _note_open_questions(store, connection, cancelled, {
            row["event_id"]: (covered[row["position_id"]][0], row["import_id"])
            for row, *_target_values in purchases if covered.get(row["position_id"], (None, False))[1]})
    return touched


def _booked(connection, depot_id, after, until):
    result = {}
    for row in connection.execute(
            "SELECT instrument_id,quantity_decimal,effective_date FROM positions WHERE account_id=? AND instrument_id IS NOT NULL "
            "AND quantity_decimal IS NOT NULL AND effective_date>? AND effective_date<=?", (depot_id, after, until)):
        result.setdefault(row["instrument_id"], []).append((row["effective_date"], Decimal(row["quantity_decimal"])))
    return result


def lag_options(moves, report_day):
    """Mögliche Stückzahlen, um die ein Depotbestand den Buchungen nachhinkt (Kauf kurz davor) oder vorauseilt (Buchung folgt)."""
    day = date.fromisoformat(report_day)
    offsets = sorted(((date.fromisoformat(moved) - day).days, value) for moved, value in moves)
    late = [value for offset, value in offsets if -_REPORT_LAG_DAYS < offset <= 0]
    early = [value for offset, value in offsets if 0 < offset < _BASE_AHEAD_DAYS]
    return ({sum(late[index:], Decimal(0)) for index in range(len(late))}
            | {-sum(early[:index + 1], Decimal(0)) for index in range(len(early))}) - {Decimal(0)}


def _base_corrections(connection, depot_id, base, reports, booked):
    """V10-478: Buchungen, die der erste Bestand des Fensters noch nicht (oder schon vorab) enthält, je Papier.

    Beispiel: Kauf am Tag des ersten Bestands, die Bank zeigt die Stücke erst am Folgetag. Belegt wird das durch den
    vollständigen Bestand davor; ohne ihn gilt die Buchung nur dann als nachgereicht, wenn sie den Unterschied allein erklärt.
    """
    earlier = connection.execute("SELECT report_id,as_of FROM depot_report_snapshots WHERE depot_account_id=? AND complete=1 AND as_of<? "
                                 "ORDER BY as_of DESC,report_id DESC LIMIT 1", (depot_id, base)).fetchone()
    since = earlier["as_of"] if earlier else "0000-00-00"
    past = _booked(connection, depot_id, since, base)
    held = {}
    if earlier:
        for row in connection.execute("SELECT instrument_id,quantity_decimal FROM depot_report_positions WHERE report_id=? "
                                      "AND instrument_id IS NOT NULL", (earlier["report_id"],)):
            known = held.get(row["instrument_id"], Decimal(0))
            held[row["instrument_id"]] = None if known is None or row["quantity_decimal"] is None else known + Decimal(row["quantity_decimal"])
    result, unproven = {}, {}
    for instrument in {*past, *booked}:
        options = lag_options((*past.get(instrument, ()), *booked.get(instrument, ())), base)
        values = {found.get(instrument, Decimal(0)) for found in reports}
        if not options or len(values) != 1 or None in values:
            continue
        value, = values
        if earlier:
            if held.get(instrument, Decimal(0)) is None:
                continue
            gap = held.get(instrument, Decimal(0)) + sum((moved for _day, moved in past.get(instrument, ())), Decimal(0)) - value
            if gap in options:
                result[instrument] = gap
        else:
            unproven[instrument] = options
    return result, unproven


def unbooked_stock_changes(connection, depot_id, as_of):
    """Stückänderungen laut vollständigem Depotbestand ohne passende Buchung; nur Anzeige, keine Korrekturbuchung.

    Verglichen wird der Unterschied zwischen Bestand laut Bank und gebuchten Stücken am Anfang und am Ende des Fensters.
    Ein alter, gleich gebliebener Unterschied zählt daher nicht. Kapitalmaßnahmen, Eröffnungen und Käufe mit noch
    unbekannter Stückzahl im Fenster lassen keine sichere Aussage zu; das Papier entfällt dann.
    """
    last_day = as_of.isoformat()
    start = date.fromordinal(max(1, as_of.toordinal() - CHANGE_WINDOW_DAYS)).isoformat()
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
    booked = _booked(connection, depot_id, base, last_day)
    before, unproven = _base_corrections(connection, depot_id, base, held[base], booked)
    result = []
    for instrument in sorted({key for reports in held.values() for found in reports for key in found} - unclear):
        moves, opening = booked.get(instrument, ()), reported(base, instrument)
        if opening is not None and instrument in before:
            opening += before[instrument]

        def difference(day):
            quantity = reported(day, instrument)
            return None if quantity is None or opening is None else quantity - opening - sum(value for moved, value in moves if moved <= day)

        final = difference(ordered[-1])
        if not final or final in unproven.get(instrument, ()):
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
