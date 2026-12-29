from pathlib import Path
from decimal import Decimal

from datetime import date
from portman_parsers.api import CashMovementType, CashStatus, MissingValue, PdfDocument, PdfPage, SnapshotCompleteness, to_json_compatible
from portman_parsers.plugins import FnzFinvestoPlugin
from portman_parsers.validation import validate_parsed_document

FIXTURES = Path(__file__).parents[1] / "fixtures" / "fnz"


def document(name):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return PdfDocument("doc-" + name, "a" * 64, (PdfPage(1, text),), name)


def test_itemized_tax_bases_only_use_complete_dated_sections():
    source = PdfDocument("bank", "a" * 64, (PdfPage(1, """Aufstellung der steuerrelevanten Umsätze
Fondsertrag in Depotposition 12345678.02
IE0032077012 - Beispiel-Fonds
Ref. Nr. 12345/1, Buchungsdatum 19.12.2025 EUR
1,47Ausschüttung
Summe Bruttoertrag 1,47
Korrektur Veräußerungsergebnis in Depotposition 12345678.02
IE0032077012 - Beispiel-Fonds
Ref. Nr. 12346/1, Buchungsdatum 22.01.2025 EUR
Sonstige Veräußerungsgewinne -0,06
Summe Bruttoertrag -0,06
Fondsertrag in Depotposition 12345678.02
IE0032077012 - Beispiel-Fonds
Ref. Nr. 12347/1, Buchungsdatum 19.12.2025 EUR
Ausschüttung 1,47
Summe Bruttoertrag 1,48
"""),))
    rows = FnzFinvestoPlugin._itemized_tax_bases(source, 2025, lambda name, excerpt, offset: excerpt)
    assert [(row["kind"], row["reference"], row["amount"]) for row in rows] == [
        ("DIVIDEND", "12345/1", "1.47"), ("CORRECTION", "12346/1", "-0.06"),
    ]


INCOME_STATEMENT = """European Bank for Financial Services GmbH (ebase®)
Erträgnisaufstellung
für den Zeitraum 01.01.2022 - 31.12.2022
Freistellungsgründe GesamtAnlage KAP Inanspruchnahme /
Verrechnung
Verfügbar
EUR
Verlusttopf Aktien Zeile 13 0,00 0,00 0,00
Verlusttopf Sonstige Zeile 12 2,00 1,00 1,00
Sparerpauschbetrag Zeile 16 oder 17 50,00 50,00 0,00
Ausländische Quellensteuer Zeile 40 und 41 0,00 0,00 0,00
Aufstellung der steuerrelevanten Umsätze
Fondsertrag in Depotposition 12345678.02
IE0032077012 - Beispiel-Fonds
Ref. Nr. 0400000101/25032022, Buchungsdatum 25.03.2022 EUR
Ertrag KESt SolZ KiSt VVT Ausl. QueSt Betrag
Ausschüttung 0,22
Summe Bruttoertrag 0,22
Inanspruchnahme -0,22
Sparerpauschbetrag
Fondsertrag in Depotposition 12345678.02
IE0032077012
Ref. Nr. 0400000102/24062022, Buchungsdatum 24.06.2022 EUR
Ertrag KESt SolZ KiSt VVT Ausl. QueSt Betrag
Ausschüttung 0,77
Summe Bruttoertrag 0,77
Abbau VVT Sonstige -0,59
-0,18Inanspruchnahme
Sparerpauschbetrag
Entgeltbelastung Verkauf in Depotposition 12345678.01
LU0392495965 - Beispiel-ETF
Ref. Nr. 0400000103/05012022, Buchungsdatum 07.01.2022 EUR
Ertrag KESt SolZ KiSt VVT Ausl. QueSt Betrag
Aufbau VVT Sonstige 1,25
Fondsertrag in Depotposition 12345678.02
IE0032077012 - Beispiel-Fonds
Ref. Nr. 0400000104/23092022, Buchungsdatum 23.09.2022 EUR
Ertrag KESt SolZ KiSt VVT Ausl. QueSt Betrag
Ausschüttung 0,55
Summe Bruttoertrag 0,55
Inanspruchnahme -0,50
Sparerpauschbetrag
Fondsliquidation Verkauf in Depotposition 12345678.01
LU0392495965 - Beispiel-ETF
Ref. Nr. 0450000105/29122022, Buchungsdatum 30.12.2022 EUR
Ertrag KESt SolZ KiSt VVT Ausl. QueSt Betrag
Sonstige Veräußerungsgewinne 1.031,41
Summe Bruttoertrag 1.031,41
Inanspruchnahme -6,25
Sparerpauschbetrag
Seite 2 von 3
Hinweise zu der Erträgnisaufstellung für Privatanleger
Kapitalertragsteuer wird nur einbehalten, wenn …
"""


def test_income_statement_rows_prove_zero_tax_only_when_fully_covered_0_70_0():
    """0.70.0: Erträgnisaufstellung ohne Vorabpauschale – eigener Handler, Freistellungstabelle und Einzelzeilen. „Steuer 0“
    nur bei vollständiger Deckung durch Verlusttopf/Pauschbetrag bzw. reinem Verlust; Teildeckung und Liquidation nicht.
    0.70.3: Die Liquidation liefert ihre Bemessungsgrundlage (ohne „Steuer 0“)."""
    plugin = FnzFinvestoPlugin()
    source = PdfDocument("ea", "a" * 64, (PdfPage(1, INCOME_STATEMENT),), "ea.pdf")
    detection, = plugin.detect(source)
    assert detection.handler_id == "ertraegnisaufstellung"
    result = plugin.parse(source, detection)
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]
    assert result.events == () and len(result.loss_offsets) == 1
    import json
    rows = {row["reference"]: row for row in json.loads(result.attributes["itemized_tax_bases"])}
    # 0.70.3: Die Fondsliquidation zählt mit ihrer Bemessungsgrundlage (Zeile 7 der Bank), nie mit „Steuer 0“.
    assert set(rows) == {"0400000101/25032022", "0400000102/24062022", "0400000103/05012022", "0400000104/23092022",
                         "0450000105/29122022"}
    assert (rows["0450000105/29122022"]["kind"], rows["0450000105/29122022"]["amount"]) == ("SELL", "1031.41")
    assert [ref for ref, row in rows.items() if row.get("zero_tax_evidence_ids")] == [
        "0400000101/25032022", "0400000102/24062022", "0400000103/05012022"]
    assert rows["0400000103/05012022"]["amount"] == "-1.25" and rows["0400000102/24062022"]["isin"] == "IE0032077012"
    evidence = {item.evidence_id: item.excerpt for item in result.evidence}
    assert [evidence[key] for key in rows["0400000102/24062022"]["zero_tax_evidence_ids"]] == [
        "Abbau VVT Sonstige -0,59", "-0,18Inanspruchnahme"]


