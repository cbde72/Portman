"""Vertragsprüfung Parserauftrag 4.54 (Kapitalmaßnahme: Split/Spin-off mit belegtem Verhältnis). Nur synthetische Werte."""

import json
from datetime import date
from decimal import Decimal

import pytest

from portman_parsers.api import (
    CorporateActionDetails, CorporateActionType, FinancialEvent, MissingValue, ParsedDocument, SecurityMovement,
    normalize_result_payload,
)


def _split(**overrides):
    values = dict(action_type=CorporateActionType.STOCK_SPLIT, action_type_evidence_ids=("ev-type",),
                  ratio_held=Decimal(1), ratio_received=Decimal(3), ratio_evidence_ids=("ev-ratio",),
                  record_date=date(2026, 8, 28), record_date_evidence_ids=("ev-ratio",))
    values.update(overrides)
    return CorporateActionDetails(**values)


def _event(details, quantity=Decimal("3")):
    movement = SecurityMovement("sec-1", "event-1", "DE0000000001", quantity, ("ev-row",), "depot-1")
    return FinancialEvent("event-1", "doc-1", "STOCK_SPLIT", date(2026, 8, 31), security_movements=(movement,),
                          corporate_action_details=details)


def test_details_serialize_and_old_payloads_default_to_none():
    document = ParsedDocument("result-1", "doc-1", "plugin", "1.0", "handler", events=(_event(_split()),))
    payload = json.loads(document.to_json())
    details = payload["events"][0]["corporate_action_details"]
    assert (details["action_type"], details["ratio_held"], details["ratio_received"], details["record_date"]) == (
        "STOCK_SPLIT", "1", "3", "2026-08-28")
    del payload["events"][0]["corporate_action_details"]
    assert normalize_result_payload(payload)["events"][0]["corporate_action_details"] is None


@pytest.mark.parametrize("overrides", [
    dict(action_type_evidence_ids=()),
    dict(ratio_received=MissingValue.UNKNOWN),
    dict(ratio_evidence_ids=()),
    dict(ratio_held=Decimal(0)),
    dict(record_date_evidence_ids=()),
    dict(source_security_wkn="710000", source_security_evidence_ids=("ev-ratio",)),
])
def test_incomplete_or_contradictory_details_are_rejected(overrides):
    with pytest.raises((ValueError, TypeError)):
        _split(**overrides)


def test_event_with_details_needs_one_positive_movement():
    with pytest.raises(ValueError):
        _event(_split(), quantity=Decimal("-3"))
    spin_off = CorporateActionDetails(CorporateActionType.SPIN_OFF, ("ev-type",), Decimal(2), Decimal(1), ("ev-ratio",),
                                      source_security_wkn="710000", source_security_evidence_ids=("ev-ratio",))
    assert _event(spin_off).corporate_action_details.source_security_wkn == "710000"


def test_exchange_names_target_only_for_exchange_and_allows_outflow_4_59():
    import pytest
    from decimal import Decimal
    from portman_parsers.api import CorporateActionDetails, CorporateActionType, FinancialEvent, SecurityMovement

    details = CorporateActionDetails(CorporateActionType.EXCHANGE, ("ev-type",), ratio_held=Decimal(1), ratio_received=Decimal(1),
                                     ratio_evidence_ids=("ev-ratio",), target_security_wkn="A3D7VW",
                                     target_security_evidence_ids=("ev-ratio",))
    out = FinancialEvent("e1", "d1", "EXCHANGE_OUT", security_movements=(SecurityMovement("s1", "e1", "IE00BZ12WP82", Decimal("-1"), ()),),
                         corporate_action_details=details)
    assert out.corporate_action_details.target_security_wkn == "A3D7VW"
    with pytest.raises(ValueError):
        CorporateActionDetails(CorporateActionType.SPIN_OFF, ("ev-type",), target_security_wkn="A3D7VW",
                               target_security_evidence_ids=("ev",))
    split = CorporateActionDetails(CorporateActionType.STOCK_SPLIT, ("ev-type",))
    with pytest.raises(ValueError):
        FinancialEvent("e2", "d1", "STOCK_SPLIT", security_movements=(SecurityMovement("s2", "e2", "US0378331005", Decimal("-1"), ()),),
                       corporate_action_details=split)
