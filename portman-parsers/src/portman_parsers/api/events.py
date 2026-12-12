"""Economic event contracts with explicit cash and security effects."""

from dataclasses import dataclass, field, fields
from datetime import date
from decimal import Decimal
from enum import StrEnum
import re
from typing import Any, Mapping

from .values import MissingValue


def _decimal(value: Decimal) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError("financial values must be Decimal")
    return value


def _currency(value: str) -> str:
    value = value.upper()
    if len(value) != 3 or not value.isalpha():
        raise ValueError("currency must be a three-letter ISO-style code")
    return value


class CashStatus(StrEnum):
    """Zahlungssemantik einer Geldbewegung (Parserauftrag 4.23).

    ``ACTUAL`` nur, wenn der Beleg eine ausgeführte Kontobuchung belegt (Kontoauszug, Finanzreport,
    ausdrücklich gebuchte Gutschrift/Belastung). Abrechnungen, voraussichtliche Gutschriften,
    Wiederanlagen und Settlement-Prognosen bleiben ``EXPECTED``. Ist die Semantik aus dem Beleg nicht
    bestimmbar, gilt ``UNKNOWN`` – niemals implizit ``ACTUAL``.
    """

    ACTUAL = "ACTUAL"
    EXPECTED = "EXPECTED"
    UNKNOWN = "UNKNOWN"


class CashSettlementRoute(StrEnum):
    """Belegter Finanzierungs-/Zahlungsweg einer Geldbewegung (Parserauftrag 4.34).

    ``EXTERNAL_TRANSFER``: Zahlung kommt per Überweisung von außen (z. B. Arbeitgeber-VL), kein Kundenkonto belegt.
    ``REINVESTMENT``: Betrag wird ohne Kontobuchung wieder angelegt bzw. stammt aus einer Ausschüttung.
    ``ACCOUNT``: Zahlung über ein im Beleg genanntes Konto. Unbelegt bleibt der Weg ``UNKNOWN``.
    """

    ACCOUNT = "ACCOUNT"
    EXTERNAL_TRANSFER = "EXTERNAL_TRANSFER"
    REINVESTMENT = "REINVESTMENT"


class CashMovementType(StrEnum):
    DEPOSIT = "DEPOSIT"
    WITHDRAWAL = "WITHDRAWAL"
    TRANSFER = "TRANSFER"
    STANDING_ORDER = "STANDING_ORDER"
    DIRECT_DEBIT = "DIRECT_DEBIT"
    CARD_PAYMENT = "CARD_PAYMENT"
    INTERNAL_TRANSFER = "INTERNAL_TRANSFER"
    INTEREST_CREDIT = "INTEREST_CREDIT"
    INTEREST_DEBIT = "INTEREST_DEBIT"
    DIVIDEND_CREDIT = "DIVIDEND_CREDIT"
    SECURITY_BUY = "SECURITY_BUY"
    SECURITY_SELL = "SECURITY_SELL"
    TAX_DEBIT = "TAX_DEBIT"
    TAX_REFUND = "TAX_REFUND"
    FEE_DEBIT = "FEE_DEBIT"
    FEE_REFUND = "FEE_REFUND"
    REVERSAL = "REVERSAL"
    OTHER = "OTHER"


class FeeEffect(StrEnum):
    ACTUAL_BOOKED = "ACTUAL_BOOKED"
    INCLUDED_IN_SETTLEMENT = "INCLUDED_IN_SETTLEMENT"
    INFORMATIONAL = "INFORMATIONAL"
    ESTIMATED = "ESTIMATED"
    REFUND = "REFUND"
    REVERSAL = "REVERSAL"


class CostInformationType(StrEnum):
    NONE = "NONE"
    MIFID_EX_ANTE = "MIFID_EX_ANTE"
    MIFID_EX_POST = "MIFID_EX_POST"


class AllocationStatus(StrEnum):
    VERIFIED = "VERIFIED"
    UNSECURED = "UNSECURED"


@dataclass(frozen=True, slots=True)
class FeeAllocation:
    target_type: str
    target_id: str
    status: AllocationStatus = AllocationStatus.UNSECURED
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.target_type or not self.target_id:
            raise ValueError("fee allocation target type and identity are required")
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))


@dataclass(frozen=True, slots=True)
class FeeEvent:
    fee_id: str
    category: str
    subcategory: str
    amount: Decimal
    currency: str
    fee_date: date
    effect: FeeEffect
    document_id: str
    bank_id: str = ""
    depot_id: str | None = None
    account_id: str | None = None
    security_id: str | None = None
    transaction_id: str | None = None
    cash_movement_id: str | None = None
    external_reference: str | None = None
    reverses_fee_id: str | None = None
    allocations: tuple[FeeAllocation, ...] = ()
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not all((self.fee_id, self.category, self.subcategory, self.document_id)):
            raise ValueError("fee identity, category, subcategory and document are required")
        object.__setattr__(self, "amount", _decimal(self.amount))
        object.__setattr__(self, "currency", _currency(self.currency))
        object.__setattr__(self, "allocations", tuple(self.allocations))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        if self.amount < 0:
            raise ValueError("fee amount is unsigned; refunds and reversals use FeeEffect")
        if not self.evidence_ids:
            raise ValueError("every fee requires Evidence")
        if self.effect == FeeEffect.REVERSAL and not self.reverses_fee_id:
            raise ValueError("fee reversals must reference the original fee")

    @property
    def economic_amount(self) -> Decimal:
        if self.effect in {FeeEffect.REFUND, FeeEffect.REVERSAL}:
            return -self.amount
        return self.amount


