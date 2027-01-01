"""Reiter „Überblick“ der Portfolioanalyse (V10-388, V10-428): Hinweise, Monat und Sparziel. Nur Anzeige und Eingabe, Werte aus dem Kern."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, timedelta

from flask import abort, flash, redirect, render_template, request, url_for

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.everyday import SavingsGoal, month_change
from portman_v10.domain.rational import RationalAmount
from portman_v10.web import neu as neu_view
from portman_v10.web.statement_gaps import gap_view
from portman_v10.web.wealth_table import register_wealth_table, table_view

VIEWS = (("hinweise", "Hinweise"), ("monat", "Monat"), ("ziel", "Sparziel"))
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")
ZERO = RationalAmount(0)


def _tone(value) -> str:
    return "" if value is None or value == ZERO else "tone-positive" if ZERO < value else "tone-negative"


def amount_cell(euro, value, signed=False) -> dict:
    """MonthAmount oder Betrag als Text; unbekannt bleibt „–“."""
    amount, complete = (value.amount, value.complete) if hasattr(value, "complete") else (value, True)
    view = euro(amount, signed)
    return {"text": view["text"] + "\u00a0€" if view else "–", "tone": _tone(amount) if signed else "", "partial": not complete and view is not None}


def register_everyday(app, workflow, *, all_pages, euro, number, class_labels, course_server_url=lambda: ""):
    """Liefert die Ansicht des Reiters: ``overview(ansicht)`` → Bereich, Bereichsliste, Daten und Meldung."""
    def cell(value, signed=False) -> dict:
        return amount_cell(euro, value, signed)

    def euros(text: str):
        """Euro-Eingabe: „100.000“ sind hunderttausend, nicht hundert."""
        value = text.strip().replace(" ", "")
        return number(value.replace(".", "") if re.fullmatch(r"\d{1,3}(\.\d{3})+", value) else value)

    def names() -> tuple[dict, dict]:
        return ({item.account_id: item.name for item in all_pages(workflow.list_accounts)},
                {item.instrument_id: item.name for item in all_pages(workflow.list_instruments)})

    def hints_view(today: date) -> dict:
        report = workflow.get_hints(today)
        accounts, instruments = names()
        labels = {**class_labels, "etc": "ETC", "unbekannt": "Ohne Anlageklasse"}
        rows = []
        for hint in report.hints:
            amount = euro(hint.amount) if hint.amount is not None else None
            if hint.kind == "laufzeit":
                when = f"seit {-hint.days} Tag{'en' if hint.days != -1 else ''} abgelaufen" if hint.days < 0 else \
                    "läuft heute aus" if hint.days == 0 else f"läuft in {hint.days} Tag{'en' if hint.days != 1 else ''} aus"
                title, text = f"{accounts.get(hint.subject, 'Konto')}: Laufzeit {when}", f"Ende am {hint.day:%d.%m.%Y}. Wiederanlage prüfen und die neue Kondition eintragen."
                link, action = url_for("neu_dashboard_page") + "#db-cash", "Konditionen"
            elif hint.kind == "saldo":
                view = gap_view(hint.gap, accounts.get(hint.subject, "Konto"))
                title, text, link, action = view["title"], view["text"], view["link"], view["action"]
            elif hint.kind == "rebalancing":
                buy = hint.amount is not None and ZERO < hint.amount
                size = euro(hint.amount if buy or hint.amount is None else ZERO - hint.amount)
                title = f"{labels.get(hint.subject, hint.subject)}: außerhalb des Zielbands"
                text = f"{size['text']} € {'unter' if buy else 'über'} dem Zielgewicht." if size else ""
                link, action = url_for("neu_analysis_page", tab="ziele") + "#an-classes", "Ist & Soll"
            elif hint.kind == "dividende":
                title = f"{instruments.get(hint.subject, 'Wertpapier')}: Dividende noch nicht gebucht"
                text = f"Erwartet um den {hint.day:%d.%m.%Y}" + (f", im Vorjahr {amount['text']} € brutto" if amount else "") + ". Beleg fehlt, wurde verschoben oder die Zahlung entfiel."
                link, action = url_for("neu_dividends_page"), "Dividenden"
            elif hint.kind == "kursmarke":
                name = instruments.get(hint.subject, "Wertpapier")
                if hint.note == "ohne-kurs":
                    title = f"{name}: Kursmarke nicht prüfbar"
                    text = f"Letzter Kurs vom {hint.day:%d.%m.%Y}, zu alt für die Prüfung." if hint.day else "Für dieses Wertpapier ist kein Kurs bekannt."
                else:
                    title = f"{name}: {'untere' if hint.note == 'unten' else 'obere'} Kursmarke erreicht"
                    text = f"Letzter Kurs {amount['text']} € vom {hint.day:%d.%m.%Y}."
                link, action = url_for("neu_security_page", instrument_id=hint.subject) + "#kursmarken", "Wertpapier"
            elif hint.kind == "konto":
                title = f"{accounts.get(hint.subject, 'Konto')}: seit {hint.days} Tagen nichts Neues"
                text = f"Letzte Buchung oder letzter Report am {hint.day:%d.%m.%Y}; das ist länger als sonst. Auszug importieren oder Umsätze abrufen."
                link, action = url_for("neu_onlineabruf_page"), "Onlineabruf"
            elif hint.kind == "kursquelle":
                since = f"seit {hint.days} Tagen"
                if hint.subject == "server":
                    title, text = f"Kursserver {since} nicht erreichbar", f"Letzter Kontakt am {hint.day:%d.%m.%Y}. Kurse in Portman werden nicht mehr erneuert."
                elif hint.subject == "abweichung":
                    title = "Ein Kurs ist auffällig" if hint.days == 1 else f"{hint.days} Kurse sind auffällig"
                    text = "Der Quellenvergleich des Kursservers meldet eine Abweichung, einen Sprung oder einen veralteten Kurs. Bitte dort unter „Prüfung“ ansehen."
                elif hint.subject == "weitere":
                    title, text = "Weitere Kursquellen liefern nichts Neues", f"Letzter Kurstag: {hint.note}. Portman bewertet nicht mit diesen Quellen."
                else:
                    title, text = f"{hint.note}: {since} keine neuen Kurse", f"Letzter Kurstag {hint.day:%d.%m.%Y}. Portman bewertet mit dieser Quelle, die Werte sind veraltet."
                link, action = course_server_url() or url_for("neu_background_page"), "Kursserver"
            elif hint.subject == "summe":
                title, text = f"Freistellungsaufträge liegen {amount['text']} € über dem Pauschbetrag", "Mindestens einen Auftrag bei der Bank senken oder den Pauschbetrag prüfen."
                link, action = url_for("neu_tax_page", ansicht="freistellung"), "Freistellung"
            else:
                title, text = "Freistellung ungünstig verteilt", "Bei einer Bank wurde Steuer einbehalten, bei einer anderen ist noch Freistellung übrig."
                link, action = url_for("neu_tax_page", ansicht="freistellung"), "Freistellung"
            rows.append({"title": title, "text": text, "link": link, "action": action, "urgent": hint.urgent, "kind": hint.kind})
        return {"rows": rows, "failed": report.failed, "targets_set": report.targets_set}

    def month_view(today: date) -> dict:
        try:
            year, month = (int(part) for part in request.args.get("monat", f"{today:%Y-%m}").split("-"))
            start = date(year, month, 1)
        except ValueError:
            abort(400, description="Monat ungültig")
        report = workflow.get_month_report(year, month, today)
        accounts, instruments = names()
        parts = {key: cell(report.parts[key], True) for key in ("capital_gains", "realized_capital_gains", "earnings", "neutral_transfers")
                 if key in report.parts}
        costs = {key: cell(report.parts[key]) for key in ("fees", "taxes") if key in report.parts}
        following = (start + timedelta(days=32)).replace(day=1)
        return {
            "title": f"{MONTHS[month - 1]} {year}", "until": f"{report.end:%d.%m.%Y}", "running": report.end == today and following > today,
            "previous": f"{start - timedelta(days=1):%Y-%m}", "next": f"{following:%Y-%m}" if following <= today else None,
            "wealth": cell(report.wealth[1]), "wealth_change": cell(month_change(report.wealth), True),
            "cash": cell(report.cash[1]), "cash_change": cell(month_change(report.cash), True),
            "ratio": neu_view.percent_view(report.ratio), "ratio_partial": report.ratio_status == "partial",
            "dividends": cell(report.dividends), "interest": cell(report.interest), "parts": parts, "costs": costs,
            "income": [{"day": f"{entry.date:%d.%m.}", "name": instruments.get(entry.instrument_id) or accounts.get(entry.account_id) or "Ertrag",
                        "kind": "Dividende" if entry.income_type == "dividend" else "Zinsen", "amount": cell(entry.amount)} for entry in report.income],
            "missing": [{"name": instruments.get(item.instrument_id, "Wertpapier"), "day": f"{item.expected:%d.%m.%Y}",
                         "amount": cell(item.previous_amount)} for item in report.missing],
            "stale": [{"name": accounts.get(item.account_id, "Konto"), "day": f"{item.last:%d.%m.%Y}"} for item in report.stale]}

    def goal_view(today: date) -> dict:
        goal = workflow.get_everyday_settings().goal

        def text(value):
            return neu_view.de_number(format(value.normalize(), "f"))

        def exact(value):
            return RationalAmount.from_decimal(format(value, "f"))
        result = {"form": {"target": text(goal.target), "monthly": text(goal.monthly), "rate": text(goal.rate), "inflation": text(goal.inflation),
                           "basis": goal.basis, "until": goal.until.isoformat() if goal.until else ""} if goal else
                  {"target": "", "monthly": "", "rate": "5", "inflation": "2", "basis": "wealth", "until": ""}, "projection": None}
        try:
            result["table"], result["table_error"] = table_view(workflow.get_wealth_table(today), today), None
        except ApplicationError as failure:
            result["table"], result["table_error"] = None, failure.message
        if goal is None:
            return result
        found = workflow.get_savings_projection(goal, today)
        chart = neu_view.capital_chart([(f"{point.day:%m/%Y}", exact(point.value), exact(point.paid_in)) for point in found.points], width=900, height=280)
        result["projection"] = {
            "start": cell(exact(found.start)), "incomplete": found.incomplete, "target": cell(exact(goal.target)),
            "reached": f"{MONTHS[found.reached.month - 1]} {found.reached.year}" if found.reached else None,
            "done": found.reached == today, "real": cell(exact(found.real_target)) if found.real_target is not None else None,
            "needed": cell(exact(found.needed_monthly)) if found.needed_monthly is not None else None,
            "until": f"{goal.until:%d.%m.%Y}" if goal.until else None,
            "scenarios": [{"rate": text(item.rate), "reached": f"{item.reached:%m/%Y}" if item.reached else "nicht in 60 Jahren"} for item in found.scenarios],
            "chart": {**chart, "hits": [{**hit, "value": cell(hit["value"]), "invested": cell(hit["invested"])} for hit in chart["hits"]]}}
        return result

    register_wealth_table(app, workflow, euros=euros)

    def overview(view: str | None) -> dict:
        view = view if view in dict(VIEWS) else "hinweise"
        data, error = None, None
        try:
            data = {"hinweise": hints_view, "monat": month_view, "ziel": goal_view}[view](date.today())
        except ApplicationError as failure:
            error = failure.message
        return {"view": view, "views": VIEWS, "data": data, "error": error}

    @app.get("/neu/ueberblick")
    def former_everyday_page():
        """Die Seite ist seit V10-428 ein Reiter der Portfolioanalyse; alte Lesezeichen führen dorthin."""
        if request.args.get("ansicht") == "freistellung":  # seit V10-427 auf der Seite „Steuern“
            return redirect(url_for("neu_tax_page", ansicht="freistellung"))
        return redirect(url_for("neu_analysis_page", tab="ueberblick",
                                **{key: request.args[key] for key in ("ansicht", "monat") if key in request.args}))

    @app.get("/neu/ueberblick/anzahl")
    def neu_everyday_count():
        """Kurzhinweis im Dashboard, nach dem Seitenaufbau nachgeladen; ohne Hinweise leer."""
        try:
            hints = workflow.get_hints(date.today()).hints
        except ApplicationError:
            hints = ()
        return render_template("neu/_hinweise_anzahl.html", count=len(hints), urgent=sum(hint.urgent for hint in hints))

    @app.post("/neu/ueberblick/einstellungen")
    def neu_everyday_save():
        section, current, problem = request.form.get("section"), workflow.get_everyday_settings(), None
        try:
            if section == "pauschbetrag":
                try:
                    allowance = int(request.form.get("allowance", ""))
                except ValueError:
                    raise ValueError("Bitte einen Pauschbetrag auswählen.") from None
                workflow.save_everyday_settings(replace(current, allowance=allowance))
            elif section == "ziel":
                entered = request.form.get("until", "").strip()
                try:
                    until = date.fromisoformat(entered) if entered else None
                except ValueError:
                    raise ValueError("Ungültiges Datum.") from None
                workflow.save_everyday_settings(replace(current, goal=SavingsGoal(
                    euros(request.form.get("target", "")), euros(request.form.get("monthly", "").strip() or "0"),
                    number(request.form.get("rate", "")), number(request.form.get("inflation", "").strip() or "0"),
                    request.form.get("basis", "wealth"), until)))
            elif section == "ziel-entfernen":
                workflow.save_everyday_settings(replace(current, goal=None))
            else:
                abort(400)
        except ValueError as failure:
            problem = str(failure)
        except ApplicationError as failure:
            problem = failure.message
        if section == "pauschbetrag":
            return redirect(url_for("neu_tax_page", ansicht="freistellung", manual_error=problem,
                                    manual_ok=None if problem else "Pauschbetrag gespeichert."), code=303)
        flash(problem or "Gespeichert.", "ueberblick-fehler" if problem else "ueberblick-ok")
        return redirect(url_for("neu_analysis_page", tab="ueberblick", ansicht="ziel"), code=303)

    return overview
