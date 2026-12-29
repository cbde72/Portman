"""Deutsche Beschriftung technischer Bestandteil-Kennungen (Nutzerfrage 20.11.2026: „WITHHOLDING_TAX was ist das“)."""
import unittest

from portman_v10.web.labels import component_label


class ComponentLabelTests(unittest.TestCase):
    def test_known_codes_are_german_and_unknown_codes_stay_visible(self):
        self.assertEqual(component_label("WITHHOLDING_TAX"), "Ausländische Quellensteuer")
        self.assertEqual(component_label("tax/CAPITAL_GAINS_TAX"), "Steuer: Kapitalertragsteuer")
        self.assertEqual(component_label("tax_detail/exemption_order_used"), "Steuerdetail: Verbrauchter Freistellungsauftrag")
        self.assertEqual(component_label("NEW_PARSER_CODE"), "NEW_PARSER_CODE", "nichts verschwindet")
        self.assertEqual(component_label(None), "")


if __name__ == "__main__":
    unittest.main()
