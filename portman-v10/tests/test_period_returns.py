"""Reiter Rendite (Nutzerentscheidung 9. Dezember 2026): Monatsrendite nach Modified Dietz über die Depots, Teilbestand,
Verkettung zu Quartal und Jahr sowie Kursverlauf aus der Kurs-API (Monatsende, Split, Plausibilität)."""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, InstrumentInput, MarketPriceInput
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.performance_bridge import build_period_returns
from portman_v10.infrastructure.price_api import ApiClose
from portman_v10.infrastructure.price_plausibility import plausible
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore

R = RationalAmount


class PeriodReturnsTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput(
            "Giro", "cash", "checking", "Testbank", "EUR",
            identifiers=(AccountIdentifier("iban", "testbank", "DE00000000000000000099"),)), None)
        self.depot = self.store.save_account(AccountInput(
            "Depot", "position", "depot", "Testbank", identifiers=(AccountIdentifier("depot_number", "testbank", "999"),)), None)
        self.fund = self.store.save_instrument(InstrumentInput("Fonds A", "fund", isin="DE0008474511"), None)
        self.stock = self.store.save_instrument(InstrumentInput("Aktie B", "stock", isin="DE0007164600"), None)

    def _trade(self, event_id, kind, day, cash, quantity, instrument):
        self.store.save_event(PersistedEventInput(EventInput(event_id, kind, day), (
            PositionInput(f"{event_id}-cash", self.cash.account_id, day, "EUR", ExactValue(cash)),
            PositionInput(f"{event_id}-qty", self.depot.account_id, day, instrument_id=instrument.instrument_id,
                          quantity=ExactValue(quantity)))))

    def _report(self, day, *rows, report_id="r1"):
        """Vollständiger Bankreport (Zeilen: Wertpapier, Stück, Kurswert, Kurs): ohne Report oder Eröffnung ist der
        Depotbestand unbekannt (Datenregel)."""
        with self.store.transaction() as connection:
            connection.execute("INSERT OR IGNORE INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('rep',?,'r.pdf','r.pdf','2026-01-31T00:00:00+00:00')", ("b" * 64,))
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,"
                               "as_of,complete) VALUES(?,?,'rep',?,?,1)", (report_id, report_id, self.depot.account_id, day))
            for index, (instrument, quantity, value, price) in enumerate(rows):
                connection.execute(
                    "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,"
                    "evidence_ids_json,market_value_decimal,market_value_currency,price_decimal,price_currency,price_date) "
                    "VALUES(?,?,?,?,'[]',?,'EUR',?,'EUR',?)", (report_id, instrument.instrument_id, f"p{index}", quantity, value, price, day))
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._rebuild_balance_index(connection, revision)

    def _prices(self, instrument, *closes):
        return self.store.save_market_prices(tuple(
            MarketPriceInput(instrument.instrument_id, day, ExactValue(price), "EUR", "kurs-api:test", "2026-04-01T00:00:00+00:00",
                             "complete") for day, price in closes))

    def _fund_history(self, stock_quantity=None):
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        rows = [(self.fund, "10", "1050", "105")]
        if stock_quantity:
            # Aktie B: Kauf zu 100, danach nur noch der Reportkurs vom 31.01. (kein Monatsendkurs).
            self._trade("buy-b", "BUY", date(2026, 1, 20), f"-{stock_quantity * 100}", str(stock_quantity), self.stock)
            rows.append((self.stock, str(stock_quantity), str(stock_quantity * 100), "100"))
        self._report("2026-01-31", *rows)
        saved = self._prices(self.fund, (date(2026, 1, 30), "105"), (date(2026, 2, 27), "110"), (date(2026, 3, 31), "99"))
        self.assertEqual(saved, 3)
        self.assertEqual(self._prices(self.fund, (date(2026, 1, 30), "105")), 0, "unveränderter Kurs zählt nicht")

    def test_online_yahoo_values_today_and_never_uses_old_online_as_close(self):
        today = date.today()
        yesterday = today - timedelta(days=1)
        self._trade("buy-live", "BUY", yesterday - timedelta(days=2), "-1000", "10", self.fund)
        self._report(yesterday.isoformat(), (self.fund, "10", "1000", "100"))
        self.store.save_market_price(MarketPriceInput(self.fund.instrument_id, yesterday, ExactValue("999"),
                                                     "EUR", "kurs-api:yahoo-live", yesterday.isoformat()+"T14:00:00+01:00", "complete"))
        self._prices(self.fund, (yesterday, "100"))
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        class OnlineApi:
            api_url = "http://kurs-api.test/api/v1"
            def refresh_online(self, day):
                return {"DE0008474511": ApiClose(today, Decimal("1.3E+2"), "USD", "yahoo-live", "TEST",
                                                 today.isoformat()+"T15:30:00+01:00")}
            def latest_close(self, symbol, day):
                return ApiClose(yesterday, Decimal("100"), "EUR", "yahoo", "TEST")
        from unittest.mock import patch
        with patch.object(type(workflow.parser.ecb_rate_cache), "latest_reference_rate", return_value=(Decimal("1.25"), today)):
            result = workflow.fetch_api_prices(today, price_api=OnlineApi(), online=True)
        self.assertEqual((result["online"], result["online_fallback"]), (1, 0))
        holding = self.store.get_depot_holdings(today).items[0]
        self.assertEqual((holding.api_price, holding.api_market_value, holding.api_price_timestamp),
                         (R(130), R(1040), today.isoformat()+"T15:30:00+01:00"))
        historical = self.store.get_depot_holdings(yesterday).items[0]
        self.assertEqual(historical.api_price, R(100))
        self.assertEqual(historical.api_price_source, "kurs-api:yahoo")
        from portman_v10.web.server import create_app
        client = create_app(workflow, profile="test-web").test_client()
        html = client.get("/neu/bestand?date="+today.isoformat()).get_data(as_text=True)
        self.assertIn("Aktuelle Kurse abrufen", html)
        self.assertIn("15:30:00 Uhr", html)
        self.assertIn("Yahoo", html)

    def test_month_return_weights_purchase_by_day_and_chains_to_quarter_and_year(self):
        self._fund_history()
        result = build_period_returns(self.store, date(2026, 3, 31))
        months = {month.period_start: month for month in result.months}
        self.assertEqual(min(months), date(2026, 1, 1), "erster Monat = Monat des ersten Bestands")
        january = months[date(2026, 1, 1)]
        # Kauf am 15.01. über 1000: Gewicht 16/31; Erfolg 1050 − 1000 = 50 → 50 ÷ (1000 · 16/31).
        self.assertEqual((january.status, january.ratio, january.gain), ("complete", R(50 * 31, 16000), R(50)))
        self.assertEqual(months[date(2026, 2, 1)].ratio, R(1, 21), "50 ÷ 1050 ohne Bewegung")
        self.assertEqual(months[date(2026, 3, 1)].ratio, R(-1, 10), "990 − 1100 = −110 ÷ 1100")
        expected = (R(1) + R(50 * 31, 16000)) * (R(1) + R(1, 21)) * R(9, 10) - R(1)
        quarter = next(item for item in result.quarters if item.period_start == date(2026, 1, 1))
        year = next(item for item in result.years if item.period_start == date(2026, 1, 1))
        self.assertEqual((quarter.ratio, quarter.status), (expected, "complete"))
        self.assertEqual((year.ratio, year.status), (expected, "complete"))

    def test_reported_market_value_without_unit_price_counts_for_return(self):
        self._report("2026-01-31", (self.fund, "10", "1000", "100"))
        self._report("2026-02-28", (self.fund, "10", "1100", None), report_id="r2")
        connection = self.store.connect()
        try:
            connection.execute("UPDATE depot_report_positions SET price_date=NULL, price_currency=NULL WHERE report_id='r2'")
            connection.commit()
        finally:
            connection.close()
        result = build_period_returns(self.store, date(2026, 2, 28))
        february = next(month for month in result.months if month.period_start == date(2026, 2, 1))
        self.assertEqual((february.status, february.ratio), ("complete", R(1, 10)))

    def test_bounded_daily_and_monthly_returns_keep_opening_value_and_exact_start(self):
        from portman_v10.application.portfolio_analysis import cumulative_return, simple_cumulative_return
        self._fund_history()
        self._prices(self.fund, (date(2026, 1, 19), "100"), (date(2026, 2, 1), "106"),
                     (date(2026, 2, 2), "108"), (date(2026, 2, 3), "109"))
        start, end = date(2026, 2, 1), date(2026, 2, 3)
        daily = build_period_returns(self.store, end, date_from=start)
        self.assertEqual(daily.opening_value, R(1050))
        self.assertEqual([month.period_start for month in daily.months],
                         [start, date(2026, 2, 2), end])
        self.assertEqual(daily.capital[-1].invested, R(1050))
        self.assertEqual(cumulative_return(daily).ratio, R(4, 105))
        self.assertEqual(simple_cumulative_return(daily).ratio, R(4, 105))
        monthly = build_period_returns(self.store, date(2026, 3, 31), date_from=date(2026, 1, 20))
        self.assertEqual(monthly.opening_value, R(1000))
        self.assertEqual(monthly.months[0].period_start, date(2026, 1, 20))
        self.assertEqual(monthly.months[0].period_end, date(2026, 1, 31))
        self.assertEqual(len(monthly.months), 3)
        self.assertEqual(monthly.capital[-1].invested, R(1000))

    def test_performance_variants_use_monthly_gain_components_and_capital(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from portman_v10.application.contracts import CapitalMonth, PortfolioReturns
        from portman_v10.application.portfolio_analysis import cumulative_return, simple_cumulative_return
        from portman_v10.infrastructure.performance_bridge import _month_return

        start, end = date(2026, 1, 1), date(2026, 1, 31)
        builder = SimpleNamespace(categories={"earnings": {}, "fees": {}, "taxes": {}}, entries=())
        parts = {"capital_gains": R(50), "realized_capital_gains": R(20), "earnings": R(10),
                 "fees": R(3), "taxes": R(2)}
        instrument = {"start_value": R(0), "end_value": R(1050), "parts": parts, "capital": R(500), "flows": [],
                      "ok": True, "known": [True, True]}
        with patch("portman_v10.infrastructure.performance_bridge._instrument_results", return_value={"i": instrument}):
            month = _month_return(builder, None, start, end)
        self.assertEqual((month.gain, month.gain_without_income), (R(75), R(45)))
        capital = CapitalMonth(start, end, R(1050), R(1000), R(0), R(0), R(0), R(1000))
        result = PortfolioReturns("EUR", (), 1, (month,), (), (), (capital,))
        self.assertEqual(simple_cumulative_return(result).ratio, R(75, 1000))
        self.assertEqual(simple_cumulative_return(result, include_income=False).ratio, R(45, 1000))
        self.assertEqual(cumulative_return(result).ratio, R(75, 500))
        self.assertEqual(cumulative_return(result, include_income=False).ratio, R(45, 500))

    def test_position_without_current_price_gives_partial_month(self):
        # Aktie B ohne Kurs nach dem 31.01.: ab Februar nicht bewertbar; kleiner Anteil → Teilbestand über Fonds A.
        self._fund_history(stock_quantity=1)
        months = {month.period_start: month for month in build_period_returns(self.store, date(2026, 3, 31)).months}
        march = months[date(2026, 3, 1)]
        self.assertEqual((march.status, march.ratio, march.covered, march.holding_count), ("partial", R(-1, 10), 1, 2))
        self.assertEqual(march.excluded_instrument_ids, (self.stock.instrument_id,))
        self.assertEqual(march.coverage, R(1100, 1200), "B mit letztem bekanntem Wert nur für die Schwelle")
        self.assertEqual(months[date(2026, 1, 1)].status, "complete", "im Januar beide mit Kurs am Monatsende")

    def test_position_without_current_price_below_half_of_capital_is_unknown(self):
        # Großer Anteil ohne Kurs: unter der Hälfte des Kapitals bewertet → unbekannt statt eines verzerrten Werts.
        self._fund_history(stock_quantity=50)
        result = build_period_returns(self.store, date(2026, 3, 31))
        months = {month.period_start: month for month in result.months}
        self.assertEqual((months[date(2026, 3, 1)].status, months[date(2026, 3, 1)].ratio), ("unknown", None))
        year = next(item for item in result.years if item.period_start == date(2026, 1, 1))
        self.assertEqual((year.status, year.ratio), ("unknown", None), "ein unbekannter Monat macht das Jahr unbekannt")

    def test_inbound_transfer_counts_as_capital_flow_like_a_purchase(self):
        # Einlieferung am 15.01. (Kurs 100) ohne Geldbewegung: Kapital 1000 · 16/31, nicht nur der Anfangswert 0.
        self.store.save_event(PersistedEventInput(EventInput("in-a", "TRANSFER", date(2026, 1, 15)), (
            PositionInput("in-a-qty", self.depot.account_id, date(2026, 1, 15), instrument_id=self.fund.instrument_id,
                          quantity=ExactValue("10")),)))
        self._prices(self.fund, (date(2026, 1, 15), "100"), (date(2026, 1, 30), "105"))
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        january = next(month for month in build_period_returns(self.store, date(2026, 1, 31)).months
                       if month.period_start == date(2026, 1, 1))
        self.assertEqual((january.status, january.gain, january.capital), ("complete", R(50), R(16000, 31)))

    def test_capital_counts_purchase_and_sale_proceeds_and_depot_value_per_month(self):
        # Variante A (9. Dezember 2026): Verkauf mindert das investierte Kapital um den Erlös.
        self._fund_history()
        self._trade("sell-a", "SELL", date(2026, 3, 20), "220", "-2", self.fund)
        capital = {month.period_start: month for month in build_period_returns(self.store, date(2026, 3, 31)).capital}
        january, february, march = (capital[date(2026, m, 1)] for m in (1, 2, 3))
        self.assertEqual((january.buys, january.sells, january.invested, january.value_end), (R(1000), R(0), R(1000), R(1050)))
        self.assertEqual((february.buys, february.invested, february.value_end), (R(0), R(1000), R(1100)))
        self.assertEqual((march.sells, march.invested, march.value_end), (R(220), R(780), R(792)), "8 × 99")
        self.assertEqual(march.unvalued_moves, 0)

    def test_capital_counts_valued_inbound_transfer_separately(self):
        self.store.save_event(PersistedEventInput(EventInput("in-a", "TRANSFER", date(2026, 1, 15)), (
            PositionInput("in-a-qty", self.depot.account_id, date(2026, 1, 15), instrument_id=self.fund.instrument_id,
                          quantity=ExactValue("10")),)))
        self._prices(self.fund, (date(2026, 1, 15), "100"), (date(2026, 1, 30), "105"))
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        january = next(month for month in build_period_returns(self.store, date(2026, 1, 31)).capital
                       if month.period_start == date(2026, 1, 1))
        self.assertEqual((january.buys, january.transfers_in, january.invested), (R(0), R(1000), R(1000)))

    def test_booked_units_without_opening_holding_make_the_month_unknown(self):
        # 5 Stück im Dezember gebucht, erst der Report am 31.01. belegt den Bestand: Im Januar fehlt ihr Anfangswert,
        # sie würden ohne Mengenabgleich als Scheingewinn zählen.
        self._trade("buy-0", "BUY", date(2025, 12, 10), "-500", "5", self.fund)
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "15", "1575", "105"))
        self._prices(self.fund, (date(2026, 1, 30), "105"))
        january = next(month for month in build_period_returns(self.store, date(2026, 1, 31)).months
                       if month.period_start == date(2026, 1, 1))
        self.assertEqual((january.status, january.ratio), ("unknown", None))

    def _capital_action(self, event_id, kind, day, *rows):
        self.store.save_event(PersistedEventInput(EventInput(event_id, kind, day), tuple(
            PositionInput(f"{event_id}-{index}", self.depot.account_id, day, instrument_id=instrument.instrument_id,
                          quantity=ExactValue(quantity)) for index, (instrument, quantity) in enumerate(rows))))

    def test_split_adjusts_old_report_and_api_quotes_in_historical_valuation(self):
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        self._capital_action("split", "capital_split", date(2026, 2, 10), (self.fund, "-10"), (self.fund, "1000"))
        before, after = date(2026, 2, 9), date(2026, 2, 11)
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        for day in (before, after):
            holdings = workflow.get_depot_holdings(day, include_history=False, include_closed=False)
            holding = holdings.items[0]
            self.assertEqual(holding.valuation.market_value, R(1050))
            self.assertEqual(holding.valuation.price, R(105) if day == before else R(105, 100))
        bridge = workflow.get_performance_bridge(before, after)
        self.assertEqual(next(line.value for line in bridge.start_lines if line.instrument_id == self.fund.instrument_id), R(1050))
        self.assertEqual(next(line.value for line in bridge.end_lines if line.instrument_id == self.fund.instrument_id), R(1050))
        self._prices(self.fund, (date(2026, 2, 5), "110"))
        holding = workflow.get_depot_holdings(after, include_history=False, include_closed=False).items[0]
        self.assertEqual((holding.valuation.price, holding.valuation.market_value), (R(110, 100), R(1100)))

    def test_pure_split_keeps_the_month_complete_without_capital_flow(self):
        # Split 1:2 am 10.02.: 10 Stück zu 105 werden 20 Stück zu 55; reine Stückänderung, kein Kapitalfluss.
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        self._capital_action("split", "capital_split", date(2026, 2, 10), (self.fund, "-10"), (self.fund, "20"))
        self._prices(self.fund, (date(2026, 1, 30), "105"), (date(2026, 2, 27), "55"))
        february = next(month for month in build_period_returns(self.store, date(2026, 2, 28)).months
                        if month.period_start == date(2026, 2, 1))
        self.assertEqual((february.status, february.ratio, february.excluded_instrument_ids),
                         ("complete", R(1, 21), ()), "1100 − 1050 = 50 ÷ 1050")

    def test_capital_action_with_second_instrument_stays_excluded(self):
        # Abspaltung: neue Aktie B ohne Wert und Kurs – nicht wertneutral, beide Wertpapiere bleiben ausgeschlossen.
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        self._capital_action("spin", "spin_off", date(2026, 2, 10), (self.fund, "-10"), (self.fund, "10"), (self.stock, "5"))
        self._prices(self.fund, (date(2026, 1, 30), "105"), (date(2026, 2, 27), "100"))
        february = next(month for month in build_period_returns(self.store, date(2026, 2, 28)).months
                        if month.period_start == date(2026, 2, 1))
        self.assertIn(self.fund.instrument_id, february.excluded_instrument_ids)
        self.assertNotEqual(february.status, "complete")

    def _february(self, attribute="months"):
        return next(month for month in getattr(build_period_returns(self.store, date(2026, 2, 28)), attribute)
                    if month.period_start == date(2026, 2, 1))

    def test_exchange_with_both_prices_is_value_neutral(self):
        # Umtausch 10 A → 5 B am 10.02. (20.12.2026): kein Kapitalfluss; Erfolg = Endwert B − Anfangswert A.
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        self._capital_action("exchange", "capital_exchange", date(2026, 2, 10), (self.fund, "-10"), (self.stock, "5"))
        self._prices(self.fund, (date(2026, 1, 30), "105"))
        self._prices(self.stock, (date(2026, 2, 27), "220"))
        self._report("2026-03-31", (self.stock, "5", "1100", "220"), report_id="r2")  # belegt den Bestand des neuen Papiers
        february = self._february()
        self.assertEqual((february.status, february.ratio, february.excluded_instrument_ids),
                         ("complete", R(1, 21), ()), "1100 − 1050 = 50 ÷ 1050")
        capital = self._february("capital")
        self.assertEqual((capital.transfers_in, capital.transfers_out, capital.unvalued_moves), (R(0), R(0), 0))

    def test_exchange_without_price_of_new_paper_weighs_with_old_start_value(self):
        # Umtausch A → B, B ohne Endkurs: Die Gruppe bleibt ausgeschlossen, zählt aber mit dem Anfangswert von A;
        # Fonds C trägt den Monat (Anteil 2000 ÷ 3050), statt dass der Monat unbekannt wird.
        third = self.store.save_instrument(InstrumentInput("Fonds C", "fund", isin="DE0005933931"), None)
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._trade("buy-c", "BUY", date(2026, 1, 15), "-2000", "20", third)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"), (third, "20", "2000", "100"))
        self._capital_action("exchange", "capital_exchange", date(2026, 2, 10), (self.fund, "-10"), (self.stock, "5"))
        self._prices(self.fund, (date(2026, 1, 30), "105"))
        self._prices(third, (date(2026, 1, 30), "100"), (date(2026, 2, 27), "110"))
        self._report("2026-03-31", (self.stock, "5", "1100", "220"), (third, "20", "2200", "110"), report_id="r2")
        february = self._february()
        self.assertEqual((february.status, february.ratio, february.coverage), ("partial", R(1, 10), R(2000, 3050)))

    def test_stored_spin_off_kind_is_a_value_neutral_capital_action(self):
        # Die Kapitalmaßnahme speichert Abspaltungen als „capital_spin_off“ (20.12.2026: zählte als Einlieferung ohne Wert).
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        self._capital_action("spin", "capital_spin_off", date(2026, 2, 10), (self.fund, "-10"), (self.fund, "10"),
                             (self.stock, "5"))
        self._prices(self.fund, (date(2026, 1, 30), "105"), (date(2026, 2, 27), "100"))
        self._prices(self.stock, (date(2026, 2, 27), "20"))
        self._report("2026-03-31", (self.fund, "10", "1000", "100"), (self.stock, "5", "100", "20"), report_id="r2")
        capital = self._february("capital")
        self.assertEqual((capital.transfers_in, capital.unvalued_moves), (R(0), 0), "kein Zufluss, nichts ohne Wert")
        february = self._february()
        self.assertEqual((february.status, february.ratio), ("complete", R(1, 21)), "1000 + 100 − 1050 = 50 ÷ 1050")

    def test_rights_allocation_and_expiry_are_no_capital_flow(self):
        # Bezugsrechte (Nutzerentscheidung 20.12.2026): Zuteilung und Verfall ohne Zu- oder Abfluss, auch ohne Kurs.
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        self._capital_action("rights-in", "RIGHTS_ALLOCATION", date(2026, 2, 5), (self.stock, "30"))
        self._capital_action("rights-out", "RIGHTS_EXPIRY", date(2026, 2, 20), (self.stock, "-30"))
        self._prices(self.fund, (date(2026, 1, 30), "105"), (date(2026, 2, 27), "110"))
        capital = self._february("capital")
        self.assertEqual((capital.transfers_in, capital.transfers_out, capital.unvalued_moves), (R(0), R(0), 0))
        self.assertEqual(self._february().ratio, R(50, 1050))

    def test_rights_held_without_price_do_not_make_the_month_unknown(self):
        # Bezugsrechte über das Monatsende ohne Kurs: ausgeschlossen, aber ohne Gewicht – Fonds A trägt den Monat.
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        self._capital_action("rights-in", "RIGHTS_ALLOCATION", date(2026, 2, 5), (self.stock, "30"))
        self._prices(self.fund, (date(2026, 1, 30), "105"), (date(2026, 2, 27), "110"))
        february = self._february()
        self.assertEqual((february.status, february.ratio, february.excluded_instrument_ids),
                         ("partial", R(50, 1050), (self.stock.instrument_id,)))

    def test_month_end_uses_report_price_of_the_following_first_of_month(self):
        # Auszüge zum Monatsersten (Nutzerentscheidung 20.12.2026): Liegt am/vor dem Monatsende kein Kurs der letzten
        # 7 Tage, zählt der früheste Kurs bis 7 Tage danach – hier Report 01.02. (105) und 01.03. (110).
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-02-01", (self.fund, "10", "1050", "105"))
        self._report("2026-03-01", (self.fund, "10", "1100", "110"), report_id="r2")
        months = build_period_returns(self.store, date(2026, 2, 28)).months
        february = next(month for month in months if month.period_start == date(2026, 2, 1))
        self.assertEqual((february.status, february.ratio), ("complete", R(50, 1050)))

    def test_depot_value_on_the_reporting_day_equals_the_holdings_view(self):
        # Report mit gerundetem Kurswert, alter Kurs und Kurs kurz nach dem Stichtag: überall derselbe Depotwert (29.12.2026).
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1049.99", "105"))
        self._prices(self.fund, (date(2026, 2, 27), "110"), (date(2026, 3, 18), "120"))
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        for day, expected in ((date(2026, 1, 31), 1050), (date(2026, 2, 28), 1100), (date(2026, 3, 16), 1100), (date(2026, 3, 18), 1200)):
            held = sum((item.valuation.market_value for item in workflow.get_depot_holdings(day).items), R(0))
            returns = workflow.get_dashboard_returns(day)
            self.assertEqual([R(expected)] * 4, [held, returns.capital.value, returns.metrics.end_value,
                                                 workflow.get_performance_bridge(date(2026, 1, 1), day).end_lines[-1].value], day)
            self.assertEqual(returns.gain_ratio, returns.capital.gain_ratio)

    def test_price_more_than_seven_days_after_month_end_is_not_used(self):
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-02-01", (self.fund, "10", "1050", "105"))
        self._report("2026-03-09", (self.fund, "10", "1100", "110"), report_id="r2")
        february = next(month for month in build_period_returns(self.store, date(2026, 2, 28)).months
                        if month.period_start == date(2026, 2, 1))
        self.assertEqual(february.status, "unknown")

    def test_new_purchase_without_end_value_weighs_with_its_purchase(self):
        # B am 15.02. für 300 gekauft, Endwert unbekannt: ausgeschlossen mit Gewicht der Käufe statt „Anteil unbekannt“.
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        self._prices(self.fund, (date(2026, 1, 30), "105"), (date(2026, 2, 27), "110"))
        self._trade("buy-b", "BUY", date(2026, 2, 15), "-300", "3", self.stock)
        february = self._february()
        self.assertEqual((february.status, february.ratio, february.excluded_instrument_ids),
                         ("partial", R(50, 1050), (self.stock.instrument_id,)))
        self.assertLess(february.coverage, R(1))

    def test_inbound_transfer_uses_first_price_up_to_seven_days_later(self):
        # Einlieferung am 15.01. ohne Kurs davor; erste Depotbewertung am 19.01. (100) bewertet den Zufluss.
        self.store.save_event(PersistedEventInput(EventInput("in-a", "TRANSFER", date(2026, 1, 15)), (
            PositionInput("in-a-qty", self.depot.account_id, date(2026, 1, 15), instrument_id=self.fund.instrument_id,
                          quantity=ExactValue("10")),)))
        self._report("2026-01-19", (self.fund, "10", "1000", "100"))
        self._prices(self.fund, (date(2026, 1, 30), "105"))
        january = next(month for month in build_period_returns(self.store, date(2026, 1, 31)).capital
                       if month.period_start == date(2026, 1, 1))
        self.assertEqual((january.transfers_in, january.unvalued_moves), (R(1000), 0))

    def test_depot_selection_rejects_cash_account(self):
        from portman_v10.application.contracts import ApplicationError
        with self.assertRaises(ApplicationError):
            build_period_returns(self.store, date(2026, 3, 31), (self.cash.account_id,))


