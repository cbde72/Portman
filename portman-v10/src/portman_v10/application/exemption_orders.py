"""Welcher Freistellungsauftrag gilt an einem Tag (V10-488, V10-492)? Reine Regeln, ohne Datenbank."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta

from portman_v10.application.contracts import EXEMPTION_CARRY_FROM_YEAR, ExemptionOrder

CARRIED_REASON = "Freistellungsauftrag aus Vorjahr fortgeschrieben"


def _entered(orders: Iterable[ExemptionOrder], tax_year: int) -> list[ExemptionOrder]:
    """Eingetragene Aufträge eines Jahres, neueste Eingabe zuerst."""
    return sorted((item for item in orders if item.tax_year == tax_year), key=lambda item: item.revision, reverse=True)


def _valid(entered: list[ExemptionOrder], day: date) -> ExemptionOrder | None:
    """Neueste am Tag gültige Eingabe. V10-493: Ein später eingegebener Auftrag beendet den bisherigen ab seinem Beginn;
    läuft er ab, lebt der bisherige nicht wieder auf."""
    begun = [item for item in entered if item.valid_from <= day]
    return next((item for index, item in enumerate(begun) if (item.valid_to is None or day <= item.valid_to)
                 and all(newer.valid_from < item.valid_from for newer in begun[:index])), None)


def previous_order(orders: Iterable[ExemptionOrder], tax_year: int, first_source: int = 0) -> ExemptionOrder | None:
    """Der am Ende des jüngsten früheren Jahres mit Eintrag gültige Auftrag, wenn er in ``tax_year`` hineinreicht – für ``tax_year`` fortgeschrieben."""
    orders = tuple(orders)
    source = max((item.tax_year for item in orders if item.tax_year < tax_year), default=None)
    if source is None or source < first_source:
        return None
    order = _valid(_entered(orders, source), date(source, 12, 31))
    return order.carried_to(tax_year) if order is not None else None


def order_on(orders: Iterable[ExemptionOrder], day: date) -> ExemptionOrder | None:
    """Am Tag geltender Auftrag: der eigene des Jahres; bis zu dessen Beginn (oder ohne eigenen) der des Vorjahres.

    Die Übernahme beginnt mit 2027 und nur aus Aufträgen ab 2026; belegte frühere Jahre bleiben unverändert."""
    orders = tuple(orders)
    entered = _entered(orders, day.year)
    order = _valid(entered, day)
    if order is not None:
        return order
    if day.year < EXEMPTION_CARRY_FROM_YEAR or any(item.valid_from <= day for item in entered):
        return None
    carried = previous_order(orders, day.year, EXEMPTION_CARRY_FROM_YEAR - 1)
    return carried if carried is not None and (carried.valid_to is None or day <= carried.valid_to) else None


def planned_order(orders: Iterable[ExemptionOrder], tax_year: int) -> tuple[ExemptionOrder | None, tuple[str, ...]]:
    """V10-493/V10-495: Auftrag, mit dem Simulator, Jahresvorschau und Vorabpauschalen-Prognose ein künftiges Jahr rechnen.

    Es gilt der Stand am Zuflusstag der Vorabpauschale (2. Januar), ohne ihn der am Jahresende. Dazu die Hinweise."""
    orders, reasons = tuple(orders), []
    first_day, last_day = date(tax_year, 1, 2), date(tax_year, 12, 31)
    first = order_on(orders, first_day)
    order = first or order_on(orders, last_day)
    if order is None and tax_year < EXEMPTION_CARRY_FROM_YEAR and all(item.tax_year != tax_year for item in orders):
        # Vor 2027 kennt der Kern keine Übernahme; die Vorschau schreibt den zuletzt erfassten Auftrag fort.
        order = previous_order(orders, tax_year)
        if order is not None and order.valid_to is not None and order.valid_to < first_day:
            order = None
        changes = order is not None and order.valid_to is not None and order.valid_to < last_day
    else:
        days = {first_day, last_day}
        for item in orders:
            days.update(day for day in (item.valid_from, item.valid_to + timedelta(days=1) if item.valid_to else None)
                        if day is not None and first_day <= day <= last_day)
        states = [order_on(orders, day) for day in days]
        changes = len({state.amount if state is not None else None for state in states}) > 1
    if order is None:
        return None, ()
    if order.carried_from is not None:
        reasons.append(CARRIED_REASON)
    if first is None and order.carried_from is None:
        reasons.append(f"Freistellungsauftrag beginnt erst am {order.valid_from:%d.%m.%Y}; angesetzt ist der volle Betrag")
    elif changes:
        reasons.append("Freistellungsauftrag ändert sich im Lauf des Jahres; gerechnet wird mit dem Stand am Jahresbeginn")
    return order, tuple(reasons)
