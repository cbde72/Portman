from datetime import date
from decimal import Decimal
import json

import pytest

from portman_parsers.api import CashMovement, CashMovementType, CashStatus, FinancialEvent, MissingValue, ParsedDocument, to_json_compatible
from portman_parsers.validation.consistency import validate_parsed_document
from portman_parsers.validation.references import possible_duplicate_event_details, possible_duplicate_events


def _event(event_id, *, reference=None, reference_status="MISSING", purpose=None, counterparty=None):
    cash = CashMovement(f"cash-{event_id}", event_id, Decimal("-12.34"), "EUR", CashStatus.ACTUAL,
                        account_ref="account-1")
    return FinancialEvent(event_id, "document-1", "CASH_BOOKING", date(2026, 1, 2), (cash,),
                          bank_reference=reference if reference is not None else MissingValue.UNKNOWN,
                          bank_reference_status=reference_status,
                          bank_reference_evidence_ids=("ev-reference",) if reference_status == "RECOGNIZED" else (),
                          purpose=purpose if purpose is not None else MissingValue.UNKNOWN,
                          purpose_evidence_ids=("ev-purpose",) if purpose is not None else (),
                          counterparty=counterparty if counterparty is not None else MissingValue.UNKNOWN,
                          counterparty_evidence_ids=("ev-counterparty",) if counterparty is not None else ())


@pytest.mark.parametrize(("first", "second", "expected"), [
    (_event("a", reference="REF-A", reference_status="RECOGNIZED"),
     _event("b", reference="REF-B", reference_status="RECOGNIZED"), ()),
    (_event("a", purpose="Miete"), _event("b", purpose="Versicherung"), ()),
    (_event("a", purpose="Überweisung  Müller"), _event("b", purpose="überweisung Müller"),
     (("a", "b", "gleicher Buchungstext"),)),
    (_event("a", purpose="identisch"), _event("b", purpose="identisch"),
     (("a", "b", "gleicher Buchungstext"),)),
    (_event("a"), _event("b"), (("a", "b", "Referenz/Text unbekannt oder gleich"),)),
    (_event("a", reference="REF-A", reference_status="RECOGNIZED", purpose="gleich"),
     _event("b", reference="REF-A", reference_status="RECOGNIZED", purpose="gleich"),
     (("a", "b", "gleiche Referenz"),)),
])
def test_duplicate_signature_is_differentiated_by_known_reference_or_booking_text(first, second, expected):
    details = possible_duplicate_event_details((first, second))
    assert details == expected
    assert possible_duplicate_events((first, second)) == tuple((item[0], item[1]) for item in expected)


def test_duplicate_text_normalization_uses_nfkc_whitespace_and_casefold():
    first = _event("a", purpose="Ａ  Zahlung")
    second = _event("b", purpose="a zahlung")
    assert possible_duplicate_events((first, second)) == (("a", "b"),)


def test_unknown_reference_does_not_cancel_duplicate_when_text_matches():
    first = _event("a", purpose="gleicher Zweck", reference="REF-A", reference_status="RECOGNIZED")
    second = _event("b", purpose="gleicher Zweck")
    assert possible_duplicate_events((first, second)) == (("a", "b"),)


def test_duplicate_issue_names_comparison_and_survives_json_roundtrip():
    first = _event("a", purpose="Miete")
    second = _event("b", purpose="Miete")
    parsed = ParsedDocument("result-1", "document-1", "test", "1", "handler", events=(first, second))
    issue = next(item for item in validate_parsed_document(parsed) if item.code == "POSSIBLE_DUPLICATE")
    payload = json.loads(json.dumps(to_json_compatible(issue)))
    assert payload["message"].endswith("gleicher Buchungstext.")


@pytest.mark.parametrize(("first_kwargs", "second_kwargs"), [
    ({"account_id": "giro", "account_ref": ""}, {"account_id": "verrechnung", "account_ref": ""}),
    ({"movement_type": CashMovementType.TRANSFER}, {"movement_type": CashMovementType.FEE_DEBIT}),
])
def test_duplicate_signature_distinguishes_account_and_movement_type(first_kwargs, second_kwargs):
    def make(event_id, **kwargs):
        account_ref = kwargs.pop("account_ref", "account-1")
        movement = CashMovement(f"cash-{event_id}", event_id, Decimal("-12.34"), "EUR", CashStatus.ACTUAL,
                                account_ref=account_ref, **kwargs)
        return FinancialEvent(event_id, "document-1", "CASH_BOOKING", date(2026, 1, 2), (movement,))

    assert possible_duplicate_events((make("a", **first_kwargs), make("b", **second_kwargs))) == ()


def test_duplicate_signature_distinguishes_value_date_from_booking_date():
    first, second = _event("a"), _event("b")
    first = FinancialEvent(first.event_id, first.document_id, first.kind, first.event_date, first.cash_movements,
                           event_date_type="booking_date")
    second = FinancialEvent(second.event_id, second.document_id, second.kind, second.event_date, second.cash_movements,
                            event_date_type="value_date")
    assert possible_duplicate_events((first, second)) == ()
