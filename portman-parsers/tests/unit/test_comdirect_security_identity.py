import json
from datetime import date
from decimal import Decimal

import pytest

from portman_parsers.api import MissingValue, PdfDocument, PdfPage
from portman_parsers.plugins import ComdirectPlugin
from portman_parsers.plugins.comdirect import (
    _extract_comdirect_security_identity,
    extract_comdirect_security_identity,
)
from portman_parsers.validation import validate_parsed_document


def _identity(text, layout_text=None):
    return _extract_comdirect_security_identity(text, layout_text)


def _document(*pages):
    return PdfDocument("identity-doc", "e" * 64, tuple(PdfPage(number, text) for number, text in enumerate(pages, 1)))


def _dividend(identity_lines, extra=""):
    return (
        "comdirect\nAbrechnung Dividendengutschrift\n"
        "Depotbestand Wertpapier-Bezeichnung WKN/ISIN\n"
        + identity_lines
        + "\nzahlbar ab 15.06.2026\nAbrechnung Dividendengutschrift\n"
        + "Zu Ihren Gunsten EUR 12,46\n"
        + extra
    )


def test_glued_isin_after_quantity_keeps_name_and_identifiers_apart():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 12.06.2026 A0H074iSh.DJ Asia Pa.S.D.50 U.ETF DE\n"
        "STK 26,122 DE000A0H0744Inhaber-Anteile"
    )
    assert identity.status == "RECOGNIZED"
    assert (identity.wkn, identity.isin) == ("A0H074", "DE000A0H0744")
    assert identity.name == "iSh.DJ Asia Pa.S.D.50 U.ETF Inhaber-Anteile"


def test_glued_wkn_before_name_keeps_name_and_identifier_apart():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 05.05.2026 716460SAP SE\n"
        "STK 1,794 DE0007164600Inhaber-Aktien o.N."
    )
    assert identity.status == "RECOGNIZED"
    assert (identity.wkn, identity.isin) == ("716460", "DE0007164600")
    assert identity.name == "SAP SE Inhaber-Aktien o.N."


def test_country_prefix_before_isin_is_not_part_of_the_name():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 12.06.2026 A0H074iSh.DJ Asia Pa.S.D.50 U.ETF DE\n"
        "STK 26,122 DE000A0H0744Inhaber-Anteile"
    )
    assert " U.ETF DE" not in identity.name
    assert identity.name_rows == ("iSh.DJ Asia Pa.S.D.50 U.ETF", "Inhaber-Anteile")


def test_name_fragments_before_identifiers_are_combined_in_row_order():
    identity = _identity(
        "Wertpapier-Bezeichnung            WKN/ISIN\n"
        "per 15.05.2024                        SAP SE                                  716460\n"
        "STK               0,733               Inhaber-Aktien o.N.               DE0007164600"
    )
    assert identity.name == "SAP SE Inhaber-Aktien o.N."
    assert identity.status == "RECOGNIZED"


@pytest.mark.parametrize("identity_row", [
    "STK 0,750 XF0001234560 Nachbesserung Liquizlg. ETF987",
    "STK 0,750 Nachbesserung Liquidationszahlung ETF987 XF0001234560",
])
def test_liquidationsnachzahlung_ist_beleg_ohne_buchung_oder_stueckabgang(identity_row):
    document = _document(
        "comdirect\nAbrechnung Einlösung\nDepotbestand Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 26.01.2023 123456 Musterfonds UCITS ETF\n"
        f"{identity_row}\n"
        "Einlösung zum Kurs von 0,20 USD fällig per: 27.01.2023\n"
        "Verrechnung über Konto (IBAN) Valuta Zu Ihren Gunsten vor Steuern\n"
        "DE00 0000 0000 0000 0000 01 EUR 03.04.2023 EUR 0,15\n"
        "(Referenz-Nr. ABCD01234567)."
    )
    plugin = ComdirectPlugin()
    result = plugin.parse(document, plugin.detect(document)[0])
    event, = result.events
    assert (event.security_wkn, event.security_isin) == ("123456", "XF0001234560")
    assert "ETF987" in event.security_name
    assert event.bank_reference == "ABCD01234567"
    assert event.event_date == date(2023, 4, 3)
    assert not event.security_movements and not event.trades
    cash, = event.cash_movements
    assert (cash.amount, cash.currency, cash.status.value) == (Decimal("0.15"), "EUR", "EXPECTED")
    assert {issue.code for issue in result.issues} == {"COMDIRECT_LIQUIDATION_ADJUSTMENT_UNCONFIRMED"}
    assert any(evidence.field == "reference_holding_quantity" and evidence.excerpt == "STK 0,750"
               for evidence in result.evidence)


