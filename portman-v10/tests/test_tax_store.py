import hashlib
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path

from portman_v10.application.contracts import (
    ApplicationError, ErrorCode, ExecuteRollback, ExemptionOrderInput, RollbackSelection,
    TaxConsumptionInput, TaxSubjectInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.sqlite_store import SQLiteStore


class TaxStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="portman-v10-tax-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = SQLiteStore(self.root / "tax.sqlite")
        self.store.migrate()
        with self.store.transaction() as connection:
            for account_id in ("giro-a", "depot-a", "giro-b"):
                connection.execute(
                    "INSERT INTO accounts(account_id,name,kind,subtype,institution,currency,active,revision) VALUES(?,?, 'cash','checking','Bank A','EUR',1,1)",
                    (account_id, account_id),
                )
            for index in range(1, 5):
                content = f"synthetic tax source {index}".encode()
                connection.execute(
                    "INSERT INTO documents(document_id,sha256,original_name,relative_path,media_type,imported_at) VALUES(?,?,?,?,?,?)",
                    (f"tax-doc-{index}", hashlib.sha256(content).hexdigest(), f"tax-{index}.pdf", f"documents/{index}.pdf", "application/pdf", "2026-01-01T00:00:00+00:00"),
                )

    def _subject(self):
        return self.store.save_tax_subject(TaxSubjectInput("comdirect:owner-a", "Person A", ("giro-a", "depot-a"), None))

    def test_tax_subjects_keep_owners_separate_and_revision_account_mapping(self):
        first = self._subject()
        second = self.store.save_tax_subject(TaxSubjectInput("comdirect:owner-a", "Person B", ("giro-b",), None))
        self.assertNotEqual(first.tax_subject_id, second.tax_subject_id)
        self.assertEqual(self.store.get_tax_subject(first.tax_subject_id).account_ids, ("depot-a", "giro-a"))
        updated = self.store.save_tax_subject(TaxSubjectInput(
            first.bank_owner_context, first.owner_label, ("giro-a",), first.revision, first.tax_subject_id,
        ))
        self.assertEqual(updated.revision, 2)
        self.assertEqual(updated.account_ids, ("giro-a",))
        with self.assertRaises(ApplicationError) as stale:
            self.store.save_tax_subject(TaxSubjectInput(
                first.bank_owner_context, first.owner_label, ("giro-a",), first.revision, first.tax_subject_id,
            ))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_list_tax_subjects_pages_stably_with_shared_accounts_and_revision(self):
        first = self._subject()
        second = self.store.save_tax_subject(TaxSubjectInput("zbank-b:owner-b", "Person B", ("giro-a", "giro-b"), None))
        page = self.store.list_tax_subjects(limit=1)
        self.assertEqual(page.items[0].tax_subject_id, first.tax_subject_id)
        self.assertEqual(page.items[0].account_ids, ("depot-a", "giro-a"))
        self.assertIsNotNone(page.next_cursor)
        following = self.store.list_tax_subjects(cursor=page.next_cursor, limit=1)
        self.assertEqual(following.items[0].tax_subject_id, second.tax_subject_id)
        self.assertEqual(following.items[0].account_ids, ("giro-a", "giro-b"))
        self.assertEqual(following.data_revision, page.data_revision)
        self.store.save_tax_subject(TaxSubjectInput("bank-c:owner-c", "Person C", ("giro-b",), None))
        with self.assertRaises(ApplicationError) as stale:
            self.store.list_tax_subjects(cursor=page.next_cursor, limit=1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_manual_tax_changes_are_audited_and_import_facts_keep_import_origin(self):
        subject = self._subject()
        first_subject_change = self.store.list_audit_changes("tax_subject", subject.tax_subject_id)
        self.assertEqual(first_subject_change.items[0].operation, "create")
        self.assertIn('"owner_label":"Person A"', first_subject_change.items[0].after_json)
        updated_subject = self.store.save_tax_subject(TaxSubjectInput(
            subject.bank_owner_context, "Person A neu", ("giro-a",), subject.revision, subject.tax_subject_id,
        ))
        subject_changes = self.store.list_audit_changes("tax_subject", subject.tax_subject_id)
        self.assertEqual(len(subject_changes.items), 2)
        self.assertEqual(subject_changes.items[0].operation, "update")
        self.assertIn('"owner_label":"Person A"', subject_changes.items[0].before_json)

        order = self.store.save_exemption_order(ExemptionOrderInput(
            updated_subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.store.save_exemption_order(ExemptionOrderInput(
            updated_subject.tax_subject_id, 2026, date(2026, 7, 1), None, ExactValue("750"), order.revision,
        ))
        order_changes = self.store.list_audit_changes("exemption_order", f"{subject.tax_subject_id}:2026")
        self.assertEqual([item.operation for item in order_changes.items], ["update", "create"])
        self.assertIn('"amount":"1000"', order_changes.items[0].before_json)

        manual_fact = TaxConsumptionInput(subject.tax_subject_id, 2026, ExactValue("15"), "individual", date(2026, 4, 1),
                                          "complete", "manual-tax-fact", ("tax-doc-1",))
        self.store.save_tax_consumption(manual_fact)
        self.store.save_tax_consumption(manual_fact)
        manual_changes = self.store.list_audit_changes("tax_consumption")
        self.assertEqual(len(manual_changes.items), 1)
        self.assertEqual(manual_changes.items[0].operation, "create")

        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('audit-tax-import','2026-06-01T00:00:00+00:00','committed',1)")
        imported_fact = TaxConsumptionInput(subject.tax_subject_id, 2026, ExactValue("20"), "individual", date(2026, 5, 1),
                                            "complete", "imported-tax-fact", ("tax-doc-2",), "audit-tax-import")
        self.store.save_tax_consumption(imported_fact)
        self.assertEqual(len(self.store.list_audit_changes("tax_consumption").items), 1)

    def test_order_history_is_effective_by_date_and_data_revisioned(self):
        subject = self._subject()
        first = self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        second = self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 7, 1), None, ExactValue("750"), first.revision,
        ))
        june = self.store.get_tax_summary(subject.tax_subject_id, 2026, date(2026, 6, 30))
        december = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual((june.order.amount, june.order.revision), (ExactValue("1000"), 1))
        self.assertEqual((december.order.amount, december.order.revision), (ExactValue("750"), 2))
        self.assertGreater(december.data_revision, june.data_revision - 2)
        self.assertEqual(second.revision, 2)
        with self.assertRaises(ApplicationError) as stale:
            self.store.save_exemption_order(ExemptionOrderInput(
                subject.tax_subject_id, 2026, date(2026, 8, 1), None, ExactValue("500"), first.revision,
            ))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_summary_combines_individuals_after_cumulative_without_double_counting(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        facts = (
            ("event-a", "individual", "100", date(2026, 3, 1), "tax-doc-1"),
            ("event-b", "individual", "50", date(2026, 5, 1), "tax-doc-2"),
            ("event-b", "individual", "50", date(2026, 5, 1), "tax-doc-3"),
            ("midyear", "cumulative", "120", date(2026, 6, 30), "tax-doc-4"),
            ("event-c", "individual", "20", date(2026, 8, 1), "tax-doc-1"),
        )
        for event_key, meaning, amount, as_of, document_id in facts:
            self.store.save_tax_consumption(TaxConsumptionInput(
                subject.tax_subject_id, 2026, ExactValue(amount), meaning, as_of, "complete",
                event_key, (document_id,),
            ))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual(summary.used, ExactValue("140"))
        self.assertEqual(summary.available, ExactValue("860"))
        self.assertEqual(summary.source_as_of, date(2026, 8, 1))
        self.assertEqual(summary.completeness, "complete")
        self.assertEqual(len(summary.consumptions), 4)

    def test_unknown_or_conflicting_consumption_never_becomes_zero(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.store.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, None, "individual", date(2026, 4, 1), "unknown", "unknown-event", ("tax-doc-1",),
        ))
        unknown = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertIsNone(unknown.used)
        self.assertIsNone(unknown.available)
        self.assertEqual(unknown.completeness, "incomplete")

        for amount, document_id in (("30", "tax-doc-2"), ("40", "tax-doc-3")):
            self.store.save_tax_consumption(TaxConsumptionInput(
                subject.tax_subject_id, 2026, ExactValue(amount), "cumulative", date(2026, 6, 30), "complete",
                "conflicting-bank-snapshot", (document_id,),
            ))
        conflict = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertIsNone(conflict.used)
        self.assertIsNone(conflict.available)
        self.assertEqual(conflict.completeness, "incomplete")

    def test_incomplete_known_consumption_does_not_claim_remaining_allowance(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.store.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, ExactValue("125"), "individual", date(2026, 4, 1), "incomplete",
            "partial-statement", ("tax-doc-1",),
        ))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual(summary.used, ExactValue("125"))
        self.assertIsNone(summary.available)
        self.assertEqual(summary.completeness, "incomplete")

    def test_undated_individual_is_not_added_after_cumulative_baseline(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.store.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, ExactValue("30"), "individual", None, "complete",
            "undated-individual", ("tax-doc-1",),
        ))
        self.store.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, ExactValue("100"), "cumulative", date(2026, 6, 30), "complete",
            "dated-cumulative", ("tax-doc-2",),
        ))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertIsNone(summary.used)
        self.assertIsNone(summary.available)
        self.assertEqual(summary.completeness, "incomplete")

    def test_undated_consumption_is_incomplete_for_an_as_of_summary(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.store.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, ExactValue("40"), "individual", None, "complete",
            "undated-only", ("tax-doc-1",),
        ))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026, date(2026, 6, 30))
        self.assertIsNone(summary.used)
        self.assertIsNone(summary.available)
        self.assertEqual(summary.completeness, "incomplete")

    def test_different_cumulative_values_at_same_date_do_not_pick_arbitrary_used_amount(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        for key, amount, document_id in (("snapshot-a", "100", "tax-doc-1"), ("snapshot-b", "110", "tax-doc-2")):
            self.store.save_tax_consumption(TaxConsumptionInput(
                subject.tax_subject_id, 2026, ExactValue(amount), "cumulative", date(2026, 6, 30), "complete",
                key, (document_id,),
            ))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertIsNone(summary.used)
        self.assertIsNone(summary.available)
        self.assertEqual(summary.completeness, "incomplete")

    def test_rollback_removes_only_the_selected_import_source(self):
        subject = self._subject()
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('tax-import-a','2026-06-01T00:00:00+00:00','committed',1)"
            )
            connection.execute(
                "INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('tax-import-b','2026-06-02T00:00:00+00:00','committed',1)"
            )
        fact = TaxConsumptionInput(subject.tax_subject_id, 2026, ExactValue("12"), "individual", date(2026, 5, 1),
                                   "complete", "shared-tax-event", ("tax-doc-1",))
        self.store.save_tax_consumption(replace(fact, import_id="tax-import-a"))
        self.store.save_tax_consumption(replace(fact, source_document_ids=("tax-doc-2",), import_id="tax-import-b"))
        plan = self.store.preview_rollback(RollbackSelection(("tax-import-a",)))
        self.store.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "tax-rollback-a"))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual(summary.used, ExactValue("12"))
        self.assertEqual(summary.consumptions[0].source_document_ids, ("tax-doc-2",))
