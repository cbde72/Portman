"""Sektor, Branche, Land und Unternehmensgröße auf der Seite „Wertpapiere“ (V10-392, zusammengeführt mit V10-432).

Je Wertpapier steht der automatisch ermittelte Wert oder die Angabe von Hand. Die automatischen Werte kommen vom
Datenserver und werden nach dem Öffnen der Seite nachgeladen, damit sie ohne Datenserver benutzbar bleibt."""

from __future__ import annotations

import re
from http.client import HTTPException

from flask import current_app, jsonify, redirect, request, url_for

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.portfolio_check import FUND_CLASSES
from portman_v10.application.region_analysis import country_names
from portman_v10.application.sector_analysis import INDUSTRY_GROUPS, SECTOR_NAMES
from portman_v10.application.security_details import FIELDS, SIZE_NAMES, SecurityDetails, details_key

DIMS = ("sektor", "branche", "region", "land", "groesse")
_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}\d")


def choices():
    return (("sector", "Sektor", tuple((name, name) for name in SECTOR_NAMES)),
            ("industry", "Branche", tuple(sorted(INDUSTRY_GROUPS.items(), key=lambda item: item[1]))),
            ("country", "Land", tuple(sorted(country_names().items(), key=lambda item: item[1]))),
            ("size", "Größe", tuple((name, name) for name in SIZE_NAMES)))


def _key(text):
    text = text.strip()[:200]
    return text.upper() if _ISIN.fullmatch(text.upper()) else text


def details_view(workflow, instruments) -> dict:
    """Angaben für die Wertpapierliste: Zeile je Wertpapier (Fonds: None), Unternehmen aus Fonds und das offene Formular."""
    saved, fields = workflow.get_security_details(), choices()
    texts = {field: dict(options) for field, _label, options in fields}

    def cells(key):
        entry = saved.get(key)
        return {"key": key, "cells": tuple((field, label, texts[field].get(getattr(entry, field)) if entry else None)
                                           for field, label, _options in fields)}

    keys = {item.instrument_id: details_key(item.isin, item.name) for item in instruments if item.asset_type not in FUND_CLASSES}
    names = {key: item.name for item in instruments if (key := keys.get(item.instrument_id))}
    companies = tuple(sorted(({**cells(key), "name": entry.name} for key, entry in saved.items() if key not in names),
                             key=lambda item: item["name"].casefold()))
    key = _key(request.args.get("wertpapier", ""))
    entry = saved.get(key)
    dim = request.args.get("dim")
    return {"rows": {instrument_id: cells(value) for instrument_id, value in keys.items()}, "companies": companies, "fields": fields,
            "selected": {"key": key, "entry": entry, "name": names.get(key) or request.args.get("name", "").strip()[:200]
                         or (entry.name if entry else key)} if key else None,
            "dim": dim if dim in DIMS else None, "ok": request.args.get("manual_ok"), "error": request.args.get("manual_error")}


def register_security_details(app, workflow, *, all_pages):
    @app.get("/neu/analyse/angaben")
    def neu_security_details():
        """Frühere eigene Seite: alte Lesezeichen führen zur Wertpapierliste."""
        args = {name: request.args[name] for name in ("wertpapier", "name", "dim") if request.args.get(name)}
        return redirect(url_for("instruments_page", **args, _anchor="details-form" if "wertpapier" in args else None))

    @app.get("/instruments/angaben/automatisch")
    def automatic_security_details():
        texts = {field: dict(options) for field, _label, options in choices()}
        keys = {item.isin for item in all_pages(workflow.list_instruments) if item.isin and item.asset_type not in FUND_CLASSES}
        keys |= {key for key in (*workflow.get_security_details(), _key(request.args.get("wertpapier", ""))) if _ISIN.fullmatch(key)}
        try:
            found = workflow.get_automatic_security_details(tuple(sorted(keys)))
        except (OSError, HTTPException, ValueError, KeyError):
            current_app.logger.warning("Automatische Angaben: Datenserver nicht erreichbar oder Antwort unbrauchbar", exc_info=True)
            return jsonify(error="Der Datenserver antwortet nicht. Deine Angaben von Hand gelten weiter."), 503
        return jsonify(values={key: {field: {"text": texts[field].get(item.value, item.value), "source": item.source}
                                     for field, item in values.items()} for key, values in found.items()})

    @app.post("/instruments/angaben")
    def save_security_details():
        key, name = _key(request.form.get("wertpapier", "")), request.form.get("name", "").strip()[:200]
        dim = request.form.get("dim") if request.form.get("dim") in DIMS else None
        try:
            workflow.save_security_details(key, SecurityDetails(name or key, **{field: request.form.get(field) or None for field in FIELDS}))
        except ApplicationError as failure:
            return redirect(url_for("instruments_page", wertpapier=key, name=name or None, dim=dim, manual_error=failure.message,
                                    _anchor="details-form"), code=303)
        row = next((item.instrument_id for item in all_pages(workflow.list_instruments) if details_key(item.isin, item.name) == key), None)
        return redirect(url_for("instruments_page", dim=dim, manual_ok=f"Angaben zu {name or key} gespeichert.",
                                _anchor=f"instrument-{row}" if row else "fund-companies"), code=303)
