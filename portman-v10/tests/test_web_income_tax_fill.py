"""Fenster „Daten nachtragen“ für Erträge ohne Steuerbeleg im Reiter Steuern (12. Dezember 2026)."""
from datetime import date
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountInput, CashFlowClassificationInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/neu/analyse"}
DAY = date(2025, 6, 2)


class IncomeTaxFillWebTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank A", "EUR"), None).account_id
        # Ertrag nur als Kontozeile (als Ertrag eingeordnet): weder Abrechnung noch Steuermitteilung → Steuer unbekannt.
        self.store.save_event(PersistedEventInput(EventInput("zins", "CASH_BOOKING", DAY), (
            PositionInput("zins-c", giro, DAY, "EUR", ExactValue("12.5")),)))
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.workflow.classify_cash_flow(CashFlowClassificationInput(
            "zins", "income", self.workflow.list_imports(None, 1).data_revision))
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def page(self, url):
        return unescape(self.client.get(url, base_url=BASE_URL).get_data(as_text=True))

    def test_open_income_is_clickable_and_confirmation_can_be_undone(self):
        self.assertEqual([item.event_id for item in self.workflow.list_income_tax_candidates(2025)], ["zins"])
        html = self.page("/neu/analyse?tab=steuern&date=31.12.2025")
        link = re.search(r'id="an-tax-untaxed".*?hx-get="([^"]+)"[^>]*>1 offen<', html, re.S)
        self.assertIsNotNone(link, "„1 offen“ öffnet das Fenster")
        dialog = self.page(link.group(1))
        self.assertIn("Erträge ohne Steuerbeleg 2025", dialog)
        self.assertIn("12,50", dialog)
        fields = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', dialog))
        self.assertEqual(fields["confirm"], "1")
        response = self.client.post("/neu/nachtragen/ertragsteuer", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertEqual(response.status_code, 303)
        self.assertIn("manual_ok=", response.headers["Location"])
        self.assertTrue(self.workflow.get_income_tax_status("zins").confirmed_no_tax)
        after = self.page(response.headers["Location"])
        self.assertIn("Bestätigt: keine Steuer einbehalten.", after)
        self.assertIn("alle bestätigt", after)
        stale = self.client.post("/neu/nachtragen/ertragsteuer", base_url=BASE_URL, headers=HEADERS, data=dict(fields, confirm="0"))
        self.assertIn("manual_error=", stale.headers["Location"], "alter Datenstand wird abgelehnt")
        dialog = self.page(link.group(1))
        self.assertIn("keine Steuer bestätigt", dialog)
        fields = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', dialog))
        self.client.post("/neu/nachtragen/ertragsteuer", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertFalse(self.workflow.get_income_tax_status("zins").confirmed_no_tax, "Bestätigung aufgehoben")
        changes = self.workflow.list_audit_changes("income_tax_confirmation", "zins", None, 10).items
        self.assertEqual(sorted(change.operation for change in changes), ["create", "delete"], "protokolliert")


if __name__ == "__main__":
    unittest.main()
