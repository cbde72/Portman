"""Ist-Stand (V10-390): Depot nach den eigenen Regeln des Nutzers einordnen. Reine Rechnung, keine Empfehlung.

Ohne gespeicherte Regel wird nichts bewertet. Fehlende Werte gelten als unbekannt und führen zu „Daten fehlen“, nie zu
einer Einordnung. Gewichte und Beträge sind exakte Brüche; die Fondsüberschneidung ist Statistik des Datenservers.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping

from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
ONE = RationalAmount(1)
HUNDRED = RationalAmount(100)
FUND_CLASSES = frozenset({"ETF", "fund"})
KNOWN_CLASSES = FUND_CLASSES | {"stock", "crypto", "etc", "bond", "certificate"}
UNKNOWN_CLASS = "unbekannt"               # Schlüssel wie in der Gewichtung nach Anlageklasse
STATUSES = ("ueber", "pruefen", "unter", "daten", "rahmen", "ohne")  # Reihenfolge der Anzeige; „ohne“ = keine Regel greift
MIN_COVERAGE = 0.8  # Positionslisten unter 80 % Gewicht sagen zu wenig über den ganzen Fonds


# Regeln --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class PortfolioRules:
    """Grenzen in Prozent bzw. EUR; ``None`` = Regel aus. Ziele: (Schlüssel, Prozent)."""

    max_single: Decimal | None = None       # höchster Anteil einer Aktie
    max_fund: Decimal | None = None         # höchster Anteil eines Fonds oder ETF
    min_position: Decimal | None = None     # kleinster Kurswert einer Position in EUR
    max_ter: Decimal | None = None          # höchste laufende Kosten in % p. a.
    max_overlap: Decimal | None = None      # höchste Überschneidung zweier Fonds in %
    tolerance: Decimal = Decimal(1)         # Prozentpunkte um das Ziel einer einzelnen Position
    positions: tuple[tuple[str, Decimal], ...] = ()
    regions: tuple[tuple[str, Decimal], ...] = ()
    sectors: tuple[tuple[str, Decimal], ...] = ()

    def problem(self) -> str | None:
        for value, label in ((self.max_single, "Der Höchstanteil je Aktie"), (self.max_fund, "Der Höchstanteil je Fonds"),
                             (self.max_overlap, "Die Überschneidung")):
            if value is not None and not (value.is_finite() and 0 < value <= 100):
                return f"{label} muss über 0 und höchstens bei 100 % liegen."
        if self.min_position is not None and not (self.min_position.is_finite() and 0 < self.min_position <= 10**9):
            return "Die Mindestgröße muss über 0 € liegen."
        if self.max_ter is not None and not (self.max_ter.is_finite() and 0 <= self.max_ter <= 20):
            return "Die Obergrenze der TER muss zwischen 0 und 20 % liegen."
        if not (self.tolerance.is_finite() and 0 <= self.tolerance <= 50):
            return "Die Toleranz muss zwischen 0 und 50 Prozentpunkten liegen."
        for values, label in ((self.positions, "Wertpapiere"), (self.regions, "Regionen"), (self.sectors, "Branchen")):
            if any(not value.is_finite() or not 0 <= value <= 100 for _key, value in values):
                return f"Ziele für {label} müssen zwischen 0 und 100 % liegen."
            if sum(value for _key, value in values) > 100:
                return f"Die Ziele für {label} ergeben zusammen mehr als 100 %."
        return None


def _ratio(value: Decimal) -> RationalAmount:
    return RationalAmount.from_decimal(format(value, "f")) / HUNDRED


# Durchschau ----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class FundPair:
    left: str                               # ISIN
    right: str
    overlap: float                          # 0,8 = 80 % gemeinsames Gewicht, Untergrenze


@dataclass(frozen=True, slots=True)
class Company:
    name: str
    isin: str | None
    total: RationalAmount
    direct: RationalAmount
    funds: tuple[tuple[str, RationalAmount], ...]


@dataclass(frozen=True, slots=True)
class ShareGap:
    """Anteil einer Region oder Branche gegen das Ziel; ``uncertain``: nicht zugeordnete Anteile könnten die Lücke füllen."""

    name: str
    share: RationalAmount
    target: RationalAmount
    drift: RationalAmount
    outside: bool
    uncertain: bool


@dataclass(frozen=True, slots=True)
class LookThrough:
    pairs: tuple[FundPair, ...]
    covered: frozenset[str]                 # Fonds (ISIN) mit ausreichend vollständiger Positionsliste
    companies: tuple[Company, ...]
    regions: tuple[ShareGap, ...]
    sectors: tuple[ShareGap, ...]
    region_unknown: RationalAmount
    sector_unknown: RationalAmount
    as_of: str | None


def fund_overlaps(rows) -> tuple[tuple[FundPair, ...], frozenset[str]]:
    """Überschneidung zweier gehaltener Fonds: Summe der jeweils kleineren Gewichte gleicher Unternehmen."""
    weights: dict[str, dict[int, float]] = {}
    for index, row in enumerate(rows):
        for fund in row.get("funds", ()):
            share = fund.get("holding_weight_pct")
            if share is not None and share > 0 and (fund.get("allocation_pct") or 0) > 0:
                holdings = weights.setdefault(fund["isin"], {})
                holdings[index] = holdings.get(index, 0.0) + share / 100
    covered = sorted(isin for isin, values in weights.items() if sum(values.values()) >= MIN_COVERAGE)
    pairs = []
    for position, left in enumerate(covered):
        for right in covered[position + 1:]:
            small, large = sorted((weights[left], weights[right]), key=len)
            shared = sum(min(value, large[key]) for key, value in small.items() if key in large)
            if shared > 0:
                pairs.append(FundPair(left, right, min(shared, 1.0)))
    return tuple(sorted(pairs, key=lambda item: -item.overlap)), frozenset(covered)


def company_exposure(rows, limit: int = 15) -> tuple[Company, ...]:
    """Größte Unternehmen über Fonds und Direktbestand zusammen."""
    def share(value):
        return RationalAmount.from_decimal(format(Decimal(str(value or 0)), "f")) / HUNDRED

    found = []
    for row in rows:
        total = share(row["total_weight_pct"])
        if ZERO < total:
            funds = tuple((fund["name"], share(fund.get("contribution_pct"))) for fund in row.get("funds", ())
                          if (fund.get("contribution_pct") or 0) > 0)
            found.append(Company(row["name"], row.get("isin"), total,
                                 share((row.get("direct_holding") or {}).get("contribution_pct")), funds))
    return tuple(sorted(found, key=lambda item: item.total, reverse=True)[:limit])


def share_gaps(groups, targets, band: Decimal, unknown_name: str) -> tuple[tuple[ShareGap, ...], RationalAmount]:
    """``groups`` mit ``name`` und ``ratio``; nur Einträge mit Ziel. Zweiter Wert: nicht zugeordneter Anteil."""
    shares = {group.name: group.ratio for group in groups}
    unknown = shares.get(unknown_name, ZERO)
    limit, rows = _ratio(band), []
    for name, value in targets:
        share, target = shares.get(name, ZERO), _ratio(value)
        drift = share - target
        outside = not (ZERO - drift if drift < ZERO else drift) < limit
        rows.append(ShareGap(name, share, target, drift, outside, outside and drift < ZERO and not unknown < ZERO - drift - limit))
    return tuple(rows), unknown


# Einordnung ----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Reason:
    """``code`` benennt die Regel, ``value`` und ``limit`` ihre Zahlen; Texte bildet die Oberfläche."""

    status: str
    code: str
    value: RationalAmount | None = None
    limit: RationalAmount | None = None
    subject: str | None = None


@dataclass(frozen=True, slots=True)
class CheckRow:
    instrument_id: str
    asset_class: str
    amount: RationalAmount | None
    weight: RationalAmount | None
    ter: RationalAmount | None              # in Prozent
    target: RationalAmount | None
    status: str
    reasons: tuple[Reason, ...]
    limit: RationalAmount | None            # greifende Obergrenze als Anteil


def check_position(instrument_id: str, asset_class: str, amount, weight, ter, isin: str | None, rules: PortfolioRules,
                   short_classes: Mapping[str, tuple[RationalAmount, RationalAmount]], look: LookThrough | None, partial: bool = False) -> CheckRow:
    """Alle gespeicherten Regeln auf eine Position anwenden. Reihenfolge: über Grenze, überprüfen, unter Ziel, Daten fehlen."""
    is_fund = asset_class in FUND_CLASSES
    targets = dict(rules.positions)
    target = _ratio(targets[instrument_id]) if instrument_id in targets else None
    maximum = rules.max_fund if is_fund else rules.max_single if asset_class == "stock" else None
    reasons, checked = [], False
    if weight is None:
        if rules != PortfolioRules(tolerance=rules.tolerance) or short_classes:
            reasons.append(Reason("daten", "kurswert"))
    else:
        if partial:  # in einem weiteren Depot ohne Kurswert: Der bekannte Anteil ist eine Untergrenze
            reasons.append(Reason("daten", "teilwert"))
        if asset_class not in KNOWN_CLASSES and (rules.max_single is not None or rules.max_fund is not None):
            reasons.append(Reason("daten", "klasse"))
        if maximum is not None:
            checked = True
            if _ratio(maximum) < weight:
                reasons.append(Reason("ueber", "hoechstanteil", weight, _ratio(maximum)))
        if target is not None:
            checked = True
            tolerance = _ratio(rules.tolerance)
            if target + tolerance < weight:
                reasons.append(Reason("ueber", "ziel", weight, target))
            elif weight < target - tolerance:
                reasons.append(Reason("unter", "ziel", weight, target))
        if rules.min_position is not None:
            checked = True
            minimum = RationalAmount.from_decimal(format(rules.min_position, "f"))
            if amount < minimum:
                reasons.append(Reason("pruefen", "klein", amount, minimum))
        if is_fund and rules.max_ter is not None:
            limit = RationalAmount.from_decimal(format(rules.max_ter, "f"))
            if ter is None:
                reasons.append(Reason("daten", "ter"))
            else:
                checked = True
                if limit < ter:
                    reasons.append(Reason("pruefen", "teuer", ter, limit))
        if is_fund and rules.max_overlap is not None and look is not None:
            if isin not in look.covered:
                reasons.append(Reason("daten", "positionsliste"))
            else:
                checked = True
                for pair in look.pairs:
                    if isin in (pair.left, pair.right) and pair.overlap * 100 > float(rules.max_overlap):
                        reasons.append(Reason("pruefen", "doppelt", RationalAmount.from_decimal(f"{pair.overlap:.4f}"),
                                              _ratio(rules.max_overlap), pair.right if pair.left == isin else pair.left))
        if asset_class in short_classes:
            checked = True
            reasons.append(Reason("unter", "anlageklasse", *short_classes[asset_class], asset_class))
    status = next((value for value in ("ueber", "pruefen", "unter", "daten") if any(item.status == value for item in reasons)),
                  "rahmen" if checked else "ohne")
    limits = [value for value in (_ratio(maximum) if maximum is not None else None, target) if value is not None]
    return CheckRow(instrument_id, asset_class, amount, weight, ter, target, status, tuple(reasons), min(limits) if limits else None)


@dataclass(frozen=True, slots=True)
class PortfolioCheck:
    settings: object                        # AnalysisSettings
    total: RationalAmount
    rows: tuple[CheckRow, ...]
    classes: tuple                          # DriftRow je Anlageklasse
    look: LookThrough | None
    look_error: str | None
    data_revision: int


def check_portfolio(groups, unvalued, total, classes: Mapping[str, str], ters, isins, settings, drift, look, look_error,
                    data_revision) -> PortfolioCheck:
    """``groups``: (Wertpapier, Betrag, Gewicht); ``drift``: Zeilen aus ``allocation_drift`` mit den Zielgewichten."""
    short = {row.key: (row.weight, row.target) for row in drift if row.outside and row.drift is not None and row.drift < ZERO}
    held = {key: (amount, weight) for key, amount, weight in groups}
    rows = []
    for key in dict.fromkeys([*held, *unvalued]):
        amount, weight = held.get(key, (None, None))
        rows.append(check_position(key, classes.get(key) or UNKNOWN_CLASS, amount, weight, ters.get(key), isins.get(key),
                                   settings.rules, short, look, partial=key in held and key in unvalued))
    rows.sort(key=lambda row: (STATUSES.index(row.status), ZERO - (row.weight or ZERO)))
    return PortfolioCheck(settings, total, tuple(rows), tuple(drift), look, look_error, data_revision)


# Folgen eines Verkaufs -----------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SaleEffect:
    account_id: str
    kind: str                               # alles, grenze
    sale: object                            # SaleSimulation
    weight: RationalAmount | None           # Anteil des Wertpapiers danach, Erlös nicht mehr im Depot
    class_weight: RationalAmount | None     # Anteil seiner Anlageklasse danach
    note: str | None


def quantity_to_limit(amount: RationalAmount, total: RationalAmount, limit: RationalAmount, price: RationalAmount) -> RationalAmount:
    """Stückzahl, nach deren Verkauf der Anteil genau die Grenze trifft, wenn der Erlös das Depot verlässt."""
    return (amount - limit * total) / (ONE - limit) / price


def sale_effects(positions, simulate, amount, class_amount, total, limit) -> tuple[SaleEffect, ...]:
    """Je Depot: ganze Position verkaufen und, falls das Wertpapier über der Grenze liegt, nur bis zur Grenze."""
    result = []
    for position in positions:
        wanted = [("alles", position.quantity)]
        if limit is not None and limit < ONE and position.price is not None and ZERO < position.price and ZERO < total and limit * total < amount:
            needed = quantity_to_limit(amount, total, limit, position.price)
            if needed < position.quantity:
                wanted.insert(0, ("grenze", needed))
        for kind, quantity in wanted:
            sale = simulate(position, quantity)
            left = total - sale.proceeds if sale.proceeds is not None else None
            known = left is not None and ZERO < left
            result.append(SaleEffect(position.account_id, kind, sale, (amount - sale.proceeds) / left if known else None,
                                     (class_amount - sale.proceeds) / left if known else None, position.problem or position.tax_note))
    return tuple(result)


# Neues Geld ----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class NewMoneyRow:
    key: str
    before: RationalAmount
    share: RationalAmount                   # auf Cent gerundeter Teil des neuen Geldes
    after_weight: RationalAmount
    target: RationalAmount


def distribute_new_money(amount: RationalAmount, drift, total: RationalAmount) -> tuple[NewMoneyRow, ...]:
    """Betrag ohne Verkäufe so auf die Anlageklassen verteilen, dass die Summe der quadrierten Zielabweichungen am kleinsten ist.

    Je Klasse max(0, Fehlbetrag − λ) mit gemeinsamem λ; Rundung auf Cent nach dem größten Rest, Summe bleibt exakt."""
    rows = [row for row in drift if row.target is not None]
    after = total + amount
    needs = {row.key: row.target * after - row.amount for row in rows}
    ordered = sorted(needs.values(), reverse=True)
    level, running = ZERO, ZERO
    for count, need in enumerate(ordered, 1):
        running = running + need
        candidate = (running - amount) / RationalAmount(count)
        if candidate < need:
            level = candidate
    cents = {}
    for key, need in needs.items():
        value = (need - level) * HUNDRED if level < need else ZERO
        cents[key] = (value.numerator // value.denominator, value)
    missing = int((amount * HUNDRED).numerator // (amount * HUNDRED).denominator) - sum(whole for whole, _value in cents.values())
    for key in sorted(cents, key=lambda item: cents[item][1] - RationalAmount(cents[item][0]), reverse=True)[:max(missing, 0)]:
        cents[key] = (cents[key][0] + 1, cents[key][1])
    return tuple(NewMoneyRow(row.key, row.amount, RationalAmount(cents[row.key][0], 100),
                             (row.amount + RationalAmount(cents[row.key][0], 100)) / after, row.target) for row in rows)
