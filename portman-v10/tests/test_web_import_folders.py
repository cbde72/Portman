"""V10-130: Importübersicht nach Ordnern – relativer Ordner je Beleg, Zähler im Kern, aufklappbare Dateien im Web."""
from concurrent.futures import Future
from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, DocumentUpload, ExecuteRollback, ImportStart, RollbackSelection,
    normalize_source_folder,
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

    def _folder_file(self, name, content):
        response = self.client.post("/imports/folder-file", base_url=BASE_URL, headers=HEADERS, content_type="multipart/form-data",
                                    data={"_csrf_token": self.token, "relative_path": f"Belege/2026/{name}", "pdf": (BytesIO(content), name)})
        return response.get_json()

    def _rollback(self, import_id):
        preview = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        return self.workflow.execute_rollback(ExecuteRollback(preview.plan_id, preview.revision, f"rollback-{import_id}"))

    def _event_count(self):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT count(*) FROM events").fetchone()[0]
        finally:
            connection.close()

    def test_folder_import_accepts_only_what_the_preview_would_commit(self):
        """V10-234: jede PDF ein eigener Import; Ablehnungen stehen im Protokoll und dürfen erneut versucht werden."""
        first = make_text_pdf(REPORT.format(number=5, amount="1,00"))
        accepted = self._folder_file("a.pdf", first)
        self.assertEqual((accepted["status"], accepted["event_count"]), ("accepted", 1), accepted)
        other = self._folder_file("b.pdf", make_text_pdf(REPORT.format(number=6, amount="2,00")))
        self.assertEqual(other["status"], "accepted", other)
        self.assertNotEqual(accepted["import_id"], other["import_id"])
        known = self._folder_file("a.pdf", first)
        self.assertIn("bereits importiert", known["reason"])
        unsupported = self._folder_file("fremd.pdf", make_text_pdf("Speisekarte\nTagessuppe"))
        self.assertIn("Kein verfügbarer Parser", unsupported["reason"])
        broken = self._folder_file("defekt.pdf", b"%PDF-1.4 abgeschnitten")
        self.assertEqual(broken["status"], "rejected", broken)
        self.assertEqual(self._event_count(), 2, "Ablehnungen buchen nichts")
        log = {(item.original_name, item.reason) for item in self.workflow.list_import_rejections(50)}
        self.assertEqual(log, {("a.pdf", known["reason"]), ("fremd.pdf", unsupported["reason"]), ("defekt.pdf", broken["reason"])})

        # Neuere Parserversion: erneute Auswertung ist erlaubt, der vorhandene Vorgang wird nicht doppelt gebucht.
        with patch.object(ImportWorkflow, "new_parser_version_available", return_value=True):
            self._folder_file("a.pdf", first)
        self.assertEqual(self._event_count(), 2)

    def test_folder_import_leaves_open_decisions_to_the_user(self):
        """Prüfpflichtig (Konto unbekannt) wird abgelehnt und hinterlässt keine offene Vorschau; Information bucht nichts."""
        unknown = make_text_pdf(REPORT.format(number=5, amount="1,00").replace("DE00000000000000000001", "DE00000000000000000002"))
        for _attempt in range(2):  # der abgelehnte Beleg blockiert keinen neuen Versuch
            result = self._folder_file("offen.pdf", unknown)
            self.assertEqual(result["status"], "rejected", result)
            self.assertIn("„Übernehmen“ in der Vorschau deaktiviert", result["reason"])
        information = self._folder_file("info.pdf", make_text_pdf(
            "comdirect\nSteuerliche Behandlung: Vorabpauschale\nVorabpauschale EUR 5,00\nIBAN DE00000000000000000001\nDepotnummer: 123456"))
        self.assertIn(information["status"], ("accepted", "rejected"))
        self.assertEqual(self._event_count(), 0, information)

    def test_folder_import_can_be_retried_after_abort_and_rolled_back_singly(self):
        content = make_text_pdf(REPORT.format(number=5, amount="1,00"))
        with patch.object(ImportWorkflow, "commit_import", side_effect=RuntimeError("Abbruch")):
            aborted = self._folder_file("a.pdf", content)
        self.assertEqual((aborted["status"], self._event_count()), ("rejected", 0))
        accepted = self._folder_file("a.pdf", content)
        self.assertEqual(accepted["status"], "accepted", accepted)
        other = self._folder_file("b.pdf", make_text_pdf(REPORT.format(number=6, amount="2,00")))
        self._rollback(accepted["import_id"])
        self.assertEqual(self._event_count(), 1, "nur der gewählte Import ist zurückgenommen")
        self.assertIsNotNone(self.workflow.get_commit_report(other["import_id"]))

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
        self.assertIn('id="recent-imports"', html)
        self.assertLess(html.index('data-folder="Import"'), html.index('data-folder="Import/Finanzreports"'), "Unterordner im Elternordner")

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
        # V10-234: eigener Bereich „Ordnerimport“ (jede PDF ein eigener Import).
        self.assertIn(">Ordnerimport</h2>", home)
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

    def test_all_documents_are_reparsed_with_one_button(self):
        """V10-487: ein Knopf für alle übernommenen Belege; Fortschritt, Ergebnis und Sperre während des Laufs."""
        def page():
            return unescape(self.client.get("/imports?view=imports&tab=reparse", base_url=BASE_URL).get_data(as_text=True))

        def start(**data):
            return self.client.post("/imports/reparse-all", base_url=BASE_URL, headers=HEADERS, data=data)

        self.assertEqual(start().status_code, 403, "Formularschutz")
        self.assertEqual(start(_csrf_token=self.token).status_code, 303)
        self.assertIn("Nachauswertung nicht gestartet", page(), "ohne übernommene Belege")
        self._import({self._document(9, "9,00"): "Import/Finanzreports", self._document(8, "8,00"): "Import"}, commit=True)
        before = self.store.list_events() if hasattr(self.store, "list_events") else None
        self.assertEqual(start(_csrf_token=self.token).status_code, 303)
        run = self.workflow.wait_reparse(60)
        self.assertEqual((run.status, run.processed, run.document_count), ("completed", 2, 2))
        html = page()
        self.assertIn("2 von 2 Belegen", html)
        self.assertNotIn(": keine Ergänzung nötig", html, "unveränderte Belege füllen die Seite nicht")
        self.assertIn('id="reparse-box"', html)
        if before is not None:
            self.assertEqual(self.store.list_events(), before)
        self.store.create_reparse_run("offen", "1", 10)
        self.store.update_reparse_run("offen", 5, {})
        html = page()
        self.assertIn("5 von 10 Belegen (50 %)", html)
        self.assertIn("Nachauswertung läuft …", html)
        self.assertNotIn('id="reparse-box"', html)
        finished, self.workflow._reparse_future = self.workflow._reparse_future, Future()  # Lauf ist wirklich noch unterwegs
        start(_csrf_token=self.token)
        self.assertIn("läuft bereits", page())
        self.workflow._reparse_future = finished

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
