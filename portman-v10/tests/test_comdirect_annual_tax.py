"""P6 (0.66.0): comdirect-Steuerbescheinigung – Jahressummen laut Bank, über die Kundennummer dem Steuerbezug zugeordnet.

Die Bescheinigung gilt „für alle Privatkonten und / oder -depots“ der Kundennummer und nennt keine Depotnummer. Wie bei
Renault/Bank of Scotland (P5) gehört sie über die Kennung „Kundennummer“ (Kontext comdirect) zum Steuerbezug.
Synthetischer Beleg; keine echten Kunden- oder Kontodaten."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart,
                                               TaxSubjectInput)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

COMDIRECT = """Kundennummer Bezeichnung
123 4567890 Erika Musterfrau
comdirect
Steuerbescheinigung
Datum: 01.03.2025
X Bescheinigung für alle Privatkonten und / oder -depots
werden für das Kalenderjahr 2024 folgende Angaben bescheinigt:
Höhe der Kapitalerträge
Zeile 7 Anlage KAP 1.000,00 EUR
Höhe des in Anspruch genommenen Sparer-Pauschbetrages
Zeile 16 oder 17 Anlage KAP 100,00 EUR
Kapitalertragsteuer Zeile 37 Anlage KAP 225,00 EUR
Solidaritätszuschlag Zeile 38 Anlage KAP 12,37 EUR
"""


class ComdirectAnnualTaxTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _account(self, name, kind, subtype, customer_number):
        identifiers = (AccountIdentifier("customer_number", "comdirect", customer_number),)
        return self.workflow.save_account(AccountInput(name, kind, subtype, "comdirect", "EUR" if kind == "cash" else None,
                                                       identifiers=identifiers)).account_id

    def test_certificate_belongs_to_tax_subject_via_customer_number(self):
        subject = self.workflow.save_tax_subject(TaxSubjectInput("comdirect", "Person A", (
            self._account("Girokonto", "cash", "checking", "1234567890"),
            self._account("Depot", "position", "depot", "1234567890")), None)).tax_subject_id
        uploaded = self.workflow.upload_document(DocumentUpload("steuerbescheinigung.pdf", make_text_pdf(COMDIRECT)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item, = preview.items
        self.assertEqual((item.kind, item.review_status, item.movements), ("ANNUAL_TAX_STATEMENT", "information", ()))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "comdirect"))
        record, = self.workflow.list_annual_tax_statements(2024, subject)
        self.assertEqual((record.bank, record.customer_reference, record.covers_subject), ("comdirect", "1234567890", True))
        self.assertEqual({value.key: value.amount.text for value in record.values},
                         {"income_after_loss_offset": "1000", "exemption_used": "100", "capital_gains_tax": "225",
                          "solidarity_surcharge": "12.37"})


if __name__ == "__main__":
    unittest.main()
