"""V10-356 bis V10-360: Vergleich, Drawdown, Sharpe Ratio, Drift, Korrelation, TER, Tax Drag und Tranchen (reine Rechnung)."""
import json
import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from portman_v10.application.comparison import series_from_closes, series_from_cumulative
from portman_v10.application.contracts import ApplicationError, CumulativeReturn, PeriodReturn, PortfolioReturns
from portman_v10.application.portfolio_analysis import drawdown
from portman_v10.application.portfolio_health import (
    AnalysisSettings, OpenLot, allocation_drift, correlation_report, joint_pairs, lot_position, sharpe_ratio, simulate_sale,
    tax_drag, weighted_cost)
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.domain.realized import DepotLotFifo, FifoLot
from portman_v10.infrastructure.comparison_data import ComparisonData
from portman_v10.infrastructure.portfolio_health import load_settings, save_settings


def months(count, start=date(2024, 1, 1)):
    days = [start]
    for _ in range(count):
        days.append((days[-1] + timedelta(days=32)).replace(day=1))
    return days


def cumulative(*ratios, start=date(2024, 1, 1)):
    growth, points = R(1), [(start, R(0))]
    for day, ratio in zip(months(len(ratios), start)[1:], ratios):
        growth = growth * (R(1) + ratio)
        points.append((day, growth - R(1)))
    return CumulativeReturn(start, tuple(points), growth - R(1), 0)


class ComparisonTests(unittest.TestCase):
    def test_closes_use_last_quote_before_the_day_and_never_invent_values(self):
        days = tuple(months(3))
        series = series_from_closes("index:x", "X", (
            (date(2023, 12, 29), Decimal(100)), (date(2024, 1, 31), Decimal(110)), (date(2024, 2, 10), Decimal(500))), days, "Punkte")
        self.assertEqual([None if ratio is None else ratio.display(2) for _day, ratio in series.points], ["0.00", "0.10", None, None],
                         "Der Kurs vom 10.2. ist am 29.2. zu alt")
        self.assertEqual((series.until, series.since), (date(2024, 2, 1), None))

    def test_later_start_is_named_and_starts_at_zero(self):
        series = series_from_closes("index:x", "X", ((date(2024, 1, 31), Decimal(50)), (date(2024, 2, 29), Decimal(75))), tuple(months(2)), "Punkte")
        self.assertEqual(series.since, date(2024, 2, 1))
        self.assertEqual([None if ratio is None else ratio.display(2) for _day, ratio in series.points], [None, "0.00", "0.50"])

    def test_depot_series_is_rebased_to_chart_start(self):
        series = series_from_cumulative("depot:a", "A", cumulative(R(1), R(1, 2), R(1, 10)), tuple(months(3)[1:]))
        self.assertEqual([ratio.display(2) for _day, ratio in series.points], ["0.00", "0.50", "0.65"])
        self.assertIsNotNone(series_from_cumulative("depot:a", "A", None, tuple(months(3))).error)

    def _data(self, replies):
        calls = []

        def opener(request, timeout=None):
            address = request if isinstance(request, str) else request.full_url
            parts = urlsplit(address)
            calls.append((parts.path, parse_qs(parts.query)))
            reply = replies.get(parts.path)
            if reply is None:
                raise OSError("aus")
            return BytesIO(json.dumps(reply).encode())
        return ComparisonData("http://test/api/v1", opener), calls

    def test_options_hide_indices_without_history_and_prefer_own_names(self):
        data, calls = self._data({
            "/api/v1/indices": {"indices": [{"id": "gut", "name": "Gut", "symbol": "^G", "quote_count": 900},
                                            {"id": "kurz", "name": "Kurz", "quote_count": 2}]},
            "/api/v1/securities": {"data": [{"isin": "DE0000000001", "name": "Server", "status": "ok", "quote_count": 90}]}})
        options = data.options({"DE0000000001": "Eigener Name"})
        self.assertEqual([item.key for item in options.indices], ["index:gut"])
        self.assertEqual(options.short_indices, 1)
        self.assertEqual(options.securities[0].name, "Eigener Name")
        data.options({})
        self.assertEqual(len(calls), 2, "zweiter Aufruf aus dem Zwischenspeicher")

    def test_unreachable_server_gives_message_and_is_asked_again(self):
        data, calls = self._data({})
        self.assertIsNotNone(data.options({}).error)
        before = len(calls)
        self.assertIsNotNone(data.series("index:gut", tuple(months(3)), {}, date(2024, 6, 1)).error)
        self.assertGreater(len(calls), before, "Fehler werden nicht gemerkt")
        self.assertIsNotNone(ComparisonData("").series("wertpapier:DE0000000001", tuple(months(3)), {}, date(2024, 6, 1)).error)

    def test_index_series_reads_closes(self):
        data, _calls = self._data({
            "/api/v1/indices": {"indices": [{"id": "gut", "name": "Gut", "quote_count": 900}]},
            "/api/v1/indices/gut": {"quotes": [{"date": "2023-12-29", "close": 100.0}, {"date": "2024-01-31", "close": 125.0},
                                                {"date": "2024-02-29", "close": None}], "pagination": {"total": 3}}})
        series = data.series("index:gut", tuple(months(2)), {}, date(2024, 6, 1))
        self.assertEqual((series.ratio.display(2), series.until, series.last_value), ("0.25", date(2024, 2, 1), Decimal("125.0")))


