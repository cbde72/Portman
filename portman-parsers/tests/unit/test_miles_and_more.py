"""Miles & More Kreditkarten-Umsatzabrechnung (Parser 0.68.0): synthetische Belege, keine echten Daten.

Die Kartennummer ist die öffentlich bekannte Mastercard-Testnummer; Namen, Händler und Beträge sind erfunden.
"""

from datetime import date
from decimal import Decimal

from portman_parsers.api import (
    AccountType, CashMovementType, FeeEffect, MissingValue, PdfDocument, PdfPage,
)
from portman_parsers.plugins import MilesAndMorePlugin
from portman_parsers.registry.registry import default_registry

CARD = "5555 5555 5555 4444"
TABLE_HEAD = """Betrag in
EURKursBetrag Währung
Angabe des Unternehmens/Verwendungszweck
Datum
Buchung
Beleg-
datum
"""


def _head(page, pages, card=CARD, day="03. März 2026"):
    return (f"AbrechnungsdatumMiles & More ServicekartennummerFilial-/KundennummerKreditkartennummerSeite\n"
            f"{day}111111111111111222/3333333{card}{page}/{pages}\nCC00000000 CCMM 20260304 00000000\n")


ADDRESS = """Deutsche Bank AG
Credit Card Service
Frau
Erika Musterfrau
Musterweg 1
12345 Musterstadt
Miles & More Gold Credit Card (Kreditkarte)
Umsatzabrechnung
"""

PAGE_1 = TABLE_HEAD + """+100,00Saldoübertrag Vormonat03.02.2026
-50,00MUSTERMARKT 0001, Musterstadt, DEU09.02.2026 07.02.2026
+25Meilen
-20,221,17705-23,80USDBEISPIEL *ABO DIENST, SAN
FRANCISCO, CA
27.02.202626.02.2026
-0,39AUSLANDSEINSATZENTGELT
+10Meilen
-15,60H MUSTER
MUSTERHAUSEN, MUSTERHAUSEN, NW
28.02.202627.02.2026
+7Meilen
""" + ADDRESS + _head(1, 2) + """Kartenausgebende Bank: Deutsche Bank AG
"""

PAGE_2 = TABLE_HEAD + """+30,00 REISEBUERO BEISPIEL, Musterstadt, DNK 01.03.2026 28.02.2026
+200,00ÜBERWEISUNG02.03.202601.03.2026
+0,02ZINSGUTSCHRIFT03.03.202602.03.2026
-0,01KAPITALERTRAGSTEUER03.03.202602.03.2026
+11,50GUTSCHRIFT KARTENPREIS03.03.2026 03.03.2026
-11,50MONATLICHER KARTENPREIS03.03.2026 03.03.2026
+243,80Saldo
Ihr ausgewiesenes Guthaben wird mit den nächsten Zahlungsforderungen verrechnet.
Der monatliche Verfügungsrahmen Ihrer Miles & More Gold Credit Card (Kreditkarte) beträgt 5.000 EUR.
Informationen zu Ihrem Miles & More Programm
""" + _head(2, 2)

DEBIT_PAGE = TABLE_HEAD + """-40,00MUSTERMARKT 0001, Musterstadt, DEU09.04.2026 08.04.2026
+20Meilen
-11,50MONATLICHER KARTENPREIS03.05.2026 03.05.2026
-51,50Saldo
Der ausgewiesene Belastungsbetrag wird zu dem mit Ihnen vereinbarten Zahlungstermin folgendem Konto belastet:
IBAN DE00 0000 0000 0000 0000 00
""" + ADDRESS + _head(1, 1, day="03. Mai 2026")


def _document(*pages):
    return PdfDocument("mm-doc", "hash", tuple(PdfPage(no, text) for no, text in enumerate(pages, 1)), "mm.pdf")


def _parse(*pages):
    document = _document(*pages)
    plugin = MilesAndMorePlugin()
    detection, = plugin.detect(document)
    return plugin.parse(document, detection)


def _codes(result):
    return [issue.code for issue in result.issues]


def test_registry_selects_miles_and_more_statement_only():
    registry = default_registry()
    detection = registry.select(_document(PAGE_1, PAGE_2))
    assert (detection.plugin_id, detection.handler_id) == ("miles-and-more.kreditkarte", "umsatzabrechnung")
    assert registry.handler_status("miles-and-more.kreditkarte", "umsatzabrechnung") == "IMPLEMENTED"
    other = _document(PAGE_1.replace("Miles & More Gold Credit Card", "Andere Karte"),
                      PAGE_2.replace("Miles & More Gold Credit Card", "Andere Karte"))
    assert MilesAndMorePlugin().detect(other) == ()


