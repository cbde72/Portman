"""Manuelle Geldbuchung in der Web-Testoberfläche (Nutzerauftrag 21.12.2026): Formular → ManualCashBookingInput.

Prüfung und Buchung laufen in Vertrag und Kern; hier wird nur übersetzt und angezeigt."""
from portman_v10.application.contracts import ManualCashBookingInput
from portman_v10.domain.values import ExactValue
from portman_v10.web.openings import OpeningFormError, date_from_text, exact_from_text

DIRECTION_LABELS = {"in": "Einzahlung (Zugang)", "out": "Auszahlung (Abgang)"}
CASH_BOOKING_FIELDS = ("booking_id", "direction", "amount", "effective_date", "purpose", "counterparty")


def cash_booking_input_from_form(form, account, expected_revision: int) -> ManualCashBookingInput:
    direction = form.get("direction", "").strip()
    if direction not in DIRECTION_LABELS:
        raise OpeningFormError("Bitte Einzahlung oder Auszahlung wählen.")
    amount = exact_from_text(form.get("amount", ""), "Betrag", required=True)
    if amount.text.startswith("-"):
        raise OpeningFormError("Betrag ohne Vorzeichen eingeben; die Richtung wählt Einzahlung oder Auszahlung.")
    try:
        return ManualCashBookingInput(
            form.get("booking_id", "").strip(), account.account_id,
            date_from_text(form.get("effective_date", ""), "Buchungsdatum", required=True),
            ExactValue("-" + amount.text) if direction == "out" else amount, account.currency or "", expected_revision,
            purpose=form.get("purpose", "").strip() or None, counterparty=form.get("counterparty", "").strip() or None)
    except ValueError as error:
        raise OpeningFormError(str(error)) from error


def cash_booking_rows(bookings) -> list[dict]:
    return [{"booking_id": item.booking_id, "event_id": item.event_id, "date": item.effective_date.isoformat(),
             "amount": item.amount.text, "currency": item.currency,
             "tone": "negative" if item.amount.text.startswith("-") else "positive",
             "purpose": item.purpose, "counterparty": item.counterparty} for item in bookings]
