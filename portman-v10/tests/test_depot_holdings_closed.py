"""Prüfbefund B4 (30. November 2026): vollständig ausgebuchte Positionen weglassen – im Kern, Summen passend (synthetisch)."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ImportStart, InstrumentInput,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from test_unknown_quantity_purchases import export


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class ClosedDepotHoldingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "ING", "EUR"), None)
        self.depot = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING", reference_account_id=giro.account_id,
            identifiers=(AccountIdentifier("depot_number", "ING", "1234567890"),)), None).account_id
        self.basf = self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None).instrument_id
        self.sap = self.store.save_instrument(InstrumentInput("SAP SE", "stock", isin="DE0007164600"), None).instrument_id
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _report(self, name, content):
        uploaded = self.workflow.upload_document(DocumentUpload(name, content))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        for item in preview.items:
            state = next(value for value in self.workflow.get_import_review_state(job.import_id).items
                         if value.candidate_id == item.candidate_id)
            if state.decision is None and not state.resolved and "accept" in state.allowed_actions:
                preview = self.workflow.resolve_import_item(
                    job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "report-" + name))

    def test_sold_out_position_is_left_out_with_its_totals_unknown_stays(self, _link):
        self._report("oktober.csv", export("01.10.2026", [("DE000BASF111", "BASF SE", "2"), ("DE0007164600", "SAP SE", "3")]))
        self.store.save_event(PersistedEventInput(
            EventInput("verkauf", "SELL", date(2026, 11, 2)),
            (PositionInput("verkauf-q", self.depot, date(2026, 11, 2), instrument_id=self.basf, quantity=ExactValue("-2")),)))
        as_of = date(2026, 11, 15)
        everything = self.workflow.get_depot_holdings(as_of, (self.depot,), include_history=False)
        self.assertEqual({item.instrument_id: item.current_quantity for item in everything.items},
                         {self.basf: RationalAmount(0), self.sap: RationalAmount(3)})
        market = {total.currency: total.amount for total in everything.totals if total.metric == "market_value"}
        self.assertEqual(market, {"EUR": ExactValue("50")}, "Reportwert beider Positionen")

        open_only = self.workflow.get_depot_holdings(as_of, (self.depot,), include_history=False, include_closed=False)
        self.assertEqual([item.instrument_id for item in open_only.items], [self.sap])
        market = {total.currency: total.amount for total in open_only.totals if total.metric == "market_value"}
        self.assertEqual(market, {"EUR": ExactValue("30")}, "Summe nur der gelieferten Positionen")
        self.assertNotIn(self.basf, {value for total in open_only.totals for value in total.unavailable_instrument_ids})

        # Unbekannter Bestand ist nicht 0 und bleibt (Kauf ohne belegte Vollständigkeit).
        self.store.save_event(PersistedEventInput(
            EventInput("unbekannt", "BUY", date(2026, 11, 3), "incomplete"),
            (PositionInput("unbekannt-q", self.depot, date(2026, 11, 3), instrument_id=self.basf, quantity=ExactValue("1")),)))
        open_only = self.workflow.get_depot_holdings(as_of, (self.depot,), include_history=False, include_closed=False)
        basf = {item.instrument_id: item for item in open_only.items}[self.basf]
        self.assertIsNone(basf.current_quantity, "unvollständiger Kauf: Bestand unbekannt")


if __name__ == "__main__":
    unittest.main()
