"""Renault ab 2020 / Bank of Scotland (14. Dezember 2026): Jahressteuerbescheinigung als Information mit Jahressummen laut Bank.

Die Bescheinigung gilt für alle Konten eines Kunden und nennt nur die Kundennummer; sie wird mit ihr gespeichert und keinem
Konto zugeordnet. P5: Über die Kennung „Kundennummer“ an den Konten gehört sie zum Steuerbezug; abgeglichen wird nur, wenn
alle Konten des Steuerbezugs die Kundennummer tragen. Synthetische Belege; keine echten Kunden- oder Kontodaten."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart,
                                               TaxSubjectInput)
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


class CustomerNumberTaxSubjectTest(CustomerLevelCertificateTest):
    """P5 (14.12.2026): Zuordnung zum Steuerbezug über die Kundennummer an den Konten."""

    def _account(self, name, customer_number=None):
        identifiers = (AccountIdentifier("customer_number", "renault bank direkt", customer_number),) if customer_number else ()
        return self.workflow.save_account(AccountInput(name, "cash", "savings", "Renault Bank direkt", "EUR",
                                                       identifiers=identifiers)).account_id

    def _subject(self, *account_ids):
        return self.workflow.save_tax_subject(TaxSubjectInput("renault", "Person A", account_ids, None)).tax_subject_id

    def test_all_accounts_carry_customer_number_enables_comparison(self):
        subject = self._subject(self._account("Tagesgeld", "1234567"), self._account("Festgeld", "1234567"))
        self._import("renault-steuerbescheinigung.pdf", RENAULT)
        record, = self.workflow.list_annual_tax_statements(2024, subject)
        self.assertEqual((record.customer_reference, record.covers_subject, record.depot_account_id), ("1234567", True, None))
        rows = {row.key: row for row in self.workflow.get_tax_analysis(2024, subject).bank_sums[0].rows}
        self.assertIsNone(rows["capital_gains_tax"].portman,
                          "ohne Steuerkomponente im Steuerbezug ist die Portman-Summe unbekannt, nicht 0 (keine Scheinabweichung)")
        self.assertFalse(any(row.differs for row in rows.values()))

    def test_partial_customer_number_shows_statement_without_comparison(self):
        subject = self._subject(self._account("Tagesgeld", "1234567"), self._account("Girokonto anderer Bank"))
        self._import("renault-steuerbescheinigung.pdf", RENAULT)
        record, = self.workflow.list_annual_tax_statements(2024, subject)
        self.assertFalse(record.covers_subject)
        self.assertTrue(all(row.portman is None for row in self.workflow.get_tax_analysis(2024, subject).bank_sums[0].rows),
                        "Portman-Summe enthält Konten, die die Bescheinigung nicht abdeckt")

    def test_other_or_missing_customer_number_is_not_assigned(self):
        other = self._subject(self._account("Tagesgeld", "7654321"))
        without = self._subject(self._account("Festgeld"))
        self._import("renault-steuerbescheinigung.pdf", RENAULT)
        self.assertEqual(self.workflow.list_annual_tax_statements(2024, other), ())
        self.assertEqual(self.workflow.list_annual_tax_statements(2024, without), ())
        self.assertEqual(len(self.workflow.list_annual_tax_statements(2024)), 1, "ohne Steuerbezug weiterhin sichtbar")

    def test_two_customer_numbers_in_one_subject_are_compared_per_customer(self):
        """Jahressummen je Bank und Jahr (20.12.2026): Umfasst der Steuerbezug Konten zweier Kundennummern, rechnet Portman
        je Bescheinigung nur über die Konten ihrer Kundennummer."""
        from dataclasses import replace

        from portman_v10.application.contracts import TaxComponentTotal
        from portman_v10.domain.values import ExactValue

        joint, single = self._account("Gemeinschaftskonto", "1234567"), self._account("Einzelkonto", "7654321")
        subject = self._subject(joint, single)
        self._import("renault-steuerbescheinigung.pdf", RENAULT)
        self._import("renault-einzel.pdf", RENAULT.replace("1234567", "7654321"))
        records = self.workflow.list_annual_tax_statements(2024, subject)
        self.assertEqual(sorted((record.customer_reference, record.subject_holder_ids) for record in records),
                         [("1234567", (joint,)), ("7654321", (single,))])
        original, calls = self.store.get_tax_year_overview, []

        def overview(tax_year, tax_subject_id=None, limit=500, only_account_ids=None):
            calls.append(only_account_ids)
            result = original(tax_year, tax_subject_id, limit, only_account_ids)
            if only_account_ids == (joint,):
                result = replace(result, totals=(TaxComponentTotal("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("283.64"), 1,
                                                                   "complete"),))
            return result

        self.store.get_tax_year_overview = overview
        entries = {entry.record.customer_reference: {row.key: row for row in entry.rows}
                   for entry in self.workflow.get_tax_analysis(2024, subject).bank_sums}
        self.assertIn((joint,), calls)
        self.assertEqual(entries["1234567"]["capital_gains_tax"].portman.display(2), "283.64")
        self.assertFalse(entries["1234567"]["capital_gains_tax"].differs)
        self.assertIsNone(entries["7654321"]["capital_gains_tax"].portman, "ohne Steuerkomponente unbekannt, nicht 0")
        # Gesamtansicht: dieselben Bescheinigungen je Kunde, je einmal, mit Portman-Spalte.
        overall = [entry.record.customer_reference for entry in self.workflow.get_tax_analysis(2024, None).bank_sums]
        self.assertEqual(sorted(overall), ["1234567", "7654321"])

    def test_subject_without_certificate_gets_portman_only_sums(self):
        """Jahressummen je Bank und Jahr (20.12.2026): ohne Bescheinigung im Jahr nur die Portman-Summe."""
        from dataclasses import replace

        from portman_v10.application.contracts import TaxComponentTotal
        from portman_v10.domain.values import ExactValue

        subject = self._subject(self._account("Tagesgeld", "1234567"))
        original = self.store.get_tax_year_overview

        def overview(tax_year, tax_subject_id=None, limit=500, only_account_ids=None):
            result = original(tax_year, tax_subject_id, limit, only_account_ids)
            return replace(result, totals=(TaxComponentTotal("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("12.5"), 1, "complete"),))

        self.store.get_tax_year_overview = overview
        for tax_subject_id in (subject, None):
            entry, = self.workflow.get_tax_analysis(2023, tax_subject_id).bank_sums
            rows = {row.key: row for row in entry.rows}
            self.assertTrue(entry.portman_only)
            self.assertEqual((entry.tax_subject_id, entry.record.document_id), (subject, None))
            self.assertIsNone(rows["capital_gains_tax"].bank)
            self.assertEqual(rows["capital_gains_tax"].portman.display(2), "12.50")

    def test_portman_only_sums_are_split_per_customer_number(self):
        """Jahressummen (20.12.2026): Ohne Bescheinigung eine Portman-Karte je Kundennummer wie bei den Bescheinigungen;
        eine Kundennummer ohne Ertrag, deren Konto im Jahr besteht, erscheint mit 0."""
        from dataclasses import replace

        from portman_v10.application.contracts import TaxComponentTotal
        from portman_v10.domain.values import ExactValue

        joint, single = self._account("Gemeinschaftskonto", "1234567"), self._account("Einzelkonto", "7654321")
        subject = self._subject(joint, single)
        original = self.store.get_tax_year_overview

        def overview(tax_year, tax_subject_id=None, limit=500, only_account_ids=None):
            result = original(tax_year, tax_subject_id, limit, only_account_ids)
            if only_account_ids in (None, (joint,)):
                result = replace(result, totals=(TaxComponentTotal("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("12.5"), 1,
                                                                   "complete"),))
            return result

        self.store.get_tax_year_overview = overview
        self.workflow._accounts_held_in_year = lambda account_ids, tax_year: True
        for tax_subject_id in (subject, None):
            entries = {entry.record.customer_reference: {row.key: row for row in entry.rows}
                       for entry in self.workflow.get_tax_analysis(2023, tax_subject_id).bank_sums}
            self.assertEqual(sorted(entries), ["1234567", "7654321"])
            self.assertEqual(entries["1234567"]["capital_gains_tax"].portman.display(2), "12.50")
            self.assertEqual(entries["7654321"]["capital_gains_tax"].portman.display(2), "0.00")
            self.assertIsNone(entries["1234567"]["exemption_used"].portman, "Pauschbetrag gilt je Steuerbezug")
        self.workflow._accounts_held_in_year = lambda account_ids, tax_year: False
        self.workflow.results = None
        entries = [entry.record.customer_reference for entry in self.workflow.get_tax_analysis(2023, None).bank_sums]
        self.assertEqual(entries, ["1234567"], "Kundennummer ohne Ertrag und ohne Konto im Jahr: keine Karte")

    def test_same_customer_number_at_another_bank_is_not_assigned(self):
        """Prüfbefund M1: Kundennummer gilt nur im Kontext derselben Bank."""
        account = self.workflow.save_account(AccountInput(
            "Tagesgeld", "cash", "savings", "Renault Bank direkt", "EUR",
            identifiers=(AccountIdentifier("customer_number", "renault bank direkt", "0000123456"),))).account_id
        subject = self._subject(account)
        self._import("bos-steuerbescheinigung.pdf", SCOTLAND)
        self.assertEqual(self.workflow.list_annual_tax_statements(2025, subject), ())

    def test_same_customer_number_in_two_subjects_is_not_compared(self):
        """Prüfbefund M2: Tragen Konten zweier Steuerbezüge die Kundennummer, deckt die Bescheinigung keinen ganz ab."""
        first = self._subject(self._account("Tagesgeld", "1234567"))
        second = self.workflow.save_tax_subject(TaxSubjectInput("renault", "Person B", (self._account("Festgeld", "1234567"),),
                                                                None)).tax_subject_id
        self._import("renault-steuerbescheinigung.pdf", RENAULT)
        for subject in (first, second):
            record, = self.workflow.list_annual_tax_statements(2024, subject)
            self.assertFalse(record.covers_subject)

    def test_reparse_counts_completed_statement_once(self):
        """Prüfbefund N2: Kundennummer und fehlende Zeile derselben Jahressumme zählen einmal."""
        self._import("renault-steuerbescheinigung.pdf", RENAULT)
        with self.store.transaction() as connection:
            row = connection.execute("SELECT record_id,values_json FROM annual_tax_statements").fetchone()
            values = [value for value in json.loads(row[1]) if value["key"] != "solidarity_surcharge"]
            connection.execute("UPDATE annual_tax_statements SET customer_reference=NULL,values_json=? WHERE record_id=?",
                               (json.dumps(values), row[0]))
        self.workflow.start_reparse()
        run = self.workflow.wait_reparse(60)
        self.assertEqual(dict(run.counts).get("Jahressummen laut Bank ergänzt"), 1)

    def test_reparse_fills_customer_number_of_older_import(self):
        subject = self._subject(self._account("Tagesgeld", "1234567"))
        self._import("renault-steuerbescheinigung.pdf", RENAULT)
        with self.store.transaction() as connection:
            connection.execute("UPDATE annual_tax_statements SET customer_reference=NULL")
        self.assertEqual(self.workflow.list_annual_tax_statements(2024, subject), ())
        self.workflow.start_reparse()
        self.workflow.wait_reparse(60)
        record, = self.workflow.list_annual_tax_statements(2024, subject)
        self.assertEqual(record.customer_reference, "1234567")
        values = {value.key: value.amount.text for value in record.values}
        self.assertEqual(values["capital_gains_tax"], "283.64", "vorhandene Werte unverändert")


if __name__ == "__main__":
    unittest.main()
