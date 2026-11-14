import tempfile
import unittest
from datetime import date
from pathlib import Path

from portman_v10.application.contracts import (
    AccountInput, ApplicationError, CashFlowClassificationInput, ErrorCode, InstrumentInput, Search, TransactionSummary,
)
from portman_v10.application.fake_service import FakeService
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore


class TransferSuggestionTests(unittest.TestCase):
    """Übertragsvorschläge: nur exakte Gegenbeträge zwischen eigenen Geldkonten, nie automatische Verknüpfung."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="portman-v10-transfer-")
        self.addCleanup(temp.cleanup)
        self.store = SQLiteStore(Path(temp.name) / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank A", "EUR"), None).account_id
        self.savings = self.store.save_account(AccountInput("Tagesgeld", "cash", "savings", "Bank B", "EUR"), None).account_id
        self.usd = self.store.save_account(AccountInput("USD-Konto", "cash", "checking", "Bank B", "USD"), None).account_id
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank A"), None).account_id
        self.fund = self.store.save_instrument(InstrumentInput("Fonds", "fund", isin="DE0008474511"), None).instrument_id

    def _cash(self, event_id, account_id, day, amount, currency="EUR"):
        self.store.save_event(PersistedEventInput(
            EventInput(event_id, "CASH_BOOKING", day),
            (PositionInput(f"pos-{event_id}", account_id, day, currency, ExactValue(amount)),),
        ))

    def _revision(self):
        return self.store.search_transactions(Search(limit=1)).data_revision

    def test_exact_opposite_amounts_on_different_accounts_within_tolerance(self):
        self._cash("out", self.giro, date(2026, 3, 2), "-250.5")
        self._cash("in", self.savings, date(2026, 3, 4), "250.5")
        self._cash("in-late", self.savings, date(2026, 3, 9), "250.5")      # 7 Tage: außerhalb
        self._cash("in-other-amount", self.savings, date(2026, 3, 2), "250.51")
        self._cash("in-same-account", self.giro, date(2026, 3, 2), "250.5")
        self._cash("in-usd", self.usd, date(2026, 3, 2), "250.5", "USD")

        page = self.store.list_transfer_suggestions()
        self.assertEqual([(item.outflow.event_id, item.inflow.event_id) for item in page.items], [("out", "in")])
        suggestion = page.items[0]
        self.assertEqual((suggestion.outflow.amount.text, suggestion.inflow.amount.text), ("-250.5", "250.5"))
        self.assertEqual((suggestion.outflow.account_id, suggestion.inflow.account_id), (self.giro, self.savings))
        self.assertEqual(suggestion.day_difference, 2)
        self.assertFalse(suggestion.ambiguous)
        self.assertFalse(page.truncated)
        self.assertEqual(
            [(item.outflow.event_id, item.inflow.event_id) for item in self.store.list_transfer_suggestions(max_day_difference=7).items],
            [("out", "in"), ("out", "in-late")])

    def test_suggestions_do_not_link_and_confirmation_removes_the_pair(self):
        self._cash("out", self.giro, date(2026, 3, 2), "-100")
        self._cash("in", self.savings, date(2026, 3, 2), "100")
        revision = self._revision()
        self.store.list_transfer_suggestions()
        self.assertEqual(self._revision(), revision)
        self.assertIsNone(self.store.get_transaction("out").summary.transfer_pair_event_id)

        self.store.classify_cash_flow(CashFlowClassificationInput("out", "internal_transfer", revision, "in"))
        self.assertEqual(self.store.list_transfer_suggestions().items, ())
        self.assertEqual(self.store.get_transaction("in").summary.transfer_pair_event_id, "out")

    def test_clear_all_manual_transfer_confirmations_is_atomic_revisioned_and_pair_audited(self):
        for event_id, account, amount in (
            ("out-1", self.giro, "-10"), ("in-1", self.savings, "10"),
            ("out-2", self.giro, "-20"), ("in-2", self.savings, "20"),
            ("external", self.savings, "30"),
        ):
            self._cash(event_id, account, date(2026, 3, 2), amount)
        revision = self._revision()
        self.store.classify_cash_flow(CashFlowClassificationInput("out-1", "internal_transfer", revision, "in-1"))
        revision = self._revision()
        self.store.classify_cash_flow(CashFlowClassificationInput("out-2", "internal_transfer", revision, "in-2"))
        revision = self._revision()
        self.store.classify_cash_flow(CashFlowClassificationInput("external", "income", revision))

        summary = self.store.get_transfer_confirmation_summary()
        self.assertEqual(summary.pair_count, 2)
        with self.assertRaises(ApplicationError) as stale:
            self.store.clear_all_transfer_confirmations(summary.data_revision - 1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        self.assertEqual(self.store.get_transfer_confirmation_summary().pair_count, 2)

        cleared = self.store.clear_all_transfer_confirmations(summary.data_revision)
        self.assertEqual(cleared, 2)
        self.assertEqual(self.store.get_transfer_confirmation_summary().pair_count, 0)
        for event_id in ("out-1", "in-1", "out-2", "in-2"):
            detail = self.store.get_transaction(event_id).summary
            self.assertEqual(detail.cash_flow_classification, "unknown")
            self.assertIsNone(detail.transfer_pair_event_id)
            audit = self.store.list_audit_changes("cash_flow_classification", event_id)
            self.assertEqual(audit.items[0].operation, "delete")
            self.assertIsNone(audit.items[0].after_json)
        self.assertEqual(self.store.get_transaction("external").summary.cash_flow_classification, "income")
        no_op_revision = self.store.get_transfer_confirmation_summary().data_revision
        self.assertEqual(self.store.clear_all_transfer_confirmations(no_op_revision), 0)
        self.assertEqual(self.store.get_transfer_confirmation_summary().data_revision, no_op_revision)

    def test_ambiguous_candidates_are_marked(self):
        self._cash("out", self.giro, date(2026, 3, 2), "-100")
        self._cash("in-1", self.savings, date(2026, 3, 2), "100")
        self._cash("in-2", self.usd, date(2026, 3, 3), "100", "USD")  # andere Währung: kein Kandidat
        self._cash("in-3", self.savings, date(2026, 3, 3), "100")
        items = self.store.list_transfer_suggestions().items
        self.assertEqual([(item.inflow.event_id, item.ambiguous) for item in items], [("in-1", True), ("in-3", True)])

    def test_manual_classification_and_mixed_events_are_excluded(self):
        self._cash("out", self.giro, date(2026, 3, 2), "-100")
        self._cash("in", self.savings, date(2026, 3, 2), "100")
        self.store.classify_cash_flow(CashFlowClassificationInput("in", "external_inflow", self._revision()))
        self.store.save_event(PersistedEventInput(
            EventInput("buy", "BUY", date(2026, 3, 2)),
            (PositionInput("pos-buy-cash", self.savings, date(2026, 3, 2), "EUR", ExactValue("100")),
             PositionInput("pos-buy-qty", self.depot, date(2026, 3, 2), instrument_id=self.fund, quantity=ExactValue("1"))),
        ))
        self.assertEqual(self.store.list_transfer_suggestions().items, ())

    def test_multi_cash_position_events_propose_exact_legs_and_mark_ambiguity(self):
        day = date(2026, 3, 2)
        other = self.store.save_account(AccountInput("Drittes Giro", "cash", "checking", "Bank C", "EUR"), None).account_id
        self.store.save_event(PersistedEventInput(
            EventInput("multi-out", "CASH_BOOKING", day),
            (PositionInput("multi-out-70", self.giro, day, "EUR", ExactValue("-70")),
             PositionInput("multi-out-5", self.savings, day, "EUR", ExactValue("-5"))),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput("multi-in", "CASH_BOOKING", day),
            (PositionInput("multi-in-70", self.savings, day, "EUR", ExactValue("70")),
             PositionInput("multi-in-5", other, day, "EUR", ExactValue("5"))),
        ))

        suggestions = self.store.list_transfer_suggestions().items
        by_amount = {(item.outflow.amount.text, item.inflow.amount.text): item for item in suggestions
                     if (item.outflow.event_id, item.inflow.event_id) == ("multi-out", "multi-in")}
        self.assertEqual(set(by_amount), {("-70", "70"), ("-5", "5")})
        self.assertEqual((by_amount[("-70", "70")].outflow.position_id,
                          by_amount[("-70", "70")].inflow.position_id), ("multi-out-70", "multi-in-70"))
        self.assertTrue(all(item.ambiguous for item in by_amount.values()))

    def test_limit_marks_truncation_and_bounds_are_validated(self):
        for index in range(3):
            self._cash(f"out-{index}", self.giro, date(2026, 3, 2 + index), "-10")
            self._cash(f"in-{index}", self.savings, date(2026, 3, 2 + index), "10")
        self.assertEqual(len(self.store.list_transfer_suggestions(max_day_difference=0, limit=10_000).items), 3)
        page = self.store.list_transfer_suggestions(max_day_difference=0, limit=2)
        self.assertEqual(len(page.items), 2)
        self.assertTrue(page.truncated)
        self.assertEqual(page.items[0].outflow.event_id, "out-2")  # neueste zuerst
        for kwargs in ({"max_day_difference": -1}, {"max_day_difference": 32}, {"limit": 0}, {"limit": 10_001}):
            with self.assertRaises(ApplicationError) as raised:
                self.store.list_transfer_suggestions(**kwargs)
            self.assertEqual(raised.exception.code, ErrorCode.VALIDATION_ERROR)


class FakeTransferSuggestionTests(unittest.TestCase):
    def test_fake_service_suggests_exact_pair_and_drops_it_after_confirmation(self):
        service = FakeService()
        day = date(2026, 5, 1)
        for event_id, account, amount in (("fake-out", "demo-giro", "-5"), ("fake-in", "demo-savings", "5"), ("fake-other", "demo-savings", "6")):
            service.transactions[event_id] = TransactionSummary(event_id, day, "CASH_BOOKING", event_id, (account,), (), ExactValue(amount), "EUR")
        page = service.list_transfer_suggestions()
        pairs = [(item.outflow.event_id, item.inflow.event_id) for item in page.items]
        self.assertIn(("fake-out", "fake-in"), pairs)
        self.assertNotIn(("fake-out", "fake-other"), pairs)
        service.classify_cash_flow(CashFlowClassificationInput("fake-out", "internal_transfer", service.data_revision, "fake-in"))
        self.assertNotIn(("fake-out", "fake-in"), [(item.outflow.event_id, item.inflow.event_id) for item in service.list_transfer_suggestions().items])
        summary = service.get_transfer_confirmation_summary()
        self.assertEqual(summary.pair_count, 1)
        self.assertEqual(service.clear_all_transfer_confirmations(summary.data_revision), 1)
        self.assertEqual(service.get_transfer_confirmation_summary().pair_count, 0)
        self.assertIsNone(service.get_transaction("fake-in").summary.transfer_pair_event_id)


if __name__ == "__main__":
    unittest.main()
