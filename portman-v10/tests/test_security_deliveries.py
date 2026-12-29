"""V10-209: Ein-/Auslieferungen und Depotüberträge nachträglich einbuchen."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, ErrorCode, InstrumentInput, MarketPriceInput, SecurityDeliveryInput,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.performance_bridge import build_performance_bridge
from portman_v10.infrastructure.security_deliveries import _lot_candidates
from portman_v10.infrastructure.sqlite_store import SQLiteStore

R = RationalAmount


class SecurityDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.depot_a = self.store.save_account(AccountInput(
            "Depot A", "position", "depot", "Bank A", identifiers=(AccountIdentifier("depot_number", "bank-a", "111"),)), None)
        self.depot_b = self.store.save_account(AccountInput(
            "Depot B", "position", "depot", "Bank B", identifiers=(AccountIdentifier("depot_number", "bank-b", "222"),)), None)
        self.fund = self.store.save_instrument(InstrumentInput("Fonds", "fund", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)
        # Anker: vollständiger Report mit 0 Stück macht den Bestand bekannt (ohne Anker bleibt er unbekannt).
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('anchor',?,'anchor.pdf','anchor.pdf','2026-01-01T00:00:00+00:00')", ("b" * 64,))
            for depot in (self.depot_a, self.depot_b):
                report_id = f"anchor-{depot.account_id}"
                connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                                   "VALUES(?,?,'anchor',?,'2026-01-01',1)", (report_id, report_id, depot.account_id))
                connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,evidence_ids_json) "
                                   "VALUES(?,?,'p0','0','[]')", (report_id, self.fund.instrument_id))
            revision = self.store._bump_metadata_revision(connection, refresh_index_revision=False)
            self.store._refresh_balance_index_assets(connection, {
                (depot.account_id, f"INSTRUMENT:{self.fund.instrument_id}", None, self.fund.instrument_id)
                for depot in (self.depot_a, self.depot_b)}, revision)

    def test_without_anchor_outbound_is_rejected_because_quantity_is_unknown(self):
        other = self.store.save_account(AccountInput(
            "Depot C", "position", "depot", "Bank C", identifiers=(AccountIdentifier("depot_number", "bank-c", "333"),)), None)
        self._deliver("in-c", "inbound", other, "5", date(2026, 1, 10))
        self.assertIsNone(self._quantity(other, date(2026, 1, 10)), "Einlieferung ohne Anker: Bestand bleibt unbekannt")
        with self.assertRaises(ApplicationError) as unknown:
            self._deliver("out-c", "outbound", other, "1", date(2026, 2, 1))
        self.assertEqual(unknown.exception.code, ErrorCode.VALIDATION_ERROR)

    def _revision(self):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        finally:
            connection.close()

    def _deliver(self, delivery_id, kind, account, quantity, day, **extra):
        return self.workflow.record_security_delivery(SecurityDeliveryInput(
            delivery_id, kind, account.account_id, self.fund.instrument_id, ExactValue(quantity), day, self._revision(), **extra))

    def _quantity(self, account, day):
        line = next((line for line in self.store.get_overview(day, (account.account_id,)).lines
                     if line.instrument_id == self.fund.instrument_id), None)
        return line.value.text if line and line.value else None

    def _fifo(self, account, day):
        holding = next(item for item in self.store.get_depot_holdings(day, (account.account_id,)).items
                       if item.instrument_id == self.fund.instrument_id)
        return holding.fifo_cost_basis, holding.fifo_cost_status

    def test_inbound_transfer_outbound_keep_quantities_and_cost_basis(self):
        inbound = self._deliver("in-1", "inbound", self.depot_a, "10", date(2026, 1, 10), acquired_on=date(2020, 5, 1),
                                acquisition_cost=ExactValue("1000"), cost_currency="EUR", note="Depotwechsel")
        self.assertEqual((inbound.kind, inbound.cost_basis_status, inbound.uncovered_quantity), ("inbound", "known", None))
        self.assertEqual(self._quantity(self.depot_a, date(2026, 1, 10)), "10")
        self.assertEqual(self._fifo(self.depot_a, date(2026, 1, 10)), (R(1000), "known"))

        transfer = self._deliver("tr-1", "transfer", self.depot_a, "4", date(2026, 2, 1),
                                 destination_account_id=self.depot_b.account_id)
        self.assertEqual((transfer.cost_basis_status, transfer.uncovered_quantity), ("known", ExactValue("0")))
        self.assertEqual((self._quantity(self.depot_a, date(2026, 2, 1)), self._quantity(self.depot_b, date(2026, 2, 1))), ("6", "4"))
        self.assertEqual(self._fifo(self.depot_a, date(2026, 2, 1)), (R(600), "known"))
        self.assertEqual(self._fifo(self.depot_b, date(2026, 2, 1)), (R(400), "known"), "Kosten anteilig übernommen")
        connection = self.store.connect()
        try:
            (lot, remaining), = _lot_candidates(connection, self.depot_b.account_id, self.fund.instrument_id, "2026-03-01")
        finally:
            connection.close()
        self.assertEqual((lot["acquired_on"], remaining), ("2020-05-01", R(4)), "Anschaffungsdatum übernommen, für FIFO verfügbar")

        outbound = self._deliver("out-1", "outbound", self.depot_a, "6", date(2026, 3, 1))
        self.assertEqual((outbound.cost_basis_status, outbound.uncovered_quantity), ("not_applicable", ExactValue("0")))
        self.assertEqual(self._quantity(self.depot_a, date(2026, 3, 1)), "0")
        listed = self.workflow.list_security_deliveries(self.depot_b.account_id)
        self.assertEqual([item.delivery_id for item in listed], ["tr-1"])
        self.assertEqual([item.delivery_id for item in self.workflow.list_security_deliveries()], ["out-1", "tr-1", "in-1"])

    def test_inbound_without_costs_stays_unknown_and_outbound_without_lots_is_uncovered(self):
        inbound = self._deliver("in-2", "inbound", self.depot_a, "3", date(2026, 1, 10))
        self.assertEqual(inbound.cost_basis_status, "unknown")
        self.assertEqual(self._fifo(self.depot_a, date(2026, 1, 10))[1], "unknown")
        self.workflow.delete_security_delivery("in-2", self._revision())
        # Bestand ohne Tranche (z. B. belegter Depoteingang ohne Kosten, V10-143) direkt gebucht
        from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput
        self.store.save_event(PersistedEventInput(EventInput("plain-in", "TRANSFER_IN", date(2026, 1, 5)), (
            PositionInput("plain-in-qty", self.depot_a.account_id, date(2026, 1, 5), instrument_id=self.fund.instrument_id,
                          quantity=ExactValue("5")),)))
        outbound = self._deliver("out-2", "outbound", self.depot_a, "2", date(2026, 2, 1))
        self.assertEqual(outbound.uncovered_quantity, ExactValue("2"), "keine Tranche: Kosten unbekannt, nicht geraten")

    def test_rejects_overdelivery_duplicates_and_stale_revision(self):
        self._deliver("in-3", "inbound", self.depot_a, "10", date(2026, 1, 10))
        with self.assertRaises(ApplicationError) as over:
            self._deliver("out-3", "outbound", self.depot_a, "11", date(2026, 2, 1))
        self.assertEqual(over.exception.code, ErrorCode.VALIDATION_ERROR)
        self._deliver("out-4", "outbound", self.depot_a, "5", date(2026, 3, 1))
        with self.assertRaises(ApplicationError) as later:
            self._deliver("out-5", "outbound", self.depot_a, "6", date(2026, 2, 1))
        self.assertEqual(later.exception.code, ErrorCode.VALIDATION_ERROR, "späterer Bestand würde negativ")
        with self.assertRaises(ApplicationError) as duplicate:
            self._deliver("in-3", "inbound", self.depot_a, "1", date(2026, 1, 10))
        self.assertEqual(duplicate.exception.code, ErrorCode.POSSIBLE_DUPLICATE)
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.record_security_delivery(SecurityDeliveryInput(
                "in-4", "inbound", self.depot_a.account_id, self.fund.instrument_id, ExactValue("1"), date(2026, 1, 1), 1))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        with self.assertRaises(ValueError):
            SecurityDeliveryInput("x", "outbound", self.depot_a.account_id, self.fund.instrument_id, ExactValue("1"),
                                  date(2026, 1, 1), 1, acquisition_cost=ExactValue("5"), cost_currency="EUR")
        with self.assertRaises(ValueError):
            SecurityDeliveryInput("x", "transfer", self.depot_a.account_id, self.fund.instrument_id, ExactValue("1"),
                                  date(2026, 1, 1), 1)

    def test_delete_restores_state_but_not_when_lot_or_later_quantity_depends_on_it(self):
        self._deliver("in-5", "inbound", self.depot_a, "10", date(2026, 1, 10), acquisition_cost=ExactValue("100"), cost_currency="EUR")
        self._deliver("tr-5", "transfer", self.depot_a, "10", date(2026, 2, 1), destination_account_id=self.depot_b.account_id)
        self._deliver("out-6", "outbound", self.depot_b, "10", date(2026, 3, 1))
        with self.assertRaises(ApplicationError) as used:
            self.workflow.delete_security_delivery("tr-5", self._revision())
        self.assertEqual(used.exception.code, ErrorCode.DEPENDENCY_CONFLICT, "Tranche im Zieldepot bereits ausgeliefert")
        self.workflow.delete_security_delivery("out-6", self._revision())
        self.assertEqual(self._quantity(self.depot_b, date(2026, 3, 1)), "10")
        self.workflow.delete_security_delivery("tr-5", self._revision())
        self.assertEqual((self._quantity(self.depot_a, date(2026, 3, 1)), self._quantity(self.depot_b, date(2026, 3, 1))),
                         ("10", "0"))
        self.assertEqual(self._fifo(self.depot_a, date(2026, 3, 1)), (R(100), "known"), "Verbrauch zurückgenommen")
        audit = self.workflow.list_audit_changes(entity_type="security_delivery", entity_id="tr-5")
        self.assertEqual(sorted(change.operation for change in audit.items), ["create", "delete"])
        with self.assertRaises(ApplicationError) as missing:
            self.workflow.delete_security_delivery("tr-5", self._revision())
        self.assertEqual(missing.exception.code, ErrorCode.NOT_FOUND)

    def test_transferred_lot_counts_in_destination_only_from_transfer_day(self):
        """Prüfbefund B1: übernommenes Anschaffungsdatum nur für FIFO-Reihenfolge; Kosten erst ab dem Übertragstag."""
        self._deliver("in-a", "inbound", self.depot_a, "10", date(2026, 1, 10), acquired_on=date(2020, 5, 1),
                      acquisition_cost=ExactValue("1000"), cost_currency="EUR")
        self._deliver("in-b", "inbound", self.depot_b, "1", date(2026, 1, 10), acquired_on=date(2021, 1, 1),
                      acquisition_cost=ExactValue("50"), cost_currency="EUR")
        self._deliver("tr", "transfer", self.depot_a, "4", date(2026, 2, 1), destination_account_id=self.depot_b.account_id)
        before = date(2026, 1, 20)
        self.assertEqual((self._fifo(self.depot_a, before), self._fifo(self.depot_b, before)),
                         ((R(1000), "known"), (R(50), "known")), "keine doppelten Kosten vor dem Übertrag")
        after = date(2026, 2, 1)
        self.assertEqual((self._fifo(self.depot_a, after), self._fifo(self.depot_b, after)),
                         ((R(600), "known"), (R(450), "known")))
        early = date(2026, 1, 5)
        self.assertEqual(self._fifo(self.depot_a, early)[0], None, "Einlieferung mit altem Anschaffungsdatum erst ab Liefertag")

    def test_transfer_is_rejected_when_destination_lots_were_used_later(self):
        """Prüfbefund B2: die ältere übertragene Tranche hätte einen späteren Verbrauch im Zieldepot bedient."""
        self._deliver("in-a", "inbound", self.depot_a, "10", date(2026, 1, 10), acquired_on=date(2020, 5, 1),
                      acquisition_cost=ExactValue("1000"), cost_currency="EUR")
        self._deliver("in-b", "inbound", self.depot_b, "5", date(2026, 1, 10), acquired_on=date(2025, 1, 1),
                      acquisition_cost=ExactValue("500"), cost_currency="EUR")
        self._deliver("out-b", "outbound", self.depot_b, "2", date(2026, 3, 1))
        with self.assertRaises(ApplicationError) as rejected:
            self._deliver("tr", "transfer", self.depot_a, "4", date(2026, 2, 1), destination_account_id=self.depot_b.account_id)
        self.assertEqual(rejected.exception.code, ErrorCode.DEPENDENCY_CONFLICT)
        self.assertIn("Zieldepot", rejected.exception.message)
        self.assertEqual((self._quantity(self.depot_a, date(2026, 2, 1)), self._quantity(self.depot_b, date(2026, 2, 1))),
                         ("10", "5"), "nichts gebucht")

    def test_older_inbound_is_rejected_when_younger_lots_were_used_later(self):
        """V10-214: ältere Einlieferung hätte einen späteren Verbrauch nach FIFO bedient → ablehnen, nichts buchen."""
        self._deliver("t1", "inbound", self.depot_a, "10", date(2026, 1, 10), acquired_on=date(2020, 1, 1),
                      acquisition_cost=ExactValue("100"), cost_currency="EUR")
        self._deliver("out", "outbound", self.depot_a, "5", date(2026, 6, 1))
        revision = self._revision()
        for delivery_id, day in (("t0", date(2026, 3, 1)), ("t0-same-day", date(2026, 6, 1))):
            with self.subTest(day=day), self.assertRaises(ApplicationError) as rejected:
                self._deliver(delivery_id, "inbound", self.depot_a, "10", day, acquired_on=date(2019, 1, 1),
                              acquisition_cost=ExactValue("50"), cost_currency="EUR")
            self.assertEqual(rejected.exception.code, ErrorCode.DEPENDENCY_CONFLICT)
        self.assertEqual((self._revision(), self._quantity(self.depot_a, date(2026, 6, 1))), (revision, "5"), "nichts gebucht")
        self.workflow.delete_security_delivery("out", self._revision())
        self._deliver("t0", "inbound", self.depot_a, "10", date(2026, 3, 1), acquired_on=date(2019, 1, 1),
                      acquisition_cost=ExactValue("50"), cost_currency="EUR")
        self._deliver("out", "outbound", self.depot_a, "5", date(2026, 6, 1))
        self.assertEqual(self._fifo(self.depot_a, date(2026, 6, 1)), (R(125), "known"), "FIFO verbraucht zuerst die ältere Tranche")

    def test_inbound_is_allowed_when_fifo_order_of_later_use_is_unchanged(self):
        """V10-214: Einlieferung nach dem Verbrauch, jüngeres oder unbekanntes Anschaffungsdatum ändert FIFO nicht."""
        self._deliver("t1", "inbound", self.depot_a, "10", date(2026, 1, 10), acquired_on=date(2020, 1, 1),
                      acquisition_cost=ExactValue("100"), cost_currency="EUR")
        self._deliver("out", "outbound", self.depot_a, "5", date(2026, 6, 1))
        self._deliver("later-old", "inbound", self.depot_a, "1", date(2026, 7, 1), acquired_on=date(2019, 1, 1))
        self._deliver("younger", "inbound", self.depot_a, "1", date(2026, 3, 1), acquired_on=date(2021, 1, 1))
        self._deliver("undated", "inbound", self.depot_a, "1", date(2026, 3, 1))
        self.assertEqual(self._quantity(self.depot_a, date(2026, 7, 1)), "8")

    def test_delete_is_rejected_when_source_lots_were_used_later(self):
        """Prüfbefund B4: ohne den Übertrag hätte die spätere Auslieferung eine andere Tranche (FIFO) verbraucht."""
        self._deliver("l1", "inbound", self.depot_a, "10", date(2026, 1, 10), acquired_on=date(2020, 1, 1),
                      acquisition_cost=ExactValue("100"), cost_currency="EUR")
        self._deliver("l2", "inbound", self.depot_a, "10", date(2026, 1, 11), acquired_on=date(2021, 1, 1),
                      acquisition_cost=ExactValue("200"), cost_currency="EUR")
        self._deliver("tr", "transfer", self.depot_a, "10", date(2026, 2, 1), destination_account_id=self.depot_b.account_id)
        self._deliver("out", "outbound", self.depot_a, "3", date(2026, 3, 1))
        with self.assertRaises(ApplicationError) as rejected:
            self.workflow.delete_security_delivery("tr", self._revision())
        self.assertEqual(rejected.exception.code, ErrorCode.DEPENDENCY_CONFLICT)
        self.workflow.delete_security_delivery("out", self._revision())
        self.workflow.delete_security_delivery("tr", self._revision())
        self.assertEqual(self._fifo(self.depot_a, date(2026, 3, 2)), (R(300), "known"))

    def test_delivery_on_first_report_day_names_the_unknown_previous_day(self):
        """Prüfbefund B9: Report am Liefertag enthält die Lieferung; ohne früheren Anker ist der Vortag unbekannt."""
        with self.assertRaises(ApplicationError) as rejected:
            self._deliver("out-first", "outbound", self.depot_a, "1", date(2026, 1, 1))
        self.assertIn("Vortag", rejected.exception.message)

    def test_performance_bridge_values_deliveries_at_price_of_day(self):
        self.store.save_market_price(MarketPriceInput(self.fund.instrument_id, date(2026, 1, 5), ExactValue("50"), "EUR",
                                                      "test", "2026-01-05T18:00:00+01:00", "complete"))
        self.store.save_market_price(MarketPriceInput(self.fund.instrument_id, date(2026, 6, 30), ExactValue("60"), "EUR",
                                                      "test", "2026-06-30T18:00:00+01:00", "complete"))
        self._deliver("in-7", "inbound", self.depot_a, "10", date(2026, 1, 10))
        self._deliver("tr-7", "transfer", self.depot_a, "4", date(2026, 3, 1), destination_account_id=self.depot_b.account_id)
        both = build_performance_bridge(self.store, date(2025, 12, 31), date(2026, 6, 30),
                                        (self.depot_a.account_id, self.depot_b.account_id))
        amounts = {category.category: category.amount for category in both.categories}
        self.assertEqual(amounts["neutral_transfers"], R(500), "Einlieferung 10 × 50 (fortgeschrieben); Übertrag im Umfang neutral")
        self.assertEqual((amounts["capital_gains"], amounts["final_value"], both.difference), (R(100), R(600), R(0)))
        only_a = build_performance_bridge(self.store, date(2025, 12, 31), date(2026, 6, 30), (self.depot_a.account_id,))
        amounts = {category.category: category.amount for category in only_a.categories}
        self.assertEqual(amounts["neutral_transfers"], R(300), "Depot A allein: Einlieferung 500 − Übertrag 4 × 50")
        self.assertEqual((amounts["capital_gains"], amounts["final_value"], only_a.difference), (R(60), R(360), R(0)))


if __name__ == "__main__":
    unittest.main()
