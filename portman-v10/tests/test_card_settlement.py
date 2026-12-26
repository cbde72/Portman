"""V10-413: Kreditkarte ausgleichen mit erfundenen Daten. Die Kartennummer ist die öffentliche Mastercard-Testnummer."""
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application import household as core
from portman_v10.application.card_settlement import CardCredit, CardPayment, CardStatement, match_payments
from portman_v10.application.contracts import AccountIdentifier, AccountInput, ApplicationError, CommitImport, DocumentUpload, ImportStart
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE = "http://127.0.0.1:8765"
NUMBER = "5555555555554444"
HEAD = """Betrag in
EURKursBetrag Währung
Angabe des Unternehmens/Verwendungszweck
Datum
Buchung
Beleg-
datum
"""
FOOT = """Deutsche Bank AG
Credit Card Service
Frau
Erika Musterfrau
Musterweg 1
12345 Musterstadt
Miles & More Gold Credit Card (Kreditkarte)
Umsatzabrechnung
AbrechnungsdatumMiles & More ServicekartennummerFilial-/KundennummerKreditkartennummerSeite
{day} 2026111111111111111222/33333335555 5555 5555 44441/1
Kartenausgebende Bank: Deutsche Bank AG
"""
CREDIT_NOTE = "Ihr ausgewiesenes Guthaben wird mit den nächsten Zahlungsforderungen verrechnet.\n"
DEBIT_NOTE = "Der ausgewiesene Belastungsbetrag wird zu dem mit Ihnen vereinbarten Zahlungstermin eingezogen.\n"
FEBRUARY = HEAD + "-50,00MUSTERMARKT 0001, Musterstadt, DEU20.01.2026 19.01.2026\n+150,00ÜBERWEISUNG03.02.202602.02.2026\n+100,00Saldo\n" + CREDIT_NOTE + FOOT.format(day="03. Februar")
MARCH = (HEAD + "+100,00Saldoübertrag Vormonat03.02.2026\n-400,00MUSTERMARKT 0001, Musterstadt, DEU09.02.2026 07.02.2026\n"
         "+200,00ÜBERWEISUNG02.03.202601.03.2026\n-100,00Saldo\n" + DEBIT_NOTE + FOOT.format(day="03. März"))