class FundCostsTest(unittest.TestCase):
    """Reiter Gebühren (Nutzerauftrag 9. Dezember 2026): Durchschnittsposition × TER, Kursgewinn über 12 Monate."""

    setUp = PeriodReturnsTest.setUp
    _trade = PeriodReturnsTest._trade
    _report = PeriodReturnsTest._report
    _prices = PeriodReturnsTest._prices

    def test_average_position_times_ter_gain_and_stock_excluded(self):
        from portman_v10.infrastructure.performance_bridge import build_fund_costs
        self.store.set_instrument_ter(self.fund.instrument_id, ExactValue("0.5"), self.fund.revision)
        self._trade("buy-a", "BUY", date(2025, 1, 15), "-1000", "10", self.fund)
        self._trade("buy-b", "BUY", date(2025, 1, 15), "-100", "1", self.stock)
        self._report("2025-01-31", (self.fund, "10", "1000", "100"), (self.stock, "1", "100", "100"))
        self._prices(self.fund, (date(2025, 3, 31), "100"), (date(2026, 3, 31), "110"))
        costs = build_fund_costs(self.store, date(2026, 3, 31))
        self.assertEqual(costs.date_from, date(2025, 3, 31), "Monatsende ein Jahr vor dem Stichtag")
        (line,) = costs.lines  # Aktie B ist kein Fonds und ohne TER: nicht in der Gebührenanalyse
        # Elf Monate zu 1000, der letzte Abschnitt (28.02.–31.03., 31 Tage) im Mittel 1050.
        average = R(1000) + R(50) * R(31, 365)
        self.assertEqual((line.current_value, line.average_value), (R(1100), average))
        self.assertEqual(line.cost, average * R(5, 1000))
        self.assertEqual((line.gain, line.gain_ratio, line.earnings), (R(100), R(1, 10), R(0)))
        self.assertEqual((costs.total_cost, costs.cost_ratio, costs.ter_missing_instrument_ids), (line.cost, R(5, 1000), ()))

    def test_sold_fund_only_with_switch_and_missing_ter_is_named(self):
        from portman_v10.infrastructure.performance_bridge import build_fund_costs
        self._trade("buy-a", "BUY", date(2025, 1, 15), "-1000", "10", self.fund)
        self._report("2025-01-31", (self.fund, "10", "1000", "100"))
        self._prices(self.fund, (date(2025, 3, 31), "100"), (date(2025, 9, 30), "100"))
        self._trade("sell-a", "SELL", date(2025, 9, 30), "1000", "-10", self.fund)
        self.assertEqual(build_fund_costs(self.store, date(2026, 3, 31)).lines, ())
        costs = build_fund_costs(self.store, date(2026, 3, 31), include_sold=True)
        (line,) = costs.lines
        self.assertTrue(line.sold)
        self.assertEqual((line.ter_percent, line.cost, line.current_value), (None, None, R(0)))
        self.assertEqual(costs.ter_missing_instrument_ids, (self.fund.instrument_id,))
        self.assertEqual(costs.cost_ratio, None)


