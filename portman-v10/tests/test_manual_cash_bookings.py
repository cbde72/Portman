"""Manuelle Geldbuchungen ohne Beleg (Nutzerauftrag 21. Dezember 2026): Saldo, Dublette, Revision, Rücknahme."""
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountInput, ApplicationError, CashFlowClassificationInput, ErrorCode, ManualCashBookingInput, OpeningBalanceInput, Search,
)
from portman_v10.application.fake_service import FakeService
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore


class ManualCashBookingTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = SQLiteStore(Path(temporary.name) / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, Path(temporary.name))
        self.addCleanup(self.workflow.close)
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank A", "EUR"), None)
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank A"), None)
        self.store.record_opening(OpeningBalanceInput("start", self.giro.account_id, date(2026, 1, 2), currency="EUR",
                                                      amount=ExactValue("100")))

    def _revision(self):
        return self._query("SELECT data_revision FROM app_state")[0][0]

    def _query(self, sql, *args):
        connection = self.store.connect()
        try:
            return [tuple(row) for row in connection.execute(sql, args)]
        finally:
            connection.close()

    def _balance(self, day):
        rows = self._query("SELECT value_decimal,completeness FROM balance_index WHERE account_id=? AND asset_key='CURRENCY:EUR' "
                           "AND as_of<=? ORDER BY as_of DESC LIMIT 1", self.giro.account_id, day.isoformat())
        return rows[0] if rows else None

    def _book(self, booking_id, amount, day=date(2026, 2, 1), **extra):
        return self.workflow.record_manual_cash_booking(ManualCashBookingInput(
            booking_id, extra.pop("account_id", self.giro.account_id), day, ExactValue(amount), extra.pop("currency", "EUR"),
            self._revision(), **extra))

    def test_deposit_and_withdrawal_change_balance_from_their_day_and_are_searchable(self):
        saved = self._book("einzahlung", "50.25", purpose="Bareinzahlung", counterparty="Ich selbst")
        self.assertEqual((saved.amount.text, saved.currency, saved.event_id), ("50.25", "EUR", "manual-cash-einzahlung"))
        self._book("abhebung", "-20", day=date(2026, 3, 1), purpose="Barabhebung")
        self.assertEqual(self._balance(date(2026, 1, 31)), ("100", "complete"))
        self.assertEqual(self._balance(date(2026, 2, 1)), ("150.25", "complete"))
        self.assertEqual(self._balance(date(2026, 3, 1)), ("130.25", "complete"))
        page = self.workflow.search_transactions(Search(text="Bareinzahlung", account_ids=(self.giro.account_id,)))
        self.assertEqual(len(page.items), 1)
        self.assertEqual([item.booking_id for item in self.workflow.list_manual_cash_bookings(self.giro.account_id)],
                         ["abhebung", "einzahlung"], "neueste zuerst")
        self.assertEqual(self._query("SELECT source_kind FROM import_contributions WHERE event_id='manual-cash-einzahlung'"),
                         [("manual",)])
        audit = self._query("SELECT entity_type,entity_id,operation,after_json FROM manual_change_log "
                            "WHERE entity_type='manual_cash_booking' ORDER BY audit_id")
        self.assertEqual([row[:3] for row in audit], [("manual_cash_booking", "einzahlung", "create"),
                                                      ("manual_cash_booking", "abhebung", "create")])
        self.assertEqual(json.loads(audit[0][3])["amount"], "50.25")

    def test_duplicate_stale_revision_wrong_account_and_currency_are_rejected(self):
        self._book("einmal", "10")
        cases = (
            (lambda: self._book("einmal", "10"), ErrorCode.POSSIBLE_DUPLICATE),
            (lambda: self.workflow.record_manual_cash_booking(ManualCashBookingInput(
                "alt", self.giro.account_id, date(2026, 2, 1), ExactValue("1"), "EUR", self._revision() - 1)),
             ErrorCode.STALE_REVISION),
            (lambda: self._book("depot", "10", account_id=self.depot.account_id), ErrorCode.VALIDATION_ERROR),
            (lambda: self._book("usd", "10", currency="USD"), ErrorCode.VALIDATION_ERROR),
        )
        for action, code in cases:
            with self.assertRaises(ApplicationError) as raised:
                action()
            self.assertEqual(raised.exception.code, code)
        self.assertEqual(self._balance(date(2026, 2, 1)), ("110", "complete"), "abgelehnte Buchungen ändern nichts")
        with self.assertRaises(ValueError):
            ManualCashBookingInput("null", self.giro.account_id, date(2026, 2, 1), ExactValue("0"), "EUR", 1)

    def test_rollback_restores_balance_and_is_blocked_by_classification(self):
        self._book("weg", "70")
        self.workflow.delete_manual_cash_booking("weg", self._revision())
        self.assertEqual(self._balance(date(2026, 2, 1)), ("100", "complete"))
        self.assertEqual(self._query("SELECT count(*) FROM events WHERE event_id='manual-cash-weg'"), [(0,)])
        self.assertEqual(self._query("SELECT operation FROM manual_change_log WHERE entity_id='weg' ORDER BY audit_id"),
                         [("create",), ("delete",)])
        with self.assertRaises(ApplicationError) as missing:
            self.workflow.delete_manual_cash_booking("weg", self._revision())
        self.assertEqual(missing.exception.code, ErrorCode.NOT_FOUND)
        self._book("bleibt", "5")
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.delete_manual_cash_booking("bleibt", self._revision() - 1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        self.workflow.classify_cash_flow(CashFlowClassificationInput("manual-cash-bleibt", "external_inflow", self._revision()))
        with self.assertRaises(ApplicationError) as blocked:
            self.workflow.delete_manual_cash_booking("bleibt", self._revision())
        self.assertEqual(blocked.exception.code, ErrorCode.DEPENDENCY_CONFLICT)

    def test_fake_service_follows_the_same_contract(self):
        fake = FakeService()
        account = fake.save_account(AccountInput("Giro", "cash", "checking", "Bank A", "EUR"), None)
        saved = fake.record_manual_cash_booking(ManualCashBookingInput(
            "f1", account.account_id, date(2026, 2, 1), ExactValue("5"), "EUR", fake.data_revision))
        self.assertEqual(fake.list_manual_cash_bookings(account.account_id), (saved,))
        with self.assertRaises(ApplicationError) as duplicate:
            fake.record_manual_cash_booking(ManualCashBookingInput(
                "f1", account.account_id, date(2026, 2, 1), ExactValue("5"), "EUR", fake.data_revision))
        self.assertEqual(duplicate.exception.code, ErrorCode.POSSIBLE_DUPLICATE)
        fake.delete_manual_cash_booking("f1", fake.data_revision)
        self.assertEqual(fake.list_manual_cash_bookings(), ())


if __name__ == "__main__":
    unittest.main()
