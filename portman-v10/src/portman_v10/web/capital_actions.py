"""Fusion und Umtausch in der Web-Testoberfläche: Formular → CapitalActionInput, Liste mit Rücknahme.

Prüfung und Buchung laufen im Kern (bekannter Bestand am Stichtag, belegte Tranchen); hier wird nur übersetzt und
angezeigt."""
from portman_v10.application.contracts import CapitalActionInput
from portman_v10.web.openings import OpeningFormError, date_from_text, exact_from_text

KIND_LABELS = {"merger": "Fusion (Verschmelzung)", "exchange": "Umtausch"}
ALL_KIND_LABELS = KIND_LABELS | {"split": "Split", "reverse_split": "Zusammenlegung (Reverse-Split)", "spin_off": "Abspaltung"}
DOCUMENT_ACTION_LABELS = {"STOCK_SPLIT": "Aktiensplit", "SPIN_OFF": "Abspaltung",
                          "EXCHANGE_IN": "Umtausch – Eingang", "EXCHANGE_OUT": "Umtausch – Ausgang"}
CAPITAL_ACTION_FIELDS = ("event_id", "kind", "source_instrument_id", "destination_instrument_id", "source_quantity",
                         "destination_quantity", "effective_date", "description")


def capital_action_input_from_form(form, account_id: str, expected_revision: int) -> CapitalActionInput:
    kind = form.get("kind", "").strip()
    if kind not in KIND_LABELS:
        raise OpeningFormError("Bitte Fusion oder Umtausch wählen.")
    source = form.get("source_instrument_id", "").strip()
    destination = form.get("destination_instrument_id", "").strip()
    if not source or not destination:
        raise OpeningFormError("Bitte altes und neues Wertpapier wählen.")
    if source == destination:
        raise OpeningFormError("Altes und neues Wertpapier müssen verschieden sein.")
    try:
        return CapitalActionInput(
            form.get("event_id", "").strip(), kind,
            date_from_text(form.get("effective_date", ""), "Stichtag", required=True), account_id, source, account_id,
            destination, exact_from_text(form.get("source_quantity", ""), "Stückzahl alt", required=True),
            exact_from_text(form.get("destination_quantity", ""), "Stückzahl neu", required=True),
            form.get("description", "").strip(), expected_revision)
    except ValueError as error:
        raise OpeningFormError(str(error)) from error


def capital_action_rows(actions, instrument_names: dict) -> list[dict]:
    return [{
        "event_id": item.event_id, "date": item.effective_date.isoformat(), "kind": ALL_KIND_LABELS.get(item.kind, item.kind),
        "source": instrument_names.get(item.source_instrument_id, item.source_instrument_id),
        "destination": instrument_names.get(item.destination_instrument_id, item.destination_instrument_id),
        "source_quantity": item.source_quantity.text, "destination_quantity": item.destination_quantity.text,
        "covered": item.covered_quantity.text,
        "uncovered": item.uncovered_quantity.text if item.uncovered_quantity.text != "0" else None,
        "description": item.description, "manual": item.manual,
        "blocker": item.revert_blockers[0] if item.revert_blockers else None,
    } for item in actions]


def document_action_rows(actions) -> list[dict]:
    return [{
        "date": item.effective_date.isoformat(),
        "kind": DOCUMENT_ACTION_LABELS.get(item.action_type, item.action_type),
        "isin": item.isin,
        "quantity": item.quantity.text,
        "ratio": f"{item.ratio_held}:{item.ratio_received}" if item.ratio_held and item.ratio_received else None,
        "reference": item.reference,
        "note": item.status_note or "Beleg ist noch nicht eindeutig zuordenbar.",
        "document_id": item.document_id,
    } for item in actions]
