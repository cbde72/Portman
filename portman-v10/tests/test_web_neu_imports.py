"""Alte Adresse /neu/imports: leitet auf die Nachauswertung unter „Importe“ um; Wiederverarbeitung gespeicherter Originale."""
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import unittest

from portman_v10.application.contracts import ApplicationError, DocumentUpload, ImportStart
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL}


class NeuImportReprocessingTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.store = SQLiteStore(self.data_dir / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, self.data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def test_new_page_has_search_version_filters_and_empty_state(self):
        response = self.client.get("/neu/imports", base_url=BASE_URL)
        self.assertEqual(response.status_code, 303)
        response = self.client.get("/neu/imports", base_url=BASE_URL, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('aria-current="page"', html)
        self.assertIn('id="reparse-search"', html)
        self.assertIn('name="parser_bank"', html)
        self.assertIn('name="document_type"', html)
        self.assertIn('name="parser_version"', html)
        self.assertIn("Keine gespeicherten Belege", html)

    def test_unsupported_original_can_be_selected_without_upload_and_only_creates_preview(self):
        uploaded = self.workflow.upload_document(DocumentUpload(
            "unbekannt.pdf", make_text_pdf("Nicht unterstütztes synthetisches Bankdokument")))
        first = self.workflow.start_import(ImportStart((uploaded.document.document_id,)))
        self.workflow.wait(first.job_id, timeout=15)

        page = self.client.get("/neu/imports?document_status=unsupported", base_url=BASE_URL, follow_redirects=True)
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("unbekannt.pdf", html)
        self.assertIn("SHA-256", html)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)
        connection = self.store.connect()
        try:
            before = connection.execute("SELECT count(*) FROM events").fetchone()[0]
        finally:
            connection.close()
        response = self.client.post("/neu/imports/reprocess", base_url=BASE_URL, headers=HEADERS,
                                    data={"_csrf_token": token, "document_id": uploaded.document.document_id})
        self.assertEqual(response.status_code, 303)
        self.assertIn("/jobs/", response.headers["Location"])
        job_id = response.headers["Location"].rsplit("/", 1)[-1]
        self.workflow.wait(job_id, timeout=15)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], before,
                             "kein Buchungsschreibpfad vor Übernahme der neuen Vorschau")
        finally:
            connection.close()

    def test_missing_original_is_shown_and_requests_targeted_upload(self):
        uploaded = self.workflow.upload_document(DocumentUpload(
            "fehlendes-original.pdf", make_text_pdf("Nicht unterstütztes synthetisches Bankdokument")))
        first = self.workflow.start_import(ImportStart((uploaded.document.document_id,)))
        self.workflow.wait(first.job_id, timeout=15)
        _metadata, original = self.workflow.storage.internal_path(uploaded.document.document_id, verify_content=False)
        original.unlink()

        page = self.client.get("/neu/imports?document_status=unsupported", base_url=BASE_URL, follow_redirects=True)
        self.assertIn("Original fehlt oder ist nicht auflösbar", page.get_data(as_text=True))
        with self.assertRaises(ApplicationError) as raised:
            self.workflow.start_reprocessing_import((uploaded.document.document_id,))
        self.assertIn("gezielt erneut hochladen", raised.exception.message)


if __name__ == "__main__":
    unittest.main()
