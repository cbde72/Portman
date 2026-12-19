"""V10-130: Importübersicht nach Ordnern – relativer Ordner je Beleg, Zähler im Kern, aufklappbare Dateien im Web."""
from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, DocumentUpload, ImportStart, normalize_source_folder,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL}
REPORT = ("comdirect\nFinanzreport Nr. {number} per 01.07.2026\nGirokonto DE00000000000000000001\n"
          "01.07.2026 01.07.2026 Habenzinsen +{amount}")


class ImportFolderTests(unittest.TestCase):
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
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"',
                               self.client.get("/", base_url=BASE_URL).get_data(as_text=True)).group(1)

    def _document(self, number, amount="1,00"):
        return self.workflow.upload_document(DocumentUpload(f"report-{number}.pdf", make_text_pdf(
            REPORT.format(number=number, amount=amount)))).document.document_id

    def _import(self, folders, commit=False):
        ids = tuple(folders)
        job = self.workflow.wait(self.workflow.start_import(ImportStart(ids, source_folders=tuple(folders.items()))).job_id, 30)
        if commit:
            self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, f"commit-{job.import_id}"))
        return job

    def test_folder_normalization_rejects_parent_paths(self):
        self.assertEqual(normalize_source_folder("Import\\Wertpapier\\2024\\"), "Import/Wertpapier/2024")
        self.assertIsNone(normalize_source_folder(" / ./ "))
        with self.assertRaises(ValueError):
            normalize_source_folder("Import/../geheim")
        with self.assertRaises(ValueError):
            ImportStart(("a",), source_folders=(("b", "Import"),))

    def test_core_counts_per_folder_roll_up_to_parents_and_pages_files(self):
        first, second, third = self._document(1), self._document(2, "2,00"), self._document(3, "3,00")
        self._import({first: "Import/Finanzreports/2026"}, commit=True)
        self._import({second: "Import/Finanzreports/2026", third: "Import/Wertpapier"})
        legacy = self._document(4, "4,00")
        self.workflow.wait(self.workflow.start_import(ImportStart((legacy,))).job_id, 30)

        page = self.workflow.list_import_folders()
        folders = {item.folder: item for item in page.items}
        self.assertEqual([item.folder for item in page.items],
                         ["Import", "Import/Finanzreports", "Import/Finanzreports/2026", "Import/Wertpapier", None])
        self.assertEqual((folders["Import"].file_count, folders["Import"].direct_count, folders["Import"].committed, folders["Import"].open),
                         (3, 0, 1, 2), "Elternordner summiert Unterordner")
        self.assertEqual((folders["Import/Finanzreports/2026"].depth, folders["Import/Finanzreports/2026"].name), (2, "2026"))
        self.assertEqual((folders[None].name, folders[None].file_count), ("Ordner unbekannt", 1))

        files = self.workflow.list_import_folder_files("Import/Finanzreports/2026", None, 1)
        self.assertEqual(len(files.items), 1)
        rest = self.workflow.list_import_folder_files("Import/Finanzreports/2026", files.next_cursor, 1)
        self.assertEqual({files.items[0].name, rest.items[0].name}, {"report-1.pdf", "report-2.pdf"})
        self.assertIsNone(rest.next_cursor)
        self.assertEqual(self.workflow.list_import_folder_files("Import", None, 10).items, (), "nur direkte Dateien")
        with self.assertRaises(ApplicationError):
            self.workflow.list_import_folder_files("../x")

        # 30.11.2026: erste Dateiseite aller Ordner mit einer Abfrage – gleiche Seiten und Folgecursor wie je Ordner.
        for limit in (1, 50):
            batch = {value.folder: value for value in self.workflow.list_import_folder_first_files(limit)}
            self.assertEqual(set(batch), {"Import/Finanzreports/2026", "Import/Wertpapier", None}, "nur Ordner mit direkten Dateien")
            for folder, value in batch.items():
                self.assertEqual(value, self.workflow.list_import_folder_files(folder, None, limit), (folder, limit))
        self.assertIsNotNone(self.workflow.list_import_folder_first_files(1)[0].next_cursor or
                             self.workflow.list_import_folder_first_files(1)[1].next_cursor, "Ordner mit zwei Dateien hat Folgeseite")

    def test_batch_start_stores_folders_and_imports_page_shows_folders_by_default(self):
        ids = []
        for number, name in ((5, "a.pdf"), (6, "b.pdf")):
            response = self.client.post("/documents", base_url=BASE_URL, headers=HEADERS, content_type="multipart/form-data",
                                        data={"_csrf_token": self.token, "pdf": (BytesIO(make_text_pdf(REPORT.format(number=number, amount="1,00"))), name)})
            ids.append(response.get_json()["document_id"])
        started = self.client.post("/imports/batch", base_url=BASE_URL, headers=HEADERS, data={
            "_csrf_token": self.token, "document_id": ids,
            "folder_of": [f"{ids[0]}|Import\\Finanzreports", f"{ids[1]}|", "fremd|Import/Andere"]})
        self.assertEqual(started.status_code, 303, started.get_data(as_text=True))
        self.workflow.wait(started.headers["Location"].rsplit("/", 1)[-1], 30)

        html = unescape(self.client.get("/imports", base_url=BASE_URL).get_data(as_text=True))
        self.assertIn('id="import-folders"', html)
        self.assertIn('data-folder="Import/Finanzreports"', html)
        self.assertIn("Ordner unbekannt", html, "Datei ohne Ordner")
        self.assertNotIn("Import/Andere", html, "Ordner fremder Dokumente wird ignoriert")
        folder = html[html.index('data-folder="Import/Finanzreports"'):]
        self.assertIn("a.pdf", folder[:folder.index("</details>")])
        self.assertIn('href="/imports?view=imports&tab=pending"', html)
        self.assertNotIn('id="rollback-selection"', html, "Aktionen nur in der Ansicht nach Import")

        by_import = unescape(self.client.get("/imports?view=imports&tab=pending", base_url=BASE_URL).get_data(as_text=True))
        self.assertIn('id="import-pending-list"', by_import)
        self.assertIn("2 Belege", by_import, "Sammelimporte zeigen die Beleganzahl")
        self.assertIn('id="view-folders"', by_import)
        opened = self.client.get("/imports?open=Import/Finanzreports", base_url=BASE_URL).get_data(as_text=True)
        self.assertRegex(opened, r'data-folder="Import/Finanzreports"[^>]*open')
        page = unescape(self.client.get("/imports/folder?path=Import/Finanzreports", base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("a.pdf", page)
        self.assertNotIn("b.pdf", page)


    def test_start_page_collects_several_folders_as_separate_imports(self):
        home = unescape(self.client.get("/", base_url=BASE_URL).get_data(as_text=True))
        # V10-234: eigener Bereich „Verzeichnis automatisch importieren“ (jede PDF ein eigener Import).
        self.assertIn("Verzeichnis automatisch importieren", home)
        self.assertIn('id="pdf-folder"', home)
        self.assertIn('id="folder-import-submit"', home)
        self.assertIn('id="clear-selection"', home)
        self.assertIn('id="import-results"', home)
        self.assertIn("function importGroups(maxFiles)", home, "Mehrere Gruppen werden nacheinander als eigene Importe gestartet")

    def test_imports_page_starts_background_reparse_and_shows_status(self):
        html = unescape(self.client.get("/imports?view=imports&tab=reparse", base_url=BASE_URL).get_data(as_text=True))
        self.assertIn('id="reparse-box"', html)
        self.assertIn("Ausgewählte Belege in Importvorschau laden", html)
        refused = self.client.post("/imports/reparse", base_url=BASE_URL, headers=HEADERS, data={})
        self.assertEqual(refused.status_code, 403, "Formularschutz")
        started = self.client.post("/imports/reparse", base_url=BASE_URL, headers=HEADERS,
                                   data={"_csrf_token": self.token, "view": "imports", "tab": "reparse"})
        self.assertEqual(started.status_code, 303)
        self.assertIsNone(self.workflow.wait_reparse(30), "ohne ausgewählte Belege startet kein Lauf")
        html = unescape(self.client.get("/imports?view=imports&tab=reparse", base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("Wiederverarbeitung nicht gestartet", html)

    def test_delete_blocked_by_remaining_bookings_offers_rollback_of_the_rest(self):
        job = self._import({self._document(9, "9,00"): "Import/Finanzreports"}, commit=True)
        connection = self.store.connect()
        try:
            with connection:
                connection.execute("UPDATE imports SET status='rolled_back' WHERE import_id=?", (job.import_id,))
        finally:
            connection.close()
        revision = self.workflow.list_imports().data_revision
        response = self.client.post("/imports/delete", base_url=BASE_URL, headers=HEADERS,
                                    data={"_csrf_token": self.token, "delete_id": job.import_id, "expected_data_revision": revision})
        html = unescape(response.get_data(as_text=True))
        self.assertEqual(response.status_code, 409)
        form = html[html.index('id="rollback-remaining"'):]
        self.assertIn(f'name="import_id" value="{job.import_id}"', form[:800])
        self.assertIn("Verbliebene Buchungen zurücknehmen", form[:1200])

if __name__ == "__main__":
    unittest.main()
