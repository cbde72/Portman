from decimal import Decimal
from pathlib import Path

import pytest

from portman_parsers.api import AccountType, MissingValue, PdfDocument, PdfPage
from portman_parsers.plugins import BankOfScotlandPlugin
from portman_parsers.plugins.bank_of_scotland import BankOfScotlandParseError


TEXT = (Path(__file__).parents[1] / "fixtures" / "bank_of_scotland" /
        "tagesgeld_statement.txt").read_text(encoding="utf-8")


def document(text=TEXT, pages=None):
    pages = pages or (PdfPage(1, text, "synthetic#1"),)
    return PdfDocument("doc-bos", "synthetic-hash", pages, "synthetic.pdf")


def parse(text=TEXT, pages=None):
    plugin = BankOfScotlandPlugin(); doc = document(text, pages)
    detection = plugin.detect(doc)[0]
    return plugin.parse(doc, detection)


def test_tagesgeld_statement_end_to_end():
    result = parse()
    assert result.accounts[0].account_type.value == AccountType.TAGESGELD
    assert result.accounts[0].holder_name.value == "Erika Mustermann"
    assert [item.amount.value for item in result.account_balances] == [Decimal("1000.00"), Decimal("907.36")]
    assert sum((item.cash_movements[0].amount for item in result.events), Decimal()) == Decimal("-92.64")
    assert all(item.cash_movements[0].status_evidence_ids == item.cash_movements[0].evidence_ids
               for item in result.events)
    assert not result.issues


def test_interest_and_tax_components_are_separate_economic_events():
    result = parse()
    assert [item.kind for item in result.events] == ["TRANSFER", "INTEREST_CREDIT", "TAX_DEBIT", "TAX_DEBIT"]
    assert result.events[1].cash_movements[0].amount == Decimal("10.00")
    assert {item.tax_events[0].kind for item in result.events[2:]} == {
        "capital_gains_tax", "solidarity_surcharge"}


def test_fee_debit_and_refund_are_modeled():
    text = TEXT.replace(
        "31.12.2026 31.12.2026 Solidaritätszuschlag 0,14",
        "30.12.2026 30.12.2026 Bankentgelt 1,00\n31.12.2026 31.12.2026 Gebührenerstattung 1,00\n31.12.2026 31.12.2026 Solidaritätszuschlag 0,14")
    text = text.replace("Buchungstag Wertstellung Beschreibung Soll Haben",
                        "Buchungstag\tWertstellung\tBeschreibung\tSoll\tHaben")
    text = text.replace("30.12.2026 30.12.2026 Bankentgelt 1,00",
                        "30.12.2026\t30.12.2026\tBankentgelt\t1,00\t")
    text = text.replace("31.12.2026 31.12.2026 Gebührenerstattung 1,00",
                        "31.12.2026\t31.12.2026\tGebührenerstattung\t\t1,00")
    result = parse(text)
    fees = [fee for event in result.events for fee in event.fee_events]
    assert [item.effect.value for item in fees] == ["ACTUAL_BOOKED", "REFUND"]


def test_festgeld_is_supported_when_explicitly_printed():
    result = parse(TEXT.replace("Tagesgeld", "Festgeld"))
    assert result.accounts[0].account_type.value == AccountType.FESTGELD


def test_balance_difference_is_reported_without_correction_booking():
    result = parse(TEXT.replace("Neuer Saldo: 907,36", "Neuer Saldo: 908,36"))
    assert {item.code for item in result.issues} == {"BALANCE_MISMATCH"}
    assert len(result.events) == 4


def test_festgeld_statement_without_movements_is_valid_when_balances_match():
    start = TEXT.index("01.12.2026")
    end = TEXT.index("Gesamtsummen")
    text = TEXT[:start] + TEXT[end:]
    text = text.replace("Tagesgeld", "Festgeld").replace("907,36", "1.000,00").replace(
        "Gesamtsummen in Euro: 102,64 10,00", "Gesamtsummen in Euro: 0,00 0,00")
    result = parse(text)
    assert result.events == ()
    assert result.accounts[0].account_type.value == AccountType.FESTGELD
    assert [balance.amount.value for balance in result.account_balances] == [Decimal("1000.00"), Decimal("1000.00")]
    assert isinstance(result.account_balances[0].as_of.value, MissingValue)
    assert result.issues == ()


