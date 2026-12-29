"""Abrufschleifen überstehen Fehler, und der Datenserver behält keinen Depotbestand."""
import json
import sys
import threading
import time
import unittest
import urllib.error
from datetime import date
from http.client import HTTPConnection, IncompleteRead
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import depot_securities
import holdings_scheduler
import market_cap_scheduler
import server
import yahoo_live_quotes

FUND, SHARE = "IE000TEST001", "US0000000001"
DEPOT = [{"isin": FUND, "name": "Test-ETF", "quantity": "10", "price": "6", "is_fund": True},
         {"isin": SHARE, "name": "Firma", "quantity": "4", "price": "10"}]


class Stop(BaseException):
    pass


class LoopTests(unittest.TestCase):
    def test_background_service_continues_after_unexpected_error(self):
        steps = iter([RuntimeError("kaputt"), 5.0, Stop()])
        waits = []

        def step():
            value = next(steps)
            if isinstance(value, BaseException):
                raise value
            return value

        with patch.object(server.time, "sleep", waits.append), patch.object(server, "status"), patch.object(server.LOG, "exception"):
            with self.assertRaises(Stop):
                server.run_forever("Test", step)
        self.assertEqual(waits, [server.RETRY_SECONDS, 5.0])

    def test_hanging_fetch_is_stopped(self):
        lines = []
        started = time.monotonic()
        code, timed_out = server.run_fetch_process(
            [sys.executable, "-u", "-c", "import time; print('da'); time.sleep(60)"], lines.append, timeout=3)
        self.assertTrue(timed_out)
        self.assertNotEqual(code, 0)
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(lines, ["da"])

    def test_finished_fetch_reports_output_and_code(self):
        lines = []
        self.assertEqual(server.run_fetch_process([sys.executable, "-c", "print('ok'); raise SystemExit(3)"], lines.append), (3, False))
        self.assertEqual(lines, ["ok"])

    def _step(self, start, *args):
        with patch.object(server.threading, "Thread") as thread:
            start(*args)
        return thread.call_args.kwargs["args"][1]

    def test_hourly_run_releases_the_lock_after_any_error(self):
        for store in (SimpleNamespace(get=lambda: {"yahoo": {}}), SimpleNamespace(get=lambda: 1 / 0)):
            step = self._step(server.start_hourly_quotes_scheduler, store)
            with patch.object(server, "refresh_yahoo_live_quotes", side_effect=RuntimeError("kaputt")), patch.object(server.LOG, "exception"):
                self.assertEqual(step(), 3600)
            self.assertFalse(server._YAHOO_LIVE_LOCK.locked())
            self.assertFalse(server._HOURLY_RUN["running"])

    def test_one_broken_provider_does_not_stop_the_others(self):
        seen = []

        def run(command, on_line, timeout=None):
            seen.append(Path(command[1]).name)
            if len(seen) == 1:
                raise RuntimeError("kaputt")
            on_line("Abruf beendet: 1")
            return 0, False

        with TemporaryDirectory() as folder, patch.object(server, "FETCH_RUNS_FILE", Path(folder) / "runs.json"), \
                patch.object(server, "DATA_DIR", Path(folder)), patch.object(server, "run_fetch_process", run), \
                patch.object(server, "status"), patch.object(server, "send_gotify"), patch.dict(server.os.environ, {}, clear=True):
            delay = self._step(server.start_fetcher, 24.0)()
        self.assertEqual(seen[0], "fonds_nav_scheduler.py")
        self.assertIn("market_cap_scheduler.py", seen)
        self.assertGreater(delay, 3000)

    def test_morning_run_retries_after_timeout(self):
        class Noon(server.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 25, 12, 0, tzinfo=tz)

        with TemporaryDirectory() as folder, patch.object(server, "PREVIOUS_CLOSE_STATE_FILE", Path(folder) / "state.json"), \
                patch.object(server, "datetime", Noon), patch.object(server, "status"), \
                patch.object(server.subprocess, "run", side_effect=server.subprocess.TimeoutExpired("x", 1)):
            self.assertEqual(self._step(server.start_previous_close_scheduler)(), server.RETRY_SECONDS)

    def test_broken_answer_for_one_symbol_keeps_the_run(self):
        with TemporaryDirectory() as folder, patch.object(yahoo_live_quotes, "get_json", side_effect=IncompleteRead(b"")), \
                patch.object(yahoo_live_quotes.time, "sleep"):
            result = yahoo_live_quotes.refresh({SHARE: {"symbol": "X", "currency": "EUR"}}, Path(folder) / "live.json")
        self.assertEqual(len(result["errors"]), 1)


