import json

import pytest
from portman_parsers.api import PdfDocument, PdfPage
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document


@pytest.mark.parametrize("title", ["Steuerverprobung", "nachträgliche Verlustverrechnung"])
def test_ing_addendum_supplies_signed_items_without_movements(title):
    text = f"""ING-DiBa
Verlustverrechnung / {title}
Zusatzbeleg
Verlustverrechnung vom: 30.12.2024 / 1
Verrechnungstopfjahr 2024
Gewinn Aktien Verlust Aktien
Ertrag Allgemein Verlust Allgemein
Summen Verlustverrechnung 0,00 0,00
Inländ. Dividende 0,00 0,00
WKN A00001 24,12 0,00
Buchungsdatum 10.02.2024 0,00
Depotnummer 1234567890 0,00 0,00
Inv. Vorabpauschale Storno 0,00 0,00
WKN A00002 -1,76 0,00
Buchungsdatum 22.10.2024 0,00
Depotnummer 1234567890 0,00 0,00
Kursverlust Aktien 0,00 12,34
WKN A00003 0,00 0,00
Buchungsdatum 23.10.2024 0,00
Depotnummer 1234567890 0,00 0,00
Beleg-Nr. 9876543210 0,00
Zinsen Einlagen 0,00 0,00
Kontonummer 1111222233 10,04 0,00
Buchungsdatum 30.12.2024 0,00
nachträgliche Verlustverrechnung 0,00 0,00
Kontonummer 1111222233 0,00 0,00
Buchungsdatum 30.12.2024 0,00
Summen nach Verlustverrechnung 123,45 67,89"""
    registry = default_registry()
    document = PdfDocument("synthetisch", "a" * 64, (PdfPage(1, text),), "zusatzbeleg.pdf")
    detection = registry.select(document)
    assert detection.handler_id == "verlustverrechnung_zusatzbeleg"
    result = registry.parse(document, detection)
    rows = json.loads(result.attributes["ing_loss_offset_items"])
    assert [(row["kind"], row["amount"]) for row in rows] == [
        ("DIVIDEND", "24.12"), ("ADVANCE", "-1.76"), ("SELL", "-12.34"), ("INTEREST", "10.04")]
    assert rows[2]["reference"] == "9876543210"
    assert rows[3]["account_number"] == "1111222233"
    assert all(row["tax_year"] == 2024 and row["evidence_ids"] for row in rows)
    assert not result.events and not result.loss_offsets and not result.issues
    assert not validate_parsed_document(result)
