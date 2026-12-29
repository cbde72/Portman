"""Offene Importvorschau mit aktuellem Datenstand neu einlesen und getroffene Entscheidungen übernehmen (V10-389).

Jede Übernahme erhöht den Datenstand; andere offene Vorschauen sind danach veraltet und nicht mehr übernehmbar. Hier
entsteht eine neue Vorschau derselben gespeicherten Belege, erst danach wird die alte verworfen. Gebucht wird nichts.
"""

from __future__ import annotations

from dataclasses import replace

from portman_v10.application.contracts import ApplicationError, ErrorCode, ImportJob, ImportStart


def _facts(workflow, item) -> tuple:
    """Fachlicher Inhalt eines Kandidaten; nur bei Gleichheit gilt eine frühere Entscheidung weiter."""
    snapshot = item.report_snapshot
    positions = tuple(sorted((value.instrument_id or value.security_id or "", value.quantity.text if value.quantity else "")
                             for value in snapshot.positions)) if snapshot else ()
    return (workflow._business_signature(item), item.review_status,
            (snapshot.depot_account_id, snapshot.as_of, positions) if snapshot else None)


def _discard_quietly(workflow, import_id: str) -> None:
    try:
        workflow.discard_import(import_id, workflow.get_import_preview(import_id).revision)
    except ApplicationError:
        pass  # fehlgeschlagene Läufe haben keine Vorschau


def renew_import_preview(workflow, import_id: str) -> ImportJob:
    old = workflow.get_import_preview(import_id)
    job = workflow.get_job_for_import(import_id)
    if job.state != "needs_review" or workflow.get_commit_report(import_id) is not None:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Dieser Import ist nicht mehr offen")
    document_ids = tuple(dict.fromkeys(value.document_id for value in workflow.get_import_document_results(job.job_id) if value.document_id))
    if not document_ids:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Keine gespeicherten Belege gefunden")
    folders = workflow.store.import_source_folders(import_id)
    renewed = workflow.wait(workflow.start_import(ImportStart(document_ids, source_folders=folders)).job_id)
    if renewed.state != "needs_review":
        _discard_quietly(workflow, renewed.import_id)
        raise ApplicationError(renewed.error_code or ErrorCode.PARSER_ERROR, "Der gespeicherte Beleg konnte nicht erneut gelesen werden")
    _carry_decisions(workflow, old, renewed.import_id)
    try:
        # Entscheidungen, die inzwischen in der alten Vorschau dazukamen, dürfen nicht verloren gehen.
        workflow.discard_import(import_id, old.revision)
    except ApplicationError:
        _discard_quietly(workflow, renewed.import_id)
        raise
    return renewed


def _carry_decisions(workflow, old, renewed_id: str) -> None:
    preview = workflow.get_import_preview(renewed_id)
    allowed = {state.candidate_id: state.allowed_actions for state in workflow.get_import_review_state(renewed_id).items}
    before = {item.candidate_id: item for item in old.items}
    after = {item.candidate_id: item for item in preview.items}
    seen, decisions = set(), []
    for recorded in old.decisions:
        candidate_id = recorded.candidate_id
        if candidate_id in seen:
            continue  # neueste Entscheidung steht zuerst
        seen.add(candidate_id)
        previous, current = before.get(candidate_id), after.get(candidate_id)
        if previous is None or current is None or recorded.candidate_revision != previous.revision:
            continue
        if recorded.decision.decision not in allowed.get(candidate_id, ()) or _facts(workflow, previous) != _facts(workflow, current):
            continue
        decisions.append(replace(recorded.decision, candidate_revision=current.revision))
    if not decisions:
        return
    try:
        workflow.resolve_import_items(renewed_id, tuple(decisions), preview.revision)
    except ApplicationError:
        for decision in decisions:  # eine unzulässige Entscheidung verwirft nicht die übrigen
            try:
                preview = workflow.resolve_import_items(renewed_id, (decision,), preview.revision)
            except ApplicationError:
                continue  # der Kandidat bleibt offen
