"""4.35: ING-Depotübersicht als CSV-Export (synthetische Werte)."""

from datetime import date
from decimal import Decimal

import pytest

from portman_parsers.api import MissingValue, PdfDocument, PdfPage, SnapshotCompleteness
from portman_parsers.extraction import CsvExtractionError, extract_csv
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document

HEADER = ("ISIN,Wertpapiername,Stück/Nominale,Einheitskennzeichen,Einstandskurs,Währung,Einstandswert,Währung,Bewertungskurs,"
          "Währung,Zeit,Handelsplatz,Kurswert,Währung,Gewinn/Verlust,Währung,Gewinn/Verlust (%)")
EXPORT = f"""Depotübersicht vom 03.11.2026 21:34,,,,,,,,,,,,,,,,
Kunde,"Erika Muster, Max Muster",,,,,,,,,,,,,,,
,,,,,,,,,,,,,,,,
Depotnummer,1234567890,,,,,,,,,,,,,,,
,,,,,,,,,,,,,,,,
{HEADER}
DE000BASF111,BASF SE NA O.N.,2.5,Stück,40,EUR,100,EUR,50,EUR,21:29 Uhr,Direkthandel,125,EUR,25,EUR,0.25
US0378331005,"APPLE INC.      DL-,00001",1.12345,Stück,89.0115,EUR,100,EUR,200,EUR,2026-10-30 00:00:00,Direkthandel,224.69,EUR,124.69,EUR,1.2469
,,,,,Depot-Gesamtwert,200,EUR,,,,,349.69,EUR,149.69,EUR,0.7485
"""


def parse(text, identity="ing-csv"):
    document = PdfDocument(identity, "c" * 64, (PdfPage(1, text, "test#csv", "csv_text"),), identity + ".csv")
    registry = default_registry()
    detection = registry.select(document)
    assert (detection.plugin_id, detection.handler_id) == ("user.ing-wertpapiere", "depotuebersicht")
    result = registry.parse(document, detection)
    return document, result


def test_export_is_complete_snapshot_with_purchase_and_market_values():
    document, result = parse(EXPORT)
    assert result.issues == () and result.events == ()
    assert not [item for item in validate_parsed_document(result) if item.severity.value == "ERROR"]
    assert result.depots[0].depot_number.value == "1234567890"
    snapshot = result.depot_snapshots[0]
    assert snapshot.as_of.value == date(2026, 11, 3)
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    assert snapshot.total_value.value == Decimal("349.69")
    basf, apple = snapshot.positions
    assert (basf.security_id.value, basf.quantity.value, basf.market_value.value) == ("DE000BASF111", Decimal("2.5"), Decimal("125"))
    assert (basf.purchase_value.value, basf.gain_loss.value, basf.price.value) == (Decimal("100"), Decimal("25"), Decimal("50"))
    assert (basf.entry_price.value, basf.entry_price_currency.value, basf.price_currency.value) == (
        Decimal("40"), "EUR", "EUR")
    assert basf.price_date.value == date(2026, 11, 3)
    assert apple.security_name.value == "APPLE INC. DL-,00001"
    assert apple.price_date.value == date(2026, 10, 30)
    assert all(item.excerpt in document.pages[0].text for item in result.evidence)
    assert not any("Muster" in item.excerpt for item in result.evidence)


def test_garbled_umlauts_and_german_price_date_are_read():
    text = (EXPORT.replace("Stück", "St³ck").replace("Währung", "Wõhrung").replace("Depotübersicht", "Depotbewertung")
            .replace("2026-10-30 00:00:00", "30.10.2026"))
    _document, result = parse(text)
    snapshot = result.depot_snapshots[0]
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    assert snapshot.positions[1].price_date.value == date(2026, 10, 30)


def test_spreadsheet_serial_price_date_stays_unknown():
    _document, result = parse(EXPORT.replace("2026-10-30 00:00:00", "46325"))
    assert isinstance(result.depot_snapshots[0].positions[1].price_date.value, MissingValue)


