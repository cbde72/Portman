"""Nutzerwunsch 7. Dezember 2026: Beim Deaktivieren steht ein Geldkonto auf Saldo 0; der Restsaldo geht als Übertrag
auf ein eigenes Konto und bleibt in den Buchungen beider Konten festgehalten. Synthetische Daten."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountInput, ApplicationError, ErrorCode, OpeningBalanceInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.sqlite_store import SQLiteStore


class AccountClosingTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = SQLiteStore(Path(temporary.name) / "v10.sqlite")
        self.store.migrate()
        self.old = self._cash("Altkonto", "EUR")
        self.giro = self._cash("Giro", "EUR")
        self._opening("alt", self.old, "250.4", date(2026, 1, 2))
        self._opening("giro", self.giro, "1000", date(2026, 1, 2))

    def _cash(self, name, currency):
        return self.store.save_account(AccountInput(name, "cash", "checking", "Bank A", currency), None)

    def _opening(self, opening_id, account, amount, day):
        self.store.record_opening(OpeningBalanceInput(opening_id, account.account_id, day, currency=account.currency,
                                                      amount=ExactValue(amount)))

    def _query(self, sql, *args):
        connection = self.store.connect()
        try:
            return [tuple(row) for row in connection.execute(sql, args)]
        finally:
            connection.close()

    def _balance(self, account, day):
        rows = self._query("SELECT value_decimal FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? "
                           "ORDER BY as_of DESC LIMIT 1", account.account_id, f"CURRENCY:{account.currency}", day)
        return rows[0][0] if rows else None

    def _deactivate(self, account, *args):
        return self.store.deactivate_account(account.account_id, self.store.get_account(account.account_id).revision, *args)

    def test_rest_balance_is_transferred_and_recorded_in_both_accounts(self):
        closed = self._deactivate(self.old, date(2026, 3, 31), self.giro.account_id)
        self.assertFalse(closed.active)
        self.assertEqual(self._balance(self.old, "2026-03-31"), "0")
        self.assertEqual(self._balance(self.old, "2026-03-30"), "250.4")
        self.assertEqual(self._balance(self.giro, "2026-03-31"), "1250.4")
        rows = self._query("SELECT e.event_id,e.booking_date,e.original_text,p.account_id,p.amount_decimal,p.currency,c.linked_event_id "
                           "FROM events e JOIN positions p ON p.event_id=e.event_id JOIN cash_flow_classifications c "
                           "ON c.event_id=e.event_id AND c.classification='internal_transfer' AND c.source_kind='manual' "
                           "WHERE e.kind='INTERNAL_TRANSFER' ORDER BY p.amount_decimal")
        self.assertEqual([row[1:2] + row[3:6] for row in rows],
                         [("2026-03-31", self.old.account_id, "-250.4", "EUR"), ("2026-03-31", self.giro.account_id, "250.4", "EUR")])
        self.assertIn("Altkonto", rows[0][2])
        # Je Konto ein Vorgang, gegenseitig als interner Übertrag verknüpft (wie bestätigte Überträge).
        self.assertEqual((rows[0][6], rows[1][6]), (rows[1][0], rows[0][0]))
        event_id = rows[0][0]
        # Herkunft und Änderungsprotokoll halten den Übertrag fest.
        self.assertEqual(self._query("SELECT source_kind,action FROM import_contributions WHERE event_id=?", event_id),
                         [("manual", "create")])
        self.assertTrue(self._query("SELECT 1 FROM manual_change_log WHERE entity_id=? AND after_json LIKE ?",
                                    self.old.account_id, f"%{event_id}%"))

    def test_negative_rest_balance_is_covered_by_target_account(self):
        dispo = self._cash("Dispo", "EUR")
        self._opening("minus", dispo, "-12.5", date(2026, 2, 1))
        self._deactivate(dispo, date(2026, 2, 1), self.giro.account_id)
        self.assertEqual(self._balance(dispo, "2026-02-01"), "0")
        self.assertEqual(self._balance(self.giro, "2026-02-01"), "987.5")

    def test_rest_balance_without_target_is_rejected_and_nothing_changes(self):
        revision = self._query("SELECT data_revision FROM app_state")[0][0]
        with self.assertRaises(ApplicationError) as raised:
            self._deactivate(self.old, date(2026, 3, 31))
        self.assertEqual(raised.exception.code, ErrorCode.VALIDATION_ERROR)
        self.assertIn("Restsaldo 250.4 EUR", raised.exception.message)
        self.assertTrue(self.store.get_account(self.old.account_id).active)
        self.assertEqual(self._query("SELECT count(*) FROM events WHERE kind='INTERNAL_TRANSFER'"), [(0,)])
        self.assertEqual(self._query("SELECT data_revision FROM app_state")[0][0], revision)

    def test_target_must_be_another_active_cash_account_in_the_same_currency(self):
        usd = self._cash("Dollarkonto", "USD")
        depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank A"), None)
        inactive = self._cash("Leer", "EUR")
        self._deactivate(inactive)
        for target in (usd, depot, inactive, self.old):
            with self.subTest(target=target.name), self.assertRaises(ApplicationError) as raised:
                self._deactivate(self.old, date(2026, 3, 31), target.account_id)
            self.assertIn("Zielkonto", raised.exception.message)
        self.assertTrue(self.store.get_account(self.old.account_id).active)

    def test_bookings_after_closing_day_block(self):
        # Der Eröffnungsbestand des Altkontos (2.1.2026) liegt nach dem gewählten Abschlusstag.
        with self.assertRaises(ApplicationError) as raised:
            self._deactivate(self.old, date(2026, 1, 1), self.giro.account_id)
        self.assertIn("Nach dem Abschlusstag", raised.exception.message)

    def test_zero_or_never_booked_account_is_deactivated_without_booking(self):
        empty = self._cash("Nie bebucht", "EUR")
        zero = self._cash("Ausgeglichen", "EUR")
        self._opening("null", zero, "0", date(2026, 1, 2))
        for account in (empty, zero):
            self.assertFalse(self._deactivate(account).active)
        self.assertEqual(self._query("SELECT count(*) FROM events WHERE kind='INTERNAL_TRANSFER'"), [(0,)])

    def test_depot_is_deactivated_without_closing_booking(self):
        depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank A"), None)
        self.assertFalse(self._deactivate(depot).active)
        self.assertEqual(self._query("SELECT count(*) FROM events WHERE kind='INTERNAL_TRANSFER'"), [(0,)])


if __name__ == "__main__":
    unittest.main()
