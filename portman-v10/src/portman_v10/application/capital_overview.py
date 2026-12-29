"""Reiter Kapital (Nutzerwunsch 9. Dezember 2026: Berechnungen in den Kern): Kennzahlen, Kapitalfluss und Jahreszeilen
aus den Kapitalmonaten von ``get_period_returns``. Exakte Bruchwerte; fehlende Werte bleiben None (nie 0)."""
from __future__ import annotations

from datetime import date

from portman_v10.application.contracts import CapitalFlowPeriod, CapitalMonth, CapitalOverview, CapitalYear, PortfolioReturns
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)


def _nonzero(value) -> bool:
    return value is not None and value != ZERO


def _total(items, name):
    values = [getattr(item, name) for item in items]
    return None if any(value is None for value in values) else sum(values, ZERO)


def _flows(items: list[CapitalMonth]):
    buys, sells = _total(items, "buys"), _total(items, "sells")
    transfers_in, transfers_out = _total(items, "transfers_in"), _total(items, "transfers_out")
    inflow = None if buys is None or transfers_in is None else buys + transfers_in
    outflow = None if sells is None or transfers_out is None else sells + transfers_out
    return buys, sells, transfers_in, transfers_out, inflow, outflow


def capital_overview(returns: PortfolioReturns) -> CapitalOverview | None:
    """None, wenn kein Monat Bestand oder Bewegung hat. Netto 12 Monate über die letzten zwölf angezeigten Monate."""
    months = [month for month in returns.capital
              if month.unvalued_moves or month.value_end is None or any(_nonzero(value) for value in (
                  month.value_end, month.invested, month.buys, month.sells, month.transfers_in, month.transfers_out))]
    if not months:
        return None
    last = months[-1]
    gain = last.value_end - last.invested if last.value_end is not None and last.invested is not None else None
    gain_ratio = gain / last.invested if gain is not None and ZERO < last.invested else None
    net_12, net_12_partial = ZERO, False
    for month in months[-12:]:
        parts = (month.buys, month.sells, month.transfers_in, month.transfers_out)
        if any(part is None for part in parts):
            net_12_partial = True
            continue
        net_12 = net_12 + month.buys - month.sells + month.transfers_in - month.transfers_out
    by_year: dict[int, list[CapitalMonth]] = {}
    for month in months:
        by_year.setdefault(month.period_start.year, []).append(month)
    month_flows = tuple(CapitalFlowPeriod(month.period_start, *_flows([month])[4:]) for month in months)
    year_flows, years = [], []
    for year, items in by_year.items():
        buys, sells, transfers_in, transfers_out, inflow, outflow = _flows(items)
        year_flows.append(CapitalFlowPeriod(date(year, 1, 1), inflow, outflow))
        end, first = items[-1], items[0]
        net = None if inflow is None or outflow is None else inflow - outflow
        # Depotwert vor dem ersten Monat des Jahres: letzter Kapitalmonat davor (ohne Vormonat: kein Bestand = 0).
        before = [month for month in returns.capital if month.period_end < first.period_start]
        start_value = before[-1].value_end if before else returns.opening_value
        change = (end.value_end - start_value - net
                  if end.value_end is not None and start_value is not None and net is not None else None)
        years.append(CapitalYear(year, buys, sells, transfers_in, transfers_out, net, end.value_end, change))
    return CapitalOverview(returns.currency, returns.data_revision, tuple(months), last.value_end, last.invested,
                           last.unvalued_moves, gain, gain_ratio, net_12, net_12_partial, month_flows, tuple(year_flows),
                           tuple(years))


def capital_net_grid(overview: CapitalOverview) -> tuple[tuple[int, tuple, RationalAmount | None], ...]:
    """Raster des Reiters Kapital (Nutzerauftrag 21.12.2026): Netto-Zufluss (Zufluss − Abfluss) je Jahr und Monat, neuestes
    Jahr zuerst. Je Jahr (Jahr, zwölf Monatswerte, Jahressumme); Monatswert False = Monat ohne Bestand (nicht angezeigt),
    None = Bewegung ohne Wert (unvollständig, nie 0). Jahressumme wie die Jahreszeile (CapitalYear.net)."""
    cells: dict[int, dict[int, RationalAmount | None]] = {}
    for flow in overview.month_flows:
        net = None if flow.inflow is None or flow.outflow is None else flow.inflow - flow.outflow
        cells.setdefault(flow.label_start.year, {})[flow.label_start.month] = net
    totals = {row.year: row.net for row in overview.years}
    return tuple((year, tuple(cells[year].get(month, False) for month in range(1, 13)), totals.get(year))
                 for year in sorted(cells, reverse=True))
