import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, ApplicationService, CashFlowClassificationInput, ClearCashFlowClassificationInput, CommitImport,
    ConflictDecision, ErrorCode,
    ExecuteRollback, ExemptionOrderInput, ImportStart, InstrumentIdentifier, InstrumentInput, RollbackSelection,
    OpeningBalanceInput, Search, ExactValue, TaxConsumptionInput, TaxSubjectInput, FundCharacteristicInput, MarketPriceInput,
    ExchangeRateInput, CurrencyConversionInput,
    TransactionDetail, TransactionSummary,
)
from portman_v10.application.fake_service import FakeService
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore


class ApplicationContractTests(unittest.TestCase):
    def setUp(self):
        self.service = FakeService()

    def test_application_service_adapters_expose_master_data_and_import_lookups(self):
        with TemporaryDirectory(prefix="portman-v10-app-service-") as temporary:
            root = Path(temporary)
            workflow = ImportWorkflow(SQLiteStore(root / "v10.sqlite"), root)
            self.addCleanup(workflow.close)
            account = workflow.save_account(AccountInput(
                "Adapter-Konto", "cash", "checking", "Testbank", "EUR",
                identifiers=(AccountIdentifier("iban", "testbank", "DE02120300000000202051"),),
            ), None)
            self.assertEqual(workflow.get_account(account.account_id), account)
            self.assertEqual(workflow.find_accounts_by_identifier("iban", "testbank", "DE02120300000000202051"),
                             (account.account_id,))
            self.assertIn(account, workflow.list_accounts().items)
            self.assertIsNone(workflow.get_commit_report("unknown-import"))
            with self.assertRaises(ApplicationError) as missing:
                workflow.get_job_for_import("unknown-import")
            self.assertEqual(missing.exception.code, ErrorCode.NOT_FOUND)

    def test_fake_application_adapter_supports_same_lookup_methods(self):
        job, _preview = self._ready_import()
        review = self.service.get_import_review_state(job.import_id)
        self.assertEqual((review.import_id, review.preview_revision), (job.import_id, 1))
        self.assertEqual(len(review.items), len(_preview.items))
        self.assertEqual(self.service.get_job_for_import(job.import_id), job)
        self.assertIsNone(self.service.get_commit_report(job.import_id))
        account = self.service.save_account(AccountInput(
            "Lookup-Konto", "cash", "checking", "Testbank", "EUR",
            identifiers=(AccountIdentifier("iban", "testbank", "DE02120300000000202051"),),
        ), None)
        self.assertEqual(self.service.find_accounts_by_identifier("iban", "testbank", "DE02120300000000202051"),
                         (account.account_id,))

    def test_fake_review_reports_stale_data_and_completed_import_blockers(self):
        job, preview = self._ready_import("demo-buy-note")
        self.assertNotEqual(self.service.get_import_review_state(job.import_id).commit_blocker_code, "STALE_REVISION")
        self.service.save_account(AccountInput("Revisionstest", "cash", "checking", "Testbank", "EUR"), None)
        stale = self.service.get_import_review_state(job.import_id)
        self.assertFalse(stale.commit_ready)
        self.assertEqual(stale.commit_blocker_code, "STALE_REVISION")

        completed_job, completed_preview = self._ready_import("demo-buy-note")
        self.service.commit_import(CommitImport(completed_job.import_id, completed_preview.revision, "fake-review-commit"))
        completed = self.service.get_import_review_state(completed_job.import_id)
        self.assertFalse(completed.commit_ready)
        self.assertEqual(completed.commit_blocker_code, "IMPORT_NOT_READY")

    def test_workflow_and_fake_implement_every_application_protocol_method(self):
        methods = tuple(name for name, value in vars(ApplicationService).items()
                        if callable(value) and not name.startswith("_") and name != "__subclasshook__")
        for service_type in (FakeService, ImportWorkflow):
            missing = tuple(name for name in methods if not callable(getattr(service_type, name, None)))
            self.assertEqual(missing, (), f"{service_type.__name__} fehlen Protocol-Methoden")

    def _ready_import(self, document_id="demo-buy-note"):
        job = self.service.start_import(ImportStart((document_id,)))
        return job, self.service.get_import_preview(job.import_id)

    def test_synthetic_read_contracts_cover_accounts_search_detail_documents_overview_tax(self):
        accounts = self.service.list_accounts()
        self.assertEqual(accounts.data_revision, self.service.data_revision)
        self.assertTrue(any(not account.active for account in accounts.items))
        page = self.service.search_transactions(Search(account_ids=("demo-old-depot",), limit=1))
        self.assertEqual([row.event_id for row in page.items], ["synthetic-inactive-001"])
        detail = self.service.get_transaction("synthetic-buy-001")
        self.assertEqual(detail.components[1][1], ExactValue("1"))
        document = self.service.get_document("demo-buy-note")
        self.assertTrue(document.content.startswith(b"synthetic"))
        metadata = self.service.get_document_metadata("demo-buy-note")
        self.assertEqual(metadata, document.metadata)
        overview = self.service.get_overview(date(2025, 12, 31))
        self.assertEqual(overview.data_revision, accounts.data_revision)
        self.assertEqual({line.account_id for line in overview.lines}, set(self.service.accounts))
        tax = self.service.get_tax_summary("demo-tax-subject", 2025)
        self.assertEqual(tax.consumptions[0].meaning, "cumulative")
        self.assertIsNone(tax.available)

    def test_fake_transaction_total_count_ignores_page_and_cursor_but_tracks_filter(self):
        first = self.service.search_transactions(Search(limit=1))
        self.assertEqual(first.total_count, len(self.service.transactions))
        self.assertIsNotNone(first.next_cursor)
        second = self.service.search_transactions(Search(limit=1, cursor=first.next_cursor))
        self.assertEqual(second.total_count, first.total_count)
        self.assertEqual(second.data_revision, first.data_revision)
        filtered = self.service.search_transactions(Search(kinds=("DIVIDEND",), limit=1))
        self.assertEqual(filtered.total_count, sum(row.kind == "DIVIDEND" for row in self.service.transactions.values()))

    def test_fake_change_feed_paging_and_stale_revision(self):
        self.service.save_account(AccountInput("Änderungsfeed 1", "cash", "checking", "Beispielbank", "EUR"), None)
        self.service.save_account(AccountInput("Änderungsfeed 2", "cash", "savings", "Beispielbank", "EUR"), None)
        first = self.service.list_changes_since(1, limit=1)
        self.assertEqual(len(first.items), 1)
        self.assertIsNotNone(first.next_cursor)
        second = self.service.list_changes_since(1, cursor=first.next_cursor, limit=1)
        self.assertNotEqual(first.items, second.items)
        self.service.save_account(AccountInput("Änderungsfeed 3", "cash", "checking", "Beispielbank", "EUR"), None)
        with self.assertRaises(ApplicationError) as stale:
            self.service.list_changes_since(1, cursor=first.next_cursor, limit=1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_fake_market_value_uses_exact_rational_arithmetic(self):
        self.service.save_market_price(MarketPriceInput(
            "demo-fund", date(2025, 12, 31), ExactValue("10.25"), "EUR", "synthetic", "2025-12-31T18:00:00+00:00", "complete",
        ))
        line, = self.service.get_market_values(date(2025, 12, 31), ("demo-depot",)).lines
        self.assertEqual((line.quantity, line.price, line.value.to_storage_text(), line.completeness),
                         (ExactValue("7"), ExactValue("10.25"), "287/4", "complete"))

    def test_fake_currency_conversion_is_explicit(self):
        rate = self.service.save_exchange_rate(ExchangeRateInput(
            "EUR", "USD", date(2025, 12, 31), ExactValue("1.1"), "synthetic", "2025-12-31T18:00:00+00:00",
        ))
        result = self.service.convert_currency(CurrencyConversionInput(
            ExactValue("3"), "EUR", "USD", rate.rate_id, self.service.data_revision,
        ))
        self.assertEqual((result.converted, result.converted_amount.to_storage_text()), (True, "33/10"))

    def test_fake_search_filters_counterparty_and_purpose(self):
        row = TransactionSummary("field-search", date(2026, 1, 1), "TRANSFER", "Übertrag", counterparty="Beispiel GmbH", purpose="Sparplan")
        self.service.transactions[row.event_id] = row
        result = self.service.search_transactions(Search(counterparty="beispiel", purpose="sparplan"))
        self.assertEqual(tuple(item.event_id for item in result.items), (row.event_id,))
        self.assertEqual(result.total_count, 1)

    def test_fake_category_rules_are_provenanced_and_manual_assignment_wins(self):
        from portman_v10.application.contracts import (
            AssignCashFlowCategory, CashFlowCategoryInput, CashFlowCategoryRuleInput,
        )
        income = self.service.save_cash_flow_category(CashFlowCategoryInput("Einnahmen", None))
        spending = self.service.save_cash_flow_category(CashFlowCategoryInput("Haushalt", None))
        summary = TransactionSummary("categorized-fake", date(2026, 2, 1), "CREDIT", "Gutschrift", amount=ExactValue("5"),
                                     currency="EUR", counterparty="Example GmbH")
        self.service.transactions[summary.event_id] = summary
        security_only = TransactionSummary("categorized-fake-security", date(2026, 2, 1), "BUY", "Wertpapierkauf",
                                           account_ids=("demo-depot",), instrument_ids=("demo-fund",),
                                           quantity=ExactValue("1"), quantity_instrument_id="demo-fund",
                                           counterparty="Example GmbH")
        self.service.transactions[security_only.event_id] = security_only
        rule = self.service.save_cash_flow_category_rule(CashFlowCategoryRuleInput("example gmbh", income.category_id))
        listed_rules = self.service.list_cash_flow_category_rules(limit=1)
        self.assertEqual(listed_rules.items, (rule,))
        self.assertEqual(listed_rules.data_revision, self.service.data_revision)
        suggested, = self.service.search_transactions(Search(category_id=income.category_id)).items
        self.assertEqual((suggested.category_source, suggested.category_rule_id), ("rule", rule.rule_id))
        self.assertNotIn(security_only.event_id, self.service.event_category_assignments)
        with self.assertRaises(ApplicationError):
            self.service.assign_cash_flow_category(AssignCashFlowCategory(
                security_only.event_id, income.category_id, self.service.data_revision))
        self.service.assign_cash_flow_category(AssignCashFlowCategory(summary.event_id, spending.category_id, self.service.data_revision))
        manual, = self.service.search_transactions(Search(category_id=spending.category_id)).items
        self.assertEqual((manual.category_id, manual.category_source), (spending.category_id, "manual"))

    def test_fake_balance_history_is_filtered_and_paged(self):
        first = self.service.list_balance_history(currency="EUR", limit=1)
        self.assertEqual((first.items[0].account_id, first.items[0].currency), ("demo-giro", "EUR"))
        self.assertIsNotNone(first.next_cursor)
        second = self.service.list_balance_history(currency="EUR", cursor=first.next_cursor, limit=1)
        self.assertEqual(second.data_revision, first.data_revision)
        self.assertEqual(len(second.items), 1)

    def test_fake_tax_subject_list_exposes_revision_bound_page(self):
        first = self.service.list_tax_subjects(limit=1)
        self.assertEqual(first.items[0].tax_subject_id, "demo-tax-subject")
        self.assertEqual(first.items[0].account_ids, ("demo-giro",))
        self.assertIsNone(first.next_cursor)
        self.assertEqual(first.data_revision, self.service.data_revision)

    def test_fake_integrity_report_is_clean_and_revisioned(self):
        report = self.service.check_integrity()
        self.assertTrue(report.is_clean)
        self.assertEqual(report.data_revision, self.service.data_revision)

    def test_fake_import_list_exposes_summary_and_stable_page_contract(self):
        job = self.service.start_import(ImportStart(("demo-buy-note",)))
        page = self.service.list_imports(limit=1)
        self.assertEqual(page.items[0].import_id, job.import_id)
        self.assertEqual(page.items[0].job_id, job.job_id)
        self.assertEqual(page.items[0].filenames, ("Beispielkauf.txt",))
        self.assertEqual(page.items[0].candidate_count, 1)
        self.assertFalse(page.items[0].committed)
        self.assertEqual(page.open_count, 1)
        preview = self.service.get_import_preview(job.import_id)
        self.service.commit_import(CommitImport(job.import_id, preview.revision, "fake-import-list-commit"))
        committed = self.service.list_imports().items[0]
        self.assertTrue(committed.committed)
        self.assertEqual(committed.job_status, "completed")
        self.assertEqual(self.service.list_imports().open_count, 0)

    def test_fake_delete_imports_replays_with_stable_request_id(self):
        job, preview = self._ready_import()
        self.service.discard_import(job.import_id, preview.revision)
        revision = self.service.data_revision
        self.assertEqual(self.service.delete_imports((job.import_id,), revision, "fake-delete"), 1)
        self.assertEqual(self.service.delete_imports((job.import_id,), revision, "fake-delete"), 1)
        with self.assertRaises(ApplicationError) as reused:
            self.service.delete_imports(("other-import",), revision, "fake-delete")
        self.assertEqual(reused.exception.code, ErrorCode.REQUEST_ID_REUSED)

    def test_fake_cash_flow_classification_is_manual_and_revision_checked(self):
        saved = self.service.classify_cash_flow(CashFlowClassificationInput(
            "synthetic-dividend-001", "income", self.service.data_revision,
        ))
        self.assertEqual(saved.source_kind, "manual")
        summary = next(item for item in self.service.search_transactions(Search()).items if item.event_id == saved.event_id)
        self.assertEqual(summary.cash_flow_classification, "income")
        self.assertEqual(summary.cash_flow_source, "manual")
        with self.assertRaises(ApplicationError) as stale:
            self.service.classify_cash_flow(CashFlowClassificationInput(
                "synthetic-dividend-001", "income", saved.revision - 1,
            ))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        cleared_revision = self.service.clear_cash_flow_classification(ClearCashFlowClassificationInput(
            "synthetic-dividend-001", saved.revision,
        ))
        self.assertEqual(cleared_revision, saved.revision + 1)
        summary = next(item for item in self.service.search_transactions(Search()).items if item.event_id == saved.event_id)
        self.assertEqual(summary.cash_flow_classification, "unknown")
        audit = self.service.list_audit_changes("cash_flow_classification", saved.event_id)
        self.assertEqual(audit.items[0].operation, "delete")
        self.assertEqual(audit.items[0].after_json, "null")

    def test_fake_transfer_pair_audit_records_both_link_and_unlink_sides(self):
        day = date(2026, 5, 1)
        outgoing = TransactionSummary("fake-pair-out", day, "CASH_BOOKING", "Übertrag raus", ("demo-giro",), (), ExactValue("-5"), "EUR")
        incoming = TransactionSummary("fake-pair-in", day, "CASH_BOOKING", "Übertrag rein", ("demo-savings",), (), ExactValue("5"), "EUR")
        self.service.transactions[outgoing.event_id] = outgoing
        self.service.transactions[incoming.event_id] = incoming
        self.service.details[outgoing.event_id] = TransactionDetail(outgoing, (("demo-giro", "EUR", ExactValue("-5"), "EUR", day),), (), (), self.service.data_revision)
        self.service.details[incoming.event_id] = TransactionDetail(incoming, (("demo-savings", "EUR", ExactValue("5"), "EUR", day),), (), (), self.service.data_revision)
        linked = self.service.classify_cash_flow(CashFlowClassificationInput(
            outgoing.event_id, "internal_transfer", self.service.data_revision, incoming.event_id,
        ))
        self.assertIn('"linked_event_id":"fake-pair-out"', self.service.list_audit_changes(
            "cash_flow_classification", incoming.event_id,
        ).items[0].after_json)
        self.service.classify_cash_flow(CashFlowClassificationInput(
            outgoing.event_id, "external_outflow", linked.revision,
        ))
        incoming_audit = self.service.list_audit_changes("cash_flow_classification", incoming.event_id)
        self.assertEqual(len(incoming_audit.items), 2)
        self.assertEqual(incoming_audit.items[0].after_json, "null")

    def test_fake_audit_log_tracks_account_changes_and_filters_by_entity(self):
        account = self.service.save_account(AccountInput("Audit Demo", "cash", "checking", currency="EUR"), None)
        self.service.save_account(AccountInput("Audit Demo 2", "cash", "checking", currency="EUR"), None)
        page = self.service.list_audit_changes("account", account.account_id)
        self.assertEqual(len(page.items), 1)
        self.assertEqual(page.items[0].operation, "create")
        self.assertIn("Audit Demo", page.items[0].after_json)
        first = self.service.list_audit_changes(entity_type="account", limit=1)
        with self.assertRaises(ApplicationError) as changed_filter:
            self.service.list_audit_changes(entity_type="account", entity_id="different-account",
                                            cursor=first.next_cursor, limit=1)
        self.assertEqual(changed_filter.exception.code, ErrorCode.STALE_REVISION)
        self.service._record_audit("account", "synthetic-late-change", "create", None, {"name": "late"})
        second = self.service.list_audit_changes(entity_type="account", cursor=first.next_cursor, limit=1)
        self.assertEqual(second.items[0].entity_id, account.account_id)

    def test_fake_audit_log_tracks_manual_tax_data_but_not_imported_facts(self):
        subject = self.service.save_tax_subject(TaxSubjectInput(
            "example:owner", "Testinhaber", ("demo-giro",), None,
        ))
        order = self.service.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.service.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 7, 1), None, ExactValue("750"), order.revision,
        ))
        self.assertEqual(self.service.get_latest_exemption_order(subject.tax_subject_id, 2026).revision, 2)
        manual = TaxConsumptionInput(subject.tax_subject_id, 2026, ExactValue("20"), "individual", date(2026, 4, 1),
                                     "complete", "manual-fact", ("demo-buy-note",))
        self.service.save_tax_consumption(manual)
        self.service.save_tax_consumption(manual)
        # FakeService only accepts an import id that belongs to an actual job.
        job = self.service.start_import(ImportStart(("demo-buy-note",)))
        imported = TaxConsumptionInput(subject.tax_subject_id, 2026, ExactValue("30"), "individual", date(2026, 5, 1),
                                       "complete", "imported-fact", ("demo-buy-note",), job.import_id)
        self.service.save_tax_consumption(imported)
        self.assertEqual(len(self.service.list_audit_changes("tax_subject", subject.tax_subject_id).items), 1)
        self.assertEqual(len(self.service.list_audit_changes("exemption_order", f"{subject.tax_subject_id}:2026").items), 2)
        consumption_changes = self.service.list_audit_changes("tax_consumption").items
        self.assertEqual(len(consumption_changes), 1)
        self.assertIn("manual-fact", consumption_changes[0].after_json)
        self.assertNotIn("imported-fact", consumption_changes[0].after_json)

    def test_fake_recurring_suggestions_are_read_only_and_need_three_monthly_occurrences(self):
        for event_id, day in (("fake-rent-1", date(2026, 1, 10)), ("fake-rent-2", date(2026, 2, 10)), ("fake-rent-3", date(2026, 3, 10))):
            summary = TransactionSummary(event_id, day, "DEBIT", "Miete Beispiel", ("demo-giro",), amount=ExactValue("-500"), currency="EUR")
            self.service.transactions[event_id] = summary
            self.service.details[event_id] = TransactionDetail(
                summary, (("demo-giro", "EUR", ExactValue("-500"), "EUR", day),), (), (), self.service.data_revision,
            )
        revision = self.service.data_revision
        suggestions = self.service.suggest_recurring(date(2026, 4, 20))
        self.assertEqual(len(suggestions), 1)
        self.assertEqual(suggestions[0].frequency, "monthly")
        self.assertTrue(suggestions[0].missing)
        self.assertEqual(self.service.data_revision, revision)

    def test_save_account_and_order_use_expected_revision(self):
        saved = self.service.save_account(AccountInput("Neues Demo", "cash", "checking", currency="EUR"), None)
        self.assertEqual(saved.revision, 1)
        with self.assertRaises(ApplicationError) as raised:
            self.service.save_account(AccountInput("Neues Demo", "cash", "checking", currency="EUR"), 0)
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)
        order = self.service.save_exemption_order(ExemptionOrderInput("demo-tax-subject", 2026, date(2026, 1, 1), None, ExactValue("1000"), None))
        self.assertEqual(order.revision, 1)

    def test_fake_account_rename_preserves_identifiers_and_delete_blocks_history(self):
        created = self.service.save_account(AccountInput(
            "Karte", "cash", "credit_card", currency="EUR",
            identifiers=(AccountIdentifier("card_number", "comdirect", "CARD-0001"),),
        ), None)
        renamed = self.service.rename_account(created.account_id, "Visa privat", created.revision)
        self.assertEqual((renamed.name, renamed.subtype, renamed.identifiers),
                         ("Visa privat", "credit_card", created.identifiers))
        self.service.delete_account(renamed.account_id, renamed.revision)
        with self.assertRaises(ApplicationError) as deleted:
            self.service.get_account(renamed.account_id)
        self.assertEqual(deleted.exception.code, ErrorCode.NOT_FOUND)

        historical = self.service.get_account("demo-old-depot")
        with self.assertRaises(ApplicationError) as blocked:
            self.service.delete_account(historical.account_id, historical.revision)
        self.assertEqual(blocked.exception.code, ErrorCode.VALIDATION_ERROR)

    def test_fake_tax_subject_order_and_evidenced_consumption(self):
        subject = self.service.save_tax_subject(TaxSubjectInput(
            "demo-bank:owner", "Synthetischer Inhaber", ("demo-giro", "demo-depot"), None,
        ))
        self.service.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("100"), None,
        ))
        self.service.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, ExactValue("3"), "individual", date(2026, 5, 1), "complete",
            "demo-tax-event", ("demo-dividend-note",),
        ))
        summary = self.service.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual(summary.used, ExactValue("3"))
        self.assertEqual(summary.available, ExactValue("97"))
        self.assertEqual(summary.consumptions[0].source_document_ids, ("demo-dividend-note",))

    def test_fake_fund_characteristic_is_evidenced_revisioned_and_as_of(self):
        value = FundCharacteristicInput("demo-fund","equity",ExactValue("0.3"),date(2026,1,1),None,"demo-buy-note",None)
        saved = self.service.save_fund_characteristic(value)
        self.assertEqual(saved.revision,1)
        self.assertEqual(self.service.get_fund_characteristic("demo-fund",date(2026,12,31)),saved)
        self.assertIsNone(self.service.get_fund_characteristic("demo-fund",date(2025,12,31)))
        conflicting = self.service.save_fund_characteristic(FundCharacteristicInput(
            "demo-fund","mixed",ExactValue("0.15"),date(2026,1,1),None,"demo-dividend-note",None))
        self.assertEqual(conflicting.revision,1)
        self.assertIsNone(self.service.get_fund_characteristic("demo-fund",date(2026,12,31)))
        self.service.save_fund_characteristic(FundCharacteristicInput(
            "demo-fund","equity",ExactValue("0.3"),date(2026,1,1),None,"demo-dividend-note",1))
        self.assertEqual(self.service.get_fund_characteristic("demo-fund",date(2026,12,31)),saved)
        with self.assertRaises(ApplicationError) as stale:
            self.service.save_fund_characteristic(FundCharacteristicInput("demo-fund","equity",ExactValue("0.25"),date(2026,1,1),None,"demo-buy-note",None))
        self.assertEqual(stale.exception.code,ErrorCode.STALE_REVISION)

    def test_master_data_names_and_symbols_are_not_identity_keys_in_fake(self):
        first_account = self.service.save_account(AccountInput("Same label", "cash", "checking", currency="EUR"), None)
        second_account = self.service.save_account(AccountInput("Same label", "cash", "checking", currency="EUR"), None)
        self.assertNotEqual(first_account.account_id, second_account.account_id)
        same_ticker = (InstrumentIdentifier("provider", "ticker", "XETRA", "ABC"),)
        first_instrument = self.service.save_instrument(InstrumentInput("Same label", "equity", identifiers=same_ticker), None)
        second_instrument = self.service.save_instrument(InstrumentInput("Same label", "equity", identifiers=same_ticker), None)
        self.assertNotEqual(first_instrument.instrument_id, second_instrument.instrument_id)

    def test_fake_opening_is_explicit_start_data_and_keeps_unknown_cost_unknown(self):
        opening = OpeningBalanceInput("fake-opening", "demo-depot", date(2025, 1, 1), instrument_id="demo-fund", quantity=ExactValue("2"))
        saved = self.service.record_opening(opening)
        self.assertEqual(saved, self.service.get_opening("fake-opening"))
        self.assertEqual(saved.source_kind, "manual")
        self.assertEqual(saved.history_scope, "starting_balance")
        self.assertEqual(saved.cost_basis_status, "unknown")
        self.assertIsNone(saved.acquisition_cost)

    def test_invalid_search_and_missing_cash_currency_fail(self):
        with self.assertRaises(ValueError):
            Search(minimum=ExactValue("10"), maximum=ExactValue("2"))
        with self.assertRaises(ValueError):
            Search(limit=0)
        with self.assertRaises(ValueError):
            AccountInput("Ohne Währung", "cash", "checking")

    def test_preview_decision_revision_and_unknown_account(self):
        job, preview = self._ready_import()
        updated = self.service.resolve_import_item(job.import_id, ConflictDecision(preview.items[0].candidate_id, "accept"), preview.revision)
        self.assertEqual(updated.revision, preview.revision + 1)
        with self.assertRaises(ApplicationError) as raised:
            self.service.resolve_import_item(job.import_id, ConflictDecision(preview.items[0].candidate_id, "accept"), preview.revision)
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)
        with self.assertRaises(ApplicationError) as raised:
            self.service.resolve_import_item(job.import_id, ConflictDecision(preview.items[0].candidate_id, "assign_account", account_id="missing"), updated.revision)
        self.assertEqual(raised.exception.code, ErrorCode.UNRESOLVED_ACCOUNT)

    def test_commit_replay_is_idempotent_and_changed_input_rejected(self):
        job, preview = self._ready_import()
        command = CommitImport(job.import_id, preview.revision, "request-commit-1")
        first = self.service.commit_import(command)
        replay = self.service.commit_import(command)
        self.assertFalse(first.replayed)
        self.assertTrue(replay.replayed)
        self.assertEqual(first.event_ids, replay.event_ids)
        second_job, _ = self._ready_import("demo-dividend-note")
        with self.assertRaises(ApplicationError) as raised:
            self.service.commit_import(CommitImport(second_job.import_id, 1, "request-commit-1"))
        self.assertEqual(raised.exception.code, ErrorCode.REQUEST_ID_REUSED)

    def test_stale_commit_and_rollback_preview_then_replay(self):
        job, preview = self._ready_import()
        with self.assertRaises(ApplicationError) as raised:
            self.service.commit_import(CommitImport(job.import_id, preview.revision + 1, "stale"))
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)
        report = self.service.commit_import(CommitImport(job.import_id, preview.revision, "valid"))
        rollback = self.service.preview_rollback(RollbackSelection((job.import_id,)))
        command = ExecuteRollback(rollback.plan_id, rollback.revision, "rollback-1")
        first = self.service.execute_rollback(command)
        self.assertEqual(first.removed_import_ids, (job.import_id,))
        self.assertTrue(self.service.execute_rollback(command).replayed)
        with self.assertRaises(ApplicationError) as raised:
            self.service.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "rollback-2"))
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)
        self.assertEqual(report.event_ids, rollback.affected_event_ids)

    def test_reused_request_id_for_rollback_with_other_command_fails(self):
        job, preview = self._ready_import()
        self.service.commit_import(CommitImport(job.import_id, preview.revision, "commit"))
        plan = self.service.preview_rollback(RollbackSelection((job.import_id,)))
        command = ExecuteRollback(plan.plan_id, plan.revision, "same-request")
        self.service.execute_rollback(command)
        with self.assertRaises(ApplicationError) as raised:
            self.service.execute_rollback(ExecuteRollback("different-plan", plan.revision, "same-request"))
        self.assertEqual(raised.exception.code, ErrorCode.REQUEST_ID_REUSED)

    def test_stable_pages_and_cursor_invalidated_by_revision_change(self):
        first = self.service.search_transactions(Search(limit=2))
        self.assertEqual(len(first.items), 2)
        self.assertIsNotNone(first.next_cursor)
        second = self.service.search_transactions(Search(limit=2, cursor=first.next_cursor))
        self.assertEqual(len(second.items), 2)
        self.assertFalse(set(row.event_id for row in first.items) & set(row.event_id for row in second.items))
        self.service.save_account(AccountInput("Revision Change", "cash", "checking", currency="EUR"), None)
        with self.assertRaises(ApplicationError) as raised:
            self.service.search_transactions(Search(limit=2, cursor=first.next_cursor))
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)

    def test_account_page_cursor_also_tracks_revision(self):
        first = self.service.list_accounts(limit=2)
        self.assertIsNotNone(first.next_cursor)
        self.service.save_account(AccountInput("Another", "cash", "checking", currency="EUR"), None)
        with self.assertRaises(ApplicationError) as raised:
            self.service.list_accounts(first.next_cursor, 2)
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)

    def test_start_import_requires_known_documents_and_nonempty_input(self):
        with self.assertRaises(ValueError):
            ImportStart(())
        with self.assertRaises(ApplicationError) as raised:
            self.service.start_import(ImportStart(("missing-document",)))
        self.assertEqual(raised.exception.code, ErrorCode.NOT_FOUND)


if __name__ == "__main__":
    unittest.main()
