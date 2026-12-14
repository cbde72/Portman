from datetime import date
from decimal import Decimal

from portman_parsers.api import AccountType, PdfDocument, PdfPage, to_json_compatible
from portman_parsers.plugins import PbbDirektPlugin


STATEMENT = """pbb direkt
Kontoauszug: 001/2024 Seite 1 von 2
Kontonummer: 1234567890 dazugeh. IBAN: DE89370400440532013000
Kontenart : Festgeldkonto
Kontowährung: EUR
Alter Saldo vom 31.12.2023 in EUR 10.000,00+
Buchungsdatum Betrag in EUR
keine Umsätze
Neuer Saldo 31.12.2024 Nr. 001/2024 Währung EUR 10.000,00+
"""


def parse(text):
    plugin = PbbDirektPlugin()
    document = PdfDocument("pbb-test", "pbb-hash", (PdfPage(1, text, "synthetic#1"),), "pbb.pdf")
    detection = plugin.detect(document)[0]
    return plugin.parse(document, detection)


def test_no_movement_festgeld_statement_keeps_account_and_both_balances():
    result = parse(STATEMENT)
    assert result.accounts[0].account_type.value == AccountType.FESTGELD
    assert result.accounts[0].iban.value == "DE89370400440532013000"
    assert [balance.amount.value for balance in result.account_balances] == [Decimal("10000"), Decimal("10000")]
    assert [balance.as_of.value for balance in result.account_balances] == [date(2023, 12, 31), date(2024, 12, 31)]
    assert result.events == ()
    assert result.issues == ()


def test_no_movement_statement_with_changed_balance_is_an_error():
    result = parse(STATEMENT.replace("10.000,00+\n", "9.000,00+\n", 1))
    assert [issue.code for issue in result.issues] == ["BALANCE_MISMATCH"]


def test_statement_with_unrecognized_movements_is_held_instead_of_partially_booked():
    result = parse(STATEMENT.replace("keine Umsätze", "01.03.2024 Überweisung 100,00"))
    assert [issue.code for issue in result.issues] == ["PBB_BOOKINGS_UNRECOGNIZED"]
    assert result.events == ()


def test_annual_tax_certificate_has_tax_year_income_and_exemption_evidence():
    result = parse("""pbb direkt
Garching, 21.02.2025
STEUERBESCHEINIGUNG 2024
werden für das Kalenderjahr 2024 folgende Angaben bescheinigt:
Höhe der Kapitalerträge 68,55 EUR
Höhe des in Anspruch genommenen Sparer-Pauschbetrages 68,55 EUR
Kapitalertragsteuer 0,00 EUR
Solidaritätszuschlag 0,00 EUR
""")
    event = result.events[0]
    tax = event.tax_events[0]
    assert event.kind == "TAX_INFORMATION"
    assert tax.tax_year == 2024
    assert tax.taxable_amount == Decimal("68.55")
    assert tax.exemption_order_used == Decimal("68.55")
    assert {component.kind for component in tax.components} == {"CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE"}
    assert tax.exemption_order_used_evidence_ids
    assert to_json_compatible(result)


def test_tax_report_rows_are_information_without_cash_movements():
    result = parse("""pbb direkt
STEUERREPORT 01.10.2024 - 31.12.2024
01.07.24 SSALDO 0.00 0.00
31.12.24 STOPT 123456 -68.55 A EUR 1.000000 -68.55
31.12.24 ESALDO -68.55 0.00
""")
    assert len(result.events) == 3
    assert all(event.kind == "TAX_INFORMATION" and not event.cash_movements for event in result.events)
    assert all(event.tax_events[0].tax_year == 2024 for event in result.events)


def test_tax_optimization_refund_is_tax_information_not_an_extra_cash_booking():
    result = parse("""pbb direkt
Garching, 31.12.2024
Steueroptimierung zum Jahresende 2024
Erstattung in Höhe von 68,55 EUR
Kapitalertragsteuer 64,27 EUR
Solidaritätszuschlag 3,53 EUR
Kirchensteuer 0,75 EUR
Transaktions-Nr. 123456
""")
    event = result.events[0]
    assert event.kind == "TAX_INFORMATION"
    assert not event.cash_movements
    assert {component.kind for component in event.tax_events[0].components} == {
        "CAPITAL_GAINS_TAX_REFUND", "SOLIDARITY_SURCHARGE_REFUND", "CHURCH_TAX_REFUND"}
    assert event.bank_reference == "123456"
    assert not result.issues


def test_deposit_protection_document_is_retained_as_information():
    result = parse("pbb direkt\nInformationsbogen für den Einleger\nEinlagensicherungsgesetz")
    assert result.attributes["information_type"] == "deposit_protection"
    assert result.events == ()
    assert result.evidence


FESTGELD_STATEMENT = """pbb direkt
Kontoauszug Nr: 001/2023 Seite 1 von 2
Kontonummer : 1234567890 dazugehörige IBAN: DE89 3704 0044 0532 0130 00
Kontenart : Festgeldkonto
Kontowährung: EUR
Alter Saldo vom 11.12.2023 in EUR 0,00+
Buchungs- Valuta Buchungstext Betrag
datum in EUR
12.12. 12.12. Anlage Festgeld zu 4.250 % vom 5.000,00+
12.12.2023 bis 12.12.2033
12.12. 12.12. Anlage Festgeld zu 4.250 % vom 5.000,00+
12.12.2023 bis 12.12.2033
Neuer Saldo 31.12.2023 Nr. 001/2023 Währung EUR 10.000,00+
Der ausgewiesene Kontosaldo kann durch abweichende Wertstellung (Valuta) vom
wertmäßigen Kontostand abweichen.
"""