def test_booking_split_over_multiple_pdf_text_lines_is_reconstructed():
    text = TEXT.replace(
        "01.12.2026 01.12.2026 Überweisung 100,00",
        "01.12.2026 01.12.2026\nÜberweisung\n100,00 Seite 1 von 2",
    )
    result = parse(text)
    assert not result.issues
    assert [event.cash_movements[0].amount for event in result.events] == [
        Decimal("-100.00"), Decimal("10.00"), Decimal("-2.50"), Decimal("-0.14")]


def test_festgeld_statement_without_movements_still_checks_balance_difference():
    start = TEXT.index("01.12.2026")
    end = TEXT.index("Gesamtsummen")
    text = TEXT[:start] + TEXT[end:]
    text = text.replace("907,36", "1.001,00").replace("Gesamtsummen in Euro: 102,64 10,00", "Gesamtsummen in Euro: 0,00 0,00")
    result = parse(text)
    assert result.events == ()
    assert [issue.code for issue in result.issues] == ["BALANCE_MISMATCH"]


def test_missing_account_data_is_rejected():
    text = "\n".join(line for line in TEXT.splitlines()
                     if not line.startswith(("Kontonummer:", "IBAN:")))
    with pytest.raises(BankOfScotlandParseError, match="Kontonummer"):
        parse(text)


def test_unknown_layout_is_not_detected():
    assert BankOfScotlandPlugin().detect(document("Bank of Scotland unknown")) == ()


def test_mult_page_statement_preserves_page_evidence():
    lines = TEXT.splitlines(); split = next(i for i, line in enumerate(lines) if line.startswith("31.12.2026"))
    header = "Buchungstag Wertstellung Beschreibung Soll Haben"
    pages = (PdfPage(1, "\n".join(lines[:split]), "p1"),
             PdfPage(2, header + "\n" + "\n".join(lines[split:]), "p2"))
    result = parse(pages=pages)
    assert {item.page_number for item in result.evidence if item.field == "booking"} == {1, 2}


def test_reimport_is_deterministic():
    assert parse().to_json() == parse().to_json()


def test_labeled_counterparty_purpose_and_explicit_rate_are_row_scoped():
    marked = TEXT.replace(
        "Überweisung 100,00",
        "Überweisung 1 USD = 0,923456 EUR Auftraggeber: Beispiel GmbH "
        "Verwendungszweck: Rechnung 42 100,00",
    )
    result = parse(marked)
    first, second = result.events[:2]
    assert first.counterparty == "Beispiel GmbH"
    assert first.purpose == "Rechnung 42"
    assert first.exchange_rates[0].rate == Decimal("0.923456")
    assert first.exchange_rates[0].base_currency == "USD"
    assert first.exchange_rates[0].quote_currency == "EUR"
    assert first.exchange_rates[0].evidence_ids
    assert first.counterparty_evidence_ids and first.purpose_evidence_ids
    evidence_by_id = {item.evidence_id: item for item in result.evidence}
    assert evidence_by_id[first.counterparty_evidence_ids[0]].field == "counterparty"
    assert evidence_by_id[first.purpose_evidence_ids[0]].field == "purpose"
    assert evidence_by_id[first.exchange_rates[0].evidence_ids[0]].field == "exchange_rate"
    assert second.counterparty is MissingValue.UNKNOWN
    assert second.purpose is MissingValue.UNKNOWN
    assert second.exchange_rates == ()


