"""V10-461: Watchlist mit Kursen aus dem lokalen Kurscache und Schalter in der Analyse."""
import re
import unittest
from io import BytesIO
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from portman_v10.application.contracts import ApplicationError, PortfolioWeighting, WeightDimension, WeightGroup
from portman_v10.application.portfolio_health import position_correlation
from portman_v10.application.watchlist import PlannedPosition, PlannedSecurity, WatchItem, plan_weighting, watch_row
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.backup import SETTINGS_FILES
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.market_cache import MarketDataCache
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.infrastructure.watchlist import WATCHLIST_NAME, load_watchlist, request_positions, request_security, save_item
from portman_v10.web.server import create_app

ISIN, OTHER = "US0378331005", "DE000BASF111"
TODAY = date.today()


def pages(self, endpoint, params):
    """Kursserver-Ersatz: vier Jahre Tageskurse in EUR, zuletzt 110 EUR nach 100 EUR vor einem Jahr."""
    if params["isin"] != ISIN:
        raise ValueError("unbekannt")
    first, last = date.fromisoformat(params["from"]), date.fromisoformat(params["to"])
    rows, day = [], max(first, last - timedelta(days=1460))
    while day <= last:
        value = "110" if day > last - timedelta(days=30) else "100"
        rows.append({"date": day.isoformat(), "close": value, "adjusted_close": value})
        day += timedelta(days=1)
    return {"currency": "EUR"}, rows


class WatchlistTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        store = SQLiteStore(self.folder / "v10.sqlite")
        store.migrate()
        self.workflow = ImportWorkflow(store, self.folder)
        self.addCleanup(self.workflow.close)
        fake = patch.object(MarketDataCache, "_pages", pages)
        fake.start()
        self.addCleanup(fake.stop)
        environment = patch.dict("os.environ", {"PORTMAN_V10_DATASERVER_URL": ""})
        environment.start()
        self.addCleanup(environment.stop)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def get(self, url):
        response = self.client.get(url, base_url="http://127.0.0.1:8765")
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True))

    def post(self, url, **data):
        token = re.search(r'name="_csrf_token" value="([^"]+)"', self.get("/neu/analyse?tab=watchlist")).group(1)
        response = self.client.post(url, data={"_csrf_token": token, **data}, base_url="http://127.0.0.1:8765",
                                    headers={"Origin": "http://127.0.0.1:8765"})
        self.assertEqual(response.status_code, 303)
        return self.get(response.headers["Location"])

    def test_price_and_development(self):
        item, loaded = self.workflow.save_watch_item(WatchItem(ISIN, "Beispiel", TODAY, R(2)))
        self.assertTrue(loaded)
        row = self.workflow.get_watchlist(TODAY)[0]
        self.assertEqual((row.price, row.value), (R(110), R(220)))
        self.assertEqual(row.developments[12].ratio, R(1, 10))
        self.assertIsNone(row.developments[120].ratio, "ohne Kurs von damals unbekannt, nicht null")

    def test_price_and_adjusted_value_stand_below_each_other(self):
        closes = [(date(2025, 12, 1), Decimal(100)), (date(2026, 12, 1), Decimal(110))]
        paid = watch_row(WatchItem(ISIN, "x", TODAY), date(2026, 12, 1), closes, [(closes[0][0], Decimal(88)), closes[1]])
        self.assertEqual((paid.price_only[12].ratio, paid.developments[12].ratio, paid.distributing), (R(1, 10), R(1, 4), True))
        late = watch_row(WatchItem(ISIN, "x", TODAY), date(2026, 12, 2), [*closes, (date(2026, 12, 2), Decimal(121))], closes)
        self.assertEqual((late.price, late.price_only[12].ratio, late.developments[12].ratio, late.distributing), (R(121), R(1, 10), R(1, 10), False),
                         "ohne bereinigten Kurs zum letzten Tag enden beide Werte am Tag davor")
        self.workflow.save_watch_item(WatchItem(ISIN, "Beispiel", TODAY))
        with patch("portman_v10.infrastructure.watchlist.watch_row", side_effect=lambda item, *_rest: replace(paid, item=item)):
            html = re.sub(r"<[^>]+>", "", self.get("/neu/analyse?tab=watchlist"))
        self.assertIn("ausschüttend", html)
        self.assertRegex(html, r"\+10,0\s%inkl\. \+25,0\s%")

    def test_storage_keeps_entry_date_and_rejects_bad_values(self):
        save_item(self.folder, WatchItem(ISIN, "Alt", date(2026, 1, 2), R(1, 3)))
        save_item(self.folder, WatchItem(ISIN, "Neu", date(2026, 5, 5), R(1, 3)))
        self.assertEqual(load_watchlist(self.folder), (WatchItem(ISIN, "Neu", date(2026, 1, 2), R(1, 3)),))
        for bad in (WatchItem("US0378331006", "x", TODAY), WatchItem(ISIN, " ", TODAY), WatchItem(ISIN, "x", TODAY, R(0))):
            with self.assertRaises(ApplicationError):
                save_item(self.folder, bad)
        (self.folder / WATCHLIST_NAME).write_text("{", encoding="utf-8")
        with self.assertRaises(ApplicationError):
            save_item(self.folder, WatchItem(OTHER, "x", TODAY))
        self.assertEqual((self.folder / WATCHLIST_NAME).read_text(encoding="utf-8"), "{", "unlesbare Datei bleibt liegen")
        self.assertIn(WATCHLIST_NAME, SETTINGS_FILES)

    def test_file_with_a_former_target_price_stays_readable(self):
        (self.folder / WATCHLIST_NAME).write_text('{"wertpapiere": [{"isin": "%s", "name": "Alt", "seit": "2026-12-01", "wunschkurs": "100/1"}]}' % ISIN, encoding="utf-8")
        self.assertEqual(load_watchlist(self.folder), (WatchItem(ISIN, "Alt", date(2026, 12, 1)),))

    def test_page_adds_edits_and_removes(self):
        self.assertIn("Noch kein Wertpapier", self.get("/neu/analyse?tab=watchlist"))
        html = self.post("/neu/analyse/watchlist", isin="us03 7833 1005", name="Beispiel")
        self.assertIn("Beispiel gespeichert.", html)
        self.assertNotIn("keine Kurse gefunden", html)
        self.assertNotIn("Wunschkurs", html)
        self.assertIn("keine Kurse gefunden", self.post("/neu/analyse/watchlist", isin=OTHER))
        self.assertEqual({item.name for item in load_watchlist(self.folder)}, {"Beispiel", OTHER})
        self.assertIn("ungültig", self.post("/neu/analyse/watchlist", isin="US0378331006"))
        self.assertIn("Von der Watchlist entfernt.", self.post("/neu/analyse/watchlist/entfernen", isin=ISIN))
        self.assertEqual([item.isin for item in load_watchlist(self.folder)], [OTHER])

    def test_switch_is_off_by_default_and_remembered(self):
        self.workflow.save_watch_item(WatchItem(ISIN, "Beispiel", TODAY))
        self.assertNotIn('id="an-watchlist"', self.get("/neu/analyse?tab=wertpapiere"))
        self.assertIn('id="an-watchlist"', self.get("/neu/analyse?tab=wertpapiere&watch=1"))
        self.assertIn('id="an-watchlist"', self.get("/neu/analyse?tab=wertpapiere"))
        self.assertNotIn("Ändern</summary>", self.get("/neu/analyse?tab=wertpapiere"))
        self.assertNotIn('id="an-watch-switch"', self.get("/neu/analyse?tab=trades"))
        self.assertNotIn('id="an-watchlist"', self.get("/neu/analyse?tab=wertpapiere&watch=0"))
        self.assertNotIn('id="an-watchlist"', self.get("/neu/analyse?tab=wertpapiere"))

    def test_correlation_adds_watchlist_without_weight(self):
        self.workflow.save_watch_item(WatchItem(ISIN, "Beispiel", TODAY))
        self.assertEqual(self.workflow.get_position_correlation(TODAY).keys, ())
        report = self.workflow.get_position_correlation(TODAY, watchlist=True)
        self.assertEqual((report.keys, report.weights, report.covered), (("watch:" + ISIN,), (R(0),), R(0)))
        wave = {TODAY - timedelta(days=(TODAY.weekday() - 4) % 7, weeks=index): 100.0 + index % 3 for index in range(150)}
        full = position_correlation({"a": wave, "watch:" + ISIN: wave}, {"a": R(1), "watch:" + ISIN: R(0)}, TODAY)
        with patch.object(ImportWorkflow, "get_position_correlation", return_value=full):
            html = self.get("/neu/analyse?tab=korrelation&watch=1")
        self.assertIn("Beispiel (Watchlist)", html)

    def test_planned_quantities_change_the_weighting_only(self):
        """Bestand 300 € Aktie A und 100 € ETF B; gedacht: 100 € mehr A und 500 € neues Papier."""
        def dimension(key, *groups):
            total = sum((amount for _key, amount in groups), R(0))
            return WeightDimension(key, total, tuple(WeightGroup(name, amount, amount / total, 1, 0) for name, amount in groups), None, 0, 0, ())
        weighting = PortfolioWeighting(TODAY, "EUR", 1, (
            dimension("asset", ("a", R(300)), ("b", R(100))), dimension("klasse", ("stock", R(300)), ("ETF", R(100))),
            dimension("depot", ("d", R(400))), dimension("waehrung", ("EUR", R(400)))), 2)
        masters = {"a": PlannedSecurity("a", "A", OTHER, "stock"), "b": PlannedSecurity("b", "B", "IE00B4L5Y983", "ETF")}
        closes = [(TODAY, Decimal(50))]
        rows = (watch_row(WatchItem(OTHER, "A", TODAY, quantity=R(2)), TODAY, closes, closes, "EUR"),
                watch_row(WatchItem(ISIN, "Neu", TODAY, quantity=R(10), kind="ETF"), TODAY, closes, closes, "USD"),
                watch_row(WatchItem("US5949181045", "Ohne Kurs", TODAY, quantity=R(1)), TODAY, [], []),
                watch_row(WatchItem("US1912161007", "Nur beobachtet", TODAY), TODAY, closes, closes))
        plan = plan_weighting(weighting, masters, rows, 2)
        groups = {item.key: {group.key: (group.amount, group.ratio) for group in item.groups} for item in plan.weighting.dimensions}
        self.assertEqual(groups["asset"], {"a": (R(400), R(2, 5)), "watch:" + ISIN: (R(500), R(1, 2)), "b": (R(100), R(1, 10))})
        self.assertEqual(groups["klasse"], {"stock": (R(400), R(2, 5)), "ETF": (R(600), R(3, 5))})
        self.assertEqual((groups["depot"]["watch"][0], groups["waehrung"]["USD"][0]), (R(600), R(500)))
        self.assertEqual([(item.key, item.before, item.after) for item in plan.changes], [("a", R(3, 4), R(2, 5)), ("watch:" + ISIN, R(0), R(1, 2))])
        self.assertEqual((plan.added, plan.skipped, plan.weighting.dimensions[0].other_ratio), (R(600), ("Ohne Kurs",), R(1, 10)))
        actual = SimpleNamespace(combined=(PlannedPosition("a", R(6)), PlannedPosition("b", None)))
        self.assertEqual({item.instrument_id: item.current_quantity for item in plan.holdings(actual).combined},
                         {"a": R(8), "b": None, "watch:" + ISIN: R(10)})
        self.assertEqual((weighting.dimensions[0].total, set(masters)), (R(400), {"a", "b"}), "Bestand unverändert")
        self.assertIsNone(plan_weighting(weighting, masters, rows[3:], 2))

    def test_quantity_input_and_weighting_page(self):
        self.assertIn("noch keine gedachte Stückzahl", self.get("/neu/analyse?tab=gewichtung&watch=1&xray=0"))
        html = self.post("/neu/analyse/watchlist", isin=ISIN, name="Beispiel", stueck="1.500", art="ETF")
        self.assertIn("165.000,00", html)
        item = load_watchlist(self.folder)[0]
        self.assertEqual((item.quantity, item.kind), (R(1500), "ETF"))
        self.assertIn('name="stueck" value="1500"', html)
        html = self.get("/neu/analyse?tab=gewichtung&watch=1&xray=0&dim=depot")
        self.assertIn("Dein Bestand ist unverändert.", html)
        self.assertIn("Watchlist (gedacht)", html)
        self.assertIn("100,00\xa0%", html)
        self.assertNotIn('id="an-watch-plan"', self.get("/neu/analyse?tab=gewichtung&watch=0&xray=0"))
        self.assertIn("über 0", self.post("/neu/analyse/watchlist", isin=ISIN, name="x", stueck="0"))

    def test_xray_receives_the_planned_holdings(self):
        self.workflow.save_watch_item(WatchItem(ISIN, "Beispiel", TODAY, quantity=R(3), kind="ETF"))
        with patch.object(ImportWorkflow, "get_xray_positions", side_effect=ValueError("Ende")) as call:
            self.get("/neu/analyse?tab=gewichtung&watch=1&xray=1&laden=1")
        weighting, holdings, masters = call.call_args.args
        self.assertEqual([(group.key, group.amount) for group in weighting.dimensions[0].groups], [("watch:" + ISIN, R(330))])
        self.assertEqual([(item.instrument_id, item.current_quantity) for item in holdings.combined], [("watch:" + ISIN, R(3))])
        self.assertEqual((masters["watch:" + ISIN].isin, masters["watch:" + ISIN].asset_type), (ISIN, "ETF"))

    def test_price_fetch_also_updates_the_watchlist(self):
        save_item(self.folder, WatchItem(ISIN, "Beispiel", TODAY))
        api = SimpleNamespace(api_url="http://127.0.0.1:9", unreachable=False)
        self.workflow.fetch_api_prices(TODAY - timedelta(days=1), price_api=api)
        self.assertIsNone(self.workflow.get_watchlist(TODAY)[0].price, "früherer Stichtag: kein Abruf")
        self.workflow.fetch_api_prices(TODAY, price_api=api)
        self.assertEqual(self.workflow.get_watchlist(TODAY)[0].price, R(110))
        self.assertEqual(self.workflow.refresh_watchlist_prices(), 0, "aktuelle Kurse werden nicht erneut geholt")

    def test_unknown_security_is_requested_immediately(self):
        """Der Kursserver kennt das Papier erst nach der Sofortanfrage; Kurs und Kurswert stehen danach gleich da."""
        known, asked = set(), []

        def answer(cache, endpoint, params):
            if params.get("isin") == OTHER:
                if OTHER not in known:
                    raise ValueError("HTTP 404")
                params = {**params, "isin": ISIN}
            return pages(cache, endpoint, params)

        def request(isin):
            asked.append(isin)
            known.add(isin)
            return True
        with patch.object(MarketDataCache, "_pages", answer), patch("portman_v10.infrastructure.watchlist.request_security", request), \
                patch("portman_v10.infrastructure.watchlist.known_name", lambda _service, _isin: "Gefunden" if known else None):
            html = self.post("/neu/analyse/watchlist", isin=OTHER, stueck="2,5")
            self.post("/neu/analyse/watchlist", isin=OTHER, stueck="3")
        self.assertIn("Gefunden gespeichert. Kurs vom", html)
        self.assertIn("2,5 Stück sind 275,00 € wert", html)
        self.assertEqual(asked, [OTHER], "bekannte Papiere werden nicht erneut gesucht")

    def test_fund_positions_are_requested_kept_and_shown(self):
        answers = {ISIN: 605, OTHER: 0}
        with patch("portman_v10.infrastructure.watchlist.request_positions", side_effect=answers.get) as call:
            html = self.post("/neu/analyse/watchlist", isin=ISIN, name="Beispiel", stueck="2")
            self.assertIn("Zerlegt in 605 Positionen.", html)
            self.assertIn("605 Positionen in X-Ray", html)
            self.assertIn("nicht zerlegt", self.post("/neu/analyse/watchlist", isin=OTHER, name="Fonds ohne Liste"))
            self.post("/neu/analyse/watchlist", isin="US5949181045", name="Aktie", art="stock")
            self.assertEqual([args.args[0] for args in call.call_args_list], [ISIN, OTHER], "Aktien werden nicht angefragt")
            call.side_effect = lambda isin: None      # Kursserver nicht erreichbar
            self.post("/neu/analyse/watchlist", isin=ISIN, name="Beispiel", stueck="3")
        items = {item.isin: item for item in load_watchlist(self.folder)}
        self.assertEqual((items[ISIN].positions, items[ISIN].kind, items[ISIN].asset_class, items["US5949181045"].positions), (605, None, "ETF", None))
        html = self.get("/neu/analyse?tab=gewichtung&watch=1&xray=0")
        self.assertNotIn("Ohne Anlageklasse", html[html.index('id="an-plan-classes"'):][:1500])

    def test_answers_about_funds(self):
        def ask(text):
            return request_positions(ISIN, lambda request, timeout: self.assertTrue(request.full_url.endswith("/api/v1/holdings/add")) or BytesIO(text))
        with patch.dict("os.environ", {"PORTMAN_V10_DATASERVER_URL": "http://127.0.0.1:9"}):
            self.assertEqual([ask(text) for text in (b'{"fund":true,"positions":12}', b'{"fund":true,"positions":0}', b'{"fund":false,"positions":0}', b'[]', b'x')],
                             [12, 0, None, None, None])

    def test_security_request_survives_an_old_or_missing_server(self):
        self.assertFalse(request_security(ISIN))
        with patch.dict("os.environ", {"PORTMAN_V10_DATASERVER_URL": "http://127.0.0.1:9/api/v1"}):
            self.assertFalse(request_security(ISIN, lambda *_args, **_more: (_ for _ in ()).throw(OSError("404"))))
            seen = []
            self.assertTrue(request_security(ISIN, lambda request, timeout: seen.append(request) or BytesIO(b'{"result":"added"}')))
        self.assertEqual((seen[0].full_url, seen[0].method, seen[0].data), ("http://127.0.0.1:9/api/v1/securities/add", "POST", b'{"isin": "' + ISIN.encode() + b'"}'))

    def test_full_cache_refresh_includes_watchlist(self):
        save_item(self.folder, WatchItem(ISIN, "Beispiel", TODAY))
        result = self.workflow.refresh_all_market_cache(TODAY - timedelta(days=100), TODAY)
        self.assertEqual([(row["instrument"], row["error"]) for row in result["reports"]], [(ISIN, None)])


if __name__ == "__main__":
    unittest.main()
