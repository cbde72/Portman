from decimal import Decimal
import json

from portman_parsers.api import MissingValue, PdfDocument, PdfPage, normalize_result_payload
from portman_parsers.plugins import ComdirectFinanzreportPlugin, ComdirectPlugin


def parse_report(body: str):
    text = f"""comdirect
Finanzreport Nr. 42 per 11.09.2015
Girokonto DE89 3704 0044 0532 0130 00
Alter Saldo 01.09.2015 1.000,00
{body}
Neuer Saldo 30.09.2015 769,74"""
    source = PdfDocument("synthetic-report", "a" * 64, (PdfPage(1, text),))
    plugin = ComdirectFinanzreportPlugin()
    return plugin.parse(source, plugin.detect(source)[0])


def test_finanzreport_line_end_amount_does_not_merge_following_booking():
    result = parse_report("""07.09.2015
07.09.2015
Lastschrift/Belast.
AB0123456789/CD01/12345
Supermarkt EC 0001 123456 -30,26
10.09.2015
09.09.2015
Auszahlung GAA
EUR 200,00 GEB.EUR 0,00
-200,00""")

    assert [(event.event_date.isoformat(), event.cash_movements[0].amount) for event in result.events] == [
        ("2015-09-07", Decimal("-30.26")),
        ("2015-09-10", Decimal("-200.00")),
    ]
    assert "Supermarkt EC 0001 123456" in result.evidence[1].excerpt or any(
        "Supermarkt EC 0001 123456" in evidence.excerpt for evidence in result.evidence
    )
    evidence_by_id = {item.evidence_id: item for item in result.evidence}
    first_booking = evidence_by_id[result.events[0].evidence_ids[0]].excerpt
    second_booking = evidence_by_id[result.events[1].evidence_ids[0]].excerpt
    assert "10.09.2015" not in first_booking
    assert "Lastschrift" not in second_booking
    assert not any(issue.code == "BALANCE_MISMATCH" for issue in result.issues)


def test_finanzreport_unsigned_text_amount_does_not_close_block():
    result = parse_report("""07.09.2015
07.09.2015
Auszahlung
EUR 200,00 GEB.EUR 0,00
-200,00""")

    assert len(result.events) == 1
    assert result.events[0].cash_movements[0].amount == Decimal("-200.00")
    assert any("EUR 200,00 GEB.EUR 0,00" in evidence.excerpt for evidence in result.evidence)


def test_finanzreport_incomplete_block_before_new_date_pair_has_own_evidence():
    result = parse_report("""07.09.2015
07.09.2015
Lastschrift
Händler ohne Betrag
10.09.2015
09.09.2015
Auszahlung
-200,00""")

    incomplete = [issue for issue in result.issues if issue.code == "INCOMPLETE_BOOKING"]
    assert len(incomplete) == 1
    evidence = next(item for item in result.evidence if item.evidence_id == incomplete[0].evidence_id)
    assert "Händler ohne Betrag" in evidence.excerpt
    assert "10.09.2015" not in evidence.excerpt
    assert len(result.events) == 1
    assert result.events[0].event_date.isoformat() == "2015-09-10"


def test_finanzreport_security_identity_and_bank_reference_are_structured():
    result = parse_report("""02.09.2015
03.09.2015
Wertpapiere
0MEABC123456/2
Muster ETF Welt
WPKNR: A1JX52 ISIN:
IE00B3RBWM25
-57,98""")

    event = result.events[0]
    assert event.security_name == "Muster ETF Welt"
    assert event.security_wkn == "A1JX52"
    assert event.security_isin == "IE00B3RBWM25"
    assert event.bank_reference == "0MEABC123456/2"
    assert event.bank_reference_status == "RECOGNIZED"
    fields = {item.field: item.excerpt for item in result.evidence}
    assert "Muster ETF Welt" in fields["security_identity_name"]
    assert "WPKNR" in fields["security_wkn"]
    assert "IE00B3RBWM25" in fields["security_isin"]
    assert fields["bank_reference"] == "0MEABC123456/2"
    assert not event.security_movements


