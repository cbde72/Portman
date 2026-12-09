"""V10-217: Instrumentseite zeigt den Kernvorschlag zur Teilfreistellungsquote und bestätigt ihn mit Formularschutz."""
from datetime import date
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from test_partial_exemption_rate import advance, import_advance

BASE = "http://127.0.0.1:8765"


class WebPartialExemptionTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.fund = import_advance(self.store, root, (advance(),))
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.url = f"/instruments/{self.fund.instrument_id}?date=2026-12-31"

    def _form(self, page):
        token = re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)
        revision = re.search(r'name="expected_data_revision" value="(\d+)"', page).group(1)
        return {"_csrf_token": token, "expected_data_revision": revision, "as_of": "2026-12-31"}

    def _post(self, data):
        return self.client.post(f"/instruments/{self.fund.instrument_id}/partial-exemption", base_url=BASE,
                                headers={"Origin": BASE, "Referer": f"{BASE}/instruments"}, data=data)

    def test_suggestion_is_shown_and_confirmed(self):
        page = self.client.get(self.url, base_url=BASE).get_data(as_text=True)
        self.assertIn('id="partial-exemption"', page)
        self.assertIn("30 %", page)
        self.assertIn("Aktienfonds", page)
        self.assertIn("noch nicht bestätigt", page)
        response = self._post(self._form(page))
        self.assertEqual(response.status_code, 303)
        self.assertIn("tfq=saved", response.headers["Location"])
        saved = self.store.get_fund_characteristic(self.fund.instrument_id, date(2026, 12, 31))
        self.assertEqual((saved.fund_type, saved.partial_exemption_rate.text), ("equity", "0.3"))
        after = self.client.get(response.headers["Location"], base_url=BASE).get_data(as_text=True)
        self.assertIn("Teilfreistellungsquote bestätigt.", after)
        self.assertIn("passt zu allen Belegen", after)
        self.assertNotIn("Quote bestätigen</button>", after)

    def test_stale_revision_saves_nothing(self):
        form = self._form(self.client.get(self.url, base_url=BASE).get_data(as_text=True))
        form["expected_data_revision"] = str(int(form["expected_data_revision"]) - 1)
        response = self._post(form)
        self.assertIn("tfq=stale", response.headers["Location"])
        self.assertIsNone(self.store.get_fund_characteristic(self.fund.instrument_id, date(2026, 12, 31)))

    def test_missing_form_token_is_rejected(self):
        form = self._form(self.client.get(self.url, base_url=BASE).get_data(as_text=True))
        form.pop("_csrf_token")
        self.assertGreaterEqual(self._post(form).status_code, 400)
        self.assertIsNone(self.store.get_fund_characteristic(self.fund.instrument_id, date(2026, 12, 31)))


if __name__ == "__main__":
    unittest.main()
