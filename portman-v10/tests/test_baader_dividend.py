"""V10-141: Baader-Dividende nur als Zweitbeleg einer tatsächlichen Kontobuchung, sonst offener Beleg; Storno gesperrt.

Synthetische Belege; keine echten Depot- oder Kontodaten.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, ConflictDecision, DocumentUpload, ExecuteRollback,
    ImportStart, InstrumentInput, RollbackSelection,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf


def baader_dividend(storno: bool = False) -> str:
    return ("Baader Bank\nDepot-Nr.: 1234567\nDividendenabrechnung\n" + ("STORNO\n" if storno else "") +
            "Referenz-Nr.: 555111\nNominale ISIN: US0378331005 WKN: 865985\nSTK 10,000 Muster Inc.\n"
            "Quellensteuer EUR 0,30\nZahltag: 15.05.2026\nZu Gunsten Konto 7654321 Valuta: 15.05.2026 EUR 1,70\n")


class BaaderDividendTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        cash = self.store.save_account(AccountInput(
            "Baader Verrechnungskonto", "cash", "settlement", "Baader Bank", currency="EUR",
            identifiers=(AccountIdentifier("account_number", "baader bank", "7654321"),)), None)
        self.store.save_account(AccountInput(
            "Baader Depot", "position", "depot", "Baader Bank", reference_account_id=cash.account_id,
            identifiers=(AccountIdentifier("depot_number", "baader bank", "1234567"),)), None)
        self.store.save_instrument(InstrumentInput("Muster Inc.", "stock", isin="US0378331005"), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _preview(self, text, name="baader-div.pdf"):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        return job, self.workflow.get_import_preview(job.import_id)

    def _counts(self):
        connection = self.store.connect()
        try:
            return tuple(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                         for table in ("events", "positions", "document_assignments"))
        finally:
            connection.close()

    def test_without_account_booking_the_dividend_is_parked_without_movement(self):
        job, preview = self._preview(baader_dividend())
        item, = preview.items
        self.assertNotIn("HANDLER_NOT_RELEASED", item.missing_codes)
        self.assertEqual(self.store.preview_auto_action(item), ("park", None))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-div"))
        self.assertEqual(self._counts(), (0, 0, 1), "keine Buchung, ein offener Beleg")
        self.assertEqual(len(self.workflow.list_document_assignments("open").items), 1)
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "baader-div-rollback"))
        self.assertEqual(self._counts(), (0, 0, 0), "Rücknahme räumt den offenen Beleg ab")

    def test_explicit_accept_never_books_expected_cash(self):
        job, preview = self._preview(baader_dividend())
        item, = preview.items
        try:
            updated = self.workflow.resolve_import_item(
                job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
            self.workflow.commit_import(CommitImport(job.import_id, updated.revision, "baader-div-accept"))
        except ApplicationError:
            pass
        connection = self.store.connect()
        try:
            cash_positions = connection.execute("SELECT count(*) FROM positions WHERE currency IS NOT NULL").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(cash_positions, 0, "erwartete Gutschrift erzeugt nie eine Geldposition")

    def test_same_document_again_is_not_parked_twice(self):
        job, preview = self._preview(baader_dividend())
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-div-1"))
        job, preview = self._preview(baader_dividend(), "baader-div-kopie.pdf")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-div-2"))
        self.assertEqual(len(self.workflow.list_document_assignments("open").items), 1)

    def test_reversal_without_origin_stays_blocked(self):
        _job, preview = self._preview(baader_dividend(storno=True), "baader-storno.pdf")
        item, = preview.items
        self.assertEqual(item.kind, "REVERSAL")
        self.assertEqual(item.review_status, "needs_review")
        self.assertIn("HANDLER_NOT_RELEASED", item.missing_codes)
        self.assertNotEqual(self.store.preview_auto_action(item)[0], "park")


if __name__ == "__main__":
    unittest.main()
