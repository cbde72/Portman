"""Manuelle Geldbuchungen ohne Beleg (Nutzerauftrag 21. Dezember 2026).

Eine Ein- oder Auszahlung auf einem Geldkonto, die kein Beleg enthält. Gespeichert als gewöhnlicher Geldvorgang
(``CASH_BOOKING``) mit genau einer Geldposition in Kontowährung; Herkunft „manuell“ über ``import_contributions``
und das Änderungsprotokoll. Bestandsindex, Datenrevision und Protokoll werden atomar fortgeschrieben; die Rücknahme
entfernt Vorgang und Position wieder, solange keine Zuordnung (Klassifizierung, Verknüpfung) daran hängt.
"""
from __future__ import annotations

from datetime import date, datetime
from uuid import uuid4

from portman_v10.application.contracts import ApplicationError, ErrorCode, ManualCashBooking, ManualCashBookingInput
from portman_v10.domain.values import ExactValue

EVENT_PREFIX = "manual-cash-"


def _event_id(booking_id: str) -> str:
    return f"{EVENT_PREFIX}{booking_id}"


def _position_id(booking_id: str) -> str:
    return f"{_event_id(booking_id)}-cash"


def _optional(text: str | None) -> str | None:
    return text.strip() if text and text.strip() else None


def _booking(row, revision: int) -> ManualCashBooking:
    return ManualCashBooking(row["event_id"][len(EVENT_PREFIX):], row["event_id"], row["account_id"],
                             date.fromisoformat(row["effective_date"]), ExactValue(row["amount_decimal"]), row["currency"],
                             row["purpose"], row["counterparty"], revision)


_SELECT = ("SELECT e.event_id,e.purpose,e.counterparty,p.account_id,p.effective_date,p.amount_decimal,p.currency "
           "FROM events e JOIN positions p ON p.event_id=e.event_id "
           "WHERE e.kind='CASH_BOOKING' AND substr(e.event_id,1,?)=?")


def insert_booking(store, connection, value: ManualCashBookingInput, new_revision: int) -> str:
    """Prüft und schreibt eine Geldbuchung in der laufenden Transaktion; Revision und Bestandsindex pflegt der Aufrufer."""
    event_id, position_id, day = _event_id(value.booking_id), _position_id(value.booking_id), value.effective_date.isoformat()
    purpose, counterparty = _optional(value.purpose), _optional(value.counterparty)
    if connection.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone() is not None:
        raise ApplicationError(ErrorCode.POSSIBLE_DUPLICATE, "Diese Geldbuchung ist bereits gespeichert")
    account = connection.execute("SELECT kind,currency FROM accounts WHERE account_id=?", (value.account_id,)).fetchone()
    if account is None:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden")
    if account["kind"] != "cash":
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geldbuchungen nur auf Geldkonten")
    if account["currency"] != value.currency:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Währung muss die Kontowährung sein")
    connection.execute(
        "INSERT INTO events(event_id,kind,booking_date,value_date,original_text,completeness,revision,counterparty,"
        "counterparty_key,purpose) VALUES(?,?,?,?,?,?,1,?,?,?)",
        (event_id, "CASH_BOOKING", day, day, "Manuelle Geldbuchung ohne Beleg" + (f": {purpose}" if purpose else ""),
         "complete", counterparty, store._counterparty_key(counterparty), purpose))
    connection.execute(
        "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,"
        "effective_date) VALUES(?,?,?,?,?,NULL,NULL,?)",
        (position_id, event_id, value.account_id, value.currency, value.amount.text, day))
    connection.execute(
        "INSERT INTO import_contributions(contribution_id,source_kind,target_type,event_id,field_name,action,created_at,"
        "value_text) VALUES(?, 'manual','event',?,'event','create',?,?)",
        (uuid4().hex, event_id, datetime.now().astimezone().isoformat(), "CASH_BOOKING"))
    store._record_manual_change(connection, new_revision, "manual_cash_booking", value.booking_id, "create", None, {
        "account_id": value.account_id, "effective_date": day, "amount": value.amount.text, "currency": value.currency,
        "purpose": purpose, "counterparty": counterparty,
    })
    return event_id