class RiskTests(unittest.TestCase):
    def test_drawdown_finds_deepest_fall_and_recovery(self):
        result = drawdown(cumulative(R(1, 4), R(-1, 5), R(-1, 4), R(1), R(-1, 10)))
        self.assertEqual(result.maximum, R(-2, 5), "0,8 × 0,75 − 1")
        self.assertEqual((result.peak, result.trough, result.recovered), (date(2024, 2, 1), date(2024, 4, 1), date(2024, 5, 1)))
        self.assertEqual(result.current, R(-1, 10))

    def test_drawdown_without_fall_open_fall_and_missing_series(self):
        self.assertEqual(drawdown(cumulative(R(1, 10), R(0))).maximum, R(0))
        self.assertIsNone(drawdown(cumulative(R(1, 10), R(-1, 2))).recovered)
        self.assertIsNone(drawdown(None))

    def test_sharpe_needs_twelve_full_months(self):
        ratios = [R(3, 100), R(-1, 100)] * 6
        result = sharpe_ratio(cumulative(*ratios), Decimal(0))
        # Mittel 1 %, Stichprobenstreuung 2 % × √(12/11): 0,01 ÷ 0,0208893 × √12
        self.assertAlmostEqual(float(result.ratio), 1.658312, places=5)
        self.assertAlmostEqual(float(result.volatility), 0.0723627, places=6)
        self.assertLess(sharpe_ratio(cumulative(*ratios), Decimal(5)).ratio, result.ratio)
        short = sharpe_ratio(cumulative(*ratios[:11]), Decimal(0))
        self.assertEqual((short.ratio, short.months), (None, 11))
        self.assertIsNone(sharpe_ratio(cumulative(*[R(1, 100)] * 12), Decimal(0)).ratio, "ohne Schwankung nicht definiert")

    def test_sharpe_ignores_partial_months(self):
        base = cumulative(*[R(3, 100), R(-1, 100)] * 6)
        extended = CumulativeReturn(base.since, (*base.points, (date(2025, 1, 15), R(9))), R(9), 0)
        self.assertEqual(sharpe_ratio(extended, Decimal(0)).ratio, sharpe_ratio(base, Decimal(0)).ratio)


