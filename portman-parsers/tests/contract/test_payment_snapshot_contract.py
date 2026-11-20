"""Vertragsprüfung Parserauftrag 4.23 (Zahlungssemantik) und 4.25 (Snapshot-Vollständigkeit).

Nur synthetische Werte; keine echten Belege oder Kontodaten.
"""

import json
from datetime import date
from decimal import Decimal

import pytest

from portman_parsers.api import (
    CashMovement,
    CashMovementType,
    CashStatus,
    Depot,
    DepotPosition,
    DepotSnapshot,
    Evidence,
    FieldValue,
    FinancialEvent,
    MissingValue,
    ParsedDocument,
    SnapshotCompleteness,
    normalize_result_payload,
)


def _cash(**overrides):
    values = dict(movement_id="cash-1", event_id="event-1", amount=Decimal("-100.50"), currency="EUR",
                  status=CashStatus.ACTUAL, evidence_ids=("ev-amount",))
    values.update(overrides)
    return CashMovement(**values)


def test_actual_booking_carries_status_and_date_evidence_and_survives_json():
    movement = _cash(status_evidence_ids=("ev-booked",), booking_date=date(2025, 3, 4),
                     booking_date_evidence_ids=("ev-booking",), value_date=date(2025, 3, 5),
                     value_date_evidence_ids=("ev-value",), movement_type=CashMovementType.SECURITY_BUY)
    document = ParsedDocument("result-1", "doc-1", "synthetic", "1", "handler",
                              events=(FinancialEvent("event-1", "doc-1", "BUY", cash_movements=(movement,)),))

    payload = json.loads(document.to_json())["events"][0]["cash_movements"][0]

    assert payload["status"] == "ACTUAL"
    assert payload["amount"] == "-100.50"
    assert payload["status_evidence_ids"] == ["ev-booked"]
    assert payload["booking_date"] == "2025-03-04" and payload["booking_date_evidence_ids"] == ["ev-booking"]
    assert payload["value_date"] == "2025-03-05" and payload["value_date_evidence_ids"] == ["ev-value"]
    assert normalize_result_payload(json.loads(document.to_json()))["events"][0]["cash_movements"][0] == payload


@pytest.mark.parametrize("status", [CashStatus.EXPECTED, CashStatus.UNKNOWN])
def test_expected_and_unknown_settlement_keep_dates_unknown_without_evidence(status):
    movement = _cash(status=status)

    assert movement.status is status
    assert movement.booking_date is MissingValue.UNKNOWN and movement.value_date is MissingValue.UNKNOWN
    assert movement.status != CashStatus.ACTUAL


def test_status_is_parsed_from_text_and_rejects_unknown_semantics():
    assert _cash(status="UNKNOWN").status is CashStatus.UNKNOWN
    with pytest.raises(ValueError):
        _cash(status="BOOKED")


def test_date_without_evidence_and_evidence_without_date_are_rejected():
    with pytest.raises(ValueError, match="requires evidence"):
        _cash(booking_date=date(2025, 3, 4))
    with pytest.raises(ValueError, match="cannot reference evidence"):
        _cash(value_date_evidence_ids=("ev-value",))
    with pytest.raises(TypeError):
        _cash(value_date="2025-03-05", value_date_evidence_ids=("ev-value",))


def test_schema_114_cash_movement_gets_unknown_dates_and_no_status_evidence():
    legacy = {"schema_version": "1.14.0",
              "events": [{"cash_movements": [{"amount": "1", "currency": "EUR", "status": "EXPECTED"}]}]}

    movement = normalize_result_payload(legacy)["events"][0]["cash_movements"][0]

    assert movement["status"] == "EXPECTED"
    assert movement["status_evidence_ids"] == []
    assert movement["booking_date"] == "UNKNOWN" and movement["booking_date_evidence_ids"] == []
    assert movement["value_date"] == "UNKNOWN" and movement["value_date_evidence_ids"] == []


def _evidence(*ids, page=1):
    return tuple(Evidence(item, "doc-1", page, "depot_snapshot", "synthetisch", f"page:{page}", "a" * 64) for item in ids)


def _position(position_id="pos-1", quantity=Decimal("12.5")):
    return DepotPosition(position_id, FieldValue.from_pdf("DE0000000001", 1, "ev-isin"),
                         FieldValue.from_pdf(quantity, 1, "ev-qty"))


def test_snapshot_completeness_defaults_to_unknown():
    snapshot = DepotSnapshot("snap-1", "depot-1", FieldValue.from_pdf(date(2025, 12, 31), 1, "ev-date"),
                             positions=(_position(),))

    assert snapshot.completeness.value is MissingValue.UNKNOWN
    assert snapshot.completeness.evidence_ids == ()


@pytest.mark.parametrize("claim", [SnapshotCompleteness.COMPLETE, SnapshotCompleteness.INCOMPLETE])
def test_snapshot_completeness_claim_requires_evidence_and_round_trips(claim):
    snapshot = DepotSnapshot("snap-1", "depot-1", FieldValue.from_pdf(date(2025, 12, 31), 1, "ev-date"),
                             positions=(_position(),), completeness=FieldValue.from_pdf(claim.value, 2, "ev-total"))
    document = ParsedDocument("result-1", "doc-1", "synthetic", "1", "handler", depots=(Depot("depot-1"),),
                              depot_snapshots=(snapshot,),
                              evidence=_evidence("ev-date", "ev-isin", "ev-qty") + _evidence("ev-total", page=2))

    assert snapshot.completeness.value is claim
    payload = json.loads(document.to_json())["depot_snapshots"][0]
    assert payload["completeness"]["value"] == claim.value
    assert payload["completeness"]["evidence_ids"] == ["ev-total"]
    assert payload["positions"][0]["quantity"]["value"] == "12.5"