def test_ambiguous_labeled_counterparties_are_not_selected():
    marked = TEXT.replace(
        "Überweisung 100,00",
        "Überweisung Auftraggeber: Eins GmbH Empfänger: Zwei GmbH 100,00",
    )
    result = parse(marked)
    assert result.events[0].counterparty is MissingValue.UNKNOWN
    assert result.events[0].counterparty_evidence_ids == ()
    assert "COUNTERPARTY_AMBIGUOUS" in {issue.code for issue in result.issues}


def test_counterparty_and_long_purpose_are_independent_raw_values():
    purpose = "Übertrag ÄÖÜß-00042 / Rechnung 00042 " + ("Zusatztext " * 24)
    marked = TEXT.replace(
        "Überweisung 100,00",
        f"Überweisung Zahlungsempfänger: Müller & Söhne AG Verwendungszweck: {purpose}100,00",
    )
    event = parse(marked).events[0]
    assert event.counterparty == "Müller & Söhne AG"
    assert event.purpose == purpose.strip()
    assert event.exchange_rates == ()


def test_multiple_explicit_exchange_rates_are_left_unknown_with_warning():
    marked = TEXT.replace(
        "Überweisung 100,00",
        "Überweisung 1 USD = 0,923 EUR 1 GBP = 1,120 EUR 100,00",
    )
    result = parse(marked)
    assert result.events[0].exchange_rates == ()
    assert "EXCHANGE_RATE_AMBIGUOUS" in {issue.code for issue in result.issues}


def test_counterparty_and_purpose_can_be_missing_independently():
    party_only = parse(TEXT.replace(
        "Überweisung 100,00", "Überweisung Zahlungsempfänger: Beispiel AG 100,00")).events[0]
    purpose_only = parse(TEXT.replace(
        "Überweisung 100,00", "Überweisung Verwendungszweck: Rechnung 100,00")).events[0]
    assert party_only.counterparty == "Beispiel AG"
    assert party_only.purpose is MissingValue.UNKNOWN
    assert purpose_only.counterparty is MissingValue.UNKNOWN
    assert purpose_only.purpose == "Rechnung"


def test_incomplete_exchange_rate_pair_stays_unknown():
    result = parse(TEXT.replace(
        "Überweisung 100,00", "Überweisung 1 USD = 0,923456 100,00"))
    assert result.events[0].exchange_rates == ()


def test_identical_amounts_with_offsetting_signs_remain_open():
    start = TEXT.index("01.12.2026")
    end = TEXT.index("Gesamtsummen")
    text = (TEXT[:start] + "01.12.2026 01.12.2026 Buchung 50,00\n"
            + "02.12.2026 02.12.2026 Buchung 50,00\n" + TEXT[end:])
    result = parse(text.replace("907,36", "1.000,00"))
    assert [issue.code for issue in result.issues] == ["BOOKING_DIRECTION_AMBIGUOUS"]
    assert len(result.events) == 2
    assert all(event.evidence_ids and not event.cash_movements for event in result.events)


def test_long_statement_with_lost_columns_requires_review():
    start = TEXT.index("01.12.2026")
    text = TEXT[:start] + "01.12.2026 01.12.2026 Überweisung 1,00\n" * 100 + TEXT[TEXT.index("Gesamtsummen"):]
    result = parse(text.replace("907,36", "1.000,00"))
    assert [issue.code for issue in result.issues] == ["BOOKING_DIRECTION_LIMIT"]
    assert all(not event.cash_movements for event in result.events)


def test_statement_with_deposit_protection_footer_is_a_statement_bos_anbindung():
    """BoS-Anbindung (0.67.0): Der Fußtext „Weitere Informationen zur Einlagensicherung …“ machte echte Auszüge zur
    Einlagensicherungsinformation (ohne Buchungen)."""
    text = TEXT + "\nEINLAGENSICHERUNG:\nWeitere Informationen zur Einlagensicherung finden Sie auf der Website des EdB.\n"
    plugin = BankOfScotlandPlugin()
    detection, = plugin.detect(document(text))
    assert detection.handler_id == "kontoauszug"
    assert plugin.parse(document(text), detection).events
