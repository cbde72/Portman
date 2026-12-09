"""Nutzerwunsch 14. November 2026: Einlesedauer je Import in Importliste und Importseite."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, DocumentUpload, ImportStart, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore, _elapsed_seconds
from portman_v10.web.server import _duration_text, create_app
from synthetic_pdf import make_text_pdf

PURCHASE_TEXT = """comdirect
Wertpapierkauf
Depotnummer: 123456
Stk. 0,125 Fonds DE0008474511
Provision EUR 1,50
Zu Ihren Lasten EUR 126,50
Valuta 01.07.2026
DE00 0000 0000 0000 0000 01"""


class ImportDurationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        data_dir = Path(self.temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                             identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.store.save_account(AccountInput("Depot", "position", "depot", "comdirect",
                                             identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)

    def _import(self):
        document = self.workflow.upload_document(DocumentUpload("kauf.pdf", make_text_pdf(PURCHASE_TEXT))).document
        job = self.workflow.start_import(ImportStart((document.document_id,)))
        return self.workflow.wait(job.job_id, timeout=30)

    def _finished_at(self, job_id):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT read_finished_at FROM import_jobs WHERE job_id=?", (job_id,)).fetchone()[0]
        finally:
            connection.close()

    def test_duration_is_recorded_once_and_listed(self):
        job = self._import()
        self.assertEqual(job.state, "needs_review")
        self.assertIsNotNone(job.read_seconds)
        self.assertGreaterEqual(job.read_seconds, 0)
        listed = next(item for item in self.workflow.list_imports().items if item.job_id == job.job_id)
        self.assertEqual(listed.read_seconds, job.read_seconds)
        finished = self._finished_at(job.job_id)
        # Späteres erneutes Speichern des Jobs (z. B. bei der Übernahme) verändert den Abschlusszeitpunkt nicht.
        later = replace(job, revision=job.revision + 1)
        self.store.save_import_progress(later, (), None, self.workflow.get_import_preview(job.import_id).data_revision)
        self.assertEqual(self._finished_at(job.job_id), finished)

    def test_import_list_and_job_page_show_duration(self):
        job = self._import()
        client = create_app(self.workflow).test_client()
        listing = client.get("/imports?view=imports").get_data(as_text=True)
        self.assertIn("<th>Dauer</th>", listing)
        self.assertIn(_duration_text(job.read_seconds), listing)
        page = client.get(f"/jobs/{job.job_id}", follow_redirects=True).get_data(as_text=True)
        self.assertIn(f"Einlesedauer {_duration_text(job.read_seconds)}", page)

    def test_duration_formatting_and_unknown_values(self):
        self.assertEqual(_duration_text(None), "")
        self.assertEqual(_duration_text(53), "53 s")
        self.assertEqual(_duration_text(125), "2 min 05 s")
        self.assertEqual(_duration_text(3720), "1 h 02 min")
        self.assertIsNone(_elapsed_seconds("2026-11-14T19:00:00+01:00", None))
        self.assertIsNone(_elapsed_seconds("2026-11-14T19:00:00+01:00", "2026-11-14T18:59:00+01:00"))
        self.assertEqual(_elapsed_seconds("2026-11-14T19:00:00+01:00", "2026-11-14T19:00:53.4+01:00"), 53)


if __name__ == "__main__":
    unittest.main()
