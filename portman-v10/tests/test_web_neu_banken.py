"""Neue Oberfläche, Seite „Banken“ (/neu/banken, 7. Dezember 2026): Vermögen je Bankinstitut, aufklappbar mit Konten
und Depots, unten Gesamtvermögen und Cash-Bestand. Werte synthetisch; Kernabrufe gemockt."""
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountInput, BalanceLine, DepotHolding, DepotHoldings, InstrumentInput, Overview,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


class NeuBankenPageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.store = SQLiteStore(self.data_dir / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro A", "cash", "checking", "Bank A", "EUR"), None)
        self.depot_a = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        self.tagesgeld = self.store.save_account(AccountInput("Tagesgeld B", "cash", "savings", "Bank B", "EUR"), None)
        old = self.store.save_account(AccountInput("Altkonto", "cash", "checking", "Bank C", "EUR"), None)
        self.store.deactivate_account(old.account_id, old.revision)
        self.instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, self.data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.depot_value = ExactValue("4200.25")

    def _overview(self, as_of, account_ids=(), **_kwargs):
        return Overview(as_of, 9, (BalanceLine(self.giro.account_id, ExactValue("1234.5"), "EUR", None, "complete"),
                                   BalanceLine(self.tagesgeld.account_id, ExactValue("10000"), "EUR", None, "complete")))

    def _holdings(self, as_of, account_ids=(), **_kwargs):
        return DepotHoldings(as_of, 9, (DepotHolding(
            self.depot_a.account_id, self.instrument.instrument_id, as_of, as_of, RationalAmount.from_decimal("3"),
            RationalAmount.from_decimal("3"), "reported", "r1",
            market_value=self.depot_value, market_value_currency="EUR"),))

    def _get(self, url, headers=None):
        with patch.object(SQLiteStore, "get_overview", side_effect=self._overview), \
                patch.object(SQLiteStore, "get_depot_holdings", side_effect=self._holdings) as holdings:
            response = self.client.get(url, base_url=BASE_URL, headers=headers or {})
        return response, holdings

    @staticmethod
    def _bank(html, name):
        start = html.index(f'<span class="bank-name">{name} ')
        return html[html.rindex("<details", 0, start):html.index("</details>", start)]

    def test_banks_show_only_name_and_total_and_expand_to_accounts(self):
        response, holdings = self._get("/neu/banken?date=2026-12-31")
        self.assertEqual(response.status_code, 200)
        html = unescape(response.get_data(as_text=True))
        self.assertIn('Banken <span class="visually-hidden">am 31. Dezember 2026</span>', html)
        self.assertIn("/static/css/neu.css", html)
        self.assertNotIn("/static/css/portman.css", html)
        # Ein Kernabruf der Depotbestände für alle Depots, ohne Verlauf und ohne ausgebuchte Positionen.
        self.assertEqual(holdings.call_count, 1)
        self.assertEqual(holdings.call_args.args[1], ())
        self.assertIs(holdings.call_args.kwargs["include_closed"], False)
        self.assertEqual(re.findall(r'<span class="bank-name">([^<]+?) <span', html), ["Bank A", "Bank B"])
        self.assertNotIn("Altkonto", html)  # deaktivierte Konten zählen nicht
        bank_a = self._bank(html, "Bank A")
        head = bank_a[:bank_a.index("</summary>")]
        self.assertIn("5.434,75\xa0€", head)  # 1.234,50 Giro + 4.200,25 Kurswert Depot
        self.assertIn("2 Konten", head)
        self.assertNotIn("Giro A", head)  # zugeklappt: nur Bank und Gesamtbetrag
        self.assertNotIn(" open", bank_a[:bank_a.index(">")])
        body = bank_a[bank_a.index("</summary>"):]
        self.assertRegex(body, r'<a href="/transactions\?account=[0-9a-f]+&to=2026-12-31">Giro A</a></th>\s*<td data-label="Art">Girokonto</td>')
        self.assertRegex(body, rf'<a href="/neu/bestand\?date=2026-12-31&step=month&depot={self.depot_a.account_id}">Depot A</a>')
        self.assertIn("1.234,50\xa0€", body)
        self.assertIn("4.200,25\xa0€", body)
        summe = html[html.index('id="nk-sum"'):]
        wealth = summe[summe.index('id="nk-wealth"'):summe.index('id="nk-cash"')]
        cash = summe[summe.index('id="nk-cash"'):]
        self.assertIn("Gesamtvermögen", wealth)
        self.assertIn("15.434,75\xa0€", wealth)
        self.assertIn("Cash-Bestand", cash)
        self.assertIn("11.234,50\xa0€", cash)
        self.assertIn(">Banken</span>", html)  # Eintrag in der Seitenleiste

    def test_unknown_depot_value_gives_no_partial_sum(self):
        self.depot_value = None
        html = unescape(self._get("/neu/banken?date=2026-12-31")[0].get_data(as_text=True))
        head = self._bank(html, "Bank A")
        head = head[:head.index("</summary>")]
        self.assertIn('title="nicht belegt">–', head)
        self.assertIn("ohne 1 Wert", head)
        self.assertNotIn("1.234,50", head)
        wealth = html[html.index('id="nk-wealth"'):html.index('id="nk-cash"')]
        self.assertIn("ohne 1 Wert", wealth)
        self.assertIn("11.234,50\xa0€", html[html.index('id="nk-cash"'):])  # Cash bleibt bekannt

    def test_date_navigation_and_htmx_partial(self):
        response, _ = self._get("/neu/banken?date=2026-12-31&step=month&move=previous")
        self.assertEqual(response.status_code, 302)
        self.assertIn("date=2026-11-30", response.headers["Location"])
        response, _ = self._get("/neu/banken?date=2026-12-31&step=month&move=previous",
                                {"HX-Request": "true", "HX-Target": "institutions-view"})
        html = response.get_data(as_text=True)
        self.assertIn('id="institutions-view"', html)
        self.assertNotIn("<!doctype html>", html)
        self.assertIn("date=2026-11-30", response.headers["HX-Push-Url"])
        bad = unescape(self._get("/neu/banken?date=31.13.2026")[0].get_data(as_text=True))
        self.assertIn('role="alert"', bad)


if __name__ == "__main__":
    unittest.main()
