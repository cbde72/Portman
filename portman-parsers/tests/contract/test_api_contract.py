from datetime import date
from decimal import Decimal
from importlib.metadata import version
import json

import pytest

from portman_parsers import __version__
from portman_parsers.api import (
    Account,
    AccountType,
    API_VERSION,
    SCHEMA_VERSION,
    CashMovement,
    CashStatus,
    ExchangeRate,
    Evidence,
    FieldValue,
    FinancialEvent,
    MissingValue,
    ParsedDocument,
    ReversalDetails,
    normalize_result_payload,
    to_json_compatible,
    TaxEvent,
    PdfDocument,
    PdfPage,
)


def test_api_and_schema_are_versioned():
    assert __version__ == "0.35.4"
    assert version("portman-parsers") == __version__
    assert API_VERSION == "0.17"
    assert SCHEMA_VERSION == "1.23.0"


def test_duplicate_account_definitions_become_one_account_section_with_all_heading_evidence():
    first = Evidence("ev-card-overview", "doc-card", 1, "account", "Visa-Karte **** 1234", "page:1", "a" * 64)
    second = Evidence("ev-card-activity", "doc-card", 2, "account", "Visa-Karte **** 1234", "page:2", "a" * 64)
    booking = Evidence("ev-card-booking", "doc-card", 2, "booking", "-12.00", "page:2", "a" * 64)
    first_account = Account("card-1234", bank_name=FieldValue.from_pdf("comdirect", 1, first.evidence_id),
                            account_name=FieldValue.from_pdf("Visa-Karte", 1, first.evidence_id),
                            account_type=FieldValue.from_pdf(AccountType.CREDIT_CARD, 1, first.evidence_id),
                            account_number=FieldValue.from_pdf("**** 1234", 1, first.evidence_id))
    second_account = Account("card-1234", bank_name=FieldValue.from_pdf("comdirect", 2, second.evidence_id),
                             account_name=FieldValue.from_pdf("Visa-Karte", 2, second.evidence_id),
                             account_type=FieldValue.from_pdf(AccountType.CREDIT_CARD, 2, second.evidence_id),
                             account_number=FieldValue.from_pdf("**** 1234", 2, second.evidence_id))
    movement = CashMovement("cash-card", "event-card", Decimal("-12"), "EUR", CashStatus.ACTUAL,
                            account_id="card-1234", evidence_ids=(booking.evidence_id,))
    event = FinancialEvent("event-card", "doc-card", "CASH_BOOKING", cash_movements=(movement,),
                           evidence_ids=(booking.evidence_id,))
    result = ParsedDocument("result-card", "doc-card", "demo", "1", "statement",
                            events=(event,), evidence=(first, second, booking),
                            accounts=(first_account, second_account))

    assert len(result.accounts) == 1
    assert len(result.account_sections) == 1
    section = result.account_sections[0]
    assert set(section.heading_evidence_ids) == {first.evidence_id, second.evidence_id}
    assert (section.page_start, section.page_end) == (1, 2)
    assert section.card_last_four.value == "1234"
    assert section.event_ids == (event.event_id,)
    assert result.events[0].cash_movements[0].account_section_id == section.section_id
    assert json.loads(result.to_json())["account_sections"][0]["heading_evidence_ids"] == [first.evidence_id, second.evidence_id]


def test_account_section_balance_mismatch_is_linked_to_section():
    from portman_parsers.api import AccountBalance

    account = Account("account-1")
    opening = AccountBalance("balance-open", "account-1", FieldValue.manual(date(2025, 1, 1)),
                             FieldValue.manual(Decimal("10")), FieldValue.manual("EUR"), FieldValue.manual("opening"))
    closing = AccountBalance("balance-close", "account-1", FieldValue.manual(date(2025, 1, 31)),
                             FieldValue.manual(Decimal("12")), FieldValue.manual("EUR"), FieldValue.manual("closing"))
    movement = CashMovement("cash-1", "event-1", Decimal("1"), "EUR", CashStatus.ACTUAL, account_id="account-1")
    event = FinancialEvent("event-1", "doc-1", "CASH_BOOKING", cash_movements=(movement,))
    result = ParsedDocument("result-1", "doc-1", "demo", "1", "statement", events=(event,),
                            accounts=(account,), account_balances=(opening, closing))

    issue = next(issue for issue in result.issues if issue.code == "BALANCE_MISMATCH")
    assert issue.account_section_id == result.account_sections[0].section_id


