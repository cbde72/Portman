"""V10-140: Deka „Ausschüttung / Kauf aus Ertrag“ als Ertrag mit Stückzugang (synthetische Belege, keine echten Depotdaten).

Nutzerentscheidung 12. Dezember 2026: Der gedruckte Ausschüttungsbetrag ist Ertrag netto und Einstand der neuen
Anteile; eine Gebühr ist nicht belegt und bleibt unbekannt.
"""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ExactValue, ExecuteRollback, ImportStart, InstrumentInput, RollbackSelection,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ISIN = "DE000A0AAAA8"  # gültige Prüfziffer, fiktiv
LINE = "Ausschüttung / Kauf aus Ertrag 10,00 10,000 +1,000 20.03.2026 21.03.2026"


def report(as_of: str, with_distribution: bool = True) -> str:
    turnover = f"{LINE}\n" if with_distribution else ""
    return (f"Deka\nQuartalsbericht per {as_of}\nDepot: 12345678\nDepotübersicht\n"
            f"{ISIN} 01 Musterfonds 100,00 +0,00\nGesamt in EUR 100,00 +0,00\n"
            f"Umsatzübersicht\nISIN: {ISIN} Unterdepot: 01\n"
            f"Bestand am {as_of} 100,00 10,000 10,000\n"
            f"Bewertung mit dem Rücknahmepreis vom {as_of}\n{turnover}")


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class DekaReinvestmentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "Deka Depot", "position", "depot", "Deka Investments",
            identifiers=(AccountIdentifier("depot_number", "deka investments", "12345678"),)), None)
        self.fund = self.store.save_instrument(InstrumentInput("Musterfonds", "fund", isin=ISIN), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _start(self, *texts):
        ids = tuple(self.workflow.upload_document(DocumentUpload(f"deka-{index}.pdf", make_text_pdf(text))).document.document_id
                    for index, text in enumerate(texts))
        job = self.workflow.wait(self.workflow.start_import(ImportStart(ids)).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        states = {value.candidate_id: value for value in self.workflow.get_import_review_state(job.import_id).items}
        income = [(item, states[item.candidate_id]) for item in preview.items if item.kind in {"DIVIDEND", "REINVESTMENT"}]
        return job, preview, income

    def _query(self, sql, *args):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            return connection.execute(sql, args).fetchall()
        finally:
            connection.close()

    def test_distribution_with_reinvestment_is_income_with_quantity_and_lot_cost(self, _link):
        job, preview, income = self._start(report("31.03.2026"))
        self.assertEqual([(item.kind, state.automatic_action) for item, state in income], [("DIVIDEND", "accept")])
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "deka-q1"))

        self.assertEqual(self._query("SELECT kind,booking_date FROM events WHERE kind<>'opening_balance'"), [("DIVIDEND", "2026-03-20")])
        # Keine Geldposition (kein Geldkonto belegt), aber +1 Anteil im Depot.
        self.assertEqual(self._query("SELECT a.kind,p.quantity_decimal FROM positions p JOIN accounts a USING(account_id) "
                                     "JOIN events e USING(event_id) WHERE e.kind='DIVIDEND'"), [("position", "1")])
        self.assertEqual(self._query("SELECT original_cost_decimal,fee_decimal FROM acquisition_lots"), [("10", None)])
        lines = [line for line in self.store.get_income_overview(date(2026, 12, 31)).instruments
                 if line.instrument_id == self.fund.instrument_id]
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0].net.amount, lines[0].net.completeness), (ExactValue("10"), "complete"))
        self.assertEqual(lines[0].gross.completeness, "unknown")
        # Prüfbefund 2: der Bericht nennt nur den Nettobetrag – Steuer unbekannt, Ertrag bestätigbar unter „Daten nachtragen“.
        from portman_v10.infrastructure.performance_bridge import build_performance_bridge, list_income_tax_candidates
        bridge = build_performance_bridge(self.store, date(2026, 1, 1), date(2026, 12, 31))
        categories = {category.category: category for category in bridge.categories}
        self.assertEqual(categories["taxes"].completeness, "unknown")
        self.assertIn("income_tax_unknown", {note.code for note in bridge.notes})
        self.assertEqual([(item.instrument_id, item.amount, item.currency) for item in list_income_tax_candidates(self.store, 2026)],
                         [(self.fund.instrument_id, RationalAmount.from_decimal("10"), "EUR")], "Prüfbefund 6: Betrag laut Beleg")

    def test_same_reinvestment_from_later_report_links_as_second_document(self, _link):
        job, preview, _income = self._start(report("31.03.2026"))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "deka-q1"))
        event_id = self._query("SELECT event_id FROM events WHERE kind='DIVIDEND'")[0][0]

        job, preview, income = self._start(report("30.06.2026"))
        self.assertEqual([(item.kind, state.automatic_action) for item, state in income], [("DIVIDEND", "link")])
        self.assertEqual({value.related_event_id for value in income[0][0].conflicts}, {event_id})
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "deka-q2"))

        self.assertEqual(self._query("SELECT event_id FROM events WHERE kind='DIVIDEND'"), [(event_id,)])
        self.assertEqual(self._query("SELECT COUNT(DISTINCT document_id) FROM event_documents WHERE event_id=?", event_id), [(2,)])
        self.assertEqual(len(self._query("SELECT 1 FROM acquisition_lots")), 1)
        holding = {value.instrument_id: value.current_quantity
                   for value in self.store.get_depot_holdings(date(2026, 6, 30), (self.depot.account_id,)).items}
        self.assertEqual(holding[self.fund.instrument_id], RationalAmount.from_decimal("10"))

    def test_rollback_removes_income_quantity_and_lot(self, _link):
        job, preview, _income = self._start(report("31.03.2026"))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "deka-q1"))
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-deka-q1"))
        self.assertEqual(self._query("SELECT kind FROM events WHERE kind='DIVIDEND'"), [])
        self.assertEqual(self._query("SELECT 1 FROM acquisition_lots"), [])

    def test_same_reinvestment_twice_in_one_import_needs_a_decision(self, _link):
        _job, _preview, income = self._start(report("31.03.2026"), report("30.06.2026"))
        self.assertEqual(len(income), 2)
        flagged = [item for item, state in income
                   if any("anderen Bericht dieses Imports" in value.message for value in item.conflicts)]
        self.assertEqual(len(flagged), 1)
        self.assertIsNone(next(state for item, state in income if item is flagged[0]).automatic_action)


