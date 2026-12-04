"""Reiter „Zahlungen“: Erträge, Gebühren, Steuern je Periode nach den Brückenregeln (Golden-Fall der Brücke)."""
from datetime import date
import unittest

import test_performance_bridge as bridge_tests
from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.performance_bridge import build_payments, build_performance_bridge
from portman_v10.web.server import create_app

R = RationalAmount
BASE_URL = "http://127.0.0.1:8765"


class PaymentsTests(unittest.TestCase):
    def setUp(self):
        fixture = bridge_tests.PerformanceBridgeTest("test_validation_and_workflow_wiring")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture._golden()
        self.fixture = fixture
        self.store = fixture.store

    def test_month_sums_match_bridge_categories(self):
        frm, to = date(2026, 1, 31), date(2026, 12, 31)
        bridge = {category.category: category.amount for category in build_performance_bridge(self.store, frm, to).categories}
        expected = {"earnings": {"2026-05": R(100), "2026-10": R(16)},
                    "fees": {"2026-04": R(5), "2026-06": R(5), "2026-07": R(3)},
                    "taxes": {"2026-05": R(25), "2026-06": R(5), "2026-10": R(4)}}
        for mode, months in expected.items():
            report = build_payments(self.store, frm, to, mode, "month")
            self.assertEqual(report.periods[0], "2026-02")
            self.assertEqual(report.periods[-1], "2026-12")
            by_period = dict(zip(report.periods, report.period_totals))
            self.assertEqual({key: value for key, value in by_period.items() if value != R(0)}, months, mode)
            self.assertEqual(report.total, bridge[mode], f"{mode}: gleiche Summe wie die Brücke")
            self.assertEqual(report.total_completeness, "complete")
        quarter = build_payments(self.store, frm, to, "taxes", "quarter")
        self.assertEqual(quarter.periods, ("2026-Q1", "2026-Q2", "2026-Q3", "2026-Q4"))
        self.assertEqual(quarter.period_totals, (R(0), R(30), R(0), R(4)))
        fund_row = next(row for row in quarter.rows if row.instrument_id == self.fixture.fund.instrument_id)
        self.assertEqual(fund_row.total, R(30))
        self.assertEqual([entry.event_id for entry in quarter.entries], ["interest", "sell", "div"])

    def test_unknown_tax_and_validation(self):
        self.fixture._event("coupon-line", "CASH_BOOKING", date(2026, 9, 15), "30", None, attribute=self.fixture.fund)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO position_cash_types(position_id,movement_type,import_id,source_kind,recorded_at) "
                               "VALUES('coupon-line-cash','DIVIDEND_CREDIT','perf-import','import','2026-11-19T00:00:00+00:00')")
        taxes = build_payments(self.store, date(2026, 1, 31), date(2026, 12, 31), "taxes", "year")
        self.assertEqual((taxes.total, taxes.total_completeness), (R(34), "incomplete"), "Steuer des Kupons unbekannt, nie 0")
        earnings = build_payments(self.store, date(2026, 1, 31), date(2026, 12, 31), "earnings", "year")
        self.assertEqual((earnings.total, earnings.total_completeness), (R(146), "incomplete"))
        for args in (("bad", "year"), ("fees", "week")):
            with self.assertRaises(ApplicationError) as error:
                build_payments(self.store, date(2026, 1, 31), date(2026, 12, 31), *args)
            self.assertEqual(error.exception.code, ErrorCode.VALIDATION_ERROR)

    def _type_interest(self):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO position_cash_types(position_id,movement_type,import_id,source_kind,recorded_at) "
                               "VALUES('interest-cash','INTEREST_CREDIT','perf-import','import','2026-11-19T00:00:00+00:00')")

    def test_dividends_interest_and_net(self):
        frm, to = date(2026, 1, 31), date(2026, 12, 31)
        untyped = build_payments(self.store, frm, to, "interest", "year")
        self.assertEqual((untyped.total, untyped.entries), (R(0), ()), "Zinsen ohne belegte Buchungsart nicht geraten")
        earnings = build_payments(self.store, frm, to, "earnings", "year")
        self.assertEqual({entry.event_id: entry.income_type for entry in earnings.entries}, {"div": "dividend", "interest": "other"})
        self._type_interest()
        expected = {("dividends", False): R(100), ("dividends", True): R(75), ("interest", False): R(16),
                    ("interest", True): R(12), ("earnings", False): R(116), ("earnings", True): R(87)}
        for (mode, net), total in expected.items():
            report = build_payments(self.store, frm, to, mode, "year", net=net)
            self.assertEqual((report.total, report.total_completeness, report.net), (total, "complete", net), (mode, net))
        dividends = build_payments(self.store, frm, to, "dividends", "month", net=True)
        self.assertEqual([(entry.event_id, entry.amount, entry.income_type) for entry in dividends.entries], [("div", R(75), "dividend")])
        self.assertEqual(dividends.rows[0].instrument_id, self.fixture.fund.instrument_id)
        with self.assertRaises(ApplicationError) as error:
            build_payments(self.store, frm, to, "fees", "year", net=True)
        self.assertEqual(error.exception.code, ErrorCode.VALIDATION_ERROR)

    def test_cumulative_totals_and_unknown_tax_net(self):
        frm, to = date(2026, 1, 31), date(2026, 12, 31)
        quarter = build_payments(self.store, frm, to, "earnings", "quarter")
        self.assertEqual(quarter.cumulative_totals, (R(0), R(100), R(100), R(116)))
        self.assertEqual(quarter.cumulative_completeness, ("complete",) * 4)
        self.fixture._event("coupon-line", "CASH_BOOKING", date(2026, 9, 15), "30", None, attribute=self.fixture.fund)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO position_cash_types(position_id,movement_type,import_id,source_kind,recorded_at) "
                               "VALUES('coupon-line-cash','DIVIDEND_CREDIT','perf-import','import','2026-11-19T00:00:00+00:00')")
        gross = build_payments(self.store, frm, to, "dividends", "quarter")
        self.assertEqual(gross.cumulative_totals, (R(0), R(100), R(130), R(130)))
        self.assertEqual(gross.cumulative_completeness, ("complete", "complete", "incomplete", "incomplete"),
                         "unbekannte Steuer bleibt in allen späteren kumulierten Summen sichtbar")
        net = build_payments(self.store, frm, to, "dividends", "quarter", net=True)
        self.assertEqual((net.total, net.total_completeness), (R(105), "complete"), "Gutschrift ist auch ohne Steuerbeleg bekannt")
        self.assertEqual(net.cumulative_totals[-1], net.total)

    def test_cache_per_data_state(self):
        from unittest import mock

        from portman_v10.infrastructure import performance_bridge as module

        frm, to = date(2026, 1, 31), date(2026, 12, 31)
        with mock.patch.object(module._Builder, "_process_events", autospec=True,
                               side_effect=module._Builder._process_events) as runs:
            first = build_payments(self.store, frm, to, "earnings", "year")
            for mode, granularity, net in (("dividends", "month", True), ("fees", "quarter", False), ("earnings", "year", False)):
                build_payments(self.store, frm, to, mode, granularity, net=net)
            self.assertEqual(runs.call_count, 1, "Umschalten von Art, Raster und netto rechnet nicht neu")
            self.assertEqual(build_payments(self.store, frm, to, "earnings", "year"), first)
            build_payments(self.store, frm, date(2026, 11, 30), "earnings", "year")
            self.assertEqual(runs.call_count, 2, "anderer Zeitraum → neu berechnet")
            # Nachauswertung trägt Buchungsarten ohne neue Datenrevision nach: Ergebnis darf nicht veralten.
            self._type_interest()
            self.assertEqual(build_payments(self.store, frm, to, "interest", "year").total, R(16))
            self.assertEqual(runs.call_count, 3)
            # Jede gespeicherte Änderung erhöht die Datenrevision.
            self.fixture._event("late-div", "DIVIDEND", date(2026, 12, 1), "10", None, attribute=self.fixture.fund)
            self.assertEqual(build_payments(self.store, frm, to, "dividends", "year").total, R(110))
            self.assertEqual(runs.call_count, 4)
        bridge = build_performance_bridge(self.store, frm, to)
        self.assertIs(build_performance_bridge(self.store, frm, to), bridge, "Brücke je Datenstand nur einmal berechnet")
        self.fixture._event("late-fee", "CASH_BOOKING", date(2026, 12, 2), "-1", None, (("fee", "1", "provision"),))
        self.assertIsNot(build_performance_bridge(self.store, frm, to), bridge)

    def test_income_type_rule(self):
        from portman_v10.domain.performance import EventFacts, income_type

        def facts(kind="CASH_BOOKING", types=frozenset(), reversal=False):
            return EventFacts(kind, 1, False, False, False, reversal, False, False, False, None, types)
        self.assertEqual(income_type(facts("DISTRIBUTION")), "dividend")
        self.assertEqual(income_type(facts("INTEREST")), "interest")
        self.assertEqual(income_type(facts(reversal=True)), "dividend")
        self.assertEqual(income_type(facts(types=frozenset({"INTEREST_CREDIT", "INTEREST_DEBIT"}))), "interest")
        self.assertEqual(income_type(facts(types=frozenset({"DIVIDEND_CREDIT", "INTEREST_CREDIT"}))), "other")
        self.assertEqual(income_type(facts("INCOME")), "other")

    def test_payments_page_dividends_net_cumulative(self):
        workflow = ImportWorkflow(self.store, self.fixture.root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        html = client.get("/payments", base_url=BASE_URL, query_string={
            "mode": "dividends", "net": "1", "acc": "1", "by": "quarter", "from": "2026-01-31", "to": "2026-12-31"}).get_data(as_text=True)
        self.assertIn("Dividenden (netto) gesamt: <strong><span>75.00</span> EUR</strong>", html)
        self.assertIn('aria-current="page">netto</a>', html)
        self.assertIn('aria-current="page">kumuliert</a>', html)
        self.assertIn('aria-label="Dividenden (netto) kumuliert"', html)
        self.assertIn('id="payments-cumulative"', html)
        self.assertIn("<td>Dividende</td>", html)
        self.assertIn('name="net" value="1"', html, "Formular behält netto")
        fees = client.get("/payments", base_url=BASE_URL, query_string={"mode": "fees", "net": "1"}).get_data(as_text=True)
        self.assertNotIn('id="payment-net"', fees, "kein Netto-Umschalter für Gebühren")
        self.assertIn("Gebühren gesamt", fees)

    def test_payments_page(self):
        workflow = ImportWorkflow(self.store, self.fixture.root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        response = client.get("/payments", base_url=BASE_URL,
                              query_string={"mode": "fees", "by": "month", "from": "2026-01-31", "to": "2026-12-31"})
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('href="/payments', html, "Navigationseintrag")
        self.assertIn("Gebühren gesamt: <strong><span>13.00</span> EUR</strong>", html)
        self.assertIn('data-period="2026-04"', html)
        self.assertIn('id="payments-matrix"', html)
        self.assertIn('href="/transactions/custody"', html)
        self.assertIn('aria-current="page">Gebühren</a>', html)
        default = client.get("/payments", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Erträge (brutto) gesamt", default)
        self.assertIn('aria-current="page">Jahr</a>', default)


if __name__ == "__main__":
    unittest.main()