def test_liquidationsnachzahlung_mit_zweiter_kennung_bleibt_mehrdeutig():
    identity = _identity(
        "Depotbestand Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 26.01.2023 123456 Musterfonds UCITS ETF\n"
        "STK 0,750 Nachbesserung Liquizlg. ETF987 XF0001234560\n"
        "654321\n"
    )
    assert identity.status == "AMBIGUOUS"


@pytest.mark.parametrize(("title", "direction", "kind", "amount", "issues"), [
    ("Storno-Abrechnung Dividendengutschrift", "Lasten", "REVERSAL", Decimal("-4.25"),
     {"COMDIRECT_DIVIDEND_REVERSAL_UNLINKED"}),
    ("Storno-Abrechnung Ertragsgutschrift", "Gunsten", "REVERSAL", None,
     {"COMDIRECT_DIVIDEND_REVERSAL_UNLINKED", "COMDIRECT_SETTLEMENT_MISSING", "COMDIRECT_REVERSAL_CASH_UNCONFIRMED"}),
    ("Abrechnung Dividendengutschrift", "Lasten", "DIVIDEND", Decimal("-4.25"), {"DIVIDEND_CASH_SIGN"}),
])
def test_dividendenstorno_verlangt_expliziten_belegtitel_und_belastung(title, direction, kind, amount, issues):
    original_details = (
        "Referenz der ursprünglichen Gutschrift: ORIGINAL-12345\n"
        "Ex-Tag der ursprünglichen Gutschrift: 01.06.2022\n"
        "Zahltag der ursprünglichen Gutschrift: 08.06.2022\n"
        "Geschäftstag der ursprünglichen Gutschrift: 07.06.2022\n"
        "Valuta der ursprünglichen Gutschrift: 08.06.2022\n"
        "Buchungstag der ursprünglichen Gutschrift: 09.06.2022\n"
        "Stückzahl der ursprünglichen Gutschrift: 3,000 STK\n"
    ) if title.startswith("Storno") else ""
    document = _document(
        "comdirect\nDepotbestand Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 08.06.2022 716460 SAP SE\n"
        "STK 3,000 DE0007164600 Inhaber-Aktien o.N.\n" + original_details +
        f"{title}\nKapitalertragsteuer EUR 1,00\n"
        f"Verrechnung über Konto (IBAN) Valuta Zu Ihren {direction} vor Steuern\n"
        "DE00 0000 0000 0000 0000 01 EUR 13.06.2022 EUR 4,25\n"
        "(Referenz-Nr. ABCD01234567)."
    )
    plugin = ComdirectPlugin()
    result = plugin.parse(document, plugin.detect(document)[0])
    event, = result.events
    assert event.kind == kind and not event.security_movements
    assert event.bank_reference == "ABCD01234567"
    assert event.reversal_of_event_id is None
    assert {issue.code for issue in validate_parsed_document(result)} == issues
    if amount is None:
        assert not event.cash_movements
        cash = None
    else:
        cash, = event.cash_movements
        assert cash.amount == amount
    if kind == "REVERSAL":
        details = event.reversal_details
        assert details is not None
        assert details.original_reference == "ORIGINAL-12345"
        assert details.original_ex_date == date(2022, 6, 1)
        assert details.original_payment_date == date(2022, 6, 8)
        assert details.original_business_date == date(2022, 6, 7)
        assert details.original_value_date == date(2022, 6, 8)
        assert details.original_booking_date == date(2022, 6, 9)
        assert details.quantity == Decimal("3.000")
        assert details.original_reference_evidence_ids and details.original_ex_date_evidence_ids
        assert details.original_payment_date_evidence_ids and details.original_booking_date_evidence_ids
        assert details.original_business_date_evidence_ids and details.original_value_date_evidence_ids
        assert details.quantity_evidence_ids
        assert event.bank_reference != details.original_reference
        assert event.tax_events[0].kind == "REVERSAL_CORRECTION"
        assert event.tax_events[0].components[0].amount == Decimal("1.00")
        if cash is not None:
            assert event.event_date == date(2022, 6, 13)
            assert cash.status.value == "ACTUAL" and cash.movement_type.value == "REVERSAL"
        assert any(item.field == "dividend_reversal" and item.excerpt == title for item in result.evidence)
    else:
        assert event.reversal_details is None


