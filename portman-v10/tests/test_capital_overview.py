"""Reiter Kapital (9. Dezember 2026): Kennzahlen, Kapitalfluss und Jahreszeilen im Kern (capital_overview)."""
from datetime import date
import unittest

from portman_v10.application.capital_overview import capital_overview
from portman_v10.application.contracts import CapitalMonth, PortfolioReturns
from portman_v10.domain.rational import RationalAmount as R


def month(year, number, value, buys, sells, transfers_in, transfers_out, invested, unvalued=0):
    from calendar import monthrange
    return CapitalMonth(date(year, number, 1), date(year, number, monthrange(year, number)[1]), value, buys, sells,
                        transfers_in, transfers_out, invested, unvalued)


class CapitalOverviewTests(unittest.TestCase):
    def test_kpis_flows_years_and_unknown_values(self):
        months = (
            month(2024, 11, R(0), R(0), R(0), R(0), R(0), R(0)),  # ohne Bestand und Bewegung: nicht angezeigt
            month(2024, 12, R(1000), R(1000), R(0), R(0), R(0), R(1000)),
            month(2025, 6, R(1300), R(200), R(50), R(0), R(0), R(1150)),
            month(2025, 12, R(1500), R(0), R(0), R(100), R(0), R(1250)),
            month(2026, 1, R(1700), R(0), R(0), R(400), R(0), R(1650)),
            month(2026, 2, None, R(0), R(300), None, R(0), R(1350), 1),
        )
        overview = capital_overview(PortfolioReturns("EUR", (), 9, (), (), (), months))
        self.assertEqual([item.period_start for item in overview.months][0], date(2024, 12, 1))
        self.assertEqual(len(overview.months), 5)
        self.assertEqual((overview.value, overview.invested, overview.unvalued_moves), (None, R(1350), 1))
        self.assertIsNone(overview.gain, "Depotwert unbekannt → Wertzuwachs unbekannt, nie 0")
        self.assertIsNone(overview.gain_ratio)
        # Letzte 12 angezeigten Monate: 200 − 50 + 100 + 400 + 1000 (Dez 24); Februar mit Bewegung ohne Wert ausgelassen.
        self.assertEqual((overview.net_12, overview.net_12_partial), (R(1650), True))
        self.assertEqual([(flow.inflow, flow.outflow) for flow in overview.month_flows],
                         [(R(1000), R(0)), (R(200), R(50)), (R(100), R(0)), (R(400), R(0)), (None, R(300))])
        self.assertEqual([(flow.label_start, flow.inflow, flow.outflow) for flow in overview.year_flows],
                         [(date(2024, 1, 1), R(1000), R(0)), (date(2025, 1, 1), R(300), R(50)), (date(2026, 1, 1), None, R(300))])
        years = {row.year: row for row in overview.years}
        self.assertEqual((years[2024].net, years[2024].change), (R(1000), R(0)), "Vorjahresende ohne Bestand = 0")
        # 2025: 1500 − 1000 (Dezember 2024) − Netto 250 = 250
        self.assertEqual((years[2025].buys, years[2025].sells, years[2025].transfers_in, years[2025].net, years[2025].change),
                         (R(200), R(50), R(100), R(250), R(250)))
        self.assertEqual((years[2026].net, years[2026].value_end, years[2026].change), (None, None, None))

    def test_gain_ratio_and_empty(self):
        months = (month(2026, 1, R(1100), R(1000), R(0), R(0), R(0), R(1000)),)
        overview = capital_overview(PortfolioReturns("EUR", (), 1, (), (), (), months))
        self.assertEqual((overview.gain, overview.gain_ratio), (R(100), R(1, 10)))
        self.assertIsNone(capital_overview(PortfolioReturns("EUR", (), 1, (), (), (), ())))
        self.assertIsNone(capital_overview(PortfolioReturns("EUR", (), 1, (), (), (),
                                                            (month(2026, 1, R(0), R(0), R(0), R(0), R(0), R(0)),))))


if __name__ == "__main__":
    unittest.main()
