"""V10-500: Startsaldo, der auf den Tag der ersten Buchung datiert war, samt früher nötiger Ausgleichsbuchungen berichtigen.

Nennt ein Auszug den Alten Saldo zum Tag seiner ersten Buchung, galt die Eröffnung bisher erst ab dem Folgetag; die
Buchungen dieses Tages fehlten dauerhaft im Saldo. Neue Importe rechnen richtig. Gespeicherte Eröffnungen ändert nur diese
Korrektur, weil Kontoauflösungen und manuelle Buchungen den Fehler ausgeglichen haben können: Alles geschieht in einer
Transaktion, die Vorschau rechnet denselben Ablauf und verwirft ihn.
"""
from __future__ import annotations

from datetime import date, datetime
from uuid import uuid4

from portman_v10.application.contracts import (
    ApplicationError, ErrorCode, OpeningCorrection, OpeningCorrectionAccount, OpeningCorrectionEntry,
)
from portman_v10.domain.values import compare_decimal_text, sum_decimal_text

_CLOSING_TABLES = ("cash_flow_classifications", "import_contributions", "positions", "events")


class _Discard(Exception):
    """Verwirft die Transaktion der Vorschau."""


def stated_cash(connection, account_id: str, currency: str, day: str, amount: str, import_id: str | None = None, document_id: str | None = None) -> bool:
    """Nennt ein übernommener Auszug an diesem Tag diesen Betrag? Auch wenn die Zeile als schon gebucht übergangen wurde."""
    from portman_v10.infrastructure.preview_codec import decode_preview

    # Nur Auszüge dieses Kontos lesen: Die Textsuche über alle Vorschauen dauerte je Aufruf fast eine Sekunde.
    sql = ("SELECT p.normalized_preview_json FROM import_previews p JOIN imports i ON i.import_id=p.import_id "
           "WHERE p.import_id IN (SELECT import_id FROM report_section_balances WHERE account_id=?) AND instr(p.normalized_preview_json,?)>0 AND instr(p.normalized_preview_json,?)>0 AND ")
    rows = connection.execute(sql + ("i.import_id=?" if import_id else "i.status=?"), (account_id, account_id, day, import_id or "committed")).fetchall()
    for payload, in rows:
        try:
            preview = decode_preview(payload)
        except (KeyError, TypeError, ValueError):
            continue
        for item in preview.items:
            if document_id is not None and item.document_id != document_id:
                continue
            if any(movement.movement_type == "cash" and movement.account_id == account_id and movement.amount and movement.date
                   and (movement.currency or currency) == currency and movement.date.isoformat() == day
                   and compare_decimal_text(movement.amount.text, amount) == 0 for movement in item.movements):
                return True
    return False


def books_on_opening_day(connection, account_id: str, currency: str, balance) -> bool:
    """Bucht der Auszug schon am Tag seines Alten Saldos? ``balance``: Zeile aus report_section_balances.

    Zählt auch eine Buchung, die der Import als schon vorhanden überging (z. B. Gutschrift einer Kontoauflösung)."""
    open_rows = []
    for amount, documented in connection.execute(
            "SELECT p.amount_decimal,EXISTS(SELECT 1 FROM event_documents d WHERE d.event_id=p.event_id AND d.document_id=?) FROM positions p "
            "WHERE p.account_id=? AND p.currency=? AND p.effective_date=? AND p.instrument_id IS NULL "
            "AND NOT EXISTS(SELECT 1 FROM opening_entries o WHERE o.event_id=p.event_id)",
            (balance["document_id"], account_id, currency, balance["opening_date"])):
        if documented:
            return True
        open_rows.append(amount)
    return any(stated_cash(connection, account_id, currency, balance["opening_date"], amount, balance["import_id"], balance["document_id"])
               for amount in open_rows if amount is not None)


def has_undercounted_start(connection, account_id: str, currency: str) -> bool:
    """Zählen Buchungen des frühesten Auszugs vom Tag seines Alten Saldos nicht mit?"""
    row = connection.execute(
        "SELECT b.import_id,b.document_id,b.opening_date FROM opening_entries o JOIN positions q ON q.position_id=o.position_id "
        "JOIN report_section_balances b ON b.import_id=o.import_id AND b.document_id=o.document_id "
        " AND b.account_id=q.account_id AND b.currency=q.currency "
        "WHERE o.source_kind='report' AND q.account_id=? AND q.currency=? AND date(b.opening_date,'+1 day')=o.effective_date LIMIT 1",
        (account_id, currency)).fetchone()
    return row is not None and books_on_opening_day(connection, account_id, currency, row)


