"""P7 (0.66.0): comdirect „Verkauf der Spitze resultierend aus FUSION“ – Barabgeltung der Bruchteile des alten Fonds.

Synthetischer Beleg im Aufbau des Originals, nur Platzhalterwerte."""

from datetime import date
from decimal import Decimal

from portman_parsers.api import PdfDocument, PdfPage
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document

TEXT = """ COMDIRECT BANK
Datum: 20.07.2020
Geschtag: 10.07.2020
Belegnr: 123456

Depotnr.:
1234567
Neuer Muster ETF
Inhaber-Anteile I o.N.

Verkauf der Spitze resultierend aus FUSION

unter Ausbuchung von:

Alter Muster Fonds Real Es.
Wertpapier-Kenn-Nr. ABC0D1
Act. Nom. EUR Dis. oN

STK
-0,4321
GIROSAMMELDEPOT
Referenzierungsnummer
2ABCDEFGHI12

Verrechnung über Konto DE02 1203 0000 0000 2020 51 EUR

Kurs pro Stuecke
EUR
12,3456

Zu Ihren Gunsten vor Steuern:
EUR
5,33
Valuta: 14.07.2020

Die angefallenen Bruchteile werden bar abgegolten.
Informationen zur steuerlichen Behandlung finden Sie auf der separaten Steuermitteilung.
comdirect bank AG
"""


def test_fusion_fraction_sale_is_a_sale_of_the_old_fund():
    registry = default_registry()
    source = PdfDocument("synthetic-fusion", "b" * 64, (PdfPage(1, TEXT),), "beleg.pdf")
    detection = registry.select(source)
    assert detection.handler_id == "wertpapierverkauf"
    result = registry.parse(source, detection)
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value in {"ERROR", "CRITICAL"}]
    assert not result.issues
    event, = result.events
    assert (event.kind, event.event_date, event.security_wkn) == ("SELL", date(2020, 7, 14), "ABC0D1")
    assert event.security_name == "Alter Muster Fonds Real Es."
    cash, = event.cash_movements
    assert (cash.amount, cash.movement_type.value, cash.value_date) == (Decimal("5.33"), "SECURITY_SELL", date(2020, 7, 14))
    trade, = event.trades
    assert (trade.side, trade.wkn, trade.quantity, trade.price, trade.trade_date) == (
        "SELL", "ABC0D1", Decimal("0.4321"), Decimal("12.3456"), date(2020, 7, 10))
    assert not event.tax_events  # Steuer kommt per eigener Steuermitteilung
