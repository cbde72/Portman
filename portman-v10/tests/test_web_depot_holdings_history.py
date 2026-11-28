from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountInput, DepotHolding, DepotHoldings, InstrumentIdentifier, InstrumentInput,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app


BASE_URL = "http://127.0.0.1:8765"


class DepotHoldingsHistoryPageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.store = SQLiteStore(self.data_dir / "v10.sqlite")
        self.store.migrate()
        self.depot_a = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        self.depot_b = self.store.save_account(AccountInput("Depot B", "position", "depot", "Bank B"), None)
        self.instrument = self.store.save_instrument(InstrumentInput(
            "Indexfonds", "ETF", isin="DE0008474511", wkn="847451",
            identifiers=(InstrumentIdentifier("user", "ticker", "XETR", "ETF1"),)), None)
        self.workflow = ImportWorkflow(self.store, self.data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.as_of = date(2026, 3, 31)
        self.holdings = DepotHoldings(self.as_of, 4, (
            DepotHolding(self.depot_a.account_id, self.instrument.instrument_id, self.as_of, self.as_of,
                         RationalAmount.from_decimal("3.5"), RationalAmount.from_decimal("3.5"), "reported", "r1",
                         market_value=ExactValue("420.25"), market_value_currency="EUR",
                         purchase_value=ExactValue("350"), purchase_value_currency="EUR",
                         gain_loss=ExactValue("70.25"), gain_loss_currency="EUR",
                         entry_price=RationalAmount.from_decimal("100"), entry_price_currency="EUR",
                         entry_price_source="reported", security_wkn="847451"),
            DepotHolding(self.depot_b.account_id, self.instrument.instrument_id, self.as_of, self.as_of,
                         RationalAmount.from_decimal("2"), RationalAmount.from_decimal("2"), "reported", "r2",
                         market_value=ExactValue("240"), market_value_currency="EUR",
                         gain_loss=ExactValue("40"), gain_loss_currency="EUR",
                         entry_price=RationalAmount.from_decimal("100"), entry_price_currency="EUR",
                         entry_price_source="calculated", security_wkn="847451"),
        ))

    def _holdings(self, as_of, account_ids=(), **_kwargs):
        items = self.holdings.items
        if account_ids:
            items = tuple(item for item in items if item.account_id in account_ids)
        return DepotHoldings(as_of, self.holdings.data_revision, items)

    def test_page_shows_requested_holding_fields_and_all_depot_selector(self):
        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=self._holdings):
            response = self.client.get("/depot-bestand?date=2026-03-31&step=month", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        html = unescape(response.get_data(as_text=True))
        self.assertIn("Depotbestände am 2026-03-31", html)
        for label in ("WKN", "Ticker", "ISIN", "Kurswert", "Kaufkurs", "Stücke", "Wertentwicklung"):
            self.assertIn(label, html)
        self.assertIn("ETF1 (XETR)", html)
        self.assertIn("847451", html)
        self.assertIn("DE0008474511", html)
        self.assertIn("420.25", html)
        self.assertIn("70.25", html)
        self.assertIn("3.5", html)
        self.assertIn("Depot A", html)
        self.assertIn("Depot B", html)
        self.assertIn('value="day"', html)
        self.assertIn('value="week"', html)
        self.assertIn('value="month"', html)
        self.assertIn('value="year"', html)

    def test_depot_filter_and_week_back_button(self):
        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=self._holdings) as get_holdings:
            response = self.client.get(
                f"/depot-bestand?depot={self.depot_a.account_id}&date=2026-03-31&step=week",
                base_url=BASE_URL,
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(get_holdings.call_args.args[1], (self.depot_a.account_id,))
            html = unescape(response.get_data(as_text=True))
            self.assertIn("420.25", html)
            self.assertNotIn("240 EUR", html)
            self.assertNotIn("Depot B</td>", html)

            response = self.client.get(
                f"/depot-bestand?depot={self.depot_a.account_id}&date=2026-03-31&step=week&move=previous",
                base_url=BASE_URL,
            )
        self.assertEqual(response.status_code, 302)
        self.assertIn("date=2026-03-24", response.headers["Location"])
        self.assertIn("step=week", response.headers["Location"])
        self.assertIn(self.depot_a.account_id, response.headers["Location"])


if __name__ == "__main__":
    unittest.main()
