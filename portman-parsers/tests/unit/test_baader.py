from decimal import Decimal

import pytest

from portman_parsers.api import CashStatus, MissingValue, PdfDocument, PdfPage
from portman_parsers.plugins import BaaderPlugin
from portman_parsers.registry.registry import default_registry
from portman_parsers.validation import validate_parsed_document


def document(text, identity="baader"):
    return PdfDocument(identity, "a" * 64, (PdfPage(1, text),), identity + ".pdf")


TRADE = """Baader Bank AG
Depot-Nr.: 1234567890
Referenz-Nr.: 12345
Wertpapierabrechnung: {kind}
ISIN: DE000BASF111 WKN: BASF11
STK 2  BASF SE  EUR 60,00
Kurswert EUR 120,00
{costs}{direction} Konto 1234567005 Valuta: 03.07.2026 EUR {net}
Details zur Ausführung:
Handelsdatum Handelsuhrzeit
01.07.2026 10:00:00
Verwahrart: Girosammelverwahrung
"""


def trade(kind="Kauf", costs="", net="120,00"):
    return TRADE.format(kind=kind, costs=costs, direction="Zu Lasten" if kind == "Kauf" else "Zu Gunsten", net=net)


def test_registry_trade_preserves_cash_security_fee_tax_and_idempotency():
    source = document(trade(costs="Mindermengenzuschlag Finanzen.net EUR 1,00\nKapitalertragsteuer EUR 25,00\n", net="146,00"))
    registry = default_registry()
    detection = registry.select(source)
    result = registry.parse(source, detection)
    event = result.events[0]
    assert (detection.handler_id, event.kind, event.event_date.isoformat()) == ("wertpapierabrechnung", "BUY", "2026-07-01")
    assert event.cash_movements[0].amount == Decimal("-146.00")
    assert event.cash_movements[0].status is CashStatus.EXPECTED
    assert event.cash_movements[0].status_evidence_ids == event.cash_movements[0].evidence_ids
    assert event.cash_movements[0].value_date.isoformat() == "2026-07-03"
    assert event.cash_movements[0].value_date_evidence_ids
    assert event.security_movements[0].quantity == Decimal("2")
    assert event.fee_events[0].amount == Decimal("1.00")
    assert event.tax_events[0].actually_withheld_tax == Decimal("25.00")
    assert event.trades[0].value_date.isoformat() == "2026-07-03"
    again = registry.parse(source, detection)
    assert result.to_json() == again.to_json()
    assert not validate_parsed_document(result)


def test_sale_with_stock_loss_pot_keeps_tax_detail_and_settlement_date():
    source = document(trade("Verkauf", net="120,00") + """
Merkposten / Steuertöpfe vorher Erhöhung/Reduktion nachher
Aktienverlusttopf (AVT) EUR 1,00 EUR 4,25 EUR 5,25
Kapitalertragsteuer EUR 7,00 EUR 0,00 EUR 7,00
Bemessungsgrundlagen Steuerpflicht brutto Steuerpflicht netto
Bemessungsgrundlage zur KESt (Aktiengewinne) EUR 4,25 - EUR 0,00
""")
    registry = default_registry()
    result = registry.parse(source, registry.select(source))
    event, = result.events
    tax, = event.tax_events
    assert tax.components == ()
    assert (tax.assessment_basis, tax.taxable_amount) == (Decimal("-4.25"), Decimal(0))
    state, = result.loss_offsets
    pot, = state.pots
    assert (pot.pot, pot.before, pot.after) == ("STOCK_LOSSES", Decimal("1.00"), Decimal("5.25"))
    assert state.value_date == event.cash_movements[0].value_date == event.trades[0].value_date
    assert state.value_date.isoformat() == "2026-07-03"
    assert pot.evidence_ids
    assert not validate_parsed_document(result)


def test_sale_with_complete_tax_calculation_has_zero_creditable_foreign_tax():
    body = trade("Verkauf", costs="Kapitalertragsteuer EUR 5,00\n", net="115,00") + """
Darstellung der steuerlichen Berechnungsgrundlagen:
Bemessungsgrundlage zur KESt (Aktiengewinne) EUR 20,00 EUR 20,00
"""
    result = parse_result(body, "sale-no-foreign-tax")
    tax = result.events[0].tax_events[0]
    assert tax.creditable_foreign_tax == Decimal("0")
    assert len(tax.creditable_foreign_tax_evidence_ids) >= 3
    with_foreign = parse_result(body + "Quellensteuertopf EUR 1,00 EUR 1,00 - EUR 0,00\n", "sale-foreign-pot")
    assert with_foreign.events[0].tax_events[0].creditable_foreign_tax is MissingValue.UNKNOWN


@pytest.mark.parametrize("label", ["Mindermengenzuschlag", "Mindermengenzuschlag Finanzen.net"])
def test_small_order_surcharge_with_and_without_platform_suffix_is_a_fee_4_69(label):
    plugin = BaaderPlugin()
    buy = document(trade(costs=f"{label} EUR 1,00\n", net="121,00"))
    event = plugin.parse(buy, plugin.detect(buy)[0]).events[0]
    assert event.cash_movements[0].amount == Decimal("-121.00")
    assert event.fee_events[0].amount == Decimal("1.00")
    sale = document(trade("Verkauf", f"{label} EUR 1,00\n", "119,00"))
    event = plugin.parse(sale, plugin.detect(sale)[0]).events[0]
    assert event.cash_movements[0].amount == Decimal("119.00")
    assert event.fee_events[0].amount == Decimal("1.00")


def test_unknown_fee_line_still_fails_the_settlement_check_4_69():
    plugin = BaaderPlugin()
    source = document(trade(costs="Handelsplatzzuschlag EUR 1,00\n", net="121,00"))
    with pytest.raises(ValueError, match="Abrechnungsbetrag"):
        plugin.parse(source, plugin.detect(source)[0])


def test_sale_direction_and_zero_settlement_remain_supported():
    plugin = BaaderPlugin()
    source = document(trade("Verkauf"))
    event = plugin.parse(source, plugin.detect(source)[0]).events[0]
    assert event.cash_movements[0].amount == Decimal("120.00")
    assert event.security_movements[0].quantity == Decimal("-2")
    zero = trade("Verkauf", "Mindermengenzuschlag Finanzen.net EUR 120,00\n", "0,00")
    zero = zero.replace("Zu Gunsten Konto 1234567005", "Total")
    event = plugin.parse(document(zero, "zero"), plugin.detect(document(zero, "zero"))[0]).events[0]
    assert event.cash_movements[0].amount == 0


def test_quarter_snapshot_reconciles_positions_and_total():
    text = """Baader Bank AG
Depot-Nr.: 1234567890
Quartalsaufstellung
MIFID II per 30.06.2026
Aktien und aktienähnliche
Stück 10 WKN: BASF11 EUR 50,000 500,00 EUR
ISIN: DE000BASF111
BASF SE
Depotwert 500,00 EUR
"""
    plugin = BaaderPlugin()
    source = document(text)
    snapshot = plugin.parse(source, plugin.detect(source)[0]).depot_snapshots[0]
    assert snapshot.as_of.value.isoformat() == "2026-06-30"
    assert snapshot.positions[0].quantity.value == Decimal("10")
    assert snapshot.total_value.value == Decimal("500.00")
    assert snapshot.completeness.value == "COMPLETE"
    assert snapshot.completeness.evidence_ids == snapshot.total_value.evidence_ids
    assert snapshot.positions[0].security_id.value == "DE000BASF111"
    assert snapshot.positions[0].security_wkn.value == "BASF11"
    assert snapshot.positions[0].security_wkn.evidence_ids
    # 4.75: Kurswährung aus der Bestandszeile.
    assert snapshot.positions[0].price_currency.value == "EUR"
    assert snapshot.positions[0].price_currency.evidence_ids == snapshot.positions[0].price.evidence_ids
    with pytest.raises(ValueError, match="Positionssumme"):
        changed = document(text.replace("Depotwert 500,00", "Depotwert 501,00"), "changed")
        plugin.parse(changed, plugin.detect(changed)[0])


