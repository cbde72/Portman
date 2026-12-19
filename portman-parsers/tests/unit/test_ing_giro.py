"""4.30: ING-Girokontoauszug – synthetische Fälle, keine echten Kontodaten."""
from datetime import date
from decimal import Decimal

import pytest

from portman_parsers.api import CashMovementType, CashStatus, MissingValue, PdfDocument, PdfPage
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document

PAGE_1 = """Girokonto Nummer 1234567890
Kontoauszug Juni 2026
Buchung Buchung / Verwendungszweck Betrag (EUR)
Valuta
01.06.2026 Wertpapierkauf -50,00
03.06.2026 WP-ABRECHNUNG 0400000000001 Kauf ISIN DE000BASF111
BASF SE NA O.N.
05.06.2026 Lastschrift Muster Stadtwerke -37,00
05.06.2026 ABSCHLAG JUNI 2026, 7010400200000 37,00
Mandat: M-0001
Referenz: R-0001
10.06.2026 Zins/Dividende WP 3,98
08.06.2026 Zins/Dividende ISIN US0378331005 MUSTER INC
Datum 30.06.2026
Auszugsnummer 6
Eingeräumte Kontoüberziehung 1.000,00 Euro
Alter Saldo 1.000,00 Euro
Neuer Saldo 866,98 Euro
IBAN DE00 1234 5678 9012 3456 78
BIC INGDDEFFXXX
Seite 1 von 2
ING-DiBa AG · Musterzeile
"""

PAGE_2 = """Buchung Buchung / Verwendungszweck Betrag (EUR)
Valuta
20.06.2026 Lastschrift Bargeldauszahlung VISA Card -50,001
19.06.2026 MUSTERBANK
NR XXXX 0000 MUSTER DE BARGELD 19.06 50.00
1Bitte beachten Sie: Der angegebene alte und neue Saldo berücksichtigt nicht die Wertstellung.
Girokonto Nummer 1234567890
Kontoauszug Juni 2026
Datum 30.06.2026
Seite 2 von 2
"""


def parse(pages):
    document = PdfDocument("ing-giro", "c" * 64, tuple(PdfPage(i + 1, text) for i, text in enumerate(pages)), "ing-giro.pdf")
    registry = default_registry()
    detections = registry.select(document)
    result = registry.parse(document, detections)
    validate_parsed_document(result)
    return detections, result


def test_statement_is_detected_and_reconciled_with_actual_bookings():
    detection, result = parse((PAGE_1, PAGE_2))
    assert (detection.plugin_id, detection.handler_id) == ("user.ing-wertpapiere", "girokontoauszug")
    assert result.issues == ()
    assert [e.cash_movements[0].amount for e in result.events] == [Decimal("-50.00"), Decimal("-37.00"), Decimal("3.98"), Decimal("-50.00")]
    assert all(e.kind == "CASH_BOOKING" and e.cash_movements[0].status == CashStatus.ACTUAL for e in result.events)
    account = result.accounts[0]
    assert (account.iban.value, account.account_number.value) == ("DE00123456789012345678", "1234567890")
    balances = {b.balance_type.value: b for b in result.account_balances}
    assert balances["opening"].amount.value == Decimal("1000.00")
    assert isinstance(balances["opening"].as_of.value, MissingValue)
    assert (balances["closing"].amount.value, balances["closing"].as_of.value) == (Decimal("866.98"), date(2026, 6, 30))
    assert len(result.account_sections) == 1


def test_valuta_line_ending_in_amount_is_not_a_second_booking():
    _detection, result = parse((PAGE_1, PAGE_2))
    debit = result.events[1]
    assert (debit.event_date, debit.value_date) == (date(2026, 6, 5), date(2026, 6, 5))
    assert "ABSCHLAG JUNI 2026" in debit.purpose and "Mandat: M-0001" in debit.purpose
    assert debit.cash_movements[0].movement_type == CashMovementType.DIRECT_DEBIT
    assert debit.bank_reference_status == "MISSING"


def test_security_booking_carries_settlement_reference_isin_and_dates():
    _detection, result = parse((PAGE_1, PAGE_2))
    buy, dividend = result.events[0], result.events[2]
    assert buy.cash_movements[0].movement_type == CashMovementType.SECURITY_BUY
    assert (buy.bank_reference, buy.bank_reference_status, buy.security_isin) == ("0400000000001", "RECOGNIZED", "DE000BASF111")
    assert (buy.event_date, buy.value_date) == (date(2026, 6, 1), date(2026, 6, 3))
    assert dividend.cash_movements[0].movement_type == CashMovementType.DIVIDEND_CREDIT
    assert dividend.security_isin == "US0378331005"


