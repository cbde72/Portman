"""comdirect C1 (11. Dezember 2026): Steuerübersicht des Finanzreports als Jahresstand laut Bank. Synthetische Werte."""
from datetime import date
from decimal import Decimal

from portman_parsers.api import LossOffsetPot, LossOffsetSource, MissingValue, PdfDocument, PdfPage
from portman_parsers.plugins import ComdirectFinanzreportPlugin
from portman_parsers.validation import validate_parsed_document

OVERVIEW = """Steuerübersicht1
Steuerliche Daten EUR
Gewinne/Verluste Aktien (Saldo) -12,50
Verlustverrechnungstopf Aktien 12,50
Gewinne/Verluste Sonstige (Saldo) 345,67
Verlustverrechnungstopf Sonstige 0,00
Eingereichter Freibetrag 1.000,00
In Anspruch genommener Freibetrag 345,67
Verbleibender Freibetrag 654,33
Anrechenbare ausländische Quellensteuer 1,23
Abgeführte Kapitalertragsteuer 0,00
Abgeführter Solidaritätszuschlag 0,00
Abgeführte Kirchensteuer 0,00
Angerechnete ausländische Quellensteuer 4,56
1 Dieses ist keine Steuerbescheinigung.
"""


def parse_report(overview=OVERVIEW):
    text = """comdirect
Finanzreport Nr. 9 per 30.09.2025
Girokonto DE89 3704 0044 0532 0130 00
Alter Saldo 01.09.2025 1.000,00
Neuer Saldo 30.09.2025 1.000,00"""
    source = PdfDocument("synthetic-report-c1", "a" * 64, (PdfPage(1, text), PdfPage(2, overview)))
    plugin = ComdirectFinanzreportPlugin()
    return plugin.parse(source, plugin.detect(source)[0])


def test_tax_overview_is_bank_state_at_report_date_c1():
    result = parse_report()
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]
    statement, = result.loss_offsets
    assert (statement.bank_id, statement.source, statement.tax_year, statement.as_of) == (
        "comdirect", LossOffsetSource.TAX_NOTICE_STATE, 2025, date(2025, 9, 30))
    pots = {state.pot: (state.before, state.after) for state in statement.pots}
    assert pots[LossOffsetPot.EXEMPTION_REMAINING] == (Decimal("1000.00"), Decimal("654.33"))
    assert pots[LossOffsetPot.STOCK_BALANCE] == (MissingValue.UNKNOWN, Decimal("-12.50"))
    assert pots[LossOffsetPot.STOCK_LOSSES][1] == Decimal("12.50")
    assert pots[LossOffsetPot.FOREIGN_TAX][1] == Decimal("1.23")
    assert pots[LossOffsetPot.CREDITED_FOREIGN_TAX][1] == Decimal("4.56")
    assert {tax.kind: tax.after for tax in statement.taxes} == {
        "CAPITAL_GAINS_TAX": Decimal("0.00"), "SOLIDARITY_SURCHARGE": Decimal("0.00"), "CHURCH_TAX": Decimal("0.00")}
    evidence = {item.evidence_id: item for item in result.evidence}
    assert all(evidence[eid].page_number == 2 for eid in statement.evidence_ids)


def test_inconsistent_exemption_rows_give_no_exemption_state_c1():
    result = parse_report(OVERVIEW.replace("Verbleibender Freibetrag 654,33", "Verbleibender Freibetrag 600,00"))
    statement, = result.loss_offsets
    assert LossOffsetPot.EXEMPTION_REMAINING not in {state.pot for state in statement.pots}
    assert "COMDIRECT_STEUERUEBERSICHT_FREIBETRAG" in {issue.code for issue in result.issues}


def test_report_without_tax_overview_has_no_state_c1():
    assert parse_report("Zinsübersicht\nGirokonto\n").loss_offsets == ()


COLUMNS = """Steuerübersicht1
Steuerliche Daten EUR
Gewinne/Verluste aus Aktien (Verrechnungssaldo)
Gewinne/Verluste Sonstige (Verrechnungssaldo)
Eingereichter Freibetrag
In Anspruch genommener Freibetrag
Verbleibender Freibetrag
Abgeführte Kapitalertragsteuer
+0,00
+12,34
801,00
12,34
788,66
0,00
1 Dies ist keine Steuerbescheinigung.
"""

ALTERNATING = """Steuerübersicht
1
Steuerliche Daten
EUR
Gewinne/Verluste Sonstige (Saldo)1
345,67
Eingereichter Freibetrag
1.000,00
In Anspruch genommener Freibetrag
345,67
Verbleibender Freibetrag
654,33
Abgeführte Kirchensteuer 0,00
1 Dieses ist keine Steuerbescheinigung.
"""


def test_column_layout_pairs_labels_and_amounts_in_order_c1_followup():
    statement, = parse_report(COLUMNS).loss_offsets
    pots = {state.pot: (state.before, state.after) for state in statement.pots}
    assert pots[LossOffsetPot.EXEMPTION_REMAINING] == (Decimal("801.00"), Decimal("788.66"))
    assert pots[LossOffsetPot.OTHER_BALANCE][1] == Decimal("12.34")
    assert pots[LossOffsetPot.STOCK_BALANCE][1] == Decimal("0.00")


def test_alternating_layout_with_footnote_marker_c1_followup():
    statement, = parse_report(ALTERNATING).loss_offsets
    pots = {state.pot: (state.before, state.after) for state in statement.pots}
    assert pots[LossOffsetPot.EXEMPTION_REMAINING] == (Decimal("1000.00"), Decimal("654.33"))
    assert pots[LossOffsetPot.OTHER_BALANCE][1] == Decimal("345.67")
    assert {tax.kind: tax.after for tax in statement.taxes} == {"CHURCH_TAX": Decimal("0.00")}


def test_column_layout_with_missing_amount_gives_nothing_c1_followup():
    """Eine Bezeichnung mehr als Beträge: Zuordnung unklar → kein Stand, nie verschoben zugeordnet."""
    assert parse_report(COLUMNS.replace("0,00\n1 Dies", "1 Dies")).loss_offsets == ()
