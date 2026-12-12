"""comdirect C1 (11. Dezember 2026): Steuerübersicht des Finanzreports als Bankstand und „Verfügbar laut Bank“.

Synthetischer Beleg; keine echten Konto- oder Depotdaten."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from portman_v10.application.contracts import (AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ExemptionOrderInput,
                                               ImportStart, InstrumentInput, TaxSubjectInput)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

REPORT = """comdirect
Finanzreport Nr. 7 per 30.09.2025
Depotnummer: 123456
Depot
A1JX52 / Girosammelverwahrung
Muster ETF Welt
2,000 10,25 EUR 20,50
+0,00
15,00 +5,50
Depotgesamtwert 20,50 EUR
Steuerübersicht1
Steuerliche Daten EUR
Gewinne/Verluste Sonstige (Saldo) 345,67
Eingereichter Freibetrag 1.000,00
In Anspruch genommener Freibetrag 345,67
Verbleibender Freibetrag 654,33
Abgeführte Kapitalertragsteuer 0,00
1 Dieses ist keine Steuerbescheinigung."""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class ComdirectTaxOverviewTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "comdirect Depot", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.store.save_instrument(InstrumentInput("Muster ETF Welt", "fund", wkn="A1JX52"), None)
        self.subject = self.store.save_tax_subject(TaxSubjectInput("comdirect", "Person A", (self.depot.account_id,), None))
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self):
        uploaded = self.workflow.upload_document(DocumentUpload("finanzreport.pdf", make_text_pdf(REPORT)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "c1"))
        return preview

    def test_tax_overview_is_information_and_bank_available_c1(self, _link):
        preview = self._import()
        state, = [item for item in preview.items if item.kind == "LOSS_OFFSET"]
        self.assertEqual((state.review_status, state.account_ids, state.movements), ("information", (self.depot.account_id,), ()))
        self.workflow.save_exemption_order(ExemptionOrderInput(self.subject.tax_subject_id, 2025, date(2025, 1, 1), None,
                                                               ExactValue("1000"), None))
        summary = self.store.get_tax_summary(self.subject.tax_subject_id, 2025, date(2025, 12, 31))
        self.assertEqual((summary.bank_available.text, summary.bank_as_of), ("654.33", date(2025, 9, 30)))
        self.assertIsNone(self.store.get_tax_summary(self.subject.tax_subject_id, 2025, date(2025, 9, 29)).bank_available,
                          "Stand erst ab dem Reportstichtag")

    def test_reparse_adds_missing_bank_state_once_c1(self, _link):
        self._import()
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM loss_offset_statements")
        run = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertEqual(dict(run.counts).get("Bankstand Verlustverrechnung nachgetragen"), 1)
        again = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertNotIn("Bankstand Verlustverrechnung nachgetragen", dict(again.counts))


if __name__ == "__main__":
    unittest.main()
