"""Seite „Import“ (V10-389): ein Feld für PDF, CSV und Ordner, Liste „Zu klären“ und Verlauf.

Nur Ablauf und Anzeige. Ob etwas eindeutig ist, welche Entscheidungen erlaubt sind und ob gebucht werden darf, entscheidet
der Kern; hier gelten dieselben Bedingungen wie für den Knopf „Übernehmen“ in der Importvorschau.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from flask import abort, current_app, flash, jsonify, redirect, render_template, request, url_for

from portman_v10.application.contracts import ApplicationError, CommitImport, ConflictDecision, DocumentUpload, ErrorCode, ImportStart
from portman_v10.web.neu import de_number
from portman_v10.web.statement_gaps import gap_views
from portman_v10.web.transactions import KIND_LABELS, short_description

VIEWS = (("neu", "Importieren"), ("klaeren", "Zu klären"), ("verlauf", "Verlauf"))
OUTCOMES = {"gebucht": "Gebucht", "vorhanden": "Schon vorhanden", "klaeren": "Zu klären", "fehler": "Nicht lesbar"}
ACTIONS = {"buchen", "einzeln", "zuordnen", "ignorieren"}
KINDS = {**KIND_LABELS, "DEPOT_REPORT_SNAPSHOT": "Depotbestand", "INTEREST": "Zinsen"}
HISTORY_STATUS = {"committed": "Übernommen", "rolled_back": "Zurückgenommen"}
HISTORY_PAGE = 50


def _count(value: int, one: str, many: str) -> str:
    return f"{value} {one if value == 1 else many}"


def register_easy_import(app, workflow, *, rules, read_upload, chrome, all_accounts) -> None:
    def open_gaps() -> tuple[dict, ...]:
        return gap_views(workflow.list_statement_gaps, all_accounts)

    def data_revision() -> int:
        return workflow.list_imports(None, 1).data_revision

    def reason_of(item, state) -> str:
        """Warum der Vorgang eine Entscheidung braucht; Text des Kerns, ohne Vorgangsnummern."""
        if any(movement.account_id is None for movement in item.movements) or (
                item.report_snapshot is not None and item.report_snapshot.depot_account_id is None):
            depot = item.report_snapshot is not None or any(value.movement_type == "quantity" and value.account_id is None for value in item.movements)
            return "Depot nicht zugeordnet" if depot else "Konto nicht zugeordnet"
        text = next((value.message for value in item.conflicts), None) or (state.blocker_message if state else None) \
            or next(iter(item.missing_fields), None) or "Entscheidung nötig"
        text = re.sub(r"\s*\(?\b(?:event-)?[0-9a-f]{8,64}\b\)?", "", text).strip()
        return text[:1].upper() + text[1:]

    def open_entries(preview) -> dict[str, dict]:
        """Vorgänge, die die Übernahme noch aufhalten: Kandidaten-ID → Anzeige, erlaubte Aktionen und Prüfsumme."""
        review = {state.candidate_id: state for state in workflow.get_import_review_state(preview.import_id, include_stale=True).items}
        auto = rules.auto_actions(workflow, preview, review)
        decisions = {}
        for value in preview.decisions:
            decisions.setdefault(value.candidate_id, value.decision.decision)
        links = {item.candidate_id: target for item, target in rules.bulk_links(preview, review)}
        entries = {}
        for item in preview.items:
            state, decision = review.get(item.candidate_id), decisions.get(item.candidate_id)
            if item.review_status in rules.no_decision or (decision is not None or item.candidate_id in auto) and rules.resolved(
                    item, decision, auto.get(item.candidate_id), state):
                continue
            allowed = state.allowed_actions if state else ("ignore",)
            book = next((value for value in ("accept", "accept_unmatched") if value in allowed), None)
            actions = {"ignorieren"} if "ignore" in allowed else set()
            if book:
                actions.add("buchen" if state.bulk_acceptable or state.bulk_unmatched else "einzeln")
            if item.candidate_id in links:
                actions.add("zuordnen")
            snapshot = item.report_snapshot
            day = snapshot.as_of if snapshot else next((value.date for value in item.movements if value.date), None) \
                or next((value.value for value in item.dates if value.value), None)
            amounts = [f"{de_number(value.amount.text, min_decimals=2 if value.currency else 0)} {value.currency or 'Stück'}"
                       for value in item.movements if value.amount]
            if snapshot:
                amounts = [_count(len(snapshot.positions), "Position", "Positionen")]
            accounts = [snapshot.depot_account_id] if snapshot else [value.account_id for value in item.movements]
            text = " · ".join(value for value in (item.counterparty, item.purpose) if value) or short_description(item.description, item.kind)[0]
            securities = [value.instrument_name for value in item.movements if value.instrument_name]
            reason = reason_of(item, state)
            targets = tuple(value["label"] for value in rules.link_targets(workflow, item))
            facts = (item.candidate_id, item.kind, reason, sorted(actions), links.get(item.candidate_id), targets, str(day),
                     [(value.movement_type, value.account_id, value.instrument_id, value.amount.text if value.amount else None, value.currency)
                      for value in item.movements], [str(value) for value in snapshot.positions] if snapshot else None)
            entries[item.candidate_id] = {
                "candidate": item, "decision": book, "target": links.get(item.candidate_id), "actions": actions, "reason": reason,
                "check": sha256(repr(facts).encode()).hexdigest()[:16], "kind": KINDS.get(item.suggested_kind or item.kind, item.suggested_kind or item.kind),
                "day": day, "amounts": amounts, "text": text[:160], "security": ", ".join(dict.fromkeys(securities)),
                "accounts": ", ".join(dict.fromkeys(rules.account_label(workflow, value) for value in accounts if value)),
                "targets": targets, "document": (item.document_name or "").strip(), "document_id": item.document_id.split("|")[0],
            }
        return entries

    def commit_text(report, preview, present: int) -> str:
        parts = []
        if report.created_event_ids:
            parts.append(_count(len(report.created_event_ids), "Buchung", "Buchungen"))
        linked = len(set(report.linked_event_ids) - set(report.created_event_ids))
        if linked:
            parts.append(_count(linked, "vorhandene Buchung ergänzt", "vorhandene Buchungen ergänzt"))
        if report.report_snapshot_ids:
            parts.append(_count(len(report.report_snapshot_ids), "Depotbestand", "Depotbestände"))
        if report.parked_assignment_ids:
            parts.append(_count(len(report.parked_assignment_ids), "offener Beleg abgelegt", "offene Belege abgelegt"))
        if present:
            parts.append(f"{present} schon vorhanden" if parts else "Keine neue Buchung, alles schon vorhanden")
        if parts:
            return ", ".join(parts)
        informative = all(value.review_status in rules.no_decision for value in preview.items)
        return "Nur Information, keine Buchung" if informative else "Keine neue Buchung"

    def finish(import_id: str, stored_before: bool = False) -> dict:
        """Buchen, wenn nichts mehr offen ist; sonst bleibt die Vorschau unter „Zu klären“."""
        preview = workflow.get_import_preview(import_id)
        entries = open_entries(preview)
        if entries or preview.data_revision != data_revision():
            reasons = list(dict.fromkeys(value["reason"] for value in entries.values())) or ["Datenbestand wurde gerade geändert"]
            return {"status": "klaeren", "import_id": import_id, "open": len(entries), "text": f"{_count(len(entries), 'Vorgang', 'Vorgänge')} offen: {reasons[0]}"}
        review = {state.candidate_id: state for state in workflow.get_import_review_state(import_id).items}
        present = sum(value == "ignore" for value in rules.auto_actions(workflow, preview, review).values())
        report = workflow.commit_import(CommitImport(import_id, preview.revision, secrets.token_hex(16)))
        text = commit_text(report, preview, present)
        nothing_new = stored_before and not (report.created_event_ids or report.report_snapshot_ids or report.parked_assignment_ids)
        return {"status": "vorhanden" if nothing_new else "gebucht", "import_id": import_id, "open": 0, "text": text,
                "url": url_for("job_by_import", import_id=import_id)}

    def import_file(uploaded, relative_path: str, password: str | None) -> dict:
        """Eine Datei als eigener Import: buchen, wenn eindeutig, sonst zur Klärung offen lassen."""
        name = Path(uploaded.filename.replace("\\", "/")).name
        parts = [part for part in relative_path.replace("\\", "/").split("/") if part and part not in {".", ".."}]
        folder = "/".join(parts[:-1]) or None
        parser_version = getattr(getattr(workflow, "parser", None), "package_version", None)
        digest = import_id = None

        def failed(reason: str) -> dict:
            if import_id and still_open(import_id):  # nicht unterstützte Belege hinterlassen sonst eine leere Vorschau
                workflow.discard_import(import_id, workflow.get_import_preview(import_id).revision)
            workflow.record_import_rejection(name, "/".join((*parts[:-1], name)), reason, parser_version, digest)
            return {"status": "fehler", "name": name, "text": reason}

        content, message, _status = read_upload(uploaded)
        if message:
            return failed(message)
        try:
            stored = workflow.upload_document(DocumentUpload(name, content, password=password))
            document_id, digest = stored.document.document_id, stored.document.sha256
            previous = workflow.find_previous_imports((document_id,))
            waiting = next((value for value in previous if value.status == "preview"), None)
            if waiting is not None:
                return {"status": "klaeren", "name": name, "import_id": waiting.import_id, "text": "Liegt schon unter „Zu klären“"}
            booked = any(value.status == "committed" for value in previous)
            if booked and workflow.new_parser_version_available(document_id) is not True:
                return {"status": "vorhanden", "name": name, "text": "Schon importiert"}
            job = workflow.start_import(ImportStart((document_id,), source_folders=((document_id, folder),) if folder else ()))
            import_id = job.import_id
            job = workflow.wait(job.job_id)
            results = workflow.get_import_document_results(job.job_id)
            result = results[0] if len(results) == 1 else None
            if result is None or result.status == "unsupported":
                return failed("Dieser Beleg wird noch nicht unterstützt.")
            if result.status not in {"parsed", "needs_review", "information"} or job.state != "needs_review":
                details = "; ".join(dict.fromkeys(value.strip() for value in result.warning_messages if value and value.strip()))
                return failed(f"Die Datei konnte nicht gelesen werden{': ' + details[:1000] if details else ''}.")
            preview = workflow.get_import_preview(import_id)
            if not preview.items:
                if booked:
                    workflow.discard_import(import_id, preview.revision)
                return {"status": "vorhanden", "name": name, "text": "Schon importiert"} if booked else failed("Keine Buchung im Beleg gefunden.")
            outcome = finish(import_id, booked)
            if booked and outcome["status"] == "klaeren":
                # Bereits gebuchter Beleg: eine unklare neue Auswertung soll keine erledigte Arbeit zurückbringen.
                workflow.discard_import(import_id, workflow.get_import_preview(import_id).revision)
                return {"status": "vorhanden", "name": name, "text": "Schon importiert"}
            return {**outcome, "name": name}
        except ApplicationError as error:
            if import_id and still_open(import_id):
                return {"status": "klaeren", "name": name, "import_id": import_id, "text": error.message}
            return failed(error.message)
        except Exception:
            current_app.logger.exception("Import einer Datei fehlgeschlagen")
            if import_id and still_open(import_id):
                return {"status": "klaeren", "name": name, "import_id": import_id, "text": "Automatische Übernahme fehlgeschlagen"}
            return failed("Die Verarbeitung ist fehlgeschlagen.")

    def still_open(import_id: str) -> bool:
        try:
            return workflow.get_job_for_import(import_id).state == "needs_review" and workflow.get_commit_report(import_id) is None
        except ApplicationError:
            return False

    def renewed(import_id: str) -> str:
        if not still_open(import_id):
            raise ApplicationError(ErrorCode.STALE_REVISION, "Dieser Import wurde inzwischen erledigt oder neu geprüft")
        return workflow.renew_import_preview(import_id).import_id

    def decide(import_id: str, action: str, wanted: dict[str, str]) -> dict:
        """Entscheidung für Vorgänge eines Imports; nur, wenn sie unverändert so aussehen wie auf der Seite."""
        if not still_open(import_id):
            raise ApplicationError(ErrorCode.STALE_REVISION, "Dieser Import wurde inzwischen erledigt oder neu geprüft")
        if workflow.get_import_preview(import_id).data_revision != data_revision():
            import_id = renewed(import_id)
        preview = workflow.get_import_preview(import_id)
        entries, decisions, changed = open_entries(preview), [], 0
        for candidate_id, check in wanted.items():
            entry = entries.get(candidate_id)
            if entry is None:
                continue  # inzwischen eindeutig oder entschieden
            if entry["check"] != check or action not in entry["actions"]:
                changed += 1
                continue
            decision = {"ignorieren": "ignore", "zuordnen": "link"}.get(action, entry["decision"])
            decisions.append(ConflictDecision(candidate_id, decision, target_id=entry["target"] if decision == "link" else None,
                                              candidate_revision=entry["candidate"].revision))
        if decisions:
            workflow.resolve_import_items(import_id, tuple(decisions), preview.revision)
        return {**finish(import_id), "decided": len(decisions), "changed": changed}

    def open_imports() -> list:
        found, cursor = [], None
        while True:
            page = workflow.search_imports(cursor=cursor, limit=500, status="preview")
            found.extend(value for value in page.items if value.job_status == "needs_review")
            cursor = page.next_cursor
            if cursor is None:
                return found

    def clarify_view() -> dict:
        groups, ready, decided = {}, [], 0
        imports = open_imports()
        for value in imports:
            label = value.filenames[0] if len(value.filenames) == 1 else _count(len(value.filenames), "Beleg", "Belege")
            preview = workflow.get_import_preview(value.import_id)
            entries = open_entries(preview)
            decided += len({item.candidate_id for item in preview.decisions} - set(entries))
            if not entries:
                ready.append({"import_id": value.import_id, "label": label})
            for candidate_id, entry in entries.items():
                actions = entry["actions"]
                key = (entry["reason"], entry["kind"], tuple(sorted(actions)))
                group = groups.setdefault(key, {"reason": entry["reason"], "kind": entry["kind"], "actions": actions, "rows": []})
                group["rows"].append({**entry, "value": f"{value.import_id}|{entry['check']}|{candidate_id}", "import_id": value.import_id,
                                      "day_text": f"{entry['day']:%d.%m.%Y}" if entry["day"] else "–",
                                      "url": url_for("job_by_import", import_id=value.import_id)})
        rows = sorted(groups.values(), key=lambda group: -len(group["rows"]))
        for group in rows:
            group["rows"].sort(key=lambda row: (row["day"] is None, row["day"] and -row["day"].toordinal()))
            group["assign"] = "nicht zugeordnet" in group["reason"]
        return {"groups": rows, "ready": ready, "open_ids": [value.import_id for value in imports], "decided": decided, "imports": len(imports), "blocked": len(imports) - len(ready), "count": sum(len(group["rows"]) for group in rows)}

    def history_view() -> dict:
        query, status = request.args.get("q", "").strip(), request.args.get("status", "committed")
        if status not in HISTORY_STATUS:
            abort(400, description="Status ungültig")
        page = workflow.search_imports(cursor=request.args.get("cursor") or None, limit=HISTORY_PAGE, status=status, query=query or None)
        return {"query": query, "status": status, "next": page.next_cursor, "rows": [{
            "import_id": value.import_id, "when": f"{datetime.fromisoformat(value.started_at):%d.%m.%Y %H:%M}",
            "name": value.filenames[0] if value.filenames else "Beleg", "more": max(0, len(value.filenames) - 1),
            "count": value.candidate_count, "url": url_for("job_page", job_id=value.job_id)} for value in page.items]}

    def answer(result: dict, status: int = 200):
        """JSON für das Skript der Seite, sonst Hinweis und Rückkehr zur Liste."""
        if request.accept_mimetypes.best_match(("text/html", "application/json")) == "application/json":
            return jsonify(result), status
        flash(result["text"], "import-fehler" if result["status"] == "fehler" else "import-ok")
        return redirect(url_for("neu_import_page", ansicht="klaeren"), code=303)

    @app.get("/neu/import")
    def neu_import_page():
        view = request.args.get("ansicht", "neu")
        if view not in dict(VIEWS):
            abort(404)
        error, data = None, None
        try:
            data = clarify_view() if view == "klaeren" else history_view() if view == "verlauf" else None
        except ApplicationError as failure:
            error = "Die Liste hat sich geändert. Bitte neu laden." if failure.code == ErrorCode.STALE_REVISION else failure.message
        return render_template("neu/import.html", active="neu_import_page", views=VIEWS, view=view, data=data, error=error, outcomes=OUTCOMES, statement_gaps=open_gaps(),
                               history_status=HISTORY_STATUS, waiting=len(open_imports()) if view != "klaeren" else (data or {}).get("imports", 0), **chrome())

    @app.get("/neu/import/salden")
    def neu_import_gaps():
        """Offene Saldenlücken als Seitenausschnitt; nach einem Import neu geladen (V10-499)."""
        return render_template("neu/_saldenluecken.html", statement_gaps=open_gaps())

    @app.post("/neu/import/datei")
    def neu_import_file():
        files = [value for value in request.files.getlist("datei") if value.filename]
        if not files:
            return answer({"status": "fehler", "name": "", "text": "Bitte mindestens eine Datei auswählen."}, 400)
        password = request.form.get("pdf_password") or None
        results = [import_file(value, request.form.get("relative_path", "") if len(files) == 1 else "", password) for value in files]
        if len(results) == 1:
            return answer({**results[0], "text": results[0]["text"]})
        counts = {key: sum(value["status"] == key for value in results) for key in OUTCOMES}
        return answer({"status": "gebucht", "name": "", "text": " · ".join(f"{label}: {counts[key]}" for key, label in OUTCOMES.items() if counts[key])})

    @app.post("/neu/import/entscheiden")
    def neu_import_decide():
        single = request.form.get("einzeln")
        action = "einzeln" if single else request.form.get("aktion", "")
        wanted: dict[str, dict[str, str]] = {}
        for value in [single] if single else request.form.getlist("vorgang"):
            parts = value.split("|", 2)
            if len(parts) != 3:
                abort(400, description="Ungültige Auswahl")
            wanted.setdefault(parts[0], {})[parts[2]] = parts[1]
        if action not in ACTIONS or (action == "einzeln" and not single):
            abort(400, description="Ungültige Entscheidung")
        if not wanted:
            return answer({"status": "fehler", "text": "Nichts ausgewählt."}, 400)
        results, errors = [], []
        for import_id, candidates in wanted.items():
            try:
                results.append(decide(import_id, action, candidates))
            except ApplicationError as error:
                errors.append(error.message)
        booked = sum(value["status"] == "gebucht" for value in results)
        changed = sum(value["changed"] for value in results)
        text = f"{_count(sum(value['decided'] for value in results), 'Vorgang', 'Vorgänge')} entschieden, {_count(booked, 'Import', 'Importe')} abgeschlossen."
        if changed:
            text += f" {_count(changed, 'Vorgang hat', 'Vorgänge haben')} sich geändert, bitte neu ansehen."
        text += "".join(f" {value}." for value in dict.fromkeys(errors))
        return answer({"status": "fehler" if errors and not results else "gebucht", "decided": sum(value["decided"] for value in results),
                       "booked": booked, "changed": changed, "errors": list(dict.fromkeys(errors)), "text": text})

    @app.post("/neu/import/pruefen")
    def neu_import_recheck():
        """Offene Belege mit aktuellem Stand neu lesen und buchen, was inzwischen eindeutig ist."""
        ids = tuple(dict.fromkeys(value for value in request.form.getlist("import_id") if value))
        if not ids:
            return answer({"status": "fehler", "text": "Nichts ausgewählt."}, 400)
        results, errors = [], []
        for import_id in ids:
            try:
                results.append(finish(renewed(import_id)))
            except ApplicationError as error:
                errors.append(error.message)
        if len(results) == 1 and not errors:
            return answer(results[0])
        booked = sum(value["status"] == "gebucht" for value in results)
        text = f"{_count(booked, 'Import', 'Importe')} abgeschlossen, {len(results) - booked} noch offen." + "".join(f" {value}." for value in dict.fromkeys(errors))
        return answer({"status": "fehler" if errors and not results else "gebucht", "text": text})

    @app.post("/neu/import/verwerfen")
    def neu_import_discard():
        import_id = request.form.get("import_id", "")
        try:
            workflow.discard_import(import_id, workflow.get_import_preview(import_id).revision)
        except ApplicationError as error:
            return answer({"status": "fehler", "text": error.message}, 409)
        return answer({"status": "gebucht", "text": "Beleg entfernt. Es wurde nichts gebucht; er kann jederzeit erneut importiert werden."})
