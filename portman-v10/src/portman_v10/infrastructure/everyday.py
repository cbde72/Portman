"""Datenbeschaffung für den Überblick (V10-388), nur lesend. Pauschbetrag und Sparziel stehen als Anzeigeeinstellung in
``ueberblick.json`` im Datenordner (kein Buchungsinhalt)."""

from __future__ import annotations

import json
import os
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from portman_v10.application.annual_forecast import _all_pages, build_annual_forecast, forecast_sum
from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.application.everyday import (
    EverydaySettings, ExemptionNeed, HintReport, Hint, MonthAmount, MonthReport, SavingsGoal, drift_hints, exemption_hints,
    exemption_plan, missing_payments, savings_projection, stale_accounts, term_hints)
from portman_v10.application.price_marks import mark_hints
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.price_sources import source_hints

EVERYDAY_NAME = "ueberblick.json"
ZERO = RationalAmount(0)


def load_everyday(folder: Path) -> EverydaySettings:
    """Fehlende oder beschädigte Datei: Vorgaben ohne Sparziel."""
    try:
        raw = json.loads((folder / EVERYDAY_NAME).read_text(encoding="utf-8"))
        goal = raw.get("goal")
        settings = EverydaySettings(int(raw["allowance"]) if raw["allowance"] is not None else None, SavingsGoal(
            *(Decimal(goal[key]) for key in ("target", "monthly", "rate", "inflation")), goal["basis"],
            date.fromisoformat(goal["until"]) if goal.get("until") else None) if goal else None)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation):
        return EverydaySettings()
    return EverydaySettings() if settings.problem() else settings


def save_everyday(folder: Path, settings: EverydaySettings) -> EverydaySettings:
    problem = settings.problem()
    if problem:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, problem)
    goal = settings.goal
    raw = {"allowance": settings.allowance, "goal": {
        **{key: format(getattr(goal, key), "f") for key in ("target", "monthly", "rate", "inflation")}, "basis": goal.basis,
        "until": goal.until.isoformat() if goal.until else None} if goal else None}
    target = folder / EVERYDAY_NAME
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, target)
    return settings


def _exact(value) -> RationalAmount | None:
    return RationalAmount.from_decimal(value.text) if value is not None else None


def account_activity(service, accounts, as_of: date) -> dict[str, set[date]]:
    """Tage mit Buchung, Depotreport oder bestätigtem Banksaldo je aktivem Konto in den letzten 400 Tagen."""
    since = (as_of - timedelta(days=400)).isoformat()
    active = {account.account_id for account in accounts if account.active}
    found = {account_id: set() for account_id in active}
    connection = service.store.connect()
    try:
        rows = connection.execute(
            "SELECT DISTINCT p.account_id,e.booking_date FROM positions p JOIN events e ON e.event_id=p.event_id "
            "WHERE e.booking_date BETWEEN ? AND ? AND NOT EXISTS (SELECT 1 FROM opening_entries o WHERE o.event_id=e.event_id) "
            "UNION SELECT DISTINCT depot_account_id,as_of FROM depot_report_snapshots WHERE as_of BETWEEN ? AND ?",
            (since, as_of.isoformat()) * 2).fetchall()
    finally:
        connection.close()
    for account_id, day in rows:
        if account_id in active:
            found[account_id].add(date.fromisoformat(day[:10]))
    for account_id, values in service._online_confirmations().items():
        if account_id in active:
            found[account_id].update(day for day, _value in values)
    return found


def _missing(service, accounts, as_of: date):
    depots = tuple(account.account_id for account in accounts if account.kind == "position" and account.active)
    if not depots:
        return ()
    payments = service.get_payments(as_of - timedelta(days=560), as_of, "dividends", "month", (), "EUR")
    holdings = service.get_depot_holdings(as_of, depots, include_history=False, include_closed=False, include_costs=False,
                                          include_evidence=False)
    held = {item.instrument_id for item in holdings.items if item.current_quantity is not None and ZERO < item.current_quantity}
    return missing_payments([(entry.instrument_id, entry.date, entry.amount) for entry in payments.entries], held, as_of)


def build_exemption_plan(service, as_of: date):
    settings = service.get_everyday_settings()
    forecast = build_annual_forecast(service, as_of)
    expected = {row.tax_subject_id: forecast_sum((row.taxable_income, row.taxable_advance)) for row in forecast.tax_subjects}
    needs = []
    for subject in _all_pages(service.list_tax_subjects):
        summary = service.get_tax_summary(subject.tax_subject_id, as_of.year, as_of)
        overview = service.get_tax_year_overview(as_of.year, subject.tax_subject_id)
        taxes = [item for item in overview.totals if item.component_type in ("tax", "advance_tax") and item.subtype in
                 ("CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE", "CHURCH_TAX") and item.currency == "EUR"]
        unknown = any(item.amount is None for item in taxes)
        need = expected.get(subject.tax_subject_id)
        needs.append(ExemptionNeed(
            subject.tax_subject_id, subject.bank_owner_context, _exact(summary.order.amount) if summary.order else None,
            _exact(summary.used), _exact(summary.bank_available if summary.bank_available is not None else summary.available),
            None if unknown else sum((_exact(item.amount) for item in taxes), ZERO),
            need.amount if need else ZERO, need.incomplete if need else False))
    return exemption_plan(sorted(needs, key=lambda row: row.label.casefold()), settings.allowance, as_of.year, forecast.data_revision)


