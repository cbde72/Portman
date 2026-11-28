"""Fusion/Umtausch über den bekannten Bestand, Liste und Rücknahme von Kapitalmaßnahmen (22. November 2026).

Fall wie A0LGQL → A0LEW8: Bankreport zeigt mehr Stücke als belegte Tranchen; die belegte Tranche geht mit Kosten,
Gebühr und Kaufdatum über, der Rest ohne Einstand. Synthetische Werte."""
from datetime import date
import unittest

import test_performance_bridge as bridge_tests
from portman_v10.application.contracts import (ApplicationError, CapitalActionInput, ErrorCode, ExactValue,
                                               InstrumentInput, OpeningBalanceInput, SecurityDeliveryInput)
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore

R = RationalAmount


class CapitalActionFixture(unittest.TestCase):
    def setUp(self):
        fixture = bridge_tests.PerformanceBridgeTest("test_validation_and_workflow_wiring")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture, self.store = fixture, fixture.store
        self.depot, self.fund = fixture.depot.account_id, fixture.fund.instrument_id
        self.target = self.store.save_instrument(InstrumentInput("Fonds Neu", "fund", isin="IE0000000001"), None).instrument_id
        # Belegt: 4 Stück aus einer Eröffnung mit Kosten; laut Bank 10 Stück (6 ohne Kaufbeleg).
        self.store.record_opening(OpeningBalanceInput(
            "open-fund", self.depot, date(2025, 12, 31), instrument_id=self.fund, quantity=ExactValue("4"),
            acquired_on=date(2020, 1, 15), acquisition_cost=ExactValue("40"), cost_currency="EUR"))
        with self.store.transaction() as connection:
            connection.execute("UPDATE acquisition_lots SET fee_decimal='2',fee_currency='EUR' WHERE lot_id='opening-lot-open-fund'")
        fixture._report("rep-1", "2026-01-31", ((fixture.fund, "10", "1000", "100"),))
        self._rebuild()
        self.workflow = ImportWorkflow(self.store, fixture.root)
        self.addCleanup(self.workflow.close)

    def _rebuild(self):
        with self.store.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._rebuild_balance_index(connection, revision)

    def _revision(self):
        return self.store.check_integrity().data_revision

    def _merge(self, quantity="10", day=date(2026, 2, 15), event_id="merge-1"):
        return self.workflow.apply_capital_action(CapitalActionInput(
            event_id, "merger", day, self.depot, self.fund, self.depot, self.target, ExactValue(quantity),
            ExactValue(quantity), "Verschmelzung Fonds A in Fonds Neu", self._revision()))

    def _quantities(self, day):
        overview = self.store.get_overview(day, (self.depot,))
        return {line.instrument_id: line.value.text for line in overview.lines if line.instrument_id and line.value is not None}


