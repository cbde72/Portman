"""Kachel Rendite (Nutzerauftrag 20.12.2026): IZF, TTWROR und Wertzuwachs je Jahr im Kern."""
import unittest
from datetime import date
from decimal import Decimal, localcontext

from portman_v10.application.capital_overview import capital_overview
from portman_v10.application.contracts import CapitalMonth, PeriodReturn, PortfolioReturns
from portman_v10.application.portfolio_analysis import cumulative_return
from portman_v10.application.return_metrics import annualized, internal_rate, return_metrics
from portman_v10.domain.rational import RationalAmount as R


def close(test, value, expected, places=8):
    test.assertIsNotNone(value)
    test.assertAlmostEqual(Decimal(value.numerator) / Decimal(value.denominator), expected, places=places)


class InternalRateTests(unittest.TestCase):
    def test_one_payment_over_one_year(self):
        close(self, internal_rate([(date(2025, 1, 1), R(1000))], date(2026, 1, 1), R(1100)), Decimal("0.1"))

    def test_two_payments_satisfy_the_rate_equation(self):
        flows = [(date(2025, 1, 1), R(1000)), (date(2025, 7, 2), R(1000))]
        rate = internal_rate(flows, date(2026, 1, 1), R(2300))
        with localcontext() as context:
            context.prec = 34
            r = Decimal(rate.numerator) / Decimal(rate.denominator)
            value = sum(Decimal(1000) * (1 + r) ** (Decimal((date(2026, 1, 1) - day).days) / 365) for day, _ in flows)
        self.assertAlmostEqual(value, Decimal(2300), places=4)
        self.assertLess(R(15, 100), rate, "zweite Zahlung nur ein halbes Jahr gebunden: mehr als 300 ÷ 2000")

    def test_loss_gives_negative_rate_and_no_solution_gives_none(self):
        close(self, internal_rate([(date(2025, 1, 1), R(1000))], date(2026, 1, 1), R(800)), Decimal("-0.2"))
        self.assertIsNone(internal_rate([], date(2026, 1, 1), R(100)))
        self.assertIsNone(internal_rate([(date(2025, 1, 1), R(-1000))], date(2026, 1, 1), R(800)))

    def test_annualized(self):
        close(self, annualized(R(21, 100), 730), Decimal("0.1"), places=3)
        self.assertIsNone(annualized(None, 10))
        self.assertIsNone(annualized(R(-1), 10))


class ReturnMetricsTests(unittest.TestCase):
    def _returns(self, capital, ratios, years=()):
        months = tuple(PeriodReturn(month.period_start, month.period_end, ratio, "unknown" if ratio is None else "complete")
                       for month, ratio in zip(capital, ratios))
        return PortfolioReturns("EUR", (), 1, months, (), years, capital)

    def test_window_starts_after_last_unvalued_value_and_matches_ttwr(self):
        capital = (CapitalMonth(date(2024, 12, 1), date(2024, 12, 31), None, R(0), R(0), R(0), R(0), R(0)),
                   CapitalMonth(date(2025, 1, 1), date(2025, 1, 31), R(1000), R(1000), R(0), R(0), R(0), R(1000)),
                   CapitalMonth(date(2025, 2, 1), date(2025, 2, 28), R(1050), R(0), R(0), R(0), R(0), R(1000)),
                   CapitalMonth(date(2025, 3, 1), date(2025, 3, 31), R(1100), R(0), R(0), R(0), R(0), R(1000)))
        years = (PeriodReturn(date(2025, 1, 1), date(2025, 3, 31), R(1, 10), "partial"),)
        returns = self._returns(capital, (None, R(0), R(1, 20), R(1, 21)), years)
        metrics = return_metrics(returns, capital_overview(returns), cumulative_return(returns), date(2025, 3, 31))
        self.assertEqual(metrics.since, date(2025, 2, 1), "Dezember ohne Wert: Januar hat keinen bewerteten Anfangswert")
        self.assertEqual((metrics.start_value, metrics.end_value, metrics.net_flow, metrics.gain), (R(1000), R(1100), R(0), R(100)))
        self.assertEqual(metrics.ttwr, R(1, 10), "1,05 × 22/21 − 1 über denselben Zeitraum")
        close(self, metrics.irr, Decimal("1.1") ** (Decimal(365) / Decimal(59)) - 1, places=6)
        close(self, metrics.ttwr_annual, Decimal("1.1") ** (Decimal(365) / Decimal(59)) - 1, places=6)
        self.assertIsNone(metrics.irr_note)
        self.assertEqual([(item.year, item.ttwr, item.ttwr_status, item.change) for item in metrics.years],
                         [(2025, R(1, 10), "partial", None)], "Vorjahresende ohne Wert: Wertzuwachs unbekannt, nie 0")

    def test_unvalued_flow_in_last_month_gives_no_irr_and_a_note(self):
        capital = (CapitalMonth(date(2025, 1, 1), date(2025, 1, 31), R(1000), R(1000), R(0), R(0), R(0), R(1000)),
                   CapitalMonth(date(2025, 2, 1), date(2025, 2, 28), R(1200), None, R(0), R(0), R(0), None, 1))
        returns = self._returns(capital, (R(0), R(1, 10)))
        metrics = return_metrics(returns, capital_overview(returns), cumulative_return(returns), date(2025, 2, 28))
        self.assertIsNone(metrics.irr)
        self.assertIsNone(metrics.ttwr)
        self.assertEqual(metrics.irr_note, "Kapitalbewegung oder Depotwert ohne Bewertung")


if __name__ == "__main__":
    unittest.main()
