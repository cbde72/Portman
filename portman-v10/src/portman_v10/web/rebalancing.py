"""Analyse-Reiter „Simulator“ (V10-452): Plan eingeben und Ergebnis zeigen; gerechnet wird nur im Kern."""
from __future__ import annotations

import re
from dataclasses import replace
from datetime import date
from decimal import Decimal

from flask import abort, flash, redirect, request, url_for

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.rebalancing_simulation import CHURCH_RATES, PlannedTrade, RebalancingPlan, TaxAssumption
from portman_v10.application.target_scheme import BY_KEY
from portman_v10.domain.rational import RationalAmount
from portman_v10.web.target_scheme import leaf_label

ZERO = RationalAmount(0)
EMPTY_ROWS = 3
SETTINGS = ("fee_fixed", "fee_percent", "fee_max", "threshold", "min_order", "max_tax", "max_fee_percent")
ASSUMPTIONS = ("exemption", "stock_pot", "other_pot")


def register_rebalancing(app, workflow, *, euro, percent, number, count, class_labels):
    labels = {**class_labels, "etc": "ETC"}

    def money(value, signed=False) -> str:
        view = euro(value, signed) if value is not None else None
        return view["text"] + "\u00a0€" if view else "–"

    def share(value) -> str:
        return percent(value, 1) + "\u00a0%" if value is not None else "–"

    def plain(value) -> str:
        return format(value, "f").rstrip("0").rstrip(".").replace(".", ",") if value is not None and "." in format(value, "f") else \
            format(value, "f") if value is not None else ""

    def entered(name_or_text: str) -> Decimal | None:
        """„1.000“ sind tausend, nicht eins; „0.500“ bleibt ein halbes Stück."""
        text = name_or_text.strip().replace(" ", "")
        if not text:
            return None
        return number(text.replace(".", "") if re.fullmatch(r"[1-9]\d{0,2}(\.\d{3})+", text) else text)

    def group_label(basis: str, key: str) -> str:
        return leaf_label(key) if basis == "bausteine" and key in BY_KEY else labels.get(key, key)

    def day(value) -> str:
        return f"{value:%d.%m.%Y}"

    def names():
        items, cursor = {}, None
        while True:
            page = workflow.list_instruments(cursor, 500)
            items.update((item.instrument_id, item.name) for item in page.items)
            cursor = page.next_cursor
            if cursor is None:
                return items

    def view(depots) -> dict:
        simulation = workflow.simulate_rebalancing(workflow.get_rebalancing_plan(), date.today())
        plan, result = simulation.plan, simulation.result
        instruments, depot_names = names(), {item.account_id: item.name for item in depots}

        def title(account_id, instrument_id):
            return {"name": instruments.get(instrument_id, "Wertpapier"), "depot": depot_names.get(account_id, "Depot")}
        choices = sorted(({"key": f"{item.account_id}:{item.instrument_id}", **title(item.account_id, item.instrument_id), "quantity": count(item.quantity)}
                          for item in simulation.positions), key=lambda item: (item["name"].casefold(), item["depot"].casefold()))
        known = {item["key"] for item in choices}

        def inputs(side):
            rows = []
            for trade in plan.trades:
                if trade.side == side:
                    key = f"{trade.account_id}:{trade.instrument_id}"
                    rows.append({"key": key, "value": plain(trade.value), "fee": plain(trade.fee),
                                 "gone": None if key in known else title(trade.account_id, trade.instrument_id)})
            return rows + [{"key": "", "value": "", "fee": "", "gone": None}] * EMPTY_ROWS

        def tone(value):
            return "" if value is None or value == ZERO else "positive" if ZERO < value else "negative"
        rows = []
        for item in result.trades:
            days = [lot.acquired_on for lot in item.lots if lot.acquired_on]
            sale = item.trade.side == "verkauf"
            rows.append({**title(item.trade.account_id, item.trade.instrument_id), "side": "Verkauf" if sale else "Kauf", "sale": sale,
                         "quantity": count(item.quantity) if item.quantity is not None else "–", "volume": money(item.volume), "fee": money(item.fee),
                         "problem": item.problem, "cost": money(item.cost), "gain": money(item.gain, True), "gain_tone": tone(item.gain),
                         "advance": money(item.advance) if item.advance != ZERO else None, "legacy_open": item.legacy_open,
                         "legacy": money(item.legacy_gain, True) if item.legacy_gain != ZERO else None,
                         "tax_free": money(item.tax_free, True) if item.tax_free != ZERO else None, "old_note": item.old_note,
                         "advance_gaps": ", ".join(map(str, item.advance_gaps)), "taxable": money(item.taxable, True),
                         "offset": money(item.offset), "to_pot": money(item.to_pot) if item.to_pot is not None and ZERO < item.to_pot else None,
                         "exemption": money(item.exemption_used), "tax": money(item.tax), "refund": item.tax is not None and item.tax < ZERO,
                         "net": money(item.net, True), "lots": len(item.lots),
                         "oldest": day(min(days)) if days else None, "youngest": day(max(days)) if days else None})
        ends = {item.state.subject_id: item for item in result.subjects}
        subjects = []
        known_states = {item.subject_id: item for item in simulation.known_states}
        for state in simulation.states:
            end = ends.get(state.subject_id)
            own = next((item for item in plan.assumptions if item.subject_id == state.subject_id), None)
            outdated = own is not None and own.outdated(simulation.as_of)
            base = known_states.get(state.subject_id, state)

            def portman(name):
                value = getattr(base, name)
                return money(value) if value is not None else "unbekannt"
            subjects.append({
                "entered": day(own.entered_on) if own and own.entered_on and not outdated else None,
                "dropped": own.entered_on.year if outdated and any(getattr(own, name) is not None for name in ASSUMPTIONS) else None,
                "bank_as_of": day(base.exemption_as_of) if base.exemption_as_of else None,
                "id": state.subject_id, "label": state.label, "used": end is not None, "missing": end is not None and bool(state.missing),
                "fields": [{"name": name, "label": label, "own": plain(getattr(own, name)) if own and not outdated else "",
                            "portman": portman(name) if name in state.own else None,
                            "now": money(getattr(state, name)) if getattr(state, name) is not None else "unbekannt",
                            "bank": name in base.bank_pots and name not in state.own,
                            "after": money(after(end)) if end is not None else None}
                           for name, label, after in (("exemption", "Freistellung frei", lambda e: (e.state.exemption or ZERO) - e.end.exemption_used),
                                                      ("stock_pot", "Aktienverluste", lambda e: e.end.stock_pot),
                                                      ("other_pot", "Allgemeine Verluste", lambda e: e.end.other_pot))],
                "church": plain(own.church) if own and own.church is not None else "", "church_open": state.church is None,
                "tax": money(end.end.tax) if end else None, "next": money(end.next_year_tax) if end else None})
        difference = result.next_year_tax - result.tax if result.next_year_tax is not None else None
        return {
            "as_of": day(simulation.as_of), "sales": inputs("verkauf"), "buys": inputs("kauf"), "choices": choices,
            "settings": {name: plain(getattr(plan, name)) for name in SETTINGS}, "basis": plan.basis, "church_rates": [plain(rate) for rate in CHURCH_RATES],
            "rows": rows, "subjects": subjects, "has_sales": any(row["sale"] for row in rows), "open": result.open_count, "has_targets": simulation.has_targets,
            "total": {"proceeds": money(result.proceeds), "fees": money(result.fees), "gain": money(result.gain, True), "gain_tone": tone(result.gain),
                      "tax": money(result.tax), "net": money(result.net, True), "purchases": money(result.purchases), "left": money(result.left, True),
                      "short": result.left < ZERO},
            "next_year": {"year": simulation.as_of.year + 1, "tax": money(result.next_year_tax),
                          "less": money(ZERO - difference) if difference < ZERO else None, "more": money(difference) if ZERO < difference else None}
            if difference is not None and difference != ZERO else None,
            "legacy_open": any(item.legacy_open for item in result.trades), "unknown": any(item["missing"] for item in subjects),
            "groups": [{"label": group_label(plan.basis, row.key), "before": money(row.before), "planned": money(row.planned),
                        "share": money(row.share) if ZERO < row.share else "–", "before_weight": share(row.before_weight),
                        "after_weight": share(row.after_weight), "target": share(row.target)} for row in result.groups] if rows else [],
            "data_revision": simulation.data_revision}

    def read_form() -> RebalancingPlan:
        trades = []
        for side in ("verkauf", "kauf"):
            for key, value, fee in zip(*(request.form.getlist(f"{side}_{name}") for name in ("position", "wert", "gebuehr"))):
                if not key:
                    if value.strip() or fee.strip():
                        raise ValueError("Bitte zu jeder Eingabe auch das Wertpapier auswählen.")
                    continue
                account_id, _separator, instrument_id = key.partition(":")
                trades.append(PlannedTrade(side, account_id, instrument_id, entered(value), entered(fee)))
        assumptions, saved = [], {item.subject_id: item for item in workflow.get_rebalancing_plan().assumptions}
        for subject_id in dict.fromkeys(request.form.getlist("bezug")):
            values = [entered(request.form.get(f"{name}_{subject_id}", "")) for name in ASSUMPTIONS] + [entered(request.form.get(f"church_{subject_id}", ""))]
            if any(value is not None for value in values):
                before = saved.get(subject_id)
                same = before is not None and [getattr(before, name) for name in ASSUMPTIONS] == values[:-1]
                assumptions.append(TaxAssumption(subject_id, *values, before.entered_on if same else date.today()))
        settings = {name: entered(request.form.get(name, "")) for name in SETTINGS}
        for name in ("fee_fixed", "fee_percent", "threshold", "min_order"):
            settings[name] = settings[name] if settings[name] is not None else Decimal(0)
        return RebalancingPlan(tuple(trades), assumptions=tuple(assumptions), basis=request.form.get("basis", "bausteine"), **settings)

    @app.post("/neu/analyse/rebalancing")
    def neu_rebalancing_save():
        action, depot, problem, done = request.form.get("aktion", "rechnen"), request.form.get("depot") or None, None, "Plan gespeichert und berechnet"
        if action not in {"rechnen", "vorschlag", "leeren"}:
            abort(400)
        try:
            plan = read_form()
            if invalid := plan.problem():
                raise ValueError(invalid)
            if action == "leeren":
                plan, done = replace(plan, trades=()), "Aufträge entfernt, Angaben behalten"
            elif action == "vorschlag":
                plan, proposal = workflow.propose_rebalancing(plan, date.today(), (depot,) if depot else ())
                sales = len(proposal.trades)
                done = f"{sales} {'Verkauf' if sales == 1 else 'Verkäufe'} vorgeschlagen" if sales else "Kein passender Verkauf gefunden"
                if proposal.unmet:
                    done += ". Noch über Ziel: " + ", ".join(f"{group_label(plan.basis, key)} ({money(rest)})" for key, rest in proposal.unmet[:5])
                if proposal.skipped:
                    found = names()
                    done += (". Nicht berücksichtigt (Steuer unbekannt oder auf mehrere Bausteine verteilt): "
                             + ", ".join(found.get(key, "Wertpapier") for key in proposal.skipped[:5]))
            workflow.save_rebalancing_plan(plan)
        except ValueError as failure:
            problem = str(failure)
        except ApplicationError as failure:
            problem = failure.message
        flash(problem or done, "sim-fehler" if problem else "sim-ok")   # nicht in der Adresse: Die Meldung nennt Beträge
        return redirect(url_for("neu_analysis_page", tab="simulation", depot=depot), code=303)
    return view


__all__ = ["register_rebalancing"]
