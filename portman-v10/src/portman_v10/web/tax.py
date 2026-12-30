"""Freistellungsaufträge auf der Seite „Steuern“: Formular → TaxSubjectInput/ExemptionOrderInput, Anzeige der TaxSummary.

Verbrauch, Rest und Vollständigkeit rechnet ausschließlich der Kern (get_tax_summary); hier wird nur angezeigt.
"""
from datetime import date

from portman_v10.application.contracts import ExemptionOrderInput, TaxSubjectInput
from portman_v10.web.neu import de_number
from portman_v10.web.openings import OpeningFormError, date_from_text, exact_from_text

MEANING_LABELS = {"individual": "Einzelverbrauch", "cumulative": "kumulierter Stand"}
COMPLETENESS_TEXT = {"complete": "vollständig", "incomplete": "unvollständig", "unknown": "unbekannt"}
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
        raise TaxFormError("Bank, Inhaber und mindestens ein Konto angeben.") from error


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
        other = valid_from.year if valid_from.year != year else valid_to.year
        raise TaxFormError(f"Das Formular gilt für {year}, der Zeitraum enthält {other}. Einen Auftrag für {other} trägst du ein, "
                           "indem du oben auf der Seite zu diesem Jahr wechselst.")
    try:
        return ExemptionOrderInput(tax_subject_id, year, valid_from, valid_to, amount, expected)
    except ValueError as error:
        raise TaxFormError(str(error)) from error


def summary_view(summary) -> dict:
    """Auftrag für das Formular und Verbrauchsmitteilungen der Bank; fehlende Werte bleiben „Unbekannt“, nie 0."""
    order = summary.order
    return {
        "order": None if order is None else {
            "input": order.amount.text.replace(".", ","), "valid_from": order.valid_from.isoformat(),
            "valid_to": order.valid_to.isoformat() if order.valid_to else None, "revision": order.revision or "", "carried_from": order.carried_from,
        },
        "consumptions": tuple({
            "amount": de_number(item.amount.text, min_decimals=2) + "\u00a0€" if item.amount is not None else UNKNOWN, "meaning": MEANING_LABELS.get(item.meaning, item.meaning),
            "as_of": f"{item.as_of:%d.%m.%Y}" if item.as_of else UNKNOWN, "documents": item.source_document_ids,
            "completeness": COMPLETENESS_TEXT.get(item.completeness, item.completeness),
        } for item in summary.consumptions),
    }
