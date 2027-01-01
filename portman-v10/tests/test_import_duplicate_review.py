"""Befunde der unabhängigen Prüfung von Import, Dubletten und Rücknahme (V10-447); nur synthetische Daten."""
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (AccountIdentifier, AccountInput, ApplicationError, AssignCashFlowCategory, CapitalActionInput,
                                               CashFlowCategoryInput, CashFlowClassificationInput, CommitImport, ConflictDecision,
                                               DocumentUpload, ErrorCode, ExecuteRollback, ImportStart, InstrumentInput,
                                               ManualCashBookingInput, OpeningBalanceInput, RollbackSelection)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.online_banking_models import BankTransaction, ImportBatch
from portman_v10.infrastructure.online_jobs import source_key
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf
import test_card_settlement as cards
import test_document_corporate_actions as actions
from test_online_banking import VALUES, finished

IBAN = "DE00123456789012345678"
YEAR_START = date(2024, 12, 31)
LINK = patch("portman_v10.infrastructure.document_storage.os.link",
             side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))


def german(value) -> str:
    value = Decimal(value)
    return f"{abs(value):.2f}".replace(".", ",") + ("-" if value < 0 else "+")


def statement(number, start, opening, rows, end) -> str:
    lines = ["pbb direkt", f"Kontoauszug Nr.: {number:03}/{end.year}", f"Kontonummer: 1234567890 dazugeh. IBAN: {IBAN}",
             "Kontenart: Tagesgeldkonto", f"Alter Saldo vom {start:%d.%m.%Y} in EUR {german(opening)}"]
    lines += [f"{day:%d.%m.} {day:%d.%m.} {text} {german(amount)}" for day, text, amount in rows]
    closing_balance = Decimal(opening) + sum(Decimal(amount) for _day, _text, amount in rows)
    return "\n".join((*lines, f"Neuer Saldo {end:%d.%m.%Y} Nr. {number:03}/{end.year} Währung EUR {german(closing_balance)}")) + "\n"


