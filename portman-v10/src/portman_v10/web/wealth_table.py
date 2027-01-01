"""V10-502: Monatstabelle beim Sparziel. Nur Beschriftung und Eingabe; gerechnet wird in ``application/wealth_table.py``."""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from flask import abort, flash, redirect, request, url_for

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.wealth_table import MonthEntry, parse_table
from portman_v10.web.neu import de_number

MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")


def _euro(value: Decimal | None, signed=False) -> dict:
    if value is None:
        return {"text": "–", "tone": ""}
    whole = value.quantize(Decimal(1), ROUND_HALF_UP)
    return {"text": de_number(format(whole, "f"), signed=signed) + "\u00a0€",
            "tone": "" if not signed or not whole else "tone-positive" if whole > 0 else "tone-negative"}


def _percent(value: Decimal | None) -> dict:
    if value is None:
        return {"text": "–", "tone": ""}
    points = (value * 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return {"text": de_number(format(points, "f"), min_decimals=2, signed=True) + "\u00a0%",
            "tone": "" if not points else "tone-positive" if points > 0 else "tone-negative"}


def _change(item) -> dict:
    return {"amount": _euro(item.amount, True), "ratio": _percent(item.ratio)}


def table_view(table, today: date) -> dict:
    rows = [{"label": f"{MONTHS[row.month[1] - 1]} {row.month[0]}", "january": row.month[1] == 1, "house": _euro(row.house), "total": _euro(row.total),
             "growth": _percent(row.year_growth) if row.year_growth is not None else None,
             "parts": [(_euro(value), _change(change)) for value, change in (
                 (row.cash, row.cash_change), (row.securities, row.securities_change), (row.both, row.both_change))],
             "computed": row.computed, "partial": row.computed and not row.complete, "carried": row.carried,
             "running": row.month == (today.year, today.month)} for row in reversed(table.rows)]
    return {"rows": rows, "means": [_change(item) for item in table.means], "gains": [_euro(value, True) for value in table.gains],
            "month": f"{today:%Y-%m}", "entered": any(not row.computed for row in table.rows)}


def register_wealth_table(app, workflow, *, euros) -> None:
    def month_entry() -> tuple[tuple[int, int], MonthEntry]:
        try:
            year, month = (int(part) for part in request.form.get("month", "").split("-"))
            date(year, month, 1)
        except ValueError:
            raise ValueError("Bitte einen gültigen Monat wählen.") from None
        if (year, month) > (date.today().year, date.today().month):
            raise ValueError("Der Monat liegt in der Zukunft.")
        return (year, month), MonthEntry(**{name: euros(text) for name in ("house", "total", "cash", "securities", "other")
                                            if (text := request.form.get(name, "").strip())})

    @app.post("/neu/sparziel/monatswerte")
    def neu_wealth_table_save():
        action, problem, done = request.form.get("aktion"), None, ""
        try:
            if action == "einfuegen":
                found = parse_table(request.form.get("tabelle", ""))
                workflow.save_wealth_entries(found.entries)
                done = " ".join((f"{len(found.entries)} Monate übernommen.", *found.notes))
            elif action == "monat":
                month, entry = month_entry()
                workflow.save_wealth_entries({month: entry})
                done = f"{MONTHS[month[1] - 1]} {month[0]}: " + ("Eintrag entfernt." if entry == MonthEntry() else "gespeichert.")
            elif action == "leeren":
                if request.form.get("bestaetigt") != "ja":
                    raise ValueError("Bitte das Löschen bestätigen.")
                workflow.save_wealth_entries({}, replace=True)
                done = "Alle eingetragenen Monatswerte sind gelöscht."
            else:
                abort(400)
        except ValueError as failure:
            problem = str(failure)
        except ApplicationError as failure:
            problem = failure.message
        flash(problem or done, "ueberblick-fehler" if problem else "ueberblick-ok")
        return redirect(url_for("neu_analysis_page", tab="ueberblick", ansicht="ziel") + "#ev-monate", code=303)
