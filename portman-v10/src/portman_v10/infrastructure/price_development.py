"""Kurse für Kursentwicklung (V10-429) und Volatilität (V10-435), nur lesend und ohne Netzabruf.

Anfangskurs: Schlusskurs aus dem lokalen Kurscache (splitbereinigt, in EUR). Endkurs: letzter gespeicherter Kurs der
Portman-Datenbank; ist der Kurscache neuer, dessen Schlusskurs."""
from __future__ import annotations

from contextlib import closing
from datetime import date, timedelta

from portman_v10.application.price_development import (
    END_LOOKBACK_DAYS, START_LOOKBACK_DAYS, PriceDevelopment, months_before, price_development)
from portman_v10.domain.rational import RationalAmount


def build_price_developments(service, as_of: date, periods: tuple[int, ...],
                             instrument_ids: tuple[str, ...]) -> dict[str, dict[int, PriceDevelopment]]:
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
    result = {}
    with CachedCloses(service.store.path.parent, splits) as closes:
        for instrument in service.store.get_instruments(instrument_ids):
            key = instrument.instrument_id
            newest = closes.last(instrument, as_of, END_LOOKBACK_DAYS, as_of)
            end = ends.get(key)
            if newest is not None and (end is None or end[0] < newest[0]):
                end = newest
            result[key] = {months: price_development(
                as_of, months, closes.last(instrument, months_before(as_of, months), START_LOOKBACK_DAYS, as_of), end,
                newest[1] if newest else None) for months in periods}
    return {key: result.get(key) or {months: price_development(as_of, months, None, ends.get(key)) for months in periods}
            for key in instrument_ids}


def build_volatilities(service, as_of: date, instrument_ids: tuple[str, ...]) -> dict:
    from portman_v10.application.volatility import END_LOOKBACK_DAYS as LATEST, MONTHS, price_volatility
    from portman_v10.infrastructure.cached_closes import CachedCloses

    start = months_before(as_of, MONTHS) - timedelta(days=LATEST)
    with CachedCloses(service.store.path.parent, None) as closes:
        return {instrument.instrument_id: price_volatility(as_of, closes.adjusted(instrument, start, as_of))
                for instrument in service.store.get_instruments(instrument_ids)}


__all__ = ["build_price_developments", "build_volatilities"]
