import json
import unittest
import urllib.error
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import holdings_scheduler
import issuer_holdings
from issuer_holdings import CollateralOnly, amundi, dws, invesco, spdr

FUND, APPLE, SAP = "LU0274211480", "US0378331005", "DE0007164600"


def answer(payload):
    return lambda url, **_more: (json.dumps(payload).encode(), {})


class IssuerTests(unittest.TestCase):
    def test_amundi_lists_physical_funds_only(self):
        def product(method):
            return {"products": [{"characteristics": {"REPLICATION_METHODOLOGY": method, "POSITION_AS_OF_DATE": "2026-12-23"}, "composition": {"compositionData": [
                {"compositionCharacteristics": {"name": "APPLE INC", "isin": APPLE, "countryOfRisk": "United States"}, "weight": 0.95},
                {"compositionCharacteristics": {"type": "CASH", "name": None}, "weight": 0.05}]}}]}
        listing = amundi(FUND, "", answer(product("Direct (Physical)")))
        self.assertEqual((listing.as_of, [(row["Name"], row["ISIN"], row["Weight %"]) for row in listing.rows]),
                         ("2026-12-23", [("APPLE INC", APPLE, "95.000000"), ("Barbestand", "", "5.000000")]))
        with self.assertRaises(CollateralOnly):
            amundi(FUND, "", answer(product("Indirect (Unfunded swap)")))
        self.assertIsNone(amundi(FUND, "", answer({"products": []})))

    def test_invesco_scales_rounded_weights_and_rejects_partial_lists(self):
        def holdings(*weights):
            return answer({"effectiveDate": "2026-11-13", "holdings": [{"name": "A", "isin": APPLE, "weight": weight} for weight in weights]})
        self.assertEqual([row["Weight %"] for row in invesco(FUND, "", holdings(51, 51)).rows], ["50.000000", "50.000000"])
        with self.assertRaises(ValueError):
            invesco(FUND, "", holdings(20))
        self.assertIsNone(invesco(FUND, "", holdings()))

    def test_dws_reads_its_table_and_skips_foreign_papers(self):
        sheet = [["Hinweis"], ["", "Name", "ISIN", "Country", "Currency", "Weighting"], ["1", "SAP SE", SAP, "Germany", "EUR", "0.99"],
                 ["2", "EURO CURRENCY", "_CURRENCYEUR", "-", "EUR", "1E-2"]]

        def missing(url, **_more):
            raise urllib.error.HTTPError(url, 500, "fremd", {}, None)
        with patch.object(holdings_scheduler, "xlsx_to_rows", return_value=(sheet[0], sheet)):
            listing = dws(FUND, "Beispiel", answer({}), date(2026, 12, 29))
            with self.assertRaises(CollateralOnly):
                dws(FUND, "Beispiel Swap UCITS ETF", answer({}))
        self.assertEqual((listing.as_of, [(row["ISIN"], row["Weight %"]) for row in listing.rows]), ("2026-12-29", [(SAP, "99.000000"), ("", "1.000000")]))
        self.assertIsNone(dws(APPLE, "", missing))

    def test_spdr_accepts_only_the_file_of_the_wanted_fund(self):
        sheet = [["Fund Name:", "SPDR"], ["ISIN:", FUND], ["Ticker Symbol:", "SPYX GY"], ["Holdings As Of:", "28-Dec-2026"], [],
                 ["ISIN", "SEDOL", "Security Name", "Currency", "Percent of Fund", "Trade Country Name"], [APPLE, "1", "Apple", "USD", "100", "United States"],
                 ["Unassigned", "", "U.S. Dollar", "USD", "-", ""]]

        def search(isin):
            return [{"symbol": "SPYX.DE"}]
        with patch.object(holdings_scheduler, "xlsx_to_rows", return_value=(sheet[0], sheet)):
            self.assertEqual(spdr(FUND, "SPDR Beispiel", answer({}), search).as_of, "2026-12-28")
            self.assertIsNone(spdr("IE00B4YBJ215", "SPDR Beispiel", answer({}), search))
            self.assertIsNone(spdr(FUND, "Anderer Anbieter", answer({}), search))


class RenewalTests(unittest.TestCase):
    """Ohne Bestandskonfiguration, mit einer alten Rebalix-Liste und einer Liste aus einem Bericht."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        rebalix = {"as_of": "2026-11-10", "provider": "Rebalix (Emittentenbestand)", "filename": "alt.csv", "format": "csv"}
        (self.data / "etf_holdings" / FUND).mkdir(parents=True)
        (self.data / "etf_holdings" / FUND / "alt.csv").write_text(f"Name,ISIN,Weight %\nApple,{APPLE},100\n", encoding="utf-8")
        (self.data / "etf_holdings.json").write_text(json.dumps({"data": {
            FUND: {"isin": FUND, "snapshots": [rebalix]},
            "DE0008474511": {"snapshots": [{"as_of": "2026-06-30", "provider": "Deka Investment", "filename": "b.csv"}]}}}), encoding="utf-8")
        for patcher in (patch.object(holdings_scheduler, "HOLDINGS_DIR", self.data / "etf_holdings"), patch.object(holdings_scheduler, "INDEX_FILE", self.data / "etf_holdings.json"),
                        patch.object(holdings_scheduler, "ADDED_FILE", self.data / "added.json"), patch.object(holdings_scheduler, "KNOWN_ETF_ISINS", set()),
                        patch.object(holdings_scheduler, "ISHARES_PRODUCT_IDS", {}), patch.object(holdings_scheduler, "ishares_ids", return_value={}),
                        patch.object(holdings_scheduler, "_ISHARES", (0.0, {})), patch.object(holdings_scheduler.time, "sleep")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_with(self, provider, isin=APPLE, day="2026-12-28", side_effect=None):
        listing = issuer_holdings.Listing(provider, "https://quelle.example", day, [issuer_holdings._row("X", isin, 100.0)])
        with patch.dict(holdings_scheduler.ISSUERS, {"invesco": lambda *_args: listing} if side_effect is None else {"invesco": side_effect}, clear=True):
            result = holdings_scheduler.run_once()
        return result, json.loads((self.data / "etf_holdings.json").read_text(encoding="utf-8"))["data"]

    def test_issuer_list_replaces_the_older_collection(self):
        result, data = self.run_with("Invesco")
        self.assertEqual((result["updated"], [row["as_of"] for row in data[FUND]["snapshots"]]), (1, ["2026-11-10", "2026-12-28"]))
        self.assertEqual(len(data["DE0008474511"]["snapshots"]), 1, "Listen aus Berichten bleiben unberührt")
        self.assertEqual(self.run_with("Invesco", day="2026-12-29")[0]["already_current"], 1, "gleicher Inhalt wird nicht erneut gespeichert")

    def test_collateral_basket_no_longer_counts(self):
        _result, data = self.run_with("Invesco", isin=SAP)
        self.assertEqual([row["as_of"] for row in data[FUND]["snapshots"]], ["2026-12-28"])

        def swap(*_args):
            raise CollateralOnly
        result, data = self.run_with("Invesco", side_effect=swap)
        self.assertEqual((result["failed"], len(data[FUND]["collateral_snapshots"])), (0, 1))

    def test_failing_issuer_keeps_the_last_list(self):
        self.run_with("Invesco")

        def broken(*_args):
            raise OSError("aus")
        result, data = self.run_with("Invesco", side_effect=broken)
        self.assertEqual((result["failed"], len(data[FUND]["snapshots"])), (1, 2))


if __name__ == "__main__":
    unittest.main()
