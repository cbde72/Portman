"""V10-362: Kachel „Cash“ im Dashboard und Kontenauswahl in der Kontenpflege."""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import re
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput
from portman_v10.application.dashboard_cash import CashTerms, accrual_period, balance_days, cash_tile, yearly_rate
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

    def _terms(self, account_id, rate="", start="", end="", token=None):
        self._get("/accounts")
        with self.client.session_transaction(base_url=BASE_URL) as session:
            token = token or session["v10_csrf_token"]
        return self.client.post("/neu/cash-konditionen", base_url=BASE_URL, headers={"Origin": BASE_URL}, data={
            "_csrf_token": token, "query": "date=2026-06-01", "konto": account_id, f"zins_{account_id}": rate,
            f"beginn_{account_id}": start, f"ende_{account_id}": end})

    def _tile(self, day="2026-06-01"):
        html = self._get(f"/neu?date={day}")
        return html[html.index('id="db-cash"'):]

    def test_terms_are_saved_shown_and_removed(self):
        key = self.cash.account_id
        self._select(key, "1")
        tile = self._tile()
        self.assertIn(">eintragen</a>", tile, "Eingabe ist auch ohne Angaben je Konto erreichbar (V10-367)")
        for target in set(re.findall(r'href="#([^"]+)"', tile)):
            self.assertEqual(tile.count(f'id="{target}"'), 1, target)
        answer = self._terms(key, "3,875", "2026-01-01", "2026-06-11")
        self.assertEqual(answer.status_code, 303)
        self.assertTrue(answer.location.endswith("/neu?date=2026-06-01#db-cash"), answer.location)
        tile = self._tile()
        for text in (">3,875 %</span>", ">Laufzeit</th>", "bis 11.06.2026", "noch 10 Tage", "gespeichert", ">ändern</a>"):
            self.assertIn(text, tile)
        self.assertIn("heute fällig", self._tile("2026-06-11"))
        self.assertIn("abgelaufen", self._tile("2026-06-12"))
        self.assertEqual(self.store.get_account(key).revision, self.cash.revision)
        self._select(key, "0")
        self._select(key, "1")
        self.assertIn(">3,875 %</span>", self._tile(), "die Auswahl lässt die Angaben stehen")
        self._terms(key)
        self.assertNotIn("Eingetragener Zinssatz", self._tile())
        self.assertEqual(self.workflow.list_dashboard_cash_accounts(), (key,))

    def test_invalid_terms_change_nothing(self):
        key = self.cash.account_id
        self._select(key, "1")
        self._terms(key, "2,5")
        for values, message in ((("abc",), "keine gültige Zahl"), (("101",), "zwischen 0 und 100"), (("-1",), "zwischen 0 und 100"),
                                (("3", "2026-06-02", "2026-06-01"), "vor dem Beginn"), (("3", "gestern"), "Ungültiges Datum")):
            with self.subTest(values):
                self._terms(key, *values)
                tile = self._tile()
                self.assertIn(message, tile)
                self.assertIn(">2,50 %</span>", tile)
        self._terms(self.depot.account_id, "3")
        self.assertIn("nur für Geldkonten", self._tile())
        self.assertEqual(self._terms(key, "4", token="falsch").status_code, 403)
        self.assertIn(">2,50 %</span>", self._tile())

    def test_terms_can_be_entered_in_the_account_list(self):
        """V10-368: Eingabe je Geldkonto unter „Konten & Depots“, unabhängig von der Dashboard-Auswahl."""
        key = self.cash.account_id
        html = self._get("/accounts")
        self.assertEqual(html.count('name="setting" value="cash_terms"'), 1, "nur Geldkonten")
        with self.client.session_transaction(base_url=BASE_URL) as session:
            token = session["v10_csrf_token"]

        def post(account_id, rate="", start="", end="", token=token):
            return self.client.post(f"/accounts/{account_id}/settings", base_url=BASE_URL, headers={"Origin": BASE_URL}, data={
                "_csrf_token": token, "expected_revision": "1", "setting": "cash_terms", f"zins_{account_id}": rate,
                f"beginn_{account_id}": start, f"ende_{account_id}": end})
        answer = post(key, "2,5", "2026-01-01", "2099-12-31")
        self.assertEqual((answer.status_code, answer.location.split("#")[1]), (303, f"konto-{key}"))
        html = self._get(answer.location)
        for text in ("2,50 % p. a.", "bis 31.12.2099", 'value="2099-12-31"', "gespeichert</span>", ">ändern</summary>"):
            self.assertIn(text, html)
        self.assertRegex(html, r'<details class="bank-group" id="bank-1" open>')
        self.assertEqual(self.store.get_account(key).revision, self.cash.revision)
        self._select(key, "1")
        self.assertIn(">2,50 %</span>", self._tile(), "dieselbe Angabe wie im Dashboard")
        for values, message in ((("abc",), "keine gültige Zahl"), (("3", "2026-06-02", "2026-06-01"), "vor dem Beginn")):
            answer = post(key, *values)
            self.assertEqual(answer.status_code, 400)
            self.assertIn(message, answer.get_data(as_text=True))
        self.assertEqual(post(self.depot.account_id, "3").status_code, 400)
        self.assertEqual(post(key, "4", token="falsch").status_code, 403)
        self.assertEqual(self.workflow.list_cash_terms(), {key: CashTerms(Decimal("2.5"), date(2026, 1, 1), date(2099, 12, 31))})
        self.assertEqual(post(key).status_code, 303)
        self.assertEqual(self.workflow.list_cash_terms(), {})

    def test_expected_interest_comes_from_balance_and_entered_rate(self):
        """V10-373: berechnete Jahreszinsen stehen getrennt von gebuchten; ohne Satz, Stand oder nach Laufzeitende „–“."""
        from portman_v10.application.dashboard_cash import expected_interest
        from portman_v10.domain.rational import RationalAmount
        day, stand = date(2026, 12, 24), RationalAmount(10000)
        self.assertEqual(expected_interest(stand, CashTerms(Decimal("2.5")), day), RationalAmount(250))
        self.assertEqual(expected_interest(stand, CashTerms(Decimal("2.5"), None, day), day), RationalAmount(250), "letzter Tag zählt")
        self.assertIsNone(expected_interest(stand, CashTerms(Decimal("2.5"), None, date(2026, 12, 23)), day))
        self.assertIsNone(expected_interest(stand, CashTerms(), day))
        self.assertIsNone(expected_interest(None, CashTerms(Decimal("2.5")), day))
        self.assertEqual(expected_interest(RationalAmount(-5), CashTerms(Decimal("2.5")), day), RationalAmount(0))
        self._select(self.cash.account_id, "1")
        self.assertIn("Zinssatz eintragen</a>", self._tile())
        self.workflow.save_cash_terms({self.cash.account_id: CashTerms(Decimal("2"))})
        line = SimpleNamespace(account_id=self.cash.account_id, instrument_id=None, currency="EUR", value=SimpleNamespace(text="1000"))
        with patch.object(ImportWorkflow, "get_overview", return_value=SimpleNamespace(lines=(line,), data_revision=3)):
            tile = self.workflow.get_dashboard_cash(date.today())
        row = tile.rows[0]
        self.assertEqual((row.expected, tile.total_expected), (RationalAmount(20), RationalAmount(20)))
        self.assertEqual((row.expected_month, tile.total_expected_month), (RationalAmount(5, 3), RationalAmount(5, 3)))
        with patch.object(ImportWorkflow, "get_dashboard_cash", return_value=tile):
            html = self._tile()
        self.assertIn("Zinsen pro Jahr<br>berechnet", html)
        self.assertIn("Zinsen pro Monat<br>berechnet", html)
        self.assertIn("1,67", html)
        self.assertNotIn("Gebuchte Zinsen", html)
        self.assertIn(">2,00 %</span>", self._tile())

    def test_all_accounts_or_none_and_broken_entries(self):
        from portman_v10.infrastructure.dashboard_cash import load_terms
        with self.assertRaises(Exception):
            self.workflow.save_cash_terms({self.cash.account_id: CashTerms(Decimal(1)), self.depot.account_id: CashTerms(Decimal(1))})
        self.assertEqual(load_terms(self.data_dir), {})
        (self.data_dir / "dashboard-konten.json").write_text(
            '{"cash": ["x"], "terms": {"a": {"rate": "2"}, "b": {"rate": "zwei"}, "c": 5, "d": {"end": "x"}}}', encoding="utf-8")
        self.assertEqual(load_terms(self.data_dir), {"a": CashTerms(Decimal(2))})
        self.assertEqual(self.workflow.list_dashboard_cash_accounts(), ("x",))


if __name__ == "__main__":
    unittest.main()
