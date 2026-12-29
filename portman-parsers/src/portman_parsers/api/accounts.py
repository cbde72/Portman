"""Account master data and balances, separate from transactions and events."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Mapping
from enum import StrEnum

from .values import FieldValue, MissingValue


class AccountType(StrEnum):
    GIRO = "GIRO"
    TAGESGELD = "TAGESGELD"
    FESTGELD = "FESTGELD"
    CREDIT_CARD = "CREDIT_CARD"
    OTHER = "OTHER"


class AccountFunction(StrEnum):
    PAYMENT = "PAYMENT"
    SAVINGS = "SAVINGS"
    SETTLEMENT = "SETTLEMENT"
    DIVIDEND = "DIVIDEND"
    FEES = "FEES"
    TAX = "TAX"


@dataclass(frozen=True, slots=True)
class Account:
    account_id: str
    bank_name: FieldValue[str] = field(default_factory=FieldValue.unknown)
    account_name: FieldValue[str] = field(default_factory=FieldValue.unknown)
    account_type: FieldValue[AccountType] = field(default_factory=FieldValue.unknown)
    account_number: FieldValue[str] = field(default_factory=FieldValue.unknown)
    iban: FieldValue[str] = field(default_factory=FieldValue.unknown)
    bic: FieldValue[str] = field(default_factory=FieldValue.unknown)
    currency: FieldValue[str] = field(default_factory=FieldValue.unknown)
    holder_name: FieldValue[str] = field(default_factory=FieldValue.unknown)
    attributes: Mapping[str, FieldValue[Any]] = field(default_factory=dict)
    functions: tuple[FieldValue[AccountFunction], ...] = ()

    def __post_init__(self) -> None:
        if not self.account_id:
            raise ValueError("account identity is required")
        object.__setattr__(self, "attributes", MappingProxyType(dict(sorted(self.attributes.items()))))
        object.__setattr__(self, "functions", tuple(self.functions))


@dataclass(frozen=True, slots=True)
class AccountBalance:
    balance_id: str
    account_id: str
    as_of: FieldValue[date]
    amount: FieldValue[Decimal]
    currency: FieldValue[str]
    balance_type: FieldValue[str] = field(default_factory=lambda: FieldValue.manual("closing"))

    def __post_init__(self) -> None:
        if not self.balance_id or not self.account_id:
            raise ValueError("balance and account identities are required")
        if not isinstance(self.amount.value, (Decimal, MissingValue)):
            raise TypeError("known account balances must use Decimal")


@dataclass(frozen=True, slots=True)
class AccountSection:
    """One canonical statement section for one account or card in a document."""

    section_id: str
    account_id: str | None
    heading: FieldValue[str] = field(default_factory=FieldValue.unknown)
    account_type: FieldValue[AccountType] = field(default_factory=FieldValue.unknown)
    account_name: FieldValue[str] = field(default_factory=FieldValue.unknown)
    account_number: FieldValue[str] = field(default_factory=FieldValue.unknown)
    iban: FieldValue[str] = field(default_factory=FieldValue.unknown)
    card_last_four: FieldValue[str] = field(default_factory=FieldValue.unknown)
    page_start: int | None = None
    page_end: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    opening_date: FieldValue[date] = field(default_factory=FieldValue.unknown)
    opening_balance: FieldValue[Decimal] = field(default_factory=FieldValue.unknown)
    closing_date: FieldValue[date] = field(default_factory=FieldValue.unknown)
    closing_balance: FieldValue[Decimal] = field(default_factory=FieldValue.unknown)
    overview_balance: FieldValue[Decimal] = field(default_factory=FieldValue.unknown)
    event_ids: tuple[str, ...] = ()
    heading_evidence_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.section_id:
            raise ValueError("account section identity is required")
        for start, end, label in ((self.page_start, self.page_end, "page"), (self.line_start, self.line_end, "line")):
            if (start is None) != (end is None) or (start is not None and (start < 1 or end < start)):
                raise ValueError(f"invalid account section {label} range")
        object.__setattr__(self, "event_ids", tuple(dict.fromkeys(self.event_ids)))
        object.__setattr__(self, "heading_evidence_ids", tuple(dict.fromkeys(self.heading_evidence_ids)))
        object.__setattr__(self, "evidence_ids", tuple(dict.fromkeys(self.evidence_ids)))
