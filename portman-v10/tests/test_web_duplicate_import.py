"""Bereits importierter Beleg: Auswahl „Neuen Import überspringen“ oder „Alten Import inklusive Buchungen überschreiben“."""
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, Search
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/"}
REPORT = ("comdirect\nFinanzreport Nr. 180 per 01.07.2026\nGirokonto DE00000000000000000001\n"
          "Alter Saldo 30.06.2026 100,00\n01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00\n"
          "Neuer Saldo 01.07.2026 110,00")


class WebDuplicateImportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("comdirect Giro", "cash", "checking", "comdirect", "EUR",
                                             identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        uploaded = self.workflow.upload_document(DocumentUpload("report.pdf", make_text_pdf(REPORT)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        self.first = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "first"))
        self.first_import = job.import_id

    def _token(self):
        html = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        return re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)

    def _upload_again(self):
        from io import BytesIO
        response = self.client.post("/imports", base_url=BASE_URL, headers=HEADERS, content_type="multipart/form-data",
                                    data={"_csrf_token": self._token(), "pdf": (BytesIO(make_text_pdf(REPORT)), "report-kopie.pdf")})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:400])
        return unescape(response.get_data(as_text=True))

    def _choose(self, html, choice):
        form = html[html.index('id="duplicate-choice"'):]
        data = {"_csrf_token": re.search(r'name="_csrf_token" value="([^"]+)"', form).group(1),
                "expected_data_revision": re.search(r'name="expected_data_revision" value="(\d+)"', form).group(1),
                "document_id": re.findall(r'name="document_id" value="([^"]+)"', form), "choice": choice}
        return self.client.post("/imports/duplicates", base_url=BASE_URL, headers=HEADERS, data=data)

    def test_upload_of_imported_document_offers_skip_and_overwrite(self):
        html = self._upload_again()
        self.assertIn("Beleg bereits importiert", html)
        self.assertIn(self.first_import[:8], html)
        self.assertIn('id="choice-skip"', html)
        self.assertIn('id="choice-overwrite"', html)
        self.assertEqual(len(self.workflow.list_imports().items), 1, "vor der Auswahl startet kein Import")

    def test_skip_changes_nothing(self):
        before = self.workflow.list_imports()
        response = self._choose(self._upload_again(), "skip")
        self.assertEqual(response.status_code, 303)
        self.assertIn("skipped=1", response.headers["Location"])
        page = unescape(self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn('id="import-skipped"', page)
        after = self.workflow.list_imports()
        self.assertEqual(([value.import_id for value in after.items], after.data_revision),
                         ([value.import_id for value in before.items], before.data_revision))

    def test_overwrite_removes_old_import_and_starts_a_new_one(self):
        response = self._choose(self._upload_again(), "overwrite")
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True)[:400])
        self.assertIn("/jobs/", response.headers["Location"])
        imports = self.workflow.list_imports().items
        self.assertNotIn(self.first_import, {value.import_id for value in imports})
        self.assertEqual(len(imports), 1)
        self.assertEqual(self.workflow.search_transactions(Search()).items, (), "alte Buchungen sind gelöscht; neue erst nach Übernahme")

    def test_batch_start_shows_choice_and_index_script_renders_it(self):
        """Mehrfach-Upload per Skript: /imports/batch liefert die Auswahlseite (HTTP 200) statt eines Fehlers."""
        stored = self.workflow.upload_document(DocumentUpload("report-batch.pdf", make_text_pdf(REPORT)))
        response = self.client.post("/imports/batch", base_url=BASE_URL, headers=HEADERS,
                                    data={"_csrf_token": self._token(), "document_id": stored.document.document_id, "table_preview": "1"})
        self.assertEqual(response.status_code, 200)
        html = unescape(response.get_data(as_text=True))
        self.assertIn('id="duplicate-choice"', html)
        self.assertIn('name="table_preview" value="1"', html)
        script = unescape(self.client.get("/", base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("text.includes('id=\"duplicate-choice\"')", script)
        self.assertIn("document.write(text)", script)

    def test_choice_shows_uploaded_name_next_to_stored_name(self):
        """Nutzerbefund 1. Dezember 2026: gleicher Inhalt unter anderem Dateinamen; der gespeicherte Name stammt vom
        ersten Hochladen, daher steht der Name der gerade hochgeladenen Datei daneben."""
        html = self._upload_again()
        table = html[html.index('id="previous-imports"'):html.index("</table>")]
        self.assertIn(">report.pdf</a>", table)
        self.assertIn("Hochgeladen als", table)
        self.assertIn("report-kopie.pdf", table)
        self.assertIn("anderer Dateiname, gleicher Inhalt", table)
        # Die Auswahl gibt den Namen weiter, damit eine erneute Anzeige (z. B. nach Datenstandskonflikt) ihn behält.
        self.assertRegex(html, r'name="upload_name" value="[0-9a-f]+\|report-kopie\.pdf"')

    def test_batch_start_takes_uploaded_names_only_for_its_documents(self):
        stored = self.workflow.upload_document(DocumentUpload("anders.pdf", make_text_pdf(REPORT)))
        document_id = stored.document.document_id
        response = self.client.post("/imports/batch", base_url=BASE_URL, headers=HEADERS, data={
            "_csrf_token": self._token(), "document_id": document_id,
            "upload_name": [f"{document_id}|report.pdf", "fremd|unbeteiligt.pdf"]})
        html = unescape(response.get_data(as_text=True))
        table = html[html.index('id="previous-imports"'):html.index("</table>")]
        self.assertIn("gleicher Name", table)
        self.assertNotIn("unbeteiligt.pdf", html)
        script = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        self.assertEqual(script.count("body.append('upload_name'"), 2)

    def test_overwrite_requires_form_token(self):
        html = self._upload_again()
        form = html[html.index('id="duplicate-choice"'):]
        response = self.client.post("/imports/duplicates", base_url=BASE_URL, headers=HEADERS, data={
            "expected_data_revision": re.search(r'name="expected_data_revision" value="(\d+)"', form).group(1),
            "document_id": re.findall(r'name="document_id" value="([^"]+)"', form), "choice": "overwrite"})
        self.assertEqual(response.status_code, 403)
        self.assertIn(self.first_import, {value.import_id for value in self.workflow.list_imports().items})


if __name__ == "__main__":
    unittest.main()
