"""V10-452: Eingaben des Rebalancing-Simulators aus dem Bestand und Ablage des Plans als ``rebalancing-plan.json``."""
from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.application.rebalancing_simulation import (
    Group, PlannedTrade, RebalancingPlan, RebalancingSimulation, TaxAssumption, TaxState, propose_sales, rational, simulate_plan)
from portman_v10.domain.rational import RationalAmount

PLAN_NAME = "rebalancing-plan.json"
HUNDRED = RationalAmount(100)
_NUMBERS = ("fee_fixed", "fee_percent", "fee_max", "threshold", "min_order", "max_tax")
_AMOUNTS = ("exemption", "stock_pot", "other_pot", "church")


def _number(value) -> Decimal | None:
    return Decimal(value) if value is not None else None


def _text(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def load_plan(folder: Path) -> RebalancingPlan:
    try:
        raw = json.loads((folder / PLAN_NAME).read_text(encoding="utf-8"))
        plan = RebalancingPlan(
            tuple(PlannedTrade(item["side"], item["account_id"], item["instrument_id"], _number(item["value"]), _number(item["fee"])) for item in raw["trades"]),
            assumptions=tuple(TaxAssumption(item["subject_id"], *(_number(item[name]) for name in _AMOUNTS),
                                            date.fromisoformat(item["entered_on"]) if item.get("entered_on") else None)
                              for item in raw["assumptions"]),
            basis=raw["basis"], max_fee_percent=_number(raw.get("max_fee_percent", "2")), **{name: _number(raw[name]) for name in _NUMBERS})
        if None in (plan.fee_fixed, plan.fee_percent, plan.threshold, plan.min_order) or plan.problem():
            raise ValueError("ungültiger Plan")
    except FileNotFoundError:
        return RebalancingPlan()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation) as failure:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"{PLAN_NAME} ist nicht lesbar.") from failure
    return plan


def save_plan(folder: Path, plan: RebalancingPlan) -> None:
    if problem := plan.problem():
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, problem)
    raw = {"trades": [{"side": item.side, "account_id": item.account_id, "instrument_id": item.instrument_id,
                       "value": _text(item.value), "fee": _text(item.fee)} for item in plan.trades],
           "assumptions": [{"subject_id": item.subject_id, **{name: _text(getattr(item, name)) for name in _AMOUNTS},
                            "entered_on": item.entered_on.isoformat() if item.entered_on else None} for item in plan.assumptions],
           "basis": plan.basis, "max_fee_percent": _text(plan.max_fee_percent), **{name: _text(getattr(plan, name)) for name in _NUMBERS}}
    temporary = folder / f"{PLAN_NAME}.tmp"
    temporary.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, folder / PLAN_NAME)


def _pages(method):
    items, cursor = [], None
    while True:
        page = method(cursor, 100)
        items.extend(page.items)
        cursor = page.next_cursor
        if not cursor:
            return tuple(items)


def loss_pot_review(service, year: int, today: date):
    """Topfstände je Bank und Steuerbezug wie auf der Seite „Steuern“."""
    from portman_v10.application.loss_pot_reconciliation import review_loss_pot_history

    accounts = _pages(service.list_accounts)
    banks = {account.institution.strip() for account in accounts if account.institution and account.institution.strip()}
    settings = {bank.casefold(): service.get_tax_institution_setting(bank).track_loss_pots for bank in banks}
    return review_loss_pot_history(
        year, service.first_loss_pot_reference_year(year), accounts, _pages(service.list_instruments), _pages(service.list_tax_subjects),
        service.get_realized_gains(year).items, service.list_loss_offsets(year), today, service.list_loss_offsets, service.list_loss_pot_activity,
        institution_settings=settings, manual_openings=service.list_loss_pot_openings(year))


def _amount(value):
    return RationalAmount.from_decimal(value.text) if value is not None else None


