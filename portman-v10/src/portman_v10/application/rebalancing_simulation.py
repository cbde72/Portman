"""V10-452: Rebalancing-Simulator – Verkäufe und Käufe mit FIFO-Gewinn, Verlusttöpfen, Freistellung, Steuer und Gebühren.

Je Steuerbezug (Bank und Inhaber) gilt die Reihenfolge der Bank: Aktienverluste mindern nur Aktiengewinne, danach mindert
der allgemeine Topf alle Gewinne, zuletzt wirkt der Freistellungsauftrag. Gerechnet wird kumuliert über den Plan: Die
Steuer eines Auftrags ist die Änderung der Gesamtsteuer; ein Verlust kann also Steuer früherer Aufträge des Plans zurückholen.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from portman_v10.application.portfolio_check import KNOWN_CLASSES, distribute_new_money
from portman_v10.application.portfolio_health import LotPosition, OpenLot, legacy_uncertain, old_purchase_note, simulate_sale, taxable_gain
from portman_v10.domain.rational import RationalAmount

ZERO, ONE, HUNDRED = RationalAmount(0), RationalAmount(1), RationalAmount(100)
SOLI = RationalAmount(55, 1000)
MAX_TRADES = 60
BASES = ("bausteine", "klassen")
CHURCH_RATES = (Decimal(0), Decimal(8), Decimal(9))


def rational(value: Decimal) -> RationalAmount:
    return RationalAmount.from_decimal(format(value, "f"))


def _low(left, right):
    return left if left < right else right


def _positive(value):
    return value if ZERO < value else ZERO


# Plan ----------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class PlannedTrade:
    side: str                               # verkauf, kauf
    account_id: str
    instrument_id: str
    value: Decimal | None                   # Verkauf: Stück, None = alles; Kauf: Betrag in EUR ohne Gebühr
    fee: Decimal | None = None              # None = nach den Gebührenangaben des Plans


@dataclass(frozen=True, slots=True)
class TaxAssumption:
    """Eigene Angaben je Steuerbezug; None = Stand aus Portman."""

    subject_id: str
    exemption: Decimal | None = None
    stock_pot: Decimal | None = None
    other_pot: Decimal | None = None
    church: Decimal | None = None           # Kirchensteuersatz in Prozent
    entered_on: date | None = None          # Beträge gelten nur für dieses Kalenderjahr; None = Tag nicht erfasst

    def outdated(self, today: date) -> bool:
        return self.entered_on is not None and self.entered_on.year != today.year


@dataclass(frozen=True, slots=True)
class RebalancingPlan:
    trades: tuple[PlannedTrade, ...] = ()
    fee_fixed: Decimal = Decimal(0)
    fee_percent: Decimal = Decimal(0)
    fee_max: Decimal | None = None
    assumptions: tuple[TaxAssumption, ...] = ()
    basis: str = "bausteine"
    threshold: Decimal = Decimal(1)         # Vorschlag: erst ab dieser Abweichung in Prozentpunkten
    min_order: Decimal = Decimal(500)
    max_tax: Decimal | None = None          # Vorschlag: höchstens so viel Steuer
    max_fee_percent: Decimal | None = Decimal(2)    # Vorschlag: höchstens so viel Gebühr je Auftrag in Prozent des Erlöses

    def problem(self) -> str | None:
        amounts = [self.fee_fixed, self.fee_percent, self.threshold, self.min_order,
                   *(value for value in (self.fee_max, self.max_tax, self.max_fee_percent) if value is not None),
                   *(value for trade in self.trades for value in (trade.value, trade.fee) if value is not None),
                   *(value for item in self.assumptions for value in (item.exemption, item.stock_pot, item.other_pot) if value is not None)]
        if any(not value.is_finite() or value < 0 for value in amounts):
            return "Beträge, Stückzahlen und Gebühren dürfen nicht negativ sein."
        if self.fee_percent > 10 or self.threshold > 100:
            return "Die Gebühr darf höchstens 10 % und die Abweichung höchstens 100 Prozentpunkte betragen."
        if self.basis not in BASES:
            return "Unbekannte Zielgrundlage."
        if any(item.church is not None and item.church not in CHURCH_RATES for item in self.assumptions):
            return "Der Kirchensteuersatz ist 0, 8 oder 9 %."
        if len(self.trades) > MAX_TRADES:
            return f"Ein Plan enthält höchstens {MAX_TRADES} Aufträge."
        if any(trade.side not in {"verkauf", "kauf"} or trade.value == 0 or trade.side == "kauf" and trade.value is None for trade in self.trades):
            return "Jeder Kauf braucht einen Betrag, jeder Verkauf eine Stückzahl über 0 oder ein leeres Feld für alles."
        return None

    def fee(self, volume: RationalAmount) -> RationalAmount:
        fee = rational(self.fee_fixed) + volume * rational(self.fee_percent) / HUNDRED
        return _low(fee, rational(self.fee_max)) if self.fee_max is not None else fee


# Steuer je Bank ------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class TaxState:
    subject_id: str
    label: str
    exemption: RationalAmount | None        # noch frei; None = unbekannt, gerechnet wird mit 0
    stock_pot: RationalAmount | None        # Verluste als positiver Betrag
    other_pot: RationalAmount | None
    church: RationalAmount | None           # Satz in Prozent; None = Kirchensteuerpflicht ungeklärt, gerechnet ohne
    next_exemption: RationalAmount | None = None
    own: tuple[str, ...] = ()               # vom Nutzer überschriebene Angaben
    exemption_as_of: date | None = None     # Tag des Bankstands hinter ``exemption``; None = aus Auftrag und Verbräuchen
    bank_pots: tuple[str, ...] = ()         # Töpfe, bei denen der Stand der Bank gilt, weil Portmans eigene Rechnung abweicht oder fehlt

    @property
    def missing(self) -> tuple[str, ...]:
        return tuple(name for name in ("exemption", "stock_pot", "other_pot", "church") if getattr(self, name) is None)


@dataclass(frozen=True, slots=True)
class Settlement:
    base: RationalAmount                    # nach Verlustverrechnung, vor Freistellung
    exemption_used: RationalAmount
    tax: RationalAmount
    stock_pot: RationalAmount               # Stand danach
    other_pot: RationalAmount


def settle(state: TaxState, stock: RationalAmount, other: RationalAmount, exemption: RationalAmount | None = None) -> Settlement:
    """Steuer auf die Summe der steuerpflichtigen Ergebnisse aus Aktien (``stock``) und allem Übrigen (``other``)."""
    exemption = _positive((state.exemption if exemption is None else exemption) or ZERO)
    stock_balance = stock - (state.stock_pot or ZERO)
    other_balance = other - (state.other_pot or ZERO)
    stock_base, stock_pot = _positive(stock_balance), _positive(ZERO - stock_balance)
    other_base, other_pot = _positive(other_balance), _positive(ZERO - other_balance)
    used = _low(stock_base, other_pot)
    base, other_pot = stock_base - used + other_base, other_pot - used
    free = _low(base, exemption)
    church = (state.church or ZERO) / HUNDRED
    capital = (base - free) / (RationalAmount(4) + church)     # § 32d Abs. 1 EStG: die Kirchensteuer mindert die Steuer
    return Settlement(base, free, capital * (ONE + SOLI + church), stock_pot, other_pot)


# Ergebnis ------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class TradeResult:
    trade: PlannedTrade
    quantity: RationalAmount | None
    volume: RationalAmount | None           # Erlös bzw. Kaufbetrag vor Gebühr
    fee: RationalAmount | None
    cost: RationalAmount | None = None      # FIFO-Einstand
    gain: RationalAmount | None = None      # Erlös − Gebühr − Einstand
    advance: RationalAmount = ZERO          # abgezogene Vorabpauschalen
    taxable: RationalAmount | None = None   # nach Vorabpauschalen und Teilfreistellung
    offset: RationalAmount | None = None    # mit Verlusten verrechneter Gewinn
    to_pot: RationalAmount | None = None    # Verlust, der in den Topf geht
    exemption_used: RationalAmount | None = None
    tax: RationalAmount | None = None       # negativ = Erstattung aus früheren Aufträgen des Plans
    net: RationalAmount | None = None       # Zufluss nach Gebühr und Steuer; beim Kauf negativ
    lots: tuple[OpenLot, ...] = ()
    subject_id: str | None = None
    problem: str | None = None
    legacy_gain: RationalAmount = ZERO      # Gewinn bis 31.12.2017 ohne Teilfreistellung
    legacy_open: bool = False               # dieser Gewinn ist unbekannt, die Steuer kann höher sein
    advance_gaps: tuple[int, ...] = ()      # Jahre ohne belegte Vorabpauschale, die Steuer kann niedriger sein
    tax_free: RationalAmount = ZERO         # steuerfreier Gewinn aus Käufen vor 2009
    old_note: str | None = None


@dataclass(frozen=True, slots=True)
class Group:
    """Baustein oder Anlageklasse mit Ziel; ``parts`` ordnet Wertpapiere anteilig zu."""

    key: str
    amount: RationalAmount
    target: RationalAmount


@dataclass(frozen=True, slots=True)
class GroupResult:
    key: str
    before: RationalAmount
    planned: RationalAmount                 # nach Verkäufen und Käufen des Plans
    share: RationalAmount                   # rechnerischer Anteil am übrigen Erlös
    before_weight: RationalAmount | None
    after_weight: RationalAmount | None
    target: RationalAmount


@dataclass(frozen=True, slots=True)
class SubjectResult:
    state: TaxState
    end: Settlement
    next_year_tax: RationalAmount | None    # derselbe Verkauf mit dem Freistellungsauftrag des Folgejahres


@dataclass(frozen=True, slots=True)
class SimulationResult:
    trades: tuple[TradeResult, ...]
    subjects: tuple[SubjectResult, ...]
    groups: tuple[GroupResult, ...]
    proceeds: RationalAmount
    fees: RationalAmount
    gain: RationalAmount
    tax: RationalAmount
    net: RationalAmount                     # Verkäufe nach Gebühren und Steuern
    purchases: RationalAmount               # Käufe einschließlich Gebühren
    left: RationalAmount
    open_count: int                         # Aufträge ohne berechenbares Ergebnis; nicht in den Summen
    next_year_tax: RationalAmount | None


def tax_problem(position: LotPosition, asset_class: str | None) -> str | None:
    if position.price is None:
        return "Kein Kurswert in EUR."
    if asset_class not in KNOWN_CLASSES:
        return "Anlageklasse unbekannt, Steuer nicht berechenbar."
    reason = position.problem or position.tax_note
    if reason is None and any(lot.cost is None for lot in position.lots):
        reason = "Mindestens ein Kaufposten hat keinen Einstand."
    return reason


class _Book:
    """Laufende Ergebnisse je Steuerbezug und schon verkaufte Stücke je Position."""

    def __init__(self, positions, classes, states, subject_of, plan):
        self.positions = {(item.account_id, item.instrument_id): item for item in positions}
        self.classes, self.states, self.subject_of, self.plan = classes, states, subject_of, plan
        self.totals = {key: (ZERO, ZERO) for key in states}
        self.sold: dict = {}

    def sell(self, trade: PlannedTrade, quantity: RationalAmount | None = None) -> TradeResult:
        """Rechnet einen Verkauf auf dem bisherigen Stand, ohne ihn zu übernehmen."""
        key = trade.account_id, trade.instrument_id
        position = self.positions.get(key)
        if position is None:
            return TradeResult(trade, None, None, None, problem="Nicht mehr im Bestand.")
        before = self.sold.get(key, ZERO)
        if quantity is None:
            quantity = rational(trade.value) if trade.value is not None else position.quantity - before
        if not ZERO < quantity or position.quantity < before + quantity:
            return TradeResult(trade, quantity, None, None, problem="Mehr Stück als im Bestand.")
        asset_class = self.classes.get(trade.instrument_id)
        subject_id = self.subject_of[trade.account_id]
        volume = position.price * quantity if position.price is not None else None
        fee = rational(trade.fee) if trade.fee is not None else self.plan.fee(volume) if volume is not None else None
        problem = tax_problem(position, asset_class)
        sale = simulate_sale(position, before + quantity)
        if problem is None and (sale.taxable is None or sale.cost is None):
            problem = "Der FIFO-Gewinn ist nicht berechenbar."
        if problem is not None:
            return TradeResult(trade, quantity, volume, fee, subject_id=subject_id, problem=problem)
        cost, advance, legacy, lots, free = sale.cost, sale.advance, sale.legacy_gain, sale.lots, sale.tax_free
        if ZERO < before:                   # Zweiter Auftrag derselben Position: FIFO läuft dort weiter, wo der erste aufhörte
            earlier = simulate_sale(position, before)
            cost, advance, legacy = cost - earlier.cost, advance - earlier.advance, legacy - earlier.legacy_gain
            free = free - earlier.tax_free
            lots = _rest(lots, before)
        gain = volume - fee - cost
        # Die Verkaufsgebühr mindert auch den steuerfreien Gewinn, anteilig nach Stück.
        free = free - fee * (sum((lot.quantity for lot in lots if lot.protected == "stock"), ZERO) / quantity)
        taxable = taxable_gain(gain, advance, legacy, position.exemption, free)
        old = settle(self.states[subject_id], *self.totals[subject_id])
        new = settle(self.states[subject_id], *self._with(subject_id, asset_class, taxable))
        change = taxable - (new.base - old.base)
        tax = new.tax - old.tax
        return TradeResult(trade, quantity, volume, fee, cost, gain, advance, taxable,
                           change if ZERO < taxable else ZERO, ZERO - change if taxable < ZERO else ZERO,
                           new.exemption_used - old.exemption_used, tax, volume - fee - tax, lots, subject_id,
                           legacy_gain=legacy, legacy_open=legacy_uncertain(lots, position.exemption),
                           advance_gaps=_gaps(position, lots) if position.exemption != ONE else (), tax_free=free, old_note=old_purchase_note(lots))

    def _with(self, subject_id, asset_class, taxable):
        stock, other = self.totals[subject_id]
        return (stock + taxable, other) if asset_class == "stock" else (stock, other + taxable)

    def take(self, result: TradeResult) -> None:
        if result.quantity is None or result.volume is None and result.problem == "Mehr Stück als im Bestand.":
            return
        key = result.trade.account_id, result.trade.instrument_id
        self.sold[key] = self.sold.get(key, ZERO) + result.quantity
        if result.taxable is not None:
            self.totals[result.subject_id] = self._with(result.subject_id, self.classes.get(key[1]), result.taxable)

    def tax(self) -> RationalAmount:
        return sum((settle(self.states[key], *totals).tax for key, totals in self.totals.items()), ZERO)


def _gaps(position: LotPosition, lots) -> tuple[int, ...]:
    """Fehlende Jahre nur, soweit einer der verkauften Kaufposten sie betrifft."""
    years = [lot.acquired_on.year for lot in lots if lot.acquired_on is not None]
    first = min(years) if len(years) == len(lots) else 0
    return tuple(year for year in position.advance_gaps if first <= year)


def _rest(lots: Sequence[OpenLot], skip: RationalAmount) -> tuple[OpenLot, ...]:
    """Kaufposten nach den ersten ``skip`` Stück; nur Menge und Kaufdatum bleiben aussagekräftig."""
    result = []
    for lot in lots:
        used = _low(lot.quantity, skip)
        skip = skip - used
        if used < lot.quantity:
            result.append(replace(lot, quantity=lot.quantity - used, cost=lot.cost * ((lot.quantity - used) / lot.quantity) if lot.cost is not None else None))
    return tuple(result)


def simulate_plan(plan: RebalancingPlan, positions: Sequence[LotPosition], classes: Mapping[str, str | None],
                  states: Mapping[str, TaxState], subject_of: Mapping[str, str], groups: Sequence[Group] = (),
                  parts: Mapping[str, Sequence[tuple[str, RationalAmount]]] | None = None) -> SimulationResult:
    """Verkäufe in der Reihenfolge des Plans, danach die Käufe. Es wird nichts gebucht."""
    book, results = _Book(positions, classes, states, subject_of, plan), []
    moved = {group.key: group.amount for group in groups}

    def move(instrument, amount):
        for key, share in (parts or {}).get(instrument, ()):
            if key in moved:
                moved[key] = moved[key] + amount * share
    for trade in plan.trades:
        if trade.side == "verkauf":
            result = book.sell(trade)
            book.take(result)
            results.append(result)
            if result.net is not None:
                move(trade.instrument_id, ZERO - result.volume)
    for trade in plan.trades:
        if trade.side == "kauf":
            volume = rational(trade.value)
            fee = rational(trade.fee) if trade.fee is not None else plan.fee(volume)
            position = book.positions.get((trade.account_id, trade.instrument_id))
            quantity = volume / position.price if position is not None and position.price is not None and ZERO < position.price else None
            results.append(TradeResult(trade, quantity, volume, fee, net=ZERO - volume - fee))
            move(trade.instrument_id, volume)
    sales = [item for item in results if item.trade.side == "verkauf" and item.net is not None]
    buys = [item for item in results if item.trade.side == "kauf"]
    touched = {item.subject_id for item in sales}
    subjects = []
    for key, state in states.items():
        if key in touched:
            totals = book.totals[key]
            later = settle(state, *totals, state.next_exemption).tax if state.next_exemption is not None else None
            subjects.append(SubjectResult(state, settle(state, *totals), later))
    net = sum((item.net for item in sales), ZERO)
    purchases = sum((ZERO - item.net for item in buys), ZERO)
    left = net - purchases
    later = [item.next_year_tax for item in subjects]
    return SimulationResult(
        tuple(results), tuple(subjects), _group_results(groups, moved, left),
        sum((item.volume for item in sales), ZERO), sum((item.fee for item in (*sales, *buys)), ZERO),
        sum((item.gain for item in sales), ZERO), sum((item.tax for item in sales), ZERO), net, purchases, left,
        sum(1 for item in results if item.net is None),
        sum(later, ZERO) if later and all(value is not None for value in later) else None)


def _group_results(groups, moved, left) -> tuple[GroupResult, ...]:
    before, planned = sum((group.amount for group in groups), ZERO), sum(moved.values(), ZERO)
    current = [replace(group, amount=moved[group.key]) for group in groups]
    shares = {row.key: row.share for row in distribute_new_money(left, current, planned)} if groups and ZERO < left else {}
    after = planned + sum(shares.values(), ZERO)
    return tuple(GroupResult(
        group.key, group.amount, moved[group.key], shares.get(group.key, ZERO), group.amount / before if ZERO < before else None,
        (moved[group.key] + shares.get(group.key, ZERO)) / after if ZERO < after else None, group.target) for group in groups)


# Vorschlag -----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Proposal:
    trades: tuple[PlannedTrade, ...]
    unmet: tuple[tuple[str, RationalAmount], ...]   # Gruppe, noch zu verkaufender Betrag
    skipped: tuple[str, ...]                        # Wertpapiere ohne berechenbare Steuer oder auf mehrere Gruppen verteilt


def _decimal(quantity: RationalAmount) -> Decimal | None:
    value = Decimal(quantity.numerator) / Decimal(quantity.denominator)
    return value if rational(value) == quantity else None


def propose_sales(plan: RebalancingPlan, positions: Sequence[LotPosition], classes, states, subject_of,
                  groups: Sequence[Group], parts: Mapping[str, Sequence[tuple[str, RationalAmount]]]) -> Proposal:
    """Übergewichtete Gruppen bis zum Ziel abbauen; je Schritt der Verkauf mit den geringsten Kosten je Euro Erlös.

    Kosten sind zusätzliche Steuer und Gebühr nach den schon gewählten Verkäufen, bei Gleichstand zählt der kleinere
    steuerpflichtige Gewinn. Teilverkäufe, die die Steuerobergrenze gekürzt hat, wachsen am Ende, soweit spätere Verluste Platz
    schaffen. Das ist ein Näherungsverfahren und nicht zwingend das Minimum. Teilverkäufe nur in ganzen Stücken."""
    total = sum((group.amount for group in groups), ZERO)
    need = {group.key: group.amount - group.target * total for group in groups
            if ZERO < total and rational(plan.threshold) / HUNDRED < group.amount / total - group.target}
    book, trades, open_positions, skipped = _Book(positions, classes, states, subject_of, plan), [], [], []
    for position in positions:
        assigned = tuple(parts.get(position.instrument_id, ()))
        if not any(key in need for key, _share in assigned):
            continue
        if len(assigned) != 1 or assigned[0][1] != ONE or tax_problem(position, classes.get(position.instrument_id)):
            skipped.append(position.instrument_id)
        else:
            open_positions.append((position, assigned[0][0]))
    minimum = rational(plan.min_order)
    limit = rational(plan.max_tax) if plan.max_tax is not None else None
    fee_limit = rational(plan.max_fee_percent) / HUNDRED if plan.max_fee_percent is not None else None

    def result(position, quantity):
        trade = PlannedTrade("verkauf", position.account_id, position.instrument_id,
                             None if quantity == position.quantity else _decimal(quantity))
        return book.sell(trade, quantity)
    while open_positions and len(trades) < MAX_TRADES:
        spent, best = book.tax(), None
        for entry in open_positions:
            position, key = entry
            wanted = need[key] / position.price if ZERO < position.price else ZERO
            quantity = position.quantity if not wanted < position.quantity else RationalAmount(wanted.numerator // wanted.denominator)
            if not ZERO < quantity or position.price * quantity < minimum:
                continue
            found = result(position, quantity)
            if limit is not None and limit < spent + found.tax:
                found = _within(result, position, quantity, limit - spent)
                if found is None or found.volume < minimum:
                    continue
            if not ZERO < found.volume or fee_limit is not None and found.volume * fee_limit < found.fee:
                continue
            rank = (found.tax + found.fee) / found.volume, found.taxable / found.volume, ZERO - found.volume
            if best is None or rank < best[0]:
                best = rank, entry, found
        if best is None:
            break
        _rank, entry, found = best
        book.take(found)
        trades.append((entry, found))
        open_positions.remove(entry)
        need[entry[1]] = need[entry[1]] - found.volume
    grown = limit is not None
    while grown:
        grown = False
        for index, ((position, key), old) in enumerate(trades):
            more = _positive(need[key]) / position.price
            quantity = _low(position.quantity, old.quantity + RationalAmount(more.numerator // more.denominator))
            if not old.quantity < quantity:
                continue
            rest = _Book(positions, classes, states, subject_of, plan)
            for place, (_entry, other) in enumerate(trades):
                if place != index:
                    rest.take(other)
            spent = rest.tax()

            def larger(item, count, book=rest):
                trade = PlannedTrade("verkauf", item.account_id, item.instrument_id, None if count == item.quantity else _decimal(count))
                return book.sell(trade, count)
            found = larger(position, quantity)
            if limit < spent + found.tax:
                found = _within(larger, position, quantity, limit - spent)
            if found is not None and old.quantity < found.quantity:
                trades[index], grown = ((position, key), found), True
                need[key] = need[key] + old.volume - found.volume
    return Proposal(tuple(found.trade for _entry, found in trades), tuple((key, value) for key, value in need.items() if minimum < value), tuple(dict.fromkeys(skipped)))


def _within(result, position, quantity, budget):
    """Größte gefundene ganze Stückzahl, deren zusätzliche Steuer ins Budget passt."""
    low, high, best = 0, quantity.numerator // quantity.denominator, None
    while low < high:
        middle = (low + high + 1) // 2
        found = result(position, RationalAmount(middle))
        if budget < found.tax:
            high = middle - 1
        else:
            low, best = middle, found
    return best


@dataclass(frozen=True, slots=True)
class RebalancingSimulation:
    """Antwort der Anwendungsschnittstelle."""

    plan: RebalancingPlan
    as_of: date
    result: SimulationResult
    positions: tuple[LotPosition, ...]
    states: tuple[TaxState, ...]
    has_targets: bool
    data_revision: int
    known_states: tuple[TaxState, ...] = ()     # Steuerstand aus Portman ohne eigene Angaben, gleiche Reihenfolge wie ``states``


__all__ = ["BASES", "CHURCH_RATES", "Group", "PlannedTrade", "Proposal", "RebalancingPlan", "RebalancingSimulation", "SimulationResult",
           "TaxAssumption", "TaxState", "propose_sales", "settle", "simulate_plan", "tax_problem"]