def test_finanzreport_two_line_reference_is_joined_and_excluded_from_security_name():
    result = parse_report("""02.11.2022
02.11.2022
Wertpapiere
0Y5C1EPA0AVQ
5ZLK/2
ISH.S.EUROP.MID 200 U.ETF
WPKNR: A1JX52 ISIN: DE0005933998
-49,98""")
    event = result.events[0]
    assert event.bank_reference == "0Y5C1EPA0AVQ 5ZLK/2"
    assert event.bank_reference_status == "RECOGNIZED"
    assert event.security_name == "ISH.S.EUROP.MID 200 U.ETF"
    assert event.security_wkn == "A1JX52"
    assert event.security_isin == "DE0005933998"
    evidence = next(item for item in result.evidence if item.evidence_id == event.bank_reference_evidence_ids[0])
    assert evidence.excerpt == "0Y5C1EPA0AVQ\n5ZLK/2"


def test_finanzreport_wrapped_reference_digits_belong_to_the_reference():
    """0.10.8: Spaltenumbruch – letzte Ziffern der Nummer allein in der Folgezeile; zwei Lastschriften bleiben unterscheidbar."""
    result = parse_report("""08.05.2023
08.05.2023
Lastschrift /
Belastung
712C1ABCDEF
WHOCT/12098
7
Muster Pflanzenhandel GmbH
-15,99
08.05.2023
08.05.2023
Lastschrift /
Belastung
712C1ABCDEF
WHOCT/12098
8
Muster Pflanzenhandel GmbH
-104,89""")
    first, second = result.events
    assert (first.bank_reference, second.bank_reference) == ("712C1ABCDEFWHOCT/120987", "712C1ABCDEFWHOCT/120988")
    assert first.bank_reference_status == second.bank_reference_status == "RECOGNIZED"
    evidence = next(item for item in result.evidence if item.evidence_id == first.bank_reference_evidence_ids[0])
    assert evidence.excerpt == "712C1ABCDEF\nWHOCT/12098\n7"
    assert "7" not in (first.counterparty if isinstance(first.counterparty, str) else "").split()


def test_finanzreport_2019_transfer_reference_parts_are_joined():
    result = parse_report("""01.11.2019
01.11.2019
Übertrag / Überweisung
IO2192ABCDEF
066/45165
Empfänger: Beispiel GmbH
Umbuchung
+24,00""")
    event = result.events[0]
    assert event.bank_reference == "IO2192ABCDEF 066/45165"
    assert event.bank_reference_status == "RECOGNIZED"
    assert event.counterparty == "Beispiel GmbH"
    assert event.purpose == "Umbuchung"


def test_finanzreport_core_layout_recognizes_visa_account():
    text = """comdirect
Finanzreport Nr. 10 per 01.11.2022
Girokonto DE89370400440532013000
Alter Saldo 01.10.2022 0,00
Neuer Saldo 01.11.2022 0,00
Visa-Karte **** 3756
Buchungstag
Valuta
Alter Saldo 01.10.2022 0,00
02.10.2022 03.10.2022 Visa-Umsatz Betrag: -27,44 USD Kurs: 1 EUR = 1,1355 USD -24,64
Neuer Saldo 01.11.2022 -24,64"""
    source = PdfDocument("synthetic-visa-core", "7" * 64, (PdfPage(1, text),))
    plugin = ComdirectFinanzreportPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    card = next(item for item in result.accounts if item.account_type.value == "CREDIT_CARD")
    event = next(item for item in result.events if item.cash_movements[0].account_id == card.account_id)
    assert event.cash_movements[0].amount == Decimal("-24.64")
    assert event.cash_movements[0].original_amount == Decimal("-27.44")
    assert event.value_date.isoformat() == "2022-10-03"


