"""4.36: comdirect-Depotübersicht als CSV-Export (synthetische Werte)."""

from datetime import date
from decimal import Decimal

from portman_parsers.api import MissingValue, PdfDocument, PdfPage, SnapshotCompleteness
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document

# Neuer Aufbau: Positionen oben, Kopfblock unten, ISIN-Spalte, Punkt als Dezimaltrenner.
CURRENT = """2026-11-03 00:00:00,,,,,,,,,,,,,,
Stück / Nominale,WKN,Typ,Währung,Bezeichnung,Wert in EUR,Differenz seit Kauf absolut,Differenz seit Kauf relativ,Kaufwert in EUR,Aktueller Kurs,Differenz zum Vortag absolut,Differenz zum Vortag relativ,Morningstar Rating (Fonds),Scope Fondsrating,ISIN
2.5,BASF11,Aktie,EUR,BASF SE NA O.N.,125.004,25,0.25,100,50.0016,0,0,,--,DE000BASF111
0.999,0E5417,BEZUGSRECHT,EUR,MUSTER BEZUGSRECHT,0,--,--,--,--,--,--,--,--,XF0000E54171
10,A0D8Q4,ETF,EUR,MUSTER ETF,200.01,50,0.33,150,20.001,0,0,4 Sterne,(A),
DEPOTÜBERSICHT,,,,,,,,,,,,,,
Inhaber: ,Erika Muster,,,,,,,,,,,,,
Datum: ,2026-11-03 00:00:00,19:18:00,,,,,,,,,,,,
Kundennummer: ,102 1234567,,,,,,,,,,,,,
,,,,,,,,,,,,,,
Depotwert,EUR,325.02,,,,,,,,,,,,
Kaufwert,EUR,250,,,,,,,,,,,,
Veränderung,EUR,75.02,,,,,,,,,,,,
 ,%,0.3,,,,,,,,,,,,
Beleihungswert,EUR,200,,,,,,,,,,,,
,,,,,,,,,,,,,,
Enthält aktuell ausgeführte Orders: Nein,,,,,,,,,,,,,,
"""
# Alter Aufbau: Kopfblock oben, Name vor WKN, deutsches Zahlenformat, Kursdatum je Position.
GERMAN = """29.03.2020,,,,,,,,,,,,,,,,
DEPOTÜBERSICHT,,,,,,,,,,,,,,,,
Inhaber: ,Erika Muster,,,,,,,,,,,,,,,
Datum: ,29.03.2020,10:15,,,,,,,,,,,,,,
Kundennummer: ,102 1234567,,,,,,,,,,,,,,,
,,,,,,,,,,,,,,,,
Stück/Nom.,Bezeichnung,Notizen,WKN,Typ,Währung,Akt. Kurs,Diff. abs,Diff. %,Wert in EUR,Diff. abs,Diff. %,Datum,Zeit,Börse,Kaufkurs in EUR,Kaufwert in EUR
"19,81",MUSTER EURO ETF,,A2H57N,ETF,EUR,"97,63","-2,19","-2,19%","1.934,05","-244,61","-11,23%",27.03.2020,17:36:01,XETRA,"109,9778","2.178,66"
9,MUSTER JAPAN ETF,,ETF117,ETF,EUR,"48,471","0,377","+0,78%","436,24","+27,86","+6,82%",27.03.2020,17:36:22,XETRA,"45,3756","408,38"
,,,,,,,,,,,,,,,,
Depotwert,EUR,"2.370,29",,,,,,,,,,,,,,
Kaufwert,EUR,"2.587,04",,,,,,,,,,,,,,
"""


def parse(text, identity="comdirect-csv"):
    document = PdfDocument(identity, "d" * 64, (PdfPage(1, text, "test#csv", "csv_text"),), identity + ".csv")
    registry = default_registry()
    detection = registry.select(document)
    assert (detection.plugin_id, detection.handler_id) == ("comdirect.finanzreport", "depotuebersicht")
    return document, registry.parse(document, detection)


