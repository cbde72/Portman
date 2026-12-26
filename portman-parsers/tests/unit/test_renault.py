"""Renault Bank direkt (4.66): synthetische Auszüge beider Layouts und Festgeld-Zinsmitteilung."""

from datetime import date
from decimal import Decimal

import pytest

from portman_parsers.api import AccountType, MissingValue, PdfDocument, PdfPage
from portman_parsers.plugins import RenaultPlugin
from portman_parsers.registry.registry import default_registry


IBAN = "DE00 1111 2222 3333 4444 55"

LAYOUT_A = f"""RENAULT
Bank direkt
Renault Bank direkt Renault Bank direkt
KONTOAUSZUG Nr. 3/2019
Seite 1
Kontonummer: 123 456 789
IBAN: {IBAN}
BIC: RCIDDE2NPAY
Erika Musterfrau Kontokorrent
Musterweg 1 erstellt am 30.06.2019
alt (31.03.2019) 1.000,00+
DATUM BUCHUNGSVORGANG SOLL HABEN ______
ALTER KONTOSTAND VOM 31.03.2019 IN EUR 1.000,00+______
15.04. Überweisungs-Gutschrift 500,00+
Erika Musterfrau
Sparrate April
20.05. Internet-Euro-Überweisung 200,00-
Max Mustermann
Rueckueberweisung
30.06. Wertstellung: 30.06. Zinsen/Kontoführung 1,25+
Abrechnung vom 30.06.2019 ______
GESAMTUMSATZ 301,25+
NEUER KONTOSTAND VOM 30.06.2019 IN EUR 1.301,25+______
"""

LAYOUT_A_CLOSING_PAGE = """Renault Bank direkt
MITTEILUNG
IBAN: DE00 1111 2222 3333 4444 55
R E C H N U N G S A B S C H L U S S (siehe Rückseite)
01.04.-30.06. 0,500 % Habenzinsen 1,25+
---------------------
Summe Zinsen/Kontoführung EUR 1,25+
Abschlusssaldo am 30.06.2019: 1.301,25 EUR
"""

LAYOUT_B_TAGESGELD = f"""erstellt am Blatt von
Bu-Tag
K12345678
3/2023
30.06.2023 08:15 1 1
Tagesgeld
Kontoauszug
EUR-Konto
Renault Bank direkt - Postfach 100 - 12345 Musterstadt
IBAN: {IBAN} BIC: RCIDDE2NPAY
alter Kontostand vom 31.05.2023
Wert Vorgang
10.000,00 H
12.06. 12.06. Überweisungsgutschr. 250,00 H
Erika Musterfrau
Sparen
30.06. 30.06. Abschluss 40,00 H
1,50000% Habenzins 2023 25,00H
2,00000% Habenzins 2023 15,00H
Abschluss vom 01.06.2023 bis 30.06.2023
für Konto 123456789
Rechnung Nr. 1.2.3
USt.-befreite Finanzdienstleistung
> Kapitalertragsteuer 10,00 S
> aus 40,00 Habenzins
> Solidaritätszuschlag 0,55 S
30.06. 30.06. Solid.-Zuschlag aus 0,55 S
EUR 10,00-KapSt per 30.06.2023 KT 123456789
30.06. 30.06. Kapitalertragsteuer aus 10,00 S
EUR 40,00 Habenzins per 30.06.2023 KT 123456789
neuer Kontostand vom 30.06.2023 10.279,45 H
Allgemeiner Hinweis:
"""


def festgeld_statement(title="Kontoauszug", closing="0,00"):
    return f"""erstellt am Blatt von
Bu-Tag
1/2024
15.01.2024 08:15 1 1
Festgeld
{title}
EUR-Konto
Renault Bank direkt - Postfach 100 - 12345 Musterstadt
IBAN: DE00 9999 8888 7777 6666 55 BIC: RCIDDE2NPAY
alter Kontostand vom 30.12.2023
Wert Vorgang
5.000,00 H
28.12. 28.12. Zins 3,0000% 150,00 H
Zinsen Festgeld
02.01. 02.01. Kapitalertragsteuer 37,50 S
02.01. 02.01. Solidaritätszuschlag 2,06 S
15.01. 15.01. Fälligkeit 5.110,44 S
Max Mustermann
Rueckzahlung
neuer Kontostand vom 15.01.2024 {closing} H
"""


def document(*pages: str) -> PdfDocument:
    return PdfDocument("doc-renault", "synthetic-hash",
                       tuple(PdfPage(number, text, f"synthetic#{number}") for number, text in enumerate(pages, 1)),
                       "synthetic.pdf")


def parse(*pages: str):
    plugin = RenaultPlugin(); doc = document(*pages)
    detection = plugin.detect(doc)
    assert detection, "nicht erkannt"
    return plugin.parse(doc, detection[0])


def amounts(result):
    return [event.cash_movements[0].amount for event in result.events]


