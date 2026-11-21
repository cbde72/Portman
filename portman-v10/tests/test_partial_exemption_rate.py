"""V10-216: Teilfreistellungssatz aus dem Parser als Steuermerkmal übernehmen (Anteil, nie summiert).

Synthetische comdirect-Vorabpauschale; keine echten Depot- oder Kontodaten.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, InstrumentInput, TaxSubjectInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf


def advance(partial_line: str = "Teilfreistellung 30 %\n") -> str:
    return ("comdirect\nSteuerliche Behandlung: Vorabpauschale\nDepotnummer: 123456\n"
            "Wertpapier-Bezeichnung WPKNR/ISIN\nMuster Aktienfonds A1JX52\nLU0274208692\n"
            "Steuerlicher Zufluss 02.01.2026\nVorabpauschale EUR 140,18\n" + partial_line +
            "Steuerbemessungsgrundlage EUR 98,13\nVerbrauch des Freistellungsauftrags EUR 98,13\n"
            "IBAN DE00000000000000000001\n")


class PartialExemptionRateTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()

    def _details(self, text):
        path = self.root / "vap.pdf"
        path.write_bytes(make_text_pdf(text))
        _result, items, _warnings = PortmanParserAdapter(self.store).parse_path("doc-1", str(path), path.name)
        item, = items
        return {component.kind: component for component in item.components if component.category == "tax_detail"}

    def test_rate_is_a_currencyless_tax_detail(self):
        details = self._details(advance())
        rate = details["partial_exemption_rate"]
        self.assertEqual((rate.amount, rate.currency), (ExactValue("0.3"), None))
        self.assertTrue(rate.source_evidence_ids)
        self.assertEqual(details["advance_before_partial_exemption"].amount, ExactValue("140.18"))

    def test_missing_rate_stays_unknown(self):
        self.assertIsNone(self._details(advance(""))["partial_exemption_rate"].amount)

    def test_overview_keeps_rate_on_notice_but_never_sums_it(self):
        depot = self.store.save_account(AccountInput(
            "comdirect Depot", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        subject = self.store.save_tax_subject(TaxSubjectInput("comdirect", "Person A", (depot.account_id,), None))
        self.store.save_instrument(InstrumentInput("Muster Aktienfonds", "fund", isin="LU0274208692"), None)
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        for index in range(2):  # zwei Mitteilungen: eine Summe der Sätze (0.6) wäre sinnlos
            uploaded = workflow.upload_document(DocumentUpload(f"vap-{index}.pdf", make_text_pdf(advance() + f"Ref {index}\n")))
            job = workflow.wait(workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
            preview = workflow.get_import_preview(job.import_id)
            workflow.commit_import(CommitImport(job.import_id, preview.revision, f"vap-{index}"))
        overview = self.store.get_tax_year_overview(2026, subject.tax_subject_id)
        self.assertEqual(len(overview.advance_taxes), 2)
        for entry in overview.advance_taxes:
            values = {value.subtype: value for value in entry.components}
            self.assertEqual((values["partial_exemption_rate"].amount, values["partial_exemption_rate"].currency),
                             (ExactValue("0.3"), None))
        self.assertFalse([total for total in overview.totals if total.subtype == "partial_exemption_rate"])
        basis = next(total for total in overview.totals
                     if total.component_type == "advance_detail" and total.subtype == "advance_before_partial_exemption")
        self.assertEqual(basis.amount, ExactValue("280.36"))


if __name__ == "__main__":
    unittest.main()
