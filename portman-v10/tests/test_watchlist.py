"""V10-461: Watchlist mit Kursen aus dem lokalen Kurscache und Schalter in der Analyse."""
import re
import unittest
from datetime import date, timedelta
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.portfolio_health import position_correlation
from portman_v10.application.watchlist import WatchItem
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.backup import SETTINGS_FILES
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.market_cache import MarketDataCache
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.infrastructure.watchlist import WATCHLIST_NAME, load_watchlist, save_item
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

    def test_price_development_and_target(self):
        item, loaded = self.workflow.save_watch_item(WatchItem(ISIN, "Beispiel", TODAY, R(100)))
        self.assertTrue(loaded)
        row = self.workflow.get_watchlist(TODAY)[0]
        self.assertEqual((row.price, row.distance, row.reached), (R(110), R(1, 10), False))
        self.assertEqual(row.developments[12].ratio, R(1, 10))
        self.assertIsNone(row.developments[120].ratio, "ohne Kurs von damals unbekannt, nicht null")
        self.workflow.save_watch_item(WatchItem(ISIN, "Beispiel", TODAY, R(110)))
        self.assertTrue(self.workflow.get_watchlist(TODAY)[0].reached)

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

    def test_page_adds_edits_and_removes(self):
        self.assertIn("Noch kein Wertpapier", self.get("/neu/analyse?tab=watchlist"))
        html = self.post("/neu/analyse/watchlist", isin="us03 7833 1005", name="Beispiel", wunschkurs="120,50")
        self.assertIn("Beispiel gespeichert.", html)
        self.assertNotIn("noch keine Kurse", html)
        self.assertIn("erreicht", html)
        self.assertIn("noch keine Kurse", self.post("/neu/analyse/watchlist", isin=OTHER))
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
        self.assertNotIn('id="an-watch-switch"', self.get("/neu/analyse?tab=gewichtung"))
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

    def test_full_cache_refresh_includes_watchlist(self):
        save_item(self.folder, WatchItem(ISIN, "Beispiel", TODAY))
        result = self.workflow.refresh_all_market_cache(TODAY - timedelta(days=100), TODAY)
        self.assertEqual([(row["instrument"], row["error"]) for row in result["reports"]], [(ISIN, None)])


if __name__ == "__main__":
    unittest.main()