def test_layout_a_statement_with_closing_page_books_interest_once():
    result = parse(LAYOUT_A, LAYOUT_A_CLOSING_PAGE)
    assert result.handler_id == "kontoauszug"
    account = result.accounts[0]
    assert account.iban.value == "DE00111122223333444455"
    assert account.account_number.value == "123456789"
    assert account.account_type.value == AccountType.TAGESGELD
    assert amounts(result) == [Decimal("500.00"), Decimal("-200.00"), Decimal("1.25")]
    assert [event.kind for event in result.events] == ["TRANSFER", "TRANSFER", "INTEREST_CREDIT"]
    assert result.events[0].event_date == date(2019, 4, 15)
    assert result.events[0].counterparty == "Erika Musterfrau"
    assert result.events[0].purpose == "Sparrate April"
    assert result.events[2].value_date == date(2019, 6, 30)
    assert [item.amount.value for item in result.account_balances] == [Decimal("1000.00"), Decimal("1301.25")]
    assert [item.as_of.value for item in result.account_balances] == [date(2019, 3, 31), date(2019, 6, 30)]
    assert not result.issues


def test_layout_b_tagesgeld_tax_preview_lines_are_not_booked_twice():
    result = parse(LAYOUT_B_TAGESGELD)
    assert amounts(result) == [Decimal("250.00"), Decimal("40.00"), Decimal("-0.55"), Decimal("-10.00")]
    assert [event.kind for event in result.events] == ["TRANSFER", "INTEREST_CREDIT", "TAX_DEBIT", "TAX_DEBIT"]
    soli, kapst = result.events[2].tax_events[0], result.events[3].tax_events[0]
    assert (soli.kind, soli.taxable_basis) == ("SOLIDARITY_SURCHARGE", Decimal("10.00"))
    assert (kapst.kind, kapst.taxable_basis) == ("CAPITAL_GAINS_TAX", Decimal("40.00"))
    # 0.65.0 (Bankdokumente P11): Steuerart in Großschreibung wie bei den übrigen Banken (CAPITAL_GAINS_TAX).
    assert [component.kind for component in kapst.components] == ["CAPITAL_GAINS_TAX"]
    assert result.events[1].counterparty is MissingValue.UNKNOWN
    assert result.accounts[0].attributes["statement_number"].value == "3/2023"
    assert [item.amount.value for item in result.account_balances] == [Decimal("10000.00"), Decimal("10279.45")]
    assert not result.issues


def test_layout_b_festgeld_year_change_and_spaced_title():
    result = parse(festgeld_statement(title="K o n to a u s z u g"))
    assert result.accounts[0].account_type.value == AccountType.FESTGELD
    assert [event.event_date for event in result.events] == [
        date(2023, 12, 28), date(2024, 1, 2), date(2024, 1, 2), date(2024, 1, 15)]
    assert [event.kind for event in result.events] == ["INTEREST_CREDIT", "TAX_DEBIT", "TAX_DEBIT", "TRANSFER"]
    assert result.events[3].counterparty == "Max Mustermann"
    assert not result.issues


def test_balance_mismatch_is_reported():
    result = parse(festgeld_statement(closing="1,00"))
    assert "BALANCE_MISMATCH" in {issue.code for issue in result.issues}


def test_interest_detail_mismatch_is_reported():
    result = parse(LAYOUT_B_TAGESGELD.replace("2,00000% Habenzins 2023 15,00H", "2,00000% Habenzins 2023 14,00H"))
    assert {issue.code for issue in result.issues} == {"INTEREST_DETAIL_MISMATCH"}


def test_unknown_booking_type_keeps_amount_and_flags_issue():
    text = LAYOUT_B_TAGESGELD.replace("Überweisungsgutschr. 250,00 H", "Sonderbuchung 250,00 H")
    result = parse(text)
    assert amounts(result)[0] == Decimal("250.00")
    assert {issue.code for issue in result.issues} == {"UNKNOWN_BOOKING_TYPE"}


def test_first_statement_without_opening_date_and_interest_value_day_30_february():
    text = (LAYOUT_B_TAGESGELD.replace("alter Kontostand vom 31.05.2023", "alter Kontostand")
            .replace("30.06. 30.06. Abschluss", "30.06. 30.02. Abschluss"))
    result = parse(text)
    assert result.account_balances[0].as_of.value is MissingValue.UNKNOWN
    assert result.account_balances[0].amount.value == Decimal("10000.00")
    assert result.events[1].value_date is MissingValue.UNKNOWN
    assert result.events[1].event_date == date(2023, 6, 30)
    assert not result.issues


def test_tax_refund_is_not_compared_with_closing_preview():
    text = LAYOUT_B_TAGESGELD.replace(
        "12.06. 12.06. Überweisungsgutschr. 250,00 H",
        "12.06. 12.06. Steuererstattung Kap.Steuer 250,00 H\nSteuerausgleich")
    result = parse(text)
    assert result.events[0].kind == "TAX_REFUND"
    assert not result.issues


