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


BRIDGE_EXPORT_HEADER = ("Abschnitt", "Kategorie / Konto", "Position / Wertpapier", "Stück", "Betrag", "Währung", "exakt",
                        "Vollständigkeit / Status")


def bridge_export_rows(view: dict) -> list[tuple[str, ...]]:
    """V10-200: Zeilen für Kopieren/CSV aus dem Seitenmodell (dieselben Kernwerte, keine eigene Rechnung).

    Betrag auf 2 Stellen wie in der Anzeige ohne „≈“; nicht abbrechende Werte zusätzlich als exakter Bruch."""

    def amount(value) -> tuple[str, str]:
        if value is None:
            return "Unbekannt", ""
        return value["text"].removeprefix("≈ "), (value["title"] or "").removeprefix("exakt ")

    currency = view["currency"]
    rows = []
    for row in view["rows"]:
        text, exact = amount(row["amount"])
        rows.append(("Brücke", row["label"], "", "", text, currency, exact, row["completeness"] or "vollständig"))
        for position in row["positions"]:
            text, exact = amount(position["amount"])
            rows.append(("Brücke", row["label"], position["name"], "", text, currency, exact,
                         position["completeness"] or "vollständig"))
    for section, lines in (("Vermögen Anfang", view["start_lines"]), ("Vermögen Ende", view["end_lines"])):
        for line in lines:
            text, exact = amount(line["value"])
            rows.append((section, line["account"], line["instrument"] or "", line["quantity"] or "", text, currency, exact,
                         line["status"]))
    return rows


PAYMENT_MODES = {"earnings": "Erträge", "dividends": "Dividenden", "interest": "Zinsen", "fees": "Gebühren", "taxes": "Steuern"}
INCOME_PAYMENT_MODES = frozenset({"earnings", "dividends", "interest"})
INCOME_TYPES = {"dividend": "Dividende", "interest": "Zinsen", "other": "sonstiger Ertrag"}
GRANULARITIES = {"month": "Monat", "quarter": "Quartal", "year": "Jahr"}


def payment_mode_label(mode: str, net: bool) -> str:
    """Beschriftung der Art; Erträge mit „brutto“/„netto“."""
    if mode in INCOME_PAYMENT_MODES:
        return f"{PAYMENT_MODES[mode]} ({'netto' if net else 'brutto'})"
    return PAYMENT_MODES[mode]


def payments_view(report, accounts: dict, instruments: dict, account_url, instrument_url, transaction_url,
                  cumulative: bool = False) -> dict:
    """Seitenmodell „Zahlungen“; Summen und kumulierte Summen kommen aus dem Kern, Gleitkomma nur für Balkenbreiten."""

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
    bar_values = report.cumulative_totals if cumulative else report.period_totals
    bar_states = report.cumulative_completeness if cumulative else report.period_completeness
    largest = max((abs(value.numerator / value.denominator) for value in bar_values if value is not None), default=0)
    bars = []
    for period, value, state in zip(report.periods, bar_values, bar_states):
        width = 0 if value is None or not largest else round(abs(value.numerator / value.denominator) / largest * 100, 1)
        bars.append({"period": period, "amount": money(value), "flag": COMPLETENESS[state], "width": width})
    entries = []
    for entry in report.entries:
        name, url = label(entry.instrument_id, entry.account_id, entry.currency)
        entries.append({"date": entry.date.isoformat(), "name": name, "url": url, "amount": money(entry.amount),
                        "flag": COMPLETENESS[entry.completeness], "event_url": transaction_url(entry.event_id),
                        "income_type": INCOME_TYPES.get(entry.income_type, "")})
    return {"periods": report.periods, "rows": rows, "bars": bars,
            "totals": [{"amount": money(value), "flag": COMPLETENESS[state]}
                       for value, state in zip(report.period_totals, report.period_completeness)],
            "cumulative": [{"amount": money(value), "flag": COMPLETENESS[state]}
                           for value, state in zip(report.cumulative_totals, report.cumulative_completeness)],
            "total": money(report.total), "total_flag": COMPLETENESS[report.total_completeness], "entries": entries,
            "income": report.mode in INCOME_PAYMENT_MODES, "bars_cumulative": cumulative,
            "mode_label": payment_mode_label(report.mode, report.net), "currency": report.currency,
            "data_revision": report.data_revision}