def test_account_section_flags_unconsumed_amount_line_and_checks_overview_balance():
    from portman_parsers.api import AccountBalance

    evidence = Evidence("ev-unconsumed", "doc-section", 1, "amount_line", "99,00", "page:1:42", "b" * 64)
    account = Account("account-section")
    opening = AccountBalance("open-section", "account-section", FieldValue.manual(date(2025, 1, 1)),
                             FieldValue.manual(Decimal("10")), FieldValue.manual("EUR"), FieldValue.manual("opening"))
    closing = AccountBalance("close-section", "account-section", FieldValue.manual(date(2025, 1, 31)),
                             FieldValue.manual(Decimal("10")), FieldValue.manual("EUR"), FieldValue.manual("closing"))
    overview = AccountBalance("overview-section", "account-section", FieldValue.manual(date(2025, 1, 31)),
                              FieldValue.manual(Decimal("11")), FieldValue.manual("EUR"), FieldValue.manual("overview"))
    result = ParsedDocument("result-section", "doc-section", "demo", "1", "statement",
                            evidence=(evidence,), accounts=(account,),
                            account_balances=(opening, closing, overview))
    result = ParsedDocument("result-section", "doc-section", "demo", "1", "statement",
                            evidence=(evidence,), accounts=(account,),
                            account_balances=(opening, closing, overview),
                            section_unconsumed_lines=((result.account_sections[0].section_id, evidence.evidence_id),))

    issues = {issue.code: issue for issue in result.issues}
    assert issues["SECTION_UNCONSUMED_AMOUNT"].evidence_id == evidence.evidence_id
    assert issues["SECTION_UNCONSUMED_AMOUNT"].account_section_id == result.account_sections[0].section_id
    assert issues["OVERVIEW_BALANCE_MISMATCH"].account_section_id == result.account_sections[0].section_id
    assert result.account_sections[0].line_start == 42


def test_pdf_document_orders_pages_without_binary_payload():
    document = PdfDocument("doc-1", "sha256:test", (PdfPage(2, "b"), PdfPage(1, "a")), "test.pdf")
    assert document.text == "a\nb"
    assert not hasattr(document, "content")


def test_financial_values_must_be_decimal():
    with pytest.raises(TypeError, match="Decimal"):
        CashMovement("cash-1", "event-1", -10, "EUR", CashStatus.ACTUAL)  # type: ignore[arg-type]


def test_currency_is_explicit_and_normalized():
    movement = CashMovement("cash-1", "event-1", Decimal("1.00"), "eur", CashStatus.ACTUAL)
    assert movement.currency == "EUR"
    with pytest.raises(ValueError, match="currency"):
        CashMovement("cash-2", "event-1", Decimal("1"), "EU", CashStatus.ACTUAL)


def test_cash_movement_preserves_original_foreign_amount_with_evidence():
    movement = CashMovement("cash-fx", "event-fx", Decimal("-182.31"), "EUR", CashStatus.ACTUAL,
                            original_amount=Decimal("-203.00"), original_currency="USD",
                            original_amount_evidence_ids=("ev-original",))
    payload = json.loads(json.dumps(to_json_compatible(movement)))
    assert payload["original_amount"] == "-203.00"
    assert payload["original_currency"] == "USD"
    assert payload["original_amount_evidence_ids"] == ["ev-original"]


def test_cash_movement_original_amount_requires_pair_and_evidence():
    with pytest.raises(ValueError, match="known together"):
        CashMovement("cash-fx", "event-fx", Decimal("-1"), "EUR", CashStatus.ACTUAL,
                     original_amount=Decimal("-1"), original_currency=MissingValue.UNKNOWN)


def test_unknown_null_and_numeric_zero_are_distinct_in_json():
    result = ParsedDocument(
        "result-1", "doc-1", "demo", "1", "handler",
        attributes={"unknown": MissingValue.UNKNOWN, "not_found": MissingValue.NOT_FOUND,
                    "not_applicable": MissingValue.NOT_APPLICABLE, "zero": "0"},
    )
    data = result.to_dict()["attributes"]
    assert data == {"not_applicable": "NOT_APPLICABLE", "not_found": "NOT_FOUND",
                    "unknown": "UNKNOWN", "zero": "0"}


def test_ids_for_document_event_and_cash_are_separate():
    cash = CashMovement("cash-1", "event-1", Decimal("-1"), "EUR", CashStatus.ACTUAL)
    event = FinancialEvent("event-1", "doc-1", "BUY", date(2026, 1, 1), (cash,))
    assert len({event.document_id, event.event_id, cash.movement_id}) == 3


def test_evidence_references_document_and_serialization_is_deterministic():
    evidence = Evidence("evidence-1", "doc-1", 1, "amount", "EUR 1.00")
    result = ParsedDocument("result-1", "doc-1", "demo", "1", "handler", evidence=(evidence,))
    first = result.to_json()
    assert first == result.to_json()
    assert json.loads(first)["evidence"][0]["document_id"] == "doc-1"


