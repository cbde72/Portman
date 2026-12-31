"""V10-356 bis V10-360 in der Oberfläche: Vergleich, Max. Drawdown, Sharpe Ratio, Rebalancing, Kosten & Steuern."""
import time
import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import test_web_neu_analyse as base
from portman_v10.application.comparison import ComparisonOption, ComparisonOptions, series_from_closes
from portman_v10.application.contracts import CapitalMonth, PeriodReturn, PortfolioReturns
from portman_v10.application.portfolio_check import PortfolioCheck
from portman_v10.application.portfolio_health import (
    AnalysisSettings, NetEfficiencyReport, OpenLot, RebalancingReport, allocation_drift, correlation_report, lot_position, weighted_cost)
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.import_workflow import ImportWorkflow


def returns():
    spans = ((date(2026, 1, 1), date(2026, 1, 31)), (date(2026, 2, 1), date(2026, 2, 28)), (date(2026, 3, 1), date(2026, 3, 31)))
    months = tuple(PeriodReturn(start, end, ratio, "complete", R(0), R(1000), gain_without_income=R(0))
                   for (start, end), ratio in zip(spans, (R(1, 10), R(-1, 5), R(1, 10))))
    capital = tuple(CapitalMonth(start, end, R(1000), R(0), R(0), R(0), R(0), R(1000)) for start, end in spans)
    return PortfolioReturns("EUR", (), 3, months, (), (), capital)


def index_series(_self, key, days):
    if key == "index:defekt":
        return series_from_closes(key, "Defekt", (), days, "Punkte")
    return series_from_closes(key, "Testindex", ((date(2025, 12, 30), Decimal(100)), (date(2026, 1, 30), Decimal(110)),
                                                 (date(2026, 2, 27), Decimal(130))), days, "Punkte")