def test_snapshot_position_without_price_is_kept_with_unknown_value_4_62():
    """4.62: „Kurs nicht vorhanden“ – Stückzahl belegt, Kurswert unbekannt, Depotwert ohne diese Position."""
    text = """Baader Bank AG
Depot-Nr.: 1234567890
Depotauszug per 31.12.2025
Stück 10 WKN: BASF11 EUR 50,000 500,00 EUR
ISIN: DE000BASF111
BASF SE
Stück 12,34 WKN: 999999 Kurs nicht vorhanden
ISIN: US0000000002
Beispiel Corp.
Depotwert 500,00 EUR
"""
    plugin = BaaderPlugin()
    source = document(text, "ohne-kurs")
    snapshot = plugin.parse(source, plugin.detect(source)[0]).depot_snapshots[0]
    assert [(p.security_id.value, p.quantity.value) for p in snapshot.positions] == [
        ("DE000BASF111", Decimal("10")), ("US0000000002", Decimal("12.34"))]
    assert snapshot.positions[1].market_value.value == MissingValue.UNKNOWN
    assert snapshot.completeness.value == "COMPLETE"
    with pytest.raises(ValueError, match="unbekanntem Format"):
        broken = document(text.replace("Kurs nicht vorhanden", "Kurs folgt"), "unbekannt")
        plugin.parse(broken, plugin.detect(broken)[0])


def test_dividend_reversal_is_read_without_guessed_original_link():
    """Ein Baader-Storno nennt keine Originalreferenz: REVERSAL mit belegter Stückzahl, ohne geratene Verknüpfung."""
    template = """Baader Bank AG
Depot-Nr.: 1234567890
Vorgangs-Nr.: 11112222
Referenz-Nr.: {reference}
Dividendenabrechnung {storno}
Nominale ISIN: DE000BASF111 WKN: BASF11 Ausschüttung
STK 2,5 BASF SE  EUR 0,40 p.STK
Kapitalertragsteuer EUR 0,10 -
Zu Gunsten Konto 1234567005 Valuta: 15.02.2026 EUR 0,90
"""
    plugin = BaaderPlugin()
    original = document(template.format(reference="100000001", storno=""), "original")
    reversal = document(template.format(reference="100000002", storno="STORNO"), "reversal")
    first_result = plugin.parse(original, plugin.detect(original)[0])
    assert first_result.attributes["quantity"] == "2.5"
    first = first_result.events[0]
    result = plugin.parse(reversal, plugin.detect(reversal)[0])
    second = result.events[0]
    assert (first.kind, second.kind) == ("DIVIDEND", "REVERSAL")
    assert first.cash_movements[0].amount == Decimal("0.90")
    assert second.cash_movements[0].amount == Decimal("-0.90")
    assert second.reversal_of_event_id is None
    assert second.reversal_details.quantity == Decimal("2.5") and second.reversal_details.quantity_evidence_ids
    assert second.reversal_details.original_reference is MissingValue.UNKNOWN
    assert second.event_id != first.event_id
    changed = document(template.format(reference="100000003", storno="STORNO").replace("2,5", "2,6"), "changed")
    assert plugin.parse(changed, plugin.detect(changed)[0]).events[0].reversal_details.quantity == Decimal("2.6")

def test_transfer_has_only_documented_security_effect():
    text = """Baader Bank AG
Depot-Nr.: 1234567890
Depoteinlieferung
Nominale ISIN: DE000BASF111 WKN: BASF11 Lieferung
STK 2 BASF SE
Lagerstelle: 123 Valuta: 01.07.2026
EINLIEFERUNG-123.45
"""
    plugin = BaaderPlugin()
    source = document(text)
    event = plugin.parse(source, plugin.detect(source)[0]).events[0]
    assert event.kind == "TRANSFER_IN" and event.security_movements[0].quantity == 2
    assert not event.cash_movements
    details = event.transfer_details
    assert details.direction == "INBOUND" and details.target_depot_ref == "1234567890"
    assert details.source_depot_ref is MissingValue.UNKNOWN and not details.source_depot_ref_evidence_ids
    assert (details.security_isin, details.quantity, details.reference) == ("DE000BASF111", Decimal("2"), "123.45")
    assert details.transfer_date.isoformat() == "2026-07-01"
    result = plugin.parse(source, plugin.detect(source)[0])
    excerpts = {item.evidence_id: item.excerpt for item in result.evidence}
    assert excerpts[details.direction_evidence_ids[0]] == "Depoteinlieferung"
    assert excerpts[details.target_depot_ref_evidence_ids[0]].startswith("Depot-Nr.:")


def test_transfer_out_names_own_depot_as_source_and_leaves_target_unknown():
    text = """Baader Bank AG
Depot-Nr.: 1234567890
Depotauslieferung
Nominale ISIN: DE000BASF111 WKN: BASF11 Lieferung
STK 0,5 BASF SE
Lagerstelle: 123 Valuta: 01.07.2026
AUSLIEFERUNG-123.46
"""
    plugin = BaaderPlugin()
    source = document(text, "out")
    event = plugin.parse(source, plugin.detect(source)[0]).events[0]
    assert event.kind == "TRANSFER_OUT" and event.security_movements[0].quantity == Decimal("-0.5")
    details = event.transfer_details
    assert details.direction == "OUTBOUND" and details.quantity == Decimal("0.5")
    assert details.source_depot_ref == "1234567890" and details.target_depot_ref is MissingValue.UNKNOWN


def test_transfer_with_contradicting_titles_is_rejected():
    text = """Baader Bank AG
Depot-Nr.: 1234567890
Depoteinlieferung
Depotauslieferung
Nominale ISIN: DE000BASF111 WKN: BASF11 Lieferung
STK 2 BASF SE
Lagerstelle: 123 Valuta: 01.07.2026
EINLIEFERUNG-123.45
"""
    plugin = BaaderPlugin()
    source = document(text, "both")
    with pytest.raises(ValueError, match="Übertragsrichtung"):
        plugin.parse(source, plugin.detect(source)[0])


def test_krypto_document_without_purchase_details_is_not_selected():
    source = document("Baader Bank AG\nDepot-Nr.: 1234567890\nAbrechnung über den Kauf von Kryptowerten\nBitcoin")
    assert not BaaderPlugin().detect(source)


CRYPTO = """Baader Bank AG Weihenstephaner Straße 4 85716 Unterschleißheim
Stammnr.: 1234567
Vorgangs-Nr.: KRY 000000012345
Abrechnung über den Kauf von Kryptowerten
Auftragsdatum 14.10.2026
Nominale Kennung: MCN Kurs
STK {quantity} Muster Coin EUR {price}
Ausführungsplatz: außerbörslich Muster Markets BV
Kurswert EUR {gross}
{extra}Zu Lasten Konto 1234567005 Valuta: 16.10.2026 EUR {total}
STK {quantity} EUR {price} Muster Markets BV 14.10.2026 10:00:00:00
"""


def crypto(quantity="0,00050000", price="50.000,000", gross="25,00", total="25,00", extra=""):
    return document(CRYPTO.format(quantity=quantity, price=price, gross=gross, total=total, extra=extra), "krypto")


def test_crypto_purchase_4_70_keeps_printed_values_ticker_and_expected_cash():
    source = crypto()
    registry = default_registry()
    detection = registry.select(source)
    result = registry.parse(source, detection)
    event = result.events[0]
    assert (detection.plugin_id, detection.handler_id) == ("baader.pdf", "kryptoabrechnung")
    assert (event.kind, event.event_date.isoformat(), event.security_ticker, event.security_name) == ("BUY", "2026-10-14", "MCN", "Muster Coin")
    assert event.security_isin is MissingValue.UNKNOWN and event.security_wkn is MissingValue.UNKNOWN
    assert (event.bank_reference, event.bank_reference_status) == ("KRY 000000012345", "RECOGNIZED")
    cash, = event.cash_movements
    assert (cash.amount, cash.currency, cash.status, cash.account_ref, cash.value_date.isoformat()) == (
        Decimal("-25.00"), "EUR", CashStatus.EXPECTED, "Baader Konto 1234567005", "2026-10-16")
    security, = event.security_movements
    assert (security.security_id, security.quantity, security.depot_id) == ("MCN", Decimal("0.00050000"), None)
    trade, = event.trades
    assert (trade.price, trade.market_value, trade.settlement_amount) == (Decimal("50000.000"), Decimal("25.00"), Decimal("25.00"))
    assert not result.depots and not event.fee_events and not event.tax_events
    assert result.to_json() == registry.parse(source, detection).to_json()
    assert '"security_ticker":"MCN"' in result.to_json()
    assert not validate_parsed_document(result)


