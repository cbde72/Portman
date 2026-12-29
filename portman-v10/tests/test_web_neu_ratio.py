import unittest

from portman_v10.domain.rational import RationalAmount
from portman_v10.web.neu import return_level


class ReturnLevelLargeRatioTest(unittest.TestCase):
    def test_huge_numerator_and_denominator_do_not_overflow(self):
        # Fehler 19.12.2026: exakte Periodenrendite mit Zähler/Nenner jenseits der float-Grenze → OverflowError
        ratio = RationalAmount(3 * 10**400 + 1, 10**401)  # rund 30 %
        self.assertEqual(return_level(ratio), 4)
        self.assertEqual(return_level(RationalAmount(-3 * 10**400, 10**402)), -2)  # rund −3 %
