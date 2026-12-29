"""V10-166: FNZ-Depotauszug wird nur mit ausgewiesenem Datum und bestätigter Summe übernommen."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, InstrumentInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

REPORT = """FNZ Bank SE
Depotauszug-Nr. 87
Depotauszug für Ihr finvesto Depot bei der FNZ Bank
Stichtag: 31.10.2026
Depot-Nr. 12345678901
Bestand Depotpositionen
02 DE0008474511 5,600 100,0000 USD 29.09.2026 1,0000 560,00 EUR
Depotgesamtwert {total} EUR
"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class FnzDepotSnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "FNZ Depot", "position", "depot", "FNZ Bank",
            identifiers=(AccountIdentifier("depot_number", "fnz bank", "12345678901"),)), None)
        self.instrument = self.store.save_instrument(InstrumentInput("Beispielfonds", "fund", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _preview(self, total):
        uploaded = self.workflow.upload_document(DocumentUpload("fnz-depotauszug.pdf",
                                                                make_text_pdf(REPORT.format(total=total))))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        return job, self.workflow.get_import_preview(job.import_id)

    def test_explicit_report_date_and_matching_total_are_committed(self, _link):
        job, preview = self._preview("560,00")
        item = next(value for value in preview.items if value.report_snapshot is not None)
        self.assertEqual(item.handler_id, "depotauszug")
        self.assertEqual(item.report_snapshot.as_of, date(2026, 10, 31))
        self.assertTrue(item.report_snapshot.complete, item.missing_fields)
        self.assertEqual(item.report_snapshot.positions[0].price_date, date(2026, 9, 29))
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-depot-report"))
        self.assertEqual(len(committed.report_snapshot_ids), 1)
        holding = self.workflow.get_depot_holdings(date(2026, 10, 31), (self.depot.account_id,)).items[0]
        self.assertEqual((holding.report_quantity.to_storage_text(), holding.market_value),
                         ("28/5", ExactValue("560")))

    def test_mismatching_total_blocks_snapshot_acceptance(self, _link):
        job, preview = self._preview("561,00")
        item = next(value for value in preview.items if value.report_snapshot is not None)
        self.assertFalse(item.report_snapshot.complete)
        self.assertIn("DEPOT_LIST_COMPLETENESS_UNKNOWN", item.missing_codes)
        self.assertFalse(self.workflow.get_import_review_state(job.import_id).commit_ready)


if __name__ == "__main__":
    unittest.main()
