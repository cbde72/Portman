from dataclasses import replace
from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.preview_codec import encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/"}
REPORT_TEXT = """comdirect
Finanzreport Nr. 8 per 31.01.2026
Depotnummer: 12345
Depot
DE0008474511 2,000 50,00 EUR 100,00 EUR 31.01.2026
Depotgesamtwert 100,00 EUR"""


class WebSnapshotAcceptTests(unittest.TestCase):
    """V10-99: Depotbestand laut Report – Hinweis und Aktionen folgen dem Kern-Reviewzustand, nicht „nicht freigegeben“."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("comdirect Depot", "position", "depot", "comdirect",
                                             identifiers=(AccountIdentifier("depot_number", "comdirect", "12345"),)), None)
        self.store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        html = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)
        response = self.client.post("/imports", base_url=BASE_URL, headers=HEADERS, content_type="multipart/form-data",
                                    data={"_csrf_token": self.token, "pdf": (BytesIO(make_text_pdf(REPORT_TEXT)), "report.pdf")})
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        self.job_url = response.headers["Location"]
        self.import_id = self.workflow.wait(self.job_url.rsplit("/", 1)[-1], timeout=15).import_id
        # Wie im Nutzerprofil: Bestand ohne fehlende Angaben, aber noch „Prüfung nötig“.
        preview = self.workflow.get_import_preview(self.import_id)
        self.snapshot = replace(preview.items[0], review_status="needs_review")
        self.assertIsNotNone(self.snapshot.report_snapshot)
        self.store.replace_import_preview_items(self.import_id, preview.revision, encode_preview(replace(preview, items=(self.snapshot,))))

    def _page(self):
        return unescape(self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True))

    def test_snapshot_offers_accept_instead_of_not_released(self):
        state = self.workflow.get_import_review_state(self.import_id).items[0]
        self.assertIn("accept", state.allowed_actions, "Voraussetzung: der Kern erlaubt die Annahme")
        html = self._page()
        card = html[html.index(f'id="candidate-{self.snapshot.candidate_id}"'):]
        card = card[:card.index("<details>")]
        # Nutzerentscheidung 12. November 2026: belegter Bestand ohne Warnung wird automatisch angenommen.
        self.assertIn('data-auto-action="accept"', card)
        self.assertIn("wird beim Übernehmen automatisch als belegter Stand übernommen", card)
        self.assertNotIn("nicht freigegeben", card)
        self.assertIn(">Bestand annehmen</button>", card)

        accepted = self.client.post(f"/imports/{self.import_id}/review", base_url=BASE_URL, headers=HEADERS, data={
            "_csrf_token": self.token, "candidate_id": self.snapshot.candidate_id,
            "candidate_revision": self.snapshot.revision, "decision": "accept"})
        self.assertEqual(accepted.status_code, 303, accepted.get_data(as_text=True))
        decisions = self.workflow.get_import_preview(self.import_id).decisions
        self.assertEqual([(value.candidate_id, value.decision.decision) for value in decisions], [(self.snapshot.candidate_id, "accept")])
        self.assertNotIn("Entscheidung fehlt", self._page())

    def test_accept_all_snapshots(self):
        html = self._page()
        self.assertIn("Alle 1 Depotbestände laut Report annehmen", html)
        revision = re.search(r'id="accept-all-form".*?name="preview_revision" value="(\d+)"', html, re.S).group(1)
        response = self.client.post(f"/imports/{self.import_id}/accept-all", base_url=BASE_URL, headers=HEADERS, data={
            "_csrf_token": self.token, "preview_revision": revision, "mode": "snapshots"})
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        decisions = self.workflow.get_import_preview(self.import_id).decisions
        self.assertEqual([value.decision.decision for value in decisions], ["accept"])

        # V10-99: Nach der Annahme folgt die Oberfläche dem Erledigt-Status des Kerns; ist er erledigt, ist nichts mehr offen
        # und „Übernehmen“ frei. (Ob die Übernahme eines Bestands mit Status needs_review gelingt, entscheidet der Kern;
        # Review und Commit widersprechen sich dort derzeit – Kernbefund in docs/TASKS.md V10-99.)
        state = self.workflow.get_import_review_state(self.import_id)
        html = self._page()
        self.assertEqual("offene Konflikte/Zuordnungen 0" in html, state.items[0].resolved)
        self.assertEqual("disabled>Übernehmen</button>" in html, not state.commit_ready)
        self.assertEqual('id="open-candidates"' in html, not state.items[0].resolved)


if __name__ == "__main__":
    unittest.main()
