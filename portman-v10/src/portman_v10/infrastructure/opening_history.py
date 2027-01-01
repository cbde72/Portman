"""V10-500: Startsaldo, der auf den Tag der ersten Buchung datiert war, samt früher nötiger Ausgleichsbuchungen berichtigen.

Nennt ein Auszug den Alten Saldo zum Tag seiner ersten Buchung, galt die Eröffnung bisher erst ab dem Folgetag; die
Buchungen dieses Tages fehlten dauerhaft im Saldo. Neue Importe rechnen richtig. Gespeicherte Eröffnungen ändert nur diese
Korrektur, weil Kontoauflösungen und manuelle Buchungen den Fehler ausgeglichen haben können: Alles geschieht in einer
Transaktion, die Vorschau rechnet denselben Ablauf und verwirft ihn.
"""
from __future__ import annotations

from datetime import date, datetime

from portman_v10.application.contracts import (
    ApplicationError, ErrorCode, OpeningCorrection, OpeningCorrectionAccount, OpeningCorrectionEntry,
)
from portman_v10.domain.values import sum_decimal_text

_CLOSING_TABLES = ("cash_flow_classifications", "import_contributions", "positions", "events")


class _Discard(Exception):
    """Verwirft die Transaktion der Vorschau."""


def has_undercounted_start(connection, account_id: str, currency: str) -> bool:
    """Zählen Buchungen des frühesten Auszugs vom Tag seines Alten Saldos nicht mit?"""
    return connection.execute(
        "SELECT 1 FROM opening_entries o JOIN positions q ON q.position_id=o.position_id "
        "JOIN report_section_balances b ON b.import_id=o.import_id AND b.document_id=o.document_id "
        " AND b.account_id=q.account_id AND b.currency=q.currency "
        "JOIN event_documents d ON d.document_id=o.document_id AND d.event_id<>o.event_id "
        "JOIN positions p ON p.event_id=d.event_id AND p.account_id=q.account_id AND p.currency=q.currency "
        "WHERE o.source_kind='report' AND q.account_id=? AND q.currency=? AND p.effective_date=b.opening_date AND p.instrument_id IS NULL "
        "AND date(b.opening_date,'+1 day')=o.effective_date LIMIT 1", (account_id, currency)).fetchone() is not None


def _affected(connection) -> set[tuple[str, str]]:
    keys = connection.execute("SELECT DISTINCT q.account_id,q.currency FROM opening_entries o JOIN positions q "
                              "ON q.position_id=o.position_id WHERE o.source_kind='report'").fetchall()
    return {(row[0], row[1]) for row in keys if has_undercounted_start(connection, row[0], row[1])}


def _opening_days(connection, keys) -> dict:
    return {key: date.fromisoformat(row[0]) for key in keys if (row := connection.execute(
        "SELECT o.effective_date FROM opening_entries o JOIN positions q ON q.position_id=o.position_id "
        "WHERE o.source_kind='report' AND q.account_id=? AND q.currency=?", key).fetchone())}


def _refresh(store, connection, keys, revision: int) -> None:
    store._refresh_balance_index_assets(connection, {(account, f"CURRENCY:{currency}", currency, None) for account, currency in keys}, revision)


def _groundless_closings(store, connection, keys) -> list[dict]:
    """Kontoauflösungen betroffener Konten, deren Restsaldo es nach der Korrektur nie gab (Saldo davor 0)."""
    found = []
    for account_id, currency in sorted(keys):
        for row in connection.execute(
                "SELECT e.event_id,e.booking_date,e.original_text,p.amount_decimal,t.event_id AS target_event,t.account_id AS target_account "
                "FROM events e JOIN positions p ON p.event_id=e.event_id "
                "JOIN positions t ON t.event_id=substr(e.event_id,1,length(e.event_id)-4)||'-in' "
                "WHERE e.kind='INTERNAL_TRANSFER' AND e.event_id LIKE 'closing-%-out' AND p.account_id=? AND p.currency=?",
                (account_id, currency)).fetchall():
            after = store._indexed_cash_balance(connection, account_id, currency, date.fromisoformat(row["booking_date"]))
            if after is not None and after == sum_decimal_text([row["amount_decimal"]]):
                found.append({**dict(row), "account_id": account_id, "currency": currency})
    return found


