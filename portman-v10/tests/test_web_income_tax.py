"""Buchungsseite: „keine Steuer einbehalten“ für Erträge ohne Abrechnung bestätigen und aufheben."""
from datetime import date
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountInput, InstrumentInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL}


class WebIncomeTaxTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank", "EUR"), None)
        fund = self.store.save_instrument(InstrumentInput("Fonds", "ETF", isin="DE0008474511"), None)
        depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank"), None)
        self.store.save_event(PersistedEventInput(EventInput("line", "CASH_BOOKING", date(2026, 5, 1)), (
            PositionInput("line-cash", giro.account_id, date(2026, 5, 1), "EUR", ExactValue("12.5")),)))
        self.store.save_event(PersistedEventInput(EventInput("other", "CASH_BOOKING", date(2026, 5, 2)), (
            PositionInput("other-cash", giro.account_id, date(2026, 5, 2), "EUR", ExactValue("-7")),)))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) "
                               "VALUES('imp','2026-05-01T00:00:00+00:00','committed',1)")
            connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) "
                               "VALUES('line','imp',?,?)", (depot.account_id, fund.instrument_id))
            connection.execute("INSERT INTO position_cash_types(position_id,movement_type,import_id,source_kind,recorded_at) "
                               "VALUES('line-cash','DIVIDEND_CREDIT','imp','import','2026-05-01T00:00:00+00:00')")
        workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _page(self, event_id):
        return self.client.get(f"/transactions/{event_id}", base_url=BASE_URL).get_data(as_text=True)

    def _submit(self, html, event_id):
        form = re.search(r'<form method="post" action="/transactions/' + event_id + r'/income-tax".*?</form>', html, re.S).group(0)
        data = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', form))
        return self.client.post(f"/transactions/{event_id}/income-tax", base_url=BASE_URL, headers=HEADERS, data=data)

    def test_confirm_and_clear_no_tax(self):
        html = self._page("line")
        self.assertIn("Steuer unbekannt", html)
        response = self._submit(html, "line")
        self.assertEqual(response.status_code, 303)
        html = self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Bestätigt: keine Steuer einbehalten.", html)
        self.assertIn("manuell bestätigt am", html)
        response = self._submit(html, "line")
        html = self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Bestätigung aufgehoben", html)
        self.assertIn("Steuer unbekannt", html)

    def test_section_only_for_income(self):
        self.assertNotIn('id="income-tax"', self._page("other"))
