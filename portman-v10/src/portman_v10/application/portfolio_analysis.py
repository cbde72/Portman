"""Portfolioanalyse und Dashboard (Nutzerregel 9. Dezember 2026: in der Weboberfläche wird nichts berechnet).

Gewichtung je Dimension, Performance Map und die Dashboard-Werte aus Monatsrechnung und Brücke. Exakte Bruchwerte;
fehlende Werte bleiben None (nie 0). Namen und Beschriftungen ergänzt die Oberfläche."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from portman_v10.application.capital_overview import capital_overview
from portman_v10.application.contracts import (ApplicationError, CumulativeReturn, DashboardReturns, DepotHolding, DepotHoldings,
                                               Drawdown,
                                               PerformanceMap, PerformanceMapGroup, PerformanceMapTile,
                                               PortfolioReturns, PortfolioWeighting, WeightDimension, WeightGroup)
from portman_v10.application.portfolio_weights import portfolio_weights
from portman_v10.application.return_metrics import return_metrics
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
ONE = RationalAmount(1)
UNKNOWN_CLASS = "unbekannt"


def asset_types(list_page) -> dict[str, str | None]:
    """Anlageklasse je Wertpapier über den stabilen Cursor von list_instruments (Stammdaten sind klein)."""
    types, cursor = {}, None
    while True:
        page = list_page(cursor, 500)
        types.update((item.instrument_id, item.asset_type) for item in page.items)
        cursor = page.next_cursor
        if cursor is None:
            return types


def _open(holdings: DepotHoldings) -> tuple[DepotHolding, ...]:
    """Offene Positionen: unbekannter Bestand bleibt sichtbar, bekannter Bestand 0 entfällt."""
    return tuple(item for item in holdings.items if item.current_quantity is None or item.current_quantity.numerator)


def _asset_class(asset_types: dict[str, str | None]):
    return lambda item: asset_types.get(item.instrument_id) or UNKNOWN_CLASS


def _price_currency(item: DepotHolding) -> str:
    """Kurswährung: API-Kurs, sonst Report, sonst letzte Abrechnung (nicht die Währung der Fondsbestandteile)."""
    return item.api_price_currency or item.price_currency or item.last_trade_price_currency or UNKNOWN_CLASS


def portfolio_weighting(holdings: DepotHoldings, asset_types: dict[str, str | None], currency: str = "EUR",
                        slots: int = 8, account_ids: tuple[str, ...] = ()) -> PortfolioWeighting:
    items = _open(holdings)
    keys = (("asset", lambda item: item.instrument_id), ("klasse", _asset_class(asset_types)),
            ("depot", lambda item: item.account_id), ("waehrung", _price_currency))
    dimensions = []
    for key, group_key in keys:
        weights = portfolio_weights(items, group_key, currency)
        rest = weights.entries[slots:]
        dimensions.append(WeightDimension(
            key, weights.total,
            tuple(WeightGroup(entry.key, entry.amount, entry.ratio, entry.holding_count, entry.calculated_count)
                  for entry in weights.entries),
            sum((entry.ratio for entry in rest), ZERO) if rest else None, len(rest),
            sum(entry.calculated_count for entry in weights.entries), weights.unvalued_instrument_ids))
    classes = {asset_types.get(item.instrument_id) or UNKNOWN_CLASS for item in items}
    return PortfolioWeighting(holdings.as_of, currency, holdings.data_revision, tuple(dimensions), len(classes),
                              tuple(sorted(account_ids)))


def with_slots(dimension: WeightDimension, slots: int) -> WeightDimension:
    """Dieselbe Gewichtung mit anderer Zahl einzeln gezeigter Gruppen; „Sonstige“ umfasst den Rest (V10-490)."""
    rest = dimension.groups[slots:]
    return replace(dimension, other_ratio=sum((group.ratio for group in rest), ZERO) if rest else None, other_count=len(rest))


def performance_map(holdings: DepotHoldings, asset_types: dict[str, str | None], currency: str = "EUR") -> PerformanceMap:
    items = _open(holdings)
    changes: dict[str, tuple] = {}
    for item in items:
        if item.api_day_change_ratio is not None:
            changes.setdefault(item.instrument_id, (item.api_day_change_ratio, item.api_price_date,
                                                    item.api_previous_price_date))
    weights = portfolio_weights(items, lambda item: item.instrument_id, currency)
    classes: dict[str, list[PerformanceMapTile]] = {}
    for entry in weights.entries:
        ratio, price_date, previous = changes.get(entry.key, (None, None, None))
        classes.setdefault(asset_types.get(entry.key) or UNKNOWN_CLASS, []).append(
            PerformanceMapTile(entry.key, entry.amount, ratio, price_date, previous))
    groups = [PerformanceMapGroup(key, sum((tile.amount for tile in tiles), ZERO), tuple(tiles))
              for key, tiles in classes.items()]
    groups.sort(key=lambda group: group.amount, reverse=True)  # stabil: bei Gleichstand Reihenfolge der Wertpapiere
    return PerformanceMap(holdings.as_of, currency, holdings.data_revision, tuple(groups),
                          sum(1 for group in groups for tile in group.tiles if tile.day_change_ratio is None),
                          len(weights.unvalued_instrument_ids))


def _monthly_ratio(month, include_income: bool):
    if include_income:
        return month.ratio
    if month.ratio_without_income is not None:
        return month.ratio_without_income
    gain = month.gain_without_income
    return gain / month.capital if month.ratio is not None and gain is not None and month.capital is not None and ZERO < month.capital else None


def cumulative_return(returns: PortfolioReturns, *, include_income: bool = True) -> CumulativeReturn | None:
    """Letzte lückenlose Folge bekannter Monate, verkettet: (1 + r1)(1 + r2)… − 1."""
    run = []
    for month in reversed([month for month in returns.months if month.status != "empty"]):
        ratio = _monthly_ratio(month, include_income)
        if ratio is None:
            break
        run.append((month, ratio))
    if not run:
        return None
    run.reverse()
    since = run[0][0].period_start
    growth, points = ONE, [(since, ZERO)]
    for month, ratio in run:
        growth = growth * (ONE + ratio)
        points.append((month.period_end + timedelta(days=1), growth - ONE))
    return CumulativeReturn(since, tuple(points), growth - ONE,
                            sum(1 for month, _ratio in run if month.status == "partial"))


def simple_cumulative_return(returns: PortfolioReturns, *, include_income: bool = True) -> CumulativeReturn | None:
    """Kumulierter Erfolg geteilt durch Anfangswert plus Netto-Kapitalzuflüsse seit Beginn der lückenlosen Folge."""
    capitals = {month.period_start: month for month in returns.capital}
    run = []
    for month in reversed(returns.months):
        if month.status == "empty":
            continue
        capital = capitals.get(month.period_start)
        gain = month.gain if include_income else month.gain_without_income
        if month.ratio is None or gain is None or capital is None:
            break
        flows = (capital.buys, capital.sells, capital.transfers_in, capital.transfers_out)
        if any(flow is None for flow in flows):
            break
        run.append((month, gain, capital.buys - capital.sells + capital.transfers_in - capital.transfers_out))
    run.reverse()
    values_before = {month.period_end + timedelta(days=1): month.value_end for month in returns.capital}
    if returns.capital:
        values_before[returns.capital[0].period_start] = returns.opening_value
    points, since, gain_total, invested, partial = [], None, ZERO, ZERO, 0
    for month, gain, flow in run:
        if since is None:
            beginning = values_before.get(month.period_start)
            if beginning is None:
                continue
            since, invested = month.period_start, beginning
            points = [(since, ZERO)]
        invested = invested + flow
        if not ZERO < invested:
            points, since, gain_total, partial = [], None, ZERO, 0
            continue
        gain_total = gain_total + gain
        points.append((month.period_end + timedelta(days=1), gain_total / invested))
        partial += month.status == "partial"
    if not points or len(points) < 2:
        return None
    return CumulativeReturn(since, tuple(points), points[-1][1], partial)


def drawdown(cumulative: CumulativeReturn | None) -> Drawdown | None:
    """Rückgang vom bisherigen Höchststand je Punkt: (1 + r) ÷ (1 + r am Höchststand) − 1. Schwankungen zwischen den
    Punkten (Monats- bzw. Tageswerte) sind nicht enthalten. None, wenn eine Rendite fehlt oder unter −100 % liegt."""
    if cumulative is None or len(cumulative.points) < 2:
        return None
    one = RationalAmount(1)
    wealth = [(day, one + ratio) for day, ratio in cumulative.points]
    if not ZERO < wealth[0][1] or any(value < ZERO for _day, value in wealth):
        return None
    peak_day, peak = wealth[0]
    points, deepest, top, trough, recovered = [], ZERO, peak_day, peak_day, peak_day
    trough_peak = peak
    for day, value in wealth:
        if not value < peak:
            peak_day, peak = day, value
        fall = value / peak - one
        points.append((day, fall))
        if fall < deepest:
            deepest, top, trough, trough_peak, recovered = fall, peak_day, day, peak, None
        elif recovered is None and not value < trough_peak:
            recovered = day
    return Drawdown(tuple(points), deepest, points[-1][1], top, trough, recovered)


def dashboard_returns(returns: PortfolioReturns, holdings_total: RationalAmount | None, bridge_for) -> DashboardReturns:
    """bridge_for(date_from) liefert die Brückenkategorien ab dem Vortag des ersten Kapitalmonats oder wirft
    ApplicationError; der Fehlertext wird übergeben, die übrigen Werte bleiben gültig."""
    capital = capital_overview(returns)
    gain_ratio = bridge = bridge_error = None
    if capital is not None:
        invested = capital.invested
        if holdings_total is not None and invested is not None and ZERO < invested:
            gain_ratio = (holdings_total - invested) / invested
        try:
            bridge = bridge_for(capital.months[0].period_start - timedelta(days=1))
        except ApplicationError as failure:
            bridge_error = failure.message
    cumulative = cumulative_return(returns)
    as_of = returns.capital[-1].period_end if returns.capital else None
    metrics = return_metrics(returns, capital, cumulative, as_of) if as_of is not None else None
    return DashboardReturns(returns.currency, returns.data_revision, capital, gain_ratio, cumulative, bridge, bridge_error,
                            metrics, simple_cumulative_return(returns),
                            simple_cumulative_return(returns, include_income=False),
                            cumulative_return(returns, include_income=False))

