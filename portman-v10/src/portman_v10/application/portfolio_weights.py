"""Gewichtung des Depotbestands (Nutzerauftrag 8. Dezember 2026, Seite „Portfolioanalyse“).

Anteil = Kurswert der Gruppe ÷ Summe aller bewerteten Kurswerte, exakt als Bruch. Kurswerte wie in den Bestandssummen
mit berechneten Werten (Report, sonst Kurs-API bzw. letzte Abrechnung; ``depot_totals._with_calculated``). Nur
Kurswerte in der Bezugswährung zählen; Positionen ohne Kurswert oder in anderer Währung werden nicht geschätzt,
sondern als „nicht bewertet“ genannt.
"""
from dataclasses import dataclass
from typing import Callable

from portman_v10.application.contracts import DepotHolding
from portman_v10.application.depot_totals import _with_calculated
from portman_v10.domain.rational import RationalAmount


@dataclass(frozen=True, slots=True)
class WeightEntry:
    key: str
    amount: RationalAmount
    ratio: RationalAmount
    holding_count: int
    calculated_count: int


@dataclass(frozen=True, slots=True)
class WeightBreakdown:
    currency: str
    total: RationalAmount
    entries: tuple[WeightEntry, ...]          # absteigend nach Kurswert, bei Gleichstand nach Schlüssel
    unvalued_instrument_ids: tuple[str, ...]  # ohne Kurswert in der Bezugswährung
    holding_count: int


def portfolio_weights(holdings: tuple[DepotHolding, ...], group_key: Callable[[DepotHolding], str],
                      currency: str = "EUR") -> WeightBreakdown:
    groups: dict[str, list] = {}
    unvalued = []
    for holding in holdings:
        counted: dict = {}
        valued = _with_calculated(holding, counted)
        if valued.market_value is None or valued.market_value_currency != currency:
            unvalued.append(holding.instrument_id)
            continue
        amount = RationalAmount.from_decimal(valued.market_value.text)
        entry = groups.setdefault(group_key(holding), [RationalAmount(0), 0, 0])
        entry[0] = entry[0] + amount
        entry[1] += 1
        entry[2] += 1 if counted.get(("market_value", currency)) else 0
    total = sum((value[0] for value in groups.values()), RationalAmount(0))
    entries = sorted((WeightEntry(key, value[0], value[0] / total if total.numerator else RationalAmount(0), value[1], value[2])
                      for key, value in sorted(groups.items())), key=lambda item: item.amount, reverse=True)  # stabil
    entries = tuple(entries)
    return WeightBreakdown(currency, total, entries, tuple(dict.fromkeys(unvalued)), len(holdings))
