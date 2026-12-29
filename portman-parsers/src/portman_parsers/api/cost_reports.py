"""Ex-post-Kostenausweis bankneutral (Parserauftrag 4.68, Schema 1.24.0).

Der jährliche MiFID-II-Kostenausweis einer Bank (comdirect „Kosteninformation zum Wertpapiergeschäft – Jahresreport“,
ING „Kostenaufstellung“) belegt die im Berichtszeitraum angefallenen Kosten je Depot und je Wertpapier. Die Kosten sind
bereits in Kursen, Abrechnungen oder Entgelten enthalten: Ein Kostenausweis ist reine Information und erzeugt keine
Geld- oder Stückbewegung. Beträge sind positiv; nicht belegte Kostenarten fehlen in ``lines`` – nie 0.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from .values import MissingValue


class CostCategory(StrEnum):
    SERVICE = "SERVICE"                          # Dienstleistungskosten der Bank / Wertpapierdienstleistungskosten
    THIRD_PARTY_SERVICE = "THIRD_PARTY_SERVICE"  # Dienstleistungskosten fremd
    PRODUCT = "PRODUCT"                          # Produktkosten (comdirect: nach Zahlung von Dritten)
    FOREIGN_EXCHANGE = "FOREIGN_EXCHANGE"        # Fremdwährungskosten (laufend)
    ACCOUNT_FEES = "ACCOUNT_FEES"                # Depotentgelte / Pauschalentgelte / Vermögensverwaltungshonorare
    TOTAL = "TOTAL"                              # Gesamtkosten laut Beleg
    INDUCEMENT = "INDUCEMENT"                    # Zuwendungen Dritter an die Bank („davon“, nicht zusätzlich)
    REFUNDED = "REFUNDED"                        # davon erstattet („davon“, nicht zusätzlich)


def _amount(value):
    if not isinstance(value, Decimal):
        raise TypeError("Beträge des Kostenausweises müssen Decimal sein")
    if value < 0:
        raise ValueError("Beträge des Kostenausweises sind positiv")
    return value


@dataclass(frozen=True, slots=True)
class CostReportLine:
    category: CostCategory
    amount: Decimal
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "category", CostCategory(self.category))
        object.__setattr__(self, "amount", _amount(self.amount))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))


def _lines(lines) -> tuple[CostReportLine, ...]:
    lines = tuple(lines)
    if len({line.category for line in lines}) != len(lines):
        raise ValueError("jede Kostenart höchstens einmal je Ebene des Kostenausweises")
    return lines


@dataclass(frozen=True, slots=True)
class CostReportPosition:
    """Kosten eines Wertpapiers im Berichtszeitraum. Belegt ist mindestens Name, WKN oder ISIN; einzelne comdirect-Jahrgänge
    nennen nur die Kurzbezeichnung der Bank. Nicht belegte Kennungen bleiben unbekannt und werden nicht ergänzt."""

    position_id: str
    security_name: str | MissingValue = MissingValue.UNKNOWN
    security_wkn: str | MissingValue = MissingValue.UNKNOWN
    security_isin: str | MissingValue = MissingValue.UNKNOWN
    asset_class: str | MissingValue = MissingValue.UNKNOWN   # Wertpapierart laut Beleg (z. B. „Aktien“, „Rohstoffe“)
    lines: tuple[CostReportLine, ...] = ()
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.position_id:
            raise ValueError("Kostenposition braucht eine Kennung")
        if all(isinstance(value, MissingValue) or not value
               for value in (self.security_name, self.security_wkn, self.security_isin)):
            raise ValueError("Kostenposition braucht Name, WKN oder ISIN")
        object.__setattr__(self, "lines", _lines(self.lines))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))


@dataclass(frozen=True, slots=True)
class CostReport:
    report_id: str
    document_id: str
    bank_id: str
    period_start: date
    period_end: date
    depot_number: str | MissingValue = MissingValue.UNKNOWN
    customer_number: str | MissingValue = MissingValue.UNKNOWN
    currency: str = "EUR"
    average_invested: Decimal | MissingValue = MissingValue.UNKNOWN  # durchschnittl. Depotbestand bzw. investiertes Kapital
    totals: tuple[CostReportLine, ...] = ()
    positions: tuple[CostReportPosition, ...] = ()
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.report_id or not self.document_id or not self.bank_id:
            raise ValueError("Kostenausweis braucht Kennung, Beleg und Bank")
        if not isinstance(self.period_start, date) or not isinstance(self.period_end, date):
            raise TypeError("Berichtszeitraum des Kostenausweises muss aus Daten bestehen")
        if self.period_end < self.period_start:
            raise ValueError("Berichtszeitraum endet vor seinem Beginn")
        if not isinstance(self.average_invested, MissingValue):
            _amount(self.average_invested)
        object.__setattr__(self, "currency", self.currency.upper())
        object.__setattr__(self, "totals", _lines(self.totals))
        object.__setattr__(self, "positions", tuple(self.positions))
        if len({position.position_id for position in self.positions}) != len(self.positions):
            raise ValueError("Kostenpositionen brauchen eindeutige Kennungen")
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
