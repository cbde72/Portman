"""Lässt die Abrufläufe mit nachgestellten Antworten vollständig durchlaufen."""
import json
import os
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import alpha_scheduler
import alpha_vantage_fetch
import api_budget
import eodhd_scheduler
import finnhub_scheduler
import leeway_scheduler
import marketdata_scheduler
import sifting_scheduler

TODAY = date.today()


class Clock:
    now = time.time()

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class CycleTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.catalog = self.data / "yahoo_initial_prices.json"
        self.catalog.write_text(json.dumps({"securities": [{"isin": f"XX{i:010d}", "name": f"Papier {i}", "symbol": f"S{i}", "currency": "USD"}
                                                          for i in range(12)]}), encoding="utf-8")
        self.clock = Clock()
        keys = {name: "test" for name in ("EODHD_API_KEY", "FINNHUB_API_KEY", "LEEWAY_API_KEY", "SIFTING_API_KEY", "TWELVE_DATA_API_KEY", "ALPHA_VANTAGE_API_KEY")}
        patchers = [patch.dict(os.environ, {"PORTMAN_DATA_DIR": folder.name, **keys}), patch("builtins.print")]
        for name in ("time", "sleep", "monotonic"):
            patchers.append(patch(f"time.{name}", getattr(self.clock, name)))
        for module in (eodhd_scheduler, finnhub_scheduler, leeway_scheduler, sifting_scheduler, marketdata_scheduler, alpha_scheduler, alpha_vantage_fetch):
            for attribute in ("DATA_DIR", "YAHOO_FILE", "OUTPUT", "STATE", "STATE_FILE", "SYMBOL_MAP_FILE", "INPUT"):
                value = getattr(module, attribute, None)
                if isinstance(value, Path):
                    target = self.data if attribute == "DATA_DIR" else self.catalog if value.name == "yahoo_initial_prices.json" else self.data / value.name
                    patchers.append(patch.object(module, attribute, target))
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def rows(self, name):
        return json.loads((self.data / name).read_text(encoding="utf-8"))["securities"]

    def test_eodhd_covers_every_price_within_a_few_days(self):
        def answer(path, params, api_key, call_cost=1):
            if path == "user":
                return {}
            if call_cost:
                try:
                    api_budget.reserve("eodhd", call_cost)
                except api_budget.BudgetExhausted as error:
                    raise eodhd_scheduler.BudgetReached(str(error)) from None
            if path.startswith("search/"):
                return [{"ISIN": path.split("/")[1], "Code": "S", "Exchange": "US"}]
            return [{"date": TODAY.isoformat(), "open": 1, "high": 1, "low": 1, "close": 1, "adjusted_close": 1, "volume": 1}] if path.startswith("eod/") else []

        with patch.object(eodhd_scheduler, "request_json", side_effect=answer):
            eodhd_scheduler.run_cycle()
            first = sum(bool(row["quotes"]) for row in self.rows("eodhd_prices.json"))
            self.clock.now += 90000
            eodhd_scheduler.run_cycle()
        self.assertEqual(first, 10)
        rows = self.rows("eodhd_prices.json")
        self.assertEqual(sum(bool(row["quotes"]) for row in rows), 12)
        self.assertNotIn("error", {row["status"] for row in rows})

    def test_finnhub_remembers_closed_datasets(self):
        def answer(path, params, api_key):
            api_budget.reserve("finnhub")
            if path != "quote":
                raise finnhub_scheduler.FinnhubError("HTTP 403: no access")
            return {"c": 1.0}

        with patch.object(finnhub_scheduler, "get_json", side_effect=answer) as request:
            finnhub_scheduler.run_cycle()
            self.assertEqual(request.call_count, 48)
            finnhub_scheduler.run_cycle()
            self.assertEqual(request.call_count, 48)
        self.assertTrue(all(row["live_quote"] for row in self.rows("finnhub_prices.json")))

    def test_sifting_reloads_history_once(self):
        stamp = 1000 * int((date.today() - date(1970, 1, 1)).days * 86400)
        record = {"isin": "XX0000000000", "symbol": "S0", "status": "ok", "history_complete": True, "live_quote": {},
                  "checked_through": (TODAY - timedelta(days=1)).isoformat(), "quotes": [{"date": TODAY.isoformat(), "close": 9.0}]}
        (self.data / sifting_scheduler.OUTPUT.name).write_text(json.dumps({"securities": [record]}), encoding="utf-8")

        def answer(path, api_key, params=None, compressed=False):
            api_budget.reserve("sifting")
            return {"data": [{"t": stamp, "o": 1, "h": 1, "l": 1, "c": 2, "v": 1}], "meta": {}}

        with patch.object(sifting_scheduler, "get_json", side_effect=answer) as request:
            sifting_scheduler.run_cycle()
        starts = [call.args[2]["start"] for call in request.call_args_list if len(call.args) > 2 and call.args[2]]
        self.assertEqual(set(starts), {"1990-01-01"})
        row = next(row for row in self.rows(sifting_scheduler.OUTPUT.name) if row["isin"] == "XX0000000000")
        self.assertEqual([quote["close"] for quote in row["quotes"]], [2.0])
        self.assertTrue(row["gaps_checked"])

    def test_sifting_continues_a_complete_history_with_overlap(self):
        yesterday = TODAY - timedelta(days=1)
        record = {"isin": "XX0000000000", "symbol": "S0", "status": "ok", "history_complete": True, "gaps_checked": True, "live_quote": {},
                  "checked_through": yesterday.isoformat(), "quotes": [{"date": yesterday.isoformat(), "close": 1.0}]}
        self.catalog.write_text(json.dumps({"securities": [{"isin": record["isin"], "name": "Papier", "symbol": "S0"}]}), encoding="utf-8")
        (self.data / sifting_scheduler.OUTPUT.name).write_text(json.dumps({"securities": [record]}), encoding="utf-8")
        with patch.object(sifting_scheduler, "get_json", return_value={"data": [], "meta": {}}) as request:
            sifting_scheduler.run_cycle()
        params = next(call.args[2] for call in request.call_args_list if call.args[0].startswith("hist/"))
        self.assertEqual(params["start"], (yesterday - timedelta(days=sifting_scheduler.OVERLAP_DAYS)).isoformat())
        self.assertLess(params["start"], params["end"])

    def test_late_dividends_are_found_by_overlap(self):
        yesterday = TODAY - timedelta(days=1)
        checked = {name: yesterday.isoformat() for name in ("quotes", "eod", "dividends", "splits")}
        record = {"isin": "XX0000000000", "symbol": "S0.US", "status": "ok", "quotes": [], "gaps_checked": True, "checked_through": checked,
                  "corporate_actions": {"dividends": [], "splits": []}, "symbol_match": {"symbol": "S0.US"}}
        self.catalog.write_text(json.dumps({"securities": [{"isin": record["isin"], "name": "Papier", "symbol": "S0"}]}), encoding="utf-8")
        for module in (leeway_scheduler, eodhd_scheduler):
            (self.data / module.OUTPUT.name).write_text(json.dumps({"securities": [record]}), encoding="utf-8")
        with patch.object(leeway_scheduler, "get_json", return_value=[]) as leeway, \
                patch.dict(leeway_scheduler.INTERVAL_DAYS, {name: 1 for name in leeway_scheduler.INTERVAL_DAYS}):
            leeway_scheduler.run_cycle()
        starts = {call.args[2]["from"] for call in leeway.call_args_list if call.args[0].startswith(("dividends/", "splits/"))}
        self.assertEqual(starts, {(yesterday - timedelta(days=leeway_scheduler.OVERLAP_DAYS)).isoformat()})
        with patch.object(eodhd_scheduler, "request_json", side_effect=lambda path, *_a, **_k: {} if path == "user" else []) as eodhd, \
                patch.dict(eodhd_scheduler.REFRESH_DAYS, {name: 1 for name in eodhd_scheduler.REFRESH_DAYS}):
            eodhd_scheduler.run_cycle()
        starts = {call.args[1]["from"] for call in eodhd.call_args_list if call.args[0].startswith(("div/", "splits/"))}
        self.assertEqual(starts, {(yesterday - timedelta(days=eodhd_scheduler.OVERLAP_DAYS)).isoformat()})

    def test_leeway_stays_within_day_limit(self):
        def answer(path, api_key, params=None, cost=1):
            api_budget.reserve("leeway", cost)
            return [{"ISIN": path.rsplit("/", 1)[1], "Code": "S", "Exchange": "US"}] if path.startswith("general") else [{"date": TODAY.isoformat(), "close": 1}]

        with patch.object(leeway_scheduler, "get_json", side_effect=answer):
            first = sum(leeway_scheduler.run_cycle()["units"] for _ in range(3))
            self.clock.now += 90000
            second = sum(leeway_scheduler.run_cycle()["units"] for _ in range(3))
        # 12 Papiere zu je 5 Einheiten: 50 am ersten Tag, der Rest am nächsten.
        self.assertEqual((first, second), (50, 10))
        self.assertTrue(all(row["quotes"] for row in self.rows(leeway_scheduler.OUTPUT.name)))

    def test_twelve_data_full_day_stays_within_limits(self):
        def answer(url, headers=None):
            if "symbol=S1&" in url or url.endswith("symbol=S1"):
                return {"status": "error", "code": 404, "message": "symbol not available with your plan"}
            if "/quote" in url:
                return {"close": "5"}
            return {"values": [{"datetime": TODAY.isoformat(), "close": "1"}]}

        with patch.object(marketdata_scheduler, "_request_json", side_effect=answer) as request:
            for _ in range(12):
                marketdata_scheduler.run_provider("twelve_data")
                self.clock.now += 6600
        # 11 Papiere und Bitcoin: je Lauf Stundenkurse, einmal am Tag Tageskurse, dazu Bitcoin live; das nicht unterstützte Symbol nur einmal.
        self.assertEqual(request.call_count, 12 * 12 + 12 + 12 + 1)
        states = {row["symbol"]: row["status"] for row in self.rows("twelve_data_prices.json")}
        self.assertEqual(states["S1"], "market_not_supported")
        self.assertEqual({state for symbol, state in states.items() if symbol != "S1"}, {"ok"})

    def test_alpha_vantage_skips_broken_symbol(self):
        def series(symbol, api_key, interval):
            if symbol.startswith("S0"):
                raise alpha_vantage_fetch.ProviderError("Invalid API call")
            return [{"date": TODAY.isoformat(), "close": 1.0}]

        with patch.object(alpha_vantage_fetch, "fetch_series", side_effect=series), patch.object(alpha_vantage_fetch, "fetch_actions", return_value=[]), \
                patch.object(alpha_vantage_fetch, "find_symbol", return_value={"symbol": "S0X", "region": "", "currency": ""}):
            alpha_scheduler.run_cycle()
        self.assertEqual(sum(bool(row.get("quotes")) for row in self.rows(alpha_vantage_fetch.OUTPUT.name)), 11)
        with patch.object(alpha_vantage_fetch, "fetch_series", return_value=[]) as again, patch.object(alpha_vantage_fetch, "fetch_actions", return_value=[]):
            alpha_scheduler.run_cycle()
        self.assertNotIn("S0", {call.args[0] for call in again.call_args_list if call.args[2] == "daily"}, "abgelehntes Symbol ruht")


if __name__ == "__main__":
    unittest.main()