@dataclass(frozen=True, slots=True)
class CashMovement:
    movement_id: str
    event_id: str
    amount: Decimal
    currency: str
    status: CashStatus
    account_ref: str = ""
    evidence_ids: tuple[str, ...] = ()
    account_id: str | None = None
    linked_security_movement_id: str | None = None
    movement_type: CashMovementType = CashMovementType.OTHER
    transfer_id: str | None = None
    counterpart_movement_id: str | None = None
    original_amount: Decimal | MissingValue = MissingValue.UNKNOWN
    original_currency: str | MissingValue = MissingValue.UNKNOWN
    original_amount_evidence_ids: tuple[str, ...] = ()
    account_section_id: str | None = None
    # 4.23: Fundstellen der Zahlungssemantik sowie Buchungs-/Valutadatum je Geldbewegung (nullable, eigene Evidenz).
    status_evidence_ids: tuple[str, ...] = ()
    booking_date: date | MissingValue = MissingValue.UNKNOWN
    booking_date_evidence_ids: tuple[str, ...] = ()
    value_date: date | MissingValue = MissingValue.UNKNOWN
    value_date_evidence_ids: tuple[str, ...] = ()
    # 4.34: belegter Zahlungsweg; unbekannt ohne Fundstelle.
    settlement_route: CashSettlementRoute | MissingValue = MissingValue.UNKNOWN
    settlement_route_evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.movement_id or not self.event_id:
            raise ValueError("cash movement and event identities are required")
        object.__setattr__(self, "status", CashStatus(self.status))
        object.__setattr__(self, "settlement_route_evidence_ids", tuple(self.settlement_route_evidence_ids))
        if self.settlement_route is MissingValue.UNKNOWN:
            if self.settlement_route_evidence_ids:
                raise ValueError("unknown settlement route cannot reference evidence")
        else:
            object.__setattr__(self, "settlement_route", CashSettlementRoute(self.settlement_route))
            if not self.settlement_route_evidence_ids:
                raise ValueError("settlement route requires evidence")
        for name in ("status_evidence_ids", "booking_date_evidence_ids", "value_date_evidence_ids"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        for name in ("booking_date", "value_date"):
            value = getattr(self, name)
            evidence = getattr(self, f"{name}_evidence_ids")
            if value is MissingValue.UNKNOWN:
                if evidence:
                    raise ValueError(f"unknown cash {name} cannot reference evidence")
            elif not isinstance(value, date):
                raise TypeError(f"cash {name} must be a date or UNKNOWN")
            elif not evidence:
                raise ValueError(f"cash {name} requires evidence")
        object.__setattr__(self, "amount", _decimal(self.amount))
        object.__setattr__(self, "currency", _currency(self.currency))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        object.__setattr__(self, "original_amount_evidence_ids", tuple(self.original_amount_evidence_ids))
        if isinstance(self.original_amount, Decimal):
            object.__setattr__(self, "original_amount", _decimal(self.original_amount))
        if isinstance(self.original_currency, str) and not isinstance(self.original_currency, MissingValue):
            object.__setattr__(self, "original_currency", _currency(self.original_currency))
        if (self.original_amount is MissingValue.UNKNOWN) != (self.original_currency is MissingValue.UNKNOWN):
            raise ValueError("original amount and currency must be known together")
        if self.original_amount is not MissingValue.UNKNOWN and not self.original_amount_evidence_ids:
            raise ValueError("original amount requires evidence")


@dataclass(frozen=True, slots=True)
class SecurityMovement:
    movement_id: str
    event_id: str
    security_id: str
    quantity: Decimal
    evidence_ids: tuple[str, ...] = ()
    depot_id: str | None = None
    linked_cash_movement_id: str | None = None
    # 4.81 (Schema 1.26.0): Tag, an dem die Bank die Stücke im Depot verbucht hat, wenn der Beleg ihn ausdrücklich
    # als Depotbuchung nennt. Maßgeblich dafür, ob ein Bestandsauszug der Bank die Bewegung schon enthält.
    depot_booking_date: date | MissingValue = MissingValue.UNKNOWN
    depot_booking_date_evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.movement_id or not self.event_id or not self.security_id:
            raise ValueError("security movement identity, event and security are required")
        object.__setattr__(self, "quantity", _decimal(self.quantity))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        object.__setattr__(self, "depot_booking_date_evidence_ids", tuple(self.depot_booking_date_evidence_ids))
        if isinstance(self.depot_booking_date, date) and not self.depot_booking_date_evidence_ids:
            raise ValueError("depot booking date requires evidence")


@dataclass(frozen=True, slots=True)
class SecurityTrade:
    """Values printed on a security settlement; printed values are never recomputed."""

    trade_id: str
    event_id: str
    side: str
    security_name: str | MissingValue = MissingValue.UNKNOWN
    isin: str | MissingValue = MissingValue.UNKNOWN
    wkn: str | MissingValue = MissingValue.UNKNOWN
    quantity: Decimal | MissingValue = MissingValue.UNKNOWN
    trade_date: date | MissingValue = MissingValue.UNKNOWN
    execution_date: date | MissingValue = MissingValue.UNKNOWN
    value_date: date | MissingValue = MissingValue.UNKNOWN
    price: Decimal | MissingValue = MissingValue.UNKNOWN
    price_currency: str | MissingValue = MissingValue.UNKNOWN
    market_value: Decimal | MissingValue = MissingValue.UNKNOWN
    gross_amount: Decimal | MissingValue = MissingValue.UNKNOWN
    exchange_rate: Decimal | MissingValue = MissingValue.UNKNOWN
    settlement_amount: Decimal | MissingValue = MissingValue.UNKNOWN
    settlement_currency: str | MissingValue = MissingValue.UNKNOWN
    depot_id: str | None = None
    account_id: str | None = None
    evidence_ids: tuple[str, ...] = ()
    booking_date: date | MissingValue = MissingValue.UNKNOWN
    booking_date_evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.trade_id or not self.event_id or self.side not in {"BUY", "SELL", "REDEMPTION"}:
            raise ValueError("trade identity, parent event and supported side are required")
        for name in ("quantity", "price", "market_value", "gross_amount", "exchange_rate", "settlement_amount"):
            value = getattr(self, name)
            if isinstance(value, Decimal):
                object.__setattr__(self, name, _decimal(value))
        for name in ("price_currency", "settlement_currency"):
            value = getattr(self, name)
            if isinstance(value, str) and not isinstance(value, MissingValue):
                object.__setattr__(self, name, _currency(value))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        object.__setattr__(self, "booking_date_evidence_ids", tuple(self.booking_date_evidence_ids))


@dataclass(frozen=True, slots=True)
class ExchangeRate:
    """Belegter Kurs: eine Einheit der Basiswährung entspricht rate Kurseinheiten."""

    exchange_rate_id: str
    event_id: str
    rate: Decimal
    base_currency: str
    quote_currency: str
    rate_date: date | MissingValue = MissingValue.UNKNOWN
    rate_type: str | MissingValue = MissingValue.UNKNOWN
    evidence_ids: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "ExchangeRate":
        """Rebuild an ExchangeRate from its JSON-compatible dictionary."""
        raw_rate = payload["rate"]
        if isinstance(raw_rate, float):
            raise TypeError("exchange rate JSON value must preserve Decimal as a string")
        rate = raw_rate if isinstance(raw_rate, Decimal) else Decimal(str(raw_rate))
        raw_date = payload.get("rate_date", MissingValue.UNKNOWN.value)
        rate_date = MissingValue.UNKNOWN if raw_date == MissingValue.UNKNOWN.value else date.fromisoformat(raw_date)
        raw_type = payload.get("rate_type", MissingValue.UNKNOWN.value)
        rate_type = MissingValue.UNKNOWN if raw_type == MissingValue.UNKNOWN.value else raw_type
        return cls(
            str(payload["exchange_rate_id"]), str(payload["event_id"]), rate,
            str(payload["base_currency"]), str(payload["quote_currency"]), rate_date, rate_type,
            tuple(payload.get("evidence_ids", ())),
        )

    def __post_init__(self) -> None:
        if not self.exchange_rate_id or not self.event_id:
            raise ValueError("exchange-rate and parent-event identities are required")
        object.__setattr__(self, "rate", _decimal(self.rate))
        if not self.rate.is_finite() or self.rate <= 0:
            raise ValueError("exchange rate must be finite and positive")
        object.__setattr__(self, "base_currency", _currency(self.base_currency))
        object.__setattr__(self, "quote_currency", _currency(self.quote_currency))
        if self.base_currency == self.quote_currency:
            raise ValueError("exchange-rate currencies must be different")
        if self.rate_date is not MissingValue.UNKNOWN and not isinstance(self.rate_date, date):
            raise TypeError("exchange-rate date must be a date or UNKNOWN")
        if self.rate_type is not MissingValue.UNKNOWN and (not isinstance(self.rate_type, str) or not self.rate_type.strip()):
            raise ValueError("exchange-rate type must be a non-empty string or UNKNOWN")
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        if not self.evidence_ids:
            raise ValueError("exchange rate requires evidence")


@dataclass(frozen=True, slots=True)
class TaxComponent:
    kind: str
    amount: Decimal
    currency: str
    # 4.26: Fundstelle je Steuerart (optional; ältere Ausgaben ohne Einzelbeleg bleiben lesbar).
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.kind:
            raise ValueError("tax component kind is required")
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        object.__setattr__(self, "amount", _decimal(self.amount))
        object.__setattr__(self, "currency", _currency(self.currency))
        if self.amount < 0:
            raise ValueError("tax components are unsigned; cash direction belongs to CashMovement")


class TaxApprovalStatus(StrEnum):
    NOT_APPROVED = "NOT_APPROVED"
    SYNTHETIC_ONLY = "SYNTHETIC_ONLY"
    REFERENCE_CONFIRMED = "REFERENCE_CONFIRMED"


@dataclass(frozen=True, slots=True)
class StatutoryBaseRate:
    tax_year: int
    rate: Decimal
    source_reference: str
    published_on: date | None = None
    jurisdiction: str = "DE"

    def __post_init__(self) -> None:
        object.__setattr__(self, "rate", _decimal(self.rate))
        if not self.source_reference:
            raise ValueError("statutory rates require a source reference")


@dataclass(frozen=True, slots=True)
class TaxRuleSet:
    tax_year: int
    base_rate: StatutoryBaseRate
    base_yield_factor: Decimal = Decimal("0.70")
    capital_gains_tax_rate: Decimal = Decimal("0.25")
    solidarity_rate: Decimal = Decimal("0.055")
    church_tax_rate: Decimal | MissingValue = MissingValue.UNKNOWN
    bank_id: str | None = None
    source_reference: str = ""

    def __post_init__(self) -> None:
        for name in ("base_yield_factor", "capital_gains_tax_rate", "solidarity_rate"):
            object.__setattr__(self, name, _decimal(getattr(self, name)))
        if isinstance(self.church_tax_rate, Decimal):
            object.__setattr__(self, "church_tax_rate", _decimal(self.church_tax_rate))
        if self.base_rate.tax_year != self.tax_year:
            raise ValueError("base rate and rule set tax years must match")


@dataclass(frozen=True, slots=True)
class AdvanceTaxCalculation:
    tax_event_id: str
    base_yield: Decimal | MissingValue
    appreciation_cap: Decimal | MissingValue
    assessment_basis: Decimal | MissingValue
    advance_before_partial_exemption: Decimal | MissingValue
    taxable_amount: Decimal | MissingValue
    assessed_tax_liability: Decimal | MissingValue
    expected_components: tuple[TaxComponent, ...] = ()
    pro_rata_factor: Decimal | MissingValue = MissingValue.UNKNOWN
    differences: tuple[tuple[str, Decimal], ...] = ()
    approval_status: TaxApprovalStatus = TaxApprovalStatus.NOT_APPROVED
    rule_source_reference: str = ""
    currency: str = "EUR"

    def __post_init__(self) -> None:
        object.__setattr__(self, "expected_components", tuple(self.expected_components))
        object.__setattr__(self, "differences", tuple(self.differences))
        object.__setattr__(self, "currency", _currency(self.currency))


@dataclass(frozen=True, slots=True)
class AdvanceTaxCarryforward:
    carryforward_id: str
    tax_event_id: str
    depot_id: str
    isin: str
    tax_year: int
    taxed_advance_amount: Decimal
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "taxed_advance_amount", _decimal(self.taxed_advance_amount))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))


