"""V10-399: Rendite je Wertpapier. Sollwerte von Hand gerechnet, nur synthetische Daten."""
from datetime import date
import unittest

import portman_v10.infrastructure.performance_bridge as bridge
from portman_v10.application.instrument_returns import InstrumentEvent, InstrumentMonth, instrument_returns, yearly_returns
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.import_workflow import ImportWorkflow
import test_period_returns

def number(value):
    return value.numerator / value.denominator


def D(value):
    return RationalAmount.from_decimal(str(value))


def month(end, start_value, end_value, start_units, end_units, *, gain=0, earnings=0, fees=0, taxes=0, problem=None, events=(), ids=("a",)):
    return InstrumentMonth(ids, end.replace(day=1), end, D(start_value), D(end_value), None if start_units is None else D(start_units),
                           None if end_units is None else D(end_units), D(gain), D(earnings), D(fees), D(taxes), problem, tuple(events))


def event(day, kind, quantity, value):
    return InstrumentEvent(day, kind, None if quantity is None else D(quantity), D(value))


JAN, FEB, MAR = date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)


class ReturnMathTests(unittest.TestCase):
    def one(self, *months, as_of=MAR):
        lines = instrument_returns(months, as_of)
        self.assertEqual(len(lines), 1)
        return lines[0]

    def test_purchase_before_a_fall_does_not_distort_the_time_weighted_return(self):
        # Kauf 10 zu 100, Ende 120 (+20 %); Kauf 90 zu 120, Ende 108 (−10 %): 1,2 × 0,9 − 1 = +8 %, trotzdem Verlust.
        line = self.one(
            month(JAN, 0, 1200, 0, 10, gain=200, events=(event(date(2026, 1, 2), "buy", 10, 1000),)),
            month(FEB, 1200, 10800, 10, 100, gain=-1200, events=(event(date(2026, 2, 1), "buy", 90, 10800),)), as_of=FEB)
        self.assertEqual((line.ttwror, line.gain, line.buys), (D("0.08"), D(-1000), D(11800)))
        self.assertTrue(line.complete and line.current and line.held)
        self.assertIsNone(line.ttwror_annual, "unter einem Jahr keine Jahresrendite")
        self.assertIsNone(line.irr)

    def test_dividends_fees_and_taxes_count(self):
        line = self.one(
            month(JAN, 0, 1000, 0, 10, events=(event(date(2026, 1, 2), "buy", 10, 1000),)),
            month(FEB, 1000, 1000, 10, 10, earnings=100, taxes=25, fees=5, events=(
                event(date(2026, 2, 10), "earnings", None, 100), event(date(2026, 2, 10), "taxes", None, 25), event(date(2026, 2, 10), "fees", None, 5))),
            as_of=FEB)
        self.assertEqual((line.gain, line.earnings, line.fees, line.taxes, line.price_gain), (D(70), D(100), D(5), D(25), D(0)))
        self.assertAlmostEqual(number(line.ttwror), .07, places=3)

    def test_only_the_last_gap_free_period_counts_and_is_named(self):
        line = self.one(
            month(JAN, 0, 1000, 0, 10, problem="price", events=(event(date(2026, 1, 2), "buy", 10, 1000),)),
            month(FEB, 1000, 1100, 10, 10, gain=100), month(MAR, 1100, 1210, 10, 10, gain=110))
        self.assertFalse(line.complete)
        self.assertTrue(line.current)
        self.assertEqual((line.problem, line.since, line.until, line.start_value, line.ttwror), ("price", JAN, MAR, D(1000), D("0.21")))

    def test_sold_security_ends_and_exchange_joins_the_chain(self):
        sold = self.one(
            month(JAN, 0, 1000, 0, 10, events=(event(date(2026, 1, 2), "buy", 10, 1000),)),
            month(FEB, 1000, 0, 10, 0, gain=200, events=(event(date(2026, 2, 10), "sell", 10, 1200),)))
        self.assertEqual((sold.held, sold.ttwror, sold.gain, sold.sells), (False, D("0.2"), D(200), D(1200)))
        chain = self.one(
            month(JAN, 0, 1000, 0, 10, events=(event(date(2026, 1, 2), "buy", 10, 1000),)),
            month(FEB, 1000, 1100, None, None, gain=100, ids=("a", "b")),
            month(MAR, 1100, 1210, 5, 5, gain=110, ids=("b",)))
        self.assertEqual((chain.instrument_ids, chain.gain), (("a", "b"), D(210)))
        self.assertAlmostEqual(number(chain.ttwror), .21, places=6)

    def test_years_multiply_to_the_total(self):
        months = [month(date(2025, 12, 31), 0, 1100, 0, 10, gain=100, events=(event(date(2025, 12, 1), "buy", 10, 1000),)),
                  month(JAN, 1100, 1320, 10, 10, gain=220)]
        line = self.one(*months, as_of=JAN)
        years = yearly_returns(line)
        self.assertEqual([(item.year, item.ratio, item.gain) for item in years], [(2025, D("0.1"), D(100)), (2026, D("0.2"), D(220))])
        self.assertEqual(line.ttwror, D("0.32"))


class StoredReturnsTests(unittest.TestCase):
    """Über Datenbank und Performance-Brücke bis zur Anwendungsschnittstelle."""

    def setUp(self):
        base = test_period_returns.PeriodReturnsTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        base._fund_history()   # Kauf 10 zu 100 am 15.01.; Kurse 105, 110 und 99 zu den Monatsenden
        self.addCleanup(bridge._MONTH_CACHE.clear)
        self.addCleanup(bridge._CACHE.clear)
        self.workflow, self.fund, self.depot = ImportWorkflow(base.store, base.root), base.fund.instrument_id, base.depot.account_id
        self.addCleanup(self.workflow.close)

    def test_service_returns_the_line_of_the_chosen_depots(self):
        found = self.workflow.get_instrument_returns(MAR, (self.depot,), "EUR")
        line = found.line(self.fund)
        self.assertEqual((line.ttwror, line.gain, line.end_value, line.complete), (D("-0.01"), D(-10), D(990), True))
        self.assertIsNone(found.line("unbekannt"))


if __name__ == "__main__":
    unittest.main()
