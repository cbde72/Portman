from pathlib import Path
from decimal import Decimal

from portman_parsers.api import CashStatus, MissingValue, PdfDocument, PdfPage
from portman_parsers.plugins import FnzFinvestoPlugin
from portman_parsers.validation import validate_parsed_document

FIXTURES = Path(__file__).parents[1] / "fixtures" / "fnz"


def document(name):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return PdfDocument("doc-" + name, "a" * 64, (PdfPage(1, text),), name)


def test_turnover_detects_and_parses_dividend_reinvestment_and_buy():
    plugin = FnzFinvestoPlugin(); source = document("turnover.txt")
    detection = plugin.detect(source)[0]
    result = plugin.parse(source, detection)
    assert detection.handler_id == "umsatzabrechnung"
    assert [event.kind for event in result.events] == ["DIVIDEND", "REINVESTMENT", "BUY"]
    assert all(m.status is CashStatus.EXPECTED for e in result.events for m in e.cash_movements)
    assert all(m.account_id is None for e in result.events for m in e.cash_movements)
    assert result.events[2].fee_events[0].subcategory == "transaction_fee"
    assert not result.events[0].security_movements
    assert result.events[1].security_movements[0].quantity == Decimal("0.100")
    assert result.depot_snapshots[0].total_value.value == 560
    assert not validate_parsed_document(result)


def test_dividend_and_reinvestment_are_two_linked_economic_effects_not_actual_cash():
    result = FnzFinvestoPlugin().parse(document("turnover.txt"),
                                       FnzFinvestoPlugin().detect(document("turnover.txt"))[0])
    dividend, reinvestment = result.events[:2]
    assert dividend.cash_movements[0].amount == 10
    assert reinvestment.cash_movements[0].amount == -10
    assert sum((e.cash_movements[0].amount for e in (dividend, reinvestment)), 0) == 0


def test_depot_statement_creates_snapshot_without_transactions():
    plugin = FnzFinvestoPlugin(); source = document("depot_statement.txt")
    result = plugin.parse(source, plugin.detect(source)[0])
    assert not result.events
    assert len(result.depot_snapshots) == 1
    assert result.depot_snapshots[0].positions[0].quantity.value == Decimal("5.600")
    assert result.depot_snapshots[0].total_value.value == 560


def test_unknown_settlement_account_is_not_invented():
    plugin = FnzFinvestoPlugin(); source = document("turnover.txt")
    result = plugin.parse(source, plugin.detect(source)[0])
    assert not result.accounts
    assert not result.depot_account_links


def test_foreign_currency_tax_components_reconcile_to_documented_total():
    text = (FIXTURES / "turnover.txt").read_text(encoding="utf-8")
    text = text.replace("DE0008474511 5,000 2,0000 USD 10,00 USD", "DE0008474511 5,000 0,5960 USD 2,98 USD", 1)
    text = text.replace(
        "Zahlungsbetrag 10,00 USD",
        "Kapitalertragsteuer Solidaritätszuschlag Kirchensteuer Devisenkurs abzgl. Steuern\n"
        "0,45 EUR 0,02 EUR 0,00 EUR 1,153077 0,54 USD\nZahlungsbetrag 2,44 USD", 1)
    source = PdfDocument("taxed", "b" * 64, (PdfPage(1, text),), "taxed.pdf")
    plugin = FnzFinvestoPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    dividend = result.events[0]
    assert dividend.cash_movements[0].amount == Decimal("2.44")
    assert dividend.tax_events[0].actually_withheld_tax == Decimal("0.54")
    assert [(item.kind, item.amount, item.currency) for item in dividend.tax_events[0].components] == [
        ("CAPITAL_GAINS_TAX", Decimal("0.52"), "USD"),
        ("SOLIDARITY_SURCHARGE", Decimal("0.02"), "USD"),
        ("CHURCH_TAX", Decimal("0.00"), "USD"),
    ]


