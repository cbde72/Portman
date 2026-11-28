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


RIGHTS_IN = """Wertpapier Eingang
nachstehende Wertpapiere haben wir Ihrem Depot gutgeschrieben:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
30,00 Stück 26.06.2026 0012345678Muster AG
Inhaber-Bezugsrechte
ISIN (WKN): DE0007164600 (716400)
Fälligkeit: 10.07.2026
Girosammelverwahrung
Wir haben Ihnen Bezugsrechte für die laufende Kapitalerhöhung
eingebucht.
Direkt-Depot Nr.: 8000000001
Datum: 30.06.2026
ING-DiBa AG
"""
RIGHTS_OUT = RIGHTS_IN.replace("Wertpapier Eingang", "Wertpapier Ausgang").replace("26.06.2026 0012345678", "17.07.2026 0012345679").replace(
    "Wir haben Ihnen Bezugsrechte für die laufende Kapitalerhöhung\neingebucht.",
    "Für Ihre nicht ausgeübten Bezugsrechte wurde kein Erlös gezahlt. Wir\nhaben Ihren Bestand deshalb wertlos ausgebucht.")


def test_ing_subscription_rights_are_booked_in_and_expired_worthless_4_53():
    """4.53: Bezugsrechte aus Kapitalerhöhung – Einbuchung (+) und wertlose Ausbuchung (−) als Stückbewegung ohne Geld."""
    for text, kind, quantity, sentence in (
            (RIGHTS_IN, "RIGHTS_ALLOCATION", Decimal("30.00"), "Bezugsrechte für die laufende Kapitalerhöhung\neingebucht."),
            (RIGHTS_OUT, "RIGHTS_EXPIRY", Decimal("-30.00"), "wertlos ausgebucht.")):
        _detection, result = parse(text, "ing-" + kind.lower())
        event, = result.events
        assert event.kind == kind and event.cash_movements == () and event.transfer_details is None
        movement, = event.security_movements
        assert (movement.security_id, movement.quantity) == ("DE0007164600", quantity)
        excerpts = [item.excerpt for item in result.evidence if item.evidence_id in event.evidence_ids]
        assert "Inhaber-Bezugsrechte" in excerpts and any(excerpt.endswith(sentence) for excerpt in excerpts)
    # Ohne den belegten Erläuterungssatz bzw. bei anderer Gattung bleibt es Information ohne Bestandsbuchung.
    for text in (RIGHTS_IN.replace("laufende Kapitalerhöhung", "Maßnahme"), RIGHTS_IN.replace("Inhaber-Bezugsrechte", "Inhaber-Aktien o.N."),
                 RIGHTS_IN.replace("Wertpapier Eingang", "Umtausch Eingang")):
        _detection, result = parse(text, "ing-bezugsrechte-hinweis")
        assert [event.kind for event in result.events] == ["CORPORATE_ACTION_NOTICE"]
        assert result.events[0].security_movements == ()


SPLIT = """Wertpapier Eingang
nachstehende Wertpapiere haben wir Ihrem Depot gutgeschrieben:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
33,23007 Stück 31.08.2026 0012345680Muster Inc.
Registered Shares o.N.
ISIN (WKN): US0378331005 (865985)
Girosammelverwahrung
Die Gesellschaft hat einen Aktiensplit durchgeführt. Wir haben Ihrem
Depot die Splitaktien eingebucht.
Die ursprünglichen Anschaffungskosten werden auf Ihre neue
Gesamtstückzahl aufgeteilt.
Das Splitverhältnis lautet 1:3 auf Ihren Bestand vom 28.08.2026.
Direkt-Depot Nr.: 8000000001
Datum: 01.09.2026
ING-DiBa AG
"""
SPIN_OFF = """Wertpapier Eingang
nachstehende Wertpapiere haben wir Ihrem Depot gutgeschrieben:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
7,71946 Stück 10.12.2026 0012345681Muster Truck AG
junge Namens-Aktien o.N.
ISIN (WKN): DE0007164600 (716400)
Girosammelverwahrung
Die Gesellschaft hat einen Spin-off durchgeführt. Wir haben Ihrem
Depot die neuen Aktien eingebucht.
Die Einbuchung erfolgte steuerneutral. Das heißt, die ursprünglichen
Anschaffungskosten werden auf die neuen Bestände aufgeteilt.
Die Einbuchung erfolgte i.V. 2:1 auf Ihren Bestand in der WKN 710000.
Direkt-Depot Nr.: 8000000001
Datum: 11.12.2026
ING-DiBa AG
"""


