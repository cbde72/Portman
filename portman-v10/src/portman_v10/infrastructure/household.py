"""Haushaltsbuch (V10-397): liest Geldbuchungen der gewählten Konten und speichert Auswahl und Budgets in ``haushalt.json``.
Kategorien und Regeln stehen wie bisher in der Datenbank."""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from portman_v10.application.annual_forecast import _all_pages
from portman_v10.application.card_settlement import card_numbers
from portman_v10.application.contracts import ApplicationError, CashFlowCategoryInput, CashFlowCategoryRuleInput, ErrorCode
from portman_v10.application.household import (
    CARD, DEFAULT_CATEGORIES, OPEN, TRANSFER, CardStatus, HouseholdBook, HouseholdEntry, HouseholdSettings, compact_text, is_card_payment, pattern_of, payee_of)

HOUSEHOLD_NAME = "haushalt.json"


def load_household(folder: Path) -> HouseholdSettings:
    """Fehlende oder beschädigte Datei: Vorgaben ohne Kontenauswahl."""
    try:
        raw = json.loads((folder / HOUSEHOLD_NAME).read_text(encoding="utf-8"))
        accounts = raw.get("accounts")
        settings = HouseholdSettings(tuple(str(item) for item in accounts) if accounts is not None else None, date.fromisoformat(raw["start"]),
                                     dict(raw.get("kinds") or {}), {str(key): Decimal(value) for key, value in (raw.get("budgets") or {}).items()})
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation):
        return HouseholdSettings()
    return HouseholdSettings() if settings.problem() else settings


def save_household(folder: Path, settings: HouseholdSettings) -> HouseholdSettings:
    problem = settings.problem()
    if problem:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, problem)
    raw = {"accounts": list(settings.accounts) if settings.accounts is not None else None, "start": settings.start.isoformat(),
           "kinds": settings.kinds, "budgets": {key: format(value, "f") for key, value in settings.budgets.items()}}
    target = folder / HOUSEHOLD_NAME
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, target)
    return settings


def _suggested_accounts(connection, accounts) -> tuple[str, ...]:
    """Aktive Girokonten mit Buchungen im letzten Jahr; Verrechnungskonten nur, wenn sie „Giro“ heißen."""
    since = (date.today() - timedelta(days=400)).isoformat()
    used = {row[0] for row in connection.execute(
        "SELECT DISTINCT p.account_id FROM positions p JOIN events e ON e.event_id=p.event_id WHERE e.kind='CASH_BOOKING' AND e.booking_date>=?", (since,))}
    return tuple(item.account_id for item in accounts if item.active and item.kind == "cash" and item.account_id in used
                 and (item.subtype in ("checking", "credit_card") or "giro" in item.name.casefold()))


def _without_returned(items: list) -> list:
    """Zurückgewiesene Zahlung und ihre Rückbuchung (gleicher Betrag innerhalb einer Woche) heben sich auf."""
    rest = [item for item in items if item[2] < 0]
    for day, _covered, amount in (item for item in items if item[2] > 0):
        match = next((item for item in rest if item[2] == -amount and 0 <= (day - item[0]).days <= 7), None)
        if match is not None:
            rest.remove(match)
    return rest