def _closings(connection, keys=None) -> list[dict]:
    rows = connection.execute(
        "SELECT e.event_id,e.booking_date,e.original_text,p.account_id,p.currency,p.amount_decimal,"
        "t.event_id AS target_event,t.account_id AS target_account FROM events e JOIN positions p ON p.event_id=e.event_id "
        "JOIN positions t ON t.event_id=substr(e.event_id,1,length(e.event_id)-4)||'-in' "
        "WHERE e.event_id LIKE 'closing-%-out' AND e.kind='INTERNAL_TRANSFER' ORDER BY e.booking_date,e.event_id").fetchall()
    return [dict(row) for row in rows if keys is None or (row["account_id"], row["currency"]) in keys]


def _negated(text: str) -> str:
    return text if text == "0" else text[1:] if text.startswith("-") else "-" + text


def stale_closings(store, connection, keys=None) -> list[dict]:
    """Kontoauflösungen, nach denen das Konto nicht auf 0 steht und deren Betrag sich eindeutig berichtigen lässt.

    Beim Auflösen wird immer der ganze Restsaldo übertragen. Steht danach etwas im Konto, hat sich der Saldo davor seither
    geändert. Ein Betrag mit umgekehrtem Vorzeichen wäre keine Auflösung mehr und bleibt dem Nutzer überlassen."""
    found = []
    for item in _closings(connection, keys):
        rest = store._indexed_cash_balance(connection, item["account_id"], item["currency"], date.fromisoformat(item["booking_date"]))
        if rest is None or compare_decimal_text(rest, "0") == 0:
            continue
        amount = sum_decimal_text([item["amount_decimal"], _negated(rest)])
        if amount != "0" and amount.startswith("-") != item["amount_decimal"].startswith("-"):
            continue
        item["documented"] = connection.execute("SELECT 1 FROM event_documents WHERE event_id=?", (item["target_event"],)).fetchone() is not None \
            or stated_cash(connection, item["target_account"], item["currency"], item["booking_date"], _negated(item["amount_decimal"]))
        if item["documented"] and amount != "0":
            continue   # Die Bank bestätigt den bisherigen Betrag
        found.append({**item, "rest": rest, "new_amount": amount})
    return found


def _affected(store, connection) -> set[tuple[str, str]]:
    keys = connection.execute("SELECT DISTINCT q.account_id,q.currency FROM opening_entries o JOIN positions q "
                              "ON q.position_id=o.position_id WHERE o.source_kind='report'").fetchall()
    return {(row[0], row[1]) for row in keys if has_undercounted_start(connection, row[0], row[1])} \
        | {(item["account_id"], item["currency"]) for item in stale_closings(store, connection)}


def _opening_days(connection, keys) -> dict:
    return {key: date.fromisoformat(row[0]) for key in keys if (row := connection.execute(
        "SELECT o.effective_date FROM opening_entries o JOIN positions q ON q.position_id=o.position_id "
        "WHERE o.source_kind='report' AND q.account_id=? AND q.currency=?", key).fetchone())}


def _refresh(store, connection, keys, revision: int) -> None:
    store._refresh_balance_index_assets(connection, {(account, f"CURRENCY:{currency}", currency, None) for account, currency in keys}, revision)


def _relink_credit(connection, item) -> None:
    """Die belegte Gutschrift mit der belegten Abbuchung des aufgelösten Kontos als Umbuchung verknüpfen, wenn sie eindeutig ist."""
    debits = connection.execute(
        "SELECT p.event_id FROM positions p JOIN events e ON e.event_id=p.event_id WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? "
        "AND p.instrument_id IS NULL AND abs(julianday(p.effective_date)-julianday(?))<=5 AND EXISTS(SELECT 1 FROM event_documents d WHERE d.event_id=p.event_id) "
        "AND NOT EXISTS(SELECT 1 FROM cash_flow_classifications c WHERE c.event_id=p.event_id OR c.linked_event_id=p.event_id)",
        (item["account_id"], item["currency"], item["amount_decimal"], item["booking_date"])).fetchall()
    if len(debits) == 1:
        for event_id, other in ((debits[0][0], item["target_event"]), (item["target_event"], debits[0][0])):
            connection.execute("INSERT INTO cash_flow_classifications(classification_id,event_id,classification,linked_event_id,source_kind,revision) "
                               "VALUES(?,?,'internal_transfer',?,'manual',1)", (uuid4().hex, event_id, other))