def test_multi_line_name_continuation_between_identifier_rows_is_used():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 123456 First\n"
        "Second Name\n"
        "STK 1,000 DE000A1B2C35 Third Part"
    )
    assert identity.name == "First Second Name Third Part"
    assert identity.status == "RECOGNIZED"


def test_dividendenstorno_without_original_reference_does_not_reuse_own_reference():
    document = _document(
        "comdirect\nStorno-Abrechnung Dividendengutschrift\n"
        "Verrechnung über Konto (IBAN) Valuta Zu Ihren Lasten vor Steuern\n"
        "DE00 0000 0000 0000 0000 01 EUR 13.06.2022 EUR 4,25\n"
        "Referenz-Nr. STORNO123456"
    )
    plugin = ComdirectPlugin()
    result = plugin.parse(document, plugin.detect(document)[0])
    event, = result.events
    assert event.bank_reference == "STORNO123456"
    assert event.reversal_details is not None
    assert event.reversal_details.original_reference is MissingValue.UNKNOWN
    assert not event.reversal_details.original_reference_evidence_ids


def test_dividendenstorno_names_date_of_original_credit_as_business_date():
    """0.10.6: „Storno unserer Gutschrift vom TT.MM.JJJJ“ belegt den Geschäftstag der Ursprungsgutschrift (nicht Buchungstag)."""
    document = _document(
        "comdirect\nGutschrift fälliger Wertpapier-Erträge Storno unserer Gutschrift vom 13.06.2022\n"
        "Storno-Abrechnung Dividendengutschrift\n"
        "Verrechnung über Konto (IBAN) Valuta Zu Ihren Lasten vor Steuern\n"
        "DE00 0000 0000 0000 0000 01 EUR 13.06.2022 EUR 4,25\n"
        "Referenz-Nr. STORNO123456"
    )
    plugin = ComdirectPlugin()
    result = plugin.parse(document, plugin.detect(document)[0])
    event, = result.events
    details = event.reversal_details
    assert details.original_business_date == date(2022, 6, 13)
    assert details.original_business_date_evidence_ids
    evidence = {item.evidence_id: item for item in result.evidence}
    assert "13.06.2022" in evidence[details.original_business_date_evidence_ids[0]].excerpt
    assert details.original_booking_date is MissingValue.UNKNOWN
    assert details.original_reference is MissingValue.UNKNOWN


@pytest.mark.parametrize(("account_line", "movement_line", "account_present", "missing"), [
    ("Verrechnung über Konto (IBAN) Valuta Zu Ihren Lasten vor Steuern\n",
     "EUR 13.06.2022 EUR 4,25", False, "Kontokennung"),
    ("Verrechnung über Konto (IBAN) Zu Ihren Lasten vor Steuern\n",
     "EUR 4,25", True, "Valuta oder Buchungstag"),
])
def test_dividendenstorno_cash_stays_expected_when_account_or_date_is_missing(account_line, movement_line, account_present, missing):
    document = _document("comdirect\nStorno-Abrechnung Dividendengutschrift\n" + account_line
                         + ("DE00 0000 0000 0000 0000 01 " if account_present else "") + movement_line)
    plugin = ComdirectPlugin()
    result = plugin.parse(document, plugin.detect(document)[0])
    event, = result.events
    cash, = event.cash_movements
    assert cash.status.value == "EXPECTED"
    issue = next(item for item in result.issues if item.code == "COMDIRECT_REVERSAL_CASH_UNCONFIRMED")
    assert missing in issue.message
    assert issue.evidence_id


