from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, DepotHolding, DepotHoldings, DepotMetricTotal, InstrumentInput
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


def qty(text):
    return RationalAmount.from_decimal(text)


class WebDepotsOverviewTests(unittest.TestCase):
    """V10-88: alle Depots zum Stichtag; Werte nur aus get_depot_holdings, nichts summiert oder nachgerechnet."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        giro = store.save_account(AccountInput("Verrechnung", "cash", "settlement", "Bank", "EUR"), None)
        self.depot_a = store.save_account(AccountInput("Depot A", "position", "depot", "comdirect", reference_account_id=giro.account_id), None)
        self.depot_b = store.save_account(AccountInput("Depot B", "position", "depot", "Baader"), None)
        self.etf = store.save_instrument(InstrumentInput("Welt-ETF", "ETF", isin="IE00B4L5Y983", wkn="A0RPWH"), None)
        self.fund = store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        workflow = ImportWorkflow(store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _page(self, holdings, query="?date=2026-03-31"):
        with patch.object(SQLiteStore, "get_depot_holdings", return_value=holdings) as getter:
            response = self.client.get("/depots" + query, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True)), getter

    @staticmethod
    def _row(html, marker):
        start = html.rindex("<tr", 0, html.index(marker))
        return html[start:html.index("</tr>", start)]

    def _holding(self, depot, instrument, **values):
        return DepotHolding(depot.account_id, instrument.instrument_id, date(2026, 3, 31), date(2026, 3, 31),
                            qty(values.pop("quantity")), None, "reported", "report-1", **values)

    def test_all_depots_grouped_with_report_values(self):
        holdings = DepotHoldings(date(2026, 3, 31), 5, (
            self._holding(self.depot_a, self.etf, quantity="12.5",
                          market_value=ExactValue("1234.56"), market_value_currency="EUR",
                          purchase_value=ExactValue("1000"), purchase_value_currency="EUR",
                          gain_loss=ExactValue("234.56"), gain_loss_currency="EUR",
                          price=ExactValue("98.7648"), price_currency="EUR", price_date=date(2026, 3, 30),
                          custody_type="Girosammelverwahrung",
                          entry_price=RationalAmount(80, 1), entry_price_currency="EUR"),
            self._holding(self.depot_a, self.fund, quantity="3",
                          purchase_value=ExactValue("100"), purchase_value_currency="EUR",
                          entry_price=RationalAmount(100, 3), entry_price_currency="EUR"),
        ))
        html, getter = self._page(holdings)
        self.assertEqual({call.args[0] for call in getter.call_args_list}, {date(2026, 3, 31)})
        called = {account_id for call in getter.call_args_list for account_id in call.args[1]}
        self.assertEqual(called, {self.depot_a.account_id, self.depot_b.account_id}, "nur Depots, keine Geldkonten")
        self.assertEqual(len(getter.call_args_list), 2, "je Depot ein Abruf für Positionen und Summen")
        self.assertIn('aria-current="page"', html[html.index('href="/depots?date=2026-03-31"'):html.index('href="/depots?date=2026-03-31"') + 80])
        self.assertIn("Depotübersicht am 2026-03-31", html)

        group_a = html[html.index(f'id="depot-{self.depot_a.account_id}"'):html.index(f'id="depot-{self.depot_b.account_id}"')]
        self.assertIn(f'href="/accounts/{self.depot_a.account_id}?date=2026-03-31#holdings">Depot A</a>', group_a)
        etf = self._row(group_a, ">Welt-ETF<")
        self.assertIn("A0RPWH<br><small>Girosammelverwahrung</small>", etf)
        self.assertIn('<span class="amount-value">98.7648</span> EUR<br><small>2026-03-30</small>', etf)
        self.assertIn('<span class="amount-value">1000</span> EUR<br><small><span class="amount-value">80</span> EUR', etf)
        fund = self._row(group_a, ">Indexfonds<")
        self.assertIn('title="exakt 100/3">≈ 33.3333</span> EUR', fund, "nicht abbrechender Einstandskurs nur zur Anzeige gerundet")

        group_b = html[html.index(f'id="depot-{self.depot_b.account_id}"'):]
        self.assertIn("Kein Bestand laut Finanzreport oder Buchungen", group_b[:group_b.index("</section>")])
        self.assertNotIn("<tfoot>", group_a, "keine Summenzeile in der GUI")

    def test_each_depot_is_a_collapsed_fold_with_position_count(self):
        html, _ = self._page(DepotHoldings(date(2026, 3, 31), 5, (
            self._holding(self.depot_a, self.etf, quantity="12.5"),)))
        for depot in (self.depot_a, self.depot_b):
            self.assertIn(f'<details class="depot-fold" id="depot-fold-{depot.account_id}">', html, "standardmäßig eingeklappt")
        summary_a = html[html.index(f'id="depot-fold-{self.depot_a.account_id}"'):]
        summary_b = html[html.index(f'id="depot-fold-{self.depot_b.account_id}"'):]
        self.assertIn('<small class="depot-fold-count">1 Position</small>', summary_a[:summary_a.index("</summary>")])
        self.assertIn('<small class="depot-fold-count">kein Bestand</small>', summary_b[:summary_b.index("</summary>")])

    def test_accrued_interest_of_exactly_zero_is_hidden_unless_positions_are_missing(self):
        """Nutzerentscheidung 2. Dezember 2026: Stückzinsen 0 (vollständig belegt) ohne Zeile; mit Lücke bleibt sie."""
        items = (self._holding(self.depot_a, self.etf, quantity="1", market_value=ExactValue("10"), market_value_currency="EUR"),)
        cases = (("complete", 0, False), ("incomplete", 1, True))
        for completeness, unavailable, shown in cases:
            totals = (DepotMetricTotal("market_value", "EUR", ExactValue("10"), "complete", 1, 0),
                      DepotMetricTotal("accrued_interest", "EUR", ExactValue("0.00"), completeness, 2, unavailable))
            with self.subTest(completeness=completeness), patch.object(
                    SQLiteStore, "get_depot_holdings", side_effect=lambda as_of, account_ids, **_k: DepotHoldings(as_of, 5, items, totals=totals)):
                html = unescape(self.client.get("/depots?date=2026-03-31", base_url=BASE_URL).get_data(as_text=True))
            table = html[html.index(f'id="depot-totals-{self.depot_a.account_id}"'):]
            table = table[:table.index("</table>")]
            self.assertIn(">Kurswert<", table)
            self.assertEqual(">Stückzinsen<" in table, shown)

    def test_totals_per_depot_and_currency_come_from_core(self):
        """V10-88: Summen nur aus DepotHoldings.totals je Depot; unvollständig/unbekannt ohne Teilbetrag."""
        items = (self._holding(self.depot_a, self.etf, quantity="1", market_value=ExactValue("10"), market_value_currency="EUR"),)
        totals = (
            DepotMetricTotal("market_value", "EUR", ExactValue("1234.56"), "complete", 2, 0),
            DepotMetricTotal("purchase_value", "EUR", None, "incomplete", 2, 1),
            DepotMetricTotal("gain_loss", "USD", ExactValue("-5.5"), "complete", 1, 0),
            DepotMetricTotal("accrued_interest", None, None, "unknown", 2, 2),
        )

        def holdings(as_of, account_ids, **_kwargs):
            if tuple(account_ids) == (self.depot_a.account_id,):
                return DepotHoldings(as_of, 5, items, totals=totals)
            return DepotHoldings(as_of, 5, items, totals=(DepotMetricTotal("market_value", "EUR", ExactValue("999"), "complete", 9, 0),))

        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=holdings) as getter:
            response = self.client.get("/depots?date=2026-03-31", base_url=BASE_URL)
        html = unescape(response.get_data(as_text=True))
        self.assertIn((date(2026, 3, 31), (self.depot_a.account_id,)), [call.args for call in getter.call_args_list])
        table = html[html.index(f'id="depot-totals-{self.depot_a.account_id}"'):]
        table = table[:table.index("</table>")]
        self.assertNotIn(">999<", table, "Summen je Depot, nicht über alle Depots")
        self.assertIn('<span class="amount-positive">1234.56</span>', self._row(table, ">Kurswert<"))
        self.assertIn("unvollständig: 1 von 2 Positionen ohne Wert", self._row(table, ">Kaufwert<"))
        self.assertIn("amount-negative", self._row(table, ">Gewinn/Verlust<"))
        self.assertIn("USD", self._row(table, ">Gewinn/Verlust<"))
        self.assertIn("Währung bei 2 Positionen unbekannt", self._row(table, ">Stückzinsen<"))
        self.assertNotIn(f'id="depot-totals-{self.depot_b.account_id}"', html, "Depot ohne Bestand ohne Summen")

    def test_position_without_report_shows_calculated_value_and_counts_in_totals(self):
        """Nutzerauftrag 21.12.2026 (Baader Krypto ohne Finanzreport): Zeile zeigt die Kernbewertung als „berechnet“,
        Summe und Kopfzeile kommen aus totals_with_calculated mit Hinweis auf die berechneten Werte."""
        from dataclasses import replace

        from portman_v10.application.contracts import DepotValuation
        valuation = DepotValuation(RationalAmount(42000), "EUR", date(2026, 3, 31), "api", RationalAmount(42000), "EUR",
                                   RationalAmount.from_decimal("693.0000"), RationalAmount(600), RationalAmount(93))
        item = replace(self._holding(self.depot_a, self.etf, quantity="0.0165"), valuation=valuation)
        holdings = DepotHoldings(
            date(2026, 3, 31), 5, (item,),
            totals=(DepotMetricTotal("market_value", None, None, "not_reported", 1, 1),),
            totals_with_calculated=(DepotMetricTotal("market_value", "EUR", ExactValue("693.004"), "complete", 1, 0),),
            calculated_counts=(("market_value", "EUR", 1),))
        with patch.object(SQLiteStore, "get_depot_holdings", return_value=holdings):
            html = unescape(self.client.get("/depots?date=2026-03-31", base_url=BASE_URL).get_data(as_text=True))
        view = html[html.index(f'id="depot-view-{self.depot_a.account_id}"'):]
        view = view[:view.index("</table>")]
        self.assertIn("2026-03-31 · Kurs-API", view)
        self.assertIn("693.00</span> EUR<br><small>berechnet", view)
        self.assertIn("amount-positive\">93.00</span> EUR", view, "Gewinn/Verlust aus der Bewertung")
        table = html[html.index(f'id="depot-totals-{self.depot_a.account_id}"'):]
        row = self._row(table[:table.index("</table>")], ">Kurswert<")
        self.assertIn("≈ 693.00", row)
        self.assertNotIn("berechnet", row, "Herkunft nur in den Einzelheiten (V10-408)")
        self.assertIn('class="depot-figure-value">≈ 693.00', html, "Kopfzeile aus derselben Summe")

    def test_without_depots_shows_hint(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store = SQLiteStore(Path(temporary.name) / "v10.sqlite")
        store.migrate()
        workflow = ImportWorkflow(store, Path(temporary.name))
        self.addCleanup(workflow.close)
        response = create_app(workflow, profile="test-web").test_client().get("/depots", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="depots-empty"', response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