class ComparisonPageTests(unittest.TestCase):
    setUp = base.NeuAnalysePageTests.setUp
    _fetch = base.NeuAnalysePageTests._get

    def _get(self, url):
        with patch.object(ImportWorkflow, "get_period_returns", return_value=returns()), \
                patch.object(ImportWorkflow, "get_comparison_series", autospec=True, side_effect=index_series) as series, \
                patch.object(ImportWorkflow, "get_performance_bridge", return_value=SimpleNamespace(categories=())):
            self.series_calls = series
            html = self._fetch(url)
            deadline = time.monotonic() + 5
            while ("wird berechnet" in html) and time.monotonic() < deadline:
                time.sleep(0.02)
                html = self._fetch(url)
        return html

    def test_without_selection_the_chart_stays_as_before_and_no_quotes_are_fetched(self):
        html = self._get("/neu?date=2026-03-31")
        self.assertNotIn("db-compare-chart", html)
        self.assertNotIn('id="db-compare"', html)
        self.assertIn('id="db-compare-add"', html)
        self.series_calls.assert_not_called()

    def test_selected_index_is_drawn_named_and_kept_in_links(self):
        html = self._get("/neu?date=2026-03-31&vergleich=2.index:test&vergleich=9.index:x&vergleich=1.index:BÖSE&vergleich=3.index:test")
        self.assertIn("db-compare-chart", html)
        self.assertIn("Testindex", html)
        self.assertIn("+30,00 %", html, "130 ÷ 100 − 1; der letzte Monat bleibt ohne Kurs offen")
        self.assertIn("Linie bis 28.02.2026", html)
        self.assertIn("db-cmp-2", html)
        self.assertEqual(html.count('class="db-compare-remove"'), 1, "ungültige und doppelte Angaben entfallen")
        self.assertIn("vergleich=2.index:test", html[html.index('id="db-value-card"'):], "bleibt beim Umschalten erhalten")

    def test_missing_quotes_show_reason_instead_of_zero(self):
        html = self._get("/neu?date=2026-03-31&vergleich=1.index:defekt")
        chip = html[html.index("db-cmp-1 is-missing"):]
        self.assertNotIn("0,00 %", chip[:chip.index("</li>")])

    def test_own_depot_and_unknown_depot(self):
        html = self._get(f"/neu?date=2026-03-31&vergleich=1.depot:{self.depot.account_id}&vergleich=2.depot:gibtsnicht")
        self.assertIn("Depot A", html[html.index('id="db-compare"'):])
        self.assertIn("Depot nicht gefunden.", html)

    def test_picker_offers_groups_and_stops_after_four(self):
        options = ComparisonOptions((ComparisonOption("index:a", "Index A", "^A"), ComparisonOption("index:b", "Index B", "^B")),
                                    (ComparisonOption("wertpapier:DE0000000001", "Papier", "DE0000000001"),), 3)
        with patch.object(ImportWorkflow, "list_comparison_options", return_value=options):
            html = self._fetch("/neu/vergleich?date=2026-03-31&period=1y&vergleich=1.index:a")
            full = self.client.get("/neu/vergleich?" + "&".join(f"vergleich={slot}.index:i{slot}" for slot in range(1, 5)), base_url=base.BASE_URL)
        self.assertEqual(full.status_code, 400)
        self.assertNotIn("Index A", html)
        for text in ("Index B", "Papier", "Eigenes Depot", "Depot A", "3 weitere Indizes", "period=1y", "vergleich=2.index:b"):
            self.assertIn(text, html)

    def test_picker_without_server_still_offers_own_depots(self):
        with patch.object(ImportWorkflow, "list_comparison_options", return_value=ComparisonOptions(error="Datenserver nicht erreichbar.")):
            html = self._fetch("/neu/vergleich?date=2026-03-31")
        self.assertIn("Datenserver nicht erreichbar.", html)
        self.assertIn("Depot A", html)

    def test_drawdown_tab_and_sharpe_row(self):
        html = self._get("/neu?date=2026-03-31&value_view=drawdown")
        card = html[html.index('id="db-value-card"'):html.index('id="db-perf-card"')]
        self.assertIn("−20,00\xa0%", card.replace(" %", "\xa0%"))
        self.assertIn("Sharpe Ratio", html)
        self.assertIn("erst ab 12 vollen Monaten, vorhanden 3", html)

    def _post(self, **data):
        self.client.get("/neu/analyse", base_url=base.BASE_URL)
        with self.client.session_transaction(base_url=base.BASE_URL) as session:
            token = session["v10_csrf_token"]
        return self.client.post("/neu/analyse/einstellungen", data={"_csrf_token": token, **data}, base_url=base.BASE_URL,
                                headers={"Origin": base.BASE_URL})

    def test_settings_need_token_and_are_validated(self):
        refused = self.client.post("/neu/analyse/einstellungen", data={"section": "zins", "risk_free": "3"}, base_url=base.BASE_URL,
                                   headers={"Origin": base.BASE_URL})
        self.assertGreaterEqual(refused.status_code, 400)
        saved = self._post(section="zins", risk_free="1,5", query="period=1y&vergleich=1.index:a")
        self.assertEqual(saved.status_code, 303)
        self.assertIn("/neu?period=1y&vergleich=1.index%3Aa#db-returns", saved.location)
        self.assertEqual(self.workflow.get_analysis_settings().risk_free, Decimal("1.5"))
        self._post(section="zins", risk_free="99")
        self.assertIn("Der risikofreie Zins muss zwischen", self._get("/neu?date=2026-03-31"))
        self.assertIn("manual_error=", self._post(section="ziele", ziel_ETF="60", ziel_stock="30", band="5").location)
        self.assertIn("manual_ok=", self._post(section="ziele", ziel_ETF="62,5", ziel_stock="37,5", band="4").location)
        self.assertEqual(self.workflow.get_analysis_settings(),
                         AnalysisSettings((("ETF", Decimal("62.5")), ("stock", Decimal("37.5"))), Decimal(4), Decimal("1.5")))
        self.assertEqual(self._post(section="fremd").status_code, 400)

    def test_rebalancing_tab_shows_drift_and_missing_correlation(self):
        settings = AnalysisSettings((("ETF", Decimal(70)), ("stock", Decimal(30))))
        rows = allocation_drift([("ETF", R(600), R(6, 10)), ("stock", R(400), R(4, 10))], R(1000), settings)
        report = RebalancingReport(settings, R(1000), rows, correlation_report({}, {}, {}, base.DAY), 0, 3)
        check = PortfolioCheck(settings, R(1000), (), rows, None, None, 3)
        with patch.object(ImportWorkflow, "get_rebalancing", return_value=report), \
                patch.object(ImportWorkflow, "get_portfolio_check", return_value=check):
            html = self._fetch("/neu/analyse?tab=ziele&date=2026-03-31")
            correlation = self._fetch("/neu/analyse?tab=korrelation&date=2026-03-31")
        for text in ("Rebalancing", "60,00", "−10,00", "100,00\xa0€", "2 außerhalb des Bands", "noch keine Regeln"):
            self.assertIn(text, html)
        self.assertNotIn("Stressphasen", html)
        self.assertIn("Anlageklassen und Stressphasen", correlation)

    def test_former_tabs_open_the_matching_section(self):
        """V10-426: Ist-Stand, Rebalancing und Zielschema sind ein Reiter; alte Adressen bleiben gültig."""
        for old, anchor in (("schema", ""), ("rebalancing", "#an-classes"), ("ist", "#an-check")):
            answer = self.client.get(f"/neu/analyse?tab={old}&date=2026-03-31&neu=500", base_url="http://127.0.0.1:8765")
            self.assertEqual((answer.status_code, answer.location), (302, "/neu/analyse?tab=ziele&date=2026-03-31&neu=500" + anchor))
        tabs = self._fetch("/neu/analyse?tab=ziele&date=2026-03-31")
        tabs = tabs[tabs.index('aria-label="Analysebereiche"'):]
        tabs = tabs[:tabs.index("</nav>")]
        self.assertIn("Ist & Soll", tabs)
        for gone in ("Rebalancing", "Zielschema", "Ist-Stand"):
            self.assertNotIn(gone, tabs)

    def test_tax_tab_simulates_sale_and_rejects_bad_quantity(self):
        instrument = self.instruments[0].instrument_id
        position = lot_position(self.depot.account_id, instrument, R(20), R(20),
                                (OpenLot(date(2020, 1, 1), R(10), R(100)), OpenLot(date(2021, 1, 1), R(10), R(150))), "ETF", R(3, 10), None)
        cost = weighted_cost([(instrument, R(400), R(1))], R(400), {instrument: "ETF"}, {instrument: R(1, 5)})
        report = NetEfficiencyReport(cost, R(400), (), (position,), 0, 3)
        with patch.object(ImportWorkflow, "get_net_efficiency", return_value=report):
            plain = self._fetch("/neu/analyse?tab=steuern&date=2026-03-31")
            key = plain[plain.index('<option value="', plain.index('name="verkauf"')) + 15:]
            key = key[:key.index('"')]
            html = self._fetch(f"/neu/analyse?tab=steuern&date=2026-03-31&verkauf={key}&stueck=12")
            wrong = self._fetch(f"/neu/analyse?tab=steuern&date=2026-03-31&verkauf={key}&stueck=21")
            text = self._fetch(f"/neu/analyse?tab=steuern&date=2026-03-31&verkauf={key}&stueck=abc")
            costs = self._fetch("/neu/analyse?tab=gebuehren&date=2026-03-31")
            moved = self.client.get("/neu/analyse?tab=netto&date=2026-03-31&depot=x", base_url="http://127.0.0.1:8765")
            former = self.client.get(f"/neu/analyse?tab=netto&date=2026-03-31&verkauf={key}&stueck=12", base_url="http://127.0.0.1:8765")
            lots = self._fetch(f"/neu/analyse/tranchen?position={key}&date=2026-03-31")
            foreign = self.client.get("/neu/analyse/tranchen?position=x:y&date=2026-03-31", base_url="http://127.0.0.1:8765")
        self.assertEqual(foreign.status_code, 404)
        self.assertLess(costs.index('id="an-net-kpis"'), costs.index('ETF- und Fonds-Gebühren'), "V10-491: Kosten über der Tabelle")
        self.assertNotIn("tab=netto", costs)
        self.assertEqual((moved.status_code, moved.location), (302, "/neu/analyse?tab=gebuehren&date=2026-03-31&depot=x"))
        self.assertNotIn('name="verkauf"', costs, "Verkauf steht im Reiter Steuern")
        self.assertEqual(former.status_code, 302)
        self.assertIn("tab=steuern", former.headers["Location"])
        self.assertIn("2020", lots)
        self.assertNotIn("Kaufdatum", plain, "Tranchen laden erst beim Aufklappen")
        self.assertIn("150,00", plain[plain.index('id="an-unrealized"'):plain.index('id="an-sale"')])
        result = html[html.index('id="an-sale-result"'):html.index('id="an-lots"')]
        for value in ("20,31", "110,00", "77,00", "240,00"):  # 77 € × 26,375 %
            self.assertIn(value, result)
        for page in (wrong, text):
            self.assertNotIn('id="an-sale-result"', page)
            self.assertIn('role="alert"', page)


if __name__ == "__main__":
    unittest.main()
