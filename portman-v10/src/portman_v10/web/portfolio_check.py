"""Analyse-Reiter „Ist & Soll“, Anlageklassen und eigene Regeln (V10-390, V10-426): Anzeige und Eingabe der eigenen Regeln; alle Werte kommen aus dem Kern."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace

from flask import abort, redirect, render_template, request, url_for

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.portfolio_check import STATUSES
from portman_v10.application.region_analysis import region_names
from portman_v10.application.sector_analysis import SECTOR_NAMES
from portman_v10.domain.rational import RationalAmount

STATUS_TEXT = {
    "ueber": ("Über Grenze", "Der Anteil liegt über deinem Höchstwert oder Ziel."),
    "pruefen": ("Überprüfen", "Zu klein, zu teuer oder weitgehend doppelt nach deinen Regeln."),
    "unter": ("Unter Ziel", "Die Position oder ihre Anlageklasse liegt unter deinem Ziel."),
    "daten": ("Daten fehlen", "Mindestens eine deiner Regeln ist nicht prüfbar."),
    "rahmen": ("Im Rahmen", "Keine deiner Regeln ist verletzt."),
    "ohne": ("Keine Regel greift", "Für diese Wertpapiere hast du noch keine passende Regel."),
}
RULE_FIELDS = (("max_single", "Höchstanteil je Aktie", "%"), ("max_fund", "Höchstanteil je Fonds oder ETF", "%"),
               ("min_position", "Mindestgröße je Position", "€"), ("max_ter", "Höchste laufende Kosten (TER)", "% p. a."),
               ("max_overlap", "Höchste Überschneidung zweier Fonds", "%"), ("tolerance", "Toleranz um Ziele einzelner Wertpapiere", "Prozentpunkte"))
TARGET_FIELDS = {"positions": "pos_", "regions": "reg_", "sectors": "bra_"}
ZERO = RationalAmount(0)


def register_portfolio_check(app, workflow, *, state, all_pages, euro, percent, number, shares, account_names, class_labels):
    labels = {**class_labels, "etc": "ETC", "unbekannt": "Ohne Anlageklasse"}

    def plain(value) -> str:
        return format(value.normalize(), "f").replace(".", ",") if value is not None else ""

    def money(value, signed=False) -> str:
        view = euro(value, signed)
        return view["text"] + "\u00a0€" if view else "–"

    def money_input(text: str):
        """„10.000“ sind zehntausend Euro, nicht zehn."""
        value = text.strip().replace(" ", "")
        return number(value.replace(".", "") if re.fullmatch(r"\d{1,3}(\.\d{3})+", value) else value)

    def share(value, digits=2, signed=False) -> str:
        return percent(value, digits, signed) + "\u00a0%"

    def masters() -> dict:
        return {item.instrument_id: item for item in all_pages(workflow.list_instruments)}

    def reason_text(reason, names) -> str:
        code = reason.code
        if code == "hoechstanteil":
            return f"Anteil {share(reason.value)}, deine Grenze ist {share(reason.limit)}."
        if code == "ziel":
            return f"Anteil {share(reason.value)}, dein Ziel ist {share(reason.limit)}."
        if code == "klein":
            return f"Kurswert {money(reason.value)}, deine Mindestgröße ist {money(reason.limit)}."
        if code == "teuer":
            hundred = RationalAmount(100)
            return f"TER {share(reason.value / hundred)}, deine Obergrenze ist {share(reason.limit / hundred)}."
        if code == "doppelt":
            return f"Mindestens {share(reason.value, 1)} gleiche Bestandteile wie {names.get(reason.subject, reason.subject)}."
        if code == "anlageklasse":
            return f"Anlageklasse {labels.get(reason.subject, reason.subject)}: {share(reason.value)}, dein Ziel ist {share(reason.limit)}."
        return {"kurswert": "Kein Kurswert in EUR.", "teilwert": "In einem Depot fehlt der Kurswert; der Anteil ist zu niedrig.",
                "klasse": "Die Anlageklasse ist nicht hinterlegt.", "ter": "Die TER ist nicht hinterlegt.",
                "positionsliste": "Es liegt keine ausreichende Positionsliste vor; Überschneidungen sind nicht prüfbar."}[code]

    def list_view(report, instruments, query: str = "") -> dict:
        funds = {item.isin: item.name for item in instruments.values() if item.isin}
        counts = Counter(row.status for row in report.rows)
        groups = []
        for status in STATUSES:
            rows = []
            for row in report.rows:
                item = instruments.get(row.instrument_id)
                name = item.name if item else "Wertpapier"
                if row.status != status or query and query.casefold() not in f"{name} {item.isin if item else ''}".casefold():
                    continue
                reasons = [reason_text(reason, funds) for reason in row.reasons]
                rows.append({"id": row.instrument_id, "name": name, "kind": labels.get(row.asset_class, row.asset_class),
                             "weight": share(row.weight) if row.weight is not None else "–", "amount": money(row.amount),
                             "reasons": reasons, "valued": row.amount is not None})
            if rows:
                groups.append({"status": status, "title": STATUS_TEXT[status][0], "text": STATUS_TEXT[status][1], "rows": rows})
        return {"groups": groups, "counts": [(status, STATUS_TEXT[status][0], counts[status]) for status in STATUSES if counts[status]]}

    def rules_view(settings, report, instruments) -> dict:
        rules = settings.rules
        chosen = {key: dict(getattr(rules, key)) for key in TARGET_FIELDS}
        held = sorted(((row.instrument_id, instruments[row.instrument_id].name if row.instrument_id in instruments else "Wertpapier")
                       for row in report.rows), key=lambda item: item[1].casefold())
        options = {"positions": held, "regions": [(name, name) for name in region_names()], "sectors": [(name, name) for name in SECTOR_NAMES]}
        titles = {"positions": "Ziele für einzelne Wertpapiere", "regions": "Ziele nach Region", "sectors": "Ziele nach Sektor"}
        own = any(getattr(rules, key) is not None for key, _label, _unit in RULE_FIELDS if key != "tolerance") or any(chosen.values())
        return {"fields": [{"key": key, "label": label, "unit": unit, "value": plain(getattr(rules, key))} for key, label, unit in RULE_FIELDS],
                "targets": [{"title": titles[key], "count": len(chosen[key]),
                             "rows": [{"field": prefix + name, "label": label, "value": plain(chosen[key].get(name))}
                                      for name, label in options[key]]} for key, prefix in TARGET_FIELDS.items()],
                "own": own, "active": own or bool(settings.targets)}

    def money_view(as_of, scope) -> dict:
        text = (request.args.get("neu") or "").strip()
        result = {"text": text, "rows": (), "error": None}
        if text:
            try:
                amount = RationalAmount.from_decimal(format(money_input(text), "f"))
                result["rows"] = [{"label": labels.get(row.key, row.key), "before": money(row.before), "share": money(row.share),
                                   "none": row.share == ZERO, "after": share(row.after_weight), "target": share(row.target)}
                                  for row in workflow.get_new_money_plan(as_of, amount, scope)]
                result["amount"] = money(amount)
            except ValueError as failure:
                result["error"] = str(failure)
            except ApplicationError as failure:
                result["error"] = failure.message
        return result

    def drift_view(drift, settings, unvalued: int) -> dict:
        """Ist und Ziel je Anlageklasse (V10-359); hier nur Beschriftung und Balkengeometrie."""
        targets, band = dict(settings.targets), float(settings.band) / 100
        reach = max([band * 2] + [abs(row.drift.numerator / row.drift.denominator) for row in drift if row.drift is not None])
        rows = []
        for row in drift:
            bar = trade = None
            if row.drift is not None:
                size = row.drift.numerator / row.drift.denominator / reach * 58
                bar = {"x": f"{60 + min(size, 0):.1f}", "w": f"{max(abs(size), 1):.1f}",
                       "band_x": f"{60 - band / reach * 58:.1f}", "band_w": f"{band / reach * 116:.1f}"}
                if row.outside:
                    trade = {"action": "Kaufen" if ZERO < row.trade else "Verkaufen",
                             "text": euro(row.trade if ZERO < row.trade else ZERO - row.trade, False)["text"]}
            rows.append({"key": row.key, "label": labels.get(row.key, row.key), "amount": euro(row.amount, False), "weight": percent(row.weight),
                         "target": plain(targets.get(row.key)), "drift": percent(row.drift, signed=True) if row.drift is not None else None,
                         "outside": row.outside, "bar": bar, "trade": trade})
        return {"rows": rows, "band": plain(settings.band), "has_targets": bool(targets), "unvalued": unvalued,
                "outside": sum(row.outside for row in drift)}

    def check_view(as_of, scope, query: str) -> dict:
        report, instruments = workflow.get_portfolio_check(as_of, scope), masters()
        settings = report.settings
        return {"list": list_view(report, instruments, query), "rules": rules_view(settings, report, instruments),
                "drift": drift_view(report.classes, settings, sum(row.amount is None for row in report.rows)),
                "violated": sum(row.status in ("ueber", "pruefen", "unter") for row in report.rows),
                "overlap": settings.rules.max_overlap is not None,
                "money": money_view(as_of, scope), "data_revision": report.data_revision}

    def gap_state(drift, outside, uncertain) -> dict:
        if not outside:
            return {"text": "im Band", "warn": False}
        if drift < ZERO:
            return {"text": "unter Ziel, unsicher" if uncertain else "unter Ziel", "warn": True}
        return {"text": "über Ziel", "warn": True}

    def selected():
        _today, as_of, error, _step, _depots, depot = state()
        if error:
            abort(400, description=error)
        return as_of, (depot,) if depot else ()

    @app.get("/neu/analyse/ist-stand/durchschau")
    def neu_check_look_through():
        """Fondsdurchschau: lädt nach, weil der Datenserver beim ersten Abruf mehrere Sekunden braucht."""
        as_of, scope = selected()
        try:
            report = workflow.get_portfolio_check(as_of, scope, look_through=True)
        except ApplicationError as failure:
            return render_template("neu/_ist_durchschau.html", problem=failure.message, look=None, check=None)
        if report.look is None:
            return render_template("neu/_ist_durchschau.html", problem=report.look_error, look=None, check=None)
        look, instruments, rules = report.look, masters(), report.settings.rules
        names = {item.isin: item.name for item in instruments.values() if item.isin}
        limit = RationalAmount.from_decimal(format(rules.max_single, "f")) / RationalAmount(100) if rules.max_single is not None else None

        def gap_rows(rows):
            return [{"label": row.name, "weight": share(row.share), "target": share(row.target), "drift": percent(row.drift, 2, True),
                     "state": gap_state(row.drift, row.outside, row.uncertain)} for row in rows]
        view = {"as_of": ".".join(reversed(look.as_of[:10].split("-"))) if look.as_of else None,
                "pairs": [{"left": names.get(pair.left, pair.left), "right": names.get(pair.right, pair.right),
                           "overlap": share(RationalAmount(int(pair.overlap * 1000), 1000), 1), "warn": rules.max_overlap is not None and pair.overlap * 100 > float(rules.max_overlap)}
                          for pair in look.pairs[:12]],
                "companies": [{"name": item.name, "total": share(item.total), "direct": share(item.direct) if ZERO < item.direct else "–",
                               "funds": share(item.total - item.direct) if ZERO < item.total - item.direct else "–", "count": len(item.funds),
                               "sources": ", ".join(name for name, _value in item.funds), "warn": limit is not None and limit < item.total}
                              for item in look.companies],
                "gaps": [{"title": "Region", "rows": gap_rows(look.regions), "unknown": share(look.region_unknown)},
                         {"title": "Sektor", "rows": gap_rows(look.sectors), "unknown": share(look.sector_unknown)}],
                "missing": [instruments[row.instrument_id].name for row in report.rows if row.asset_class in ("ETF", "fund")
                            and row.instrument_id in instruments and instruments[row.instrument_id].isin not in look.covered]}
        refreshed = list_view(report, instruments, (request.args.get("q") or "").strip()) if rules.max_overlap is not None else None
        return render_template("neu/_ist_durchschau.html", problem=None, look=view, check=refreshed, link_args=link_args())

    def link_args() -> dict:
        return {"date": request.args.get("date") or None, "depot": request.args.get("depot") or None}

    @app.get("/neu/analyse/ist-stand/verkauf")
    def neu_check_sale():
        as_of, scope = selected()
        try:
            effects = workflow.get_sale_effects(as_of, request.args.get("wertpapier", ""), scope)
        except ApplicationError as failure:
            return render_template("neu/_ist_verkauf.html", rows=(), problem=failure.message)
        names = account_names()
        rows = [{"depot": names.get(item.account_id, "Depot"), "kind": "bis zur Grenze" if item.kind == "grenze" else "ganze Position",
                 "quantity": shares(item.sale.quantity), "proceeds": money(item.sale.proceeds), "gain": money(item.sale.gain, True),
                 "tax": money(item.sale.tax), "net": money(item.sale.net),
                 "weight": share(item.weight) if item.weight is not None else "–",
                 "class_weight": share(item.class_weight) if item.class_weight is not None else "–", "note": item.note} for item in effects]
        return render_template("neu/_ist_verkauf.html", rows=rows, problem=None, notes=tuple(dict.fromkeys(row["note"] for row in rows if row["note"])))

    @app.post("/neu/analyse/ist-stand/regeln")
    def neu_check_rules_save():
        current, problem = workflow.get_analysis_settings(), None
        try:
            values = {}
            for key, _label, unit in RULE_FIELDS:
                text = request.form.get(key, "").strip()
                if text:
                    values[key] = money_input(text) if unit == "€" else number(text)
                elif key != "tolerance":
                    values[key] = None
            for key, prefix in TARGET_FIELDS.items():
                merged = dict(getattr(current.rules, key))  # nicht angezeigte Ziele (anderes Depot) bleiben erhalten
                for name, text in request.form.items():
                    if name.startswith(prefix):
                        merged.pop(name.removeprefix(prefix), None)
                        if text.strip():
                            merged[name.removeprefix(prefix)] = number(text)
                values[key] = tuple(merged.items())
            workflow.save_analysis_settings(replace(current, rules=replace(current.rules, **values)))
        except ValueError as failure:
            problem = str(failure)
        except ApplicationError as failure:
            problem = failure.message
        return redirect(url_for("neu_analysis_page", tab="ziele", date=request.form.get("date") or None, step=request.form.get("step") or None,
                                depot=request.form.get("depot") or None, bereich="regeln", manual_error=problem,
                                manual_ok=None if problem else "Regeln gespeichert") + "#an-check", code=303)

    return check_view
