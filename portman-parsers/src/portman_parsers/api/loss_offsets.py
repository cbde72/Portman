"""Verlustverrechnung bankneutral (Parserauftrag 4.55, Schema 1.22.0).

Eine Verlustverrechnung bzw. Steuerausgleichsrechnung belegt die Stände der Verrechnungstöpfe und die Kapitalertrag-
steuern vor und nach einem Verrechnungslauf der Bank sowie die daraus folgende Erstattung oder Nachbelastung.
Gleiches Schema für alle Banken: ING (Verlustverrechnung), Baader (Steuerausgleichsrechnung) und comdirect (Jahresstand
der Steuermitteilung). Nicht belegte Werte bleiben ``MissingValue.UNKNOWN`` – nie 0.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from .values import MissingValue


class LossOffsetPot(StrEnum):
    """Verrechnungstopf; Beträge positiv, die Art sagt, ob Verlust, Gewinn oder Saldo gemeint ist."""

    STOCK_LOSSES = "STOCK_LOSSES"            # nicht verrechnete Verluste Aktien (Aktienverlusttopf)
    STOCK_GAINS = "STOCK_GAINS"              # nicht verrechnete Gewinne Aktien
    OTHER_LOSSES = "OTHER_LOSSES"            # nicht verrechnete Verluste allgemein (allgemeiner Verlusttopf)
    OTHER_GAINS = "OTHER_GAINS"              # nicht verrechnete Gewinne/Erträge allgemein
    STOCK_BALANCE = "STOCK_BALANCE"          # Saldo Aktientopf laut Bank (comdirect-Jahresstand, mit Vorzeichen)
    OTHER_BALANCE = "OTHER_BALANCE"          # Saldo allgemeiner Topf laut Bank (comdirect-Jahresstand, mit Vorzeichen)
    FOREIGN_TAX = "FOREIGN_TAX"              # nicht verrechnete bzw. anrechenbare ausländische Quellensteuer
    NEGATIVE_FOREIGN_TAX = "NEGATIVE_FOREIGN_TAX"  # nachbelastete negative ausländische Quellensteuer
    EXEMPTION_REMAINING = "EXEMPTION_REMAINING"    # nicht verbrauchter Sparer-Pauschbetrag / verfügbarer Freistellungsauftrag
    CREDITED_FOREIGN_TAX = "CREDITED_FOREIGN_TAX"  # bereits angerechnete ausländische Quellensteuer (kumuliert)


class LossOffsetSource(StrEnum):
    LOSS_OFFSET = "LOSS_OFFSET"              # Verlustverrechnung (ING)
    TAX_ADJUSTMENT = "TAX_ADJUSTMENT"        # Steuerausgleichsrechnung (Baader)
    TAX_NOTICE_STATE = "TAX_NOTICE_STATE"    # Jahresstand einer Steuermitteilung (comdirect)


def _amount(value):
    if isinstance(value, MissingValue):
        return value
    if not isinstance(value, Decimal):
        raise TypeError("Beträge der Verlustverrechnung müssen Decimal oder unbekannt sein")
    return value


@dataclass(frozen=True, slots=True)
class LossOffsetPotState:
    pot: LossOffsetPot
    before: Decimal | MissingValue = MissingValue.UNKNOWN
    after: Decimal | MissingValue = MissingValue.UNKNOWN
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "pot", LossOffsetPot(self.pot))
        object.__setattr__(self, "before", _amount(self.before))
        object.__setattr__(self, "after", _amount(self.after))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))


@dataclass(frozen=True, slots=True)
class LossOffsetTax:
    """Steuerart je Inhaber: vorher (bisher einbehalten), nachher (Steuerschuld nach dem Lauf), Erstattung (+) bzw.
    Nachbelastung (−). ``holder`` 1, 2 … laut Beleg; 0 = ohne Aufteilung nach Inhabern."""

    kind: str  # CAPITAL_GAINS_TAX, SOLIDARITY_SURCHARGE, CHURCH_TAX
    holder: int = 0
    share: Decimal | MissingValue = MissingValue.UNKNOWN
    before: Decimal | MissingValue = MissingValue.UNKNOWN
    after: Decimal | MissingValue = MissingValue.UNKNOWN
    refund: Decimal | MissingValue = MissingValue.UNKNOWN
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in {"CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE", "CHURCH_TAX"}:
            raise ValueError("unbekannte Steuerart der Verlustverrechnung")
        if self.holder < 0:
            raise ValueError("Inhaber muss 0 (ohne Aufteilung) oder positiv sein")
        for name in ("share", "before", "after", "refund"):
            object.__setattr__(self, name, _amount(getattr(self, name)))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))


@dataclass(frozen=True, slots=True)
class LossOffsetStatement:
    statement_id: str
    document_id: str
    bank_id: str
    source: LossOffsetSource
    tax_year: int
    as_of: date
    value_date: date | MissingValue = MissingValue.UNKNOWN
    reference: str | MissingValue = MissingValue.UNKNOWN          # Topfnummer, Vorgangs- oder Referenznummer
    account_iban: str | MissingValue = MissingValue.UNKNOWN       # Gegenkonto der Erstattung
    account_number: str | MissingValue = MissingValue.UNKNOWN
    depot_number: str | MissingValue = MissingValue.UNKNOWN
    pots: tuple[LossOffsetPotState, ...] = ()
    taxes: tuple[LossOffsetTax, ...] = ()
    refund_total: Decimal | MissingValue = MissingValue.UNKNOWN   # + Erstattung, − Nachbelastung
    currency: str = "EUR"
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.statement_id or not self.document_id or not self.bank_id:
            raise ValueError("Verlustverrechnung braucht Kennung, Beleg und Bank")
        object.__setattr__(self, "source", LossOffsetSource(self.source))
        if not isinstance(self.as_of, date):
            raise TypeError("Stichtag der Verlustverrechnung muss ein Datum sein")
        object.__setattr__(self, "pots", tuple(self.pots))
        object.__setattr__(self, "taxes", tuple(self.taxes))
        if len({state.pot for state in self.pots}) != len(self.pots):
            raise ValueError("jeder Verrechnungstopf höchstens einmal je Verlustverrechnung")
        if len({(tax.kind, tax.holder) for tax in self.taxes}) != len(self.taxes):
            raise ValueError("jede Steuerart höchstens einmal je Inhaber")
        object.__setattr__(self, "refund_total", _amount(self.refund_total))
        object.__setattr__(self, "currency", self.currency.upper())
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
