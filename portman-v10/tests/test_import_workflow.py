from io import BytesIO
from contextlib import closing
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from tempfile import TemporaryDirectory
from datetime import date
import unittest
import json
import sqlite3
from importlib.metadata import version as installed_version
from unittest.mock import patch
from uuid import uuid4

from pypdf import PdfReader, PdfWriter

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CashFlowClassificationInput, ClearCashFlowClassificationInput, CommitImport, Conflict, ConflictDecision, DepotCashAccountLinkInput, OpeningBalanceInput,
    CapitalActionInput, DocumentUpload, ErrorCode, ExemptionOrderInput, ImportDocumentResult, ImportJob, ImportStart, Search,
    ExecuteRollback, RollbackSelection, TaxSubjectInput, InstrumentInput, PreviewBalanceCheck, PreviewComponent, PreviewEvidence, PreviewIssue, PreviewItem, PreviewMovement,
    PreviewReportPosition, PreviewReportSnapshot,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter
from portman_v10.infrastructure.sqlite_store import (
    AcquisitionLotInput, ComponentInput, EventDocumentInput, EventInput, IN_DOCUMENT_DUPLICATE_MESSAGE, LotAllocationInput,
    PersistedEventInput, _valid_isin, PositionInput, SQLiteStore,
)
from portman_v10.domain.values import ExactValue
from synthetic_pdf import make_text_pdf


COMDIRECT_BUY = """comdirect
Wertpapierkauf
Depotnummer: 123456
Stk. 0,125 Fonds DE0008474511
Provision EUR 1,50
Zu Ihren Lasten EUR 126,50
Valuta 01.07.2026
DE00 0000 0000 0000 0000 01"""


class ImportWorkflowTests(unittest.TestCase):
    def test_review_isin_validation_treats_missing_identifier_as_unresolved(self):
        self.assertFalse(_valid_isin(None))
        self.assertFalse(_valid_isin(""))

    def test_report_section_balance_chain_compares_prior_committed_close(self):
        from datetime import datetime
        from portman_v10.application.contracts import ImportDocumentResult, ImportPreview, PreviewAccountSection
        from portman_v10.infrastructure.preview_codec import encode_preview

        prior_movement = PreviewMovement(
            "cash", ExactValue("10"), "EUR", account_id=self.cash.account_id,
            report_section="123456/Girokonto", report_section_id="section-old",
            section_closing_date=date(2026, 5, 31), section_closing_balance=ExactValue("100.00"),
            section_currency="EUR",
        )
        prior_item = PreviewItem("old-candidate", "CASH_BOOKING", "unclassified", (self.cash.account_id,), (), (), (),
                                 "Bericht", movements=(prior_movement,))
        prior_section = PreviewAccountSection("section-old", self.cash.account_id, "comdirect", "123456/Girokonto",
                                              closing_date=date(2026, 5, 31), closing_balance=ExactValue("100.00"),
                                              currency="EUR")
        prior_document = ImportDocumentResult("prior-document", "prior.pdf", "parsed", "statement", "comdirect",
                                              "1", "handler", "1.13.0", account_sections=(prior_section,))
        prior_preview = ImportPreview("prior", 1, 1, (prior_item,), (prior_document,))
        connection = self.store.connect()
        try:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES(?,?,?,1)",
                               ("prior", datetime.now().astimezone().isoformat(), "committed"))
            connection.execute("INSERT INTO import_previews(import_id,revision,data_revision,normalized_preview_json,updated_at) VALUES(?,1,1,?,?)",
                               ("prior", encode_preview(prior_preview), datetime.now().astimezone().isoformat()))
            connection.commit()
        finally:
            connection.close()

        current_movement = replace(prior_movement, report_section_id="section-new", section_closing_date=None,
                                   section_closing_balance=None, section_opening_date=date(2026, 6, 1),
                                   section_opening_balance=ExactValue("100"))
        current_item = replace(prior_item, candidate_id="new-candidate", movements=(current_movement,))
        current_section = PreviewAccountSection("section-new", self.cash.account_id, "comdirect", "123456/Girokonto",
                                                opening_date=date(2026, 6, 1), opening_balance=ExactValue("100"),
                                                currency="EUR")
        current_document = replace(prior_document, document_id="current-document", account_sections=(current_section,))
        result = self.workflow._attach_report_balance_chain((current_item,), (), "current")[0][0].movements[0]
        self.assertEqual(result.section_chain_status, "matched")
        self.assertEqual(result.section_previous_closing_date, date(2026, 5, 31))
        self.assertEqual(result.section_previous_closing_balance, ExactValue("100.00"))
        from portman_v10.infrastructure.preview_codec import decode_preview
        preview = ImportPreview("current", 1, 1, (replace(current_item, movements=(result,)),))
        restored = decode_preview(encode_preview(preview)).items[0].movements[0]
        self.assertEqual(restored.section_chain_status, "matched")
        self.assertEqual(restored.section_opening_balance, ExactValue("100"))
        chained_document = self.workflow._attach_report_balance_chain((current_item,), (current_document,), "current")[1][0]
        self.assertEqual(chained_document.account_sections[0].chain_status, "matched")

        mismatch = replace(current_movement, section_opening_balance=ExactValue("99"))
        mismatch_result = self.workflow._attach_report_balance_chain(
            (replace(current_item, movements=(mismatch,)),), (), "mismatch")[0][0].movements[0]
        self.assertEqual(mismatch_result.section_chain_status, "mismatch")
        gap = replace(current_movement, section_opening_date=date(2026, 6, 3))
        gap_result = self.workflow._attach_report_balance_chain(
            (replace(current_item, movements=(gap,)),), (), "gap")[0][0].movements[0]
        self.assertEqual(gap_result.section_chain_status, "gap")

    def test_report_section_suggests_account_by_exact_previous_day_balance(self):
        from decimal import Decimal

        other = self.store.save_account(AccountInput("Tagesgeld", "cash", "savings", "comdirect", "EUR"), None)
        self.store.record_opening(OpeningBalanceInput("section-link-giro", self.cash.account_id, date(2026, 6, 30),
                                                      currency="EUR", amount=ExactValue("100")))
        self.store.record_opening(OpeningBalanceInput("section-link-savings", other.account_id, date(2026, 6, 30),
                                                      currency="EUR", amount=ExactValue("99")))
        adapter = PortmanParserAdapter(self.store)
        self.assertEqual(adapter._section_balance_suggestions(date(2026, 7, 1), Decimal("100.00"), "EUR"),
                         (self.cash.account_id,))
        self.assertEqual(adapter._section_balance_suggestions(date(2026, 7, 1), Decimal("100"), "USD"), ())

    def test_review_decisions_accept_same_generation_then_are_idempotent_and_conflict_safe(self):
        from portman_v10.infrastructure.preview_codec import encode_preview

        _uploaded, _job, preview = self._ready_preview()
        first = preview.items[0]
        second = replace(first, candidate_id="second-candidate")
        amended = replace(preview, items=(first, second))
        self.store.replace_import_preview_items(preview.import_id, preview.revision, encode_preview(amended))
        initial_revision = self.workflow.get_import_preview(preview.import_id).revision

        first_decision = ConflictDecision(first.candidate_id, "ignore", candidate_revision=first.revision)
        after_first = self.workflow.resolve_import_item(preview.import_id, first_decision, initial_revision)
        second_decision = ConflictDecision(second.candidate_id, "ignore", candidate_revision=second.revision)
        after_second = self.workflow.resolve_import_item(preview.import_id, second_decision, initial_revision)
        self.assertEqual(after_second.revision, after_first.revision + 1)

        repeated = self.workflow.resolve_import_item(preview.import_id, second_decision, initial_revision)
        self.assertEqual(repeated.revision, after_second.revision)
        conflicting = ConflictDecision(second.candidate_id, "accept", candidate_revision=second.revision)
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.resolve_import_item(preview.import_id, conflicting, initial_revision)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

        current = self.workflow.get_import_preview(preview.import_id)
        self.store.rebuild_import_preview_items(preview.import_id, current.revision, encode_preview(current))
        with self.assertRaises(ApplicationError) as rebuilt:
            self.workflow.resolve_import_item(preview.import_id,
                                              ConflictDecision("new-candidate", "ignore", candidate_revision=1),
                                              initial_revision)
        self.assertEqual(rebuilt.exception.code, ErrorCode.STALE_REVISION)

    def test_batch_review_decisions_are_atomic_and_advance_revision_once_per_candidate(self):
        from portman_v10.infrastructure.preview_codec import encode_preview

        _uploaded, _job, preview = self._ready_preview()
        first = preview.items[0]
        second = replace(first, candidate_id="batch-second")
        self.store.replace_import_preview_items(preview.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(first, second))))
        preview = self.workflow.get_import_preview(preview.import_id)
        decisions = tuple(ConflictDecision(item.candidate_id, "ignore", candidate_revision=item.revision)
                          for item in preview.items)
        updated = self.workflow.resolve_import_items(preview.import_id, decisions, preview.revision)
        self.assertEqual(updated.revision, preview.revision + 2)
        self.assertEqual({item.candidate_id for item in updated.decisions}, {item.candidate_id for item in decisions})

        repeated = self.workflow.resolve_import_items(preview.import_id, decisions, preview.revision)
        self.assertEqual(repeated.revision, updated.revision)
        conflicting = (decisions[0], replace(decisions[1], decision="accept"))
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.resolve_import_items(preview.import_id, conflicting, preview.revision)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

        current = self.workflow.get_import_preview(preview.import_id)
        self.assertEqual(tuple(item.candidate_id for item in current.decisions),
                         tuple(item.candidate_id for item in updated.decisions))

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput(
            "comdirect Giro", "cash", "checking", "comdirect", "EUR",
            identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),),
        ), None)
        self.depot = self.store.save_account(AccountInput(
            "comdirect Depot", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),),
        ), None)
        self.instrument = self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(lambda: self.workflow.close())

    def _upload(self, text=COMDIRECT_BUY, name="comdirect.pdf"):
        return self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))

    def test_workflow_exposes_audit_export_and_recurrence_contracts(self):
        audit = self.workflow.list_audit_changes(entity_type="account", entity_id=self.cash.account_id)
        self.assertEqual(audit.items[0].operation, "create")
        exported = self.workflow.export_transactions(Search(), "json")
        self.assertEqual(exported.row_count, 0)
        balances = self.workflow.export_balances(date(2026, 12, 31), "csv")
        self.assertIn("as_of,account_id", balances.content)
        self.assertEqual(self.workflow.suggest_recurring(date(2026, 12, 31)), ())

    def test_target_closed_value_date_is_a_nonblocking_preview_warning(self):
        source = COMDIRECT_BUY.replace("Valuta 01.07.2026", "Valuta 04.07.2026")
        _, job, preview = self._ready_preview(source, "weekend-value-date.pdf")
        self.assertEqual(job.state, "needs_review")
        self.assertTrue(any(issue.code == "BANKING_NON_BUSINESS_DAY" and "Wochenende" in issue.message for issue in preview.items[0].warnings))

    def test_imported_counterparty_and_purpose_keep_field_evidence_and_support_search(self):
        from portman_v10.application.contracts import CashFlowCategoryInput, CashFlowCategoryRuleInput
        category = self.store.save_cash_flow_category(CashFlowCategoryInput("Regelvorschlag", None))
        rule = self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput("Beispiel GmbH", category.category_id))
        _, job, preview = self._ready_preview(name="structured-party-purpose.pdf")
        from dataclasses import replace
        item = replace(
            preview.items[0], counterparty="Beispiel GmbH", purpose="Sparplan",
            counterparty_evidence_ids=("counterparty-evidence",), purpose_evidence_ids=("purpose-evidence",),
            source_evidence=(PreviewEvidence("counterparty-evidence", 1, "counterparty", "Beispiel GmbH", "page 1"),
                             PreviewEvidence("purpose-evidence", 1, "purpose", "Sparplan", "page 1")),
        )
        from portman_v10.infrastructure.preview_codec import encode_preview
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        updated = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(updated.items[0].counterparty_evidence_ids, ("counterparty-evidence",))
        report = self.workflow.commit_import(CommitImport(job.import_id, updated.revision, "structured-party-purpose"))
        event_id = report.created_event_ids[0]
        summary = self.workflow.get_transaction(event_id).summary
        self.assertEqual((summary.counterparty, summary.purpose), ("Beispiel GmbH", "Sparplan"))
        self.assertEqual(summary.counterparty_evidence_ids, ("counterparty-evidence",))
        self.assertEqual((summary.category_id, summary.category_source, summary.category_rule_id),
                         (category.category_id, "rule", rule.rule_id))
        result = self.workflow.search_transactions(Search(counterparty="Beispiel", purpose="Sparplan"))
        self.assertEqual(tuple(row.event_id for row in result.items), (event_id,))
        connection = self.store.connect()
        try:
            self.assertEqual(json.loads(connection.execute(
                "SELECT source_evidence_ids_json FROM import_contributions WHERE import_id=? AND field_name='counterparty'",
                (job.import_id,),
            ).fetchone()[0]), ["counterparty-evidence"])
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM event_category_assignments WHERE import_id=? AND rule_id=?",
                (job.import_id, rule.rule_id),
            ).fetchone()[0], 1)
        finally:
            connection.close()
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-category-import"))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM event_category_assignments WHERE import_id=?", (job.import_id,),
            ).fetchone()[0], 0)
        finally:
            connection.close()

    def test_parser_adapter_maps_structured_party_fields_and_resolvable_evidence(self):
        from decimal import Decimal
        from unittest.mock import Mock, patch
        from portman_parsers.api import (
            CashMovement, CashMovementType, CashStatus, Evidence, FinancialEvent, ParsedDocument, PdfDocument, PdfPage,
        )
        from portman_parsers.api.detection import Detection

        document_id = "structured-parser-document"
        event_id = "structured-parser-event"
        counterparty_evidence = Evidence("party-source", document_id, 1, "counterparty", "Stadtwerke Nord", "page 1")
        purpose_evidence = Evidence("purpose-source", document_id, 1, "purpose", "Abschlag Juli", "page 1")
        movement_evidence = Evidence("cash-source", document_id, 1, "cash_movement", "+50,00 EUR", "page 1")
        event = FinancialEvent(
            event_id, document_id, "DIVIDEND", date(2026, 7, 1),
            cash_movements=(CashMovement(
                "cash-1", event_id, Decimal("50.00"), "EUR", CashStatus.ACTUAL,
                account_ref="DE00000000000000000001", evidence_ids=("cash-source",),
                movement_type=CashMovementType.DIVIDEND_CREDIT,
            ),),
            evidence_ids=("party-source", "purpose-source", "cash-source"),
            counterparty="Stadtwerke Nord", counterparty_evidence_ids=("party-source",),
            purpose="Abschlag Juli", purpose_evidence_ids=("purpose-source",),
        )
        parsed = ParsedDocument(
            "structured-parser-result", document_id, "user.comdirect-ertraege", "0.8.0", "dividendengutschrift",
            events=(event,), evidence=(counterparty_evidence, purpose_evidence, movement_evidence),
        )
        registry = Mock()
        registry.select.return_value = Detection(
            "user.comdirect-ertraege", "0.8.0", "dividendengutschrift", "comdirect dividend credit", Decimal("1"), "test DTO",
        )
        registry.parse.return_value = parsed
        adapter = PortmanParserAdapter(self.store)
        adapter.registry = registry
        extracted = PdfDocument(document_id, "sha256:test", (PdfPage(1, "synthetic input"),), "synthetic.pdf")
        with patch("portman_v10.infrastructure.parser_adapter.extract_pdf", return_value=extracted):
            _document, candidates, _warnings = adapter.parse_path(document_id, "synthetic.pdf", "synthetic.pdf")

        item = candidates[0]
        self.assertEqual((item.counterparty, item.purpose), ("Stadtwerke Nord", "Abschlag Juli"))
        self.assertEqual(item.counterparty_evidence_ids, ("party-source",))
        self.assertEqual(item.purpose_evidence_ids, ("purpose-source",))
        evidence = {value.evidence_id: value for value in item.source_evidence}
        self.assertEqual(evidence["party-source"].excerpt, "Stadtwerke Nord")
        self.assertEqual(evidence["purpose-source"].excerpt, "Abschlag Juli")

    def test_parser_adapter_blocks_unknown_cash_status_separately_from_expected(self):
        """Parser 0.11 (Auftrag 4.23): UNKNOWN ist weder Buchung noch die bei Zweitbelegen tolerierte Erwartung."""
        from decimal import Decimal
        from unittest.mock import Mock, patch
        from portman_parsers.api import CashMovement, CashMovementType, CashStatus, Evidence, FinancialEvent, ParsedDocument, PdfDocument, PdfPage
        from portman_parsers.api.detection import Detection

        codes = {}
        for status in (CashStatus.ACTUAL, CashStatus.EXPECTED, CashStatus.UNKNOWN):
            document_id = f"cash-status-{status.value}"
            event_id = f"{document_id}-event"
            event = FinancialEvent(
                event_id, document_id, "DIVIDEND", date(2026, 7, 1),
                cash_movements=(CashMovement("cash-1", event_id, Decimal("50.00"), "EUR", status,
                                             account_ref="DE00000000000000000001", evidence_ids=("cash-source",),
                                             movement_type=CashMovementType.DIVIDEND_CREDIT),),
                evidence_ids=("cash-source",),
            )
            parsed = ParsedDocument(f"{document_id}-result", document_id, "user.comdirect-ertraege", "0.8.0", "dividendengutschrift",
                                    events=(event,), evidence=(Evidence("cash-source", document_id, 1, "cash_movement", "+50,00 EUR", "page 1"),))
            registry = Mock()
            registry.select.return_value = Detection("user.comdirect-ertraege", "0.8.0", "dividendengutschrift", "synthetic", Decimal("1"), "test DTO")
            registry.parse.return_value = parsed
            adapter = PortmanParserAdapter(self.store)
            adapter.registry = registry
            extracted = PdfDocument(document_id, "sha256:test", (PdfPage(1, "synthetic input"),), "synthetic.pdf")
            with patch("portman_v10.infrastructure.parser_adapter.extract_pdf", return_value=extracted):
                _document, candidates, _warnings = adapter.parse_path(document_id, "synthetic.pdf", "synthetic.pdf")
            item = candidates[0]
            self.assertEqual(item.movements[0].status, status.value)
            codes[status] = set(item.missing_codes)

        self.assertFalse({"CASH_EXPECTED_ONLY", "CASH_STATUS_UNKNOWN"} & codes[CashStatus.ACTUAL])
        self.assertIn("CASH_EXPECTED_ONLY", codes[CashStatus.EXPECTED])
        self.assertNotIn("CASH_STATUS_UNKNOWN", codes[CashStatus.EXPECTED])
        self.assertIn("CASH_STATUS_UNKNOWN", codes[CashStatus.UNKNOWN])
        self.assertNotIn("CASH_EXPECTED_ONLY", codes[CashStatus.UNKNOWN])

    def test_parser_adapter_preserves_structured_exchange_rate_and_evidence_without_movement(self):
        from decimal import Decimal
        from unittest.mock import Mock, patch
        from portman_parsers.api import Evidence, ExchangeRate, FinancialEvent, ParsedDocument, PdfDocument, PdfPage, SecurityTrade
        from portman_parsers.api.detection import Detection
        from portman_v10.infrastructure.ecb_rates import EcbRateCheck

        document_id = "exchange-rate-parser-document"
        event_id = "exchange-rate-parser-event"
        rate_evidence = Evidence("rate-source", document_id, 1, "exchange_rate", "1 EUR = 1.08 USD", "page 1")
        rate = ExchangeRate("rate-id", event_id, Decimal("1.08"), "EUR", "USD", date(2026, 7, 1), "printed", ("rate-source",))
        wkn_evidence = Evidence("wkn-source", document_id, 1, "security_wkn", "WKN 847451", "page 1")
        trade = SecurityTrade("trade-id", event_id, "BUY", exchange_rate=Decimal("1.08"),
                              wkn="847451", price_currency="EUR", settlement_currency="USD", evidence_ids=("wkn-source",))
        event = FinancialEvent(event_id, document_id, "TRADE", date(2026, 7, 1), trades=(trade,), exchange_rates=(rate,))
        parsed = ParsedDocument(
            "exchange-rate-parser-result", document_id, "user.comdirect-ertraege", "0.8.1", "wertpapierkauf",
            events=(event,), evidence=(rate_evidence, wkn_evidence),
        )
        registry = Mock()
        registry.select.return_value = Detection(
            "user.comdirect-ertraege", "0.8.1", "wertpapierkauf", "synthetic trade", Decimal("1"), "test DTO",
        )
        registry.parse.return_value = parsed
        rate_cache = Mock()
        rate_cache.compare.return_value = EcbRateCheck("deviation")
        adapter = PortmanParserAdapter(self.store, ecb_rate_cache=rate_cache)
        adapter.registry = registry
        extracted = PdfDocument(document_id, "sha256:test", (PdfPage(1, "synthetic input"),), "synthetic.pdf")
        with patch("portman_v10.infrastructure.parser_adapter.extract_pdf", return_value=extracted):
            _document, candidates, _warnings = adapter.parse_path(document_id, "synthetic.pdf", "synthetic.pdf")

        item = candidates[0]
        self.assertEqual(dict(item.references)["security_wkn"], "847451")
        mapped = [component for component in item.components if component.category == "exchange_rate"]
        self.assertEqual(len(mapped), 1)
        self.assertEqual((mapped[0].amount.text, mapped[0].rate_base_currency, mapped[0].rate_quote_currency),
                         ("1.08", "EUR", "USD"))
        self.assertEqual((mapped[0].rate_as_of, mapped[0].rate_type, mapped[0].source_evidence_ids),
                         (date(2026, 7, 1), "printed", ("rate-source",)))
        self.assertEqual(mapped[0].effect, "printed_detail")
        self.assertFalse(mapped[0].counts_as_movement)
        self.assertEqual(item.source_evidence[0].evidence_id, "rate-source")
        self.assertTrue(any(warning.code == "EXCHANGE_RATE_DEVIATION" for warning in item.warnings))
        rate_cache.compare.assert_called_once_with("EUR", "USD", date(2026, 7, 1), Decimal("1.08"))

    def test_same_reference_merges_matching_party_and_purpose_with_all_field_evidence(self):
        from dataclasses import replace

        _uploaded, _job, preview = self._ready_preview(name="same-reference-base.pdf")
        base = preview.items[0]

        def candidate(document_id, counterparty_id, purpose_id):
            return replace(
                base, candidate_id=f"{document_id}:event", document_id=document_id, document_name=f"{document_id}.pdf",
                references=tuple((key, value) for key, value in base.references if key not in {"bank_reference", "bank_reference_status"})
                + (("bank_reference", "REF-COALESCE-001"), ("bank_reference_status", "RECOGNIZED")),
                counterparty="Beispiel GmbH", purpose="Sparplan A",
                counterparty_evidence_ids=(counterparty_id,), purpose_evidence_ids=(purpose_id,),
                source_evidence=base.source_evidence + (
                    PreviewEvidence(counterparty_id, 1, "counterparty", "Beispiel GmbH", f"{document_id}:page-1"),
                    PreviewEvidence(purpose_id, 1, "purpose", "Sparplan A", f"{document_id}:page-1"),
                ),
            )

        first = candidate("same-reference-a", "party-a", "purpose-a")
        second = candidate("same-reference-b", "party-b", "purpose-b")
        third = replace(
            candidate("same-reference-c", "party-c", "purpose-c"),
            counterparty=None, counterparty_evidence_ids=(),
            source_evidence=base.source_evidence + (
                PreviewEvidence("purpose-c", 1, "purpose", "Sparplan A", "same-reference-c:page-1"),
            ),
        )
        merged, = self.workflow._classify_candidates((first, second, third))
        self.assertEqual((merged.counterparty, merged.purpose), ("Beispiel GmbH", "Sparplan A"))
        self.assertEqual(merged.counterparty_evidence_ids, ("party-a", "party-b"))
        self.assertEqual(merged.purpose_evidence_ids, ("purpose-a", "purpose-b", "purpose-c"))
        self.assertEqual({value.evidence_id for value in merged.source_evidence},
                         {value.evidence_id for value in (*first.source_evidence, *second.source_evidence, *third.source_evidence)})

    def test_same_reference_with_conflicting_party_or_purpose_does_not_merge(self):
        from dataclasses import replace

        _uploaded, _job, preview = self._ready_preview(name="conflicting-reference-base.pdf")
        base = preview.items[0]

        def candidate(document_id, counterparty, purpose):
            counterparty_id = f"party-{document_id}"
            purpose_id = f"purpose-{document_id}"
            return replace(
                base, candidate_id=f"{document_id}:event", document_id=document_id, document_name=f"{document_id}.pdf",
                references=tuple((key, value) for key, value in base.references if key not in {"bank_reference", "bank_reference_status"})
                + (("bank_reference", "REF-CONFLICT-001"), ("bank_reference_status", "RECOGNIZED")),
                counterparty=counterparty, purpose=purpose,
                counterparty_evidence_ids=(counterparty_id,), purpose_evidence_ids=(purpose_id,),
                source_evidence=base.source_evidence + (
                    PreviewEvidence(counterparty_id, 1, "counterparty", counterparty, f"{document_id}:page-1"),
                    PreviewEvidence(purpose_id, 1, "purpose", purpose, f"{document_id}:page-1"),
                ),
            )

        for values, expected_field in (
            (("Beispiel GmbH", "Zahlung A", "Andere GmbH", "Zahlung A"), "Gegenpartei"),
            (("Beispiel GmbH", "Zahlung A", "Beispiel GmbH", "Zahlung B"), "Verwendungszweck"),
        ):
            with self.subTest(field=expected_field):
                first = candidate("conflict-a", values[0], values[1])
                second = candidate("conflict-b", values[2], values[3])
                results = self.workflow._classify_candidates((first, second))
                self.assertEqual(len(results), 2)
                conflict = next(value for value in results if value.candidate_id == second.candidate_id)
                self.assertTrue(any(value.code == ErrorCode.SOURCE_CONFLICT and expected_field in value.message
                                    for value in conflict.conflicts))
    def _ready_preview(self, text=COMDIRECT_BUY, name="comdirect.pdf"):
        uploaded = self._upload(text, name)
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(len(preview.items), 1)
        item = preview.items[0]
        from dataclasses import replace
        candidate = replace(item, review_status="complete_candidate", missing_fields=(), disposition="unclassified",
                            movements=tuple(replace(value, account_assignment="exact_identifier") for value in item.movements))
        from portman_v10.infrastructure.preview_codec import encode_preview
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(candidate,))))
        preview = self.workflow.get_import_preview(job.import_id)
        decision = ConflictDecision(candidate.candidate_id, "accept", candidate_revision=candidate.revision)
        updated = self.workflow.resolve_import_item(job.import_id, decision, preview.revision)
        item = updated.items[0]
        return uploaded, job, updated

    def test_trade_quantity_and_lot_count_from_trade_date_while_cash_keeps_value_date(self):
        # Bankreports zählen gekaufte Stücke ab dem Handelstag; die Valuta gilt nur für die Geldbuchung.
        source = COMDIRECT_BUY.replace("Wertpapierkauf\n", "Wertpapierkauf\nGeschäftstag : 29.06.2026\n")
        _, job, preview = self._ready_preview(source, "trade-date-buy.pdf")
        dates = {movement.movement_type: (movement.date, movement.date_meaning) for movement in preview.items[0].movements}
        self.assertEqual(dates["quantity"], (date(2026, 6, 29), "trade_date"))
        self.assertEqual(dates["cash"][0], date(2026, 7, 1))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "trade-date-buy"))
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            quantity_date = connection.execute("SELECT effective_date FROM positions WHERE instrument_id=?",
                                               (self.instrument.instrument_id,)).fetchone()[0]
            acquired_on = connection.execute("SELECT acquired_on FROM acquisition_lots WHERE instrument_id=?",
                                             (self.instrument.instrument_id,)).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual((quantity_date, acquired_on), ("2026-06-29", "2026-06-29"))

    def test_import_review_state_matches_explicit_acceptance_commit(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        uploaded = self._upload(COMDIRECT_BUY, "review-state-commit.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        parsed = preview.items[0]
        candidate = replace(
            parsed, review_status="complete_candidate", missing_fields=(), missing_codes=(), disposition="unclassified",
            movements=tuple(replace(movement, account_assignment="exact_identifier") for movement in parsed.movements),
        )
        self.store.replace_import_preview_items(
            job.import_id, preview.revision, encode_preview(replace(preview, items=(candidate,))),
        )
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        before = self.workflow.get_import_review_state(job.import_id)
        # V10-117: Eine vollständige Kaufabrechnung ohne Reportzeile wird automatisch offen abgelegt;
        # die ausdrückliche Buchung bleibt als Einzelentscheidung möglich.
        self.assertTrue(before.commit_ready)
        self.assertEqual((before.items[0].automatic_action, before.items[0].bulk_acceptable), ("park", False))
        self.assertEqual(before.items[0].allowed_actions, ("ignore", "park", "accept"))
        accepted = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision,
        )
        after = self.workflow.get_import_review_state(job.import_id)
        self.assertTrue(after.commit_ready)
        self.assertEqual((after.items[0].decision, after.items[0].group), ("accept", "done"))
        committed = self.workflow.commit_import(CommitImport(job.import_id, accepted.revision, "review-state-commit"))
        self.assertEqual(len(committed.created_event_ids), 1)

    def test_dividend_reversal_links_original_and_actual_debit_without_booking_or_index_changes(self):
        from portman_v10.application.contracts import PreviewEvidence, PreviewMovement
        from portman_v10.infrastructure.preview_codec import encode_preview

        booking_day = date(2026, 6, 8)
        debit_day = date(2026, 6, 13)
        original_id, debit_id = "dividend-original", "dividend-actual-debit"
        with self.store.transaction() as connection:
            source_import_id = uuid4().hex
            connection.execute(
                "INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES(?,?,'committed',1)",
                (source_import_id, "2026-06-01T00:00:00+00:00"),
            )
        self.store.save_event(PersistedEventInput(
            EventInput(original_id, "DIVIDEND", booking_day, value_date=booking_day),
            (PositionInput("dividend-original-cash", self.cash.account_id, booking_day,
                           currency="EUR", amount=ExactValue("4.25")),),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput(debit_id, "CASH_BOOKING", debit_day, value_date=debit_day),
            (PositionInput("dividend-reversal-cash", self.cash.account_id, debit_day,
                           currency="EUR", amount=ExactValue("-5")),),
        ))
        with self.store.transaction() as connection:
            connection.execute("UPDATE events SET bank_reference=?,reference_context=? WHERE event_id=?",
                               ("ORIGINAL-12345", self.cash.account_id, original_id))
            connection.execute(
                "INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                (original_id, source_import_id, self.depot.account_id, self.instrument.instrument_id),
            )
        _, job, preview = self._ready_preview(name="dividend-reversal.pdf")
        item = preview.items[0]
        reversal = replace(
            item, plugin_id="user.comdirect-ertraege", handler_id="dividendengutschrift", kind="REVERSAL",
            review_status="needs_review", disposition="unclassified", missing_fields=(), missing_codes=(),
            instrument_ids=(self.instrument.instrument_id,),
            movements=(PreviewMovement("cash", ExactValue("-4.25"), "EUR", account_id=self.cash.account_id,
                                      date=debit_day, status="ACTUAL", direction="debit", account_assignment="exact_identifier"),),
            references=(("reversal_original_reference", "ORIGINAL-12345"),
                        ("reversal_original_booking_date", booking_day.isoformat()),
                        ("reversal_original_value_date", booking_day.isoformat())),
            source_evidence=(PreviewEvidence("original-ref", 1, "reversal_original_reference", "ORIGINAL-12345", "page 1"),),
        )
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(reversal,))))
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        targets = self.workflow.list_dividend_reversal_targets(job.import_id, item.candidate_id)
        self.assertEqual(len(targets), 1)
        self.assertEqual((targets[0].original_event_id, targets[0].cash_event_id, targets[0].cash_amount),
                         (original_id, debit_id, ExactValue("-5")))
        before_index = self.workflow.get_overview(debit_day, (self.cash.account_id,))
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertEqual(review.items[0].allowed_actions, ("ignore", "link"))
        self.assertEqual(review.items[0].blocker_code, "REVERSAL_LINK_REQUIRED")
        self.assertFalse(review.commit_ready)
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "dividend-reversal-unlinked"))
        linked = self.workflow.resolve_import_item(
            job.import_id,
            ConflictDecision(item.candidate_id, "link", target_id=original_id, related_event_id=debit_id,
                             candidate_revision=item.revision),
            preview.revision,
        )
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        report = self.workflow.commit_import(CommitImport(job.import_id, linked.revision, "dividend-reversal-commit"))
        self.assertEqual(report.created_event_ids, ())
        self.assertEqual(set(report.linked_event_ids), {original_id, debit_id})
        self.assertEqual(self.store.dividend_reversal_targets(item), ())
        after_index = self.workflow.get_overview(debit_day, (self.cash.account_id,))
        self.assertEqual(before_index.lines, after_index.lines)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM positions WHERE event_id IN (?,?)",
                                                (original_id, debit_id)).fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT count(*) FROM dividend_reversal_links WHERE import_id=?",
                                                (job.import_id,)).fetchone()[0], 1)
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM event_documents WHERE document_id=? AND event_id IN (?,?) AND source_role='correction'",
                (item.document_id, original_id, debit_id),
            ).fetchone()[0], 2)
        finally:
            connection.close()
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "dividend-reversal-rollback"))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events WHERE event_id IN (?,?)",
                                                (original_id, debit_id)).fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT count(*) FROM dividend_reversal_links WHERE import_id=?",
                                                (job.import_id,)).fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM event_documents WHERE document_id=? AND event_id IN (?,?) AND source_role='correction'",
                                                (item.document_id, original_id, debit_id)).fetchone()[0], 0)
        finally:
            connection.close()

    def _reversal_fixture_event(self, event_id, kind, day, amount, attributed=True):
        self.store.save_event(PersistedEventInput(
            EventInput(event_id, kind, day, value_date=day),
            (PositionInput(f"{event_id}-cash", self.cash.account_id, day, currency="EUR", amount=ExactValue(amount)),),
        ))
        if attributed:
            with self.store.transaction() as connection:
                import_id = connection.execute("SELECT import_id FROM imports LIMIT 1").fetchone()[0]
                connection.execute(
                    "INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,NULL,?)",
                    (event_id, import_id, self.instrument.instrument_id))

    def _reversal_without_reference(self, name, references=()):
        from portman_v10.application.contracts import PreviewMovement
        from portman_v10.infrastructure.preview_codec import encode_preview

        _, job, preview = self._ready_preview(name=name)
        reversal = replace(
            preview.items[0], plugin_id="user.comdirect-ertraege", handler_id="dividendengutschrift", kind="REVERSAL",
            review_status="needs_review", disposition="unclassified", missing_fields=(), missing_codes=(),
            instrument_ids=(self.instrument.instrument_id,),
            movements=(PreviewMovement("cash", ExactValue("-6.96"), "EUR", account_id=self.cash.account_id,
                                      date=date(2022, 6, 13), status="ACTUAL", direction="debit", account_assignment="exact_identifier"),),
            references=(("bank_reference", "STORNO-REF"), ("bank_reference_status", "RECOGNIZED"), *references),
            source_evidence=(),
        )
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(reversal,))))
        return job, self.workflow.get_import_preview(job.import_id).items[0]

    def test_partial_reversals_with_reference_end_when_the_credit_is_used_up(self):
        """V10-447: Teilstorno über 4 und 6 auf eine Gutschrift von 10; danach ist nichts mehr stornierbar."""
        from portman_v10.application.contracts import PreviewEvidence

        self._ready_preview(name="partial-seed.pdf")
        self._reversal_fixture_event("teil-original", "DIVIDEND", date(2022, 6, 13), "10")
        with self.store.transaction() as connection:
            connection.execute("UPDATE events SET bank_reference='ORIGINAL-1',reference_context=? WHERE event_id='teil-original'", (self.cash.account_id,))
        for number, amount in ((1, "-4"), (2, "-6"), (3, "-1")):
            debit = f"teil-{number}"
            self._reversal_fixture_event(debit, "CASH_BOOKING", date(2022, 6, 14), amount, attributed=False)
            with self.store.transaction() as connection:
                connection.execute("UPDATE events SET bank_reference=?,reference_context=? WHERE event_id=?", (f"STORNO-{number}", self.cash.account_id, debit))
            job, item = self._reversal_without_reference(f"partial-{number}.pdf", (("reversal_original_reference", "ORIGINAL-1"),))
            item = replace(item, source_evidence=(PreviewEvidence("ref", 1, "reversal_original_reference", "ORIGINAL-1", "page 1"),),
                           references=tuple((key, f"STORNO-{number}" if key == "bank_reference" else value) for key, value in item.references))
            targets = self.store.dividend_reversal_targets(item)
            self.assertEqual([value.cash_event_id for value in targets], [debit] if number < 3 else [], number)
            if targets:
                with self.store.transaction() as connection:
                    connection.execute("INSERT INTO dividend_reversal_links(link_id,import_id,candidate_id,document_id,original_event_id,cash_event_id,"
                                       "source_evidence_ids_json,created_at) VALUES(?,?,?,?,'teil-original',?,'[]','2022-06-15')",
                                       (debit, job.import_id, item.candidate_id, item.document_id, debit))

    def test_partial_reversal_offers_the_debit_of_its_own_amount(self):
        """V10-447: Teilstorno 4 von 10; eine fremde Belastung über 10 daneben verdrängt die richtige nicht."""
        from portman_v10.application.contracts import PreviewEvidence

        self._ready_preview(name="partial-choice-seed.pdf")
        self._reversal_fixture_event("wahl-original", "DIVIDEND", date(2022, 6, 13), "10")
        with self.store.transaction() as connection:
            connection.execute("UPDATE events SET bank_reference='ORIGINAL-2',reference_context=? WHERE event_id='wahl-original'", (self.cash.account_id,))
        for debit, amount in (("wahl-4", "-4"), ("wahl-fremd", "-10")):
            self._reversal_fixture_event(debit, "CASH_BOOKING", date(2022, 6, 14), amount, attributed=False)

        def receipt(name, amount):
            job, item = self._reversal_without_reference(name, (("reversal_original_reference", "ORIGINAL-2"),))
            return job, replace(item, movements=(replace(item.movements[0], amount=ExactValue(amount)),),
                                source_evidence=(PreviewEvidence("ref", 1, "reversal_original_reference", "ORIGINAL-2", "page 1"),),
                                references=tuple(value for value in item.references if not value[0].startswith("bank_reference")))

        def offered(item):
            return [value.cash_event_id for value in self.store.dividend_reversal_targets(item)]
        job, item = receipt("partial-choice-1.pdf", "-4")
        self.assertEqual(offered(item), ["wahl-4"])
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO dividend_reversal_links(link_id,import_id,candidate_id,document_id,original_event_id,cash_event_id,"
                               "source_evidence_ids_json,created_at) VALUES('wahl',?,?,?,'wahl-original','wahl-4','[]','2022-06-15')",
                               (job.import_id, item.candidate_id, item.document_id))
        _job, rest = receipt("partial-choice-2.pdf", "-6")
        self.assertEqual(offered(rest), [], "10 passt nicht mehr in den offenen Rest von 6")
        self._reversal_fixture_event("wahl-6", "CASH_BOOKING", date(2022, 6, 14), "-6", attributed=False)
        self.assertEqual(offered(rest), ["wahl-6"])

    def test_dividend_reversal_without_original_reference_matches_by_instrument_amount_and_date(self):
        """V10-122: Storno ohne Ursprungsreferenz: Gutschrift und Belastung über genau den Stornobetrag; Neuabrechnung bleibt außen vor."""
        self._ready_preview(name="reversal-seed.pdf")
        self._reversal_fixture_event("fres-original", "DIVIDEND", date(2022, 6, 13), "6.96")
        self._reversal_fixture_event("fres-debit", "CASH_BOOKING", date(2022, 6, 14), "-6.96", attributed=False)
        self._reversal_fixture_event("fres-rebooking", "DIVIDEND", date(2022, 6, 14), "9.46")
        self._reversal_fixture_event("other-debit", "CASH_BOOKING", date(2022, 6, 14), "-5", attributed=False)
        self._reversal_fixture_event("fres-old", "DIVIDEND", date(2022, 3, 1), "6.96")
        job, item = self._reversal_without_reference("reversal-no-ref.pdf")
        targets = self.workflow.list_dividend_reversal_targets(job.import_id, item.candidate_id)
        self.assertEqual([(value.original_event_id, value.cash_event_id) for value in targets], [("fres-original", "fres-debit")])
        self.assertIn("Ohne Ursprungsreferenz", targets[0].match_reason)
        self.assertEqual(self.workflow.get_import_review_state(job.import_id).items[0].allowed_actions, ("ignore", "link"))
        linked = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(item.candidate_id, "link", target_id="fres-original", related_event_id="fres-debit",
                                            candidate_revision=item.revision), self.workflow.get_import_preview(job.import_id).revision)
        report = self.workflow.commit_import(CommitImport(job.import_id, linked.revision, "reversal-no-ref"))
        self.assertEqual(set(report.linked_event_ids), {"fres-original", "fres-debit"})

        # Bereits stornierte Gutschrift steht für einen weiteren Storno nicht mehr zur Wahl.
        second_job, second = self._reversal_without_reference("reversal-no-ref-again.pdf")
        self.assertEqual(self.workflow.list_dividend_reversal_targets(second_job.import_id, second.candidate_id), ())

    def test_dividend_reversal_without_reference_offers_choice_and_respects_document_date(self):
        """V10-122: Zwei gleich hohe Gutschriften → Auswahl; ein belegtes Ursprungsdatum (Parser) grenzt ein."""
        self._ready_preview(name="reversal-seed-2.pdf")
        self._reversal_fixture_event("twin-a", "DIVIDEND", date(2022, 6, 12), "6.96")
        self._reversal_fixture_event("twin-b", "DIVIDEND", date(2022, 6, 13), "6.96")
        self._reversal_fixture_event("twin-debit", "CASH_BOOKING", date(2022, 6, 14), "-6.96", attributed=False)
        self._reversal_fixture_event("foreign", "DIVIDEND", date(2022, 6, 13), "6.96", attributed=False)
        job, item = self._reversal_without_reference("reversal-twins.pdf")
        self.assertEqual(sorted(value.original_event_id for value in
                                self.workflow.list_dividend_reversal_targets(job.import_id, item.candidate_id)), ["twin-a", "twin-b"])
        dated_job, dated = self._reversal_without_reference("reversal-dated.pdf", (("reversal_original_booking_date", "2022-06-13"),))
        self.assertEqual([value.original_event_id for value in
                          self.workflow.list_dividend_reversal_targets(dated_job.import_id, dated.candidate_id)], ["twin-b"])
        business_job, business = self._reversal_without_reference(
            "reversal-business-date.pdf", (("reversal_original_business_date", "2022-06-13"),))
        self.assertEqual([value.original_event_id for value in
                          self.workflow.list_dividend_reversal_targets(business_job.import_id, business.candidate_id)], ["twin-b"],
                         "Geschäftstag 13.06.: Gutschrift vom 12.06. liegt davor")

    def test_reversal_names_original_credit_pending_in_same_import(self):
        """Original liegt im selben Import und wird erst beim Übernehmen zur Dividende: Meldung nennt den Ablauf."""
        from portman_v10.application.contracts import PreviewMovement
        from portman_v10.infrastructure.preview_codec import encode_preview

        self._ready_preview(name="pending-seed.pdf")
        self._reversal_fixture_event("report-credit", "CASH_BOOKING", date(2022, 6, 13), "6.96")
        job, reversal = self._reversal_without_reference("pending-reversal.pdf")
        preview = self.workflow.get_import_preview(job.import_id)

        def credit(amount):
            return replace(
                reversal, candidate_id=f"{job.import_id}:credit-{amount}", kind="DIVIDEND", document_name="Gutschrift-synthetisch.pdf",
                conflicts=(Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Zweitbeleg", f"{job.import_id}:credit-{amount}", "report-credit"),),
                movements=(PreviewMovement("cash", ExactValue(amount), "EUR", account_id=self.cash.account_id, date=date(2022, 6, 13),
                                          status="ACTUAL", direction="credit", account_assignment="exact_identifier"),),
            )

        def late(amount):
            value = credit(amount)
            return replace(value, movements=(replace(value.movements[0], date=date(2022, 7, 30)),))

        for amount, expected, build in (("6.96", "liegt in diesem Import (Gutschrift-synthetisch.pdf)", credit),
                                        ("9.46", "Keine passende Originalgutschrift", credit),
                                        ("6.96", "Keine passende Originalgutschrift", late)):
            self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                    encode_preview(replace(preview, items=(reversal, build(amount)))))
            preview = self.workflow.get_import_preview(job.import_id)
            review = next(value for value in self.workflow.get_import_review_state(job.import_id).items
                          if value.candidate_id == reversal.candidate_id)
            self.assertEqual(review.blocker_code, "REVERSAL_TARGETS_MISSING")
            self.assertIn(expected, review.blocker_message)
            self.assertNotIn("link", review.allowed_actions)
        # Eine bereits ignorierte Gutschrift wird nicht als Original genannt.
        from types import SimpleNamespace
        current = replace(preview, items=(reversal, credit("6.96")))
        ignored = SimpleNamespace(candidate_id=credit("6.96").candidate_id, decision=SimpleNamespace(decision="ignore"))
        self.assertEqual(self.workflow.pending_reversal_original(current, reversal), "Gutschrift-synthetisch.pdf")
        self.assertIsNone(self.workflow.pending_reversal_original(replace(current, decisions=(ignored,)), reversal))

    def test_dividend_reversal_without_matching_original_or_debit_cannot_be_linked(self):
        from portman_v10.application.contracts import PreviewEvidence, PreviewMovement
        from portman_v10.infrastructure.preview_codec import encode_preview

        _, job, preview = self._ready_preview(name="dividend-reversal-no-target.pdf")
        item = preview.items[0]
        reversal = replace(
            item, plugin_id="user.comdirect-ertraege", handler_id="dividendengutschrift", kind="REVERSAL",
            review_status="needs_review", disposition="unclassified", missing_fields=(), missing_codes=(),
            instrument_ids=(self.instrument.instrument_id,),
            movements=(PreviewMovement("cash", ExactValue("-4.25"), "EUR", account_id=self.cash.account_id,
                                      date=date(2026, 6, 13), status="ACTUAL", direction="debit", account_assignment="exact_identifier"),),
            references=(("reversal_original_reference", "MISSING-ORIGINAL"),),
            source_evidence=(PreviewEvidence("missing-original-ref", 1, "reversal_original_reference", "MISSING-ORIGINAL", "page 1"),),
        )
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(reversal,))))
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertEqual(self.workflow.list_dividend_reversal_targets(job.import_id, item.candidate_id), ())
        review_state = self.workflow.get_import_review_state(job.import_id)
        review = review_state.items[0]
        self.assertNotIn("link", review.allowed_actions)
        self.assertEqual(review.blocker_code, "REVERSAL_TARGETS_MISSING")
        self.assertFalse(review_state.commit_ready)
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "dividend-reversal-no-target"))
        with self.assertRaises(ApplicationError) as error:
            self.workflow.resolve_import_item(
                job.import_id,
                ConflictDecision(item.candidate_id, "link", target_id="missing-original", related_event_id="missing-debit",
                                 candidate_revision=item.revision),
                preview.revision,
            )
        self.assertEqual(error.exception.code, ErrorCode.SOURCE_CONFLICT)
    def test_review_hides_link_action_when_incomplete_candidate_has_no_valid_link_target(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        uploaded = self._upload(COMDIRECT_BUY, "review-invalid-link-target.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        blocked = replace(item, review_status="needs_review", missing_fields=("fehlende Testangabe",),
                          missing_codes=("UNKNOWN",),
                          conflicts=(Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Testkonflikt", item.candidate_id, "missing-event"),))
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(blocked,))))
        state = self.workflow.get_import_review_state(job.import_id)
        self.assertNotIn("link", state.items[0].allowed_actions)

    def test_review_hides_link_action_when_complete_candidate_target_fails_commit_validation(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        _uploaded, job, preview = self._ready_preview(name="review-invalid-complete-link.pdf")
        item = preview.items[0]
        conflict = Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Testziel fehlt", item.candidate_id, "missing-event")
        blocked = replace(item, disposition="conflict", conflicts=(conflict,))
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(blocked,))))
        state = self.workflow.get_import_review_state(job.import_id)
        self.assertNotIn("link", state.items[0].allowed_actions)

    def test_review_hides_accept_when_cash_position_targets_a_depot(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        _uploaded, job, preview = self._ready_preview(name="review-invalid-cash-account.pdf")
        item = preview.items[0]
        movements = tuple(replace(value, account_id=self.depot.account_id)
                          if value.movement_type == "cash" else value for value in item.movements)
        invalid = replace(item, movements=movements)
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(invalid,))))
        current = self.workflow.get_import_preview(job.import_id)
        state = self.workflow.get_import_review_state(job.import_id)
        self.assertNotIn("accept", state.items[0].allowed_actions)
        self.assertFalse(state.commit_ready)
        with self.assertRaises(ApplicationError) as commit:
            self.workflow.resolve_import_item(job.import_id,
                                              ConflictDecision(invalid.candidate_id, "accept", candidate_revision=invalid.revision),
                                              current.revision)
            current = self.workflow.get_import_preview(job.import_id)
            self.workflow.commit_import(CommitImport(job.import_id, current.revision, "invalid-cash-account-commit"))
        self.assertEqual(commit.exception.code, ErrorCode.VALIDATION_ERROR)

    def test_review_and_commit_block_missing_required_movement_facts(self):
        from portman_v10.infrastructure.preview_codec import encode_preview

        cases = (
            ("missing-movement-amount", lambda item: replace(
                item, movements=(replace(item.movements[0], amount=None), *item.movements[1:])) , "POSITION_MISSING"),
            ("missing-one-movement-date", lambda item: replace(
                item, movements=(replace(item.movements[0], date=None), *item.movements[1:])), "BOOKING_DATE_MISSING"),
            ("missing-cash-currency", lambda item: replace(
                item, movements=(replace(item.movements[0], currency=None), *item.movements[1:])), "POSITION_MISSING"),
            ("unknown-movement-type", lambda item: replace(
                item, movements=(replace(item.movements[0], movement_type="other"), *item.movements[1:])), "POSITION_MISSING"),
            ("unresolved-quantity-instrument", lambda item: replace(
                item, movements=(replace(item.movements[0], movement_type="quantity", instrument_id=None, account_id=None),
                                 *item.movements[1:])), "INSTRUMENT_UNRESOLVED"),
            ("missing-all-movements", lambda item: replace(item, movements=()), "POSITION_MISSING"),
        )
        for name, transform, blocker in cases:
            with self.subTest(name=name):
                _, job, preview = self._ready_preview(name=f"{name}.pdf")
                item = transform(preview.items[0])
                self.store.replace_import_preview_items(
                    job.import_id, preview.revision,
                    encode_preview(replace(preview, items=(item,))),
                )
                current = self.workflow.get_import_preview(job.import_id)
                before_count = self.workflow.search_transactions(Search()).total_count
                with patch.object(self.store, "validate_import_candidate_targets",
                                  side_effect=ApplicationError(ErrorCode.VALIDATION_ERROR, "geänderte technische Meldung")):
                    review = self.workflow.get_import_review_state(job.import_id)
                state = review.items[0]
                self.assertNotIn("accept", state.allowed_actions)
                self.assertFalse(review.commit_ready)
                self.assertEqual(state.blocker_code, blocker)
                with self.assertRaises(ApplicationError) as rejected:
                    self.workflow.commit_import(CommitImport(job.import_id, current.revision, f"{name}-commit"))
                self.assertEqual(rejected.exception.code, ErrorCode.VALIDATION_ERROR)
                self.assertEqual(self.workflow.search_transactions(Search()).total_count, before_count)

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_account_assignment_resolves_only_missing_review_blocker_before_explicit_accept(self, _link):
        source = COMDIRECT_BUY.replace("DE00 0000 0000 0000 0000 01", "DE00 0000 0000 0000 0000 02")
        source = source.replace("Valuta 01.07.2026", "Referenz: BUYREF0001\nValuta 01.07.2026")
        uploaded = self._upload(source, "unassigned-comdirect-buy.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertIsNone(item.movements[0].account_id)
        self.assertEqual(item.missing_codes, ("ACCOUNT_UNASSIGNED",))
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertIn("assign_account", review.items[0].allowed_actions)
        self.assertNotIn("accept", review.items[0].allowed_actions)
        self.assertFalse(review.commit_ready)

        assigned = self.workflow.resolve_import_item(
            job.import_id,
            ConflictDecision(item.candidate_id, "assign_account", account_id=self.cash.account_id,
                             candidate_revision=item.revision),
            preview.revision,
        )
        assigned_item = assigned.items[0]
        self.assertEqual(assigned_item.movements[0].account_id, self.cash.account_id)
        state = self.workflow.get_import_review_state(job.import_id)
        self.assertIn("accept", state.items[0].allowed_actions,
                      f"status={assigned_item.review_status}, missing={assigned_item.missing_fields}, codes={assigned_item.missing_codes}, conflicts={assigned_item.conflicts}")
        self.assertFalse(state.commit_ready, "Kontozuordnung ersetzt nicht die ausdrückliche Annahme")

        accepted = self.workflow.resolve_import_item(
            job.import_id,
            ConflictDecision(item.candidate_id, "accept", candidate_revision=assigned_item.revision),
            assigned.revision,
        )
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        report = self.workflow.commit_import(CommitImport(job.import_id, accepted.revision, "assigned-account-commit"))
        self.assertEqual(len(report.created_event_ids), 1)
        connection = self.store.connect()
        try:
            account_id = connection.execute("SELECT account_id FROM positions WHERE event_id=?", (report.created_event_ids[0],)).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(account_id, self.cash.account_id)

    def test_review_allows_commit_of_complete_candidate_with_nonblocking_warning(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        uploaded, job, preview = self._ready_preview(name="review-nonblocking-warning.pdf")
        item = preview.items[0]
        item = replace(item, warnings=(PreviewIssue("BANKING_NON_BUSINESS_DAY", "WARNING", "Valutadatum liegt am Wochenende"),))
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(item,))))
        current = self.workflow.get_import_preview(job.import_id)
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertIn("accept", review.items[0].allowed_actions)
        accepted = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), current.revision,
        )
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        committed = self.workflow.commit_import(CommitImport(job.import_id, accepted.revision, "review-warning-commit"))
        self.assertEqual(len(committed.created_event_ids), 1)

    def test_review_skips_complement_simulation_for_automatic_link_target(self):
        from portman_v10.infrastructure.preview_codec import encode_preview

        _uploaded, job, preview = self._ready_preview(name="review-auto-link-fast-path.pdf")
        item = preview.items[0]
        conflict = Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Gleicher Vorgang", item.candidate_id, "existing-event")
        item = replace(item, plugin_id="comdirect.finanzreport", handler_id="finanzreport", kind="CASH_BOOKING",
                       conflicts=(conflict,))
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(item,))))
        with patch.object(self.store, "validate_import_candidate_targets"), \
                patch.object(self.store, "preview_auto_action", return_value=("link", "existing-event")), \
                patch.object(self.store, "can_link_candidate", side_effect=AssertionError("unnötiger Volltest")):
            state = self.workflow.get_import_review_state(job.import_id).items[0]
        self.assertIn("link", state.allowed_actions)
        self.assertEqual((state.automatic_action, state.automatic_target_id), ("link", "existing-event"))

    def test_application_service_assigns_only_evidenced_depot_number_to_existing_depot(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        _uploaded, job, preview = self._ready_preview(name="depot-assignment-service.pdf")
        item = preview.items[0]
        snapshot = PreviewReportSnapshot("synthetic-depot-assignment", None, "654321", date(2026, 7, 1),
                                         (PreviewReportPosition(self.instrument.instrument_id, "DE0008474511", "Indexfonds", ExactValue("1")),), True)
        candidate = replace(item, plugin_id="comdirect.finanzreport", handler_id="finanzreport", kind="CASH_BOOKING",
                            report_snapshot=snapshot)
        self.store.save_account(
            AccountInput("Anderes Depot", "position", "depot", "comdirect",
                         identifiers=(AccountIdentifier("depot_number", "comdirect", "654322"),)), None)
        competing_candidate = replace(candidate, candidate_id=f"{candidate.candidate_id}-conflict",
                                      report_snapshot=replace(snapshot, snapshot_id="synthetic-conflict", depot_number="654322"))
        candidate = replace(candidate, candidate_id=f"{candidate.candidate_id}-success")
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(competing_candidate, candidate))))
        with self.assertRaises(ApplicationError) as conflict:
            self.workflow.assign_depot_number(job.import_id, competing_candidate.candidate_id,
                                              self.depot.account_id, self.depot.revision)
        self.assertEqual(conflict.exception.code, ErrorCode.SOURCE_CONFLICT)
        account = self.workflow.assign_depot_number(job.import_id, candidate.candidate_id,
                                                     self.depot.account_id, self.depot.revision)
        self.assertEqual(account.revision, self.depot.revision + 1)
        self.assertIn(AccountIdentifier("depot_number", "comdirect", "654321"), account.identifiers)
        self.assertIn(AccountIdentifier("depot_number", "comdirect", "123456"), account.identifiers)
        self.assertEqual(self.workflow.find_accounts_by_identifier("depot_number", "comdirect", "654321"),
                         (self.depot.account_id,))
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.assign_depot_number(job.import_id, candidate.candidate_id,
                                              self.depot.account_id, self.depot.revision)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_atomic_import_commit_replay_revision_and_reopen_index(self):
        uploaded, job, preview = self._ready_preview()
        command = CommitImport(job.import_id, preview.revision, "commit-once")
        report = self.workflow.commit_import(command)
        self.assertEqual(len(report.created_event_ids), 1)
        replay = self.workflow.commit_import(command)
        self.assertTrue(replay.replayed)
        self.assertEqual(report.event_ids, replay.event_ids)
        with self.assertRaises(ApplicationError) as reused:
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision + 1, "commit-once"))
        self.assertEqual(reused.exception.code, ErrorCode.REQUEST_ID_REUSED)
        self.workflow.close()
        self.workflow = ImportWorkflow(SQLiteStore(self.root / "v10.sqlite"), self.root)
        reopened = self.store.load_event(report.event_ids[0])
        self.assertEqual(reopened.document_ids, (uploaded.document.document_id,))
        self.assertTrue(reopened.contributions)
        connection = self.store.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state").fetchone()[0]
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT count(*) FROM positions").fetchone()[0], 2)
            self.assertTrue(all(row[0] == revision for row in connection.execute("SELECT data_revision FROM balance_index")))
            self.assertEqual(connection.execute("SELECT count(*) FROM balance_index").fetchone()[0], 2)
        finally:
            connection.close()
        overview = self.workflow.get_overview(date(2026, 7, 1))
        self.assertEqual(overview.data_revision, report.data_revision)
        self.assertEqual(len(overview.lines), 2)
        self.assertTrue(all(line.value is None and line.completeness == "unknown" for line in overview.lines))

    def test_list_imports_summary_sorting_and_revisioned_cursor(self):
        uploaded_a, job_a, preview_a = self._ready_preview(name="first-source.pdf")
        uploaded_b, job_b, preview_b = self._ready_preview(name="second-source.pdf")
        uploaded_c, job_c, preview_c = self._ready_preview(name="third-source.pdf")
        self.workflow.commit_import(CommitImport(job_a.import_id, preview_a.revision, "list-imports-commit"))

        first_page = self.workflow.list_imports(limit=1)
        self.assertEqual(first_page.items[0].import_id, job_c.import_id)
        self.assertEqual(first_page.items[0].job_id, job_c.job_id)
        self.assertEqual(first_page.items[0].filenames, (uploaded_c.document.name,))
        self.assertEqual(first_page.items[0].candidate_count, 1)
        self.assertEqual(first_page.items[0].import_status, "preview")
        self.assertFalse(first_page.items[0].committed)
        self.assertEqual(first_page.open_count, 2)
        self.assertIsNotNone(first_page.next_cursor)

        second_page = self.workflow.list_imports(first_page.next_cursor, limit=1)
        self.assertEqual(second_page.items[0].import_id, job_b.import_id)
        self.assertEqual(second_page.items[0].filenames, (uploaded_b.document.name,))
        self.assertFalse(second_page.items[0].committed)
        self.assertEqual(second_page.items[0].import_status, "preview")
        self.assertEqual(second_page.open_count, 2)

        third_page = self.workflow.list_imports(second_page.next_cursor, limit=1)
        self.assertEqual(third_page.items[0].import_id, job_a.import_id)
        self.assertEqual(third_page.items[0].filenames, (uploaded_a.document.name,))
        self.assertTrue(third_page.items[0].committed)
        self.assertEqual(third_page.items[0].import_status, "committed")
        self.assertEqual(third_page.items[0].job_status, "completed")

        self.workflow.discard_import(job_b.import_id, preview_b.revision)
        self.assertEqual(self.workflow.list_imports(limit=1).open_count, 1)
        self.workflow.discard_import(job_c.import_id, preview_c.revision)
        self.assertEqual(self.workflow.list_imports(limit=1).open_count, 0)

        stale_page = self.workflow.list_imports(limit=1)
        self.store.save_instrument(InstrumentInput("Indexfonds angepasst", "fund", isin="DE0008474511", instrument_id=self.instrument.instrument_id), self.instrument.revision)
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.list_imports(stale_page.next_cursor, limit=1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_discard_preview_is_revision_checked_and_keeps_original_for_reimport(self):
        uploaded, job, preview = self._ready_preview()
        discarded = self.workflow.discard_import(job.import_id, preview.revision)
        self.assertEqual(discarded.state, "cancelled")
        self.assertEqual(self.workflow.get_job(job.job_id).state, "cancelled")
        with self.assertRaises(ApplicationError) as missing_preview:
            self.workflow.get_import_preview(job.import_id)
        self.assertEqual(missing_preview.exception.code, ErrorCode.NOT_FOUND)
        self.assertEqual(self.workflow.get_document(uploaded.document.document_id).metadata.document_id, uploaded.document.document_id)
        listed = next(item for item in self.workflow.list_imports().items if item.import_id == job.import_id)
        self.assertEqual(listed.import_status, "cancelled")
        self.assertEqual(listed.candidate_count, 0)

        with self.assertRaises(ApplicationError) as repeated:
            self.workflow.discard_import(job.import_id, preview.revision)
        self.assertEqual(repeated.exception.code, ErrorCode.VALIDATION_ERROR)

        # Der ursprüngliche Beleg kann ohne erneuten Upload wieder eingereicht werden.
        reimport = self.workflow.start_import(ImportStart((uploaded.document.document_id,)))
        self.workflow.wait(reimport.job_id, 10)
        self.assertEqual(self.workflow.get_import_preview(reimport.import_id).items[0].document_id, uploaded.document.document_id)

    def test_document_metadata_does_not_open_or_read_document_bytes(self):
        uploaded = self.workflow.upload_document(DocumentUpload("metadata-only.pdf", make_text_pdf(COMDIRECT_BUY)))
        with patch.object(self.workflow.storage, "open", side_effect=AssertionError("PDF-Bytes dürfen nicht geladen werden")):
            metadata = self.workflow.get_document_metadata(uploaded.document.document_id)
        self.assertEqual(metadata.name, "metadata-only.pdf")
        self.assertEqual(metadata.media_type, "application/pdf")
        self.assertEqual(metadata.size_bytes, len(make_text_pdf(COMDIRECT_BUY)))

    def test_discard_preview_rejects_stale_revision_and_committed_import(self):
        _, job, preview = self._ready_preview()
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.discard_import(job.import_id, preview.revision - 1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        current = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, current.revision, "discard-guard-commit"))
        with self.assertRaises(ApplicationError) as committed:
            self.workflow.discard_import(job.import_id, current.revision)
        self.assertEqual(committed.exception.code, ErrorCode.VALIDATION_ERROR)

    def _cancel_for_deletion(self, name):
        uploaded, job, preview = self._ready_preview(name=name)
        self.workflow.discard_import(job.import_id, preview.revision)
        return uploaded, job

    def test_stale_balance_index_is_repaired_on_read(self):
        """Ein Index auf alter Datenrevision wird beim nächsten Lesen und beim Öffnen des Profils neu aufgebaut."""
        _upload, job, preview = self._ready_preview(name="stale-index-primary.pdf")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "stale-index-primary"))
        with self.store.transaction() as connection:
            connection.execute("UPDATE app_state SET data_revision = data_revision + 1 WHERE singleton = 1")
            self.assertIsNotNone(connection.execute(
                "SELECT 1 FROM balance_index WHERE data_revision<>(SELECT data_revision FROM app_state) LIMIT 1").fetchone())
        # Lesepfade heilen selbst, statt mit STALE_REVISION zu sperren.
        self.assertTrue(self.workflow.get_overview(date(2026, 7, 1)).lines)
        connection = self.store.connect()
        try:
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM balance_index WHERE data_revision<>(SELECT data_revision FROM app_state) LIMIT 1").fetchone())
        finally:
            connection.close()
        self.assertFalse(self.store.repair_stale_balance_index())
        self.assertEqual(SQLiteStore(self.root / "v10.sqlite").migrate(), ())

    def test_delete_imports_is_atomic_and_removes_saved_rollback_report(self):
        uploaded, job = self._cancel_for_deletion("delete-final.pdf")
        path = self.root / self.store.document_record(uploaded.document.document_id)[1]
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO operations(request_id,command_type,input_hash,result_text,completed_at) VALUES(?,?,?,?,?)",
                ("delete-report", "rollback_imports", "0" * 64,
                 json.dumps({"removed_import_ids": [job.import_id], "removed_event_ids": []}), "2026-11-08T00:00:00+01:00"),
            )
        revision_before = self.workflow.list_imports().data_revision

        self.assertEqual(self.workflow.delete_imports((job.import_id, job.import_id), revision_before, "delete-final-once"), 1)
        self.assertEqual(self.workflow.delete_imports((job.import_id,), revision_before, "delete-final-once"), 1)
        with self.assertRaises(ApplicationError) as reused:
            self.workflow.delete_imports(("different-import",), revision_before, "delete-final-once")
        self.assertEqual(reused.exception.code, ErrorCode.REQUEST_ID_REUSED)
        remaining = self.workflow.list_imports()
        self.assertNotIn(job.import_id, {item.import_id for item in remaining.items})
        self.assertGreater(remaining.data_revision, revision_before)
        self.assertFalse(path.exists())
        # Löschen ohne Bestandsänderung lässt den Bestandsindex gültig (Regression STALE_REVISION 12. November 2026).
        self.workflow.get_overview(date(2026, 7, 1))
        connection = self.store.connect()
        try:
            for table, column in (("imports", "import_id"), ("import_jobs", "import_id"),
                                  ("import_documents", "import_id"), ("import_previews", "import_id"),
                                  ("import_review_decisions", "import_id")):
                self.assertEqual(connection.execute(f"SELECT count(*) FROM {table} WHERE {column}=?", (job.import_id,)).fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM operations WHERE request_id='delete-report'").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM operations WHERE request_id='delete-final-once' AND command_type='delete_imports'").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT count(*) FROM document_delete_outbox").fetchone()[0], 0)
        finally:
            connection.close()
        with self.assertRaises(ApplicationError) as old_rollback:
            self.workflow.execute_rollback(ExecuteRollback(
                "deleted-rollback-plan", remaining.data_revision, "delete-report",
            ))
        self.assertEqual(old_rollback.exception.code, ErrorCode.STALE_REVISION)

    def test_delete_import_request_replays_after_workflow_reopen(self):
        _, job = self._cancel_for_deletion("delete-replay-restart.pdf")
        revision = self.workflow.list_imports().data_revision
        request_id = "delete-replay-after-restart"
        self.assertEqual(self.workflow.delete_imports((job.import_id,), revision, request_id), 1)
        self.workflow.close()
        self.workflow = ImportWorkflow(SQLiteStore(self.root / "v10.sqlite"), self.root)
        # The saved result is returned before the now-stale revision is checked.
        self.assertEqual(self.workflow.delete_imports((job.import_id,), revision, request_id), 1)
        with self.assertRaises(ApplicationError) as reused:
            self.workflow.delete_imports(("different-import",), revision, request_id)
        self.assertEqual(reused.exception.code, ErrorCode.REQUEST_ID_REUSED)

    def test_concurrent_delete_requests_with_same_id_delete_import_once(self):
        uploaded, job = self._cancel_for_deletion("delete-concurrent.pdf")
        revision = self.workflow.list_imports().data_revision
        request_id = "delete-concurrent-replay"
        barrier = Barrier(8)

        def delete_once(_):
            barrier.wait(timeout=10)
            return self.workflow.delete_imports((job.import_id,), revision, request_id)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = tuple(pool.map(delete_once, range(8)))
        self.assertEqual(results, (1,) * 8)
        self.assertNotIn(job.import_id, {item.import_id for item in self.workflow.list_imports().items})
        self.assertIsNone(self.store.document_record(uploaded.document.document_id))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM operations WHERE request_id=? AND command_type='delete_imports'",
                (request_id,),
            ).fetchone()[0], 1)
        finally:
            connection.close()

    def test_concurrent_delete_requests_with_different_ids_reject_stale_revisions(self):
        imports = tuple(self._cancel_for_deletion(f"delete-concurrent-{index}.pdf") for index in range(8))
        revision = self.workflow.list_imports().data_revision
        barrier = Barrier(len(imports))

        def delete_once(index):
            uploaded, job = imports[index]
            barrier.wait(timeout=10)
            try:
                deleted = self.workflow.delete_imports((job.import_id,), revision, f"delete-concurrent-{index}")
                return "deleted", uploaded.document.document_id, job.import_id, deleted
            except ApplicationError as error:
                return error.code, uploaded.document.document_id, job.import_id, 0

        with ThreadPoolExecutor(max_workers=len(imports)) as pool:
            results = tuple(pool.map(delete_once, range(len(imports))))
        self.assertEqual(sum(result[0] == "deleted" for result in results), 1)
        self.assertEqual(sum(result[0] == ErrorCode.STALE_REVISION for result in results), len(imports) - 1)
        self.assertEqual(len({result[1] for result in results}), 1)
        self.assertIsNotNone(self.store.document_record(results[0][1]))
        for status, document_id, import_id, deleted in results:
            self.assertEqual(deleted, 1 if status == "deleted" else 0)
            self.assertEqual(import_id in {item.import_id for item in self.workflow.list_imports().items}, status != "deleted")

    def test_upload_interleaved_with_import_deletion_fails_closed_if_file_was_removed(self):
        uploaded, old_job = self._cancel_for_deletion("delete-upload-race.pdf")
        duplicate_bytes = self.workflow.storage.open(uploaded.document.document_id).content
        original_add = self.workflow.storage.add

        def add_then_delete(upload):
            result = original_add(upload)
            self.workflow.delete_imports(
                (old_job.import_id,), self.workflow.list_imports().data_revision, "delete-upload-race-old",
            )
            return result

        with patch.object(self.workflow.storage, "add", side_effect=add_then_delete):
            raced = self.workflow.upload_document(DocumentUpload("same-upload.pdf", duplicate_bytes))
        with self.assertRaises(ApplicationError):
            self.workflow.start_import(ImportStart((raced.document.document_id,)))
        self.assertIsNone(self.store.document_record(raced.document.document_id))

    def test_document_outbox_path_guards_reject_traversal_and_absolute_paths(self):
        outside = self.root.parent / f"outside-{uuid4().hex}.pdf"
        outside.write_bytes(b"must remain untouched")
        self.addCleanup(outside.unlink, missing_ok=True)
        for malicious in ("documents/../../" + outside.name, str(outside)):
            with self.subTest(path=malicious), self.assertRaises(OSError):
                self.workflow.storage._delete_stored_path(malicious)
        self.assertEqual(outside.read_bytes(), b"must remain untouched")

    def test_delete_imports_is_all_or_none_for_stale_status_and_remaining_contributions(self):
        _, cancelled = self._cancel_for_deletion("delete-atomic-cancelled.pdf")
        _, live, _ = self._ready_preview(name="delete-atomic-live.pdf")
        revision = self.workflow.list_imports().data_revision
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.delete_imports((cancelled.import_id,), revision - 1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        with self.assertRaises(ApplicationError) as mixed:
            self.workflow.delete_imports((cancelled.import_id, live.import_id), revision)
        self.assertEqual(mixed.exception.code, ErrorCode.VALIDATION_ERROR)
        self.assertEqual({item.import_id for item in self.workflow.list_imports().items}, {cancelled.import_id, live.import_id})

        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,completeness,revision) VALUES('delete-contribution-event','manual','2026-11-08','complete',1)")
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,source_kind,target_type,field_name,action,created_at) "
                "VALUES('delete-contribution',?,'delete-contribution-event','import','event','event','create','2026-11-08T00:00:00+01:00')",
                (cancelled.import_id,),
            )
        with self.assertRaises(ApplicationError) as contribution:
            self.workflow.delete_imports((cancelled.import_id,), self.workflow.list_imports().data_revision)
        self.assertEqual(contribution.exception.code, ErrorCode.VALIDATION_ERROR)
        self.assertIn(cancelled.import_id, {item.import_id for item in self.workflow.list_imports().items})

    def test_delete_import_releases_unused_instrument_origin_only_with_explicit_switch(self):
        _, job = self._cancel_for_deletion("delete-instrument-origin.pdf")
        edited = self.store.save_instrument(InstrumentInput("Manuell angepasst", "fund"), None)
        edited = self.store.save_instrument(InstrumentInput("Manuell angepasst II", "fund", instrument_id=edited.instrument_id), edited.revision)
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,instrument_id,source_kind,target_type,field_name,action,value_text,created_at) "
                "VALUES('origin-contribution',?,?,'import','instrument','instrument','create','ursprünglicher Name','2026-11-09T00:00:00+01:00')",
                (job.import_id, edited.instrument_id),
            )
            connection.execute("UPDATE instruments SET created_by_import_id=? WHERE instrument_id=?", (job.import_id, edited.instrument_id))
            connection.execute("UPDATE imports SET status='rolled_back' WHERE import_id=?", (job.import_id,))
            connection.execute("UPDATE import_jobs SET state='completed' WHERE import_id=?", (job.import_id,))
            connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) VALUES(1,'import',?,?)",
                               (job.import_id, job.import_id))
        preview = self.workflow.preview_delete_imports((job.import_id,))
        self.assertEqual(preview.blocking_contributions, ())
        self.assertEqual(preview.instrument_origins[0].target_id, edited.instrument_id)
        self.assertEqual(preview.instrument_origins[0].name, "Manuell angepasst II")
        self.assertIn("freigegeben", preview.instrument_origins[0].reason)
        revision = self.workflow.list_imports().data_revision
        with self.assertRaisesRegex(ApplicationError, "Instrumentherkunft"):
            self.workflow.delete_imports((job.import_id,), revision, "origin-no-release", False)
        audit_before = len(self.store.list_audit_changes("instrument_origin", edited.instrument_id).items)
        self.assertEqual(self.workflow.delete_imports((job.import_id,), revision, "origin-release", True), 1)
        self.assertEqual(self.workflow.delete_imports((job.import_id,), revision, "origin-release", True), 1)
        audit = self.store.list_audit_changes("instrument_origin", edited.instrument_id)
        self.assertEqual(len(audit.items), audit_before + 1)
        self.assertEqual(audit.items[0].operation, "update")
        connection = self.store.connect()
        try:
            feed_rows = connection.execute(
                "SELECT entity_type,entity_id,source_import_id FROM change_feed WHERE entity_id=?", (job.import_id,)
            ).fetchall()
        finally:
            connection.close()
        self.assertTrue(feed_rows, "der historische Sync-Eintrag des gelöschten Imports bleibt erhalten")
        self.assertTrue(all(row[2] is None for row in feed_rows), "der Feed darf nicht mehr auf den gelöschten Import zeigen")
        with self.assertRaises(ApplicationError) as switched:
            self.workflow.delete_imports((job.import_id,), revision, "origin-release", False)
        self.assertEqual(switched.exception.code, ErrorCode.REQUEST_ID_REUSED)
        self.assertEqual(self.store.get_instrument(edited.instrument_id).name, "Manuell angepasst II")
        connection = self.store.connect()
        try:
            origin = connection.execute("SELECT created_by_import_id FROM instruments WHERE instrument_id=?",
                                        (edited.instrument_id,)).fetchone()[0]
        finally:
            connection.close()
        self.assertIsNone(origin, "Herkunftsverweis auf den gelöschten Import wird gelöst (Fremdschlüssel)")

    def test_delete_import_refuses_instrument_origin_still_used_by_a_lot(self):
        _, job = self._cancel_for_deletion("delete-used-instrument-origin.pdf")
        instrument = self.store.save_instrument(InstrumentInput("Lot Fund", "fund"), None)
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,original_cost_decimal,cost_currency) "
                "VALUES('origin-lot',?,?,'1','2026-01-01',NULL,NULL)",
                (instrument.instrument_id, self.depot.account_id),
            )
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,instrument_id,source_kind,target_type,field_name,action,value_text,created_at) "
                "VALUES('origin-lot-contribution',?,?,'import','instrument','instrument','create','Lot Fund','2026-11-09T00:00:00+01:00')",
                (job.import_id, instrument.instrument_id),
            )
            connection.execute("UPDATE imports SET status='rolled_back' WHERE import_id=?", (job.import_id,))
            connection.execute("UPDATE import_jobs SET state='completed' WHERE import_id=?", (job.import_id,))
        preview = self.workflow.preview_delete_imports((job.import_id,))
        self.assertIn("Anschaffungslot", preview.instrument_origins[0].reason)
        with self.assertRaisesRegex(ApplicationError, "Anschaffungslot"):
            self.workflow.delete_imports((job.import_id,), self.workflow.list_imports().data_revision,
                                         "origin-lot-delete", True)

    def test_delete_import_refuses_instrument_origin_used_by_position_or_active_import(self):
        _, job = self._cancel_for_deletion("delete-position-origin.pdf")
        instrument = self.store.save_instrument(InstrumentInput("Position Fund", "fund"), None)
        self.store.save_event(PersistedEventInput(
            EventInput("origin-position-event", "buy", date(2026, 11, 1)),
            (PositionInput("origin-position", self.depot.account_id, date(2026, 11, 1), instrument_id=instrument.instrument_id, quantity=ExactValue("1")),),
        ))
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,instrument_id,source_kind,target_type,field_name,action,value_text,created_at) "
                "VALUES('origin-position-contribution',?,?,'import','instrument','instrument','create','Position Fund','2026-11-09T00:00:00+01:00')",
                (job.import_id, instrument.instrument_id),
            )
            connection.execute("UPDATE imports SET status='rolled_back' WHERE import_id=?", (job.import_id,))
            connection.execute("UPDATE import_jobs SET state='completed' WHERE import_id=?", (job.import_id,))
        preview = self.workflow.preview_delete_imports((job.import_id,))
        self.assertIn("Position", preview.instrument_origins[0].reason)
        with self.assertRaisesRegex(ApplicationError, "Position"):
            self.workflow.delete_imports((job.import_id,), self.workflow.list_imports().data_revision,
                                         "origin-position-delete", True)

        _, active_job = self._cancel_for_deletion("delete-active-origin.pdf")
        active_instrument = self.store.save_instrument(InstrumentInput("Active Fund", "fund"), None)
        with self.store.transaction() as connection:
            connection.execute("UPDATE imports SET status='committed' WHERE import_id=?", (active_job.import_id,))
            connection.execute("UPDATE import_jobs SET state='completed' WHERE import_id=?", (active_job.import_id,))
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,instrument_id,source_kind,target_type,field_name,action,value_text,created_at) "
                "VALUES('active-origin-contribution',?,?,'import','instrument','instrument','create','Position Fund','2026-11-09T00:00:00+01:00')",
                (active_job.import_id, active_instrument.instrument_id),
            )
        _, retired_job = self._cancel_for_deletion("delete-retired-origin.pdf")
        with self.store.transaction() as connection:
            connection.execute("UPDATE imports SET status='rolled_back' WHERE import_id=?", (retired_job.import_id,))
            connection.execute("UPDATE import_jobs SET state='completed' WHERE import_id=?", (retired_job.import_id,))
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,instrument_id,source_kind,target_type,field_name,action,value_text,created_at) "
                "VALUES('retired-origin-contribution',?,?,'import','instrument','instrument','create','Active Fund','2026-11-09T00:00:00+01:00')",
                (retired_job.import_id, active_instrument.instrument_id),
            )
        with self.assertRaisesRegex(ApplicationError, "aktiven Import"):
            self.workflow.delete_imports((retired_job.import_id,), self.workflow.list_imports().data_revision,
                                         "origin-active-delete", True)

    def test_delete_imports_keeps_shared_document_and_any_document_linked_to_a_booking(self):
        uploaded, first = self._cancel_for_deletion("delete-shared.pdf")
        second_start = self.workflow.start_import(ImportStart((uploaded.document.document_id,)))
        second = self.workflow.wait(second_start.job_id, 10)
        self.workflow.discard_import(second.import_id, self.workflow.get_import_preview(second.import_id).revision)
        path = self.root / self.store.document_record(uploaded.document.document_id)[1]

        self.workflow.delete_imports((first.import_id,), self.workflow.list_imports().data_revision)
        self.assertTrue(path.exists())
        self.assertIsNotNone(self.store.document_record(uploaded.document.document_id))
        self.store.save_event(PersistedEventInput(
            EventInput("manual-evidence-event", "manual", date(2026, 11, 8)), (),
            event_documents=(EventDocumentInput(uploaded.document.document_id, "primary"),),
        ))
        self.workflow.delete_imports((second.import_id,), self.workflow.list_imports().data_revision)
        self.assertTrue(path.exists())
        self.assertIsNotNone(self.store.document_record(uploaded.document.document_id))

    def test_document_delete_outbox_retries_file_system_failure(self):
        uploaded, job = self._cancel_for_deletion("delete-retry.pdf")
        path = self.root / self.store.document_record(uploaded.document.document_id)[1]
        with patch.object(self.workflow.storage, "_delete_stored_path", side_effect=OSError("temporär gesperrt")):
            self.assertEqual(self.workflow.delete_imports((job.import_id,), self.workflow.list_imports().data_revision), 1)
        self.assertTrue(path.exists())
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM document_delete_outbox").fetchone()[0], 1)
        finally:
            connection.close()
        self.workflow.close()
        self.workflow = ImportWorkflow(SQLiteStore(self.root / "v10.sqlite"), self.root)
        self.assertFalse(path.exists())
        connection = self.workflow.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM document_delete_outbox").fetchone()[0], 0)
        finally:
            connection.close()

    def test_upload_does_not_return_metadata_from_a_stale_hash_lookup(self):
        uploaded, job = self._cancel_for_deletion("stale-hash.pdf")
        self.workflow.delete_imports((job.import_id,), self.workflow.list_imports().data_revision, "stale-hash-delete")
        with patch.object(self.store, "find_document_by_hash", return_value=uploaded.document):
            replacement = self.workflow.upload_document(DocumentUpload("same-bytes-again.pdf", make_text_pdf(COMDIRECT_BUY)))
        self.assertNotEqual(replacement.document.document_id, uploaded.document.document_id)
        self.assertFalse(replacement.identical_content_already_stored)
        self.assertEqual(self.workflow.get_document(replacement.document.document_id).content, make_text_pdf(COMDIRECT_BUY))

    def test_identical_real_purchases_without_safe_reference_remain_separate(self):
        first, job_a, preview_a = self._ready_preview(name="first.pdf")
        second, job_b, preview_b = self._ready_preview(name="second.pdf")
        self.workflow.commit_import(CommitImport(job_a.import_id, preview_a.revision, "buy-a"))
        # Zwei zuvor angezeigte Vorschauen werden vor zweiter Übernahme neu berechnet;
        # unterschiedliche, ungeprüfte Imports bekommen aktuelle Datenrevisionen.
        for job, preview in ((job_b, preview_b),):
            current_revision = self.workflow._data_revision()
            raw = self.store.load_import_preview_json(job.import_id)
            from portman_v10.infrastructure.preview_codec import decode_preview, encode_preview
            decoded = decode_preview(raw, revision=preview.revision, data_revision=current_revision)
            self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(decoded))
            with self.store.transaction() as write:
                write.execute("UPDATE import_previews SET data_revision=? WHERE import_id=?", (current_revision, job.import_id))
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        self.workflow.commit_import(CommitImport(job_b.import_id, preview_b.revision, "buy-b"))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT count(*) FROM positions").fetchone()[0], 4)
        finally:
            connection.close()

    def test_second_evidence_links_existing_event_without_duplicate_positions(self):
        first_upload, first_job, first_preview = self._ready_preview(name="primary.pdf")
        first_report = self.workflow.commit_import(CommitImport(first_job.import_id, first_preview.revision, "primary-commit"))
        second_upload, second_job, second_preview = self._ready_preview(name="confirmation.pdf")
        item = second_preview.items[0]
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview
        linked_candidate = replace(item, disposition="complement", conflicts=(Conflict(ErrorCode.POSSIBLE_DUPLICATE, "safe match", item.candidate_id, first_report.event_ids[0]),))
        self.store.replace_import_preview_items(second_job.import_id, second_preview.revision, encode_preview(replace(second_preview, items=(linked_candidate,))))
        second_preview = self.workflow.get_import_preview(second_job.import_id)
        self.workflow.resolve_import_item(second_job.import_id, ConflictDecision(item.candidate_id, "link", target_id=first_report.event_ids[0], candidate_revision=item.revision), second_preview.revision)
        second_preview = self.workflow.get_import_preview(second_job.import_id)
        report = self.workflow.commit_import(CommitImport(second_job.import_id, second_preview.revision, "confirmation-commit"))
        self.assertEqual(report.event_ids, first_report.event_ids)
        stored = self.store.load_event(report.event_ids[0])
        self.assertEqual(set(stored.document_ids), {first_upload.document.document_id, second_upload.document.document_id})
        self.assertEqual(len(stored.positions), 2)
        self.assertEqual(len([row for row in stored.components if row.component_type == "fee"]), 1)

    def test_real_pinned_baader_trade_is_only_linked_as_second_evidence(self):
        primary_upload, primary_job, primary_preview = self._ready_preview(name="primary-comdirect-buy.pdf")
        primary = self.workflow.commit_import(CommitImport(primary_job.import_id, primary_preview.revision, "primary-comdirect-buy"))
        event_id = primary.created_event_ids[0]
        self.cash = self.store.save_account(AccountInput(
            self.cash.name, self.cash.kind, self.cash.subtype, self.cash.institution, self.cash.currency,
            self.cash.reference_account_id, self.cash.account_id,
            self.cash.identifiers + (AccountIdentifier("account_number", "baader bank", "1234567005"),),
        ), self.cash.revision)
        self.depot = self.store.save_account(AccountInput(
            self.depot.name, self.depot.kind, self.depot.subtype, self.depot.institution, self.depot.currency,
            self.depot.reference_account_id, self.depot.account_id,
            self.depot.identifiers + (AccountIdentifier("depot_number", "baader bank", "1234567890"),),
        ), self.depot.revision)
        baader_text = """Baader Bank AG
Depot-Nr.: 1234567890
Referenz-Nr.: 12345
Wertpapierabrechnung: Kauf
ISIN: DE0008474511 WKN: BASF11
STK 0,125 Beispiel AG EUR 1.000,00
Kurswert EUR 125,00
Mindermengenzuschlag Finanzen.net EUR 1,50
Zu Lasten Konto 1234567005 Valuta: 01.07.2026 EUR 126,50
Details zur Ausführung:
Handelsdatum Handelsuhrzeit
01.07.2026 10:00:00
Verwahrart: Girosammelverwahrung"""
        uploaded = self._upload(baader_text, "synthetic-baader-trade.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(preview.documents[0].handler_id, "wertpapierabrechnung")
        self.assertEqual(len(preview.items), 1)
        item = preview.items[0]
        self.assertEqual((item.plugin_id, item.kind), ("baader.pdf", "BUY"))
        self.assertEqual(item.disposition, "conflict")
        self.assertTrue(any(value.code == ErrorCode.POSSIBLE_DUPLICATE and value.related_event_id == event_id
                            for value in item.conflicts))
        target = next(value for value in item.link_targets if value.event_id == event_id)
        target_summary = self.store.get_transaction(event_id).summary
        self.assertEqual((target.kind, target.booking_date, target.amount, target.currency, target.account_ids),
                         (target_summary.kind, target_summary.booking_date, target_summary.amount,
                          target_summary.currency, target_summary.account_ids))
        self.assertTrue(target.reason)
        # Performance 14. November 2026: Beschreibung liegt in der Vorschau; die Prüfseite lädt Ziele nicht einzeln nach.
        self.assertEqual(target.description, target_summary.description)
        from unittest.mock import patch as mock_patch

        from portman_v10.web.server import create_app
        with mock_patch.object(self.workflow, "get_transaction", side_effect=AssertionError("Ziel einzeln geladen")):
            page = create_app(self.workflow).test_client().get(f"/jobs/{job.job_id}", follow_redirects=True)
        self.assertEqual(page.status_code, 200)
        self.assertIn(event_id, page.get_data(as_text=True))
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertFalse(review.commit_ready)
        self.assertIsNone(review.items[0].automatic_action)
        self.assertIn("link", review.items[0].allowed_actions)
        self.assertNotIn("accept", review.items[0].allowed_actions)
        self.assertIn("ignore", review.items[0].allowed_actions)
        from portman_v10.infrastructure.preview_codec import decode_preview, encode_preview
        restored = decode_preview(encode_preview(replace(preview, items=(item,))))
        self.assertEqual(restored.items[0].link_targets, item.link_targets)
        self.assertTrue(all(value.status == "EXPECTED" for value in item.movements if value.movement_type == "cash"))

        self.workflow.resolve_import_item(job.import_id,
                                          ConflictDecision(item.candidate_id, "link", target_id=event_id,
                                                           candidate_revision=item.revision), preview.revision)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        linked = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-second-evidence"))
        self.assertEqual(linked.event_ids, (event_id,))
        self.assertEqual(linked.linked_event_ids, (event_id,))
        stored = self.store.load_event(event_id)
        self.assertEqual(len(stored.positions), 2)
        self.assertEqual(set(stored.document_ids), {uploaded.document.document_id, primary_upload.document.document_id})
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        finally:
            connection.close()

    def test_real_pinned_baader_trade_cannot_be_committed_as_new_booking(self):
        self.store.save_account(AccountInput(
            self.cash.name, self.cash.kind, self.cash.subtype, self.cash.institution, self.cash.currency,
            self.cash.reference_account_id, self.cash.account_id,
            self.cash.identifiers + (AccountIdentifier("account_number", "baader bank", "1234567005"),),
        ), self.cash.revision)
        baader_text = """Baader Bank AG
Depot-Nr.: 1234567890
Referenz-Nr.: 12345
Wertpapierabrechnung: Kauf
ISIN: DE0008474511 WKN: BASF11
STK 0,125 Beispiel AG EUR 1.000,00
Kurswert EUR 125,00
Mindermengenzuschlag Finanzen.net EUR 1,50
Zu Lasten Konto 1234567005 Valuta: 01.07.2026 EUR 126,50
Details zur Ausführung:
Handelsdatum Handelsuhrzeit
01.07.2026 10:00:00
Verwahrart: Girosammelverwahrung"""
        uploaded = self._upload(baader_text, "synthetic-baader-unmatched.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertFalse(review.commit_ready)
        self.assertIsNone(review.items[0].automatic_action)
        self.assertIn("ignore", review.items[0].allowed_actions)
        self.assertNotIn("accept", review.items[0].allowed_actions)
        self.assertNotIn("link", review.items[0].allowed_actions)
        self.workflow.resolve_import_item(job.import_id,
                                          ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision),
                                          preview.revision)
        preview = self.workflow.get_import_preview(job.import_id)
        with self.assertRaises(ApplicationError) as blocked:
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-must-not-book"))
        self.assertEqual(blocked.exception.code, ErrorCode.UNSUPPORTED_DOCUMENT)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM positions").fetchone()[0], 0)
        finally:
            connection.close()

    def test_complement_adds_missing_position_with_provenance_and_rollback_removes_it(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        uploaded_a, job_a, preview_a = self._ready_preview(name="partial-primary.pdf")
        item_a = preview_a.items[0]
        cash = next(value for value in item_a.movements if value.movement_type == "cash")
        partial_item = replace(item_a, movements=(cash,))
        self.store.replace_import_preview_items(job_a.import_id, preview_a.revision,
                                                encode_preview(replace(preview_a, items=(partial_item,))))
        preview_a = self.workflow.get_import_preview(job_a.import_id)
        report_a = self.workflow.commit_import(CommitImport(job_a.import_id, preview_a.revision, "partial-primary-commit"))
        event_id = report_a.created_event_ids[0]
        self.assertEqual(len(self.store.load_event(event_id).positions), 1)

        writer = PdfWriter(clone_from=BytesIO(make_text_pdf(COMDIRECT_BUY)))
        writer.add_metadata({"/Title": "Teilbeleg mit Stückposition"})
        complement_pdf = BytesIO()
        writer.write(complement_pdf)
        uploaded_b = self.workflow.upload_document(DocumentUpload("quantity-complement.pdf", complement_pdf.getvalue()))
        job_b = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded_b.document.document_id,))).job_id, 10)
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        candidate_b = preview_b.items[0]
        from dataclasses import replace
        ready_b = replace(candidate_b, review_status="complete_candidate", missing_fields=(), disposition="unclassified",
                          movements=tuple(replace(value, account_assignment="exact_identifier") for value in candidate_b.movements),
                          counterparty="Beispiel GmbH", counterparty_evidence_ids=("party-evidence",),
                          source_evidence=candidate_b.source_evidence + (PreviewEvidence("party-evidence", 1, "counterparty", "Beispiel GmbH", "page 1"),))
        self.store.replace_import_preview_items(job_b.import_id, preview_b.revision,
                                                encode_preview(replace(preview_b, items=(ready_b,))))
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        self.workflow.resolve_import_item(job_b.import_id,
                                          ConflictDecision(ready_b.candidate_id, "accept", candidate_revision=ready_b.revision),
                                          preview_b.revision)
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        item_b = preview_b.items[0]
        linked_item = replace(item_b, disposition="complement",
                              conflicts=(Conflict(ErrorCode.POSSIBLE_DUPLICATE, "gleicher Vorgang", item_b.candidate_id, event_id),))
        self.store.replace_import_preview_items(job_b.import_id, preview_b.revision,
                                                encode_preview(replace(preview_b, items=(linked_item,))))
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        self.workflow.resolve_import_item(job_b.import_id,
                                          ConflictDecision(item_b.candidate_id, "link", target_id=event_id, candidate_revision=item_b.revision),
                                          preview_b.revision)
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        report_b = self.workflow.commit_import(CommitImport(job_b.import_id, preview_b.revision, "quantity-complement-commit"))
        self.assertEqual(report_b.linked_event_ids, (event_id,))
        stored = self.store.load_event(event_id)
        self.assertEqual(len(stored.positions), 2)
        self.assertEqual(stored.event.counterparty, "Beispiel GmbH")
        self.assertEqual(len([value for value in stored.contributions if value.import_id == job_b.import_id and value.field_name.startswith("position:") and value.action == "create"]), 1)
        self.assertEqual(len(stored.document_ids), 2)

        rollback = self.workflow.preview_rollback(RollbackSelection((job_b.import_id,)))
        result = self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "quantity-complement-rollback"))
        self.assertEqual(result.retained_event_ids, (event_id,))
        self.assertEqual(len(self.store.load_event(event_id).positions), 1)
        rolled_back = self.store.load_event(event_id).event
        self.assertIsNone(rolled_back.counterparty)
        connection = self.store.connect()
        try:
            self.assertIsNone(connection.execute("SELECT counterparty_key FROM events WHERE event_id=?", (event_id,)).fetchone()[0])
        finally:
            connection.close()
        self.assertEqual(set(self.store.load_event(event_id).document_ids), {uploaded_a.document.document_id})
        self.assertNotIn(uploaded_b.document.document_id, self.store.load_event(event_id).document_ids)

    def test_complement_position_conflict_is_reported_and_atomic(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        _, job_a, preview_a = self._ready_preview(name="conflict-primary.pdf")
        item_a = preview_a.items[0]
        cash = next(value for value in item_a.movements if value.movement_type == "cash")
        partial_item = replace(item_a, movements=(cash,))
        self.store.replace_import_preview_items(job_a.import_id, preview_a.revision,
                                                encode_preview(replace(preview_a, items=(partial_item,))))
        preview_a = self.workflow.get_import_preview(job_a.import_id)
        report_a = self.workflow.commit_import(CommitImport(job_a.import_id, preview_a.revision, "conflict-primary-commit"))
        event_id = report_a.created_event_ids[0]
        before = self.store.load_event(event_id)

        _, job_b, preview_b = self._ready_preview(name="conflicting-complement.pdf")
        item_b = preview_b.items[0]
        cash_b = next(value for value in item_b.movements if value.movement_type == "cash")
        wrong_cash = replace(cash_b, amount=ExactValue("999"))
        mismatched = replace(item_b, movements=tuple(wrong_cash if value == cash_b else value for value in item_b.movements),
                             disposition="complement",
                             conflicts=(Conflict(ErrorCode.POSSIBLE_DUPLICATE, "gleicher Vorgang", item_b.candidate_id, event_id),))
        classified = self.workflow._classify_candidates((mismatched,), job_b.import_id)[0]
        self.assertEqual(classified.disposition, "conflict")
        self.assertTrue(any(value.code == ErrorCode.SOURCE_CONFLICT and "abweichenden Geld-/Stückbetrag" in value.message
                            for value in classified.conflicts))
        self.store.replace_import_preview_items(job_b.import_id, preview_b.revision,
                                                encode_preview(replace(preview_b, items=(mismatched,))))
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        self.workflow.resolve_import_item(job_b.import_id,
                                          ConflictDecision(item_b.candidate_id, "link", target_id=event_id, candidate_revision=item_b.revision),
                                          preview_b.revision)
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        with self.assertRaises(ApplicationError) as conflict:
            self.workflow.commit_import(CommitImport(job_b.import_id, preview_b.revision, "conflicting-complement-commit"))
        self.assertEqual(conflict.exception.code, ErrorCode.SOURCE_CONFLICT)
        self.assertEqual(self.store.load_event(event_id).positions, before.positions)
        self.assertEqual(self.store.load_event(event_id).document_ids, before.document_ids)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT status FROM imports WHERE import_id=?", (job_b.import_id,)).fetchone()[0], "preview")
        finally:
            connection.close()

    def test_identical_file_reimport_requires_link_and_does_not_duplicate_booking(self):
        first_upload, first_job, first_preview = self._ready_preview(name="original.pdf")
        first_report = self.workflow.commit_import(CommitImport(first_job.import_id, first_preview.revision, "original-commit"))

        repeated_upload = self._upload(name="renamed-copy.pdf")
        self.assertTrue(repeated_upload.identical_content_already_stored)
        self.assertEqual(repeated_upload.document.document_id, first_upload.document.document_id)
        repeated_job = self.workflow.wait(
            self.workflow.start_import(ImportStart((repeated_upload.document.document_id,))).job_id, 10
        )
        repeated_preview = self.workflow.get_import_preview(repeated_job.import_id)
        self.assertEqual(len(repeated_preview.items), 1)
        candidate = repeated_preview.items[0]
        self.assertEqual(candidate.disposition, "conflict")
        self.assertEqual(candidate.conflicts[0].related_event_id, first_report.event_ids[0])

        decision = ConflictDecision(candidate.candidate_id, "link", target_id=first_report.event_ids[0], candidate_revision=candidate.revision)
        repeated_preview = self.workflow.resolve_import_item(repeated_job.import_id, decision, repeated_preview.revision)
        report = self.workflow.commit_import(CommitImport(repeated_job.import_id, repeated_preview.revision, "repeat-commit"))

        self.assertEqual(report.created_event_ids, ())
        self.assertEqual(report.linked_event_ids, first_report.event_ids)
        stored = self.store.load_event(first_report.event_ids[0])
        self.assertEqual(stored.document_ids, (first_upload.document.document_id,))
        self.assertEqual(len(stored.positions), 2)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT count(*) FROM positions").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT count(*) FROM import_contributions WHERE import_id=? AND event_id=? AND field_name LIKE 'position:%' AND action='link'",
                                                 (repeated_job.import_id, first_report.event_ids[0])).fetchone()[0], 2)
        finally:
            connection.close()

    def test_preview_candidate_order_is_canonical_and_reference_conflicts_are_held(self):
        uploaded = self._upload(name="multi.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(len(preview.items), 1)
        item = preview.items[0]
        from dataclasses import replace
        duplicate = replace(item, candidate_id="zz-second", references=tuple((key, "VALID-REF-0001" if key == "bank_reference" else "RECOGNIZED" if key == "bank_reference_status" else value) for key, value in item.references))
        first = replace(item, references=tuple((key, "VALID-REF-0001" if key == "bank_reference" else "RECOGNIZED" if key == "bank_reference_status" else value) for key, value in item.references))
        forward = self.workflow._classify_candidates((duplicate, first))
        reverse = self.workflow._classify_candidates((first, duplicate))
        self.assertEqual(tuple(value.candidate_id for value in forward), tuple(value.candidate_id for value in reverse))
        self.assertEqual(sum(value.disposition == "conflict" for value in forward), 0)
        mismatch = replace(duplicate, movements=tuple(replace(value, amount=type(value.amount)("-127") if value.movement_type == "cash" else value.amount) for value in duplicate.movements))
        conflict_preview = self.workflow._classify_candidates((first, mismatch))
        self.assertTrue(any(value.conflicts for value in conflict_preview))

    def test_stale_preview_rejected_after_another_import_commit(self):
        _, first, first_preview = self._ready_preview(name="one.pdf")
        _, second, second_preview = self._ready_preview(name="two.pdf")
        self.workflow.commit_import(CommitImport(first.import_id, first_preview.revision, "stale-first"))
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.commit_import(CommitImport(second.import_id, second_preview.revision, "stale-second"))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        finally:
            connection.close()

    def test_concurrent_commit_requests_with_same_request_id_commit_once(self):
        uploaded, job, preview = self._ready_preview()
        command = CommitImport(job.import_id, preview.revision, "concurrent-request")
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = tuple(executor.map(self.workflow.commit_import, (command, command)))
        self.assertEqual(sum(not value.replayed for value in results), 1)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT count(*) FROM operations WHERE request_id='concurrent-request'").fetchone()[0], 1)
        finally:
            connection.close()

    def test_commit_fault_rolls_back_every_write(self):
        uploaded, job, preview = self._ready_preview()
        original = self.store._insert_import_event
        def fail_after_insert(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("synthetic fault after event insert")
        self.store._insert_import_event = fail_after_insert
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "faulted"))
        connection = self.store.connect()
        try:
            for table in ("events", "positions", "event_components", "event_documents", "import_contributions", "operations", "balance_index"):
                self.assertEqual(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
            self.assertEqual(connection.execute("SELECT status FROM imports WHERE import_id=?", (job.import_id,)).fetchone()[0], "preview")
        finally:
            connection.close()
        self.store._insert_import_event = original
        _, repeat_job, repeat_preview = self._ready_preview(name="same-source-after-rollback.pdf")
        reimported = self.workflow.commit_import(CommitImport(repeat_job.import_id, repeat_preview.revision, "rollback-source-reimport"))
        self.assertEqual(len(reimported.created_event_ids), 1)
        self.assertEqual(self.workflow.get_document(uploaded.document.document_id).content, make_text_pdf(COMDIRECT_BUY))

    def _committed_import_for_rollback_preview(self, request_id):
        _, job, preview = self._ready_preview()
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, request_id))
        return job.import_id

    def test_rollback_preview_computes_impact_without_holding_the_write_lock(self):
        import sqlite3

        import_id = self._committed_import_for_rollback_preview("rollback-preview-no-lock")
        original = SQLiteStore._rollback_impact
        written = []

        def impact_while_other_writer_runs(connection, import_ids):
            # Nutzerbefund 17. November 2026: „Vorschau verwerfen“ scheiterte mit „database is locked“,
            # während eine Rücknahmevorschau rechnete. Ein anderer Schreiber muss sofort durchkommen.
            other = sqlite3.connect(self.store.path, isolation_level=None, timeout=0.1)
            try:
                other.execute("BEGIN IMMEDIATE")
                other.execute("DELETE FROM rollback_plans WHERE 0")
                other.execute("COMMIT")
                written.append(True)
            finally:
                other.close()
            return original(connection, import_ids)

        with patch.object(SQLiteStore, "_rollback_impact", staticmethod(impact_while_other_writer_runs)):
            plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.assertEqual(written, [True])
        self.assertTrue(plan.affected_event_ids)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT data_revision FROM rollback_plans WHERE plan_id=?",
                                                (plan.plan_id,)).fetchone()[0], plan.revision)
        finally:
            connection.close()

    def test_rollback_preview_is_refused_when_data_changes_during_computation(self):
        import_id = self._committed_import_for_rollback_preview("rollback-preview-stale")
        original = SQLiteStore._rollback_impact

        def impact_with_concurrent_change(connection, import_ids):
            result = original(connection, import_ids)
            with self.store.transaction() as writer:
                writer.execute("UPDATE app_state SET data_revision=data_revision+1 WHERE singleton=1")
            return result

        with patch.object(SQLiteStore, "_rollback_impact", staticmethod(impact_with_concurrent_change)):
            with self.assertRaises(ApplicationError) as stale:
                self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM rollback_plans").fetchone()[0], 0,
                             "Ein während der Berechnung veralteter Plan wird nicht gespeichert")
        finally:
            connection.close()

    def test_rollback_preview_execution_replay_staleness_and_reopen(self):
        from datetime import date

        self.store.record_opening(OpeningBalanceInput("rollback-cash-opening", self.cash.account_id, date(2026, 1, 1), currency="EUR", amount=ExactValue("1000")))
        self.store.record_opening(OpeningBalanceInput("rollback-position-opening", self.depot.account_id, date(2026, 1, 1), instrument_id=self.instrument.instrument_id, quantity=ExactValue("5")))
        with self.store.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            self.store._rebuild_balance_index(connection, revision)
        _, job, preview = self._ready_preview()
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "rollback-source-commit"))
        connection = self.store.connect()
        try:
            components = connection.execute("SELECT component_id FROM event_components WHERE event_id=?", (committed.created_event_ids[0],)).fetchall()
            self.assertEqual(len(components), 1)
            self.assertTrue(connection.execute("SELECT 1 FROM import_contributions WHERE event_id=? AND field_name LIKE 'component:%'", (committed.created_event_ids[0],)).fetchone())
            after_import_index = tuple(tuple(row) for row in connection.execute("SELECT account_id,asset_key,as_of,value_decimal,data_revision FROM balance_index ORDER BY account_id,asset_key,as_of"))
            self.assertIn((self.cash.account_id, "CURRENCY:EUR", "2026-07-01", "873.5", committed.data_revision), after_import_index)
            self.assertIn((self.depot.account_id, f"INSTRUMENT:{self.instrument.instrument_id}", "2026-07-01", "5.125", committed.data_revision), after_import_index)
        finally:
            connection.close()
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertEqual(plan.affected_event_ids, committed.created_event_ids)
        self.assertTrue(plan.affected_contribution_ids)
        self.assertTrue(any(self.cash.account_id in item and "CURRENCY:EUR" in item for item in plan.balance_impacts))
        connection = self.store.connect()
        try:
            self.assertEqual(tuple(tuple(row) for row in connection.execute("SELECT account_id,asset_key,as_of,value_decimal,data_revision FROM balance_index ORDER BY account_id,asset_key,as_of")), after_import_index)
        finally:
            connection.close()
        command = ExecuteRollback(plan.plan_id, plan.revision, "rollback-source-once")
        report = self.workflow.execute_rollback(command)
        self.assertEqual(report.removed_import_ids, (job.import_id,))
        self.assertEqual(report.removed_event_ids, committed.created_event_ids)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM event_components WHERE event_id=?", (committed.created_event_ids[0],)).fetchone()[0], 0)
            final_balances = {(row["account_id"], row["asset_key"], row["value_decimal"]) for row in connection.execute("SELECT account_id,asset_key,value_decimal FROM balance_index")}
            self.assertEqual(final_balances, {(self.cash.account_id, "CURRENCY:EUR", "1000"),
                                               (self.depot.account_id, f"INSTRUMENT:{self.instrument.instrument_id}", "5")})
        finally:
            connection.close()
        history_after_rollback = self.store.list_balance_history((self.cash.account_id,), currency="EUR")
        self.assertEqual(tuple((point.as_of, point.value) for point in history_after_rollback.items),
                         ((date(2026, 1, 1), ExactValue("1000")),))
        self.assertTrue(self.workflow.execute_rollback(command).replayed)
        with self.assertRaises(ApplicationError) as reused:
            self.workflow.execute_rollback(ExecuteRollback("different-plan", plan.revision, "rollback-source-once"))
        self.assertEqual(reused.exception.code, ErrorCode.REQUEST_ID_REUSED)
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-source-again"))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        self.workflow.close()
        reopened_store = SQLiteStore(self.root / "v10.sqlite")
        self.workflow = ImportWorkflow(reopened_store, self.root)
        self.assertTrue(self.workflow.execute_rollback(command).replayed)
        summary = self.workflow.list_imports().items[0]
        self.assertEqual(summary.import_status, "rolled_back")
        self.assertEqual(summary.job_status, "completed")
        self.assertTrue(summary.committed)  # Historische erfolgreiche Übernahme; aktueller Zustand steht in import_status.
        connection = reopened_store.connect()
        try:
            self.assertEqual(connection.execute("SELECT status FROM imports WHERE import_id=?", (job.import_id,)).fetchone()[0], "rolled_back")
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT count(*) FROM balance_index").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT count(*) FROM operations WHERE request_id='rollback-source-once'").fetchone()[0], 1)
        finally:
            connection.close()

    def test_rollback_shared_evidence_orders_and_auto_instrument_lifecycle(self):
        source = """comdirect\nWertpapierkauf\nDepotnummer: 123456\nWKN: A2H57N\nISIN: LU1681041973\nStk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973\nIBAN DE00000000000000000001\nValuta 02.05.2025\nZu Ihren Lasten EUR 49,92\nReferenz: A2HROLLBACK01"""

        def ready(text, name):
            uploaded = self._upload(text, name)
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
            preview = self.workflow.get_import_preview(job.import_id)
            item = preview.items[0]
            self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
            return job, self.workflow.get_import_preview(job.import_id)

        job_a, preview_a = ready(source, "rollback-a.pdf")
        report_a = self.workflow.commit_import(CommitImport(job_a.import_id, preview_a.revision, "rollback-a-commit"))
        instrument_id = report_a.created_instrument_ids[0]
        writer = PdfWriter(clone_from=BytesIO(make_text_pdf(source)))
        writer.add_metadata({"/Title": "zweiter Beleg"})
        second_pdf = BytesIO()
        writer.write(second_pdf)
        uploaded_b = self.workflow.upload_document(DocumentUpload("rollback-b.pdf", second_pdf.getvalue()))
        job_b = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded_b.document.document_id,))).job_id, 10)
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        item_b = preview_b.items[0]
        from dataclasses import replace
        linked = replace(item_b, review_status="complete_candidate", missing_fields=(), disposition="complement",
                         movements=tuple(replace(value, account_assignment="exact_identifier") for value in item_b.movements),
                         original_text=self.store.load_event(report_a.event_ids[0]).event.original_text,
                         conflicts=(Conflict(ErrorCode.POSSIBLE_DUPLICATE, "same purchase", item_b.candidate_id, report_a.event_ids[0]),))
        from portman_v10.infrastructure.preview_codec import encode_preview
        self.store.replace_import_preview_items(job_b.import_id, preview_b.revision, encode_preview(replace(preview_b, items=(linked,))))
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        self.workflow.resolve_import_item(job_b.import_id, ConflictDecision(item_b.candidate_id, "link", target_id=report_a.event_ids[0], candidate_revision=item_b.revision), preview_b.revision)
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        self.workflow.commit_import(CommitImport(job_b.import_id, preview_b.revision, "rollback-b-commit"))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at) VALUES('later-field',?,?,?,'import','event','original_text','set',NULL,'Belegergänzung','2026-11-07T00:00:00+01:00')",
                               (job_b.import_id, report_a.event_ids[0], uploaded_b.document.document_id))
            connection.execute("UPDATE events SET original_text='Manuelle spätere Notiz',revision=revision+1 WHERE event_id=?", (report_a.event_ids[0],))
            connection.execute("INSERT INTO import_contributions(contribution_id,event_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES('manual-later-field',?,'manual','event','original_text','set','Manuelle spätere Notiz','2026-11-07T00:00:00+01:00')", (report_a.event_ids[0],))

        # A zurücknehmen: der von B belegte Kauf und das Instrument bleiben erhalten.
        plan_a = self.workflow.preview_rollback(RollbackSelection((job_a.import_id,)))
        self.assertNotIn(instrument_id, plan_a.removable_instrument_ids)
        rollback_a = self.workflow.execute_rollback(ExecuteRollback(plan_a.plan_id, plan_a.revision, "rollback-a"))
        self.assertEqual(rollback_a.retained_event_ids, report_a.event_ids)
        self.assertEqual(self.store.match_instrument_identifier("ISIN", "standard", "LU1681041973"), (instrument_id,))

        # Nach B verschwindet das letzte aktive Ereignis; die instrumenteigene Importherkunft erlaubt Bereinigung.
        plan_b = self.workflow.preview_rollback(RollbackSelection((job_b.import_id,)))
        self.assertIn(instrument_id, plan_b.removable_instrument_ids)
        rollback_b = self.workflow.execute_rollback(ExecuteRollback(plan_b.plan_id, plan_b.revision, "rollback-b"))
        self.assertEqual(rollback_b.retained_event_ids, report_a.event_ids)
        retained_event = self.store.load_event(report_a.event_ids[0])
        self.assertEqual(retained_event.event.original_text, "Manuelle spätere Notiz")
        self.assertEqual(retained_event.positions, ())
        self.assertEqual(self.store.match_instrument_identifier("ISIN", "standard", "LU1681041973"), ())

    def test_rollback_retains_manually_edited_import_instrument(self):
        source = """comdirect\nWertpapierkauf\nDepotnummer: 123456\nWKN: A2H57N\nISIN: LU1681041973\nStk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973\nIBAN DE00000000000000000001\nValuta 02.05.2025\nZu Ihren Lasten EUR 49,92\nReferenz: A2HMANUAL01"""
        _, job, preview = self._ready_preview(source, "rollback-manual-instrument.pdf")
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "rollback-manual-commit"))
        instrument_id = report.created_instrument_ids[0]
        instrument = self.store.get_instrument(instrument_id)
        self.store.save_instrument(InstrumentInput("Manuell bearbeitet", instrument.asset_type, instrument_id=instrument_id), instrument.revision)
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertNotIn(instrument_id, plan.removable_instrument_ids)
        result = self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-manual"))
        self.assertEqual(result.removed_instrument_ids, ())
        self.assertEqual(self.store.get_instrument(instrument_id).name, "Manuell bearbeitet")

    def test_rollback_creator_keeps_auto_instrument_used_by_another_import(self):
        source_a = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: A2H57N
ISIN: LU1681041973
Stk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973
IBAN DE00000000000000000001
Valuta 02.05.2025
Zu Ihren Lasten EUR 49,92
Referenz: A2HSEPARATE01"""
        _, job_a, preview_a = self._ready_preview(source_a, "separate-a.pdf")
        report_a = self.workflow.commit_import(CommitImport(job_a.import_id, preview_a.revision, "separate-a-commit"))
        instrument_id = report_a.created_instrument_ids[0]
        source_b = source_a.replace("02.05.2025", "03.05.2025").replace("A2HSEPARATE01", "A2HSEPARATE02")
        _, job_b, preview_b = self._ready_preview(source_b, "separate-b.pdf")
        self.assertEqual(preview_b.items[0].instrument_resolution, "existing")
        report_b = self.workflow.commit_import(CommitImport(job_b.import_id, preview_b.revision, "separate-b-commit"))
        plan_a = self.workflow.preview_rollback(RollbackSelection((job_a.import_id,)))
        self.assertNotIn(instrument_id, plan_a.removable_instrument_ids)
        rolled_a = self.workflow.execute_rollback(ExecuteRollback(plan_a.plan_id, plan_a.revision, "separate-a-rollback"))
        self.assertEqual(rolled_a.removed_event_ids, report_a.created_event_ids)
        self.assertIsNotNone(self.store.load_event(report_b.created_event_ids[0]))
        self.assertEqual(self.store.match_instrument_identifier("ISIN", "standard", "LU1681041973"), (instrument_id,))

    def test_rollback_shared_event_second_source_first_then_creator(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = COMDIRECT_BUY + "\nVermerk A"
        uploaded_a, job_a, preview_a = self._ready_preview(source, "order-a.pdf")
        report_a = self.workflow.commit_import(CommitImport(job_a.import_id, preview_a.revision, "order-a-commit"))
        uploaded_b = self._upload(source.replace("Vermerk A", "Vermerk B"), "order-b.pdf")
        job_b = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded_b.document.document_id,))).job_id, 10)
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        item_b = preview_b.items[0]
        linked = replace(item_b, review_status="complete_candidate", missing_fields=(), disposition="complement",
                          movements=tuple(replace(value, account_assignment="exact_identifier") for value in item_b.movements),
                          original_text=self.store.load_event(report_a.event_ids[0]).event.original_text,
                          conflicts=(Conflict(ErrorCode.POSSIBLE_DUPLICATE, "gleiche Referenz", item_b.candidate_id, report_a.event_ids[0]),))
        self.store.replace_import_preview_items(job_b.import_id, preview_b.revision, encode_preview(replace(preview_b, items=(linked,))))
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        self.workflow.resolve_import_item(job_b.import_id, ConflictDecision(item_b.candidate_id, "link", target_id=report_a.event_ids[0], candidate_revision=item_b.revision), preview_b.revision)
        preview_b = self.workflow.get_import_preview(job_b.import_id)
        self.workflow.commit_import(CommitImport(job_b.import_id, preview_b.revision, "order-b-commit"))

        event_id = report_a.event_ids[0]
        self.workflow.classify_cash_flow(CashFlowClassificationInput(
            event_id, "external_outflow", self.store.check_integrity().data_revision,
        ))
        plan_a = self.workflow.preview_rollback(RollbackSelection((job_a.import_id,)))
        self.assertTrue(any("manueller Einordnung" in reason for reason in plan_a.retained_reasons), plan_a.retained_reasons)
        first_a_rollback = self.workflow.execute_rollback(ExecuteRollback(plan_a.plan_id, plan_a.revision, "order-a-first-rollback"))
        self.assertEqual(first_a_rollback.retained_event_ids, report_a.event_ids)
        self.workflow.clear_cash_flow_classification(ClearCashFlowClassificationInput(
            event_id, first_a_rollback.data_revision,
        ))

        # Die aktive Zweitquelle hält die Buchung auch nach Aufhebung der manuellen Klassifikation.
        retry_a = self.workflow.preview_rollback(RollbackSelection((job_a.import_id,)))
        self.assertTrue(any("weiterem aktivem Importbeleg" in reason for reason in retry_a.retained_reasons))
        retained_a = self.workflow.execute_rollback(ExecuteRollback(retry_a.plan_id, retry_a.revision, "order-a-retry-with-b"))
        self.assertEqual(retained_a.retained_event_ids, report_a.event_ids)
        self.assertEqual(len(self.store.load_event(event_id).positions), 2)

        # Werden beide verbliebenen Herkunftsbeiträge ausgewählt, kann die gemeinsame Buchung entfallen.
        plan_all_sources = self.workflow.preview_rollback(RollbackSelection((job_a.import_id, job_b.import_id)))
        report_all_sources = self.workflow.execute_rollback(ExecuteRollback(
            plan_all_sources.plan_id, plan_all_sources.revision, "order-a-and-b-final-rollback",
        ))
        self.assertEqual(report_all_sources.removed_event_ids, report_a.event_ids)
        self.assertIsNone(self.store.load_event(report_a.event_ids[0]))
        # Interne Originale bleiben über Import-/Jobhistorie referenziert und externe Quelldateien werden nie gelöscht.
        self.assertEqual(self.workflow.get_document(uploaded_a.document.document_id).metadata.document_id, uploaded_a.document.document_id)
        self.assertEqual(self.workflow.get_document(uploaded_b.document.document_id).metadata.document_id, uploaded_b.document.document_id)

    def test_rollback_all_retains_manual_opening_and_fault_is_atomic(self):
        from datetime import date

        opening = self.store.record_opening(OpeningBalanceInput(
            "manual-cash-opening", self.cash.account_id, date(2026, 1, 1), currency="EUR", amount=ExactValue("500")))
        source = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: A2H57N
ISIN: LU1681041973
Stk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973
IBAN DE00000000000000000001
Valuta 02.05.2025
Zu Ihren Lasten EUR 49,92
Referenz: A2HALL0001"""
        _, job, preview = self._ready_preview(source, "all-import.pdf")
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "all-import-commit"))
        created_instrument = committed.created_instrument_ids[0]
        _, job_b, preview_b = self._ready_preview(name="all-selection-second-import.pdf")
        committed_b = self.workflow.commit_import(CommitImport(job_b.import_id, preview_b.revision, "all-selection-second-commit"))
        selected_plan = self.workflow.preview_rollback(RollbackSelection((job.import_id, job_b.import_id)))
        self.assertEqual(set(selected_plan.import_ids), {job.import_id, job_b.import_id})
        plan = self.workflow.preview_rollback(RollbackSelection(all_imports=True))
        self.assertEqual(plan.import_ids, tuple(sorted((job.import_id, job_b.import_id))))
        self.assertTrue(plan.balance_impacts)
        original_rebuild = self.store._rebuild_balance_index

        def fail_during_index(connection, revision):
            original_rebuild(connection, revision)
            raise RuntimeError("synthetic rollback failure after index write")

        self.store._rebuild_balance_index = fail_during_index
        with self.assertRaises(ApplicationError) as failed:
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "all-rollback-fault"))
        self.assertEqual(failed.exception.code, ErrorCode.STORAGE_ERROR)
        self.store._rebuild_balance_index = original_rebuild
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT status FROM imports WHERE import_id=?", (job.import_id,)).fetchone()[0], "committed")
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 3)
            self.assertEqual(connection.execute("SELECT count(*) FROM operations WHERE request_id='all-rollback-fault'").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM instruments WHERE instrument_id=?", (created_instrument,)).fetchone()[0], 1)
        finally:
            connection.close()
        report = self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "all-rollback-retry"))
        self.assertEqual(set(report.removed_event_ids), set((*committed.created_event_ids, *committed_b.created_event_ids)))
        self.assertIsNotNone(self.store.load_event(opening.event_id))
        self.assertEqual(self.store.get_opening(opening.opening_id).source_kind, "manual")
        opening_audit = self.store.list_audit_changes(entity_type="opening", entity_id=opening.opening_id)
        self.assertEqual(len(opening_audit.items), 1)
        self.assertIsNotNone(self.store.get_account(self.cash.account_id))
        self.assertIsNotNone(self.store.get_instrument(self.instrument.instrument_id))
        self.assertEqual(self.store.match_instrument_identifier("ISIN", "standard", "LU1681041973"), ())

    def test_rollback_preview_reports_and_blocks_later_correction_dependency(self):
        _, job, preview = self._ready_preview(name="dependency-import.pdf")
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "dependency-commit"))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,completeness,correction_of_event_id,revision) VALUES('manual-correction','correction','2026-07-03','complete',?,1)", (committed.created_event_ids[0],))
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertTrue(any("späterer Korrektur" in dependency for dependency in plan.unresolved_dependencies))
        with self.assertRaises(ApplicationError) as blocked:
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "dependency-rollback"))
        self.assertEqual(blocked.exception.code, ErrorCode.DEPENDENCY_CONFLICT)
        self.assertIsNotNone(self.store.load_event(committed.created_event_ids[0]))

    def test_rollback_detects_transfer_using_lot_from_imported_acquisition(self):
        _, job, preview = self._ready_preview()
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "lot-origin-commit"))
        acquisition = self.store.load_event(report.created_event_ids[0])
        source_position = next(value for value in acquisition.positions if value.instrument_id)
        destination = self.store.save_account(AccountInput("Zieldepot", "position", "depot", "comdirect"), None)
        self.store.save_event(PersistedEventInput(
            EventInput("manual-lot-registration", "manual", date(2026, 7, 1)), (),
            lots=(AcquisitionLotInput("derived-lot", source_position.account_id, source_position.instrument_id,
                                      source_position.quantity, source_position.effective_date, None, None,
                                      source_position.position_id),),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput("later-transfer", "transfer", date(2026, 8, 1)),
            (PositionInput("transfer-position", destination.account_id, date(2026, 8, 1),
                           instrument_id=source_position.instrument_id, quantity=source_position.quantity),),
            lot_allocations=(LotAllocationInput("transfer-position", "derived-lot", source_position.account_id,
                                                destination.account_id, source_position.quantity, None),),
        ))

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertTrue(any("Herkunftslot wird von späterem Transfer later-transfer verwendet" in value
                            for value in plan.unresolved_dependencies))
        with self.assertRaises(ApplicationError) as conflict:
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "lot-origin-rollback"))
        self.assertEqual(conflict.exception.code, ErrorCode.DEPENDENCY_CONFLICT)
        self.assertEqual(self.store.load_event("later-transfer").lot_allocations[0].lot_id, "derived-lot")

    def test_depot_holding_fifo_cost_basis_follows_lot_transfer(self):
        _, job, preview = self._ready_preview()
        bought = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fifo-transfer-buy"))
        acquired = self.store.load_event(bought.created_event_ids[0])
        acquisition_position = next(value for value in acquired.positions if value.instrument_id)
        lot = acquired.lots[0]
        destination = self.store.save_account(AccountInput("FIFO Zieldepot", "position", "depot", "comdirect"), None)
        transfer_position = PositionInput("fifo-transfer-position", destination.account_id, date(2026, 7, 3),
                                           instrument_id=acquisition_position.instrument_id,
                                           quantity=acquisition_position.quantity)
        self.store.save_event(PersistedEventInput(
            EventInput("fifo-transfer-event", "transfer", date(2026, 7, 3)), (transfer_position,),
            lot_allocations=(LotAllocationInput(transfer_position.position_id, lot.lot_id,
                                                acquisition_position.account_id, destination.account_id,
                                                acquisition_position.quantity, None),),
        ))

        holding, = self.workflow.get_depot_holdings(date(2026, 7, 3), (destination.account_id,)).items

        self.assertEqual(holding.fifo_cost_status, "known")
        self.assertEqual(holding.fifo_cost_basis.to_storage_text(), "253/2")
        self.assertEqual(holding.fifo_fees.to_storage_text(), "3/2")

    def test_depot_holding_fifo_cost_basis_does_not_fill_unknown_cost_or_fee(self):
        position = PositionInput("unknown-cost-position", self.depot.account_id, date(2026, 7, 1),
                                 instrument_id=self.instrument.instrument_id, quantity=ExactValue("1"))
        self.store.save_event(PersistedEventInput(
            EventInput("unknown-cost-event", "BUY", date(2026, 7, 1)), (position,),
            lots=(AcquisitionLotInput("unknown-cost-lot", self.depot.account_id, self.instrument.instrument_id,
                                      ExactValue("1"), date(2026, 7, 1), None, None, position.position_id),),
        ))
        unknown_cost, = self.workflow.get_depot_holdings(date(2026, 7, 1), (self.depot.account_id,)).items
        self.assertEqual(unknown_cost.fifo_cost_status, "unknown")
        self.assertIsNone(unknown_cost.fifo_cost_basis)

        priced_instrument = self.store.save_instrument(InstrumentInput("Known cost fund", "fund", isin="LU0000000001"), None)
        priced_position = PositionInput("known-cost-position", self.depot.account_id, date(2026, 7, 2),
                                        instrument_id=priced_instrument.instrument_id, quantity=ExactValue("1"))
        self.store.save_event(PersistedEventInput(
            EventInput("known-cost-event", "BUY", date(2026, 7, 2)), (priced_position,),
            lots=(AcquisitionLotInput("known-cost-lot", self.depot.account_id, priced_instrument.instrument_id,
                                      ExactValue("1"), date(2026, 7, 2), ExactValue("20"), "EUR",
                                      priced_position.position_id),),
        ))
        known_cost = next(item for item in self.workflow.get_depot_holdings(date(2026, 7, 2), (self.depot.account_id,)).items
                          if item.instrument_id == priced_instrument.instrument_id)
        self.assertEqual(known_cost.fifo_cost_basis.to_storage_text(), "20/1")
        self.assertIsNone(known_cost.fifo_fees)
        self.assertIsNone(known_cost.fifo_fee_currency)

    def test_imported_tax_component_keeps_type_unknown_amount_and_evidence(self):
        from portman_v10.application.contracts import PreviewComponent
        from portman_v10.infrastructure.preview_codec import encode_preview

        _uploaded, job, preview = self._ready_preview(name="unknown-tax-component.pdf")
        item = preview.items[0]
        tax_component = PreviewComponent("tax", "solidarity_surcharge", None, "EUR", "explanatory", False,
                                         source_evidence_ids=("synthetic-tax-evidence",))
        item = replace(item, components=(*item.components, tax_component))
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(item,))))
        preview = self.workflow.get_import_preview(job.import_id)
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "unknown-tax-component-commit"))

        detail = self.store.get_transaction(report.created_event_ids[0])

        self.assertIn(("tax", "solidarity_surcharge", None, "EUR", ("synthetic-tax-evidence",)),
                      detail.component_details)
        activity = self.workflow.get_depot_activity(self.depot.account_id, self.instrument.instrument_id,
                                                    date(2026, 7, 1), date_from=date(2026, 7, 1))
        tax_line, = (line for line in activity.lines if line.category == "tax")
        self.assertEqual((tax_line.subtype, tax_line.amount, tax_line.completeness, tax_line.booking_count),
                         ("solidarity_surcharge", None, "unknown", 1))
        component, = (value for value in self.store.load_event(report.created_event_ids[0]).components
                      if value.subtype == "solidarity_surcharge")
        self.assertIsNone(component.amount)
        self.assertEqual(component.source_evidence_ids, ("synthetic-tax-evidence",))

    def test_gross_income_from_tax_notice_feeds_depot_activity_and_instrument_result(self):
        """V10-125: Ertrag brutto laut Steuermitteilung (other/gross_income) zählt, wenn eindeutig; Report-Geldbuchung mit
        Mitteilung ist Ertrag; abweichende Werte bleiben unbekannt; Verkauf (Erlös vor Steuern) ist kein Ertrag."""
        from portman_v10.domain.rational import RationalAmount

        _uploaded, job, _preview = self._ready_preview(name="gross-income-job.pdf")
        day = date(2026, 7, 1)

        def event(event_id, kind, cash, *gross):
            components = tuple(ComponentInput(f"{event_id}-gross-{index}", "other", ExactValue(value), "EUR", "gross_income", ())
                               for index, value in enumerate(gross))
            if kind != "SELL":
                components += (ComponentInput(f"{event_id}-tax", "tax", ExactValue("1"), "EUR", "CAPITAL_GAINS_TAX", ()),)
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, kind, day),
                (PositionInput(f"{event_id}-cash", self.cash.account_id, day, currency="EUR", amount=ExactValue(cash)),),
                components=components))

        event("gross-dividend", "DIVIDEND", "9", "10", "10")  # zwei Mitteilungen, gleicher Wert → einmal
        event("gross-report-row", "CASH_BOOKING", "4", "5")
        event("gross-sale", "SELL", "100", "100")
        with self.store.transaction() as connection:
            connection.executemany(
                "INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                ((event_id, job.import_id, self.depot.account_id, self.instrument.instrument_id)
                 for event_id in ("gross-dividend", "gross-report-row", "gross-sale")))

        lines = {(line.category, line.subtype): line for line in self.workflow.get_depot_activity(
            self.depot.account_id, self.instrument.instrument_id, day).lines}
        self.assertEqual((lines[("gross", None)].amount, lines[("gross", None)].booking_count, lines[("gross", None)].completeness),
                         (ExactValue("15"), 2, "complete"))
        self.assertEqual(lines[("net", None)].amount, ExactValue("13"), "Verkaufserlös ist kein Nettoertrag")
        result = self.workflow.get_instrument_result(self.instrument.instrument_id, day)
        gross_line = next(line for depot in result.depots for line in depot.lines if line.category == "income_gross")
        self.assertEqual((gross_line.amount, gross_line.completeness), (RationalAmount.from_decimal("15"), "complete"))

        event("gross-conflict", "DIVIDEND", "3", "4", "4.5")
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                               ("gross-conflict", job.import_id, self.depot.account_id, self.instrument.instrument_id))
        lines = {(line.category, line.subtype, line.currency): line for line in self.workflow.get_depot_activity(
            self.depot.account_id, self.instrument.instrument_id, day).lines}
        self.assertEqual((lines[("gross", None, None)].amount, lines[("gross", None, None)].completeness), (None, "unknown"),
                         "widersprüchliche Bruttowerte: unbekannt, nie geraten")
        self.assertEqual(lines[("gross", None, "EUR")].amount, ExactValue("15"))

    def test_depot_activity_sums_gross_net_tax_and_fee_once_per_event(self):
        _uploaded, job, _preview = self._ready_preview(name="activity-attribution-job.pdf")
        dividend = PersistedEventInput(
            EventInput("activity-dividend", "DIVIDEND", date(2026, 7, 1)),
            (PositionInput("activity-dividend-cash", self.cash.account_id, date(2026, 7, 1),
                           currency="EUR", amount=ExactValue("8")),),
            components=(
                ComponentInput("activity-gross", "gross", ExactValue("10"), "EUR", "gross_amount", ("gross-evidence",)),
                ComponentInput("activity-tax", "tax", ExactValue("1.5"), "EUR", "withholding_tax", ("tax-evidence",)),
                ComponentInput("activity-fee", "fee", ExactValue("0.5"), "EUR", "service_fee", ("fee-evidence",)),
            ),
        )
        advance_tax = PersistedEventInput(
            EventInput("activity-advance-tax", "CASH_BOOKING", date(2026, 7, 1)),
            (PositionInput("activity-advance-tax-cash", self.cash.account_id, date(2026, 7, 1),
                           currency="EUR", amount=ExactValue("-1.25")),),
            components=(ComponentInput("activity-advance-tax-component", "tax", ExactValue("1.25"), "EUR",
                                       "advance_tax", ("advance-tax-evidence",)),),
        )
        dividend_reversal_cash = PersistedEventInput(
            EventInput("activity-dividend-reversal-cash", "CASH_BOOKING", date(2026, 7, 2)),
            (PositionInput("activity-dividend-reversal-position", self.cash.account_id, date(2026, 7, 2),
                           currency="EUR", amount=ExactValue("-3")),),
        )
        purchase = PersistedEventInput(
            EventInput("activity-purchase", "BUY", date(2026, 7, 1)),
            (PositionInput("activity-purchase-cash", self.cash.account_id, date(2026, 7, 1),
                           currency="EUR", amount=ExactValue("-20.3")),
             PositionInput("activity-purchase-quantity", self.depot.account_id, date(2026, 7, 1),
                           instrument_id=self.instrument.instrument_id, quantity=ExactValue("1"))),
            components=(ComponentInput("activity-order-commission", "fee", ExactValue("0.3"), "EUR",
                                       "order_commission", ("commission-evidence",)),),
        )
        self.store.save_event(dividend)
        self.store.save_event(advance_tax)
        self.store.save_event(dividend_reversal_cash)
        self.store.save_event(purchase)
        _extra_upload, extra_job, _extra_preview = self._ready_preview(name="activity-attribution-second-import.pdf")
        with self.store.transaction() as connection:
            reversal_document_id = connection.execute(
                "SELECT d.document_id FROM import_job_documents d JOIN import_jobs j ON j.job_id=d.job_id "
                "WHERE j.import_id=? ORDER BY d.document_id LIMIT 1",
                (job.import_id,),
            ).fetchone()[0]
            connection.executemany(
                "INSERT OR IGNORE INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                ((event_id, job.import_id, self.depot.account_id, self.instrument.instrument_id)
                 for event_id in ("activity-dividend", "activity-advance-tax", "activity-purchase")),
            )
            connection.execute(
                "INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                ("activity-dividend", extra_job.import_id, self.depot.account_id, self.instrument.instrument_id),
            )
            connection.execute(
                "INSERT INTO dividend_reversal_links(link_id,import_id,candidate_id,document_id,original_event_id,cash_event_id,source_evidence_ids_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                ("activity-dividend-reversal", job.import_id, "activity-reversal-candidate", reversal_document_id,
                 "activity-dividend", "activity-dividend-reversal-cash", "[]", "2026-07-02T00:00:00+00:00"),
            )

        summary = self.workflow.get_depot_activity(self.depot.account_id, self.instrument.instrument_id,
                                                   date(2026, 7, 2), date_from=date(2026, 7, 1))
        lines = {(line.category, line.subtype, line.currency): line for line in summary.lines}

        self.assertEqual(summary.booking_count, 4)
        self.assertEqual(summary.completeness, "complete")
        self.assertEqual(lines[("gross", "gross_amount", "EUR")].amount, ExactValue("10"))
        self.assertEqual(lines[("net", None, "EUR")].amount, ExactValue("5"))
        self.assertEqual(lines[("net", None, "EUR")].booking_count, 2)
        self.assertEqual(lines[("tax", "withholding_tax", "EUR")].amount, ExactValue("1.5"))
        self.assertEqual(lines[("fee", "service_fee", "EUR")].amount, ExactValue("0.5"))
        self.assertEqual(lines[("tax", "advance_tax", "EUR")].amount, ExactValue("1.25"))
        self.assertEqual(lines[("fee", "order_commission", "EUR")].amount, ExactValue("0.3"))
        reversal_only = self.workflow.get_depot_activity(
            self.depot.account_id, self.instrument.instrument_id, date(2026, 7, 2), date_from=date(2026, 7, 2))
        self.assertEqual(reversal_only.booking_count, 1)
        self.assertEqual(reversal_only.lines[0].category, "net")
        self.assertEqual(reversal_only.lines[0].amount, ExactValue("-3"))

    def test_rollback_blocks_partial_transfer_using_multiple_lots_from_imported_position(self):
        _, job, preview = self._ready_preview()
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "multi-lot-origin-commit"))
        acquisition = self.store.load_event(report.created_event_ids[0])
        source_position = next(value for value in acquisition.positions if value.instrument_id)
        lot_ids = ("partial-transfer-lot-a", "partial-transfer-lot-b")
        with self.store.transaction() as connection:
            connection.executemany(
                "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,origin_position_id) VALUES(?,?,?,?,?,?)",
                ((lot_id, source_position.instrument_id, source_position.account_id, quantity,
                  source_position.effective_date.isoformat(), source_position.position_id)
                 for lot_id, quantity in zip(lot_ids, ("0.05", "0.075"))),
            )
        destination = self.store.save_account(AccountInput("Teiltransfer-Ziel", "position", "depot", "comdirect"), None)
        transfer_position = PositionInput("multi-lot-transfer-position", destination.account_id, date(2026, 8, 1),
                                          instrument_id=source_position.instrument_id, quantity=ExactValue("0.04"))
        self.store.save_event(PersistedEventInput(
            EventInput("multi-lot-partial-transfer", "transfer", date(2026, 8, 1)),
            (transfer_position,),
            lot_allocations=(
                LotAllocationInput(transfer_position.position_id, lot_ids[0], source_position.account_id,
                                   destination.account_id, ExactValue("0.02"), None),
                LotAllocationInput(transfer_position.position_id, lot_ids[1], source_position.account_id,
                                   destination.account_id, ExactValue("0.02"), None),
            ),
        ))

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertTrue(any("Herkunftslot wird von späterem Transfer multi-lot-partial-transfer verwendet" in value
                            for value in plan.unresolved_dependencies))
        with self.assertRaises(ApplicationError) as blocked:
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "multi-lot-partial-transfer-rollback"))
        self.assertEqual(blocked.exception.code, ErrorCode.DEPENDENCY_CONFLICT)
        self.assertIsNotNone(self.store.load_event(report.created_event_ids[0]))
        self.assertEqual(len(self.store.load_event("multi-lot-partial-transfer").lot_allocations), 2)

    def test_capital_action_dependency_blocks_rollback_of_origin_and_full_rollback_restores_lot(self):
        uploaded, job, preview = self._ready_preview()
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "capital-source-commit"))
        source_event = committed.created_event_ids[0]
        source = self.store.load_event(source_event)
        position = next(item for item in source.positions if item.instrument_id)
        target = self.store.save_instrument(InstrumentInput("Kapitalmaßnahme Ziel", "equity"))
        lot = source.lots[0].lot_id
        self.store.apply_capital_action(CapitalActionInput("capital-source-action", "spin_off", date(2026,8,1),
            self.depot.account_id, position.instrument_id, self.depot.account_id, target.instrument_id,
            position.quantity, ExactValue("1"), "Synthetischer Spin-off", self.store.check_integrity().data_revision,
            ((lot, "0.1"),)))
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertEqual(plan.affected_event_ids, (source_event,))
        connection = self.store.connect()
        try:
            persisted_lots = [tuple(row) for row in connection.execute("SELECT lot_id,event_id,source_position_id FROM corporate_action_lot_sources")]
        finally:
            connection.close()
        self.assertEqual(persisted_lots[0][1], "capital-source-action")
        self.assertTrue(any("späterer Kapitalmaßnahme capital-source-action" in item for item in plan.unresolved_dependencies))
        with self.assertRaises(ApplicationError) as blocked:
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "capital-source-blocked"))
        self.assertEqual(blocked.exception.code, ErrorCode.DEPENDENCY_CONFLICT)

    def test_sale_lot_allocation_blocks_rollback_of_origin_purchase(self):
        _, buy_job, buy_preview = self._ready_preview(name="fifo-buy-origin.pdf")
        preview_fee, = (component for component in buy_preview.items[0].components if component.category == "fee")
        self.assertTrue(preview_fee.source_evidence_ids)
        self.assertTrue(set(preview_fee.source_evidence_ids).issubset(
            {evidence.evidence_id for evidence in buy_preview.items[0].source_evidence}))
        buy = self.workflow.commit_import(CommitImport(buy_job.import_id,buy_preview.revision,"fifo-buy-commit"))
        event_id = buy.created_event_ids[0]
        lot_id = self.store.load_event(event_id).lots[0].lot_id
        acquisition = self.store.get_transaction(event_id)
        self.assertEqual(acquisition.acquisition_lot_fees, ((lot_id, ExactValue("1.5"), "EUR"),))
        fee_component, = (component for component in acquisition.component_details if component[0] == "fee")
        self.assertTrue(set(preview_fee.source_evidence_ids).issubset(set(fee_component[4])))
        buy_holding, = self.workflow.get_depot_holdings(date(2026, 7, 1), (self.depot.account_id,)).items
        self.assertEqual(buy_holding.fifo_cost_status, "known")
        self.assertEqual(buy_holding.fifo_cost_basis.to_storage_text(), "253/2")
        self.assertEqual(buy_holding.fifo_fees.to_storage_text(), "3/2")
        activity = self.workflow.get_depot_activity(self.depot.account_id, self.instrument.instrument_id,
                                                    date(2026, 7, 1), date_from=date(2026, 7, 1))
        fee_line, = (line for line in activity.lines if line.category == "fee")
        self.assertEqual((fee_line.currency, fee_line.amount, fee_line.completeness),
                         ("EUR", ExactValue("1.5"), "complete"))
        sale_text = """comdirect
Wertpapierverkauf
Depotnummer: 123456
Stk. 0,050 Fonds, WKN / ISIN: ABC123 / DE0008474511
IBAN DE00000000000000000001
Zu Ihren Gunsten EUR 60,00
Valuta 02.07.2026
Referenz: FIFOSELL0001"""
        uploaded_sale = self._upload(sale_text,"fifo-sale.pdf")
        sale_job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded_sale.document.document_id,))).job_id,10)
        sale_preview = self.workflow.get_import_preview(sale_job.import_id)
        sale_item = sale_preview.items[0]
        self.workflow.resolve_import_item(sale_job.import_id,ConflictDecision(sale_item.candidate_id,"accept",candidate_revision=sale_item.revision),sale_preview.revision)
        sale_preview = self.workflow.get_import_preview(sale_job.import_id)
        sale = self.workflow.commit_import(CommitImport(sale_job.import_id,sale_preview.revision,"fifo-sale-commit"))
        detail = self.store.get_transaction(sale.created_event_ids[0])
        self.assertEqual(len(detail.sale_allocations),1)
        self.assertEqual(detail.sale_allocations[0][0:3],(lot_id,1,ExactValue("0.05")))
        self.assertIsNone(detail.sale_allocations[0][3])
        self.assertEqual(len(detail.sale_fee_allocations), 1)
        self.assertEqual(detail.sale_fee_allocations[0][:2], (lot_id, 1))
        self.assertEqual(detail.sale_fee_allocations[0][2].to_storage_text(), "3/5")
        remaining_holding, = self.workflow.get_depot_holdings(date(2026, 7, 2), (self.depot.account_id,)).items
        self.assertEqual(remaining_holding.fifo_cost_basis.to_storage_text(), "759/10")
        self.assertEqual(remaining_holding.fifo_fees.to_storage_text(), "9/10")
        self.assertEqual(detail.sale_review[0],"unknown_costs")
        rollback = self.workflow.preview_rollback(RollbackSelection((buy_job.import_id,)))
        self.assertTrue(any("Verkauf" in value for value in rollback.unresolved_dependencies))
        with self.assertRaises(ApplicationError) as conflict:
            self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id,rollback.revision,"fifo-buy-rollback"))
        self.assertEqual(conflict.exception.code,ErrorCode.DEPENDENCY_CONFLICT)

    def test_rollback_keeps_manually_classified_imported_booking(self):
        _, job, preview = self._ready_preview()
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "manual-flow-commit"))
        event_id = committed.created_event_ids[0]
        revision = self.workflow.list_imports().data_revision
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "expense", revision))
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertEqual(plan.unresolved_dependencies, ())
        report = self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "manual-flow-rollback"))
        self.assertEqual(report.retained_event_ids, (event_id,))
        self.assertIsNotNone(self.store.load_event(event_id))
        self.assertGreater(len(self.store.load_event(event_id).positions), 0)
        self.assertEqual(self.store.get_transaction(event_id).summary.cash_flow_classification, "expense")

    def test_rollback_retains_manual_transfer_pair_when_imported_leg_is_selected(self):
        _, job, preview = self._ready_preview()
        committed = self.workflow.commit_import(CommitImport(job.import_id,preview.revision,"transfer-pair-origin"))
        event_id = committed.created_event_ids[0]
        with self.store.transaction() as connection:
            position = connection.execute("SELECT position_id,account_id,effective_date FROM positions WHERE event_id=? AND currency IS NOT NULL",(event_id,)).fetchone()
            connection.execute("UPDATE positions SET amount_decimal='-126.5' WHERE position_id=?",(position["position_id"],))
        other_cash = self.store.save_account(AccountInput("Übertrag Ziel", "cash", "checking", "comdirect", "EUR"), None)
        self.store.save_event(PersistedEventInput(EventInput("transfer-pair-out","CASH_BOOKING",date(2026,7,1)),
            (PositionInput("transfer-pair-out-position",other_cash.account_id,date(2026,7,1),"EUR",ExactValue("126.5")),)))
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id,"internal_transfer",self.store.check_integrity().data_revision,"transfer-pair-out"))
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertEqual(rollback.unresolved_dependencies,())
        report = self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id,rollback.revision,"transfer-pair-rollback"))
        self.assertEqual(report.retained_event_ids,(event_id,))
        self.assertEqual(self.store.get_transaction(event_id).summary.transfer_pair_event_id,"transfer-pair-out")
        self.assertEqual(self.store.get_transaction("transfer-pair-out").summary.transfer_pair_event_id,event_id)

    def test_clear_manual_transfer_pair_then_re_rollback_removes_imported_event_and_rebuilds_index(self):
        _, job, preview = self._ready_preview()
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "clear-pair-commit"))
        event_id = committed.created_event_ids[0]
        with self.store.transaction() as connection:
            position = connection.execute(
                "SELECT position_id,account_id,effective_date FROM positions WHERE event_id=? AND currency IS NOT NULL", (event_id,)
            ).fetchone()
            connection.execute("UPDATE positions SET amount_decimal='-126.5' WHERE position_id=?", (position["position_id"],))
        other_cash = self.store.save_account(AccountInput("Übertrag Ziel", "cash", "checking", "comdirect", "EUR"), None)
        self.store.save_event(PersistedEventInput(EventInput("clear-pair-target", "CASH_BOOKING", date(2026, 7, 1)),
            (PositionInput("clear-pair-target-position", other_cash.account_id, date(2026, 7, 1), "EUR", ExactValue("126.5")),)))
        revision = self.store.check_integrity().data_revision
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "internal_transfer", revision, "clear-pair-target"))

        first_plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        first_report = self.workflow.execute_rollback(ExecuteRollback(first_plan.plan_id, first_plan.revision, "clear-pair-first-rollback"))
        self.assertEqual(first_report.retained_event_ids, (event_id,))
        cleared_revision = self.workflow.clear_cash_flow_classification(ClearCashFlowClassificationInput(event_id, first_report.data_revision))
        self.assertEqual(self.workflow.get_transaction("clear-pair-target").summary.cash_flow_classification, "unknown")
        audit = self.store.list_audit_changes("cash_flow_classification", event_id)
        self.assertEqual(audit.items[0].operation, "delete")
        self.assertIsNone(audit.items[0].after_json)

        second_plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertEqual(second_plan.revision, cleared_revision)
        second_report = self.workflow.execute_rollback(ExecuteRollback(second_plan.plan_id, second_plan.revision, "clear-pair-final-rollback"))
        self.assertEqual(second_report.removed_event_ids, (event_id,))
        self.assertIsNone(self.store.load_event(event_id))
        self.assertEqual(self.workflow.get_transaction("clear-pair-target").summary.transfer_pair_event_id, None)
        history = self.store.list_balance_history((position["account_id"],), currency="EUR")
        self.assertFalse(any(item.value.text != "0" for item in history.items))

    def test_clear_manual_transfer_pair_preserves_other_manual_changes(self):
        _, job, preview = self._ready_preview()
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "clear-pair-shared-commit"))
        event_id = committed.created_event_ids[0]
        with self.store.transaction() as connection:
            position = connection.execute("SELECT position_id,account_id FROM positions WHERE event_id=? AND currency IS NOT NULL", (event_id,)).fetchone()
            connection.execute("UPDATE positions SET amount_decimal='-126.5' WHERE position_id=?", (position["position_id"],))
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,source_kind,target_type,field_name,action,value_text,created_at) "
                "VALUES('manual-purpose',NULL,?,'manual','event','purpose','set','Manuelle Notiz','2026-11-11T00:00:00+01:00')", (event_id,)
            )
            connection.execute("UPDATE events SET purpose='Manuelle Notiz' WHERE event_id=?", (event_id,))
        other_cash = self.store.save_account(AccountInput("Übertrag geteilt", "cash", "checking", "comdirect", "EUR"), None)
        self.store.save_event(PersistedEventInput(EventInput("clear-pair-shared-target", "CASH_BOOKING", date(2026, 7, 1)),
            (PositionInput("clear-pair-shared-target-position", other_cash.account_id, date(2026, 7, 1), "EUR", ExactValue("126.5")),)))
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "internal_transfer", self.store.check_integrity().data_revision, "clear-pair-shared-target"))
        first = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(first.plan_id, first.revision, "clear-pair-shared-first"))
        current_revision = self.store.check_integrity().data_revision
        self.workflow.clear_cash_flow_classification(ClearCashFlowClassificationInput(event_id, current_revision))
        second = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertTrue(any("manueller Änderung" in reason for reason in second.retained_reasons))
        retained = self.workflow.execute_rollback(ExecuteRollback(second.plan_id, second.revision, "clear-pair-shared-second"))
        self.assertEqual(retained.retained_event_ids, (event_id,))
        stored = self.store.load_event(event_id)
        self.assertEqual(stored.event.purpose, "Manuelle Notiz")
        self.assertEqual(stored.positions, ())

    def test_clear_manual_classification_rejects_stale_revision(self):
        _, job, preview = self._ready_preview()
        event_id = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "clear-stale-commit")).created_event_ids[0]
        revision = self.store.check_integrity().data_revision
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "expense", revision))
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.clear_cash_flow_classification(ClearCashFlowClassificationInput(event_id, revision))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_rollback_keeps_manually_changed_field_but_removes_import_positions(self):
        source = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: A2H57N
ISIN: LU1681041973
Stk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973
IBAN DE00000000000000000001
Valuta 02.05.2025
Zu Ihren Lasten EUR 49,92
Referenz: A2HMANUALFIELD"""
        _, job, preview = self._ready_preview(source, "manual-field.pdf")
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "manual-field-commit"))
        event_id = committed.created_event_ids[0]
        with self.store.transaction() as connection:
            # Historischer Datensatz vor 0006: nur der Eventbeitrag, keine Positionsbeiträge.
            connection.execute("DELETE FROM import_contributions WHERE event_id=? AND field_name LIKE 'position:%'", (event_id,))
            connection.execute("UPDATE events SET original_text='Manuelle spätere Notiz',revision=revision+1 WHERE event_id=?", (event_id,))
            connection.execute("INSERT INTO import_contributions(contribution_id,event_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES('manual-field',?,'manual','event','original_text','set','Manuelle spätere Notiz','2026-11-07T00:00:00+01:00')", (event_id,))
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertTrue(plan.balance_impacts)
        report = self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "manual-field-rollback"))
        self.assertEqual(report.retained_event_ids, (event_id,))
        self.assertEqual(len(report.removed_position_ids), 2)
        retained = self.store.load_event(event_id)
        self.assertEqual(retained.event.original_text, "Manuelle spätere Notiz")
        self.assertEqual(retained.positions, ())
        self.assertEqual(self.store.match_instrument_identifier("ISIN", "standard", "LU1681041973"), ())

    def test_real_pinned_comdirect_handler_upload_preview_and_reopen(self):
        from portman_parsers.api import API_VERSION
        parser_version = installed_version("portman-parsers")
        other_context = self.store.save_account(AccountInput(
            "Unrelated identifier context", "cash", "checking", "another bank", "EUR",
            identifiers=(AccountIdentifier("iban", "another-bank", "DE00000000000000000001"),),
        ), None)
        source = make_text_pdf(COMDIRECT_BUY)
        uploaded = self.workflow.upload_document(DocumentUpload("../purchase.pdf", source))
        job = self.workflow.start_import(ImportStart((uploaded.document.document_id,)))
        done = self.workflow.wait(job.job_id, 10)
        self.assertEqual(done.state, "needs_review")
        self.assertEqual(done.completed_documents, 1)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(preview.documents[0].handler_id, "wertpapierkauf")
        self.assertEqual(preview.documents[0].parser_package_version, parser_version)
        self.assertEqual(preview.documents[0].parser_api_version, API_VERSION)
        self.assertTrue(preview.documents[0].extraction_preparation_version)
        item = preview.items[0]
        self.assertEqual(item.document_name, "purchase.pdf")
        self.assertEqual(item.plugin_version, self.workflow.parser.registry.plugin("user.comdirect-ertraege").metadata.version)
        self.assertEqual(item.parser_schema_version, self.workflow.parser.schema_version)
        self.assertEqual(item.parser_package_version, parser_version)
        self.assertEqual(item.parser_api_version, API_VERSION)
        self.assertEqual(set(item.account_ids), {self.cash.account_id, self.depot.account_id})
        self.assertNotIn(other_context.account_id, item.account_ids)
        self.assertEqual([(m.movement_type, m.amount.text) for m in item.movements], [("cash", "-126.5"), ("quantity", "0.125")])
        self.assertEqual([m.account_assignment for m in item.movements], ["exact_identifier", "exact_identifier"])
        self.assertEqual([(c.kind, c.amount.text, c.counts_as_movement) for c in item.components if c.amount is not None], [("provision", "1.5", False), ("settlement_amount", "126.5", False)])
        self.assertTrue(any(component.kind == "price" and component.amount is None for component in item.components))
        self.assertEqual(next(value for value in item.dates if value.meaning == "trade_date").unknown_reason, "not_found")
        self.assertEqual(set(item.original_text.splitlines()), {
            "Zu Ihren Lasten EUR 126,50", "DE0008474511", "Valuta 01.07.2026",
        })
        self.assertTrue(item.source_evidence)
        self.assertEqual(item.review_status, "needs_review")

        second_upload = self.workflow.upload_document(DocumentUpload("another-name.pdf", source))
        self.assertTrue(second_upload.identical_content_already_stored)
        self.assertEqual(second_upload.document.document_id, uploaded.document.document_id)
        self.assertEqual(len(tuple((self.root / "documents").rglob("*.pdf"))), 1)
        self.assertEqual(self.workflow.get_document(uploaded.document.document_id).content, source)

        self.workflow.close()
        self.workflow = ImportWorkflow(SQLiteStore(self.root / "v10.sqlite"), self.root)
        reopened = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(reopened.items, preview.items)
        self.assertEqual(self.workflow.get_document(uploaded.document.document_id).content, source)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM positions").fetchone()[0], 0)
        finally:
            connection.close()

    def test_comdirect_purchase_uses_event_isin_for_instrument_match(self):
        from portman_v10.infrastructure.parser_adapter import _resolve_instrument

        matched = self.store.save_instrument(InstrumentInput(
            "Lang & Schwarz", "equity", isin="DE000LS9AVX3", wkn="LS9AVX",
        ))
        # Der Parser liefert die Sicherheitskennung zusätzlich direkt am Event.
        self.assertEqual(_resolve_instrument(self.store, "DE000LS9AVX3", "LS9AVX", None), (matched.instrument_id, None))

        source = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: LS9AVX
ISIN: DE000LS9AVX3
Nennwert Zum Kurs von
St. 0,007 EUR 3.471,31
Kurswert : EUR 24,30
Valuta 01.07.2026
Zu Ihren Lasten EUR 24,30
Steuerliche Behandlung: Wertpapierkauf Nr. 91182283 vom 01.07.2026
Stk. 0,007 LANG+SCHWARZ O.E. INDEX , WKN / ISIN: LS9AVX / DE000LS9AVX3
IBAN DE00000000000000000001"""
        uploaded = self._upload(source, "structured-purchase.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertEqual(dict(item.references)["security_isin"], "DE000LS9AVX3")
        self.assertEqual(dict(item.references)["security_wkn"], "LS9AVX")
        self.assertEqual(item.instrument_ids, (matched.instrument_id,))
        self.assertFalse(any("V10-Instrument" in value for value in item.missing_fields))
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import decode_preview, encode_preview
        quantity = next(movement for movement in item.movements if movement.movement_type == "quantity")
        self.assertEqual((quantity.instrument_id, quantity.instrument_isin, quantity.instrument_wkn),
                         (matched.instrument_id, "DE000LS9AVX3", "LS9AVX"))
        self.assertEqual((quantity.instrument_resolution, quantity.instrument_resolution_code),
                         ("existing", "INSTRUMENT_RESOLVED"))
        self.assertTrue(quantity.instrument_name)
        identity_evidence_ids = (quantity.instrument_isin_evidence_ids + quantity.instrument_wkn_evidence_ids
                                 + quantity.instrument_name_evidence_ids)
        self.assertTrue(identity_evidence_ids)
        self.assertTrue(quantity.instrument_isin_evidence_ids)
        self.assertTrue(quantity.instrument_wkn_evidence_ids)
        self.assertTrue(quantity.instrument_name_evidence_ids)
        self.assertTrue(set(identity_evidence_ids).issubset({evidence.evidence_id for evidence in item.source_evidence}))
        with_context = replace(item, movements=tuple(
            replace(movement, account_context="comdirect") if movement is quantity else movement for movement in item.movements))
        restored = decode_preview(encode_preview(replace(preview, items=(with_context,))))
        restored_quantity = next(movement for movement in restored.items[0].movements if movement.movement_type == "quantity")
        self.assertEqual(restored_quantity.account_context, "comdirect")
        self.assertEqual((restored_quantity.instrument_id, restored_quantity.instrument_isin,
                          restored_quantity.instrument_wkn, restored_quantity.instrument_name,
                          restored_quantity.instrument_isin_evidence_ids, restored_quantity.instrument_wkn_evidence_ids,
                          restored_quantity.instrument_name_evidence_ids, restored_quantity.instrument_resolution,
                          restored_quantity.instrument_resolution_code),
                         (quantity.instrument_id, quantity.instrument_isin, quantity.instrument_wkn,
                          quantity.instrument_name, quantity.instrument_isin_evidence_ids,
                          quantity.instrument_wkn_evidence_ids, quantity.instrument_name_evidence_ids,
                          quantity.instrument_resolution,
                          quantity.instrument_resolution_code))
        legacy_raw = json.loads(encode_preview(preview))
        for movement in legacy_raw["items"][0]["movements"]:
            for field in ("instrument_isin", "instrument_wkn", "instrument_isin_evidence_ids",
                          "instrument_wkn_evidence_ids", "instrument_name_evidence_ids",
                          "instrument_resolution", "instrument_resolution_code"):
                movement.pop(field, None)
        legacy = decode_preview(json.dumps(legacy_raw))
        legacy_quantity = next(movement for movement in legacy.items[0].movements if movement.movement_type == "quantity")
        self.assertEqual((legacy_quantity.instrument_isin, legacy_quantity.instrument_wkn,
                          legacy_quantity.instrument_isin_evidence_ids, legacy_quantity.instrument_wkn_evidence_ids,
                          legacy_quantity.instrument_name_evidence_ids, legacy_quantity.instrument_resolution,
                          legacy_quantity.instrument_resolution_code),
                         (None, None, (), (), (), "not_applicable", None))

    def test_instrument_resolution_wkn_fallback_conflicts_and_multiple_hits(self):
        from portman_v10.infrastructure.parser_adapter import _resolve_instrument, _resolve_instrument_with_code

        wkn_only = self.store.save_instrument(InstrumentInput("WKN only", "fund", wkn="ABC123"))
        self.assertEqual(_resolve_instrument(self.store, None, "ABC123", None), (wkn_only.instrument_id, None))
        self.assertIn("Kein V10-Instrument", _resolve_instrument(self.store, None, "NOHIT1", None)[1])
        # V10-124: Beleg nennt ISIN + WKN, das Instrument ist nur mit WKN gepflegt → kein Widerspruch.
        self.assertEqual(_resolve_instrument_with_code(self.store, "LU0378436793", "ABC123", "LU0378436793"),
                         (wkn_only.instrument_id, None, "INSTRUMENT_RESOLVED"))

        self.store.save_instrument(InstrumentInput("Conflict A", "equity", isin="DE0001111111", wkn="AAA111"))
        self.store.save_instrument(InstrumentInput("Conflict B", "equity", isin="DE0002222222", wkn="BBB222"))
        self.assertEqual(_resolve_instrument_with_code(self.store, "DE0009999999", "BBB222", "DE0009999999")[2],
                         "INSTRUMENT_IDENTITY_CONFLICT", "WKN gehört zu einem Instrument mit anderer ISIN")
        conflict_id, conflict_reason = _resolve_instrument(self.store, "DE0001111111", "BBB222", "DE0001111111")
        self.assertIsNone(conflict_id)
        self.assertIn("Widersprüchliche ISIN/WKN", conflict_reason)
        self.assertEqual(_resolve_instrument_with_code(self.store, "DE0001111111", "BBB222", "DE0001111111")[2],
                         "INSTRUMENT_IDENTITY_CONFLICT")

        duplicate_isin = "DE0003333333"
        self.store.save_instrument(InstrumentInput("Duplicate A", "equity", isin=duplicate_isin))
        self.store.save_instrument(InstrumentInput("Duplicate B", "equity", isin=duplicate_isin))
        duplicate_id, duplicate_reason = _resolve_instrument(self.store, duplicate_isin, None, duplicate_isin)
        self.assertIsNone(duplicate_id)
        self.assertIn("Mehrere V10-Instrumente", duplicate_reason)
        self.assertEqual(_resolve_instrument_with_code(self.store, duplicate_isin, None, duplicate_isin)[2],
                         "INSTRUMENT_AMBIGUOUS")
        self.assertEqual(_resolve_instrument_with_code(self.store, "DE0004444444", None, "DE0004444444")[2],
                         "INSTRUMENT_NOT_FOUND")
        self.assertEqual(_resolve_instrument_with_code(self.store, None, None, None)[2],
                         "INSTRUMENT_IDENTIFIER_MISSING")

    def test_each_quantity_movement_resolves_its_own_security_identifier(self):
        from portman_v10.infrastructure.parser_adapter import _resolve_movement_instrument

        first = self.store.save_instrument(InstrumentInput("Erstes Papier", "equity", isin="LU1681041973"))
        second = self.store.save_instrument(InstrumentInput("Zweites Papier", "equity", isin="DE000LS9AVX3"))
        self.assertEqual(_resolve_movement_instrument(self.store, None, None, "LU1681041973"), (first.instrument_id, None))
        self.assertEqual(_resolve_movement_instrument(self.store, None, None, "DE000LS9AVX3"), (second.instrument_id, None))
        conflict_id, reason = _resolve_movement_instrument(self.store, None, "AAA111", "BBB222")
        self.assertIsNone(conflict_id)
        self.assertIn("Widersprüchliche WKN", reason)

    def test_real_pinned_comdirect_handlers_show_reference_gap_without_fabricating_one(self):
        samples = (
            ("wertpapierverkauf", "comdirect\nWertpapierverkauf\nStk. 1,000 Fonds DE0008474511\nZu Ihren Gunsten EUR 100,00\nDepotnummer: 123456\nIBAN DE00000000000000000001\nValuta 01.07.2026", ["-1", "100"], "needs_review"),
            ("dividendengutschrift", "comdirect\nAbrechnung Dividendengutschrift\nBruttoertrag EUR 5,00\nZu Ihren Gunsten EUR 3,68\nStk. 1,000 Fonds DE0008474511\nDepotnummer: 123456\nIBAN DE00000000000000000001\nValuta 01.07.2026", ["3.68"], "complete_candidate"),
            ("ertragsgutschrift", "comdirect\nAbrechnung Ertragsgutschrift\nZinsgutschrift EUR 5,00\nZu Ihren Gunsten EUR 5,00\nIBAN DE00000000000000000001\nValuta 01.07.2026", ["5"], "complete_candidate"),
            ("einloesung", "comdirect\nAbrechnung Einlösung\nStk. 1,000 Fonds DE0008474511\nZu Ihren Gunsten EUR 100,00\nDepotnummer: 123456\nIBAN DE00000000000000000001\nValuta 01.07.2026", ["100", "-1"], "needs_review"),
        )
        for handler, source, _expected, expected_status in samples:
            with self.subTest(handler=handler):
                uploaded = self._upload(source, f"{handler}.pdf")
                job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
                preview = self.workflow.get_import_preview(job.import_id)
                self.assertEqual(preview.documents[0].handler_id, handler)
                self.assertTrue(preview.items)
                self.assertEqual(preview.items[0].review_status, expected_status)
                self.assertTrue(any("Bankreferenz" in value for value in preview.items[0].missing_fields))

    def test_commit_rejects_pp_handler_even_if_preview_is_incorrectly_marked_complete(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = "comdirect\nWertpapierverkauf\nStk. 1,000 Fonds DE0008474511\nZu Ihren Gunsten EUR 100,00\nDepotnummer: 123456\nIBAN DE00000000000000000001\nValuta 01.07.2026"
        uploaded = self._upload(source, "held-sale.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        candidate = replace(preview.items[0], plugin_id="portfolio-performance.comdirect", review_status="complete_candidate", missing_fields=(), warnings=())
        preview = replace(preview, items=(candidate,))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(preview))
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertNotIn("accept", review.items[0].allowed_actions)
        self.assertEqual(review.items[0].blocker_code, "HANDLER_NOT_RELEASED")
        self.assertFalse(review.commit_ready)
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(candidate.candidate_id, "accept"), preview.revision)
        with self.assertRaises(ApplicationError) as rejected:
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision + 1, "blocked-sale"))
        self.assertEqual(rejected.exception.code, ErrorCode.UNSUPPORTED_DOCUMENT)

    def test_real_parser_comdirect_sale_creates_signed_cash_and_quantity_once(self):
        source = """comdirect
Wertpapierverkauf
Depotnummer: 123456
Stk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511
IBAN DE00000000000000000001
Zu Ihren Gunsten EUR 100,00
Valuta 01.07.2026
Referenz: SELLREF0001"""
        uploaded = self._upload(source, "sale-with-reference.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertEqual((preview.documents[0].handler_id, item.kind, item.review_status), ("wertpapierverkauf", "SELL", "complete_candidate"))
        self.assertEqual([(value.movement_type, value.amount.text) for value in item.movements], [("cash", "100"), ("quantity", "-1")])
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        current = self.workflow.get_import_preview(job.import_id)
        report = self.workflow.commit_import(CommitImport(job.import_id, current.revision, "real-parser-sale"))
        self.assertEqual(len(report.created_event_ids), 1)
        connection = self.store.connect()
        try:
            rows = connection.execute("SELECT currency,amount_decimal,instrument_id,quantity_decimal FROM positions").fetchall()
            self.assertCountEqual([(row[0], row[1], row[2], row[3]) for row in rows], [("EUR", "100", None, None), (None, None, self.instrument.instrument_id, "-1")])
        finally:
            connection.close()

    def test_real_parser_comdirect_trade_routes_printed_rate_to_ecb_crosscheck(self):
        from decimal import Decimal
        from unittest.mock import Mock
        from portman_v10.infrastructure.ecb_rates import EcbRateCheck

        rate_cache = Mock()
        rate_cache.compare.return_value = EcbRateCheck("within_tolerance")
        self.workflow.parser.ecb_rate_cache = rate_cache
        source = """comdirect
Wertpapierkauf
Depotnummer: 123456
Stk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511
IBAN DE00000000000000000001
Zu Ihren Lasten EUR 100,00
Valuta 01.07.2026
Kurs am 01.07.2026: 1 EUR = 1,0800 USD
Referenz: FXREF0001"""
        uploaded = self._upload(source, "trade-with-explicit-fx-rate.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)

        self.assertEqual(preview.documents[0].handler_id, "wertpapierkauf")
        item = preview.items[0]
        rate, = (component for component in item.components if component.category == "exchange_rate")
        self.assertEqual((rate.amount, rate.rate_base_currency, rate.rate_quote_currency, rate.rate_as_of),
                         (ExactValue("1.08"), "EUR", "USD", "2026-07-01"))
        self.assertFalse(rate.counts_as_movement)
        self.assertTrue(rate.source_evidence_ids)
        self.assertFalse(any(issue.code == "ECB_REFERENCE_UNAVAILABLE" for issue in item.warnings))
        rate_cache.compare.assert_called_once_with("EUR", "USD", date(2026, 7, 1), Decimal("1.08"))

    def test_comdirect_sale_with_positive_quantity_stays_review_only_and_commit_rechecks_sign(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = """comdirect
Wertpapierverkauf
Depotnummer: 123456
Stk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511
IBAN DE00000000000000000001
Zu Ihren Gunsten EUR 100,00
Valuta 01.07.2026
Referenz: SELLREF0002"""
        uploaded = self._upload(source, "positive-sale-quantity.pdf")
        registry = self.workflow.parser.registry
        original_parse = registry.parse

        def parse_with_positive_sale_quantity(document, detection):
            parsed = original_parse(document, detection)
            events = tuple(replace(
                event,
                security_movements=tuple(replace(movement, quantity=movement.quantity.copy_abs())
                                         for movement in event.security_movements),
            ) if event.kind == "SELL" else event for event in parsed.events)
            return replace(parsed, events=events)

        with patch.object(registry, "parse", side_effect=parse_with_positive_sale_quantity):
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertEqual(item.review_status, "needs_review")
        self.assertIn("Verkauf benötigt genau eine negative Stückbewegung", item.missing_fields)
        self.assertIn("SALE_QUANTITY_INVALID", item.missing_codes)
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertFalse(review.commit_ready)
        self.assertEqual(review.items[0].blocker_code, "SALE_QUANTITY_INVALID")
        self.assertEqual(review.items[0].allowed_actions, ("ignore",))
        quantity = next(movement for movement in item.movements if movement.movement_type == "quantity")
        self.assertGreater(ExactValue(quantity.amount.text).decimal, 0)

        # Simuliert eine manipulierte/fehlerhafte gespeicherte Vorschau; der Commit prüft erneut.
        complete_candidate = replace(item, review_status="complete_candidate", missing_fields=(), warnings=())
        manipulated_preview = replace(preview, items=(complete_candidate,))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(manipulated_preview))
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(
            item.candidate_id, "accept", candidate_revision=item.revision,
        ), preview.revision)
        with self.assertRaises(ApplicationError) as rejected:
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision + 1, "blocked-positive-sale-quantity"))
        self.assertEqual(rejected.exception.code, ErrorCode.INCOMPLETE_RESULT)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events WHERE kind='SELL'").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM positions").fetchone()[0], 0)
        finally:
            connection.close()

    def test_tax_detail_explicit_cash_account_attributes_to_unique_linked_depot(self):
        _uploaded, job, _preview = self._ready_preview(name="tax-detail-attribution.pdf")
        tax_day = date(2026, 7, 1)
        component = PreviewComponent("tax_detail", "advance_tax", ExactValue("1.25"), "EUR", "explanatory",
                                     tax_account_id=self.cash.account_id, tax_as_of=tax_day)
        item = PreviewItem("tax-detail-candidate", "TAX_NOTICE", "unclassified", (),
                           (self.instrument.instrument_id,), (), (), "Steuerhinweis", components=(component,))
        self.store.save_depot_cash_account_link(DepotCashAccountLinkInput(
            self.depot.account_id, self.cash.account_id, "income_credit", "2026-01-01", "2026-12-31", False,
        ), None)
        self.store.save_event(PersistedEventInput(EventInput("tax-detail-event", "TAX_NOTICE", tax_day), ()))

        with self.store.transaction() as connection:
            SQLiteStore._persist_event_instrument_attribution(connection, item, "tax-detail-event", job.import_id)
            rows = connection.execute(
                "SELECT depot_account_id,instrument_id FROM event_instrument_attributions WHERE event_id=?",
                ("tax-detail-event",),
            ).fetchall()

        self.assertEqual([(row[0], row[1]) for row in rows], [(self.depot.account_id, self.instrument.instrument_id)])

    def test_tax_detail_explicit_cash_account_does_not_guess_between_depots(self):
        _uploaded, job, _preview = self._ready_preview(name="ambiguous-tax-detail-attribution.pdf")
        second_depot = self.store.save_account(AccountInput("Zweitdepot", "position", "depot", "comdirect"), None)
        tax_day = date(2026, 7, 1)
        component = PreviewComponent("tax_detail", "advance_tax", ExactValue("1.25"), "EUR", "explanatory",
                                     tax_account_id=self.cash.account_id, tax_as_of=tax_day)
        item = PreviewItem("ambiguous-tax-detail-candidate", "TAX_NOTICE", "unclassified", (),
                           (self.instrument.instrument_id,), (), (), "Steuerhinweis", components=(component,))
        for depot in (self.depot, second_depot):
            self.store.save_depot_cash_account_link(DepotCashAccountLinkInput(
                depot.account_id, self.cash.account_id, "income_credit", "2026-01-01", "2026-12-31", False,
            ), None)
        self.store.save_event(PersistedEventInput(EventInput("ambiguous-tax-detail-event", "TAX_NOTICE", tax_day), ()))

        with self.store.transaction() as connection:
            SQLiteStore._persist_event_instrument_attribution(connection, item, "ambiguous-tax-detail-event", job.import_id)
            depots = [row[0] for row in connection.execute(
                "SELECT depot_account_id FROM event_instrument_attributions WHERE event_id=?",
                ("ambiguous-tax-detail-event",),
            )]

        self.assertEqual(depots, [None], "V10-121: Instrument zugeordnet, Depot offen – nicht geraten")

    def test_tax_detail_between_two_linked_depots_follows_the_depot_holding_the_instrument(self):
        """Zwei verknüpfte Depots, aber das Wertpapier ist nur in einem belegt: dieses Depot wird zugeordnet."""
        _uploaded, job, _preview = self._ready_preview(name="held-tax-detail-attribution.pdf")
        second_depot = self.store.save_account(AccountInput("Zweitdepot", "position", "depot", "comdirect"), None)
        tax_day = date(2026, 7, 1)
        for depot in (self.depot, second_depot):
            self.store.save_depot_cash_account_link(DepotCashAccountLinkInput(
                depot.account_id, self.cash.account_id, "settlement", None, None, False,
            ), None)
        self.store.save_event(PersistedEventInput(EventInput("earlier-buy", "BUY", date(2026, 6, 1)), ()))
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                ("earlier-buy", job.import_id, self.depot.account_id, self.instrument.instrument_id),
            )
        component = PreviewComponent("tax_detail", "advance_tax", ExactValue("1.25"), "EUR", "explanatory",
                                     tax_account_id=self.cash.account_id, tax_as_of=tax_day)
        item = PreviewItem("held-tax-detail-candidate", "TAX_NOTICE", "unclassified", (),
                           (self.instrument.instrument_id,), (), (), "Steuerhinweis", components=(component,))
        self.store.save_event(PersistedEventInput(EventInput("held-tax-detail-event", "TAX_NOTICE", tax_day), ()))
        with self.store.transaction() as connection:
            SQLiteStore._persist_event_instrument_attribution(connection, item, "held-tax-detail-event", job.import_id)
            rows = connection.execute(
                "SELECT depot_account_id,instrument_id FROM event_instrument_attributions WHERE event_id=?",
                ("held-tax-detail-event",),
            ).fetchall()
        self.assertEqual([(row[0], row[1]) for row in rows], [(self.depot.account_id, self.instrument.instrument_id)])

        # Erst nach dem Stichtag belegt: keine Zuordnung, weil zum Stichtag nichts belegt war.
        self.store.save_event(PersistedEventInput(EventInput("later-buy", "BUY", date(2026, 8, 1)), ()))
        other = self.store.save_instrument(InstrumentInput("Zweitfonds", "fund", isin="DE0008474503"), None)
        later_item = PreviewItem("later-candidate", "TAX_NOTICE", "unclassified", (), (other.instrument_id,), (), (), "Steuerhinweis",
                                 components=(component,))
        self.store.save_event(PersistedEventInput(EventInput("later-tax-detail-event", "TAX_NOTICE", tax_day), ()))
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                ("later-buy", job.import_id, second_depot.account_id, other.instrument_id),
            )
            SQLiteStore._persist_event_instrument_attribution(connection, later_item, "later-tax-detail-event", job.import_id)
            depots = [row[0] for row in connection.execute("SELECT depot_account_id FROM event_instrument_attributions WHERE event_id=?",
                                                         ("later-tax-detail-event",))]
        self.assertEqual(depots, [None], "V10-121: Instrument zugeordnet, Depot offen – nicht geraten")

    def _undecided_preview(self, name):
        uploaded = self._upload(COMDIRECT_BUY, name)
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        return job, self.workflow.get_import_preview(job.import_id)

    def _tax_notice_item(self, preview, tax_day, references=(), account_id=None):
        return replace(
            preview.items[0], kind="information", suggested_kind="information", review_status="information",
            movements=(), account_ids=(), instrument_ids=(self.instrument.instrument_id,),
            components=(PreviewComponent("tax_detail", "exemption_order_used", ExactValue("0.5"), "EUR", "explanatory", False,
                                         "tax-detail-event", tax_day.year, account_id or self.cash.account_id, ("exemption-evidence",), tax_day),),
            references=tuple(references), original_text=None, source_evidence=(), missing_fields=(), missing_codes=(),
            conflicts=(), warnings=(),
        )

    def _income_with_attribution(self, event_id, day, depot_id, import_id):
        self.store.save_event(PersistedEventInput(
            EventInput(event_id, "DIVIDEND", day, value_date=day),
            (PositionInput(f"{event_id}-cash", self.cash.account_id, day, currency="EUR", amount=ExactValue("7")),)))
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                (event_id, import_id, depot_id, self.instrument.instrument_id))

    def test_refresh_assigns_open_tax_notice_to_report_row_with_exact_net_amount(self):
        """Nutzerbefund 13.11.: Ohne Ertragsgutschrift ist die Reportzeile Ziel, wenn ihr Betrag exakt Brutto − abgeführte Steuern
        laut Mitteilung ist; „Vorschläge aktualisieren“ ordnet den offenen Beleg danach automatisch zu. Abweichender Betrag: nein."""
        from portman_v10.infrastructure.preview_codec import encode_preview

        _upload, seed, _preview = self._ready_preview(name="refresh-seed.pdf")
        job, preview = self._undecided_preview("refresh-notice.pdf")
        base = self._tax_notice_item(preview, date(2026, 7, 1), (("depot_number", "123456"), ("depot_bank", "comdirect")))
        details = tuple(PreviewComponent("tax_detail", kind, ExactValue(amount), "EUR", "explanatory", False, "tax-detail-event", 2026,
                                         self.cash.account_id, ("evidence",), date(2026, 7, 1))
                        for kind, amount in (("gross_income", "8"), ("actually_withheld_tax", "1")))
        item = replace(base, components=base.components + details)
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        parked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "refresh-notice"))
        self.assertEqual(len(parked.parked_assignment_ids), 1)

        for event_id, amount in (("report-wrong", "6.5"), ("report-net", "7")):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "CASH_BOOKING", date(2026, 7, 1 if event_id == "report-net" else 2)),
                (PositionInput(f"{event_id}-cash", self.cash.account_id, date(2026, 7, 1 if event_id == "report-net" else 2),
                               currency="EUR", amount=ExactValue(amount)),)))
            with self.store.transaction() as connection:
                connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                                   (event_id, seed.import_id, self.depot.account_id, self.instrument.instrument_id))
        self.assertEqual(self.store.tax_information_targets(item), ("report-net",), "nur exakter Nettoertrag")
        # Laufende Übernahme hält die Schreibsperre: Vorschauprüfung wartet nicht 30 s und bricht nicht ab (Nutzerbefund
        # 13. November 2026, „database is locked“); sie fällt auf die Zielprüfung zurück, verbindlich prüft der Commit.
        import time
        holder = self.store.connect()
        try:
            holder.execute("BEGIN IMMEDIATE")
            started = time.monotonic()
            self.assertTrue(self.store.can_link_tax_information(item, "report-net", job.import_id))
            self.assertFalse(self.store.can_link_tax_information(item, "report-wrong", job.import_id))
            self.assertLess(time.monotonic() - started, 10)
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        result = self.workflow.refresh_document_assignments()
        self.assertEqual(result, {"zugeordnet": 1, "offen": 0})
        assigned, = self.workflow.list_document_assignments("assigned", assigned_by="auto").items
        self.assertEqual(assigned.assigned_event_id, "report-net")
        self.assertEqual(self.workflow.refresh_document_assignments(), {"zugeordnet": 0, "offen": 0}, "wiederholt ohne Wirkung")

    def _tax_notice_without_depot(self, preview, tax_day, credit="7", withheld="0"):
        """Steuermitteilung ohne Depotnummer und ohne Steuerkonto (Layout 2017), Steuer laut Beleg 0."""
        base = self._tax_notice_item(preview, tax_day)
        details = tuple(PreviewComponent("tax_detail", kind, ExactValue(amount), "EUR", "explanatory", False, "tax-detail-event",
                                         tax_day.year, None, ("evidence",), tax_day)
                        for kind, amount in (("assessment_basis", credit), ("actually_withheld_tax", withheld)))
        taxes = (PreviewComponent("tax", "CAPITAL_GAINS_TAX", ExactValue("0"), "EUR", "explanatory", False, "tax-detail-event",
                                  tax_day.year, None, ("evidence",), tax_day),)
        return replace(base, components=details + taxes)

    def test_tax_notice_without_depot_number_links_only_unique_exact_income(self):
        """Nutzerentscheidung 14. November 2026: ohne Depotnummer nur bei genau einer Ertragsbuchung mit gleichem Wertpapier,
        Zuflusstag bis zehn Tage danach und exakt gleicher Gutschrift (Steuer 0)."""
        _upload, seed, preview = self._ready_preview(name="no-depot-seed.pdf")
        self._income_with_attribution("income-exact", date(2026, 7, 1), self.depot.account_id, seed.import_id)
        item = self._tax_notice_without_depot(preview, date(2026, 7, 1))
        self.assertEqual(self.store.tax_information_targets(item), ("income-exact",))
        self.assertEqual(self.store.tax_information_targets(self._tax_notice_without_depot(preview, date(2026, 7, 1), credit="7.01")), (),
                         "abweichender Betrag")
        self.assertEqual(self.store.tax_information_targets(self._tax_notice_without_depot(preview, date(2026, 7, 1), withheld="1")), (),
                         "mit Steuerabzug keine Gleichsetzung von Grundlage und Gutschrift")
        self._income_with_attribution("income-exact-2", date(2026, 7, 3), None, seed.import_id)
        self.assertEqual(self.store.tax_information_targets(item), (), "zwei gleiche Treffer: nichts zuordnen")

    def test_tax_notice_without_automatic_target_offers_manual_choice_and_core_checks_it(self):
        """Nutzerentscheidung 14. November 2026: Belegseite bietet Buchungen im Zeitraum zur ausdrücklichen Wahl."""
        from portman_v10.application.contracts import AssignDocument
        from portman_v10.infrastructure.preview_codec import encode_preview

        _upload, seed, _seed_preview = self._ready_preview(name="manual-seed.pdf")
        self._income_with_attribution("income-near", date(2026, 7, 15), None, seed.import_id)
        self.store.save_event(PersistedEventInput(
            EventInput("other-security-income", "DIVIDEND", date(2026, 7, 14), value_date=date(2026, 7, 14)),
            (PositionInput("other-security-income-cash", self.cash.account_id, date(2026, 7, 14), currency="EUR", amount=ExactValue("3")),)))
        self.store.save_event(PersistedEventInput(  # Gehalt: Geldbuchung ohne Wertpapierbezug wird nicht angeboten
            EventInput("salary", "CASH_BOOKING", date(2026, 7, 15)),
            (PositionInput("salary-cash", self.cash.account_id, date(2026, 7, 15), currency="EUR", amount=ExactValue("2500")),)))
        other = self.store.save_instrument(InstrumentInput("Anderes Wertpapier", "security", isin="DE000BAY0017"), None)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                               ("other-security-income", seed.import_id, None, other.instrument_id))
        job, preview = self._undecided_preview("manual-notice.pdf")
        item = self._tax_notice_without_depot(preview, date(2026, 6, 30), credit="18.95")  # Betrag passt zu keiner Gutschrift
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        report = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "manual-notice"))
        self.assertEqual(len(report.parked_assignment_ids), 1)
        record, = self.workflow.list_document_assignments("open").items
        self.assertEqual([(value.event_id, value.match) for value in record.suggestions], [("income-near", "manual")],
                         "Buchung eines anderen Wertpapiers und Gehalt werden nicht angeboten")
        from portman_v10.web.server import create_app
        html = create_app(self.workflow).test_client().get("/assignments").get_data(as_text=True)
        self.assertIn(f'id="manual-hint-{record.assignment_id}"', html)
        self.assertIn('value="income-near"  required>', html, "manuelle Auswahl ohne Vorauswahl")
        with self.assertRaises(ApplicationError):
            self.workflow.assign_document(AssignDocument(record.assignment_id, "other-security-income", record.revision))
        assigned = self.workflow.assign_document(AssignDocument(record.assignment_id, "income-near", record.revision))
        self.assertEqual((assigned.status, assigned.assigned_event_id, assigned.assigned_by), ("assigned", "income-near", "manual"))

    def test_tax_notice_links_to_income_booked_after_accrual_and_fills_open_depot(self):
        """V10-123: Zufluss 01.07., Ertrag am 04.07. mit „Depot offen“; Depotnummer der Mitteilung ergänzt das Depot."""
        from portman_v10.infrastructure.preview_codec import encode_preview

        second = self.store.save_account(AccountInput(
            "Zweitdepot", "position", "depot", "comdirect", reference_account_id=self.cash.account_id,
            identifiers=(AccountIdentifier("depot_number", "comdirect", "654321"),)), None)
        for depot in (self.depot, second):
            self.workflow.save_depot_cash_account_link(DepotCashAccountLinkInput(
                depot.account_id, self.cash.account_id, "income_credit", "2026-01-01", "2026-12-31", False), None)
        _upload, seed, _preview = self._ready_preview(name="tax-notice-seed.pdf")
        self._income_with_attribution("income-later", date(2026, 7, 4), None, seed.import_id)
        self._income_with_attribution("income-other-depot", date(2026, 7, 2), second.account_id, seed.import_id)
        self._income_with_attribution("income-too-late", date(2026, 7, 13), None, seed.import_id)
        job, preview = self._undecided_preview("tax-notice-window.pdf")
        item = self._tax_notice_item(preview, date(2026, 7, 1), (("depot_number", "123456"), ("depot_bank", "comdirect")))
        self.assertEqual(self.store.tax_information_targets(item), ("income-later",),
                         "anderes Depot und Buchung nach mehr als zehn Tagen scheiden aus")
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        state = self.workflow.get_import_review_state(job.import_id).items[0]
        self.assertEqual((state.automatic_action, state.automatic_target_id), ("link", "income-later"))
        report = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "tax-window"))
        self.assertEqual(report.linked_event_ids, ("income-later",))
        self.assertIn(("other", "exemption_order_used", ExactValue("0.5"), "EUR"),
                      {value[:4] for value in self.store.get_transaction("income-later").component_details})
        self.assertEqual(self.store.get_transaction("income-later").instrument_attributions,
                         ((self.instrument.instrument_id, self.depot.account_id),))

    def test_tax_notice_rate_without_currency_is_stored_on_linked_income(self):
        """Nutzerentscheidung 23.11.2026 (Migration 0056): Der Teilfreistellungssatz (Anteil ohne Währung) bleibt an der Buchung."""
        import sqlite3
        from portman_v10.infrastructure.preview_codec import encode_preview

        _upload, seed, _preview = self._ready_preview(name="rate-seed.pdf")
        self._income_with_attribution("income-rate", date(2026, 7, 1), self.depot.account_id, seed.import_id)
        job, preview = self._undecided_preview("rate-notice.pdf")
        item = self._tax_notice_item(preview, date(2026, 7, 1), (("depot_number", "123456"), ("depot_bank", "comdirect")))
        rate = PreviewComponent("tax_detail", "partial_exemption_rate", ExactValue("0.3"), None, "explanatory", False,
                                "tax-detail-event", 2026, self.cash.account_id, ("rate-evidence",), date(2026, 7, 1))
        item = replace(item, components=(*item.components, rate))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        report = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "rate"))
        self.assertEqual(report.linked_event_ids, ("income-rate",))
        self.assertIn(("other", "partial_exemption_rate", ExactValue("0.3"), None),
                      {value[:4] for value in self.store.get_transaction("income-rate").component_details})
        # Nur der Satz darf ohne Währung stehen; andere Beträge und Sätze außerhalb 0–1 bleiben verboten.
        for subtype, amount in (("exemption_order_used", "0.5"), ("partial_exemption_rate", "30")):
            with self.assertRaises(sqlite3.IntegrityError), self.store.transaction() as connection:
                connection.execute("INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,"
                                   "component_subtype) VALUES(?,?,'other',?,NULL,?)", (f"bad-{subtype}", "income-rate", amount, subtype))
        # Rücknahme der Mitteilung entfernt auch den Satz (Herkunft „0.3|None“).
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rate-rollback"))
        self.assertFalse([value for value in self.store.get_transaction("income-rate").component_details
                          if value[1] in {"partial_exemption_rate", "exemption_order_used"}])

    def test_tax_notice_prefers_income_on_accrual_day_and_leaves_ambiguous_choice_open(self):
        """V10-123: Treffer am Zuflusstag haben Vorrang; zwei Treffer am selben Tag bleiben Auswahl ohne Automatik."""
        from portman_v10.infrastructure.preview_codec import encode_preview

        self.workflow.save_depot_cash_account_link(DepotCashAccountLinkInput(
            self.depot.account_id, self.cash.account_id, "income_credit", "2026-01-01", "2026-12-31", False), None)
        _upload, seed, _preview = self._ready_preview(name="tax-notice-seed-2.pdf")
        self._income_with_attribution("income-same-day", date(2026, 7, 1), self.depot.account_id, seed.import_id)
        self._income_with_attribution("income-next-day", date(2026, 7, 2), self.depot.account_id, seed.import_id)
        probe = self._tax_notice_item(_preview, date(2026, 7, 1))
        self.assertEqual(self.store.tax_information_targets(probe), ("income-same-day",))
        self._income_with_attribution("income-same-day-2", date(2026, 7, 1), self.depot.account_id, seed.import_id)
        job, preview = self._undecided_preview("tax-notice-sameday.pdf")
        item = self._tax_notice_item(preview, date(2026, 7, 1))
        self.assertEqual(sorted(self.store.tax_information_targets(item)), ["income-same-day", "income-same-day-2"])
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        state = self.workflow.get_import_review_state(job.import_id).items[0]
        self.assertIsNone(state.automatic_action)
        self.assertIn("link", state.allowed_actions)

    def test_advance_tax_without_cash_is_recorded_as_tax_notice_per_instrument_and_depot(self):
        """V10-123 (Nutzerentscheidung): Vorabpauschale ohne Steuerabzug → Steuerinformation am Instrument/Depot, keine Buchung."""
        from portman_v10.infrastructure.preview_codec import encode_preview

        job, preview = self._undecided_preview("advance-tax.pdf")
        item = replace(
            self._tax_notice_item(preview, date(2025, 1, 2), (("depot_number", "123456"), ("depot_bank", "comdirect"))),
            handler_id="vorabpauschale", plugin_id="user.comdirect-ertraege",
            components=(PreviewComponent("tax_detail", "advance_before_partial_exemption", ExactValue("12.34"), "EUR", "explanatory", False,
                                         "advance", 2025, self.cash.account_id, ("advance-evidence",), date(2025, 1, 2)),
                        PreviewComponent("tax", "CAPITAL_GAINS_TAX", ExactValue("0"), "EUR", "explanatory", False,
                                         source_evidence_ids=("kest-evidence",))),
        )
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        state = self.workflow.get_import_review_state(job.import_id)
        self.assertEqual(state.items[0].automatic_action, "accept")
        self.assertIn("accept", state.items[0].allowed_actions)
        report = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "advance-tax"))
        self.assertEqual((report.created_event_ids, report.linked_event_ids, report.parked_assignment_ids), ((), (), ()))
        notice, = self.store.list_instrument_tax_notices(self.instrument.instrument_id)
        self.assertEqual((notice["notice_kind"], notice["depot_account_id"], notice["tax_year"], notice["accrual_date"]),
                         ("ADVANCE_TAX", self.depot.account_id, 2025, "2025-01-02"))
        self.assertIn({"category": "tax_detail", "kind": "advance_before_partial_exemption", "amount": "12.34", "currency": "EUR",
                       "evidence_ids": ["advance-evidence"]}, notice["components"])
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "advance-tax-rollback"))
        self.assertEqual(self.store.list_instrument_tax_notices(self.instrument.instrument_id), ())

    def test_comdirect_tax_information_adds_only_missing_details_to_matching_dividend(self):
        from portman_v10.infrastructure.preview_codec import encode_preview

        tax_day = date(2026, 7, 1)
        self.workflow.save_depot_cash_account_link(DepotCashAccountLinkInput(
            self.depot.account_id, self.cash.account_id, "income_credit", "2026-01-01", "2026-12-31", False,
        ), None)
        income_source = ("comdirect\nAbrechnung Dividendengutschrift\nZu Ihren Gunsten EUR 8,00\n"
                         "Kapitalertragsteuer EUR 1,00\n"
                         "Stk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\n"
                         "IBAN DE00000000000000000001\nValuta 01.07.2026\nReferenz: DIV-TAX-001")
        income_upload, target_job, income_preview = self._ready_preview(
            income_source, "tax-detail-target-dividend.pdf",
        )
        income_report = self.workflow.commit_import(
            CommitImport(target_job.import_id, income_preview.revision, "tax-detail-target-income-commit"),
        )
        self.assertEqual(len(income_report.created_event_ids), 1)
        target_event_id = income_report.created_event_ids[0]
        self.assertEqual(self.store.load_event(target_event_id).event.kind, "DIVIDEND")
        self.assertIn(("tax", "CAPITAL_GAINS_TAX", ExactValue("1"), "EUR"),
                      {value[:4] for value in self.store.get_transaction(target_event_id).component_details})

        tax_upload, tax_job, preview = self._ready_preview(name="tax-detail-complement.pdf")
        source = replace(
            preview.items[0], kind="information", suggested_kind="information", review_status="information",
            movements=(), account_ids=(), instrument_ids=(self.instrument.instrument_id,),
            components=(
                PreviewComponent("tax", "CAPITAL_GAINS_TAX", ExactValue("1"), "EUR", "explanatory", False,
                                 source_evidence_ids=("same-withholding-evidence",)),
                PreviewComponent("tax", "solidarity_surcharge", ExactValue("0.2"), "EUR", "explanatory", False,
                                 source_evidence_ids=("missing-tax-evidence",)),
                PreviewComponent("tax_detail", "exemption_order_used", ExactValue("0.5"), "EUR", "explanatory", False,
                                 "tax-detail-event", 2026, self.depot.account_id, ("exemption-evidence",), tax_day),
            ),
            references=(), original_text=None, source_evidence=(), missing_fields=(), missing_codes=(),
            conflicts=(), warnings=(),
        )
        classified, = self.workflow._classify_candidates((source,), tax_job.import_id)
        target_conflicts = tuple(value for value in classified.conflicts if value.related_event_id)
        self.assertEqual({value.related_event_id for value in target_conflicts}, {target_event_id})
        contradictory = replace(classified, components=tuple(
            replace(component, amount=ExactValue("1.1"))
            if component.kind == "CAPITAL_GAINS_TAX" else component
            for component in classified.components
        ))
        self.assertFalse(self.store.can_link_tax_information(
            contradictory, target_event_id, tax_job.import_id,
        ))
        updated = replace(preview, items=(classified,))
        self.store.replace_import_preview_items(tax_job.import_id, preview.revision, encode_preview(updated))
        state = self.workflow.get_import_review_state(tax_job.import_id).items[0]
        self.assertIn("link", state.allowed_actions)
        self.assertEqual(state.blocker_code, "POSSIBLE_DUPLICATE")
        linked_preview = self.workflow.resolve_import_item(
            tax_job.import_id,
            ConflictDecision(classified.candidate_id, "link", target_id=target_event_id,
                             candidate_revision=classified.revision),
            preview.revision,
        )
        report = self.workflow.commit_import(CommitImport(tax_job.import_id, linked_preview.revision, "tax-detail-link"))
        self.assertEqual(report.linked_event_ids, (target_event_id,))
        detail = self.store.get_transaction(target_event_id)
        components = {(kind, subtype, amount, currency) for kind, subtype, amount, currency, _evidence in detail.component_details}
        self.assertTrue({
            ("tax", "CAPITAL_GAINS_TAX", ExactValue("1"), "EUR"),
            ("tax", "solidarity_surcharge", ExactValue("0.2"), "EUR"),
            ("other", "exemption_order_used", ExactValue("0.5"), "EUR"),
        } <= components)
        self.assertEqual(sum(1 for value in detail.component_details if value[1] == "CAPITAL_GAINS_TAX"), 1)
        activity = self.workflow.get_depot_activity(self.depot.account_id, self.instrument.instrument_id, tax_day)
        self.assertEqual({line.subtype: line.amount for line in activity.lines if line.category == "tax"}, {
            "CAPITAL_GAINS_TAX": ExactValue("1"),
            "solidarity_surcharge": ExactValue("0.2"),
        })

        report_source = ("comdirect\nFinanzreport Nr. 921 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 100,00\n01.07.2026 01.07.2026 Ertragsgutschrift +8,00\n"
                         "Neuer Saldo 01.07.2026 108,00")
        report_upload = self._upload(report_source, "tax-linked-income-report.pdf")
        report_job = self.workflow.wait(
            self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10,
        )
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report_item = next(item for item in report_preview.items if item.movements)
        self.assertEqual(self.store.preview_auto_action(report_item), ("link", target_event_id), report_item.conflicts)
        report_commit = self.workflow.commit_import(
            CommitImport(report_job.import_id, report_preview.revision, "tax-linked-income-report-commit"),
        )
        self.assertEqual(report_commit.linked_event_ids, (target_event_id,))
        self.assertEqual(len(self.store.search_transactions(Search()).items), 1)
        self.assertEqual(set(self.store.load_event(target_event_id).document_ids),
                         {income_upload.document.document_id, report_upload.document.document_id,
                          tax_upload.document.document_id})

        tax_rollback = self.workflow.preview_rollback(RollbackSelection((tax_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(
            tax_rollback.plan_id, tax_rollback.revision, "tax-details-rollback",
        ))
        after_tax_rollback = self.store.get_transaction(target_event_id)
        self.assertEqual(set(after_tax_rollback.source_document_ids),
                         {income_upload.document.document_id, report_upload.document.document_id})
        remaining_components = {value[:4] for value in after_tax_rollback.component_details}
        self.assertIn(("tax", "CAPITAL_GAINS_TAX", ExactValue("1"), "EUR"), remaining_components)
        self.assertNotIn(("tax", "solidarity_surcharge", ExactValue("0.2"), "EUR"), remaining_components)
        self.assertNotIn(("other", "exemption_order_used", ExactValue("0.5"), "EUR"), remaining_components)

        report_rollback = self.workflow.preview_rollback(RollbackSelection((report_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(
            report_rollback.plan_id, report_rollback.revision, "tax-linked-income-report-rollback",
        ))
        after_report_rollback = self.store.get_transaction(target_event_id)
        self.assertEqual(after_report_rollback.source_document_ids, (income_upload.document.document_id,))
        self.assertIn(("tax", "CAPITAL_GAINS_TAX", ExactValue("1"), "EUR"),
                      {value[:4] for value in after_report_rollback.component_details})
        self.assertEqual(len(self.store.search_transactions(Search()).items), 1)

    def test_real_parser_dividend_uses_cash_credit_without_depot_quantity(self):
        source = """comdirect
Abrechnung Dividendengutschrift
Zu Ihren Gunsten EUR 3,68
Stk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511
IBAN DE00000000000000000001
Valuta 01.07.2026
Referenz: DIVREF0001"""
        self.store.save_depot_cash_account_link(DepotCashAccountLinkInput(
            self.depot.account_id, self.cash.account_id, "income_credit", "2026-01-01", "2026-12-31", False,
        ), None)
        uploaded = self._upload(source, "dividend-with-reference.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertTrue(preview.items, preview.documents)
        item = preview.items[0]
        self.assertEqual((preview.documents[0].handler_id, item.kind, item.review_status), ("dividendengutschrift", "DIVIDEND", "complete_candidate"))
        self.assertEqual(item.instrument_ids, (self.instrument.instrument_id,))
        self.assertEqual(item.instrument_ids, (self.instrument.instrument_id,))
        self.assertEqual([(value.movement_type, value.amount.text) for value in item.movements], [("cash", "3.68")])
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        current = self.workflow.get_import_preview(job.import_id)
        committed = self.workflow.commit_import(CommitImport(job.import_id, current.revision, "real-parser-dividend"))
        event_id = committed.created_event_ids[0]
        connection = self.store.connect()
        try:
            attributions = connection.execute(
                "SELECT depot_account_id,instrument_id FROM event_instrument_attributions WHERE event_id=? AND import_id=?",
                (event_id, job.import_id),
            ).fetchall()
            self.assertEqual([(row[0], row[1]) for row in attributions], [(self.depot.account_id, self.instrument.instrument_id)])
        finally:
            connection.close()
        summary = self.workflow.get_transaction(event_id).summary
        self.assertEqual((summary.cash_flow_classification, summary.cash_flow_source), ("income", "import"))
        revision = self.workflow.list_imports().data_revision
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "external_inflow", revision))
        _extra_upload, extra_job, _extra_preview = self._ready_preview(name="dividend-retained-attribution.pdf")
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                (event_id, extra_job.import_id, self.depot.account_id, self.instrument.instrument_id),
            )
        connection = self.store.connect()
        try:
            rows = connection.execute("SELECT currency,amount_decimal,instrument_id,quantity_decimal FROM positions").fetchall()
            self.assertEqual([(row[0], row[1], row[2], row[3]) for row in rows], [("EUR", "3.68", None, None)])
        finally:
            connection.close()
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        removed = self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "rollback-imported-income"))
        self.assertEqual(removed.retained_event_ids, (event_id,))
        connection = self.store.connect()
        try:
            classifications = connection.execute(
                "SELECT classification,source_kind,import_id FROM cash_flow_classifications WHERE event_id=?", (event_id,)
            ).fetchall()
            self.assertEqual([(row["classification"], row["source_kind"], row["import_id"]) for row in classifications],
                             [("external_inflow", "manual", None)])
            remaining_attributions = connection.execute(
                "SELECT import_id FROM event_instrument_attributions WHERE event_id=?", (event_id,),
            ).fetchall()
            self.assertEqual([row["import_id"] for row in remaining_attributions], [extra_job.import_id])
        finally:
            connection.close()
        self.assertEqual(self.workflow.get_transaction(event_id).summary.cash_flow_classification, "external_inflow")
        activity = self.workflow.get_depot_activity(self.depot.account_id, self.instrument.instrument_id, date(2026, 7, 1))
        self.assertEqual(activity.booking_count, 1)

    def test_comdirect_dividend_and_income_without_bank_reference_are_accepted_when_no_match(self):
        samples = (
            ("dividendengutschrift", "Abrechnung Dividendengutschrift\nBruttoertrag EUR 5,00\nZu Ihren Gunsten EUR 3,68"),
            ("ertragsgutschrift", "Abrechnung Ertragsgutschrift\nZinsgutschrift EUR 5,00\nZu Ihren Gunsten EUR 5,00"),
        )
        for handler, body in samples:
            with self.subTest(handler=handler):
                uploaded = self._upload(
                    f"comdirect\n{body}\nIBAN DE00000000000000000001\nValuta 01.07.2026", f"{handler}-no-reference.pdf"
                )
                job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
                preview = self.workflow.get_import_preview(job.import_id)
                item = preview.items[0]
                self.assertEqual(preview.documents[0].handler_id, handler)
                self.assertEqual(item.review_status, "complete_candidate")
                self.assertEqual(item.missing_fields, ("Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden",))
                self.assertEqual(item.movements[0].movement_type, "cash")
                self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
                current = self.workflow.get_import_preview(job.import_id)
                report = self.workflow.commit_import(CommitImport(job.import_id, current.revision, f"accept-no-reference-{handler}"))
                summary = self.workflow.get_transaction(report.created_event_ids[0]).summary
                self.assertEqual(summary.completeness, "complete")
                self.assertIn("Bankreferenz fehlt oder ist nicht eindeutig", summary.notices[0])
                self.assertEqual(summary.cash_flow_classification, "income")

    def test_comdirect_dividend_without_bank_reference_is_held_for_exact_duplicate(self):
        first = self._upload(
            "comdirect\nAbrechnung Dividendengutschrift\nZu Ihren Gunsten EUR 3,68\nIBAN DE00000000000000000001\nValuta 01.07.2026\nReferenz: DIVREF0001",
            "dividend-with-reference.pdf",
        )
        first_job = self.workflow.wait(self.workflow.start_import(ImportStart((first.document.document_id,))).job_id, 10)
        first_preview = self.workflow.get_import_preview(first_job.import_id)
        first_item = first_preview.items[0]
        self.workflow.resolve_import_item(first_job.import_id, ConflictDecision(first_item.candidate_id, "accept", candidate_revision=first_item.revision), first_preview.revision)
        first_current = self.workflow.get_import_preview(first_job.import_id)
        self.workflow.commit_import(CommitImport(first_job.import_id, first_current.revision, "first-dividend-with-reference"))

        second = self._upload(
            "comdirect\nAbrechnung Dividendengutschrift\nZu Ihren Gunsten EUR 3,68\nIBAN DE00000000000000000001\nValuta 01.07.2026",
            "duplicate-dividend-without-reference.pdf",
        )
        second_job = self.workflow.wait(self.workflow.start_import(ImportStart((second.document.document_id,))).job_id, 10)
        second_preview = self.workflow.get_import_preview(second_job.import_id)
        second_item = second_preview.items[0]
        self.assertEqual(second_item.review_status, "complete_candidate")
        self.assertTrue(any(value.code == ErrorCode.POSSIBLE_DUPLICATE for value in second_item.conflicts))
        self.workflow.resolve_import_item(second_job.import_id, ConflictDecision(second_item.candidate_id, "accept", candidate_revision=second_item.revision), second_preview.revision)
        second_current = self.workflow.get_import_preview(second_job.import_id)
        with self.assertRaises(ApplicationError) as blocked:
            self.workflow.commit_import(CommitImport(second_job.import_id, second_current.revision, "reject-duplicate-dividend"))
        self.assertEqual(blocked.exception.code, ErrorCode.VALIDATION_ERROR)
        target_id = next(value.related_event_id for value in second_item.conflicts if value.related_event_id)
        self.workflow.resolve_import_item(second_job.import_id,
            ConflictDecision(second_item.candidate_id, "link", target_id=target_id, candidate_revision=second_item.revision), second_current.revision)
        linked_preview = self.workflow.get_import_preview(second_job.import_id)
        linked = self.workflow.commit_import(CommitImport(second_job.import_id, linked_preview.revision, "link-duplicate-dividend"))
        self.assertEqual(linked.linked_event_ids, (target_id,))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
        finally:
            connection.close()

        nearby = self._upload(
            "comdirect\nAbrechnung Dividendengutschrift\nZu Ihren Gunsten EUR 3,68\nIBAN DE00000000000000000001\nValuta 03.07.2026",
            "nearby-dividend-without-reference.pdf",
        )
        nearby_job = self.workflow.wait(self.workflow.start_import(ImportStart((nearby.document.document_id,))).job_id, 10)
        nearby_item = self.workflow.get_import_preview(nearby_job.import_id).items[0]
        self.assertTrue(any("abweichendem Buchungstag" in value.message for value in nearby_item.conflicts))

    def test_real_parser_redemption_and_income_interest_handlers_have_distinct_effects(self):
        samples = (
            ("einloesung", "Abrechnung Einlösung\nStk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\nDepotnummer: 123456\nIBAN DE00000000000000000001\nZu Ihren Gunsten EUR 100,00\nValuta 01.07.2026\nReferenz: REDEMPTION0001", [("cash", "100"), ("quantity", "-1")]),
            ("ertragsgutschrift", "Abrechnung Ertragsgutschrift\nZinsgutschrift EUR 5,00\nZu Ihren Gunsten EUR 5,00\nIBAN DE00000000000000000001\nValuta 01.07.2026\nReferenz: INCOME00001", [("cash", "5")]),
        )
        for handler, source, expected_movements in samples:
            with self.subTest(handler=handler):
                uploaded = self._upload("comdirect\n" + source, f"{handler}-with-reference.pdf")
                job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
                preview = self.workflow.get_import_preview(job.import_id)
                item = preview.items[0]
                self.assertEqual(preview.documents[0].handler_id, handler)
                self.assertEqual(item.review_status, "complete_candidate")
                self.assertEqual([(value.movement_type, value.amount.text) for value in item.movements], expected_movements)
                self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
                current = self.workflow.get_import_preview(job.import_id)
                report = self.workflow.commit_import(CommitImport(job.import_id, current.revision, f"real-parser-{handler}"))
                self.assertEqual(len(report.created_event_ids), 1)

    def test_redemption_without_any_evidenced_date_is_held_and_commit_rechecks_it(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview
        from portman_parsers.api import MissingValue

        registry = self.workflow.parser.registry
        original_parse = registry.parse

        def parse_without_dates(document, detection):
            parsed = original_parse(document, detection)
            events = tuple(replace(
                event,
                event_date=MissingValue.NOT_FOUND,
                event_date_type=MissingValue.UNKNOWN,
                event_date_evidence_ids=(),
                trades=tuple(replace(trade, trade_date=MissingValue.NOT_FOUND,
                                     execution_date=MissingValue.NOT_FOUND, value_date=MissingValue.NOT_FOUND)
                             for trade in event.trades),
            ) for event in parsed.events)
            return replace(parsed, events=events)

        def start_date_less_import(report_number, filename):
            source = (f"comdirect\nAbrechnung Einlösung\n"
                      "Stk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\n"
                      "Depotnummer: 123456\nIBAN DE00000000000000000001\n"
                      "Zu Ihren Gunsten EUR 100,00\nValuta 01.07.2026\n"
                      f"Referenz: REDDATELESS{report_number}")
            uploaded = self._upload(source, filename)
            with patch.object(registry, "parse", side_effect=parse_without_dates):
                job = self.workflow.wait(self.workflow.start_import(
                    ImportStart((uploaded.document.document_id,))).job_id, 10)
            return job, self.workflow.get_import_preview(job.import_id)

        ignored_job, ignored_preview = start_date_less_import("901", "redemption-date-less-ignore.pdf")
        self.assertTrue(ignored_preview.items, ignored_preview.documents)
        ignored_item = ignored_preview.items[0]
        self.assertEqual(ignored_item.review_status, "needs_review")
        self.assertIn("belegtes Buchungsdatum fehlt", ignored_item.missing_fields)
        review = self.workflow.get_import_review_state(ignored_job.import_id)
        self.assertNotIn("accept", review.items[0].allowed_actions)
        self.assertNotIn("accept_unmatched", review.items[0].allowed_actions)
        ignored_preview = self.workflow.resolve_import_item(
            ignored_job.import_id,
            ConflictDecision(ignored_item.candidate_id, "ignore", candidate_revision=ignored_item.revision),
            ignored_preview.revision,
        )
        ignored_commit = self.workflow.commit_import(
            CommitImport(ignored_job.import_id, ignored_preview.revision, "redemption-date-less-ignore"))
        self.assertEqual(ignored_commit.created_event_ids, ())

        blocked_job, blocked_preview = start_date_less_import("902", "redemption-date-less-block.pdf")
        blocked_item = blocked_preview.items[0]
        manipulated_item = replace(blocked_item, review_status="complete_candidate", missing_fields=())
        manipulated_preview = replace(blocked_preview, items=(manipulated_item,))
        self.store.replace_import_preview_items(
            blocked_job.import_id, blocked_preview.revision, encode_preview(manipulated_preview))
        ready = self.workflow.resolve_import_item(
            blocked_job.import_id,
            ConflictDecision(blocked_item.candidate_id, "accept", candidate_revision=blocked_item.revision),
            blocked_preview.revision,
        )
        with self.assertRaises(ApplicationError) as rejected:
            self.workflow.commit_import(
                CommitImport(blocked_job.import_id, ready.revision, "redemption-date-less-block"))
        self.assertEqual(rejected.exception.code, ErrorCode.VALIDATION_ERROR)
        self.assertIn("Kandidat", rejected.exception.message)
        self.assertIn("belegtes Buchungsdatum fehlt", rejected.exception.message)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        finally:
            connection.close()

    def test_a2h57n_purchase_parser_preserves_quarter_share_and_identifier(self):
        source = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: A2H57N
ISIN: LU1681041973
Nennwert Zum Kurs von
St. 0,25 EUR 199,68
Kurswert : EUR 49,92
Valuta 02.05.2025
Zu Ihren Lasten EUR 49,92
Steuerliche Behandlung: Wertpapierkauf Nr. 266D25000000001 vom 02.05.2025
Stk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973
IBAN DE00000000000000000001"""
        uploaded = self._upload(source, "synthetic-a2h57n-buy.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertEqual(preview.documents[0].handler_id, "wertpapierkauf")
        self.assertEqual(dict(item.references)["security_wkn"], "A2H57N")
        self.assertEqual(dict(item.references)["security_isin"], "LU1681041973")
        self.assertEqual([(movement.movement_type, movement.amount.text) for movement in item.movements], [("cash", "-49.92"), ("quantity", "0.25")])
        self.assertTrue(item.source_evidence)

    def test_buy_without_fee_line_and_differing_settlement_keeps_cost_basis_unknown(self):
        """Ohne Gebührenzeile ist die Kostenbasis nur bei Kurswert = Endbetrag = Belastung belegt; sonst unbekannt."""
        from portman_v10.application.contracts import CommitImport

        source = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: A2H57N
ISIN: LU1681041973
Nennwert Zum Kurs von
St. 0,25 EUR 199,68
Kurswert : EUR 49,92
Valuta 02.05.2025
Zu Ihren Lasten EUR 50,92
Steuerliche Behandlung: Wertpapierkauf Nr. 266D25000000002 vom 02.05.2025
Stk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973
IBAN DE00000000000000000001
Referenz: A2HBUY000002"""
        uploaded = self._upload(source, "a2h57n-differing.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertFalse([component for component in item.components if component.category == "fee"])
        if item.review_status != "complete_candidate" or item.disposition != "new":
            self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
            preview = self.workflow.get_import_preview(job.import_id)
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "a2h57n-differing"))
        event = self.store.load_event(committed.created_event_ids[0])
        self.assertEqual(len(event.lots), 1)
        self.assertEqual((event.lots[0].original_cost, event.lots[0].cost_currency), (None, None),
                         "Abweichung ohne Gebührenzeile: keine Kostenbasis unterstellen")

    def test_a2h57n_confirmed_import_creates_instrument_once_and_reuses_it(self):
        from portman_v10.application.contracts import CommitImport

        source = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: A2H57N
ISIN: LU1681041973
Nennwert Zum Kurs von
St. 0,25 EUR 199,68
Kurswert : EUR 49,92
Valuta 02.05.2025
Zu Ihren Lasten EUR 49,92
Steuerliche Behandlung: Wertpapierkauf Nr. 266D25000000001 vom 02.05.2025
Stk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973
IBAN DE00000000000000000001
Referenz: A2HBUY000001"""

        def preview_for(document_text, document_name):
            uploaded = self._upload(document_text, document_name)
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
            return uploaded, job, self.workflow.get_import_preview(job.import_id)

        uploaded, job, preview = preview_for(source, "a2h57n-original.pdf")
        item = preview.items[0]
        self.assertEqual(item.instrument_resolution, "will_create")
        self.assertEqual(item.instrument_message, "Neues Instrument wird angelegt: AIS-AM.E.H.D.F.EOC (LU1681041973)")
        quantity = next(movement for movement in item.movements if movement.movement_type == "quantity")
        self.assertEqual((quantity.instrument_isin, quantity.instrument_wkn, quantity.instrument_name),
                         ("LU1681041973", "A2H57N", "AIS-AM.E.H.D.F.EOC"))
        self.assertEqual((quantity.instrument_resolution, quantity.instrument_resolution_code),
                         ("will_create", "INSTRUMENT_CREATION_PENDING"))
        self.assertTrue(quantity.instrument_isin_evidence_ids or quantity.instrument_wkn_evidence_ids
                        or quantity.instrument_name_evidence_ids)
        self.assertEqual(item.review_status, "complete_candidate")
        self.assertEqual(self.store.match_instrument_identifier("ISIN", "standard", "LU1681041973"), ())
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        preview = self.workflow.get_import_preview(job.import_id)
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "a2h57n-create"))
        self.assertEqual(len(committed.created_event_ids), 1)
        self.assertEqual(len(committed.created_instrument_ids), 1)
        instrument_id = committed.created_instrument_ids[0]
        connection = self.store.connect()
        try:
            attributions = connection.execute(
                "SELECT depot_account_id,instrument_id FROM event_instrument_attributions WHERE event_id=? AND import_id=?",
                (committed.created_event_ids[0], job.import_id),
            ).fetchall()
            self.assertEqual([(row[0], row[1]) for row in attributions], [(self.depot.account_id, instrument_id)])
        finally:
            connection.close()
        replay = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "a2h57n-create"))
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.created_instrument_ids, (instrument_id,))
        self.assertEqual(self.store.match_instrument_identifier("ISIN", "standard", "LU1681041973"), (instrument_id,))
        self.assertEqual(self.store.get_instrument(instrument_id).asset_type, "security")
        created_instrument = self.store.get_instrument(instrument_id)
        self.assertEqual((created_instrument.review_status, created_instrument.created_by_import_id),
                         ("auto_created", job.import_id))
        event = self.store.load_event(committed.created_event_ids[0])
        self.assertEqual([(position.instrument_id, position.quantity.text) for position in event.positions if position.instrument_id], [(instrument_id, "0.25")])
        self.assertEqual(len(event.lots), 1, "Ein comdirect-Kauf legt ein Stücklot an")
        self.assertEqual((event.lots[0].quantity, event.lots[0].original_cost, event.lots[0].cost_currency),
                         (ExactValue("0.25"), ExactValue("49.92"), "EUR"),
                         "Kurswert = Endbetrag = Belastung: gebührenfreier Kauf, Kostenbasis ist die Belastung")

        repeated_upload, repeated_job, repeated_preview = preview_for(source, "a2h57n-repeat.pdf")
        repeated = repeated_preview.items[0]
        self.assertEqual(repeated.disposition, "conflict")
        self.workflow.resolve_import_item(repeated_job.import_id, ConflictDecision(
            repeated.candidate_id, "link", target_id=committed.created_event_ids[0], candidate_revision=repeated.revision
        ), repeated_preview.revision)
        repeated_preview = self.workflow.get_import_preview(repeated_job.import_id)
        repeated_report = self.workflow.commit_import(CommitImport(repeated_job.import_id, repeated_preview.revision, "a2h57n-repeat"))
        self.assertEqual(repeated_report.created_event_ids, ())
        self.assertEqual(repeated_report.created_instrument_ids, ())
        self.assertEqual(repeated_report.linked_event_ids, committed.created_event_ids)

        # Einen anderen TARGET-Bankarbeitstag verwenden, damit diese Wiederverwendungsprüfung
        # nicht zusätzlich den unabhängigen Wochenendhinweis auslöst.
        second_source = source.replace("02.05.2025", "05.05.2025").replace("A2HBUY000001", "A2HBUY000002")
        _, second_job, second_preview = preview_for(second_source, "a2h57n-second.pdf")
        second_item = second_preview.items[0]
        self.assertEqual(second_item.instrument_resolution, "existing")
        self.assertEqual(second_item.instrument_ids, (instrument_id,))
        self.workflow.resolve_import_item(second_job.import_id, ConflictDecision(
            second_item.candidate_id, "accept", candidate_revision=second_item.revision
        ), second_preview.revision)
        second_preview = self.workflow.get_import_preview(second_job.import_id)
        second_report = self.workflow.commit_import(CommitImport(second_job.import_id, second_preview.revision, "a2h57n-second"))
        self.assertEqual(len(second_report.created_event_ids), 1)
        self.assertEqual(second_report.created_instrument_ids, ())
        self.assertEqual(self.store.match_instrument_identifier("ISIN", "standard", "LU1681041973"), (instrument_id,))
        self.assertEqual(uploaded.document.document_id, repeated_upload.document.document_id)

    def test_auto_created_instrument_can_be_confirmed_with_revision(self):
        from portman_v10.application.contracts import CommitImport
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: A2H57N
Stk. 1,000 Fonds, WKN / ISIN: A2H57N
IBAN DE00000000000000000001
Valuta 02.05.2025
Zu Ihren Lasten EUR 10,00
Referenz: WKNCONFIRM0001"""
        _, job, preview = self._ready_preview(source.replace("WKN: A2H57N\n", "ISIN: LU1681041973\n"), "wkn-only-buy.pdf")
        item = preview.items[0]
        quantity = next(movement for movement in item.movements if movement.movement_type == "quantity")
        quantity = replace(quantity, instrument_id=None, instrument_isin=None, instrument_wkn="A2H57N",
                           instrument_resolution="will_create", instrument_resolution_code="INSTRUMENT_CREATION_PENDING")
        item = replace(item, movements=tuple(quantity if movement.movement_type == "quantity" else movement for movement in item.movements),
                       instrument_ids=(), instrument_resolution="will_create",
                       references=tuple((key, "A2H57N" if key == "security_wkn" else None if key == "security_isin" else value)
                                       for key, value in item.references))
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(item,))))
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(item.instrument_resolution, "will_create")
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(
            item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        preview = self.workflow.get_import_preview(job.import_id)
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "wkn-only-create"))
        instrument_id, = report.created_instrument_ids
        instrument = self.store.get_instrument(instrument_id)
        self.assertEqual(instrument.name, "Instrument A2H57N")
        self.assertEqual((instrument.wkn, instrument.review_status), ("A2H57N", "auto_created"))
        confirmed = self.workflow.confirm_instrument_review(instrument_id, instrument.revision)
        self.assertEqual(confirmed.review_status, "confirmed")
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.confirm_instrument_review(instrument_id, instrument.revision)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_dividend_without_quantity_can_create_and_rollback_instrument(self):
        source = """comdirect
Abrechnung Dividendengutschrift
Bruttoertrag EUR 5,00
Zu Ihren Gunsten EUR 3,68
Stk. 1,000 Fonds, WKN / ISIN: A2H57N / LU1681041973
Depotnummer: 123456
IBAN DE00000000000000000001
Valuta 01.07.2026
Referenz: DIVAUTO000001"""
        _, job, preview = self._ready_preview(source, "dividend-auto-instrument.pdf")
        item = preview.items[0]
        self.assertEqual(item.kind, "DIVIDEND")
        self.assertTrue(item.movements)
        self.assertFalse(any(movement.movement_type == "quantity" for movement in item.movements))
        self.assertEqual(item.instrument_resolution, "will_create")

        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "dividend-auto-instrument"))
        instrument_id, = committed.created_instrument_ids
        event_id, = committed.created_event_ids
        instrument = self.store.get_instrument(instrument_id)
        self.assertEqual((instrument.isin, instrument.wkn, instrument.review_status),
                         ("LU1681041973", "A2H57N", "auto_created"))
        event = self.store.load_event(event_id)
        self.assertEqual(len(event.positions), 1)

        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertIn(instrument_id, rollback.removable_instrument_ids)
        report = self.workflow.execute_rollback(
            ExecuteRollback(rollback.plan_id, rollback.revision, "dividend-auto-instrument-rollback"),
        )
        self.assertEqual(report.removed_instrument_ids, (instrument_id,))
        with self.assertRaises(ApplicationError) as missing:
            self.store.get_instrument(instrument_id)
        self.assertEqual(missing.exception.code, ErrorCode.NOT_FOUND)

    def test_rollback_removes_unreviewed_auto_created_instrument(self):
        from portman_v10.application.contracts import CommitImport, ExecuteRollback, RollbackSelection

        source = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: A2H57N
ISIN: LU1681041973
Stk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973
IBAN DE00000000000000000001
Valuta 02.05.2025
Zu Ihren Lasten EUR 49,92
Referenz: ROLLAUTO000001"""
        _, job, preview = self._ready_preview(source, "rollback-auto-instrument.pdf")
        item = preview.items[0]
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        preview = self.workflow.get_import_preview(job.import_id)
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "rollback-auto-instrument-commit"))
        instrument_id, = committed.created_instrument_ids
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertIn(instrument_id, plan.removable_instrument_ids)
        report = self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-auto-instrument"))
        self.assertIn(instrument_id, report.removed_instrument_ids)
        self.assertEqual(self.store.match_instrument_identifier("ISIN", "standard", "LU1681041973"), ())

    def test_failed_a2h57n_commit_rolls_back_new_instrument_with_event(self):
        from portman_v10.application.contracts import CommitImport

        source = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: A2H57N
ISIN: LU1681041973
Stk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973
IBAN DE00000000000000000001
Valuta 02.05.2025
Zu Ihren Lasten EUR 49,92
Referenz: A2HFAULT0001"""
        _, job, preview = self._ready_preview(source, "a2h57n-fault.pdf")
        item = preview.items[0]
        self.assertEqual(item.instrument_resolution, "will_create")
        connection = self.store.connect()
        try:
            baseline_instruments = connection.execute("SELECT count(*) FROM instruments").fetchone()[0]
        finally:
            connection.close()
        original = self.store._insert_import_event

        def fail_after_event_insert(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("synthetic failure after event insert")

        self.store._insert_import_event = fail_after_event_insert
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "a2h57n-fault"))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM instruments").fetchone()[0], baseline_instruments)
            self.assertEqual(connection.execute("SELECT count(*) FROM instrument_identifiers WHERE value='LU1681041973'").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM import_contributions WHERE target_type='instrument'").fetchone()[0], 0)
        finally:
            connection.close()

    def test_parallel_imports_for_same_new_isin_do_not_create_duplicate_instruments(self):
        from concurrent.futures import ThreadPoolExecutor
        from portman_v10.application.contracts import CommitImport

        base = """comdirect
Wertpapierkauf
Depotnummer: 123456
WKN: A2H57N
ISIN: LU1681041973
Stk. 0,25 AIS-AM.E.H.D.F.EOC, WKN / ISIN: A2H57N / LU1681041973
IBAN DE00000000000000000001
Valuta 02.05.2025
Zu Ihren Lasten EUR 49,92"""
        previews = []
        for index in range(2):
            source = f"{base}\nReferenz: PARALLEL{index:06d}"
            uploaded = self._upload(source, f"parallel-{index}.pdf")
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
            preview = self.workflow.get_import_preview(job.import_id)
            item = preview.items[0]
            self.assertEqual(item.instrument_resolution, "will_create")
            self.workflow.resolve_import_item(job.import_id, ConflictDecision(
                item.candidate_id, "accept", candidate_revision=item.revision
            ), preview.revision)
            previews.append((job, self.workflow.get_import_preview(job.import_id)))
        commands = tuple(CommitImport(job.import_id, preview.revision, f"parallel-commit-{index}")
                         for index, (job, preview) in enumerate(previews))
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = tuple(executor.submit(self.workflow.commit_import, command) for command in commands)
            outcomes = []
            for future in futures:
                try:
                    outcomes.append(future.result())
                except ApplicationError as error:
                    outcomes.append(error)
        self.assertEqual(sum(not isinstance(value, ApplicationError) for value in outcomes), 1)
        self.assertEqual(sum(isinstance(value, ApplicationError) and value.code == ErrorCode.STALE_REVISION for value in outcomes), 1)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute(
                "SELECT count(DISTINCT instrument_id) FROM instrument_identifiers WHERE identifier_type='ISIN' AND value='LU1681041973'"
            ).fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT count(*) FROM events WHERE kind='BUY'").fetchone()[0], 1)
        finally:
            connection.close()

    def test_real_pinned_comdirect_tax_information_has_no_booking_candidate(self):
        source = "comdirect\nSteuerliche Behandlung: Vorabpauschale\nVorabpauschale EUR 5,00\nSteuerbemessungsgrundlage EUR 4,00\nKapitalertragsteuer EUR 1,00\nFreistellungsauftrag EUR 2,00\nIBAN DE00000000000000000001\nDepotnummer: 123456"
        uploaded = self._upload(source, "vorabpauschale.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(preview.documents[0].handler_id, "vorabpauschale")
        self.assertEqual(preview.items[0].review_status, "information")
        self.assertFalse(preview.items[0].movements)
        self.assertTrue(any(item.category == "tax_detail" and item.kind == "taxable_amount" for item in preview.items[0].components))
        exemption_use = next(item for item in preview.items[0].components
                             if item.category == "tax_detail" and item.kind == "exemption_order_used")
        self.assertIsNone(exemption_use.amount)

    def test_confirmed_tax_information_import_persists_only_supported_exemption_use(self):
        subject = self.workflow.save_tax_subject(TaxSubjectInput(
            "comdirect:single-owner", "Testperson", (self.cash.account_id, self.depot.account_id), None,
        ))
        self.workflow.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        source = ("comdirect\nSteuerliche Behandlung: Vorabpauschale\nSteuerlicher Zufluss 20.05.2026\n"
                  "Vorabpauschale EUR 5,00\nSteuerbemessungsgrundlage EUR 4,00\nKapitalertragsteuer EUR 1,00\n"
                  "Verbrauch des Freistellungsauftrags EUR 2,00\nIBAN DE00000000000000000001\nDepotnummer: 123456")
        uploaded = self._upload(source, "tax-consumption.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        tax_component = next(value for value in preview.items[0].components
                             if value.category == "tax_detail" and value.kind == "exemption_order_used")
        self.assertEqual(tax_component.amount, ExactValue("2"))
        self.assertEqual(tax_component.tax_account_id, self.depot.account_id)
        self.assertEqual(tax_component.tax_year, 2026)
        self.assertEqual(tax_component.tax_as_of, date(2026, 5, 20))
        self.assertTrue(tax_component.source_evidence_ids)
        evidence_by_id = {item.evidence_id: item for item in preview.items[0].source_evidence}
        self.assertTrue(any(evidence_by_id[value].field == "exemption_order_consumed"
                            for value in tax_component.source_evidence_ids))
        self.assertTrue(any(evidence_by_id[value].field in {"tax_year", "accrual_date"}
                            for value in tax_component.source_evidence_ids))
        self.assertIsNone(self.workflow.get_tax_summary(subject.tax_subject_id, 2026).used)

        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "tax-info-commit"))
        self.assertEqual(report.event_ids, ())
        summary = self.workflow.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual(summary.used, ExactValue("2"))
        self.assertEqual(summary.available, ExactValue("998"))
        self.assertEqual(summary.source_as_of, date(2026, 5, 20))
        self.assertEqual(summary.consumptions[0].source_document_ids, (uploaded.document.document_id,))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM positions").fetchone()[0], 0)
        finally:
            connection.close()

        repeat = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        repeat_preview = self.workflow.get_import_preview(repeat.import_id)
        self.workflow.commit_import(CommitImport(repeat.import_id, repeat_preview.revision, "tax-info-repeat"))
        self.assertEqual(self.workflow.get_tax_summary(subject.tax_subject_id, 2026).used, ExactValue("2"))
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "tax-info-rollback"))
        self.assertEqual(self.workflow.get_tax_summary(subject.tax_subject_id, 2026).used, ExactValue("2"))
        repeat_rollback = self.workflow.preview_rollback(RollbackSelection((repeat.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(repeat_rollback.plan_id, repeat_rollback.revision, "tax-info-repeat-rollback"))
        self.assertEqual(self.workflow.get_tax_summary(subject.tax_subject_id, 2026).completeness, "unknown")

    def test_tax_consumption_does_not_use_booking_or_document_date_as_accrual_date(self):
        source = ("comdirect\nSteuerliche Behandlung: Vorabpauschale\nSteuerjahr 2026\n"
                  "Buchungstag 02.07.2026\nDokumentdatum 03.07.2026\n"
                  "Vorabpauschale EUR 5,00\nSteuerbemessungsgrundlage EUR 4,00\n"
                  "Kapitalertragsteuer EUR 1,00\nVerbrauch des Freistellungsauftrags EUR 2,00\n"
                  "IBAN DE00000000000000000001\nDepotnummer: 123456")
        uploaded = self._upload(source, "tax-no-accrual-date.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        tax_component = next(value for value in preview.items[0].components
                             if value.category == "tax_detail" and value.kind == "exemption_order_used")
        self.assertEqual(tax_component.tax_year, 2026)
        self.assertIsNone(tax_component.tax_as_of)

    def test_tax_consumption_on_shared_account_is_not_assigned_to_either_owner(self):
        first = self.workflow.save_tax_subject(TaxSubjectInput(
            "comdirect:owner-a", "Inhaber A", (self.cash.account_id, self.depot.account_id), None,
        ))
        second = self.workflow.save_tax_subject(TaxSubjectInput(
            "comdirect:owner-b", "Inhaber B", (self.depot.account_id,), None,
        ))
        self.assertEqual(self.workflow.get_tax_subject(first.tax_subject_id).account_ids,
                         tuple(sorted((self.cash.account_id, self.depot.account_id))))
        listed_subjects = {value.tax_subject_id: value for value in self.workflow.list_tax_subjects().items}
        self.assertEqual(listed_subjects[second.tax_subject_id].account_ids, (self.depot.account_id,))
        for subject in (first, second):
            self.workflow.save_exemption_order(ExemptionOrderInput(
                subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
            ))
        source = ("comdirect\nSteuerliche Behandlung: Vorabpauschale\nSteuerlicher Zufluss 20.05.2026\n"
                  "Vorabpauschale EUR 5,00\nSteuerbemessungsgrundlage EUR 4,00\nKapitalertragsteuer EUR 1,00\n"
                  "Freistellungsauftrag EUR 2,00\nIBAN DE00000000000000000001\nDepotnummer: 123456")
        uploaded = self._upload(source, "shared-depot-tax-consumption.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        component = next(value for value in preview.items[0].components
                         if value.category == "tax_detail" and value.kind == "exemption_order_used")
        self.assertEqual(component.tax_account_id, self.depot.account_id)

        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "shared-depot-tax-consumption"))
        self.assertTrue(all(self.workflow.get_tax_summary(subject.tax_subject_id, 2026).completeness == "unknown"
                            for subject in (first, second)))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM tax_consumption_sources WHERE import_id=?", (job.import_id,)).fetchone()[0], 0)
        finally:
            connection.close()

    def test_tax_statement_parser_quantity_without_cash_is_held_as_parser_gap(self):
        """Seit Parser 0.10.5 (4.22) liest ein eigener Handler die Steuermitteilung: keine Parserlücke, keine Stückbewegung."""
        source = """comdirect
Steuerliche Behandlung: Fiktiver Verkauf Investmentfonds w. Investmentsteuerref.
Stk. -21,826 ISH.S.EUROP.MID 200 U.ETF, WKN / ISIN: 593399 / DE0005933998
Zu Ihren Gunsten vor Steuern:
Kapitalertragsteuer EUR 0,00
Solidaritätszuschlag EUR 0,00
Kirchensteuer EUR 0,00
abgeführte Steuern EUR 0,00
Zu Ihren Gunsten nach Steuern:
Freistellungsauftrag EUR 0,00"""
        uploaded = self._upload(source, "synthetic-fiktiver-verkauf-steuer.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertEqual(preview.documents[0].handler_id, "verkauf_investmentfonds_steuer")
        self.assertEqual((item.kind, item.review_status, item.movements), ("information", "information", ()))
        self.assertNotIn("unbooked_security_movements", dict(item.references))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "synthetic-fiktiver-verkauf-steuer"))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM positions").fetchone()[0], 0)
        finally:
            connection.close()

    def test_real_pinned_comdirect_tax_notice_handlers_keep_bases_out_of_cash_movements(self):
        samples = (
            ("investment_ausschuettung", "comdirect\nSteuerliche Behandlung: Investment-Ausschüttung\nBruttoertrag EUR 5,00\nKapitalertragsteuer EUR 1,00\nSteuerbemessungsgrundlage EUR 4,00\nVerbrauch des Freistellungsauftrags EUR 2,00\nIBAN DE00000000000000000001\nDepotnummer: 123456", {"assessment_basis": "4", "exemption_order_used": "2"}),
            ("dividende_steuer_inland", "comdirect\nSteuerliche Behandlung: Dividende\nBruttoertrag EUR 5,00\nKapitalertragsteuer EUR 1,00\nKirchensteuer EUR 0,10\nSteuerbemessungsgrundlage EUR 4,00\nIBAN DE00000000000000000001\nDepotnummer: 123456", {"taxable_amount": "4", "actually_withheld_tax": "1.1"}),
        )
        for handler, source, expected_details in samples:
            with self.subTest(handler=handler):
                uploaded = self._upload(source, f"{handler}.pdf")
                job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
                preview = self.workflow.get_import_preview(job.import_id)
                self.assertEqual(preview.documents[0].handler_id, handler)
                self.assertEqual(len(preview.items), 1)
                item = preview.items[0]
                self.assertEqual(item.review_status, "information")
                self.assertFalse(item.movements)
                self.assertFalse(item.missing_fields)
                self.assertFalse(item.warnings)
                details = {component.kind: component.amount.text for component in item.components if component.amount}
                for key, value in expected_details.items():
                    self.assertEqual(details[key], value)
                if "exemption_order_used" in expected_details:
                    # Parser 0.10.8: Freistellung genutzt, Rest nicht gedruckt → steuerpflichtig unbekannt (nicht die Grundlage).
                    self.assertNotIn("taxable_amount", details)
                self.assertTrue(item.source_evidence)

    def test_parsed_tax_notice_keeps_instrument_and_finds_matching_dividend(self):
        """Steuermitteilung aus dem Parser behält ihr Instrument und findet die gebuchte Ertragsbuchung."""
        self.workflow.save_depot_cash_account_link(DepotCashAccountLinkInput(
            self.depot.account_id, self.cash.account_id, "income_credit", "2026-01-01", "2026-12-31", False,
        ), None)
        income_source = ("comdirect\nAbrechnung Dividendengutschrift\nZu Ihren Gunsten EUR 8,00\n"
                         "Kapitalertragsteuer EUR 1,00\n"
                         "Stk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\n"
                         "IBAN DE00000000000000000001\nValuta 01.07.2026\nReferenz: DIV-TAX-002")
        _income_upload, target_job, income_preview = self._ready_preview(income_source, "parsed-tax-target-dividend.pdf")
        target_event_id = self.workflow.commit_import(
            CommitImport(target_job.import_id, income_preview.revision, "parsed-tax-target-commit")).created_event_ids[0]
        source = """comdirect
Steuerliche Behandlung: Investment-Ausschüttung
Wertpapier-Bezeichnung                 WKN/ISIN
Fonds                                  ABC123
Inhaber-Anteile                        DE0008474511
STK 1,000
Steuerlicher Zufluss 01.07.2026
Bruttoertrag EUR 8,00
Kapitalertragsteuer EUR 1,00
Steuerbemessungsgrundlage EUR 4,00
IBAN DE00000000000000000001
Depotnummer: 123456"""
        uploaded = self._upload(source, "parsed-tax-notice.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        item = self.workflow.get_import_preview(job.import_id).items[0]
        self.assertEqual(item.review_status, "information")
        self.assertEqual(item.instrument_ids, (self.instrument.instrument_id,))
        details = [component for component in item.components if component.category == "tax_detail"]
        self.assertTrue(details)
        self.assertEqual({component.tax_as_of for component in details}, {date(2026, 7, 1)})
        self.assertEqual(self.store.tax_information_targets(item), (target_event_id,))
        self.assertEqual({value.related_event_id for value in item.conflicts}, {target_event_id})

    def test_fund_sale_tax_notice_is_information_without_booking_or_open_document(self):
        """Parser 4.22: Steuermitteilung zum fiktiven Fondsverkauf bucht nichts und wartet nicht auf eine Zuordnung."""
        source = """comdirect
Steuerliche Behandlung: Fiktiver Verkauf Investmentfonds w. Investmentsteuerref.
Stk. -16,471 Indexfonds , WKN / ISIN: 847451 / DE0008474511
Depotnummer: 123456
Zu Ihren Gunsten vor Steuern:
EUR 0,00
Gestundete Steuerbemessungsgrundlage (1)
EUR 123,45
Kapitalertragsteuer
EUR 0,00
Solidaritätszuschlag
EUR 0,00
Kirchensteuer
EUR 0,00"""
        uploaded = self._upload(source, "fiktiver-verkauf.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(preview.documents[0].handler_id, "verkauf_investmentfonds_steuer")
        item, = preview.items
        self.assertEqual((item.review_status, item.movements), ("information", ()))
        state = self.workflow.get_import_review_state(job.import_id)
        self.assertTrue(state.commit_ready)
        self.assertEqual((state.items[0].group, state.items[0].automatic_action, state.items[0].allowed_actions), ("info", None, ("ignore",)))
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fiktiver-verkauf"))
        self.assertEqual((committed.created_event_ids, committed.parked_assignment_ids), ((), ()))
        self.assertEqual(self.workflow.list_document_assignments().items, ())
        self.assertEqual(self.workflow.search_transactions(Search()).items, ())

    def test_investment_distribution_tax_notice_preserves_identity_without_position(self):
        """Wertpapieridentität bleibt auch bei einer bewegungsneutralen Steuermitteilung sichtbar."""
        source = """comdirect
Steuerliche Behandlung: Investment-Ausschüttung
Wertpapier-Bezeichnung                 WKN/ISIN
iShares MSCI World                     A0H074
Inhaber-Anteile                        DE000A0H0744
STK 16,471
Bruttoertrag EUR 5,00
Kapitalertragsteuer EUR 1,00
Steuerbemessungsgrundlage EUR 4,00
IBAN DE00000000000000000001
Depotnummer: 123456"""
        uploaded = self._upload(source, "investment-distribution-tax-notice.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertEqual(preview.documents[0].handler_id, "investment_ausschuettung")
        self.assertEqual(item.review_status, "information")
        self.assertEqual(item.movements, ())
        self.assertFalse(item.missing_fields)
        self.assertFalse(item.warnings)
        references = dict(item.references)
        self.assertEqual(references["security_isin"], "DE000A0H0744")
        self.assertEqual(references["security_wkn"], "A0H074")

    def test_real_pinned_comdirect_mifid_information_is_non_bookable(self):
        source = "comdirect\nKosteninformation zum Wertpapiergeschäft\nProduktkosten 1,00 EUR\nDienstleistungskosten 0,50 EUR"
        uploaded = self._upload(source, "mifid-costs.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(preview.items[0].review_status, "information")
        self.assertFalse(preview.items[0].movements)
        self.assertTrue(all(not item.counts_as_movement for item in preview.items[0].components))

    def test_real_pinned_comdirect_finanzreport_snapshot_stays_information(self):
        source = "comdirect\nFinanzreport Nr. 123 per 01.07.2026\nGirokonto DE00000000000000000001\nAlter Saldo 01.06.2026 100,00\nNeuer Saldo 01.07.2026 110,00"
        uploaded = self._upload(source, "finanzreport.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(preview.documents[0].handler_id, "finanzreport")
        self.assertEqual(preview.items[0].review_status, "information")
        self.assertFalse(preview.items[0].movements)

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_real_comdirect_finanzreport_with_depot_position_creates_reviewable_snapshot(self, _link):
        source = """comdirect
Finanzreport Nr. 8 per 31.01.2026
Depotnummer: 12345
Depot
DE0008474511 2,000 50,00 EUR 100,00 EUR 31.01.2026
Depotgesamtwert 100,00 EUR"""
        uploaded = self._upload(source, "finanzreport-depotposition.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,), account_hint=self.depot.account_id)).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)

        self.assertEqual(preview.documents[0].status, "needs_review")
        self.assertNotEqual(preview.documents[0].error_code, ErrorCode.PARSER_ERROR)
        snapshot_item = next(item for item in preview.items if item.report_snapshot is not None)
        self.assertEqual(snapshot_item.report_snapshot.as_of, date(2026, 1, 31))
        self.assertEqual(snapshot_item.report_snapshot.depot_account_id, self.depot.account_id)
        self.assertEqual(snapshot_item.report_snapshot.positions[0].quantity, ExactValue("2"))
        # Vollständige Snapshotdaten können nach Parserhinweisen review-pflichtig sein;
        # die explizite Annahme muss trotzdem denselben zulässigen Commitpfad haben.
        from portman_v10.infrastructure.preview_codec import encode_preview
        snapshot_item = replace(snapshot_item, review_status="needs_review")
        amended = replace(preview, items=tuple(snapshot_item if item.candidate_id == snapshot_item.candidate_id else item
                                               for item in preview.items))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(amended))
        preview = self.workflow.get_import_preview(job.import_id)
        snapshot_item = next(item for item in preview.items if item.report_snapshot is not None)
        self.assertEqual(snapshot_item.review_status, "needs_review")
        review = self.workflow.get_import_review_state(job.import_id)
        snapshot_state = next(value for value in review.items if value.candidate_id == snapshot_item.candidate_id)
        # Nutzerentscheidung 12. November 2026: belegter Bestand ohne Warnung wird automatisch angenommen.
        self.assertTrue(review.commit_ready)
        self.assertEqual(snapshot_state.automatic_action, "accept")
        self.assertIn("accept", snapshot_state.allowed_actions)
        accepted = self.workflow.resolve_import_item(
            job.import_id,
            ConflictDecision(snapshot_item.candidate_id, "accept", candidate_revision=snapshot_item.revision),
            preview.revision,
        )
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        committed = self.workflow.commit_import(
            CommitImport(job.import_id, accepted.revision, "reviewable-snapshot-commit"))
        self.assertTrue(committed.report_snapshot_ids)

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_incomplete_depot_snapshot_review_does_not_offer_accept_or_commit(self, _link):
        source = """comdirect
Finanzreport Nr. 9 per 31.01.2026
Depotnummer: 654321
Depot
DE0008474511 2,000 50,00 EUR 100,00 EUR 31.01.2026
Depotgesamtwert 100,00 EUR"""
        uploaded = self._upload(source, "finanzreport-unassigned-depot.pdf")
        job = self.workflow.wait(self.workflow.start_import(
            ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        snapshot = next(item for item in preview.items if item.report_snapshot is not None)
        self.assertIsNone(snapshot.report_snapshot.depot_account_id)
        self.assertFalse(snapshot.report_snapshot.complete)

        review = self.workflow.get_import_review_state(job.import_id)
        state = next(value for value in review.items if value.candidate_id == snapshot.candidate_id)
        self.assertNotIn("accept", state.allowed_actions)
        self.assertFalse(review.commit_ready)
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "unassigned-snapshot"))

    def test_comdirect_credit_card_section_resolves_by_evidenced_last_four(self):
        card = self.store.save_account(AccountInput(
            "Comdirect Visa Test", "cash", "credit_card", "comdirect", "EUR",
            identifiers=(AccountIdentifier("card_number", "comdirect", "VISA-TEST-4111"),),
        ), None)
        connection = self.store.connect()
        try:
            card_identifier = tuple(connection.execute(
                "SELECT a.kind,a.subtype,ai.identifier_type,ai.context,ai.value FROM accounts a "
                "JOIN account_identifiers ai ON ai.account_id=a.account_id WHERE a.account_id=?", (card.account_id,),
            ).fetchone())
        finally:
            connection.close()
        self.assertEqual(self.store.match_credit_card_accounts_by_last_four("comdirect", "4111"),
                         (card.account_id,), card_identifier)
        source = """comdirect
Finanzreport Nr. 11 per 01.07.2026
Visa-Karte **** 4111
Buchungstag
01.07.2026 01.07.2026 Einkauf Beispiel -12,34"""
        uploaded = self._upload(source, "credit-card-section.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(len(preview.items), 1)
        item = preview.items[0]
        movement, = item.movements
        self.assertEqual((movement.account_id, movement.currency, movement.amount.text),
                         (card.account_id, "EUR", "-12.34"), (movement, preview.documents[0].account_sections))
        self.assertEqual(movement.account_reference, "Karte ···· 4111")
        section, = preview.documents[0].account_sections
        self.assertEqual((section.account_id, section.card_last_four), (card.account_id, "4111"))
        self.assertNotIn("VISA-TEST-4111", repr(preview))

        committed = self.workflow.commit_import(
            CommitImport(job.import_id, preview.revision, "credit-card-section-import"),
        )
        event_id, = committed.created_event_ids
        position, = self.store.load_event(event_id).positions
        self.assertEqual((position.account_id, position.currency, position.amount.text),
                         (card.account_id, "EUR", "-12.34"))

    def test_credit_card_fx_direction_warning_can_be_explicitly_accepted_and_books_eur_amount(self):
        card = self.store.save_account(AccountInput(
            "Comdirect Visa FX Test", "cash", "credit_card", "comdirect", "EUR",
            identifiers=(AccountIdentifier("card_number", "comdirect", "VISA-TEST-3756"),),
        ), None)
        source = """comdirect
Ihre Kontonummer: 7755913
Bankleitzahl: 200 411 33
Finanzreport Nr. 9 per 04.10.2016
Visa-Karte **** 3756
Buchungstag
Valuta
Alter Saldo 01.09.2016 0,00
02.09.2016
02.09.2016
Barauszahlung
Betrag: -203,00 USD Kurs: 1,1335
-182,31
Neuer Saldo 30.09.2016 -182,31
"""
        uploaded = self._upload(source, "credit-card-fx-direction-unknown.pdf")
        job = self.workflow.wait(self.workflow.start_import(
            ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item, = preview.items
        movement, = item.movements
        self.assertEqual((movement.account_id, movement.currency, movement.amount.text),
                         (card.account_id, "EUR", "-182.31"))
        self.assertIn("COMDIRECT_CARD_FX_DIRECTION_UNKNOWN", {warning.code for warning in item.warnings})
        self.assertEqual(item.review_status, "needs_review")

        state = self.workflow.get_import_review_state(job.import_id)
        candidate_state, = state.items
        self.assertIn("accept_unmatched", candidate_state.allowed_actions)
        accepted = self.workflow.resolve_import_item(
            job.import_id,
            ConflictDecision(item.candidate_id, "accept_unmatched", candidate_revision=item.revision),
            preview.revision,
        )
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        committed = self.workflow.commit_import(
            CommitImport(job.import_id, accepted.revision, "credit-card-fx-unknown-direction"))
        event_id, = committed.created_event_ids
        position, = self.store.load_event(event_id).positions
        self.assertEqual((position.account_id, position.currency, position.amount.text),
                         (card.account_id, "EUR", "-182.31"))
        self.assertTrue(any("Fremdwährungsbetrag erkannt" in notice
                            for notice in self.store.get_transaction(event_id).summary.notices))

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_depot_snapshot_creates_unknown_wkn_and_allows_report_cash_booking(self, _link):
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = """comdirect
Finanzreport Nr. 10 per 31.01.2026
Girokonto DE00000000000000000001
Alter Saldo 30.01.2026 100,00
31.01.2026 31.01.2026 Gutschrift +10,00
Neuer Saldo 31.01.2026 110,00
Depotnummer: 12345
Depot
DE0008474511 2,000 50,00 EUR 100,00 EUR 31.01.2026
Depotgesamtwert 100,00 EUR"""
        uploaded = self._upload(source, "cash-and-unmapped-snapshot.pdf")
        job = self.workflow.wait(self.workflow.start_import(
            ImportStart((uploaded.document.document_id,), account_hint=self.depot.account_id),
        ).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        snapshot_item, = (item for item in preview.items if item.report_snapshot is not None)
        position, = snapshot_item.report_snapshot.positions
        unknown_position = replace(
            position, instrument_id=None, security_id="0E5417", security_identifier_type="WKN",
            security_name="Commerzbank Beispielinstrument",
        )
        snapshot = replace(snapshot_item.report_snapshot, positions=(unknown_position,))
        snapshot_item = replace(snapshot_item, report_snapshot=snapshot, review_status="needs_review")
        amended = replace(preview, items=tuple(snapshot_item if item.candidate_id == snapshot_item.candidate_id else item
                                               for item in preview.items))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(amended))
        preview = self.workflow.get_import_preview(job.import_id)
        snapshot_item = next(item for item in preview.items if item.report_snapshot is not None)
        cash_items = tuple(item for item in preview.items if item.movements)
        self.assertEqual(len(cash_items), 1)
        self.assertTrue(snapshot_item.report_snapshot.complete)
        state = self.workflow.get_import_review_state(job.import_id)
        snapshot_state = next(value for value in state.items if value.candidate_id == snapshot_item.candidate_id)
        self.assertIn("accept", snapshot_state.allowed_actions,
                      (snapshot_state, snapshot_item.plugin_id, snapshot_item.handler_id, snapshot_item.kind,
                       snapshot_item.review_status, snapshot_item.report_snapshot,
                       self.store._is_released_booking_candidate(snapshot_item)))

        accepted = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(snapshot_item.candidate_id, "accept", candidate_revision=snapshot_item.revision),
            preview.revision,
        )
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        committed = self.workflow.commit_import(
            CommitImport(job.import_id, accepted.revision, "cash-with-unmapped-snapshot"),
        )
        self.assertEqual(len(committed.created_instrument_ids), 1)
        instrument_id, = committed.created_instrument_ids
        instrument = self.store.get_instrument(instrument_id)
        self.assertEqual((instrument.name, instrument.wkn, instrument.review_status),
                         ("Commerzbank Beispielinstrument", "0E5417", "auto_created"))
        self.assertEqual(len(committed.created_event_ids), 1)
        self.assertTrue(committed.report_snapshot_ids)
        holdings = self.workflow.get_depot_holdings(date(2026, 1, 31), (self.depot.account_id,))
        self.assertEqual([(item.instrument_id, item.report_quantity.to_storage_text()) for item in holdings.items],
                         [(instrument_id, "2/1")])

        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertIn(instrument_id, rollback.removable_instrument_ids)
        rolled_back = self.workflow.execute_rollback(
            ExecuteRollback(rollback.plan_id, rollback.revision, "cash-with-unmapped-snapshot-rollback"),
        )
        self.assertEqual(rolled_back.removed_instrument_ids, (instrument_id,))
        self.assertEqual(rolled_back.removed_event_ids, committed.created_event_ids)
        self.assertFalse(self.workflow.get_depot_holdings(date(2026, 1, 31), (self.depot.account_id,)).items)

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_confirmed_depot_reports_become_holdings_and_reconcile_against_movements(self, _link):
        def import_report(report_number, report_date, quantity, filename, request_id):
            source = (f"comdirect\nFinanzreport Nr. {report_number} per {report_date}\nDepotnummer: 123456\nDepot\n"
                      f"DE0008474511 {quantity},000 50,00 EUR 100,00 EUR {report_date}\nDepotgesamtwert 100,00 EUR")
            uploaded = self._upload(source, filename)
            job = self.workflow.wait(self.workflow.start_import(
                ImportStart((uploaded.document.document_id,), account_hint=self.depot.account_id)).job_id, 10)
            self.assertEqual(job.state, "needs_review")
            preview = self.workflow.get_import_preview(job.import_id)
            snapshot = next(item for item in preview.items if item.report_snapshot is not None)
            self.assertFalse(snapshot.missing_fields)
            review = self.workflow.get_import_review_state(job.import_id)
            snapshot_review = next(state for state in review.items if state.candidate_id == snapshot.candidate_id)
            self.assertIn("accept", snapshot_review.allowed_actions)
            # Nutzerentscheidung 12. November 2026: belegter Bestand ohne Warnung wird automatisch angenommen.
            self.assertEqual(snapshot_review.automatic_action, "accept")
            self.assertTrue(review.commit_ready)
            accepted = self.workflow.resolve_import_item(
                job.import_id,
                ConflictDecision(snapshot.candidate_id, "accept", candidate_revision=snapshot.revision),
                preview.revision,
            )
            self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
            return self.workflow.commit_import(CommitImport(job.import_id, accepted.revision, request_id))

        first_report = import_report("201", "31.01.2026", "2", "depot-report-jan.pdf", "depot-report-jan")
        self.assertTrue(first_report.report_snapshot_ids)
        reported = self.workflow.get_depot_holdings(date(2026, 1, 31), (self.depot.account_id,))
        self.assertEqual(len(reported.items), 1)
        self.assertEqual((reported.items[0].report_quantity.to_storage_text(), reported.items[0].current_quantity.to_storage_text(), reported.items[0].status),
                         ("2/1", "2/1", "reported"))
        self.assertEqual(reported.items[0].market_value, ExactValue("100"))
        self.assertEqual(reported.items[0].market_value_currency, "EUR")
        self.assertIsNone(reported.items[0].purchase_value)
        indexed = self.workflow.get_overview(date(2026, 1, 31), (self.depot.account_id,))
        self.assertEqual(indexed.lines[0].value.text, "2")
        connection = self.store.connect()
        try:
            source_import, = connection.execute("SELECT import_id FROM depot_report_snapshot_sources WHERE report_id=?", (first_report.report_snapshot_ids[0],)).fetchone()
            self.assertEqual(source_import, first_report.import_id)
        finally:
            connection.close()

        self.store.save_event(PersistedEventInput(
            EventInput("depot-report-after", "BUY", date(2026, 2, 10)),
            (PositionInput("depot-report-after-position", self.depot.account_id, date(2026, 2, 10),
                           instrument_id=self.instrument.instrument_id, quantity=ExactValue("1")),),
        ))
        projected = self.workflow.get_depot_holdings(date(2026, 2, 10), (self.depot.account_id,)).items[0]
        self.assertEqual((projected.current_quantity.to_storage_text(), projected.status), ("3/1", "calculated"))

        import_report("202", "28.02.2026", "4", "depot-report-feb.pdf", "depot-report-feb")
        reconciled = self.workflow.get_depot_holdings(date(2026, 2, 28), (self.depot.account_id,))
        latest = reconciled.items[0]
        self.assertEqual((latest.report_quantity.to_storage_text(), latest.expected_from_previous_report.to_storage_text(), latest.report_difference.to_storage_text()),
                         ("4/1", "3/1", "1/1"))
        self.assertEqual(len(reconciled.report_history), 2)
        integrity = self.store.check_integrity()
        self.assertTrue(integrity.is_clean, integrity.findings)
        rollback_plan = self.workflow.preview_rollback(RollbackSelection((first_report.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback_plan.plan_id, rollback_plan.revision, "depot-report-rollback"))
        after_rollback = self.workflow.get_depot_holdings(date(2026, 2, 28), (self.depot.account_id,))
        self.assertEqual(len(after_rollback.report_history), 1)
        self.assertEqual(after_rollback.items[0].report_quantity.to_storage_text(), "4/1")
        integrity = self.store.check_integrity()
        self.assertTrue(integrity.is_clean, integrity.findings)

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_finanzreport_financial_values_keep_parser_currencies_and_evidence(self, _link):
        instrument = self.store.save_instrument(InstrumentInput("Muster ETF Welt", "fund", wkn="A1JX52"), None)
        source = """comdirect
Finanzreport Nr. 7 per 31.01.2026
Depotnummer: 123456
Depot
A1JX52 / Girosammelverwahrung
Muster ETF Welt
2,000 10,00 EUR 20,00
+0,00
15,00 +5,00
Depotgesamtwert 20,00 EUR"""
        uploaded = self._upload(source, "depot-financial-fields.pdf")
        job = self.workflow.wait(self.workflow.start_import(
            ImportStart((uploaded.document.document_id,), account_hint=self.depot.account_id)).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        snapshot = next(item for item in preview.items if item.report_snapshot is not None)
        self.assertFalse(snapshot.missing_fields)
        position = snapshot.report_snapshot.positions[0]
        self.assertEqual(position.instrument_id, instrument.instrument_id)
        self.assertEqual((position.market_value, position.market_value_currency), (ExactValue("20"), "EUR"))
        self.assertEqual((position.purchase_value, position.purchase_value_currency), (ExactValue("15"), "EUR"))
        # Der Parser weist die Positionswährung für die optionalen Kennzahlen
        # mit Feldbelegen aus; V10 reicht diese Werte unverändert weiter.
        self.assertEqual((position.gain_loss, position.gain_loss_currency), (ExactValue("5"), "EUR"))
        self.assertEqual((position.accrued_interest, position.accrued_interest_currency), (ExactValue("0"), "EUR"))
        evidence_fields = {item.field_name: item.evidence for item in position.financial_evidence}
        self.assertEqual(set(evidence_fields), {"market_value", "purchase_value", "gain_loss", "accrued_interest",
                                                "price", "price_date", "custody_type"})
        self.assertTrue(all(evidence_fields[field] for field in evidence_fields))

        accepted = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(snapshot.candidate_id, "accept", candidate_revision=snapshot.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, accepted.revision, "financial-fields-roundtrip"))
        depot = self.workflow.get_depot_holdings(date(2026, 1, 31), (self.depot.account_id,))
        holding = depot.items[0]
        self.assertEqual(holding.report_as_of, date(2026, 1, 31))
        self.assertEqual((holding.market_value, holding.market_value_currency), (ExactValue("20"), "EUR"))
        self.assertEqual((holding.purchase_value, holding.purchase_value_currency), (ExactValue("15"), "EUR"))
        self.assertEqual((holding.gain_loss, holding.gain_loss_currency), (ExactValue("5"), "EUR"))
        self.assertEqual((holding.accrued_interest, holding.accrued_interest_currency), (ExactValue("0"), "EUR"))
        totals = {(item.metric, item.currency): item for item in depot.totals}
        self.assertEqual((totals[("market_value", "EUR")].amount,
                          totals[("market_value", "EUR")].completeness), (ExactValue("20"), "complete"))
        self.assertEqual((totals[("purchase_value", "EUR")].amount,
                          totals[("purchase_value", "EUR")].completeness), (ExactValue("15"), "complete"))
        self.assertEqual((totals[("gain_loss", "EUR")].amount, totals[("gain_loss", "EUR")].completeness),
                         (ExactValue("5"), "complete"))
        self.assertEqual((totals[("accrued_interest", "EUR")].amount,
                          totals[("accrued_interest", "EUR")].completeness), (ExactValue("0"), "complete"))
        stored_evidence_fields = {item.field_name: item.evidence for item in holding.financial_evidence}
        self.assertEqual(set(stored_evidence_fields), set(evidence_fields))
        self.assertTrue(all(stored_evidence_fields[field] for field in stored_evidence_fields))
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "rollback-financial-fields"))
        rolled_back = self.workflow.get_depot_holdings(date(2026, 1, 31), (self.depot.account_id,))
        self.assertFalse(rolled_back.items)
        self.assertFalse(rolled_back.report_history)

    def test_conflicting_depot_reports_for_same_date_are_not_arbitrarily_selected(self):
        def import_report(report_number, quantity, filename):
            source = (f"comdirect\nFinanzreport Nr. {report_number} per 31.01.2026\nDepotnummer: 123456\nDepot\n"
                      f"DE0008474511 {quantity},000 50,00 EUR 100,00 EUR 31.01.2026\nDepotgesamtwert 100,00 EUR")
            uploaded = self._upload(source, filename)
            job = self.workflow.wait(self.workflow.start_import(
                ImportStart((uploaded.document.document_id,), account_hint=self.depot.account_id)).job_id, 10)
            preview = self.workflow.get_import_preview(job.import_id)
            snapshot = next(item for item in preview.items if item.report_snapshot is not None)
            review = self.workflow.get_import_review_state(job.import_id)
            state = next(value for value in review.items if value.candidate_id == snapshot.candidate_id)
            self.assertIn("accept", state.allowed_actions)
            # Erster Bestand zum Stichtag: automatisch; ein zweiter, abweichender Bestand zu Depot und Stichtag:
            # keine Automatik, ausdrückliche Annahme nötig.
            if report_number == "301":
                self.assertEqual(state.automatic_action, "accept")
                self.assertTrue(review.commit_ready)
            else:
                self.assertIsNone(state.automatic_action)
                self.assertFalse(review.commit_ready)
            accepted = self.workflow.resolve_import_item(
                job.import_id,
                ConflictDecision(snapshot.candidate_id, "accept", candidate_revision=snapshot.revision),
                preview.revision,
            )
            self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
            committed = self.workflow.commit_import(CommitImport(job.import_id, accepted.revision, f"same-day-report-{report_number}"))
            self.assertTrue(committed.report_snapshot_ids)

        import_report("301", "2", "depot-report-conflict-a.pdf")
        self.assertEqual(self.workflow.get_overview(date(2026, 1, 31), (self.depot.account_id,)).lines[0].value.text, "2")
        import_report("302", "3", "depot-report-conflict-b.pdf")

        holding = self.workflow.get_depot_holdings(date(2026, 1, 31), (self.depot.account_id,)).items[0]
        self.assertEqual((holding.report_quantity, holding.current_quantity, holding.status), (None, None, "conflict"))
        indexed = self.workflow.get_overview(date(2026, 1, 31), (self.depot.account_id,))
        self.assertIsNone(indexed.lines[0].value)
        self.assertEqual(indexed.lines[0].completeness, "unknown")

    def test_multiple_lines_for_same_instrument_are_summed_within_one_report(self):
        source = ("comdirect\nFinanzreport Nr. 401 per 31.01.2026\nDepotnummer: 123456\nDepot\n"
                  "DE0008474511 2,000 50,00 EUR 100,00 EUR 31.01.2026\nDepotgesamtwert 100,00 EUR")
        uploaded = self._upload(source, "depot-report-split-position.pdf")
        job = self.workflow.wait(self.workflow.start_import(
            ImportStart((uploaded.document.document_id,), account_hint=self.depot.account_id)).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        snapshot = next(item for item in preview.items if item.report_snapshot is not None)
        accepted = self.workflow.resolve_import_item(
            job.import_id,
            ConflictDecision(snapshot.candidate_id, "accept", candidate_revision=snapshot.revision),
            preview.revision,
        )
        report = self.workflow.commit_import(CommitImport(job.import_id, accepted.revision, "split-position-report"))

        with self.store.transaction() as connection:
            report_id = report.report_snapshot_ids[0]
            row = connection.execute(
                "SELECT * FROM depot_report_positions WHERE report_id=?", (report_id,)).fetchone()
            connection.execute("UPDATE depot_report_positions SET quantity_decimal='1' WHERE report_id=? AND source_position_id=?",
                               (report_id, row["source_position_id"]))
            connection.execute(
                "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,security_id,security_name,quantity_decimal,evidence_ids_json) "
                "VALUES(?,?,?,?,?,?,?)",
                (report_id, row["instrument_id"], f"{row['source_position_id']}:second-line", row["security_id"],
                 row["security_name"], "1", row["evidence_ids_json"]),
            )
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            self.store._refresh_balance_index_assets(
                connection,
                {(self.depot.account_id, f"INSTRUMENT:{self.instrument.instrument_id}", None, self.instrument.instrument_id)},
                revision,
            )

        holding = self.workflow.get_depot_holdings(date(2026, 1, 31), (self.depot.account_id,)).items[0]
        self.assertEqual((holding.report_quantity.to_storage_text(), holding.current_quantity.to_storage_text(), holding.status),
                         ("2/1", "2/1", "reported"))

    def test_finanzreport_balances_match_index_and_survive_import_commit(self):
        self.store.record_opening(OpeningBalanceInput(
            "balance-check-opening", self.cash.account_id, date(2026, 6, 1), currency="EUR", amount=ExactValue("100"),
        ))
        source = ("comdirect\nFinanzreport Nr. 126 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "Alter Saldo 01.06.2026 100,00\n01.07.2026 01.07.2026 Gutschrift +10,00\n"
                  "Neuer Saldo 01.07.2026 110,00")
        uploaded = self._upload(source, "finanzreport-balance-match.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        booking = next(item for item in preview.items if item.movements)
        self.assertEqual([check.status for check in booking.balance_checks], ["matched", "mismatch"])
        self.assertEqual([check.indexed_amount.text for check in booking.balance_checks], ["100", "100"])
        self.assertTrue(all(check.source_evidence for check in booking.balance_checks))

        updated = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(booking.candidate_id, "accept_unmatched", candidate_revision=booking.revision),
            preview.revision,
        )
        self.workflow.commit_import(CommitImport(job.import_id, updated.revision, "balance-check-commit"))
        persisted = self.workflow.get_import_preview(job.import_id)
        restored = next(item for item in persisted.items if item.candidate_id == booking.candidate_id)
        self.assertEqual([check.status for check in restored.balance_checks], ["matched", "mismatch"])
        self.assertEqual(self.store.get_overview(date(2026, 7, 1), (self.cash.account_id,)).lines[0].value.text, "110")

    def test_balance_checks_changed_by_parallel_commit_are_recomputed_before_preview_is_saved(self):
        """Nutzerbefund 13.11.: Während des Einlesens übernimmt ein anderer Import; die Vorschau darf nicht mit veralteten
        Saldenprüfungen als aktuell gelten (Übernahme scheiterte dauerhaft)."""
        from unittest.mock import patch

        self.store.record_opening(OpeningBalanceInput(
            "parallel-opening", self.cash.account_id, date(2026, 6, 1), currency="EUR", amount=ExactValue("100")))
        source = ("comdirect\nFinanzreport Nr. 127 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "Alter Saldo 01.06.2026 100,00\n01.07.2026 01.07.2026 Gutschrift +10,00\nNeuer Saldo 01.07.2026 110,00")
        uploaded = self._upload(source, "parallel-balance.pdf")
        original = self.workflow.parser.parse_path
        calls = []

        def parse_then_parallel_write(*args, **kwargs):
            parsed = original(*args, **kwargs)
            if not calls:
                calls.append(1)
                # anderer Schreibvorgang während des Einlesens (z. B. Übernahme eines zweiten Imports)
                self.store.record_opening(OpeningBalanceInput(
                    "parallel-other", self.depot.account_id, date(2026, 6, 1), instrument_id=self.instrument.instrument_id,
                    quantity=ExactValue("1")))
            return parsed

        with patch.object(self.workflow.parser, "parse_path", side_effect=parse_then_parallel_write):
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        self.assertEqual(len(calls), 1)
        preview = self.workflow.get_import_preview(job.import_id)
        current = self.workflow.list_imports().data_revision
        checks = [check for item in preview.items for check in item.balance_checks]
        self.assertTrue(checks)
        self.assertEqual({check.data_revision for check in checks}, {current}, "Beleg wurde mit aktuellem Stand neu eingelesen")
        self.assertEqual(preview.data_revision, current)
        booking = next(item for item in preview.items if item.movements)
        updated = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(booking.candidate_id, "accept_unmatched", candidate_revision=booking.revision), preview.revision)
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        self.workflow.commit_import(CommitImport(job.import_id, updated.revision, "parallel-balance-commit"))

    def test_preview_with_older_balance_checks_is_reported_stale_before_commit(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = ("comdirect\nFinanzreport Nr. 128 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "Alter Saldo 01.06.2026 100,00\n01.07.2026 01.07.2026 Gutschrift +10,00\nNeuer Saldo 01.07.2026 110,00")
        uploaded = self._upload(source, "older-balance.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        aged = replace(preview, items=tuple(replace(item, balance_checks=tuple(
            replace(check, data_revision=(check.data_revision or 1) - 1) for check in item.balance_checks)) for item in preview.items))
        self.assertTrue(any(item.balance_checks for item in aged.items))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(aged))
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertEqual(review.commit_blocker_code, "STALE_REVISION", "sofort als veraltet melden, nicht erst beim Übernehmen")

    def test_finanzreport_balance_checks_are_attached_to_matching_parser_account(self):
        first = PreviewItem(
            "candidate-a", "CASH_BOOKING", "unclassified", (), (), (), (), None,
            references=(("bank_reference", "foreign-reference"), ("security_isin", "DE0008474511")),
            counterparty="Falscher Kandidat", counterparty_evidence_ids=("evidence-a",),
            purpose="Falscher Zweck", purpose_evidence_ids=("evidence-b",),
        )
        second = PreviewItem("candidate-b", "CASH_BOOKING", "unclassified", (), (), (), (), None)
        check_a = PreviewBalanceCheck("opening", "unknown", "cash-a", None, None, None, "EUR", "a", data_revision=3)
        check_b = PreviewBalanceCheck("closing", "unknown", "cash-b", None, None, None, "EUR", "b", data_revision=3)

        attached = PortmanParserAdapter._attach_finanzreport_balance_checks(
            (first, second), (("parser-a",), ("parser-b",)),
            {"parser-a": (check_a,), "parser-b": (check_b,)}, "document", False,
        )

        self.assertEqual(attached[0].balance_checks, (check_a,))
        self.assertEqual(attached[1].balance_checks, (check_b,))

        information = PortmanParserAdapter._attach_finanzreport_balance_checks(
            (first,), ((),), {"parser-unmatched": (check_b,)}, "document", False,
        )[1]
        self.assertEqual(information.references, ())
        self.assertIsNone(information.counterparty)
        self.assertEqual(information.counterparty_evidence_ids, ())
        self.assertIsNone(information.purpose)
        self.assertEqual(information.purpose_evidence_ids, ())
        self.assertEqual(information.missing_codes, ())
        self.assertEqual(information.balance_checks, (check_b,))

    def test_real_parser_finanzreport_keeps_balance_checks_with_their_account_candidates(self):
        second_cash = self.store.save_account(AccountInput(
            "comdirect Tagesgeld", "cash", "savings", "comdirect", "EUR",
            identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000002"),),
        ), None)
        source = ("comdirect\nFinanzreport Nr. 135 per 01.07.2026\n"
                  "Girokonto DE00000000000000000001\nAlter Saldo 01.06.2026 100,00\n"
                  "01.07.2026 01.07.2026 Gutschrift +10,00\nNeuer Saldo 01.07.2026 110,00\n"
                  "Girokonto DE00000000000000000002\nAlter Saldo 01.06.2026 200,00\n"
                  "01.07.2026 01.07.2026 Gutschrift +20,00\nNeuer Saldo 01.07.2026 220,00")
        uploaded = self._upload(source, "finanzreport-multi-account.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)

        bookings = tuple(item for item in preview.items if item.movements)
        checks_by_cash_account = {
            movement.account_id: item.balance_checks
            for item in bookings for movement in item.movements if movement.movement_type == "cash"
        }
        self.assertEqual(set(checks_by_cash_account), {self.cash.account_id, second_cash.account_id})
        self.assertTrue(all(check.account_id == account_id for account_id, checks in checks_by_cash_account.items() for check in checks))
        section_movements = [movement for item in bookings for movement in item.movements if movement.movement_type == "cash"]
        self.assertTrue(all(movement.report_section_id for movement in section_movements))
        self.assertTrue(all(movement.section_opening_date == date(2026, 6, 1) for movement in section_movements))
        self.assertTrue(all(movement.section_closing_date == date(2026, 7, 1) for movement in section_movements))
        self.assertTrue(all(movement.section_opening_balance is not None and movement.section_closing_balance is not None
                            for movement in section_movements))
        sections = preview.documents[0].account_sections
        self.assertEqual({section.account_id for section in sections}, {self.cash.account_id, second_cash.account_id})
        self.assertTrue(all(section.opening_balance is not None and section.closing_balance is not None for section in sections))

    def test_document_balance_issue_is_persisted_once_and_blocks_only_its_parser_account(self):
        from portman_parsers.api import PdfDocument, PdfPage
        from portman_v10.application.contracts import ImportPreview
        from portman_v10.infrastructure.preview_codec import decode_preview, encode_preview

        second_cash = self.store.save_account(AccountInput(
            "comdirect Tagesgeld", "cash", "savings", "comdirect", "EUR",
            identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000002"),),
        ), None)
        source = ("comdirect\nFinanzreport Nr. 136 per 01.07.2026\n"
                  "Girokonto DE00000000000000000001\nAlter Saldo 01.06.2026 100,00\n"
                  "01.07.2026 01.07.2026 Gutschrift +10,00\nNeuer Saldo 01.07.2026 110,00\n"
                  "Girokonto DE00000000000000000002\nAlter Saldo 01.06.2026 200,00\n"
                  "01.07.2026 01.07.2026 Gutschrift +20,00\nNeuer Saldo 01.07.2026 999,00")
        parser_document = PdfDocument("synthetic-two-account-balance-issue", "a" * 64, (PdfPage(1, source),))
        with patch("portman_v10.infrastructure.parser_adapter.extract_pdf", return_value=parser_document):
            document, items, _document_warnings = self.workflow.parser.parse_path(
                parser_document.document_id, "synthetic.pdf", "finanzreport.pdf",
            )
        balance_issues = tuple(issue for issue in document.parser_issues if issue.code == "BALANCE_MISMATCH")
        self.assertEqual(len(balance_issues), 1, balance_issues)
        self.assertEqual(balance_issues[0].severity, "ERROR")
        self.assertEqual(document.warning_messages.count(balance_issues[0].message), 1)
        self.assertTrue(balance_issues[0].evidence_id)
        issue_by_account = {}
        for item in items:
            cash_accounts = {movement.account_id for movement in item.movements if movement.movement_type == "cash"}
            if cash_accounts:
                issue_by_account[next(iter(cash_accounts))] = any(value.code == "BALANCE_MISMATCH" for value in item.warnings)
        self.assertEqual(issue_by_account, {self.cash.account_id: False, second_cash.account_id: True})
        preview = ImportPreview("synthetic-import", 1, 0, items, (document,))
        restored = decode_preview(encode_preview(preview))
        self.assertEqual(restored.documents[0].parser_issues, document.parser_issues)
        self.assertEqual(tuple(item.missing_codes for item in restored.items), tuple(item.missing_codes for item in preview.items))
        self.assertEqual(tuple(item.link_targets for item in restored.items), tuple(item.link_targets for item in preview.items))

    def test_finanzreport_commit_rejects_balance_check_from_older_index_revision(self):
        self.store.record_opening(OpeningBalanceInput(
            "balance-check-revision-opening", self.cash.account_id, date(2026, 6, 1), currency="EUR", amount=ExactValue("100"),
        ))
        source = ("comdirect\nFinanzreport Nr. 134 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "Alter Saldo 01.06.2026 100,00\n01.07.2026 01.07.2026 Gutschrift +10,00\n"
                  "Neuer Saldo 01.07.2026 110,00")
        uploaded = self._upload(source, "finanzreport-stale-balance-check.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        booking = next(item for item in preview.items if item.movements)
        self.assertTrue(booking.balance_checks)
        self.assertTrue(all(check.data_revision == preview.data_revision for check in booking.balance_checks))

        connection = self.store.connect()
        try:
            connection.execute("UPDATE app_state SET data_revision=data_revision+1 WHERE singleton=1")
            new_revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            connection.execute("UPDATE balance_index SET data_revision=?", (new_revision,))
            connection.execute("UPDATE import_previews SET data_revision=? WHERE import_id=?", (new_revision, job.import_id))
        finally:
            connection.close()
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "stale-balance-check"))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_finanzreport_balance_mismatch_is_visible_and_missing_balance_stays_unknown(self):
        self.store.record_opening(OpeningBalanceInput(
            "balance-check-mismatch-opening", self.cash.account_id, date(2026, 6, 1), currency="EUR", amount=ExactValue("100"),
        ))
        mismatch_source = ("comdirect\nFinanzreport Nr. 127 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                           "Alter Saldo 01.06.2026 100,00\nNeuer Saldo 01.07.2026 101,00")
        mismatch_upload = self._upload(mismatch_source, "finanzreport-balance-mismatch.pdf")
        mismatch_job = self.workflow.wait(self.workflow.start_import(ImportStart((mismatch_upload.document.document_id,))).job_id, 10)
        mismatch_preview = self.workflow.get_import_preview(mismatch_job.import_id)
        checks = mismatch_preview.items[0].balance_checks
        self.assertEqual([check.status for check in checks], ["matched", "mismatch"])
        self.assertEqual(checks[1].indexed_amount.text, "100")
        self.assertIn("weicht", checks[1].message)
        self.assertFalse(mismatch_preview.items[0].movements)

        missing_source = "comdirect\nFinanzreport Nr. 128 per 01.07.2026\nGirokonto DE00000000000000000001"
        missing_upload = self._upload(missing_source, "finanzreport-balance-missing.pdf")
        missing_job = self.workflow.wait(self.workflow.start_import(ImportStart((missing_upload.document.document_id,))).job_id, 10)
        missing_preview = self.workflow.get_import_preview(missing_job.import_id)
        missing_checks = missing_preview.items[0].balance_checks
        self.assertEqual([check.status for check in missing_checks], ["unknown", "unknown"])
        self.assertTrue(all(check.reported_amount is None and "Saldenprüfung entfällt" in check.message for check in missing_checks))

    def test_real_pinned_comdirect_finanzreport_keeps_each_booking_row_separate(self):
        source = "comdirect\nFinanzreport Nr. 124 per 01.07.2026\nGirokonto DE00000000000000000001\nAlter Saldo 01.06.2026 100,00\n01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00\n01.07.2026 01.07.2026 Kartenzahlung Supermarkt Lebensmittel Einkauf -2,50\nNeuer Saldo 01.07.2026 107,50"
        uploaded = self._upload(source, "finanzreport-lines.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(preview.documents[0].handler_id, "finanzreport")
        self.assertEqual(len(preview.items), 2)
        by_source = {item.source_evidence[0].excerpt: item for item in preview.items}
        self.assertEqual(set(by_source), {"01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00", "01.07.2026 01.07.2026 Kartenzahlung Supermarkt Lebensmittel Einkauf -2,50"})
        self.assertEqual(by_source["01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00"].movements[0].amount.text, "10")
        self.assertEqual(by_source["01.07.2026 01.07.2026 Kartenzahlung Supermarkt Lebensmittel Einkauf -2,50"].movements[0].amount.text, "-2.5")
        self.assertEqual({item.movements[0].account_id for item in preview.items}, {self.cash.account_id})
        self.assertEqual([item.review_status for item in preview.items], ["needs_review", "needs_review"])
        self.assertTrue(all(item.source_evidence and item.source_evidence[0].excerpt for item in preview.items))
        for item in preview.items:
            self.assertEqual(item.original_text, item.source_evidence[0].excerpt)
            self.assertNotIn("Neuer Saldo", item.original_text)
        self.assertTrue(all(item.missing_fields == (
            "Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden",
        ) for item in preview.items))

    def _duplicate_test_candidate(self, candidate_id, *, plugin_id="comdirect.finanzreport", handler_id="finanzreport",
                                  kind="CASH_BOOKING", purpose=None, counterparty=None, reference=None,
                                  reference_status="MISSING"):
        from portman_v10.domain.values import ExactValue

        movement = PreviewMovement("cash", ExactValue("-2.5"), "EUR", account_id=self.cash.account_id,
                                   date=date(2026, 7, 1), status="ACTUAL")
        references = (("bank_reference", reference), ("bank_reference_status", reference_status))
        return PreviewItem(candidate_id, kind, "unclassified", (self.cash.account_id,), (), (), (), "Testbewegung",
                           document_id=f"doc-{candidate_id}", plugin_id=plugin_id, handler_id=handler_id,
                           movements=(movement,), references=references, purpose=purpose, counterparty=counterparty)

    def _insert_duplicate_test_booking(self, event_id, *, kind="CASH_BOOKING", reference=None, reference_context="other-account",
                                       purpose=None, counterparty=None, booking_date="2026-07-01"):
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO events(event_id,kind,booking_date,completeness,revision,bank_reference,reference_context,counterparty,purpose) "
                "VALUES(?, ?, ?, 'complete', 1, ?, ?, ?, ?)",
                (event_id, kind, booking_date, reference, reference_context, counterparty, purpose),
            )
            connection.execute(
                "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) "
                "VALUES(?,?,?,'EUR','-2.5',?)", (f"{event_id}-position", event_id, self.cash.account_id, booking_date),
            )

    def test_finanzreport_same_date_and_amount_but_different_reference_is_not_duplicate(self):
        self._insert_duplicate_test_booking("old-ref", reference="REF-A", purpose="gleich")
        candidate = self._duplicate_test_candidate("new-ref", purpose="gleich", reference="REF-B",
                                                   reference_status="RECOGNIZED")
        classified, = self.workflow._classify_candidates((candidate,))
        self.assertFalse(any(value.code == ErrorCode.POSSIBLE_DUPLICATE for value in classified.conflicts))
        self.assertIn("FINANZREPORT_NO_MATCH", {value.code for value in classified.warnings})

    def test_finanzreport_nearby_date_with_different_recognized_reference_is_not_source_conflict(self):
        # Wiederkehrende Zahlung am 1. und am 4.: gleicher Betrag, verschiedene sichere Referenzen.
        self._insert_duplicate_test_booking("nearby-ref-a", reference="REF-A", reference_context=self.cash.account_id,
                                            purpose="Dauerauftrag", booking_date="2026-07-04")
        candidate = self._duplicate_test_candidate("nearby-ref-b", purpose="Dauerauftrag", reference="REF-B",
                                                   reference_status="RECOGNIZED")
        classified, = self.workflow._classify_candidates((candidate,))
        self.assertFalse(any(value.code == ErrorCode.SOURCE_CONFLICT for value in classified.conflicts))
        self.assertIn("FINANZREPORT_NO_MATCH", {value.code for value in classified.warnings})

    def test_finanzreport_nearby_date_keeps_source_conflict_for_settlement_with_other_reference(self):
        # Kaufabrechnung zwei Tage vor der Reportzeile, eigene Referenz: keine automatische Neuanlage, sondern Rückfrage (V10-447).
        self._insert_duplicate_test_booking("nearby-buy", kind="BUY", reference="ORDER-REF", reference_context=self.cash.account_id,
                                            booking_date="2026-06-29")
        candidate = self._duplicate_test_candidate("nearby-report-row", reference="REPORT-REF", reference_status="RECOGNIZED")
        classified, = self.workflow._classify_candidates((candidate,))
        self.assertEqual([value.related_event_id for value in classified.conflicts
                          if value.code == ErrorCode.SOURCE_CONFLICT], ["nearby-buy"])
        self.assertEqual(self.store.preview_auto_action(classified), (None, None))

    def test_finanzreport_nearby_date_keeps_source_conflict_when_a_reference_is_missing(self):
        # Unbekannt ist nicht verschieden: ohne sichere Referenz auf einer Seite bleibt der Konflikt.
        self._insert_duplicate_test_booking("nearby-no-ref", reference=None, reference_context=None,
                                            booking_date="2026-07-04")
        with_reference = self._duplicate_test_candidate("nearby-candidate-ref", reference="REF-B",
                                                        reference_status="RECOGNIZED")
        classified, = self.workflow._classify_candidates((with_reference,))
        self.assertEqual([value.related_event_id for value in classified.conflicts
                          if value.code == ErrorCode.SOURCE_CONFLICT], ["nearby-no-ref"])

        self._insert_duplicate_test_booking("nearby-stored-ref", reference="REF-A", reference_context=self.cash.account_id,
                                            booking_date="2026-07-03")
        without_reference = self._duplicate_test_candidate("nearby-candidate-no-ref")
        classified, = self.workflow._classify_candidates((without_reference,))
        self.assertIn("nearby-stored-ref", {value.related_event_id for value in classified.conflicts
                                            if value.code == ErrorCode.SOURCE_CONFLICT})

    def test_finanzreport_nearby_date_ignores_unrecognized_stored_reference(self):
        # Eine gespeicherte Referenz ohne Kontokontext war nicht sicher erkannt und zählt nicht als Gegenbeweis.
        self._insert_duplicate_test_booking("nearby-unsafe-ref", reference="REF-A", reference_context=None,
                                            booking_date="2026-07-04")
        candidate = self._duplicate_test_candidate("nearby-candidate", reference="REF-B", reference_status="RECOGNIZED")
        classified, = self.workflow._classify_candidates((candidate,))
        self.assertIn("nearby-unsafe-ref", {value.related_event_id for value in classified.conflicts
                                            if value.code == ErrorCode.SOURCE_CONFLICT})

    def test_finanzreport_row_with_own_reference_links_automatically_to_exact_purchase(self):
        """Report-Buchungsreferenz und Abrechnungsreferenz unterscheiden sich; die exakte Bewegung entscheidet."""
        from dataclasses import replace
        from portman_v10.domain.values import ExactValue
        from portman_v10.infrastructure.preview_codec import encode_preview

        purchase_upload, purchase_job, purchase_preview = self._ready_preview(COMDIRECT_BUY, "purchase-own-reference.pdf")
        purchase = self.workflow.commit_import(CommitImport(purchase_job.import_id, purchase_preview.revision, "purchase-own-reference"))
        event_id = purchase.created_event_ids[0]
        def stored_reference():
            connection = self.store.connect()
            try:
                return connection.execute("SELECT bank_reference FROM events WHERE event_id=?", (event_id,)).fetchone()[0]
            finally:
                connection.close()
        # Echte Kaufabrechnungen tragen eine eigene Referenz im Kontokontext; das Fixture nicht.
        with self.store.transaction() as connection:
            connection.execute("UPDATE events SET bank_reference='ABRECHNUNG-REF-1', reference_context=? WHERE event_id=?",
                               (self.cash.account_id, event_id))
        purchase_reference = stored_reference()
        uploaded = self._upload("comdirect\nFinanzreport Nr. 991 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                                "01.07.2026 01.07.2026 Wertpapierkauf -126,50", "report-own-reference.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        parsed, = preview.items
        movement = replace(parsed.movements[0], amount=ExactValue("-126.5"), currency="EUR", account_id=self.cash.account_id,
                           date=date(2026, 7, 1), status="ACTUAL")
        candidate = replace(
            self._duplicate_test_candidate(parsed.candidate_id, reference="REPORT-REF-1", reference_status="RECOGNIZED"),
            movements=(movement,), document_id=uploaded.document.document_id,
            review_status="complete_candidate", missing_fields=(), missing_codes=(),
        )
        classified, = self.workflow._classify_candidates((candidate,), job.import_id)
        self.assertEqual([value.related_event_id for value in classified.conflicts], [event_id])
        self.assertEqual(classified.conflicts[0].code, ErrorCode.POSSIBLE_DUPLICATE)
        self.assertEqual(self.store.preview_auto_action(classified), ("link", event_id))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(classified,))))
        review = self.workflow.get_import_review_state(job.import_id)
        state, = review.items
        self.assertEqual((state.automatic_action, state.automatic_target_id), ("link", event_id))
        self.assertTrue(review.commit_ready)
        linked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "report-own-reference"))
        self.assertEqual((linked.created_event_ids, linked.linked_event_ids), ((), (event_id,)))
        event = self.store.load_event(event_id)
        self.assertEqual(set(event.document_ids), {purchase_upload.document.document_id, uploaded.document.document_id})
        self.assertEqual(stored_reference(), purchase_reference, "Abrechnungsreferenz bleibt erhalten")
        connection = self.store.connect()
        try:
            contribution = connection.execute(
                "SELECT action,value_text FROM import_contributions WHERE event_id=? AND import_id=? AND field_name='bank_reference'",
                (event_id, job.import_id)).fetchone()
        finally:
            connection.close()
        self.assertEqual((contribution["action"], contribution["value_text"]), ("link", "REPORT-REF-1"))

    def test_finanzreport_row_with_own_reference_does_not_auto_link_plain_cash_booking(self):
        """Reine Geldbuchung ohne gleiche sichere Referenz wird nie automatisch zugeordnet, sondern ignoriert (V10-355)."""
        self._insert_duplicate_test_booking("plain-cash-no-ref")
        candidate = self._duplicate_test_candidate("report-other-ref", reference="REF-B", reference_status="RECOGNIZED")
        classified, = self.workflow._classify_candidates((candidate,))
        self.assertEqual(self.store.preview_auto_action(classified), ("ignore", None))

    def test_duplicate_rows_are_only_ignored_automatically_up_to_the_number_of_bookings(self):
        """V10-355: zwei gleiche Zeilen im selben Beleg, eine Buchung vorhanden → eine Zeile ist eine eigene Zahlung."""
        self._insert_duplicate_test_booking("first-payment")
        base = self._duplicate_test_candidate("row-1", reference="REF-B", reference_status="RECOGNIZED")
        rows = (base, replace(base, candidate_id="row-2", references=tuple(
            (key, "REF-C" if key == "bank_reference" else value) for key, value in base.references)))
        classified = self.workflow._classify_candidates(rows)
        self.assertTrue(all(value.conflicts for value in classified))
        self.assertEqual([self.store.preview_auto_action(value, classified) for value in classified], [(None, None)] * 2)

        self._insert_duplicate_test_booking("second-payment")
        classified = self.workflow._classify_candidates(rows)
        self.assertEqual([self.store.preview_auto_action(value, classified) for value in classified], [("ignore", None)] * 2)

    def test_conflict_without_equal_booking_is_not_ignored_automatically(self):
        """V10-355: abweichender Betrag oder verschwundenes Ziel ist keine vorhandene gleiche Buchung."""
        self._insert_duplicate_test_booking("equal-booking")
        base = self._duplicate_test_candidate("row", reference="REF-B", reference_status="RECOGNIZED")
        classified, = self.workflow._classify_candidates((base,))
        movement = classified.movements[0]
        other_amount = replace(classified, movements=(replace(movement, amount=ExactValue("999.99")),))
        self.assertEqual(self.store.preview_auto_action(other_amount), (None, None))
        missing = replace(classified, conflicts=(replace(classified.conflicts[0], related_event_id="missing"),))
        self.assertEqual(self.store.preview_auto_action(missing), (None, None))

    def test_finanzreport_same_date_and_amount_but_different_purpose_is_not_duplicate(self):
        self._insert_duplicate_test_booking("old-purpose", purpose="Versicherung")
        candidate = self._duplicate_test_candidate("new-purpose", purpose="Miete")
        classified, = self.workflow._classify_candidates((candidate,))
        self.assertFalse(any(value.code == ErrorCode.POSSIBLE_DUPLICATE for value in classified.conflicts))
        self.assertIn("FINANZREPORT_NO_MATCH", {value.code for value in classified.warnings})

    def test_finanzreport_same_reference_and_exact_movement_links_despite_different_purpose(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        self._insert_duplicate_test_booking("same-ref-different-purpose", reference="REF-A",
                                            reference_context=self.cash.account_id, purpose="Versicherung")
        uploaded = self._upload("comdirect\nFinanzreport Nr. 990 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                                "01.07.2026 01.07.2026 Sonstige Buchung -2,50", "same-reference-second-report.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        parsed, = preview.items
        candidate = replace(
            self._duplicate_test_candidate(parsed.candidate_id, purpose="Miete", reference="REF-A",
                                           reference_status="RECOGNIZED"),
            document_id=uploaded.document.document_id,
            review_status="complete_candidate", missing_fields=(), missing_codes=(),
            purpose_evidence_ids=("purpose-evidence",),
            source_evidence=(PreviewEvidence("purpose-evidence", 1, "purpose", "Miete", "Seite 1"),),
        )
        classified, = self.workflow._classify_candidates((candidate,), job.import_id)
        self.assertEqual(len(classified.conflicts), 1)
        self.assertEqual(classified.conflicts[0].related_event_id, "same-ref-different-purpose")
        self.assertEqual(classified.disposition, "complement")
        self.assertEqual(self.store.preview_auto_action(classified), ("link", "same-ref-different-purpose"))
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=(classified,))))
        linked = self.workflow.commit_import(CommitImport(
            job.import_id, self.workflow.get_import_preview(job.import_id).revision, "same-reference-second-report",
        ))
        self.assertEqual(linked.linked_event_ids, ("same-ref-different-purpose",))
        event = self.store.load_event("same-ref-different-purpose")
        self.assertEqual(event.event.purpose, "Versicherung")
        self.assertIn("Ergänzungsbeleg enthält eine abweichende Angabe für purpose; die vorhandene Buchungsangabe bleibt erhalten.",
                      self.workflow.get_transaction("same-ref-different-purpose").summary.notices)
        connection = self.store.connect()
        try:
            contribution = connection.execute(
                "SELECT value_text,source_evidence_ids_json FROM import_contributions "
                "WHERE event_id=? AND import_id=? AND field_name='purpose'",
                ("same-ref-different-purpose", job.import_id),
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual((contribution["value_text"], contribution["source_evidence_ids_json"]),
                         ("Miete", '["purpose-evidence"]'))

    def test_finanzreport_no_match_with_recognized_reference_is_auto_created(self):
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = ("comdirect\nFinanzreport Nr. 130 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00")
        uploaded = self._upload(source, "finanzreport-recognized-reference.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        item = replace(item, review_status="complete_candidate", missing_fields=(), missing_codes=(),
                       references=tuple(value for value in item.references
                                        if value[0] not in {"bank_reference", "bank_reference_status"})
                       + (("bank_reference", "SAFE-REF-130"), ("bank_reference_status", "RECOGNIZED")))
        item, = self.workflow._classify_candidates((item,))
        self.assertIn("FINANZREPORT_NO_MATCH", {warning.code for warning in item.warnings})
        preview = replace(preview, items=(item,))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(preview))

        review = self.workflow.get_import_review_state(job.import_id)
        self.assertTrue(review.commit_ready)
        self.assertEqual(review.items[0].automatic_action, "create")
        committed = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision,
                                                            "safe-reference-auto-create"))
        self.assertEqual(len(committed.created_event_ids), 1)
        created = self.workflow.get_transaction(committed.created_event_ids[0]).summary
        self.assertTrue(any("Kein Treffer" in notice for notice in created.notices))
        connection = self.store.connect()
        try:
            row = connection.execute("SELECT bank_reference FROM events WHERE event_id=?", (committed.created_event_ids[0],)).fetchone()
            self.assertEqual(row["bank_reference"], "SAFE-REF-130")
        finally:
            connection.close()

    def test_finanzreport_no_match_with_recognized_reference_existing_booking_stays_review(self):
        self._insert_duplicate_test_booking("existing-safe-ref", reference="SAFE-REF-131",
                                            reference_context=self.cash.account_id, purpose="Habenzinsen Tagesgeld")
        candidate = self._duplicate_test_candidate("candidate-existing-safe-ref", purpose="Habenzinsen Tagesgeld",
                                                   reference="SAFE-REF-131", reference_status="RECOGNIZED")
        classified, = self.workflow._classify_candidates((candidate,))
        self.assertNotIn("FINANZREPORT_NO_MATCH", {warning.code for warning in classified.warnings})
        self.assertTrue(classified.conflicts)
        self.assertFalse(self.store._can_accept_unmatched_finanzreport(classified))

    def test_recognized_bank_reference_with_another_import_gap_is_not_auto_created(self):
        candidate = self._duplicate_test_candidate("recognized-ref-missing-purpose", purpose="Miete",
                                                   reference="SAFE-REF-132", reference_status="RECOGNIZED")
        candidate = replace(candidate, missing_fields=("Gegenpartei fehlt",), missing_codes=("COUNTERPARTY_MISSING",),
                            warnings=(PreviewIssue("FINANZREPORT_NO_MATCH", "Kein Treffer", "WARNING"),))
        self.assertFalse(self.store._can_accept_unmatched_finanzreport(candidate))

    def test_finanzreport_to_trade_keeps_second_evidence_conflict_despite_different_text(self):
        self._insert_duplicate_test_booking("existing-trade", kind="BUY", purpose="Wertpapierabrechnung")
        candidate = self._duplicate_test_candidate("report-for-trade", purpose="Kauf laut Depotübersicht")
        classified, = self.workflow._classify_candidates((candidate,))
        self.assertTrue(any(value.code == ErrorCode.POSSIBLE_DUPLICATE and "Zweitbeleg" in value.message
                            for value in classified.conflicts))

    def test_unreferenced_dividend_with_different_purpose_is_not_duplicate(self):
        self._insert_duplicate_test_booking("existing-dividend", purpose="Auskehrung A")
        candidate = self._duplicate_test_candidate(
            "unreferenced-dividend", plugin_id="user.comdirect-ertraege", handler_id="dividendengutschrift",
            kind="DIVIDEND", purpose="Auskehrung B",
        )
        classified, = self.workflow._classify_candidates((candidate,))
        self.assertFalse(any(value.code == ErrorCode.POSSIBLE_DUPLICATE for value in classified.conflicts))

    def test_report_rows_in_one_import_compare_normalized_text_and_keep_unknown_as_conflict(self):
        first = self._duplicate_test_candidate("row-a", purpose="Miete  Müller")
        normalized_same = self._duplicate_test_candidate("row-b", purpose="miete müller")
        same_text = self.workflow._classify_candidates((first, normalized_same))
        self.assertTrue(all(ErrorCode.POSSIBLE_DUPLICATE in {value.code for value in item.conflicts}
                            for item in same_text))

        different_text = self._duplicate_test_candidate("row-c", purpose="Strom")
        classified = self.workflow._classify_candidates((first, different_text))
        self.assertTrue(all(not any(value.code == ErrorCode.POSSIBLE_DUPLICATE for value in item.conflicts)
                            for item in classified))

        unknown = self._duplicate_test_candidate("row-d")
        unknown_result = self.workflow._classify_candidates((first, unknown))
        self.assertTrue(all(any(value.code == ErrorCode.POSSIBLE_DUPLICATE for value in item.conflicts)
                            for item in unknown_result))

    def test_ambiguous_report_rows_in_one_import_block_review_and_commit(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        for suffix, first_purpose, second_purpose in (
            ("known", "Miete Müller", "miete müller"),
            ("unknown", None, None),
        ):
            with self.subTest(purpose=suffix):
                uploaded = self._upload(COMDIRECT_BUY, f"ambiguous-report-rows-{suffix}.pdf")
                job = self.workflow.wait(self.workflow.start_import(
                    ImportStart((uploaded.document.document_id,))).job_id, 10)
                preview = self.workflow.get_import_preview(job.import_id)
                parsed = preview.items[0]
                first = replace(
                    self._duplicate_test_candidate(f"report-row-a-{suffix}", purpose=first_purpose),
                    document_id=uploaded.document.document_id, source_evidence=parsed.source_evidence,
                )
                second = replace(first, candidate_id=f"report-row-b-{suffix}", purpose=second_purpose)
                classified = self.workflow._classify_candidates((first, second))
                self.assertTrue(all(any(conflict.code == ErrorCode.POSSIBLE_DUPLICATE for conflict in item.conflicts)
                                    for item in classified))
                self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                        encode_preview(replace(preview, items=classified)))

                review = self.workflow.get_import_review_state(job.import_id)
                self.assertFalse(review.commit_ready)
                self.assertEqual({state.blocker_code for state in review.items}, {ErrorCode.POSSIBLE_DUPLICATE.value})
                self.assertTrue(all(state.automatic_action is None and not state.resolved for state in review.items))
                with self.assertRaises(ApplicationError):
                    self.workflow.commit_import(CommitImport(
                        job.import_id, preview.revision, f"ambiguous-report-rows-{suffix}"))

    def test_finanzreport_duplicate_matching_uses_booking_date(self):
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO events(event_id,kind,booking_date,completeness,revision) VALUES('booking-date-near','manual','2026-06-26','complete',1)"
            )
            connection.execute(
                "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) "
                "VALUES('booking-date-near-position','booking-date-near',?,'EUR','10','2026-07-01')",
                (self.cash.account_id,),
            )
            connection.execute(
                "INSERT INTO events(event_id,kind,booking_date,completeness,revision) VALUES('booking-date-exact','CASH_BOOKING','2026-07-01','complete',1)"
            )
            connection.execute(
                "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) "
                "VALUES('booking-date-exact-position','booking-date-exact',?,'EUR','-2.5','2026-06-26')",
                (self.cash.account_id,),
            )

        source = ("comdirect\nFinanzreport Nr. 129 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "01.07.2026 01.07.2026 Habenzinsen +10,00\n01.07.2026 01.07.2026 Kartenzahlung -2,50")
        uploaded = self._upload(source, "finanzreport-booking-date.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        by_amount = {item.movements[0].amount.text: item for item in preview.items}

        self.assertIn("FINANZREPORT_NO_MATCH", {warning.code for warning in by_amount["10"].warnings},
                         "Gleiches Positionsdatum zählt nicht, wenn das Buchungsdatum außerhalb des Prüfzeitraums liegt")
        self.assertEqual(by_amount["-2.5"].conflicts[0].related_event_id, "booking-date-exact",
                         "Gleiches Buchungsdatum zählt auch bei abweichendem Positionsdatum als exakter Treffer")
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertTrue(review.commit_ready)
        states = {item.candidate_id: item for item in review.items}
        self.assertEqual((states[by_amount["-2.5"].candidate_id].automatic_action,
                          states[by_amount["-2.5"].candidate_id].automatic_target_id),
                         ("link", "booking-date-exact"))
        self.assertEqual((states[by_amount["10"].candidate_id].automatic_action,
                          states[by_amount["10"].candidate_id].automatic_target_id), ("create", None))
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "booking-date-review-parity"))
        self.assertEqual(committed.linked_event_ids, ("booking-date-exact",))
        with closing(self.store.connect()) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM positions WHERE event_id='booking-date-exact'").fetchone()[0], 1,
                             "V10-447: abweichende Wertstellung zählt den Betrag nicht ein zweites Mal")
        self.assertEqual(len(committed.created_event_ids), 1)

    def test_nearby_cash_booking_with_other_purpose_is_separate_booking(self):
        from dataclasses import replace

        # Mehrere gleich hohe Sparraten an Nachbartagen, jede mit eigenem Verwendungszweck.
        with self.store.transaction() as connection:
            for event_id, booking_date, purpose in (
                    ("near-rate-1", "2026-06-29", "Sparrate Aus Kauf bei Tankstelle SEQ0001"),
                    ("near-rate-2", "2026-06-30", "Sparrate Aus Kauf bei Supermarkt SEQ0002")):
                connection.execute(
                    "INSERT INTO events(event_id,kind,booking_date,purpose,completeness,revision) "
                    "VALUES(?,'CASH_BOOKING',?,?,'complete',1)", (event_id, booking_date, purpose))
                connection.execute(
                    "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) "
                    "VALUES(?,?,?,'EUR','-0.4',?)", (f"{event_id}-position", event_id, self.cash.account_id, booking_date))

        source = ("comdirect\nFinanzreport Nr. 140 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "01.07.2026 01.07.2026 Kartenzahlung -0,40")
        uploaded = self._upload(source, "finanzreport-nearby-purpose.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        parsed, = self.workflow.get_import_preview(job.import_id).items
        self.assertEqual((parsed.movements[0].amount.text, parsed.movements[0].date.isoformat()), ("-0.4", "2026-07-01"))

        def classify(purpose):
            item, = self.workflow._classify_candidates((replace(parsed, purpose=purpose, conflicts=(), warnings=()),))
            return item

        other = classify("Sparrate Aus Kauf bei Bäckerei SEQ0003")
        self.assertEqual(other.conflicts, (), "Abweichender Verwendungszweck an Nachbartagen ist eine eigene Buchung")
        self.assertIn("FINANZREPORT_NO_MATCH", {warning.code for warning in other.warnings})

        same = classify("sparrate  aus Kauf bei Tankstelle SEQ0001")
        self.assertEqual([conflict.related_event_id for conflict in same.conflicts], ["near-rate-1"],
                         "Gleicher Verwendungszweck an anderem Datum bleibt Prüffall")
        self.assertIn("abweichendem Datum", same.conflicts[0].message)

        unknown = classify(None)
        self.assertEqual(sorted(conflict.related_event_id for conflict in unknown.conflicts), ["near-rate-1", "near-rate-2"],
                         "Fehlender Verwendungszweck ist unbekannt, kein Unterschied")

    def _three_equal_statement_rows(self, name):
        """Ein Auszug mit dreimal derselben Zeile (Parser liefert hier je Zeile einen Kandidaten, wie beim ING-Auszug)."""
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = ("comdirect\nFinanzreport Nr. 141 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "01.07.2026 01.07.2026 Gutschrift Max Muster +1.000,00")
        uploaded = self._upload(source, name)
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        parsed, = preview.items
        rows = tuple(replace(parsed, candidate_id=f"{parsed.candidate_id}-{index}", conflicts=(), disposition="new",
                             warnings=tuple(value for value in parsed.warnings if value.code != "FINANZREPORT_NO_MATCH"))
                     for index in range(3))
        classified = self.workflow._classify_candidates(rows, job.import_id)
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=classified)))
        return job, self.workflow.get_import_preview(job.import_id)

    def test_equal_rows_in_one_statement_can_each_be_accepted_explicitly(self):
        # Nutzerauftrag 17. November 2026: drei gleiche Gutschriften im selben Auszug, keine vorhandene Buchung.
        job, preview = self._three_equal_statement_rows("three-equal-rows.pdf")
        self.assertEqual(len(preview.items), 3)
        self.assertTrue(all(any(conflict.message == IN_DOCUMENT_DUPLICATE_MESSAGE for conflict in item.conflicts)
                            for item in preview.items))
        review = self.workflow.get_import_review_state(job.import_id)
        for state in review.items:
            self.assertIn("accept_unmatched", state.allowed_actions)
            self.assertIsNone(state.automatic_action, "nie automatisch")
            self.assertFalse(state.bulk_unmatched, "nie per Sammelaktion")
        self.assertFalse(review.commit_ready)
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "equal-rows-undecided"))

        first, second, third = preview.items
        revision = preview.revision
        for item, action in ((first, "accept_unmatched"), (second, "accept_unmatched"), (third, "ignore")):
            revision = self.workflow.resolve_import_item(
                job.import_id, ConflictDecision(item.candidate_id, action, candidate_revision=item.revision), revision).revision
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        report = self.workflow.commit_import(CommitImport(job.import_id, revision, "equal-rows-two-accepted"))
        self.assertEqual(len(report.created_event_ids), 2, "zwei angenommene Zeilen = zwei eigene Buchungen")
        self.assertEqual(report.linked_event_ids, ())

    def test_equal_statement_rows_exceeding_the_existing_booking_are_accepted_one_by_one_only(self):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,purpose,completeness,revision) "
                               "VALUES('existing-transfer','CASH_BOOKING','2026-07-01','Gutschrift Max Muster','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) "
                               "VALUES('existing-transfer-position','existing-transfer',?,'EUR','1000','2026-07-01')",
                               (self.cash.account_id,))
        job, _preview = self._three_equal_statement_rows("three-equal-rows-existing.pdf")
        for state in self.workflow.get_import_review_state(job.import_id).items:
            self.assertIsNone(state.automatic_action, "Drei Zeilen, eine Buchung: Portman entscheidet nicht")
            self.assertIn("accept_unmatched", state.allowed_actions, "V10-447: zwei der drei Zahlungen fehlen noch")
            self.assertFalse(state.bulk_unmatched, "nie als Sammelaktion")

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_finanzreport_nearby_booking_date_cannot_be_linked_even_when_position_date_matches(self, _link):
        source = ("comdirect\nAbrechnung Dividendengutschrift\nZu Ihren Gunsten EUR 3,68\n"
                  "IBAN DE00000000000000000001\nValuta 01.07.2026")
        uploaded = self._upload(source, "dividend-booking-date.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        income = preview.items[0]
        self.workflow.resolve_import_item(job.import_id,
            ConflictDecision(income.candidate_id, "accept", candidate_revision=income.revision), preview.revision)
        current = self.workflow.get_import_preview(job.import_id)
        committed = self.workflow.commit_import(CommitImport(job.import_id, current.revision, "dividend-booking-date"))
        target_id = committed.created_event_ids[0]

        # Simuliert einen Bestand, dessen Wertstellung zum Report passt, der aber an einem anderen Tag gebucht wurde.
        with self.store.transaction() as connection:
            connection.execute("UPDATE events SET booking_date='2026-06-30' WHERE event_id=?", (target_id,))

        report_source = ("comdirect\nFinanzreport Nr. 139 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "01.07.2026 01.07.2026 Dividendengutschrift +3,68")
        report_upload = self._upload(report_source, "report-near-booking-date.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        item = report_preview.items[0]
        self.assertEqual(item.conflicts[0].related_event_id, target_id)
        self.assertIn("abweichendem Datum", item.conflicts[0].message)

        review = self.workflow.get_import_review_state(report_job.import_id)
        state, = review.items
        self.assertIsNone(state.automatic_action, "V10-447: an einem anderen Buchungstag fragt Portman")
        self.assertEqual(set(state.allowed_actions), {"ignore", "accept_unmatched"})
        self.assertFalse(review.commit_ready)

        self.workflow.resolve_import_item(report_job.import_id,
            ConflictDecision(item.candidate_id, "link", target_id=target_id, candidate_revision=item.revision), report_preview.revision)
        linked_preview = self.workflow.get_import_preview(report_job.import_id)
        with self.assertRaises(ApplicationError) as rejected:
            self.workflow.commit_import(CommitImport(report_job.import_id, linked_preview.revision, "reject-explicit-near-link"))
        self.assertEqual(rejected.exception.code, ErrorCode.SOURCE_CONFLICT)

    def test_unmatched_finanzreport_creates_complete_event_with_bank_reference_notice(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = ("comdirect\nFinanzreport Nr. 130 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00")
        uploaded = self._upload(source, "finanzreport-no-match-notice.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        candidate = replace(preview.items[0], instrument_ids=(self.instrument.instrument_id,), instrument_resolution="existing")
        candidate, = self.workflow._classify_candidates((candidate,))
        preview = replace(preview, items=(candidate,))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(preview))
        self.assertEqual(len(candidate.missing_codes), len(candidate.missing_fields))
        warning_codes = {issue.code for issue in candidate.warnings}
        self.assertIn("FINANZREPORT_NO_MATCH", warning_codes)
        self.assertIn("FINANZREPORT_TRADE_NOTE_MISSING", warning_codes)
        before_state = self.workflow.get_import_review_state(job.import_id)
        before = before_state.items[0]
        reworded = replace(candidate, missing_fields=("Neu formulierter Hinweis",))
        self.assertTrue(self.store._can_accept_unmatched_finanzreport(reworded))
        reworded_preview = replace(preview, items=(reworded,))
        self.store.replace_import_preview_items(
            job.import_id, preview.revision, encode_preview(reworded_preview),
        )
        latest_preview = self.workflow.get_import_preview(job.import_id)
        state = self.workflow.get_import_review_state(job.import_id)
        self.assertTrue(state.commit_ready)
        self.assertEqual((state.items[0].automatic_action, state.items[0].automatic_target_id), ("create", None))
        self.assertTrue(state.items[0].bulk_unmatched)
        self.assertEqual((state.items[0].allowed_actions, state.items[0].automatic_action,
                          state.items[0].automatic_target_id, state.items[0].blocker_code,
                          state.items[0].resolved, state.items[0].bulk_unmatched),
                         (before.allowed_actions, before.automatic_action, before.automatic_target_id,
                          before.blocker_code, before.resolved, before.bulk_unmatched))

        report = self.workflow.commit_import(CommitImport(job.import_id, latest_preview.revision, "finanzreport-no-match-auto"))
        changes = self.workflow.list_changes_since(preview.data_revision, limit=500)
        self.assertEqual({(item.entity_type, item.entity_id) for item in changes.items}, {
            ("import", job.import_id), ("transaction", report.created_event_ids[0]),
        })
        summary = self.workflow.get_transaction(report.created_event_ids[0]).summary
        self.assertEqual(summary.completeness, "complete")
        self.assertEqual(summary.completeness_reasons, ())
        self.assertEqual(summary.notices, tuple(sorted({
            "Automatisch angenommen: kein sicherer Treffer; neue Buchung angelegt.",
            *(issue.message for issue in candidate.warnings),
            "Neu formulierter Hinweis",
        })))
        self.assertTrue(any("ohne passende Wertpapierabrechnung" in notice and "Stückbewegung wurde nicht abgeleitet" in notice
                            for notice in summary.notices))
        connection = self.store.connect()
        try:
            provenance = connection.execute(
                "SELECT i.source_import_id,d.document_id FROM event_completeness_items i "
                "JOIN import_documents d ON d.import_id=i.source_import_id WHERE i.event_id=? AND i.item_kind='notice' "
                "AND i.source_import_id=? ORDER BY i.item_text",
                (report.created_event_ids[0], job.import_id),
            ).fetchall()
        finally:
            connection.close()
        self.assertTrue(provenance)
        self.assertEqual({row["document_id"] for row in provenance}, {uploaded.document.document_id})
        event = self.store.load_event(report.created_event_ids[0])
        self.assertFalse(any(position.instrument_id or position.quantity for position in event.positions))
        listed = self.workflow.search_transactions(Search()).items[0]
        self.assertEqual((listed.completeness_reasons, listed.notices), ((), summary.notices))
        overview = self.workflow.get_overview(date(2026, 7, 1), (self.cash.account_id,))
        self.assertEqual(overview.lines[0].completeness, "unknown")

    def test_review_blocks_commit_when_saved_candidate_decision_is_stale(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = ("comdirect\nFinanzreport Nr. 151 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00")
        uploaded = self._upload(source, "stale-finanzreport-decision.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertEqual(self.workflow.get_import_review_state(job.import_id).items[0].automatic_action, "create")
        resolved = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(item.candidate_id, "accept_unmatched", candidate_revision=item.revision),
            preview.revision,
        )
        stale_item = replace(resolved.items[0], revision=resolved.items[0].revision + 1)
        self.store.replace_import_preview_items(
            job.import_id, resolved.revision, encode_preview(replace(resolved, items=(stale_item,))),
        )

        review = self.workflow.get_import_review_state(job.import_id)
        self.assertIsNone(review.items[0].decision)
        self.assertIsNone(review.items[0].automatic_action)
        self.assertEqual(review.items[0].blocker_code, "STALE_REVISION")
        self.assertFalse(review.commit_ready)
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.commit_import(CommitImport(job.import_id, resolved.revision, "stale-finanzreport-decision"))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_review_blocks_commit_when_data_revision_changed_after_preview(self):
        _, job, preview = self._ready_preview(name="stale-data-review.pdf")
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        self.store.save_account(AccountInput("Unabhängiges Testkonto", "cash", "checking", "test", "USD"), None)

        review = self.workflow.get_import_review_state(job.import_id)
        self.assertFalse(review.commit_ready)
        self.assertEqual(review.commit_blocker_code, "STALE_REVISION")
        self.assertIn("neu erstellen", review.commit_blocker_message)
        self.assertEqual(review.items[0].blocker_code, "STALE_REVISION")
        self.assertNotIn("accept", review.items[0].allowed_actions)
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "stale-data-review"))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_review_does_not_offer_commit_ready_after_import_was_committed(self):
        _, job, preview = self._ready_preview(name="completed-review-state.pdf")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "completed-review-state"))

        review = self.workflow.get_import_review_state(job.import_id)
        self.assertFalse(review.commit_ready)
        self.assertEqual(review.commit_blocker_code, "IMPORT_NOT_READY")
        self.assertIn("nicht mehr übernahmebereit", review.commit_blocker_message)
        self.assertEqual(review.items[0].allowed_actions, ())
        self.assertTrue(review.items[0].resolved)
        self.assertEqual(review.items[0].group, "done")

    def test_review_matches_commit_for_duplicate_selected_bank_references(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        source = COMDIRECT_BUY + "\nReferenz: SHARED-REF-151"
        uploaded = self._upload(source, "duplicate-bank-reference.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        first = replace(preview.items[0], review_status="complete_candidate", missing_fields=(), disposition="unclassified",
                        movements=tuple(replace(value, account_assignment="exact_identifier") for value in preview.items[0].movements),
                        references=tuple(value for value in preview.items[0].references
                                         if value[0] not in {"bank_reference", "bank_reference_status"})
                        + (("bank_reference", "SHARED-REF-151"), ("bank_reference_status", "RECOGNIZED")))
        second = replace(first, candidate_id=f"{first.candidate_id}-duplicate")
        preview = replace(preview, items=(first, second))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(preview))
        current = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(first.candidate_id, "accept", candidate_revision=first.revision), preview.revision,
        )
        current = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(second.candidate_id, "accept", candidate_revision=second.revision), current.revision,
        )

        review = self.workflow.get_import_review_state(job.import_id)
        self.assertFalse(review.commit_ready)
        self.assertEqual({state.blocker_code for state in review.items}, {"POSSIBLE_DUPLICATE"})
        self.assertTrue(all(not state.resolved for state in review.items))

        current = self.workflow.get_import_preview(job.import_id)
        current = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(second.candidate_id, "ignore", candidate_revision=second.revision), current.revision,
        )
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertTrue(review.commit_ready)
        committed = self.workflow.commit_import(CommitImport(job.import_id, current.revision, "one-shared-reference"))
        self.assertEqual(len(committed.created_event_ids), 1)

    def test_reference_repeated_in_one_document_with_different_amounts_books_both(self):
        """Nutzerbefund 13.11.: zwei Lastschriften im selben Report mit derselben Bankreferenz, verschiedene Beträge."""
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        uploaded = self._upload(COMDIRECT_BUY + "\nReferenz: SHARED-REF-152", "repeated-bank-reference.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        first = replace(preview.items[0], review_status="complete_candidate", missing_fields=(), disposition="unclassified",
                        movements=tuple(replace(value, account_assignment="exact_identifier") for value in preview.items[0].movements),
                        references=tuple(value for value in preview.items[0].references
                                         if value[0] not in {"bank_reference", "bank_reference_status"})
                        + (("bank_reference", "SHARED-REF-152"), ("bank_reference_status", "RECOGNIZED")))
        second = replace(first, candidate_id=f"{first.candidate_id}-second", movements=tuple(
            replace(value, amount=ExactValue("-15.99")) if value.movement_type == "cash" else value for value in first.movements))
        preview = replace(preview, items=(first, second))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(preview))
        current = preview.revision
        for item in (first, second):
            current = self.workflow.resolve_import_item(
                job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), current).revision
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertTrue(review.commit_ready, [state.blocker_message for state in review.items])
        committed = self.workflow.commit_import(CommitImport(job.import_id, current, "repeated-reference"))
        self.assertEqual(len(committed.created_event_ids), 2, "zwei Vorgänge, keine Zusammenlegung über die Referenz")
        for event_id in committed.created_event_ids:
            self.assertTrue(any("mehrfach vergeben" in notice for notice in self.workflow.get_transaction(event_id).summary.notices))

    def test_recurring_report_reference_on_different_days_books_each_month(self):
        """Nutzerbefund 14.11.: Monatliche Lastschrift 2009 trägt in jedem Finanzreport dieselbe Kennung „ID … / …“."""
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        def report_item(base, document_id, day, suffix):
            cash = next(value for value in base.movements if value.movement_type == "cash")
            return replace(base, candidate_id=f"{document_id}:recurring-{suffix}", document_id=document_id,
                           plugin_id="comdirect.finanzreport", handler_id="finanzreport", kind="CASH_BOOKING",
                           suggested_kind="CASH_BOOKING", review_status="complete_candidate", missing_fields=(), missing_codes=(),
                           warnings=(), conflicts=(), disposition="unclassified", instrument_ids=(), instrument_resolution="not_applicable",
                           movements=(replace(cash, amount=ExactValue("-12"), date=day, status="ACTUAL",
                                              account_assignment="exact_identifier"),),
                           references=(("bank_reference", "ID 100000001 / 2000001"), ("bank_reference_status", "RECOGNIZED")))

        def run(names_days, request_id):
            uploads = [self._upload(COMDIRECT_BUY + f"\nMonat {name}", name) for name, _day in names_days]
            job = self.workflow.wait(self.workflow.start_import(ImportStart(tuple(value.document.document_id for value in uploads))).job_id, 10)
            preview = self.workflow.get_import_preview(job.import_id)
            base = preview.items[0]
            items = tuple(report_item(base, upload.document.document_id, day, index)
                          for index, (upload, (_name, day)) in enumerate(zip(uploads, names_days)))
            self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=items)))
            preview = self.workflow.get_import_preview(job.import_id)
            self.assertFalse(any(item.conflicts for item in preview.items), [item.conflicts for item in preview.items])
            current = preview.revision
            for item in preview.items:
                current = self.workflow.resolve_import_item(
                    job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), current).revision
            review = self.workflow.get_import_review_state(job.import_id)
            self.assertTrue(review.commit_ready, [state.blocker_message for state in review.items])
            return self.workflow.commit_import(CommitImport(job.import_id, current, request_id))

        committed = run((("report-2009-02.pdf", date(2009, 2, 2)), ("report-2009-03.pdf", date(2009, 3, 2))), "recurring-1")
        self.assertEqual(len(committed.created_event_ids), 2, "zwei Monate, zwei Buchungen")
        # Ein späterer Monat allein wird nicht als Zweitbeleg einer früheren Monatsbuchung behandelt.
        later = run((("report-2009-04.pdf", date(2009, 4, 1)),), "recurring-2")
        self.assertEqual(len(later.created_event_ids), 1)
        self.assertEqual(later.linked_event_ids, ())

    def test_recurring_report_reference_in_separate_imports_does_not_break_commit(self):
        """Nutzerbefund 23.11.2026: Beleg für Beleg importiert – der Vormonat liegt schon mit derselben Kennung im Kontokontext."""
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        def run(name, day, request_id):
            upload = self._upload(COMDIRECT_BUY + f"\nMonat {name}", name)
            job = self.workflow.wait(self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10)
            preview = self.workflow.get_import_preview(job.import_id)
            base = preview.items[0]
            cash = next(value for value in base.movements if value.movement_type == "cash")
            item = replace(base, candidate_id=f"{upload.document.document_id}:recurring", plugin_id="comdirect.finanzreport",
                           handler_id="finanzreport", kind="CASH_BOOKING", suggested_kind="CASH_BOOKING", review_status="complete_candidate",
                           missing_fields=(), missing_codes=(), warnings=(), conflicts=(), disposition="unclassified", instrument_ids=(),
                           instrument_resolution="not_applicable",
                           movements=(replace(cash, amount=ExactValue("-17"), date=day, status="ACTUAL", account_assignment="exact_identifier"),),
                           references=(("bank_reference", "ID 300000003 / 4000004"), ("bank_reference_status", "RECOGNIZED")))
            self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
            preview = self.workflow.get_import_preview(job.import_id)
            self.assertFalse(preview.items[0].conflicts, "anderer Buchungstag ist nicht derselbe Vorgang")
            current = self.workflow.resolve_import_item(
                job.import_id, ConflictDecision(preview.items[0].candidate_id, "accept", candidate_revision=preview.items[0].revision),
                preview.revision).revision
            return self.workflow.commit_import(CommitImport(job.import_id, current, request_id))

        february = run("report-2009-02-einzeln.pdf", date(2009, 2, 2), "recurring-single-1")
        march = run("report-2009-03-einzeln.pdf", date(2009, 3, 2), "recurring-single-2")
        self.assertEqual((len(february.created_event_ids), len(march.created_event_ids)), (1, 1), "zwei Monate, zwei Buchungen")
        notices = self.workflow.get_transaction(march.created_event_ids[0]).summary.notices
        self.assertTrue(any("mehrfach vergeben" in notice for notice in notices), notices)

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_review_link_resolution_checks_the_selected_target(self, _link):
        from unittest.mock import patch
        from portman_v10.infrastructure.preview_codec import encode_preview

        uploaded = self._upload(COMDIRECT_BUY + "\nZweitbeleg-Zieltest", "selected-link-target.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        item = replace(item, review_status="complete_candidate", missing_fields=(), conflicts=(
            Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Gültiges mögliches Ziel", item.candidate_id, "valid-target"),
            Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Ungültiges mögliches Ziel", item.candidate_id, "invalid-target"),
        ))
        preview = replace(preview, items=(item,))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(preview))
        preview = self.workflow.resolve_import_item(
            job.import_id,
            ConflictDecision(item.candidate_id, "link", target_id="invalid-target", candidate_revision=item.revision),
            preview.revision,
        )

        with patch.object(self.store, "can_link_candidate", side_effect=lambda _item, target_id, _import_id: target_id == "valid-target"), \
             patch.object(self.store, "can_link_incomplete_candidate", return_value=False), \
             patch.object(self.store, "_is_released_booking_candidate", return_value=True):
            review = self.workflow.get_import_review_state(job.import_id)
            with self.assertRaises(ApplicationError):
                self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "invalid-selected-link-target"))

        state = review.items[0]
        self.assertIn("link", state.allowed_actions)
        self.assertFalse(state.resolved)
        self.assertFalse(review.commit_ready)

    def test_complement_resolves_only_covered_reason_and_rollback_restores_it(self):
        source = ("comdirect\nFinanzreport Nr. 131 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00")
        first_upload = self._upload(source, "finanzreport-completeness-first.pdf")
        first_job = self.workflow.wait(self.workflow.start_import(ImportStart((first_upload.document.document_id,))).job_id, 10)
        first_preview = self.workflow.get_import_preview(first_job.import_id)
        first_report = self.workflow.commit_import(CommitImport(first_job.import_id, first_preview.revision, "completeness-first"))
        event_id = first_report.created_event_ids[0]
        original_notices = self.workflow.get_transaction(event_id).summary.notices
        with self.store.transaction() as connection:
            connection.execute("UPDATE events SET completeness='incomplete' WHERE event_id=?", (event_id,))
            connection.execute(
                "INSERT INTO event_completeness_items(item_id,event_id,item_text,item_kind,source_import_id) VALUES(?,?,?,?,?)",
                (uuid4().hex, event_id, "Geldbewegung ist nur erwartet, noch nicht tatsächlich gebucht", "reason", first_job.import_id),
            )

        second_source = source.replace("Nr. 131", "Nr. 132")
        second_upload = self._upload(second_source, "finanzreport-completeness-complement.pdf")
        second_job = self.workflow.wait(self.workflow.start_import(ImportStart((second_upload.document.document_id,))).job_id, 10)
        second_preview = self.workflow.get_import_preview(second_job.import_id)
        item = second_preview.items[0]
        self.assertTrue(any(conflict.related_event_id == event_id for conflict in item.conflicts))
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview
        item = replace(item, references=(*item.references, ("bank_reference", "belegte-bankref-132")))
        second_preview = replace(second_preview, items=(item,))
        self.store.replace_import_preview_items(second_job.import_id, second_preview.revision, encode_preview(second_preview))
        second_preview = self.workflow.get_import_preview(second_job.import_id)
        second_preview = self.workflow.resolve_import_item(
            second_job.import_id,
            ConflictDecision(item.candidate_id, "link", target_id=event_id, candidate_revision=item.revision),
            second_preview.revision,
        )
        self.workflow.commit_import(CommitImport(second_job.import_id, second_preview.revision, "completeness-complement"))
        resolved = self.workflow.get_transaction(event_id).summary
        self.assertEqual((resolved.completeness, resolved.completeness_reasons), ("complete", ()))
        self.assertEqual(resolved.notices, tuple(value for value in original_notices if value != (
            "Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden")))

        rollback = self.workflow.preview_rollback(RollbackSelection((second_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "completeness-complement-rollback"))
        restored = self.workflow.get_transaction(event_id).summary
        self.assertEqual((restored.completeness, restored.completeness_reasons), (
            "incomplete", ("Geldbewegung ist nur erwartet, noch nicht tatsächlich gebucht",),
        ))
        self.assertEqual(restored.notices, original_notices)

    def _overwrite_report_source(self):
        return ("comdirect\nFinanzreport Nr. 171 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                "Alter Saldo 30.06.2026 100,00\n01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00\n"
                "01.07.2026 01.07.2026 Übertrag / Überweisung -20,00\nNeuer Saldo 01.07.2026 90,00")

    def test_overwrite_previous_import_removes_bookings_transfer_and_pdf_then_imports_again(self):
        """Nutzerentscheidung 12. November 2026: „Alten Import inklusive Buchungen überschreiben“."""
        from portman_v10.application.contracts import CashFlowClassificationInput

        source = self._overwrite_report_source()
        uploaded = self._upload(source, "overwrite-original.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        first = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "overwrite-first"))
        self.assertEqual(len(first.created_event_ids), 2)
        transfer_out = next(event_id for event_id in first.created_event_ids
                            if self.store.load_event(event_id).positions[0].amount.text == "-20")
        savings = self.store.save_account(AccountInput("Tagesgeld", "cash", "savings", "comdirect", "EUR"), None)
        self.store.save_event(PersistedEventInput(EventInput("manual-transfer-in", "CASH_BOOKING", date(2026, 7, 1)),
                                                  (PositionInput("manual-transfer-in-pos", savings.account_id, date(2026, 7, 1), "EUR", ExactValue("20")),)))
        self.workflow.classify_cash_flow(CashFlowClassificationInput(transfer_out, "internal_transfer",
                                                                     self.workflow.list_imports().data_revision, "manual-transfer-in"))

        again = self._upload(source, "overwrite-again.pdf")
        previous = self.workflow.find_previous_imports((again.document.document_id,))
        self.assertEqual([(value.import_id, value.status, value.event_count) for value in previous], [(job.import_id, "committed", 2)])
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.overwrite_previous_imports((again.document.document_id,), self.workflow.list_imports().data_revision - 1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

        report = self.workflow.overwrite_previous_imports((again.document.document_id,), self.workflow.list_imports().data_revision)
        self.assertEqual(report.removed_import_ids, (job.import_id,))
        self.assertEqual(set(report.removed_event_ids), set(first.created_event_ids))
        self.assertEqual(report.cleared_classification_event_ids, (transfer_out,))
        self.assertNotIn(job.import_id, {value.import_id for value in self.workflow.list_imports().items})
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events WHERE event_id IN (?,?)", first.created_event_ids).fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM cash_flow_classifications WHERE event_id='manual-transfer-in'").fetchone()[0], 0,
                             "die Gegenseite des Übertrags ist wieder nicht eingeordnet")
        finally:
            connection.close()
        self.assertEqual(self.workflow.find_previous_imports(report.document_ids), ())
        new_job = self.workflow.wait(self.workflow.start_import(ImportStart(report.document_ids)).job_id, 10)
        second = self.workflow.commit_import(CommitImport(new_job.import_id, self.workflow.get_import_preview(new_job.import_id).revision, "overwrite-second"))
        self.assertEqual(len(second.created_event_ids), 2, "Neuimport legt die Buchungen frisch an")

    def test_overwrite_precheck_reads_only_while_another_writer_holds_the_lock(self):
        """Nutzerbefund 12. November 2026: Vorabprüfung scheiterte mit „database is locked“ während eines Imports."""
        source = self._overwrite_report_source()
        uploaded = self._upload(source, "overwrite-locked.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "overwrite-locked"))
        writer = sqlite3.connect(self.root / "v10.sqlite", isolation_level=None, timeout=0.1)
        try:
            writer.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.store.overwrite_dependencies((job.import_id,)), ())
        finally:
            writer.execute("ROLLBACK")
            writer.close()

    def test_overwrite_discards_open_preview_of_the_same_document(self):
        source = self._overwrite_report_source()
        uploaded = self._upload(source, "overwrite-open-preview.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        self.assertEqual([value.status for value in self.workflow.find_previous_imports((uploaded.document.document_id,))], ["preview"])
        report = self.workflow.overwrite_previous_imports((uploaded.document.document_id,), self.workflow.list_imports().data_revision)
        self.assertEqual((report.removed_import_ids, report.removed_event_ids), ((job.import_id,), ()))
        self.assertEqual(self.workflow.find_previous_imports(report.document_ids), ())

    def test_overwrite_is_refused_without_change_when_another_import_complements_the_booking(self):
        purchase_upload, purchase_job, purchase_preview = self._ready_preview(COMDIRECT_BUY, "overwrite-purchase.pdf")
        self.workflow.commit_import(CommitImport(purchase_job.import_id, purchase_preview.revision, "overwrite-purchase"))
        report_source = ("comdirect\nFinanzreport Nr. 172 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Wertpapierkauf -126,50\nNeuer Saldo 01.07.2026 373,50")
        report_upload = self._upload(report_source, "overwrite-report-complement.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        item = next(value for value in report_preview.items if value.movements)
        target = next(value.related_event_id for value in item.conflicts if value.related_event_id)
        report_preview = self.workflow.resolve_import_item(report_job.import_id,
                                                           ConflictDecision(item.candidate_id, "link", target_id=target, candidate_revision=item.revision),
                                                           report_preview.revision)
        self.workflow.commit_import(CommitImport(report_job.import_id, report_preview.revision, "overwrite-report-complement"))
        revision = self.workflow.list_imports().data_revision
        with self.assertRaises(ApplicationError) as refused:
            self.workflow.overwrite_previous_imports((purchase_upload.document.document_id,), revision)
        self.assertEqual(refused.exception.code, ErrorCode.DEPENDENCY_CONFLICT)
        self.assertIn("nichts wurde verändert", refused.exception.message)
        self.assertEqual(self.workflow.list_imports().data_revision, revision)
        self.assertEqual(len(self.workflow.find_previous_imports((purchase_upload.document.document_id,))), 1)

    def test_reimporting_the_same_finanzreport_needs_no_decision_and_changes_nothing(self):
        """Nutzerbefund 12. November 2026: erneuter Import 2024 blieb mit „Zielentscheidung erforderlich“ hängen."""
        source = ("comdirect\nFinanzreport Nr. 170 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "Alter Saldo 30.06.2026 100,00\n01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00\n"
                  "01.07.2026 01.07.2026 Kartenzahlung Supermarkt -2,50\nNeuer Saldo 01.07.2026 107,50")
        self.store.record_opening(OpeningBalanceInput("reimport-opening", self.cash.account_id, date(2026, 6, 30), currency="EUR", amount=ExactValue("100")))
        uploaded = self._upload(source, "reimport-original.pdf")
        first_job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        first = self.workflow.commit_import(CommitImport(first_job.import_id, self.workflow.get_import_preview(first_job.import_id).revision, "reimport-first"))
        self.assertEqual(len(first.created_event_ids), 2)

        def counts():
            connection = self.store.connect()
            try:
                return tuple(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                             for table in ("events", "positions", "event_documents"))
            finally:
                connection.close()
        before = counts()
        again = self._upload(source, "reimport-renamed.pdf")
        self.assertTrue(again.identical_content_already_stored)
        second_job = self.workflow.wait(self.workflow.start_import(ImportStart((again.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(second_job.import_id)
        review = self.workflow.get_import_review_state(second_job.import_id)
        self.assertTrue(review.commit_ready, [(state.blocker_code, state.blocker_message) for state in review.items])
        self.assertEqual({(state.automatic_action, state.automatic_target_id) for state in review.items if state.automatic_action},
                         {("link", event_id) for event_id in first.created_event_ids})
        second = self.workflow.commit_import(CommitImport(second_job.import_id, preview.revision, "reimport-second"))
        self.assertEqual((second.created_event_ids, set(second.linked_event_ids)), ((), set(first.created_event_ids)))
        self.assertEqual(counts(), before, "erneuter Import verändert keine Buchung, Position oder Belegverknüpfung")
        self.assertEqual(self.workflow.get_overview(date(2026, 7, 1), (self.cash.account_id,)).lines[0].value.text, "107.5")

    def test_finanzreport_cash_rows_without_match_are_created_automatically_and_reimport_links_each_row(self):
        source = "comdirect\nFinanzreport Nr. 124 per 01.07.2026\nGirokonto DE00000000000000000001\nAlter Saldo 01.06.2026 100,00\n01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00\n01.07.2026 01.07.2026 Kartenzahlung Supermarkt Lebensmittel Einkauf -2,50\nNeuer Saldo 01.07.2026 107,50"
        self.store.record_opening(OpeningBalanceInput("finanzreport-opening", self.cash.account_id, date(2026, 6, 30), currency="EUR", amount=ExactValue("100")))
        uploaded = self._upload(source, "finanzreport-explicit-acceptance.pdf")
        first_job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(first_job.import_id)
        self.assertEqual(len(preview.items), 2)
        self.assertTrue(all(item.review_status == "needs_review" for item in preview.items))
        self.assertTrue(all(item.missing_fields == (
            "Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden",
        ) for item in preview.items))
        review = self.workflow.get_import_review_state(first_job.import_id)
        self.assertTrue(review.commit_ready)
        self.assertTrue(all(state.automatic_action == "create" for state in review.items))
        self.assertTrue(all(state.automatic_target_id is None for state in review.items))
        first_report = self.workflow.commit_import(CommitImport(first_job.import_id, preview.revision, "finanzreport-first"))
        self.assertEqual(len(first_report.created_event_ids), 2)
        rollback_preview = self.workflow.preview_rollback(RollbackSelection(import_ids=(first_job.import_id,)))
        self.assertEqual(set(rollback_preview.affected_event_ids), set(first_report.created_event_ids))
        search_result = self.store.search_transactions(Search(text="Supermarkt"))
        self.assertEqual(len(search_result.items), 1)
        self.assertEqual(search_result.items[0].description, "01.07.2026 01.07.2026 Kartenzahlung Supermarkt Lebensmittel Einkauf -2,50")
        self.assertEqual(self.store.search_transactions(Search(text="Lebensmittel")).items[0].event_id, search_result.items[0].event_id)
        detail = self.store.get_transaction(search_result.items[0].event_id)
        self.assertEqual(detail.summary.description, search_result.items[0].description)
        self.assertEqual(detail.source_document_ids, (uploaded.document.document_id,))
        self.assertNotIn("Neuer Saldo", detail.summary.description)
        overview = self.store.get_overview(date(2026, 7, 1), (self.cash.account_id,))
        self.assertEqual(overview.lines[0].value.text, "107.5")

        overlapping_source = "comdirect\nFinanzreport Nr. 125 per 01.07.2026\nGirokonto DE00000000000000000001\n01.07.2026 01.07.2026 Habenzinsen Tagesgeld Zinsgutschrift +10,00"
        overlapping_upload = self._upload(overlapping_source, "finanzreport-overlap.pdf")
        overlapping_job = self.workflow.wait(self.workflow.start_import(ImportStart((overlapping_upload.document.document_id,))).job_id, 10)
        overlapping_preview = self.workflow.get_import_preview(overlapping_job.import_id)
        overlapping_item = overlapping_preview.items[0]
        self.assertEqual(overlapping_item.disposition, "conflict")
        duplicate_event_id = overlapping_item.conflicts[0].related_event_id
        self.assertIn(duplicate_event_id, first_report.created_event_ids)
        overlap_review = self.workflow.get_import_review_state(overlapping_job.import_id)
        overlap_state, = overlap_review.items
        self.assertEqual((overlap_state.automatic_action, overlap_state.automatic_target_id), ("link", duplicate_event_id),
                         (overlapping_item.missing_codes, overlapping_item.warnings, overlapping_item.conflicts,
                          overlap_state.blocker_code, overlap_state.blocker_message))
        self.assertTrue(overlap_review.commit_ready)
        linked_report = self.workflow.commit_import(CommitImport(overlapping_job.import_id, overlapping_preview.revision, "finanzreport-overlap-link"))
        self.assertEqual(linked_report.created_event_ids, ())
        self.assertEqual(linked_report.linked_event_ids, (duplicate_event_id,))
        self.assertEqual(self.store.get_overview(date(2026, 7, 1), (self.cash.account_id,)).lines[0].value.text, "107.5")

        source_bytes = self.workflow.get_document(uploaded.document.document_id).content
        repeated_upload = self.workflow.upload_document(DocumentUpload(uploaded.document.name, source_bytes))
        self.assertTrue(repeated_upload.identical_content_already_stored)
        second_job = self.workflow.wait(self.workflow.start_import(ImportStart((repeated_upload.document.document_id,))).job_id, 10)
        repeated_preview = self.workflow.get_import_preview(second_job.import_id)
        self.assertEqual(len(repeated_preview.items), 2)
        for item in repeated_preview.items:
            target = next(value.related_event_id for value in item.conflicts if value.related_event_id)
            repeated_preview = self.workflow.resolve_import_item(
                second_job.import_id,
                ConflictDecision(item.candidate_id, "link", target_id=target, candidate_revision=item.revision),
                repeated_preview.revision,
            )
        repeated_report = self.workflow.commit_import(CommitImport(second_job.import_id, repeated_preview.revision, "finanzreport-replay"))
        self.assertEqual(len(repeated_report.created_event_ids), 0)
        self.assertEqual(len(repeated_report.linked_event_ids), 2)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events WHERE kind='CASH_BOOKING'").fetchone()[0], 2)
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM positions p JOIN events e ON e.event_id=p.event_id WHERE p.account_id=? AND e.kind='CASH_BOOKING'",
                (self.cash.account_id,),
            ).fetchone()[0], 2)
        finally:
            connection.close()

    def test_finanzreport_links_as_second_evidence_to_existing_purchase_and_each_import_rolls_back(self):
        purchase_upload, purchase_job, purchase_preview = self._ready_preview(COMDIRECT_BUY, "purchase-primary.pdf")
        purchase_report = self.workflow.commit_import(CommitImport(purchase_job.import_id, purchase_preview.revision, "purchase-primary-commit"))
        event_id = purchase_report.created_event_ids[0]
        report_source = ("comdirect\nFinanzreport Nr. 130 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Wertpapierkauf -126,50\n"
                         "Neuer Saldo 01.07.2026 373,50")
        report_upload = self._upload(report_source, "purchase-second-evidence.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(report_job.import_id)
        item = next(value for value in preview.items if value.movements)
        targets = {conflict.related_event_id for conflict in item.conflicts if conflict.related_event_id}
        self.assertEqual(item.disposition, "conflict")
        self.assertEqual(targets, {event_id})
        self.workflow.resolve_import_item(report_job.import_id,
                                          ConflictDecision(item.candidate_id, "link", target_id=event_id, candidate_revision=item.revision),
                                          preview.revision)
        linked_preview = self.workflow.get_import_preview(report_job.import_id)
        linked = self.workflow.commit_import(CommitImport(report_job.import_id, linked_preview.revision, "purchase-report-link"))
        self.assertEqual(linked.created_event_ids, ())
        self.assertEqual(linked.linked_event_ids, (event_id,))
        self.assertEqual(len(self.store.load_event(event_id).positions), 2)
        self.assertEqual(set(self.store.load_event(event_id).document_ids), {purchase_upload.document.document_id, report_upload.document.document_id})

        rollback_report = self.workflow.preview_rollback(RollbackSelection((report_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback_report.plan_id, rollback_report.revision, "rollback-report-evidence"))
        self.assertEqual(self.store.load_event(event_id).document_ids, (purchase_upload.document.document_id,))
        rollback_purchase = self.workflow.preview_rollback(RollbackSelection((purchase_job.import_id,)))
        removed = self.workflow.execute_rollback(ExecuteRollback(rollback_purchase.plan_id, rollback_purchase.revision, "rollback-purchase-primary"))
        self.assertEqual(removed.removed_event_ids, (event_id,))

    def test_finanzreport_first_then_purchase_adds_missing_quantity_to_same_event(self):
        report_source = ("comdirect\nFinanzreport Nr. 131 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Wertpapierkauf -126,50\n"
                         "Neuer Saldo 01.07.2026 373,50")
        report_upload = self._upload(report_source, "purchase-report-primary.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report_item = next(value for value in report_preview.items if value.movements)
        self.workflow.resolve_import_item(report_job.import_id,
                                          ConflictDecision(report_item.candidate_id, "accept_unmatched", candidate_revision=report_item.revision),
                                          report_preview.revision)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report = self.workflow.commit_import(CommitImport(report_job.import_id, report_preview.revision, "report-primary-commit"))
        event_id = report.created_event_ids[0]
        revision = self.store.check_integrity().data_revision
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "external_outflow", revision))

        purchase_upload = self._upload(COMDIRECT_BUY, "purchase-second-evidence.pdf")
        purchase_job = self.workflow.wait(self.workflow.start_import(ImportStart((purchase_upload.document.document_id,))).job_id, 10)
        purchase_preview = self.workflow.get_import_preview(purchase_job.import_id)
        purchase_item = next(value for value in purchase_preview.items if value.movements)
        self.assertEqual(purchase_item.disposition, "conflict")
        self.assertIn(event_id, {conflict.related_event_id for conflict in purchase_item.conflicts})
        self.assertEqual(self.store.preview_auto_action(purchase_item), ("link", event_id))
        review_state = self.workflow.get_import_review_state(purchase_job.import_id)
        self.assertEqual((review_state.items[0].automatic_action, review_state.items[0].automatic_target_id),
                         ("link", event_id))
        linked = self.workflow.commit_import(CommitImport(purchase_job.import_id, purchase_preview.revision, "purchase-report-primary-link"))
        self.assertEqual(linked.linked_event_ids, (event_id,))
        stored = self.store.load_event(event_id)
        self.assertEqual(stored.event.kind, "BUY")
        self.assertEqual(len(stored.positions), 2)
        self.assertEqual(set(stored.document_ids), {purchase_upload.document.document_id, report_upload.document.document_id})
        connection = self.store.connect()
        try:
            self.assertEqual(tuple(connection.execute(
                "SELECT classification,source_kind FROM cash_flow_classifications WHERE event_id=? ORDER BY source_kind", (event_id,)
            ).fetchone()), ("external_outflow", "manual"))
        finally:
            connection.close()

        rollback_purchase = self.workflow.preview_rollback(RollbackSelection((purchase_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback_purchase.plan_id, rollback_purchase.revision, "rollback-purchase-evidence"))
        self.assertEqual(len(self.store.load_event(event_id).positions), 1)
        self.assertEqual(self.store.load_event(event_id).event.kind, "CASH_BOOKING")
        self.assertEqual(self.store.load_event(event_id).document_ids, (report_upload.document.document_id,))
        rollback_report = self.workflow.preview_rollback(RollbackSelection((report_job.import_id,)))
        retained = self.workflow.execute_rollback(ExecuteRollback(rollback_report.plan_id, rollback_report.revision, "rollback-report-primary"))
        self.assertEqual(retained.retained_event_ids, (event_id,))
        self.assertEqual(len(self.store.load_event(event_id).positions), 1)
        self.assertEqual(self.workflow.get_transaction(event_id).summary.cash_flow_classification, "external_outflow")

    def test_purchase_complement_counts_quantity_from_report_booking_date_and_keeps_trade_date_for_lot(self):
        # Der Bankbestand folgt dem Buchungstag der Reportbuchung; Anschaffungsdatum bleibt der Handelstag.
        report_source = ("comdirect\nFinanzreport Nr. 132 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Wertpapierkauf -126,50\n"
                         "Neuer Saldo 01.07.2026 373,50")
        report_upload = self._upload(report_source, "booking-date-report.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report_item = next(value for value in report_preview.items if value.movements)
        self.workflow.resolve_import_item(report_job.import_id,
                                          ConflictDecision(report_item.candidate_id, "accept_unmatched", candidate_revision=report_item.revision),
                                          report_preview.revision)
        report = self.workflow.commit_import(CommitImport(report_job.import_id, self.workflow.get_import_preview(report_job.import_id).revision,
                                                          "booking-date-report"))
        event_id = report.created_event_ids[0]

        purchase_source = COMDIRECT_BUY.replace("Wertpapierkauf\n", "Wertpapierkauf\nGeschäftstag : 29.06.2026\n")
        purchase_upload = self._upload(purchase_source, "booking-date-purchase.pdf")
        purchase_job = self.workflow.wait(self.workflow.start_import(ImportStart((purchase_upload.document.document_id,))).job_id, 10)
        purchase_preview = self.workflow.get_import_preview(purchase_job.import_id)
        linked = self.workflow.commit_import(CommitImport(purchase_job.import_id, purchase_preview.revision, "booking-date-purchase"))
        self.assertEqual(linked.linked_event_ids, (event_id,))
        quantity = next(position for position in self.store.load_event(event_id).positions if position.instrument_id)
        self.assertEqual(quantity.effective_date, date(2026, 7, 1))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT acquired_on FROM acquisition_lots WHERE origin_position_id=?",
                                                (quantity.position_id,)).fetchone()[0], "2026-06-29")
        finally:
            connection.close()

    def test_migration_moves_legacy_complement_quantity_to_report_booking_date(self):
        """Nutzerbefund 1. Dezember 2026: Vor der Regel vom 29. November erhielt die Stückposition einer Abrechnung an
        einer Reportbuchung die Valuta. Liegt ein Depotreport dazwischen, zählt der Folgebestand die Stücke doppelt.
        Migration 0061 setzt sie wie der heutige Import auf den Buchungstag der Reportbuchung und baut den Index neu."""
        report_source = ("comdirect\nFinanzreport Nr. 133 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Wertpapierkauf -126,50\n"
                         "Neuer Saldo 01.07.2026 373,50")
        report_upload = self._upload(report_source, "legacy-date-report.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report_item = next(value for value in report_preview.items if value.movements)
        self.workflow.resolve_import_item(report_job.import_id,
                                          ConflictDecision(report_item.candidate_id, "accept_unmatched", candidate_revision=report_item.revision),
                                          report_preview.revision)
        event_id = self.workflow.commit_import(CommitImport(report_job.import_id, self.workflow.get_import_preview(report_job.import_id).revision,
                                                            "legacy-date-report")).created_event_ids[0]
        purchase_upload = self._upload(COMDIRECT_BUY.replace("Wertpapierkauf\n", "Wertpapierkauf\nGeschäftstag : 29.06.2026\n"),
                                       "legacy-date-purchase.pdf")
        purchase_job = self.workflow.wait(self.workflow.start_import(ImportStart((purchase_upload.document.document_id,))).job_id, 10)
        self.workflow.commit_import(CommitImport(purchase_job.import_id, self.workflow.get_import_preview(purchase_job.import_id).revision,
                                                 "legacy-date-purchase"))
        quantity = next(position for position in self.store.load_event(event_id).positions if position.instrument_id)
        field = f"position:{quantity.position_id}"
        # Altstand wie vor dem 29. November: Stückposition und ihr Positionsbeitrag tragen die Valuta 3. Juli.
        connection = self.store.connect()
        try:
            with connection:
                connection.execute("UPDATE positions SET effective_date='2026-07-03' WHERE position_id=?", (quantity.position_id,))
                connection.execute("UPDATE import_contributions SET value_text=replace(value_text,'2026-07-01','2026-07-03') "
                                   "WHERE field_name=? AND action='create'", (field,))
                connection.execute("DELETE FROM schema_migrations WHERE name LIKE '0061_%'")
                revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
                SQLiteStore._rebuild_balance_index(connection, revision)
            self.assertEqual([row[0] for row in connection.execute(
                "SELECT as_of FROM balance_index WHERE account_id=? AND asset_key=?",
                (self.depot.account_id, f"INSTRUMENT:{quantity.instrument_id}"))], ["2026-07-03"])
        finally:
            connection.close()

        self.assertEqual(self.store.migrate(), ("0061_complement_quantity_report_booking_date.sql",))
        repaired = next(position for position in self.store.load_event(event_id).positions if position.instrument_id)
        self.assertEqual((repaired.position_id, repaired.effective_date), (quantity.position_id, date(2026, 7, 1)))
        connection = self.store.connect()
        try:
            value_text = connection.execute("SELECT value_text FROM import_contributions WHERE field_name=? AND action='create'",
                                            (field,)).fetchone()[0]
            acquired_on = connection.execute("SELECT acquired_on FROM acquisition_lots WHERE origin_position_id=?",
                                             (quantity.position_id,)).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(json.loads(value_text)["effective_date"], "2026-07-01")
        self.assertEqual(acquired_on, "2026-06-29", "Anschaffungsdatum der Tranche bleibt der Handelstag")
        # Index neu aufgebaut: Bestand zählt ab dem Buchungstag, nicht erst ab der Valuta.
        connection = self.store.connect()
        try:
            index_days = [row[0] for row in connection.execute(
                "SELECT as_of FROM balance_index WHERE account_id=? AND asset_key=? ORDER BY as_of",
                (self.depot.account_id, f"INSTRUMENT:{quantity.instrument_id}"))]
            revisions = {row[0] for row in connection.execute("SELECT DISTINCT data_revision FROM balance_index")}
            current_revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(index_days, ["2026-07-01"])
        self.assertEqual(revisions, {current_revision})
        self.assertEqual(self.store.migrate(), (), "einmalig")

    def test_report_first_purchase_complement_preserves_conflicting_text_and_records_notice(self):
        from dataclasses import replace
        from portman_v10.infrastructure.preview_codec import encode_preview

        report_source = ("comdirect\nFinanzreport Nr. 141 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Wertpapierkauf -126,50\n"
                         "Neuer Saldo 01.07.2026 373,50")
        report_upload = self._upload(report_source, "purchase-text-report-first.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report_item = next(value for value in report_preview.items if value.movements)
        self.workflow.resolve_import_item(report_job.import_id,
                                          ConflictDecision(report_item.candidate_id, "accept_unmatched", candidate_revision=report_item.revision),
                                          report_preview.revision)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report_commit = self.workflow.commit_import(CommitImport(report_job.import_id, report_preview.revision,
                                                                 "purchase-text-report-primary"))
        event_id = report_commit.created_event_ids[0]
        connection = self.store.connect()
        try:
            connection.execute("UPDATE events SET purpose='Bankreport-Buchungstext' WHERE event_id=?", (event_id,))
        finally:
            connection.close()

        purchase_upload = self._upload(COMDIRECT_BUY, "purchase-text-second-evidence.pdf")
        purchase_job = self.workflow.wait(self.workflow.start_import(ImportStart((purchase_upload.document.document_id,))).job_id, 10)
        purchase_preview = self.workflow.get_import_preview(purchase_job.import_id)
        item = purchase_preview.items[0]
        self.assertIn(event_id, {value.related_event_id for value in item.conflicts})
        candidate = replace(item, purpose="Abrechnungstext", purpose_evidence_ids=("purchase-purpose-evidence",),
                            source_evidence=(*item.source_evidence,
                                             PreviewEvidence("purchase-purpose-evidence", 1, "purpose", "Abrechnungstext", "Seite 1")))
        self.store.replace_import_preview_items(purchase_job.import_id, purchase_preview.revision,
                                                encode_preview(replace(purchase_preview, items=(candidate,))))
        purchase_preview = self.workflow.get_import_preview(purchase_job.import_id)
        review = self.workflow.get_import_review_state(purchase_job.import_id)
        self.assertIn("link", review.items[0].allowed_actions)
        self.workflow.resolve_import_item(purchase_job.import_id,
                                          ConflictDecision(candidate.candidate_id, "link", target_id=event_id,
                                                           candidate_revision=candidate.revision),
                                          purchase_preview.revision)
        purchase_preview = self.workflow.get_import_preview(purchase_job.import_id)
        linked = self.workflow.commit_import(CommitImport(purchase_job.import_id, purchase_preview.revision,
                                                         "purchase-text-second-evidence"))
        self.assertEqual(linked.linked_event_ids, (event_id,))
        self.assertEqual(self.store.load_event(event_id).event.purpose, "Bankreport-Buchungstext")
        notices = self.workflow.get_transaction(event_id).summary.notices
        self.assertIn("Ergänzungsbeleg enthält eine abweichende Angabe für purpose; die vorhandene Buchungsangabe bleibt erhalten.", notices)
        self.assertEqual(len(self.store.search_transactions(Search()).items), 1)

        rollback = self.workflow.preview_rollback(RollbackSelection((purchase_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "purchase-text-complement-rollback"))
        self.assertEqual(self.store.load_event(event_id).event.purpose, "Bankreport-Buchungstext")
        self.assertNotIn("Ergänzungsbeleg enthält eine abweichende Angabe für purpose; die vorhandene Buchungsangabe bleibt erhalten.",
                         self.workflow.get_transaction(event_id).summary.notices)

    def test_report_first_purchase_amount_mismatch_links_without_second_cash_booking(self):
        report_source = ("comdirect\nFinanzreport Nr. 142 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Wertpapierkauf -126,50\n"
                         "Neuer Saldo 01.07.2026 373,50")
        report_upload = self._upload(report_source, "purchase-amount-report-first.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report_item = next(value for value in report_preview.items if value.movements)
        self.workflow.resolve_import_item(report_job.import_id,
                                          ConflictDecision(report_item.candidate_id, "accept_unmatched", candidate_revision=report_item.revision),
                                          report_preview.revision)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        event_id = self.workflow.commit_import(CommitImport(report_job.import_id, report_preview.revision,
                                                           "purchase-amount-report-primary")).created_event_ids[0]

        source = COMDIRECT_BUY.replace("Zu Ihren Lasten EUR 126,50", "Zu Ihren Lasten EUR 125,50")
        purchase_upload = self._upload(source, "purchase-amount-second-evidence.pdf")
        purchase_job = self.workflow.wait(self.workflow.start_import(ImportStart((purchase_upload.document.document_id,))).job_id, 10)
        purchase_preview = self.workflow.get_import_preview(purchase_job.import_id)
        candidate = purchase_preview.items[0]
        conflicts = tuple(value for value in candidate.conflicts if value.related_event_id == event_id)
        self.assertEqual(len(conflicts), 1, f"movements={candidate.movements!r}; target={self.store.load_event(event_id).positions!r}; conflicts={candidate.conflicts!r}")
        self.assertIn("abweichendem Betrag", conflicts[0].message)
        review = self.workflow.get_import_review_state(purchase_job.import_id)
        self.assertIn("link", review.items[0].allowed_actions)
        self.workflow.resolve_import_item(purchase_job.import_id,
                                          ConflictDecision(candidate.candidate_id, "link", target_id=event_id,
                                                           candidate_revision=candidate.revision),
                                          purchase_preview.revision)
        purchase_preview = self.workflow.get_import_preview(purchase_job.import_id)
        linked = self.workflow.commit_import(CommitImport(purchase_job.import_id, purchase_preview.revision,
                                                         "purchase-amount-second-evidence"))
        self.assertEqual(linked.linked_event_ids, (event_id,))
        positions = self.store.load_event(event_id).positions
        self.assertEqual(len(positions), 2)
        cash = next(position for position in positions if position.amount is not None)
        quantity = next(position for position in positions if position.quantity is not None)
        self.assertEqual((cash.amount.text, quantity.quantity.text), ("-126.5", "0.125"))
        self.assertIn("Ergänzungsbeleg nennt für dieselbe Geldbewegung einen abweichenden Betrag; der vorhandene Buchungsbetrag bleibt erhalten.",
                      self.workflow.get_transaction(event_id).summary.notices)
        self.assertEqual(len(self.store.search_transactions(Search()).items), 1)

        rollback = self.workflow.preview_rollback(RollbackSelection((purchase_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "purchase-amount-complement-rollback"))
        self.assertEqual(len(self.store.load_event(event_id).positions), 1)
        self.assertNotIn("Ergänzungsbeleg nennt für dieselbe Geldbewegung einen abweichenden Betrag; der vorhandene Buchungsbetrag bleibt erhalten.",
                         self.workflow.get_transaction(event_id).summary.notices)

    def test_unrelated_report_row_on_purchase_day_is_not_an_amount_mismatch(self):
        """Übertrag oder Entgelt am Tag einer Kaufabrechnung ist eine eigene Buchung, kein abweichender Kaufbetrag."""
        _purchase_upload, purchase_job, purchase_preview = self._ready_preview(name="purchase-day-other-row.pdf")
        event_id = self.workflow.commit_import(CommitImport(purchase_job.import_id, purchase_preview.revision,
                                                           "purchase-day-other-row")).created_event_ids[0]
        report_source = ("comdirect\nFinanzreport Nr. 144 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Übertrag / Überweisung -200,00\n"
                         "01.07.2026 01.07.2026 Verwahrentgelt Gold-ETC -0,03\n"
                         "Neuer Saldo 01.07.2026 299,97")
        report_upload = self._upload(report_source, "purchase-day-other-rows.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        items = [value for value in self.workflow.get_import_preview(report_job.import_id).items if value.movements]
        self.assertEqual(len(items), 2)
        for item in items:
            self.assertEqual([value for value in item.conflicts if value.related_event_id == event_id], [],
                             f"{item.original_text!r} darf nicht gegen den Kauf gemeldet werden")
            self.assertIn("FINANZREPORT_NO_MATCH", {warning.code for warning in item.warnings})

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_purchase_first_report_amount_mismatch_requires_link_and_keeps_trade_amount(self, _link):
        _purchase_upload, purchase_job, purchase_preview = self._ready_preview(name="purchase-amount-trade-first.pdf")
        purchase_commit = self.workflow.commit_import(CommitImport(purchase_job.import_id, purchase_preview.revision,
                                                                   "purchase-amount-trade-primary"))
        event_id = purchase_commit.created_event_ids[0]
        report_source = ("comdirect\nFinanzreport Nr. 143 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Wertpapierkauf -125,50\n"
                         "Neuer Saldo 01.07.2026 374,50")
        report_upload = self._upload(report_source, "purchase-amount-report-second.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        candidate = next(value for value in report_preview.items if value.movements)
        conflicts = tuple(value for value in candidate.conflicts if value.related_event_id == event_id)
        self.assertEqual(len(conflicts), 1)
        self.assertIn("abweichendem Betrag", conflicts[0].message)
        review = self.workflow.get_import_review_state(report_job.import_id)
        self.assertIsNone(review.items[0].automatic_action)
        self.assertIn("link", review.items[0].allowed_actions)
        self.assertNotIn("accept", review.items[0].allowed_actions)
        self.assertNotIn("accept_unmatched", review.items[0].allowed_actions)
        self.assertFalse(review.commit_ready)
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(report_job.import_id, report_preview.revision,
                                                     "purchase-amount-report-unresolved"))
        self.workflow.resolve_import_item(report_job.import_id,
                                          ConflictDecision(candidate.candidate_id, "link", target_id=event_id,
                                                           candidate_revision=candidate.revision),
                                          report_preview.revision)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        self.assertTrue(self.workflow.get_import_review_state(report_job.import_id).commit_ready)
        linked = self.workflow.commit_import(CommitImport(report_job.import_id, report_preview.revision,
                                                         "purchase-amount-report-second"))
        self.assertEqual(linked.linked_event_ids, (event_id,))
        positions = self.store.load_event(event_id).positions
        self.assertEqual(len(positions), 2)
        cash = next(position for position in positions if position.amount is not None)
        self.assertEqual(cash.amount.text, "-126.5")
        self.assertIn("Ergänzungsbeleg nennt für dieselbe Geldbewegung einen abweichenden Betrag; der vorhandene Buchungsbetrag bleibt erhalten.",
                      self.workflow.get_transaction(event_id).summary.notices)
        self.assertEqual(len(self.store.search_transactions(Search()).items), 1)

    def test_open_income_document_ignores_equal_amount_report_row_of_other_security(self):
        """Nutzerbefund 13. November 2026: Ertragsgutschrift A0D8QZ (10,68 vor Steuern) hing an der Reportzeile A0H074 (+10,68 netto,
        gleicher Tag). Nennt der Reporttext ein anderes Wertpapier, ist der Betragstreffer kein Zweitbeleg; die Zeile mit eigenem
        Wertpapier und Bruttobetrag im Text ist das Ziel."""
        from portman_v10.infrastructure.sqlite_store import _income_text_contradicts

        source = ("comdirect\nAbrechnung Ertragsgutschrift\nWertpapier-Bezeichnung WPKNR/ISIN\nFonds 847451 DE0008474511\n"
                  "Zinsgutschrift EUR 10,68\nZu Ihren Gunsten EUR 10,68\nIBAN DE00000000000000000001\nValuta 01.07.2026")
        uploaded = self._upload(source, "income-other-security.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        parked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "income-other"))
        self.assertEqual(len(parked.parked_assignment_ids), 1)
        item = self.workflow.get_import_preview(job.import_id).items[0]
        foreign = "ERTRAEGNISGUTSCHRIFT DEPOTBESTAND: 26,122 FREMDFONDS A0H074 EUR 0,501205 Abr.Betrag Brutto 13,09 EUR Steuerabzug 2,41- EUR +10,68"
        self.assertTrue(_income_text_contradicts(foreign, item))
        self.assertFalse(_income_text_contradicts(foreign.replace("A0H074", "847451"), item), "eigene WKN")
        self.assertFalse(_income_text_contradicts("Habenzinsen +10,68", item), "Text ohne Wertpapier ist kein Gegenbeweis")

        self._report(170, "30.06.2026", "100,00",
                     ["01.07.2026 01.07.2026 Kupon " + foreign,
                      "01.07.2026 01.07.2026 Kupon ERTRAEGNISGUTSCHRIFT DEPOTBESTAND: 101,307 FONDS 847451 EUR 0,105438 "
                      "Abr.Betrag Brutto 10,68 EUR Steuerabzug 1,97- EUR +8,71"], "01.07.2026", "119,39", "income-other-report.pdf")
        assigned, = self.workflow.list_document_assignments("assigned").items
        target = self.store.load_event(assigned.assigned_event_id)
        self.assertIn("847451", target.event.original_text)
        self.assertEqual({position.amount.text for position in target.positions if position.amount}, {"8.71"})

    def test_unreferenced_comdirect_income_review_create_matches_automatic_commit(self):
        """V10-117: Ertragsgutschrift ohne Reportzeile erzeugt keine Buchung, sondern einen offenen Beleg."""
        source = ("comdirect\nAbrechnung Ertragsgutschrift\nZinsgutschrift EUR 5,00\n"
                  "Zu Ihren Gunsten EUR 5,00\nIBAN DE00000000000000000001\nValuta 01.07.2026")
        uploaded = self._upload(source, "unreferenced-income-auto.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        state = self.workflow.get_import_review_state(job.import_id)

        self.assertTrue(state.commit_ready)
        self.assertEqual((state.items[0].automatic_action, state.items[0].automatic_target_id), ("park", None))
        self.assertIn("park", state.items[0].allowed_actions)
        self.assertFalse(state.items[0].bulk_acceptable)
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "unreferenced-income-auto"))

        self.assertEqual((committed.created_event_ids, committed.linked_event_ids), ((), ()))
        self.assertEqual(len(committed.parked_assignment_ids), 1)
        self.assertEqual(self.workflow.search_transactions(Search()).items, ())
        page = self.workflow.list_document_assignments()
        self.assertEqual([(value.kind, value.status, value.amount.text, value.currency, value.account_id, value.suggestions)
                          for value in page.items],
                         [("DIVIDEND", "open", "5", "EUR", self.cash.account_id, ())])
        self.assertEqual(page.items[0].document_id, uploaded.document.document_id)
        replayed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "unreferenced-income-auto"))
        self.assertEqual(replayed.parked_assignment_ids, committed.parked_assignment_ids)

    def test_parked_purchase_is_assigned_to_a_later_report_booking_and_rollback_cleans_up(self):
        """V10-117: Kaufabrechnung zuerst offen, Reportzeile danach gebucht, Zuordnung im Fenster ergänzt Stück und Beleg."""
        from portman_v10.application.contracts import DismissDocumentAssignment

        uploaded = self._upload(COMDIRECT_BUY, "parked-purchase.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        parked = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "parked-purchase"))
        self.assertEqual((parked.created_event_ids, len(parked.parked_assignment_ids)), ((), 1))
        assignment_id, = parked.parked_assignment_ids
        self.assertEqual(self.workflow.list_document_assignments().items[0].suggestions, ())

        report_source = ("comdirect\nFinanzreport Nr. 150 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Wertpapierkauf -126,50\n"
                         "Neuer Saldo 01.07.2026 373,50")
        report_upload = self._upload(report_source, "parked-purchase-report.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report_item = next(value for value in report_preview.items if value.movements)
        self.workflow.resolve_import_item(report_job.import_id,
                                          ConflictDecision(report_item.candidate_id, "accept_unmatched", candidate_revision=report_item.revision),
                                          report_preview.revision)
        booked = self.workflow.commit_import(CommitImport(report_job.import_id, self.workflow.get_import_preview(report_job.import_id).revision,
                                                          "parked-purchase-report"))
        event_id, = booked.created_event_ids
        # Exakter Treffer: Die Reportbuchung holt den offenen Beleg automatisch als Zweitbeleg (Automatik bleibt beim Import).
        self.assertEqual(booked.linked_event_ids, (event_id,))
        self.assertEqual(self.workflow.list_document_assignments().items, ())
        assigned, = self.workflow.list_document_assignments("assigned").items
        self.assertEqual((assigned.assignment_id, assigned.assigned_event_id, assigned.revision), (assignment_id, event_id, 2))
        self.assertIn("Automatisch zugeordnet: offener Beleg passt exakt zur neuen Reportbuchung.",
                      self.workflow.get_transaction(event_id).summary.notices)
        event = self.store.load_event(event_id)
        self.assertEqual(event.event.kind, "BUY")
        self.assertEqual(len(event.positions), 2, "Stückposition der Abrechnung ergänzt die Reportbuchung")
        self.assertEqual(set(event.document_ids), {uploaded.document.document_id, report_upload.document.document_id})
        with self.assertRaises(ApplicationError):
            self.workflow.dismiss_document_assignment(DismissDocumentAssignment(assignment_id, assigned.revision))

        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM acquisition_lots").fetchone()[0], 1, "Zuordnung legt die Tranche an")
        finally:
            connection.close()
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "rollback-parked-import"))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM acquisition_lots").fetchone()[0], 0,
                             "Rücknahme der Kaufabrechnung entfernt Stückposition und Tranche")
        finally:
            connection.close()
        self.assertEqual(self.workflow.list_document_assignments("assigned").items, ())
        self.assertEqual(len(self.store.load_event(event_id).positions), 1, "Rücknahme des Belegimports entfernt die ergänzte Stückposition")
        self.assertEqual(self.store.load_event(event_id).document_ids, (report_upload.document.document_id,))

    def test_parked_purchase_near_report_row_is_assigned_automatically_and_ambiguous_ones_manually(self):
        """Reportzeile zwei Tage neben der Valuta: Automatik im Fenster ±3 Tage; zwei gleiche Belege bleiben zur Auswahl."""
        from portman_v10.application.contracts import AssignDocument

        uploaded = self._upload(COMDIRECT_BUY, "parked-near-purchase.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        parked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "parked-near"))
        assignment_id, = parked.parked_assignment_ids
        report_source = ("comdirect\nFinanzreport Nr. 151 per 03.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 500,00\n03.07.2026 03.07.2026 Wertpapierkauf -126,50\n"
                         "Neuer Saldo 03.07.2026 373,50")
        report_upload = self._upload(report_source, "parked-near-report.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report_item = next(value for value in report_preview.items if value.movements)
        self.workflow.resolve_import_item(report_job.import_id,
                                          ConflictDecision(report_item.candidate_id, "accept_unmatched", candidate_revision=report_item.revision),
                                          report_preview.revision)
        booked = self.workflow.commit_import(CommitImport(report_job.import_id, self.workflow.get_import_preview(report_job.import_id).revision,
                                                          "parked-near-report"))
        event_id, = booked.created_event_ids
        self.assertEqual(booked.linked_event_ids, (event_id,), "zwei Tage Abstand liegen im Fenster der Automatik")
        assigned, = self.workflow.list_document_assignments("assigned").items
        self.assertEqual((assigned.assignment_id, assigned.assigned_event_id), (assignment_id, event_id))
        event = self.store.load_event(event_id)
        cash_positions = [position for position in event.positions if position.instrument_id is None]
        self.assertEqual((event.event.kind, len(cash_positions), len(event.positions)), ("BUY", 1, 2),
                         "Geldbewegung der Reportbuchung bleibt einzig; der Beleg ergänzt nur die Stückposition")
        self.assertEqual(cash_positions[0].effective_date, date(2026, 7, 3))
        # Nutzerbefund 1. Dezember 2026 (comdirect-Report 2.11., Valuta 4.11.): Auch bei automatischer Zuordnung zählt
        # die Stückposition ab dem Buchungstag der Reportbuchung, sonst zählt der Folgebestand sie ein zweites Mal.
        quantity_positions = [position for position in event.positions if position.instrument_id]
        self.assertEqual(quantity_positions[0].effective_date, date(2026, 7, 3))
        # Anschaffungstranche wie beim direkten Buchen: Kosten = Belastung, Gebühren aus der Abrechnung.
        connection = self.store.connect()
        try:
            lots = connection.execute(
                "SELECT l.original_quantity_decimal, l.original_cost_decimal, l.cost_currency, l.fee_decimal FROM acquisition_lots l "
                "JOIN positions p ON p.position_id=l.origin_position_id WHERE p.event_id=?", (event_id,)).fetchall()
        finally:
            connection.close()
        self.assertEqual([tuple(row) for row in lots], [("0.125", "126.5", "EUR", "1.5")])
        self.assertIn("bis 3 Tage", "".join(self.workflow.get_transaction(event_id).summary.notices))

        # Zwei gleiche Belege für eine neue Reportbuchung: keine Automatik, Auswahl im Fenster.
        first = self._upload(COMDIRECT_BUY.replace("Valuta 01.07.2026", "Valuta 10.07.2026"), "twin-a.pdf")
        second = self._upload(COMDIRECT_BUY.replace("Valuta 01.07.2026", "Valuta 10.07.2026\nReferenz: TWIN-B"), "twin-b.pdf")
        twin_ids = []
        for document in (first, second):
            twin_job = self.workflow.wait(self.workflow.start_import(ImportStart((document.document.document_id,))).job_id, 10)
            twin_ids.extend(self.workflow.commit_import(CommitImport(
                twin_job.import_id, self.workflow.get_import_preview(twin_job.import_id).revision, f"twin-{document.document.document_id[:6]}")).parked_assignment_ids)
        twin_report = self._upload("comdirect\nFinanzreport Nr. 152 per 15.07.2026\nGirokonto DE00000000000000000001\n"
                                   "Alter Saldo 03.07.2026 373,50\n10.07.2026 10.07.2026 Wertpapierkauf -126,50\n"
                                   "Neuer Saldo 15.07.2026 247,00", "twin-report.pdf")
        twin_job = self.workflow.wait(self.workflow.start_import(ImportStart((twin_report.document.document_id,))).job_id, 10)
        twin_preview = self.workflow.get_import_preview(twin_job.import_id)
        twin_item = next(value for value in twin_preview.items if value.movements)
        self.workflow.resolve_import_item(twin_job.import_id,
                                          ConflictDecision(twin_item.candidate_id, "accept_unmatched", candidate_revision=twin_item.revision),
                                          twin_preview.revision)
        twin_booked = self.workflow.commit_import(CommitImport(twin_job.import_id, self.workflow.get_import_preview(twin_job.import_id).revision, "twin-report"))
        twin_event, = twin_booked.created_event_ids
        self.assertEqual(twin_booked.linked_event_ids, (), "mehrdeutig: keine Automatik")
        open_items = self.workflow.list_document_assignments().items
        self.assertEqual({value.assignment_id for value in open_items}, set(twin_ids))
        self.assertTrue(all([(suggestion.event_id, suggestion.match) for suggestion in value.suggestions] == [(twin_event, "exact")]
                            for value in open_items))
        chosen = open_items[0]
        self.workflow.assign_document(AssignDocument(chosen.assignment_id, twin_event, chosen.revision))
        self.assertEqual([value.assignment_id for value in self.workflow.list_document_assignments().items],
                         [value.assignment_id for value in open_items[1:]])
        self.assertEqual(len(self.store.load_event(twin_event).positions), 2)

    def test_parked_purchase_with_own_reference_is_assigned_to_report_booking_with_other_reference(self):
        """Messlauf 12. November 2026: Abrechnungsreferenz ≠ Reportreferenz verhinderte jede automatische Zuordnung."""
        from portman_v10.application.contracts import AssignDocument

        source = COMDIRECT_BUY.replace("Valuta 01.07.2026", "Referenz: ABRECHNUNG-0001\nValuta 01.07.2026")
        uploaded = self._upload(source, "parked-own-ref.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        parked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "parked-own-ref"))
        assignment_id, = parked.parked_assignment_ids
        # Neun Tage später: außerhalb der Automatik (±3 Tage), Zuordnung nur von Hand.
        report_upload = self._upload("comdirect\nFinanzreport Nr. 173 per 10.07.2026\nGirokonto DE00000000000000000001\n"
                                     "Alter Saldo 30.06.2026 500,00\n10.07.2026 10.07.2026 Wertpapierkauf -126,50\n"
                                     "Neuer Saldo 10.07.2026 373,50", "parked-own-ref-report.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        item = next(value for value in report_preview.items if value.movements)
        self.workflow.resolve_import_item(report_job.import_id, ConflictDecision(item.candidate_id, "accept_unmatched", candidate_revision=item.revision),
                                          report_preview.revision)
        booked = self.workflow.commit_import(CommitImport(report_job.import_id, self.workflow.get_import_preview(report_job.import_id).revision,
                                                          "parked-own-ref-report"))
        event_id, = booked.created_event_ids
        # Die Reportbuchung trägt eine eigene sichere Referenz wie im Original.
        self.assertEqual(booked.linked_event_ids, ())
        with self.store.transaction() as connection:
            connection.execute("UPDATE events SET bank_reference='REPORT-REF-9', reference_context=? WHERE event_id=?", (self.cash.account_id, event_id))
        open_item, = self.workflow.list_document_assignments().items
        assigned = self.workflow.assign_document(AssignDocument(assignment_id, event_id, open_item.revision))
        self.assertEqual(assigned.status, "assigned")
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT bank_reference FROM events WHERE event_id=?", (event_id,)).fetchone()[0], "REPORT-REF-9")
            self.assertEqual(connection.execute(
                "SELECT value_text FROM import_contributions WHERE event_id=? AND import_id=? AND field_name='bank_reference'",
                (event_id, job.import_id)).fetchone()[0][:10], "ABRECHNUNG")
        finally:
            connection.close()

    _TAX_0108_NOTICE = """comdirect
Depotnummer: 123456
Steuerliche Behandlung: Ausländische Investment-Ausschüttung vom 18.02.2026
Stk. 10 MUSTER FONDS , WKN / ISIN: 847451 / DE0008474511
Zu Ihren Gunsten vor Steuern:
EUR 28,55
Steuerbemessungsgrundlage vor Verlustverrechnung (1)
EUR 19,98
in Anspruch genommener Freistellungsauftrag
EUR 19,98
Steuerbemessungsgrundlage nach Verlustverrechnung
EUR 0,00
Kapitalertragsteuer
EUR 0,00
Solidaritätszuschlag
EUR 0,00
Kirchensteuer
EUR 0,00
abgeführte Steuern
EUR 0,00
Zu Ihren Gunsten nach Steuern:
EUR 28,55
Bisher einbehaltene bzw. angerechnete Steuer in EUR (4)
Verrechnungssalden in EUR (4)
2026
1,00
1,00
0,05
0,05
0,00
0,00
0,00
0,00
KEINE STEUERBESCHEINIGUNG
2026
in
0,00
0,00
213,60
233,58
0,00
0,00
197,40
177,42"""
    _GROSS_INCOME = ("comdirect\nAbrechnung Dividendengutschrift\nZu Ihren Gunsten EUR 8,00\n"
                     "Stk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\n"
                     "IBAN DE00000000000000000001\nValuta 01.07.2026")

    def _report_first_then_linked_purchase(self, name):
        """Reportbuchung zuerst, danach Kaufabrechnung: Import verknüpft sie automatisch als Zweitbeleg."""
        booked = self._book_report_rows(["01.07.2026 01.07.2026 Wertpapierkauf -126,50"], "373,50", f"{name}-report.pdf")
        event_id, = booked.created_event_ids
        uploaded = self._upload(COMDIRECT_BUY, f"{name}-buy.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        linked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, name))
        self.assertEqual((linked.created_event_ids, linked.linked_event_ids), ((), (event_id,)))
        return event_id, uploaded.document.document_id, job.import_id

    def test_any_rollback_completes_orphaned_bookings_of_earlier_rollbacks_and_delete_page_offers_it(self):
        """Nutzerbefund 13.11. („An 144 Stellen hängen noch Buchungsbeiträge“): Buchungen eines zurückgenommenen Imports, an denen
        keine aktive Quelle mehr hängt, werden bei der nächsten Rücknahme mit entfernt; danach lassen sich die Importe löschen."""
        orphan = self._book_report_rows(["01.07.2026 01.07.2026 Habenzinsen +2,00"], "502,00", "orphan-report.pdf")
        orphan_event, = orphan.created_event_ids
        connection = self.store.connect()
        try:
            orphan_import = connection.execute(
                "SELECT import_id FROM import_contributions WHERE event_id=? AND field_name='event'", (orphan_event,)).fetchone()[0]
            with connection:
                # Zustand wie im Profil: Import zurückgenommen, Buchung samt Herkunftsmarke ohne aktive Quelle verblieben.
                connection.execute("UPDATE imports SET status='rolled_back' WHERE import_id=?", (orphan_import,))
        finally:
            connection.close()
        self.assertEqual(self.store.orphaned_rollback_imports(), (orphan_import,))
        blocked = self.workflow.preview_delete_imports((orphan_import,))
        self.assertTrue(blocked.blocking_contributions, "verbliebene Buchung sperrt das Löschen")

        other = self._book_report_rows(["01.07.2026 01.07.2026 Gutschrift +3,00"], "503,00", "orphan-other.pdf")
        connection = self.store.connect()
        try:
            other_import = connection.execute(
                "SELECT import_id FROM import_contributions WHERE event_id=? AND field_name='event'", (other.created_event_ids[0],)).fetchone()[0]
        finally:
            connection.close()
        plan = self.workflow.preview_rollback(RollbackSelection((other_import,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "orphan-trigger"))
        self.assertEqual(self.store.orphaned_rollback_imports(), ())
        connection = self.store.connect()
        try:
            self.assertIsNone(connection.execute("SELECT 1 FROM events WHERE event_id=?", (orphan_event,)).fetchone())
        finally:
            connection.close()
        preview = self.workflow.preview_delete_imports((orphan_import, other_import))
        self.assertEqual(preview.blocking_contributions, ())

    def test_released_assignment_removes_only_the_documents_contribution_and_can_be_reassigned(self):
        """V10-126: Automatisch verknüpfter Zweitbeleg steht unter „Zugeordnet“; Auflösen nimmt nur seine Beiträge zurück."""
        from portman_v10.application.contracts import AssignDocument, ReleaseDocumentAssignments

        event_id, document_id, _import_id = self._report_first_then_linked_purchase("release-one")
        before = self.store.load_event(event_id)
        self.assertEqual((before.event.kind, len(before.positions), len(before.lots)), ("BUY", 2, 1))
        assigned, = self.workflow.list_document_assignments("assigned").items
        self.assertEqual((assigned.document_id, assigned.assigned_event_id, assigned.assigned_by), (document_id, event_id, "auto"))
        self.assertEqual(self.workflow.list_document_assignments("assigned", assigned_by="manual").items, ())

        page = self.workflow.list_document_assignments("assigned")
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.release_document_assignments(ReleaseDocumentAssignments(page.data_revision - 1, (assigned.assignment_id,)))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        result = self.workflow.release_document_assignments(ReleaseDocumentAssignments(page.data_revision, (assigned.assignment_id,)))
        self.assertEqual((result.released_assignment_ids, result.retained), ((assigned.assignment_id,), ()))
        self.assertGreater(result.data_revision, page.data_revision)

        after = self.store.load_event(event_id)
        self.assertEqual(after.event.kind, "CASH_BOOKING", "Vorgangsart der Reportbuchung wiederhergestellt")
        self.assertEqual([(position.amount.text, position.instrument_id) for position in after.positions], [("-126.5", None)],
                         "Geldbuchung des Reports bleibt, Stückposition des Belegs entfällt")
        self.assertEqual((after.lots, after.components), ((), ()), "Tranche und Provision des Belegs entfallen")
        self.assertNotIn(document_id, after.document_ids)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM event_instrument_attributions WHERE event_id=?",
                                                (event_id,)).fetchone()[0], 0)
        finally:
            connection.close()
        self.assertEqual(self.workflow.list_document_assignments("assigned").items, ())
        reopened, = self.workflow.list_document_assignments().items
        self.assertEqual((reopened.assignment_id, reopened.status), (assigned.assignment_id, "open"))
        self.assertIn(event_id, {suggestion.event_id for suggestion in reopened.suggestions})

        self.workflow.assign_document(AssignDocument(reopened.assignment_id, event_id, reopened.revision))
        manual, = self.workflow.list_document_assignments("assigned", assigned_by="manual").items
        self.assertEqual(manual.assignment_id, reopened.assignment_id, "Zuordnung im Fenster gilt als manuell")
        self.assertEqual(self.workflow.list_document_assignments("assigned", assigned_by="auto").items, ())
        again = self.store.load_event(event_id)
        self.assertEqual((again.event.kind, len(again.positions), len(again.lots)), ("BUY", 2, 1), "Neu zuordnen stellt den Stand wieder her")

    def test_rolled_back_complement_import_leaves_no_contributions_and_can_be_deleted(self):
        """Nutzerbefund 13.11.: Rücknahme der Kaufabrechnung an einer Reportbuchung lässt keine Positions-/Detailmarken stehen."""
        event_id, _document_id, import_id = self._report_first_then_linked_purchase("rollback-delete")
        plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-delete-complement"))
        after = self.store.load_event(event_id)
        self.assertEqual((after.event.kind, len(after.positions), after.lots), ("CASH_BOOKING", 1, ()))
        preview = self.workflow.preview_delete_imports((import_id,))
        self.assertEqual(preview.blocking_contributions, (), "keine verwaisten Beitragsmarken")
        self.assertEqual(self.workflow.delete_imports((import_id,), preview.data_revision, "delete-rolled-back-complement"), 1)
        self.assertEqual(len(self.store.load_event(event_id).positions), 1, "Reportbuchung bleibt")

    def test_release_all_assignments_and_backfill_lists_previously_linked_documents(self):
        """V10-126: „Alle auflösen“ betrifft nur zugeordnete Belege; Migration nimmt ältere Verknüpfungen in die Liste auf."""
        from portman_v10.application.contracts import ReleaseDocumentAssignments

        event_id, document_id, import_id = self._report_first_then_linked_purchase("release-all")
        connection = self.store.connect()
        try:
            connection.execute("DELETE FROM document_assignments")
            self.store._backfill_complement_assignments(connection)
        finally:
            connection.close()
        backfilled, = self.workflow.list_document_assignments("assigned").items
        self.assertEqual((backfilled.import_id, backfilled.document_id, backfilled.assigned_event_id), (import_id, document_id, event_id))

        page = self.workflow.list_document_assignments("assigned")
        result = self.workflow.release_document_assignments(ReleaseDocumentAssignments(page.data_revision, all_assigned=True))
        self.assertEqual(result.released_assignment_ids, (backfilled.assignment_id,))
        self.assertEqual(self.store.load_event(event_id).event.kind, "CASH_BOOKING")
        nothing = self.workflow.release_document_assignments(ReleaseDocumentAssignments(result.data_revision, all_assigned=True))
        self.assertEqual((nothing.released_assignment_ids, nothing.data_revision), ((), result.data_revision))
        with self.assertRaises(ValueError):
            ReleaseDocumentAssignments(1)

    def _report(self, number, opening_date, opening, rows, closing_date, closing, name):
        source = (f"comdirect\nFinanzreport Nr. {number} per {closing_date}\nGirokonto DE00000000000000000001\n"
                  f"Alter Saldo {opening_date} {opening}\n" + "\n".join(rows) + f"\nNeuer Saldo {closing_date} {closing}")
        upload = self._upload(source, name)
        job = self.workflow.wait(self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        for item in (value for value in preview.items if value.movements):
            state = {value.candidate_id: value for value in self.workflow.get_import_review_state(job.import_id).items}
            if self.workflow.get_import_review_state(job.import_id).commit_ready or state[item.candidate_id].automatic_action:
                continue
            self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept_unmatched", candidate_revision=item.revision),
                                              self.workflow.get_import_preview(job.import_id).revision)
        self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, name))
        return job.import_id

    def _cash_balance(self, day):
        line = next((value for value in self.workflow.get_overview(day).lines
                     if value.account_id == self.cash.account_id and value.currency == "EUR"), None)
        return (line.value.text if line and line.value is not None else None, line.completeness if line else "unknown")

    def test_old_balance_of_earliest_report_becomes_opening_and_follows_rollback(self):
        """Nutzerentscheidung 13.11.: Alter Saldo des frühesten Finanzreports ist Eröffnungsbestand (Folgetag), Herkunft Report."""
        later = self._report(152, "31.07.2026", "373,50", ["03.08.2026 03.08.2026 Habenzinsen +1,50"], "31.08.2026", "375,00", "op-aug.pdf")
        self.assertEqual(self._cash_balance(date(2026, 7, 31)), (None, "unknown"), "vor dem Saldodatum unbekannt")
        self.assertEqual(self._cash_balance(date(2026, 8, 1)), ("373.5", "complete"))
        self.assertEqual(self._cash_balance(date(2026, 8, 31)), ("375", "complete"))

        earlier = self._report(151, "30.06.2026", "500,00", ["01.07.2026 01.07.2026 Wertpapierkauf -126,50"], "31.07.2026", "373,50", "op-jul.pdf")
        self.assertEqual(self._cash_balance(date(2026, 7, 1)), ("373.5", "complete"), "früherer Report verdrängt die Eröffnung")
        self.assertEqual(self._cash_balance(date(2026, 8, 31)), ("375", "complete"), "keine Doppelzählung über die Reportgrenze")
        connection = self.store.connect()
        try:
            openings = connection.execute(
                "SELECT o.effective_date,p.amount_decimal,o.source_kind,o.import_id FROM opening_entries o JOIN positions p ON p.position_id=o.position_id").fetchall()
            self.assertEqual([tuple(row) for row in openings], [("2026-07-01", "500", "report", earlier)])
        finally:
            connection.close()

        plan = self.workflow.preview_rollback(RollbackSelection((earlier,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-earlier-report"))
        self.assertEqual(self._cash_balance(date(2026, 8, 1)), ("373.5", "complete"), "nach Rücknahme gilt wieder der spätere Report")
        plan = self.workflow.preview_rollback(RollbackSelection((later,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-later-report"))
        self.assertEqual(self._cash_balance(date(2026, 8, 31))[1], "unknown")
        self.assertEqual(self.workflow.preview_delete_imports((earlier, later)).blocking_contributions, ())

    def test_manual_opening_takes_precedence_over_report_balance(self):
        from portman_v10.application.contracts import OpeningBalanceInput

        self._report(153, "30.06.2026", "500,00", ["01.07.2026 01.07.2026 Habenzinsen +1,00"], "31.07.2026", "501,00", "op-manual.pdf")
        self.assertEqual(self._cash_balance(date(2026, 7, 31)), ("501", "complete"))
        self.store.record_opening(OpeningBalanceInput("manual-opening", self.cash.account_id, date(2026, 7, 1), "EUR", ExactValue("10")))
        self.assertEqual(self._cash_balance(date(2026, 7, 31)), ("11", "complete"), "manuelle Eröffnung ersetzt den Report-Saldo")
        connection = self.store.connect()
        try:
            self.assertEqual([row[0] for row in connection.execute("SELECT source_kind FROM opening_entries")], ["manual"])
        finally:
            connection.close()

    def test_parser_0108_tax_notice_stores_year_state_separately_and_reports_exemption_details(self):
        """Parser 0.10.8: Jahresstand als Bankreferenz (eigene Tabelle, nie summiert); Freistellung und Ertrag brutto in der Vorschau."""
        uploaded = self._upload(self._TAX_0108_NOTICE, "tax-0108.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        details = {(value.category, value.kind): value.amount.text if value.amount else None for value in item.components}
        self.assertEqual(details[("tax_detail", "exemption_order_used")], "19.98")
        self.assertEqual(details[("tax_detail", "gross_income")], "28.55")
        self.assertEqual(details[("tax_state", "exemption_available_after")], "177.42")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "tax-0108"))
        overview = self.store.get_tax_year_overview(2026)
        state, = overview.bank_states
        self.assertEqual(dict(state.values)["exemption_available_after"], ExactValue("177.42"))
        self.assertFalse(any(total.subtype == "exemption_available_after" for total in overview.totals),
                         "Jahresstand ist kein Buchungsbestandteil und wird nicht summiert")
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "tax-0108-rollback"))
        self.assertEqual(self.store.get_tax_year_overview(2026).bank_states, (), "Rücknahme entfernt den Jahresstand")

    def test_reparse_fills_only_missing_tax_values_from_current_parser(self):
        """Nachträglich einlesen: Steuermitteilung mit altem Parserstand übernommen; der aktuelle Parser ergänzt Freistellung,
        Ertrag brutto und Jahresstand – keine neue Buchung, bekannte Werte unverändert, Rücknahme entfernt die Ergänzungen."""
        from dataclasses import replace
        from unittest.mock import patch

        notice = self._TAX_0108_NOTICE
        self.workflow.save_depot_cash_account_link(DepotCashAccountLinkInput(
            self.depot.account_id, self.cash.account_id, "income_credit", "2026-01-01", "2026-12-31", False), None)
        _upload, seed, _preview = self._ready_preview(name="reparse-seed.pdf")
        self._income_with_attribution("reparse-income", date(2026, 2, 18), self.depot.account_id, seed.import_id)
        original = self.workflow.parser.parse_path

        def old_parser(*args, **kwargs):
            result, items, warnings = original(*args, **kwargs)
            aged = tuple(replace(item, components=tuple(
                replace(component, amount=None) if component.kind == "exemption_order_used"
                else replace(component, amount=ExactValue("19.98")) if component.kind == "taxable_amount" else component
                for component in item.components if component.category != "tax_state" and component.kind != "gross_income"))
                for item in items)
            return result, aged, warnings

        uploaded = self._upload(notice, "reparse-notice.pdf")
        with patch.object(self.workflow.parser, "parse_path", side_effect=old_parser):
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        committed = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "reparse-notice"))
        self.assertEqual(committed.linked_event_ids, ("reparse-income",))
        before = {value[:2]: value[2] for value in self.store.get_transaction("reparse-income").component_details}
        self.assertIsNone(before[("other", "exemption_order_used")])
        events_before = len(self.store.search_transactions(Search()).items)

        self.workflow.start_reparse()
        run = self.workflow.wait_reparse(30)
        self.assertEqual(run.status, "completed")
        counts = dict(run.counts)
        self.assertGreaterEqual(counts.get("Steuerdetails ergänzt", 0), 2, counts)
        self.assertEqual(counts.get("Jahresstände nachgetragen"), 1)
        after = {value[:2]: value[2] for value in self.store.get_transaction("reparse-income").component_details}
        self.assertEqual(after[("other", "exemption_order_used")], ExactValue("19.98"))
        self.assertEqual(after[("other", "gross_income")], ExactValue("28.55"))
        self.assertEqual(after[("other", "taxable_amount")], ExactValue("0"), "alter Parserfehler (Wert vor Freistellung) korrigiert")
        self.assertEqual(counts.get("steuerpflichtiger Betrag korrigiert"), 1)
        self.assertTrue(self.store.list_audit_changes("event_component").items, "Korrektur im Änderungsprotokoll")
        self.assertEqual(len(self.store.search_transactions(Search()).items), events_before, "keine neue Buchung")
        self.assertEqual(len(self.store.get_tax_year_overview(2026).bank_states), 1)

        self.workflow.start_reparse()
        second = dict(self.workflow.wait_reparse(30).counts)
        self.assertNotIn("Steuerdetails ergänzt", second, "wiederholter Lauf ändert nichts")

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "reparse-rollback"))
        remaining = {value[:2] for value in self.store.get_transaction("reparse-income").component_details}
        self.assertNotIn(("other", "gross_income"), remaining, "Ergänzungen gehören zum ursprünglichen Import")
        self.assertEqual(self.store.get_tax_year_overview(2026).bank_states, ())

    def test_reparse_completes_bank_reference_cut_at_line_break(self):
        """Parser 0.10.9: im Zeilenumbruch abgeschnittene Bankreferenz. Nachträgliches Einlesen vervollständigt sie an der Buchung
        desselben Belegs (gleicher Betrag und Tag, nur angehängte Ziffern); wiederholter Lauf ändert nichts; eine andere Referenz
        (keine bloße Verlängerung) bleibt unverändert."""
        from dataclasses import replace
        from unittest.mock import patch

        original = self.workflow.parser.parse_path

        def parser_with_reference(reference):
            def parse(*args, **kwargs):
                result, items, warnings = original(*args, **kwargs)
                return result, tuple(replace(item, references=tuple(
                    (key, reference if key == "bank_reference" else "RECOGNIZED" if key == "bank_reference_status" else value)
                    for key, value in item.references)) if item.movements else item for item in items), warnings
            return parse

        import_id = self._report(180, "30.06.2026", "100,00", ["01.07.2026 01.07.2026 Zinsen +1,50"], "01.07.2026", "101,50",
                                 "reparse-reference.pdf")
        event, = (value for value in self.store.search_transactions(Search()).items if value.kind != "opening_balance")
        with self.store.transaction() as connection:  # Stand nach altem Parser: Referenz im Zeilenumbruch abgeschnitten
            document_id = connection.execute("SELECT document_id FROM event_documents WHERE event_id=?", (event.event_id,)).fetchone()[0]
            connection.execute("UPDATE events SET bank_reference='REF-WRAP-1' WHERE event_id=?", (event.event_id,))
            connection.execute("DELETE FROM import_contributions WHERE event_id=? AND field_name='bank_reference'", (event.event_id,))
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
                "VALUES('wrap-ref',?,?,?,'import','event','bank_reference','create','REF-WRAP-1','2026-07-01T00:00:00+00:00')",
                (import_id, event.event_id, document_id))

        def reference():
            connection = self.store.connect()
            try:
                return connection.execute("SELECT bank_reference FROM events WHERE event_id=?", (event.event_id,)).fetchone()[0]
            finally:
                connection.close()

        self.assertEqual(reference(), "REF-WRAP-1", "alter Parserstand")
        with patch.object(self.workflow.parser, "parse_path", side_effect=parser_with_reference("REF-OTHER-1")):
            self.workflow.start_reparse()
            self.assertNotIn("Referenzen vervollständigt", dict(self.workflow.wait_reparse(30).counts))
        self.assertEqual(reference(), "REF-WRAP-1", "andere Referenz ist keine Vervollständigung")
        with patch.object(self.workflow.parser, "parse_path", side_effect=parser_with_reference("REF-WRAP-12")):
            self.workflow.start_reparse()
            run = self.workflow.wait_reparse(30)
            self.assertEqual((run.status, dict(run.counts).get("Referenzen vervollständigt")), ("completed", 1))
            self.assertEqual(reference(), "REF-WRAP-12")
            self.workflow.start_reparse()
            self.assertNotIn("Referenzen vervollständigt", dict(self.workflow.wait_reparse(30).counts), "wiederholter Lauf ändert nichts")

    def test_fund_liquidation_redemption_and_tax_notice_link_to_report_booking_after_taxes(self):
        """V10-151: Einlösung (Fondsauflösung) zuerst offen; der Report bucht 42 Tage später mit Wertstellung = Valuta und nach
        Steuern („Abr.Betrag Brutto … Steuerabzug …“). Einlösung und Steuermitteilung hängen sich automatisch an diese Buchung."""
        from portman_v10.infrastructure.preview_codec import encode_preview  # noqa: F401

        redemption = ("comdirect\nAbrechnung Einlösung\nNachbesserung Liquizlg\nWertpapier-Bezeichnung WPKNR/ISIN\nFonds 847451 DE0008474511\nStk. 0,999\n"
                      "Kurswert Einlösung EUR 0,18\nVerrechnung über Konto (IBAN) Valuta Zu Ihren Gunsten vor Steuern\n"
                      "DE00 0000 0000 0000 0000 01 EUR 03.04.2023 EUR 0,18\nDepotnummer: 123456")
        uploaded = self._upload(redemption, "liquidation-redemption.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        redemption_item = self.workflow.get_import_preview(job.import_id).items[0]
        self.assertEqual({movement.status for movement in redemption_item.movements if movement.movement_type == "cash"}, {"EXPECTED"},
                         "Liquidationsnachzahlung: Gutschrift zum Belegdatum nur erwartet")
        parked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "liquidation-redemption"))
        self.assertEqual((parked.created_event_ids, len(parked.parked_assignment_ids)), ((), 1), "ohne Reportbuchung offen abgelegt")

        notice = ("comdirect\nDepotnummer: 123456\nSteuerliche Behandlung: Einlösung vom 27.01.2023\n"
                  "Stk. -0,999 Fonds , WKN / ISIN: 847451 / DE0008474511\nZu Ihren Gunsten vor Steuern:\nEUR 0,18\n"
                  "Steuerbemessungsgrundlage (1)\nEUR 0,18\nKapitalertragsteuer\nEUR -0,05\nSolidaritätszuschlag\nEUR 0,00\n"
                  "Kirchensteuer\nEUR 0,00\nabgeführte Steuern\nEUR -0,05\nZu Ihren Gunsten nach Steuern:\nEUR 0,13\n"
                  "Die Gutschrift erfolgt mit Valuta 03.04.2023 auf Konto EUR mit der IBAN DE00 0000 0000 0000 0000 01")
        notice_upload = self._upload(notice, "liquidation-tax.pdf")
        notice_job = self.workflow.wait(self.workflow.start_import(ImportStart((notice_upload.document.document_id,))).job_id, 10)
        notice_preview = self.workflow.get_import_preview(notice_job.import_id)
        self.assertEqual(notice_preview.documents[0].handler_id, "einloesung_steuer")
        self.assertFalse(notice_preview.items[0].movements, "Steuermitteilung bucht keine zweite Einlösung")
        parked_notice = self.workflow.commit_import(CommitImport(notice_job.import_id, notice_preview.revision, "liquidation-tax"))
        self.assertEqual(len(parked_notice.parked_assignment_ids), 1, "Mitteilung vor dem Report: offen abgelegt")

        self._report(160, "31.03.2023", "500,00",
                     ["15.05.2023 03.04.2023 Wertpapiereinlösung EINLOESUNGSABRECHNUNG V. 12.05.23 DEPOTBESTAND: 0,999 Fonds 847451 "
                      "Abr.Betrag Brutto 0,18 EUR Steuerabzug 0,05- EUR +0,13"], "31.05.2023", "500,13", "liquidation-report.pdf")
        assigned = self.workflow.list_document_assignments("assigned").items
        redemption_assignment = next(value for value in assigned if value.kind == "REDEMPTION")
        event_id = redemption_assignment.assigned_event_id
        event = self.store.load_event(event_id)
        self.assertEqual(event.event.kind, "REDEMPTION")
        self.assertEqual({(position.amount.text if position.amount else None, position.quantity.text if position.quantity else None)
                          for position in event.positions}, {("0.13", None)},
                         "gutgeschrieben wird der Betrag nach Steuern laut Report; Liquidationsnachzahlung ohne Stückbewegung")
        tax_assignment = next(value for value in assigned if value.kind == "information")
        self.assertEqual(tax_assignment.assigned_event_id, event_id, "Mitteilung (Zufluss Monate vor der Buchung) folgt automatisch")
        details = {value[:2]: value[2] for value in self.store.get_transaction(event_id).component_details}
        self.assertEqual(details[("tax", "CAPITAL_GAINS_TAX")], ExactValue("0.05"))
        self.assertEqual(details[("other", "gross_income")], ExactValue("0.18"))

    def test_redemption_tax_notice_links_to_report_row_without_redemption_document(self):
        """Nutzerbefund 13. November 2026 (0E5417): Einlösungsbeleg fehlt im Profil. Die Steuermitteilung zur Einlösung ergänzt die
        Report-Geldbuchung, deren Betrag exakt brutto − abgeführte Steuern ist (0,18 − 0,05 = 0,13); als Einlösung kein Ertrag."""
        self._report(160, "31.03.2023", "500,00",
                     ["15.05.2023 03.04.2023 Wertpapiereinlösung EINLOESUNGSABRECHNUNG V. 12.05.23 DEPOTBESTAND: 0,999 Fonds DE0008474511 "
                      "Abr.Betrag Brutto 0,18 EUR Steuerabzug 0,05- EUR +0,13"], "31.05.2023", "500,13", "notice-only-report.pdf")
        notice = ("comdirect\nDepotnummer: 123456\nSteuerliche Behandlung: Einlösung vom 27.01.2023\n"
                  "Stk. -0,999 Fonds , WKN / ISIN: 847451 / DE0008474511\nZu Ihren Gunsten vor Steuern:\nEUR 0,18\n"
                  "Steuerbemessungsgrundlage (1)\nEUR 0,18\nKapitalertragsteuer\nEUR -0,05\nSolidaritätszuschlag\nEUR 0,00\n"
                  "Kirchensteuer\nEUR 0,00\nabgeführte Steuern\nEUR -0,05\nZu Ihren Gunsten nach Steuern:\nEUR 0,13\n"
                  "Die Gutschrift erfolgt mit Valuta 03.04.2023 auf Konto EUR mit der IBAN DE00 0000 0000 0000 0000 01")
        upload = self._upload(notice, "notice-only-tax.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10)
        self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "notice-only"))
        assigned = [value for value in self.workflow.list_document_assignments("assigned").items if value.kind == "information"]
        self.assertEqual(len(assigned), 1, "Mitteilung an der Reportzeile")
        event_id = assigned[0].assigned_event_id
        self.assertEqual({position.amount.text for position in self.store.load_event(event_id).positions if position.amount}, {"0.13"})
        details = {value[:2]: value[2] for value in self.store.get_transaction(event_id).component_details}
        self.assertEqual(details[("tax", "CAPITAL_GAINS_TAX")], ExactValue("0.05"))
        lines = self.workflow.get_depot_activity(self.depot.account_id, self.instrument.instrument_id, date(2023, 12, 31)).lines
        self.assertFalse([line for line in lines if line.category in {"gross", "net"}], "Einlösungserlös ist kein Ertrag")

    def test_fund_liquidation_redemption_after_report_is_linked_automatically(self):
        """V10-149: Report zuerst, Einlösung danach. Die Liquidationswarnung ist durch die textbelegte Reportbuchung bestätigt;
        die Vorschau schlägt „Zuordnen“ vor statt den Kandidaten ohne Entscheidung offen zu lassen."""
        self._report(160, "31.03.2023", "500,00",
                     ["15.05.2023 03.04.2023 Wertpapiereinlösung EINLOESUNGSABRECHNUNG V. 12.05.23 DEPOTBESTAND: 0,999 Fonds 847451 "
                      "Abr.Betrag Brutto 0,18 EUR Steuerabzug 0,05- EUR +0,13"], "31.05.2023", "500,13", "liquidation-report-first.pdf")
        redemption = ("comdirect\nAbrechnung Einlösung\nNachbesserung Liquizlg\nWertpapier-Bezeichnung WPKNR/ISIN\nFonds 847451 DE0008474511\nStk. 0,999\n"
                      "Kurswert Einlösung EUR 0,18\nVerrechnung über Konto (IBAN) Valuta Zu Ihren Gunsten vor Steuern\n"
                      "DE00 0000 0000 0000 0000 01 EUR 03.04.2023 EUR 0,18\nDepotnummer: 123456")
        uploaded = self._upload(redemption, "liquidation-redemption-late.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        item = self.workflow.get_import_preview(job.import_id).items[0]
        self.assertTrue(item.warnings, "Parser meldet die unbestätigte Liquidationsnachzahlung")
        state = self.workflow.get_import_review_state(job.import_id)
        self.assertTrue(state.commit_ready, "keine offene Entscheidung")
        target = item.conflicts[0].related_event_id
        self.assertEqual(state.items[0].automatic_action, "link")
        report = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "late-redemption"))
        self.assertEqual((report.created_event_ids, report.linked_event_ids), ((), (target,)))
        self.assertEqual({position.amount.text for position in self.store.load_event(target).positions if position.amount}, {"0.13"})

    def _book_report_rows(self, rows, closing, name):
        source = ("comdirect\nFinanzreport Nr. 150 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "Alter Saldo 30.06.2026 500,00\n" + "\n".join(rows) + f"\nNeuer Saldo 01.07.2026 {closing}")
        upload = self._upload(source, name)
        job = self.workflow.wait(self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        for item in (value for value in preview.items if value.movements):
            if self.workflow.get_import_review_state(job.import_id).commit_ready:
                break
            state = {value.candidate_id: value for value in self.workflow.get_import_review_state(job.import_id).items}
            if state[item.candidate_id].automatic_action:
                continue
            self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept_unmatched", candidate_revision=item.revision),
                                              self.workflow.get_import_preview(job.import_id).revision)
        return self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, name))

    def test_income_text_proof_needs_gross_amount_security_and_matching_holding(self):
        """V10-120: Betrag der Gutschrift im Originalbuchungstext samt WKN/ISIN belegt die Gutschrift trotz Nettobetrag."""
        from portman_v10.infrastructure.sqlite_store import _income_text_proves

        item = PreviewItem("c", "DIVIDEND", "complete_candidate", (self.cash.account_id,), (self.instrument.instrument_id,), (), (),
                           "Dividendengutschrift", movements=(PreviewMovement("cash", ExactValue("1234.56"), "EUR",
                                                                              account_id=self.cash.account_id),),
                           plugin_id="user.comdirect-ertraege", handler_id="ertragsgutschrift",
                           references=(("security_wkn", "ABC123"), ("security_isin", "DE0008474511")))
        text = ("01.07.2026\n01.07.2026\nKupon\nX1\nERTRAEGNISGUTSCHRIFT VOM 01.07.26\nDEPOTBESTAND: 10,000\nFONDS\n"
                "ABC123 EUR 0,123456\nAbr.Betrag Brutto 1.234,56 EUR\nSteuerabzug 200,00- EUR\n+1.034,56")
        self.assertTrue(_income_text_proves(text, item))
        self.assertTrue(_income_text_proves(text.replace("ABC123", "XYZ999 DE0008474511"), item), "ISIN genügt")
        self.assertFalse(_income_text_proves(text.replace("ABC123", "ABC1234"), item), "fremde WKN")
        self.assertFalse(_income_text_proves(text.replace("1.234,56 EUR", "1.234,57 EUR"), item), "anderer Bruttobetrag")
        self.assertFalse(_income_text_proves(text.replace("1.234,56 EUR", "1.234,56 USD"), item), "andere Währung")
        # Nutzerregel: Der Betrag muss nur irgendwo im Originalbuchungstext stehen, nicht hinter „Brutto“.
        self.assertTrue(_income_text_proves("01.07.2026 Kupon ABC123 Gutschrift 1.234,56", item), "Betrag ohne Bezeichnung")
        self.assertTrue(_income_text_proves("01.07.2026 Kupon ABC123 Abr.Betrag Brutto 1.234,56 EUR +1.234,56", item),
                        "mit Freibetrag: Brutto = Buchungsbetrag")
        self.assertTrue(_income_text_proves("Kupon ABC123 Abr.Betrag Brutto 1234,56 EUR", item), "ohne Tausenderpunkt")
        small = replace(item, movements=(PreviewMovement("cash", ExactValue("0.55"), "EUR", account_id=self.cash.account_id),))
        self.assertFalse(_income_text_proves("Kupon ABC123 EUR 0,550022 Abr.Betrag Brutto 56,12 EUR", small),
                         "Ausschüttung je Stück ist kein Betrag")
        self.assertFalse(_income_text_proves("Kupon ABC123 DEPOTBESTAND: 1.234,560 Brutto 9,99 EUR", item),
                         "Stückzahl mit drei Nachkommastellen ist kein Betrag")
        self.assertFalse(_income_text_proves(text, replace(item, handler_id="wertpapierkauf", kind="BUY")), "nur Gutschriften")
        # Nutzerregel: Buchung höchstens 26,375 % (KapESt + Soli) unter dem Belegbetrag, nie darüber.
        ten = replace(item, movements=(PreviewMovement("cash", ExactValue("10.00"), "EUR", account_id=self.cash.account_id),))
        ten_text = "Kupon ABC123 Abr.Betrag Brutto 10,00 EUR"
        self.assertTrue(_income_text_proves(ten_text, ten, "10"), "mit Freibetrag: gleicher Betrag")
        self.assertTrue(_income_text_proves(ten_text, ten, "7.3625"), "genau 26,375 % Steuer")
        self.assertTrue(_income_text_proves(ten_text, ten, "7.36"), "ein Cent Rundung der einzeln gerundeten Steuern")
        self.assertFalse(_income_text_proves(ten_text, ten, "7.35"), "mehr als 26,375 % Abzug plus Rundungscent")
        gross = replace(item, movements=(PreviewMovement("cash", ExactValue("25.93"), "EUR", account_id=self.cash.account_id),))
        self.assertTrue(_income_text_proves("Kupon ABC123 Abr.Betrag Brutto 25,93 EUR Steuerabzug 6,84- EUR +19,09", gross, "19.09"),
                        "Messlauf: KapESt 6,48 + Soli 0,36 einzeln gerundet")
        self.assertFalse(_income_text_proves(ten_text, ten, "10.01"), "Buchung über dem Belegbetrag")
        with_quantity = replace(item, movements=item.movements + (PreviewMovement(
            "quantity", ExactValue("10"), None, account_id=self.depot.account_id, instrument_id=self.instrument.instrument_id),))
        self.assertTrue(_income_text_proves(text, with_quantity))
        self.assertFalse(_income_text_proves(text.replace("DEPOTBESTAND: 10,000", "DEPOTBESTAND: 11,000"), with_quantity),
                         "abweichender Depotbestand")

    def test_parked_income_is_assigned_by_booking_text_when_report_shows_net_amount(self):
        """V10-120: Gutschrift brutto 8,00, Reportbuchung netto 7,00 mit Bruttobetrag und WKN im Text."""
        uploaded = self._upload(self._GROSS_INCOME, "gross-income-first.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        parked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "gross-income-first"))
        assignment_id, = parked.parked_assignment_ids
        booked = self._book_report_rows(["01.07.2026 01.07.2026 Kupon ABC123 Abr.Betrag Brutto 8,00 EUR +7,00"], "507,00", "gross-income-report.pdf")
        event_id, = booked.created_event_ids
        self.assertEqual(booked.linked_event_ids, (event_id,))
        assigned, = self.workflow.list_document_assignments("assigned").items
        self.assertEqual((assigned.assignment_id, assigned.assigned_event_id), (assignment_id, event_id))
        event = self.store.load_event(event_id)
        self.assertEqual(event.event.kind, "DIVIDEND")
        self.assertEqual([(position.amount.text, position.instrument_id) for position in event.positions], [("7", None)],
                         "Nettobetrag der Reportbuchung bleibt einzige Geldposition")
        self.assertEqual(len(event.document_ids), 2)
        notices = self.workflow.get_transaction(event_id).summary.notices
        self.assertIn("Automatisch zugeordnet: Buchungstext der Reportbuchung nennt Bruttobetrag und Wertpapier des Belegs.", notices)
        self.assertIn("Ergänzungsbeleg nennt für dieselbe Geldbewegung einen abweichenden Betrag; der vorhandene Buchungsbetrag bleibt erhalten.", notices)
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "gross-income-rollback"))
        event = self.store.load_event(event_id)
        self.assertEqual((event.event.kind, [position.amount.text for position in event.positions]), ("CASH_BOOKING", ["7"]))

    def test_income_booked_days_after_value_date_is_linked_by_booking_text_in_both_orders(self):
        """Messlauf V10-120: Fremdwährungsausschüttungen bucht der Report bis zehn Tage nach der Valuta."""
        row = "08.07.2026 08.07.2026 Kupon ABC123 Abr.Betrag Brutto 8,00 EUR +7,00"
        booked = self._book_report_rows([row], "507,00", "late-income-report.pdf")
        event_id, = booked.created_event_ids
        uploaded = self._upload(self._GROSS_INCOME, "late-income.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        self.assertEqual(self.workflow.get_import_review_state(job.import_id).items[0].automatic_target_id, event_id)
        linked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "late-income"))
        self.assertEqual(linked.linked_event_ids, (event_id,))
        event = self.store.load_event(event_id)
        self.assertEqual((event.event.kind, [(position.amount.text, position.effective_date) for position in event.positions]),
                         ("DIVIDEND", [("7", date(2026, 7, 8))]), "keine zweite Geldposition zum Valutatag des Belegs")

        # Umgekehrte Reihenfolge: offener Beleg, Report danach
        second = self._upload(self._GROSS_INCOME.replace("EUR 8,00", "EUR 6,00").replace("Valuta 01.07.2026", "Valuta 02.07.2026"),
                              "late-income-first.pdf")
        second_job = self.workflow.wait(self.workflow.start_import(ImportStart((second.document.document_id,))).job_id, 10)
        parked = self.workflow.commit_import(CommitImport(second_job.import_id, self.workflow.get_import_preview(second_job.import_id).revision, "late-income-first"))
        self.assertEqual(len(parked.parked_assignment_ids), 1)
        later = self._upload("comdirect\nFinanzreport Nr. 151 per 12.07.2026\nGirokonto DE00000000000000000001\n"
                             "Alter Saldo 08.07.2026 507,00\n12.07.2026 12.07.2026 Kupon ABC123 Abr.Betrag Brutto 6,00 EUR +5,00\n"
                             "Neuer Saldo 12.07.2026 512,00", "late-income-report-2.pdf")
        later_job = self.workflow.wait(self.workflow.start_import(ImportStart((later.document.document_id,))).job_id, 10)
        for item in (value for value in self.workflow.get_import_preview(later_job.import_id).items if value.movements):
            self.workflow.resolve_import_item(later_job.import_id, ConflictDecision(item.candidate_id, "accept_unmatched", candidate_revision=item.revision),
                                              self.workflow.get_import_preview(later_job.import_id).revision)
        report = self.workflow.commit_import(CommitImport(later_job.import_id, self.workflow.get_import_preview(later_job.import_id).revision, "late-income-report-2"))
        later_event, = report.created_event_ids
        self.assertEqual(report.linked_event_ids, (later_event,))
        self.assertEqual([position.amount.text for position in self.store.load_event(later_event).positions], ["5"])

    def test_income_after_report_links_by_booking_text_and_ambiguous_or_foreign_texts_stay_open(self):
        """V10-120: Gutschrift nach dem Report: eindeutiger Text verknüpft automatisch; zwei Texttreffer bleiben Auswahl."""

        booked = self._book_report_rows(["01.07.2026 01.07.2026 Kupon ABC123 Abr.Betrag Brutto 8,00 EUR +7,00",
                                         "01.07.2026 01.07.2026 Kupon XYZ999 Abr.Betrag Brutto 9,00 EUR +8,00",
                                         "01.07.2026 01.07.2026 Kupon ABC123 Abr.Betrag Brutto 5,00 EUR +4,00",
                                         "01.07.2026 01.07.2026 Kupon DE0008474511 Abr.Betrag Brutto 5,00 EUR +4,50"],
                                        "523,50", "gross-income-report-first.pdf")
        twin_events = {event_id for event_id in booked.created_event_ids
                       if "Brutto 5,00" in self.store.load_event(event_id).event.original_text}
        self.assertEqual(len(twin_events), 2)
        own_event = next(event_id for event_id in booked.created_event_ids
                         if "Brutto 8,00" in self.store.load_event(event_id).event.original_text)
        uploaded = self._upload(self._GROSS_INCOME, "gross-income-after.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        state = self.workflow.get_import_review_state(job.import_id)
        self.assertEqual((state.items[0].automatic_action, state.items[0].automatic_target_id), ("link", own_event))
        linked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "gross-income-after"))
        self.assertEqual((linked.linked_event_ids, linked.parked_assignment_ids), ((own_event,), ()))
        self.assertEqual([position.amount.text for position in self.store.load_event(own_event).positions], ["7"])

        # Bruttobetrag 9,00 steht nur bei fremder WKN: kein Vorschlag.
        foreign = self._upload(self._GROSS_INCOME.replace("EUR 8,00", "EUR 9,00").replace("Valuta 01.07.2026", "Valuta 01.07.2026\nReferenz: OTHER-1"),
                               "gross-income-foreign.pdf")
        foreign_job = self.workflow.wait(self.workflow.start_import(ImportStart((foreign.document.document_id,))).job_id, 10)
        self.assertEqual(self.workflow.get_import_review_state(foreign_job.import_id).items[0].automatic_action, "park")
        self.workflow.commit_import(CommitImport(foreign_job.import_id, self.workflow.get_import_preview(foreign_job.import_id).revision, "gross-income-foreign"))
        self.assertEqual([value.suggestions for value in self.workflow.list_document_assignments().items], [()])

        # Zwei Reportzeilen, deren Text den Beleg belegt: keine Automatik; die Vorschau bietet beide als Ziel an.
        income = self._upload(self._GROSS_INCOME.replace("EUR 8,00", "EUR 5,00").replace("Valuta 01.07.2026", "Valuta 02.07.2026"),
                              "gross-income-twin.pdf")
        income_job = self.workflow.wait(self.workflow.start_import(ImportStart((income.document.document_id,))).job_id, 10)
        twin_state = self.workflow.get_import_review_state(income_job.import_id).items[0]
        self.assertEqual(twin_state.automatic_action, None)
        self.assertIn("link", twin_state.allowed_actions)
        twin_item = self.workflow.get_import_preview(income_job.import_id).items[0]
        self.assertEqual({value.related_event_id for value in twin_item.conflicts}, twin_events)
        chosen = sorted(twin_events)[0]
        self.workflow.resolve_import_item(income_job.import_id, ConflictDecision(twin_item.candidate_id, "link", target_id=chosen,
                                                                                 candidate_revision=twin_item.revision),
                                          self.workflow.get_import_preview(income_job.import_id).revision)
        twin_commit = self.workflow.commit_import(CommitImport(income_job.import_id, self.workflow.get_import_preview(income_job.import_id).revision, "gross-income-twin"))
        self.assertEqual(twin_commit.linked_event_ids, (chosen,))
        event = self.store.load_event(chosen)
        self.assertEqual(event.event.kind, "DIVIDEND")
        self.assertEqual(len(event.positions), 1, "Nettobetrag der gewählten Reportbuchung bleibt einzige Geldposition")

    def _two_depots_on_cash(self):
        """Zwei Depots mit demselben Verrechnungskonto: Das Depot ist über das Geldkonto nicht eindeutig."""
        second = self.store.save_account(AccountInput(
            "Zweitdepot", "position", "depot", "comdirect", reference_account_id=self.cash.account_id,
            identifiers=(AccountIdentifier("depot_number", "comdirect", "654321"),)), None)
        third = self.store.save_account(AccountInput(
            "Drittdepot", "position", "depot", "comdirect", reference_account_id=self.cash.account_id), None)
        return second, third

    def _attributions(self, event_id):
        connection = self.store.connect()
        try:
            return sorted(((row[0], row[1]) for row in connection.execute(
                "SELECT instrument_id,depot_account_id FROM event_instrument_attributions WHERE event_id=?", (event_id,))),
                          key=lambda value: (value[0], value[1] or ""))
        finally:
            connection.close()

    def test_income_document_depot_number_assigns_instrument_and_depot_despite_ambiguous_cash_account(self):
        """V10-121: Depotnummer der Gutschrift bestimmt das Depot; Reportzeile allein bleibt „Depot offen“."""
        self._two_depots_on_cash()
        booked = self._book_report_rows(["01.07.2026 01.07.2026 Kupon DE0008474511 Abr.Betrag Brutto 8,00 EUR +7,00"],
                                        "507,00", "attr-report.pdf")
        event_id, = booked.created_event_ids
        self.assertEqual(self._attributions(event_id), [(self.instrument.instrument_id, None)])
        self.assertEqual(self.workflow.get_transaction(event_id).instrument_attributions, ((self.instrument.instrument_id, None),))
        found = self.workflow.search_transactions(Search(instrument_ids=(self.instrument.instrument_id,)))
        self.assertEqual([item.event_id for item in found.items], [event_id])
        self.assertEqual(found.items[0].instrument_ids, (self.instrument.instrument_id,))

        income = self._upload(self._GROSS_INCOME.replace("Valuta 01.07.2026", "Depotnummer: 123456\nValuta 01.07.2026"), "attr-income.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((income.document.document_id,))).job_id, 10)
        linked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "attr-income"))
        self.assertEqual(linked.linked_event_ids, (event_id,))
        self.assertIn((self.instrument.instrument_id, self.depot.account_id), self._attributions(event_id))
        self.assertEqual(self.workflow.get_transaction(event_id).instrument_attributions,
                         ((self.instrument.instrument_id, self.depot.account_id),), "Depot offen entfällt, sobald ein Depot belegt ist")
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "attr-income-rollback"))
        self.assertEqual(self._attributions(event_id), [(self.instrument.instrument_id, None)])

    def test_tax_notice_parked_before_income_credit_follows_when_credit_links_to_report_row(self):
        """Nutzerbefund 13.11.: Steuermitteilung offen, Reportzeile vorhanden; die später verknüpfte Gutschrift macht sie zum Ertrag
        und die Steuermitteilung wird automatisch zugeordnet (auch ohne neu angelegte Buchung)."""
        from portman_v10.infrastructure.preview_codec import encode_preview

        booked = self._book_report_rows(["01.07.2026 01.07.2026 Kupon DE0008474511 Abr.Betrag Brutto 8,00 EUR +7,00"],
                                        "507,00", "tax-late-report.pdf")
        event_id, = booked.created_event_ids
        job, preview = self._undecided_preview("tax-late-notice.pdf")
        item = self._tax_notice_item(preview, date(2026, 7, 1), (("depot_number", "123456"), ("depot_bank", "comdirect")))
        self.assertEqual(self.store.tax_information_targets(item), (), "Reportzeile ohne Gutschrift ist noch keine Ertragsbuchung")
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        parked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "tax-late-notice"))
        tax_assignment, = parked.parked_assignment_ids

        income = self._upload(self._GROSS_INCOME.replace("Valuta 01.07.2026", "Depotnummer: 123456\nValuta 01.07.2026"), "tax-late-income.pdf")
        income_job = self.workflow.wait(self.workflow.start_import(ImportStart((income.document.document_id,))).job_id, 10)
        linked = self.workflow.commit_import(CommitImport(income_job.import_id, self.workflow.get_import_preview(income_job.import_id).revision,
                                                          "tax-late-income"))
        self.assertEqual((linked.created_event_ids, linked.linked_event_ids[:1]), ((), (event_id,)))
        assigned = {value.assignment_id: value for value in self.workflow.list_document_assignments("assigned", assigned_by="auto").items}
        self.assertEqual(assigned[tax_assignment].assigned_event_id, event_id)
        self.assertIn(("other", "exemption_order_used", ExactValue("0.5"), "EUR"),
                      {value[:4] for value in self.store.get_transaction(event_id).component_details})

    def test_fee_booking_names_instrument_and_depot_follows_later_purchase(self):
        """V10-121: Entgeltzeile mit ISIN → Instrument; Depot offen, bis der Kauf das Depot eindeutig belegt."""
        second, _third = self._two_depots_on_cash()
        booked = self._book_report_rows(["01.07.2026 01.07.2026 Entgelte DE0008474511 Depotentgelt -1,50",
                                         "01.07.2026 01.07.2026 Kartenzahlung BAECKEREI -2,00"], "496,50", "attr-fee.pdf")
        fee = next(event_id for event_id in booked.created_event_ids if "Entgelte" in self.store.load_event(event_id).event.original_text)
        other = next(event_id for event_id in booked.created_event_ids if event_id != fee)
        self.assertEqual(self._attributions(fee), [(self.instrument.instrument_id, None)])
        self.assertEqual(self._attributions(other), [], "Buchung ohne bekannte WKN/ISIN bleibt ohne Instrument")

        connection = self.store.connect()
        try:
            with connection:
                event_id = uuid4().hex
                connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES(?,?,?,?,?,1)",
                                   (event_id, "BUY", "2026-06-01", "Kauf Zweitdepot", "complete"))
                connection.execute("INSERT INTO positions(position_id,event_id,account_id,instrument_id,quantity_decimal,effective_date) VALUES(?,?,?,?,?,?)",
                                   (uuid4().hex, event_id, second.account_id, self.instrument.instrument_id, "1", "2026-06-01"))
                SQLiteStore._refresh_open_instrument_depots(connection, (self.instrument.instrument_id,))
        finally:
            connection.close()
        self.assertEqual(self._attributions(fee), [(self.instrument.instrument_id, second.account_id)])

    def test_migration_backfill_attributes_existing_bookings_by_instrument_named_in_text(self):
        """V10-121: Nachtrag für Bestandsdaten (Migration 0037) über WKN/ISIN im Originaltext."""
        booked = self._book_report_rows(["01.07.2026 01.07.2026 Entgelte DE0008474511 Depotentgelt -1,50"], "498,50", "attr-backfill.pdf")
        fee, = booked.created_event_ids
        connection = self.store.connect()
        try:
            with connection:
                connection.execute("DELETE FROM event_instrument_attributions")
                SQLiteStore._backfill_instrument_attributions(connection)
        finally:
            connection.close()
        self.assertEqual(self._attributions(fee), [(self.instrument.instrument_id, None)])

    _SAVINGS_PLAN_ROWS = ["29.06.2026 29.06.2026 Wertpapiere DE0008474511 Sparplan -126,50",
                          "30.06.2026 30.06.2026 Wertpapiere IE00B4L5Y983 Sparplan -126,50"]

    def test_parked_purchase_is_assigned_to_savings_plan_row_naming_its_security(self):
        """V10-124: Zwei gleich hohe Sparplanraten (29./30.06.), Abrechnung mit Valuta 01.07.: die WKN/ISIN entscheidet."""
        other = self.store.save_instrument(InstrumentInput("Weltfonds", "fund", isin="IE00B4L5Y983"), None)
        uploaded = self._upload(COMDIRECT_BUY, "plan-buy-first.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        parked = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "plan-buy-first"))
        self.assertEqual(len(parked.parked_assignment_ids), 1)
        booked = self._book_report_rows(self._SAVINGS_PLAN_ROWS, "247,00", "plan-report.pdf")
        own = next(event_id for event_id in booked.created_event_ids if "DE0008474511" in self.store.load_event(event_id).event.original_text)
        foreign = next(event_id for event_id in booked.created_event_ids if event_id != own)
        self.assertIn(own, booked.linked_event_ids)
        self.assertNotIn(foreign, booked.linked_event_ids)
        event = self.store.load_event(own)
        self.assertEqual(event.event.kind, "BUY")
        self.assertEqual({(position.amount.text if position.amount else None, position.quantity.text if position.quantity else None)
                          for position in event.positions}, {("-126.5", None), (None, "0.125")},
                         "Geldposition der Reportbuchung bleibt einzige; Stückposition ergänzt")
        self.assertEqual(self._attributions(foreign), [(other.instrument_id, None)])

    def test_later_report_row_for_other_security_is_not_a_conflict_with_linked_purchase(self):
        """V10-124 Regression: gleich hohe Rate eines anderen Wertpapiers zwei Tage nach einem verknüpften Kauf ist neue Buchung."""
        self.store.save_instrument(InstrumentInput("Weltfonds", "fund", isin="IE00B4L5Y983"), None)
        uploaded = self._upload(COMDIRECT_BUY, "plan-regression-buy.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "plan-regression-buy"))
        first = self._book_report_rows(["29.06.2026 29.06.2026 Wertpapiere DE0008474511 Sparplan -126,50"], "373,50", "plan-regression-1.pdf")
        self.assertEqual(self.store.load_event(first.created_event_ids[0]).event.kind, "BUY")
        upload = self._upload("comdirect\nFinanzreport Nr. 151 per 02.07.2026\nGirokonto DE00000000000000000001\n"
                              "Alter Saldo 01.07.2026 373,50\n01.07.2026 01.07.2026 Wertpapiere IE00B4L5Y983 Sparplan -126,50\n"
                              "Neuer Saldo 02.07.2026 247,00", "plan-regression-2.pdf")
        second = self.workflow.wait(self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10)
        item = next(value for value in self.workflow.get_import_preview(second.import_id).items if value.movements)
        self.assertFalse([value for value in item.conflicts if value.code == ErrorCode.SOURCE_CONFLICT],
                         "andere ISIN im Text: kein Treffer mit dem Kauf vom 29.06.")

    def test_purchase_after_savings_plan_report_links_to_row_naming_its_security(self):
        """V10-124: Report zuerst, Abrechnung danach: automatische Zuordnung zur Zeile mit derselben ISIN."""
        self.store.save_instrument(InstrumentInput("Weltfonds", "fund", isin="IE00B4L5Y983"), None)
        booked = self._book_report_rows(self._SAVINGS_PLAN_ROWS, "247,00", "plan-report-first.pdf")
        own = next(event_id for event_id in booked.created_event_ids if "DE0008474511" in self.store.load_event(event_id).event.original_text)
        uploaded = self._upload(COMDIRECT_BUY, "plan-buy-after.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        state = self.workflow.get_import_review_state(job.import_id).items[0]
        self.assertEqual((state.automatic_action, state.automatic_target_id), ("link", own))
        report = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "plan-buy-after"))
        self.assertEqual(report.linked_event_ids, (own,))
        self.assertEqual(self.store.load_event(own).event.kind, "BUY")

    def test_instrument_result_sums_costs_fees_and_unclassified_bookings_per_depot(self):
        """V10-125: Anschaffungskosten aus Tranche, Provision aus Beleg, Entgeltzeile als nicht eingeordnet; exakt, je Depot."""
        _upload, job, preview = self._ready_preview(name="result-buy.pdf")
        bought = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "result-buy"))
        self.assertEqual(len(bought.created_event_ids), 1)
        self._book_report_rows(["03.07.2026 03.07.2026 Entgelte DE0008474511 Depotentgelt -1,50"], "498,50", "result-fee.pdf")
        result = self.workflow.get_instrument_result(self.instrument.instrument_id, date(2026, 12, 31))
        depots = {value.depot_account_id: value for value in result.depots}
        self.assertEqual(set(depots), {self.depot.account_id, None}, "Entgelt: Girokonto ohne Depotverknüpfung → Depot offen")
        lines = {(line.category, line.subtype, line.currency): line for line in depots[self.depot.account_id].lines}
        self.assertEqual(lines[("acquisition_cost", None, "EUR")].amount.display(2), "126.50")
        self.assertEqual(lines[("fee", "provision", "EUR")].amount.display(2), "1.50")
        self.assertNotIn(("unclassified_cash", "debit", "EUR"), lines)
        unclassified, = depots[None].lines
        self.assertEqual((unclassified.category, unclassified.amount.display(2), unclassified.count, unclassified.completeness),
                         ("unclassified_cash", "-1.50", 1, "complete"))
        earlier = self.workflow.get_instrument_result(self.instrument.instrument_id, date(2026, 6, 30))
        self.assertEqual(earlier.depots, (), "Stichtag vor dem Kauf: nichts belegt")

    def _activity_event(self, event_id, kind, day, cash=None, quantity=None, components=()):
        positions = []
        if cash is not None:
            positions.append(PositionInput(f"{event_id}-cash", self.cash.account_id, day, currency="EUR", amount=ExactValue(cash)))
        if quantity is not None:
            positions.append(PositionInput(f"{event_id}-qty", self.depot.account_id, day,
                                           instrument_id=self.instrument.instrument_id, quantity=ExactValue(quantity)))
        self.store.save_event(PersistedEventInput(EventInput(event_id, kind, day), tuple(positions), components=tuple(
            ComponentInput(f"{event_id}-{index}", component_type, ExactValue(amount) if amount is not None else None, "EUR",
                           subtype, (f"{event_id}-evidence-{index}",))
            for index, (component_type, amount, subtype) in enumerate(components))))

    def test_imported_printed_price_keeps_trade_currency(self):
        from portman_v10.domain.rational import RationalAmount

        text = COMDIRECT_BUY.replace("Provision EUR", "Ausführungskurs USD 1054,32\nProvision EUR")
        _, job, preview = self._ready_preview(text, "printed-price.pdf")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "printed-price-commit"))
        for page in (self.workflow.list_instrument_activities(self.instrument.instrument_id),
                     self.workflow.list_depot_activities(self.depot.account_id)):
            activity, = page.items
            self.assertEqual((activity.unit_price, activity.unit_price_currency, activity.unit_price_source),
                             (RationalAmount.from_decimal("1054.32"), "USD", "printed"))
            self.assertEqual(activity.currency, "EUR")

    def test_instrument_activities_list_quantity_amount_fees_taxes_and_unit_price(self):
        """V10-177: Kurs je Stück aus Betrag und belegten Gebühren/Steuern; unbekannter Einzelwert → unbekannt, nie 0."""
        from portman_v10.domain.rational import RationalAmount

        _upload, job, _preview = self._ready_preview(name="activity-list.pdf")
        self._activity_event("act-buy", "BUY", date(2026, 7, 1), "-101.5", "4", (("fee", "1.5", "provision"),))
        self._activity_event("act-sell", "SELL", date(2026, 8, 1), "47.25", "-2",
                             (("fee", "2", "provision"), ("tax", "0.75", "CAPITAL_GAINS_TAX")))
        self._activity_event("act-buy-unknown-fee", "BUY", date(2026, 8, 2), "-30", "1", (("fee", None, "provision"),))
        self._activity_event("act-buy-no-fee", "BUY", date(2026, 8, 3), "-30", "3")
        self._activity_event("act-dividend", "DIVIDEND", date(2026, 9, 1), "8", None,
                             (("gross", "10", "gross_amount"), ("tax", "2", "WITHHOLDING_TAX")))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) "
                               "VALUES('act-dividend',?,?,?)", (job.import_id, self.depot.account_id, self.instrument.instrument_id))

        page = self.workflow.list_instrument_activities(self.instrument.instrument_id)
        items = {item.event_id: item for item in page.items}
        self.assertEqual([item.event_id for item in page.items],
                         ["act-dividend", "act-buy-no-fee", "act-buy-unknown-fee", "act-sell", "act-buy"], "neueste zuerst")
        self.assertEqual(page.total_count, 5)
        buy = items["act-buy"]
        self.assertEqual((buy.quantity.text, buy.amount.text, buy.currency, buy.fees.text, buy.taxes, buy.depot_account_id),
                         ("4", "-101.5", "EUR", "1.5", None, self.depot.account_id))
        self.assertEqual(buy.unit_price, RationalAmount.from_decimal("25"), "(101,50 − 1,50) ÷ 4")
        self.assertEqual((buy.unit_price_source, buy.unit_price_currency), ("calculated", "EUR"))
        sell = items["act-sell"]
        self.assertEqual(sell.unit_price, RationalAmount.from_decimal("25"), "(47,25 + 2 + 0,75) ÷ 2")
        self.assertEqual((sell.fees.text, sell.taxes.text), ("2", "0.75"))
        self.assertIsNone(items["act-buy-unknown-fee"].fees)
        self.assertIsNone(items["act-buy-unknown-fee"].unit_price, "unbekannte Gebühr: Kurs unbekannt")
        self.assertEqual(items["act-buy-no-fee"].unit_price, RationalAmount.from_decimal("10"))
        dividend = items["act-dividend"]
        self.assertEqual((dividend.gross.text, dividend.taxes.text, dividend.amount.text, dividend.quantity, dividend.unit_price,
                          dividend.depot_account_id), ("10", "2", "8", None, None, self.depot.account_id))

        only_buys = self.workflow.list_instrument_activities(self.instrument.instrument_id, kinds=("BUY",), limit=2)
        self.assertEqual([item.event_id for item in only_buys.items], ["act-buy-no-fee", "act-buy-unknown-fee"])
        self.assertEqual(only_buys.total_count, 3)
        rest = self.workflow.list_instrument_activities(self.instrument.instrument_id, ("BUY",), only_buys.next_cursor, 2)
        self.assertEqual(([item.event_id for item in rest.items], rest.next_cursor), (["act-buy"], None))
        self._activity_event("act-later", "BUY", date(2026, 10, 1), "-1", "1")
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.list_instrument_activities(self.instrument.instrument_id, ("BUY",), only_buys.next_cursor, 2)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_instrument_report_history_returns_report_values_and_return_per_report_date(self):
        """V10-178: Stand je Finanzreport-Stichtag; Rendite = G/V ÷ Kaufwert laut Report; fehlender Wert → keine Rendite."""
        from portman_v10.domain.rational import RationalAmount

        upload, _job, _preview = self._ready_preview(name="report-history.pdf")
        document_id = upload.document.document_id
        with self.store.transaction() as connection:
            for report_id, day, values in (
                    ("rep-1", "2026-03-31", ("10", "50", "500", "400", "100")),
                    ("rep-2", "2026-06-30", ("10", "45", "450", None, None)),
                    ("rep-3", "2026-12-31", ("12", "60", "720", "480", "240"))):
                connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                                   "VALUES(?,?,?,?,?,1)", (report_id, report_id, document_id, self.depot.account_id, day))
                quantity, price, market, purchase, gain = values
                connection.execute(
                    "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,evidence_ids_json,"
                    "price_decimal,price_currency,price_date,market_value_decimal,market_value_currency,purchase_value_decimal,"
                    "purchase_value_currency,gain_loss_decimal,gain_loss_currency) VALUES(?,?,?,?,'[]',?,'EUR',?,?,'EUR',?,?,?,?)",
                    (report_id, self.instrument.instrument_id, "pos", quantity, price, day, market, purchase,
                     "EUR" if purchase else None, gain, "EUR" if gain else None))
        history = self.workflow.get_instrument_report_history(self.instrument.instrument_id, date(2026, 12, 30))
        self.assertEqual([(point.as_of, point.market_value.text, point.price.text) for point in history.points],
                         [(date(2026, 3, 31), "500", "50"), (date(2026, 6, 30), "450", "45")], "nur bis zum Stichtag")
        first, second = history.points
        self.assertEqual((first.report_return, first.currency, first.depot_account_id),
                         (RationalAmount.from_decimal("0.25"), "EUR", self.depot.account_id))
        self.assertIsNone(second.report_return, "ohne Kaufwert keine Rendite")
        self.assertIsNone(second.purchase_value)

    def test_income_overview_per_year_depot_and_instrument_with_totals(self):
        """V10-179: Erträge je Jahr aus der Depotaktivität; unbekanntes Brutto bleibt unbekannt bzw. macht Summen unvollständig."""
        _upload, job, _preview = self._ready_preview(name="income-overview.pdf")
        self._activity_event("inc-2025", "DIVIDEND", date(2025, 5, 2), "8", None,
                             (("gross", "10", "gross_amount"), ("tax", "2", "WITHHOLDING_TAX")))
        self._activity_event("inc-2026-a", "DIVIDEND", date(2026, 5, 4), "4.5", None, (("gross", "6", "gross_amount"),))
        self._activity_event("inc-2026-b", "DIVIDEND", date(2026, 11, 2), "3", None)  # ohne Brutto: unbekannt
        self._activity_event("inc-2027", "DIVIDEND", date(2027, 1, 5), "99", None)  # nach dem Stichtag
        self._activity_event("inc-buy", "BUY", date(2025, 4, 1), "-50", "2", (("fee", "1", "provision"),))
        with self.store.transaction() as connection:
            connection.executemany(
                "INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                ((event_id, job.import_id, self.depot.account_id, self.instrument.instrument_id)
                 for event_id in ("inc-2025", "inc-2026-a", "inc-2026-b", "inc-2027", "inc-buy")))

        overview = self.workflow.get_income_overview(date(2026, 12, 31))
        rows = {line.year: line for line in overview.instruments}
        self.assertEqual(set(rows), {2025, 2026}, "Kauf ist kein Ertrag; 2027 liegt nach dem Stichtag")
        self.assertEqual((rows[2025].gross.amount.text, rows[2025].gross.completeness, rows[2025].net.amount.text,
                          rows[2025].booking_count, rows[2025].depot_account_id, rows[2025].instrument_id),
                         ("10", "complete", "8", 1, self.depot.account_id, self.instrument.instrument_id))
        self.assertEqual((rows[2026].net.amount.text, rows[2026].net.completeness, rows[2026].booking_count),
                         ("7.5", "complete", 2))
        self.assertEqual((rows[2026].gross.amount.text, rows[2026].gross.completeness), ("6", "incomplete"),
                         "fehlendes Brutto einer Buchung: nur Teilsumme, als unvollständig markiert, nie 6 + 0 als vollständig")
        grand, = overview.grand_totals
        self.assertEqual((grand.year, grand.currency, grand.net.amount.text, grand.net.completeness, grand.booking_count),
                         (None, "EUR", "15.5", "complete", 3))
        self.assertEqual((grand.gross.amount.text, grand.gross.completeness), ("16", "incomplete"))
        depot_total, = overview.depot_totals
        self.assertEqual((depot_total.depot_account_id, depot_total.net.amount.text), (self.depot.account_id, "15.5"))
        self.assertEqual([(line.year, line.net.amount.text) for line in overview.totals], [(2026, "7.5"), (2025, "8")])
        same = self.workflow.get_depot_activity(self.depot.account_id, self.instrument.instrument_id,
                                                date(2026, 12, 31), date(2026, 1, 1))
        self.assertEqual({(line.category, line.amount.text if line.amount else None) for line in same.lines
                          if line.category == "net"}, {("net", "7.5")}, "gleiche Regeln wie get_depot_activity")

    def test_instrument_ter_is_set_validated_cleared_and_kept_by_master_data_edit(self):
        """V10-180: TER-Satz mit Revision; ungültige Werte abgelehnt; Stammdatenpflege lässt ihn unverändert."""
        instrument = self.workflow.get_instrument(self.instrument.instrument_id)
        self.assertIsNone(instrument.ter_percent, "ohne Pflege unbekannt, nicht 0")
        saved = self.workflow.set_instrument_ter(instrument.instrument_id, ExactValue("0.20"), instrument.revision)
        self.assertEqual((saved.ter_percent.text, saved.revision), ("0.2", instrument.revision + 1))
        for wrong in ("-0.1", "100.5"):
            with self.assertRaises(ApplicationError) as invalid:
                self.workflow.set_instrument_ter(instrument.instrument_id, ExactValue(wrong), saved.revision)
            self.assertEqual(invalid.exception.code, ErrorCode.VALIDATION_ERROR)
        with self.assertRaises(ApplicationError) as stale:
            self.workflow.set_instrument_ter(instrument.instrument_id, ExactValue("0.3"), instrument.revision)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        renamed = self.workflow.save_instrument(InstrumentInput("Neuer Name", saved.asset_type, saved.isin, saved.wkn,
                                                                saved.instrument_id, saved.identifiers), saved.revision)
        self.assertEqual(renamed.ter_percent.text, "0.2", "Stammdatenpflege überschreibt den TER-Satz nicht")
        cleared = self.workflow.set_instrument_ter(instrument.instrument_id, None, renamed.revision)
        self.assertIsNone(cleared.ter_percent)
        audit = self.workflow.list_audit_changes(entity_type="instrument", entity_id=instrument.instrument_id)
        self.assertGreaterEqual(len(audit.items), 3)

    def test_depot_development_per_year_with_trades_income_fees_and_ter_estimate(self):
        """V10-180: Käufe/Verkäufe/sonstige Geldbuchungen, Erträge, Steuern, Gebühren, Marktwert laut Report, TER-Schätzung."""
        upload, job, _preview = self._ready_preview(name="depot-development.pdf")
        missing_ter = self.workflow.save_instrument(InstrumentInput("Fonds ohne TER", "ETF", isin="IE00B4L5Y983"), None)
        stock = self.workflow.save_instrument(InstrumentInput("Aktie", "stock", isin="DE0007164600"), None)
        etf = self.workflow.get_instrument(self.instrument.instrument_id)
        self.workflow.set_instrument_ter(etf.instrument_id, ExactValue("0.2"), etf.revision)
        self._activity_event("dev-buy", "BUY", date(2025, 3, 1), "-101.5", "4", (("fee", "1.5", "provision"),))
        self._activity_event("dev-sell", "SELL", date(2026, 2, 1), "47.25", "-2", (("fee", "2", "provision"),
                                                                                    ("tax", "0.75", "CAPITAL_GAINS_TAX")))
        self._activity_event("dev-dividend", "DIVIDEND", date(2026, 5, 2), "8", None,
                             (("gross", "10", "gross_amount"), ("tax", "2", "WITHHOLDING_TAX")))
        self._activity_event("dev-plan", "CASH_BOOKING", date(2026, 6, 1), "-50", None)
        self._activity_event("dev-later", "BUY", date(2027, 1, 4), "-10", "1")
        with self.store.transaction() as connection:
            connection.executemany(
                "INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
                ((event_id, job.import_id, self.depot.account_id, self.instrument.instrument_id)
                 for event_id in ("dev-buy", "dev-sell", "dev-dividend", "dev-plan", "dev-later")))
            for report_id, day, complete, rows in (
                    ("dev-rep-2025", "2025-12-31", 1, ((self.instrument.instrument_id, "500"),)),
                    ("dev-rep-2026", "2026-06-30", 1, ((self.instrument.instrument_id, "450"), (missing_ter.instrument_id, "100"),
                                                       (stock.instrument_id, "300")))):
                connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                                   "VALUES(?,?,?,?,?,?)", (report_id, report_id, upload.document.document_id, self.depot.account_id, day, complete))
                for index, (instrument_id, market) in enumerate(rows):
                    connection.execute(
                        "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,evidence_ids_json,"
                        "market_value_decimal,market_value_currency) VALUES(?,?,?,?,'[]',?,'EUR')",
                        (report_id, instrument_id, f"pos-{index}", "1", market))

        development = self.workflow.get_depot_development(self.depot.account_id, date(2026, 12, 31))
        years = {year.year: year for year in development.years}
        self.assertEqual([year.year for year in development.years], [2026, 2025], "neuestes zuerst; 2027 nach dem Stichtag")
        old, new = years[2025], years[2026]
        text = lambda value: (value.amount.text if value.amount is not None else None, value.completeness)  # noqa: E731
        self.assertEqual((text(old.purchases), text(old.sales), text(old.cash_flow), text(old.other_cash)),
                         (("-101.5", "complete"), ("0", "complete"), ("-101.5", "complete"), ("0", "complete")))
        self.assertEqual([(fee.subtype, text(fee.amount)) for fee in old.fees], [("provision", ("1.5", "complete"))])
        self.assertEqual((text(old.market_value_end), old.market_value_as_of, text(old.ter_estimate)),
                         (("500", "complete"), date(2025, 12, 31), ("1", "complete")))
        self.assertEqual(text(old.market_value_change), (None, "unknown"), "kein Vorjahresreport")
        self.assertEqual((text(new.sales), text(new.income_net), text(new.income_gross), text(new.taxes)),
                         (("47.25", "complete"), ("8", "complete"), ("10", "complete"), ("2.75", "complete")))
        self.assertEqual((text(new.cash_flow), text(new.other_cash)), (("5.25", "complete"), ("-50", "complete")),
                         "Geldfluss 47,25 + 8 − 50; Sparrate als sonstige Geldbuchung")
        self.assertEqual((text(new.market_value_end), text(new.market_value_change)), (("850", "complete"), ("350", "complete")))
        self.assertEqual(text(new.ter_estimate), ("0.9", "incomplete"), "0,2 % × 450; Fonds ohne TER → unvollständig, Aktie ohne TER zählt nicht")
        self.assertEqual(new.ter_missing_instrument_ids, (missing_ter.instrument_id,))
        partial = self.workflow.get_depot_development(self.depot.account_id, date(2026, 6, 30))
        self.assertEqual(text(partial.years[0].ter_estimate)[0], "0.45", "laufendes Jahr anteilig: 181/365 × 0,90")

        timeline = self.workflow.list_depot_activities(self.depot.account_id)
        self.assertEqual([item.event_id for item in timeline.items], ["dev-later", "dev-plan", "dev-dividend", "dev-sell", "dev-buy"])
        self.assertTrue(all(item.instrument_id == self.instrument.instrument_id for item in timeline.items))
        only_income = self.workflow.list_depot_activities(self.depot.account_id, ("DIVIDEND",))
        self.assertEqual([item.event_id for item in only_income.items], ["dev-dividend"])

    def test_parked_document_can_be_dismissed_and_delete_removes_it(self):
        from portman_v10.application.contracts import DismissDocumentAssignment

        source = ("comdirect\nAbrechnung Dividendengutschrift\nZu Ihren Gunsten EUR 8,00\n"
                  "Stk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\n"
                  "IBAN DE00000000000000000001\nValuta 01.07.2026\nReferenz: DIV-PARK-001")
        uploaded = self._upload(source, "parked-dividend.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        parked = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "parked-dividend"))
        assignment_id, = parked.parked_assignment_ids
        listed, = self.workflow.list_document_assignments().items
        self.assertEqual((listed.kind, listed.instrument_id, listed.security_name), ("DIVIDEND", self.instrument.instrument_id, "Fonds"))
        dismissed = self.workflow.dismiss_document_assignment(DismissDocumentAssignment(assignment_id, listed.revision))
        self.assertEqual((dismissed.status, dismissed.revision), ("dismissed", listed.revision + 1))
        self.assertEqual(self.workflow.list_document_assignments().items, ())
        self.assertEqual(len(self.workflow.list_document_assignments("dismissed").items), 1)
        audit = self.workflow.list_audit_changes(entity_type="document_assignment", entity_id=assignment_id)
        self.assertEqual([change.operation for change in audit.items], ["update"])

        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "rollback-dismissed"))
        revision = self.workflow.list_imports().data_revision
        self.assertEqual(self.workflow.delete_imports((job.import_id,), revision, "delete-dismissed"), 1)
        self.assertEqual(self.workflow.list_document_assignments("dismissed").items, ())

    def test_finanzreport_automatically_links_exact_income_credit_and_records_notice(self):
        income_source = ("comdirect\nAbrechnung Ertragsgutschrift\nZinsgutschrift EUR 5,00\n"
                         "Zu Ihren Gunsten EUR 5,00\nIBAN DE00000000000000000001\nValuta 01.07.2026")
        income_upload, income_job, income_preview = self._ready_preview(income_source, "income-primary.pdf")
        income = self.workflow.commit_import(CommitImport(income_job.import_id, income_preview.revision, "income-primary-commit"))
        event_id = income.created_event_ids[0]
        report_source = ("comdirect\nFinanzreport Nr. 133 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 100,00\n01.07.2026 01.07.2026 Ertragsgutschrift +5,00\n"
                         "Neuer Saldo 01.07.2026 105,00")
        report_upload = self._upload(report_source, "income-report-evidence.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(report_job.import_id)
        item = next(value for value in preview.items if value.movements)
        self.assertIn(event_id, {value.related_event_id for value in item.conflicts})
        linked = self.workflow.commit_import(CommitImport(report_job.import_id, preview.revision, "income-report-link"))
        self.assertEqual(linked.linked_event_ids, (event_id,))
        self.assertEqual(len(self.store.load_event(event_id).positions), 1)
        self.assertEqual(set(self.store.load_event(event_id).document_ids), {income_upload.document.document_id, report_upload.document.document_id})
        summary = self.workflow.get_transaction(event_id).summary
        self.assertIn("Automatisch zugeordnet: eindeutiger passender Vorgang wurde als Zweitbeleg verknüpft.", summary.notices)
        rollback = self.workflow.preview_rollback(RollbackSelection((report_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "rollback-auto-income-report-link"))
        self.assertNotIn("Automatisch zugeordnet: eindeutiger passender Vorgang wurde als Zweitbeleg verknüpft.",
                         self.workflow.get_transaction(event_id).summary.notices)
        self.assertEqual(self.store.load_event(event_id).document_ids, (income_upload.document.document_id,))

    def test_finanzreport_exact_cash_rows_link_to_existing_sale_and_redemption(self):
        sources = (
            ("sale", "Wertpapierverkauf", "SELL", "10,00"),
            ("redemption", "Abrechnung Einlösung", "REDEMPTION", "11,00"),
        )
        expected_ids = {}
        for name, heading, expected_kind, amount in sources:
            source = (f"comdirect\n{heading}\nStk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\n"
                      f"Depotnummer: 123456\nIBAN DE00000000000000000001\nZu Ihren Gunsten EUR {amount}\n"
                      "Valuta 01.07.2026")
            upload, job, preview = self._ready_preview(source, f"{name}-report-primary.pdf")
            committed = self.workflow.commit_import(
                CommitImport(job.import_id, preview.revision, f"{name}-report-primary-commit"),
            )
            event_id, = committed.created_event_ids
            self.assertEqual(self.store.load_event(event_id).event.kind, expected_kind)
            expected_ids[name] = (event_id, upload.document.document_id)

        report_source = ("comdirect\nFinanzreport Nr. 922 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 100,00\n"
                         "01.07.2026 01.07.2026 Wertpapierverkauf +10,00\n"
                         "01.07.2026 01.07.2026 Einlösung +11,00\n"
                         "Neuer Saldo 01.07.2026 121,00")
        report_upload = self._upload(report_source, "sale-redemption-finanzreport.pdf")
        report_job = self.workflow.wait(
            self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10,
        )
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report_items = tuple(item for item in report_preview.items if item.movements)
        self.assertEqual(len(report_items), 2)
        report_state = self.workflow.get_import_review_state(report_job.import_id)
        self.assertTrue(report_state.commit_ready)
        for item in report_items:
            targets = {value.related_event_id for value in item.conflicts if value.related_event_id}
            self.assertEqual(len(targets), 1)
            target_id = next(iter(targets))
            self.assertEqual(self.store.preview_auto_action(item), ("link", target_id))
            candidate_state = next(value for value in report_state.items if value.candidate_id == item.candidate_id)
            self.assertEqual((candidate_state.automatic_action, candidate_state.automatic_target_id), ("link", target_id))
            self.assertTrue(candidate_state.resolved)
        linked = self.workflow.commit_import(
            CommitImport(report_job.import_id, report_preview.revision, "sale-redemption-report-links"),
        )
        self.assertCountEqual(linked.linked_event_ids, (expected_ids["sale"][0], expected_ids["redemption"][0]))
        self.assertEqual(linked.created_event_ids, ())
        self.assertEqual(len(self.store.search_transactions(Search()).items), 2)
        for event_id, document_id in expected_ids.values():
            self.assertEqual(set(self.store.load_event(event_id).document_ids),
                             {document_id, report_upload.document.document_id})

        report_first_source = ("comdirect\nFinanzreport Nr. 923 per 02.07.2026\nGirokonto DE00000000000000000001\n"
                               "Alter Saldo 01.07.2026 100,00\n"
                               "02.07.2026 02.07.2026 Wertpapierverkauf +20,00\n"
                               "02.07.2026 02.07.2026 Einlösung +21,00\n"
                               "Neuer Saldo 02.07.2026 141,00")
        report_first_upload = self._upload(report_first_source, "sale-redemption-report-first.pdf")
        report_first_job = self.workflow.wait(
            self.workflow.start_import(ImportStart((report_first_upload.document.document_id,))).job_id, 10,
        )
        report_first_preview = self.workflow.get_import_preview(report_first_job.import_id)
        report_first_items = tuple(item for item in report_first_preview.items if item.movements)
        self.assertEqual(len(report_first_items), 2)
        for item in report_first_items:
            state = self.workflow.get_import_review_state(report_first_job.import_id)
            candidate_state = next(value for value in state.items if value.candidate_id == item.candidate_id)
            self.assertIn("accept_unmatched", candidate_state.allowed_actions)
            current_preview = self.workflow.get_import_preview(report_first_job.import_id)
            report_first_preview = self.workflow.resolve_import_item(
                report_first_job.import_id,
                ConflictDecision(item.candidate_id, "accept_unmatched", candidate_revision=item.revision),
                current_preview.revision,
            )
        report_first_commit = self.workflow.commit_import(CommitImport(
            report_first_job.import_id, report_first_preview.revision, "sale-redemption-report-first-commit",
        ))
        report_first_ids = {}
        for event_id in report_first_commit.created_event_ids:
            cash_position = next(position for position in self.store.load_event(event_id).positions
                                 if position.amount is not None)
            report_first_ids[{"20": "sale", "21": "redemption"}[cash_position.amount.text]] = event_id
        self.assertEqual(len(report_first_ids), 2)

        for name, heading, expected_kind, amount in (
            ("sale", "Wertpapierverkauf", "SELL", "20,00"),
            ("redemption", "Abrechnung Einlösung", "REDEMPTION", "21,00"),
        ):
            with self.subTest(order="report-first", kind=expected_kind):
                source = (f"comdirect\n{heading}\nStk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\n"
                          f"Depotnummer: 123456\nIBAN DE00000000000000000001\nZu Ihren Gunsten EUR {amount}\n"
                          "Valuta 02.07.2026")
                upload = self._upload(source, f"{name}-report-first-complement.pdf")
                job = self.workflow.wait(
                    self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10,
                )
                preview = self.workflow.get_import_preview(job.import_id)
                item, = preview.items
                target_id = report_first_ids[name]
                self.assertEqual(
                    self.store.preview_auto_action(item), ("link", target_id),
                    (item.plugin_id, item.handler_id, item.kind, item.review_status, item.missing_codes,
                     item.warnings, item.conflicts),
                )
                review = self.workflow.get_import_review_state(job.import_id)
                self.assertTrue(review.commit_ready)
                candidate_state, = review.items
                self.assertEqual((candidate_state.automatic_action, candidate_state.automatic_target_id),
                                 ("link", target_id))
                self.assertTrue(candidate_state.resolved)
                linked_second = self.workflow.commit_import(
                    CommitImport(job.import_id, preview.revision, f"{name}-report-first-complement-commit"),
                )
                self.assertEqual(linked_second.created_event_ids, ())
                self.assertEqual(linked_second.linked_event_ids, (target_id,))
                self.assertEqual(self.store.load_event(target_id).event.kind, expected_kind)
                self.assertEqual(set(self.store.load_event(target_id).document_ids), {
                    report_first_upload.document.document_id, upload.document.document_id,
                })
        self.assertEqual(len(self.store.search_transactions(Search()).items), 4)

    def test_finanzreport_first_then_income_credit_automatically_complements_same_event(self):
        report_source = ("comdirect\nFinanzreport Nr. 137 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 100,00\n01.07.2026 01.07.2026 Ertragsgutschrift +5,00\n"
                         "Neuer Saldo 01.07.2026 105,00")
        report_upload = self._upload(report_source, "income-report-first.pdf")
        report_job = self.workflow.wait(self.workflow.start_import(ImportStart((report_upload.document.document_id,))).job_id, 10)
        report_preview = self.workflow.get_import_preview(report_job.import_id)
        report = self.workflow.commit_import(CommitImport(report_job.import_id, report_preview.revision, "income-report-first-commit"))
        event_id = report.created_event_ids[0]

        income_source = ("comdirect\nAbrechnung Ertragsgutschrift\nZinsgutschrift EUR 5,00\n"
                         "Zu Ihren Gunsten EUR 5,00\nIBAN DE00000000000000000001\nValuta 01.07.2026")
        income_upload = self._upload(income_source, "income-credit-second.pdf")
        income_job = self.workflow.wait(self.workflow.start_import(ImportStart((income_upload.document.document_id,))).job_id, 10)
        income_preview = self.workflow.get_import_preview(income_job.import_id)
        income_item = income_preview.items[0]
        self.assertIn(event_id, {conflict.related_event_id for conflict in income_item.conflicts})
        self.assertEqual(self.store.preview_auto_action(income_item), ("link", event_id))
        linked = self.workflow.commit_import(CommitImport(income_job.import_id, income_preview.revision, "income-credit-second-commit"))

        self.assertEqual(linked.linked_event_ids, (event_id,))
        self.assertEqual(len(self.store.search_transactions(Search()).items), 1)
        stored = self.store.load_event(event_id)
        self.assertEqual(stored.event.kind, "DIVIDEND")
        self.assertEqual(len(stored.positions), 1)
        self.assertEqual(set(stored.document_ids), {report_upload.document.document_id, income_upload.document.document_id})
        rollback = self.workflow.preview_rollback(RollbackSelection((income_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "income-credit-second-rollback"))
        restored = self.store.load_event(event_id)
        self.assertEqual(restored.event.kind, "CASH_BOOKING")
        self.assertEqual(restored.document_ids, (report_upload.document.document_id,))

    def test_two_identical_purchases_remain_separate_and_report_match_stays_ambiguous(self):
        first_source = COMDIRECT_BUY + "\nReferenz: ORDER-IDENTICAL-001"
        second_source = COMDIRECT_BUY + "\nReferenz: ORDER-IDENTICAL-002"
        _, first_job, first_preview = self._ready_preview(first_source, "identical-buy-1.pdf")
        first = self.workflow.commit_import(CommitImport(first_job.import_id, first_preview.revision, "identical-buy-1"))
        _, second_job, second_preview = self._ready_preview(second_source, "identical-buy-2.pdf")
        second = self.workflow.commit_import(CommitImport(second_job.import_id, second_preview.revision, "identical-buy-2"))
        self.assertNotEqual(first.created_event_ids, second.created_event_ids)

        report_source = ("comdirect\nFinanzreport Nr. 132 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                         "Alter Saldo 30.06.2026 1000,00\n01.07.2026 01.07.2026 Wertpapierkauf -126,50\n"
                         "Neuer Saldo 01.07.2026 873,50")
        upload = self._upload(report_source, "identical-buys-report.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        report_item = next(value for value in preview.items if value.movements)
        targets = {conflict.related_event_id for conflict in report_item.conflicts if conflict.related_event_id}
        self.assertEqual(targets, {first.created_event_ids[0], second.created_event_ids[0]})
        self.assertEqual(report_item.disposition, "conflict")
        self.assertEqual(self.store.preview_auto_action(report_item, preview.items), ("ignore", None))
        review = self.workflow.get_import_review_state(job.import_id)
        report_state = next(value for value in review.items if value.candidate_id == report_item.candidate_id)
        self.assertTrue(review.commit_ready)
        self.assertEqual(report_state.automatic_action, "ignore")
        def counts():
            connection = self.store.connect()
            try:
                return dict(connection.execute("SELECT kind,count(*) FROM events GROUP BY kind").fetchall())
            finally:
                connection.close()
        before = counts()
        self.assertEqual(before["BUY"], 2)
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "identical-buys-report"))
        self.assertEqual((report.created_event_ids, report.linked_event_ids), ((), ()))
        recorded = {value.candidate_id: value.decision.decision for value in self.workflow.get_import_preview(job.import_id).decisions}
        self.assertEqual(recorded[report_item.candidate_id], "ignore", "bleibt im Import als ignoriert sichtbar")
        self.assertEqual(counts(), {**before, "opening_balance": 1}, "nur der Anfangsbestand aus „Alter Saldo“, keine Buchung")

    def test_executable_comdirect_handler_registry_is_fully_listed(self):
        from portman_parsers.registry import default_registry

        handlers = {(plugin.plugin_id, item.handler_id) for plugin in default_registry().metadata()
                    if plugin.plugin_id in {"user.comdirect-ertraege", "comdirect.finanzreport", "portfolio-performance.comdirect"}
                    for item in plugin.handlers if default_registry().handler_status(plugin.plugin_id, item.handler_id) == "IMPLEMENTED"}
        # Parser 0.10.9: einloesung_steuer (V10-151); 0.17.0: depotuebersicht (V10-184);
        # 0.21.0: ertragsthesaurierung (Information) und depotausgang (Übertragsseite) – Auftrag 4.40/4.42.
        # 0.29.0: freistellungsauftrag_aenderung (Steuererstattung nach Änderung des Freistellungsauftrags, Auftrag 4.57).
        # 0.30.0: geschaeftsvorgang_steuer (Steuermitteilung zur Neuabrechnung, Auftrag 4.58).
        # 0.34.0: steuerkorrektur (Steuerkorrektur Vorjahr mit Jahresstand, Auftrag 4.55).
        # 0.38.0: kostenreport_jahr (Ex-post-Kostenausweis, Information, Auftrag 4.68).
        # Parser 0.63.0: Hauptversammlung als Informationsbeleg; neue PARTIAL-Handler zählen hier nicht mit.
        # Parser 0.66.0: jahressteuerbescheinigung (Jahressummen laut Bank, Information, P6).
        self.assertEqual(len(handlers), 30)
        self.assertIn(("user.comdirect-ertraege", "jahressteuerbescheinigung"), handlers)
        self.assertIn(("user.comdirect-ertraege", "hauptversammlung"), handlers)
        self.assertIn(("user.comdirect-ertraege", "kostenreport_jahr"), handlers)
        self.assertIn(("user.comdirect-ertraege", "steuerkorrektur"), handlers)
        self.assertIn(("user.comdirect-ertraege", "freistellungsauftrag_aenderung"), handlers)
        self.assertIn(("user.comdirect-ertraege", "geschaeftsvorgang_steuer"), handlers)
        self.assertIn(("user.comdirect-ertraege", "ertragsthesaurierung"), handlers)
        self.assertIn(("user.comdirect-ertraege", "depotausgang"), handlers)
        self.assertIn(("comdirect.finanzreport", "depotuebersicht"), handlers)
        self.assertIn(("user.comdirect-ertraege", "verkauf_investmentfonds_steuer"), handlers)
        self.assertIn(("user.comdirect-ertraege", "einloesung_steuer"), handlers)

    def test_exemption_order_change_notice_is_tax_information_without_cash_4_57(self):
        source = "\n".join((
            "comdirect", "Steuerliche Behandlung: Änderung Freistellungsauftrag vom 03.01.2026",
            "Zu Ihren Gunsten vor Steuern:", "EUR 0,00", "in Anspruch genommener Freistellungsauftrag", "EUR 0,72",
            "Steuerbemessungsgrundlage nach Verlustverrechnung", "EUR -0,72", "Kapitalertragsteuer", "EUR 0,18",
            "erstattete Steuern", "EUR 0,18", "Die Gutschrift erfolgt mit Valuta 05.12.2026 auf Konto EUR", ""))
        uploaded = self.workflow.upload_document(DocumentUpload("fsa-aenderung.pdf", make_text_pdf(source)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(preview.documents[0].handler_id, "freistellungsauftrag_aenderung")
        item, = preview.items
        self.assertEqual(item.review_status, "information")
        self.assertEqual(dict(item.references).get("tax_notice_kind"), "TAX_REFUND")
        components = {component.kind: component.amount.text for component in item.components if component.amount is not None}
        self.assertEqual((components.get("actually_withheld_tax"), components.get("exemption_order_used")), ("-0.18", "0.72"))

    def test_pp_derived_comdirect_plugins_are_parsed_when_selected_by_registry(self):
        from portman_parsers.registry import default_registry
        from portman_parsers.extraction import extract_pdf

        source = "comdirect\nWertpapierverkauf\nStk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\nDepotnummer: 123456\nIBAN DE00000000000000000001\nZu Ihren Gunsten EUR 10,00\nValuta 01.07.2026"
        path = self.root / "pp-derived-sale.pdf"
        path.write_bytes(make_text_pdf(source))
        detection = default_registry().select(extract_pdf(str(path)))
        self.assertIsNotNone(detection)
        uploaded = self.workflow.upload_document(DocumentUpload("pp-derived-sale.pdf", path.read_bytes()))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(preview.documents[0].handler_id, detection.handler_id)
        self.assertEqual(preview.items[0].review_status, "needs_review")

    def test_all_pp_comdirect_handlers_parse_synthetic_pdf_through_registered_plugin(self):
        from portman_parsers.extraction import extract_pdf
        from portman_parsers.registry import default_registry
        from portman_parsers.validation import validate_parsed_document

        samples = {
            "wertpapierkauf": ("Wertpapierkauf\nStk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\nDepotnummer: 123456\nIBAN DE00000000000000000001\nZu Ihren Lasten EUR 10,00\nValuta 01.07.2026", "BUY", "-10", "1"),
            "wertpapierverkauf": ("Wertpapierverkauf\nStk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\nDepotnummer: 123456\nIBAN DE00000000000000000001\nZu Ihren Gunsten EUR 10,00\nValuta 01.07.2026", "SELL", "10", "-1"),
            "einloesung": ("Abrechnung Einlösung\nStk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511\nDepotnummer: 123456\nIBAN DE00000000000000000001\nZu Ihren Gunsten EUR 10,00\nValuta 01.07.2026", "REDEMPTION", "10", "-1"),
            "dividendengutschrift": ("Abrechnung Dividendengutschrift\nZu Ihren Gunsten EUR 5,00\nDepotnummer: 123456\nIBAN DE00000000000000000001\nValuta 01.07.2026", "DIVIDEND", "5", None),
            "ertragsgutschrift": ("Abrechnung Ertragsgutschrift\nZinsgutschrift EUR 5,00\nZu Ihren Gunsten EUR 5,00\nIBAN DE00000000000000000001\nValuta 01.07.2026", "DIVIDEND", "5", None),
            "investment_ausschuettung": ("Steuerliche Behandlung: Investment-Ausschüttung\nKapitalertragsteuer EUR 1,00\nSteuerbemessungsgrundlage EUR 4,00", "TAX_NOTICE", None, None),
            "dividende_steuer_inland": ("Steuerliche Behandlung: Dividende\nKapitalertragsteuer EUR 1,00\nSteuerbemessungsgrundlage EUR 4,00", "TAX_NOTICE", None, None),
            "vorabpauschale": ("Steuerliche Behandlung: Vorabpauschale\nVorabpauschale EUR 5,00\nKapitalertragsteuer EUR 1,00", "ADVANCE_TAX", None, None),
            "finanzreport": ("Finanzreport Nr. 123 per 01.07.2026\nGirokonto DE00000000000000000001\nAlter Saldo 01.06.2026 100,00\nNeuer Saldo 01.07.2026 110,00", None, None, None),
        }
        registry = default_registry()
        plugin_id = "portfolio-performance.comdirect"
        plugin = registry.plugin(plugin_id)
        with TemporaryDirectory() as directory:
            for handler, (body, expected_kind, cash_amount, quantity_amount) in samples.items():
                with self.subTest(handler=handler):
                    path = Path(directory) / f"pp-{handler}.pdf"
                    path.write_bytes(make_text_pdf(f"comdirect\n{body}"))
                    document = extract_pdf(str(path))
                    detections = plugin.detect(document)
                    self.assertEqual(len(detections), 1)
                    detection = detections[0]
                    self.assertEqual(detection.handler_id, handler)
                    result = registry.parse(document, detection)
                    self.assertEqual((result.plugin_id, result.handler_id), (plugin_id, handler))
                    self.assertTrue(result.evidence)
                    self.assertEqual(validate_parsed_document(result), ())
                    if expected_kind:
                        self.assertEqual(len(result.events), 1)
                        event = result.events[0]
                        self.assertEqual(event.kind, expected_kind)
                        self.assertEqual([format(m.amount.normalize(), "f") for m in event.cash_movements], [cash_amount] if cash_amount is not None else [])
                        self.assertEqual([format(m.quantity.normalize(), "f") for m in event.security_movements], [quantity_amount] if quantity_amount is not None else [])
                    else:
                        self.assertFalse(result.events)

    def test_default_registry_prefers_comdirect_specific_plugins_over_pp_aliases(self):
        from portman_parsers.extraction import extract_pdf
        from portman_parsers.registry import default_registry

        samples = {
            "wertpapierkauf": "Wertpapierkauf",
            "wertpapierverkauf": "Wertpapierverkauf",
            "einloesung": "Abrechnung Einlösung",
            "dividendengutschrift": "Abrechnung Dividendengutschrift",
            "ertragsgutschrift": "Abrechnung Ertragsgutschrift",
            "investment_ausschuettung": "Steuerliche Behandlung: Investment-Ausschüttung",
            "dividende_steuer_inland": "Steuerliche Behandlung: Dividende",
            "vorabpauschale": "Steuerliche Behandlung: Vorabpauschale",
        }
        registry = default_registry()
        with TemporaryDirectory() as directory:
            for handler, title in samples.items():
                with self.subTest(handler=handler):
                    path = Path(directory) / f"registry-{handler}.pdf"
                    path.write_bytes(make_text_pdf(f"comdirect\n{title}"))
                    document = extract_pdf(str(path))
                    candidates = registry.detect(document)
                    selected = registry.select(document)
                    self.assertIn(("portfolio-performance.comdirect", handler), {(item.plugin_id, item.handler_id) for item in candidates})
                    self.assertEqual((selected.plugin_id, selected.handler_id), ("user.comdirect-ertraege", handler))

            report_path = Path(directory) / "registry-finanzreport.pdf"
            report_path.write_bytes(make_text_pdf("comdirect\nFinanzreport Nr. 125 per 01.07.2026"))
            report = registry.select(extract_pdf(str(report_path)))
            self.assertEqual((report.plugin_id, report.handler_id), ("comdirect.finanzreport", "finanzreport"))

    def test_conflicting_account_hint_is_visible_and_does_not_override_source(self):
        other = self.store.save_account(AccountInput("Other Giro", "cash", "checking", "comdirect", "EUR"), None)
        uploaded = self._upload()
        job = self.workflow.start_import(ImportStart((uploaded.document.document_id,), account_hint=other.account_id))
        self.workflow.wait(job.job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        cash = next(movement for movement in item.movements if movement.movement_type == "cash")
        self.assertEqual(cash.account_id, self.cash.account_id)
        self.assertEqual(cash.account_assignment, "conflict")
        self.assertTrue(item.conflicts)
        self.assertNotIn(other.account_id, item.account_ids)

    def test_preview_decisions_are_revisioned_and_do_not_change_parser_facts(self):
        uploaded = self._upload()
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item_before = preview.items[0]
        decision = ConflictDecision(item_before.candidate_id, "ignore")
        updated = self.workflow.resolve_import_item(job.import_id, decision, preview.revision)
        self.assertEqual(updated.revision, preview.revision + 1)
        self.assertEqual(updated.items[0], item_before)
        self.assertEqual(updated.decisions[0].decision, decision)
        self.assertEqual(updated.decisions[0].candidate_revision, item_before.revision)
        self.assertEqual(updated.decisions[0].preview_revision, preview.revision)
        repeated = self.workflow.resolve_import_item(job.import_id, decision, preview.revision)
        self.assertEqual(repeated.revision, updated.revision)

    def test_mixed_valid_and_invalid_documents_keep_each_result(self):
        good = self._upload()
        bad = self.workflow.upload_document(DocumentUpload("broken.pdf", b"not a PDF"))
        start = self.workflow.start_import(ImportStart((good.document.document_id, bad.document.document_id)))
        result = self.workflow.wait(start.job_id, 10)
        self.assertEqual(result.state, "needs_review")
        by_name = {item.name: item for item in self.workflow.get_import_document_results(start.job_id)}
        self.assertEqual(by_name["comdirect.pdf"].status, "needs_review")
        self.assertEqual(by_name["broken.pdf"].status, "failed")
        self.assertEqual(by_name["broken.pdf"].error_code, ErrorCode.INVALID_DOCUMENT)
        self.assertEqual(len(self.workflow.get_import_preview(start.import_id).items), 1)

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_incomplete_purchase_keeps_missing_amounts_unknown(self, _link):
        uploaded = self._upload("comdirect\nWertpapierkauf", "incomplete.pdf")
        job = self.workflow.start_import(ImportStart((uploaded.document.document_id,)))
        self.assertEqual(self.workflow.wait(job.job_id, 10).state, "needs_review")
        document_result = self.workflow.get_import_document_results(job.job_id)[0]
        self.assertEqual(document_result.status, "needs_review")
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.assertEqual(item.suggested_kind, "BUY")
        self.assertEqual(item.review_status, "needs_review")
        self.assertEqual(item.movements, ())
        self.assertEqual(item.amounts, ())
        self.assertTrue(item.missing_fields)
        review = self.workflow.get_import_review_state(job.import_id)
        state, = review.items
        self.assertEqual(state.allowed_actions, ("ignore",))
        self.assertIsNone(state.automatic_action)
        self.assertFalse(review.commit_ready)
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "incomplete-purchase-open"))

        ignored = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(item.candidate_id, "ignore", candidate_revision=item.revision),
            preview.revision,
        )
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        committed = self.workflow.commit_import(CommitImport(job.import_id, ignored.revision, "incomplete-purchase-ignored"))
        self.assertEqual(committed.created_event_ids, ())

    def test_empty_text_pdf_and_encrypted_pdf_have_distinct_errors(self):
        empty = self.workflow.upload_document(DocumentUpload("empty.pdf", make_text_pdf(" ")))
        encrypted = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.encrypt("test-password")
        writer.write(encrypted)
        locked = self.workflow.upload_document(DocumentUpload("locked.pdf", encrypted.getvalue()))
        job = self.workflow.start_import(ImportStart((empty.document.document_id, locked.document.document_id)))
        self.workflow.wait(job.job_id, 10)
        results = {item.name: item for item in self.workflow.get_import_document_results(job.job_id)}
        self.assertEqual(results["empty.pdf"].error_code, ErrorCode.INCOMPLETE_RESULT)
        self.assertIn("PDFium", results["empty.pdf"].warning_messages[0])
        self.assertEqual(results["locked.pdf"].error_code, ErrorCode.ENCRYPTED_DOCUMENT)

    def test_encrypted_pdf_password_is_transient_and_hidden_from_repr(self):
        source = BytesIO(make_text_pdf("unbekanntes geschütztes Dokument"))
        encrypted = BytesIO()
        writer = PdfWriter()
        writer.append(PdfReader(source))
        writer.encrypt("test-password")
        writer.write(encrypted)
        upload = DocumentUpload("protected.pdf", encrypted.getvalue(), password="test-password")
        self.assertNotIn("test-password", repr(upload))
        stored = self.workflow.upload_document(upload)
        job = self.workflow.start_import(ImportStart((stored.document.document_id,)))
        self.workflow.wait(job.job_id, 10)
        result, = self.workflow.get_import_document_results(job.job_id)
        self.assertEqual(result.status, "unsupported")
        self.assertNotIn(stored.document.document_id, self.workflow._document_passwords)
        self.assertNotIn(b"test-password", self.store.path.read_bytes())

    def test_cleanup_removes_only_owned_temporary_upload_files(self):
        owned = self.root / "documents" / ".incoming" / ("a" * 32 + ".tmp")
        unrelated = self.root / "documents" / "unrelated.tmp"
        owned.write_bytes(b"partial")
        unrelated.write_bytes(b"preserve")
        self.assertEqual(self.workflow.cleanup_temporary_files(), 1)
        self.assertFalse(owned.exists())
        self.assertTrue(unrelated.exists())

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_unsupported_document_does_not_create_candidate_or_booking(self, _link):
        uploaded = self._upload("unbekannte Beispielbank\nMitteilung", "unknown.pdf")
        job = self.workflow.start_import(ImportStart((uploaded.document.document_id,)))
        self.assertEqual(self.workflow.wait(job.job_id, 10).state, "needs_review")
        result = self.workflow.get_import_document_results(job.job_id)[0]
        self.assertEqual(result.status, "unsupported")
        self.assertEqual(self.workflow.get_import_preview(job.import_id).items, ())

        unapproved = self._upload("comdirect\nWertpapierverkauf\nStk. 1,000 DE0008474511\nZu Ihren Gunsten EUR 10,00", "sale.pdf")
        sale_job = self.workflow.start_import(ImportStart((unapproved.document.document_id,)))
        self.workflow.wait(sale_job.job_id, 10)
        sale_result = self.workflow.get_import_document_results(sale_job.job_id)[0]
        self.assertEqual(sale_result.status, "needs_review")
        self.assertEqual(sale_result.handler_id, "wertpapierverkauf")
        sale_preview = self.workflow.get_import_preview(sale_job.import_id)
        self.assertEqual(sale_preview.items[0].review_status, "needs_review")
        self.assertTrue(sale_preview.items[0].movements)

    @patch("portman_v10.infrastructure.document_storage.os.link",
           side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
    def test_review_unreleased_candidate_only_allows_ignore_and_commit_does_not_book_it(self, _link):
        from portman_v10.infrastructure.preview_codec import encode_preview

        uploaded = self._upload(COMDIRECT_BUY, "unreleased-handler.pdf")
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        movement = replace(item.movements[0], account_id=None, account_assignment="unresolved")
        candidate = replace(
            item, plugin_id="unreleased.test-plugin", handler_id="unreleased-handler",
            movements=(movement,), account_ids=(), review_status="needs_review", disposition="unclassified",
            missing_fields=("Parserhandler nicht freigegeben",), missing_codes=("HANDLER_NOT_RELEASED",),
        )
        candidate, = self.workflow._classify_candidates((candidate,))
        preview = replace(preview, items=(candidate,))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(preview))

        review = self.workflow.get_import_review_state(job.import_id)
        state, = review.items
        self.assertEqual(state.allowed_actions, ("ignore",))
        self.assertEqual(state.blocker_code, "HANDLER_NOT_RELEASED")
        self.assertIsNone(state.automatic_action)
        self.assertFalse(review.commit_ready)
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "unreleased-candidate"))

        ignored = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(candidate.candidate_id, "ignore", candidate_revision=candidate.revision),
            preview.revision,
        )
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        committed = self.workflow.commit_import(CommitImport(job.import_id, ignored.revision, "unreleased-candidate-ignored"))
        self.assertEqual(committed.created_event_ids, ())

    def test_information_only_comdirect_document_is_not_a_booking_candidate(self):
        source = "comdirect\nKosteninformation zum Wertpapiergeschäft 10,00 EUR"
        uploaded = self._upload(source, "mifid.pdf")
        job = self.workflow.start_import(ImportStart((uploaded.document.document_id,)))
        self.assertEqual(self.workflow.wait(job.job_id, 10).state, "needs_review")
        result = self.workflow.get_import_document_results(job.job_id)[0]
        self.assertEqual(result.status, "information")
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(len(preview.items), 1)
        self.assertEqual(preview.items[0].review_status, "information")
        self.assertFalse(preview.items[0].movements)
        self.assertTrue(all(not component.counts_as_movement for component in preview.items[0].components))
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertTrue(review.commit_ready)
        self.assertEqual(review.items[0].allowed_actions, ("ignore",))

    def test_review_treats_error_and_duplicate_file_candidates_as_terminal_info(self):
        from portman_v10.infrastructure.preview_codec import encode_preview

        for status in ("error", "duplicate_file"):
            with self.subTest(status=status):
                uploaded = self._upload(
                    COMDIRECT_BUY + f"\nReferenz: REVIEW-{status.upper()}", f"review-{status}.pdf",
                )
                job = self.workflow.wait(
                    self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10,
                )
                preview = self.workflow.get_import_preview(job.import_id)
                candidate = replace(preview.items[0], review_status=status)
                self.store.replace_import_preview_items(
                    job.import_id, preview.revision, encode_preview(replace(preview, items=(candidate,))),
                )
                state = self.workflow.get_import_review_state(job.import_id)
                candidate_state, = state.items
                self.assertTrue(state.commit_ready)
                self.assertEqual(candidate_state.group, "info")
                self.assertTrue(candidate_state.resolved)
                self.assertIsNone(candidate_state.automatic_action)
                self.assertEqual(candidate_state.allowed_actions, ("ignore",))
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "information-only-review"))
        self.assertEqual(committed.event_ids, ())

    def test_queued_and_in_parser_cancellation_are_cooperative(self):
        entered, release = Event(), Event()

        class GateParser:
            package_version = "0.7.0"
            api_version = "0.6"
            schema_version = "1.6.0"

            def parse_path(self, document_id, path, name, account_hint=None, password=None):
                entered.set()
                release.wait(5)
                result = ImportDocumentResult(document_id, name, "parsed", "synthetic", "test", "1", "handler", "1.6.0")
                return result, (), ()

        self.workflow.parser = GateParser()
        first = self._upload(name="first.pdf")
        second = self.workflow.upload_document(DocumentUpload("second.pdf", make_text_pdf("comdirect\nunknown")))
        running = self.workflow.start_import(ImportStart((first.document.document_id,)))
        self.assertTrue(entered.wait(5))
        queued = self.workflow.start_import(ImportStart((second.document.document_id,)))
        cancelled_queued = self.workflow.cancel_job(queued.job_id, queued.revision)
        self.assertEqual(cancelled_queued.state, "cancelled")
        self.assertEqual(self.workflow.get_import_document_results(queued.job_id)[0].status, "cancelled")
        running_now = self.workflow.get_job(running.job_id)
        requested = self.workflow.cancel_job(running.job_id, running_now.revision)
        self.assertTrue(requested.cancel_requested)
        release.set()
        self.assertEqual(self.workflow.wait(running.job_id, 10).state, "cancelled")
        self.assertEqual(self.workflow.get_import_document_results(running.job_id)[0].status, "cancelled")

    def test_parser_failures_log_traceback_with_ids_but_without_file_name(self):
        def handler_failure(document_id, path, name, account_hint=None, password=None):
            try:
                raise TypeError("Handlerdetail 4711")
            except TypeError as error:
                raise ApplicationError(ErrorCode.PARSER_ERROR, "Ausgewählter Parserhandler ist fehlgeschlagen") from error

        def unexpected_failure(document_id, path, name, account_hint=None, password=None):
            raise TypeError("Adapterdetail 0815")

        class FailingParser:
            package_version = "0.7.0"
            api_version = "0.6"
            schema_version = "1.6.0"
            parse_path = None

        for parse_path, detail, stored_message in (
            (handler_failure, "Handlerdetail 4711", "Ausgewählter Parserhandler ist fehlgeschlagen"),
            # V10-234: Der Ausnahmetext ist Ablehnungsgrund im gespeicherten Ergebnis (Ablehnungsprotokoll); das Log bleibt ohne
            # Dateinamen (unten geprüft).
            (unexpected_failure, "Adapterdetail 0815", "Unerwarteter Fehler (TypeError) bei der Dokumentverarbeitung: Adapterdetail 0815"),
        ):
            with self.subTest(detail=detail):
                FailingParser.parse_path = staticmethod(parse_path)
                self.workflow.parser = FailingParser()
                uploaded = self._upload(name=f"Konto-DE00000000000000000099-{uuid4().hex}.pdf")
                with self.assertLogs("portman_v10.infrastructure.import_workflow", level="ERROR") as logs:
                    job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)

                result = self.workflow.get_import_document_results(job.job_id)[0]
                self.assertEqual((result.status, result.error_code, result.warning_messages), ("failed", ErrorCode.PARSER_ERROR, (stored_message,)))
                logged = "\n".join(logs.output)
                self.assertIn(job.job_id, logged)
                self.assertIn(uploaded.document.document_id, logged)
                self.assertIn(f"TypeError: {detail}", logged)
                self.assertNotIn("DE00000000000000000099", logged)

    def test_expected_application_errors_are_not_logged_as_parser_failures(self):
        class EncryptedParser:
            package_version = "0.7.0"
            api_version = "0.6"
            schema_version = "1.6.0"

            def parse_path(self, document_id, path, name, account_hint=None, password=None):
                raise ApplicationError(ErrorCode.ENCRYPTED_DOCUMENT, "PDF ist passwortgeschützt.") from ValueError("intern")

        self.workflow.parser = EncryptedParser()
        uploaded = self._upload(name="geschuetzt.pdf")
        with self.assertNoLogs("portman_v10.infrastructure.import_workflow", level="ERROR"):
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        self.assertEqual(self.workflow.get_import_document_results(job.job_id)[0].error_code, ErrorCode.ENCRYPTED_DOCUMENT)

    def test_unfinished_jobs_are_marked_failed_after_restart_without_retry(self):
        upload = self._upload()
        abandoned = ImportJob("abandoned-job", "abandoned-import", "queued", 0, 1, document_count=1)
        self.store.create_import_job(abandoned, (upload.document.document_id,), None, "0.7.0", "0.6", "1.6.0")
        self.workflow.close()
        self.workflow = ImportWorkflow(SQLiteStore(self.root / "v10.sqlite"), self.root)
        recovered = self.workflow.get_job(abandoned.job_id)
        self.assertEqual(recovered.state, "failed")
        self.assertEqual(recovered.error_code, ErrorCode.JOB_INTERRUPTED)
        self.assertEqual(self.workflow.get_import_document_results(abandoned.job_id)[0].error_code, ErrorCode.JOB_INTERRUPTED)


if __name__ == "__main__":
    unittest.main()
