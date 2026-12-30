import hashlib
import sqlite3
import tempfile
import unittest
import json
import shutil
from unittest.mock import patch
from datetime import date, datetime, timezone
from pathlib import Path

from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.application.contracts import AccountInput, ApplicationError, CapitalActionInput, ErrorCode, InstrumentInput, OpeningBalanceInput
from portman_v10.infrastructure.sqlite_store import (
    AcquisitionLotInput, ComponentInput, ContributionInput, DocumentInput, EventDocumentInput,
    EventInput, PersistedEventInput, PositionInput, SQLiteStore,
    LotAllocationInput,
)
from reference_cases import SCENARIOS


class SQLiteStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="portman-v10-sqlite-")
        self.database = Path(self.temporary.name) / "test.sqlite"
        self.store = SQLiteStore(self.database)
        self.assertEqual(self.store.migrate(), ("0001_initial.sql", "0002_opening_balances.sql", "0003_master_data_context.sql", "0004_import_workflow.sql", "0005_import_commit.sql", "0006_rollback_plans.sql", "0007_import_deletion_outbox.sql", "0008_acquisition_lot_provenance.sql", "0009_tax_history.sql", "0010_cash_flow_classifications.sql", "0011_corporate_actions.sql", "0012_manual_change_log.sql", "0013_balance_index_series.sql", "0014_event_party_purpose.sql", "0015_cash_flow_categories.sql", "0016_event_completeness_reasons.sql", "0017_change_feed.sql", "0018_market_price_series.sql", "0019_exchange_rate_model.sql", "0020_depot_report_snapshots.sql", "0021_depot_report_index.sql", "0022_depot_report_financial_values.sql", "0023_depot_field_provenance.sql", "0024_depot_report_price.sql", "0025_depot_custody_price_currency.sql", "0026_event_instrument_attributions.sql", "0027_fifo_fee_allocations.sql", "0028_component_tax_detail.sql", "0029_depot_cash_account_links.sql", "0030_credit_card_account_subtype.sql", "0031_account_hard_delete_audit.sql", "0032_capital_action_fee_provenance.sql", "0033_dividend_reversal_links.sql", "0034_import_preview_generation.sql", "0035_instrument_review_status.sql", "0036_document_assignments.sql", "0037_instrument_attribution_open_depot.sql", "0038_instrument_tax_notices.sql", "0039_release_document_assignments.sql", "0040_document_assignment_origin.sql", "0041_orphan_rollback_contributions.sql", "0042_report_opening_balances.sql", "0043_import_document_folder.sql", "0044_tax_year_states.sql", "0045_reparse_runs.sql", "0046_contribution_event_document_index.sql", "0047_import_read_finished_at.sql", "0048_instrument_ter.sql", "0049_position_cash_types.sql", "0050_income_tax_confirmations.sql", "0051_security_transfer_legs.sql", "0052_lot_rational_costs.sql", "0053_tax_subject_church_tax.sql", "0054_advance_tax_base_rates.sql", "0055_depot_report_reconciliation_per_instrument.sql", "0056_component_rate_without_currency.sql", "0057_document_corporate_actions.sql", "0058_document_exchange_actions.sql", "0059_loss_offset_statements.sql", "0060_depot_report_entry_price_and_wkn.sql", "0061_complement_quantity_report_booking_date.sql", "0062_cost_reports.sql", "0063_report_opening_undated.sql", "0064_position_depot_booking_date.sql", "0065_manual_trade_amounts.sql", "0066_factsheet_cache.sql", "0067_zero_quantity_opening.sql", "0068_annual_tax_statements.sql", "0069_manual_trade_amount_purpose.sql", "0070_category_search_patterns.sql", "0071_annual_tax_customer_reference.sql", "0072_tax_institution_settings.sql", "0073_account_total_inclusion.sql", "0074_import_rejections.sql", "0075_loss_pot_openings.sql", "0076_tax_only_notices.sql", "0077_tax_basis_corrections.sql", "0078_stock_and_return_findings.sql"))
        self.assertEqual(self.store.migrate(), ())
        self._seed_reference_entities()

    def tearDown(self):
        self.temporary.cleanup()

    def test_integrity_report_detects_stale_index_without_writing(self):
        self._persist_scenario(SCENARIOS[0])
        before = self.store.check_integrity()
        self.assertNotIn("balance_index", {item.code for item in before.findings})
        connection = self.store.connect()
        try:
            connection.execute("UPDATE balance_index SET value_decimal='999' WHERE rowid=(SELECT rowid FROM balance_index WHERE account_id='demo-giro' LIMIT 1)")
            connection.commit()
        finally:
            connection.close()
        damaged = self.store.check_integrity()
        self.assertIn("balance_index", {item.code for item in damaged.findings})
        check = sqlite3.connect(self.database)
        try:
            self.assertEqual(check.execute("SELECT value_decimal FROM balance_index WHERE account_id='demo-giro'").fetchone()[0], "999")
        finally:
            check.close()

    def test_integrity_report_detects_identifier_conflict_and_pending_outbox(self):
        connection = self.store.connect()
        try:
            connection.execute("INSERT INTO instrument_identifiers(identifier_id,instrument_id,provider,identifier_type,context,value) VALUES ('id-a','demo-fund','x','ticker','main','SYN')")
            connection.execute("INSERT INTO instruments VALUES ('demo-other','Beispielaktie','equity',1,'confirmed',NULL,NULL,NULL)")
            connection.execute("INSERT INTO instrument_identifiers(identifier_id,instrument_id,provider,identifier_type,context,value) VALUES ('id-b','demo-other','x','ticker','main','SYN')")
            connection.execute("INSERT INTO document_delete_outbox(document_id,relative_path,created_at) VALUES ('old-doc','documents/aa/dead.pdf','now')")
            connection.commit()
        finally:
            connection.close()
        codes = {item.code for item in self.store.check_integrity().findings}
        self.assertIn("identifier_conflict", codes)
        self.assertIn("pending_outbox", codes)

    def test_integrity_report_detects_removed_audit_log_guard_without_repair(self):
        connection = self.store.connect()
        try:
            connection.execute("DROP TRIGGER manual_change_log_no_delete")
        finally:
            connection.close()
        report = self.store.check_integrity()
        self.assertIn("audit_log", {finding.code for finding in report.findings})
        connection = self.store.connect()
        try:
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='manual_change_log_no_delete'").fetchone())
        finally:
            connection.close()

    def _book_purchase(self, event_id, day, quantity, cost, depot="demo-depot"):
        positions = (PositionInput(f"{event_id}-cash", "demo-giro", day, currency="EUR", amount=ExactValue(f"-{cost}")),
                     PositionInput(f"{event_id}-qty", depot, day, instrument_id="demo-fund", quantity=ExactValue(quantity)))
        lots = (AcquisitionLotInput(f"{event_id}-lot", depot, "demo-fund", ExactValue(quantity), day, ExactValue(cost), "EUR"),)
        self.store.save_event(PersistedEventInput(EventInput(event_id, "BUY", day, "complete", "Synthetischer Kauf"),
                                                  positions, (), (), (), (), lots, ()))

    def test_crypto_account_without_report_counts_bookings_and_entry_price_from_fifo(self):
        """Nutzerauftrag 7. Dezember 2026: Kryptokonto ohne Report und Eröffnung – die Stückbuchungen gelten."""
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO accounts (account_id,name,kind,subtype,institution,currency,reference_account_id,active,revision) VALUES ('demo-crypto','demo-crypto','position','crypto','Synthetische Bank',NULL,NULL,1,1)")
        self._book_purchase("buy-1", date(2026, 1, 2), "0.5", "30", "demo-crypto")
        self._book_purchase("buy-2", date(2026, 2, 2), "0.25", "20", "demo-crypto")
        # Depot ohne Anker (Eröffnung/Report) bleibt unbekannt (V10-209), auch bei gleichen Buchungen.
        self._book_purchase("buy-3", date(2026, 1, 2), "0.5", "30")
        depot_holding, = self.store.get_depot_holdings(date(2026, 3, 1), ("demo-depot",)).items
        self.assertEqual((depot_holding.status, depot_holding.current_quantity, depot_holding.entry_price), ("unknown", None, None))
        holding, = self.store.get_depot_holdings(date(2026, 3, 1), ("demo-crypto",)).items
        self.assertEqual((holding.status, holding.current_quantity, holding.report_as_of),
                         ("bookings_only", RationalAmount.from_decimal("0.75"), None))
        self.assertEqual((holding.fifo_cost_status, holding.fifo_cost_basis), ("known", RationalAmount(50)))
        # Kaufkurs = 50 EUR ÷ 0,75 Stück = 200/3 EUR (exakt), berechnet; kein Kaufwert „laut Report“.
        self.assertEqual((holding.entry_price, holding.entry_price_currency, holding.entry_price_source),
                         (RationalAmount(200, 3), "EUR", "calculated"))
        self.assertIsNone(holding.purchase_value)
        before_first, = self.store.get_depot_holdings(date(2026, 1, 15), ("demo-crypto",)).items
        self.assertEqual(before_first.current_quantity, RationalAmount.from_decimal("0.5"))
        self.assertNotIn("balance_index", {item.code for item in self.store.check_integrity().findings})

    def test_report_without_purchase_value_takes_entry_price_from_fifo_and_keeps_unknown_before_report(self):
        self._book_purchase("buy-1", date(2026, 1, 2), "0.5", "30")
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,media_type,imported_at) "
                               "VALUES('rep-doc',?,'report.pdf','docs/report.pdf','application/pdf','2026-02-01')", ("a" * 64,))
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,"
                               "as_of,complete) VALUES('rep-1','rep-1','rep-doc','demo-depot','2026-01-31',1)")
            connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,"
                               "evidence_ids_json) VALUES('rep-1','demo-fund','rep-1-p','0.5','[]')")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._rebuild_balance_index(connection, revision)
        self._book_purchase("buy-2", date(2026, 2, 2), "0.25", "20")
        holding, = self.store.get_depot_holdings(date(2026, 3, 1), ("demo-depot",)).items
        self.assertEqual((holding.status, holding.current_quantity), ("calculated", RationalAmount.from_decimal("0.75")))
        self.assertIsNone(holding.purchase_value)
        self.assertEqual((holding.entry_price, holding.entry_price_source), (RationalAmount(200, 3), "calculated"))
        # V10-350: Die Buchungen vor dem ersten Report ergeben genau dessen Bestand – ab dem ersten Kauf bekannt.
        early, = self.store.get_depot_holdings(date(2026, 1, 15), ("demo-depot",)).items
        self.assertEqual((early.status, early.current_quantity, early.entry_price),
                         ("bookings_only", RationalAmount.from_decimal("0.5"), RationalAmount(60)))
        self.assertNotIn("balance_index", {item.code for item in self.store.check_integrity().findings})

    def test_bookings_before_first_report_stay_unknown_when_report_shows_more_v10_350(self):
        """V10-350: Fehlt vor dem ersten Report ein Kauf (Report zeigt mehr Stück), bleibt der Bestand bis dahin unbekannt."""
        self._book_purchase("buy-1", date(2026, 1, 2), "0.5", "30")
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,media_type,imported_at) "
                               "VALUES('rep-doc',?,'report.pdf','docs/report.pdf','application/pdf','2026-02-01')", ("a" * 64,))
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,"
                               "as_of,complete) VALUES('rep-1','rep-1','rep-doc','demo-depot','2026-01-31',1)")
            connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,"
                               "evidence_ids_json) VALUES('rep-1','demo-fund','rep-1-p','0.75','[]')")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._rebuild_balance_index(connection, revision)
        early, = self.store.get_depot_holdings(date(2026, 1, 15), ("demo-depot",)).items
        self.assertEqual((early.status, early.current_quantity, early.entry_price), ("unknown", None, None))
        at_report, = self.store.get_depot_holdings(date(2026, 1, 31), ("demo-depot",)).items
        self.assertEqual(at_report.current_quantity, RationalAmount.from_decimal("0.75"))
        self.assertNotIn("balance_index", {item.code for item in self.store.check_integrity().findings})

    def test_split_and_reverse_split_preserve_cost_and_update_index(self):
        self.store.record_opening(OpeningBalanceInput(
            "opening-split", "demo-depot", date(2025, 1, 1), instrument_id="demo-fund",
            quantity=ExactValue("10"), acquired_on=date(2020, 1, 1), acquisition_cost=ExactValue("103"), cost_currency="EUR"))
        with self.store.transaction() as connection:
            connection.execute("UPDATE acquisition_lots SET fee_decimal='3',fee_currency='EUR' WHERE lot_id='opening-lot-opening-split'")
        split = self.store.apply_capital_action(CapitalActionInput(
            "split-2-1", "split", date(2025, 2, 1), "demo-depot", "demo-fund", "demo-depot", "demo-fund",
            ExactValue("10"), ExactValue("20"), "2:1 Split", self.store.check_integrity().data_revision))
        after_split = self.store.get_overview(__import__("datetime").date(2025, 2, 1), ("demo-depot",))
        self.assertEqual(next(line.value.text for line in after_split.lines if line.instrument_id == "demo-fund"), "20")
        split_holding, = self.store.get_depot_holdings(date(2025, 2, 1), ("demo-depot",)).items
        self.assertEqual((split_holding.fifo_cost_status, split_holding.fifo_cost_basis.to_storage_text(),
                          split_holding.fifo_cost_currency), ("known", "103/1", "EUR"))
        self.assertEqual((split_holding.fifo_fees.to_storage_text(), split_holding.fifo_fee_currency), ("3/1", "EUR"))
        split_lot = self.store.connect()
        try:
            row = split_lot.execute("SELECT original_quantity_decimal,original_cost_decimal FROM acquisition_lots WHERE lot_id=?", (split.created_lot_ids[0],)).fetchone()
            self.assertEqual(tuple(row), ("20", "103"))
        finally:
            split_lot.close()
        reverse = self.store.apply_capital_action(CapitalActionInput(
            "reverse-2-1", "reverse_split", date(2025, 3, 1), "demo-depot", "demo-fund", "demo-depot", "demo-fund",
            ExactValue("20"), ExactValue("10"), "1:2 Reverse-Split", self.store.check_integrity().data_revision))
        self.assertTrue(reverse.created_lot_ids)
        after_reverse = self.store.get_overview(__import__("datetime").date(2025, 3, 1), ("demo-depot",))
        self.assertEqual(next(line.value.text for line in after_reverse.lines if line.instrument_id == "demo-fund"), "10")
        self.assertEqual(after_reverse.data_revision, reverse.data_revision)
        reverse_holding, = self.store.get_depot_holdings(date(2025, 3, 1), ("demo-depot",)).items
        self.assertEqual((reverse_holding.fifo_cost_status, reverse_holding.fifo_cost_basis.to_storage_text(),
                          reverse_holding.fifo_cost_currency), ("known", "103/1", "EUR"))
        self.assertEqual((reverse_holding.fifo_fees.to_storage_text(), reverse_holding.fifo_fee_currency), ("3/1", "EUR"))

    def test_capital_action_costs_follow_remaining_lot_after_partial_sale(self):
        self.store.record_opening(OpeningBalanceInput(
            "opening-action-after-sale", "demo-depot", date(2025, 1, 1), instrument_id="demo-fund",
            quantity=ExactValue("10"), acquired_on=date(2020, 1, 1), acquisition_cost=ExactValue("100"), cost_currency="EUR"))
        with self.store.transaction() as connection:
            connection.execute("UPDATE acquisition_lots SET fee_decimal='10',fee_currency='EUR' WHERE lot_id='opening-lot-opening-action-after-sale'")
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('action-prior-sale','SELL','2025-01-15','Verkauf','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES('action-prior-sale-position','action-prior-sale','demo-depot',NULL,NULL,'demo-fund','-2','2025-01-15')")
            self.store._allocate_sale_lots(connection, "action-prior-sale", "action-prior-sale-position", "demo-depot", "demo-fund", "-2", "30", "EUR")

        split = self.store.apply_capital_action(CapitalActionInput(
            "action-after-sale-split", "split", date(2025, 2, 1), "demo-depot", "demo-fund", "demo-depot", "demo-fund",
            ExactValue("8"), ExactValue("16"), "Split nach Teilverkauf", self.store.check_integrity().data_revision))
        target = self.store.save_instrument(InstrumentInput("Spin-off nach Teilverkauf", "equity"))
        split_connection = self.store.connect()
        try:
            self.assertEqual(split_connection.execute("SELECT original_cost_decimal FROM acquisition_lots WHERE lot_id=?", (split.created_lot_ids[0],)).fetchone()[0], "80")
        finally:
            split_connection.close()

        split_holding, = self.store.get_depot_holdings(date(2025, 2, 1), ("demo-depot",)).items
        self.assertEqual((split_holding.fifo_cost_status, split_holding.fifo_cost_basis.to_storage_text()),
                         ("known", "80/1"))
        self.assertEqual((split_holding.fifo_fees.to_storage_text(), split_holding.fifo_fee_currency), ("8/1", "EUR"))

        spin_off = self.store.apply_capital_action(CapitalActionInput(
            "action-after-sale-spin-off", "spin_off", date(2025, 3, 1), "demo-depot", "demo-fund", "demo-depot", target.instrument_id,
            ExactValue("16"), ExactValue("4"), "Spin-off nach Teilverkauf", self.store.check_integrity().data_revision,
            ((split.created_lot_ids[0], "0.25"),)))
        connection = self.store.connect()
        try:
            source_cost, source_fee = connection.execute("SELECT original_cost_decimal,fee_decimal FROM acquisition_lots WHERE lot_id=?", (split.created_lot_ids[0],)).fetchone()
            destination_cost, destination_fee, destination_fee_currency = connection.execute(
                "SELECT original_cost_decimal,fee_decimal,fee_currency FROM acquisition_lots WHERE lot_id=?", (spin_off.created_lot_ids[0],)).fetchone()
            self.assertEqual((source_cost, destination_cost), ("60", "20"))
            self.assertEqual((source_fee, destination_fee, destination_fee_currency), ("6", "2", "EUR"))
        finally:
            connection.close()

        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('action-later-sale','SELL','2025-04-01','Verkauf nach Spin-off','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES('action-later-sale-position','action-later-sale','demo-depot',NULL,NULL,'demo-fund','-4','2025-04-01')")
            self.store._allocate_sale_lots(connection, "action-later-sale", "action-later-sale-position", "demo-depot", "demo-fund", "-4", "28", "EUR")
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT cost_rational FROM sale_lot_allocations WHERE event_id='action-later-sale'").fetchone()[0], "15/1")
        finally:
            connection.close()

    def test_spin_off_preserves_costs_across_source_and_destination_lots(self):
        self.store.record_opening(OpeningBalanceInput(
            "opening-spinoff", "demo-depot", date(2025, 1, 1), instrument_id="demo-fund",
            quantity=ExactValue("10"), acquired_on=date(2020, 1, 1), acquisition_cost=ExactValue("103"), cost_currency="EUR"))
        with self.store.transaction() as connection:
            connection.execute("UPDATE acquisition_lots SET fee_decimal='10',fee_currency='EUR' WHERE lot_id='opening-lot-opening-spinoff'")
        target_instrument = self.store.save_instrument(InstrumentInput("Zielaktie", "equity"))
        result = self.store.apply_capital_action(CapitalActionInput(
            "spinoff-1", "spin_off", date(2025, 2, 1), "demo-depot", "demo-fund", "demo-depot", target_instrument.instrument_id,
            ExactValue("10"), ExactValue("2"), "Abspaltung", self.store.check_integrity().data_revision,
            (("opening-lot-opening-spinoff", "0.2"),)))
        connection = self.store.connect()
        try:
            source_cost = connection.execute("SELECT original_cost_decimal FROM acquisition_lots WHERE lot_id='opening-lot-opening-spinoff'").fetchone()[0]
            source = connection.execute("SELECT original_cost_decimal,fee_decimal,fee_currency FROM acquisition_lots WHERE lot_id='opening-lot-opening-spinoff'").fetchone()
            target = connection.execute("SELECT original_quantity_decimal,original_cost_decimal,cost_currency,fee_decimal,fee_currency FROM acquisition_lots WHERE lot_id=?", (result.created_lot_ids[0],)).fetchone()
            self.assertEqual((source_cost, tuple(source)), ("82.4", ("82.4", "8", "EUR")))
            self.assertEqual(tuple(target), ("2", "20.6", "EUR", "2", "EUR"))
        finally:
            connection.close()
        overview = self.store.get_overview(date(2025, 2, 1), ("demo-depot",))
        quantities = {line.instrument_id: line.value.text for line in overview.lines if line.value is not None}
        self.assertEqual(quantities, {"demo-fund": "10", target_instrument.instrument_id: "2"})
        holdings = {item.instrument_id: item for item in self.store.get_depot_holdings(date(2025, 2, 1), ("demo-depot",)).items}
        self.assertEqual((holdings["demo-fund"].fifo_cost_basis.to_storage_text(), holdings["demo-fund"].fifo_fees.to_storage_text()),
                         ("412/5", "8/1"))
        self.assertEqual((holdings[target_instrument.instrument_id].fifo_cost_basis.to_storage_text(),
                          holdings[target_instrument.instrument_id].fifo_fees.to_storage_text()), ("103/5", "2/1"))
        self.store.record_opening(OpeningBalanceInput("opening-sale-after-spin", "demo-depot", date(2025,2,2), instrument_id=target_instrument.instrument_id,
            quantity=ExactValue("1"), acquired_on=date(2019,1,1), acquisition_cost=ExactValue("10.3"), cost_currency="EUR"))
        position_id = "sale-after-spin-position"
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('sale-after-spin','SELL','2025-03-01','Sale','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES(?, 'sale-after-spin','demo-depot',NULL,NULL,?,'-1','2025-03-01')",(position_id,target_instrument.instrument_id))
            self.store._allocate_sale_lots(connection,"sale-after-spin",position_id,"demo-depot",target_instrument.instrument_id,"-1","15","EUR")
        connection = self.store.connect()
        try:
            sale = connection.execute("SELECT cost_rational,realized_result_rational FROM sale_lot_allocations WHERE event_id='sale-after-spin'").fetchone()
            self.assertEqual(tuple(sale),("103/10","47/10"))
        finally:
            connection.close()

    def test_spin_off_allocates_costs_and_fees_per_source_lot(self):
        first = self.store.record_opening(OpeningBalanceInput(
            "opening-spin-lot-a", "demo-depot", date(2025,1,1), instrument_id="demo-fund",
            quantity=ExactValue("4"), acquired_on=date(2020,1,1), acquisition_cost=ExactValue("40"), cost_currency="EUR"))
        second = self.store.record_opening(OpeningBalanceInput(
            "opening-spin-lot-b", "demo-depot", date(2025,1,1), instrument_id="demo-fund",
            quantity=ExactValue("6"), acquired_on=date(2021,1,1), acquisition_cost=ExactValue("90"), cost_currency="EUR"))
        with self.store.transaction() as connection:
            connection.execute("UPDATE acquisition_lots SET fee_decimal='4',fee_currency='EUR' WHERE lot_id=?", (first.lot_id,))
            connection.execute("UPDATE acquisition_lots SET fee_decimal='12',fee_currency='EUR' WHERE lot_id=?", (second.lot_id,))
        target = self.store.save_instrument(InstrumentInput("Mehrlot-Spin-off", "equity"))
        action = self.store.apply_capital_action(CapitalActionInput(
            "multi-lot-spin-off", "spin_off", date(2025,2,1), "demo-depot", "demo-fund", "demo-depot", target.instrument_id,
            ExactValue("10"), ExactValue("5"), "Quelllotanteile 25% und 50%", self.store.check_integrity().data_revision,
            ((first.lot_id, "0.25"), (second.lot_id, "0.5"))))
        connection = self.store.connect()
        try:
            source_values = {
                row["lot_id"]: (row["original_cost_decimal"], row["fee_decimal"], row["fee_currency"])
                for row in connection.execute("SELECT lot_id,original_cost_decimal,fee_decimal,fee_currency FROM acquisition_lots WHERE lot_id IN (?,?)",
                                              (first.lot_id, second.lot_id))
            }
            destination_values = [tuple(row) for row in connection.execute(
                "SELECT original_quantity_decimal,original_cost_decimal,cost_currency,fee_decimal,fee_currency "
                "FROM acquisition_lots WHERE lot_id IN (?,?) ORDER BY lot_id", action.created_lot_ids)]
            self.assertEqual(source_values, {first.lot_id: ("30", "3", "EUR"), second.lot_id: ("45", "6", "EUR")})
            self.assertEqual(set(destination_values), {("2", "10", "EUR", "1", "EUR"), ("3", "45", "EUR", "6", "EUR")})
        finally:
            connection.close()
        holdings = {item.instrument_id: item for item in self.store.get_depot_holdings(date(2025,2,1), ("demo-depot",)).items}
        self.assertEqual((holdings["demo-fund"].fifo_cost_basis.to_storage_text(), holdings["demo-fund"].fifo_fees.to_storage_text()),
                         ("75/1", "9/1"))
        self.assertEqual((holdings[target.instrument_id].fifo_cost_basis.to_storage_text(), holdings[target.instrument_id].fifo_fees.to_storage_text()),
                         ("55/1", "7/1"))

    def test_spin_off_source_lot_remains_sellable_and_later_actions_use_remaining_quantity(self):
        self.store.record_opening(OpeningBalanceInput(
            "opening-spinoff-source-sale", "demo-depot", date(2025, 1, 1), instrument_id="demo-fund",
            quantity=ExactValue("10"), acquired_on=date(2020, 1, 1), acquisition_cost=ExactValue("103"), cost_currency="EUR"))
        target = self.store.save_instrument(InstrumentInput("Spin-off Ziel", "equity"))
        self.store.apply_capital_action(CapitalActionInput(
            "spinoff-source-sale", "spin_off", date(2025, 2, 1), "demo-depot", "demo-fund", "demo-depot", target.instrument_id,
            ExactValue("10"), ExactValue("2"), "Abspaltung", self.store.check_integrity().data_revision,
            (("opening-lot-opening-spinoff-source-sale", "0.2"),)))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('source-after-spinoff-sale','SELL','2025-03-01','Sale','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES('source-after-spinoff-sale-position','source-after-spinoff-sale','demo-depot',NULL,NULL,'demo-fund','-2','2025-03-01')")
            self.store._allocate_sale_lots(connection,"source-after-spinoff-sale","source-after-spinoff-sale-position","demo-depot","demo-fund","-2","25","EUR")
        connection = self.store.connect()
        try:
            row = connection.execute("SELECT quantity_decimal,cost_rational,realized_result_rational FROM sale_lot_allocations WHERE event_id='source-after-spinoff-sale'").fetchone()
            self.assertEqual(tuple(row), ("2", "412/25", "213/25"))
        finally:
            connection.close()
        split = self.store.apply_capital_action(CapitalActionInput(
            "source-after-spinoff-split", "split", date(2025, 4, 1), "demo-depot", "demo-fund", "demo-depot", "demo-fund",
            ExactValue("8"), ExactValue("16"), "2:1 Split", self.store.check_integrity().data_revision))
        overview = self.store.get_overview(date(2025, 4, 1), ("demo-depot",))
        quantities = {line.instrument_id: line.value.text for line in overview.lines if line.value is not None}
        self.assertEqual(quantities, {"demo-fund": "16", target.instrument_id: "2"})
        self.assertEqual(split.created_lot_ids, ("source-after-spinoff-split:lot:0",))

    def test_capital_action_rejects_stale_revision_and_spin_off_with_unknown_cost(self):
        self.store.record_opening(OpeningBalanceInput("opening-unknown-action", "demo-depot", date(2025, 1, 1),
            instrument_id="demo-fund", quantity=ExactValue("5")))
        revision = self.store.check_integrity().data_revision
        self.store.save_account(AccountInput("Zusatzkonto", "cash", "checking", currency="EUR"), None)
        with self.assertRaises(ApplicationError):
            self.store.apply_capital_action(CapitalActionInput("stale-action", "split", date(2025,2,1), "demo-depot", "demo-fund", "demo-depot", "demo-fund", ExactValue("5"), ExactValue("10"), "Split", revision))
        target = self.store.save_instrument(InstrumentInput("Unbekannte Abspaltung", "equity"))
        with self.assertRaises(ApplicationError):
            self.store.apply_capital_action(CapitalActionInput("unknown-spin", "spin_off", date(2025,2,1), "demo-depot", "demo-fund", "demo-depot", target.instrument_id, ExactValue("5"), ExactValue("1"), "Spin-off", self.store.check_integrity().data_revision, (("opening-lot-opening-unknown-action", "0.1"),)))

    def test_exchange_and_merger_keep_lot_cost_exact_and_reverse_date_is_refused(self):
        self.store.record_opening(OpeningBalanceInput("opening-exchange", "demo-depot", date(2025,1,1), instrument_id="demo-fund",
            quantity=ExactValue("3"), acquired_on=date(2020,1,1), acquisition_cost=ExactValue("99.99"), cost_currency="EUR"))
        with self.store.transaction() as connection:
            connection.execute("UPDATE acquisition_lots SET fee_decimal='7.5',fee_currency='EUR' WHERE lot_id='opening-lot-opening-exchange'")
        target = self.store.save_instrument(InstrumentInput("Fusionsthema", "equity"))
        exchange = self.store.apply_capital_action(CapitalActionInput("exchange-event", "exchange", date(2025,2,1),
            "demo-depot", "demo-fund", "demo-depot", target.instrument_id, ExactValue("3"), ExactValue("6"), "2 zu 1 Tausch",
            self.store.check_integrity().data_revision))
        connection = self.store.connect()
        try:
            row = connection.execute("SELECT original_quantity_decimal,original_cost_decimal,cost_currency,fee_decimal,fee_currency FROM acquisition_lots WHERE lot_id=?", (exchange.created_lot_ids[0],)).fetchone()
            self.assertEqual(tuple(row), ("6", "99.99", "EUR", "7.5", "EUR"))
        finally:
            connection.close()
        self.store.record_opening(OpeningBalanceInput("opening-merger", "demo-depot", date(2025,2,1), instrument_id=target.instrument_id,
            quantity=ExactValue("1"), acquired_on=date(2021,1,1), acquisition_cost=ExactValue("3"), cost_currency="EUR"))
        with self.store.transaction() as connection:
            connection.execute("UPDATE acquisition_lots SET fee_decimal='0.3',fee_currency='EUR' WHERE lot_id='opening-lot-opening-merger'")
        final_target = self.store.save_instrument(InstrumentInput("Fusionsergebnis", "equity"))
        merger = self.store.apply_capital_action(CapitalActionInput("merger-event", "merger", date(2025,3,1), "demo-depot", target.instrument_id,
            "demo-depot", final_target.instrument_id, ExactValue("7"), ExactValue("14"), "Fusion mit Umtauschverhältnis 2:1",
            self.store.check_integrity().data_revision))
        connection = self.store.connect()
        try:
            rows = connection.execute("SELECT original_quantity_decimal,original_cost_decimal,cost_currency,fee_decimal,fee_currency FROM acquisition_lots WHERE lot_id IN (?,?) ORDER BY lot_id",
                                      merger.created_lot_ids).fetchall()
            self.assertEqual({tuple(row) for row in rows}, {("12", "99.99", "EUR", "7.5", "EUR"), ("2", "3", "EUR", "0.3", "EUR")})
        finally:
            connection.close()
        merger_holding = next(item for item in self.store.get_depot_holdings(date(2025,3,1), ("demo-depot",)).items
                              if item.instrument_id == final_target.instrument_id)
        self.assertEqual(merger_holding.instrument_id, final_target.instrument_id)
        self.assertEqual((merger_holding.fifo_cost_basis.to_storage_text(), merger_holding.fifo_fees.to_storage_text()),
                         ("10299/100", "39/5"))
        with self.assertRaises(ApplicationError):
            self.store.apply_capital_action(CapitalActionInput("late-event", "merger", date(2025,1,15), "demo-depot", target.instrument_id,
                "demo-depot", target.instrument_id, ExactValue("1"), ExactValue("1"), "Rückdatierte Fusion", self.store.check_integrity().data_revision))

    def test_capital_action_refuses_inconsistent_source_quantity_and_duplicate_id(self):
        self.store.record_opening(OpeningBalanceInput("opening-duplicate-action", "demo-depot", date(2025,1,1),
            instrument_id="demo-fund", quantity=ExactValue("5"), acquired_on=date(2020,1,1), acquisition_cost=ExactValue("50"), cost_currency="EUR"))
        revision = self.store.check_integrity().data_revision
        command = CapitalActionInput("bad-action", "split", date(2025,2,1), "demo-depot", "demo-fund", "demo-depot", "demo-fund",
            ExactValue("4"), ExactValue("8"), "Unplausible Menge", revision)
        with self.assertRaises(ApplicationError):
            self.store.apply_capital_action(command)
        valid = CapitalActionInput("duplicate-action", "split", date(2025,2,1), "demo-depot", "demo-fund", "demo-depot", "demo-fund",
            ExactValue("5"), ExactValue("10"), "Split", revision)
        self.store.apply_capital_action(valid)
        with self.assertRaises(ApplicationError):
            self.store.apply_capital_action(valid)

    def test_sale_fifo_allocates_partial_lots_and_calculates_exact_result(self):
        first = self.store.record_opening(OpeningBalanceInput("fifo-first", "demo-depot", date(2025,1,1), instrument_id="demo-fund",
            quantity=ExactValue("2"), acquired_on=date(2020,1,1), acquisition_cost=ExactValue("20"), cost_currency="EUR"))
        second = self.store.record_opening(OpeningBalanceInput("fifo-second", "demo-depot", date(2025,1,1), instrument_id="demo-fund",
            quantity=ExactValue("3"), acquired_on=date(2021,1,1), acquisition_cost=ExactValue("45"), cost_currency="EUR"))
        position_id = "fifo-sale-position"
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('fifo-sale','SELL','2025-02-01','Sale','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES(?, 'fifo-sale','demo-depot',NULL,NULL,'demo-fund','-3','2025-02-01')",(position_id,))
            self.store._allocate_sale_lots(connection,"fifo-sale",position_id,"demo-depot","demo-fund","-3","90","EUR")
        connection = self.store.connect()
        try:
            rows = connection.execute("SELECT lot_id,quantity_decimal,cost_rational,realized_result_rational FROM sale_lot_allocations WHERE event_id='fifo-sale' ORDER BY allocation_order").fetchall()
            self.assertEqual([tuple(row) for row in rows], [(first.lot_id,"2","20/1","40/1"),(second.lot_id,"1","15/1","15/1")])
            consumed = connection.execute("SELECT lot_id,quantity_decimal FROM lot_quantity_consumptions WHERE event_id='fifo-sale' ORDER BY lot_id").fetchall()
            self.assertEqual([tuple(row) for row in consumed],[(first.lot_id,"2"),(second.lot_id,"1")])
        finally:
            connection.close()

    def test_sale_before_depot_opening_does_not_use_future_position_lot(self):
        opening = self.store.record_opening(OpeningBalanceInput(
            "fifo-future-opening", "demo-depot", date(2025, 3, 1), instrument_id="demo-fund",
            quantity=ExactValue("5"), acquired_on=date(2020, 1, 1), acquisition_cost=ExactValue("50"), cost_currency="EUR"))
        position_id = "fifo-before-opening-sale-position"
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('fifo-before-opening-sale','SELL','2025-02-01','Verkauf vor Eröffnungsbestand','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES(?, 'fifo-before-opening-sale','demo-depot',NULL,NULL,'demo-fund','-1','2025-02-01')", (position_id,))
            self.store._allocate_sale_lots(connection, "fifo-before-opening-sale", position_id, "demo-depot", "demo-fund", "-1", "15", "EUR")
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM sale_lot_allocations WHERE position_id=?", (position_id,)).fetchone()[0], 0)
            review = connection.execute("SELECT status,sold_quantity_decimal FROM sale_lot_reviews WHERE position_id=?", (position_id,)).fetchone()
            self.assertEqual(tuple(review), ("unmatched_lots", "1"))
            self.assertEqual(connection.execute("SELECT count(*) FROM acquisition_lots WHERE lot_id=?", (opening.lot_id,)).fetchone()[0], 1)
        finally:
            connection.close()

    def test_sale_fifo_preserves_decimal_quantities_beyond_eighteen_places(self):
        self.store.record_opening(OpeningBalanceInput(
            "fifo-sub-atto-opening", "demo-depot", date(2025, 1, 1), instrument_id="demo-fund",
            quantity=ExactValue("0.0000000000000000003"), acquired_on=date(2020, 1, 1),
            acquisition_cost=ExactValue("0.0000000000000000002"), cost_currency="EUR",
        ))
        position_id = "fifo-sub-atto-sale-position"
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('fifo-sub-atto-sale','SELL','2025-02-01','Sale','complete',1)")
            connection.execute(
                "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) "
                "VALUES(?, 'fifo-sub-atto-sale','demo-depot',NULL,NULL,'demo-fund','-0.0000000000000000001','2025-02-01')",
                (position_id,),
            )
            self.store._allocate_sale_lots(
                connection, "fifo-sub-atto-sale", position_id, "demo-depot", "demo-fund",
                "-0.0000000000000000001", "0.0000000000000000003", "EUR",
            )
        connection = self.store.connect()
        try:
            allocation = connection.execute(
                "SELECT quantity_decimal,cost_rational,proceeds_rational,realized_result_rational "
                "FROM sale_lot_allocations WHERE event_id='fifo-sub-atto-sale'",
            ).fetchone()
            consumption = connection.execute(
                "SELECT quantity_decimal FROM lot_quantity_consumptions WHERE event_id='fifo-sub-atto-sale'",
            ).fetchone()
            self.assertEqual(allocation["quantity_decimal"], "0.0000000000000000001")
            self.assertEqual(consumption["quantity_decimal"], "0.0000000000000000001")
            self.assertEqual((allocation["cost_rational"], allocation["proceeds_rational"], allocation["realized_result_rational"]),
                             ("1/15000000000000000000", "3/10000000000000000000", "7/30000000000000000000"))
        finally:
            connection.close()

    def test_integrity_check_detects_sale_result_tampering_without_repair(self):
        opening = self.store.record_opening(OpeningBalanceInput("integrity-sale-lot","demo-depot",date(2025,1,1),instrument_id="demo-fund",
            quantity=ExactValue("1"),acquired_on=date(2020,1,1),acquisition_cost=ExactValue("10"),cost_currency="EUR"))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('integrity-sale','SELL','2025-02-01','Sale','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES('integrity-sale-position','integrity-sale','demo-depot',NULL,NULL,'demo-fund','-1','2025-02-01')")
            connection.execute("INSERT INTO sale_lot_allocations(event_id,position_id,lot_id,allocation_order,quantity_decimal,cost_rational,proceeds_rational,realized_result_rational,cost_currency) VALUES('integrity-sale','integrity-sale-position',?,1,'1','10/1','15/1','4/1','EUR')",(opening.lot_id,))
        report = self.store.check_integrity()
        self.assertIn("sale_lot_allocation",{finding.code for finding in report.findings})
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT realized_result_rational FROM sale_lot_allocations WHERE event_id='integrity-sale'").fetchone()[0],"4/1")
        finally:
            connection.close()

    def test_integrity_check_detects_sale_without_allocations_or_review(self):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('unreviewed-sale','SELL','2025-02-01','Sale','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES('unreviewed-sale-position','unreviewed-sale','demo-depot',NULL,NULL,'demo-fund','-1','2025-02-01')")
        report = self.store.check_integrity()
        finding = next(item for item in report.findings if item.code == "sale_lot_allocation")
        self.assertEqual(finding.severity, "error")
        self.assertEqual(finding.count, 1)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM sale_lot_allocations WHERE position_id='unreviewed-sale-position'").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM sale_lot_reviews WHERE position_id='unreviewed-sale-position'").fetchone()[0], 0)
        finally:
            connection.close()

    def test_integrity_check_accepts_documented_unmatched_sale(self):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('reviewed-sale','SELL','2025-02-01','Sale','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES('reviewed-sale-position','reviewed-sale','demo-depot',NULL,NULL,'demo-fund','-1.25','2025-02-01')")
            connection.execute("INSERT INTO sale_lot_reviews(event_id,position_id,account_id,instrument_id,sold_quantity_decimal,status,note) VALUES('reviewed-sale','reviewed-sale-position','demo-depot','demo-fund','1.25','unmatched_lots','Keine vollständige Lotdeckung')")
        report = self.store.check_integrity()
        self.assertNotIn("sale_lot_allocation", {item.code for item in report.findings})

    def test_integrity_check_detects_mismatched_sale_review(self):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('mismatched-review-sale','SELL','2025-02-01','Sale','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES('mismatched-review-position','mismatched-review-sale','demo-depot',NULL,NULL,'demo-fund','-1.25','2025-02-01')")
            connection.execute("INSERT INTO sale_lot_reviews(event_id,position_id,account_id,instrument_id,sold_quantity_decimal,status,note) VALUES('mismatched-review-sale','mismatched-review-position','demo-depot','demo-fund','1','unmatched_lots','Menge stimmt nicht')")
        report = self.store.check_integrity()
        self.assertIn("sale_lot_allocation", {item.code for item in report.findings})

    def test_manual_change_log_is_revisionscoped_searchable_and_append_only(self):
        audit_store = SQLiteStore(self.database, actor_id="local-operator", device_id="synthetic-device")
        account = audit_store.save_account(AccountInput("Prüfkonto", "cash", "checking", currency="EUR"), None)
        audit_store.save_account(AccountInput("Prüfkonto neu", "cash", "checking", currency="EUR", account_id=account.account_id), account.revision)
        page = audit_store.list_audit_changes(entity_type="account", entity_id=account.account_id, limit=1)
        self.assertEqual(len(page.items), 1)
        self.assertIsNotNone(page.next_cursor)
        self.assertEqual(page.items[0].actor_id, "local-operator")
        self.assertEqual(page.items[0].device_id, "synthetic-device")
        self.assertEqual(page.items[0].data_revision, page.data_revision)
        self.assertEqual(json.loads(page.items[0].before_json)["name"], "Prüfkonto")
        self.assertEqual(json.loads(page.items[0].after_json)["name"], "Prüfkonto neu")
        with audit_store.transaction() as connection:
            audit_store._record_manual_change(connection, page.data_revision, "account", account.account_id, "update", None, {"name": "same-revision"})
        second = audit_store.list_audit_changes(entity_type="account", entity_id=account.account_id, cursor=page.next_cursor, limit=1)
        self.assertEqual(second.items[0].operation, "create")
        connection = self.store.connect()
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM manual_change_log WHERE audit_id=?", (page.items[0].audit_id,))
            connection.rollback()
            self.assertEqual(connection.execute("SELECT count(*) FROM manual_change_log WHERE entity_id=?", (account.account_id,)).fetchone()[0], 3)
        finally:
            connection.close()

    def test_manual_change_cursor_is_bound_to_entity_filters(self):
        self.store.save_account(AccountInput("Audit Cursor Account", "cash", "checking", currency="EUR"), None)
        self.store.save_instrument(InstrumentInput("Audit Cursor Fund", "fund"))
        first = self.store.list_audit_changes(limit=1)
        self.assertIsNotNone(first.next_cursor)
        with self.assertRaises(ApplicationError) as changed_filter:
            self.store.list_audit_changes(entity_type="account", cursor=first.next_cursor, limit=1)
        self.assertEqual(changed_filter.exception.code, ErrorCode.STALE_REVISION)
        self.assertEqual(len(self.store.list_audit_changes(cursor=first.next_cursor, limit=1).items), 1)

    def test_audit_identity_defaults_to_local_windows_user_and_computer(self):
        with patch("portman_v10.infrastructure.sqlite_store.getpass.getuser", return_value="  lokaler-user  "), \
             patch("portman_v10.infrastructure.sqlite_store.socket.gethostname", return_value="  lokaler-rechner  "):
            store = SQLiteStore(self.database)
        self.assertEqual(store.actor_id, "lokaler-user")
        self.assertEqual(store.device_id, "lokaler-rechner")
        overridden = SQLiteStore(self.database, actor_id=" app-user ", device_id=" app-device ")
        self.assertEqual(overridden.actor_id, "app-user")
        self.assertEqual(overridden.device_id, "app-device")

    def _seed_reference_entities(self):
        connection = self.store.connect()
        try:
            for account_id, kind, subtype, currency in (
                ("demo-giro", "cash", "checking", "EUR"),
                ("demo-savings", "cash", "savings", "EUR"),
                ("demo-depot", "position", "depot", None),
                ("demo-depot-a", "position", "depot", None),
                ("demo-depot-b", "position", "depot", None),
            ):
                connection.execute("INSERT INTO accounts (account_id,name,kind,subtype,institution,currency,reference_account_id,active,revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (account_id, account_id, kind, subtype, "Synthetische Bank", currency, None, 1, 1))
            connection.execute("INSERT INTO instruments VALUES ('demo-fund', 'Beispielfonds', 'fund', 1, 'confirmed', NULL, NULL, NULL)")
            connection.execute("INSERT INTO tax_subjects(tax_subject_id,bank_owner_context,owner_label) VALUES ('demo-owner', 'synthetic-context', 'Synthetische Person')")
            for account_id in ("demo-giro", "demo-savings", "demo-depot", "demo-depot-a", "demo-depot-b"):
                connection.execute("INSERT INTO tax_subject_accounts VALUES ('demo-owner', ?)", (account_id,))
            connection.commit()
        finally:
            connection.close()

    def _persist_scenario(self, scenario):
        now = datetime(2025, 1, 1, tzinfo=timezone.utc).isoformat()
        evidence_imports = {item.import_id for item in scenario.evidence if item.import_id}
        connection = self.store.connect()
        try:
            for import_id in evidence_imports:
                connection.execute("INSERT OR IGNORE INTO imports(import_id, started_at, status, preview_revision) VALUES (?, ?, 'committed', 1)", (import_id, now))
            connection.commit()
        finally:
            connection.close()
        digest = hashlib.sha256(scenario.scenario_id.encode()).hexdigest()
        document = DocumentInput(f"doc-{scenario.scenario_id}", digest, f"{scenario.scenario_id}.txt", f"docs/{scenario.scenario_id}.txt", "text/plain", now)
        positions = tuple(
            PositionInput(
                f"{scenario.scenario_id}-position-{index}", posting.account,
                posting.effective_date,
                currency=posting.asset if posting.asset in {"EUR", "USD"} else None,
                amount=ExactValue(posting.amount) if posting.asset in {"EUR", "USD"} else None,
                instrument_id=posting.asset if posting.asset not in {"EUR", "USD"} else None,
                quantity=ExactValue(posting.amount) if posting.asset not in {"EUR", "USD"} else None,
            )
            for index, posting in enumerate(scenario.postings)
        )
        source_indices = [index for index, posting in enumerate(scenario.postings) if posting.amount.startswith("-") and posting.asset not in {"EUR", "USD"}]
        destination_account = next((posting.account for posting in scenario.postings if posting.amount.startswith("+") and posting.asset not in {"EUR", "USD"}), None)
        lots = tuple(AcquisitionLotInput(lot.lot_id, scenario.postings[source_indices[index]].account, "demo-fund", ExactValue(lot.quantity), lot.acquired, ExactValue(lot.total_cost) if lot.total_cost is not None else None, lot.cost_currency) for index, lot in enumerate(scenario.lots))
        allocations = tuple(LotAllocationInput(positions[source_indices[index]].position_id, lot.lot_id, scenario.postings[source_indices[index]].account, destination_account, ExactValue(lot.quantity), RationalAmount.from_decimal(lot.total_cost) if lot.total_cost is not None else None) for index, lot in enumerate(scenario.lots))
        components = tuple(ComponentInput(f"{scenario.scenario_id}-component-{index}", detail.kind, ExactValue(detail.amount) if detail.amount is not None else None, detail.currency) for index, detail in enumerate(scenario.details))
        contributions = []
        for evidence_index, evidence in enumerate(scenario.evidence):
            if evidence.import_id:
                for field_name in sorted(evidence.fields):
                    contributions.append(ContributionInput(f"{scenario.scenario_id}-source-{evidence_index}-{field_name}", "import", "event", scenario.scenario_id, field_name, "set", now, import_id=evidence.import_id, document_id=document.document_id, value_text=dict(evidence.values).get(field_name)))
            if evidence.manual:
                for field_name in sorted(evidence.fields):
                    contributions.append(ContributionInput(f"{scenario.scenario_id}-manual-{field_name}", "manual", "event", scenario.scenario_id, field_name, "set", now, document_id=document.document_id, value_text=dict(evidence.values).get(field_name)))
        event = EventInput(scenario.scenario_id, scenario.kind, positions[0].effective_date, "complete" if scenario.complete else "incomplete", f"Synthetischer Vorgang {scenario.scenario_id}")
        self.store.save_event(PersistedEventInput(event, positions, components, (document,), (EventDocumentInput(document.document_id, "primary"),), tuple(contributions), lots, allocations))

    def test_persist_and_reopen_all_four_synthetic_reference_events(self):
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario.scenario_id):
                self._persist_scenario(scenario)
                reopened = SQLiteStore(self.database).load_event(scenario.scenario_id)
                self.assertIsNotNone(reopened)
                self.assertEqual(len(reopened.positions), len(scenario.postings))
                self.assertEqual(len(reopened.components), len(scenario.details))
                self.assertEqual(reopened.document_ids, (f"doc-{scenario.scenario_id}",))
                self.assertGreater(len(reopened.contributions), 0)
                self.assertEqual(len(reopened.lots), len(scenario.lots))
                self.assertEqual(len(reopened.lot_allocations), len(scenario.lots))
                for stored_lot, lot in zip(reopened.lots, scenario.lots, strict=True):
                    self.assertEqual(stored_lot.lot_id, lot.lot_id)
                    self.assertEqual(stored_lot.quantity, ExactValue(lot.quantity))
                    self.assertEqual(stored_lot.acquired_on, lot.acquired)
                    self.assertEqual(stored_lot.original_cost, ExactValue(lot.total_cost) if lot.total_cost is not None else None)
                    self.assertEqual(stored_lot.cost_currency, lot.cost_currency)
                for stored_allocation, lot in zip(reopened.lot_allocations, scenario.lots, strict=True):
                    self.assertEqual(stored_allocation.cost, RationalAmount.from_decimal(lot.total_cost) if lot.total_cost is not None else None)
                for stored, posting in zip(reopened.positions, scenario.postings, strict=True):
                    self.assertEqual((stored.account_id, stored.effective_date), (posting.account, posting.effective_date))
                    self.assertEqual(stored.amount or stored.quantity, ExactValue(posting.amount))

    def test_exact_decimal_round_trip_and_rational_index_value(self):
        self._persist_scenario(SCENARIOS[0])
        stored = SQLiteStore(self.database).load_event(SCENARIOS[0].scenario_id)
        self.assertEqual(stored.positions[0].quantity, ExactValue("2"))
        connection = self.store.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        finally:
            connection.close()
        self.store.put_balance_index(account_id="demo-depot", currency=None, instrument_id="demo-fund", as_of=SCENARIOS[0].postings[0].effective_date, value=None, rational_value=RationalAmount(100, 3), completeness="complete", data_revision=revision)
        with self.assertRaises(ValueError):
            self.store.put_balance_index(account_id="demo-depot", currency=None, instrument_id="demo-fund", as_of=SCENARIOS[0].postings[0].effective_date, value=None, rational_value=RationalAmount(100, 3), completeness="complete", data_revision=revision + 1)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute(
                "SELECT value_rational FROM balance_index WHERE account_id='demo-depot' AND asset_key='INSTRUMENT:demo-fund' AND as_of=?",
                (SCENARIOS[0].postings[0].effective_date.isoformat(),),
            ).fetchone()[0], "100/3")
        finally:
            connection.close()

    def test_large_money_crypto_precision_and_rational_lot_share_round_trip(self):
        now = datetime(2025, 1, 1, tzinfo=timezone.utc).isoformat()
        amount = ExactValue("123456789012345678901234567890.000000000000000001")
        quantity = ExactValue("0.000000000000000001")
        document = DocumentInput("exact-doc", hashlib.sha256(b"exact").hexdigest(), "exact.txt", "docs/exact.txt", "text/plain", now)
        record = PersistedEventInput(
            EventInput("exact-event", "synthetic", SCENARIOS[0].postings[0].effective_date),
            (
                PositionInput("exact-money", "demo-giro", SCENARIOS[0].postings[0].effective_date, currency="EUR", amount=amount),
                PositionInput("exact-crypto", "demo-depot", SCENARIOS[0].postings[0].effective_date, instrument_id="demo-fund", quantity=quantity),
            ),
            documents=(document,),
        )
        self.store.save_event(record)
        stored = SQLiteStore(self.database).load_event("exact-event")
        positions_by_id = {position.position_id: position for position in stored.positions}
        self.assertEqual(positions_by_id["exact-money"].amount, amount)
        self.assertEqual(positions_by_id["exact-crypto"].quantity, quantity)

    def test_invalid_double_kind_position_and_broken_foreign_key_are_rejected(self):
        bad_position = PositionInput("bad-position", "demo-giro", SCENARIOS[0].postings[0].effective_date, currency="EUR", amount=ExactValue("1"), instrument_id="demo-fund", quantity=ExactValue("1"))
        record = PersistedEventInput(EventInput("bad-event", "bad", bad_position.effective_date), (bad_position,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_event(record)
        broken_reference = PositionInput("broken-position", "missing-account", SCENARIOS[0].postings[0].effective_date, currency="EUR", amount=ExactValue("1"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_event(PersistedEventInput(EventInput("broken-event", "bad", broken_reference.effective_date), (broken_reference,)))

    def test_database_rejects_wrong_account_kind_update_bad_component_numbers_and_lot_source(self):
        scenario = SCENARIOS[3]
        self._persist_scenario(scenario)
        connection = self.store.connect()
        try:
            position_id = f"{scenario.scenario_id}-position-0"
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE positions SET currency='EUR', amount_decimal='1', instrument_id=NULL, quantity_decimal=NULL WHERE position_id=?", (position_id,))
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("INSERT INTO event_components(component_id, event_id, component_type, amount_decimal, currency) VALUES ('invalid-number-component', ?, 'fee', 'not-a-number', 'EUR')", (scenario.scenario_id,))
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("INSERT INTO lot_allocations(event_id, position_id, lot_id, source_account_id, destination_account_id, quantity_decimal, cost_rational) VALUES (?, ?, 'demo-lot-1', 'demo-depot-b', 'demo-depot-a', '1', '40/1')", (scenario.scenario_id, position_id))
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE lot_allocations SET source_account_id='demo-depot-b' WHERE event_id=? AND position_id=?", (scenario.scenario_id, position_id))
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("INSERT INTO acquisition_lots(lot_id, instrument_id, account_id, original_quantity_decimal) VALUES ('negative-lot', 'demo-fund', 'demo-depot-a', '-1')")
        finally:
            connection.close()

    def test_failed_component_rolls_back_preceding_event_and_positions_atomically(self):
        posting = SCENARIOS[0].postings[0]
        position = PositionInput("atomic-position", posting.account, posting.effective_date, instrument_id=posting.asset, quantity=ExactValue(posting.amount))
        bad_component = ComponentInput("atomic-component", "unsupported-type", ExactValue("1"), "EUR")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_event(PersistedEventInput(EventInput("atomic-event", "buy", posting.effective_date), (position,), (bad_component,)))
        self.assertIsNone(SQLiteStore(self.database).load_event("atomic-event"))

    def test_document_restriction_preserves_shared_event_provenance(self):
        scenario = SCENARIOS[0]
        self._persist_scenario(scenario)
        connection = self.store.connect()
        try:
            connection.execute("INSERT INTO events(event_id, kind, booking_date, completeness, revision) VALUES ('second-evidence-event', 'confirmation', '2025-11-12', 'complete', 1)")
            connection.execute("INSERT INTO event_documents(event_id, document_id, source_role) VALUES ('second-evidence-event', ?, 'confirmation')", (f"doc-{scenario.scenario_id}",))
        finally:
            connection.close()
        connection = self.store.connect()
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM documents WHERE document_id = ?", (f"doc-{scenario.scenario_id}",))
        finally:
            connection.close()
        self.assertIsNotNone(self.store.load_event(scenario.scenario_id))
        self.assertIsNotNone(self.store.load_event("second-evidence-event"))

    def test_identifier_values_are_contextual_not_globally_unique(self):
        connection = self.store.connect()
        try:
            connection.execute("INSERT INTO account_identifiers(identifier_id, account_id, identifier_type, context, value) VALUES ('id-a', 'demo-giro', 'bank_ref', 'year-2025', '123')")
            connection.execute("INSERT INTO account_identifiers(identifier_id, account_id, identifier_type, context, value) VALUES ('id-b', 'demo-savings', 'bank_ref', 'year-2025', '123')")
        finally:
            connection.close()

    def test_database_of_a_newer_program_is_refused_unchanged(self):
        older = Path(self.temporary.name) / "older-migrations"
        older.mkdir()
        for migration in sorted(self.store.migrations_dir.glob("[0-9][0-9][0-9][0-9]_*.sql"))[:-1]:
            shutil.copyfile(migration, older / migration.name)
        path = Path(self.temporary.name) / "newer.sqlite"
        SQLiteStore(path).migrate()

        def versions():
            connection = SQLiteStore(path).connect()
            try:
                return [tuple(row) for row in connection.execute("SELECT * FROM schema_migrations ORDER BY version")]
            finally:
                connection.close()
        before = versions()
        with self.assertRaisesRegex(RuntimeError, "neueren Portman-Version"):
            SQLiteStore(path, older).migrate()
        self.assertEqual(versions(), before)

    def test_migration_failure_rolls_back_ddl_and_migration_record(self):
        migration_dir = Path(self.temporary.name) / "broken-migrations"
        migration_dir.mkdir()
        (migration_dir / "0001_broken.sql").write_text("CREATE TABLE should_rollback(value TEXT);\nINSERT INTO missing_table VALUES ('failure');\n", encoding="utf-8")
        broken_path = Path(self.temporary.name) / "broken.sqlite"
        broken_store = SQLiteStore(broken_path, migration_dir)
        with self.assertRaises(sqlite3.OperationalError):
            broken_store.migrate()
        connection = broken_store.connect()
        try:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("should_rollback", tables)
            self.assertNotIn("schema_migrations", tables)
        finally:
            connection.close()

    def test_capital_action_fee_migration_backfills_existing_action_sources(self):
        legacy_migrations = Path(self.temporary.name) / "legacy-migrations"
        legacy_migrations.mkdir()
        for migration in self.store.migrations_dir.glob("[0-9][0-9][0-9][0-9]_*.sql"):
            if migration.name < "0032_capital_action_fee_provenance.sql":
                shutil.copyfile(migration, legacy_migrations / migration.name)
        legacy = SQLiteStore(Path(self.temporary.name) / "legacy.sqlite", legacy_migrations)
        legacy.migrate()
        account = legacy.save_account(AccountInput("Altes Depot", "position", "depot"), None)
        instrument = legacy.save_instrument(InstrumentInput("Altbestand", "equity"), None)
        opening = legacy.record_opening(OpeningBalanceInput(
            "legacy-fee-lot", account.account_id, date(2025,1,1), instrument_id=instrument.instrument_id,
            quantity=ExactValue("2"), acquisition_cost=ExactValue("10"), cost_currency="EUR"))
        with legacy.transaction() as connection:
            connection.execute("UPDATE acquisition_lots SET fee_decimal='1.5',fee_currency='EUR' WHERE lot_id=?", (opening.lot_id,))
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES('legacy-capital-action','capital_spin_off','2025-02-01','Alte Abspaltung','complete',1)")
            connection.execute(
                "INSERT INTO corporate_action_lot_sources(event_id,lot_id,account_id,instrument_id,source_position_id,allocation_quantity,allocated_cost_rational,retained_cost_rational,original_cost_decimal,cost_currency) "
                "VALUES('legacy-capital-action',?,?,?,'legacy-source-position','2','10/1','0/1','10','EUR')",
                (opening.lot_id, account.account_id, instrument.instrument_id),
            )
        legacy.migrations_dir = self.store.migrations_dir
        self.assertEqual(legacy.migrate(), ("0032_capital_action_fee_provenance.sql", "0033_dividend_reversal_links.sql", "0034_import_preview_generation.sql", "0035_instrument_review_status.sql", "0036_document_assignments.sql", "0037_instrument_attribution_open_depot.sql", "0038_instrument_tax_notices.sql", "0039_release_document_assignments.sql", "0040_document_assignment_origin.sql", "0041_orphan_rollback_contributions.sql", "0042_report_opening_balances.sql", "0043_import_document_folder.sql", "0044_tax_year_states.sql", "0045_reparse_runs.sql", "0046_contribution_event_document_index.sql", "0047_import_read_finished_at.sql", "0048_instrument_ter.sql", "0049_position_cash_types.sql", "0050_income_tax_confirmations.sql", "0051_security_transfer_legs.sql", "0052_lot_rational_costs.sql", "0053_tax_subject_church_tax.sql", "0054_advance_tax_base_rates.sql", "0055_depot_report_reconciliation_per_instrument.sql", "0056_component_rate_without_currency.sql", "0057_document_corporate_actions.sql", "0058_document_exchange_actions.sql", "0059_loss_offset_statements.sql", "0060_depot_report_entry_price_and_wkn.sql", "0061_complement_quantity_report_booking_date.sql", "0062_cost_reports.sql", "0063_report_opening_undated.sql", "0064_position_depot_booking_date.sql", "0065_manual_trade_amounts.sql", "0066_factsheet_cache.sql", "0067_zero_quantity_opening.sql", "0068_annual_tax_statements.sql", "0069_manual_trade_amount_purpose.sql", "0070_category_search_patterns.sql", "0071_annual_tax_customer_reference.sql", "0072_tax_institution_settings.sql", "0073_account_total_inclusion.sql", "0074_import_rejections.sql", "0075_loss_pot_openings.sql", "0076_tax_only_notices.sql", "0077_tax_basis_corrections.sql", "0078_stock_and_return_findings.sql"))
        connection = legacy.connect()
        try:
            row = connection.execute(
                "SELECT original_fee_decimal,original_fee_currency FROM corporate_action_lot_sources WHERE event_id='legacy-capital-action'"
            ).fetchone()
            self.assertEqual(tuple(row), ("1.5", "EUR"))
        finally:
            connection.close()

    def test_schema_has_durable_operation_key_and_shared_revision_index(self):
        connection = self.store.connect()
        try:
            operation_columns = {row["name"] for row in connection.execute("PRAGMA table_info(operations)")}
            self.assertTrue({"request_id", "input_hash", "result_text", "completed_at"}.issubset(operation_columns))
            operation_pk = [row["name"] for row in sorted(connection.execute("PRAGMA table_info(operations)"), key=lambda row: row["pk"]) if row["pk"]]
            self.assertEqual(operation_pk, ["request_id"])
            index_columns = {row["name"] for row in connection.execute("PRAGMA table_info(balance_index)")}
            self.assertTrue({"data_revision", "value_decimal", "value_rational", "as_of"}.issubset(index_columns))
            contribution_columns = {row["name"] for row in connection.execute("PRAGMA table_info(import_contributions)")}
            self.assertTrue({"import_id", "document_id", "source_kind", "field_name", "previous_value_text", "value_text"}.issubset(contribution_columns))
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 78)
        finally:
            connection.close()

    def test_migration_marks_unrecoverable_incomplete_event_reason_unknown(self):
        root = Path(self.temporary.name)
        old_migrations = root / "schema-15"
        old_migrations.mkdir()
        current_migrations = Path(__file__).parents[1] / "src" / "portman_v10" / "infrastructure" / "migrations"
        for migration in sorted(path for path in current_migrations.glob("*.sql") if path.name < "0016_"):
            shutil.copyfile(migration, old_migrations / migration.name)
        database = root / "old-schema.sqlite"
        old_store = SQLiteStore(database, old_migrations)
        old_store.migrate()
        with old_store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,completeness,revision) VALUES('legacy-incomplete','manual','2026-07-01','incomplete',1)")
            connection.execute("INSERT INTO events(event_id,kind,booking_date,completeness,revision) VALUES('legacy-report','CASH_BOOKING','2026-07-01','incomplete',1)")
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('legacy-import','2026-07-01T00:00:00+00:00','committed',1)")
            connection.execute(
                "INSERT INTO import_previews(import_id,revision,data_revision,normalized_preview_json,updated_at) VALUES('legacy-import',1,1,?,'2026-07-01T00:00:00+00:00')",
                (json.dumps({"items": [{"candidate_id": "candidate-1", "missing_fields": ["Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden"]}]}),),
            )
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES('legacy-contribution','legacy-import','legacy-report','import','event','event','create','{\"candidate_id\":\"candidate-1\"}','2026-07-01T00:00:00+00:00')"
            )

        migrated = SQLiteStore(database, current_migrations)
        self.assertEqual(migrated.migrate(), ("0016_event_completeness_reasons.sql", "0017_change_feed.sql", "0018_market_price_series.sql", "0019_exchange_rate_model.sql", "0020_depot_report_snapshots.sql", "0021_depot_report_index.sql", "0022_depot_report_financial_values.sql", "0023_depot_field_provenance.sql", "0024_depot_report_price.sql", "0025_depot_custody_price_currency.sql", "0026_event_instrument_attributions.sql", "0027_fifo_fee_allocations.sql", "0028_component_tax_detail.sql", "0029_depot_cash_account_links.sql", "0030_credit_card_account_subtype.sql", "0031_account_hard_delete_audit.sql", "0032_capital_action_fee_provenance.sql", "0033_dividend_reversal_links.sql", "0034_import_preview_generation.sql", "0035_instrument_review_status.sql", "0036_document_assignments.sql", "0037_instrument_attribution_open_depot.sql", "0038_instrument_tax_notices.sql", "0039_release_document_assignments.sql", "0040_document_assignment_origin.sql", "0041_orphan_rollback_contributions.sql", "0042_report_opening_balances.sql", "0043_import_document_folder.sql", "0044_tax_year_states.sql", "0045_reparse_runs.sql", "0046_contribution_event_document_index.sql", "0047_import_read_finished_at.sql", "0048_instrument_ter.sql", "0049_position_cash_types.sql", "0050_income_tax_confirmations.sql", "0051_security_transfer_legs.sql", "0052_lot_rational_costs.sql", "0053_tax_subject_church_tax.sql", "0054_advance_tax_base_rates.sql", "0055_depot_report_reconciliation_per_instrument.sql", "0056_component_rate_without_currency.sql", "0057_document_corporate_actions.sql", "0058_document_exchange_actions.sql", "0059_loss_offset_statements.sql", "0060_depot_report_entry_price_and_wkn.sql", "0061_complement_quantity_report_booking_date.sql", "0062_cost_reports.sql", "0063_report_opening_undated.sql", "0064_position_depot_booking_date.sql", "0065_manual_trade_amounts.sql", "0066_factsheet_cache.sql", "0067_zero_quantity_opening.sql", "0068_annual_tax_statements.sql", "0069_manual_trade_amount_purpose.sql", "0070_category_search_patterns.sql", "0071_annual_tax_customer_reference.sql", "0072_tax_institution_settings.sql", "0073_account_total_inclusion.sql", "0074_import_rejections.sql", "0075_loss_pot_openings.sql", "0076_tax_only_notices.sql", "0077_tax_basis_corrections.sql", "0078_stock_and_return_findings.sql"))
        summary = migrated.get_transaction("legacy-incomplete").summary
        self.assertEqual((summary.completeness, summary.completeness_reasons), ("incomplete", ("unbekannt",)))
        report_summary = migrated.get_transaction("legacy-report").summary
        self.assertEqual((report_summary.completeness, report_summary.completeness_reasons), ("complete", ()))
        self.assertEqual(report_summary.notices, (
            "Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden",
        ))
        audit = migrated.list_audit_changes(entity_type="event_completeness", entity_id="legacy-incomplete")
        self.assertEqual(len(audit.items), 1)

    def test_fixed_term_and_exemption_history_and_consumption_sources_persist(self):
        scenario = SCENARIOS[0]
        self._persist_scenario(scenario)
        connection = self.store.connect()
        try:
            connection.execute("INSERT INTO accounts (account_id,name,kind,subtype,institution,currency,reference_account_id,active,revision) VALUES ('demo-term', 'Demo Festgeld', 'cash', 'fixed_term', 'Synthetische Bank', 'EUR', NULL, 1, 1)")
            connection.execute("INSERT INTO fixed_term_details VALUES ('demo-term', '2025-01-01', '2026-01-01', '3.25')")
            connection.execute("INSERT INTO exemption_orders VALUES ('order-1', 'demo-owner', 2025, '2025-01-01', NULL, '1000', 1)")
            connection.execute("INSERT INTO exemption_orders VALUES ('order-2', 'demo-owner', 2025, '2025-06-01', NULL, '1200', 2)")
            connection.execute("INSERT INTO tax_consumption_statements(statement_id,tax_subject_id,tax_year,meaning,amount_decimal,as_of,completeness,source_event_key) VALUES ('consumption-1', 'demo-owner', 2025, 'cumulative', '2.4', '2025-12-31', 'complete', 'scenario')")
            connection.execute("INSERT INTO tax_consumption_sources VALUES ('tax-source-1', 'consumption-1', ?, NULL, 'primary')", (f"doc-{scenario.scenario_id}",))
            connection.commit()
            self.assertEqual(connection.execute("SELECT agreed_rate_decimal FROM fixed_term_details WHERE account_id='demo-term'").fetchone()[0], "3.25")
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM exemption_orders WHERE tax_subject_id='demo-owner' AND tax_year=2025").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM tax_consumption_sources WHERE statement_id='consumption-1'").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
