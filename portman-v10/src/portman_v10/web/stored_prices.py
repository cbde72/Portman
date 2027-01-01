"""V10-501: gespeicherte Kurse eines Wertpapiers; falsche nach Rückfrage löschen oder wiederherstellen. Nur Darstellung."""
from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, url_for

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.web.neu import de_number

_SOURCES = {"deka:ruecknahmepreis": "Deka, Rücknahmepreis", "kurs-api:yahoo": "Yahoo Finance", "kurs-api:yahoo-live": "Yahoo Finance, Onlinekurs",
            "kurs-api:fonds_nav": "Fondspreis"}


def _source(text: str) -> str:
    if text.startswith("manuell"):
        return "von Hand erfasst"
    return _SOURCES.get(text) or f"Kursserver ({text.removeprefix('kurs-api:')})"


def _view(item) -> dict:
    unit = "€" if item.currency == "EUR" else item.currency
    return {"id": item.price_id, "key": f"{item.price_id}:{item.revision}", "day": f"{item.day:%d.%m.%Y}", "source": _source(item.source),
            "price": "unbekannt" if item.price is None else f"{de_number(item.price, min_decimals=2)}\u00a0{unit}"}


def register_stored_prices(app, workflow, *, chrome) -> None:
    def page(instrument_id, error=None, status=200):
        try:
            instrument = workflow.get_instrument(instrument_id)
            found = workflow.list_stored_prices(instrument_id, request.values.get("jahr", type=int))
        except ApplicationError as failure:
            abort(404, description=failure.message)
        prices = [_view(item) for item in found.prices]
        chosen = set(request.args.getlist("kurs"))
        return render_template("neu/kurse.html", active="neu_depot_holdings_page", instrument={"id": instrument_id, "name": instrument.name},
                               years=found.years, year=found.year, prices=prices, selected=[item for item in prices if item["key"] in chosen],
                               deleted=[_view(item) for item in found.deleted], error=error, **chrome()), status

    def act(instrument_id, action, done):
        try:
            action()
        except ApplicationError as failure:
            return page(instrument_id, failure.message, 409 if failure.code in (ErrorCode.STALE_REVISION, ErrorCode.SOURCE_CONFLICT) else 400)
        flash(done, "kurs-ok")
        return redirect(url_for("neu_stored_prices", instrument_id=instrument_id, jahr=request.form.get("jahr") or None), code=303)

    @app.get("/neu/wertpapier/<instrument_id>/kurse")
    def neu_stored_prices(instrument_id):
        return page(instrument_id)

    @app.post("/neu/wertpapier/<instrument_id>/kurse/loeschen")
    def neu_stored_prices_delete(instrument_id):
        chosen = []
        for key in request.form.getlist("kurs"):
            price_id, _, revision = key.partition(":")
            if not revision.isdecimal():
                return page(instrument_id, "Die Auswahl ist ungültig; bitte neu auswählen.", 400)
            chosen.append((price_id, int(revision)))
        return act(instrument_id, lambda: workflow.delete_stored_prices(instrument_id, tuple(chosen)),
                   "Kurs gelöscht." if len(chosen) == 1 else f"{len(chosen)} Kurse gelöscht.")

    @app.post("/neu/wertpapier/<instrument_id>/kurse/wiederherstellen")
    def neu_stored_prices_restore(instrument_id):
        return act(instrument_id, lambda: workflow.restore_stored_price(instrument_id, request.form.get("kurs", "")), "Kurs wiederhergestellt.")