def test_wkn_only_block_is_partial_and_does_not_invent_an_isin():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 716460 SAP SE\n"
        "STK 1,000 Inhaber-Aktien"
    )
    assert identity.status == "PARTIAL"
    assert (identity.wkn, identity.isin, identity.name) == ("716460", None, "SAP SE")


def test_isin_only_block_is_recognized_without_inventing_a_wkn():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 DE0007164600 SAP SE\n"
        "STK 1,000 Inhaber-Aktien"
    )
    assert identity.status == "RECOGNIZED"
    assert (identity.wkn, identity.isin) == (None, "DE0007164600")


def test_block_without_identifiers_is_not_found():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 Unbekannter Fonds\n"
        "STK 1,000 Inhaber-Anteile"
    )
    assert identity.status == "NOT_FOUND"
    assert (identity.name, identity.wkn, identity.isin) == (None, None, None)


def test_invalid_isin_checksum_is_reported_as_invalid():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 Generic Fund 123456\n"
        "STK 1,000 Accumulating Shares DE000A1B2C34"
    )
    assert identity.status == "INVALID"
    assert identity.isin is None


def test_multiple_distinct_wkns_are_ambiguous():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 First Fund 123456 654321\n"
        "STK 1,000 First Shares DE000A1B2C35"
    )
    assert identity.status == "AMBIGUOUS"


def test_multiple_distinct_isins_are_ambiguous():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 First Fund 123456\n"
        "STK 1,000 DE0007164600 DE000A0H0744"
    )
    assert identity.status == "AMBIGUOUS"


def test_repeated_identical_wkn_is_not_ambiguous():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 716460 SAP SE\n"
        "STK 1,000 716460 DE0007164600 Inhaber-Aktien"
    )
    assert identity.status == "RECOGNIZED"
    assert identity.wkn == "716460"


def test_wkn_inside_isin_is_not_extracted_as_separate_identifier():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 DE0007164600 SAP SE\n"
        "STK 1,000 Inhaber-Aktien"
    )
    assert identity.wkn is None
    assert identity.isin == "DE0007164600"


def test_isin_embedded_in_a_longer_digit_run_is_rejected():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 123456 Fund\n"
        "STK 1,000 12345DE000A0H0744Inhaber"
    )
    assert identity.isin is None
    assert identity.status == "PARTIAL"


def test_purchase_block_with_name_before_identifiers_is_recognized():
    identity = _identity(
        "Wertpapier-Bezeichnung WPKNR/ISIN\n"
        "Lang & Schwarz AG LS9AVX\n"
        "O.END 13(13/unl.) WFUMBRELLA DE000LS9AVX3"
    )
    assert identity.status == "RECOGNIZED"
    assert (identity.wkn, identity.isin) == ("LS9AVX", "DE000LS9AVX3")
    assert identity.name == "Lang & Schwarz AG O.END 13(13/unl.) WFUMBRELLA"


def test_legal_suffix_se_is_not_removed_as_country_prefix():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 123456 Some Company SE\n"
        "STK 1,000 Shares SE0000108656"
    )
    assert identity.isin == "SE0000108656"
    assert identity.name == "Some Company SE Shares"


def test_unrelated_six_digit_number_outside_the_block_is_ignored():
    identity = _identity(
        "Konto 123456\n"
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 Unbekannter Fonds\n"
        "STK 1,000 Inhaber-Anteile\n"
        "Referenz 716460"
    )
    assert identity.status == "NOT_FOUND"
    assert (identity.wkn, identity.isin) == (None, None)


def test_spaced_glyph_name_is_repaired_around_glued_isin():
    identity = _identity(
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 Example-ETF A1B2C3\n"
        "STK 1,000 I n h a b e r - A n t e i l e o . N . DE000A1B2C35"
    )
    assert identity.name == "Example-ETF Inhaber-Anteile o.N."
    assert identity.isin == "DE000A1B2C35"


