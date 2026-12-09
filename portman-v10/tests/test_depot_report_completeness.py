"""Parser 0.11.1 / Auftrag 4.25: Stichtagsübernahme nur bei belegt vollständiger Depotliste."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ExecuteRollback, ImportStart, InstrumentInput,
    RollbackSelection,
)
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


ING_STATEMENT = """ING-DiBa
Jahresdepotauszug
Direkt-Depot Nr.: 1234567890
zum 31.12.2025 abgeschlossene Aufstellung
2,00 Stück BASF SE 50,00 EUR 100,00 EUR
ISIN (WKN): DE000BASF111 (BASF11)
{extra}Gesamtkurswert 100,00 EUR
Anzahl Posten: 1"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class IngStatementSnapshotTests(unittest.TestCase):
    """V10-161 / Parser 0.12.2: ING-Jahresdepotauszug mit belegter Vollständigkeit ist ein übernehmbarer Stichtagsbestand."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING",
            identifiers=(AccountIdentifier("depot_number", "ING", "1234567890"),)), None)
        self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _preview(self, extra=""):
        uploaded = self.workflow.upload_document(DocumentUpload("ing-depotauszug.pdf", make_text_pdf(ING_STATEMENT.format(extra=extra))))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        return job, preview, next(item for item in preview.items if item.report_snapshot is not None)

    def test_complete_ing_statement_is_committed_as_report_snapshot(self, _link):
        job, preview, item = self._preview()
        self.assertEqual(item.handler_id, "jahresdepotauszug")
        self.assertEqual(item.report_snapshot.depot_account_id, self.depot.account_id)
        self.assertTrue(item.report_snapshot.complete, item.missing_fields)
        self.assertEqual(item.missing_fields, ())
        review = self.workflow.get_import_review_state(job.import_id)
        state = next(value for value in review.items if value.candidate_id == item.candidate_id)
        self.assertEqual(state.automatic_action, "accept")
        self.assertTrue(review.commit_ready)
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-statement-commit"))
        self.assertEqual(len(committed.report_snapshot_ids), 1)

    def test_ing_statement_with_unrecognized_position_line_stays_blocked(self, _link):
        job, _preview, item = self._preview("3 Stück UNBEKANNTES LAYOUT\n")
        self.assertFalse(item.report_snapshot.complete)
        self.assertIn("DEPOT_LIST_COMPLETENESS_UNKNOWN", item.missing_codes)
        state = self.workflow.get_import_review_state(job.import_id)
        self.assertFalse(state.commit_ready)
        # Nutzerbefund 20.11.2026: Annehmen war angeboten, die Übernahme lehnte es dann ab – nur „ignorieren“ ist möglich.
        snapshot_state = next(value for value in state.items if value.candidate_id == item.candidate_id)
        self.assertEqual(snapshot_state.allowed_actions, ("ignore",))


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class IngStatementWknTests(unittest.TestCase):
    """Parser 0.13.0 / Auftrag 4.29: belegte WKN neben der ISIN wird übernommen, geprüft und vorgeschlagen."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING",
            identifiers=(AccountIdentifier("depot_number", "ING", "1234567890"),)), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _preview(self):
        uploaded = self.workflow.upload_document(DocumentUpload("ing-depotauszug.pdf", make_text_pdf(ING_STATEMENT.format(extra=""))))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        return job, preview, next(item for item in preview.items if item.report_snapshot is not None)

    def test_unknown_instrument_is_created_with_isin_and_evidenced_wkn(self, _link):
        from portman_v10.web.server import _report_position_create_params
        job, preview, item = self._preview()
        position = item.report_snapshot.positions[0]
        self.assertIsNone(position.instrument_id)
        self.assertEqual((position.security_id, position.security_wkn), ("DE000BASF111", "BASF11"))
        self.assertEqual(_report_position_create_params(position), {"isin": "DE000BASF111", "wkn": "BASF11", "name": "BASF SE"})
        # Unbekanntes Instrument: belegter Bestand wird erst nach ausdrücklicher Annahme übernommen (bestehende Regel).
        accepted = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, accepted.revision, "ing-wkn-create"))
        created = self.store.match_instrument_identifier("ISIN", "standard", "DE000BASF111")
        self.assertEqual(len(created), 1)
        self.assertEqual(self.store.get_instrument(created[0]).wkn, "BASF11")
        self.assertEqual(self.store.match_instrument_identifier("WKN", "standard", "BASF11"), created)

    def test_isin_instrument_without_wkn_is_still_matched(self, _link):
        instrument = self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None)
        _job, _preview, item = self._preview()
        self.assertEqual(item.report_snapshot.positions[0].instrument_id, instrument.instrument_id)
        self.assertNotIn("INSTRUMENT_UNRESOLVED", item.missing_codes)

    def _commit(self, request_id):
        job, preview, item = self._preview()
        state = next(value for value in self.workflow.get_import_review_state(job.import_id).items
                     if value.candidate_id == item.candidate_id)
        if state.decision is None and not state.resolved and "accept" in state.allowed_actions:
            preview = self.workflow.resolve_import_item(
                job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, request_id))
        return job

    def test_existing_isin_instrument_gets_evidenced_wkn_until_rollback(self, _link):
        """Nutzerauftrag 1. Dezember 2026: belegte WKN an vorhandenem Wertpapier ohne WKN nachtragen, mit Herkunft."""
        instrument = self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None)
        job = self._commit("ing-wkn-enrich")
        self.assertEqual(self.store.get_instrument(instrument.instrument_id).wkn, "BASF11")
        self.assertEqual(self.store.match_instrument_identifier("WKN", "standard", "BASF11"), (instrument.instrument_id,))
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "ing-wkn-rollback"))
        self.assertIsNone(self.store.get_instrument(instrument.instrument_id).wkn, "Rücknahme entfernt die nachgetragene WKN")
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM import_contributions WHERE field_name='identifier:WKN'").fetchone()[0], 0)
        finally:
            connection.close()

    def test_evidenced_wkn_owned_by_another_instrument_is_not_added(self, _link):
        instrument = self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None)
        other = self.store.save_instrument(InstrumentInput("Andere AG", "stock", wkn="BASF11"), None)
        job, preview, item = self._preview()
        with self.store.transaction() as connection:
            self.assertEqual(SQLiteStore._record_instrument_wkns(connection, job.import_id, (item,), "2026-12-01T00:00:00+00:00"), 0)
        self.assertIsNone(self.store.get_instrument(instrument.instrument_id).wkn)
        self.assertEqual(self.store.get_instrument(other.instrument_id).wkn, "BASF11")

    def test_stored_wkn_contradicting_document_blocks_snapshot(self, _link):
        self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111", wkn="A0AAAA"), None)
        job, _preview, item = self._preview()
        self.assertIsNone(item.report_snapshot.positions[0].instrument_id)
        self.assertIn("INSTRUMENT_UNRESOLVED", item.missing_codes)
        self.assertFalse(item.report_snapshot.complete)
        self.assertFalse(self.workflow.get_import_review_state(job.import_id).commit_ready)


if __name__ == "__main__":
    unittest.main()
