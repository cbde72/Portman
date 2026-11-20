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
