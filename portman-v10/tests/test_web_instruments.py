from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import InstrumentIdentifier, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app


class WebInstrumentListTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _page(self):
        response = self.client.get("/instruments", base_url="http://127.0.0.1:8765")
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_instrument_page_shows_cost_and_result_per_depot_from_core(self):
        """V10-125: Abschnitt „Kosten und Ergebnis“ zeigt Kernzeilen; unbekannt bleibt „Unbekannt“."""
        from datetime import date
        from unittest.mock import patch
        from portman_v10.application.contracts import InstrumentDepotResult, InstrumentResult, InstrumentResultLine
        from portman_v10.domain.rational import RationalAmount

        instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        fake = InstrumentResult(instrument.instrument_id, date(2026, 1, 1), 1, (InstrumentDepotResult(None, (
            InstrumentResultLine("acquisition_cost", None, "EUR", RationalAmount.from_decimal("126.5"), 1, "complete"),
            InstrumentResultLine("income_gross", None, None, None, 2, "unknown"),
        )),))
        with patch.object(self.workflow, "get_instrument_result", return_value=fake):
            html = self.client.get(f"/instruments/{instrument.instrument_id}").get_data(as_text=True)
        self.assertIn("Kosten und Ergebnis", html)
        self.assertIn("Depot offen", html)
        self.assertIn("126.50 EUR", html)
        self.assertIn("Erträge brutto", html)
        self.assertIn("Unbekannt", html)

    def test_instrument_page_shows_position_head_and_income_per_year_from_core(self):
        """V10-176: Positionskopf und Erträge je Jahr nur aus Kernwerten; Jahre ohne Ertrag entfallen."""
        from datetime import date
        from unittest.mock import patch
        from portman_v10.application.contracts import (
            AccountInput, BalanceHistoryPage, BalanceHistoryPoint, DepotActivityLine, DepotActivitySummary, DepotHolding,
            DepotHoldings, ExactValue, InstrumentDepotResult, InstrumentResult, InstrumentResultLine)
        from portman_v10.domain.rational import RationalAmount

        depot = self.store.save_account(AccountInput("Depot Test", "position", "depot", "Testbank"), None)
        instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        as_of = date(2026, 6, 30)
        result = InstrumentResult(instrument.instrument_id, as_of, 1, (InstrumentDepotResult(depot.account_id, (
            InstrumentResultLine("realized_result", None, "EUR", RationalAmount.from_decimal("12.3"), 1, "complete"),
            InstrumentResultLine("income_net", None, "EUR", RationalAmount.from_decimal("7.4"), 2, "complete"),
            InstrumentResultLine("fee", None, "EUR", None, 1, "unknown"),
        )),))
        holding = DepotHolding(depot.account_id, instrument.instrument_id, as_of, date(2026, 3, 31),
                               RationalAmount.from_decimal("10"), RationalAmount.from_decimal("10.5"), "calculated",
                               price=ExactValue("101.25"), price_currency="EUR", price_date=date(2026, 3, 30),
                               market_value=ExactValue("1012.5"), market_value_currency="EUR",
                               entry_price=RationalAmount.from_decimal("95"), entry_price_currency="EUR",
                               fifo_cost_basis=RationalAmount.from_decimal("997.5"), fifo_cost_currency="EUR")
        history = BalanceHistoryPage((BalanceHistoryPoint(depot.account_id, date(2024, 2, 1), ExactValue("10"), None, None,
                                                          instrument.instrument_id, "complete"),), None, 1)
        calls = []

        def activity(account_id, instrument_id, until, since=None):
            calls.append((until, since))
            lines = () if until.year == 2025 else (
                DepotActivityLine("gross", None, "EUR", ExactValue(f"{until.year - 2020}.00"), 1, "complete"),
                DepotActivityLine("net", None, "EUR", ExactValue("3.70"), 1, "complete"),
                DepotActivityLine("tax", "kapitalertragsteuer", "EUR", None, 1, "unknown"))
            return DepotActivitySummary(account_id, instrument_id, until, since, 1, lines, len(lines), "complete")

        with patch.object(self.workflow, "get_instrument_result", return_value=result),                 patch.object(self.workflow, "get_depot_holdings", return_value=DepotHoldings(as_of, 1, (holding,))),                 patch.object(self.workflow, "list_balance_history", return_value=history),                 patch.object(self.workflow, "get_depot_activity", side_effect=activity):
            html = self.client.get(f"/instruments/{instrument.instrument_id}?date=2026-06-30").get_data(as_text=True)
        head = html[html.index('id="position"'):html.index('id="holdings"')]
        self.assertIn("Depot Test", head)
        self.assertIn("10.5", head)
        self.assertIn("997.5</span> EUR", head)
        self.assertIn("Ø-Kaufkurs <span>95</span> EUR", head)
        self.assertIn("101.25</span> EUR", head)
        self.assertIn("Kurs vom 2026-03-30", head)
        self.assertIn("1012.5</span> EUR", head)
        self.assertIn("12.30 EUR", head)
        self.assertIn("7.40 EUR", head)
        self.assertIn("unbekannt", head, "unbekannte Gebühr bleibt unbekannt, nie 0")
        self.assertEqual(calls, [(as_of, date(2026, 1, 1)), (date(2025, 12, 31), date(2025, 1, 1)),
                                 (date(2024, 12, 31), date(2024, 1, 1))])
        table = html[html.index('id="instrument-income-years"'):]
        table = table[:table.index("</table>")]
        self.assertEqual(re.findall(r'data-year="(\d+)"', table), ["2026", "2024"], "Jahr ohne Ertrag entfällt")
        self.assertIn("6.00 EUR", table)
        self.assertIn("3.70 EUR", table)
        self.assertIn("(kapitalertragsteuer)", table)
        self.assertIn("unvollständig", table)

    def _activity_page(self, instrument, depot, cursor=None):
        from datetime import date
        from portman_v10.application.contracts import ExactValue, InstrumentActivity, InstrumentActivityPage
        from portman_v10.domain.rational import RationalAmount

        buy = InstrumentActivity("event-buy", date(2026, 7, 1), "BUY", depot.account_id, None, ExactValue("4"),
                                 ExactValue("-101.5"), "EUR", ExactValue("1.5"), None, None, RationalAmount.from_decimal("25"), 2, "complete")
        dividend = InstrumentActivity("event-div", date(2026, 9, 1), "DIVIDEND", depot.account_id, None, None,
                                      ExactValue("8"), "EUR", None, ExactValue("2"), ExactValue("10"), None, 1, "incomplete")
        if cursor:
            return InstrumentActivityPage((buy,), None, 1, 2)
        return InstrumentActivityPage((dividend,), "1:1", 1, 2)

    def test_activity_without_cash_shows_printed_amount_marked_as_document_value(self):
        """Nutzerauftrag 8. Dezember 2026: Betrag „laut Beleg“ nur, wenn der Kern ihn als gedruckten Betrag liefert."""
        from datetime import date
        from unittest.mock import patch
        from portman_v10.application.contracts import AccountInput, ExactValue, InstrumentActivity, InstrumentActivityPage

        depot = self.store.save_account(AccountInput("Depot Test", "position", "depot", "Testbank"), None)
        instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        printed = InstrumentActivity("event-vl", date(2026, 7, 1), "BUY", depot.account_id, None, ExactValue("0.1"),
                                     ExactValue("-40"), "EUR", ExactValue("0.08"), None, None, None, 1, "complete",
                                     amount_source="printed")
        booked = InstrumentActivity("event-kauf", date(2026, 6, 1), "BUY", depot.account_id, None, ExactValue("1"),
                                    ExactValue("-50"), "EUR", None, None, None, None, 1, "complete", amount_source="cash")
        with patch.object(self.workflow, "list_instrument_activities",
                          return_value=InstrumentActivityPage((printed, booked), None, 1, 2)):
            html = self.client.get(f"/instruments/{instrument.instrument_id}").get_data(as_text=True)
        table = html[html.index('id="instrument-bookings"'):]
        rows = table[:table.index("</table>")].split("<tr")
        vl = next(row for row in rows if "-40</span> EUR" in row)
        cash = next(row for row in rows if "-50</span> EUR" in row)
        self.assertIn("laut Beleg", vl)
        self.assertNotIn("laut Beleg", cash)

    def test_instrument_page_lists_activities_with_filter_and_next_page_from_core(self):
        """V10-177: Aktivitäten nur aus list_instrument_activities; Filter und Seitenzeiger gehen an den Kern.

        Kleine Listen werden über den Kerncursor vollständig geladen (Sortierung im Browser über alle Zeilen)."""
        from unittest.mock import patch
        from portman_v10.application.contracts import AccountInput

        depot = self.store.save_account(AccountInput("Depot Test", "position", "depot", "Testbank"), None)
        instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        calls = []

        def activities(instrument_id, kinds, cursor, limit):
            calls.append((kinds, cursor))
            return self._activity_page(instrument, depot, cursor)

        with patch.object(self.workflow, "list_instrument_activities", side_effect=activities):
            html = self.client.get(f"/instruments/{instrument.instrument_id}").get_data(as_text=True)
            table = html[html.index('id="instrument-bookings"'):]
            table = table[:table.index("</table>")]
            self.assertIn("Ertrag/Dividende", table)
            self.assertIn("brutto 10 EUR", table)
            self.assertIn("2 EUR", table, "Steuern")
            self.assertIn("unvollständig", table)
            self.assertIn("Aktivitäten <small>(2)</small>", html)
            self.assertEqual([cursor for _kinds, cursor in calls], [None, "1:1"], "zweite Seite über den Kerncursor")
            self.assertIn("25</span> EUR", table, "Kurs je Stück aus dem Kern")
            self.assertIn("1.5 EUR", table)
            self.assertIn("(2 Belege)", table)
            self.assertNotIn('id="next-page"', html, "vollständig geladen, kein Nachladen")
            # Fortsetzungslinks älterer Seiten bleiben gültig: Laden ab dem übergebenen Cursor.
            more = self.client.get(f"/instruments/{instrument.instrument_id}?activity_cursor=1:1").get_data(as_text=True)
            more_table = more[more.index('id="instrument-bookings"'):]
            self.assertIn("25</span> EUR", more_table[:more_table.index("</table>")])
            self.client.get(f"/instruments/{instrument.instrument_id}?activity=sell")
            self.client.get(f"/instruments/{instrument.instrument_id}?activity=unbekannt")
        sell = ("SELL", "REDEMPTION")
        self.assertEqual(calls, [((), None), ((), "1:1"),  # Erstaufruf: beide Seiten
                                 ((), "1:1"),  # Fortsetzungslink ab Cursor
                                 (sell, None), (sell, "1:1"),  # Filter geht an den Kern
                                 ((), None), ((), "1:1")])  # unbekannter Filter = alle

    def test_instrument_page_draws_report_history_chart_with_return_and_trade_markers(self):
        """V10-178: Verlauf und Rendite nur aus get_instrument_report_history; Marken aus den Aktivitäten."""
        from datetime import date
        from unittest.mock import patch
        from portman_v10.application.contracts import (
            AccountInput, ExactValue, InstrumentReportHistory, InstrumentReportPoint)
        from portman_v10.domain.rational import RationalAmount

        depot = self.store.save_account(AccountInput("Depot Test", "position", "depot", "Testbank"), None)
        instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)

        def point(day, market, purchase, gain, report_return):
            return InstrumentReportPoint(depot.account_id, day, ExactValue("10"), ExactValue("50"), "EUR", day,
                                         ExactValue(market), ExactValue(purchase) if purchase else None,
                                         ExactValue(gain) if gain else None, "EUR", report_return)

        history = InstrumentReportHistory(instrument.instrument_id, date(2026, 12, 31), 1, (
            point(date(2026, 3, 31), "500", "400", "100", RationalAmount.from_decimal("0.25")),
            point(date(2026, 9, 30), "450", None, None, None)))
        with patch.object(self.workflow, "get_instrument_report_history", return_value=history), \
                patch.object(self.workflow, "list_instrument_activities", return_value=self._activity_page(instrument, depot, "x")):
            html = self.client.get(f"/instruments/{instrument.instrument_id}?date=2026-12-31").get_data(as_text=True)
        chart = html[html.index('id="chart"'):html.index('id="holdings"')]
        self.assertIn("<polyline", chart)
        self.assertEqual(chart.count('class="chart-dot"'), 2)
        self.assertIn("2026-03-31: 500 EUR", chart)
        self.assertIn('class="chart-marker chart-buy"', chart, "Kauf am 2026-07-01 liegt im Verlauf")
        self.assertIn("Letzter Report 2026-09-30", chart)
        self.assertIn("25.00 %", chart)
        self.assertIn("Rendite laut Report –", chart, "letzter Report ohne Kaufwert: keine Rendite")

    def test_price_chart_draws_one_line_per_depot_at_price_date_without_merging(self):
        """Kursverlauf: Kurs laut Report am Kursdatum, je Depot eine Linie; gleiches Kursdatum im Depot zählt einmal."""
        from datetime import date
        from unittest.mock import patch
        from portman_v10.application.contracts import AccountInput, ExactValue, InstrumentReportHistory, InstrumentReportPoint

        first = self.store.save_account(AccountInput("Depot A", "position", "depot", "Testbank"), None)
        second = self.store.save_account(AccountInput("Depot B", "position", "depot", "Testbank"), None)
        instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)

        def point(depot, day, price, price_day, currency="EUR"):
            return InstrumentReportPoint(depot.account_id, day, ExactValue("10"), ExactValue(price), currency, price_day,
                                         None, None, None, None, None)

        history = InstrumentReportHistory(instrument.instrument_id, date(2026, 12, 31), 1, (
            point(first, date(2026, 3, 31), "50", date(2026, 3, 30)),
            point(first, date(2026, 4, 1), "50", date(2026, 3, 30)),  # gleiches Kursdatum: einmal
            point(first, date(2026, 9, 30), "61.5", date(2026, 9, 30)),
            point(second, date(2026, 6, 30), "55.25", None),  # ohne Kursdatum: Stichtag
            point(second, date(2026, 12, 31), "70", date(2026, 12, 30))))
        with patch.object(self.workflow, "get_instrument_report_history", return_value=history):
            html = self.client.get(f"/instruments/{instrument.instrument_id}?date=2026-12-31").get_data(as_text=True)
        price = html[html.index('id="kursverlauf"'):html.index('id="chart"')]
        self.assertEqual(price.count("<polyline"), 2)
        self.assertEqual(price.count('class="chart-dot chart-series-0"'), 2, "Depot A: Kursdatum 30.03. nur einmal")
        self.assertEqual(price.count('class="chart-dot chart-series-1"'), 2)
        self.assertIn("2026-03-30: 50 EUR (Depot A)", price)
        self.assertIn("2026-06-30: 55.25 EUR (Depot B)", price)
        self.assertIn("Letzter Kurs 70 EUR (2026-12-30) · Höchst 70 EUR · Tiefst 50 EUR", price)

        mixed = InstrumentReportHistory(instrument.instrument_id, date(2026, 12, 31), 1, (
            point(first, date(2026, 3, 31), "50", None), point(second, date(2026, 6, 30), "60", None, "USD")))
        with patch.object(self.workflow, "get_instrument_report_history", return_value=mixed):
            html = self.client.get(f"/instruments/{instrument.instrument_id}?date=2026-12-31").get_data(as_text=True)
        self.assertIn("Kurse in mehreren Währungen", html)
        self.assertNotIn("chart-series-", html[html.index('id="kursverlauf"'):html.index('id="chart"')])

    def test_single_report_point_shows_table_but_no_chart(self):
        from datetime import date
        from unittest.mock import patch
        from portman_v10.application.contracts import AccountInput, ExactValue, InstrumentReportHistory, InstrumentReportPoint

        depot = self.store.save_account(AccountInput("Depot Test", "position", "depot", "Testbank"), None)
        instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        history = InstrumentReportHistory(instrument.instrument_id, date(2026, 12, 31), 1, (InstrumentReportPoint(
            depot.account_id, date(2026, 3, 31), ExactValue("10"), None, None, None, ExactValue("500"), None, None, "EUR", None),))
        with patch.object(self.workflow, "get_instrument_report_history", return_value=history):
            html = self.client.get(f"/instruments/{instrument.instrument_id}?date=2026-12-31").get_data(as_text=True)
        self.assertNotIn("<polyline", html)
        self.assertIn("mindestens zwei Reportstände", html)
        self.assertIn("Reportstände (1)", html)

    def test_income_page_shows_years_depots_instruments_and_totals_from_core(self):
        """V10-179: Seite „Erträge“ nur aus get_income_overview; unbekannt/unvollständig sichtbar, keine GUI-Summen."""
        from datetime import date
        from unittest.mock import patch
        from portman_v10.application.contracts import AccountInput, ExactValue, IncomeAmount, IncomeLine, IncomeOverview

        depot = self.store.save_account(AccountInput("Depot Test", "position", "depot", "Testbank"), None)
        instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        known = lambda text: IncomeAmount(ExactValue(text), "complete")  # noqa: E731
        unknown = IncomeAmount(None, "unknown")
        partial = IncomeAmount(ExactValue("10"), "incomplete")
        overview = IncomeOverview(date(2026, 12, 31), 1,
                                  (IncomeLine(2026, depot.account_id, instrument.instrument_id, "EUR", unknown, known("7.5"), 2),
                                   IncomeLine(2025, depot.account_id, instrument.instrument_id, "EUR", known("10"), known("8"), 1)),
                                  (IncomeLine(2026, depot.account_id, None, "EUR", unknown, known("7.5"), 2),
                                   IncomeLine(2025, depot.account_id, None, "EUR", known("10"), known("8"), 1)),
                                  (IncomeLine(2026, None, None, "EUR", unknown, known("7.5"), 2),
                                   IncomeLine(2025, None, None, "EUR", known("10"), known("8"), 1)),
                                  (IncomeLine(None, depot.account_id, None, "EUR", partial, known("15.5"), 3),),
                                  (IncomeLine(None, None, None, "EUR", partial, known("15.5"), 3),))
        with patch.object(self.workflow, "get_income_overview", return_value=overview) as getter:
            response = self.client.get("/income?date=2026-12-31", base_url="http://127.0.0.1:8765")
        self.assertEqual(response.status_code, 200)
        getter.assert_called_once_with(date(2026, 12, 31))
        html = response.get_data(as_text=True)
        self.assertIn('href="/income?date=2026-12-31"', html, "Navigation behält den Stichtag")
        years = html[html.index('id="income-years"'):html.index("</table>")]
        self.assertEqual(re.findall(r'<tr data-year="(\d+)"', years), ["2026", "2025"])
        self.assertIn("Depot Test", years)
        row_2026 = years[years.index('data-year="2026"'):years.index('data-year="2025"')]
        self.assertIn("7.5</span> EUR", row_2026)
        self.assertIn("unbekannt", row_2026, "unbekanntes Brutto nie als 0")
        footer = years[years.index("<tfoot>"):]
        self.assertIn("15.5</span> EUR", footer)
        self.assertIn("unvollständig", footer)
        details = html[html.index('id="income-year-2026"'):html.index('id="income-year-2025"')]
        self.assertNotIn(" open", details[:details.index(">")], "Jahre sind zunächst eingeklappt")
        self.assertIn(f"/instruments/{instrument.instrument_id}?date=2026-12-31#income-years", details)
        self.assertIn("Indexfonds", details)
        self.assertIn("from=2026-01-01", details)

    def test_income_page_without_income_says_so(self):
        response = self.client.get("/income", base_url="http://127.0.0.1:8765")
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="income-empty"', response.get_data(as_text=True))

    def test_ter_is_saved_on_instrument_page_and_invalid_input_changes_nothing(self):
        """V10-180: TER-Formular über set_instrument_ter; Komma und Prozentzeichen erlaubt, Unsinn abgelehnt."""
        instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        base = "http://127.0.0.1:8765"
        page = self.client.get(f"/instruments/{instrument.instrument_id}", base_url=base).get_data(as_text=True)
        self.assertIn("Für ETF/Fonds noch nicht gepflegt", page)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)
        headers = {"Origin": base, "Referer": f"{base}/instruments"}
        saved = self.client.post(f"/instruments/{instrument.instrument_id}/ter", base_url=base, headers=headers, data={
            "_csrf_token": token, "expected_revision": instrument.revision, "ter_percent": "0,07 %"})
        self.assertEqual(saved.status_code, 303)
        self.assertEqual(self.workflow.get_instrument(instrument.instrument_id).ter_percent.text, "0.07")
        after = self.client.get(saved.headers["Location"], base_url=base).get_data(as_text=True)
        self.assertIn("TER gespeichert.", after)
        self.assertIn('value="0,07"', after)
        current = self.workflow.get_instrument(instrument.instrument_id)
        for value in ("abc", "150"):
            wrong = self.client.post(f"/instruments/{instrument.instrument_id}/ter", base_url=base, headers=headers, data={
                "_csrf_token": token, "expected_revision": current.revision, "ter_percent": value})
            self.assertIn("ter=invalid", wrong.headers["Location"])
        stale = self.client.post(f"/instruments/{instrument.instrument_id}/ter", base_url=base, headers=headers, data={
            "_csrf_token": token, "expected_revision": instrument.revision, "ter_percent": "0.3"})
        self.assertIn("ter=stale", stale.headers["Location"])
        self.assertEqual(self.workflow.get_instrument(instrument.instrument_id).ter_percent.text, "0.07")

    def test_ter_column_in_instrument_list_saves_and_returns_to_row(self):
        """TER-Spalte der Wertpapierliste: gleiche Kernmethode, Rücksprung zur Zeile mit Meldung, Filter bleibt."""
        etf = self.store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        share = self.store.save_instrument(InstrumentInput("Beispiel AG", "stock", isin="DE0007164600"), None)
        bond = self.store.save_instrument(InstrumentInput("Beispielzertifikat", "certificate", isin="DE000TEST0001"), None)
        base = "http://127.0.0.1:8765"
        page = self.client.get("/instruments", base_url=base).get_data(as_text=True)
        self.assertIn("<th>TER</th>", page)
        self.assertIn(f'id="ter-{etf.instrument_id}" name="ter_percent" inputmode="decimal" size="4" value="" '
                      'placeholder="fehlt" class="check-point"', page)
        self.assertNotIn(f'id="ter-{share.instrument_id}"', page)  # Aktie: keine TER
        self.assertIn(f'id="ter-{bond.instrument_id}" name="ter_percent" inputmode="decimal" size="4" value="" '
                      'placeholder="–">', page)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)
        headers = {"Origin": base, "Referer": f"{base}/instruments"}
        saved = self.client.post(f"/instruments/{etf.instrument_id}/ter", base_url=base, headers=headers, data={
            "_csrf_token": token, "expected_revision": etf.revision, "ter_percent": "0,2", "back": "list",
            "review": "pending"})
        self.assertEqual(saved.status_code, 303)
        location = saved.headers["Location"]
        self.assertTrue(location.startswith("/instruments?"), location)
        self.assertIn("review=pending", location)
        self.assertTrue(location.endswith(f"#instrument-{etf.instrument_id}"), location)
        self.assertEqual(self.workflow.get_instrument(etf.instrument_id).ter_percent.text, "0.2")
        after = self.client.get("/instruments?ter=saved&ter_id=" + etf.instrument_id, base_url=base).get_data(as_text=True)
        self.assertIn(f'id="ter-{etf.instrument_id}" name="ter_percent" inputmode="decimal" size="4" value="0,2"', after)
        self.assertIn('<small role="status">TER gespeichert.</small>', after)
        stale = self.client.post(f"/instruments/{etf.instrument_id}/ter", base_url=base, headers=headers, data={
            "_csrf_token": token, "expected_revision": etf.revision, "ter_percent": "0,3", "back": "list"})
        self.assertIn("ter=stale", stale.headers["Location"])
        self.assertNotIn("review=", stale.headers["Location"])
        self.assertEqual(self.workflow.get_instrument(etf.instrument_id).ter_percent.text, "0.2")

    def test_depot_page_shows_development_and_timeline_from_core(self):
        """V10-180: Depotseite zeigt Entwicklung je Jahr und Zeitleiste nur aus Kernwerten."""
        from datetime import date
        from unittest.mock import patch
        from portman_v10.application.contracts import (
            AccountInput, DepotDevelopment, DepotYear, DepotYearFee, ExactValue, IncomeAmount, InstrumentActivity,
            InstrumentActivityPage)

        depot = self.store.save_account(AccountInput("Depot Test", "position", "depot", "Testbank"), None)
        instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        known = lambda text: IncomeAmount(ExactValue(text), "complete")  # noqa: E731
        year = DepotYear(2026, "EUR", known("-101.5"), known("47.25"), known("8"), known("10"), known("5.25"), known("-50"),
                         known("2.75"), (DepotYearFee("verwahrentgelt", known("1.2")),), IncomeAmount(ExactValue("0.90"), "incomplete"),
                         (instrument.instrument_id,), known("850"), date(2026, 6, 30), IncomeAmount(None, "unknown"), 5)
        development = DepotDevelopment(depot.account_id, date(2026, 12, 31), 1, (year,))
        first = InstrumentActivity(
            "event-div", date(2026, 5, 2), "DIVIDEND", depot.account_id, None, None, ExactValue("8"), "EUR", None,
            ExactValue("2"), ExactValue("10"), None, 1, "complete", instrument.instrument_id)
        second = InstrumentActivity(
            "event-div-2", date(2026, 4, 2), "DIVIDEND", depot.account_id, None, None, ExactValue("3"), "EUR", None,
            None, ExactValue("3"), None, 1, "complete", instrument.instrument_id)

        def timeline(_account_id, _kinds, cursor, _limit):
            return InstrumentActivityPage((second,), None, 1, 2) if cursor else InstrumentActivityPage((first,), "1:1", 1, 2)

        with patch.object(self.workflow, "get_depot_development", return_value=development), \
                patch.object(self.workflow, "list_depot_activities", side_effect=timeline) as lister:
            html = self.client.get(f"/accounts/{depot.account_id}?date=2026-12-31", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        table = html[html.index('id="depot-development"'):]
        table = table[:table.index("</table>")]
        for expected in ("-101.5</span> EUR", "47.25</span> EUR", "-50</span> EUR", "brutto 10", "2.75</span> EUR",
                         "Verwahrentgelt", "0.90</span> EUR", "TER fehlt bei 1", "850</span> EUR", "Report 2026-06-30", "unbekannt"):
            self.assertIn(expected, table)
        self.assertIn(f'href="/instruments/{instrument.instrument_id}#ter">Indexfonds</a>', html)
        self.assertEqual([call.args[:3] for call in lister.call_args_list],
                         [(depot.account_id, (), None), (depot.account_id, (), "1:1")], "Zeitleiste vollständig geladen")
        rows = html[html.index('id="booking-list"'):]
        rows = rows[:rows.index("</table>")]
        self.assertIn("Ertrag/Dividende", rows)
        self.assertIn(">Indexfonds</a>", rows)
        self.assertEqual(rows.count("Ertrag/Dividende"), 2, "beide Seiten in einer Tabelle")
        self.assertNotIn("timeline_cursor=", html)

    def test_empty_profile_says_so(self):
        html = self._page()
        self.assertIn("Noch keine Instrumente im Testprofil.", html)
        self.assertIn("test-web", html)

    def test_lists_all_instruments_across_pages_with_identifiers_and_unknown_marker(self):
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        self.store.save_instrument(InstrumentInput("Aa Indexfonds", "ETF", isin="IE00B4L5Y983"), None)
        self.store.save_instrument(InstrumentInput("Nur WKN", "stock", wkn="A2H57N",
                                                   identifiers=(InstrumentIdentifier("xetra", "ticker", "XETR", "ABC"),
                                                                InstrumentIdentifier("openfigi", "figi", "global", "BBG000TEST01"))), None)
        for number in range(501):  # mehr als eine Seite der Anwendungsschnittstelle
            self.store.save_instrument(InstrumentInput(f"Zz Fonds {number:03d}", "fund"), None)
        html = self._page()
        self.assertIn("504 Instrumente im Testprofil.", html)
        self.assertIn("<td>DE0008474511</td>", html)  # Fondstabelle: eigene Spalten
        self.assertIn("WKN A2H57N · ABC (XETR)</small>", html)  # Kennungen zusammengefasst, nur Tickerkennungen
        self.assertNotIn("BBG000TEST01", html)
        self.assertIn("Zz Fonds 500", html)
        # Gruppen Aktien, ETF, Sonstige; innerhalb nach Name.
        self.assertLess(html.index("Nur WKN"), html.index("Aa Indexfonds"))
        self.assertLess(html.index("Aa Indexfonds"), html.index("Indexfonds</a>"))
        self.assertLess(html.index("Indexfonds</a>"), html.index("Zz Fonds 000"))

    def _post_type(self, instrument, asset_type, revision=None, token=None):
        html = self._page()
        token = token if token is not None else re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)
        return self.client.post(f"/instruments/{instrument.instrument_id}/asset-type", base_url="http://127.0.0.1:8765",
                                headers={"Origin": "http://127.0.0.1:8765"},
                                data={"_csrf_token": token, "asset_type": asset_type,
                                      "expected_revision": str(instrument.revision if revision is None else revision)})

    def test_asset_type_is_changed_via_selection_and_keeps_name_and_identifiers(self):
        extra = InstrumentIdentifier("xetra", "ticker", "XETR", "ABC")
        instrument = self.store.save_instrument(InstrumentInput("Fonds", "security", isin="LU1681041973", wkn="A2H57N", identifiers=(extra,)), None)
        html = self._page()
        self.assertIn('<option value="security" selected disabled>security (nicht festgelegt)</option>', html)
        self.assertIn('<option value="ETF">ETF</option>', html)
        for value, label in (("stock", "Aktie"), ("certificate", "Zertifikat"), ("etc", "ETC"), ("real_estate", "Immobilie"), ("commodity", "Rohstoff"), ("crypto", "Krypto")):
            self.assertIn(f'<option value="{value}">{label}</option>', html)

        response = self._post_type(instrument, "ETF")
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        updated = self.store.get_instrument(instrument.instrument_id)
        self.assertEqual((updated.name, updated.asset_type, updated.isin, updated.wkn, updated.identifiers, updated.revision),
                         ("Fonds", "ETF", "LU1681041973", "A2H57N", (extra,), instrument.revision + 1))
        page = self.client.get(response.headers["Location"], base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn("Art gespeichert: Fonds", page)
        self.assertIn('<option value="ETF" selected>ETF</option>', page)
        self.assertNotIn("nicht festgelegt", page)
        self.assertEqual(self._post_type(updated, "commodity").status_code, 303)
        self.assertEqual(self.store.get_instrument(instrument.instrument_id).asset_type, "commodity")

    def test_invalid_type_stale_revision_and_missing_token_change_nothing(self):
        instrument = self.store.save_instrument(InstrumentInput("Aktie AG", "stock", isin="DE0007164600"), None)
        invalid = self._post_type(instrument, "Bausparvertrag")
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("Bitte eine Art aus der Auswahlliste wählen.", invalid.get_data(as_text=True))
        stale = self._post_type(instrument, "ETF", revision=instrument.revision + 3)
        self.assertEqual(stale.status_code, 409)
        self.assertIn("Instrument wurde inzwischen geändert", stale.get_data(as_text=True))
        denied = self._post_type(instrument, "ETF", token="falsch")
        self.assertEqual(denied.status_code, 403)
        self.assertIn("Instrumentpflege abgelehnt", denied.get_data(as_text=True))
        self.assertEqual(self.store.get_instrument(instrument.instrument_id), instrument)
        # TER aus der Liste mit veraltetem Token (z. B. nach Serverneustart): Instrumentmeldung mit Hinweis, nichts gespeichert.
        self._page()
        ter = self.client.post(f"/instruments/{instrument.instrument_id}/ter", base_url="http://127.0.0.1:8765",
                               headers={"Origin": "http://127.0.0.1:8765"},
                               data={"_csrf_token": "veraltet", "expected_revision": instrument.revision,
                                     "ter_percent": "0,2", "back": "list"})
        self.assertEqual(ter.status_code, 403)
        self.assertIn("Instrumentpflege abgelehnt", ter.get_data(as_text=True))
        self.assertIn("Wertpapierseite neu laden", ter.get_data(as_text=True))
        self.assertEqual(self.store.get_instrument(instrument.instrument_id), instrument)

    def _save(self, **fields):
        token = re.search(r'name="_csrf_token" value="([^"]+)"', self._page()).group(1)
        return self.client.post("/instruments", base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"},
                                data={"_csrf_token": token, **fields})

    def test_create_instrument_normalizes_codes_and_refuses_duplicates_and_missing_codes(self):
        created = self._save(name="SAP SE", asset_type="stock", isin=" de0007164600 ", wkn="716460")
        self.assertEqual(created.status_code, 303, created.get_data(as_text=True))
        instrument = self.store.list_instruments().items[0]
        self.assertEqual((instrument.name, instrument.asset_type, instrument.isin, instrument.wkn), ("SAP SE", "stock", "DE0007164600", "716460"))
        for fields, message in (
            ({"name": "Doppelt", "asset_type": "stock", "isin": "DE0007164600"}, "ISIN DE0007164600 gehört bereits zu einem anderen Instrument."),
            ({"name": "Ohne Kennung", "asset_type": "ETF"}, "ISIN oder WKN ist erforderlich"),
            ({"name": "Falsche Art", "asset_type": "security", "isin": "LU1681041973"}, "Bitte eine Art aus der Auswahlliste wählen."),
        ):
            with self.subTest(message=message):
                response = self._save(**fields)
                self.assertEqual(response.status_code, 400)
                self.assertIn(message, response.get_data(as_text=True))
                self.assertIn(f'value="{fields["name"]}"', response.get_data(as_text=True))
        self.assertEqual(len(self.store.list_instruments().items), 1)

    def test_edit_keeps_identifiers_and_unlisted_type_and_checks_revision(self):
        extra = InstrumentIdentifier("xetra", "ticker", "XETR", "AIS")
        instrument = self.store.save_instrument(InstrumentInput("Alt", "security", isin="LU1681041973", identifiers=(extra,)), None)
        edit_html = self.client.get(f"/instruments/{instrument.instrument_id}/edit", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn(f'name="expected_revision" value="{instrument.revision}"', edit_html)
        self.assertIn('<option value="security" selected>security (nicht festgelegt)</option>', edit_html)
        self.assertIn("xetra/ticker AIS (XETR)", edit_html)
        common = {"instrument_id": instrument.instrument_id, "asset_type": "security", "isin": "LU1681041973", "wkn": "A2H57N"}
        self.assertEqual(self._save(name="Neu", expected_revision=str(instrument.revision), **common).status_code, 303)
        updated = self.store.get_instrument(instrument.instrument_id)
        self.assertEqual((updated.name, updated.asset_type, updated.wkn, updated.identifiers), ("Neu", "security", "A2H57N", (extra,)))
        stale = self._save(name="Nochmal", expected_revision=str(instrument.revision), **common)
        self.assertEqual(stale.status_code, 409)
        self.assertIn("Instrument wurde inzwischen geändert", stale.get_data(as_text=True))
        self.assertEqual(self.store.get_instrument(instrument.instrument_id).name, "Neu")

    def test_crypto_type_is_selectable_and_needs_no_isin_or_wkn(self):
        # Nutzerwunsch 14. Dezember 2026: Anlageart „Krypto“ beim Anlegen und Bearbeiten wählbar.
        form_html = self.client.get("/instruments/new", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn('<option value="crypto">Krypto</option>', form_html)
        self.assertIn("Ausnahme Krypto: ohne ISIN/WKN", form_html)
        created = self._save(name="Testcoin", asset_type="crypto")
        self.assertEqual(created.status_code, 303, created.get_data(as_text=True))
        instrument = self.store.list_instruments().items[0]
        self.assertEqual((instrument.name, instrument.asset_type, instrument.isin, instrument.wkn), ("Testcoin", "crypto", None, None))
        edit_html = self.client.get(f"/instruments/{instrument.instrument_id}/edit", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn('<option value="crypto" selected>Krypto</option>', edit_html)
        self.assertNotIn("nicht festgelegt", edit_html)
        # Andere Arten brauchen weiterhin ISIN oder WKN; Wechsel von Krypto zu Aktie ohne Kennung wird abgelehnt.
        refused = self._save(name="Testcoin", asset_type="stock", instrument_id=instrument.instrument_id,
                             expected_revision=str(instrument.revision))
        self.assertEqual(refused.status_code, 400)
        self.assertIn("ISIN oder WKN ist erforderlich", refused.get_data(as_text=True))
        # Bestehendes Instrument per Auswahlliste der Übersicht auf Krypto umstellen.
        other = self.store.save_instrument(InstrumentInput("Anderer Coin", "security", isin="XF000BTC0017"), None)
        self.assertEqual(self._post_type(other, "crypto").status_code, 303)
        self.assertEqual(self.store.get_instrument(other.instrument_id).asset_type, "crypto")
        self.assertIn('<option value="crypto" selected>Krypto</option>', self._page())

    def test_german_isin_offers_derived_wkn_only_as_marked_suggestion(self):
        html = self.client.get("/instruments/new?name=BASF&isin=DE000BASF111", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn('name="wkn" value=""', html)
        self.assertIn("WKN <strong>BASF11</strong> – aus der deutschen ISIN abgeleitet", html)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)
        applied = self.client.post("/instruments/suggest", base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"},
                                   data={"_csrf_token": token, "name": "BASF", "asset_type": "stock", "isin": "DE000BASF111", "wkn": "",
                                         "apply_derived_wkn": "1"}).get_data(as_text=True)
        self.assertIn('name="wkn" value="BASF11"', applied)
        self.assertNotIn('id="derived-wkn"', applied)
        self.assertEqual(self.store.list_instruments().items, ())
        for isin in ("US0378331005", "DE000BASF112"):
            with self.subTest(isin=isin):
                other = self.client.get(f"/instruments/new?isin={isin}", base_url="http://127.0.0.1:8765").get_data(as_text=True)
                self.assertNotIn('id="derived-wkn"', other)

    def test_prefilled_create_from_import_returns_only_to_local_import_page(self):
        html = self.client.get("/instruments/new?name=Fonds&isin=LU1681041973&return_to=/jobs/abc",
                               base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn('id="instrument-name" name="name" value="Fonds"', html)
        self.assertIn('name="isin" value="LU1681041973"', html)
        self.assertIn('name="return_to" value="/jobs/abc"', html)
        back = self._save(name="Fonds", asset_type="ETF", isin="LU1681041973", return_to="/jobs/abc")
        self.assertEqual((back.status_code, back.headers["Location"]), (303, "/jobs/abc"))
        for target in ("https://evil.example/", "//evil.example/jobs/x", "/jobs/..\\x"):
            with self.subTest(target=target):
                self.assertIn('name="return_to" value=""', self.client.get(f"/instruments/new?return_to={target}", base_url="http://127.0.0.1:8765").get_data(as_text=True))
        open_redirect = self._save(name="Zwei", asset_type="ETF", wkn="ABC123", return_to="https://evil.example/")
        self.assertTrue(open_redirect.headers["Location"].startswith("/instruments?saved="))

    def test_import_preview_offers_prefilled_create_link_only_when_commit_does_not_create(self):
        from io import BytesIO
        from synthetic_pdf import make_text_pdf
        token = re.search(r'name="_csrf_token" value="([^"]+)"', self._page()).group(1)
        text = "comdirect\nWertpapierkauf\nDepotnummer: 123456\nStk. 0,125 Fonds DE0008474511\nZu Ihren Lasten EUR 126,50\nValuta 01.07.2026"
        response = self.client.post("/imports", data={"_csrf_token": token, "pdf": (BytesIO(make_text_pdf(text)), "kauf.pdf")},
                                    content_type="multipart/form-data", base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"})
        job_id = response.headers["Location"].rsplit("/", 1)[-1]
        job = self.workflow.wait(job_id, timeout=15)
        resolution = {item.instrument_resolution for item in self.workflow.get_import_preview(job.import_id).items}
        html = self.client.get(response.headers["Location"], base_url="http://127.0.0.1:8765").get_data(as_text=True)
        if resolution == {"will_create"}:
            self.assertNotIn('class="create-instrument"', html)
        else:
            self.assertIn('class="create-instrument"', html)
            self.assertIn("isin=DE0008474511", html)
            self.assertIn(f"return_to=/jobs/{job_id}", html)

    def test_navigation_links_instruments_from_other_pages(self):
        """Hauptbereich „Stammdaten“ führt zu den Konten; dort liegen die Wertpapiere als Reiter."""
        for path, link in (("/", "/accounts"), ("/accounts", "/instruments")):
            with self.subTest(path=path):
                self.assertIn(f'href="{link}"', self.client.get(path, base_url="http://127.0.0.1:8765").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
