"""V10-208: Parser-Buchungsart je Geldposition speichern, per Nachauswertung nachtragen und in der Brücke nutzen."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ExecuteRollback, ImportStart,
    InstrumentInput, RollbackSelection,
)
from portman_v10.domain.performance import EventFacts, classify_event
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.preview_codec import encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

COMDIRECT_BUY = """comdirect
Wertpapierkauf
Depotnummer: 123456
Stk. 0,125 Fonds DE0008474511
Provision EUR 1,50
Zu Ihren Lasten EUR 126,50
Valuta 01.07.2026
DE00 0000 0000 0000 0000 01"""


class CashMovementTypeRulesTest(unittest.TestCase):
    def test_recorded_type_decides_before_fallback_rules_but_after_manual_classification(self):
        base = dict(kind="CASH_BOOKING", cash_sign=1, has_stock=False, attributed=True, sale_document=False,
                    dividend_reversal=False, has_fee=False, has_tax=False, has_income_detail=False, classification=None)
        self.assertEqual(classify_event(EventFacts(**base)), ("neutral", "untyped_security_credit"))
        self.assertEqual(classify_event(EventFacts(**base, movement_types=frozenset({"DIVIDEND_CREDIT"}))), ("income", None))
        self.assertEqual(classify_event(EventFacts(**base | {"cash_sign": -1}, movement_types=frozenset({"SECURITY_BUY"})))[0], "buy")
        self.assertEqual(classify_event(EventFacts(**base, movement_types=frozenset({"SECURITY_SELL"})))[0], "sell")
        self.assertEqual(classify_event(EventFacts(**base | {"attributed": False}, movement_types=frozenset({"TRANSFER"}))),
                         ("neutral", None), "belegte Überweisung ist eingeordnet, kein Hinweis")
        self.assertEqual(classify_event(EventFacts(**base | {"classification": "internal_transfer"},
                                                   movement_types=frozenset({"DIVIDEND_CREDIT"})))[0], "neutral",
                         "manuelle Einordnung hat Vorrang")
        self.assertEqual(classify_event(EventFacts(**base, movement_types=frozenset({"DIVIDEND_CREDIT", "SECURITY_SELL"}))),
                         ("neutral", "untyped_security_credit"), "widersprüchliche Arten → Ersatzregeln")


class CashMovementTypeStorageTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("comdirect Giro", "cash", "checking", "comdirect", "EUR", identifiers=(
            AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.store.save_account(AccountInput("comdirect Depot", "position", "depot", "comdirect", identifiers=(
            AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _commit_buy(self):
        uploaded = self.workflow.upload_document(DocumentUpload("kauf.pdf", make_text_pdf(COMDIRECT_BUY)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item, = preview.items
        candidate = replace(item, review_status="complete_candidate", missing_fields=(), disposition="unclassified",
                            movements=tuple(replace(value, account_assignment="exact_identifier") for value in item.movements))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(candidate,))))
        preview = self.workflow.get_import_preview(job.import_id)
        updated = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(candidate.candidate_id, "accept", candidate_revision=candidate.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, updated.revision, "buy-commit"))
        return job.import_id

    def _types(self):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT p.amount_decimal,t.movement_type,t.source_kind FROM position_cash_types t "
                                      "JOIN positions p ON p.position_id=t.position_id").fetchall()
        finally:
            connection.close()

    def test_commit_stores_type_reparse_fills_missing_and_rollback_removes_it(self):
        import_id = self._commit_buy()
        self.assertEqual([tuple(row) for row in self._types()], [("-126.5", "SECURITY_BUY", "import")])

        with self.store.transaction() as connection:
            connection.execute("DELETE FROM position_cash_types")  # Stand vor V10-208
        self.workflow.start_reparse()
        run = self.workflow.wait_reparse(30)
        self.assertEqual(run.status, "completed")
        self.assertEqual(dict(run.counts).get("Buchungsart ergänzt"), 1, run.counts)
        self.assertEqual([tuple(row) for row in self._types()], [("-126.5", "SECURITY_BUY", "reparse")])
        self.workflow.start_reparse()
        again = dict(self.workflow.wait_reparse(30).counts)
        self.assertEqual(again.get("Buchungsart bereits gleich"), 1, again)
        self.assertNotIn("Buchungsart ergänzt", again)

        plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "buy-rollback"))
        self.assertEqual(self._types(), [], "Buchungsart verschwindet mit der zurückgenommenen Position")

    def test_rollback_removes_types_of_the_import_even_when_the_position_survives(self):
        """Prüfbefund C: Eine Zeile des zurückgenommenen Imports darf eine spätere Angabe nicht blockieren."""
        from datetime import date
        from portman_v10.application.contracts import OpeningBalanceInput
        from portman_v10.domain.values import ExactValue

        giro = next(item for item in self.store.list_accounts(None, 50).items if item.kind == "cash")
        self.store.record_opening(OpeningBalanceInput("start-giro", giro.account_id, date(2025, 12, 31), "EUR", ExactValue("100")))
        import_id = self._commit_buy()
        with self.store.transaction() as connection:
            position_id = connection.execute("SELECT position_id FROM positions WHERE currency='EUR' AND event_id IN "
                                             "(SELECT event_id FROM opening_entries)").fetchone()[0]
            connection.execute("INSERT INTO position_cash_types(position_id,movement_type,import_id,document_id,source_kind,recorded_at) "
                               "VALUES(?,'DEPOSIT',?,NULL,'import','2026-01-01T00:00:00+00:00')", (position_id, import_id))
        plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "buy-rollback"))
        connection = self.store.connect()
        try:
            self.assertIsNotNone(connection.execute("SELECT 1 FROM positions WHERE position_id=?", (position_id,)).fetchone())
            self.assertEqual(connection.execute("SELECT count(*) FROM position_cash_types WHERE import_id=?",
                                                (import_id,)).fetchone()[0], 0)
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