class HoldingsIndexTests(unittest.TestCase):
    def test_requested_fund_is_loaded_once_and_renewed(self):
        fund, share = "IE000OEF25S1", "US0378331005"
        header = {"content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
        day, calls = ["2026-11-10"], []

        def fetch(url, **_more):
            calls.append(url)
            if share in url:
                raise urllib.error.HTTPError(url, 404, "nichts", {}, None)
            return b"PK" + day[0].encode(), {**header, "content-disposition": f'attachment; filename="{fund}-posizioni-{day[0]}.xlsx"'}
        with TemporaryDirectory() as folder:
            data = Path(folder)
            (data / "etf_holdings.json").write_text(json.dumps({"as_of": None, "data": {"ALT": {"isin": "ALT", "snapshots": []}}}), encoding="utf-8")
            with patch.object(holdings_scheduler, "HOLDINGS_DIR", data / "etf_holdings"), patch.object(holdings_scheduler, "INDEX_FILE", data / "etf_holdings.json"), \
                    patch.object(holdings_scheduler, "ADDED_FILE", data / "added.json"), patch.object(holdings_scheduler, "KNOWN_ETF_ISINS", set()), \
                    patch.object(holdings_scheduler, "fetch", fetch), patch.dict(holdings_scheduler.ISSUERS, clear=True), patch.object(holdings_scheduler, "ishares_ids", return_value={}), patch.object(holdings_scheduler, "xlsx_to_rows", return_value=(["Name"], [["Name"], ["A"], ["B"]])), \
                    patch.object(holdings_scheduler.time, "sleep"):
                self.assertEqual(holdings_scheduler.add_one(fund, "Beispiel"), {"result": "added", "positions": 2, "as_of": "2026-11-10"})
                self.assertEqual(holdings_scheduler.add_one(fund)["result"], "known")
                self.assertEqual([holdings_scheduler.add_one(share)["result"] for _ in range(2)], ["not_found"] * 2)
                self.assertEqual(len(calls), 2, "bekannte und vergebliche Anfragen gehen nicht erneut ins Internet")
                day[0] = "2026-12-10"
                self.assertEqual(holdings_scheduler.run_once(), {"updated": 1, "already_current": 0, "failed": 0})
            index = json.loads((data / "etf_holdings.json").read_text(encoding="utf-8"))["data"]
        self.assertEqual(set(index), {"ALT", fund})
        self.assertEqual((index[fund]["name"], [row["as_of"] for row in index[fund]["snapshots"]]), ("Beispiel", ["2026-11-10", "2026-12-10"]))

    def test_lost_index_is_rebuilt_from_existing_files(self):
        payload = {"componentsByNameMap": {"holdings": {"containersByNameMap": {"all": {"dataPointsByNameMap": {
            "asOfDate": {"value": 20261201}, "issueName": {"value": ["Firma"]}, "holdingPercent": {"value": [100]}}}}}}}
        with TemporaryDirectory() as folder:
            data = Path(folder)
            with patch.object(holdings_scheduler, "HOLDINGS_DIR", data / "etf_holdings"), patch.object(holdings_scheduler, "INDEX_FILE", data / "etf_holdings.json"), \
                    patch.object(holdings_scheduler, "ADDED_FILE", data / "added.json"), patch.object(holdings_scheduler, "KNOWN_ETF_ISINS", {FUND}), patch.object(holdings_scheduler, "ISHARES_PRODUCT_IDS", {FUND: "1"}), \
                    patch.object(holdings_scheduler, "fetch", return_value=(json.dumps(payload).encode(), {})), patch.object(holdings_scheduler.time, "sleep"):
                self.assertEqual(holdings_scheduler.run_once()["updated"], 1)
                self.assertEqual(holdings_scheduler.run_once()["already_current"], 1)
                (data / "etf_holdings.json").write_text('{"data": {', encoding="utf-8")
                holdings_scheduler.run_once()
                holdings_scheduler.run_once()
            index = json.loads((data / "etf_holdings.json").read_text(encoding="utf-8"))
            self.assertEqual([row["as_of"] for row in index["data"][FUND]["snapshots"]], ["2026-12-01"])
            self.assertEqual(list(data.glob("*.part")), [])


class PriceTests(unittest.TestCase):
    def test_daily_chart_uses_the_same_unit_correction_as_the_api(self):
        item = {"isin": SHARE, "name": "Firma", "quotes": [{"date": "2013-12-30", "close": 1.0}, {"date": "2014-01-02", "close": 101.0}]}
        with TemporaryDirectory() as folder, patch.object(server, "DATA_DIR", Path(folder)), \
                patch.object(server, "YAHOO_PRICE_UNIT_FIXES", {SHARE: ("2014-01-01", 100)}):
            http = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(SimpleNamespace(get=lambda: {"yahoo": {SHARE: item}})))
            threading.Thread(target=http.serve_forever, daemon=True).start()
            try:
                closes = {}
                for path in ("/api/prices", "/api/v1/prices"):
                    connection = HTTPConnection("127.0.0.1", http.server_address[1], timeout=10)
                    connection.request("GET", f"{path}?isin={SHARE}&provider=yahoo")
                    payload = json.loads(connection.getresponse().read())
                    connection.close()
                    rows = payload.get("quotes") or payload.get("data")
                    closes[path] = [row[1] if isinstance(row, list) else row["close"] for row in rows]
            finally:
                http.shutdown()
                http.server_close()
        self.assertEqual(closes, {"/api/prices": [100.0, 101.0], "/api/v1/prices": [100.0, 101.0]})


    def test_status_names_the_latest_quote_day_per_provider(self):
        store = SimpleNamespace(get=lambda: {"yahoo": {SHARE: {"quotes": [{"date": "2026-12-23"}, {"date": "2026-12-22"}]},
                                                       FUND: {"quotes": [{"date": "2026-12-18"}]}}, "tiingo": {SHARE: {}}},
                                ecb=[{"date": "2026-12-21"}, {"date": "2026-12-22"}], divvydiary=[], eodhd_news=[])
        http = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(store))
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        connection = HTTPConnection("127.0.0.1", http.server_address[1], timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/v1/status")
        providers = json.loads(connection.getresponse().read())["providers"]
        self.assertEqual({name: providers[name]["latest_date"] for name in ("yahoo", "ecb", "tiingo", "fmp")},
                         {"yahoo": "2026-12-23", "ecb": "2026-12-22", "tiingo": None, "fmp": None})


class DepotTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        (self.data / "etf_holdings.json").write_text(json.dumps({"data": {FUND: {"name": "Test-ETF", "snapshots": [
            {"as_of": "2026-12-01", "format": "csv", "filename": "a.csv"}]}}}), encoding="utf-8")
        (self.data / "factsheet_summary.json").write_text('{"data": []}', encoding="utf-8")
        held = [{"isin": SHARE, "name": "Firma", "weight": "50"}, {"isin": "US0000000002", "name": "Andere", "weight": "50"}]
        for patcher in (patch.object(server, "DATA_DIR", self.data), patch.object(server, "DEPOTSTAND_FILE", self.data / "depotstand.json"),
                        patch.object(server, "_read_holdings_file", lambda isin, snapshot: ([], held)),
                        patch.object(server, "_holding_weight", lambda row: float(row["weight"]))):
            patcher.start()
            self.addCleanup(patcher.stop)
        http = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(SimpleNamespace(get=dict)))
        self.port = http.server_address[1]
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

    def call(self, path, payload=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("POST" if payload is not None else "GET", "/api/v1" + path, json.dumps(payload) if payload is not None else None)
        answer = connection.getresponse()
        return answer.status, json.loads(answer.read())

    def test_depot_is_weighted_but_amounts_are_not_stored(self):
        code, result = self.call("/holdings/combined", {"rows": DEPOT, "allocation": [f"{FUND}:60"], "limit": 1, "offset": 0})
        self.assertEqual(code, 200, result)
        self.assertEqual((result["total"], result["count"], result["direct_position_count"]), (2, 1, 1))
        self.assertEqual(result["rows"][0]["isin"], SHARE)
        self.assertAlmostEqual(result["rows"][0]["total_weight_pct"], 70)  # 60 % × 50 % + 40 % direkt
        self.assertFalse((self.data / "depotstand.json").exists())
        stored = json.loads((self.data / "depot_securities.json").read_text(encoding="utf-8"))["securities"]
        self.assertEqual({key for row in stored.values() for key in row}, {"isin", "ticker", "name", "is_fund", "last_seen"})
        self.assertEqual({row["isin"] for row in self.call("/depotstand")[1]["rows"]}, {FUND, SHARE})

    def test_old_ways_to_store_or_read_the_depot_are_closed(self):
        self.assertEqual(self.call("/depotstand", {"rows": DEPOT})[0], 410)
        self.assertEqual(self.call("/holdings/combined?portfolio=1")[0], 410)
        self.assertEqual(self.call("/unbekannt", {"rows": DEPOT})[0], 404)
        self.assertEqual(list(self.data.glob("depot*")), [])

    def test_list_without_depot_and_invalid_requests(self):
        code, result = self.call("/holdings/combined")
        self.assertEqual((code, result["allocation_basis"], result["total"]), (200, "equal_weight", 2))
        self.assertTrue(self.call("/holdings")[1]["depot_in_request"])
        for payload in ({}, [], {"rows": []}, {"rows": DEPOT, "allocation": "x"}, {"rows": DEPOT, "allocation": ["ohne"]}, {"rows": DEPOT, "as_of": "x"}):
            self.assertEqual(self.call("/holdings/combined", payload)[0], 400, payload)

    def test_country_comes_from_another_issuer_before_dws(self):
        funds = {isin: {"snapshots": [{"as_of": "2026-12-01", "format": "csv", "filename": "a.csv", "provider": provider}]}
                 for isin, provider in (("A", "DWS / Xtrackers"), ("B", "Invesco"), ("C", "Amundi"))}
        (self.data / "etf_holdings.json").write_text(json.dumps({"data": funds}), encoding="utf-8")
        held = {"A": {"Country": "Netherlands", "Sector": "Industrials"}, "B": {}, "C": {"Country": "France"}}
        with patch.object(server, "_read_holdings_file", lambda isin, _snapshot: ([], [{"isin": SHARE, "name": "Firma", "weight": "100", **held[isin]}])):
            row = self.call("/holdings/combined")[1]["rows"][0]
        self.assertEqual((row["country"], row["sector"], row["fund_count"]), ("France", "Industrials", 3))

    def test_check_normalizes_without_storing(self):
        code, result = self.call("/depotstand/pruefen", {"rows": [{"ISIN": SHARE, "Stückzahl": "1.000,5", "Kurs": "2"}]})
        self.assertEqual((code, result["rows"][0]["market_value"]), (200, 2001.0))
        self.assertEqual(self.call("/depotstand/pruefen", {"rows": result["rows"]})[1]["rows"], result["rows"])
        self.assertEqual(list(self.data.glob("depot*")), [])

    def test_old_file_is_reduced_to_the_security_list(self):
        rows = server._normalize_depotstand(DEPOT)
        (self.data / "depotstand.json").write_text(json.dumps({"rows": rows}), encoding="utf-8")
        server.migrate_depotstand()
        self.assertFalse((self.data / "depotstand.json").exists())
        self.assertNotIn("quantity", (self.data / "depot_securities.json").read_text(encoding="utf-8"))
        with patch.object(market_cap_scheduler, "_first", lambda *args: None):
            (self.data / "etf_holdings").mkdir()
            self.assertEqual(set(market_cap_scheduler.universe(self.data)), {SHARE})

    def test_list_merges_depots_and_forgets_old_entries(self):
        depot_securities.remember(self.data, [{"isin": "A", "name": "a"}], date(2026, 1, 1))
        depot_securities.remember(self.data, [{"isin": "B", "name": "b"}], date(2026, 3, 1))
        self.assertEqual([row["isin"] for row in depot_securities.load(self.data)], ["A", "B"])
        depot_securities.remember(self.data, [{"isin": "B", "name": "b"}], date(2026, 4, 10))
        self.assertEqual([row["isin"] for row in depot_securities.load(self.data)], ["B"])

    def test_collect_scripts_use_the_list_with_equal_weights(self):
        depot_securities.remember(self.data, server._normalize_depotstand(DEPOT))
        base = f"http://127.0.0.1:{self.port}/api/v1"
        rows = depot_securities.combined_rows(base, self.call("/holdings")[1])
        self.assertAlmostEqual(rows[0]["total_weight_pct"], 75)


if __name__ == "__main__":
    unittest.main()