@dataclass(frozen=True, slots=True)
class TaxYearState:
    """Jahresstand laut Steuermitteilung (Spalten „vor“/„nach“ Ermittlung); kumulierte Bankwerte, keine Einzelwerte.

    Felder: bisher einbehaltene Steuern sowie Verrechnungssalden und verfügbarer Freistellungsauftrag, jeweils vor und
    nach diesem Vorgang. Fehlt die Tabelle oder ist sie nicht eindeutig lesbar, liefert der Parser keinen Jahresstand."""

    tax_year: int
    capital_gains_tax_before: Decimal
    capital_gains_tax_after: Decimal
    solidarity_surcharge_before: Decimal
    solidarity_surcharge_after: Decimal
    church_tax_before: Decimal
    church_tax_after: Decimal
    credited_foreign_tax_before: Decimal
    credited_foreign_tax_after: Decimal
    stock_balance_before: Decimal
    stock_balance_after: Decimal
    other_balance_before: Decimal
    other_balance_after: Decimal
    creditable_foreign_tax_before: Decimal
    creditable_foreign_tax_after: Decimal
    exemption_available_before: Decimal
    exemption_available_after: Decimal
    currency: str = "EUR"
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if isinstance(value, Decimal):
                object.__setattr__(self, item.name, _decimal(value))
        object.__setattr__(self, "currency", _currency(self.currency))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))


