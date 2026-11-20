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
    assert event.security_movements[0].quantity == Decimal("2")
    assert event.fee_events[0].amount == Decimal("1.00")
    assert event.tax_events[0].actually_withheld_tax == Decimal("25.00")
    assert event.trades[0].value_date.isoformat() == "2026-07-03"
    again = registry.parse(source, detection)
    assert result.to_json() == again.to_json()
    assert not validate_parsed_document(result)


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
    with pytest.raises(ValueError, match="Positionssumme"):
        changed = document(text.replace("Depotwert 500,00", "Depotwert 501,00"), "changed")
        plugin.parse(changed, plugin.detect(changed)[0])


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


def test_krypto_document_is_not_selected():
    source = document("Baader Bank AG\nDepot-Nr.: 1234567890\nAbrechnung über den Kauf von Kryptowerten\nBitcoin")
    assert not BaaderPlugin().detect(source)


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
