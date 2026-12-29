"""Nutzerauftrag 21.12.2026: Webformular für manuelle Geldbuchungen auf der Kontoseite eines Geldkontos."""
from datetime import date
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountInput, OpeningBalanceInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL}


class WebCashBookingTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank A", "EUR"), None)
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank A"), None)
        self.store.record_opening(OpeningBalanceInput("start", self.giro.account_id, date(2026, 1, 2), currency="EUR",
                                                      amount=ExactValue("100")))
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _get(self, url):
        return unescape(self.client.get(url, base_url=BASE_URL).get_data(as_text=True))

    @staticmethod
    def _value(html, name):
        return re.search(rf'name="{name}" value="([^"]*)"', html).group(1)

    def _post(self, form_html=None, **fields):
        html = form_html or self._get(f"/accounts/{self.giro.account_id}/cash-bookings/new")
        data = {"_csrf_token": self._value(html, "_csrf_token"), "booking_id": self._value(html, "booking_id"),
                "expected_data_revision": self._value(html, "expected_data_revision"), **fields}
        return self.client.post(f"/accounts/{self.giro.account_id}/cash-bookings", base_url=BASE_URL, headers=HEADERS, data=data)

    def _balance(self):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT value_decimal FROM balance_index WHERE account_id=? ORDER BY as_of DESC LIMIT 1",
                                      (self.giro.account_id,)).fetchone()[0]
        finally:
            connection.close()

    def test_deposit_with_comma_is_listed_and_resubmit_books_once(self):
        form = self._get(f"/accounts/{self.giro.account_id}/cash-bookings/new")
        response = self._post(form, direction="in", amount="250,50", effective_date="2026-02-01", purpose="Bareinzahlung",
                              counterparty="Ich selbst")
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        page = self._get(response.headers["Location"])
        self.assertIn("Geldbuchung gespeichert.", page)
        section = page[page.index('id="cash-booking-list"'):]
        self.assertIn("250.5</span> EUR", section)
        self.assertIn("Bareinzahlung", section)
        again = self._post(form, direction="in", amount="250,50", effective_date="2026-02-01")
        self.assertEqual(again.status_code, 303, "gleiches Formular erneut abgesendet")
        self.assertEqual(len(self.workflow.list_manual_cash_bookings(self.giro.account_id)), 1)
        self.assertEqual(self._balance(), "350.5")

    def test_withdrawal_is_negative_and_invalid_input_keeps_values(self):
        self.assertEqual(self._post(direction="out", amount="40", effective_date="2026-02-01").status_code, 303)
        booking, = self.workflow.list_manual_cash_bookings(self.giro.account_id)
        self.assertEqual(booking.amount.text, "-40")
        bad = self._post(direction="out", amount="-5", effective_date="2026-02-02", purpose="Merker")
        self.assertEqual(bad.status_code, 400)
        html = unescape(bad.get_data(as_text=True))
        self.assertIn("Betrag ohne Vorzeichen", html)
        self.assertIn('value="Merker"', html)
        self.assertEqual(self._post(direction="", amount="5", effective_date="2026-02-02").status_code, 400)

    def test_delete_and_stale_delete(self):
        self._post(direction="in", amount="10", effective_date="2026-02-01")
        booking, = self.workflow.list_manual_cash_bookings(self.giro.account_id)
        page = self._get(f"/accounts/{self.giro.account_id}")
        section = page[page.index('id="cash-booking-list"'):]
        token, revision = self._value(page, "_csrf_token"), self._value(section, "expected_data_revision")
        url = f"/accounts/{self.giro.account_id}/cash-bookings/{booking.booking_id}/delete"
        stale = self.client.post(url, base_url=BASE_URL, headers=HEADERS, data={"_csrf_token": token, "expected_data_revision": "1"})
        self.assertEqual(stale.status_code, 409)
        done = self.client.post(url, base_url=BASE_URL, headers=HEADERS, data={"_csrf_token": token, "expected_data_revision": revision})
        self.assertEqual(done.status_code, 303)
        self.assertEqual(self.workflow.list_manual_cash_bookings(), ())
        self.assertIn("Noch keine manuellen Geldbuchungen", self._get(f"/accounts/{self.giro.account_id}"))
        self.assertEqual(self._balance(), "100")

    def test_only_cash_accounts_offer_the_form(self):
        self.assertIn('id="cash-booking-new"', self._get(f"/accounts/{self.giro.account_id}"))
        self.assertNotIn('id="cash-booking-new"', self._get(f"/accounts/{self.depot.account_id}"))
        self.assertEqual(self.client.get(f"/accounts/{self.depot.account_id}/cash-bookings/new", base_url=BASE_URL).status_code, 404)


if __name__ == "__main__":
    unittest.main()