def test_finanzreport_invalid_isin_is_omitted_but_wkn_retained():
    result = parse_report("""02.09.2015
03.09.2015
Wertpapiere
0MEABC123456/2
Muster ETF Welt
WPKNR: A1JX52 ISIN:
DE000A0AAAA0
-57,98""")

    event = result.events[0]
    assert event.security_wkn == "A1JX52"
    assert event.security_isin is MissingValue.UNKNOWN
    assert any(issue.code == "COMDIRECT_SECURITY_ISIN_INVALID" for issue in result.issues)


def test_finanzreport_wkn_without_isin_keeps_only_the_known_identifier():
    result = parse_report("""02.09.2015
03.09.2015
Wertpapiere
0MEABC123456/2
Muster ETF Welt
WPKNR: A1JX52 ISIN:
-57,98""")

    event = result.events[0]
    assert event.security_wkn == "A1JX52"
    assert event.security_isin is MissingValue.UNKNOWN
    assert "security_wkn" in {item.field for item in result.evidence}
    assert "security_isin" not in {item.field for item in result.evidence}


def test_finanzreport_salary_row_recognizes_reference_without_security_identity():
    result = parse_report("""01.09.2015
01.09.2015
Gehalt
AB12345678/5302
Arbeitgeber GmbH
+100,00""")

    event = result.events[0]
    assert event.bank_reference == "AB12345678/5302"
    assert event.bank_reference_status == "RECOGNIZED"
    assert event.security_wkn is MissingValue.UNKNOWN
    assert event.security_isin is MissingValue.UNKNOWN


def test_finanzreport_transfer_and_fee_rows_expose_reference_text_and_type():
    result = parse_report("""03.10.2025
03.10.2025
Übertrag / Überweisung
1M2C345678901234
Empfänger: Beispiel GmbH
Uebertrag auf Verrechnungskonto
End-to-End-Ref.: nicht angegeben
-0,57
03.10.2025
02.10.2025
Entgelte
132C345678901234
Verwahrentgelt Gold-ETC, WKN A1JX52, gem. Abrechnung
-0,57""")

    transfer, fee = result.events
    assert transfer.bank_reference == "1M2C345678901234"
    assert transfer.bank_reference_status == "RECOGNIZED"
    assert transfer.counterparty == "Beispiel GmbH"
    assert transfer.purpose == "Uebertrag auf Verrechnungskonto"
    assert transfer.cash_movements[0].movement_type.value == "TRANSFER"
    assert transfer.event_date_type == "value_date"
    assert fee.bank_reference == "132C345678901234"
    assert fee.purpose == "Verwahrentgelt Gold-ETC, WKN A1JX52, gem. Abrechnung"
    assert fee.cash_movements[0].movement_type.value == "FEE_DEBIT"
    evidence_by_id = {item.evidence_id: item for item in result.evidence}
    assert evidence_by_id[transfer.bank_reference_evidence_ids[0]].excerpt == "1M2C345678901234"
    assert "Empfänger" in evidence_by_id[transfer.counterparty_evidence_ids[0]].excerpt
    assert "Uebertrag auf Verrechnungskonto" in evidence_by_id[transfer.purpose_evidence_ids[0]].excerpt


def test_finanzreport_unlabelled_transfer_party_is_not_guessed():
    result = parse_report("""03.10.2025
03.10.2025
Übertrag / Überweisung
1M2C345678901234
Müller GmbH
-0,57""")
    event = result.events[0]
    assert event.counterparty is MissingValue.UNKNOWN
    assert event.purpose == "Müller GmbH"


def test_finanzreport_malformed_security_reference_is_invalid_and_evidenced():
    result = parse_report("""02.09.2015
03.09.2015
Wertpapiere
BAD/2
Muster ETF Welt
WPKNR: A1JX52
-57,98""")

    event = result.events[0]
    assert event.bank_reference is MissingValue.UNKNOWN
    assert event.bank_reference_status == "INVALID"
    issue = next(item for item in result.issues if item.code == "COMDIRECT_BANK_REFERENCE_INVALID")
    assert next(item for item in result.evidence if item.evidence_id == issue.evidence_id).excerpt == "BAD/2"


