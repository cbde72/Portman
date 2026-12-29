"""Bankzugänge auf dem Portman-Server (V10-406); nur erfundene Zugangsdaten."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from portman_v10.application.online_banking import OnlineBankingError
from portman_v10.application.server_sync import checked_manifest, SyncError
from portman_v10.infrastructure.file_credentials import FileBankCredentialStore
from portman_v10.infrastructure.online_service import OnlineServiceMixin
from portman_v10.infrastructure.windows_credentials import CredentialStoreError

ING = {"username": "test-user", "pin": "test-pin", "product_id": "test-id"}


class FileCredentialTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.profile = Path(folder.name) / "profil"
        self.profile.mkdir()
        self.store = FileBankCredentialStore(self.profile)

    def test_saved_access_survives_a_restart_and_stays_outside_the_profile(self):
        self.assertFalse(self.store.has("ing"))
        self.store.save("ing", ING)
        self.store.save("renault", ING | {"pin": "zwei"})
        again = FileBankCredentialStore(self.profile)
        self.assertEqual((again.load("ing"), again.load("renault")["pin"], again.load("baader")), (ING, "zwei", {}))
        self.assertEqual(list(self.profile.rglob("*")), [])
        self.assertEqual([path.name for path in self.store.path.parent.iterdir()], ["onlinebanking.json"])
        again.delete("ing")
        self.assertEqual((self.store.has("ing"), self.store.has("renault")), (False, True))

    @unittest.skipIf(os.name == "nt", "Dateirechte gibt es nur unter Linux")
    def test_file_is_private_and_an_open_file_is_refused(self):
        self.store.save("ing", ING)
        self.assertEqual((self.store.path.stat().st_mode & 0o777, self.store.path.parent.stat().st_mode & 0o777), (0o600, 0o700))
        self.store.path.chmod(0o644)
        with self.assertRaises(CredentialStoreError):
            self.store.load("ing")

    def test_incomplete_unknown_and_damaged_entries(self):
        for provider, values in (("ing", {"username": "x"}), ("ing", ING | {"pin": ""}), ("fremd", ING)):
            with self.assertRaises(CredentialStoreError):
                self.store.save(provider, values)
        self.store.save("ing", ING)
        self.store.path.write_text("kaputt", encoding="utf-8")
        with self.assertRaises(CredentialStoreError) as caught:
            self.store.save("ing", ING)
        self.assertNotIn("test-pin", str(caught.exception))
        self.assertEqual(self.store.path.read_text(encoding="utf-8"), "kaputt")

    def test_service_uses_stored_access_without_ever_showing_the_pin(self):
        service = OnlineServiceMixin()
        service._lock, service.storage = RLock(), SimpleNamespace(root=self.profile)
        service._online_jobs, service._online_credentials, service._online_credential_versions = None, self.store, {}
        shown = service.save_online_credentials("ing", {"fints_username": "test-user", "fints_pin": "test-pin", "product_id": "test-id"})
        self.assertNotIn("test-pin", json.dumps(shown))
        self.assertTrue(shown["pin_saved"])
        self.assertEqual(service._resolve_online_credentials("ing", {}, self.store), ING)
        with self.assertRaises(OnlineBankingError):
            service.reveal_online_credentials("ing")
        self.assertFalse(service.online_credentials_status()["windows"])

    def test_linux_picks_the_file_and_windows_keeps_its_own_store(self):
        for system, expected in (("posix", "FileBankCredentialStore"), ("nt", "WindowsBankCredentialStore")):
            service = OnlineServiceMixin()
            service._lock, service.storage = RLock(), SimpleNamespace(root=self.profile)
            with patch("portman_v10.infrastructure.online_service.os", SimpleNamespace(name=system)):
                self.assertEqual(type(service._online_runtime()[1]).__name__, expected)

    def test_sync_cannot_reach_the_file(self):
        with self.assertRaises(SyncError):
            checked_manifest({"v10.sqlite": ["0" * 64, 1], "../zugangsdaten/onlinebanking.json": ["0" * 64, 1]})


if __name__ == "__main__":
    unittest.main()