def _correct_closing(store, connection, item, revision: int) -> None:
    before = {key: value for key, value in item.items() if key not in ("new_amount", "documented", "rest")}
    if item["new_amount"] != "0":
        for event_id, amount in ((item["event_id"], item["new_amount"]), (item["target_event"], _negated(item["new_amount"]))):
            connection.execute("UPDATE positions SET amount_decimal=? WHERE event_id=?", (amount, event_id))
            connection.execute("UPDATE events SET revision=revision+1 WHERE event_id=?", (event_id,))
        store._record_manual_change(connection, revision, "account_closing", item["event_id"], "update", before,
                                    {**before, "amount_decimal": item["new_amount"]})
        return
    events = (item["event_id"],) if item["documented"] else (item["event_id"], item["target_event"])
    for event_id in (item["event_id"], item["target_event"]):
        connection.execute("DELETE FROM cash_flow_classifications WHERE event_id=? OR linked_event_id=?", (event_id, event_id))
    for event_id in events:
        for table in _CLOSING_TABLES:
            connection.execute(f"DELETE FROM {table} WHERE event_id=?", (event_id,))
    if item["documented"]:
        _relink_credit(connection, item)
    store._record_manual_change(connection, revision, "account_closing", item["event_id"], "delete", before, None)


def _correct(store, connection, manual_ids, revision: int) -> OpeningCorrection:
    from portman_v10.infrastructure.manual_cash_bookings import _SELECT, EVENT_PREFIX, delete_booking

    today = date.max
    affected = _affected(store, connection)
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
    # Manuelle Buchungen nur auf den betroffenen Konten anbieten; welche ein bloßer Ausgleich ist, weiß allein der Nutzer.
    # Sie entfallen zuerst, weil der Restsaldo einer Kontoauflösung von ihnen abhängt.
    bookings = connection.execute(_SELECT + " ORDER BY p.effective_date,e.event_id", (len(EVENT_PREFIX), EVENT_PREFIX)).fetchall()
    selected = [row for row in bookings if row["event_id"][len(EVENT_PREFIX):] in manual_ids]
    for row in selected:
        delete_booking(store, connection, row["event_id"][len(EVENT_PREFIX):], new_revision)
    _refresh(store, connection, {(row["account_id"], row["currency"]) for row in selected}, new_revision)
    touched, closings = set(affected), {}
    # Nacheinander: Eine berichtigte Auflösung ändert den Restsaldo des Zielkontos und damit dessen eigene Auflösung.
    for _ in range(200):   # Obergrenze nur gegen einen Kreis aus Auflösungen
        item = next(iter(stale_closings(store, connection, touched)), None)
        if item is None:
            break
        _correct_closing(store, connection, item, new_revision)
        earlier = closings.get(item["event_id"], item)
        closings[item["event_id"]] = {**item, "amount_decimal": earlier["amount_decimal"]}
        keys = {(item["account_id"], item["currency"]), (item["target_account"], item["currency"])}
        touched |= keys
        _refresh(store, connection, keys, new_revision)
    entries = tuple(OpeningCorrectionEntry(row["event_id"][len(EVENT_PREFIX):], row["account_id"], date.fromisoformat(row["effective_date"]),
                                           row["amount_decimal"], row["currency"], row["purpose"], row in selected)
                    for row in bookings if (row["account_id"], row["currency"]) in touched)
    if set(manual_ids) - {item.entry_id for item in entries}:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Eine ausgewählte manuelle Buchung gehört nicht zu den betroffenen Konten")
    for (account_id, currency), day in sorted(new_days.items()):
        if old_days.get((account_id, currency)) == day:
            continue
        store._record_manual_change(connection, new_revision, "report_opening", account_id, "update",
                                    {"effective_date": old_days[account_id, currency].isoformat(), "currency": currency},
                                    {"effective_date": day.isoformat(), "currency": currency})
    from portman_v10.infrastructure.statement_gaps import read_statement_gaps
    gaps = tuple(gap for gap in read_statement_gaps(store, connection) if (gap.account_id, gap.currency) in touched)
    closed = {row[0] for row in connection.execute("SELECT account_id FROM accounts WHERE active=0")}
    after = {key: store._indexed_cash_balance(connection, *key, today) for key in touched}
    accounts = tuple(OpeningCorrectionAccount(
        *key, old_days.get(key), new_days.get(key), before[key], after[key],
        key[0] in closed and before[key] == "0" and after[key] != "0") for key in sorted(touched))
    return OpeningCorrection(accounts, tuple(OpeningCorrectionEntry(
        item["event_id"], item["account_id"], date.fromisoformat(item["booking_date"]), item["amount_decimal"], item["currency"],
        item["original_text"], True, None if item["new_amount"] == "0" else item["new_amount"], item["documented"]) for item in closings.values()), entries, gaps, revision)


def preview_opening_correction(store, manual_ids=()) -> OpeningCorrection | None:
    """Ergebnis der Korrektur, ohne etwas zu speichern; None, wenn kein Konto betroffen ist."""
    connection = store.connect()
    try:
        if not _affected(store, connection):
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
        result = _correct(store, connection, tuple(manual_ids), revision)
        if any(item.unbalanced for item in result.accounts):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ein aufgelöstes Konto hätte danach noch einen Saldo. "
                                   "Bitte die manuellen Buchungen auswählen, die diesen Fehler ausgeglichen haben.")
        return result