def test_snapshot_completeness_without_evidence_or_with_foreign_value_is_rejected():
    as_of = FieldValue.from_pdf(date(2025, 12, 31), 1, "ev-date")
    with pytest.raises(ValueError, match="requires evidence"):
        DepotSnapshot("snap-1", "depot-1", as_of, completeness=FieldValue.manual(SnapshotCompleteness.COMPLETE))
    with pytest.raises(ValueError):
        DepotSnapshot("snap-1", "depot-1", as_of, completeness=FieldValue.from_pdf("PARTIAL", 1, "ev-total"))


def test_snapshot_without_as_of_and_quantity_keeps_unknown_and_creates_no_event():
    position = DepotPosition("pos-1", FieldValue.from_pdf("DE0000000001", 1, "ev-isin"), FieldValue.unknown())
    snapshot = DepotSnapshot("snap-1", "depot-1", FieldValue.unknown(), positions=(position,))
    document = ParsedDocument("result-1", "doc-1", "synthetic", "1", "handler", depots=(Depot("depot-1"),),
                              depot_snapshots=(snapshot,),
                              evidence=_evidence("ev-isin"))

    assert document.events == ()
    payload = json.loads(document.to_json())["depot_snapshots"][0]
    assert payload["as_of"]["value"] == "UNKNOWN"
    assert payload["positions"][0]["quantity"]["value"] == "UNKNOWN"
    assert payload["completeness"]["value"] == "UNKNOWN"


def test_schema_114_snapshot_gets_unknown_completeness():
    legacy = {"schema_version": "1.14.0", "depot_snapshots": [{"positions": []}]}

    snapshot = normalize_result_payload(legacy)["depot_snapshots"][0]

    assert snapshot["completeness"] == {"value": "UNKNOWN", "source": "NOT_PROVIDED", "review_status": "UNREVIEWED",
                                        "page_number": None, "evidence_ids": []}


def test_tax_component_evidence_round_trips_and_legacy_component_gets_empty_evidence():
    from portman_parsers.api import TaxComponent, TaxEvent

    tax = TaxEvent("tax-1", "event-1", "ADVANCE_TAX", (TaxComponent("CAPITAL_GAINS_TAX", Decimal("1.00"), "EUR", ("ev-kapest",)),))
    document = ParsedDocument("result-1", "doc-1", "synthetic", "1", "handler",
                              events=(FinancialEvent("event-1", "doc-1", "ADVANCE_TAX", tax_events=(tax,)),))

    component = json.loads(document.to_json())["events"][0]["tax_events"][0]["components"][0]
    assert component == {"kind": "CAPITAL_GAINS_TAX", "amount": "1.00", "currency": "EUR", "evidence_ids": ["ev-kapest"]}
    legacy = {"schema_version": "1.14.0",
              "events": [{"tax_events": [{"components": [{"kind": "CAPITAL_GAINS_TAX", "amount": "1", "currency": "EUR"}]}]}]}
    assert normalize_result_payload(legacy)["events"][0]["tax_events"][0]["components"][0]["evidence_ids"] == []


def test_position_wkn_is_optional_evidenced_and_consistent():
    """4.29: belegte WKN neben der ISIN; ohne Fundstelle, falsches Format oder Widerspruch zur WKN-Kennung abgewiesen."""
    assert _position().security_wkn.value is MissingValue.UNKNOWN
    position = DepotPosition("pos-1", FieldValue.from_pdf("DE000BASF111", 1, "ev-isin"), FieldValue.from_pdf(Decimal("1"), 1, "ev-qty"),
                             security_wkn=FieldValue.from_pdf("BASF11", 1, "ev-isin"))
    assert position.security_wkn.value == "BASF11"
    with pytest.raises(ValueError, match="requires evidence"):
        DepotPosition("pos-1", FieldValue.from_pdf("DE000BASF111", 1, "ev-isin"), FieldValue.from_pdf(Decimal("1"), 1, "ev-qty"),
                      security_wkn=FieldValue.manual("BASF11"))
    with pytest.raises(ValueError, match="six-character"):
        DepotPosition("pos-1", FieldValue.from_pdf("DE000BASF111", 1, "ev-isin"), FieldValue.from_pdf(Decimal("1"), 1, "ev-qty"),
                      security_wkn=FieldValue.from_pdf("BASF1", 1, "ev-isin"))
    with pytest.raises(ValueError, match="contradicts"):
        DepotPosition("pos-1", FieldValue.from_pdf("A1JX52", 1, "ev-isin"), FieldValue.from_pdf(Decimal("1"), 1, "ev-qty"),
                      security_wkn=FieldValue.from_pdf("BASF11", 1, "ev-isin"))


def test_schema_1_16_position_gets_unknown_wkn():
    from portman_parsers.api import normalize_result_payload
    normalized = normalize_result_payload({"schema_version": "1.16.0",
                                           "depot_snapshots": [{"positions": [{"security_id": {"value": "DE000BASF111"}}]}]})
    assert normalized["schema_version"] == "1.19.0"
    assert normalized["depot_snapshots"][0]["positions"][0]["security_wkn"]["value"] == "UNKNOWN"
