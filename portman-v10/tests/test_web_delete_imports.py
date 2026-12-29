from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, ApplicationError, ErrorCode
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
REPORT = ("comdirect\nFinanzreport Nr. 124 per 01.07.2026\nGirokonto DE00000000000000000001\n"
          "01.07.2026 01.07.2026 Habenzinsen +10,00")
HAS_CORE_DELETE = hasattr(ImportWorkflow, "delete_imports")


class WebDeleteImportsTests(unittest.TestCase):
    """Vorbereitet für den vorgeschlagenen Kernvertrag workflow.delete_imports(import_ids, expected_data_revision)."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                             identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        home = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', home).group(1)
        self.headers = {"Origin": BASE_URL, "Referer": f"{BASE_URL}/imports"}
        self.cancelled = self._upload("report-1.pdf", "Nr. 124")
        self.workflow.discard_import(self.cancelled, self.workflow.get_import_preview(self.cancelled).revision)
        self.open_preview = self._upload("report-2.pdf", "Nr. 125")
        self.calls = []

    def _upload(self, name, number):
        response = self.client.post("/imports", data={"_csrf_token": self.token, "pdf": (BytesIO(make_text_pdf(REPORT.replace("Nr. 124", number))), name)},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        return self.workflow.wait(response.headers["Location"].rsplit("/", 1)[-1], timeout=15).import_id

    def _fake_delete(self, import_ids, expected_data_revision):
        if expected_data_revision != self.workflow.list_imports(None, 1).data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Datenrevision ist veraltet")
        self.calls.append((tuple(import_ids), expected_data_revision))
        return len(import_ids)

    def _with_core(self):
        return patch.object(ImportWorkflow, "delete_imports", lambda workflow, ids, revision: self._fake_delete(ids, revision), create=True)

    def _list(self):
        return self.client.get("/imports?view=imports&tab=history", base_url=BASE_URL).get_data(as_text=True)

    def _revision(self, html):
        return re.search(r'name="expected_data_revision" value="(\d+)"', html).group(1)

    def _post(self, data):
        return self.client.post("/imports/delete", base_url=BASE_URL, headers=self.headers, data={"_csrf_token": self.token, **data})

    @unittest.skipIf(HAS_CORE_DELETE, "Datenkern bietet delete_imports bereits an")
    def test_without_core_function_only_a_notice_is_shown(self):
        html = self._list()
        self.assertIn('id="delete-unavailable"', html)
        self.assertNotIn('name="delete_id"', html)
        response = self._post({"delete_id": self.cancelled, "expected_data_revision": self._revision(html)})
        self.assertEqual(response.status_code, 501)
        self.assertIn("delete_imports noch nicht an", response.get_data(as_text=True))

    @unittest.skipUnless(HAS_CORE_DELETE, "Datenkern bietet delete_imports noch nicht an")
    def test_real_core_deletes_cancelled_import_and_keeps_open_preview(self):
        html = self._list()
        stale = self._post({"delete_id": self.cancelled, "expected_data_revision": str(int(self._revision(html)) + 1)})
        self.assertEqual(stale.status_code, 409)
        refused = self._post({"delete_id": self.open_preview, "expected_data_revision": self._revision(html)})
        self.assertEqual(refused.status_code, 400, "offene Vorschau ist nicht löschbar")
        response = self._post({"all_inactive": "1", "confirm_delete_all": "1", "expected_data_revision": self._revision(html)})
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        self.assertIn("1 Import gelöscht.", self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        remaining = {item.import_id for item in self.workflow.list_imports(None, 100).items}
        self.assertEqual(remaining, {self.open_preview})

    def test_only_cancelled_imports_are_selectable_for_deletion(self):
        with self._with_core():
            html = self._list()
        table = html.split('id="import-list"', 1)[1].split("</table>", 1)[0]
        self.assertIn(f'name="delete_id" value="{self.cancelled}"', table)
        self.assertNotIn(f'name="delete_id" value="{self.open_preview}"', table, "offene Vorschau wird verworfen, nicht gelöscht")
        self.assertIn('formaction="/imports/delete"', html)
        self.assertIn('data-select="delete_id"', html)

    def test_selected_import_is_deleted_with_page_revision(self):
        with self._with_core():
            revision = self._revision(self._list())
            response = self._post({"delete_id": [self.cancelled, self.cancelled], "expected_data_revision": revision})
            self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
            notice = self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True)
        self.assertEqual(self.calls, [((self.cancelled,), int(revision))])
        self.assertIn("1 Import gelöscht. Buchungen wurden nicht verändert.", notice)

    def test_delete_all_requires_confirmation_and_collects_only_inactive_imports(self):
        with self._with_core():
            revision = self._revision(self._list())
            refused = self._post({"all_inactive": "1", "expected_data_revision": revision})
            self.assertEqual(refused.status_code, 400)
            self.assertEqual(self.calls, [])
            response = self._post({"all_inactive": "1", "confirm_delete_all": "1", "expected_data_revision": revision})
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        self.assertEqual(self.calls, [((self.cancelled,), int(revision))])

    def test_stale_revision_deletes_nothing(self):
        with self._with_core():
            revision = int(self._revision(self._list()))
            response = self._post({"delete_id": self.cancelled, "expected_data_revision": str(revision + 1)})
        self.assertEqual(response.status_code, 409)
        self.assertIn("nichts gelöscht", response.get_data(as_text=True))
        self.assertEqual(self.calls, [])

    def test_delete_requires_selection_revision_and_session_token(self):
        with self._with_core():
            revision = self._revision(self._list())
            self.assertEqual(self._post({"expected_data_revision": revision}).status_code, 400)
            self.assertEqual(self._post({"delete_id": self.cancelled}).status_code, 400)
            denied = self.client.post("/imports/delete", base_url=BASE_URL, headers=self.headers,
                                      data={"_csrf_token": "falsch", "delete_id": self.cancelled, "expected_data_revision": revision})
        self.assertEqual(denied.status_code, 403)
        self.assertIn("Löschen abgelehnt", denied.get_data(as_text=True))
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
