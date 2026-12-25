"""V10-393: Korrelation aller Positionen je Depotauswahl."""
import unittest
from datetime import date, timedelta
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput
from portman_v10.application.portfolio_health import PAIR_MIN_WEEKS, position_correlation
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

AS_OF = date(2026, 3, 27)   # Freitag


def prices(changes):
    """Ein Kurs je Freitag bis zum Stichtag, der letzte Eintrag ist die jüngste Woche."""
    value, result = 100.0, {AS_OF - timedelta(weeks=len(changes)): 100.0}
    for index, change in enumerate(changes, 1):
        value *= 1 + change
        result[AS_OF - timedelta(weeks=len(changes) - index)] = value
    return result


WAVE = [0.02 if index % 2 else -0.01 for index in range(156)]


class PositionCorrelationTests(unittest.TestCase):
    def test_equal_opposite_and_short_history(self):
        rows = {"a": prices(WAVE), "b": prices([-value for value in WAVE]), "young": prices(WAVE[-40:]), "new": prices(WAVE[-10:])}
        report = position_correlation(rows, {"b": R(1, 10), "a": R(1, 2), "young": R(1, 5), "new": R(1, 10), "none": R(1, 10)}, AS_OF)
        self.assertEqual(report.keys, ("a", "young", "b"), "nach Gewicht")
        self.assertEqual([round(value, 6) for value in report.values[0]], [1.0, 1.0, -1.0])
        self.assertEqual(report.weeks[0], (0, 40, 156), "jedes Paar über seine gemeinsamen Wochen")
        self.assertEqual((set(report.missing), report.covered), ({"new", "none"}, R(4, 5)))
        self.assertEqual({report.highest[0].left, report.highest[0].right}, {"a", "young"})
        self.assertAlmostEqual(report.lowest[0].value, -1.0)
        self.assertFalse(set(report.highest) & set(report.lowest))

    def test_one_missing_week_is_carried_and_longer_gaps_stay_empty(self):
        full = prices(WAVE)
        one, many = dict(full), dict(full)
        one.pop(AS_OF - timedelta(weeks=5))
        for index in range(5, 9):
            many.pop(AS_OF - timedelta(weeks=index))
        report = position_correlation({"a": full, "one": one, "many": many}, {"a": R(1, 2), "one": R(1, 4), "many": R(1, 5)}, AS_OF)
        self.assertEqual(report.weeks[0][1], 156)
        self.assertEqual(report.weeks[0][2], 152)

    def test_too_few_common_weeks_and_constant_prices_have_no_value(self):
        early = {day: value for day, value in prices(WAVE).items() if day < AS_OF - timedelta(weeks=PAIR_MIN_WEEKS + 20)}
        rows = {"early": early, "young": prices(WAVE[-40:]), "flat": prices([0.0] * 156)}
        report = position_correlation(rows, {key: R(1, 3) for key in rows}, AS_OF)
        self.assertEqual(report.highest + report.lowest, ())
        self.assertEqual([sum(value is not None for value in line) for line in report.values], [1, 1, 1])


class CorrelationPageTests(unittest.TestCase):
    def test_tab_follows_depot_and_period_and_filters_rows(self):
        with TemporaryDirectory() as folder:
            store = SQLiteStore(Path(folder) / "v10.sqlite")
            store.migrate()
            depot = store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
            workflow = ImportWorkflow(store, Path(folder))
            try:
                client = create_app(workflow, profile="test-web").test_client()
                report = position_correlation({"a": prices(WAVE), "b": prices([-value for value in WAVE])}, {"a": R(1, 2), "b": R(1, 2)}, AS_OF)
                with patch.object(ImportWorkflow, "get_position_correlation", return_value=report) as call:
                    def get(url):
                        response = client.get(url, base_url="http://127.0.0.1:8765")
                        self.assertEqual(response.status_code, 200)
                        return unescape(response.get_data(as_text=True))
                    html = get(f"/neu/analyse?tab=korrelation&depot={depot.account_id}&jahre=1&date=2026-03-27")
                    self.assertEqual(call.call_args.args, (AS_OF, (depot.account_id,), 1))
                    self.assertIn("Alle Positionen, Depot A.", html)
                    self.assertIn("−1,00", html)
                    self.assertEqual(html[html.index('id="an-corr-all"'):].count('<th scope="row" title='), 2)
                    self.assertIn("Kein Treffer", get("/neu/analyse?tab=korrelation&q=fehlt"))
                    self.assertEqual(call.call_args.args[1:], ((), 3))
                self.assertIn("Zu wenige Positionen", get("/neu/analyse?tab=korrelation"))
            finally:
                workflow.close()


if __name__ == "__main__":
    unittest.main()
