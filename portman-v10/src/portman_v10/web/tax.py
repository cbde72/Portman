"""Freistellungsaufträge in der Web-Testoberfläche: Formular → TaxSubjectInput/ExemptionOrderInput, Anzeige der TaxSummary.

Verbrauch, Rest und Vollständigkeit rechnet ausschließlich der Kern (get_tax_summary); hier wird nur angezeigt.
"""
from datetime import date

from portman_v10.application.contracts import ExemptionOrderInput, TaxSubjectInput
from portman_v10.web.openings import OpeningFormError, date_from_text, exact_from_text

MEANING_LABELS = {"individual": "Einzelverbrauch", "cumulative": "kumulierter Stand"}
COMPLETENESS_TEXT = {"complete": "vollständig", "incomplete": "unvollständig", "unknown": "unbekannt"}
COMPLETENESS_TONE = {"complete": "ok", "incomplete": "warn", "unknown": "muted"}
UNKNOWN = "Unbekannt"


class TaxFormError(Exception):
    """Eingabe lässt sich nicht in einen Steuerbezug bzw. Freistellungsauftrag übersetzen."""


def parse_year(raw: str | None, today: date) -> int:
    """Steuerjahr aus der Adresse; ungültig oder fehlend → laufendes Jahr."""
    try:
        year = int(raw or "")
    except ValueError:
        return today.year
    return year if 1900 <= year <= 9999 else today.year


def subject_input_from_form(form) -> TaxSubjectInput:
    subject_id = form.get("tax_subject_id", "").strip() or None
    try:
        expected = int(form["expected_revision"]) if subject_id else None
        return TaxSubjectInput(form.get("bank_owner_context", "").strip(), form.get("owner_label", "").strip(),
                               tuple(form.getlist("account_ids")), expected, subject_id,
                               no_church_tax=form.get("no_church_tax") == "1")
    except KeyError as error:
        raise TaxFormError("Revision fehlt; bitte Seite neu laden.") from error
    except ValueError as error:
        raise TaxFormError("Bank/Inhaberbezug, Bezeichnung und mindestens ein Konto angeben.") from error


def order_input_from_form(form, tax_subject_id: str) -> ExemptionOrderInput:
    try:
        year = int(form.get("tax_year", ""))
        raw_expected = form.get("expected_revision", "").strip()
        expected = int(raw_expected) if raw_expected else None
        valid_from = date_from_text(form.get("valid_from", ""), "Gültig ab", required=True)
        valid_to = date_from_text(form.get("valid_to", ""), "Gültig bis", required=False)
        amount = exact_from_text(form.get("amount", ""), "Betrag", required=True)
    except OpeningFormError as error:
        raise TaxFormError(str(error)) from error
    except ValueError as error:
        raise TaxFormError("Steuerjahr oder Revision ungültig.") from error
    if valid_from.year != year or (valid_to and valid_to.year != year):
        raise TaxFormError("Gültigkeitszeitraum muss im gewählten Steuerjahr liegen.")
    try:
        return ExemptionOrderInput(tax_subject_id, year, valid_from, valid_to, amount, expected)
    except ValueError as error:
        raise TaxFormError(str(error)) from error


def _text(value) -> str:
    return value.text if value is not None else UNKNOWN


def summary_view(summary) -> dict:
    """TaxSummary unverändert darstellen; fehlende Werte bleiben „Unbekannt“, nie 0."""
    order = summary.order
    return {
        "order": None if order is None else {
            "amount": order.amount.text, "valid_from": order.valid_from.isoformat(),
            "valid_to": order.valid_to.isoformat() if order.valid_to else "offen", "revision": order.revision,
        },
        "used": _text(summary.used),
        "available": _text(summary.available),
        "source_as_of": summary.source_as_of.isoformat() if summary.source_as_of else "kein Beleg",
        "completeness": COMPLETENESS_TEXT.get(summary.completeness, summary.completeness),
        "completeness_code": summary.completeness,
        "tone": COMPLETENESS_TONE.get(summary.completeness, "muted"),
        "consumptions": tuple({
            "amount": _text(item.amount), "meaning": MEANING_LABELS.get(item.meaning, item.meaning),
            "as_of": item.as_of.isoformat() if item.as_of else UNKNOWN, "documents": item.source_document_ids,
            "completeness": COMPLETENESS_TEXT.get(item.completeness, item.completeness),
            "tone": COMPLETENESS_TONE.get(item.completeness, "muted"),
        } for item in summary.consumptions),
        "data_revision": summary.data_revision,
        # V10-148: Referenz laut Bank (Jahresstand der letzten Mitteilung).
        "bank_available": _text(getattr(summary, "bank_available", None)) if getattr(summary, "bank_available", None) is not None else None,
        "bank_as_of": summary.bank_as_of.isoformat() if getattr(summary, "bank_as_of", None) else None,
        "bank_document_id": getattr(summary, "bank_document_id", None),
    }
