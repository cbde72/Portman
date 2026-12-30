import sqlite3
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from portman_v10.application.contracts import (
    AccountIdentifier,
    AccountInput,
    ApplicationError,
    DepotCashAccountLinkInput,
    ErrorCode,
    FundCharacteristicInput,
    InstrumentIdentifier,
    InstrumentInput,
    OpeningBalanceInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.sqlite_store import EventDocumentInput, EventInput, PersistedEventInput, PositionInput, SQLiteStore


class MasterDataTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="portman-v10-master-data-")
        self.database = Path(self.temporary.name) / "master-data.sqlite"
        self.store = SQLiteStore(self.database)
        self.store.migrate()

    def tearDown(self):
        self.temporary.cleanup()

    def _revision(self) -> int:
        connection = self.store.connect()
        try:
            return connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        finally:
            connection.close()

    def _account(self, name: str, kind: str = "cash", subtype: str = "checking", currency: str | None = "EUR", **kwargs):
        return self.store.save_account(AccountInput(name, kind, subtype, currency=currency, **kwargs))

    def test_accounts_create_read_update_deactivate_and_reopen(self):
        giro = self._account("Demo Giro", identifiers=(AccountIdentifier("bank_account", "demo-bank", "acct-001"),))
        savings = self._account("Demo Tagesgeld", subtype="savings")
        depot = self._account("Demo Depot", "position", "depot", None, reference_account_id=giro.account_id)
        self.assertEqual(depot.reference_account_id, giro.account_id)
        self.assertEqual(giro.identifiers[0].value, "acct-001")
        changed = self.store.save_account(AccountInput("Giro Hauptkonto", "cash", "checking", institution="Demo Bank", currency="EUR", account_id=giro.account_id, identifiers=giro.identifiers), giro.revision)
        self.assertEqual(changed.revision, giro.revision + 1)
        with self.assertRaises(ApplicationError) as raised:
            self.store.save_account(AccountInput("Veralteter Name", "cash", "checking", currency="EUR", account_id=giro.account_id), giro.revision)
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)
        inactive = self.store.deactivate_account(savings.account_id, savings.revision)
        self.assertFalse(inactive.active)
        reopened = SQLiteStore(self.database)
        self.assertEqual(reopened.get_account(giro.account_id), changed)
        self.assertFalse(reopened.get_account(savings.account_id).active)
        self.assertIn(savings.account_id, {item.account_id for item in reopened.list_accounts().items})

    def test_account_total_inclusion_and_reactivation_are_revision_guarded_and_independent(self):
        account = self._account("Gesamtsaldo-Konto")
        self.assertTrue(account.include_in_total, "Neue Konten bleiben zunächst in der Gesamtsumme")
        excluded = self.store.set_account_total_inclusion(account.account_id, account.revision, False)
        self.assertEqual((excluded.include_in_total, excluded.active, excluded.revision), (False, True, account.revision + 1))
        with self.assertRaises(ApplicationError) as stale_total:
            self.store.set_account_total_inclusion(account.account_id, account.revision, True)
        self.assertEqual(stale_total.exception.code, ErrorCode.STALE_REVISION)

        inactive = self.store.deactivate_account(account.account_id, excluded.revision)
        reactivated = self.store.activate_account(inactive.account_id, inactive.revision)
        self.assertEqual((reactivated.active, reactivated.include_in_total), (True, False))
        with self.assertRaises(ApplicationError) as stale_active:
            self.store.activate_account(inactive.account_id, inactive.revision)
        self.assertEqual(stale_active.exception.code, ErrorCode.STALE_REVISION)

        updated = self.store.save_account(AccountInput(
            "Gesamtsaldo umbenannt", "cash", "checking", currency="EUR", account_id=reactivated.account_id,
        ), reactivated.revision)
        self.assertFalse(updated.include_in_total, "Kontenbearbeitung darf die getrennte Einstellung nicht überschreiben")
        reopened = SQLiteStore(self.database)
        self.assertEqual(reopened.get_account(account.account_id), updated)

    def test_existing_accounts_default_to_included_when_0073_is_applied(self):
        migrations = Path(__file__).parents[1] / "src" / "portman_v10" / "infrastructure" / "migrations"
        legacy_migrations = Path(self.temporary.name) / "legacy-account-migrations"
        legacy_migrations.mkdir()
        for migration in migrations.glob("*.sql"):
            if migration.name < "0073_":
                shutil.copyfile(migration, legacy_migrations / migration.name)
        database = Path(self.temporary.name) / "legacy-account.sqlite"
        legacy = SQLiteStore(database, legacy_migrations)
        legacy.migrate()
        account_id = "legacy-account"
        with legacy.transaction() as connection:
            connection.execute(
                "INSERT INTO accounts(account_id,name,kind,subtype,institution,currency,reference_account_id,active,revision) "
                "VALUES(?,?,'cash','checking',NULL,'EUR',NULL,1,1)", (account_id, "Altbestand"))

        upgraded = SQLiteStore(database)
        self.assertEqual(upgraded.migrate(), ("0073_account_total_inclusion.sql", "0074_import_rejections.sql", "0075_loss_pot_openings.sql", "0076_tax_only_notices.sql", "0077_tax_basis_corrections.sql", "0078_stock_and_return_findings.sql"))
        account = upgraded.get_account(account_id)
        self.assertTrue(account.include_in_total)

    def test_depot_cash_links_preserve_multiple_accounts_and_revision_rules(self):
        giro = self._account("Verrechnung Giro")
        savings = self._account("Ertragskonto", subtype="savings")
        depot = self._account("Mehrkonten-Depot", "position", "depot", None, reference_account_id=giro.account_id)
        legacy = self.store.list_depot_cash_account_links(depot.account_id)
        self.assertEqual([(item.cash_account_id, item.role, item.is_default) for item in legacy], [(giro.account_id, "settlement", True)])
        income = self.store.save_depot_cash_account_link(DepotCashAccountLinkInput(
            depot.account_id, savings.account_id, "income_credit", "2025-01-01", None, False), None)
        self.assertEqual(len(self.store.list_depot_cash_account_links(depot.account_id)), 2)
        with self.assertRaises(ApplicationError) as conflict:
            self.store.save_depot_cash_account_link(DepotCashAccountLinkInput(
                depot.account_id, savings.account_id, "settlement", "2025-01-01", None, True), None)
        self.assertEqual(conflict.exception.code, ErrorCode.VALIDATION_ERROR)
        closed = self.store.close_depot_cash_account_link(income.link_id, "2025-12-31", income.revision)
        self.assertEqual((closed.valid_to, closed.revision), ("2025-12-31", income.revision + 1))
        with self.assertRaises(ApplicationError) as stale:
            self.store.close_depot_cash_account_link(income.link_id, "2025-12-30", income.revision)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_depot_cash_link_rejects_non_cash_account(self):
        depot = self._account("Depot", "position", "depot", None)
        other_depot = self._account("Anderes Depot", "position", "depot", None)
        with self.assertRaises(ApplicationError) as invalid:
            self.store.save_depot_cash_account_link(DepotCashAccountLinkInput(depot.account_id, other_depot.account_id, "settlement"), None)
        self.assertEqual(invalid.exception.code, ErrorCode.VALIDATION_ERROR)

    def test_finanzreport_link_matching_uses_depot_cash_accounts_valid_on_booking_day(self):
        first = self._account("Erstes Verrechnungskonto")
        second = self._account("Zweites Verrechnungskonto", subtype="savings")
        depot = self._account("Depot", "position", "depot", None)
        instrument = self.store.save_instrument(InstrumentInput("Testpapier", "equity"), None)
        self.store.save_depot_cash_account_link(DepotCashAccountLinkInput(depot.account_id, first.account_id, "settlement", "2025-01-01", "2025-12-31", True), None)
        self.store.save_depot_cash_account_link(DepotCashAccountLinkInput(depot.account_id, second.account_id, "settlement", "2025-01-01", "2025-12-31", False), None)
        day = date(2025, 6, 1)
        self.store.save_event(PersistedEventInput(
            EventInput("linked-depot-event", "BUY", day),
            (PositionInput("linked-cash-position", first.account_id, day, currency="EUR", amount=ExactValue("-10")),
             PositionInput("linked-quantity-position", depot.account_id, day, instrument_id=instrument.instrument_id, quantity=ExactValue("1"))),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput("linked-cash-only-event", "CASH_BOOKING", day),
            (PositionInput("linked-cash-only-position", first.account_id, day, currency="EUR", amount=ExactValue("-10")),),
        ))
        connection = self.store.connect()
        try:
            self.assertTrue(self.store._cash_accounts_share_depot_link(
                connection, "linked-depot-event", second.account_id, first.account_id, day, (depot.account_id,)))
            self.assertTrue(self.store._cash_accounts_share_depot_link(
                connection, "linked-cash-only-event", second.account_id, first.account_id, day, (depot.account_id,)))
            self.assertFalse(self.store._cash_accounts_share_depot_link(
                connection, "linked-depot-event", second.account_id, first.account_id, date(2026, 1, 1), (depot.account_id,)))
        finally:
            connection.close()

    def test_depot_cash_link_migration_backfills_legacy_reference_account(self):
        root = Path(self.temporary.name)
        old_migrations = root / "old-migrations"
        old_migrations.mkdir()
        current_migrations = Path(__file__).parents[1] / "src" / "portman_v10" / "infrastructure" / "migrations"
        for migration in sorted(current_migrations.glob("*.sql")):
            if migration.name < "0029_":
                shutil.copyfile(migration, old_migrations / migration.name)
        old_store = SQLiteStore(root / "old.sqlite", old_migrations)
        old_store.migrate()
        connection = old_store.connect()
        try:
            connection.execute("INSERT INTO accounts(account_id,name,kind,subtype,currency,active,revision) VALUES ('legacy-cash','Altes Geldkonto','cash','checking','EUR',1,1)")
            connection.execute("INSERT INTO accounts(account_id,name,kind,subtype,reference_account_id,active,revision) VALUES ('legacy-depot','Altes Depot','position','depot','legacy-cash',1,1)")
        finally:
            connection.close()
        upgraded = SQLiteStore(root / "old.sqlite")
        self.assertEqual(upgraded.migrate(), ("0029_depot_cash_account_links.sql", "0030_credit_card_account_subtype.sql", "0031_account_hard_delete_audit.sql", "0032_capital_action_fee_provenance.sql", "0033_dividend_reversal_links.sql", "0034_import_preview_generation.sql", "0035_instrument_review_status.sql", "0036_document_assignments.sql", "0037_instrument_attribution_open_depot.sql", "0038_instrument_tax_notices.sql", "0039_release_document_assignments.sql", "0040_document_assignment_origin.sql", "0041_orphan_rollback_contributions.sql", "0042_report_opening_balances.sql", "0043_import_document_folder.sql", "0044_tax_year_states.sql", "0045_reparse_runs.sql", "0046_contribution_event_document_index.sql", "0047_import_read_finished_at.sql", "0048_instrument_ter.sql", "0049_position_cash_types.sql", "0050_income_tax_confirmations.sql", "0051_security_transfer_legs.sql", "0052_lot_rational_costs.sql", "0053_tax_subject_church_tax.sql", "0054_advance_tax_base_rates.sql", "0055_depot_report_reconciliation_per_instrument.sql", "0056_component_rate_without_currency.sql", "0057_document_corporate_actions.sql", "0058_document_exchange_actions.sql", "0059_loss_offset_statements.sql", "0060_depot_report_entry_price_and_wkn.sql", "0061_complement_quantity_report_booking_date.sql", "0062_cost_reports.sql", "0063_report_opening_undated.sql", "0064_position_depot_booking_date.sql", "0065_manual_trade_amounts.sql", "0066_factsheet_cache.sql", "0067_zero_quantity_opening.sql", "0068_annual_tax_statements.sql", "0069_manual_trade_amount_purpose.sql", "0070_category_search_patterns.sql", "0071_annual_tax_customer_reference.sql", "0072_tax_institution_settings.sql", "0073_account_total_inclusion.sql", "0074_import_rejections.sql", "0075_loss_pot_openings.sql", "0076_tax_only_notices.sql", "0077_tax_basis_corrections.sql", "0078_stock_and_return_findings.sql"))
        links = upgraded.list_depot_cash_account_links("legacy-depot")
        self.assertEqual(len(links), 1)
        self.assertEqual((links[0].cash_account_id, links[0].role, links[0].is_default, links[0].valid_from, links[0].valid_to),
                         ("legacy-cash", "settlement", True, None, None))

    def test_each_account_subtype_is_paired_with_its_agreed_kind(self):
        cash = ("checking", "savings", "fixed_term", "settlement")
        positions = ("depot", "crypto")
        for subtype in cash:
            with self.subTest(subtype=subtype):
                self.assertEqual(self._account(f"cash-{subtype}", subtype=subtype).currency, "EUR")
        for subtype in positions:
            with self.subTest(subtype=subtype):
                item = self._account(f"position-{subtype}", "position", subtype, None)
                self.assertIsNone(item.currency)
        for invalid in (
            lambda: AccountInput("Bad cash", "cash", "depot", currency="EUR"),
            lambda: AccountInput("Bad position", "position", "crypto", currency="EUR"),
            lambda: AccountInput("Missing cash currency", "cash", "checking"),
        ):
            with self.assertRaises(ValueError):
                invalid()

    def test_credit_card_is_a_cash_subtype_and_matches_only_its_card_identifier(self):
        card = self._account("Comdirect Visa", subtype="credit_card", identifiers=(
            AccountIdentifier("card_number", "comdirect", "CARD-0001"),
        ))
        self.assertEqual((card.kind, card.subtype, card.currency), ("cash", "credit_card", "EUR"))
        self.assertEqual(self.store.match_account_identifier("card_number", "comdirect", "CARD-0001"), (card.account_id,))
        reopened = SQLiteStore(self.database)
        self.assertEqual(reopened.get_account(card.account_id).subtype, "credit_card")
        with self.assertRaises(ValueError):
            AccountInput("Karte ohne Kennung", "cash", "credit_card", currency="EUR")

    def test_account_rename_preserves_identifiers_and_hard_delete_requires_an_unused_account(self):
        account = self._account("Altes Giro", identifiers=(AccountIdentifier("account_number", "testbank", "ACCT-OLD"),))
        renamed = self.store.rename_account(account.account_id, "Neuer Name", account.revision)
        self.assertEqual((renamed.name, renamed.revision, renamed.identifiers),
                         ("Neuer Name", account.revision + 1, account.identifiers))
        with self.assertRaises(ApplicationError) as stale:
            self.store.rename_account(account.account_id, "Veraltet", account.revision)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
        with self.assertRaises(ApplicationError) as stale_delete:
            self.store.delete_account(account.account_id, account.revision)
        self.assertEqual(stale_delete.exception.code, ErrorCode.STALE_REVISION)
        self.store.delete_account(account.account_id, renamed.revision)
        with self.assertRaises(ApplicationError) as missing:
            self.store.get_account(account.account_id)
        self.assertEqual(missing.exception.code, ErrorCode.NOT_FOUND)
        self.assertEqual(self.store.match_account_identifier("account_number", "testbank", "ACCT-OLD"), ())
        connection = self.store.connect()
        try:
            deletion = connection.execute(
                "SELECT operation,before_json,after_json FROM manual_change_log WHERE entity_type='account' AND entity_id=? ORDER BY audit_id DESC LIMIT 1",
                (account.account_id,),
            ).fetchone()
            self.assertEqual(deletion["operation"], "delete")
            self.assertIn("Neuer Name", deletion["before_json"])
            self.assertIsNone(deletion["after_json"])
        finally:
            connection.close()

        used = self._account("Historisches Konto")
        day = date(2026, 7, 1)
        self.store.save_event(PersistedEventInput(
            EventInput("account-delete-blocker", "CASH_BOOKING", day),
            (PositionInput("account-delete-position", used.account_id, day, currency="EUR", amount=ExactValue("1")),),
        ))
        with self.assertRaises(ApplicationError) as blocked:
            self.store.delete_account(used.account_id, used.revision)
        self.assertEqual(blocked.exception.code, ErrorCode.VALIDATION_ERROR)
        self.assertEqual(self.store.get_account(used.account_id), used)

    def test_reference_account_must_exist_be_cash_and_remain_cash(self):
        with self.assertRaises(ApplicationError) as raised:
            self._account("Bad reference", "position", "depot", None, reference_account_id="missing")
        self.assertEqual(raised.exception.code, ErrorCode.NOT_FOUND)
        depot = self._account("Depot", "position", "depot", None)
        with self.assertRaises(ApplicationError) as raised:
            self._account("Wallet", "position", "crypto", None, reference_account_id=depot.account_id)
        self.assertEqual(raised.exception.code, ErrorCode.VALIDATION_ERROR)
        cash = self._account("Cash")
        self._account("Depot with reference", "position", "depot", None, reference_account_id=cash.account_id)
        with self.assertRaises(ApplicationError) as raised:
            self.store.save_account(AccountInput("Now a depot", "position", "depot", account_id=cash.account_id), cash.revision)
        self.assertEqual(raised.exception.code, ErrorCode.VALIDATION_ERROR)

    def test_account_identifiers_are_contextual_and_failed_update_is_atomic(self):
        first = self._account("Bank A", identifiers=(AccountIdentifier("account_number", "bank-a", "123"),))
        self._account("Bank B", identifiers=(AccountIdentifier("account_number", "bank-b", "123"),))
        before_revision = self._revision()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_account(AccountInput("Partial update", "cash", "checking", currency="EUR", account_id=first.account_id, identifiers=(
                AccountIdentifier("account_number", "bank-a", "duplicate"),
                AccountIdentifier("account_number", "bank-a", "duplicate"),
            )), first.revision)
        self.assertEqual(self.store.get_account(first.account_id).name, "Bank A")
        self.assertEqual(self.store.get_account(first.account_id).revision, first.revision)
        self.assertEqual(self._revision(), before_revision)

    def test_instrument_crud_keeps_exchange_context_and_never_matches_by_name(self):
        ticker_xetra = InstrumentIdentifier("provider-one", "ticker", "XETRA", "ABC")
        ticker_nyse = InstrumentIdentifier("provider-one", "ticker", "NYSE", "ABC")
        created = self.store.save_instrument(InstrumentInput("Example Corp", "equity", isin="DE0000000001", identifiers=(ticker_xetra, ticker_nyse)))
        same_name = self.store.save_instrument(InstrumentInput("Example Corp", "equity"))
        self.assertNotEqual(created.instrument_id, same_name.instrument_id)
        read = SQLiteStore(self.database).get_instrument(created.instrument_id)
        self.assertEqual(read.isin, "DE0000000001")
        self.assertEqual(set(read.identifiers), {ticker_xetra, ticker_nyse})
        changed = self.store.save_instrument(InstrumentInput("Example Corp Ltd.", "equity", isin="DE0000000001", instrument_id=created.instrument_id, identifiers=(ticker_xetra, ticker_nyse)), created.revision)
        self.assertEqual(changed.revision, created.revision + 1)
        with self.assertRaises(ApplicationError) as raised:
            self.store.save_instrument(InstrumentInput("Stale edit", "equity", instrument_id=created.instrument_id), created.revision)
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)
        with self.assertRaises(ApplicationError) as raised:
            self.store.save_instrument(InstrumentInput("Unknown", "equity", instrument_id="unknown-id"))
        self.assertEqual(raised.exception.code, ErrorCode.NOT_FOUND)
        with self.assertRaises(ValueError):
            InstrumentIdentifier("provider", "ticker", "", "ABC")

    def test_context_migration_preserves_existing_instrument_identifiers(self):
        previous_migrations = Path(self.temporary.name) / "previous-migrations"
        previous_migrations.mkdir()
        source = self.store.migrations_dir
        for name in ("0001_initial.sql", "0002_opening_balances.sql"):
            (previous_migrations / name).write_bytes((source / name).read_bytes())
        prior_database = Path(self.temporary.name) / "upgrade.sqlite"
        prior_store = SQLiteStore(prior_database, previous_migrations)
        self.assertEqual(prior_store.migrate(), ("0001_initial.sql", "0002_opening_balances.sql"))
        connection = prior_store.connect()
        try:
            connection.execute("INSERT INTO accounts VALUES ('migration-cash', 'Migration cash', 'cash', 'checking', NULL, 'EUR', NULL, 1, 1)")
            connection.execute("INSERT INTO instruments VALUES ('migration-instrument', 'Imported identifier', 'equity', 1)")
            connection.execute("INSERT INTO instrument_identifiers(identifier_id, instrument_id, provider, identifier_type, value) VALUES ('migration-key', 'migration-instrument', 'legacy-provider', 'ticker', 'ABC')")
        finally:
            connection.close()
        upgraded = SQLiteStore(prior_database)
        self.assertEqual(upgraded.migrate(), ("0003_master_data_context.sql", "0004_import_workflow.sql", "0005_import_commit.sql", "0006_rollback_plans.sql", "0007_import_deletion_outbox.sql", "0008_acquisition_lot_provenance.sql", "0009_tax_history.sql", "0010_cash_flow_classifications.sql", "0011_corporate_actions.sql", "0012_manual_change_log.sql", "0013_balance_index_series.sql", "0014_event_party_purpose.sql", "0015_cash_flow_categories.sql", "0016_event_completeness_reasons.sql", "0017_change_feed.sql", "0018_market_price_series.sql", "0019_exchange_rate_model.sql", "0020_depot_report_snapshots.sql", "0021_depot_report_index.sql", "0022_depot_report_financial_values.sql", "0023_depot_field_provenance.sql", "0024_depot_report_price.sql", "0025_depot_custody_price_currency.sql", "0026_event_instrument_attributions.sql", "0027_fifo_fee_allocations.sql", "0028_component_tax_detail.sql", "0029_depot_cash_account_links.sql", "0030_credit_card_account_subtype.sql", "0031_account_hard_delete_audit.sql", "0032_capital_action_fee_provenance.sql", "0033_dividend_reversal_links.sql", "0034_import_preview_generation.sql", "0035_instrument_review_status.sql", "0036_document_assignments.sql", "0037_instrument_attribution_open_depot.sql", "0038_instrument_tax_notices.sql", "0039_release_document_assignments.sql", "0040_document_assignment_origin.sql", "0041_orphan_rollback_contributions.sql", "0042_report_opening_balances.sql", "0043_import_document_folder.sql", "0044_tax_year_states.sql", "0045_reparse_runs.sql", "0046_contribution_event_document_index.sql", "0047_import_read_finished_at.sql", "0048_instrument_ter.sql", "0049_position_cash_types.sql", "0050_income_tax_confirmations.sql", "0051_security_transfer_legs.sql", "0052_lot_rational_costs.sql", "0053_tax_subject_church_tax.sql", "0054_advance_tax_base_rates.sql", "0055_depot_report_reconciliation_per_instrument.sql", "0056_component_rate_without_currency.sql", "0057_document_corporate_actions.sql", "0058_document_exchange_actions.sql", "0059_loss_offset_statements.sql", "0060_depot_report_entry_price_and_wkn.sql", "0061_complement_quantity_report_booking_date.sql", "0062_cost_reports.sql", "0063_report_opening_undated.sql", "0064_position_depot_booking_date.sql", "0065_manual_trade_amounts.sql", "0066_factsheet_cache.sql", "0067_zero_quantity_opening.sql", "0068_annual_tax_statements.sql", "0069_manual_trade_amount_purpose.sql", "0070_category_search_patterns.sql", "0071_annual_tax_customer_reference.sql", "0072_tax_institution_settings.sql", "0073_account_total_inclusion.sql", "0074_import_rejections.sql", "0075_loss_pot_openings.sql", "0076_tax_only_notices.sql", "0077_tax_basis_corrections.sql", "0078_stock_and_return_findings.sql"))
        migrated = upgraded.get_instrument("migration-instrument")
        self.assertEqual(migrated.identifiers, (InstrumentIdentifier("legacy-provider", "ticker", "unspecified", "ABC"),))

    def test_fund_characteristic_requires_document_and_supports_revision_and_as_of(self):
        fund = self.store.save_instrument(InstrumentInput("Demo Fund", "fund"), None)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,media_type,imported_at) VALUES('fund-source',?,'fund-factsheet.pdf','documents/aa/fund.pdf','application/pdf','now')",("a"*64,))
        value = FundCharacteristicInput(fund.instrument_id,"equity",ExactValue("0.3"),date(2025,1,1),date(2025,12,31),"fund-source",None)
        saved = self.store.save_fund_characteristic(value)
        self.assertEqual(saved.revision,1)
        self.assertEqual(self.store.get_fund_characteristic(fund.instrument_id,date(2025,6,1)),saved)
        self.assertIsNone(self.store.get_fund_characteristic(fund.instrument_id,date(2026,1,1)))
        changed = self.store.save_fund_characteristic(FundCharacteristicInput(fund.instrument_id,"mixed",ExactValue("0.15"),date(2025,1,1),date(2025,12,31),"fund-source",1))
        self.assertEqual(changed.revision,2)
        with self.assertRaises(ApplicationError) as stale:
            self.store.save_fund_characteristic(FundCharacteristicInput(fund.instrument_id,"equity",ExactValue("0.3"),date(2025,1,1),None,"fund-source",1))
        self.assertEqual(stale.exception.code,ErrorCode.STALE_REVISION)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,media_type,imported_at) VALUES('fund-source-b',?,'fund-second-factsheet.pdf','documents/bb/fund.pdf','application/pdf','now')",("b"*64,))
        conflicting = self.store.save_fund_characteristic(FundCharacteristicInput(fund.instrument_id,"equity",ExactValue("0.3"),date(2025,1,1),date(2025,12,31),"fund-source-b",None))
        self.assertEqual(conflicting.revision,1)
        self.assertIsNone(self.store.get_fund_characteristic(fund.instrument_id,date(2025,6,1)))
        self.store.save_fund_characteristic(FundCharacteristicInput(fund.instrument_id,"mixed",ExactValue("0.15"),date(2025,1,1),date(2025,12,31),"fund-source-b",1))
        self.assertEqual(self.store.get_fund_characteristic(fund.instrument_id,date(2025,6,1)),changed)
        with self.assertRaises(ApplicationError) as missing:
            self.store.save_fund_characteristic(FundCharacteristicInput(fund.instrument_id,"equity",ExactValue("0.3"),date(2026,1,1),None,"unknown-source",None))
        self.assertEqual(missing.exception.code,ErrorCode.NOT_FOUND)
        with self.assertRaises(ValueError):
            FundCharacteristicInput(fund.instrument_id,"equity",ExactValue("1.01"),date(2025,1,1),None,"fund-source",None)

    def test_openings_round_trip_exact_money_known_and_unknown_costs(self):
        giro = self._account("Opening Giro")
        wallet = self._account("Opening Wallet", "position", "crypto", None)
        coin = self.store.save_instrument(InstrumentInput("Demo Coin", "cryptoasset", identifiers=(InstrumentIdentifier("demo-network", "contract", "ethereum-mainnet", "0xsynthetic"),)))
        money = OpeningBalanceInput("opening-money", giro.account_id, date(2025, 1, 1), currency="EUR", amount=ExactValue("-12345678901234567890.123456789012345678"))
        quantity = OpeningBalanceInput("opening-coin", wallet.account_id, date(2025, 1, 2), instrument_id=coin.instrument_id, quantity=ExactValue("0.000000000000000123"), acquired_on=date(2022, 5, 4), acquisition_cost=ExactValue("103.01"), cost_currency="EUR")
        unknown = OpeningBalanceInput("opening-unknown", wallet.account_id, date(2025, 1, 3), instrument_id=coin.instrument_id, quantity=ExactValue("2"))
        saved_money = self.store.record_opening(money)
        saved_quantity = self.store.record_opening(quantity)
        saved_unknown = self.store.record_opening(unknown)
        reopened = SQLiteStore(self.database)
        self.assertEqual(reopened.get_opening("opening-money"), saved_money)
        self.assertEqual(reopened.get_opening("opening-coin"), saved_quantity)
        self.assertEqual(reopened.get_opening("opening-unknown"), saved_unknown)
        self.assertEqual(saved_money.amount, money.amount)
        self.assertEqual(saved_quantity.quantity, quantity.quantity)
        self.assertEqual(saved_quantity.acquired_on, date(2022, 5, 4))
        self.assertEqual(saved_quantity.acquisition_cost, ExactValue("103.01"))
        self.assertEqual(saved_unknown.cost_basis_status, "unknown")
        self.assertIsNone(saved_unknown.acquisition_cost)
        self.assertEqual(saved_unknown.source_kind, "manual")
        self.assertEqual(saved_unknown.history_scope, "starting_balance")

    def test_opening_is_start_position_not_purchase_or_fabricated_counterpost(self):
        giro = self._account("Opening Cash")
        self.store.record_opening(OpeningBalanceInput("opening-cash", giro.account_id, date(2025, 1, 1), currency="EUR", amount=ExactValue("50")))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT kind FROM events").fetchall()[0][0], "opening_balance")
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM events WHERE kind='buy'").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM positions").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT value_decimal FROM balance_index").fetchone()[0], "50")
        finally:
            connection.close()
        self.assertEqual(self.store.get_overview(date(2025, 1, 1)).lines[0].value, ExactValue("50"))

    def test_opening_rejects_currency_account_and_instrument_mismatches(self):
        eur = self._account("EUR account")
        depot = self._account("Depot", "position", "depot", None)
        instrument = self.store.save_instrument(InstrumentInput("Share", "equity"))
        with self.assertRaises(ApplicationError) as raised:
            self.store.record_opening(OpeningBalanceInput("wrong-currency", eur.account_id, date(2025, 1, 1), currency="USD", amount=ExactValue("1")))
        self.assertEqual(raised.exception.code, ErrorCode.VALIDATION_ERROR)
        with self.assertRaises(ApplicationError) as raised:
            self.store.record_opening(OpeningBalanceInput("wrong-kind", eur.account_id, date(2025, 1, 1), instrument_id=instrument.instrument_id, quantity=ExactValue("1")))
        self.assertEqual(raised.exception.code, ErrorCode.VALIDATION_ERROR)
        with self.assertRaises(ApplicationError) as raised:
            self.store.record_opening(OpeningBalanceInput("missing-instrument", depot.account_id, date(2025, 1, 1), instrument_id="missing", quantity=ExactValue("1")))
        self.assertEqual(raised.exception.code, ErrorCode.NOT_FOUND)
        # Seit Migration 0067 ist ein Nullbestand ein belegter Startanker; negativ oder 0 Stück mit Anschaffung bleibt ungültig.
        with self.assertRaises(ValueError):
            OpeningBalanceInput("negative-units", depot.account_id, date(2025, 1, 1), instrument_id=instrument.instrument_id, quantity=ExactValue("-1"))
        with self.assertRaises(ValueError):
            OpeningBalanceInput("zero-units-cost", depot.account_id, date(2025, 1, 1), instrument_id=instrument.instrument_id,
                                quantity=ExactValue("0"), acquired_on=date(2024, 1, 1))

    def test_opening_updates_index_atomically_and_supports_stichtag_reads(self):
        cash = self._account("Indexed cash")
        current = self._revision()
        self.store.record_opening(OpeningBalanceInput("opening-indexed-cash", cash.account_id, date(2025, 1, 2), currency="EUR", amount=ExactValue("10")))
        self.assertEqual(self._revision(), current + 1)
        connection = self.store.connect()
        try:
            row = connection.execute("SELECT data_revision,value_decimal FROM balance_index").fetchone()
            self.assertEqual((row["data_revision"], row["value_decimal"]), (current + 1, "10"))
        finally:
            connection.close()
        self.assertEqual(self.store.get_overview(date(2025, 1, 1)).lines, ())
        line, = self.store.get_overview(date(2025, 1, 2)).lines
        self.assertEqual((line.value, line.currency, line.completeness), (ExactValue("10"), "EUR", "complete"))

    def test_booking_changes_refresh_only_touched_series_and_late_posting_rebuilds_later_days(self):
        cash = self._account("Booked cash")
        other_cash = self._account("Untouched cash")
        self.store.record_opening(OpeningBalanceInput("other-opening", other_cash.account_id, date(2025, 1, 1), currency="EUR", amount=ExactValue("40")))
        self.store.record_opening(OpeningBalanceInput("booking-open", cash.account_id, date(2025, 1, 1), currency="EUR", amount=ExactValue("100")))
        for event_id, position_id, effective, amount in (
            ("posting-later", "posting-later-position", date(2025, 1, 3), "5"),
            ("posting-backdated", "posting-backdated-position", date(2025, 1, 2), "10"),
        ):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "manual_adjustment", effective),
                (PositionInput(position_id, cash.account_id, effective, currency="EUR", amount=ExactValue(amount)),),
            ))
        expected_revision = self._revision()
        connection = self.store.connect()
        try:
            self.assertEqual({row[0] for row in connection.execute("SELECT DISTINCT data_revision FROM balance_index")}, {expected_revision})
            self.assertEqual(connection.execute("SELECT value_decimal FROM balance_index WHERE as_of='2025-01-03'").fetchone()[0], "115")
        finally:
            connection.close()
        self.assertEqual(self.store.get_overview(date(2025, 1, 1), (cash.account_id,)).lines[0].value, ExactValue("100"))
        self.assertEqual(self.store.get_overview(date(2025, 1, 2), (cash.account_id,)).lines[0].value, ExactValue("110"))
        self.assertEqual(self.store.get_overview(date(2025, 1, 3), (cash.account_id,)).lines[0].value, ExactValue("115"))
        other_line, = self.store.get_overview(date(2025, 1, 3), (other_cash.account_id,)).lines
        self.assertEqual(other_line.value, ExactValue("40"))
        reopened = SQLiteStore(self.database).get_overview(date(2025, 1, 3))
        self.assertEqual(reopened.data_revision, expected_revision)
        self.assertEqual({line.value for line in reopened.lines}, {ExactValue("115"), ExactValue("40")})

    def test_balance_history_is_paged_filtered_and_revision_bound_to_change_days(self):
        cash = self._account("History cash")
        self.store.record_opening(OpeningBalanceInput("history-opening", cash.account_id, date(2025, 1, 1), currency="EUR", amount=ExactValue("100")))
        for event_id, position_id, effective, amount in (
            ("history-later", "history-later-position", date(2025, 1, 4), "5"),
            ("history-backdated", "history-backdated-position", date(2025, 1, 2), "10"),
        ):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "manual_adjustment", effective),
                (PositionInput(position_id, cash.account_id, effective, currency="EUR", amount=ExactValue(amount)),),
            ))
        first = self.store.list_balance_history((cash.account_id,), currency="EUR", limit=1)
        self.assertEqual((first.items[0].as_of, first.items[0].value), (date(2025, 1, 1), ExactValue("100")))
        self.assertIsNotNone(first.next_cursor)
        second = self.store.list_balance_history((cash.account_id,), currency="EUR", cursor=first.next_cursor, limit=1)
        self.assertEqual((second.items[0].as_of, second.items[0].value), (date(2025, 1, 2), ExactValue("110")))
        self.assertEqual(second.data_revision, first.data_revision)
        third = self.store.list_balance_history((cash.account_id,), currency="EUR", cursor=second.next_cursor, limit=1)
        self.assertEqual((third.items[0].as_of, third.items[0].value), (date(2025, 1, 4), ExactValue("115")))
        ranged = self.store.list_balance_history(currency="EUR", date_from=date(2025, 1, 2), date_to=date(2025, 1, 2))
        self.assertEqual(tuple(item.as_of for item in ranged.items), (date(2025, 1, 2),))
        self.store.save_event(PersistedEventInput(EventInput("history-new", "manual_adjustment", date(2025, 1, 5)), ()))
        with self.assertRaises(ApplicationError) as stale:
            self.store.list_balance_history((cash.account_id,), currency="EUR", cursor=first.next_cursor, limit=1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_opening_resets_unknown_preopening_history(self):
        cash = self._account("Opening reset cash")
        self.store.save_event(PersistedEventInput(
            EventInput("pre-opening-event", "manual_adjustment", date(2025, 1, 1)),
            (PositionInput("pre-opening-position", cash.account_id, date(2025, 1, 1), currency="EUR", amount=ExactValue("7")),),
        ))
        self.store.record_opening(OpeningBalanceInput("reset-opening", cash.account_id, date(2025, 1, 2), currency="EUR", amount=ExactValue("100")))
        self.store.save_event(PersistedEventInput(
            EventInput("post-opening-event", "manual_adjustment", date(2025, 1, 3)),
            (PositionInput("post-opening-position", cash.account_id, date(2025, 1, 3), currency="EUR", amount=ExactValue("5")),),
        ))
        self.assertIsNone(self.store.get_overview(date(2025, 1, 1), (cash.account_id,)).lines[0].value)
        self.assertEqual(self.store.get_overview(date(2025, 1, 1), (cash.account_id,)).lines[0].completeness, "unknown")
        self.assertEqual(self.store.get_overview(date(2025, 1, 2), (cash.account_id,)).lines[0].value, ExactValue("100"))
        self.assertEqual(self.store.get_overview(date(2025, 1, 3), (cash.account_id,)).lines[0].value, ExactValue("105"))

    def test_failed_update_rolls_back_data_and_revision(self):
        cash = self._account("Atomic account")
        before_revision = self._revision()
        effective = date(2025, 1, 1)
        invalid = PersistedEventInput(
            EventInput("invalid-posting-event", "manual_adjustment", effective),
            (PositionInput("invalid-posting", cash.account_id, effective, currency="EUR", amount=ExactValue("1")),),
            # A nonexistent document violates its FK after the event and position inserts.
            event_documents=(EventDocumentInput("missing-document", "primary"),),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_event(invalid)
        self.assertEqual(self._revision(), before_revision)
        self.assertIsNone(self.store.load_event("invalid-posting-event"))

    def test_history_is_retained_when_account_is_deactivated(self):
        cash = self._account("Historical account")
        self.store.record_opening(OpeningBalanceInput("historical-opening", cash.account_id, date(2025, 1, 1), currency="EUR", amount=ExactValue("9")))
        target = self._account("Target account")
        deactivated = self.store.deactivate_account(cash.account_id, cash.revision, date(2025, 1, 1), target.account_id)
        self.assertFalse(deactivated.active)
        self.assertEqual(SQLiteStore(self.database).get_opening("historical-opening").account_id, cash.account_id)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.transaction() as connection:
                connection.execute("DELETE FROM accounts WHERE account_id=?", (cash.account_id,))

    def test_overview_core_zero_filter_keeps_unknown_and_counts_hidden_zero(self):
        zero_cash = self._account("Zero overview account")
        unknown_cash = self._account("Unknown overview account")
        self.store.record_opening(OpeningBalanceInput(
            "zero-overview-opening", zero_cash.account_id, date(2025, 1, 1), currency="EUR", amount=ExactValue("0"),
        ))
        self.store.save_event(PersistedEventInput(
            EventInput("unknown-overview-event", "manual_adjustment", date(2025, 1, 1)),
            (PositionInput("unknown-overview-position", unknown_cash.account_id, date(2025, 1, 1), currency="EUR", amount=ExactValue("4")),),
        ))

        overview = self.store.get_overview(date(2025, 1, 1), include_zero=False)

        self.assertEqual(overview.hidden_zero_count, 1)
        self.assertEqual(len(overview.lines), 1)
        self.assertEqual(overview.lines[0].account_id, unknown_cash.account_id)
        self.assertIsNone(overview.lines[0].value)
        self.assertEqual(overview.lines[0].completeness, "unknown")


if __name__ == "__main__":
    unittest.main()
