"""Wertpapierseite der neuen Oberfläche (V10-402): Kennzahlen, Performance-Charts und Kursmarken; dazu der Reiter
„Wertpapiere“ der Portfolioanalyse (V10-399). Werte nur aus der Anwendungsschicht, hier Beschriftung und Zeichnung."""

from __future__ import annotations

import re
from bisect import bisect_right
from datetime import date, timedelta

from flask import abort, redirect, render_template, request, url_for

from portman_v10.application.contracts import ApplicationError, PeriodReturn
from portman_v10.application.instrument_returns import yearly_returns
from portman_v10.application.price_history import WINDOWS
from portman_v10.application.price_marks import PriceMarks, reached
from portman_v10.domain.rational import RationalAmount
from portman_v10.web import neu as neu_view

RANGES = (("1", "1 Jahr", 365), ("3", "3 Jahre", 1096), ("5", "5 Jahre", 1826), ("max", "Alles", None))
PROBLEMS = {"price": "Kurs fehlt oder ist zu alt", "quantity": "Stückzahl passt nicht zu den Buchungen",
            "movement": "Buchung ohne Betrag", "category": "Ertrag oder Kosten unvollständig belegt"}
MONTHS = ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez")
ZERO = RationalAmount(0)
MAX_POINTS = 420   # mehr Punkte sind in der Bildbreite nicht unterscheidbar
RECENT = 8


def _tone(value) -> str:
    return "" if value is None or value == ZERO else "positive" if ZERO < value else "negative"


def _price_text(value) -> str:
    return neu_view.de_number(f"{float(value):.2f}", min_decimals=2)


