"""Seite „Haushaltsbuch“ (V10-397): Monat, Zuordnen, Budget, Fixkosten, Jahre. Nur Anzeige und Eingabe, Werte aus dem Kern."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace
from datetime import date

from flask import abort, flash, redirect, render_template, request, url_for

from portman_v10.application import household as core
from portman_v10.application.card_settlement import card_numbers
from portman_v10.application.contracts import ApplicationError, AssignCashFlowCategory, CashFlowCategoryInput, CashFlowCategoryRuleInput, CashFlowClassificationInput
from portman_v10.domain.rational import RationalAmount
from portman_v10.web import neu as neu_view
from portman_v10.web.everyday import MONTHS

VIEWS = (("monat", "Monat"), ("zuordnen", "Zuordnen"), ("kategorien", "Kategorien"), ("budget", "Budget"), ("fixkosten", "Fixkosten"), ("jahre", "Jahre"), ("einstellungen", "Konten"))
KIND_LABELS = {"expense": "Ausgabe", "income": "Einnahme", "neutral": "Zählt nicht mit"}
STATE_LABELS = {"ok": "im Rahmen", "knapp": "knapp", "ueber": "überschritten", "": "ohne Budget"}
OPEN_LIMIT, ENTRY_LIMIT, TRANSFER_LIMIT = 60, 300, 30


def month_bars(trend, cell, link) -> dict:
    """Balkengeometrie für zwölf Monate: Einnahmen und Ausgaben nebeneinander, gemeinsame Nulllinie."""
    width, height, top, bottom = 900, 220, 12, 190
    peak = max([value for _day, totals in trend for value in (totals.income, totals.expense)] + [core.ZERO])
    step = width / len(trend)
    bars = []
    for index, (day, totals) in enumerate(trend):
        sizes = [float(max(value, core.ZERO) / peak) * (bottom - top) if peak > 0 else 0 for value in (totals.income, totals.expense)]
        left = index * step + step / 2 - 26
        bars.append({"label": f"{MONTHS[day.month - 1][:3]} {day:%y}", "x": f"{index * step + step / 2:.1f}", "link": link(day),
                     "hit_x": f"{index * step:.1f}", "hit_w": f"{step:.1f}",
                     "title": f"{MONTHS[day.month - 1]} {day.year}: Einnahmen {cell(totals.income)['text']}, Ausgaben {cell(totals.expense)['text']}, "
                              f"Überschuss {cell(totals.surplus)['text']}",
                     "rects": [{"x": f"{left + position * 27:.1f}", "y": f"{bottom - size:.1f}", "h": f"{size:.1f}", "tone": tone}
                               for position, (size, tone) in enumerate(zip(sizes, ("cap-in", "cap-out")))]})
    return {"width": width, "height": height, "bottom": bottom, "bars": bars, "peak": cell(peak)["text"]}


def register_household(app, workflow, *, all_pages, euro, number, chrome) -> None:
    def cell(value, signed=False) -> dict:
        if value is None:
            return {"text": "–", "tone": ""}
        tone = "" if not signed or value == 0 else "tone-positive" if value > 0 else "tone-negative"
        return {"text": euro(RationalAmount.from_decimal(format(value, "f")), signed)["text"] + "\u00a0€", "tone": tone}

    def rounded(value):
        """Mittelwerte aus Divisionen auf Cent, damit der exakte Betragstyp sie annimmt."""
        return None if value is None else value.quantize(core.Decimal("0.01"))

    def percent(value, digits=0) -> str:
        return "–" if value is None else neu_view.de_number(f"{value:.{digits}f}", min_decimals=digits) + "\u00a0%"

    def amount(text: str):
        value = text.strip().replace(" ", "").removesuffix("€")
        return number(value.replace(".", "") if re.fullmatch(r"\d{1,3}(\.\d{3})+", value) else value)

    def selected_month(today: date) -> date:
        try:
            year, month = (int(part) for part in request.args.get("monat", f"{today:%Y-%m}").split("-"))
            return date(year, month, 1)
        except ValueError:
            abort(400, description="Monat ungültig")

    def month_nav(start: date, today: date, view: str) -> dict:
        def link(count):
            return url_for("household_page", ansicht=view, monat=f"{core.add_months(start, count):%Y-%m}")
        return {"title": f"{MONTHS[start.month - 1]} {start.year}", "previous": link(-1), "running": start == core.month_start(today),
                "next": link(1) if core.add_months(start, 1) <= today else None}

    def options(book) -> list:
        return [{"id": key, "name": name} for key, name in sorted(book.categories.items(), key=lambda item: item[1].casefold())]

    def view_month(book, today: date) -> dict:
        start = selected_month(today)
        view, chosen = core.month_view(book, start), request.args.get("kategorie", "")

        def link(day):
            return url_for("household_page", monat=f"{day:%Y-%m}")
        rows = [{"key": row.key, "name": row.name, "kind": row.kind, "amount": cell(row.amount), "count": row.count, "share": percent(row.share),
                 "bar": f"{min(max(row.share, core.ZERO), core.Decimal(100)):.1f}" if row.share is not None else None, "average": cell(rounded(row.average)),
                 "url": url_for("household_page", monat=f"{start:%Y-%m}", kategorie=row.key) + "#hb-entries", "is_open": row.key == core.OPEN}
                for row in view.rows if row.count or row.amount]
        entries = sorted((entry for entry in book.entries if entry.category == chosen and core.month_start(entry.day) == start),
                         key=lambda entry: (entry.day, entry.event_id), reverse=True) if chosen else []
        return {"nav": month_nav(start, today, "monat"), "month": f"{start:%Y-%m}", "income": cell(view.totals.income), "expense": cell(view.totals.expense),
                "surplus": cell(view.totals.surplus, True), "rate": percent(view.totals.rate),
                "sections": [{"title": title, "kind": kind, "rows": [row for row in rows if row["kind"] == kind]}
                             for kind, title in (("expense", "Ausgaben"), ("income", "Einnahmen"), ("neutral", "Zählt nicht mit"))],
                "chart": month_bars(view.trend, cell, link), "chosen": book.name(chosen) if entries else None, "category": chosen, "options": options(book),
                "more": max(len(entries) - ENTRY_LIMIT, 0),
                "entries": [{"id": entry.event_id, "day": f"{entry.day:%d.%m.%Y}", "payee": entry.payee, "text": " ".join(entry.text.split())[:140],
                             "amount": cell(entry.amount, True), "url": url_for("transaction_detail", event_id=entry.event_id)} for entry in entries[:ENTRY_LIMIT]],
                "settle": card_proposals(),
                "cards": [{"name": card.name, "payments": card.payments - card.covered, "last": f"{card.last_payment:%d.%m.%Y}", "entries": card.entries,
                           "selected": card.selected} for card in book.cards if card.payments > card.covered]}

    def card_proposals() -> list:
        """Kartenkonten mit Zahlungen, die sich ausgleichen lassen (V10-413)."""
        plans = [workflow.get_card_settlement(item.account_id) for item in all_pages(workflow.list_accounts)
                 if item.active and item.subtype == "credit_card" and card_numbers(item)]
        return [{"name": plan.account_name, "count": len(plan.proposals), "url": url_for("neu_card_settlement_page", account_id=plan.account_id)}
                for plan in plans if plan.proposals]

    def transfer_pairs(book) -> list:
        """Paare gleicher Höhe auf verschiedenen eigenen Konten, noch nicht als Umbuchung bestätigt."""
        relevant = {entry.event_id for entry in book.entries if entry.day >= book.settings.start and entry.category != core.TRANSFER}
        names = {item.account_id: item.name for item in all_pages(workflow.list_accounts)}
        return [{"out_id": item.outflow.event_id, "in_id": item.inflow.event_id, "day": f"{item.outflow.effective_date:%d.%m.%Y}",
                 "from": names.get(item.outflow.account_id, "Konto"), "to": names.get(item.inflow.account_id, "Konto"),
                 "amount": cell(core.Decimal(item.inflow.amount.text)), "ambiguous": item.ambiguous}
                for item in workflow.list_transfer_suggestions(3, 5000).items if item.outflow.event_id in relevant or item.inflow.event_id in relevant]

    def view_assign(book, today: date) -> dict:
        groups, pairs = core.open_groups(book), transfer_pairs(book)
        ids = {name.casefold(): key for key, name in book.categories.items()}
        return {"groups": [{"payee": group.payee, "pattern": group.pattern, "count": group.count, "total": cell(group.total, True), "moved": cell(group.moved) if group.moved != abs(group.total) else None, "last": f"{group.last:%d.%m.%Y}",
                            "sample": group.sample, "suggestion": group.suggestion, "category": ids.get((group.suggestion or "").casefold()),
                            "url": url_for("transaction_detail", event_id=group.event_id)} for group in groups[:OPEN_LIMIT]],
                "group_count": len(groups), "entry_count": sum(group.count for group in groups), "more": max(len(groups) - OPEN_LIMIT, 0),
                "suggested": sum(group.count for group in groups if group.suggestion and group.pattern), "start": f"{book.settings.start:%d.%m.%Y}",
                "options": options(book), "pairs": pairs[:TRANSFER_LIMIT], "pair_count": len(pairs), "revision": book.data_revision}

    def view_categories(book, today: date) -> dict:
        """Kategorien mit Art und Regeln an einer Stelle (V10-430)."""
        counts, active, removed = Counter(entry.category for entry in book.entries), {}, []
        for rule in all_pages(workflow.list_cash_flow_category_rules):
            row = {"id": rule.rule_id, "revision": rule.revision, "text": rule.search_pattern or rule.counterparty, "exact": not rule.search_pattern,
                   "category": book.categories.get(rule.category_id, "")}
            if rule.enabled:
                active.setdefault(rule.category_id, []).append(row)
            else:
                removed.append(row)
        rows = [{"id": item.category_id, "name": item.name, "revision": item.revision, "kind": book.kind(item.category_id),
                 "kind_label": KIND_LABELS[book.kind(item.category_id)], "count": counts[item.category_id], "rules": active.get(item.category_id, ()),
                 "url": url_for("transactions_page", category=item.category_id)} for item in all_pages(workflow.list_cash_flow_categories)]
        return {"rows": sorted(rows, key=lambda row: row["name"].casefold()), "removed": removed, "kinds": tuple(KIND_LABELS.items()),
                "options": options(book), "open": request.args.get("offen", "")}

    def view_budget(book, today: date) -> dict:
        start = selected_month(today)
        rows = core.budget_rows(book, core.month_view(book, start))
        planned = [row for row in rows if row.budget is not None]
        total, spent = sum((row.budget for row in planned), core.ZERO), sum((row.spent for row in planned), core.ZERO)
        return {"nav": month_nav(start, today, "budget"), "total": cell(total), "spent": cell(spent), "left": cell(total - spent, True), "planned": len(planned),
                "over": sum(row.state == "ueber" for row in planned),
                "rows": [{"key": row.key, "name": row.name, "spent": cell(row.spent), "average": cell(rounded(row.average)), "used": percent(row.used),
                          "bar": f"{min(max(row.used, core.ZERO), core.Decimal(100)):.1f}" if row.used is not None else None, "left": cell(row.left, True),
                          "state": row.state, "label": STATE_LABELS[row.state], "editable": row.key in book.categories,
                          "budget": neu_view.de_number(format(row.budget, "f")) if row.budget is not None else ""} for row in rows]}

    def view_fixed(book, today: date) -> dict:
        items = core.fixed_costs(book, today)
        monthly = sum((item.monthly for item in items), core.ZERO)
        return {"monthly": cell(rounded(monthly)), "yearly": cell(rounded(monthly * 12)), "count": len(items),
                "rows": [{"payee": item.payee, "category": book.name(item.category), "rhythm": item.rhythm, "amount": cell(item.amount), "previous": cell(item.previous),
                          "changed": item.previous is not None, "last": f"{item.last:%d.%m.%Y}", "expected": f"{item.expected:%d.%m.%Y}", "late": item.late,
                          "monthly": cell(rounded(item.monthly))} for item in items]}

    def view_years(book, today: date) -> dict:
        view, average = core.year_view(book), core.average_surplus(book, today)
        goal = workflow.get_everyday_settings().goal
        rows = [{"name": name, "kind": kind, "cells": [cell(amounts.get(year, core.ZERO))["text"] for year in view.years]} for _key, name, kind, amounts in view.rows]
        return {"years": view.years, "current": today.year, "totals": [
            {"label": "Einnahmen", "cells": [cell(view.totals[year].income) for year in view.years]},
            {"label": "Ausgaben", "cells": [cell(view.totals[year].expense) for year in view.years]},
            {"label": "Überschuss", "cells": [cell(view.totals[year].surplus, True) for year in view.years]},
            {"label": "Sparquote", "cells": [{"text": percent(view.totals[year].rate, 1), "tone": ""} for year in view.years]},
            {"label": "Ausgaben ohne Kategorie", "cells": [{"text": percent(view.open_share[year]), "tone": ""} for year in view.years]}],
            "sections": [{"title": title, "rows": [row for row in rows if row["kind"] == kind]}
                         for kind, title in (("expense", "Ausgaben"), ("income", "Einnahmen"), ("neutral", "Zählt nicht mit"))],
            "average": cell(rounded(average[0]), True) if average else None, "months": average[1] if average else 0,
            "goal": cell(goal.monthly) if goal else None, "reached": bool(goal and average and average[0] >= goal.monthly)}

    def view_settings(book, today: date) -> dict:
        accounts = [item for item in all_pages(workflow.list_accounts) if item.kind == "cash" and (item.active or item.account_id in book.accounts)]
        return {"accounts": [{"id": item.account_id, "name": item.name, "bank": item.institution or "", "checked": item.account_id in book.accounts}
                             for item in sorted(accounts, key=lambda item: ((item.institution or "").casefold(), item.name.casefold()))],
                "start": book.settings.start.isoformat()}

    @app.get("/neu/haushalt")
    def former_household_page():
        """Adresse bis V10-425; alte Lesezeichen führen in die bisherige Oberfläche."""
        return redirect(url_for("household_page", **{key: request.args[key] for key in ("ansicht", "monat", "kategorie") if key in request.args}))

    @app.get("/haushalt")
    def household_page():
        today, view, data, error, book = date.today(), request.args.get("ansicht", "monat"), None, None, None
        if view not in dict(VIEWS):
            view = "monat"
        try:
            book = workflow.get_household_book()
            data = {"monat": view_month, "zuordnen": view_assign, "kategorien": view_categories, "budget": view_budget, "fixkosten": view_fixed, "jahre": view_years,
                    "einstellungen": view_settings}[view](book, today)
        except ApplicationError as failure:
            error = failure.message
        return render_template("neu/haushalt.html", active="household_page", view=view, views=VIEWS, data=data, error=error,
                               setup=book is not None and book.settings.accounts is None, has_categories=bool(book and len(book.categories) > 2),
                               empty=book is not None and not book.entries, foreign=book.foreign if book else 0,
                               data_revision=book.data_revision if book else None, **chrome())

    @app.get("/neu/haushalt/kachel")
    def neu_household_tile():
        """Dashboard-Kachel, nach dem Seitenaufbau nachgeladen; ohne eingerichtetes Haushaltsbuch leer."""
        try:
            if workflow.get_household_settings().accounts is None:
                return ""
            today, book = date.today(), workflow.get_household_book()
        except ApplicationError:
            return ""
        view = core.month_view(book, core.month_start(today))
        budgets = [row for row in core.budget_rows(book, view) if row.budget is not None]
        top = [row for row in view.rows if row.kind == "expense" and row.amount > 0][:5]
        return render_template("neu/_haushalt_kachel.html", title=f"{MONTHS[today.month - 1]} {today.year}", income=cell(view.totals.income),
                               expense=cell(view.totals.expense), surplus=cell(view.totals.surplus, True), rate=percent(view.totals.rate),
                               planned=len(budgets), over=[row.name for row in budgets if row.state == "ueber"], close=[row.name for row in budgets if row.state == "knapp"],
                               top=[{"name": row.name, "amount": cell(row.amount), "url": url_for("household_page", kategorie=row.key) + "#hb-entries"} for row in top])

    def revision_of(form) -> int:
        try:
            return int(form.get("revision", ""))
        except ValueError:
            raise ValueError("Der Datenstand fehlt.") from None

    def save(section: str) -> str:
        """Führt eine Eingabe aus und liefert die Erfolgsmeldung; Fehler als ValueError oder ApplicationError."""
        form, settings = request.form, workflow.get_household_settings()
        if section == "konten":
            known = {item.account_id for item in all_pages(workflow.list_accounts) if item.kind == "cash"}
            try:
                start = date.fromisoformat(form.get("start", ""))
            except ValueError:
                raise ValueError("Ungültiges Datum.") from None
            workflow.save_household_settings(replace(settings, accounts=tuple(value for value in form.getlist("konto") if value in known), start=start))
            return "Kontenauswahl gespeichert."
        if section == "kategorien-anlegen":
            return f"{workflow.add_household_categories()} Kategorien angelegt."
        if section == "kategorie-neu":
            saved = workflow.save_cash_flow_category(CashFlowCategoryInput(form.get("name", "").strip(), None))
            workflow.save_household_settings(replace(settings, kinds={**settings.kinds, saved.category_id: form.get("kind", "expense")}))
            return f"Kategorie „{saved.name}“ angelegt."
        if section == "kategorie":
            category_id, name = form.get("category", ""), form.get("name", "").strip()
            current = next((item for item in all_pages(workflow.list_cash_flow_categories) if item.category_id == category_id), None)
            if current is None:
                raise ValueError("Diese Kategorie gibt es nicht mehr.")
            if name != current.name:
                workflow.save_cash_flow_category(CashFlowCategoryInput(name, revision_of(form), category_id))
            workflow.save_household_settings(replace(settings, kinds={**settings.kinds, category_id: form.get("kind", "expense")}))
            return f"Kategorie „{name}“ gespeichert."
        if section in ("regel-aus", "regel-an"):
            rule = next((item for item in all_pages(workflow.list_cash_flow_category_rules) if item.rule_id == form.get("rule")), None)
            if rule is None:
                raise ValueError("Diese Regel gibt es nicht mehr.")
            workflow.save_cash_flow_category_rule(CashFlowCategoryRuleInput(
                rule.counterparty, rule.category_id, revision_of(form), rule.rule_id, section == "regel-an", rule.search_pattern))
            return f"Regel „{rule.search_pattern or rule.counterparty}“ {'gilt wieder' if section == 'regel-an' else 'entfernt'}."
        if section == "budget":
            budgets = dict(settings.budgets)
            for key, value in form.items():
                if key.startswith("budget_"):
                    budgets.pop(key.removeprefix("budget_"), None)
                    if value.strip():
                        budgets[key.removeprefix("budget_")] = amount(value)
            workflow.save_household_settings(replace(settings, budgets=budgets))
            return "Budgets gespeichert."
        if section == "regel":
            if not form.get("category"):
                raise ValueError("Bitte eine Kategorie auswählen.")
            workflow.save_household_rules(((form.get("pattern", ""), form["category"]),))
            return f"Regel „{form.get('pattern', '').strip()}“ gespeichert."
        if section == "vorschlaege":
            workflow.add_household_categories()
            book = workflow.get_household_book()
            ids = {name.casefold(): key for key, name in book.categories.items()}
            rules = tuple((group.pattern, ids[group.suggestion.casefold()]) for group in core.open_groups(book) if group.suggestion and group.pattern)
            return f"{workflow.save_household_rules(rules)} Regeln gespeichert."
        if section in ("umbuchung", "buchung"):
            revision = revision_of(form)
            if section == "umbuchung":
                workflow.classify_cash_flow(CashFlowClassificationInput(form.get("out", ""), "internal_transfer", revision, form.get("in", "")))
                return "Als Umbuchung bestätigt."
            workflow.assign_cash_flow_category(AssignCashFlowCategory(form.get("event", ""), form.get("category") or None, revision))
            return "Buchung zugeordnet."
        abort(400)

    @app.post("/haushalt/speichern")
    def household_save():
        section, problem, message = request.form.get("section", ""), None, None
        try:
            message = save(section)
        except ValueError as failure:
            problem = str(failure)
        except ApplicationError as failure:
            problem = failure.message
        flash(problem or message, "haushalt-fehler" if problem else "haushalt-ok")
        view = {"budget": "budget", "regel": "zuordnen", "vorschlaege": "zuordnen", "umbuchung": "zuordnen", "buchung": "monat", "konten": "einstellungen"}.get(section, "kategorien")
        if section in ("kategorien-anlegen", "regel") and request.form.get("ansicht") in ("zuordnen", "kategorien"):
            view = request.form["ansicht"]
        arguments = {key: value for key in ("monat", "kategorie") if (value := request.form.get(key))}
        if view == "kategorien" and (opened := request.form.get("category")):
            return redirect(url_for("household_page", ansicht=view, offen=opened, _anchor=f"hb-cat-{opened}"), code=303)
        return redirect(url_for("household_page", ansicht=view, **arguments), code=303)
