"""V10-396: letzter Import und letzte eigene Änderung in der Statuszeile."""
from contextlib import closing
from datetime import UTC, datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.fake_service import FakeService
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.last_change import CHANGE_NAME
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app


class LastImportTests(unittest.TestCase):
    def test_only_committed_imports_count(self):
        with TemporaryDirectory() as name:
            store = SQLiteStore(Path(name) / "v10.sqlite")
            workflow = ImportWorkflow(store, Path(name))
            try:
                client = create_app(workflow).test_client()

                def footer():
                    text = client.get("/neu/import", base_url="http://127.0.0.1:8765").get_data(as_text=True)
                    return text[text.index('class="statusbar"'):]
                self.assertIsNone(workflow.get_last_import_at())
                self.assertIn("Import noch keiner", footer())
                with closing(store.connect()) as connection, connection:
                    connection.executemany("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES(?,?,?,1)", [
                        ("a", "2026-12-20T08:00:00+01:00", "committed"), ("b", "2026-12-24T12:25:10.070515+01:00", "committed"),
                        ("c", "2026-12-25T09:00:00+01:00", "rolled_back"), ("d", "2026-12-25T10:00:00+01:00", "preview")])
                self.assertIn("Import 24.12.26, 12:25", footer())
            finally:
                workflow.close()

    def test_last_change_ignores_fetched_prices_and_knows_settings(self):
        with TemporaryDirectory() as name:
            store = SQLiteStore(Path(name) / "v10.sqlite")
            workflow = ImportWorkflow(store, Path(name))
            try:
                def log(at, kind, source=None):
                    with closing(store.connect()) as connection, connection:
                        connection.execute("INSERT INTO manual_change_log(data_revision,occurred_at,entity_type,entity_id,operation,after_json) "
                                           "VALUES(1,?,?,'x','create',?)", (at, kind, json.dumps({"source": source})))
                self.assertIsNone(workflow.get_last_change())
                log("2026-12-20 10:00:00", "account")
                log("2026-12-21 10:00:00", "market_price", "kurs-api:yahoo")
                log("2026-12-21 10:00:01", "exchange_rate", "ezb")
                log("2026-12-21 10:00:02", "import_review_decision")
                self.assertEqual(workflow.get_last_change(), (datetime(2026, 12, 20, 10, tzinfo=UTC), "Konto"))
                log("2026-12-22 10:00:00", "market_price", "manuell")
                self.assertEqual(workflow.get_last_change()[1], "Kurs")
                workflow.save_analysis_settings(workflow.get_analysis_settings())
                self.assertEqual(workflow.get_last_change()[1], "Analyse-Vorgaben")
                text = create_app(workflow).test_client().get("/neu/import", base_url="http://127.0.0.1:8765").get_data(as_text=True)
                self.assertRegex(text, r"\(Analyse-Vorgaben\), ohne automatische Kursabrufe\">Änderung \d\d\.\d\d\.\d\d, \d\d:\d\d<")
                (Path(name) / CHANGE_NAME).write_text("{kaputt", encoding="utf-8")
                self.assertEqual(workflow.get_last_change()[1], "Kurs")
            finally:
                workflow.close()

    def test_footer_links_the_configured_course_server(self):
        """V10-418: Link neben „Alte Oberfläche“ aus der eingerichteten Adresse, sonst keiner."""
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        workflow = ImportWorkflow(SQLiteStore(Path(folder.name) / "v10.sqlite"), Path(folder.name))
        self.addCleanup(workflow.close)
        client = create_app(workflow).test_client()
        for data_server, fx_api, expected in (("http://kurse.example:8765", "", "http://kurse.example:8765/"),
                                              ("", "http://kurse.example:8765/api/v1", "http://kurse.example:8765/"),
                                              ("", "", None), ("javascript:alert(1)", "", None), ("http://name:geheim@kurse.example", "", None)):
            with self.subTest(data_server or fx_api), patch.dict(os.environ, {"PORTMAN_V10_DATASERVER_URL": data_server, "PORTMAN_V10_FX_API_URL": fx_api}):
                text = client.get("/neu/import", base_url="http://127.0.0.1:8765").get_data(as_text=True)
                footer = text[text.index('class="statusbar"'):]
                self.assertIn("Alte Oberfläche</a>", footer)
                if expected:
                    self.assertRegex(footer, rf'Alte Oberfläche</a>\s*<a class="classic-link" href="{expected}"[^>]*>Kursserver</a>')
                else:
                    self.assertNotIn(">Kursserver</a>", footer)

    def test_fake_service_without_imports(self):
        self.assertIsNone(FakeService().get_last_import_at())
        self.assertIsNone(FakeService().get_last_change())


if __name__ == "__main__":
    unittest.main()
