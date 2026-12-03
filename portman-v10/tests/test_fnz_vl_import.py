"""V10-170: FNZ-VL-Depot nach Nutzerentscheidungen vom 16. November 2026 (synthetische Belege, keine echten Depotdaten).

- VL-Kauf (Arbeitgeber überweist direkt an FNZ): nur Stückzugang, keine V10-Geldposition.
- Ausschüttung mit direkter Wiederanlage: ein Ertrag mit Stückzugang, ohne Geldposition.
- Verkauf: Gutschrift laut Abrechnung ist tatsächliche Buchung auf dem Referenzkonto des Depots.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ExecuteRollback, ImportStart, InstrumentInput, RollbackSelection,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ISIN = "DE0008474511"
DEPOT = "12345678901"
HEAD = f"""FNZ Bank SE
Umsatzabrechnung für Ihr finvesto Depot bei der FNZ Bank
Depot-Nr. {DEPOT}
"""
VL_BUY = f"""Kauf 40,00 EUR mit Kursdatum 25.10.2023 in Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 30001/2023, Buchungsdatum 26.10.2023
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} 0,117702 355,0000 USD 1,0444 39,92 EUR
vermögenswirksame Leistungen
gezahlte Devisenkursmarge 0,18 EUR bei einem Mittelkurs von 1,0480 EUR/USD (im Devisenkurs enthalten)
Zahlungsbetrag aus Überweisung 40,00 EUR
Entgelte Betrag offene Forderung belasteter Betrag
ETF-Transaktionsentgelt 0,08 EUR 0,00 EUR 0,08 EUR
"""
REINVESTED = f"""Fondsertrag (Ausschüttung) mit Bestandsdatum 10.12.2025 in Depotposition {DEPOT}.02
Ref. Nr. 10001/2025, Buchungsdatum 19.12.2025
{ISIN} 5,000 0,3460 USD 1,73 USD
Zahlungsbetrag 1,73 USD
Wiederanlage des Zahlungsbetrags erfolgt in Depotposition {DEPOT}.02 mit Ref. Nr. 10002/2025
Wiederanlage Fondsertrag 1,73 USD mit Kursdatum 22.12.2025 in Depotposition {DEPOT}.02
Ref. Nr. 10002/2025, Buchungsdatum 23.12.2025
Wiederanlage Fondsertrag erfolgt aus Depotposition {DEPOT}.02 mit Ref. Nr. 10001/2025
{ISIN} 0,004193 412,5000 USD 1,73 USD
Zahlungsbetrag 1,73 USD
"""
SALE = f"""Verkauf 100,00 EUR mit Kursdatum 02.03.2026 in Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 40001/2026, Buchungsdatum 03.03.2026
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} 0,250000 400,0000 USD 1,0000 100,00 EUR
Zahlungsbetrag 100,00 EUR
"""
FLEX_STATEMENT = """FNZ Bank SE
Kontoauszug für Ihr finvesto Konto flex
Kontostand alt:
01.01.2023 10,00 EUR
Buchungstag Belegnummer Valuta Buchungstext/Zahlungsinformation Betrag Währung
02.01.2023 4711 02.01.2023 Überweisung -10,00 EUR
Kontostand neu:
02.01.2023 0,00 EUR
IBAN: DE00 1234 5678 9012 3456 78, BIC: TESTDEMMXXX
"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class FnzVlImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.flex = self.store.save_account(AccountInput(
            "Konto flex", "cash", "settlement", "FNZ Bank", "EUR",
            identifiers=(AccountIdentifier("iban", "fnz bank", "DE00123456789012345678"),)), None)
        self.depot = self.store.save_account(AccountInput(
            "FNZ Depot", "position", "depot", "FNZ Bank", reference_account_id=self.flex.account_id,
            identifiers=(AccountIdentifier("depot_number", "fnz bank", DEPOT),)), None)
        self.fund = self.store.save_instrument(InstrumentInput("Beispielfonds", "fund", isin=ISIN), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _preview(self, name, body):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(HEAD + body)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        review = {value.candidate_id: value for value in self.workflow.get_import_review_state(job.import_id).items}
        return job, preview, review

    def _positions(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            return connection.execute(
                "SELECT e.kind,p.account_id,p.currency,p.amount_decimal,p.quantity_decimal,p.effective_date,e.bank_reference,e.reference_context "
                "FROM positions p JOIN events e ON e.event_id=p.event_id ORDER BY e.booking_date,p.account_id").fetchall()
        finally:
            connection.close()

    def _components(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            return sorted(connection.execute("SELECT component_type,component_subtype,amount_decimal FROM event_components").fetchall())
        finally:
            connection.close()

    def test_vl_buy_books_only_quantity_with_charged_fee_and_rolls_back(self, _link):
        job, preview, review = self._preview("vl.pdf", VL_BUY)
        (item,) = preview.items
        self.assertEqual(item.kind, "BUY")
        self.assertEqual([m.movement_type for m in item.movements], ["quantity"])
        self.assertEqual(item.movements[0].account_id, self.depot.account_id)
        self.assertEqual(item.missing_fields, ())
        self.assertEqual(review[item.candidate_id].automatic_action, "accept")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vl"))
        # Stücke zählen ab dem Kursdatum (Handelstag 25.10.), nicht ab dem Buchungsdatum 26.10.
        self.assertEqual(self._positions(), [
            ("BUY", self.depot.account_id, None, None, "0.117702", "2023-10-25", "30001/2023", f"{self.depot.account_id}#{ISIN}")])
        # Devisenkursmarge ist im Kurs enthalten: keine Gebühr der Buchung.
        self.assertEqual(self._components(), [("fee", "transaction_fee", "0.08"),
                                              ("trade_value", "price", "355")])

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-fnz-vl"))
        self.assertEqual(self._positions(), [])

    def test_same_reference_in_second_document_is_not_booked_twice(self, _link):
        job, preview, _review = self._preview("vl.pdf", VL_BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vl"))
        _job, again, review = self._preview("vl-kopie.pdf", VL_BUY + "Seite 2\n")
        (item,) = again.items
        self.assertNotEqual(review[item.candidate_id].automatic_action, "accept")
        self.assertTrue(item.conflicts or item.disposition in {"existing", "complement"}, (item.disposition, item.conflicts))

    def test_distribution_with_reinvestment_is_one_income_with_quantity_and_no_cash(self, _link):
        job, preview, review = self._preview("wiederanlage.pdf", REINVESTED)
        (item,) = preview.items
        self.assertEqual(item.kind, "DIVIDEND")
        self.assertEqual([(m.movement_type, m.amount.text, m.date.isoformat()) for m in item.movements],
                         [("quantity", "0.004193", "2025-12-23")])
        self.assertEqual(review[item.candidate_id].automatic_action, "accept")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-wiederanlage"))
        self.assertEqual([(row[0], row[1], row[2], row[4]) for row in self._positions()],
                         [("DIVIDEND", self.depot.account_id, None, "0.004193")])

    def test_one_sided_reinvestment_link_stays_blocked(self, _link):
        broken = REINVESTED.replace(f"Wiederanlage Fondsertrag erfolgt aus Depotposition {DEPOT}.02 mit Ref. Nr. 10001/2025\n", "")
        _job, preview, review = self._preview("einseitig.pdf", broken)
        self.assertEqual(sorted(item.kind for item in preview.items), ["DIVIDEND", "REINVESTMENT"])
        for item in preview.items:
            self.assertEqual(item.review_status, "needs_review")
            self.assertNotIn("accept", review[item.candidate_id].allowed_actions)

    def test_sale_credit_is_actual_booking_on_depot_reference_account(self, _link):
        job, preview, review = self._preview("verkauf.pdf", SALE)
        (item,) = preview.items
        cash = next(m for m in item.movements if m.movement_type == "cash")
        self.assertEqual((cash.status, cash.account_id, cash.account_assignment), ("ACTUAL", self.flex.account_id, "depot_reference"))
        self.assertEqual(review[item.candidate_id].automatic_action, "accept")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-verkauf"))
        self.assertEqual(sorted((row[1], row[2], row[3], row[4]) for row in self._positions()), sorted([
            (self.flex.account_id, "EUR", "100", None), (self.depot.account_id, None, None, "-0.25")]))

    def test_sale_without_reference_account_is_not_assigned(self, _link):
        self.store.save_account(AccountInput(
            "FNZ Depot", "position", "depot", "FNZ Bank", account_id=self.depot.account_id,
            identifiers=(AccountIdentifier("depot_number", "fnz bank", DEPOT),)), self.depot.revision)
        _job, preview, review = self._preview("verkauf.pdf", SALE)
        (item,) = preview.items
        cash = next(m for m in item.movements if m.movement_type == "cash")
        self.assertIsNone(cash.account_id)
        self.assertNotIn("accept", review[item.candidate_id].allowed_actions)

    def test_konto_flex_booked_movement_reaches_v10_preview_with_dates_and_balances(self, _link):
        _job, preview, _review = self._preview("konto-flex.pdf", FLEX_STATEMENT)
        self.assertEqual(len(preview.items), 1)
        item = preview.items[0]
        # 3. Dezember 2026: Auszugszeilen als Geldbuchung, Vorgang im Verwendungszweck.
        self.assertEqual((item.kind, item.purpose), ("CASH_BOOKING", "Überweisung"))
        (movement,) = item.movements
        self.assertEqual((movement.movement_type, movement.amount.text, movement.account_id),
                         ("cash", "-10", self.flex.account_id))
        self.assertEqual(movement.status, "ACTUAL")
        self.assertTrue(movement.status_evidence_ids)
        self.assertEqual(movement.booking_date.isoformat(), "2023-01-02")
        self.assertEqual(movement.value_date.isoformat(), "2023-01-02")
        self.assertTrue(movement.booking_date_evidence_ids)
        self.assertTrue(movement.value_date_evidence_ids)
        self.assertEqual(len(item.balance_checks), 2)
        self.assertEqual([check.reported_amount.text for check in item.balance_checks], ["10", "0"])


if __name__ == "__main__":
    unittest.main()
