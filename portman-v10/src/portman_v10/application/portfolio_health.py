"""Kennzahlen zu Risiko, Rebalancing, Kosten und Steuern (V10-358 bis V10-360).

Reine Rechnung ohne Persistenz. Beträge, Gewichte und Steuern sind exakte Brüche; Schwankung und Korrelation sind
Statistik (Dezimalzahlen bzw. Gleitkomma). Fehlende Werte bleiben ``None`` und werden benannt, nie als 0 gerechnet.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
from math import sqrt
from typing import Mapping

from portman_v10.application.advance_tax import expected_tax_without_church_tax
from portman_v10.application.contracts import CumulativeReturn, PortfolioReturns
from portman_v10.application.portfolio_check import FUND_CLASSES, KNOWN_CLASSES, PortfolioRules
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
ONE = RationalAmount(1)
SHARPE_MIN_MONTHS = 12
CORRELATION_YEARS = 3
CORRELATION_MIN_WEEKS = 52
PAIR_MIN_WEEKS = 26
CORRELATION_MIN_SHARE = 0.001  # kleinere Anlageklassen (unter 0,1 % des Depots) sagen nichts über das Depot
STRESS_SHARE = 5  # das schlechteste Fünftel der Wochen
# Gewinne können nach einem Jahr Haltedauer steuerfrei sein (§ 23 EStG); die Abgeltungsteuer passt hier nicht sicher.
PRIVATE_SALE_CLASSES = frozenset({"crypto", "etc"})
OLD_PURCHASE_END = date(2009, 1, 1)     # Käufe davor: Bestandsschutz (§ 52 Abs. 28 EStG, § 56 Abs. 6 InvStG)


def _decimal(value: RationalAmount) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


# Einstellungen -------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class AnalysisSettings:
    """Zielgewichte je Anlageklasse und Band in Prozentpunkten bzw. Prozent, risikofreier Zins in % p. a."""

    targets: tuple[tuple[str, Decimal], ...] = ()
    band: Decimal = Decimal(5)
    risk_free: Decimal = Decimal(2)
    rules: PortfolioRules = PortfolioRules()    # Reiter Ist-Stand (V10-390)

    def problem(self) -> str | None:
        if any(not value.is_finite() or value < 0 or value > 100 for _key, value in self.targets):
            return "Zielgewichte müssen zwischen 0 und 100 % liegen."
        if self.targets and sum(value for _key, value in self.targets) != 100:
            total = format(sum(value for _key, value in self.targets).normalize(), "f").replace(".", ",")
            return f"Die Zielgewichte ergeben {total} %, nötig sind genau 100 %."
        if not self.band.is_finite() or not 0 < self.band <= 50:
            return "Das Band muss über 0 und höchstens bei 50 Prozentpunkten liegen."
        if not self.risk_free.is_finite() or not -5 <= self.risk_free <= 20:
            return "Der risikofreie Zins muss zwischen −5 und 20 % liegen."
        return self.rules.problem()


# Sharpe Ratio --------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SharpeRatio:
    ratio: Decimal | None
    volatility: Decimal | None      # p. a., 0,1 = 10 %
    months: int
    since: date | None
    until: date | None
    risk_free: Decimal              # % p. a.


def sharpe_ratio(cumulative: CumulativeReturn | None, risk_free: Decimal) -> SharpeRatio:
    """(Mittlere Monatsrendite − risikofreier Monatszins) ÷ Standardabweichung (Stichprobe) × √12.
    Nur volle Kalendermonate der lückenlosen TTWROR-Reihe; unter zwölf Monaten kein Wert."""
    returns = []
    points = cumulative.points if cumulative is not None else ()
    with localcontext() as context:
        context.prec = 34
        for (start, before), (end, after) in zip(points, points[1:]):
            next_month = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
            if start.day != 1 or end != next_month or not ZERO < ONE + before:
                continue
            returns.append((start, end, _decimal((ONE + after) / (ONE + before) - ONE)))
        since = returns[0][0] if returns else None
        until = returns[-1][1] - timedelta(days=1) if returns else None
        if len(returns) < SHARPE_MIN_MONTHS:
            return SharpeRatio(None, None, len(returns), since, until, risk_free)
        monthly_free = ((1 + risk_free / 100).ln() / 12).exp() - 1
        values = [value for _start, _end, value in returns]
        mean = sum(values) / len(values)
        deviation = (sum((value - mean) ** 2 for value in values) / (len(values) - 1)).sqrt()
        year = Decimal(12).sqrt()
        return SharpeRatio((mean - monthly_free) / deviation * year if deviation else None, deviation * year,
                           len(values), since, until, risk_free)


# Rebalancing ---------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class DriftRow:
    key: str
    amount: RationalAmount
    weight: RationalAmount
    target: RationalAmount | None
    drift: RationalAmount | None        # Ist − Ziel, 0,05 = 5 Prozentpunkte
    outside: bool
    trade: RationalAmount | None        # Betrag bis zum Ziel; positiv = kaufen


def allocation_drift(groups, total: RationalAmount, settings: AnalysisSettings) -> tuple[DriftRow, ...]:
    """``groups``: (Schlüssel, Betrag, Gewicht). Klassen mit Ziel, aber ohne Bestand, erscheinen mit Gewicht 0."""
    targets = {key: RationalAmount.from_decimal(format(value, "f")) / RationalAmount(100) for key, value in settings.targets}
    band = RationalAmount.from_decimal(format(settings.band, "f")) / RationalAmount(100)
    held = {key: (amount, weight) for key, amount, weight in groups}
    rows = []
    for key in [*held, *(key for key, value in targets.items() if key not in held and value != ZERO)]:
        amount, weight = held.get(key, (ZERO, ZERO))
        target = targets.get(key, ZERO) if targets else None
        drift = weight - target if target is not None else None
        size = None if drift is None else (ZERO - drift if drift < ZERO else drift)
        rows.append(DriftRow(key, amount, weight, target, drift, size is not None and not size < band,
                             ZERO - drift * total if drift is not None else None))
    return tuple(rows)


@dataclass(frozen=True, slots=True)
class CorrelationMatrix:
    """``normal`` über alle Wochen, ``stress`` über das schlechteste Fünftel der Depotwochen; Zeilen wie ``keys``."""

    keys: tuple[str, ...]
    normal: tuple[tuple[float | None, ...], ...]
    stress: tuple[tuple[float | None, ...], ...]


@dataclass(frozen=True, slots=True)
class CorrelationReport:
    classes: CorrelationMatrix | None
    positions: CorrelationMatrix | None
    weeks: int = 0
    stress_weeks: int = 0
    since: date | None = None
    until: date | None = None
    covered: RationalAmount = ZERO          # Gewicht der einbezogenen Wertpapiere
    missing: tuple[str, ...] = ()           # Wertpapiere ohne ausreichende Kurse


def _pearson(left, right) -> float | None:
    count = len(left)
    if count < 3:
        return None
    mean_left, mean_right = sum(left) / count, sum(right) / count
    spread = sqrt(sum((a - mean_left) ** 2 for a in left) * sum((b - mean_right) ** 2 for b in right))
    if spread < 1e-15:
        return None
    return sum((a - mean_left) * (b - mean_right) for a, b in zip(left, right)) / spread


def _matrix(series: Mapping[str, list[float]], stress: list[int]) -> CorrelationMatrix | None:
    keys = tuple(series)
    if len(keys) < 2:
        return None

    def table(pick):
        chosen = {key: pick(values) for key, values in series.items()}
        return tuple(tuple(1.0 if a == b else _pearson(chosen[a], chosen[b]) for b in keys) for a in keys)
    return CorrelationMatrix(keys, table(list), table(lambda values: [values[index] for index in stress]))


@dataclass(frozen=True, slots=True)
class CorrelationPair:
    left: str
    right: str
    value: float
    weeks: int


@dataclass(frozen=True, slots=True)
class PositionCorrelation:
    """Alle Positionen, sortiert nach Gewicht; ``values`` und ``weeks`` (gemeinsame Wochen) zeilenweise wie ``keys``."""

    keys: tuple[str, ...]
    weights: tuple[RationalAmount, ...]
    values: tuple[tuple[float | None, ...], ...]
    weeks: tuple[tuple[int, ...], ...]
    highest: tuple[CorrelationPair, ...]
    lowest: tuple[CorrelationPair, ...]
    since: date
    until: date
    covered: RationalAmount
    missing: tuple[str, ...]
    data_revision: int = 0
    min_weeks: int = PAIR_MIN_WEEKS


def position_correlation(prices: Mapping[str, Mapping[date, float]], weights: Mapping[str, RationalAmount], as_of: date,
                         years: int = CORRELATION_YEARS, data_revision: int = 0, top: int = 10) -> PositionCorrelation:
    """Wochenrenditen je Paar über dessen gemeinsame Wochen (mindestens ``PAIR_MIN_WEEKS``).

    Anders als ``correlation_report`` entfällt ein jüngeres Wertpapier dadurch nicht. Fehlt genau eine Woche, gilt der
    Kurs der Vorwoche; bei längeren Lücken bleiben die betroffenen Wochen leer."""
    friday = as_of - timedelta(days=(as_of.weekday() - 4) % 7)
    ends = [friday - timedelta(weeks=index) for index in range(years * 52, -1, -1)]
    returns: dict[str, list[float | None]] = {}
    for key in sorted(weights, key=lambda item: weights[item], reverse=True):
        rows = prices.get(key) or {}
        found = [next((rows[day] for day in (end - timedelta(days=back) for back in range(7)) if day in rows), None) for end in ends]
        filled = [value if value is not None else found[index - 1] if index else None for index, value in enumerate(found)]
        series = [after / before - 1 if before and after is not None else None for before, after in zip(filled, filled[1:])]
        if sum(value is not None for value in series) >= PAIR_MIN_WEEKS:
            returns[key] = series
    keys = tuple(returns)
    values: list[list[float | None]] = [[1.0 if a == b else None for b in keys] for a in keys]
    weeks = [[0] * len(keys) for _ in keys]
    pairs = []
    for row, left in enumerate(keys):
        for column in range(row):
            common = [(a, b) for a, b in zip(returns[left], returns[keys[column]]) if a is not None and b is not None]
            weeks[row][column] = weeks[column][row] = len(common)
            value = _pearson(*zip(*common)) if len(common) >= PAIR_MIN_WEEKS else None
            values[row][column] = values[column][row] = value
            if value is not None:
                pairs.append(CorrelationPair(keys[column], left, value, len(common)))
    pairs.sort(key=lambda item: item.value, reverse=True)
    half = min(top, (len(pairs) + 1) // 2)
    return PositionCorrelation(
        keys, tuple(weights[key] for key in keys), tuple(map(tuple, values)), tuple(map(tuple, weeks)), tuple(pairs[:half]),
        tuple(reversed(pairs[max(half, len(pairs) - top):])), ends[0], ends[-1], sum((weights[key] for key in keys), ZERO),
        tuple(key for key in weights if key not in returns), data_revision)


def correlation_report(prices: Mapping[str, Mapping[date, float]], weights: Mapping[str, RationalAmount],
                       classes: Mapping[str, str], as_of: date, top: int = 8) -> CorrelationReport:
    """Wochenrenditen (letzter Kurs je Kalenderwoche, EUR) der letzten drei Jahre mit heutigen Gewichten.

    Ein Wertpapier zählt nur mit Kurs in jeder Woche des Zeitraums (fehlt eine Woche, gilt der Kurs der Vorwoche;
    fehlen zwei nacheinander, entfällt es). So vergleichen alle Paare dieselben Wochen."""
    friday = as_of - timedelta(days=(as_of.weekday() - 4) % 7)
    ends = [friday - timedelta(weeks=index) for index in range(CORRELATION_YEARS * 52, -1, -1)]
    weekly: dict[str, list[float]] = {}
    for key in weights:
        rows = prices.get(key) or {}
        values, gaps = [], 0
        for end in ends:
            value = next((rows[day] for day in (end - timedelta(days=back) for back in range(7)) if day in rows), None)
            gaps = 0 if value is not None else gaps + 1
            if value is None and (gaps > 1 or not values):
                break
            values.append(value if value is not None else values[-1])
        if len(values) == len(ends):
            weekly[key] = [after / before - 1 for before, after in zip(values, values[1:])]
    missing = tuple(key for key in weights if key not in weekly)
    covered = sum((weights[key] for key in weekly), ZERO)
    count = len(ends) - 1
    if not weekly or count < CORRELATION_MIN_WEEKS:
        return CorrelationReport(None, None, missing=missing)
    share = {key: weights[key].numerator / weights[key].denominator for key in weekly}

    def blend(keys):
        total = sum(share[key] for key in keys)
        return [sum(share[key] * weekly[key][index] for key in keys) / total for index in range(count)]
    portfolio = blend(list(weekly))
    stress = sorted(range(count), key=lambda index: portfolio[index])[:count // STRESS_SHARE]
    members: dict[str, list[str]] = {}
    for key in weekly:
        members.setdefault(classes.get(key) or "unbekannt", []).append(key)
    order = sorted((name for name in members if sum(share[key] for key in members[name]) >= CORRELATION_MIN_SHARE), key=lambda name: -sum(share[key] for key in members[name]))
    largest = sorted(weekly, key=lambda key: -share[key])[:top]
    return CorrelationReport(_matrix({name: blend(members[name]) for name in order}, stress),
                             _matrix({key: weekly[key] for key in largest}, stress), count, len(stress),
                             ends[0], ends[-1], covered, missing)


# Kosten --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class WeightedCost:
    """Gewichtete Gesamtkostenquote über alle bewerteten Positionen; Aktien u. Ä. ohne Produktkosten zählen mit 0 %."""

    ratio: RationalAmount                   # 0,002 = 0,20 % p. a.
    fund_ratio: RationalAmount | None       # nur über Fonds und ETFs mit bekannter TER
    yearly: RationalAmount
    fund_weight: RationalAmount
    missing: tuple[str, ...]                # Fonds/ETFs ohne TER: nicht enthalten, die Quote ist dann eine Untergrenze
    missing_weight: RationalAmount


def weighted_cost(groups, total: RationalAmount, classes: Mapping[str, str | None],
                  ters: Mapping[str, RationalAmount | None]) -> WeightedCost:
    """``groups``: (Wertpapier, Betrag, Gewicht); ``ters`` in Prozent."""
    ratio = funds = missing_weight = ZERO
    missing = []
    for key, _amount, weight in groups:
        ter = ters.get(key)
        if ter is not None:
            ratio, funds = ratio + weight * ter / RationalAmount(100), funds + weight
        elif classes.get(key) in FUND_CLASSES:
            missing.append(key)
            missing_weight = missing_weight + weight
    return WeightedCost(ratio, ratio / funds if ZERO < funds else None, ratio * total, funds, tuple(missing), missing_weight)


# Tax Drag ------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class TaxDragYear:
    year: int
    taxes: RationalAmount | None            # Depotbuchungen (Erträge, Verkäufe) und Vorabpauschalen zusammen
    advance: RationalAmount                 # davon auf Vorabpauschalen
    taxes_complete: bool
    capital: RationalAmount | None          # mittleres Monatskapital
    drag: RationalAmount | None
    net: RationalAmount | None              # TTWROR des Jahres abzüglich der Steuer auf Vorabpauschalen
    gross: RationalAmount | None            # net + drag, Näherung
    partial: bool


def tax_drag(returns: PortfolioReturns,
             taxes: Mapping[int, tuple[RationalAmount | None, RationalAmount, bool]]) -> tuple[TaxDragYear, ...]:
    """Steuern des Jahres ÷ mittleres Kapital der Monatsrechnung. ``taxes``: Jahr → (Steuern der Depotbuchungen, Steuern
    auf Vorabpauschalen, vollständig). Die Monatsrechnung enthält nur die Steuern der Depotbuchungen; Vorabpauschalen
    belasten das Geldkonto und werden deshalb hier von der Nettorendite abgezogen."""
    rows = []
    for period in returns.years:
        year = period.period_start.year
        if period.status == "empty" or year not in taxes:
            continue
        months = [month for month in returns.months if month.period_start.year == year and month.status != "empty"]
        capitals = [month.capital for month in months]
        capital = None
        if capitals and all(value is not None for value in capitals):
            capital = sum(capitals, ZERO) / RationalAmount(len(capitals))
        booked, advance, complete = taxes[year]
        amount = booked + advance if booked is not None else None
        drag = amount / capital if amount is not None and capital is not None and ZERO < capital else None
        net = period.ratio - advance / capital if period.ratio is not None and drag is not None else None
        rows.append(TaxDragYear(year, amount, advance, complete, capital, drag, net, net + drag if net is not None else None,
                                period.status == "partial"))
    return tuple(rows)


# Offene Tranchen -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class OpenLot:
    acquired_on: date | None
    quantity: RationalAmount
    cost: RationalAmount | None             # EUR einschließlich Kaufgebühren
    value: RationalAmount | None = None
    gain: RationalAmount | None = None
    taxable: RationalAmount | None = None   # Gewinn abzüglich Vorabpauschalen, nach Teilfreistellung
    advance: RationalAmount = ZERO          # belegte Vorabpauschalen der Haltedauer, vor Teilfreistellung (§ 19 InvStG)
    legacy_gain: RationalAmount = ZERO      # Fondsanteil von vor 2018: Gewinn bis 31.12.2017, ohne Teilfreistellung (§ 56 InvStG)
    legacy_open: bool = False               # dieser Gewinn ist unbekannt; gerechnet ist er dann mit 0
    protected: str = ""                     # vor 2009 gekauft: "stock" = ganz steuerfrei, "fund" = steuerfrei bis Ende 2017; "undated" = Aktie ohne Kaufdatum
    tax_free: RationalAmount = ZERO         # steuerfreier Teil des Gewinns daraus


@dataclass(frozen=True, slots=True)
class LotPosition:
    account_id: str
    instrument_id: str
    quantity: RationalAmount
    price: RationalAmount | None            # EUR je Stück
    lots: tuple[OpenLot, ...]
    exemption: RationalAmount | None        # Teilfreistellung; None = unbekannt oder nicht anwendbar
    tax_note: str | None                    # Grund, warum keine Steuer berechnet wird
    problem: str | None                     # Tranchen passen nicht zum Bestand
    gain: RationalAmount | None = None
    tax: RationalAmount | None = None
    advance_gaps: tuple[int, ...] = ()      # Kalenderjahre ohne zuordenbare Vorabpauschale
    legacy_open: bool = False               # Wert vom 31.12.2017 fehlt für mindestens einen Kaufposten; Steuer unsicher
    old_note: str | None = None             # Hinweis zu Käufen vor 2009


@dataclass(frozen=True, slots=True)
class SaleSimulation:
    quantity: RationalAmount
    proceeds: RationalAmount | None
    cost: RationalAmount | None
    gain: RationalAmount | None
    taxable: RationalAmount | None
    tax: RationalAmount | None
    net: RationalAmount | None
    lots: tuple[OpenLot, ...]
    advance: RationalAmount = ZERO          # vom Gewinn abgezogene belegte Vorabpauschalen
    legacy_gain: RationalAmount = ZERO      # Gewinn bis 31.12.2017 ohne Teilfreistellung
    legacy_open: bool = False
    tax_free: RationalAmount = ZERO         # steuerfreier Gewinn aus Käufen vor 2009
    old_note: str | None = None


def taxable_gain(gain, advance, legacy_gain, exemption, tax_free=ZERO) -> RationalAmount:
    """Steuerpflichtiger Teil: Teilfreistellung nur auf den Gewinn ab 2018 (§ 56 Abs. 2 und 3 InvStG), ohne den steuerfreien
    Gewinn aus Käufen vor 2009."""
    return (gain - tax_free - advance) * (ONE - exemption) + legacy_gain * exemption


def old_purchase_note(lots) -> str | None:
    """Hinweis zu Käufen vor 2009 in den betrachteten Kaufposten."""
    kinds = {lot.protected for lot in lots}
    if "undated" in kinds:
        return ("Bei mindestens einem Kaufposten fehlt das Kaufdatum; er ist voll besteuert gerechnet. Vor 2009 gekaufte Aktien sind steuerfrei."
                + (" Die übrigen Käufe vor 2009 sind ohne Steuer gerechnet." if "stock" in kinds else ""))
    if "stock" in kinds:
        return "Vor 2009 gekaufte Aktien sind steuerfrei und hier ohne Steuer gerechnet."
    if "fund" in kinds:
        unknown = any(lot.protected == "fund" and lot.legacy_open for lot in lots)
        return ("Vor 2009 gekaufte Fondsanteile: Der Gewinn bis Ende 2017 ist steuerfrei. "
                + ("Der Wert vom 31.12.2017 fehlt, deshalb ist der ganze Gewinn gerechnet; die Steuer ist eher niedriger. " if unknown else "")
                + "Für den Gewinn ab 2018 gilt ein persönlicher Freibetrag von 100.000 €. Die Bank zieht die Steuer trotzdem ab, "
                "zurück gibt es sie über die Steuererklärung.")
    return None


def _total(values) -> RationalAmount | None:
    values = tuple(values)
    return None if any(value is None for value in values) else sum(values, ZERO)


def _valued(quantity, lot: OpenLot, price, exemption) -> OpenLot:
    cost = lot.cost * (quantity / lot.quantity) if lot.cost is not None else None
    value = price * quantity if price is not None else None
    gain = value - cost if value is not None and cost is not None else None
    advance = lot.advance * (quantity / lot.quantity)
    legacy = lot.legacy_gain * (quantity / lot.quantity)
    free = (gain or ZERO) if lot.protected == "stock" else lot.tax_free * (quantity / lot.quantity)
    return OpenLot(lot.acquired_on, quantity, cost, value, gain,
                   taxable_gain(gain, advance, legacy, exemption, free) if gain is not None and exemption is not None else None,
                   advance, legacy, lot.legacy_open, lot.protected, free)


def _with_protection(lot: OpenLot, asset_class) -> OpenLot:
    if lot.acquired_on is None:
        return replace(lot, protected="undated") if asset_class == "stock" else lot
    if lot.acquired_on >= OLD_PURCHASE_END:
        return lot
    if asset_class == "stock":
        return replace(lot, protected="stock")
    if asset_class in FUND_CLASSES:         # Der Gewinn bis Ende 2017 ist hier steuerfrei statt nur ohne Teilfreistellung
        return replace(lot, protected="fund", tax_free=lot.legacy_gain, legacy_gain=ZERO)
    return lot


def simulate_sale(position: LotPosition, quantity: RationalAmount) -> SaleSimulation:
    """Verkauf nach FIFO zum letzten Kurs: Abgeltungsteuer 25 % zuzüglich Soli auf den Gewinn nach Teilfreistellung.
    Belegte Vorabpauschalen der Haltedauer mindern den Gewinn vorher in voller Höhe (§ 19 Abs. 1 InvStG).
    Ohne Kirchensteuer, Verkaufskosten, Freistellungsauftrag und Verlusttöpfe."""
    if not ZERO < quantity or position.quantity < quantity:
        raise ValueError("Stückzahl muss über 0 und höchstens beim Bestand liegen.")
    open_quantity, used = quantity, []
    for lot in position.lots:
        if open_quantity == ZERO:
            break
        take = lot.quantity if lot.quantity < open_quantity else open_quantity
        used.append(_valued(take, lot, position.price, position.exemption))
        open_quantity = open_quantity - take
    covered = open_quantity == ZERO and position.problem is None
    proceeds = position.price * quantity if position.price is not None else None
    cost = _total(lot.cost for lot in used) if covered else None
    gain = proceeds - cost if proceeds is not None and cost is not None else None
    advance = sum((lot.advance for lot in used), ZERO)
    legacy = sum((lot.legacy_gain for lot in used), ZERO)
    free = sum((lot.tax_free for lot in used), ZERO)
    taxable = taxable_gain(gain, advance, legacy, position.exemption, free) if gain is not None and position.exemption is not None else None
    tax = expected_tax_without_church_tax(taxable, ZERO) if taxable is not None else None
    return SaleSimulation(quantity, proceeds, cost, gain, taxable, tax,
                          proceeds - tax if proceeds is not None and tax is not None else None, tuple(used), advance,
                          legacy, legacy_uncertain(used, position.exemption), free, old_purchase_note(used))


def legacy_uncertain(lots, exemption) -> bool:
    """Ohne Teilfreistellung ist der Gewinn bis Ende 2017 für die Steuer gleichgültig."""
    return exemption is not None and ZERO < exemption and any(lot.legacy_open and not lot.protected for lot in lots)


def lot_position(account_id, instrument_id, quantity, price, lots, asset_class, exemption, problem, advance_gaps=()) -> LotPosition:
    """Bewertet die offenen Tranchen; die Steuer gilt für den Verkauf der ganzen Position heute."""
    note = None
    if asset_class in PRIVATE_SALE_CLASSES:
        exemption, note = None, "Steuer nicht berechnet: Nach einem Jahr Haltedauer kann der Gewinn steuerfrei sein (§ 23 EStG)."
    elif asset_class in FUND_CLASSES and exemption is None:
        note = "Steuer nicht berechnet: Teilfreistellung des Fonds ist nicht hinterlegt."
    elif asset_class not in KNOWN_CLASSES:
        exemption, note = None, "Steuer nicht berechnet: Die Anlageklasse ist nicht hinterlegt."
    elif asset_class not in FUND_CLASSES:
        exemption = ZERO
        if asset_class != "stock" and any(lot.acquired_on is not None and lot.acquired_on < OLD_PURCHASE_END for lot in lots):
            exemption, note = None, "Steuer nicht berechnet: Bei Käufen vor 2009 kann der Gewinn steuerfrei sein, je nach Papier."
    lots = tuple(_with_protection(lot, asset_class) for lot in lots)
    base = LotPosition(account_id, instrument_id, quantity, price,
                       tuple(_valued(lot.quantity, lot, price, exemption) for lot in lots), exemption, note, problem)
    sale = simulate_sale(base, quantity)
    return LotPosition(account_id, instrument_id, quantity, price, base.lots, exemption, note, problem, sale.gain, sale.tax,
                       tuple(advance_gaps) if asset_class in FUND_CLASSES else (), sale.legacy_open, sale.old_note)


@dataclass(frozen=True, slots=True)
class UnrealizedSummary:
    gain: RationalAmount            # Summe der bekannten Gewinne
    tax: RationalAmount             # Summe der berechenbaren Steuer, je Position einzeln (ohne Verlustverrechnung)
    net: RationalAmount             # Gewinn abzüglich Steuer, nur Positionen mit bekannter Steuer
    taxed: int                      # Positionen mit berechneter Steuer
    open: int                       # Positionen ohne berechenbare Steuer


def unrealized_summary(positions) -> UnrealizedSummary:
    known = [item for item in positions if item.gain is not None and item.tax is not None]
    tax = sum((item.tax for item in known), ZERO)
    return UnrealizedSummary(sum((item.gain for item in positions if item.gain is not None), ZERO), tax,
                             sum((item.gain for item in known), ZERO) - tax, len(known), len(positions) - len(known))


# Konzentration -------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Concentration:
    largest: RationalAmount
    top5: RationalAmount
    top10: RationalAmount
    effective: Decimal              # 1 ÷ Summe der quadrierten Gewichte: so viele gleich große Positionen streuen ebenso


def concentration(ratios) -> Concentration | None:
    """Klumpenrisiko aus den Anteilen der Wertpapiere am bewerteten Kurswert; Fonds zählen als eine Position."""
    ordered = sorted(ratios, reverse=True)
    squares = sum((ratio * ratio for ratio in ordered), ZERO)
    if not ZERO < squares:
        return None
    return Concentration(ordered[0], sum(ordered[:5], ZERO), sum(ordered[:10], ZERO), _decimal(ONE / squares))


# Zusammengefasste Antworten der Anwendungsschnittstelle --------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class RebalancingReport:
    settings: AnalysisSettings
    total: RationalAmount
    rows: tuple[DriftRow, ...]
    correlation: CorrelationReport
    unvalued: int
    data_revision: int


@dataclass(frozen=True, slots=True)
class NetEfficiencyReport:
    cost: WeightedCost
    total: RationalAmount
    drag: tuple[TaxDragYear, ...]
    positions: tuple[LotPosition, ...]
    unvalued: int
    data_revision: int


JOINT_CORRELATION = 0.7


def joint_pairs(matrix: CorrelationMatrix | None) -> tuple[tuple[str, str], ...]:
    """Paare, die in den schlechtesten Wochen weitgehend gemeinsam laufen (Korrelation ab 0,7)."""
    if matrix is None:
        return ()
    return tuple((left, matrix.keys[column]) for row, left in enumerate(matrix.keys) for column in range(row + 1, len(matrix.keys))
                 if (matrix.stress[row][column] or 0) >= JOINT_CORRELATION)
