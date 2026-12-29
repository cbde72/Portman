"""BoS/pbb-Anbindung (Parser 0.67.0): synthetische Belege, keine echten Kunden-, Konto- oder Betragsdaten.

* pbb-Steuerbescheinigung: Jahressummen laut Bank, über die Kundennummer (Kontext pbb direkt) dem Steuerbezug zugeordnet.
* Bank-of-Scotland-Kontoauszug: Buchungszeilen als Geldbuchung des über die IBAN zugeordneten Kontos; der Fußtext zur
  Einlagensicherung macht den Auszug nicht mehr zur Information.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart,
                                               TaxSubjectInput)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

PBB = """pbb direkt
Garching, 20.02.2025
STEUERBESCHEINIGUNG 2024 Seite 1 von 1
Kunde: 1234567890
(x) Bescheinigung für alle Privatkonten und / oder -depots
werden für das Kalenderjahr 2024 folgende Angaben bescheinigt:
Höhe der Kapitalerträge 120,00 EUR
-Zeile 7 Anlage KAP-
Höhe des in Anspruch genommenen Sparer-Pauschbetrages 100,00 EUR
-Zeile 16 oder 17 Anlage KAP-
Kapitalertragsteuer 5,00 EUR
-Zeile 37 Anlage KAP-
Solidaritätszuschlag 0,27 EUR
-Zeile 38 Anlage KAP-
"""

BOS_FIXTURE = Path(__file__).resolve().parents[2] / "portman-parsers" / "tests" / "fixtures" / "bank_of_scotland" / "tagesgeld_statement.txt"


class _Base(unittest.TestCase):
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
        return job, self.workflow.get_import_preview(job.import_id)


class PbbAnnualTaxTest(_Base):
    def test_certificate_belongs_to_tax_subject_via_customer_number(self):
        account = self.workflow.save_account(AccountInput(
            "pbb Tagesgeld", "cash", "savings", "pbb direkt", "EUR",
            identifiers=(AccountIdentifier("customer_number", "pbb direkt", "1234567890"),))).account_id
        subject = self.workflow.save_tax_subject(TaxSubjectInput("pbb", "Person A", (account,), None)).tax_subject_id
        job, preview = self._import("steuerbescheinigung.pdf", PBB)
        annual = [item for item in preview.items if item.kind == "ANNUAL_TAX_STATEMENT"]
        self.assertEqual(len(annual), 1)
        self.assertEqual((annual[0].review_status, annual[0].movements), ("information", ()))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "pbb"))
        record, = self.workflow.list_annual_tax_statements(2024, subject)
        self.assertEqual((record.bank, record.customer_reference, record.covers_subject), ("pbb-direkt", "1234567890", True))
        self.assertEqual({value.key: value.amount.text for value in record.values},
                         {"income_after_loss_offset": "120", "exemption_used": "100", "capital_gains_tax": "5",
                          "solidarity_surcharge": "0.27"})


class BankOfScotlandStatementTest(_Base):
    def test_statement_lines_are_cash_bookings_of_the_iban_account(self):
        text = BOS_FIXTURE.read_text(encoding="utf-8") + (
            "\nEINLAGENSICHERUNG:\nWeitere Informationen zur Einlagensicherung finden Sie auf der Website des EdB.\n")
        import re  # noqa: E401
        iban = re.search(r"IBAN:?\s*(DE\d{2}(?:\s?\d{4}){4}\s?\d{2})", text).group(1).replace(" ", "")
        account = self.workflow.save_account(AccountInput(
            "BoS Tagesgeld", "cash", "savings", "Bank of Scotland", "EUR",
            identifiers=(AccountIdentifier("iban", "Bank of Scotland", iban),))).account_id
        job, preview = self._import("kontoauszug.pdf", text)
        self.assertTrue(preview.items)
        self.assertTrue(all(item.kind == "CASH_BOOKING" for item in preview.items), [item.kind for item in preview.items])
        self.assertEqual({movement.account_id for item in preview.items for movement in item.movements}, {account})
        interest = next(item for item in preview.items if any(movement.amount.text == "10" for movement in item.movements))
        self.assertEqual({(component.kind, component.amount.text) for component in interest.components if component.category == "tax"},
                         {("CAPITAL_GAINS_TAX", "2.5"), ("SOLIDARITY_SURCHARGE", "0.14")})
        tax_lines = [item for item in preview.items if any(movement.amount.text in {"-2.5", "-0.14"} for movement in item.movements)]
        self.assertEqual(len(tax_lines), 2)
        self.assertFalse(any(component.category == "tax" for item in tax_lines for component in item.components))


class BosTaxRoundingTests(unittest.TestCase):
    def test_capital_gains_tax_on_half_cent_is_rounded_up_like_the_bank(self):
        """Fehlerbericht 19.12.2026: 25 % auf einen Zins mit halbem Cent (Platzhalter 10,02 → 2,505) druckt die Bank
        aufgerundet; bisher wurde mit ROUND_HALF_EVEN verglichen und die Steuer blieb ohne Zuordnung."""
        from decimal import Decimal
        from portman_v10.infrastructure.parser_adapter import _tax_in_cents
        exact = Decimal("10.02") * Decimal("0.25")
        self.assertTrue(_tax_in_cents(exact, Decimal("2.51")))
        self.assertTrue(_tax_in_cents(exact, Decimal("2.50")))
        self.assertFalse(_tax_in_cents(exact, Decimal("2.52")))
        self.assertTrue(_tax_in_cents(Decimal("2.51") * Decimal("0.055"), Decimal("0.14")))
        self.assertTrue(_tax_in_cents(Decimal("10") * Decimal("0.25"), Decimal("2.5")))

if __name__ == "__main__":
    unittest.main()
