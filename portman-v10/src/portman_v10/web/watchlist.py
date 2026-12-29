"""Analyse-Reiter „Watchlist“ und ihr Schalter in anderen Reitern (V10-461); alle Werte kommen aus dem Kern."""
from __future__ import annotations

from datetime import date

from flask import redirect, request, url_for

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.price_development import PERIODS
from portman_v10.application.watchlist import WatchItem
from portman_v10.domain.rational import RationalAmount

COOKIE = "v10_watch"
SWITCH_TABS = ("wertpapiere", "korrelation")
PERIOD_LABELS = {3: "3 Monate", 12: "1 Jahr", 36: "3 Jahre", 60: "5 Jahre", 120: "10 Jahre"}
ZERO = RationalAmount(0)


def register_watchlist(app, workflow, *, euro, percent, number):
    def share(value, signed=True):
        if value is None:
            return None
        return {"text": percent(value, 1, signed) + "\u00a0%", "sort": value.display(6),
                "tone": "negative" if value < ZERO else "positive" if ZERO < value else ""}

    def view(as_of: date, query: str = "") -> dict:
        needle, rows = query.casefold(), []
        for row in workflow.get_watchlist(as_of):
            if needle and needle not in f"{row.item.name} {row.item.isin}".casefold():
                continue
            target = euro(row.item.target)
            rows.append({"isin": row.item.isin, "name": row.item.name, "price": euro(row.price), "price_sort": row.price.display(6) if row.price else "",
                         "day": f"{row.day:%d.%m.%Y}" if row.day else None, "target": target["text"] if target else None,
                         "distance": share(row.distance), "reached": row.reached,
                         "developments": [{**(share(row.developments[months].ratio) or {}), "reason": row.developments[months].reason} for months in PERIODS],
                         "volatility": share(row.volatility.ratio, False), "volatility_reason": row.volatility.reason})
        return {"rows": rows, "periods": [PERIOD_LABELS[months] for months in PERIODS], "missing": any(row["price"] is None for row in rows)}

    def back(problem: str | None, done: str):
        return redirect(url_for("neu_analysis_page", tab="watchlist", manual_error=problem, manual_ok=None if problem else done), code=303)

    @app.post("/neu/analyse/watchlist")
    def neu_watchlist_save():
        isin = "".join(request.form.get("isin", "").split()).upper()
        try:
            text = request.form.get("wunschkurs", "").strip()
            target = RationalAmount.from_decimal(format(number(text), "f")) if text else None
            item, loaded = workflow.save_watch_item(WatchItem(isin, request.form.get("name", "").strip(), date.today(), target))
        except ValueError as failure:
            return back(str(failure), "")
        except ApplicationError as failure:
            return back(failure.message, "")
        return back(None, f"{item.name} gespeichert." + ("" if loaded else " Der Kursserver hat dazu noch keine Kurse. Unbekannte Wertpapiere sucht er selbst; "
                                                         "danach erscheinen die Kurse mit der nächsten Aktualisierung des Kurscaches."))

    @app.post("/neu/analyse/watchlist/entfernen")
    def neu_watchlist_remove():
        try:
            workflow.remove_watch_item(request.form.get("isin", ""))
        except ApplicationError as failure:
            return back(failure.message, "")
        return back(None, "Von der Watchlist entfernt.")

    return view