@pytest.mark.parametrize("changes, message", [
    ({"gross": "26,00", "total": "26,00"}, "Kurswert"),
    ({"total": "25,01"}, "Abrechnungsbetrag"),
    ({"extra": "Provision EUR 1,00\n", "total": "26,00"}, "Entgelt"),
])
def test_crypto_purchase_rejects_inconsistent_or_unsupported_values(changes, message):
    plugin = BaaderPlugin()
    source = crypto(**changes)
    with pytest.raises(ValueError, match=message):
        plugin.parse(source, plugin.detect(source)[0])


def test_crypto_purchase_rejects_sale_or_storno():
    plugin = BaaderPlugin()
    source = document(crypto().pages[0].text.replace("Zu Lasten Konto", "Storno\nZu Lasten Konto"), "krypto-storno")
    with pytest.raises(ValueError, match="nur Käufe"):
        plugin.parse(source, plugin.detect(source)[0])


def test_ticker_requires_identity_evidence_and_format():
    from portman_parsers.api import FinancialEvent
    with pytest.raises(ValueError, match="ticker"):
        FinancialEvent("e", "d", "BUY", security_ticker="btc", security_identity_evidence_ids=("x",))
    with pytest.raises(ValueError, match="evidence"):
        FinancialEvent("e", "d", "BUY", security_ticker="BTC")


def test_crypto_related_security_name_does_not_exclude_regular_documents():
    plugin = BaaderPlugin()
    source = document(trade().replace("DE000BASF111 WKN: BASF11", "DE000A1TNV91 WKN: A1TNV9").replace("BASF SE", "Bitcoin Group SE"))
    assert plugin.detect(source)[0].handler_id == "wertpapierabrechnung"
    assert plugin.parse(source, plugin.detect(source)[0]).events[0].security_isin == "DE000A1TNV91"
    quarter = document(
        """Baader Bank AG
Depot-Nr.: 1234567890
Quartalsaufstellung
MIFID II per 30.06.2026
Stück 10 WKN: A1TNV9 EUR 50,000 500,00 EUR
ISIN: DE000A1TNV91
Bitcoin Group SE
Depotwert 500,00 EUR
""",
        "crypto-name-quarter",
    )
    assert plugin.detect(quarter)[0].handler_id == "quartalsaufstellung"
    assert plugin.parse(quarter, plugin.detect(quarter)[0]).depot_snapshots[0].positions[0].security_id.value == "DE000A1TNV91"


def test_trade_rejects_unverified_storno_and_preserves_wkn():
    plugin = BaaderPlugin()
    source = document(trade())
    event = plugin.parse(source, plugin.detect(source)[0]).events[0]
    assert event.security_wkn == "BASF11"
    storno = document(trade().replace("Wertpapierabrechnung: Kauf", "Wertpapierabrechnung: Kauf Storno"), "storno")
    with pytest.raises(ValueError, match="Stornobeleg"):
        plugin.parse(storno, plugin.detect(storno)[0])


def test_same_trade_reference_keeps_event_identity_without_actual_cash_booking():
    plugin = BaaderPlugin()
    first = document(trade(), "first")
    second = PdfDocument("second", "b" * 64, (PdfPage(1, trade()),), "second.pdf")
    first_event = plugin.parse(first, plugin.detect(first)[0]).events[0]
    second_event = plugin.parse(second, plugin.detect(second)[0]).events[0]
    assert first_event.event_id == second_event.event_id
    assert first_event.cash_movements[0].movement_id == second_event.cash_movements[0].movement_id
    assert len(first_event.cash_movements) == len(second_event.cash_movements) == 1
    assert first_event.cash_movements[0].status is CashStatus.EXPECTED


def test_advance_tax_rejects_unreconciled_components():
    source = document("""Baader Bank AG
Depot-Nr.: 1234567890
Vorabpauschale
Referenz-Nr.: 12345
Nominale ISIN: DE000BASF111 WKN: BASF11
STK 2 BASF SE
Kapitalertragsteuer EUR 1,00
Zu Lasten Konto 1234567005 Valuta: 03.07.2026 EUR 2,00
""")
    plugin = BaaderPlugin()
    with pytest.raises(ValueError, match="Steuerkomponenten"):
        plugin.parse(source, plugin.detect(source)[0])


def test_zero_advance_tax_keeps_tax_event_and_evidenced_basis():
    source = document(
        """Baader Bank AG
Depot-Nr.: 1234567890
Vorabpauschale
Referenz-Nr.: 12345
Nominale ISIN: DE000BASF111 WKN: BASF11
STK 2 BASF SE
Bemessungsgrundlage zur Kapitalertragsteuer EUR 2,00 EUR 1,40
Zu Lasten Konto 1234567005 Valuta: 03.07.2026 EUR 0,00
""",
        "zero-advance",
    )
    plugin = BaaderPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    event = result.events[0]
    assert event.cash_movements[0].amount == 0
    assert event.tax_events[0].kind == "ADVANCE_TAX"
    assert event.tax_events[0].components == ()
    assert event.tax_events[0].taxable_basis == Decimal("1.40")
    assert event.tax_events[0].actually_withheld_tax == 0
    # Ohne Zeile "Zahltag" ist der Zufluss nicht belegt: Steuerjahr bleibt unbekannt, kein Buchungstag erfunden.
    assert event.tax_events[0].tax_year is None
    assert event.tax_events[0].accrual_date is None
    assert event.tax_events[0].booking_date is MissingValue.UNKNOWN
    basis_id = event.tax_events[0].evidence_ids[0]
    assert next(item for item in result.evidence if item.evidence_id == basis_id).excerpt.startswith("Bemessungsgrundlage")
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]


def test_advance_tax_components_carry_own_evidence_and_cash_stays_expected():
    """Parserauftrag 4.26: Steuerbetrag je Steuerart mit eigener Fundstelle; keine Kontobuchung behauptet."""
    source = document(
        """Baader Bank AG
Depot-Nr.: 1234567890
Vorabpauschale
Referenz-Nr.: 12345
Nominale ISIN: DE000BASF111 WKN: BASF11
STK 2 BASF SE
Zahlungszeitraum: 01.01.2025 - 31.12.2025
Zahltag: 02.01.2026
Kapitalertragsteuer EUR 1,00
Solidaritätszuschlag EUR 0,05
Zu Lasten Konto 1234567005 Valuta: 02.01.2026 EUR 1,05
""",
        "advance-components",
    )
    plugin = BaaderPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    event = result.events[0]
    tax = event.tax_events[0]
    excerpts = {item.evidence_id: item.excerpt for item in result.evidence}
    assert [(item.kind, item.amount) for item in tax.components] == [
        ("CAPITAL_GAINS_TAX", Decimal("1.00")), ("SOLIDARITY_SURCHARGE", Decimal("0.05"))]
    assert [excerpts[item.evidence_ids[0]].split()[0] for item in tax.components] == [
        "Kapitalertragsteuer", "Solidaritätszuschlag"]
    assert event.cash_movements[0].status is CashStatus.EXPECTED
    assert event.security_movements == ()
    # 4.26: Steuerjahr und Zufluss aus "Zahltag" (nicht aus dem Zahlungszeitraum 2025), mit eigener Fundstelle.
    assert (tax.tax_year, tax.accrual_date.isoformat()) == (2026, "2026-01-02")
    assert tax.tax_year_evidence_ids == tax.accrual_date_evidence_ids
    assert excerpts[tax.accrual_date_evidence_ids[0]].startswith("Zahltag:")
    assert tax.booking_date is MissingValue.UNKNOWN
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]


STATEMENT_VERTICAL = """Baader Bank AG Musterstraße 1 85716 Unterschleißheim
Konto-Nr.: 1234567005
IBAN: DE00 7003 3100 1234 5670 05
Perioden-Kontoauszug: EUR-Konto
Periodenauszugs-Nr. 026001
Erläuterungen
Buchungstag
Valuta
Gutschrift
100,00
Belastung
in EUR
in EUR
Kontostand in EUR am 31.05.2026
01.06.2026
01.06.2026
250,00
Gutschrift
Max Muster
DE00500105170000000000
Einlage
Vorgangs-Nr.: 900000001
02.06.2026
04.06.2026
Kauf
120,00
-
BASF SE NA O.N.
ISIN DE000BASF111
STK 2
Vorgangs-Nr.: WWUM 00000012345
05.06.2026
03.06.2026
0,39
Coupons/Dividende
BASF SE NA O.N.
ISIN DE000BASF111
STK 2
Vorgangs-Nr.: WWEK 00000777
06.06.2026
06.06.2026
Krypto Kauf
24,99
-
KRY 000000000001
Bitcoin STK 0,0004
Kurs EUR 62.475,000
Vorgangs-Nr.: A
Übertrag:
205,40
Seite 1/2
"""
STATEMENT_ROWS = """Perioden-Kontoauszug: EUR-Konto
Fortsetzung: Konto-Nr.: 1234567005
Buchungstag Erläuterungen Valuta Belastung Gutschrift
Übertrag: 205,40
in EUR in EUR
08.06.2026 Steuerausgleich 08.06.2026 0,14 - Vorgangs-Nr.: AASE 10000001
09.06.2026 Verkauf 11.06.2026 60,00 BASF SE NA O.N.
ISIN DE000BASF111
STK 1 -
Vorgangs-Nr.: WWUM 00000012399
Kontostand in EUR am 30.06.2026 265,26
Seite 2/2
"""