class CapitalActionTests(CapitalActionFixture):
    def test_split_revert_uses_net_quantity_after_later_sale(self):
        split_stock = self.target
        self.fixture._report("split-stock", "2026-02-28", ((self.store.get_instrument(split_stock), "10", "100", "10"),))
        self._rebuild()
        self.workflow.apply_capital_action(CapitalActionInput(
            "split-net", "split", date(2026, 3, 1), self.depot, split_stock, self.depot, split_stock,
            ExactValue("10"), ExactValue("30"), "Split 1:3", self._revision()))
        self.store.save_event(PersistedEventInput(
            EventInput("split-later-sale", "SELL", date(2026, 3, 10)),
            (PositionInput("split-later-sale-position", self.depot, date(2026, 3, 10),
                           instrument_id=split_stock, quantity=ExactValue("-8")),),
        ))
        action, = self.workflow.list_capital_actions(self.depot)
        self.assertEqual(action.revert_blockers, (), "22 Stück vorhanden; Rücknahme stellt 2 Stück wieder her")
        self.workflow.revert_capital_action("split-net", self._revision())
        self.assertEqual(self._quantities(date(2026, 3, 10))[split_stock], "2")

    def test_merger_over_known_stock_transfers_documented_lot_and_rest_without_cost(self):
        report = self._merge()
        self.assertEqual(report.uncovered_quantity, ExactValue("6"))
        self.assertEqual(self._quantities(date(2026, 2, 15)), {self.fund: "0", self.target: "10"})
        connection = self.store.connect()
        try:
            lot = connection.execute("SELECT original_quantity_decimal,acquired_on,original_cost_decimal,fee_decimal FROM acquisition_lots "
                                     "WHERE lot_id=?", (report.created_lot_ids[0],)).fetchone()
        finally:
            connection.close()
        self.assertEqual(tuple(lot), ("4", "2020-01-15", "40", "2"), "Kosten, Gebühr und Kaufdatum der belegten Tranche")
        (action,) = self.workflow.list_capital_actions(self.depot)
        self.assertEqual((action.kind, action.source_quantity, action.covered_quantity, action.uncovered_quantity,
                          action.manual, action.revert_blockers),
                         ("merger", ExactValue("10"), ExactValue("4"), ExactValue("6"), True, ()))
        holding = {item.instrument_id: item for item in self.store.get_depot_holdings(date(2026, 2, 15), (self.depot,)).items}
        self.assertIsNone(holding[self.target].fifo_cost_basis,
                          "Teilkosten werden nicht als vollständige Kostenbasis ausgegeben")
        self.assertEqual(holding[self.target].current_quantity, R(10))
        self.assertEqual(holding[self.target].fifo_cost_status, "unknown",
                         "die 6 Stück ohne Kaufbeleg verhindern eine vollständige FIFO-Kostenbasis")
        self.assertIsNone(holding[self.target].fifo_cost_basis)

    def test_quantity_must_match_lots_or_known_stock(self):
        with self.assertRaises(ApplicationError) as error:
            self._merge("9")
        self.assertEqual(error.exception.code, ErrorCode.VALIDATION_ERROR)
        self.assertIn("belegten Tranchenrest 4", error.exception.message)
        self.assertIn("bekannten Bestand am Stichtag (10)", error.exception.message)
        self.assertEqual(self.workflow.list_capital_actions(self.depot), ())

    def test_merger_on_report_day_uses_previous_day_stock(self):
        """Wie A0LGQL → A0LEW8: Der neue Report enthält schon das neue Wertpapier; Stichtag = Reporttag."""
        self.fixture._report("rep-2", "2026-03-01", ((self.fixture.stock, "1", "100", "100"),))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,"
                               "evidence_ids_json) VALUES('rep-2',?,'rep-2-new','10','[]')", (self.target,))
        self._rebuild()
        self._merge(day=date(2026, 3, 1))
        holdings = self.store.get_depot_holdings(date(2026, 3, 1), (self.depot,))
        history = {(item.report_id, item.instrument_id): item for item in holdings.report_history}
        self.assertEqual(self._quantities(date(2026, 3, 1))[self.target], "10", "keine Doppelzählung mit dem Report")
        self.assertEqual(self._quantities(date(2026, 3, 1))[self.fund], "0")
        self.assertIsNone(history[("rep-2", self.target)].difference, "erster Report des neuen Wertpapiers ohne Vorreport")

    def test_revert_restores_previous_state(self):
        before = self._quantities(date(2026, 2, 20))
        self._merge()
        revision = self.workflow.revert_capital_action("merge-1", self._revision())
        self.assertGreater(revision, 0)
        self.assertEqual(self._quantities(date(2026, 2, 20)), before)
        self.assertEqual(self.workflow.list_capital_actions(self.depot), ())
        connection = self.store.connect()
        try:
            self.assertIsNone(connection.execute("SELECT 1 FROM acquisition_lots WHERE instrument_id=?", (self.target,)).fetchone())
            self.assertEqual(connection.execute("SELECT count(*) FROM lot_allocations WHERE event_id='merge-1'").fetchone()[0], 0)
            change = connection.execute("SELECT action FROM change_log WHERE entity_type='capital_action' ORDER BY rowid DESC LIMIT 1").fetchone() \
                if connection.execute("SELECT 1 FROM sqlite_master WHERE name='change_log'").fetchone() else None
        finally:
            connection.close()
        if change is not None:
            self.assertEqual(change[0], "delete")
        self._merge(event_id="merge-2")  # Erneut buchbar: Tranche wieder vollständig verfügbar
        (action,) = self.workflow.list_capital_actions(self.depot)
        self.assertEqual(action.covered_quantity, ExactValue("4"))

    def test_revert_blocked_when_new_lot_is_used_and_stale_revision(self):
        self._merge()
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.revert_capital_action("merge-1", self._revision() - 1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "out-1", "outbound", self.depot, self.target, ExactValue("2"), date(2026, 3, 10), self._revision()))
        (action,) = self.workflow.list_capital_actions(self.depot)
        self.assertEqual(action.revert_blockers[0], "Die neuen Tranchen werden bereits von einem späteren Vorgang verwendet")
        with self.assertRaises(ApplicationError) as blocked:
            self.workflow.revert_capital_action("merge-1", self._revision())
        self.assertEqual(blocked.exception.code, ErrorCode.DEPENDENCY_CONFLICT)

    def test_merger_without_any_documented_lot(self):
        """Wie bei einer Fondsfusion: keine Kaufbelege, Bestand nur laut Bank."""
        stock = self.fixture.stock.instrument_id
        self.fixture._report("rep-3", "2026-01-31", ((self.fixture.stock, "3", "300", "100"),))
        self._rebuild()
        report = self.workflow.apply_capital_action(CapitalActionInput(
            "exchange-1", "exchange", date(2026, 2, 10), self.depot, stock, self.depot, self.target, ExactValue("3"),
            ExactValue("3"), "Umtausch", self._revision()))
        self.assertEqual((report.created_lot_ids, report.uncovered_quantity), ((), ExactValue("3")))
        self.assertEqual(self._quantities(date(2026, 2, 10))[self.target], "3")
        self.workflow.revert_capital_action("exchange-1", self._revision())
        self.assertEqual(self._quantities(date(2026, 2, 10)).get(self.target), None)


