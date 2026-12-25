"""Seite „Angaben von Hand“ (V10-392): Sektor, Branche, Land und Unternehmensgröße je Wertpapier freiwillig eintragen."""

from __future__ import annotations

import re

from flask import redirect, render_template, request, url_for

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.portfolio_check import FUND_CLASSES
from portman_v10.application.region_analysis import country_names
from portman_v10.application.sector_analysis import INDUSTRY_GROUPS, SECTOR_NAMES
from portman_v10.application.security_details import FIELDS, SIZE_NAMES, SecurityDetails, details_key

DIMS = ("sektor", "branche", "region", "land", "groesse")


def register_security_details(app, workflow, *, all_pages, page_args):
    def choices():
        return (("sector", "Sektor", tuple((name, name) for name in SECTOR_NAMES)),
                ("industry", "Branche", tuple(sorted(INDUSTRY_GROUPS.items(), key=lambda item: item[1]))),
                ("country", "Land", tuple(sorted(country_names().items(), key=lambda item: item[1]))),
                ("size", "Unternehmensgröße", tuple((name, name) for name in SIZE_NAMES)))

    @app.get("/neu/analyse/angaben")
    def neu_security_details():
        saved, fields = workflow.get_security_details(), choices()
        texts = {field: dict(options) for field, _label, options in fields}

        def row(key, name, isin):
            entry = saved.get(key)
            return {"key": key, "name": name, "isin": isin,
                    "values": [texts[field].get(getattr(entry, field)) if entry else None for field in FIELDS]}

        masters = [item for item in all_pages(workflow.list_instruments) if item.asset_type not in FUND_CLASSES]
        rows = {details_key(item.isin, item.name): row(details_key(item.isin, item.name), item.name, item.isin) for item in masters}
        for key, entry in saved.items():
            rows.setdefault(key, row(key, entry.name, key if key != entry.name else None))
        key = request.args.get("wertpapier", "").strip()
        name = rows[key]["name"] if key in rows else request.args.get("name", "").strip() or key
        dim = request.args.get("dim") if request.args.get("dim") in DIMS else "sektor"
        return render_template(
            "neu/angaben.html", rows=sorted(rows.values(), key=lambda item: (not any(item["values"]), item["name"].casefold())),
            fields=fields, selected={"key": key, "name": name, "entry": saved.get(key)} if key else None, dim=dim,
            manual_ok=request.args.get("manual_ok"), manual_error=request.args.get("manual_error"), **page_args())

    @app.post("/neu/analyse/angaben")
    def neu_security_details_save():
        key, name = (request.form.get(field, "").strip()[:200] for field in ("wertpapier", "name"))
        if re.fullmatch(r"[A-Za-z]{2}[A-Za-z0-9]{9}\d", key):
            key = key.upper()
        problem = None
        try:
            workflow.save_security_details(key, SecurityDetails(name or key, **{field: request.form.get(field) or None for field in FIELDS}))
        except ApplicationError as failure:
            problem = failure.message
        return redirect(url_for("neu_security_details", wertpapier=key if problem else None, name=name if problem else None,
                                dim=request.form.get("dim") or None, manual_error=problem,
                                manual_ok=None if problem else f"Angaben zu {name or key} gespeichert"), code=303)