def test_vertical_depot_position_and_evidence_page_are_preserved():
    text = """FNZ Bank SE
Depotauszug für Ihr finvesto Depot bei der FNZ Bank
Depot-Nr. 12345678901
Bestand
Depotpositionen
02
DE0008474511
5
,600
100
,0000 USD
30.09.2026
1
,0000
560
,00 EUR
"""
    source = PdfDocument("vertical", "c" * 64, (PdfPage(1, "Hinweis"), PdfPage(2, text)), "vertical.pdf")
    plugin = FnzFinvestoPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    position = result.depot_snapshots[0].positions[0]
    assert (position.quantity.value, position.price.value, position.market_value.value) == (
        Decimal("5.600"), Decimal("100.0000"), Decimal("560.00"))
    assert result.depots[0].depot_number.page_number == 2
    assert position.quantity.page_number == 2
    assert all(item.page_number == 2 for item in result.evidence)


def test_transaction_evidence_uses_actual_page_and_trade_date_is_not_booking_date():
    text = (FIXTURES / "turnover.txt").read_text(encoding="utf-8")
    split = text.index("Wiederanlage")
    first, second = text[:split], text[split:].replace(
        "Buchungsdatum 22.12.2025", "Buchungsdatum 23.12.2025", 1)
    source = PdfDocument("pages", "d" * 64, (PdfPage(1, first), PdfPage(2, second)), "pages.pdf")
    plugin = FnzFinvestoPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    reinvestment = result.events[1]
    assert reinvestment.event_date.isoformat() == "2025-12-23"
    assert reinvestment.trades[0].trade_date.isoformat() == "2025-12-22"
    assert all(next(item for item in result.evidence if item.evidence_id == evidence_id).page_number == 2
               for evidence_id in reinvestment.evidence_ids)


def test_dividends_for_different_securities_are_not_possible_duplicates():
    source = document("turnover.txt")
    plugin = FnzFinvestoPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    dividend = result.events[0]
    other = type(dividend)(**{name: ("DE000A0BBBB1" if name == "security_isin" else getattr(dividend, name))
                              for name in dividend.__dataclass_fields__})
    from portman_parsers.validation.references import possible_duplicate_events
    assert not possible_duplicate_events((dividend, other))


# --- Parserauftrag 4.34: Referenz, Zahlungsweg, Wiederanlage-Paar, Entgelttabelle, Konto flex ---

VL_TURNOVER = """FNZ Bank SE
Umsatzabrechnung für Ihr finvesto Depot bei der FNZ Bank
Depot-Nr. 12345678901
Kauf 40,00 EUR mit Kursdatum 25.10.2023 in Depotposition 12345678901.02
Beispielfonds
Ref. Nr. 30001/2023, Buchungsdatum 26.10.2023
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
DE0008474511 0,117702 355,0000 USD 1,0444 39,92 EUR
vermögenswirksame Leistungen
gezahlte Devisenkursmarge 0,18 EUR bei einem Mittelkurs von 1,0480 EUR/USD (im Devisenkurs enthalten)
Belastete Entgelte zzgl. Entgelte
Summe 0,08 EUR
Zahlungsbetrag aus Überweisung 40,00 EUR
Entgelte Betrag offene Forderung belasteter Betrag
ETF-Transaktionsentgelt 0,08 EUR 0,00 EUR 0,08 EUR
Summe der belasteten Entgelte 0,08 EUR
Kauf 40,00 EUR mit Kursdatum 30.11.2023 in Depotposition 12345678901.02
Beispielfonds
Ref. Nr. 30002/2023, Buchungsdatum 01.12.2023
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
DE0008474511 0,111184 389,0000 USD 1,0834 39,92 EUR
Zahlungsbetrag aus Überweisung 40,00 EUR
Entgelte Betrag offene Forderung belasteter Betrag
ETF-Transaktionsentgelt 0,08 EUR 0,00 EUR 0,08 EUR
Bestand der Depotpositionen mit Umsatz nach Verbuchung
02 DE0008474511 5,600 100,0000 USD 01.12.2023 1,0000 560,00 EUR
vermögenswirksame Leistungen
Depotgesamtwert 560,00 EUR
"""


def parse_text(text, name="synthetic.pdf"):
    source = PdfDocument("doc-" + name, "e" * 64, (PdfPage(1, text),), name)
    plugin = FnzFinvestoPlugin()
    return plugin.parse(source, plugin.detect(source)[0])


