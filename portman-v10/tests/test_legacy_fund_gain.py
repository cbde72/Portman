"""V10-453: Fondsanteile von vor 2018 – Gewinn bis 31.12.2017 aus dem Kurscache (erfundene Werte)."""
from datetime import date
from types import SimpleNamespace
import unittest

from portman_v10.domain.realized import FifoLot
from portman_v10.infrastructure.portfolio_health import legacy_gains
from test_realized_gains import R, RealizedGainsFixture

NOW = date(2026, 12, 29)


class Closes:
    def __init__(self, price):
        self.price = price

    def last(self, _instrument, until, _days, units_on):
        assert (until, units_on) == (date(2017, 12, 31), NOW)
        return (date(2017, 12, 29), R(self.price)) if self.price is not None else None


class LegacyFundTests(RealizedGainsFixture):
    def gains(self, parts, price=140):
        with self.store.transaction() as connection:
            return legacy_gains(connection, self.fund, parts, Closes(price), NOW)

    def part(self, key, day, quantity=10, cost=1000, latest=None):
        amount = R(cost) if cost is not None else None
        return SimpleNamespace(lot=FifoLot(key, day, R(quantity), amount, R(0), "EUR", latest), quantity=R(quantity), cost=amount)

    def test_value_at_the_end_of_2017_splits_the_gain(self):
        self._lot("alt", date(2015, 3, 2), "10", "1000")
        parts = [self.part("alt", date(2015, 3, 2)), self.part("neu", date(2018, 1, 2))]
        self.assertEqual(self.gains(parts), {"alt": (R(400), False)}, "Käufe ab 2018 sind nicht betroffen")
        self.assertEqual(self.gains(parts, price=70), {"alt": (R(-300), False)}, "auch ein Verlust bis 2017 zählt voll")

    def test_missing_price_cost_or_date_stays_unknown(self):
        day = date(2015, 3, 2)
        self.assertEqual(self.gains([self.part("alt", day)], price=None), {"alt": (R(0), True)})
        self.assertEqual(self.gains([self.part("alt", day, cost=None)]), {"alt": (R(0), True)})
        self.assertEqual(self.gains([self.part("alt", None, latest=date(2020, 1, 1))]), {"alt": (R(0), True)})
        self.assertEqual(self.gains([self.part("alt", None, latest=day)]), {"alt": (R(400), False)})

    def test_lots_from_a_later_merger_stay_unknown(self):
        self._lot("direkt", date(2015, 3, 2), "10", "1000")
        with self.store.transaction() as connection:
            direct = connection.execute("SELECT lot_id FROM acquisition_lots").fetchone()[0]
            connection.execute("INSERT INTO events(event_id,kind,booking_date,completeness,revision) VALUES('fusion','capital_merger','2020-07-08','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,effective_date,instrument_id,quantity_decimal) "
                               "VALUES('fusion-zu','fusion',?,'2020-07-08',?,'10')", (self.depot.account_id, self.fund.instrument_id))
            connection.execute("INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,original_cost_decimal,"
                               "cost_currency,origin_position_id) VALUES('fusioniert',?,?,'10','2014-01-01','900','EUR','fusion-zu')",
                               (self.fund.instrument_id, self.depot.account_id))
        found = self.gains([self.part(direct, date(2015, 3, 2)), self.part("fusioniert", date(2014, 1, 1), cost=900)])
        self.assertEqual(found, {direct: (R(400), False), "fusioniert": (R(0), True)})


if __name__ == "__main__":
    unittest.main()
