"""Nutzerentscheidung 29. November 2026: Kauf laut Kontobuchung ohne belegte Stückzahl (synthetische Werte).

Ein Kauf, den nur die Kontobuchung belegt (Buchungsart Wertpapierkauf, Depot und Wertpapier zugeordnet, keine Abrechnung),
hat eine unbekannte Stückzahl – nicht 0. Der Reportabgleich zeigt „unbekannt“ statt einer Abweichung. Die Stückzahl trägt
der Nutzer nach, einzeln oder gesammelt; V10 schlägt sie aus zwei Reports vor, wenn das eindeutig ist.
"""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, ConflictDecision, DocumentUpload, ErrorCode, ImportStart,
    InstrumentInput, ResolveUnknownQuantities, UnknownQuantityEntry,
    ExecuteRollback, RollbackSelection,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore

HEADER = ("ISIN,Wertpapiername,Stück/Nominale,Einheitskennzeichen,Einstandskurs,Währung,Einstandswert,Währung,Bewertungskurs,"
          "Währung,Zeit,Handelsplatz,Kurswert,Währung,Gewinn/Verlust,Währung,Gewinn/Verlust (%)")


def export(day: str, rows: list[tuple[str, str, str]]) -> bytes:
    """ING-Depotübersicht (CSV) mit Positionen (ISIN, Name, Stück); Kurswert = Stück × 10."""
    lines = [f"Depotübersicht vom {day} 21:34,,,,,,,,,,,,,,,,", "Kunde,\"Erika Muster\",,,,,,,,,,,,,,,", ",,,,,,,,,,,,,,,,",
             "Depotnummer,1234567890,,,,,,,,,,,,,,,", ",,,,,,,,,,,,,,,,", HEADER]
    total = 0
    from decimal import Decimal
    for isin, name, quantity in rows:
        value = Decimal(quantity) * 10
        total += value
        lines.append(f"{isin},{name},{quantity},Stück,10,EUR,{value},EUR,10,EUR,21:29 Uhr,Direkthandel,{value},EUR,0,EUR,0")
    lines.append(f",,,,,Depot-Gesamtwert,{total},EUR,,,,,{total},EUR,0,EUR,0")
    return ("﻿" + "\r\n".join(lines) + "\r\n").encode("utf-8")


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class UnknownQuantityPurchaseTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "ING", "EUR"), None)
        self.depot = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING", reference_account_id=self.giro.account_id,
            identifiers=(AccountIdentifier("depot_number", "ING", "1234567890"),)), None)
        self.basf = self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None).instrument_id
        self.sap = self.store.save_instrument(InstrumentInput("SAP SE", "stock", isin="DE0007164600"), None).instrument_id
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _cash_purchase(self, event_id, day, amount, instrument_id):
        """Kontobuchung eines Kaufs wie aus einem Report ohne Abrechnung: Geldposition, Buchungsart, Zuordnung."""
        self.store.save_event(PersistedEventInput(
            EventInput(event_id, "CASH_BOOKING", day),
            (PositionInput(event_id + "-cash", self.giro.account_id, day, currency="EUR", amount=ExactValue(amount)),)))
        with self.store.transaction() as connection:
            before = SQLiteStore._unknown_purchase_keys(connection)
            connection.execute("INSERT OR IGNORE INTO imports(import_id,started_at,status,preview_revision) "
                               "VALUES('report-import','2026-01-01T00:00:00+00:00','committed',1)")
            connection.execute("INSERT INTO position_cash_types(position_id,movement_type,import_id,document_id,source_kind,recorded_at) "
                               "VALUES(?,'SECURITY_BUY','report-import',NULL,'import','2026-01-01T00:00:00+00:00')", (event_id + "-cash",))
            connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) "
                               "VALUES(?,'report-import',?,?)", (event_id, self.depot.account_id, instrument_id))
            # Wie Import, Belegverknüpfung und Nachauswertung: geänderte Kennzeichen frischen die Depotreihe auf.
            SQLiteStore._refresh_unknown_purchase_series(
                connection, before, connection.execute("SELECT data_revision FROM app_state").fetchone()[0])

    def _index(self):
        connection = self.store.connect()
        try:
            return [tuple(row) for row in connection.execute(
                "SELECT account_id,asset_key,as_of,value_decimal,completeness FROM balance_index ORDER BY account_id,asset_key,as_of")]
        finally:
            connection.close()

    def _report(self, name, content):
        uploaded = self.workflow.upload_document(DocumentUpload(name, content))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        for item in preview.items:
            state = next(value for value in self.workflow.get_import_review_state(job.import_id).items
                         if value.candidate_id == item.candidate_id)
            if state.decision is None and not state.resolved and "accept" in state.allowed_actions:
                preview = self.workflow.resolve_import_item(
                    job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "report-" + name))

    def _expected(self, day):
        connection = self.store.connect()
        try:
            return dict(connection.execute(
                "SELECT r.instrument_id,r.expected_quantity_decimal FROM depot_report_reconciliations r "
                "JOIN depot_report_snapshots s ON s.report_id=r.report_id WHERE s.as_of=?", (day,)).fetchall())
        finally:
            connection.close()

    def _reports(self, november_basf="3"):
        self._report("oktober.csv", export("01.10.2026", [("DE000BASF111", "BASF SE", "2.5")]))
        self._report("dezember.csv", export("01.12.2026", [("DE000BASF111", "BASF SE", november_basf)]))

    def test_purchase_without_quantity_makes_next_report_unknown_and_is_offered_with_report_suggestion(self, _link):
        self._cash_purchase("kauf-november", date(2026, 11, 2), "-25", self.basf)
        self._reports()
        self.assertEqual(self._expected("2026-12-01"), {self.basf: None}, "unbekannt statt Abweichung von 0,5 Stück")
        listing = self.workflow.list_unknown_quantity_purchases()
        (item,) = listing.items
        self.assertEqual((item.event_id, item.depot_account_id, item.instrument_id, item.booking_date, item.cash_amount),
                         ("kauf-november", self.depot.account_id, self.basf, date(2026, 11, 2), ExactValue("-25")))
        self.assertEqual(item.suggested_quantity, ExactValue("0.5"))
        self.assertEqual((item.previous_report_as_of, item.next_report_as_of), (date(2026, 10, 1), date(2026, 12, 1)))
        self.assertIn("2.5", item.suggestion_basis)

    def test_purchase_imported_after_reports_marks_series_like_full_rebuild(self, _link):
        """Prüfbefund B1 (30. November 2026): Reihenfolge Reports → Kauf ohne Stückzahl ergibt denselben Index."""
        self._reports()
        self.assertEqual(self._expected("2026-12-01"), {self.basf: "2.5"}, "ohne Kauf: Abweichung von 0,5 Stück")
        self._cash_purchase("kauf-november", date(2026, 11, 2), "-25", self.basf)
        self.assertEqual(self._expected("2026-12-01"), {self.basf: None}, "unbekannt statt Abweichung")
        incremental = self._index()
        with self.store.transaction() as connection:
            SQLiteStore._rebuild_balance_index(connection, connection.execute("SELECT data_revision FROM app_state").fetchone()[0])
        self.assertEqual(self._index(), incremental)
        self.assertIn("incomplete", {row[4] for row in incremental if row[2] == "2026-11-02"})

    def test_rollback_of_imported_purchase_restores_report_index(self, _link):
        """Die Rücknahme entfernt Buchungsart und Zuordnung vor dem Indexneuaufbau."""
        self._reports()
        self._cash_purchase("kauf-november", date(2026, 11, 2), "-25", self.basf)
        self.assertEqual(self._expected("2026-12-01"), {self.basf: None})
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM import_contributions WHERE event_id='kauf-november'")
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,source_kind,target_type,field_name,action,created_at) "
                "VALUES('created-event','report-import','kauf-november','import','event','event','create','2026-01-01T00:00:00+00:00')")
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,source_kind,target_type,field_name,action,created_at) "
                "VALUES('created-position','report-import','kauf-november','import','event','position:kauf-november-cash','create','2026-01-01T00:00:00+00:00')")
        plan = self.workflow.preview_rollback(RollbackSelection(("report-import",)))
        self.assertEqual(plan.unresolved_dependencies, ())
        result = self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-purchase"))
        self.assertIn("kauf-november", result.removed_event_ids)
        self.assertEqual(self._expected("2026-12-01"), {self.basf: "2.5"})
        self.assertNotIn("incomplete", {row[4] for row in self._index() if row[2] == "2026-11-02"})
        incremental = self._index()
        with self.store.transaction() as connection:
            SQLiteStore._rebuild_balance_index(connection, connection.execute("SELECT data_revision FROM app_state").fetchone()[0])
        self.assertEqual(self._index(), incremental)

    def test_confirmed_quantity_books_purchase_lot_and_reconciles_next_report(self, _link):
        self._cash_purchase("kauf-november", date(2026, 11, 2), "-25", self.basf)
        self._reports()
        listing = self.workflow.list_unknown_quantity_purchases()
        result = self.workflow.resolve_unknown_quantities(ResolveUnknownQuantities(
            (UnknownQuantityEntry("kauf-november", ExactValue("0.5")),), listing.data_revision))
        self.assertEqual(result.resolved_event_ids, ("kauf-november",))
        self.assertEqual(self._expected("2026-12-01"), {self.basf: "3"})
        self.assertEqual(self.workflow.list_unknown_quantity_purchases().items, ())
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT kind FROM events WHERE event_id='kauf-november'").fetchone()[0], "BUY")
            position_id, quantity, effective = connection.execute(
                "SELECT position_id,quantity_decimal,effective_date FROM positions WHERE event_id='kauf-november' AND instrument_id IS NOT NULL").fetchone()
            self.assertEqual((quantity, effective), ("0.5", "2026-11-02"))
            lot = connection.execute("SELECT original_quantity_decimal,acquired_on,original_cost_decimal FROM acquisition_lots "
                                     "WHERE origin_position_id=?", (position_id,)).fetchone()
            self.assertEqual(tuple(lot), ("0.5", "2026-11-02", None), "Kostenbasis ohne Abrechnung unbekannt")
            self.assertEqual(connection.execute("SELECT source_kind FROM import_contributions WHERE field_name=?",
                                                (f"position:{position_id}",)).fetchone()[0], "manual")
            self.assertEqual(connection.execute("SELECT count(*) FROM manual_change_log WHERE entity_id='kauf-november'").fetchone()[0], 1)
        finally:
            connection.close()

    def test_two_open_purchases_between_the_same_reports_get_no_suggestion_but_can_be_resolved_together(self, _link):
        self._cash_purchase("kauf-1", date(2026, 10, 15), "-10", self.basf)
        self._cash_purchase("kauf-2", date(2026, 11, 2), "-15", self.basf)
        self._cash_purchase("kauf-sap", date(2026, 11, 2), "-30", self.sap)
        self._report("oktober.csv", export("01.10.2026", [("DE000BASF111", "BASF SE", "2.5"), ("DE0007164600", "SAP SE", "1")]))
        self._report("dezember.csv", export("01.12.2026", [("DE000BASF111", "BASF SE", "3"), ("DE0007164600", "SAP SE", "1.2")]))
        listing = self.workflow.list_unknown_quantity_purchases()
        suggestions = {item.event_id: item.suggested_quantity for item in listing.items}
        self.assertEqual(suggestions, {"kauf-1": None, "kauf-2": None, "kauf-sap": ExactValue("0.2")})
        self.workflow.resolve_unknown_quantities(ResolveUnknownQuantities((
            UnknownQuantityEntry("kauf-1", ExactValue("0.2")), UnknownQuantityEntry("kauf-2", ExactValue("0.3")),
            UnknownQuantityEntry("kauf-sap", ExactValue("0.2"))), listing.data_revision))
        self.assertEqual(self._expected("2026-12-01"), {self.basf: "3", self.sap: "1.2"})

    def test_invalid_or_stale_entries_change_nothing(self, _link):
        self._cash_purchase("kauf-november", date(2026, 11, 2), "-25", self.basf)
        self._reports()
        revision = self.workflow.list_unknown_quantity_purchases().data_revision
        cases = (
            (ResolveUnknownQuantities((UnknownQuantityEntry("kauf-november", ExactValue("0")),), revision), ErrorCode.VALIDATION_ERROR),
            (ResolveUnknownQuantities((UnknownQuantityEntry("kauf-november", ExactValue("0.5")),
                                       UnknownQuantityEntry("gibt-es-nicht", ExactValue("1"))), revision), ErrorCode.VALIDATION_ERROR),
            (ResolveUnknownQuantities((UnknownQuantityEntry("kauf-november", ExactValue("0.5")),), revision - 1), ErrorCode.STALE_REVISION),
        )
        for command, code in cases:
            with self.subTest(code=code), self.assertRaises(ApplicationError) as raised:
                self.workflow.resolve_unknown_quantities(command)
            self.assertEqual(raised.exception.code, code)
        self.assertEqual(len(self.workflow.list_unknown_quantity_purchases().items), 1, "nichts teilweise gebucht")

    def _stock(self, event_id, day, quantity, kind="DELIVERY_INBOUND"):
        self.store.save_event(PersistedEventInput(EventInput(event_id, kind, day), (
            PositionInput(event_id + "-q", self.depot.account_id, day, instrument_id=self.basf, quantity=ExactValue(quantity)),)))

    def _opening(self, day, quantity):
        self._stock("eroeffnung", day, quantity, "opening_balance")
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,origin_position_id) "
                               "VALUES('eroeffnung-l',?,?,?,?,'eroeffnung-q')", (self.basf, self.depot.account_id, quantity, day.isoformat()))
            connection.execute("INSERT INTO opening_entries(opening_id,position_id,event_id,opening_kind,effective_date,cost_basis_status,lot_id) "
                               "VALUES('eroeffnung-o','eroeffnung-q','eroeffnung','quantity',?,'unknown','eroeffnung-l')", (day.isoformat(),))

    def test_opening_that_repeats_the_report_is_no_movement_for_the_suggestion(self, _link):
        """V10-456: Die Eröffnung nennt den ganzen Bestand des Reporttags und verdeckt den Kauf davor nicht."""
        self._cash_purchase("kauf-november", date(2026, 11, 2), "-25", self.basf)
        self._reports()
        self._opening(date(2026, 12, 1), "3")
        (item,) = self.workflow.list_unknown_quantity_purchases().items
        self.assertEqual(item.suggested_quantity, ExactValue("0.5"))
        self.assertNotIn("bekannte Stückbewegungen", item.suggestion_basis)

    def test_opening_with_other_quantity_than_the_report_stays_a_movement(self, _link):
        self._cash_purchase("kauf-november", date(2026, 11, 2), "-25", self.basf)
        self._reports()
        self._opening(date(2026, 12, 1), "0.2")
        (item,) = self.workflow.list_unknown_quantity_purchases().items
        self.assertEqual(item.suggested_quantity, ExactValue("0.3"))

    def test_purchase_already_booked_as_delivery_is_not_offered_and_cannot_be_entered(self, _link):
        self._cash_purchase("kauf-november", date(2026, 11, 2), "-25", self.basf)
        self._reports()
        self._stock("lieferung", date(2026, 11, 16), "0.5")
        listing = self.workflow.list_unknown_quantity_purchases()
        self.assertEqual((listing.items, listing.delivered_event_ids), ((), ("kauf-november",)))
        with self.assertRaises(ApplicationError) as raised:
            self.workflow.resolve_unknown_quantities(ResolveUnknownQuantities(
                (UnknownQuantityEntry("kauf-november", ExactValue("0.5")),), listing.data_revision))
        self.assertIn("bereits als Einlieferung gebucht", raised.exception.message)

    def test_earlier_or_partial_delivery_does_not_hide_the_purchase(self, _link):
        self._cash_purchase("kauf-november", date(2026, 11, 2), "-25", self.basf)
        self._reports()
        self._stock("teil", date(2026, 11, 16), "0.2")
        (item,) = self.workflow.list_unknown_quantity_purchases().items
        self.assertEqual(item.suggested_quantity, ExactValue("0.3"))
        self._stock("davor", date(2026, 10, 15), "0.3")
        with self.store.transaction() as connection:
            connection.execute("UPDATE positions SET effective_date='2026-10-20' WHERE position_id='teil-q'")
        self.assertEqual(self.workflow.list_unknown_quantity_purchases().delivered_event_ids, (),
                         "Einlieferungen vor dem Kauftag gehören nicht zum Kauf")

    def test_purchase_with_settled_quantity_or_positive_amount_is_not_open(self, _link):
        self._cash_purchase("gutschrift", date(2026, 11, 2), "25", self.basf)
        self._cash_purchase("mit-stueck", date(2026, 11, 3), "-25", self.basf)
        self.store.save_event(PersistedEventInput(
            EventInput("stueck", "BUY", date(2026, 11, 3)),
            (PositionInput("stueck-q", self.depot.account_id, date(2026, 11, 3), instrument_id=self.basf, quantity=ExactValue("0.5")),)))
        with self.store.transaction() as connection:
            connection.execute("UPDATE positions SET event_id='mit-stueck' WHERE position_id='stueck-q'")
            connection.execute("DELETE FROM events WHERE event_id='stueck'")
        self.assertEqual(self.workflow.list_unknown_quantity_purchases().items, ())


if __name__ == "__main__":
    unittest.main()
