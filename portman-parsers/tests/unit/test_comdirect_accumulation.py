"""4.40: comdirect „Gutschrift fälliger Wertpapier-Erträge – Ertragsthesaurierung“ als Information ohne Geld- und Stückbewegung."""
from decimal import Decimal

from portman_parsers.api import PdfDocument, PdfPage
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document

TEXT = """15.01.2018
Herrn
Max Muster
Depotnr.: 123456789
Gutschrift fälliger Wertpapier-Erträge
Ertragsthesaurierung
Depotbestand Wertpapier-Bezeichnung WKN/ISIN
per 31.12.2017 A0D8QZ iSh.ST.Euro.Small 200 U.ETF DE
STK 58,958 DE000A0D8QZ7 Inhaber-Anteile
Emissionsland: DEUTSCHLAND
EUR 0,1234567 Thesaurierung pro Stück für Geschäftsjahr 01.01.17 bis 31.12.17
Zufluß: 31.12.2017
K E I N E B A R A U S S C H Ü T T U N G
Information zur steuerlichen Behandlung dieses Geschäftsvorganges und den auf
Ihrem Konto gebuchten Endbetrag finden Sie auf der separaten Steuermitteilung
(Referenz-Nr. 12ID3DXRJ4A567I8).
comdirect bank
Aktiengesellschaft
"""


def test_accumulation_notice_is_information_without_movements():
    document = PdfDocument("cd-thes", "b" * 64, (PdfPage(1, TEXT),), "gutschrift.pdf")
    registry = default_registry()
    detection = registry.select(document)
    assert (detection.plugin_id, detection.handler_id) == ("user.comdirect-ertraege", "ertragsthesaurierung")
    result = registry.parse(document, detection)
    validate_parsed_document(result)
    event, = result.events
    assert event.kind == "ACCUMULATION_NOTICE"
    assert event.cash_movements == () and event.security_movements == ()
    assert (event.security_isin, event.security_wkn) == ("DE000A0D8QZ7", "A0D8QZ")
    assert event.event_date.isoformat() == "2017-12-31"
    proof = next(item for item in result.evidence if item.evidence_id in event.event_date_evidence_ids)
    assert proof.field == "accrual_date" and proof.excerpt == "Zufluß: 31.12.2017"
    assert result.attributes["accumulation_per_unit"] == "0,1234567"
    assert result.attributes["quantity"] == "58,958"
    assert result.attributes["tax_notice_reference"] == "12ID3DXRJ4A567I8"
    assert Decimal(result.attributes["accumulation_per_unit"].replace(",", ".")) > 0
