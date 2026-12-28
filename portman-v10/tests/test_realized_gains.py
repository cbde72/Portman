"""Übersicht realisierte Gewinne: Verkäufe mit FIFO-Einstand aus Kaufposten (23. November 2026)."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountInput, ApplicationError, CapitalActionInput, InstrumentInput, SecurityDeliveryInput,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput, SQLiteStore


def R(value):
    return RationalAmount.from_decimal(str(value))


class RealizedGainsFixture(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput("Verrechnung", "cash", "settlement", "Bank A", "EUR"), None)
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank A"), None)
        self.fund = self.store.save_instrument(InstrumentInput("Fonds A", "ETF", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _revision(self):
        with self.store.transaction() as connection:
            return connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]

    def _lot(self, delivery_id, day, quantity, cost, instrument=None):
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            delivery_id, "inbound", self.depot.account_id, (instrument or self.fund).instrument_id, ExactValue(quantity), day,
            self._revision(), acquired_on=day, acquisition_cost=ExactValue(cost), cost_currency="EUR"))

    def _sale(self, event_id, day, cash, quantity, components=(("fee", "5"), ("tax", "10")), instrument=None):
        positions = (PositionInput(f"{event_id}-cash", self.cash.account_id, day, "EUR", ExactValue(cash)),
                     PositionInput(f"{event_id}-qty", self.depot.account_id, day,
                                   instrument_id=(instrument or self.fund).instrument_id, quantity=ExactValue(f"-{quantity}")))
        self.store.save_event(PersistedEventInput(EventInput(event_id, "SELL", day), positions, tuple(
            ComponentInput(f"{event_id}-{index}", kind, ExactValue(amount), "EUR", None)
            for index, (kind, amount) in enumerate(components))))

    def _report(self, report_id, day, quantity):
        """Vollständiger Finanzreport als Bestandsbeleg (ohne Report bleibt der Bestand laut Index unbekannt)."""
        with self.store.transaction() as connection:
            connection.execute("INSERT OR IGNORE INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('rep-doc',?,'r.pdf','r.pdf','2026-01-01T00:00:00+00:00')", ("c" * 64,))
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,"
                               "as_of,complete) VALUES(?,?,'rep-doc',?,?,1)", (report_id, report_id, self.depot.account_id, day))
            connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,"
                               "evidence_ids_json) VALUES(?,?,?,?,'[]')", (report_id, self.fund.instrument_id, f"{report_id}-p", quantity))
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._rebuild_balance_index(connection, revision)

    def _gains(self, year=None):
        return {item.event_id: item for item in self.workflow.get_realized_gains(year).items}


class RealizedGainsTests(RealizedGainsFixture):
    def test_fifo_consumes_oldest_lots_and_proceeds_add_back_withheld_tax(self):
        self._lot("lot-a", date(2025, 1, 10), "10", "1000")
        self._lot("lot-b", date(2025, 3, 10), "10", "1200")
        self._report("r1", "2025-12-31", "20")
        self._sale("sell-1", date(2026, 6, 1), "1290", "15")
        report = self.workflow.get_realized_gains()
        gain = report.items[0]
        self.assertEqual((gain.status, gain.reason), ("known", None))
        self.assertEqual(gain.credited, R(1290))
        self.assertEqual(gain.taxes, R(10))
        self.assertEqual(gain.sale_fees, R(5))
        self.assertEqual(gain.proceeds, R(1300))  # Gutschrift + Steuer; Verkaufsgebühr steckt schon in der Gutschrift
        self.assertEqual(gain.cost, R(1600))  # 10 × 100 + 5 × 120
        self.assertEqual(gain.result, R(-300))
        self.assertEqual([(lot.acquired_on, lot.quantity, lot.cost) for lot in gain.lots],
                         [(date(2025, 1, 10), R(10), R(1000)), (date(2025, 3, 10), R(5), R(600))])
        total = report.totals[0]
        self.assertEqual((total.result, total.losses, total.gains, total.count, total.excluded_count), (R(-300), R(-300), R(0), 1, 0))
        self.assertEqual(report.years, (2026,))

    def test_missing_lots_leave_result_unknown_until_lot_is_supplied(self):
        self._lot("lot-a", date(2025, 1, 10), "5", "500")
        self._report("r1", "2025-12-31", "8")  # Bank belegt 8 Stück, 3 davon ohne Kaufposten
        self._sale("sell-1", date(2026, 6, 1), "990", "8")
        gain = self._gains()["sell-1"]
        self.assertEqual((gain.status, gain.result, gain.cost, gain.uncovered_quantity), ("unknown", None, None, R(3)))
        self.assertIn("3 Stück ohne Kaufposten", gain.reason)
        self.assertEqual(self.workflow.get_realized_gains().totals[0].excluded_count, 1)
        # Nachgereichter Kaufposten vor dem Verkauf wirkt sofort, ohne Neuimport.
        self._lot("lot-late", date(2025, 2, 1), "3", "330")
        gain = self._gains()["sell-1"]
        self.assertEqual((gain.status, gain.cost, gain.result), ("known", R(830), R(170)))

    def test_lots_not_matching_booked_stock_mark_result_uncertain_and_exclude_it_from_totals(self):
        self._lot("lot-a", date(2025, 1, 10), "10", "1000")
        self._report("r1", "2025-12-31", "15")  # Report belegt 15 Stück: 5 davon ohne Kaufposten
        self._sale("sell-1", date(2026, 6, 1), "590", "6")
        gain = self._gains()["sell-1"]
        self.assertEqual(gain.status, "uncertain")
        self.assertEqual(gain.result, R(0))  # 600 − 6 × 100, nur unter Vorbehalt
        self.assertIn("Kaufposten nach dem Verkauf 4 Stück, Bestand laut Buchungen 9 Stück", gain.reason)
        total = self.workflow.get_realized_gains().totals[0]
        self.assertEqual((total.count, total.excluded_count, total.result), (0, 1, R(0)))

    def test_sale_without_tax_components_is_uncertain_and_uses_credit_as_proceeds(self):
        self._lot("lot-a", date(2025, 1, 10), "10", "1000")
        self._report("r1", "2025-12-31", "10")
        self._sale("sell-1", date(2026, 6, 1), "1195", "10", components=(("fee", "5"),))
        gain = self._gains()["sell-1"]
        self.assertEqual((gain.status, gain.taxes, gain.proceeds, gain.result), ("uncertain", None, R(1195), R(195)))
        self.assertIn("Steuerabzug laut Beleg nicht erfasst", gain.reason)

    def test_booked_sale_consumption_is_replayed_once_and_printed_zero_tax_is_known(self):
        self._lot("lot-a", date(2025, 1, 10), "10", "100")
        self._report("r1", "2025-12-31", "10")
        self._sale("sell-1", date(2026, 6, 1), "90", "10", components=(("fee", "1"),))
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO event_components(component_id,event_id,component_type,component_subtype,amount_decimal,currency) "
                "VALUES('tax-total','sell-1','other','actually_withheld_tax','0','EUR')")
            self.store._allocate_sale_lots(connection, "sell-1", "sell-1-qty", self.depot.account_id,
                                           self.fund.instrument_id, "-10", "90", "EUR")
        gain = self._gains()["sell-1"]
        self.assertEqual((gain.status, gain.taxes, gain.cost, gain.result, gain.uncovered_quantity),
                         ("known", R(0), R(100), R(-10), R(0)))
        self.assertEqual(self.workflow.get_realized_gains().totals[0].losses, R(-10))

    def test_zero_settlement_proves_proceeds_for_sale_without_cash_position(self):
        self._lot("lot-a", date(2025, 1, 10), "1", "10")
        self._report("r1", "2025-12-31", "1")
        day = date(2026, 6, 1)
        self.store.save_event(PersistedEventInput(
            EventInput("sell-zero", "SELL", day),
            (PositionInput("sell-zero-qty", self.depot.account_id, day,
                           instrument_id=self.fund.instrument_id, quantity=ExactValue("-1")),),
            (ComponentInput("sell-zero-fee", "fee", ExactValue("0.05"), "EUR", None),)))
        self.assertIsNone(self._gains()["sell-zero"].proceeds)
        with self.store.transaction() as connection:
            connection.executemany(
                "INSERT INTO event_components(component_id,event_id,component_type,component_subtype,amount_decimal,currency)"
                " VALUES(?,'sell-zero',?,?,'0','EUR')",
                (("basis", "other", "actually_withheld_tax"), ("total", "trade_value", "settlement_amount")))
        gain = self._gains()["sell-zero"]
        self.assertEqual((gain.status, gain.proceeds, gain.cost, gain.result), ("known", R(0), R(10), R(-10)))

    def test_shares_sold_for_an_account_fee_yield_the_paid_fee(self):
        """V10-431: FNZ verkauft Anteile für das Depotentgelt; ausgezahlt wird nichts, der Erlös ist das bezahlte Entgelt."""
        self._lot("lot-a", date(2025, 1, 10), "1", "10")
        self._report("r1", "2025-12-31", "1")
        day = date(2026, 6, 1)
        self.store.save_event(PersistedEventInput(
            EventInput("sell-fee", "SELL", day),
            (PositionInput("sell-fee-qty", self.depot.account_id, day,
                           instrument_id=self.fund.instrument_id, quantity=ExactValue("-1")),),
            (ComponentInput("sell-fee-1", "fee", ExactValue("12"), "EUR", "vl_contract_fee"),
             ComponentInput("sell-fee-2", "trade_value", ExactValue("0"), "EUR", "settlement_amount"),
             ComponentInput("sell-fee-3", "tax", ExactValue("0"), "EUR", "CAPITAL_GAINS_TAX"))))
        gain = self._gains()["sell-fee"]
        self.assertEqual((gain.status, gain.proceeds, gain.cost, gain.result, gain.sale_fees), ("known", R(12), R(10), R(2), None))

    def test_whole_shares_are_sold_before_the_fraction_of_the_same_day(self):
        """V10-431: Reihenfolge der Bank am selben Tag, unabhängig von der Kennung der Buchung."""
        self._lot("lot-a", date(2025, 1, 10), "2", "100")
        self._lot("lot-b", date(2025, 3, 10), "0.5", "50")
        self._report("r1", "2025-12-31", "2.5")
        self._sale("a-bruchteil", date(2026, 6, 1), "40", "0.5", ())
        self._sale("b-ganz", date(2026, 6, 1), "160", "2", ())
        gains = self._gains()
        self.assertEqual((gains["b-ganz"].cost, gains["a-bruchteil"].cost), (R(100), R(50)))

    def test_year_and_depot_filter(self):
        self._lot("lot-a", date(2024, 1, 10), "10", "1000")
        self._sale("sell-2025", date(2025, 6, 1), "290", "2")
        self._sale("sell-2026", date(2026, 6, 1), "590", "3")
        self.assertEqual(set(self._gains(2025)), {"sell-2025"})
        report = self.workflow.get_realized_gains(2026)
        self.assertEqual(([item.event_id for item in report.items], report.years), (["sell-2026"], (2026, 2025)))
        self.assertEqual(self.workflow.get_realized_gains(None, (self.cash.account_id,)).items, ())
        with self.assertRaises(ApplicationError):
            self.workflow.get_realized_gains(None, ("gibt-es-nicht",))
        with self.assertRaises(ApplicationError):
            self.workflow.get_realized_gains(12)

    def test_lots_carried_over_by_merger_are_used_for_sale_of_new_instrument(self):
        new = self.store.save_instrument(InstrumentInput("Fonds Neu", "ETF", isin="IE0000000001"), None)
        self._lot("lot-a", date(2024, 1, 10), "10", "1000")
        self.workflow.apply_capital_action(CapitalActionInput(
            "merge", "merger", date(2025, 1, 1), self.depot.account_id, self.fund.instrument_id, self.depot.account_id,
            new.instrument_id, ExactValue("10"), ExactValue("10"), "Fusion", self._revision()))
        self._sale("sell-new", date(2026, 6, 1), "590", "4", instrument=new)
        gain = self._gains()["sell-new"]
        self.assertEqual((gain.status, gain.cost, gain.result), ("known", R(400), R(200)))
        self.assertEqual(gain.lots[0].acquired_on, date(2024, 1, 10))


if __name__ == "__main__":
    unittest.main()
