"""Kachel Rendite im Dashboard (Nutzerauftrag 20. Dezember 2026): IZF, TTWR und Wertzuwachs je Jahr.

Grundlage sind die Kapitalmonate und Monatsrenditen der Monatsrechnung (dieselben Werte wie Reiter Kapital und
Rendite). Der IZF wird mit Dezimalarithmetik per Bisektion bestimmt (keine Gleitkommazahlen) und als exakter Bruch des
auf zehn Nachkommastellen gerundeten Ergebnisses geliefert. Fehlende Werte bleiben None (nie 0)."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, localcontext

from portman_v10.application.contracts import (CapitalOverview, CumulativeReturn, PortfolioReturns, ReturnMetrics,
                                               ReturnYear)
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
ONE = RationalAmount(1)
_PRECISION = 34
_STEPS = 80
_DAYS_PER_YEAR = 365


def _decimal(value: RationalAmount) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _rational(value: Decimal) -> RationalAmount:
    return RationalAmount.from_decimal(format(value.quantize(Decimal("1e-10")), "f"))


def annualized(ratio: RationalAmount | None, days: int) -> RationalAmount | None:
    """(1 + r)^(365 / Tage) − 1; None ohne Rendite, ohne Laufzeit oder bei Totalverlust."""
    if ratio is None or days <= 0 or not ZERO < ratio + ONE:
        return None
    with localcontext() as context:
        context.prec = _PRECISION
        growth = _decimal(ratio + ONE)
        return _rational((growth.ln() * Decimal(_DAYS_PER_YEAR) / Decimal(days)).exp() - 1)


def internal_rate(flows: list[tuple[date, RationalAmount]], end_day: date, end_value: RationalAmount) -> RationalAmount | None:
    """Interner Zinsfuß p. a.: Summe der auf end_day aufgezinsten Einzahlungen (flows, positiv = Zufluss ins Depot)
    gleich end_value. None, wenn im Bereich −99,99 % bis +1000 % kein Vorzeichenwechsel liegt."""
    if not flows:
        return None
    with localcontext() as context:
        context.prec = _PRECISION
        terms = [(_decimal(amount), Decimal((end_day - day).days) / Decimal(_DAYS_PER_YEAR)) for day, amount in flows]
        target = _decimal(end_value)

        def excess(rate: Decimal) -> Decimal:
            log = (1 + rate).ln()
            return sum(((amount * (log * years).exp()) for amount, years in terms), Decimal(0)) - target

        low, high = Decimal("-0.9999"), Decimal(10)
        low_value, high_value = excess(low), excess(high)
        if low_value == 0:
            return _rational(low)
        if (low_value < 0) == (high_value < 0):
            return None
        for _ in range(_STEPS):
            middle = (low + high) / 2
            value = excess(middle)
            if value == 0:
                return _rational(middle)
            if (value < 0) == (low_value < 0):
                low, low_value = middle, value
            else:
                high = middle
        return _rational((low + high) / 2)


def _midpoint(start: date, end: date) -> date:
    return start + timedelta(days=(end - start).days // 2)


def _flow(month) -> RationalAmount | None:
    parts = (month.buys, month.sells, month.transfers_in, month.transfers_out)
    if any(part is None for part in parts):
        return None
    return month.buys - month.sells + month.transfers_in - month.transfers_out


def _window_start(returns: PortfolioReturns, earliest: date, as_of: date) -> date | None:
    """Erster Monatsanfang ab earliest, vor dem der Depotwert bewertet ist (oder kein Bestand war) und ab dem jede
    Kapitalbewegung bis zum Stichtag einen Wert hat; None, wenn es keinen gibt."""
    months = [month for month in returns.capital if month.period_end <= as_of]
    start = None
    for index in range(len(months) - 1, -1, -1):
        month = months[index]
        if month.period_start < earliest or _flow(month) is None:
            break
        previous = months[index - 1].value_end if index else returns.opening_value
        if previous is not None:
            start = month.period_start
    return start


def return_metrics(returns: PortfolioReturns, capital: CapitalOverview | None, cumulative: CumulativeReturn | None,
                   as_of: date) -> ReturnMetrics | None:
    """Gemeinsamer Zeitraum für IZF und TTWR: innerhalb der lückenlosen Monatsrenditen (ohne sie: seit dem ersten
    Kapitalmonat) ab dem ersten Monat mit bewertetem Anfangswert und bewerteten Kapitalbewegungen."""
    if capital is None:
        return None
    earliest = cumulative.since if cumulative is not None else capital.months[0].period_start
    since = _window_start(returns, earliest, as_of)
    changes = {year.year: year.change for year in capital.years}
    years = tuple(ReturnYear(period.period_start.year, period.ratio, period.status, changes.get(period.period_start.year))
                  for period in returns.years
                  if period.status != "empty" or period.period_start.year in changes)
    if since is None:
        return ReturnMetrics(earliest, as_of, None, None, None, None, None,
                             "Kapitalbewegung oder Depotwert ohne Bewertung", None, None, years)
    before = [month for month in returns.capital if month.period_end < since]
    start_value = before[-1].value_end if before else returns.opening_value
    window = [month for month in returns.capital if since <= month.period_start and month.period_end <= as_of]
    until, end_value = window[-1].period_end, window[-1].value_end
    flows = [(since - timedelta(days=1), start_value)] if start_value != ZERO else []
    net_flow = ZERO
    for month in window:
        net = _flow(month)
        net_flow = net_flow + net
        if net != ZERO:
            flows.append((_midpoint(month.period_start, month.period_end), net))
    irr, note = None, None
    if end_value is None:
        note = "Depotwert am Stichtag ohne Bewertung"
    else:
        irr = internal_rate(flows, until, end_value)
        note = None if irr is not None else "Kein Zinsfuß bestimmbar"
    ttwr = None
    if cumulative is not None:
        growth = ONE
        for month in returns.months:
            if since <= month.period_start and month.period_end <= until and month.status != "empty":
                growth = growth * (ONE + month.ratio)
        ttwr = growth - ONE
    ttwr_annual = annualized(ttwr, (until - since).days + 1)
    gain = end_value - start_value - net_flow if end_value is not None else None
    return ReturnMetrics(since, until, start_value, end_value, net_flow, gain, irr, note, ttwr, ttwr_annual, years)