def test_card_account_is_masked_credit_card_with_balances_and_settlement():
    result = _parse(PAGE_1, PAGE_2)
    assert _codes(result) == []
    account, = result.accounts
    assert account.account_type.value == AccountType.CREDIT_CARD
    assert account.account_number.value == "XXXX XXXX XXXX 4444"
    assert account.account_name.value == "Miles & More Gold Credit Card"
    assert account.bank_name.value == "Deutsche Bank AG"
    assert account.currency.value == "EUR"
    assert account.iban.value is MissingValue.UNKNOWN
    assert account.attributes["statement_date"].value == date(2026, 3, 3)
    assert account.attributes["monthly_limit"].value == Decimal("5000.00")
    assert account.attributes["settlement_amount"].value == Decimal("243.80")
    assert account.attributes["settlement_kind"].value == "CARRIED_FORWARD"
    opening, closing = result.account_balances
    assert (opening.as_of.value, opening.amount.value) == (date(2026, 2, 3), Decimal("100.00"))
    assert (closing.as_of.value, closing.amount.value) == (date(2026, 3, 3), Decimal("243.80"))
    section, = result.account_sections
    assert section.card_last_four.value == "4444"
    # Die vollständige Kartennummer verlässt den Parser nirgends, auch nicht in Fundstellen.
    assert "5555 5555 5555 4444" not in repr(result) and "5555555555554444" not in repr(result)
    assert "111111111111111" not in repr(result)


def test_bookings_carry_booking_date_amount_and_foreign_currency():
    result = _parse(PAGE_1, PAGE_2)
    rows = [(event.kind, event.event_date, tuple(m.amount for m in event.cash_movements),
             event.cash_movements[0].movement_type, event.purpose) for event in result.events]
    assert rows == [
        ("CASH_BOOKING", date(2026, 2, 9), (Decimal("-50.00"),), CashMovementType.CARD_PAYMENT,
         "MUSTERMARKT 0001, Musterstadt, DEU"),
        ("CASH_BOOKING", date(2026, 2, 27), (Decimal("-20.22"), Decimal("-0.39")), CashMovementType.CARD_PAYMENT,
         "BEISPIEL *ABO DIENST, SAN FRANCISCO, CA"),
        ("CASH_BOOKING", date(2026, 2, 28), (Decimal("-15.60"),), CashMovementType.CARD_PAYMENT,
         "H MUSTER MUSTERHAUSEN, MUSTERHAUSEN, NW"),
        ("CASH_BOOKING", date(2026, 3, 1), (Decimal("30.00"),), CashMovementType.CARD_PAYMENT,
         "REISEBUERO BEISPIEL, Musterstadt, DNK"),
        ("TRANSFER", date(2026, 3, 2), (Decimal("200.00"),), CashMovementType.TRANSFER, "ÜBERWEISUNG"),
        ("INTEREST_CREDIT", date(2026, 3, 3), (Decimal("0.02"),), CashMovementType.INTEREST_CREDIT, "ZINSGUTSCHRIFT"),
        ("TAX_DEBIT", date(2026, 3, 3), (Decimal("-0.01"),), CashMovementType.TAX_DEBIT, "KAPITALERTRAGSTEUER"),
        ("FEE_REFUND", date(2026, 3, 3), (Decimal("11.50"),), CashMovementType.FEE_REFUND, "GUTSCHRIFT KARTENPREIS"),
        ("FEE_DEBIT", date(2026, 3, 3), (Decimal("-11.50"),), CashMovementType.FEE_DEBIT, "MONATLICHER KARTENPREIS"),
    ]
    first = result.events[0].cash_movements[0]
    assert first.booking_date == date(2026, 2, 9) and first.booking_date_evidence_ids
    # Der Beleg druckt Buchungs- und Belegdatum, aber keine Wertstellung.
    assert first.value_date is MissingValue.UNKNOWN
    fx_event = result.events[1]
    purchase, fee = fx_event.cash_movements
    assert (purchase.original_amount, purchase.original_currency) == (Decimal("-23.80"), "USD")
    rate, = fx_event.exchange_rates
    assert (rate.rate, rate.base_currency, rate.quote_currency) == (Decimal("1.17705"), "EUR", "USD")
    # Das Auslandseinsatzentgelt hat kein eigenes Datum; es gehört zum Fremdwährungsumsatz darüber.
    assert fee.movement_type == CashMovementType.FEE_DEBIT and fee.booking_date is MissingValue.UNKNOWN
    fee_event, = fx_event.fee_events
    assert (fee_event.amount, fee_event.effect, fee_event.subcategory) == (
        Decimal("0.39"), FeeEffect.ACTUAL_BOOKED, "foreign_transaction_fee")
    tax, = result.events[6].tax_events
    assert tax.cash_movement_id == result.events[6].cash_movements[0].movement_id
    assert (tax.kind, tax.components[0].kind) == ("CAPITAL_GAINS_TAX", "CAPITAL_GAINS_TAX")


