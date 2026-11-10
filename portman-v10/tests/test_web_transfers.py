from datetime import date
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountInput, Search
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/transfers"}


class WebTransferSuggestionTests(unittest.TestCase):
    """Überträge: Vorschlag anzeigen, erst auf Bestätigung verknüpfen, Formularschutz und Revision greifen."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank A", "EUR"), None).account_id
        savings = self.store.save_account(AccountInput("Tagesgeld", "cash", "savings", "Bank B", "EUR"), None).account_id
        for event_id, account, day, amount in (("out", giro, date(2026, 3, 2), "-100"), ("in", savings, date(2026, 3, 3), "100")):
            self.store.save_event(PersistedEventInput(EventInput(event_id, "CASH_BOOKING", day),
                                                      (PositionInput(f"pos-{event_id}", account, day, "EUR", ExactValue(amount)),)))
        workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _page(self):
        response = self.client.get("/transfers", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True))

    def _form(self, html):
        row = html[html.index('id="transfer-out-in"'):]
        return {name: value for name, value in re.findall(r'name="([^"]+)" value="([^"]*)"', row[:row.index("</form>")])}

    def test_suggestion_listed_and_confirmation_links_both_bookings(self):
        html = self._page()
        self.assertIn('aria-current="page"', html)
        self.assertIn("Giro", html)
        self.assertIn("Tagesgeld", html)
        self.assertIn("100 EUR", html)
        self.assertIn("1 Tag", html)
        self.assertIsNone(self.store.get_transaction("out").summary.transfer_pair_event_id)

        response = self.client.post("/transfers/confirm", base_url=BASE_URL, headers=HEADERS, data=self._form(html))
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        self.assertEqual(self.store.get_transaction("out").summary.transfer_pair_event_id, "in")
        self.assertEqual(self.store.get_transaction("in").summary.cash_flow_classification, "internal_transfer")
        html = unescape(self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn('id="transfer-confirmed"', html)
        self.assertIn('id="transfers-empty"', html)

    def test_stale_revision_and_missing_token_do_not_link(self):
        form = self._form(self._page())
        stale = dict(form, data_revision=str(int(form["data_revision"]) - 1))
        response = self.client.post("/transfers/confirm", base_url=BASE_URL, headers=HEADERS, data=stale)
        self.assertEqual(response.status_code, 409)
        rejected = dict(form, _csrf_token="falsch")
        self.assertEqual(self.client.post("/transfers/confirm", base_url=BASE_URL, headers=HEADERS, data=rejected).status_code, 403)
        self.assertIsNone(self.store.get_transaction("out").summary.transfer_pair_event_id)
        self.assertEqual(self.store.search_transactions(Search()).items[0].cash_flow_classification, "unknown")


if __name__ == "__main__":
    unittest.main()