ZINSMITTEILUNG = """Festgeld
EUR-Konto Kontonummer
IBAN: DE00 9999 8888 7777 6666 55 BIC: RCIDDE2NPAY
Renault Bank direkt - Postfach 100 - 12345 Musterstadt
Zinsmitteilung
Zinsmitteilung Festgeld 987654321 - keine Steuerbescheinigung -
Kontosaldo: 5.000,00 EUR Zinssatz: 3,000% p.a.
Laufzeit von 30.12.2022 bis 30.12.2023
Zinsen von 30.12.2022 bis 30.12.2023: EUR 150,00
Einbehaltene KapSt: EUR 37,50 SolZ: EUR 2,06
Kontosaldo neu: EUR {new}
"""


def test_interest_notice_is_information_without_booking():
    result = parse(ZINSMITTEILUNG.format(new="5.110,44"))
    assert result.handler_id == "zinsmitteilung"
    assert result.events == ()
    attributes = result.accounts[0].attributes
    assert attributes["interest_amount"].value == Decimal("150.00")
    assert attributes["withheld_kapst"].value == Decimal("37.50")
    assert attributes["withheld_solz"].value == Decimal("2.06")
    assert [item.amount.value for item in result.account_balances] == [Decimal("5110.44")]
    assert not result.issues


def test_interest_notice_mismatch_is_reported():
    result = parse(ZINSMITTEILUNG.format(new="5.110,45"))
    assert {issue.code for issue in result.issues} == {"INTEREST_NOTICE_MISMATCH"}


def test_other_documents_are_not_detected():
    plugin = RenaultPlugin()
    assert plugin.detect(document("Renault Bank direkt\nJahressteuerbescheinigung 2023")) == ()
    assert plugin.detect(document(LAYOUT_B_TAGESGELD.replace("Renault Bank direkt", "Andere Bank"))) == ()


def test_default_registry_selects_renault_statement():
    registry = default_registry()
    assert isinstance(registry.plugin("renault.kontoauszug"), RenaultPlugin)
    detection = registry.select(document(LAYOUT_B_TAGESGELD))
    assert (detection.plugin_id, detection.handler_id) == ("renault.kontoauszug", "kontoauszug")


@pytest.mark.parametrize("handler", ["kontoauszug", "zinsmitteilung"])
def test_handlers_are_marked_implemented(handler):
    handlers = {item.handler_id: item for item in RenaultPlugin.metadata.handlers}
    assert handlers[handler].readiness == "IMPLEMENTED"


# 0.71.0: Layout C (2014) – „SALDO ALT/NEU“ ohne Datum, Festgeldvereinbarung auf der Folgeseite.
LAYOUT_C_HEAD = f"""RENAULT
Bank direkt
Renault Bank direkt − ein Geschäftsbereich der RCI Banque S.A.
BIC RCIDDE3NPAY
IBAN {IBAN}
"""
LAYOUT_C = LAYOUT_C_HEAD + """K O N T O A U S Z U G
Erika Musterfrau
Kontonummer 123 456 789
Auszug 1
Blatt 1
Datum 06.01.14
BU-TAG VORGANG SALDO ALT EUR 0,00+
_______________________________________
06.01. Wert: 08.01. Anlagebetrag 1.000,00+
Erika Musterfrau
AUTOM. BUCHUNG KONTOANLAGE
IBAN DE00999999999999999999 BIC: MUSTDEFFXXX
_______________________________________
SALDO NEU EUR 1.000,00+
"""
LAYOUT_C_TERMS = LAYOUT_C_HEAD + """M I T T E I L U N G
Datum 06.01.14
V E R T R A G S V E R E I N B A R U N G T E R M I N G E L D
FESTGELD
Laufzeit: 1826 Tage vom 08.01.2014 bis 08.01.2019 EUR 1.000,00
Zinssatz: 2,5000 % Zinsbetrag: EUR 25,00
"""


def test_layout_c_fixed_term_statement_books_the_deposit():
    detection = default_registry().select(document(LAYOUT_C, LAYOUT_C_TERMS))
    assert (detection.plugin_id, detection.handler_id) == ("renault.kontoauszug", "kontoauszug")
    result = parse(LAYOUT_C, LAYOUT_C_TERMS)
    assert not result.issues
    event, = result.events
    movement, = event.cash_movements
    assert (event.kind, event.event_date, movement.amount, movement.value_date) == (
        "TRANSFER", date(2014, 1, 6), Decimal("1000.00"), date(2014, 1, 8))
    account, = result.accounts
    assert account.account_type.value is AccountType.FESTGELD
    assert (account.iban.value, account.bic.value) == (IBAN.replace(" ", ""), "RCIDDE3NPAY")
    assert (account.attributes["term_start"].value, account.attributes["term_end"].value) == (date(2014, 1, 8), date(2019, 1, 8))
    assert account.attributes["interest_rate_percent"].value == Decimal("2.5000")
    opening, closing = result.account_balances
    assert opening.as_of.value is MissingValue.UNKNOWN and opening.amount.value == Decimal("0.00")
    assert (closing.as_of.value, closing.amount.value) == (date(2014, 1, 6), Decimal("1000.00"))


def test_layout_c_reports_balance_mismatch():
    result = parse(LAYOUT_C.replace("SALDO NEU EUR 1.000,00+", "SALDO NEU EUR 1.100,00+"), LAYOUT_C_TERMS)
    assert [issue.code for issue in result.issues] == ["BALANCE_MISMATCH"]
