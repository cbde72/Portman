from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, ApplicationError, ErrorCode
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/"}


class WebAccountRenameDeleteTests(unittest.TestCase):
    """V10-106: Umbenennen und Löschen auf der Kontoseite über die Anwendungsmethoden (Regeln im Kern)."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = SQLiteStore(Path(temporary.name) / "v10.sqlite")
        self.store.migrate()
        self.account = self.store.save_account(AccountInput("Alt", "cash", "savings", "Bank", "EUR"), None)
        self.workflow = ImportWorkflow(self.store, Path(temporary.name))
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _post(self, action, **fields):
        html = self.client.get(f"/accounts/{self.account.account_id}", base_url=BASE_URL).get_data(as_text=True)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)
        return self.client.post(f"/accounts/{self.account.account_id}/{action}", base_url=BASE_URL, headers=HEADERS,
                                data={"_csrf_token": token, **fields})

    def test_rename_uses_revision(self):
        stale = self._post("rename", name="Neu", expected_revision=str(self.account.revision + 5))
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.store.get_account(self.account.account_id).name, "Alt")
        empty = self._post("rename", name="  ", expected_revision=str(self.account.revision))
        self.assertEqual(empty.status_code, 400)
        done = self._post("rename", name="Neu", expected_revision=str(self.account.revision))
        self.assertEqual(done.status_code, 303)
        self.assertEqual(self.store.get_account(self.account.account_id).name, "Neu")
        page = unescape(self.client.get(done.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("Konto umbenannt.", page)

    def test_delete_requires_confirmation_and_leaves_blocking_rules_to_core(self):
        unconfirmed = self._post("delete", expected_revision=str(self.account.revision))
        self.assertEqual(unconfirmed.status_code, 400)
        blocker = ApplicationError(ErrorCode.VALIDATION_ERROR, "Konto wird noch fachlich verwendet (positions)")
        with patch.object(ImportWorkflow, "delete_account", side_effect=blocker):
            blocked = self._post("delete", confirm="1", expected_revision=str(self.account.revision))
        self.assertEqual(blocked.status_code, 400)
        self.assertIn("Nicht gelöscht: Konto wird noch fachlich verwendet", unescape(blocked.get_data(as_text=True)))
        deleted = self._post("delete", confirm="1", expected_revision=str(self.account.revision))
        self.assertEqual(deleted.status_code, 303)
        self.assertEqual(self.store.list_accounts().items, ())
        listing = unescape(self.client.get(deleted.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("Gelöscht: Alt", listing)


if __name__ == "__main__":
    unittest.main()
