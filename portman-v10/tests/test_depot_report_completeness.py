"""Parser 0.11.1 / Auftrag 4.25: Stichtagsübernahme nur bei belegt vollständiger Depotliste."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, DocumentUpload, ImportStart, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

REPORT = """comdirect
Finanzreport Nr. 7 per 31.01.2026
Depotnummer: 123456
Depot
A1JX52 / Girosammelverwahrung
Muster ETF Welt
2,000 10,25 EUR 20,50
+0,00
15,00 +5,50
Depotgesamtwert {total} EUR"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class DepotReportCompletenessTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "comdirect Depot", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.store.save_instrument(InstrumentInput("Muster ETF Welt", "fund", wkn="A1JX52"), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _snapshot_item(self, total):
        uploaded = self.workflow.upload_document(DocumentUpload(f"report-{total}.pdf", make_text_pdf(REPORT.format(total=total))))
        job = self.workflow.wait(self.workflow.start_import(
            ImportStart((uploaded.document.document_id,), account_hint=self.depot.account_id)).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        return next(item for item in preview.items if item.report_snapshot is not None)

    def test_matching_total_makes_snapshot_acceptable(self, _link):
        item = self._snapshot_item("20,50")
        self.assertTrue(item.report_snapshot.complete)
        self.assertNotIn("DEPOT_LIST_COMPLETENESS_UNKNOWN", item.missing_codes)

    def test_total_mismatch_blocks_snapshot_as_unproven_list(self, _link):
        item = self._snapshot_item("25,50")
        self.assertFalse(item.report_snapshot.complete)
        self.assertIn("DEPOT_LIST_COMPLETENESS_UNKNOWN", item.missing_codes)
        self.assertEqual(item.review_status, "needs_review")


if __name__ == "__main__":
    unittest.main()
