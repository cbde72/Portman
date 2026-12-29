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
from portman_v10.application.advance_tax import allocate_to_lots
from portman_v10.application.portfolio_health import (
    AnalysisSettings, OpenLot, allocation_drift, concentration, correlation_report, joint_pairs, lot_position, sharpe_ratio, simulate_sale, unrealized_summary,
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

    def test_paid_advance_reduces_gain_before_partial_exemption(self):
        lots = (OpenLot(date(2020, 1, 1), R(10), R(100), advance=R(20)), OpenLot(date(2021, 1, 1), R(10), R(150), advance=R(5)))
        position = lot_position("d", "i", R(20), R(20), lots, "ETF", R(3, 10), None, (2023,))
        self.assertEqual((position.gain, position.tax, position.advance_gaps), (R(150), R(125) * R(7, 10) * R(26375, 100000), (2023,)))
        sale = simulate_sale(position, R(5))  # halbe erste Tranche: Gewinn 50, davon 10 schon als Vorabpauschale angesetzt
        self.assertEqual((sale.gain, sale.advance, sale.taxable), (R(50), R(10), R(28)))

    def test_advance_is_allocated_by_quantity_and_month_of_purchase(self):
        lots = (("alt", date(2022, 5, 1), R(10)), ("neu", date(2024, 7, 15), R(10)))
        self.assertEqual(allocate_to_lots(R(30), lots, 2024), {"alt": R(2), "neu": R(1)})  # 7. Monat zählt 6/12
        self.assertEqual(allocate_to_lots(R(30), (("x", None, R(1)),), 2024), {})

    def test_concentration_and_unrealized_summary(self):
        spread = concentration([R(1, 10)] * 4 + [R(6, 10)])
        self.assertEqual((spread.largest, spread.top5, spread.top10), (R(6, 10), R(1), R(1)))
        self.assertEqual(spread.effective, Decimal("2.5"))  # 1 ÷ (0,36 + 4 × 0,01)
        self.assertIsNone(concentration([]))
        summary = unrealized_summary((self._position(), self._position("crypto"), self._position(second_cost=None)))
        tax = R(105) * R(26375, 100000)
        self.assertEqual((summary.gain, summary.tax, summary.net, summary.taxed, summary.open), (R(300), tax, R(150) - tax, 1, 2))

    def test_stated_advances_are_assigned_to_lots_held_at_year_end(self):
        import json
        import sqlite3
        from types import SimpleNamespace
        from unittest.mock import patch
        from portman_v10.infrastructure.portfolio_health import lot_advances

        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE instrument_tax_notices(notice_kind,instrument_id,depot_account_id,accrual_date,components_json,"
                           "document_id,created_at,notice_id)")

        def notice(day, amount, depot="d", document="Beleg"):
            connection.execute("INSERT INTO instrument_tax_notices VALUES('ADVANCE_TAX','i',?,?,?,?,?,?)", (depot, day, json.dumps(
                [{"category": "tax_detail", "kind": "advance_before_partial_exemption", "amount": amount, "currency": "EUR"}]), document, day, document))
        notice("2024-01-02", "30")   # für 2023; davon 10 Stück später verkauft
        notice("2024-01-02", "30", document="Zweitausfertigung")
        notice("2025-01-02", "12")   # für 2024 mit Korrektur
        notice("2025-03-01", "-2")
        notice("2025-01-02", "99", depot="anderes")
        part = lambda key, day, units: SimpleNamespace(lot=SimpleNamespace(lot_id=key, acquired_on=day), quantity=R(units))
        old, sold, new = part("alt", date(2021, 3, 1), 10), part("verkauft", date(2020, 1, 1), 10), part("neu", date(2025, 2, 1), 5)
        held = {2023: ((sold, old), False), 2024: ((old,), False)}
        with patch("portman_v10.infrastructure.realized_gains.open_lots", side_effect=lambda _c, _a, _i, day: held[day.year]):
            per_unit, gaps = lot_advances(connection, "d", "i", (old, new), date(2026, 6, 1))
        self.assertEqual(per_unit, {"alt": R(30, 20) + R(1), "neu": R(0)})
        self.assertEqual(gaps, (2025,), "2021/2022 ohne Vorabpauschale, 2025 ohne Mitteilung")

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
