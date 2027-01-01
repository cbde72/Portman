"""V10-500: Startsaldo am Tag der ersten Buchung und die Korrektur samt Ausgleichsbuchungen. Synthetische Daten."""
from datetime import date
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, CommitImport, DocumentUpload, ErrorCode, ImportStart, ManualCashBookingInput,
    OpeningBalanceInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

IBAN = "DE00000000000000000001"
STATEMENT = """Bank of Scotland
Lloyds Bank GmbH
Tagesgeld
Kontoinhaber: Erika Mustermann
Auszugsnummer: 1/2026
Datum: 31.12.2026
Kontonummer: 1234567890
IBAN: DE00 0000 0000 0000 0000 01
BIC: BOFSDEB1XXX
Buchungstag Wertstellung Beschreibung Soll Haben
01.12.2026 01.12.2026 Überweisung 100,00
Gesamtsummen in Euro: 100,00 0,00
Alter Saldo: 100,00
Neuer Saldo: 0,00
RECHNUNGSABSCHLUSS
"""
BASE = "http://127.0.0.1:8765"


class OpeningHistoryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.old = self.store.save_account(AccountInput(
            "Altkonto", "cash", "savings", "Bank of Scotland", "EUR",
            identifiers=(AccountIdentifier("iban", "Bank of Scotland", IBAN),)), None)
        self.target = self.store.save_account(AccountInput("Zielkonto", "cash", "checking", "Bank A", "EUR"), None)
        self.store.record_opening(OpeningBalanceInput("ziel", self.target.account_id, date(2026, 1, 1), "EUR", ExactValue("50")))
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)
        uploaded = self.workflow.upload_document(DocumentUpload("auszug.pdf", make_text_pdf(STATEMENT)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "auszug"))

    def _rows(self, sql, *args):
        connection = self.store.connect()
        try:
            return [tuple(row) for row in connection.execute(sql, args)]
        finally:
            connection.close()

    def _balance(self, account, day):
        connection = self.store.connect()
        try:
            return self.store._indexed_cash_balance(connection, account.account_id, "EUR", day)
        finally:
            connection.close()

    def _revision(self):
        return self._rows("SELECT data_revision FROM app_state")[0][0]

    def _make_old_state(self):
        """Stand vor V10-500: Eröffnung erst nach der ersten Buchung, Ausgleich durch Kontoauflösung und manuelle Buchung."""
        with self.store.transaction() as connection:
            opening, = connection.execute("SELECT position_id FROM opening_entries WHERE source_kind='report'").fetchone()
            connection.execute("UPDATE opening_entries SET effective_date='2026-12-02' WHERE position_id=?", (opening,))
            connection.execute("UPDATE positions SET effective_date='2026-12-02' WHERE position_id=?", (opening,))
            self.store._rebuild_balance_index(connection, self.store._bump_metadata_revision(connection))
        self.assertEqual(self._balance(self.old, date(2026, 12, 31)), "100")
        account = self.store.get_account(self.old.account_id)
        self.store.deactivate_account(account.account_id, account.revision, date(2026, 12, 31), self.target.account_id)
        for booking_id, amount in (("ausgleich", "-100"), ("echt", "7")):
            self.workflow.record_manual_cash_booking(ManualCashBookingInput(
                booking_id, self.target.account_id, date(2026, 12, 31), ExactValue(amount), "EUR", self._revision()))

    def test_new_statement_counts_the_booking_on_its_opening_day(self):
        self.assertEqual(self._rows("SELECT opening_date FROM report_section_balances"), [("2026-12-01",)], "Angabe bleibt wie gedruckt")
        self.assertEqual(self._balance(self.old, date(2026, 12, 1)), "0")
        self.assertIsNone(self.workflow.preview_opening_correction())
        with self.assertRaises(ApplicationError) as raised:
            self.workflow.apply_opening_correction((), self._revision())
        self.assertEqual(raised.exception.code, ErrorCode.NOT_FOUND)

    def test_preview_changes_nothing_and_correction_removes_all_compensations_at_once(self):
        self._make_old_state()
        before = self._rows("SELECT * FROM balance_index ORDER BY account_id,asset_key,as_of"), self._revision()
        plain = self.workflow.preview_opening_correction()
        self.assertEqual({item.account_id: (item.balance_before, item.balance_after) for item in plain.accounts},
                         {self.old.account_id: ("0", "0"), self.target.account_id: ("57", "-43")})
        plan = self.workflow.preview_opening_correction(("ausgleich",))
        self.assertEqual({item.account_id: item.balance_after for item in plan.accounts},
                         {self.old.account_id: "0", self.target.account_id: "57"})
        self.assertEqual((len(plan.closings), {item.entry_id: item.selected for item in plan.manual_bookings}, plan.remaining_gaps),
                         (1, {"ausgleich": True, "echt": False}, ()))
        self.assertEqual((self._rows("SELECT * FROM balance_index ORDER BY account_id,asset_key,as_of"), self._revision()), before)
        with self.assertRaises(ApplicationError) as raised:
            self.workflow.apply_opening_correction(("ausgleich",), plan.data_revision - 1)
        self.assertEqual(raised.exception.code, ErrorCode.STALE_REVISION)
        self.workflow.apply_opening_correction(("ausgleich",), plan.data_revision)
        self.assertEqual([self._balance(self.old, date(2026, 12, day)) for day in (1, 2, 31)], ["0", "0", "0"])
        self.assertEqual(self._balance(self.target, date(2026, 12, 31)), "57")
        self.assertEqual(self._rows("SELECT event_id FROM events WHERE event_id LIKE 'closing-%' OR event_id='manual-cash-ausgleich'"), [])
        self.assertEqual(self._rows("PRAGMA foreign_key_check"), [])
        self.assertEqual({row[0] for row in self._rows("SELECT DISTINCT data_revision FROM balance_index")}, {self._revision()})
        self.assertEqual(len(self._rows("SELECT 1 FROM manual_change_log WHERE entity_type='account_closing' AND operation='delete'")), 1)
        self.assertIsNone(self.workflow.preview_opening_correction())

    def test_import_keeps_an_old_opening_until_it_is_corrected(self):
        """Ohne Korrektur bliebe sonst der Ausgleich stehen und der heutige Stand wäre falsch."""
        self._make_old_state()
        with self.store.transaction() as connection:
            changed = self.store._refresh_report_openings(connection, {(self.old.account_id, "EUR")}, "2027-01-01T00:00:00+01:00")
        self.assertEqual(changed, set())
        self.assertIsNotNone(self.workflow.preview_opening_correction())

    def test_real_closing_balance_keeps_its_transfer(self):
        self._make_old_state()
        with self.store.transaction() as connection:
            # Nach der Korrektur bliebe ein echter Rest: Die Auflösung ist dann nicht grundlos und bleibt zur Klärung stehen.
            connection.execute("UPDATE positions SET amount_decimal='-60' WHERE position_id IN (SELECT p.position_id FROM positions p "
                               "JOIN event_documents d ON d.event_id=p.event_id WHERE p.account_id=? AND p.amount_decimal='-100')",
                               (self.old.account_id,))
            self.store._rebuild_balance_index(connection, self.store._bump_metadata_revision(connection))
        self.assertEqual(self.workflow.preview_opening_correction().closings, ())

    def test_manual_booking_of_another_account_is_refused(self):
        self._make_old_state()
        with self.assertRaises(ApplicationError) as raised:
            self.workflow.apply_opening_correction(("fremd",), self._revision())
        self.assertEqual(raised.exception.code, ErrorCode.NOT_FOUND)
        self.assertEqual(len(self._rows("SELECT 1 FROM events WHERE event_id LIKE 'closing-%'")), 2, "Nichts gespeichert")

    def test_page_needs_confirmation(self):
        self._make_old_state()
        client = create_app(self.workflow, profile="test-web").test_client()
        url = "/neu/import/startsaldo"
        page = unescape(client.get(url + "?buchung=ausgleich", base_url=BASE).get_data(as_text=True))
        for text in ("Startsaldo berichtigen", "01.12.2026 (bisher 02.12.2026)", "Umbuchungen, die entfallen", "57,00 €"):
            self.assertIn(text, page)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)
        form = {"_csrf_token": token, "buchung": "ausgleich", "expected_data_revision": str(self._revision())}
        post = lambda data: client.post(url, data=data, base_url=BASE, headers={"Origin": BASE})
        self.assertEqual(post(form).status_code, 400)
        self.assertEqual(self._balance(self.old, date(2026, 12, 2)), "100", "Ohne Bestätigung unverändert")
        self.assertEqual(post({**form, "bestaetigt": "ja", "expected_data_revision": "1"}).status_code, 409)
        self.assertEqual(post({**form, "bestaetigt": "ja"}).status_code, 303)
        self.assertEqual(self._balance(self.old, date(2026, 12, 2)), "0")
        self.assertIn("Kein Startsaldo ist zu berichtigen", client.get(url, base_url=BASE).get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