def test_ing_split_and_spin_off_carry_evidenced_ratio_4_54():
    """4.54: Split/Spin-off – Einbuchung als Stückbewegung, Verhältnis „Bestand : Einbuchung“ mit Fundstelle."""
    from datetime import date
    from portman_parsers.api import CorporateActionType, MissingValue

    _detection, result = parse(SPLIT, "ing-split")
    event, = result.events
    assert event.kind == "STOCK_SPLIT" and event.cash_movements == ()
    assert (event.security_movements[0].security_id, event.security_movements[0].quantity) == ("US0378331005", Decimal("33.23007"))
    details = event.corporate_action_details
    assert details.action_type is CorporateActionType.STOCK_SPLIT
    assert (details.ratio_held, details.ratio_received, details.record_date) == (Decimal(1), Decimal(3), date(2026, 8, 28))
    assert details.source_security_wkn is MissingValue.UNKNOWN
    excerpts = {item.evidence_id: item.excerpt for item in result.evidence}
    assert excerpts[details.ratio_evidence_ids[0]] == "Das Splitverhältnis lautet 1:3 auf Ihren Bestand vom 28.08.2026."

    split_99 = SPLIT.replace("Die Gesellschaft hat einen Aktiensplit durchgeführt.", "Für o.g. Wertpapiergattung wurde ein Split\ndurchgeführt.").replace(
        "lautet 1:3", "ist 1:99")
    details = parse(split_99, "ing-split-99")[1].events[0].corporate_action_details
    assert (details.ratio_held, details.ratio_received) == (Decimal(1), Decimal(99))

    _detection, result = parse(SPIN_OFF, "ing-spin-off")
    event, = result.events
    details = event.corporate_action_details
    assert event.kind == "SPIN_OFF" and event.security_movements[0].quantity == Decimal("7.71946")
    assert (details.action_type, details.ratio_held, details.ratio_received, details.source_security_wkn) == (
        CorporateActionType.SPIN_OFF, Decimal(2), Decimal(1), "710000")
    assert details.record_date is MissingValue.UNKNOWN

    # Ohne belegtes Verhältnis oder bei einem Ausgang bleibt es Information ohne Bestandsbuchung.
    for text in (SPLIT.replace("Das Splitverhältnis lautet 1:3 auf Ihren Bestand vom 28.08.2026.", ""),
                 SPIN_OFF.replace("Wertpapier Eingang", "Wertpapier Ausgang")):
        events = parse(text, "ing-kapitalmassnahme-hinweis")[1].events
        assert [(item.kind, item.security_movements, item.corporate_action_details) for item in events] == [
            ("CORPORATE_ACTION_NOTICE", (), None)]


def test_ing_exchange_is_notice_without_movement():
    _detection, result = parse(ING.replace("Übertrag Eingang", "Umtausch Ausgang"), "ing-umtausch")
    assert {event.kind for event in result.events} == {"CORPORATE_ACTION_NOTICE"}
    assert all(event.security_movements == () and event.cash_movements == () for event in result.events)


EXCHANGE_OUT = """Umtausch Ausgang
nachstehende Wertpapiere haben wir Ihrem Depot entnommen:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
12,32 Stück 06.03.2026 0012345699Muster PLC
Registered Shares EO 0,001
ISIN (WKN): IE00BZ12WP82 (A2DSYC)
Girosammelverwahrung
Die Gesellschaft hat fusioniert. Deshalb
wurden Ihre Aktien im Verhältnis 1:1 in die WKN A3D7VW umgetauscht.
Direkt-Depot Nr.: 8000000001
Datum: 07.03.2026
ING-DiBa AG
"""
EXCHANGE_IN = """Umtausch Eingang
nachstehende Wertpapiere haben wir Ihrem Depot gutgeschrieben:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
12,32 Stück 06.03.2026 0012345699Muster plc
Registered Shares EO -,001
ISIN (WKN): IE000S9YS762 (A3D7VW)
Girosammelverwahrung
Der Umtausch erfolgte steuerneutral. Das heißt, die ursprünglichen
Anschaffungsdaten werden auf den neuen Bestand übernommen.
Ihre Aktien der WKN A2DSYC wurden im Verhältnis 1:1 umgetauscht.
Direkt-Depot Nr.: 8000000001
Datum: 07.03.2026
ING-DiBa AG
"""


def test_ing_exchange_sides_carry_ratio_and_counter_security_4_59():
    """4.59: Umtausch je Beleg eine Seite – Ausgang bucht alte Stücke aus (Ziel-WKN), Eingang neue ein (Quell-WKN)."""
    from portman_parsers.api import CorporateActionType, MissingValue

    out, = parse(EXCHANGE_OUT, "ing-umtausch-aus")[1].events
    assert (out.kind, out.security_movements[0].security_id, out.security_movements[0].quantity) == (
        "EXCHANGE_OUT", "IE00BZ12WP82", Decimal("-12.32"))
    details = out.corporate_action_details
    assert (details.action_type, details.ratio_held, details.ratio_received, details.target_security_wkn,
            details.source_security_wkn) == (CorporateActionType.EXCHANGE, Decimal(1), Decimal(1), "A3D7VW", MissingValue.UNKNOWN)
    inbound, = parse(EXCHANGE_IN, "ing-umtausch-ein")[1].events
    assert (inbound.kind, inbound.security_movements[0].quantity, inbound.corporate_action_details.source_security_wkn) == (
        "EXCHANGE_IN", Decimal("12.32"), "A2DSYC")
    # Ohne belegtes Verhältnis bleibt es Information ohne Stückbewegung.
    plain, = parse(EXCHANGE_IN.replace("Ihre Aktien der WKN A2DSYC wurden im Verhältnis 1:1 umgetauscht.", ""),
                   "ing-umtausch-ohne")[1].events
    assert (plain.kind, plain.security_movements) == ("CORPORATE_ACTION_NOTICE", ())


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
