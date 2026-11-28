"""V10-200: Reiter „Berechnung“ zeigt die Kernbrücke (Golden-Fall aus test_performance_bridge) ohne eigene Rechnung."""
from datetime import date
import re
import unittest

from portman_v10.web.server import create_app
import test_performance_bridge as bridge_tests

BASE_URL = "http://127.0.0.1:8765"


class WebPerformanceTests(unittest.TestCase):
    def setUp(self):
        from portman_v10.infrastructure.import_workflow import ImportWorkflow
        fixture = bridge_tests.PerformanceBridgeTest("test_validation_and_workflow_wiring")  # gleicher synthetischer Golden-Fall
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture._golden()
        self.depot = fixture.depot
        self.workflow = ImportWorkflow(fixture.store, fixture.root)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _get(self, **params):
        response = self.client.get("/performance", base_url=BASE_URL, query_string=params)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    @staticmethod
    def _row(html, code):
        """Betrag der Brückenzeile (fett), unabhängig von der eingeklappten Detailtabelle."""
        return re.search(rf'<tr data-category="{code}".*?<strong>(.*?)</strong>', html, re.S).group(1)

    def test_bridge_rows_match_core_values(self):
        html = self._get(**{"from": "2026-01-31", "to": "2026-12-31"})
        self.assertIn('href="/performance"', html, "Navigationseintrag")
        expected = {"initial_value": "10090.00", "capital_gains": "220.00", "realized_capital_gains": "200.00",
                    "earnings": "116.00", "fees": "13.00", "taxes": "34.00", "neutral_transfers": "440.00",
                    "final_value": "11019.00"}
        for code, amount in expected.items():
            self.assertIn(amount, self._row(html, code), code)
        self.assertIn("Brücke geht exakt auf", html)
        self.assertIn("Anfangswert am 2026-01-31", html)
        self.assertIn('id="statement-start"', html)
        self.assertIn('id="performance-notes"', html)
        self.assertRegex(html, r'href="/transactions/salary"', "Hinweis verlinkt Beispielbuchung")

    def test_export_csv_and_copy_text(self):
        html = self._get(**{"from": "2026-01-31", "to": "2026-12-31"})
        self.assertIn('href="/performance/export?format=csv&amp;from=2026-01-31&amp;to=2026-12-31"', html)
        self.assertIn('id="performance-copy"', html)
        response = self.client.get("/performance/export", base_url=BASE_URL,
                                   query_string={"format": "csv", "from": "2026-01-31", "to": "2026-12-31"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("performance_2026-01-31_2026-12-31.csv", response.headers["Content-Disposition"])
        text = response.get_data(as_text=True)
        self.assertTrue(text.startswith("\ufeffAbschnitt;"))
        lines = text.splitlines()
        self.assertIn("Brücke;Erträge;;;116.00;EUR;;vollständig", lines)
        self.assertIn("Brücke;Endwert am 2026-12-31;;;11019.00;EUR;;vollständig", lines)
        self.assertTrue(any(line.startswith("Vermögen Ende;") and ";1400.00;EUR;;belegt" in line for line in lines), lines)
        copy = self.client.get("/performance/export", base_url=BASE_URL, query_string={"from": "2026-01-31", "to": "2026-12-31"})
        self.assertEqual(copy.mimetype, "text/plain")
        self.assertIn("Brücke\tGebühren\t\t\t13.00\tEUR\t\tvollständig", copy.get_data(as_text=True))
        bad = self.client.get("/performance/export", base_url=BASE_URL, query_string={"from": "2026-12-31", "to": "x"})
        self.assertEqual(bad.status_code, 400)

    def test_account_selection_and_invalid_dates(self):
        html = self._get(**{"from": "2026-01-31", "to": "2026-12-31", "account": self.depot.account_id})
        self.assertIn("1 gewählt, davon 1 Depot", html)
        self.assertIn("1620.00", self._row(html, "final_value"))
        depots = html[html.index('id="performance-accounts-depots"'):html.index('id="performance-accounts-cash"')]
        self.assertIn(f'value="{self.depot.account_id}" checked', depots, "Depot steht in der Gruppe Depots")
        link = re.search(r'<a href="([^"]+)" id="performance-all-depots">', html).group(1).replace("&amp;", "&")
        self.assertIn(f"account={self.depot.account_id}", link)
        self.assertIn("1620.00", self._row(self.client.get(link, base_url=BASE_URL).get_data(as_text=True), "final_value"),
                      "„nur Depots“ rechnet wie die Einzelauswahl des einzigen Depots")
        self.assertIn("43.00", self._row(html, "neutral_transfers"))
        error = self._get(**{"from": "2026-12-31", "to": "2026-01-31"})
        self.assertIn('id="performance-error"', error)
        self.assertIn("JJJJ-MM-TT", self._get(**{"from": "31.12.2025"}))

    def test_default_period_is_current_year(self):
        html = self._get()
        self.assertIn(f"Performance {date(date.today().year - 1, 12, 31).isoformat()} bis {date.today().isoformat()}", html)


if __name__ == "__main__":
    unittest.main()
