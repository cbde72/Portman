"""Deka D5: Depot-Tagesauszug „Ertragsausschüttung / Kauf aus Ertrag“ (synthetische Belege, keine echten Depotdaten).

Der Tagesauszug ist die Einzelabrechnung desselben Vorgangs wie die Zeile im Quartals-/Jahresbericht (V10-140): Ertrag
mit Stückzugang ohne Geldposition, Einstand = Wiederanlagebetrag. Zusätzlich belegt er die Bruttoausschüttung und die
verrechneten Steuern (nur als Gesamtsteuer gedruckt). Vorhandene Buchung → Zweitbeleg, sonst Neuanlage.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, InstrumentInput, TaxSubjectInput,
)
from portman_v10.application.tax_analysis import bank_sums
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ISIN = "DE000A0AAAA8"  # gültige Prüfziffer, fiktiv


def report(as_of: str) -> str:
    return (f"Deka\nQuartalsbericht per {as_of}\nDepot: 12345678\nDepotübersicht\n"
            f"{ISIN} 01 Musterfonds 100,00 +0,00\nGesamt in EUR 100,00 +0,00\n"
            f"Umsatzübersicht\nISIN: {ISIN} Unterdepot: 01\n"
            f"Bestand am {as_of} 100,00 10,000 10,000\n"
            f"Bewertung mit dem Rücknahmepreis vom {as_of}\n"
            "Ausschüttung / Kauf aus Ertrag 8,00 10,000 +0,800 20.03.2026 21.03.2026\n")


def daily(tax: str | None = "2,00") -> str:
    tax_line = f"- Verrechnete Steuern EUR {tax}\n" if tax else ""
    gross = "10,00" if tax else "8,00"
    return ("Wertpapierabrechnung\nDepot-Tagesauszug\nDepot: 12345678\nDekaBank\nDeutsche Girozentrale\n"
            "ERTRAGSAUSSCHÜTTUNG / KAUF AUS ERTRAG\nErtragstermin: 20.03.2026\nAnteilbestand am Ertragstermin: 9,200\n"
            f"Ausschüttung (pro Anteil EUR 1,0870): EUR {gross}\nBezeichnung: Musterfonds\nISIN: {ISIN}\n"
            "Verwahrart: GiroSammel\nUnterdepot: 01 Auftragsnummer: 1234 5601\nAbrechnungstag: 20.03.2026\n"
            f"Ausschüttung EUR {gross}\n{tax_line}=Wiederanlagebetrag EUR 8,00\nEUR 8,00\nKurs/Kaufpreis\nEUR 10,0000\n"
            "Bestand alt: 9,200\nAnteilumsatz: 0,800\nBestand neu: 10,000\n")


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class DekaDailyIncomeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "Deka Depot", "position", "depot", "Deka Investments",
            identifiers=(AccountIdentifier("depot_number", "deka investments", "12345678"),)), None)
        self.fund = self.store.save_instrument(InstrumentInput("Musterfonds", "fund", isin=ISIN), None)
        self.subject = self.store.save_tax_subject(TaxSubjectInput("Deka", "Person A", (self.depot.account_id,), None))
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _commit(self, name, text):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        states = {value.candidate_id: value for value in self.workflow.get_import_review_state(job.import_id).items}
        actions = [(item.kind, states[item.candidate_id].automatic_action) for item in preview.items
                   if item.kind in {"DIVIDEND", "REINVESTMENT"}]
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
        return actions

    def _query(self, sql, *args):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            return connection.execute(sql, args).fetchall()
        finally:
            connection.close()

    def _components(self):
        return sorted(self._query("SELECT component_type,component_subtype,amount_decimal FROM event_components "
                                  "WHERE amount_decimal IS NOT NULL"))

    def test_daily_statement_alone_books_income_with_quantity_lot_and_withheld_tax(self, _link):
        self.assertEqual(self._commit("tag.pdf", daily()), [("DIVIDEND", "accept")])
        self.assertEqual(self._query("SELECT kind,booking_date FROM events WHERE kind<>'opening_balance'"), [("DIVIDEND", "2026-03-20")])
        self.assertEqual(self._query("SELECT a.kind,p.quantity_decimal,p.amount_decimal FROM positions p JOIN accounts a USING(account_id) "
                                     "JOIN events e USING(event_id) WHERE e.kind='DIVIDEND'"), [("position", "0.8", None)])
        self.assertEqual(self._query("SELECT original_cost_decimal,fee_decimal FROM acquisition_lots"), [("8", None)])
        self.assertEqual(self._components(), [("other", "actually_withheld_tax", "2"), ("other", "gross_income", "10"),
                                              ("tax", "TOTAL_WITHHOLDING", "2"), ("trade_value", "settlement_amount", "8")])

    def test_daily_statement_complements_booked_report_reinvestment_with_tax(self, _link):
        self._commit("bericht.pdf", report("31.03.2026"))
        event_id, = self._query("SELECT event_id FROM events WHERE kind='DIVIDEND'")[0]
        self.assertEqual(self._commit("tag.pdf", daily()), [("DIVIDEND", "link")])
        self.assertEqual(self._query("SELECT event_id FROM events WHERE kind='DIVIDEND'"), [(event_id,)])
        self.assertEqual(self._query("SELECT COUNT(DISTINCT document_id) FROM event_documents WHERE event_id=?", event_id), [(2,)])
        self.assertEqual(len(self._query("SELECT 1 FROM acquisition_lots")), 1)
        self.assertEqual(self._query("SELECT quantity_decimal FROM positions WHERE event_id=? AND quantity_decimal IS NOT NULL", event_id),
                         [("0.8",)])
        # Gleicher Wiederanlagebetrag wird verknüpft, nicht verdoppelt; Brutto und Steuer kommen aus dem Tagesauszug dazu.
        self.assertEqual(self._components(), [("other", "actually_withheld_tax", "2"), ("other", "gross_income", "10"),
                                              ("tax", "TOTAL_WITHHOLDING", "2"), ("trade_value", "settlement_amount", "8")])

    def test_report_after_daily_statement_links_as_second_document(self, _link):
        self._commit("tag.pdf", daily(tax=None))
        self.assertEqual(self._commit("bericht.pdf", report("31.03.2026")), [("DIVIDEND", "link")])
        self.assertEqual(len(self._query("SELECT 1 FROM events WHERE kind='DIVIDEND'")), 1)
        self.assertEqual(len(self._query("SELECT 1 FROM acquisition_lots")), 1)

    def test_unsplit_tax_makes_bank_comparison_per_tax_kind_not_comparable(self, _link):
        """Gesamtsteuer ohne Aufteilung: KapESt/Soli laut Portman sind unbekannt, nicht 0 – keine Scheinabweichung."""
        self._commit("tag.pdf", daily())
        overview = self.store.get_tax_year_overview(2026, self.subject.tax_subject_id)

        class Value:
            def __init__(self, key, amount):
                self.key, self.amount, self.label, self.form_line = key, amount, key, None

        class Record:
            depot_account_id, currency = self.depot.account_id, "EUR"

        from portman_v10.domain.values import ExactValue
        Record.values = (Value("capital_gains_tax", ExactValue("1.90")), Value("solidarity_surcharge", ExactValue("0.10")),
                         Value("church_tax", ExactValue("0")))
        rows = {row.key: row for row in bank_sums(overview, (Record,))[0].rows}
        self.assertIsNone(rows["capital_gains_tax"].portman)
        self.assertIsNone(rows["solidarity_surcharge"].portman)
        total = rows["withheld_total"]  # Summe der drei Steuerarten laut Bank gegen Gesamtsteuer laut Portman
        self.assertIsNotNone(total.portman)
        self.assertEqual(total.portman, total.bank)
        self.assertFalse(total.differs)

    def test_reparse_completes_church_tax_of_stored_certificate_without_overwriting(self, _link):
        """Deka D7: die Kirchensteuer (Dreizeilenlage) fehlte bisher; das Neueinlesen ergänzt nur fehlende Zeilen einer
        gespeicherten Jahressumme und lässt vorhandene Werte unverändert."""
        letter = "DekaBank\nDeutsche Girozentrale\nDepotservice\nDekaBank Depot Nr. 12345678\nIhr Jahresdepotauszug 2025\n"
        certificate = ("DekaBank\nSteuerbescheinigung\nwerden für das Kalenderjahr 2025 folgende Angaben bescheinigt:\n"
                       "Höhe der Kapitalerträge 100,00 KAP: Zeile 7\nKapitalertragsteuer 1,90 KAP: Zeile 37\n"
                       "Solidaritätszuschlag 0,10 KAP: Zeile 38\nKirchensteuer zur Kapitalertragsteuer\n0,00\nKAP: Zeile 39\n"
                       "Vermerke des bescheinigenden Institutes:\n")
        uploaded = self.workflow.upload_document(DocumentUpload("stb.pdf", make_text_pdf(letter + certificate)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "stb"))
        stored = {value.key: value.amount.text for value in self.store.list_annual_tax_statements(2025)[0].values}
        self.assertEqual(stored["church_tax"], "0")
        # Stand des alten Parsers: ohne Kirchensteuer; ein abweichender vorhandener Wert darf nicht überschrieben werden.
        with self.store.transaction() as connection:
            values = [dict(value, amount="9.99") if value["key"] == "capital_gains_tax" else value
                      for value in json.loads(connection.execute("SELECT values_json FROM annual_tax_statements").fetchone()[0])
                      if value["key"] != "church_tax"]
            connection.execute("UPDATE annual_tax_statements SET values_json=?", (json.dumps(values),))
        run = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertEqual(dict(run.counts).get("Jahressummen laut Bank ergänzt"), 1)
        stored = {value.key: value.amount.text for value in self.store.list_annual_tax_statements(2025)[0].values}
        self.assertEqual((stored["church_tax"], stored["capital_gains_tax"]), ("0", "9.99"))
        self.assertEqual(len(self._query("SELECT 1 FROM annual_tax_statements")), 1)
        again = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertNotIn("Jahressummen laut Bank ergänzt", dict(again.counts))


if __name__ == "__main__":
    unittest.main()
