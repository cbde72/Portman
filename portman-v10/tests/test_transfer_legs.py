"""Parserauftrag 4.42: comdirect-Depotausgang + ING-Übertrag-Eingang → ein Depotübertrag (Nutzerentscheidung 19.11.2026).

Synthetische Belege und Depotnummern; keine echten Daten.
"""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ExecuteRollback, ImportStart, InstrumentInput,
    RollbackSelection, SecurityDeliveryInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ISIN = "DE0007164600"
OTHER_ISIN = "DE0005785604"

ING = """Übertrag Eingang
nachstehende Wertpapiere haben wir Ihrem Depot gutgeschrieben:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
30,00 Stück 05.03.2024 1234567891SAP SE
Inhaber-Aktien o.N.
ISIN (WKN): DE0007164600 (716400)
Girosammelverwahrung
12,00 Stück 05.03.2024 1234567890Beispiel SE & Co. KGaA
Inhaber-Aktien o.N.
ISIN (WKN): DE0005785604 (578560)
Girosammelverwahrung
Direkt-Depot Nr.: 8000000001
Datum: 07.03.2024
ING-DiBa AG
"""

COMDIRECT = """comdirect bank
AUSGANG
VALUTA
04.03.24
DEPOTNR.:
123456789
Nachstehende Werte haben wir Ihrem Depot entnommen und auftragsgemäß
an den unten genannten Begünstigten übertragen.
Z.G. BLZ 50010517, NR 8000000001 , MUSTER
UNSERE AUFTRAGS-REFERENZ 1A2B3C4D5E6F7
NENNWERT WPKNR BEZEICHNUNG
STK 30 716460 SAP SE
DE0007164600 Inhaber-Aktien o.N.
"""


class TransferLegPairingTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.comdirect = self.store.save_account(AccountInput(
            "comdirect Depot", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "123456789"),)), None)
        self.ing = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING",
            identifiers=(AccountIdentifier("depot_number", "ing", "8000000001"),)), None)
        self.sap = self.store.save_instrument(InstrumentInput("SAP SE", "security", isin=ISIN), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)
        # Anker: Report 01.01.2024 mit 30 Stück im comdirect-Depot und 0 im ING-Depot; Einlieferung mit Kosten als Tranche.
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('anchor',?,'anchor.pdf','anchor.pdf','2024-01-01T00:00:00+00:00')", ("c" * 64,))
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) "
                               "VALUES('anchor-import','2024-01-01T00:00:00+00:00','committed',1)")
            for depot, quantity in ((self.comdirect, "0"), (self.ing, "0")):
                report_id = f"anchor-{depot.account_id}"
                connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                                   "VALUES(?,?,'anchor',?,'2023-12-31',1)", (report_id, report_id, depot.account_id))
                connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,evidence_ids_json) "
                                   "VALUES(?,?,'p0',?,'[]')", (report_id, self.sap.instrument_id, quantity))
                connection.execute("INSERT INTO depot_report_snapshot_sources(report_id,import_id) VALUES(?,'anchor-import')",
                                   (report_id,))
            revision = self.store._bump_metadata_revision(connection, refresh_index_revision=False)
            self.store._refresh_balance_index_assets(connection, {
                (depot.account_id, f"INSTRUMENT:{self.sap.instrument_id}", None, self.sap.instrument_id)
                for depot in (self.comdirect, self.ing)}, revision)
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "seed", "inbound", self.comdirect.account_id, self.sap.instrument_id, ExactValue("30"), date(2024, 1, 2),
            self._revision(), acquired_on=date(2020, 1, 2), acquisition_cost=ExactValue("3000"), cost_currency="EUR"))

    def _revision(self):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        finally:
            connection.close()

    def _import(self, text, name, request_id):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, request_id))
        return job.import_id, preview

    def _report(self, depot, as_of, quantity):
        """Vollständiger Report mit Quelle (wie aus einem übernommenen Finanzreport)."""
        report_id = f"report-{depot.account_id}-{as_of}"
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                               "VALUES(?,?,'anchor',?,?,1)", (report_id, report_id, depot.account_id, as_of))
            connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,evidence_ids_json) "
                               "VALUES(?,?,'p0',?,'[]')", (report_id, self.sap.instrument_id, quantity))
            connection.execute("INSERT INTO depot_report_snapshot_sources(report_id,import_id) VALUES(?,'anchor-import')", (report_id,))
            revision = self.store._bump_metadata_revision(connection, refresh_index_revision=False)
            self.store._refresh_balance_index_assets(connection, {
                (depot.account_id, f"INSTRUMENT:{self.sap.instrument_id}", None, self.sap.instrument_id)}, revision)

    def _quantity(self, account, day):
        line = next((line for line in self.store.get_overview(day, (account.account_id,)).lines
                     if line.instrument_id == self.sap.instrument_id), None)
        return line.value.text if line and line.value else None

    def test_legs_are_information_and_pair_into_one_transfer_with_lots(self):
        out_import, preview = self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self.assertEqual([item.review_status for item in preview.items], ["information"])
        self.assertEqual(self._quantity(self.comdirect, date(2024, 3, 10)), "30", "einzelne Seite bucht nichts")
        legs = self.workflow.list_transfer_legs(self.comdirect.account_id)
        self.assertEqual([(leg.direction, leg.isin, leg.quantity.text, leg.delivery_id) for leg in legs],
                         [("outbound", ISIN, "30", None)])
        self.assertEqual(legs[0].status_note, "Kein passender Gegenbeleg übernommen")

        _in_import, preview = self._import(ING, "ing-uebertrag.pdf", "ing-in")
        self.assertEqual({item.review_status for item in preview.items}, {"information"})
        self.assertEqual([value.code for item in preview.items for value in item.warnings], [], "kein Einseitig-Hinweis")
        legs = self.workflow.list_transfer_legs()
        paired = [leg for leg in legs if leg.delivery_id]
        self.assertEqual(len(paired), 2)
        self.assertEqual(len({leg.delivery_id for leg in paired}), 1)
        open_leg, = [leg for leg in legs if not leg.delivery_id]
        self.assertEqual(open_leg.isin, OTHER_ISIN)
        self.assertEqual(open_leg.status_note, "Kein passender Gegenbeleg übernommen")

        self.assertEqual(self._quantity(self.comdirect, date(2024, 3, 10)), "0")
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "30")
        delivery, = [item for item in self.workflow.list_security_deliveries(self.ing.account_id) if item.kind == "transfer"]
        self.assertEqual((delivery.effective_date, delivery.cost_basis_status), (date(2024, 3, 4), "known"))

        # Rücknahme des Ausgangsbelegs nimmt den erzeugten Übertrag mit zurück; die ING-Seite bleibt offen.
        plan = self.workflow.preview_rollback(RollbackSelection((out_import,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rb-out"))
        self.assertEqual(self._quantity(self.comdirect, date(2024, 3, 10)), "30")
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "0")
        self.assertEqual([item.kind for item in self.workflow.list_security_deliveries(self.ing.account_id)], [])
        self.assertTrue(all(leg.delivery_id is None for leg in self.workflow.list_transfer_legs()))
        self.assertEqual([leg.direction for leg in self.workflow.list_transfer_legs(self.comdirect.account_id)], [])

    def test_existing_manual_transfer_is_linked_not_booked_twice(self):
        manual = self.workflow.record_security_delivery(SecurityDeliveryInput(
            "manual-transfer", "transfer", self.comdirect.account_id, self.sap.instrument_id, ExactValue("30"),
            date(2024, 3, 5), self._revision(), destination_account_id=self.ing.account_id))
        self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        linked = {leg.delivery_id for leg in self.workflow.list_transfer_legs() if leg.isin == ISIN}
        self.assertEqual(linked, {manual.delivery_id})
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "30")
        self.assertEqual(len([item for item in self.workflow.list_security_deliveries() if item.kind == "transfer"]), 1)

    def test_without_counterpart_depot_leg_stays_open_with_reason(self):
        other = COMDIRECT.replace("DEPOTNR.:\n123456789", "DEPOTNR.:\n999999999")
        self._import(other, "cd-fremd.pdf", "cd-other")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        legs = [leg for leg in self.workflow.list_transfer_legs() if leg.isin == ISIN]
        self.assertTrue(all(leg.delivery_id is None for leg in legs))
        self.assertTrue(any("999999999" in (leg.status_note or "") for leg in legs))
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "0")

    def test_later_report_already_showing_the_outflow_does_not_block_the_transfer(self):
        """Prüfbefund 1: Der Finanzreport nach dem Ausgang enthält den Abgang bereits; der Übertrag wird trotzdem gebucht."""
        self._report(self.comdirect, "2024-03-31", "0")
        self._report(self.ing, "2024-03-31", "30")
        self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        self.assertEqual(len([leg for leg in self.workflow.list_transfer_legs() if leg.delivery_id]), 2)
        self.assertEqual(self._quantity(self.comdirect, date(2024, 3, 10)), "0")
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "30")
        self.assertEqual(self._quantity(self.comdirect, date(2024, 4, 1)), "0")

    def test_calculated_points_before_the_next_report_still_block_an_overdelivery(self):
        """Ein späterer Verkauf vor dem nächsten Report bleibt geschützt: der Übertrag würde den Bestand negativ machen."""
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "sold", "outbound", self.comdirect.account_id, self.sap.instrument_id, ExactValue("10"), date(2024, 3, 6),
            self._revision()))
        self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        legs = [leg for leg in self.workflow.list_transfer_legs() if leg.isin == ISIN]
        self.assertTrue(all(leg.delivery_id is None for leg in legs))
        self.assertTrue(all("übersteigt" in leg.status_note for leg in legs))

    def test_reimported_documents_do_not_book_a_second_transfer(self):
        """Prüfbefund 2: derselbe Beleg erneut übernommen ist eine Dublette, auch wenn das Depot genug Stücke hätte."""
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "more", "inbound", self.comdirect.account_id, self.sap.instrument_id, ExactValue("30"), date(2024, 1, 3),
            self._revision()))
        first_out, _ = self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        self._import(COMDIRECT, "cd-ausgang-kopie.pdf", "cd-out-2")
        self._import(ING, "ing-uebertrag-kopie.pdf", "ing-in-2")
        self.assertEqual(len([item for item in self.workflow.list_security_deliveries() if item.kind == "transfer"]), 1)
        self.assertEqual(self._quantity(self.comdirect, date(2024, 3, 10)), "30")
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "30")
        legs = [leg for leg in self.workflow.list_transfer_legs() if leg.isin == ISIN]
        self.assertEqual(sorted(leg.status_note or "verbunden" for leg in legs),
                         ["Dublette einer bereits übernommenen Belegseite; zählt nicht"] * 2 + ["verbunden"] * 2)

        # Rücknahme des ersten Ausgangs: die Kopie rückt nach und wird wieder gepaart – weiterhin genau ein Übertrag.
        plan = self.workflow.preview_rollback(RollbackSelection((first_out,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rb-first"))
        self.assertEqual(len([item for item in self.workflow.list_security_deliveries() if item.kind == "transfer"]), 1)
        self.assertEqual(self._quantity(self.comdirect, date(2024, 3, 10)), "30")
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "30")

    def test_named_counterpart_depot_must_match_the_other_side(self):
        """Prüfbefund A: comdirect nennt ein fremdes Zieldepot → kein Paar mit dem ING-Eingang trotz gleicher ISIN/Stückzahl."""
        self._import(COMDIRECT.replace("NR 8000000001", "NR 7000000009"), "cd-fremdziel.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        legs = [leg for leg in self.workflow.list_transfer_legs() if leg.isin == ISIN]
        self.assertTrue(all(leg.delivery_id is None for leg in legs))
        self.assertEqual(self._quantity(self.comdirect, date(2024, 3, 10)), "30")
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "0")

    def test_outflow_on_the_report_day_is_part_of_the_report(self):
        """Prüfbefund B: Report am Ausgangstag zeigt den Abgang schon; maßgeblich ist der Bestand am Vortag."""
        self._report(self.comdirect, "2024-03-04", "0")
        self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        self.assertEqual(len([leg for leg in self.workflow.list_transfer_legs() if leg.delivery_id]), 2)
        self.assertEqual(self._quantity(self.comdirect, date(2024, 3, 4)), "0")
        self.assertEqual(self._quantity(self.comdirect, date(2024, 3, 10)), "0")
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "30")
        delivery, = [item for item in self.workflow.list_security_deliveries(self.ing.account_id) if item.kind == "transfer"]
        self.assertEqual(delivery.cost_basis_status, "known")

    def test_rollback_preview_shows_transfer_impact_and_blocks_when_lots_are_used(self):
        """Prüfbefund D: Vorschau nennt die Bestandswirkung des mit entfernten Übertrags und sperrt bei weiterverwendeter Tranche."""
        out_import, _ = self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        plan = self.workflow.preview_rollback(RollbackSelection((out_import,)))
        impacts = {value.split("|")[0]: value.split("|")[2] for value in plan.balance_impacts
                   if value.split("|")[1] == f"INSTRUMENT:{self.sap.instrument_id}"}
        self.assertEqual(impacts, {self.comdirect.account_id: "-30", self.ing.account_id: "30"})
        self.assertEqual(plan.unresolved_dependencies, ())

        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "ing-out", "outbound", self.ing.account_id, self.sap.instrument_id, ExactValue("5"), date(2024, 4, 2),
            self._revision()))
        blocked = self.workflow.preview_rollback(RollbackSelection((out_import,)))
        self.assertTrue(any("Übertrag" in reason and "Tranche" in reason for reason in blocked.unresolved_dependencies), blocked.unresolved_dependencies)

    def test_delivery_before_a_later_lot_consumption_is_rejected(self):
        """Prüfbefund E (Nutzerentscheidung): spätere FIFO-Zuordnung vorhanden → Übertrag nicht gebucht, Seiten bleiben offen."""
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "more", "inbound", self.comdirect.account_id, self.sap.instrument_id, ExactValue("30"), date(2024, 1, 3),
            self._revision()))
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "later-out", "outbound", self.comdirect.account_id, self.sap.instrument_id, ExactValue("10"), date(2024, 3, 20),
            self._revision()))
        self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        legs = [leg for leg in self.workflow.list_transfer_legs() if leg.isin == ISIN]
        self.assertTrue(all(leg.delivery_id is None for leg in legs))
        self.assertTrue(all("FIFO" in leg.status_note for leg in legs), [leg.status_note for leg in legs])
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "0")

    def test_destination_report_between_outbound_and_inbound_blocks_auto_transfer(self):
        """Prüfbefund B3: Ausgang 04.03., Eingang 05.03., ING-Report 04.03. ohne die Stücke → nicht automatisch buchen."""
        self._report(self.ing, "2024-03-04", "0")
        self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        legs = [leg for leg in self.workflow.list_transfer_legs() if leg.isin == ISIN]
        self.assertTrue(all(leg.delivery_id is None for leg in legs))
        self.assertTrue(all("Finanzreport" in leg.status_note for leg in legs), [leg.status_note for leg in legs])
        self.assertEqual(self._quantity(self.comdirect, date(2024, 3, 10)), "30")

    def test_rollback_preview_blocks_when_source_lots_were_used_later(self):
        """Prüfbefund B4: nach dem Übertrag aus dem Quelldepot verbraucht → Rücknahme gesperrt, ohne Teilschritt."""
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "more", "inbound", self.comdirect.account_id, self.sap.instrument_id, ExactValue("10"), date(2024, 1, 3),
            self._revision(), acquired_on=date(2021, 1, 1), acquisition_cost=ExactValue("500"), cost_currency="EUR"))
        out_import, _ = self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        self.assertEqual(len([leg for leg in self.workflow.list_transfer_legs() if leg.delivery_id]), 2)
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "cd-later", "outbound", self.comdirect.account_id, self.sap.instrument_id, ExactValue("4"), date(2024, 4, 2),
            self._revision()))
        plan = self.workflow.preview_rollback(RollbackSelection((out_import,)))
        self.assertTrue(any("FIFO" in reason for reason in plan.unresolved_dependencies), plan.unresolved_dependencies)

    def test_rollback_check_ignores_consumptions_removed_in_the_same_rollback(self):
        """Prüfbefund B5: Verbrauch durch einen Vorgang derselben Rücknahme sperrt nicht."""
        from portman_v10.infrastructure.security_deliveries import removal_conflicts
        self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        delivery, = [item for item in self.workflow.list_security_deliveries() if item.kind == "transfer"]
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "ing-out", "outbound", self.ing.account_id, self.sap.instrument_id, ExactValue("5"), date(2024, 4, 2),
            self._revision()))
        connection = self.store.connect()
        try:
            self.assertTrue(removal_conflicts(connection, delivery.delivery_id))
            self.assertEqual(removal_conflicts(connection, delivery.delivery_id, ("delivery-ing-out",)), [])
        finally:
            connection.close()

    def test_rollback_check_accepts_large_same_batch_event_exclusions(self):
        """Gesamt-Rücknahmen mit vielen Events bleiben unter SQLite-Parameterlimits."""
        from portman_v10.infrastructure.security_deliveries import removal_conflicts
        self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        self._import(ING, "ing-uebertrag.pdf", "ing-in")
        delivery, = [item for item in self.workflow.list_security_deliveries() if item.kind == "transfer"]
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "ing-out", "outbound", self.ing.account_id, self.sap.instrument_id, ExactValue("5"), date(2024, 4, 2),
            self._revision()))
        excluded = tuple(f"unrelated-{index}" for index in range(1200)) + ("delivery-ing-out",)
        connection = self.store.connect()
        try:
            self.assertEqual(removal_conflicts(connection, delivery.delivery_id, excluded), [])
        finally:
            connection.close()

    def test_paired_transfer_carries_both_documents_and_rollback_is_audited(self):
        """Prüfbefund B6: Belegherkunft am Übertrag; Entfernen durch Rücknahme im Änderungsprotokoll."""
        out_import, out_preview = self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        _in_import, in_preview = self._import(ING, "ing-uebertrag.pdf", "ing-in")
        delivery, = [item for item in self.workflow.list_security_deliveries() if item.kind == "transfer"]
        detail = self.store.get_transaction(delivery.event_id)
        documents = {item.document_id for item in (*out_preview.items, *in_preview.items) if item.document_id}
        self.assertEqual(set(detail.source_document_ids), documents)
        plan = self.workflow.preview_rollback(RollbackSelection((out_import,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rb-audit"))
        audit = self.workflow.list_audit_changes(entity_type="security_delivery", entity_id=delivery.delivery_id)
        self.assertEqual(sorted(change.operation for change in audit.items), ["create", "delete"])

    def test_manual_release_also_holds_for_a_duplicate_leg(self):
        """Prüfbefund B8: nach manueller Rücknahme paart auch die Dublette nicht neu, wenn der Erstimport zurückgeht."""
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "more", "inbound", self.comdirect.account_id, self.sap.instrument_id, ExactValue("30"), date(2024, 1, 3),
            self._revision()))
        first_out, _ = self._import(COMDIRECT, "cd-ausgang.pdf", "cd-out")
        first_in, _ = self._import(ING, "ing-uebertrag.pdf", "ing-in")
        self._import(COMDIRECT, "cd-ausgang-kopie.pdf", "cd-out-2")
        self._import(ING, "ing-uebertrag-kopie.pdf", "ing-in-2")
        delivery, = [item for item in self.workflow.list_security_deliveries() if item.kind == "transfer"]
        self.workflow.delete_security_delivery(delivery.delivery_id, self._revision())
        plan = self.workflow.preview_rollback(RollbackSelection((first_out, first_in)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rb-first"))
        self.assertEqual([item for item in self.workflow.list_security_deliveries() if item.kind == "transfer"], [])
        self.assertEqual(self._quantity(self.ing, date(2024, 3, 10)), "0")

    def test_capital_action_on_lot_with_fractional_cost_keeps_the_fraction(self):
        """Prüfbefund B12: Split einer ganzen Tranche mit Bruchkosten (700/3 EUR) übernimmt den Bruch exakt."""
        from portman_v10.application.contracts import CapitalActionInput
        from portman_v10.domain.rational import RationalAmount
        with self.store.transaction() as connection:
            connection.execute("UPDATE acquisition_lots SET original_cost_decimal='1000' WHERE lot_id='delivery-seed:lot:0'")
        self._import(COMDIRECT.replace("STK 30", "STK 7"), "cd-teil.pdf", "cd-out")
        self._import(ING.replace("30,00 Stück", "7,00 Stück"), "ing-teil.pdf", "ing-in")
        self.store.apply_capital_action(CapitalActionInput(
            "split-ing", "split", date(2024, 5, 2), self.ing.account_id, self.sap.instrument_id, self.ing.account_id,
            self.sap.instrument_id, ExactValue("7"), ExactValue("14"), "2:1 Split", self._revision()))
        self.assertEqual(self._fifo(self.ing, date(2024, 5, 2)), (RationalAmount(700) / RationalAmount(3), "known"))

    def test_information_notice_shows_existing_instrument_without_booking(self):
        """Umtausch ist nur Information; ein vorhandenes Instrument wird angezeigt, ein fehlendes bleibt offen."""
        uploaded = self.workflow.upload_document(DocumentUpload("ing-umtausch.pdf", make_text_pdf(ING.replace("Übertrag Eingang", "Umtausch Eingang"))))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        by_isin = {dict(item.references)["security_isin"]: item for item in preview.items}
        self.assertEqual({item.review_status for item in preview.items}, {"information"})
        self.assertEqual(by_isin[ISIN].instrument_ids, (self.sap.instrument_id,))
        self.assertEqual(by_isin[OTHER_ISIN].instrument_ids, ())
        self.assertEqual(self.workflow.list_transfer_legs(), ())

    def _fifo(self, account, day):
        holding = next(item for item in self.store.get_depot_holdings(day, (account.account_id,)).items
                       if item.instrument_id == self.sap.instrument_id)
        return holding.fifo_cost_basis, holding.fifo_cost_status

    def test_partial_lot_with_non_terminating_cost_share_moves_exactly(self):
        """Nutzerentscheidung 20.11.2026: 7 von 30 Stück zu 1000 EUR → Kostenanteil 700/3 EUR exakt als Bruch."""
        from portman_v10.domain.rational import RationalAmount
        with self.store.transaction() as connection:
            connection.execute("UPDATE acquisition_lots SET original_cost_decimal='1000' WHERE lot_id='delivery-seed:lot:0'")
        self._import(COMDIRECT.replace("STK 30", "STK 7"), "cd-teil.pdf", "cd-out")
        self._import(ING.replace("30,00 Stück", "7,00 Stück"), "ing-teil.pdf", "ing-in")
        delivery, = [item for item in self.workflow.list_security_deliveries(self.ing.account_id) if item.kind == "transfer"]
        self.assertEqual(delivery.cost_basis_status, "known")
        day = date(2024, 3, 10)
        target, target_status = self._fifo(self.ing, day)
        source, source_status = self._fifo(self.comdirect, day)
        self.assertEqual((target_status, source_status), ("known", "known"))
        self.assertEqual(target, RationalAmount(700, 3))
        self.assertEqual(source, RationalAmount(2300, 3))
        self.assertEqual(target + source, RationalAmount(1000))
        # Weiterübertrag eines Teils der Bruchtranche bleibt exakt (Kosten der Teiltranche wieder anteilig).
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "back", "transfer", self.ing.account_id, self.sap.instrument_id, ExactValue("2"), date(2024, 3, 12),
            self._revision(), destination_account_id=self.comdirect.account_id))
        later = date(2024, 3, 13)
        self.assertEqual(self._fifo(self.ing, later)[0], RationalAmount(500, 3))
        self.assertEqual(self._fifo(self.comdirect, later)[0], RationalAmount(2500, 3))


if __name__ == "__main__":
    unittest.main()
