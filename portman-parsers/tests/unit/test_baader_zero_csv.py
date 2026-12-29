"""4.65: finanzen.net-zero-Depotübersicht als CSV-Export (synthetische Werte)."""

from datetime import date
from decimal import Decimal
import json

from portman_parsers.api import IssueSeverity, MissingValue, PdfDocument, PdfPage, SnapshotCompleteness
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document

HEADER = ("Name;ISIN;WKN;Art;Anzahl;Verfügbar;Kaufkurs;Kaufwert;Kurs;Kurszeit;Kursdatum;Wert;Erfolg [%];Erfolg [EUR];"
          "Notiz\n")
SHARE = "MUSTER AG;DE000BASF111;BASF11;AKTIE;2,5;2;40,00;100,00;50,0016;21:18:38;03.11.2026;125,00;25,00;25,00;\n"
FUND = ("MUSTER ETF;XF0000E54171;A0D8Q4;ETF;1.000;1.000;1,5;1.500,00;2,001;21:17:20;03.11.2026;2.001,00;33,40;501,00;"
        "\n")
EXPORT = HEADER + SHARE + FUND
NAME = "ZERO-pos-03.11.2026.csv"


def document(text, filename=NAME, identity="zero-csv"):
    return PdfDocument(identity, "e" * 64, (PdfPage(1, text, "test#csv", "csv_text"),), filename)


def parse(text, filename=NAME):
    doc = document(text, filename)
    registry = default_registry()
    detection = registry.select(doc)
    assert (detection.plugin_id, detection.handler_id) == ("baader.pdf", "zero_depotuebersicht")
    return doc, registry.parse(doc, detection)


def test_complete_export_takes_date_from_filename_and_all_values_from_rows():
    doc, result = parse(EXPORT)
    assert result.issues == ()
    assert not [item for item in validate_parsed_document(result) if item.severity.value == "ERROR"]
    depot = result.depots[0]
    assert depot.bank_name.value == "Baader Bank"
    assert isinstance(depot.depot_number.value, MissingValue)
    snapshot = result.depot_snapshots[0]
    assert snapshot.as_of.value == date(2026, 11, 3)
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    assert isinstance(snapshot.total_value.value, MissingValue)
    share, fund = snapshot.positions
    # „Anzahl“ ist der Bestand; „Verfügbar“ (2) wird nicht gelesen.
    assert (share.security_id.value, share.security_wkn.value, share.quantity.value) == ("DE000BASF111", "BASF11", Decimal("2.5"))
    assert (share.entry_price.value, share.purchase_value.value, share.price.value) == (Decimal("40.00"), Decimal("100.00"), Decimal("50.0016"))
    assert (share.market_value.value, share.gain_loss.value, share.price_date.value) == (Decimal("125.00"), Decimal("25.00"), date(2026, 11, 3))
    assert {share.currency.value, share.purchase_value_currency.value, share.gain_loss_currency.value, share.price_currency.value} == {"EUR"}
    assert (fund.quantity.value, fund.purchase_value.value, fund.market_value.value) == (Decimal("1000"), Decimal("1500.00"), Decimal("2001.00"))
    date_evidence = next(item for item in result.evidence if item.field == "snapshot_date")
    assert (date_evidence.excerpt, date_evidence.source_ref) == (NAME, "filename")
    assert all(item.excerpt in doc.pages[0].text for item in result.evidence if item.field != "snapshot_date")


def test_fractional_quantity_long_entry_price_and_negative_gain_are_exact_and_json_compatible():
    # 0,123 × 81,30 = 10,0000 (Wert 10,00); Wert − Kaufwert = 10,00 − 12,35 = −2,35.
    fraction = "MUSTER BRUCH AG;DE000BASF111;BASF11;AKTIE;0,123;0,123;100,40650406;12,35;81,30;21:00:00;03.11.2026;10,00;-19,03;-2,35;\n"
    _doc, result = parse(HEADER + fraction + FUND)
    snapshot = result.depot_snapshots[0]
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    position = snapshot.positions[0]
    assert (position.quantity.value, position.entry_price.value, position.gain_loss.value) == (
        Decimal("0.123"), Decimal("100.40650406"), Decimal("-2.35"))
    payload = json.loads(result.to_json())
    assert payload["depot_snapshots"][0]["positions"][0]["entry_price"]["value"] == "100.40650406"


