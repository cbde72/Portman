"""V10-164 Schritt 2: ING-Girokontoauszug (Parser 0.14.0) bucht tatsächliche Kontobewegungen; Wiederimport doppelt nicht."""
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, InstrumentInput, OpeningBalanceInput, Search,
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