def test_tuple_api_remains_compatible():
    text = (
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 12.06.2026 A0H074iSh.DJ Asia Pa.S.D.50 U.ETF DE\n"
        "STK 26,122 DE000A0H0744Inhaber-Anteile"
    )
    assert extract_comdirect_security_identity(text) == (
        "iSh.DJ Asia Pa.S.D.50 U.ETF Inhaber-Anteile",
        "A0H074",
        "DE000A0H0744",
    )


def test_dividend_parses_glued_identity_without_missing_issue():
    text = _dividend(
        "per 12.06.2026 A0H074iSh.DJ Asia Pa.S.D.50 U.ETF DE\n"
        "STK 26,122 DE000A0H0744Inhaber-Anteile"
    )
    plugin = ComdirectPlugin()
    document = _document(text)
    result = plugin.parse(document, plugin.detect(document)[0])
    event = result.events[0]
    assert event.kind == "DIVIDEND"
    assert (event.security_name, event.security_wkn, event.security_isin) == (
        "iSh.DJ Asia Pa.S.D.50 U.ETF Inhaber-Anteile",
        "A0H074",
        "DE000A0H0744",
    )
    assert not any(issue.code == "COMDIRECT_SECURITY_MISSING" for issue in result.issues)
    assert not event.trades and not event.security_movements


def test_dividend_with_wkn_only_has_identity_and_no_missing_issue():
    text = _dividend(
        "per 01.02.2025 716460 SAP SE\n"
        "STK 1,000 Inhaber-Aktien"
    )
    plugin = ComdirectPlugin()
    document = _document(text)
    result = plugin.parse(document, plugin.detect(document)[0])
    event = result.events[0]
    assert event.security_wkn == "716460"
    assert str(event.security_isin) == "UNKNOWN"
    assert not any(issue.code == "COMDIRECT_SECURITY_MISSING" for issue in result.issues)


def test_dividend_with_isin_only_has_identity_and_no_missing_issue():
    text = _dividend(
        "per 01.02.2025 DE0007164600 SAP SE\n"
        "STK 1,000 Inhaber-Aktien"
    )
    plugin = ComdirectPlugin()
    document = _document(text)
    result = plugin.parse(document, plugin.detect(document)[0])
    event = result.events[0]
    assert event.security_isin == "DE0007164600"
    assert str(event.security_wkn) == "UNKNOWN"
    assert not any(issue.code == "COMDIRECT_SECURITY_MISSING" for issue in result.issues)


def test_ambiguous_identity_creates_warning_and_no_auto_assignment():
    text = _dividend(
        "per 01.02.2025 123456 First Fund 654321\n"
        "STK 1,000 DE0007164600 DE000A0H0744"
    )
    plugin = ComdirectPlugin()
    document = _document(text)
    result = plugin.parse(document, plugin.detect(document)[0])
    event = result.events[0]
    assert any(issue.code == "COMDIRECT_SECURITY_AMBIGUOUS" for issue in result.issues)
    assert str(event.security_isin) == "UNKNOWN"


def test_invalid_identity_creates_warning_and_no_auto_assignment():
    text = _dividend(
        "per 01.02.2025 123456 Generic Fund\n"
        "STK 1,000 DE000A1B2C34Accumulating Shares"
    )
    plugin = ComdirectPlugin()
    document = _document(text)
    result = plugin.parse(document, plugin.detect(document)[0])
    event = result.events[0]
    assert any(issue.code == "COMDIRECT_SECURITY_INVALID" for issue in result.issues)
    assert str(event.security_isin) == "UNKNOWN"


def test_dividend_identity_evidence_uses_the_real_source_page():
    page1 = "comdirect\nAbrechnung Dividendengutschrift\nDepotnummer: 12345"
    page2 = (
        "Depotbestand Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 12.06.2026 A0H074iSh.DJ Asia Pa.S.D.50 U.ETF DE\n"
        "STK 26,122 DE000A0H0744Inhaber-Anteile\n"
        "zahlbar ab 15.06.2026\nZu Ihren Gunsten EUR 12,46"
    )
    plugin = ComdirectPlugin()
    document = _document(page1, page2)
    result = plugin.parse(document, plugin.detect(document)[0])
    event = result.events[0]
    evidence = {item.evidence_id: item for item in result.evidence}
    identity_evidence = [evidence[item] for item in event.security_identity_evidence_ids]
    assert {item.page_number for item in identity_evidence} == {2}
    assert any(item.field == "security_name" and "A0H074iSh.DJ" in item.excerpt for item in identity_evidence)


