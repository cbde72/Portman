"""DivvyDiary-Wertpapierseiten (21.12.2026): Auslesen des eingebetteten Seitenzustands und gespeicherter Stand."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import unittest

import divvydiary_symbols_scheduler as scheduler


def page(isin="XS0000000001", dividends=None, rate=1.25):
    state = {"mutations": [], "queries": [
        {"queryKey": ["/meta"], "state": {"data": {"countries": []}}},
        {"queryKey": ["/symbols", {"isin": isin}], "state": {"data": {
            "name": "Beispiel AG", "isin": isin, "securityType": "EQUITY", "dividendRate": rate, "dividendCurrency": "USD",
            "dividendFrequency": "quarterly", "dividends": dividends if dividends is not None else [
                {"exDate": "2027-01-02", "payDate": "2027-01-20", "amount": 0.3125, "currency": "USD", "forecast": False, "special": False},
                {"exDate": "2027-04-02", "payDate": "2027-04-20", "amount": 0.3125, "currency": "USD", "forecast": True, "special": False},
                {"exDate": "2024-01-02", "payDate": "2024-01-20", "amount": 0.25, "currency": "USD", "forecast": False, "special": False},
            ]}}}]}
    inner = json.dumps(json.dumps(state))
    return f"<html><script>window.__REACT_QUERY_STATE__ = JSON.parse({inner});</script></html>"


class DivvyDiarySymbolsTests(unittest.TestCase):
    def test_parse_keeps_decimal_text_forecast_flag_and_recent_dividends_only(self):
        entry = scheduler.parse_symbol_page(page(), "XS0000000001", date(2026, 12, 21))
        self.assertEqual(("1.25", "USD", "quarterly"), (entry["dividend_rate"], entry["dividend_currency"],
                                                         entry["dividend_frequency"]))
        self.assertEqual(["2027-01-20", "2027-04-20"], [item["pay_date"] for item in entry["dividends"]])
        self.assertEqual("0.3125", entry["dividends"][0]["amount"])
        self.assertEqual([False, True], [item["forecast"] for item in entry["dividends"]])

    def test_page_without_matching_security_is_rejected(self):
        with self.assertRaises(scheduler.PageError):
            scheduler.parse_symbol_page(page(), "XS0000000002", date(2026, 12, 21))
        with self.assertRaises(scheduler.PageError):
            scheduler.parse_symbol_page("<html></html>", "XS0000000001", date(2026, 12, 21))

    def test_run_stores_catalog_isins_and_load_filters(self):
        with TemporaryDirectory() as folder:
            data = Path(folder)
            catalog = data / "catalog.json"
            catalog.write_text(json.dumps({"securities": [{"isin": "XS0000000001"}, {"isin": "kein"}]}), encoding="utf-8")
            with patch.object(scheduler, "CATALOG", catalog), patch.object(scheduler, "OUTPUT", data / "out.json"), \
                    patch.object(scheduler, "DATA_DIR", data), patch.object(scheduler, "_fetch", return_value=page()):
                self.assertEqual(0, scheduler.run())
                stored = scheduler.load(["xs0000000001"])
                self.assertEqual(["XS0000000001"], [item["isin"] for item in stored["securities"]])
                self.assertEqual("ok", stored["securities"][0]["status"])
                self.assertEqual([], scheduler.load(["XS0000000009"])["securities"])

    def test_unreadable_page_keeps_known_dividends(self):
        with TemporaryDirectory() as folder:
            data = Path(folder)
            catalog = data / "catalog.json"
            catalog.write_text(json.dumps({"securities": [{"isin": "XS0000000001"}, {"isin": "XS0000000002"}]}), encoding="utf-8")
            with patch.object(scheduler, "CATALOG", catalog), patch.object(scheduler, "OUTPUT", data / "out.json"), \
                    patch.object(scheduler, "DATA_DIR", data), patch.object(scheduler.time, "sleep"), patch("builtins.print"):
                with patch.object(scheduler, "_fetch", return_value=page()):
                    scheduler.run()
                before = scheduler.load(["XS0000000001"])["securities"][0]
                with patch.object(scheduler, "_fetch", return_value="<html>neuer Aufbau</html>"):
                    self.assertEqual(1, scheduler.run())
                known, unknown = scheduler.load()["securities"]
        self.assertEqual((before["dividends"], "ok"), (known["dividends"], known["status"]))
        self.assertEqual("Seitenzustand fehlt", known["error"])
        self.assertEqual("not_found", unknown["status"])


if __name__ == "__main__":
    unittest.main()