def test_tax_field_evidence_ids_are_serialized_and_legacy_schema_gets_defaults():
    tax = TaxEvent(
        "tax-1", "event-1", "ADVANCE_TAX", tax_year=2025,
        tax_year_evidence_ids=("ev-year",), accrual_date=date(2025, 12, 31),
        accrual_date_evidence_ids=("ev-date",), exemption_order_used=Decimal("12.34"),
        exemption_order_used_evidence_ids=("ev-consumption",),
    )
    event = FinancialEvent("event-1", "doc-1", "TAX_NOTICE", tax_events=(tax,))
    result = ParsedDocument("result-1", "doc-1", "demo", "1", "handler", events=(event,))
    serialized = json.loads(result.to_json())
    tax_payload = serialized["events"][0]["tax_events"][0]
    assert tax_payload["tax_year_evidence_ids"] == ["ev-year"]
    assert tax_payload["accrual_date_evidence_ids"] == ["ev-date"]
    assert tax_payload["exemption_order_used_evidence_ids"] == ["ev-consumption"]

    legacy = {
        "schema_version": "1.7.0",
        "events": [{"tax_events": [{"tax_year": 2025, "accrual_date": "2025-12-31"}]}],
    }
    from portman_parsers.api import normalize_result_payload
    normalized = normalize_result_payload(legacy)
    assert normalized["schema_version"] == "1.23.0"
    assert normalized["events"][0]["tax_events"][0]["tax_year_evidence_ids"] == []
    assert normalized["events"][0]["tax_events"][0]["accrual_date_evidence_ids"] == []
    assert normalized["events"][0]["tax_events"][0]["exemption_order_used_evidence_ids"] == []


def test_previous_schema_gets_unknown_custody_type_default():
    legacy = {
        "schema_version": "1.8.0",
        "depot_snapshots": [{"positions": [{"security_id": {"value": "A1JX52"}}]}],
    }
    normalized = normalize_result_payload(legacy)

    assert normalized["schema_version"] == "1.23.0"
    assert normalized["depot_snapshots"][0]["positions"][0]["gain_loss_currency"]["value"] == "UNKNOWN"
    assert normalized["depot_snapshots"][0]["positions"][0]["accrued_interest_currency"]["value"] == "UNKNOWN"
    assert normalized["depot_snapshots"][0]["positions"][0]["market_value_currency"]["value"] == "UNKNOWN"
    assert normalized["depot_snapshots"][0]["positions"][0]["custody_type"] == {
        "value": "UNKNOWN", "source": "NOT_PROVIDED", "review_status": "UNREVIEWED",
        "page_number": None, "evidence_ids": [],
    }


def test_schema_110_gets_field_specific_depot_currency_defaults():
    legacy = {"schema_version": "1.10.0", "depot_snapshots": [{"positions": [{"currency": {"value": "EUR"}}]}]}
    position = normalize_result_payload(legacy)["depot_snapshots"][0]["positions"][0]
    assert position["market_value_currency"]["value"] == "EUR"
    assert position["gain_loss_currency"]["value"] == "UNKNOWN"
    assert position["accrued_interest_currency"]["value"] == "UNKNOWN"


def test_event_date_and_dividend_reversal_details_preserve_meaning_and_evidence():
    details = ReversalDetails(
        original_reference="ORIGINAL-12345", original_reference_evidence_ids=("ev-ref",),
        original_ex_date=date(2025, 5, 1), original_ex_date_evidence_ids=("ev-ex",),
        original_payment_date=date(2025, 5, 3), original_payment_date_evidence_ids=("ev-pay",),
        original_business_date=date(2025, 5, 2), original_business_date_evidence_ids=("ev-business",),
        original_value_date=date(2025, 5, 3), original_value_date_evidence_ids=("ev-value",),
        original_booking_date=date(2025, 5, 4), original_booking_date_evidence_ids=("ev-book",),
        quantity=Decimal("1.2500000000000000001"), quantity_evidence_ids=("ev-qty",),
    )
    event = FinancialEvent(
        "event-1", "doc-1", "REVERSAL", event_date=date(2025, 5, 5),
        event_date_type="value_date", event_date_evidence_ids=("ev-date",),
        reversal_details=details,
    )
    evidence = tuple(Evidence(evidence_id, "doc-1", 1, evidence_id) for evidence_id in
                     ("ev-ref", "ev-ex", "ev-pay", "ev-business", "ev-value", "ev-book", "ev-qty", "ev-date"))
    payload = json.loads(ParsedDocument("result-1", "doc-1", "demo", "1", "handler",
                                        events=(event,), evidence=evidence).to_json())
    event_payload = payload["events"][0]
    assert event_payload["event_date_type"] == "value_date"
    assert event_payload["event_date_evidence_ids"] == ["ev-date"]
    reversal = event_payload["reversal_details"]
    assert reversal["original_reference"] == "ORIGINAL-12345"
    assert reversal["quantity"] == "1.2500000000000000001"
    assert reversal["original_payment_date_evidence_ids"] == ["ev-pay"]
    assert reversal["original_business_date_evidence_ids"] == ["ev-business"]
    assert reversal["original_value_date_evidence_ids"] == ["ev-value"]

    legacy = normalize_result_payload({"schema_version": "1.7.0", "events": [{}]})
    assert legacy["events"][0]["event_date_type"] == MissingValue.UNKNOWN.value
    assert legacy["events"][0]["event_date_evidence_ids"] == []
    assert legacy["events"][0]["reversal_details"] is None


