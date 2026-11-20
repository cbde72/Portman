"""V10-183 / Parser 0.16.0 (Auftrag 4.35): ING-Depotübersicht als CSV-Export ist ein übernehmbarer Depotbestand."""
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, InstrumentInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.server import create_app

HEADER = ("ISIN,Wertpapiername,Stück/Nominale,Einheitskennzeichen,Einstandskurs,Währung,Einstandswert,Währung,Bewertungskurs,"
          "Währung,Zeit,Handelsplatz,Kurswert,Währung,Gewinn/Verlust,Währung,Gewinn/Verlust (%)")
EXPORT = ("﻿Depotübersicht vom 03.11.2026 21:34,,,,,,,,,,,,,,,,\r\n"
          "Kunde,\"Erika Muster\",,,,,,,,,,,,,,,\r\n,,,,,,,,,,,,,,,,\r\nDepotnummer,1234567890,,,,,,,,,,,,,,,\r\n,,,,,,,,,,,,,,,,\r\n"
          f"{HEADER}\r\n"
          "DE000BASF111,BASF SE NA O.N.,2.5,Stück,40,EUR,100,EUR,50,EUR,21:29 Uhr,Direkthandel,125,EUR,25,EUR,0.25\r\n"
          ",,,,,Depot-Gesamtwert,100,EUR,,,,,{total},EUR,25,EUR,0.25\r\n")
BASE_URL = "http://127.0.0.1:8765"


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class IngDepotCsvTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING",
            identifiers=(AccountIdentifier("depot_number", "ING", "1234567890"),)), None)
        self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _preview(self, content, name="depotuebersicht.csv"):
        uploaded = self.workflow.upload_document(DocumentUpload(name, content))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        return uploaded, job, self.workflow.get_import_preview(job.import_id)

    def test_complete_export_is_committed_as_report_snapshot_with_values(self, _link):
        uploaded, job, preview = self._preview(EXPORT.format(total="125").encode("utf-8"))
        self.assertEqual(uploaded.document.media_type, "text/csv")
        item = next(value for value in preview.items if value.report_snapshot is not None)
        self.assertEqual(item.handler_id, "depotuebersicht")
        self.assertEqual(item.report_snapshot.depot_account_id, self.depot.account_id)
        self.assertTrue(item.report_snapshot.complete, item.missing_fields)
        position = item.report_snapshot.positions[0]
        self.assertEqual((position.quantity.text, position.market_value.text, position.purchase_value.text), ("2.5", "125", "100"))
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-csv-commit"))
        self.assertEqual(len(committed.report_snapshot_ids), 1)

    def test_total_mismatch_blocks_snapshot(self, _link):
        _uploaded, job, preview = self._preview(EXPORT.format(total="126").encode("utf-8"))
        item = next(value for value in preview.items if value.report_snapshot is not None)
        self.assertFalse(item.report_snapshot.complete)
        self.assertIn("DEPOT_LIST_COMPLETENESS_UNKNOWN", item.missing_codes)
        self.assertFalse(self.workflow.get_import_review_state(job.import_id).commit_ready)

    def test_shifted_columns_yield_no_snapshot_and_a_visible_reason(self, _link):
        broken = EXPORT.format(total="125").replace("Depotübersicht vom 03.11.2026 21:34,", "Depotbewertung,vom,03.11.2026,21:34,")
        _uploaded, job, preview = self._preview(broken.encode("utf-8"))
        self.assertEqual([value for value in preview.items if value.report_snapshot is not None], [])
        result = self.workflow.get_import_document_results(job.job_id)[0]
        self.assertEqual(result.status, "needs_review")
        self.assertTrue(any("Spaltenaufbau" in message for message in result.warning_messages), result.warning_messages)

    def test_non_utf8_csv_is_reported_as_invalid_document(self, _link):
        _uploaded, job, _preview = self._preview(EXPORT.format(total="125").lstrip("﻿").encode("cp1252"))
        result = self.workflow.get_import_document_results(job.job_id)[0]
        self.assertEqual((result.status, result.error_code.value), ("failed", "INVALID_DOCUMENT"))

    def test_position_missing_in_newer_complete_report_is_zero_and_not_carried_forward(self, _link):
        """V10-182: ältere Reportwerte einer Position, die der neuere vollständige Report nicht mehr enthält, zählen nicht."""
        from datetime import date
        self.store.save_instrument(InstrumentInput("SAP SE", "stock", isin="DE0007164600"), None)
        sap = "DE0007164600,SAP SE O.N.,1.5,Stück,80,EUR,120,EUR,100,EUR,21:29 Uhr,Direkthandel,150,EUR,30,EUR,0.25\r\n"
        older = (EXPORT.replace("03.11.2026", "01.10.2026").replace(",,,,,Depot-Gesamtwert,100,", sap + ",,,,,Depot-Gesamtwert,220,")
                 .format(total="275"))
        for content in (older, EXPORT.format(total="125")):
            _uploaded, job, preview = self._preview(content.encode("utf-8"), name=f"depot-{len(content)}.csv")
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "v10-182-" + job.import_id))
        between = self.workflow.get_depot_holdings(date(2026, 10, 15), (self.depot.account_id,))
        self.assertEqual(next(item for item in between.totals if item.metric == "market_value").amount.text, "275")
        holdings = self.workflow.get_depot_holdings(date(2026, 11, 18), (self.depot.account_id,))
        market = next(item for item in holdings.totals if item.metric == "market_value")
        self.assertEqual((market.amount.text, market.completeness), ("125", "complete"))
        sap_id = self.store.match_instrument_identifier("ISIN", "standard", "DE0007164600")[0]
        closed = [item for item in holdings.items if item.instrument_id == sap_id]
        self.assertEqual(len(closed), 1, "Buchungen zeigen noch Bestand – Abweichung zum Report bleibt sichtbar")
        self.assertEqual((closed[0].report_as_of, closed[0].report_quantity.numerator, closed[0].market_value.text,
                          closed[0].current_quantity.to_storage_text()), (date(2026, 11, 3), 0, "0", "3/2"))
        self.store.save_event(PersistedEventInput(
            EventInput("v10-182-sale", "SELL", date(2026, 10, 20)),
            (PositionInput("v10-182-sale-position", self.depot.account_id, date(2026, 10, 20),
                           instrument_id=sap_id, quantity=ExactValue("-1.5")),)))
        after_sale = self.workflow.get_depot_holdings(date(2026, 11, 18), (self.depot.account_id,))
        self.assertNotIn(sap_id, [item.instrument_id for item in after_sale.items], "laut Report und Buchungen 0 → keine Zeile")
        self.assertEqual(next(item for item in after_sale.totals if item.metric == "market_value").amount.text, "125")

    def test_web_accepts_csv_upload_and_shows_original_as_text(self, _link):
        client = create_app(self.workflow, profile="test-web").test_client()
        token = re.search(r'name="_csrf_token" value="([^"]+)"', client.get("/", base_url=BASE_URL).get_data(as_text=True)).group(1)
        response = client.post("/imports", base_url=BASE_URL, headers={"Origin": BASE_URL}, content_type="multipart/form-data",
                               data={"_csrf_token": token, "pdf": (BytesIO(EXPORT.format(total="125").encode("utf-8")), "depot.csv")})
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        job = self.workflow.wait(response.headers["Location"].rsplit("/", 1)[-1], 10)
        document_id = self.workflow.get_import_document_results(job.job_id)[0].document_id
        original = client.get(f"/documents/{document_id}", base_url=BASE_URL)
        self.assertEqual(original.mimetype, "text/plain")
        self.assertIn("Depotnummer,1234567890", original.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
