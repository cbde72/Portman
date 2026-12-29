import unittest

from portman_v10.web.server import _cent_view


class CentViewTest(unittest.TestCase):
    """Nutzerauftrag 19.12.2026: Kaufwert in /neu/bestand höchstens auf Cent anzeigen, exakter Wert im Tooltip."""

    def test_long_fifo_cost_is_rounded_for_display_only(self):
        view = _cent_view({"text": "1345.34000000000004", "currency": "EUR", "tone": ""})
        self.assertEqual(view["text"], "≈ 1345.34")
        self.assertEqual(view["title"], "exakt 1345.34000000000004")
        self.assertEqual(_cent_view({"text": "1103.00999999999996", "currency": "EUR"})["text"], "≈ 1103.01")

    def test_cent_exact_unknown_and_fraction_stay_unchanged(self):
        exact = {"text": "404.5", "currency": "EUR"}
        self.assertIs(_cent_view(exact), exact)
        self.assertIsNone(_cent_view(None))
        fraction = {"text": "1/3", "currency": "EUR"}
        self.assertIs(_cent_view(fraction), fraction)