class DuplicateReviewTests(unittest.TestCase):
    def setUp(self):
        LINK.start()
        self.addCleanup(LINK.stop)
        temporary = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.store = SQLiteStore(folder / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, folder)
        self.addCleanup(self.workflow.close)
        self.account = self.workflow.save_account(AccountInput(
            "Tagesgeld", "cash", "savings", "pbb direkt", "EUR", identifiers=(AccountIdentifier("iban", "pbb direkt", IBAN),))).account_id
        self.store.record_opening(OpeningBalanceInput("opening", self.account, YEAR_START, "EUR", ExactValue("1000")))
        self.count = 0

    def _key(self, prefix):
        self.count += 1
        return f"{prefix}-{self.count}"

    def _preview(self, text):
        document = self.workflow.upload_document(DocumentUpload(self._key("beleg") + ".pdf", make_text_pdf(text))).document
        self.job = self.workflow.wait(self.workflow.start_import(ImportStart((document.document_id,))).job_id, 30)
        return self.job.import_id

    def _states(self, import_id):
        states = {value.candidate_id: value for value in self.workflow.get_import_review_state(import_id).items}
        return [(item, states[item.candidate_id]) for item in self.workflow.get_import_preview(import_id).items if item.movements]

    def _decide(self, import_id, decision, target=None):
        for item, _state in self._states(import_id):
            preview = self.workflow.get_import_preview(import_id)
            self.workflow.resolve_import_item(import_id, ConflictDecision(item.candidate_id, decision, target_id=target,
                                                                          candidate_revision=item.revision), preview.revision)

    def _commit(self, import_id):
        return self.workflow.commit_import(CommitImport(import_id, self.workflow.get_import_preview(import_id).revision, self._key("commit")))

    def _import(self, *arguments):
        import_id = self._preview(statement(*arguments))
        self._commit(import_id)
        return import_id

    def _online(self, *rows):
        """rows: (Kennung, Tag, Betrag, Bankreferenz, Text); liefert (Import des Abrufs, Auftrag mit dem Rest)."""
        batch = ImportBatch("synthetic.bank", "synthetic", source_sheet="Online ING", account_names=["ING Konto Test"], transactions=[
            BankTransaction("ING Konto Test", key, day.isoformat(), "BANK_BOOKING", amount, bank_reference=reference, purpose=text)
            for key, day, amount, reference, text in rows])
        jobs, _store = self.workflow._online_runtime()
        with patch("portman_v10.infrastructure.online_jobs.fetch_provider", return_value=[batch]):
            identity = jobs.start("owner", VALUES)
            finished(jobs, identity)
        job = self.workflow.start_online_import("owner", identity, {source_key("ing", "ING Konto Test"): self.account})
        rest, _message = self.workflow.automatically_commit_online_import(self.workflow.wait(job.job_id, 20))
        return job.import_id, rest

    def _undo(self, *import_ids):
        plan = self.workflow.preview_rollback(RollbackSelection(import_ids))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, self._key("undo")))
        return plan

    def _balance(self):
        line, = self.workflow.get_overview(date(2026, 1, 1), (self.account,)).lines
        stored = line.value.text
        self.workflow.rebuild_derived_balances(self.workflow._data_revision())
        line, = self.workflow.get_overview(date(2026, 1, 1), (self.account,)).lines
        self.assertEqual(line.value.text, stored, "Bestandsindex wie frisch gerechnet")
        return int(stored)

    def _events(self):
        with closing(self.store.connect()) as connection:
            return [row[0] for row in connection.execute(
                "SELECT e.event_id FROM events e WHERE e.kind='CASH_BOOKING' ORDER BY e.booking_date,e.event_id")]

    def _web(self, path, **data):
        """Seite über die Weboberfläche: ohne Daten lesen, sonst das Formular absenden."""
        base = "http://127.0.0.1:8765"
        client = create_app(self.workflow, profile="test-web").test_client()
        token = re.search(r'name="_csrf_token" value="([^"]+)"', client.get("/", base_url=base).get_data(as_text=True)).group(1)
        response = (client.post(path, base_url=base, headers={"Origin": base, "Referer": base + "/imports"}, data={"_csrf_token": token, **data})
                    if data else client.get(path, base_url=base))
        self.assertIn(response.status_code, (200, 303), response.get_data(as_text=True)[:500])
        return response.get_data(as_text=True)

    def _allowed(self, import_id):
        (_item, state), = self._states(import_id)
        return state.automatic_action, set(state.allowed_actions)

    # Befund 1
    def test_same_payment_after_the_month_end_is_booked_because_the_opening_balance_contains_the_first(self):
        self._import(1, YEAR_START, 1000, [(date(2025, 1, 31), "Geldautomat", -50)], date(2025, 1, 31))
        self._import(2, date(2025, 1, 31), 950, [(date(2025, 2, 2), "Geldautomat", -50)], date(2025, 2, 28))
        self.assertEqual(self._balance(), 900)

    def test_same_payment_on_another_day_without_proof_is_asked(self):
        self._import(2, date(2025, 1, 31), 950, [(date(2025, 2, 2), "Geldautomat", -50)], date(2025, 2, 28))
        late = self._preview(statement(1, YEAR_START, 1000, [(date(2025, 1, 31), "Geldautomat", -50)], date(2025, 1, 31)))
        self.assertEqual(self._allowed(late), (None, {"ignore", "accept_unmatched"}))
        (_item, state), = self._states(late)
        self.assertFalse(state.bulk_unmatched, "nie als Sammelaktion")
        with self.assertRaises(ApplicationError):
            self._commit(late)
        page = self._web(f"/jobs/{self.job.job_id}")
        self.assertIn("Eigene Buchung anlegen", page)
        self.assertNotIn("Gleiche Zeile mehrfach in diesem Beleg", page)
        (item, _state), = self._states(late)
        self._web(f"/imports/{late}/review", candidate_id=item.candidate_id, candidate_revision=item.revision, decision="accept_unmatched")
        self._commit(late)
        self.assertEqual(self._balance(), 900)
        self._undo(late)
        self.assertEqual(self._balance(), 950)

    def test_same_statement_as_another_file_changes_nothing(self):
        rows = (1, YEAR_START, 1000, [(date(2025, 1, 10), "Miete", -50), (date(2025, 1, 12), "Miete", -50)], date(2025, 1, 31))
        self._import(*rows)
        self._commit(self._preview(statement(*rows) + "\n "))
        self.assertEqual((self._balance(), len(self._events())), (900, 2))

    # Befund 5
    def test_pdf_and_online_one_day_apart_with_other_text_are_asked(self):
        pdf = (1, YEAR_START, 1000, [(date(2025, 1, 10), "Miete Januar", -500)], date(2025, 1, 31))
        self._import(*pdf)
        _done, rest = self._online(("m", date(2025, 1, 11), "-500", "R1", "Dauerauftrag Vermieter"))
        self.assertEqual(rest.state, "needs_review")
        self.assertEqual(self._allowed(rest.import_id), (None, {"ignore", "accept_unmatched"}))
        self.assertEqual(self._balance(), 500)

    def test_online_then_pdf_one_day_later_is_asked(self):
        self._online(("m", date(2025, 1, 10), "-500", "R1", "Dauerauftrag Vermieter"))
        pdf = self._preview(statement(1, YEAR_START, 1000, [(date(2025, 1, 11), "Miete Januar", -500)], date(2025, 1, 31)))
        self.assertEqual(self._allowed(pdf), (None, {"ignore", "accept_unmatched"}))

    def test_neighbour_day_belongs_to_the_row_of_that_day(self):
        self._online(("a", date(2025, 1, 10), "-5", "R1", "Parkhaus Nord"), ("b", date(2025, 1, 11), "-5", "R2", "Parkhaus Süd"))
        self._import(1, YEAR_START, 1000, [(date(2025, 1, 10), "Parken", -5), (date(2025, 1, 11), "Parken", -5)], date(2025, 1, 31))
        self.assertEqual((self._balance(), len(self._events())), (990, 2), "ohne Rückfrage zugeordnet")

    def test_online_row_of_another_day_cannot_be_linked_into_the_same_booking(self):
        self._online(("a", date(2025, 1, 2), "-50", "", "Geldautomat"))
        _done, rest = self._online(("b", date(2025, 1, 5), "-50", "", "Geldautomat"))
        self.assertEqual(self._allowed(rest.import_id), (None, {"ignore", "accept_unmatched"}), "Zuordnen zählte den Betrag doppelt")
        self._decide(rest.import_id, "accept_unmatched")
        self._commit(rest.import_id)
        self.assertEqual((self._balance(), len(self._events())), (900, 2))

    # Befund 6 und 4
    def test_manual_booking_with_other_text_is_asked_and_then_protected_by_its_receipt(self):
        self.workflow.record_manual_cash_booking(ManualCashBookingInput(
            "hand", self.account, date(2025, 1, 10), ExactValue("-40"), "EUR", self.workflow._data_revision(), "Einkauf"))
        receipt = self._preview(statement(1, YEAR_START, 1000, [(date(2025, 1, 10), "Karte Markt", -40)], date(2025, 1, 31)))
        self.assertEqual(self._allowed(receipt), (None, {"ignore", "accept_unmatched", "link"}))
        self._decide(receipt, "link", self._events()[0])
        self._commit(receipt)
        self.assertEqual((self._balance(), len(self._events())), (960, 1))
        with self.assertRaises(ApplicationError) as caught:
            self.workflow.delete_manual_cash_booking("hand", self.workflow._data_revision())
        self.assertEqual(caught.exception.code, ErrorCode.DEPENDENCY_CONFLICT)
        self._undo(receipt)
        self.assertEqual(self._balance(), 960, "Handbuchung bleibt")
        self.workflow.delete_manual_cash_booking("hand", self.workflow._data_revision())
        self.assertEqual(self._balance(), 1000)

    # Befund 9
    def test_second_payment_of_the_day_in_the_next_statement_is_asked(self):
        self._import(1, YEAR_START, 1000, [(date(2025, 1, 10), "Parkhaus", -5)], date(2025, 1, 10))
        second = self._preview(statement(2, date(2025, 1, 10), 995, [(date(2025, 1, 10), "Parkhaus", -5)], date(2025, 1, 31)))
        automatic, allowed = self._allowed(second)
        self.assertIsNone(automatic)
        self.assertLessEqual({"ignore", "accept_unmatched"}, allowed)
        self._decide(second, "accept_unmatched")
        self._commit(second)
        self.assertEqual(self._balance(), 990)

    def test_opening_balance_proves_nothing_for_rows_of_its_own_day(self):
        day = date(2025, 1, 10)
        rows = (1, day, 1000, [(day, "Eingang", 50), (day, "Ausgang", -50)], date(2025, 1, 31))
        for first in (lambda: self._import(*rows), lambda: self._online(("a", day, "50", "R1", "Eingang"), ("b", day, "-50", "R2", "Ausgang"))):
            with self.subTest():
                self.doCleanups()
                self.setUp()
                first()
                again = self._preview(statement(*rows) + "\n ")
                self.assertTrue(all(state.automatic_action != "create" for _item, state in self._states(again)))
                self.assertEqual(len(self._events()), 2)

    def test_payment_of_the_cut_day_is_asked_when_the_later_statement_came_first(self):
        day = date(2025, 1, 10)
        self._import(2, day, 995, [(day, "Parkhaus", -5)], date(2025, 1, 31))
        earlier = self._preview(statement(1, YEAR_START, 1000, [(day, "Parkhaus", -5)], day))
        automatic, allowed = self._allowed(earlier)
        self.assertIsNone(automatic)
        self.assertLessEqual({"ignore", "accept_unmatched"}, allowed)
        page = self._web(f"/imports/{earlier}/accept-all", mode="link", preview_revision=self.workflow.get_import_preview(earlier).revision)
        self.assertIsNotNone(page)
        self.assertEqual(self.workflow.get_import_preview(earlier).decisions, (), "Sammelzuordnung lässt den Fall offen")
        self._decide(earlier, "accept_unmatched")
        self._commit(earlier)
        self.assertEqual(self._balance(), 990)

    def test_surplus_booking_of_the_neighbour_day_is_asked(self):
        first, second = date(2025, 1, 10), date(2025, 1, 11)
        online = (("a", first, "-5", "R1", "Parkhaus Nord"), ("b", first, "-5", "R2", "Parkhaus Süd"))
        pdf = (1, YEAR_START, 1000, [(first, "Parken", -5), (second, "Parken", -5)], date(2025, 1, 31))
        self._online(*online)
        asked = self._preview(statement(*pdf))
        states = {item.movements[0].date: state for item, state in self._states(asked)}
        self.assertIsNone(states[second].automatic_action)
        self.assertEqual(self._balance(), 990)
        self.doCleanups()
        self.setUp()
        self._import(*pdf)
        _done, rest = self._online(*online)
        self.assertNotEqual(rest.state, "completed")
        self.assertEqual(self._balance(), 990)

    def _refetch_with_second_payment_a_day_later(self):
        """Abruf nennt die schon belegte erste Zahlung und die zweite, im Bestand am 20., jetzt am 21."""
        self.assertEqual((self._balance(), len(self._events())), (990, 2))
        _done, rest = self._online(("a", date(2025, 1, 20), "-5", "R1", "Parkhaus"), ("b", date(2025, 1, 21), "-5", "R2", "Parkhaus"))
        self.assertEqual((rest.state, self._balance(), len(self._events())), ("needs_review", 990, 2), "fragen statt doppelt buchen")

    def test_confirmed_sibling_does_not_use_up_the_match_of_the_second_payment(self):
        day = date(2025, 1, 20)
        self._online(("a", day, "-5", "R1", "Parkhaus"))
        self._import(1, YEAR_START, 1000, [(day, "Parken", -5)], day)
        second = self._preview(statement(2, day, 995, [(day, "Parken", -5)], date(2025, 1, 31)))
        self._decide(second, "accept_unmatched")
        self._commit(second)
        self._refetch_with_second_payment_a_day_later()

    def test_confirmed_sibling_does_not_use_up_the_match_of_a_manual_booking(self):
        day = date(2025, 1, 20)
        self._online(("a", day, "-5", "R1", "Parkhaus"))
        self._import(1, YEAR_START, 1000, [(day, "Parken", -5)], date(2025, 1, 31))
        self.workflow.record_manual_cash_booking(ManualCashBookingInput(
            "hand", self.account, day, ExactValue("-5"), "EUR", self.workflow._data_revision(), None))
        self._refetch_with_second_payment_a_day_later()

    def test_accept_all_never_books_a_possible_duplicate(self):
        day = date(2025, 1, 10)
        self._import(1, YEAR_START, 1000, [(day, "Parken", -5)], date(2025, 1, 31))
        _done, rest = self._online(("a", day, "-5", "R1", "Parkhaus Nord"), ("b", day, "-5", "R2", "Parkhaus Süd"))
        page = self._web(f"/jobs/{rest.job_id}")
        self.assertIn("Eigene Buchung anlegen", page)
        self.assertNotIn("keine vorhandene Buchung gefunden", page)
        self._web(f"/imports/{rest.import_id}/accept-all", mode="all", preview_revision=self.workflow.get_import_preview(rest.import_id).revision)
        self.assertEqual(self.workflow.get_import_preview(rest.import_id).decisions, ())
        self.assertEqual(self._balance(), 990 + 5)

    def test_neighbour_day_online_row_is_booked_from_the_import_page(self):
        self._import(1, YEAR_START, 1000, [(date(2025, 1, 10), "Miete Januar", -500)], date(2025, 1, 31))
        _done, rest = self._online(("m", date(2025, 1, 11), "-500", "R1", "Dauerauftrag Vermieter"))
        page = self._web(f"/jobs/{rest.job_id}")
        self.assertIn("Eigene Buchung anlegen", page)
        self.assertNotIn("Kandidat prüfen / annehmen", page)
        (item, _state), = self._states(rest.import_id)
        self._web(f"/imports/{rest.import_id}/review", candidate_id=item.candidate_id, candidate_revision=item.revision, decision="accept_unmatched")
        self._commit(rest.import_id)
        self.assertEqual(self._balance(), 0)

    # V10-505
    def test_ignored_neighbour_day_row_is_not_asked_again(self):
        self._import(1, YEAR_START, 1000, [(date(2025, 1, 10), "Miete Januar", -500)], date(2025, 1, 31))
        row = ("m", date(2025, 1, 11), "-500", "R1", "Dauerauftrag Vermieter")
        _done, rest = self._online(row)
        self._decide(rest.import_id, "ignore")
        self._commit(rest.import_id)
        _done, rest = self._online(row)
        self.assertEqual((rest.state, self._balance()), ("completed", 500))
        _done, rest = self._online(row, ("n", date(2025, 1, 11), "-500", "R2", "Dauerauftrag Vermieter"))
        self.assertEqual((rest.state, self._balance()), ("needs_review", 500), "eine andere Zahlung wird weiter gefragt")

    def test_ignored_row_is_booked_once_its_booking_is_gone(self):
        receipt = self._import(1, YEAR_START, 1000, [(date(2025, 1, 10), "Miete Januar", -500)], date(2025, 1, 31))
        row = ("m", date(2025, 1, 11), "-500", "R1", "Dauerauftrag Vermieter")
        _done, rest = self._online(row)
        self._decide(rest.import_id, "ignore")
        self._commit(rest.import_id)
        self._undo(receipt)
        self.assertEqual(self._balance(), 1000)
        _done, rest = self._online(row)
        self.assertEqual((rest.state, self._balance()), ("completed", 500))

    # V10-506
    def test_ignored_row_is_asked_again_once_its_manual_booking_proves_another_payment(self):
        self._by_hand(date(2025, 1, 10))
        row = ("a", date(2025, 1, 10), "-40", "R1", "Markt")
        _done, rest = self._online(row)
        self._decide(rest.import_id, "ignore")
        self._commit(rest.import_id)
        _done, rest = self._online(row)
        self.assertEqual((rest.state, self._balance()), ("completed", 960), "am selben Tag nur einmal gefragt")
        receipt = self._preview(statement(1, YEAR_START, 1000, [(date(2025, 1, 12), "Anderer Laden", -40)], date(2025, 1, 31)))
        self._decide(receipt, "link", self._events()[0])
        self._commit(receipt)
        _done, rest = self._online(row)
        self.assertEqual((rest.state, self._balance()), ("needs_review", 960), "die Buchung belegt jetzt eine andere Zahlung")

    def test_ignored_row_is_asked_again_when_one_of_two_named_bookings_is_gone(self):
        first = self._import(1, YEAR_START, 1000, [(date(2025, 1, 10), "Laden A", -40)], date(2025, 1, 10))
        self._import(2, date(2025, 1, 10), 960, [(date(2025, 1, 12), "Laden B", -40)], date(2025, 1, 31))
        row = ("m", date(2025, 1, 11), "-40", "R1", "Zahlung A")
        _done, rest = self._online(row)
        self._decide(rest.import_id, "ignore")
        self._commit(rest.import_id)
        self._undo(first)
        _done, rest = self._online(row)
        self.assertEqual((rest.state, self._balance()), ("needs_review", 960))

    def test_receipt_without_text_does_not_confirm_another_text(self):
        self._by_hand(date(2025, 1, 10))
        receipt = self._preview(statement(1, YEAR_START, 1000, [(date(2025, 1, 10), "Karte Markt", -40)], date(2025, 1, 31)))
        self._decide(receipt, "link", self._events()[0])
        self._commit(receipt)
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM import_contributions WHERE field_name IN ('counterparty','purpose')")
        other = self._preview(statement(3, date(2025, 1, 5), 500, [(date(2025, 1, 10), "Anderer Laden", -40)], date(2025, 2, 28)))
        self.assertEqual(self._allowed(other), (None, {"ignore", "link", "accept_unmatched"}))

    def test_rolled_back_ignore_is_asked_again(self):
        self._import(1, YEAR_START, 1000, [(date(2025, 1, 10), "Miete Januar", -500)], date(2025, 1, 31))
        row = ("m", date(2025, 1, 11), "-500", "R1", "Dauerauftrag Vermieter")
        _done, rest = self._online(row)
        self._decide(rest.import_id, "ignore")
        self._commit(rest.import_id)
        self._undo(rest.import_id)
        _done, rest = self._online(row)
        self.assertEqual(rest.state, "needs_review")

    def _by_hand(self, day, amount="-40", key="hand"):
        self.workflow.record_manual_cash_booking(ManualCashBookingInput(
            key, self.account, day, ExactValue(amount), "EUR", self.workflow._data_revision(), "Einkauf"))

    def _days(self):
        with closing(self.store.connect()) as connection:
            return [tuple(row) for row in connection.execute(
                "SELECT e.booking_date,e.value_date,p.effective_date FROM events e JOIN positions p ON p.event_id=e.event_id WHERE e.kind='CASH_BOOKING'")]

    def test_receipt_of_another_day_takes_over_the_manual_booking(self):
        self._by_hand(date(2025, 1, 10))
        receipt = self._preview(statement(1, YEAR_START, 1000, [(date(2025, 1, 17), "Karte Markt", -40)], date(2025, 1, 31)))
        self.assertEqual(self._allowed(receipt), (None, {"ignore", "accept_unmatched", "link"}))
        self._decide(receipt, "link", self._events()[0])
        self._commit(receipt)
        self.assertEqual((self._balance(), self._days()), (960, [("2025-01-17",) * 3]))
        with self.assertRaises(ApplicationError):
            self.workflow.delete_manual_cash_booking("hand", self.workflow._data_revision())
        again = self._preview(statement(1, YEAR_START, 1000, [(date(2025, 1, 17), "Karte Markt", -40)], date(2025, 1, 31)) + "\n ")
        self._commit(again)
        self.assertEqual((self._balance(), len(self._events())), (960, 1))
        self._undo(again)
        self._undo(receipt)
        self.assertEqual((self._balance(), self._days()), (960, [("2025-01-10",) * 3]), "Handbuchung wieder am erfassten Tag")
        self.workflow.delete_manual_cash_booking("hand", self.workflow._data_revision())
        self.assertEqual(self._balance(), 1000)

    def test_second_file_of_a_statement_finds_the_manual_booking_it_confirmed(self):
        self._by_hand(date(2025, 1, 10))
        rows = (1, YEAR_START, 1000, [(date(2025, 1, 10), "Karte Markt", -40)], date(2025, 1, 31))
        receipt = self._preview(statement(*rows))
        self._decide(receipt, "link", self._events()[0])
        self._commit(receipt)
        self._commit(self._preview(statement(*rows) + "\n "))
        self.assertEqual((self._balance(), len(self._events())), (960, 1))

    def test_online_row_of_another_day_takes_over_the_manual_booking(self):
        self._by_hand(date(2025, 1, 10))
        row = ("a", date(2025, 1, 12), "-40", "R1", "Markt")
        _done, rest = self._online(row)
        self.assertEqual(self._allowed(rest.import_id), (None, {"ignore", "accept_unmatched", "link"}))
        self._decide(rest.import_id, "link", self._events()[0])
        self._commit(rest.import_id)
        self.assertEqual((self._balance(), self._days()), (960, [("2025-01-12",) * 3]))
        _done, rest = self._online(row)
        self.assertEqual((rest.state, self._balance()), ("completed", 960))

    def test_two_rows_cannot_both_take_over_one_manual_booking(self):
        self._by_hand(date(2025, 1, 10))
        receipt = self._preview(statement(1, YEAR_START, 1000, [(date(2025, 1, 12), "Markt A", -40), (date(2025, 1, 14), "Markt B", -40)], date(2025, 1, 31)))
        event, = self._events()
        self._decide(receipt, "link", event)
        with self.assertRaises(ApplicationError):
            self._commit(receipt)
        self.assertEqual((self._balance(), self._days()), (960, [("2025-01-10",) * 3]))

    def test_manual_booking_far_away_is_another_payment(self):
        self._by_hand(date(2025, 1, 2))
        self._import(1, YEAR_START, 1000, [(date(2025, 1, 20), "Karte Markt", -40)], date(2025, 1, 31))
        self.assertEqual((self._balance(), len(self._events())), (920, 2))

    def test_core_refuses_an_own_booking_for_a_row_it_links_itself(self):
        rows = (1, YEAR_START, 1000, [(date(2025, 1, 10), "Miete", -50)], date(2025, 1, 31))
        self._import(*rows)
        copy = self._preview(statement(*rows) + "\n ")
        with self.assertRaises(ApplicationError):
            self._decide(copy, "accept_unmatched")
            self._commit(copy)
        self.assertEqual(self._balance(), 950)

    def test_online_rows_with_different_bank_references_are_two_payments(self):
        first = ("a", date(2025, 1, 10), "-5", "R1", "Parkhaus")
        self._online(first)
        self._online(first, ("b", date(2025, 1, 10), "-5", "R2", "Parkhaus"))
        self.assertEqual(self._balance(), 990)

    # Befund 11
    def test_equal_online_rows_without_reference_can_be_booked_one_by_one(self):
        rows = [(key, date(2025, 1, 10), "-5", "", "Parkhaus") for key in "ab"]
        _done, rest = self._online(*rows)
        self.assertTrue(all("accept_unmatched" in state.allowed_actions and not state.bulk_unmatched for _item, state in self._states(rest.import_id)))
        self._decide(rest.import_id, "accept_unmatched")
        self._commit(rest.import_id)
        self.assertEqual(self._balance(), 990)
        _done, rest = self._online(*rows)
        self.assertEqual((rest.state, self._balance()), ("completed", 990), "erneuter Abruf erkennt beide")

    # Befund 3 und 10
    def _retained_after_second_undo(self, decide):
        rows = (1, YEAR_START, 1000, [(date(2025, 1, 10), "Einkauf", -40), (date(2025, 1, 12), "Gehalt", 200)], date(2025, 1, 31))
        first = self._import(*rows)
        event = self._events()[0]
        decide(event)
        plan = self._undo(first)
        self.assertTrue(any("manueller Einordnung" in reason for reason in plan.retained_reasons))
        self.assertEqual((self._events(), self._balance()), ([event], 960))
        second = self._preview(statement(*rows) + "\n ")
        self._commit(second)
        self.assertEqual((len(self._events()), self._balance()), (2, 1160))
        self._undo(second)
        self.assertEqual((self._events(), self._balance()), ([event], 960), "der Betrag bleibt am erhaltenen Vorgang")

    def test_classified_booking_keeps_its_amount_after_a_second_rollback(self):
        self._retained_after_second_undo(lambda event: self.workflow.classify_cash_flow(
            CashFlowClassificationInput(event, "expense", self.workflow._data_revision())))

    def test_categorized_booking_is_kept_like_a_classified_one(self):
        def decide(event):
            category = self.workflow.save_cash_flow_category(CashFlowCategoryInput("Lebensmittel", None))
            self.workflow.assign_cash_flow_category(AssignCashFlowCategory(event, category.category_id, self.workflow._data_revision()))
        self._retained_after_second_undo(decide)

    def test_overwriting_releases_a_manual_category(self):
        rows = (1, YEAR_START, 1000, [(date(2025, 1, 10), "Einkauf", -40)], date(2025, 1, 31))
        self._import(*rows)
        event, = self._events()
        category = self.workflow.save_cash_flow_category(CashFlowCategoryInput("Lebensmittel", None))
        self.workflow.assign_cash_flow_category(AssignCashFlowCategory(event, category.category_id, self.workflow._data_revision()))
        (item, _state), = self._states(self.job.import_id)
        report = self.workflow.overwrite_previous_imports((item.document_id,), self.workflow._data_revision())
        self.assertEqual(report.cleared_classification_event_ids, (event,))
        self.assertEqual(self._events(), [])

    # Befund 8
    def test_rollback_warns_about_a_row_ignored_on_the_neighbour_day(self):
        online, _rest = self._online(("m", date(2025, 1, 10), "-500", "R1", "Dauerauftrag Vermieter"))
        pdf = self._preview(statement(1, YEAR_START, 1000, [(date(2025, 1, 11), "Miete Januar", -500)], date(2025, 1, 31)))
        self._decide(pdf, "ignore")
        self._commit(pdf)
        self.assertEqual(len(self.workflow.preview_rollback(RollbackSelection((online,))).warnings), 1)

    def test_rollback_names_receipts_whose_row_was_skipped(self):
        day = date(2025, 1, 10)
        online, _rest = self._online(("a", day, "-40", "R1", "Einkauf"), ("b", day, "-40", "R2", "Einkauf"))
        self._import(1, YEAR_START, 1000, [(day, "Einkauf", -40), (day, "Einkauf", -40)], date(2025, 1, 31))
        self.assertEqual(self._balance(), 920)
        warning, = self.workflow.preview_rollback(RollbackSelection((online,))).warnings
        self.assertIn("2 Zeilen wurden", warning)
        self.assertIn("erneut einlesen", warning)
        page = self._web("/rollbacks/preview", import_id=online)
        self.assertIn("Belege mit übersprungener Zeile", page)
        self.assertIn("2 Zeilen wurden", page)

    def test_rollback_without_skipped_rows_has_no_warning(self):
        rows = (1, YEAR_START, 1000, [(date(2025, 1, 10), "Einkauf", -40)], date(2025, 1, 31))
        first = self._import(*rows)
        self._commit(self._preview(statement(*rows) + "\n "))
        self.assertEqual(self.workflow.preview_rollback(RollbackSelection((first,))).warnings, (), "Zweitbeleg trägt die Buchung")


