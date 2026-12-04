"""Parserauftrag 4.65 / Parser 0.35.6: finanzen.net-zero-Depotübersicht (CSV) ohne Depotnummer als Depotbestand."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore

EXPORT = ("﻿Name;ISIN;WKN;Art;Anzahl;Verfügbar;Kaufkurs;Kaufwert;Kurs;Kurszeit;Kursdatum;Wert;Erfolg [%];Erfolg [EUR];Notiz\r\n"
          "MUSTER AG;DE000BASF111;BASF11;AKTIE;2,5;2,5;40,00;100,00;50,0016;21:18:38;03.11.2026;125,00;25,00;25,00;\r\n"
          "MUSTER ETF;XF0000E54171;A0D8Q4;ETF;1.000;1.000;1,5;1.500,00;2,001;21:17:20;03.11.2026;2.001,00;33,40;501,00;\r\n")


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class ZeroDepotCsvTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self._baader_depot("Baader Depot", "1000001")
        self.store.save_instrument(InstrumentInput("Muster AG", "stock", isin="DE000BASF111", wkn="BASF11"), None)
        self.store.save_instrument(InstrumentInput("Muster ETF", "fund", isin="XF0000E54171", wkn="A0D8Q4"), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _baader_depot(self, name, number, active=True):
        account = self.store.save_account(AccountInput(
            name, "position", "depot", "Baader Bank",
            identifiers=(AccountIdentifier("depot_number", "baader bank", number),)), None)
        return account if active else self.store.deactivate_account(account.account_id, account.revision)

    def _preview(self, filename="ZERO-pos-03.11.2026.csv", account_hint=None):
        uploaded = self.workflow.upload_document(DocumentUpload(filename, EXPORT.encode("utf-8")))
        job = self.workflow.wait(self.workflow.start_import(
            ImportStart((uploaded.document.document_id,), account_hint=account_hint)).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        return job, preview, next((item for item in preview.items if item.report_snapshot is not None), None)

    def test_export_is_assigned_to_single_baader_depot_and_committed_with_purchase_values(self, _link):
        job, preview, item = self._preview()
        self.assertEqual((item.plugin_id, item.handler_id), ("baader.pdf", "zero_depotuebersicht"))
        self.assertEqual(item.report_snapshot.as_of, date(2026, 11, 3), "Stichtag aus dem ursprünglichen Dateinamen")
        self.assertIsNone(item.report_snapshot.depot_number)
        self.assertEqual(item.report_snapshot.depot_account_id, self.depot.account_id)
        self.assertTrue(item.report_snapshot.complete, item.missing_fields)
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "zero-csv-commit"))
        self.assertEqual(len(committed.report_snapshot_ids), 1)
        holdings = {item.security_wkn: item for item in
                    self.workflow.get_depot_holdings(date(2026, 11, 3), (self.depot.account_id,)).items}
        share = holdings["BASF11"]
        self.assertEqual(share.status, "reported")
        self.assertEqual((share.report_quantity.to_storage_text(), share.purchase_value.text, share.gain_loss.text,
                          share.entry_price_source), ("5/2", "100", "25", "reported"))

    def test_inactive_second_depot_does_not_block_assignment(self, _link):
        self._baader_depot("Altes Baader Depot", "1000002", active=False)
        _job, _preview, item = self._preview()
        self.assertEqual(item.report_snapshot.depot_account_id, self.depot.account_id)

    def test_two_active_baader_depots_need_depot_choice_at_import(self, _link):
        second = self._baader_depot("Zweites Baader Depot", "1000002")
        job, _preview, item = self._preview()
        self.assertIsNone(item.report_snapshot.depot_account_id)
        self.assertFalse(item.report_snapshot.complete)
        self.assertIn("eindeutige Depotzuordnung fehlt", item.missing_fields)
        self.assertFalse(self.workflow.get_import_review_state(job.import_id).commit_ready)
        _job, _preview, chosen = self._preview(account_hint=second.account_id)
        self.assertEqual(chosen.report_snapshot.depot_account_id, second.account_id)
        self.assertTrue(chosen.report_snapshot.complete, chosen.missing_fields)

    def test_filename_without_date_gives_no_snapshot(self, _link):
        _job, preview, item = self._preview("depot.csv")
        self.assertIsNone(item)
        self.assertNotIn("complete_candidate", {value.review_status for value in preview.items})


if __name__ == "__main__":
    unittest.main()
