"""Jahressummen der Kapitalerträge laut Bank (Parserauftrag B6, Schema 1.27.0; Kundennummer Schema 1.28.0).

Eine Erträgnisaufstellung bzw. ein Summennachweis nennt je Steuerjahr die von der Bank ermittelten Summen (Kapitalerträge
nach Verlustverrechnung, Bemessungsgrundlage, einbehaltene Steuern, angerechnete Quellensteuer …). Das sind Jahreswerte
der Bank: Sie werden nie zu Einzelbelegen addiert, sondern nur angezeigt und mit der Summe der Einzelbelege verglichen.
Nur gedruckte Zeilen werden geliefert; eine fehlende Zeile bleibt unbekannt (nie 0).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .values import MissingValue

# Feste Schlüssel; die Bezeichnung laut Beleg bleibt zusätzlich als Rohtext erhalten.
ANNUAL_TAX_KEYS = frozenset({
    "positive_current_income",          # positive laufende Erträge (§ 20 Abs. 1 EStG)
    "stock_gains",                      # Aktien-Veräußerungsgewinne
    "stock_losses",                     # Aktien-Veräußerungsverluste (mit Vorzeichen laut Beleg)
    "stock_loss_pot_increase",          # Erhöhung Aktien-Verlustverrechnungstopf
    "stock_loss_pot_used",              # Inanspruchnahme Aktien-Verlustverrechnungstopf
    "income_after_loss_offset",         # Höhe der Kapitalerträge nach Verlustverrechnung (Anlage KAP Zeile 7)
    "stock_gains_reported",             # Aktien-Veräußerungsgewinne (Anlage KAP Zeile 8)
    "basis_reduction_foreign_tax",      # Reduzierung der Bemessungsgrundlage wegen Quellensteueranrechnung
    "capital_gains_tax_basis",          # Bemessungsgrundlage zur Kapitalertragsteuer
    "capital_gains_tax",                # Kapitalertragsteuer
    "solidarity_surcharge",             # Solidaritätszuschlag
    "church_tax",                       # Kirchensteuer
    "foreign_tax_withheld",             # Quellensteuer-Abzug
    "creditable_foreign_tax_arisen",    # in Einzelerträgen entstandene anrechenbare Quellensteuer
    "credited_foreign_tax",             # angerechnete Quellensteuer (Anlage KAP Zeile 40)
    "foreign_tax_pot_increase",         # Erhöhung Quellensteuertopf
    "foreign_tax_pot_used",             # Inanspruchnahme Quellensteuertopf
    "exemption_used",                   # in Anspruch genommener Sparer-Pauschbetrag
})


@dataclass(frozen=True, slots=True)
class AnnualTaxValue:
    key: str
    amount: Decimal
    label: str
    form_line: int | MissingValue = MissingValue.UNKNOWN
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.key not in ANNUAL_TAX_KEYS:
            raise ValueError(f"unbekannter Schlüssel der Jahressumme: {self.key}")
        if not isinstance(self.amount, Decimal):
            raise TypeError("Jahressumme muss Decimal sein")
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))


@dataclass(frozen=True, slots=True)
class AnnualTaxStatement:
    statement_id: str
    document_id: str
    bank_id: str
    tax_year: int
    period_start: date
    period_end: date
    values: tuple[AnnualTaxValue, ...] = ()
    depot_number: str | MissingValue = MissingValue.UNKNOWN
    currency: str = "EUR"
    evidence_ids: tuple[str, ...] = ()
    # Schema 1.28.0 (Baader-Steuerbescheinigung): Kunden-/Stammnummer laut Beleg, wenn die Bescheinigung für alle Konten
    # und Depots eines Kunden gilt und keine Depotnummer nennt. Keine Ableitung einer Depotnummer im Parser.
    customer_number: str | MissingValue = MissingValue.UNKNOWN

    def __post_init__(self) -> None:
        if not self.statement_id or not self.document_id or not self.bank_id:
            raise ValueError("Jahressummen brauchen Kennung, Beleg und Bank")
        if self.period_start > self.period_end:
            raise ValueError("Zeitraum der Jahressummen ist ungültig")
        object.__setattr__(self, "values", tuple(self.values))
        if len({value.key for value in self.values}) != len(self.values):
            raise ValueError("jeder Schlüssel höchstens einmal je Jahressumme")
        object.__setattr__(self, "currency", self.currency.upper())
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
