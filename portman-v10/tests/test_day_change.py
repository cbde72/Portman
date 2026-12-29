"""Gewinn zum Vortag (V10-407): Summe über Positionen, Kurstage und Lücken."""
from datetime import date
import unittest

from portman_v10.application.contracts import DepotHolding
from portman_v10.application.day_change import day_change
from portman_v10.domain.rational import RationalAmount as R

AS_OF = date(2026, 12, 9)


def holding(account, instrument, gain, before, day=9, previous=8, quantity=R(1)):
    known = gain is not None
    return DepotHolding(account, instrument, AS_OF, None, None, quantity, "calculated",
                        api_day_gain=R(gain) if known else None, api_day_previous_value=R(before) if known else None,
                        api_price_date=date(2026, 12, day), api_previous_price_date=date(2026, 12, previous))


class DayChangeTests(unittest.TestCase):
    def test_sum_ratio_and_day_range(self):
        result = day_change((holding("d1", "a", 10, 500), holding("d2", "a", 20, 1000), holding("d1", "b", -45, 1500, 8, 7)))
        self.assertEqual((result.gain, result.ratio, result.missing), (R(-15), R(-15, 3000), 0))
        self.assertEqual((result.first_day, result.last_day, result.previous_day), (date(2026, 12, 8), AS_OF, None))

    def test_missing_counts_instruments_once_and_closed_positions_not(self):
        result = day_change((holding("d1", "a", 10, 500), holding("d1", "b", None, None), holding("d2", "b", None, None),
                             holding("d1", "zu", None, None, quantity=R(0)), holding("d1", "c", None, None, quantity=None)))
        self.assertEqual((result.gain, result.missing, result.previous_day), (R(10), 2, date(2026, 12, 8)))

    def test_nothing_comparable_is_unknown_not_zero(self):
        result = day_change((holding("d1", "a", None, None),))
        self.assertEqual((result.gain, result.ratio, result.missing), (None, None, 1))


if __name__ == "__main__":
    unittest.main()
