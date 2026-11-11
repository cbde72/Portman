"""Persistenter, begrenzter Importjob ohne produktive Buchungsübernahme."""
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
import json
import logging
from decimal import Decimal
from pathlib import Path
import sqlite3
from threading import Event, RLock
from datetime import timedelta
import unicodedata
from uuid import uuid4

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, Conflict, ConflictDecision, DocumentUpload, DocumentUploadResult,
    CandidateReviewState, ErrorCode, ImportDocumentResult, ImportJob, ImportPage, ImportPreview, ImportReviewState, ImportStart, LinkTarget,
    DividendReversalTarget,
    OpenFigiLookupResult, OpenFigiSuggestion, PreviewIssue, RecordedDecision, DepotCashAccountLinkInput, InstrumentInput, InstrumentIdentifier,
)
from portman_v10.infrastructure.document_storage import DocumentStorage
from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter
from portman_v10.infrastructure.openfigi import FigiLookup
from portman_v10.infrastructure.preview_codec import decode_preview, encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore

logger = logging.getLogger(__name__)


class ImportWorkflow:
    """Lokaler Adapter: Bytes ablegen, Hintergrundjob verarbeiten, Vorschau lesen."""

    def __init__(self, store: SQLiteStore, data_dir: str | Path, *, max_workers: int = 1, figi_lookup=None):
        if not 1 <= max_workers <= 2:
            raise ValueError("Importworkflow erlaubt ein oder zwei Worker")
        Path(data_dir).resolve().mkdir(parents=True, exist_ok=True)
        store.path.parent.mkdir(parents=True, exist_ok=True)
        self.store = store
        self.store.migrate()
        self.storage = DocumentStorage(data_dir, store)
        self.parser = PortmanParserAdapter(store)
        self.figi_lookup = figi_lookup or FigiLookup(Path(data_dir) / "openfigi", enabled=False)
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

    def get_job_for_import(self, import_id: str) -> ImportJob:
        job_id = self.store.find_job_by_import(import_id)
        if job_id is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Importjob nicht gefunden")
        return self.get_job(job_id)

    def get_commit_report(self, import_id: str):
        return self.store.load_import_commit_report(import_id)

    def find_accounts_by_identifier(self, kind: str, context: str | None, value: str):
        return self.store.match_account_identifier(kind, context, value)

    def list_accounts(self, cursor=None, limit=100):
        return self.store.list_accounts(cursor, limit)

    def get_account(self, account_id: str):
        return self.store.get_account(account_id)

    def save_account(self, value, expected_revision=None):
        return self.store.save_account(value, expected_revision)

    def rename_account(self, account_id: str, name: str, expected_revision: int):
        return self.store.rename_account(account_id, name, expected_revision)

    def delete_account(self, account_id: str, expected_revision: int):
        return self.store.delete_account(account_id, expected_revision)

    def list_depot_cash_account_links(self, depot_account_id: str):
        return self.store.list_depot_cash_account_links(depot_account_id)

    def save_depot_cash_account_link(self, value: DepotCashAccountLinkInput, expected_revision: int | None = None):
        return self.store.save_depot_cash_account_link(value, expected_revision)

    def close_depot_cash_account_link(self, link_id: str, valid_to: str, expected_revision: int):
        return self.store.close_depot_cash_account_link(link_id, valid_to, expected_revision)

    def deactivate_account(self, account_id: str, expected_revision: int):
        return self.store.deactivate_account(account_id, expected_revision)

    def list_instruments(self, cursor=None, limit=100):
        return self.store.list_instruments(cursor, limit)

    @staticmethod
    def _openfigi_result(instrument, result):
        suggestion = result.suggestion
        mapped = (OpenFigiSuggestion(suggestion.name, suggestion.asset_type, suggestion.ticker,
                                     suggestion.figi, suggestion.security_type, suggestion.identifier,
                                     suggestion.exch_code) if suggestion else None)
        return OpenFigiLookupResult(instrument.instrument_id if instrument else None,
                                    instrument.revision if instrument else None, mapped, result.message)

    def suggest_instrument(self, instrument_id: str | None = None, isin: str | None = None,
                           wkn: str | None = None) -> OpenFigiLookupResult:
        """Holt einen Vorschlag nur auf ausdrücklichen Aufruf; ohne injizierten Client bleibt Onlinezugriff aus."""
        if instrument_id:
            if isin is not None or wkn is not None:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bei einer Instrument-ID werden ISIN/WKN aus dem gespeicherten Instrument gelesen")
            instrument = self.store.get_instrument(instrument_id)
            result = self.figi_lookup.lookup(instrument.isin, instrument.wkn)
        else:
            instrument = None
            result = self.figi_lookup.lookup(isin, wkn)
        return self._openfigi_result(instrument, result)

    def list_instrument_suggestions(self) -> tuple[OpenFigiLookupResult, ...]:
        """Liefert je gespeichertem Instrument einen Vorschlag oder den Grund ohne Vorschlag."""
        instruments = []
        cursor = None
        while True:
            page = self.store.list_instruments(cursor, 100)
            instruments.extend(page.items)
            if page.next_cursor is None:
                break
            cursor = page.next_cursor
        results = self.figi_lookup.lookup_many(tuple((item.isin, item.wkn) for item in instruments))
        return tuple(self._openfigi_result(instrument, result) for instrument, result in zip(instruments, results))

    def apply_instrument_suggestion(self, instrument_id: str, expected_revision: int,
                                    suggestion: OpenFigiSuggestion, accepted_fields: tuple[str, ...]):
        """Übernimmt ausschließlich explizit bestätigte Vorschlagsfelder mit Instrumentrevision."""
        allowed_fields = {"name", "asset_type", "figi", "ticker"}
        if not accepted_fields or len(set(accepted_fields)) != len(accepted_fields) or not set(accepted_fields) <= allowed_fields:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Vorschlagsfelder müssen einzeln und ausdrücklich ausgewählt werden")
        current = self.store.get_instrument(instrument_id)
        if current.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Instrument wurde zwischenzeitlich geändert; bitte Vorschlag erneut prüfen")
        context = suggestion.exch_code or "global"
        identifiers = list(current.identifiers)
        for field_name, identifier_type, value in (("figi", "FIGI", suggestion.figi), ("ticker", "ticker", suggestion.ticker)):
            if field_name not in accepted_fields:
                continue
            if not value:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"Ausgewähltes Vorschlagsfeld {field_name} ist leer")
            identifiers = [item for item in identifiers
                           if not (item.provider == "openfigi" and item.identifier_type == identifier_type)]
            identifiers.append(InstrumentIdentifier("openfigi", identifier_type, context, value))
        value = InstrumentInput(
            suggestion.name if "name" in accepted_fields else current.name,
            suggestion.asset_type if "asset_type" in accepted_fields and suggestion.asset_type else current.asset_type,
            current.isin, current.wkn, current.instrument_id, tuple(identifiers),
        )
        if "asset_type" in accepted_fields and suggestion.asset_type is None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "OpenFIGI-Instrumentart ist nicht eindeutig und kann nicht übernommen werden")
        return self.store.save_instrument(value, expected_revision)

    def get_instrument(self, instrument_id: str):
        return self.store.get_instrument(instrument_id)

    def save_instrument(self, value, expected_revision=None):
        return self.store.save_instrument(value, expected_revision)

    def save_fund_characteristic(self, value):
        return self.store.save_fund_characteristic(value)

    def get_fund_characteristic(self, instrument_id: str, as_of):
        return self.store.get_fund_characteristic(instrument_id, as_of)

    def apply_capital_action(self, value, expected_data_revision=None):
        return self.store.apply_capital_action(value, expected_data_revision)

    def check_integrity(self):
        return self.store.check_integrity()

    def get_opening(self, opening_id: str):
        return self.store.get_opening(opening_id)

    def record_opening(self, value):
        return self.store.record_opening(value)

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

    def _attach_report_balance_chain(self, items, documents, current_import_id):
        """Fügt Abschnittsreports den letzten früheren Abschluss desselben Kontos als reine Prüfung bei."""
        connection = self.store.connect()
        try:
            rows = connection.execute(
                "SELECT p.import_id,p.normalized_preview_json FROM import_previews p "
                "JOIN imports i ON i.import_id=p.import_id WHERE i.status='committed' AND p.import_id<>?",
                (current_import_id,),
            ).fetchall()
        finally:
            connection.close()
        history = {}
        for row in rows:
            try:
                prior = decode_preview(row["normalized_preview_json"])
            except (KeyError, TypeError, ValueError):
                continue
            for item in prior.items:
                for movement in item.movements:
                    if (movement.movement_type == "cash" and movement.report_section_id and movement.account_id
                            and movement.section_closing_date and movement.section_closing_balance and movement.section_currency):
                        key = (movement.account_id, movement.section_currency)
                        history.setdefault(key, []).append((movement.section_closing_date,
                                                            movement.section_closing_balance, row["import_id"]))
            for document in prior.documents:
                for section in document.account_sections:
                    if section.account_id and section.closing_date and section.closing_balance and section.currency:
                        history.setdefault((section.account_id, section.currency), []).append(
                            (section.closing_date, section.closing_balance, row["import_id"]))
        updated_items = []
        for item in items:
            updated_movements = []
            for movement in item.movements:
                if (movement.movement_type != "cash" or not movement.report_section_id or not movement.account_id
                        or not movement.section_opening_date or not movement.section_opening_balance or not movement.section_currency):
                    updated_movements.append(movement)
                    continue
                earlier = [entry for entry in history.get((movement.account_id, movement.section_currency), ())
                           if entry[0] < movement.section_opening_date]
                if not earlier:
                    updated_movements.append(replace(movement, section_chain_status="unknown",
                                                     section_chain_message="Kein früherer zugeordneter Kontoabschnitt zum Abgleich vorhanden."))
                    continue
                previous_date, previous_balance, _source_import = max(earlier, key=lambda entry: entry[0])
                matched = Decimal(previous_balance.text) == Decimal(movement.section_opening_balance.text)
                has_gap = movement.section_opening_date - previous_date > timedelta(days=1)
                status = "mismatch" if not matched else ("gap" if has_gap else "matched")
                message = ("Alter Saldo stimmt mit dem vorherigen Abschnittsabschluss überein."
                           if matched else "Alter Saldo weicht vom vorherigen Abschnittsabschluss ab.")
                if has_gap:
                    message += f" Zeitraumlücke zwischen {previous_date.isoformat()} und {movement.section_opening_date.isoformat()}."
                updated_movements.append(replace(movement, section_previous_closing_date=previous_date,
                                                 section_previous_closing_balance=previous_balance,
                                                 section_chain_status=status, section_chain_message=message))
            updated_items.append(replace(item, movements=tuple(updated_movements)))
        updated_documents = []
        for document in documents:
            sections = []
            for section in document.account_sections:
                if not (section.account_id and section.opening_date and section.opening_balance and section.currency):
                    sections.append(section)
                    continue
                earlier = [entry for entry in history.get((section.account_id, section.currency), ())
                           if entry[0] < section.opening_date]
                if not earlier:
                    sections.append(replace(section, chain_status="unknown",
                                            chain_message="Kein früherer zugeordneter Kontoabschnitt zum Abgleich vorhanden."))
                    continue
                previous_date, previous_balance, _source_import = max(earlier, key=lambda entry: entry[0])
                matched = Decimal(previous_balance.text) == Decimal(section.opening_balance.text)
                has_gap = section.opening_date - previous_date > timedelta(days=1)
                status = "mismatch" if not matched else ("gap" if has_gap else "matched")
                message = ("Alter Saldo stimmt mit dem vorherigen Abschnittsabschluss überein."
                           if matched else "Alter Saldo weicht vom vorherigen Abschnittsabschluss ab.")
                if has_gap:
                    message += f" Zeitraumlücke zwischen {previous_date.isoformat()} und {section.opening_date.isoformat()}."
                sections.append(replace(section, previous_closing_date=previous_date,
                                        previous_closing_balance=previous_balance, chain_status=status,
                                        chain_message=message))
            updated_documents.append(replace(document, account_sections=tuple(sections)))
        return tuple(updated_items), tuple(updated_documents)

    def get_import_review_state(self, import_id: str) -> ImportReviewState:
        preview = self.get_import_preview(import_id)
        guard = self.store.load_import_review_guard(import_id)
        commit_blocker_code = None
        commit_blocker_message = None
        if guard is None or guard["import_status"] != "preview":
            commit_blocker_code = "IMPORT_NOT_READY"
            commit_blocker_message = "Dieser Import ist nicht mehr übernahmebereit"
        elif (guard["preview_revision"] != preview.revision or guard["preview_data_revision"] != preview.data_revision
              or guard["current_data_revision"] != preview.data_revision):
            commit_blocker_code = "STALE_REVISION"
            commit_blocker_message = "Vorschau oder Datenbestand hat sich geändert; Importvorschau bitte neu erstellen"
        latest = {}
        for recorded in preview.decisions:
            if recorded.candidate_id in latest:
                continue
            if recorded.preview_revision <= preview.revision:
                latest[recorded.candidate_id] = recorded
        states = []
        for item in preview.items:
            saved = latest.get(item.candidate_id)
            decision_stale = saved is not None and saved.candidate_revision != item.revision
            decision = saved.decision.decision if saved and not decision_stale else None
            target_error = None
            try:
                self.store.validate_import_candidate_targets(item)
            except ApplicationError as error:
                target_error = error
            target_valid = target_error is None
            dividend_reversal = self.store._is_dividend_reversal_candidate(item)
            reversal_targets = self.store.dividend_reversal_targets(item) if dividend_reversal else ()
            automatic_action, automatic_target = (self.store.preview_auto_action(item)
                                                   if target_valid and not decision_stale and commit_blocker_code is None
                                                   else (None, None))
            terminal = item.review_status in {"information", "error", "duplicate_file"}
            released_candidate = self.store._is_released_booking_candidate(item)
            allowed = []
            if terminal:
                allowed.append("ignore")
            elif dividend_reversal:
                allowed.append("ignore")
                if reversal_targets:
                    allowed.append("link")
            else:
                allowed.append("ignore")
                snapshot_ready = (item.report_snapshot is not None and item.report_snapshot.complete
                                  and bool(item.report_snapshot.depot_account_id and item.report_snapshot.as_of and item.report_snapshot.positions)
                                  and (item.plugin_id, item.handler_id) == ("comdirect.finanzreport", "finanzreport")
                                  and all(position.instrument_id and position.quantity and Decimal(position.quantity.text) >= 0
                                          for position in item.report_snapshot.positions))
                date_ready = snapshot_ready or any(value.value is not None for value in item.dates) or any(
                    movement.date is not None for movement in item.movements)
                sale_quantity_valid = True
                try:
                    self.store._validate_comdirect_sale_quantity(item)
                except ApplicationError:
                    sale_quantity_valid = False
                snapshot_accept = snapshot_ready and target_valid and released_candidate
                ordinary_accept = (snapshot_accept or
                                   (item.review_status == "complete_candidate" and not item.missing_fields and
                                    not item.conflicts and date_ready and sale_quantity_valid and target_valid
                                    and released_candidate and (item.report_snapshot is None or snapshot_ready)))
                commit_complete_candidate = (item.review_status == "complete_candidate" and not item.missing_fields
                                             and date_ready and sale_quantity_valid and target_valid
                                             and released_candidate and (item.report_snapshot is None or snapshot_ready))
                if ordinary_accept:
                    allowed.append("accept")
                if target_valid and date_ready and self.store._can_accept_unmatched_finanzreport(item):
                    allowed.append("accept_unmatched")
                elif target_valid and date_ready and self.store._can_accept_unreferenced_comdirect_income(item):
                    allowed.append("accept")
                link_targets = tuple(dict.fromkeys(value.related_event_id for value in item.conflicts
                                                   if value.related_event_id and value.code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT}))
                valid_link_targets = set()
                if released_candidate and link_targets and all(value.related_event_id and value.code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT}
                                        for value in item.conflicts):
                    for target_id in link_targets:
                        complete_link_target = (item.report_snapshot is None and commit_complete_candidate
                                                and self.store.can_link_candidate(item, target_id, import_id))
                        if complete_link_target or self.store.can_link_incomplete_candidate(item, target_id):
                            valid_link_targets.add(target_id)
                    if valid_link_targets:
                        allowed.append("link")
                if any(movement.account_id is None for movement in item.movements):
                    allowed.append("assign_account")
            if decision == "ignore":
                resolved = True
            elif decision == "accept":
                resolved = "accept" in allowed
            elif decision == "accept_unmatched":
                resolved = "accept_unmatched" in allowed
            elif decision == "link":
                selected_target = saved.decision.target_id if saved else None
                if dividend_reversal:
                    related_target = saved.decision.related_event_id if saved else None
                    resolved = any(value.original_event_id == selected_target and value.cash_event_id == related_target
                                   for value in reversal_targets) and "link" in allowed
                else:
                    resolved = selected_target in valid_link_targets and "link" in allowed
            elif decision == "assign_account":
                # Kontozuordnung löst nur diese Teilentscheidung; eine Übernahmeentscheidung bleibt erforderlich.
                resolved = False
            else:
                resolved = terminal or automatic_action is not None
            if terminal:
                group = "info"
            elif resolved:
                group = "done"
            elif automatic_action:
                group = "auto"
            else:
                group = "action"
            blocker_code = ("STALE_REVISION" if decision_stale else
                            None if released_candidate or dividend_reversal else "HANDLER_NOT_RELEASED")
            blocker_message = ("Kandidatenentscheidung gehört zu einer älteren Kandidatenrevision; bitte erneut entscheiden"
                               if decision_stale else
                               "Für diesen Parserhandler und Vorgangstyp ist noch kein sicherer V10-Übernahmepfad implementiert"
                               if not released_candidate and not dividend_reversal else (item.missing_fields[0] if item.missing_fields else None))
            if dividend_reversal and not (decision == "ignore" or (decision == "link" and resolved)):
                blocker_code = "REVERSAL_LINK_REQUIRED" if reversal_targets else "REVERSAL_TARGETS_MISSING"
                blocker_message = ("Originalgutschrift und tatsächliche Kontobelastung auswählen"
                                   if reversal_targets else "Keine passende Originalgutschrift mit tatsächlicher Kontobelastung gefunden")
            if blocker_code is None and commit_blocker_code == "STALE_REVISION":
                blocker_code = commit_blocker_code
                blocker_message = commit_blocker_message
            if blocker_code is None and target_error is not None:
                target_message = target_error.message.casefold()
                if "buchungsdatum" in target_message:
                    blocker_code = "BOOKING_DATE_MISSING"
                elif "instrumentzuordnung" in target_message:
                    blocker_code = "INSTRUMENT_UNRESOLVED"
                elif "bewegung" in target_message or "betrag" in target_message or "währung" in target_message:
                    blocker_code = "POSITION_MISSING"
                else:
                    blocker_code = "ACCOUNT_TARGET_INVALID"
                blocker_message = target_error.message
            if blocker_code is None and item.conflicts:
                blocker_code = item.conflicts[0].code.value
                blocker_message = item.conflicts[0].message
            if blocker_code is None:
                blocker_code = next(iter(item.missing_codes), None)
            if blocker_code is None and item.missing_fields:
                blocker_code = "UNKNOWN"
            if blocker_code is None and item.warnings:
                blocker_code = item.warnings[0].code
                blocker_message = item.warnings[0].message
            states.append(CandidateReviewState(
                item.candidate_id, item.revision, decision, tuple(dict.fromkeys(allowed)),
                automatic_action, automatic_target, blocker_code, blocker_message, resolved, group,
                "accept" in allowed, "accept_unmatched" in allowed,
            ))
        if commit_blocker_code == "STALE_REVISION":
            states = [replace(
                state, automatic_action=None, automatic_target_id=None, blocker_code=commit_blocker_code,
                blocker_message=commit_blocker_message, resolved=False, group="action",
                allowed_actions=(), bulk_acceptable=False, bulk_unmatched=False,
            ) if state.group != "info" else state for state in states]
        elif commit_blocker_code == "IMPORT_NOT_READY":
            already_committed = guard is not None and guard["import_status"] == "committed"
            states = [replace(
                state, automatic_action=None, automatic_target_id=None, blocker_code=commit_blocker_code,
                blocker_message=commit_blocker_message, resolved=already_committed,
                group="done" if already_committed else "action", allowed_actions=(),
                bulk_acceptable=False, bulk_unmatched=False,
            ) if state.group != "info" else state for state in states]
        commit_candidates = []
        for item, state in zip(preview.items, states):
            if not state.resolved:
                continue
            action = state.decision
            if action is None and state.automatic_action is not None:
                action = "automatic"
            if action in {"accept", "accept_unmatched", "link", "automatic"}:
                if not self.store._is_dividend_reversal_candidate(item):
                    commit_candidates.append(item)
        duplicate_reference_candidates = self.store._duplicate_import_bank_reference_candidates(commit_candidates)
        if duplicate_reference_candidates:
            duplicate_notice = "Mehrere ausgewählte Belege teilen dieselbe sichere Bankreferenz"
            states = [replace(
                state, automatic_action=None, automatic_target_id=None, blocker_code="POSSIBLE_DUPLICATE",
                blocker_message=duplicate_notice, resolved=False, group="action",
                bulk_acceptable=False, bulk_unmatched=False,
            ) if state.candidate_id in duplicate_reference_candidates else state for state in states]
        if commit_blocker_code is None:
            stale_candidate = next((state for state in states if state.blocker_code == "STALE_REVISION"), None)
            if stale_candidate is not None:
                commit_blocker_code = stale_candidate.blocker_code
                commit_blocker_message = stale_candidate.blocker_message
        active = tuple(item for item in preview.items if item.review_status not in {"information", "error", "duplicate_file"})
        unresolved = sum(not state.resolved for state in states)
        undecided = sum(state.decision is None and state.automatic_action is None
                        for state, item in zip(states, preview.items) if item.review_status not in {"information", "error", "duplicate_file"})
        auto_accept = sum(state.automatic_action == "create" for state in states)
        pending = sum(state.group == "action" for state in states)
        return ImportReviewState(
            preview.import_id, preview.revision, tuple(states), len(active),
            sum(movement.movement_type == "cash" for item in active for movement in item.movements),
            sum(movement.movement_type == "quantity" for item in active for movement in item.movements),
            unresolved, undecided, auto_accept, pending, unresolved == 0 and commit_blocker_code is None,
            commit_blocker_code, commit_blocker_message,
        )

    def list_dividend_reversal_targets(self, import_id: str, candidate_id: str) -> tuple[DividendReversalTarget, ...]:
        """Liefert ausdrücklich auswählbare Originalgutschrift-/Belastungspaare für ein Storno."""
        job = self.get_job_for_import(import_id)
        if job.state != "needs_review" or self.get_commit_report(import_id) is not None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Stornoziele gibt es nur für einen offenen Import")
        preview = self.get_import_preview(import_id)
        item = next((value for value in preview.items if value.candidate_id == candidate_id), None)
        if item is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Stornokandidat nicht gefunden")
        return self.store.dividend_reversal_targets(item)

    def assign_depot_number(self, import_id: str, candidate_id: str, account_id: str, expected_revision: int):
        """Speichert eine aus dem aktuellen Beleg belegte Depotnummer am gewählten Depot."""
        job = self.get_job_for_import(import_id)
        if job.state != "needs_review" or self.get_commit_report(import_id) is not None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Depotnummer kann nur einem offenen Import zugeordnet werden")
        preview = self.get_import_preview(import_id)
        item = next((value for value in preview.items if value.candidate_id == candidate_id), None)
        if item is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Vorschaukandidat nicht gefunden")
        number = None
        if item.report_snapshot is not None and not item.report_snapshot.depot_account_id:
            number = item.report_snapshot.depot_number
        if number is None:
            number = next((movement.account_reference for movement in item.movements
                           if movement.movement_type == "quantity" and not movement.account_id and movement.account_reference), None)
        context = {"user.comdirect-ertraege": "comdirect", "comdirect.finanzreport": "comdirect"}.get(item.plugin_id or "")
        if not number or not context:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Dieser Kandidat enthält keine zuordenbare Depotnummer mit Bankkontext")
        account = self.get_account(account_id)
        if account.kind != "position" or account.subtype != "depot" or not account.active:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur aktive Depots sind auswählbar")
        if account.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Depot-Revision ist veraltet")
        owners = self.find_accounts_by_identifier("depot_number", context, number)
        if any(owner != account_id for owner in owners):
            raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Diese Depotnummer gehört bereits zu einem anderen Konto")
        if account_id in owners:
            return account
        identifier = AccountIdentifier("depot_number", context, number)
        updated = AccountInput(account.name, account.kind, account.subtype, account.institution, account.currency,
                              account.reference_account_id, account.account_id,
                              tuple(dict.fromkeys((*account.identifiers, identifier))))
        return self.save_account(updated, expected_revision)

    def assign_report_section(self, import_id: str, candidate_id: str, account_id: str, expected_revision: int):
        """Merkt einen belegten Kontoabschnitt eines historischen Finanzreports („<Stammnummer>/<Abschnitt>“) am Geldkonto."""
        job = self.get_job_for_import(import_id)
        if job.state != "needs_review" or self.get_commit_report(import_id) is not None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kontoabschnitt kann nur in einem offenen Import zugeordnet werden")
        item = next((value for value in self.get_import_preview(import_id).items if value.candidate_id == candidate_id), None)
        if item is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Vorschaukandidat nicht gefunden")
        movement = next((value for value in item.movements if value.movement_type == "cash" and value.report_section
                         and value.account_context and value.account_assignment == "unresolved"), None)
        if movement is None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Dieser Kandidat enthält keinen offenen Kontoabschnitt mit Bankkontext")
        account = self.get_account(account_id)
        if account.kind != "cash":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ein Kontoabschnitt kann nur einem Geldkonto zugeordnet werden")
        if account.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
        owners = self.find_accounts_by_identifier("report_section", movement.account_context, movement.report_section)
        if any(owner != account_id for owner in owners):
            raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Dieser Kontoabschnitt ist bereits einem anderen Konto zugeordnet")
        if account_id in owners:
            return account
        identifier = AccountIdentifier("report_section", movement.account_context, movement.report_section)
        updated = AccountInput(account.name, account.kind, account.subtype, account.institution, account.currency,
                              account.reference_account_id, account.account_id,
                              tuple(dict.fromkeys((*account.identifiers, identifier))))
        return self.save_account(updated, expected_revision)

    def resolve_import_item(self, import_id: str, decision: ConflictDecision, expected_revision: int) -> ImportPreview:
        preview = self.get_import_preview(import_id)
        if not self.store.validate_review_generation(import_id, expected_revision):
            raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau-Revision ist veraltet")
        candidate = next((item for item in preview.items if item.candidate_id == decision.candidate_id), None)
        if candidate is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Vorschaukandidat nicht gefunden")
        if candidate.revision != decision.candidate_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Kandidatenrevision ist veraltet")
        if self.store._is_dividend_reversal_candidate(candidate):
            if decision.decision not in {"ignore", "link"}:
                raise ApplicationError(ErrorCode.UNSUPPORTED_DOCUMENT, "Ein Dividendenstorno kann nur mit einer bestätigten Gutschrift und Kontobelastung verknüpft werden")
            if decision.decision == "link":
                targets = self.store.dividend_reversal_targets(candidate)
                if not any(target.original_event_id == decision.target_id
                           and target.cash_event_id == decision.related_event_id for target in targets):
                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Gewählte Stornoziele sind nicht mehr belegbar oder passen nicht zusammen")
            elif decision.related_event_id is not None:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ignorieren benötigt keine Stornoziele")
        if decision.decision == "assign_account":
            if not decision.account_id or not self.store.account_exists(decision.account_id):
                raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT, "Zielkonto unbekannt")
            remaining_missing = tuple(value for value in candidate.missing_fields if "Kontozuordnung" not in value and "Konto" not in value)
            assigned = replace(candidate, movements=tuple(replace(value, account_id=decision.account_id, account_assignment="user_hint") if value.account_id is None else value for value in candidate.movements),
                               missing_fields=remaining_missing,
                               missing_codes=tuple(value for value in candidate.missing_codes if value != "ACCOUNT_UNASSIGNED"))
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
                                                            "candidate_revision": decision.candidate_revision,
                                                            "related_event_id": decision.related_event_id}, sort_keys=True),
                                                preview_json=encode_preview(normalized))
            except (TypeError, sqlite3.Error, ValueError) as error:
                raise ApplicationError(ErrorCode.STORAGE_ERROR, "Kontozuordnung konnte nicht gespeichert werden") from error
            return self.get_import_preview(import_id)
        try:
            self.store.save_review_decision(import_id, decision.candidate_id, expected_revision, decision.candidate_revision,
                                            json.dumps({"candidate_id": decision.candidate_id, "decision": decision.decision,
                                                        "target_id": decision.target_id, "account_id": decision.account_id,
                                                        "candidate_revision": decision.candidate_revision,
                                                        "related_event_id": decision.related_event_id}, sort_keys=True))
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

    def list_possible_duplicate_transactions(self, cursor=None, limit=100):
        return self.store.list_possible_duplicate_transactions(cursor, limit)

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

    def clear_cash_flow_classification(self, value):
        return self.store.clear_cash_flow_classification(value)

    def get_transfer_confirmation_summary(self):
        return self.store.get_transfer_confirmation_summary()

    def clear_all_transfer_confirmations(self, expected_data_revision):
        return self.store.clear_all_transfer_confirmations(expected_data_revision)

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

    def get_overview(self, as_of, account_ids=(), *, include_zero=True):
        """Liefert Bestände über den Anwendungsadapter aus dem persistenten Index."""
        return self.store.get_overview(as_of, account_ids, include_zero=include_zero)

    def get_depot_holdings(self, as_of, account_ids=()):
        """Liefert Bankbestand, Fortschreibung und Herkunft der Depotpositionen."""
        return self.store.get_depot_holdings(as_of, account_ids)

    def get_depot_activity(self, account_id, instrument_id, as_of, date_from=None):
        """Liefert belegte Erträge, Steuern und Gebühren je Depotposition."""
        return self.store.get_depot_activity(account_id, instrument_id, as_of, date_from)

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
            prepared_items, prepared_documents = self._attach_report_balance_chain(
                tuple(self._classify_candidates(items, job.import_id)), tuple(results), job.import_id)
            preview = ImportPreview(final.import_id, 1, self._data_revision(), prepared_items, prepared_documents)
            self.store.save_import_progress(final, tuple(results), encode_preview(preview), preview.data_revision)

    @staticmethod
    def _duplicate_text_key(value):
        if not isinstance(value, str) or not value.strip():
            return None
        return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()

    @classmethod
    def _duplicate_metadata_diff(cls, item, reference, counterparty, purpose):
        references = dict(item.references)
        candidate_reference = references.get("bank_reference")
        if (references.get("bank_reference_status") == "RECOGNIZED" and candidate_reference
                and reference and candidate_reference != reference):
            return True
        for field, stored_value in (("counterparty", counterparty), ("purpose", purpose)):
            candidate_value = cls._duplicate_text_key(getattr(item, field))
            stored_value = cls._duplicate_text_key(stored_value)
            if candidate_value is not None and stored_value is not None and candidate_value != stored_value:
                return True
        return False

    @classmethod
    def _duplicate_candidates_differ(cls, first, second):
        first_refs = dict(first.references)
        second_refs = dict(second.references)
        first_reference = first_refs.get("bank_reference")
        second_reference = second_refs.get("bank_reference")
        if (first_refs.get("bank_reference_status") == second_refs.get("bank_reference_status") == "RECOGNIZED"
                and first_reference and second_reference and first_reference != second_reference):
            return True
        for field in ("counterparty", "purpose"):
            left = cls._duplicate_text_key(getattr(first, field))
            right = cls._duplicate_text_key(getattr(second, field))
            if left is not None and right is not None and left != right:
                return True
        return False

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
                    rows = connection.execute("SELECT event_id,kind,bank_reference,counterparty,purpose FROM events WHERE reference_context=? AND bank_reference=?", (key[0], key[1])).fetchall()
                    if rows and (item.plugin_id, item.handler_id, item.kind) == ("comdirect.finanzreport", "finanzreport", "CASH_BOOKING") and len(item.movements) == 1:
                        movement = item.movements[0]
                        if movement.movement_type == "cash" and movement.amount and movement.currency and movement.date:
                            relevant = []
                            for row in rows:
                                exact = connection.execute(
                                    "SELECT 1 FROM positions p JOIN events e ON e.event_id=p.event_id "
                                    "WHERE e.event_id=? AND p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                                    "AND e.booking_date=? LIMIT 1",
                                    (row["event_id"], movement.account_id, movement.currency, movement.amount.text,
                                     movement.date.isoformat()),
                                ).fetchone()
                                if exact and row["kind"] == "CASH_BOOKING" and self._duplicate_metadata_diff(
                                        item, row["bank_reference"], row["counterparty"], row["purpose"]):
                                    continue
                                relevant.append(row)
                            rows = tuple(relevant)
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
                            "SELECT DISTINCT e.event_id,e.kind,e.bank_reference,e.counterparty,e.purpose FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                            "AND e.booking_date=? ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.amount.text, movement.date.isoformat()),
                        ).fetchall()
                        amount_mismatches = ()
                        if not rows:
                            amount_mismatches = connection.execute(
                                "SELECT DISTINCT e.event_id FROM positions p JOIN events e ON e.event_id=p.event_id "
                                "JOIN event_documents ed ON ed.event_id=e.event_id "
                                "JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                                "WHERE p.account_id=? AND p.currency=? AND p.instrument_id IS NULL AND p.amount_decimal IS NOT NULL "
                                "AND p.effective_date=? AND e.kind='CASH_BOOKING' AND p.amount_decimal<>? COLLATE PORTMAN_DECIMAL "
                                "AND jd.plugin_id='comdirect.finanzreport' AND jd.handler_id='finanzreport' ORDER BY e.event_id",
                                (movement.account_id, movement.currency, movement.date.isoformat(), movement.amount.text),
                            ).fetchall()
                    finally:
                        connection.close()
                    if rows:
                        comparable = tuple(row for row in rows if row["kind"] != "CASH_BOOKING"
                                           or not self._duplicate_metadata_diff(item, row["bank_reference"], row["counterparty"], row["purpose"]))
                        eligible = tuple(row for row in comparable if row["kind"] in {"CASH_BOOKING", "BUY", "SELL", "REDEMPTION", "DIVIDEND"})
                        ineligible = tuple(row for row in comparable if row["kind"] not in {"CASH_BOOKING", "BUY", "SELL", "REDEMPTION", "DIVIDEND"})
                        if eligible:
                            conflicts = tuple(Conflict(
                                ErrorCode.POSSIBLE_DUPLICATE,
                                "Gleiche belegte Geldbewegung im eindeutigen Konto gefunden; Zweitbeleg vor Übernahme ausdrücklich prüfen",
                                item.candidate_id, row["event_id"],
                            ) for row in eligible)
                        elif ineligible:
                            conflicts = (Conflict(
                                ErrorCode.POSSIBLE_DUPLICATE,
                                "Gleiche Konto-/Währungs-/Betrags-/Datumsposition gefunden; keine sichere Zweitbelegzuordnung",
                                item.candidate_id,
                            ),)
                        else:
                            conflicts = ()
                        if conflicts:
                            result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, *conflicts)))
                            continue
                    connection = self.store.connect()
                    try:
                        amount_mismatches = connection.execute(
                            "SELECT DISTINCT e.event_id FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.instrument_id IS NULL AND p.amount_decimal IS NOT NULL "
                            "AND p.effective_date=? AND p.amount_decimal<>? COLLATE PORTMAN_DECIMAL "
                            "AND e.kind IN ('BUY','SELL','REDEMPTION','DIVIDEND','INTEREST','DISTRIBUTION','INCOME') "
                            "AND EXISTS (SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                            "WHERE ed.event_id=e.event_id AND jd.plugin_id='user.comdirect-ertraege' "
                            "AND jd.handler_id IN ('wertpapierkauf','wertpapierverkauf','einloesung','dividendengutschrift','ertragsgutschrift')) "
                            "ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.date.isoformat(), movement.amount.text),
                        ).fetchall()
                    finally:
                        connection.close()
                    if amount_mismatches:
                        conflicts = tuple(Conflict(
                            ErrorCode.SOURCE_CONFLICT,
                            "Mögliche vorhandene comdirect-Buchung am selben Tag, aber mit abweichendem Betrag; keine zweite Buchung anlegen, Abweichung prüfen.",
                            item.candidate_id, row["event_id"],
                        ) for row in amount_mismatches)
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
                            ErrorCode.SOURCE_CONFLICT,
                            "Möglicher Treffer mit gleichem Konto, gleicher Währung und gleichem Betrag, aber abweichendem Datum; bitte fachlich prüfen. Keine automatische Zuordnung oder Neuanlage.",
                            item.candidate_id, row["event_id"],
                        ) for row in nearby)
                        result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, *conflicts)))
                        continue
                    no_match_warnings = (*item.warnings, PreviewIssue(
                        "FINANZREPORT_NO_MATCH", "WARNING", "Kein Treffer: keine gleiche oder mögliche bestehende Geldbewegung gefunden; bei vollständigen Pflichtangaben legt V10 beim Commit eine neue Buchung an.",
                    ))
                    if (item.plugin_id, item.handler_id, item.kind) == ("comdirect.finanzreport", "finanzreport", "CASH_BOOKING") \
                            and (item.instrument_ids or item.instrument_resolution != "not_applicable"):
                        no_match_warnings += (PreviewIssue(
                            "FINANZREPORT_TRADE_NOTE_MISSING", "WARNING",
                            "Wertpapierangabe im Finanzreport ohne passende Wertpapierabrechnung; nur die tatsächliche Geldbewegung wurde gebucht, eine Stückbewegung wurde nicht abgeleitet.",
                        ),)
                    result.append(replace(item, warnings=no_match_warnings))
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
                            "SELECT DISTINCT e.event_id,e.bank_reference,e.counterparty,e.purpose,EXISTS ("
                            "SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                            "WHERE ed.event_id=e.event_id AND jd.plugin_id='comdirect.finanzreport' AND jd.handler_id='finanzreport') report_source "
                            "FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                            "AND e.booking_date=? ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.amount.text, movement.date.isoformat()),
                        ).fetchall()
                        exact_matches = tuple(row for row in exact if row["report_source"] or not self._duplicate_metadata_diff(
                            item, row["bank_reference"], row["counterparty"], row["purpose"]))
                        if exact_matches:
                            conflicts = tuple(Conflict(
                                ErrorCode.POSSIBLE_DUPLICATE,
                                "Möglicher Treffer: gleiche tatsächliche Geldbewegung am selben Buchungstag; vor Übernahme prüfen.",
                                item.candidate_id, row["event_id"],
                            ) for row in exact_matches)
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
                        amount_mismatches = ()
                        if not rows:
                            amount_mismatches = connection.execute(
                                "SELECT DISTINCT e.event_id FROM positions p JOIN events e ON e.event_id=p.event_id "
                                "JOIN event_documents ed ON ed.event_id=e.event_id "
                                "JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                                "WHERE p.account_id=? AND p.currency=? AND p.instrument_id IS NULL AND p.amount_decimal IS NOT NULL "
                                "AND p.effective_date=? AND p.amount_decimal<>? COLLATE PORTMAN_DECIMAL "
                                "AND e.kind='CASH_BOOKING' AND jd.plugin_id='comdirect.finanzreport' AND jd.handler_id='finanzreport' "
                                "ORDER BY e.event_id",
                                (movement.account_id, movement.currency, movement.date.isoformat(), movement.amount.text),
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
                    if amount_mismatches:
                        conflicts = tuple(Conflict(
                            ErrorCode.SOURCE_CONFLICT,
                            "Möglicher Finanzreport-Zweitbeleg mit abweichendem Betrag; keine zweite Buchung anlegen, Abweichung prüfen.",
                            item.candidate_id, row["event_id"],
                        ) for row in amount_mismatches)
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
            conflicting = set()
            for offset, first_index in enumerate(indices):
                for second_index in indices[offset + 1:]:
                    if not self._duplicate_candidates_differ(result[first_index], result[second_index]):
                        conflicting.update((first_index, second_index))
            for index in conflicting:
                item = result[index]
                result[index] = replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(
                    ErrorCode.POSSIBLE_DUPLICATE,
                    "Mehrere Finanzreportzeilen haben dasselbe Konto, dieselbe Währung, denselben Betrag und dasselbe Datum; Referenz/Text sind gleich oder unbekannt, bitte einzeln prüfen",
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
        enriched = []
        for item in result:
            reasons = {}
            for conflict in item.conflicts:
                if conflict.related_event_id:
                    reasons.setdefault(conflict.related_event_id, conflict.message)
            link_targets = []
            for event_id, reason in sorted(reasons.items()):
                try:
                    summary = self.store.get_transaction(event_id).summary
                except ApplicationError:
                    continue
                link_targets.append(LinkTarget(event_id, summary.kind, summary.booking_date, summary.amount,
                                               summary.currency, summary.account_ids, reason))
            enriched.append(replace(item, link_targets=tuple(link_targets)))
        result = enriched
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
