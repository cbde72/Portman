"""Bereinigte Kurse nach späteren Ausschüttungen und Splits (V10-414); alle Angaben frei erfunden."""
import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import server
import yahoo_daily_scheduler
import yahoo_index_fetch
import yahoo_initial_fetch

ISIN = "DE000TEST001"


def ago(days):
    return (datetime.now(UTC).date() - timedelta(days=days)).isoformat()


def quote(day, close, adjusted):
    return {"date": day, "open": close, "high": close, "low": close, "close": close, "adjusted_close": adjusted, "volume": 1}


class AdjustedPriceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.base = [quote(ago(400), 80.0, 76.0), quote(ago(31), 100.0, 100.0), quote(ago(30), 102.0, 102.0)]
        (self.folder / "base.json").write_text(json.dumps({"securities": [{"isin": ISIN, "symbol": "TEST.DE", "quotes": self.base}]}), encoding="utf-8")
        for target, name in ((yahoo_daily_scheduler, "BASE_FILE"), (server, "DATA_FILE")):
            self.enterContext(patch.object(target, name, self.folder / "base.json"))
        for target, name in ((yahoo_daily_scheduler, "UPDATES_FILE"), (server, "YAHOO_DAILY_UPDATES_FILE")):
            self.enterContext(patch.object(target, name, self.folder / "updates.json"))
        self.enterContext(patch.object(yahoo_daily_scheduler, "BITCOIN_FILE", self.folder / "fehlt.json"))

    def run_daily(self, rows):
        starts = []

        def fetch(symbol, start):
            starts.append(start)
            return [dict(row) for row in rows if row["date"] >= start]
        with patch.object(yahoo_daily_scheduler, "fetch", fetch), patch("builtins.print"):
            yahoo_daily_scheduler.main()
        return starts[0]

    def served(self, store=None):
        store = store or SimpleNamespace(yahoo=server.load_yahoo_data(), _mtime=server.DataStore._mtime)
        server.DataStore._merge_yahoo_daily_updates(store)
        return store, {row["date"]: (row["close"], round(row["adjusted_close"], 6)) for row in store.yahoo[ISIN]["quotes"]}

    def test_later_dividend_and_split_rescale_only_adjusted_history(self):
        self.run_daily([*self.base[1:], quote(ago(10), 104.0, 104.0)])
        store, prices = self.served()
        self.assertEqual(prices[ago(400)], (80.0, 76.0))
        # Ausschüttung: Yahoo senkt alle früheren bereinigten Kurse um zwei Prozent.
        start = self.run_daily([quote(ago(31), 100.0, 98.0), quote(ago(30), 102.0, 99.96), quote(ago(10), 104.0, 101.92), quote(ago(5), 101.0, 101.0)])
        self.assertLessEqual(start, ago(30))
        expected = {ago(400): (80.0, 74.48), ago(31): (100.0, 98.0), ago(30): (102.0, 99.96), ago(10): (104.0, 101.92), ago(5): (101.0, 101.0)}
        self.assertEqual(self.served(store)[1], expected)
        self.assertEqual(self.served(store)[1], expected, "erneutes Einlesen darf nicht doppelt umrechnen")
        self.assertEqual(self.served()[1], expected, "nach einem Neustart gilt derselbe Stand")
        # Split 1:10: gespeicherte Schlusskurse bleiben, die bereinigte Reihe bleibt ohne Sprung.
        self.run_daily([quote(ago(31), 10.0, 9.8), quote(ago(30), 10.2, 9.996), quote(ago(10), 10.4, 10.192), quote(ago(5), 10.1, 10.1),
                        quote(ago(2), 10.3, 10.3)])
        prices = self.served(store)[1]
        self.assertEqual([prices[ago(day)][1] for day in (400, 31, 30, 10, 5, 2)], [7.448, 9.8, 9.996, 10.192, 10.1, 10.3])
        self.assertEqual(prices[ago(400)][0], 80.0)

    def test_single_deviating_day_does_not_rescale_history(self):
        reference = [{"date": ago(32), "adjusted_close": 50.0}, {"date": ago(31), "adjusted_close": 100.0}, {"date": ago(30), "adjusted_close": 110.0}]
        rows = {row["date"]: dict(row) for row in (*self.base, quote(ago(32), 50.0, 50.0))}
        server._rebase_adjusted(rows, reference)
        self.assertEqual(rows[ago(400)]["adjusted_close"], 76.0)

    def test_running_trading_day_is_not_stored(self):
        now = datetime.now(UTC).replace(hour=0, minute=0, second=5, microsecond=0)
        chart = {"chart": {"result": [{"timestamp": [int((now - timedelta(days=1)).timestamp()), int(now.timestamp())], "meta": {"currency": "EUR"},
                                       "indicators": {"quote": [{key: [1.0, 2.0] for key in ("open", "high", "low", "close", "volume")}],
                                                      "adjclose": [{"adjclose": [1.0, 2.0]}]}}]}}
        for module in (yahoo_initial_fetch, yahoo_index_fetch):
            with self.subTest(module.__name__), patch.object(module, "_get_json", return_value=chart):
                self.assertEqual([row["date"] for row in module._fetch_history("TEST.DE")["quotes"]], [ago(1)])


if __name__ == "__main__":
    unittest.main()