def test_missing_optional_entry_price_does_not_reject_position():
    text = EXPORT.replace(",2.5,Stück,40,EUR,100,", ",2.5,Stück,,,100,")
    _document, result = parse(text)
    position = result.depot_snapshots[0].positions[0]
    assert isinstance(position.entry_price.value, MissingValue)
    assert result.depot_snapshots[0].completeness.value == SnapshotCompleteness.COMPLETE


SPREADSHEET = (EXPORT.replace("Depotübersicht vom 03.11.2026 21:34,", "Depotbewertung,vom,2026-11-03 00:00:00,21:34:00,")
               .replace('Kunde,"Erika Muster, Max Muster"', "Kunde,Erika,\"Muster,\",Max,Muster")
               .replace("BASF SE NA O.N.,2.5", "BASF,SE,,O.N.,2.5")
               .replace("Gewinn/Verlust (%)", "Gewinn/Verlust,(%)")
               .replace("0.25\n", "0.25,,,,,,\n")
               .replace("0.7485\n", "0.7485,,,,,,,,,\n"))


def test_spreadsheet_saved_export_is_read_via_isin_and_unit_4_83():
    """4.83: an Leerzeichen zerfallene Zellen (Tabellenkalkulation) – Werte über ISIN und Einheit, Name unbekannt."""
    document, result = parse(SPREADSHEET)
    snapshot = result.depot_snapshots[0]
    assert snapshot.as_of.value == date(2026, 11, 3)
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    basf, apple = snapshot.positions
    assert (basf.security_id.value, basf.quantity.value, basf.market_value.value, basf.purchase_value.value) == (
        "DE000BASF111", Decimal("2.5"), Decimal("125"), Decimal("100"))
    assert (basf.entry_price.value, basf.price.value, basf.gain_loss.value) == (Decimal("40"), Decimal("50"), Decimal("25"))
    assert isinstance(basf.security_name.value, MissingValue) and isinstance(apple.security_name.value, MissingValue)
    assert apple.price_date.value == date(2026, 10, 30)
    assert [(item.code, item.severity.value) for item in result.issues] == [("ING_CSV_SPALTEN_REKONSTRUIERT", "WARNING")]
    assert all(item.excerpt in document.pages[0].text for item in result.evidence)
    assert not any("Muster" in item.excerpt for item in result.evidence)


@pytest.mark.parametrize("change", [
    ("BASF,SE,,O.N.,2.5,Stück", "BASF,SE,,O.N.,2.5,Stück,Stück"),  # Einheit doppelt
    ("BASF,SE,,O.N.,2.5,Stück", "BASF,SE,,O.N.,2.5,Stk"),  # Einheit fehlt
    ("Direkthandel,125,EUR,25,EUR,0.25,", "Direkthandel,125,EUR,25,EUR,0.25,1,"),  # Zusatzspalte mit Wert
    ("DE000BASF111,", "DE000BASF112,"),  # ungültige ISIN
])
def test_ambiguous_spreadsheet_row_is_rejected_without_values_4_83(change):
    _document, result = parse(SPREADSHEET.replace(*change))
    assert result.depot_snapshots == ()
    assert [(item.code, item.severity.value) for item in result.issues] == [("ING_CSV_LAYOUT_UNBEKANNT", "ERROR")]


def test_total_mismatch_keeps_completeness_unknown():
    _document, result = parse(EXPORT.replace(",349.69,EUR", ",349.70,EUR"))
    snapshot = result.depot_snapshots[0]
    assert isinstance(snapshot.completeness.value, MissingValue)
    assert [item.code for item in result.issues] == ["ING_CSV_SUMME_ABWEICHEND"]


def test_purchase_currency_mismatch_prevents_completeness_and_price_currency_is_independent():
    text = EXPORT.replace(",40,EUR,100,EUR,50,EUR", ",40,USD,100,USD,50,USD")
    _document, result = parse(text)
    snapshot = result.depot_snapshots[0]
    assert isinstance(snapshot.completeness.value, MissingValue)
    assert snapshot.positions[0].price_currency.value == "USD"
    assert snapshot.positions[0].market_value_currency.value == "EUR"


