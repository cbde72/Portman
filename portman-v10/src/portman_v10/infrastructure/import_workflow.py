"""Persistenter, begrenzter Importjob ohne produktive Buchungsübernahme."""
from calendar import monthrange
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import is_dataclass, replace
import json
import logging
import re
from decimal import Decimal
from pathlib import Path
import sqlite3
from threading import Event, Lock, RLock, local
import time
from datetime import date, datetime, timedelta
import unicodedata
from uuid import uuid4

from portman_v10.application.contracts import (AssignCashFlowCategory,
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, Conflict, ConflictDecision, DocumentUpload, DocumentUploadResult,
    CandidateReviewState, ErrorCode, ONLINE_REPORT_HANDLERS, REPORT_SNAPSHOT_HANDLERS, STATEMENT_CASH_HANDLERS, TRANSACTION_DOCUMENT_KINDS, BAADER_TRADE_KINDS, ImportDocumentResult, ImportJob, ImportPage, ImportPreview, ImportReviewState, ImportStart, LinkTarget,
    DocumentAssignmentPage, DocumentAssignmentSuggestion, OverwriteReport, PreviousImport,
    ClearCashFlowClassificationInput, ExecuteRollback, RollbackSelection,
    DividendReversalTarget,
    OpenFigiLookupResult, OpenFigiSuggestion, PreviewIssue, RecordedDecision, DepotCashAccountLinkInput, InstrumentInput, InstrumentIdentifier,
    ReprocessingDocument, ReprocessingDocumentOptions, ReprocessingDocumentPage, ImportRejection,
)
from portman_v10.infrastructure.cash_movement_types import fill_cash_movement_types
from portman_v10.infrastructure.statement_crypto import HELD_COUNT, book_statement_purchases
from portman_v10.infrastructure.document_storage import DocumentStorage
from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter
from portman_v10.infrastructure.openfigi import FigiLookup
from portman_v10.infrastructure.preview_codec import decode_preview, encode_preview
from portman_v10.infrastructure.duplicate_evidence import (MANUAL_BOOKING_DAYS, NEEDS_DECISION, OWN_BOOKING, contained, covering_opening, follows_printed_opening, from_other_source,
                                                            estimated_day, is_manual_booking, manual_booking_of_another_day, mark, receipt_texts,
                                                            without_sibling_matches)
from portman_v10.infrastructure.sqlite_store import IN_DOCUMENT_DUPLICATE_MESSAGE, SQLiteStore
from portman_v10.infrastructure.result_store import ResultStore, code_version
from portman_v10.infrastructure.result_dependencies import Dependency, ResultDependencies, dependency

logger = logging.getLogger(__name__)


INCOME_TEXT_MATCH_MESSAGE = ("Originalbuchungstext der Reportbuchung nennt Betrag und Wertpapier dieser Gutschrift "
                             "(Steuerabzug höchstens 26,375 %); als Zweitbeleg zuordnen")
INCOME_REPORT_MATCH_MESSAGE = ("Originalbuchungstext dieser Reportbuchung nennt Betrag und Wertpapier einer schon gebuchten "
                               "Gutschrift (Steuerabzug höchstens 26,375 %); als Zweitbeleg zuordnen, Betrag und Tag folgen der Reportbuchung")


PENDING_REVERSAL_ORIGINAL_MESSAGE = ("Originalgutschrift liegt in diesem Import ({document}) und ist noch nicht übernommen – "
                                     "Storno jetzt ignorieren, Import übernehmen und den Storno-Beleg danach erneut einreichen")

from .online_service import OnlineServiceMixin


CLOSING_BALANCE = re.compile(r'closing_balance"\s*:\s*\{')  # belegter Abschlusssaldo in einer gespeicherten Vorschau


def _earlier_closings(history, opening: date | None, closing: date | None) -> list:
    """Frühere Abschlüsse eines Kontos. Der Alte Saldo trägt bei lückenlosen Auszügen den Tag des vorherigen Abschlusses;
    dieser zählt deshalb mit (V10-499), nicht aber ein Auszug mit demselben Abschlusstag wie der eigene."""
    if opening is None or opening == closing:
        reference = opening or closing
        return [entry for entry in history if entry[0] < reference]
    return [entry for entry in history if entry[0] <= opening]


