"""Stable public data-transfer contracts."""

from .accounts import Account, AccountBalance, AccountFunction, AccountSection, AccountType
from .depots import Depot, DepotAccountLink, DepotPosition, DepotSnapshot, DepotType, SnapshotCompleteness
from .detection import Detection
from .documents import PdfDocument, PdfPage
from .cost_reports import CostCategory, CostReport, CostReportLine, CostReportPosition
from .annual_tax import ANNUAL_TAX_KEYS, AnnualTaxStatement, AnnualTaxValue
from .loss_offsets import LossOffsetPot, LossOffsetPotState, LossOffsetSource, LossOffsetStatement, LossOffsetTax
from .events import (
    AdvanceTaxCalculation,
    AdvanceTaxCarryforward,
    AllocationStatus,
    CashMovement,
    CashMovementType,
    CashSettlementRoute,
    CashStatus,
    CostEvent,
    CostInformationType,
    CorporateActionDetails,
    CorporateActionType,
    ExchangeRate,
    FeeAllocation,
    FeeEffect,
    FeeEvent,
    FinancialEvent,
    Position,
    PositionSnapshot,
    ReversalDetails,
    SecurityTransferDetails,
    TransferDirection,
    SecurityMovement,
    SecurityTrade,
    AdvanceTaxRow,
    TaxComponent,
    TaxEvent,
    TaxYearState,
    TaxApprovalStatus,
    TaxRuleSet,
    StatutoryBaseRate,
)
from .evidence import Evidence
from .issues import Issue, IssueNature, IssueSeverity, ParserHandlerError
from .results import MissingValue, ParsedDocument, SCHEMA_VERSION as RESULT_SCHEMA_VERSION, normalize_result_payload, to_json_compatible
from .values import FieldValue, ReviewStatus, ValueSource

API_VERSION = "0.19"
SCHEMA_VERSION = RESULT_SCHEMA_VERSION

__all__ = ["ANNUAL_TAX_KEYS", "AnnualTaxStatement", "AnnualTaxValue", 
    "API_VERSION", "SCHEMA_VERSION", "Account", "AccountBalance", "AccountFunction", "AccountSection", "AccountType", "AdvanceTaxCalculation", "CostCategory", "CostReport", "CostReportLine", "CostReportPosition", "LossOffsetPot", "LossOffsetPotState", "LossOffsetSource", "LossOffsetStatement", "LossOffsetTax", "AdvanceTaxCarryforward", "AllocationStatus",
    "CashMovement", "CashMovementType", "CashSettlementRoute", "CashStatus", "CostEvent", "CostInformationType", "CorporateActionDetails", "CorporateActionType", "ExchangeRate",
    "Depot", "DepotAccountLink", "DepotPosition", "DepotSnapshot", "DepotType", "SnapshotCompleteness",
    "Detection", "Evidence", "FeeAllocation", "FeeEffect", "FeeEvent", "FinancialEvent",
    "Issue", "IssueNature", "IssueSeverity", "ParserHandlerError",
    "FieldValue", "MissingValue", "ParsedDocument", "PdfDocument", "PdfPage", "Position",
    "ReviewStatus", "ValueSource",
    "PositionSnapshot", "ReversalDetails", "SecurityMovement", "SecurityTransferDetails", "TransferDirection", "SecurityTrade", "StatutoryBaseRate", "TaxApprovalStatus", "AdvanceTaxRow", "TaxComponent", "TaxEvent", "TaxYearState", "TaxRuleSet",
    "normalize_result_payload", "to_json_compatible",
]
