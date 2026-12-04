from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf
from web_duplicate_choice import follow_duplicate_choice

BASE_URL = "http://127.0.0.1:8765"
PURCHASE_TEXT = """comdirect
Wertpapierkauf
Depotnummer: 123456
Stk. 0,125 Fonds DE0008474511
Provision EUR 1,50
Zu Ihren Lasten EUR 126,50
Valuta 01.07.2026
DE00 0000 0000 0000 0000 01"""


class WebDepotAssignTests(unittest.TestCase):
    """Depotzuordnung in der Vorschau: Belegnummer als Kennung am gewählten Depot, gilt für künftige Importe."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        cash = self.store.save_account(AccountInput("comdirect Giro", "cash", "checking", "comdirect", "EUR",
                                                    identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        # Depot ist mit einer anderen (längeren) Nummer gepflegt – wie Depotnummer vs. Reportnummer.
        self.depot = self.store.save_account(AccountInput("comdirect Depot", "position", "depot", "comdirect", reference_account_id=cash.account_id,
                                                          identifiers=(AccountIdentifier("depot_number", "comdirect", "12345600"),)), None)
        self.other = self.store.save_account(AccountInput("Zweitdepot", "position", "depot", "comdirect", reference_account_id=cash.account_id), None)
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        page = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)
        self.headers = {"Origin": BASE_URL, "Referer": f"{BASE_URL}/jobs/x"}
        self.job_url, self.import_id = self._import()

    def _import(self):
        response = self.client.post("/imports", data={"_csrf_token": self.token, "pdf": (BytesIO(make_text_pdf(PURCHASE_TEXT)), "kauf.pdf")},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        response = follow_duplicate_choice(self.client, response, BASE_URL)
        job_url = response.headers["Location"]
        job = self.workflow.wait(job_url.rsplit("/", 1)[-1], timeout=15)
        return job_url, job.import_id

    def _quantity(self, import_id):
        item = self.workflow.get_import_preview(import_id).items[0]
        return item, next(m for m in item.movements if m.movement_type == "quantity")

    def _assign(self, account, candidate_id=None, revision=None, token=None):
        item, _movement = self._quantity(self.import_id)
        return self.client.post(f"/imports/{self.import_id}/assign-depot", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": token or self.token, "candidate_id": candidate_id or item.candidate_id,
            "depot": f"{account.account_id}|{account.revision if revision is None else revision}",
        })

    def test_unknown_depot_number_offers_existing_depots(self):
        _item, movement = self._quantity(self.import_id)
        self.assertIsNone(movement.account_id)
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        block = html[html.index('class="depot-assign"'):html.index("</div>", html.index('class="depot-assign"'))]
        self.assertIn("Depotnummer <strong>123456</strong>", block)
        self.assertIn(f'value="{self.depot.account_id}|{self.depot.revision}">comdirect Depot · comdirect (bisher 12345600)</option>', block)
        self.assertIn(f'value="{self.other.account_id}|{self.other.revision}">Zweitdepot', block)
        self.assertIn("Depot zuordnen und merken", block)

    def test_assignment_is_stored_on_depot_and_used_by_rebuilt_and_future_previews(self):
        response = self._assign(self.depot)
        self.assertEqual(response.status_code, 303)
        new_job_id = response.headers["Location"].rsplit("/", 1)[-1]
        rebuilt = self.workflow.wait(new_job_id, timeout=15)
        account = self.store.get_account(self.depot.account_id)
        self.assertIn(AccountIdentifier("depot_number", "comdirect", "123456"), account.identifiers)
        self.assertIn(AccountIdentifier("depot_number", "comdirect", "12345600"), account.identifiers, "bestehende Kennung bleibt")
        self.assertEqual(account.revision, self.depot.revision + 1)
        _item, movement = self._quantity(rebuilt.import_id)
        self.assertEqual((movement.account_id, movement.account_assignment), (self.depot.account_id, "exact_identifier"))

        _job_url, future_import = self._import()
        _item, movement = self._quantity(future_import)
        self.assertEqual(movement.account_id, self.depot.account_id, "künftiger Import desselben Belegtyps wird automatisch zugeordnet")

    def test_number_owned_by_other_depot_is_refused(self):
        self.assertEqual(self._assign(self.depot).status_code, 303)
        # Die alte Vorschau führt die Nummer weiterhin als offen; ein zweites Depot darf sie nicht bekommen.
        other = self.store.get_account(self.other.account_id)
        response = self._assign(other)
        self.assertEqual(response.status_code, 409)
        self.assertIn("gehört bereits zu einem anderen Konto", response.get_data(as_text=True))
        self.assertEqual(self.store.get_account(self.other.account_id).identifiers, ())

    def test_stale_revision_wrong_candidate_cash_account_and_missing_token_change_nothing(self):
        stale = self._assign(self.depot, revision=self.depot.revision + 5)
        self.assertEqual(stale.status_code, 409)
        self.assertIn("inzwischen geändert", stale.get_data(as_text=True))
        wrong = self._assign(self.depot, candidate_id="unbekannt")
        self.assertEqual(wrong.status_code, 400)
        cash = next(a for a in self.store.list_accounts().items if a.kind == "cash")
        not_depot = self._assign(cash)
        self.assertEqual(not_depot.status_code, 400)
        forbidden = self._assign(self.depot, token="falsch")
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(self.store.get_account(self.depot.account_id).revision, self.depot.revision)


if __name__ == "__main__":
    unittest.main()
