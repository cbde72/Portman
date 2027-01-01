"""Kleiner zustandsbehafteter Vertrags-Fake mit ausschließlich synthetischen Daten.

Er prüft DTO-/Anwendungsabläufe, aber keine persistente Transaktion und keine Finanzlogik.
"""
from dataclasses import asdict, is_dataclass, replace
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from uuid import uuid4

from portman_v10.application.contracts import (
    AssignDocument, DismissDocumentAssignment, DocumentAssignment, DocumentAssignmentPage, DocumentAssignmentRelease,
    ReleaseDocumentAssignments, OverwriteReport, PreviousImport,
    Account, AccountIdentifier, AccountInput, AccountPage, ApplicationError, BalanceLine, BalanceHistoryPoint, BalanceHistoryPage, CandidateReviewState, CommitImport,
    DepotCashAccountLink, DepotCashAccountLinkInput,
    CashFlowClassification, CashFlowClassificationInput, ClearCashFlowClassificationInput, TransferConfirmationSummary,
    TransferSuggestion, TransferSuggestionLeg, TransferSuggestionPage, CommitReport, ConflictDecision, Document, DocumentContent, DocumentUpload, DocumentUploadResult, ErrorCode, ExecuteRollback,
    AssignCashFlowCategory, CashFlowCategory, CashFlowCategoryInput, CashFlowCategoryPage, CashFlowCategoryRule, CashFlowCategoryRulePage, CashFlowCategoryRuleInput,
    ExemptionOrder, ExemptionOrderInput, ImportDocumentResult, ImportJob, ImportPage, ImportPreview, ImportReviewState, ImportStart, ImportSummary,
    Instrument, InstrumentIdentifier, InstrumentInput, InstrumentPage, OpenFigiLookupResult, OpenFigiSuggestion, OpeningBalance, OpeningBalanceInput, Overview, PossibleDuplicatePage, PreviewItem, RollbackPreview,
    RollbackReport, RollbackSelection, Search, TaxConsumption, TaxSubjectPage, TaxSummary,
    TaxSubject, TaxSubjectInput, TaxConsumptionInput, TaxInstitutionSetting, TaxInstitutionSettingInput, LossPotOpening, LossPotOpeningInput, TransactionDetail, TransactionPage, TransactionSummary,
    IntegrityReport,
    DerivedBalancesRebuildReport,
    ReprocessingDocumentOptions, ReprocessingDocumentPage, ImportRejection,
    CapitalActionInput, CapitalActionReport,
    BaseRate, BaseRateInput, FundCharacteristic, FundCharacteristicInput,
    ExportPage,
    RecurringSuggestion,
    AuditChange, AuditPage, ChangeFeedItem, ChangeFeedPage, MarketPrice, MarketPriceInput, MarketValueLine, MarketValueReport, StoredPrices,
    ExchangeRate, ExchangeRateInput, CurrencyConversion, CurrencyConversionInput,
)
from portman_v10.application.depot_totals import holdings_totals
from portman_v10.domain.values import ExactValue, compare_decimal_text, sum_decimal_text
from portman_v10.domain.rational import RationalAmount
from portman_v10.application.exporting import BALANCE_FIELDS, TRANSACTION_FIELDS, export_cursor, render_export_page
from portman_v10.application.recurring import CashOccurrence, detect_recurring


from .online_banking import OfflineOnlineService