def statement_document():
    return PdfDocument("baader-konto", "b" * 64, (PdfPage(1, STATEMENT_VERTICAL), PdfPage(2, STATEMENT_ROWS)), "baader-konto.pdf")


def test_period_statement_books_actual_rows_from_both_text_layouts_4_60():
    source = statement_document()
    registry = default_registry()
    detection = registry.select(source)
    result = registry.parse(source, detection)
    validate_parsed_document(result)
    assert detection.handler_id == "periodenkontoauszug"
    rows = [(e.event_date.isoformat(), e.cash_movements[0].value_date.isoformat(), e.cash_movements[0].amount,
             e.cash_movements[0].movement_type.value, None if isinstance(e.bank_reference, MissingValue) else e.bank_reference,
             None if isinstance(e.security_isin, MissingValue) else e.security_isin) for e in result.events]
    assert rows == [
        ("2026-06-01", "2026-06-01", Decimal("250.00"), "DEPOSIT", "900000001", None),
        ("2026-06-02", "2026-06-04", Decimal("-120.00"), "SECURITY_BUY", "12345", "DE000BASF111"),
        ("2026-06-05", "2026-06-03", Decimal("0.39"), "DIVIDEND_CREDIT", "777", "DE000BASF111"),
        ("2026-06-06", "2026-06-06", Decimal("-24.99"), "OTHER", None, None),
        ("2026-06-08", "2026-06-08", Decimal("-0.14"), "TAX_DEBIT", "10000001", None),
        ("2026-06-09", "2026-06-11", Decimal("60.00"), "SECURITY_SELL", "12399", "DE000BASF111"),
    ]
    assert all(e.cash_movements[0].status == CashStatus.ACTUAL for e in result.events)
    balances = {b.balance_type.value: (b.as_of.value.isoformat(), b.amount.value) for b in result.account_balances}
    assert balances == {"opening": ("2026-05-31", Decimal("100.00")), "closing": ("2026-06-30", Decimal("265.26"))}
    opening, closing = balances["opening"][1], balances["closing"][1]
    assert opening + sum(e.cash_movements[0].amount for e in result.events) == closing
    assert result.accounts[0].iban.value == "DE00700331001234567005"
    assert "Max Muster" in result.events[0].purpose and "Kauf BASF SE NA O.N." in result.events[1].purpose


def test_statement_crypto_purchase_carries_printed_quantity_and_price_4_71():
    result = default_registry().parse(statement_document(), default_registry().select(statement_document()))
    crypto = [event for event in result.events if event.purpose.startswith("Krypto Kauf")]
    assert len(crypto) == 1 and crypto[0].kind == "CASH_BOOKING"
    trade = crypto[0].trades[0]
    assert (trade.side, trade.security_name, trade.quantity, trade.price, trade.price_currency, trade.settlement_amount) == (
        "BUY", "Bitcoin", Decimal("0.0004"), Decimal("62475.000"), "EUR", Decimal("24.99"))
    assert trade.evidence_ids == crypto[0].evidence_ids
    assert all(not event.trades for event in result.events
               if event is not crypto[0] and event.cash_movements[0].movement_type.value != "SECURITY_BUY")


@pytest.mark.parametrize("printed, expected", [
    ("STK 0,608", Decimal("0.608")),
    ("STK 1.234,608", Decimal("1234.608")),
    ("STK 0", None),
    ("STK 0,608 STK 0,609", None),
    ("STK 0,608oops", None),
])
def test_period_statement_only_carries_unambiguous_positive_stock_purchase_quantity(printed, expected):
    text = STATEMENT_VERTICAL.replace("STK 2\nVorgangs-Nr.: WWUM", printed + "\nVorgangs-Nr.: WWUM")
    source = PdfDocument("baader-konto", "b" * 64, (PdfPage(1, text), PdfPage(2, STATEMENT_ROWS)), "baader-konto.pdf")
    registry = default_registry()
    result = registry.parse(source, registry.select(source))
    validate_parsed_document(result)
    purchase, = [event for event in result.events if event.cash_movements[0].movement_type.value == "SECURITY_BUY"]
    assert purchase.kind == "CASH_BOOKING"
    assert purchase.cash_movements[0].amount == Decimal("-120.00")
    if expected is None:
        assert not purchase.trades
    else:
        trade, = purchase.trades
        assert (trade.isin, trade.quantity, trade.price, trade.evidence_ids) == (
            "DE000BASF111", expected, MissingValue.UNKNOWN, purchase.evidence_ids)


def test_statement_crypto_purchase_without_matching_price_stays_cash_only_4_71():
    # Kurs passt nicht zur Belastung, andere Kurswährung, kein Kurs im Buchungstext.
    for changed in ("Kurs EUR 70.000,000\n", "Kurs USD 62.475,000\n", ""):
        text = STATEMENT_VERTICAL.replace("Kurs EUR 62.475,000\n", changed)
        source = PdfDocument("baader-konto", "b" * 64, (PdfPage(1, text), PdfPage(2, STATEMENT_ROWS)), "baader-konto.pdf")
        result = default_registry().parse(source, default_registry().select(source))
        crypto = [event for event in result.events if event.purpose.startswith("Krypto Kauf")]
        assert len(crypto) == 1 and crypto[0].trades == ()
        assert crypto[0].cash_movements[0].amount == Decimal("-24.99")


def test_daily_statement_has_its_own_handler_and_detection_needs_title_4_60():
    text = STATEMENT_VERTICAL.replace("Perioden-Kontoauszug", "Tageskontoauszug").split("Übertrag:")[0] + "Kontostand in EUR am 06.06.2026\n480,40\n"
    source = PdfDocument("baader-tag", "c" * 64, (PdfPage(1, text),), "baader-tag.pdf")
    registry = default_registry()
    detection = registry.select(source)
    assert detection.handler_id == "tageskontoauszug"
    result = registry.parse(source, detection)
    validate_parsed_document(result)
    assert len(result.events) == 4
    assert BaaderPlugin().detect(document(text.replace("Tageskontoauszug: EUR-Konto", "Kontoübersicht"))) == ()


def test_first_period_statement_uses_printed_undated_zero_balance():
    text = STATEMENT_VERTICAL.replace("Gutschrift\n100,00\n", "Gutschrift\n0,00\n").replace(
        "Kontostand in EUR am 31.05.2026\n", "Kontostand in EUR am\n").replace("205,40", "105,40")
    following = STATEMENT_ROWS.replace("205,40", "105,40").replace("265,26", "165,26")
    book = PdfDocument("baader-konto", "b" * 64, (PdfPage(1, text), PdfPage(2, following)), "baader-konto.pdf")
    registry = default_registry()
    result = registry.parse(book, registry.select(book))
    validate_parsed_document(result)
    opening, closing = result.account_balances
    assert (opening.as_of.value.isoformat(), opening.as_of.source.value, opening.amount.value) == (
        "2026-05-31", "DERIVED", Decimal("0.00"))
    assert opening.amount.source.value == "PDF"
    assert result.events[0].event_date.isoformat() == "2026-06-01"
    assert sum(movement.amount for event in result.events for movement in event.cash_movements) == closing.amount.value

    nonzero = PdfDocument("baader-konto", "b" * 64, (PdfPage(1, text.replace("Gutschrift\n0,00\n", "Gutschrift\n1,00\n")),
                                                   PdfPage(2, following)), "baader-konto.pdf")
    with pytest.raises(ValueError, match="Datum des Anfangssaldos fehlt"):
        registry.parse(nonzero, registry.select(nonzero))


