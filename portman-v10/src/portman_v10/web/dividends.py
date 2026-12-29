"""Seite Dividenden der neuen Oberfläche (Nutzerauftrag 21.12.2026): Monatsraster je Jahr in Blautönen, oberste Zeile
die Schätzung für das Folgejahr. Rechnung im Kern (``get_dividend_calendar``); hier nur Formatierung und Farbstufe."""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from math import sqrt

from flask import render_template, request

from portman_v10.application.contracts import ApplicationError
from portman_v10.web.neu import NEU_NAV

MONTHS = ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez")


def amount_text(value) -> str:
    """Betrag mit zwei Nachkommastellen im deutschen Format (1.234,56); unbekannt = „–“."""
    if value is None:
        return "–"
    rounded = (Decimal(value.numerator) / Decimal(value.denominator)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return f"{rounded:,.2f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def _ratio(value, top) -> float:
    if value is None or top is None or not top.numerator > 0 or not value.numerator > 0:
        return 0.0
    return value.numerator * top.denominator / (value.denominator * top.numerator)


def level(value, top) -> int:
    """Farbstufe 0–8 (0 = keine Zahlung); Wurzelskala, damit kleine Monate neben großen sichtbar bleiben."""
    ratio = _ratio(value, top)
    return 0 if ratio <= 0 else max(1, min(8, round(sqrt(ratio) * 8)))


def _all(fetch):
    items, cursor = [], None
    while True:
        page = fetch(cursor=cursor, limit=100)
        items += list(page.items)
        cursor = page.next_cursor
        if not cursor:
            return items


def calendar_rows(calendar) -> list[dict]:
    """Zeilen des Rasters: Schätzung zuerst, dann die Jahre absteigend; Farbstufen getrennt für Monate und Jahressummen."""
    years = (calendar.forecast,) + tuple(calendar.years)
    months = [value for year in years for value in year.months if value is not None]
    totals = [year.total for year in years if year.total is not None]
    top_month = max(months, default=None, key=lambda value: value.numerator / value.denominator)
    top_total = max(totals, default=None, key=lambda value: value.numerator / value.denominator)
    rows = []
    for year in years:
        cells = []
        announced = year.month_announced or (False,) * 12
        for index, (value, completeness) in enumerate(zip(year.months, year.month_completeness)):
            empty = value is not None and value.numerator == 0 and completeness == "complete"
            cells.append({"month": MONTHS[index], "text": "" if empty else amount_text(value),
                          "level": level(value, top_month), "flag": completeness != "complete",
                          "announced": announced[index]})
        rows.append({"year": year.year, "estimated": year.estimated, "cells": cells,
                     "total": amount_text(year.total), "total_level": level(year.total, top_total),
                     "total_flag": year.completeness != "complete"})
    return rows


def register_dividends(app, workflow, *, branch, commit, profile):
    @app.get("/neu/dividenden")
    def neu_dividends_page():
        today = date.today()
        net = request.args.get("art", "netto") != "brutto"
        error = None
        try:
            depots = [account for account in _all(workflow.list_accounts) if account.kind == "position"]
        except ApplicationError as failure:
            depots, error = [], failure.message
        known = {account.account_id for account in depots}
        selected = request.args.get("depot", "")
        selected = selected if selected in known else ""
        calendar, rows, lines, depot_tiles = None, [], [], []
        try:
            calendar = workflow.get_dividend_calendar(today, (selected,) if selected else (), "EUR", net)
            names = {item.instrument_id: item.name for item in _all(workflow.list_instruments)}
        except ApplicationError as failure:
            error = error or failure.message
        else:
            rows = calendar_rows(calendar)
            depot_names = {account.account_id: account.name for account in depots}
            top_depot = max((item.total for item in calendar.depots if item.total is not None), default=None,
                            key=lambda value: value.numerator / value.denominator)
            for item in calendar.depots:
                if item.account_id is None:
                    continue
                depot_tiles.append({
                    "name": depot_names.get(item.account_id, "Depot"),
                    "estimate": amount_text(item.estimate), "estimate_flag": item.estimate_completeness != "complete",
                    "current": amount_text(item.current), "current_flag": item.current_completeness != "complete",
                    "previous": amount_text(item.previous), "previous_flag": item.previous_completeness != "complete",
                    "total": amount_text(item.total), "total_flag": item.total_completeness != "complete",
                    "level": level(item.total, top_depot)})
            top = max((line.estimate for line in calendar.forecast_lines if line.estimate is not None), default=None,
                      key=lambda value: value.numerator / value.denominator)
            for line in calendar.forecast_lines:
                lines.append({"name": names.get(line.instrument_id, "ohne eindeutiges Wertpapier")
                              if line.instrument_id else "ohne eindeutiges Wertpapier",
                              "paid": amount_text(line.paid), "estimate": amount_text(line.estimate),
                              "level": level(line.estimate, top), "payments": line.payments,
                              "sold": line.quantity_now is not None and line.quantity_now.numerator == 0,
                              "flag": line.completeness != "complete",
                              "months": [{"month": MONTHS[index], "text": amount_text(value)
                                          if value is not None and value.numerator else "", "flag": False}
                                         for index, value in enumerate(line.months)]})
        return render_template("neu/dividenden.html", nav=NEU_NAV, active="neu_dividends_page", branch=branch, commit=commit,
                               profile=profile, error=error, depots=depots, selected=selected, net=net, calendar=calendar,
                               rows=rows, lines=lines, months=MONTHS, depot_tiles=depot_tiles)
