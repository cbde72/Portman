"""Aggregate parser result and deterministic JSON conversion."""

from dataclasses import dataclass, fields, is_dataclass
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
import json
from types import MappingProxyType
from typing import Any, Mapping

from .accounts import Account, AccountBalance
from .depots import Depot, DepotAccountLink, DepotSnapshot
from .events import AdvanceTaxCalculation, AdvanceTaxCarryforward, FinancialEvent, PositionSnapshot
from .evidence import Evidence
from .issues import Issue
from .values import FieldValue, MissingValue


SCHEMA_VERSION = "1.12.0"
LEGACY_SCHEMA_VERSIONS = frozenset({"1.5.0", "1.6.0", "1.7.0", "1.8.0", "1.9.0", "1.10.0", "1.11.0"})


def normalize_result_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Add Phase-0 optional fields while keeping older JSON readable.

    Stored parser runs are intentionally not rewritten.  The adapter creates a
    current in-memory view with explicit defaults for consumers that understand
    the current contract.
    """
    result = deepcopy(dict(payload))
    version = str(result.get("schema_version") or "1.5.0")
    if version not in LEGACY_SCHEMA_VERSIONS and version != SCHEMA_VERSION:
        raise ValueError(f"unsupported parser result schema: {version}")
    for event in result.get("events", ()):
        if isinstance(event, dict):
            for movement in event.get("cash_movements", ()):
                if isinstance(movement, dict):
                    movement.setdefault("original_amount", MissingValue.UNKNOWN.value)
                    movement.setdefault("original_currency", MissingValue.UNKNOWN.value)
                    movement.setdefault("original_amount_evidence_ids", [])
            event.setdefault("security_name", MissingValue.UNKNOWN.value)
            event.setdefault("security_wkn", MissingValue.UNKNOWN.value)
            event.setdefault("security_isin", MissingValue.UNKNOWN.value)
            event.setdefault("security_identity_evidence_ids", [])
            event.setdefault("bank_reference", MissingValue.UNKNOWN.value)
            event.setdefault("bank_reference_status", "MISSING")
            event.setdefault("bank_reference_evidence_ids", [])
            event.setdefault("exchange_rates", [])
            event.setdefault("counterparty", MissingValue.UNKNOWN.value)
            event.setdefault("counterparty_evidence_ids", [])
            event.setdefault("purpose", MissingValue.UNKNOWN.value)
            event.setdefault("purpose_evidence_ids", [])
            event.setdefault("event_date_type", MissingValue.UNKNOWN.value)
            event.setdefault("event_date_evidence_ids", [])
            event.setdefault("value_date", MissingValue.UNKNOWN.value)
            event.setdefault("value_date_evidence_ids", [])
            event.setdefault("reversal_details", None)
            for trade in event.get("trades", ()):
                if isinstance(trade, dict):
                    trade.setdefault("booking_date", MissingValue.UNKNOWN.value)
                    trade.setdefault("booking_date_evidence_ids", [])
            for tax in event.get("tax_events", ()):
                if isinstance(tax, dict):
                    tax.setdefault("tax_year_evidence_ids", [])
                    tax.setdefault("accrual_date_evidence_ids", [])
                    tax.setdefault("exemption_order_used_evidence_ids", [])
    for snapshot in result.get("depot_snapshots", ()):
        if isinstance(snapshot, dict):
            for position in snapshot.get("positions", ()):
                if isinstance(position, dict):
                    position.setdefault("custody_type", {
                        "value": MissingValue.UNKNOWN.value,
                        "source": "NOT_PROVIDED",
                        "review_status": "UNREVIEWED",
                        "page_number": None,
                        "evidence_ids": [],
                    })
                    if "market_value_currency" not in position:
                        position["market_value_currency"] = deepcopy(position.get("currency", {
                            "value": MissingValue.UNKNOWN.value,
                            "source": "NOT_PROVIDED",
                            "review_status": "UNREVIEWED",
                            "page_number": None,
                            "evidence_ids": [],
                        }))
                    for field_name in ("purchase_value", "purchase_value_currency", "gain_loss", "gain_loss_currency",
                                       "accrued_interest", "accrued_interest_currency"):
                        position.setdefault(field_name, {
                            "value": MissingValue.UNKNOWN.value,
                            "source": "NOT_PROVIDED",
                            "review_status": "UNREVIEWED",
                            "page_number": None,
                            "evidence_ids": [],
                        })
    result["schema_version"] = SCHEMA_VERSION
    return result


def _field_values(value: Any):
    if isinstance(value, FieldValue):
        yield value
    elif is_dataclass(value) and not isinstance(value, type):
        for item in fields(value):
            yield from _field_values(getattr(value, item.name))
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _field_values(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from _field_values(item)


def to_json_compatible(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: to_json_compatible(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(key): to_json_compatible(item) for key, item in sorted(value.items())}
    if isinstance(value, (tuple, list)):
        return [to_json_compatible(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    result_id: str
    document_id: str
    plugin_id: str
    plugin_version: str
    handler_id: str
    schema_version: str = SCHEMA_VERSION
    events: tuple[FinancialEvent, ...] = ()
    snapshots: tuple[PositionSnapshot, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    issues: tuple[Issue, ...] = ()
    attributes: Mapping[str, str | MissingValue] = MappingProxyType({})
    depots: tuple[Depot, ...] = ()
    accounts: tuple[Account, ...] = ()
    depot_snapshots: tuple[DepotSnapshot, ...] = ()
    account_balances: tuple[AccountBalance, ...] = ()
    depot_account_links: tuple[DepotAccountLink, ...] = ()
    tax_calculations: tuple[AdvanceTaxCalculation, ...] = ()
    tax_carryforwards: tuple[AdvanceTaxCarryforward, ...] = ()

    def __post_init__(self) -> None:
        if not all((self.result_id, self.document_id, self.plugin_id, self.plugin_version, self.handler_id)):
            raise ValueError("result, document, plugin and handler identities are required")
        for name in ("events", "snapshots", "evidence", "issues", "depots", "accounts",
                     "depot_snapshots", "account_balances", "depot_account_links"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        object.__setattr__(self, "tax_calculations", tuple(self.tax_calculations))
        object.__setattr__(self, "tax_carryforwards", tuple(self.tax_carryforwards))
        object.__setattr__(self, "attributes", MappingProxyType(dict(sorted(self.attributes.items()))))
        evidence_ids = [item.evidence_id for item in self.evidence]
        if len(evidence_ids) != len(set(evidence_ids)):
            raise ValueError("evidence identities must be unique")
        if any(item.document_id != self.document_id for item in self.evidence):
            raise ValueError("evidence must reference the parsed document")
        evidence_by_id = {item.evidence_id: item for item in self.evidence}
        master_data = (self.depots, self.accounts, self.depot_snapshots,
                       self.account_balances, self.depot_account_links)
        for sourced in _field_values(master_data):
            for evidence_id in sourced.evidence_ids:
                evidence = evidence_by_id.get(evidence_id)
                if evidence is None:
                    raise ValueError(f"field value references unknown Evidence {evidence_id}")
                if sourced.page_number is not None and evidence.page_number != sourced.page_number:
                    raise ValueError(f"field value page differs from Evidence {evidence_id}")
        event_ids = [item.event_id for item in self.events]
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("event identities must be unique")
        for values, attribute in ((self.depots, "depot_id"), (self.accounts, "account_id"),
                                  (self.depot_snapshots, "snapshot_id"),
                                  (self.account_balances, "balance_id"),
                                  (self.depot_account_links, "link_id")):
            identities = [getattr(item, attribute) for item in values]
            if len(identities) != len(set(identities)):
                raise ValueError(f"{attribute} identities must be unique")
        depot_ids = {item.depot_id for item in self.depots}
        account_ids = {item.account_id for item in self.accounts}
        if any(item.depot_id not in depot_ids for item in self.depot_snapshots):
            raise ValueError("depot snapshots must reference a known depot")
        if any(item.account_id not in account_ids for item in self.account_balances):
            raise ValueError("account balances must reference a known account")
        if any(item.depot_id not in depot_ids or item.account_id not in account_ids
               for item in self.depot_account_links):
            raise ValueError("depot-account links must reference known identities")

    def to_dict(self) -> dict[str, Any]:
        return to_json_compatible(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