def test_investment_tax_notice_keeps_security_identity_and_evidence():
    page1 = (
        "comdirect\nSteuerliche Behandlung: Investment-Ausschüttung\n"
        "Depotnummer: 123456\nBruttoertrag EUR 5,00\n"
        "Kapitalertragsteuer EUR 1,00\nSteuerbemessungsgrundlage EUR 4,00"
    )
    page2 = (
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "iShares MSCI World A0H074\n"
        "Inhaber-Anteile DE000A0H0744\nSTK 16,471"
    )
    plugin = ComdirectPlugin()
    document = _document(page1, page2)
    result = plugin.parse(document, plugin.detect(document)[0])
    event = result.events[0]
    evidence = {item.evidence_id: item for item in result.evidence}
    identity_evidence = [evidence[item] for item in event.security_identity_evidence_ids]

    assert event.kind == "TAX_NOTICE"
    assert (event.security_name, event.security_wkn, event.security_isin) == (
        "iShares MSCI World Inhaber-Anteile",
        "A0H074",
        "DE000A0H0744",
    )
    assert event.tax_events[0].isin == "DE000A0H0744"
    assert {item.page_number for item in identity_evidence} == {2}
    assert {item.field for item in identity_evidence} == {"security_name", "security_wkn", "security_isin"}
    assert not event.cash_movements
    assert not event.security_movements


def test_tax_notice_does_not_restore_isin_rejected_as_ambiguous():
    page1 = "comdirect\nSteuerliche Behandlung: Inländische Dividende\nDepotnummer: 123456"
    page2 = (
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 716460 SAP SE\n"
        "STK 1,000 DE0007164600 Inhaber-Aktien\n"
        "Weitere Position DE000A0H0744\n"
        "Kapitalertragsteuer EUR 1,00"
    )
    plugin = ComdirectPlugin()
    document = _document(page1, page2)
    result = plugin.parse(document, plugin.detect(document)[0])
    event = result.events[0]

    assert event.tax_events[0].isin is None
    assert str(event.security_isin) == "NOT_FOUND"
    assert "COMDIRECT_SECURITY_AMBIGUOUS" in {issue.code for issue in result.issues}
    evidence = {item.evidence_id: item for item in result.evidence}
    assert not any(evidence[item].field == "security_isin" for item in event.security_identity_evidence_ids)


def test_tax_notice_name_evidence_uses_page_text_when_layout_reorders_columns():
    page = (
        "comdirect\nSteuerliche Behandlung: Inländische Dividende\n"
        "Depotnummer: 123456\nWertpapier-Bezeichnung WKN/ISIN\n"
        "per 01.02.2025 716460 SAP SE\n"
        "STK 1,000 DE0007164600 Inhaber-Aktien"
    )
    layout = (
        "Wertpapier-Bezeichnung WKN/ISIN\n"
        "p er 01.02.2025 SAP SE 716460\n"
        "STK 1,000 DE0007164600 Inhaber-Aktien"
    )
    document = PdfDocument(
        "layout-identity-doc",
        "f" * 64,
        (PdfPage(1, page),),
        metadata={"text_preparation_json": json.dumps({"pages": [{"layout_text": layout}]})},
    )
    plugin = ComdirectPlugin()
    result = plugin.parse(document, plugin.detect(document)[0])
    event = result.events[0]
    evidence = {item.evidence_id: item for item in result.evidence}
    name_sources = [evidence[item] for item in event.security_identity_evidence_ids
                    if evidence[item].field == "security_name"]

    assert str(event.security_name) == "SAP SE Inhaber-Aktien"
    assert len(name_sources) == 1
    assert name_sources[0].excerpt in page
    assert "p er 01.02.2025" not in name_sources[0].excerpt


