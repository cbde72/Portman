from datetime import date
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, Search
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/transfers"}


class WebTransferSuggestionTests(unittest.TestCase):
    """Überträge: Vorschlag anzeigen, erst auf Bestätigung verknüpfen, Formularschutz und Revision greifen."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank A", "EUR"), None).account_id
        self.savings = self.store.save_account(AccountInput("Tagesgeld", "cash", "savings", "Bank B", "EUR"), None).account_id
        for event_id, account, day, amount in (("out", self.giro, date(2026, 3, 2), "-100"), ("in", self.savings, date(2026, 3, 3), "100")):
            self.store.save_event(PersistedEventInput(EventInput(event_id, "CASH_BOOKING", day),
                                                      (PositionInput(f"pos-{event_id}", account, day, "EUR", ExactValue(amount)),)))
        workflow = self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _page(self):
        response = self.client.get("/transfers", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True))

    def _form(self, html):
        row = html[html.index('id="transfer-out-in"'):]
        return {name: value for name, value in re.findall(r'name="([^"]+)" value="([^"]*)"', row[:row.index("</form>")])}

    def _bulk_form(self, html=None):
        html = html or self._page()
        row = html[html.index('id="confirm-all-transfers"'):]
        return {name: value for name, value in re.findall(r'name="([^"]+)" value="([^"]*)"', row[:row.index("</form>")])}

    def _save_cash_event(self, event_id, account, day, amount):
        self.store.save_event(PersistedEventInput(EventInput(event_id, "CASH_BOOKING", day),
                                                  (PositionInput(f"pos-{event_id}", account, day, "EUR", ExactValue(amount)),)))

    def test_suggestion_listed_and_confirmation_links_both_bookings(self):
        html = self._page()
        self.assertIn('aria-current="page"', html)
        self.assertIn("Giro", html)
        self.assertIn("Tagesgeld", html)
        self.assertIn("100 EUR", html)
        self.assertIn("1 Tag", html)
        self.assertIsNone(self.store.get_transaction("out").summary.transfer_pair_event_id)

        response = self.client.post("/transfers/confirm", base_url=BASE_URL, headers=HEADERS, data=self._form(html))
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        self.assertEqual(self.store.get_transaction("out").summary.transfer_pair_event_id, "in")
        self.assertEqual(self.store.get_transaction("in").summary.cash_flow_classification, "internal_transfer")
        html = unescape(self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn('id="transfer-confirmed"', html)
        self.assertIn('id="transfers-empty"', html)

    def test_stale_revision_and_missing_token_do_not_link(self):
        form = self._form(self._page())
        stale = dict(form, data_revision=str(int(form["data_revision"]) - 1))
        response = self.client.post("/transfers/confirm", base_url=BASE_URL, headers=HEADERS, data=stale)
        self.assertEqual(response.status_code, 409)
        rejected = dict(form, _csrf_token="falsch")
        self.assertEqual(self.client.post("/transfers/confirm", base_url=BASE_URL, headers=HEADERS, data=rejected).status_code, 403)
        self.assertIsNone(self.store.get_transaction("out").summary.transfer_pair_event_id)
        self.assertEqual(self.store.search_transactions(Search()).items[0].cash_flow_classification, "unknown")

    def test_accept_all_links_every_unique_transfer(self):
        html = self._page()
        self.assertIn('id="confirm-all-transfers"', html)
        self.assertIn("Alle Überträge annehmen (1)", html)
        response = self.client.post("/transfers/confirm-all", base_url=BASE_URL, headers=HEADERS, data=self._bulk_form(html))
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        page = unescape(self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("1 eindeutige Übertrag angenommen", page)
        self.assertEqual(self.store.get_transaction("out").summary.transfer_pair_event_id, "in")
        self.assertEqual(self.store.get_transaction("in").summary.transfer_pair_event_id, "out")

    def test_accept_all_skips_red_ambiguous_proposals(self):
        self._save_cash_event("in-second", self.savings, date(2026, 3, 4), "100")
        self._save_cash_event("out-unique", self.giro, date(2026, 4, 2), "-50")
        self._save_cash_event("in-unique", self.savings, date(2026, 4, 3), "50")
        html = self._page()
        self.assertIn("mehrdeutig: weitere Kandidaten", html)
        self.assertIn("Alle Überträge annehmen (1)", html)
        fields = self._bulk_form(html)

        stale = dict(fields, data_revision=str(int(fields["data_revision"]) - 1))
        self.assertEqual(self.client.post("/transfers/confirm-all", base_url=BASE_URL, headers=HEADERS, data=stale).status_code, 409)
        self.assertEqual(self.store.get_transaction("out-unique").summary.transfer_pair_event_id, None)

        response = self.client.post("/transfers/confirm-all", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        page = unescape(self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("1 eindeutige Übertrag angenommen; 2 mehrdeutige Vorschläge bleiben offen", page)
        self.assertEqual(self.store.get_transaction("out-unique").summary.transfer_pair_event_id, "in-unique")
        self.assertIsNone(self.store.get_transaction("out").summary.transfer_pair_event_id)
        self.assertIsNone(self.store.get_transaction("in").summary.transfer_pair_event_id)

    def test_link_ambiguous_uses_unique_assignment_and_leaves_ties_open(self):
        self._save_cash_event("in-second", self.savings, date(2026, 3, 4), "100")  # out → in (1 Tag) ist eindeutig besser
        self._save_cash_event("out-tie", self.giro, date(2026, 5, 2), "-70")
        self._save_cash_event("in-before", self.savings, date(2026, 5, 1), "70")  # je 1 Tag Abstand: bleibt offen
        self._save_cash_event("in-after", self.savings, date(2026, 5, 3), "70")
        html = self._page()
        self.assertIn("Mehrdeutige automatisch verknüpfen (1)", html)
        row = html[html.index('id="confirm-ambiguous-transfers"'):]
        fields = {name: value for name, value in re.findall(r'name="([^"]+)" value="([^"]*)"', row[:row.index("</form>")])}
        stale = dict(fields, data_revision=str(int(fields["data_revision"]) - 1))
        self.assertEqual(self.client.post("/transfers/confirm-ambiguous", base_url=BASE_URL, headers=HEADERS, data=stale).status_code, 409)
        self.assertEqual(self.client.post("/transfers/confirm-ambiguous", base_url=BASE_URL, headers=HEADERS,
                                          data=dict(fields, _csrf_token="falsch")).status_code, 403)
        self.assertIsNone(self.store.get_transaction("out").summary.transfer_pair_event_id)

        response = self.client.post("/transfers/confirm-ambiguous", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        page = unescape(self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("1 mehrdeutiger Übertrag automatisch verknüpft; 1 Gruppe mit mehreren gleich guten Zuordnungen bleibt offen", page)
        self.assertEqual(self.store.get_transaction("out").summary.transfer_pair_event_id, "in")
        self.assertIsNone(self.store.get_transaction("in-second").summary.transfer_pair_event_id)
        self.assertIsNone(self.store.get_transaction("out-tie").summary.transfer_pair_event_id)
        self.assertNotIn('id="confirm-ambiguous-transfers"', page, "kein eindeutig auflösbarer Vorschlag mehr")

    def test_page_reads_the_suggestions_once(self):
        """V10-436: Anzeige und Zuordnungsplan nutzen dieselbe Liste; die Anzeige bleibt gekürzt, der Plan vollständig."""
        self._save_cash_event("in-second", self.savings, date(2026, 3, 4), "100")
        self._save_cash_event("out-late", self.giro, date(2026, 6, 2), "-30")
        self._save_cash_event("in-late", self.savings, date(2026, 6, 2), "30")
        self._save_cash_event("in-late-2", self.savings, date(2026, 6, 4), "30")
        with (patch.object(self.workflow, "list_transfer_suggestions", wraps=self.workflow.list_transfer_suggestions) as read,
              patch("portman_v10.web.server.TRANSFER_SUGGESTION_LIMIT", 1)):
            html = self._page()
        self.assertEqual(read.call_count, 1)
        self.assertIn('id="transfer-out-late-in-late"', html)
        self.assertNotIn('id="transfer-out-in"', html)
        self.assertIn("Mehrdeutige automatisch verknüpfen (2)", html)

    def test_accept_all_requires_session_token(self):
        fields = dict(self._bulk_form(), _csrf_token="falsch")
        response = self.client.post("/transfers/confirm-all", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(self.store.get_transaction("out").summary.transfer_pair_event_id)


    def test_clear_all_confirmations_on_transfer_page(self):
        """V10-112: „Alle Bestätigungen aufheben“ nutzt clear_all_transfer_confirmations mit Datenstand und Formularschutz."""
        html = self._page()
        self.assertIn('id="transfer-confirmations-empty"', html)
        self.assertEqual(self.client.post("/transfers/confirm", base_url=BASE_URL, headers=HEADERS, data=self._form(html)).status_code, 303)
        html = self._page()
        form = html[html.index('id="clear-all-transfers"'):]
        form = form[:form.index("</form>")]
        self.assertIn("Alle Bestätigungen aufheben (1)", form)
        fields = {name: value for name, value in re.findall(r'name="([^"]+)" value="([^"]*)"', form)}

        stale = dict(fields, expected_data_revision=str(int(fields["expected_data_revision"]) - 1))
        self.assertEqual(self.client.post("/transfers/clear-all", base_url=BASE_URL, headers=HEADERS, data=stale).status_code, 409)
        rejected = dict(fields, _csrf_token="falsch")
        self.assertEqual(self.client.post("/transfers/clear-all", base_url=BASE_URL, headers=HEADERS, data=rejected).status_code, 403)
        self.assertEqual(self.store.get_transaction("out").summary.transfer_pair_event_id, "in")

        response = self.client.post("/transfers/clear-all", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        page = unescape(self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("1 Übertragspaar aufgehoben", page)
        self.assertIn('id="transfer-confirmations-empty"', page)
        for event_id in ("out", "in"):
            summary = self.store.get_transaction(event_id).summary
            self.assertIsNone(summary.transfer_pair_event_id)
            self.assertNotEqual(summary.cash_flow_source, "manual")


if __name__ == "__main__":
    unittest.main()
