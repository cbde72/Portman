"""Parserauftrag 4.54: belegter Aktiensplit (ING „Wertpapier Eingang“) wird nach der Übernahme als Kapitalmaßnahme gebucht.

Synthetische Belege; keine echten Depot- oder Kontonummern.
"""

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ExecuteRollback, ImportStart, InstrumentInput,
    RollbackSelection,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ISIN = "US0378331005"
STATEMENT = """ING-DiBa
Depotauszug per 30.06.2026
Direkt-Depot Nr.: 8000000001
11,07669 Stück Muster Inc. 300,00 EUR 3.323,01 EUR
ISIN (WKN): US0378331005 (865985)
Gesamtkurswert 3.323,01 EUR
Anzahl Posten: 1
"""
SPLIT = """Wertpapier Eingang
nachstehende Wertpapiere haben wir Ihrem Depot gutgeschrieben:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
33,23007 Stück 31.08.2026 0012345680Muster Inc.
Registered Shares o.N.
ISIN (WKN): US0378331005 (865985)
Girosammelverwahrung
Die Gesellschaft hat einen Aktiensplit durchgeführt. Wir haben Ihrem
Depot die Splitaktien eingebucht.
Die ursprünglichen Anschaffungskosten werden auf Ihre neue
Gesamtstückzahl aufgeteilt.
Das Splitverhältnis lautet 1:3 auf Ihren Bestand vom 28.08.2026.
Direkt-Depot Nr.: 8000000001
Datum: 01.09.2026
ING-DiBa AG
"""
SPIN_STATEMENT = """ING-DiBa
Depotauszug per 30.11.2026
Direkt-Depot Nr.: 8000000001
15,43892 Stück Muster Konzern AG 60,00 EUR 926,34 EUR
ISIN (WKN): DE0007100000 (710000)
Gesamtkurswert 926,34 EUR
Anzahl Posten: 1
"""
SPIN_OFF = """Wertpapier Eingang
nachstehende Wertpapiere haben wir Ihrem Depot gutgeschrieben:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
7,71946 Stück 10.12.2026 0012345690Muster Sparte AG
junge Namens-Aktien o.N.
ISIN (WKN): DE000DTR0CK8 (DTR0CK)
Girosammelverwahrung
Die Gesellschaft hat einen Spin-off durchgeführt. Wir haben Ihrem
Depot die neuen Aktien eingebucht.
Die Einbuchung erfolgte steuerneutral. Das heißt, die ursprünglichen
Anschaffungskosten werden auf die neuen Bestände aufgeteilt.
Die Einbuchung erfolgte i.V. 2:1 auf Ihren Bestand in der WKN 710000.
Direkt-Depot Nr.: 8000000001
Datum: 11.12.2026
ING-DiBa AG
"""


class DocumentCorporateActionTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING", identifiers=(AccountIdentifier("depot_number", "ing", "8000000001"),)), None)
        self.instrument = self.store.save_instrument(InstrumentInput("Muster Inc.", "security", isin=ISIN), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self, text, name, request_id):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        for item in preview.items:
            if item.review_status == "complete_candidate" and not item.conflicts:
                preview = self.workflow.resolve_import_item(
                    job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, request_id))
        return job.import_id, preview.items

    def _holding(self, day, instrument=None):
        instrument_id = (instrument or self.instrument).instrument_id
        items = [item for item in self.workflow.get_depot_holdings(day, (self.depot.account_id,)).items
                 if item.instrument_id == instrument_id]
        return SQLiteStore._rational_decimal_text(items[0].current_quantity) if items and items[0].current_quantity is not None else None

    def _records(self):
        connection = self.store.connect()
        try:
            return [tuple(row) for row in connection.execute(
                "SELECT action_type,quantity_decimal,record_date,ratio_held,ratio_received,event_id IS NOT NULL,status_note "
                "FROM document_corporate_actions ORDER BY created_at")]
        finally:
            connection.close()

    def test_split_is_booked_over_known_holding_and_removed_with_its_import(self):
        self._import(STATEMENT, "statement.pdf", "statement")
        self.assertEqual(str(self._holding(date(2026, 8, 30))), "11.07669")
        import_id, items = self._import(SPLIT, "split.pdf", "split")
        self.assertEqual([item.review_status for item in items], ["information"])

        self.assertEqual(self._records(), [("STOCK_SPLIT", "33.23007", "2026-08-28", "1", "3", 1, None)])
        self.assertEqual(str(self._holding(date(2026, 8, 30))), "11.07669")
        self.assertEqual(str(self._holding(date(2026, 8, 31))), "44.30676")
        actions = self.workflow.list_capital_actions(self.depot.account_id)
        self.assertEqual([(a.kind, a.source_quantity.text, a.destination_quantity.text, a.uncovered_quantity.text, a.manual)
                          for a in actions], [("split", "11.07669", "44.30676", "11.07669", False)])
        self.assertTrue(actions[0].revert_blockers)  # nur über die Importrücknahme
        connection = self.store.connect()
        try:
            linked = connection.execute("SELECT count(*) FROM event_documents WHERE event_id=?", (actions[0].event_id,)).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(linked, 1)

        plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.assertEqual(plan.unresolved_dependencies, ())
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "split-rollback"))
        self.assertEqual(self.workflow.list_capital_actions(self.depot.account_id), ())
        self.assertEqual(self._records(), [])
        self.assertEqual(str(self._holding(date(2026, 8, 31))), "11.07669")

    def test_mismatching_quantity_or_unknown_holding_stays_open_with_reason(self):
        self._import(SPLIT, "split-ohne-bestand.pdf", "split-unknown")
        record, = self._records()
        self.assertEqual(record[5], 0)
        self.assertIn("unbekannt", record[6])
        self.assertEqual(self.workflow.list_capital_actions(self.depot.account_id), ())
        open_action, = self.workflow.list_open_document_capital_actions(self.depot.account_id)
        self.assertEqual((open_action.action_type, open_action.isin, open_action.quantity.text),
                         ("STOCK_SPLIT", ISIN, "33.23007"))
        self.assertIn("unbekannt", open_action.status_note)

        self._import(STATEMENT, "statement.pdf", "statement")
        self._import(SPLIT.replace("33,23007", "33,23008").replace("0012345680", "0012345681"), "split-falsch.pdf", "split-wrong")
        notes = [row[6] for row in self._records()]
        self.assertTrue(any(note and "passen nicht" in note for note in notes))
        remaining, = self.workflow.list_open_document_capital_actions(self.depot.account_id)
        self.assertIn("passen nicht", remaining.status_note)
        # Nach dem Report ist der Bestand bekannt: der erste Beleg wird beim nächsten Lauf gebucht, der falsche bleibt offen.
        self.assertEqual(len(self.workflow.list_capital_actions(self.depot.account_id)), 1)

    def test_spin_off_over_known_holding_without_lots_books_new_shares_without_cost(self):
        source = self.store.save_instrument(InstrumentInput("Muster Konzern AG", "security", isin="DE0007100000"), None)
        target = self.store.save_instrument(InstrumentInput("Muster Sparte AG", "security", isin="DE000DTR0CK8"), None)
        self._import(SPIN_OFF, "spin-ohne-bestand.pdf", "spin-unknown")
        record, = self._records()
        self.assertEqual(record[5], 0)
        self.assertIn("unbekannt", record[6])

        self._import(SPIN_STATEMENT, "spin-statement.pdf", "spin-statement")
        import_id, items = self._import(SPIN_OFF.replace("0012345690", "0012345691"), "spin.pdf", "spin")
        self.assertEqual([item.review_status for item in items], ["information"])
        self.assertEqual(sum(row[5] for row in self._records()), 1)
        self.assertEqual(str(self._holding(date(2026, 12, 9), target)), "None")
        self.assertEqual(str(self._holding(date(2026, 12, 10), target)), "7.71946")
        self.assertEqual(str(self._holding(date(2026, 12, 10), source)), "15.43892")  # Quellbestand bleibt
        actions = self.workflow.list_capital_actions(self.depot.account_id)
        self.assertEqual([(a.kind, a.source_quantity.text, a.destination_quantity.text, a.manual) for a in actions],
                         [("spin_off", "15.43892", "7.71946", False)])
        connection = self.store.connect()
        try:
            lots = connection.execute("SELECT count(*) FROM acquisition_lots WHERE instrument_id=?", (target.instrument_id,)).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(lots, 0)  # kein Einstand erfunden

        plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "spin-rollback"))
        self.assertEqual(str(self._holding(date(2026, 12, 10), source)), "15.43892")
        # Der erste (noch offene) Beleg wird nach der Rücknahme beim nächsten Lauf gebucht – nicht doppelt.
        self.assertLessEqual(len(self.workflow.list_capital_actions(self.depot.account_id)), 1)

    def _exchange_records(self):
        connection = self.store.connect()
        try:
            return {row[0]: row[1:] for row in connection.execute(
                "SELECT action_type,event_id IS NOT NULL,paired_record_id IS NOT NULL,status_note FROM document_corporate_actions "
                "WHERE action_type LIKE 'EXCHANGE%'")}
        finally:
            connection.close()

    def test_exchange_is_booked_from_out_and_in_document_and_removed_with_either_import_4_59(self):
        old = self.store.save_instrument(InstrumentInput("Muster PLC alt", "security", isin="IE00BZ12WP82"), None)
        new = self.store.save_instrument(InstrumentInput("Muster PLC neu", "security", isin="IE000S9YS762"), None)
        self._import(EXCHANGE_STATEMENT, "umtausch-report.pdf", "umtausch-report")
        out_import, _items = self._import(EXCHANGE_OUT, "umtausch-aus.pdf", "umtausch-aus")
        # Ausgang allein: wartet auf den Eingang, nichts gebucht.
        self.assertEqual(self._exchange_records()["EXCHANGE_OUT"][:2], (0, 0))
        self.assertIn("Gegenbeleg", self._exchange_records()["EXCHANGE_OUT"][2])
        self._import(EXCHANGE_IN, "umtausch-ein.pdf", "umtausch-ein")
        self.assertEqual(self._exchange_records(), {"EXCHANGE_IN": (1, 1, None), "EXCHANGE_OUT": (0, 1, None)})
        self.assertEqual(str(self._holding(date(2026, 3, 6), old)), "0")
        self.assertEqual(str(self._holding(date(2026, 3, 6), new)), "12.32")
        actions = self.workflow.list_capital_actions(self.depot.account_id)
        self.assertEqual([(a.kind, a.source_quantity.text, a.destination_quantity.text, a.manual) for a in actions],
                         [("exchange", "12.32", "12.32", False)])
        # Rücknahme des Ausgangs entfernt die Maßnahme; der Eingang ist wieder offen.
        plan = self.workflow.preview_rollback(RollbackSelection((out_import,)))
        self.assertEqual(plan.unresolved_dependencies, ())
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "umtausch-rollback"))
        self.assertEqual(self.workflow.list_capital_actions(self.depot.account_id), ())
        self.assertEqual(self._exchange_records(), {"EXCHANGE_IN": (0, 0, "Umtausch: Gegenbeleg (Ein-/Ausgang) fehlt noch")})
        self.assertEqual(str(self._holding(date(2026, 3, 6), old)), "12.32")

    def test_exchange_with_trailing_zero_quantities_is_booked_canonically_4_59(self):
        # Neuaufbau 24. November 2026: Belege nennen „50,00 Stück“; die Positionen brauchen kanonische Dezimaltexte.
        old = self.store.save_instrument(InstrumentInput("Muster PLC alt", "security", isin="IE00BZ12WP82"), None)
        new = self.store.save_instrument(InstrumentInput("Muster PLC neu", "security", isin="IE000S9YS762"), None)
        self._import(EXCHANGE_STATEMENT.replace("12,32 Stück", "50,00 Stück"), "umtausch-report.pdf", "umtausch-report")
        self._import(EXCHANGE_OUT.replace("12,32 Stück", "50,00 Stück").replace("1:1", "10:1"), "umtausch-aus.pdf", "umtausch-aus")
        self._import(EXCHANGE_IN.replace("12,32 Stück", "5,00 Stück").replace("1:1", "10:1"), "umtausch-ein.pdf", "umtausch-ein")
        self.assertEqual(self._exchange_records(), {"EXCHANGE_IN": (1, 1, None), "EXCHANGE_OUT": (0, 1, None)})
        self.assertEqual(str(self._holding(date(2026, 3, 6), old)), "0")
        self.assertEqual(str(self._holding(date(2026, 3, 6), new)), "5")

    def test_exchange_booking_and_pairing_fail_together_n3(self):
        """Prüfbefund N3: Scheitert die Paarung (hier: Ausgang verweist auf einen fehlenden Beleg), bleibt auch der
        Eingang ungebucht – kein gebuchter Umtausch mit ungepaartem Gegenbeleg."""
        old = self.store.save_instrument(InstrumentInput("Muster PLC alt", "security", isin="IE00BZ12WP82"), None)
        self.store.save_instrument(InstrumentInput("Muster PLC neu", "security", isin="IE000S9YS762"), None)
        self._import(EXCHANGE_STATEMENT, "umtausch-report.pdf", "umtausch-report")
        self._import(EXCHANGE_OUT, "umtausch-aus.pdf", "umtausch-aus")
        connection = self.store.connect()
        try:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute("UPDATE document_corporate_actions SET document_id='fehlender-beleg' WHERE action_type='EXCHANGE_OUT'")
            connection.commit()
        finally:
            connection.close()
        with self.assertLogs("portman_v10", level="ERROR"):
            self._import(EXCHANGE_IN, "umtausch-ein.pdf", "umtausch-ein")
        self.assertEqual([value[:2] for value in self._exchange_records().values()], [(0, 0), (0, 0)])
        self.assertEqual(self.workflow.list_capital_actions(self.depot.account_id), ())
        self.assertEqual(str(self._holding(date(2026, 3, 6), old)), "12.32")

    def test_exchange_with_contradicting_ratio_stays_open_4_59(self):
        self.store.save_instrument(InstrumentInput("Muster PLC alt", "security", isin="IE00BZ12WP82"), None)
        self.store.save_instrument(InstrumentInput("Muster PLC neu", "security", isin="IE000S9YS762"), None)
        self._import(EXCHANGE_STATEMENT, "umtausch-report.pdf", "umtausch-report")
        self._import(EXCHANGE_OUT, "umtausch-aus.pdf", "umtausch-aus")
        self._import(EXCHANGE_IN.replace("im Verhältnis 1:1", "im Verhältnis 2:1"), "umtausch-ein.pdf", "umtausch-ein")
        records = self._exchange_records()
        self.assertEqual([value[:2] for value in records.values()], [(0, 0), (0, 0)])
        self.assertTrue(all("passt nicht" in value[2] for value in records.values()))
        self.assertEqual(self.workflow.list_capital_actions(self.depot.account_id), ())