def test_statement_without_closing_balance_is_rejected_4_60():
    source = PdfDocument("baader-kaputt", "d" * 64, (PdfPage(1, STATEMENT_VERTICAL),), "baader-kaputt.pdf")
    with pytest.raises(ValueError, match="Endsaldo"):
        BaaderPlugin().parse(source, default_registry().select(source))


ACTION_SPLIT = """Baader Bank AG
Depot-Nr.: 1234567001
Vorgangs-Nr.: 30000001
Referenz-Nr.: 580000001
Buchungsanzeige
Split
Ausbuchung aus Depot 1234567001 per 10.06.2026
Nominale ISIN: US0378331005 WKN: 865985
STK 1,75 Muster Corp.
Einbuchung in Depot 1234567001 per 10.06.2026
Nominale ISIN: US0378331005 WKN: 865985
STK 17,50 Muster Corp.
Verhältnis: 1 : 10
"""
ACTION_BONUS = """Baader Bank AG
Depot-Nr.: 1234567001
Referenz-Nr.: 790000001
Buchungsanzeige
KapitalveränderungBonusaktien
Ex-Tag: 10.06.2026
Nominale ISIN: WKN:A0M4W9
STK 7 Muster Co. Ltd.
EinbuchunginDepot1234567001per10.06.2026
Nominale ISIN: WKN:A0M4W9
STK 8,40 Muster Co. Ltd.
Verhältnis: 10:12
"""


def parse_action(text, identity):
    source = document(text, identity)
    registry = default_registry()
    detection = registry.select(source)
    result = registry.parse(source, detection)
    validate_parsed_document(result)
    return detection, result.events[0]


def test_split_books_net_addition_with_ratio_of_additional_shares_4_61():
    detection, event = parse_action(ACTION_SPLIT, "split")
    details = event.corporate_action_details
    assert (detection.handler_id, event.kind, event.event_date.isoformat()) == ("kapitalmassnahme", "STOCK_SPLIT", "2026-06-10")
    assert [(m.security_id, m.quantity) for m in event.security_movements] == [("US0378331005", Decimal("15.75"))]
    assert (details.ratio_held, details.ratio_received, details.record_date.isoformat()) == (Decimal("1"), Decimal("9"), "2026-06-10")


def test_bonus_shares_without_word_spacing_use_wkn_when_isin_is_missing_4_61():
    _detection, event = parse_action(ACTION_BONUS, "bonus")
    assert [(m.security_id, m.quantity) for m in event.security_movements] == [("A0M4W9", Decimal("8.40"))]
    assert (event.corporate_action_details.ratio_held, event.corporate_action_details.ratio_received) == (Decimal("10"), Decimal("12"))
    assert event.security_isin == MissingValue.UNKNOWN and event.security_wkn == "A0M4W9"


def test_cost_adjustment_notice_and_storno_carry_no_shares_4_61():
    for title in ("NeuabrechnungmitAnschaffungskosten", "AnpassungsteuerlicherAnschaffungskosten STORNO"):
        text = ACTION_BONUS.replace("KapitalveränderungBonusaktien", title).replace("Verhältnis: 10:12", "Verhältnis: 10:8").replace("8,40", "5,60")
        _detection, event = parse_action(text, "notice")
        assert (event.kind, event.security_movements, event.cash_movements) == ("CORPORATE_ACTION_NOTICE", (), ())


def test_cost_adjustment_notice_links_existing_date_with_and_without_booking_block():
    for remove_booking in (False,True):
        text = ACTION_BONUS.replace("KapitalveränderungBonusaktien","NeuabrechnungmitAnschaffungskosten")
        if remove_booking:
            text = text.replace("EinbuchunginDepot1234567001per10.06.2026","")
        source = document(text,"notice-date")
        plugin = BaaderPlugin()
        result = plugin.parse(source,plugin.detect(source)[0])
        event, = result.events
        proof, = [e for e in result.evidence if e.evidence_id in event.event_date_evidence_ids]
        assert proof.field == "event_date" and proof.excerpt == "10.06.2026"
        assert event.event_date.isoformat() == "2026-06-10"
        assert not event.security_movements and not event.cash_movements


def test_inconsistent_split_quantities_are_rejected_4_61():
    source = document(ACTION_SPLIT.replace("STK 17,50", "STK 17,00"), "split-falsch")
    with pytest.raises(ValueError, match="Verhältnis"):
        BaaderPlugin().parse(source, default_registry().select(source))


def test_further_dividend_titles_use_the_dividend_handler_4_61():
    text = """Baader Bank AG
Depot-Nr.: 1234567001
Referenz-Nr.: 960000001
Dividende AbzStEntModG
Ex-Tag: 13.02.2026
Nominale ISIN: DE0006766504 WKN: 676650 Ausschüttung
STK 4,024 Muster AG EUR 1,60 p.STK
Zahltag: 17.02.2026
Bruttobetrag EUR 6,44
Kapitalertragsteuer EUR 1,61 -
Solidaritätszuschlag EUR 0,08 -
Zu Gunsten Konto 1234567005 Valuta: 17.02.2026 EUR 4,75
"""
    detection, event = parse_action(text, "dividende-neu")
    assert (detection.handler_id, event.kind, event.cash_movements[0].amount) == ("dividende", "DIVIDEND", Decimal("4.75"))


DIVIDEND_FX = """Baader Bank AG
Depot-Nr.: 1234567001
Referenz-Nr.: 960000002
Dividendenabrechnung
Nominale ISIN: DE0006766504 WKN: 676650 Ausschüttung
STK 10 Muster Inc. USD 0,186 p.STK
Zahltag: 12.02.2026
Umrechnungskurs: EUR/USD 1,1884
Bruttobetrag USD 1,86
Bruttobetrag EUR {gross}
Kapitalertragsteuer EUR 0,16 -
Solidaritätszuschlag EUR 0,01 -
US-Quellensteuer EUR 0,24 -
Zu Gunsten Konto 1234567005 Valuta: 12.02.2026 EUR 1,16
"""


def test_dividend_delivers_printed_gross_in_eur_and_exchange_rate_4_82():
    detection, event = parse_action(DIVIDEND_FX.format(gross="1,57"), "dividende-fx")
    tax = event.tax_events[0]
    assert tax.gross_income == Decimal("1.57")
    gross_evidence = [item for item in tax.evidence_ids if item in event.evidence_ids]
    assert gross_evidence
    rate = event.exchange_rates[0]
    assert (rate.rate, rate.base_currency, rate.quote_currency, rate.rate_date) == (Decimal("1.1884"), "EUR", "USD", MissingValue.UNKNOWN)
    assert rate.evidence_ids
    plugin = BaaderPlugin()
    doc = document(DIVIDEND_FX.format(gross="1,57"), "dividende-fx-check")
    result = plugin.parse(doc, plugin.detect(doc)[0])
    assert not result.issues
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.name == "ERROR"]


def test_dividend_gross_check_mismatch_is_a_warning_and_keeps_printed_gross_4_82():
    plugin = BaaderPlugin()
    doc = document(DIVIDEND_FX.format(gross="1,60"), "dividende-fx-mismatch")
    result = plugin.parse(doc, plugin.detect(doc)[0])
    assert result.events[0].tax_events[0].gross_income == Decimal("1.60")
    assert [issue.code for issue in result.issues] == ["BAADER_GROSS_MISMATCH"]


def test_dividend_without_gross_in_eur_keeps_gross_unknown_4_82():
    text = DIVIDEND_FX.format(gross="1,57").replace("Bruttobetrag EUR 1,57\n", "")
    _detection, event = parse_action(text, "dividende-ohne-brutto")
    assert event.tax_events[0].gross_income is MissingValue.UNKNOWN


def test_tax_free_dividend_with_gross_gets_tax_event_without_claimed_withholding_4_82():
    text = """Baader Bank AG
Depot-Nr.: 1234567001
Referenz-Nr.: 960000003
Dividendenabrechnung
Nominale ISIN: DE0006766504 WKN: 676650 Ausschüttung
STK 4,024 Muster AG EUR 1,60 p.STK
Zahltag: 17.02.2026
Bruttobetrag EUR 6,44
Zu Gunsten Konto 1234567005 Valuta: 17.02.2026 EUR 6,44
"""
    _detection, event = parse_action(text, "dividende-steuerfrei")
    tax = event.tax_events[0]
    assert tax.gross_income == Decimal("6.44") and tax.components == ()
    assert tax.actually_withheld_tax is MissingValue.UNKNOWN


