"""Hintergrunddienst Stufe 1 (docs/Hintergrunddienst.md): Ordnerlauf, Sperr-Wiederholung, Anzeige, Tray-Start."""
import json
import os
import sqlite3
import time
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.infrastructure.background import BackgroundRunner, is_database_locked, with_lock_retry
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf


def _old(path: Path) -> None:
    """Datei als „fertig geschrieben“ markieren (älter als die Wartezeit)."""
    past = time.time() - 3600
    os.utime(path, (past, past))


class FolderRunTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.data_dir = root / "profil"
        self.inbox = root / "Eingang"
        self.inbox.mkdir()
        self.workflow = ImportWorkflow(SQLiteStore(self.data_dir / "v10.sqlite"), self.data_dir)
        self.addCleanup(self.workflow.close)
        (self.data_dir / "hintergrund.json").write_text(json.dumps({"belegordner": [str(self.inbox)], "kurse": False}), encoding="utf-8")
        self.runner = BackgroundRunner(self.workflow, self.data_dir, sleep=lambda _: None)

    def _pdf(self, name: str, text: str) -> Path:
        path = self.inbox / name
        path.write_bytes(make_text_pdf(text))
        _old(path)
        return path

    def _wait_for_job(self, import_id: str):
        for _ in range(200):
            job = self.workflow.get_job_for_import(import_id)
            if job.state not in ("queued", "running"):
                return job
            time.sleep(0.05)
        self.fail("Importjob wurde nicht fertig")

    def test_new_pdf_starts_preview_and_known_pdf_is_skipped(self):
        self._pdf("beleg-a.pdf", "Synthetischer Beleg A")
        first = self.runner.run_folders()
        self.assertEqual(first.outcome, "ok", first.message)
        self.assertEqual(dict(first.counts)["neu"], 1)
        status = self.runner.get_background_status()
        self.assertEqual(len(status.imports), 1)
        job = self._wait_for_job(status.imports[0].import_id)
        # Nie automatisch übernommen: der Job endet in der Prüfung oder scheitert, aber nie als „completed“.
        self.assertNotEqual(job.state, "completed")
        self.assertEqual(status.imports[0].file_names, ("beleg-a.pdf",))

        second = self.runner.run_folders()
        self.assertEqual(dict(second.counts)["neu"], 0)
        self.assertEqual(dict(second.counts)["bekannt"], 1)
        self.assertEqual(len(self.runner.get_background_status().imports), 1)

    def test_document_already_stored_by_user_is_skipped(self):
        path = self._pdf("schon-da.pdf", "Synthetischer Beleg B")
        from portman_v10.application.contracts import DocumentUpload
        self.workflow.upload_document(DocumentUpload("manuell.pdf", path.read_bytes()))
        run = self.runner.run_folders()
        self.assertEqual(dict(run.counts)["neu"], 0)
        self.assertEqual(dict(run.counts)["bekannt"], 1)
        self.assertEqual(self.runner.get_background_status().imports, ())

    def test_file_still_being_written_waits_for_next_run(self):
        (self.inbox / "frisch.pdf").write_bytes(make_text_pdf("Synthetischer Beleg C"))
        run = self.runner.run_folders()
        self.assertEqual(dict(run.counts)["in_arbeit"], 1)
        self.assertEqual(dict(run.counts)["neu"], 0)

    def test_rejected_file_is_logged_and_not_retried(self):
        self._pdf("kaputt.pdf", "Synthetischer Beleg E")

        def reject(upload):
            raise ApplicationError(ErrorCode.ENCRYPTED_DOCUMENT, "PDF ist verschlüsselt")
        self.workflow.upload_document = reject
        first = self.runner.run_folders()
        self.assertEqual(dict(first.counts)["abgelehnt"], 1)
        self.assertIn("kaputt.pdf", first.message)
        second = self.runner.run_folders()
        self.assertEqual(dict(second.counts)["abgelehnt"], 0)
        self.assertEqual(dict(second.counts)["bekannt"], 1)

    def test_upload_without_started_import_is_resumed(self):
        self._pdf("beleg-d.pdf", "Synthetischer Beleg D")
        original = self.workflow.start_import
        calls = []

        def failing_start(value):
            calls.append(value)
            if len(calls) == 1:
                raise ApplicationError(ErrorCode.STORAGE_ERROR, "Importjob konnte nicht dauerhaft angelegt werden")
            return original(value)
        self.workflow.start_import = failing_start
        failed = self.runner.run_folders()
        self.assertEqual(failed.outcome, "fehler")
        resumed = self.runner.run_folders()
        self.assertEqual(resumed.outcome, "ok", resumed.message)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(calls[1].document_ids), 1)
        self.assertEqual(len(self.runner.get_background_status().imports), 1)

    def test_runs_are_logged_in_profile_and_missing_folder_reported(self):
        (self.data_dir / "hintergrund.json").write_text(json.dumps({"belegordner": [str(self.inbox / "fehlt")]}), encoding="utf-8")
        run = self.runner.run_folders()
        self.assertEqual(run.outcome, "fehler")
        log = (self.data_dir / "hintergrund" / "protokoll.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(log[-1])["auftrag"], "ordner")
        self.assertEqual(self.runner.get_background_status().runs[0].outcome, "fehler")

    def test_prices_without_api_are_reported_as_not_configured(self):
        self.workflow.fetch_api_prices = lambda as_of, account_ids=(), price_api=None: {"api_url": None}
        self.assertEqual(self.runner.run_prices().outcome, "nicht_eingerichtet")
        self.assertEqual(self.runner.run_online().outcome, "nicht_eingerichtet")

    def test_run_due_respects_intervals(self):
        now = [0.0]
        runner = BackgroundRunner(self.workflow, self.data_dir, sleep=lambda _: None, clock=lambda: now[0])
        self.assertEqual([run.task for run in runner.run_due()], ["ordner"])
        self.assertEqual(runner.run_due(), [])
        now[0] += 15 * 60
        self.assertEqual([run.task for run in runner.run_due()], ["ordner"])


class LockRetryTests(unittest.TestCase):
    def test_locked_database_is_retried_then_succeeds(self):
        attempts, waits = [], []

        def call():
            attempts.append(1)
            if len(attempts) < 3:
                try:
                    raise sqlite3.OperationalError("database is locked")
                except sqlite3.OperationalError as error:
                    raise ApplicationError(ErrorCode.STORAGE_ERROR, "Speicherfehler") from error
            return "ok"
        self.assertEqual(with_lock_retry(call, waits.append), "ok")
        self.assertEqual(waits, [2.0, 4.0])

    def test_other_errors_are_not_retried(self):
        waits = []
        with self.assertRaises(ApplicationError):
            with_lock_retry(lambda: (_ for _ in ()).throw(ApplicationError(ErrorCode.NOT_FOUND, "x")), waits.append)
        self.assertEqual(waits, [])
        self.assertFalse(is_database_locked(ValueError("locked")))

    def test_gives_up_after_three_retries(self):
        waits = []

        def call():
            raise sqlite3.OperationalError("database is locked")
        with self.assertRaises(sqlite3.OperationalError):
            with_lock_retry(call, waits.append)
        self.assertEqual(waits, [2.0, 4.0, 8.0])


class BackgroundWebTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.data_dir = root / "profil"
        inbox = root / "Eingang"
        inbox.mkdir()
        path = inbox / "beleg.pdf"
        path.write_bytes(make_text_pdf("Synthetischer Beleg Web"))
        _old(path)
        self.workflow = ImportWorkflow(SQLiteStore(self.data_dir / "v10.sqlite"), self.data_dir)
        self.addCleanup(self.workflow.close)
        (self.data_dir / "hintergrund.json").write_text(json.dumps({"belegordner": [str(inbox)]}), encoding="utf-8")
        self.runner = BackgroundRunner(self.workflow, self.data_dir, sleep=lambda _: None)

    def test_background_page_and_dashboard_notice(self):
        self.runner.run_folders()
        status = self.runner.get_background_status()
        client = create_app(self.workflow, background=self.runner).test_client()
        page = client.get("/neu/hintergrund").get_data(as_text=True)
        self.assertIn("beleg.pdf", page)
        self.assertIn("Belegordner", page)
        dashboard = client.get("/neu").get_data(as_text=True)
        # Der Job ist wartend, laufend oder in der Prüfung – in jedem Fall offen, nie übernommen.
        self.assertEqual(status.pending_review, 1)
        self.assertIn("1 neuer Beleg zu prüfen", dashboard)
        self.assertIn('id="bg-pending"', page)

    def test_without_background_service(self):
        client = create_app(self.workflow).test_client()
        self.assertIn('id="bg-off"', client.get("/neu/hintergrund").get_data(as_text=True))
        self.assertNotIn('id="db-background"', client.get("/neu").get_data(as_text=True))


class TrayTests(unittest.TestCase):
    """Echter Start/Stopp des Webservers (anderer Port als 8765) und Einzelinstanz-Sperre."""

    def test_single_instance_lock_per_profile(self):
        from portman_v10.tray import SingleInstance
        with TemporaryDirectory() as temporary:
            first, second = SingleInstance(Path(temporary), 18765), SingleInstance(Path(temporary), 18765)
            self.assertTrue(first.acquire())
            try:
                if os.name == "nt":
                    self.assertFalse(second.acquire())
                self.assertTrue(SingleInstance(Path(temporary) / "anderes", 18765).acquire())
            finally:
                first.release()
            self.assertTrue(second.acquire())
            second.release()

    def test_second_start_only_opens_browser(self):
        from unittest import mock
        from portman_v10 import tray
        with TemporaryDirectory() as temporary, mock.patch.object(tray.SingleInstance, "acquire", return_value=False), \
                mock.patch.object(tray.webbrowser, "open") as opened, mock.patch.object(tray, "PortmanTray") as created:
            self.assertEqual(tray.main(["--profil", temporary, "--port", "18766", "--ohne-symbol"]), 0)
            opened.assert_called_once_with("http://127.0.0.1:18766/neu/")
            created.assert_not_called()
            import logging
            logging.shutdown()
            logging.getLogger().handlers.clear()

    def test_restart_releases_lock_then_spawns_new_process(self):
        from unittest import mock
        from portman_v10 import tray
        events = []

        class FakeTray:
            def __init__(self, *args, **kwargs):
                self.restart_requested = False

            def start(self):
                events.append("start")

            def run_headless(self):
                self.restart_requested = True  # wie Menüpunkt „Neu starten“

        with TemporaryDirectory() as temporary, mock.patch.object(tray, "PortmanTray", FakeTray), \
                mock.patch.object(tray, "port_is_free", return_value=True), \
                mock.patch.object(tray.SingleInstance, "release", lambda self: events.append("release")), \
                mock.patch.object(tray.subprocess, "Popen", lambda command, **kwargs: events.append(command)):
            self.assertEqual(tray.main(["--profil", temporary, "--port", "18768", "--ohne-symbol"]), 0)
            import logging
            logging.shutdown()
            logging.getLogger().handlers.clear()
        self.assertEqual(events[:2], ["start", "release"])
        command = events[2]
        self.assertEqual(command[1:3], ["-m", "portman_v10.tray"])
        self.assertIn("--neustart", command)
        self.assertIn("--kein-browser", command)
        self.assertEqual(command[command.index("--port") + 1], "18768")

    def test_server_starts_serves_and_stops_cleanly(self):
        from portman_v10.tray import PortmanTray, port_is_free
        port = 18767
        self.assertTrue(port_is_free(port))
        with TemporaryDirectory() as temporary:
            app = PortmanTray(Path(temporary), port, open_browser=False, start_delay=3600)
            app.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=10) as response:
                    self.assertEqual(response.read(), b"ok")
                self.assertTrue(app.background.running)
                self.assertIn("Portman V10 läuft", app.status())
            finally:
                app.shutdown()
            self.assertFalse(app.background.running)
            self.assertTrue(port_is_free(port))

    def test_stop_closes_open_keep_alive_connections(self):
        """Nutzerbefund 12. Dezember 2026: offene Browser-Verbindung hielt waitress am Leben, Beenden hing."""
        import http.client
        from portman_v10.tray import PortmanTray, port_is_free
        port = 18770
        with TemporaryDirectory() as temporary:
            app = PortmanTray(Path(temporary), port, open_browser=False, start_delay=3600)
            app.start()
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                connection.request("GET", "/health")
                self.assertEqual(connection.getresponse().read(), b"ok")  # Verbindung bleibt offen (HTTP/1.1)
                started = time.monotonic()
                self.assertTrue(app.server.stop(timeout=10))
                self.assertLess(time.monotonic() - started, 8)
            finally:
                connection.close()
                app.shutdown()
            self.assertTrue(port_is_free(port))


if __name__ == "__main__":
    unittest.main()
