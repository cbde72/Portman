"""Portfolioanalyse im Kern (9. Dezember 2026): Gewichtung, Performance Map, kumulierte Rendite, Dashboard-Werte."""
from datetime import date
import unittest

from portman_v10.application.contracts import (ApplicationError, CapitalMonth, DepotHolding, DepotHoldings, ErrorCode,
                                               PeriodReturn, PortfolioReturns)
from portman_v10.application.portfolio_analysis import (cumulative_return, dashboard_returns, performance_map,
                                                        portfolio_weighting)
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.domain.values import ExactValue

AS_OF = date(2026, 12, 9)


def holding(account, instrument, value, quantity="1", **extra):
    return DepotHolding(account, instrument, AS_OF, None, None, None if quantity is None else R.from_decimal(quantity),
                        "calculated", market_value=None if value is None else ExactValue(value),
                        market_value_currency=None if value is None else "EUR", **extra)


def holdings(*items):
    return DepotHoldings(AS_OF, 7, tuple(items))


class WeightingTests(unittest.TestCase):
    def test_dimensions_other_share_currency_rule_and_closed_positions(self):
        data = holdings(
            holding("d1", "a", "600", api_price_currency="USD", price_currency="EUR"),
            holding("d1", "b", "300", price_currency="EUR"),
            holding("d2", "c", "100"),
            holding("d2", "zu", "500", quantity="0"),  # ausgebucht: zählt nicht
            holding("d2", "ohne", None),               # ohne Kurswert: nicht bewertet, Anlageklasse zählt
        )
        result = portfolio_weighting(data, {"a": "etf", "b": "stock", "ohne": "bond"}, slots=2)
        dims = {dimension.key: dimension for dimension in result.dimensions}
        self.assertEqual([dimension.key for dimension in result.dimensions], ["asset", "klasse", "depot", "waehrung"])
        assets = dims["asset"]
        self.assertEqual(assets.total, R(1000))
        self.assertEqual([(group.key, group.ratio) for group in assets.groups], [("a", R(3, 5)), ("b", R(3, 10)), ("c", R(1, 10))])
        self.assertEqual((assets.other_ratio, assets.other_count), (R(1, 10), 1))
        self.assertEqual(assets.unvalued_instrument_ids, ("ohne",))
        self.assertEqual([group.key for group in dims["klasse"].groups], ["etf", "stock", "unbekannt"])
        self.assertEqual((dims["klasse"].other_ratio, dims["klasse"].other_count), (R(1, 10), 1))
        self.assertEqual([(group.key, group.amount) for group in dims["depot"].groups], [("d1", R(900)), ("d2", R(100))])
        # Kurswährung: API vor Report vor letzter Abrechnung, sonst „unbekannt“.
        self.assertEqual([(group.key, group.amount) for group in dims["waehrung"].groups],
                         [("USD", R(600)), ("EUR", R(300)), ("unbekannt", R(100))])
        self.assertEqual(result.asset_class_count, 4, "etf, stock, bond (ohne Kurswert) und unbekannt")
        self.assertEqual(result.data_revision, 7)

    def test_no_other_share_when_all_groups_fit(self):
        result = portfolio_weighting(holdings(holding("d1", "a", "10")), {}, slots=8)
        self.assertEqual((result.dimensions[0].other_ratio, result.dimensions[0].other_count), (None, 0))


class PerformanceMapTests(unittest.TestCase):
    def test_groups_by_asset_class_with_day_change_and_unknown_change(self):
        data = holdings(
            holding("d1", "a", "200", api_day_change_ratio=R(1, 100), api_price_date=date(2026, 12, 8),
                    api_previous_price_date=date(2026, 12, 7)),
            holding("d2", "a", "100"),
            holding("d1", "b", "500"),
            holding("d1", "c", None),
        )
        result = performance_map(data, {"a": "etf", "b": "stock"})
        self.assertEqual([(group.asset_class, group.amount) for group in result.groups], [("stock", R(500)), ("etf", R(300))])
        tile = result.groups[1].tiles[0]
        self.assertEqual((tile.instrument_id, tile.amount, tile.day_change_ratio, tile.previous_price_date),
                         ("a", R(300), R(1, 100), date(2026, 12, 7)))
        self.assertIsNone(result.groups[0].tiles[0].day_change_ratio, "ohne Vortageskurs unbekannt, nie 0 %")
        self.assertEqual((result.without_change_count, result.unvalued_count), (1, 1))


def period(year, month, ratio, status="complete"):
    from calendar import monthrange
    return PeriodReturn(date(year, month, 1), date(year, month, monthrange(year, month)[1]), ratio, status)


class DashboardTests(unittest.TestCase):
    def test_cumulative_return_uses_last_run_without_gap(self):
        months = (period(2026, 1, R(1, 10)), period(2026, 2, None, "unknown"), period(2026, 3, R(1, 10)),
                  period(2026, 4, R(-1, 20), "partial"), period(2026, 5, None, "empty"))
        result = cumulative_return(PortfolioReturns("EUR", (), 1, months, (), ()))
        self.assertEqual(result.since, date(2026, 3, 1))
        # 1,1 × 0,95 − 1 = 0,045; Punkte am Monatsanfang und je am Tag nach dem Monatsende.
        self.assertEqual(result.points, ((date(2026, 3, 1), R(0)), (date(2026, 4, 1), R(1, 10)), (date(2026, 5, 1), R(9, 200))))
        self.assertEqual((result.ratio, result.partial_count), (R(9, 200), 1))
        self.assertIsNone(cumulative_return(PortfolioReturns("EUR", (), 1, (period(2026, 1, None, "unknown"),), (), ())))

    def test_gain_ratio_from_holdings_value_and_bridge_error_kept_apart(self):
        capital = (CapitalMonth(date(2026, 1, 1), date(2026, 1, 31), R(900), R(1000), R(0), R(0), R(0), R(1000)),)
        returns = PortfolioReturns("EUR", ("d1",), 4, (), (), (), capital)
        seen = []

        def failing(date_from):
            seen.append(date_from)
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Brücke fehlt")
        result = dashboard_returns(returns, R(1200), failing)
        self.assertEqual(result.gain_ratio, R(1, 5), "(1200 − 1000) ÷ 1000 mit dem Depotwert laut Bestand")
        self.assertEqual((result.bridge, result.bridge_error), (None, "Brücke fehlt"))
        self.assertEqual(seen, [date(2025, 12, 31)])
        self.assertEqual(result.capital.invested, R(1000))
        self.assertIsNone(dashboard_returns(returns, None, lambda _day: ()).gain_ratio, "Depotwert unbekannt, nie 0")


if __name__ == "__main__":
    unittest.main()