def test_turnover_detects_and_parses_dividend_reinvestment_and_buy():
    plugin = FnzFinvestoPlugin(); source = document("turnover.txt")
    detection = plugin.detect(source)[0]
    result = plugin.parse(source, detection)
    assert detection.handler_id == "umsatzabrechnung"
    assert [event.kind for event in result.events] == ["DIVIDEND", "REINVESTMENT", "BUY"]
    assert all(m.status is CashStatus.EXPECTED for e in result.events for m in e.cash_movements)
    assert all(m.account_id is None for e in result.events for m in e.cash_movements)
    for event in result.events[1:]:
        assert (event.trades[0].price, event.trades[0].price_currency) == (Decimal("100"), "USD")
    assert result.events[2].fee_events[0].subcategory == "transaction_fee"
    assert not result.events[0].security_movements
    assert result.events[1].security_movements[0].quantity == Decimal("0.100")
    assert result.depot_snapshots == (), "Umsatzabrechnung enthält nur die betroffene Position, keinen vollständigen Depotbestand"
    assert not validate_parsed_document(result)
    evidence = {item.evidence_id:item for item in result.evidence}
    for event in result.events:
        assert event.event_date_evidence_ids
        proof = evidence[event.event_date_evidence_ids[0]]
        assert proof.field == "event_date"
        assert "Buchungsdatum" in proof.excerpt
        assert event.event_date.strftime("%d.%m.%Y") in proof.excerpt
        assert proof.excerpt in next(page.text for page in source.pages if page.number == proof.page_number)


def test_advance_tax_certificate_is_per_security_and_keeps_source_evidence():
    text = """FNZ Bank
Depot-Nr. 12345678901
Steuerbescheinigung 2025
Vorabpauschale in Depotposition 12345678901.02
DE0008474511 - Beispielfonds ETF
Ref. Nr. 0000000001/22012025, Buchungsdatum 22.01.2025 EUR
Ertrag KESt SolZ KiSt VVT Ausl. QueSt Betrag
10,00Vorabpauschale
Summe Bruttoertrag 10,00
"""
    source = PdfDocument("fnz-tax-cert", "b" * 64, (PdfPage(1, text),), "tax-cert.pdf")
    plugin = FnzFinvestoPlugin()
    detection = plugin.detect(source)[0]
    result = plugin.parse(source, detection)
    assert detection.handler_id == "vorabpauschale"
    assert len(result.events) == 1
    event = result.events[0]
    tax = event.tax_events[0]
    assert event.kind == "ADVANCE_TAX"
    assert (event.security_isin, event.security_name.value) == ("DE0008474511", "Beispielfonds ETF")
    assert (tax.tax_year, tax.isin, tax.advance_before_partial_exemption) == (2025, "DE0008474511", Decimal("10.00"))
    assert tax.tax_year_evidence_ids and tax.evidence_ids
    assert to_json_compatible(result)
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
    assert result.depot_snapshots[0].as_of.value == date(2026, 9, 30)
    assert result.depot_snapshots[0].completeness.value == SnapshotCompleteness.COMPLETE


def test_depot_snapshot_uses_report_date_not_latest_security_price_date():
    text = (FIXTURES / "depot_statement.txt").read_text(encoding="utf-8").replace(
        "Stichtag: 30.09.2026", "Stichtag: 31.10.2026").replace("30.09.2026 1,0000", "29.09.2026 1,0000")
    source = PdfDocument("as-of", "e" * 64, (PdfPage(1, text),), "as-of.pdf")
    plugin = FnzFinvestoPlugin()
    snapshot = plugin.parse(source, plugin.detect(source)[0]).depot_snapshots[0]
    assert snapshot.as_of.value == date(2026, 10, 31)
    assert snapshot.positions[0].price_date.value == date(2026, 9, 29)


def test_depot_snapshot_requires_explicit_report_date():
    text = (FIXTURES / "depot_statement.txt").read_text(encoding="utf-8").replace("Stichtag: 30.09.2026\n", "")
    source = PdfDocument("missing-date", "f" * 64, (PdfPage(1, text),), "missing-date.pdf")
    plugin = FnzFinvestoPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    assert result.depot_snapshots == ()
    assert {issue.code for issue in result.issues} == {"FNZ_DEPOT_AS_OF_MISSING"}


def test_depot_total_mismatch_and_unrecognized_position_prevent_complete_snapshot():
    text = (FIXTURES / "depot_statement.txt").read_text(encoding="utf-8").replace(
        "Depotgesamtwert 560,00 EUR", "03 DE0005190003 nicht erkannte Position\nDepotgesamtwert 561,00 EUR")
    source = PdfDocument("mismatch", "1" * 64, (PdfPage(1, text),), "mismatch.pdf")
    plugin = FnzFinvestoPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    snapshot = result.depot_snapshots[0]
    assert isinstance(snapshot.completeness.value, MissingValue)
    assert {issue.code for issue in result.issues} == {"FNZ_DEPOT_POSITION_UNRECOGNIZED", "DEPOT_TOTAL_MISMATCH"}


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
    # 0.70.1: Steuerarten wie gedruckt in EUR (bisher × Devisenkurs in USD); der Gesamtabzug bleibt in USD.
    assert [(item.kind, item.amount, item.currency) for item in dividend.tax_events[0].components] == [
        ("CAPITAL_GAINS_TAX", Decimal("0.45"), "EUR"),
        ("SOLIDARITY_SURCHARGE", Decimal("0.02"), "EUR"),
        ("CHURCH_TAX", Decimal("0.00"), "EUR"),
    ]
    assert dividend.tax_events[0].currency == "USD"
    evidence_texts = {item.evidence_id: item.excerpt for item in result.evidence}
    assert all("0,45 EUR" in evidence_texts[key] for item in dividend.tax_events[0].components for key in item.evidence_ids)
    # 4.79: Devisenkurs der Ausschüttung als gerichteter Kurs EUR/USD mit Fundstelle der Steuertabelle, ohne Kursdatum.
    (rate,) = dividend.exchange_rates
    assert (rate.base_currency, rate.quote_currency, rate.rate, rate.rate_date) == ("EUR", "USD", Decimal("1.153077"), MissingValue.UNKNOWN)
    evidence = {item.evidence_id: item for item in result.evidence}
    assert "1,153077" in evidence[rate.evidence_ids[0]].excerpt
    assert all(not event.exchange_rates for event in result.events[1:])
    assert to_json_compatible(result)
    # Der Testbeleg ändert nur den Ertrag, nicht die Wiederanlage: der Verknüpfungsbefund ist gewollt, sonst keiner.
    assert {issue.code for issue in validate_parsed_document(result)} == {"FNZ_REINVESTMENT_LINK"}


