"""Kachel „Cash“ im Dashboard (V10-362): Kontenauswahl (Datei neben der Datenbank) und Werte aus Bestandsindex und Zahlungen."""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path
from threading import Lock

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.application.dashboard_cash import ZERO, CashTile, accrual_period, balance_days, cash_tile
from portman_v10.domain.rational import RationalAmount

SELECTION_NAME = "dashboard-konten.json"
EARLIER_POSTING_DAYS = 400  # so weit zurück wird die vorherige Zinsgutschrift gesucht (jährliche Gutschrift)
_WRITE_LOCK = Lock()


def load_selection(folder: Path) -> tuple[str, ...]:
    """Gewählte Konten; fehlende oder beschädigte Datei: keine Auswahl."""
    try:
        values = json.loads((folder / SELECTION_NAME).read_text(encoding="utf-8"))["cash"]
        return tuple(dict.fromkeys(value for value in values if isinstance(value, str)))
    except (OSError, ValueError, KeyError, TypeError):
        return ()


def select_account(workflow, account_id: str, selected: bool) -> tuple[str, ...]:
    account = workflow.get_account(account_id)
    if account.kind != "cash":
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur Geldkonten können in der Kachel „Cash“ stehen.")
    folder = workflow.store.path.parent
    with _WRITE_LOCK:
        values = tuple(value for value in load_selection(folder) if value != account_id) + ((account_id,) if selected else ())
        target = folder / SELECTION_NAME
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps({"cash": values}, indent=2), encoding="utf-8")
        os.replace(temporary, target)
    return values


def build_cash_tile(workflow, as_of: date) -> CashTile:
    chosen = load_selection(workflow.store.path.parent)
    start = as_of - timedelta(days=364)  # 365 Tage einschließlich Stichtag
    accounts, cursor = [], None
    while chosen:
        page = workflow.list_accounts(cursor, 500)
        accounts += [item for item in page.items if item.account_id in chosen and item.active and item.kind == "cash"]
        cursor = page.next_cursor
        if cursor is None:
            break
    if not accounts:
        return cash_tile((), {}, {}, {}, None, len(chosen), start, as_of, None)
    ids = tuple(account.account_id for account in accounts)
    overview = workflow.get_overview(as_of, ids)
    lines: dict[str, list] = {}
    for line in overview.lines:
        if line.instrument_id is None:
            lines.setdefault(line.account_id, []).append(line)
    balances = {}
    for account in accounts:
        own = lines.get(account.account_id, [])
        line = next((item for item in own if item.currency == account.currency), own[0] if own else None)
        if line is not None:
            balances[account.account_id] = (line.currency or account.currency,
                                            RationalAmount.from_decimal(line.value.text) if line.value is not None else None)
    interest: dict[str, tuple] = {}
    postings: dict[str, list[date]] = {}
    for entry in workflow.get_payments(start - timedelta(days=EARLIER_POSTING_DAYS), as_of, "interest", "year", ids).entries:
        if entry.account_id not in ids:
            continue
        postings.setdefault(entry.account_id, []).append(entry.date)
        if entry.date < start:
            continue
        amount, complete = interest.get(entry.account_id, (ZERO, True))
        interest[entry.account_id] = (None if amount is None or entry.amount is None else amount + entry.amount,
                                      complete and entry.completeness == "complete")
    weighted = {}
    for key, days in postings.items():
        period = accrual_period(days, start, as_of)
        if period is not None and key in balances:
            weighted[key] = balance_days(_history(workflow, key, balances[key][0], *period), *period)
    totals = workflow.get_wealth_by_institution(as_of)
    wealth = next((item.amount for item in totals.wealth if item.currency == "EUR"), None)
    return cash_tile(accounts, balances, interest, weighted, RationalAmount.from_decimal(wealth.text) if wealth is not None else None,
                     len(chosen), start, as_of, overview.data_revision)


def _history(workflow, account_id: str, currency: str, start: date, as_of: date) -> tuple[tuple[date, RationalAmount | None], ...]:
    """Änderungstage im Zeitraum, davor der am Vortag gültige Stand."""
    points = []
    before = next((line for line in workflow.get_overview(start - timedelta(days=1), (account_id,)).lines
                   if line.instrument_id is None and line.currency == currency), None)
    if before is not None:
        points.append((start - timedelta(days=1), RationalAmount.from_decimal(before.value.text) if before.value is not None else None))
    cursor = None
    while True:
        page = workflow.list_balance_history((account_id,), None, currency, start, as_of, cursor, 500)
        points += [(item.as_of, RationalAmount.from_decimal(item.value.text) if item.value is not None else item.rational_value)
                   for item in page.items if item.instrument_id is None]
        cursor = page.next_cursor
        if cursor is None:
            break
    return tuple(sorted(points, key=lambda point: point[0]))