class FakeHistoryApi:
    api_url = "http://kurs-api.test/api/v1"
    unreachable = False

    def __init__(self, closes):
        self.closes = closes

    def latest_close(self, symbol, as_of):
        return None

    def crypto_symbol(self, name):
        return None

    def history(self, symbol, date_from, date_to):
        return tuple(close for close in self.closes.get(symbol, ()) if date_from <= close.day <= date_to)


def close(day, price):
    return ApiClose(day, Decimal(price), "EUR", "test", "TEST")


class PriceHistoryFetchTest(unittest.TestCase):
    setUp = PeriodReturnsTest.setUp
    _trade = PeriodReturnsTest._trade
    _report = PeriodReturnsTest._report

    def test_history_saves_month_end_and_last_two_closes_and_undoes_booked_split(self):
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        # Split 1:2 am 02.03.: API-Kurse davor sind splitbereinigt und werden auf die damaligen Stücke zurückgerechnet.
        self.store.save_event(PersistedEventInput(EventInput("split", "capital_split", date(2026, 3, 2)), (
            PositionInput("split-out", self.depot.account_id, date(2026, 3, 2), instrument_id=self.fund.instrument_id,
                          quantity=ExactValue("-10")),
            PositionInput("split-in", self.depot.account_id, date(2026, 3, 2), instrument_id=self.fund.instrument_id,
                          quantity=ExactValue("20")))))
        api = FakeHistoryApi({"DE0008474511": (
            close(date(2026, 1, 29), "50"), close(date(2026, 1, 30), "52.5"), close(date(2026, 2, 27), "55"),
            close(date(2026, 3, 30), "49"), close(date(2026, 3, 31), "49.5"))})
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        result = workflow.fetch_api_prices(date(2026, 3, 31), price_api=api)
        self.assertEqual((result["history"], result["split_unknown"], result["implausible"], result["unreachable"]),
                         (4, 0, 0, False))
        with self.store.transaction() as connection:
            saved = connection.execute("SELECT as_of,price_decimal FROM market_prices WHERE instrument_id=? ORDER BY as_of",
                                       (self.fund.instrument_id,)).fetchall()
        self.assertEqual([(row[0], row[1]) for row in saved],
                         [("2026-01-30", "105"), ("2026-02-27", "110"), ("2026-03-30", "49"), ("2026-03-31", "49.5")],
                         "Monatsende je Monat, vor dem Split ×2, dazu der vorletzte Schlusskurs")
        holding = self.store.get_depot_holdings(date(2026, 3, 31), (self.depot.account_id,)).items[0]
        self.assertEqual(holding.api_day_change_ratio, R(495, 490) - R(1), "Tagesveränderung letzter ÷ vorletzter − 1")
        self.assertEqual((holding.api_day_gain, holding.api_day_previous_value), (R(10), R(980)), "20 Stück × 0,50 € zum Vortag")
        later = self.store.get_depot_holdings(date(2026, 4, 8), (self.depot.account_id,)).items[0]
        self.assertIsNone(later.api_day_gain, "Kurs älter als 7 Tage: kein Gewinn zum Vortag")

    def test_day_gain_converts_each_price_with_its_own_rate(self):
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        with self.store.transaction() as connection:
            for day, price, rate in (("2026-03-30", "100", "1.25"), ("2026-03-31", "110", "1.1")):
                connection.execute("INSERT INTO market_prices VALUES(?,?,?,?,'USD','kurs-api:yahoo','2026-04-01T00:00:00+00:00','complete',1)",
                                   ("p" + day, self.fund.instrument_id, day, price))
                connection.execute("INSERT INTO exchange_rates VALUES(?,'EUR','USD',?,?,'ezb','2026-04-01T00:00:00+00:00','complete',1)",
                                   ("r" + day, day, rate))
        holding = self.store.get_depot_holdings(date(2026, 3, 31), (self.depot.account_id,)).items[0]
        self.assertEqual((holding.api_day_previous_value, holding.api_day_gain), (R(800), R(200)), "Kurs und Währung zusammen")

    def test_history_saves_ecb_rate_with_trailing_zero_canonically(self):
        # EZB-Reihe liefert 1.0850 (Nullen am Ende); gespeichert wird kanonisch 1.085 statt eines Vertragsfehlers.
        from unittest.mock import patch
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        api = FakeHistoryApi({"DE0008474511": (ApiClose(date(2026, 1, 30), Decimal("110"), "USD", "test", "TEST"),)})
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        with patch.object(type(workflow.parser.ecb_rate_cache), "reference_rate_series",
                          return_value={date(2026, 1, 30): Decimal("1.0850")}):
            result = workflow.fetch_api_prices(date(2026, 2, 28), price_api=api)
        self.assertEqual((result["history"], result["history_rates"]), (1, 1))
        with self.store.transaction() as connection:
            rate = connection.execute("SELECT rate_decimal FROM exchange_rates WHERE quote_currency='USD'").fetchone()
        self.assertEqual(rate[0], "1.085")

    def test_fetch_saves_reference_rate_for_foreign_report_price_day(self):
        from unittest.mock import patch
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-31", (self.fund, "10", "1050", "105"))
        with self.store.transaction() as connection:
            connection.execute("UPDATE depot_report_positions SET price_currency='USD'")
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        with patch.object(type(workflow.parser.ecb_rate_cache), "reference_rate_series",
                          return_value={date(2026, 1, 30): Decimal("1.25")}) as series:
            result = workflow.fetch_api_prices(date(2026, 2, 28), price_api=FakeHistoryApi({}))
        self.assertEqual(result["report_rates"], 1)
        self.assertEqual(series.call_args.args, ("USD", date(2026, 1, 24), date(2026, 1, 31)))
        valuation = self.store.get_depot_holdings(date(2026, 2, 28), (self.depot.account_id,)).items[0].valuation
        self.assertEqual((valuation.currency, valuation.unit_value), ("EUR", R(84)))

    def test_history_discards_close_far_from_report_price_and_stops_when_api_unreachable(self):
        self._trade("buy-a", "BUY", date(2026, 1, 15), "-1000", "10", self.fund)
        self._report("2026-01-30", (self.fund, "10", "1050", "105"))
        api = FakeHistoryApi({"DE0008474511": (close(date(2026, 1, 30), "220"), close(date(2026, 2, 27), "110"))})
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        result = workflow.fetch_api_prices(date(2026, 2, 28), price_api=api)
        self.assertEqual((result["history"], result["implausible"]), (1, 1), "Faktor 2 zum Reportkurs: verworfen")
        self.assertEqual(self._stored(), ["110"])
        down = FakeHistoryApi({})
        down.unreachable = True
        self.assertTrue(workflow.fetch_api_prices(date(2026, 2, 28), price_api=down)["unreachable"])

    def _stored(self):
        with self.store.transaction() as connection:
            return [row[0] for row in connection.execute("SELECT price_decimal FROM market_prices ORDER BY as_of,source")]

    def test_latest_and_live_price_of_a_wrong_security_are_not_saved(self):
        """V10-403: Die Kurs-API ordnet die ISIN dem falschen Papier zu; Report 105, geliefert werden rund 0,40."""
        today = date.today()
        self._trade("buy-a", "BUY", today - timedelta(days=60), "-1000", "10", self.fund)
        self._report((today - timedelta(days=30)).isoformat(), (self.fund, "10", "1050", "105"))

        class Api(FakeHistoryApi):
            def latest_close(self, symbol, day):
                return close(day - timedelta(days=1), self.price)

            def refresh_online(self, day):
                return {"DE0008474511": ApiClose(day, Decimal(self.live), "EUR", "yahoo-live", "TEST", day.isoformat() + "T15:30:00+01:00")}
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        api = Api({})
        api.price = api.live = "0.4"
        result = workflow.fetch_api_prices(today, price_api=api)
        self.assertEqual((result["saved"], result["implausible"], self._stored()), (0, 1, []))
        result = workflow.fetch_api_prices(today, price_api=api, online=True)
        self.assertEqual((result["saved"], result["online"], result["implausible"], self._stored()), (0, 0, 1, []))
        api.price = "60"   # starker, aber möglicher Kursrückgang; nur der Onlinekurs ist falsch
        result = workflow.fetch_api_prices(today, price_api=api, online=True)
        self.assertEqual((result["saved"], result["online_fallback"], result["implausible"], self._stored()), (1, 1, 1, ["60"]))

    def test_plausibility_uses_nearest_report_currency_and_booked_splits(self):
        day, reports = date(2026, 6, 30), ((date(2026, 5, 31), Decimal(1000), "EUR"), (date(2026, 1, 31), Decimal(5), "EUR"))
        for price, expected in (("100", True), ("99", False), ("10000", True), ("10001", False)):
            self.assertIs(plausible(Decimal(price), "EUR", day, reports), expected, price)
        self.assertTrue(plausible(Decimal(5), "USD", day, reports), "andere Währung: kein Vergleich")
        self.assertTrue(plausible(Decimal(5), "EUR", date(2028, 6, 30), reports), "Report zu alt: kein Vergleich")
        split = ((date(2026, 6, 10), Decimal(20)),)
        self.assertTrue(plausible(Decimal(50), "EUR", day, reports, split))
        self.assertFalse(plausible(Decimal(1000), "EUR", day, reports, split))
        self.assertTrue(plausible(Decimal(1), "EUR", day, reports, ((date(2026, 6, 10), None),)))


if __name__ == "__main__":
    unittest.main()
