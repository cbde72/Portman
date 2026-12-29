"""„Buchungen“: Filter per htmx und Nachladen liefern nur den Ergebnisbereich (30. November 2026, synthetische Werte).

Ohne htmx bleibt dieselbe URL ein normaler Seitenaufruf; Werte stammen weiterhin aus search_transactions.
"""
from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, TransactionPage, TransactionSummary
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
FILTER = {"HX-Request": "true", "HX-Target": "transaction-results"}
MORE = {"HX-Request": "true", "HX-Target": "transaction-list"}


class WebTransactionsHtmxTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        self.giro = store.save_account(AccountInput("Giro", "cash", "checking", "Beispielbank", "EUR"), None)
        workflow = ImportWorkflow(store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()
        self.calls = []

    def _search(self, _store, query):
        self.calls.append(query)
        item = TransactionSummary("e1", date(2026, 7, 2), "DIVIDEND", "Ertrag Beispiel", amount=ExactValue("17.61"),
                                  currency="EUR", account_ids=(self.giro.account_id,))
        return TransactionPage((item,), "7:100" if query.cursor is None else None, 5, total_count=42)

    def _get(self, path, headers=None, status=200):
        with patch.object(SQLiteStore, "search_transactions", lambda store, query: self._search(store, query)):
            response = self.client.get(path, base_url=BASE_URL, headers=headers or {})
        self.assertEqual(response.status_code, status, path)
        return response, unescape(response.get_data(as_text=True))

    def test_full_page_form_filters_via_htmx_and_keeps_plain_get_fallback(self):
        _response, html = self._get("/transactions")
        form = html[html.index('id="transaction-filter"'):]
        form = form[:form.index(">")]
        self.assertIn('hx-get="/transactions" hx-target="#transaction-results" hx-swap="outerHTML" hx-push-url="true"', form)
        self.assertIn("input changed delay:500ms", form)
        self.assertIn('method="get" action="/transactions"', html)
        self.assertIn('<div id="transaction-results" class="htmx-swap-region">', html)
        self.assertIn('id="transaction-total">42 Buchungen</small>', html)
        self.assertIn('id="next-page" data-more-for="transaction-list"', html)
        self.assertIn(r"text.split(/\r?\n/)", html, "Kopierskript zählt Zeilen über das Regex-Muster, kein echter Zeilenumbruch")

    def test_filter_request_returns_only_results_with_new_hit_count_and_paging_link(self):
        response, html = self._get("/transactions?q=ertrag&kind=DIVIDEND", FILTER)
        self.assertNotIn("<html", html)
        self.assertNotIn('id="transaction-filter"', html, "Formular bleibt stehen, Eingabefokus geht nicht verloren")
        self.assertIn('<small id="transaction-total" hx-swap-oob="true">42 Treffer</small>', html)
        self.assertIn('<div id="transaction-results"', html)
        self.assertIn("Ertrag Beispiel", html)
        link = html.split('id="next-page"', 1)[1].split(">", 1)[0]
        self.assertIn("cursor=7:100", link)
        self.assertIn("q=ertrag", link)
        self.assertIn('data-url="/transactions/export?q=ertrag&kind=DIVIDEND"', html)
        self.assertEqual((self.calls[0].text, self.calls[0].kinds), ("ertrag", ("DIVIDEND",)))
        self.assertIn("HX-Target", response.headers.get("Vary", ""))

    def test_load_more_returns_rows_without_form_and_without_next_link_at_end(self):
        _response, html = self._get("/transactions?q=ertrag&cursor=7:100", MORE)
        self.assertNotIn("<html", html)
        self.assertIn('id="transaction-list"', html)
        self.assertIn("Ertrag Beispiel", html)
        self.assertNotIn('id="next-page"', html)

    def test_invalid_filter_shows_error_in_results_area(self):
        _response, html = self._get("/transactions?min=abc", FILTER, status=400)
        self.assertNotIn("<html", html)
        self.assertIn('role="alert">Filter ungültig', html)

    def test_htmx_swaps_client_errors_so_filter_messages_become_visible(self):
        _response, html = self._get("/transactions")
        self.assertIn('{"code": "4..", "swap": true, "error": true}', html[:html.index("</head>")])


if __name__ == "__main__":
    unittest.main()
