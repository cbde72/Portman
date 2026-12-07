"""V10-170: FNZ-VL-Depot nach Nutzerentscheidungen vom 16. November 2026 (synthetische Belege, keine echten Depotdaten).

- VL-Kauf (Arbeitgeber überweist direkt an FNZ): nur Stückzugang, keine V10-Geldposition.
- Ausschüttung mit direkter Wiederanlage: ein Ertrag mit Stückzugang, ohne Geldposition.
- Verkauf: Gutschrift laut Abrechnung ist tatsächliche Buchung auf dem Referenzkonto des Depots.
"""
from datetime import date
from decimal import Decimal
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
# 4.79: Ausschüttung mit Steuertabelle und Devisenkurs (USD je EUR), danach Wiederanlage des Zahlungsbetrags.
REINVESTED_TAXED = f"""Fondsertrag (Ausschüttung) mit Bestandsdatum 10.03.2026 in Depotposition {DEPOT}.02
Ref. Nr. 10003/2026, Buchungsdatum 19.03.2026
{ISIN} 5,000 0,5960 USD 2,98 USD
Kapitalertragsteuer Solidaritätszuschlag Kirchensteuer Devisenkurs abzgl. Steuern
0,45 EUR 0,02 EUR 0,00 EUR 1,153077 0,54 USD
Zahlungsbetrag 2,44 USD
Wiederanlage des Zahlungsbetrags erfolgt in Depotposition {DEPOT}.02 mit Ref. Nr. 10004/2026
Wiederanlage Fondsertrag 2,44 USD mit Kursdatum 22.03.2026 in Depotposition {DEPOT}.02
Ref. Nr. 10004/2026, Buchungsdatum 23.03.2026
Wiederanlage Fondsertrag erfolgt aus Depotposition {DEPOT}.02 mit Ref. Nr. 10003/2026
{ISIN} 0,004000 610,0000 USD 2,44 USD
Zahlungsbetrag 2,44 USD
"""
SALE = f"""Verkauf 100,00 EUR mit Kursdatum 02.03.2026 in Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 40001/2026, Buchungsdatum 03.03.2026
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} 0,250000 400,0000 USD 1,0000 100,00 EUR
Zahlungsbetrag 100,00 EUR
"""
SMALL_SALE = f"""Verkauf 40,00 EUR mit Kursdatum 02.03.2026 in Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 40002/2026, Buchungsdatum 03.03.2026
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} 0,100000 400,0000 USD 1,0000 40,00 EUR
Zahlungsbetrag 40,00 EUR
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


class _EcbRates:
    """Kein Netz in Tests: EZB-Referenzkurs je (Währung, Stichtag) vorgegeben, sonst nicht verfügbar."""

    def __init__(self, rates=None):
        self.rates, self.requests = rates or {}, []

    def latest_reference_rate(self, currency, on_or_before):
        self.requests.append((currency, on_or_before))
        return self.rates.get((currency, on_or_before))

    def compare(self, *_args):
        from portman_v10.infrastructure.ecb_rates import EcbRateCheck
        return EcbRateCheck("unavailable")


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
        self.ecb = self.workflow.parser.ecb_rate_cache = _EcbRates()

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

    def _lots(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            return connection.execute(
                "SELECT account_id,original_quantity_decimal,acquired_on,original_cost_decimal,cost_currency,fee_decimal,fee_currency "
                "FROM acquisition_lots ORDER BY acquired_on").fetchall()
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
        # Tranche ohne V10-Geldposition: Einstand = belegter Zahlungsbetrag aus Überweisung, Entgelt aus der Abrechnung.
        self.assertEqual(self._lots(), [(self.depot.account_id, "0.117702", "2023-10-25", "40", "EUR", "0.08", "EUR")])

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-fnz-vl"))
        self.assertEqual(self._positions(), [])
        self.assertEqual(self._lots(), [])

    def test_reparse_backfills_missing_lots_once_and_rollback_removes_them(self, _link):
        # Stand vor dem 7. Dezember 2026: FNZ-Buchungen ohne Tranche.
        self.ecb.rates[("USD", date(2025, 12, 22))] = (Decimal("1.0816"), date(2025, 12, 22))
        jobs = []
        for name, body in (("vl.pdf", VL_BUY), ("wiederanlage.pdf", REINVESTED)):
            job, preview, _review = self._preview(name, body)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-" + name))
            jobs.append(job)
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            connection.execute("DELETE FROM acquisition_lots")
            connection.commit()
        finally:
            connection.close()
        expected = [(self.depot.account_id, "0.117702", "2023-10-25", "40", "EUR", "0.08", "EUR"),
                    (self.depot.account_id, "0.004193", "2025-12-23", "1.6", "EUR", "0", "EUR")]
        self.workflow.start_reparse()
        run = self.workflow.wait_reparse(30)
        self.assertEqual(run.status, "completed")
        self.assertEqual(dict(run.counts).get("Tranchen nachgetragen"), 2)
        self.assertEqual(self._lots(), expected)
        self.workflow.start_reparse()
        self.assertNotIn("Tranchen nachgetragen", dict(self.workflow.wait_reparse(30).counts))
        self.assertEqual(self._lots(), expected)
        plan = self.workflow.preview_rollback(RollbackSelection((jobs[0].import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-fnz-nachtrag"))
        self.assertEqual(self._lots(), expected[1:])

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
        # Wiederangelegte Stücke: Tranche zum Wiederanlagebetrag in Belegwährung (Kurswert = Zahlungsbetrag, kein Entgelt);
        # der Betrag ist kein Buchungsbestandteil des Ertrags.
        self.assertEqual(self._lots(), [(self.depot.account_id, "0.004193", "2025-12-23", "1.73", "USD", "0", "USD")])
        self.assertEqual(self._components(), [])

    def test_reinvestment_without_printed_rate_takes_ecb_reference_rate_of_course_date(self, _link):
        # Nutzerentscheidung 7. Dezember 2026: Kursdatum der Wiederanlage 22.12.2025, EZB 1,0816 USD je EUR.
        self.ecb.rates[("USD", date(2025, 12, 22))] = (Decimal("1.0816"), date(2025, 12, 22))
        job, preview, _review = self._preview("wiederanlage.pdf", REINVESTED)
        (item,) = preview.items
        (rate,) = [c for c in item.components if c.category == "exchange_rate"]
        self.assertEqual((rate.kind, rate.amount.text, rate.rate_base_currency, rate.rate_quote_currency, str(rate.rate_as_of), rate.rate_type),
                         ("ecb_reference_rate", "1.0816", "EUR", "USD", "2025-12-22", "ECB_REFERENCE"))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-wiederanlage-ezb"))
        # 1,73 USD ÷ 1,0816 = 1,5995… → 1,60 EUR.
        self.assertEqual(self._lots(), [(self.depot.account_id, "0.004193", "2025-12-23", "1.6", "EUR", "0", "EUR")])
        self.assertEqual(self._components(), [])

    def test_reinvestment_with_printed_distribution_rate_gets_eur_lot(self, _link):
        job, preview, review = self._preview("wiederanlage-steuer.pdf", REINVESTED_TAXED)
        (item,) = preview.items
        self.assertEqual(review[item.candidate_id].automatic_action, "accept")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-wiederanlage-eur"))
        # 4.79: 2,44 USD ÷ 1,153077 USD/EUR = 2,1161… → 2,12 EUR (kaufmännisch auf Cent); kein Entgelt.
        self.assertEqual(self._lots(), [(self.depot.account_id, "0.004", "2026-03-23", "2.12", "EUR", "0", "EUR")])
        # Gedruckter Kurs geht vor: kein EZB-Abruf.
        self.assertEqual(self.ecb.requests, [])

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

    def _sale_allocations(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            return (connection.execute("SELECT quantity_decimal,cost_currency FROM sale_lot_allocations").fetchall(),
                    connection.execute("SELECT status FROM sale_lot_reviews").fetchall())
        finally:
            connection.close()

    def test_sale_consumes_vl_lot_fifo_and_rollback_releases_it(self, _link):
        job, preview, _review = self._preview("vl.pdf", VL_BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vl"))
        job, preview, review = self._preview("verkauf.pdf", SMALL_SALE)
        self.assertEqual(review[preview.items[0].candidate_id].automatic_action, "accept")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-verkauf"))
        # Erlös = Gutschrift 40 EUR auf dem Referenzkonto; Einstand anteilig aus der 40-EUR-Tranche.
        self.assertEqual(self._sale_allocations(), ([("0.1", "EUR")], []))
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            proceeds, cost = connection.execute("SELECT proceeds_rational,cost_rational FROM sale_lot_allocations").fetchone()
        finally:
            connection.close()
        from portman_v10.domain.rational import RationalAmount
        self.assertEqual(RationalAmount.from_storage_text(proceeds), RationalAmount.from_decimal("40"))
        self.assertEqual(RationalAmount.from_storage_text(cost),
                         RationalAmount.from_decimal("40") * (RationalAmount.from_decimal("0.1") / RationalAmount.from_decimal("0.117702")))
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-fnz-verkauf"))
        self.assertEqual(self._sale_allocations(), ([], []))

    def test_reparse_allocates_existing_sale_after_backfilled_lots(self, _link):
        # Stand vor dem 7. Dezember 2026: Kauf ohne Tranche, Verkauf ohne FIFO-Zuordnung.
        for name, body in (("verkauf.pdf", SMALL_SALE), ("vl.pdf", VL_BUY)):
            job, preview, _review = self._preview(name, body)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-" + name))
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            for table in ("lot_quantity_consumptions", "sale_lot_allocations", "sale_lot_reviews", "acquisition_lots"):
                connection.execute(f"DELETE FROM {table}")
            connection.commit()
        finally:
            connection.close()
        self.workflow.start_reparse()
        counts = dict(self.workflow.wait_reparse(30).counts)
        self.assertEqual((counts.get("Tranchen nachgetragen"), counts.get("Verkäufe FIFO zugeordnet")), (1, 1))
        self.assertEqual(self._sale_allocations(), ([("0.1", "EUR")], []))
        self.workflow.start_reparse()
        self.assertNotIn("Verkäufe FIFO zugeordnet", dict(self.workflow.wait_reparse(30).counts))
        self.assertEqual(self._sale_allocations(), ([("0.1", "EUR")], []))

    def test_sale_without_lots_is_marked_unmatched(self, _link):
        job, preview, _review = self._preview("verkauf.pdf", SALE)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-verkauf"))
        self.assertEqual(self._sale_allocations(), ([], [("unmatched_lots",)]))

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
