"""Prüfbefund 22. November 2026: erwarteter Bestand aus dem Vorreport je Report UND Wertpapier (Migration 0055).

Vorher hatte die Tabelle nur report_id als Schlüssel; beim Neuaufbau überschrieb jede Wertpapierreihe den Wert der
vorherigen, und alle Wertpapiere eines Reports zeigten denselben „laut Buchungen“-Wert.
"""
from datetime import date
import unittest
import re

import test_performance_bridge as bridge_tests
from portman_v10.application.contracts import ApplicationError, ErrorCode, ExchangeRateInput, MarketPriceInput
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.sqlite_store import SQLiteStore

R = RationalAmount


class DepotReportReconciliationTests(unittest.TestCase):
    def setUp(self):
        fixture = bridge_tests.PerformanceBridgeTest("test_validation_and_workflow_wiring")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.store = fixture.store
        fund, stock = fixture.fund, fixture.stock
        fixture._report("rep-1", "2026-01-31", ((fund, "10", "1100", "110"), (stock, "2", "200", "100")))
        fixture._event("buy-fund", "BUY", date(2026, 3, 1), "-500", "5")  # nur der Fonds bewegt sich
        fixture._report("rep-2", "2026-06-30", ((fund, "15", "1650", "110"), (stock, "3", "330", "110")))
        with self.store.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._rebuild_balance_index(connection, revision)

    def test_expected_quantity_per_instrument_in_same_report(self):
        fund, stock = self.fixture.fund.instrument_id, self.fixture.stock.instrument_id
        holdings = self.store.get_depot_holdings(date(2026, 6, 30))
        history = {(item.report_id, item.instrument_id): item for item in holdings.report_history}
        self.assertEqual(history[("rep-2", fund)].expected_quantity, R(15), "10 laut Vorreport + 5 gekauft")
        self.assertEqual(history[("rep-2", fund)].difference, R(0))
        self.assertEqual(history[("rep-2", stock)].expected_quantity, R(2), "eigener Wert, nicht der des Fonds")
        self.assertEqual(history[("rep-2", stock)].difference, R(1))
        self.assertIsNone(history[("rep-1", fund)].expected_quantity, "erster Report ohne Vorreport")
        items = {item.instrument_id: item for item in holdings.items}
        self.assertEqual(items[fund].expected_from_previous_report, R(15))
        self.assertEqual(items[stock].expected_from_previous_report, R(2))
        self.assertEqual(items[stock].report_difference, R(1))

    def test_previous_report_and_bookings_explain_expected_quantity(self):
        fund, stock = self.fixture.fund.instrument_id, self.fixture.stock.instrument_id
        history = {(item.report_id, item.instrument_id): item for item in self.store.get_depot_holdings(date(2026, 6, 30)).report_history}
        row = history[("rep-2", fund)]
        self.assertEqual((row.previous_report_as_of, row.previous_reported_quantity), (date(2026, 1, 31), R(10)))
        self.assertEqual((row.booked_quantity, row.booking_count), (R(5), 1))
        self.assertEqual([(item.event_id, item.effective_date, item.kind, item.quantity) for item in row.bookings],
                         [("buy-fund", date(2026, 3, 1), "BUY", R(5))])
        self.assertEqual(row.previous_reported_quantity + row.booked_quantity, row.expected_quantity)
        other = history[("rep-2", stock)]
        self.assertEqual((other.previous_reported_quantity, other.booked_quantity, other.booking_count, other.bookings),
                         (R(2), R(0), 0, ()))
        first = history[("rep-1", fund)]
        self.assertEqual((first.previous_report_as_of, first.booked_quantity, first.bookings), (None, None, ()))

    def test_first_report_only_reconciles_exact_quantity_at_cutoff(self):
        fund = self.fixture.fund.instrument_id
        self.fixture._event("first-buy", "BUY", date(2026, 1, 15), "-800", "8")
        self.fixture._event("first-sell", "SELL", date(2026, 1, 20), "100", "-1")
        self.fixture._event("first-day", "BUY", date(2026, 1, 31), "-300", "3")
        self.fixture._event("later-settlement", "BUY", date(2026, 1, 31), "-100", "1")
        with self.store.transaction() as connection:
            connection.execute("UPDATE positions SET depot_booked_on='2026-02-02' WHERE position_id='later-settlement-qty'")

        def first_report():
            return next(item for item in self.store.get_depot_holdings(date(2026, 6, 30)).report_history
                        if item.report_id == "rep-1" and item.instrument_id == fund)

        first = first_report()
        self.assertEqual((first.previous_report_as_of, first.booked_quantity, first.booking_count), (None, R(10), 3))
        self.assertEqual([item.event_id for item in first.bookings], ["first-buy", "first-sell", "first-day"])
        self.assertEqual((first.expected_quantity, first.difference), (R(10), R(0)))

        with self.store.transaction() as connection:
            connection.execute("UPDATE depot_report_positions SET quantity_decimal='11' WHERE report_id='rep-1' AND instrument_id=?",
                               (fund,))
        first = first_report()
        self.assertEqual((first.booked_quantity, first.expected_quantity, first.difference), (R(10), None, None))

        self.fixture._report("rep-conflict", "2026-01-31", ((self.fixture.fund, "10", "1000", "100"),))
        conflict = next(item for item in self.store.get_depot_holdings(date(2026, 1, 31)).report_history
                        if item.report_id == "rep-conflict")
        self.assertEqual((conflict.booked_quantity, conflict.expected_quantity, conflict.difference), (R(10), None, None))

    def test_first_report_with_unknown_purchase_remains_open(self):
        self.fixture._event("known-buy", "BUY", date(2026, 1, 15), "-1000", "10")
        self.fixture._event("unknown-buy", "BUY", date(2026, 1, 20), "-100", attribute=self.fixture.fund)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO position_cash_types(position_id,movement_type,import_id,source_kind,recorded_at) "
                               "VALUES('unknown-buy-cash','SECURITY_BUY','perf-import','import','2026-01-20T00:00:00+00:00')")
        first = next(item for item in self.store.get_depot_holdings(date(2026, 1, 31)).report_history
                     if item.instrument_id == self.fixture.fund.instrument_id)
        self.assertEqual([(item.event_id, item.quantity) for item in first.bookings], [("known-buy", R(10)), ("unknown-buy", None)])
        self.assertEqual((first.booked_quantity, first.expected_quantity, first.difference), (None, None, None))
        # V10-384: Die Integritätsprüfung nutzt dieselben Regeln wie der Index, auch für Käufe ohne Stückzahl.
        with self.store.transaction() as connection:
            SQLiteStore._rebuild_balance_index(connection, connection.execute("SELECT data_revision FROM app_state").fetchone()[0])
        self.assertNotIn("balance_index", {finding.code for finding in self.store.check_integrity().findings})

    def test_current_valuation_uses_latest_price_and_current_quantity(self):
        fund = self.fixture.fund.instrument_id
        self.fixture._event("later-buy", "BUY", date(2026, 4, 1), "-240", "2",
                            (("trade_value", "120", "price"),))
        self.fixture._event("buy-without-price", "BUY", date(2026, 4, 2), "-120", "1")
        self.fixture._event("future-buy", "BUY", date(2026, 5, 1), "-130", "1",
                            (("trade_value", "130", "price"),))

        def holding(day):
            return next(item for item in self.store.get_depot_holdings(day).items if item.instrument_id == fund)

        # Der Reportwert bleibt historischer Beleg; der angezeigte Bestand wächst durch die Buchungen.
        report_based = holding(date(2026, 3, 5))
        self.assertEqual((report_based.current_quantity, report_based.market_value, report_based.valuation.market_value),
                         (R(15), ExactValue("1100"), R(1650)))
        self.assertEqual(report_based.valuation.source, "report")
        trade_based = holding(date(2026, 4, 3))
        self.assertEqual((trade_based.current_quantity, trade_based.valuation.price, trade_based.valuation.market_value),
                         (R(18), R(120), R(2160)))
        self.assertEqual(trade_based.valuation.price_date, date(2026, 4, 1))

        self.store.save_market_price(MarketPriceInput(fund, date(2026, 4, 2), ExactValue("125"), "EUR",
                                                      "kurs-api:test", "2026-04-03T00:00:00+00:00", "complete"))
        self.assertEqual((holding(date(2026, 4, 3)).valuation.source, holding(date(2026, 4, 3)).valuation.market_value),
                         ("api", R(2250)))

    def test_issuer_certificate_has_no_cached_price_series(self):
        from types import SimpleNamespace
        from portman_v10.application.optimization_comparison import market_symbol
        self.assertIsNone(market_symbol(SimpleNamespace(asset_type="certificate", isin="DE000LS9XXX0")))
        self.assertEqual(market_symbol(SimpleNamespace(asset_type="stock", isin="US0378331005")), "US0378331005")

    def test_bank_value_without_price_gives_calculated_price(self):
        """V10-477: Der Onlinebestand nennt nur Stückzahl und Kurswert; daraus folgt der Kurs, bis ein neuerer vorliegt."""
        fund, stock = self.fixture.fund.instrument_id, self.fixture.stock.instrument_id
        with self.store.transaction() as connection:
            connection.execute("UPDATE depot_report_positions SET price_decimal=NULL,price_currency=NULL,price_date=NULL,"
                               "market_value_decimal='361' WHERE report_id='rep-2' AND instrument_id=?", (stock,))

        def valuation(day, instrument=stock):
            return next(item for item in self.store.get_depot_holdings(day).items if item.instrument_id == instrument).valuation

        value = valuation(date(2026, 7, 5))
        self.assertEqual((value.source, value.price, value.price_date, value.market_value),
                         ("report_value", R(361) / R(3), date(2026, 6, 30), R(361)))
        from portman_v10.infrastructure.import_workflow import ImportWorkflow
        from portman_v10.web.server import create_app
        workflow = ImportWorkflow(self.store, self.fixture.root)
        self.addCleanup(workflow.close)
        html = create_app(workflow, profile="test-web").test_client().get(
            f"/neu/bestand?date=2026-07-05&pos={stock}", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn("Kurswert der Bank geteilt durch die Stückzahl", html)
        self.assertIn("Kurswert laut Bank vom 30.06.2026", html)
        self.assertEqual(valuation(date(2026, 6, 29)).source, "report", "vorher gilt der ältere Reportkurs")
        self.assertEqual(valuation(date(2026, 7, 5), fund).source, "report")
        # Ein Schlusskurs bis sieben Tage davor geht vor, ein älterer nicht.
        for day, expected in ((date(2026, 6, 22), "report_value"), (date(2026, 6, 23), "api")):
            self.store.save_market_price(MarketPriceInput(stock, day, ExactValue("121"), "EUR", "kurs-api:test",
                                                          "2026-07-01T00:00:00+00:00", "complete"))
            self.assertEqual(valuation(date(2026, 7, 5)).source, expected)
        # Neuere Abrechnung geht vor; Kurswert in Fremdwährung wird nicht umgedeutet.
        self.fixture._event("stock-buy", "BUY", date(2026, 7, 2), "-125", "1", (("trade_value", "125", "price"),),
                            instrument=self.fixture.stock)
        self.assertEqual((valuation(date(2026, 7, 5)).source, valuation(date(2026, 7, 5)).price), ("trade", R(125)))
        with self.store.transaction() as connection:
            connection.execute("UPDATE depot_report_positions SET market_value_currency='USD' WHERE report_id='rep-2' AND instrument_id=?", (stock,))
            connection.execute("DELETE FROM market_prices")
        self.assertNotEqual(valuation(date(2026, 7, 1)).source, "report_value")

    def test_foreign_report_price_is_valued_in_euro_with_stored_reference_rate(self):
        stock = self.fixture.stock.instrument_id
        with self.store.transaction() as connection:
            connection.execute("UPDATE depot_report_positions SET price_currency='USD' WHERE report_id='rep-2' AND instrument_id=?", (stock,))

        def valuation():
            return next(item for item in self.store.get_depot_holdings(date(2026, 6, 30)).items if item.instrument_id == stock).valuation

        self.assertEqual(self.store.foreign_report_price_days(), {"USD": {date(2026, 6, 30)}})
        unconverted = valuation()
        self.assertEqual((unconverted.currency, unconverted.market_value), ("USD", R(330)), "ohne Wechselkurs keine Schätzung")
        self.store.save_exchange_rate(ExchangeRateInput("EUR", "USD", date(2026, 6, 22), ExactValue("1.1"), "ezb", "2026-06-30T00:00:00+00:00"))
        self.assertEqual(valuation().currency, "USD", "Wechselkurs älter als sieben Tage zählt nicht")
        self.store.save_exchange_rate(ExchangeRateInput("EUR", "USD", date(2026, 6, 29), ExactValue("1.25"), "ezb", "2026-06-30T00:00:00+00:00"))
        self.assertEqual(self.store.foreign_report_price_days(), {}, "vorhandener Wechselkurs wird nicht erneut abgerufen")
        converted = valuation()
        self.assertEqual((converted.source, converted.price, converted.price_currency), ("report", R(110), "USD"))
        self.assertEqual((converted.currency, converted.unit_value, converted.market_value), ("EUR", R(88), R(264)))

    def test_booking_on_report_day_counts_to_report_and_unknown_quantity(self):
        """Stichtagsregel: Bewegung am Reporttag zählt zu diesem Report, nicht zum nächsten."""
        fund = self.fixture.fund.instrument_id
        self.fixture._event("buy-on-day", "BUY", date(2026, 6, 30), "-110", "1")
        self.fixture._event("after", "BUY", date(2026, 7, 1), "-110", "1")
        holdings = self.store.get_depot_holdings(date(2026, 6, 30))
        row = {(item.report_id, item.instrument_id): item for item in holdings.report_history}[("rep-2", fund)]
        self.assertEqual(([item.event_id for item in row.bookings], row.booked_quantity), (["buy-fund", "buy-on-day"], R(6)))

    def test_depot_page_shows_bookings_per_deviation(self):
        from portman_v10.infrastructure.import_workflow import ImportWorkflow
        from portman_v10.web.server import create_app

        workflow = ImportWorkflow(self.store, self.fixture.root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        response = client.get(f"/accounts/{self.fixture.depot.account_id}", base_url="http://127.0.0.1:8765",
                              query_string={"as_of": "2026-06-30"})
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        table = html[html.index('class="report-deviations"'):]
        table = table[:table.index("</table>\n    <p>")]
        self.assertIn("<th class=\"amount\">Buchungen seit Vorreport</th>", table)
        self.assertEqual(table.count('<tr class="report-deviation">'), 1, "nur die Aktie weicht ab (2 + 0 ≠ 3)")
        self.assertIn("(0 Buchungen)", table)
        self.assertIn("Keine Stückbuchungen nach dem Vorreport", table)
        self.assertIn("2 Stück<br><small>2026-01-31</small>", table)
        self.assertIn(f"instrument={self.fixture.stock.instrument_id}", table)
        self.assertIn("from=2026-02-01", table)

    def test_partial_refresh_keeps_other_instrument(self):
        """Neuaufbau nur einer Reihe (wie nach einer Buchung) lässt den Wert des anderen Wertpapiers stehen."""
        fund, stock = self.fixture.fund.instrument_id, self.fixture.stock.instrument_id
        depot = self.fixture.depot.account_id
        with self.store.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._refresh_balance_index_assets(connection, {(depot, f"INSTRUMENT:{fund}", None, fund)}, revision)
        history = {(item.report_id, item.instrument_id): item for item in self.store.get_depot_holdings(date(2026, 6, 30)).report_history}
        self.assertEqual(history[("rep-2", fund)].expected_quantity, R(15))
        self.assertEqual(history[("rep-2", stock)].expected_quantity, R(2))

    def test_explicit_rebuild_repairs_derived_rows_without_touching_financial_sources(self):
        fund, depot = self.fixture.fund.instrument_id, self.fixture.depot.account_id
        connection = self.store.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            before = {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                      for table in ("events", "positions", "acquisition_lots", "tax_year_states")}
            connection.execute("UPDATE balance_index SET value_decimal='999' WHERE account_id=? AND asset_key=? AND as_of='2026-06-30'",
                               (depot, f"INSTRUMENT:{fund}"))
            connection.execute("UPDATE depot_report_reconciliations SET expected_quantity_decimal='999' WHERE report_id='rep-2' AND instrument_id=?",
                               (fund,))
            connection.execute("UPDATE balance_index SET data_revision=1 WHERE account_id=? AND asset_key=? AND as_of='2026-06-30'",
                               (depot, f"INSTRUMENT:{fund}"))
            connection.execute("UPDATE depot_report_reconciliations SET data_revision=1 WHERE report_id='rep-2' AND instrument_id=?",
                               (fund,))
            connection.commit()
        finally:
            connection.close()

        rebuilt = self.store.rebuild_derived_balances(revision)
        self.assertEqual(rebuilt.data_revision, revision)
        self.assertGreaterEqual(rebuilt.changed_index_points, 1)
        self.assertEqual(rebuilt.changed_report_rows, 1)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0], revision)
            self.assertEqual(tuple(connection.execute("SELECT value_decimal,data_revision FROM balance_index WHERE account_id=? AND asset_key=? AND as_of='2026-06-30'",
                                                      (depot, f"INSTRUMENT:{fund}")).fetchone()), ("15", revision))
            self.assertEqual(tuple(connection.execute("SELECT expected_quantity_decimal,data_revision FROM depot_report_reconciliations WHERE report_id='rep-2' AND instrument_id=?",
                                                      (fund,)).fetchone()), ("15", revision))
            after = {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in before}
            self.assertEqual(after, before)
        finally:
            connection.close()
        history = {(item.report_id, item.instrument_id): item for item in self.store.get_depot_holdings(date(2026, 6, 30)).report_history}
        self.assertEqual((history[("rep-2", fund)].expected_quantity, history[("rep-2", fund)].difference), (R(15), R(0)))

    def test_rebuild_rejects_stale_revision_without_writes(self):
        revision = self.store.get_overview(date(2026, 6, 30)).data_revision
        with self.assertRaises(ApplicationError) as raised:
            self.store.rebuild_derived_balances(revision - 1)
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)

    def test_new_reconciliation_page_lists_report_and_movements(self):
        from portman_v10.infrastructure.import_workflow import ImportWorkflow
        from portman_v10.web.server import create_app

        workflow = ImportWorkflow(self.store, self.fixture.root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        response = client.get("/neu/abgleich", base_url="http://127.0.0.1:8765",
                              query_string={"date": "2026-06-30", "depot": self.fixture.depot.account_id})
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Bestandsabgleich", html)
        self.assertIn("Abweichung", html)
        self.assertIn("2", html)
        self.assertIn("1 Vorgänge", html)
        self.assertIn("keine Ausgleichsbuchung", html)

        self.fixture._event("first-page-buy", "BUY", date(2026, 1, 20), "-1000", "10")
        first_html = client.get("/neu/abgleich", base_url="http://127.0.0.1:8765",
                                query_string={"date": "2026-01-31", "depot": self.fixture.depot.account_id}).get_data(as_text=True)
        self.assertIn('data-sort-value="Abgeglichen"', first_html)
        self.assertIn("1 Vorgänge<br>10 Stück", first_html)
        self.assertIn("2026-01-20 · Kauf · 10 Stück", first_html)
        self.assertIn('data-sort-value="Offen"', first_html)

    def test_new_reconciliation_page_loads_further_rows_page_by_page_and_filters_by_status(self):
        """20.12.2026: rund 3.400 Reportpositionen ergaben fast 3 MB HTML; je Abruf eine Seite, der Rest lädt nach."""
        from unittest.mock import patch

        from portman_v10.infrastructure.import_workflow import ImportWorkflow
        from portman_v10.web.server import create_app

        self.fixture._event("first-page-buy", "BUY", date(2026, 1, 20), "-1000", "10")
        workflow = ImportWorkflow(self.store, self.fixture.root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        query = {"date": "2026-06-30", "depot": self.fixture.depot.account_id}

        def rows(html):
            return re.findall(r'<tr class="row">\s*<td data-sort-value="(\d{4}-\d{2}-\d{2})">[^<]*</td>\s*<td data-sort-value="([^"]*)">'
                              r'[^<]*</td>\s*<td data-sort-value="([^"]*)">', html)

        everything = rows(client.get("/neu/abgleich", base_url="http://127.0.0.1:8765", query_string=query).get_data(as_text=True))
        self.assertGreaterEqual(len(everything), 2)
        with patch("portman_v10.web.server.RECONCILIATION_PAGE_SIZE", 1):
            first = client.get("/neu/abgleich", base_url="http://127.0.0.1:8765", query_string=query).get_data(as_text=True)
            self.assertEqual(rows(first), everything[:1])
            self.assertIn('id="next-page" data-more-for="reconciliation-list"', first)
            self.assertIn(f"Reportpositionen</span><strong>{len(everything)}</strong>", first, "Summen über alle Zeilen")
            collected, page = rows(first), 2
            while True:
                html = client.get("/neu/abgleich", base_url="http://127.0.0.1:8765",
                                  query_string={**query, "page": page}).get_data(as_text=True)
                collected += rows(html)
                if 'id="next-page"' not in html:
                    break
                page += 1
            self.assertEqual(collected, everything, "alle Seiten zusammen ergeben die vollständige Liste in derselben Reihenfolge")

        deviations = client.get("/neu/abgleich", base_url="http://127.0.0.1:8765",
                                query_string={**query, "status": "abweichung"}).get_data(as_text=True)
        self.assertIn('data-sort-value="Abweichung"', deviations)
        self.assertIn('data-confirm-button="Abgeleitete Depotbestände', deviations)
        self.assertNotIn("onclick=", deviations)  # die Inhaltsrichtlinie blockiert Skripte in Attributen
        self.assertNotIn('data-sort-value="Abgeglichen"', deviations)
        self.assertNotIn('data-sort-value="Offen"', deviations)

    def test_new_reconciliation_page_rebuild_is_csrf_guarded_and_revision_safe(self):
        from portman_v10.infrastructure.import_workflow import ImportWorkflow
        from portman_v10.web.server import create_app

        workflow = ImportWorkflow(self.store, self.fixture.root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        overview = client.get("/neu/abgleich", base_url="http://127.0.0.1:8765",
                              query_string={"date": "2026-06-30"})
        self.assertEqual(overview.status_code, 200)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', overview.get_data(as_text=True)).group(1)
        revision = self.store.get_overview(date(2026, 6, 30)).data_revision
        response = client.post("/neu/abgleich/neu-berechnen", base_url="http://127.0.0.1:8765",
            data={"_csrf_token": token, "expected_data_revision": str(revision), "as_of": "2026-06-30"})
        self.assertEqual(response.status_code, 303)
        self.assertIn("neu/abgleich", response.headers["Location"])
        self.assertIn("neu berechnen", client.get(response.headers["Location"], base_url="http://127.0.0.1:8765").get_data(as_text=True).lower())

        rejected = client.post("/neu/abgleich/neu-berechnen", base_url="http://127.0.0.1:8765",
            data={"expected_data_revision": str(revision), "as_of": "2026-06-30"})
        self.assertIn(rejected.status_code, (400, 403))


if __name__ == "__main__":
    unittest.main()
