"""Welcher Freistellungsauftrag gilt an einem Tag (V10-488, V10-492)? Reine Regeln, ohne Datenbank."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from portman_v10.application.contracts import EXEMPTION_CARRY_FROM_YEAR, ExemptionOrder


def _entered(orders: Iterable[ExemptionOrder], tax_year: int) -> list[ExemptionOrder]:
    """Eingetragene Aufträge eines Jahres, neueste Eingabe zuerst; dieselbe „Gültig ab“-Angabe ersetzt die frühere Eingabe."""
    latest = {}
    for order in sorted((item for item in orders if item.tax_year == tax_year), key=lambda item: item.revision):
        latest[order.valid_from] = order
    return sorted(latest.values(), key=lambda item: item.revision, reverse=True)


def _valid(entered: list[ExemptionOrder], day: date) -> ExemptionOrder | None:
    return next((item for item in entered if item.valid_from <= day and (item.valid_to is None or day <= item.valid_to)), None)


def previous_order(orders: Iterable[ExemptionOrder], tax_year: int, first_source: int = 0) -> ExemptionOrder | None:
    """Der am Ende des jüngsten früheren Jahres mit Eintrag gültige, unbefristete Auftrag – für ``tax_year`` fortgeschrieben."""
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
    return previous_order(orders, day.year, EXEMPTION_CARRY_FROM_YEAR - 1)
