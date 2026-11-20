"""V10-200: Reiter „Berechnung“ – Anzeige der Performance-Brücke aus dem Kern (keine Rechnung in der GUI).

Beträge kommen exakt aus ``get_performance_bridge``; nur für die Anzeige auf 2 Stellen gerundet (``ROUND_HALF_UP`` im
Kernwert), nicht abbrechende Werte mit „≈“ und exaktem Bruch als Tooltip. Unbekannt bleibt „unbekannt“, nie 0.
"""
from __future__ import annotations

from datetime import date, timedelta

CATEGORY_LABELS = {
    "initial_value": ("Anfangswert", ""),
    "capital_gains": ("Kurserfolge", "+"),
    "realized_capital_gains": ("Realisierte Kurserfolge", "+"),
    "earnings": ("Erträge", "+"),
    "fees": ("Gebühren", "−"),
    "taxes": ("Steuern", "−"),
    "currency_gains": ("Währungsgewinne Cash", "+"),
    "neutral_transfers": ("Performanceneutrale Bewegungen", "+"),
    "final_value": ("Endwert", "="),
}
COMPLETENESS = {"complete": "", "incomplete": "unvollständig", "unknown": "unbekannt"}
STATUS = {"reported": "belegt", "calculated": "berechnet", "unknown": "unbekannt"}
PRICE_SOURCES = {"market": "Marktkurs", "report": "Finanzreport", "report_value": "Reportwert ÷ Stück", "trade": "Handelskurs"}


def money(value) -> dict | None:
    """Exakter rationaler Kernwert → Anzeige; None bleibt None."""
    if value is None:
        return None
    text = value.display(2)
    exact = value.is_exact_at_scale(2)
    tone = "negative" if value.numerator < 0 else ("positive" if value.numerator > 0 else "")
    return {"text": text if exact else "≈ " + text, "tone": tone,
            "title": None if exact else f"exakt {value.numerator}/{value.denominator}"}


def quantity(value) -> str | None:
    if value is None:
        return None
    for scale in range(0, 19):
        if value.is_exact_at_scale(scale):
            return value.display(scale)
    return "≈ " + value.display(6)


def period_presets(today: date) -> tuple[dict, ...]:
    year_end = date(today.year - 1, 12, 31)
    return (
        {"label": "Laufendes Jahr", "from": year_end, "to": today},
        {"label": "Vorjahr", "from": date(today.year - 2, 12, 31), "to": year_end},
        {"label": "Letzte 12 Monate", "from": today - timedelta(days=365), "to": today},
        {"label": "Letzte 3 Jahre", "from": date(today.year - 3, today.month, min(today.day, 28)), "to": today},
        {"label": "Letzte 5 Jahre", "from": date(today.year - 5, today.month, min(today.day, 28)), "to": today},
    )


