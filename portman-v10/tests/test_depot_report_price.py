from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, ConflictDecision, DocumentUpload, ErrorCode, ExecuteRollback, ImportStart,
    InstrumentInput, RollbackSelection,
)
from portman_v10.domain.values import ExactValue
from portman_v10.domain.rational import RationalAmount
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
Depotgesamtwert 20,50 EUR"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class DepotReportPriceTests(unittest.TestCase):
    """V10-98: letzter Kurs und Kursdatum laut Finanzreport werden beim Import gelesen und am Bestand geliefert."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "comdirect Depot", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.instrument = self.store.save_instrument(InstrumentInput("Muster ETF Welt", "fund", wkn="A1JX52"), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import_report(self, name, request_id):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(REPORT)))
        job = self.workflow.wait(self.workflow.start_import(
            ImportStart((uploaded.document.document_id,), account_hint=self.depot.account_id)).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        snapshot = next(item for item in preview.items if item.report_snapshot is not None)
        accepted = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(snapshot.candidate_id, "accept", candidate_revision=snapshot.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, accepted.revision, request_id))
        return job, snapshot

    def _holding(self):
        return self.workflow.get_depot_holdings(date(2026, 1, 31), (self.depot.account_id,)).items[0]

    def test_price_and_price_date_survive_preview_commit_and_rollback(self, _link):
        job, snapshot = self._import_report("report.pdf", "price-roundtrip")
        position = snapshot.report_snapshot.positions[0]
        self.assertEqual((position.price, position.price_date), (ExactValue("10.25"), date(2026, 1, 31)))
        self.assertEqual((position.price_currency, position.custody_type), ("EUR", "Girosammelverwahrung"),
                         "Parser 0.43.0 liefert die gedruckte Kurswährung (Auftrag 4.75)")
        reloaded = self.workflow.get_import_preview(job.import_id).items
        stored_position = next(item for item in reloaded if item.report_snapshot is not None).report_snapshot.positions[0]
        self.assertEqual((stored_position.price, stored_position.price_date), (ExactValue("10.25"), date(2026, 1, 31)),
                         "Vorschaucodec erhält Kurs und Kursdatum")

        holding = self._holding()
        self.assertEqual((holding.price, holding.price_date), (ExactValue("10.25"), date(2026, 1, 31)))
        self.assertEqual((holding.price_currency, holding.custody_type), ("EUR", "Girosammelverwahrung"))
        self.assertEqual((holding.entry_price, holding.entry_price_currency), (RationalAmount(15, 2), "EUR"))
        self.assertEqual(holding.entry_price_source, "calculated")
        self.assertEqual(holding.market_value, ExactValue("20.5"))

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "price-rollback"))
        self.assertFalse(self.workflow.get_depot_holdings(date(2026, 1, 31), (self.depot.account_id,)).items)

    def test_report_stored_before_migration_gets_price_on_reimport_without_conflict(self, _link):
        self._import_report("report.pdf", "price-first")
        connection = self.store.connect()
        try:
            connection.execute("UPDATE depot_report_positions SET price_decimal=NULL, price_date=NULL, source_position_id='legacy-other-row-key'")
            connection.commit()
        finally:
            connection.close()
        self.assertIsNone(self._holding().price, "Altbestand ohne Kurs bleibt unbekannt, nicht 0")

        self._import_report("report.pdf", "price-again")
        holding = self._holding()
        self.assertEqual((holding.price, holding.price_date), (ExactValue("10.25"), date(2026, 1, 31)))

    def test_entry_price_is_unknown_when_purchase_value_is_missing(self, _link):
        self._import_report("report.pdf", "entry-price-missing")
        connection = self.store.connect()
        try:
            connection.execute("UPDATE depot_report_positions SET purchase_value_decimal=NULL")
            connection.commit()
        finally:
            connection.close()
        holding = self._holding()
        self.assertIsNone(holding.entry_price)
        self.assertIsNone(holding.entry_price_currency)

    def test_reimport_reports_conflicting_documented_price(self, _link):
        self._import_report("report.pdf", "price-conflict-first")
        connection = self.store.connect()
        try:
            connection.execute("UPDATE depot_report_positions SET price_decimal='11'")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(ApplicationError) as raised:
            self._import_report("report.pdf", "price-conflict-again")
        self.assertEqual(raised.exception.code, ErrorCode.SOURCE_CONFLICT)


if __name__ == "__main__":
    unittest.main()
