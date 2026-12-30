"""Automatische Aufnahme, Sicherung, Wirtschaftsdaten, Quartalstermine und Verteilung der knappen Abrufe. Ohne Netzwerk."""
from datetime import date, timedelta
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import json
import sys
import tarfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import backup_scheduler  # noqa: E402
import depot_securities  # noqa: E402
import earnings_scheduler  # noqa: E402
import economy_scheduler  # noqa: E402
import eodhd_scheduler  # noqa: E402
import key_figures_scheduler  # noqa: E402
import leeway_scheduler  # noqa: E402
import price_coverage  # noqa: E402
import server  # noqa: E402
import yahoo_added  # noqa: E402
import yahoo_daily_scheduler  # noqa: E402

TODAY = date(2026, 12, 18)
SHARE, OTHER, THIRD = "US0378331005", "DE0007164600", "DE0007236101"


class FolderCase(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        for target in (patch("builtins.print"), patch.object(yahoo_added.time, "sleep")):
            target.start()
            self.addCleanup(target.stop)

    def use(self, module, **values):
        for name, value in {"DATA_DIR": self.folder, **values}.items():
            target = patch.object(module, name, value)
            target.start()
            self.addCleanup(target.stop)

    def write(self, name, document):
        (self.folder / name).write_text(json.dumps(document), encoding="utf-8")

    def read(self, name):
        return json.loads((self.folder / name).read_text(encoding="utf-8"))


class NewSecurityTests(FolderCase):
    def setUp(self):
        super().setUp()
        self.write("katalog.json", {"securities": [{"isin": SHARE}]})
        self.use(yahoo_added, CATALOG=self.folder / "katalog.json")

    def entry(self, isin, name, ticker, today):
        return None if isin == THIRD else {"isin": isin, "name": name or "Gefunden", "symbol": "SAP.DE", "currency": "EUR", "quotes": [{"date": "2026-12-17", "close": 1}]}

    def test_isin_check_digit(self):
        self.assertTrue(all(map(depot_securities.valid_isin, (SHARE, OTHER, THIRD))))
        self.assertFalse(any(map(depot_securities.valid_isin, ("US0378331006", "BTC-EUR", "", None, "us0378331005"))))

    def test_unknown_requests_and_depot_rows_are_added_once(self):
        for isin in (SHARE, OTHER, "UNSINN"):
            depot_securities.remember_request(self.folder, isin, TODAY)
        depot_securities.remember(self.folder, [{"isin": THIRD, "name": "Dritte"}], TODAY)
        self.assertEqual(yahoo_added.run(TODAY, self.entry), {"added": 1, "failed": 0, "due": 2})
        self.assertEqual([row["isin"] for row in self.read(yahoo_added.FILE_NAME)["securities"]], [OTHER])
        self.assertEqual(yahoo_added.run(TODAY + timedelta(days=5), self.entry)["due"], 0)
        self.assertEqual(yahoo_added.run(TODAY + timedelta(days=30), self.entry)["due"], 1, "erfolglose Suche nach 30 Tagen erneut")
        self.assertEqual({row["isin"]: row["result"] for row in yahoo_added.overview(self.folder)}, {OTHER: "added", THIRD: "not_found"})

    def test_issuer_certificates_never_get_the_issuers_share(self):
        """Zertifikate des Emittenten Lang & Schwarz: Die Anbietersuche nennt dafür dessen Aktie."""
        certificate = next(f"DE000LS9XXX{digit}" for digit in range(10) if depot_securities.valid_isin(f"DE000LS9XXX{digit}"))
        depot_securities.remember_request(self.folder, certificate, TODAY)
        self.assertEqual(depot_securities.requested(self.folder), {})
        depot_securities.remember(self.folder, [{"isin": certificate, "name": "LANG & SCHWARZ AG"}], TODAY)
        self.assertEqual(yahoo_added.run(TODAY, self.entry)["due"], 0)
        self.assertEqual(yahoo_added.add_one(certificate, TODAY, self.entry), "excluded")
        document = {"securities": [{"isin": certificate, "symbol": "AKTIE.DE", "quotes": [{"date": "2026-12-17", "close": 1}]},
                                   {"isin": OTHER, "symbol": "SAP.DE", "quotes": [{"date": "2026-12-17", "close": 1}]}]}
        self.write("kurse.json", document)
        self.assertEqual(list(server.load_provider_data(self.folder / "kurse.json")), [OTHER], "gespeicherte Aktienkurse werden nicht ausgegeben")
        with patch.object(server, "DATA_FILE", self.folder / "kurse.json"):
            self.assertEqual(list(server.load_yahoo_data()), [OTHER])
        fetched = []
        with (patch.object(yahoo_daily_scheduler, "BASE_FILE", self.folder / "kurse.json"), patch.object(yahoo_daily_scheduler, "ADDED_FILE", self.folder / "x"),
              patch.object(yahoo_daily_scheduler, "BITCOIN_FILE", self.folder / "x"), patch.object(yahoo_daily_scheduler, "UPDATES_FILE", self.folder / "neu.json"),
              patch.object(yahoo_daily_scheduler, "fetch", side_effect=lambda symbol, start: fetched.append(symbol) or [])):
            yahoo_daily_scheduler.main()
        self.assertEqual(fetched, ["SAP.DE"])
        with patch.object(depot_securities, "config_section", return_value=[THIRD]):
            self.assertTrue(depot_securities.without_price(THIRD))
        self.assertFalse(depot_securities.without_price(THIRD))

    def test_yahoo_outage_is_retried_without_pause(self):
        depot_securities.remember_request(self.folder, OTHER, TODAY)
        self.assertEqual(yahoo_added.run(TODAY, lambda *a: (_ for _ in ()).throw(OSError("aus")))["failed"], 1)
        self.assertEqual(yahoo_added.run(TODAY, self.entry)["added"], 1)

    def test_single_security_is_added_immediately_and_kept_by_a_running_cycle(self):
        self.assertEqual(yahoo_added.add_one(SHARE, TODAY, self.entry), "known")
        self.assertEqual(yahoo_added.add_one(THIRD, TODAY, self.entry), "not_found")
        depot_securities.remember_request(self.folder, "US5949181045", TODAY)

        def slow(isin, name, ticker, today):     # während der Dienst sucht, nimmt der Server ein anderes Papier auf
            self.assertEqual(yahoo_added.add_one(OTHER, TODAY, self.entry), "added")
            return self.entry(isin, name, ticker, today)
        self.assertEqual(yahoo_added.run(TODAY, slow)["added"], 1)
        self.assertEqual([row["isin"] for row in self.read(yahoo_added.FILE_NAME)["securities"]], [OTHER, "US5949181045"])
        self.assertEqual(set(self.read(yahoo_added.STATE_NAME)), {OTHER, THIRD, "US5949181045"})
        self.assertEqual(yahoo_added.add_one(OTHER, TODAY, self.entry), "known")

    def test_missing_catalog_adds_nothing(self):
        self.write("katalog.json", {})
        with self.assertRaises(RuntimeError):
            yahoo_added.run(TODAY, self.entry)

    def test_current_listing_wins_over_a_dead_one(self):
        quotes = {"ALT.F": "2020-01-02", "NEU.DE": "2026-12-17", "LEER.X": None}
        found = yahoo_added.find(OTHER, "", "", TODAY, search=lambda isin, ticker: [{"symbol": symbol, "longname": "Langname"} for symbol in quotes],
                                 fetch=lambda symbol: {"currency": "EUR", "quotes": [{"date": quotes[symbol], "close": 1}] if quotes[symbol] else []})
        self.assertEqual((found["symbol"], found["name"]), ("NEU.DE", "Langname"))

    def test_search_prefers_the_known_ticker(self):
        answer = {"quotes": [{"symbol": "AAA.F", "quoteType": "EQUITY"}, {"symbol": "SAP.DE", "quoteType": "EQUITY"}, {"symbol": "SAP=X", "quoteType": "CURRENCY"}]}
        with patch.object(yahoo_added, "_get_json", return_value=answer):
            self.assertEqual([row["symbol"] for row in yahoo_added.candidates(OTHER, "SAP")], ["SAP.DE", "AAA.F"])

    def test_running_server_takes_new_securities_over(self):
        self.write("basis.json", {"securities": [{"isin": SHARE, "name": "Alt", "quotes": [{"date": "2026-12-17", "close": 5}]}]})
        self.use(server, DATA_FILE=self.folder / "basis.json", YAHOO_ADDED_FILE=self.folder / yahoo_added.FILE_NAME,
                 YAHOO_DAILY_UPDATES_FILE=self.folder / "tag.json")
        self.write("tag.json", {"securities": [{"isin": OTHER, "quotes": [{"date": "2026-12-18", "close": 2}]}]})
        with patch.dict("os.environ", {"PORTMAN_SECURITY_CATALOG": "x"}):
            store = server.DataStore()
            self.assertEqual(set(store.get()["yahoo"]) & {SHARE, OTHER}, {SHARE})
            self.write(yahoo_added.FILE_NAME, {"securities": [{"isin": OTHER, "name": "Neu", "symbol": "N", "quotes": [{"date": "2026-12-17", "close": 1}]},
                                                              {"isin": SHARE, "name": "Falsch", "quotes": []}]})
            yahoo = store.get()["yahoo"]
        self.assertEqual([row["date"] for row in yahoo[OTHER]["quotes"]], ["2026-12-17", "2026-12-18"])
        self.assertEqual(yahoo[SHARE]["name"], "Alt", "vorhandene Reihe bleibt")
        catalog = {row["isin"]: row for row in self.read("fetcher_security_catalog.json")["securities"]}
        self.assertEqual((OTHER in catalog, "quotes" in catalog[OTHER]), (True, False))


class BackupTests(FolderCase):
    def setUp(self):
        super().setUp()
        self.use(backup_scheduler)
        self.write("yahoo_initial_prices.json", {"securities": list(range(5000))})
        (self.folder / "etf_holdings").mkdir()

    def test_archive_contains_the_data_and_old_ones_expire(self):
        for back in range(60, -1, -1):
            backup_scheduler.run(TODAY - timedelta(days=back))
        rows = backup_scheduler.archives(self.folder)
        self.assertEqual([row["day"] for row in rows[:7]], [(TODAY - timedelta(days=back)).isoformat() for back in range(7)])
        self.assertEqual(len(rows), 9, "sieben Tage und zwei weitere Wochen")
        with tarfile.open(self.folder / backup_scheduler.FOLDER / rows[0]["name"]) as archive:
            self.assertEqual(json.load(archive.extractfile("yahoo_initial_prices.json")), self.read("yahoo_initial_prices.json"))

    def test_broken_file_stops_and_keeps_everything(self):
        backup_scheduler.run(TODAY)
        (self.folder / "tiingo_prices.json").write_text('{"securities": [', encoding="utf-8")
        with self.assertRaises(RuntimeError):
            backup_scheduler.run(TODAY + timedelta(days=1))
        self.assertEqual([row["day"] for row in backup_scheduler.archives(self.folder)], [TODAY.isoformat()])

    def test_shrunk_data_never_expires_older_archives(self):
        for back in range(20, 0, -1):
            backup_scheduler.run(TODAY - timedelta(days=back))
        before = len(backup_scheduler.archives(self.folder))
        self.write("yahoo_initial_prices.json", {})
        self.assertIn("kleiner", backup_scheduler.run(TODAY))
        self.assertEqual(len(backup_scheduler.archives(self.folder)), before + 1)


class CalendarTests(FolderCase):
    def test_failed_series_keeps_old_values(self):
        self.use(economy_scheduler)
        with patch.object(economy_scheduler, "fetch", return_value=[{"date": "2026-11", "value": 2.7}]):
            self.assertEqual(economy_scheduler.run(), 5)
        with patch.object(economy_scheduler, "fetch", side_effect=OSError("aus")), self.assertRaises(SystemExit):
            economy_scheduler.run()
        row = economy_scheduler.load(self.folder)["series"]["inflation_de"]
        self.assertEqual((row["data"], bool(row["error"])), ([{"date": "2026-11", "value": 2.7}], True))

    def test_earnings_from_both_sources(self):
        self.write("katalog.json", {"securities": [{"isin": SHARE, "name": "US", "symbol": "AAPL"}, {"isin": OTHER, "name": "DE", "symbol": "SAP.DE"},
                                                   {"isin": THIRD, "name": "Fonds", "symbol": "F.DE"}]})
        self.write("factsheet_summary.json", {"data": [{"isin": THIRD}]})
        self.write("leeway_prices.json", {"securities": [{"isin": isin, "symbol": symbol} for isin, symbol in ((SHARE, "AAPL.US"), (OTHER, "SAP.XETRA"), (THIRD, "F.XETRA"))]})
        self.use(earnings_scheduler, CATALOG=self.folder / "katalog.json")
        answer = {"earnings": [{"code": "SAP.XETRA", "report_date": "2027-04-20"}, {"code": "SAP.XETRA", "report_date": "2027-01-28", "date": "2026-12-31"},
                               {"code": "SAP.XETRA", "report_date": "2026-10-20"}]}
        with patch.dict("os.environ", {"ALPHA_VANTAGE_API_KEY": "a", "LEEWAY_API_KEY": "b"}), \
                patch.object(earnings_scheduler, "fetch_alpha", return_value={"AAPL": {"date": "2027-01-29", "period": "2026-12-31", "source": "Alpha Vantage"}}) as alpha, \
                patch.object(leeway_scheduler, "get_json", return_value=answer) as leeway:
            earnings_scheduler.run(TODAY)
            earnings_scheduler.run(TODAY + timedelta(days=1))
        self.assertEqual((alpha.call_count, leeway.call_count), (1, 1))
        self.assertEqual((leeway.call_args.args[2]["symbols"], leeway.call_args.args[3]), ("SAP.XETRA", 1))
        self.assertEqual([(row["isin"], row["date"]) for row in earnings_scheduler.load(self.folder, TODAY)["data"]], [(OTHER, "2027-01-28"), (SHARE, "2027-01-29")])
        self.assertEqual(earnings_scheduler.load(self.folder, date(2027, 1, 29))["count"], 1)


class DistributionTests(FolderCase):
    def test_scarce_sources_leave_covered_securities_out(self):
        for name in ("tiingo", "sifting"):
            self.write(f"{name}_prices.json", {"securities": [{"isin": SHARE, "quotes": [{"date": "2026-12-17"}]}, {"isin": OTHER, "quotes": [{"date": "2026-10-01"}]}]})
        covered = price_coverage.widely_covered(self.folder, TODAY)
        self.assertEqual(covered, {SHARE})
        week = (TODAY - timedelta(days=7)).isoformat()
        results = {isin: {"checked_through": {"eod": week}} for isin in (SHARE, OTHER)}
        due = eodhd_scheduler.due_tasks([{"isin": SHARE}, {"isin": OTHER}], results, ("eod",), TODAY, covered)
        self.assertEqual([security["isin"] for security, _step in due], [OTHER])
        item = {"checked_through": {"quotes": week}}
        self.assertEqual((leeway_scheduler._due(item, "quotes", TODAY, True), leeway_scheduler._due(item, "quotes", TODAY, False)), (False, True))

    def test_key_figures_read_prices_from_the_price_files(self):
        self.write("katalog.json", {"securities": [{"isin": SHARE, "symbol": "AAPL"}]})
        self.write("a.json", {"securities": [{"isin": SHARE, "quotes": [{"date": "2026-12-16", "close": 4, "adjusted_close": 3}]}]})
        self.write("b.json", {"securities": [{"isin": SHARE, "quotes": [{"date": "2026-12-17", "close": 5}]}]})
        self.use(key_figures_scheduler, CATALOG=self.folder / "katalog.json", PRICES=(self.folder / "a.json", self.folder / "b.json", self.folder / "fehlt.json"))
        self.assertEqual(key_figures_scheduler.load_quotes(TODAY)[1], {SHARE: {"2026-12-16": 3, "2026-12-17": 5}})


class PageTests(FolderCase):
    def setUp(self):
        super().setUp()
        self.use(server, _QUALITY=(0.0, None))
        store = SimpleNamespace(get=lambda: {"yahoo": {}}, ecb=[], divvydiary=[], eodhd_news=[])
        http = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(store))
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        self.port = http.server_address[1]

    def get(self, path):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read()

    def test_new_addresses_answer_without_any_data(self):
        for path in ("quality", "maintenance", "economy", "earnings"):
            self.assertEqual(self.get(f"/api/v1/{path}")[0], 200, path)
        with patch.dict("os.environ", {"FINNHUB_API_KEY": "geheim-123"}, clear=False), patch.dict("os.environ", {"MARKETSTACK_API_KEY": ""}):
            body = self.get("/api/v1/status")[1]
        self.assertNotIn(b"geheim-123", body)
        providers = json.loads(body)["providers"]
        self.assertEqual((providers["finnhub"]["configured"], providers["marketstack"]["configured"], providers["ecb"]["configured"]), (True, False, True))

    def post(self, path, body):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("POST", path, body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def test_security_can_be_added_by_request(self):
        path = "/api/v1/securities/add"
        with patch.object(yahoo_added, "add_one", return_value="added") as add:
            for body in ('{"isin": "US0378331006"}', "[]", "kaputt"):
                self.assertEqual(self.post(path, body)[0], 400, body)
            add.assert_not_called()
            self.assertEqual((self.post(path, json.dumps({"isin": OTHER.lower()}))[1]["result"], add.call_args.args), ("added", (OTHER,)))
        with patch.object(yahoo_added, "add_one", side_effect=OSError("Yahoo aus")), self.assertLogs("portman", "WARNING"):
            self.assertEqual(self.post(path, json.dumps({"isin": OTHER}))[0], 502)
        self.assertIn(OTHER, depot_securities.requested(self.folder), "für den nächsten Lauf vorgemerkt")

    def test_fund_positions_can_be_requested(self):
        path, body = "/api/v1/holdings/add", json.dumps({"isin": OTHER})
        with patch.object(server.holdings_scheduler, "add_one", return_value={"result": "added", "positions": 40, "as_of": "2026-12-01"}):
            self.assertEqual((self.post(path, body)[1]["fund"], self.post(path, "{}")[0]), (True, 400))
        with patch.object(server.holdings_scheduler, "add_one", return_value={"result": "not_found", "positions": 0, "as_of": None}):
            self.assertFalse(self.post(path, body)[1]["fund"])
        with patch.object(server.holdings_scheduler, "add_one", side_effect=OSError("aus")), self.assertLogs("portman", "WARNING"):
            self.assertEqual(self.post(path, body)[0], 502)

    def test_failing_comparison_never_breaks_the_status(self):
        with patch.object(server.price_check, "check", side_effect=ValueError("kaputt")), self.assertLogs("portman", "ERROR"):
            status, body = self.get("/api/v1/status")
        self.assertEqual((status, json.loads(body)["price_issues"]), (200, None))

    def test_backup_download_stays_inside_the_folder(self):
        folder = self.folder / backup_scheduler.FOLDER
        folder.mkdir()
        (folder / "kurse-2026-12-18.tar.gz").write_bytes(b"archiv")
        self.assertEqual(self.get("/api/v1/backups/kurse-2026-12-18.tar.gz"), (200, b"archiv"))
        for name in ("kurse-2026-12-17.tar.gz", "../api_budget.json", "%2e%2e/api_budget.json"):
            self.assertEqual(self.get(f"/api/v1/backups/{name}")[0], 404)

    def test_unknown_isin_is_noted_for_adding(self):
        for path in (f"/api/v1/prices?isin={OTHER}", f"/api/prices?isin={THIRD}", "/api/v1/prices?isin=BTC-EUR"):
            self.assertEqual(self.get(path)[0], 404)
        self.assertEqual(set(depot_securities.requested(self.folder)), {OTHER, THIRD})


if __name__ == "__main__":
    unittest.main()
