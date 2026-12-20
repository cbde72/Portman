"""Dashboard-Kachel Rendite (Nutzerauftrag 20.12.2026): nur Kernwerte, formatiert."""
import time
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from portman_v10.application.contracts import CapitalMonth, PeriodReturn, PortfolioReturns
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from test_web_neu_analyse import NeuAnalysePageTests


class NeuDashboardReturnTileTests(NeuAnalysePageTests):
    def test_tile_shows_irr_ttwr_and_gain_per_year(self):
        capital = (CapitalMonth(date(2026, 1, 1), date(2026, 1, 31), R(5000), R(4000), R(0), R(0), R(0), R(4000)),
                   CapitalMonth(date(2026, 2, 1), date(2026, 2, 28), R(5200), R(0), R(0), R(0), R(0), R(4000)),
                   CapitalMonth(date(2026, 3, 1), date(2026, 3, 31), R(5500), R(500), R(0), R(0), R(0), R(4500)))
        months = (PeriodReturn(date(2026, 1, 1), date(2026, 1, 31), None, "unknown"),
                  PeriodReturn(date(2026, 2, 1), date(2026, 2, 28), R(1, 10), "complete"),
                  PeriodReturn(date(2026, 3, 1), date(2026, 3, 31), R(1, 10), "partial"))
        years = (PeriodReturn(date(2014, 1, 1), date(2014, 12, 31), R(1, 10), "complete"),
                 PeriodReturn(date(2026, 1, 1), date(2026, 3, 31), R(21, 100), "partial"))
        bridge = SimpleNamespace(categories=())
        with patch.object(ImportWorkflow, "get_period_returns",
                          return_value=PortfolioReturns("EUR", (), 3, months, (), years, capital)), \
                patch.object(ImportWorkflow, "get_performance_bridge", return_value=bridge):
            html = self._get("/neu?date=2026-03-31")
            deadline = time.monotonic() + 5
            while "Verlauf wird berechnet" in html and time.monotonic() < deadline:
                time.sleep(0.02)
                html = self._get("/neu?date=2026-03-31")
        tile = html[html.index('id="db-returns"'):]
        tile = tile[:tile.index("</section>")]
        self.assertIn("seit 1. Februar 2026", tile, "Januar ohne Monatsrendite: Zeitraum ab Februar")
        self.assertIn("5.500,00", tile)
        self.assertIn("5.000,00", tile, "Anfangswert = Depotwert Ende Januar")
        self.assertIn("+500,00", tile, "Kapitalfluss im März")
        self.assertIn("0,00", tile[tile.index('id="db-irr"'):], "kein Gewinn im Zeitraum: IZF 0 %")
        self.assertIn("↑ 21,00", tile[tile.index('id="db-ttwr"'):], "1,1 × 1,1 − 1")
        self.assertIn('id="db-ttwr-annual"', tile)
        years_part = tile[tile.index('id="db-returns-years"'):]
        self.assertIn("2026", years_part)
        self.assertIn("+1.000,00", years_part, "Wertzuwachs 2026: 5500 − 0 − 4500")
        self.assertNotIn("2014", years_part, "Renditen erst ab 2015 (Nutzerauftrag 19.12.2026)")


if __name__ == "__main__":
    unittest.main()
