"""Parserauftrag 4.47: anrechenbare ausländische Quellensteuer der ING-Rückseite als Steuerdetail (keine Zahlung)."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

DIVIDEND = """ING-DiBa
Ertragsgutschrift
ISIN (WKN) LU0629459743 (A1JA1R)
Wertpapierbezeichnung Muster Welt Fonds
Nominale 10,00000 Stück
Ertragsausschüttung per Stück 0,9600 USD
Ex-Tag 13.08.2026
Zahltag 18.08.2026
Brutto USD 9,60
Zwischensumme USD 9,60
Umg. z. Dev.-Kurs (1,176470)
Gesamtbetrag zu Ihren Gunsten EUR 8,16
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 20.08.2026
Direkt-Depot Nr.: 1234567890
KapSt-pflichtiger Kapitalertrag 5,71 EUR
Mit Sparer-Pauschbetrag verrechnet -5,71 EUR
Anrechenbare ausländische Quellensteuer 1,44 EUR
"""


class IngTaxDetailTest(unittest.TestCase):
    def test_creditable_foreign_tax_is_a_tax_detail_not_a_movement(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            store = SQLiteStore(root / "v10.sqlite")
            store.migrate()
            path = root / "ing-ertrag.pdf"
            path.write_bytes(make_text_pdf(DIVIDEND))
            _result, items, _warnings = PortmanParserAdapter(store).parse_path("doc-1", str(path), path.name)
            item, = items
            details = {component.kind: component.amount.text for component in item.components
                       if component.category == "tax_detail" and component.amount is not None}
            self.assertEqual(details["creditable_foreign_tax"], "1.44")
            self.assertEqual(details["exemption_order_used"], "5.71")
            self.assertFalse(any(movement.amount and movement.amount.text == "1.44" for movement in item.movements))


if __name__ == "__main__":
    unittest.main()