def test_current_layout_is_complete_within_rounding_and_maps_customer_stem_to_depot():
    document, result = parse(CURRENT)
    assert result.issues == ()
    assert not [item for item in validate_parsed_document(result) if item.severity.value == "ERROR"]
    assert result.depots[0].depot_number.value == "1234567"
    snapshot = result.depot_snapshots[0]
    assert snapshot.as_of.value == date(2026, 11, 3)
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    basf, right, etf = snapshot.positions
    assert (basf.security_id.value, basf.security_wkn.value, basf.quantity.value) == ("DE000BASF111", "BASF11", Decimal("2.5"))
    assert (basf.market_value.value, basf.purchase_value.value, basf.price.value) == (Decimal("125.004"), Decimal("100"), Decimal("50.0016"))
    assert (right.security_id.value, right.security_wkn.value) == ("XF0000E54171", "0E5417")
    assert isinstance(right.purchase_value.value, MissingValue)
    assert etf.security_id.value == "A0D8Q4" and isinstance(etf.security_wkn.value, MissingValue)
    assert all(item.excerpt in document.pages[0].text for item in result.evidence)
    assert not any("Muster" in item.excerpt for item in result.evidence)


def test_german_number_format_and_old_column_order():
    _document, result = parse(GERMAN)
    snapshot = result.depot_snapshots[0]
    assert snapshot.as_of.value == date(2020, 3, 29)
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    first = snapshot.positions[0]
    assert (first.quantity.value, first.market_value.value, first.purchase_value.value) == (Decimal("19.81"), Decimal("1934.05"), Decimal("2178.66"))
    assert first.price_date.value == date(2020, 3, 27)
    assert first.entry_price.value == Decimal("109.9778")
    assert first.entry_price_currency.value == "EUR"
    assert snapshot.total_value.value == Decimal("2370.29")


def test_rounding_beyond_half_cent_per_position_is_not_complete():
    _document, result = parse(CURRENT.replace("Depotwert,EUR,325.02", "Depotwert,EUR,325.04"))
    assert isinstance(result.depot_snapshots[0].completeness.value, MissingValue)
    assert [item.code for item in result.issues] == ["COMDIRECT_CSV_SUMME_ABWEICHEND"]


def test_purchase_total_must_match_exactly():
    _document, result = parse(CURRENT.replace("Kaufwert,EUR,250,", "Kaufwert,EUR,250.01,"))
    assert isinstance(result.depot_snapshots[0].completeness.value, MissingValue)


def test_duplicate_total_rows_prevent_completeness():
    _document, result = parse(CURRENT.replace("Kaufwert,EUR,250,", "Kaufwert,EUR,250,\nKaufwert,EUR,250,"))
    assert isinstance(result.depot_snapshots[0].completeness.value, MissingValue)
    assert "doppelt" in result.issues[0].message


def test_serial_number_date_is_rejected_without_values():
    _document, result = parse(CURRENT.replace("Datum: ,2026-11-03 00:00:00,19:18:00", "Datum: ,46329,0.8"))
    assert result.depot_snapshots == ()
    assert [(item.code, item.severity.value) for item in result.issues] == [("COMDIRECT_CSV_DATUM_UNBEKANNT", "ERROR")]


def test_additional_side_table_keeps_completeness_unknown():
    _document, result = parse(CURRENT.replace("DEPOTÜBERSICHT,", ",,,,,,,Bezeichnung,,WKN,Kaufwert in EUR\nDEPOTÜBERSICHT,"))
    assert isinstance(result.depot_snapshots[0].completeness.value, MissingValue)
    assert [item.code for item in result.issues] == ["COMDIRECT_CSV_ZEILE_UNERKANNT"]


def test_leading_time_header_fragment_is_ignored():
    _document, result = parse("Zeit,,,,,,,,,,,,,,\n" + CURRENT.split("\n", 1)[1])
    assert result.depot_snapshots[0].completeness.value == SnapshotCompleteness.COMPLETE


def test_missing_required_column_is_rejected():
    _document, result = parse(CURRENT.replace("Kaufwert in EUR", "Einstand"))
    assert result.depot_snapshots == ()
    assert [item.code for item in result.issues] == ["COMDIRECT_CSV_LAYOUT_UNBEKANNT"]
