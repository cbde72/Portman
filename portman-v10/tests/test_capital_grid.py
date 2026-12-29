"""Raster oben im Reiter Kapital (Nutzerauftrag 21.12.2026, Grautöne): Netto-Zufluss je Jahr und Monat."""
from datetime import date
from types import SimpleNamespace
import unittest

from portman_v10.application.capital_overview import capital_net_grid
from portman_v10.application.contracts import CapitalFlowPeriod
from portman_v10.domain.rational import RationalAmount

R = RationalAmount


class CapitalNetGridTest(unittest.TestCase):
    def test_net_per_month_newest_year_first_and_year_total_from_core(self):
        overview = SimpleNamespace(
            month_flows=(CapitalFlowPeriod(date(2025, 11, 1), R(1000), R(0)),
                         CapitalFlowPeriod(date(2025, 12, 1), R(200), R(500)),
                         CapitalFlowPeriod(date(2026, 1, 1), None, R(0))),
            years=(SimpleNamespace(year=2025, net=R(700)), SimpleNamespace(year=2026, net=None)))
        grid = capital_net_grid(overview)
        self.assertEqual([2026, 2025], [year for year, _months, _total in grid])
        year_2025 = grid[1]
        self.assertIs(False, year_2025[1][0], "Monat ohne Bestand wird nicht angezeigt")
        self.assertEqual(R(1000), year_2025[1][10])
        self.assertEqual(R(-300), year_2025[1][11])
        self.assertEqual(R(700), year_2025[2])
        self.assertIsNone(grid[0][1][0], "Bewegung ohne Wert bleibt unbekannt, nie 0")
        self.assertIsNone(grid[0][2])


if __name__ == "__main__":
    unittest.main()
