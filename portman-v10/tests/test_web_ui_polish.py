from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import amount_tone, create_app, initials, status_tone
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
REPORT = ("comdirect\nFinanzreport Nr. 124 per 01.07.2026\nGirokonto DE00000000000000000001\n"
          "01.07.2026 01.07.2026 Habenzinsen +10,00")


class DisplayHelperTests(unittest.TestCase):
    def test_status_tone_groups_states_and_keeps_unknown_neutral(self):
        self.assertEqual(status_tone("committed"), "ok")
        self.assertEqual(status_tone("needs_review"), "warn")
        self.assertEqual(status_tone("failed"), "danger")
        self.assertEqual(status_tone("rolled_back"), "muted")
        self.assertEqual(status_tone("irgendwas"), "neutral")
        self.assertEqual(status_tone(None), "neutral")

    def test_initials_from_name(self):
        self.assertEqual(initials("iShares Core MSCI World"), "IC")
        self.assertEqual(initials("Apple"), "AP")
        self.assertEqual(initials("  –  "), "?")
        self.assertEqual(initials(None), "?")

    def test_amount_tone_uses_sign_and_leaves_zero_and_unknown_neutral(self):
        self.assertEqual(amount_tone("-17.61"), "negative")
        self.assertEqual(amount_tone("17.61"), "positive")
        self.assertEqual(amount_tone("0.00"), "")
        self.assertEqual(amount_tone("Unbekannt"), "")
        self.assertEqual(amount_tone(None), "")


class WebUiPolishTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _get(self, path):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    def test_empty_pages_offer_a_next_step(self):
        self.assertIn('class="button-link" href="/" id="new-import">Neuer Import</a>', self._get("/imports?view=imports"))
        accounts = self._get("/accounts")
        self.assertIn('href="#new-account">Erstes Konto anlegen</a>', accounts)
        self.assertIn('id="new-account"', accounts)
        self.assertIn('href="#instrument-form">Instrument anlegen</a>', self._get("/instruments"))

    def test_import_and_job_status_are_shown_as_badges(self):
        self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                             identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', self._get("/")).group(1)
        response = self.client.post("/imports", data={"_csrf_token": token, "pdf": (BytesIO(make_text_pdf(REPORT)), "report.pdf")},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        job_url = response.headers["Location"]
        self.workflow.wait(job_url.rsplit("/", 1)[-1], timeout=15)
        listing = self._get("/imports?view=imports&tab=pending")
        self.assertIn('<span class="badge badge-info" data-status="preview">Vorschau, nicht übernommen</span>', listing)
        self.assertIn('<span class="badge badge-warn" data-status="needs_review">Prüfung nötig</span>', listing)
        job = self._get(job_url)
        self.assertIn('Jobstatus: <span class="badge badge-warn" data-status="needs_review">', job)

    def test_account_status_controls_show_saved_values(self):
        self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR"), None)
        accounts = self._get("/accounts")
        self.assertIn('name="active" value="1" checked aria-label="Giro aktiv"', accounts)
        self.assertIn('name="include_in_total" value="1" checked aria-label="Giro im Gesamtsaldo enthalten"', accounts)


if __name__ == "__main__":
    unittest.main()
