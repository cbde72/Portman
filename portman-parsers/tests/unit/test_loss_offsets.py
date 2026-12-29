"""Parserauftrag 4.55: Verlustverrechnung bankneutral (ING, Baader, comdirect). Synthetische Belege."""
from decimal import Decimal

import pytest

from portman_parsers.api import LossOffsetPot, MissingValue, PdfDocument, PdfPage
from portman_parsers.plugins import BaaderPlugin
from portman_parsers.registry.registry import default_registry
from portman_parsers.validation import validate_parsed_document

ING = """ING-DiBa AG
Verrechnungstopfnr. 1234567890
Verrechnungstopfnr. Zusatz 20001
Verrechnungstopfjahr 2025
Verlustverrechnung / nachträgliche Verlustverrechnung
Verlustverrechnung vom: 22.10.2025 / 1
Gegenkonto DE00 1234 5678 9012 3456 78
Valuta 22.10.2025
Vor Verlustverrechnung:
Nicht verrechnete Verluste Aktien 100,00
Nicht verrechnete Gewinne Aktien 400,00
Nicht verrechnete Verluste Allgemein 0,00
Nicht verrechnete Gewinne Allgemein 0,00
Nicht verrechnete ausländische Quellensteuer 0,00
nachbelastete negative ausl. Quellensteuer 0,00
Nicht verbrauchter Sparer-Pauschbetrag 0,00
1. Verrechnung von allgemeinen Erträgen
4. Ermittlung Steuererstattung/-belastung
Bisher einbehaltene Steuern
Anteil 50,000%
KapSt Person 1 50,00
SolZ Person 1 2,75
KiSt Person 1 0,00
Anteil 50,000%
KapSt Person 2 50,00
SolZ Person 2 2,75
KiSt Person 2 0,00
Errechnete Steuerschuld aus Verlustverrechnung
Anteil 50,000%
KapSt Person 1 37,50
SolZ Person 1 2,06
KiSt Person 1 0,00
Anteil 50,000%
KapSt Person 2 37,50
SolZ Person 2 2,06
KiSt Person 2 0,00
Erstattung/Belastung (-) von Steuern
Anteil 50,000%
KapSt Person 1 12,50
SolZ Person 1 0,69
KiSt Person 1 0,00
Anteil 50,000%
KapSt Person 2 12,50
SolZ Person 2 0,69
KiSt Person 2 0,00
Erstattung/Belastung(-) 26,38
Den Steuerausgleich buchen wir mit Valuta 22.10.2025 auf
Nach Verlustverrechnung:
Nicht verrechnete Verluste Aktien 0,00
Nicht verrechnete Gewinne Aktien 300,00
Nicht verrechnete Verluste Allgemein 0,00
Nicht verrechnete Gewinne Allgemein 0,00
Nicht verrechnete ausländische Quellensteuer 0,00
nachbelastete negative ausl. Quellensteuer 0,00
Nicht verbrauchter Sparer-Pauschbetrag 0,00
Verrechnungstopfnr. 1234567890
"""

BAADER = """Baader Bank AG
Stamm-Nr.: 1234567 Portfolio: 1
Vorgangs-Nr.: 87000001
Referenz-Nr.: 880000001
01.11.2025
Steuerausgleichsrechnung
Rückerstattung bereits gezahlter:
Kapitalertragsteuer Aktiengewinne
EUR
15,14
Solidaritätszuschlag Aktiengewinne
EUR
0,83
15,97
EUR
Erstattung
Den Betrag in Höhe von 15,97 EUR erstatten wir dem Konto 1234567005.
Verrechnungstöpfe
Saldo nachher
Anpassung
Saldo vorher
Aktienverlusttopf (AVT)
60,54
60,54
-
0,00
EUR
Bezahlte Kapitalertragsteuer
Saldo vorher
Anpassung
Saldo nachher
Kapitalertragsteuer Aktiengewinne
139,79
15,14
-
124,65
EUR
"""


