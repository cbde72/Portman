"""V10-164 Schritt 2: ING-Girokontoauszug (Parser 0.14.0) bucht tatsächliche Kontobewegungen; Wiederimport doppelt nicht."""
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, ConflictDecision, DocumentUpload, ExecuteRollback, ImportStart, InstrumentInput,
    OpeningBalanceInput, RollbackSelection, Search,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

STATEMENT = """Girokonto Nummer 1234567890
Kontoauszug Juni 2026
Buchung Buchung / Verwendungszweck Betrag (EUR)
Valuta
01.06.2026 Wertpapierkauf -50,00
03.06.2026 WP-ABRECHNUNG 0400000000001 Kauf ISIN DE000BASF111
BASF SE NA O.N.
05.06.2026 Lastschrift Muster Stadtwerke -37,00
05.06.2026 ABSCHLAG JUNI 2026, 7010400200000 37,00
10.06.2026 Gutschrift Muster Arbeitgeber 1.200,00
10.06.2026 GEHALT JUNI
Datum 30.06.2026
Auszugsnummer 6
Alter Saldo 1.000,00 Euro
Neuer Saldo 2.113,00 Euro
IBAN DE00 1234 5678 9012 3456 78
BIC INGDDEFFXXX
Seite 1 von 1
ING-DiBa AG"""

BUY = """ING-DiBa
Wertpapierabrechnung Kauf
Ordernummer 123.456
Direkt-Depot Nr.: 1234567890
ISIN (WKN) DE000BASF111 (BASF11)
Wertpapierbezeichnung BASF SE
Nominale Stück 1,00
Kurs EUR 50,00
Ausführungstag / -zeit 01.06.2026 um 11:22:33
Kurswert EUR 50,00
Endbetrag zu Ihren Lasten EUR 50,00
Abrechnungs-IBAN DE00 1234 5678 9012 3456 78
Valuta 03.06.2026"""

SALE = """ING-DiBa
Wertpapierabrechnung Verkauf
Ordernummer 123.457
Direkt-Depot Nr.: 1234567890
ISIN (WKN) DE000BASF111 (BASF11)
Wertpapierbezeichnung BASF SE
Nominale Stück 1,00
Kurs EUR 60,00
Ausführungstag / -zeit 20.06.2026 um 11:22:33
Kurswert EUR 60,00
Endbetrag zu Ihren Gunsten EUR 60,00
Abrechnungs-IBAN DE00 1234 5678 9012 3456 78
Valuta 22.06.2026"""

DIVIDEND_STATEMENT = STATEMENT.replace(
    "10.06.2026 Gutschrift Muster Arbeitgeber 1.200,00\n10.06.2026 GEHALT JUNI",
    "10.06.2026 Zins/Dividende WP 1.200,00\n08.06.2026 Zins/Dividende ISIN DE000BASF111 BASF SE")

