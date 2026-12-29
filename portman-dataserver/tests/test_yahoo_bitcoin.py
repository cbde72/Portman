"""Yahoo Bitcoin (21.12.2026): BTC-USD und BTC-EUR, neu geladene Tage ersetzen gespeicherte Zeilen."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import unittest

import yahoo_bitcoin_scheduler as scheduler


def response(symbol, rows):
    return {"currency": symbol.rsplit("-", 1)[-1], "quotes": [{"date": day, "close": close} for day, close in rows],
            "live_quote": None}


class YahooBitcoinTests(unittest.TestCase):
    def test_both_pairs_and_todays_value_is_refreshed(self):
        with TemporaryDirectory() as folder:
            output = Path(folder) / "btc.json"
            output.write_text(json.dumps({"securities": [{"isin": "BTC-USD", "quotes": [
                {"date": "2026-12-20", "close": 1.0}, {"date": "2026-12-21", "close": 2.0}]}]}), encoding="utf-8")
            fetched = {"BTC-USD": [("2026-12-21", 3.0)], "BTC-EUR": [("2026-12-21", 4.0)]}
            with patch.object(scheduler, "OUTPUT", output), patch.object(scheduler, "DATA_DIR", Path(folder)), \
                    patch.object(scheduler, "_fetch", side_effect=lambda symbol, start: response(symbol, fetched[symbol])):
                scheduler.run()
            items = {item["isin"]: item for item in json.loads(output.read_text(encoding="utf-8"))["securities"]}
            self.assertEqual([1.0, 3.0], [row["close"] for row in items["BTC-USD"]["quotes"]])
            self.assertEqual(("EUR", [4.0]), (items["BTC-EUR"]["currency"], [row["close"] for row in items["BTC-EUR"]["quotes"]]))

    def test_failed_pair_keeps_previous_data(self):
        with TemporaryDirectory() as folder:
            output = Path(folder) / "btc.json"
            output.write_text(json.dumps({"securities": [{"isin": "BTC-EUR", "quotes": [{"date": "2026-12-20", "close": 5.0}]}]}),
                              encoding="utf-8")

            def fetch(symbol, start):
                if symbol == "BTC-EUR":
                    raise OSError("offline")
                return response(symbol, [("2026-12-21", 3.0)])
            with patch.object(scheduler, "OUTPUT", output), patch.object(scheduler, "DATA_DIR", Path(folder)), \
                    patch.object(scheduler, "_fetch", side_effect=fetch):
                scheduler.run()
            items = {item["isin"]: item for item in json.loads(output.read_text(encoding="utf-8"))["securities"]}
            self.assertEqual([5.0], [row["close"] for row in items["BTC-EUR"]["quotes"]])


if __name__ == "__main__":
    unittest.main()