def test_footnote_digit_is_only_split_when_the_footnote_is_explained():
    _detection, result = parse((PAGE_1, PAGE_2))
    assert result.events[3].cash_movements[0].amount == Decimal("-50.00")
    unexplained = PAGE_2.replace("1Bitte beachten Sie", "Bitte beachten Sie")
    with pytest.raises(ValueError, match="Zusatzziffer"):
        parse((PAGE_1, unexplained))


def test_balance_mismatch_and_unrecognized_date_line_are_reported():
    _detection, result = parse((PAGE_1.replace("Neuer Saldo 866,98", "Neuer Saldo 900,00"), PAGE_2))
    assert [i.code for i in result.issues] == ["BALANCE_MISMATCH"]
    broken = PAGE_2.replace("Seite 2 von 2", "21.06.2026 Gutschrift ohne Betrag\nSeite 2 von 2")
    _detection, result = parse((PAGE_1, broken))
    assert "ING_BUCHUNGSZEILE_UNERKANNT" in [i.code for i in result.issues]


def test_trade_documents_are_not_detected_as_statement():
    text = "ING-DiBa\nWertpapierabrechnung Kauf\nDirekt-Depot Nr.: 1234567890\nEndbetrag zu Ihren Lasten EUR 10,00\n"
    document = PdfDocument("ing-kauf", "d" * 64, (PdfPage(1, text),), "ing-kauf.pdf")
    assert default_registry().select(document).handler_id == "kauf"


def test_booking_evidence_is_the_whole_booking_block():
    _detection, result = parse((PAGE_1, PAGE_2))
    excerpts = {item.evidence_id: (item.field, item.excerpt) for item in result.evidence}
    dividend = result.events[2]
    booking = [excerpts[e] for e in dividend.evidence_ids if excerpts[e][0] == "booking"]
    assert booking == [("booking", "10.06.2026 Zins/Dividende WP 3,98\n08.06.2026 Zins/Dividende ISIN US0378331005 MUSTER INC")]



def test_booking_types_for_fee_deposit_reversal_and_closing_4_38():
    """4.38: Entgelt, Gutschrift, Gehalt/Rente, Storno/Retoure, Abschluss nach Vorzeichen; Unbelegtes bleibt OTHER."""
    rows = (
        ("Entgelt VISA MUSTERHAENDLER", "-1,75", "FEE_DEBIT"),
        ("Entgelt Erstattung", "1,75", "FEE_REFUND"),
        ("Gutschrift Muster GmbH", "100,00", "DEPOSIT"),
        ("Gehalt/Rente Muster AG", "2.000,00", "DEPOSIT"),
        ("Gutschrift Muster GmbH", "-5,00", "OTHER"),
        ("Storno Muster", "12,00", "REVERSAL"),
        ("Retoure Musterbank", "30,00", "REVERSAL"),
        ("Abschluss Zinsen", "0,42", "INTEREST_CREDIT"),
        ("Abschluss Sollzinsen", "-3,10", "INTEREST_DEBIT"),
        ("Abschluss", "-1,00", "OTHER"),
        ("Wertpapiergutschrift MUSTER AG", "250,00", "SECURITY_SELL"),
        ("Wertpapiergutschrift MUSTER AG", "-250,00", "OTHER"),
    )
    lines = []
    for label, amount, _expected in rows:
        lines += [f"01.06.2026 {label} {amount}", "01.06.2026 Verwendungszweck"]
    head, footer = PAGE_1.split("01.06.2026 Wertpapierkauf")[0], PAGE_1[PAGE_1.index("Datum 30.06.2026"):]
    page = head + "\n".join(lines) + "\n" + footer.replace("Seite 1 von 2", "Seite 1 von 1")
    _detections, result = parse((page,))
    assert [event.cash_movements[0].movement_type.value for event in result.events] == [row[2] for row in rows]
    assert [event.cash_movements[0].amount for event in result.events] == [
        Decimal(row[1].replace(".", "").replace(",", ".")) for row in rows], "Beträge unverändert"
    assert all(not event.tax_events for event in result.events)


EXTRA_PAGE_1 = """Extra-Konto Nummer 9876543210
Kontoauszug 2026
Buchung Buchung / Verwendungszweck Betrag (EUR)
Valuta
02.01.2026 Lastschrift-Einzug MUSTERMANN 50,00
02.01.2026 EXTRA-KONTO
Mandat: 9876543210.MUSTER.01
15.06.2026 Ueberweisung Mustermann -20,00
15.06.2026 Umbuchung
34EXMU9876543210_T
Datum 30.12.2026
Auszugsnummer 1
Alter Saldo 100,00 Euro
Neuer Saldo 130,74 Euro
IBAN DE00 1234 5678 9876 5432 10
BIC INGDDEFFXXX
Seite 1 von 2
ING-DiBa AG · Musterzeile
"""

