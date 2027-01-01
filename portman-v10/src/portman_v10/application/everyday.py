"""Überblick (V10-388): Hinweise, Monatsübersicht, Verteilung des Pauschbetrags und Sparziel. Reine Berechnungen."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, localcontext

from portman_v10.application.recurring import _add_months
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
FLAT_TAX = RationalAmount(26375, 100000)   # 25 % zuzüglich 5,5 % Soli, ohne Kirchensteuer
TERM_NOTICE_DAYS = 45                      # Festgeld: so lange vor dem Ende hinweisen
PAYMENT_TOLERANCE_DAYS = 45                # Zahltag darf um so viele Tage vom Vorjahr abweichen
PAYMENT_OVERDUE_DAYS = 21                  # so lange nach dem erwarteten Tag warten
MAX_GOAL_YEARS = 60
NOTABLE_SPARE = RationalAmount(25)         # kleinere Reste bei einer Bank lohnen keinen Hinweis


# Einstellungen -------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SavingsGoal:
    target: Decimal
    monthly: Decimal = Decimal(0)
    rate: Decimal = Decimal(5)        # angenommene Rendite, % p. a.
    inflation: Decimal = Decimal(2)   # % p. a.
    basis: str = "wealth"             # wealth = Gesamtvermögen, depots = nur Depots
    until: date | None = None         # gewünschter Termin

    def problem(self) -> str | None:
        numbers = (self.target, self.monthly, self.rate, self.inflation)
        if not all(value.is_finite() for value in numbers):
            return "Bitte gültige Zahlen eingeben."
        if not 0 < self.target <= 10 ** 9:
            return "Das Sparziel muss über 0 € und höchstens bei 1 Milliarde Euro liegen."
        if not 0 <= self.monthly <= 10 ** 7:
            return "Die Sparrate darf nicht negativ sein."
        if not -20 <= self.rate <= 30:
            return "Die Rendite muss zwischen −20 und 30 % liegen."
        if not -5 <= self.inflation <= 20:
            return "Die Inflation muss zwischen −5 und 20 % liegen."
        if self.basis not in ("wealth", "depots"):
            return "Unbekannte Grundlage für das Sparziel."
        return None


@dataclass(frozen=True, slots=True)
class EverydaySettings:
    allowance: int | None = None       # Sparer-Pauschbetrag in Euro (1.000/2.000); None = aus den Aufträgen ableiten
    goal: SavingsGoal | None = None

    def problem(self) -> str | None:
        if self.allowance not in (None, 1000, 2000):
            return "Der Sparer-Pauschbetrag beträgt 1.000 € oder bei Zusammenveranlagung 2.000 €."
        return self.goal.problem() if self.goal is not None else None


# Fehlende Zahlungen und veraltete Konten -----------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ExpectedPayment:
    instrument_id: str
    previous: date
    expected: date
    previous_amount: RationalAmount | None


def missing_payments(entries, held, as_of: date) -> tuple[ExpectedPayment, ...]:
    """Dividenden des Vorjahres ohne passende Zahlung in diesem Jahr. entries: (Wertpapier, Tag, Betrag|None);
    held: heute gehaltene Wertpapiere. Je Wertpapier und Vorjahrestag höchstens ein Eintrag."""
    days: dict[str, dict[date, list]] = {}
    for instrument_id, day, amount in entries:
        if instrument_id is not None:
            days.setdefault(instrument_id, {}).setdefault(day, []).append(amount)
    tolerance = timedelta(days=PAYMENT_TOLERANCE_DAYS)
    missing = []
    for instrument_id in sorted(set(days) & set(held)):
        for day, amounts in sorted(days[instrument_id].items()):
            expected = _add_months(day, 12)
            if not as_of - timedelta(days=120) <= expected <= as_of - timedelta(days=PAYMENT_OVERDUE_DAYS):
                continue
            if any(abs(other - expected) <= tolerance for other in days[instrument_id]):
                continue
            missing.append(ExpectedPayment(instrument_id, day, expected,
                                           None if None in amounts else sum(amounts, ZERO)))
    return tuple(sorted(missing, key=lambda item: (item.expected, item.instrument_id)))


@dataclass(frozen=True, slots=True)
class StaleAccount:
    account_id: str
    last: date
    usual_gap: int                     # größter Abstand zweier Buchungstage bzw. Reports in den letzten 400 Tagen


def stale_accounts(activity, as_of: date) -> tuple[StaleAccount, ...]:
    """Konten, deren letzte Buchung länger her ist als sonst üblich. activity: Konto → Tage (Buchung, Report, Banksaldo).
    Ohne erkennbaren Rhythmus (unter vier Tagen in 400 Tagen) gibt es keinen Hinweis."""
    found = []
    for account_id, values in activity.items():
        days = sorted({day for day in values if as_of - timedelta(days=400) <= day <= as_of})
        if len(days) < 4:
            continue
        gap = max((right - left).days for left, right in zip(days, days[1:]))
        if (as_of - days[-1]).days > max(35, gap * 5 // 4):
            found.append(StaleAccount(account_id, days[-1], gap))
    return tuple(sorted(found, key=lambda item: (item.last, item.account_id)))


# Hinweise ------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Hint:
    kind: str                          # laufzeit, rebalancing, dividende, konto, freistellung, kursmarke, kursquelle, saldo
    urgent: bool
    subject: str                       # Konto-, Wertpapier- oder Klassenschlüssel
    day: date | None = None
    amount: RationalAmount | None = None
    days: int | None = None
    note: str = ""
    gap: object | None = None          # StatementGap bei „saldo“


@dataclass(frozen=True, slots=True)
class HintReport:
    as_of: date
    hints: tuple[Hint, ...]
    failed: tuple[str, ...] = ()       # Prüfungen, die nicht möglich waren
    targets_set: bool = True
    data_revision: int | None = None


def term_hints(terms, active, as_of: date) -> tuple[Hint, ...]:
    """Laufzeitende in den nächsten 45 Tagen oder bereits vorbei; nur aktive Konten."""
    rows = [(entered.days_left(as_of), account_id, entered) for account_id, entered in terms.items() if account_id in active]
    return tuple(Hint("laufzeit", left <= 14, account_id, entered.end, days=left)
                 for left, account_id, entered in sorted((row for row in rows if row[0] is not None and row[0] <= TERM_NOTICE_DAYS),
                                                         key=lambda row: (row[0], row[1])))


def drift_hints(rows) -> tuple[Hint, ...]:
    return tuple(Hint("rebalancing", False, row.key, amount=row.trade) for row in rows if row.outside)


# Freistellungsaufträge -----------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ExemptionNeed:
    tax_subject_id: str
    label: str
    order: RationalAmount | None       # Auftrag im laufenden Jahr
    used: RationalAmount | None
    available: RationalAmount | None
    withheld: RationalAmount | None    # im laufenden Jahr einbehaltene Steuer; None = unbekannt
    need: RationalAmount | None        # erwartete steuerpflichtige Erträge des Folgejahres
    need_incomplete: bool = False


@dataclass(frozen=True, slots=True)
class ExemptionProposal:
    need: ExemptionNeed
    suggested: int                     # ganze Euro


@dataclass(frozen=True, slots=True)
class ExemptionPlan:
    year: int                          # laufendes Jahr; der Vorschlag gilt für year + 1
    allowance: int
    ordered: RationalAmount            # Summe der bekannten Aufträge
    orders_unknown: int
    rows: tuple[ExemptionProposal, ...]
    spare: int                         # im Vorschlag nicht benötigter Teil des Pauschbetrags
    saving: RationalAmount             # Steuer weniger gegenüber den heutigen Aufträgen, nur bekannte Erwartungen
    data_revision: int | None = None

    @property
    def exceeded(self) -> bool:
        return RationalAmount(self.allowance) < self.ordered

    @property
    def misplaced(self) -> bool:
        """Bei einer Bank fiel Steuer an, während bei einer anderen Freistellung übrig ist."""
        return (any(row.need.withheld is not None and ZERO < row.need.withheld and row.need.available is not None
                    and not ZERO < row.need.available for row in self.rows)
                and any(row.need.available is not None and not row.need.available < NOTABLE_SPARE for row in self.rows))


def _whole_euros(value: RationalAmount) -> int:
    """Auf ganze Euro aufgerundet: Freistellungsaufträge lauten auf volle Euro."""
    return max(0, -(-value.numerator // value.denominator))


def exemption_plan(needs, allowance: int | None, year: int, data_revision=None) -> ExemptionPlan:
    """Pauschbetrag nach erwartetem Bedarf verteilen und dabei heutige Aufträge möglichst wenig ändern.
    Ohne bekannte Erwartung bleibt der heutige Auftrag stehen. Ohne festgelegten Pauschbetrag gelten 1.000 €, außer ein
    einzelner Auftrag liegt darüber: Das ist nur bei Zusammenveranlagung (2.000 €) möglich."""
    needs = tuple(needs)
    if allowance is None:
        allowance = 2000 if any(row.order is not None and RationalAmount(1000) < row.order for row in needs) else 1000
    wanted = {row.tax_subject_id: _whole_euros(row.need) if row.need is not None else _whole_euros(row.order or ZERO) for row in needs}
    current = {row.tax_subject_id: _whole_euros(row.order or ZERO) for row in needs}
    suggested, budget = dict.fromkeys(wanted, 0), allowance
    # Zuerst der schon erteilte, weiterhin benötigte Teil; danach die größten offenen Bedarfe.
    for part in ({key: min(current[key], wanted[key]) for key in wanted}, wanted):
        for key in sorted(wanted, key=lambda key: (-(part[key] - suggested[key]), key)):
            step = min(budget, part[key] - suggested[key])
            suggested[key] += step
            budget -= step

    def covered(row, order: RationalAmount) -> RationalAmount:
        return row.need if row.need < order else order
    saving = sum((covered(row, RationalAmount(suggested[row.tax_subject_id])) - covered(row, row.order or ZERO)
                  for row in needs if row.need is not None), ZERO) * FLAT_TAX
    return ExemptionPlan(year, allowance, sum((row.order for row in needs if row.order is not None), ZERO),
                         sum(row.order is None for row in needs),
                         tuple(ExemptionProposal(row, suggested[row.tax_subject_id]) for row in needs), budget, saving, data_revision)


def exemption_hints(plan: ExemptionPlan) -> tuple[Hint, ...]:
    hints = []
    if plan.exceeded:
        hints.append(Hint("freistellung", True, "summe", amount=plan.ordered - RationalAmount(plan.allowance)))
    if plan.misplaced:
        hints.append(Hint("freistellung", False, "verteilung"))
    return tuple(hints)


# Monatsübersicht -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class MonthAmount:
    amount: RationalAmount | None
    complete: bool = True


@dataclass(frozen=True, slots=True)
class MonthReport:
    start: date
    end: date                          # letzter Tag oder heute im laufenden Monat
    wealth: tuple[MonthAmount, MonthAmount]   # Anfang, Ende; nur EUR
    cash: tuple[MonthAmount, MonthAmount]
    parts: dict[str, MonthAmount] = field(default_factory=dict)   # Depotbrücke: Kategorie → Betrag
    ratio: RationalAmount | None = None
    ratio_status: str = "unknown"
    dividends: MonthAmount = MonthAmount(ZERO)
    interest: MonthAmount = MonthAmount(ZERO)
    income: tuple = ()                 # PaymentEntry, größter Betrag zuerst
    missing: tuple[ExpectedPayment, ...] = ()
    stale: tuple[StaleAccount, ...] = ()
    data_revision: int | None = None


def month_change(pair: tuple[MonthAmount, MonthAmount]) -> MonthAmount:
    first, last = pair
    if first.amount is None or last.amount is None:
        return MonthAmount(None, False)
    return MonthAmount(last.amount - first.amount, first.complete and last.complete)


# Sparziel ------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class GoalPoint:
    day: date
    value: Decimal
    paid_in: Decimal                   # Anfangsbestand und Sparraten ohne Rendite


@dataclass(frozen=True, slots=True)
class GoalScenario:
    rate: Decimal
    reached: date | None               # None: nicht innerhalb von 60 Jahren


@dataclass(frozen=True, slots=True)
class SavingsProjection:
    goal: SavingsGoal
    start: Decimal
    points: tuple[GoalPoint, ...]
    scenarios: tuple[GoalScenario, ...]    # 2 Punkte weniger, Annahme, 2 Punkte mehr
    real_target: Decimal | None            # Ziel in heutiger Kaufkraft zum Zieltermin der Annahme
    needed_monthly: Decimal | None         # nötige Sparrate bis goal.until
    incomplete: bool = False

    @property
    def reached(self) -> date | None:
        return self.scenarios[1].reached


def _monthly_factor(rate: Decimal) -> Decimal:
    return (1 + rate / 100) ** (Decimal(1) / 12)


def _months_to_target(start: Decimal, goal: SavingsGoal, rate: Decimal) -> int | None:
    factor, value = _monthly_factor(rate), start
    for month in range(MAX_GOAL_YEARS * 12 + 1):
        if value >= goal.target:
            return month
        value = value * factor + goal.monthly
    return None


def savings_projection(start: Decimal, goal: SavingsGoal, today: date, incomplete: bool = False) -> SavingsProjection:
    """Hochrechnung mit gleichbleibender Rendite und Sparrate am Monatsende; vor Steuern. Keine Buchhaltung, daher Dezimal
    mit fester Genauigkeit statt exakter Brüche."""
    with localcontext() as context:
        context.prec = 34
        scenarios = []
        for step in (Decimal(-2), Decimal(0), Decimal(2)):
            months = _months_to_target(start, goal, goal.rate + step)
            scenarios.append(GoalScenario(goal.rate + step, _add_months(today, months) if months is not None else None))
        reached = _months_to_target(start, goal, goal.rate)
        wished = (max(0, (goal.until.year - today.year) * 12 + goal.until.month - today.month - (goal.until.day < today.day))
                  if goal.until is not None else 0)
        last = min(MAX_GOAL_YEARS * 12, max(12, wished, reached if reached is not None else 30 * 12))
        horizon = -(-last // 12) * 12  # volle Jahre: gleiche Abstände im Diagramm
        factor, value, paid, points = _monthly_factor(goal.rate), start, start, []
        for month in range(horizon + 1):
            if month % 12 == 0:
                points.append(GoalPoint(_add_months(today, month), value.quantize(Decimal("0.01")), paid.quantize(Decimal("0.01"))))
            value, paid = value * factor + goal.monthly, paid + goal.monthly
        needed = None
        if wished > 0:
            growth = factor ** wished
            annuity = Decimal(wished) if factor == 1 else (growth - 1) / (factor - 1)
            needed = max(Decimal(0), (goal.target - start * growth) / annuity).quantize(Decimal("0.01"))
        real = (goal.target / (1 + goal.inflation / 100) ** (Decimal(reached) / 12)).quantize(Decimal("0.01")) if reached is not None else None
        return SavingsProjection(goal, start, tuple(points), tuple(scenarios), real, needed, incomplete)