def _correct(store, connection, manual_ids, revision: int) -> OpeningCorrection:
    from portman_v10.infrastructure.manual_cash_bookings import _SELECT, EVENT_PREFIX, delete_booking

    today = date.max
    affected = _affected(connection)
    if not affected:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Kein Startsaldo ist zu berichtigen")
    old_days = _opening_days(connection, affected)
    cash = {(row[0], row[1]) for row in connection.execute(
        "SELECT account_id,currency FROM accounts WHERE kind='cash'")}
    before = {key: store._indexed_cash_balance(connection, *key, today) for key in cash | affected}
    new_revision = store._bump_metadata_revision(connection, refresh_index_revision=False)
    store._refresh_report_openings(connection, affected, datetime.now().astimezone().isoformat(), redate=True)
    new_days = _opening_days(connection, affected)
    _refresh(store, connection, affected, new_revision)
    closings = _groundless_closings(store, connection, affected)
    touched = affected | {(item["target_account"], item["currency"]) for item in closings}
    # Manuelle Buchungen nur auf den betroffenen Konten anbieten; welche ein bloßer Ausgleich ist, weiß allein der Nutzer.
    offered = [row for row in connection.execute(_SELECT + " ORDER BY p.effective_date,e.event_id", (len(EVENT_PREFIX), EVENT_PREFIX))
               if (row["account_id"], row["currency"]) in touched]
    entries = tuple(OpeningCorrectionEntry(row["event_id"][len(EVENT_PREFIX):], row["account_id"], date.fromisoformat(row["effective_date"]),
                                           row["amount_decimal"], row["currency"], row["purpose"],
                                           row["event_id"][len(EVENT_PREFIX):] in manual_ids) for row in offered)
    if set(manual_ids) - {item.entry_id for item in entries}:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Eine ausgewählte manuelle Buchung gehört nicht zu den betroffenen Konten")
    for item in closings:
        for event_id in (item["event_id"], item["target_event"]):
            connection.execute("DELETE FROM cash_flow_classifications WHERE linked_event_id=?", (event_id,))
        for event_id in (item["event_id"], item["target_event"]):
            for table in _CLOSING_TABLES:
                connection.execute(f"DELETE FROM {table} WHERE event_id=?", (event_id,))
        store._record_manual_change(connection, new_revision, "account_closing", item["event_id"], "delete", item, None)
    for item in entries:
        if item.selected:
            delete_booking(store, connection, item.entry_id, new_revision)
    _refresh(store, connection, touched, new_revision)
    for (account_id, currency), day in sorted(new_days.items()):
        store._record_manual_change(connection, new_revision, "report_opening", account_id, "update",
                                    {"effective_date": old_days[account_id, currency].isoformat(), "currency": currency},
                                    {"effective_date": day.isoformat(), "currency": currency})
    from portman_v10.infrastructure.statement_gaps import read_statement_gaps
    gaps = tuple(gap for gap in read_statement_gaps(store, connection) if (gap.account_id, gap.currency) in touched)
    accounts = tuple(OpeningCorrectionAccount(
        account_id, currency, old_days.get((account_id, currency)), new_days.get((account_id, currency)), before[account_id, currency],
        store._indexed_cash_balance(connection, account_id, currency, today)) for account_id, currency in sorted(touched))
    return OpeningCorrection(accounts, tuple(OpeningCorrectionEntry(
        item["event_id"], item["account_id"], date.fromisoformat(item["booking_date"]), item["amount_decimal"], item["currency"],
        item["original_text"], True) for item in closings), entries, gaps, revision)


def preview_opening_correction(store, manual_ids=()) -> OpeningCorrection | None:
    """Ergebnis der Korrektur, ohne etwas zu speichern; None, wenn kein Konto betroffen ist."""
    connection = store.connect()
    try:
        if not _affected(connection):
            return None
    finally:
        connection.close()
    result = None
    try:
        with store.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            result = _correct(store, connection, tuple(manual_ids), revision)
            raise _Discard
    except _Discard:
        return result


def apply_opening_correction(store, manual_ids, expected_data_revision: int) -> OpeningCorrection:
    with store.transaction() as connection:
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        if revision != expected_data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; bitte die Korrektur neu prüfen")
        return _correct(store, connection, tuple(manual_ids), revision)
