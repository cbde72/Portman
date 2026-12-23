"""Einheitskurse anhand belegter Splits auf die Stückbasis eines Stichtags umrechnen."""
from datetime import date

from portman_v10.domain.rational import RationalAmount


ZERO = RationalAmount(0)
ONE = RationalAmount(1)


class SplitPriceAdjuster:
    def __init__(self, connection):
        legs = {}
        for row in connection.execute(
                "SELECT p.instrument_id,p.effective_date,p.account_id,e.event_id,p.quantity_decimal "
                "FROM events e JOIN positions p ON p.event_id=e.event_id "
                "WHERE e.kind IN ('capital_split','capital_reverse_split') "
                "AND p.instrument_id IS NOT NULL AND p.quantity_decimal IS NOT NULL"):
            instrument, day, account, event, quantity = row
            legs.setdefault((instrument, day, account, event), []).append(RationalAmount.from_decimal(quantity))
        accounts = {}
        for (instrument, day, account, _event), quantities in legs.items():
            old = sum((ZERO - value for value in quantities if value < ZERO), ZERO)
            new = sum((value for value in quantities if ZERO < value), ZERO)
            ratio = new / old if ZERO < old and ZERO < new else None
            key = (instrument, date.fromisoformat(day), account)
            previous = accounts.get(key, ONE)
            accounts[key] = previous * ratio if previous is not None and ratio is not None else None
        by_day = {}
        for (instrument, day, _account), ratio in accounts.items():
            by_day.setdefault((instrument, day), set()).add(ratio)
        self._steps = {}
        for (instrument, day), ratios in sorted(by_day.items()):
            self._steps.setdefault(instrument, []).append((day, next(iter(ratios)) if len(ratios) == 1 else None))

    def steps(self, instrument_id):
        return tuple(self._steps.get(instrument_id, ()))

    def adjust(self, instrument_id, price, price_day, valuation_day):
        if price is None:
            return None
        factor = ONE
        earlier, later = sorted((price_day, valuation_day))
        for day, ratio in self.steps(instrument_id):
            if earlier < day <= later:
                if ratio is None:
                    return None
                factor = factor * ratio
        return price / factor if price_day <= valuation_day else price * factor
