"""Parserauftrag 4.68: Ex-post-Kostenausweis (comdirect Jahresreport, ING Kostenaufstellung) – nur synthetische Werte."""

from datetime import date
from decimal import Decimal

import pytest

from portman_parsers.api import CostCategory, MissingValue, PdfDocument, PdfPage
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document

COMDIRECT_CURRENT = """Kosteninformation zum Wertpapiergeschäft
Jahresreport
Zeitraum: 01.01.2025 - 31.12.2025
Gesamtkosten im Detail und Auswirkung auf die Rendite
Auswirkung Rendite in %
Kosten in EUR
Summe Dienstleistungskosten der Bank
davon erhält die Bank als Zahlung von Dritten 1,50 EUR
-0,05 %
4,00
Summe Dienstleistungskosten fremd
0,00 %
0,00
Summe Produktkosten (nach Zahlung von Dritten)
-0,30 %
11,00
Gesamtkosten
-0,35 %
15,00
Wertentwicklung vor und nach Kosten
comdirect – eine Marke der Musterbank
Kundennummer:
111 2223334
Gesamtkosten auf Einzelproduktebene
Kosten in EUR
Wertpapierart: Aktien
MUSTER WELT ETF / A0MUST
12,50
Dienstleistungskosten der Bank
4,00
davon erhält die Bank als Zahlung von Dritten 1,50 EUR
Produktkosten (nach Zahlung von Dritten)
8,50
comdirect – eine Marke der Musterbank
Wertpapierart: Rohstoffe
MUSTER GOLD ETC / A0GOLD
2,50
Produktkosten (nach Zahlung von Dritten)
2,50
Depotentgelte / Pauschalentgelte / Vermögensverwaltungshonorare
0,00
Viele Grüße
"""

# Älterer Jahrgang: Beträge in derselben Zeile, Zuwendungen als „Von Dritten erhält die Bank …“, ohne WKN.
COMDIRECT_INLINE = """comdirect
Zeitraum: 01.01.2023 - 31.12.2023
Gesamtkosten im Detail und Auswirkung auf die Rendite Auswirkung Rendite in % Kosten in EUR
Summe Dienstleistungskosten der Bank
davon erhält die Bank als Zahlung von Dritten 0,00 EUR
davon erstattet 0,00 EUR
-0,10 % 2,00
Summe Dienstleistungskosten fremd 0,00 % 0,00
Summe Produktkosten (nach Zahlung von Dritten) -0,20 % 3,00
Gesamtkosten
Von Dritten erhält die Bank Zahlungen in Höhe von 0,40 EUR
-0,30 % 5,00
Wertentwicklung vor und nach Kosten
Kosteninformation zum Wertpapiergeschäft
Jahresreport
Gesamtkosten auf Einzelproduktebene Kosten in EUR
Wertpapierart: Aktien
MUSTER EUROPA ETF / 5,01
Dienstleistungskosten der Bank 2,00
Produktkosten (nach Zahlung von Dritten) 3,01
Von Dritten erhält die Bank Zahlungen in Höhe von 0,40 EUR
Kosteninformation zum Wertpapiergeschäft
Depotentgelte / Pauschalentgelte / Vermögensverwaltungshonorare 0,00
"""

ING_REPORT = """ING-DiBa AG
Information über die jährlichen Kosten Ihres Direkt-Depots für das Jahr 2025
Direkt-Depot Nr. 1234567890
Berichtszeitraum 01.01.2025 - 31.12.2025
Durchschnittlicher Depotbestand im Berichtszeitraum 10.000,00 EUR
Aggregierte Kostenübersicht im Berichtzeitraum
Wertpapierdienstleistungskosten 9,00 EUR 0,09%
Fremdwährungskosten - Laufend 0,10 EUR 0,00%
Produktkosten gem. Emittent 2,00 EUR 0,02%
Aggregierte Kosten gesamt 11,10 EUR 0,11%
Zusätzlich erhielten wir Zuwendungen 0,50 EUR 0,01%
Die Rendite Ihres Direkt-Depots verringerte sich aufgrund der angefallenen Kosten um 11,10 EUR.
Detaillierte Kostenübersicht im Berichtszeitraum auf Wertpapierebene
MUSTER AG NA O.N.
ISIN DE000MUSTER5 (WKN MUSTER)
Wertpapierdienstleistungskosten 4,00 EUR
Produktkosten 0,00 EUR
Gesamtkosten Gattung 4,00 EUR
Zusätzlich erhielten wir Zuwendungen 0,20 EUR
Die Rendite Ihres Wertpapiers verringerte sich aufgrund der angefallenen Kosten um 4,00 EUR.
Dies entspricht im Verhältnis zum durchschnittl. Bestand des gesamten Depots im Berichtszeitraum 0,04 %.
Depotinhaber: Erika Muster
Seite: 2 von 3
MUSTER WORLD ETF
ISIN IE00MUSTER01 (WKN A1MUST)
Wertpapierdienstleistungskosten 5,00 EUR
Fremdwährungskosten - Laufend 0,10 EUR
Produktkosten 2,00 EUR
Gesamtkosten Gattung 7,10 EUR
Zusätzlich erhielten wir Zuwendungen 0,30 EUR
Die Rendite Ihres Wertpapiers verringerte sich aufgrund der angefallenen Kosten um 7,10 EUR.
"""


def parse(text, identity, expected_handler):
    document = PdfDocument(identity, "d" * 64, (PdfPage(1, text, "test#p1", "pdf_text"),), identity + ".pdf")
    registry = default_registry()
    detection = registry.select(document)
    assert detection.handler_id == expected_handler
    return registry.parse(document, detection)


def amounts(lines):
    return {line.category: line.amount for line in lines}


