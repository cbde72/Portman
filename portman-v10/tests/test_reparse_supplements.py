"""Nachauswertung nach Parser-Update: fehlende Steuerbeträge ergänzen; bisher abgelehnte Belege erneut einlesen."""
from datetime import date
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountInput, DocumentUpload, ImportStart, PreviewComponent, PreviewItem
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"


def tax(amount):
    return PreviewComponent("tax", "CAPITAL_GAINS_TAX", ExactValue(amount), "EUR", "explanatory")


class ReparseSupplementTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank", "EUR"), None)
        self.store.save_event(PersistedEventInput(EventInput("div", "DIVIDEND", date(2022, 8, 4)), (
            PositionInput("div-cash", giro.account_id, date(2022, 8, 4), "EUR", ExactValue("0.67")),)))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('imp','2022-08-05T00:00:00+00:00','committed',1)")
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('doc',?,'ertrag.pdf','ertrag.pdf','2022-08-05T00:00:00+00:00')", ("c" * 64,))
            connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
                               "VALUES('ev','imp','div','doc','import','event','evidence','link','[\"cand-1\"]','2022-08-05T00:00:00+00:00')")

    def _item(self, *components):
        return PreviewItem("cand-1", "DIVIDEND", "complement", (), (), (), (), None, components=components)

    def _taxes(self):
        connection = self.store.connect()
        try:
            return sorted(row[0] for row in connection.execute(
                "SELECT amount_decimal FROM event_components WHERE event_id='div' AND component_type='tax'"))
        finally:
            connection.close()

    def test_missing_tax_amounts_are_added_once_and_known_values_stay(self):
        counts = self.store.enrich_document_from_reparse("imp", "doc", (self._item(tax("0.07"), tax("0.07")),))
        self.assertEqual(counts.get("Steuerbeträge ergänzt"), 2, counts)
        self.assertEqual(self._taxes(), ["0.07", "0.07"], "KapSt je Depotinhaber")
        again = self.store.enrich_document_from_reparse("imp", "doc", (self._item(tax("0.07"), tax("0.07")),))
        self.assertNotIn("Steuerbeträge ergänzt", again)
        self.assertNotIn("abweichende bekannte Steuerbeträge (unverändert)", again)
        differing = self.store.enrich_document_from_reparse("imp", "doc", (self._item(tax("0.10")),))
        self.assertEqual(differing.get("abweichende bekannte Steuerbeträge (unverändert)"), 1)
        self.assertEqual(self._taxes(), ["0.07", "0.07"], "vorhandene Werte bleiben")
        connection = self.store.connect()
        try:
            origins = connection.execute("SELECT count(*) FROM import_contributions WHERE import_id='imp' AND field_name LIKE 'component:%' "
                                         "AND action='create'").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(origins, 2, "Herkunft = ursprünglicher Import, damit die Rücknahme sie entfernt")

    def test_unsupported_documents_are_listed_counted_and_can_be_reimported(self):
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        upload = workflow.upload_document(DocumentUpload("unbekannt.pdf", make_text_pdf("Irgendein Schreiben ohne bekannte Belegart")))
        job = workflow.wait(workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 30)
        with self.store.transaction() as connection:
            connection.execute("UPDATE imports SET status='committed' WHERE import_id=?", (job.import_id,))
        listed = workflow.list_unsupported_documents()
        self.assertEqual([item.document_id for item in listed], [upload.document.document_id])
        self.assertEqual(workflow.count_unsupported_documents(), 1, "Zähler ohne Metadaten je Beleg, gleiche Auswahl")
        workflow.start_reparse()
        run = workflow.wait_reparse(60)
        self.assertNotIn("bisher abgelehnt, jetzt erkannt (erneut einlesen)", dict(run.counts), "weiterhin unbekannt")
        client = create_app(workflow, profile="test-web").test_client()
        page = client.get("/imports", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("1 gespeicherte Beleg wurde bisher als „nicht unterstützt“ abgelehnt", page)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)
        response = client.post("/imports/reimport-unsupported", base_url=BASE_URL, headers={"Origin": BASE_URL},
                               data={"_csrf_token": token})
        self.assertEqual(response.status_code, 303)
        self.assertIn("/jobs/", response.headers["Location"])

    def test_document_recognized_only_in_a_discarded_preview_is_offered_again(self):
        """Nutzerbefund 20.11.2026: verworfene Vorschau darf abgelehnte Belege nicht dauerhaft ausblenden."""
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        upload = workflow.upload_document(DocumentUpload("spaeter-erkannt.pdf", make_text_pdf("Schreiben ohne bekannte Belegart")))
        job = workflow.wait(workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 30)
        with self.store.transaction() as connection:
            connection.execute("UPDATE imports SET status='committed' WHERE import_id=?", (job.import_id,))
        later = workflow.wait(workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 30)
        with self.store.transaction() as connection:  # wie nach einem Parser-Update: jetzt erkannt
            connection.execute("UPDATE import_job_documents SET status='information' WHERE job_id=?", (later.job_id,))
        self.assertEqual(workflow.list_unsupported_documents(), (), "offene Vorschau zählt als erkannt")
        self.assertEqual(workflow.count_unsupported_documents(), 0)
        with self.store.transaction() as connection:
            connection.execute("UPDATE imports SET status='cancelled' WHERE import_id=?", (later.import_id,))
        self.assertEqual([item.document_id for item in workflow.list_unsupported_documents()], [upload.document.document_id])


if __name__ == "__main__":
    unittest.main()