class FakeService(OfflineOnlineService):
    """Synthetischer In-Memory-Service zum Entwickeln späterer Oberflächen."""

    def __init__(self):
        self.data_revision = 1
        self.audit_changes: list[AuditChange] = []
        self.change_feed: list[ChangeFeedItem] = []
        self.accounts = {
            "demo-giro": Account("demo-giro", "Demo-Giro", "cash", "checking", "Beispielbank", "EUR", None, True, 1),
            "demo-savings": Account("demo-savings", "Demo-Tagesgeld", "cash", "savings", "Beispielbank", "EUR", None, True, 1),
            "demo-depot": Account("demo-depot", "Demo-Depot", "position", "depot", "Beispielbank", None, "demo-giro", True, 1),
            "demo-old-depot": Account("demo-old-depot", "Demo-Altdepot", "position", "depot", "Beispielbank", None, None, False, 1),
        }
        self.depot_cash_links = {"legacy-demo-depot": DepotCashAccountLink("legacy-demo-depot", "demo-depot", "demo-giro", "settlement", None, None, True, 1)}
        self.instruments = {"demo-fund": Instrument("demo-fund", "Beispiel-Fonds", "fund", "DE000DEMO001", None)}
        self.fund_characteristics: dict[str, list[FundCharacteristic]] = {}
        # V10-217: synthetische Belege zur Teilfreistellungsquote je Instrument (Fake ohne Steuermitteilungsspeicher).
        self.fund_characteristic_evidence: dict[str, list] = {}
        self.base_rates: dict[int, BaseRate] = {}
        self.document_assignments: dict[str, DocumentAssignment] = {}
        self.market_prices: dict[tuple[str, date, str], MarketPrice] = {}
        self.exchange_rates: dict[str, ExchangeRate] = {}
        self.openings: dict[str, OpeningBalance] = {}
        self.transactions = {
            "synthetic-buy-001": TransactionSummary("synthetic-buy-001", date(2025, 11, 12), "buy", "Beispielkauf", ("demo-giro", "demo-depot"), ("demo-fund",), ExactValue("-201"), "EUR", quantity=ExactValue("2"), quantity_instrument_id="demo-fund"),
            "synthetic-dividend-001": TransactionSummary("synthetic-dividend-001", date(2025, 3, 25), "dividend", "Beispielausschüttung", ("demo-giro",), ("demo-fund",), ExactValue("8"), "EUR"),
            "synthetic-transfer-001": TransactionSummary("synthetic-transfer-001", date(2025, 4, 2), "own_transfer", "Eigener Transfer", ("demo-giro", "demo-savings"), (), ExactValue("-100"), "EUR"),
            "synthetic-inactive-001": TransactionSummary("synthetic-inactive-001", date(2024, 8, 1), "interest", "Buchung deaktiviertes Konto", ("demo-old-depot",), (), ExactValue("0.01"), "EUR", False),
        }
        self.cash_flow_classifications: dict[str, CashFlowClassification] = {}
        self.cash_flow_categories: dict[str, CashFlowCategory] = {}
        self.cash_flow_category_rules: dict[str, CashFlowCategoryRule] = {}
        self.event_category_assignments: dict[str, tuple[str, str, str | None]] = {}
        self.details = {
            "synthetic-buy-001": TransactionDetail(self.transactions["synthetic-buy-001"], (("demo-depot", "demo-fund", ExactValue("2"), None, date(2025, 11, 10)), ("demo-giro", "EUR", ExactValue("-201"), "EUR", date(2025, 11, 12))), (("trade_value", ExactValue("200"), "EUR"), ("fee", ExactValue("1"), "EUR")), ("demo-buy-note",), 1,
                (("demo-lot-buy-001", ExactValue("2"), ExactValue("200"), "EUR", date(2025, 11, 10)),)),
            "synthetic-dividend-001": TransactionDetail(self.transactions["synthetic-dividend-001"], (("demo-giro", "EUR", ExactValue("8"), "EUR", date(2025, 3, 25)),), (("gross", ExactValue("10"), "EUR"), ("tax", ExactValue("2"), "EUR")), ("demo-dividend-note",), 1),
        }
        content = b"synthetic,non-sensitive,reference-document\n"
        self.documents = {"demo-buy-note": DocumentContent(Document("demo-buy-note", "Beispielkauf.txt", "text/plain", len(content), sha256(content).hexdigest()), content)}
        self.documents["demo-dividend-note"] = DocumentContent(Document("demo-dividend-note", "Beispielausschuettung.txt", "text/plain", len(content), sha256(content).hexdigest()), content)
        self.jobs: dict[str, ImportJob] = {}
        self.previews: dict[str, ImportPreview] = {}
        self.import_started_at: dict[str, str] = {}
        self.import_documents: dict[str, tuple[str, ...]] = {}
        self.import_rejections: list[ImportRejection] = []
        self.committed: dict[str, CommitReport] = {}
        self.deleted_import_operations: dict[str, tuple[str, int]] = {}
        self.discarded: set[str] = set()
        self.rolled_back: dict[str, RollbackReport] = {}
        self.rollback_plans: dict[str, tuple[str, ...]] = {}
        self.request_inputs: dict[str, tuple[str, object]] = {}
        self.orders: dict[tuple[str, int], ExemptionOrder] = {}
        self.order_history: dict[tuple[str, int], list[ExemptionOrder]] = {}
        self.tax_subjects: dict[str, TaxSubject] = {
            "demo-tax-subject": TaxSubject("demo-tax-subject", "Beispielbank:Demo", "Demo-Inhaber", ("demo-giro",), 1)
        }
        self.tax_institution_settings: dict[str, TaxInstitutionSetting] = {}
        self.loss_pot_openings: dict[tuple, LossPotOpening] = {}
        self.tax_consumptions: dict[tuple[str, int], list[TaxConsumptionInput]] = {}
        self.tax_summaries: dict[tuple[str, int], TaxSummary] = {
            ("demo-tax-subject", 2025): TaxSummary(
                "demo-tax-subject", 2025, None,
                (TaxConsumption(ExactValue("2"), "cumulative", date(2025, 12, 31), ("demo-tax-note",), "incomplete"),),
                ExactValue("2"), None, date(2025, 12, 31), "incomplete", 1,
            )
        }

    def _record_audit(self, entity_type: str, entity_id: str, operation: str, before, after) -> None:
        def serialize(value):
            if value is None:
                return None
            raw = asdict(value) if is_dataclass(value) else value
            return json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                              default=lambda item: item.isoformat() if hasattr(item, "isoformat") else str(item))
        self.audit_changes.append(AuditChange(len(self.audit_changes) + 1, self.data_revision, datetime.now(timezone.utc).isoformat(),
                                              None, None, entity_type, entity_id, operation, serialize(before),
                                              serialize(after) if after is not None else "null"))
        self.change_feed.append(ChangeFeedItem(self.data_revision, entity_type, entity_id))

    def list_changes_since(self, since_revision: int, cursor: str | None = None, limit: int = 100) -> ChangeFeedPage:
        if since_revision < 0 or not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "since_revision muss nichtnegativ und limit zwischen 1 und 500 sein")
        if since_revision > self.data_revision:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "since_revision liegt hinter der aktuellen Datenrevision")
        offset = 0
        if cursor:
            try:
                raw_revision, raw_since, raw_offset = cursor.split(":", 2)
                if int(raw_revision) != self.data_revision or int(raw_since) != since_revision:
                    raise ApplicationError(ErrorCode.STALE_REVISION, "Änderungsfeed ist veraltet; Abfrage neu starten")
                offset = int(raw_offset)
                if offset < 0:
                    raise ValueError("negativer Offset")
            except ValueError as error:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Änderungsfeed-Cursor ungültig") from error
        unique = {(item.revision, item.entity_type, item.entity_id): item for item in self.change_feed
                  if since_revision < item.revision <= self.data_revision}
        rows = tuple(unique[key] for key in sorted(unique))
        items = rows[offset:offset + limit]
        next_cursor = f"{self.data_revision}:{since_revision}:{offset + limit}" if offset + limit < len(rows) else None
        return ChangeFeedPage(items, next_cursor, self.data_revision)

    def list_audit_changes(self, entity_type: str | None = None, entity_id: str | None = None,
                           cursor: str | None = None, limit: int = 100) -> AuditPage:
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        filter_hash = sha256(json.dumps((entity_type,entity_id), ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
        high_water = len(self.audit_changes)
        before_id = high_water + 1
        if cursor:
            try:
                raw_revision, raw_before, raw_high, cursor_filter_hash = cursor.split(":", 3)
                if int(raw_revision) != self.data_revision:
                    raise ApplicationError(ErrorCode.STALE_REVISION, "Änderungsprotokoll wurde geändert; Liste neu starten")
                if cursor_filter_hash != filter_hash:
                    raise ApplicationError(ErrorCode.STALE_REVISION, "Filter des Änderungsprotokolls wurden geändert; Liste neu starten")
                before_id, token_high = int(raw_before), int(raw_high)
                if before_id < 1 or token_high < before_id or token_high > high_water:
                    raise ValueError("ungültiger Protokollcursor")
                high_water = token_high
            except ValueError as error:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Protokollcursor ungültig") from error
        rows = [item for item in self.audit_changes if (entity_type is None or item.entity_type == entity_type)
                and (entity_id is None or item.entity_id == entity_id)
                and item.audit_id <= high_water and item.audit_id < before_id]
        selected = tuple(reversed(rows[-(limit + 1):]))
        more = len(selected) > limit
        selected = selected[:limit]
        next_cursor = f"{self.data_revision}:{selected[-1].audit_id}:{high_water}:{filter_hash}" if more and selected else None
        return AuditPage(selected, next_cursor, self.data_revision)

    def _page(self, cursor: str | None, limit: int, count: int) -> tuple[int, str | None]:
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        offset = 0
        if cursor:
            try:
                revision, raw_offset = cursor.split(":", 1)
                if int(revision) != self.data_revision:
                    raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Suche neu starten")
                offset = int(raw_offset)
            except (ValueError, TypeError) as error:
                if isinstance(error, ApplicationError):
                    raise
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Cursor ungültig") from error
        next_offset = offset + limit
        return offset, f"{self.data_revision}:{next_offset}" if next_offset < count else None

    def check_integrity(self) -> IntegrityReport:
        return IntegrityReport(self.data_revision, ())

    def apply_capital_action(self, value: CapitalActionInput) -> CapitalActionReport:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Synthetischer Dienst unterstützt Kapitalmaßnahmen noch nicht")

    def list_capital_actions(self, account_id: str | None = None):
        """Fake ohne Kapitalmaßnahmen."""
        return ()

    def revert_capital_action(self, event_id: str, expected_data_revision: int) -> int:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Kapitalmaßnahme nicht gefunden")

    def suggest_capital_actions(self, account_id: str):
        """Fake ohne Reports: keine Vorschläge."""
        return ()

    def list_open_document_capital_actions(self, account_id: str):
        """Fake ohne importierte Kapitalmaßnahmen-Belege."""
        return ()

    def list_accounts(self, cursor: str | None = None, limit: int = 100) -> AccountPage:
        ordered = tuple(sorted(self.accounts.values(), key=lambda row: row.account_id))
        offset, next_cursor = self._page(cursor, limit, len(ordered))
        return AccountPage(ordered[offset:offset + limit], next_cursor, self.data_revision)

    def find_accounts_by_identifier(self, kind: str, context: str | None, value: str) -> tuple[str, ...]:
        return tuple(sorted(account.account_id for account in self.accounts.values()
                            if any(identifier.identifier_type == kind and identifier.value == value
                                    and (context is None or identifier.context == context)
                                    for identifier in account.identifiers)))

    def find_instruments_by_identifier(self, kind: str, context: str, value: str) -> tuple[str, ...]:
        kind = kind.upper()
        return tuple(sorted(item.instrument_id for item in self.instruments.values()
                            if context == "standard" and ((kind == "ISIN" and item.isin == value) or (kind == "WKN" and item.wkn == value))))

    def list_import_folders(self):
        from portman_v10.application.contracts import ImportFolderPage

        return ImportFolderPage((), self.data_revision)

    def list_import_folder_files(self, folder, cursor=None, limit=50):
        from portman_v10.application.contracts import ImportFolderFilePage

        return ImportFolderFilePage(folder, (), None, self.data_revision)

    def list_import_folder_first_files(self, limit=50):
        return ()

    def begin_page_reads(self): return None
    def end_page_reads(self): return None

    def get_last_change(self):
        return None

    def get_last_import_at(self) -> str | None:
        return max((self.import_started_at[import_id] for import_id in self.committed), default=None)

    def list_imports(self, cursor: str | None = None, limit: int = 100) -> ImportPage:
        ordered_jobs = tuple(sorted(self.jobs.values(), key=lambda job: (self.import_started_at[job.import_id], job.import_id), reverse=True))
        offset, next_cursor = self._page(cursor, limit, len(ordered_jobs))
        rolled_back_ids = {import_id for report in self.rolled_back.values() for import_id in report.removed_import_ids}
        summaries = tuple(ImportSummary(
            job.import_id, job.job_id, self.import_started_at[job.import_id],
            "rolled_back" if job.import_id in rolled_back_ids else "committed" if job.import_id in self.committed else "cancelled" if job.import_id in self.discarded else "preview",
            job.state, tuple(self.documents[item].metadata.name for item in self.import_documents[job.import_id]),
            len(self.previews[job.import_id].items) if job.import_id in self.previews else 0,
            job.import_id in self.committed or job.import_id not in self.committed and any(job.import_id in report.removed_import_ids for report in self.rolled_back.values()),
        ) for job in ordered_jobs[offset:offset + limit])
        open_count = sum(job.state in {"queued", "running", "needs_review"} for job in self.jobs.values())
        return ImportPage(summaries, next_cursor, self.data_revision, open_count)

    def search_imports(self, *, cursor: str | None = None, limit: int = 50, status: str | None = None,
                       query: str | None = None, bank: str | None = None, date_from: str | None = None,
                       date_to: str | None = None) -> ImportPage:
        page = self.list_imports(None, 500)
        rows = [item for item in page.items
                if (status not in {"pending", "history", "failed_cancelled"} or
                    (item.import_status in {"started", "preview", "failed"} if status == "pending" else
                     item.import_status in {"committed", "cancelled", "rolled_back"} if status == "history" else
                     item.import_status in {"failed", "cancelled"}))
                and (status not in {"started", "preview", "committed", "cancelled", "failed", "rolled_back"} or item.import_status == status)
                and (not query or query.casefold() in " ".join(item.filenames).casefold() or query.casefold() in (item.bank or "").casefold())
                and (not bank or bank.casefold() in (item.bank or "").casefold())
                and (not date_from or item.started_at[:10] >= date_from)
                and (not date_to or item.started_at[:10] <= date_to)]
        offset, next_cursor = self._page(cursor, limit, len(rows))
        return ImportPage(tuple(rows[offset:offset + limit]), next_cursor, page.data_revision, page.open_count)

    def get_account(self, account_id: str) -> Account:
        try:
            return self.accounts[account_id]
        except KeyError as error:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden") from error

    def save_account(self, value: AccountInput, expected_revision: int | None) -> Account:
        if not value.name.strip():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kontoname ist erforderlich")
        if value.kind == "cash" and not value.currency:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geldkonto benötigt Währung")
        if value.kind == "position" and value.currency is not None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bestandskonto darf keine Kontowährung haben")
        account_id = value.account_id
        current = self.accounts.get(account_id) if account_id else None
        if value.account_id and current is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden")
        if current and expected_revision != current.revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
        if not current and expected_revision is not None:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Neues Konto darf keine erwartete Revision haben")
        if value.reference_account_id:
            reference = self.accounts.get(value.reference_account_id)
            if reference is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Referenzkonto nicht gefunden")
            if reference.kind != "cash":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Referenzkonto muss ein Geldkonto sein")
        account_id = account_id or f"demo-account-{len(self.accounts) + 1}"
        saved = Account(account_id, value.name, value.kind, value.subtype, value.institution, value.currency,
                        value.reference_account_id, current.active if current else True, (current.revision + 1) if current else 1,
                        value.identifiers, current.include_in_total if current else True)
        self.accounts[account_id] = saved
        self.data_revision += 1
        self._record_audit("account", account_id, "update" if current else "create", current, saved)
        return saved

    def rename_account(self, account_id: str, name: str, expected_revision: int) -> Account:
        account = self.get_account(account_id)
        if expected_revision != account.revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
        return self.save_account(AccountInput(
            name, account.kind, account.subtype, account.institution, account.currency,
            account.reference_account_id, account.account_id, account.identifiers,
        ), expected_revision)

    def delete_account(self, account_id: str, expected_revision: int) -> None:
        account = self.get_account(account_id)
        if expected_revision != account.revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
        used = (any(account_id in transaction.account_ids for transaction in self.transactions.values())
                or any(other.reference_account_id == account_id for other in self.accounts.values())
                or any(link.cash_account_id == account_id for link in self.depot_cash_links.values())
                or any(account_id in subject.account_ids for subject in self.tax_subjects.values()))
        if used:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Konto wird noch fachlich verwendet und kann nicht gelöscht werden")
        before = account
        self.accounts.pop(account_id)
        self.depot_cash_links = {key: value for key, value in self.depot_cash_links.items()
                                 if value.depot_account_id != account_id}
        self.data_revision += 1
        self._record_audit("account", account_id, "delete", before, None)

    def list_depot_cash_account_links(self, depot_account_id: str) -> tuple[DepotCashAccountLink, ...]:
        self.get_account(depot_account_id)
        return tuple(sorted((link for link in self.depot_cash_links.values() if link.depot_account_id == depot_account_id),
                            key=lambda link: (link.role, link.valid_from or "", link.link_id)))

    def save_depot_cash_account_link(self, value: DepotCashAccountLinkInput, expected_revision: int | None) -> DepotCashAccountLink:
        from uuid import uuid4
        link_id = value.link_id or uuid4().hex
        current = self.depot_cash_links.get(link_id)
        if (current is None and expected_revision is not None) or (current is not None and current.revision != expected_revision):
            raise ApplicationError(ErrorCode.STALE_REVISION, "Depot-Kontobezug wurde geändert")
        depot, cash = self.get_account(value.depot_account_id), self.get_account(value.cash_account_id)
        if depot.kind != "position" or cash.kind != "cash":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Depotverknüpfung benötigt ein Depot und ein Geldkonto")
        if value.is_default:
            start, end = value.valid_from or "0000-01-01", value.valid_to or "9999-12-31"
            for other in self.depot_cash_links.values():
                if other.depot_account_id == value.depot_account_id and other.is_default and other.link_id != link_id:
                    if start <= (other.valid_to or "9999-12-31") and (other.valid_from or "0000-01-01") <= end:
                        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Standard-Verrechnungskonto überschneidet sich zeitlich")
        saved = DepotCashAccountLink(link_id, value.depot_account_id, value.cash_account_id, value.role, value.valid_from,
                                    value.valid_to, value.is_default, current.revision + 1 if current else 1)
        self.depot_cash_links[link_id] = saved
        self.data_revision += 1
        return saved

    def close_depot_cash_account_link(self, link_id: str, valid_to: str, expected_revision: int) -> DepotCashAccountLink:
        current = self.depot_cash_links.get(link_id)
        if current is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Depot-Kontobezug nicht gefunden")
        if current.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Depot-Kontobezug wurde geändert")
        if current.valid_from and valid_to < current.valid_from:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Gültigkeitsende liegt vor dem Beginn")
        saved = replace(current, valid_to=valid_to, revision=current.revision + 1)
        self.depot_cash_links[link_id] = saved
        self.data_revision += 1
        return saved

    def deactivate_account(self, account_id: str, expected_revision: int, closing_date=None, target_account_id=None) -> Account:
        # Der Fake führt keine Salden; die Abschlussbuchung (Restsaldo auf Zielkonto) prüft nur der SQLite-Store.
        account = self.get_account(account_id)
        if account.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
        if account.active:
            updated = replace(account, active=False, revision=account.revision + 1)
            self.accounts[account_id] = updated
            self.data_revision += 1
            self._record_audit("account", account_id, "deactivate", account, updated)
            return updated
        return account

    def activate_account(self, account_id: str, expected_revision: int) -> Account:
        account = self.get_account(account_id)
        if account.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
        if account.active:
            return account
        updated = replace(account, active=True, revision=account.revision + 1)
        self.accounts[account_id] = updated
        self.data_revision += 1
        self._record_audit("account", account_id, "activate", account, updated)
        return updated

    def set_account_total_inclusion(self, account_id: str, expected_revision: int, include: bool) -> Account:
        if not isinstance(include, bool):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Gesamtsaldo-Einstellung muss wahr oder falsch sein")
        account = self.get_account(account_id)
        if account.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
        if account.include_in_total == include:
            return account
        updated = replace(account, include_in_total=include, revision=account.revision + 1)
        self.accounts[account_id] = updated
        self.data_revision += 1
        self._record_audit("account", account_id, "update", account, updated)
        return updated

    def get_instrument(self, instrument_id: str) -> Instrument:
        try:
            return self.instruments[instrument_id]
        except KeyError as error:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument nicht gefunden") from error

    def get_instruments(self, instrument_ids: tuple[str, ...]) -> tuple[Instrument, ...]:
        return tuple(self.instruments[value] for value in dict.fromkeys(instrument_ids) if value in self.instruments)

    def confirm_instrument_review(self, instrument_id: str, expected_revision: int) -> Instrument:
        instrument = self.get_instrument(instrument_id)
        if instrument.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Instrument-Revision ist veraltet")
        if instrument.review_status == "confirmed":
            return instrument
        updated = replace(instrument, review_status="confirmed", reviewed_at="2026-11-11T00:00:00+01:00",
                          revision=instrument.revision + 1)
        self.instruments[instrument_id] = updated
        self._record_audit("instrument", instrument_id, "review", instrument, updated)
        return updated

    def list_instruments(self, cursor: str | None = None, limit: int = 100) -> InstrumentPage:
        ordered = tuple(sorted(self.instruments.values(), key=lambda row: row.instrument_id))
        offset, next_cursor = self._page(cursor, limit, len(ordered))
        return InstrumentPage(ordered[offset:offset + limit], next_cursor, self.data_revision)

    def save_instrument(self, value: InstrumentInput, expected_revision: int | None) -> Instrument:
        if not value.name.strip() or not value.asset_type.strip():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Name und Anlageart sind erforderlich")
        existing = self.instruments.get(value.instrument_id) if value.instrument_id else None
        if value.instrument_id and existing is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument nicht gefunden")
        if existing and expected_revision != existing.revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Instrument-Revision ist veraltet")
        if not existing and expected_revision is not None:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Neues Instrument darf keine erwartete Revision haben")
        instrument_id = existing.instrument_id if existing else f"demo-instrument-{len(self.instruments) + 1}"
        saved = Instrument(instrument_id, value.name, value.asset_type, value.isin, value.wkn, existing.revision + 1 if existing else 1, value.identifiers)
        self.instruments[instrument_id] = saved
        self.data_revision += 1
        self._record_audit("instrument", instrument_id, "update" if existing else "create", existing, saved)
        return saved

    def suggest_instrument(self, instrument_id: str | None = None, isin: str | None = None,
                           wkn: str | None = None) -> OpenFigiLookupResult:
        instrument = self.get_instrument(instrument_id) if instrument_id else None
        if instrument and (isin is not None or wkn is not None):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bei einer Instrument-ID werden ISIN/WKN aus dem gespeicherten Instrument gelesen")
        return OpenFigiLookupResult(instrument.instrument_id if instrument else None,
                                    instrument.revision if instrument else None,
                                    message="Online-Abruf ist im FakeService abgeschaltet.")

    def online_lookup_enabled(self) -> bool:
        return False

    def list_instrument_suggestions(self) -> tuple[OpenFigiLookupResult, ...]:
        return tuple(OpenFigiLookupResult(item.instrument_id, item.revision,
                                          message="Online-Abruf ist im FakeService abgeschaltet.")
                     for item in sorted(self.instruments.values(), key=lambda value: value.instrument_id))

    def apply_instrument_suggestion(self, instrument_id: str, expected_revision: int,
                                    suggestion: OpenFigiSuggestion, accepted_fields: tuple[str, ...]) -> Instrument:
        allowed_fields = {"name", "asset_type", "figi", "ticker"}
        if not accepted_fields or len(set(accepted_fields)) != len(accepted_fields) or not set(accepted_fields) <= allowed_fields:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Vorschlagsfelder müssen einzeln und ausdrücklich ausgewählt werden")
        current = self.get_instrument(instrument_id)
        if current.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Instrument wurde zwischenzeitlich geändert; bitte Vorschlag erneut prüfen")
        context = suggestion.exch_code or "global"
        identifiers = list(current.identifiers)
        for field_name, identifier_type, identifier_value in (("figi", "FIGI", suggestion.figi), ("ticker", "ticker", suggestion.ticker)):
            if field_name not in accepted_fields:
                continue
            if not identifier_value:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"Ausgewähltes Vorschlagsfeld {field_name} ist leer")
            identifiers = [item for item in identifiers
                           if not (item.provider == "openfigi" and item.identifier_type == identifier_type)]
            identifiers.append(InstrumentIdentifier("openfigi", identifier_type, context, identifier_value))
        if "asset_type" in accepted_fields and suggestion.asset_type is None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "OpenFIGI-Instrumentart ist nicht eindeutig und kann nicht übernommen werden")
        value = InstrumentInput(
            suggestion.name if "name" in accepted_fields else current.name,
            suggestion.asset_type if "asset_type" in accepted_fields else current.asset_type,
            current.isin, current.wkn, current.instrument_id, tuple(identifiers),
        )
        return self.save_instrument(value, expected_revision)

    def save_fund_characteristic(self, value: FundCharacteristicInput) -> FundCharacteristic:
        if value.instrument_id not in self.instruments:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument nicht gefunden")
        if value.source_document_id not in self.documents:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Belegquelle für Fondsmerkmal nicht gefunden")
        records = self.fund_characteristics.setdefault(value.instrument_id, [])
        current = next((item for item in records if item.valid_from == value.valid_from and item.source_document_id == value.source_document_id), None)
        if (current is None and value.expected_revision is not None) or (current is not None and current.revision != value.expected_revision):
            raise ApplicationError(ErrorCode.STALE_REVISION, "Fondsmerkmal-Revision ist veraltet")
        saved = FundCharacteristic(value.instrument_id,value.fund_type,value.partial_exemption_rate,value.valid_from,value.valid_to,
                                   value.source_document_id,current.revision+1 if current else 1)
        if current:
            records.remove(current)
        records.append(saved)
        self.data_revision += 1
        self._record_audit("fund_characteristic", value.instrument_id, "update" if current else "create", current, saved)
        return saved

    def save_market_price(self, value: MarketPriceInput) -> MarketPrice:
        if value.instrument_id not in self.instruments:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument für Kurs nicht gefunden")
        key = (value.instrument_id,value.as_of,value.source.strip())
        current = self.market_prices.get(key)
        saved = MarketPrice(current.price_id if current else uuid4().hex,value.instrument_id,value.as_of,value.price,
                            value.currency.strip().upper(),value.source.strip(),value.fetched_at,value.completeness,
                            current.revision + 1 if current else 1)
        self.market_prices[key] = saved
        self.data_revision += 1
        self._record_audit("market_price",saved.price_id,"update" if current else "create",current,saved)
        return saved

    def get_market_values(self, as_of: date, account_ids: tuple[str, ...] = ()) -> MarketValueReport:
        if any(account_id not in self.accounts for account_id in account_ids):
            raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein Konto für die Marktwertabfrage wurde nicht gefunden")
        holdings = [line for line in self.get_overview(as_of, account_ids).lines if line.instrument_id]
        groups: dict[str, list[BalanceLine]] = {}
        for line in holdings:
            groups.setdefault(line.instrument_id, []).append(line)
        result = []
        for instrument_id, lines in sorted(groups.items()):
            quantity_complete = all(line.value is not None and line.completeness == "complete" for line in lines)
            quantity = ExactValue(sum_decimal_text(line.value.text for line in lines if line.value)) if quantity_complete else None
            candidates = [price for price in self.market_prices.values()
                          if price.instrument_id == instrument_id and price.as_of <= as_of]
            price = None
            if candidates:
                latest = max(item.as_of for item in candidates)
                latest_prices = [item for item in candidates if item.as_of == latest]
                signatures = {(item.price.text if item.price else None,item.currency) for item in latest_prices}
            else:
                latest_prices, signatures = [], set()
            sources = tuple(sorted(item.source for item in latest_prices))
            currency = None
            total = None
            if not quantity_complete:
                completeness = "incomplete" if any(line.completeness == "incomplete" for line in lines) else "unknown"
            elif not latest_prices or any(item.price is None or item.completeness == "unknown" for item in latest_prices):
                completeness = "unknown"
            elif len(signatures) != 1:
                completeness = "incomplete"
            else:
                text, currency = next(iter(signatures))
                price = ExactValue(text)
                completeness = "complete" if all(item.completeness == "complete" for item in latest_prices) else "incomplete"
                total = RationalAmount.from_decimal(quantity.text) * RationalAmount.from_decimal(price.text)
            result.append(MarketValueLine(instrument_id,quantity,price,latest_prices[0].as_of if price else None,currency,total,completeness,sources))
        return MarketValueReport(as_of,tuple(result),self.data_revision)

    def save_exchange_rate(self, value: ExchangeRateInput) -> ExchangeRate:
        base, quote, source = value.base_currency.strip().upper(), value.quote_currency.strip().upper(), value.source.strip()
        current = next((item for item in self.exchange_rates.values()
                        if (item.base_currency,item.quote_currency,item.as_of,item.source)==(base,quote,value.as_of,source)),None)
        saved = ExchangeRate(current.rate_id if current else uuid4().hex,base,quote,value.as_of,value.rate,source,value.fetched_at,
                             value.completeness,current.revision + 1 if current else 1)
        self.exchange_rates[saved.rate_id] = saved
        self.data_revision += 1
        self._record_audit("exchange_rate",saved.rate_id,"update" if current else "create",current,saved)
        return saved

    def get_exchange_rate(self, rate_id: str) -> ExchangeRate:
        try:
            return self.exchange_rates[rate_id]
        except KeyError as error:
            raise ApplicationError(ErrorCode.NOT_FOUND,"Wechselkurs nicht gefunden") from error

    def convert_currency(self, value: CurrencyConversionInput) -> CurrencyConversion:
        if value.expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION,"Wechselkursbestand wurde geändert; bitte neu prüfen")
        rate = self.get_exchange_rate(value.rate_id)
        if rate.completeness != "complete":
            raise ApplicationError(ErrorCode.INCOMPLETE_RESULT,"Unvollständiger Wechselkurs kann nicht zur Umrechnung verwendet werden")
        source, target = value.from_currency.strip().upper(), value.to_currency.strip().upper()
        amount = RationalAmount.from_decimal(value.amount.text)
        if (source,target)==(rate.base_currency,rate.quote_currency):
            converted = amount * RationalAmount.from_decimal(rate.rate.text)
        elif (source,target)==(rate.quote_currency,rate.base_currency):
            converted = amount / RationalAmount.from_decimal(rate.rate.text)
        else:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR,"Ausgewählter Wechselkurs passt nicht zur angeforderten Währungsrichtung")
        return CurrencyConversion(value.amount,converted,source,target,rate.rate_id,rate.rate,rate.as_of,rate.source,True,self.data_revision)

    def get_fund_characteristic(self, instrument_id: str, as_of: date) -> FundCharacteristic | None:
        rows = [item for item in self.fund_characteristics.get(instrument_id,())
                if item.valid_from <= as_of and (item.valid_to is None or item.valid_to >= as_of)]
        if not rows:
            return None
        latest_valid_from = max(item.valid_from for item in rows)
        latest = [item for item in rows if item.valid_from == latest_valid_from]
        values = {(item.fund_type,item.partial_exemption_rate.text,item.valid_to) for item in latest}
        if len(values) > 1:
            return None
        return min(latest,key=lambda item:item.source_document_id)

    def suggest_fund_characteristic(self, instrument_id: str, as_of: date):
        from portman_v10.application.fund_characteristics import suggest
        if instrument_id not in self.instruments:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument nicht gefunden")
        evidence = [item for item in self.fund_characteristic_evidence.get(instrument_id, ())
                    if item.as_of is None or item.as_of <= as_of]
        return suggest(instrument_id, evidence, self.get_fund_characteristic(instrument_id, as_of), self.data_revision)

    def save_base_rate(self, value: BaseRateInput) -> BaseRate:
        if not isinstance(value, BaseRateInput):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Basiszins hat den falschen Vertragstyp")
        rates = self.base_rates
        current = rates.get(value.tax_year)
        if (current is None) != (value.expected_revision is None) or (current is not None and current.revision != value.expected_revision):
            raise ApplicationError(ErrorCode.STALE_REVISION, "Basiszins-Revision ist veraltet")
        saved = BaseRate(value.tax_year, value.rate, value.source.strip(), value.published_on, current.revision + 1 if current else 1)
        rates[value.tax_year] = saved
        self.data_revision += 1
        self._record_audit("base_rate", str(value.tax_year), "update" if current else "create", current, saved)
        return saved

    def recalculate_advance_tax(self, tax_year: int):
        """Fake ohne Steuermitteilungsspeicher: keine belegten Vorabpauschalen, also leere Rückrechnung."""
        from portman_v10.application.contracts import AdvanceTaxRecalculation
        return AdvanceTaxRecalculation(tax_year, (), self.data_revision)

    def forecast_advance_tax(self, as_of: date):
        """Fake ohne Kurs- und Tranchenmodell: keine Prognosezeilen."""
        from portman_v10.application.contracts import AdvanceTaxForecast
        return AdvanceTaxForecast(as_of.year, as_of.year + 1, as_of, (), (), self.data_revision)

    def list_base_rates(self) -> tuple[BaseRate, ...]:
        return tuple(value for _year, value in sorted(self.base_rates.items()))

    def record_opening(self, value: OpeningBalanceInput) -> OpeningBalance:
        account = self.accounts.get(value.account_id)
        if account is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Eröffnungskonto nicht gefunden")
        money = value.currency is not None
        if money and (account.kind != "cash" or account.currency != value.currency):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geld-Eröffnung muss zur Kontowährung passen")
        if not money and account.kind != "position":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mengen-Eröffnung benötigt ein Bestandskonto")
        if not money and value.instrument_id not in self.instruments:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Eröffnungsinstrument nicht gefunden")
        if value.opening_id in self.openings:
            raise ApplicationError(ErrorCode.POSSIBLE_DUPLICATE, "Eröffnungs-ID existiert bereits")
        has_quantity = value.quantity is not None and compare_decimal_text(value.quantity.text, "0") > 0
        basis = "not_applicable" if money or not has_quantity else "known" if value.acquisition_cost is not None else "unknown"
        saved = OpeningBalance(
            value.opening_id, f"opening-event-{value.opening_id}", f"opening-position-{value.opening_id}",
            f"opening-lot-{value.opening_id}" if not money and has_quantity else None, value.account_id, value.effective_date,
            value.amount, value.quantity, value.currency, value.instrument_id, basis, value.acquired_on,
            value.acquisition_cost, value.cost_currency, value.note,
        )
        self.openings[value.opening_id] = saved
        self.data_revision += 1
        self._record_audit("opening", value.opening_id, "create", None, saved)
        return saved

    def get_opening(self, opening_id: str) -> OpeningBalance:
        try:
            return self.openings[opening_id]
        except KeyError as error:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Eröffnungsbestand nicht gefunden") from error

    def delete_opening(self, opening_id: str, expected_data_revision: int) -> int:
        if expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Rücknahme neu prüfen")
        try:
            before = self.openings.pop(opening_id)
        except KeyError as error:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Eröffnungsbestand nicht gefunden") from error
        if before.source_kind != "manual":
            self.openings[opening_id] = before
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Report-Eröffnungen werden über die Rücknahme des Reports entfernt")
        self.data_revision += 1
        self._record_audit("opening", opening_id, "delete", before, None)
        return self.data_revision

    def start_import(self, value: ImportStart) -> ImportJob:
        unknown = [item for item in value.document_ids if item not in self.documents]
        if unknown:
            raise ApplicationError(ErrorCode.NOT_FOUND, f"Unbekanntes synthetisches Dokument: {unknown[0]}")
        import_id = f"demo-import-{len(self.jobs) + 1}"
        job = ImportJob(f"demo-job-{len(self.jobs) + 1}", import_id, "needs_review", 100, 1, document_count=len(value.document_ids), completed_documents=len(value.document_ids))
        self.jobs[job.job_id] = job
        self.import_started_at[import_id] = datetime.now().astimezone().isoformat()
        self.import_documents[import_id] = value.document_ids
        item = PreviewItem(f"{import_id}-candidate-1", "synthetic_confirmation", "unclassified", ("demo-giro",), (), (("cash", ExactValue("8"), "EUR"),), (date(2025, 3, 25),), "Synthetische Bestätigung")
        self.previews[import_id] = ImportPreview(import_id, 1, self.data_revision, (item,))
        return job

    def get_job(self, job_id: str) -> ImportJob:
        try:
            return self.jobs[job_id]
        except KeyError as error:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Importjob nicht gefunden") from error

    def get_job_for_import(self, import_id: str) -> ImportJob:
        job = next((value for value in self.jobs.values() if value.import_id == import_id), None)
        if job is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Importjob nicht gefunden")
        return job

    def get_import_document_results(self, job_id: str) -> tuple[ImportDocumentResult, ...]:
        job = self.get_job(job_id)
        status = "needs_review" if job.state == "needs_review" else "parsed"
        return tuple(ImportDocumentResult(document_id, self.documents[document_id].metadata.name,
                                          status, None, None, None, None, None)
                     for document_id in self.import_documents[job.import_id])

    def get_commit_report(self, import_id: str) -> CommitReport | None:
        return self.committed.get(import_id)

    def cancel_job(self, job_id: str, expected_revision: int) -> ImportJob:
        job = self.get_job(job_id)
        if job.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Job-Revision ist veraltet")
        updated = replace(job, state="cancelled", revision=job.revision + 1)
        self.jobs[job_id] = updated
        return updated

    def get_import_preview(self, import_id: str) -> ImportPreview:
        try:
            return self.previews[import_id]
        except KeyError as error:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Importvorschau nicht gefunden") from error

    def assign_depot_number(self, import_id: str, candidate_id: str, account_id: str, expected_revision: int) -> Account:
        job = self.get_job_for_import(import_id)
        if job.state != "needs_review" or self.get_commit_report(import_id) is not None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Depotnummer kann nur einem offenen Import zugeordnet werden")
        preview = self.get_import_preview(import_id)
        item = next((value for value in preview.items if value.candidate_id == candidate_id), None)
        if item is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Vorschaukandidat nicht gefunden")
        number = item.report_snapshot.depot_number if item.report_snapshot and not item.report_snapshot.depot_account_id else None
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
        value = AccountInput(account.name, account.kind, account.subtype, account.institution, account.currency,
                             account.reference_account_id, account.account_id,
                             tuple(dict.fromkeys((*account.identifiers, identifier))))
        return self.save_account(value, expected_revision)

    def assign_report_section(self, import_id: str, candidate_id: str, account_id: str, expected_revision: int) -> Account:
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
        value = AccountInput(account.name, account.kind, account.subtype, account.institution, account.currency,
                             account.reference_account_id, account.account_id,
                             tuple(dict.fromkeys((*account.identifiers, identifier))))
        return self.save_account(value, expected_revision)

    def renew_import_preview(self, import_id: str):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Im Testdienst nicht verfügbar")

    def get_import_review_state(self, import_id: str, *, include_stale: bool = False) -> ImportReviewState:
        preview = self.get_import_preview(import_id)
        commit_blocker_code = None
        commit_blocker_message = None
        if import_id in self.committed:
            commit_blocker_code = "IMPORT_NOT_READY"
            commit_blocker_message = "Dieser Import ist nicht mehr übernahmebereit"
        elif preview.data_revision != self.data_revision:
            commit_blocker_code = "STALE_REVISION"
            commit_blocker_message = "Vorschau oder Datenbestand hat sich geändert; Importvorschau bitte neu erstellen"
        decisions = {item.candidate_id: item.decision for item in preview.decisions
                     if item.preview_revision <= preview.revision}
        states = []
        for item in preview.items:
            saved = decisions.get(item.candidate_id)
            decision = saved.decision if saved and saved.candidate_revision == item.revision else None
            terminal = item.review_status in {"information", "error", "duplicate_file"}
            allowed = ["ignore"]
            if not terminal and item.review_status == "complete_candidate" and not item.missing_fields and not item.warnings and not item.conflicts:
                allowed.append("accept")
            if not terminal and item.conflicts and all(value.related_event_id for value in item.conflicts):
                allowed.append("link")
            if not terminal and any(movement.account_id is None for movement in item.movements):
                allowed.append("assign_account")
            resolved = terminal or decision is not None
            group = "info" if terminal else "done" if resolved else "action"
            code = next(iter(item.missing_codes), None)
            message = item.missing_fields[0] if item.missing_fields else None
            if code is None and item.conflicts:
                code, message = item.conflicts[0].code.value, item.conflicts[0].message
            states.append(CandidateReviewState(item.candidate_id, item.revision, decision, tuple(allowed), None, None,
                                                code, message, resolved, group, "accept" in allowed, "accept_unmatched" in allowed))
        active = tuple(item for item in preview.items if item.review_status not in {"information", "error", "duplicate_file"})
        unresolved = sum(not item.resolved for item in states)
        undecided = sum(item.decision is None for item, original in zip(states, preview.items)
                        if original.review_status not in {"information", "error", "duplicate_file"})
        return ImportReviewState(preview.import_id, preview.revision, tuple(states), len(active),
                                 sum(movement.movement_type == "cash" for item in active for movement in item.movements),
                                 sum(movement.movement_type == "quantity" for item in active for movement in item.movements),
                                 unresolved, undecided, 0, sum(item.group == "action" for item in states),
                                 unresolved == 0 and commit_blocker_code is None,
                                 commit_blocker_code, commit_blocker_message)

    def list_dividend_reversal_targets(self, import_id: str, candidate_id: str):
        return tuple()

    def discard_import(self, import_id: str, expected_revision: int) -> ImportJob:
        preview = self.get_import_preview(import_id)
        if preview.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau-Revision ist veraltet")
        if import_id in self.committed or self.jobs[next(job_id for job_id, job in self.jobs.items() if job.import_id == import_id)].state != "needs_review":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur eine offene Vorschau kann verworfen werden")
        job_id = next(job_id for job_id, job in self.jobs.items() if job.import_id == import_id)
        updated = replace(self.jobs[job_id], state="cancelled", progress=100, revision=self.jobs[job_id].revision + 1)
        self.jobs[job_id] = updated
        self.previews.pop(import_id, None)
        self.discarded.add(import_id)
        return updated

    def preview_delete_imports(self, import_ids: tuple[str, ...]):
        from portman_v10.application.contracts import DeleteImportPreview
        selected = tuple(sorted(set(import_ids)))
        if not selected:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mindestens ein Import muss ausgewählt sein")
        known = {job.import_id for job in self.jobs.values()}
        if not set(selected).issubset(known):
            raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein Import wurde nicht gefunden")
        return DeleteImportPreview(selected, self.data_revision, (), ())

    def delete_imports(self, import_ids: tuple[str, ...], expected_data_revision: int, request_id: str | None = None,
                       release_instrument_origins: bool = False) -> int:
        selected = tuple(sorted(set(import_ids)))
        if not selected:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mindestens ein Import muss ausgewählt sein")
        input_hash = sha256(repr((selected, expected_data_revision, release_instrument_origins)).encode("utf-8")).hexdigest()
        request_id = request_id or f"delete-imports-{input_hash}"
        if not request_id.strip():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "request_id darf nicht leer sein")
        previous = self.deleted_import_operations.get(request_id)
        if previous:
            if previous[0] != input_hash:
                raise ApplicationError(ErrorCode.REQUEST_ID_REUSED, "request_id wurde bereits für eine andere Eingabe verwendet")
            return previous[1]
        if self.data_revision != expected_data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Datenrevision ist veraltet")
        job_by_import = {job.import_id: (job_id, job) for job_id, job in self.jobs.items()}
        if any(import_id not in job_by_import for import_id in selected):
            raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein Import wurde nicht gefunden")
        rolled_back = {item for report in self.rolled_back.values() for item in report.removed_import_ids}
        if any(
            (job_by_import[item][1].state not in {"cancelled", "failed"} and not (item in rolled_back and job_by_import[item][1].state == "completed"))
            or (item in self.committed and item not in rolled_back)
            for item in selected
        ):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur abgebrochene, verworfene oder zurückgenommene Importe ohne Buchungsbeiträge oder verbliebene Instrumentherkunft können gelöscht werden")
        for import_id in selected:
            job_id, _ = job_by_import[import_id]
            self.jobs.pop(job_id)
            self.previews.pop(import_id, None)
            self.discarded.discard(import_id)
            self.import_documents.pop(import_id, None)
            self.import_started_at.pop(import_id, None)
        self._remove_tax_sources(selected)
        self.rollback_plans = {plan_id: ids for plan_id, ids in self.rollback_plans.items() if not set(ids).intersection(selected)}
        for request_id, report in tuple(self.rolled_back.items()):
            if set(report.removed_import_ids).intersection(selected):
                self.rolled_back.pop(request_id)
        self.data_revision += 1
        self.deleted_import_operations[request_id] = (input_hash, len(selected))
        return len(selected)

    def resolve_import_item(self, import_id: str, decision: ConflictDecision, expected_revision: int) -> ImportPreview:
        preview = self.get_import_preview(import_id)
        if preview.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau-Revision ist veraltet")
        candidate = next((item for item in preview.items if item.candidate_id == decision.candidate_id), None)
        if candidate is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Kandidat nicht gefunden")
        if candidate.revision != decision.candidate_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Kandidatenrevision ist veraltet")
        if decision.decision == "assign_account" and decision.account_id not in self.accounts:
            raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT, "Zielkonto unbekannt")
        updated = replace(preview, revision=preview.revision + 1)
        self.previews[import_id] = updated
        self._record_audit("import_review_decision", f"{import_id}:{decision.candidate_id}", "decision", None, decision)
        return updated

    def resolve_import_items(self, import_id: str, decisions: tuple[ConflictDecision, ...], expected_revision: int) -> ImportPreview:
        preview = self.get_import_preview(import_id)
        if preview.revision != expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau ist veraltet")
        items = {item.candidate_id: item for item in preview.items}
        if len({value.candidate_id for value in decisions}) != len(decisions):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kandidat mehrfach in Sammelentscheidung")
        for decision in decisions:
            candidate = items.get(decision.candidate_id)
            if candidate is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Kandidat nicht gefunden")
            if candidate.revision != decision.candidate_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Kandidatenrevision ist veraltet")
            if decision.decision == "assign_account" and decision.account_id not in self.accounts:
                raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT, "Zielkonto unbekannt")
        updated = replace(preview, revision=preview.revision + len(decisions))
        self.previews[import_id] = updated
        for decision in decisions:
            self._record_audit("import_review_decision", f"{import_id}:{decision.candidate_id}", "decision", None, decision)
        return updated

    @staticmethod
    def _fingerprint(command: object) -> str:
        return sha256(repr(command).encode("utf-8")).hexdigest()

    def commit_import(self, command: CommitImport) -> CommitReport:
        fingerprint = self._fingerprint(command)
        previous = self.request_inputs.get(command.request_id)
        if previous:
            if previous[0] != fingerprint:
                raise ApplicationError(ErrorCode.REQUEST_ID_REUSED, "request_id wurde mit anderer Eingabe wiederverwendet")
            return replace(previous[1], replayed=True)
        preview = self.get_import_preview(command.import_id)
        if command.preview_revision != preview.revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau ist veraltet")
        event_ids = tuple(item.candidate_id for item in preview.items)
        report = CommitReport(command.import_id, event_ids, self.data_revision + 1, False)
        self.committed[command.import_id] = report
        job = next(job for job in self.jobs.values() if job.import_id == command.import_id)
        self.jobs[job.job_id] = replace(job, state="completed", progress=100, revision=job.revision + 1,
                                        completed_documents=job.document_count)
        self.request_inputs[command.request_id] = (fingerprint, report)
        self.data_revision += 1
        self.change_feed.append(ChangeFeedItem(self.data_revision, "import", command.import_id))
        self.change_feed.extend(ChangeFeedItem(self.data_revision, "transaction", event_id) for event_id in event_ids)
        return report

    def preview_rollback(self, selection: RollbackSelection) -> RollbackPreview:
        import_ids = tuple(sorted(self.committed)) if selection.all_imports else selection.import_ids
        previously_retained = {item: set(report.retained_event_ids) for report in self.rolled_back.values() for item in report.removed_import_ids}
        missing = [item for item in import_ids if item not in self.committed and not previously_retained.get(item)]
        if missing:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"Import nicht mehr rücknehmbar: {missing[0]}")
        event_ids = tuple(sorted({event for item in import_ids for event in (
            self.committed[item].event_ids if item in self.committed else tuple(previously_retained[item])
        )}))
        plan = RollbackPreview(f"demo-rollback-{self.data_revision}", self.data_revision, import_ids, event_ids, ())
        self.rollback_plans[plan.plan_id] = import_ids
        return plan

    def execute_rollback(self, command: ExecuteRollback) -> RollbackReport:
        fingerprint = self._fingerprint(command)
        previous = self.request_inputs.get(command.request_id)
        if previous:
            if previous[0] != fingerprint:
                raise ApplicationError(ErrorCode.REQUEST_ID_REUSED, "request_id wurde mit anderer Eingabe wiederverwendet")
            return replace(previous[1], replayed=True)
        if command.expected_revision != self.data_revision or command.plan_id not in self.rollback_plans:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Rücknahmeplan ist veraltet")
        # Der Fake prüft nur die API-Wirkung; keine echte Beitrags-/Buchungsrücknahme.
        plan_import_ids = self.rollback_plans[command.plan_id]
        previously_retained = {item: set(report.retained_event_ids) for report in self.rolled_back.values() for item in report.removed_import_ids}
        if any(item not in self.committed and not previously_retained.get(item) for item in plan_import_ids):
            raise ApplicationError(ErrorCode.STALE_REVISION, "Import wurde bereits vollständig zurückgenommen")
        selected_events = {event for item in plan_import_ids for event in (
            self.committed[item].event_ids if item in self.committed else tuple(previously_retained[item])
        )}
        other_sources = {event for import_id, source in self.committed.items() if import_id not in plan_import_ids for event in source.event_ids}
        retained = tuple(sorted(selected_events & other_sources))
        removed_events = tuple(sorted(selected_events - other_sources))
        deltas = set(plan_import_ids)
        report = RollbackReport(plan_import_ids, retained, self.data_revision + 1, False, removed_events)
        for import_id in plan_import_ids:
            self.committed.pop(import_id, None)
        for event_id in removed_events:
            self.transactions.pop(event_id, None)
            self.details.pop(event_id, None)
            self.cash_flow_classifications.pop(event_id, None)
        self._remove_tax_sources(deltas)
        self.rolled_back[command.plan_id] = report
        self.request_inputs[command.request_id] = (fingerprint, report)
        self.data_revision += 1
        self.change_feed.extend(ChangeFeedItem(self.data_revision, "import", import_id) for import_id in plan_import_ids)
        self.change_feed.extend(ChangeFeedItem(self.data_revision, "transaction", event_id) for event_id in removed_events)
        return report

    def search_transactions(self, query: Search) -> TransactionPage:
        rows = list(self.transactions.values())
        if query.text:
            needle = query.text.casefold()
            rows = [row for row in rows if needle in (row.description + " " + row.kind + " " + row.event_id + " " + (row.counterparty or "") + " " + (row.purpose or "")).casefold()]
        if query.counterparty:
            needle = query.counterparty.casefold()
            rows = [row for row in rows if row.counterparty and needle in row.counterparty.casefold()]
        if query.purpose:
            needle = query.purpose.casefold()
            rows = [row for row in rows if row.purpose and needle in row.purpose.casefold()]
        if query.category_id:
            rows = [row for row in rows if self.event_category_assignments.get(row.event_id, (None, None, None, None))[0] == query.category_id]
        if query.account_ids:
            rows = [row for row in rows if set(query.account_ids).intersection(row.account_ids)]
        if query.instrument_ids:
            rows = [row for row in rows if set(query.instrument_ids).intersection(row.instrument_ids)]
        if query.kinds:
            rows = [row for row in rows if row.kind in query.kinds]
        if query.completeness:
            rows = [row for row in rows if row.completeness == query.completeness]
        if query.date_from:
            rows = [row for row in rows if row.booking_date >= query.date_from]
        if query.date_to:
            rows = [row for row in rows if row.booking_date <= query.date_to]
        if query.currency:
            rows = [row for row in rows if row.currency == query.currency]
        if query.minimum:
            rows = [row for row in rows if row.amount and compare_decimal_text(row.amount.text, query.minimum.text) >= 0]
        if query.maximum:
            rows = [row for row in rows if row.amount and compare_decimal_text(row.amount.text, query.maximum.text) <= 0]
        if not query.include_inactive_accounts:
            rows = [row for row in rows if row.active]
        ordered = sorted(rows, key=lambda row: (row.booking_date, row.event_id), reverse=True)
        offset, next_cursor = self._page(query.cursor, query.limit, len(ordered))
        classified = tuple(replace(row,
                                   category_id=self.event_category_assignments[row.event_id][0] if row.event_id in self.event_category_assignments else None,
                                   category_name=self.cash_flow_categories[self.event_category_assignments[row.event_id][0]].name if row.event_id in self.event_category_assignments and self.event_category_assignments[row.event_id][0] in self.cash_flow_categories else None,
                                   category_source=self.event_category_assignments[row.event_id][1] if row.event_id in self.event_category_assignments else None,
                                   category_rule_id=self.event_category_assignments[row.event_id][2] if row.event_id in self.event_category_assignments else None,
                                   cash_flow_classification=(self.cash_flow_classifications[row.event_id].classification if row.event_id in self.cash_flow_classifications else "unknown"),
                                   cash_flow_source=(self.cash_flow_classifications[row.event_id].source_kind if row.event_id in self.cash_flow_classifications else None),
                                   transfer_pair_event_id=(self.cash_flow_classifications[row.event_id].linked_event_id if row.event_id in self.cash_flow_classifications else None))
                           for row in ordered[offset:offset + query.limit])
        return TransactionPage(classified, next_cursor, self.data_revision, len(ordered))

    def list_possible_duplicate_transactions(self, cursor: str | None = None, limit: int = 100) -> PossibleDuplicatePage:
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        self._page(cursor, limit, 0)
        # Die synthetischen Demoereignisse haben unterschiedliche Daten, Arten oder Beträge.
        return PossibleDuplicatePage((), None, self.data_revision, 0)

    def get_transaction(self, event_id: str) -> TransactionDetail:
        assignment = self.event_category_assignments.get(event_id)
        category = self.cash_flow_categories.get(assignment[0]) if assignment else None
        if event_id in self.details:
            detail = self.details[event_id]
            if assignment:
                detail = replace(detail, summary=replace(detail.summary, category_id=assignment[0], category_name=category.name if category else None,
                                                        category_source=assignment[1], category_rule_id=assignment[2]))
            classification = self.cash_flow_classifications.get(event_id)
            if classification:
                summary = replace(detail.summary, cash_flow_classification=classification.classification,
                                  cash_flow_source=classification.source_kind, transfer_pair_event_id=classification.linked_event_id)
                return replace(detail, summary=summary)
            return detail
        summary = self.transactions.get(event_id)
        if summary is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Vorgang nicht gefunden")
        classification = self.cash_flow_classifications.get(event_id)
        if assignment:
            summary = replace(summary, category_id=assignment[0], category_name=category.name if category else None,
                              category_source=assignment[1], category_rule_id=assignment[2])
        if classification:
            summary = replace(summary, cash_flow_classification=classification.classification,
                              cash_flow_source=classification.source_kind, transfer_pair_event_id=classification.linked_event_id)
        return TransactionDetail(summary, (), (), (), self.data_revision)

    def suggest_recurring(self, as_of: date, minimum_occurrences: int = 3) -> tuple[RecurringSuggestion, ...]:
        occurrences = []
        for event_id, detail in self.details.items():
            money_positions = [position for position in detail.positions if position[3] and position[2]]
            if len(money_positions) != 1:
                continue
            account_id, _unit, amount, currency, effective_date = money_positions[0]
            occurrences.append(CashOccurrence(account_id, self.accounts[account_id].name, currency, amount.text,
                                              detail.summary.description, event_id, effective_date))
        return detect_recurring(occurrences, as_of, minimum_occurrences, self.data_revision)

    def export_transactions(self, query: Search, format: str = "json") -> ExportPage:
        page = self.search_transactions(query)
        rows = []
        for item in page.items:
            detail = self.get_transaction(item.event_id)
            legs = detail.positions or (None,)
            for leg in legs:
                account_id, unit, amount, currency, _effective_date = leg if leg else (None, None, None, None, None)
                instrument = self.instruments.get(unit) if unit and unit != currency else None
                rows.append({
                    "event_id": item.event_id, "booking_date": item.booking_date.isoformat(), "kind": item.kind,
                    "description": item.description, "completeness": item.completeness,
                    "cash_flow_classification": item.cash_flow_classification,
                    "transfer_pair_event_id": item.transfer_pair_event_id,
                    "account_id": account_id, "account": self.accounts[account_id].name if account_id in self.accounts else None,
                    "currency": currency, "amount": amount.text if amount else None,
                    "instrument_id": unit if instrument else None, "instrument": instrument.name if instrument else None,
                    "quantity": amount.text if instrument and amount else None,
                })
        return ExportPage(format, render_export_page(rows, format, TRANSACTION_FIELDS), page.next_cursor, page.data_revision, len(rows))

    def classify_cash_flow(self, value: CashFlowClassificationInput) -> CashFlowClassification:
        if value.expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Einordnung neu laden")
        if value.event_id not in self.transactions:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Vorgang nicht gefunden")
        current = self.transactions[value.event_id]
        if current.currency is None or current.amount is None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Vorgang enthält keine Geldbewegung")
        if value.linked_event_id:
            other = self.transactions.get(value.linked_event_id)
            current = self.transactions[value.event_id]
            if other is None or not current.currency or current.currency != other.currency or current.amount is None or other.amount is None:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Übertrag benötigt zwei Geldvorgänge derselben Währung")
            if set(current.account_ids).intersection(other.account_ids) or current.amount.text == "0" or other.amount.text == "0" or compare_decimal_text(current.amount.text, "0") == compare_decimal_text(other.amount.text, "0") or sum_decimal_text((current.amount.text, other.amount.text)) != "0":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Übertrag benötigt gleich hohe entgegengesetzte Geldbewegungen")
        elif value.classification == "internal_transfer":
            detail = self.details.get(value.event_id)
            legs = [(unit, amount) for _account, unit, amount, currency, _date in detail.positions if currency and amount] if detail else []
            if len(legs) < 2 or len({currency for currency, _amount in legs}) != 1 or sum_decimal_text([amount.text for _currency, amount in legs]) != "0":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Interner Übertrag benötigt ausgeglichene Geldpositionen")
        elif value.classification in {"external_inflow", "income"} and compare_decimal_text(current.amount.text, "0") <= 0:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Einordnung passt nicht zum Vorzeichen")
        elif value.classification in {"external_outflow", "expense"} and compare_decimal_text(current.amount.text, "0") >= 0:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Einordnung passt nicht zum Vorzeichen")
        if value.linked_event_id:
            existing_pair = self.cash_flow_classifications.get(value.linked_event_id)
            if existing_pair and existing_pair.linked_event_id not in (None, value.event_id):
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Der zweite Vorgang ist bereits mit einem anderen Übertrag verknüpft")
        previous = self.cash_flow_classifications.get(value.event_id)
        previous_pair = self.cash_flow_classifications.get(previous.linked_event_id) if previous and previous.linked_event_id else None
        next_pair = self.cash_flow_classifications.get(value.linked_event_id) if value.linked_event_id else None
        self.data_revision += 1
        saved = CashFlowClassification(value.event_id, value.classification, "manual", value.linked_event_id, self.data_revision)
        self.cash_flow_classifications[value.event_id] = saved
        self._record_audit("cash_flow_classification", value.event_id, "update" if previous else "decision", previous, saved)
        if previous and previous.linked_event_id and previous.linked_event_id != value.linked_event_id:
            self.cash_flow_classifications.pop(previous.linked_event_id, None)
            self._record_audit("cash_flow_classification", previous.linked_event_id, "update", previous_pair, None)
        if value.linked_event_id:
            pair = CashFlowClassification(value.linked_event_id, value.classification, "manual", value.event_id, self.data_revision)
            self.cash_flow_classifications[value.linked_event_id] = pair
            self._record_audit("cash_flow_classification", value.linked_event_id, "update" if next_pair else "decision", next_pair, pair)
        return saved

    def clear_cash_flow_classification(self, value: ClearCashFlowClassificationInput) -> int:
        if value.expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Einordnung neu laden")
        if value.event_id not in self.transactions:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Vorgang nicht gefunden")
        previous = self.cash_flow_classifications.get(value.event_id)
        if previous is None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Für den Vorgang gibt es keine manuelle Einordnung")
        affected = {value.event_id}
        if previous.linked_event_id:
            pair = self.cash_flow_classifications.get(previous.linked_event_id)
            if pair is None or pair.linked_event_id != value.event_id:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Die manuelle Übertragsverknüpfung ist nicht symmetrisch")
            affected.add(previous.linked_event_id)
        self.data_revision += 1
        for event_id in sorted(affected):
            prior = self.cash_flow_classifications.pop(event_id, None)
            if prior is not None:
                self._record_audit("cash_flow_classification", event_id, "delete", prior, None)
        return self.data_revision

    def get_transfer_confirmation_summary(self) -> TransferConfirmationSummary:
        pairs = {(event_id, item.linked_event_id) for event_id, item in self.cash_flow_classifications.items()
                 if item.source_kind == "manual" and item.classification == "internal_transfer"
                 and item.linked_event_id and event_id < item.linked_event_id}
        return TransferConfirmationSummary(len(pairs), self.data_revision)

    def clear_all_transfer_confirmations(self, expected_data_revision: int) -> int:
        if expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Übertragsbestätigungen neu laden")
        pairs = sorted((event_id, item.linked_event_id) for event_id, item in self.cash_flow_classifications.items()
                       if item.source_kind == "manual" and item.classification == "internal_transfer"
                       and item.linked_event_id and event_id < item.linked_event_id)
        affected = tuple(sorted({event_id for pair in pairs for event_id in pair}))
        before = {}
        for event_id in affected:
            item = self.cash_flow_classifications.get(event_id)
            if item is None or item.classification != "internal_transfer" or item.source_kind != "manual":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Übertragsbestätigung ist unvollständig; keine Bestätigung wurde aufgehoben")
            before[event_id] = item
        for left, right in pairs:
            if before[left].linked_event_id != right or before[right].linked_event_id != left:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Übertragspaar ist nicht symmetrisch; keine Bestätigung wurde aufgehoben")
        if not pairs:
            return 0
        self.data_revision += 1
        for event_id in affected:
            self.cash_flow_classifications.pop(event_id, None)
            self._record_audit("cash_flow_classification", event_id, "delete", before[event_id], None)
        return len(pairs)

    def find_previous_imports(self, document_ids: tuple[str, ...]) -> tuple[PreviousImport, ...]:
        return ()

    def new_parser_version_available(self, document_id: str) -> bool | None:
        return None

    def record_import_rejection(self, original_name: str, source_path: str | None, reason: str,
                                parser_version: str | None = None, sha256: str | None = None) -> ImportRejection:
        entry = ImportRejection(uuid4().hex, original_name, source_path, reason, parser_version,
                                datetime.now(timezone.utc).isoformat())
        self.import_rejections.append(entry)
        return entry

    def list_import_rejections(self, limit: int = 500) -> tuple[ImportRejection, ...]:
        return tuple(sorted(self.import_rejections, key=lambda value: (value.rejected_at, value.rejection_id), reverse=True)[:limit])

    def overwrite_previous_imports(self, document_ids: tuple[str, ...], expected_data_revision: int) -> OverwriteReport:
        if expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden inzwischen geändert; bitte den Upload erneut prüfen")
        return OverwriteReport((), (), (), tuple(document_ids))

    def list_document_assignments(self, status: str = "open", limit: int = 200,
                                  assigned_by: str | None = None) -> DocumentAssignmentPage:
        if status not in {"open", "assigned", "dismissed"} or not 1 <= limit <= 1000:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ungültiger Status oder ungültige Grenze für offene Belege")
        items = tuple(value for value in self.document_assignments.values() if value.status == status
                      and (assigned_by is None or value.assigned_by == assigned_by))
        return DocumentAssignmentPage(items[:limit], self.data_revision, len(items) > limit)

    def assign_document(self, command: AssignDocument) -> DocumentAssignment:
        current = self.document_assignments.get(command.assignment_id)
        if current is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Offener Beleg nicht gefunden")
        if current.revision != command.expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Der Beleg wurde zwischenzeitlich geändert; bitte neu laden")
        if current.status != "open":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur offene Belege können zugeordnet werden")
        if command.event_id not in self.transactions:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Zielbuchung nicht gefunden")
        self.data_revision += 1
        updated = replace(current, status="assigned", assigned_event_id=command.event_id, revision=current.revision + 1, suggestions=(),
                          assigned_by="manual")
        self.document_assignments[command.assignment_id] = updated
        return updated

    def dismiss_document_assignment(self, command: DismissDocumentAssignment) -> DocumentAssignment:
        current = self.document_assignments.get(command.assignment_id)
        if current is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Offener Beleg nicht gefunden")
        if current.revision != command.expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Der Beleg wurde zwischenzeitlich geändert; bitte neu laden")
        if current.status != "open":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur offene Belege können verworfen werden")
        self.data_revision += 1
        updated = replace(current, status="dismissed", revision=current.revision + 1, suggestions=())
        self.document_assignments[command.assignment_id] = updated
        return updated

    def start_reparse(self):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nachträgliches Einlesen ist im Testdienst nicht verfügbar")

    def list_reprocessing_documents(self, **_filters):
        return ReprocessingDocumentPage((), 0)

    def reprocessing_document_options(self):
        return ReprocessingDocumentOptions()

    def start_reprocessing_import(self, document_ids):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Wiederverarbeitung ist im Testdienst nicht verfügbar")

    def rebuild_derived_balances(self, expected_data_revision):
        if expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten haben sich geändert; bitte neu laden")
        return DerivedBalancesRebuildReport(self.data_revision, 0, 0, 0, 0, 0)

    def get_latest_reparse(self):
        return None

    def list_loss_offsets(self, tax_year: int):
        return ()

    def list_loss_pot_activity(self, tax_year: int):
        return ()

    def first_loss_pot_reference_year(self, through_year: int):
        return through_year

    def list_annual_tax_statements(self, tax_year: int, tax_subject_id: str | None = None):
        return ()

    def list_cost_reports(self, depot_account_id: str | None = None, instrument_id: str | None = None):
        return ()

    def get_tax_year_overview(self, tax_year: int, tax_subject_id: str | None = None, limit: int = 500):
        from portman_v10.application.contracts import TaxYearOverview

        if not 1900 <= tax_year <= 2100 or not 1 <= limit <= 2000:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ungültiges Steuerjahr oder ungültige Grenze")
        return TaxYearOverview(tax_year, tax_subject_id, (), (), (), False, self.data_revision)

    def get_tax_by_instrument(self, tax_year: int, tax_subject_id: str | None = None):
        from portman_v10.application.contracts import TaxByInstrument

        if not 1900 <= tax_year <= 2100:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ungültiges Steuerjahr")
        return TaxByInstrument(tax_year, tax_subject_id, (), self.data_revision)

    def get_tax_analysis(self, tax_year, tax_subject_id=None):
        """Reiter Steuern: Kennzahlen, Freistellungsaufträge, Monate, Arten, Steuern je Wertpapier und Prüfhinweise."""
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
        return tax_analysis(overview, summaries, self.get_tax_by_instrument(tax_year, tax_subject_id))
    def list_manual_trade_amounts(self):
        return tuple(sorted(getattr(self, "manual_trade_amounts", {}).values(), key=lambda item: item.event_id))

    def list_printed_trade_amounts(self):
        return tuple(sorted(getattr(self, "printed_trade_amounts", {}).values(), key=lambda item: item.event_id))

    def _manual_trade_write(self, event_id, state, operation):
        from portman_v10.application.contracts import ManualTradeAmount

        store = self.__dict__.setdefault("manual_trade_amounts", {})
        current = store.get(event_id)
        before = ({"amount": current.amount.text, "currency": current.currency, "note": current.note,
                   "purpose": current.purpose} if current else None)
        self.data_revision += 1
        if state is None:
            store.pop(event_id, None)
        else:
            store[event_id] = ManualTradeAmount(event_id, ExactValue(state["amount"]), state["currency"], state["note"],
                                                (current.revision + 1) if current else 1, self.data_revision,
                                                datetime.now(timezone.utc).isoformat(), state.get("purpose"))
        self._record_audit("manual_trade_amount", event_id, operation, before, state)

    def save_manual_trade_amount(self, value):
        if value.expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; bitte neu laden")
        if not value.amount.text or value.amount.text.startswith("-") or value.amount.text in ("0", "0.0"):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Betrag muss größer als 0 sein (ohne Vorzeichen)")
        if value.purpose not in (None, "", "fee"):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Unbekannte Art des Nachtrags")
        current = getattr(self, "manual_trade_amounts", {}).get(value.event_id)
        self._manual_trade_write(value.event_id, {"amount": value.amount.text, "currency": value.currency.upper(),
                                                  "note": (value.note or "").strip() or None,
                                                  "purpose": value.purpose or None},
                                 "create" if current is None else "update")
        return self.manual_trade_amounts[value.event_id]

    def delete_manual_trade_amount(self, event_id, expected_data_revision):
        if expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; bitte neu laden")
        if event_id not in getattr(self, "manual_trade_amounts", {}):
            raise ApplicationError(ErrorCode.NOT_FOUND, "Kein nachgetragener Betrag für diesen Vorgang")
        self._manual_trade_write(event_id, None, "delete")
        return self.data_revision

    def undo_manual_trade_amount(self, event_id, expected_data_revision):
        if expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; bitte neu laden")
        last = next((item for item in reversed(self.audit_changes)
                     if item.entity_type == "manual_trade_amount" and item.entity_id == event_id), None)
        if last is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Keine Änderung zum Rückgängigmachen")
        previous = json.loads(last.before_json) if last.before_json else None
        current = getattr(self, "manual_trade_amounts", {}).get(event_id)
        self._manual_trade_write(event_id, previous,
                                 "delete" if previous is None else ("create" if current is None else "update"))
        return self.manual_trade_amounts.get(event_id)

    def get_trade_analysis(self, year, account_ids=()):
        """Reiter Trades: Käufe und Verkäufe eines Jahres mit Summen, Monaten, Wertpapieren und Ergebnis laut FIFO."""
        from portman_v10.application.trade_analysis import build_trade_analysis

        return build_trade_analysis(self, year, tuple(account_ids))

    def refresh_document_assignments(self) -> dict:
        return {"zugeordnet": 0, "offen": sum(1 for value in self.document_assignments.values() if value.status == "open")}

    def release_document_assignments(self, command: ReleaseDocumentAssignments) -> DocumentAssignmentRelease:
        if command.expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Die Daten haben sich geändert; bitte neu laden")
        if command.all_assigned:
            selected = tuple(key for key, value in self.document_assignments.items() if value.status == "assigned"
                             and (command.assigned_by is None or value.assigned_by == command.assigned_by))
        else:
            selected = command.assignment_ids
            for assignment_id in selected:
                current = self.document_assignments.get(assignment_id)
                if current is None:
                    raise ApplicationError(ErrorCode.NOT_FOUND, "Beleg nicht gefunden")
                if current.status != "assigned":
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur zugeordnete Belege können aufgelöst werden")
        for assignment_id in selected:
            current = self.document_assignments[assignment_id]
            self.document_assignments[assignment_id] = replace(current, status="open", assigned_event_id=None,
                                                               revision=current.revision + 1, assigned_by=None)
        if selected:
            self.data_revision += 1
        return DocumentAssignmentRelease(tuple(selected), (), self.data_revision)

    def plan_ambiguous_transfers(self, max_day_difference=3, limit=10_000):
        """Eindeutig auflösbare Paare aus mehrdeutigen Übertragsvorschlägen; verknüpft nichts."""
        from portman_v10.application.transfer_matching import ambiguous_transfer_plan

        return ambiguous_transfer_plan(self.list_transfer_suggestions(max_day_difference, limit))

    def list_transfer_suggestions(self, max_day_difference: int = 3, limit: int = 100) -> TransferSuggestionPage:
        if not 0 <= max_day_difference <= 31 or not 1 <= limit <= 10_000:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ungültige Grenzen für Übertragsvorschläge")
        def open_leg(item):
            current = self.cash_flow_classifications.get(item.event_id)
            blocked = current is not None and (current.linked_event_id is not None or current.classification != "unknown")
            return (not blocked and len(item.account_ids) == 1 and item.amount is not None and item.currency
                    and item.quantity is None and item.amount.text != "0")
        legs = sorted((item for item in self.transactions.values() if open_leg(item)), key=lambda item: (item.booking_date, item.event_id))
        pairs = []
        for outflow in legs:
            if not outflow.amount.text.startswith("-"):
                continue
            for inflow in legs:
                if (inflow.currency == outflow.currency and inflow.account_ids != outflow.account_ids
                        and inflow.amount.text == outflow.amount.text[1:]
                        and abs((inflow.booking_date - outflow.booking_date).days) <= max_day_difference):
                    pairs.append((outflow, inflow))
        pairs.sort(key=lambda pair: (-pair[0].booking_date.toordinal(), pair[0].event_id, pair[1].booking_date, pair[1].event_id))
        counts: dict[str, int] = {}
        for outflow, inflow in pairs:
            for event_id in (outflow.event_id, inflow.event_id):
                counts[event_id] = counts.get(event_id, 0) + 1
        truncated = len(pairs) > limit
        pairs = pairs[:limit]
        def leg(item):
            return TransferSuggestionLeg(item.event_id, item.account_ids[0], item.booking_date, item.amount, item.currency,
                                         item.counterparty or item.purpose or item.kind, f"fake:{item.event_id}")
        return TransferSuggestionPage(tuple(TransferSuggestion(leg(outflow), leg(inflow), abs((inflow.booking_date - outflow.booking_date).days),
                                                               counts[outflow.event_id] > 1 or counts[inflow.event_id] > 1)
                                            for outflow, inflow in pairs), self.data_revision, truncated)

    def list_cash_flow_categories(self, cursor: str | None = None, limit: int = 100) -> CashFlowCategoryPage:
        rows = sorted(self.cash_flow_categories.values(), key=lambda item: (item.name.casefold(), item.category_id))
        offset, next_cursor = self._page(cursor, limit, len(rows))
        return CashFlowCategoryPage(tuple(rows[offset:offset + limit]), next_cursor, self.data_revision)

    def list_cash_flow_category_rules(self, cursor: str | None = None, limit: int = 100) -> CashFlowCategoryRulePage:
        rows = sorted(self.cash_flow_category_rules.values(), key=lambda item: (" ".join(item.counterparty.casefold().split()), item.rule_id))
        offset, next_cursor = self._page(cursor, limit, len(rows))
        return CashFlowCategoryRulePage(tuple(rows[offset:offset + limit]), next_cursor, self.data_revision)

    def save_cash_flow_category(self, value: CashFlowCategoryInput) -> CashFlowCategory:
        category_id = value.category_id or uuid4().hex
        current = self.cash_flow_categories.get(category_id)
        if (current is None and value.expected_revision is not None) or (current and current.revision != value.expected_revision):
            raise ApplicationError(ErrorCode.STALE_REVISION, "Kategorie wurde geändert oder entfernt")
        if any(item.category_id != category_id and item.name.casefold() == value.name.strip().casefold()
               for item in self.cash_flow_categories.values()):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Der Kategoriename ist bereits vergeben")
        self.data_revision += 1
        saved = CashFlowCategory(category_id, value.name.strip(), 1 if current is None else current.revision + 1)
        self.cash_flow_categories[category_id] = saved
        self._record_audit("cash_flow_category", category_id, "update" if current else "create", current, saved)
        return saved

    def save_cash_flow_category_rule(self, value: CashFlowCategoryRuleInput) -> CashFlowCategoryRule:
        if value.category_id not in self.cash_flow_categories:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Kategorie nicht gefunden")
        rule_id = value.rule_id or uuid4().hex
        current = self.cash_flow_category_rules.get(rule_id)
        if (current is None and value.expected_revision is not None) or (current and current.revision != value.expected_revision):
            raise ApplicationError(ErrorCode.STALE_REVISION, "Kategorienregel wurde geändert oder entfernt")
        pattern = " ".join((value.search_pattern or "").split()) or None
        counterparty = " ".join((value.counterparty or "").split())
        key = pattern.casefold() if pattern else " ".join(counterparty.casefold().split())
        if not pattern and not counterparty:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Gegenpartei oder Suchmuster angeben")
        if any(item.rule_id != rule_id and (item.search_pattern.casefold() if item.search_pattern else " ".join(item.counterparty.casefold().split())) == key
               for item in self.cash_flow_category_rules.values()):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Für diese Gegenpartei besteht bereits eine Regel")
        self.data_revision += 1
        saved = CashFlowCategoryRule(rule_id, counterparty or pattern, value.category_id, value.enabled,
                                     1 if current is None else current.revision + 1, pattern)
        self.cash_flow_category_rules[rule_id] = saved
        for event_id, summary in self.transactions.items():
            searchable = " ".join((summary.description or "", summary.counterparty or "", summary.purpose or "")).casefold()
            matches = key in searchable if pattern else " ".join((summary.counterparty or "").casefold().split()) == key
            if not matches:
                continue
            if summary.currency is None:
                continue
            if value.enabled:
                prior = self.event_category_assignments.get(event_id)
                if prior and prior[1] == "manual":
                    continue
                self.event_category_assignments[event_id] = (value.category_id, "rule", rule_id, None)
            elif self.event_category_assignments.get(event_id, (None, None, None, None))[2] == rule_id:
                self.event_category_assignments.pop(event_id, None)
        self._record_audit("cash_flow_category_rule", rule_id, "update" if current else "create", current, saved)
        return saved

    def assign_cash_flow_category(self, value: AssignCashFlowCategory) -> int:
        if value.expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Kategorie neu laden")
        row = self.transactions.get(value.event_id)
        if row is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Vorgang nicht gefunden")
        if value.category_id is not None and (row.amount is None or row.currency is None):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kategorien können nur Geldbuchungen zugeordnet werden")
        if value.category_id is not None and value.category_id not in self.cash_flow_categories:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Kategorie nicht gefunden")
        previous = self.event_category_assignments.get(value.event_id)
        self.data_revision += 1
        if value.category_id is None:
            self.event_category_assignments.pop(value.event_id, None)
        else:
            self.event_category_assignments[value.event_id] = (value.category_id, "manual", None, None)
        self._record_audit("event_category", value.event_id, "update" if previous else "create", previous,
                           {"category_id": value.category_id})
        return self.data_revision

    def get_document(self, document_id: str) -> DocumentContent:
        if document_id not in self.documents:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Dokument nicht gefunden")
        return self.documents[document_id]

    def upload_document(self, upload: DocumentUpload) -> DocumentUploadResult:
        digest = sha256(upload.content).hexdigest()
        existing = next((content.metadata for content in self.documents.values() if content.metadata.sha256 == digest), None)
        if existing is not None:
            return DocumentUploadResult(existing, True)
        document = Document(uuid4().hex, upload.original_name, "application/pdf", len(upload.content), digest)
        self.documents[document.document_id] = DocumentContent(document, upload.content)
        return DocumentUploadResult(document, False)

    def get_document_metadata(self, document_id: str) -> Document:
        if document_id not in self.documents:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Dokument nicht gefunden")
        return self.documents[document_id].metadata

    def get_overview(self, as_of: date, account_ids: tuple[str, ...] = (), *, include_zero: bool = True) -> Overview:
        lines = (
            BalanceLine("demo-giro", ExactValue("1000"), "EUR", None, "complete"),
            BalanceLine("demo-savings", ExactValue("250"), "EUR", None, "complete"),
            BalanceLine("demo-depot", ExactValue("7"), None, "demo-fund", "complete"),
            BalanceLine("demo-old-depot", None, None, "demo-fund", "unknown"),
        )
        if account_ids:
            lines = tuple(line for line in lines if line.account_id in account_ids)
        zero_lines = tuple(line for line in lines if line.value is not None and line.value.decimal == 0)
        if not include_zero:
            lines = tuple(line for line in lines if line not in zero_lines)
        return Overview(as_of, self.data_revision, lines, 0 if include_zero else len(zero_lines))

    def list_unknown_quantity_purchases(self, depot_account_id: str | None = None):
        from portman_v10.application.contracts import UnknownQuantityPurchases
        return UnknownQuantityPurchases(self.data_revision, ())

    def resolve_unknown_quantities(self, command):
        from portman_v10.application.contracts import ApplicationError, ErrorCode
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kauf ist nicht mehr offen")

    def get_depot_holdings(self, as_of: date, account_ids: tuple[str, ...] = (), *, include_history: bool = True,
                           include_closed: bool = True, include_combined: bool = False, include_costs: bool = True,
                           include_evidence: bool = True):
        from portman_v10.application.contracts import DepotHolding, DepotHoldings
        from portman_v10.domain.rational import RationalAmount
        holdings = (DepotHolding("demo-depot", "demo-fund", as_of, None, None,
                                 RationalAmount.from_decimal("7"), "bookings_only"),)
        if account_ids:
            holdings = tuple(item for item in holdings if item.account_id in account_ids)
        if not include_closed:
            holdings = tuple(item for item in holdings
                             if item.current_quantity is None or item.current_quantity != RationalAmount(0))
        from portman_v10.application.depot_totals import with_position_values
        return with_position_values(DepotHoldings(as_of, self.data_revision, holdings, **holdings_totals(holdings)),
                                    include_combined)

    def get_profile_value_history(self, as_of, date_from=None, kind="cash", progress=None):
        from portman_v10.application.institution_totals import profile_history_dates, profile_value_point
        points = []
        for day in profile_history_dates(date_from or as_of, as_of, date_from):
            totals = self.get_wealth_by_institution(day)
            points.append(profile_value_point(day, totals.cash if kind == "cash" else totals.wealth))
        return tuple(points)

    def get_wealth_by_institution(self, as_of):
        """Seite Banken (10. Dezember 2026: Rechnung im Kern): aktive Konten je Bank, Geldkonten aus der Übersicht,
        Depots mit Kurswert inkl. berechneter Werte (Nutzerentscheidung 8. Dezember 2026), Summen je Währung."""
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
        holdings = self.get_depot_holdings(as_of, (), include_history=False, include_closed=False)
        by_depot: dict[str, list] = {}
        for item in holdings.items:
            by_depot.setdefault(item.account_id, []).append(item)
        market = {depot_id: market_value_totals_with_calculated(tuple(items)) for depot_id, items in by_depot.items()}
        result = wealth_by_institution(tuple(accounts), overview, {key: totals for key, (totals, _counts) in market.items()},
                                       {key: counts for key, (_totals, counts) in market.items()})
        return replace(result, data_revision=overview.data_revision)

    def get_instrument_result(self, instrument_id: str, as_of: date):
        from portman_v10.application.contracts import InstrumentResult
        return InstrumentResult(instrument_id, as_of, self.data_revision, ())

    def get_depot_activity(self, account_id: str, instrument_id: str, as_of: date, date_from: date | None = None):
        from portman_v10.application.contracts import DepotActivitySummary
        return DepotActivitySummary(account_id, instrument_id, as_of, date_from, self.data_revision, (), 0, "unknown")

    def list_balance_history(self, account_ids: tuple[str, ...] = (), instrument_id: str | None = None,
                             currency: str | None = None, date_from: date | None = None,
                             date_to: date | None = None, cursor: str | None = None,
                             limit: int = 100) -> BalanceHistoryPage:
        if instrument_id and currency:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "instrument_id und currency können nicht gemeinsam gesetzt werden")
        if date_from and date_to and date_from > date_to:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "date_from darf date_to nicht überschreiten")
        points = (
            BalanceHistoryPoint("demo-giro", date(2025, 1, 1), ExactValue("900"), None, "EUR", None, "complete"),
            BalanceHistoryPoint("demo-giro", date(2025, 3, 25), ExactValue("908"), None, "EUR", None, "complete"),
            BalanceHistoryPoint("demo-giro", date(2025, 11, 12), ExactValue("707"), None, "EUR", None, "complete"),
            BalanceHistoryPoint("demo-savings", date(2025, 4, 2), ExactValue("250"), None, "EUR", None, "complete"),
            BalanceHistoryPoint("demo-depot", date(2025, 11, 12), ExactValue("7"), None, None, "demo-fund", "complete"),
            BalanceHistoryPoint("demo-old-depot", date(2024, 8, 1), None, None, None, "demo-fund", "unknown"),
        )
        selected = tuple(item for item in points
                         if (not account_ids or item.account_id in account_ids)
                         and (not instrument_id or item.instrument_id == instrument_id)
                         and (not currency or item.currency == currency)
                         and (date_from is None or item.as_of >= date_from)
                         and (date_to is None or item.as_of <= date_to))
        selected = tuple(sorted(selected, key=lambda item: (item.as_of, item.account_id, item.currency or item.instrument_id or "")))
        offset, next_cursor = self._page(cursor, limit, len(selected))
        return BalanceHistoryPage(selected[offset:offset + limit], next_cursor, self.data_revision)

    def export_balances(self, as_of: date, format: str = "json", cursor: str | None = None, limit: int = 100) -> ExportPage:
        lines = self.get_overview(as_of).lines
        offset = export_cursor(cursor, self.data_revision)
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        selected = lines[offset:offset + limit]
        rows = [{
            "as_of": as_of.isoformat(), "account_id": line.account_id,
            "account": self.accounts[line.account_id].name if line.account_id in self.accounts else None,
            "asset_key": f"CURRENCY:{line.currency}" if line.currency else f"INSTRUMENT:{line.instrument_id}",
            "currency": line.currency, "instrument_id": line.instrument_id,
            "instrument": self.instruments[line.instrument_id].name if line.instrument_id in self.instruments else None,
            "value": line.value.text if line.value else None, "rational_value": None,
            "completeness": line.completeness,
        } for line in selected]
        next_cursor = f"{self.data_revision}:{offset + limit}" if offset + limit < len(lines) else None
        return ExportPage(format, render_export_page(rows, format, BALANCE_FIELDS), next_cursor, self.data_revision, len(rows))

    def save_exemption_order(self, value: ExemptionOrderInput) -> ExemptionOrder:
        if value.tax_subject_id not in self.tax_subjects:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden")
        key = (value.tax_subject_id, value.tax_year)
        current = self.orders.get(key)
        if current and value.expected_revision != current.revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Freistellungsauftrag ist veraltet")
        if not current and value.expected_revision is not None:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Neuer Auftrag darf keine erwartete Revision haben")
        before = current
        saved = ExemptionOrder(value.tax_subject_id, value.tax_year, value.valid_from, value.valid_to, value.amount, current.revision + 1 if current else 1)
        self.orders[key] = saved
        self.order_history.setdefault(key, []).append(saved)
        self.data_revision += 1
        self._record_audit("exemption_order", f"{value.tax_subject_id}:{value.tax_year}", "update" if before else "create", before, saved)
        return saved

    def get_latest_exemption_order(self, tax_subject_id: str, tax_year: int) -> ExemptionOrder | None:
        if tax_year < 1900:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Steuerjahr ungültig")
        if tax_subject_id not in self.tax_subjects:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden")
        return self.orders.get((tax_subject_id, tax_year))

    def get_planned_exemption_order(self, tax_subject_id: str, tax_year: int) -> tuple[ExemptionOrder | None, tuple[str, ...]]:
        from portman_v10.application.exemption_orders import planned_order
        return planned_order((order for key, history in self.order_history.items() if key[0] == tax_subject_id for order in history), tax_year)

    def save_tax_subject(self, value: TaxSubjectInput) -> TaxSubject:
        if any(account_id not in self.accounts for account_id in value.account_ids):
            raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein zugeordnetes Konto wurde nicht gefunden")
        subject_id = value.tax_subject_id or uuid4().hex
        current = self.tax_subjects.get(subject_id)
        if current is None and value.expected_revision is not None or current and current.revision != value.expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Steuerbezug wurde geändert; bitte neu laden")
        saved = TaxSubject(subject_id, value.bank_owner_context.strip(), value.owner_label.strip(),
                           tuple(sorted(value.account_ids)), current.revision + 1 if current else 1, value.no_church_tax)
        self.tax_subjects[subject_id] = saved
        self.data_revision += 1
        self._record_audit("tax_subject", subject_id, "update" if current else "create", current, saved)
        return saved

    def get_tax_institution_setting(self, institution: str) -> TaxInstitutionSetting:
        label = institution.strip()
        if not label:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geldinstitut fehlt")
        return self.tax_institution_settings.get(label.casefold(), TaxInstitutionSetting(label, True, 0))

    def save_tax_institution_setting(self, value: TaxInstitutionSettingInput) -> TaxInstitutionSetting:
        label = value.institution.strip()
        key = label.casefold()
        current = self.tax_institution_settings.get(key)
        revision = current.revision if current else 0
        if revision != value.expected_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Einstellung wurde geändert; bitte neu laden")
        saved = TaxInstitutionSetting(label, value.track_loss_pots, revision + 1)
        self.tax_institution_settings[key] = saved
        self.data_revision += 1
        self._record_audit("tax_institution_setting", key, "update" if current else "create", current, saved)
        return saved

    def list_loss_pot_openings(self, through_year: int) -> tuple[LossPotOpening, ...]:
        return tuple(opening for opening in self.loss_pot_openings.values() if opening.tax_year <= through_year)

    def save_loss_pot_opening(self, value: LossPotOpeningInput) -> LossPotOpening:
        key = (value.bank.casefold(), value.scope_id, value.pot, value.tax_year)
        current = self.loss_pot_openings.get(key)
        revision = current.revision if current else 0
        if revision != value.expected_revision or self.data_revision != value.expected_data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Anfangsstand oder Daten wurden geändert")
        saved = LossPotOpening(*key, value.day, value.amount, value.document_id, revision + 1)
        self.loss_pot_openings[key] = saved
        self.data_revision += 1
        self._record_audit("loss_pot_opening", "|".join(map(str, key)), "update" if current else "create", current, saved)
        return saved

    def get_tax_subject(self, tax_subject_id: str) -> TaxSubject:
        try:
            return self.tax_subjects[tax_subject_id]
        except KeyError as error:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden") from error

    def list_tax_subjects(self, cursor: str | None = None, limit: int = 100) -> TaxSubjectPage:
        rows = sorted(self.tax_subjects.values(), key=lambda item: (item.bank_owner_context, item.owner_label, item.tax_subject_id))
        offset, next_cursor = self._page(cursor, limit, len(rows))
        return TaxSubjectPage(tuple(rows[offset:offset + limit]), next_cursor, self.data_revision)

    def save_tax_consumption(self, value: TaxConsumptionInput) -> None:
        if value.tax_subject_id not in self.tax_subjects:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden")
        if value.tax_year < 1900:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Steuerjahr ungültig")
        if any(document_id not in self.documents for document_id in value.source_document_ids):
            raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein Steuerbeleg wurde nicht gefunden")
        if value.import_id and value.import_id not in {job.import_id for job in self.jobs.values()}:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Importquelle nicht gefunden")
        key = (value.tax_subject_id, value.tax_year)
        values = self.tax_consumptions.setdefault(key, [])
        signature = (value.source_event_key, value.meaning, value.amount, value.as_of, value.completeness,
                     value.source_document_ids, value.import_id)
        if not any((item.source_event_key, item.meaning, item.amount, item.as_of, item.completeness,
                    item.source_document_ids, item.import_id) == signature for item in values):
            before = tuple(item for item in values if item.source_event_key == value.source_event_key and item.meaning == value.meaning)
            values.append(value)
            self.data_revision += 1
            if value.import_id is None:
                identity = (value.tax_subject_id, value.tax_year, value.source_event_key, value.meaning,
                            value.amount.text if value.amount else None, value.as_of.isoformat() if value.as_of else None,
                            value.completeness)
                entity_id = sha256(json.dumps(identity, separators=(",", ":")).encode("utf-8")).hexdigest()
                after = tuple(item for item in values if item.source_event_key == value.source_event_key and item.meaning == value.meaning)
                self._record_audit("tax_consumption", entity_id, "update" if before else "create", before or None, after)

    def _order_on(self, tax_subject_id: str, day: date) -> ExemptionOrder | None:
        """Dieselbe Regel wie im SQLite-Speicher (application/exemption_orders)."""
        from portman_v10.application.exemption_orders import order_on
        return order_on((order for key, history in self.order_history.items() if key[0] == tax_subject_id for order in history), day)

    def get_tax_summary(self, tax_subject_id: str, tax_year: int, as_of: date | None = None) -> TaxSummary:
        key = (tax_subject_id, tax_year)
        as_of = as_of or date(tax_year, 12, 31)
        values = [value for value in self.tax_consumptions.get(key, ()) if value.as_of is None or value.as_of <= as_of]
        if values:
            grouped = {}
            for value in values:
                grouped.setdefault((value.source_event_key, value.meaning), value)
            facts = tuple(grouped.values())
            cumulative = [value for value in facts if value.meaning == "cumulative"]
            individuals = [value for value in facts if value.meaning == "individual"]
            latest = max((value.as_of for value in cumulative if value.as_of), default=None)
            bases = [value for value in cumulative if value.as_of == latest] if latest else cumulative
            unknown = any(value.amount is None or value.completeness == "unknown" for value in facts)
            conflict = len({value.amount.text for value in bases if value.amount}) > 1
            used = None
            if not unknown and not conflict:
                baseline = bases[0].amount.text if bases and bases[0].amount else "0"
                additions = [value.amount.text for value in individuals if latest is None or value.as_of is None or value.as_of > latest]
                used = ExactValue(sum_decimal_text((baseline, *additions)))
            order = self._order_on(tax_subject_id, as_of)
            negative_used = bool(used and used.text.startswith("-"))  # nur Rückgaben belegt: vorheriger Verbrauch fehlt
            available = ExactValue(sum_decimal_text((order.amount.text, "-" + used.text))) if order and used and not negative_used and compare_decimal_text(order.amount.text, used.text) >= 0 else None
            completeness = "incomplete" if conflict or unknown or negative_used or any(value.completeness == "incomplete" for value in facts) or order and used and available is None else "complete"
            consumptions = tuple(TaxConsumption(value.amount, value.meaning, value.as_of, value.source_document_ids, value.completeness) for value in facts)
            source_dates = [value.as_of for value in facts if value.as_of]
            return TaxSummary(tax_subject_id, tax_year, order, consumptions, used, available,
                              max(source_dates) if source_dates else None, completeness, self.data_revision)
        existing = self.tax_summaries.get(key)
        if existing:
            order = self._order_on(tax_subject_id, as_of) or existing.order
            return replace(existing, order=order, data_revision=self.data_revision)
        order = self._order_on(tax_subject_id, as_of)
        return TaxSummary(tax_subject_id, tax_year, order, (), None, None, None, "unknown", self.data_revision)

    def _remove_tax_sources(self, import_ids):
        selected = set(import_ids)
        for key, values in tuple(self.tax_consumptions.items()):
            remaining = [value for value in values if value.import_id not in selected]
            if remaining:
                self.tax_consumptions[key] = remaining
            else:
                self.tax_consumptions.pop(key)

    # --- V10-192/209 und Steuer zu Erträgen: synthetische In-Memory-Fassung ohne Bewertungslogik ---------------------
    def get_capital_overview(self, date_to: date, account_ids: tuple[str, ...] = (), currency: str = "EUR", progress=None):
        """Fake ohne Bewertung: keine Kapitalmonate, daher keine Übersicht."""
        from portman_v10.application.capital_overview import capital_overview
        return capital_overview(self.get_period_returns(date_to, account_ids, currency, progress))

    def get_portfolio_weighting(self, as_of, account_ids=(), currency="EUR", slots=8):
        """Gewichtung der offenen Positionen je Wertpapier, Anlageklasse, Depot und Kurswährung (Reiter Gewichtung)."""
        from portman_v10.application.portfolio_analysis import asset_types, portfolio_weighting

        holdings = self.get_depot_holdings(as_of, tuple(account_ids), include_history=False, include_closed=False,
                                           include_costs=False, include_evidence=False)
        return portfolio_weighting(holdings, asset_types(self.list_instruments), currency, slots, tuple(account_ids))

    def get_performance_map(self, as_of, account_ids=(), currency="EUR"):
        """Performance Map: Kurswert und Tagesveränderung je Wertpapier, gruppiert nach Anlageklasse."""
        from portman_v10.application.portfolio_analysis import asset_types, performance_map

        holdings = self.get_depot_holdings(as_of, tuple(account_ids), include_history=False, include_closed=False,
                                           include_costs=False, include_evidence=False)
        return performance_map(holdings, asset_types(self.list_instruments), currency)

    def get_dashboard_returns(self, as_of, account_ids=(), currency="EUR", progress=None, weighting=None, *, date_from=None):
        """Dashboard: Kapital, Wertzuwachs-Quote, kumulierte Rendite und Brücke seit dem ersten Kapitalmonat."""
        from portman_v10.application.portfolio_analysis import dashboard_returns

        returns = self.get_period_returns(as_of, tuple(account_ids), currency, progress, date_from=date_from)
        scope = tuple(sorted(account_ids))
        if (weighting is not None and weighting.as_of == as_of and weighting.currency == currency
                and weighting.data_revision == returns.data_revision and weighting.account_ids == scope):
            total = weighting.dimensions[0].total
        else:
            total = self.get_portfolio_weighting(as_of, account_ids, currency).dimensions[0].total
        return dashboard_returns(returns, total, lambda date_from: self.get_performance_bridge(
            date_from, as_of, returns.account_ids, currency).categories)

    def get_period_returns(self, date_to: date, account_ids: tuple[str, ...] = (), currency: str = "EUR", progress=None, *, date_from=None):
        """Fake ohne Bewertung: keine Monate; nur Vertragsform und Validierung."""
        from portman_v10.application.contracts import PortfolioReturns
        missing = [account_id for account_id in account_ids if account_id not in self.accounts]
        if missing:
            raise ApplicationError(ErrorCode.NOT_FOUND, f"Konto nicht gefunden: {missing[0]}")
        return PortfolioReturns(currency, tuple(account_ids), self.data_revision, (), (), ())

    def get_fund_costs(self, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR", include_sold=False):
        """Fake ohne Bewertung: keine Fonds; nur Vertragsform und Validierung."""
        from portman_v10.application.contracts import FundCosts
        from portman_v10.domain.rational import RationalAmount
        missing = [account_id for account_id in account_ids if account_id not in self.accounts]
        if missing:
            raise ApplicationError(ErrorCode.NOT_FOUND, f"Konto nicht gefunden: {missing[0]}")
        return FundCosts(as_of, as_of, currency, tuple(account_ids), self.data_revision, (), RationalAmount(0), None, ())

    def get_performance_bridge(self, date_from: date, date_to: date, account_ids: tuple[str, ...] = (), currency: str = "EUR"):
        """Fake ohne Bewertung: Anfangs-/Endwert unbekannt, keine Bewegungen; nur Vertragsform und Validierung."""
        from portman_v10.application.contracts import PerformanceBridge, PerformanceBridgeCategory
        from portman_v10.domain.rational import RationalAmount
        if not date_from < date_to:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Anfangsstichtag muss vor dem Endstichtag liegen")
        missing = [account_id for account_id in account_ids if account_id not in self.accounts]
        if missing:
            raise ApplicationError(ErrorCode.NOT_FOUND, f"Konto nicht gefunden: {missing[0]}")
        zero = RationalAmount(0)
        categories = (PerformanceBridgeCategory("initial_value", None, "unknown"),
                      *(PerformanceBridgeCategory(name, zero, "complete") for name in (
                          "capital_gains", "realized_capital_gains", "earnings", "fees", "taxes", "currency_gains",
                          "neutral_transfers")),
                      PerformanceBridgeCategory("final_value", None, "unknown"))
        return PerformanceBridge(date_from, date_to, currency, tuple(sorted(account_ids or self.accounts)), self.data_revision,
                                 categories, None, "unknown", None, None, (), ())

    def get_realized_gains(self, year: int | None = None, account_ids: tuple[str, ...] = ()):
        """Fake ohne Kaufposten: leere Übersicht in Vertragsform."""
        from portman_v10.application.contracts import RealizedGainsReport
        if year is not None and not 1900 <= year <= 9999:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Jahr ungültig")
        return RealizedGainsReport(year, tuple(account_ids), self.data_revision, (), (), ())

    def get_income_tax_status(self, event_id: str):
        from portman_v10.application.contracts import IncomeTaxStatus
        summary = self.transactions.get(event_id)
        if summary is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Buchung nicht gefunden")
        confirmations = getattr(self, "income_tax_confirmations", {})
        income = summary.kind in {"dividend", "interest"}
        return IncomeTaxStatus(event_id, income, False, event_id in confirmations, confirmations.get(event_id), self.data_revision)

    def list_income_tax_candidates(self, year: int, account_ids: tuple[str, ...] = ()):
        from portman_v10.application.contracts import IncomeTaxCandidate
        confirmations = getattr(self, "income_tax_confirmations", {})
        return tuple(IncomeTaxCandidate(item.event_id, item.booking_date,
                                        RationalAmount.from_decimal(item.amount.text) if item.amount is not None else None,
                                        item.currency, item.instrument_ids[0] if item.instrument_ids else None,
                                        item.account_ids[0] if item.account_ids else None, item.event_id in confirmations)
                     for item in sorted(self.transactions.values(), key=lambda value: (value.booking_date, value.event_id))
                     if item.kind in {"dividend", "interest"} and item.booking_date.year == year
                     and (not account_ids or set(account_ids) & set(item.account_ids)))

    def set_income_tax_confirmation(self, event_id: str, confirmed: bool, expected_data_revision: int):
        status = self.get_income_tax_status(event_id)
        if confirmed and not status.is_income:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bestätigung nur für Erträge möglich")
        if expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; bitte neu laden")
        confirmations = self.__dict__.setdefault("income_tax_confirmations", {})
        if confirmed != (event_id in confirmations):
            self.data_revision += 1
            if confirmed:
                confirmations[event_id] = datetime.now(timezone.utc).isoformat()
                self._record_audit("income_tax_confirmation", event_id, "create", None, {"no_tax": True})
            else:
                confirmations.pop(event_id)
                self._record_audit("income_tax_confirmation", event_id, "delete", {"no_tax": True}, None)
        return self.get_income_tax_status(event_id)

    def record_security_delivery(self, value):
        """Fake: Stückbewegung ohne Bestands-/Tranchenprüfung; Revision, Dublette und Depotkonten werden geprüft."""
        from portman_v10.application.contracts import SecurityDelivery, SecurityDeliveryInput
        if not isinstance(value, SecurityDeliveryInput):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Lieferung hat den falschen Vertragstyp")
        if value.expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Lieferung neu prüfen")
        deliveries = self.__dict__.setdefault("security_deliveries", {})
        if value.delivery_id in deliveries:
            raise ApplicationError(ErrorCode.POSSIBLE_DUPLICATE, "Lieferungs-ID ist bereits vergeben")
        for account_id in filter(None, (value.account_id, value.destination_account_id)):
            if account_id not in self.accounts or self.accounts[account_id].kind != "position":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Lieferungen benötigen Depot- bzw. Bestandskonten")
        if value.instrument_id not in self.instruments:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Wertpapier nicht gefunden")
        self.data_revision += 1
        delivery = SecurityDelivery(value.delivery_id, f"delivery-{value.delivery_id}", value.kind, value.account_id,
                                    value.destination_account_id, value.instrument_id, value.quantity, value.effective_date,
                                    (), None if value.kind == "inbound" else value.quantity,
                                    "not_applicable" if value.kind == "outbound" else "unknown", value.note, self.data_revision)
        deliveries[value.delivery_id] = delivery
        self._record_audit("security_delivery", value.delivery_id, "create", None, delivery)
        return delivery

    def list_security_deliveries(self, account_id: str | None = None):
        deliveries = getattr(self, "security_deliveries", {}).values()
        return tuple(sorted((item for item in deliveries if account_id is None
                             or account_id in (item.account_id, item.destination_account_id)),
                            key=lambda item: (item.effective_date, item.delivery_id), reverse=True))

    def delete_security_delivery(self, delivery_id: str, expected_data_revision: int) -> int:
        deliveries = getattr(self, "security_deliveries", {})
        if delivery_id not in deliveries:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Lieferung nicht gefunden")
        if expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Rücknahme neu prüfen")
        self.data_revision += 1
        before = deliveries.pop(delivery_id)
        self._record_audit("security_delivery", delivery_id, "delete", before, None)
        return self.data_revision

    def record_manual_cash_booking(self, value):
        """Fake: Revision, Dublette, Geldkonto und Kontowährung werden geprüft (Nutzerauftrag 21.12.2026)."""
        from portman_v10.application.contracts import ManualCashBooking, ManualCashBookingInput
        if not isinstance(value, ManualCashBookingInput):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geldbuchung hat den falschen Vertragstyp")
        if value.expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Geldbuchung neu prüfen")
        bookings = self.__dict__.setdefault("manual_cash_bookings", {})
        if value.booking_id in bookings:
            raise ApplicationError(ErrorCode.POSSIBLE_DUPLICATE, "Diese Geldbuchung ist bereits gespeichert")
        account = self.accounts.get(value.account_id)
        if account is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden")
        if account.kind != "cash" or account.currency != value.currency:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geldbuchungen nur auf Geldkonten in Kontowährung")
        self.data_revision += 1
        booking = ManualCashBooking(value.booking_id, f"manual-cash-{value.booking_id}", value.account_id,
                                    value.effective_date, value.amount, value.currency, value.purpose, value.counterparty,
                                    self.data_revision)
        bookings[value.booking_id] = booking
        self._record_audit("manual_cash_booking", value.booking_id, "create", None, booking)
        return booking

    def list_manual_cash_bookings(self, account_id: str | None = None):
        bookings = getattr(self, "manual_cash_bookings", {}).values()
        return tuple(sorted((item for item in bookings if account_id is None or item.account_id == account_id),
                            key=lambda item: (item.effective_date, item.booking_id), reverse=True))

    def delete_manual_cash_booking(self, booking_id: str, expected_data_revision: int) -> int:
        bookings = getattr(self, "manual_cash_bookings", {})
        if booking_id not in bookings:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Manuelle Geldbuchung nicht gefunden")
        if expected_data_revision != self.data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Rücknahme neu prüfen")
        self.data_revision += 1
        before = bookings.pop(booking_id)
        self._record_audit("manual_cash_booking", booking_id, "delete", before, None)
        return self.data_revision

    def list_transfer_legs(self, account_id: str | None = None):
        """4.42: Die Fake-Schnittstelle kennt keine Importe; Belegseiten nur, wenn ein Test sie setzt."""
        legs = getattr(self, "transfer_legs", ())
        return tuple(item for item in legs if account_id is None or item.account_id == account_id)

    def pair_transfer_legs(self) -> int:
        return 0

    def get_dividend_calendar(self, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR", net: bool = True):
        """Fake ohne Zahlungen: leeres Dividendenraster mit leerer Schätzung für das Folgejahr."""
        from portman_v10.application.dividends import DividendCalendar, basis_period, forecast

        estimate, _ = forecast((), {}, {}, as_of.year + 1)
        return DividendCalendar(as_of, currency, tuple(sorted(account_ids)), None, net, (), estimate, *basis_period(as_of), ())

    def get_payments(self, date_from: date, date_to: date, mode: str = "earnings", granularity: str = "year",
                     account_ids: tuple[str, ...] = (), currency: str = "EUR", net: bool = False):
        """Fake ohne Einordnung: leere Zahlungsübersicht mit Vertragsform und Validierung."""
        from portman_v10.application.contracts import PaymentsReport
        income = {"earnings", "dividends", "interest"}
        if (mode not in income | {"fees", "taxes"} or (net and mode not in income)
                or granularity not in {"month", "quarter", "year"} or not date_from < date_to):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Art, Zeitraster oder Zeitraum ungültig")
        return PaymentsReport(date_from, date_to, mode, granularity, currency, tuple(account_ids), self.data_revision,
                              (), (), (), (), RationalAmount(0), "complete", (), net)

    def find_document_by_sha256(self, digest: str):
        return next((content.metadata for content in self.documents.values() if content.metadata.sha256 == digest), None)

    def fetch_api_prices(self, as_of, account_ids=(), price_api=None, *, online=False) -> dict:
        """Fake: keine Kurs-API eingerichtet."""
        return {"saved": 0, "missing": 0, "rates": 0, "without_rate": 0, "api_url": None, "unreachable": False}

    def get_result_stamp(self) -> str:
        """Fake: fester Stempel, es gibt keine vorberechneten Ergebnisse."""
        return "0"

    def get_precompute_status(self):
        """Fake: keine Ergebnisablage."""
        from portman_v10.application.contracts import PrecomputeStatus
        return PrecomputeStatus(False, 0, 0, None, False, False)

    def precompute_views(self, as_of, should_stop=None):
        """Fake: nichts vorzuberechnen."""
        from portman_v10.application.contracts import PrecomputeReport
        return PrecomputeReport(0, 0, 0.0, True)

    def next_historical_date(self, today):
        """Fake: keine historischen Monate vorzuberechnen."""
        return None

    def precompute_historical_views(self, as_of, should_stop=None):
        return self.precompute_views(as_of, should_stop)

    def get_historical_precompute_status(self, today):
        from portman_v10.application.contracts import HistoricalPrecomputeStatus
        return HistoricalPrecomputeStatus(0, 0, None, 0)

    def get_xray_positions(self, weighting, holdings, masters, **options):
        """Fake: kein Datenserver; die Oberfläche zeigt den Ladefehler."""
        raise OSError("Datenserver ist in der Testanwendung nicht verbunden.")

    def list_comparison_options(self):
        """Fake: kein Datenserver."""
        from portman_v10.application.comparison import ComparisonOptions
        return ComparisonOptions(error="Datenserver ist in der Testanwendung nicht verbunden.")

    def get_comparison_series(self, key, days):
        from portman_v10.application.comparison import ComparisonSeries
        return ComparisonSeries(key, key, error="Datenserver ist in der Testanwendung nicht verbunden.")

    def get_watchlist(self, as_of):
        return ()

    def save_watch_item(self, item):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Die Watchlist ist in der Testanwendung nicht verfügbar.")

    def remove_watch_item(self, isin):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Die Watchlist ist in der Testanwendung nicht verfügbar.")

    def get_position_correlation(self, as_of, account_ids=(), years=3, *, watchlist=False):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Korrelation ist in der Testanwendung nicht verfügbar.")

    def get_instrument_returns(self, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR", *, only_ready: bool = False):
        from portman_v10.application.instrument_returns import InstrumentReturns
        return InstrumentReturns(as_of, currency, tuple(account_ids), self.data_revision, ())

    def get_price_history(self, instrument_id):
        from portman_v10.application.price_history import price_history
        self.get_instrument(instrument_id)
        return price_history(getattr(self, "daily_closes", {}).get(instrument_id, ()))

    def get_price_developments(self, as_of, periods, instrument_ids):
        known = getattr(self, "price_developments", {})
        return {key: {period: known[key, period] for period in periods if (key, period) in known} for key in instrument_ids}

    def get_volatilities(self, as_of, instrument_ids):
        return {key: value for key, value in getattr(self, "volatilities", {}).items() if key in instrument_ids}

    def get_price_marks(self):
        return dict(getattr(self, "price_marks", {}))

    def save_price_marks(self, instrument_id, value):
        self.get_instrument(instrument_id)
        if value.problem():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, value.problem())
        self.price_marks = {name: item for name, item in self.get_price_marks().items() if name != instrument_id}
        if not value.is_empty():
            self.price_marks[instrument_id] = value

    def get_mark_quotes(self, instrument_ids, today=None):
        return {key: value for key, value in getattr(self, "mark_quotes", {}).items() if key in instrument_ids}

    def get_security_details(self):
        return dict(getattr(self, "security_details", {}))

    def get_automatic_security_details(self, isins, as_of=None):
        return {isin: dict(getattr(self, "automatic_details", {}).get(isin, {})) for isin in isins}

    def save_security_details(self, key, value):
        if value.problem() or not key:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, value.problem() or "ISIN oder Name fehlt.")
        self.security_details = {name: item for name, item in self.get_security_details().items() if name != key}
        if not value.is_empty():
            self.security_details[key] = value

    def get_analysis_settings(self):
        from portman_v10.application.portfolio_health import AnalysisSettings
        return getattr(self, "analysis_settings", AnalysisSettings())

    def save_analysis_settings(self, value):
        if value.problem():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, value.problem())
        self.analysis_settings = value
        return value

    def get_rebalancing(self, as_of, account_ids=()):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Rebalancing ist in der Testanwendung nicht verfügbar.")

    def get_net_efficiency(self, as_of, account_ids=()):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Kosten und Steuern sind in der Testanwendung nicht verfügbar.")

    def get_allocation_drift(self, as_of, account_ids=()):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Rebalancing ist in der Testanwendung nicht verfügbar.")

    def get_scheme_settings(self):
        from portman_v10.application.target_scheme import SchemeSettings
        return getattr(self, "scheme_settings", SchemeSettings())

    def save_scheme_settings(self, value):
        if value.problem():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, value.problem())
        self.scheme_settings = value
        return value

    def get_scheme_report(self, as_of, account_ids=(), *, include_stocks=True, new_money=None):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Das Zielschema ist in der Testanwendung nicht verfügbar.")

    def get_portfolio_check(self, as_of, account_ids=(), look_through=False):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Der Ist-Stand ist in der Testanwendung nicht verfügbar.")

    def get_sale_effects(self, as_of, instrument_id, account_ids=()):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Der Ist-Stand ist in der Testanwendung nicht verfügbar.")

    def get_rebalancing_plan(self):
        from portman_v10.application.rebalancing_simulation import RebalancingPlan

        return RebalancingPlan()

    def save_rebalancing_plan(self, value):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Der Rebalancing-Simulator ist in der Testanwendung nicht verfügbar.")

    def simulate_rebalancing(self, plan, today):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Der Rebalancing-Simulator ist in der Testanwendung nicht verfügbar.")

    def propose_rebalancing(self, plan, today, account_ids=()):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Der Rebalancing-Simulator ist in der Testanwendung nicht verfügbar.")

    def get_new_money_plan(self, as_of, amount, account_ids=()):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Der Ist-Stand ist in der Testanwendung nicht verfügbar.")

    def get_everyday_settings(self):
        from portman_v10.application.everyday import EverydaySettings
        return getattr(self, "everyday_settings", EverydaySettings())

    def save_everyday_settings(self, value):
        if value.problem():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, value.problem())
        self.everyday_settings = value
        return value

    def get_wealth_table(self, today):
        from portman_v10.application.wealth_table import WealthTable
        return WealthTable()

    def save_wealth_entries(self, changes, *, replace=False):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Die Testanwendung speichert keine Monatswerte")

    def get_household_settings(self):
        from portman_v10.application.household import HouseholdSettings
        return getattr(self, "household_settings", HouseholdSettings())

    def save_household_settings(self, value):
        if value.problem():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, value.problem())
        self.household_settings = value
        return value

    def get_card_settlement(self, account_id):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Der Kreditkartenausgleich ist in der Testanwendung nicht verfügbar.")

    def settle_card(self, account_id, payment_event_ids, expected_data_revision):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Der Kreditkartenausgleich ist in der Testanwendung nicht verfügbar.")

    def unsettle_card(self, account_id, payment_event_id, expected_data_revision):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Der Kreditkartenausgleich ist in der Testanwendung nicht verfügbar.")

    def get_household_book(self):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Das Haushaltsbuch ist in der Testanwendung nicht verfügbar.")

    def add_household_categories(self):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Das Haushaltsbuch ist in der Testanwendung nicht verfügbar.")

    def save_household_rules(self, values):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Das Haushaltsbuch ist in der Testanwendung nicht verfügbar.")

    def list_statement_gaps(self):
        return ()

    def list_stored_prices(self, instrument_id, year=None):
        return StoredPrices((), None, (), ())

    def delete_stored_prices(self, instrument_id, prices):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Die Testanwendung löscht keine Kurse")

    def restore_stored_price(self, instrument_id, price_id):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Gelöschter Kurs nicht gefunden")

    def preview_opening_correction(self, manual_booking_ids=()):
        return None

    def apply_opening_correction(self, manual_booking_ids, expected_data_revision):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Kein Startsaldo ist zu berichtigen")

    def get_import_statement_gaps(self, import_id):
        return ()

    def get_hints(self, as_of):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Hinweise sind in der Testanwendung nicht verfügbar.")

    def get_month_report(self, year, month, today):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Die Monatsübersicht ist in der Testanwendung nicht verfügbar.")

    def get_exemption_plan(self, as_of):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Der Freistellungsvorschlag ist in der Testanwendung nicht verfügbar.")

    def get_savings_projection(self, goal, today):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Das Sparziel ist in der Testanwendung nicht verfügbar.")

    def list_dashboard_cash_accounts(self):
        return ()

    def set_dashboard_cash_account(self, account_id, selected):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Die Kontenauswahl ist in der Testanwendung nicht verfügbar.")

    def list_cash_terms(self):
        return {}

    def save_cash_terms(self, values):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Zinssatz und Laufzeit sind in der Testanwendung nicht verfügbar.")

    def get_dashboard_cash(self, as_of):
        from portman_v10.application.dashboard_cash import cash_tile

        return cash_tile((), {}, {}, {}, None, 0, as_of, as_of, None)

    def warm_xray_positions(self, weighting, holdings, masters, *, holdings_as_of=None):
        return False

    def list_unsupported_documents(self):
        """Fake: keine abgelehnten Belege."""
        return ()

    def count_unsupported_documents(self):
        return 0
