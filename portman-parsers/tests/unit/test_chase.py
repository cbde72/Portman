"""Chase Tagesgeld-Kontoauszug (Parserauftrag 4.76): synthetische Auszüge, keine echten Daten."""

from datetime import date
from decimal import Decimal

from portman_parsers.api import AccountType, CashMovementType, MissingValue, PdfDocument, PdfPage
from portman_parsers.plugins import ChasePlugin
from portman_parsers.registry.registry import default_registry

IBAN = "DE00 1111 2222 3333 4444 55"
OTHER_IBAN = "DE00 9999 8888 7777 6666 55"

HEAD = f"""Kontoauszug – Chase Tagesgeld
Datum: 01. April 2026
Zeitraum: 01. März 2026 – 31. März 2026
IBAN: {IBAN}
BIC: CHASDEF2
"""

PAGE_1 = f"""Erika Musterfrau
Musterweg 1
12345 Musterstadt
Du kannst uns auch an folgende Adresse
schreiben: J.P. Morgan SE, Postfach 1, 10000 Berlin.
{HEAD}Startsaldo: 100,00 €
Kontogutschriften: +1.250,55 €
Kontobelastungen: -200,00 €
Endsaldo: 1.150,55 €
Transaktionsübersicht
Datum Beschreibung Betrag Kontostand
01. März 2026 Kontoeröffnung
09:30 Uhr
01. März 2026 Startsaldo 100,00 €
01. März 2026 Von Erika Musterfrau
IBAN: {OTHER_IBAN}
+0,10 € 100,10 €
05. März 2026 Von Erika Musterfrau
IBAN: {OTHER_IBAN}
Sparrate
März
+1.250,00 € 1.350,10 €
Seite 1 von 2
"""

PAGE_2 = f"""{HEAD}Datum Beschreibung Betrag Kontostand
20. März 2026 An Erika Musterfrau
IBAN: {OTHER_IBAN}
Rückzahlung
-200,00 € 1.150,10 €
31. März 2026 Zinsen
+0,45 € 1.150,55 €
31. März 2026 Endsaldo 1.150,55 €
Zinsen
Datum Zinssatz
01. März 2026 – 31. März 2026
Für Guthaben bis einschließlich 500.000,00€ 4,00 % p. a.
Guthaben sind als Einlagen nach Maßgabe des Einlagensicherungsgesetzes entschädigungsfähig.
Seite 2 von 2
"""


def _document(*pages):
    pdf_pages = tuple(PdfPage(number, text) for number, text in enumerate(pages, 1))
    return PdfDocument("chase-doc", "hash", pdf_pages, "chase.pdf")


def _parse(*pages):
    document = _document(*pages)
    plugin = ChasePlugin()
    detection, = plugin.detect(document)
    return plugin.parse(document, detection)


def _codes(result):
    return [issue.code for issue in result.issues]


def test_statement_reads_account_balances_and_bookings_across_pages():
    result = _parse(PAGE_1, PAGE_2)
    assert _codes(result) == []
    account, = result.accounts
    assert account.iban.value == IBAN.replace(" ", "")
    assert account.account_type.value == AccountType.TAGESGELD
    assert account.bank_name.value == "Chase"
    assert account.currency.value == "EUR"
    opening, closing = result.account_balances
    # Startsaldo vor den Buchungen des ersten Tages = Stand am Ende des Vortags.
    assert (opening.as_of.value, opening.amount.value) == (date(2026, 2, 28), Decimal("100.00"))
    assert (closing.as_of.value, closing.amount.value) == (date(2026, 3, 31), Decimal("1150.55"))
    rows = [(event.cash_movements[0].booking_date, event.kind, event.cash_movements[0].amount,
             event.cash_movements[0].movement_type, event.counterparty, event.purpose) for event in result.events]
    assert rows == [
        (date(2026, 3, 1), "TRANSFER", Decimal("0.10"), CashMovementType.TRANSFER, "Erika Musterfrau", MissingValue.UNKNOWN),
        (date(2026, 3, 5), "TRANSFER", Decimal("1250.00"), CashMovementType.TRANSFER, "Erika Musterfrau", "Sparrate März"),
        (date(2026, 3, 20), "TRANSFER", Decimal("-200.00"), CashMovementType.TRANSFER, "Erika Musterfrau", "Rückzahlung"),
        (date(2026, 3, 31), "INTEREST_CREDIT", Decimal("0.45"), CashMovementType.INTEREST_CREDIT, MissingValue.UNKNOWN, "Zinsen"),
    ]
    # Fundstelle: alle Zeilen der Buchung samt Gegenkonto; Valuta druckt der Auszug nicht.
    evidence = {item.evidence_id: item for item in result.evidence}
    first = result.events[1]
    assert OTHER_IBAN in evidence[first.evidence_ids[0]].excerpt
    assert first.cash_movements[0].value_date in (None, MissingValue.UNKNOWN)


