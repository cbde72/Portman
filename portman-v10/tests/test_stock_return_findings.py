"""V10-473: je Befund der unabhängigen Prüfung „Bestand und Rendite“ (30.12.2026) mindestens ein Test."""
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from portman_v10.application.contracts import (
    ApplicationError, ErrorCode, AccountInput, CapitalActionInput, ExchangeRateInput, InstrumentInput, MarketPriceInput, OpeningBalanceInput,
    SecurityDeliveryInput)
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.domain.values import ExactValue, canonical_decimal
from portman_v10.infrastructure import performance_bridge as bridge_module
from portman_v10.infrastructure.performance_bridge import build_performance_bridge, build_period_returns
from portman_v10.infrastructure.realized_gains import get_realized_gains
from portman_v10.infrastructure.security_deliveries import record_security_delivery
from portman_v10.infrastructure.sqlite_store import AcquisitionLotInput, ComponentInput, EventInput, PersistedEventInput, PositionInput, SQLiteStore


class StockReturnFindingsTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SQLiteStore(Path(self.temp.name) / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput("Giro", "cash", "settlement", "Testbank", "EUR"), None).account_id
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Testbank"), None).account_id
        self.a = self.store.save_instrument(InstrumentInput("Fonds A", "fund", isin="DE0008474511"), None).instrument_id
        self.b = self.store.save_instrument(InstrumentInput("Aktie B", "stock", isin="DE0007164600"), None).instrument_id
        self.reports = 0

    def _revision(self):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT data_revision FROM app_state").fetchone()[0]
        finally:
            connection.close()

    def _report(self, day, *rows, feed=False):
        self.reports += 1
        report = f"r{self.reports}"
        with self.store.transaction() as connection:
            connection.execute("INSERT OR IGNORE INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('rep',?,'r.pdf','r.pdf','2026-01-31T00:00:00+00:00')", ("b" * 64,))
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                               "VALUES(?,?,'rep',?,?,1)", (report, report, self.depot, day.isoformat()))
            for index, (instrument, quantity, price) in enumerate(rows):
                connection.execute(
                    "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,evidence_ids_json,"
                    "market_value_decimal,market_value_currency,price_decimal,price_currency,price_date) "
                    "VALUES(?,?,?,?,'[]',?,'EUR',?,'EUR',?)",
                    (report, instrument, f"p{index}", quantity, str(int(quantity) * int(price)), price, day.isoformat()))
            revision = self.store._bump_metadata_revision(connection, refresh_index_revision=False)
            if feed:
                connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id) VALUES(?,'depot_report',?)", (revision, report))
            SQLiteStore._rebuild_balance_index(connection, revision)

    def _empty_report(self):
        self._report(date(2024, 12, 31), (self.a, "0", "20"), (self.b, "0", "20"))

    def _lot(self, key, day, quantity, cost, acquired_on=None):
        record_security_delivery(self.store, SecurityDeliveryInput(
            key, "inbound", self.depot, self.a, ExactValue(quantity), day, self._revision(), acquired_on=acquired_on or day,
            acquisition_cost=ExactValue(cost), cost_currency="EUR"))

    def _trade(self, key, kind, day, cash, quantity, instrument=None):
        instrument = instrument or self.a
        self.store.save_event(PersistedEventInput(
            EventInput(key, kind, day),
            (PositionInput(f"{key}-c", self.cash, day, "EUR", ExactValue(cash)),
             PositionInput(f"{key}-q", self.depot, day, instrument_id=instrument, quantity=ExactValue(quantity))),
            (ComponentInput(f"{key}-t", "tax", ExactValue("0"), "EUR", None),),
            lots=(AcquisitionLotInput(f"{key}-lot", self.depot, instrument, ExactValue(quantity), day,
                                      ExactValue(cash.lstrip("-")), "EUR", f"{key}-q"),) if kind == "BUY" else ()))
        if kind == "SELL":
            with self.store.transaction() as connection:
                self.store._allocate_sale_lots(connection, key, f"{key}-q", self.depot, instrument, quantity, cash, "EUR")

    def _opening(self, key, day, quantity, cost, acquired_on):
        self.store.record_opening(OpeningBalanceInput(
            key, self.depot, day, quantity=ExactValue(quantity), instrument_id=self.a, acquired_on=acquired_on,
            acquisition_cost=ExactValue(cost), cost_currency="EUR"))

    def _action(self, key, kind, day, source, target, given, received, fractions=()):
        self.store.apply_capital_action(CapitalActionInput(
            key, kind, day, self.depot, source, self.depot, target, ExactValue(given), ExactValue(received), "Test",
            self._revision(), tuple(fractions)))

    def _prices(self, instrument, *rows, currency="EUR"):
        self.store.save_market_prices(tuple(
            MarketPriceInput(instrument, day, ExactValue(price), currency, "kurs-api:test", "2026-04-01T00:00:00+00:00", "complete")
            for day, price in rows))

    def _index(self, instrument, day):
        connection = self.store.connect()
        try:
            row = connection.execute(
                "SELECT value_decimal,completeness FROM balance_index WHERE account_id=? AND instrument_id=? AND as_of<=? "
                "ORDER BY as_of DESC LIMIT 1", (self.depot, instrument, day.isoformat())).fetchone()
            return tuple(row)
        finally:
            connection.close()

    def _cost(self, day, instrument=None):
        connection = self.store.connect()
        try:
            return self.store._fifo_cost_basis(connection, self.depot, instrument or self.a, day)[0]
        finally:
            connection.close()

    def _bridge(self, start, end):
        result = build_performance_bridge(self.store, start, end, (self.depot,))
        self.assertEqual(result.difference, R(0))
        return {item.category: item.amount for item in result.categories}, {note.code for note in result.notes}

    def _months(self, end):
        return [(item.status, item.ratio) for item in build_period_returns(self.store, end, (self.depot,)).months]

    # --- Bestand und Kaufposten -------------------------------------------------------------------------------------
    def test_opening_before_a_booked_sale_is_refused(self):
        self._empty_report()
        self._lot("l", date(2025, 4, 1), "20", "6000")
        self._trade("s", "SELL", date(2025, 8, 1), "7000", "-20")
        with self.assertRaises(ApplicationError) as error:
            self._opening("o", date(2025, 2, 1), "20", "1600", date(2023, 5, 1))
        self.assertEqual(error.exception.code, ErrorCode.DEPENDENCY_CONFLICT)
        self.assertEqual(get_realized_gains(self.store).items[0].cost, R(6000))

    def test_opening_replacing_sold_lots_is_refused_but_allowed_after_the_sale(self):
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "20", "400")
        self._trade("s", "SELL", date(2025, 8, 1), "500", "-10")
        with self.assertRaises(ApplicationError):
            self._opening("o", date(2025, 3, 1), "20", "1600", date(2025, 3, 1))
        self._opening("o2", date(2025, 9, 1), "10", "300", date(2025, 9, 1))
        self.assertEqual(self._index(self.a, date(2025, 9, 1)), ("10", "complete"))

    def test_split_and_merger_count_movements_of_the_day_and_earlier_imports(self):
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "40", "800")
        self._trade("s", "SELL", date(2025, 3, 3), "200", "-10")
        self._action("sp", "split", date(2025, 3, 3), self.a, self.a, "30", "60")
        self.assertEqual(self._index(self.a, date(2025, 3, 3)), ("60", "complete"))
        self._action("m", "merger", date(2025, 4, 3), self.a, self.b, "60", "20")
        self._trade("late", "BUY", date(2025, 2, 3), "-100", "5", self.b)
        self.assertEqual(self._index(self.a, date(2025, 4, 3)), ("0", "complete"))
        self.assertEqual(self._index(self.b, date(2025, 4, 3)), ("25", "complete"), "nachträglich importierter Kauf zählt mit")

    def test_spin_off_keeps_stock_and_earlier_cost(self):
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "40", "800")
        self._action("sp", "spin_off", date(2025, 2, 10), self.a, self.b, "40", "4", (("delivery-l:lot:0", "0.25"),))
        self.assertEqual(self._index(self.a, date(2025, 2, 10)), ("40", "complete"))
        self.assertEqual(self._cost(date(2025, 1, 31)), R(800), "vor der Abspaltung gilt der volle Einstand")
        self.assertEqual((self._cost(date(2025, 2, 28)), self._cost(date(2025, 2, 28), self.b)), (R(600), R(200)))

    def test_spin_off_after_partial_sale_is_bookable_and_keeps_the_sale(self):
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "40", "800")
        self._trade("s", "SELL", date(2025, 2, 3), "300", "-10")
        self._action("sp", "spin_off", date(2025, 3, 3), self.a, self.b, "30", "3", (("delivery-l:lot:0", "0.25"),))
        self.assertEqual(self._index(self.a, date(2025, 3, 3)), ("30", "complete"))
        self.assertEqual((self._cost(date(2025, 3, 31)), self._cost(date(2025, 3, 31), self.b)), (R(450), R(150)))
        self.assertEqual(self._cost(date(2025, 2, 28)), R(600))
        self.assertEqual(get_realized_gains(self.store).items[0].cost, R(200), "verkaufte Stücke behalten ihren Einstand")
        self._trade("s2", "SELL", date(2025, 4, 3), "600", "-30")
        self.assertEqual({item.event_id: item.cost for item in get_realized_gains(self.store).items}, {"s": R(200), "s2": R(450)})

    def test_cost_does_not_depend_on_the_import_order_of_sales(self):
        self._empty_report()
        self._lot("l1", date(2025, 1, 10), "10", "100")
        self._lot("l2", date(2025, 2, 10), "10", "200")
        self._trade("april", "SELL", date(2025, 4, 1), "100", "-5")
        self._trade("march", "SELL", date(2025, 3, 1), "200", "-10")
        self.assertEqual(self._cost(date(2025, 2, 28)), R(300))
        self.assertEqual(self._cost(date(2025, 3, 31)), R(200), "im März ist nur die zweite Tranche übrig")
        self.assertEqual(self._cost(date(2025, 4, 30)), R(100))

    def test_position_missing_in_a_newer_complete_report_ends_that_day(self):
        self._report(date(2025, 1, 31), (self.a, "7", "20"), (self.b, "5", "10"))
        self._report(date(2025, 2, 28), (self.b, "5", "10"))
        self.assertEqual(self._index(self.a, date(2025, 2, 27)), ("7", "complete"))
        self.assertEqual(self._index(self.a, date(2025, 2, 28)), ("0", "complete"))
        self.assertEqual(self._index(self.b, date(2025, 2, 28)), ("5", "complete"))
        self.assertEqual({item.instrument_id for item in self.store.get_depot_holdings(date(2025, 3, 1)).items
                          if item.current_quantity != R(0)}, {self.b})
        self._trade("again", "BUY", date(2025, 3, 5), "-60", "3")
        self.assertEqual(self._index(self.a, date(2025, 3, 5)), ("3", "complete"))

    def test_exchange_already_shown_by_an_earlier_report_counts_once(self):
        # Der Report vom 28.02. nennt schon B statt A; gebucht wird der Umtausch erst am 03.03.
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "40", "800")
        self._report(date(2025, 1, 31), (self.a, "40", "20"))
        self._prices(self.a, (date(2025, 2, 27), "20"))
        self._prices(self.b, (date(2025, 3, 31), "40"))
        self._action("m", "merger", date(2025, 3, 3), self.a, self.b, "40", "20")
        self._report(date(2025, 2, 28), (self.b, "20", "40"))
        for day in (date(2025, 2, 28), date(2025, 3, 3), date(2025, 3, 31)):
            self.assertEqual((self._index(self.a, day), self._index(self.b, day)), (("0", "complete"), ("20", "complete")), day)
        amounts, notes = self._bridge(date(2025, 1, 31), date(2025, 3, 31))
        self.assertEqual((amounts["neutral_transfers"], amounts["capital_gains"]), (R(0), R(0)))
        self.assertNotIn("report_difference", notes)

    # V10-505: Zu- und Abfluss zählen an dem Tag, an dem der Report den neuen Bestand ausweist
    def _shown_exchange(self):
        self._empty_report()
        self._trade("k", "BUY", date(2025, 1, 10), "-800", "40")
        self._report(date(2025, 1, 31), (self.a, "40", "20"))
        self._prices(self.b, (date(2025, 3, 31), "44"), (date(2025, 4, 30), "44"))
        self._report(date(2025, 2, 28), (self.b, "20", "42"))
        self._action("m", "merger", date(2025, 3, 3), self.a, self.b, "40", "20")

    def test_months_between_an_early_report_and_the_exchange_have_a_return(self):
        self._shown_exchange()
        self.assertEqual(self._months(date(2025, 4, 30))[1:], [("complete", R(1, 20)), ("complete", R(1, 21)), ("complete", R(0))])

    def test_months_between_an_early_report_and_the_sale_have_a_return(self):
        self._empty_report()
        self._trade("k", "BUY", date(2025, 1, 10), "-800", "40")
        self._trade("n", "BUY", date(2025, 1, 10), "-200", "10", self.b)
        self._report(date(2025, 1, 31), (self.a, "40", "20"), (self.b, "10", "20"))
        self._prices(self.b, (date(2025, 2, 28), "20"), (date(2025, 3, 31), "22"))
        self._report(date(2025, 2, 28), (self.b, "10", "20"))
        self._trade("s", "SELL", date(2025, 3, 3), "900", "-40")
        self.assertEqual(self._months(date(2025, 3, 31))[1:], [("complete", R(1, 10)), ("complete", R(1, 10))])
        for start, end, gains in ((date(2025, 1, 31), date(2025, 2, 28), 100), (date(2025, 2, 28), date(2025, 3, 31), 20),
                                  (date(2025, 1, 31), date(2025, 3, 31), 120)):
            amounts, _notes = self._bridge(start, end)
            self.assertEqual(amounts["capital_gains"] + amounts["realized_capital_gains"], R(gains), (start, end))

    def test_taxes_of_a_sale_shown_earlier_stay_on_the_payment_day(self):
        self.store.record_opening(OpeningBalanceInput("cash", self.cash, date(2024, 12, 31), "EUR", ExactValue("1000")))
        self._empty_report()
        self._trade("k", "BUY", date(2025, 1, 10), "-800", "40")
        self._report(date(2025, 1, 31), (self.a, "40", "20"))
        self._report(date(2025, 2, 28), (self.b, "0", "20"))
        self._trade("s", "SELL", date(2025, 3, 3), "880", "-40")
        with self.store.transaction() as connection:
            connection.execute("UPDATE event_components SET amount_decimal='20' WHERE component_id='s-t'")
            self.store._bump_metadata_revision(connection)
        for everything in ((), (self.depot,), (self.cash,), (self.cash, self.depot)):
            for start, end, taxes in ((date(2025, 1, 31), date(2025, 2, 28), 0), (date(2025, 2, 28), date(2025, 3, 31), 20),
                                      (date(2025, 1, 31), date(2025, 3, 31), 20)):
                result = build_performance_bridge(self.store, start, end, everything)
                self.assertEqual(result.difference, R(0), (everything, start, end))
                if everything != (self.cash,):
                    amounts = {item.category: item.amount for item in result.categories}
                    self.assertEqual(amounts["taxes"], R(taxes), (everything, start, end))

    def test_exchange_whose_sides_are_shown_in_different_months_stays_unknown(self):
        self._empty_report()
        self._trade("k", "BUY", date(2025, 1, 10), "-800", "40")
        self._report(date(2025, 1, 31), (self.a, "40", "20"))
        self._report(date(2025, 2, 28), (self.b, "0", "20"))
        self._action("m", "merger", date(2025, 3, 3), self.a, self.b, "40", "20")
        self._prices(self.b, (date(2025, 3, 31), "44"), (date(2025, 4, 30), "44"))
        self.assertEqual([status for status, _ratio in self._months(date(2025, 4, 30))], ["complete", "unknown", "unknown", "complete"])

    # V10-506
    def _partial(self, left="10"):
        self._empty_report()
        self._trade("k", "BUY", date(2025, 1, 10), "-800", "40")
        self._report(date(2025, 1, 31), (self.a, "40", "20"))
        self._report(date(2025, 2, 28), *([(self.a, left, "20")] if left else [(self.b, "0", "20")]))
        self._prices(self.a, (date(2025, 3, 31), "20"), (date(2025, 4, 30), "20"))

    def test_partial_sale_shown_earlier_counts_once(self):
        self._partial()
        self._trade("s", "SELL", date(2025, 3, 3), "600", "-30")
        self.assertEqual(self._index(self.a, date(2025, 3, 31)), ("10", "complete"))
        self.assertEqual(self._months(date(2025, 3, 31))[1:], [("complete", R(0))] * 2)
        self.assertEqual(self._bridge(date(2025, 1, 31), date(2025, 3, 31))[0]["neutral_transfers"], R(-600))

    def test_two_partial_sales_shown_together_count_once(self):
        self._partial()
        self._trade("s1", "SELL", date(2025, 3, 3), "200", "-10")
        self._trade("s2", "SELL", date(2025, 3, 4), "400", "-20")
        self.assertEqual(self._index(self.a, date(2025, 3, 31)), ("10", "complete"))

    def test_equal_sale_after_a_missing_one_counts_when_the_next_report_shows_it(self):
        self._partial("35")
        self._trade("s", "SELL", date(2025, 3, 3), "100", "-5")
        self.assertEqual(self._index(self.a, date(2025, 3, 3)), ("35", "complete"), "ohne weiteren Report: der Report nennt ihn schon")
        self._months(date(2025, 4, 30))
        self._report(date(2025, 3, 31), (self.a, "30", "20"), feed=True)
        self.assertEqual(self._index(self.a, date(2025, 3, 3)), ("30", "complete"), "der nächste Report zeigt einen zweiten Verkauf")
        kept = self._months(date(2025, 4, 30))
        bridge_module._MONTH_CACHE.clear()
        self.assertEqual(kept, self._months(date(2025, 4, 30)))

    def test_sale_long_after_a_gap_counts_for_itself(self):
        self._partial("35")
        self._trade("s", "SELL", date(2025, 4, 3), "100", "-5")
        self.assertEqual(self._index(self.a, date(2025, 4, 30)), ("30", "complete"))

    def test_purchase_between_the_report_and_the_booked_sale_stays(self):
        self._partial("")
        self._trade("n", "BUY", date(2025, 3, 2), "-200", "10")
        self._trade("s", "SELL", date(2025, 3, 4), "800", "-40")
        self.assertEqual(self._index(self.a, date(2025, 3, 31)), ("10", "complete"))
        self.assertEqual(self._months(date(2025, 3, 31))[1:], [("complete", R(0))] * 2)

    def test_later_exchange_rate_renews_the_month_of_the_early_report(self):
        usd = self.store.save_account(AccountInput("USD", "cash", "settlement", "Testbank", "USD"), None).account_id
        self._partial("")
        rate = lambda day, value: self.store.save_exchange_rate(
            ExchangeRateInput("EUR", "USD", day, ExactValue(value), "ezb", "2026-01-01T00:00:00+00:00"))
        rate(date(2025, 2, 25), "1.25")
        day = date(2025, 3, 20)
        self.store.save_event(PersistedEventInput(
            EventInput("s", "SELL", day),
            (PositionInput("s-c", usd, day, "USD", ExactValue("1000")),
             PositionInput("s-q", self.depot, day, instrument_id=self.a, quantity=ExactValue("-40"))),
            (ComponentInput("s-t", "tax", ExactValue("0"), "USD", None),)))
        before = self._months(date(2025, 3, 31))
        rate(day, "1")
        kept = self._months(date(2025, 3, 31))
        bridge_module._MONTH_CACHE.clear()
        self.assertEqual(kept, self._months(date(2025, 3, 31)))
        self.assertNotEqual(kept[1], before[1])

    def test_early_report_imported_later_renews_the_months(self):
        self._empty_report()
        self._trade("k", "BUY", date(2025, 1, 10), "-800", "40")
        self._report(date(2025, 1, 31), (self.a, "40", "20"))
        self._prices(self.b, (date(2025, 3, 31), "44"))
        self._action("m", "merger", date(2025, 3, 3), self.a, self.b, "40", "20")
        self._months(date(2025, 3, 31))
        self._report(date(2025, 2, 28), (self.b, "20", "42"), feed=True)
        kept = self._months(date(2025, 3, 31))
        for cache in (bridge_module._MONTH_CACHE, bridge_module._CACHE, bridge_module._SHARED, bridge_module._HOLDINGS_CACHE):
            cache.clear()
        self.assertEqual(kept, self._months(date(2025, 3, 31)))
        self.assertEqual(kept[1:], [("complete", R(1, 20)), ("complete", R(1, 21))])

    def test_sale_after_a_report_without_the_position_does_not_go_below_zero(self):
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "40", "800")
        self._report(date(2025, 1, 31), (self.a, "40", "20"))
        self._report(date(2025, 2, 28), (self.b, "0", "20"))
        self._trade("s", "SELL", date(2025, 3, 3), "800", "-40")
        self.assertEqual(self._index(self.a, date(2025, 3, 3)), ("0", "complete"))

    # --- Brücke und Rendite -----------------------------------------------------------------------------------------
    def test_purchase_shortly_before_month_end_keeps_a_sensible_return(self):
        self._empty_report()
        self._trade("k", "BUY", date(2025, 1, 27), "-2000", "100")
        self._prices(self.a, (date(2025, 1, 31), "15"), (date(2025, 2, 28), "15"))
        self.assertEqual(self._months(date(2025, 2, 28)), [("complete", R(-1, 4)), ("complete", R(0))])

    def test_purchase_on_the_last_day_does_not_break_the_year(self):
        self._empty_report()
        self._trade("k", "BUY", date(2025, 1, 31), "-2000", "100")
        self._prices(self.a, (date(2025, 1, 31), "20"), (date(2025, 2, 28), "21"))
        result = build_period_returns(self.store, date(2025, 2, 28), (self.depot,))
        self.assertEqual([(year.status, year.ratio) for year in result.years], [("complete", R(1, 20))])

    def test_months_before_a_first_report_are_recalculated_after_its_import(self):
        self._prices(self.a, *((date(2025, month, 28), str(20 + month)) for month in range(1, 7)))
        self._trade("k", "BUY", date(2025, 1, 10), "-1000", "50")
        self._months(date(2025, 6, 28))
        self._report(date(2025, 6, 12), (self.a, "50", "25"), feed=True)
        kept = self._months(date(2025, 6, 28))
        for cache in (bridge_module._MONTH_CACHE, bridge_module._CACHE, bridge_module._SHARED, bridge_module._HOLDINGS_CACHE):
            cache.clear()
        self.assertEqual(kept, self._months(date(2025, 6, 28)))

    def test_first_report_without_bookings_is_an_inflow_and_no_gain(self):
        self._report(date(2025, 1, 20), (self.a, "50", "20"))
        self._prices(self.a, (date(2025, 2, 28), "23"))
        amounts, notes = self._bridge(date(2024, 12, 31), date(2025, 2, 28))
        self.assertEqual((amounts["neutral_transfers"], amounts["capital_gains"]), (R(1000), R(150)))
        self.assertIn("first_report_inflow", notes)

    def test_later_report_with_unbooked_shares_is_shown_and_no_gain(self):
        self._report(date(2025, 1, 31), (self.a, "50", "20"))
        self._report(date(2025, 2, 28), (self.a, "60", "20"))
        amounts, notes = self._bridge(date(2025, 1, 31), date(2025, 2, 28))
        self.assertEqual((amounts["neutral_transfers"], amounts["capital_gains"]), (R(200), R(0)))
        self.assertIn("report_difference", notes)

    def test_shares_of_a_cash_only_purchase_before_month_end_are_no_second_inflow(self):
        # Sparplan am 29.01. nur auf dem Girokonto; die Stücke zeigt erst der Report vom 03.02.
        self._report(date(2025, 1, 20), (self.a, "50", "20"))
        self.store.save_event(PersistedEventInput(EventInput("plan", "CASH_BOOKING", date(2025, 1, 29)), (
            PositionInput("plan-c", self.cash, date(2025, 1, 29), "EUR", ExactValue("-200")),)))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('i','2026-01-01T00:00:00+00:00','committed',1)")
            connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) "
                               "VALUES('plan','i',?,?)", (self.depot, self.a))
        self._report(date(2025, 2, 3), (self.a, "60", "20"))
        self._prices(self.a, (date(2025, 1, 31), "20"), (date(2025, 2, 28), "20"))
        capital = {item.period_start: item for item in build_period_returns(self.store, date(2025, 2, 28), (self.depot,)).capital}
        self.assertEqual((capital[date(2025, 1, 1)].buys, capital[date(2025, 2, 1)].transfers_in), (R(200), R(0)))

    def test_spin_off_is_value_neutral_in_bridge_and_month(self):
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "40", "800")
        self._prices(self.a, (date(2025, 1, 31), "20"), (date(2025, 2, 28), "15"))
        self._prices(self.b, (date(2025, 2, 10), "50"), (date(2025, 2, 28), "50"))
        self._action("sp", "spin_off", date(2025, 2, 10), self.a, self.b, "40", "4", (("delivery-l:lot:0", "0.25"),))
        result = build_performance_bridge(self.store, date(2025, 1, 31), date(2025, 2, 28), (self.depot,))
        gains = next(item for item in result.categories if item.category == "capital_gains")
        self.assertEqual((gains.amount, [item.amount for item in gains.positions if item.amount != R(0)]), (R(0), []))
        self.assertEqual(result.difference, R(0))
        self.assertEqual(self._months(date(2025, 2, 28))[-1], ("complete", R(0)))

    def test_opening_after_a_report_brings_no_second_inflow(self):
        self._report(date(2025, 1, 15), (self.a, "50", "20"))
        self._prices(self.a, (date(2025, 1, 31), "20"), (date(2025, 3, 31), "20"))
        self._opening("o", date(2025, 3, 12), "50", "900", date(2024, 1, 1))
        amounts, _notes = self._bridge(date(2025, 1, 31), date(2025, 3, 31))
        self.assertEqual((amounts["neutral_transfers"], amounts["capital_gains"]), (R(0), R(0)))

    def test_old_exchange_rate_is_marked(self):
        self._empty_report()
        self._trade("k", "BUY", date(2025, 1, 10), "-100", "10")
        self._prices(self.a, (date(2025, 1, 31), "10"), (date(2025, 2, 28), "10"), currency="USD")
        self.store.save_exchange_rate(ExchangeRateInput("EUR", "USD", date(2025, 1, 31), ExactValue("1.25"), "ezb",
                                                        "2026-04-01T00:00:00+00:00"))
        self.assertNotIn("fx_rate_stale", self._bridge(date(2024, 12, 31), date(2025, 1, 31))[1])
        self.assertIn("fx_rate_stale", self._bridge(date(2025, 1, 31), date(2025, 2, 28))[1])

    # --- V10-497: Prüfung vom 31.12.2026 ------------------------------------------------------------------------------
    @staticmethod
    def _february(day):
        """Kurs 100, im Februar gleichmäßig auf 112."""
        return 100 if day < date(2025, 2, 1) else 100 + 3 * day.day / 7 if day < date(2025, 3, 1) else 112

    def _rising(self):
        self._empty_report()
        self._trade("k", "BUY", date(2025, 1, 2), "-1000", "10")
        self._prices(self.a, *((date(2025, 1, 1) + timedelta(days=index), canonical_decimal(f"{self._february(date(2025, 1, 1) + timedelta(days=index)):.4f}"))
                               for index in range(90)))

    def _return(self, month):
        status, ratio = self._months(date(2025, 2, 28))[month - 1]
        self.assertEqual(status, "complete")
        return float(ratio.numerator / ratio.denominator)

    def test_large_purchase_near_the_end_keeps_the_return_of_the_month(self):
        self._rising()
        self._trade("k2", "BUY", date(2025, 2, 27), "-2231.4", "20")
        self.assertAlmostEqual(self._return(2), 0.12, delta=0.002)

    def test_large_sale_near_the_start_keeps_the_return_of_the_month(self):
        self._rising()
        self._trade("s", "SELL", date(2025, 2, 3), "607.7142", "-6")
        self.assertAlmostEqual(self._return(2), 0.12, delta=0.002)

    def test_full_sale_near_the_start_does_not_blow_up(self):
        self._rising()
        self._trade("s", "SELL", date(2025, 2, 3), "1012.857", "-10")
        self.assertAlmostEqual(self._return(2), 0.0129, delta=0.001)

    def test_return_without_income_follows_the_split_month(self):
        self._rising()
        self._trade("k2", "BUY", date(2025, 2, 27), "-2231.4", "20")
        month = build_period_returns(self.store, date(2025, 2, 28), (self.depot,)).months[1]
        self.assertEqual(month.ratio_without_income, month.ratio)

    def _named_until_january(self):
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "40", "800")
        self._report(date(2025, 1, 31), (self.a, "40", "20"))

    def test_savings_plan_before_the_report_belongs_to_the_shown_merger(self):
        self._named_until_january()
        self._trade("n", "BUY", date(2025, 2, 10), "-120", "6")
        self._report(date(2025, 2, 28), (self.b, "23", "40"))
        self._action("m", "merger", date(2025, 3, 3), self.a, self.b, "46", "23")
        self.assertEqual((self._index(self.a, date(2025, 3, 3)), self._index(self.b, date(2025, 3, 3))), (("0", "complete"), ("23", "complete")))

    def test_counterpart_counts_until_a_report_names_it(self):
        self._named_until_january()
        self._report(date(2025, 2, 28))
        self._action("m", "merger", date(2025, 3, 3), self.a, self.b, "40", "20")
        self.assertEqual((self._index(self.a, date(2025, 3, 3)), self._index(self.b, date(2025, 3, 3))), (("0", "complete"), ("20", "complete")))

    def test_position_named_with_zero_is_no_longer_held(self):
        self._named_until_january()
        self._report(date(2025, 2, 28), (self.a, "0", "20"))
        self._trade("s", "SELL", date(2025, 3, 3), "800", "-40")
        self.assertEqual(self._index(self.a, date(2025, 3, 3)), ("0", "complete"))

    def test_booking_entered_later_renews_the_counterpart_series(self):
        self._named_until_january()
        self._report(date(2025, 2, 14))
        self._report(date(2025, 2, 28), (self.b, "20", "40"))
        self._action("m", "merger", date(2025, 3, 3), self.a, self.b, "40", "20")
        self._trade("n", "BUY", date(2025, 2, 20), "-100", "5")
        before = (self._index(self.a, date(2025, 3, 3)), self._index(self.b, date(2025, 3, 3)))
        with self.store.transaction() as connection:
            SQLiteStore._rebuild_balance_index(connection, self._revision())
        self.assertEqual(before, (self._index(self.a, date(2025, 3, 3)), self._index(self.b, date(2025, 3, 3))))

    def test_months_do_not_depend_on_the_order_of_calculation(self):
        self._named_until_january()
        self._prices(self.a, (date(2025, 1, 31), "20"), (date(2025, 2, 28), "20"), (date(2025, 3, 31), "20"))
        self._report(date(2025, 2, 28), feed=True)
        self._months(date(2025, 3, 31))
        self._trade("s", "SELL", date(2025, 3, 20), "800", "-40")
        with self.store.transaction() as connection:
            revision, = connection.execute("SELECT data_revision FROM app_state").fetchone()
            connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id) SELECT ?,'transaction','s' "
                               "WHERE NOT EXISTS (SELECT 1 FROM change_feed WHERE data_revision=?)", (revision, revision))
        kept = self._months(date(2025, 3, 31))
        with bridge_module._CACHE_LOCK:
            bridge_module._CACHE.clear()
            bridge_module._MONTH_CACHE.clear()
        self.assertEqual(kept, self._months(date(2025, 3, 31)))

    def test_second_split_after_an_additional_purchase(self):
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "10", "100")
        self._action("s1", "split", date(2025, 2, 3), self.a, self.a, "10", "20")
        self._trade("n", "BUY", date(2025, 3, 3), "-50", "5")
        self._action("s2", "split", date(2025, 4, 3), self.a, self.a, "25", "50")
        self.assertEqual((self._index(self.a, date(2025, 4, 3)), self._cost(date(2025, 4, 30))), (("50", "complete"), R(150)))

    def test_second_split_after_a_purchase_on_the_day_of_the_first(self):
        """V10-504: Der Zukauf am Splittag ist nicht umgestellt und gehört beim nächsten Split dazu."""
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "10", "100")
        self._action("s1", "split", date(2025, 2, 3), self.a, self.a, "10", "20")
        self._trade("n", "BUY", date(2025, 2, 3), "-50", "5")
        self._action("s2", "split", date(2025, 4, 3), self.a, self.a, "25", "50")
        self.assertEqual((self._index(self.a, date(2025, 4, 3)), self._cost(date(2025, 4, 30))), (("50", "complete"), R(150)))

    def test_exchange_into_a_security_already_held(self):
        """V10-504: Nur ein um die neuen Stücke gewachsener Reportbestand enthält den Umtausch schon."""
        for stated, name in (("5", "noch nicht enthalten"), ("25", "schon enthalten")):
            with self.subTest(name):
                self.setUp()
                self._empty_report()
                self._lot("l", date(2025, 1, 10), "40", "800")
                self._trade("y", "BUY", date(2025, 1, 11), "-200", "5", self.b)
                self._report(date(2025, 1, 31), (self.a, "40", "20"), (self.b, "5", "40"))
                self._report(date(2025, 2, 28), (self.b, stated, "40"))
                self._action("m", "merger", date(2025, 3, 3), self.a, self.b, "40", "20")
                self.assertEqual((self._index(self.a, date(2025, 3, 3)), self._index(self.b, date(2025, 3, 3))),
                                 (("0", "complete"), ("25", "complete")))

    def test_opening_with_zero_does_not_replace_sold_lots(self):
        self._empty_report()
        self._lot("l", date(2025, 1, 10), "20", "400")
        self._trade("s", "SELL", date(2025, 8, 1), "500", "-20")
        with self.assertRaises(ApplicationError) as error:
            self.store.record_opening(OpeningBalanceInput("o", self.depot, date(2025, 3, 1), quantity=ExactValue("0"), instrument_id=self.a))
        self.assertEqual(error.exception.code, ErrorCode.DEPENDENCY_CONFLICT)


if __name__ == "__main__":
    unittest.main()
