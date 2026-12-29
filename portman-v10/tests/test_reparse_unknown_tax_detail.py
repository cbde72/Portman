"""ING-Folge (11. Dezember 2026): Neueinlesen legt unbekannte Steuerdetails wie der Erstimport als unbekannt an.

Synthetischer Beleg; keine echten Depot- oder Kontodaten."""
from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ExemptionOrderInput,
                                               ImportStart, InstrumentInput, TaxSubjectInput)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.preview_codec import encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf
from test_ing_tax_details import DIVIDEND


class ReparseUnknownTaxDetailTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        depot = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING", identifiers=(AccountIdentifier("depot_number", "ing", "1234567890"),)), None)
        giro = self.store.save_account(AccountInput(
            "ING Giro", "cash", "checking", "ING", "EUR", identifiers=(AccountIdentifier("iban", "ing", "DE11111111111111111111"),)), None)
        self.subject = self.store.save_tax_subject(TaxSubjectInput("ING", "Person A", (depot.account_id, giro.account_id), None))
        self.store.save_instrument(InstrumentInput("Muster Welt Fonds", "fund", isin="LU0629459743"), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def test_reparse_adds_unknown_exemption_use_once_and_year_stays_incomplete(self):
        uploaded = self.workflow.upload_document(DocumentUpload("ing-ertrag.pdf", make_text_pdf(DIVIDEND)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item, = preview.items  # wie im Importtest: Kandidat freigeben (Bankreferenz fehlt im synthetischen Beleg)
        candidate = replace(item, review_status="complete_candidate", missing_fields=(), disposition="unclassified",
                            movements=tuple(replace(value, account_assignment="exact_identifier") for value in item.movements))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(candidate,))))
        preview = self.workflow.get_import_preview(job.import_id)
        preview = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(candidate.candidate_id, "accept", candidate_revision=candidate.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing"))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute(
                "SELECT amount_decimal FROM event_components WHERE component_subtype='exemption_order_used'").fetchall()[0][0], "5.71")
        finally:
            connection.close()
        self.store.save_exemption_order(ExemptionOrderInput(self.subject.tax_subject_id, 2026,
                                                            date(2026, 1, 1), None, ExactValue("1000"), None))
        with self.store.transaction() as connection:  # Stand eines älteren Parsers: Buchung ohne Verbrauchsangabe
            connection.execute("DELETE FROM event_components WHERE component_subtype='exemption_order_used'")
            connection.execute("DELETE FROM tax_consumption_sources")
            connection.execute("DELETE FROM tax_consumption_statements")
        items = tuple(replace(item, components=tuple(
            replace(component, amount=None) if component.kind == "exemption_order_used" else component
            for component in item.components)) for item in preview.items)

        selected = self.store.enrich_document_from_reparse(job.import_id, uploaded.document.document_id, items,
                                                           tax_detail_kinds=("creditable_foreign_tax",))
        self.assertNotIn("unbekannte Steuerdetails angelegt", selected)
        with self.store.transaction() as connection:
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM event_components WHERE component_subtype='exemption_order_used'").fetchone())

        counts = self.store.enrich_document_from_reparse(job.import_id, uploaded.document.document_id, items)
        self.assertEqual(counts.get("unbekannte Steuerdetails angelegt"), 1, counts)
        self.assertNotEqual(self.store.get_tax_summary(self.subject.tax_subject_id, 2026).completeness, "complete")
        again = self.store.enrich_document_from_reparse(job.import_id, uploaded.document.document_id, items)
        self.assertNotIn("unbekannte Steuerdetails angelegt", again)

        counts = self.store.enrich_document_from_reparse(job.import_id, uploaded.document.document_id, preview.items)
        self.assertEqual(counts.get("Steuerdetails ergänzt"), 1, "der später belegte Wert ersetzt die unbekannte Angabe")


if __name__ == "__main__":
    unittest.main()
