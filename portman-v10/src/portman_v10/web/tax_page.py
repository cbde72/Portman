"""Zentrale Seite „Steuern“ der neuen Oberfläche (V10-427). Nur Anzeige und Eingabe; alle Beträge rechnet der Kern.

Die Seite ersetzt die bisherige Steuerseite (/tax), den früheren Analyse-Reiter mit allen Tabellen und den Reiter
„Freistellung“ im Überblick. Alte Adressen leiten hierher um.
"""

from __future__ import annotations

from datetime import date

from flask import abort, redirect, render_template, request, url_for

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.domain.rational import RationalAmount
from portman_v10.web.everyday import amount_cell
from portman_v10.web.tax import parse_year, summary_view

VIEWS = (("uebersicht", "Übersicht"), ("freistellung", "Freistellung"), ("toepfe", "Verlusttöpfe"), ("vorab", "Vorabpauschale"),
         ("belege", "Belege & Abgleich"), ("einstellungen", "Einstellungen"))
ZERO = RationalAmount(0)


def register_tax_page(app, workflow, *, available, all_pages, all_accounts, analysis_view, year_view, recalculation_view, euro,
                      percent_text, chrome):
    """Registriert die Seite und liefert ``render`` für die Formular-Routen (Fehlermeldung mit eingegebenen Werten)."""

    def cell(value, signed=False) -> dict:
        return amount_cell(euro, value, signed)

    def exemption_view(today: date) -> dict:
        plan = workflow.get_exemption_plan(today)
        rows = [{"label": row.need.label, "order": cell(row.need.order), "withheld": cell(row.need.withheld), "need": cell(row.need.need),
                 "need_partial": row.need.need_incomplete, "suggested": cell(RationalAmount(row.suggested)),
                 "change": cell(RationalAmount(row.suggested) - (row.need.order or ZERO), True)} for row in plan.rows]
        return {"year": plan.year, "allowance": plan.allowance, "ordered": cell(plan.ordered), "unknown": plan.orders_unknown,
                "exceeded": plan.exceeded, "misplaced": plan.misplaced, "rows": rows, "spare": cell(RationalAmount(plan.spare)),
                "saving": cell(plan.saving) if ZERO < plan.saving else None}

    def base_rates() -> tuple:
        return tuple({"tax_year": rate.tax_year, "percent": percent_text(rate.rate),
                      "percent_input": percent_text(rate.rate).removesuffix(" %"), "source": rate.source,
                      "published_on": rate.published_on.isoformat() if rate.published_on else None, "revision": rate.revision}
                     for rate in sorted(workflow.list_base_rates(), key=lambda item: item.tax_year, reverse=True))

    def unassigned_accounts(year: int, subjects) -> tuple[str, ...]:
        names = {account.account_id: account.name for account in all_accounts()}
        assigned = {account_id for subject in subjects for account_id in subject.account_ids}
        return tuple(sorted({names.get(account_id, account_id) for notice in year_view(year).get("notice_accounts", ())
                             for account_id in notice if account_id not in assigned}))

    def open_points(tax: dict, plan: dict | None, unassigned, year: int, today: date) -> list[dict]:
        """Was du tun kannst, mit dem passenden Reiter; Prüfungen selbst liegen im Kern."""
        def point(text, view, action, anchor="", **values):
            return {"text": text, "action": action, "url": url_for("neu_tax_page", ansicht=view, jahr=year, **values) + anchor}
        points = []
        if tax["deviations"]:
            count = tax["deviations"]
            points.append(point(f"{count} {'offener Hinweis' if count == 1 else 'offene Hinweise'} im Abgleich mit der Bank",
                                "belege", "Abgleich ansehen", "#an-tax-checks-section", subject=tax["subject"]))
        if unassigned:
            points.append(point(f"Steuerwerte {year} ohne Steuerbezug: {', '.join(unassigned)}", "einstellungen", "Zuordnen"))
        missing = [order["label"] for order in tax["orders"] if order["order"] is None]
        if missing and year >= today.year:
            points.append(point(f"Kein Freistellungsauftrag {year} eingetragen: {', '.join(missing)}", "freistellung", "Eintragen"))
        if plan and plan["exceeded"]:
            points.append(point(f"Die Aufträge ergeben {plan['ordered']['text']} und liegen damit über dem Pauschbetrag",
                                "freistellung", "Aufteilung ansehen"))
        if plan and plan["misplaced"]:
            points.append(point("Bei einer Bank wurde Steuer einbehalten, bei einer anderen ist noch Freistellung übrig",
                                "freistellung", "Aufteilung ansehen"))
        if year == today.year and hasattr(workflow, "list_base_rates") and all(rate.tax_year != year for rate in workflow.list_base_rates()):
            points.append(point(f"Basiszins {year} fehlt, die Vorabpauschale bleibt deshalb unbekannt", "vorab", "Eintragen", "#base-rates"))
        return points

    def order_details(tax: dict, year: int, form: dict | None, form_subject: str | None, chosen: str | None) -> dict:
        """Eingabe je Freistellungsauftrag mit Verbrauchsmitteilungen; ein Fehler behält die eingegebenen Werte."""
        result = {}
        for order in tax["orders"]:
            summary, latest = summary_view(workflow.get_tax_summary(order["id"], year)), workflow.get_latest_exemption_order(order["id"], year)
            saved, entered = summary["order"], form if form is not None and form_subject == order["id"] else None
            if saved is None and latest is not None:
                # V10-493: Der eigene Auftrag ist abgelaufen oder beginnt später; er bleibt zum Ändern sichtbar.
                saved = {"input": latest.amount.text.replace(".", ","), "valid_from": latest.valid_from.isoformat(),
                         "valid_to": latest.valid_to.isoformat() if latest.valid_to else None, "carried_from": None}
            values = entered or {
                "amount": saved["input"] if saved else "", "valid_from": saved["valid_from"] if saved else f"{year}-01-01",
                "valid_to": saved["valid_to"] or "" if saved else "", "expected_revision": latest.revision if latest else ""}  # letzte Eingabe, auch wenn sie am Jahresende nicht gilt
            result[order["id"]] = {"values": values, "exists": saved is not None and not saved["carried_from"],
                                   "carried_from": saved["carried_from"] if saved else None, "consumptions": summary["consumptions"],
                                   "open": entered is not None or chosen == order["id"]}
        return result

    def settings_view(subjects, subject_form: dict | None) -> dict:
        accounts = all_accounts()
        names = {account.account_id: account.name for account in accounts}
        entered_id = (subject_form or {}).get("tax_subject_id")
        institutions = sorted({account.institution.strip() for account in accounts
                               if account.institution and account.institution.strip()}, key=str.casefold)
        getter = getattr(workflow, "get_tax_institution_setting", None)
        return {"accounts": [{"id": account.account_id, "name": account.name} for account in sorted(accounts, key=lambda item: item.name.casefold())],
                "institutions": tuple(getter(institution) for institution in institutions) if getter else (),
                "new": {"bank_owner_context": "", "owner_label": "", "account_ids": (), "no_church_tax": False, "open": not subjects,
                        **({**subject_form, "open": True} if subject_form and not entered_id else {})},
                "subjects": [{"id": subject.tax_subject_id, "revision": subject.revision, "title": subject.bank_owner_context,
                              "owner": subject.owner_label, "names": tuple(names.get(item, item) for item in subject.account_ids),
                              "no_church_tax": subject.no_church_tax, "open": entered_id == subject.tax_subject_id,
                              "form": subject_form if entered_id == subject.tax_subject_id else
                              {"bank_owner_context": subject.bank_owner_context, "owner_label": subject.owner_label,
                               "account_ids": subject.account_ids, "no_church_tax": subject.no_church_tax}} for subject in subjects]}

    def render(view=None, *, year=None, subject_id=None, error=None, status=200, order_form=None, subject_form=None, base_rate_form=None):
        today = date.today()
        year = parse_year(str(year) if year is not None else request.args.get("jahr"), today)
        view = view or request.args.get("ansicht")
        view = view if view in dict(VIEWS) else "uebersicht"
        subjects, chosen, tax, data = (), None, None, {}
        try:
            subjects = tuple(all_pages(workflow.list_tax_subjects)) if available() else ()
            requested = subject_id or request.args.get("subject")
            chosen = next((item.tax_subject_id for item in subjects if item.tax_subject_id == requested), None)
            if view == "einstellungen":
                data["settings"] = settings_view(subjects, subject_form)
            else:
                tax = analysis_view(today if year == today.year else date(year, 12, 31), chosen,
                                    pots=view in ("uebersicht", "toepfe"), forecast=view == "vorab")
            if hasattr(workflow, "get_exemption_plan") and (
                    view == "uebersicht" and year == today.year or view == "freistellung" and year in (today.year, today.year + 1)):
                data["plan"] = exemption_view(today)
            if view == "uebersicht":
                data["points"] = open_points(tax, data.get("plan"), unassigned_accounts(year, subjects), year, today)
            elif view == "freistellung":
                data["details"] = order_details(tax, year, order_form, subject_id, chosen)
            elif view == "vorab":
                data["checks"] = recalculation_view(year)
                data["base_rates"] = base_rates() if hasattr(workflow, "list_base_rates") else None
                data["base_rate_form"] = base_rate_form
            elif view == "belege":
                data["statements"] = year_view(year, chosen)
        except ApplicationError as failure:
            error, tax = error or failure.message, None
        return render_template(
            "neu/steuern.html", active="neu_tax_page", view=view, views=VIEWS, year=year, next_year=year + 1 if year <= today.year else None,
            this_year=today.year, subject=chosen, subjects=tuple({"id": item.tax_subject_id, "label": f"{item.bank_owner_context} · {item.owner_label}"}
                                                                 for item in subjects),
            tax=tax, error=error, manual_ok=request.args.get("manual_ok"), manual_error=request.args.get("manual_error"),
            data_revision=tax["data_revision"] if tax else None, **data, **chrome()), status

    @app.get("/neu/steuern")
    def neu_tax_page():
        return render()

    @app.get("/tax")
    def tax_page():
        """Bisherige Steuerseite (bis V10-427); Lesezeichen führen zur zentralen Seite."""
        return redirect(url_for("neu_tax_page", jahr=request.args.get("year")))

    @app.get("/tax/<tax_subject_id>")
    def tax_subject_page(tax_subject_id: str):
        try:
            workflow.get_tax_subject(tax_subject_id)
        except ApplicationError as failure:
            if failure.code == ErrorCode.NOT_FOUND:
                abort(404, description=failure.message)
            raise
        return redirect(url_for("neu_tax_page", ansicht="freistellung", jahr=request.args.get("year"), subject=tax_subject_id))

    return render
