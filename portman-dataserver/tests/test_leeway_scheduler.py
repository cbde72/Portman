"""Leeway: Einheiten statt Aufrufe zählen, Abstände einhalten, bei HTTP 429 an derselben Stelle fortsetzen."""
from datetime import date, timedelta
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import leeway_scheduler as leeway  # noqa: E402

STEPS = ("resolve", "quotes", "dividends", "splits")


class LeewayCycleTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.isins = [f"XX{number:010d}" for number in range(20)]
        (root / "katalog.json").write_text(json.dumps({"securities": [{"isin": isin} for isin in self.isins]}), encoding="utf-8")
        self.costs = []
        self.fail = False
        for target, value in (("DATA_DIR", root), ("YAHOO_FILE", root / "katalog.json"), ("OUTPUT", root / "leeway.json"), ("STATE", root / "state.json")):
            patcher = patch.object(leeway, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (patch.object(leeway, "get_json", self.answer), patch.object(leeway.time, "sleep"), patch.object(leeway.api_budget, "block"),
                        patch.dict("os.environ", {"LEEWAY_API_KEY": "test"}), patch("builtins.print")):
            started = patcher.start()
            self.addCleanup(patcher.stop)
            if getattr(patcher, "attribute", "") == "block":
                self.block = started

    def answer(self, path, api_key, params=None, cost=1):
        if self.fail:
            raise leeway.LeewayError("Leeway HTTP 429; Antwort: limit")
        self.costs.append(cost)
        if path.startswith("general/isin/"):
            isin = path.rsplit("/", 1)[1]
            return [{"ISIN": isin, "Code": isin, "Exchange": "TEST"}]
        return [{"date": "2026-01-02", "close": 1}]

    def data(self):
        return {item["isin"]: item for item in json.loads(leeway.OUTPUT.read_text(encoding="utf-8"))["securities"]}

    def test_cycle_counts_units_and_stops_at_fifty(self):
        result = leeway.run_cycle()
        self.assertEqual((50, 40, 50), (result["units"], result["api_calls"], sum(self.costs)))
        self.assertEqual(10, len(self.data()))

    def test_fresh_data_is_not_fetched_again_until_due(self):
        leeway.run_cycle()
        leeway.run_cycle()
        self.costs.clear()
        self.assertEqual(0, leeway.run_cycle()["units"])
        document = json.loads(leeway.OUTPUT.read_text(encoding="utf-8"))
        week = (date.today() - timedelta(days=7)).isoformat()
        for item in document["securities"]:
            item["checked_through"] = dict.fromkeys(STEPS, week)
        leeway.OUTPUT.write_text(json.dumps(document), encoding="utf-8")
        self.assertEqual((20, 20), (leeway.run_cycle()["units"], len(self.costs)))

    def test_limit_answer_pauses_and_keeps_position(self):
        self.fail = True
        self.assertEqual(1, leeway.run_cycle()["api_calls"])
        self.block.assert_called_once()
        self.assertEqual(0, json.loads(leeway.STATE.read_text(encoding="utf-8"))["cursor"])


if __name__ == "__main__":
    unittest.main()
