"""Performance 14. November 2026: Ergänzungsprobeläufe teilen innerhalb eines Prüfdurchlaufs einen Datenbanksnapshot."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import unittest

from portman_v10.application.contracts import AccountInput
from portman_v10.infrastructure.sqlite_store import SQLiteStore


class ComplementPreviewSessionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = SQLiteStore(Path(self.temporary.name) / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("Giro", "cash", "checking", "Testbank", "EUR"), None)

    def _account_names(self, connection):
        return sorted(row[0] for row in connection.execute("SELECT name FROM accounts"))

    def test_snapshot_is_reused_within_session_and_closed_afterwards(self):
        with self.store.complement_preview_session():
            first, first_owned = self.store._complement_snapshot_connection()
            with self.store.complement_preview_session():  # verschachtelt: dieselbe Kopie
                second, second_owned = self.store._complement_snapshot_connection()
            self.assertIs(first, second)
            self.assertFalse(first_owned or second_owned)
            self.assertEqual(self._account_names(first), ["Giro"])
        with self.assertRaises(sqlite3.ProgrammingError):  # nach der Session geschlossen
            first.execute("SELECT 1")

    def test_without_session_each_probe_gets_its_own_copy(self):
        connection, owned = self.store._complement_snapshot_connection()
        try:
            self.assertTrue(owned)
            self.assertIsNone(getattr(self.store._complement_snapshot, "connection", None))
        finally:
            connection.close()

    def test_snapshot_writes_never_reach_the_database_file(self):
        with self.store.complement_preview_session():
            snapshot, _ = self.store._complement_snapshot_connection()
            snapshot.execute("UPDATE accounts SET name='nur im Snapshot'")
        real = self.store.connect()
        try:
            self.assertEqual(self._account_names(real), ["Giro"])
        finally:
            real.close()

    def test_sessions_are_separate_per_thread(self):
        seen = {}

        def worker():
            with self.store.complement_preview_session():
                seen["worker"] = self.store._complement_snapshot_connection()[0]

        with self.store.complement_preview_session():
            own = self.store._complement_snapshot_connection()[0]
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join()
            self.assertIsNot(own, seen["worker"])


if __name__ == "__main__":
    unittest.main()