def _mark_hints(service, as_of: date):
    marks = service.get_price_marks()
    return mark_hints(marks, service.get_mark_quotes(tuple(marks), as_of), as_of) if marks else ()


def build_hints(service, as_of: date) -> HintReport:
    """Alle Hinweise; scheitert eine Prüfung, laufen die übrigen weiter und die Lücke wird genannt."""
    accounts = _all_pages(service.list_accounts)
    active = {account.account_id for account in accounts if account.active}
    settings = service.get_analysis_settings()
    checks = (
        ("Kontosalden", lambda: tuple(Hint("saldo", True, gap.account_id, gap.day, gap=gap) for gap in service.list_statement_gaps())),
        ("Laufzeiten", lambda: term_hints(service.list_cash_terms(), active, as_of)),
        ("Freistellungsaufträge", lambda: exemption_hints(build_exemption_plan(service, as_of))),
        ("Zielgewichte", lambda: drift_hints(service.get_allocation_drift(as_of)) if settings.targets else ()),
        ("Kursmarken", lambda: _mark_hints(service, as_of)),
        ("Dividenden", lambda: tuple(Hint("dividende", False, item.instrument_id, item.expected, item.previous_amount)
                                     for item in _missing(service, accounts, as_of))),
        ("Kontobewegungen", lambda: tuple(Hint("konto", False, item.account_id, item.last, days=(as_of - item.last).days)
                                          for item in stale_accounts(account_activity(service, accounts, as_of), as_of))),
        ("Kursquellen", lambda: source_hints(service.store.path.parent, as_of)),
    )
    hints, failed = [], []
    for name, check in checks:
        try:
            hints.extend(check())
        except (ApplicationError, OSError, ValueError):
            failed.append(name)
    return HintReport(as_of, tuple(sorted(hints, key=lambda item: not item.urgent)), tuple(failed), bool(settings.targets))


def _euro_total(totals) -> MonthAmount:
    euro = next((item for item in totals if item.currency == "EUR"), None)
    if euro is None:
        return MonthAmount(ZERO if not totals else None, not totals)
    return MonthAmount(_exact(euro.amount), not any(item.unavailable_count for item in totals if item.currency in (None, "EUR")))


def build_month_report(service, year: int, month: int, today: date) -> MonthReport:
    start = date(year, month, 1)
    if start > today:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Der Monat liegt in der Zukunft.")
    end = min(date(year, month, monthrange(year, month)[1]), today)
    before = start - timedelta(days=1)
    accounts = _all_pages(service.list_accounts)
    first, last = service.get_wealth_by_institution(before), service.get_wealth_by_institution(end)
    returns = service.get_period_returns(today, (), "EUR")
    period = next((item for item in returns.months if item.period_start == start), None)
    parts = {}
    if returns.account_ids:
        bridge = service.get_performance_bridge(before, end, returns.account_ids, "EUR")
        parts = {row.category: MonthAmount(row.amount, row.completeness == "complete") for row in bridge.categories}
    dividends, interest = (service.get_payments(before, end, mode, "month", (), "EUR") for mode in ("dividends", "interest"))
    entries = [*dividends.entries, *interest.entries]
    entries.sort(key=lambda entry: (entry.amount is None, -(entry.amount.numerator / entry.amount.denominator) if entry.amount else 0, entry.event_id))
    return MonthReport(
        start, end, (_euro_total(first.wealth), _euro_total(last.wealth)), (_euro_total(first.cash), _euro_total(last.cash)), parts,
        period.ratio if period else None, period.status if period else "unknown",
        MonthAmount(dividends.total, dividends.total_completeness == "complete"),
        MonthAmount(interest.total, interest.total_completeness == "complete"), tuple(entries),
        tuple(item for item in _missing(service, accounts, min(today, end + timedelta(days=60))) if start <= item.expected <= end),
        stale_accounts(account_activity(service, accounts, end), end), last.data_revision)


def build_savings_projection(service, goal: SavingsGoal, today: date):
    """Ausgangswert ist das bekannte EUR-Vermögen von heute (gesamt oder nur Depots)."""
    totals = service.get_wealth_by_institution(today)
    wealth, cash = _euro_total(totals.wealth), _euro_total(totals.cash)
    if wealth.amount is None or (goal.basis == "depots" and cash.amount is None):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Das heutige Vermögen ist nicht bekannt; ohne Ausgangswert gibt es keine Hochrechnung.")
    start = wealth.amount - cash.amount if goal.basis == "depots" else wealth.amount
    return savings_projection(Decimal(start.display(2)), goal, today, not wealth.complete)