def record_manual_cash_booking(store, value: ManualCashBookingInput) -> ManualCashBooking:
    if not isinstance(value, ManualCashBookingInput):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geldbuchung hat den falschen Vertragstyp")
    with store.transaction() as connection:
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        if revision != value.expected_data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Geldbuchung neu prüfen")
        new_revision = store._bump_metadata_revision(connection, refresh_index_revision=False)
        event_id = insert_booking(store, connection, value, new_revision)
        store._refresh_balance_index_assets(
            connection, {(value.account_id, f"CURRENCY:{value.currency}", value.currency, None)}, new_revision)
        row = connection.execute(_SELECT + " AND e.event_id=?", (len(EVENT_PREFIX), EVENT_PREFIX, event_id)).fetchone()
        return _booking(row, new_revision)


def list_manual_cash_bookings(store, account_id: str | None = None) -> tuple[ManualCashBooking, ...]:
    """Manuelle Geldbuchungen, neueste zuerst; optional je Konto."""
    connection = store.connect()
    try:
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        sql, params = _SELECT, [len(EVENT_PREFIX), EVENT_PREFIX]
        if account_id is not None:
            sql += " AND p.account_id=?"
            params.append(account_id)
        rows = connection.execute(sql + " ORDER BY p.effective_date DESC,e.event_id DESC", params).fetchall()
        return tuple(_booking(row, revision) for row in rows)
    finally:
        connection.close()


# Zuordnungen, die eine Rücknahme sperren: der Nutzer hat die Buchung weiterverwendet (Klassifizierung, Übertrag,
# Belegzuordnung, Dividendenstorno). Kategorien und Vollständigkeitspunkte hängen nur an der Buchung und gehen mit.
_BLOCKING = (
    ("SELECT 1 FROM cash_flow_classifications WHERE event_id=? OR linked_event_id=? LIMIT 1", 2,
     "Die Buchung ist klassifiziert oder mit einer anderen Buchung verknüpft; bitte die Zuordnung zuerst entfernen"),
    ("SELECT 1 FROM document_assignments WHERE assigned_event_id=? LIMIT 1", 1,
     "Der Buchung ist ein Beleg zugeordnet; bitte die Zuordnung zuerst entfernen"),
    ("SELECT 1 FROM dividend_reversal_links WHERE cash_event_id=? OR original_event_id=? LIMIT 1", 2,
     "Die Buchung ist mit einem Dividendenstorno verknüpft"),
    ("SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id WHERE c.event_id=? AND i.status='committed' LIMIT 1", 1,
     "Ein übernommener Beleg oder Onlineabruf bestätigt die Buchung; bitte zuerst diesen Import zurücknehmen"),
)


def delete_booking(store, connection, booking_id: str, new_revision: int):
    """Entfernt eine manuelle Geldbuchung in der laufenden Transaktion und liefert ihre bisherige Zeile."""
    event_id = _event_id(booking_id)
    row = connection.execute(_SELECT + " AND e.event_id=?", (len(EVENT_PREFIX), EVENT_PREFIX, event_id)).fetchone()
    if row is None:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Manuelle Geldbuchung nicht gefunden")
    for sql, count, message in _BLOCKING:
        if connection.execute(sql, (event_id,) * count).fetchone() is not None:
            raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT, message)
    before = {"account_id": row["account_id"], "effective_date": row["effective_date"], "amount": row["amount_decimal"],
              "currency": row["currency"], "purpose": row["purpose"], "counterparty": row["counterparty"]}
    for table in ("event_documents", "event_components", "import_contributions", "positions", "events"):
        connection.execute(f"DELETE FROM {table} WHERE event_id=?", (event_id,))
    store._record_manual_change(connection, new_revision, "manual_cash_booking", booking_id, "delete", before, None)
    return row


def delete_manual_cash_booking(store, booking_id: str, expected_data_revision: int) -> int:
    """Nimmt eine manuelle Geldbuchung revisionssicher zurück."""
    with store.transaction() as connection:
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        if revision != expected_data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Rücknahme neu prüfen")
        new_revision = store._bump_metadata_revision(connection, refresh_index_revision=False)
        row = delete_booking(store, connection, booking_id, new_revision)
        store._refresh_balance_index_assets(
            connection, {(row["account_id"], f"CURRENCY:{row['currency']}", row["currency"], None)}, new_revision)
        return new_revision