def test_dividend_without_tax_table_uses_printed_valuation_rate_of_the_same_fund_0_70_2():
    """0.70.2 (Nutzerentscheidung 19.12.2026, „Kurs vom Beleg“): Ohne Steuertabelle gilt der Devisenkurs der Bestandszeile
    desselben Fonds im Auszug (mit Bewertungsdatum); bei zwei Zeilen dieses Fonds bleibt der Kurs unbekannt."""
    plugin = FnzFinvestoPlugin(); source = document("turnover.txt")
    result = plugin.parse(source, plugin.detect(source)[0])
    dividend = result.events[0]
    (rate,) = dividend.exchange_rates
    assert (rate.base_currency, rate.quote_currency, rate.rate, rate.rate_date, rate.rate_type) == (
        "EUR", "USD", Decimal("1.0000"), date(2025, 12, 22), "DEPOT_VALUATION")
    evidence = {item.evidence_id: item.excerpt for item in result.evidence}
    assert evidence[rate.evidence_ids[0]].startswith("02 DE0008474511")
    assert all(not event.exchange_rates for event in result.events[1:])
    text = (FIXTURES / "turnover.txt").read_text(encoding="utf-8").replace(
        "Depotgesamtwert", "03 DE0008474511 1,000 100,0000 USD 22.12.2025 1,0100 99,01 EUR\nDepotgesamtwert", 1)
    ambiguous = PdfDocument("two-rows", "c" * 64, (PdfPage(1, text),), "two.pdf")
    assert not plugin.parse(ambiguous, plugin.detect(ambiguous)[0]).events[0].exchange_rates


def test_vertical_depot_position_and_evidence_page_are_preserved():
    text = """FNZ Bank SE
Depotauszug für Ihr finvesto Depot bei der FNZ Bank
Depot-Nr. 12345678901
Bestand
Depotpositionen
Stichtag: 30.09.2026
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
    # 4.75: Kurswährung der Bestandszeile (Fremdwährung), Kurswert in EUR.
    assert position.price_currency.value == "USD"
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


def test_konto_flex_iban_groups_and_balance_cents_on_separate_lines():
    text = KONTO_FLEX.replace("DE00 1234 5678 9012 3456 78", "DE00\n1234\n5678\n9012\n3456\n78")
    text = text.replace("0,00 EUR", "0\n,00\nEUR")
    source = PdfDocument("flex-wortlage", "a" * 64, (PdfPage(1, text),), "irrelevant_1999.pdf")
    plugin = FnzFinvestoPlugin()
    detection, = plugin.detect(source)
    result = plugin.parse(source, detection)
    assert result.accounts[0].iban.value == "DE00123456789012345678"
    assert not result.events
    assert result.account_sections[0].closing_date.value == date(2024,9,20)
    assert [balance.amount.value for balance in result.account_balances] == [Decimal("0"), Decimal("0")]
    assert not validate_parsed_document(result)
    by_id = {item.evidence_id:item for item in result.evidence}
    iban_evidence = by_id[result.accounts[0].iban.evidence_ids[0]]
    assert "DE00\n1234" in iban_evidence.excerpt
    assert iban_evidence.page_number == 1


def test_konto_flex_does_not_accept_short_or_overlong_iban():
    plugin = FnzFinvestoPlugin()
    for iban in ("DE00 1234 5678 9012 3456 7", "DE00 1234 5678 9012 3456 789", "DE00 1234 5678 9012 3456 78\n9"):
        text = KONTO_FLEX.replace("DE00 1234 5678 9012 3456 78",iban)
        source = PdfDocument("flex-falsch", "a" * 64, (PdfPage(1,text),))
        assert not plugin.detect(source)


def test_konto_flex_statement_parses_booked_transfer_with_dates_and_evidence():
    text = KONTO_FLEX.replace("01.07.2024 0,00 EUR", "01.07.2024 10,00 EUR").replace(
        "Währung\nKontostand neu:",
        "Währung\n02.08.2024 4711 02.08.2024 Überweisung -10,00 EUR\nKontostand neu:")
    source = PdfDocument("flex-booked", "b" * 64, (PdfPage(1, text),), "flex-booked.pdf")
    plugin = FnzFinvestoPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])

    assert len(result.events) == 1
    movement = result.events[0].cash_movements[0]
    assert movement.amount == Decimal("-10.00")
    assert movement.movement_type is CashMovementType.TRANSFER
    assert movement.status is CashStatus.ACTUAL
    assert movement.account_id == result.accounts[0].account_id
    assert movement.booking_date == date(2024, 8, 2)
    assert movement.value_date == date(2024, 8, 2)
    assert movement.evidence_ids and movement.status_evidence_ids
    assert movement.booking_date_evidence_ids and movement.value_date_evidence_ids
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
    assert payload["schema_version"] == "1.29.0"
    assert payload["events"][0]["related_bank_reference"] == "10002/20002"
    assert payload["events"][0]["cash_movements"][0]["settlement_route"] == "REINVESTMENT"
    legacy = normalize_result_payload({"schema_version": "1.17.0", "events": [{"cash_movements": [{}]}]})
    assert legacy["events"][0]["related_bank_reference"] == "UNKNOWN"
    assert legacy["events"][0]["cash_movements"][0]["settlement_route"] == "UNKNOWN"
    assert legacy["events"][0]["cash_movements"][0]["settlement_route_evidence_ids"] == []


def test_security_movement_carries_printed_depot_booking_date_and_legacy_payload_stays_unknown():
    """4.81 (Schema 1.26.0): Buchungsdatum der Anteile im Depot mit Fundstelle; Kursdatum bleibt Handelstag."""
    import json
    from portman_parsers.api import normalize_result_payload
    result = parse_text(ADVANCE_SALE_TURNOVER, "advance-sale-date.pdf")
    movement = result.events[0].security_movements[0]
    assert (movement.depot_booking_date, result.events[0].trades[0].trade_date) == (date(2025, 1, 27), date(2025, 1, 26))
    evidence = {item.evidence_id: item for item in result.evidence}
    assert "Buchungsdatum 27.01.2025" in evidence[movement.depot_booking_date_evidence_ids[0]].excerpt
    payload = json.loads(result.to_json())
    assert payload["events"][0]["security_movements"][0]["depot_booking_date"] == "2025-01-27"
    legacy = normalize_result_payload({"schema_version": "1.25.0", "events": [{"security_movements": [{}]}]})
    assert legacy["events"][0]["security_movements"][0]["depot_booking_date"] == "UNKNOWN"
    assert legacy["events"][0]["security_movements"][0]["depot_booking_date_evidence_ids"] == []


# --- Parserauftrag 4.64: Stichtag aus Berichtszeitraum, Abschnittsende, VL-Sperrhinweis, Entgeltverkauf ---

PERIOD_STATEMENT = """FNZ Bank SE
Depotauszug für Ihr finvesto Depot bei der FNZ Bank
für den Zeitraum vom 01.07.2025 bis 30.09.2025
Kauf 40,00 EUR mit Kursdatum 15.08.2025 in Depotposition 12345678901.02
Beispielfonds
Ref. Nr. 30001/2025, Buchungsdatum 18.08.2025
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
DE0008474511 0,100000 400,000000 USD 1,000000 40,00 EUR
Bestand Depotpositionen
Pos. Fonds Anteile Bewertungskurs zum Datum Devisenkurs Bestand
02 DE0008474511 5,600000 100,000000 USD 29.09.2025 1,000000 560,00 EUR
Beispielfonds
vermögenswirksame Leistungen
Bis 31.12.2030 sind 1,234567 Anteile gemäß Vermögensbildungsgesetz gesperrt.
Für die im Depot verbuchten und hier ausgewiesenen Fondsanteile besteht ein Schutz.
Depotauszug-Nr. 12
Depot-Nr. 12345678901
Seite 1 von 1
Telefon: +49 89 12345-678
"""


def test_period_statement_uses_end_of_period_as_report_date_and_ignores_footer_and_vl_lock():
    result = parse_text(PERIOD_STATEMENT, "period.pdf")
    snapshot = result.depot_snapshots[0]
    assert snapshot.as_of.value == date(2025, 9, 30)
    assert snapshot.positions[0].price_date.value == date(2025, 9, 29)
    assert [p.quantity.value for p in snapshot.positions] == [Decimal("5.600000")]
    # 4.80: Umsätze seit der letzten Umsatzabrechnung stehen nur im Depotauszug und werden mitgeliefert.
    assert [(event.kind, event.event_date, event.bank_reference) for event in result.events] == [
        ("BUY", date(2025, 8, 18), "30001/2025")]
    assert result.events[0].security_movements[0].quantity == Decimal("0.100000")
    # Nutzerentscheidung 4.64: genau eine Position ohne Gesamtwert gilt als vollständig; Gesamtwert bleibt unbekannt.
    # Fußzeile und VL-Sperre sind keine unerkannten Positionen.
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    assert isinstance(snapshot.total_value.value, MissingValue)
    assert {issue.code for issue in result.issues} == {"FNZ_DEPOT_SINGLE_POSITION_COMPLETE"}
    assert {issue.severity.value for issue in result.issues} == {"INFO"}
    date_evidence = next(e for e in result.evidence if e.evidence_id in snapshot.as_of.evidence_ids)
    assert "Zeitraum vom 01.07.2025 bis 30.09.2025" in date_evidence.excerpt
    assert {issue.code for issue in validate_parsed_document(result)} <= {"FNZ_DEPOT_SINGLE_POSITION_COMPLETE"}


def test_period_statement_with_total_is_complete_and_survives_json():
    text = PERIOD_STATEMENT.replace(
        "02 DE0008474511 5,600000 100,000000 USD 29.09.2025 1,000000 560,00 EUR\n",
        "02 DE0008474511 5,600000 100,000000 USD 29.09.2025 1,000000 560,00 EUR\n"
        "03 DE000A0BBBB1 2,000000 50,000000 EUR 29.09.2025 1,000000 100,00 EUR\n").replace(
        "Für die im Depot", "Depotgesamtwert 660,00 EUR\nFür die im Depot")
    result = parse_text(text, "period-total.pdf")
    snapshot = result.depot_snapshots[0]
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    assert snapshot.total_value.value == Decimal("660.00")
    assert not result.issues
    assert to_json_compatible(result)


def test_period_statement_total_mismatch_and_unrecognized_row_stay_incomplete():
    text = PERIOD_STATEMENT.replace(
        "Für die im Depot", "03 DE000A0BBBB1 nicht erkannte Position\nDepotgesamtwert 561,00 EUR\nFür die im Depot")
    result = parse_text(text, "period-mismatch.pdf")
    assert isinstance(result.depot_snapshots[0].completeness.value, MissingValue)
    assert {issue.code for issue in result.issues} == {"FNZ_DEPOT_POSITION_UNRECOGNIZED", "DEPOT_TOTAL_MISMATCH"}


def test_split_text_layout_reads_period_and_vertical_position():
    text = """FNZ
