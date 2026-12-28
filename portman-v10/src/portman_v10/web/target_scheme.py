"""Analyse-Reiter „Ist & Soll“, Bausteine des Zielschemas (V10-405, V10-426): Anzeige und Eingabe; alle Werte kommen aus dem Kern."""
from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal

from flask import redirect, request, url_for

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.target_scheme import BY_KEY, LEAVES, MAX_PARTS, NODES, path
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
NONE = "keiner"
SOURCE_TEXT = {"eigen": "eigene Zuordnung", "vorschlag": "Vorschlag", "offen": "offen", "ausgenommen": "nicht im Schema",
               "aktie_aus": "Einzelaktien ausgeblendet"}


def leaf_label(key: str) -> str:
    """„Large Caps Value · Westeuropa“; ohne die gemeinsamen oberen Gruppen."""
    return " · ".join(node.label for node in path(key)[2:]) or BY_KEY[key].label


def register_target_scheme(app, workflow, *, euro, percent, number, class_labels):
    labels = {**class_labels, "etc": "ETC"}

    def plain(value) -> str:
        return format(value.normalize(), "f").replace(".", ",")

    def money(value, signed=False) -> str:
        view = euro(value, signed)
        return view["text"] + "\u00a0€" if view else "–"

    def share(value, signed=False) -> str:
        return percent(value, 1, signed) + "\u00a0%" if value is not None else "–"

    def amount_input(text: str) -> RationalAmount:
        """„10.000“ sind zehntausend Euro, nicht zehn."""
        value = text.strip().replace(" ", "")
        parsed = number(value.replace(".", "") if re.fullmatch(r"\d{1,3}(\.\d{3})+", value) else value)
        if parsed <= 0:
            raise ValueError("Der Betrag muss über 0 € liegen.")
        return RationalAmount.from_decimal(format(parsed, "f"))

    def scheme_view(as_of, scope, query: str) -> dict:
        text, error, amount = (request.args.get("neu") or "").strip(), None, None
        if text:
            try:
                amount = amount_input(text)
            except ValueError as failure:
                error = str(failure)
        stocks = request.args.get("aktien") != "0"
        report = workflow.get_scheme_report(as_of, scope, include_stocks=stocks, new_money=amount)
        rows = [{"key": row.key, "label": BY_KEY[row.key].label, "level": row.level, "parent": BY_KEY[row.key].parent or "", "leaf": row.leaf, "input": plain(row.percent),
                 "amount": money(row.amount), "weight": share(row.weight), "target": share(row.target), "drift": share(row.drift, True),
                 "difference": money(row.difference, True),
                 "state": "" if row.drift is None or row.drift == ZERO else "unter" if row.drift < ZERO else "ueber"} for row in report.rows]
        leaves = [row for row in report.rows if row.leaf and row.difference is not None]

        def extreme(row):
            return {"label": leaf_label(row.key), "difference": money(row.difference, True)}
        under = min(leaves, key=lambda row: row.difference, default=None)
        over = max(leaves, key=lambda row: row.difference, default=None)
        held = {}
        for item in report.positions:
            if item.amount is not None and item.source != "aktie_aus":
                for key, _value in item.parts:
                    held.setdefault(key, []).append(item.name)
        for row in rows:
            row["names"] = held.get(row["key"], ())
        needle = query.casefold()
        positions = [{"id": item.instrument_id, "name": item.name, "kind": labels.get(item.asset_type, item.asset_type or "–"),
                      "amount": money(item.amount) if item.amount is not None else "ohne Kurswert", "source": item.source,
                      "source_text": SOURCE_TEXT[item.source],
                      "own": item.instrument_id in dict(report.settings.assignments),
                      "parts": [(key, plain(value)) for key, value in item.parts] + [("", "")] * (MAX_PARTS - len(item.parts)),
                      "split": len(item.parts) > 1 or any(value != 100 for _key, value in item.parts)}
                     for item in report.positions if needle in item.name.casefold()]
        return {"rows": rows, "positions": positions, "leaves": [(key, leaf_label(key)) for key in LEAVES], "none": NONE,
                "open": [(item.name, money(item.amount)) for item in report.positions if item.source == "offen" and item.amount is not None],
                "total": money(report.total), "outside": money(report.outside) if ZERO < report.outside else None, "stocks": stocks,
                "under": extreme(under) if under is not None and under.difference < ZERO else None,
                "over": extreme(over) if over is not None and ZERO < over.difference else None,
                "suggested": sum(item.source == "vorschlag" for item in report.positions), "data_revision": report.data_revision,
                "money": {"text": text, "error": error,
                          "rows": [{"label": leaf_label(row.key), "before": money(row.before), "share": money(row.share), "after": share(row.after_weight),
                                    "target": share(row.target)} for row in report.money if ZERO < row.share]}}

    def saved(problem, done: str, area: str, anchor: str):
        return redirect(url_for("neu_analysis_page", tab="ziele", bereich=area, date=request.form.get("date") or None, step=request.form.get("step") or None,
                                depot=request.form.get("depot") or None, aktien="0" if request.form.get("aktien") == "0" else None,
                                manual_error=problem, manual_ok=None if problem else done) + anchor, code=303)

    def store(change, done: str, area: str, anchor: str):
        problem = None
        try:
            workflow.save_scheme_settings(change(workflow.get_scheme_settings()))
        except ValueError as failure:
            problem = str(failure)
        except ApplicationError as failure:
            problem = failure.message
        return saved(problem, done, area, anchor)

    @app.post("/neu/analyse/zielschema/ziele")
    def neu_scheme_targets_save():
        def change(current):
            if request.form.get("vorgabe") == "1":
                return replace(current, percents=())
            return replace(current, percents=tuple((node.key, number(request.form.get(f"ziel_{node.key}", "").strip() or "0")) for node in NODES))
        return store(change, "Ziele gespeichert", "bausteine", "#an-building")

    @app.post("/neu/analyse/zielschema/zuordnung")
    def neu_scheme_assignment_save():
        def change(current):
            merged = dict(current.assignments)   # nicht angezeigte Wertpapiere (anderes Depot, Suche) bleiben erhalten
            for instrument in dict.fromkeys(request.form.getlist("papier")):
                keys = request.form.getlist(f"baustein_{instrument}")[:MAX_PARTS]
                shares = request.form.getlist(f"anteil_{instrument}")[:MAX_PARTS]
                if (not keys or keys[0] in {"", NONE}) and (any(keys[1:]) or any(text.strip() for text in shares)):
                    raise ValueError("Zum Aufteilen bitte auch den ersten Baustein selbst auswählen.")
                if not keys or keys[0] == "":
                    merged.pop(instrument, None)       # wieder Vorschlag
                elif keys[0] == NONE:
                    merged[instrument] = ()
                else:
                    parts = [(key, number(text.strip()) if text.strip() else None) for key, text in zip(keys, shares) if key and key != NONE]
                    if len(parts) > 1 and any(value is None for _key, value in parts):
                        raise ValueError("Beim Aufteilen bitte für jeden Baustein einen Anteil eingeben.")
                    merged[instrument] = tuple((key, value if value is not None else Decimal(100)) for key, value in parts)
            return replace(current, assignments=tuple(merged.items()))
        return store(change, "Zuordnung gespeichert", "zuordnung", "#an-scheme-assign")

    return scheme_view
