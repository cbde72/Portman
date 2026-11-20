"""4.42: Depotüberträge (ING Übertrag, comdirect Depotausgang) und Umtausch als Information."""
from decimal import Decimal

from portman_parsers.api import PdfDocument, PdfPage
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document

ING = """Übertrag Eingang
nachstehende Wertpapiere haben wir Ihrem Depot gutgeschrieben:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
12,00 Stück 05.03.2024 1234567890Fresenius SE & Co. KGaA
Inhaber-Aktien o.N.
ISIN (WKN): DE0005785604 (578560)
Girosammelverwahrung
30,00 Stück 05.03.2024 1234567891SAP SE
Inhaber-Aktien o.N.
ISIN (WKN): DE0007164600 (716400)
Girosammelverwahrung
Direkt-Depot Nr.: 8000000001
Datum: 07.03.2024
ING-DiBa AG
"""

COMDIRECT = """comdirect bank
AUSGANG
VALUTA
04.03.24
DEPOTNR.:
123456789
Nachstehende Werte haben wir Ihrem Depot entnommen und auftragsgemäß
an den unten genannten Begünstigten übertragen.
Z.G. BLZ 50010517, NR 8000000001 , MUSTER
UNSERE AUFTRAGS-REFERENZ 1A2B3C4D5E6F7
NENNWERT WPKNR BEZEICHNUNG
STK 30 716460 SAP SE
DE0007164600 Inhaber-Aktien o.N.
"""


def parse(text, name):
    document = PdfDocument(name, "e" * 64, (PdfPage(1, text),), name + ".pdf")
    registry = default_registry()
    detection = registry.select(document)
    result = registry.parse(document, detection)
    validate_parsed_document(result)
    return detection, result


def test_ing_transfer_in_has_one_event_per_position_with_details():
    detection, result = parse(ING, "ing-uebertrag")
    assert (detection.plugin_id, detection.handler_id) == ("user.ing-wertpapiere", "bestandsveraenderung")
    assert [event.kind for event in result.events] == ["TRANSFER_IN", "TRANSFER_IN"]
    first = result.events[0]
    assert first.security_movements[0].quantity == Decimal("12.00")
    details = first.transfer_details
    assert (details.direction.value, details.target_depot_ref, details.security_isin, details.reference) == (
        "INBOUND", "8000000001", "DE0005785604", "1234567890")
    assert details.transfer_date.isoformat() == "2024-03-05"
    assert first.bank_reference == "1234567890"


def test_ing_exchange_is_notice_without_movement():
    _detection, result = parse(ING.replace("Übertrag Eingang", "Umtausch Ausgang"), "ing-umtausch")
    assert {event.kind for event in result.events} == {"CORPORATE_ACTION_NOTICE"}
    assert all(event.security_movements == () and event.cash_movements == () for event in result.events)


def test_comdirect_outbound_transfer_names_target_depot():
    detection, result = parse(COMDIRECT, "cd-ausgang")
    assert (detection.plugin_id, detection.handler_id) == ("user.comdirect-ertraege", "depotausgang")
    event, = result.events
    assert event.kind == "TRANSFER_OUT"
    assert event.security_movements[0].quantity == Decimal("-30")
    details = event.transfer_details
    assert (details.direction.value, details.source_depot_ref, details.target_depot_ref, details.security_isin) == (
        "OUTBOUND", "123456789", "8000000001", "DE0007164600")
    assert details.transfer_date.isoformat() == "2024-03-04"
    assert details.reference == "1A2B3C4D5E6F7"
