"""Baader-Prüfbefund B6 (11. Dezember 2026): Erträgnisaufstellung – Jahressummen laut Bank speichern und abgleichen.

Synthetischer Beleg; keine echten Depot- oder Kontodaten."""
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart,
                                               TaxSubjectInput)
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

ANNUAL = """Baader Bank Aktiengesellschaft
Erträgnisaufstellung
Summennachweis der Kapitalerträge für den Zeitraum vom 01.01.2025 bis 31.12.2025
EUR
120,00
Positive laufende Erträge im Sinne des § 20 Abs. 1 EStG
EUR
15,00
Quellensteuer-Abzug
EUR
10,00
In Einzelerträgen entstandene anrechenbare Quellensteuer
EUR
4,00
Angerechnete Quellensteuer
EUR
10,00
-
Aktien-Veräußerungsverluste im Sinne des § 20 Abs. 2 Satz 1 Nr. 1 EStG
EUR
110,00
Höhe der Kapitalerträge nach Verlustverrechnung
(Zeile 7 Anlage KAP)
EUR
27,50
25,00% Kapitalertragsteuer
(Zeile 37 Anlage KAP)
EUR
1,51
5,50% Solidaritätszuschlag
(Zeile 38 Anlage KAP)
Einzelnachweis der Kapitalerträge für den Zeitraum vom 01.01.2025 bis 31.12.2025
Depotnummer:
1234567-001
"""

CERTIFICATE = """Baader Bank AG Weihenstephaner Straße 4 85716 Unterschleißheim
Stamm-Nr.: 1234567
Steuerbescheinigung
T Bescheinigung für alle Privatkonten und / oder -depots
T für das Kalenderjahr 2024
folgende Angaben bescheinigt:
512,34
Höhe der Kapitalerträge
EUR
Zeile 7 Anlage KAP
45,67
Kapitalertragsteuer
EUR
Zeile 37 Anlage KAP
2,51
Solidaritätszuschlag
EUR
Zeile 38 Anlage KAP
"""


class BaaderAnnualTaxTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "Baader Depot", "position", "depot", "Baader Bank",
            identifiers=(AccountIdentifier("depot_number", "baader bank", "1234567001"),)), None)
        self.subject = self.store.save_tax_subject(TaxSubjectInput("Baader", "Person A", (self.depot.account_id,), None))
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self, request_id="ea"):
        uploaded = self.workflow.upload_document(DocumentUpload("baader-ea.pdf", make_text_pdf(ANNUAL)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, request_id))
        return preview

    def test_statement_is_information_and_stored_with_depot(self):
        preview = self._import()
        item, = preview.items
        self.assertEqual((item.review_status, item.movements, item.account_ids), ("information", (), (self.depot.account_id,)))
        record, = self.workflow.list_annual_tax_statements(2025, self.subject.tax_subject_id)
        values = {value.key: (value.amount.text, value.form_line) for value in record.values}
        self.assertEqual(values["stock_losses"], ("-10", None))
        self.assertEqual(values["capital_gains_tax"], ("27.5", 37))
        self.assertEqual(record.depot_account_id, self.depot.account_id)
        self.assertEqual(self.workflow.list_annual_tax_statements(2024), ())
        self.assertEqual(self._count("events"), 0, "keine Buchung aus der Erträgnisaufstellung")

    def test_foreign_tax_pot_uses_statement_values_once_after_reimport_and_matches_bank(self):
        self._import("ea-first")
        self._import("ea-repeat")
        records = self.workflow.list_annual_tax_statements(2025, self.subject.tax_subject_id)
        self.assertEqual(len(records), 1, "Wiederimport derselben Jahressumme darf den Topf nicht verdoppeln")
        from portman_v10.application.loss_pot_reconciliation import review_foreign_tax_pots
        bank = type("BankState", (), {
            "bank": "baader", "as_of": records[0].period_end, "account_id": None,
            "depot_account_id": self.depot.account_id, "document_id": "bank-state",
            "pots": (type("Pot", (), {"pot": "FOREIGN_TAX", "after": type("Value", (), {"text": "5.50"})()})(),),
        })()
        (row,) = review_foreign_tax_pots(2025, (self.depot,), (self.subject,), records, (bank,))
        self.assertEqual((row.foreign_tax_paid, row.foreign_tax_creditable, row.foreign_tax_credited, row.current),
                         tuple(map(RationalAmount, (15, 10, 4, 6))))
        self.assertEqual((row.bank_balance.text, row.difference), ("5.50", RationalAmount.from_decimal("0.50")))

    def test_analysis_compares_bank_taxes_with_portman_sums_of_the_subject(self):
        self._import()
        entry, = self.workflow.get_tax_analysis(2025, self.subject.tax_subject_id).bank_sums
        rows = {row.key: row for row in entry.rows}
        # Keine Steuern in Portman belegt: Portman-Summe 0 ≠ Bank → Abweichung sichtbar; Erträge ohne Abgleich.
        self.assertEqual((rows["capital_gains_tax"].portman, rows["capital_gains_tax"].differs), (RationalAmount(0), True))
        self.assertIsNone(rows["positive_current_income"].portman)
        without_subject, = self.workflow.get_tax_analysis(2025).bank_sums
        # Jahressummen je Bank und Jahr (20.12.2026): auch ohne gewählten Steuerbezug je Bezug gerechnet, gleiche Werte.
        self.assertEqual([(row.key, row.portman, row.differs) for row in without_subject.rows],
                         [(row.key, row.portman, row.differs) for row in entry.rows])
        self.assertEqual(without_subject.tax_subject_id, self.subject.tax_subject_id)

    def test_adjustment_refunds_of_the_subject_reduce_the_portman_side_b6_followup(self):
        """B6-Folge (11.12.2026): Erstattungen aus Steuerausgleichsrechnungen desselben Steuerbezugs mindern die Portman-Seite;
        Nachbelastungen erhöhen sie, ein unbekannter Betrag macht den Abgleich unmöglich."""
        import json

        self._import()

        def adjustment(record, refund):
            with self.store.transaction() as connection:
                connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES(?,?,'committed',1)",
                                   (f"imp-{record}", "2025-01-01T00:00:00+00:00"))
                connection.execute(
                    "INSERT INTO loss_offset_statements(record_id,import_id,statement_id,bank,source,tax_year,as_of,account_id,"
                    "currency,pots_json,taxes_json,evidence_ids_json,created_at) VALUES(?,?,?,'baader','TAX_ADJUSTMENT',2025,"
                    "'2025-11-01',?,'EUR','[]',?,'[]','2025-11-01T00:00:00+00:00')",
                    (record, f"imp-{record}", record, self.depot.account_id,
                     json.dumps([{"kind": "CAPITAL_GAINS_TAX", "holder": 0, "share": None, "before": None, "after": None,
                                  "refund": refund}])))

        def row():
            entry, = self.workflow.get_tax_analysis(2025, self.subject.tax_subject_id).bank_sums
            return {value.key: value for value in entry.rows}["capital_gains_tax"]

        adjustment("refund", "-27.5")  # Nachbelastung: Portman-Seite 0 − (−27,50) = 27,50 wie laut Bank
        self.assertEqual((row().portman, row().differs), (RationalAmount.from_decimal("27.5"), False))
        adjustment("unknown", None)
        self.assertIsNone(row().portman, "unbekannte Erstattung → kein Abgleich")

    def test_tax_tab_shows_bank_sums(self):
        self._import()
        client = create_app(self.workflow, profile="test-web").test_client()
        page = unescape(client.get(f"/neu/analyse?tab=steuern&date=2025-12-31&subject={self.subject.tax_subject_id}")
                        .get_data(as_text=True))
        self.assertIn("Jahressummen laut Bank", page)
        self.assertIn("Zeile 37", page)
        self.assertIn("weicht ab", page)

    def test_reparse_adds_missing_bank_sums_once(self):
        """Deka D1 (11.12.2026): Jahressummen, die ein neuerer Parser in einem bereits übernommenen Beleg findet, trägt das
        nachträgliche Einlesen nach – einmal, ohne Buchung."""
        self._import()
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM annual_tax_statements")
        run = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertEqual(dict(run.counts).get("Jahressummen laut Bank nachgetragen"), 1)
        self.assertEqual(len(self.workflow.list_annual_tax_statements(2025)), 1)
        again = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertNotIn("Jahressummen laut Bank nachgetragen", dict(again.counts))
        self.assertEqual((self._count("annual_tax_statements"), self._count("events")), (1, 0))

    def test_tax_certificate_is_assigned_to_the_depot_of_its_customer_number(self):
        """Jahressteuerbescheinigung (11.12.2026): ohne Depotnummer, nur Stamm-Nr. → Depot, dessen Nummer mit ihr beginnt
        (genau eines); Information mit Jahressummen, keine Buchung."""
        uploaded = self.workflow.upload_document(DocumentUpload("baader-stb.pdf", make_text_pdf(CERTIFICATE)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item, = preview.items
        self.assertEqual((item.review_status, item.handler_id, item.account_ids), ("information", "steuerbescheinigung",
                                                                                   (self.depot.account_id,)))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "stb"))
        record, = self.workflow.list_annual_tax_statements(2024, self.subject.tax_subject_id)
        self.assertEqual({value.key: value.form_line for value in record.values},
                         {"income_after_loss_offset": 7, "capital_gains_tax": 37, "solidarity_surcharge": 38})
        self.assertEqual(self._count("events"), 0)

    def test_two_bank_sums_of_the_same_depot_stay_comparable(self):
        """Erträgnisaufstellung und Jahressteuerbescheinigung desselben Depots: beide werden abgeglichen (11.12.2026)."""
        for name, text in (("baader-ea.pdf", ANNUAL.replace("2025", "2024")), ("baader-stb.pdf", CERTIFICATE)):
            uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
            self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, name))
        entries = self.workflow.get_tax_analysis(2024, self.subject.tax_subject_id).bank_sums
        self.assertEqual(len(entries), 2)
        for entry in entries:
            self.assertIsNotNone({row.key: row for row in entry.rows}["capital_gains_tax"].portman)

    def test_tax_certificate_stays_unassigned_with_two_depots_of_the_customer(self):
        self.store.save_account(AccountInput("Baader Depot 2", "position", "depot", "Baader Bank",
                                             identifiers=(AccountIdentifier("depot_number", "baader bank", "1234567002"),)), None)
        uploaded = self.workflow.upload_document(DocumentUpload("baader-stb.pdf", make_text_pdf(CERTIFICATE)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        item, = self.workflow.get_import_preview(job.import_id).items
        self.assertEqual((item.review_status, item.account_ids), ("information", ()))

    def _count(self, table):
        connection = self.store.connect()
        try:
            return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
