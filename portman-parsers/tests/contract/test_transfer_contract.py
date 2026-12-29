"""Vertragsprüfung Parserauftrag 4.24 (Depotübertrag: Richtung und Gegenstellen).

Nur synthetische Werte; keine echten Belege, Depot- oder Kontonummern.
"""

import json
from datetime import date
from decimal import Decimal

import pytest

from portman_parsers.api import (
    FinancialEvent,
    MissingValue,
    ParsedDocument,
    SecurityMovement,
    SecurityTransferDetails,
    TransferDirection,
    normalize_result_payload,
)

ISIN = "DE0000000001"


def _details(**overrides):
    values = dict(direction=TransferDirection.INBOUND, direction_evidence_ids=("ev-title",),
                  target_depot_ref="DEPOT-B", target_depot_ref_evidence_ids=("ev-depot",),
                  security_isin=ISIN, security_isin_evidence_ids=("ev-sec",),
                  quantity=Decimal("2.5"), quantity_evidence_ids=("ev-sec",),
                  transfer_date=date(2026, 7, 1), transfer_date_evidence_ids=("ev-valuta",),
                  reference="REF-1", reference_evidence_ids=("ev-ref",))
    values.update(overrides)
    return SecurityTransferDetails(**values)


def _event(details, quantity=Decimal("2.5"), event_id="event-1", kind="TRANSFER_IN"):
    movement = SecurityMovement(f"sec-{event_id}", event_id, ISIN, quantity, ("ev-sec",), "depot-1")
    return FinancialEvent(event_id, "doc-1", kind, date(2026, 7, 1), security_movements=(movement,),
                          transfer_details=details)


def _payload(event):
    document = ParsedDocument("result-1", "doc-1", "synthetic", "1", "handler", events=(event,))
    return json.loads(document.to_json())["events"][0]["transfer_details"]


def test_inbound_with_unknown_source_round_trips_without_guessed_counterpart():
    payload = _payload(_event(_details()))

    assert payload["direction"] == "INBOUND" and payload["direction_evidence_ids"] == ["ev-title"]
    assert payload["target_depot_ref"] == "DEPOT-B"
    assert payload["source_depot_ref"] == "UNKNOWN" and payload["source_depot_ref_evidence_ids"] == []
    assert payload["quantity"] == "2.5" and payload["transfer_date"] == "2026-07-01"
    assert payload["reference"] == "REF-1"


def test_outbound_requires_negative_movement_and_carries_known_target():
    details = _details(direction=TransferDirection.OUTBOUND, source_depot_ref="DEPOT-A",
                       source_depot_ref_evidence_ids=("ev-depot",), target_depot_ref="DEPOT-B",
                       target_depot_ref_evidence_ids=("ev-target",))
    payload = _payload(_event(details, Decimal("-2.5"), kind="TRANSFER_OUT"))

    assert payload["direction"] == "OUTBOUND"
    assert (payload["source_depot_ref"], payload["target_depot_ref"]) == ("DEPOT-A", "DEPOT-B")


def test_internal_pair_keeps_two_one_sided_records_with_shared_reference():
    outbound = _event(_details(direction="OUTBOUND", target_depot_ref=MissingValue.UNKNOWN, target_depot_ref_evidence_ids=(),
                               source_depot_ref="DEPOT-A", source_depot_ref_evidence_ids=("ev-depot",)),
                      Decimal("-2.5"), "event-out", "TRANSFER_OUT")
    inbound = _event(_details(), event_id="event-in")

    assert outbound.transfer_details.reference == inbound.transfer_details.reference
    assert outbound.transfer_details.direction is TransferDirection.OUTBOUND
    assert inbound.transfer_details.source_depot_ref is MissingValue.UNKNOWN


def test_partial_information_stays_unknown_and_direction_is_never_derived_from_sign():
    details = SecurityTransferDetails(security_isin=ISIN, security_isin_evidence_ids=("ev-sec",))
    event = _event(details, Decimal("-1"))

    assert event.transfer_details.direction is MissingValue.UNKNOWN
    assert event.transfer_details.reference is MissingValue.UNKNOWN
    assert _payload(event)["direction"] == "UNKNOWN"


def test_partial_transfer_quantity_is_transported_exactly():
    assert _payload(_event(_details(quantity=Decimal("0.125")), Decimal("0.125")))["quantity"] == "0.125"


def test_sign_contradicting_evidenced_direction_is_rejected():
    with pytest.raises(ValueError, match="contradicts"):
        _event(_details(), Decimal("-2.5"))


@pytest.mark.parametrize("overrides, message", [
    ({"quantity": Decimal("-2.5")}, "unsigned"),
    ({"reference_evidence_ids": ()}, "requires evidence"),
    ({"source_depot_ref_evidence_ids": ("ev-x",)}, "cannot reference evidence"),
    ({"source_depot_ref": "DEPOT-B", "source_depot_ref_evidence_ids": ("ev-x",)}, "must differ"),
    ({"target_depot_ref": " ", "target_depot_ref_evidence_ids": ("ev-x",)}, "non-empty"),
])
def test_invalid_or_ambiguous_details_are_rejected(overrides, message):
    with pytest.raises(ValueError, match=message):
        _details(**overrides)


def test_foreign_direction_is_rejected():
    with pytest.raises(ValueError):
        _details(direction="SIDEWAYS")


def test_schema_115_event_gets_no_transfer_details():
    legacy = {"schema_version": "1.15.0", "events": [{"kind": "TRANSFER_IN"}]}

    assert normalize_result_payload(legacy)["events"][0]["transfer_details"] is None
