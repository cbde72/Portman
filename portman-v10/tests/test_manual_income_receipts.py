"""V10-507: Ertragsgutschrift an einer von Hand erfassten Geldbuchung; nur synthetische Belege."""
from datetime import date
from pathlib import Path
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (AccountIdentifier, AccountInput, ApplicationError, AssignDocument, CommitImport, ConflictDecision, ExecuteRollback,
                                               InstrumentInput, ManualCashBookingInput, ReleaseDocumentAssignments, RollbackSelection)
from portman_v10.domain.values import ExactValue
import test_baader_statement as baader
import test_income_report_after_document as report

IBAN = "DE00000000000000000001"
COMDIRECT = ("comdirect\nAbrechnung Ertragsgutschrift\nZinsgutschrift EUR 5,00\nZu Ihren Gunsten EUR 5,00\n"
             f"IBAN {IBAN}\nValuta 01.07.2026")
MANUAL = "manual-cash-hand"


class ManualIncomeReceiptTests(unittest.TestCase):
    _import = baader.BaaderStatementTest._import
    _query = baader.BaaderStatementTest._query

    def setUp(self):
        link = patch("portman_v10.infrastructure.document_storage.os.link",
                     side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
        link.start()
        self.addCleanup(link.stop)
        baader.BaaderStatementTest.setUp(self)
        self.share = self.store.save_instrument(InstrumentInput("Muster Inc.", "stock", isin="US0378331005"), None)

    def _by_hand(self, day, amount="1.7", account=None):
        self.workflow.record_manual_cash_booking(ManualCashBookingInput(
            "hand", account or self.cash.account_id, day, ExactValue(amount), "EUR", self.workflow._data_revision(), "Dividende notiert"))

    def _commit(self, name, text):
        job, preview, _review = self._import(name, text)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, job.import_id))
        return job.import_id

    def _rollback(self, import_id):
        plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.assertEqual(plan.unresolved_dependencies, ())
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "zurück-" + import_id))

    def _bookings(self):
        return self._query("SELECT e.event_id,e.kind,e.booking_date,e.value_date,p.amount_decimal,p.effective_date FROM events e "
                           "JOIN positions p USING(event_id) WHERE e.kind<>'opening_balance' ORDER BY e.booking_date,e.event_id")

    def _assign(self):
        item, = self.workflow.list_document_assignments().items
        self.assertEqual([value.event_id for value in item.suggestions], [MANUAL])
        self.workflow.assign_document(AssignDocument(item.assignment_id, MANUAL, item.revision))

    def test_receipt_is_assigned_released_and_rolled_back(self):
        self._by_hand(date(2026, 5, 22))
        before = self._bookings()
        imported = self._commit("dividende.pdf", baader.baader_income())
        self.assertEqual(self._bookings(), before, "ohne Entscheidung bleibt der Beleg offen")
        self._assign()
        linked = [(MANUAL, "DIVIDEND", "2026-05-22", "2026-05-15", "1.7", "2026-05-22")]
        self.assertEqual(self._bookings(), linked, "eine Buchung am erfassten Tag, Valuta laut Beleg")
        line, = [line for line in self.workflow.get_income_overview(date(2026, 12, 31)).instruments if line.year == 2026]
        self.assertEqual(line.instrument_id, self.share.instrument_id)
        with self.assertRaises(ApplicationError):
            self.workflow.delete_manual_cash_booking("hand", self.workflow._data_revision())

        item, = self.workflow.list_document_assignments("assigned").items
        self.workflow.release_document_assignments(ReleaseDocumentAssignments(self.workflow._data_revision(), (item.assignment_id,)))
        self.assertEqual(self._bookings(), before)
        self._assign()
        self.assertEqual(self._bookings(), linked)
        self._rollback(imported)
        self.assertEqual(self._bookings(), before)
        self.assertEqual(self._query("SELECT count(*) FROM event_components"), [(0,)])
        self.assertEqual(self.workflow.check_integrity().findings, ())
        self.workflow.delete_manual_cash_booking("hand", self.workflow._data_revision())
        self.assertEqual(self._bookings(), [])

    def test_receipt_is_never_assigned_automatically(self):
        """Auch „Vorschläge aktualisieren“ ersetzt die Entscheidung nicht."""
        self._by_hand(date(2026, 5, 16))
        before = self._bookings()
        self._commit("dividende.pdf", baader.baader_income())
        self.workflow.refresh_document_assignments()
        self.assertEqual(self._bookings(), before)
        self._assign()

    def test_own_text_with_isin_and_amount_still_asks(self):
        self.workflow.record_manual_cash_booking(ManualCashBookingInput(
            "hand", self.cash.account_id, date(2026, 5, 22), ExactValue("1.7"), "EUR", self.workflow._data_revision(), "Dividende US0378331005 1,70 EUR"))
        before = self._bookings()
        job, preview, review = self._import("dividende.pdf", baader.baader_income())
        item, = preview.items
        self.assertIsNone(review.items[0].automatic_action)
        self.assertEqual([value.related_event_id for value in item.conflicts], [MANUAL])
        self.assertIn("link", review.items[0].allowed_actions)
        preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(
            item.candidate_id, "link", target_id=MANUAL, candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, job.import_id))
        self.assertEqual([row[:4] for row in self._bookings()], [(MANUAL, "DIVIDEND", "2026-05-22", "2026-05-15")])
        self._rollback(job.import_id)
        self.assertEqual(self._bookings(), before)

    def test_second_receipt_needs_its_own_booking(self):
        for booking_id, day in (("hand", date(2026, 5, 16)), ("zweite", date(2026, 5, 17))):
            self.workflow.record_manual_cash_booking(ManualCashBookingInput(
                booking_id, self.cash.account_id, day, ExactValue("1.7"), "EUR", self.workflow._data_revision(), "Dividende"))
        self._commit("eins.pdf", baader.baader_income())
        self._commit("zwei.pdf", baader.baader_income().replace("555111", "555222"))
        first = self.workflow.list_document_assignments().items[0]
        self.workflow.assign_document(AssignDocument(first.assignment_id, MANUAL, first.revision))
        second, = self.workflow.list_document_assignments().items
        self.assertEqual([value.event_id for value in second.suggestions], ["manual-cash-zweite"])
        with self.assertRaises(ApplicationError):
            self.workflow.assign_document(AssignDocument(second.assignment_id, MANUAL, second.revision))
        self.workflow.assign_document(AssignDocument(second.assignment_id, "manual-cash-zweite", second.revision))
        self.assertEqual([row[1] for row in self._bookings()], ["DIVIDEND", "DIVIDEND"])

    def _every_order(self, target, before, valuta):
        """Beleg und Kopie zuordnen, dann in jeder Reihenfolge lösen oder zurücknehmen: danach gilt wieder der Stand davor."""
        for index, steps in enumerate((("lösen", 0, 1), ("lösen", 1, 0), ("zurück", 0, 1), ("zurück", 1, 0), ("gemischt", 0, 1), ("gemischt", 1, 0))):
            with self.subTest(steps=steps):
                imports = [self._commit(f"{name}.pdf", baader.baader_income() + "\n" * (2 * index + number)) for number, name in enumerate(("beleg", "kopie"))]
                for item in self.workflow.list_document_assignments().items:
                    self.assertEqual([value.event_id for value in item.suggestions], [target])
                    self.workflow.assign_document(AssignDocument(item.assignment_id, target, item.revision))
                both = self._bookings()
                self.assertIn((target, "DIVIDEND", "2026-05-18", valuta, "1.7", "2026-05-18"), both)
                for number, which in enumerate(steps[1:]):
                    if steps[0] == "lösen" or steps[0] == "gemischt" and number:
                        item, = (value for value in self.workflow.list_document_assignments("assigned").items if value.import_id == imports[which])
                        self.workflow.release_document_assignments(ReleaseDocumentAssignments(self.workflow._data_revision(), (item.assignment_id,)))
                    else:
                        self._rollback(imports[which])
                    self.assertEqual(self._bookings(), before if number else both, "solange einer trägt, bleiben Ertrag und Valuta")
                self.assertEqual(self._query("SELECT count(*) FROM event_components"), [(0,)])
                self.assertEqual(self.workflow.check_integrity().findings, ())
                for import_id in imports:
                    if self._query("SELECT status FROM imports WHERE import_id=?", import_id) == [("committed",)]:
                        self._rollback(import_id)
                self.assertEqual(self._bookings(), before)

    def _statement(self, link=False):
        job, preview, _review = self._import("auszug.pdf", baader.INCOME_STATEMENT)
        for item in [value for value in preview.items if link and any(conflict.related_event_id == MANUAL for conflict in value.conflicts)]:
            preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(
                item.candidate_id, "link", target_id=MANUAL, candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "auszug"))

    def test_receipt_and_copy_leave_no_trace_at_a_manual_booking(self):
        self._by_hand(date(2026, 5, 18))
        self._every_order(MANUAL, self._bookings(), "2026-05-15")
        self.workflow.delete_manual_cash_booking("hand", self.workflow._data_revision())
        self.assertEqual(self._bookings(), [])

    def test_receipt_and_copy_leave_no_trace_after_the_statement(self):
        """Der Auszug kam zuerst und trägt seine eigene Referenz; die Kopie wird trotzdem am Beleg erkannt."""
        self._by_hand(date(2026, 5, 18))
        self._statement(link=True)
        before = self._bookings()
        self._commit("erster.pdf", baader.baader_income())
        self._assign()
        self._commit("zweiter.pdf", baader.baader_income() + "\n")
        self._assign()
        self.workflow.release_document_assignments(ReleaseDocumentAssignments(self.workflow._data_revision(), all_assigned=True))
        self.assertEqual(self._bookings(), before)
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_receipt_and_copy_leave_no_trace_at_a_statement_row(self):
        self._statement()
        before = self._bookings()
        target, = {row[0] for row in before if row[4] == "1.7"}
        self._every_order(target, before, "2026-05-15")

    def test_rolled_back_statement_does_not_hide_the_value_date(self):
        self._by_hand(date(2026, 5, 22))
        imports = []
        for number in range(2):   # Auszug und Kopie, nacheinander zurückgenommen: der erste bleibt als Herkunftsmarke stehen
            job, preview, _review = self._import(f"auszug{number}.pdf", baader.INCOME_STATEMENT + "\n" * number)
            for item in [value for value in preview.items if any(conflict.related_event_id == MANUAL for conflict in value.conflicts)]:
                preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(
                    item.candidate_id, "link", target_id=MANUAL, candidate_revision=item.revision), preview.revision)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, job.import_id))
            imports.append(job.import_id)
        for import_id in imports:
            self._rollback(import_id)
        self._commit("dividende.pdf", baader.baader_income())
        self._assign()
        self.assertEqual(self._bookings(), [(MANUAL, "DIVIDEND", "2026-05-22", "2026-05-15", "1.7", "2026-05-22")])

    def test_finanzreport_takes_over_amount_and_day_and_gives_them_back(self):
        """Report bucht netto, am selben oder an einem anderen Tag; beide Rücknahmereihenfolgen stellen die Handbuchung her."""
        account = self.workflow.save_account(AccountInput(
            "Giro", "cash", "checking", "comdirect", "EUR", identifiers=(AccountIdentifier("iban", "comdirect", IBAN),))).account_id
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511", wkn="847451"), None)
        statement = ("comdirect\nFinanzreport Nr. 11 per 04.12.2026\nGirokonto DE00000000000000000001\nAlter Saldo 02.11.2026 100,00\n"
                     + report.KUPON.format(wkn="847451", net="+24,28") + "\nNeuer Saldo 04.12.2026 124,28")
        for index, (day, receipt_first) in enumerate((day, first) for day in (date(2026, 12, 1), date(2026, 12, 3)) for first in (True, False)):
            with self.subTest(day=day, receipt_first=receipt_first):
                self._by_hand(day, "31.4", account)
                before = self._bookings()
                receipt = self._commit("ertrag.pdf", report.INCOME + "\n" * index)
                self._assign()
                booked = self._commit("report.pdf", statement + "\n" * index)
                self.assertEqual(self._bookings(), [(MANUAL, "DIVIDEND", "2026-12-01", "2026-11-30", "24.28", "2026-12-01")])
                for import_id in (receipt, booked) if receipt_first else (booked, receipt):
                    self._rollback(import_id)
                self.assertEqual(self._bookings(), before)
                self.assertEqual(self.workflow.check_integrity().findings, ())
                self.workflow.delete_manual_cash_booking("hand", self.workflow._data_revision())

    def test_other_amount_or_distant_day_is_no_target(self):
        for day, amount in ((date(2026, 5, 15), "1.71"), (date(2026, 5, 26), "1.7"), (date(2026, 5, 15), "-1.7")):
            with self.subTest(day=day, amount=amount):
                self._by_hand(day, amount)
                imported = self._commit("dividende.pdf", baader.baader_income())
                item, = self.workflow.list_document_assignments().items
                self.assertEqual(item.suggestions, ())
                with self.assertRaises(ApplicationError):
                    self.workflow.assign_document(AssignDocument(item.assignment_id, MANUAL, item.revision))
                self._rollback(imported)
                self.workflow.delete_manual_cash_booking("hand", self.workflow._data_revision())

    def test_comdirect_receipt_asks_before_linking(self):
        account = self.workflow.save_account(AccountInput(
            "Giro", "cash", "checking", "comdirect", "EUR", identifiers=(AccountIdentifier("iban", "comdirect", IBAN),))).account_id
        for day in (date(2026, 7, 1), date(2026, 7, 3)):
            with self.subTest(day=day):
                self._by_hand(day, "5", account)
                before = self._bookings()
                job, preview, review = self._import("gutschrift.pdf", COMDIRECT)
                self.assertIsNone(review.items[0].automatic_action, "der eigene Text beweist den Ertrag nicht")
                self.assertIn("link", review.items[0].allowed_actions)
                item, = preview.items
                preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(
                    item.candidate_id, "link", target_id=MANUAL, candidate_revision=item.revision), preview.revision)
                self.workflow.commit_import(CommitImport(job.import_id, preview.revision, job.import_id))
                self.assertEqual([row[:3] for row in self._bookings()], [(MANUAL, "DIVIDEND", day.isoformat())])
                self._rollback(job.import_id)
                self.assertEqual(self._bookings(), before)
                self.workflow.delete_manual_cash_booking("hand", self.workflow._data_revision())

    def test_released_purchase_without_quantity_keeps_the_index_consistent(self):
        """Ein Kauf ohne belegte Stückzahl hat keine Stückposition; Neuaufbau und Integritätsprüfung kennen seine Reihe trotzdem."""
        self._commit("auszug.pdf", baader.STATEMENT)
        self._commit("abrechnung.pdf", baader.TRADE)
        item, = self.workflow.list_document_assignments("assigned").items
        self.workflow.release_document_assignments(ReleaseDocumentAssignments(self.workflow._data_revision(), (item.assignment_id,)))
        rows = self._query("SELECT completeness FROM balance_index WHERE instrument_id IS NOT NULL")
        self.assertEqual(rows, [("unknown",)])
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_later_statement_row_of_another_day_is_not_booked_again(self):
        """Der Tag bleibt geschätzt, bis eine Kontozeile ihn belegt: auch bei sechs Tagen Abstand wird gefragt."""
        self._by_hand(date(2026, 5, 24))
        self._commit("dividende.pdf", baader.baader_income())
        self._assign()
        _job, preview, review = self._import("auszug.pdf", baader.INCOME_STATEMENT)
        row = next(item for item in preview.items if item.movements and item.movements[0].amount.text == "1.7")
        state = next(value for value in review.items if value.candidate_id == row.candidate_id)
        self.assertIsNone(state.automatic_action)
        self.assertIn(MANUAL, [value.related_event_id for value in row.conflicts])

    def test_receipt_after_the_statement_row_keeps_one_booking(self):
        self._by_hand(date(2026, 5, 18))
        job, preview, _review = self._import("auszug.pdf", baader.INCOME_STATEMENT)
        for item in [value for value in preview.items if any(conflict.related_event_id == MANUAL for conflict in value.conflicts)]:
            preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(
                item.candidate_id, "link", target_id=MANUAL, candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "auszug"))
        self._commit("dividende.pdf", baader.baader_income())
        if self.workflow.list_document_assignments().items:
            self._assign()
        self.assertEqual([row[1:4] for row in self._bookings() if row[4] == "1.7"], [("DIVIDEND", "2026-05-18", "2026-05-15")],
                         "die Valuta des Belegs geht dem erfassten Tag vor")


if __name__ == "__main__":
    unittest.main()