def test_number_row_after_total_is_ignored_with_info_4_83():
    document, result = parse(EXPORT + ",,,,,,,,,,,,123.45,,,,\n")
    snapshot = result.depot_snapshots[0]
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    assert len(snapshot.positions) == 2
    assert [(item.code, item.severity.value) for item in result.issues] == [("ING_CSV_ZUSATZZEILE_IGNORIERT", "INFO")]
    assert all(item.excerpt in document.pages[0].text for item in result.evidence)


@pytest.mark.parametrize("text", [
    EXPORT + ",,,,,,,,,,,,Summe 123.45,,,,\n",  # Text in der Zusatzzeile
    EXPORT.replace(",,,,,Depot-Gesamtwert", ",,,,,,,,,,,,123.45,,,,\n,,,,,Depot-Gesamtwert"),  # vor dem Gesamtwert
])
def test_unrecognized_line_keeps_completeness_unknown(text):
    _document, result = parse(text)
    assert isinstance(result.depot_snapshots[0].completeness.value, MissingValue)
    assert [item.code for item in result.issues] == ["ING_CSV_ZEILE_UNERKANNT"]
    assert len(result.depot_snapshots[0].positions) == 2


def test_duplicate_isin_is_rejected():
    duplicate = EXPORT.replace("US0378331005,", "DE000BASF111,")
    _document, result = parse(duplicate)
    assert result.depot_snapshots == ()
    assert "ING_CSV_ISIN_DOPPELT" in [item.code for item in result.issues]


def test_extract_csv_reads_utf8_with_bom_and_normalizes_line_ends(tmp_path):
    path = tmp_path / "export.csv"
    path.write_bytes(("﻿" + EXPORT).replace("\n", "\r\n").encode("utf-8"))
    document = extract_csv(path)
    assert document.pages[0].text == EXPORT
    assert document.pages[0].extraction_method == "csv_text"
    assert len(document.source_hash) == 64


def test_extract_csv_reads_windows_1252_and_rejects_undefined_bytes(tmp_path):
    # 4.67: Kein gültiges UTF-8 → Windows-1252; Bytes ohne Windows-1252-Zeichen bleiben ein Fehler.
    path = tmp_path / "export.csv"
    path.write_bytes(EXPORT.encode("cp1252"))
    document = extract_csv(path)
    assert document.pages[0].text == EXPORT
    assert document.metadata["source_encoding"] == "cp1252"
    path.write_bytes(EXPORT.encode("cp1252") + b"\x81")
    with pytest.raises(CsvExtractionError):
        extract_csv(path)


# 4.67: aktueller Webbanking-Export – Semikolon, deutsche Zahlen, Windows-1252 (synthetische Werte)
SEMICOLON_EXPORT = f"""Depotübersicht vom 03.12.2026 09:50
Kunde;Erika Muster, Max Muster

Depotnummer;1234567890

{HEADER.replace(",", ";")}
DE000BASF111;BASF SE NA O.N.;2,5;Stück;40;EUR;100,00;EUR;50,00;EUR;09:50 Uhr;Direkthandel;125,00;EUR;25,00;EUR;25,00%
US0378331005;APPLE INC.      DL-,00001;1.000,12345;Stück;0,1;EUR;100,01;EUR;2,25;EUR;09:49 Uhr;Direkthandel;2.250,28;EUR;2.150,27;EUR;2150,05%
"";;;;;Depot-Gesamtwert;200,01;EUR;;;;;2.375,28;EUR;2.175,27;EUR;1087,58%
"""