# Parserauftrag B1/B2/B3/B7 (11. Dezember 2026): Bemessungsgrundlagen brutto/netto, Kapitalertragsteuer 0 und angerechnete
# Quellensteuer, Vorabpauschalenzeilen je Monat mit Fondsart, Leistung aus dem steuerlichen Einlagekonto.

DIVIDEND_BASES = """Baader Bank AG
Depot-Nr.: 1234567001
Referenz-Nr.: 960000010
Dividendenabrechnung
Nominale ISIN: DE0006766504 WKN: 676650 Ausschüttung
STK 10 Muster Inc. USD 0,70 p.STK
Zahltag: 08.05.2026
Umrechnungskurs: EUR/USD 1,1800
Bruttobetrag USD 6,96
Bruttobetrag EUR 5,89
{header}US-Quellensteuer EUR 0,88 -
Zu Gunsten Konto 1234567005 Valuta: 08.05.2026 EUR {net}
Darstellung der steuerlichen Berechnungsgrundlagen:
Merkposten / Steuertöpfe vorher Erhöhung/Reduktion nachher
angerechnete QueSt. allg. Erträge EUR 1,14 EUR 0,88 EUR 2,02
Bemessungsgrundlagen Steuerpflicht brutto Steuerpflicht netto
ausländische Dividende EUR 5,89 EUR {netto}
Bemessungsgrundlage zur {label} EUR 5,89 EUR {netto}
Quellensteuer-Anrechnung EUR 3,52 - EUR 3,52 -
Steuerbeträge
{computation}US-Quellensteuer 15,00 % EUR 0,88 - EUR 0,88 -
"""


def dividend_bases(header="Kapitalertragsteuer EUR 0,59 -\nSolidaritätszuschlag EUR 0,04 -\n", net="4,38", netto="5,89",
                   label="Kapitalertragsteuer", computation="Kapitalertragsteuer 25,00 % EUR 1,47 - EUR 1,47 -\n"
                   "Kapitalertragsteuer 25,00 % EUR 0,88 EUR 0,88\n"):
    return DIVIDEND_BASES.format(header=header, net=net, netto=netto, label=label, computation=computation)


def parse_result(text, identity):
    plugin = BaaderPlugin()
    source = document(text, identity)
    return plugin.parse(source, plugin.detect(source)[0])


def excerpt(result, evidence_id):
    return next(item.excerpt for item in result.evidence if item.evidence_id == evidence_id)


@pytest.mark.parametrize("label", ["Kapitalertragsteuer", "KESt (Inlandsdividenden)"])
def test_dividend_delivers_gross_and_net_assessment_basis_with_evidence_b1(label):
    result = parse_result(dividend_bases(label=label), "basis-" + label[:4])
    tax = result.events[0].tax_events[0]
    assert (tax.assessment_basis, tax.taxable_amount, tax.taxable_basis) == (Decimal("5.89"), Decimal("5.89"), Decimal("5.89"))
    assert excerpt(result, tax.assessment_basis_evidence_ids[0]).startswith("Bemessungsgrundlage zur")
    assert tax.taxable_amount_evidence_ids == tax.assessment_basis_evidence_ids
    # Kein Freistellungsverbrauch ausgewiesen: bleibt unbekannt, auch wenn brutto = netto (keine Ableitung im Parser).
    assert tax.exemption_order_used is MissingValue.UNKNOWN and tax.loss_offset_used is MissingValue.UNKNOWN
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]


def test_dividend_gross_and_net_differ_without_derived_exemption_b1():
    tax = parse_result(dividend_bases(netto="2,00"), "basis-diff").events[0].tax_events[0]
    assert (tax.assessment_basis, tax.taxable_amount) == (Decimal("5.89"), Decimal("2.00"))
    assert tax.exemption_order_used is MissingValue.UNKNOWN


def test_two_different_basis_rows_are_not_summed_b1():
    text = dividend_bases().replace("Quellensteuer-Anrechnung EUR 3,52", "Bemessungsgrundlage zur KESt (Inlandsdividenden) EUR 1,00 EUR 1,00\n"
                                    "Quellensteuer-Anrechnung EUR 3,52")
    tax = parse_result(text, "basis-two").events[0].tax_events[0]
    assert tax.assessment_basis is MissingValue.UNKNOWN and tax.taxable_amount is MissingValue.UNKNOWN


def test_dividend_delivers_credited_foreign_tax_from_pot_increase_b2():
    result = parse_result(dividend_bases(), "credited")
    tax = result.events[0].tax_events[0]
    assert tax.creditable_foreign_tax == Decimal("0.88")
    assert excerpt(result, tax.creditable_foreign_tax_evidence_ids[0]).startswith("angerechnete QueSt.")


SMALL_DIVIDEND = """Baader Bank AG
Depot-Nr.: 1234567001
Referenz-Nr.: 960000011
Dividendenabrechnung
Nominale ISIN: DE0006766504 WKN: 676650 Ausschüttung
STK 0,701 Muster Inc. USD 0,04 p.STK
Zahltag: 28.12.2023
Umrechnungskurs: EUR/USD 1,1083
Bruttobetrag USD 0,03
Bruttobetrag EUR 0,03
Kapitalertragsteuer EUR 0,01 -
Zu Gunsten Konto 1234567005 Valuta: 28.12.2023 EUR 0,02
Darstellung der steuerlichen Berechnungsgrundlagen:
Merkposten / Steuertöpfe vorher Erhöhung/Reduktion nachher
Kapitalertragsteuer EUR 0,08 EUR 0,01 EUR 0,09
Bemessungsgrundlagen Steuerpflicht brutto Steuerpflicht netto
ausländische Dividende EUR 0,03 EUR 0,03
Bemessungsgrundlage zur Kapitalertragsteuer EUR 0,03 EUR 0,03
Steuerbeträge
Kapitalertragsteuer 25,00 % EUR 0,01 - EUR 0,01 -
"""


def test_small_dividend_without_foreign_tax_line_delivers_evidenced_zero():
    result = parse_result(SMALL_DIVIDEND, "small-dividend")
    tax = result.events[0].tax_events[0]
    assert tax.creditable_foreign_tax == Decimal("0")
    evidence = [excerpt(result, value) for value in tax.creditable_foreign_tax_evidence_ids]
    assert any("Bruttobetrag EUR 0,03" in value for value in evidence)
    assert any("Zu Gunsten Konto" in value for value in evidence)
    assert any("Kapitalertragsteuer EUR 0,01" in value for value in evidence)
    assert [item.amount for item in tax.components] == [Decimal("0.01")]
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]


def test_complete_capital_repayment_has_zero_creditable_foreign_tax():
    text = SMALL_DIVIDEND.replace("Kapitalertragsteuer EUR 0,01 -\n", "").replace("Valuta: 28.12.2023 EUR 0,02", "Valuta: 28.12.2023 EUR 0,03")
    text = text[:text.index("Merkposten / Steuertöpfe")] + (
        "Bemessungsgrundlagen Steuerpflicht brutto Steuerpflicht netto\n"
        "Leistungen steuerliches Einlagekonto § 27 KStG EUR 0,03 EUR 0,03\n")
    tax = parse_result(text, "full-repayment").events[0].tax_events[0]
    assert tax.creditable_foreign_tax == Decimal("0")
    assert tax.capital_repayment == Decimal("0.03")
    assert len(tax.creditable_foreign_tax_evidence_ids) == 3


@pytest.mark.parametrize("old,new", [
    ("EUR 0,02\nDarstellung", "EUR 0,01\nDarstellung"),
    ("Darstellung der steuerlichen Berechnungsgrundlagen:", ""),
    ("Bemessungsgrundlage zur Kapitalertragsteuer EUR 0,03 EUR 0,03", "Bemessungsgrundlage zur Kapitalertragsteuer EUR 0,03 EUR 0,02"),
    ("Steuerbeträge", "Quellensteuer-Anrechnung EUR 0,04 - EUR 0,04 -\nSteuerbeträge"),
    ("Kapitalertragsteuer 25,00 % EUR 0,01 - EUR 0,01 -", "Kapitalertragsteuer 25,00 % EUR 0,02 - EUR 0,02 -"),
    ("Kapitalertragsteuer 25,00 % EUR 0,01 - EUR 0,01 -", "Kapitalertragsteuer 25,00 % EUR 0,01 - EUR 0,01 -\nKapitalertragsteuer 25,00 % EUR 0,01 EUR 0,01"),
])
def test_unproven_foreign_tax_zero_remains_unknown(old, new):
    result = parse_result(SMALL_DIVIDEND.replace(old, new), "small-dividend-unclear")
    assert result.events[0].tax_events[0].creditable_foreign_tax is MissingValue.UNKNOWN


