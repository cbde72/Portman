"""V10-184 / Parser 0.17.0 (Auftrag 4.36): comdirect-Depotübersicht als CSV-Export ist ein übernehmbarer Depotbestand."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore

EXPORT = """﻿2026-11-03 00:00:00,,,,,,,,,,
Stück / Nominale,WKN,Typ,Währung,Bezeichnung,Wert in EUR,Differenz seit Kauf absolut,Differenz seit Kauf relativ,Kaufwert in EUR,Aktueller Kurs,ISIN
2.5,BASF11,Aktie,EUR,BASF SE NA O.N.,125.004,25,0.25,100,50.0016,DE000BASF111
10,A0D8Q4,ETF,EUR,MUSTER ETF,200.01,50,0.33,150,20.001,
DEPOTÜBERSICHT,,,,,,,,,,
Inhaber: ,Erika Muster,,,,,,,,,
Datum: ,2026-11-03 00:00:00,19:18:00,,,,,,,,
Kundennummer: ,102 1234567,,,,,,,,,
Depotwert,EUR,{total},,,,,,,,
Kaufwert,EUR,250,,,,,,,,
Enthält aktuell ausgeführte Orders: Nein,,,,,,,,,,
"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class ComdirectDepotCsvTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "comdirect Depot", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "1234567"),)), None)
        self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111", wkn="BASF11"), None)
        self.store.save_instrument(InstrumentInput("Muster ETF", "fund", wkn="A0D8Q4"), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _preview(self, total):
        uploaded = self.workflow.upload_document(DocumentUpload("depot.csv", EXPORT.format(total=total).encode("utf-8")))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        return job, preview, next(item for item in preview.items if item.report_snapshot is not None)

    def test_export_within_rounding_is_committed_to_depot_of_customer_stem(self, _link):
        job, preview, item = self._preview("325.02")
        self.assertEqual((item.plugin_id, item.handler_id), ("comdirect.finanzreport", "depotuebersicht"))
        self.assertEqual(item.report_snapshot.depot_account_id, self.depot.account_id)
        self.assertTrue(item.report_snapshot.complete, item.missing_fields)
        self.assertEqual(len(item.instrument_ids), 2, "ISIN- und WKN-Position werden vorhandenen Wertpapieren zugeordnet")
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "comdirect-csv-commit"))
        self.assertEqual(len(committed.report_snapshot_ids), 1)

    def test_total_beyond_rounding_blocks_snapshot(self, _link):
        job, _preview, item = self._preview("325.10")
        self.assertFalse(item.report_snapshot.complete)
        self.assertFalse(self.workflow.get_import_review_state(job.import_id).commit_ready)


if __name__ == "__main__":
    unittest.main()