DIVIDEND = """ING-DiBa
Dividendengutschrift
Direkt-Depot Nr.: 1234567890
ISIN (WKN) DE000BASF111 (BASF11)
Wertpapierbezeichnung BASF SE
Nominale 2,00 Stück
Ex-Tag 05.06.2026
Zahltag 08.06.2026
Zins-/Dividendensatz 600,0000 EUR
Brutto EUR 1.200,00
KapSt-pflichtiger Kapitalertrag 1.200,00 EUR
Gesamtbetrag zu Ihren Gunsten EUR 1.200,00
Abrechnungs-IBAN DE00 1234 5678 9012 3456 78
Valuta 08.06.2026"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class IngStatementImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput(
            "ING Giro", "cash", "checking", "ING", "EUR",
            identifiers=(AccountIdentifier("iban", "ing", "DE00123456789012345678"),)), None)
        # Eröffnungsbestand = alter Saldo des Auszugs; erst damit ist der Kontostand bekannt und der Endsaldo prüfbar.
        self.store.record_opening(OpeningBalanceInput("ing-giro-opening", self.giro.account_id, date(2026, 5, 31), "EUR", ExactValue("1000")))
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self, name, text=STATEMENT):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        return job, self.workflow.get_import_preview(job.import_id), self.workflow.get_import_review_state(job.import_id)

    def test_statement_rows_are_created_once_and_reimport_links_instead_of_duplicating(self, _link):
        job, preview, review = self._import("ing-giro-2026-06.pdf")
        rows = [item for item in preview.items if item.kind == "CASH_BOOKING"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(item.handler_id == "girokontoauszug" for item in rows))
        self.assertTrue(all(item.movements[0].account_id == self.giro.account_id and item.movements[0].status == "ACTUAL" for item in rows))
        self.assertEqual({state.automatic_action for state in review.items}, {"create"})
        self.assertTrue(review.commit_ready)
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-1"))
        self.assertEqual(len(report.created_event_ids), 3)
        # 1.000 - 50 - 37 + 1.200 = neuer Saldo laut Auszug; ein Wiederimport darf ihn nicht verändern.
        self.assertEqual(self._balance(), Decimal("2113.00"))

        job, preview, review = self._import("ing-giro-2026-06-kopie.pdf")
        self.assertEqual({state.automatic_action for state in review.items}, {"link"})
        again = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-2"))
        self.assertEqual(again.created_event_ids, ())
        self.assertEqual(len(again.linked_event_ids), 3)
        self.assertEqual(self._balance(), Decimal("2113.00"))
        closing = {check.status for item in preview.items for check in item.balance_checks if check.balance_type == "closing"}
        self.assertEqual(closing, {"matched"})

    def _balance(self):
        line = next(line for line in self.workflow.get_overview(date(2026, 6, 30), (self.giro.account_id,)).lines if line.instrument_id is None)
        return Decimal(line.value.text)

    def _depot(self):
        depot = self.store.save_account(AccountInput("ING Depot", "position", "depot", "ING", reference_account_id=self.giro.account_id,
                                                     identifiers=(AccountIdentifier("depot_number", "ing", "1234567890"),)), None)
        instrument = self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None)
        return depot, instrument

    def _quantity(self, depot, instrument):
        """Gebuchte Stückbewegungen im Depot (Bestand selbst bleibt ohne Anfangsbestand/Report unbekannt)."""
        page = self.store.search_transactions(Search(account_ids=(depot.account_id,), limit=50))
        return [(item.kind, item.quantity.text if item.quantity else None, item.amount.text if item.amount else None)
                for item in page.items if item.quantity_instrument_id == instrument.instrument_id]

    def test_ing_purchase_note_completes_the_statement_booking_without_second_cash_movement(self, _link):
        """V10-138: Abrechnung (Geld nur erwartet) wird Zweitbeleg der Auszugsbuchung und bringt die Stückbewegung."""
        depot, instrument = self._depot()
        job, preview, _review = self._import("ing-giro-2026-06.pdf")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-first"))
        job, preview, review = self._import("ing-kauf.pdf", BUY)
        buy = next(item for item in preview.items if item.kind == "BUY")
        self.assertEqual(buy.disposition, "complement", (buy.missing_codes, [c.message for c in buy.conflicts]))
        state = next(value for value in review.items if value.candidate_id == buy.candidate_id)
        self.assertEqual(state.automatic_action, "link")
        self.assertTrue(review.commit_ready)
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-kauf-link"))
        self.assertEqual(report.created_event_ids, ())
        self.assertEqual(len(report.linked_event_ids), 1)
        self.assertEqual(self._balance(), Decimal("2113.00"))
        # Aus der Auszugsbuchung wird ein Kauf: −50 EUR auf dem Verrechnungskonto und 1 Stück im Depot, ein Vorgang.
        self.assertEqual(self._quantity(depot, instrument), [("BUY", "1", "-50")])

    def _lots(self, depot):
        connection = self.store.connect()
        try:
            return [tuple(row) for row in connection.execute(
                "SELECT original_quantity_decimal,acquired_on,original_cost_decimal,cost_currency,fee_decimal FROM acquisition_lots "
                "WHERE account_id=?", (depot.account_id,))]
        finally:
            connection.close()

    def test_linked_fee_free_ing_purchase_creates_acquisition_lot_with_known_cost(self, _link):
        """Befund 24. November 2026: ING-Kauf als Zweitbeleg legt eine Tranche an (Kurswert = Endbetrag = Belastung → keine Gebühr)."""
        depot, _instrument = self._depot()
        job, preview, _review = self._import("ing-giro-2026-06.pdf")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-first"))
        job, preview, _review = self._import("ing-kauf.pdf", BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-kauf-link"))
        self.assertEqual(self._lots(depot), [("1", "2026-06-01", "50", "EUR", "0")])

    def test_parked_ing_purchase_with_provision_gets_lot_including_fee_when_statement_arrives(self, _link):
        """Offener Kaufbeleg mit Provision, später dem Auszug zugeordnet: Einstand = Belastung inkl. Provision."""
        depot, _instrument = self._depot()
        text = (BUY.replace("Kurswert EUR 50,00", "Kurswert EUR 50,00\nProvision EUR 1,50")
                .replace("Endbetrag zu Ihren Lasten EUR 50,00", "Endbetrag zu Ihren Lasten EUR 51,50"))
        job, preview, _review = self._import("ing-kauf-provision.pdf", text)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-kauf-park"))
        statement = (STATEMENT.replace("Wertpapierkauf -50,00", "Wertpapierkauf -51,50")
                     .replace("Neuer Saldo 2.113,00", "Neuer Saldo 2.111,50"))
        job, preview, _review = self._import("ing-giro-2026-06.pdf", statement)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-provision"))
        self.assertEqual(self._lots(depot), [("1", "2026-06-01", "51.5", "EUR", "1.5")])

    def test_ing_purchase_with_unexplained_difference_keeps_cost_unknown(self, _link):
        """Ohne Gebührenangabe und mit abweichendem Kurswert bleibt der Einstand unbekannt (nicht 0)."""
        depot, _instrument = self._depot()
        text = BUY.replace("Kurswert EUR 50,00\n", "")
        job, preview, _review = self._import("ing-kauf-ohne-kurswert.pdf", text)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-kauf-park"))
        job, preview, _review = self._import("ing-giro-2026-06.pdf")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-later"))
        self.assertEqual(self._lots(depot), [("1", "2026-06-01", None, None, None)])

    def test_ing_purchase_note_with_derived_fee_warning_is_offered_for_explicit_link_only(self, _link):
        """Parserwarnung „Endbetrag weicht vom Kurswert ab“: Treffer wird angeboten, aber nicht automatisch verknüpft."""
        self._depot()
        job, preview, _review = self._import("ing-giro-2026-06.pdf")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-first"))
        text = BUY.replace("Kurs EUR 50,00", "Kurs EUR 49,00").replace("Kurswert EUR 50,00", "Kurswert EUR 49,00")
        job, preview, review = self._import("ing-kauf-entgelt.pdf", text)
        buy = next(item for item in preview.items if item.kind == "BUY")
        self.assertIn("ING_ENTGELT_UEBERNOMMEN", [warning.code for warning in buy.warnings])
        state = next(value for value in review.items if value.candidate_id == buy.candidate_id)
        self.assertIsNone(state.automatic_action)
        self.assertIn("link", state.allowed_actions)
        self.assertNotIn("create", state.allowed_actions)
        from portman_v10.web.server import create_app
        html = create_app(self.workflow, profile="test-web").test_client().get(
            f"/jobs/{job.job_id}", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn("passende Kontobuchung gefunden; wegen des Hinweises nicht automatisch", html)
        self.assertIn('value="link"', html)

    def test_ing_purchase_note_without_statement_booking_is_not_booked(self, _link):
        """Ohne tatsächliche Kontobuchung keine Geld- oder Stückbuchung aus der Abrechnung allein."""
        depot, instrument = self._depot()
        job, preview, review = self._import("ing-kauf.pdf", BUY)
        buy = next(item for item in preview.items if item.kind == "BUY")
        self.assertIn("CASH_EXPECTED_ONLY", buy.missing_codes)
        state = next(value for value in review.items if value.candidate_id == buy.candidate_id)
        self.assertNotIn("create", state.allowed_actions)
        # V10-117: ohne Kontobuchung wird der Beleg offen abgelegt und später der Auszugsbuchung zugeordnet.
        self.assertEqual(state.automatic_action, "park")
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-kauf-park"))
        self.assertEqual((report.created_event_ids, len(report.parked_assignment_ids)), ((), 1))
        self.assertEqual(self._quantity(depot, instrument), [])

    def test_parked_purchase_note_is_not_assigned_to_same_amount_cash_withdrawal(self, _link):
        """Prüfbefund 24. November 2026: gleich hohe Bargeldauszahlung im Datumsfenster ist kein Wertpapierkauf."""
        depot, instrument = self._depot()
        job, preview, _review = self._import("ing-kauf.pdf", BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-kauf-park"))
        cash_only = STATEMENT.replace(
            "01.06.2026 Wertpapierkauf -50,00\n03.06.2026 WP-ABRECHNUNG 0400000000001 Kauf ISIN DE000BASF111\nBASF SE NA O.N.",
            "30.05.2026 Lastschrift Bargeldauszahlung VISA Card MUSTERBANK -50,00\n29.05.2026 NR XXXX 0000 MUSTERSTADT BARGELD")
        job, preview, _review = self._import("ing-giro-bargeld.pdf", cash_only)
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-bargeld"))
        self.assertEqual(len(report.created_event_ids), 3)
        self.assertEqual(self._quantity(depot, instrument), [])  # Kaufbeleg bleibt offen, keine Stückbuchung

    def test_parked_purchase_note_is_not_assigned_to_supermarket_or_depot_fee_n2(self, _link):
        """Prüfbefund N2: „Kaufland“ und „Depotgebühr“ sind kein Wertpapiergeschäft (nur ganze Wörter zählen)."""
        depot, instrument = self._depot()
        job, preview, _review = self._import("ing-kauf.pdf", BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-kauf-park"))
        for index, text in enumerate(("30.05.2026 Lastschrift Kaufland Musterstadt -50,00\n29.05.2026 KAUFLAND FILIALE 0001",
                                      "30.05.2026 Lastschrift Depotgebühr -50,00\n29.05.2026 ENTGELT 2026")):
            with self.subTest(text=text.split("\n")[0]):
                statement = STATEMENT.replace(
                    "01.06.2026 Wertpapierkauf -50,00\n03.06.2026 WP-ABRECHNUNG 0400000000001 Kauf ISIN DE000BASF111\nBASF SE NA O.N.",
                    text)
                job, preview, _review = self._import(f"ing-giro-n2-{index}.pdf", statement)
                self.workflow.commit_import(CommitImport(job.import_id, preview.revision, f"ing-giro-n2-{index}"))
                self.assertEqual(self._quantity(depot, instrument), [])  # Kaufbeleg bleibt offen

    def test_ing_dividend_note_completes_the_statement_dividend_row(self, _link):
        """V10-138: Dividendengutschrift wird Zweitbeleg der Auszugszeile „Zins/Dividende … ISIN …“, keine zweite Gutschrift."""
        self._depot()
        job, preview, _review = self._import("ing-giro-2026-06.pdf", DIVIDEND_STATEMENT)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-dividend"))
        job, preview, review = self._import("ing-dividende.pdf", DIVIDEND)
        dividend = next(item for item in preview.items if item.kind == "DIVIDEND")
        state = next(value for value in review.items if value.candidate_id == dividend.candidate_id)
        self.assertEqual((dividend.disposition, state.automatic_action), ("complement", "link"),
                         (dividend.missing_codes, [warning.code for warning in dividend.warnings], [c.message for c in dividend.conflicts]))
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-dividende-link"))
        self.assertEqual((report.created_event_ids, len(report.linked_event_ids)), ((), 1))
        self.assertEqual(self._balance(), Decimal("2113.00"))

    def test_relinking_dividend_note_with_other_value_date_keeps_one_cash_position(self, _link):
        """Nutzerbefund 24.12.2026: Der Beleg nennt die Valuta (08.06.), der Auszug den Buchungstag (10.06.). Wird der Beleg
        ein zweites Mal mit der schon als Dividende geführten Buchung verknüpft, entsteht keine zweite Geldposition."""
        self._depot()
        job, preview, _review = self._import("ing-giro-2026-06.pdf", DIVIDEND_STATEMENT)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "statement"))
        note, preview, _review = self._import("dividende.pdf", DIVIDEND)
        event_id, = self.workflow.commit_import(CommitImport(note.import_id, preview.revision, "dividend")).linked_event_ids
        balance = self._balance()
        document_id = next(value for value in preview.documents).document_id
        again = self.workflow.wait(self.workflow.start_import(ImportStart((document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(again.import_id)
        item = next(value for value in preview.items if value.kind == "DIVIDEND")
        self.workflow.resolve_import_item(again.import_id, ConflictDecision(
            item.candidate_id, "link", target_id=event_id, candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(again.import_id, self.workflow.get_import_preview(again.import_id).revision, "again"))
        event = self.store.load_event(event_id)
        self.assertEqual([(value.amount.text, value.effective_date) for value in event.positions if value.amount is not None],
                         [("1200", date(2026, 6, 10))])
        self.assertEqual((event.event.booking_date, event.event.value_date), (date(2026, 6, 10), date(2026, 6, 8)))
        self.assertEqual(self._balance(), balance)
        plan = self.workflow.preview_rollback(RollbackSelection((again.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "again-zurueck"))
        self.assertEqual(len(self.store.load_event(event_id).positions), 1)
        self.assertEqual(self._balance(), balance)

    def test_ing_sale_as_second_evidence_consumes_lot_fifo_and_rollback_restores_it(self, _link):
        """Prüfbefund H1 (25. November 2026): Verkauf als Zweitbeleg der Auszugsbuchung verbraucht die Tranche."""
        from portman_v10.application.contracts import ConflictDecision, ExecuteRollback, RollbackSelection
        depot, instrument = self._depot()
        statement = (STATEMENT.replace("Wertpapierkauf -50,00", "Wertpapierkauf -100,00")
                     .replace("Neuer Saldo 2.113,00", "Neuer Saldo 2.123,00")
                     .replace("10.06.2026 Gutschrift Muster Arbeitgeber 1.200,00\n10.06.2026 GEHALT JUNI",
                              "10.06.2026 Gutschrift Muster Arbeitgeber 1.200,00\n10.06.2026 GEHALT JUNI\n"
                              "22.06.2026 Wertpapierverkauf 60,00\n22.06.2026 WP-ABRECHNUNG 0400000000002 Verkauf ISIN DE000BASF111\n"
                              "BASF SE NA O.N."))
        job, preview, _review = self._import("ing-giro-verkauf.pdf", statement)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "giro"))
        buy = (BUY.replace("Nominale Stück 1,00", "Nominale Stück 2,00").replace("Kurswert EUR 50,00", "Kurswert EUR 100,00")
               .replace("Endbetrag zu Ihren Lasten EUR 50,00", "Endbetrag zu Ihren Lasten EUR 100,00"))
        job, preview, _review = self._import("ing-kauf-2.pdf", buy)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "kauf"))
        job, preview, _review = self._import("ing-verkauf.pdf", SALE)
        sale = preview.items[0]
        target = next(conflict.related_event_id for conflict in sale.conflicts if conflict.related_event_id)
        preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(
            sale.candidate_id, "link", target_id=target, candidate_revision=sale.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "verkauf"))

        def state():
            connection = self.store.connect()
            try:
                consumed = connection.execute("SELECT group_concat(quantity_decimal) FROM lot_quantity_consumptions").fetchone()[0]
                basis = self.store._fifo_cost_basis(connection, depot.account_id, instrument.instrument_id, date(2026, 6, 30))
                return consumed, SQLiteStore._rational_decimal_text(basis[0]), basis[2]
            finally:
                connection.close()
        consumed, cost, status = state()
        self.assertEqual(consumed, "1")
        self.assertEqual((cost, status), ("50", "known"))
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "verkauf-zurueck"))
        consumed, cost, _status = state()
        self.assertEqual((consumed, cost), (None, "100"))

    def test_joint_depot_dividend_with_tax_per_holder_and_footnote_amount_is_linked(self, _link):
        """Neuaufbau 25. November 2026: Kapitalertragsteuer und Soli je Inhaber (3,51/3,50) sind kein Widerspruch;
        die Auszugszeile trägt eine Fußnotenziffer am Betrag („20,641“ = 20,64 mit Fußnote 1)."""
        self._depot()
        statement = (DIVIDEND_STATEMENT.replace("Zins/Dividende WP 1.200,00", "Zins/Dividende WP 20,641")
                     .replace("Neuer Saldo 2.113,00 Euro", "Neuer Saldo 933,64 Euro")
                     .replace("Seite 1 von 1", "1Steuerfreier Betrag laut Beleg\nSeite 1 von 1"))
        job, preview, _review = self._import("ing-giro-fussnote.pdf", statement)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-fussnote"))
        dividend_text = (DIVIDEND.replace("Brutto EUR 1.200,00", "Brutto EUR 28,03")
                         .replace("KapSt-pflichtiger Kapitalertrag 1.200,00 EUR", "KapSt-pflichtiger Kapitalertrag 28,03 EUR\n"
                                  "Kapitalertragsteuer 25,00 % auf 14,02 EUR EUR 3,51\nSolidaritätszuschlag 5,50 % auf 3,51 EUR EUR 0,19\n"
                                  "Kapitalertragsteuer 25,00 % auf 14,01 EUR EUR 3,50\nSolidaritätszuschlag 5,50 % auf 3,50 EUR EUR 0,19")
                         .replace("Gesamtbetrag zu Ihren Gunsten EUR 1.200,00", "Gesamtbetrag zu Ihren Gunsten EUR 20,64")
                         .replace("Zins-/Dividendensatz 600,0000 EUR", "Zins-/Dividendensatz 14,0150 EUR"))
        job, preview, review = self._import("ing-dividende-gemeinschaft.pdf", dividend_text)
        dividend = next(item for item in preview.items if item.kind == "DIVIDEND")
        state = next(value for value in review.items if value.candidate_id == dividend.candidate_id)
        self.assertEqual(state.automatic_action, "link", (state.blocker_code, state.blocker_message, dividend.missing_codes))
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-dividende-gemeinschaft"))
        self.assertEqual(len(report.linked_event_ids), 1)
        connection = self.store.connect()
        try:
            taxes = sorted(tuple(row) for row in connection.execute(
                "SELECT component_subtype, amount_decimal FROM event_components WHERE event_id=? AND component_type='tax'",
                (report.linked_event_ids[0],)))
        finally:
            connection.close()
        self.assertEqual(taxes, [("CAPITAL_GAINS_TAX", "3.5"), ("CAPITAL_GAINS_TAX", "3.51"),
                                 ("SOLIDARITY_SURCHARGE", "0.19"), ("SOLIDARITY_SURCHARGE", "0.19")])
        # Prüfbefund M4: Derselbe Beleg erneut ergänzt nichts doppelt; nennt eine Fassung eine zusätzliche, gleich hohe
        # Steuerzeile, ist das ein Widerspruch, keine weitere Steuer (sonst stünde der Soli dreimal an der Buchung).
        from dataclasses import replace
        job, preview, _review = self._import("ing-dividende-gemeinschaft-kopie.pdf", dividend_text + "\n")
        copy = next(item for item in preview.items if item.kind == "DIVIDEND")
        tax = next(component for component in copy.components if component.category == "tax"
                   and component.kind == "SOLIDARITY_SURCHARGE")  # gespeichert: zweimal 0,19 – ein drittes Mal wäre doppelt
        connection = self.store.connect()
        try:
            connection.execute("BEGIN")
            self.store._link_complement(connection, copy, report.linked_event_ids[0], job.import_id, "2026-11-25T00:00:00")
            self.assertEqual(connection.execute("SELECT count(*) FROM event_components WHERE event_id=? AND component_type='tax'",
                                                (report.linked_event_ids[0],)).fetchone()[0], 4)
            with self.assertRaises(ApplicationError):
                self.store._link_complement(connection, replace(copy, components=(*copy.components, tax)),
                                            report.linked_event_ids[0], job.import_id, "2026-11-25T00:00:00")
        finally:
            connection.execute("ROLLBACK")
            connection.close()

    def test_ing_dividend_with_reinvestment_note_is_linked_only_on_explicit_decision(self, _link):
        """Hinweis „Wiederanlage“: keine Automatik, aber die ausdrückliche Verknüpfung ist möglich und bucht nichts doppelt."""
        from portman_v10.application.contracts import ConflictDecision

        self._depot()
        job, preview, _review = self._import("ing-giro-2026-06.pdf", DIVIDEND_STATEMENT)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-giro-dividend"))
        job, preview, review = self._import("ing-dividende-wiederanlage.pdf",
                                            DIVIDEND + "\nIhren Ertrag haben wir für Sie automatisch wieder angelegt.")
        dividend = next(item for item in preview.items if item.kind == "DIVIDEND")
        self.assertIn("ING_WIEDERANLAGE", [warning.code for warning in dividend.warnings])
        state = next(value for value in review.items if value.candidate_id == dividend.candidate_id)
        self.assertIsNone(state.automatic_action)
        self.assertIn("link", state.allowed_actions)
        target = next(conflict.related_event_id for conflict in dividend.conflicts if conflict.related_event_id)
        decided = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(dividend.candidate_id, "link", target_id=target, candidate_revision=dividend.revision),
            preview.revision)
        report = self.workflow.commit_import(CommitImport(job.import_id, decided.revision, "ing-dividende-explizit"))
        self.assertEqual((report.created_event_ids, len(report.linked_event_ids)), ((), 1))
        self.assertEqual(self._balance(), Decimal("2113.00"))