JANUARY = (cards.HEAD + "+100,00Saldoübertrag Vormonat03.02.2026\n-200,00MUSTERMARKT 0001, Musterstadt, DEU09.02.2026 07.02.2026\n-100,00Saldo\n"
           + cards.DEBIT_NOTE + cards.FOOT.format(day="03. März"))
APRIL = (cards.HEAD + "-100,00Saldoübertrag Vormonat03.03.2026\n+100,00ÜBERWEISUNG07.03.202606.03.2026\n"
         "-30,00MUSTERMARKT 0001, Musterstadt, DEU20.03.2026 19.03.2026\n-30,00Saldo\n" + cards.DEBIT_NOTE + cards.FOOT.format(day="03. April"))
REFUND = (cards.HEAD + "-10,00MUSTERLADEN 0002, Musterstadt, DEU05.03.2026 04.03.2026\n+100,00MUSTERMARKT 0001, Musterstadt, DEU08.03.2026 07.03.2026\n"
          "+90,00Saldo\n" + cards.CREDIT_NOTE + cards.FOOT.format(day="03. April"))


class CardReviewTests(unittest.TestCase):
    """Befunde 2 und 7."""

    def setUp(self):
        LINK.start()
        self.addCleanup(LINK.stop)
        self.case = cards.CardSettlementTests("test_settle_and_undo")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.workflow, self.card = self.case.workflow, self.case.card

    def _settle(self):
        plan = self.workflow.get_card_settlement(self.card)
        self.workflow.settle_card(self.card, tuple(item.payment.event_id for item in plan.proposals), plan.data_revision)
        return [(item.payment.event_id, item.kind) for item in plan.proposals]

    def test_printed_credit_confirms_the_booked_settlement(self):
        self.case._import("januar.pdf", JANUARY)
        self.assertEqual(self._settle(), [("einzug", "book")])
        april = self.case._import("april.pdf", APRIL)
        self.assertEqual(self.case._card_balance(), -30, "wie auf der Abrechnung, Gutschrift nur einmal")
        plan = self.workflow.get_card_settlement(self.card)
        self.assertEqual(([item.payment.event_id for item in plan.settled], [item.balance for item in plan.open_statements]), (["einzug"], [Decimal(-30)]))
        self.workflow.unsettle_card(self.card, "einzug", plan.data_revision)
        self.assertEqual(self.case._card_balance(), -30, "belegte Gutschrift bleibt beim Lösen stehen")
        self.assertEqual(self._settle(), [("einzug", "link")])
        undo = self.workflow.preview_rollback(RollbackSelection((april,)))
        self.workflow.execute_rollback(ExecuteRollback(undo.plan_id, undo.revision, "undo-april"))
        self.assertEqual(self.case._card_balance(), 0, "Ausgleich bleibt")

    def test_released_credit_disappears_with_its_only_receipt(self):
        self.case._import("januar.pdf", JANUARY)
        self._settle()
        april = self.case._import("april.pdf", APRIL)
        self.workflow.unsettle_card(self.card, "einzug", self.workflow.get_card_settlement(self.card).data_revision)
        undo = self.workflow.preview_rollback(RollbackSelection((april,)))
        self.workflow.execute_rollback(ExecuteRollback(undo.plan_id, undo.revision, "undo-april"))
        self.assertEqual(self.case._card_balance(), -100)

    def test_credit_with_unclear_text_leaves_the_payment_open(self):
        self.case._import("januar.pdf", JANUARY)
        self.case._import("april.pdf", APRIL.replace("ÜBERWEISUNG", "SEPA-GUTSCHRIFT"))
        self.assertEqual(self.case._card_balance(), -30)
        plan = self.workflow.get_card_settlement(self.card)
        self.assertEqual(plan.proposals, (), "keine zweite Gutschrift vorschlagen")
        self.assertIn("einzug", [item.event_id for item in plan.unmatched])

    def test_refund_of_a_merchant_named_like_a_payment(self):
        self.case._import("januar.pdf", JANUARY.replace("MUSTERMARKT", "ZAHLUNGSMARKT"))
        self.case._import("erstattung.pdf", REFUND.replace("MUSTERMARKT", "ZAHLUNGSMARKT"))
        self.assertEqual(self._settle(), [("einzug", "book")])
        self.assertEqual(self.case._card_balance(), 90)

    def test_two_printed_credits_for_one_settlement_are_asked(self):
        self.case._import("januar.pdf", JANUARY)
        self._settle()
        twice = APRIL.replace("-30,00MUSTERMARKT", "+100,00ÜBERWEISUNG08.03.202607.03.2026\n-30,00MUSTERMARKT").replace("-30,00Saldo", "+70,00Saldo").replace(
            cards.DEBIT_NOTE, cards.CREDIT_NOTE)
        document = self.workflow.upload_document(DocumentUpload("zwei.pdf", make_text_pdf(twice))).document
        job = self.workflow.wait(self.workflow.start_import(ImportStart((document.document_id,))).job_id, 30)
        asked = [state for state in self.workflow.get_import_review_state(job.import_id).items if not state.resolved]
        self.assertEqual(len(asked), 2)
        self.assertTrue(all({"accept_unmatched", "link"} <= set(state.allowed_actions) for state in asked))

    def test_merchant_refund_is_no_card_payment(self):
        self.case._import("januar.pdf", JANUARY)
        self.case._import("erstattung.pdf", REFUND)
        self.assertEqual(self._settle(), [("einzug", "book")], "nicht mit der gleich hohen Erstattung verknüpft")
        self.assertEqual(self.case._card_balance(), 90)