def tax_states(service, today: date, account_ids):
    """Steuerstand je Bezug der Depots und Zuordnung Depot → Bezug. Depots ohne eindeutigen Bezug stehen für sich."""
    accounts = {item.account_id: item for item in _pages(service.list_accounts)}
    owners: dict = {}
    for subject in _pages(service.list_tax_subjects):
        for account_id in subject.account_ids:
            owners.setdefault(account_id, []).append(subject)
    pots = {(row.bank.casefold(), row.scope_id, row.pot): row for row in loss_pot_review(service, today.year, today)}
    states, subject_of = {}, {}
    for account_id in dict.fromkeys(account_ids):
        found, account = owners.get(account_id, ()), accounts[account_id]
        subject = found[0] if len(found) == 1 else None
        key = subject.tax_subject_id if subject else account_id
        subject_of[account_id] = key
        if key in states:
            continue
        exemption = following = as_of = None
        if subject:
            summary = service.get_tax_summary(key, today.year, today)
            exemption, as_of = _amount(summary.free), summary.free_as_of
            # V10-492: Der Kern kennt die Übernahme aus Vorjahren; maßgeblich ist der Jahresbeginn, sonst der Stand am Jahresende.
            order = (service.get_tax_summary(key, today.year + 1, date(today.year + 1, 1, 1)).order
                     or service.get_tax_summary(key, today.year + 1).order)
            if order is None:
                order = service.get_latest_exemption_order(key, today.year)
                if order is not None and order.valid_to is not None and order.valid_to < date(today.year + 1, 1, 1):
                    order = None
            following = _amount(order.amount) if order is not None else None
        bank = ((account.institution or "").strip() or "Bank nicht zugeordnet").casefold()
        found_pots = {name: pots.get((bank, key, pot)) for name, pot in (("stock_pot", "STOCK_LOSSES"), ("other_pot", "OTHER_LOSSES"))}
        values = {name: row.available if row else None for name, row in found_pots.items()}
        states[key] = TaxState(key, subject.bank_owner_context if subject else account.name, exemption, values["stock_pot"], values["other_pot"],
                               RationalAmount(0) if subject and subject.no_church_tax else None, following, exemption_as_of=as_of,
                               bank_pots=tuple(name for name, row in found_pots.items() if row and row.available != row.current))
    return states, subject_of


def with_assumptions(states, assumptions, today: date):
    """Eigene Angaben haben Vorrang vor dem Stand aus Portman; Beträge aus einem anderen Jahr gelten nicht mehr."""
    own, result = {item.subject_id: item for item in assumptions}, {}
    for key, state in states.items():
        changes = {name: rational(value) for name in _AMOUNTS
                   if key in own and (name == "church" or not own[key].outdated(today)) and (value := getattr(own[key], name)) is not None}
        result[key] = replace(state, own=tuple(changes), **changes)
    return result


def _targets(service, plan, today):
    """Gruppen mit Ziel und Zuordnung der Wertpapiere nach der gewählten Grundlage."""
    if plan.basis == "klassen":
        weighting = service.get_portfolio_weighting(today, (), "EUR")
        drift = service.get_allocation_drift(today)
        assets = next(item for item in weighting.dimensions if item.key == "asset")
        masters = service._all_instruments()
        groups = tuple(Group(row.key, row.amount, row.target) for row in drift if row.target is not None)
        return groups, {item.key: ((masters[item.key].asset_type, RationalAmount(1)),) for item in assets.groups if item.key in masters}
    report = service.get_scheme_report(today)
    return (tuple(Group(row.key, row.amount, row.target) for row in report.rows if row.leaf),
            {item.instrument_id: tuple((key, rational(value) / HUNDRED) for key, value in item.parts) for item in report.positions})


def _holdings_and_taxes(service, today):
    """Bestand, Kaufposten und Steuerstand hängen nur vom Datenstand ab; nach jeder Planänderung neu zu lesen, kostete Sekunden."""
    from portman_v10.infrastructure.portfolio_health import open_positions

    key = service.get_result_stamp(), today
    known = getattr(service, "_rebalancing_base", None)
    if known is not None and known[0] == key:
        return known[1]
    holdings = service.get_depot_holdings(today, (), include_history=False, include_closed=False)
    classes = {item: master.asset_type for item, master in service._all_instruments().items()}
    positions = open_positions(service.store, holdings, classes, today)
    value = positions, classes, *tax_states(service, today, [item.account_id for item in positions]), holdings.data_revision
    if service.get_result_stamp() == key[0]:
        service._rebalancing_base = key, value
    return value


def _inputs(service, plan, today):
    positions, classes, states, subject_of, revision = _holdings_and_taxes(service, today)
    return (positions, classes, with_assumptions(states, plan.assumptions, today), subject_of,
            *_targets(service, plan, today)), revision, tuple(states.values())


def simulate(service, plan: RebalancingPlan, today: date) -> RebalancingSimulation:
    """Immer über alle Depots: Der Plan kann Aufträge mehrerer Banken enthalten, und die Ziele gelten gemeinsam."""
    inputs, revision, known = _inputs(service, plan, today)
    return RebalancingSimulation(plan, today, simulate_plan(plan, *inputs), inputs[0], tuple(inputs[2].values()), bool(inputs[4]), revision, known)


def propose(service, plan: RebalancingPlan, today: date, account_ids=()):
    """Verkäufe des Plans durch einen Vorschlag ersetzen, bei Depotauswahl nur aus diesen Depots; Käufe und Angaben bleiben."""
    inputs, _revision, _known = _inputs(service, plan, today)
    if not inputs[4]:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Es sind keine Ziele gespeichert.")
    positions = tuple(item for item in inputs[0] if not account_ids or item.account_id in account_ids)
    proposal = propose_sales(plan, positions, *inputs[1:])
    return replace(plan, trades=(*proposal.trades, *(item for item in plan.trades if item.side == "kauf"))), proposal
