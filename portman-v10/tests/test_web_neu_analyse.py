"""Portfolioanalyse (/neu/analyse, Nutzerauftrag 8. Dezember 2026): Gewichtung aus dem Kern, übrige Reiter vorbereitet."""
from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, DepotHolding, DepotHoldings, InstrumentInput
from portman_v10.application.portfolio_weights import portfolio_weights
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app


BASE_URL = "http://127.0.0.1:8765"
DAY = date(2026, 3, 31)


def holding(account, instrument, value=None, currency="EUR", **fields):
    return DepotHolding(account, instrument, DAY, DAY, RationalAmount(1), RationalAmount(1), "reported",
                        market_value=ExactValue(value) if value is not None else None,
                        market_value_currency=currency if value is not None else None, **fields)


class PortfolioWeightsTests(unittest.TestCase):
    def test_exact_shares_with_calculated_values_and_unvalued_positions(self):
        items = (holding("d1", "a", "600"), holding("d2", "a", "150"), holding("d1", "b", "250"),
                 holding("d1", "usd", "100", currency="USD"), holding("d1", "none"),
                 DepotHolding("d2", "coin", DAY, None, None, RationalAmount(1), "bookings_only",
                              last_trade_price=RationalAmount(1), last_trade_price_currency="EUR",
                              calculated_market_value=RationalAmount(100, 3)))
        weights = portfolio_weights(items, lambda item: item.instrument_id)
        self.assertEqual([(entry.key, entry.holding_count, entry.calculated_count) for entry in weights.entries],
                         [("a", 2, 0), ("b", 1, 0), ("coin", 1, 1)])
        # 100/3 wird für die Summe auf Cent gerundet (33,33); Anteile exakt.
        self.assertEqual(weights.total, RationalAmount.from_decimal("1033.33"))
        self.assertEqual(weights.entries[0].ratio, RationalAmount(750) / RationalAmount.from_decimal("1033.33"))
        self.assertEqual(sum((entry.ratio for entry in weights.entries), RationalAmount(0)), RationalAmount(1))
        # Fremdwährung und fehlender Kurswert: nicht geschätzt, sondern genannt.
        self.assertEqual(weights.unvalued_instrument_ids, ("usd", "none"))
        by_depot = portfolio_weights(items, lambda item: item.account_id)
        self.assertEqual([entry.key for entry in by_depot.entries], ["d1", "d2"])


class NeuAnalysePageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        self.instruments = [self.store.save_instrument(InstrumentInput(f"Fonds {index}", "ETF" if index % 2 else "stock",
                                                                       isin=f"DE00000000{index:02d}"), None)
                            for index in range(1, 11)]
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.items = tuple(holding(self.depot.account_id, item.instrument_id, str(index * 100))
                           for index, item in enumerate(self.instruments, 1))

    def _get(self, url):
        with patch.object(SQLiteStore, "get_depot_holdings",
                          side_effect=lambda as_of, ids=(), **_kw: DepotHoldings(as_of, 3, self.items)):
            response = self.client.get(url, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True))

    def test_weighting_tab_shows_donut_with_eight_slots_and_full_list(self):
        html = self._get("/neu/analyse?date=2026-03-31")
        for text in ("Portfolioanalyse", "Gewichtungsanalyse", "Gewichtung", "Rendite", "Kapital", "Gebühren", "Trades",
                     "Steuern", "Zurücksetzen", "Nach Wertpapier", "Weitere Gewichtungen", "Kurswährung",
                     "10 Wertpapiere · 2 Anlageklassen · 1 Depot · 1 Kurswährung"):
            self.assertIn(text, html)
        asset = html[html.index('id="an-sec-asset"'):html.index('id="an-further"')]
        # Summe 5.500 €; größter Anteil 1.000/5.500 = 18,18 %; 8 Farbplätze + „Sonstige (2)“.
        self.assertIn("5.500,00\xa0€", asset)
        self.assertIn("Fonds 10: 18,18 %", asset)
        self.assertEqual(asset.count('<path d="'), 9)
        self.assertIn("Sonstige (2): 5,45 %", asset)  # 200 + 100 = 300 / 5.500
        self.assertEqual(asset.count('class="weight-row"'), 10)
        self.assertIn('class="dot slot-other"', asset)
        self.assertLess(asset.index("Fonds 10"), asset.index("Fonds 9<"))
        # Diagramme untereinander (Nutzerwunsch 8. Dezember 2026): Wertpapier oben, darunter eine weitere Gewichtung.
        self.assertLess(html.index('id="an-sec-asset"'), html.index('id="an-further"'))
        self.assertIn('title="Braucht Fundamentaldaten der Wertpapiere (nicht angebunden)">Sektor</span>', html)
        self.assertIn('>18,18&nbsp;%</text>'.replace("&nbsp;", " "), asset)  # Beschriftung ab 3 %
        self.assertNotIn('>1,82 %</text>', asset)
        klasse = html[html.index('id="an-sec-klasse"'):]
        self.assertIn("ETF", klasse)
        self.assertIn("Aktien", klasse)

    def test_search_filters_list_and_other_tabs_link_existing_pages(self):
        html = self._get("/neu/analyse?date=2026-03-31&q=Fonds%201")
        asset = html[html.index('id="an-sec-asset"'):html.index('id="an-further"')]
        self.assertEqual(asset.count('class="weight-row"'), 2)  # Fonds 1 und Fonds 10
        depot = self._get("/neu/analyse?date=2026-03-31&dim=depot")
        self.assertIn('aria-current="page">Depot</a>', depot)
        self.assertIn("Depot A", depot[depot.index('id="an-sec-depot"'):])
        self.assertNotIn('id="an-sec-klasse"', depot)
        planned = self._get("/neu/analyse?tab=kapital&date=2026-03-31")
        self.assertIn("Kapital: Analyse in Vorbereitung", planned)
        planned = self._get("/neu/analyse?tab=steuern&date=2026-03-31")
        self.assertIn("Steuern: Analyse in Vorbereitung", planned)
        self.assertIn('href="/tax"', planned)
        self.assertIn('aria-current="page">Steuern</a>', planned)


class NeuAnalyseReturnsTests(NeuAnalysePageTests):
    """Reiter Rendite (Nutzerentscheidung 9. Dezember 2026): Werte nur aus get_period_returns, Berechnung im Hintergrund."""

    def _returns(self):
        from portman_v10.application.contracts import PeriodReturn, PortfolioReturns
        jan = PeriodReturn(date(2026, 1, 1), date(2026, 1, 31), RationalAmount(31, 320), "complete", RationalAmount(50))
        feb = PeriodReturn(date(2026, 2, 1), date(2026, 2, 28), RationalAmount(-1, 20), "partial", RationalAmount(-55),
                           covered=1, holding_count=2, coverage=RationalAmount(11, 12))
        mar = PeriodReturn(date(2026, 3, 1), date(2026, 3, 31), None, "unknown", covered=0, holding_count=2)
        quarter = PeriodReturn(date(2026, 1, 1), date(2026, 3, 31), None, "unknown")
        return PortfolioReturns("EUR", (), 3, (jan, feb, mar), (quarter,), (quarter,))

    def _rendite(self, url, runs=1):
        import time
        with patch.object(ImportWorkflow, "get_period_returns", return_value=self._returns()) as returns:
            html = self._get(url)
            deadline = time.monotonic() + 5
            while "Rendite wird berechnet" in html and time.monotonic() < deadline:
                time.sleep(0.02)
                html = self._get(url)
        self.assertEqual(returns.call_count, runs, "ein Hintergrundlauf je Stichtag und Datenstand")
        return html

    def test_returns_tab_shows_heatmap_partial_marker_bars_and_performance_map(self):
        self.items = tuple(holding(self.depot.account_id, item.instrument_id, str(index * 100),
                                   api_day_change_ratio=RationalAmount(index - 5, 100) if index < 10 else None)
                           for index, item in enumerate(self.instruments, 1))
        html = self._rendite("/neu/analyse?tab=rendite&date=2026-03-31")
        table = html[html.index('id="an-return-table"'):html.index('id="an-return-note"')]
        self.assertIn("+9,69\xa0%", table)  # 31/320 = 9,6875 %
        self.assertIn("−5,00\xa0%", table)
        self.assertIn('title="Teilbestand: 1 von 2 Wertpapieren bewertet, rund 92 % des Kapitals', table)
        self.assertIn('aria-label="Teilbestand">*</sup>', table)
        self.assertIn(">–</td>", table, "März und Jahr unbekannt, nie 0")
        self.assertEqual(table.count("<th scope=\"row\">2026</th>"), 1)
        chart = html[html.index('id="an-return-chart"'):]
        self.assertIn("<title>Jan 26: +9,69\xa0%</title>", chart)
        self.assertIn('class="bar-neg is-partial"', chart)
        perf = html[html.index('id="an-perf-map"'):]
        self.assertEqual(perf.count('class="pm-tile'), 10)
        self.assertIn("Fonds 10: – (kein Vortageskurs aus der Kurs-API)", perf)
        self.assertIn("Fonds 9: +4,00\xa0%", perf)
        self.assertIn("1 ohne Vortageskurs (grau)", html)
        self.assertIn('name="return_to" value="rendite"', html)
        quarters = self._rendite("/neu/analyse?tab=rendite&date=2026-03-31&rp=q", runs=0)
        self.assertIn('aria-current="true">Q</a>', quarters)
        self.assertIn('<th scope="col">Q4</th>', quarters)


