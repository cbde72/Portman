"""Parserauftrag 4.46: ING-Vorabpauschale als Steuerinformation mit Freistellungsverbrauch (Nutzerauftrag 20.11.2026).

Synthetischer Beleg; keine echten Depot- oder Kontodaten.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import DEFAULT, patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, InstrumentInput, TaxSubjectInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.background import LOCK_RETRY_DELAYS
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ADVANCE = """ING-DiBa
Vorabpauschale
ISIN (WKN) IE00BP3QZ825 (A12ATF)
Wertpapierbezeichnung Muster Welt Momentum
Nominale 12,34567 Stück
Vorabpauschale per Stück 0,12345678 EUR
Ex-Tag 02.01.2026
Zahltag 02.01.2026
Gesamtbetrag zu Ihren Gunsten EUR 0,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Direkt-Depot Nr.: 8000000001
Vorabpauschale gem. § 18 InvStG 1,52 EUR
abzgl. Teilfreistellungsbetrag 30,00 % 0,46 EUR
KapSt-pflichtiger Kapitalertrag 1,06 EUR
Mit Sparer-Pauschbetrag verrechnet -1,06 EUR
"""


class IngAdvanceTaxTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING", identifiers=(AccountIdentifier("depot_number", "ing", "8000000001"),)), None)
        self.subject = self.store.save_tax_subject(TaxSubjectInput("ING", "Person A", (self.depot.account_id,), None))
        self.fund = self.store.save_instrument(InstrumentInput("Muster Welt Momentum", "fund", isin="IE00BP3QZ825"), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self):
        uploaded = self.workflow.upload_document(DocumentUpload("ing-vap.pdf", make_text_pdf(ADVANCE)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "vap"))
        return preview

    def _advance(self):
        return self.store.get_tax_year_overview(2026, self.subject.tax_subject_id).advance_taxes

    def test_import_records_notice_and_exemption_consumption(self):
        preview = self._import()
        self.assertEqual([item.review_status for item in preview.items], ["information"])
        entry, = self._advance()
        values = {value.subtype: value.amount for value in entry.components}
        self.assertEqual(values["exemption_order_used"], ExactValue("1.06"))
        self.assertEqual(entry.depot_account_id, self.depot.account_id)
        summary = self.store.get_tax_summary(self.subject.tax_subject_id, 2026)
        self.assertEqual(summary.used, ExactValue("1.06"))

    def test_reparse_adds_missing_notice_for_older_import(self):
        self._import()
        with self.store.transaction() as connection:  # Stand vor Parser 0.25.0: keine Steuerinformation gespeichert
            connection.execute("DELETE FROM instrument_tax_notices")
        self.assertEqual(self._advance(), ())
        self.workflow.start_reparse()
        run = self.workflow.wait_reparse(60)
        self.assertEqual(dict(run.counts).get("Vorabpauschalen als Steuerinformation angelegt"), 1, run.counts)
        self.assertEqual(len(self._advance()), 1)
        self.workflow.start_reparse()
        self.assertNotIn("Vorabpauschalen als Steuerinformation angelegt", dict(self.workflow.wait_reparse(60).counts))

    def test_added_notice_renews_the_data_revision_once(self):
        """V10-493: Sonst zeigt die Steuerseite das vor der Nachauswertung gespeicherte Ergebnis weiter."""
        def revision():
            connection = self.store.connect()
            try:
                return connection.execute("SELECT data_revision FROM app_state").fetchone()[0]
            finally:
                connection.close()

        self._import()
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM instrument_tax_notices")
        before = revision()
        self.workflow.start_reparse()
        self.workflow.wait_reparse(60)
        self.assertGreater(after := revision(), before)
        self.workflow.start_reparse()
        self.workflow.wait_reparse(60)
        self.assertEqual(revision(), after, "zweiter Lauf ändert nichts")

    def test_reparse_survives_a_locked_database(self):
        """V10-494: Eine Sperre durch einen anderen Auftrag brach den Lauf ab oder ließ Belege aus."""
        self._import()
        waits = []
        self.workflow._reparse_sleep = waits.append
        locked = sqlite3.OperationalError("database is locked")
        original = self.store.enrich_document_from_reparse
        with patch.object(self.store, "enrich_document_from_reparse", side_effect=[locked, locked, DEFAULT], wraps=original) as enrich:
            self.workflow.start_reparse()
            run = self.workflow.wait_reparse(60)
        self.assertEqual((run.status, run.processed, enrich.call_count, waits), ("completed", 1, 3, [2.0, 4.0]))
        self.assertNotIn("Fehler", dict(run.counts))

    def test_skipped_progress_does_not_stop_the_reparse(self):
        self._import()
        self.workflow._reparse_sleep = lambda _seconds: None
        original = self.store.update_reparse_run

        def busy(run_id, processed, counts, status="running", message=None):
            if status == "running":
                raise sqlite3.OperationalError("database is locked")
            return original(run_id, processed, counts, status, message)

        documents = self.store.reparse_documents() * 10
        with patch.object(self.store, "update_reparse_run", side_effect=busy) as update:
            self.store.create_reparse_run("lauf", None, len(documents))
            self.workflow._run_reparse("lauf", documents)
        self.assertEqual(update.call_count, 2, "eine Zwischenanzeige, ein Abschluss")
        run = self.store.get_latest_reparse()
        self.assertEqual((run.status, run.processed), ("completed", 10))

    def test_lasting_failure_is_explained(self):
        self._import()
        self.workflow._reparse_sleep = lambda _seconds: None
        for text, expected in (("database is locked", "zu lange gesperrt"), ("database or disk is full", "disk is full")):
            with self.subTest(text), patch.object(self.store, "backfill_reference_credit_sales"):
                original = self.store.update_reparse_run

                def failing(run_id, processed, counts, status="running", message=None):
                    if status == "completed":
                        raise sqlite3.OperationalError(text)
                    return original(run_id, processed, counts, status, message)

                with patch.object(self.store, "update_reparse_run", side_effect=failing):
                    self.workflow.start_reparse()
                    run = self.workflow.wait_reparse(60)
                self.assertEqual(run.status, "failed")
                self.assertIn(expected, run.message)

    def test_locked_receipt_is_repeated_at_the_end_or_reported(self):
        """V10-495: Eine Sperre beim Lesen gilt nicht als unlesbarer Beleg."""
        self._import()
        self.workflow._reparse_sleep = lambda _seconds: None
        original = self.workflow.storage.internal_path
        for failures, status in ((len(LOCK_RETRY_DELAYS) + 1, "completed"), (10 ** 6, "failed")):
            with self.subTest(status):
                left = [failures]

                def locked(document_id):
                    if left[0]:
                        left[0] -= 1
                        raise sqlite3.OperationalError("database is locked")
                    return original(document_id)

                with patch.object(self.workflow.storage, "internal_path", side_effect=locked):
                    self.workflow.start_reparse()
                    run = self.workflow.wait_reparse(60)
                self.assertEqual(run.status, status)
                self.assertNotIn("nicht lesbar", dict(run.counts))
                if status == "failed":
                    self.assertIn("wegen gesperrter Datenbank ausgelassen", run.message)

    def test_run_left_running_does_not_block_the_next_one(self):
        self._import()
        self.store.create_reparse_run("alt", "0", 1)
        self.workflow.start_reparse()
        self.assertEqual(self.workflow.wait_reparse(60).status, "completed")

    def test_reader_does_not_block_a_writer(self):
        """V10-495: Mit WAL darf während einer langen Leseabfrage geschrieben werden."""
        reader = self.store.connect()
        try:
            self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM accounts").fetchone()
            with self.store.transaction() as connection:
                connection.execute("UPDATE app_state SET data_revision=data_revision+1")
        finally:
            reader.close()

    def test_reparse_replaces_undated_consumption_with_dated_one(self):
        """Ein undatierter Verbrauch (älterer Parser) wird ersetzt, statt neben dem datierten als Widerspruch zu stehen."""
        self._import()
        with self.store.transaction() as connection:
            connection.execute("UPDATE tax_consumption_statements SET as_of=NULL")
        # Seit 11.12.2026 ist der Freibetragsstand laut Bank die Referenz der Übersicht (bleibt daher vollständig);
        # geprüft wird hier, dass der undatierte Verbrauch selbst ersetzt wird.
        self.assertEqual(self.store.get_tax_summary(self.subject.tax_subject_id, 2026).consumptions[0].as_of, None)
        self.workflow.start_reparse()
        self.workflow.wait_reparse(60)
        connection = self.store.connect()
        try:
            rows = connection.execute("SELECT amount_decimal,as_of FROM tax_consumption_statements").fetchall()
        finally:
            connection.close()
        self.assertEqual([tuple(row) for row in rows], [("1.06", "2026-01-02")])
        summary = self.store.get_tax_summary(self.subject.tax_subject_id, 2026)
        self.assertEqual((summary.used, summary.completeness), (ExactValue("1.06"), "complete"))


    def test_reparse_keeps_stale_consumption_when_no_replacement_can_be_stored(self):
        """Prüfbefund B11: Depot inzwischen zwei Steuerbezügen zugeordnet → kein Ersatz möglich, alter Eintrag bleibt."""
        self._import()
        with self.store.transaction() as connection:
            connection.execute("UPDATE tax_consumption_statements SET as_of=NULL")
        self.store.save_tax_subject(TaxSubjectInput("ING-2", "Person B", (self.depot.account_id,), None))
        self.workflow.start_reparse()
        self.workflow.wait_reparse(60)
        connection = self.store.connect()
        try:
            rows = connection.execute("SELECT amount_decimal,as_of FROM tax_consumption_statements").fetchall()
        finally:
            connection.close()
        self.assertEqual([tuple(row) for row in rows], [("1.06", None)])

if __name__ == "__main__":
    unittest.main()