def test_debit_balance_without_carry_forward_is_settled_from_reference_account():
    result = _parse(DEBIT_PAGE)
    assert _codes(result) == []
    closing, = result.account_balances
    assert closing.amount.value == Decimal("-51.50") and closing.as_of.value == date(2026, 5, 3)
    account, = result.accounts
    assert account.attributes["settlement_amount"].value == Decimal("51.50")
    assert account.attributes["settlement_kind"].value == "REFERENCE_ACCOUNT_DEBIT"
    assert "DE00 0000" not in repr(result)


def test_balance_mismatch_is_reported():
    result = _parse(PAGE_1, PAGE_2.replace("+243,80Saldo", "+243,90Saldo"))
    assert _codes(result) == ["BALANCE_MISMATCH"]


def test_foreign_currency_mismatch_is_reported():
    result = _parse(PAGE_1.replace("-20,221,17705", "-21,221,17705"), PAGE_2.replace("+243,80Saldo", "+242,80Saldo"))
    assert _codes(result) == ["MILESMORE_FX_MISMATCH"]


def test_invalid_card_number_leaves_card_account_unknown():
    bad = "5555 5555 5555 4445"
    result = _parse(PAGE_1.replace(CARD, bad), PAGE_2.replace(CARD, bad))
    assert _codes(result) == ["MILESMORE_CARD_NUMBER_UNRECOGNIZED"]
    account, = result.accounts
    assert account.account_number.value is MissingValue.UNKNOWN
    assert result.account_sections[0].card_last_four.value is MissingValue.UNKNOWN


def test_fee_without_foreign_currency_booking_keeps_date_unknown():
    page = PAGE_1.replace("-50,00MUSTERMARKT 0001, Musterstadt, DEU09.02.2026 07.02.2026",
                          "-50,00AUSLANDSEINSATZENTGELT")
    result = _parse(page, PAGE_2)
    assert _codes(result) == ["MILESMORE_BOOKING_DATE_MISSING"]
    undated = result.events[0]
    assert undated.event_date is None and undated.cash_movements[0].amount == Decimal("-50.00")


# 0.71.0: Umsatzabrechnung der Deutschen Kreditbank AG (Lufthansa Card).
DKB_HEAD = """Die Lufthansa Miles & More Credit Card ist ein Kooperationsprodukt der Deutsche Kreditbank AG und der Deutsche Lufthansa AG.
Umsatzabrechnung
Erika Musterfrau
Einzahl.-Konto: Bankleitzahl 000 000 00
IBAN: DE00 0000 0000 0000 0000 00
Seite: {page} / 2
Lufthansa Card: 555555 xxxxxx 4444
IBAN: DE00000000000000000000Abrechnungs-Nr.: 12345678 vom 28.04.2015
Verfügungsrahmen: 5.000 EUR (inkl. Zusatz)
Pos. Kauf-Datum Umsatzbeschreibung Währung Netto Brutto EUR
Buch.Datum Kurs(zum Euro)
"""
DKB_PAGE_1 = DKB_HEAD.format(page=1) + """1 31.03.15 Saldovortrag EUR 1.000,00 H 1.000,00 H
2 01.04.15 Ihre Einzahlung vom 01.04.2015 EUR 200,00 H 200,00 H
3 29.04.15 Guthabenzinsen EUR 0,50 H 0,50 H
4 29.04.15 Kapitalertragsteuer EUR 0,12 S 0,12 S
5 29.03.15 Musterversand SE EUR 100,00 S 100,00 Sa
30.03.15 Internet
6 14.04.15 Musterversand SE EUR 40,00 H 40,00 Ha
15.04.15 Internet
---------------------------------------------
Zwischensumme Seite 1: EUR 1.140,38 H 1.140,38 H
"""
DKB_PAGE_2 = DKB_HEAD.format(page=2) + """Übertrag aller Positionen bis Seite 1: EUR 1.140,38 H 1.140,38 H
7 16.04.15 Jahresgebühr Miles & More Credit Card EUR 100,00 S 100,00 S
17.04.15 05/2015-04/2016
8 20.04.15 Rechnungsnummer 1 Kundennummer 2 EUR 300,00 S 300,00 Sa
21.04.15 Beispielreisen UG
De00000000000000000000
9 20.04.15 Entgelt Ueberweisung EUR 10,00 S 10,00 S
21.04.15 Beispielreisen UG
---------------------------------------------
Gesamtsumme Abrechnung EUR 730,38 H 730,38 H
Abrechnungsbetrag EUR 730,38 H
=============================================
Diese Abrechnung enthält alle Umsätze im Abrechnungszeitraum vom 29.03.2015 bis 28.04.2015.
"""


