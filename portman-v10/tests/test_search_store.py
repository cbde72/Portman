import tempfile
import unittest
import json
from datetime import date
from pathlib import Path
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountInput, ApplicationError, AssignCashFlowCategory, CashFlowCategoryInput, CashFlowCategoryRuleInput,
    CashFlowClassificationInput, CurrencyConversionInput, ErrorCode, ExchangeRateInput, InstrumentInput,
    MarketPriceInput, OpeningBalanceInput, Search,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.sqlite_store import (
    AcquisitionLotInput, ComponentInput, DocumentInput, EventDocumentInput, EventInput, PersistedEventInput,
    PositionInput, SQLiteStore,
)


class SearchStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="portman-v10-search-")
        self.addCleanup(self.temp.cleanup)
        self.store = SQLiteStore(Path(self.temp.name) / "search.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput("Giro Main", "cash", "checking", "Bank A", "EUR"), None)
        self.inactive = self.store.save_account(AccountInput("Old Giro", "cash", "checking", "Bank B", "EUR"), None)
        self.store.deactivate_account(self.inactive.account_id, self.inactive.revision)
        self.depot = self.store.save_account(AccountInput("Depot Main", "position", "depot", "Bank A"), None)
        self.instrument = self.store.save_instrument(InstrumentInput("Sample Fund", "fund", isin="DE0008474511"), None)
        self.store.save_event(PersistedEventInput(
            EventInput("event-a", "BUY", date(2026, 5, 1), original_text="Acme Fund Purchase Ref SEARCH-001"),
            (
                PositionInput("pos-a-cash", self.cash.account_id, date(2026, 5, 2), "EUR", ExactValue("-100")),
                PositionInput("pos-a-quantity", self.depot.account_id, date(2026, 5, 1), instrument_id=self.instrument.instrument_id, quantity=ExactValue("2")),
            ),
            components=(ComponentInput("fee-a", "fee", ExactValue("1"), "EUR"),),
            lots=(AcquisitionLotInput("lot-a", self.depot.account_id, self.instrument.instrument_id, ExactValue("2"), date(2026, 5, 1), ExactValue("100"), "EUR", "pos-a-quantity"),),
            documents=(DocumentInput("doc-a", "a" * 64, "broker-confirmation.pdf", "documents/a.pdf", "application/pdf", "2026-05-02"),),
            event_documents=(EventDocumentInput("doc-a", "primary"),),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput("event-b", "INTEREST", date(2026, 6, 1), original_text="Monthly interest"),
            (PositionInput("pos-b", self.cash.account_id, date(2026, 6, 1), "EUR", ExactValue("5")),),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput("event-c", "INTEREST", date(2026, 7, 1), original_text="Old account interest"),
            (PositionInput("pos-c", self.inactive.account_id, date(2026, 7, 1), "EUR", ExactValue("20")),),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput("event-incomplete", "TRANSFER", date(2026, 4, 1), completeness="incomplete"),
            (),
        ))

    def test_filters_exact_amount_text_references_documents_and_accounts(self):
        by_ref = self.store.search_transactions(Search(text="search-001"))
        self.assertEqual([item.event_id for item in by_ref.items], ["event-a"])
        by_document = self.store.search_transactions(Search(text="broker-confirmation"))
        self.assertEqual([item.event_id for item in by_document.items], ["event-a"])
        by_instrument = self.store.search_transactions(Search(text="sample fund"))
        self.assertEqual([item.event_id for item in by_instrument.items], ["event-a"])
        exact = self.store.search_transactions(Search(currency="EUR", minimum=ExactValue("-100"), maximum=ExactValue("-100")))
        self.assertEqual([item.event_id for item in exact.items], ["event-a"])
        account = self.store.search_transactions(Search(account_ids=(self.cash.account_id,), date_from=date(2026, 6, 1)))
        self.assertEqual([item.event_id for item in account.items], ["event-b"])
        incomplete = self.store.search_transactions(Search(completeness="incomplete"))
        self.assertEqual([item.event_id for item in incomplete.items], ["event-incomplete"])

    def test_inactive_accounts_are_included_by_default_and_excludable(self):
        self.assertEqual(self.store.search_transactions(Search()).items[0].event_id, "event-c")
        visible_active = self.store.search_transactions(Search(include_inactive_accounts=False))
        self.assertEqual({item.event_id for item in visible_active.items}, {"event-a", "event-b", "event-incomplete"})

    def test_possible_duplicate_transactions_are_read_only_exact_and_revisioned(self):
        day = date(2026, 8, 1)

        def add_event(event_id, *, counterparty=None, purpose=None, reference=None):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "CASH_BOOKING", day, counterparty=counterparty, purpose=purpose),
                (PositionInput(f"{event_id}-cash", self.cash.account_id, day, "EUR", ExactValue("-25")),),
            ))
            if reference:
                with self.store.transaction() as connection:
                    connection.execute(
                        "UPDATE events SET bank_reference=?,reference_context=? WHERE event_id=?",
                        (reference, self.cash.account_id, event_id),
                    )

        add_event("duplicate-a", counterparty="Händler GmbH", purpose="Rechnung 4", reference="REF-4")
        # The schema makes a bank reference unique per account, so a real exact
        # duplicate cannot carry the same reference twice.
        add_event("duplicate-b", counterparty="händler gmbh", purpose="Rechnung 4")
        add_event("different-purpose", counterparty="Händler GmbH", purpose="Miete")
        add_event("unknown-purpose-and-reference", counterparty="Händler GmbH")
        before_page = self.store.search_transactions(Search())
        before_count = before_page.total_count
        before_revision = before_page.data_revision

        first_page = self.store.list_possible_duplicate_transactions(limit=1)
        self.assertGreater(first_page.total_count, 1)
        self.assertIsNotNone(first_page.next_cursor)
        all_pairs = self.store.list_possible_duplicate_transactions(limit=100)
        by_ids = {item.event_ids: item for item in all_pairs.items}
        self.assertIn(("duplicate-a", "duplicate-b"), by_ids)
        self.assertEqual(by_ids[("duplicate-a", "duplicate-b")].uncertain_fields, ("bank_reference",))
        self.assertEqual(by_ids[("duplicate-a", "duplicate-b")].positions[0].amount, ExactValue("-25"))
        self.assertIn(("duplicate-a", "unknown-purpose-and-reference"), by_ids)
        self.assertEqual(set(by_ids[("duplicate-a", "unknown-purpose-and-reference")].uncertain_fields), {"purpose", "bank_reference"})
        self.assertNotIn(("duplicate-a", "different-purpose"), by_ids)
        after_page = self.store.search_transactions(Search())
        self.assertEqual(after_page.total_count, before_count)
        self.assertEqual(after_page.data_revision, before_revision)

        add_event("cursor-stale-change")
        with self.assertRaises(ApplicationError) as stale:
            self.store.list_possible_duplicate_transactions(first_page.next_cursor, limit=1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_change_feed_pages_manual_entity_changes_and_rejects_stale_cursor(self):
        first = self.store.list_changes_since(1, limit=2)
        self.assertEqual(len(first.items), 2)
        self.assertIsNotNone(first.next_cursor)
        self.assertTrue(all(item.revision <= first.data_revision for item in first.items))
        next_page = self.store.list_changes_since(1, cursor=first.next_cursor, limit=2)
        self.assertEqual(next_page.data_revision, first.data_revision)
        self.assertNotEqual(first.items, next_page.items)

        self.store.save_account(AccountInput("New feed account", "cash", "checking", "Bank C", "EUR"), None)
        with self.assertRaises(ApplicationError) as stale:
            self.store.list_changes_since(1, cursor=first.next_cursor, limit=2)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_market_value_uses_exact_price_and_reports_source_conflict(self):
        as_of = date(2026, 5, 1)
        self.store.record_opening(OpeningBalanceInput(
            "market-value-opening", self.depot.account_id, date(2026, 4, 30),
            instrument_id=self.instrument.instrument_id, quantity=ExactValue("1"), acquired_on=date(2026, 4, 30),
        ))
        unknown = self.store.get_market_values(as_of, (self.depot.account_id,)).lines[0]
        self.assertEqual((unknown.completeness, unknown.value), ("unknown", None))
        self.store.save_market_price(MarketPriceInput(
            self.instrument.instrument_id, as_of, ExactValue("12.25"), "EUR", "Quelle A", "2026-05-01T18:00:00+00:00", "complete",
        ))
        line = self.store.get_market_values(as_of, (self.depot.account_id,)).lines[0]
        self.assertEqual((line.quantity, line.price, line.currency, line.value.to_storage_text()),
                         (ExactValue("3"), ExactValue("12.25"), "EUR", "147/4"))
        self.store.save_market_price(MarketPriceInput(
            self.instrument.instrument_id, as_of, ExactValue("13"), "EUR", "Quelle B", "2026-05-01T18:05:00+00:00", "complete",
        ))
        conflict = self.store.get_market_values(as_of, (self.depot.account_id,)).lines[0]
        self.assertEqual((conflict.completeness, conflict.value, set(conflict.sources)), ("incomplete", None, {"Quelle A", "Quelle B"}))

    def test_currency_conversion_is_explicit_exact_and_revision_bound(self):
        rate = self.store.save_exchange_rate(ExchangeRateInput(
            "EUR", "USD", date(2026, 5, 1), ExactValue("1.1"), "Quelle FX", "2026-05-01T18:00:00+00:00",
        ))
        revision = self.store.list_changes_since(0).data_revision
        converted = self.store.convert_currency(CurrencyConversionInput(ExactValue("3"), "EUR", "USD", rate.rate_id, revision))
        self.assertEqual((converted.converted, converted.converted_amount.to_storage_text(), converted.to_currency), (True, "33/10", "USD"))
        inverse = self.store.convert_currency(CurrencyConversionInput(ExactValue("3.3"), "USD", "EUR", rate.rate_id, revision))
        self.assertEqual(inverse.converted_amount.to_storage_text(), "3/1")
        self.store.save_exchange_rate(ExchangeRateInput(
            "GBP", "USD", date(2026, 5, 1), ExactValue("1.2"), "Quelle FX", "2026-05-01T18:00:00+00:00",
        ))
        with self.assertRaises(ApplicationError) as stale:
            self.store.convert_currency(CurrencyConversionInput(ExactValue("3"), "EUR", "USD", rate.rate_id, revision))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_stable_revision_cursor_and_transaction_detail(self):
        first = self.store.search_transactions(Search(limit=1))
        self.assertEqual(first.total_count, 4)
        self.assertEqual(first.items[0].event_id, "event-c")
        second = self.store.search_transactions(Search(limit=1, cursor=first.next_cursor))
        self.assertEqual(second.total_count, first.total_count)
        self.assertEqual(second.data_revision, first.data_revision)
        self.assertEqual(second.items[0].event_id, "event-b")
        detail = self.store.get_transaction("event-a")
        self.assertEqual(detail.summary.amount, ExactValue("-100"))
        self.assertEqual(detail.summary.currency, "EUR")
        self.assertEqual(len(detail.positions), 2)
        self.assertEqual(detail.source_document_ids, ("doc-a",))
        self.assertEqual(detail.summary.quantity, ExactValue("2"))
        self.assertEqual(detail.summary.quantity_instrument_id, self.instrument.instrument_id)
        self.assertEqual(detail.acquisition_lots, (("lot-a", ExactValue("2"), ExactValue("100"), "EUR", date(2026, 5, 1)),))
        self.store.save_event(PersistedEventInput(EventInput("event-d", "INTEREST", date(2026, 8, 1)), ()))
        with self.assertRaises(ApplicationError) as stale:
            self.store.search_transactions(Search(limit=1, cursor=first.next_cursor))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_total_count_matches_filters_independent_of_page_and_includes_inactive_by_default(self):
        all_rows = self.store.search_transactions(Search(limit=1))
        self.assertEqual(all_rows.total_count, 4)
        self.assertEqual(self.store.search_transactions(Search(include_inactive_accounts=False, limit=1)).total_count, 3)
        combined = self.store.search_transactions(Search(
            account_ids=(self.cash.account_id,), currency="EUR", date_from=date(2026, 6, 1), limit=1,
        ))
        self.assertEqual(combined.total_count, 1)
        self.assertEqual(self.store.search_transactions(Search(text="absent", limit=1)).total_count, 0)

    def test_counterparty_and_purpose_are_searchable_and_returned_with_evidence_origin(self):
        self.store.save_event(PersistedEventInput(EventInput(
            "event-party", "TRANSFER", date(2026, 8, 1), original_text="Zahlung",
            counterparty="Beispiel GmbH", purpose="Depotübertrag",
            counterparty_evidence_ids=("evidence-party",), purpose_evidence_ids=("evidence-purpose",),
        ), ()))
        page = self.store.search_transactions(Search(counterparty="beispiel", purpose="übertrag"))
        self.assertEqual(page.total_count, 1)
        summary = page.items[0]
        self.assertEqual((summary.counterparty, summary.purpose), ("Beispiel GmbH", "Depotübertrag"))
        self.assertEqual(summary.counterparty_evidence_ids, ("evidence-party",))
        self.assertEqual(summary.purpose_evidence_ids, ("evidence-purpose",))
        self.assertEqual(self.store.search_transactions(Search(text="Depotübertrag")).items[0].event_id, "event-party")
        self.assertEqual(self.store.get_transaction("event-party").summary.counterparty, "Beispiel GmbH")

    def test_category_rule_provenance_updates_and_manual_assignment_takes_priority(self):
        income = self.store.save_cash_flow_category(CashFlowCategoryInput("Einnahmen", None))
        expense = self.store.save_cash_flow_category(CashFlowCategoryInput("Haushalt", None))
        rule = self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput("Example GmbH", income.category_id))
        self.store.save_event(PersistedEventInput(
            EventInput("categorized-event", "CREDIT", date(2026, 8, 2), counterparty="  Example   GmbH "),
            (PositionInput("categorized-position", self.cash.account_id, date(2026, 8, 2), "EUR", ExactValue("5")),),
        ))
        suggested = self.store.search_transactions(Search(category_id=income.category_id)).items[0]
        self.assertEqual((suggested.category_name, suggested.category_source), ("Einnahmen", "rule"))
        updated_rule = self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput(
            "example gmbh", expense.category_id, rule.revision, rule.rule_id,
        ))
        self.assertEqual(updated_rule.revision, 2)
        suggested = self.store.get_transaction("categorized-event").summary
        self.assertEqual((suggested.category_id, suggested.category_source, suggested.category_rule_id),
                         (expense.category_id, "rule", rule.rule_id))
        revision = self.store.search_transactions(Search()).data_revision
        self.store.assign_cash_flow_category(AssignCashFlowCategory("categorized-event", income.category_id, revision))
        manual = self.store.search_transactions(Search(category_id=income.category_id)).items
        self.assertEqual([item.event_id for item in manual], ["categorized-event"])
        self.assertEqual(manual[0].category_source, "manual")
        revision = self.store.search_transactions(Search()).data_revision
        self.store.assign_cash_flow_category(AssignCashFlowCategory("categorized-event", None, revision))
        self.assertEqual(self.store.get_transaction("categorized-event").summary.category_id, expense.category_id)

    def test_category_rule_added_later_does_not_categorize_quantity_only_events(self):
        self.store.save_event(PersistedEventInput(
            EventInput("security-only-party", "BUY", date(2026, 7, 1), counterparty="Example GmbH"),
            (PositionInput("security-only-party-position", self.depot.account_id, date(2026, 7, 1),
                           instrument_id=self.instrument.instrument_id, quantity=ExactValue("2")),),
        ))
        category = self.store.save_cash_flow_category(CashFlowCategoryInput("Investitionsausgaben", None))
        self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput("Example GmbH", category.category_id))
        self.assertIsNone(self.store.get_transaction("security-only-party").summary.category_id)
        revision = self.store.search_transactions(Search()).data_revision
        with self.assertRaises(ApplicationError) as rejected:
            self.store.assign_cash_flow_category(AssignCashFlowCategory("security-only-party", category.category_id, revision))
        self.assertEqual(rejected.exception.code, ErrorCode.VALIDATION_ERROR)

    def test_category_rules_are_listed_in_stable_revision_bound_pages(self):
        income = self.store.save_cash_flow_category(CashFlowCategoryInput("Einnahmen", None))
        expense = self.store.save_cash_flow_category(CashFlowCategoryInput("Haushalt", None))
        zebra = self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput("Zebra GmbH", expense.category_id))
        alpha = self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput("Alpha AG", income.category_id, enabled=False))

        first = self.store.list_cash_flow_category_rules(limit=1)
        self.assertEqual(first.items, (alpha,))
        self.assertEqual((first.items[0].category_id, first.items[0].enabled, first.items[0].revision),
                         (income.category_id, False, 1))
        self.assertIsNotNone(first.next_cursor)
        second = self.store.list_cash_flow_category_rules(cursor=first.next_cursor, limit=1)
        self.assertEqual(second.items, (zebra,))
        self.assertEqual(second.data_revision, first.data_revision)
        self.assertIsNone(second.next_cursor)

        self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput(
            "Alpha AG", expense.category_id, alpha.revision, alpha.rule_id,
        ))
        with self.assertRaises(ApplicationError) as stale:
            self.store.list_cash_flow_category_rules(cursor=first.next_cursor, limit=1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_category_search_patterns_match_booking_text_and_allow_multiple_per_category(self):
        category = self.store.save_cash_flow_category(CashFlowCategoryInput("Investition", None))
        first = self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput(
            "", category.category_id, search_pattern="Fund Purchase"))
        second = self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput(
            "", category.category_id, search_pattern="search-001"))
        self.assertEqual(first.search_pattern, "Fund Purchase")
        self.assertEqual(second.search_pattern, "search-001")
        match = self.store.search_transactions(Search(category_id=category.category_id)).items
        self.assertEqual([item.event_id for item in match], ["event-a"])
        listed = self.store.list_cash_flow_category_rules(limit=10).items
        self.assertEqual({item.search_pattern for item in listed if item.search_pattern}, {"Fund Purchase", "search-001"})

    def test_longest_matching_category_pattern_wins(self):
        longer = self.store.save_cash_flow_category(CashFlowCategoryInput("Investition", None))
        shorter = self.store.save_cash_flow_category(CashFlowCategoryInput("Sonstiges", None))
        self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput("", longer.category_id, search_pattern="Fund Purchase"))
        self.store.save_cash_flow_category_rule(CashFlowCategoryRuleInput("", shorter.category_id, search_pattern="Fund"))
        item = self.store.get_transaction("event-a").summary
        self.assertEqual(item.category_id, longer.category_id)

    def test_transaction_export_pages_exact_position_values_and_revision(self):
        first = self.store.export_transactions(Search(limit=1), "json")
        self.assertEqual(first.row_count, 1)
        self.assertIsNotNone(first.next_cursor)
        rows = json.loads(first.content)
        self.assertEqual(first.data_revision, self.store.search_transactions(Search()).data_revision)
        self.assertEqual({row["event_id"] for row in rows}, {"event-c"})
        self.assertEqual(rows[0]["amount"], "20")
        second = self.store.export_transactions(Search(limit=1, cursor=first.next_cursor), "csv")
        self.assertIn("event_id,booking_date,kind", second.content)
        self.assertIn("event-b", second.content)
        self.assertEqual(second.data_revision, first.data_revision)
        empty = self.store.export_transactions(Search(text="no-match"), "csv")
        self.assertIn("event_id,booking_date,kind", empty.content)
        self.assertEqual(empty.row_count, 0)

    def test_balance_export_is_paged_exact_and_rejects_stale_cursor(self):
        revision = self.store.search_transactions(Search()).data_revision
        self.store.put_balance_index(account_id=self.cash.account_id, currency="EUR", instrument_id=None,
                                     as_of=date(2026, 9, 1), value=ExactValue("5"), rational_value=None,
                                     completeness="complete", data_revision=revision)
        first = self.store.export_balances(date(2026, 12, 31), "json", limit=1)
        self.assertEqual(first.row_count, 1)
        self.assertIsNotNone(first.next_cursor)
        rows = json.loads(first.content)
        cursor = first.next_cursor
        while cursor:
            page = self.store.export_balances(date(2026, 12, 31), "json", cursor=cursor, limit=1)
            rows.extend(json.loads(page.content))
            cursor = page.next_cursor
        cash_row = next(row for row in rows if row["account_id"] == self.cash.account_id)
        self.assertEqual(cash_row["value"], "5")
        self.assertIsNone(cash_row["rational_value"])
        self.store.save_event(PersistedEventInput(EventInput("later", "INTEREST", date(2026, 10, 1)), ()))
        with self.assertRaises(ApplicationError) as stale:
            self.store.export_balances(date(2026, 12, 31), cursor=first.next_cursor, limit=1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_recurring_suggestions_require_three_matching_monthly_occurrences_and_mark_missing(self):
        for event_id, day in (("rent-jan", date(2026, 1, 10)), ("rent-feb", date(2026, 2, 10)), ("rent-mar", date(2026, 3, 10))):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "DEBIT", day, original_text="Miete Wohnung"),
                (PositionInput(f"{event_id}-position", self.cash.account_id, day, "EUR", ExactValue("-900")),),
            ))
        revision = self.store.search_transactions(Search()).data_revision
        suggestions = self.store.suggest_recurring(date(2026, 4, 20))
        self.assertEqual(len(suggestions), 1)
        suggestion = suggestions[0]
        self.assertEqual(suggestion.frequency, "monthly")
        self.assertEqual(suggestion.event_ids, ("rent-jan", "rent-feb", "rent-mar"))
        self.assertEqual(suggestion.expected_next, date(2026, 4, 10))
        self.assertTrue(suggestion.missing)
        self.assertEqual(suggestion.amount, ExactValue("-900"))
        self.assertEqual(self.store.search_transactions(Search()).data_revision, revision)

    def test_quantity_is_unknown_for_multiple_instruments_or_missing_values(self):
        second = self.store.save_instrument(InstrumentInput("Another Fund", "fund"), None)
        self.store.save_event(PersistedEventInput(
            EventInput("mixed-quantity", "transfer", date(2026, 9, 1)),
            (PositionInput("mixed-one", self.depot.account_id, date(2026, 9, 1), instrument_id=self.instrument.instrument_id, quantity=ExactValue("2")),
             PositionInput("mixed-two", self.depot.account_id, date(2026, 9, 1), instrument_id=second.instrument_id, quantity=ExactValue("3"))),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput("unknown-quantity", "transfer", date(2026, 9, 2)),
            (),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput("partial-same-instrument-quantity", "transfer", date(2026, 9, 3)),
            (PositionInput("partial-known", self.depot.account_id, date(2026, 9, 3), instrument_id=self.instrument.instrument_id, quantity=ExactValue("2")),),
        ))
        connection = self.store.connect()
        try:
            connection.execute("PRAGMA ignore_check_constraints=ON")
            connection.execute(
                "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) "
                "VALUES('partial-missing','partial-same-instrument-quantity',?,NULL,NULL,?,NULL,'2026-09-03')",
                (self.depot.account_id, self.instrument.instrument_id),
            )
            connection.commit()
        finally:
            connection.close()
        page = self.store.search_transactions(Search())
        by_id = {item.event_id: item for item in page.items}
        self.assertIsNone(by_id["mixed-quantity"].quantity)
        self.assertIsNone(by_id["unknown-quantity"].quantity)
        self.assertIsNone(by_id["partial-same-instrument-quantity"].quantity)
        self.assertIsNone(by_id["partial-same-instrument-quantity"].quantity_instrument_id)
        self.assertIsNone(self.store.get_transaction("partial-same-instrument-quantity").summary.quantity)
        self.assertIsNone(self.store.get_transaction("partial-same-instrument-quantity").summary.quantity_instrument_id)

    def test_cash_flow_classification_tracks_manual_origin_and_pairs_exact_transfers(self):
        self.store.save_event(PersistedEventInput(
            EventInput("event-out", "CASH_BOOKING", date(2026, 9, 3)),
            (PositionInput("pos-out", self.inactive.account_id, date(2026, 9, 3), "EUR", ExactValue("-5")),),
        ))
        revision = self.store.search_transactions(Search(limit=1)).data_revision
        classification = self.store.classify_cash_flow(CashFlowClassificationInput(
            "event-b", "internal_transfer", revision, "event-out",
        ))
        self.assertEqual(classification.source_kind, "manual")
        self.assertEqual(classification.linked_event_id, "event-out")
        summaries = {item.event_id: item for item in self.store.search_transactions(Search()).items}
        self.assertEqual(summaries["event-b"].cash_flow_classification, "internal_transfer")
        self.assertEqual(summaries["event-b"].transfer_pair_event_id, "event-out")
        self.assertEqual(summaries["event-out"].transfer_pair_event_id, "event-b")
        self.assertEqual(summaries["event-out"].cash_flow_source, "manual")
        self.assertEqual(self.store.get_transaction("event-b").summary.transfer_pair_event_id, "event-out")
        outgoing_audit = self.store.list_audit_changes("cash_flow_classification", "event-b")
        incoming_audit = self.store.list_audit_changes("cash_flow_classification", "event-out")
        self.assertEqual(len(outgoing_audit.items), 1)
        self.assertEqual(len(incoming_audit.items), 1)
        self.assertIn('"linked_event_id":"event-out"', outgoing_audit.items[0].after_json)
        self.assertIn('"linked_event_id":"event-b"', incoming_audit.items[0].after_json)
        unpaired = self.store.classify_cash_flow(CashFlowClassificationInput(
            "event-out", "external_outflow", classification.revision,
        ))
        self.assertIsNone(self.store.get_transaction("event-b").summary.transfer_pair_event_id)
        outgoing_audit = self.store.list_audit_changes("cash_flow_classification", "event-b")
        self.assertEqual(len(outgoing_audit.items), 2)
        self.assertEqual(outgoing_audit.items[0].operation, "delete")
        self.assertIsNone(outgoing_audit.items[0].after_json)
        self.assertEqual(self.store.get_transaction("event-out").summary.cash_flow_classification, "external_outflow")
        self.assertEqual(unpaired.revision, self.store.get_overview(date(2026, 9, 3)).data_revision)

    def test_cash_flow_classification_rejects_unbalanced_and_wrong_sign_and_stale_input(self):
        self.store.save_event(PersistedEventInput(
            EventInput("event-out", "CASH_BOOKING", date(2026, 9, 3)),
            (PositionInput("pos-out", self.inactive.account_id, date(2026, 9, 3), "EUR", ExactValue("-4")),),
        ))
        revision = self.store.search_transactions(Search()).data_revision
        with self.assertRaises(ApplicationError):
            self.store.classify_cash_flow(CashFlowClassificationInput("event-b", "internal_transfer", revision, "event-out"))
        with self.assertRaises(ApplicationError):
            self.store.classify_cash_flow(CashFlowClassificationInput("event-b", "expense", revision))
        saved = self.store.classify_cash_flow(CashFlowClassificationInput("event-b", "income", revision))
        self.assertEqual(saved.classification, "income")
        with self.assertRaises(ApplicationError) as stale:
            self.store.classify_cash_flow(CashFlowClassificationInput("event-b", "income", revision))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_internal_transfers_reject_zero_value_legs(self):
        self.store.save_event(PersistedEventInput(
            EventInput("zero-transfer-in", "CASH_BOOKING", date(2026, 9, 3)),
            (PositionInput("zero-transfer-in-leg", self.cash.account_id, date(2026, 9, 3), "EUR", ExactValue("0")),),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput("zero-transfer-out", "CASH_BOOKING", date(2026, 9, 3)),
            (PositionInput("zero-transfer-out-leg", self.inactive.account_id, date(2026, 9, 3), "EUR", ExactValue("0")),),
        ))
        revision = self.store.search_transactions(Search()).data_revision
        with self.assertRaises(ApplicationError):
            self.store.classify_cash_flow(CashFlowClassificationInput(
                "zero-transfer-in", "internal_transfer", revision, "zero-transfer-out",
            ))

        self.store.save_event(PersistedEventInput(
            EventInput("zero-transfer-multileg", "CASH_BOOKING", date(2026, 9, 3)),
            (
                PositionInput("zero-transfer-multileg-a", self.cash.account_id, date(2026, 9, 3), "EUR", ExactValue("0")),
                PositionInput("zero-transfer-multileg-b", self.inactive.account_id, date(2026, 9, 3), "EUR", ExactValue("0")),
            ),
        ))
        revision = self.store.search_transactions(Search()).data_revision
        with self.assertRaises(ApplicationError):
            self.store.classify_cash_flow(CashFlowClassificationInput(
                "zero-transfer-multileg", "internal_transfer", revision,
            ))

    def test_transaction_detail_reads_event_and_account_status_from_one_snapshot(self):
        connection = self.store.connect()
        try:
            connection.execute("PRAGMA journal_mode=WAL")
        finally:
            connection.close()
        original_load = self.store.load_event

        def load_then_deactivate(event_id, *, connection=None):
            event = original_load(event_id, connection=connection)
            writer = self.store.connect()
            try:
                writer.execute("UPDATE accounts SET active=0 WHERE account_id=?", (self.cash.account_id,))
            finally:
                writer.close()
            return event

        with patch.object(self.store, "load_event", side_effect=load_then_deactivate):
            detail = self.store.get_transaction("event-a")
        self.assertTrue(detail.summary.active)
        self.assertFalse(self.store.get_account(self.cash.account_id).active)
