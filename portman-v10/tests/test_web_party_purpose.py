from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, TransactionDetail, TransactionPage, TransactionSummary,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.preview_codec import encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
REPORT = ("comdirect\nFinanzreport Nr. 124 per 01.07.2026\nGirokonto DE00000000000000000001\n"
          "01.07.2026 01.07.2026 Lastschrift -50,00")


class WebPartyPurposeTests(unittest.TestCase):
    """V10-52: belegte Gegenpartei und Verwendungszweck nur anzeigen und als Suchfilter an den Kern geben."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                                         identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.summary = TransactionSummary("evt-1", date(2026, 7, 1), "CASH_BOOKING", "Lastschrift", (self.giro.account_id,),
                                          amount=ExactValue("-50"), currency="EUR", counterparty="Stadtwerke <Nord>", purpose="Abschlag Juli")
        self.queries = []

    def _get(self, path):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    def _search(self):
        def search(_store, query):
            self.queries.append(query)
            return TransactionPage((self.summary,), None, 1)
        return search

    def test_list_shows_party_and_purpose_and_passes_filters_to_core(self):
        with patch.object(SQLiteStore, "search_transactions", self._search()):
            html = self._get("/transactions?counterparty=Stadtwerke&purpose=Abschlag")
        query = self.queries[0]  # Seitenabfrage der Liste; danach folgt ggf. der Navigationszähler
        self.assertEqual((query.counterparty, query.purpose), ("Stadtwerke", "Abschlag"))
        table = html[html.index('id="transaction-list"'):html.index("</table>", html.index('id="transaction-list"'))]
        self.assertIn('<small class="counterparty">Stadtwerke &lt;Nord&gt;</small>', table, "escaped")
        self.assertIn('<small class="purpose">Abschlag Juli</small>', table)
        self.assertIn('name="counterparty" value="Stadtwerke"', html, "Filter bleibt im Formular")
        self.assertIn("Filter zurücksetzen", html)

    def test_empty_filters_are_not_sent(self):
        with patch.object(SQLiteStore, "search_transactions", self._search()):
            self._get("/transactions")
        self.assertEqual((self.queries[0].counterparty, self.queries[0].purpose), (None, None))

    def test_detail_shows_party_and_purpose_only_when_present(self):
        detail = TransactionDetail(self.summary, (), (), (), 1)
        without = TransactionDetail(replace(self.summary, counterparty=None, purpose=None), (), (), (), 1)
        with patch.object(SQLiteStore, "get_transaction", side_effect=[detail, without]):
            html = self._get("/transactions/evt-1")
            plain = self._get("/transactions/evt-1")
        self.assertIn('<dd id="counterparty">Stadtwerke &lt;Nord&gt;</dd>', html)
        self.assertIn('<dd id="purpose">Abschlag Juli</dd>', html)
        self.assertNotIn("Gegenpartei", plain[plain.index("<dl>"):plain.index("</dl>")], "nichts erfinden")

    def test_preview_shows_documented_party_and_purpose(self):
        token = re.search(r'name="_csrf_token" value="([^"]+)"', self._get("/")).group(1)
        response = self.client.post("/imports", data={"_csrf_token": token, "pdf": (BytesIO(make_text_pdf(REPORT)), "report.pdf")},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        job_url = response.headers["Location"]
        import_id = self.workflow.wait(job_url.rsplit("/", 1)[-1], timeout=15).import_id
        preview = self.workflow.get_import_preview(import_id)
        item = replace(preview.items[0], counterparty="Stadtwerke Nord", purpose="Abschlag Juli")
        self.store.replace_import_preview_items(import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        html = self._get(job_url)
        self.assertIn("<strong>Gegenpartei:</strong> Stadtwerke Nord · <strong>Verwendungszweck:</strong> Abschlag Juli", html)


if __name__ == "__main__":
    unittest.main()
