from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/"}


class WebDepotCashLinkTests(unittest.TestCase):
    """V10-93: Verrechnungskonten am Depot anlegen, Standard wechseln, Gültigkeit beenden – über die Anwendungsmethoden."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = SQLiteStore(Path(temporary.name) / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank", "EUR"), None)
        self.settlement = self.store.save_account(AccountInput("Verrechnung", "cash", "settlement", "Bank", "EUR"), None)
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank", reference_account_id=self.giro.account_id), None)
        self.workflow = ImportWorkflow(self.store, Path(temporary.name))
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _page(self):
        return unescape(self.client.get(f"/accounts/{self.depot.account_id}", base_url=BASE_URL).get_data(as_text=True))

    def _post(self, path, **fields):
        token = re.search(r'name="_csrf_token" value="([^"]+)"', self._page()).group(1)
        return self.client.post(path, base_url=BASE_URL, headers=HEADERS, data={"_csrf_token": token, **fields})

    def _links(self):
        return {link.cash_account_id: link for link in self.workflow.list_depot_cash_account_links(self.depot.account_id)}

    def test_add_switch_default_and_close(self):
        page = self._page()
        section = page[page.index('id="cash-links"'):page.index("</section>", page.index('id="cash-links"'))]
        self.assertIn(">Giro</a>", section, "bisheriges Referenzkonto erscheint als Standardverknüpfung (Migration 0029)")
        self.assertIn("Standard", section)

        added = self._post(f"/accounts/{self.depot.account_id}/cash-links", cash_account_id=self.settlement.account_id, role="settlement")
        self.assertEqual(added.status_code, 303, added.get_data(as_text=True))
        links = self._links()
        self.assertFalse(links[self.settlement.account_id].is_default)

        new = links[self.settlement.account_id]
        switched = self._post(f"/accounts/{self.depot.account_id}/cash-links", link_id=new.link_id, expected_revision=str(new.revision),
                              cash_account_id=new.cash_account_id, role=new.role, is_default="1")
        self.assertEqual(switched.status_code, 303, switched.get_data(as_text=True))
        links = self._links()
        self.assertTrue(links[self.settlement.account_id].is_default)
        self.assertFalse(links[self.giro.account_id].is_default, "bisheriger Standard zurückgenommen")

        old = links[self.giro.account_id]
        stale = self._post(f"/accounts/{self.depot.account_id}/cash-links/{old.link_id}/close",
                           expected_revision=str(old.revision + 3), valid_to="2026-01-31")
        self.assertEqual(stale.status_code, 409)
        closed = self._post(f"/accounts/{self.depot.account_id}/cash-links/{old.link_id}/close",
                            expected_revision=str(old.revision), valid_to="2026-01-31")
        self.assertEqual(closed.status_code, 303, closed.get_data(as_text=True))
        self.assertEqual(self._links()[self.giro.account_id].valid_to, "2026-01-31")
        self.assertIn("2026-01-31", self._page())

    def test_form_requires_token(self):
        self._page()
        response = self.client.post(f"/accounts/{self.depot.account_id}/cash-links", base_url=BASE_URL, headers=HEADERS,
                                    data={"cash_account_id": self.settlement.account_id, "role": "settlement"})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.settlement.account_id, self._links())


if __name__ == "__main__":
    unittest.main()