def test_conflicting_isin_elsewhere_in_document_is_ambiguous():
    text = _dividend(
        "per 01.02.2025 716460 SAP SE\n"
        "STK 1,000 DE0007164600 Inhaber-Aktien",
        extra="Weitere Position DE000A0H0744\n",
    )
    plugin = ComdirectPlugin()
    document = _document(text)
    result = plugin.parse(document, plugin.detect(document)[0])
    event = result.events[0]
    assert event.security_isin == "UNKNOWN"
    assert any(issue.code == "COMDIRECT_SECURITY_AMBIGUOUS" for issue in result.issues)


def test_existing_standard_fixture_is_unchanged():
    identity = _identity(
        "Wertpapier-Bezeichnung   WKN/ISIN\n"
        "per 01.02.2025  Example-ETF  A1B2C3\n"
        "STK 1,000  I n h a b e r - A n t e i l e o . N .  DE000A1B2C35"
    )
    assert (identity.name, identity.wkn, identity.isin) == (
        "Example-ETF Inhaber-Anteile o.N.",
        "A1B2C3",
        "DE000A1B2C35",
    )
    assert identity.status == "RECOGNIZED"


def _sale_tax_notice(treatment):
    page1 = (
        f"comdirect\nSteuerliche Behandlung: {treatment}\n"
        "Stk. -16,471 iShares MSCI World , WKN / ISIN: A0H074 / DE000A0H0744\n"
        "Depotnummer: 123456\nZu Ihren Gunsten vor Steuern:\nEUR 0,00\n"
        "Gestundete Steuerbemessungsgrundlage (1)\nEUR 123,45\n"
        "Kapitalertragsteuer\nEUR 0,00\nSolidaritätszuschlag\nEUR 0,00\nKirchensteuer\nEUR 0,00\n"
        "Zu Ihren Gunsten nach Steuern:\nEUR 0,00"
    )
    page2 = "fiktiver Veräußerungserlös aus Anschaffungsvorgängen\nfiktives Veräußerungsergebnis"
    plugin = ComdirectPlugin()
    document = _document(page1, page2)
    detection = plugin.detect(document)[0]
    return detection, plugin.parse(document, detection)


def test_422_fictional_fund_sale_is_a_tax_notice_without_cash_or_quantity():
    detection, result = _sale_tax_notice("Fiktiver Verkauf Investmentfonds w. Investmentsteuerref.")
    assert (detection.plugin_id, detection.handler_id) == ("user.comdirect-ertraege", "verkauf_investmentfonds_steuer")
    event, = result.events
    assert event.kind == "TAX_NOTICE"
    assert not event.cash_movements and not event.security_movements and not event.trades
    tax, = event.tax_events
    assert tax.kind == "FICTIONAL_SALE"
    assert tax.isin == "DE000A0H0744"
    assert tax.taxable_amount == Decimal("123.45")
    assert {component.kind: component.amount for component in tax.components}["CAPITAL_GAINS_TAX"] == Decimal("0.00")


def test_422_reversal_and_real_sale_notices_are_distinguished():
    for treatment, expected in (
        ("Storno - Fiktiver Verkauf Investmentfonds w. Investmentsteuerref.", "FICTIONAL_SALE_REVERSAL"),
        ("Fiktiver Verkauf wegen steuerfr. Fusion und neuen Anlagebed. vom 01.02.2019", "FICTIONAL_SALE"),
        ("Verkauf Investmentfonds Nr. 12345 vom 01.02.2021", "SALE"),
        ("Storno - Verkauf Investmentfonds Nr. 12345 vom 01.02.2021", "SALE_REVERSAL"),
    ):
        detection, result = _sale_tax_notice(treatment)
        assert detection.handler_id == "verkauf_investmentfonds_steuer", treatment
        event, = result.events
        assert (event.kind, event.tax_events[0].kind) == ("TAX_NOTICE", expected), treatment
        assert not event.cash_movements and not event.security_movements, treatment


def test_422_real_sale_settlement_title_stays_with_sale_handler():
    plugin = ComdirectPlugin()
    document = _document("comdirect\nWertpapierverkauf\nDepotnummer: 123456", "Stk. 1,000 Fonds , WKN / ISIN: A0H074 / DE000A0H0744")
    assert plugin.detect(document)[0].handler_id == "wertpapierverkauf"