def test_comdirect_annual_report_reads_overview_and_positions_without_cash_effect():
    result = parse(COMDIRECT_CURRENT, "cd-cost", "kostenreport_jahr")
    assert not result.events and not result.issues
    report = result.cost_reports[0]
    assert (report.bank_id, report.period_start, report.period_end) == ("comdirect", date(2025, 1, 1), date(2025, 12, 31))
    assert report.customer_number == "1112223334" and report.depot_number is MissingValue.UNKNOWN
    assert amounts(report.totals) == {
        CostCategory.SERVICE: Decimal("4.00"), CostCategory.THIRD_PARTY_SERVICE: Decimal("0.00"),
        CostCategory.PRODUCT: Decimal("11.00"), CostCategory.TOTAL: Decimal("15.00"),
        CostCategory.INDUCEMENT: Decimal("1.50"), CostCategory.ACCOUNT_FEES: Decimal("0.00")}
    first, second = report.positions
    assert (first.security_name, first.security_wkn, first.security_isin, first.asset_class) == (
        "MUSTER WELT ETF", "A0MUST", MissingValue.UNKNOWN, "Aktien")
    assert amounts(first.lines) == {CostCategory.TOTAL: Decimal("12.50"), CostCategory.SERVICE: Decimal("4.00"),
                                    CostCategory.INDUCEMENT: Decimal("1.50"), CostCategory.PRODUCT: Decimal("8.50")}
    assert second.asset_class == "Rohstoffe" and amounts(second.lines)[CostCategory.TOTAL] == Decimal("2.50")
    assert not [issue for issue in validate_parsed_document(result) if issue.severity != "INFO"]
    assert all(position.evidence_ids and all(line.evidence_ids for line in position.lines) for position in report.positions)


def test_comdirect_inline_layout_without_wkn_keeps_name_and_reports_rounding_difference():
    result = parse(COMDIRECT_INLINE, "cd-cost-inline", "kostenreport_jahr")
    report = result.cost_reports[0]
    assert amounts(report.totals)[CostCategory.TOTAL] == Decimal("5.00")
    assert amounts(report.totals)[CostCategory.INDUCEMENT] == Decimal("0.40")
    assert amounts(report.totals)[CostCategory.REFUNDED] == Decimal("0.00")
    (position,) = report.positions
    assert position.security_name == "MUSTER EUROPA ETF" and position.security_wkn is MissingValue.UNKNOWN
    assert amounts(position.lines)[CostCategory.INDUCEMENT] == Decimal("0.40")
    assert [issue.code for issue in result.issues] == ["COST_REPORT_POSITIONS_DIFFER"]


def test_comdirect_component_sum_mismatch_is_rejected():
    broken = COMDIRECT_CURRENT.replace("MUSTER WELT ETF / A0MUST\n12,50", "MUSTER WELT ETF / A0MUST\n12,60")
    with pytest.raises(ValueError, match="Summe der Kostenarten"):
        parse(broken, "cd-cost-broken", "kostenreport_jahr")


def test_comdirect_unknown_cost_line_is_rejected():
    broken = COMDIRECT_CURRENT.replace("Produktkosten (nach Zahlung von Dritten)\n8,50", "Ausgabekosten\n8,50")
    with pytest.raises(ValueError, match="unbekannte Kostenzeile"):
        parse(broken, "cd-cost-unknown", "kostenreport_jahr")


def test_ing_cost_statement_reads_depot_totals_and_positions():
    result = parse(ING_REPORT, "ing-cost", "kostenaufstellung")
    assert not result.events and not result.issues
    report = result.cost_reports[0]
    assert (report.bank_id, report.depot_number, report.average_invested) == ("ing", "1234567890", Decimal("10000.00"))
    assert amounts(report.totals) == {
        CostCategory.SERVICE: Decimal("9.00"), CostCategory.FOREIGN_EXCHANGE: Decimal("0.10"),
        CostCategory.PRODUCT: Decimal("2.00"), CostCategory.TOTAL: Decimal("11.10"), CostCategory.INDUCEMENT: Decimal("0.50")}
    first, second = report.positions
    assert (first.security_name, first.security_isin, first.security_wkn) == ("MUSTER AG NA O.N.", "DE000MUSTER5", "MUSTER")
    assert (second.security_name, second.security_isin) == ("MUSTER WORLD ETF", "IE00MUSTER01")
    assert amounts(second.lines) == {
        CostCategory.SERVICE: Decimal("5.00"), CostCategory.FOREIGN_EXCHANGE: Decimal("0.10"),
        CostCategory.PRODUCT: Decimal("2.00"), CostCategory.TOTAL: Decimal("7.10"), CostCategory.INDUCEMENT: Decimal("0.30")}
    assert not [issue for issue in validate_parsed_document(result) if issue.severity != "INFO"]


def test_ing_component_sum_mismatch_and_unknown_line_are_rejected():
    with pytest.raises(ValueError, match="Summe der Kostenarten"):
        parse(ING_REPORT.replace("Gesamtkosten Gattung 7,10 EUR", "Gesamtkosten Gattung 7,20 EUR"), "ing-bad", "kostenaufstellung")
    with pytest.raises(ValueError, match="unbekannte Kostenzeile"):
        parse(ING_REPORT.replace("Fremdwährungskosten - Laufend 0,10 EUR\nProduktkosten 2,00",
                                 "Fremdwährungskosten - Einmalig 0,10 EUR\nProduktkosten 2,00"), "ing-unknown", "kostenaufstellung")


def test_position_requires_some_identity():
    from portman_parsers.api import CostReportPosition
    with pytest.raises(ValueError):
        CostReportPosition("p1")
