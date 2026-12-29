"""Hintergrunddienst Stufen 1–2 (docs/Hintergrunddienst.md): Ordnerlauf, Sperr-Wiederholung, Anzeige, Tray-Start,
Einstellungen, Lauf auf Wunsch und Benachrichtigung."""
import json
import os
import sqlite3
import time
import unittest
import unittest.mock
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from portman_v10.application.contracts import ApplicationError, BackgroundSettingsInput, ErrorCode
from portman_v10.infrastructure.background import BackgroundRunner, is_database_locked, with_lock_retry
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf


BASE = "http://127.0.0.1:8765"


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

    def test_new_documents_trigger_one_notification(self):
        notices = []
        self.runner.notify = notices.append
        self._pdf("beleg-a.pdf", "Synthetischer Beleg A")
        self._pdf("beleg-b.pdf", "Synthetischer Beleg B")
        self.runner.run_folders()
        self.runner.run_folders()  # nichts Neues: keine zweite Meldung
        self.assertEqual(notices, ["2 neue Belege zu prüfen"])

    def test_failing_notification_does_not_fail_the_run(self):
        def broken(_text):
            raise RuntimeError("kein Symbol")
        self.runner.notify = broken
        self._pdf("beleg-a.pdf", "Synthetischer Beleg A")
        self.assertEqual(self.runner.run_folders().outcome, "ok")

    def test_requested_run_ignores_interval_and_disabled_prices(self):
        now = [0.0]
        runner = BackgroundRunner(self.workflow, self.data_dir, sleep=lambda _: None, clock=lambda: now[0])
        self.assertEqual([run.task for run in runner.run_due()], ["ordner"])  # Kurse sind ausgeschaltet
        runner._requested.update({"ordner", "kurse"})
        self.assertEqual(sorted(run.task for run in runner.run_due()), ["kurse", "ordner"])
        self.assertEqual(runner.run_due(), [])  # Anforderung verbraucht, Intervall läuft neu

    def test_request_run_wakes_the_running_thread(self):
        runner = BackgroundRunner(self.workflow, self.data_dir, sleep=lambda _: None, start_delay=60, tick_seconds=60)
        with self.assertRaises(ApplicationError):
            runner.request_background_run("ordner")  # Dienst läuft noch nicht
        runner.start()
        self.addCleanup(runner.stop, 5)
        with self.assertRaises(ApplicationError):
            runner.request_background_run("unbekannt")
        runner.request_background_run("kurse")
        for _ in range(100):
            if any(run.task == "kurse" for run in runner.get_background_status().runs):
                break
            time.sleep(0.05)
        else:
            self.fail("Angeforderter Kursabruf lief nicht trotz langer Wartezeit")


class SettingsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data_dir = self.root / "profil"
        self.data_dir.mkdir()
        self.inbox = self.root / "Eingang"
        self.inbox.mkdir()
        self.runner = BackgroundRunner(object(), self.data_dir, sleep=lambda _: None)

    def _save(self, folders=None, folder_minutes=10, prices=True, price_minutes=120, revision=None):
        revision = self.runner.get_background_settings().revision if revision is None else revision
        return self.runner.save_background_settings(BackgroundSettingsInput(
            tuple(folders if folders is not None else [str(self.inbox)]), folder_minutes, prices, price_minutes, revision))

    def test_defaults_without_file(self):
        settings = self.runner.get_background_settings()
        self.assertEqual((settings.folders, settings.folder_minutes, settings.prices_enabled, settings.price_minutes, settings.revision),
                         ((), 15, True, 360, ""))

    def test_save_writes_file_keeps_unknown_keys_and_changes_revision(self):
        (self.data_dir / "hintergrund.json").write_text(json.dumps({"belegordner": [], "eigener_schluessel": 1}), encoding="utf-8")
        before = self.runner.get_background_settings().revision
        saved = self._save(folders=[f'  "{self.inbox}"  ', str(self.inbox), ""], prices=False)
        self.assertEqual(saved.folders, (str(self.inbox),))
        self.assertEqual((saved.folder_minutes, saved.prices_enabled, saved.price_minutes), (10, False, 120))
        self.assertNotEqual(saved.revision, before)
        raw = json.loads((self.data_dir / "hintergrund.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["eigener_schluessel"], 1)
        self.assertEqual(raw["belegordner"], [str(self.inbox)])

    def test_stale_revision_is_rejected(self):
        self._save()
        with self.assertRaises(ApplicationError) as caught:
            self._save(folder_minutes=20, revision="veraltet")
        self.assertEqual(caught.exception.code, ErrorCode.STALE_REVISION)
        self.assertEqual(self.runner.get_background_settings().folder_minutes, 10)

    def test_invalid_input_is_rejected_without_writing(self):
        for kwargs in ({"folders": [str(self.root / "fehlt")]}, {"folders": ["relativ/ordner"]},
                       {"folder_minutes": 0}, {"price_minutes": 5}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ApplicationError) as caught:
                self._save(**kwargs)
            self.assertEqual(caught.exception.code, ErrorCode.VALIDATION_ERROR)
        self.assertFalse((self.data_dir / "hintergrund.json").exists())

    def test_broken_file_is_reported_and_can_be_replaced(self):
        (self.data_dir / "hintergrund.json").write_text("{kaputt", encoding="utf-8")
        settings = self.runner.get_background_settings()
        self.assertIsNotNone(settings.problem)
        self.assertNotEqual(settings.revision, "")
        self.assertIsNone(self._save().problem)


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
        inbox = self.inbox = root / "Eingang"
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

    def _client(self):
        client = create_app(self.workflow, background=self.runner).test_client()
        client.get("/neu/hintergrund", base_url=BASE)
        with client.session_transaction(base_url=BASE) as session:
            token = session["v10_csrf_token"]
        return client, token

    def test_settings_form_saves_and_reports_errors(self):
        client, token = self._client()
        revision = self.runner.get_background_settings().revision
        form = {"_csrf_token": token, "revision": revision, "folders": str(self.inbox), "folder_minutes": "5",
                "price_minutes": "60", "prices_enabled": "1"}
        self.assertEqual(client.post("/neu/hintergrund/einstellungen", base_url=BASE, data={**form, "_csrf_token": "falsch"}).status_code, 403)
        response = client.post("/neu/hintergrund/einstellungen", base_url=BASE, data=form)
        self.assertEqual(response.status_code, 302)
        page = client.get(response.headers["Location"], base_url=BASE).get_data(as_text=True)
        self.assertIn('id="bg-notice"', page)
        self.assertEqual(self.runner.get_background_settings().folder_minutes, 5)
        # Alte Revision: Konflikt, Eingaben bleiben im Formular stehen.
        stale = client.post("/neu/hintergrund/einstellungen", base_url=BASE, data={**form, "folder_minutes": "7"})
        self.assertEqual(stale.status_code, 409)
        self.assertIn('value="7"', stale.get_data(as_text=True))
        bad = client.post("/neu/hintergrund/einstellungen", base_url=BASE,
                          data={**form, "revision": self.runner.get_background_settings().revision, "folder_minutes": "x"})
        self.assertEqual(bad.status_code, 400)

    def test_run_button_requires_running_service(self):
        client, token = self._client()
        response = client.post("/neu/hintergrund/lauf", base_url=BASE, data={"_csrf_token": token, "task": "ordner"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("läuft nicht", response.get_data(as_text=True))
        with unittest.mock.patch.object(self.runner, "request_background_run") as request_run:
            response = client.post("/neu/hintergrund/lauf", base_url=BASE, data={"_csrf_token": token, "task": "kurse"})
        self.assertEqual(response.status_code, 302)
        request_run.assert_called_once_with("kurse")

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

    def test_status_names_every_background_task(self):
        """Statusmenü: jeder Auftrag aus dem Vertrag hat eine deutsche Bezeichnung, auch „rechnen“ (Stufe 3)."""
        from typing import get_args
        from portman_v10.application.contracts import BackgroundRun
        from portman_v10.tray import TASK_TEXT
        self.assertEqual(set(get_args(BackgroundRun.__annotations__["task"])), set(TASK_TEXT))
        self.assertEqual(TASK_TEXT["rechnen"], "Ansichten vorberechnen")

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

    def test_menu_offers_both_web_interfaces(self):
        """Nutzerauftrag 14. Dezember 2026: „Web-GUI öffnen“ (bisherige Oberfläche) und „Web-GUI Neu“; Doppelklick = neu."""
        import sys
        import types
        from unittest import mock
        from portman_v10 import tray
        captured = {}

        class FakeIcon:
            def __init__(self, name, image, title, menu):
                captured["menu"] = menu

            def run(self):
                pass

        fake = types.SimpleNamespace(MenuItem=lambda text, action, default=False, **_: (text, action, default),
                                     Menu=lambda *items: items, Icon=FakeIcon)
        app = tray.PortmanTray.__new__(tray.PortmanTray)
        app.url, app.classic_url, app._icon = "http://127.0.0.1:18769/neu/", "http://127.0.0.1:18769/", None
        with mock.patch.dict(sys.modules, {"pystray": fake}), mock.patch.object(tray, "_icon_image", return_value=None), \
                mock.patch.object(tray.PortmanTray, "shutdown"), mock.patch.object(tray.webbrowser, "open") as opened:
            app.run_with_icon()
            items = {text: (action, default) for text, action, default in captured["menu"]}
            self.assertEqual(list(items)[:2], ["Web-GUI öffnen", "Web-GUI Neu"])
            self.assertNotIn("Öffnen", items)
            self.assertIn("Datenbank", items, "Untermenü zur Profilwahl")
            self.assertEqual([text for text, (_, default) in items.items() if default], ["Web-GUI Neu"])
            items["Web-GUI öffnen"][0]()
            items["Web-GUI Neu"][0]()
        self.assertEqual([call.args[0] for call in opened.call_args_list], ["http://127.0.0.1:18769/", "http://127.0.0.1:18769/neu/"])

    def test_restart_reads_branch_and_commit_again(self):
        """V10-371: der neue Prozess erbt die vom Startskript einmal gesetzte Versionsangabe nicht."""
        from types import SimpleNamespace
        from unittest import mock
        from portman_v10 import tray
        with mock.patch.dict(os.environ, {"PORTMAN_V10_COMMIT": "alt", "PORTMAN_V10_BRANCH": "alt", "PORTMAN_V10_TESTWERT": "bleibt"}), \
                mock.patch.object(tray.subprocess, "Popen") as started:
            tray.spawn_restart(SimpleNamespace(profil="profil", port=18766, ohne_symbol=True))
        environment = started.call_args.kwargs["env"]
        self.assertNotIn("PORTMAN_V10_COMMIT", environment)
        self.assertNotIn("PORTMAN_V10_BRANCH", environment)
        self.assertEqual(environment["PORTMAN_V10_TESTWERT"], "bleibt")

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
                for path in ("/", "/neu/"):  # Ziele der beiden Menüeinträge
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=30) as response:
                        self.assertEqual(response.status, 200, path)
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


class TrayProfileChoiceTests(unittest.TestCase):
    """Tray-Menü „Datenbank“ (Nutzerauftrag 15. Dezember 2026): Profilordner wählen, Wahl merken, mit ihr neu starten."""

    def setUp(self):
        import os
        from unittest import mock
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ("web-test", "echt"):
            (self.root / name).mkdir()
            (self.root / name / "v10.sqlite").write_bytes(b"")
        (self.root / "echt" / "v10.vor-sicherung.sqlite").write_bytes(b"")
        (self.root / "ohne-datenbank").mkdir()
        (self.root / "lose.sqlite").write_bytes(b"")
        environment = mock.patch.dict(os.environ, {}, clear=False)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("PORTMAN_V10_WEB_DATA", None)

    def test_lists_only_profile_folders_with_database_and_current(self):
        from portman_v10.tray import list_profiles
        self.assertEqual([p.name for p in list_profiles(self.root)], ["echt", "web-test"])
        elsewhere = self.root / "ohne-datenbank"
        self.assertEqual([p.name for p in list_profiles(self.root, elsewhere)], ["echt", "ohne-datenbank", "web-test"])

    def test_choice_is_remembered_and_used_without_explicit_profile(self):
        import os
        from portman_v10.tray import default_profile, load_choice, save_choice
        self.assertEqual(default_profile(self.root), self.root / "web-test")
        save_choice(self.root, self.root / "echt")
        self.assertEqual(load_choice(self.root), (self.root / "echt").resolve())
        self.assertEqual(default_profile(self.root), (self.root / "echt").resolve())
        os.environ["PORTMAN_V10_WEB_DATA"] = str(self.root / "web-test")
        self.assertEqual(default_profile(self.root), self.root / "web-test", "Umgebungsvariable geht vor")
        del os.environ["PORTMAN_V10_WEB_DATA"]
        (self.root / "echt" / "v10.sqlite").unlink()
        self.assertIsNone(load_choice(self.root), "verschwundenes Profil gilt nicht mehr")
        (self.root / "tray-profil.json").write_text("kaputt", encoding="utf-8")
        self.assertIsNone(load_choice(self.root))

    def test_switch_saves_choice_and_restarts_with_new_profile(self):
        from unittest import mock
        from portman_v10 import tray
        app = tray.PortmanTray.__new__(tray.PortmanTray)
        app.data_dir = self.root / "web-test"
        app.next_profile, app.restart_requested = None, False
        with mock.patch.object(tray, "DATA_ROOT", self.root), mock.patch.object(tray.PortmanTray, "request_stop") as stop:
            app.switch_profile(self.root / "web-test")
            stop.assert_not_called()
            self.assertIsNone(tray.load_choice(self.root), "gleiches Profil: nichts tun")
            app.switch_profile(self.root / "echt")
            stop.assert_called_once()
            items = list(app.profile_menu_items(mock.MagicMock(MenuItem=lambda text, action, **kw: (text, action, kw))))
        self.assertTrue(app.restart_requested)
        self.assertEqual(app.next_profile, (self.root / "echt").resolve())
        self.assertEqual(tray.load_choice(self.root), (self.root / "echt").resolve())
        self.assertEqual([text for text, _, _ in items], ["echt", "web-test"])
        self.assertEqual([kw["checked"](None) for _, _, kw in items], [False, True])
        self.assertTrue(all(kw["radio"] for _, _, kw in items))

    def test_restart_after_switch_spawns_with_new_profile(self):
        from unittest import mock
        from portman_v10 import tray
        commands = []
        target = (self.root / "echt").resolve()

        class FakeTray:
            def __init__(self, *args, **kwargs):
                self.restart_requested, self.next_profile = False, None

            def start(self):
                pass

            def run_headless(self):
                self.restart_requested, self.next_profile = True, target

        with mock.patch.object(tray, "PortmanTray", FakeTray), mock.patch.object(tray, "port_is_free", return_value=True), \
                mock.patch.object(tray.SingleInstance, "release", lambda self: None), \
                mock.patch.object(tray.subprocess, "Popen", lambda command, **kwargs: commands.append(command)):
            self.assertEqual(tray.main(["--profil", str(self.root / "web-test"), "--port", "18770", "--ohne-symbol"]), 0)
            import logging
            logging.shutdown()
            logging.getLogger().handlers.clear()
        self.assertEqual(commands[0][commands[0].index("--profil") + 1], str(target))
