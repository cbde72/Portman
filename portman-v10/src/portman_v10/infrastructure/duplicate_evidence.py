"""Dublettenbelege (V10-447): Wann ist eine Kontozeile eine eigene Zahlung, wann fragt Portman nach?

Reine Lesehilfen für die Einordnung der Importkandidaten. Sicher eigene Zahlung: Der gedruckte Alte Saldo des Auszugs stimmt
mit dem V10-Stand überein und enthält die vorhandene Buchung schon; die Zeile steht danach und kann sie nicht sein. Für
Buchungen am Saldotag selbst beweist der Saldo nichts (gleich hohe Ein- und Ausgänge heben sich auf): dort wird gefragt.
Sonst entscheidet bei anderem Buchungstag oder anderer Quelle mit anderem Text der Nutzer."""
from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal

from portman_v10.infrastructure.manual_cash_bookings import EVENT_PREFIX

OWN_BOOKING = ("own_booking_possible", "1")            # „Eigene Buchung“ ist als Einzelentscheidung möglich
MANUAL_BOOKING_DAYS = 10                               # so weit darf der Tag einer Handbuchung vom Beleg abweichen
CARD_SETTLEMENT_PREFIX = EVENT_PREFIX + "karte-"       # Gutschriften des Kartenausgleichs haben eigene Regeln
NEEDS_DECISION = ("duplicate_needs_decision", "1")     # nie automatisch ignorieren oder zuordnen


def mark(references, *markers) -> tuple:
    return (*references, *(marker for marker in markers if marker not in references))


def covering_opening(item, items) -> date | None:
    """Tag des gedruckten Alten Saldos vor dieser Zeile, wenn er mit dem V10-Stand übereinstimmt."""
    movements = [value for value in item.movements if value.movement_type == "cash"]
    if len(movements) != 1 or not movements[0].account_id or movements[0].date is None:
        return None
    movement = movements[0]
    openings = [check for value in items if value.document_id == item.document_id for check in value.balance_checks
                if check.balance_type == "opening" and check.as_of and check.account_id == movement.account_id
                and check.currency == movement.currency]
    before = [check for check in openings if check.as_of <= movement.date]
    if not before:
        return None
    latest = max(before, key=lambda check: check.as_of)
    if len({check.as_of for check in openings}) > 1 and latest.as_of == movement.date:
        return None  # mehrere Abschnitte im Beleg: Die Zeile kann noch zum vorigen Abschnitt gehören.
    return latest.as_of if latest.status == "matched" else None


def contained(opening: date | None, item, booked_on: str) -> bool:
    """Buchung ist im übereinstimmenden Alten Saldo vor dieser Zeile sicher schon enthalten."""
    if opening is None:
        return False
    day = date.fromisoformat(booked_on)
    return day < opening or day == opening < item.movements[0].date


def follows_printed_opening(connection, item, event_ids) -> bool:
    """Eine dieser Buchungen stammt aus einem Auszug, dessen Alter Saldo diesen Tag trägt: Sie kann nach der Zeile liegen."""
    movement = item.movements[0]
    marks = ",".join("?" for _ in event_ids)
    return bool(event_ids) and connection.execute(
        "SELECT 1 FROM report_section_balances b JOIN event_documents ed ON ed.document_id=b.document_id "
        f"WHERE b.account_id=? AND b.currency=? AND b.opening_date=? AND b.document_id<>? AND ed.event_id IN ({marks}) LIMIT 1",
        (movement.account_id, movement.currency, movement.date.isoformat(), item.document_id or "", *event_ids)).fetchone() is not None


def is_manual_booking(connection, event_id: str) -> bool:
    return event_id.startswith(EVENT_PREFIX) and connection.execute(
        "SELECT 1 FROM event_documents WHERE event_id=? LIMIT 1", (event_id,)).fetchone() is None


def manual_booking_of_another_day(connection, item, event_id: str) -> bool:
    """V10-505: Die Kontozeile kann diese Handbuchung belegen, obwohl sie an einem anderen Tag erfasst ist."""
    if len(item.movements) != 1 or event_id.startswith(CARD_SETTLEMENT_PREFIX) or not is_manual_booking(connection, event_id):
        return False
    movement = item.movements[0]
    if movement.movement_type != "cash" or not movement.account_id or movement.amount is None or movement.date is None:
        return False
    days = [row[0] for row in connection.execute(
        "SELECT p.effective_date FROM positions p WHERE p.event_id=? AND p.account_id=? AND p.currency=? "
        "AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL", (event_id, movement.account_id, movement.currency, movement.amount.text))]
    return len(days) == 1 and 0 < abs((date.fromisoformat(days[0]) - movement.date).days) <= MANUAL_BOOKING_DAYS