def test_fully_credited_capital_gains_tax_is_delivered_as_zero_b2():
    text = dividend_bases(header="", net="5,01", computation="Kapitalertragsteuer 25,00 % EUR 0,88 - EUR 0,88 -\n"
                          "Kapitalertragsteuer 25,00 % EUR 0,88 EUR 0,88\n")
    result = parse_result(text, "full-credit")
    tax = result.events[0].tax_events[0]
    capital = [item for item in tax.components if item.kind == "CAPITAL_GAINS_TAX"]
    assert [item.amount for item in capital] == [Decimal("0")]
    assert {excerpt(result, item).split(" EUR")[0] for item in capital[0].evidence_ids} == {"Kapitalertragsteuer 25,00 %"}
    assert len(capital[0].evidence_ids) == 2


def test_partially_credited_capital_gains_tax_is_not_claimed_zero_b2():
    text = dividend_bases(header="", net="5,01", computation="Kapitalertragsteuer 25,00 % EUR 1,47 - EUR 1,47 -\n"
                          "Kapitalertragsteuer 25,00 % EUR 0,88 EUR 0,88\n")
    tax = parse_result(text, "partial-credit").events[0].tax_events[0]
    assert not [item for item in tax.components if item.kind == "CAPITAL_GAINS_TAX"]


def test_printed_zero_tax_line_is_kept_as_zero_component_b2():
    text = dividend_bases(header="Kapitalertragsteuer EUR 0,00 -\n", net="5,01")
    tax = parse_result(text, "printed-zero").events[0].tax_events[0]
    assert [(item.kind, item.amount) for item in tax.components if item.kind == "CAPITAL_GAINS_TAX"] == [("CAPITAL_GAINS_TAX", Decimal("0.00"))]


ADVANCE_ROWS = """Baader Bank AG
Depot-Nr.: 1234567890
Vorabpauschale
Referenz-Nr.: 12345
Nominale ISIN: DE000BASF111 WKN: BASF11
STK 2,913 Muster ETF
Zahlungszeitraum: 01.01.2024 - 31.12.2024
Zahltag: 02.01.2025
Kapitalertragsteuer EUR 0,06 -
Zu Lasten Konto 1234567005 Valuta: 02.01.2025 EUR 0,06
Darstellung der steuerlichen Berechnungsgrundlagen:
Merkposten / Steuertöpfe vorher Erhöhung/Reduktion nachher
Kapitalertragsteuer EUR 1,65 EUR 0,06 EUR 1,71
Bemessungsgrundlagen Steuerpflicht brutto Steuerpflicht netto
{rows}Bemessungsgrundlage zur Kapitalertragsteuer EUR 0,24 EUR 0,24
Kapitalertragsteuer 25,00 % EUR 0,06 - EUR 0,06 -
"""


def test_advance_tax_rows_per_month_and_fund_type_are_delivered_unsummed_b3():
    rows = ("Vorabpauschale Aktienfonds vor Teilfreistellung ab Nov EUR 0,22 EUR 0,22\n"
            "Vorabpauschale Aktienfonds vor Teilfreistellung ab Dez EUR 0,11 EUR 0,11\n"
            "Vorabpauschale Aktienfonds nach Teilfreistellung ab Nov EUR 0,16 EUR 0,16\n"
            "Vorabpauschale Aktienfonds nach Teilfreistellung ab Dez EUR 0,08 EUR 0,08\n")
    result = parse_result(ADVANCE_ROWS.format(rows=rows), "advance-rows")
    tax = result.events[0].tax_events[0]
    assert [(row.stage, row.from_month, row.gross, row.net) for row in tax.advance_rows] == [
        ("BEFORE_PARTIAL_EXEMPTION", 11, Decimal("0.22"), Decimal("0.22")),
        ("BEFORE_PARTIAL_EXEMPTION", 12, Decimal("0.11"), Decimal("0.11")),
        ("AFTER_PARTIAL_EXEMPTION", 11, Decimal("0.16"), Decimal("0.16")),
        ("AFTER_PARTIAL_EXEMPTION", 12, Decimal("0.08"), Decimal("0.08"))]
    assert all(excerpt(result, row.evidence_ids[0]).startswith("Vorabpauschale Aktienfonds") for row in tax.advance_rows)
    assert tax.fund_type == "Aktienfonds" and excerpt(result, tax.fund_type_evidence_ids[0]).startswith("Vorabpauschale Aktienfonds")
    # 4.48 bleibt: mehrere Monatszeilen werden im Parser nicht summiert, kein Teilfreistellungssatz abgeleitet.
    assert tax.advance_before_partial_exemption is MissingValue.UNKNOWN
    assert tax.partial_exemption_rate is MissingValue.UNKNOWN
    assert (tax.assessment_basis, tax.taxable_amount) == (Decimal("0.24"), Decimal("0.24"))
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]


def test_single_advance_row_keeps_previous_single_value_and_unknown_month_b3():
    rows = "Vorabpauschale Mischfonds vor Teilfreistellung EUR 0,30 EUR 0,30\n"
    tax = parse_result(ADVANCE_ROWS.format(rows=rows), "advance-single").events[0].tax_events[0]
    assert tax.advance_before_partial_exemption == Decimal("0.30")
    assert [(row.stage, row.from_month, row.fund_type) for row in tax.advance_rows] == [
        ("BEFORE_PARTIAL_EXEMPTION", MissingValue.UNKNOWN, "Mischfonds")]


def test_mixed_fund_types_leave_fund_type_unknown_b3():
    rows = ("Vorabpauschale Aktienfonds vor Teilfreistellung ab Nov EUR 0,22 EUR 0,22\n"
            "Vorabpauschale Mischfonds vor Teilfreistellung ab Dez EUR 0,11 EUR 0,11\n")
    tax = parse_result(ADVANCE_ROWS.format(rows=rows), "advance-mixed").events[0].tax_events[0]
    assert tax.fund_type is MissingValue.UNKNOWN and tax.fund_type_evidence_ids == ()
    assert len(tax.advance_rows) == 2


def test_capital_repayment_from_tax_deposit_account_is_delivered_b7():
    text = """Baader Bank AG
Depot-Nr.: 1234567001
Referenz-Nr.: 960000011
Dividendenabrechnung
Nominale ISIN: DE0006766504 WKN: 676650 Ausschüttung
STK 40 Muster SE EUR 1,22 p.STK
Zahltag: 12.05.2026
Bruttobetrag EUR 48,80
Zu Gunsten Konto 1234567005 Valuta: 12.05.2026 EUR 48,80
Darstellung der steuerlichen Berechnungsgrundlagen:
Bemessungsgrundlagen Steuerpflicht brutto Steuerpflicht netto
Leistungen steuerliches Einlagekonto § 27 Abs. 1 - 7 KStG EUR 48,80 EUR 48,80
"""
    result = parse_result(text, "einlagekonto")
    tax = result.events[0].tax_events[0]
    assert tax.capital_repayment == Decimal("48.80") and tax.gross_income == Decimal("48.80")
    assert excerpt(result, tax.capital_repayment_evidence_ids[0]).startswith("Leistungen steuerliches Einlagekonto")
    assert tax.assessment_basis is MissingValue.UNKNOWN


SALE_BASES = trade(kind="Verkauf", costs="Kapitalertragsteuer EUR 2,50 -\nSolidaritätszuschlag EUR 0,13 -\n", net="117,37") + """
Bemessungsgrundlagen Steuerpflicht brutto Steuerpflicht netto
Gewinn / Verlust aus Aktienveräußerungen EUR 10,00 EUR 10,00
Bemessungsgrundlage zur KESt (Aktiengewinne) EUR 10,00 EUR 10,00
"""


def test_sale_with_tax_delivers_stock_gain_basis_b1():
    result = parse_result(SALE_BASES, "sale-basis")
    tax = result.events[0].tax_events[0]
    assert (tax.assessment_basis, tax.taxable_amount, tax.taxable_basis) == (Decimal("10.00"), Decimal("10.00"), Decimal("10.00"))
    assert excerpt(result, tax.assessment_basis_evidence_ids[0]).startswith("Bemessungsgrundlage zur KESt (Aktiengewinne)")


