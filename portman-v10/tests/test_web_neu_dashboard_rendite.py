"""Dashboard-Kachel Rendite (Nutzerauftrag 20.12.2026): nur Kernwerte, formatiert."""
import re
import time
import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from portman_v10.application.contracts import CapitalMonth, InstrumentInput, PerformanceBridgeCategory, PerformanceBridgePosition, PeriodReturn, PortfolioReturns
from portman_v10.application.profit_summary import profit_summary
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from test_web_neu_analyse import NeuAnalysePageTests, holding


class NeuDashboardReturnTileTests(NeuAnalysePageTests):
    def test_ring_shows_fifteen_largest_positions(self):
        """V10-490: 15 Positionen einzeln, der Rest als „Sonstige“."""
        extra = [self.store.save_instrument(InstrumentInput(f"Fonds {index}", "ETF", isin=f"DE00000000{index:02d}"), None)
                 for index in range(11, 18)]
        self.items += tuple(holding(self.depot.account_id, item.instrument_id, str(index * 100)) for index, item in enumerate(extra, 11))
        html = self._get("/neu/?date=2026-03-31")
        ring = html[html.index('<svg class="donut"'):]
        ring = ring[:ring.index("</svg>")]
        self.assertEqual(ring.count('<path d="'), 16)
        self.assertIn('class="slot-15"', ring)
        self.assertNotIn('class="slot-16"', ring)
        self.assertIn('data-name="Fonds 3"', ring)
        self.assertIn('data-name="Sonstige (2)"', ring)  # 200 + 100 von 15.300 €
        self.assertIn("1,96 %", ring)
        amounts = [Decimal(value.replace(".", "").replace(",", ".")) for value in re.findall(r'data-betrag="([0-9.,]+) ', ring)]
        self.assertEqual((amounts[-1], sum(amounts)), (Decimal("300"), Decimal("15300")))

    def test_profile_allocation_card_shows_cash_and_securities_shares(self):
        from portman_v10.application.institution_totals import CurrencyTotal, WealthByInstitution
        from portman_v10.domain.values import ExactValue
        totals = WealthByInstitution((), (CurrencyTotal("EUR", ExactValue("1000"), 2, 0),),
                                    (CurrencyTotal("EUR", ExactValue("250"), 1, 0),), 3)
        with patch.object(ImportWorkflow, "get_wealth_by_institution", return_value=totals):
            html = self._get("/neu?date=2026-03-31")
        self.assertIn('id="db-wealth-allocation"', html)
        self.assertIn('id="db-cash-share">25,00', html)
        self.assertIn('id="db-securities-share">75,00', html)
        self.assertLess(html.index('id="db-head"'), html.index('id="db-wealth-allocation"'))
        self.assertNotIn("Bekannte EUR-Werte (Teilbestand)", html)


    def test_cash_and_wealth_value_tabs_keep_period_and_use_profile_points(self):
        from portman_v10.application.institution_totals import ProfileValuePoint
        start, end = date(2026, 3, 25), date(2026, 3, 31)
        month = PeriodReturn(start, end, R(1, 10), "complete", R(100), R(1000), gain_without_income=R(100))
        capital = CapitalMonth(start, end, R(1100), R(0), R(0), R(0), R(0), R(1000), value_start=R(1000))
        result = PortfolioReturns("EUR", (), 3, (month,), (), (), (capital,), R(1000))
        with patch.object(ImportWorkflow, "get_period_returns", return_value=result), \
                patch.object(ImportWorkflow, "get_performance_bridge", return_value=SimpleNamespace(categories=())), \
                patch.object(ImportWorkflow, "get_profile_value_history",
                             side_effect=lambda as_of, date_from, kind, progress: (
                                 ProfileValuePoint(date(2026, 3, 24), R(100), 0, False),
                                 ProfileValuePoint(end, R(200 if kind == "cash" else 1200), 0, False))) as history:
            for kind, title, value in (("cash", "Cash-Bestand", "200,00"), ("wealth", "Gesamtvermögen", "1.200,00")):
                url = "/neu?date=2026-03-31&period=1w&value_view=" + kind + "&depot=" + self.depot.account_id
                html = self._get(url)
                deadline = time.monotonic() + 5
                while "Verlauf wird berechnet" in html and time.monotonic() < deadline:
                    time.sleep(0.02)
                    html = self._get(url)
                self.assertEqual(history.call_args.args[:3], (end, start, kind))
                self.assertIn(f'data-value-view="{kind}"', html)
                self.assertIn(f'<title>31.03.26: {title} {value} €</title>', html)
                self.assertIn('name="value_view" value="' + kind + '"', html)
                self.assertIn('id="db-value-card"', html)

    def test_dashboard_range_options_and_custom_start_are_forwarded(self):
        start, end = date(2026, 3, 25), date(2026, 3, 31)
        month = PeriodReturn(start, end, R(1, 10), "complete", R(100), R(1000), gain_without_income=R(100))
        capital = CapitalMonth(start, end, R(1100), R(0), R(0), R(0), R(0), R(1000), value_start=R(1000))
        result = PortfolioReturns("EUR", (), 3, (month,), (), (), (capital,), R(1000))
        with patch.object(ImportWorkflow, "get_period_returns", return_value=result) as calculate, \
                patch.object(ImportWorkflow, "get_performance_bridge", return_value=SimpleNamespace(categories=())):
            for params in ("period=1w", "period=custom&range_from=2026-03-25"):
                with self.subTest(params=params):
                    url = "/neu?date=2026-03-31&performance=rendite&include_income=0&" + params
                    html = self._get(url)
                    deadline = time.monotonic() + 5
                    while "Verlauf wird berechnet" in html and time.monotonic() < deadline:
                        time.sleep(0.02)
                        html = self._get(url)
                    self.assertEqual(calculate.call_args.kwargs["date_from"], start)
                    self.assertIn('id="db-period-toolbar"', html)
                    for option in ("Heute", "1 Woche", "1 Monat", "3 Monate", "6 Monate", "1 Jahr",
                                   "3 Jahre", "5 Jahre", "MTD", "YTD", "Seit Kauf", "Benutzerdefiniert"):
                        self.assertIn(option, html)
                    self.assertIn("25.03.2026 – 31.03.2026", html)
                    self.assertIn('name="include_income" value="0"', html)
                    self.assertIn("24.03.26", html)
                    self.assertIn("31.03.26", html)

    def test_performance_menu_switches_real_calculated_chart_and_preserves_filters(self):
        from portman_v10.application.contracts import PeriodReturn, PortfolioReturns
        day = date(2026, 3, 31)
        start = date(2026, 3, 1)
        months = (PeriodReturn(start, day, R(1, 5), "complete", R(100), R(500),
                               gain_without_income=R(50)),)
        capital = (CapitalMonth(start, day, R(1100), R(1000), R(0), R(0), R(0), R(1000)),)
        with patch.object(ImportWorkflow, "get_period_returns",
                          return_value=PortfolioReturns("EUR", (), 3, months, (), (), capital)), \
                patch.object(ImportWorkflow, "get_performance_bridge", return_value=SimpleNamespace(categories=())):
            for mode, income, expected in (("ttwror", 1, "+20,00"), ("ttwror", 0, "+10,00"),
                                           ("rendite", 1, "+10,00"), ("rendite", 0, "+5,00")):
                with self.subTest(mode=mode, income=income):
                    url = f"/neu?date=2026-03-31&depot={self.depot.account_id}&performance={mode}&include_income={income}"
                    html = self._get(url)
                    deadline = time.monotonic() + 5
                    while "Verlauf wird berechnet" in html and time.monotonic() < deadline:
                        time.sleep(0.02)
                        html = self._get(url)
                    self.assertIn('id="db-performance-options"', html)
                    self.assertIn(f'name="performance" value="{mode}" checked', html)
                    self.assertIn(f'<title>Apr 26: {expected} %</title>', html)
                    self.assertIn(f'name="depot" value="{self.depot.account_id}"', html)

    def test_tile_shows_irr_ttwr_and_gain_per_year(self):
        capital = (CapitalMonth(date(2026, 1, 1), date(2026, 1, 31), R(5000), R(4000), R(0), R(0), R(0), R(4000)),
                   CapitalMonth(date(2026, 2, 1), date(2026, 2, 28), R(5200), R(0), R(0), R(0), R(0), R(4000)),
                   CapitalMonth(date(2026, 3, 1), date(2026, 3, 31), R(5500), R(500), R(0), R(0), R(0), R(4500)))
        months = (PeriodReturn(date(2026, 1, 1), date(2026, 1, 31), None, "unknown"),
                  PeriodReturn(date(2026, 2, 1), date(2026, 2, 28), R(1, 10), "complete"),
                  PeriodReturn(date(2026, 3, 1), date(2026, 3, 31), R(1, 10), "partial"))
        years = (PeriodReturn(date(2014, 1, 1), date(2014, 12, 31), R(1, 10), "complete"),
                 PeriodReturn(date(2026, 1, 1), date(2026, 3, 31), R(21, 100), "partial"))
        bridge = SimpleNamespace(categories=())
        with patch.object(ImportWorkflow, "get_period_returns",
                          return_value=PortfolioReturns("EUR", (), 3, months, (), years, capital)), \
                patch.object(ImportWorkflow, "get_performance_bridge", return_value=bridge):
            html = self._get("/neu?date=2026-03-31")
            deadline = time.monotonic() + 5
            while "Verlauf wird berechnet" in html and time.monotonic() < deadline:
                time.sleep(0.02)
                html = self._get("/neu?date=2026-03-31")
        for identifier in ("db-allocation", "db-activities", "db-movers", "db-allocation-depots", "db-allocation-classes"):
            self.assertIn(f'id="{identifier}"', html)
        self.assertIn("Depot A", html)
        self.assertIn("Anlageklassen", html)
        self.assertIn("Gewinner", html)
        self.assertIn("Verlierer", html)
        self.assertIn('id="db-mover-day-pane"', html)
        self.assertIn("Zum Vortag", html[html.index('id="db-day"'):][:400], "ohne aktuelle Kurse offen, nie 0")
        tile = html[html.index('id="db-returns"'):]
        tile = tile[:tile.index("</section>")]
        self.assertIn("seit 1. Februar 2026", tile, "Januar ohne Monatsrendite: Zeitraum ab Februar")
        self.assertIn("5.500,00", tile)
        self.assertIn("5.000,00", tile, "Anfangswert = Depotwert Ende Januar")
        self.assertIn("+500,00", tile, "Kapitalfluss im März")
        self.assertIn("0,00", tile[tile.index('id="db-irr"'):], "kein Gewinn im Zeitraum: IZF 0 %")
        self.assertIn("↑ 21,00", tile[tile.index('id="db-ttwr"'):], "1,1 × 1,1 − 1")
        self.assertIn('id="db-ttwr-annual"', tile)
        years_part = tile[tile.index('id="db-returns-years"'):]
        self.assertIn("2026", years_part)
        self.assertIn("+1.000,00", years_part, "Wertzuwachs 2026: 5500 − 0 − 4500")
        self.assertNotIn("2014", years_part, "Renditen erst ab 2015 (Nutzerauftrag 19.12.2026)")

    def test_tile_lists_profit_after_fees_and_taxes_and_folds_years(self):
        """V10-365: Gewinnaufstellung aus der Brücke, Jahre eingeklappt."""
        capital = (CapitalMonth(date(2026, 1, 1), date(2026, 1, 31), R(5000), R(4000), R(0), R(0), R(0), R(4000)),
                   CapitalMonth(date(2026, 2, 1), date(2026, 2, 28), R(5200), R(0), R(0), R(0), R(0), R(4000)))
        months = tuple(PeriodReturn(item.period_start, item.period_end, R(1, 10), "complete") for item in capital)
        years = (PeriodReturn(date(2026, 1, 1), date(2026, 2, 28), R(21, 100), "complete"),)
        with patch.object(ImportWorkflow, "get_period_returns",
                          return_value=PortfolioReturns("EUR", (), 3, months, (), years, capital)), \
                patch.object(ImportWorkflow, "get_performance_bridge", return_value=SimpleNamespace(categories=bridge_categories())):
            html = self._get("/neu?date=2026-02-28")
            deadline = time.monotonic() + 5
            while "Verlauf wird berechnet" in html and time.monotonic() < deadline:
                time.sleep(0.02)
                html = self._get("/neu?date=2026-02-28")
        profit = html[html.index('id="db-returns-profit"'):html.index('id="db-returns-fold"')]
        texts = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r'<span class="db-tip-text".*?</span>', "", profit))).replace("&nbsp;", " ")
        for expected in ("Kursgewinn i +1.000,00 ↑ 25,00 %", "Realisiert (Brutto) i +200,00 ↑ 20,00 %", "Dividenden (Brutto) i +100,00 * ↑ 2,00 %",
                         "Zinsen (Brutto) i +5,00 ↑ 0,10 %", "Gewinn i +1.305,00 *", "Gebühren i −30,00", "Steuern i −75,00",
                         "Nettogewinn i +1.200,00 *"):
            self.assertIn(expected, texts)
        self.assertRegex(html, r'id="db-profit-fold"><summary>Gewinn seit [^<]+</summary>\s*<table class="db-returns-table db-returns-profit"')
        self.assertEqual(html.count("<details"), html.count("</details>"))
        fold = html[html.index('id="db-returns-fold"'):]
        self.assertTrue(fold.startswith('id="db-returns-fold"><summary>Jahre 2026</summary>'), "eingeklappt")
        self.assertIn('id="db-returns-years"', fold[:fold.index("</details>")])


