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
        # 29.11.2026: Name direkt hinter der WKN, verlinkt auf das Instrument.
        self.assertIn('<th>WKN</th><th>Name</th><th>Ticker</th>', html)
        self.assertRegex(html, r'<td>847451</td><td><a href="/instruments/[^"]+\?date=2026-03-31">Indexfonds</a></td>')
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

    def test_fully_booked_out_position_is_hidden_but_unknown_quantity_stays(self):
        """30.11.2026 (Nutzerwunsch): Position mit fortgeschriebenem Bestand 0 erscheint nicht mehr, auch wenn der letzte
        Report sie noch führt; unbekannte Stückzahl bleibt sichtbar."""
        sold = self.store.save_instrument(InstrumentInput("Ausgebucht AG", "stock", isin="DE000A0D9PT0", wkn="A0D9PT"), None)
        unknown = self.store.save_instrument(InstrumentInput("Unbekannt AG", "stock", isin="DE0007164600", wkn="716460"), None)
        extra = (
            DepotHolding(self.depot_a.account_id, sold.instrument_id, self.as_of, date(2026, 3, 2),
                         RationalAmount.from_decimal("0.5"), RationalAmount(0), "calculated", "r0", security_wkn="A0D9PT"),
            DepotHolding(self.depot_a.account_id, unknown.instrument_id, self.as_of, date(2026, 3, 2),
                         RationalAmount.from_decimal("1"), None, "unknown", "r0", security_wkn="716460"),
        )
        self.holdings = DepotHoldings(self.as_of, 4, (*self.holdings.items, *extra))
        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=self._holdings):
            html = unescape(self.client.get("/depot-bestand?date=2026-03-31", base_url=BASE_URL).get_data(as_text=True))
        table = html[html.index('id="depot-holdings-table"'):html.index("</table>")]
        self.assertNotIn("Ausgebucht AG", table)
        self.assertIn("Unbekannt AG", table)
        self.assertIn("Indexfonds", table)

    def test_htmx_step_returns_only_content_for_target_date_without_redirect_or_report_history(self):
        """29. November 2026: schneller blättern – ein Aufruf, nur Inhaltsbereich, kein Reportverlauf."""
        headers = {"HX-Request": "true", "HX-Target": "depot-holdings-content"}
        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=self._holdings) as get_holdings:
            response = self.client.get(
                f"/depot-bestand?depot={self.depot_a.account_id}&date=2026-03-31&step=month&move=previous",
                base_url=BASE_URL, headers=headers)
        self.assertEqual(response.status_code, 200)
        html = unescape(response.get_data(as_text=True))
        self.assertTrue(html.lstrip().startswith('<div id="depot-holdings-content"'), html[:120])
        self.assertNotIn("<html", html)
        self.assertIn("Depotbestände am 2026-02-28", html)
        self.assertIn('value="2026-02-28"', html, "Formular blättert vom neuen Stichtag weiter")
        self.assertEqual(response.headers["HX-Push-Url"],
                         f"/depot-bestand?date=2026-02-28&step=month&depot={self.depot_a.account_id}")
        self.assertEqual({call.args[0] for call in get_holdings.call_args_list}, {date(2026, 2, 28)})
        self.assertTrue(all(call.kwargs.get("include_history") is False for call in get_holdings.call_args_list))

    def test_full_page_form_is_htmx_enabled_and_keeps_plain_get_fallback(self):
        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=self._holdings):
            html = unescape(self.client.get("/depot-bestand?date=2026-03-31", base_url=BASE_URL).get_data(as_text=True))
        form = html[html.index('id="depot-holdings-controls"'):]
        form = form[:form.index("</form>")]
        self.assertIn('method="get" action="/depot-bestand"', html)
        self.assertIn('hx-boost="true" hx-target="#depot-holdings-content" hx-swap="outerHTML"', form)
        self.assertIn('class="icon-button as-of-previous"', form)
        self.assertIn('class="icon-button as-of-next"', form)


if __name__ == "__main__":
    unittest.main()