def parse(text, identity):
    source = PdfDocument(identity, "e" * 64, (PdfPage(1, text),), identity + ".pdf")
    registry = default_registry()
    detection = registry.select(source)
    result = registry.parse(source, detection)
    assert [issue.code for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"] == []
    return detection, result


def test_ing_loss_offset_reads_pots_taxes_per_holder_and_refund_4_55():
    detection, result = parse(ING, "ing-verlust")
    statement, = result.loss_offsets
    assert (detection.handler_id, statement.bank_id, statement.tax_year, statement.as_of.isoformat()) == (
        "steuerverrechnung", "ing", 2025, "2025-10-22")
    assert statement.refund_total == Decimal("26.38") and statement.account_iban == "DE00123456789012345678"
    pots = {state.pot: (state.before, state.after) for state in statement.pots}
    assert pots[LossOffsetPot.STOCK_LOSSES] == (Decimal("100.00"), Decimal("0.00"))
    assert pots[LossOffsetPot.STOCK_GAINS] == (Decimal("400.00"), Decimal("300.00"))
    taxes = {(tax.kind, tax.holder): (tax.share, tax.before, tax.after, tax.refund) for tax in statement.taxes}
    assert taxes[("CAPITAL_GAINS_TAX", 2)] == (Decimal("0.5"), Decimal("50.00"), Decimal("37.50"), Decimal("12.50"))
    assert len(statement.taxes) == 6 and result.events == ()


def test_ing_loss_offset_with_inconsistent_refund_is_rejected_4_55():
    broken = ING.replace("Erstattung/Belastung(-) 26,38", "Erstattung/Belastung(-) 26,39")
    with pytest.raises(ValueError, match="Summe der Erstattungen"):
        parse(broken, "ing-verlust-falsch")


def test_baader_tax_adjustment_reads_pots_paid_tax_and_refund_4_55():
    detection, result = parse(BAADER, "baader-ausgleich")
    statement, = result.loss_offsets
    assert (detection.handler_id, statement.tax_year, statement.refund_total, statement.account_number) == (
        "steuerausgleich", 2025, Decimal("15.97"), "1234567005")
    assert [(state.pot, state.before, state.after) for state in statement.pots] == [
        (LossOffsetPot.STOCK_LOSSES, Decimal("60.54"), Decimal("0.00"))]
    taxes = {tax.kind: (tax.before, tax.after, tax.refund) for tax in statement.taxes}
    assert taxes["CAPITAL_GAINS_TAX"] == (Decimal("139.79"), Decimal("124.65"), Decimal("15.14"))
    assert taxes["SOLIDARITY_SURCHARGE"] == (MissingValue.UNKNOWN, MissingValue.UNKNOWN, Decimal("0.83"))


def test_baader_tax_adjustment_charge_and_wrong_table_4_55():
    charge = (BAADER.replace("Rückerstattung bereits gezahlter:", "Nachbelastung von:").replace("\nErstattung\n", "\nNachbelastung\n")
              .replace("Den Betrag in Höhe von 15,97 EUR erstatten", "Den Betrag in Höhe von 15,97- EUR belasten")
              .replace("139,79\n15,14\n-\n124,65", "124,65\n15,14\n139,79")
              .replace("60,54\n60,54\n-\n0,00", "0,00\n60,54\n60,54"))
    _detection, result = parse(charge, "baader-nachbelastung")
    statement, = result.loss_offsets
    assert statement.refund_total == Decimal("-15.97")
    broken = BAADER.replace("139,79\n15,14\n-\n124,65", "139,79\n15,14\n-\n124,64")
    source = PdfDocument("kaputt", "f" * 64, (PdfPage(1, broken),), "kaputt.pdf")
    with pytest.raises(ValueError):
        BaaderPlugin().parse(source, BaaderPlugin().detect(source)[0])
