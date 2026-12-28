"""V10-414: Randfälle aus der Codeprüfung vom 26.12.2026; alle Angaben frei erfunden."""
import re
import tempfile
import unittest
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_annual_forecast
import test_dividends
import test_search_store
import test_web_neu_vergleich
import test_web_tax
from portman_v10.application.annual_forecast import build_annual_forecast
from portman_v10.application.contracts import AccountInput, Search
from portman_v10.application.dividends import announced_scales
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.overview import shift
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


def duplicate_ids(html):
    return [value for value, count in Counter(re.findall(r'\sid="([^"]+)"', html)).items() if count > 1]


class CoreRuleTests(unittest.TestCase):
    def test_rounded_zero_has_no_sign_and_comparisons_are_complete(self):
        self.assertEqual((R(-1, 1000).display(2), R(-1, 1000).display(0), R(-1, 200).display(2)), ("0.00", "0", "-0.01"))
        self.assertTrue(R(1, 3) <= R(2, 6) and R(1, 3) >= R(2, 6) and not R(1, 2) <= R(1, 3))

    def test_two_depots_share_one_announcement_but_two_payments_do_not(self):
        entry, announced = test_dividends.entry, test_dividends.announced
        day = date(2026, 4, 15)
        outlook = {"XS0000000001": [announced("2026-04-14", "1.00"), announced("2027-05-02", "1.20")]}
        both = [entry(day, "30", event_id="depot-a"), entry(day, "60", event_id="depot-b")]
        scale = (R.from_decimal("1.2"), 5)
        self.assertEqual(announced_scales(both, {"A": "XS0000000001"}, outlook, 2027), {"depot-a": scale, "depot-b": scale})
        outlook["XS0000000001"].insert(1, announced("2026-05-10", "1.00"))
        apart = [entry(day, "30", event_id="april"), entry(date(2026, 5, 10), "30", event_id="mai")]
        self.assertEqual(len(announced_scales(apart, {"A": "XS0000000001"}, outlook, 2027)), 1)

    def test_income_of_unclassified_security_has_no_assumed_quota(self):
        for asset_type, known in (("security", False), (None, False), ("stock", True)):
            service = test_annual_forecast.AnnualForecastTests().service()
            service.get_instruments.return_value = (SimpleNamespace(instrument_id="fund", asset_type=asset_type),)
            result = build_annual_forecast(service, date(2026, 12, 23))
            self.assertEqual(not result.taxes.incomplete, known, asset_type)
            self.assertEqual(result.net_income.amount is not None, known, asset_type)

    def test_shift_stays_inside_the_calendar(self):
        for day in (date.min, date.max, date(2026, 12, 26)):
            for unit in ("day", "month", "year"):
                for step in (-1, 1):
                    self.assertIsInstance(shift(day, unit, step), date)


class SearchTotalsTests(unittest.TestCase):
    setUp = test_search_store.SearchStoreTests.setUp

    def test_totals_are_reused_only_for_the_same_data_and_filter(self):
        query = Search(account_ids=(self.cash.account_id,))
        first = self.store.search_transactions(query)
        self.assertEqual(self.store.search_transactions(query).total_count, first.total_count)
        self.assertEqual(self.store.search_transactions(Search(kinds=("INTEREST",), account_ids=(self.cash.account_id,))).total_count, 1)
        self.store.save_event(PersistedEventInput(EventInput("event-neu", "INTEREST", date(2026, 6, 2)), (
            PositionInput("pos-neu", self.cash.account_id, date(2026, 6, 2), "EUR", ExactValue("7")),)))
        after = self.store.search_transactions(query)
        self.assertEqual(after.total_count, first.total_count + 1)
        self.assertEqual(R.from_decimal(dict(after.amount_totals)["EUR"].text), R.from_decimal(dict(first.amount_totals)["EUR"].text) + R(7))


class CompareWithoutScriptTests(unittest.TestCase):
    setUp = test_web_neu_vergleich.ComparisonPageTests.setUp
    _fetch = test_web_neu_vergleich.ComparisonPageTests._fetch
    _get = test_web_neu_vergleich.ComparisonPageTests._get

    def test_selection_opens_as_plain_page(self):
        html = self._get("/neu?date=2026-03-31&vergleich_auswahl=1")
        self.assertIn("Depot A", html)
        self.assertNotIn("Auswahl wird geladen", html)
        self.assertIn(f"depot:{self.depot.account_id}", html)


class TaxPageTests(unittest.TestCase):
    setUp = test_web_tax.WebTaxTests.setUp
    _get = test_web_tax.WebTaxTests._get
    _post = test_web_tax.WebTaxTests._post
    _subject = test_web_tax.WebTaxTests._subject

    def test_ids_are_unique_with_several_subjects(self):
        self._subject()
        other = self.store.save_account(AccountInput("Giro B", "cash", "checking", "Bank B", "EUR"), None)
        self._post("/tax", {"bank_owner_context": "Bank B – Einzelperson", "owner_label": "Test Person", "account_ids": [other.account_id]})
        self.assertEqual(len(self.workflow.list_tax_subjects().items), 2)
        for view in ("uebersicht", "freistellung", "toepfe", "vorab", "belege", "einstellungen"):
            with self.subTest(view=view):
                self.assertEqual(duplicate_ids(self._get(f"/neu/steuern?ansicht={view}&jahr={date.today().year}")), [])


class PageEdgeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = SQLiteStore(Path(temporary.name) / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank A", "EUR"), None)
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank A", reference_account_id=self.giro.account_id), None)
        for number in range(3):
            day = date(2026, 6, 1) + timedelta(days=number)
            self.store.save_event(PersistedEventInput(EventInput(f"e{number}", "INTEREST", day), (
                PositionInput(f"p{number}", self.giro.account_id, day, "EUR", ExactValue("5")),)))
        self.workflow = ImportWorkflow(self.store, Path(temporary.name))
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def test_calendar_limits_do_not_break_pages(self):
        for path in ("/overview?date=0001-01-01", "/overview?date=9999-12-31", "/income?date=9999-12-31", "/income?date=0001-01-01",
                     "/depots?date=0001-01-01", "/depots?date=9999-12-31", "/payments?from=2026-01-01&to=9999-12-31",
                     "/payments?from=0001-01-01&to=2026-01-01", "/neu/nachtragen/trades?year=0", "/neu/nachtragen/trades?year=99999999999",
                     "/neu/nachtragen/ertragsteuer?year=-1"):
            self.assertLess(self.client.get(path, base_url=BASE_URL).status_code, 500, path)

    def test_export_reads_large_pages(self):
        with patch.object(SQLiteStore, "search_transactions", autospec=True, side_effect=SQLiteStore.search_transactions) as search:
            response = self.client.get("/transactions/export?limit=2", base_url=BASE_URL)
        self.assertEqual(len([line for line in response.get_data(as_text=True).split("\r\n") if line]), 4)
        self.assertEqual([call.args[1].limit for call in search.call_args_list], [500])

    def test_page_of_an_earlier_session_says_so(self):
        self.client.get("/", base_url=BASE_URL)
        with self.assertLogs(level="WARNING") as logs:
            for path, text in (("/neu/bestand/kurse", "früheren Programmsitzung"), ("/imports", "Upload nur von der geöffneten lokalen V10-Seite erlaubt")):
                response = self.client.post(path, base_url=BASE_URL, headers={"Origin": "null"}, data={"_csrf_token": "alt"})
                self.assertEqual(response.status_code, 403, path)
                self.assertIn(text, response.get_data(as_text=True))
        self.assertTrue(any("upload_import" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()
