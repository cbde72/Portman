"""Parserauftrag 4.55 (Nutzerentscheidung 25. November 2026 „Vollständig“): Verlustverrechnung bankneutral speichern,
auf der Steuerseite anzeigen und mit dem Import zurücknehmen. Synthetische Belege, keine echten Daten."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ExecuteRollback, ImportStart, RollbackSelection,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ING = """ING-DiBa AG
Verrechnungstopfnr. 1234567890
Verrechnungstopfnr. Zusatz 20001
Verrechnungstopfjahr 2025
Verlustverrechnung / nachträgliche Verlustverrechnung
Verlustverrechnung vom: 22.10.2025 / 1
Gegenkonto DE00 1234 5678 9012 3456 78
Valuta 22.10.2025
Vor Verlustverrechnung:
Nicht verrechnete Verluste Aktien 100,00
Nicht verrechnete Gewinne Aktien 400,00
Nicht verrechnete Verluste Allgemein 0,00
Nicht verrechnete Gewinne Allgemein 0,00
Nicht verrechnete ausländische Quellensteuer 0,00
nachbelastete negative ausl. Quellensteuer 0,00
Nicht verbrauchter Sparer-Pauschbetrag 0,00
1. Verrechnung von allgemeinen Erträgen
4. Ermittlung Steuererstattung/-belastung
Bisher einbehaltene Steuern
Anteil 50,000%
KapSt Person 1 50,00
SolZ Person 1 2,75
KiSt Person 1 0,00
Anteil 50,000%
KapSt Person 2 50,00
SolZ Person 2 2,75
KiSt Person 2 0,00
Errechnete Steuerschuld aus Verlustverrechnung
Anteil 50,000%
KapSt Person 1 37,50
SolZ Person 1 2,06
KiSt Person 1 0,00
Anteil 50,000%
KapSt Person 2 37,50
SolZ Person 2 2,06
KiSt Person 2 0,00
Erstattung/Belastung (-) von Steuern
Anteil 50,000%
KapSt Person 1 12,50
SolZ Person 1 0,69
KiSt Person 1 0,00
Anteil 50,000%
KapSt Person 2 12,50
SolZ Person 2 0,69
KiSt Person 2 0,00
Erstattung/Belastung(-) 26,38
Nach Verlustverrechnung:
Nicht verrechnete Verluste Aktien 0,00
Nicht verrechnete Gewinne Aktien 300,00
Nicht verrechnete Verluste Allgemein 0,00
Nicht verrechnete Gewinne Allgemein 0,00
Nicht verrechnete ausländische Quellensteuer 0,00
nachbelastete negative ausl. Quellensteuer 0,00
Nicht verbrauchter Sparer-Pauschbetrag 0,00
Verrechnungstopfnr. 1234567890
"""

BAADER = """Baader Bank AG
Stamm-Nr.: 1234567 Portfolio: 1
Vorgangs-Nr.: 87000001
Referenz-Nr.: 880000001
01.11.2025
Steuerausgleichsrechnung
Rückerstattung bereits gezahlter:
Kapitalertragsteuer Aktiengewinne
EUR
15,14
Solidaritätszuschlag Aktiengewinne
EUR
0,83
15,97
EUR
Erstattung
Den Betrag in Höhe von 15,97 EUR erstatten wir dem Konto 1234567005.
Verrechnungstöpfe
Aktienverlusttopf (AVT)
60,54
60,54
-
0,00
EUR
Bezahlte Kapitalertragsteuer
Kapitalertragsteuer Aktiengewinne
139,79
15,14
-
124,65
EUR
"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class LossOffsetTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.ing = self.store.save_account(AccountInput(
            "ING Giro", "cash", "checking", "ING", "EUR", identifiers=(AccountIdentifier("iban", "ing", "DE00123456789012345678"),)), None)
        self.baader = self.store.save_account(AccountInput(
            "Baader Verrechnungskonto", "cash", "settlement", "Baader Bank", "EUR",
            identifiers=(AccountIdentifier("account_number", "baader bank", "1234567005"),)), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _commit(self, name, text):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertTrue(any(item.kind == "LOSS_OFFSET" and item.review_status == "information" for item in preview.items),
                        [(item.kind, item.review_status, item.missing_fields) for item in preview.items])
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
        return job.import_id

    def test_ing_loss_offset_is_stored_shown_on_tax_page_and_rolled_back(self, _link):
        import_id = self._commit("ing-verlustverrechnung.pdf", ING)
        record, = self.workflow.list_loss_offsets(2025)
        self.assertEqual((record.bank, record.source, record.as_of, record.account_id, record.refund_total.text),
                         ("ing", "LOSS_OFFSET", date(2025, 10, 22), self.ing.account_id, "26.38"))
        pots = {pot.pot: (pot.before.text, pot.after.text) for pot in record.pots}
        self.assertEqual(pots["STOCK_LOSSES"], ("100", "0"))
        taxes = {(tax.kind, tax.holder): tax.refund.text for tax in record.taxes}
        self.assertEqual(taxes[("CAPITAL_GAINS_TAX", 1)], "12.5")
        # Kein Vorgang, keine Geldbuchung: die Erstattung bucht der Kontoauszug.
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        finally:
            connection.close()
        from portman_v10.web.server import create_app
        html = create_app(self.workflow, profile="test-web").test_client().get(
            "/neu/steuern?ansicht=toepfe&jahr=2025", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn("Verrechnungsläufe und Stände laut Bank", html)
        self.assertIn('id="an-tax-pots"', html)
        self.assertIn("Belegter Bankstand", html)
        self.assertIn("Verluste Aktien: 100,00 → 0,00", html)
        self.assertIn("26,38\xa0€", html)
        plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "verlust-zurueck"))
        self.assertEqual(self.workflow.list_loss_offsets(2025), ())

    def test_baader_tax_adjustment_uses_account_number_and_same_schema(self, _link):
        self._commit("baader-steuerausgleich.pdf", BAADER)
        record, = self.workflow.list_loss_offsets(2025)
        self.assertEqual((record.bank, record.source, record.account_id, record.refund_total.text),
                         ("baader", "TAX_ADJUSTMENT", self.baader.account_id, "15.97"))
        taxes = {tax.kind: (tax.before.text if tax.before else None, tax.refund.text) for tax in record.taxes}
        self.assertEqual(taxes, {"CAPITAL_GAINS_TAX": ("139.79", "15.14"), "SOLIDARITY_SURCHARGE": (None, "0.83")})


if __name__ == "__main__":
    unittest.main()
