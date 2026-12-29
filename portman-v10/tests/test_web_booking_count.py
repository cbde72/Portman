from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web import server
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


class WebBookingCountTests(unittest.TestCase):
    """V10-71 vorbereitet: Zähler nur aus TransactionPage.total_count; ohne Kernfeld keine Anzeige und kein Zusatzaufruf."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        workflow = ImportWorkflow(store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()
        self.calls = []

    def _get(self, path):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    def _counting_search(self, total):
        def search(_workflow, query):
            self.calls.append(query)
            return SimpleNamespace(items=(), next_cursor=None, data_revision=1, total_count=total)
        return search

    def test_without_core_field_nothing_is_shown_and_no_extra_query(self):
        with patch.object(server, "TRANSACTION_COUNT_AVAILABLE", False), \
                patch.object(ImportWorkflow, "search_transactions", self._counting_search(None)):
            overview = self._get("/overview")
            listing = self._get("/transactions")
        self.assertNotIn('id="nav-booking-count"', overview + listing)
        self.assertNotIn('id="transaction-total"', listing)
        self.assertEqual(len(self.calls), 1, "nur die Seitenabfrage der Buchungsliste")

    def test_navigation_and_list_show_core_count(self):
        with patch.object(server, "TRANSACTION_COUNT_AVAILABLE", True), \
                patch.object(ImportWorkflow, "search_transactions", self._counting_search(1234)):
            overview = self._get("/overview")
            self.assertEqual([query.limit for query in self.calls], [1], "Navigation fragt nur eine Minimalseite ab")
            self.calls.clear()
            listing = self._get("/transactions")
            self.assertEqual(len(self.calls), 1, "ungefilterte Liste liefert die Navigationszahl mit")
            filtered = self._get("/transactions?q=miete")
        self.assertIn('id="nav-booking-count" title="Anzahl aller Buchungen">1234</span>', overview)
        self.assertIn('id="transaction-total">1234 Buchungen</small>', listing)
        self.assertIn('id="transaction-total">1234 Treffer</small>', filtered)

    def test_zero_is_shown_when_core_reports_zero(self):
        with patch.object(server, "TRANSACTION_COUNT_AVAILABLE", True), \
                patch.object(ImportWorkflow, "search_transactions", self._counting_search(0)):
            listing = self._get("/transactions")
        self.assertIn('title="Anzahl aller Buchungen">0</span>', listing)
        self.assertIn('id="transaction-total">0 Buchungen</small>', listing)


if __name__ == "__main__":
    unittest.main()
