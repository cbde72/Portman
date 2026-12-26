"""Seite „Kreditkarte ausgleichen“ (V10-413). Nur Anzeige und Eingabe; Zuordnung und Beträge kommen aus dem Kern."""

from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, url_for

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.domain.rational import RationalAmount


def register_card_settlement(app, workflow, *, euro, chrome) -> None:
    def money(value, currency, signed=False) -> dict:
        if value is None:
            return {"text": "unbekannt", "tone": ""}
        tone = "" if not signed or value == 0 else "tone-positive" if value > 0 else "tone-negative"
        return {"text": euro(RationalAmount.from_decimal(format(value, "f")), signed)["text"] + "\u00a0" + ("€" if currency == "EUR" else currency), "tone": tone}

    def load(account_id: str):
        try:
            return workflow.get_card_settlement(account_id)
        except ApplicationError as failure:
            abort(404 if failure.code == ErrorCode.NOT_FOUND else 409, description=failure.message)

    @app.get("/neu/kreditkarte/<account_id>")
    def neu_card_settlement_page(account_id: str):
        plan = load(account_id)

        def row(item) -> dict:
            target = f"Abrechnung bis {item.day:%d.%m.%Y}" if item.kind == "book" else f"Gutschrift vom {item.day:%d.%m.%Y}"
            return {"id": item.payment.event_id, "day": f"{item.payment.day:%d.%m.%Y}", "account": item.payment.account_name, "target": target,
                    "amount": money(item.payment.amount, plan.currency), "book": item.kind == "book",
                    "url": url_for("transaction_detail", event_id=item.payment.event_id)}
        try:
            household = workflow.get_household_settings().accounts
        except ApplicationError:
            household = None
        return render_template(
            "neu/kreditkarte.html", active="neu_household_page", plan=plan, proposals=[row(item) for item in plan.proposals],
            settled=[row(item) for item in reversed(plan.settled)],
            unmatched=[{"day": f"{item.day:%d.%m.%Y}", "account": item.account_name, "amount": money(item.amount, plan.currency),
                        "url": url_for("transaction_detail", event_id=item.event_id)} for item in plan.unmatched],
            statements=[{"day": f"{item.day:%d.%m.%Y}", "amount": money(item.balance, plan.currency, True)} for item in plan.open_statements],
            balance=money(plan.balance, plan.currency, True), after=money(plan.balance_after, plan.currency, True),
            outside_household=household is not None and account_id not in household, **chrome())

    def answer(account_id: str, action):
        try:
            message, kind = action(int(request.form.get("revision", ""))), "karte-ok"
        except ValueError:
            message, kind = "Der Datenstand fehlt. Bitte die Seite neu laden.", "karte-fehler"
        except ApplicationError as failure:
            message, kind = failure.message, "karte-fehler"
        flash(message, kind)
        return redirect(url_for("neu_card_settlement_page", account_id=account_id), code=303)

    @app.post("/neu/kreditkarte/<account_id>")
    def neu_card_settlement_save(account_id: str):
        def settle(revision: int) -> str:
            count = workflow.settle_card(account_id, tuple(request.form.getlist("zahlung")), revision)
            return "1 Zahlung ausgeglichen." if count == 1 else f"{count} Zahlungen ausgeglichen."
        return answer(account_id, settle)

    @app.post("/neu/kreditkarte/<account_id>/zuruecknehmen")
    def neu_card_settlement_undo(account_id: str):
        def undo(revision: int) -> str:
            workflow.unsettle_card(account_id, request.form.get("zahlung", ""), revision)
            return "Zuordnung zurückgenommen."
        return answer(account_id, undo)
