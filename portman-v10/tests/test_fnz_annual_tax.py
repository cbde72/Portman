"""FNZ-Prüfbefund F3 (11. Dezember 2026): Jahressteuerbescheinigung – Jahressummen laut Bank speichern und abgleichen.

Synthetischer Beleg; keine echten Depot- oder Kontodaten."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart,
                                               TaxSubjectInput)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

CERTIFICATE = """European Bank for Financial Services GmbH
Steuerbescheinigung 2023
ca Bescheinigung fuer alle Privatkonten und / oder -depots
werden
ca für das Kalenderjahr 2023 c für den Zeitraum
folgende Angaben bescheinigt:
Steuerliche Bezeichnung EUR
Zeile 7 Höhe der Kapitalerträge 1.234,56
Zeile 16 oder 17 Höhe des in Anspruch genommenen Sparer-Pauschbetrages 801,00
Zeile 37 Kapitalertragsteuer 108,39
Zeile 38 Solidaritätszuschlag 5,96
Depot-/Konto-Nr: 12345678901
"""


class FnzAnnualTaxTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "FNZ Depot", "position", "depot", "FNZ Bank",
            identifiers=(AccountIdentifier("depot_number", "fnz bank", "12345678901"),)), None)
        self.subject = self.store.save_tax_subject(TaxSubjectInput("FNZ", "Person A", (self.depot.account_id,), None))
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def test_certificate_is_information_with_bank_sums_of_the_depot(self):
        uploaded = self.workflow.upload_document(DocumentUpload("fnz-steuerbescheinigung.pdf", make_text_pdf(CERTIFICATE)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item, = preview.items
        self.assertEqual((item.review_status, item.movements, item.account_ids), ("information", (), (self.depot.account_id,)))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "f3"))
        record, = self.workflow.list_annual_tax_statements(2023, self.subject.tax_subject_id)
        values = {value.key: (value.amount.text, value.form_line) for value in record.values}
        self.assertEqual(values["exemption_used"], ("801", 16))
        self.assertEqual(values["capital_gains_tax"], ("108.39", 37))
        self.assertNotIn("church_tax", values, "nicht gedruckt → unbekannt")
        entry, = self.workflow.get_tax_analysis(2023, self.subject.tax_subject_id).bank_sums
        self.assertTrue({row.key: row for row in entry.rows}["capital_gains_tax"].differs, "keine Steuer in Portman → Abweichung")


if __name__ == "__main__":
    unittest.main()
