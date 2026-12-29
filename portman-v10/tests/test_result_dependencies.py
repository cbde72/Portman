"""Gezielte Regressionen für die selektive Gültigkeit dauerhaft gespeicherter Ansichten."""
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from portman_v10.application.contracts import (
    AccountInput, DepotHoldings, ExchangeRateInput, InstrumentInput, ManualCashBookingInput,
    MarketPriceInput, OpeningBalanceInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.result_dependencies import Dependency, ResultDependencies
from portman_v10.infrastructure.result_store import ResultStore
from portman_v10.infrastructure.sqlite_store import SQLiteStore

DAY = date(2026, 12, 13)
NOW = datetime.now().astimezone().isoformat()


class ResultDependencyTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.d1 = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None).account_id
        self.d2 = self.store.save_account(AccountInput("Depot B", "position", "depot", "Bank B"), None).account_id
        self.cash = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank A", currency="EUR"), None).account_id
        self.stock = self.store.save_instrument(InstrumentInput("Aktie", "stock"), None).instrument_id
        self.fund = self.store.save_instrument(InstrumentInput("Fonds", "fund"), None).instrument_id
        self.store.record_opening(OpeningBalanceInput("a", self.d1, DAY - timedelta(days=1), instrument_id=self.stock,
                                                     quantity=ExactValue("2")))
        self.store.record_opening(OpeningBalanceInput("b", self.d2, DAY - timedelta(days=1), instrument_id=self.fund,
                                                     quantity=ExactValue("3")))
        self._price(self.stock, "10", currency="USD")
        self._price(self.fund, "20")
        self.workflow = self._workflow()
        self.calls = {}

    def _workflow(self):
        workflow = ImportWorkflow(self.store, self.root, result_store=ResultStore(self.root / "rechenstand.sqlite"))
        self.addCleanup(workflow.close)
        return workflow

    def _price(self, instrument, value, currency="EUR", day=DAY):
        self.store.save_market_price(MarketPriceInput(instrument, day, ExactValue(value), currency,
                                                       "kurs-api:test", NOW, "complete"))

    def _result(self, kind, params):
        def compute():
            self.calls[(kind, params)] = self.calls.get((kind, params), 0) + 1
            return DepotHoldings(DAY, int(self.workflow.get_result_stamp().split(":")[0]), ())
        return self.workflow._stored(kind, params, compute, allow_stale=False)

    def test_price_updates_only_affected_depot_and_aggregates(self):
        params = [(DAY, (self.d1,), (False,)), (DAY, (self.d2,), (False,)), (DAY, (), (False,))]
        for args in params:
            self._result("depotbestand", args)
        self._result("steuerjahr", (DAY.year, None, 500))
        self._result("buchungsanzahl", ())
        self._result("vorabpauschale", (DAY,))
        self._price(self.stock, "11", currency="USD")
        for args in params:
            value = self._result("depotbestand", args)
            self.assertEqual(value.data_revision, int(self.workflow.get_result_stamp().split(":")[0]))
        self._result("steuerjahr", (DAY.year, None, 500))
        self._result("buchungsanzahl", ())
        self._result("vorabpauschale", (DAY,))
        self.assertEqual([self.calls[("depotbestand", args)] for args in params], [2, 1, 2])
        self.assertEqual(self.calls[("steuerjahr", (DAY.year, None, 500))], 1)
        self.assertEqual(self.calls[("buchungsanzahl", ())], 1)
        self.assertEqual(self.calls[("vorabpauschale", (DAY,))], 1)
        # Dauerhaft gültig auch nach Neustart.
        self.workflow = self._workflow()
        self._result("depotbestand", params[1])
        self.assertEqual(self.calls[("depotbestand", params[1])], 1)

    def test_fx_updates_the_relevant_api_currency(self):
        first = (DAY, (self.d1,), (False,))
        second = (DAY, (self.d2,), (False,))
        self._result("depotbestand", first)
        self._result("depotbestand", second)
        self.store.save_exchange_rate(ExchangeRateInput("EUR", "USD", DAY, ExactValue("1.1"), "test", NOW))
        self._result("depotbestand", first)
        self._result("depotbestand", second)
        self.assertEqual(self.calls[("depotbestand", first)], 2)
        self.assertEqual(self.calls[("depotbestand", second)], 1)

    def test_cash_booking_preserves_depot_but_changes_wealth(self):
        args = (DAY, (self.d1,), (False,))
        self._result("depotbestand", args)
        self._result("vermoegen-institut", (DAY,))
        self._result("buchungsanzahl", ())
        rev = int(self.workflow.get_result_stamp().split(":")[0])
        self.workflow.record_manual_cash_booking(ManualCashBookingInput("cash-test", self.cash, DAY, ExactValue("1"), "EUR", rev))
        self._result("depotbestand", args)
        self._result("vermoegen-institut", (DAY,))
        self._result("buchungsanzahl", ())
        self.assertEqual(self.calls[("depotbestand", args)], 1)
        self.assertEqual(self.calls[("vermoegen-institut", (DAY,))], 2)
        self.assertEqual(self.calls[("buchungsanzahl", ())], 2)

    def test_unlogged_revision_cannot_reuse(self):
        before = self.workflow.get_result_stamp()
        self._price(self.stock, "11", currency="USD")
        with self.store.transaction() as con:
            self.store._bump_metadata_revision(con)
        after = self.workflow.get_result_stamp()
        dep = Dependency("steuerjahr", tax_year=2026)
        self.assertFalse(ResultDependencies(self.store, after).can_reuse(dep, before))

    def test_future_market_change_preserves_historical_result(self):
        before = self.workflow.get_result_stamp()
        self._price(self.stock, "11", currency="USD", day=DAY + timedelta(days=20))
        after = self.workflow.get_result_stamp()
        dep = Dependency("renditen", DAY.isoformat(), (self.d1,), "EUR")
        self.assertTrue(ResultDependencies(self.store, after).can_reuse(dep, before))

    def test_simple_import_is_scoped_but_rollback_is_conservative(self):
        before = self.workflow.get_result_stamp()
        with self.store.transaction() as con:
            con.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('imp',?,'committed',1)", (NOW,))
            con.execute("INSERT INTO events(event_id,kind,booking_date,completeness,revision) "
                        "VALUES('ev','BUY',?,'complete',1)", (DAY.isoformat(),))
            con.execute("INSERT INTO positions(position_id,event_id,account_id,instrument_id,quantity_decimal,effective_date) "
                        "VALUES('pos','ev',?,?, '1',?)", (self.d1, self.stock, DAY.isoformat()))
            con.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,source_kind,target_type,"
                        "field_name,action,created_at) VALUES('co','imp','ev','import','event','event','create',?)", (NOW,))
            revision = self.store._bump_metadata_revision(con)
            self.store._record_import_change_feed(con, ("imp",), revision)
        after = self.workflow.get_result_stamp()
        changes = ResultDependencies(self.store, after)
        a = Dependency("renditen", DAY.isoformat(), (self.d1,), "EUR")
        b = Dependency("renditen", DAY.isoformat(), (self.d2,), "EUR")
        self.assertFalse(changes.can_reuse(a, before))
        self.assertTrue(changes.can_reuse(b, before))
        with self.store.transaction() as con:
            con.execute("UPDATE imports SET status='rolled_back' WHERE import_id='imp'")
            revision = self.store._bump_metadata_revision(con)
            self.store._record_import_change_feed(con, ("imp",), revision)
        self.assertFalse(ResultDependencies(self.store, self.workflow.get_result_stamp()).can_reuse(b, after))

    def test_base_rate_only_invalidates_forecast_for_its_year(self):
        from portman_v10.application.contracts import BaseRateInput
        before = self.workflow.get_result_stamp()
        self.store.save_base_rate(BaseRateInput(DAY.year, ExactValue("0.02"), "test", DAY, None))
        changes = ResultDependencies(self.store, self.workflow.get_result_stamp())
        self.assertTrue(changes.can_reuse(Dependency("steuerjahr", tax_year=DAY.year), before))
        self.assertFalse(changes.can_reuse(Dependency("vorabpauschale", DAY.isoformat()), before))
        self.assertTrue(changes.can_reuse(Dependency("vorabpauschale", date(DAY.year - 1, 12, 31).isoformat()), before))

    def test_kept_precomputed_entry_is_not_expired_by_age(self):
        result = self.workflow.results
        result.put("key", "buchungsanzahl", self.workflow.get_result_stamp(), 1, True)
        with result._connect() as con:
            con.execute("UPDATE ergebnisse SET berechnet_am='2000-01-01T00:00:00+00:00' WHERE schluessel='key'")
        result.prune({"key"})
        self.assertIsNotNone(result.get("key"))

    def test_background_records_the_processed_revision_not_a_later_revision(self):
        from portman_v10.application.contracts import PrecomputeReport
        from portman_v10.infrastructure.background import BackgroundRunner

        class Service:
            def get_result_stamp(self):
                return "newer"

            def precompute_views(self, today, should_stop=None):
                return PrecomputeReport(1, 0, 0.1, True, result_stamp="processed")

        runner = BackgroundRunner(Service(), self.root, today=lambda: DAY)
        self.assertEqual(runner.run_precompute().outcome, "ok")
        self.assertEqual(runner._computed_for, ("processed", DAY))

    def test_secure_delivery_only_invalidates_related_depot(self):
        from portman_v10.application.contracts import SecurityDeliveryInput
        before = self.workflow.get_result_stamp()
        revision = int(before.split(":")[0])
        self.workflow.record_security_delivery(SecurityDeliveryInput("delivery-test", "inbound", self.d1, self.stock,
                                                                   ExactValue("1"), DAY, revision))
        after = self.workflow.get_result_stamp()
        changes = ResultDependencies(self.store, after)
        self.assertFalse(changes.can_reuse(Dependency("renditen", DAY.isoformat(), (self.d1,), "EUR"), before))
        self.assertTrue(changes.can_reuse(Dependency("renditen", DAY.isoformat(), (self.d2,), "EUR"), before))


if __name__ == "__main__":
    unittest.main()
