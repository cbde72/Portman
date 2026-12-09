from datetime import date
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import ApplicationError, ErrorCode, TransactionPage, TransactionSummary
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.sqlite_store import SQLiteStore
import test_web_transactions as base

BASE_URL = "http://127.0.0.1:8765"


class WebTransactionsExportTests(unittest.TestCase):
    """V10-36: Kopieren/CSV umfasst alle Seiten des aktuellen Filters, nicht nur die geladenen Zeilen."""

    setUp = base.WebTransactionsTests.setUp

    def _pages(self):
        first = TransactionPage((TransactionSummary("e1", date(2026, 7, 2), "DIVIDEND", "Ertrag A", amount=ExactValue("17.61"), currency="EUR"),),
                                "1:100", 2)
        second = TransactionPage((TransactionSummary("e2", date(2026, 7, 1), "BUY", "Kauf", amount=None, currency="EUR"),), None, 2)
        calls = []

        def search(_store, query):
            calls.append(query)
            return second if query.cursor == "1:100" else first
        return search, calls

    def test_copy_text_contains_all_pages_with_exact_values_and_filter(self):
        search, calls = self._pages()
        with patch.object(SQLiteStore, "search_transactions", search):
            page = self.client.get("/transactions?q=ertrag", base_url=BASE_URL).get_data(as_text=True)
            self.assertIn('id="copy-all" data-url="/transactions/export?q=ertrag"', page)
            response = self.client.get("/transactions/export?q=ertrag", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        lines = response.get_data(as_text=True).split("\r\n")
        self.assertEqual(lines[0].split("\t")[:3], ["Datum", "Art", "Beschreibung"])
        self.assertIn("17.61", lines[1].split("\t"))
        self.assertIn("Unbekannt", lines[2].split("\t"), "fehlender Betrag bleibt unbekannt, nicht 0")
        self.assertEqual(len([line for line in lines if line]), 3, "beide Seiten enthalten")
        self.assertTrue(all(query.text == "ertrag" for query in calls[-2:]))

    def test_csv_download_and_stale_revision(self):
        search, _calls = self._pages()
        with patch.object(SQLiteStore, "search_transactions", search):
            response = self.client.get("/transactions/export?format=csv", base_url=BASE_URL)
        self.assertEqual(response.headers["Content-Disposition"], "attachment; filename=buchungen.csv")
        text = response.get_data(as_text=True)
        self.assertTrue(text.startswith("\ufeffDatum;Art;"))
        stale = ApplicationError(ErrorCode.STALE_REVISION, "veraltet")
        with patch.object(SQLiteStore, "search_transactions", side_effect=stale):
            self.assertEqual(self.client.get("/transactions/export", base_url=BASE_URL).status_code, 409)


if __name__ == "__main__":
    unittest.main()