class NeuAnalyseFeesTests(NeuAnalysePageTests):
    """Reiter Gebühren (Nutzerauftrag 9. Dezember 2026): Werte nur aus get_fund_costs."""

    def test_fees_tab_shows_table_totals_sold_switch_and_missing_ter(self):
        from portman_v10.application.contracts import FundCostLine, FundCosts
        first, second = self.instruments[0], self.instruments[1]
        costs = FundCosts(DAY, date(2025, 3, 31), "EUR", (), 3, (
            FundCostLine(first.instrument_id, RationalAmount(40816, 100), RationalAmount(27270, 100),
                         RationalAmount(5842, 100), RationalAmount(1673, 10000), RationalAmount(0), RationalAmount(0),
                         ExactValue("0.23"), RationalAmount(63, 100), False),
            FundCostLine(second.instrument_id, RationalAmount(3454, 100), RationalAmount(1133, 100),
                         RationalAmount(-163, 100), RationalAmount(-448, 10000), None, None, None, None, False)),
            RationalAmount(63, 100), RationalAmount(23, 10000), (second.instrument_id,))
        with patch.object(ImportWorkflow, "get_fund_costs", return_value=costs) as fund_costs:
            html = self._get("/neu/analyse?tab=gebuehren&date=2026-03-31")
            sold = self._get("/neu/analyse?tab=gebuehren&date=2026-03-31&sold=1")
        self.assertEqual([call.args[3] for call in fund_costs.call_args_list], [False, True])
        self.assertIn("ETF- und Fonds-Gebühren", html)
        self.assertIn("vom 31.03.2025 bis 31.03.2026", html)
        self.assertIn("0,63\xa0€ gesamt</strong> · 0,23\xa0% durchschnittl. Gebühren", html)
        table = html[html.index('id="an-fees-table"'):html.index('id="an-fees-note"')]
        self.assertLess(table.index("Fonds 1<"), table.index("Fonds 2<"))
        self.assertIn("408,16\xa0€", table)
        self.assertIn("ø 272,70\xa0€", table)
        self.assertIn("+58,42\xa0€", table)
        self.assertIn("↑ 16,73\xa0%", table)
        self.assertIn("−1,63\xa0€", table)
        self.assertIn("↓ 4,48\xa0%", table)
        self.assertIn("0,23\xa0%", table)
        self.assertIn(">TER fehlt</a>", table)
        self.assertIn("1 ohne gepflegte TER, nicht in der Summe.", html)
        self.assertIn('aria-checked="false"', html)
        self.assertIn('aria-checked="true"', sold)
        self.assertNotIn("Gebühren: Analyse in Vorbereitung", html)


if __name__ == "__main__":
    unittest.main()