TAXED = "31. März 2026 Zinsen\nSteuerabzüge:\n0,15 € Kapitalertragssteuer\n0,01 € Solidaritätszuschlag\n0,00 € Kirchensteuer\n+0,45 €"


def _taxed(block=TAXED):
    return _parse(PAGE_1, PAGE_2.replace("31. März 2026 Zinsen\n+0,45 €", block))


def test_interest_tax_deductions_are_read_without_changing_the_booking():
    result = _taxed()
    assert _codes(result) == []
    interest = result.events[-1]
    assert (interest.kind, interest.cash_movements[0].amount) == ("INTEREST_CREDIT", Decimal("0.45"))
    tax, = interest.tax_events
    assert [(item.kind, item.amount) for item in tax.components] == [
        ("CAPITAL_GAINS_TAX", Decimal("0.15")), ("SOLIDARITY_SURCHARGE", Decimal("0.01")), ("CHURCH_TAX", Decimal("0.00"))]
    assert tax.gross_income == tax.assessment_basis == Decimal("0.61")
    assert tax.actually_withheld_tax == Decimal("0.16")
    assert (tax.tax_year, tax.cash_movement_id) == (2026, interest.cash_movements[0].movement_id)
    assert all(not event.tax_events for event in result.events[:-1])


def test_interest_without_deductions_has_no_tax_details():
    assert all(not event.tax_events for event in _parse(PAGE_1, PAGE_2).events)


def test_unreadable_tax_deductions_are_reported_and_not_guessed():
    for block in (TAXED.replace("Solidaritätszuschlag", "Sonderabgabe"), TAXED.replace("0,15 € ", ""),
                  TAXED.replace("Steuerabzüge:\n", ""), TAXED.replace("Solidaritätszuschlag", "Kirchensteuer"),
                  TAXED.replace("0,15 € Kapitalertragssteuer\n", ""), TAXED.replace("0,01 € Solidaritätszuschlag\n", "")):
        result = _taxed(block)
        assert _codes(result) == ["CHASE_TAX_UNRECOGNIZED"], block
        assert result.events[-1].cash_movements[0].amount == Decimal("0.45")
        assert result.events[-1].tax_events == ()


def test_registry_detects_chase_statement_and_nothing_else():
    detections = default_registry().detect(_document(PAGE_1, PAGE_2))
    assert [(item.plugin_id, item.handler_id) for item in detections] == [("chase.kontoauszug", "kontoauszug")]
    other = _document(*(page.replace("J.P. Morgan SE", "Andere Bank").replace("CHASDEF2", "ANDERE") for page in (PAGE_1, PAGE_2)))
    assert ChasePlugin().detect(other) == ()


def test_running_balance_mismatch_is_reported():
    result = _parse(PAGE_1.replace("+0,10 € 100,10 €", "+0,10 € 100,20 €"), PAGE_2)
    assert "CHASE_RUNNING_BALANCE_MISMATCH" in _codes(result)


def test_closing_balance_mismatch_is_reported():
    result = _parse(PAGE_1.replace("Endsaldo: 1.150,55 €", "Endsaldo: 1.150,65 €"), PAGE_2)
    assert "BALANCE_MISMATCH" in _codes(result)


def test_summary_mismatch_is_reported():
    result = _parse(PAGE_1.replace("Kontobelastungen: -200,00 €", "Kontobelastungen: -210,00 €"), PAGE_2)
    assert _codes(result) == ["CHASE_SUMMARY_MISMATCH"]


def test_unrecognized_row_is_reported_and_not_guessed():
    page = PAGE_2.replace("-200,00 € 1.150,10 €\n", "minus zweihundert\n")
    result = _parse(PAGE_1, page)
    assert "CHASE_BOOKING_ROW_UNRECOGNIZED" in _codes(result)
    assert all(event.cash_movements[0].amount != Decimal("-200.00") for event in result.events)


def test_month_abbreviations_in_table_dates():
    for printed, month in (("Mär.", 3), ("März", 3), ("Mai", 5), ("Juni", 6), ("Sept.", 9), ("Dez.", 12)):
        page = PAGE_1.replace("01. März 2026 Von", f"02. {printed} 2026 Von")
        result = _parse(page, PAGE_2)
        assert result.events[0].cash_movements[0].booking_date == date(2026, month, 2), printed