def build_book(service) -> HouseholdBook:
    settings, accounts = service.get_household_settings(), _all_pages(service.list_accounts)
    connection = service.store.connect()
    try:
        connection.execute("BEGIN")
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        categories = {row[0]: row[1] for row in connection.execute("SELECT category_id,name FROM cash_flow_categories ORDER BY name")}
        chosen = settings.accounts if settings.accounts is not None else _suggested_accounts(connection, accounts)
        cards = {item.account_id: item for item in accounts if item.subtype == "credit_card"}
        numbers = {key: card_numbers(item) for key, item in cards.items()}
        places = ",".join("?" * len(chosen)) or "NULL"
        rows = connection.execute(
            "SELECT e.event_id,e.booking_date,e.original_text,e.counterparty,e.purpose,p.account_id,p.currency,p.amount_decimal,k.classification,"
            "(SELECT max(l.account_id) FROM positions l WHERE l.event_id=k.linked_event_id) linked_account,"
            "(SELECT g.category_id FROM event_category_assignments g WHERE g.event_id=e.event_id ORDER BY g.source_kind='manual' DESC,g.revision DESC LIMIT 1) category "
            "FROM positions p JOIN events e ON e.event_id=p.event_id LEFT JOIN cash_flow_classifications k ON k.event_id=e.event_id "
            f"WHERE p.account_id IN ({places}) AND e.kind='CASH_BOOKING' AND e.booking_date IS NOT NULL AND p.currency IS NOT NULL AND p.amount_decimal IS NOT NULL "
            "ORDER BY e.booking_date,e.event_id,p.position_id", chosen).fetchall()
        periods = {key: connection.execute(
            "SELECT min(e.booking_date),max(e.booking_date),count(DISTINCT e.event_id) FROM positions p JOIN events e ON e.event_id=p.event_id "
            "WHERE p.account_id=? AND e.kind='CASH_BOOKING' AND p.amount_decimal IS NOT NULL", (key,)).fetchone() for key in cards}
    finally:
        connection.close()

    merged: dict[str, list] = {}
    foreign = set()
    for row in rows:
        if row["currency"] != "EUR":
            foreign.add(row["event_id"])
        elif row["event_id"] in merged:
            merged[row["event_id"]][1] += Decimal(row["amount_decimal"])      # beide Seiten in gewählten Konten heben sich auf
        else:
            merged[row["event_id"]] = [row, Decimal(row["amount_decimal"])]
    entries, payments = [], {key: [] for key in cards}
    for row, amount in merged.values():
        day = date.fromisoformat(row["booking_date"][:10])
        text = " ".join(" ".join((row["original_text"] or "", row["counterparty"] or "", row["purpose"] or "")).split())   # wie bei den Regeln
        payee = payee_of(row["original_text"] or row["purpose"] or "", row["counterparty"])
        category = TRANSFER if row["classification"] == "internal_transfer" else row["category"] or OPEN
        compact = compact_text(text)
        for key, card in cards.items():
            if row["account_id"] == key or not (row["linked_account"] == key or is_card_payment(compact, card.institution or "", numbers[key])):
                continue
            if category == TRANSFER and row["linked_account"] != key:   # z. B. zurückgewiesene Zahlung, mit ihrer Rückbuchung verknüpft
                continue
            first, last, _count = periods[key]
            # Umbuchung nur, wenn die Karte mitzählt und ihre Umsätze den Abrechnungszeitraum abdecken; sonst fehlten die Ausgaben ganz.
            covered = key in chosen and first is not None and date.fromisoformat(first[:10]) <= day <= date.fromisoformat(last[:10]) + timedelta(days=45)
            payments[key].append((day, covered, amount))
            # Auch eine bestätigte Umbuchung auf die Karte bleibt Ausgabe, solange deren Umsätze nicht mitzählen.
            category = TRANSFER if covered else CARD if category in (OPEN, TRANSFER) else category
            break
        entries.append(HouseholdEntry(row["event_id"], day, row["account_id"], amount, payee, pattern_of(payee, text), text, category))
    payments = {key: _without_returned(items) for key, items in payments.items()}
    return HouseholdBook(tuple(entries), categories, settings, tuple(chosen), revision, len(foreign), tuple(
        CardStatus(key, card.name, len(payments[key]), sum(covered for _day, covered, _amount in payments[key]), max((day for day, _covered, _amount in payments[key]), default=None),
                   periods[key][2], key in chosen) for key, card in cards.items() if card.active or payments[key]))


def add_default_categories(service) -> int:
    """Legt fehlende übliche Kategorien an und merkt ihre Art; vorhandene Namen bleiben unverändert."""
    known = {item.name.casefold(): item.category_id for item in _all_pages(service.list_cash_flow_categories)}
    settings, added = service.get_household_settings(), 0
    kinds = dict(settings.kinds)
    for name, kind in DEFAULT_CATEGORIES:
        category_id = known.get(name.casefold())
        if category_id is None:
            category_id = service.save_cash_flow_category(CashFlowCategoryInput(name, None)).category_id
            added += 1
        kinds.setdefault(category_id, kind)
    service.save_household_settings(HouseholdSettings(settings.accounts, settings.start, kinds, settings.budgets))
    return added


def save_rules(service, values) -> int:
    """(Suchtext, Kategorie-ID) als Regeln speichern; eine vorhandene Regel mit demselben Suchtext wird umgestellt."""
    values = [(" ".join(pattern.split()), category_id) for pattern, category_id in values]
    if any(len(pattern) < 3 for pattern, _category in values):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Der Suchtext braucht mindestens drei Zeichen.")
    known = {(rule.search_pattern or "").casefold(): rule for rule in _all_pages(service.list_cash_flow_category_rules) if rule.search_pattern}
    for pattern, category_id in values:
        rule = known.get(pattern.casefold())
        service.save_cash_flow_category_rule(CashFlowCategoryRuleInput(
            rule.counterparty if rule else "", category_id, rule.revision if rule else None, rule.rule_id if rule else None, True, pattern))
    return len(values)
