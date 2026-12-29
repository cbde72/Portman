"""Prüft dauerhafte Abrufkontingente und das Schließen von Kurslücken."""
import json
import os
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import alpha_scheduler
import api_budget
import eodhd_scheduler
import marketdata_scheduler as market
import server


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = Clock()
        for patcher in (patch.dict(os.environ, {"PORTMAN_DATA_DIR": self.folder.name}),
                        patch.object(api_budget.time, "time", self.clock.time), patch.object(api_budget.time, "sleep", self.clock.sleep)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def spend(self, provider, wanted, cost=1):
        done = 0
        for _ in range(wanted):
            try:
                api_budget.reserve(provider, cost)
            except api_budget.BudgetExhausted:
                break
            done += 1
        return done

    def test_day_limit_survives_restart_and_slides(self):
        self.assertEqual(self.spend("eodhd", 50), 20)
        # Nichts liegt im Speicher: Ein neuer Prozess liest denselben Stand aus der Datei.
        self.assertEqual(self.spend("eodhd", 5), 0)
        self.clock.now += 20 * 3600
        self.assertEqual(self.spend("eodhd", 5), 0)
        self.clock.now += 5 * 3600
        self.assertEqual(self.spend("eodhd", 50), 20)

    def test_minute_limit_waits_instead_of_failing(self):
        start = self.clock.now
        self.assertEqual(self.spend("twelve_data", 24), 24)
        self.assertGreaterEqual(self.clock.now - start, 120)

    def test_hour_limit_stops_and_month_limit_counts_cost(self):
        self.assertEqual(self.spend("tiingo", 100), 48)
        days = 0
        month = api_budget._month(self.clock.now)
        while api_budget._month(self.clock.now) == month:
            days += self.spend("marketstack", 2, 3)
            self.clock.now += 86401
        self.assertLessEqual(days * 3, 95)

    def test_block_after_provider_message(self):
        api_budget.block("fmp", 1.0)
        self.assertEqual(self.spend("fmp", 1), 0)
        self.assertIsNotNone(api_budget.overview()["fmp"]["blocked_until"])
        self.clock.now += 3601
        self.assertEqual(self.spend("fmp", 1), 1)


class MarketDataTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.data = Path(self.folder.name)
        self.catalog = self.data / "yahoo_initial_prices.json"
        for patcher in (patch.dict(os.environ, {"PORTMAN_DATA_DIR": self.folder.name, "TIINGO_API_KEY": "test", "MARKETSTACK_API_KEY": "test"}),
                        patch.object(market, "DATA_DIR", self.data), patch.object(market, "YAHOO_FILE", self.catalog),
                        patch.object(market, "SYMBOL_MAP_FILE", self.data / "map.json"), patch("builtins.print")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def catalogue(self, symbols):
        self.catalog.write_text(json.dumps({"securities": [{"isin": f"XX{i:010d}", "name": s, "symbol": s} for i, s in enumerate(symbols)]}), encoding="utf-8")

    def stored(self, provider="tiingo"):
        rows = json.loads((self.data / market.PROVIDERS[provider]["file"]).read_text(encoding="utf-8"))["securities"]
        return {row["symbol"]: row for row in rows}

    def test_partial_day_and_earlier_gap_are_repaired(self):
        self.catalogue(["AAA"])
        today = market.TODAY
        days = [(today - timedelta(days=n)).isoformat() for n in (4, 3, 2, 1)]
        record = {"isin": "XX0000000000", "symbol": "AAA", "status": "ok", "checked_through": days[3],
                  "quotes": [{"date": days[0], "close": 1.0}, {"date": days[3], "close": 99.0}]}
        (self.data / "tiingo_prices.json").write_text(json.dumps({"securities": [record]}), encoding="utf-8")
        payload = [{"date": day, "close": 10.0 + n} for n, day in enumerate(days)]
        with patch.object(market, "_request_json", return_value=payload):
            market.run_provider("tiingo")
        quotes = {row["date"]: row["close"] for row in self.stored()["AAA"]["quotes"]}
        self.assertEqual(quotes, {day: 10.0 + n for n, day in enumerate(days)})
        # Der nächste Lauf überlappt mit den letzten Tagen, statt erst nach dem letzten Prüftag zu beginnen.
        with patch.object(market, "TODAY", today + timedelta(days=1)), patch.object(market, "_request_json", return_value=payload) as request:
            market.run_provider("tiingo")
        self.assertIn(f"startDate={(today - timedelta(days=10)).isoformat()}", request.call_args.args[0])

    def test_unsupported_symbols_do_not_use_up_the_hourly_limit(self):
        self.catalogue([f"S{i}.DE" for i in range(60)] + ["AAA"])
        calls = []

        def answer(url, headers=None):
            calls.append(url)
            if "AAA" in url:
                return [{"date": market.TODAY.isoformat(), "close": 5.0}]
            raise market.ApiError("HTTP 404", 404)

        clock = Clock()
        with patch.object(market, "_request_json", side_effect=answer), patch.object(api_budget.time, "time", clock.time), \
                patch.object(api_budget.time, "sleep", clock.sleep), patch.object(market, "MAX_DENIED_IN_A_ROW", 100):
            market.run_provider("tiingo")
            self.assertEqual(len(calls), 48)
            clock.now += 3700
            with patch.object(market, "TODAY", market.TODAY + timedelta(days=1)):
                market.run_provider("tiingo")
                self.assertEqual(len(calls), 61)
                self.assertEqual(len(self.stored()["AAA"]["quotes"]), 1)
            clock.now += 90000
            with patch.object(market, "TODAY", market.TODAY + timedelta(days=2)):
                market.run_provider("tiingo")
        # Am dritten Tag fragt nur noch das unterstützte Papier an.
        self.assertEqual(len(calls), 62)

    def test_invalid_key_is_not_mistaken_for_unsupported_symbols(self):
        self.catalogue([f"S{i}" for i in range(30)])
        with patch.object(market, "_request_json", side_effect=market.ApiError("HTTP 403", 403)) as request:
            market.run_provider("tiingo")
        self.assertEqual(request.call_count, market.MAX_DENIED_IN_A_ROW)

    def test_marketstack_rotates_in_small_batches(self):
        self.catalogue([f"S{i}" for i in range(6)])
        clock, asked = Clock(), []

        def answer(url, headers=None):
            asked.append(url.split("symbols=")[1].split("&")[0].split("%2C"))
            return {"data": [{"symbol": s, "date": market.TODAY.isoformat(), "close": 1.0} for s in asked[-1]], "pagination": {"total": 3}}

        with patch.object(market, "_request_json", side_effect=answer), patch.object(api_budget.time, "time", clock.time), \
                patch.object(api_budget.time, "sleep", clock.sleep):
            market.run_provider("marketstack")
            market.run_provider("marketstack")
            clock.now += 86500
            market.run_provider("marketstack")
        self.assertEqual([sorted(batch) for batch in asked], [["S0", "S1", "S2"], ["S3", "S4", "S5"]])


class PriorityTests(unittest.TestCase):
    def test_eodhd_fetches_prices_before_everything_else(self):
        today = date(2026, 12, 24)
        securities = [{"isin": name} for name in ("NEW", "OLD", "FRESH", "UNKNOWN")]
        results = {
            "OLD": {"checked_through": {"eod": "2026-12-04"}},
            "FRESH": {"checked_through": {"eod": "2026-12-23", "dividends": "2026-12-20", "splits": "2026-12-20"}},
            "UNKNOWN": {"status": "symbol_not_found", "symbol_checked_on": "2026-12-20"},
        }
        tasks = [(s["isin"], d) for s, d in eodhd_scheduler.due_tasks(securities, results, (*eodhd_scheduler.DATASETS, *eodhd_scheduler.OTHER_DATASETS), today)]
        self.assertEqual(tasks[:2], [("NEW", "eod"), ("OLD", "eod")])
        self.assertEqual({d for _isin, d in tasks[2:6]}, {"dividends", "splits"})
        self.assertNotIn(("FRESH", "eod"), tasks)
        self.assertNotIn("UNKNOWN", {isin for isin, _dataset in tasks})

    def test_alpha_vantage_keeps_older_quotes(self):
        merged = alpha_scheduler._merge_quotes([{"date": "2026-01-02", "close": 1}, {"date": "2026-12-01", "close": 2}], [{"date": "2026-12-01", "close": 3}])
        self.assertEqual(merged, [{"date": "2026-01-02", "close": 1}, {"date": "2026-12-01", "close": 3}])

    def test_last_runs_survive_restart_and_ignore_future(self):
        with TemporaryDirectory() as folder, patch.object(server, "FETCH_RUNS_FILE", Path(folder) / "runs.json"):
            self.assertEqual(server.load_last_runs(), {})
            server.save_last_run("Tiingo", 1000.0)
            server.save_last_run("EODHD", 9e12)
            self.assertEqual(server.load_last_runs(), {"Tiingo": 1000.0})


if __name__ == "__main__":
    unittest.main()
