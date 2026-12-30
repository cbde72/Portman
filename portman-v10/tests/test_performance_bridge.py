"""V10-192: Berechnungsbrücke Anfangswert → Endwert (Vorlage Portfolio Performance) mit handgerechneten Sollwerten."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, ErrorCode, InstrumentInput, OpeningBalanceInput,
)
from portman_v10.domain.performance import EventFacts, PeriodFifo, classify_event
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.performance_bridge import build_performance_bridge
from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput, SQLiteStore

R = RationalAmount


def facts(**values):
    base = dict(kind="CASH_BOOKING", cash_sign=0, has_stock=False, attributed=False, sale_document=False,
                dividend_reversal=False, has_fee=False, has_tax=False, has_income_detail=False, classification=None)
    base.update(values)
    return EventFacts(**base)


class PerformanceRulesTest(unittest.TestCase):
    def test_classification_uses_only_recorded_facts(self):
        cases = {
            "buy": facts(kind="BUY", cash_sign=-1, has_stock=True),
            "sell": facts(kind="SELL", cash_sign=1, has_stock=True),
            "income": facts(kind="DIVIDEND", cash_sign=1),
            "neutral": facts(cash_sign=-1, classification="internal_transfer"),
            "fee": facts(cash_sign=-1, attributed=True, has_fee=True),
            "tax": facts(cash_sign=-1, has_tax=True),
            "stock_movement": facts(kind="TRANSFER", has_stock=True),
            "capital_action": facts(kind="capital_split", has_stock=True),
        }
        for expected, value in cases.items():
            self.assertEqual(classify_event(value)[0], expected, expected)
        self.assertEqual(classify_event(facts(cash_sign=1, has_tax=True)), ("income", None), "Zinsgutschrift mit Steuer")
        self.assertEqual(classify_event(facts(cash_sign=-1, attributed=True)), ("buy", None), "Wertpapierzeile Belastung")
        self.assertEqual(classify_event(facts(cash_sign=1, attributed=True)), ("neutral", "untyped_security_credit"),
                         "Gutschrift mit Wertpapierbezug wird nicht als Verkauf oder Ertrag geraten")
        self.assertEqual(classify_event(facts(cash_sign=1)), ("neutral", "unclassified"))
        self.assertEqual(classify_event(facts(cash_sign=1, attributed=True, sale_document=True))[0], "sell")
        self.assertEqual(classify_event(facts(cash_sign=1, attributed=True, has_income_detail=True))[0], "income")

    def test_period_fifo_uses_start_value_as_basis_and_stays_unknown_without_quantity(self):
        fifo = PeriodFifo(R(10), R(1100))
        fifo.buy(R(10), R(1200))
        fifo.sell(R(15), R(2100))
        self.assertEqual(fifo.realized, R(2100) - R(1100) - R(600), "10 Stück Anfangsbasis + 5 von 1200")
        self.assertEqual(fifo.sold_basis, R(1700))
        no_sale = PeriodFifo(None, None)
        no_sale.buy(None, R(5))
        self.assertEqual((no_sale.realized, no_sale.sold_basis), (R(0), R(0)), "ohne Verkauf ist realisiert belegt 0")
        unknown = PeriodFifo(R(0), R(0))
        unknown.buy(None, R(200))
        unknown.sell(R(1), R(150))
        self.assertIsNone(unknown.realized, "Kauf ohne Stückzahl: Verbrauch nicht belegt")
        oversold = PeriodFifo(R(1), R(10))
        oversold.sell(R(2), R(30))
        self.assertIsNone(oversold.realized)
        self.assertIsNone(oversold.sold_basis)
        split = PeriodFifo(R(10), R(1000))
        split.split(R(10))
        split.sell(R(5), R(300))
        self.assertEqual(split.realized, R(300) - R(250), "Split 1:2: 20 Stück, Basis 1000 bleibt, 5 Stück = 250")
        unknown_split = PeriodFifo(None, None)
        unknown_split.split(R(10))
        unknown_split.sell(R(1), R(10))
        self.assertIsNone(unknown_split.realized, "Split ohne belegte Lotmenge bleibt unbekannt")
        delivered = PeriodFifo(R(0), R(0))
        delivered.buy(None, R(500))
        delivered.deliver(R(5), R(0))
        delivered.sell(R(5), R(600))
        self.assertEqual(delivered.realized, R(100), "gelieferte Stücke tragen den Betrag des Barkaufs")

    def test_period_fifo_moves_basis_to_the_successor(self):
        source, target = PeriodFifo(R(0), R(0)), PeriodFifo(R(0), R(0))
        source.buy(R(10), R(1000))
        self.assertEqual(source.move_out(R(4)), (R(400), True))
        target.move_in(R(8), R(400), True)
        target.sell(R(8), R(500))
        source.sell(R(6), R(700))
        self.assertEqual((source.realized, target.realized), (R(100), R(100)))
        short = PeriodFifo(R(1), R(100))
        self.assertEqual(short.move_out(R(2)), (R(100), False), "mehr abgegeben als belegt: Einstand nicht belegt")
        target.move_in(R(2), R(100), False)
        target.sell(R(2), R(150))
        self.assertIsNone(target.realized)


class PerformanceBridgeTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput(
            "Giro", "cash", "checking", "Testbank", "EUR",
            identifiers=(AccountIdentifier("iban", "testbank", "DE00000000000000000099"),)), None)
        self.depot = self.store.save_account(AccountInput(
            "Depot", "position", "depot", "Testbank",
            identifiers=(AccountIdentifier("depot_number", "testbank", "999"),)), None)
        self.fund = self.store.save_instrument(InstrumentInput("Fonds A", "fund", isin="DE0008474511"), None)
        self.stock = self.store.save_instrument(InstrumentInput("Aktie B", "stock", isin="DE0007164600"), None)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) "
                               "VALUES('perf-import','2026-01-01T00:00:00+00:00','committed',1)")
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('perf-report',?,'report.pdf','report.pdf','2026-01-01T00:00:00+00:00')", ("a" * 64,))

    def _event(self, event_id, kind, day, cash=None, quantity=None, components=(), instrument=None, attribute=None,
               classification=None):
        instrument = instrument or self.fund
        positions = []
        if cash is not None:
            positions.append(PositionInput(f"{event_id}-cash", self.cash.account_id, day, "EUR", ExactValue(cash)))
        if quantity is not None:
            positions.append(PositionInput(f"{event_id}-qty", self.depot.account_id, day,
                                           instrument_id=instrument.instrument_id, quantity=ExactValue(quantity)))
        self.store.save_event(PersistedEventInput(EventInput(event_id, kind, day), tuple(positions), tuple(
            ComponentInput(f"{event_id}-{index}", component_type, ExactValue(amount), "EUR", subtype)
            for index, (component_type, amount, subtype) in enumerate(components))))
        with self.store.transaction() as connection:
            if attribute:
                connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) "
                                   "VALUES(?,?,?,?)", (event_id, "perf-import", self.depot.account_id, attribute.instrument_id))
            if classification:
                connection.execute("INSERT INTO cash_flow_classifications(classification_id,event_id,classification,source_kind,revision) "
                                   "VALUES(?,?,?,'manual',1)", (f"{event_id}-class", event_id, classification))

    def _report(self, report_id, day, rows):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                               "VALUES(?,?,?,?,?,1)", (report_id, report_id, "perf-report", self.depot.account_id, day))
            for index, (instrument, quantity, market_value, price) in enumerate(rows):
                connection.execute(
                    "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,evidence_ids_json,"
                    "market_value_decimal,market_value_currency,price_decimal,price_currency,price_date) VALUES(?,?,?,?,'[]',?,'EUR',?,'EUR',?)",
                    (report_id, instrument.instrument_id, f"{report_id}-{index}", quantity, market_value, price, day))
            SQLiteStore._rebuild_balance_index(connection, connection.execute("SELECT data_revision FROM app_state").fetchone()[0])

    def _golden(self):
        self.store.record_opening(OpeningBalanceInput("perf-open", self.cash.account_id, date(2026, 1, 10), "EUR", ExactValue("10000")))
        self._event("buy-1", "BUY", date(2026, 1, 15), "-1010", "10", (("fee", "10", "provision"),))
        self._report("rep-start", "2026-01-31", ((self.fund, "10", "1100", "110"),))
        self._event("salary", "CASH_BOOKING", date(2026, 3, 1), "500")
        self._event("buy-2", "BUY", date(2026, 4, 1), "-1205", "10", (("fee", "5", "provision"),))
        self._event("div", "DIVIDEND", date(2026, 5, 1), "75", None, (("tax", "25", "WITHHOLDING_TAX"),), attribute=self.fund)
        self._event("sell", "SELL", date(2026, 6, 1), "1290", "-10",
                    (("fee", "5", "provision"), ("tax", "5", "CAPITAL_GAINS_TAX")))
        self._event("custody", "CASH_BOOKING", date(2026, 7, 1), "-3", None, (("fee", "3", "verwahrentgelt"),), attribute=self.fund)
        self._event("plan-b", "CASH_BOOKING", date(2026, 8, 1), "-200", None, attribute=self.stock)
        self._event("coupon", "CASH_BOOKING", date(2026, 9, 1), "40", None, attribute=self.fund)
        self._event("interest", "CASH_BOOKING", date(2026, 10, 1), "12", None, (("tax", "4", "CAPITAL_GAINS_TAX"),))
        self._event("withdrawal", "CASH_BOOKING", date(2026, 11, 1), "-100", None, classification="external_outflow")
        self._report("rep-end", "2026-12-31", ((self.fund, "10", "1400", "140"), (self.stock, "2", "220", "110")))

    def test_golden_bridge_closes_exactly_with_hand_calculated_categories(self):
        self._golden()
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31))
        amounts = {category.category: category.amount for category in bridge.categories}
        self.assertEqual(amounts, {
            "initial_value": R(10090),  # Giro 8990 + Fonds A laut Report 1100
            "capital_gains": R(220),  # A: 1400 − Basis 1200; B: 220 − 200
            "realized_capital_gains": R(200),  # 1300 Erlös − 1100 Wert am Anfangsstichtag
            "earnings": R(116),  # Dividende 75 + 25 Steuer; Zinsen 12 + 4 Steuer
            "fees": R(13),  # 5 + 5 + Verwahrentgelt 3
            "taxes": R(34),  # 25 + 5 + 4
            "currency_gains": R(0),
            "neutral_transfers": R(440),  # Gehalt 500 + ungetypte Wertpapiergutschrift 40 − Entnahme 100
            "final_value": R(11019),  # Giro 9399 + 1400 + 220
        })
        self.assertEqual(bridge.difference, R(0))
        self.assertEqual(bridge.completeness, "complete")
        self.assertEqual((bridge.neutral_inflows, bridge.neutral_outflows), (R(540), R(100)))
        categories = {category.category: category for category in bridge.categories}
        realized = {(position.instrument_id, position.amount) for position in categories["realized_capital_gains"].positions}
        self.assertEqual(realized, {(self.fund.instrument_id, R(200))})
        unrealized = {position.instrument_id: position.amount for position in categories["capital_gains"].positions}
        self.assertEqual(unrealized, {self.fund.instrument_id: R(200), self.stock.instrument_id: R(20)})
        notes = {note.code: note for note in bridge.notes}
        self.assertEqual(notes["unclassified"].count, 1)
        self.assertEqual(notes["untyped_security_credit"].event_ids, ("coupon",))
        self.assertEqual(notes["purchase_without_quantity"].event_ids, ("plan-b",))
        end = {(line.account_id, line.instrument_id): line for line in bridge.end_lines}
        self.assertEqual(end[(self.depot.account_id, self.fund.instrument_id)].status, "reported")
        self.assertEqual(end[(self.cash.account_id, None)].value, R(9399))

    def test_movements_on_start_day_belong_to_initial_value_and_forward_filled_price_is_calculated(self):
        self._golden()
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 2, 28))
        end = {(line.account_id, line.instrument_id): line for line in bridge.end_lines}
        fund = end[(self.depot.account_id, self.fund.instrument_id)]
        self.assertEqual((fund.status, fund.price, fund.price_date, fund.value), ("calculated", R(110), date(2026, 1, 31), R(1100)))
        self.assertEqual(bridge.difference, R(0))
        self.assertIn("price_forward_filled", {note.code for note in bridge.notes})

    def test_depot_only_perimeter_turns_cash_side_into_neutral_flows(self):
        """PP-Filter nur Depot: Kauf = Einlage inkl. Gebühren, Dividende = Ertrag mit anschließender Entnahme."""
        self._golden()
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31), (self.depot.account_id,))
        amounts = {category.category: category.amount for category in bridge.categories}
        self.assertEqual(amounts["initial_value"], R(1100))
        self.assertEqual(amounts["final_value"], R(1620))
        self.assertEqual((amounts["capital_gains"], amounts["realized_capital_gains"]), (R(220), R(200)))
        self.assertEqual(amounts["earnings"], R(100), "Zinsen des Girokontos gehören nicht zum Depot")
        self.assertEqual((amounts["fees"], amounts["taxes"]), (R(13), R(30)))
        # Einlage 1205 (Kauf) + 200 (Plan B) − 1290 (Verkauf) − 75 (Dividende) + 3 (Verwahrentgelt)
        self.assertEqual(amounts["neutral_transfers"], R(43))
        self.assertEqual(bridge.difference, R(0))

    def test_sale_of_purchase_without_quantity_shows_total_as_incomplete_gain(self):
        self._golden()
        self._event("sell-b", "SELL", date(2026, 12, 1), "100", "-1", instrument=self.stock)
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31))
        categories = {category.category: category for category in bridge.categories}
        self.assertEqual(categories["realized_capital_gains"].completeness, "incomplete")
        self.assertEqual(bridge.completeness, "incomplete")
        self.assertIn("realized_split_unknown", {note.code for note in bridge.notes})
        # Kurserfolg B gesamt = 220 − 0 − (200 − 100) = 120 ist belegt, nur die Aufteilung nicht (Nutzerauftrag 29.12.2026).
        stock = next(item for item in categories["capital_gains"].positions if item.instrument_id == self.stock.instrument_id)
        self.assertEqual((stock.amount, stock.completeness), (R(120), "incomplete"))
        self.assertEqual(bridge.difference, R(0))

    def _prices(self, *rows):
        from portman_v10.application.contracts import MarketPriceInput
        self.store.save_market_prices(tuple(
            MarketPriceInput(instrument.instrument_id, day, ExactValue(price), "EUR", "kurs-api:test", "2026-06-01T00:00:00+00:00", "complete")
            for instrument, day, price in rows))

    def _gains(self, start, end):
        self._report("rep-empty", start.isoformat(), ())  # belegt leerer Ausgangsbestand
        bridge = build_performance_bridge(self.store, start, end, (self.depot.account_id,))
        amounts = {category.category: category.amount for category in bridge.categories}
        self.assertEqual(bridge.difference, R(0))
        return amounts["capital_gains"], amounts["realized_capital_gains"], amounts["neutral_transfers"], bridge

    def test_opening_counts_only_shares_not_booked_before(self):
        self._event("buy", "BUY", date(2026, 1, 15), "-300", "3")
        self._event("open", "opening_balance", date(2026, 3, 2), None, "5")
        self._prices((self.fund, date(2026, 3, 2), "110"))
        self._report("rep", "2026-03-31", ((self.fund, "5", "600", "120"),))
        # Eröffnung nennt 5 Stück, 3 sind gebucht: Zufluss 300 + 2 × 110, Endwert 600.
        self.assertEqual(self._gains(date(2025, 12, 31), date(2026, 3, 31))[:3], (R(80), R(0), R(520)))

    def test_opening_uses_first_price_within_seven_days(self):
        self._event("open", "opening_balance", date(2026, 3, 2), None, "5")
        self._prices((self.fund, date(2026, 3, 9), "100"))
        self._report("rep", "2026-03-31", ((self.fund, "5", "550", "110"),))
        self.assertEqual(self._gains(date(2025, 12, 31), date(2026, 3, 31))[:3], (R(50), R(0), R(500)))

    def test_opening_without_price_within_seven_days_stays_unknown(self):
        self._event("open", "opening_balance", date(2026, 3, 2), None, "5")
        self._prices((self.fund, date(2026, 3, 10), "100"))
        self._report("rep", "2026-03-31", ((self.fund, "5", "550", "110"),))
        bridge = build_performance_bridge(self.store, date(2025, 12, 31), date(2026, 3, 31), (self.depot.account_id,))
        categories = {category.category: category for category in bridge.categories}
        self.assertIsNone(categories["capital_gains"].amount)
        self.assertIn("value_unknown", {note.code for note in bridge.notes})

    def test_delivery_of_cash_only_purchase_is_counted_once(self):
        self._event("start", "BUY", date(2026, 1, 15), "-100", "1")
        self._event("plan", "CASH_BOOKING", date(2026, 2, 10), "-500", None, attribute=self.fund)
        self._event("deliver", "DELIVERY_INBOUND", date(2026, 3, 2), None, "5")
        self._event("sell", "SELL", date(2026, 3, 20), "720", "-6")
        self._prices((self.fund, date(2026, 1, 15), "100"), (self.fund, date(2026, 3, 2), "100"))
        self._report("rep", "2026-03-31", ())
        # Verkauf 720 − Einstand 100 + 500; die Lieferung selbst ist kein zweiter Zufluss.
        self.assertEqual(self._gains(date(2025, 12, 31), date(2026, 3, 31))[:3], (R(0), R(120), R(-120)))

    def test_merger_hands_the_basis_to_the_successor(self):
        self._event("buy", "BUY", date(2026, 1, 15), "-1000", "10")
        self.store.save_event(PersistedEventInput(EventInput("merge", "capital_merger", date(2026, 2, 2)), tuple(
            PositionInput(f"merge-{instrument.instrument_id}", self.depot.account_id, date(2026, 2, 2),
                          instrument_id=instrument.instrument_id, quantity=ExactValue(quantity))
            for instrument, quantity in ((self.fund, "-10"), (self.stock, "4")))))
        self._event("sell", "SELL", date(2026, 3, 2), "300", "-1", instrument=self.stock)
        self._report("rep", "2026-03-31", ((self.stock, "3", "930", "310"),))
        held, realized, _neutral, bridge = self._gains(date(2025, 12, 31), date(2026, 3, 31))
        self.assertEqual((held, realized), (R(180), R(50)), "Einstand 1000 auf 4 Stück: verkauft 300 − 250, gehalten 930 − 750")
        self.assertEqual(bridge.completeness, "complete")
        self.assertEqual({item.instrument_id for category in bridge.categories if category.category.endswith("capital_gains")
                          for item in category.positions}, {self.stock.instrument_id}, "beim alten Fonds bleibt kein Scheinverlust")

    def test_opening_in_period_is_neutral_inflow_not_performance(self):
        self._golden()
        bridge = build_performance_bridge(self.store, date(2026, 1, 5), date(2026, 12, 31))
        amounts = {category.category: category.amount for category in bridge.categories}
        self.assertEqual(amounts["initial_value"], R(0), "vor der Eröffnung kein Bestand")
        # Eröffnung 10000 + Gehalt 500 + Wertpapiergutschrift 40 − Entnahme 100
        self.assertEqual(amounts["neutral_transfers"], R(10440))
        self.assertEqual(amounts["realized_capital_gains"], R(300), "Verkauf 1300 − Basis Januarkauf 1000")
        self.assertEqual(amounts["fees"], R(23), "Januarkauf mit 10 Gebühr liegt jetzt im Zeitraum")
        self.assertEqual(bridge.difference, R(0))
        self.assertEqual({note.code: note.event_ids for note in bridge.notes}["opening_in_period"], ("opening-event-perf-open",))

    def test_unknown_report_value_is_never_zero(self):
        self._golden()
        with self.store.transaction() as connection:
            connection.execute("UPDATE depot_report_positions SET market_value_decimal=NULL,price_decimal=NULL "
                               "WHERE report_id='rep-end' AND instrument_id=?", (self.stock.instrument_id,))
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31))
        final = bridge.categories[-1]
        self.assertEqual((final.amount, final.completeness), (R(9399 + 1400), "incomplete"),
                         "Aktie B ohne Kurs: Teilsumme der bekannten Werte, als unvollständig markiert")
        self.assertIsNone(bridge.difference)
        self.assertEqual(bridge.completeness, "incomplete")

    def test_depots_share_the_price_of_the_holdings_view(self):
        # Nutzerentscheidung 29.12.2026: ein Kurs je Wertpapier wie im Depotbestand, nicht mehr der Reportwert je Depot.
        self._golden()
        other = self.store.save_account(AccountInput(
            "Depot 2", "position", "depot", "Zweitbank",
            identifiers=(AccountIdentifier("depot_number", "zweitbank", "777"),)), None)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                               "VALUES('rep-other','rep-other','perf-report',?,'2026-12-31',1)", (other.account_id,))
            connection.execute(
                "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,evidence_ids_json,"
                "market_value_decimal,market_value_currency) VALUES('rep-other',?,'o-0','4','[]','560.4','EUR')",
                (self.fund.instrument_id,))
            connection.execute("UPDATE depot_report_positions SET market_value_decimal=NULL WHERE report_id='rep-end' "
                               "AND instrument_id=?", (self.fund.instrument_id,))
            SQLiteStore._rebuild_balance_index(connection, connection.execute("SELECT data_revision FROM app_state").fetchone()[0])
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31))
        end = {(line.account_id, line.instrument_id): line for line in bridge.end_lines}
        self.assertEqual(end[(self.depot.account_id, self.fund.instrument_id)].price, R(140), "Reportkurs Depot 1")
        self.assertEqual(end[(other.account_id, self.fund.instrument_id)].value, R(560), "gemeinsamer Kurs 140 wie im Bestand")
        notes = {note.code: note for note in bridge.notes}
        self.assertNotIn("price_conflict", notes)
        # D9: Depot 2 erscheint erst mit seinem ersten Report → Einlieferung zum Wert am selben Tag, kein Kurserfolg.
        self.assertEqual(notes["first_report_inflow"].instrument_ids, (self.fund.instrument_id,))
        amounts = {category.category: category.amount for category in bridge.categories}
        self.assertEqual(amounts["neutral_transfers"], R(440) + R(560))
        self.assertEqual(amounts["capital_gains"], R(220), "Kurserfolg unverändert wie ohne Depot 2")
        self.assertEqual(bridge.difference, R(0))

    def test_delivery_of_cash_only_purchases_is_no_second_capital_inflow(self):
        # Sparplan nur auf dem Girokonto (zugeordnet, ohne Stücke) im Februar; Stücke kommen mit der Eröffnung im März:
        # Kapital zählt den Kauf, die Eröffnung ist kein zweiter Zufluss (Nutzerentscheidung 20.12.2026).
        from portman_v10.application.contracts import MarketPriceInput
        from portman_v10.infrastructure.performance_bridge import build_period_returns
        self._event("buy-b", "BUY", date(2026, 1, 15), "-100", "1", instrument=self.stock)  # Bestand ab Januar
        self._event("plan", "CASH_BOOKING", date(2026, 2, 10), "-500", None, attribute=self.fund)
        self._event("open", "opening_balance", date(2026, 3, 2), None, "5")
        self.store.save_market_prices(tuple(
            MarketPriceInput(self.fund.instrument_id, day, ExactValue(price), "EUR", "kurs-api:test",
                             "2026-04-01T00:00:00+00:00", "complete")
            for day, price in ((date(2026, 3, 2), "100"), (date(2026, 3, 31), "110"))))
        capital = {month.period_start: month for month in build_period_returns(self.store, date(2026, 3, 31)).capital}
        self.assertEqual(capital[date(2026, 2, 1)].buys, R(500))
        march = capital[date(2026, 3, 1)]
        self.assertEqual(march.transfers_in, R(0))

    def _returns(self, day, *prices):
        from portman_v10.infrastructure.performance_bridge import build_period_returns
        self._prices(*((self.fund, price_day, price) for price_day, price in prices))
        return build_period_returns(self.store, day)

    def test_invested_capital_counts_only_new_shares_of_an_opening(self):
        # Nutzerentscheidung 29.12.2026: 3 der 5 eröffneten Stücke sind schon als Kauf gezählt.
        self._event("buy", "BUY", date(2026, 1, 15), "-300", "3")
        self._event("open", "opening_balance", date(2026, 3, 2), None, "5")
        returns = self._returns(date(2026, 3, 31), (date(2026, 1, 31), "100"), (date(2026, 3, 2), "110"))
        march = returns.capital[-1]
        self.assertEqual((march.transfers_in, march.transfers_out, march.invested), (R(220), R(0), R(520)))

    def test_opening_of_fully_booked_shares_is_no_movement(self):
        self._event("buy", "BUY", date(2026, 1, 15), "-300", "3")
        self._event("open", "opening_balance", date(2026, 3, 2), None, "3")
        march = self._returns(date(2026, 3, 31), (date(2026, 1, 31), "100"), (date(2026, 3, 2), "110")).capital[-1]
        self.assertEqual((march.transfers_in, march.transfers_out, march.invested), (R(0), R(0), R(300)))

    def test_opening_delivers_cash_purchase_older_than_the_last_booked_purchase(self):
        self._event("buy-b", "BUY", date(2026, 1, 5), "-100", "1", instrument=self.stock)  # Bestand ab Januar
        self._event("plan", "CASH_BOOKING", date(2026, 1, 10), "-200", None, attribute=self.fund)
        self._event("buy", "BUY", date(2026, 2, 10), "-300", "3")
        self._event("open", "opening_balance", date(2026, 3, 2), None, "5")
        march = self._returns(date(2026, 3, 31), (date(2026, 1, 31), "100"), (date(2026, 2, 28), "100"), (date(2026, 3, 2), "110")).capital[-1]
        self.assertEqual((march.transfers_in, march.invested), (R(0), R(600)))

    def test_opening_after_a_delivery_is_not_paid_by_the_delivered_cash_purchase(self):
        self._event("start", "BUY", date(2026, 1, 5), "-100", "1")
        self._event("plan", "CASH_BOOKING", date(2026, 1, 10), "-200", None, attribute=self.fund)
        self._event("deliver", "DELIVERY_INBOUND", date(2026, 1, 20), None, "2")
        self._event("open", "opening_balance", date(2026, 3, 2), None, "5")
        march = self._returns(date(2026, 3, 31), (date(2026, 1, 20), "100"), (date(2026, 2, 28), "100"), (date(2026, 3, 2), "110")).capital[-1]
        self.assertEqual((march.transfers_in, march.invested), (R(220), R(520)))

    def test_transfer_between_own_depots_leaves_one_and_reaches_the_other(self):
        # Das empfangende Depot hat vorher einen Barkauf ohne Stücke: Der Übertrag bleibt trotzdem sein eigener Zufluss.
        from portman_v10.application.contracts import MarketPriceInput
        from portman_v10.infrastructure.performance_bridge import build_period_returns
        other = self.store.save_account(AccountInput("Depot 2", "position", "depot", "Zweitbank",
                                                     identifiers=(AccountIdentifier("depot_number", "zweitbank", "777"),)), None)
        self._event("open", "opening_balance", date(2026, 1, 5), None, "5")
        self.store.save_event(PersistedEventInput(EventInput("open-2", "opening_balance", date(2026, 1, 5)), (
            PositionInput("open-2-qty", other.account_id, date(2026, 1, 5), instrument_id=self.fund.instrument_id, quantity=ExactValue("1")),)))
        self._event("plan", "CASH_BOOKING", date(2026, 2, 10), "-500", None, attribute=self.fund)
        with self.store.transaction() as connection:
            connection.execute("UPDATE event_instrument_attributions SET depot_account_id=?", (other.account_id,))
        self.store.save_event(PersistedEventInput(EventInput("move", "DEPOT_TRANSFER", date(2026, 3, 2)), tuple(
            PositionInput(f"move-{sign or 'in'}", account.account_id, date(2026, 3, 2), instrument_id=self.fund.instrument_id,
                          quantity=ExactValue(f"{sign}5")) for sign, account in (("-", self.depot), ("", other)))))
        self.store.save_market_prices(tuple(
            MarketPriceInput(self.fund.instrument_id, day, ExactValue("100"), "EUR", "kurs-api:test", "2026-04-01T00:00:00+00:00", "complete")
            for day in (date(2026, 1, 5), date(2026, 3, 2), date(2026, 3, 31))))

        def march(*depots):
            return build_period_returns(self.store, date(2026, 3, 31), depots).capital[-1]
        source, target, both = march(self.depot.account_id), march(other.account_id), march()
        self.assertEqual((R(500), R(500)), (source.transfers_out, target.transfers_in))
        self.assertEqual((R(0), R(0)), (both.transfers_in, both.transfers_out))
        self.assertEqual(both.invested, source.invested + target.invested)

    def test_delivery_without_earlier_cash_purchase_stays_an_inflow(self):
        from portman_v10.application.contracts import MarketPriceInput
        from portman_v10.infrastructure.performance_bridge import build_period_returns
        self._event("open", "opening_balance", date(2026, 3, 2), None, "5")
        self.store.save_market_prices((MarketPriceInput(self.fund.instrument_id, date(2026, 3, 2), ExactValue("100"), "EUR",
                                                        "kurs-api:test", "2026-04-01T00:00:00+00:00", "complete"),))
        march = next(month for month in build_period_returns(self.store, date(2026, 3, 31)).capital
                     if month.period_start == date(2026, 3, 1))
        self.assertEqual(march.transfers_in, R(500))

    def test_first_report_after_purchase_without_quantity_is_not_guessed(self):
        self._golden()
        other = self.store.save_account(AccountInput(
            "Depot 2", "position", "depot", "Zweitbank",
            identifiers=(AccountIdentifier("depot_number", "zweitbank", "777"),)), None)
        self._event("plan-other", "CASH_BOOKING", date(2026, 12, 1), "-500", None)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) "
                               "VALUES('plan-other','perf-import',?,?)", (other.account_id, self.fund.instrument_id))
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                               "VALUES('rep-other','rep-other','perf-report',?,'2026-12-31',1)", (other.account_id,))
            connection.execute(
                "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,evidence_ids_json,"
                "market_value_decimal,market_value_currency) VALUES('rep-other',?,'o-0','4','[]','560','EUR')",
                (self.fund.instrument_id,))
            SQLiteStore._rebuild_balance_index(connection, connection.execute("SELECT data_revision FROM app_state").fetchone()[0])
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31))
        notes = {note.code: note for note in bridge.notes}
        self.assertEqual(notes["first_report_inflow_unknown"].instrument_ids, (self.fund.instrument_id,))
        categories = {category.category: category for category in bridge.categories}
        self.assertEqual(categories["neutral_transfers"].completeness, "incomplete")
        self.assertEqual(bridge.completeness, "incomplete")

    def test_income_without_statement_has_unknown_tax_until_confirmed(self):
        """Nutzerentscheidung 19.11.2026: Ertrag nur aus Kontozeile → Steuer unbekannt, Ertrag netto, unvollständig."""
        from portman_v10.infrastructure.performance_bridge import get_income_tax_status, set_income_tax_confirmation

        self._golden()
        self._event("coupon-line", "CASH_BOOKING", date(2026, 9, 15), "30", None, attribute=self.fund)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO position_cash_types(position_id,movement_type,import_id,source_kind,recorded_at) "
                               "VALUES('coupon-line-cash','DIVIDEND_CREDIT','perf-import','import','2026-11-19T00:00:00+00:00')")
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31))
        categories = {category.category: category for category in bridge.categories}
        self.assertEqual((categories["earnings"].amount, categories["earnings"].completeness), (R(146), "incomplete"),
                         "116 belegt + 30 netto")
        self.assertEqual((categories["taxes"].amount, categories["taxes"].completeness), (R(34), "incomplete"))
        self.assertEqual({note.code: note.event_ids for note in bridge.notes}["income_tax_unknown"], ("coupon-line",))
        self.assertEqual(bridge.difference, R(0), "Brücke schließt weiter exakt")

        status = get_income_tax_status(self.store, "coupon-line")
        self.assertEqual((status.is_income, status.tax_documented, status.confirmed_no_tax), (True, False, False))
        self.assertTrue(get_income_tax_status(self.store, "div").tax_documented, "Dividendenabrechnung belegt die Steuer")
        with self.assertRaises(ApplicationError) as documented:
            set_income_tax_confirmation(self.store, "div", True, status.data_revision)
        self.assertEqual(documented.exception.code, ErrorCode.VALIDATION_ERROR)
        from portman_v10.infrastructure.performance_bridge import list_income_tax_candidates

        candidates = list_income_tax_candidates(self.store, 2026)
        self.assertEqual([(item.event_id, item.amount, item.instrument_id, item.confirmed_no_tax) for item in candidates],
                         [("coupon-line", R(30), self.fund.instrument_id, False)], "nur Erträge ohne Steuerbeleg")
        self.assertEqual(list_income_tax_candidates(self.store, 2025), ())
        self.assertEqual(list_income_tax_candidates(self.store, 2026, (self.depot.account_id,))[0].event_id, "coupon-line",
                         "Depotfilter über die Wertpapierzuordnung")
        confirmed = set_income_tax_confirmation(self.store, "coupon-line", True, status.data_revision)
        self.assertTrue(confirmed.confirmed_no_tax)
        self.assertTrue(list_income_tax_candidates(self.store, 2026)[0].confirmed_no_tax, "bestätigt bleibt sichtbar (aufhebbar)")
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31))
        categories = {category.category: category for category in bridge.categories}
        self.assertEqual((categories["earnings"].amount, categories["earnings"].completeness), (R(146), "complete"))
        self.assertEqual(categories["taxes"].completeness, "complete")
        self.assertNotIn("income_tax_unknown", {note.code for note in bridge.notes})
        with self.assertRaises(ApplicationError) as stale:
            set_income_tax_confirmation(self.store, "coupon-line", False, status.data_revision)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        cleared = set_income_tax_confirmation(self.store, "coupon-line", False, confirmed.data_revision)
        self.assertFalse(cleared.confirmed_no_tax)

    def _cashless(self, components=(), manual=None):
        """Kauf ohne Geldbuchung (z. B. FNZ, Lastschrift außerhalb): 10 Stück zu den 10 aus dem Anfangsreport."""
        self._report("rep-start", "2026-01-31", ((self.fund, "10", "1100", "110"),))
        self._event("buy-x", "BUY", date(2026, 4, 1), None, "10", components)
        if manual is not None:
            with self.store.transaction() as connection:
                connection.execute("INSERT INTO manual_trade_amounts(event_id,amount_decimal,currency,note,revision,data_revision,"
                                   "updated_at) VALUES('buy-x',?,'EUR',NULL,1,1,'2026-12-12T00:00:00+00:00')", (manual,))
        self._report("rep-end", "2026-12-31", ((self.fund, "20", "2800", "140"),))
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31), (self.depot.account_id,))
        return bridge, {category.category: category.amount for category in bridge.categories}

    def test_purchase_without_cash_uses_printed_settlement_not_zero(self):
        """12.12.2026: vorher zählte die leere Geldseite als 0 – der Kaufbetrag erschien als Kursgewinn."""
        bridge, amounts = self._cashless((("trade_value", "1200", "settlement_amount"),))
        self.assertEqual(amounts["capital_gains"], R(500))  # 2800 − 1100 − 1200
        self.assertEqual(bridge.neutral_inflows, R(1200), "Kaufbetrag ist Einlage")
        self.assertEqual((bridge.difference, bridge.completeness), (R(0), "complete"))

    def test_manual_amount_takes_precedence_over_printed_settlement(self):
        bridge, amounts = self._cashless((("trade_value", "1200", "settlement_amount"),), manual="1250")
        self.assertEqual(amounts["capital_gains"], R(450))
        self.assertEqual((bridge.neutral_inflows, bridge.difference), (R(1250), R(0)))

    def _fee_sale(self, purpose):
        """13.12.2026: Bank verkauft 1 Stück ohne Geldbuchung und behält den Erlös für Depotgebühren ein (VL-Depot)."""
        self._report("rep-start", "2026-01-31", ((self.fund, "10", "1100", "110"),))
        self._event("sell-fee", "SELL", date(2026, 4, 1), None, "-1", ())
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO manual_trade_amounts(event_id,amount_decimal,currency,note,purpose,revision,"
                               "data_revision,updated_at) VALUES('sell-fee','110','EUR',NULL,?,1,1,'2026-12-13T00:00:00+00:00')",
                               (purpose,))
        self._report("rep-end", "2026-12-31", ((self.fund, "9", "990", "110"),))
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31), (self.depot.account_id,))
        return bridge, {category.category: category.amount for category in bridge.categories}

    def test_sale_for_depot_fees_is_fee_not_withdrawal(self):
        bridge, amounts = self._fee_sale("fee")
        self.assertEqual(amounts["fees"], R(110), "Erlös ist Depotgebühr")
        self.assertEqual(amounts["capital_gains"], R(0), "Kurs unverändert")
        self.assertEqual((bridge.neutral_inflows, bridge.neutral_outflows), (R(0), R(0)), "keine Entnahme")
        self.assertEqual((bridge.difference, bridge.completeness), (R(0), "complete"))

    def test_ordinary_cashless_sale_stays_withdrawal(self):
        bridge, amounts = self._fee_sale(None)
        self.assertEqual(amounts["fees"], R(0))
        self.assertEqual(bridge.neutral_outflows, R(110), "gewöhnlicher Verkauf ohne Geldbuchung = Entnahme")
        self.assertEqual(bridge.difference, R(0))

    def test_purchase_without_cash_or_amount_stays_unknown(self):
        bridge, amounts = self._cashless()
        self.assertIsNone(amounts["capital_gains"])
        self.assertIn("amount_unknown", {note.code for note in bridge.notes})
        self.assertNotEqual(bridge.completeness, "complete")

    def test_reinvested_distribution_is_income_and_purchase(self):
        """Ausschüttung mit Wiederanlage ohne Geldbuchung (Deka/FNZ): Ertrag = Betrag, neue Anteile = Kauf (kein Kursgewinn)."""
        self._report("rep-start", "2026-01-31", ((self.fund, "10", "1100", "110"),))
        self._event("reinvest", "DIVIDEND", date(2026, 5, 1), None, "1", (("trade_value", "140", "settlement_amount"),),
                    attribute=self.fund)
        self._report("rep-end", "2026-12-31", ((self.fund, "11", "1540", "140"),))
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31), (self.depot.account_id,))
        amounts = {category.category: category.amount for category in bridge.categories}
        self.assertEqual((amounts["earnings"], amounts["capital_gains"]), (R(140), R(300)))  # 1540 − 1100 − 140
        self.assertEqual((bridge.neutral_inflows, bridge.neutral_outflows, bridge.difference), (R(0), R(0), R(0)))

    def test_reinvestment_without_unique_amount_stays_unknown(self):
        """Prüfbefund 1: widersprüchliche gedruckte Beträge → Ertrag und Kauf unbekannt, nicht Ertrag 0 und Kursgewinn."""
        self._report("rep-start", "2026-01-31", ((self.fund, "10", "1100", "110"),))
        self._event("reinvest", "DIVIDEND", date(2026, 5, 1), None, "1",
                    (("trade_value", "140", "settlement_amount"), ("trade_value", "141", "settlement_amount")), attribute=self.fund)
        self._report("rep-end", "2026-12-31", ((self.fund, "11", "1540", "140"),))
        bridge = build_performance_bridge(self.store, date(2026, 1, 31), date(2026, 12, 31), (self.depot.account_id,))
        amounts = {category.category: category.amount for category in bridge.categories}
        self.assertIsNone(amounts["earnings"])
        self.assertIsNone(amounts["capital_gains"], "Wiederanlage darf nicht still im Kursgewinn stehen")
        self.assertIn("amount_unknown", {note.code for note in bridge.notes})
        self.assertNotEqual(bridge.completeness, "complete")

    def test_validation_and_workflow_wiring(self):
        with self.assertRaises(ApplicationError) as error:
            build_performance_bridge(self.store, date(2026, 2, 1), date(2026, 1, 1))
        self.assertEqual(error.exception.code, ErrorCode.VALIDATION_ERROR)
        with self.assertRaises(ApplicationError) as missing:
            build_performance_bridge(self.store, date(2026, 1, 1), date(2026, 2, 1), ("nope",))
        self.assertEqual(missing.exception.code, ErrorCode.NOT_FOUND)
        self._golden()
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        bridge = workflow.get_performance_bridge(date(2026, 1, 31), date(2026, 12, 31))
        self.assertEqual(bridge.categories[-1].amount, R(11019))


if __name__ == "__main__":
    unittest.main()
