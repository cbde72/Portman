"""V10-144: Baader-Quartalsaufstellung/-Jahresdepotauszug als belegter Stichtagsbestand (synthetische Belege)."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ExecuteRollback, ImportStart, InstrumentInput,
    RollbackSelection,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

QUARTER = """Baader Bank AG
Depot-Nr.: 1234567890
Quartalsaufstellung
MIFID II per 30.06.2026
Aktien und aktienähnliche
Stück 10 WKN: BASF11 EUR 50,000 500,00 EUR
ISIN: DE000BASF111
BASF SE
Stück 4 WKN: 716460 EUR 100,000 400,00 EUR
ISIN: DE0007164600
SAP SE
Depotwert 900,00 EUR
"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class BaaderReportSnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "finanzen.net zero Depot", "position", "depot", "Baader Bank",
            identifiers=(AccountIdentifier("depot_number", "baader bank", "1234567890"),)), None)
        self.basf = self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None)
        self.sap = self.store.save_instrument(InstrumentInput("SAP SE", "stock", isin="DE0007164600"), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self, name, text=QUARTER):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        item = next(value for value in preview.items if value.report_snapshot is not None)
        state = next(value for value in self.workflow.get_import_review_state(job.import_id).items if value.candidate_id == item.candidate_id)
        return job, preview, item, state

    def _holdings(self):
        holdings = self.store.get_depot_holdings(date(2026, 6, 30), (self.depot.account_id,)).items
        return {value.instrument_id: (value.status, value.report_quantity) for value in holdings}

    def test_complete_quarter_statement_is_accepted_stored_once_and_rolled_back(self, _link):
        job, preview, item, state = self._import("baader-q2.pdf")
        self.assertEqual(item.handler_id, "quartalsaufstellung")
        self.assertTrue(item.report_snapshot.complete, item.missing_fields)
        self.assertEqual((item.report_snapshot.depot_account_id, item.report_snapshot.as_of), (self.depot.account_id, date(2026, 6, 30)))
        self.assertEqual(state.automatic_action, "accept")
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-q2"))
        self.assertEqual(len(report.report_snapshot_ids), 1)
        self.assertEqual(report.created_event_ids, ())  # Bestandsstand, keine Buchung
        expected = {self.basf.instrument_id: ("reported", RationalAmount.from_decimal("10")),
                    self.sap.instrument_id: ("reported", RationalAmount.from_decimal("4"))}
        self.assertEqual(self._holdings(), expected)

        # Wiederimport desselben Belegs verknüpft denselben Stand, keine zweite Zählung.
        job2, preview2, _item, _state = self._import("baader-q2-kopie.pdf")
        self.workflow.commit_import(CommitImport(job2.import_id, preview2.revision, "baader-q2-again"))
        self.assertEqual(self._holdings(), expected)

        # Rücknahme beider Importe entfernt den Stand vollständig.
        for import_id in (job2.import_id, job.import_id):
            plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, f"rollback-{import_id}"))
        self.assertEqual({key: value for key, value in self._holdings().items() if value[1] is not None}, {})

    def test_incomplete_list_and_unknown_instrument_are_not_taken_over_silently(self, _link):
        # Positionssumme ≠ Depotwert: der Parser lehnt den Beleg ab, es entsteht kein übernehmbarer Bestand.
        mismatch = QUARTER.replace("Depotwert 900,00 EUR", "Depotwert 950,00 EUR")
        uploaded = self.workflow.upload_document(DocumentUpload("baader-falsch.pdf", make_text_pdf(mismatch)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual([value for value in preview.items if value.report_snapshot is not None], [])
        self.assertNotEqual(preview.documents[0].status, "parsed")

        unknown = QUARTER.replace("ISIN: DE0007164600\nSAP SE", "ISIN: DE0005190003\nBMW AG")
        job, preview, item, state = self._import("baader-unbekannt.pdf", unknown)
        bmw = next(position for position in item.report_snapshot.positions if position.security_id == "DE0005190003")
        self.assertIsNone(bmw.instrument_id)
        self.assertNotEqual(state.automatic_action, "accept")
        self.assertIn("accept", state.allowed_actions)
        decided = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        report = self.workflow.commit_import(CommitImport(job.import_id, decided.revision, "baader-unbekannt"))
        self.assertEqual(len(report.report_snapshot_ids), 1)
        self.assertEqual(len(self.store.match_instrument_identifier("ISIN", "standard", "DE0005190003")), 1)
