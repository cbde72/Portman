"""Watchlist (V10-461): beobachtete Wertpapiere ohne Bestand. Sie zählen in keiner Summe und keiner Rendite mit.

Gedachte Stückzahlen (V10-463) wirken nur in ``plan_weighting``: Gewichtung, als wären die Papiere zusätzlich gekauft."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal

from portman_v10.application.contracts import PortfolioWeighting, WeightDimension, WeightGroup
from portman_v10.application.price_development import END_LOOKBACK_DAYS, PERIODS, START_LOOKBACK_DAYS, PriceDevelopment, months_before, price_development
from portman_v10.application.volatility import PriceVolatility, price_volatility
from portman_v10.domain.identifiers import isin_checksum_valid
from portman_v10.domain.rational import RationalAmount

MAX_ITEMS = 50
MAX_NAME = 120
KEY_PREFIX = "watch:"        # Kennung in gemeinsamen Auswertungen, unterscheidbar von gehaltenen Wertpapieren
PLAN_DEPOT = "watch"          # Schlüssel der gedachten Käufe in der Gewichtung nach Depot
KINDS = ("stock", "ETF", "fund", "etc", "bond", "certificate", "crypto")
UNKNOWN = "unbekannt"         # wie in der Gewichtung: ohne Anlageklasse bzw. Kurswährung
ZERO = RationalAmount(0)
PAYOUT_GAP = RationalAmount(1, 1000)       # darunter ist der Abstand nur Rundung der Kursquelle


@dataclass(frozen=True, slots=True)
class WatchItem:
    isin: str
    name: str
    added: date
    quantity: RationalAmount | None = None    # gedachte Stückzahl
    kind: str | None = None                   # Anlageklasse; None = aus den Stammdaten, sonst unbekannt
    positions: int | None = None              # Fonds: Zahl der Positionen beim Kursserver, 0 = keine Liste; None = kein Fonds oder unbekannt

    @property
    def key(self) -> str:
        return KEY_PREFIX + self.isin

    @property
    def asset_class(self) -> str | None:
        """Gewählte Anlageklasse; ohne Auswahl macht die Auskunft des Kursservers das Papier zum ETF."""
        return self.kind or ("ETF" if self.positions is not None else None)

    def problem(self) -> str | None:
        if not isin_checksum_valid(self.isin):
            return "Diese ISIN ist ungültig. Sie hat zwölf Stellen, zum Beispiel US0378331005."
        if not self.name.strip() or len(self.name) > MAX_NAME:
            return f"Der Name fehlt oder ist länger als {MAX_NAME} Zeichen."
        if self.quantity is not None and not ZERO < self.quantity:
            return "Die Stückzahl muss über 0 liegen."
        if self.kind is not None and self.kind not in KINDS:
            return "Diese Anlageklasse gibt es nicht."
        return None


@dataclass(frozen=True, slots=True)
class WatchRow:
    item: WatchItem
    price: RationalAmount | None               # letzter Schlusskurs in EUR
    day: date | None
    developments: dict[int, PriceDevelopment]  # je Zeitraum in Monaten, mit Ausschüttungen
    volatility: PriceVolatility
    value: RationalAmount | None = None        # gedachte Stückzahl × Kurs
    currency: str | None = None                # Kurswährung
    price_only: dict[int, PriceDevelopment] = field(default_factory=dict)  # je Zeitraum nur der Kurs, ohne Ausschüttungen

    @property
    def distributing(self) -> bool:
        """Ausschüttungen im betrachteten Zeitraum: Der bereinigte Wert liegt dann über der reinen Kursentwicklung."""
        return any(self.price_only[months].ratio is not None and full.ratio is not None and PAYOUT_GAP < full.ratio - self.price_only[months].ratio
                   for months, full in self.developments.items() if months in self.price_only)


def _last(rows: list[tuple[date, Decimal]], until: date, days: int) -> tuple[date, RationalAmount] | None:
    found = next((row for row in reversed(rows) if row[0] <= until), None)
    if found is None or found[0] < until - timedelta(days=days):
        return None
    return found[0], RationalAmount.from_decimal(format(found[1], "f"))


def watch_row(item: WatchItem, as_of: date, closes: list[tuple[date, Decimal]], adjusted: list[tuple[date, Decimal]],
              currency: str | None = None) -> WatchRow:
    """``closes``: Schlusskurse, ``adjusted``: um Splits und Ausschüttungen bereinigt; beide in EUR und aufsteigend."""
    quote = _last(closes, as_of, END_LOOKBACK_DAYS)
    price = quote[1] if quote else None

    # Zum jüngsten Schlusskurs fehlt der bereinigte Kurs oft noch: Beide Werte gelten für dieselben Tage.
    closed, corrected = {day for day, _value in closes}, {day for day, _value in adjusted}

    def developments(rows, days) -> dict[int, PriceDevelopment]:
        rows = [row for row in rows if row[0] in days]
        last = _last(rows, as_of, END_LOOKBACK_DAYS)
        return {months: price_development(as_of, months, _last(rows, months_before(as_of, months), START_LOOKBACK_DAYS), last) for months in PERIODS}
    return WatchRow(item, price, quote[0] if quote else None, developments(adjusted, closed),
                    price_volatility(as_of, adjusted),
                    price * item.quantity if price is not None and item.quantity is not None else None, currency, developments(closes, corrected))


@dataclass(frozen=True, slots=True)
class PlannedSecurity:
    """Stammdaten eines nicht erfassten Wertpapiers, soweit Gewichtung und X-Ray sie brauchen."""
    instrument_id: str
    name: str
    isin: str
    asset_type: str
    identifiers: tuple = ()


@dataclass(frozen=True, slots=True)
class PlannedPosition:
    instrument_id: str
    current_quantity: RationalAmount | None


@dataclass(frozen=True, slots=True)
class PlannedHoldings:
    combined: tuple


@dataclass(frozen=True, slots=True)
class PlanChange:
    row: WatchRow
    key: str                    # Wertpapier in der Gewichtung
    before: RationalAmount      # Anteil ohne die gedachten Käufe
    after: RationalAmount


@dataclass(frozen=True, slots=True)
class PlanClass:
    key: str
    before: RationalAmount
    after: RationalAmount


@dataclass(frozen=True, slots=True)
class WatchPlan:
    weighting: PortfolioWeighting
    masters: dict
    added: RationalAmount
    changes: tuple[PlanChange, ...]
    classes: tuple[PlanClass, ...]
    skipped: tuple[str, ...]    # Stückzahl eingetragen, aber kein aktueller Kurs

    def holdings(self, actual) -> PlannedHoldings:
        """Bestand je Wertpapier einschließlich der gedachten Stücke; eine unbekannte Stückzahl bleibt unbekannt."""
        quantities = {item.instrument_id: item.current_quantity for item in actual.combined}
        for change in self.changes:
            held = quantities.get(change.key, ZERO)
            quantities[change.key] = held + change.row.item.quantity if held is not None else None
        return PlannedHoldings(tuple(PlannedPosition(key, value) for key, value in quantities.items()))


def _with_additions(dimension: WeightDimension, additions: list[tuple[str, RationalAmount]], slots: int) -> WeightDimension:
    amounts = {group.key: [group.amount, group.holding_count, group.calculated_count] for group in dimension.groups}
    for key, value in additions:
        entry = amounts.setdefault(key, [ZERO, 0, 0])
        entry[0], entry[1] = entry[0] + value, entry[1] + 1
    total = sum((entry[0] for entry in amounts.values()), ZERO)
    groups = tuple(sorted((WeightGroup(key, amount, amount / total if total.numerator else ZERO, count, calculated)
                           for key, (amount, count, calculated) in sorted(amounts.items())), key=lambda group: group.amount, reverse=True))
    rest = groups[slots:]
    return replace(dimension, total=total, groups=groups, other_ratio=sum((group.ratio for group in rest), ZERO) if rest else None, other_count=len(rest))


def plan_weighting(weighting: PortfolioWeighting, masters: dict, rows: tuple[WatchRow, ...], slots: int) -> WatchPlan | None:
    """Gewichtung mit den gedachten Käufen; None ohne eingetragene Stückzahl. Die übergebene Gewichtung bleibt unverändert."""
    planned = [row for row in rows if row.item.quantity is not None]
    if not planned:
        return None
    before = {dimension.key: {group.key: group.ratio for group in dimension.groups} for dimension in weighting.dimensions}
    known = {master.isin: key for key, master in masters.items() if master.isin}
    known.update((masters[key].isin, key) for key in before["asset"] if key in masters and masters[key].isin)   # Bestand hat Vorrang
    masters, additions, valued = dict(masters), {"asset": [], "klasse": [], "depot": [], "waehrung": []}, []
    for row in planned:
        if row.value is None:
            continue
        key = known.get(row.item.isin)
        if key is None:
            key = row.item.key
            masters[key] = PlannedSecurity(key, row.item.name, row.item.isin, row.item.asset_class or UNKNOWN)
        additions["asset"].append((key, row.value))
        additions["klasse"].append((masters[key].asset_type or row.item.asset_class or UNKNOWN, row.value))
        additions["depot"].append((PLAN_DEPOT, row.value))
        additions["waehrung"].append((row.currency or UNKNOWN, row.value))
        valued.append((row, key))
    result = replace(weighting, dimensions=tuple(_with_additions(dimension, additions[dimension.key], slots) for dimension in weighting.dimensions))
    after = {dimension.key: {group.key: group.ratio for group in dimension.groups} for dimension in result.dimensions}
    return WatchPlan(
        result, masters, sum((row.value for row, _key in valued), ZERO),
        tuple(PlanChange(row, key, before["asset"].get(key, ZERO), after["asset"][key]) for row, key in valued),
        tuple(PlanClass(key, before["klasse"].get(key, ZERO), ratio) for key, ratio in after["klasse"].items()),
        tuple(row.item.name for row in planned if row.value is None))


__all__ = ["KEY_PREFIX", "KINDS", "MAX_ITEMS", "PLAN_DEPOT", "WatchItem", "WatchPlan", "WatchRow", "plan_weighting", "watch_row"]