def test_filename_without_date_gives_error_and_no_holdings():
    for filename in ("depot.csv", "ZERO-pos-31.02.2026.csv", ""):
        _doc, result = parse(EXPORT, filename)
        assert result.depot_snapshots == ()
        assert [(item.code, item.severity) for item in result.issues] == [("ZERO_CSV_DATUM_UNBEKANNT", IssueSeverity.ERROR)]


def test_row_check_beyond_one_cent_keeps_completeness_unknown():
    for changed in (SHARE.replace(";125,00;25,00;25,00;", ";125,02;25,00;25,02;"),   # Anzahl × Kurs ≠ Wert
                    SHARE.replace(";25,00;25,00;\n", ";25,00;24,98;\n")):              # Wert − Kaufwert ≠ Erfolg
        _doc, result = parse(HEADER + changed + FUND)
        snapshot = result.depot_snapshots[0]
        assert isinstance(snapshot.completeness.value, MissingValue)
        assert len(snapshot.positions) == 2
        assert [(item.code, item.severity) for item in result.issues] == [("ZERO_CSV_WERT_ABWEICHEND", IssueSeverity.WARNING)]


def test_row_check_within_one_cent_is_complete():
    _doc, result = parse(HEADER + SHARE.replace(";25,00;25,00;\n", ";25,00;25,01;\n") + FUND)
    assert result.depot_snapshots[0].completeness.value == SnapshotCompleteness.COMPLETE


def test_unrecognized_row_is_reported_and_blocks_completeness():
    crypto_row = "MUSTER COIN;XF0000E54171;A0D8Q5;KRYPTO;1;1;1,00;1,00;1,00;21:00:00;03.11.2026;1,00;0,00;0,00;\n"
    _doc, result = parse(HEADER + SHARE + crypto_row)
    snapshot = result.depot_snapshots[0]
    assert [item.security_id.value for item in snapshot.positions] == ["DE000BASF111"]
    assert isinstance(snapshot.completeness.value, MissingValue)
    assert [item.code for item in result.issues] == ["ZERO_CSV_ZEILE_UNERKANNT"]


def test_duplicate_isin_gives_error_and_no_holdings():
    _doc, result = parse(HEADER + SHARE + SHARE.replace("MUSTER AG", "MUSTER AG VZ"))
    assert result.depot_snapshots == ()
    assert [(item.code, item.severity) for item in result.issues] == [("ZERO_CSV_ISIN_DOPPELT", IssueSeverity.ERROR)]


def test_crypto_and_order_exports_are_not_detected():
    crypto = ("Name;ISIN;Art;Anzahl;Verfügbar;Kaufkurs;Kaufwert;Kurs;Kurszeit;Kursdatum;Wert;Erfolg [%];Erfolg [EUR];Notiz\n"
              "MUSTER COIN;XF0000E54171;KRYPTO;1;1;1,00;1,00;1,00;21:00:00;03.11.2026;1,00;0,00;0,00;\n")
    orders = "Datum;Name;ISIN;Richtung;Anzahl;Kurs;Status\n01.11.2026;MUSTER AG;DE000BASF111;Kauf;1;50,00;ausgeführt\n"
    registry = default_registry()
    assert registry.select(document(crypto, "ZERO-pos-krypto-03.11.2026.csv")) is None
    assert registry.select(document(orders, "ZERO-orders-03.11.2026.csv")) is None
    assert registry.select(document("Notiz;" + EXPORT)) is None