Bank
SE
Depotauszug
für
Ihr
finvesto
Depot
bei
der
FNZ
Bank
für
den
Zeitraum
vom
01.07.2025
bis
30.09.2025
Bestand
Depotpositionen
Pos.
Fonds
02
DE0008474511
5
,600000
100
,000000 USD
29.09.2025
1
,000000
560
,00 EUR
Beispielfonds
Bis
31.12.2030
sind
1,234567
Anteile
gemäß
Vermögensbildungsgesetz
gesperrt.
Für
die
im
Depot
verbuchten
Depot-Nr. 12345678901
Telefon:
+49
89
12345-678
"""
    result = parse_text(text, "split.pdf")
    snapshot = result.depot_snapshots[0]
    assert snapshot.as_of.value == date(2025, 9, 30)
    assert snapshot.positions[0].market_value.value == Decimal("560.00")
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    assert {issue.code for issue in result.issues} == {"FNZ_DEPOT_SINGLE_POSITION_COMPLETE"}


LIQUIDATION_STATEMENT = """FNZ Bank SE
Depotauszug für Ihr finvesto Depot bei ebase
für den Zeitraum vom 29.12.2025 bis 31.12.2025
Fondsliquidation Verkauf Gesamtbestand mit Kursdatum 29.12.2025 aus Depotposition 12345678901.01
Beispielfonds ETF
Ref. Nr. 0450000001/29122025, Buchungsdatum 30.12.2025
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
DE0008474511 -10,000000 220,000000 USD 1,100000 2.000,00 EUR
gezahlte Devisenkursmarge 9,00 EUR bei einem Mittelkurs von 1,095000 EUR/USD (im Devisenkurs enthalten)
Kapitalertragsteuer Solidaritätszuschlag Kirchensteuer abzgl. Steuern
50,00 EUR 2,75 EUR 0,00 EUR 52,75 EUR
Abwicklung über IBAN Institut Zahlungsbetrag
DE02120300000000202051 Beispielbank 1.947,25 EUR
Hiermit ist diese Depotposition erloschen.
Bestand Depotpositionen
Pos. Fonds Anteile Bewertungskurs zum Datum Devisenkurs Bestand
02 DE000A0BBBB1 2,000000 50,000000 EUR 30.12.2025 1,000000 100,00 EUR
Beispielfonds II
Depotgesamtwert 100,00 EUR
Für die im Depot verbuchten und hier ausgewiesenen Fondsanteile besteht ein Schutz.
Depotauszug-Nr. 13
Depot-Nr. 12345678901
"""


def test_statement_liquidation_sale_with_iban_settlement_and_euro_tax_table():
    """4.80: Fondsliquidation im Depotauszug: Stückabgang, Erlös laut „Abwicklung über IBAN“, Steuern in EUR."""
    result = parse_text(LIQUIDATION_STATEMENT, "liquidation.pdf")
    assert result.depot_snapshots[0].as_of.value == date(2025, 12, 31)
    assert [event.kind for event in result.events] == ["SELL"]
    sale = result.events[0]
    assert sale.event_date == date(2025, 12, 30)
    assert sale.security_movements[0].quantity == Decimal("-10.000000")
    cash = sale.cash_movements[0]
    assert (cash.amount, cash.currency, cash.status, cash.account_ref) == (
        Decimal("1947.25"), "EUR", CashStatus.EXPECTED, "DE02120300000000202051")
    trade = sale.trades[0]
    assert (trade.side, trade.trade_date, trade.gross_amount, trade.settlement_amount) == (
        "SELL", date(2025, 12, 29), Decimal("2000.00"), Decimal("1947.25"))
    assert [(c.kind, c.amount) for c in sale.tax_events[0].components] == [
        ("CAPITAL_GAINS_TAX", Decimal("50.00")), ("SOLIDARITY_SURCHARGE", Decimal("2.75")), ("CHURCH_TAX", Decimal("0.00"))]
    assert not sale.exchange_rates
    assert not validate_parsed_document(result)


def test_unreadable_statement_transaction_keeps_the_snapshot():
    text = LIQUIDATION_STATEMENT.replace("1.947,25 EUR", "1.900,00 EUR")
    result = parse_text(text, "liquidation-mismatch.pdf")
    assert not result.events
    assert len(result.depot_snapshots) == 1
    assert [issue.code for issue in result.issues] == ["FNZ_STATEMENT_TRANSACTION_UNREADABLE"]


def test_statement_without_period_or_date_still_reports_missing_date():
    result = parse_text(PERIOD_STATEMENT.replace("für den Zeitraum vom 01.07.2025 bis 30.09.2025\n", ""), "no-date.pdf")
    assert result.depot_snapshots == ()
    assert {issue.code for issue in result.issues} == {"FNZ_DEPOT_AS_OF_MISSING"}


FEE_SALE_TURNOVER = """FNZ Bank SE
Umsatzabrechnung für Ihr finvesto Depot bei der FNZ Bank
für den Zeitraum vom 01.01.2025 bis 10.01.2025
Entgeltermittlung
für Depotposition
12345678901.02
Beispielfonds
Ref. Nr. 40001/2025, Buchungsdatum 02.01.2025
Zahlungsbetrag 0,00 EUR
Entgelte Betrag offene Forderung belasteter Betrag
VL-Vertragsentgelt inkl. 19 % USt 12,00 EUR 12,00 EUR 0,00 EUR
Entgeltbelastung Verkauf 12,00 EUR
mit Kursdatum
03.01.2025
aus Depotposition
12345678901.02
Beispielfonds
Ref. Nr. 40002/2025, Buchungsdatum 06.01.2025
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
DE0008474511 -0,030000 400,000000 USD 1,000000 12,00 EUR
Belastete Entgelte abzgl. Entgelte
Summe
12,00 EUR
Zahlungsbetrag 0,00 EUR
Entgelte Betrag offene Forderung belasteter Betrag
VL-Vertragsentgelt inkl. 19 % USt 12,00 EUR 0,00 EUR 12,00 EUR
Depot-Nr. 12345678901
"""


def test_fee_sale_is_a_sale_whose_proceeds_settle_the_contract_fee():
    """4.80: Anteilsverkauf zur Entgeltbelastung = Stückabgang; Erlös begleicht das Entgelt, Zahlungsbetrag 0,00."""
    from portman_parsers.api import FeeEffect
    result = parse_text(FEE_SALE_TURNOVER, "fee-sale.pdf")
    assert [event.kind for event in result.events] == ["SELL"]
    sale = result.events[0]
    assert sale.event_date == date(2025, 1, 6) and sale.bank_reference == "40002/2025"
    assert sale.security_movements[0].quantity == Decimal("-0.030000")
    assert sale.cash_movements == ()
    trade = sale.trades[0]
    assert (trade.side, trade.trade_date, trade.gross_amount, trade.settlement_amount) == (
        "SELL", date(2025, 1, 3), Decimal("12.00"), Decimal("0.00"))
    assert [(fee.category, fee.subcategory, fee.amount, fee.effect) for fee in sale.fee_events] == [
        ("custody", "vl_contract_fee", Decimal("12.00"), FeeEffect.INCLUDED_IN_SETTLEMENT)]
    assert not result.issues
    assert not validate_parsed_document(result)


def test_fee_sale_with_inconsistent_charge_is_rejected():
    import pytest
    from portman_parsers.plugins.fnz_finvesto import FnzFinvestoParseError
    text = FEE_SALE_TURNOVER.replace("Summe\n12,00 EUR", "Summe\n11,00 EUR")
    source = PdfDocument("fee-sale-mismatch", "8" * 64, (PdfPage(1, text),), "fee-sale-mismatch.pdf")
    plugin = FnzFinvestoPlugin()
    with pytest.raises(FnzFinvestoParseError):
        plugin.parse(source, plugin.detect(source)[0])


def test_fee_sale_on_one_line_next_to_buys_keeps_its_own_reference():
    text = FEE_SALE_TURNOVER.replace("Entgeltbelastung Verkauf 12,00 EUR\nmit Kursdatum\n03.01.2025\naus Depotposition\n",
                                     "Entgeltbelastung Verkauf 12,00 EUR mit Kursdatum 03.01.2025 aus Depotposition ") + VL_TURNOVER
    result = parse_text(text, "fee-sale-buy.pdf")
    assert [(event.kind, event.bank_reference) for event in result.events] == [
        ("SELL", "40002/2025"), ("BUY", "30001/2023"), ("BUY", "30002/2023")]


ADVANCE_SALE_TURNOVER = """FNZ Bank SE
Umsatzabrechnung für Ihr finvesto Depot bei der FNZ Bank
für den Zeitraum vom 09.01.2025 bis 02.02.2025
Vorabpauschale zum Stichtag 31.12.2024 aus Depotposition 12345678901.02
Beispielfonds
Ref. Nr. 50001/2025, Buchungsdatum 23.01.2025
ISIN Betrag je Anteil
DE0008474511 7,000000000 EUR
Kapitalertragsteuer Solidaritätszuschlag Kirchensteuer
1,90 EUR 0,10 EUR 0,00 EUR
Belastung der angefallenen Steuern in Höhe von 2,00 EUR erfolgt durch Verkauf aus Depotposition 12345678901.02 mit Ref. Nr.
50002/2025
Verkauf wegen Vorabpauschale 2,00 EUR mit Kursdatum 26.01.2025 aus Depotposition 12345678901.02
Beispielfonds
Ref. Nr. 50002/2025, Buchungsdatum 27.01.2025
Belastung der angefallenen Steuern aus Depotposition 12345678901.02 mit Ref. Nr. 50001/2025 (Vorabpauschale)
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
DE0008474511 -0,005000 440,000000 USD 1,000000 2,20 EUR
Kapitalertragsteuer Solidaritätszuschlag Kirchensteuer abzgl. Steuern
0,20 EUR 0,00 EUR 0,00 EUR 0,20 EUR
Zahlungsbetrag Verkauf 2,00 EUR
abzgl. Steuereinbehalt 2,00 EUR
Zahlungsbetrag 0,00 EUR
Depot-Nr. 12345678901
"""


def test_advance_tax_sale_is_a_sale_whose_proceeds_settle_the_advance_tax():
    """4.81: Verkauf wegen Vorabpauschale = Stückabgang; Erlös abzüglich Verkaufssteuer begleicht die Steuer, Zahlung 0,00."""
    result = parse_text(ADVANCE_SALE_TURNOVER, "advance-sale.pdf")
    assert [event.kind for event in result.events] == ["SELL"]
    sale = result.events[0]
    assert sale.event_date == date(2025, 1, 27) and sale.bank_reference == "50002/2025"
    assert sale.security_movements[0].quantity == Decimal("-0.005000")
    assert sale.cash_movements == ()
    trade = sale.trades[0]
    assert (trade.side, trade.trade_date, trade.gross_amount, trade.settlement_amount) == (
        "SELL", date(2025, 1, 26), Decimal("2.20"), Decimal("0.00"))
    assert [(tax.kind, tuple((item.kind, item.amount) for item in tax.components)) for tax in sale.tax_events] == [
        ("WITHHOLDING_TAX", (("CAPITAL_GAINS_TAX", Decimal("0.20")), ("SOLIDARITY_SURCHARGE", Decimal("0.00")),
                             ("CHURCH_TAX", Decimal("0.00")))),
        ("ADVANCE_TAX", (("TOTAL_WITHHOLDING", Decimal("2.00")),))]
    assert not result.issues
    assert not validate_parsed_document(result)


def test_advance_tax_sale_without_matching_withholding_is_rejected():
    import pytest
    from portman_parsers.plugins.fnz_finvesto import FnzFinvestoParseError
    plugin = FnzFinvestoPlugin()
    for text in (ADVANCE_SALE_TURNOVER.replace("abzgl. Steuereinbehalt 2,00 EUR", "abzgl. Steuereinbehalt 1,90 EUR"),
                 ADVANCE_SALE_TURNOVER.replace("abzgl. Steuereinbehalt 2,00 EUR\n", "")):
        source = PdfDocument("advance-sale-mismatch", "7" * 64, (PdfPage(1, text),), "advance-sale-mismatch.pdf")
        with pytest.raises(FnzFinvestoParseError):
            plugin.parse(source, plugin.detect(source)[0])


def test_turnover_without_any_supported_content_still_fails():
    import pytest
    from portman_parsers.plugins.fnz_finvesto import FnzFinvestoParseError
    text = FEE_SALE_TURNOVER.split("Entgeltbelastung")[0] + "Depot-Nr. 12345678901\n"
    source = PdfDocument("empty-turnover", "9" * 64, (PdfPage(1, text),), "empty.pdf")
    plugin = FnzFinvestoPlugin()
    with pytest.raises(FnzFinvestoParseError):
        plugin.parse(source, plugin.detect(source)[0])


def test_without_total_several_positions_or_open_section_stay_incomplete():
    two = PERIOD_STATEMENT.replace(
        "02 DE0008474511 5,600000 100,000000 USD 29.09.2025 1,000000 560,00 EUR\n",
        "02 DE0008474511 5,600000 100,000000 USD 29.09.2025 1,000000 560,00 EUR\n"
        "03 DE000A0BBBB1 2,000000 50,000000 EUR 29.09.2025 1,000000 100,00 EUR\n")
    result = parse_text(two, "two-no-total.pdf")
    assert isinstance(result.depot_snapshots[0].completeness.value, MissingValue)
    assert {issue.code for issue in result.issues} == {"DEPOT_TOTAL_MISSING"}
    open_section = PERIOD_STATEMENT.split("Für die im Depot")[0] + "Depot-Nr. 12345678901\n"
    result = parse_text(open_section, "open-section.pdf")
    assert isinstance(result.depot_snapshots[0].completeness.value, MissingValue)
    assert {issue.code for issue in result.issues} == {"DEPOT_TOTAL_MISSING"}
    unknown_row = PERIOD_STATEMENT.replace("Für die im Depot", "03 DE000A0BBBB1 nicht erkannte Position\nFür die im Depot")
    result = parse_text(unknown_row, "single-unknown-row.pdf")
    assert isinstance(result.depot_snapshots[0].completeness.value, MissingValue)
    assert {issue.code for issue in result.issues} == {"FNZ_DEPOT_POSITION_UNRECOGNIZED", "DEPOT_TOTAL_MISSING"}


EXEMPTION_NOTICE = "1Ihr Freistellungsauftrag in Höhe von 1.000,00 EUR ist vorgemerkt.\n1Sie haben einen verbleibenden Freistellungsbetrag in Höhe von 912,34 EUR.\n"


def test_turnover_exemption_order_and_remaining_amount_are_a_bank_state_fnz_f1():
    """FNZ F1: vorgemerkter Auftrag und verbleibender Betrag als Bankstand nach den Umsätzen (Stichtag = letztes Buchungsdatum)."""
    result = parse_text(VL_TURNOVER + EXEMPTION_NOTICE, "f1.pdf")
    assert not validate_parsed_document(result)
    state, = result.loss_offsets
    assert (state.tax_year, state.as_of, state.depot_number) == (2023, date(2023, 12, 1), "12345678901")
    pot, = state.pots
    assert (pot.pot.value, pot.before, pot.after) == ("EXEMPTION_REMAINING", MissingValue.UNKNOWN, Decimal("912.34"))
    assert result.attributes["exemption_order_amount"] == "1.000,00"
    evidence = {item.evidence_id: item.excerpt for item in result.evidence}
    assert all(evidence_id in evidence for evidence_id in state.evidence_ids)
    assert all(not tax.exemption_order_used or tax.exemption_order_used is MissingValue.UNKNOWN
               for event in result.events for tax in event.tax_events), "kein Verbrauch je Umsatz abgeleitet"


def test_turnover_without_or_with_partial_exemption_notice_has_no_state_fnz_f1():
    """FNZ F1: fehlt eine der beiden Zeilen oder liegen die Buchungen in verschiedenen Jahren, kein Bankstand."""
    assert parse_text(VL_TURNOVER, "f1-ohne.pdf").loss_offsets == ()
    half = EXEMPTION_NOTICE.split("\n")[1] + "\n"
    assert parse_text(VL_TURNOVER + half, "f1-halb.pdf").loss_offsets == ()
    years = VL_TURNOVER.replace("Buchungsdatum 01.12.2023", "Buchungsdatum 02.01.2024")
    assert parse_text(years + EXEMPTION_NOTICE, "f1-jahre.pdf").loss_offsets == ()


ANNUAL_STATEMENT = """FNZ Bank SE
Erträgnisaufstellung
für den Zeitraum 01.01.2025 - 31.12.2025
Freistellungsgründe GesamtAnlage KAP Inanspruchnahme /
Verrechnung
Verfügbar
EUR
Verlusttopf Aktien Zeile 21 0,00 0,00 0,00
Verlusttopf Sonstige Zeile 23 5,00 5,00 0,00
Sparerpauschbetrag Zeile 16 oder 17 1.000,00 87,66 912,34
Ausländische Quellensteuer Zeile 41 und 42 0,00 0,00 0,00
Erträge Anlage KAP Betrag
Vorabpauschale 12,50
Vorabpauschale in Depotposition 12345678901.02
DE0008474511 - Beispielfonds ETF
Ref. Nr. 0000000001/02012025, Buchungsdatum 02.01.2025 EUR
Ertrag KESt SolZ KiSt VVT Ausl. QueSt Betrag
Vorabpauschale 12,50
Summe Bruttoertrag 12,50
Inanspruchnahme -12,50
Sparerpauschbetrag
Fondsertrag in Depotposition 12345678901.02
DE0008474511 - Beispielfonds ETF
Ref. Nr. 0000000002/15032025, Buchungsdatum 15.03.2025 EUR
Ertrag KESt SolZ KiSt VVT Ausl. QueSt Betrag
Ausschüttung 75,16
Summe Bruttoertrag 75,16
Inanspruchnahme -75,16
Sparerpauschbetrag
"""


def test_annual_statement_exemption_table_and_advance_usage_fnz_f2():
    """FNZ F2: Tabelle „Freistellungsgründe“ (vor = Gesamt, nach = Verfügbar) und Buchungsdatum je Vorabpauschale. Die
    Inanspruchnahme je Position bleibt unbekannt (sonst wirkte der Jahresverbrauch ohne die Ausschüttungen vollständig)."""
    result = parse_text(ANNUAL_STATEMENT, "f2.pdf")
    assert not validate_parsed_document(result)
    tax = result.events[0].tax_events[0]
    assert (tax.exemption_order_used, tax.accrual_date) == (MissingValue.UNKNOWN, date(2025, 1, 2))
    assert tax.accrual_date_evidence_ids
    state, = result.loss_offsets
    assert (state.tax_year, state.as_of) == (2025, date(2025, 12, 31))
    pots = {pot.pot.value: (pot.before, pot.after) for pot in state.pots}
    assert pots == {"STOCK_LOSSES": (Decimal("0.00"), Decimal("0.00")), "OTHER_LOSSES": (Decimal("5.00"), Decimal("0.00")),
                    "EXEMPTION_REMAINING": (Decimal("1000.00"), Decimal("912.34")), "FOREIGN_TAX": (Decimal("0.00"), Decimal("0.00"))}


def test_annual_statement_inconsistent_row_is_skipped_and_reported_fnz_f2():
    """FNZ F2: Gesamt − Inanspruchnahme ≠ Verfügbar → Zeile nicht übernommen, Hinweis."""
    text = ANNUAL_STATEMENT.replace("1.000,00 87,66 912,34", "1.000,00 87,66 900,00")
    result = parse_text(text, "f2-widerspruch.pdf")
    assert "EXEMPTION_REMAINING" not in {pot.pot.value for pot in result.loss_offsets[0].pots}
    assert [issue.code for issue in result.issues] == ["FNZ_FREISTELLUNG_TABELLE_WIDERSPRUCH"]


TAX_CERTIFICATE = """European Bank for Financial
Services GmbH (ebase®) - Ein
Unternehmen der FNZ Group
Steuerbescheinigung 2023
ca Bescheinigung für alle Privatkonten und / oder -depots
c Verlustbescheinigung im Sinne des §43a Abs. 3 Satz 4 EStG für alle Privatkonten und / oder -depots
Person A
werden
ca für das Kalenderjahr 2023 c für den Zeitraum
folgende Angaben bescheinigt:
Anlage KAP der Einkommensteuererklärung
Steuerliche Bezeichnung EUR
Zeile 7 Höhe der Kapitalerträge 1.234,56
nach Berücksichtigung der teilweisen Steuerfreistellungen im Sinne des § 20 Abs. 1 Nr. 6 Satz 2 EStG
Zeile 8 davon: Gewinn aus Aktienveräußerungen im Sinne des § 20 Abs. 2 Satz 1 Nr. 1 EStG 0,00
Zeile 22 Höhe des nicht ausgeglichenen Verlustes ohne Verlust aus der Veräußerung von Aktien 0,00
Zeile 16 oder 17 Höhe des in Anspruch genommenen Sparer-Pauschbetrages 801,00
Zeile 37 Kapitalertragsteuer 108,39
Zeile 38 Solidaritätszuschlag 5,96
Zeile 41 Summe der angerechneten ausländischen Steuer 0,00
Zeile 42 Summe der anrechenbaren noch nicht angerechneten ausländischen Steuer 0,00
gilt als Original
Depot-/Konto-Nr: 12345678901
"""


def certificate(text=TAX_CERTIFICATE):
    return PdfDocument("doc-fnz-steuerbescheinigung", "a" * 64, (PdfPage(1, text),), "Steuerbescheinigung.pdf")


def test_tax_certificate_is_an_annual_statement_fnz_f3():
    """FNZ F3: Jahressteuerbescheinigung → Jahressummen laut Bank mit Zeile der Anlage KAP und Depot-/Kontonummer;
    keine Buchung, kein Depot, kein Ereignis."""
    plugin = FnzFinvestoPlugin(); source = certificate()
    detection, = plugin.detect(source)
    assert detection.handler_id == "steuerbescheinigung"
    result = plugin.parse(source, detection)
    assert not validate_parsed_document(result)
    assert (result.events, result.depots, result.issues) == ((), (), ())
    statement, = result.annual_tax_statements
    assert (statement.bank_id, statement.tax_year, statement.period_start, statement.period_end, statement.depot_number) == (
        "fnz", 2023, date(2023, 1, 1), date(2023, 12, 31), "12345678901")
    values = {value.key: (value.amount, value.form_line) for value in statement.values}
    assert values == {"income_after_loss_offset": (Decimal("1234.56"), 7), "stock_gains_reported": (Decimal("0.00"), 8),
                      "exemption_used": (Decimal("801.00"), 16), "capital_gains_tax": (Decimal("108.39"), 37),
                      "solidarity_surcharge": (Decimal("5.96"), 38), "credited_foreign_tax": (Decimal("0.00"), 41)}
    assert "church_tax" not in values, "nicht gedruckt → unbekannt, nicht 0"


WORD_CERTIFICATE = (
    "European Bank for Financial Services GmbH\nSteuerbescheinigung\n2025\nwerden\nfür das Kalenderjahr 2025\n"
    "für den Zeitraum\na\nfolgende Angaben bescheinigt:\nAnlage\nKAP\nSteuerliche\nBezeichnung\nEUR\n"
    "Zeile 7\n1.234\n,56\nHöhe\nder\nKapitalerträge\nnach\nBerücksichtigung\n"
    "Zeile 8\n0\n,00\ndavon:\nGewinn\naus\nAktienveräußerungen\nim\nSinne\n"
    "Zeile 19\n0\n,00\nErsatzbemessungsgrundlage\nim\nSinne\n"
    "Zeile 16 oder 17\n801\n,00\nHöhe\ndes\nin\nAnspruch\ngenommenen\nSparer-Pauschbetrages\n"
    "Zeile 37\n-3\n,08\nKapitalertragsteuer\n"
    "Zeile 38\n0\n,16\nSolidaritätszuschlag\n"
    "Zeile 40\n0\n,00\nSumme\nder\nangerechneten\nausländischen\nSteuer\n"
    "Zeile 41\n0\n,00\nSumme\nder\nanrechenbaren\nnoch\nnicht\nangerechneten\nausländischen\nSteuer\n"
    "Wir weisen Sie darauf hin\nZeile\n19\nder\nAnlage\nKAP\nDepot-/Konto-Nr:\n12345678901\n")


def test_tax_certificate_word_per_line_layout_fnz_2025():
    """0.62.0: Wort-für-Wort-Textlage (Zeile, Euro-Teil, „,Cent“ und Bezeichnung je auf eigenen Zeilen) → Jahressummen;
    Fundstellen wörtlich aus dem Beleg; nicht gedruckte Kirchensteuer bleibt unbekannt; Fußnote „Zeile 19 der Anlage KAP“
    ohne Betrag wird nicht gelesen."""
    plugin = FnzFinvestoPlugin(); source = certificate(WORD_CERTIFICATE)
    result = plugin.parse(source, plugin.detect(source)[0])
    assert not validate_parsed_document(result)
    assert result.issues == ()
    statement, = result.annual_tax_statements
    assert (statement.tax_year, statement.period_start, statement.period_end) == (2025, date(2025, 1, 1), date(2025, 12, 31))
    values = {value.key: (value.amount, value.form_line) for value in statement.values}
    assert values == {"income_after_loss_offset": (Decimal("1234.56"), 7), "stock_gains_reported": (Decimal("0.00"), 8),
                      "exemption_used": (Decimal("801.00"), 16), "capital_gains_tax": (Decimal("-3.08"), 37),
                      "solidarity_surcharge": (Decimal("0.16"), 38), "credited_foreign_tax": (Decimal("0.00"), 40)}
    evidence = {item.evidence_id: item.excerpt for item in result.evidence}
    tax = next(value for value in statement.values if value.key == "capital_gains_tax")
    assert evidence[tax.evidence_ids[0]] == "Zeile 37\n-3\n,08\nKapitalertragsteuer"


def test_tax_certificate_word_layout_with_unknown_or_repeated_rows_yields_only_a_hint():
    """Bezeichnung doppelt (abweichende Fundstellen) → nicht übernommen; bleibt nichts, nur der Hinweis."""
    words = ("Steuerbescheinigung 2025\nwerden\nfür das Kalenderjahr 2025\nfolgende Angaben bescheinigt:\n"
             "Zeile 37\n3\n,08\nKapitalertragsteuer\nZeile 37\n4\n,08\nKapitalertragsteuer\n"
             "Zeile 99\n1\n,00\nUnbekannte\nAngabe\nDepot-/Konto-Nr: 12345678901\n")
    plugin = FnzFinvestoPlugin(); source = certificate("European Bank for Financial Services GmbH\n" + words)
    result = plugin.parse(source, plugin.detect(source)[0])
    assert result.annual_tax_statements == ()
    assert [issue.code for issue in result.issues] == ["FNZ_STEUERBESCHEINIGUNG_TEXTLAGE"]
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]


def test_dividend_keeps_gross_income_from_security_row_as_tax_detail():
    """0.67.1: Die Wertpapierzeile einer FNZ-Ausschüttung nennt den Bruttoertrag; er bleibt als eigenes Steuerdetail
    GROSS_INCOME (mit Währung) erhalten, ohne Steuerkomponenten und ohne die Geldbewegung zu ändern."""
    plugin = FnzFinvestoPlugin(); source = document("turnover.txt")
    result = plugin.parse(source, plugin.detect(source)[0])
    dividend = next(event for event in result.events if event.kind == "DIVIDEND")
    gross = [tax for tax in dividend.tax_events if tax.kind == "GROSS_INCOME"]
    assert len(gross) == 1
    assert gross[0].components == ()
    assert gross[0].gross_income == Decimal("10.00")
    assert gross[0].currency == "USD"
    assert dividend.cash_movements[0].amount == 10
    assert not [issue for issue in validate_parsed_document(result) if getattr(issue, "severity", "") == "ERROR"]


def test_fully_covered_liquidation_never_proves_zero_tax_0_70_3():
    """0.70.3: Eine Liquidation zählt mit Bemessungsgrundlage; ihre leeren Steuerspalten belegen auch bei voller Deckung
    durch den Sparerpauschbetrag keine Steuer 0."""
    source = PdfDocument("liq", "a" * 64, (PdfPage(1, """Aufstellung der steuerrelevanten Umsätze
Fondsliquidation Verkauf in Depotposition 12345678.01
LU0392495965 - Beispiel-ETF
Ref. Nr. 0450000105/29122022, Buchungsdatum 30.12.2022 EUR
Ertrag KESt SolZ KiSt VVT Ausl. QueSt Betrag
Sonstige Veräußerungsgewinne 5,00
Summe Bruttoertrag 5,00
Inanspruchnahme -5,00
Sparerpauschbetrag
"""),))
    (row,) = FnzFinvestoPlugin._itemized_tax_bases(source, 2022, lambda name, excerpt, offset: excerpt)
    assert (row["kind"], row["amount"]) == ("SELL", "5.00")
    assert "zero_tax_evidence_ids" not in row