def price_chart(points, levels, trades, *, width: int = 1000, height: int = 320) -> dict | None:
    """points: PricePoint des Zeitraums; levels: (Art, Beschriftung, Kurs); trades: (Tag, Kauf?, Tooltip). Nur Geometrie."""
    if len(points) < 2:
        return None
    step = max(1, -(-len(points) // MAX_POINTS))
    shown = [point for index, point in enumerate(points) if (len(points) - 1 - index) % step == 0]
    known = [float(value) for point in shown for value in (point.close, *point.averages) if value is not None]
    low, high = min(known), max(known)
    room = high - low or high
    inside = [(kind, label, float(value)) for kind, label, value in levels if low - room <= float(value) <= high + room]
    low, high = min([low, *(value for _k, _l, value in inside)]), max([high, *(value for _k, _l, value in inside)])
    bottom, top, tick_step = neu_view._nice_axis(low, high)
    first, span = shown[0].day, max(1, (shown[-1].day - shown[0].day).days)
    plot_top, plot_bottom = 10.0, height - 24.0

    def x(day):
        return width * (day - first).days / span

    def y(value):
        return plot_top + (top - float(value)) / ((top - bottom) or 1) * (plot_bottom - plot_top)

    def path(values):
        parts, pen = [], False
        for point, value in zip(shown, values):
            if value is None:
                pen = False
                continue
            parts.append(f"{'L' if pen else 'M'}{x(point.day):.1f},{y(value):.1f}")
            pen = True
        return " ".join(parts)

    ticks, tick = [], bottom
    while tick <= top + tick_step / 2:
        ticks.append({"y": f"{y(tick):.1f}", "text": neu_view.de_number(f"{tick:g}" if abs(tick) < 1e6 else f"{tick:.0f}")})
        tick += tick_step
    days = [first + timedelta(days=round(span * index / 5)) for index in range(6)]
    dates = [point.day for point in shown]
    markers = []
    for day, buy, tip in trades:
        if first <= day <= shown[-1].day:
            nearest = shown[max(0, bisect_right(dates, day) - 1)]
            markers.append({"x": f"{x(day):.1f}", "y": f"{y(nearest.close):.1f}", "buy": buy, "tip": tip})
    half = width / len(shown) / 2
    return {"width": width, "height": height, "close": path([point.close for point in shown]),
            "averages": tuple({"window": window, "path": path([point.averages[index] for point in shown])}
                              for index, window in enumerate(WINDOWS)),
            "ticks": tuple(ticks), "labels": tuple({"x": f"{x(day):.1f}", "text": f"{day:%d.%m.%y}"} for day in days),
            "levels": tuple({"kind": kind, "label": f"{label} {_price_text(value)}", "y": f"{y(value):.1f}"} for kind, label, value in inside),
            "markers": tuple(markers),
            "hits": tuple({"x": f"{max(0.0, x(point.day) - half):.1f}", "w": f"{2 * half + .5:.1f}", "tip":
                           f"{point.day:%d.%m.%Y}: {_price_text(point.close)} €" + "".join(
                               f" · Ø {window} {_price_text(value)}" for window, value in zip(WINDOWS, point.averages) if value is not None)}
                          for point in shown)}


def register_security_page(app, workflow, *, state, all_pages, euro, percent, number, shares, holdings, account_names,
                           class_labels, kind_labels, logo, chrome):
    def amount(value, signed=False):
        view = euro(value, signed) if value is not None else None
        return {"text": view["text"] + "\u00a0€", "tone": _tone(value) if signed else ""} if view else None

    def ratio(value, signed=True):
        return {"text": percent(value, signed=signed) + "\u00a0%", "tone": _tone(value) if signed else ""} if value is not None else None

    def period(line) -> str:
        if line.since is None:
            return PROBLEMS.get(line.problem, "nicht bewertbar")
        return f"{line.since:%d.%m.%Y} bis {line.until:%d.%m.%Y}"

    def figures(line) -> dict:
        return {"ttwror": ratio(line.ttwror), "annual": ratio(line.ttwror_annual), "irr": ratio(line.irr), "gain": amount(line.gain, True),
                "price_gain": amount(line.price_gain, True), "earnings": amount(line.earnings), "fees": amount(line.fees),
                "taxes": amount(line.taxes), "buys": amount(line.buys), "sells": amount(line.sells), "start_value": amount(line.start_value),
                "end_value": amount(line.end_value), "has_start": line.start_value is not None and line.start_value != ZERO, "period": period(line),
                "complete": line.complete, "current": line.current, "problem": PROBLEMS.get(line.problem) if line.problem else None}

    def masters() -> dict:
        return {item.instrument_id: item for item in all_pages(workflow.list_instruments)}

    def returns_view(as_of: date, depot: str, include_sold: bool, query: str) -> dict:
        found = workflow.get_instrument_returns(as_of, (depot,) if depot else (), "EUR")
        known = masters()
        rows = []

        def key(value):
            return "" if value is None else value.display(8)
        for line in found.lines:
            if not (line.held or include_sold):
                continue
            items = [known[item] for item in line.instrument_ids if item in known]
            # Umtausch: Der Name des noch vorhandenen bzw. letzten Papiers ist nicht belegt; alle Namen nennen.
            names = [item.name for item in items] or [line.instrument_ids[0][:8]]
            if query and not any(query.casefold() in text.casefold() for item in items for text in (item.name, item.isin or "")):
                continue
            rows.append({**figures(line), "name": " / ".join(names), "url": url_for("neu_security_page", instrument_id=line.instrument_ids[0],
                                                                                 depot=depot or None, date=as_of.isoformat()),
                         "isin": items[0].isin if len(items) == 1 else None, "sold": not line.held, "chain": len(line.instrument_ids) > 1,
                         "asset": class_labels.get(items[0].asset_type, items[0].asset_type) if items else "",
                         "sort": {name: key(getattr(line, name)) for name in ("ttwror", "ttwror_annual", "irr", "gain", "earnings")}
                         | {"costs": key(line.fees + line.taxes if line.fees is not None else None)},
                         "costs": amount(line.fees + line.taxes) if line.fees is not None else None})
        rows.sort(key=lambda row: float(row["sort"]["gain"] or "-inf"), reverse=True)
        return {"rows": rows, "data_revision": found.data_revision, "sold_count": sum(not line.held for line in found.lines),
                "partial": sum(not row["complete"] for row in rows)}

    def month_label(day: date) -> str:
        return f"{MONTHS[day.month - 1]} {day:%y}"

    def charts(line) -> dict:
        points = line.points
        if len(points) < 2:
            return {}
        value = neu_view.capital_chart([(month_label(point.day), point.value, point.invested) for point in points], width=560, height=260)
        years = yearly_returns(line)
        bars = neu_view.return_bars([PeriodReturn(date(item.year, 1, 1), date(item.year, 12, 31), item.ratio,
                                                  "complete" if item.ratio is not None else "unknown") for item in years],
                                    [str(item.year) for item in years], width=560, height=220)
        income = neu_view.amount_bars([(str(item.year), item.earnings, amount(item.earnings)["text"], False) for item in years], width=560, height=220)
        ttwror = neu_view.percent_area([(month_label(point.day), point.ttwror) for point in points], width=560, height=260)
        return {"value": {**value, "hits": [{**hit, "value": amount(hit["value"]), "invested": amount(hit["invested"])} for hit in value["hits"]]},
                "ttwror": {**ttwror, "negative": line.ttwror is not None and line.ttwror < ZERO}, "years": bars, "income": income,
                "year_rows": [{"year": item.year, "ratio": ratio(item.ratio), "gain": amount(item.gain, True), "earnings": amount(item.earnings)}
                              for item in reversed(years)]}

    def position(as_of, step, depot, instrument_id) -> tuple[dict | None, tuple, str | None]:
        view = holdings(as_of, step, depot)
        row = next((item for item in view["rows"] if item["instrument_id"] == instrument_id), None)
        names = [part for part in view["parts"] if part["instrument_id"] == instrument_id]
        return row, tuple({"name": part["account"], "quantity": neu_view.quantity_text(part["current"]),
                           "value": neu_view.money((part.get("valuation") or part)["market_value"]),
                           "entry": neu_view.money(part["entry_price"])} for part in names), view["error"]

    def entry_text(row) -> str | None:
        """Kaufkurs auf Cent; der genaue Wert steht in der Bestandsansicht."""
        entry = row["entry_price"] if row else None
        text = re.sub(r"[^\d,]", "", entry["text"]) if entry else ""
        return _price_text(text.replace(",", ".")) if text and entry.get("currency") in ("EUR", "€") else None

    def bookings(instrument_id) -> dict:
        names = account_names()
        page = workflow.list_instrument_activities(instrument_id, (), None, RECENT)
        rows = [{"day": f"{item.booking_date:%d.%m.%Y}", "kind": kind_labels.get(item.kind, item.kind),
                 "depot": names.get(item.depot_account_id or item.cash_account_id, "–"),
                 "quantity": neu_view.de_number(item.quantity.text, signed=True) if item.quantity is not None else "–",
                 "amount": {"text": neu_view.de_number(item.amount.text, min_decimals=2, signed=True) + "\u00a0" + (item.currency or "")}
                 if item.amount is not None else None, "url": url_for("transaction_detail", event_id=item.event_id)} for item in page.items]
        return {"rows": rows, "total": page.total_count}

    def mark_form(instrument_id) -> dict:
        marks = workflow.get_price_marks().get(instrument_id)
        text = {name: neu_view.de_number(format(getattr(marks, name), "f")) if marks and getattr(marks, name) is not None else "" for name in ("lower", "upper")}
        quote = workflow.get_mark_quotes((instrument_id,)).get(instrument_id)
        side = reached(marks, quote.price) if marks and quote else None
        return {**text, "note": marks.note if marks else "", "set": marks is not None, "reached": side,
                "quote": {"price": amount(quote.price)["text"], "day": f"{quote.day:%d.%m.%Y}"} if quote else None}

    @app.get("/neu/wertpapier/<instrument_id>")
    def neu_security_page(instrument_id):
        try:
            instrument = workflow.get_instrument(instrument_id)
        except ApplicationError as failure:
            abort(404, description=failure.message)
        _today, as_of, error, step, depots, depot = state()
        scope, line, share = (depot,) if depot else (), None, None
        row, parts, holding_error = position(as_of, step, depot, instrument_id)
        problems = [text for text in (error, holding_error) if text]
        try:
            line = workflow.get_instrument_returns(as_of, scope, "EUR").line(instrument_id)
            groups = next((item.groups for item in workflow.get_portfolio_weighting(as_of, scope, "EUR").dimensions if item.key == "asset"), ())
            share = next((item.ratio for item in groups if item.key == instrument_id), None)
        except ApplicationError as failure:
            problems.append(failure.message)
        try:
            marks = mark_form(instrument_id)
        except ApplicationError as failure:
            marks = None
            problems.append(failure.message)
        names = masters() if line is not None and len(line.instrument_ids) > 1 else {}
        chosen = request.args.get("zeit") if request.args.get("zeit") in {key for key, _label, _days in RANGES} else "1"
        return render_template(
            "neu/wertpapier.html", active="neu_depot_holdings_page",
            instrument={"id": instrument_id, "name": instrument.name, "isin": instrument.isin, "wkn": instrument.wkn, "logo": logo(instrument.isin),
                        "asset": class_labels.get(instrument.asset_type, instrument.asset_type)},
            row=row, entry=entry_text(row), parts=parts, share=ratio(share, False), line=figures(line) if line is not None else None,
            chain=[names[item].name for item in line.instrument_ids if item != instrument_id and item in names] if line is not None else [],
            charts=charts(line) if line is not None else {}, marks=marks, bookings=bookings(instrument_id), zeit=chosen,
            depot=depot, depots=depots, as_of=as_of.isoformat(), as_of_text=f"{as_of:%d.%m.%Y}", problems=problems,
            manual_ok=request.args.get("manual_ok"), manual_error=request.args.get("manual_error"), **chrome())

    @app.get("/neu/wertpapier/<instrument_id>/kurs")
    def neu_security_price(instrument_id):
        """Kursbild, nach dem Seitenaufbau nachgeladen: Der Datenserver darf die Seite nicht aufhalten."""
        chosen = request.args.get("zeit", "1")
        days = {key: count for key, _label, count in RANGES}.get(chosen, 365)
        _today, as_of, _error, step, _depots, depot = state()
        if request.headers.get("HX-Request") != "true":
            return redirect(url_for("neu_security_page", instrument_id=instrument_id, zeit=chosen, date=as_of.isoformat(), depot=depot or None) + "#kursverlauf")
        try:
            history, marks = workflow.get_price_history(instrument_id), workflow.get_price_marks().get(instrument_id)
        except ApplicationError as failure:
            abort(404, description=failure.message)
        row, _parts, _problem = position(as_of, step, depot, instrument_id)
        entry = entry_text(row)
        levels = [("entry", "Kaufkurs", entry.replace(".", "").replace(",", "."))] if entry else []
        if marks:
            levels += [(kind, label, value) for kind, label, value in (("lower", "Marke unten", marks.lower), ("upper", "Marke oben", marks.upper))
                       if value is not None]
        start = date.today() - timedelta(days=days) if days else date.min
        page = workflow.list_instrument_activities(instrument_id, ("BUY", "SELL"), None, 200)
        trades = [(item.booking_date, item.kind == "BUY", f"{item.booking_date:%d.%m.%Y} {kind_labels.get(item.kind, item.kind)}"
                   + (f" {neu_view.de_number(item.quantity.text)} Stück" if item.quantity is not None else "")) for item in page.items
                  if not depot or item.depot_account_id == depot]
        shown = [point for point in history.points if point.day >= start]
        last = history.points[-1] if history.points else None
        return render_template(
            "neu/_wertpapier_kurs.html", chart=price_chart(shown, levels, trades), error=history.error, instrument_id=instrument_id,
            zeit=chosen, ranges=RANGES, depot=depot, as_of=as_of.isoformat(),
            last={"price": _price_text(last.close), "day": f"{last.day:%d.%m.%Y}"} if last else None,
            high={"price": _price_text(history.high), "day": f"{history.high_day:%d.%m.%Y}", "distance": ratio(history.from_high),
                  "since": f"{history.points[0].day:%d.%m.%Y}"} if last else None,
            averages=[{"window": window, "value": _price_text(value) if value is not None else None, "distance": ratio(distance)}
                      for window, value, distance in zip(WINDOWS, last.averages if last else (), history.from_averages)])

    @app.post("/neu/wertpapier/<instrument_id>/kursmarken")
    def neu_security_marks_save(instrument_id):
        def entered(name):
            text = request.form.get(name, "").strip().replace(" ", "").removesuffix("€")
            # „1.250“ sind zwölfhundertfünfzig, nicht ein Euro fünfundzwanzig.
            return number(text.replace(".", "") if re.fullmatch(r"\d{1,3}(\.\d{3})+", text) else text) if text else None
        problem = None
        try:
            workflow.save_price_marks(instrument_id, PriceMarks(entered("lower"), entered("upper"), request.form.get("note", "").strip()))
        except (ApplicationError, ValueError) as failure:
            problem = failure.message if isinstance(failure, ApplicationError) else str(failure)
        return redirect(url_for("neu_security_page", instrument_id=instrument_id, depot=request.form.get("depot") or None,
                                manual_error=problem, manual_ok=None if problem else "Kursmarken gespeichert") + "#kursmarken", code=303)

    return returns_view