def test_finanzreport_multiple_candidate_references_are_ambiguous():
    result = parse_report("""02.09.2015
03.09.2015
Wertpapiere
0MEABC123456/2
0MEABC999999/3
Muster ETF Welt
WPKNR: A1JX52
-57,98""")

    assert result.events[0].bank_reference_status == "AMBIGUOUS"
    assert result.events[0].bank_reference is MissingValue.UNKNOWN
    assert any(issue.code == "COMDIRECT_BANK_REFERENCE_AMBIGUOUS" for issue in result.issues)


def test_finanzreport_new_fields_survive_json_roundtrip():
    result = parse_report("""02.09.2015
03.09.2015
Wertpapiere
0MEABC123456/2
Muster ETF Welt
WPKNR: A1JX52 ISIN:
IE00B3RBWM25
-57,98""")
    restored = normalize_result_payload(json.loads(result.to_json()))

    event = restored["events"][0]
    assert event["security_isin"] == "IE00B3RBWM25"
    assert event["bank_reference"] == "0MEABC123456/2"
    assert {item["field"] for item in restored["evidence"]} >= {
        "booking", "bank_reference", "security_identity_name", "security_wkn", "security_isin"
    }


def test_finanzreport_document_level_balance_issue_has_balance_evidence():
    result = parse_report("""02.09.2015 02.09.2015 Gutschrift +10,00""")

    issue = next(item for item in result.issues if item.code == "BALANCE_MISMATCH")
    evidence = next(item for item in result.evidence if item.evidence_id == issue.evidence_id)
    assert evidence.field in {"opening_balance", "closing_balance"}
    assert "Saldo" in evidence.excerpt


def test_comdirect_trade_emits_directed_fx_only_for_explicit_pair():
    source = PdfDocument(
        "synthetic-trade", "b" * 64,
        (PdfPage(1, "comdirect\nWertpapierkauf\nDevisenkurs: 1 USD = 0,923456 EUR\nStk. 1,000 TEST ETF, WKN / ISIN: A1JX52 / IE00B3RBWM25\nZu Ihren Lasten EUR 100,00"),),
    )
    plugin = ComdirectPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    rate = result.events[0].exchange_rates[0]

    assert rate.rate == Decimal("0.923456")
    assert rate.base_currency == "USD"
    assert rate.quote_currency == "EUR"
    assert rate.evidence_ids
    assert next(item for item in result.evidence if item.evidence_id == rate.evidence_ids[0]).excerpt == "Devisenkurs: 1 USD = 0,923456 EUR"


def test_comdirect_trade_does_not_turn_undirected_rate_into_fx_pair():
    source = PdfDocument(
        "synthetic-trade-legacy-rate", "c" * 64,
        (PdfPage(1, "comdirect\nWertpapierkauf\nDevisenkurs: 0,923456\nStk. 1,000 TEST ETF, WKN / ISIN: A1JX52 / IE00B3RBWM25\nZu Ihren Lasten EUR 100,00"),),
    )
    plugin = ComdirectPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])

    assert not result.events[0].exchange_rates


def test_finanzreport_snapshot_keeps_usd_position_and_separates_field_sources():
    text = """comdirect
Finanzreport Nr. 7 per 31.01.2026
Depotnummer: 123456
Depot
WKN / Verwahrart
A1JX52 / Girosammelverwahrung
Muster ETF Welt
2,000 10,00 USD 20,00
Depotgesamtwert 20,00 EUR"""
    source = PdfDocument("synthetic-depot-report", "d" * 64, (PdfPage(1, text),))
    plugin = ComdirectFinanzreportPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])

    position = result.depot_snapshots[0].positions[0]
    assert position.security_id.value == "A1JX52"
    assert position.custody_type.value == "Girosammelverwahrung"
    assert position.quantity.value == Decimal("2.000")
    assert position.security_name.value == "Muster ETF Welt"
    assert position.market_value.value == Decimal("20.00")
    assert position.currency.value == "EUR"
    # 4.78: Der Kurs wird in der gedruckten Kurswährung geliefert (keine Umrechnung); der Kurswert bleibt EUR.
    assert position.price.value == Decimal("10.00")
    assert position.price_currency.value == "USD"
    assert position.price_currency.evidence_ids == position.price.evidence_ids
    assert position.security_id.evidence_ids != position.quantity.evidence_ids
    assert position.custody_type.evidence_ids != position.security_id.evidence_ids
    assert position.quantity.evidence_ids != position.market_value.evidence_ids
    evidence_by_id = {item.evidence_id: item for item in result.evidence}
    assert "A1JX52" in evidence_by_id[position.security_id.evidence_ids[0]].excerpt
    assert "Girosammelverwahrung" in evidence_by_id[position.custody_type.evidence_ids[0]].excerpt
    assert "2,000 10,00 USD 20,00" in evidence_by_id[position.quantity.evidence_ids[0]].excerpt


