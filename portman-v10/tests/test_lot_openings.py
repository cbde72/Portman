"""V10-437: Ein Anfangsbestand ersetzt frühere Kaufposten – in jeder Einstandsrechnung wie im Bestandsindex."""
from datetime import date
from types import SimpleNamespace
import unittest

from portman_v10.application.contracts import (
    AccountInput, CapitalActionInput, InstrumentInput, OpeningBalanceInput, SecurityDeliveryInput,
)
from portman_v10.domain.realized import DepotLotFifo, FifoLot
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.lot_openings import opening_days
from portman_v10.infrastructure.portfolio_health import acquired_before
from portman_v10.infrastructure.realized_gains import open_lots
from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput
from test_realized_gains import R, RealizedGainsFixture

OPENING = date(2025, 6, 1)
END = date(2026, 12, 31)


class LotOpeningTests(RealizedGainsFixture):
    """Früherer Kauf 10 Stück, Anfangsbestand 12 Stück (darin enthalten), danach Kauf von 4 Stück."""

    def setUp(self):
        super().setUp()
        self._open("start", OPENING, "12", "1200")
        self._lot("frueher", date(2025, 1, 10), "10", "5000")  # nachträglich eingelesen, steckt im Anfangsbestand
        self._lot("spaeter", date(2025, 9, 1), "4", "800")

    def _open(self, key, day, quantity, cost, acquired_on=None):
        self.store.record_opening(OpeningBalanceInput(
            key, self.depot.account_id, day, instrument_id=self.fund.instrument_id, quantity=ExactValue(quantity),
            acquired_on=acquired_on, acquisition_cost=ExactValue(cost), cost_currency="EUR"))

    def _open_lots(self, day):
        with self.store.transaction() as connection:
            parts, broken = open_lots(connection, self.depot.account_id, self.fund.instrument_id, day)
        return [(part.quantity, part.cost) for part in parts], broken

    def _held(self, day):
        return next(item for item in self.store.get_depot_holdings(day, ()).items if item.instrument_id == self.fund.instrument_id)

    def test_earlier_purchase_counts_only_until_the_opening_day(self):
        self.assertEqual(self._open_lots(date(2025, 5, 31)), ([(R(10), R(5000))], False))
        self.assertEqual(self._open_lots(OPENING), ([(R(12), R(1200))], False))
        self.assertEqual(self._open_lots(END), ([(R(12), R(1200)), (R(4), R(800))], False))
        with self.store.transaction() as connection:
            self.assertEqual(opening_days(connection, self.depot.account_id, self.fund.instrument_id), (OPENING.isoformat(),))
            self.assertEqual(opening_days(connection, self.cash.account_id, self.fund.instrument_id), ())

    def test_open_lots_and_cost_basis_match_the_holding(self):
        for day, quantity, cost in ((OPENING, 12, 1200), (END, 16, 2000)):
            held = self._held(day)
            self.assertEqual((held.current_quantity, held.fifo_cost_status, held.fifo_cost_basis), (R(quantity), "known", R(cost)))
            parts, _broken = self._open_lots(day)
            self.assertEqual(sum((part[0] for part in parts), R(0)), R(quantity))

    def test_purchase_on_the_opening_day_counts_in_addition(self):
        self._lot("gleicher-tag", OPENING, "3", "330")
        self.assertEqual(sum((part[0] for part in self._open_lots(OPENING)[0]), R(0)), R(15))
        held = self._held(OPENING)
        self.assertEqual((held.current_quantity, held.fifo_cost_status, held.fifo_cost_basis), (R(15), "known", R(1530)))

    def test_a_second_opening_replaces_the_first(self):
        self._open("neu", date(2026, 2, 1), "20", "3000")
        self.assertEqual(self._open_lots(END), ([(R(20), R(3000))], False))
        held = self._held(END)
        self.assertEqual((held.current_quantity, held.fifo_cost_basis), (R(20), R(3000)))

    def test_sale_uses_the_opening_before_later_purchases(self):
        """Ohne Kaufdatum ist der Anfangsbestand trotzdem älter als jeder spätere Kauf."""
        self._sale("verkauf", date(2026, 6, 1), "1990", "13")
        gain = self._gains()["verkauf"]
        self.assertEqual((gain.status, gain.proceeds, gain.cost, gain.result), ("known", R(2000), R(1400), R(600)))
        with self.store.transaction() as connection:
            self.store._allocate_sale_lots(connection, "verkauf", "verkauf-qty", self.depot.account_id, self.fund.instrument_id,
                                           "-13", "1990", "EUR")
            stored = connection.execute("SELECT quantity_decimal FROM sale_lot_allocations ORDER BY allocation_order").fetchall()
        self.assertEqual([row[0] for row in stored], ["12", "1"])
        self.assertEqual(self._held(END).fifo_cost_basis, R(600))

    def test_sale_before_the_opening_still_uses_the_earlier_purchase(self):
        self._sale("alt", date(2025, 3, 1), "1490", "3")
        gain = self._gains()["alt"]
        self.assertEqual((gain.cost, gain.result), (R(1500), R(0)))
        self.assertEqual(self._open_lots(END), ([(R(12), R(1200)), (R(4), R(800))], False))

    def test_delivery_takes_shares_from_the_opening(self):
        target = self.store.save_account(AccountInput("Depot B", "position", "depot", "Bank B"), None)
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "umzug", "transfer", self.depot.account_id, self.fund.instrument_id, ExactValue("12"), date(2026, 3, 1),
            self._revision(), destination_account_id=target.account_id))
        self.assertEqual(self._open_lots(END), ([(R(4), R(800))], False))
        with self.store.transaction() as connection:
            parts, broken = open_lots(connection, target.account_id, self.fund.instrument_id, END)
        self.assertEqual(([(part.quantity, part.cost) for part in parts], broken), ([(R(12), R(1200))], False))

    def test_merger_carries_over_opening_and_later_purchase_only(self):
        new = self.store.save_instrument(InstrumentInput("Fonds Neu", "ETF", isin="IE0000000001"), None)
        self.workflow.apply_capital_action(CapitalActionInput(
            "fusion", "merger", date(2026, 3, 1), self.depot.account_id, self.fund.instrument_id, self.depot.account_id,
            new.instrument_id, ExactValue("16"), ExactValue("8"), "Fusion", self._revision()))
        with self.store.transaction() as connection:
            parts, broken = open_lots(connection, self.depot.account_id, new.instrument_id, END)
        self.assertFalse(broken)
        self.assertEqual((sum((part.quantity for part in parts), R(0)), sum((part.cost for part in parts), R(0))), (R(8), R(2000)))

    def test_instrument_result_counts_each_share_once(self):
        def acquisition(day):
            result = self.store.get_instrument_result(self.fund.instrument_id, day)
            return next(line.amount for depot in result.depots for line in depot.lines if line.category == "acquisition_cost")
        self.assertEqual((acquisition(date(2025, 5, 31)), acquisition(END)), (R(5000), R(2000)))
        # Ein Verkauf vor dem Anfangsbestand steckt nicht in ihm; sein Einstand gehört weiter zu den Anschaffungskosten.
        self._sale("alt", date(2025, 3, 1), "1490", "3")
        with self.store.transaction() as connection:
            self.store._allocate_sale_lots(connection, "alt", "alt-qty", self.depot.account_id, self.fund.instrument_id, "-3", "1490", "EUR")
        self.assertEqual(acquisition(END), R(3500))