EXCHANGE_STATEMENT = """ING-DiBa
Depotauszug per 28.02.2026
Direkt-Depot Nr.: 8000000001
12,32 Stück Muster PLC 400,00 EUR 4.928,00 EUR
ISIN (WKN): IE00BZ12WP82 (A2DSYC)
Gesamtkurswert 4.928,00 EUR
Anzahl Posten: 1
"""
EXCHANGE_OUT = """Umtausch Ausgang
nachstehende Wertpapiere haben wir Ihrem Depot entnommen:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
12,32 Stück 06.03.2026 0012345699Muster PLC
Registered Shares EO 0,001
ISIN (WKN): IE00BZ12WP82 (A2DSYC)
Girosammelverwahrung
Die Gesellschaft hat fusioniert. Deshalb
wurden Ihre Aktien im Verhältnis 1:1 in die WKN A3D7VW umgetauscht.
Direkt-Depot Nr.: 8000000001
Datum: 07.03.2026
ING-DiBa AG
"""
EXCHANGE_IN = """Umtausch Eingang
nachstehende Wertpapiere haben wir Ihrem Depot gutgeschrieben:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
12,32 Stück 06.03.2026 0012345699Muster plc
Registered Shares EO -,001
ISIN (WKN): IE000S9YS762 (A3D7VW)
Girosammelverwahrung
Der Umtausch erfolgte steuerneutral. Das heißt, die ursprünglichen
Anschaffungsdaten werden auf den neuen Bestand übernommen.
Ihre Aktien der WKN A2DSYC wurden im Verhältnis 1:1 umgetauscht.
Direkt-Depot Nr.: 8000000001
Datum: 07.03.2026
ING-DiBa AG
"""


if __name__ == "__main__":
    unittest.main()