class CapitalActionSuggestionTests(CapitalActionFixture):
    """Schritt 2: Wechsel aus aufeinanderfolgenden vollständigen Reports vorschlagen (nur lesend)."""

    def _report_with(self, report_id, day, rows):
        """rows: (instrument_id, Stückzahl) – auch für Wertpapiere außerhalb des Fixtures."""
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                               "VALUES(?,?,?,?,?,1)", (report_id, report_id, "perf-report", self.depot, day))
            for index, (instrument_id, quantity) in enumerate(rows):
                connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,"
                                   "evidence_ids_json) VALUES(?,?,?,?,'[]')", (report_id, instrument_id, f"{report_id}-{index}", quantity))
        self._rebuild()

    def test_change_between_reports_is_suggested_until_booked(self):
        self._report_with("rep-2", "2026-03-01", ((self.target, "10"),))
        (suggestion,) = self.workflow.suggest_capital_actions(self.depot)
        self.assertEqual((suggestion.previous_report_as_of, suggestion.report_as_of, suggestion.source_instrument_id,
                          suggestion.destination_instrument_id, suggestion.quantity, suggestion.warnings),
                         (date(2026, 1, 31), date(2026, 3, 1), self.fund, self.target, ExactValue("10"), ()))
        self._merge(day=date(2026, 3, 1))
        self.assertEqual(self.workflow.suggest_capital_actions(self.depot), (), "gebuchte Maßnahme entfällt")
        self.workflow.revert_capital_action("merge-1", self._revision())
        self.assertEqual(len(self.workflow.suggest_capital_actions(self.depot)), 1, "nach Rücknahme wieder vorgeschlagen")

    def test_back_and_forth_is_flagged_as_possible_duplicate(self):
        self._report_with("rep-2", "2026-03-01", ((self.target, "10"),))
        self._report_with("rep-3", "2026-04-01", ((self.fund, "10"),))
        first, second = self.workflow.suggest_capital_actions(self.depot)
        self.assertIn("Das alte Wertpapier taucht später wieder auf; möglicherweise doppelt angelegt", first.warnings)
        self.assertIn("Das neue Wertpapier war schon früher im Depot; möglicherweise doppelt angelegt", second.warnings)

    def test_ambiguous_quantity_and_unmatched_changes(self):
        other = self.store.save_instrument(InstrumentInput("Fonds Drei", "fund", isin="LU0000000003"), None).instrument_id
        self._report_with("rep-2", "2026-03-01", ((self.target, "10"), (other, "10")))
        suggestions = self.workflow.suggest_capital_actions(self.depot)
        self.assertEqual({item.destination_instrument_id for item in suggestions}, {self.target, other})
        self.assertTrue(all("Stückzahl passt zu mehreren Wertpapieren; Zuordnung prüfen" in item.warnings for item in suggestions))
        self._report_with("rep-3", "2026-04-01", ((self.target, "10"), (other, "7")))
        self.assertEqual(len(self.workflow.suggest_capital_actions(self.depot)), 2, "Mengenänderung ohne Wechsel ist kein Vorschlag")
        with self.assertRaises(ApplicationError) as missing:
            self.workflow.suggest_capital_actions("kein-depot")
        self.assertEqual(missing.exception.code, ErrorCode.NOT_FOUND)


if __name__ == "__main__":
    unittest.main()