if __name__ == "__main__":
    unittest.main()


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class DekaSavingsPlanTests(unittest.TestCase):
    """Deka D6 (Nutzerentscheidung 19. Dezember 2026): Sparplan-Käufe im Jahresbericht (Parser: BUY mit erwarteter Belastung
    ohne Konto) werden Käufe mit Stückzugang ohne Geldposition; Einstand = gedruckter Betrag, Gebühr unbekannt."""

    setUp = DekaReinvestmentTests.setUp
    _start = DekaReinvestmentTests._start
    _query = DekaReinvestmentTests._query

    def test_savings_plan_purchase_in_report_is_booked_without_cash_position(self, _link):
        text = report("31.03.2026") + "Kauf 50,00 20,000000 +2,500 15.02.2026 16.02.2026\n"
        job, preview, _income = self._start(text)
        states = {value.candidate_id: value for value in self.workflow.get_import_review_state(job.import_id).items}
        buys = [item for item in preview.items if item.kind == "BUY"]
        self.assertEqual([(states[item.candidate_id].automatic_action, item.missing_fields) for item in buys], [("accept", ())])
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "deka-d6"))

        self.assertEqual(self._query("SELECT kind FROM events WHERE kind<>'opening_balance' ORDER BY kind"), [("BUY",), ("DIVIDEND",)])
        self.assertEqual(self._query("SELECT a.kind,p.quantity_decimal,p.effective_date FROM positions p JOIN accounts a USING(account_id) "
                                     "JOIN events e USING(event_id) WHERE e.kind='BUY'"), [("position", "2.5", "2026-02-15")])
        self.assertEqual(self._query("SELECT original_quantity_decimal,original_cost_decimal,cost_currency,fee_decimal FROM acquisition_lots "
                                     "WHERE acquired_on='2026-02-15'"), [("2.5", "50", "EUR", None)])
        self.assertEqual(self._query("SELECT c.amount_decimal FROM event_components c JOIN events e USING(event_id) "
                                     "WHERE e.kind='BUY' AND c.component_subtype='settlement_amount'"), [("50",)], "Betrag laut Beleg")

    def test_same_savings_plan_purchase_from_later_report_links_and_rollback_removes_it(self, _link):
        text = report("31.03.2026", with_distribution=False) + "Kauf 50,00 20,000000 +2,500 15.02.2026 16.02.2026\n"
        first, preview, _income = self._start(text)
        self.workflow.commit_import(CommitImport(first.import_id, preview.revision, "deka-d6-1"))
        event_id = self._query("SELECT event_id FROM events WHERE kind='BUY'")[0][0]

        job, preview, _income = self._start(report("30.06.2026", with_distribution=False)
                                            + "Kauf 50,00 20,000000 +2,500 15.02.2026 16.02.2026\n")
        buys = [item for item in preview.items if item.kind == "BUY"]
        self.assertEqual([(item.disposition, {value.related_event_id for value in item.conflicts}) for item in buys],
                         [("complement", {event_id})])
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "deka-d6-2"))
        self.assertEqual(self._query("SELECT event_id FROM events WHERE kind='BUY'"), [(event_id,)])
        self.assertEqual(len(self._query("SELECT 1 FROM acquisition_lots")), 1)

        for import_id in (job.import_id, first.import_id):
            plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, f"rollback-{import_id}"))
        self.assertEqual(self._query("SELECT kind FROM events WHERE kind='BUY'"), [])
        self.assertEqual(self._query("SELECT 1 FROM acquisition_lots"), [])
