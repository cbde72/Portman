"""Auftrag 4.74: Alter Saldo ohne Datum im comdirect-Altreport (bis September 2009).

Der Alte Saldo steht vor allen Buchungen seines Abschnitts. Ohne gedrucktes Datum gilt er zum Vortag der frühesten
Abschnittsbuchung; die Buchungen des Reports zählen danach in den Saldo. Bis Parser 0.41.0 trug der Saldo den
Reportstichtag; die Eröffnung lag dann hinter den Buchungen und diese fielen dauerhaft aus dem Saldo.
Alle Werte sind synthetisch.
"""
import json
from contextlib import closing
import sqlite3
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, ConflictDecision, DocumentUpload, ErrorCode,
    ExecuteRollback, ImportStart, RollbackSelection,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

IBAN = "DE42200411330765432100"  # aus der erfundenen Kontonummer 7654321 und der comdirect-BLZ berechnet
REPORT = ("comdirect\nIhre Kontonummer: 7654321\nBLZ 200 411 33\nFinanzreport Nr. 1 per 01.02.2007\nKontoübersicht\n"
          "Girokonto +75,00\nGirokonto ec Tages-/Wochenlimit\nEUR 1.000,-/EUR 2.000,-\nUmsätze EUR\n"
          "Buchungstag Valuta Soll / Haben\nAlter Saldo +100,00\n"
          "Auszahlung GAA 23.01.2007 23.01.2007 -10,00\nGA NR00001234\n"
          "Auszahlung GAA 01.02.2007 01.02.2007 -15,00\nGA NR00001235\n"
          "Neuer Saldo +75,00\n")


class UndatedReportOpeningTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput(
            "comdirect Girokonto", "cash", "checking", "comdirect", "EUR",
            identifiers=(AccountIdentifier("iban", "comdirect", IBAN),)), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(lambda: self.workflow.close())

    def _import(self):
        upload = self.workflow.upload_document(DocumentUpload("report-2007.pdf", make_text_pdf(REPORT)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertEqual(sum(1 for item in preview.items if item.movements), 2)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "report-2007"))
        return job.import_id

    def _balance(self, day):
        line = next((value for value in self.workflow.get_overview(day).lines
                     if value.account_id == self.giro.account_id and value.currency == "EUR"), None)
        return line.value.text if line and line.value is not None else None

    def _openings(self):
        with closing(sqlite3.connect(self.root / "v10.sqlite")) as connection, connection:
            return connection.execute("SELECT o.effective_date,p.amount_decimal FROM opening_entries o "
                                      "JOIN positions p ON p.position_id=o.position_id WHERE o.source_kind='report'").fetchall()

    def test_undated_opening_applies_before_earliest_section_booking_4_74(self):
        self._import()
        self.assertEqual(self._openings(), [("2007-01-23", "100")])
        # Eröffnung zum Tag der ersten Abschnittsbuchung (wie „zum Folgetag des Saldodatums“); davor unbekannt.
        self.assertIsNone(self._balance(date(2007, 1, 22)))
        self.assertEqual(self._balance(date(2007, 1, 23)), "90")
        self.assertEqual(self._balance(date(2007, 2, 1)), "75")
        self.assertEqual(self._balance(date(2007, 2, 2)), "75")

    def test_migration_corrects_opening_stored_with_report_date_4_74(self):
        import_id = self._import()
        with closing(sqlite3.connect(self.root / "v10.sqlite")) as connection, connection:
            raw = connection.execute("SELECT normalized_preview_json FROM import_previews WHERE import_id=?", (import_id,)).fetchone()[0]
            preview = json.loads(raw)
            # Stand bis Parser 0.41.0: Alter Saldo mit dem Reportstichtag datiert.
            for item in preview["items"]:
                for movement in item["movements"]:
                    if movement.get("report_section_id"):
                        movement["section_opening_date"] = "2007-02-01"
            for document in preview.get("documents", ()):
                for section in document.get("account_sections", ()):
                    section["opening_date"] = "2007-02-01"
            connection.execute("UPDATE import_previews SET normalized_preview_json=? WHERE import_id=?", (json.dumps(preview), import_id))
            connection.execute("UPDATE report_section_balances SET opening_date='2007-02-01' WHERE import_id=?", (import_id,))
            connection.execute("UPDATE opening_entries SET effective_date='2007-02-02' WHERE source_kind='report'")
            connection.execute("UPDATE positions SET effective_date='2007-02-02' WHERE position_id IN "
                               "(SELECT position_id FROM opening_entries WHERE source_kind='report')")
            connection.execute("DELETE FROM schema_migrations WHERE name='0063_report_opening_undated.sql'")
            connection.execute("PRAGMA user_version = 62")
        # Prüfbefund P5: Ein vor der Migration erstellter Rücknahmeplan zeigt den alten Stand.
        plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        before = self._revisions()[0]
        self.workflow.close()
        upgraded = SQLiteStore(self.root / "v10.sqlite")
        self.assertEqual(upgraded.migrate(), ("0063_report_opening_undated.sql",))
        self.assertEqual(self._openings(), [("2007-01-23", "100")])
        self.workflow = ImportWorkflow(upgraded, self.root)
        self.assertEqual(self._balance(date(2007, 2, 2)), "75")
        after, index = self._revisions()
        self.assertGreater(after, before)
        self.assertEqual(index, [after])
        with self.assertRaises(ApplicationError) as raised:
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "plan-vor-migration"))
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)

    def _revisions(self):
        with closing(sqlite3.connect(self.root / "v10.sqlite")) as connection:
            return (connection.execute("SELECT data_revision FROM app_state").fetchone()[0],
                    sorted({row[0] for row in connection.execute("SELECT data_revision FROM balance_index")}))

    def test_migration_without_change_keeps_revision_p5(self):
        """Gegenprobe P5: Hat Migration 0063 nichts zu korrigieren, bleibt die Revision (kein unnötiges Neuladen)."""
        self._import()
        before = self._revisions()
        self._rerun_0063()
        self.assertEqual(self._revisions(), before)

    def _rerun_0063(self):
        with closing(sqlite3.connect(self.root / "v10.sqlite")) as connection, connection:
            connection.execute("DELETE FROM schema_migrations WHERE name='0063_report_opening_undated.sql'")
            connection.execute("PRAGMA user_version = 62")
        self.workflow.close()
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.assertEqual(self.store.migrate(), ("0063_report_opening_undated.sql",))
        self.workflow = ImportWorkflow(self.store, self.root)

    def test_ignored_earliest_booking_still_dates_the_opening_like_migration_p4(self):
        """Prüfbefund P4: Der Alte Saldo steht auch vor einer ignorierten Abschnittsbuchung. Übernahme und Migration
        0063 bestimmen das Saldodatum aus allen Vorschaueinträgen und ergeben dasselbe Ergebnis."""
        upload = self.workflow.upload_document(DocumentUpload("report-2007.pdf", make_text_pdf(REPORT)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        first = min((item for item in preview.items if item.movements), key=lambda item: item.movements[0].date)
        self.assertEqual(first.movements[0].date, date(2007, 1, 23))
        preview = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(first.candidate_id, "ignore", candidate_revision=first.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "report-2007-teil"))
        self.assertEqual(self._openings(), [("2007-01-23", "100")])
        with closing(sqlite3.connect(self.root / "v10.sqlite")) as connection:
            stored = connection.execute("SELECT opening_date FROM report_section_balances").fetchall()
        self.assertEqual(stored, [("2007-01-22",)])
        self._rerun_0063()
        self.assertEqual(self._openings(), [("2007-01-23", "100")])
        # Nur die übernommene Buchung (−15) zählt in den Saldo.
        self.assertEqual(self._balance(date(2007, 2, 2)), "85")


if __name__ == "__main__":
    unittest.main()