class PrintedProceedsTests(RealizedGainsFixture):
    """Fondsauflösung ohne Geldbuchung: der gedruckte Abrechnungsbetrag ist die Gutschrift."""

    def _redemption(self, *settlements):
        self._lot("kauf", date(2025, 1, 10), "10", "1000")
        self._report("r1", "2025-12-31", "10")
        day = date(2026, 6, 1)
        self.store.save_event(PersistedEventInput(
            EventInput("aufloesung", "REDEMPTION", day),
            (PositionInput("aufloesung-qty", self.depot.account_id, day, instrument_id=self.fund.instrument_id, quantity=ExactValue("-10")),),
            (ComponentInput("steuer", "tax", ExactValue("40"), "EUR", "CAPITAL_GAINS_TAX"),
             *(ComponentInput(f"total-{index}", "trade_value", ExactValue(amount), currency, "settlement_amount")
               for index, (amount, currency) in enumerate(settlements)))))
        return self._gains()["aufloesung"]

    def test_unique_printed_settlement_is_the_payout(self):
        gain = self._redemption(("1460", "EUR"))
        self.assertEqual((gain.status, gain.credited, gain.proceeds, gain.cost, gain.result),
                         ("known", R(1460), R(1500), R(1000), R(500)))

    def test_contradicting_settlements_stay_unknown(self):
        gain = self._redemption(("1460", "EUR"), ("1470", "EUR"))
        self.assertEqual((gain.status, gain.proceeds, gain.result), ("unknown", None, None))


class LotOrderTests(unittest.TestCase):
    def test_opening_without_purchase_date_is_older_than_later_purchases(self):
        def lot(key, acquired_on, latest_day=None):
            return FifoLot(key, acquired_on, R(10), R(100), None, "EUR", latest_day)
        fifo = DepotLotFifo()
        for item in (lot("ohne-datum", None), lot("spaeter", date(2025, 9, 1)), lot("a-anfang", None, OPENING), lot("alt", date(2025, 1, 1))):
            fifo.add(item, R(10))
        self.assertEqual([part.lot.lot_id for part in fifo.open_parts()], ["alt", "a-anfang", "spaeter", "ohne-datum"])

    def test_undated_opening_counts_full_months_only_after_its_year(self):
        opening = SimpleNamespace(acquired_on=None, latest_day=OPENING)
        self.assertEqual((acquired_before(opening, 2026), acquired_before(opening, 2025)), (OPENING, None))
        self.assertIsNone(acquired_before(SimpleNamespace(acquired_on=None, latest_day=None), 2026))
        self.assertEqual(acquired_before(SimpleNamespace(acquired_on=date(2024, 3, 1), latest_day=OPENING), 2024), date(2024, 3, 1))


if __name__ == "__main__":
    unittest.main()
