"""V10-143: belegter einseitiger Depoteingang (Baader, Parser 0.12 / Auftrag 4.24).

Synthetische Belege; keine echten Depot- oder Kontonummern.
"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, ConflictDecision, DocumentUpload, ErrorCode,
    ExecuteRollback, ImportStart, InstrumentInput, RollbackSelection,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

DEPOT_NUMBER = "1234567890"
ISIN = "DE0008474511"


OTHER_ISIN = "DE000BAY0017"


def transfer_text(title="Depoteinlieferung", quantity="2", reference="EINLIEFERUNG-123.45", depot=DEPOT_NUMBER,
                  isin=ISIN, wkn="BASF11"):
    return f"""Baader Bank AG
Depot-Nr.: {depot}
{title}
Nominale ISIN: {isin} WKN: {wkn} Lieferung
STK {quantity} Beispiel AG
Lagerstelle: 123 Valuta: 01.07.2026
{reference}
"""


class DepotTransferImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "Baader Depot", "position", "depot", "Baader Bank",
            identifiers=(AccountIdentifier("depot_number", "baader bank", DEPOT_NUMBER),),
        ), None)
        self.instrument = self.store.save_instrument(InstrumentInput("Beispiel AG", "security", isin=ISIN), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _preview(self, text, name):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        return job, self.workflow.get_import_preview(job.import_id)

    def _accept(self, job, preview, request_id):
        item = preview.items[0]
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision),
                                          preview.revision)
        preview = self.workflow.get_import_preview(job.import_id)
        return self.workflow.commit_import(CommitImport(job.import_id, preview.revision, request_id))

    def _quantities(self):
        connection = self.store.connect()
        try:
            return [(row[0], row[1], row[2]) for row in connection.execute(
                "SELECT account_id,instrument_id,quantity_decimal FROM positions WHERE instrument_id IS NOT NULL ORDER BY position_id")]
        finally:
            connection.close()

    def test_one_sided_inbound_needs_explicit_accept_and_books_only_target_quantity_with_notice(self):
        job, preview = self._preview(transfer_text(), "synthetic-transfer.pdf")
        item = preview.items[0]
        self.assertEqual((item.plugin_id, item.handler_id, item.kind), ("baader.pdf", "depotuebertrag", "TRANSFER_IN"))
        self.assertEqual(item.review_status, "needs_review")
        self.assertEqual(item.missing_fields, ())
        self.assertEqual([value.code for value in item.warnings], ["TRANSFER_ONE_SIDED"])
        references = dict(item.references)
        self.assertEqual(references["transfer_direction"], "INBOUND")
        self.assertIsNone(references["transfer_counterpart_depot"])
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertIsNone(review.items[0].automatic_action)
        self.assertIn("accept", review.items[0].allowed_actions)

        report = self._accept(job, preview, "transfer-accept")

        self.assertEqual(len(report.created_event_ids), 1)
        self.assertEqual(self._quantities(), [(self.depot.account_id, self.instrument.instrument_id, "2")])
        connection = self.store.connect()
        try:
            event = connection.execute("SELECT kind,booking_date,bank_reference FROM events").fetchone()
            notices = [row[0] for row in connection.execute("SELECT item_text FROM event_completeness_items WHERE event_id=?",
                                                            (report.created_event_ids[0],))]
            lots = connection.execute("SELECT count(*) FROM acquisition_lots").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(tuple(event), ("TRANSFER_IN", "2026-07-01", "123.45"))
        self.assertTrue(any("Einseitiger Depoteingang" in value for value in notices))
        self.assertEqual(lots, 0)  # keine Anschaffungskosten belegt, kein erfundenes Lot

    def test_inbound_creates_missing_instrument_and_appears_in_holdings(self):
        from datetime import date
        connection = self.store.connect()
        try:
            connection.execute("DELETE FROM instrument_identifiers")
            connection.execute("DELETE FROM instruments")
            connection.commit()
        finally:
            connection.close()
        job, preview = self._preview(transfer_text(), "synthetic-transfer-new.pdf")
        self.assertEqual(preview.items[0].instrument_resolution, "will_create")

        report = self._accept(job, preview, "transfer-new-instrument")

        self.assertEqual(len(report.created_instrument_ids), 1)
        before = self.workflow.get_depot_holdings(date(2026, 6, 30), (self.depot.account_id,))
        after = self.workflow.get_depot_holdings(date(2026, 7, 1), (self.depot.account_id,))
        self.assertEqual(before.items, ())
        # Ohne Eröffnungsbestand oder Depotreport bleibt der Indexwert nach bestehender V10-Regel unbekannt.
        self.assertEqual([(value.instrument_id, value.status) for value in after.items],
                         [(report.created_instrument_ids[0], "unknown")])

    def test_same_document_and_copy_with_same_reference_are_not_booked_twice(self):
        job, preview = self._preview(transfer_text(), "synthetic-transfer.pdf")
        self._accept(job, preview, "transfer-first")

        _job, repeated = self._preview(transfer_text(), "synthetic-transfer-again.pdf")
        self.assertTrue(any(value.code == ErrorCode.POSSIBLE_DUPLICATE for value in repeated.items[0].conflicts))
        copy_job, copy = self._preview(transfer_text() + "Kopie\n", "synthetic-transfer-copy.pdf")
        self.assertTrue(any(value.code == ErrorCode.POSSIBLE_DUPLICATE for value in copy.items[0].conflicts))
        review = self.workflow.get_import_review_state(copy_job.import_id)
        self.assertNotIn("accept", review.items[0].allowed_actions)
        self.assertEqual(len(self._quantities()), 1)

    def test_rollback_removes_transfer_position(self):
        job, preview = self._preview(transfer_text(quantity="0,125"), "synthetic-partial-transfer.pdf")
        self._accept(job, preview, "transfer-partial")
        self.assertEqual(self._quantities()[0][2], "0.125")

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "transfer-rollback"))

        self.assertEqual(self._quantities(), [])

    def test_partial_inbound_adds_to_existing_holding_and_rollback_restores_it(self):
        """Prüfbefund V10-143: echter Teilübertrag in ein Depot mit vorhandenem Bestand desselben Wertpapiers."""
        from datetime import date

        from portman_v10.application.contracts import OpeningBalanceInput
        from portman_v10.domain.values import ExactValue

        self.store.record_opening(OpeningBalanceInput("transfer-existing-holding", self.depot.account_id, date(2026, 6, 1),
                                                      instrument_id=self.instrument.instrument_id, quantity=ExactValue("10")))

        def holding(day):
            items = self.workflow.get_depot_holdings(day, (self.depot.account_id,)).items
            self.assertEqual([value.instrument_id for value in items], [self.instrument.instrument_id])
            return items[0].current_quantity.to_storage_text()

        self.assertEqual(holding(date(2026, 7, 1)), "10/1")
        job, preview = self._preview(transfer_text(quantity="2,5"), "synthetic-partial-into-existing.pdf")
        self.assertEqual(preview.items[0].instrument_resolution, "existing")
        report = self._accept(job, preview, "transfer-into-existing")
        self.assertEqual(report.created_instrument_ids, ())

        self.assertEqual(holding(date(2026, 6, 30)), "10/1")  # vor dem Übertragstag unverändert
        self.assertEqual(holding(date(2026, 7, 1)), "25/2")   # 10 + 2,5 exakt, kein zweites Instrument

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "transfer-into-existing-rollback"))
        self.assertEqual(holding(date(2026, 7, 1)), "10/1")  # Eröffnungsbestand bleibt, nur der Eingang ist weg

    def test_rollback_also_removes_index_created_instrument_and_notice(self):
        connection = self.store.connect()
        try:
            connection.execute("DELETE FROM instrument_identifiers")
            connection.execute("DELETE FROM instruments")
            connection.commit()
        finally:
            connection.close()
        job, preview = self._preview(transfer_text(), "synthetic-rollback-full.pdf")
        report = self._accept(job, preview, "transfer-rollback-full")
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "transfer-rollback-full-undo"))
        connection = self.store.connect()
        try:
            counts = [connection.execute(sql).fetchone()[0] for sql in (
                "SELECT count(*) FROM positions", "SELECT count(*) FROM balance_index",
                "SELECT count(*) FROM instruments", "SELECT count(*) FROM event_completeness_items")]
        finally:
            connection.close()
        self.assertEqual(counts, [0, 0, 0, 0], report.created_instrument_ids)
        # Nach der Rücknahme ist derselbe Beleg erneut übernehmbar.
        job, preview = self._preview(transfer_text(), "synthetic-rollback-full-again.pdf")
        self.assertFalse(preview.items[0].conflicts)

    def test_same_reference_for_another_security_is_its_own_transfer(self):
        """Prüfbefund H1: eine Übertragsreferenz kann mehrere Wertpapiere umfassen (Instrument neu bzw. vorhanden)."""
        job, preview = self._preview(transfer_text(), "synthetic-first-security.pdf")
        self._accept(job, preview, "transfer-first-security")
        job, preview = self._preview(transfer_text(isin=OTHER_ISIN, wkn="BAY001"), "synthetic-second-security.pdf")
        self.assertEqual(self.workflow.get_job(job.job_id).state, "needs_review")
        item = preview.items[0]
        self.assertFalse(item.conflicts)
        self.assertEqual(item.instrument_resolution, "will_create")
        self._accept(job, preview, "transfer-second-security")
        self.store.save_instrument(InstrumentInput("Dritte AG", "security", isin="DE0007100000"), None)
        job, preview = self._preview(transfer_text(isin="DE0007100000", wkn="710000"), "synthetic-third-security.pdf")
        self.assertFalse(preview.items[0].conflicts)
        self._accept(job, preview, "transfer-third-security")
        self.assertEqual(len(self._quantities()), 3)

    def test_two_securities_with_same_reference_in_one_import_stay_separate(self):
        """Prüfbefund H2: keine stille Verschmelzung zweier Wertpapiere mit gleicher Referenz."""
        uploads = [self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text))) for name, text in (
            ("synthetic-a.pdf", transfer_text(isin="DE0007100000", wkn="710000")),
            ("synthetic-b.pdf", transfer_text(isin=OTHER_ISIN, wkn="BAY001")))]
        job = self.workflow.wait(self.workflow.start_import(ImportStart(tuple(value.document.document_id for value in uploads))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(len(preview.items), 2)
        self.assertTrue(all(";" not in (item.document_name or "") and not item.conflicts for item in preview.items))

    def test_same_reference_in_other_depot_is_its_own_transfer(self):
        self.store.save_account(AccountInput(
            "Zweites Baader Depot", "position", "depot", "Baader Bank",
            identifiers=(AccountIdentifier("depot_number", "baader bank", "2222222222"),),
        ), None)
        job, preview = self._preview(transfer_text(), "synthetic-depot-one.pdf")
        self._accept(job, preview, "transfer-depot-one")
        job, preview = self._preview(transfer_text(depot="2222222222"), "synthetic-depot-two.pdf")
        self.assertFalse(preview.items[0].conflicts)

    def test_one_sided_inbound_is_excluded_from_bulk_acceptance(self):
        """Prüfbefund M1: „Alle annehmen“ erfasst den einseitigen Eingang nicht."""
        from portman_v10.web.server import _bulk_decisions
        job, preview = self._preview(transfer_text(), "synthetic-bulk.pdf")
        review = self.workflow.get_import_review_state(job.import_id)
        self.assertIn("accept", review.items[0].allowed_actions)
        self.assertFalse(review.items[0].bulk_acceptable)
        self.assertEqual(_bulk_decisions(preview, {value.candidate_id: value for value in review.items}), ())

    def test_outbound_transfer_stays_unreleased(self):
        job, preview = self._preview(transfer_text("Depotauslieferung", reference="AUSLIEFERUNG-123.46"), "synthetic-out.pdf")
        item = preview.items[0]
        self.assertEqual(item.kind, "TRANSFER_OUT")
        self.assertIn("HANDLER_NOT_RELEASED", item.missing_codes)
        self.assertNotIn("accept", self.workflow.get_import_review_state(job.import_id).items[0].allowed_actions)

    def test_unknown_target_depot_blocks_acceptance(self):
        job, preview = self._preview(transfer_text(depot="9999999999"), "synthetic-unknown-depot.pdf")
        item = preview.items[0]
        self.assertIn("ACCOUNT_UNASSIGNED", item.missing_codes)
        self.assertNotIn("accept", self.workflow.get_import_review_state(job.import_id).items[0].allowed_actions)
        item = preview.items[0]
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision),
                                          preview.revision)
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "blocked"))
        self.assertEqual(self._quantities(), [])


class TransferReviewTests(unittest.TestCase):
    """Prüfregeln auf Parserebene: widersprüchliche oder fehlende Übertragsangaben und V10-Quelldepot."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = SQLiteStore(Path(temp.name) / "v10.sqlite")
        self.store.migrate()
        from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter
        self.adapter = PortmanParserAdapter(self.store)

    def _event(self, **overrides):
        from datetime import date
        from decimal import Decimal
        from portman_parsers.api import (Depot, FieldValue, FinancialEvent, SecurityMovement, SecurityTransferDetails,
                                         TransferDirection)
        values = dict(direction=TransferDirection.INBOUND, direction_evidence_ids=("e1",), target_depot_ref=DEPOT_NUMBER,
                      target_depot_ref_evidence_ids=("e2",), security_isin=ISIN, security_isin_evidence_ids=("e3",),
                      quantity=Decimal("2"), quantity_evidence_ids=("e3",), transfer_date=date(2026, 7, 1),
                      transfer_date_evidence_ids=("e4",), reference="R-1", reference_evidence_ids=("e5",))
        values.update(overrides)
        details = SecurityTransferDetails(**values)
        movement = SecurityMovement("m1", "ev1", ISIN, Decimal("2"), ("e3",), "d1")
        event = FinancialEvent("ev1", "doc", "TRANSFER_IN", date(2026, 7, 1), security_movements=(movement,),
                               bank_reference="R-1", bank_reference_status="RECOGNIZED", bank_reference_evidence_ids=("e5",),
                               transfer_details=details)
        depots = {"d1": Depot("d1", depot_number=FieldValue.from_pdf(DEPOT_NUMBER, 1, "e2"))}
        return event, depots

    def test_complete_inbound_has_no_gaps_and_one_sided_notice(self):
        gaps, references, notice = self.adapter._transfer_review(*self._event())
        self.assertEqual(gaps, ())
        self.assertIn("nicht genannt", notice)
        self.assertEqual(dict(references)["transfer_direction"], "INBOUND")

    def test_contradicting_quantity_reference_and_depot_are_gaps(self):
        from decimal import Decimal
        gaps, _references, _notice = self.adapter._transfer_review(*self._event(
            quantity=Decimal("3"), reference="R-2", target_depot_ref="1111111111"))
        self.assertEqual(len(gaps), 3)
        from portman_v10.infrastructure.parser_adapter import _missing_codes
        self.assertEqual(set(_missing_codes(gaps)), {"TRANSFER_DETAILS_INVALID"})

    def test_missing_details_block(self):
        event, depots = self._event()
        from dataclasses import replace
        gaps, _references, notice = self.adapter._transfer_review(replace(event, transfer_details=None), depots)
        self.assertEqual(len(gaps), 1)
        self.assertIsNone(notice)

    def test_named_source_depot_kept_in_v10_blocks_one_sided_inbound(self):
        self.store.save_account(AccountInput(
            "Anderes Depot", "position", "depot", "Andere Bank",
            identifiers=(AccountIdentifier("depot_number", "andere bank", "5555555555"),),
        ), None)
        gaps, references, _notice = self.adapter._transfer_review(*self._event(
            source_depot_ref="5555555555", source_depot_ref_evidence_ids=("e6",)))
        from portman_v10.infrastructure.parser_adapter import _missing_codes
        self.assertEqual(_missing_codes(gaps), ("TRANSFER_SOURCE_IN_V10",))
        self.assertEqual(dict(references)["transfer_counterpart_depot"], "5555555555")

    def test_named_external_source_depot_stays_one_sided(self):
        gaps, _references, notice = self.adapter._transfer_review(*self._event(
            source_depot_ref="7777777777", source_depot_ref_evidence_ids=("e6",)))
        self.assertEqual(gaps, ())
        self.assertIn("7777777777 wird in V10 nicht geführt", notice)


if __name__ == "__main__":
    unittest.main()
