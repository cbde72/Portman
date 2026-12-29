"""V10-165: Deka-Quartalsbericht als belegter Stichtagsbestand (synthetische Belege, keine echten Depotdaten)."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ExecuteRollback, ImportStart, InstrumentInput, RollbackSelection,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ISIN = "DE000A0AAAA0"
OVERVIEW = f"""Deka
Quartalsbericht per 31.03.2026
Depot: 12345678
Depotübersicht
{ISIN} 01 Musterfonds 100,00 +0,00
{ISIN} 02 Musterfonds 50,00 +0,00
Gesamt in EUR 150,00 +0,00
"""
TURNOVER = f"""Umsatzübersicht
ISIN: {ISIN} Unterdepot: 01
Bestand am 31.03.2026 100,00 10,000 10,000
Bewertung mit dem Rücknahmepreis vom 31.03.2026
ISIN: {ISIN} Unterdepot: 02
Bestand am 31.03.2026 50,00 10,000 5,000
Bewertung mit dem Rücknahmepreis vom 31.03.2026
"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class DekaReportSnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "Deka Depot", "position", "depot", "Deka Investments",
            identifiers=(AccountIdentifier("depot_number", "deka investments", "12345678"),)), None)
        self.fund = self.store.save_instrument(InstrumentInput("Musterfonds", "fund", isin=ISIN), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self, name, pages):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf("".join(pages))))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        item = next(value for value in preview.items if value.report_snapshot is not None)
        state = next(value for value in self.workflow.get_import_review_state(job.import_id).items if value.candidate_id == item.candidate_id)
        return job, preview, item, state

    def _holding(self):
        holdings = self.store.get_depot_holdings(date(2026, 3, 31), (self.depot.account_id,)).items
        return {value.instrument_id: (value.status, value.report_quantity) for value in holdings}

    def test_subdepots_of_same_fund_are_summed_and_rolled_back(self, _link):
        job, preview, item, state = self._import("deka-q1.pdf", (OVERVIEW, TURNOVER))
        self.assertTrue(item.report_snapshot.complete, item.missing_fields)
        self.assertEqual(len(item.report_snapshot.positions), 2)
        self.assertEqual(state.automatic_action, "accept")
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "deka-q1"))
        self.assertEqual(len(report.report_snapshot_ids), 1)
        self.assertEqual(self._holding(), {self.fund.instrument_id: ("reported", RationalAmount.from_decimal("15"))})

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-deka-q1"))
        self.assertEqual({key: value for key, value in self._holding().items() if value[1] is not None}, {})

    def test_unverified_subdepot_quantity_blocks_snapshot(self, _link):
        # Unterdepot 02 ohne Bestandszeile: Stückzahl unbekannt → kein stiller Teilbestand.
        partial = TURNOVER.split("ISIN: " + ISIN + " Unterdepot: 02")[0]
        _job, _preview, item, state = self._import("deka-teil.pdf", (OVERVIEW, partial))
        self.assertFalse(item.report_snapshot.complete)
        self.assertNotIn("accept", state.allowed_actions)
