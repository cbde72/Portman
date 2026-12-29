"""Kennzahlen: Herleitung aus Yahoo-Antworten und gespeicherten Kursen, Abruftakt und Fehlerverhalten."""
import json
import unittest
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.request import urlopen

import key_figures_scheduler as kf

TODAY = datetime.now(UTC).date()


def series(**types):
    return {"timeseries": {"result": [{"meta": {"type": [name]}, name: [
        {"asOfDate": day, "currencyCode": "EUR", "reportedValue": {"raw": value}} for day, value in rows.items()]} for name, rows in types.items()]}}


def chart(price=100, currency="EUR", ago=(30, 400)):
    stamps = [int(datetime.combine(TODAY - timedelta(days=days), datetime.min.time(), UTC).timestamp()) for days in ago]
    return {"chart": {"result": [{"meta": {"regularMarketPrice": price, "currency": currency},
                                  "events": {"dividends": {str(stamp): {"amount": 2.5, "date": stamp} for stamp in stamps}}}]}}


class DeriveTests(unittest.TestCase):
    def test_ratios_use_one_fiscal_year_and_growth_the_right_distance(self):
        ratios, years = kf.parse_series(series(
            quarterlyPeRatio={"2025-06-30": 12, "2025-09-30": 13.654}, annualOperatingRevenue={"2022-12-31": 1000, "2024-12-31": 1100, "2025-12-31": 1331},
            annualNetIncomeCommonStockholders={"2024-12-31": 200, "2025-12-31": 100}, annualStockholdersEquity={"2025-12-31": 500},
            annualTotalDebt={"2024-12-31": 999}, annualCashDividendsPaid={"2025-12-31": -40}))
        self.assertEqual(ratios, {"pe": {"value": 13.65, "as_of": "2025-09-30"}})
        figures = {key: item["value"] for key, item in kf.derive(years).items()}
        self.assertEqual(figures, {"return_on_equity": 20.0, "net_margin": 7.51, "payout_ratio": 40.0, "revenue_growth_1y": 21.0,
                                   "revenue_growth_3y": 10.0, "net_income_growth_1y": -50.0})
        self.assertNotIn("debt_to_equity", figures, "Schulden eines anderen Jahres zählen nicht")

    def test_losses_and_negative_equity_give_no_misleading_ratio(self):
        _ratios, years = kf.parse_series(series(annualNetIncomeCommonStockholders={"2024-12-31": -5, "2025-12-31": -10},
                                                annualStockholdersEquity={"2025-12-31": -50}, annualOperatingRevenue={"2025-12-31": 100},
                                                annualCashDividendsPaid={"2025-12-31": -4}))
        self.assertEqual({key: item["value"] for key, item in kf.derive(years).items()}, {"net_margin": -10.0})
        self.assertEqual(kf.derive({}), {})

    def test_dividend_yield_counts_twelve_months_and_skips_pence(self):
        self.assertEqual(kf.dividend_yield(chart(), TODAY)["value"], 2.5)
        self.assertEqual(kf.dividend_yield(chart(ago=()), TODAY)["value"], 0.0)
        self.assertIsNone(kf.dividend_yield(chart(currency="GBp"), TODAY))
        self.assertIsNone(kf.dividend_yield({"chart": {"result": None}}, TODAY))

    def test_price_figures_need_enough_and_current_history(self):
        days = [TODAY - timedelta(days=index) for index in range(1110, -1, -1)]
        quotes = [(day.isoformat(), 100.0) for day in days if day.weekday() < 5]
        half = len(quotes) // 2
        quotes[half] = (quotes[half][0], 60.0)
        figures = {key: item["value"] for key, item in kf.price_figures(quotes, TODAY).items()}
        self.assertEqual((figures["return_1y"], figures["return_3y"], figures["max_drawdown_3y"], figures["volatility_1y"]), (0, 0, -40, 0))
        self.assertEqual(set(kf.price_figures(quotes[-300:], TODAY)), {"return_1y", "volatility_1y", "below_high_52w", "above_low_52w"})
        self.assertEqual(kf.price_figures(quotes[:-30], TODAY), {})


class RunTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        (self.data / "yahoo_initial_prices.json").write_text(json.dumps({"securities": [
            {"isin": f"XX000000000{index}", "name": f"Papier {index}", "symbol": f"S{index}", "currency": "EUR",
             "quotes": [{"date": "2001-01-01", "close": 1}, {"date": (TODAY - timedelta(days=9)).isoformat(), "close": 5, "adjusted_close": 4}]}
            for index in range(3)]}), encoding="utf-8")
        (self.data / "yahoo_daily_updates.json").write_text(json.dumps({"securities": [
            {"isin": "XX0000000000", "quotes": [{"date": TODAY.isoformat(), "close": 6, "adjusted_close": 6}]}]}), encoding="utf-8")
        for name, value in (("DATA_DIR", self.data), ("CATALOG", self.data / "yahoo_initial_prices.json"),
                            ("PRICES", (self.data / "yahoo_initial_prices.json", self.data / "yahoo_daily_updates.json")), ("OUTPUT", self.data / "key_figures.json"), ("PAUSE_SECONDS", 0)):
            patcher = patch.object(kf, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        quiet = patch("builtins.print")
        quiet.start()
        self.addCleanup(quiet.stop)

    def saved(self):
        return {item["isin"]: item for item in json.loads((self.data / "key_figures.json").read_text(encoding="utf-8"))["securities"]}

    @staticmethod
    def answer(path, params):
        return chart() if "/chart/" in path else series(quarterlyPeRatio={"2025-09-30": 10})

    def test_week_of_rest_and_old_values_survive_a_failure(self):
        with patch.object(kf, "get_json", side_effect=self.answer) as call:
            self.assertEqual(kf.run(), {"updated": 3, "failed": 0, "securities": 3})
            self.assertEqual(call.call_count, 6)
            kf.run()
            self.assertEqual(call.call_count, 6, "vor Ablauf von sieben Tagen kein neuer Abruf")
        document = json.loads((self.data / "key_figures.json").read_text(encoding="utf-8"))
        old = (TODAY - timedelta(days=8)).isoformat()
        for item in document["securities"]:
            item["checked_on"] = old
        (self.data / "key_figures.json").write_text(json.dumps(document), encoding="utf-8")
        with patch.object(kf, "get_json", side_effect=RuntimeError("HTTP 500")):
            self.assertEqual(kf.run()["failed"], 3)
        item = self.saved()["XX0000000001"]
        self.assertEqual((item["figures"]["pe"]["value"], item["checked_on"], item["error"]), (10, old, "HTTP 500"))

    def test_rate_limit_ends_the_run_but_keeps_every_security(self):
        with patch.object(kf, "get_json", side_effect=kf.RateLimited("429")) as call:
            self.assertEqual(kf.run(), {"updated": 0, "failed": 0, "securities": 3})
        self.assertEqual((call.call_count, len(self.saved())), (1, 3))

    def test_endpoint_filters_by_isin_and_works_without_data(self):
        import server
        with patch.object(server, "DATA_DIR", self.data):
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(None))
            self.addCleanup(httpd.server_close)
            Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.shutdown)

            def get(query=""):
                with urlopen(f"http://127.0.0.1:{httpd.server_port}/api/v1/key-figures{query}", timeout=10) as response:
                    return json.load(response)
            self.assertEqual(get()["data"], [])
            with patch.object(kf, "get_json", side_effect=self.answer):
                kf.run()
            self.assertEqual(get()["count"], 3)
            row, = get("?isin=xx0000000002")["data"]
            self.assertEqual((row["symbol"], row["figures"]["pe"]["value"]), ("S2", 10))

    def test_quotes_merge_updates_and_drop_old_days(self):
        _securities, quotes = kf.load_quotes(TODAY)
        self.assertEqual(sorted(quotes["XX0000000000"].values()), [4, 6])
        self.assertEqual(list(quotes["XX0000000001"].values()), [4])


if __name__ == "__main__":
    unittest.main()
