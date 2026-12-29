"""Nutzerauftrag 1. Dezember 2026: Bank-Einstandskurs (ING-CSV) gegen den Kaufkurs aus Belegen abgleichen (synthetisch)."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CapitalActionInput, CommitImport, ConflictDecision, DocumentUpload, ImportStart, InstrumentInput,
    OpeningBalanceInput,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from test_unknown_quantity_purchases import export


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class DepotEntryPriceCheckTests(unittest.TestCase):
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
        # Belegte Käufe: BASF 2 Stück für 19,50 EUR (9,75 je Stück); SAP ohne Kaufbeleg.
        self.store.record_opening(OpeningBalanceInput(
            "basf-kauf", self.depot, date(2026, 9, 1), instrument_id=self.basf, quantity=ExactValue("2"),
            acquired_on=date(2026, 9, 1), acquisition_cost=ExactValue("19.5"), cost_currency="EUR"))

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

    def _holdings(self, day):
        holdings = self.workflow.get_depot_holdings(day, (self.depot,), include_history=False)
        return {item.instrument_id: item for item in holdings.items}

    def test_bank_entry_price_is_compared_with_documented_purchases(self, _link):
        # Der Export weist je Position den Einstandskurs 10 EUR aus.
        self._report("oktober.csv", export("01.10.2026", [("DE000BASF111", "BASF SE", "2"), ("DE0007164600", "SAP SE", "3")]))
        holdings = self._holdings(date(2026, 10, 15))
        basf, sap = holdings[self.basf], holdings[self.sap]
        self.assertEqual((basf.entry_price, basf.entry_price_source), (RationalAmount(10), "reported"))
        self.assertEqual((basf.document_entry_price, basf.document_entry_price_currency),
                         (RationalAmount.from_decimal("9.75"), "EUR"), "Kosten ohne Gebühren je Stück")
        self.assertEqual(basf.entry_price_difference, RationalAmount.from_decimal("0.25"), "Bank minus Belege")
        self.assertEqual((sap.document_entry_price, sap.entry_price_difference), (None, None), "ohne Kaufbeleg nicht vergleichbar")

    def test_bank_entry_refers_to_report_day_even_after_later_purchase(self, _link):
        """Der Bank-Einstand gilt für den Reportstand; ein späterer Kauf ändert den Vergleich nicht."""
        self._report("oktober.csv", export("01.10.2026", [("DE000BASF111", "BASF SE", "2")]))
        self.store.save_event(PersistedEventInput(
            EventInput("nachkauf", "BUY", date(2026, 10, 10)),
            (PositionInput("nachkauf-q", self.depot, date(2026, 10, 10), instrument_id=self.basf, quantity=ExactValue("1")),)))
        basf = self._holdings(date(2026, 10, 15))[self.basf]
        self.assertEqual(basf.current_quantity, RationalAmount(3))
        self.assertEqual(basf.document_entry_price, RationalAmount.from_decimal("9.75"))
        self.assertEqual(basf.entry_price_difference, RationalAmount.from_decimal("0.25"))

    def test_historical_fifo_excludes_lots_created_by_a_later_split(self, _link):
        before, after = date(2026, 9, 15), date(2026, 9, 16)
        revision = self.workflow.get_depot_holdings(before, (self.depot,), include_history=False).data_revision
        self.workflow.apply_capital_action(CapitalActionInput(
            "stock-split", "split", after, self.depot, self.basf, self.depot, self.basf,
            ExactValue("2"), ExactValue("6"), "Split laut Beleg", revision))
        for day, quantity in ((before, 2), (after, 6)):
            with self.subTest(day=day):
                holding = self._holdings(day)[self.basf]
                self.assertEqual((holding.current_quantity, holding.fifo_cost_basis, holding.fifo_cost_status),
                                 (RationalAmount(quantity), RationalAmount(39, 2), "known"))

    def test_quantity_mismatch_on_report_day_is_not_comparable(self, _link):
        """Weicht der belegte Bestand vom Reportbestand ab, gibt es keinen Vergleichswert (keine Teilrechnung)."""
        self._report("oktober.csv", export("01.10.2026", [("DE000BASF111", "BASF SE", "2.5")]))
        basf = self._holdings(date(2026, 10, 1))[self.basf]
        self.assertEqual((basf.document_entry_price, basf.entry_price_difference), (None, None))


if __name__ == "__main__":
    unittest.main()
