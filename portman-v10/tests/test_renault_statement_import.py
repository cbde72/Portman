"""Parserauftrag 4.66 / Parser 0.36.0: Renault-Bank-direkt-Auszug bucht über die IBAN als Geldbuchung; Doppelauszug und Zinsmitteilung doppeln nicht."""
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, OpeningBalanceInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

STATEMENT = """erstellt am Blatt von
Bu-Tag
K12345678
3/2026
30.06.2026 08:15 1 1
Tagesgeld
Kontoauszug
EUR-Konto
Renault Bank direkt - Postfach 100 - 12345 Musterstadt
IBAN: DE00 1111 2222 3333 4444 55 BIC: RCIDDE2NPAY
alter Kontostand vom 31.05.2026 1.000,00 H
Wert Vorgang
12.06. 12.06. Überweisungsgutschr. 250,00 H
Erika Musterfrau
Sparen
30.06. 30.06. Abschluss 40,00 H
1,50000% Habenzins 2026 40,00H
> Kapitalertragsteuer 10,00 S
> aus 40,00 Habenzins
> Solidaritätszuschlag 0,55 S
30.06. 30.06. Solid.-Zuschlag aus 0,55 S
EUR 10,00-KapSt per 30.06.2026 KT 123456789
30.06. 30.06. Kapitalertragsteuer aus 10,00 S
EUR 40,00 Habenzins per 30.06.2026 KT 123456789
neuer Kontostand vom 30.06.2026 1.279,45 H
"""

