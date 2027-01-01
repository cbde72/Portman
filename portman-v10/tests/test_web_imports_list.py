from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import ApplicationError, ErrorCode, ImportPage, ImportSummary
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"


class WebImportListTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _get(self, path):
        return self.client.get(path, base_url=BASE_URL)

    def _upload(self, filename, text):
        html = self._get("/").get_data(as_text=True)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)
        response = self.client.post("/imports", data={"_csrf_token": token, "pdf": (BytesIO(make_text_pdf(text)), filename)},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        self.assertEqual(response.status_code, 303)
        job_id = response.headers["Location"].rsplit("/", 1)[-1]
        self.workflow.wait(job_id, timeout=15)
        return job_id

    def test_empty_profile(self):
        html = self._get("/imports?view=imports").get_data(as_text=True)
        self.assertIn('id="pending-empty"', html)
        self.assertIn("Keine offenen Importe.", html)
        self.assertIn('id="import-tabs"', html)
        self.assertIn("Nachauswertung", html)
        self.assertIn('href="/imports"', self._get("/").get_data(as_text=True))
        self.assertIn("Noch keine Importe im Testprofil.", self._get("/imports").get_data(as_text=True))

    def test_real_uploads_are_listed_newest_first_with_link_to_import_page(self):
        first = self._upload("erster.pdf", "comdirect\nWertpapierkauf\nStk. 1 Fonds DE0008474511")
        second = self._upload("<i>zweiter.pdf", "Unbekanntes Dokument")
        html = self._get("/imports?view=imports&tab=pending").get_data(as_text=True)
        self.assertIn(f'href="/jobs/{first}"', html)
        self.assertIn(f'href="/jobs/{second}"', html)
        self.assertIn("&lt;i&gt;zweiter.pdf", html)
        self.assertNotIn("<i>zweiter", html)
        self.assertLess(html.index(f"/jobs/{second}"), html.index(f"/jobs/{first}"))
        self.assertIn("Vorschau offen", html)

    def test_import_history_search_filters_in_sql_and_paginates(self):
        self._upload("history-one.pdf", "Unbekanntes Dokument erste Datei")
        self._upload("history-two.pdf", "Unbekanntes Dokument zweite Datei")
        all_page = self.store.search_imports(status="pending", limit=1)
        self.assertEqual(len(all_page.items), 1)
        self.assertIsNotNone(all_page.next_cursor)
        match = self.store.search_imports(status="pending", query="history-one", limit=10)
        self.assertEqual([item.filenames[0] for item in match.items], ["history-one.pdf"])

    def test_import_history_filters_bank_period_and_status_in_sql(self):
        job_id = self._upload("bank-period.pdf", "Unbekanntes Dokument für Filter")
        job = self.workflow.get_job(job_id)
        connection = self.store.connect()
        try:
            connection.execute("UPDATE import_job_documents SET plugin_id='bank.alpha' WHERE job_id=?", (job_id,))
            connection.commit()
        finally:
            connection.close()
        today = date.today()
        page = self.store.search_imports(status="pending", bank="alpha", date_from=(today - timedelta(days=1)).isoformat(),
                                         date_to=(today + timedelta(days=1)).isoformat())
        self.assertEqual([item.import_id for item in page.items], [job.import_id])
        self.assertEqual(page.items[0].bank, "bank.alpha")
        self.assertEqual(self.store.search_imports(status="pending", bank="missing").items, ())

    def test_saved_original_catalog_and_unsupported_reprocessing_use_normal_preview(self):
        job_id = self._upload("unsupported-stored.pdf", "Unbekannter gespeicherter Beleg für gezielte Wiederverarbeitung")
        connection = self.store.connect()
        try:
            document_id, = connection.execute("SELECT document_id FROM import_job_documents WHERE job_id=?", (job_id,)).fetchone()
            connection.execute("UPDATE import_documents SET source_folder='Import/Alte Belege' WHERE document_id=?", (document_id,))
            connection.execute("UPDATE import_job_documents SET plugin_id='bank.alpha',handler_id='unbekannt',document_type='test',"
                               "plugin_version='1.0',parser_package_version='0.0.1',parser_api_version='old-api',parser_schema_version='old-schema' "
                               "WHERE job_id=?", (job_id,))
            connection.commit()
            before_events = connection.execute("SELECT count(*) FROM events").fetchone()[0]
        finally:
            connection.close()

        options = self.workflow.reprocessing_document_options()
        self.assertIn("bank.alpha", options.banks)
        rows = self.workflow.list_reprocessing_documents(query="unsupported-stored", bank="bank.alpha",
                                                          document_type="bank.alpha:unbekannt", parser_version="0.0.1",
                                                          document_status="unsupported")
        self.assertEqual(rows.total, 1)
        record, = rows.documents
        self.assertEqual(record.document_id, document_id)
        self.assertEqual(len(record.sha256), 64)
        self.assertTrue(record.source_available)
        self.assertTrue(record.needs_reprocessing)

        retry, skipped = self.workflow.start_reprocessing_import((document_id,))
        self.assertIsNotNone(retry)
        self.assertEqual(skipped, ())
        self.workflow.wait(retry.job_id, timeout=15)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], before_events,
                             "Wiederverarbeitung erzeugt keine Buchung vor der Importvorschau")
            self.assertEqual(connection.execute("SELECT count(*) FROM import_job_documents WHERE job_id=?", (retry.job_id,)).fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT source_folder FROM import_documents WHERE import_id=?", (retry.import_id,)).fetchone()[0],
                             "Import/Alte Belege")
            connection.execute("UPDATE imports SET status='committed' WHERE import_id=?", (retry.import_id,))
            connection.execute("UPDATE import_job_documents SET status='parsed',parser_package_version=?,parser_api_version=?,parser_schema_version=? "
                               "WHERE job_id=?", (self.workflow.parser.package_version, self.workflow.parser.api_version,
                                                   self.workflow.parser.schema_version, retry.job_id))
            connection.commit()
        finally:
            connection.close()
        no_job, unchanged = self.workflow.start_reprocessing_import((document_id,))
        self.assertIsNone(no_job)
        self.assertEqual(unchanged, ("unsupported-stored.pdf",))

    def test_import_tabs_keep_folder_links_and_reparse_controls(self):
        html = self._get("/imports?view=imports&tab=reparse").get_data(as_text=True)
        self.assertIn('aria-current="page">Nachauswertung</a>', html)
        self.assertIn('id="reparse-search"', html)
        self.assertIn('id="stored-reprocessing"', html)
        self.assertIn('name="parser_version"', html)
        self.assertIn("Importvorschau", html)
        self.assertIn('href="/imports" id="view-folders"', html)
        self.assertIn('id="new-import"', html)

    def test_status_labels_rolled_back_marker_and_paging(self):
        rows = (
            ImportSummary("i2", "j2", "2026-11-07T10:00:00.123+00:00", "rolled_back", "completed", ("b.pdf",), 1, True),
            ImportSummary("i1", "j1", "2026-11-06T09:00:00+00:00", "committed", "completed", ("a.pdf",), 2, True),
        )
        pages = [ImportPage(rows, "5:100", 5)]
        calls = []

        def fake_list(_store, cursor=None, limit=100, **_filters):
            calls.append((cursor, limit))
            return pages.pop(0)
        with patch.object(SQLiteStore, "search_imports", fake_list):
            html = self._get("/imports?view=imports&tab=history").get_data(as_text=True)
        self.assertIn("2026-11-07 10:00:00", html)
        self.assertIn("Zurückgenommen", html)
        self.assertIn('class="rolled-back"', html)
        self.assertIn("Übernommen", html)
        self.assertIn('id="next-page"', html)
        self.assertEqual(calls, [(None, 50)])

    def test_stale_cursor_asks_to_reload(self):
        stale = ApplicationError(ErrorCode.STALE_REVISION, "Importliste wurde geändert")
        with patch.object(SQLiteStore, "search_imports", side_effect=stale):
            response = self._get("/imports?view=imports&tab=history&cursor=1:100")
        self.assertEqual(response.status_code, 409)
        self.assertIn("Importliste hat sich geändert; bitte von vorn laden.", response.get_data(as_text=True))

    def test_preview_can_be_discarded_from_job_and_import_list(self):
        job_id = self._upload("offen.pdf", "Unbekanntes Dokument")
        job = self.workflow.get_job(job_id)
        preview = self.workflow.get_import_preview(job.import_id)
        page = self._get(f"/jobs/{job_id}")
        self.assertIn("Vorschau verwerfen", page.get_data(as_text=True))
        token = re.search(r'name="_csrf_token" value="([^"]+)"', page.get_data(as_text=True)).group(1)

        response = self.client.post(
            "/imports/discard",
            data={"_csrf_token": token, "discard_id": job.import_id, "expected_revision": str(preview.revision)},
            base_url=BASE_URL,
            headers={"Origin": BASE_URL},
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.workflow.get_job(job_id).state, "cancelled")
        self.assertIn("1 Vorschau verworfen", self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        document_id = self.workflow.get_import_document_results(job_id)[0].document_id
        self.assertEqual(self.workflow.get_document(document_id).metadata.document_id, document_id)


if __name__ == "__main__":
    unittest.main()