def test_finanzreport_position_financial_details_have_values_and_source_evidence():
    text = """comdirect
Finanzreport Nr. 7 per 31.01.2026
Depotnummer: 123456
Depot
A1JX52 / Girosammelverwahrung
Muster ETF Welt
2,000 10,00 EUR 20,00
+0,00
15,00 +5,00
Depotgesamtwert 20,00 EUR"""
    source = PdfDocument("synthetic-position-details", "e" * 64, (PdfPage(1, text),))
    plugin = ComdirectFinanzreportPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])

    position = result.depot_snapshots[0].positions[0]
    assert position.purchase_value.value == Decimal("15.00")
    assert position.purchase_value_currency.value == "EUR"
    assert position.gain_loss.value == Decimal("5.00")
    assert position.gain_loss_currency.value == "EUR"
    assert position.accrued_interest.value == Decimal("0.00")
    assert position.accrued_interest_currency.value == "EUR"
    assert position.market_value_currency.value == "EUR"
    assert position.gain_loss_currency.evidence_ids
    assert position.accrued_interest_currency.evidence_ids
    assert position.accrued_interest.evidence_ids
    evidence_by_id = {item.evidence_id: item for item in result.evidence}
    assert evidence_by_id[position.purchase_value.evidence_ids[0]].excerpt == "15,00 +5,00"
    assert evidence_by_id[position.gain_loss.evidence_ids[0]].excerpt == "15,00 +5,00"
    restored = normalize_result_payload(json.loads(result.to_json()))
    restored_position = restored["depot_snapshots"][0]["positions"][0]
    assert restored_position["purchase_value"]["value"] == "15.00"
    assert restored_position["gain_loss"]["value"] == "5.00"


def test_finanzreport_2017_layout_recognizes_wkn_only_and_depot_overview():
    text = """comdirect
Finanzreport Nr. 10 per 01.11.2017
Depotnummer: 123456
Depot +20,00
Depot
Depotbestand EUR EUR EUR
Bezeichnung Anzahl/Nominal letzter
Kurs
Währung Kurswert
Stückzinsen
Kaufwert Gewinn/Verlust
A1JX52
Muster ETF Welt
2,000 10,00 EUR 20,00
+0,00
15,00 +5,00
Depotgesamtwert 20,00 EUR"""
    source = PdfDocument("synthetic-layout-2017", "f" * 64, (PdfPage(1, text),))
    plugin = ComdirectFinanzreportPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])

    assert len(result.depot_snapshots) == 1
    assert result.depot_snapshots[0].total_value.value == Decimal("20.00")
    position = result.depot_snapshots[0].positions[0]
    assert position.security_id.value == "A1JX52"
    assert position.custody_type.value is MissingValue.UNKNOWN
    assert position.purchase_value.value == Decimal("15.00")
    assert position.gain_loss.value == Decimal("5.00")
    assert not any(issue.code == "DEPOT_OVERVIEW_MISMATCH" for issue in result.issues)
    # 4.25: belegter Gesamtwert = Positionssumme -> vollständig, Fundstelle ist die Gesamtwertzeile.
    snapshot = result.depot_snapshots[0]
    assert snapshot.completeness.value == "COMPLETE"
    assert snapshot.completeness.evidence_ids == snapshot.total_value.evidence_ids

    mismatch = PdfDocument("synthetic-layout-2017-mismatch", "e" * 64,
                           (PdfPage(1, text.replace("Depotgesamtwert 20,00", "Depotgesamtwert 25,00")),))
    mismatched = plugin.parse(mismatch, plugin.detect(mismatch)[0])
    assert any(issue.code == "DEPOT_TOTAL_MISMATCH" for issue in mismatched.issues)
    assert mismatched.depot_snapshots[0].completeness.value is MissingValue.UNKNOWN
    assert mismatched.depot_snapshots[0].completeness.evidence_ids == ()