def manual_income_targets(connection, item, event_ids=None) -> tuple[str, ...]:
    """V10-507: Handbuchungen ohne Beleg, die diese Ertragsgutschrift meinen können: gleiches Konto, gleicher Betrag, höchstens zehn Tage Abstand.

    Nur Vorschlag und ausdrückliche Zuordnung; automatisch wird nie verknüpft, denn der eigene Text beweist den Ertrag nicht."""
    cash = [value for value in item.movements if value.movement_type == "cash"]
    if item.kind != "DIVIDEND" or len(item.movements) != 1 or len(cash) != 1:
        return ()
    movement = cash[0]
    if not movement.account_id or not movement.currency or movement.amount is None or movement.date is None or Decimal(movement.amount.text) <= 0:
        return ()
    rows = connection.execute(
        "SELECT e.event_id FROM positions p JOIN events e ON e.event_id=p.event_id WHERE p.account_id=? AND p.currency=? "
        "AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL AND p.instrument_id IS NULL AND e.kind='CASH_BOOKING' "
        "AND abs(julianday(p.effective_date)-julianday(?))<=? AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id)=1 "
        "ORDER BY abs(julianday(p.effective_date)-julianday(?)),e.event_id",
        (movement.account_id, movement.currency, movement.amount.text, movement.date.isoformat(), MANUAL_BOOKING_DAYS, movement.date.isoformat()))
    return tuple(row[0] for row in rows if (event_ids is None or row[0] in event_ids) and not row[0].startswith(CARD_SETTLEMENT_PREFIX)
                 and is_manual_booking(connection, row[0]))


def estimated_day(connection, event_id: str) -> bool:
    """Der Buchungstag stammt noch von Hand: kein Beleg oder (V10-507) nur ein Ertragsbeleg, aber keine Kontozeile."""
    from portman_v10.application.contracts import STATEMENT_CASH_HANDLERS
    from portman_v10.infrastructure.online_precedence import MEDIA

    if not event_id.startswith(EVENT_PREFIX) or event_id.startswith(CARD_SETTLEMENT_PREFIX):
        return False
    return not any(row["media_type"] == MEDIA or (row["plugin_id"], row["handler_id"]) in STATEMENT_CASH_HANDLERS for row in connection.execute(
        "SELECT d.media_type,j.plugin_id,j.handler_id FROM event_documents ed JOIN documents d ON d.document_id=ed.document_id "
        "LEFT JOIN import_job_documents j ON j.document_id=ed.document_id WHERE ed.event_id=?", (event_id,)))


def receipt_texts(connection, event_id: str) -> tuple[tuple[str | None, str | None], ...]:
    """V10-505: (Gegenpartei, Verwendungszweck) laut den Belegen, die eine Handbuchung bestätigen; der Vorgang behält den eigenen Text.

    Ein Beleg ohne beide Angaben liefert (None, None): Er belegt den Text einer weiteren Zeile nicht (V10-506)."""
    if not event_id.startswith(EVENT_PREFIX):
        return ()
    texts: dict[str, dict[str, str]] = {row[0]: {} for row in connection.execute(
        "SELECT DISTINCT document_id FROM event_documents WHERE event_id=?", (event_id,))}
    for row in connection.execute("SELECT document_id,field_name,value_text FROM import_contributions WHERE event_id=? "
                                  "AND field_name IN ('counterparty','purpose')", (event_id,)):
        if row[0] in texts:
            texts[row[0]][row[1]] = row[2]
    return tuple((value.get("counterparty"), value.get("purpose")) for value in texts.values())


def from_other_source(connection, item, event_id: str) -> bool:
    """Buchung stammt nur aus einer anderen Quellenart als die Zeile (Onlineabruf, Auszug, Hand); Texte weichen dort üblich ab."""
    from portman_v10.infrastructure.online_precedence import MEDIA, online

    if is_manual_booking(connection, event_id):
        return True
    media = {row[0] == MEDIA for row in connection.execute(
        "SELECT d.media_type FROM event_documents ed JOIN documents d ON d.document_id=ed.document_id WHERE ed.event_id=?", (event_id,))}
    return media == {not online(item)}


def without_sibling_matches(rows, item, items) -> tuple:
    """Lässt je Buchungstag so viele Treffer weg, wie es andere gleiche Zeilen dieses Tages im Beleg gibt; sie gehören zu ihnen.

    Die Reihenfolge entscheidet: ``rows`` muss alle Treffer enthalten, die wahrscheinlichsten Ziele der anderen Zeilen zuerst."""
    movement = item.movements[0]
    siblings = Counter(value.movements[0].date for value in items
                       if value.candidate_id != item.candidate_id and value.document_id == item.document_id and len(value.movements) == 1
                       and (other := value.movements[0]).movement_type == "cash" and other.amount
                       and (other.account_id, other.currency, other.amount.text) == (movement.account_id, movement.currency, movement.amount.text))
    kept = []
    for row in rows:
        day = date.fromisoformat(row["booking_date"])
        if siblings[day] > 0:
            siblings[day] -= 1
        else:
            kept.append(row)
    return tuple(kept)


__all__ = ["NEEDS_DECISION", "OWN_BOOKING", "contained", "covering_opening", "estimated_day", "follows_printed_opening", "from_other_source", "is_manual_booking",
           "manual_income_targets", "manual_booking_of_another_day", "mark", "receipt_texts", "without_sibling_matches"]
