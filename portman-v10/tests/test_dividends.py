"""Seite Dividenden (Nutzerauftrag 21.12.2026): Monatsraster je Jahr und Schätzung des Folgejahres aus den Zahlungen der
letzten zwölf vollen Monate, hochgerechnet auf den heutigen Bestand."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, InstrumentInput
from portman_v10.application.dividends import ZERO, announced_scales, basis_period, dividend_years, forecast
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.dividends import build_dividend_calendar
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.dividends import amount_text, level
from portman_v10.web.server import create_app

R = RationalAmount


def entry(day, amount, instrument="A", completeness="complete", event_id="e1"):
    return SimpleNamespace(date=day, amount=None if amount is None else R.from_decimal(amount), instrument_id=instrument,
                           completeness=completeness, event_id=event_id)


def announced(pay_date, amount, forecast_flag=False, currency="USD"):
    return {"pay_date": pay_date, "amount": amount, "currency": currency, "forecast": forecast_flag, "special": False}


class ForecastRuleTest(unittest.TestCase):
    def test_basis_is_twelve_full_months_before_the_month_of_the_reference_day(self):
        self.assertEqual((date(2025, 12, 1), date(2026, 11, 30)), basis_period(date(2026, 12, 21)))
        self.assertEqual((date(2025, 1, 1), date(2025, 12, 31)), basis_period(date(2026, 1, 1)))

    def test_payment_scales_to_todays_quantity_and_keeps_its_month(self):
        day = date(2026, 3, 10)
        year, lines = forecast([entry(day, "30")], {("A", day): R(10)}, {"A": R(15)}, 2027)
        self.assertEqual(R(45), year.months[2])
        self.assertEqual(R(45), year.total)
        self.assertEqual(("complete", True), (year.completeness, year.estimated))
        self.assertEqual((R(30), R(45), 1), (lines[0].paid, lines[0].estimate, lines[0].payments))

    def test_sold_position_drops_out(self):
        day = date(2026, 5, 4)
        year, lines = forecast([entry(day, "20")], {("A", day): R(10)}, {}, 2027)
        self.assertEqual(ZERO, year.total)
        self.assertEqual(R(0), lines[0].quantity_now)

    def test_unknown_quantity_keeps_amount_and_marks_incomplete(self):
        day = date(2026, 6, 1)
        year, _ = forecast([entry(day, "12")], {("A", day): None}, {"A": R(5)}, 2027)
        self.assertEqual(R(12), year.months[5])
        self.assertEqual("incomplete", year.month_completeness[5])
        self.assertEqual("incomplete", year.completeness)

    def test_confirmed_announcement_scales_by_amount_per_share_and_moves_to_its_month(self):
        day = date(2026, 4, 15)
        outlook = {"XS0000000001": [announced("2026-04-14", "1.00"), announced("2027-05-02", "1.20")]}
        scales = announced_scales([entry(day, "30")], {"A": "XS0000000001"}, outlook, 2027)
        self.assertEqual({"e1": (R.from_decimal("1.2"), 5)}, scales)
        year, lines = forecast([entry(day, "30")], {("A", day): R(10)}, {"A": R(15)}, 2027, scales)
        self.assertEqual(R(54), year.months[4])  # 30 × 15/10 × 1,20/1,00, im angekündigten Mai
        self.assertEqual(ZERO, year.months[3])
        self.assertTrue(year.month_announced[4])
        self.assertFalse(year.month_announced[3])
        self.assertEqual(R(54), lines[0].estimate)

    def test_unconfirmed_other_currency_or_unmatched_announcements_are_ignored(self):
        day = date(2026, 4, 15)
        for rows in ([announced("2026-04-14", "1.00"), announced("2027-04-14", "1.20", forecast_flag=True)],
                     [announced("2026-04-14", "1.00"), announced("2027-04-14", "1.20", currency="EUR")],
                     [announced("2026-02-01", "1.00"), announced("2027-04-14", "1.20")]):
            self.assertEqual({}, announced_scales([entry(day, "30")], {"A": "XS0000000001"}, {"XS0000000001": rows}, 2027))
        year, _ = forecast([entry(day, "30")], {("A", day): R(10)}, {"A": R(10)}, 2027, {})
        self.assertEqual((R(30), (False,) * 12), (year.months[3], year.month_announced))

    def test_unknown_amount_is_not_zero(self):
        years = dividend_years([entry(date(2025, 2, 1), None), entry(date(2025, 2, 9), "5")])
        self.assertEqual(R(5), years[0].months[1])
        self.assertEqual("incomplete", years[0].month_completeness[1])
        self.assertEqual("incomplete", years[0].completeness)

    def test_years_are_newest_first_with_zero_months(self):
        years = dividend_years([entry(date(2024, 1, 5), "1"), entry(date(2025, 7, 5), "2")])
        self.assertEqual([2025, 2024], [year.year for year in years])
        self.assertEqual(ZERO, years[0].months[0])

    def test_display_amount_and_colour_level(self):
        self.assertEqual("1.234,57", amount_text(R.from_decimal("1234.565")))
        self.assertEqual("–", amount_text(None))
        self.assertEqual((0, 8, 4), (level(ZERO, R(100)), level(R(100), R(100)), level(R(25), R(100))))


class DividendCalendarStoreTest(unittest.TestCase):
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
        self.stock = self.store.save_instrument(InstrumentInput("Aktie B", "stock", isin="DE0007164600"), None)
        self._trade("buy-1", date(2025, 1, 10), "-1000", "10")
        self._report("2025-01-31", "10")  # ohne Report oder Eröffnung ist der Depotbestand unbekannt (Datenregel)
        self._dividend("div-1", date(2025, 4, 15), "20")
        self._dividend("div-2", date(2026, 4, 15), "25")
        self._trade("buy-2", date(2026, 6, 1), "-1000", "10")

    def _trade(self, event_id, day, cash, quantity):
        self.store.save_event(PersistedEventInput(EventInput(event_id, "BUY", day), (
            PositionInput(f"{event_id}-cash", self.cash.account_id, day, "EUR", ExactValue(cash)),
            PositionInput(f"{event_id}-qty", self.depot.account_id, day, instrument_id=self.stock.instrument_id,
                          quantity=ExactValue(quantity)))))

    def _report(self, day, quantity):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('rep',?,'r.pdf','r.pdf','2025-01-31T00:00:00+00:00')", ("b" * 64,))
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,"
                               "as_of,complete) VALUES('r1','r1','rep',?,?,1)", (self.depot.account_id, day))
            connection.execute(
                "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,"
                "evidence_ids_json,market_value_decimal,market_value_currency,price_decimal,price_currency,price_date) "
                "VALUES('r1',?,'p0',?,'[]','1000','EUR','100','EUR',?)", (self.stock.instrument_id, quantity, day))
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._rebuild_balance_index(connection, revision)

    def _dividend(self, event_id, day, amount):
        self.store.save_event(PersistedEventInput(EventInput(event_id, "DIVIDEND", day), (
            PositionInput(f"{event_id}-cash", self.cash.account_id, day, "EUR", ExactValue(amount)),)))
        with self.store.transaction() as connection:
            connection.execute("INSERT OR IGNORE INTO imports(import_id,started_at,status,preview_revision) "
                               "VALUES('imp','2026-01-01T00:00:00+00:00','committed',1)")
            connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) "
                               "VALUES(?,'imp',?,?)", (event_id, self.depot.account_id, self.stock.instrument_id))

    def test_history_by_month_and_estimate_on_todays_quantity(self):
        calendar = build_dividend_calendar(self.store, date(2026, 12, 21))
        years = {year.year: year for year in calendar.years}
        self.assertEqual(R(20), years[2025].months[3])
        self.assertEqual(R(25), years[2026].total)
        # Zahlung April 2026 auf 10 Stück; heute 20 Stück → Schätzung April 2027 = 50.
        self.assertEqual(2027, calendar.forecast.year)
        self.assertEqual(R(50), calendar.forecast.months[3])
        self.assertEqual(R(50), calendar.forecast.total)
        self.assertEqual("complete", calendar.forecast.completeness)

    def test_depot_tile_totals_current_previous_and_estimate(self):
        calendar = build_dividend_calendar(self.store, date(2026, 12, 21))
        self.assertEqual(1, len(calendar.depots))
        tile = calendar.depots[0]
        self.assertEqual(self.depot.account_id, tile.account_id)
        self.assertEqual((R(45), R(25), R(20), R(50)), (tile.total, tile.current, tile.previous, tile.estimate))
        self.assertEqual("complete", tile.total_completeness)

    def test_announced_payment_changes_estimate_and_depot_tile(self):
        outlook = {"DE0007164600": [announced("2026-04-15", "2.00", currency="EUR"),
                                    announced("2027-04-20", "2.20", currency="EUR")]}
        calendar = build_dividend_calendar(self.store, date(2026, 12, 21), outlook=outlook)
        self.assertEqual(R(55), calendar.forecast.months[3])  # 50 × 2,20/2,00
        self.assertTrue(calendar.forecast.month_announced[3])
        self.assertEqual(R(55), calendar.depots[0].estimate)

    def test_depot_filter_and_cash_account_rejected(self):
        self.assertEqual(R(50), build_dividend_calendar(self.store, date(2026, 12, 21), (self.depot.account_id,)).forecast.total)
        with self.assertRaises(Exception):
            build_dividend_calendar(self.store, date(2026, 12, 21), (self.cash.account_id,))

    def test_gross_and_depot_choice_reuse_the_holdings_of_the_same_data(self):
        """V10-436: Bestände je Zahltag einmal je Datenstand; nach einer Buchung wird neu gelesen."""
        day = date(2026, 12, 21)
        build_dividend_calendar(self.store, day)
        with patch.object(self.store, "get_depot_holdings", wraps=self.store.get_depot_holdings) as holdings:
            self.assertEqual(R(50), build_dividend_calendar(self.store, day, net=False).forecast.total)
            self.assertEqual(R(50), build_dividend_calendar(self.store, day, (self.depot.account_id,)).forecast.total)
            self.assertEqual(0, holdings.call_count)
            self._trade("buy-3", date(2026, 7, 1), "-1000", "10")
            self.assertEqual(R(75), build_dividend_calendar(self.store, day).forecast.total, "30 statt 20 Stück")
            self.assertGreater(holdings.call_count, 0)

    def test_page_shows_estimate_row_first(self):
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        page = client.get("/neu/dividenden", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn('id="dividend-grid"', page)
        self.assertLess(page.index('id="dividend-depots"'), page.index('id="dividend-grid"'), "Kachel je Depot oben")
        self.assertIn("Gesamt seit Beginn", page)
        self.assertNotIn("ohne eindeutiges Depot", page)
        forecast_row = page.index('id="dividend-forecast"')
        self.assertLess(forecast_row, page.index(">2026<", page.index('id="dividend-grid"')))
        self.assertIn("Schätzung", page)
        self.assertIn('href="/neu/dividenden"', page, "Eintrag in der Seitenleiste")
        self.assertIn("brutto", client.get("/neu/dividenden?art=brutto", base_url="http://127.0.0.1:8765").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
