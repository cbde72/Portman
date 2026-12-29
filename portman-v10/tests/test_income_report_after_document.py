"""Auftrag 4.73: Reportbuchung nach einer schon gebuchten Ertragsgutschrift (umgekehrte Reihenfolge zu V10-120).

Die comdirect-Ertragsgutschrift druckt „Zu Ihren Gunsten vor Steuern“ und wird brutto gebucht. Der Finanzreport bucht
dieselbe Ausschüttung netto, oft am Folgetag, und nennt Bruttobetrag und Wertpapier im Buchungstext. Die Reportzeile
wird Zweitbeleg der Gutschrift und übernimmt Betrag und Tag; die Rücknahme stellt beide wieder her.
Alle Werte sind synthetisch.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import date
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ExecuteRollback, ImportStart,
    InstrumentInput, RollbackSelection,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

INCOME = ("comdirect\nAbrechnung Ertragsgutschrift\nWertpapier-Bezeichnung WPKNR/ISIN\nFonds 847451 DE0008474511\n"
          "Zinsgutschrift EUR 31,40\nZu Ihren Gunsten vor Steuern EUR 31,40\nIBAN DE00000000000000000001\n"
          "Valuta 30.11.2026\nReferenz-Nr. 9ZYXWVU8765432AB")
KUPON = ("01.12.2026 02.12.2026 Kupon ERTRAEGNISGUTSCHRIFT DEPOTBESTAND: 10,000 FONDS {wkn} EUR 3,140000 "
         "Abr.Betrag Brutto 31,40 EUR Steuerabzug 7,12- EUR {net}")


class IncomeReportAfterDocumentTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput(
            "comdirect Verrechnung", "cash", "checking", "comdirect", "EUR",
            identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),),
        ), None)
        self.store.save_account(AccountInput(
            "comdirect Depot", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),),
        ), None)
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511", wkn="847451"), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(lambda: self.workflow.close())

    def _start(self, text, name):
        upload = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        return self.workflow.wait(self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10)

    def _book_income(self):
        """Ertragsgutschrift ohne Reportzeile ausdrücklich als Gutschrift übernehmen (wie im Arbeitsprofil)."""
        job = self._start(INCOME, "income.pdf")
        preview = self.workflow.get_import_preview(job.import_id)
        item = preview.items[0]
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision),
                                          preview.revision)
        report = self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "income"))
        event_id, = report.created_event_ids
        return event_id, job.import_id

    def _report_job(self, row, closing, name="report.pdf"):
        source = ("comdirect\nFinanzreport Nr. 11 per 01.12.2026\nGirokonto DE00000000000000000001\n"
                  f"Alter Saldo 02.11.2026 100,00\n{row}\nNeuer Saldo 01.12.2026 {closing}")
        return self._start(source, name)

    def _cash(self, event_id):
        return [(position.amount.text, position.effective_date.isoformat())
                for position in self.store.load_event(event_id).positions if position.amount is not None]

    def _balance(self, day):
        line = next((value for value in self.workflow.get_overview(day).lines
                     if value.account_id == self.cash.account_id and value.currency == "EUR"), None)
        return line.value.text if line and line.value is not None else None

    def test_report_after_gross_income_links_takes_net_amount_and_rollback_restores_4_73(self):
        event_id, _income_import = self._book_income()
        self.assertEqual(self._cash(event_id), [("31.4", "2026-11-30")])
        job = self._report_job(KUPON.format(wkn="847451", net="+24,28"), "124,28")
        preview = self.workflow.get_import_preview(job.import_id)
        candidate = next(value for value in preview.items if value.movements)
        self.assertEqual([conflict.related_event_id for conflict in candidate.conflicts], [event_id])
        self.assertNotIn("FINANZREPORT_NO_MATCH", {warning.code for warning in candidate.warnings})
        state = self.workflow.get_import_review_state(job.import_id)
        row_state = next(value for value in state.items if value.candidate_id == candidate.candidate_id)
        self.assertEqual((row_state.automatic_action, row_state.automatic_target_id), ("link", event_id))
        self.assertTrue(state.commit_ready)

        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "report"))
        self.assertEqual((report.created_event_ids, report.linked_event_ids), ((), (event_id,)))
        self.assertEqual(self._cash(event_id), [("24.28", "2026-12-01")])
        self.assertEqual(self.store.load_event(event_id).event.kind, "DIVIDEND")
        self.assertEqual(self._balance(date(2026, 11, 30)), "100")
        self.assertEqual(self._balance(date(2026, 12, 1)), "124.28")

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.assertEqual(plan.unresolved_dependencies, ())
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "report-rollback"))
        self.assertEqual(self._cash(event_id), [("31.4", "2026-11-30")])
        # Der Alte Saldo des Reports war Eröffnungsbestand und geht mit der Rücknahme; ohne ihn ist der Saldo unbekannt.
        self.assertIsNone(self._balance(date(2026, 11, 30)))
        self.assertEqual(len(self.store.load_event(event_id).positions), 1)

    def test_income_rollback_keeps_report_booking_with_net_amount_4_73(self):
        event_id, income_import = self._book_income()
        job = self._report_job(KUPON.format(wkn="847451", net="+24,28"), "124,28")
        self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, "report"))
        plan = self.workflow.preview_rollback(RollbackSelection((income_import,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "income-rollback"))
        self.assertEqual(self._cash(event_id), [("24.28", "2026-12-01")])
        self.assertEqual(self._balance(date(2026, 12, 1)), "124.28")

    def _event_day(self, event_id):
        return self.store.load_event(event_id).event.booking_date.isoformat()

    def _commit_report(self, name="report.pdf"):
        job = self._report_job(KUPON.format(wkn="847451", net="+24,28"), "124,28", name)
        self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, name))
        return job.import_id

    def test_event_booking_date_follows_report_day_and_rollback_restores_it_p9(self):
        """Prüfbefund P9: Vorgang und Geldposition stehen nach der Reportbuchung am Tag der Bank (wie V10-120);
        die Rücknahme stellt den Tag der Gutschrift wieder her."""
        event_id, _income_import = self._book_income()
        self.assertEqual(self._event_day(event_id), "2026-11-30")
        report_import = self._commit_report()
        self.assertEqual(self._event_day(event_id), "2026-12-01")
        plan = self.workflow.preview_rollback(RollbackSelection((report_import,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "report-rollback"))
        self.assertEqual(self._event_day(event_id), "2026-11-30")
        self.assertEqual(self._cash(event_id), [("31.4", "2026-11-30")])

    def test_copy_of_report_links_automatically_after_report_day_was_taken_over_p9(self):
        """Prüfbefund P9: Eine Kopie desselben Reports wird wie bei V10-120 automatisch verknüpft, ohne Doppelbuchung."""
        event_id, _income_import = self._book_income()
        self._commit_report()
        job = self._report_job(KUPON.format(wkn="847451", net="+24,28"), "124,28", "report-kopie.pdf")
        preview = self.workflow.get_import_preview(job.import_id)
        state = self.workflow.get_import_review_state(job.import_id)
        row = next(value for value in state.items
                   if any(item.candidate_id == value.candidate_id and item.movements for item in preview.items))
        self.assertEqual((row.automatic_action, row.automatic_target_id), ("link", event_id))
        self.assertTrue(state.commit_ready)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "report-kopie"))
        self.assertEqual(self._cash(event_id), [("24.28", "2026-12-01")])

    def test_report_naming_other_security_or_exceeding_tax_share_is_no_target_4_73(self):
        event_id, _income_import = self._book_income()
        for wkn, net, closing in (("A0H074", "+24,28", "124,28"),   # anderes Wertpapier im Buchungstext
                                  ("847451", "+22,00", "122,00"),   # Abzug über 26,375 %
                                  ("847451", "+31,41", "131,41")):  # netto über brutto
            with self.subTest(wkn=wkn, net=net):
                job = self._report_job(KUPON.format(wkn=wkn, net=net), closing, f"report-{wkn}-{net}.pdf")
                candidate = next(value for value in self.workflow.get_import_preview(job.import_id).items if value.movements)
                self.assertNotIn(event_id, {conflict.related_event_id for conflict in candidate.conflicts})
                self.assertIn("FINANZREPORT_NO_MATCH", {warning.code for warning in candidate.warnings})
        self.assertEqual(self._cash(event_id), [("31.4", "2026-11-30")])

    def test_rollback_of_report_values_raises_event_revision_n5(self):
        """Nachprüfung N5: Die Rücknahme setzt Betrag und Tag des Vorgangs zurück; seine Revision steigt, damit eine
        Bearbeitung mit dem Stand davor als veraltet erkannt wird."""
        event_id, _income_import = self._book_income()
        report_import = self._commit_report()
        before = self.store.load_event(event_id).event.revision
        plan = self.workflow.preview_rollback(RollbackSelection((report_import,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "report-rollback-n5"))
        self.assertEqual(self._event_day(event_id), "2026-11-30")
        self.assertGreater(self.store.load_event(event_id).event.revision, before)

    def _rollback(self, import_id, request_id):
        plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.assertEqual(plan.unresolved_dependencies, ())
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, request_id))

    def test_rollback_of_first_report_keeps_net_amount_while_copy_stays_n1(self):
        """Nachprüfung N1: Die automatisch verknüpfte Kopie des Reports belegt Nettobetrag und Banktag weiter, wenn der
        erste Report zurückgenommen wird; erst die Rücknahme der Kopie stellt die Gutschrift (brutto, Valuta) wieder her."""
        event_id, _income_import = self._book_income()
        first = self._commit_report()
        copy = self._commit_report("report-kopie.pdf")
        self._rollback(first, "report-1-zurueck")
        self.assertEqual(self._cash(event_id), [("24.28", "2026-12-01")])
        self.assertEqual(self._event_day(event_id), "2026-12-01")
        self.assertEqual(self._balance(date(2026, 12, 1)), "124.28")
        self._rollback(copy, "report-kopie-zurueck")
        self.assertEqual(self._cash(event_id), [("31.4", "2026-11-30")])
        self.assertEqual(self._event_day(event_id), "2026-11-30")

    def test_rollback_of_copy_keeps_values_of_first_report_n1(self):
        """Gegenrichtung: Kopie zurück, der erste Report belegt die Werte weiter."""
        event_id, _income_import = self._book_income()
        self._commit_report()
        copy = self._commit_report("report-kopie.pdf")
        self._rollback(copy, "report-kopie-zurueck")
        self.assertEqual(self._cash(event_id), [("24.28", "2026-12-01")])
        self.assertEqual(self._event_day(event_id), "2026-12-01")

    # Nachprüfung N4 (Nutzerentscheidung 7. Dezember 2026): Steuerjahr nach Valuta der Abrechnung, auch wenn die Bank die
    # Gutschrift erst im Folgejahr bucht.
    _YEAR_END_INCOME = INCOME.replace("Valuta 30.11.2026", "Valuta 30.12.2026")
    _YEAR_END_ROW = KUPON.format(wkn="847451", net="+24,28").replace("01.12.2026 02.12.2026", "04.01.2027 04.01.2027")

    def _year_end_report_job(self):
        source = ("comdirect\nFinanzreport Nr. 12 per 04.01.2027\nGirokonto DE00000000000000000001\n"
                  f"Alter Saldo 02.12.2026 100,00\n{self._YEAR_END_ROW}\nNeuer Saldo 04.01.2027 124,28")
        return self._start(source, "report-jahreswechsel.pdf")

    def _add_tax(self, event_id):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,"
                               "component_subtype) VALUES(?,?,'tax','-6.75','EUR','CAPITAL_GAINS_TAX')", (f"tax-{event_id}", event_id))

    def _tax_years(self, event_id):
        return [year for year in (2026, 2027)
                if any(entry.event_id == event_id for entry in self.store.get_tax_year_overview(year).notices)]

    def test_tax_year_follows_value_date_when_report_books_in_next_year_n4(self):
        """Gutschrift (Valuta 30.12.) zuerst, Report bucht am 04.01.: Vorgang am Banktag, Steuerjahr bleibt 2026;
        die Rücknahme des Reports stellt den Ausgangszustand her."""
        job = self._start(self._YEAR_END_INCOME, "income-jahresende.pdf")
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.resolve_import_item(job.import_id, ConflictDecision(preview.items[0].candidate_id, "accept",
                                                                          candidate_revision=preview.items[0].revision), preview.revision)
        event_id, = self.workflow.commit_import(CommitImport(
            job.import_id, self.workflow.get_import_preview(job.import_id).revision, "income-jahresende")).created_event_ids
        self._add_tax(event_id)
        self.assertEqual(self._tax_years(event_id), [2026])
        report = self._year_end_report_job()
        self.workflow.commit_import(CommitImport(report.import_id, self.workflow.get_import_preview(report.import_id).revision, "report-jw"))
        event = self.store.load_event(event_id).event
        self.assertEqual((event.booking_date, event.value_date), (date(2027, 1, 4), date(2026, 12, 30)))
        self.assertEqual(self._cash(event_id), [("24.28", "2027-01-04")])
        self.assertEqual(self._tax_years(event_id), [2026])
        notice, = (entry for entry in self.store.get_tax_year_overview(2026).notices if entry.event_id == event_id)
        self.assertEqual(notice.booking_date, date(2026, 12, 30))
        self._rollback(report.import_id, "report-jw-zurueck")
        event = self.store.load_event(event_id).event
        self.assertEqual((event.booking_date, event.value_date), (date(2026, 12, 30), None))
        self.assertEqual(self._tax_years(event_id), [2026])

    def test_tax_year_follows_value_date_when_income_document_links_to_report_n4(self):
        """Umgekehrt (V10-120): Report bucht am 04.01., die Gutschrift (Valuta 30.12.) wird Zweitbeleg. Steuerjahr 2026;
        nach Rücknahme der Gutschrift wieder der Banktag (2027)."""
        report = self._year_end_report_job()
        preview = self.workflow.get_import_preview(report.import_id)
        for item in (value for value in preview.items if value.movements):
            self.workflow.resolve_import_item(report.import_id, ConflictDecision(item.candidate_id, "accept_unmatched", candidate_revision=item.revision),
                                              self.workflow.get_import_preview(report.import_id).revision)
        event_id, = self.workflow.commit_import(CommitImport(
            report.import_id, self.workflow.get_import_preview(report.import_id).revision, "report-jw")).created_event_ids
        self._add_tax(event_id)
        self.assertEqual(self._tax_years(event_id), [2027])
        income = self._start(self._YEAR_END_INCOME, "income-jahresende.pdf")
        state = self.workflow.get_import_review_state(income.import_id)
        self.assertEqual((state.items[0].automatic_action, state.items[0].automatic_target_id), ("link", event_id))
        self.workflow.commit_import(CommitImport(income.import_id, self.workflow.get_import_preview(income.import_id).revision, "income-jw"))
        event = self.store.load_event(event_id).event
        self.assertEqual((event.booking_date, event.value_date), (date(2027, 1, 4), date(2026, 12, 30)))
        self.assertEqual(self._tax_years(event_id), [2026])
        self._rollback(income.import_id, "income-jw-zurueck")
        self.assertIsNone(self.store.load_event(event_id).event.value_date)
        self.assertEqual(self._tax_years(event_id), [2027])

    def test_value_date_stays_while_copy_of_report_is_active_n4(self):
        """N1 mit N4: Kopie des Reports belegt auch die Valuta; Rücknahme des ersten Reports lässt sie stehen."""
        event_id, _income_import = self._book_income()
        first = self._commit_report()
        self._commit_report("report-kopie.pdf")
        self.assertEqual(self.store.load_event(event_id).event.value_date, date(2026, 11, 30))
        self._rollback(first, "report-1-zurueck")
        self.assertEqual(self.store.load_event(event_id).event.value_date, date(2026, 11, 30))


if __name__ == "__main__":
    unittest.main()