class SpinOffReviewTests(unittest.TestCase):
    """Befund 12."""

    def _case(self):
        LINK.start()
        self.addCleanup(LINK.stop)
        case = actions.DocumentCorporateActionTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        source = case.store.save_instrument(InstrumentInput("Muster Konzern AG", "security", isin="DE0007100000", wkn="710000"), None)
        target = case.store.save_instrument(InstrumentInput("Muster Sparte AG", "security", isin="DE000DTR0CK8"), None)
        case._import(actions.SPIN_STATEMENT, "stand.pdf", "stand")
        depot = case.depot.account_id

        def manual(day):
            return case.workflow.apply_capital_action(CapitalActionInput(
                "hand", "spin_off", day, depot, source.instrument_id, depot, target.instrument_id, ExactValue("15.43892"),
                ExactValue("7.71946"), "von Hand", case.workflow._data_revision()))
        return case, manual

    def _count(self, case):
        with closing(case.store.connect()) as connection:
            return connection.execute("SELECT count(*) FROM events WHERE kind='capital_spin_off'").fetchone()[0]

    def test_receipt_after_manual_entry_stays_open(self):
        case, manual = self._case()
        manual(date(2026, 12, 12))
        case._import(actions.SPIN_OFF, "beleg.pdf", "beleg")
        self.assertEqual(self._count(case), 1)
        self.assertIn("schon gebucht", case._records()[0][-1])

    def test_manual_entry_after_receipt_is_refused(self):
        case, manual = self._case()
        case._import(actions.SPIN_OFF, "beleg.pdf", "beleg")
        with self.assertRaises(ApplicationError) as caught:
            manual(date(2026, 12, 10))
        self.assertEqual((caught.exception.code, self._count(case)), (ErrorCode.POSSIBLE_DUPLICATE, 1))


if __name__ == "__main__":
    unittest.main()