EXTRA_PAGE_2 = """Buchung Buchung / Verwendungszweck Betrag (EUR)
Valuta
30.12.2026 Kapitalertragsteuer -0,25
30.12.2026
30.12.2026 Solidaritätszuschlag -0,01
30.12.2026
30.12.2026 Zinsertrag 1,00
30.12.2026
Neuer Saldo 130,74
Abschluss für Konto 9876543210
Zeitraum Zins p.a. Ertrag
01.01.2026 bis 30.06.2026 1,000% Zins 0,60
01.07.2026 bis 31.12.2026 0,750% Zins 0,40
Abschlussbetrag 1,00
Kunden-Information
Vorliegender Freistellungsauftrag 100,00
34EXMU9876543210_T
Extra-Konto Nummer 9876543210
Kontoauszug 2026
Datum 30.12.2026
Seite 2 von 2
"""


def test_extra_account_annual_statement_is_a_savings_account_with_typed_bookings_4_56():
    detection, result = parse((EXTRA_PAGE_1, EXTRA_PAGE_2))
    assert detection.handler_id == "girokontoauszug"
    assert result.issues == ()
    account = result.accounts[0]
    assert (account.account_type.value.value, account.account_name.value, account.account_number.value) == (
        "TAGESGELD", "Extra-Konto", "9876543210")
    moves = [e.cash_movements[0] for e in result.events]
    assert [(m.amount, m.movement_type) for m in moves] == [
        (Decimal("50.00"), CashMovementType.DEPOSIT), (Decimal("-20.00"), CashMovementType.TRANSFER),
        (Decimal("-0.25"), CashMovementType.TAX_DEBIT), (Decimal("-0.01"), CashMovementType.TAX_DEBIT),
        (Decimal("1.00"), CashMovementType.INTEREST_CREDIT)]
    interest = result.events[-1]
    tax, = interest.tax_events
    assert tax.assessment_basis == Decimal("1.00")
    assert (tax.account_id, tax.accrual_date, tax.tax_year) == (account.account_id, date(2026, 12, 30), 2026)
    assert tax.taxable_amount == MissingValue.UNKNOWN
    assert not tax.components
    proof_id, = tax.assessment_basis_evidence_ids
    proof = next(item for item in result.evidence if item.evidence_id == proof_id)
    assert proof.page_number == 2 and proof.excerpt.splitlines()[0] == "30.12.2026 Zinsertrag 1,00"
    assert all(not event.tax_events for event in result.events[:2])
    # 0.69.2: Steuerabzug auf den Zins trägt seine Steuerart als Bestandteil der Abbuchung.
    assert [(c.kind, c.amount) for e in result.events[2:4] for t in e.tax_events for c in t.components] == [
        ("CAPITAL_GAINS_TAX", Decimal("0.25")), ("SOLIDARITY_SURCHARGE", Decimal("0.01"))]
    # Zinsabschlusstabelle und Formularkennung gehören nicht zur Buchung
    assert "34EXMU" not in result.events[0].purpose and "Mandat: 9876543210.MUSTER.01" in result.events[0].purpose
    balances = {b.balance_type.value: b for b in result.account_balances}
    assert (balances["closing"].amount.value, balances["closing"].as_of.value) == (Decimal("130.74"), date(2026, 12, 30))


def test_loss_offset_follow_up_line_stays_plain_cash_booking_0_69_2():
    """Nachtrag der Verlustverrechnung: Aufteilung KapESt/Soli steht nur im Verlustverrechnungsbeleg."""
    page_2 = EXTRA_PAGE_2.replace(
        "30.12.2026 Solidaritätszuschlag -0,01\n30.12.2026\n",
        "30.12.2026 Solidaritätszuschlag -0,01\n30.12.2026\n"
        "30.12.2026 Kapitalertragsteuer -0,02\n30.12.2026 Nachtr. Verlustverrechnung Nr. 00003 vom 31.12.2026.\n"
        "30.12.2026 Kapitalertragsteuer 0,02\n30.12.2026 Nachtr. Verlustverrechnung Nr. 00004 vom 31.12.2026.\n")
    _, result = parse((EXTRA_PAGE_1, page_2))
    assert result.issues == ()
    follow_ups = [e for e in result.events if "Verlustverrechnung" in e.purpose]
    assert len(follow_ups) == 2 and all(not e.tax_events for e in follow_ups)
    assert [c.kind for e in result.events for t in e.tax_events for c in t.components] == [
        "CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE"]
