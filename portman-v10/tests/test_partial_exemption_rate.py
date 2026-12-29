"""V10-216: Teilfreistellungssatz aus dem Parser als Steuermerkmal übernehmen (Anteil, nie summiert).
V10-217: Teilfreistellungsquote je Fonds aus Belegen vorschlagen und bestätigen.

Synthetische comdirect-Vorabpauschale; keine echten Depot- oder Kontodaten.
"""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, DocumentUpload, ErrorCode, FundCharacteristic,
    FundCharacteristicEvidence, FundCharacteristicInput, ImportStart, InstrumentInput, TaxSubjectInput,
)
from portman_v10.application.fund_characteristics import derive_partial_exemption_rate, suggest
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
            uploaded = workflow.upload_document(DocumentUpload(f"vap-{index}.pdf", make_text_pdf(advance().replace("140,18", f"14{index},18"))))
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
        self.assertEqual(basis.amount, ExactValue("281.36"))


def import_advance(store, root, texts):
    """Importiert synthetische comdirect-Vorabpauschalen in ein Depot mit passendem Fonds; liefert das Instrument."""
    store.save_account(AccountInput("comdirect Depot", "position", "depot", "comdirect",
                                    identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
    fund = store.save_instrument(InstrumentInput("Muster Aktienfonds", "fund", isin="LU0274208692"), None)
    workflow = ImportWorkflow(store, root)
    try:
        for index, text in enumerate(texts):
            uploaded = workflow.upload_document(DocumentUpload(f"vap-{index}.pdf", make_text_pdf(text + f"Ref {index}\n")))
            job = workflow.wait(workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
            preview = workflow.get_import_preview(job.import_id)
            workflow.commit_import(CommitImport(job.import_id, preview.revision, f"vap-{index}"))
    finally:
        workflow.close()
    return fund


class FundCharacteristicSuggestionRuleTest(unittest.TestCase):
    """V10-217: reine Vorschlagsregel (ohne Persistenz)."""

    def _evidence(self, rate, day=date(2026, 1, 2), document="doc-a", source="stated"):
        return FundCharacteristicEvidence(document, day, ExactValue(rate), source)

    def test_derivation_only_for_legal_rate_within_a_cent(self):
        self.assertEqual(derive_partial_exemption_rate("140.18", "98.13"), "0.3")
        self.assertEqual(derive_partial_exemption_rate("100", "85"), "0.15")
        self.assertEqual(derive_partial_exemption_rate("100", "100"), "0")
        self.assertIsNone(derive_partial_exemption_rate("100", "75"), "25 % ist kein gesetzlicher Satz")
        self.assertIsNone(derive_partial_exemption_rate("0", "0"))
        self.assertIsNone(derive_partial_exemption_rate(None, "98.13"))

    def test_statuses(self):
        none = suggest("f", (), None, 7)
        self.assertEqual((none.status, none.rate, none.data_revision), ("none", None, 7))
        single = suggest("f", (self._evidence("0.3", date(2026, 1, 2), "late"), self._evidence("0.30", date(2025, 1, 2), "early")), None, 1)
        self.assertEqual((single.status, single.fund_type, single.rate, single.valid_from, single.source_document_id),
                         ("suggested", "equity", ExactValue("0.3"), date(2025, 1, 1), "early"))
        self.assertEqual(suggest("f", (self._evidence("0.3"), self._evidence("0.15")), None, 1).status, "conflict")
        self.assertEqual(suggest("f", (self._evidence("0.25"),), None, 1).status, "conflict", "kein gesetzlicher Satz")
        confirmed = FundCharacteristic("f", "equity", ExactValue("0.3"), date(2025, 1, 1), None, "early", 1)
        self.assertEqual(suggest("f", (self._evidence("0.3"),), confirmed, 1).status, "confirmed")
        self.assertEqual(suggest("f", (), confirmed, 1).status, "confirmed")
        self.assertEqual(suggest("f", (self._evidence("0.15"),), confirmed, 1).status, "contradicted")


class FundCharacteristicSuggestionStoreTest(unittest.TestCase):
    """V10-217: Vorschlag aus gespeicherten Vorabpauschalen; Bestätigung über save_fund_characteristic."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()

    def test_stated_and_derived_rate_give_one_suggestion_that_counts_after_confirmation(self):
        fund = import_advance(self.store, self.root, (advance(), advance("")))
        as_of = date(2026, 12, 31)
        value = self.store.suggest_fund_characteristic(fund.instrument_id, as_of)
        self.assertEqual((value.status, value.fund_type, value.rate, value.valid_from),
                         ("suggested", "equity", ExactValue("0.3"), date(2026, 1, 1)))
        self.assertEqual(sorted(item.source for item in value.evidence), ["derived", "stated"])
        self.assertIsNone(self.store.get_fund_characteristic(fund.instrument_id, as_of), "Vorschlag gilt erst nach Bestätigung")
        self.store.save_fund_characteristic(FundCharacteristicInput(
            fund.instrument_id, value.fund_type, value.rate, value.valid_from, None, value.source_document_id, None))
        confirmed = self.store.suggest_fund_characteristic(fund.instrument_id, as_of)
        self.assertEqual((confirmed.status, confirmed.confirmed.partial_exemption_rate), ("confirmed", ExactValue("0.3")))
        self.assertGreater(confirmed.data_revision, value.data_revision)

    def test_contradicting_documents_are_a_review_case(self):
        fund = import_advance(self.store, self.root, (advance(), advance("Teilfreistellung 15 %\n")))
        value = self.store.suggest_fund_characteristic(fund.instrument_id, date(2026, 12, 31))
        self.assertEqual((value.status, value.rate), ("conflict", None))
        self.assertEqual(len(value.evidence), 2)

    def test_unknown_instrument_and_evidence_after_as_of(self):
        fund = import_advance(self.store, self.root, (advance(),))
        self.assertEqual(self.store.suggest_fund_characteristic(fund.instrument_id, date(2025, 12, 31)).status, "none")
        with self.assertRaises(ApplicationError) as missing:
            self.store.suggest_fund_characteristic("missing", date(2026, 12, 31))
        self.assertEqual(missing.exception.code, ErrorCode.NOT_FOUND)


if __name__ == "__main__":
    unittest.main()