def test_vl_buy_carries_reference_external_route_purpose_and_charged_fee():
    from portman_parsers.api import CashSettlementRoute, FeeEffect
    result = parse_text(VL_TURNOVER)
    first, second = result.events
    assert [(e.bank_reference, e.bank_reference_status) for e in result.events] == [
        ("30001/2023", "RECOGNIZED"), ("30002/2023", "RECOGNIZED")]
    assert all(e.bank_reference_evidence_ids for e in result.events)
    cash = first.cash_movements[0]
    assert (cash.amount, cash.status, cash.account_id) == (Decimal("-40.00"), CashStatus.EXPECTED, None)
    assert cash.settlement_route is CashSettlementRoute.EXTERNAL_TRANSFER and cash.settlement_route_evidence_ids
    assert first.purpose == "vermögenswirksame Leistungen"
    # VL-Hinweis aus dem Bestandsabschnitt gehört nicht zum zweiten Kauf.
    assert second.purpose is MissingValue.UNKNOWN
    fees = {(f.subcategory, f.effect): f.amount for f in first.fee_events}
    assert fees == {("transaction_fee", FeeEffect.INCLUDED_IN_SETTLEMENT): Decimal("0.08"),
                    ("fx_margin", FeeEffect.INFORMATIONAL): Decimal("0.18")}
    assert not [issue for issue in result.issues if issue.code.startswith("FNZ_")]
    assert not validate_parsed_document(result)


def test_dividend_and_reinvestment_reference_each_other_as_reinvestment_route():
    from portman_parsers.api import CashSettlementRoute
    dividend, reinvestment, _buy = parse_text((FIXTURES / "turnover.txt").read_text(encoding="utf-8")).events
    assert (dividend.bank_reference, dividend.related_bank_reference) == ("10001/20001", "10002/20002")
    assert (reinvestment.bank_reference, reinvestment.related_bank_reference) == ("10002/20002", "10001/20001")
    assert all(e.cash_movements[0].settlement_route is CashSettlementRoute.REINVESTMENT for e in (dividend, reinvestment))
    assert dividend.related_bank_reference_evidence_ids and reinvestment.related_bank_reference_evidence_ids


def test_missing_or_mismatching_reinvestment_link_is_an_error():
    text = (FIXTURES / "turnover.txt").read_text(encoding="utf-8")
    missing = parse_text(text.replace(
        "Wiederanlage Fondsertrag erfolgt aus Depotposition 12345678901.02 mit Ref. Nr. 10001/20001\n", ""))
    assert ("FNZ_REINVESTMENT_LINK", "ERROR") in {(i.code, i.severity.value) for i in missing.issues}
    wrong = parse_text(text.replace("mit Ref. Nr. 10002/20002", "mit Ref. Nr. 99999/20002"))
    assert any(i.code == "FNZ_REINVESTMENT_LINK" and "keinen passenden" in i.message for i in wrong.issues)
    amount = parse_text(text.replace("DE0008474511 0,100 100,0000 USD 10,00 USD\nZahlungsbetrag 10,00 USD",
                                     "DE0008474511 0,090 100,0000 USD 9,00 USD\nZahlungsbetrag 9,00 USD"))
    assert any(i.code == "FNZ_REINVESTMENT_LINK" and "weicht ab" in i.message for i in amount.issues)


def test_open_fee_is_informational_and_not_part_of_settlement():
    from portman_parsers.api import FeeEffect
    text = VL_TURNOVER.replace("39,92 EUR\nvermögenswirksame", "39,96 EUR\nvermögenswirksame", 1).replace(
        "ETF-Transaktionsentgelt 0,08 EUR 0,00 EUR 0,08 EUR\nSumme",
        "ETF-Transaktionsentgelt 0,08 EUR 0,04 EUR 0,04 EUR\nSumme", 1)
    result = parse_text(text)
    fees = {(f.subcategory, f.effect): f.amount for f in result.events[0].fee_events}
    assert fees[("transaction_fee", FeeEffect.INCLUDED_IN_SETTLEMENT)] == Decimal("0.04")
    assert fees[("transaction_fee_open", FeeEffect.INFORMATIONAL)] == Decimal("0.04")
    assert any(i.code == "FNZ_FEE_OPEN" and i.severity.value == "WARNING" for i in result.issues)