def test_full_iban_label_and_multiline_festgeld_purpose_4_77():
    result = parse(FESTGELD_STATEMENT)
    assert result.issues == ()
    assert result.accounts[0].iban.value == "DE89370400440532013000"
    assert [(event.cash_movements[0].booking_date, event.cash_movements[0].amount, event.purpose) for event in result.events] == [
        (date(2023, 12, 12), Decimal("5000.00"), "Anlage Festgeld zu 4.250 % vom 12.12.2023 bis 12.12.2033"),
    ] * 2
    assert result.events[0].event_id != result.events[1].event_id
    excerpts = {item.evidence_id: item.excerpt for item in result.evidence}
    assert "12.12.2023 bis 12.12.2033" in excerpts[result.events[0].evidence_ids[0]]
    # Der Fußtext nach dem neuen Saldo gehört nicht zur letzten Buchung.
    assert "Kontosaldo" not in result.events[1].purpose


def test_transfer_continuation_gives_counterparty_and_keeps_iban_out_of_purpose_4_77():
    text = (FESTGELD_STATEMENT.replace("Festgeldkonto", "Tagesgeldkonto")
            .replace("Alter Saldo vom 11.12.2023 in EUR 0,00+", "Alter Saldo vom 31.12.2024 in EUR 18,20+")
            .replace("Neuer Saldo 31.12.2023 Nr. 001/2023 Währung EUR 10.000,00+",
                     "Neuer Saldo 31.03.2025 Nr. 001/2025 Währung EUR 0,00+"))
    head, rows = text.split("datum in EUR\n")
    rows = rows[rows.index("Neuer Saldo"):]
    text = (head + "datum in EUR\n02.01. 02.01. Überweisung -18,20-\nINGDDEFFXXX\nDE02 1203 0000 0000 2020 51\n"
            "Erika Musterfrau\n04.01. 02.01. Zinsabschluss 01.10.2024 - 31.12.2024 0,00+\n" + rows)
    result = parse(text)
    assert result.issues == ()
    transfer, interest = result.events
    assert (transfer.kind, transfer.cash_movements[0].amount, transfer.counterparty, transfer.purpose) == (
        "TRANSFER", Decimal("-18.20"), "Erika Musterfrau", "Überweisung")
    excerpts = {item.evidence_id: item.excerpt for item in result.evidence}
    assert "DE02 1203 0000 0000 2020 51" in excerpts[transfer.evidence_ids[0]]
    assert interest.purpose == "Zinsabschluss 01.10.2024 - 31.12.2024"


def _certificate_pages():
    first = """pbb direkt
Garching, 20.02.2025
STEUERBESCHEINIGUNG 2024 Seite 1 von 2
Kunde: 1234567890
werden für das Kalenderjahr 2024 folgende Angaben bescheinigt:
Höhe der Kapitalerträge 120,00 EUR
-Zeile 7 Anlage KAP-
nach Berücksichtigung der teilweisen Steuerfreistellung
"""
    second = """STEUERBESCHEINIGUNG 2024 Seite 2 von 2
Kunde: 1234567890
Höhe des in Anspruch genommenen Sparer-Pauschbetrages 100,00 EUR
-Zeile 16 oder 17 Anlage KAP-
Kapitalertragsteuer 5,00 EUR
-Zeile 37 Anlage KAP-
Solidaritätszuschlag 0,27 EUR
-Zeile 38 Anlage KAP-
"""
    return first, second


def test_annual_tax_certificate_gives_annual_values_over_both_pages_pbb_anbindung():
    """pbb-Anbindung (0.67.0): Jahressummen laut Bank je „Bezeichnung Betrag EUR / -Zeile n Anlage KAP-“, mit Kundennummer."""
    first, second = _certificate_pages()
    plugin = PbbDirektPlugin()
    document = PdfDocument("pbb-cert", "pbb-hash", (PdfPage(1, first, "s#1"), PdfPage(2, second, "s#2")), "pbb.pdf")
    result = plugin.parse(document, plugin.detect(document)[0])
    statement, = result.annual_tax_statements
    assert (statement.bank_id, statement.tax_year, statement.customer_number) == ("pbb-direkt", 2024, "1234567890")
    assert {value.key: (value.amount, value.form_line) for value in statement.values} == {
        "income_after_loss_offset": (Decimal("120.00"), 7), "exemption_used": (Decimal("100.00"), 16),
        "capital_gains_tax": (Decimal("5.00"), 37), "solidarity_surcharge": (Decimal("0.27"), 38)}
    excerpts = {item.evidence_id: (item.page_number, item.excerpt) for item in result.evidence}
    tax_value = next(value for value in statement.values if value.key == "capital_gains_tax")
    assert excerpts[tax_value.evidence_ids[0]][0] == 2


def test_form_line_of_a_foreign_label_is_not_taken_pbb_anbindung():
    """Steht zwischen Betrag und Formularzeile eine weitere Betragszeile, bleibt der Wert unbekannt (nie geraten)."""
    first, second = _certificate_pages()
    second = second.replace("Kapitalertragsteuer 5,00 EUR\n", "Kapitalertragsteuer 5,00 EUR\nHöhe des Verlustes 1,00 EUR\n")
    plugin = PbbDirektPlugin()
    document = PdfDocument("pbb-cert", "pbb-hash", (PdfPage(1, first, "s#1"), PdfPage(2, second, "s#2")), "pbb.pdf")
    statement, = plugin.parse(document, plugin.detect(document)[0]).annual_tax_statements
    assert "capital_gains_tax" not in {value.key for value in statement.values}
