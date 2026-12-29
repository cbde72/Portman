"""Prüft Tagesaktualisierung und stichtagsbezogene Marktkapitalisierung."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch
from decimal import Decimal
import market_cap_store as store
import market_cap_scheduler as scheduler


class MarketCapTests(unittest.TestCase):
    def test_migration_daily_snapshots_and_historical_query(self):
        with TemporaryDirectory() as folder:
            data = Path(folder)
            old = {"securities": [{"isin": "US0000000001", "name": "Alpha", "market_cap_snapshots": [
                {"as_of": "2026-12-19", "market_cap_eur": "1000", "source": scheduler.SOURCE,
                 "source_symbol": "ALP", "source_name": "Alpha"}]}]}
            (data / "fundamentals.json").write_text(json.dumps(old), encoding="utf-8")
            self.assertEqual(store.migrate_legacy(data), 1)
            self.assertEqual(store.migrate_legacy(data), 0)
            path = data / store.FILE_NAME
            connection = store.connect(path)
            try:
                snapshot = {"name": "Alpha", "as_of": "2026-12-20", "market_cap_eur": "2000",
                            "source": scheduler.SOURCE, "source_symbol": "ALP", "source_name": "Alpha"}
                store.save(connection, [("US0000000001", snapshot)], completed_day="2026-12-20")
                store.save(connection, [("US0000000001", snapshot)], completed_day="2026-12-20")
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 2)
            finally:
                connection.close()
            self.assertEqual(store.latest(path, "2026-12-18"), [])
            self.assertEqual(store.latest(path, "2026-12-19")[0]["market_cap_eur"], 1000)
            self.assertEqual(store.latest(path, "2026-12-20")[0]["market_cap_eur"], 2000)
            self.assertEqual(store.latest(path, "2026-12-21", "US0000000001")[0]["as_of"], "2026-12-20")
            self.assertTrue(store.completed(path, "2026-12-20"))

    def test_daily_run_keeps_old_instruments_and_uses_fresh_fx(self):
        with TemporaryDirectory() as folder:
            data = Path(folder)
            path = data / store.FILE_NAME
            conn = store.connect(path)
            try:
                store.save(conn, [("US0000000001", {"name": "Alpha", "as_of": "2026-12-19",
                    "market_cap_eur": "1000", "source": scheduler.SOURCE, "source_symbol": "ALP", "source_name": "Alpha"})])
            finally:
                conn.close()
            source = b"Name,Symbol,marketcap\nAlpha,ALP,2000\nBeta,BET,4000\n"
            with patch.object(scheduler, "fetch", return_value=source), patch.object(scheduler, "exchange_rate",
                    return_value=(Decimal("2"), "2026-12-19")), patch.object(scheduler, "universe",
                    return_value={"US0000000002": {"name": "Beta", "ticker": "BET"}}):
                self.assertEqual(scheduler.run(data, force=True), 2)
                self.assertEqual(scheduler.run(data), 0)
            values = {row["isin"]: row["market_cap_eur"] for row in store.latest(path, "9999-12-31")}
            self.assertEqual(values, {"US0000000001": 1000, "US0000000002": 2000})

    def test_failed_source_does_not_replace_history(self):
        with TemporaryDirectory() as folder:
            data = Path(folder)
            conn = store.connect(data / store.FILE_NAME)
            try:
                store.save(conn, [("US0000000001", {"name": "Alpha", "as_of": "2026-12-19",
                    "market_cap_eur": "1000", "source": scheduler.SOURCE})])
            finally:
                conn.close()
            with patch.object(scheduler, "fetch", return_value=b"<html>not csv</html>"):
                with self.assertRaises(ValueError):
                    scheduler.run(data, force=True)
            self.assertEqual(store.latest(data / store.FILE_NAME, "9999-12-31")[0]["market_cap_eur"], 1000)


if __name__ == "__main__":
    unittest.main()
