"""V10-219/V10-220: Vorabpauschale nach § 18 InvStG und Teilfreistellung nach § 20 InvStG (reine Rechenregel).

Exakte Bruchrechnung (RationalAmount); gerundet wird nur in der Anzeige. Fehlende Eingangsgröße ergibt „unbekannt“
(None) statt 0. Keine Persistenz, keine Kurs- oder Bestandsermittlung – die liefert der Aufrufer.
"""
from dataclasses import dataclass
from datetime import date

from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
SEVEN_TENTHS = RationalAmount(7, 10)


@dataclass(frozen=True, slots=True)
class AdvancePerUnit:
    base_yield: RationalAmount           # Rücknahmepreis Jahresanfang × Basiszins × 0,7
    cap: RationalAmount | None           # Mehrbetrag: Preis Jahresende − Jahresanfang + Ausschüttungen (None = ohne Deckel)
    advance: RationalAmount              # gedeckelter Basisertrag − Ausschüttungen, mindestens 0


def advance_per_unit(price_start: RationalAmount, price_end: RationalAmount | None, base_rate: RationalAmount,
                     distributions: RationalAmount) -> AdvancePerUnit:
    """Je Anteil. ``price_end=None`` rechnet ohne Deckel (Obergrenze der Prognose)."""
    if not ZERO < base_rate:
        return AdvancePerUnit(ZERO, None if price_end is None else price_end - price_start + distributions, ZERO)
    base_yield = price_start * base_rate * SEVEN_TENTHS
    capped = base_yield
    cap = None
    if price_end is not None:
        cap = price_end - price_start + distributions
        limit = cap if ZERO < cap else ZERO
        capped = limit if limit < capped else capped
    advance = capped - distributions
    return AdvancePerUnit(base_yield, cap, advance if ZERO < advance else ZERO)


def month_factor(acquired: date, year: int) -> RationalAmount:
    """Zwölftelung (§ 18 Abs. 2 InvStG): je vollem Monat vor dem Erwerbsmonat ein Zwölftel weniger; früher erworben = 1."""
    if acquired.year < year:
        return RationalAmount(1)
    if acquired.year > year:
        return ZERO
    return RationalAmount(13 - acquired.month, 12)


NO_ADVANCE_YEARS = frozenset({2021, 2022})  # negativer Basiszins laut BMF: keine Vorabpauschale
FIRST_ADVANCE_YEAR = 2018
# Vom BMF veröffentlichte Basiszinsen abgeschlossener Jahre (§ 18 Abs. 4 InvStG); eine eigene Eingabe hat Vorrang.
PUBLISHED_BASE_RATES = {2018: "0.0087", 2019: "0.0052", 2020: "0.0007", 2021: "-0.0045", 2022: "-0.0005"}
START_PRICE_DAYS = 10          # so lange nach Neujahr gilt ein Kurs als erster Kurs des Jahres
PRICE_TOLERANCE = RationalAmount(1, 100)


def within_price_tolerance(difference: RationalAmount | None, stated: str | None) -> bool:
    """Abweichung bis 1 % des belegten Betrags: Börsenschlusskurs statt Rücknahmepreis der Fondsgesellschaft."""
    if difference is None or stated is None:
        return False
    amount = RationalAmount.from_decimal(stated)
    return difference * difference < (amount * PRICE_TOLERANCE) * (amount * PRICE_TOLERANCE)


def reversed_notices(amounts) -> set[str]:
    """Kennungen von Mitteilungen, die sich gegenseitig aufheben (Storno). ``amounts``: (Kennung, Gruppe, Betrag oder None)."""
    known, result = [(key, group, amount) for key, group, amount in amounts if amount is not None and amount != ZERO], set()
    for key, group, amount in known:
        if not amount < ZERO:
            continue
        match = next((other for other, other_group, value in known
                      if other_group == group and other not in result and value == ZERO - amount), None)
        if match is not None:
            result |= {key, match}
    return result


def allocate_to_lots(total: RationalAmount, lots, year: int) -> dict[str, RationalAmount]:
    """Belegte Vorabpauschale eines Kalenderjahres je Stück der am Jahresende offenen Kaufposten (Kennung, Kaufdatum, Stück).

    Gewichtet wie bei der Berechnung nach § 18 Abs. 2 InvStG; ohne Kaufdatum ist keine Zuordnung möglich (leer)."""
    if any(acquired is None for _key, acquired, _quantity in lots):
        return {}
    factors = {key: month_factor(acquired, year) for key, acquired, _quantity in lots}
    weight = sum((quantity * factors[key] for key, _acquired, quantity in lots), ZERO)
    return {key: total * factor / weight for key, factor in factors.items()} if ZERO < weight else {}


def weighted_units(year_end_units: RationalAmount, lots_in_year, year: int) -> RationalAmount:
    """Stücke am Jahresende, gewichtet nach Erwerbsmonat. FIFO: verbleibend sind die jüngsten Tranchen, daher werden
    die im Jahr erworbenen Tranchen (Anschaffungsdatum, Stück) vom jüngsten her zugeordnet; der Rest gilt als vorher
    erworben (Faktor 1)."""
    remaining = year_end_units
    weighted = ZERO
    for acquired, quantity in sorted(lots_in_year, key=lambda item: item[0], reverse=True):
        if not ZERO < remaining:
            break
        used = quantity if quantity < remaining else remaining
        weighted = weighted + used * month_factor(acquired, year)
        remaining = remaining - used
    return weighted + (remaining if ZERO < remaining else ZERO)


def taxable_after_partial_exemption(advance: RationalAmount, rate: RationalAmount) -> RationalAmount:
    return advance * (RationalAmount(1) - rate)


CAPITAL_GAINS_TAX_RATE = RationalAmount(1, 4)
SOLIDARITY_RATE = RationalAmount(55, 1000)


def expected_tax_without_church_tax(taxable: RationalAmount, exemption_available: RationalAmount) -> RationalAmount:
    """KapSt 25 % zuzüglich Soli 5,5 % der KapSt auf den Teil über der verfügbaren Freistellung (ohne Kirchensteuer)."""
    base = taxable - exemption_available
    if not ZERO < base:
        return ZERO
    capital_gains = base * CAPITAL_GAINS_TAX_RATE
    return capital_gains + capital_gains * SOLIDARITY_RATE


def compare(computed: RationalAmount | None, stated: str | None) -> tuple[RationalAmount | None, str]:
    """Abweichung berechnet − belegt und Einstufung: match (≤ 0,01), rounding (≤ 0,10), deviation, unknown."""
    if computed is None or stated is None:
        return None, "unknown"
    difference = computed - RationalAmount.from_decimal(stated)
    magnitude = difference if not difference < ZERO else ZERO - difference
    if not RationalAmount(1, 100) < magnitude:
        return difference, "match"
    if not RationalAmount(1, 10) < magnitude:
        return difference, "rounding"
    return difference, "deviation"