@dataclass(frozen=True, slots=True)
class AdvanceTaxRow:
    """Eine gedruckte Zeile „Vorabpauschale <Fondsart> vor/nach Teilfreistellung ab <Monat>“ (Schema 1.27.0).

    ``stage`` ist ``BEFORE_PARTIAL_EXEMPTION`` oder ``AFTER_PARTIAL_EXEMPTION``; ``from_month`` der belegte Monat (1–12)
    der zeitanteiligen Zeile, unbekannt ohne Monatsangabe. ``gross``/``net`` sind die Spalten „Steuerpflicht brutto“ und
    „Steuerpflicht netto“. Der Parser summiert die Zeilen nicht."""

    stage: str
    fund_type: str
    gross: Decimal
    net: Decimal
    from_month: int | MissingValue = MissingValue.UNKNOWN
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.stage not in {"BEFORE_PARTIAL_EXEMPTION", "AFTER_PARTIAL_EXEMPTION"}:
            raise ValueError("unbekannte Stufe der Vorabpauschalenzeile")
        if isinstance(self.from_month, int) and not 1 <= self.from_month <= 12:
            raise ValueError("Monat der Vorabpauschalenzeile muss 1 bis 12 sein")
        if not self.fund_type.strip():
            raise ValueError("Fondsart der Vorabpauschalenzeile fehlt")
        object.__setattr__(self, "gross", _decimal(self.gross))
        object.__setattr__(self, "net", _decimal(self.net))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))


