"""Renault ab 2020 / Bank of Scotland (14. Dezember 2026): Jahressteuerbescheinigung als Information mit Jahressummen laut Bank.

Die Bescheinigung gilt für alle Konten eines Kunden und nennt nur die Kundennummer; sie wird gespeichert und angezeigt,
aber keinem Konto zugeordnet (kein Abgleich je Steuerbezug). Synthetische Belege; keine echten Kunden- oder Kontodaten."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import CommitImport, DocumentUpload, ImportStart
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

RENAULT = """Renault Bank direkt
Steuerbescheinigung
X Bescheinigung für alle Privatkonten und / oder -depots
werden für das Kalenderjahr 2024 folgende Angaben bescheinigt:
EUR / CT
1.234,56
Höhe der Kapitalerträge
(ohne Kapitalerträge aus Lebensversicherungen)
Zeile 7 Anlage KAP
100,00 Höhe des in Anspruch genommenen Sparer-Pauschbetrages
Zeile 16 oder 17 Anlage KAP
283,64 Kapitalertragsteuer
Zeile 37 Anlage KAP
15,60 Solidaritätszuschlag
Zeile 38 Anlage KAP
Erstellt am: 15.01.2025
Kundennummer: 1234567
"""

SCOTLAND = """Bank of Scotland
Kundenummer 0000123456
Erstellt am 01.01.2026
Steuerbescheinigung
werden für das Kalenderjahr 2025 folgende Angaben bescheinigt:
Höhe der Kapitalerträge
Zeile 7 Anlage KAP
200,00 Euro
Kapitalertragsteuer
Zeile 37 Anlage KAP
50,00 Euro
"""


class CustomerLevelCertificateTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self, name, text):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item, = preview.items
        self.assertEqual((item.kind, item.review_status, item.movements, item.account_ids),
                         ("ANNUAL_TAX_STATEMENT", "information", (), ()))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
        return job.import_id

    def test_renault_certificate_is_stored_without_booking_or_account(self):
        self._import("renault-steuerbescheinigung.pdf", RENAULT)
        record, = self.workflow.list_annual_tax_statements(2024)
        self.assertEqual((record.bank, record.depot_account_id), ("renault", None))
        values = {value.key: (value.amount.text, value.form_line) for value in record.values}
        self.assertEqual(values, {"income_after_loss_offset": ("1234.56", 7), "exemption_used": ("100", 16),
                                  "capital_gains_tax": ("283.64", 37), "solidarity_surcharge": ("15.6", 38)})
        self.assertNotIn("church_tax", values, "nicht gedruckt → unbekannt, nie 0")
        self.assertEqual(self.workflow.get_tax_analysis(2024, None).bank_sums[0].rows[0].portman, None,
                         "ohne Steuerbezug kein Abgleich")

    def test_bank_of_scotland_certificate_is_stored(self):
        self._import("bos-steuerbescheinigung.pdf", SCOTLAND)
        record, = self.workflow.list_annual_tax_statements(2025)
        self.assertEqual(record.bank, "bank_of_scotland")
        self.assertEqual({value.key for value in record.values}, {"income_after_loss_offset", "capital_gains_tax"})


if __name__ == "__main__":
    unittest.main()