def test_finanzreport_depot_without_recognized_positions_is_reported():
    text = """comdirect
Finanzreport Nr. 10 per 01.11.2017
Depotnummer: 123456
Depot +20,00
Depot
Depotbestand EUR EUR EUR
Unbekanntes Wertpapierlayout"""
    source = PdfDocument("synthetic-unknown-depot-layout", "9" * 64, (PdfPage(1, text),))
    plugin = ComdirectFinanzreportPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])

    issue = next(item for item in result.issues if item.code == "DEPOT_POSITIONS_UNRECOGNIZED")
    evidence = next(item for item in result.evidence if item.evidence_id == issue.evidence_id)
    assert "Depot" in evidence.excerpt


def test_finanzreport_booking_type_from_recorded_booking_label_and_sign():
    """Parserauftrag 4.37: Buchungsart nur aus belegter Vorgangsbezeichnung plus Vorzeichen; sonst OTHER."""
    rows = (
        ("Kupon", "ERTRAEGNISGUTSCHRIFT FONDS BEISPIEL", "+12,34", "DIVIDEND_CREDIT"),
        ("Wertpapiere", "FONDS BEISPIEL SPARPLAN", "-50,00", "SECURITY_BUY"),
        ("Wertpapiere", "FONDS BEISPIEL", "+20,00", "SECURITY_SELL"),
        ("Wertpapierbezug", "BEZUGSRECHT BEISPIEL", "+5,00", "OTHER"),
        ("Wertpapiereinlösung", "ANLEIHE BEISPIEL", "+100,00", "SECURITY_SELL"),
        ("Steuerverrechnung", "KAPITALERTRAGSTEUER", "-3,00", "TAX_DEBIT"),
        ("Steuerverrechnung", "ERSTATTUNG", "+1,00", "TAX_REFUND"),
        ("Storno", "KUPON BEISPIEL", "-12,34", "REVERSAL"),
        ("Lastschrift/Belast.", "Supermarkt Beispiel", "-9,99", "OTHER"),
    )
    body = "\n".join(f"0{index + 1}.09.2015\n0{index + 1}.09.2015\n{label}\n{text}\n{amount}"
                     for index, (label, text, amount, _expected) in enumerate(rows))
    result = parse_report(body)
    assert [event.cash_movements[0].movement_type.value for event in result.events] == [row[3] for row in rows]
    assert [event.cash_movements[0].amount for event in result.events] == [
        Decimal(row[2].replace(",", ".")) for row in rows], "Beträge unverändert"


def test_finanzreport_booking_type_helper_keeps_interest_debits_apart():
    from portman_parsers.plugins.comdirect import _finanzreport_booking_type

    assert _finanzreport_booking_type("Sollzinsen Dispositionskredit", Decimal("-4.20")).value == "INTEREST_DEBIT"
    assert _finanzreport_booking_type("Sollzinsen", Decimal("4.20")) is None
    assert _finanzreport_booking_type("01.10.2015 01.10.2015 Kupon X", Decimal("1")).value == "DIVIDEND_CREDIT"
    assert _finanzreport_booking_type("Kupon X", Decimal("-1")) is None, "Gutschriftbezeichnung mit Belastung bleibt offen"
    assert _finanzreport_booking_type("Kontoabschluss", Decimal("-1.00")) is None
