"""V10-362: Kachel „Cash“ im Dashboard und Kontenauswahl in der Kontenpflege."""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput
from portman_v10.application.dashboard_cash import accrual_period, balance_days, cash_tile, yearly_rate
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
START, END = date(2025, 1, 1), date(2025, 12, 31)


def account(key, currency="EUR"):
    return SimpleNamespace(account_id=key, name=f"Konto {key}", institution="Bank", currency=currency)


class CashTileCalculationTests(unittest.TestCase):
    def test_rate_uses_average_balance_and_real_opening_day(self):
        full = balance_days(((date(2024, 5, 1), R(1000)), (date(2025, 7, 2), R(3000))), START, END)
        self.assertEqual(full, (R(1000 * 182 + 3000 * 183), 365))
        self.assertEqual(yearly_rate(R(10), balance_days(((date(2020, 1, 1), R(1000)),), START, END)), R(1, 100))
        opened = balance_days(((date(2025, 12, 22), R(1000)),), START, END)
        self.assertEqual(opened, (R(10000), 10), "vor der Eröffnung zählt kein Tag")
        self.assertIsNone(balance_days(((START, None),), START, END), "unbekannter Stand ist nicht 0")
        self.assertIsNone(yearly_rate(R(1), (R(0), 5)))
        self.assertIsNone(yearly_rate(R(0), (R(5), 5)), "ohne Zinsen kein Satz")

    def test_yearly_posting_belongs_to_the_year_before(self):
        start, end = date(2025, 12, 25), date(2026, 12, 24)
        self.assertEqual(accrual_period([date(2024, 12, 30), date(2025, 12, 30)], start, end), (date(2024, 12, 30), date(2025, 12, 29)))
        self.assertEqual(accrual_period([date(2025, 12, 30)], start, end), (date(2024, 12, 30), date(2025, 12, 29)))
        self.assertIsNone(accrual_period([date(2024, 12, 30)], start, end))

    def test_rows_shares_and_totals(self):
        tile = cash_tile([account("a"), account("b"), account("c"), account("usd", "USD")],
                         {"a": ("EUR", R(100)), "b": ("EUR", R(300)), "usd": ("USD", R(50))}, {"b": (R(3), False)},
                         {"b": (R(300 * 365), 365)}, R(1000), 4, START, END, 7)
        self.assertEqual([row.account_id for row in tile.rows], ["b", "a", "usd", "c"], "größter Stand zuerst, unbekannt zuletzt")
        rows = {row.account_id: row for row in tile.rows}
        self.assertEqual((rows["b"].share, rows["b"].interest_rate, rows["b"].interest_complete), (R(3, 10), R(1, 100), False))
        self.assertEqual((rows["a"].interest, rows["usd"].interest, rows["usd"].share), (R(0), None, None))
        self.assertIsNone(tile.total, "ein unbekannter Stand macht die Summe unbekannt")


class CashTileWebTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.store = SQLiteStore(self.data_dir / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput("Tagesgeld A", "cash", "checking", "Bank A", "EUR"), None)
        self.depot = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        self.workflow = ImportWorkflow(self.store, self.data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _get(self, url):
        response = self.client.get(url, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def _select(self, account_id, value):
        self._get("/accounts")
        with self.client.session_transaction(base_url=BASE_URL) as session:
            token = session["v10_csrf_token"]
        return self.client.post(f"/accounts/{account_id}/settings", base_url=BASE_URL, headers={"Origin": BASE_URL}, data={
            "_csrf_token": token, "expected_revision": "1", "setting": "dashboard_cash", "dashboard_cash": value})

    def test_column_stands_between_total_and_revision_and_only_for_cash(self):
        html = self._get("/accounts")
        self.assertIn("<th>Im Gesamtsaldo</th><th>Im Dashboard</th><th>Revision</th>", html)
        self.assertEqual(html.count('type="checkbox" name="dashboard_cash"'), 1)

    def test_selection_shows_and_hides_account_without_new_revision(self):
        self.assertIn("Noch kein Konto ausgewählt", self._get("/neu"))
        self.assertEqual(self._select(self.cash.account_id, "1").status_code, 303)
        self.assertEqual(self.workflow.list_dashboard_cash_accounts(), (self.cash.account_id,))
        self.assertEqual(self.store.get_account(self.cash.account_id).revision, self.cash.revision)
        tile = self._get("/neu")
        tile = tile[tile.index('id="db-cash"'):]
        self.assertIn("Tagesgeld A", tile)
        self.assertNotIn("0,00", tile[:tile.index("<td><strong>") + 30], "ohne Buchung unbekannt, nicht 0")
        self._select(self.cash.account_id, "0")
        self.assertIn("Noch kein Konto ausgewählt", self._get("/neu"))

    def test_depot_and_invalid_values_are_refused(self):
        self.assertEqual(self._select(self.depot.account_id, "1").status_code, 400)
        self.assertEqual(self._select(self.cash.account_id, "x").status_code, 400)
        self.assertEqual(self.workflow.list_dashboard_cash_accounts(), ())
        (self.data_dir / "dashboard-konten.json").write_text("{kaputt", encoding="utf-8")
        self.assertEqual(self.workflow.list_dashboard_cash_accounts(), ())

    def test_values_come_from_index_payments_and_wealth(self):
        self._select(self.cash.account_id, "1")
        day = date(2026, 3, 31)
        entry = SimpleNamespace(account_id=self.cash.account_id, date=day, amount=R(20), completeness="complete")
        line = SimpleNamespace(account_id=self.cash.account_id, instrument_id=None, currency="EUR", value=SimpleNamespace(text="1000"))
        with patch.object(ImportWorkflow, "get_payments", return_value=SimpleNamespace(entries=(entry,))) as payments, \
                patch.object(ImportWorkflow, "get_overview", return_value=SimpleNamespace(lines=(line,), data_revision=3)), \
                patch.object(ImportWorkflow, "get_wealth_by_institution",
                             return_value=SimpleNamespace(wealth=(SimpleNamespace(currency="EUR", amount=SimpleNamespace(text="4000")),))):
            tile = self.workflow.get_dashboard_cash(day)
        self.assertEqual(payments.call_args.args[:3], (day - timedelta(days=764), day, "interest"))
        row, = tile.rows
        self.assertEqual((row.balance, row.interest, row.interest_rate, row.share), (R(1000), R(20), R(2, 100), R(1, 4)))


if __name__ == "__main__":
    unittest.main()