class ImportWorkflow(OnlineServiceMixin):
    """Lokaler Adapter: Bytes ablegen, Hintergrundjob verarbeiten, Vorschau lesen."""

    def __init__(self, store: SQLiteStore, data_dir: str | Path, *, max_workers: int = 1, figi_lookup=None,
                 result_store: ResultStore | None = None):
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
        self._reparse_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="portman-v10-reparse")
        self._reparse_start = Lock()  # Prüfen und Anlegen gehören zusammen (Doppelklick)
        self._reparse_sleep = time.sleep
        self._lock = RLock()
        # Vorberechnete Ansichten (docs/Hintergrunddienst.md, Stufe 3): ohne Ablage wird wie bisher gerechnet.
        self.results = result_store
        self.serve_stale_results = False  # nur mit laufendem Hintergrund, der veraltete Ergebnisse neu rechnet
        self._result_code = code_version(result_store) if result_store is not None else ""
        self._result_local = local()
        self._precompute_running = False
        self._document_passwords: dict[str, str] = {}
        self._cancel: dict[str, Event] = {}
        self._futures: dict[str, Future] = {}
        self.storage.cleanup_deletion_outbox()
        self.store.mark_interrupted_import_jobs()
        self.store.repair_stale_balance_index()

    def begin_page_reads(self) -> None:
        """Beginn eines lesenden Seitenaufrufs: Bis ``end_page_reads`` im selben Thread teilen sich die Abfragen Verbindungen."""
        self.store.connection_reuse.begin()

    def end_page_reads(self) -> None:
        self.store.connection_reuse.end()

    def upload_document(self, upload: DocumentUpload) -> DocumentUploadResult:
        document, duplicate = self.storage.add(upload)
        with self._lock:
            if upload.password:
                self._document_passwords[document.document_id] = upload.password
            else:
                self._document_passwords.pop(document.document_id, None)
        return DocumentUploadResult(document, duplicate)

    def find_document_by_sha256(self, digest: str):
        """Gespeichertes Dokument mit genau diesem Inhalt oder None (Ordnerlauf: bekannte Belege überspringen)."""
        try:
            return self.store.find_document_by_hash(digest)
        except (sqlite3.Error, OSError) as error:
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Dokumentmetadaten sind nicht lesbar") from error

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
            self.store.create_import_job(job, document_ids, value.account_hint, self.parser.package_version, self.parser.api_version, self.parser.schema_version,
                                         dict(value.source_folders))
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

    def find_instruments_by_identifier(self, kind: str, context: str, value: str):
        """Instrument-IDs mit genau dieser Kennung (z. B. ISIN/standard); für Dublettenhinweise der Oberfläche."""
        return self.store.match_instrument_identifier(kind, context, value)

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

    def deactivate_account(self, account_id: str, expected_revision: int, closing_date=None, target_account_id=None):
        return self.store.deactivate_account(account_id, expected_revision, closing_date, target_account_id)

    def activate_account(self, account_id: str, expected_revision: int):
        return self.store.activate_account(account_id, expected_revision)

    def set_account_total_inclusion(self, account_id: str, expected_revision: int, include: bool):
        return self.store.set_account_total_inclusion(account_id, expected_revision, include)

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

    def online_lookup_enabled(self) -> bool:
        """Ob der Komponierer einen aktivierten OpenFIGI-Client übergeben hat (sonst bleibt alles offline)."""
        return bool(self.figi_lookup.enabled)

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

    def get_instruments(self, instrument_ids: tuple[str, ...]):
        return self.store.get_instruments(instrument_ids)

    def confirm_instrument_review(self, instrument_id: str, expected_revision: int):
        return self.store.confirm_instrument_review(instrument_id, expected_revision)

    def save_instrument(self, value, expected_revision=None):
        return self.store.save_instrument(value, expected_revision)

    def save_fund_characteristic(self, value):
        return self.store.save_fund_characteristic(value)

    def get_fund_characteristic(self, instrument_id: str, as_of):
        return self.store.get_fund_characteristic(instrument_id, as_of)

    def suggest_fund_characteristic(self, instrument_id: str, as_of):
        return self.store.suggest_fund_characteristic(instrument_id, as_of)

    def save_base_rate(self, value):
        return self.store.save_base_rate(value)

    def list_base_rates(self):
        return self.store.list_base_rates()

    def recalculate_advance_tax(self, tax_year: int):
        return self.store.recalculate_advance_tax(tax_year)

    def forecast_advance_tax(self, as_of):
        return self._stored("vorabpauschale", (as_of,), lambda: self.store.forecast_advance_tax(as_of))

    def apply_capital_action(self, value):
        # Die erwartete Datenrevision steckt in CapitalActionInput (vorher zweites Argument → TypeError im Store).
        return self.store.apply_capital_action(value)

    def list_capital_actions(self, account_id=None):
        return self.store.list_capital_actions(account_id)

    def revert_capital_action(self, event_id, expected_data_revision):
        return self.store.revert_capital_action(event_id, expected_data_revision)

    def suggest_capital_actions(self, account_id):
        return self.store.suggest_capital_actions(account_id)

    def list_open_document_capital_actions(self, account_id):
        return self.store.list_open_document_capital_actions(account_id)

    def check_integrity(self):
        return self.store.check_integrity()

    def get_opening(self, opening_id: str):
        return self.store.get_opening(opening_id)

    def record_opening(self, value):
        return self.store.record_opening(value)

    def delete_opening(self, opening_id, expected_data_revision):
        return self.store.delete_opening(opening_id, expected_data_revision)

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
        # Ältere Onlinevorschauen können die ING-Platzhalterreferenz 0 noch als sichere Referenz enthalten.
        from portman_v10.application.online_banking import online_bank_reference
        normalized_items = []
        for item in preview.items:
            references = dict(item.references)
            reported = references.get("bank_reference")
            if ((item.plugin_id or "").startswith("online.") and item.kind == "CASH_BOOKING"
                    and reported and not online_bank_reference(reported)):
                references.update(bank_reference=None, bank_reference_status="UNKNOWN",
                                  online_reported_bank_reference=reported)
                item = replace(item, references=tuple(references.items()))
            normalized_items.append(item)
        preview = replace(preview, items=tuple(normalized_items))
        decisions = []
        for candidate_id, candidate_revision, preview_revision, decision_json in stored_decisions:
            raw = json.loads(decision_json)
            decisions.append(RecordedDecision(candidate_id, candidate_revision, preview_revision, ConflictDecision(**raw)))
        return replace(preview, decisions=tuple(decisions))

    def _attach_report_balance_chain(self, items, documents, current_import_id):
        """Fügt Abschnittsreports den letzten früheren Abschluss desselben Kontos als reine Prüfung bei."""
        # V10-389: Frühere Importe nur lesen, wenn dieser Beleg einen vergleichbaren Saldo hat, und davon nur die mit
        # demselben Konto und einem Abschlusssaldo. Vorher wurden je Beleg alle früheren Importe vollständig eingelesen.
        accounts = {movement.account_id for item in items for movement in item.movements
                    if movement.movement_type == "cash" and movement.report_section_id and movement.section_opening_balance}
        accounts |= {section.account_id for document in documents for section in document.account_sections if section.opening_balance}
        accounts.discard(None)
        if not accounts:
            return tuple(items), tuple(documents)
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
            payload = row["normalized_preview_json"]
            if not any(account_id in payload for account_id in accounts) or not CLOSING_BALANCE.search(payload):
                continue
            try:
                prior = decode_preview(payload)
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
        # Manche Banken nennen als Beginn erst den Tag der ersten Buchung; der Abstand zum letzten Abschluss ist dann keine Lücke.
        first_days = {}
        for item in items:
            for movement in item.movements:
                if movement.movement_type == "cash" and movement.report_section_id and movement.date:
                    key = (item.document_id, movement.report_section_id)
                    first_days[key] = min(first_days.get(key, movement.date), movement.date)
        updated_items = []
        for item in items:
            updated_movements = []
            for movement in item.movements:
                # 4.74: Ohne gedrucktes Saldodatum gilt der letzte Abschluss vor dem eigenen Abschluss; Lücke unbekannt.
                reference = movement.section_opening_date or movement.section_closing_date
                if (movement.movement_type != "cash" or not movement.report_section_id or not movement.account_id
                        or not reference or not movement.section_opening_balance or not movement.section_currency):
                    updated_movements.append(movement)
                    continue
                earlier = _earlier_closings(history.get((movement.account_id, movement.section_currency), ()),
                                            movement.section_opening_date, movement.section_closing_date)
                if not earlier:
                    updated_movements.append(replace(movement, section_chain_status="unknown",
                                                     section_chain_message="Kein früherer zugeordneter Kontoabschnitt zum Abgleich vorhanden."))
                    continue
                previous_date, previous_balance, _source_import = max(earlier, key=lambda entry: entry[0])
                matched = Decimal(previous_balance.text) == Decimal(movement.section_opening_balance.text)
                has_gap = (bool(movement.section_opening_date) and movement.section_opening_date - previous_date > timedelta(days=1)
                           and not (matched and movement.section_opening_date == first_days.get((item.document_id, movement.report_section_id))))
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
                reference = section.opening_date or section.closing_date
                if not (section.account_id and reference and section.opening_balance and section.currency):
                    sections.append(section)
                    continue
                earlier = _earlier_closings(history.get((section.account_id, section.currency), ()),
                                            section.opening_date, section.closing_date)
                if not earlier:
                    sections.append(replace(section, chain_status="unknown",
                                            chain_message="Kein früherer zugeordneter Kontoabschnitt zum Abgleich vorhanden."))
                    continue
                previous_date, previous_balance, _source_import = max(earlier, key=lambda entry: entry[0])
                matched = Decimal(previous_balance.text) == Decimal(section.opening_balance.text)
                has_gap = (bool(section.opening_date) and section.opening_date - previous_date > timedelta(days=1)
                           and not (matched and section.opening_date == first_days.get((document.document_id, section.section_id))))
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

    def renew_import_preview(self, import_id: str) -> ImportJob:
        """V10-389: offene Vorschau mit aktuellem Datenstand neu einlesen; weiter gültige Entscheidungen bleiben."""
        from portman_v10.infrastructure.import_renewal import renew_import_preview
        return renew_import_preview(self, import_id)

    def get_import_review_state(self, import_id: str, *, include_stale: bool = False) -> ImportReviewState:
        """``include_stale``: Einschätzung auch für eine veraltete Vorschau (nur Anzeige); übernehmbar wird sie dadurch nicht."""
        with self.store.complement_preview_session():
            return self._get_import_review_state(import_id, include_stale)

    def _get_import_review_state(self, import_id: str, include_stale: bool = False) -> ImportReviewState:
        preview = self.get_import_preview(import_id)
        guard = self.store.load_import_review_guard(import_id)
        commit_blocker_code = None
        commit_blocker_message = None
        if guard is None or guard["import_status"] != "preview":
            commit_blocker_code = "IMPORT_NOT_READY"
            commit_blocker_message = "Dieser Import ist nicht mehr übernahmebereit"
        elif (guard["preview_revision"] != preview.revision or guard["preview_data_revision"] != preview.data_revision
              or guard["current_data_revision"] != preview.data_revision
              or self._stale_balance_check_documents(preview.items, guard["current_data_revision"])):
            commit_blocker_code = "STALE_REVISION"
            commit_blocker_message = "Vorschau oder Datenbestand hat sich geändert; Importvorschau bitte neu erstellen"
        stale = (commit_blocker_code, commit_blocker_message) if include_stale and commit_blocker_code == "STALE_REVISION" else None
        if stale:
            commit_blocker_code = commit_blocker_message = None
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
            tax_information = self.store._is_tax_information_candidate(item)
            target_error = None
            try:
                if not tax_information:
                    self.store.validate_import_candidate_targets(item)
            except ApplicationError as error:
                target_error = error
            target_valid = target_error is None
            dividend_reversal = self.store._is_dividend_reversal_candidate(item)
            reversal_targets = self.store.dividend_reversal_targets(item) if dividend_reversal else ()
            tax_targets = self.store.tax_information_targets(item) if tax_information else ()
            automatic_action, automatic_target = (self.store.preview_auto_action(item, preview.items)
                                                   if target_valid and not decision_stale and commit_blocker_code is None
                                                   else (None, None))
            terminal = (item.review_status in {"information", "error", "duplicate_file"} and not tax_information)
            released_candidate = self.store._is_released_booking_candidate(item)
            secondary_document = self.store._is_secondary_document_candidate(item)
            allowed = []
            valid_link_targets = set()
            link_targets = ()
            if terminal:
                allowed.append("ignore")
            elif dividend_reversal:
                allowed.append("ignore")
                if reversal_targets:
                    allowed.append("link")
            elif tax_information and self.store.advance_tax_notice_ready(item):
                # V10-123: Vorabpauschale → Steuerinformation am Instrument (keine Buchung).
                allowed.extend(("ignore", "accept", "park"))
            elif tax_information:
                allowed.append("ignore")
                link_targets = tax_targets
                valid_link_targets = {target_id for target_id in tax_targets
                                      if self.store.can_link_tax_information(item, target_id, import_id)}
                if valid_link_targets:
                    allowed.append("link")
                allowed.append("park")
            else:
                allowed.append("ignore")
                # Übernahme verlangt einen vollständig belegten Depotbestand (commit_import); sonst nur „ignorieren“ anbieten.
                snapshot_ready = (item.report_snapshot is not None and item.report_snapshot.complete
                                  and bool(item.report_snapshot.depot_account_id and item.report_snapshot.as_of and (item.report_snapshot.positions or (item.plugin_id,item.handler_id) in ONLINE_REPORT_HANDLERS))
                                  and (item.plugin_id, item.handler_id) in REPORT_SNAPSHOT_HANDLERS
                                  and all((position.instrument_id or (position.security_id and position.security_identifier_type in {"ISIN", "WKN"}))
                                          and position.quantity and Decimal(position.quantity.text) >= 0
                                          for position in item.report_snapshot.positions))
                date_ready = snapshot_ready or any(value.value is not None for value in item.dates) or any(
                    movement.date is not None for movement in item.movements)
                sale_quantity_valid = True
                try:
                    self.store._validate_comdirect_sale_quantity(item)
                except ApplicationError:
                    sale_quantity_valid = False
                snapshot_accept = snapshot_ready and target_valid and released_candidate
                warning_only_review = (item.review_status == "needs_review" and bool(item.warnings)
                                       and all(value.severity == "WARNING" for value in item.warnings)
                                       and not item.missing_fields and not item.missing_codes
                                       and not item.conflicts and item.disposition != "conflict")
                ordinary_accept = (snapshot_accept or
                                   (item.review_status in {"complete_candidate", "needs_review"}
                                    and (item.review_status == "complete_candidate" or warning_only_review)
                                    and not item.missing_fields and
                                    not item.conflicts and date_ready and sale_quantity_valid and target_valid
                                    and released_candidate and (item.report_snapshot is None or snapshot_ready)))
                commit_complete_candidate = (item.review_status == "complete_candidate" and not item.missing_fields
                                             and date_ready and sale_quantity_valid and target_valid
                                             and released_candidate and (item.report_snapshot is None or snapshot_ready))
                if secondary_document and target_valid and self.store._can_park_document_candidate(item):
                    # V10-117: Zweitbeleg ohne sicheren Treffer wird standardmäßig offen abgelegt und später
                    # zugeordnet; eine ausdrückliche Buchung bleibt als Einzelentscheidung möglich, nie als Sammelaktion.
                    allowed.append("park")
                if ordinary_accept:
                    allowed.append("accept")
                if target_valid and date_ready and (self.store._can_accept_unmatched_finanzreport(item)
                                                    or self.store._can_accept_in_document_duplicate(item)
                                                    or automatic_action not in {"link", "ignore"} and self.store._can_accept_own_booking(item)):
                    allowed.append("accept_unmatched")
                elif target_valid and date_ready and self.store._can_accept_unreferenced_comdirect_income(item):
                    allowed.append("accept")
                link_targets = tuple(dict.fromkeys(value.related_event_id for value in item.conflicts
                                                   if value.related_event_id and value.code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT}))
                if released_candidate and link_targets and all(value.related_event_id and value.code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT}
                                        for value in item.conflicts):
                    for target_id in link_targets:
                        complete_link_target = (item.report_snapshot is None and commit_complete_candidate
                                                and (automatic_action == "link" and automatic_target == target_id
                                                     or self.store.can_link_candidate(item, target_id, import_id)))
                        if complete_link_target or self.store.can_link_incomplete_candidate(item, target_id):
                            valid_link_targets.add(target_id)
                    if valid_link_targets:
                        allowed.append("link")
                if released_candidate and any(movement.account_id is None for movement in item.movements):
                    allowed.append("assign_account")
            if decision == "ignore":
                resolved = True
            elif decision == "accept":
                resolved = "accept" in allowed
            elif decision == "accept_unmatched":
                resolved = "accept_unmatched" in allowed
            elif decision == "park":
                resolved = "park" in allowed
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
                            None if released_candidate or dividend_reversal or tax_information
                            else "HANDLER_NOT_RELEASED")
            blocker_message = ("Kandidatenentscheidung gehört zu einer älteren Kandidatenrevision; bitte erneut entscheiden"
                               if decision_stale else
                               "Für diesen Parserhandler und Vorgangstyp ist noch kein sicherer V10-Übernahmepfad implementiert"
                               if not released_candidate and not dividend_reversal and not tax_information
                               else (item.missing_fields[0] if item.missing_fields else None))
            if dividend_reversal and not (decision == "ignore" or (decision == "link" and resolved)):
                blocker_code = "REVERSAL_LINK_REQUIRED" if reversal_targets else "REVERSAL_TARGETS_MISSING"
                pending_original = None if reversal_targets else self.pending_reversal_original(preview, item)
                blocker_message = ("Originalgutschrift und tatsächliche Kontobelastung auswählen"
                                   if reversal_targets else
                                   PENDING_REVERSAL_ORIGINAL_MESSAGE.format(document=pending_original) if pending_original
                                   else "Keine passende Originalgutschrift mit tatsächlicher Kontobelastung gefunden")
            if tax_information and tax_targets and not valid_link_targets and decision not in {"ignore", "park"}:
                blocker_code = "TAX_DETAIL_CONFLICT"
                blocker_message = "Steuerdetails widersprechen einem vorhandenen Wert oder lassen sich nicht sicher zuordnen; bitte ignorieren"
            if blocker_code is None and commit_blocker_code == "STALE_REVISION":
                blocker_code = commit_blocker_code
                blocker_message = commit_blocker_message
            if blocker_code is None and target_error is not None:
                blocker_code = self._review_target_blocker_code(item, target_error)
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
                "accept" in allowed and not secondary_document
                and not any(value.code == "TRANSFER_ONE_SIDED" for value in item.warnings),
                # Gleiche Zeilen im selben Beleg nur einzeln annehmen, nie per Sammelaktion.
                "accept_unmatched" in allowed and self.store._can_accept_unmatched_finanzreport(item),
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
            if action is None and state.automatic_action not in {None, "ignore"}:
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
        if stale:
            commit_blocker_code, commit_blocker_message = stale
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

    @staticmethod
    def _review_target_blocker_code(item, error: ApplicationError) -> str:
        """Leitet den stabilen Reviewcode aus Kandidatenfakten statt Meldungstext ab."""
        if error.code == ErrorCode.UNRESOLVED_ACCOUNT:
            return "ACCOUNT_TARGET_INVALID"
        if not item.movements and item.report_snapshot is None:
            return "POSITION_MISSING"
        for movement in item.movements:
            if movement.date is None:
                return "BOOKING_DATE_MISSING"
            if movement.movement_type not in {"cash", "quantity"} or movement.amount is None:
                return "POSITION_MISSING"
            if movement.movement_type == "cash" and not movement.currency:
                return "POSITION_MISSING"
            if movement.movement_type == "quantity" and not movement.instrument_id:
                return "INSTRUMENT_UNRESOLVED"
        return "ACCOUNT_TARGET_INVALID"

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

    @staticmethod
    def pending_reversal_original(preview, item) -> str | None:
        """Belegname einer Originalgutschrift, die erst mit diesem Import zur Dividende wird.

        Nur ein Hinweis für die Meldung: gleiches Wertpapier, Konto und Währung, Betrag gleich dem Stornobetrag und
        als Zweitbeleg zu einer vorhandenen Buchung vorgeschlagen. Die Zuordnung selbst bleibt unverändert.
        """
        if item.kind != "REVERSAL":
            return None
        debits = [value for value in item.movements if value.movement_type == "cash" and value.amount is not None]
        if len(debits) != 1 or not debits[0].amount.text.startswith("-"):
            return None
        debit = debits[0]
        references = dict(item.references)
        business_day = references.get("reversal_original_business_date")
        ignored = {value.candidate_id for value in preview.decisions if value.decision.decision == "ignore"}

        def in_window(day):
            if day is None or debit.date is None:
                return False
            if business_day:
                return 0 <= (day - date.fromisoformat(business_day)).days <= 10
            return abs((day - debit.date).days) <= 3

        for other in preview.items:
            if other.candidate_id == item.candidate_id or other.kind != "DIVIDEND" or other.candidate_id in ignored:
                continue
            if set(other.instrument_ids) != set(item.instrument_ids) or not item.instrument_ids:
                continue
            if not any(value.related_event_id for value in other.conflicts):
                continue
            if any(value.movement_type == "cash" and value.amount is not None and value.amount.text == debit.amount.text[1:]
                   and value.account_id == debit.account_id and value.currency == debit.currency and in_window(value.date)
                   for value in other.movements):
                return other.document_name or other.document_id
        return None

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
        if self.store._is_tax_information_candidate(candidate):
            if decision.decision not in {"ignore", "link"}:
                raise ApplicationError(ErrorCode.UNSUPPORTED_DOCUMENT, "Steuerdetails können nur einer belegten Ertragsbuchung zugeordnet oder ignoriert werden")
            if decision.decision == "link" and (not decision.target_id or not self.store.can_link_tax_information(
                    candidate, decision.target_id, import_id)):
                raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Steuerdetails können nicht sicher an dieses Ertragsereignis ergänzt werden")
        if decision.decision == "assign_account":
            if not decision.account_id or not self.store.account_exists(decision.account_id):
                raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT, "Zielkonto unbekannt")
            if len(candidate.missing_fields) == len(candidate.missing_codes):
                remaining_fields = tuple((field, code) for field, code in zip(candidate.missing_fields, candidate.missing_codes)
                                         if code != "ACCOUNT_UNASSIGNED")
                remaining_missing = tuple(field for field, _code in remaining_fields)
                remaining_codes = tuple(code for _field, code in remaining_fields)
            else:
                # Rückwärtskompatibel für gespeicherte Vorschauen ohne positionsgleiche Sperrcodes.
                remaining_missing = tuple(value for value in candidate.missing_fields
                                           if "Kontozuordnung" not in value and "Konto" not in value)
                remaining_codes = tuple(value for value in candidate.missing_codes if value != "ACCOUNT_UNASSIGNED")
            assigned_movements = tuple(replace(value, account_id=decision.account_id, account_assignment="user_hint")
                                       if value.account_id is None else value for value in candidate.movements)
            candidate_complete = (not remaining_missing and not remaining_codes and not candidate.conflicts
                                  and all(movement.account_id or movement.movement_type not in {"cash", "quantity"}
                                          for movement in assigned_movements))
            assigned = replace(candidate, movements=assigned_movements,
                               missing_fields=remaining_missing,
                               missing_codes=remaining_codes,
                               review_status="complete_candidate" if candidate_complete else candidate.review_status)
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

    def resolve_import_items(self, import_id: str, decisions: tuple[ConflictDecision, ...], expected_revision: int) -> ImportPreview:
        """Prüft und speichert mehrere Kandidatenentscheidungen in einem Datenbankaufruf."""
        if not decisions:
            return self.get_import_preview(import_id)
        preview = self.get_import_preview(import_id)
        if not self.store.validate_review_generation(import_id, expected_revision):
            raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau-Revision ist veraltet")
        items = {item.candidate_id: item for item in preview.items}
        payloads = []
        for decision in decisions:
            candidate = items.get(decision.candidate_id)
            if candidate is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Vorschaukandidat nicht gefunden")
            if candidate.revision != decision.candidate_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Kandidatenrevision ist veraltet")
            if decision.decision not in {"ignore", "accept", "accept_unmatched", "link", "assign_account", "park"}:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Unbekannte Prüfentscheidung")
            if decision.decision == "park" and not self.store._can_park_document_candidate(candidate):
                raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                       "Nur Wertpapierabrechnungen, Ertrags-/Dividendengutschriften und Steuermitteilungen können als offener Beleg abgelegt werden")
            if decision.decision == "assign_account":
                if not decision.account_id or not self.store.account_exists(decision.account_id):
                    raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT, "Zielkonto unbekannt")
            if self.store._is_dividend_reversal_candidate(candidate):
                if decision.decision not in {"ignore", "link"}:
                    raise ApplicationError(ErrorCode.UNSUPPORTED_DOCUMENT, "Dividendenstorno kann nur verknüpft oder ignoriert werden")
                if decision.decision == "link" and not any(
                    target.original_event_id == decision.target_id and target.cash_event_id == decision.related_event_id
                    for target in self.store.dividend_reversal_targets(candidate)
                ):
                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Gewählte Stornoziele sind nicht mehr belegbar")
            if self.store._is_tax_information_candidate(candidate):
                if decision.decision not in {"ignore", "link", "park"} or (
                    decision.decision == "link" and (not decision.target_id or not self.store.can_link_tax_information(
                        candidate, decision.target_id, import_id))
                ):
                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Steuerdetails können diesem Ziel nicht sicher zugeordnet werden")
            payloads.append((decision.candidate_id, decision.candidate_revision, json.dumps({
                "candidate_id": decision.candidate_id, "decision": decision.decision,
                "target_id": decision.target_id, "account_id": decision.account_id,
                "candidate_revision": decision.candidate_revision, "related_event_id": decision.related_event_id,
            }, sort_keys=True)))
        try:
            self.store.save_review_decisions(import_id, expected_revision, tuple(payloads))
        except ValueError as error:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau- oder Kandidatenrevision ist veraltet") from error
        except sqlite3.Error as error:
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Prüfentscheidungen konnten nicht gespeichert werden") from error
        return self.get_import_preview(import_id)

    def commit_import(self, command: CommitImport, *, automatic_ids=None):
        try:
            preview = self.get_import_preview(command.import_id)
            if preview.revision != command.preview_revision:
                # Replay wird im Store vor der Revisionsprüfung aufgelöst.
                return self.store.commit_import(command, preview, (), automatic_ids=automatic_ids)
            report = self.store.commit_import(command, preview, preview.decisions, automatic_ids=automatic_ids)
        except ApplicationError:
            raise
        except Exception as error:
            logger.exception("Unerwarteter Fehler beim Importcommit (import_id=%s)", command.import_id)
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Import konnte nicht atomar übernommen werden") from error
        self._pair_transfer_legs_quietly()
        return report

    def _pair_transfer_legs_quietly(self):
        """4.42: Paarung nach Übernahme/Rücknahme in eigener Transaktion; ein Fehler lässt die Seiten offen."""
        from portman_v10.infrastructure.document_actions import apply_document_actions
        from portman_v10.infrastructure.transfer_legs import pair_transfer_legs
        # 4.54: belegte Splits vor der Paarung buchen (Datumsfolge); ein Fehler lässt den Eintrag mit Grund offen.
        try:
            apply_document_actions(self.store)
        except Exception:
            logger.exception("Buchung belegter Kapitalmaßnahmen fehlgeschlagen; Einträge bleiben offen")
        try:
            pair_transfer_legs(self.store)
        except Exception:
            logger.exception("Paarung der Übertragsbelege fehlgeschlagen; Seiten bleiben offen")

    def list_import_folders(self):
        return self.store.list_import_folders()

    def list_import_folder_files(self, folder, cursor=None, limit=50):
        return self.store.list_import_folder_files(folder, cursor, limit)

    def list_import_folder_first_files(self, limit=50):
        return self.store.list_import_folder_first_files(limit)

    def get_last_import_at(self) -> str | None:
        return self.store.get_last_import_at()

    def get_last_change(self) -> tuple[datetime, str] | None:
        """V10-396: letzte eigene Änderung an Daten oder Einstellungen, ohne automatische Kursabrufe."""
        from portman_v10.infrastructure.last_change import last_change

        return last_change(self.store, self.store.path.parent)

    def _setting_saved(self, label: str) -> None:
        from portman_v10.infrastructure.last_change import record_setting

        record_setting(self.store.path.parent, label)

    def list_imports(self, cursor: str | None = None, limit: int = 100) -> ImportPage:
        """Listet Importläufe über den Anwendungsadapter mit stabiler Seitennavigation."""
        return self.store.list_imports(cursor, limit)

    def search_imports(self, *, cursor: str | None = None, limit: int = 50, status: str | None = None,
                       query: str | None = None, bank: str | None = None, date_from: str | None = None,
                       date_to: str | None = None) -> ImportPage:
        return self.store.search_imports(cursor=cursor, limit=limit, status=status, query=query, bank=bank,
                                        date_from=date_from, date_to=date_to)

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

    def get_tax_institution_setting(self, institution):
        return self.store.get_tax_institution_setting(institution)

    def save_tax_institution_setting(self, value):
        return self.store.save_tax_institution_setting(value)

    def get_tax_subject(self, tax_subject_id: str):
        return self.store.get_tax_subject(tax_subject_id)

    def list_loss_pot_openings(self, through_year):
        return self.store.list_loss_pot_openings(through_year)

    def save_loss_pot_opening(self, value):
        return self.store.save_loss_pot_opening(value)

    def list_tax_subjects(self, cursor=None, limit=100):
        return self.store.list_tax_subjects(cursor, limit)

    def save_exemption_order(self, value):
        return self.store.save_exemption_order(value)

    def get_planned_exemption_order(self, tax_subject_id, tax_year):
        return self.store.get_planned_exemption_order(tax_subject_id, tax_year)

    def get_latest_exemption_order(self, tax_subject_id, tax_year):
        return self.store.get_latest_exemption_order(tax_subject_id, tax_year)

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

    def market_data_cache(self, api_url=None):
        """Separater Analysecache neben der V10-Datenbank; Erzeugung löst keinen Netzabruf aus."""
        from portman_v10.infrastructure.market_cache import MarketDataCache
        return MarketDataCache(self.store.path.parent / "market_cache.sqlite", api_url=api_url)

    def market_cache_quality(self, symbol, start, end, provider="yahoo"):
        return self.market_data_cache().quality(symbol, start, end, provider=provider)

    def refresh_market_cache(self, symbol, start, end, provider="yahoo", full=False, progress=None):
        """Explizite Analyseaktualisierung inklusive benötigter FX; verändert keine Buchungen."""
        cache = self.market_data_cache()
        report = cache.refresh(symbol, start, end, provider=provider, full=full)
        reports = [report]
        if progress:
            progress("Kurse geprüft; Wechselkurse werden aktualisiert.")
        currencies = {row["currency"] for row in cache.read(symbol, start, end, provider=provider, basis="close")}
        currencies = {"GBP" if currency in {"GBp", "GBX"} else currency for currency in currencies} - {"EUR"}
        for currency in sorted(currencies):
            reports.append(cache.refresh(currency, start - timedelta(days=7), end, kind="fx", full=full))
        return {"reports": reports, "quality": cache.quality(symbol, start, end, provider=provider)}

    def refresh_all_market_cache(self, start, end, provider="yahoo", full=False, progress=None):
        """Alle erfassten ISINs einmal aktualisieren; Einzelprobleme stoppen den Sammellauf nicht."""
        from portman_v10.application.optimization_comparison import market_symbol
        cache = self.market_data_cache()
        instruments, skipped, cursor = {}, [], None
        while True:
            page = self.list_instruments(cursor, 500)
            for item in page.items:
                symbol = market_symbol(item)
                if symbol:
                    instruments.setdefault(symbol, item.name)
                else:
                    skipped.append({"instrument": item.name, "provider": provider, "updated": 0,
                                    "error": ("Übersprungen: keine Kursreihe für dieses Zertifikat." if item.isin
                                              else "Übersprungen: keine ISIN vorhanden.")})
            cursor = page.next_cursor
            if cursor is None:
                break
        from portman_v10.infrastructure.watchlist import load_watchlist
        for item in load_watchlist(self.store.path.parent):
            instruments.setdefault(item.isin, item.name)
        reports, currencies = [], set()
        for index, (symbol, name) in enumerate(instruments.items(), 1):
            if progress:
                progress(f"Wertpapier {index} von {len(instruments)}: {name} ({symbol})")
            try:
                report = cache.refresh(symbol, start, end, provider=provider, full=full)
                reports.append({**report, "name": name})
                currencies.update(row["currency"] for row in cache.read(symbol, start, end, provider=provider, basis="close"))
            except (OSError, ValueError, sqlite3.Error) as failure:
                reports.append({"instrument": symbol, "name": name, "provider": provider, "updated": 0, "error": str(failure)})
        currencies = {"GBP" if currency in {"GBp", "GBX"} else currency for currency in currencies} - {"EUR"}
        for currency in sorted(currencies):
            if progress:
                progress(f"Wechselkurse werden aktualisiert: {currency}/EUR")
            try:
                reports.append(cache.refresh(currency, start - timedelta(days=7), end, kind="fx", full=full))
            except (OSError, ValueError, sqlite3.Error) as failure:
                reports.append({"instrument": currency, "provider": "ecb", "updated": 0, "error": str(failure)})
        return {"reports": reports + skipped, "total": len(instruments), "skipped": len(skipped)}

    def optimization_selection(self, as_of, account_ids=(), *, start=None, end=None, provider="yahoo"):
        from portman_v10.application.optimization_comparison import depot_selection
        instruments, accounts, cursor = [], [], None
        while True:
            page = self.list_instruments(cursor, 500)
            instruments.extend(page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        cursor = None
        while True:
            page = self.list_accounts(cursor, 500)
            accounts.extend(account for account in page.items if account.kind == "position")
            cursor = page.next_cursor
            if cursor is None:
                break
        if set(account_ids) - {account.account_id for account in accounts}:
            raise ValueError("Unbekanntes Depot")
        holdings = self.get_depot_holdings(as_of, tuple(account_ids), include_history=False,
                                          include_closed=False, include_costs=False, include_evidence=False)
        selection = depot_selection(holdings, instruments)
        selection["depots"] = tuple({"id": account.account_id, "name": account.name} for account in accounts)
        if start is not None and end is not None:
            counts = self.market_data_cache().valid_day_counts((row["isin"] for row in selection["items"]), start, end, provider=provider)
            first_days = self.market_data_cache().first_days(counts, provider=provider)
            for row in selection["items"]:
                row["valid_days"], row["first_day"] = counts[row["isin"]], first_days[row["isin"]]
        return selection

    def get_optimization_settings(self) -> dict:
        """V10-395: zuletzt genutzte Einstellungen der Portfoliooptimierung."""
        from portman_v10.infrastructure.optimization_settings import load_optimization

        return load_optimization(self.store.path.parent)

    def save_optimization_settings(self, value: dict) -> None:
        from portman_v10.infrastructure.optimization_settings import save_optimization

        save_optimization(self.store.path.parent, value)

    def prepare_optimization_selection(self, selection, symbols):
        from portman_v10.application.optimization_comparison import eligible_selection
        return eligible_selection(selection, symbols)

    def optimise_market_cache(self, symbols, start, end, provider="yahoo", method="min_volatility", max_weight="1",
                              as_of=None, account_ids=(), selection=None, options=None, compare=False, plan=None):
        """``plan``: Angaben für ``trade_plan`` (neues Geld, Mindestbetrag, Verkäufe erlaubt)."""
        from portman_v10.infrastructure.portfolio_optimizer import optimise, compare_methods
        from portman_v10.application.optimization_comparison import compare_weights, trade_plan
        from portman_v10.domain.rational import RationalAmount
        symbols = tuple(dict.fromkeys(symbols))
        selection = selection or self.optimization_selection(as_of or date.today(), account_ids, start=start, end=end, provider=provider)
        prepared = self.prepare_optimization_selection(selection, symbols)
        symbols = prepared["symbols"]
        if len(symbols) < 2:
            raise ValueError("Nach Ausschluss kurzer Reihen bleiben weniger als zwei Wertpapiere. Cache aktualisieren oder Zeitraum erweitern.")
        current = compare_weights(selection, symbols)
        ratios = ({key: RationalAmount.from_storage_text(value) for key, value in current["ratios"].items()}
                  if current["ratios"] is not None else None)
        matrix = self.market_data_cache().price_matrix(symbols, start, end, provider=provider)
        result = (compare_methods(matrix, max_weight, ratios, options) if compare else
                  optimise(matrix, method, max_weight, ratios, options))
        result["comparison"] = compare_weights(selection, symbols, result["weights"])
        result["excluded"] = prepared["excluded"]
        if plan is not None:
            result["plan"] = trade_plan(selection, result["weights"], **plan)
        if not compare:
            from portman_v10.infrastructure.optimization_practice import practice_test

            result["practice"] = practice_test(matrix, method, max_weight, ratios, options)
        return result

    @staticmethod
    def _crypto_symbols(api, instrument) -> tuple[str, ...]:
        """Kryptowert: Symbole aus dem gepflegten Kürzel, zuerst das Euro-Paar (BTC → BTC-EUR, Nutzerauftrag 21.12.2026:
        Bewertung in Euro ohne Umweg über den Dollarkurs), dann das USD-Paar; sonst eindeutiger Namenstreffer der API."""
        from portman_v10.application.optimization_comparison import market_symbol
        symbol = market_symbol(instrument)
        if symbol and symbol != instrument.isin:
            return (symbol.rsplit("-", 1)[0] + "-EUR", symbol) if symbol.endswith("-USD") else (symbol,)
        found = api.crypto_symbol(instrument.name)
        return (found,) if found else ()

    def fetch_api_prices(self, as_of: date, account_ids=(), price_api=None, *, online=False) -> dict:
        """Nutzerentscheidung 8. Dezember 2026 („Kurse abrufen“): je gehaltenem Wertpapier den letzten Schlusskurs der
        lokalen Kurs-API bis ``as_of`` in ``market_prices`` speichern (Quelle ``kurs-api:<Anbieter>``); bei Fremdwährung
        zusätzlich den EZB-Referenzkurs des Kurstags in ``exchange_rates`` (Quelle ``ezb``). Nur auf Knopfdruck.

        Liefert Zähler: ``saved`` (gespeicherte Kurse), ``missing`` (Wertpapiere ohne Kurs), ``rates`` (Wechselkurse),
        ``without_rate`` (Fremdwährungskurse ohne EZB-Kurs), ``implausible`` (weit neben dem Reportkurs, nicht
        gespeichert) und ``api_url`` (None: keine API eingerichtet)."""
        from portman_v10.application.contracts import ExchangeRateInput, MarketPriceInput
        from portman_v10.domain.values import ExactValue
        from portman_v10.infrastructure.price_api import SecurityPriceApi, price_source
        from portman_v10.infrastructure.price_plausibility import plausible

        api = price_api or SecurityPriceApi(timeout_seconds=30.0)
        result = {"saved": 0, "missing": 0, "rates": 0, "without_rate": 0, "implausible": 0, "api_url": api.api_url, "unreachable": False}
        if api.api_url is None:
            return result
        online = bool(online and as_of == date.today())
        live_quotes = api.refresh_online(as_of) if online and hasattr(api, "refresh_online") else {}
        if online:
            result.update(online=0, online_fallback=0)
        holdings = self.store.get_depot_holdings(as_of, tuple(account_ids), include_history=False, include_closed=False)
        fetched_at = datetime.now().astimezone().isoformat(timespec="seconds")
        rate_cache = self.parser.ecb_rate_cache
        saved_rates: set[tuple[str, date]] = set()
        for instrument_id in dict.fromkeys(item.instrument_id for item in holdings.items):
            instrument = self.store.get_instrument(instrument_id)
            symbol = instrument.isin
            close = api.latest_close(symbol, as_of) if symbol else None
            if close is None and instrument.asset_type == "crypto":
                for crypto in self._crypto_symbols(api, instrument):
                    close = api.latest_close(crypto, as_of, include_today=True)
                    if close is not None or getattr(api, "unreachable", False):
                        break
            if getattr(api, "unreachable", False):
                result["unreachable"] = True
                return result
            live = live_quotes.get(symbol)
            if instrument.asset_type == "crypto" and live is None and online:
                for crypto in self._crypto_symbols(api, instrument):
                    live = live_quotes.get(crypto)
                    if live is not None:
                        break
            if online and live is None and symbol and instrument.asset_type in {"fund", "ETF"} and hasattr(api, "fund_close"):
                nav = api.fund_close(symbol, as_of - timedelta(days=1))
                if nav is not None and (close is None or nav.day > close.day):
                    close = nav
            if close is None and live is None:
                result["missing"] += 1
                continue
            found = [quote for quote in (close, live) if quote is not None]
            reports, steps = self.store.instrument_report_prices(instrument_id), self.store.instrument_split_steps(instrument_id)
            wrong = [quote for quote in found if not plausible(quote.price, quote.currency, quote.day, reports, steps)]
            if wrong:
                result["implausible"] += 1
                close = None if any(quote is close for quote in wrong) else close
                live = None if any(quote is live for quote in wrong) else live
                if close is None and live is None:
                    continue
            if close is not None and close.currency != "EUR" and (close.currency, close.day) not in saved_rates:
                rate = rate_cache.latest_reference_rate(close.currency, close.day)
                if rate is None:
                    result["without_rate"] += 1
                else:
                    self.store.save_exchange_rate(ExchangeRateInput("EUR", close.currency, rate[1], ExactValue(str(rate[0])),
                                                                    "ezb", fetched_at))
                    saved_rates.add((close.currency, close.day))
                    result["rates"] += 1
            if close is not None:
                # Revision 0: genau diesen Kurs hat der Nutzer als falsch gelöscht (V10-501); er zählt nicht als gespeichert.
                if not self.store.save_market_price(MarketPriceInput(instrument_id, close.day, ExactValue(str(close.price)),
                                                                     close.currency, price_source(close), fetched_at, "complete")).revision:
                    close = None
            if online:
                if live is not None and live.currency != "EUR" and (live.currency, live.day) not in saved_rates:
                    rate = rate_cache.latest_reference_rate(live.currency, live.day)
                    if rate is None:
                        result["without_rate"] += 1
                        live = None
                    else:
                        self.store.save_exchange_rate(ExchangeRateInput("EUR", live.currency, rate[1], ExactValue(str(rate[0])),
                                                                        "ezb", fetched_at))
                        saved_rates.add((live.currency, live.day))
                        result["rates"] += 1
                if live is not None:
                    if self.store.save_market_price(MarketPriceInput(instrument_id, live.day, ExactValue(format(live.price, "f")),
                                                                     live.currency, price_source(live), live.quote_time, "complete")).revision:
                        result["online"] += 1
                    else:
                        live = None
                elif close is not None:
                    result["online_fallback"] += 1
            if close is not None or live is not None:
                result["saved"] += 1
        if not online and hasattr(api, "history"):
            current = result["implausible"]
            result.update(self._fetch_price_history(api, as_of, tuple(account_ids), fetched_at))
            result["implausible"] += current
        # Belegkurse in Fremdwährung (Depotauszüge) werden mit dem EZB-Kurs ihres Kurstags in EUR bewertet.
        if not online:
            result["report_rates"] = self._save_reference_rates(self.store.foreign_report_price_days(), fetched_at)
        if as_of == date.today() and not result["unreachable"]:
            self.refresh_watchlist_prices()
            self.refresh_watchlist_positions()
        return result

    def _fetch_price_history(self, api, as_of: date, account_ids: tuple[str, ...], fetched_at: str) -> dict:
        """Nutzerentscheidung 9. Dezember 2026 (Reiter Rendite): Kursverlauf je Wertpapier, das in den Depots je gehalten
        wurde – der Schlusskurs am letzten Handelstag jedes Monats im Haltezeitraum (ein Monat davor und danach) sowie
        die letzten zwei Schlusskurse (Tagesveränderung). Fremdwährung: EZB-Referenzkurs je Kurstag (Quelle ``ezb``).

        Die API liefert splitbereinigte Kurse; vor einem in V10 gebuchten Split wird mit dessen Verhältnis auf die damals
        gehandelten Stücke zurückgerechnet. Unbekanntes Splitverhältnis: frühere Kurse werden nicht gespeichert. Liegt
        ein Kurs weit neben dem gedruckten Reportkurs, wird er verworfen (``price_plausibility``)."""
        from portman_v10.application.contracts import MarketPriceInput
        from portman_v10.domain.values import ExactValue
        from portman_v10.infrastructure.price_api import price_source
        from portman_v10.infrastructure.price_plausibility import plausible

        counts = {"history": 0, "history_missing": 0, "implausible": 0, "split_unknown": 0, "history_rates": 0,
                  "unreachable": False}
        spans = self.store.instrument_holding_spans(account_ids)
        prices: list = []
        needed_rates: dict[str, set[date]] = {}
        for instrument_id, (first_day, last_day) in sorted(spans.items()):
            instrument = self.store.get_instrument(instrument_id)
            date_from = first_day - timedelta(days=40)
            date_to = as_of if last_day is None else min(as_of, last_day + timedelta(days=40))
            symbol = instrument.isin
            closes = api.history(symbol, date_from, date_to) if symbol else ()
            if not closes and instrument.asset_type == "crypto" and not getattr(api, "unreachable", False):
                for crypto in self._crypto_symbols(api, instrument):
                    closes = api.history(crypto, date_from, date_to)
                    if closes or getattr(api, "unreachable", False):
                        break
            if getattr(api, "unreachable", False):
                counts["unreachable"] = True
                break
            if not closes:
                counts["history_missing"] += 1
                continue
            steps = self.store.instrument_split_steps(instrument_id)
            reports = self.store.instrument_report_prices(instrument_id)
            month_last: dict[tuple[int, int], object] = {}
            for close in closes:
                month_last[(close.day.year, close.day.month)] = close
            chosen = {close.day: close for close in (*month_last.values(), *closes[-2:])}
            for day in sorted(chosen):
                close = chosen[day]
                factor = Decimal(1)
                for step_day, ratio in steps:
                    if step_day > day:
                        factor = factor * ratio if ratio is not None and factor is not None else None
                if factor is None:
                    counts["split_unknown"] += 1
                    continue
                price = (close.price * factor).normalize()
                if not plausible(price, close.currency, day, reports, steps):
                    counts["implausible"] += 1
                    continue
                prices.append(MarketPriceInput(instrument_id, day, ExactValue(format(price, "f")), close.currency,
                                               price_source(close), fetched_at, "complete"))
                if close.currency != "EUR":
                    needed_rates.setdefault(close.currency, set()).add(day)
        counts["history"] = self.store.save_market_prices(tuple(prices))
        counts["history_rates"] = self._save_reference_rates(needed_rates, fetched_at)
        return counts

    def _save_reference_rates(self, needed_rates: dict[str, set[date]], fetched_at: str) -> int:
        """EZB-Referenzkurs je benötigtem Kurstag (letzter Veröffentlichungstag höchstens sieben Tage davor) aus der
        Kurs-API (``GET /api/v1/fx?currency=…``) in ``exchange_rates`` (Quelle ``ezb``) speichern; liefert die Anzahl."""
        from portman_v10.application.contracts import ExchangeRateInput
        from portman_v10.domain.values import ExactValue, canonical_decimal

        rate_cache = self.parser.ecb_rate_cache
        count = 0
        for currency, days in sorted(needed_rates.items()):
            if not days:
                continue
            series = rate_cache.reference_rate_series(currency, min(days) - timedelta(days=7), max(days))
            published = sorted(series)
            saved: set[date] = set()
            for day in sorted(days):
                candidates = [value for value in published if day - timedelta(days=7) <= value <= day]
                if not candidates or candidates[-1] in saved:
                    continue
                rate_day = candidates[-1]
                # EZB-Reihe kann Nullen am Ende tragen (1.0850): kanonisch speichern.
                self.store.save_exchange_rate(ExchangeRateInput(
                    "EUR", currency, rate_day, ExactValue(canonical_decimal(format(series[rate_day], "f"))), "ezb", fetched_at))
                saved.add(rate_day)
                count += 1
        return count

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

    def plan_ambiguous_transfers(self, max_day_difference=3, limit=10_000):
        """Eindeutig auflösbare Paare aus mehrdeutigen Übertragsvorschlägen; verknüpft nichts."""
        from portman_v10.application.transfer_matching import ambiguous_transfer_plan

        return ambiguous_transfer_plan(self.list_transfer_suggestions(max_day_difference, limit))

    def list_transfer_suggestions(self, max_day_difference=3, limit=100):
        return self.store.list_transfer_suggestions(max_day_difference, limit)

    def list_document_assignments(self, status="open", limit=200, assigned_by=None):
        """Offene Belege (V10-117) mit Vorschlägen aus derselben Treffersuche wie die Importvorschau; rein lesend."""
        records, data_revision, truncated = self.store.list_document_assignment_items(status, limit, assigned_by)
        items = tuple(replace(record, suggestions=self._assignment_suggestions(record, item) if record.status == "open" else ())
                      for record, item in records)
        return DocumentAssignmentPage(items, data_revision, truncated)

    def _assignment_suggestions(self, record, item):
        suggestions = {}
        if self.store._is_tax_information_candidate(item):
            for target_id in self.store.tax_information_targets(item):
                suggestions.setdefault(target_id, "tax")
            if not suggestions:
                # Nutzerentscheidung 14. November 2026: ohne eindeutigen Treffer Buchungen im Zeitraum zur manuellen Wahl.
                for target_id in self.store.manual_tax_notice_targets(item):
                    suggestions.setdefault(target_id, "manual")
        else:
            cash = next((movement for movement in item.movements if movement.movement_type == "cash" and movement.account_id
                         and movement.currency and movement.amount and movement.date), None)
            if cash is not None:
                for event_id, _kind, booking_date in self.store.find_cash_booking_matches(
                        cash.account_id, cash.currency, cash.amount.text, cash.date):
                    suggestions.setdefault(event_id, "exact" if booking_date == cash.date else "nearby")
            for event_id in self.store.manual_income_targets(item):  # V10-507: Der Tag einer Handbuchung ist oft geschätzt.
                suggestions.setdefault(event_id, "nearby")
            # V10-120: Buchungstext der Reportbuchung nennt Bruttobetrag und Wertpapier der Gutschrift; dieser
            # Vorschlag steht vorn (vorausgewählt), auch wenn dieselbe Buchung zugleich betragsgleich ist.
            for event_id in self.store.income_text_targets(item):
                suggestions[event_id] = "text"
            try:
                classified, = self._classify_candidates((item,), record.import_id)
            except ApplicationError:
                classified = item
            for conflict in classified.conflicts:
                if conflict.related_event_id and conflict.code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT}:
                    suggestions.setdefault(conflict.related_event_id,
                                           "exact" if conflict.code == ErrorCode.POSSIBLE_DUPLICATE else "nearby")
            allowed = self.store.without_other_income_receipts(item, suggestions)
            suggestions = {event_id: match for event_id, match in suggestions.items() if event_id in allowed}
        result = []
        for event_id, match in suggestions.items():
            try:
                stored = self.store.load_event(event_id)
            except ApplicationError:
                continue
            cash = next((position for position in stored.positions
                         if position.instrument_id is None and (record.account_id is None or position.account_id == record.account_id)), None)
            if cash is None:
                cash = next((position for position in stored.positions if position.instrument_id is None), None)
            result.append(DocumentAssignmentSuggestion(
                event_id, stored.event.kind, stored.event.booking_date,
                cash.amount if cash else None, cash.currency if cash else None, cash.account_id if cash else None,
                stored.event.original_text or "", match,
            ))
        # Manuelle Kandidaten behalten die Kernreihenfolge (Abstand zum Valutatag), alle anderen nach Art und Datum.
        order = {event_id: index for index, event_id in enumerate(suggestions)}
        return tuple(sorted(result, key=lambda value: (
            {"text": 0, "exact": 1, "tax": 2, "nearby": 3, "manual": 4}[value.match],
            (order[value.event_id], date.min) if value.match == "manual" else (0, value.booking_date or date.min), value.event_id)))

    def find_previous_imports(self, document_ids):
        """Belege dieses Uploads, die schon übernommen oder in einer offenen Vorschau sind."""
        return tuple(PreviousImport(row["document_id"], row["original_name"], row["import_id"], row["status"], row["event_count"])
                     for row in self.store.previous_imports_for_documents(tuple(document_ids)))

    def overwrite_previous_imports(self, document_ids, expected_data_revision):
        """Alten Import inklusive Buchungen überschreiben: offene Vorschauen verwerfen, Übertrags- und andere manuelle
        Einordnungen der Buchungen lösen, Importe zurücknehmen und endgültig löschen (samt PDF); danach liegen die
        Belege neu bereit. Vorab geprüft: Hängen andere Importe oder manuelle Beiträge an den Buchungen, wird nichts verändert.
        """
        document_ids = tuple(dict.fromkeys(document_ids))
        previous = self.find_previous_imports(document_ids)
        if self._data_revision() != expected_data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden inzwischen geändert; bitte den Upload erneut prüfen")
        if not previous:
            return OverwriteReport((), (), (), document_ids)
        committed = tuple(dict.fromkeys(value.import_id for value in previous if value.status == "committed"))
        open_previews = tuple(dict.fromkeys(value.import_id for value in previous if value.status == "preview"))
        dependencies = self.store.overwrite_dependencies(committed) if committed else ()
        if dependencies:
            raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT,
                                   "Überschreiben nicht möglich, nichts wurde verändert: " + "; ".join(dependencies[:5])
                                   + (f" (und {len(dependencies) - 5} weitere)" if len(dependencies) > 5 else ""))
        contents = {}
        for document_id in document_ids:
            document = self.get_document(document_id)
            contents[document_id] = (document.metadata.name, document.content)
        for import_id in open_previews:
            self.discard_import(import_id, self.get_import_preview(import_id).revision)
        classified, categorized = self.store.manual_classification_event_ids(committed) if committed else ((), ())
        cleared = tuple(sorted({*classified, *categorized}))
        for event_id in classified:
            # Ein verknüpftes Paar wird gemeinsam gelöst; der zweite Vorgang ist dann schon frei.
            if event_id in self.store.manual_classification_event_ids(committed)[0]:
                self.clear_cash_flow_classification(ClearCashFlowClassificationInput(event_id, self._data_revision()))
        for event_id in categorized:
            # V10-447: Eine Kategorie von Hand hält den Vorgang ebenso fest wie eine Einordnung.
            self.assign_cash_flow_category(AssignCashFlowCategory(event_id, None, self._data_revision()))
        removed_events = ()
        if committed:
            plan = self.preview_rollback(RollbackSelection(committed))
            if plan.unresolved_dependencies:
                raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT,
                                       "Überschreiben abgebrochen: " + "; ".join(plan.unresolved_dependencies[:5]))
            removed = self.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, f"overwrite-rollback-{plan.plan_id}"))
            removed_events = tuple(removed.removed_event_ids)
        to_delete = tuple(dict.fromkeys((*committed, *open_previews)))
        self.delete_imports(to_delete, self._data_revision(), f"overwrite-delete-{uuid4().hex}", release_instrument_origins=True)
        new_ids = tuple(self.upload_document(DocumentUpload(name, content)).document.document_id for name, content in contents.values())
        return OverwriteReport(to_delete, removed_events, tuple(cleared), tuple(dict.fromkeys(new_ids)))

    def assign_document(self, command):
        return self.store.assign_document(command)

    def dismiss_document_assignment(self, command):
        return self.store.dismiss_document_assignment(command)

    def release_document_assignments(self, command):
        return self.store.release_document_assignments(command)

    def refresh_document_assignments(self):
        return self.store.refresh_document_assignments()

    def get_tax_year_overview(self, tax_year, tax_subject_id=None, limit=500):
        # Reiter Steuern (20.12.2026): Steueranalyse, Jahressummen und Verlustverrechnung lesen dieselben Jahresübersichten.
        return self._stored("steuerjahr", (tax_year, tax_subject_id, limit),
                            lambda: self.store.get_tax_year_overview(tax_year, tax_subject_id, limit))

    def get_tax_by_instrument(self, tax_year, tax_subject_id=None):
        return self.store.get_tax_by_instrument(tax_year, tax_subject_id)

    def get_tax_analysis(self, tax_year, tax_subject_id=None):
        """Reiter Steuern: Kennzahlen, Freistellungsaufträge, Monate, Arten, Steuern je Wertpapier und Prüfhinweise."""
        return self._stored("steuern", (tax_year, tax_subject_id), lambda: self._tax_analysis(tax_year, tax_subject_id))

    def _tax_analysis(self, tax_year, tax_subject_id):
        from portman_v10.application.tax_analysis import tax_analysis

        overview = self.get_tax_year_overview(tax_year, tax_subject_id)
        subject_ids, cursor = ([tax_subject_id] if tax_subject_id else []), None
        while not tax_subject_id:
            page = self.list_tax_subjects(cursor, 500)
            subject_ids.extend(item.tax_subject_id for item in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        summaries = tuple(self.get_tax_summary(subject_id, tax_year) for subject_id in subject_ids)
        statements, refunds, stock_ids = self._bank_sum_inputs(tax_year, tax_subject_id, overview)
        analysis = tax_analysis(overview, summaries, self.get_tax_by_instrument(tax_year, tax_subject_id),
                                statements, refunds, stock_ids)
        # Jahressummen je Bank und Jahr (20.12.2026): Portman-Summe immer neben dem Bankwert, je Steuerbezug gerechnet;
        # ohne Bescheinigung im Jahr nur die Portman-Summe.
        return replace(analysis, bank_sums=self._bank_sums(tax_year, tax_subject_id, overview, analysis, summaries))

    def _subject(self, tax_subject_id):
        return next((item for item in self.list_tax_subjects(None, 500).items if item.tax_subject_id == tax_subject_id), None)

    def _bank_sum_inputs(self, tax_year, tax_subject_id, overview):
        """Jahressummen laut Bank eines Steuerbezugs (bzw. aller), Erstattungen aus Steuerausgleich und Aktien-IDs."""
        refunds = None
        statements = self.store.list_annual_tax_statements(tax_year, tax_subject_id)
        if tax_subject_id:
            # Baader B6-Folge: Erstattungen aus Steuerausgleichsrechnungen desselben Steuerbezugs gehen in den Jahresabgleich ein.
            from portman_v10.application.tax_analysis import adjustment_refunds, loss_offset_year_statements

            subject = self._subject(tax_subject_id)
            if subject is not None:
                loss_offsets = self.store.list_loss_offsets(tax_year)
                refunds = adjustment_refunds(loss_offsets, subject.account_ids)
                if not statements:
                    # ING-Abgleich (19.12.2026): ohne Jahressteuerbescheinigung gilt die letzte Verlustverrechnung des Jahres.
                    statements = loss_offset_year_statements(loss_offsets, subject.account_ids, tax_year)
        # Zeile 8 (Aktiengewinne): Anlageklasse der verkauften Wertpapiere; nur Aktien zählen.
        sold = {instrument_id for notice in overview.notices if notice.kind == "SELL" for instrument_id in notice.instrument_ids}
        stock_ids = frozenset(instrument_id for instrument_id in sold if self.store.get_instrument(instrument_id).asset_type == "stock")
        return statements, refunds, stock_ids

    def _portman_only(self, tax_year, subject, overview, refunds, stock_ids, summary):
        """Selbst berechnete Jahressumme eines Steuerbezugs ohne Bescheinigung; leer, wenn im Jahr nichts belegt ist."""
        from datetime import date

        from portman_v10.application.contracts import AnnualTaxRecord
        from portman_v10.application.tax_analysis import _rational, portman_sums

        from portman_v10.application.tax_analysis import adjustment_refunds
        from portman_v10.infrastructure.annual_tax import CUSTOMER_NUMBER_CONTEXTS

        if not overview.notices and not overview.totals:
            return ()
        context = subject.bank_owner_context.casefold()
        bank = next((key for key, names in CUSTOMER_NUMBER_CONTEXTS.items() if context in names), subject.bank_owner_context)
        used = _rational(summary.used) if summary is not None else None

        def card(record_id, part, part_refunds, customer):
            record = AnnualTaxRecord(record_id, "", None, bank, tax_year, date(tax_year, 1, 1), date(tax_year, 12, 31), None,
                                     None, "EUR", (), customer)
            summed = portman_sums(part, record, part_refunds, stock_ids, None if customer else used)
            if customer:  # Sparer-Pauschbetrag führt Portman je Steuerbezug, nicht je Kundennummer
                summed = replace(summed, rows=tuple(
                    replace(row, note="Kein Wert: Portman führt den genutzten Sparer-Pauschbetrag je Steuerbezug, nicht je "
                                      "Kundennummer") if row.key == "exemption_used" else row for row in summed.rows))
            return replace(summed, tax_subject_id=subject.tax_subject_id)

        # Wie die Bescheinigungen je Kundennummer (20.12.2026): Umfasst der Steuerbezug Konten mehrerer Kundennummern
        # derselben Bank, eine Karte je Kundennummer; der Sparer-Pauschbetrag bleibt der des Steuerbezugs.
        groups = self._customer_groups(subject, CUSTOMER_NUMBER_CONTEXTS.get(bank, ()))
        if len(groups) < 2:
            return (card(f"portman:{subject.tax_subject_id}:{tax_year}", overview, refunds, None),)
        loss_offsets = self.store.list_loss_offsets(tax_year)
        cards = []
        for customer, account_ids in sorted(groups.items()):
            part = self.store.get_tax_year_overview(tax_year, subject.tax_subject_id, only_account_ids=account_ids)
            # Auch ohne Ertrag zeigen, solange die Konten der Kundennummer im Jahr bestehen (z. B. Festgeld mit Zins zum
            # Jahresende): Portman-Summe dann 0.
            if part.notices or part.totals or self._accounts_held_in_year(account_ids, tax_year):
                cards.append(card(f"portman:{subject.tax_subject_id}:{tax_year}:{customer}", part,
                                  adjustment_refunds(loss_offsets, account_ids), customer))
        return tuple(cards)

    def _accounts_held_in_year(self, account_ids, tax_year):
        """Wahr, wenn eines der Geldkonten im Jahr bucht oder zu Jahresbeginn einen Bestand hat."""
        from decimal import Decimal

        connection = self.store.connect()
        try:
            marks = ",".join("?" for _ in account_ids)
            if connection.execute("SELECT 1 FROM positions WHERE account_id IN (" + marks + ") AND effective_date BETWEEN ? AND ?",
                                  (*account_ids, f"{tax_year}-01-01", f"{tax_year}-12-31")).fetchone():
                return True
            for account_id in account_ids:
                amounts = connection.execute("SELECT amount_decimal FROM positions WHERE account_id=? AND effective_date<? "
                                             "AND amount_decimal IS NOT NULL", (account_id, f"{tax_year}-01-01")).fetchall()
                if sum((Decimal(row[0]) for row in amounts), Decimal(0)) != 0:
                    return True
            return False
        finally:
            connection.close()

    def _customer_groups(self, subject, contexts):
        """Konten des Steuerbezugs je Kundennummer der Bank; leer, wenn ein Konto keine oder mehrere Kundennummern trägt."""
        if not contexts:
            return {}
        connection = self.store.connect()
        try:
            groups: dict[str, tuple[str, ...]] = {}
            for account_id in subject.account_ids:
                numbers = {row[0] for row in connection.execute(
                    "SELECT value FROM account_identifiers WHERE account_id=? AND lower(identifier_type)='customer_number' "
                    "AND lower(context) IN (" + ",".join("?" for _ in contexts) + ")", (account_id, *contexts))}
                if len(numbers) != 1:
                    return {}
                number = numbers.pop()
                groups[number] = groups.get(number, ()) + (account_id,)
            return groups
        finally:
            connection.close()

    def _customer_sums(self, tax_year, tax_subject_id, entries):
        """Bescheinigung je Kundennummer, wenn der Steuerbezug Konten mehrerer Kundennummern derselben Bank umfasst: die
        Portman-Summe nur über die Konten dieser Kundennummer rechnen (statt keinen Abgleich zu zeigen)."""
        from portman_v10.application.tax_analysis import adjustment_refunds, bank_sums

        result = []
        for entry in entries:
            record = entry.record
            holders = getattr(record, "subject_holder_ids", ())
            if record.depot_account_id is not None or getattr(record, "covers_subject", False) or not holders:
                result.append(entry)
                continue
            overview = self.store.get_tax_year_overview(tax_year, tax_subject_id, only_account_ids=holders)
            refunds = adjustment_refunds(self.store.list_loss_offsets(tax_year), holders)
            sold = {item for notice in overview.notices if notice.kind == "SELL" for item in notice.instrument_ids}
            stock_ids = frozenset(item for item in sold if self.store.get_instrument(item).asset_type == "stock")
            result.extend(bank_sums(overview, (replace(record, covers_subject=True),), refunds, stock_ids))
        return tuple(result)

    def _bank_sums(self, tax_year, tax_subject_id, overview, analysis, summaries):
        by_subject = {summary.tax_subject_id: summary for summary in summaries}
        if tax_subject_id:
            if analysis.bank_sums:
                return self._customer_sums(tax_year, tax_subject_id, analysis.bank_sums)
            subject = self._subject(tax_subject_id)
            if subject is None:
                return ()
            _statements, refunds, stock_ids = self._bank_sum_inputs(tax_year, tax_subject_id, overview)
            return self._portman_only(tax_year, subject, overview, refunds, stock_ids, by_subject.get(tax_subject_id))
        # Gesamtansicht: je Steuerbezug rechnen (sonst mischte die Portman-Summe Banken); eine Bescheinigung, die mehreren
        # Bezügen zugeordnet ist, erscheint einmal – mit dem Bezug, der die meisten Portman-Werte liefert.
        from portman_v10.application.tax_analysis import bank_sums

        found: dict = {}
        only = []
        for subject in self.list_tax_subjects(None, 500).items:
            sub_overview = self.get_tax_year_overview(tax_year, subject.tax_subject_id)
            statements, refunds, stock_ids = self._bank_sum_inputs(tax_year, subject.tax_subject_id, sub_overview)
            if not statements:
                only.extend(self._portman_only(tax_year, subject, sub_overview, refunds, stock_ids,
                                               by_subject.get(subject.tax_subject_id)))
                continue
            for entry in self._customer_sums(tax_year, subject.tax_subject_id,
                                             bank_sums(sub_overview, tuple(statements), refunds, stock_ids)):
                score = sum(1 for row in entry.rows if row.portman is not None)
                key = entry.record.record_id
                if key not in found or score > found[key][0]:
                    found[key] = (score, entry)
        # Bescheinigungen ohne Steuerbezug bleiben unverglichen sichtbar.
        for entry in analysis.bank_sums:
            found.setdefault(entry.record.record_id, (0, entry))
        result = [entry for _score, entry in found.values()] + only
        result.sort(key=lambda entry: (str(entry.record.bank).casefold(), entry.record.period_start, entry.portman_only))
        return tuple(result)
    def list_manual_trade_amounts(self):
        from portman_v10.infrastructure.manual_amounts import list_manual_trade_amounts

        return list_manual_trade_amounts(self.store)

    def list_printed_trade_amounts(self):
        """Gedruckte Abrechnungsbeträge von Käufen/Verkäufen ohne Geldbuchung (12. Dezember 2026)."""
        from portman_v10.infrastructure.manual_amounts import list_printed_trade_amounts

        return list_printed_trade_amounts(self.store)

    def save_manual_trade_amount(self, value):
        """Betrag eines Kaufs/Verkaufs ohne Geldbuchung nachtragen oder ändern; protokolliert."""
        from portman_v10.infrastructure.manual_amounts import save_manual_trade_amount

        return save_manual_trade_amount(self.store, value)

    def delete_manual_trade_amount(self, event_id, expected_data_revision):
        from portman_v10.infrastructure.manual_amounts import delete_manual_trade_amount

        return delete_manual_trade_amount(self.store, event_id, expected_data_revision)

    def undo_manual_trade_amount(self, event_id, expected_data_revision):
        """Letzte protokollierte Änderung des nachgetragenen Betrags rückgängig machen."""
        from portman_v10.infrastructure.manual_amounts import undo_manual_trade_amount

        return undo_manual_trade_amount(self.store, event_id, expected_data_revision)

    def get_trade_analysis(self, year, account_ids=()):
        """Reiter Trades: Käufe und Verkäufe eines Jahres mit Summen, Monaten, Wertpapieren und Ergebnis laut FIFO."""
        from portman_v10.application.trade_analysis import build_trade_analysis

        return build_trade_analysis(self, year, tuple(account_ids))

    def list_annual_tax_statements(self, tax_year, tax_subject_id=None):
        return self.store.list_annual_tax_statements(tax_year, tax_subject_id)

    def list_loss_offsets(self, tax_year):
        return self._stored("verrechnungslaeufe", (tax_year,), lambda: self.store.list_loss_offsets(tax_year))

    def list_loss_pot_activity(self, tax_year):
        from portman_v10.infrastructure.loss_pot_activity import list_loss_pot_activity

        return self._stored("verlusttopf-aktivitaet", (tax_year,), lambda: list_loss_pot_activity(self.store, tax_year))

    def first_loss_pot_reference_year(self, through_year):
        from portman_v10.infrastructure.loss_pot_activity import first_loss_pot_reference_year

        return first_loss_pot_reference_year(self.store, through_year)

    def list_cost_reports(self, depot_account_id=None, instrument_id=None):
        return self.store.list_cost_reports(depot_account_id, instrument_id)

    def get_latest_reparse(self):
        return self.store.get_latest_reparse()

    def list_reparse_documents(self):
        """Übernommene, gespeicherte Belege als ausdrücklich auswählbare Nachauswertungskandidaten."""
        names = self.store.reparse_document_names()
        return tuple({"document_id": document_id, "name": names.get(document_id, "Beleg ohne Dateinamen")}
                     for _import_id, document_id in self.store.reparse_documents())

    def list_reprocessing_documents(self, **filters):
        """Gespeicherte Quellen samt letzter Handler-/Parserherkunft für erneute Importvorschauen."""
        rows, total = self.store.list_reprocessing_documents(**filters)
        files = self.store.document_files(row["document_id"] for row in rows)
        plugin_versions = {item.plugin_id: getattr(item, "version", None) for item in reversed(tuple(self.parser.registry.metadata()))}
        documents = []
        for row in rows:
            available = files.get(row["document_id"], (None, False))[1]
            current_plugin_version = plugin_versions.get(row["plugin_id"])
            same_parser = (row["parser_package_version"] == self.parser.package_version
                           and row["parser_api_version"] == self.parser.api_version
                           and row["parser_schema_version"] == self.parser.schema_version
                           and row["plugin_version"] == current_plugin_version)
            documents.append(ReprocessingDocument(**{
                **row, "source_available": available,
                "needs_reprocessing": (not same_parser or row["document_status"] in {"unsupported", "failed", "cancelled"}
                                       or row["import_status"] != "committed"),
                "current_parser_version": self.parser.package_version,
                "current_plugin_version": current_plugin_version,
            }))
        return ReprocessingDocumentPage(tuple(documents), total)

    def reprocessing_document_options(self):
        return ReprocessingDocumentOptions(**self.store.reprocessing_document_options())

    def new_parser_version_available(self, document_id: str) -> bool | None:
        """None bedeutet keine erfolgreiche Importherkunft; sonst Versionen von Import/Zurücknahme mit dem Parser abgleichen."""
        source = self.store.reprocessing_document_sources((document_id,)).get(document_id)
        if source is None:
            return None
        # Abgebrochene/fehlgeschlagene Läufe sind kein bereits importierter Beleg und dürfen erneut versucht werden.
        if source["import_status"] in {"cancelled", "failed"}:
            return None
        current_plugin_version = self._current_plugin_version(source["plugin_id"])
        if source["plugin_id"] and current_plugin_version is None:
            return False
        same_parser = (source["parser_package_version"] == self.parser.package_version
                       and source["parser_api_version"] == self.parser.api_version
                       and source["parser_schema_version"] == self.parser.schema_version
                       and source["plugin_version"] == current_plugin_version)
        return not same_parser

    def record_import_rejection(self, original_name: str, source_path: str | None, reason: str,
                                parser_version: str | None = None, sha256: str | None = None) -> ImportRejection:
        return self.store.record_import_rejection(original_name, source_path, reason, parser_version, sha256)

    def list_import_rejections(self, limit: int = 500) -> tuple[ImportRejection, ...]:
        return self.store.list_import_rejections(limit)

    def start_reprocessing_import(self, document_ids):
        """Startet normale, revisionssichere Importvorschauen direkt aus der Originalablage.

        Es wird nichts automatisch übernommen: jeder zurückgegebene Job verlangt die übliche
        Kandidatenprüfung und den atomaren Commit der Importvorschau.
        """
        selected = tuple(dict.fromkeys(value for value in document_ids if isinstance(value, str) and value.strip()))
        if not selected:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bitte mindestens einen gespeicherten Beleg auswählen")
        if len(selected) > 200:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bitte höchstens 200 Belege je Vorschau auswählen")
        sources = self.store.reprocessing_document_sources(selected)
        if len(sources) != len(selected):
            raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein Beleg hat keine gespeicherte Importherkunft")
        eligible = []
        folders = []
        skipped = []
        for document_id in selected:
            source = sources[document_id]
            try:
                # Verifiziert Pfad und SHA-256, bevor ein Importjob angelegt wird.
                self.storage.internal_path(document_id)
            except ApplicationError as error:
                raise ApplicationError(ErrorCode.STORAGE_ERROR,
                    f"Original für {source['original_name']} fehlt oder stimmt nicht mit dem gespeicherten Hash überein; bitte gezielt erneut hochladen") from error
            if source["import_status"] in {"started", "preview"} and source["document_status"] != "unsupported":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                    f"Für {source['original_name']} läuft bereits ein Import oder eine Vorschau")
            same_parser = (source["parser_package_version"] == self.parser.package_version
                           and source["parser_api_version"] == self.parser.api_version
                           and source["parser_schema_version"] == self.parser.schema_version
                           and source["plugin_version"] == self._current_plugin_version(source["plugin_id"]))
            needs_retry = (source["document_status"] in {"unsupported", "failed", "cancelled"}
                           or source["import_status"] != "committed")
            if same_parser and not needs_retry:
                skipped.append(source["original_name"])
                continue
            eligible.append(document_id)
            if source["source_folder"]:
                folders.append((document_id, source["source_folder"]))
        if not eligible:
            return None, tuple(skipped)
        job = self.start_import(ImportStart(tuple(eligible), source_folders=tuple(folders)))
        return job, tuple(skipped)

    def _current_plugin_version(self, plugin_id):
        metadata = next((item for item in self.parser.registry.metadata() if item.plugin_id == plugin_id), None)
        return getattr(metadata, "version", None) if metadata else None

    def start_reparse(self, document_ids=None):
        """Gespeicherte Belege ergänzend nachauswerten: die ausgewählten, ohne Angabe alle übernommenen (V10-487)."""
        available = self.store.reparse_documents()
        selected = tuple(dict.fromkeys(document_ids)) if document_ids is not None else tuple(document_id for _, document_id in available)
        if not selected:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bitte mindestens einen Beleg für die Nachauswertung auswählen")
        import_by_document = {document_id: import_id for import_id, document_id in available}
        if any(document_id not in import_by_document for document_id in selected):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ausgewählter Beleg gehört nicht zu einem übernommenen Import")
        documents = tuple((import_by_document[document_id], document_id) for document_id in selected)
        with self._reparse_start:
            running = getattr(self, "_reparse_future", None)
            if running is None or running.done():
                # V10-495: Konnte ein Lauf sein Ende nicht mehr speichern, sperrte er bis zum Neustart jeden weiteren.
                self.store.interrupt_reparse_runs()
            run_id = uuid4().hex
            self.store.create_reparse_run(run_id, self.parser.package_version, len(documents))
            with self._lock:
                self._reparse_future = self._reparse_executor.submit(self._run_reparse, run_id, documents)
        return self.store.get_latest_reparse()

    def list_unsupported_documents(self):
        """Belege übernommener Importe, die bisher in jedem Lauf als „nicht unterstützt“ abgelehnt wurden.

        Die Nachauswertung erreicht sie nicht (keine Buchung, keine Belegzuordnung); nach einem Parser-Update lassen sie
        sich mit start_import(ImportStart(ids)) ohne neues Hochladen erneut einlesen.

        V10-436: ohne Prüfsumme je Datei; sie wird beim Einlesen geprüft. Eine fehlende Datei sperrt damit nicht die Liste."""
        document_ids = self._unsupported_document_ids()
        files = self.store.document_files(document_ids)
        return tuple(files[document_id][0] for document_id in document_ids if document_id in files)

    def count_unsupported_documents(self) -> int:
        """Anzahl wie list_unsupported_documents, ohne Metadaten und Dateiprüfung je Beleg (Importseite, 30.11.2026)."""
        return len(self._unsupported_document_ids())

    def _unsupported_document_ids(self) -> list[str]:
        connection = self.store.connect()
        try:
            ids = [row[0] for row in connection.execute(
                "SELECT jd.document_id FROM import_job_documents jd JOIN import_jobs j ON j.job_id=jd.job_id "
                "JOIN imports i ON i.import_id=j.import_id WHERE i.status='committed' GROUP BY jd.document_id "
                # Nur Läufe übernommener oder noch offener Importe zählen als „erkannt“; eine verworfene oder
                # zurückgenommene Vorschau gibt den Beleg wieder frei (Nutzerbefund 20.11.2026).
                "HAVING SUM(jd.status<>'unsupported')=0 AND NOT EXISTS (SELECT 1 FROM import_job_documents other "
                "JOIN import_jobs other_job ON other_job.job_id=other.job_id "
                "JOIN imports other_import ON other_import.import_id=other_job.import_id "
                "WHERE other.document_id=jd.document_id AND other.status<>'unsupported' "
                "AND other_import.status IN ('started','preview','committed')) ORDER BY jd.document_id")]
        finally:
            connection.close()
        return ids

    def wait_reparse(self, timeout=None):
        future = getattr(self, "_reparse_future", None)
        if future is not None:
            future.result(timeout=timeout)
        return self.store.get_latest_reparse()

    def _reparse_bookings(self, import_id, document_id, items) -> dict:
        """Buchungsarten, Käufe und Tranchen eines nachausgewerteten Belegs in einer Transaktion ergänzen."""
        # V10-208: Buchungsart je Geldposition mit dem aktuellen Parser nachtragen (nur fehlende Werte).
        with self.store.transaction() as connection:
            unknown_purchases_before = self.store._unknown_purchase_keys(connection)
            filled = fill_cash_movement_types(connection, import_id, tuple(items), "reparse")
            # Parserauftrag 4.71: Krypto-Kauf laut Baader-Auszug nachtragen (nur offene Geldbuchungen).
            now = datetime.now().astimezone().isoformat()
            crypto_counts, crypto_touched = book_statement_purchases(self.store, connection, import_id, tuple(items), now)
            security_counts, security_touched = book_statement_purchases(
                self.store, connection, import_id, tuple(items), now, securities=True)
            if security_touched or crypto_touched:
                revision = self.store._bump_metadata_revision(connection)
                self.store._refresh_balance_index_assets(connection, security_touched | crypto_touched, revision)
            if any(HELD_COUNT in key for key in (*crypto_counts, *security_counts)):
                revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
                self.store._sync_online_purchases(connection, revision, now)  # V10-492: Hinweis am wartenden Kauf
            filled = {**filled, **crypto_counts, **security_counts}
            # FNZ-VL-Kauf und Wiederanlage (7. Dezember 2026): fehlende Tranchen nachtragen.
            filled = {**filled, **self.store.backfill_printed_settlement_lots(connection, document_id, tuple(items))}
            # Prüfbefund B1: neu erkannter Kauf ohne Stückzahl macht die Depotreihe unvollständig.
            self.store._refresh_unknown_purchase_series(
                connection, unknown_purchases_before,
                connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0])
        return filled

    def _run_reparse(self, run_id, documents):
        from portman_v10.infrastructure.background import is_database_locked, with_lock_retry

        def retry(call):
            """V10-494: Schreibt gerade ein anderer Auftrag lange, wartet die Nachauswertung, statt den Beleg auszulassen."""
            return with_lock_retry(call, self._reparse_sleep)

        def progress():
            try:
                self.store.update_reparse_run(run_id, processed, counts)
            except sqlite3.OperationalError as error:
                if not is_database_locked(error):  # Eine ausgelassene Zwischenanzeige ist kein Grund zum Abbruch
                    raise

        counts, partial = {}, {}
        processed = 0
        sales, locked = [], []

        def add(values):
            for key, value in values.items():
                counts[key] = counts.get(key, 0) + value

        def evaluate(import_id, document_id) -> bool:
            """Wertet einen Beleg nach; falsch, wenn eine Sperre das auch nach allen Wiederholungen verhinderte."""
            metadata = None
            added = partial.setdefault(document_id, {})
            try:
                metadata, internal_path = retry(lambda: self.storage.internal_path(document_id))
                result, items, _warnings = retry(lambda: self.parser.parse_path(document_id, str(internal_path), metadata.name, None))
                supported_addendum = (result.status == "information" and result.plugin_id == "user.ing-wertpapiere"
                                      and result.handler_id == "verlustverrechnung_zusatzbeleg")
                if document_id in unsupported and items and not supported_addendum:
                    # Bisher abgelehnt, jetzt erkannt: nicht automatisch buchen, sondern zum erneuten Einlesen melden.
                    add({"bisher abgelehnt, jetzt erkannt (erneut einlesen)": 1})
                    counts[f"Beleg {metadata.name}: jetzt erkannt; normaler Import mit Vorschau erforderlich"] = 1
                    return True
                for step in (lambda: self.store.enrich_document_from_reparse(import_id, document_id, tuple(items)),
                             lambda: self._reparse_bookings(import_id, document_id, tuple(items))):
                    values = retry(step)
                    add(values)
                    for key, value in values.items():
                        added[key] = added.get(key, 0) + value
                if any(item.kind == "SELL" and item.plugin_id == "fnz.finvesto" for item in items):
                    sales.append((document_id, tuple(items)))
                done = ", ".join(f"{key} {added[key]}" for key in sorted(added) if added[key] > 0) or "keine Ergänzung nötig"
                counts[f"Beleg {metadata.name}: {done}"] = 1
            except (ApplicationError, OSError, sqlite3.Error) as error:
                if is_database_locked(error):
                    return False
                unreadable = isinstance(error, ApplicationError)
                add({"nicht lesbar" if unreadable else "Fehler": 1})
                if metadata is not None:
                    counts[f"Beleg {metadata.name}: {'nicht lesbar' if unreadable else 'technischer Fehler'}; unverändert"] = 1
            return True

        try:
            unsupported = set(retry(self._unsupported_document_ids))
            for entry in documents:
                if evaluate(*entry):
                    processed += 1
                else:
                    locked.append(entry)  # V10-495: am Ende noch einmal, statt den Beleg still auszulassen
                if (processed + len(locked)) % 10 == 0:
                    progress()
            skipped = [entry for entry in locked if not evaluate(*entry)]
            processed += len(locked) - len(skipped)
            # FNZ-Verkäufe erst nach allen Kauftranchen des Laufs FIFO zuordnen (Reihenfolge der Belege ist beliebig).
            def allocate_sales():
                added = []
                with self.store.transaction() as connection:
                    for document_id, items in sales:
                        added.extend(self.store.backfill_reference_credit_sales(connection, document_id, items).items())
                return added

            for key, value in retry(allocate_sales):
                counts[key] = counts.get(key, 0) + value
            if skipped:
                counts["wegen gesperrter Datenbank ausgelassen"] = len(skipped)
            retry(lambda: self.store.update_reparse_run(run_id, processed, counts, "failed" if skipped else "completed",
                                                        f"{len(skipped)} Belege wegen gesperrter Datenbank ausgelassen; bitte erneut starten"
                                                        if skipped else None))
        except Exception as error:  # Lauf bleibt nachvollziehbar statt still abzubrechen
            reason = type(error).__name__
            if is_database_locked(error):
                reason = "Datenbank war zu lange gesperrt; bitte erneut starten"
            elif isinstance(error, sqlite3.OperationalError):
                reason = f"{reason}: {error}"  # z. B. voller Datenträger
            retry(lambda: self.store.update_reparse_run(run_id, processed, counts, "failed", reason))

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
        """Anwendungsschnittstelle; SQL bleibt im SQLiteStore gekapselt.

        Danach werden Buchungen früher zurückgenommener Importe mit zurückgenommen, die durch diese Rücknahme herrenlos
        geworden sind (gleiche Rücknahmeprüfung, je Import ein eigener Plan)."""
        report = self.store.execute_rollback(command)
        if not report.replayed:
            self._complete_orphaned_rollbacks(command.request_id)
            self._pair_transfer_legs_quietly()
        return report

    def _complete_orphaned_rollbacks(self, request_id, rounds=3):
        from portman_v10.application.contracts import ExecuteRollback, RollbackSelection

        for _round in range(rounds):
            orphaned = self.store.orphaned_rollback_imports()
            if not orphaned:
                return
            for import_id in orphaned:
                try:
                    plan = self.store.preview_rollback(RollbackSelection((import_id,)))
                    self.store.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, f"{request_id}:orphan:{import_id}"))
                except ApplicationError:
                    continue

    def get_overview(self, as_of, account_ids=(), *, include_zero=True):
        """Liefert Bestände über den Anwendungsadapter aus dem persistenten Index."""
        return self.store.get_overview(as_of, account_ids, include_zero=include_zero)

    def rebuild_derived_balances(self, expected_data_revision):
        """Baut nur Bestandsindex und Reportabgleich aus gespeicherten Quellbuchungen neu auf."""
        return self.store.rebuild_derived_balances(expected_data_revision)

    def get_depot_holdings(self, as_of, account_ids=(), *, include_history=True, include_closed=True,
                           include_combined=False, include_costs=True, include_evidence=True):
        """Liefert Bankbestand, Fortschreibung und Herkunft der Depotpositionen.

        include_history=False lässt report_history leer – für Ansichten ohne Abweichungsliste (Stichtagsblättern).
        include_closed=False lässt vollständig ausgebuchte Positionen (bekannter Bestand 0) samt ihren Summenanteilen weg."""
        from portman_v10.application.depot_totals import with_position_values

        # Im Rechenstand je Datenstand (20.12.2026): Bestand, Abgleich und Dashboard riefen die Depotbestände bei jedem
        # Seitenaufruf neu ab (0,5–1,5 s). Nie als veralteter Stand gezeigt: nach einem Import zählt der neue Bestand.
        flags = (bool(include_history), bool(include_closed), bool(include_combined), bool(include_costs),
                 bool(include_evidence))
        return self._stored(
            "depotbestand", (as_of, tuple(account_ids), flags),
            lambda: with_position_values(self.store.get_depot_holdings(
                as_of, account_ids, include_history=include_history, include_closed=include_closed,
                include_costs=include_costs, include_evidence=include_evidence), include_combined),
            allow_stale=False)

    def get_wealth_by_institution(self, as_of):
        """Seite Banken (10. Dezember 2026: Rechnung im Kern): aktive Konten je Bank, Geldkonten aus der Übersicht,
        Depots mit Kurswert inkl. berechneter Werte (Nutzerentscheidung 8. Dezember 2026), Summen je Währung.
        Im Rechenstand abgelegt (20.12.2026, Dashboard)."""
        return self._stored("vermoegen-institut", (as_of,), lambda: self._wealth_by_institution(as_of))

    def get_profile_value_history(self, as_of, date_from=None, kind="cash", progress=None):
        """Historische EUR-Kennzahlen des gesamten Profils, nach derselben Logik wie im Dashboard-Kopf."""
        if kind not in {"cash", "wealth"}:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Unbekannte Vermögensansicht")
        if date_from is not None and (date_from > as_of or date_from == date.min):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ungültiger Zeitraum")
        return self._stored("vermoegen-institut", (as_of, "history", kind, date_from),
                            lambda: self._profile_value_history(as_of, date_from, kind, progress),
                            allow_stale=False)

    def _profile_value_history(self, as_of, date_from, kind, progress):
        from portman_v10.application.contracts import Overview
        from portman_v10.application.institution_totals import profile_history_dates, profile_value_point, wealth_by_institution

        first = self.store.profile_balance_start(as_of, cash_only=kind == "cash")
        days = profile_history_dates(first, as_of, date_from)
        accounts, cursor = [], None
        while True:
            page = self.list_accounts(cursor, 500)
            accounts.extend(account for account in page.items if account.kind == "cash")
            cursor = page.next_cursor
            if cursor is None:
                break
        cash_ids = tuple(account.account_id for account in accounts if account.active and account.include_in_total)
        points = []
        for index, day in enumerate(days, 1):
            if kind == "cash":
                overview = self.get_overview(day, cash_ids) if cash_ids else Overview(day, 0, ())
                totals = wealth_by_institution(tuple(accounts), overview, {}).cash
            else:
                totals = self.get_wealth_by_institution(day).wealth
            points.append(profile_value_point(day, totals))
            if progress is not None:
                progress(index, len(days))
        return tuple(points)

    def transaction_count(self):
        """Gesamtzahl aller Buchungen (Navigationszähler), im Rechenstand je Datenstand abgelegt (20.12.2026)."""
        from portman_v10.application.contracts import Search

        return self._stored("buchungsanzahl", (),
                            lambda: getattr(self.search_transactions(Search(limit=1)), "total_count", None))

    def _wealth_by_institution(self, as_of):
        from dataclasses import replace
        from portman_v10.application.depot_totals import market_value_totals_with_calculated
        from portman_v10.application.institution_totals import wealth_by_institution

        accounts, cursor = [], None
        while True:
            page = self.list_accounts(cursor, 500)
            accounts.extend(page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        overview = self.get_overview(as_of)
        holdings = self.get_depot_holdings(as_of, (), include_history=False, include_closed=False,
                                           include_costs=False, include_evidence=False)
        by_depot: dict[str, list] = {}
        for item in holdings.items:
            by_depot.setdefault(item.account_id, []).append(item)
        market = {depot_id: market_value_totals_with_calculated(tuple(items)) for depot_id, items in by_depot.items()}
        result = wealth_by_institution(tuple(accounts), overview, {key: totals for key, (totals, _counts) in market.items()},
                                       {key: counts for key, (_totals, counts) in market.items()})
        return replace(result, data_revision=overview.data_revision)

    def list_unknown_quantity_purchases(self, depot_account_id=None):
        """Käufe laut Kontobuchung ohne belegte Stückzahl, mit Vorschlag aus zwei Reports (Nutzerentscheidung 29.11.2026)."""
        return self.store.list_unknown_quantity_purchases(depot_account_id)

    def resolve_unknown_quantities(self, command):
        """Stückzahlen offener Käufe nach Nutzerbestätigung nachtragen, einzeln oder gesammelt."""
        return self.store.resolve_unknown_quantities(command)

    def get_depot_activity(self, account_id, instrument_id, as_of, date_from=None):
        """Liefert belegte Erträge, Steuern und Gebühren je Depotposition."""
        return self.store.get_depot_activity(account_id, instrument_id, as_of, date_from)

    def get_instrument_result(self, instrument_id, as_of):
        """V10-125: Kosten und Ergebnis je Instrument und Depot."""
        return self.store.get_instrument_result(instrument_id, as_of)

    def list_instrument_activities(self, instrument_id, kinds=(), cursor=None, limit=50):
        """V10-177: Vorgänge zu einem Wertpapier, neueste zuerst, seitenweise."""
        return self.store.list_instrument_activities(instrument_id, kinds, cursor, limit)

    def get_instrument_report_history(self, instrument_id, as_of):
        """V10-178: Finanzreport-Stände eines Wertpapiers je Depot bis zum Stichtag."""
        return self.store.get_instrument_report_history(instrument_id, as_of)

    def set_instrument_ter(self, instrument_id, ter_percent, expected_revision):
        """V10-180: TER-Satz (% p. a.) eines Wertpapiers setzen oder mit None löschen."""
        return self.store.set_instrument_ter(instrument_id, ter_percent, expected_revision)

    def get_factsheet_cache(self, isins):
        return self.store.get_factsheet_cache(isins)

    def save_factsheet_cache(self, value):
        return self.store.save_factsheet_cache(value)

    def load_factsheet(self, isin):
        """TER und Ausschüttungsart einer ISIN vom Factsheet-Dienst holen (nicht gespeichert); RuntimeError bei Abruffehler.
        Liegt hinter dem Workflow, damit die Weboberfläche keine Infrastruktur importiert (V10-101)."""
        from portman_v10.infrastructure.factsheet_api import load_factsheet

        return load_factsheet(isin)

    def get_depot_development(self, account_id, as_of):
        """V10-180: Entwicklung eines Depots je Jahr (Käufe, Verkäufe, Erträge, Steuern, Gebühren, TER-Schätzung)."""
        return self.store.get_depot_development(account_id, as_of)

    def list_depot_activities(self, account_id, kinds=(), cursor=None, limit=50, *, as_of=None):
        """V10-180: Zeitleiste aller Vorgänge eines Depots, neueste zuerst."""
        return self.store.list_depot_activities(account_id, kinds, cursor, limit, as_of=as_of)

    def list_unbooked_stock_changes(self, account_id, as_of):
        """V10-474: Zu- und Abgänge laut Depotbestand der Bank ohne passende Buchung."""
        return self.store.list_unbooked_stock_changes(account_id, as_of)

    def list_pending_purchases(self, account_id, as_of):
        return self.store.list_pending_purchases(account_id, as_of)

    def get_income_overview(self, as_of):
        """V10-179: Erträge brutto/netto je Jahr, Depot und Wertpapier samt Summen bis zum Stichtag."""
        return self.store.get_income_overview(as_of)

    def get_performance_bridge(self, date_from, date_to, account_ids=(), currency="EUR"):
        """V10-192: Berechnungsbrücke Anfangswert → Endwert (Vorlage Portfolio Performance)."""
        from portman_v10.infrastructure.performance_bridge import build_performance_bridge

        return self._stored("bruecke", (date_from, date_to, tuple(account_ids), currency),
                            lambda: build_performance_bridge(self.store, date_from, date_to, tuple(account_ids), currency))

    def get_period_returns(self, date_to, account_ids=(), currency="EUR", progress=None, *, date_from=None):
        """Monats-, Quartals- und Jahresrendite der Depots (Reiter Rendite, Nutzerentscheidung 9. Dezember 2026)."""
        from portman_v10.infrastructure.performance_bridge import build_period_returns

        params = (date_to, tuple(account_ids), currency) if date_from is None else (date_to, tuple(account_ids), currency, date_from)
        return self._stored("renditen", params,
                            lambda: build_period_returns(self.store, date_to, tuple(account_ids), currency, progress,
                                                         date_from=date_from))

    def get_instrument_returns(self, as_of, account_ids=(), currency="EUR", *, only_ready=False):
        """V10-399: TTWROR, IZF und Gewinn je Wertpapier seit dem ersten Kauf, auch für verkaufte.
        only_ready: nicht rechnen; None, wenn kein aktuelles Ergebnis gespeichert ist (V10-435)."""
        from portman_v10.infrastructure.performance_bridge import build_instrument_returns

        return self._stored("wertpapier-renditen", (as_of, tuple(account_ids), currency),
                            None if only_ready else lambda: build_instrument_returns(self.store, as_of, tuple(account_ids), currency))

    def get_price_history(self, instrument_id):
        """V10-401: Tagesschlusskurse in EUR vom Datenserver mit gleitenden Durchschnitten und Höchststand."""
        from portman_v10.application.price_history import price_history

        return price_history(*self._daily_closes(self.store.get_instrument(instrument_id)))

    def _daily_closes(self, instrument):
        data = self._comparison_data()
        closes, error = data.daily_closes(instrument.isin) if instrument.isin else ((), None)
        if not closes and error is None and instrument.asset_type == "crypto":
            for symbol in self._crypto_symbols(data._api(), instrument):
                closes, error = data.daily_closes(symbol)
                if closes or error:
                    break
        return closes, error

    def get_price_developments(self, as_of, periods, instrument_ids):
        """V10-429: Kursentwicklung je Zeitraum (Monate)."""
        from portman_v10.infrastructure.price_development import build_price_developments

        return self._from_closes("entwicklung", (as_of, tuple(periods), tuple(instrument_ids)),
                                 lambda: build_price_developments(self, as_of, tuple(periods), tuple(instrument_ids)))

    def get_volatilities(self, as_of, instrument_ids):
        """V10-435: Volatilität p. a. aus den Tageskursen der letzten 12 Monate im Kurscache."""
        from portman_v10.infrastructure.price_development import build_volatilities

        return self._from_closes("volatilitaet", (as_of, tuple(instrument_ids)),
                                 lambda: build_volatilities(self, as_of, tuple(instrument_ids)))

    def _from_closes(self, name, params, build):
        """Jüngstes Ergebnis aus dem Kurscache merken; Datenstand = Datenrevision und Änderungszeit des Kurscaches."""
        cache = self.store.path.parent / "market_cache.sqlite"
        with closing(self.store.connect()) as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        key = (*params, revision, cache.stat().st_mtime_ns if cache.exists() else None)
        known = self.__dict__.setdefault("_close_results", {})
        remembered = known.get(name)
        if remembered is None or remembered[0] != key:
            remembered = known[name] = (key, build())
        return remembered[1]

    def get_price_marks(self):
        """V10-400: Kursmarken von Hand (untere und obere Grenze in EUR) je Wertpapier."""
        from portman_v10.infrastructure.price_marks import load_marks

        return load_marks(self.store.path.parent)

    def save_price_marks(self, instrument_id, value):
        from portman_v10.infrastructure.price_marks import save_marks

        self.store.get_instrument(instrument_id)
        save_marks(self.store.path.parent, instrument_id, value)
        self._setting_saved("Kursmarken")

    def get_mark_quotes(self, instrument_ids, today=None):
        """Letzter bekannter Kurs in EUR je Wertpapier; ist der gespeicherte alt, der Schlusskurs des Datenservers."""
        from portman_v10.infrastructure.price_marks import latest_quotes

        return latest_quotes(self, tuple(instrument_ids), today or date.today())

    def get_capital_overview(self, date_to, account_ids=(), currency="EUR", progress=None):
        """Reiter Kapital: Kennzahlen, Kapitalfluss und Jahreszeilen aus den Kapitalmonaten (None = kein Bestand)."""
        from portman_v10.application.capital_overview import capital_overview

        return capital_overview(self.get_period_returns(date_to, account_ids, currency, progress))

    def get_portfolio_weighting(self, as_of, account_ids=(), currency="EUR", slots=8):
        """Gewichtung der offenen Positionen je Wertpapier, Anlageklasse, Depot und Kurswährung (Reiter Gewichtung).
        Im Rechenstand abgelegt (20.12.2026: Dashboard und Reiter Gewichtung rechneten den Bestand je Aufruf neu)."""
        return self._stored("gewichtung", (as_of, tuple(account_ids), currency, slots),
                            lambda: self._portfolio_weighting(as_of, account_ids, currency, slots))

    def _portfolio_weighting(self, as_of, account_ids, currency, slots):
        from portman_v10.application.portfolio_analysis import asset_types, portfolio_weighting

        holdings = self.get_depot_holdings(as_of, tuple(account_ids), include_history=False, include_closed=False,
                                           include_costs=False, include_evidence=False)
        return portfolio_weighting(holdings, asset_types(self.list_instruments), currency, slots, tuple(account_ids))

    def get_performance_map(self, as_of, account_ids=(), currency="EUR"):
        """Performance Map: Kurswert und Tagesveränderung je Wertpapier, gruppiert nach Anlageklasse (im Rechenstand)."""
        return self._stored("performance-map", (as_of, tuple(account_ids), currency),
                            lambda: self._performance_map(as_of, account_ids, currency))

    def _performance_map(self, as_of, account_ids, currency):
        from portman_v10.application.portfolio_analysis import asset_types, performance_map

        holdings = self.get_depot_holdings(as_of, tuple(account_ids), include_history=False, include_closed=False,
                                           include_costs=False, include_evidence=False)
        return performance_map(holdings, asset_types(self.list_instruments), currency)

    def get_dashboard_returns(self, as_of, account_ids=(), currency="EUR", progress=None, weighting=None, *, date_from=None):
        """Dashboard: Kapital, Wertzuwachs-Quote, kumulierte Rendite und Brücke seit dem ersten Kapitalmonat."""
        # Als Ganzes abgelegt, damit ein alter Stand in sich stimmig bleibt (Rendite und Gesamtwert desselben Datenstands).
        params = (as_of, tuple(account_ids), currency) if date_from is None else (as_of, tuple(account_ids), currency, date_from)
        return self._stored("dashboard", params,
                            lambda: self._dashboard_returns(as_of, account_ids, currency, progress, weighting, date_from))

    def _dashboard_returns(self, as_of, account_ids, currency, progress, weighting, date_from=None):
        from portman_v10.application.portfolio_analysis import dashboard_returns

        returns = self.get_period_returns(as_of, tuple(account_ids), currency, progress,
                                          **({"date_from": date_from} if date_from is not None else {}))
        scope = tuple(sorted(account_ids))
        if (weighting is not None and weighting.as_of == as_of and weighting.currency == currency
                and weighting.data_revision == returns.data_revision and weighting.account_ids == scope):
            total = weighting.dimensions[0].total
        else:
            total = self.get_portfolio_weighting(as_of, account_ids, currency).dimensions[0].total
        return dashboard_returns(returns, total, lambda date_from: self.get_performance_bridge(
            date_from, as_of, returns.account_ids, currency).categories)

    # Vorberechnete Ansichten (docs/Hintergrunddienst.md, Stufe 3) ------------------------------------------------
    def get_result_stamp(self) -> str:
        """Datenrevision + Fingerabdruck der Buchungsarten (die Nachauswertung ergänzt sie ohne neue Revision) +
        Rechenversion. Kurse und Wechselkurse erhöhen die Datenrevision."""
        connection = self.store.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            count, last = connection.execute("SELECT COUNT(*),MAX(rowid) FROM position_cash_types").fetchone()
        finally:
            connection.close()
        return f"{revision}:{count}:{last}:{self._result_code}"

    @staticmethod
    def _at_result_revision(value, stamp: str):
        """Validierte Werte bekommen bei Rückgabe den aktuellen Revisionsbezug für die Anwendungsoberfläche."""
        revision = int(stamp.split(":", 1)[0])
        if is_dataclass(value) and getattr(value, "data_revision", None) not in (None, revision):
            updates = {"data_revision": revision}
            capital = getattr(value, "capital", None)
            if is_dataclass(capital) and getattr(capital, "data_revision", None) is not None:
                updates["capital"] = replace(capital, data_revision=revision)
            return replace(value, **updates)
        return value

    def _dependencies(self, stamp: str):
        state = self._result_local
        cached = getattr(state, "dependencies", None)
        if cached is None or cached.stamp != stamp:
            state.dependencies = cached = ResultDependencies(self.store, stamp)
        return cached

    def _result_detail(self, kind, params, dep, elapsed, own):
        from portman_v10.application.contracts import PrecomputeDetail

        labels = {"depotbestand": "Depotbestand", "vermoegen-institut": "Vermögen je Bank", "buchungsanzahl": "Buchungszahl",
                  "bruecke": "Performance-Brücke", "renditen": "Rendite und Kapital", "gewichtung": "Gewichtungsanalyse",
                  "performance-map": "Performance-Map", "dashboard": "Dashboard-Rendite", "gebuehren": "Fondsgebühren",
                  "wertpapier-renditen": "Rendite je Wertpapier",
                  "dividenden": "Dividenden", "steuerjahr": "Steuerjahresübersicht", "steuern": "Steueranalyse",
                  "verrechnungslaeufe": "Verrechnungsläufe", "verlusttopf-aktivitaet": "Verlusttopfbewegungen",
                  "vorabpauschale": "Vorabpauschalen-Prognose"}
        names = getattr(self._result_local, "account_names", {})
        scope, period, variant = "", "", ""
        if dep is not None:
            scope = ", ".join(names.get(account, account) for account in dep.accounts) or "Alle Depots"
            if dep.end:
                period = date.fromisoformat(dep.end).strftime("%d.%m.%Y")
            if dep.tax_year is not None:
                period = str(dep.tax_year)
                subjects = getattr(self._result_local, "tax_names", {})
                scope = subjects.get(dep.subject, dep.subject) if dep.subject else "Alle Steuerbezüge"
        if kind in {"vermoegen-institut", "buchungsanzahl"}:
            scope = "Alle Konten"
        if kind == "vorabpauschale":
            scope = "Alle Steuerbezüge"
        if kind == "bruecke":
            period = f"{params[0]:%d.%m.%Y} – {params[1]:%d.%m.%Y}"
        if kind in {"dashboard", "renditen"} and len(params) > 4 and isinstance(params[3], date):
            period = f"{params[3]:%d.%m.%Y} – {params[0]:%d.%m.%Y}"
        if kind == "depotbestand":
            history, closed, combined, costs, evidence = params[2]
            variant = ", ".join(("mit Reportverlauf" if history else "Stichtagsbestand",
                                 "alle Positionen" if closed else "offene Positionen",
                                 "zusammengefasst" if combined else "je Depot",
                                 "mit Kosten" if costs else "ohne Kosten",
                                 "mit Belegen" if evidence else "ohne Belege"))
        if kind == "gebuehren":
            variant = "einschließlich verkaufter Positionen" if params[3] else "offene Positionen"
        if kind == "dividenden":
            variant = "Netto" if params[3] else "Brutto"
        return PrecomputeDetail(labels.get(kind, kind), scope, period, variant,
                                round(elapsed, 4), round(max(0.0, own), 4))

    def _stored(self, kind: str, params: tuple, compute, *, allow_stale: bool = True):
        """Gespeichertes Ergebnis gleicher oder nachgewiesen unveränderter Abhängigkeiten zurückgeben, sonst rechnen.

        Ein veraltetes, vom Hintergrund gepflegtes Ergebnis wird nur bei einem äußeren Aufruf gezeigt (Nutzerentscheidung:
        alter Stand mit Hinweis), nie als Baustein einer frischen Rechnung und nie im Vorberechnungslauf. Gespeichert wird
        nur, wenn sich der Datenstand während der Rechnung nicht geändert hat. compute=None: nur nachsehen, sonst None."""
        results = self.results
        if results is None:
            return compute() if compute else None
        state = self._result_local
        depth = getattr(state, "depth", 0)
        refresh = getattr(state, "refresh", None)  # Vorberechnungslauf: Menge der dabei aktuellen Schlüssel
        historical_day = getattr(state, "historical_day", None)
        current_run = refresh is not None and historical_day is None
        # Onlinekurse dürfen auch beim Wiederöffnen eines am Vortag berechneten Stichtags nur heute gelten.
        if kind in {"depotbestand", "vermoegen-institut", "bruecke", "renditen", "gewichtung", "performance-map", "dashboard",
                    "wertpapier-renditen"}:
            valuation_day = params[1] if kind == "bruecke" else params[0]
            current_valuation = valuation_day == date.today()
            params = (*params, current_valuation)
            if current_valuation:
                allow_stale = False
        key = f"{kind}|{params!r}"
        # Innerhalb einer Rechnung gilt der Stempel des äußersten Aufrufs (20.12.2026: je Abfrage eine eigene Verbindung
        # kostete den Reiter Steuern spürbar Zeit); ob die Daten gleich blieben, prüft der äußerste Aufruf nach der Rechnung.
        outer = getattr(state, "stamp", None) if depth else None
        stamp = outer if outer is not None else self.get_result_stamp()
        dep = dependency(kind, params)
        archive_day = historical_day
        if refresh is None and dep is not None and kind not in {"dividenden", "vorabpauschale", "buchungsanzahl"}:
            # Auch außerhalb der Monatsenden bereits aufgerufene historische Ansichten dauerhaft behalten.
            if dep.end and date.fromisoformat(dep.end) < date.today().replace(day=1):
                archive_day = dep.end
            elif dep.tax_year is not None and dep.tax_year < date.today().year:
                archive_day = f"{dep.tax_year:04d}-12-31"
        hit = results.get(key, archive_day)
        if hit is not None:
            current = hit.stamp == stamp
            if not current and self._dependencies(stamp).can_reuse(dep, hit.stamp):
                current = results.advance_stamp(key, hit.stamp, stamp, current_run)
            if current:
                if archive_day and not hit.archived:
                    results.mark_historical(archive_day, key)
                if refresh is not None and key not in refresh:
                    if not historical_day and not hit.precomputed:
                        results.mark_precomputed(key)
                    refresh.add(key)
                    if getattr(state, "reused", None) is not None:
                        state.reused.add(key)
                return self._at_result_revision(hit.value, stamp)
        if compute is None:
            return None
        # Nur einen Stand gleicher Rechenversion zeigen: Nach einer Codeänderung können gespeicherte Dataclasses andere
        # Felder haben; pickle setzt die alten Werte dann feldweise verschoben ein (15.12.2026, /neu/analyse).
        if (allow_stale and not archive_day and hit is not None and depth == 0 and refresh is None and hit.precomputed and self.serve_stale_results

                and hit.stamp.rsplit(":", 1)[-1] == self._result_code):
            return hit.value
        state.depth, previous, state.stamp = depth + 1, getattr(state, "stamp", None), stamp
        timing = getattr(state, "timing_stack", None)
        if timing is not None:
            timing.append([time.perf_counter(), 0.0])
        try:
            value = compute()
        finally:
            state.depth, state.stamp = depth, previous
            if timing is not None:
                started, child_seconds = timing.pop()
                elapsed = time.perf_counter() - started
                if timing:
                    timing[-1][1] += elapsed
        if outer is not None or self.get_result_stamp() == stamp:
            results.put(key, kind, stamp, value, current_run, dep.to_json() if dep else None)
            if archive_day:
                results.mark_historical(archive_day, key)
            if refresh is not None:
                refresh.add(key)
                if getattr(state, "recomputed", None) is not None:
                    state.recomputed.add(key)
                if timing is not None:
                    state.details.append(self._result_detail(kind, params, dep, elapsed, elapsed - child_seconds))
        return value

    def precompute_views(self, as_of, should_stop=None, *, historical=False):
        """Rechnet die Ansichten des Stichtags vor: „alle Depots“ und jedes aktive Depot einzeln (Rendite, Dashboard,
        Gebühren) sowie Steuern des laufenden und des Vorjahres und die Vorabpauschalen-Prognose."""
        from portman_v10.application.contracts import PrecomputeReport

        if self.results is None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Für dieses Profil ist kein Rechenstand eingerichtet.")
        begin, stamp = time.monotonic(), self.get_result_stamp()
        depots, account_names, cursor = [], {}, None
        historic_depots = self._historical_depots(as_of) if historical else set()
        while True:
            page = self.list_accounts(cursor, 500)
            account_names.update((item.account_id, item.name) for item in page.items)
            depots.extend(item.account_id for item in page.items if item.kind == "position"
                          and (item.account_id in historic_depots if historical else item.active))
            cursor = page.next_cursor
            if cursor is None:
                break
        tax_names, cursor = {}, None
        while True:
            page = self.list_tax_subjects(cursor, 500)
            tax_names.update((item.tax_subject_id, item.owner_label) for item in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break

        def holdings(scope):
            # Depotbestände wie von Bestand, Abgleich und Dashboard abgefragt (20.12.2026)
            return [(lambda: self.get_depot_holdings(as_of, scope, include_history=False)),
                    (lambda: self.get_depot_holdings(as_of, scope, include_history=False, include_closed=False,
                                                     include_combined=True)),
                    (lambda: self.get_depot_holdings(as_of, scope, include_history=True, include_closed=True,
                                                     include_costs=False, include_evidence=True))]

        def views(scope):
            return [(lambda: self.get_dashboard_returns(as_of, scope, "EUR")),  # rechnet Renditen und Gewichtung mit
                    (lambda: self.get_period_returns(as_of, scope, "EUR")),
                    (lambda: self.get_instrument_returns(as_of, scope, "EUR")),
                    (lambda: self.get_portfolio_weighting(as_of, scope, "EUR")),
                    (lambda: self.get_performance_map(as_of, scope, "EUR")),
                    (lambda: self.get_fund_costs(as_of, scope, "EUR", False))]

        # Reihenfolge nach Wichtigkeit (21.12.2026): zuerst, was Dashboard, Bestand und Abgleich für „alle Depots“
        # brauchen (schnell), dann die Analyse aller Depots, die Steuern und zuletzt die Einzeldepots.
        scopes = [(depot,) for depot in sorted(depots)]
        jobs = holdings(()) + [lambda: self.get_wealth_by_institution(as_of)]
        if not historical:
            jobs.append(self.transaction_count)
        jobs += [lambda scope=scope: self.get_depot_holdings(as_of, scope, include_history=False) for scope in scopes]
        jobs += views(())
        if not historical:
            jobs.append(lambda: self.get_dividend_calendar(as_of))
            jobs += [lambda: self.get_tax_analysis(as_of.year, None), lambda: self.get_tax_analysis(as_of.year - 1, None),
                     lambda: self.forecast_advance_tax(as_of),
                     lambda: self.get_net_efficiency(as_of)]  # füllt die Jahresbausteine der Reiter „Gebühren“ und „Steuern“ (V10-387)
            for year in range(self.first_loss_pot_reference_year(as_of.year), as_of.year + 1):
                jobs += [lambda year=year: self.list_loss_offsets(year), lambda year=year: self.list_loss_pot_activity(year)]
        elif as_of.month == 12:
            # Abgeschlossene Steuerjahre einmal je Jahresende; keine historische Prognose mit heutigen Annahmen.
            jobs += [lambda: self.get_tax_analysis(as_of.year, None), lambda: self.list_loss_offsets(as_of.year),
                     lambda: self.list_loss_pot_activity(as_of.year)]
        for scope in scopes:
            jobs += holdings(scope)[1:] + views(scope)
        computed, failed, messages = 0, 0, []
        self._result_local.refresh = done = set()
        self._result_local.recomputed = recomputed = set()
        self._result_local.reused = reused = set()
        self._result_local.details = details = []
        self._result_local.timing_stack = []
        self._result_local.account_names = account_names
        self._result_local.tax_names = tax_names
        self._result_local.historical_day = as_of.isoformat() if historical else None
        self._precompute_running = True
        try:
            for job in jobs:
                if (should_stop is not None and should_stop()) or self.get_result_stamp() != stamp:
                    break  # Beenden bzw. Daten geändert: Lauf abbrechen, der nächste Takt beginnt neu
                try:
                    job()
                    computed += 1
                except ApplicationError as failure:  # z. B. Depot ohne Bestand: Ansicht rechnet bei Bedarf selbst
                    failed += 1
                    messages.append(failure.message)
            complete = computed + failed == len(jobs) and self.get_result_stamp() == stamp
            if complete:
                # Innere, bereits vorberechnete Ergebnisse werden bei einem übernommenen äußeren Ergebnis nicht aufgerufen.
                # Ihre Metadaten prüfen, damit sie auch bei späterer direkter Nutzung erhalten bleiben.
                members = (self.results.historical_members(as_of.isoformat()) if historical else self.results.dependencies())
                for key, old_stamp, encoded in members:
                    if key in done:
                        continue
                    try:
                        dep = Dependency.from_json(encoded)
                    except (ValueError, TypeError):
                        continue
                    if dep is None or (dep.end is not None and dep.end != as_of.isoformat()):
                        continue
                    if dep.tax_year is not None and dep.tax_year > as_of.year + 1:
                        continue
                    if dep.accounts and not set(dep.accounts) <= set(depots):
                        continue
                    if self._dependencies(stamp).can_reuse(dep, old_stamp):
                        if old_stamp == stamp or self.results.advance_stamp(key, old_stamp, stamp, not historical):
                            done.add(key)
                            reused.add(key)
                complete = self.get_result_stamp() == stamp
                if complete:
                    if historical:
                        complete = self.results.complete_historical(as_of.isoformat(), stamp, done, failed)
                    else:
                        self.results.prune(done)
        finally:
            self._result_local.refresh = None
            self._result_local.recomputed = self._result_local.reused = None
            self._result_local.details = self._result_local.timing_stack = None
            self._result_local.historical_day = None
            self._precompute_running = False
        return PrecomputeReport(computed, failed, round(time.monotonic() - begin, 1), complete,
                                tuple(messages[:5]), len(recomputed), len(reused), stamp if complete else None, tuple(details))

    def _historical_dates(self, today: date) -> tuple[date, ...]:
        """Abgeschlossene Kalendermonate seit dem ersten belegten Geld- oder Depotbestand."""
        connection = self.store.connect()
        try:
            first = connection.execute(
                "SELECT MIN(day) FROM (SELECT MIN(effective_date) day FROM positions "
                "UNION ALL SELECT MIN(as_of) FROM balance_index UNION ALL SELECT MIN(as_of) FROM depot_report_snapshots)"
            ).fetchone()[0]
        finally:
            connection.close()
        if first is None:
            return ()
        start = date.fromisoformat(first)
        month = today.replace(day=1) - timedelta(days=1)
        dates = []
        while month >= start:
            dates.append(month)
            month = month.replace(day=1) - timedelta(days=1)
        return tuple(dates)

    def _historical_depots(self, as_of: date) -> set[str]:
        connection = self.store.connect()
        try:
            stichtag = as_of.isoformat()
            return {row[0] for row in connection.execute(
                "SELECT account_id FROM positions WHERE instrument_id IS NOT NULL AND effective_date<=? UNION "
                "SELECT account_id FROM balance_index WHERE instrument_id IS NOT NULL AND as_of<=? UNION "
                "SELECT depot_account_id FROM depot_report_snapshots WHERE as_of<=?", (stichtag,) * 3)}
        finally:
            connection.close()

    def get_historical_precompute_status(self, today: date):
        from portman_v10.application.contracts import HistoricalPrecomputeStatus

        if self.results is None:
            return HistoricalPrecomputeStatus(0, 0, None, 0)
        stamp = self.get_result_stamp()
        dates, members, count = self.results.historical_overview(stamp)
        planned = self._historical_dates(today)
        pending = [day for day in planned if dates.get(day.isoformat(), (None,))[0] != stamp
                   or members.get(day.isoformat(), (0, 0))[1]
                   or (day.isoformat() not in members and not dates.get(day.isoformat(), (None, 0))[1])]
        upcoming = next((day for day in pending if day.isoformat() not in dates), pending[0] if pending else None)
        failures = sum(bool(marker[1]) for day, marker in dates.items() if marker[0] == stamp)
        return HistoricalPrecomputeStatus(len(planned), len(planned) - len(pending),
                                          upcoming.isoformat() if upcoming else None, count, failed_months=failures)

    def next_historical_date(self, today: date) -> date | None:
        if self.results is None:
            return None
        stamp = self.get_result_stamp()
        dates, members, _count = self.results.historical_index()
        validated = []
        next_day = None
        new_day = None
        for day in self._historical_dates(today):
            key = day.isoformat()
            marker = dates.get(key)
            rows = members.get(key, ())
            if marker is not None and marker[0] == stamp and (rows or marker[1]) and all(row[1] == stamp for row in rows):
                continue
            if marker is None and new_day is None:
                new_day = day
            if marker is not None and marker[1] == 0 and rows:
                try:
                    valid = all(old_stamp is not None and self._dependencies(stamp).can_reuse(
                        Dependency.from_json(encoded), old_stamp) for _key, old_stamp, encoded in rows)
                except (ValueError, TypeError):
                    valid = False
                if valid:
                    validated.append((key, marker[0], rows))
                    continue
            if next_day is None:
                next_day = day
        if self.get_result_stamp() != stamp:
            return None
        if validated:
            self.results.advance_historical_dates(validated, stamp)
        return new_day or next_day

    def precompute_historical_views(self, as_of: date, should_stop=None):
        if as_of >= date.today().replace(day=1) or as_of.day != monthrange(as_of.year, as_of.month)[1]:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Historische Vorberechnung erwartet ein abgeschlossenes Monatsende.")
        return self.precompute_views(as_of, should_stop, historical=True)

    def get_xray_positions(self, weighting, holdings, masters, **options):
        """ETF-Durchschau: aufgelöste Depotpositionen vom Datenserver (zwischengespeichert)."""
        from portman_v10.infrastructure.xray import combined_positions

        from portman_v10.application.security_details import apply_details

        result = combined_positions(weighting, holdings, masters, **options)
        return {**result, "rows": apply_details(result["rows"], self.get_security_details())}

    def get_security_details(self):
        """V10-392: Angaben von Hand (Sektor, Branche, Land, Unternehmensgröße) je ISIN bzw. Name."""
        from portman_v10.infrastructure.security_details import load_details

        return load_details(self.store.path.parent)

    def get_automatic_security_details(self, isins, as_of=None):
        """V10-432: vom Datenserver ermittelte Werte je ISIN, wie sie die Gewichtungen ohne Angabe von Hand verwenden."""
        from portman_v10.application.security_details import automatic_details
        from portman_v10.infrastructure.xray import security_facts

        day = as_of or date.today()
        return automatic_details(security_facts(isins, as_of=day), day)

    def save_security_details(self, key, value):
        from portman_v10.infrastructure.security_details import save_details

        save_details(self.store.path.parent, key, value)
        self._setting_saved("Angaben von Hand")

    def _comparison_data(self):
        from portman_v10.infrastructure.comparison_data import ComparisonData

        data = getattr(self, "_comparison_source", None)
        if data is None:
            data = self._comparison_source = ComparisonData()
        return data

    def _instrument_names_by_isin(self) -> dict[str, str]:
        connection = self.store.connect()
        try:
            return {row[0]: row[1] for row in connection.execute(
                "SELECT DISTINCT x.value,i.name FROM instrument_identifiers x JOIN instruments i USING(instrument_id) "
                "WHERE lower(x.identifier_type)='isin'")}
        finally:
            connection.close()

    def list_comparison_options(self):
        """V10-356: Indizes und Wertpapiere mit Kurshistorie auf dem Datenserver."""
        return self._comparison_data().options(self._instrument_names_by_isin())

    def get_comparison_series(self, key, days):
        """V10-356: Kursentwicklung (ohne Dividenden) eines Index oder Wertpapiers zu den Stichtagen der Hauptreihe."""
        return self._comparison_data().series(key, tuple(days), self._instrument_names_by_isin())

    def get_analysis_settings(self):
        from portman_v10.infrastructure.portfolio_health import load_settings

        return load_settings(self.store.path.parent)

    def save_analysis_settings(self, value):
        from portman_v10.infrastructure.portfolio_health import save_settings

        result = save_settings(self.store.path.parent, value)
        self._setting_saved("Analyse-Vorgaben")
        return result

    def list_dashboard_cash_accounts(self):
        """V10-362: Geldkonten, die in der Dashboard-Kachel „Cash“ stehen sollen."""
        from portman_v10.infrastructure.dashboard_cash import load_selection

        return load_selection(self.store.path.parent)

    def set_dashboard_cash_account(self, account_id, selected):
        from portman_v10.infrastructure.dashboard_cash import select_account

        result = select_account(self, account_id, selected)
        self._setting_saved("Cash-Kachel")
        return result

    def list_cash_terms(self):
        """V10-368: eingetragene Zinssätze und Laufzeiten aller Geldkonten (Konto → CashTerms)."""
        from portman_v10.infrastructure.dashboard_cash import load_terms

        return load_terms(self.store.path.parent)

    def save_cash_terms(self, values):
        """V10-363: Zinssatz und Laufzeit (Konto → CashTerms) der übergebenen Geldkonten speichern."""
        from portman_v10.infrastructure.dashboard_cash import save_terms

        result = save_terms(self, values)
        self._setting_saved("Zinsen und Laufzeiten")
        return result

    def get_dashboard_cash(self, as_of):
        """V10-362: Stand, Zinsen der letzten 12 Monate und Vermögensanteil der ausgewählten Geldkonten."""
        from portman_v10.infrastructure.dashboard_cash import build_cash_tile

        return build_cash_tile(self, as_of)

    def _all_instruments(self) -> dict:
        found, cursor = {}, None
        while True:
            page = self.list_instruments(cursor, 500)
            found.update((item.instrument_id, item) for item in page.items)
            cursor = page.next_cursor
            if cursor is None:
                return found

    def get_rebalancing(self, as_of, account_ids=()):
        """V10-359: Abweichung vom Zielgewicht je Anlageklasse und Korrelation aus dem lokalen Kurscache."""
        from portman_v10.application.portfolio_health import RebalancingReport, allocation_drift, correlation_report
        from portman_v10.infrastructure.portfolio_health import cached_prices

        weighting = self.get_portfolio_weighting(as_of, tuple(account_ids), "EUR")
        dimensions = {item.key: item for item in weighting.dimensions}
        masters = self._all_instruments()
        settings = self.get_analysis_settings()
        weights = {group.key: group.ratio for group in dimensions["asset"].groups}
        isins = {key: masters[key].isin for key in weights if key in masters and masters[key].isin}
        prices = cached_prices(self.market_data_cache(), isins, as_of) if isins else {}
        return RebalancingReport(
            settings, dimensions["klasse"].total,
            allocation_drift([(group.key, group.amount, group.ratio) for group in dimensions["klasse"].groups],
                             dimensions["klasse"].total, settings),
            correlation_report(prices, weights, {key: item.asset_type for key, item in masters.items()}, as_of),
            len(dimensions["klasse"].unvalued_instrument_ids), weighting.data_revision)

    def get_watchlist(self, as_of):
        """V10-461: beobachtete Wertpapiere mit Kurs und Entwicklung aus dem lokalen Kurscache."""
        from portman_v10.infrastructure.watchlist import build_rows

        return build_rows(self, as_of)

    def save_watch_item(self, item):
        """Speichert den Eintrag und holt bei neuen Papieren die Kurse; liefert (Eintrag, ob Kurse vorhanden sind)."""
        from dataclasses import replace

        from portman_v10.domain.identifiers import isin_checksum_valid
        from portman_v10.infrastructure.watchlist import known_name, load_watchlist, request_security, save_item

        folder = self.store.path.parent
        if not item.name and isin_checksum_valid(item.isin):
            item = replace(item, name=known_name(self, item.isin) or item.isin)
        item = save_item(folder, item)
        self._setting_saved("Watchlist")

        def priced() -> bool:
            return any(row.item.isin == item.isin and row.price is not None for row in self.get_watchlist(date.today()))

        self.refresh_watchlist_prices(item.isin)
        loaded = priced()
        if not loaded and request_security(item.isin):     # der Kursserver kannte das Papier noch nicht
            self.refresh_watchlist_prices(item.isin)
            loaded = priced()
            if item.name == item.isin:
                item = save_item(folder, replace(item, name=known_name(self, item.isin) or item.isin))
        self.refresh_watchlist_positions(item.isin)
        return next(known for known in load_watchlist(folder) if known.isin == item.isin), loaded

    def refresh_watchlist_positions(self, isin=None) -> None:
        """Fragt für Fonds der Watchlist die Positionsliste an (V10-466), damit X-Ray sie zerlegen kann.

        Der Kursserver merkt sich Papiere ohne Liste; wiederholte Anfragen kosten dort keinen Abruf im Internet."""
        from portman_v10.infrastructure.watchlist import load_watchlist, request_positions, save_positions

        folder = self.store.path.parent
        try:
            items = load_watchlist(folder)
        except ApplicationError:         # meldet die Seite der Watchlist
            return
        for item in items:
            if (isin is not None and item.isin != isin) or item.kind in {"stock", "bond", "certificate", "crypto", "etc"}:
                continue
            positions = request_positions(item.isin)
            if positions is not None:
                save_positions(folder, item.isin, positions)

    def refresh_watchlist_prices(self, isin=None) -> int:
        """Holt fehlende Tage der Watchlist (oder nur eines Wertpapiers) vom Kursserver in den Kurscache.

        Läuft mit jedem Kursabruf (V10-463). Wer den Schlusskurs des letzten Werktags schon hat, wird übersprungen; Fehler
        lassen den Altbestand stehen, der nächste Lauf versucht es erneut."""
        from portman_v10.application.price_development import PERIODS, START_LOOKBACK_DAYS, months_before

        today, count = date.today(), 0
        newest = today - timedelta(days=max(1, today.weekday() - 4 if today.weekday() > 4 else 3 if today.weekday() == 0 else 1))
        start = months_before(today, max(PERIODS)) - timedelta(days=START_LOOKBACK_DAYS)
        try:
            rows = self.get_watchlist(today)
        except ApplicationError:         # unlesbare Watchlist: der übrige Kursabruf läuft weiter, die Seite meldet den Fehler
            return 0
        for row in rows:
            if (isin is not None and row.item.isin != isin) or (row.day is not None and row.day >= newest):
                continue
            try:
                self.refresh_market_cache(row.item.isin, start, today)
                count += 1
            except (OSError, ValueError, sqlite3.Error):
                continue
        return count

    def remove_watch_item(self, isin):
        from portman_v10.infrastructure.watchlist import remove_item

        remove_item(self.store.path.parent, isin)
        self._setting_saved("Watchlist")

    def get_position_correlation(self, as_of, account_ids=(), years=3, *, watchlist=False):
        """V10-393: Korrelation aller bewerteten Positionen der Depotauswahl aus dem lokalen Kurscache.

        ``watchlist`` ergänzt beobachtete Wertpapiere mit Gewicht null; sie ändern die Werte der Positionen nicht."""
        from portman_v10.application.portfolio_health import position_correlation
        from portman_v10.infrastructure.portfolio_health import cached_prices

        weighting = self.get_portfolio_weighting(as_of, tuple(account_ids), "EUR")
        weights = {group.key: group.ratio for item in weighting.dimensions if item.key == "asset" for group in item.groups}
        masters = self._all_instruments()
        isins = {key: masters[key].isin for key in weights if key in masters and masters[key].isin}
        if watchlist:
            from portman_v10.domain.rational import RationalAmount
            from portman_v10.infrastructure.watchlist import load_watchlist
            held = set(isins.values())
            for item in load_watchlist(self.store.path.parent):
                if item.isin not in held:
                    weights[item.key], isins[item.key] = RationalAmount(0), item.isin
        prices = cached_prices(self.market_data_cache(), isins, as_of) if isins else {}
        return position_correlation(prices, weights, as_of, years, weighting.data_revision)

    def get_allocation_drift(self, as_of, account_ids=()):
        """Abweichung vom Zielgewicht je Anlageklasse ohne die aufwendige Korrelation (Hinweise, V10-388)."""
        from portman_v10.application.portfolio_health import allocation_drift

        weighting = self.get_portfolio_weighting(as_of, tuple(account_ids), "EUR")
        classes = next(item for item in weighting.dimensions if item.key == "klasse")
        return allocation_drift([(group.key, group.amount, group.ratio) for group in classes.groups], classes.total,
                                self.get_analysis_settings())

    def get_scheme_settings(self):
        """V10-405: Zielprozente und eigene Zuordnungen des Zielschemas."""
        from portman_v10.infrastructure.target_scheme import load_scheme

        return load_scheme(self.store.path.parent)

    def save_scheme_settings(self, value):
        from portman_v10.infrastructure.target_scheme import save_scheme

        save_scheme(self.store.path.parent, value)
        self._setting_saved("Zielschema")
        return value

    def get_scheme_report(self, as_of, account_ids=(), *, include_stocks=True, new_money=None):
        """V10-405: Ist und Soll je Baustein; ``new_money`` verteilt einen Betrag rechnerisch auf die Bausteine."""
        from portman_v10.application.target_scheme import scheme_report

        weighting = self.get_portfolio_weighting(as_of, tuple(account_ids), "EUR")
        assets, masters = next(item for item in weighting.dimensions if item.key == "asset"), self._all_instruments()
        held = {group.key: group.amount for group in assets.groups}

        def row(key):
            item = masters.get(key)
            return key, item.name if item else "Wertpapier", item.asset_type if item else None, item.isin if item else None, held.get(key)
        return scheme_report([row(key) for key in dict.fromkeys([*held, *assets.unvalued_instrument_ids])], self.get_scheme_settings(),
                             include_stocks=include_stocks, new_money=new_money, data_revision=weighting.data_revision)

    def get_portfolio_check(self, as_of, account_ids=(), look_through=False):
        """V10-390: Einordnung je Wertpapier nach den gespeicherten Regeln; ``look_through`` ergänzt die Fondsdurchschau."""
        from portman_v10.application.portfolio_check import check_portfolio
        from portman_v10.application.portfolio_health import allocation_drift
        from portman_v10.domain.rational import RationalAmount

        weighting = self.get_portfolio_weighting(as_of, tuple(account_ids), "EUR")
        dimensions = {item.key: item for item in weighting.dimensions}
        masters, settings = self._all_instruments(), self.get_analysis_settings()
        assets, classes = dimensions["asset"], dimensions["klasse"]
        look, look_error = None, None
        if look_through:
            try:
                look = self._look_through(weighting, masters, settings, as_of, account_ids)
            except (OSError, ValueError, KeyError, TypeError) as error:
                logging.getLogger(__name__).info("Fondsdurchschau nicht verfügbar: %s", error)
                look_error = str(error) if type(error) is ValueError else "Der Datenserver ist nicht erreichbar oder antwortet unerwartet."
        return check_portfolio(
            [(group.key, group.amount, group.ratio) for group in assets.groups], assets.unvalued_instrument_ids, assets.total,
            {key: item.asset_type for key, item in masters.items()},
            {key: RationalAmount.from_decimal(item.ter_percent.text) for key, item in masters.items() if item.ter_percent},
            {key: item.isin for key, item in masters.items()}, settings,
            allocation_drift([(group.key, group.amount, group.ratio) for group in classes.groups], classes.total, settings),
            look, look_error, weighting.data_revision)

    def _look_through(self, weighting, masters, settings, as_of, account_ids):
        from portman_v10.application.portfolio_check import LookThrough, company_exposure, fund_overlaps, share_gaps
        from portman_v10.application.region_analysis import region_groups
        from portman_v10.application.sector_analysis import UNCLASSIFIED, sector_groups

        holdings = self.get_depot_holdings(as_of, tuple(account_ids), include_history=False, include_closed=False,
                                           include_combined=True, include_costs=False, include_evidence=False)
        rules, options = settings.rules, {"all_positions": True, "holdings_as_of": as_of}
        result = self.get_xray_positions(weighting, holdings, masters, **options)
        pairs, covered = fund_overlaps(result["rows"])
        sectors, sector_unknown = share_gaps(sector_groups(result["rows"]), rules.sectors, settings.band, UNCLASSIFIED)
        located = self.get_xray_positions(weighting, holdings, masters, geography=True, **options)["rows"] if rules.regions else ()
        regions, region_unknown = share_gaps(region_groups(located) if located else (), rules.regions, settings.band, UNCLASSIFIED)
        return LookThrough(pairs, covered, company_exposure(result["rows"]), regions, sectors, region_unknown, sector_unknown,
                           result.get("data_as_of"))

    def get_sale_effects(self, as_of, instrument_id, account_ids=()):
        """V10-390: Gewinn, geschätzte Steuer und neue Gewichtung beim Verkauf eines Wertpapiers; bucht nichts."""
        from portman_v10.application.portfolio_check import sale_effects
        from portman_v10.application.portfolio_health import simulate_sale
        from portman_v10.infrastructure.portfolio_health import open_positions

        report = self.get_portfolio_check(as_of, account_ids)
        row = next((item for item in report.rows if item.instrument_id == instrument_id), None)
        if row is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Das Wertpapier ist an diesem Stichtag nicht im Bestand")
        if row.amount is None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ohne Kurswert in EUR sind die Folgen eines Verkaufs nicht berechenbar")
        holdings = self.get_depot_holdings(as_of, tuple(account_ids), include_history=False, include_closed=False)
        chosen = replace(holdings, items=tuple(item for item in holdings.items if item.instrument_id == instrument_id))
        positions = open_positions(self.store, chosen, {instrument_id: row.asset_class}, as_of)
        class_amount = next(item.amount for item in report.classes if item.key == row.asset_class)
        return sale_effects(positions, simulate_sale, row.amount, class_amount, report.total, row.limit)

    def get_rebalancing_plan(self):
        """V10-452: gespeicherter Plan des Rebalancing-Simulators."""
        from portman_v10.infrastructure.rebalancing_simulation import load_plan

        return load_plan(self.store.path.parent)

    def save_rebalancing_plan(self, value):
        from portman_v10.infrastructure.rebalancing_simulation import save_plan

        save_plan(self.store.path.parent, value)
        self._setting_saved("Rebalancing-Plan")
        return value

    def simulate_rebalancing(self, plan, today):
        """V10-452: Erlös, FIFO-Gewinn, Verlustverrechnung, Steuer, Gebühren und Netto je Auftrag; bucht nichts."""
        from portman_v10.infrastructure.rebalancing_simulation import simulate

        return simulate(self, plan, today)

    def propose_rebalancing(self, plan, today, account_ids=()):
        """V10-452: Verkäufe übergewichteter Bausteine mit möglichst geringer Steuer; speichert nichts."""
        from portman_v10.infrastructure.rebalancing_simulation import propose

        return propose(self, plan, today, tuple(account_ids))

    def get_new_money_plan(self, as_of, amount, account_ids=()):
        """V10-390: neues Geld nach den Zielgewichten auf die Anlageklassen verteilen, ohne Verkäufe."""
        from portman_v10.application.portfolio_check import distribute_new_money
        from portman_v10.domain.rational import RationalAmount

        if not RationalAmount(0) < amount:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Der Betrag muss über 0 € liegen")
        if not self.get_analysis_settings().targets:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Dafür fehlen die Zielgewichte je Anlageklasse (Abschnitt Anlageklassen)")
        weighting = self.get_portfolio_weighting(as_of, tuple(account_ids), "EUR")
        total = next(item.total for item in weighting.dimensions if item.key == "klasse")
        return distribute_new_money(amount, self.get_allocation_drift(as_of, account_ids), total)

    def get_household_settings(self):
        """V10-397: Haushaltskonten, Kategoriearten und Budgets."""
        from portman_v10.infrastructure.household import load_household

        return load_household(self.store.path.parent)

    def save_household_settings(self, value):
        from portman_v10.infrastructure.household import save_household

        result = save_household(self.store.path.parent, value)
        self._setting_saved("Haushaltsbuch")
        return result

    def get_household_book(self):
        """V10-397: Buchungen der Haushaltskonten; gemerkt, bis sich Daten, Kontenauswahl oder der Tag ändern."""
        from portman_v10.infrastructure.household import build_book

        settings = self.get_household_settings()
        connection = self.store.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        finally:
            connection.close()
        key = (revision, settings.accounts, date.today())
        cached = getattr(self, "_household_book", None)
        if cached is None or cached[0] != key:
            cached = (key, build_book(self))
            if cached[1].data_revision == revision:
                self._household_book = cached
        return replace(cached[1], settings=settings)

    def get_card_settlement(self, account_id):
        """V10-413: Zahlungen an eine Kreditkarte, Vorschläge und offene Abrechnungen; liest nur. Gemerkt bis zur nächsten Datenänderung."""
        from portman_v10.infrastructure.card_settlement import plan_card_settlement

        connection = self.store.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        finally:
            connection.close()
        cached = getattr(self, "_card_plan", None)
        if cached is None or (cached.account_id, cached.data_revision) != (account_id, revision):
            cached = self._card_plan = plan_card_settlement(self.store, account_id)
        return cached

    def settle_card(self, account_id, payment_event_ids, expected_data_revision):
        from portman_v10.infrastructure.card_settlement import settle_card

        return settle_card(self.store, account_id, payment_event_ids, expected_data_revision)

    def unsettle_card(self, account_id, payment_event_id, expected_data_revision):
        from portman_v10.infrastructure.card_settlement import unsettle_card

        return unsettle_card(self.store, account_id, payment_event_id, expected_data_revision)

    def add_household_categories(self):
        from portman_v10.infrastructure.household import add_default_categories

        return add_default_categories(self)

    def save_household_rules(self, values):
        from portman_v10.infrastructure.household import save_rules

        return save_rules(self, values)

    def get_everyday_settings(self):
        """V10-388: Sparer-Pauschbetrag und Sparziel."""
        from portman_v10.infrastructure.everyday import load_everyday

        return load_everyday(self.store.path.parent)

    def save_everyday_settings(self, value):
        from portman_v10.infrastructure.everyday import save_everyday

        result = save_everyday(self.store.path.parent, value)
        self._setting_saved("Pauschbetrag und Sparziel")
        return result

    def get_wealth_table(self, today):
        """V10-502: Haus, Gesamtvermögen, Cash und Wertpapiere je Monat."""
        from portman_v10.infrastructure.wealth_table import build_wealth_table

        return build_wealth_table(self, today)

    def save_wealth_entries(self, changes, *, replace=False):
        """V10-502: eingetragene Monatswerte speichern."""
        from portman_v10.infrastructure.wealth_table import save_entries

        save_entries(self.store.path.parent, changes, replace=replace)
        self._setting_saved("Vermögen je Monat")

    def list_statement_gaps(self):
        """V10-499: aktive Geldkonten, deren jüngste Auszüge nicht an den gebuchten Stand anschließen."""
        from portman_v10.infrastructure.statement_gaps import list_statement_gaps

        return list_statement_gaps(self.store)

    def list_stored_prices(self, instrument_id, year=None):
        """V10-501: gespeicherte und gelöschte Kurse eines Wertpapiers."""
        from portman_v10.infrastructure.stored_prices import list_stored_prices

        return list_stored_prices(self.store, instrument_id, year)

    def delete_stored_prices(self, instrument_id, prices):
        """V10-501: falsche Kurse löschen; der Abruf legt sie nicht wieder an."""
        from portman_v10.infrastructure.stored_prices import delete_stored_prices

        return delete_stored_prices(self.store, instrument_id, prices)

    def restore_stored_price(self, instrument_id, price_id):
        """V10-501: gelöschten Kurs wiederherstellen."""
        from portman_v10.infrastructure.stored_prices import restore_stored_price

        restore_stored_price(self.store, instrument_id, price_id)

    def preview_opening_correction(self, manual_booking_ids=()):
        """V10-500: Wirkung der Startsaldo-Korrektur, ohne zu speichern."""
        from portman_v10.infrastructure.opening_history import preview_opening_correction

        return preview_opening_correction(self.store, manual_booking_ids)

    def apply_opening_correction(self, manual_booking_ids, expected_data_revision):
        """V10-500: Startsalden berichtigen und Ausgleichsbuchungen in einem Schritt entfernen."""
        from portman_v10.infrastructure.opening_history import apply_opening_correction

        return apply_opening_correction(self.store, manual_booking_ids, expected_data_revision)

    def get_import_statement_gaps(self, import_id):
        """V10-499: vor der Übernahme der Vergleich der Vorschau, danach die noch offenen Lücken ihrer Konten."""
        from portman_v10.infrastructure.statement_gaps import preview_statement_gaps

        preview = self.get_import_preview(import_id)
        if self.get_commit_report(import_id) is None:
            return preview_statement_gaps(self.store, preview)
        accounts = {section.account_id for document in preview.documents for section in document.account_sections}
        return tuple(gap for gap in self.list_statement_gaps() if gap.account_id in accounts)

    def get_hints(self, as_of):
        """V10-388: Laufzeiten, Freistellung, Zielgewichte, ausgebliebene Dividenden und Konten ohne neue Buchungen."""
        from portman_v10.infrastructure.everyday import build_hints

        return build_hints(self, as_of)

    def get_month_report(self, year, month, today):
        """V10-388: Vermögensänderung, Erträge, Kosten und vermutlich fehlende Zahlungen eines Monats."""
        from portman_v10.infrastructure.everyday import build_month_report

        return build_month_report(self, year, month, today)

    def get_exemption_plan(self, as_of):
        """V10-388: Freistellungsaufträge des Jahres und Verteilung des Pauschbetrags für das Folgejahr."""
        from portman_v10.infrastructure.everyday import build_exemption_plan

        return build_exemption_plan(self, as_of)

    def get_savings_projection(self, goal, today):
        """V10-388: Hochrechnung vom heutigen Vermögen zum Sparziel."""
        from portman_v10.infrastructure.everyday import build_savings_projection

        return build_savings_projection(self, goal, today)

    def get_net_efficiency(self, as_of, account_ids=()):
        """V10-360: gewichtete TER, Steuerbremse je Jahr und offene Tranchen (FIFO)."""
        from portman_v10.application.portfolio_health import NetEfficiencyReport, tax_drag, weighted_cost
        from portman_v10.domain.rational import RationalAmount
        from portman_v10.infrastructure.portfolio_health import advance_tax_paid, open_positions

        scope = tuple(account_ids)
        weighting = self.get_portfolio_weighting(as_of, scope, "EUR")
        assets = next(item for item in weighting.dimensions if item.key == "asset")
        masters = self._all_instruments()
        classes = {key: item.asset_type for key, item in masters.items()}
        returns = self.get_period_returns(as_of, scope, "EUR")
        taxes = {}
        for period in returns.years:
            if period.status == "empty" or period.period_start.year <= as_of.year - 10:
                continue
            bridge = self.get_performance_bridge(period.period_start - timedelta(days=1), min(period.period_end, as_of),
                                                 returns.account_ids, "EUR")
            row = next((item for item in bridge.categories if item.category == "taxes"), None)
            advance, complete = advance_tax_paid(self.get_tax_year_overview(period.period_start.year), returns.account_ids, as_of)
            taxes[period.period_start.year] = (row.amount if row else None, advance,
                                               complete and row is not None and row.completeness == "complete")
        holdings = self.get_depot_holdings(as_of, scope, include_history=False, include_closed=False)
        return NetEfficiencyReport(
            weighted_cost([(group.key, group.amount, group.ratio) for group in assets.groups], assets.total, classes,
                          {key: RationalAmount.from_decimal(item.ter_percent.text) if item.ter_percent else None
                           for key, item in masters.items()}),
            assets.total, tax_drag(returns, taxes), open_positions(self.store, holdings, classes, as_of),
            len(assets.unvalued_instrument_ids), weighting.data_revision)

    def warm_xray_positions(self, weighting, holdings, masters, *, holdings_as_of=None):
        """Lädt die ETF-Durchschau im Hintergrund vor; False, wenn bereits ein Vorgang läuft."""
        from portman_v10.infrastructure.xray import warm_combined_positions

        return warm_combined_positions(weighting, holdings, masters, holdings_as_of=holdings_as_of)

    def get_precompute_status(self):
        from portman_v10.application.contracts import PrecomputeStatus

        if self.results is None:
            return PrecomputeStatus(False, 0, 0, None, False, False)
        stored, current, computed_at = self.results.summary(self.get_result_stamp())
        return PrecomputeStatus(True, stored, current, computed_at, self._precompute_running, self.serve_stale_results)

    def get_fund_costs(self, as_of, account_ids=(), currency="EUR", include_sold=False):
        """ETF- und Fondsgebühren der letzten 12 Monate (Reiter Gebühren, Nutzerauftrag 9. Dezember 2026)."""
        from portman_v10.infrastructure.performance_bridge import build_fund_costs

        return self._stored("gebuehren", (as_of, tuple(account_ids), currency, bool(include_sold)),
                            lambda: build_fund_costs(self.store, as_of, tuple(account_ids), currency, include_sold))

    def get_dividend_calendar(self, as_of, account_ids=(), currency="EUR", net=True):
        """Seite Dividenden (21.12.2026): Dividenden je Jahr und Monat und Schätzung für das Folgejahr."""
        from portman_v10.infrastructure.dividend_outlook import fetch_outlook
        from portman_v10.infrastructure.dividends import build_dividend_calendar

        # Angekündigte Zahlungen (DivvyDiary über den Datenserver): ihr Stand gehört zum Schlüssel, damit ein neuer
        # Abruf die Schätzung erneuert, ohne die Buchungsdaten zu berühren.
        outlook_stamp, outlook = fetch_outlook()
        return self._stored("dividenden", (as_of, tuple(account_ids), currency, bool(net), outlook_stamp),
                            lambda: build_dividend_calendar(self.store, as_of, tuple(account_ids), currency, bool(net),
                                                            outlook))

    def get_payments(self, date_from, date_to, mode="earnings", granularity="year", account_ids=(), currency="EUR",
                     net=False):
        """Reiter „Zahlungen“: Erträge (alle/Dividenden/Zinsen, brutto/netto), Gebühren oder Steuern nach den Brückenregeln."""
        from portman_v10.infrastructure.performance_bridge import build_payments

        return build_payments(self.store, date_from, date_to, mode, granularity, tuple(account_ids), currency, net)

    def get_income_tax_status(self, event_id):
        """Steuerbeleg eines Ertrags (Brückenregel): belegt, bestätigt „keine Steuer“ oder unbekannt."""
        from portman_v10.infrastructure.performance_bridge import get_income_tax_status

        return get_income_tax_status(self.store, event_id)

    def get_realized_gains(self, year=None, account_ids=()):
        """Übersicht realisierte Gewinne: Verkäufe mit FIFO-Einstand aus den Kaufposten."""
        from portman_v10.infrastructure.realized_gains import get_realized_gains

        return get_realized_gains(self.store, year, tuple(account_ids))

    def list_income_tax_candidates(self, year, account_ids=()):
        """Erträge eines Jahres ohne Steuerbeleg (bestätigt oder offen) für das Fenster „Daten nachtragen“."""
        from portman_v10.infrastructure.performance_bridge import list_income_tax_candidates

        return list_income_tax_candidates(self.store, year, tuple(account_ids))

    def set_income_tax_confirmation(self, event_id, confirmed, expected_data_revision):
        """„Keine Steuer einbehalten“ für einen Ertrag ohne Abrechnung bestätigen oder aufheben."""
        from portman_v10.infrastructure.performance_bridge import set_income_tax_confirmation

        return set_income_tax_confirmation(self.store, event_id, confirmed, expected_data_revision)

    def record_security_delivery(self, value):
        """V10-209: Ein-/Auslieferung oder Übertrag zwischen eigenen Depots nachträglich einbuchen."""
        from portman_v10.infrastructure.security_deliveries import record_security_delivery

        return record_security_delivery(self.store, value)

    def list_security_deliveries(self, account_id=None):
        """V10-209: gespeicherte Lieferungen, neueste zuerst; optional je Depot."""
        from portman_v10.infrastructure.security_deliveries import list_security_deliveries

        return list_security_deliveries(self.store, account_id)

    def delete_security_delivery(self, delivery_id, expected_data_revision):
        """V10-209: Lieferung zurücknehmen, solange ihre Tranchen unbenutzt sind."""
        from portman_v10.infrastructure.security_deliveries import delete_security_delivery

        return delete_security_delivery(self.store, delivery_id, expected_data_revision)

    def record_manual_cash_booking(self, value):
        """Nutzerauftrag 21.12.2026: Geldbuchung ohne Beleg auf einem Geldkonto."""
        from portman_v10.infrastructure.manual_cash_bookings import record_manual_cash_booking

        return record_manual_cash_booking(self.store, value)

    def list_manual_cash_bookings(self, account_id=None):
        """Manuelle Geldbuchungen, neueste zuerst; optional je Konto."""
        from portman_v10.infrastructure.manual_cash_bookings import list_manual_cash_bookings

        return list_manual_cash_bookings(self.store, account_id)

    def delete_manual_cash_booking(self, booking_id, expected_data_revision):
        """Manuelle Geldbuchung zurücknehmen, solange keine Zuordnung daran hängt."""
        from portman_v10.infrastructure.manual_cash_bookings import delete_manual_cash_booking

        return delete_manual_cash_booking(self.store, booking_id, expected_data_revision)

    def list_transfer_legs(self, account_id=None):
        """Parserauftrag 4.42: belegte Übertragsseiten übernommener Importe."""
        from portman_v10.infrastructure.transfer_legs import list_transfer_legs
        return list_transfer_legs(self.store, account_id)

    def pair_transfer_legs(self):
        """Parserauftrag 4.42: offene Übertragsseiten erneut paaren (z. B. nach Anlage eines Depots)."""
        from portman_v10.infrastructure.transfer_legs import pair_transfer_legs
        return pair_transfer_legs(self.store)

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
            logger.exception("Importjob wegen Speicherfehler abgebrochen (job_id=%s)", initial.job_id)
            self._mark_job_failed(initial.job_id, ErrorCode.STORAGE_ERROR)
        except Exception:
            logger.exception("Importjob wegen unerwartetem Fehler abgebrochen (job_id=%s)", initial.job_id)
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
        with self._lock:
            passwords = {document_id: self._document_passwords.pop(document_id)
                         for document_id in document_ids if document_id in self._document_passwords}
        initial_record = self.store.load_import_job(initial.job_id)
        document_names = {item.document_id: item.name for item in initial_record[1]} if initial_record else {}
        with self._lock:
            job = replace(initial, state="running", revision=initial.revision + 1)
            self.store.save_import_progress(job, (), None, self._data_revision())
        results: list[ImportDocumentResult] = []
        items = []
        warnings = []
        partial_items = []
        classified_count = 0
        for index, document_id in enumerate(document_ids):
            if self._cancel_requested(job.job_id, cancel):
                for remaining in document_ids[index:]:
                    results.append(ImportDocumentResult(remaining, document_names.get(remaining, remaining), "cancelled", None, None, None, None, None, (), ErrorCode.CANCELLED))
                break
            try:
                metadata, internal_path = self.storage.internal_path(document_id)
                result, parsed_items, parsed_warnings = self.parser.parse_path(
                    document_id, str(internal_path), metadata.name, account_hint, password=passwords.get(document_id))
                if self._cancel_requested(job.job_id, cancel):
                    result = replace(result, status="cancelled", error_code=ErrorCode.CANCELLED)
                results.append(result)
                if not self._cancel_requested(job.job_id, cancel):
                    items.extend(parsed_items)
                    warnings.extend(parsed_warnings)
            except ApplicationError as error:
                if error.code == ErrorCode.PARSER_ERROR and error.__cause__ is not None:
                    # Der Job speichert nur Code und Kurztext; ohne Traceback im Log wäre die Ursache später nicht mehr feststellbar.
                    # Bewusst nur IDs protokollieren: Dateinamen können Konto- oder Depotangaben enthalten.
                    logger.error("Parser fehlgeschlagen (job_id=%s, document_id=%s): %s", job.job_id, document_id, error.message,
                                 exc_info=error)
                results.append(ImportDocumentResult(document_id, document_names.get(document_id, document_id), "failed", None, None, None, None, None, (error.message,), error.code))
            except Exception as error:
                logger.exception("Unerwarteter Fehler bei der Dokumentverarbeitung (job_id=%s, document_id=%s)", job.job_id, document_id)
                detail = " ".join(str(error).split())[:600]
                message = f"Unerwarteter Fehler ({type(error).__name__}) bei der Dokumentverarbeitung"
                if detail:
                    message += f": {detail}"
                results.append(ImportDocumentResult(document_id, document_names.get(document_id, document_id), "failed", None, None, None, None, None, (message,), ErrorCode.PARSER_ERROR))
            with self._lock:
                latest = self.store.load_import_job(job.job_id)
                if latest is not None:
                    job = latest[0]
                job = replace(job, progress=min(99, int((index + 1) * 100 / len(document_ids))), revision=job.revision + 1,
                              completed_documents=index + 1, cancel_requested=self._cancel_requested(job.job_id, cancel))
                # Performance 14. November 2026: Der Zwischenstand ist nur Fortschrittsanzeige. Nur neu gelesene Kandidaten
                # klassifizieren und anhängen (vorher alle bisherigen nach jedem Beleg: quadratischer Aufwand).
                # Belegübergreifende Zusammenführung und alle verbindlichen Prüfungen folgen in der Endklassifikation unten.
                partial_items.extend(self._classify_candidates(tuple(items[classified_count:]), job.import_id))
                classified_count = len(items)
                partial_items.sort(key=lambda value: (value.document_id, value.candidate_id))
                partial = ImportPreview(job.import_id, 1, self._data_revision(), tuple(partial_items), tuple(results))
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
            if not was_cancelled:
                items, results = self._refresh_stale_balance_checks(items, results, account_hint, passwords=passwords)
            prepared_items, prepared_documents = self._attach_report_balance_chain(
                tuple(self._classify_candidates(items, job.import_id)), tuple(results), job.import_id)
            current = self._data_revision()
            check_revisions = [check.data_revision for item in prepared_items for check in item.balance_checks
                               if check.data_revision is not None]
            # Nie einen neueren Stand speichern als die älteste Saldenprüfung: sonst gilt die Vorschau fälschlich als aktuell.
            preview = ImportPreview(final.import_id, 1, min([current, *check_revisions]), prepared_items, prepared_documents)
            self.store.save_import_progress(final, tuple(results), encode_preview(preview), preview.data_revision)

    @staticmethod
    def _stale_balance_check_documents(items, current_revision) -> frozenset:
        return frozenset(item.document_id for item in items for check in item.balance_checks
                         if check.data_revision is not None and check.data_revision != current_revision)

    def _refresh_stale_balance_checks(self, items, results, account_hint, attempts=3, passwords=None):
        """Während des Einlesens übernommene Importe ändern den Bestandsindex: betroffene Belege neu einlesen."""
        for _attempt in range(attempts):
            stale = self._stale_balance_check_documents(items, self._data_revision())
            if not stale:
                break
            for document_id in sorted(stale):
                try:
                    metadata, internal_path = self.storage.internal_path(document_id)
                    result, parsed_items, _warnings = self.parser.parse_path(
                        document_id, str(internal_path), metadata.name, account_hint,
                        password=(passwords or {}).get(document_id))
                except (ApplicationError, OSError):
                    continue
                items = [item for item in items if item.document_id != document_id] + list(parsed_items)
                results = [result if value.document_id == document_id else value for value in results]
        return items, results

    @staticmethod
    def _duplicate_text_key(value):
        if not isinstance(value, str) or not value.strip():
            return None
        return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()

    _REPORT_ROW_KIND_WORDS = {
        "BUY": r"wertpapierkauf|(?<![a-zäöü])kauf",
        "SELL": r"wertpapierverkauf|(?<![a-zäöü])verkauf",
        "REDEMPTION": r"einl[öo]sung|r[üu]ckzahlung|tilgung",
        "DIVIDEND": r"dividende|ertrag|aussch[üu]ttung|zins|kupon|coupon",
    }

    @classmethod
    def _report_row_matches_transaction_kind(cls, item, stored_kind) -> bool:
        """Vorgangstext der Reportzeile nennt die Art der vorhandenen Abrechnung (Kauf, Verkauf, Ertrag ...)."""
        pattern = cls._REPORT_ROW_KIND_WORDS.get(
            "DIVIDEND" if stored_kind in {"DIVIDEND", "INTEREST", "DISTRIBUTION", "INCOME"} else stored_kind)
        text = " ".join(value for value in (item.original_text, item.purpose, item.counterparty) if value)
        return bool(pattern and re.search(pattern, text, re.I))

    @staticmethod
    def _report_row_names_other_instrument(connection, item, event_id) -> bool:
        """Beide Seiten nennen ein Wertpapier, aber verschiedene (Reportzeile: WKN/ISIN im Text, V10-121/124)."""
        named = set(item.instrument_ids) or SQLiteStore._instruments_named_in_text(connection, item.original_text)
        if not named:
            return False
        stored = {row[0] for row in connection.execute(
            "SELECT instrument_id FROM positions WHERE event_id=? AND instrument_id IS NOT NULL "
            "UNION SELECT instrument_id FROM event_instrument_attributions WHERE event_id=?", (event_id, event_id))}
        return bool(stored) and stored.isdisjoint(named)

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
        with self.store.complement_preview_session():
            return self._classify_candidates_in_session(items, import_id)

    def _classify_candidates_in_session(self, items, import_id=None):
        # Performance 14. November 2026: eine Leseverbindung je Durchlauf statt je Abfrage (jede neue Verbindung liest
        # zuerst das gesamte Schema ein) und Buchungszusammenfassungen je Ziel nur einmal laden.
        reader = self.store.connect()
        try:
            return self._classify_candidates_with(reader, items, import_id)
        finally:
            reader.close()

    def _classify_candidates_with(self, reader, items, import_id=None):
        by_key = {}
        result = []
        # Wiederkehrende Reportreferenz an verschiedenen Tagen: keine Zusammenführung über die Referenz.
        recurring_references = self.store._recurring_report_reference_candidates(tuple(items))
        document_candidates: dict[str, set[str]] = {}
        for value in items:
            document_candidates.setdefault(value.document_id, set()).add(value.candidate_id)
        deka_in_preview: dict[tuple, str] = {}
        for item in sorted(items, key=lambda value: (value.document_id, value.candidate_id)):
            from .online_precedence import classify as classify_online_priority, ignored_before, skip_ignored
            priority = classify_online_priority(reader,item,items)
            if priority is not None:
                result.append(priority)
                continue
            linked_events = reader.execute("SELECT event_id,page_or_entry FROM event_documents WHERE document_id=? ORDER BY event_id", (item.document_id,)).fetchall()
            if linked_events:
                matching = tuple(value[0] for value in linked_events if value[1] == item.candidate_id)
                if len(matching) == 1:
                    result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(
                        ErrorCode.POSSIBLE_DUPLICATE, "Diese Belegzeile ist bereits einem Vorgang zugeordnet", item.candidate_id, matching[0]))))
                    continue
                # Parserauftrag 4.81: Ein neuerer Parser liest aus einem übernommenen Beleg einen weiteren Umsatz. Er ist
                # keine Dublette, wenn jede bisherige Verknüpfung genau zu einem anderen Posten dieser Auswertung gehört;
                # sonst bleibt der Beleg als bereits zugeordnet gesperrt. Die übrigen Dublettenprüfungen gelten weiter.
                linked_entries = {value[1] for value in linked_events}
                new_entry = (item.candidate_id not in linked_entries and None not in linked_entries
                             and linked_entries <= document_candidates[item.document_id])
                if not new_entry:
                    event_ids = tuple(value[0] for value in linked_events)
                    if len(event_ids) == 1:
                        result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Dieser Dateiinhalt ist bereits einem Vorgang zugeordnet", item.candidate_id, event_ids[0]))))
                    else:
                        result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Dieser Beleg ist mehreren Vorgängen zugeordnet; Zielentscheidung erforderlich", item.candidate_id))))
                    continue
            deka_signature = self.store._deka_reinvestment_signature(item)
            if deka_signature is not None:
                # V10-140: Derselbe Deka-Wiederanlagevorgang steht in mehreren Berichten (ohne Bankreferenz). Gleiches
                # Depot, Fonds, Tag und Stückzahl aus einem vorhandenen Deka-Ertrag → Zweitbeleg; im selben Import aus
                # einem anderen Bericht → erst nach Übernahme des ersten zuordnen.
                targets = self.store._deka_reinvestment_targets(reader, deka_signature)
                if targets:
                    result.append(replace(item, disposition="complement" if len(targets) == 1 else "conflict",
                                          conflicts=(*item.conflicts, *(Conflict(
                                              ErrorCode.POSSIBLE_DUPLICATE,
                                              "Gleiche Deka-Wiederanlage (Depot, Fonds, Tag, Stück) aus einem anderen Bericht ist schon gebucht; als Zweitbeleg zuordnen",
                                              item.candidate_id, target_id) for target_id in targets))))
                    continue
                earlier = deka_in_preview.get(deka_signature)
                if earlier is not None and earlier != item.document_id:
                    result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, Conflict(
                        ErrorCode.POSSIBLE_DUPLICATE,
                        "Gleiche Deka-Wiederanlage steht in einem anderen Bericht dieses Imports; diesen Posten ignorieren oder nach der Übernahme erneut einlesen",
                        item.candidate_id))))
                    continue
                deka_in_preview.setdefault(deka_signature, item.document_id)
            if self.store._is_tax_information_candidate(item):
                tax_targets = self.store.tax_information_targets(item)
                if tax_targets:
                    conflicts = tuple(Conflict(
                        ErrorCode.POSSIBLE_DUPLICATE,
                        "Passende Ertragsbuchung am belegten Depot/Wertpapier und Steuerstichtag gefunden; Steuerdetails ausdrücklich zuordnen.",
                        item.candidate_id, target_id,
                    ) for target_id in tax_targets)
                    result.append(replace(item, disposition="conflict", conflicts=(*item.conflicts, *conflicts)))
                    continue
            reference = dict(item.references).get("bank_reference")
            reference_status = dict(item.references).get("bank_reference_status")
            cash_accounts = sorted(self.store._reference_context_accounts(item))
            key = (cash_accounts[0], reference.strip()) if reference and reference_status == "RECOGNIZED" and len(cash_accounts) == 1 else None
            if key is not None:
                connection = self.store.connect()
                try:
                    rows = connection.execute("SELECT event_id,kind,booking_date,bank_reference,counterparty,purpose FROM events WHERE reference_context=? AND bank_reference=?", (key[0], key[1])).fetchall()
                    rows = self.store._reference_rows_without_counter_booking(
                        connection, item, self.store._report_reference_rows_same_day(item, rows))
                    if rows:
                        # Eine erkannte Referenz plus identische Kontobewegung identifiziert den Zweitbeleg; abweichender
                        # Reporttext ist zusätzliche Quelle. P7: Ist die Auszugszeile inzwischen Kauf/Verkauf geworden,
                        # gilt der Wiederimport desselben Auszugs als Dublette, sofern die Geldposition exakt gleich ist.
                        same = len(rows) == 1 and (rows[0]["kind"] == item.kind or (
                            self.store._has_statement_origin(connection, item, rows[0]["event_id"])
                            and self.store._can_link_finanzreport_evidence(connection, item, rows[0]["event_id"], rows[0]["kind"])))
                        disposition = "complement" if same else "conflict"
                        code = ErrorCode.POSSIBLE_DUPLICATE if same else ErrorCode.SOURCE_CONFLICT
                        message = "Sichere Bankreferenz gehört zu einem vorhandenen Vorgang" if same else "Sichere Bankreferenz widerspricht einem vorhandenen Vorgang"
                        result.append(replace(item, disposition=disposition, conflicts=(*item.conflicts, Conflict(code, message, item.candidate_id, rows[0]["event_id"]))))
                        continue
                finally:
                    connection.close()
            # V10-120: Gutschrift, deren Betrag und Wertpapier im Originalbuchungstext einer Reportbuchung stehen
            # (Steuerabzug höchstens 26,375 %): diese Reportbuchung ist das Ziel, vor jedem bloßen Betragstreffer.
            text_targets = self.store.income_text_targets(item) or self.store.purchase_instrument_targets(item)
            if text_targets:
                message = (INCOME_TEXT_MATCH_MESSAGE if item.kind == "DIVIDEND" else
                           "Reportbuchung nennt das Wertpapier dieser Abrechnung; Konto, Währung und Betrag stimmen; als Zweitbeleg zuordnen")
                conflicts = tuple(Conflict(ErrorCode.POSSIBLE_DUPLICATE, message, item.candidate_id, target_id)
                                  for target_id in text_targets)
                result.append(replace(item, disposition="complement" if len(text_targets) == 1 else "conflict",
                                      conflicts=(*item.conflicts, *conflicts)))
                continue
            # 4.73: Umgekehrte Reihenfolge – die Gutschrift ist schon (brutto) gebucht, die Reportzeile nennt ihren
            # Betrag und ihr Wertpapier und bucht netto, oft am Folgetag. Zweitbeleg statt zweiter Gutschrift.
            report_targets = self.store.income_report_targets(item)
            if report_targets:
                conflicts = tuple(Conflict(ErrorCode.POSSIBLE_DUPLICATE, INCOME_REPORT_MATCH_MESSAGE, item.candidate_id, target_id)
                                  for target_id in report_targets)
                result.append(replace(item, disposition="complement" if len(report_targets) == 1 else "conflict",
                                      conflicts=(*item.conflicts, *conflicts)))
                continue
            from portman_v10.infrastructure.card_settlement import settlement_credit_targets
            settled = settlement_credit_targets(reader, item)
            if settled:
                # V10-447: Portman hat diese Gutschrift beim Kartenausgleich schon gebucht; die Abrechnung ist ihr Beleg.
                clear = (len(settled) == 1 and not settled[0]["documents"]
                         and sum(1 for value in items if settled[0]["event_id"] in {
                             row["event_id"] for row in settlement_credit_targets(reader, value)}) == 1)
                result.append(replace(item, disposition="complement" if clear else "conflict",
                                      references=item.references if clear else mark(item.references, OWN_BOOKING, NEEDS_DECISION),
                                      conflicts=(*item.conflicts, *(Conflict(
                                          ErrorCode.POSSIBLE_DUPLICATE if clear else ErrorCode.SOURCE_CONFLICT,
                                          "Gutschrift ist durch den Kartenausgleich schon gebucht; als Zweitbeleg zuordnen",
                                          item.candidate_id, row["event_id"]) for row in settled))))
                continue
            if (item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS) and len(item.movements) == 1:
                movement = item.movements[0]
                opening = covering_opening(item, items)
                if (movement.movement_type == "cash" and movement.account_id and movement.currency and movement.amount
                        and movement.date and movement.status == "ACTUAL"):
                    connection = self.store.connect()
                    try:
                        rows = connection.execute(
                            "SELECT DISTINCT e.event_id,e.kind,e.bank_reference,e.counterparty,e.purpose,p.effective_date FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                            "AND e.booking_date=? ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.amount.text, movement.date.isoformat()),
                        ).fetchall()
                        # V10-447: Im übereinstimmenden Alten Saldo schon enthalten → diese Zeile ist eine weitere Zahlung.
                        rows = tuple(row for row in rows if not contained(opening, item, row["effective_date"]))
                        manual = tuple(row for row in rows if row["kind"] == "CASH_BOOKING"
                                       and self._duplicate_metadata_diff(item, None, row["counterparty"], row["purpose"])
                                       and is_manual_booking(connection, row["event_id"]))
                        receipts = {row["event_id"]: receipt_texts(connection, row["event_id"]) for row in rows if row["kind"] == "CASH_BOOKING"}
                        confirmed = {event_id for event_id, texts in receipts.items() if any(
                            not self._duplicate_metadata_diff(item, None, counterparty, purpose) for counterparty, purpose in texts)}
                        # V10-506: Ein Beleg ohne Text bestätigt eine Zeile mit Text nicht; dann entscheidet der Nutzer.
                        textless = bool(item.counterparty or item.purpose) and any(
                            row["event_id"] in confirmed and self._duplicate_metadata_diff(item, None, row["counterparty"], row["purpose"]) and not any(
                                any(text) and not self._duplicate_metadata_diff(item, None, *text) for text in receipts[row["event_id"]])
                            for row in rows)
                        cut_day = (opening == movement.date or textless
                                   or follows_printed_opening(connection, item, [row["event_id"] for row in rows]))
                        known = bool(rows) and ignored_before(connection, item, [row["event_id"] for row in rows])
                    finally:
                        connection.close()
                    if known:
                        result.append(skip_ignored(item))
                        continue
                    if rows:
                        comparable = tuple(row for row in rows if row["kind"] != "CASH_BOOKING" or row["event_id"] in confirmed
                                           or not self._duplicate_metadata_diff(item, row["bank_reference"], row["counterparty"], row["purpose"]))
                        if manual and not comparable:
                            # V10-447: Von Hand erfasst heißt eigener Text; ein anderer Text im Beleg belegt keine zweite Zahlung.
                            result.append(replace(
                                item, disposition="conflict", references=mark(item.references, OWN_BOOKING, NEEDS_DECISION),
                                conflicts=(*item.conflicts, *(Conflict(
                                    ErrorCode.SOURCE_CONFLICT,
                                    "Von Hand erfasste Buchung mit gleichem Betrag am selben Tag, aber anderem Text: zuordnen, wenn es dieselbe Zahlung ist, sonst eigene Buchung",
                                    item.candidate_id, row["event_id"]) for row in manual))))
                            continue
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
                            result.append(replace(item, disposition="conflict", references=mark(
                                item.references, OWN_BOOKING, *((NEEDS_DECISION,) if cut_day else ())),
                                                  conflicts=(*item.conflicts, *conflicts)))
                            continue
                    connection = self.store.connect()
                    try:
                        amount_mismatches = connection.execute(
                            # V10-436: „+“ lenkt SQLite auf den Index Konto/Tag statt auf alle Beträge der Währung.
                            "SELECT DISTINCT e.event_id,e.kind FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND +p.currency=? AND p.instrument_id IS NULL AND p.amount_decimal IS NOT NULL "
                            "AND p.effective_date=? AND p.amount_decimal<>? COLLATE PORTMAN_DECIMAL "
                            "AND e.kind IN ('BUY','SELL','REDEMPTION','DIVIDEND','INTEREST','DISTRIBUTION','INCOME') "
                            "AND EXISTS (SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                            "WHERE ed.event_id=e.event_id AND jd.plugin_id='user.comdirect-ertraege' "
                            "AND jd.handler_id IN ('wertpapierkauf','wertpapierverkauf','einloesung','dividendengutschrift','ertragsgutschrift')) "
                            "ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.date.isoformat(), movement.amount.text),
                        ).fetchall()
                        # Nur eine Reportzeile, deren Vorgangstext zur Abrechnungsart passt, kann dieselbe
                        # Bewegung mit abweichendem Betrag sein. Überträge, Entgelte oder Einzahlungen am
                        # selben Tag sind eigene Buchungen. Ein abweichend belegtes Wertpapier schließt aus.
                        amount_mismatches = tuple(
                            row for row in amount_mismatches
                            if self._report_row_matches_transaction_kind(item, row["kind"])
                            and not self._report_row_names_other_instrument(connection, item, row["event_id"]))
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
                            "SELECT DISTINCT e.event_id,e.kind,e.bank_reference,e.reference_context,e.counterparty,e.purpose,e.booking_date,p.effective_date "
                            "FROM positions p JOIN events e ON e.event_id=p.event_id "
                            "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                            "AND e.booking_date BETWEEN ? AND ? AND e.booking_date<>? ORDER BY e.event_id",
                            (movement.account_id, movement.currency, movement.amount.text,
                             (movement.date - timedelta(days=MANUAL_BOOKING_DAYS)).isoformat(),
                             (movement.date + timedelta(days=MANUAL_BOOKING_DAYS)).isoformat(), movement.date.isoformat()),
                        ).fetchall()
                        # V10-505: Der Tag einer Handbuchung ist oft geschätzt; nur für sie gilt der weitere Abstand.
                        nearby = tuple(row for row in nearby if abs((date.fromisoformat(row["booking_date"]) - movement.date).days) <= 3
                                       or estimated_day(connection, row["event_id"]))
                        nearby = tuple(row for row in nearby if not contained(opening, item, row["effective_date"]))
                        # V10-447: Onlineabruf, Auszug und Handbuchung nennen Text und Tag oft verschieden; zwischen den Quellen
                        # wird deshalb gefragt, außer der Treffer gehört zu einer anderen Zeile desselben Tages.
                        other_source = {row["event_id"] for row in nearby if row["kind"] == "CASH_BOOKING"
                                        and from_other_source(connection, item, row["event_id"])}
                        # Treffer gleicher oder gemischter Quelle zuerst: Sie gehören den Schwesterzeilen; sonst verbrauchte deren
                        # Zeile den Treffer dieser Zahlung, und sie würde still ein zweites Mal gebucht.
                        # Buchungen mit eigener Quelle zuerst: Zu ihnen gehören die gleichen Zeilen des Belegs am ehesten.
                        kept = {row["event_id"] for row in without_sibling_matches(sorted(
                            (row for row in nearby if row["kind"] == "CASH_BOOKING"), key=lambda row: row["event_id"] in other_source), item, items)}
                        nearby = tuple(row for row in nearby if row["event_id"] not in other_source or row["event_id"] in kept)
                    finally:
                        connection.close()
                    if nearby and reference and reference_status == "RECOGNIZED":
                        # Zwei sichere, verschiedene Bankreferenzen reiner Geldbuchungen sind zwei echte
                        # Buchungen (z. B. wiederkehrende Zahlung am 1. und am 4.), kein Quellkonflikt.
                        # Abrechnungen und Ertragsbelege tragen eine andere Referenzart und werden oft ein
                        # bis drei Tage neben der Reportzeile gebucht; sie bleiben Prüffall (sonst Doppelbuchung).
                        nearby = tuple(row for row in nearby
                                       if not (row["kind"] == "CASH_BOOKING" and row["event_id"] not in other_source
                                               and row["reference_context"] and row["bank_reference"]
                                               and row["bank_reference"] != reference.strip()))
                    # Wie beim gleichen Buchungstag: eine reine Geldbuchung mit abweichendem Verwendungszweck oder
                    # abweichender Gegenpartei ist eine eigene Buchung (z. B. mehrere gleich hohe Sparraten an
                    # Nachbartagen). Fehlender Text ist unbekannt, kein Unterschied; Abrechnungen bleiben Prüffall.
                    # Referenzen prüft allein der Filter oben (nur sicher erkannte mit Kontokontext), daher hier None.
                    nearby = tuple(row for row in nearby
                                   if row["kind"] != "CASH_BOOKING" or row["event_id"] in other_source
                                   or not self._duplicate_metadata_diff(item, None, row["counterparty"], row["purpose"]))
                    if nearby:
                        # V10-124: Sparplanraten gleicher Höhe für ein anderes Wertpapier sind keine Treffer.
                        connection = self.store.connect()
                        try:
                            nearby = tuple(row for row in nearby
                                           if not self._report_row_names_other_instrument(connection, item, row["event_id"]))
                        finally:
                            connection.close()
                    if nearby:
                        connection = self.store.connect()
                        try:
                            known = ignored_before(connection, item, [row["event_id"] for row in nearby])
                            by_hand = {row["event_id"] for row in nearby if manual_booking_of_another_day(connection, item, row["event_id"])}
                        finally:
                            connection.close()
                        if known:
                            result.append(skip_ignored(item))
                            continue
                        conflicts = tuple(Conflict(
                            ErrorCode.SOURCE_CONFLICT,
                            "Von Hand erfasste Buchung mit gleichem Betrag an einem anderen Tag: zuordnen, wenn es dieselbe Zahlung ist (der Buchungstag folgt dann dem Beleg), sonst eigene Buchung"
                            if row["event_id"] in by_hand else
                            "Möglicher Treffer mit gleichem Konto, gleicher Währung und gleichem Betrag, aber abweichendem Datum: ignorieren, wenn es dieselbe Zahlung ist, sonst eigene Buchung.",
                            item.candidate_id, row["event_id"],
                        ) for row in nearby)
                        result.append(replace(item, disposition="conflict", references=mark(item.references, OWN_BOOKING, NEEDS_DECISION),
                                              conflicts=(*item.conflicts, *conflicts)))
                        continue
                    no_match_warnings = (*item.warnings, PreviewIssue(
                        "FINANZREPORT_NO_MATCH", "WARNING", "Kein Treffer: keine gleiche oder mögliche bestehende Geldbewegung gefunden; bei vollständigen Pflichtangaben legt V10 beim Commit eine neue Buchung an.",
                    ))
                    if (item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS) \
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
                            item, row["bank_reference"], row["counterparty"], row["purpose"]) or is_manual_booking(connection, row["event_id"]))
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

            if (item.plugin_id, item.handler_id, item.kind) in BAADER_TRADE_KINDS:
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
                            "(jd.plugin_id='baader.pdf' AND jd.handler_id IN ('wertpapierabrechnung','kryptoabrechnung')))) ORDER BY e.event_id",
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

            if (item.plugin_id, item.handler_id, item.kind) in TRANSACTION_DOCUMENT_KINDS:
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
                                "WHERE p.account_id=? AND +p.currency=? AND p.instrument_id IS NULL AND p.amount_decimal IS NOT NULL "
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
            cash_accounts = sorted(self.store._reference_context_accounts(item))
            key = (cash_accounts[0], reference.strip()) if reference and reference_status == "RECOGNIZED" and len(cash_accounts) == 1 else None
            if key is None or item.candidate_id in recurring_references:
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
            if (item.kind != "CASH_BOOKING" or (item.plugin_id, item.handler_id) not in STATEMENT_CASH_HANDLERS):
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
                    IN_DOCUMENT_DUPLICATE_MESSAGE,
                    item.candidate_id,
                )))
        if import_id:
            checked = []
            for item in result:
                targets = {value.related_event_id for value in item.conflicts
                           if value.code == ErrorCode.POSSIBLE_DUPLICATE and value.related_event_id}
                for target_id in sorted(targets):
                    exists = reader.execute("SELECT 1 FROM events WHERE event_id=?", (target_id,)).fetchone()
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
        summaries = {}
        for item in result:
            reasons = {}
            for conflict in item.conflicts:
                if conflict.related_event_id:
                    reasons.setdefault(conflict.related_event_id, conflict.message)
            link_targets = []
            for event_id, reason in sorted(reasons.items()):
                if event_id not in summaries:
                    try:
                        summaries[event_id] = self.store.get_transaction(event_id).summary
                    except ApplicationError:
                        summaries[event_id] = None
                summary = summaries[event_id]
                if summary is None:
                    continue
                link_targets.append(LinkTarget(event_id, summary.kind, summary.booking_date, summary.amount,
                                               summary.currency, summary.account_ids, reason, summary.description))
            enriched.append(replace(item, link_targets=tuple(link_targets)))
        result = enriched
        return tuple(sorted(result, key=lambda value: (value.document_id, value.candidate_id)))

    @staticmethod
    def _business_signature(item):
        references = dict(item.references)
        security = references.get("security_isin") or references.get("security_wkn")
        movements = tuple(sorted((value.movement_type, value.account_id, value.currency,
                                  value.instrument_id or (security if value.movement_type == "quantity" else None),
                                  value.amount.text if value.amount else None, value.date.isoformat() if value.date else None,
                                  value.direction) for value in item.movements))
        return item.kind, movements

    def wait(self, job_id: str, timeout: float | None = None) -> ImportJob:
        future = self._futures.get(job_id)
        if future is not None:
            future.result(timeout=timeout)
        return self.get_job(job_id)

    def close(self, *, wait: bool = True) -> None:
        if hasattr(self,'_online_jobs'):
            self._online_jobs.close()
        self.executor.shutdown(wait=wait, cancel_futures=False)
        self._reparse_executor.shutdown(wait=wait, cancel_futures=False)
