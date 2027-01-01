"""V10-500: Vorschau und Bestätigung der Startsaldo-Korrektur. Nur Darstellung; gerechnet wird im Kern."""
from __future__ import annotations

from flask import flash, redirect, render_template, request, url_for

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.web.neu import de_number


def _money(text, currency: str) -> str:
    return "unbekannt" if text is None else f"{de_number(text, min_decimals=2)} {'€' if currency == 'EUR' else currency}"


def register_opening_history(app, workflow, *, chrome, all_accounts) -> None:
    def page(selected, error=None, status=200):
        try:
            plan = workflow.preview_opening_correction(selected)
        except ApplicationError as failure:
            plan, error, status = None, error or failure.message, 409 if status == 200 else status
        names = {account.account_id: account.name for account in all_accounts()} if plan else {}
        view = plan and {
            "revision": plan.data_revision,
            "accounts": [{"name": names.get(item.account_id, "Konto"), "old_day": item.old_opening, "new_day": item.new_opening,
                          "before": _money(item.balance_before, item.currency), "after": _money(item.balance_after, item.currency),
                          "changed": item.balance_before != item.balance_after, "unbalanced": item.unbalanced} for item in plan.accounts],
            "closings": [{"name": names.get(item.account_id, "Konto"), "day": item.day, "amount": _money(item.amount, item.currency),
                          "new_amount": _money(item.new_amount, item.currency) if item.new_amount else None, "credit_kept": item.credit_kept}
                         for item in plan.closings],
            "late_start": any(item.old_opening != item.new_opening for item in plan.accounts),
            "unbalanced": any(item.unbalanced for item in plan.accounts),
            "manual": [{"id": item.entry_id, "name": names.get(item.account_id, "Konto"), "day": item.day, "text": item.text,
                        "amount": _money(item.amount, item.currency), "selected": item.selected} for item in plan.manual_bookings],
            "gaps": [names.get(item.account_id, "Konto") for item in plan.remaining_gaps]}
        return render_template("neu/startsaldo.html", active="neu_import_page", plan=view, error=error, **chrome()), status

    @app.get("/neu/import/startsaldo")
    def neu_opening_correction_page():
        return page(tuple(request.args.getlist("buchung")))

    @app.post("/neu/import/startsaldo")
    def neu_opening_correction_apply():
        selected = tuple(request.form.getlist("buchung"))
        if request.form.get("bestaetigt") != "ja":
            return page(selected, "Bitte die neuen Kontostände prüfen und bestätigen.", 400)
        try:
            workflow.apply_opening_correction(selected, int(request.form.get("expected_data_revision", "")))
        except ValueError:
            return page(selected, "Datenstand fehlt; bitte neu prüfen.", 400)
        except ApplicationError as failure:
            return page(selected, failure.message, 409 if failure.code == ErrorCode.STALE_REVISION else 400)
        flash("Die Startsalden sind berichtigt.", "import-ok")
        return redirect(url_for("neu_import_page"), code=303)
