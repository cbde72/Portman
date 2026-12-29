"""Wiederverwendete Datenbankverbindungen je Seitenaufruf (V10-446)."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

REVISION = "SELECT data_revision FROM app_state WHERE singleton=1"


class ConnectionReuseTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = SQLiteStore(self.folder / "v10.sqlite")
        self.store.migrate()

    def scope(self):
        self.store.connection_reuse.begin()
        self.addCleanup(self.store.connection_reuse.end)

    def test_outside_a_page_every_connection_is_new_and_really_closed(self):
        first = self.store.connect()
        first.close()
        second = self.store.connect()
        self.assertIsNot(first, second)
        second.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            first.execute("SELECT 1")

    def test_page_reuses_connection_and_closes_everything_at_the_end(self):
        self.store.connection_reuse.begin()
        first = self.store.connect()
        raw = first._raw
        first.close()
        second = self.store.connect()
        self.assertIs(raw, second._raw)
        nested = self.store.connect()
        self.assertIsNot(raw, nested._raw, "gleichzeitig benutzte Verbindungen bleiben getrennt")
        second.close()
        self.store.connection_reuse.end()
        with self.assertRaises(sqlite3.ProgrammingError):
            raw.execute("SELECT 1")
        nested.execute("SELECT 1")  # noch in Gebrauch: erst das eigene close() schließt
        nested.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            nested.execute("SELECT 1")
        (self.folder / "v10.sqlite").rename(self.folder / "frei.sqlite")  # unter Windows nur ohne offene Verbindung möglich

    def test_late_second_close_does_not_touch_the_next_user(self):
        self.scope()
        first = self.store.connect()
        first.close()
        second = self.store.connect()
        second.execute("BEGIN")
        first.close()
        self.assertTrue(second.in_transaction)
        third = self.store.connect()
        self.assertIsNot(second._raw, third._raw)
        with self.assertRaises(sqlite3.ProgrammingError):
            first.execute("SELECT 1")
        second.close()
        third.close()

    def test_unfinished_cursor_does_not_keep_an_old_state(self):
        with self.store.transaction() as writer:
            writer.execute("CREATE TABLE probe(x)")
            writer.executemany("INSERT INTO probe VALUES(?)", ((n,) for n in range(500)))
        connection = self.store._open_connection()
        connection.execute("PRAGMA journal_mode=WAL")
        connection.close()
        for begin in (False, True):
            with self.subTest(begin=begin):
                self.store.connection_reuse.begin()
                reader = self.store.connect()
                raw = reader._raw
                if begin:
                    reader.execute("BEGIN")
                before = reader.execute(REVISION).fetchone()[0]
                unfinished = reader.execute("SELECT x FROM probe")
                unfinished.fetchone()
                reader.close()
                with self.store.transaction() as writer:
                    writer.execute("UPDATE app_state SET data_revision=data_revision+1 WHERE singleton=1")
                again = self.store.connect()
                self.assertIs(raw, again._raw)
                self.assertEqual(before + 1, again.execute(REVISION).fetchone()[0])
                again.close()
                self.store.connection_reuse.end()

    def test_reused_connection_sees_changes_made_in_between(self):
        self.scope()
        reader = self.store.connect()
        before = reader.execute(REVISION).fetchone()[0]
        reader.close()
        with self.store.transaction() as writer:
            self.assertIsNot(reader, writer)
            writer.execute("UPDATE app_state SET data_revision=data_revision+1 WHERE singleton=1")
        again = self.store.connect()
        self.assertIsNot(reader, again)
        self.assertEqual(before + 1, again.execute(REVISION).fetchone()[0])
        again.close()

    def test_open_transaction_temporary_tables_and_settings_do_not_leak(self):
        self.scope()
        connection = self.store.connect()
        before = connection.execute(REVISION).fetchone()[0]
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("UPDATE app_state SET data_revision=data_revision+1 WHERE singleton=1")
        connection.execute("PRAGMA busy_timeout = 5")
        connection.close()
        connection = self.store.connect()
        connection.execute("PRAGMA foreign_keys = OFF")
        with self.assertRaises(AttributeError):
            connection.row_factory = None  # bliebe sonst für den nächsten Verwender bestehen
        connection.close()
        again = self.store.connect()
        self.assertFalse(again.in_transaction)
        self.assertEqual((before, 30000), (again.execute(REVISION).fetchone()[0], again.execute("PRAGMA busy_timeout").fetchone()[0]))
        self.assertEqual(1, again.execute("PRAGMA foreign_keys").fetchone()[0])
        again.execute("CREATE TEMP TABLE merker(x)")
        raw = again._raw
        again.close()
        fresh = self.store.connect()
        self.assertIsNot(raw, fresh._raw)
        self.assertIsNone(fresh.execute("SELECT 1 FROM temp.sqlite_master").fetchone())
        fresh.close()

    def test_other_threads_are_not_affected(self):
        self.scope()
        mine = self.store.connect()
        mine.close()
        seen = []

        def other():
            connection = self.store.connect()
            seen.append(type(connection))
            connection.close()
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
        self.assertEqual([sqlite3.Connection], seen)

    def test_only_reading_requests_share_connections_even_after_errors(self):
        workflow = ImportWorkflow(self.store, self.folder)
        self.addCleanup(workflow.close)
        app = create_app(workflow, profile="test-web")
        client = app.test_client()
        opened = []
        original = SQLiteStore._open_connection

        def counted(store):
            opened.append(1)
            return original(store)
        with patch.object(SQLiteStore, "_open_connection", counted):
            self.assertEqual(200, client.get("/neu", base_url="http://127.0.0.1:8765").status_code)
        self.assertLessEqual(len(opened), 6)
        self.assertEqual(404, client.get("/transactions/gibt-es-nicht", base_url="http://127.0.0.1:8765").status_code)
        client.post("/neu/einstellungen", base_url="http://127.0.0.1:8765")
        connection = self.store.connect()
        self.addCleanup(connection.close)
        self.assertIs(sqlite3.Connection, type(connection), "nach jedem Aufruf ist der Bereich beendet")


if __name__ == "__main__":
    unittest.main()
