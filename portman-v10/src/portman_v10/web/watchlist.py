"""Analyse-Reiter „Watchlist“ und ihr Schalter in anderen Reitern (V10-461); alle Werte kommen aus dem Kern."""
from __future__ import annotations

import re
from datetime import date

from flask import redirect, request, url_for

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.price_development import PERIODS
from portman_v10.application.watchlist import KINDS, WatchItem
from portman_v10.domain.rational import RationalAmount

COOKIE = "v10_watch"
SWITCH_TABS = ("gewichtung", "wertpapiere", "korrelation")
PERIOD_LABELS = {3: "3 Monate", 12: "1 Jahr", 36: "3 Jahre", 60: "5 Jahre", 120: "10 Jahre"}
ZERO = RationalAmount(0)


def register_watchlist(app, workflow, *, euro, percent, number, class_labels):
    labels = {**class_labels, "etc": "ETC"}

    def amount(text: str) -> RationalAmount | None:
        """„1.500“ sind eintausendfünfhundert, nicht eineinhalb."""
        value = text.strip().replace(" ", "")
        if not value:
            return None
        return RationalAmount.from_decimal(format(number(value.replace(".", "") if re.fullmatch(r"[1-9]\d{0,2}(\.\d{3})+", value) else value), "f"))

    def plain(value) -> str:
        """Eingabetext ohne Rundung auf Cent, wie eingetippt."""
        if value is None:
            return ""
        text = value.display(8)
        return text.rstrip("0").rstrip(".").replace(".", ",")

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
            rows.append({"isin": row.item.isin, "name": row.item.name, "price": euro(row.price), "price_sort": row.price.display(6) if row.price else "",
                         "day": f"{row.day:%d.%m.%Y}" if row.day else None,
                         "quantity": plain(row.item.quantity), "kind": row.item.kind or "", "positions": row.item.positions,
                         "value": euro(row.value), "value_sort": row.value.display(6) if row.value else "",
                         "distributing": row.distributing,
                         "developments": [{**(share(row.developments[months].ratio) or {}), "reason": row.developments[months].reason,
                                           "price": share(row.price_only[months].ratio)} for months in PERIODS],
                         "volatility": share(row.volatility.ratio, False), "volatility_reason": row.volatility.reason})
        return {"rows": rows, "kinds": [(key, labels.get(key, key)) for key in KINDS], "periods": [PERIOD_LABELS[months] for months in PERIODS], "missing": any(row["price"] is None for row in rows)}

    def back(problem: str | None, done: str):
        return redirect(url_for("neu_analysis_page", tab="watchlist", manual_error=problem, manual_ok=None if problem else done), code=303)

    @app.post("/neu/analyse/watchlist")
    def neu_watchlist_save():
        isin = "".join(request.form.get("isin", "").split()).upper()
        try:
            item, loaded = workflow.save_watch_item(WatchItem(
                isin, request.form.get("name", "").strip(), date.today(), amount(request.form.get("stueck", "")), request.form.get("art") or None))
        except ValueError as failure:
            return back(str(failure), "")
        except ApplicationError as failure:
            return back(failure.message, "")
        if not loaded:
            return back(None, f"{item.name} gespeichert. Der Kursserver hat dazu keine Kurse gefunden; mit dem nächsten Kursabruf fragt Portman erneut.")
        row = next(row for row in workflow.get_watchlist(date.today()) if row.item.isin == item.isin)
        value = f", {plain(item.quantity)} Stück sind {euro(row.value)['text']} € wert" if row.value is not None else ""
        parts = "" if item.positions is None else f" Zerlegt in {item.positions} Positionen." if item.positions else " Keine Positionsliste gefunden, der Fonds wird nicht zerlegt."
        return back(None, f"{item.name} gespeichert. Kurs vom {row.day:%d.%m.%Y}: {euro(row.price)['text']} €{value}.{parts}")

    @app.post("/neu/analyse/watchlist/entfernen")
    def neu_watchlist_remove():
        try:
            workflow.remove_watch_item(request.form.get("isin", ""))
        except ApplicationError as failure:
            return back(failure.message, "")
        return back(None, "Von der Watchlist entfernt.")

    def plan_view(plan) -> dict | None:
        """Heute gegen „mit gedachten Käufen“; None ohne eingetragene Stückzahl."""
        if plan is None:
            return None

        def compared(before, after):
            return {"before": percent(before, 2), "after": percent(after, 2), "change": percent(after - before, 2, True),
                    "sort": (after - before).display(8)}
        return {"added": euro(plan.added), "total": euro(plan.weighting.dimensions[0].total), "skipped": plan.skipped,
                "rows": [{"name": item.row.item.name, "quantity": plain(item.row.item.quantity), "value": euro(item.row.value),
                          "value_sort": item.row.value.display(6), **compared(item.before, item.after)} for item in plan.changes],
                "classes": [{"name": {**labels, "unbekannt": "Ohne Anlageklasse"}.get(item.key, item.key), **compared(item.before, item.after)} for item in plan.classes]}

    return view, plan_view