class MatchTests(unittest.TestCase):
    def test_only_exact_and_unique_matches(self):
        def pay(key, day, amount):
            return CardPayment(key, "giro", "Giro", date(2026, 3, day), Decimal(amount))
        statements = [CardStatement("a", date(2026, 3, 3), Decimal("-100")), CardStatement("b", date(2026, 3, 4), Decimal("-70"))]
        credits = [CardCredit("c", date(2026, 3, 2), Decimal("200"))]
        proposals, rest = match_payments([pay("ueberweisung", 1, "200"), pay("einzug", 6, "100"), pay("cent", 7, "70.01")], credits, statements)
        self.assertEqual([(item.payment.event_id, item.kind) for item in proposals], [("ueberweisung", "link"), ("einzug", "book")])
        self.assertEqual([item.event_id for item in rest], ["cent"])
        proposals, rest = match_payments([pay("eins", 6, "100"), pay("zwei", 7, "100")], [], statements)
        self.assertEqual((proposals, len(rest)), ((), 2), "zwei gleiche Einzüge zu einer Abrechnung bleiben offen")
        proposals, rest = match_payments([pay("vorher", 2, "100")], [], statements)
        self.assertEqual((proposals, len(rest)), ((), 1), "Zahlung vor der Abrechnung")
        # Zwei mögliche Gutschriften: nicht verknüpfen und erst recht nicht zusätzlich buchen.
        double = [CardCredit("x", date(2026, 3, 6), Decimal("100")), CardCredit("y", date(2026, 3, 7), Decimal("100"))]
        self.assertEqual(match_payments([pay("einzug", 6, "100")], double, statements)[0], ())


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class CardSettlementTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.store = SQLiteStore(folder / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, folder)
        self.addCleanup(self.workflow.close)
        self.giro = self.workflow.save_account(AccountInput("Giro A", "cash", "checking", "Bank A", "EUR")).account_id
        self.card = self.workflow.save_account(AccountInput("Karte", "cash", "credit_card", "Miles & More", "EUR", identifiers=(
            AccountIdentifier("card_number", "miles & more", NUMBER),))).account_id
        self._book("vorher", "-20", "2026-01-05", f"Überweisung {NUMBER}")
        self._book("auftrag", "-200", "2026-03-01", f"Dauerauftrag Deutsche Bank AG {NUMBER}")
        self._book("einzug", "-100", "2026-03-06", "Lastschrift Deutsche Bank AG 5555 5555\n5555 4444 Einzug")
        self._book("fremd", "-100", "2026-03-06", "Lastschrift Deutsche Bank AG 5555555555550000")

    def _book(self, event_id, amount, day, text):
        with closing(self.store.connect()) as connection, connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES(?,'CASH_BOOKING',?,?,'complete',1)", (event_id, day, text))
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) VALUES(?,?,?,'EUR',?,?)",
                               (event_id, event_id, self.giro, amount, day))

    def _import(self, name, text):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, f"commit-{name}"))
        return job.import_id

    def _card_balance(self, day=date(2026, 12, 31)):
        line, = self.workflow.get_overview(day, (self.card,)).lines
        return Decimal(line.value.text)

    def test_settle_and_undo(self, _link):
        self._import("februar.pdf", FEBRUARY)
        self._import("maerz.pdf", MARCH)
        self.assertEqual(self._card_balance(), Decimal(-100), "Kartenstand wie auf der Abrechnung")
        plan = self.workflow.get_card_settlement(self.card)
        self.assertEqual([(item.payment.event_id, item.kind) for item in plan.proposals], [("auftrag", "link"), ("einzug", "book")])
        self.assertEqual((plan.earlier, plan.unmatched, plan.open_statements, plan.balance_after), (1, (), (), Decimal(0)))
        chosen = tuple(item.payment.event_id for item in plan.proposals)
        with self.assertRaises(ApplicationError):
            self.workflow.settle_card(self.card, chosen, plan.data_revision - 1)
        with self.assertRaises(ApplicationError):
            self.workflow.settle_card(self.card, ("einzug", "fremd"), plan.data_revision)
        self.assertEqual(self.workflow.get_card_settlement(self.card), plan, "abgelehnt heißt: nichts gebucht")
        self.assertEqual(self.workflow.settle_card(self.card, chosen, plan.data_revision), 2)
        self.assertEqual((self._card_balance(), self._card_balance(date(2026, 3, 5))), (Decimal(0), Decimal(-100)))
        after = self.workflow.get_card_settlement(self.card)
        self.assertEqual((after.proposals, len(after.settled), after.open_statements), ((), 2, ()))
        with self.assertRaises(ApplicationError):
            self.workflow.settle_card(self.card, ("einzug",), after.data_revision)
        for event_id in chosen:
            self.workflow.unsettle_card(self.card, event_id, self.workflow.get_card_settlement(self.card).data_revision)
        again = self.workflow.get_card_settlement(self.card)
        self.assertEqual((again.proposals, again.balance, self._card_balance()), (plan.proposals, plan.balance, Decimal(-100)))

    def test_household_counts_the_payment_once(self, _link):
        self._import("maerz.pdf", MARCH)
        self._book("rueck", "20", "2026-01-07", f"Retoure {NUMBER}")

        def category(event_id):
            return next(item.category for item in self.workflow.get_household_book().entries if item.event_id == event_id)
        self.workflow.save_household_settings(core.HouseholdSettings((self.giro, self.card), date(2026, 1, 1)))
        self.assertEqual((category("einzug"), category("fremd")), (core.TRANSFER, core.OPEN), "Kartennummer erkannt, fremde Nummer nicht")
        status, = self.workflow.get_household_book().cards
        self.assertEqual((status.payments, status.covered), (2, 2), "zurückgewiesene Zahlung zählt nicht als offen")
        plan = self.workflow.get_card_settlement(self.card)
        self.workflow.settle_card(self.card, tuple(item.payment.event_id for item in plan.proposals), plan.data_revision)
        self.assertEqual((category("einzug"), category("auftrag")), (core.TRANSFER, core.TRANSFER))
        self.workflow.save_household_settings(core.HouseholdSettings((self.giro,), date(2026, 1, 1)))
        self.assertEqual(category("einzug"), core.CARD, "ohne Kartenkonto bleibt die Zahlung die Ausgabe")

    def test_page(self, _link):
        self._import("maerz.pdf", MARCH)
        client = create_app(self.workflow, profile="test-web").test_client()
        url = f"/neu/kreditkarte/{self.card}"

        def get(address=url):
            response = client.get(address, base_url=BASE)
            self.assertEqual(response.status_code, 200)
            return response.get_data(as_text=True)

        def post(address, **data):
            with client.session_transaction(base_url=BASE) as session:
                token = session["v10_csrf_token"]
            return client.post(address, data={"_csrf_token": token, **data}, base_url=BASE, headers={"Origin": BASE}, follow_redirects=True).get_data(as_text=True)
        html = get()
        self.assertIn("Gutschrift buchen und verknüpfen", html)
        self.assertNotIn(NUMBER, html)
        self.assertIn(url, get(f"/accounts/{self.card}"))
        self.assertNotIn("/neu/kreditkarte/", get(f"/accounts/{self.giro}"))
        self.assertIn('id="hb-settle"', get("/neu/haushalt"))
        self.assertEqual(client.get(f"/neu/kreditkarte/{self.giro}", base_url=BASE).status_code, 404)
        revision = self.workflow.get_card_settlement(self.card).data_revision
        self.assertIn('class="alert"', post(url, zahlung="einzug", revision=revision - 1))
        self.assertIn('class="alert"', post(url, revision=revision), "nichts ausgewählt")
        html = post(url, zahlung=["einzug", "auftrag"], revision=revision)
        self.assertIn("2 Zahlungen ausgeglichen.", html)
        self.assertIn('id="cc-settled"', html)
        revision = self.workflow.get_card_settlement(self.card).data_revision
        self.assertIn("Zuordnung zurückgenommen.", post(url + "/zuruecknehmen", zahlung="einzug", revision=revision))


if __name__ == "__main__":
    unittest.main()