def test_semicolon_export_in_windows_1252_is_complete_snapshot(tmp_path):
    path = tmp_path / "Depotuebersicht.csv"
    path.write_bytes(SEMICOLON_EXPORT.replace("\n", "\r\n").encode("cp1252"))
    document = extract_csv(path)
    registry = default_registry()
    detection = registry.select(document)
    assert (detection.plugin_id, detection.handler_id) == ("user.ing-wertpapiere", "depotuebersicht")
    result = registry.parse(document, detection)
    assert result.issues == ()
    assert not [item for item in validate_parsed_document(result) if item.severity.value == "ERROR"]
    assert result.depots[0].depot_number.value == "1234567890"
    snapshot = result.depot_snapshots[0]
    assert snapshot.as_of.value == date(2026, 12, 3)
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    assert snapshot.total_value.value == Decimal("2375.28")
    basf, apple = snapshot.positions
    assert (basf.quantity.value, basf.purchase_value.value, basf.price.value, basf.market_value.value, basf.gain_loss.value) == (
        Decimal("2.5"), Decimal("100.00"), Decimal("50.00"), Decimal("125.00"), Decimal("25.00"))
    assert apple.security_name.value == "APPLE INC. DL-,00001"
    assert (apple.quantity.value, apple.entry_price.value, apple.gain_loss.value) == (
        Decimal("1000.12345"), Decimal("0.1"), Decimal("2150.27"))
    assert apple.price_date.value == date(2026, 12, 3)
    assert all(item.excerpt in document.pages[0].text for item in result.evidence)
    assert not any("Muster" in item.excerpt for item in result.evidence)


# 4.63: Gleitkommareste des Exports (synthetische Werte)
@pytest.mark.parametrize(("text", "expected", "changed"), [
    ("0.12345000000000003", "0.12345", True),
    ("0.0070999999999999995", "0.0071", True),
    ("-0.30000000000000004", "-0.3", True),
    ("100.00000000000001", "100", True),
    ("1.1234567890123456", "1.1234567890123456", False),  # 17 echte Ziffern: kein Rauschen erkennbar
    ("2.50000000000000", "2.50000000000000", False),  # genau 15 Ziffern: bleibt wie geliefert
    ("0.37778935185185186", "0.37778935185185186", False),  # nach Rundung 15 Ziffern übrig
    ("2.5", "2.5", False),
])
def test_csv_number_removes_only_floating_point_noise(text, expected, changed):
    from portman_parsers.plugins.ing import csv_number

    value, was_changed = csv_number(text)
    assert (str(value), was_changed) == (expected, changed)


def test_quantity_and_total_with_floating_point_noise_are_cleaned_with_info_and_original_evidence():
    text = (EXPORT.replace(",2.5,Stück,", ",2.5000000000000004,Stück,")
            .replace(",125,EUR,25,EUR,0.25", ",125,EUR,24.999999999999996,EUR,0.25000000000000006")
            .replace(",349.69,EUR", ",349.69000000000005,EUR"))
    document, result = parse(text)
    snapshot = result.depot_snapshots[0]
    basf = snapshot.positions[0]
    assert basf.quantity.value == Decimal("2.5") and str(basf.quantity.value) == "2.5"
    assert basf.gain_loss.value == Decimal("25")
    assert snapshot.total_value.value == Decimal("349.69")
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    cleaned = [item for item in result.issues if item.code == "ING_CSV_GLEITKOMMAREST_BEREINIGT"]
    assert [(item.severity.value, item.message.split(":")[0]) for item in cleaned] == [
        ("INFO", "Stück/Nominale"), ("INFO", "Gewinn/Verlust"), ("INFO", "Depot-Gesamtwert")]
    assert len({item.issue_id for item in cleaned}) == 3, "je Feld ein eigener Hinweis"
    excerpts = {item.evidence_id: item.excerpt for item in result.evidence}
    assert "2.5000000000000004" in excerpts[basf.quantity.evidence_ids[0]], "Fundstelle zeigt den Originaltext"
    assert all(item.excerpt in document.pages[0].text for item in result.evidence)
    assert not [item for item in validate_parsed_document(result) if item.severity.value == "ERROR"]


def test_genuine_long_quantity_is_kept_without_hint():
    text = EXPORT.replace(",1.12345,Stück,", ",1.1234567890123456,Stück,")
    _document, result = parse(text)
    assert result.depot_snapshots[0].positions[1].quantity.value == Decimal("1.1234567890123456")
    assert result.issues == ()