def test_dkb_statement_books_every_numbered_row():
    registry = default_registry()
    detection = registry.select(_document(DKB_PAGE_1, DKB_PAGE_2))
    assert (detection.plugin_id, detection.handler_id) == ("miles-and-more.kreditkarte", "umsatzabrechnung")
    result = _parse(DKB_PAGE_1, DKB_PAGE_2)
    assert _codes(result) == []
    assert [(event.kind, event.event_date, event.cash_movements[0].amount, event.purpose) for event in result.events] == [
        ("TRANSFER", date(2015, 4, 1), Decimal("200.00"), "Ihre Einzahlung vom 01.04.2015"),
        ("INTEREST_CREDIT", date(2015, 4, 29), Decimal("0.50"), "Guthabenzinsen"),
        ("TAX_DEBIT", date(2015, 4, 29), Decimal("-0.12"), "Kapitalertragsteuer"),
        ("CASH_BOOKING", date(2015, 3, 30), Decimal("-100.00"), "Musterversand SE Internet"),
        ("CASH_BOOKING", date(2015, 4, 15), Decimal("40.00"), "Musterversand SE Internet"),
        ("FEE_DEBIT", date(2015, 4, 17), Decimal("-100.00"), "Jahresgebühr Miles & More Credit Card 05/2015-04/2016"),
        ("CASH_BOOKING", date(2015, 4, 21), Decimal("-300.00"),
         "Rechnungsnummer 1 Kundennummer 2 Beispielreisen UG De00000000000000000000"),
        ("FEE_DEBIT", date(2015, 4, 21), Decimal("-10.00"), "Entgelt Ueberweisung Beispielreisen UG"),
    ]
    account, = result.accounts
    assert account.account_type.value == AccountType.CREDIT_CARD
    assert (account.bank_name.value, account.account_number.value) == ("Deutsche Kreditbank AG", "XXXX XXXX XXXX 4444")
    assert account.attributes["monthly_limit"].value == Decimal("5000.00")
    assert account.attributes["settlement_amount"].value == Decimal("730.38")
    # Vortrag gilt ab Beginn des Zeitraums, der Endsaldo enthält die Zinsen des Folgetags.
    assert [(item.as_of.value, item.amount.value) for item in result.account_balances] == [
        (date(2015, 3, 29), Decimal("1000.00")), (date(2015, 4, 29), Decimal("730.38"))]
    assert result.account_sections[0].card_last_four.value == "4444"
    assert "DE00 0000" not in repr(result) and "555555" not in repr(result)


def test_dkb_statement_without_carry_forward_starts_at_zero():
    page = DKB_PAGE_1.replace("1 31.03.15 Saldovortrag EUR 1.000,00 H 1.000,00 H",
                              "1 31.03.15 Ihre Einzahlung vom 31.03.2015 EUR 1.000,00 H 1.000,00 H")
    result = _parse(page, DKB_PAGE_2)
    assert _codes(result) == [] and len(result.events) == 9
    closing, = result.account_balances
    assert closing.amount.value == Decimal("730.38")


def test_dkb_statement_reports_unread_row_and_wrong_total():
    unread = DKB_PAGE_1.replace("5 29.03.15 Musterversand SE EUR 100,00 S 100,00 Sa", "5 29.03.15 Musterversand SE 100,00")
    assert _codes(_parse(unread, DKB_PAGE_2)) == ["BALANCE_MISMATCH", "MILESMORE_POSITIONS_INCOMPLETE"]
    total = DKB_PAGE_2.replace("Gesamtsumme Abrechnung EUR 730,38 H 730,38 H", "Gesamtsumme Abrechnung EUR 730,40 H 730,40 H")
    assert _codes(_parse(DKB_PAGE_1, total)) == ["BALANCE_MISMATCH", "BALANCE_MISMATCH"]


def test_dkb_foreign_currency_row_books_gross_amount_and_warns():
    page = DKB_PAGE_1.replace("5 29.03.15 Musterversand SE EUR 100,00 S 100,00 Sa", "5 29.03.15 Musterversand SE USD 110,00 S 100,00 Sa")
    result = _parse(page, DKB_PAGE_2)
    assert _codes(result) == ["MILESMORE_NET_GROSS_DIFFERENCE"]
    assert result.events[3].cash_movements[0].amount == Decimal("-100.00")


def test_dkb_contradictory_cards_leave_account_unknown():
    result = _parse(DKB_PAGE_1, DKB_PAGE_2.replace("xxxxxx 4444", "xxxxxx 5555"))
    assert _codes(result) == ["MILESMORE_CARD_NUMBER_UNRECOGNIZED"]
    assert result.accounts[0].account_number.value is MissingValue.UNKNOWN