def test_sale_loss_basis_is_informational_without_tax_deduction():
    text = trade(kind="Verkauf") + """
Bemessungsgrundlagen Steuerpflicht brutto Steuerpflicht netto
Bemessungsgrundlage zur KESt (Aktiengewinne) EUR 0,04 - EUR 0,00
"""
    tax, = parse_result(text, "sale-loss").events[0].tax_events
    assert tax.kind == "INCOME_TAX_STATUS"
    assert tax.assessment_basis == Decimal("-0.04")
    assert tax.taxable_amount == Decimal(0)
    assert not tax.components


ANNUAL = """Baader Bank Aktiengesellschaft
Stamm-Nr.: 1234567
Erträgnisaufstellung
anbei erhalten Sie die Erträgnisaufstellung für den Zeitraum vom 01.01.2025 bis 31.12.2025 für Ihre Konten
Summennachweis der Kapitalerträge für den Zeitraum vom {start} bis 31.12.2025
Erträgnisaufstellung
Fortsetzung:
EUR
120,00
Positive laufende Erträge im Sinne des § 20 Abs. 1 EStG
EUR
10,00
-
Aktien-Veräußerungsverluste im Sinne des § 20 Abs. 2 Satz 1 Nr. 1 EStG
EUR
110,00
Höhe der Kapitalerträge nach Verlustverrechnung
(Zeile 7 Anlage KAP)
EUR
110,00
Bemessungsgrundlage zur Kapitalertragsteuer
EUR
27,50
25,00% Kapitalertragsteuer
(Zeile 37 Anlage KAP)
EUR
1,51
5,50% Solidaritätszuschlag
(Zeile 38 Anlage KAP)
{extra}Seite 5/15
Einzelnachweis der Kapitalerträge für den Zeitraum vom 01.01.2025 bis 31.12.2025
Depotnummer:
1234567-001
EUR
9,99
Dividendenzahlung
"""


def test_annual_statement_delivers_printed_year_sums_with_form_lines_b6():
    result = parse_result(ANNUAL.format(start="01.01.2025", extra=""), "annual")
    assert result.handler_id == "ertraegnisaufstellung" and result.events == ()
    statement = result.annual_tax_statements[0]
    assert (statement.tax_year, statement.depot_number) == (2025, "1234567001")
    values = {value.key: (value.amount, value.form_line) for value in statement.values}
    assert values == {
        "positive_current_income": (Decimal("120.00"), MissingValue.UNKNOWN),
        "stock_losses": (Decimal("-10.00"), MissingValue.UNKNOWN),
        "income_after_loss_offset": (Decimal("110.00"), 7),
        "capital_gains_tax_basis": (Decimal("110.00"), MissingValue.UNKNOWN),
        "capital_gains_tax": (Decimal("27.50"), 37),
        "solidarity_surcharge": (Decimal("1.51"), 38),
    }
    # Ohne gedruckten Sparer-Pauschbetrag kein Freistellungsverbrauch; Einzelnachweis gehört nicht zur Summe.
    assert "exemption_used" not in values
    assert all(value.evidence_ids for value in statement.values)
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]


def test_annual_statement_takes_printed_exemption_and_reports_unknown_lines_b6():
    extra = "EUR\n801,00\nIn Anspruch genommener Sparer-Pauschbetrag\nEUR\n5,00\nNeue Zeile ohne Zuordnung\n"
    result = parse_result(ANNUAL.format(start="01.01.2025", extra=extra), "annual-extra")
    values = {value.key: value.amount for value in result.annual_tax_statements[0].values}
    assert values["exemption_used"] == Decimal("801.00")
    assert [issue.code for issue in result.issues] == ["BAADER_SUMMARY_UNKNOWN_LINE"]


def test_annual_statement_requires_full_calendar_year_b6():
    with pytest.raises(ValueError, match="volles Kalenderjahr"):
        parse_result(ANNUAL.format(start="01.07.2025", extra=""), "annual-half")


TAX_CERTIFICATE = """Baader Bank AG Weihenstephaner Straße 4 85716 Unterschleißheim
Stamm-Nr.: 1234567
Steuerbescheinigung
T Bescheinigung für alle Privatkonten und / oder -depots
Dem Kontoinhaber / Der Kontoinhaberin / Den Kontoinhabern werden
T für das Kalenderjahr 2024
folgende Angaben bescheinigt:
512,34
Höhe der Kapitalerträge
EUR
Zeile 7 Anlage KAP
(ohne Kapitalerträge aus Lebensversicherungen
im Sinne des § 20 Abs. 1 Nr. 6 Satz 2 EStG)
100,00
EUR
davon: Gewinn aus Aktienveräußerungen
§ 20 Abs. 2 Satz 1 Nr. 1 EStG
Zeile 8 Anlage KAP
45,67
Kapitalertragsteuer
EUR
Zeile 37 Anlage KAP
2,51
Solidaritätszuschlag
EUR
Zeile 38 Anlage KAP
0,00
Summe der angerechneten ausländischen Steuer
EUR
Zeile 40 Anlage KAP
Dieses Dokument wurde maschinell erstellt und wird nicht unterschrieben.
"""


def test_tax_certificate_blocks_are_annual_sums_with_customer_number():
    """Jahressteuerbescheinigung (11.12.2026): Blöcke „Betrag / Bezeichnung / Zeile n Anlage KAP“ → Jahressummen laut Bank;
    keine Depotnummer, nur die Stamm-Nr.; keine Buchung."""
    source = PdfDocument("baader-stb", "a" * 64, (PdfPage(1, TAX_CERTIFICATE),), "Steuerbescheinigung.pdf")
    plugin = BaaderPlugin()
    detection, = plugin.detect(source)
    assert detection.handler_id == "steuerbescheinigung"
    result = plugin.parse(source, detection)
    assert not validate_parsed_document(result)
    assert (result.events, result.issues) == ((), ())
    statement, = result.annual_tax_statements
    assert (statement.tax_year, statement.customer_number, statement.depot_number) == (2024, "1234567", MissingValue.UNKNOWN)
    assert {value.key: (value.amount, value.form_line) for value in statement.values} == {
        "income_after_loss_offset": (Decimal("512.34"), 7), "stock_gains_reported": (Decimal("100.00"), 8),
        "capital_gains_tax": (Decimal("45.67"), 37), "solidarity_surcharge": (Decimal("2.51"), 38),
        "credited_foreign_tax": (Decimal("0.00"), 40)}


def test_tax_certificate_ambiguous_block_is_skipped_with_issue():
    """Ein Block mit zwei Beträgen ist nicht eindeutig: nicht übernommen, Hinweis; die übrigen Blöcke bleiben."""
    text = TAX_CERTIFICATE.replace("45,67\nKapitalertragsteuer", "45,67\n1,00\nKapitalertragsteuer")
    source = PdfDocument("baader-stb2", "a" * 64, (PdfPage(1, text),), "Steuerbescheinigung.pdf")
    plugin = BaaderPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    statement, = result.annual_tax_statements
    assert "capital_gains_tax" not in {value.key for value in statement.values}
    assert [issue.code for issue in result.issues] == ["BAADER_STEUERBESCHEINIGUNG_ZEILE"]


def test_dividend_delivers_order_reference_once_printed_schema_1_29():
    """Vorgangs-Nr. als zweite Vorgangskennung (steht auch in der Auszugszeile); fehlt oder mehrdeutig → unbekannt."""
    text = DIVIDEND_FX.format(gross="1,57").replace("Referenz-Nr.: 960000002\n", "Vorgangs-Nr.: 53690318\nReferenz-Nr.: 960000002\n")
    _detection, event = parse_action(text, "dividende-order")
    assert event.order_reference == "53690318"
    assert event.order_reference_evidence_ids
    plugin = BaaderPlugin()
    doc = document(text, "dividende-order-check")
    assert not [issue for issue in validate_parsed_document(plugin.parse(doc, plugin.detect(doc)[0])) if issue.severity.name == "ERROR"]
    assert parse_action(DIVIDEND_FX.format(gross="1,57"), "dividende-no-order")[1].order_reference is MissingValue.UNKNOWN
    twice = text.replace("Dividendenabrechnung\n", "Dividendenabrechnung\nVorgangs-Nr.: 53690319\n")
    assert parse_action(twice, "dividende-two-orders")[1].order_reference is MissingValue.UNKNOWN