def bridge_view(bridge, accounts: dict, instruments: dict, account_url, instrument_url, transaction_url) -> dict:
    """Seitenmodell; accounts: id → Name, instruments: id → Name."""

    def position_label(position):
        if position.instrument_id:
            return instruments.get(position.instrument_id, f"Wertpapier {position.instrument_id[:8]}"), instrument_url(position.instrument_id)
        if position.account_id:
            return accounts.get(position.account_id, f"Konto {position.account_id[:8]}"), account_url(position.account_id)
        if position.currency:
            return position.currency, None
        return "ohne Zuordnung", None

    rows = []
    for category in bridge.categories:
        label, sign = CATEGORY_LABELS[category.category]
        if category.category == "initial_value":
            label = f"{label} am {bridge.date_from.isoformat()}"
        elif category.category == "final_value":
            label = f"{label} am {bridge.date_to.isoformat()}"
        positions = []
        for position in sorted(category.positions, key=lambda item: position_label(item)[0].casefold()):
            name, url = position_label(position)
            positions.append({"name": name, "url": url, "amount": money(position.amount),
                              "completeness": COMPLETENESS[position.completeness], "events": position.event_count})
        rows.append({"code": category.category, "label": label, "sign": sign, "amount": money(category.amount),
                     "completeness": COMPLETENESS[category.completeness], "positions": positions})

    def lines(values):
        result = []
        for line in values:
            result.append({
                "account": accounts.get(line.account_id, f"Konto {line.account_id[:8]}"), "account_url": account_url(line.account_id),
                "instrument": instruments.get(line.instrument_id, f"Wertpapier {line.instrument_id[:8]}") if line.instrument_id else None,
                "instrument_url": instrument_url(line.instrument_id) if line.instrument_id else None,
                "quantity": quantity(line.quantity), "price": money(line.price), "price_currency": line.price_currency or "",
                "price_date": line.price_date.isoformat() if line.price_date else None,
                "price_source": PRICE_SOURCES.get(line.price_source, ""),
                "original": money(line.original_value) if line.original_currency and line.original_currency != bridge.currency else None,
                "original_currency": line.original_currency or "",
                "value": money(line.value), "status": STATUS[line.status], "status_code": line.status,
            })
        return sorted(result, key=lambda item: (item["account"].casefold(), (item["instrument"] or "").casefold()))

    notes = [{"code": note.code, "message": note.message, "count": note.count,
              "events": [{"id": event_id, "url": transaction_url(event_id)} for event_id in note.event_ids
                         if not event_id.startswith("first-report:")],
              "instruments": [{"name": instruments.get(item, item[:8]), "url": instrument_url(item)} for item in note.instrument_ids]}
             for note in bridge.notes]
    return {
        "rows": rows, "difference": money(bridge.difference), "difference_unknown": bridge.difference is None,
        "completeness": COMPLETENESS[bridge.completeness] or "vollständig", "completeness_code": bridge.completeness,
        "neutral_in": money(bridge.neutral_inflows), "neutral_out": money(bridge.neutral_outflows),
        "start_lines": lines(bridge.start_lines), "end_lines": lines(bridge.end_lines), "notes": notes,
        "currency": bridge.currency, "data_revision": bridge.data_revision,
    }


PAYMENT_MODES = {"earnings": "Erträge (brutto)", "fees": "Gebühren", "taxes": "Steuern"}
GRANULARITIES = {"month": "Monat", "quarter": "Quartal", "year": "Jahr"}


def payments_view(report, accounts: dict, instruments: dict, account_url, instrument_url, transaction_url) -> dict:
    """Seitenmodell „Zahlungen“; Summen kommen aus dem Kern, Gleitkomma nur für Balkenbreiten."""

    def label(instrument_id, account_id, currency):
        if instrument_id:
            return instruments.get(instrument_id, f"Wertpapier {instrument_id[:8]}"), instrument_url(instrument_id)
        if account_id:
            return accounts.get(account_id, f"Konto {account_id[:8]}"), account_url(account_id)
        return currency or "ohne Zuordnung", None

    rows = []
    for row in report.rows:
        name, url = label(row.instrument_id, row.account_id, row.currency)
        rows.append({"name": name, "url": url,
                     "cells": [{"amount": money(amount), "flag": COMPLETENESS[state]} for amount, state in zip(row.amounts, row.completeness)],
                     "total": money(row.total), "total_flag": COMPLETENESS[row.total_completeness]})
    rows.sort(key=lambda item: item["name"].casefold())
    largest = max((abs(value.numerator / value.denominator) for value in report.period_totals if value is not None), default=0)
    bars = []
    for period, value, state in zip(report.periods, report.period_totals, report.period_completeness):
        width = 0 if value is None or not largest else round(abs(value.numerator / value.denominator) / largest * 100, 1)
        bars.append({"period": period, "amount": money(value), "flag": COMPLETENESS[state], "width": width})
    entries = []
    for entry in report.entries:
        name, url = label(entry.instrument_id, entry.account_id, entry.currency)
        entries.append({"date": entry.date.isoformat(), "name": name, "url": url, "amount": money(entry.amount),
                        "flag": COMPLETENESS[entry.completeness], "event_url": transaction_url(entry.event_id)})
    return {"periods": report.periods, "rows": rows, "bars": bars,
            "totals": [{"amount": money(value), "flag": COMPLETENESS[state]}
                       for value, state in zip(report.period_totals, report.period_completeness)],
            "total": money(report.total), "total_flag": COMPLETENESS[report.total_completeness], "entries": entries,
            "mode_label": PAYMENT_MODES[report.mode], "currency": report.currency, "data_revision": report.data_revision}
