"""Persistenter, begrenzter Importjob ohne produktive Buchungsübernahme."""
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
import json
import logging
from pathlib import Path
import sqlite3
from threading import Event, RLock
from datetime import timedelta
from uuid import uuid4

from portman_v10.application.contracts import (
    ApplicationError, CommitImport, Conflict, ConflictDecision, DocumentUpload, DocumentUploadResult,
    ErrorCode, ImportDocumentResult, ImportJob, ImportPage, ImportPreview, ImportStart,
    PreviewIssue, RecordedDecision,
)
from portman_v10.infrastructure.document_storage import DocumentStorage
from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter
from portman_v10.infrastructure.preview_codec import decode_preview, encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore

logger = logging.getLogger(__name__)


class ImportWorkflow:
    """Lokaler Adapter: Bytes ablegen, Hintergrundjob verarbeiten, Vorschau lesen."""

    def __init__(self, store: SQLiteStore, data_dir: str | Path, *, max_workers: int = 1):
        if not 1 <= max_workers <= 2:
            raise ValueError("Importworkflow erlaubt ein oder zwei Worker")
        Path(data_dir).resolve().mkdir(parents=True, exist_ok=True)
        store.path.parent.mkdir(parents=True, exist_ok=True)
        self.store = store
        self.store.migrate()
        self.storage = DocumentStorage(data_dir, store)
        self.parser = PortmanParserAdapter(store)
        self.executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="portman-v10-import")
        self._lock = RLock()
        self._cancel: dict[str, Event] = {}
        self._futures: dict[str, Future] = {}
        self.storage.cleanup_deletion_outbox()
        self.store.mark_interrupted_import_jobs()

    def upload_document(self, upload: DocumentUpload) -> DocumentUploadResult:
        document, duplicate = self.storage.add(upload)
        return DocumentUploadResult(document, duplicate)

    def get_document(self, document_id: str):
        return self.storage.open(document_id)

    def get_document_metadata(self, document_id: str):
        return self.storage.metadata(document_id)

    def cleanup_temporary_files(self) -> int:
        return self.storage.cleanup_temporary()

    def start_import(self, value: ImportStart) -> ImportJob:
        document_ids = tuple(dict.fromkeys(value.document_ids))
        if value.account_hint and not self.store.account_exists(value.account_hint):
            raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT, "Kontovorgabe ist unbekannt")
        for document_id in document_ids:
            try:
                record = self.store.document_record(document_id)
            except (sqlite3.Error, OSError, ValueError) as error:
                raise ApplicationError(ErrorCode.STORAGE_ERROR, "Dokumentmetadaten oder Originaldatei sind nicht lesbar") from error
            if record is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, f"Dokument nicht gefunden: {document_id}")
        job_id, import_id = uuid4().hex, uuid4().hex
        job = ImportJob(job_id, import_id, "queued", 0, 1, None, len(document_ids), 0, False)
        try:
            self.store.create_import_job(job, document_ids, value.account_hint, self.parser.package_version, self.parser.api_version, self.parser.schema_version)
        except sqlite3.Error as error:
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Importjob konnte nicht dauerhaft angelegt werden") from error
        cancel = Event()
        with self._lock:
            self._cancel[job_id] = cancel
            self._futures[job_id] = self.executor.submit(self._run, job, document_ids, value.account_hint, cancel)
        return job

    def get_job(self, job_id: str) -> ImportJob:
        try:
            stored = self.store.load_import_job(job_id)
        except sqlite3.Error as error:
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Importjob konnte nicht gelesen werden") from error
        if stored is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Importjob nicht gefunden")
        job, _ = stored
        if job.state == "failed" and job.error_code == ErrorCode.JOB_INTERRUPTED:
            return replace(job, error_code=ErrorCode.JOB_INTERRUPTED)
        return job

    def get_import_document_results(self, job_id: str) -> tuple[ImportDocumentResult, ...]:
        try:
            stored = self.store.load_import_job(job_id)
        except sqlite3.Error as error:
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Dokumentstatus konnte nicht gelesen werden") from error
        if stored is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Importjob nicht gefunden")
        return stored[1]

    def cancel_job(self, job_id: str, expected_revision: int) -> ImportJob:
        with self._lock:
            stored = self.store.load_import_job(job_id)
            if stored is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Importjob nicht gefunden")
            job, results = stored
            if job.revision != expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Job-Revision ist veraltet")
            if job.state not in {"queued", "running"}:
                return job
            cancel = self._cancel.get(job_id)
            if cancel:
                cancel.set()
            future = self._futures.get(job_id)
            if future is not None and future.cancel():
                updated = replace(job, state="cancelled", progress=100, revision=job.revision + 1)
            else:
                updated = replace(job, cancel_requested=True, revision=job.revision + 1)
            try:
                self.store.save_import_progress(updated, results, None, self._data_revision())
            except sqlite3.Error as error:
                raise ApplicationError(ErrorCode.STORAGE_ERROR, "Abbruchstatus konnte nicht gespeichert werden") from error
            return updated

    def get_import_preview(self, import_id: str) -> ImportPreview:
        try:
            bundle = self.store.load_import_preview_bundle(import_id)
        except sqlite3.Error as error:
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Importvorschau konnte nicht gelesen werden") from error
        if bundle is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Importvorschau nicht gefunden")
        payload, revision, data_revision, stored_decisions = bundle
        preview = decode_preview(payload, revision=revision, data_revision=data_revision)
        decisions = []
        for candidate_id, candidate_revision, preview_revision, decision_json in stored_decisions:
            raw = json.loads(decision_json)
            decisions.append(RecordedDecision(candidate_id, candidate_revision, preview_revision, ConflictDecision(**raw)))
        return replace(preview, decisions=tuple(decisions))

    def resolve_import_item(self, import_id: str, decision: ConflictDecision, expected_revision: int) -> ImportPreview:
        preview = self.get_import_preview(import_id)
        if preview.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau-Revision ist veraltet")
        candidate = next((item for item in preview.items if item.candidate_id == decision.candidate_id), None)
        if candidate is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Vorschaukandidat nicht gefunden")
        if candidate.revision != decision.candidate_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Kandidatenrevision ist veraltet")
        if decision.decision == "assign_account":
            if not decision.account_id or not self.store.account_exists(decision.account_id):
                raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT, "Zielkonto unbekannt")
            assigned = replace(candidate, movements=tuple(replace(value, account_id=decision.account_id, account_assignment="user_hint") if value.account_id is None else value for value in candidate.movements),
                               missing_fields=tuple(value for value in candidate.missing_fields if "Kontozuordnung" not in value and "Konto" not in value))
            preview = replace(preview, items=tuple(assigned if item.candidate_id == candidate.candidate_id else item for item in preview.items))
            from portman_v10.infrastructure.preview_codec import encode_preview
            try:
                raw_preview = self.store.load_import_preview_json(import_id)
                from portman_v10.infrastructure.preview_codec import decode_preview
                decoded = decode_preview(raw_preview, revision=preview.revision, data_revision=preview.data_revision)
                normalized = replace(decoded, items=tuple(assigned if item.candidate_id == candidate.candidate_id else item for item in decoded.items))
                self.store.save_review_decision(import_id, decision.candidate_id, expected_revision, decision.candidate_revision,
                                                json.dumps({"candidate_id": decision.candidate_id, "decision": decision.decision,
                                                            "target_id": decision.target_id, "account_id": decision.account_id,
                                                            "candidate_revision": decision.candidate_revision}, sort_keys=True),
                                                preview_json=encode_preview(normalized))
            except (TypeError, sqlite3.Error, ValueError) as error:
                raise ApplicationError(ErrorCode.STORAGE_ERROR, "Kontozuordnung konnte nicht gespeichert werden") from error
            return self.get_import_preview(import_id)
        try:
            self.store.save_review_decision(import_id, decision.candidate_id, expected_revision, decision.candidate_revision,
                                            json.dumps({"candidate_id": decision.candidate_id, "decision": decision.decision,
                                                        "target_id": decision.target_id, "account_id": decision.account_id,
                                                        "candidate_revision": decision.candidate_revision}, sort_keys=True))
        except ValueError as error:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau-Revision ist veraltet") from error
        except sqlite3.Error as error:
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Prüfentscheidung konnte nicht gespeichert werden") from error
        return self.get_import_preview(import_id)

    def commit_import(self, command: CommitImport):
        try:
            preview = self.get_import_preview(command.import_id)
            if preview.revision != command.preview_revision:
                # Replay wird im Store vor der Revisionsprüfung aufgelöst.
                return self.store.commit_import(command, preview, ())
            return self.store.commit_import(command, preview, preview.decisions)
        except ApplicationError:
            raise
        except Exception as error:
            logger.exception("Unerwarteter Fehler beim Importcommit (import_id=%s)", command.import_id)
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Import konnte nicht atomar übernommen werden") from error

    def list_imports(self, cursor: str | None = None, limit: int = 100) -> ImportPage:
        """Listet Importläufe über den Anwendungsadapter mit stabiler Seitennavigation."""
        return self.store.list_imports(cursor, limit)

    def discard_import(self, import_id: str, expected_revision: int) -> ImportJob:
        """Verwirft eine offene Vorschau über den Anwendungskern."""
        return self.store.discard_import(import_id, expected_revision)

    def preview_delete_imports(self, import_ids: tuple[str, ...]):
        """Liefert eine lesende Löschvorschau ohne Dokumentbereinigung."""
        return self.store.preview_delete_imports(import_ids)

    def delete_imports(self, import_ids: tuple[str, ...], expected_data_revision: int, request_id: str | None = None,
                       release_instrument_origins: bool = False) -> int:
        """Löscht eine Importauswahl atomar und verarbeitet danach die Dokumentlösch-Outbox."""
        deleted = self.store.delete_imports(import_ids, expected_data_revision, request_id, release_instrument_origins)
        self.storage.cleanup_deletion_outbox()
        return deleted

    def save_tax_subject(self, value):
        return self.store.save_tax_subject(value)

    def get_tax_subject(self, tax_subject_id: str):
        return self.store.get_tax_subject(tax_subject_id)

    def list_tax_subjects(self, cursor=None, limit=100):
        return self.store.list_tax_subjects(cursor, limit)

    def save_exemption_order(self, value):
        return self.store.save_exemption_order(value)

    def save_tax_consumption(self, value):
        return self.store.save_tax_consumption(value)

    def get_tax_summary(self, tax_subject_id: str, tax_year: int, as_of=None):
        return self.store.get_tax_summary(tax_subject_id, tax_year, as_of)

    def search_transactions(self, query):
        return self.store.search_transactions(query)

    def export_transactions(self, query, format="json"):
        return self.store.export_transactions(query, format)

    def export_balances(self, as_of, format="json", cursor=None, limit=100):
        return self.store.export_balances(as_of, format, cursor, limit)

    def list_balance_history(self, account_ids=(), instrument_id=None, currency=None, date_from=None,
                             date_to=None, cursor=None, limit=100):
        return self.store.list_balance_history(account_ids, instrument_id, currency, date_from, date_to, cursor, limit)

    def suggest_recurring(self, as_of, minimum_occurrences=3):
        return self.store.suggest_recurring(as_of, minimum_occurrences)

    def list_audit_changes(self, entity_type=None, entity_id=None, cursor=None, limit=100):
        return self.store.list_audit_changes(entity_type, entity_id, cursor, limit)

    def save_market_price(self, value):
        return self.store.save_market_price(value)

    def get_market_values(self, as_of, account_ids=()):
        return self.store.get_market_values(as_of, account_ids)

    def save_exchange_rate(self, value):
        return self.store.save_exchange_rate(value)

    def get_exchange_rate(self, rate_id):
        return self.store.get_exchange_rate(rate_id)

    def convert_currency(self, value):
        return self.store.convert_currency(value)

    def list_changes_since(self, since_revision, cursor=None, limit=100):
        return self.store.list_changes_since(since_revision, cursor, limit)

    def get_transaction(self, event_id: str):
        return self.store.get_transaction(event_id)

    def classify_cash_flow(self, value):
        return self.store.classify_cash_flow(value)

    def list_transfer_suggestions(self, max_day_difference=3, limit=100):
        return self.store.list_transfer_suggestions(max_day_difference, limit)

    def list_cash_flow_categories(self, cursor=None, limit=100):
        return self.store.list_cash_flow_categories(cursor, limit)

    def list_cash_flow_category_rules(self, cursor=None, limit=100):
        return self.store.list_cash_flow_category_rules(cursor, limit)

    def save_cash_flow_category(self, value):
        return self.store.save_cash_flow_category(value)

    def save_cash_flow_category_rule(self, value):
        return self.store.save_cash_flow_category_rule(value)

    def assign_cash_flow_category(self, value):
        return self.store.assign_cash_flow_category(value)

    def preview_rollback(self, selection):
        """Anwendungsschnittstelle für einzelne, ausgewählte oder ausdrücklich alle Importe."""
        return self.store.preview_rollback(selection)

    def execute_rollback(self, command):
        """Anwendungsschnittstelle; SQL bleibt im SQLiteStore gekapselt."""
        return self.store.execute_rollback(command)

    def get_overview(self, as_of, account_ids=()):
        """Liefert Bestände über den Anwendungsadapter aus dem persistenten Index."""
        return self.store.get_overview(as_of, account_ids)

    def get_depot_holdings(self, as_of, account_ids=()):
        """Liefert Bankbestand, Fortschreibung und Herkunft der Depotpositionen."""
        return self.store.get_depot_holdings(as_of, account_ids)

    def _data_revision(self) -> int:
        connection = self.store.connect()
        try:
            return int(connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0])
        finally:
            connection.close()

    def _cancel_requested(self, job_id: str, event: Event) -> bool:
        if event.is_set():
            return True
        stored = self.store.load_import_job(job_id)
        return stored is None or stored[0].cancel_requested or stored[0].state == "cancelled"

    def _run(self, initial: ImportJob, document_ids: tuple[str, ...], account_hint: str | None, cancel: Event) -> None:
        try:
            self._execute(initial, document_ids, account_hint, cancel)
        except ApplicationError as error:
            if error.code != ErrorCode.STALE_REVISION:
                self._mark_job_failed(initial.job_id, error.code)
        except (sqlite3.Error, OSError):
            self._mark_job_failed(initial.job_id, ErrorCode.STORAGE_ERROR)
        except Exception:
            self._mark_job_failed(initial.job_id, ErrorCode.PARSER_ERROR)

    def _mark_job_failed(self, job_id: str, code: ErrorCode) -> None:
        try:
            with self._lock:
                stored = self.store.load_import_job(job_id)
                if stored is None or stored[0].state not in {"queued", "running"}:
                    return
                current, documents = stored
                failed = replace(current, state="failed", progress=100, revision=current.revision + 1, error_code=code)
                self.store.save_import_progress(failed, documents, self.store.load_import_preview_json(current.import_id), self._data_revision())
        except Exception:
            # Wenn SQLite selbst nicht verfügbar ist, verhindert der Neustart
            # einen dauerhaft sichtbaren running-Status über die Reaper-Regel.
            return

    def _execute(self, initial: ImportJob, document_ids: tuple[str, ...], account_hint: str | None, cancel: Event) -> None:
        initial_record = self.store.load_import_job(initial.job_id)
        document_names = {item.document_id: item.name for item in initial_record[1]} if initial_record else {}
        with self._lock:
            job = replace(initial, state="running", revision=initial.revision + 1)
            self.store.save_import_progress(job, (), None, self._data_revision())
        results: list[ImportDocumentResult] = []
        items = []
        warnings = []
        for index, document_id in enumerate(document_ids):
            if self._cancel_requested(job.job_id, cancel):
                for remaining in document_ids[index:]:
                    results.append(ImportDocumentResult(remaining, document_names.get(remaining, remaining), "cancelled", None, None, None, None, None, (), ErrorCode.CANCELLED))
                break
            try:
                metadata, internal_path = self.storage.internal_path(document_id)
                result, parsed_items, parsed_warnings = self.parser.parse_path(document_id, str(internal_path), metadata.name, account_hint)
                if self._cancel_requested(job.job_id, cancel):
                    result = replace(result, status="cancelled", error_code=ErrorCode.CANCELLED)
                results.append(result)
                if not self._cancel_requested(job.job_id, cancel):
                    items.extend(parsed_items)
                    warnings.extend(parsed_warnings)
            except ApplicationError as error:
                results.append(ImportDocumentResult(document_id, document_names.get(document_id, document_id), "failed", None, None, None, None, None, (error.message,), error.code))
            except Exception as error:
                results.append(ImportDocumentResult(document_id, document_names.get(document_id, document_id), "failed", None, None, None, None, None, (f"Unerwarteter Fehler ({type(error).__name__}) bei der Dokumentverarbeitung",), ErrorCode.PARSER_ERROR))
            with self._lock:
                latest = self.store.load_import_job(job.job_id)
                if latest is not None:
                    job = latest[0]
                job = replace(job, progress=min(99, int((index + 1) * 100 / len(document_ids))), revision=job.revision + 1,
                              completed_documents=index + 1, cancel_requested=self._cancel_requested(job.job_id, cancel))
                partial = ImportPreview(job.import_id, 1, self._data_revision(), tuple(self._classify_candidates(items, job.import_id)), tuple(results))
                self.store.save_import_progress(job, tuple(results), encode_preview(partial), partial.data_revision)
        was_cancelled = self._cancel_requested(job.job_id, cancel)
        state = "cancelled" if was_cancelled else "needs_review" if any(r.status in {"parsed", "needs_review", "information", "unsupported", "duplicate_file"} for r in results) else "failed"
        error_code = ErrorCode.CANCELLED if was_cancelled else None if state == "needs_review" else next((item.error_code for item in results if item.error_code), ErrorCode.PARSER_ERROR)
        with self._lock:
            latest = self.store.load_import_job(job.job_id)
            if latest is not None:
                job = latest[0]
            final = replace(job, state=state, progress=100, revision=job.revision + 1,
                            completed_documents=len(results), cancel_requested=was_cancelled, error_code=error_code)
            preview = ImportPreview(final.import_id, 1, self._data_revision(), tuple(self._classify_candidates(items, job.import_id)), tuple(results))
            self.store.save_import_progress(final, tuple(results), encode_preview(preview), preview.data_revision)

    def _classify_candidates(self, items, import_id=None):
        """Sichere Referenzen und exakte Belegergänzungen zu vorhandenen Bewegungen klassifizieren."""
        by_key = {}
        result = []
        for item in sorted(items, key=lambda value: (value.document_id, value.candidate_id)):
            connection = self.store.connect()
            try:
                linked_events = connection.execute("SELECT event_id,page_or_entry FROM event_documents WHERE document_id=? ORDER BY event_id", (item.document_id,)).fetchall()
            finally:
                connection.close()
            if linked_events:
                matching = tuple(value[0] for value in linked_events if value[1] == item.candidate_id)
                if len(matching) == 1:
                    result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(
                        ErrorCode.POSSIBLE_DUPLICATE, "Diese Belegzeile ist bereits einem Vorgang zugeordnet", item.candidate_id, matching[0]))))
                    continue
                event_ids = tuple(value[0] for value in linked_events)
                if len(event_ids) == 1:
                    result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Dieser Dateiinhalt ist bereits einem Vorgang zugeordnet", item.candidate_id, event_ids[0]))))
                else:
                    result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Dieser Beleg ist mehreren Vorgängen zugeordnet; Zielentscheidung erforderlich", item.candidate_id))))
                continue
            reference = dict(item.references).get("bank_reference")
            reference_status = dict(item.references).get("bank_reference_status")
            cash_accounts = sorted({movement.account_id for movement in item.movements if movement.movement_type == "cash" and movement.account_id})
            key = (cash_accounts[0], reference.strip()) if reference and reference_status == "RECOGNIZED" and len(cash_accounts) == 1 else None
            if key is not None:
                connection = self.store.connect()
                try:
                    rows = connection.execute("SELECT event_id,kind FROM events WHERE reference_context=? AND bank_reference=?", (key[0], key[1])).fetchall()
                    if rows:
                        same = len(rows) == 1 and rows[0]["kind"] == item.kind
                        disposition = "complement" if same else "conflict"
                        code = ErrorCode.POSSIBLE_DUPLICATE if same else ErrorCode.SOURCE_CONFLICT
                        message = "Sichere Bankreferenz gehört zu einem vorhandenen Vorgang" if same else "Sichere Bankreferenz widerspricht einem vorhandenen Vorgang"
                        result.append(replace(item, disposition=disposition, conflicts=(*item.conflicts, Conflict(code, message, item.candidate_id, rows[0]["event_id"]))))
                        continue
                finally:
                    connection.close()
            if (item.plugin_id, item.handler_id, item.kind) == ("comdirect.finanzreport", "finanzreport", "CASH_BOOKING") and len(item.movements) == 1:
                movement = item.movements[0]
                if (movement.movement_type == "cash" and movement.account_id and movement.currency and movement.amount
                        and movement.date and movement.status == "ACTUAL"):
                    connection = self.store.connect()
                    try:
                        rows = connection.execute(
                            "SELECT DISTINCT e.event_id,e.kind FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                            "AND e.booking_date=? ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.amount.text, movement.date.isoformat()),
                        ).fetchall()
                    finally:
                        connection.close()
                    if rows:
                        eligible = tuple(row for row in rows if row["kind"] in {"CASH_BOOKING", "BUY", "SELL", "REDEMPTION", "DIVIDEND"})
                        if eligible:
                            conflicts = tuple(Conflict(
                                ErrorCode.POSSIBLE_DUPLICATE,
                                "Gleiche belegte Geldbewegung im eindeutigen Konto gefunden; Zweitbeleg vor Übernahme ausdrücklich prüfen",
                                item.candidate_id, row["event_id"],
                            ) for row in eligible)
                        else:
                            conflicts = (Conflict(
                                ErrorCode.POSSIBLE_DUPLICATE,
                                "Gleiche Konto-/Währungs-/Betrags-/Datumsposition gefunden; keine sichere Zweitbelegzuordnung",
                                item.candidate_id,
                            ),)
                        result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, *conflicts)))
                        continue
                    connection = self.store.connect()
                    try:
                        nearby = connection.execute(
                            "SELECT DISTINCT e.event_id,e.kind FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                            "AND e.booking_date BETWEEN ? AND ? AND e.booking_date<>? ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.amount.text,
                             (movement.date - timedelta(days=3)).isoformat(), (movement.date + timedelta(days=3)).isoformat(),
                             movement.date.isoformat()),
                        ).fetchall()
                    finally:
                        connection.close()
                    if nearby:
                        conflicts = tuple(Conflict(
                            ErrorCode.POSSIBLE_DUPLICATE,
                            "Möglicher Treffer mit gleichem Konto, gleicher Währung und gleichem Betrag, aber abweichendem Datum; bitte fachlich prüfen. Keine automatische Zuordnung oder Neuanlage.",
                            item.candidate_id, row["event_id"],
                        ) for row in nearby)
                        result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, *conflicts)))
                        continue
                    result.append(replace(item, warnings=(*item.warnings, PreviewIssue(
                        "FINANZREPORT_NO_MATCH", "WARNING", "Kein Treffer: keine gleiche oder mögliche bestehende Geldbewegung gefunden; bei vollständigen Pflichtangaben legt V10 beim Commit eine neue Buchung an.",
                    ))))
                    continue

            if ((item.plugin_id, item.handler_id, item.kind) in {
                    ("user.comdirect-ertraege", "dividendengutschrift", "DIVIDEND"),
                    ("user.comdirect-ertraege", "ertragsgutschrift", "DIVIDEND"),
                }
                    and not reference and reference_status != "RECOGNIZED" and len(item.movements) == 1):
                movement = item.movements[0]
                if (movement.movement_type == "cash" and movement.account_id and movement.currency and movement.amount
                        and movement.date and movement.status == "ACTUAL" and movement.amount.text != "0"):
                    connection = self.store.connect()
                    try:
                        exact = connection.execute(
                            "SELECT DISTINCT e.event_id FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                            "AND e.booking_date=? ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.amount.text, movement.date.isoformat()),
                        ).fetchall()
                        if exact:
                            conflicts = tuple(Conflict(
                                ErrorCode.POSSIBLE_DUPLICATE,
                                "Möglicher Treffer: gleiche tatsächliche Geldbewegung am selben Buchungstag; vor Übernahme prüfen.",
                                item.candidate_id, row["event_id"],
                            ) for row in exact)
                            result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, *conflicts)))
                            continue
                        nearby = connection.execute(
                            "SELECT DISTINCT e.event_id FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                            "AND e.booking_date BETWEEN ? AND ? AND e.booking_date<>? ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.amount.text,
                             (movement.date - timedelta(days=3)).isoformat(), (movement.date + timedelta(days=3)).isoformat(),
                             movement.date.isoformat()),
                        ).fetchall()
                    finally:
                        connection.close()
                    if nearby:
                        conflicts = tuple(Conflict(
                            ErrorCode.POSSIBLE_DUPLICATE,
                            "Möglicher Treffer: gleiches Konto, gleiche Währung und gleicher Betrag innerhalb von drei Tagen, aber mit abweichendem Buchungstag; vor Übernahme prüfen.",
                            item.candidate_id, row["event_id"],
                        ) for row in nearby)
                        result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, *conflicts)))
                    else:
                        result.append(item)
                    continue

            if (item.plugin_id, item.handler_id, item.kind) in {
                ("baader.pdf", "wertpapierabrechnung", "BUY"),
                ("baader.pdf", "wertpapierabrechnung", "SELL"),
            }:
                cash_movements = tuple(value for value in item.movements if value.movement_type == "cash")
                quantity_movements = tuple(value for value in item.movements if value.movement_type == "quantity")
                cash = cash_movements[0] if len(cash_movements) == 1 else None
                quantity = quantity_movements[0] if len(quantity_movements) == 1 else None
                if (cash and quantity and cash.account_id and cash.currency and cash.amount and cash.date
                        and cash.status == "EXPECTED" and quantity.account_id
                        and quantity.instrument_id
                        and quantity.amount and quantity.date):
                    comdirect_handler = "wertpapierkauf" if item.kind == "BUY" else "wertpapierverkauf"
                    connection = self.store.connect()
                    try:
                        rows = connection.execute(
                            "SELECT DISTINCT e.event_id FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                            "AND p.effective_date=? AND e.kind=? AND EXISTS (SELECT 1 FROM positions qp "
                            "WHERE qp.event_id=e.event_id AND qp.account_id=? AND qp.instrument_id=? "
                            "AND qp.quantity_decimal=? COLLATE PORTMAN_DECIMAL AND qp.effective_date=?) "
                            "AND EXISTS (SELECT 1 FROM event_documents ed "
                            "JOIN import_job_documents jd ON jd.document_id=ed.document_id WHERE ed.event_id=e.event_id "
                            "AND ((jd.plugin_id='user.comdirect-ertraege' AND jd.handler_id=?) OR "
                            "(jd.plugin_id='baader.pdf' AND jd.handler_id='wertpapierabrechnung'))) ORDER BY e.event_id",
                            (cash.account_id, cash.currency, cash.amount.text, cash.date.isoformat(), item.kind,
                             quantity.account_id, quantity.instrument_id, quantity.amount.text, quantity.date.isoformat(), comdirect_handler),
                        ).fetchall()
                    finally:
                        connection.close()
                    if rows:
                        conflicts = tuple(Conflict(
                            ErrorCode.POSSIBLE_DUPLICATE,
                            "Gleiche tatsächliche Kontobewegung gefunden; Baader-Handelsbeleg als Zweitbeleg ausdrücklich zuordnen",
                            item.candidate_id, row["event_id"],
                        ) for row in rows)
                        result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, *conflicts)))
                        continue

            if (item.plugin_id, item.handler_id, item.kind) in {
                ("user.comdirect-ertraege", "wertpapierkauf", "BUY"),
                ("user.comdirect-ertraege", "wertpapierverkauf", "SELL"),
                ("user.comdirect-ertraege", "einloesung", "REDEMPTION"),
                ("user.comdirect-ertraege", "dividendengutschrift", "DIVIDEND"),
                ("user.comdirect-ertraege", "ertragsgutschrift", "DIVIDEND"),
            }:
                cash_movements = tuple(value for value in item.movements if value.movement_type == "cash")
                movement = cash_movements[0] if len(cash_movements) == 1 else None
                if (movement and movement.account_id and movement.currency and movement.amount
                        and movement.date and movement.status == "ACTUAL"):
                    connection = self.store.connect()
                    try:
                        rows = connection.execute(
                            "SELECT DISTINCT e.event_id FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "JOIN event_documents ed ON ed.event_id=e.event_id "
                            "JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                            "AND p.effective_date=? AND e.kind='CASH_BOOKING' "
                            "AND jd.plugin_id='comdirect.finanzreport' AND jd.handler_id='finanzreport' ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.amount.text, movement.date.isoformat()),
                        ).fetchall()
                    finally:
                        connection.close()
                    if rows:
                        conflicts = tuple(Conflict(
                            ErrorCode.POSSIBLE_DUPLICATE,
                            "Gleiche belegte Finanzreport-Geldbewegung gefunden; Zweitbeleg vor Übernahme ausdrücklich prüfen",
                            item.candidate_id, row["event_id"],
                        ) for row in rows)
                        result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, *conflicts)))
                        continue
            reference = dict(item.references).get("bank_reference")
            reference_status = dict(item.references).get("bank_reference_status")
            cash_accounts = sorted({movement.account_id for movement in item.movements if movement.movement_type == "cash" and movement.account_id})
            key = (cash_accounts[0], reference.strip()) if reference and reference_status == "RECOGNIZED" and len(cash_accounts) == 1 else None
            if key is None:
                result.append(item)
                continue
            previous = by_key.get(key)
            if previous is None:
                by_key[key] = item
                result.append(item)
                continue
            if self._business_signature(previous) != self._business_signature(item):
                result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(ErrorCode.SOURCE_CONFLICT, "Gleiche sichere Bankreferenz mit abweichenden Fachwerten", item.candidate_id, previous.candidate_id))))
            else:
                field_conflicts = tuple(
                    field_name for field_name in ("counterparty", "purpose")
                    if getattr(previous, field_name) and getattr(item, field_name)
                    and getattr(previous, field_name) != getattr(item, field_name)
                )
                if field_conflicts:
                    labels = {"counterparty": "Gegenpartei", "purpose": "Verwendungszweck"}
                    details = ", ".join(labels[value] for value in field_conflicts)
                    result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(
                        ErrorCode.SOURCE_CONFLICT,
                        f"Gleiche sichere Bankreferenz und Geldbewegung, aber abweichende Feldangabe(n): {details}",
                        item.candidate_id, previous.candidate_id,
                    ))))
                    continue
                # Gleiche Referenz+gleiche Transaktion: mehrere Belege gehören zu einem Kandidaten.
                merged = replace(previous, document_id="|".join(sorted({previous.document_id, item.document_id})),
                                    document_name="; ".join(sorted({previous.document_name, item.document_name})),
                                    source_evidence=tuple(sorted(set((*previous.source_evidence, *item.source_evidence)), key=lambda value: (value.evidence_id, value.field or ""))),
                                    warnings=tuple(sorted(set((*previous.warnings, *item.warnings)), key=lambda value: (value.code, value.message))),
                                    components=tuple(sorted(set((*previous.components, *item.components)), key=lambda value: (value.category, value.kind, value.amount.text if value.amount else "", value.currency or ""))),
                                    counterparty=previous.counterparty or item.counterparty,
                                    purpose=previous.purpose or item.purpose,
                                    counterparty_evidence_ids=tuple(sorted(set(previous.counterparty_evidence_ids + item.counterparty_evidence_ids))),
                                    purpose_evidence_ids=tuple(sorted(set(previous.purpose_evidence_ids + item.purpose_evidence_ids))))
                result[result.index(previous)] = merged
                by_key[key] = merged
        ambiguous_rows = {}
        for index, item in enumerate(result):
            if (item.plugin_id, item.handler_id, item.kind) != ("comdirect.finanzreport", "finanzreport", "CASH_BOOKING"):
                continue
            if dict(item.references).get("bank_reference_status") == "RECOGNIZED" or len(item.movements) != 1:
                continue
            movement = item.movements[0]
            if movement.movement_type == "cash" and movement.account_id and movement.amount and movement.currency and movement.date:
                key = movement.account_id, movement.currency, movement.amount.text, movement.date.isoformat()
                ambiguous_rows.setdefault(key, []).append(index)
        for indices in ambiguous_rows.values():
            if len(indices) < 2:
                continue
            for index in indices:
                item = result[index]
                result[index] = replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(
                    ErrorCode.POSSIBLE_DUPLICATE,
                    "Mehrere Finanzreportzeilen haben dasselbe Konto, dieselbe Währung, denselben Betrag und dasselbe Datum; einzeln fachlich prüfen",
                    item.candidate_id,
                )))
        if import_id:
            checked = []
            for item in result:
                targets = {value.related_event_id for value in item.conflicts
                           if value.code == ErrorCode.POSSIBLE_DUPLICATE and value.related_event_id}
                for target_id in sorted(targets):
                    connection = self.store.connect()
                    try:
                        exists = connection.execute("SELECT 1 FROM events WHERE event_id=?", (target_id,)).fetchone()
                    finally:
                        connection.close()
                    if not exists:
                        continue
                    try:
                        self.store.preview_complement_link(item, target_id, import_id)
                    except ApplicationError as error:
                        item = replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(
                            ErrorCode.SOURCE_CONFLICT, f"Ergänzung vorab geprüft: {error.message}", item.candidate_id, target_id)))
                        break
                checked.append(item)
            result = checked
        return tuple(sorted(result, key=lambda value: (value.document_id, value.candidate_id)))

    @staticmethod
    def _business_signature(item):
        movements = tuple(sorted((value.movement_type, value.account_id, value.currency, value.instrument_id, value.amount.text if value.amount else None, value.date.isoformat() if value.date else None, value.direction) for value in item.movements))
        return item.kind, movements

    def wait(self, job_id: str, timeout: float | None = None) -> ImportJob:
        future = self._futures.get(job_id)
        if future is not None:
            future.result(timeout=timeout)
        return self.get_job(job_id)

    def close(self, *, wait: bool = True) -> None:
        self.executor.shutdown(wait=wait, cancel_futures=False)