def bridge_categories():
    def row(name, amount, *positions, basis=None, completeness="complete"):
        return PerformanceBridgeCategory(name, amount, completeness, positions, basis)
    return (row("capital_gains", R(1000), basis=R(4000)), row("realized_capital_gains", R(200), basis=R(1000)),
            row("earnings", R(105), PerformanceBridgePosition("a", None, None, R(100), "complete", 1),
                PerformanceBridgePosition("b", None, None, None, "unknown", 1),
                PerformanceBridgePosition(None, "konto", None, R(5), "complete", 1), completeness="incomplete"),
            row("fees", R(30)), row("taxes", R(75)))


class ProfitSummaryTests(unittest.TestCase):
    def test_unknown_parts_are_never_zero(self):
        self.assertIsNone(profit_summary(()))
        self.assertIsNone(profit_summary(None))
        rows = {item.category: item for item in bridge_categories()}
        rows["realized_capital_gains"] = PerformanceBridgeCategory("realized_capital_gains", None, "unknown", (), R(0))
        value = profit_summary(rows.values())
        self.assertEqual((value.realized.amount, value.realized.ratio, value.realized.complete), (None, None, False))
        self.assertEqual((value.gain.amount, value.gain.complete), (R(1105), False), "bekannter Teilbetrag, gekennzeichnet")
        unknown = profit_summary(PerformanceBridgeCategory(name, None, "unknown") for name in rows)
        self.assertIsNone(unknown.net.amount)

    def test_no_income_is_zero_without_ratio(self):
        rows = {item.category: item for item in bridge_categories()}
        rows["earnings"] = PerformanceBridgeCategory("earnings", R(0), "complete")
        value = profit_summary(rows.values())
        self.assertEqual((value.interest.amount, value.interest.ratio, value.interest.complete), (R(0), None, True))
        self.assertEqual((value.net.amount, value.net.complete), (R(1095), True))


if __name__ == "__main__":
    unittest.main()
