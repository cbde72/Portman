"""Prüfbefund 22. November 2026: erwarteter Bestand aus dem Vorreport je Report UND Wertpapier (Migration 0055).

Vorher hatte die Tabelle nur report_id als Schlüssel; beim Neuaufbau überschrieb jede Wertpapierreihe den Wert der
vorherigen, und alle Wertpapiere eines Reports zeigten denselben „laut Buchungen“-Wert.
"""
from datetime import date
import unittest
import re

import test_performance_bridge as bridge_tests
from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.sqlite_store import SQLiteStore

R = RationalAmount


class DepotReportReconciliationTests(unittest.TestCase):
    def setUp(self):
        fixture = bridge_tests.PerformanceBridgeTest("test_validation_and_workflow_wiring")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.store = fixture.store
        fund, stock = fixture.fund, fixture.stock
        fixture._report("rep-1", "2026-01-31", ((fund, "10", "1100", "110"), (stock, "2", "200", "100")))
        fixture._event("buy-fund", "BUY", date(2026, 3, 1), "-500", "5")  # nur der Fonds bewegt sich
        fixture._report("rep-2", "2026-06-30", ((fund, "15", "1650", "110"), (stock, "3", "330", "110")))
        with self.store.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._rebuild_balance_index(connection, revision)

    def test_expected_quantity_per_instrument_in_same_report(self):
        fund, stock = self.fixture.fund.instrument_id, self.fixture.stock.instrument_id
        holdings = self.store.get_depot_holdings(date(2026, 6, 30))
        history = {(item.report_id, item.instrument_id): item for item in holdings.report_history}
        self.assertEqual(history[("rep-2", fund)].expected_quantity, R(15), "10 laut Vorreport + 5 gekauft")
        self.assertEqual(history[("rep-2", fund)].difference, R(0))
        self.assertEqual(history[("rep-2", stock)].expected_quantity, R(2), "eigener Wert, nicht der des Fonds")
        self.assertEqual(history[("rep-2", stock)].difference, R(1))
        self.assertIsNone(history[("rep-1", fund)].expected_quantity, "erster Report ohne Vorreport")
        items = {item.instrument_id: item for item in holdings.items}
        self.assertEqual(items[fund].expected_from_previous_report, R(15))
        self.assertEqual(items[stock].expected_from_previous_report, R(2))
        self.assertEqual(items[stock].report_difference, R(1))

    def test_previous_report_and_bookings_explain_expected_quantity(self):
        fund, stock = self.fixture.fund.instrument_id, self.fixture.stock.instrument_id
        history = {(item.report_id, item.instrument_id): item for item in self.store.get_depot_holdings(date(2026, 6, 30)).report_history}
        row = history[("rep-2", fund)]
        self.assertEqual((row.previous_report_as_of, row.previous_reported_quantity), (date(2026, 1, 31), R(10)))
        self.assertEqual((row.booked_quantity, row.booking_count), (R(5), 1))
        self.assertEqual([(item.event_id, item.effective_date, item.kind, item.quantity) for item in row.bookings],
                         [("buy-fund", date(2026, 3, 1), "BUY", R(5))])
        self.assertEqual(row.previous_reported_quantity + row.booked_quantity, row.expected_quantity)
        other = history[("rep-2", stock)]
        self.assertEqual((other.previous_reported_quantity, other.booked_quantity, other.booking_count, other.bookings),
                         (R(2), R(0), 0, ()))
        first = history[("rep-1", fund)]
        self.assertEqual((first.previous_report_as_of, first.booked_quantity, first.bookings), (None, None, ()))

    def test_booking_on_report_day_counts_to_report_and_unknown_quantity(self):
        """Stichtagsregel: Bewegung am Reporttag zählt zu diesem Report, nicht zum nächsten."""
        fund = self.fixture.fund.instrument_id
        self.fixture._event("buy-on-day", "BUY", date(2026, 6, 30), "-110", "1")
        self.fixture._event("after", "BUY", date(2026, 7, 1), "-110", "1")
        holdings = self.store.get_depot_holdings(date(2026, 6, 30))
        row = {(item.report_id, item.instrument_id): item for item in holdings.report_history}[("rep-2", fund)]
        self.assertEqual(([item.event_id for item in row.bookings], row.booked_quantity), (["buy-fund", "buy-on-day"], R(6)))

    def test_depot_page_shows_bookings_per_deviation(self):
        from portman_v10.infrastructure.import_workflow import ImportWorkflow
        from portman_v10.web.server import create_app

        workflow = ImportWorkflow(self.store, self.fixture.root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        response = client.get(f"/accounts/{self.fixture.depot.account_id}", base_url="http://127.0.0.1:8765",
                              query_string={"as_of": "2026-06-30"})
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        table = html[html.index('class="report-deviations"'):]
        table = table[:table.index("</table>\n    <p>")]
        self.assertIn("<th class=\"amount\">Buchungen seit Vorreport</th>", table)
        self.assertEqual(table.count('<tr class="report-deviation">'), 1, "nur die Aktie weicht ab (2 + 0 ≠ 3)")
        self.assertIn("(0 Buchungen)", table)
        self.assertIn("Keine Stückbuchungen nach dem Vorreport", table)
        self.assertIn("2 Stück<br><small>2026-01-31</small>", table)
        self.assertIn(f"instrument={self.fixture.stock.instrument_id}", table)
        self.assertIn("from=2026-02-01", table)

    def test_partial_refresh_keeps_other_instrument(self):
        """Neuaufbau nur einer Reihe (wie nach einer Buchung) lässt den Wert des anderen Wertpapiers stehen."""
        fund, stock = self.fixture.fund.instrument_id, self.fixture.stock.instrument_id
        depot = self.fixture.depot.account_id
        with self.store.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._refresh_balance_index_assets(connection, {(depot, f"INSTRUMENT:{fund}", None, fund)}, revision)
        history = {(item.report_id, item.instrument_id): item for item in self.store.get_depot_holdings(date(2026, 6, 30)).report_history}
        self.assertEqual(history[("rep-2", fund)].expected_quantity, R(15))
        self.assertEqual(history[("rep-2", stock)].expected_quantity, R(2))

    def test_explicit_rebuild_repairs_derived_rows_without_touching_financial_sources(self):
        fund, depot = self.fixture.fund.instrument_id, self.fixture.depot.account_id
        connection = self.store.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            before = {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                      for table in ("events", "positions", "acquisition_lots", "tax_year_states")}
            connection.execute("UPDATE balance_index SET value_decimal='999' WHERE account_id=? AND asset_key=? AND as_of='2026-06-30'",
                               (depot, f"INSTRUMENT:{fund}"))
            connection.execute("UPDATE depot_report_reconciliations SET expected_quantity_decimal='999' WHERE report_id='rep-2' AND instrument_id=?",
                               (fund,))
            connection.execute("UPDATE balance_index SET data_revision=1 WHERE account_id=? AND asset_key=? AND as_of='2026-06-30'",
                               (depot, f"INSTRUMENT:{fund}"))
            connection.execute("UPDATE depot_report_reconciliations SET data_revision=1 WHERE report_id='rep-2' AND instrument_id=?",
                               (fund,))
            connection.commit()
        finally:
            connection.close()

        rebuilt = self.store.rebuild_derived_balances(revision)
        self.assertEqual(rebuilt.data_revision, revision)
        self.assertGreaterEqual(rebuilt.changed_index_points, 1)
        self.assertEqual(rebuilt.changed_report_rows, 1)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0], revision)
            self.assertEqual(tuple(connection.execute("SELECT value_decimal,data_revision FROM balance_index WHERE account_id=? AND asset_key=? AND as_of='2026-06-30'",
                                                      (depot, f"INSTRUMENT:{fund}")).fetchone()), ("15", revision))
            self.assertEqual(tuple(connection.execute("SELECT expected_quantity_decimal,data_revision FROM depot_report_reconciliations WHERE report_id='rep-2' AND instrument_id=?",
                                                      (fund,)).fetchone()), ("15", revision))
            after = {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in before}
            self.assertEqual(after, before)
        finally:
            connection.close()
        history = {(item.report_id, item.instrument_id): item for item in self.store.get_depot_holdings(date(2026, 6, 30)).report_history}
        self.assertEqual((history[("rep-2", fund)].expected_quantity, history[("rep-2", fund)].difference), (R(15), R(0)))

    def test_rebuild_rejects_stale_revision_without_writes(self):
        revision = self.store.get_overview(date(2026, 6, 30)).data_revision
        with self.assertRaises(ApplicationError) as raised:
            self.store.rebuild_derived_balances(revision - 1)
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)

    def test_new_reconciliation_page_lists_report_and_movements(self):
        from portman_v10.infrastructure.import_workflow import ImportWorkflow
        from portman_v10.web.server import create_app

        workflow = ImportWorkflow(self.store, self.fixture.root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        response = client.get("/neu/abgleich", base_url="http://127.0.0.1:8765",
                              query_string={"date": "2026-06-30", "depot": self.fixture.depot.account_id})
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Bestandsabgleich", html)
        self.assertIn("Abweichung", html)
        self.assertIn("2", html)
        self.assertIn("1 Vorgänge", html)
        self.assertIn("keine Ausgleichsbuchung", html)

    def test_new_reconciliation_page_rebuild_is_csrf_guarded_and_revision_safe(self):
        from portman_v10.infrastructure.import_workflow import ImportWorkflow
        from portman_v10.web.server import create_app

        workflow = ImportWorkflow(self.store, self.fixture.root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        overview = client.get("/neu/abgleich", base_url="http://127.0.0.1:8765",
                              query_string={"date": "2026-06-30"})
        self.assertEqual(overview.status_code, 200)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', overview.get_data(as_text=True)).group(1)
        revision = self.store.get_overview(date(2026, 6, 30)).data_revision
        response = client.post("/neu/abgleich/neu-berechnen", base_url="http://127.0.0.1:8765",
            data={"_csrf_token": token, "expected_data_revision": str(revision), "as_of": "2026-06-30"})
        self.assertEqual(response.status_code, 303)
        self.assertIn("neu/abgleich", response.headers["Location"])
        self.assertIn("neu berechnen", client.get(response.headers["Location"], base_url="http://127.0.0.1:8765").get_data(as_text=True).lower())

        rejected = client.post("/neu/abgleich/neu-berechnen", base_url="http://127.0.0.1:8765",
            data={"expected_data_revision": str(revision), "as_of": "2026-06-30"})
        self.assertIn(rejected.status_code, (400, 403))


if __name__ == "__main__":
    unittest.main()