def test_fee_table_sum_mismatch_is_an_error():
    text = VL_TURNOVER.replace("ETF-Transaktionsentgelt 0,08 EUR 0,00 EUR 0,08 EUR\nSumme",
                               "ETF-Transaktionsentgelt 0,08 EUR 0,01 EUR 0,08 EUR\nSumme", 1)
    assert any(i.code == "FNZ_FEE_TABLE_MISMATCH" for i in parse_text(text).issues)


def test_sale_route_and_account_stay_unknown_without_evidence():
    text = VL_TURNOVER.replace("Kauf 40,00 EUR mit Kursdatum 30.11.2023", "Verkauf 40,00 EUR mit Kursdatum 30.11.2023").replace(
        "0,111184 389,0000 USD 1,0834 39,92 EUR\nZahlungsbetrag aus Überweisung 40,00 EUR",
        "0,111184 389,0000 USD 1,0834 40,08 EUR\nZahlungsbetrag 40,00 EUR")
    sale = parse_text(text).events[1]
    assert sale.kind == "SELL"
    assert sale.cash_movements[0].amount == Decimal("40.00")
    assert sale.cash_movements[0].settlement_route is MissingValue.UNKNOWN
    assert sale.cash_movements[0].account_id is None


KONTO_FLEX = """Diese Mitteilung wird nicht unterschrieben.
finvesto, 80218 München
Kontoauszug für Ihr finvesto Konto flex
Kontostand alt:
01.07.2024 0,00 EUR
Buchungstag Belegnummer Valuta Buchungstext/Zahlungsinformation Betrag Währung
Kontostand neu:
20.09.2024 0,00 EUR
IBAN: DE00 1234 5678 9012 3456 78, BIC: TESTDEMMXXX
Des Weiteren erfolgt die Gutschrift von Lastschriften zugunsten des Kontos bei der FNZ Bank.
"""


def test_konto_flex_statement_without_bookings_yields_account_and_balances():
    source = PdfDocument("flex", "f" * 64, (PdfPage(1, KONTO_FLEX),), "flex.pdf")
    plugin = FnzFinvestoPlugin()
    detection = plugin.detect(source)[0]
    result = plugin.parse(source, detection)
    assert detection.handler_id == "kontoauszug"
    assert not result.events and not result.depots
    assert result.accounts[0].iban.value == "DE00123456789012345678"
    assert [(b.balance_type.value, b.amount.value) for b in result.account_balances] == [
        ("opening", Decimal("0.00")), ("closing", Decimal("0.00"))]
    assert not validate_parsed_document(result)


def test_konto_flex_statement_with_booking_lines_is_not_guessed():
    import pytest
    from portman_parsers.plugins.fnz_finvesto import FnzFinvestoParseError
    text = KONTO_FLEX.replace("Währung\nKontostand neu:",
                              "Währung\n02.08.2024 4711 02.08.2024 Gutschrift 10,00 EUR\nKontostand neu:")
    source = PdfDocument("flex2", "f" * 64, (PdfPage(1, text),), "flex2.pdf")
    plugin = FnzFinvestoPlugin()
    with pytest.raises(FnzFinvestoParseError):
        plugin.parse(source, plugin.detect(source)[0])


def test_new_fields_survive_json_and_legacy_payload_gets_unknown_defaults():
    import json
    from portman_parsers.api import normalize_result_payload
    payload = json.loads(parse_text((FIXTURES / "turnover.txt").read_text(encoding="utf-8")).to_json())
    assert payload["schema_version"] == "1.19.0"
    assert payload["events"][0]["related_bank_reference"] == "10002/20002"
    assert payload["events"][0]["cash_movements"][0]["settlement_route"] == "REINVESTMENT"
    legacy = normalize_result_payload({"schema_version": "1.17.0", "events": [{"cash_movements": [{}]}]})
    assert legacy["events"][0]["related_bank_reference"] == "UNKNOWN"
    assert legacy["events"][0]["cash_movements"][0]["settlement_route"] == "UNKNOWN"
    assert legacy["events"][0]["cash_movements"][0]["settlement_route_evidence_ids"] == []