@dataclass(frozen=True, slots=True)
class TaxEvent:
    tax_event_id: str
    event_id: str
    kind: str
    components: tuple[TaxComponent, ...] = ()
    taxable_basis: Decimal | None = None
    cash_movement_id: str | None = None
    evidence_ids: tuple[str, ...] = ()
    depot_id: str | None = None
    isin: str | None = None
    tax_year: int | None = None
    accrual_date: date | None = None
    booking_date: date | MissingValue = MissingValue.UNKNOWN
    value_date: date | MissingValue = MissingValue.UNKNOWN
    bank_id: str = ""
    currency: str = "EUR"
    account_id: str | None = None
    assessment_basis: Decimal | MissingValue = MissingValue.UNKNOWN
    advance_before_partial_exemption: Decimal | MissingValue = MissingValue.UNKNOWN
    taxable_amount: Decimal | MissingValue = MissingValue.UNKNOWN
    stated_tax_liability: Decimal | MissingValue = MissingValue.UNKNOWN
    actually_withheld_tax: Decimal | MissingValue = MissingValue.UNKNOWN
    distributions: Decimal | MissingValue = MissingValue.UNKNOWN
    start_value: Decimal | MissingValue = MissingValue.UNKNOWN
    end_value: Decimal | MissingValue = MissingValue.UNKNOWN
    partial_exemption_rate: Decimal | MissingValue = MissingValue.UNKNOWN
    exemption_order_used: Decimal | MissingValue = MissingValue.UNKNOWN
    loss_offset_used: Decimal | MissingValue = MissingValue.UNKNOWN
    acquisition_date: date | MissingValue = MissingValue.UNKNOWN
    approval_status: TaxApprovalStatus = TaxApprovalStatus.NOT_APPROVED
    tax_year_evidence_ids: tuple[str, ...] = ()
    accrual_date_evidence_ids: tuple[str, ...] = ()
    exemption_order_used_evidence_ids: tuple[str, ...] = ()
    gross_income: Decimal | MissingValue = MissingValue.UNKNOWN
    # 4.47: anrechenbare ausländische Quellensteuer laut Beleg (Steuerwert der Bank, keine Zahlung).
    creditable_foreign_tax: Decimal | MissingValue = MissingValue.UNKNOWN
    creditable_foreign_tax_evidence_ids: tuple[str, ...] = ()
    year_state: TaxYearState | None = None
    # Schema 1.27.0: Fundstellen der Bemessungsgrundlage vor (brutto) und nach (netto) Freistellung/Verlustverrechnung.
    assessment_basis_evidence_ids: tuple[str, ...] = ()
    taxable_amount_evidence_ids: tuple[str, ...] = ()
    # Schema 1.27.0: Fondsart laut Beleg (Rohtext, z. B. „Aktienfonds“) und gedruckte Vorabpauschalenzeilen.
    fund_type: str | MissingValue = MissingValue.UNKNOWN
    fund_type_evidence_ids: tuple[str, ...] = ()
    advance_rows: tuple[AdvanceTaxRow, ...] = ()
    # Schema 1.27.0: steuerfreie Leistung aus dem steuerlichen Einlagekonto (§ 27 KStG) laut Beleg; kein Kapitalertrag.
    capital_repayment: Decimal | MissingValue = MissingValue.UNKNOWN
    capital_repayment_evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.tax_event_id or not self.event_id or not self.kind:
            raise ValueError("tax event identity, parent event and kind are required")
        if self.taxable_basis is not None:
            object.__setattr__(self, "taxable_basis", _decimal(self.taxable_basis))
        object.__setattr__(self, "components", tuple(self.components))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        object.__setattr__(self, "advance_rows", tuple(self.advance_rows))
        for name in ("tax_year_evidence_ids", "accrual_date_evidence_ids", "exemption_order_used_evidence_ids",
                     "creditable_foreign_tax_evidence_ids", "assessment_basis_evidence_ids", "taxable_amount_evidence_ids",
                     "fund_type_evidence_ids", "capital_repayment_evidence_ids"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        object.__setattr__(self, "currency", _currency(self.currency))
        for name in ("assessment_basis", "advance_before_partial_exemption", "taxable_amount",
                     "stated_tax_liability", "actually_withheld_tax", "distributions", "start_value",
                     "end_value", "partial_exemption_rate", "exemption_order_used", "loss_offset_used", "gross_income",
                     "creditable_foreign_tax", "capital_repayment"):
            value = getattr(self, name)
            if isinstance(value, Decimal):
                object.__setattr__(self, name, _decimal(value))


@dataclass(frozen=True, slots=True)
class ReversalDetails:
    """Belegangaben zur stornierten Buchung, getrennt von der Stornoreferenz."""

    original_reference: str | MissingValue = MissingValue.UNKNOWN
    original_reference_evidence_ids: tuple[str, ...] = ()
    original_ex_date: date | MissingValue = MissingValue.UNKNOWN
    original_ex_date_evidence_ids: tuple[str, ...] = ()
    original_payment_date: date | MissingValue = MissingValue.UNKNOWN
    original_payment_date_evidence_ids: tuple[str, ...] = ()
    original_business_date: date | MissingValue = MissingValue.UNKNOWN
    original_business_date_evidence_ids: tuple[str, ...] = ()
    original_value_date: date | MissingValue = MissingValue.UNKNOWN
    original_value_date_evidence_ids: tuple[str, ...] = ()
    original_booking_date: date | MissingValue = MissingValue.UNKNOWN
    original_booking_date_evidence_ids: tuple[str, ...] = ()
    quantity: Decimal | MissingValue = MissingValue.UNKNOWN
    quantity_evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("original_reference_evidence_ids", "original_ex_date_evidence_ids",
                     "original_payment_date_evidence_ids", "original_business_date_evidence_ids",
                     "original_value_date_evidence_ids", "original_booking_date_evidence_ids",
                     "quantity_evidence_ids"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        if isinstance(self.quantity, Decimal):
            object.__setattr__(self, "quantity", _decimal(self.quantity))
        for value_name, evidence_name in (
            ("original_reference", "original_reference_evidence_ids"),
            ("original_ex_date", "original_ex_date_evidence_ids"),
            ("original_payment_date", "original_payment_date_evidence_ids"),
            ("original_business_date", "original_business_date_evidence_ids"),
            ("original_value_date", "original_value_date_evidence_ids"),
            ("original_booking_date", "original_booking_date_evidence_ids"),
            ("quantity", "quantity_evidence_ids"),
        ):
            value = getattr(self, value_name)
            evidence = getattr(self, evidence_name)
            if value is MissingValue.UNKNOWN and evidence:
                raise ValueError(f"unknown {value_name} cannot reference evidence")
            if value is not MissingValue.UNKNOWN and not evidence:
                raise ValueError(f"{value_name} requires evidence")


class CorporateActionType(StrEnum):
    """Belegte Art einer geldlosen Kapitalmaßnahme mit Stückeinbuchung (Parserauftrag 4.54)."""

    STOCK_SPLIT = "STOCK_SPLIT"
    SPIN_OFF = "SPIN_OFF"
    # 4.59: Umtausch (z. B. nach Fusion) – je Beleg eine Seite: Eingang (neues Wertpapier, Quelle = altes) bzw.
    # Ausgang (altes Wertpapier, Ziel = neues). Die Seite steht im Vorzeichen der Stückbewegung.
    EXCHANGE = "EXCHANGE"


@dataclass(frozen=True, slots=True)
class CorporateActionDetails:
    """Belegangaben einer Kapitalmaßnahme (Parserauftrag 4.54).

    Verhältnis „ratio_held : ratio_received“ wie im Beleg: Für ``ratio_held`` Stück des Bestands (am ``record_date``,
    beim Spin-off im Quellwertpapier) werden ``ratio_received`` Stück eingebucht. Die eingebuchte Stückzahl steht in der
    Stückbewegung des Ereignisses; der Parser prüft sie nicht gegen einen Bestand, den er nicht kennt. Jede Angabe
    braucht eine eigene Fundstelle; nicht genannte Angaben bleiben unbekannt.
    """

    action_type: CorporateActionType
    action_type_evidence_ids: tuple[str, ...]
    ratio_held: Decimal | MissingValue = MissingValue.UNKNOWN
    ratio_received: Decimal | MissingValue = MissingValue.UNKNOWN
    ratio_evidence_ids: tuple[str, ...] = ()
    record_date: date | MissingValue = MissingValue.UNKNOWN
    record_date_evidence_ids: tuple[str, ...] = ()
    source_security_wkn: str | MissingValue = MissingValue.UNKNOWN
    source_security_isin: str | MissingValue = MissingValue.UNKNOWN
    source_security_evidence_ids: tuple[str, ...] = ()
    # 4.59: Zielwertpapier eines Umtausch-Ausgangs („… in die WKN XXXXXX umgetauscht“).
    target_security_wkn: str | MissingValue = MissingValue.UNKNOWN
    target_security_evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "action_type", CorporateActionType(self.action_type))
        for name in ("action_type_evidence_ids", "ratio_evidence_ids", "record_date_evidence_ids", "source_security_evidence_ids",
                     "target_security_evidence_ids"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        if not self.action_type_evidence_ids:
            raise ValueError("corporate action type requires evidence")
        ratio = (self.ratio_held, self.ratio_received)
        if any(value is MissingValue.UNKNOWN for value in ratio):
            if any(value is not MissingValue.UNKNOWN for value in ratio) or self.ratio_evidence_ids:
                raise ValueError("corporate action ratio is known completely with evidence or unknown")
        else:
            for name in ("ratio_held", "ratio_received"):
                value = _decimal(getattr(self, name))
                if value <= 0:
                    raise ValueError("corporate action ratio must be positive")
                object.__setattr__(self, name, value)
            if not self.ratio_evidence_ids:
                raise ValueError("corporate action ratio requires evidence")
        if self.record_date is not MissingValue.UNKNOWN and not isinstance(self.record_date, date):
            raise TypeError("record date must be a date or UNKNOWN")
        if (self.record_date is MissingValue.UNKNOWN) == bool(self.record_date_evidence_ids):
            raise ValueError("record date and its evidence are known together")
        source = (self.source_security_wkn, self.source_security_isin)
        for value in source:
            if value is not MissingValue.UNKNOWN and (not isinstance(value, str) or not value.strip()):
                raise ValueError("source security must be a non-empty string or UNKNOWN")
        if all(value is MissingValue.UNKNOWN for value in source) == bool(self.source_security_evidence_ids):
            raise ValueError("source security and its evidence are known together")
        if self.action_type is CorporateActionType.STOCK_SPLIT and any(value is not MissingValue.UNKNOWN for value in source):
            raise ValueError("a stock split keeps the security; no source security")
        target = self.target_security_wkn
        if target is not MissingValue.UNKNOWN and (not isinstance(target, str) or not target.strip()):
            raise ValueError("target security must be a non-empty string or UNKNOWN")
        if (target is MissingValue.UNKNOWN) == bool(self.target_security_evidence_ids):
            raise ValueError("target security and its evidence are known together")
        if self.action_type is not CorporateActionType.EXCHANGE and target is not MissingValue.UNKNOWN:
            raise ValueError("only an exchange names a target security")


class TransferDirection(StrEnum):
    """Belegte Richtung eines Depotübertrags aus Sicht des belegten Depots (Parserauftrag 4.24)."""

    INBOUND = "INBOUND"
    OUTBOUND = "OUTBOUND"


@dataclass(frozen=True, slots=True)
class SecurityTransferDetails:
    """Belegangaben eines Depotübertrags (Parserauftrag 4.24).

    Jede Angabe ist optional und braucht eine eigene Fundstelle. Eine nicht im Beleg genannte Gegenstelle bleibt
    unbekannt; Richtung, Quell- oder Zieldepot werden weder aus dem Vorzeichen noch aus Nachbartext geraten. Die
    Stückzahl ist vorzeichenlos. Ob ein einseitiger Übertrag gebucht wird, entscheidet der Verbraucher.
    """

    direction: TransferDirection | MissingValue = MissingValue.UNKNOWN
    direction_evidence_ids: tuple[str, ...] = ()
    source_depot_ref: str | MissingValue = MissingValue.UNKNOWN
    source_depot_ref_evidence_ids: tuple[str, ...] = ()
    target_depot_ref: str | MissingValue = MissingValue.UNKNOWN
    target_depot_ref_evidence_ids: tuple[str, ...] = ()
    security_isin: str | MissingValue = MissingValue.UNKNOWN
    security_isin_evidence_ids: tuple[str, ...] = ()
    quantity: Decimal | MissingValue = MissingValue.UNKNOWN
    quantity_evidence_ids: tuple[str, ...] = ()
    transfer_date: date | MissingValue = MissingValue.UNKNOWN
    transfer_date_evidence_ids: tuple[str, ...] = ()
    reference: str | MissingValue = MissingValue.UNKNOWN
    reference_evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.direction is not MissingValue.UNKNOWN:
            object.__setattr__(self, "direction", TransferDirection(self.direction))
        if isinstance(self.quantity, Decimal):
            object.__setattr__(self, "quantity", _decimal(self.quantity))
            if self.quantity <= 0:
                raise ValueError("transfer quantity is unsigned and positive; direction carries the sign")
        elif self.quantity is not MissingValue.UNKNOWN:
            raise TypeError("transfer quantity must be Decimal or UNKNOWN")
        if self.transfer_date is not MissingValue.UNKNOWN and not isinstance(self.transfer_date, date):
            raise TypeError("transfer date must be a date or UNKNOWN")
        for name in ("source_depot_ref", "target_depot_ref", "security_isin", "reference"):
            value = getattr(self, name)
            if value is not MissingValue.UNKNOWN and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"transfer {name} must be a non-empty string or UNKNOWN")
        for name in ("direction", "source_depot_ref", "target_depot_ref", "security_isin", "quantity",
                     "transfer_date", "reference"):
            evidence_name = f"{name}_evidence_ids"
            evidence = tuple(getattr(self, evidence_name))
            object.__setattr__(self, evidence_name, evidence)
            value = getattr(self, name)
            if value is MissingValue.UNKNOWN and evidence:
                raise ValueError(f"unknown transfer {name} cannot reference evidence")
            if value is not MissingValue.UNKNOWN and not evidence:
                raise ValueError(f"transfer {name} requires evidence")
        if (self.source_depot_ref is not MissingValue.UNKNOWN
                and self.source_depot_ref == self.target_depot_ref):
            raise ValueError("transfer source and target depot must differ")


@dataclass(frozen=True, slots=True)
class CostEvent:
    cost_event_id: str
    event_id: str
    kind: str
    amount: Decimal
    currency: str
    cash_movement_id: str | None = None
    informational: bool = False
    evidence_ids: tuple[str, ...] = ()
    information_type: CostInformationType = CostInformationType.NONE
    fee_ids: tuple[str, ...] = ()
    document_id: str = ""
    bank_id: str = ""
    depot_id: str | None = None
    account_id: str | None = None
    security_id: str | None = None
    transaction_id: str | None = None

    def __post_init__(self) -> None:
        if not self.cost_event_id or not self.event_id or not self.kind:
            raise ValueError("cost event identity, parent event and kind are required")
        object.__setattr__(self, "amount", _decimal(self.amount))
        object.__setattr__(self, "currency", _currency(self.currency))
        if self.amount < 0:
            raise ValueError("cost components are unsigned; cash direction belongs to CashMovement")
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        object.__setattr__(self, "fee_ids", tuple(self.fee_ids))
        if self.information_type != CostInformationType.NONE and not self.informational:
            raise ValueError("MiFID cost information must be informational")


@dataclass(frozen=True, slots=True)
class FinancialEvent:
    event_id: str
    document_id: str
    kind: str
    event_date: date | None = None
    cash_movements: tuple[CashMovement, ...] = ()
    security_movements: tuple[SecurityMovement, ...] = ()
    tax_events: tuple[TaxEvent, ...] = ()
    cost_events: tuple[CostEvent, ...] = ()
    reversal_of_event_id: str | None = None
    evidence_ids: tuple[str, ...] = ()
    fee_events: tuple[FeeEvent, ...] = ()
    trades: tuple[SecurityTrade, ...] = ()
    security_name: str | MissingValue = MissingValue.UNKNOWN
    security_wkn: str | MissingValue = MissingValue.UNKNOWN
    security_isin: str | MissingValue = MissingValue.UNKNOWN
    security_identity_evidence_ids: tuple[str, ...] = ()
    bank_reference: str | MissingValue = MissingValue.UNKNOWN
    bank_reference_status: str = "MISSING"
    bank_reference_evidence_ids: tuple[str, ...] = ()
    exchange_rates: tuple[ExchangeRate, ...] = ()
    counterparty: str | MissingValue = MissingValue.UNKNOWN
    counterparty_evidence_ids: tuple[str, ...] = ()
    purpose: str | MissingValue = MissingValue.UNKNOWN
    purpose_evidence_ids: tuple[str, ...] = ()
    event_date_type: str | MissingValue = MissingValue.UNKNOWN
    event_date_evidence_ids: tuple[str, ...] = ()
    reversal_details: ReversalDetails | None = None
    value_date: date | MissingValue = MissingValue.UNKNOWN
    value_date_evidence_ids: tuple[str, ...] = ()
    transfer_details: SecurityTransferDetails | None = None
    # 4.34: Referenz eines im Beleg ausdrücklich genannten Gegenvorgangs (z. B. Ausschüttung ↔ Wiederanlage).
    related_bank_reference: str | MissingValue = MissingValue.UNKNOWN
    related_bank_reference_evidence_ids: tuple[str, ...] = ()
    # 4.54: Split/Spin-off mit belegtem Verhältnis; die Einbuchung selbst ist die Stückbewegung.
    corporate_action_details: CorporateActionDetails | None = None
    # 4.70: Kürzel eines Werts ohne ISIN/WKN (z. B. Kryptowert „BTC“); Fundstelle in security_identity_evidence_ids.
    security_ticker: str | MissingValue = MissingValue.UNKNOWN
    # Schema 1.29.0: zweite Vorgangskennung des Belegs neben bank_reference (Baader: „Vorgangs-Nr.“, die auch im
    # Kontoauszug steht), roh wie gedruckt.
    order_reference: str | MissingValue = MissingValue.UNKNOWN
    order_reference_evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.event_id or not self.document_id or not self.kind:
            raise ValueError("event identity, document identity and kind are required")
        if self.security_ticker is not MissingValue.UNKNOWN:
            if not isinstance(self.security_ticker, str) or not re.fullmatch(r"[A-Z0-9]{2,12}", self.security_ticker):
                raise ValueError("security ticker must be 2-12 upper-case letters or digits")
            if not self.security_identity_evidence_ids:
                raise ValueError("security ticker requires security identity evidence")
        for name in ("cash_movements", "security_movements", "tax_events", "cost_events", "evidence_ids", "fee_events", "trades", "exchange_rates"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        object.__setattr__(self, "security_identity_evidence_ids", tuple(self.security_identity_evidence_ids))
        if self.bank_reference_status not in {"RECOGNIZED", "MISSING", "INVALID", "AMBIGUOUS"}:
            raise ValueError("invalid bank reference status")
        object.__setattr__(self, "bank_reference_evidence_ids", tuple(self.bank_reference_evidence_ids))
        object.__setattr__(self, "event_date_evidence_ids", tuple(self.event_date_evidence_ids))
        object.__setattr__(self, "value_date_evidence_ids", tuple(self.value_date_evidence_ids))
        if self.event_date_type is not MissingValue.UNKNOWN and self.event_date_type not in {"booking_date", "value_date"}:
            raise ValueError("event date type must be booking_date, value_date or UNKNOWN")
        if self.event_date is None and (self.event_date_type is not MissingValue.UNKNOWN or self.event_date_evidence_ids):
            raise ValueError("unknown event date cannot carry type or evidence")
        if self.value_date is MissingValue.UNKNOWN and self.value_date_evidence_ids:
            raise ValueError("unknown value date cannot carry evidence")
        if self.value_date is not MissingValue.UNKNOWN and not self.value_date_evidence_ids:
            raise ValueError("known value date requires evidence")
        for name in ("counterparty", "purpose", "related_bank_reference", "order_reference"):
            value = getattr(self, name)
            evidence_name = f"{name}_evidence_ids"
            evidence_ids = tuple(getattr(self, evidence_name))
            object.__setattr__(self, evidence_name, evidence_ids)
            if value is not MissingValue.UNKNOWN and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name} must be a non-empty raw string or UNKNOWN")
            if value is not MissingValue.UNKNOWN and not evidence_ids:
                raise ValueError(f"{name} requires evidence")
            if value is MissingValue.UNKNOWN and evidence_ids:
                raise ValueError(f"unknown {name} cannot reference evidence")
        children = (*self.cash_movements, *self.security_movements, *self.tax_events, *self.cost_events, *self.trades, *self.exchange_rates)
        if any(child.event_id != self.event_id for child in children):
            raise ValueError("all child records must reference their parent event")
        details = self.transfer_details
        if details is not None and details.direction is not MissingValue.UNKNOWN:
            sign = 1 if details.direction is TransferDirection.INBOUND else -1
            if any(movement.quantity * sign <= 0 for movement in self.security_movements):
                raise ValueError("security movement sign contradicts the evidenced transfer direction")
        if self.corporate_action_details is not None:
            # 4.59: ein Umtausch-Ausgang bucht die alten Stücke aus (negativ); sonst genau eine Einbuchung.
            exchange = self.corporate_action_details.action_type is CorporateActionType.EXCHANGE
            if (len(self.security_movements) != 1 or self.cash_movements
                    or self.security_movements[0].quantity == 0
                    or (self.security_movements[0].quantity < 0 and not exchange)):
                raise ValueError("a corporate action with details books exactly one security movement (positive unless an "
                                 "exchange outflow) and no cash")


@dataclass(frozen=True, slots=True)
class Position:
    security_id: str
    quantity: Decimal
    market_value: Decimal | None = None
    currency: str | None = None

    def __post_init__(self) -> None:
        if not self.security_id:
            raise ValueError("position security is required")
        object.__setattr__(self, "quantity", _decimal(self.quantity))
        if self.market_value is not None:
            object.__setattr__(self, "market_value", _decimal(self.market_value))
        if self.currency is not None:
            object.__setattr__(self, "currency", _currency(self.currency))


@dataclass(frozen=True, slots=True)
class PositionSnapshot:
    snapshot_id: str
    document_id: str
    account_ref: str
    as_of: date
    positions: tuple[Position, ...] = field(default_factory=tuple)
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.snapshot_id or not self.document_id or not self.account_ref:
            raise ValueError("snapshot identity, document and account are required")
        object.__setattr__(self, "positions", tuple(self.positions))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
