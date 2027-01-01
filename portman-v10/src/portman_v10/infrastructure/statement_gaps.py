"""V10-499: Auszüge, deren Startsaldo nicht an den gebuchten Kontostand anschließt.

Grundlage sind die „Alter Saldo“-Angaben übernommener Auszüge und der Bestandsindex. Verglichen wird mit dem heutigen
Bestand, nicht mit dem Stand beim Import: Ist die Lücke geschlossen, entfällt die Meldung von selbst.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

from portman_v10.application.contracts import ApplicationError, ErrorCode, StatementGap
from portman_v10.domain.values import compare_decimal_text, sum_decimal_text


def _compare(store, connection, account_id: str, currency: str, day: date, stated: str) -> tuple[bool | None, str | None]:
    """(Saldo passt, gebuchter Stand); (None, None) ohne vollständigen gebuchten Stand.

    Manche Banken datieren den alten Saldo auf den Tag der ersten Buchung; dann gilt der Stand vor diesem Tag."""
    values = [store._indexed_cash_balance(connection, account_id, currency, value) for value in (day, day - timedelta(days=1))]
    known = [value for value in values if value is not None]
    if not known:
        return None, None
    return any(compare_decimal_text(value, stated) == 0 for value in known), known[0]


def _gap(account_id, currency, day, stated, booked, last_match=None) -> StatementGap:
    difference = sum_decimal_text([stated, booked[1:] if booked.startswith("-") else "-" + booked])
    return StatementGap(account_id, currency, day, stated, booked, difference, last_match)


def _require_current_index(connection) -> None:
    revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
    if connection.execute("SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (revision,)).fetchone():
        raise ApplicationError(ErrorCode.STALE_REVISION, "Der Bestandsindex wird gerade erneuert")


def list_statement_gaps(store) -> tuple[StatementGap, ...]:
    """Je aktivem Geldkonto höchstens eine Lücke: der erste Auszug, seit dem die Salden bis heute nicht mehr passen.

    Passt der jüngste Auszug, ist nichts zu tun, auch wenn ein früherer abwich."""
    with store._review_reader() as connection:
        _require_current_index(connection)
        return read_statement_gaps(store, connection)


def read_statement_gaps(store, connection) -> tuple[StatementGap, ...]:
    """Saldenlücken auf einer vorhandenen Verbindung, auch innerhalb einer laufenden Korrektur."""
    from portman_v10.infrastructure.opening_history import has_undercounted_start

    found = []
    statements: dict[tuple[str, str], dict[date, list[str]]] = {}
    for account_id, currency, day, balance in connection.execute(
            "SELECT b.account_id,b.currency,b.opening_date,b.opening_balance_decimal FROM report_section_balances b "
            "JOIN imports i ON i.import_id=b.import_id AND i.status='committed' "
            "JOIN accounts a ON a.account_id=b.account_id AND a.active=1 AND a.kind='cash'"):
        statements.setdefault((account_id, currency), {}).setdefault(date.fromisoformat(day), []).append(balance)
    for (account_id, currency), days in sorted(statements.items()):
        first = last_match = None
        for day in sorted(days, reverse=True):
            results = [(stated, *_compare(store, connection, account_id, currency, day, stated)) for stated in days[day]]
            if any(matches is not False for _stated, matches, _booked in results):
                last_match = day if any(matches for _stated, matches, _booked in results) else None
                break
            first = (day, results[0][0], results[0][2])
        if first is not None:
            found.append(replace(_gap(account_id, currency, *first, last_match),
                                 undercounted_start=has_undercounted_start(connection, account_id, currency)))
    return tuple(found)


def preview_statement_gaps(store, preview) -> tuple[StatementGap, ...]:
    """Noch nicht übernommene Auszüge, deren Startsaldo weder zum Bestand noch zu einem Auszug derselben Vorschau passt."""
    sections = [section for document in preview.documents for section in document.account_sections
                if section.account_id and section.currency and section.opening_date and section.opening_balance]
    if not sections:
        return ()
    closings = {(section.account_id, section.currency, section.closing_balance.text): section.closing_date
                for document in preview.documents for section in document.account_sections
                if section.account_id and section.closing_balance and section.closing_date}
    found = {}
    with store._review_reader() as connection:
        _require_current_index(connection)
        for section in sections:
            stated, day = section.opening_balance.text, section.opening_date
            if any(key[:2] == (section.account_id, section.currency) and compare_decimal_text(key[2], stated) == 0
                   and day - timedelta(days=1) <= closing <= day for key, closing in closings.items()):
                continue
            matches, booked = _compare(store, connection, section.account_id, section.currency, day, stated)
            if matches is False:
                found[section.account_id, section.currency, day] = _gap(section.account_id, section.currency, day, stated, booked)
    return tuple(found[key] for key in sorted(found))
