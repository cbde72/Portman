"""Depot master data, holdings snapshots and explicit account relationships."""

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from typing import Mapping
from enum import StrEnum

from .values import FieldValue, MissingValue


class DepotType(StrEnum):
    WERTPAPIER = "WERTPAPIER"


class SnapshotCompleteness(StrEnum):
    """Beansprucht der Beleg die vollständige Depotliste zum Stichtag? (Parserauftrag 4.25)

    Nur bei ``COMPLETE`` ist eine fehlende Position als Abwesenheit interpretierbar. Die Aussage braucht
    eine eigene Fundstelle (z. B. Gesamtsumme über alle Positionen); ohne Beleg bleibt sie unbekannt.
    """

    COMPLETE = "COMPLETE"
    INCOMPLETE = "INCOMPLETE"


@dataclass(frozen=True, slots=True)
class Depot:
    depot_id: str
    bank_name: FieldValue[str] = field(default_factory=FieldValue.unknown)
    depot_name: FieldValue[str] = field(default_factory=FieldValue.unknown)
    depot_number: FieldValue[str] = field(default_factory=FieldValue.unknown)
    holder_name: FieldValue[str] = field(default_factory=FieldValue.unknown)
    base_currency: FieldValue[str] = field(default_factory=FieldValue.unknown)
    attributes: Mapping[str, FieldValue[str]] = field(default_factory=dict)
    depot_type: FieldValue[DepotType] = field(default_factory=FieldValue.unknown)

    def __post_init__(self) -> None:
        if not self.depot_id:
            raise ValueError("depot identity is required")
        object.__setattr__(self, "attributes", MappingProxyType(dict(sorted(self.attributes.items()))))


@dataclass(frozen=True, slots=True)
class DepotPosition:
    position_id: str
    security_id: FieldValue[str]
    quantity: FieldValue[Decimal]
    security_name: FieldValue[str] = field(default_factory=FieldValue.unknown)
    market_value: FieldValue[Decimal] = field(default_factory=FieldValue.unknown)
    currency: FieldValue[str] = field(default_factory=FieldValue.unknown)
    price: FieldValue[Decimal] = field(default_factory=FieldValue.unknown)
    price_date: FieldValue[date] = field(default_factory=FieldValue.unknown)
    custody_type: FieldValue[str] = field(default_factory=FieldValue.unknown)
    purchase_value: FieldValue[Decimal] = field(default_factory=FieldValue.unknown)
    purchase_value_currency: FieldValue[str] = field(default_factory=FieldValue.unknown)
    gain_loss: FieldValue[Decimal] = field(default_factory=FieldValue.unknown)
    gain_loss_currency: FieldValue[str] = field(default_factory=FieldValue.unknown)
    accrued_interest: FieldValue[Decimal] = field(default_factory=FieldValue.unknown)
    accrued_interest_currency: FieldValue[str] = field(default_factory=FieldValue.unknown)
    market_value_currency: FieldValue[str] = field(default_factory=FieldValue.unknown)
    # 4.29: zusätzlich belegte WKN, wenn der Beleg neben der ISIN (security_id) auch die WKN nennt.
    security_wkn: FieldValue[str] = field(default_factory=FieldValue.unknown)
    # Separater Belegkurs je Stück, unabhängig vom aggregierten Einstandswert.
    entry_price: FieldValue[Decimal] = field(default_factory=FieldValue.unknown)
    entry_price_currency: FieldValue[str] = field(default_factory=FieldValue.unknown)
    price_currency: FieldValue[str] = field(default_factory=FieldValue.unknown)

    def __post_init__(self) -> None:
        if not self.position_id:
            raise ValueError("position identity is required")
        for item in (self.quantity, self.market_value, self.price, self.purchase_value, self.gain_loss, self.accrued_interest, self.entry_price):
            if not isinstance(item.value, (Decimal, MissingValue)):
                raise TypeError("known position amounts and quantities must use Decimal")
        for item in (self.currency, self.purchase_value_currency, self.gain_loss_currency,
                     self.accrued_interest_currency, self.market_value_currency, self.entry_price_currency,
                     self.price_currency):
            if not isinstance(item.value, (str, MissingValue)):
                raise TypeError("known position currencies must use strings")
        if isinstance(self.market_value_currency.value, MissingValue) and not isinstance(self.currency.value, MissingValue):
            object.__setattr__(self, "market_value_currency", self.currency)
        wkn = self.security_wkn.value
        if not isinstance(wkn, MissingValue):
            if not isinstance(wkn, str) or len(wkn) != 6 or not wkn.isalnum() or wkn.upper() != wkn:
                raise ValueError("security_wkn must be a six-character WKN")
            if not self.security_wkn.evidence_ids:
                raise ValueError("security_wkn requires evidence")
            security_id = self.security_id.value
            if isinstance(security_id, str) and len(security_id) == 6 and security_id != wkn:
                raise ValueError("security_wkn contradicts a WKN security_id")


@dataclass(frozen=True, slots=True)
class DepotSnapshot:
    snapshot_id: str
    depot_id: str
    as_of: FieldValue[date]
    positions: tuple[DepotPosition, ...] = ()
    total_value: FieldValue[Decimal] = field(default_factory=FieldValue.unknown)
    currency: FieldValue[str] = field(default_factory=FieldValue.unknown)
    completeness: FieldValue[SnapshotCompleteness] = field(default_factory=FieldValue.unknown)

    def __post_init__(self) -> None:
        if not self.snapshot_id or not self.depot_id:
            raise ValueError("snapshot and depot identities are required")
        if not isinstance(self.completeness.value, MissingValue):
            object.__setattr__(self, "completeness", replace(
                self.completeness, value=SnapshotCompleteness(self.completeness.value)))
            if not self.completeness.evidence_ids:
                raise ValueError("snapshot completeness requires evidence")
        object.__setattr__(self, "positions", tuple(self.positions))
        ids = [item.position_id for item in self.positions]
        if len(ids) != len(set(ids)):
            raise ValueError("position identities must be unique within a snapshot")
        if not isinstance(self.total_value.value, (Decimal, MissingValue)):
            raise TypeError("known snapshot totals must use Decimal")


@dataclass(frozen=True, slots=True)
class DepotAccountLink:
    link_id: str
    depot_id: str
    account_id: str
    role: FieldValue[str]
    valid_from: FieldValue[date] = field(default_factory=FieldValue.unknown)
    valid_until: FieldValue[date] = field(default_factory=FieldValue.unknown)
    is_default: FieldValue[bool] = field(default_factory=FieldValue.unknown)

    def __post_init__(self) -> None:
        if not self.link_id or not self.depot_id or not self.account_id:
            raise ValueError("link, depot and account identities are required")

    @property
    def relationship(self) -> FieldValue[str]:
        return self.role

    @property
    def valid_to(self) -> FieldValue[date]:
        return self.valid_until