INTEREST_NOTICE = """Festgeld
IBAN: DE00 1111 2222 3333 4444 55 BIC: RCIDDE2NPAY
Renault Bank direkt - Postfach 100 - 12345 Musterstadt
Zinsmitteilung Festgeld 987654321 - keine Steuerbescheinigung -
Kontosaldo: 1.000,00 EUR Zinssatz: 3,000% p.a.
Laufzeit von 30.06.2025 bis 30.06.2026
Zinsen von 30.06.2025 bis 30.06.2026: EUR 30,00
Einbehaltene KapSt: EUR 7,50 SolZ: EUR 0,41
Kontosaldo neu: EUR 1.022,09
"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class RenaultStatementImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        # Kontext der Kennung = Bankname der Kontenmaske (kleingeschrieben); der Parser meldet „Renault Bank direkt“.
        self.savings = self.store.save_account(AccountInput(
            "Renault Tagesgeld", "cash", "savings", "Renault Bank direkt", "EUR",
            identifiers=(AccountIdentifier("iban", "renault bank direkt", "DE00111122223333444455"),)), None)
        self.store.record_opening(OpeningBalanceInput("renault-opening", self.savings.account_id, date(2026, 5, 31), "EUR",
                                                      ExactValue("1000")))
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self, name, text=STATEMENT):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        return job, self.workflow.get_import_preview(job.import_id), self.workflow.get_import_review_state(job.import_id)

    def _balance(self):
        line = next(line for line in self.workflow.get_overview(date(2026, 6, 30), (self.savings.account_id,)).lines
                    if line.instrument_id is None)
        return Decimal(line.value.text)

    def test_statement_books_by_iban_once_and_identical_copy_only_links(self, _link):
        job, preview, review = self._import("renault-2026-06.pdf")
        rows = [item for item in preview.items if item.handler_id == "kontoauszug"]
        # Entscheidung (c) 2. Dezember 2026: alle Zeilen als Geldbuchung, Vorgang im Verwendungszweck.
        self.assertEqual({item.kind for item in rows}, {"CASH_BOOKING"})
        self.assertTrue(all(item.movements[0].account_id == self.savings.account_id for item in rows))
        self.assertEqual(sorted(item.movements[0].amount.text for item in rows), ["-0.55", "-10", "250", "40"])
        purposes = sorted(item.purpose or "" for item in rows)
        self.assertTrue(any("Überweisungsgutschr." in value for value in purposes), purposes)
        self.assertTrue(any("Kapitalertragsteuer aus" in value for value in purposes), purposes)
        self.assertEqual({state.automatic_action for state in review.items}, {"create"})
        self.assertTrue(review.commit_ready)
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "renault-1"))
        self.assertEqual(len(report.created_event_ids), 4)
        # 1.000 + 250 + 40 − 0,55 − 10 = neuer Kontostand laut Auszug.
        self.assertEqual(self._balance(), Decimal("1279.45"))

        # Korpusbefund: inhaltsgleicher Auszug mit anderen Dateibytes – darf nur verknüpfen, nicht doppelt buchen.
        job, preview, review = self._import("renault-2026-06-zweiter-download.pdf", STATEMENT + "\n ")
        self.assertEqual({state.automatic_action for state in review.items}, {"link"})
        again = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "renault-2"))
        self.assertEqual(again.created_event_ids, ())
        self.assertEqual(self._balance(), Decimal("1279.45"))

    def test_tax_lines_carry_tax_component_for_tax_overview(self, _link):
        """P11 (14.12.2026): KapESt/Soli-Zeilen bleiben Geldbuchungen, tragen aber ihre Steuerart als erläuternde Komponente;
        die Steuerübersicht kennt sie, der Kontostand zählt sie nur einmal."""
        job, preview, _review = self._import("renault-2026-06.pdf")
        taxes = sorted((component.kind, component.amount.text, item.movements[0].amount.text)
                       for item in preview.items for component in item.components if component.category == "tax")
        self.assertEqual(taxes, [("CAPITAL_GAINS_TAX", "10", "40"), ("SOLIDARITY_SURCHARGE", "0.55", "40")])
        interest = next(item for item in preview.items if item.movements and item.movements[0].amount.text == "40")
        self.assertEqual({component.kind for component in interest.components if component.category == "tax"},
                         {"CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE"})
        self.assertFalse(any(component.category == "tax" for item in preview.items
                             if item.movements and item.movements[0].amount.text in {"-10", "-0.55"}
                             for component in item.components), "Steuern bleiben nur einmal erfasst")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "renault-1"))
        self.assertEqual(self._balance(), Decimal("1279.45"), "Steuerkomponente ändert den Kontostand nicht")
        self.assertEqual(self.workflow.list_income_tax_candidates(2026, (self.savings.account_id,)), ())
        totals = {(total.component_type, total.subtype): total.amount.text
                  for total in self.workflow.get_tax_year_overview(2026).totals if total.amount is not None}
        self.assertEqual((totals.get(("tax", "CAPITAL_GAINS_TAX")), totals.get(("tax", "SOLIDARITY_SURCHARGE"))), ("10", "0.55"))

    def test_partial_exemption_basis_links_tax_to_gross_interest(self, _link):
        text = (STATEMENT.replace("> Kapitalertragsteuer 10,00 S", "> Kapitalertragsteuer 7,50 S")
                .replace("> aus 40,00 Habenzins", "> aus 30,00 Habenzins")
                .replace("> Solidaritätszuschlag 0,55 S", "> Solidaritätszuschlag 0,41 S")
                .replace("Solid.-Zuschlag aus 0,55 S", "Solid.-Zuschlag aus 0,41 S")
                .replace("EUR 10,00-KapSt", "EUR 7,50-KapSt")
                .replace("Kapitalertragsteuer aus 10,00 S", "Kapitalertragsteuer aus 7,50 S")
                .replace("EUR 40,00 Habenzins", "EUR 30,00 Habenzins")
                .replace("1.279,45 H", "1.282,09 H"))
        _job, preview, _review = self._import("renault-teilfreistellung.pdf", text)
        interest = next(item for item in preview.items if item.movements and item.movements[0].amount.text == "40")
        self.assertEqual({(component.kind, component.amount.text) for component in interest.components if component.category == "tax"},
                         {("CAPITAL_GAINS_TAX", "7.5"), ("SOLIDARITY_SURCHARGE", "0.41")})
        interest_bases = {component.amount.text for component in interest.components
                           if component.category == "tax_detail" and component.kind == "taxable_basis" and component.amount}
        soli_line = next(item for item in preview.items if item.original_text and "Solid.-Zuschlag aus" in item.original_text)
        soli_bases = {component.amount.text for component in soli_line.components
                      if component.category == "tax_detail" and component.kind == "taxable_basis" and component.amount}
        self.assertIn("30", interest_bases, "Zins bleibt mit der Bemessungsgrundlage der KapESt verknüpft")
        self.assertIn("7.5", soli_bases, "Soli-Bemessungsgrundlage bleibt an der Steuerzeile")

    def test_tax_refund_line_is_negative_tax(self, _link):
        refund = STATEMENT.replace("30.06. 30.06. Solid.-Zuschlag aus 0,55 S", "30.06. 30.06. Solid.-Zuschlag aus 0,55 H").replace(
            "1.279,45 H", "1.280,55 H").replace("> Solidaritätszuschlag 0,55 S\n", "")
        _job, preview, _review = self._import("renault-erstattung.pdf", refund)
        taxes = {component.kind: component.amount.text for item in preview.items for component in item.components
                 if component.category == "tax"}
        self.assertEqual(taxes.get("SOLIDARITY_SURCHARGE"), "-0.55", "Erstattung mindert die einbehaltene Steuer")

    def test_interest_notice_is_information_only(self, _link):
        job, preview, _review = self._import("renault-zinsmitteilung.pdf", INTEREST_NOTICE)
        self.assertEqual([item.kind for item in preview.items], ["information_document"])
        self.assertTrue(all(not item.movements for item in preview.items))


if __name__ == "__main__":
    unittest.main()