class RebalancingTests(unittest.TestCase):
    def test_drift_band_and_trade_amount(self):
        settings = AnalysisSettings((("ETF", Decimal(70)), ("stock", Decimal(25)), ("bond", Decimal(5))))
        rows = {row.key: row for row in allocation_drift(
            [("ETF", R(640), R(64, 100)), ("stock", R(360), R(36, 100))], R(1000), settings)}
        self.assertEqual((rows["ETF"].drift, rows["ETF"].outside, rows["ETF"].trade), (R(-6, 100), True, R(60)))
        self.assertEqual((rows["stock"].outside, rows["stock"].trade), (True, R(-110)))
        self.assertEqual((rows["bond"].weight, rows["bond"].drift, rows["bond"].outside), (R(0), R(-5, 100), True), "Band: ab ± 5")
        self.assertIsNone(allocation_drift([("ETF", R(1), R(1))], R(1), AnalysisSettings())[0].drift)

    def test_settings_are_checked_and_stored(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            self.assertEqual(load_settings(path), AnalysisSettings())
            good = AnalysisSettings((("ETF", Decimal("62.5")), ("stock", Decimal("37.5"))), Decimal(4), Decimal("1.5"))
            save_settings(path, good)
            self.assertEqual(load_settings(path), good)
            with self.assertRaises(ApplicationError):
                save_settings(path, AnalysisSettings((("ETF", Decimal(60)),)))
            self.assertEqual(load_settings(path), good, "Fehler überschreibt nichts")
            (path / "analyse-einstellungen.json").write_text("{kaputt", encoding="utf-8")
            self.assertEqual(load_settings(path), AnalysisSettings())

    def test_correlation_of_equal_and_opposite_series(self):
        as_of = date(2026, 12, 18)
        prices = {"a": {}, "b": {}, "c": {}, "kurz": {as_of: 1.0}}
        up = down = 100.0
        for index in range(157):
            day = as_of - timedelta(weeks=156 - index)
            move = 0.03 if index % 3 else -0.05
            up, down = up * (1 + move), down * (1 - move)
            prices["a"][day], prices["b"][day], prices["c"][day] = up, up * 2, down
        weights = {"a": R(1, 2), "b": R(1, 4), "c": R(1, 8), "kurz": R(1, 8)}
        report = correlation_report(prices, weights, {"a": "ETF", "b": "stock", "c": "bond"}, as_of)
        self.assertEqual((report.weeks, report.stress_weeks, report.missing, report.covered), (156, 31, ("kurz",), R(7, 8)))
        table = dict(zip(report.classes.keys, report.classes.normal))
        self.assertAlmostEqual(table["ETF"][1], 1.0, places=6)
        self.assertAlmostEqual(table["ETF"][2], -1.0, places=6)
        self.assertEqual(joint_pairs(None), ())
        self.assertIsNone(correlation_report({}, weights, {}, as_of).classes)


class CostAndTaxTests(unittest.TestCase):
    def test_weighted_ter_counts_stocks_as_zero_and_names_missing(self):
        cost = weighted_cost([("e", R(600), R(6, 10)), ("s", R(300), R(3, 10)), ("f", R(100), R(1, 10))], R(1000),
                             {"e": "ETF", "s": "stock", "f": "fund"}, {"e": R(1, 5)})
        self.assertEqual((cost.ratio, cost.yearly, cost.fund_ratio), (R(12, 10000), R(12, 10), R(2, 1000)))
        self.assertEqual((cost.missing, cost.missing_weight), (("f",), R(1, 10)))

    def test_tax_drag_subtracts_only_advance_tax_from_net(self):
        year = PeriodReturn(date(2025, 1, 1), date(2025, 12, 31), R(1, 10), "complete")
        month = tuple(PeriodReturn(date(2025, m, 1), date(2025, m, 28), R(0), "complete", R(0), R(1000)) for m in range(1, 13))
        returns = PortfolioReturns("EUR", (), 1, month, (), (year,), ())
        row, = tax_drag(returns, {2025: (R(15), R(5), True)})
        self.assertEqual((row.drag, row.net, row.gross), (R(2, 100), R(95, 1000), R(115, 1000)))
        unknown, = tax_drag(returns, {2025: (None, R(5), False)})
        self.assertEqual((unknown.drag, unknown.net, unknown.taxes_complete), (None, None, False))

    def _position(self, asset_class="ETF", exemption=R(3, 10), problem=None, second_cost=R(150)):
        return lot_position("d", "i", R(20), R(20), (OpenLot(date(2020, 1, 1), R(10), R(100)), OpenLot(date(2021, 1, 1), R(10), second_cost)),
                            asset_class, exemption, problem)

    def test_sale_uses_oldest_lots_and_partial_exemption(self):
        position = self._position()
        self.assertEqual((position.gain, position.tax), (R(150), R(105) * R(26375, 100000)))
        sale = simulate_sale(position, R(12))
        self.assertEqual((sale.cost, sale.gain, len(sale.lots)), (R(130), R(110), 2))
        self.assertEqual(sale.tax, R(77) * R(26375, 100000))
        self.assertEqual(self._position("stock", None).tax, R(150) * R(26375, 100000), "Aktie: keine Teilfreistellung")
        for quantity in (R(0), R(21)):
            with self.assertRaises(ValueError):
                simulate_sale(position, quantity)

    def test_tax_stays_unknown_when_basis_is_uncertain(self):
        for position in (self._position("crypto"), self._position("etc"), self._position(exemption=None), self._position(problem="passt nicht"),
                         self._position(second_cost=None)):
            self.assertIsNone(position.tax)
        self.assertEqual(simulate_sale(self._position(second_cost=None), R(10)).gain, R(100), "nur die belegte Tranche verkauft")
        loss = lot_position("d", "i", R(1), R(5), (OpenLot(None, R(1), R(9)),), "stock", None, None)
        self.assertEqual((loss.gain, loss.tax), (R(-4), R(0)))

    def test_open_parts_do_not_consume_lots(self):
        fifo = DepotLotFifo()
        for name, day in (("neu", date(2022, 1, 1)), ("alt", date(2020, 1, 1))):
            fifo.add(FifoLot(name, day, R(10), R(100), None, "EUR"), R(10))
        fifo.sell(R(4))
        self.assertEqual([(part.lot.lot_id, part.quantity, part.cost) for part in fifo.open_parts()], [("alt", R(6), R(60)), ("neu", R(10), R(100))])
        self.assertEqual(fifo.remaining(), R(16))


if __name__ == "__main__":
    unittest.main()