def test_structured_exchange_rate_and_payment_fields_round_trip_with_exact_evidence():
    evidence = (
        Evidence("ev-rate", "doc-1", 1, "exchange_rate", "1 USD = 0.923456 EUR"),
        Evidence("ev-party", "doc-1", 1, "counterparty", "Auftraggeber: Beispiel GmbH"),
        Evidence("ev-purpose", "doc-1", 1, "purpose", "Verwendungszweck: Rechnung Ä-17"),
    )
    rate = ExchangeRate("fx-1", "event-1", Decimal("0.9234560001"), "USD", "EUR",
                        date(2026, 2, 3), evidence_ids=("ev-rate",))
    event = FinancialEvent(
        "event-1", "doc-1", "CASH_BOOKING", counterparty="Beispiel GmbH",
        counterparty_evidence_ids=("ev-party",), purpose="Rechnung Ä-17",
        purpose_evidence_ids=("ev-purpose",), exchange_rates=(rate,),
    )
    result = ParsedDocument("result-1", "doc-1", "demo", "1", "handler",
                            events=(event,), evidence=evidence)
    payload = json.loads(result.to_json())["events"][0]
    assert payload["counterparty"] == "Beispiel GmbH"
    assert payload["purpose"] == "Rechnung Ä-17"
    assert payload["exchange_rates"][0]["rate"] == "0.9234560001"
    assert payload["exchange_rates"][0]["base_currency"] == "USD"
    assert payload["exchange_rates"][0]["quote_currency"] == "EUR"
    assert ExchangeRate.from_dict(payload["exchange_rates"][0]) == rate
    assert payload["exchange_rates"][0]["evidence_ids"] == ["ev-rate"]


def test_exchange_rate_deserializer_rejects_float_precision_loss():
    payload = {
        "exchange_rate_id": "fx-1", "event_id": "event-1", "rate": 0.923456,
        "base_currency": "USD", "quote_currency": "EUR", "evidence_ids": ["ev-1"],
    }
    with pytest.raises(TypeError, match="Decimal as a string"):
        ExchangeRate.from_dict(payload)


@pytest.mark.parametrize("rate", [Decimal("0"), Decimal("-1"), Decimal("NaN"), Decimal("Infinity")])
def test_structured_exchange_rate_must_be_finite_and_positive(rate):
    with pytest.raises(ValueError, match="finite and positive"):
        ExchangeRate("fx-1", "event-1", rate, "USD", "EUR", evidence_ids=("ev-1",))


def test_structured_exchange_rate_requires_different_currencies_and_evidence():
    with pytest.raises(ValueError, match="different"):
        ExchangeRate("fx-1", "event-1", Decimal("1.1"), "EUR", "EUR", evidence_ids=("ev-1",))
    with pytest.raises(ValueError, match="requires evidence"):
        ExchangeRate("fx-1", "event-1", Decimal("1.1"), "USD", "EUR")
    with pytest.raises(ValueError, match="currency"):
        ExchangeRate("fx-1", "event-1", Decimal("1.1"), "US", "EUR", evidence_ids=("ev-1",))


def test_structured_event_values_require_their_own_evidence():
    with pytest.raises(ValueError, match="counterparty requires evidence"):
        FinancialEvent("event-1", "doc-1", "CASH_BOOKING", counterparty="Beispiel GmbH")
    with pytest.raises(ValueError, match="purpose requires evidence"):
        FinancialEvent("event-1", "doc-1", "CASH_BOOKING", purpose="Rechnung 17")


def test_duplicate_evidence_ids_are_rejected():
    evidence = Evidence("same", "doc-1", 1, "amount")
    with pytest.raises(ValueError, match="unique"):
        ParsedDocument("result-1", "doc-1", "demo", "1", "handler",
                       evidence=(evidence, evidence))
