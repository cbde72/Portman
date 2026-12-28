"""Kurse für die Kursentwicklung (V10-429), nur lesend und ohne Netzabruf.

Anfangskurs: Schlusskurs aus dem lokalen Kurscache (splitbereinigt, in EUR). Endkurs: letzter gespeicherter Kurs der
Portman-Datenbank; ist der Kurscache neuer, dessen Schlusskurs."""
from __future__ import annotations

from contextlib import closing
from datetime import date

from portman_v10.application.price_development import (
    END_LOOKBACK_DAYS, START_LOOKBACK_DAYS, PriceDevelopment, price_development, years_before)
from portman_v10.domain.rational import RationalAmount


def build_price_developments(service, as_of: date, years: int, instrument_ids: tuple[str, ...]) -> dict[str, PriceDevelopment]:
    from portman_v10.infrastructure.cached_closes import CachedCloses
    from portman_v10.infrastructure.performance_bridge import _PriceBook, _RateBook
    from portman_v10.infrastructure.split_prices import SplitPriceAdjuster

    ends: dict[str, tuple[date, RationalAmount]] = {}
    with closing(service.store.connect()) as connection:
        prices, rates, splits = _PriceBook(connection), _RateBook(connection), SplitPriceAdjuster(connection)
        for instrument_id in instrument_ids:
            price = prices.adjust_for_date(instrument_id, prices.at(instrument_id, as_of), as_of)
            if price is None or (as_of - price.day).days > END_LOOKBACK_DAYS:
                continue
            value = rates.convert(price.price, price.currency, "EUR", price.day)
            if value is not None:
                ends[instrument_id] = (price.day, value)
    result, target = {}, years_before(as_of, years)
    with CachedCloses(service.store.path.parent, splits) as closes:
        for instrument in service.store.get_instruments(instrument_ids):
            key = instrument.instrument_id
            start = closes.last(instrument, target, START_LOOKBACK_DAYS, as_of)
            newest = closes.last(instrument, as_of, END_LOOKBACK_DAYS, as_of)
            end = ends.get(key)
            if newest is not None and (end is None or end[0] < newest[0]):
                end = newest
            result[key] = price_development(as_of, years, start, end, newest[1] if newest else None)
    return {key: result.get(key) or price_development(as_of, years, None, ends.get(key)) for key in instrument_ids}


__all__ = ["build_price_developments"]
