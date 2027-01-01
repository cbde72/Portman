"""V10-404: Abgleich vom PC zum Portman-Server mit erfundenen Daten und einem echten lokalen Webserver."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from threading import Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

from werkzeug.serving import make_server

from portman_v10 import tray
from portman_v10.application.contracts import AccountIdentifier, AccountInput
from portman_v10.application.server_sync import GROUPS, MAX_ITEMS, SyncError, checked_manifest, compare_entries, foreign_changes, is_local
from portman_v10.infrastructure import server_sync_client as client_module, server_sync_details, server_sync_receiver as receiver_module
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.server_sync_client import ServerConnection, ServerSyncClient, checked_address
from portman_v10.infrastructure.server_sync_receiver import SyncReceiver, apply_pending, confirm, read_state, work_folder
from portman_v10.infrastructure.last_change import record_setting
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE = "http://127.0.0.1:8765"


def add_document(folder: Path, name: str, content: bytes) -> None:
    path = folder / "documents" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    with closing(SQLiteStore(folder / "v10.sqlite").connect()) as connection:
        connection.execute("INSERT INTO documents VALUES(?,?,?,?,?,?)", (name, hashlib.sha256(content).hexdigest(), name, f"documents/{name}",
                                                                         "application/pdf", "2026-12-20T10:00:00+01:00"))


def log_change(folder: Path, kind: str, entity: str, source: str | None = None) -> None:
    with closing(SQLiteStore(folder / "v10.sqlite").connect()) as connection:
        connection.execute("INSERT INTO manual_change_log(data_revision,occurred_at,entity_type,entity_id,operation,after_json) VALUES(5,?,?,?,'create',?)",
                           ("2026-12-21 10:00:00", kind, entity, json.dumps({"source": source})))


def add_account(folder: Path, name: str) -> str:
    return SQLiteStore(folder / "v10.sqlite").save_account(AccountInput(name, "cash", "checking", "Testbank", "EUR", identifiers=(
        AccountIdentifier("account_number", "Testbank", f"NR-{name}"),))).account_id


def add_booking(folder: Path, event: str, account: str, amount: str, day: str = "2026-12-20", purpose: str = "Beispielzweck") -> None:
    with closing(SQLiteStore(folder / "v10.sqlite").connect()) as connection:
        connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision,purpose) VALUES(?,'CASH_BOOKING',?,?,'complete',1,?)",
                           (event, day, purpose, purpose))
        connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) VALUES(?,?,?,'EUR',?,?)",
                           (f"p-{event}", event, account, amount, day))


class Vault:
    """Ersatz für den Windows-Speicher; die Tests berühren den echten nie."""
    def __init__(self, available=True):
        self.available, self.values = available, {}

    def load(self, _provider):
        return dict(self.values)

    def save(self, _provider, values):
        self.values = dict(values)

    def delete(self, _provider):
        self.values = {}


class RulesTests(unittest.TestCase):
    def test_manifest_rejects_paths_outside_the_profile(self):
        good = ["0" * 64, 1]
        self.assertEqual(set(checked_manifest({"v10.sqlite": good, "documents/00/a.pdf": good})), {"v10.sqlite", "documents/00/a.pdf"})
        for name in ("../a", "/etc/a", "a/../b", "a\\b", "C:/a", "a//b", "backups/x", "hintergrund.json", "server-abgleich.json", "v10.sqlite-wal",
                     "V10.SQLITE", "a\x00", "", " a"):
            with self.subTest(name=name), self.assertRaises(SyncError):
                checked_manifest({"v10.sqlite": good, name: good})
        for raw in ({}, [], {"a.pdf": good}, {"v10.sqlite": ["kurz", 1]}, {"v10.sqlite": ["0" * 64, -1]}, {"v10.sqlite": ["0" * 64, True]}):
            with self.subTest(raw=raw), self.assertRaises(SyncError):
                checked_manifest(raw)

    def test_local_files_and_foreign_changes(self):
        self.assertTrue(is_local("v10.vor-test.sqlite"))
        self.assertFalse(is_local("documents/a.pdf"))
        self.assertEqual(foreign_changes([["event", "1"], ["event", "2"], ["account", "3"]], [("event", "1")]), (("account", 1), ("event", 1)))

    def test_entries_are_new_changed_or_gone(self):
        self.assertEqual(compare_entries([["a", "1"], ["b", "1"], ["c", "1"]], [["b", "2"], ["c", "1"], ["d", "1"]]), (["a"], ["b"], ["d"]))

    def test_address_must_be_https_in_the_home_network(self):
        self.assertEqual(checked_address(" 192.168.1.50/ "), "https://192.168.1.50")
        self.assertEqual(checked_address("https://portman.local:8443"), "https://portman.local:8443")
        for text in ("", "http://192.168.1.50", "https://u:p@192.168.1.50", "https://192.168.1.50/x", "ftp://192.168.1.50"):
            with self.subTest(text=text), self.assertRaises(SyncError):
                checked_address(text)
        with self.assertRaisesRegex(SyncError, "Heimnetz"):
            ServerConnection("https://8.8.8.8", "x")

    def test_only_the_server_service_receives(self):
        with patch.dict(tray.os.environ, {}, clear=True):
            self.assertFalse(tray.receives_sync(SimpleNamespace(ohne_symbol=True)))
        with patch.dict(tray.os.environ, {"PORTMAN_V10_EMPFANG": "1"}, clear=True):
            self.assertTrue(tray.receives_sync(SimpleNamespace(ohne_symbol=True)))
            self.assertFalse(tray.receives_sync(SimpleNamespace(ohne_symbol=False)))


class ServerSyncTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.pc, self.server = Path(folder.name) / "pc" / "profil", Path(folder.name) / "server" / "profil"
        self.pc.mkdir(parents=True)
        self.server.parent.mkdir()
        SQLiteStore(self.pc / "v10.sqlite").migrate()
        add_document(self.pc, "alt.pdf", b"%PDF-alt")
        log_change(self.pc, "account", "k1")
        copytree(self.pc, self.server)
        add_document(self.pc, "neu.pdf", b"%PDF-neu" * 1000)
        (self.pc / "kursmarken.json").write_text("{}", encoding="utf-8")
        (self.pc / "rechenstand.sqlite").write_bytes(b"")
        (self.pc / "backups").mkdir()
        (self.pc / "backups" / "x.sqlite").write_bytes(b"x")
        (self.server / "hintergrund.json").write_text('{"belegordner": ["/srv/belege"]}', encoding="utf-8")
        self.httpd = self.workflow = None
        self.vault = Vault()
        self.addCleanup(self.stop)
        for target, value in ((client_module.time, "sleep"),):
            patcher = patch.object(target, value, lambda _seconds: self._real_sleep(0.05))
            patcher.start()
            self.addCleanup(patcher.stop)

    _real_sleep = staticmethod(time.sleep)
    code = "code-1"

    def start(self, port=0, broken=False):
        """Wie tray.main auf dem Server: erst tauschen, dann öffnen, dann bestätigen."""
        self.applied = apply_pending(self.server)
        if broken:
            return
        self.workflow = ImportWorkflow(SQLiteStore(self.server / "v10.sqlite"), self.server)
        self.receiver = SyncReceiver(self.server, "srv", lambda: self.restarts.append(1), "code-1")
        self.restarts = []
        self.httpd = make_server("127.0.0.1", port, create_app(self.workflow, sync_receiver=self.receiver), threaded=True)
        self.port = self.httpd.server_port
        self.address = f"http://127.0.0.1:{self.port}"
        Thread(target=self.httpd.serve_forever, daemon=True).start()
        confirm(self.server)

    def stop(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.workflow.close()
            self.httpd = None

    def wait(self, client, *phases, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if client.job().phase in phases:
                return client.job()
            self._real_sleep(0.02)
        self.fail(f"Phase {client.job().phase}: {client.job().text}")

    def until(self, condition):
        end = time.monotonic() + 20
        while not condition() and time.monotonic() < end:
            self._real_sleep(0.02)
        self.assertTrue(condition())

    def compared(self):
        client = ServerSyncClient(self.pc, "pc1", self.code, self.vault)
        client.compare(self.address, "geheim-123")
        return client, self.wait(client, "bereit", "fehler")

    def count(self, folder):
        with closing(SQLiteStore(folder / "v10.sqlite").connect()) as connection:
            return connection.execute("SELECT count(*) FROM documents").fetchone()[0]

    def test_full_transfer_swaps_on_restart_and_keeps_the_old_profile(self):
        self.start()
        client, job = self.compared()
        self.assertEqual((job.phase, job.comparison.foreign), ("bereit", ()))
        self.assertEqual((job.comparison.pc.documents, job.comparison.server.documents), (2, 1))
        client.transfer(job.id)
        self.until(lambda: self.restarts)
        self.assertEqual(self.count(self.server), 1)   # bis zum Neustart gilt der alte Stand
        self.stop()
        self.start(self.port)
        self.assertEqual(self.wait(client, "fertig", "fehler").phase, "fertig")
        self.assertEqual(self.count(self.server), 2)
        self.assertEqual((self.server / "documents" / "neu.pdf").read_bytes(), b"%PDF-neu" * 1000)
        self.assertTrue((self.server / "kursmarken.json").is_file())
        self.assertFalse((self.server / "backups").exists())
        self.assertFalse((self.server / "server-abgleich.json").exists())
        self.assertIn("/srv/belege", (self.server / "hintergrund.json").read_text(encoding="utf-8"))
        old, = self.server.parent.glob("profil-bis-*")
        self.assertEqual(self.count(old), 1)
        self.assertTrue((self.server.parent / "letzter-abgleich").read_text().strip().isdigit())
        # Kennwort nirgends abgelegt, Arbeitskopie entfernt
        saved = (self.pc / "server-abgleich.json").read_text(encoding="utf-8")
        self.assertIn(self.address, saved)
        self.assertNotIn("geheim-123", saved + repr(client.job()))
        self.assertEqual([path.name for path in self.pc.parent.iterdir()], ["profil"])
        # zweiter Vergleich: nichts Fremdes, unveränderte Belege werden nicht erneut gesendet
        client, job = self.compared()
        self.assertEqual(job.comparison.foreign, ())
        client.transfer(job.id)
        self.until(lambda: self.restarts)
        self.assertNotIn("documents/neu.pdf", self.receiver._missing)
        self.assertIn("v10.sqlite", self.receiver._missing)
        # von der Datenbank gehen nur geänderte Blöcke über die Leitung
        self.assertIn("v10.sqlite", self.receiver._based)
        self.assertLess(client.job().total_bytes, (self.pc / "v10.sqlite").stat().st_size)

    def test_newer_server_locks_the_transfer_but_prices_do_not(self):
        log_change(self.server, "market_price", "p1", "kurs-api:yahoo")
        self.start()
        client, job = self.compared()
        self.assertEqual((job.comparison.foreign, job.comparison.server_newer), ((), False))
        log_change(self.server, "event", "e1")   # nach dem Vergleich: der Server lehnt ab
        client.transfer(job.id)
        job = self.wait(client, "fehler")
        self.assertIn("neu vergleichen", job.text)
        self.assertEqual((self.restarts, read_state(self.server)), ([], {}))
        self.assertFalse((work_folder(self.server) / "neu").exists())
        client, job = self.compared()
        self.assertEqual((job.comparison.foreign, job.comparison.server_newer), ((("event", 1),), True))
        with self.assertRaisesRegex(SyncError, "gesperrt"):
            client.transfer(job.id)
        self.assertEqual(client.job().phase, "bereit")

    def _transferred(self, client, job, groups=GROUPS):
        client.transfer(job.id, groups)
        self.until(lambda: self.restarts or client.job().phase == "fehler")
        if self.restarts:
            self.stop()
            self.start(self.port)
        return self.wait(client, "fertig", "fehler").phase

    def _setting(self, folder, text, name="sparziel.json"):
        (folder / name).write_text(text, encoding="utf-8")
        record_setting(folder, "Sparziel")

    def _settings_ready(self):
        add_booking(self.server, "e1", add_account(self.server, "Giro"), "1")
        copytree(self.server, self.pc, dirs_exist_ok=True)
        self._setting(self.pc, '"PC"')
        self.start()

    def test_setting_changed_on_the_server_locks_only_the_settings(self):
        """V10-507: auch wenn der PC danach selbst etwas speichert; ohne die Einstellungen geht die Übertragung."""
        self._settings_ready()
        client, job = self.compared()
        self.assertFalse(job.comparison.settings_newer)
        self.assertEqual(self._transferred(client, job), "fertig")
        client, job = self.compared()
        self.assertFalse(job.comparison.settings_newer, "der Server hat genau die Einstellungen des PCs")
        self._setting(self.server, '"Server"')
        self._setting(self.pc, '"PC neu"', "zielschema.json")   # jüngere Änderung am PC
        for _round in range(2):   # die Sperre überdauert eine Übertragung ohne Einstellungen
            client, job = self.compared()
            self.assertEqual((job.comparison.server_newer, job.comparison.server_settings), (False, ("sparziel.json",)))
            with self.assertRaisesRegex(SyncError, "Gesperrt ist nur dieser Teil"):
                client.transfer(job.id)
            self.assertEqual(self._transferred(client, job, ["belege"]), "fertig")
            self.assertEqual((self.server / "sparziel.json").read_text(encoding="utf-8"), '"Server"')
            self.assertFalse((self.server / "zielschema.json").exists())

    def test_lock_is_no_deselection_and_fetch_files_do_not_lock(self):
        self._settings_ready()
        client, job = self.compared()
        self.assertEqual(self._transferred(client, job), "fertig")
        for name in ("online-balance-confirmations.json", "online-documents.json"):   # schreibt der Onlineabruf selbst
            (self.server / name).write_text('{"abruf": 1}', encoding="utf-8")
        client, job = self.compared()
        self.assertFalse(job.comparison.settings_newer)
        self._setting(self.server, '"Server"')
        client, job = self.compared()
        self.assertEqual(self._transferred(client, job, ["belege"]), "fertig")
        self.assertEqual(client.groups(), {"belege", "einstellungen"})

    def test_setting_saved_before_the_first_transfer_is_recognised(self):
        self._settings_ready()
        self._setting(self.server, '"Server"')
        self._setting(self.pc, '"PC"')
        self.assertTrue(self.compared()[1].comparison.settings_newer)
        copytree(self.server, self.pc, dirs_exist_ok=True)   # der PC hat jetzt dieselbe Fassung
        self.assertFalse(self.compared()[1].comparison.settings_newer)
        (self.pc / "kursmarken.json").write_text('{"PC": 1}', encoding="utf-8")
        self.assertFalse(self.compared()[1].comparison.settings_newer)

    def test_setting_saved_after_the_comparison_stops_the_transfer(self):
        self._settings_ready()
        client, job = self.compared()
        self._setting(self.server, '"Server"')
        self.assertEqual(self._transferred(client, job), "fehler")
        self.assertIn("neu vergleichen", client.job().text)
        self.assertEqual((self.server / "sparziel.json").read_text(encoding="utf-8"), '"Server"')

    def test_older_server_is_judged_by_the_time_of_its_last_change(self):
        self._settings_ready()
        self._setting(self.server, '"Server"')
        status = self.receiver.status
        with patch.object(self.receiver, "status", lambda: {key: value for key, value in status().items() if key != "eigene_einstellungen"}):
            client, job = self.compared()
        self.assertIsNone(job.comparison.server_settings)
        self.assertTrue(job.comparison.settings_newer)
        with self.assertRaisesRegex(SyncError, "Gesperrt ist nur dieser Teil"):
            client.transfer(job.id)

    def test_comparison_names_the_differing_entries(self):
        account = add_account(self.pc, "Giro A")
        add_booking(self.pc, "gleich", account, "10")
        add_booking(self.pc, "anders", account, "20")
        copytree(self.pc, self.server, dirs_exist_ok=True)
        with closing(SQLiteStore(self.pc / "v10.sqlite").connect()) as connection:
            connection.execute("UPDATE accounts SET name='Giro B' WHERE account_id=?", (account,))
            connection.execute("UPDATE positions SET amount_decimal='21' WHERE event_id='anders'")
            connection.execute("UPDATE accounts SET revision=revision+1")   # bloße Zählerstände sind kein Unterschied
        add_booking(self.pc, "neu", account, "-5.5", purpose="Nur am PC")
        add_booking(self.server, "fremd", account, "7", purpose="Nur am Server")
        add_document(self.pc, "zusatz.pdf", b"%PDF" + b"x" * 996)
        (self.pc / "haushalt.json").write_text('{"a": 1, "b": 2}', encoding="utf-8")
        (self.server / "haushalt.json").write_text('{"b":2,"a":1}', encoding="utf-8")   # gleicher Inhalt, andere Schreibweise
        (self.server / "zielschema.json").write_text("{}", encoding="utf-8")
        (self.server / "kursmarken.json").write_text('{"x": 1}', encoding="utf-8")   # auf beiden Seiten, aber verschieden
        self.start()
        _client, job = self.compared()
        details = job.comparison.details
        areas = {area.key: area for area in details.areas}
        events = areas["event"]
        self.assertEqual((events.pc, events.server, events.new, events.changed, events.gone), (3, 3, 1, 1, 1))
        found = {entry.state: entry for entry in events.differences}
        self.assertEqual((found["new"].pc.amount, found["new"].pc.unit, found["new"].pc.day, found["new"].server), ("-5.5", "EUR", "2026-12-20", None))
        self.assertEqual(found["new"].pc.text, "Giro B · Nur am PC")
        self.assertEqual((found["changed"].pc.amount, found["changed"].server.amount), ("21", "20"))
        self.assertEqual((found["gone"].pc, found["gone"].server.text), (None, "Giro A · Nur am Server"))
        self.assertEqual((areas["account"].changed, areas["account"].total), (1, 1))
        self.assertEqual((details.missing_documents, details.missing_bytes), (1, 1000))
        self.assertEqual(details.settings, ("kursmarken.json", "zielschema.json"))

    def test_comparison_works_with_a_server_that_does_not_list_entries(self):
        self.start()
        status = self.receiver.status
        self.receiver.status = lambda: {key: value for key, value in status().items() if key != "einzelheiten"}
        client, job = self.compared()
        self.assertEqual((job.phase, job.comparison.details), ("bereit", None))
        self.assertEqual(job.comparison.pc.documents, 2)
        workflow = ImportWorkflow(SQLiteStore(self.pc / "v10.sqlite"), self.pc)
        self.addCleanup(workflow.close)
        text = create_app(workflow, server_sync=client).test_client().get("/neu/server-abgleich", base_url=BASE).get_data(as_text=True)
        self.assertIn("kann der Server erst vergleichen, wenn dort portman-aktualisieren gelaufen ist", text)
        self.assertIn("Jetzt zum Server übertragen", text)   # übertragen geht trotzdem

    def test_long_lists_are_cut_but_counted(self):
        account = add_account(self.pc, "Giro A")
        for number in range(MAX_ITEMS + 5):
            add_booking(self.pc, f"e{number:03}", account, "1")
        self.start()
        events = self.compared()[1].comparison.details.areas[0]
        self.assertEqual((events.new, len(events.differences)), (MAX_ITEMS + 5, MAX_ITEMS))

    def test_only_known_areas_and_short_requests_are_answered(self):
        store = SQLiteStore(self.pc / "v10.sqlite")
        self.assertEqual(server_sync_details.items(store, server_sync_details.checked_request({"event": ["unbekannt"]})), {"event": {}})
        for raw in ([], {"sqlite_master": ["x"]}, {"event": "x"}, {"event": [1]}, {"event": ["x"] * (2 * MAX_ITEMS + 1)}, {"event": ["x" * 201]}):
            with self.subTest(raw=str(raw)[:40]), self.assertRaises(SyncError):
                server_sync_details.checked_request(raw)

    def test_unselected_parts_stay_as_they_are_on_the_server(self):
        (self.server / "kursmarken.json").write_text('{"server": 1}', encoding="utf-8")
        (self.server / "logos").mkdir()
        (self.server / "logos" / "s.png").write_bytes(b"s")
        self.start()
        client, job = self.compared()
        self.assertEqual({name for name, _size in job.comparison.sizes}, {"belege", "einstellungen", "kursdaten", "auswertungen"})
        with self.assertRaises(SyncError):
            client.transfer(job.id, ["datenbank"])
        client.transfer(job.id, ["kursdaten"])
        self.until(lambda: self.restarts)
        self.stop()
        self.start(self.port)
        self.assertEqual(self.wait(client, "fertig", "fehler").phase, "fertig")
        self.assertEqual(self.count(self.server), 2)                                  # Datenbank immer
        self.assertFalse((self.server / "documents" / "neu.pdf").exists())            # nicht gewählt
        self.assertEqual((self.server / "documents" / "alt.pdf").read_bytes(), b"%PDF-alt")
        self.assertIn("server", (self.server / "kursmarken.json").read_text(encoding="utf-8"))
        self.assertFalse((self.server / "logos").exists())                            # gewählt: wie auf dem PC
        self.assertEqual(ServerSyncClient(self.pc, "pc1", self.code, self.vault).groups(), {"kursdaten"})   # Auswahl gemerkt
        client, job = self.compared()                                                # später doch mit Belegen
        client.transfer(job.id)
        self.until(lambda: self.restarts)
        self.stop()
        self.start(self.port)
        self.assertEqual(self.wait(client, "fertig", "fehler").phase, "fertig")
        self.assertTrue((self.server / "documents" / "neu.pdf").exists())
        with self.assertRaises(SyncError):
            self.receiver.begin({"v10.sqlite": ["0" * 64, 1], "a.json": ["0" * 64, 1]}, "", [])

    def test_precomputed_results_depend_on_the_calculation_code_not_on_the_commit(self):
        self.start()
        client, job = self.compared()
        self.assertTrue(job.comparison.same_code, "verschiedene Commits, gleicher Rechencode")
        client.transfer(job.id)
        self.until(lambda: self.restarts)
        self.assertIn("rechenstand.sqlite", self.receiver._manifest)
        for code in ("code-2", ""):
            self.receiver._phase, self.code = "", code
            client, job = self.compared()
            self.assertFalse(job.comparison.same_code)
        self.restarts.clear()
        client.transfer(job.id)
        self.until(lambda: self.restarts)
        self.assertNotIn("rechenstand.sqlite", self.receiver._manifest)

    def test_inputs_are_kept_and_the_password_only_on_request_and_for_its_address(self):
        self.start()
        client = ServerSyncClient(self.pc, "pc1", self.code, self.vault)
        client.compare(self.address, "geheim-123", "", True)
        self.assertEqual(self.wait(client, "bereit", "fehler").phase, "bereit")
        self.assertEqual(self.vault.values, {"username": "portman", "pin": "geheim-123", "address": self.address})
        self.assertNotIn("geheim-123", (self.pc / "server-abgleich.json").read_text(encoding="utf-8"))
        client = ServerSyncClient(self.pc, "pc1", self.code, self.vault)     # nach einem Neustart
        self.assertTrue(client.remembers_password())
        with self.assertRaisesRegex(SyncError, "Kennwort"):
            client.compare("https://192.168.1.50", "", "", True)              # gemerktes Kennwort nie an eine andere Adresse
        client.compare(self.address, "", "", False)                          # einmal noch benutzt, dann vergessen
        self.assertEqual(self.wait(client, "bereit", "fehler").phase, "bereit")
        self.assertEqual(self.vault.values, {})
        self.stop()
        client.compare(self.address, "falsch-1", "", True)                   # Server aus: Eingaben bleiben, Kennwort nicht
        self.assertEqual(self.wait(client, "bereit", "fehler").phase, "fehler")
        self.assertEqual((client.settings()["adresse"], self.vault.values), (self.address, {}))
        self.vault.available = False
        self.assertFalse(client.can_remember)

    def test_failed_start_takes_the_old_profile_back(self):
        self.start()
        client, job = self.compared()
        client.transfer(job.id)
        self.until(lambda: self.restarts)
        self.stop()
        self.start(broken=True)                  # eingesetzt, aber nie bestätigt
        self.assertEqual(self.count(self.server), 2)
        self.start(self.port)
        self.assertIn("bisherigen", self.applied)
        self.assertEqual(self.count(self.server), 1)
        self.assertIn("nicht", self.wait(client, "fehler").text)
        self.assertEqual(len(list(self.server.parent.glob("profil-fehlerhaft-*"))), 1)

    def test_two_changes_in_the_same_second_keep_both_old_profiles(self):
        with patch.object(receiver_module, "_stamp", lambda: "20260101-000000"):
            for number in (1, 2):
                new = self.server.parent / "abgleich" / "neu"
                new.mkdir(parents=True)
                (new / "stand.txt").write_text(str(number), encoding="utf-8")
                receiver_module.write_state(self.server, phase="bereit", id=str(number))
                self.assertIn("eingesetzt", apply_pending(self.server))
                self.assertEqual((self.server / "stand.txt").read_text(encoding="utf-8"), str(number))
                receiver_module.write_state(self.server, phase="bestaetigt", id=str(number))
        first, second = sorted(self.server.parent.glob("profil-bis-*"))
        self.assertEqual((first.name, second.name), ("profil-bis-20260101-000000", "profil-bis-20260101-000000-2"))
        self.assertTrue((first / "v10.sqlite").exists())
        self.assertEqual((second / "stand.txt").read_text(encoding="utf-8"), "1")

    def _received(self):
        self.start()
        client, job = self.compared()
        client.transfer(job.id)
        self.until(lambda: self.restarts)
        self.stop()

    def _main(self, free):
        started = []

        class FakeTray:
            restart_requested = False

            def __init__(self, data_dir, *_args, **_options):
                started.append(read_state(data_dir)["phase"])

            def start(self):
                pass

            def run_headless(self):
                pass

        with patch.dict(tray.os.environ, {"PORTMAN_V10_EMPFANG": "1"}), patch.object(tray, "port_is_free", free), \
                patch.object(tray, "PORT_WAIT_SECONDS", 0.5), patch.object(tray, "PortmanTray", FakeTray), \
                patch.object(tray, "_configure_logging"), patch.object(tray, "_confirm_sync", lambda data_dir, _port: confirm(data_dir)), \
                patch.object(tray.sys, "stderr"):
            return tray.main(["--profil", str(self.server), "--port", "18769", "--ohne-symbol", "--kein-browser"]), started

    def test_busy_port_after_restart_does_not_reject_the_new_data(self):
        """Befund 26.12.2026: Der eigene Port galt nach dem Neustart noch als belegt, der nächste Start nahm die Daten zurück."""
        self._received()
        self.assertEqual(self._main(lambda _port: False), (2, []))
        self.assertEqual((read_state(self.server)["phase"], self.count(self.server)), ("bereit", 1))
        answers = iter((False, False))
        self.assertEqual(self._main(lambda _port: next(answers, True)), (0, ["eingesetzt"]))
        self.assertEqual((read_state(self.server)["phase"], self.count(self.server)), ("bestaetigt", 2))
        self.assertEqual(list(self.server.parent.glob("profil-fehlerhaft-*")), [])

    def test_port_check_ignores_closed_connections_only_on_linux(self):
        for name, expected in (("posix", 1), ("nt", 0)):
            with patch.object(tray, "os", SimpleNamespace(name=name)), patch.object(tray.socket, "socket") as probe:
                self.assertTrue(tray.port_is_free(18770))
                options = probe.return_value.__enter__.return_value.setsockopt
                self.assertEqual(options.call_count, expected)
                if expected:
                    options.assert_called_with(tray.socket.SOL_SOCKET, tray.socket.SO_REUSEADDR, 1)

    def test_interrupted_swap_is_completed(self):
        new = work_folder(self.server) / "neu"
        copytree(self.pc, new)
        receiver_module.write_state(self.server, phase="wechsel", id="x", alt="profil-bis-20260101-000000")
        self.server.rename(self.server.parent / "profil-bis-20260101-000000")
        apply_pending(self.server)
        self.assertEqual((self.count(self.server), read_state(self.server)["phase"]), (2, "eingesetzt"))
        confirm(self.server)
        self.assertIsNone(apply_pending(self.server))

    def test_only_two_old_profiles_are_kept(self):
        for stamp in ("20260101-000000", "20260102-000000", "20260103-000000"):
            (self.server.parent / f"profil-bis-{stamp}").mkdir()
        (self.server.parent / "anderes").mkdir()
        work_folder(self.server).mkdir()
        receiver_module.write_state(self.server, phase="eingesetzt", id="x", alt="profil-bis-20260103-000000")
        confirm(self.server)
        self.assertEqual(sorted(path.name for path in self.server.parent.iterdir()),
                         ["abgleich", "anderes", "letzter-abgleich", "profil", "profil-bis-20260102-000000", "profil-bis-20260103-000000"])

    def test_receiver_rejects_damaged_or_foreign_parts(self):
        receiver = SyncReceiver(self.server, "abc", lambda: self.fail("kein Neustart"))
        content = b"kein sqlite"
        entry = [hashlib.sha256(content).hexdigest(), len(content)]
        started = receiver.begin({"v10.sqlite": entry, "neu.json": entry}, receiver.status()["stand"])
        self.assertEqual(started["fehlt"], ["v10.sqlite", "neu.json"])
        receiver.receive(started["id"], [["neu.json", 0, 11]], zlib.compress(content))
        packed = zlib.compress(content)
        for segments, payload in (([["hintergrund.json", 0, 11]], packed), ([["v10.sqlite", 0, 12]], packed), ([["v10.sqlite", 0, 5]], packed),
                                  ([["v10.sqlite", 0, 11]], packed[:-3]), ([["v10.sqlite", 0, 11]], b"x"), ([], packed), ([["v10.sqlite", -1, 11]], packed)):
            with self.subTest(segments=segments), self.assertRaises(SyncError):
                receiver.receive(started["id"], segments, payload)
        with self.assertRaises(SyncError):
            receiver.receive("fremd", [["v10.sqlite", 0, 11]], packed)
        receiver.receive(started["id"], [["v10.sqlite", 0, 11]], packed)
        with self.assertRaises(SyncError):       # doppelt gesendeter Teil
            receiver.receive(started["id"], [["neu.json", 0, 11]], packed)
        receiver.finish(started["id"])
        self.until(lambda: receiver.progress()["phase"] == "fehler")
        self.assertIn("Datenbank", receiver.progress()["text"])
        self.assertEqual(self.count(self.server), 1)

    def test_changed_blocks_cover_growth_and_shrinking(self):
        folder = self.pc.parent
        for old, new in ((b"a" * 200_000, b"a" * 70_000 + b"b" + b"a" * 300_000), (b"a" * 200_000, b"a" * 70_000), (b"", b"x")):
            with self.subTest(old=len(old), new=len(new)):
                (folder / "alt").write_bytes(old[:len(new)])
                (folder / "neu").write_bytes(new)
                parts = ServerSyncClient._changed(folder / "neu", len(new), client_module.profile.block_hashes(folder / "alt"))
                result = bytearray(old[:len(new)].ljust(len(new), b"\0"))
                for segments, data in ServerSyncClient._batches([("n", folder / "neu", *part) for part in parts]):
                    position = 0
                    for _name, offset, length in segments:
                        result[offset:offset + length] = data[position:position + length]
                        position += length
                self.assertEqual(bytes(result), new)

    def test_newer_database_and_missing_document_are_refused(self):
        self.start()
        (self.pc / "documents" / "neu.pdf").unlink()
        client, job = self.compared()
        client.transfer(job.id)
        self.assertIn("Beleg", self.wait(client, "fehler").text)
        with closing(SQLiteStore(self.pc / "v10.sqlite").connect()) as connection:
            connection.execute("PRAGMA user_version=9999")
        self.assertIn("portman-aktualisieren", self.compared()[1].text)

    def test_page_on_pc_and_server(self):
        self.start()
        workflow = ImportWorkflow(SQLiteStore(self.pc / "v10.sqlite"), self.pc)
        self.addCleanup(workflow.close)
        sync = ServerSyncClient(self.pc, "pc1", self.code, self.vault)
        browser = create_app(workflow, server_sync=sync).test_client()
        self.assertEqual(browser.get("/neu/server-abgleich/empfang/status", base_url=BASE).status_code, 404)   # der PC nimmt nie Daten an
        text = browser.get("/neu/server-abgleich", base_url=BASE).get_data(as_text=True)
        self.assertIn("Stände vergleichen", text)
        with browser.session_transaction(base_url=BASE) as session:
            token = session["v10_csrf_token"]

        def post(path, **fields):
            return browser.post(path, base_url=BASE, headers={"Origin": BASE}, data={"_csrf_token": token, **fields})
        self.assertEqual(browser.post("/neu/server-abgleich/vergleich", base_url=BASE, data={}).status_code, 403)
        self.assertEqual(post("/neu/server-abgleich/vergleich", adresse="http://192.168.1.50", kennwort="x").status_code, 400)
        add_booking(self.pc, "e2", add_account(self.pc, "Giro <A>"), "-1234.5", purpose="Beispielkauf")
        self.assertEqual(post("/neu/server-abgleich/vergleich", adresse=self.address, kennwort="geheim-123").status_code, 303)
        job = self.wait(sync, "bereit", "fehler")
        text = browser.get("/neu/server-abgleich", base_url=BASE).get_data(as_text=True)
        self.assertIn("Kontobuchung: Giro &lt;A&gt; · Beispielkauf", text)
        self.assertIn("−1.234,50 EUR", text)
        self.assertIn("Dem Server fehlt 1 Beleg (", text)
        self.assertIn("Einstellungen mit anderem Inhalt: Kursmarken", text)
        self.assertIn("Was soll übertragen werden?", text)
        self.assertEqual(text.count('name="teil"'), 4)
        self.assertNotIn("gesperrt: Der Server", text)
        self.assertNotIn("geheim-123", text)
        self.assertEqual(post("/neu/server-abgleich/uebertragen", vorgang="falsch").status_code, 400)
        self._setting(self.server, '{"Server": 1}', "kursmarken.json")
        sync.compare(self.address, "geheim-123")
        self.wait(sync, "bereit", "fehler")
        text = browser.get("/neu/server-abgleich", base_url=BASE).get_data(as_text=True)
        self.assertIn('value="einstellungen" disabled', text)
        self.assertIn("die dieser PC nicht kennt (Kursmarken)", text)
        self.assertIn("Jetzt zum Server übertragen", text)
        log_change(self.server, "event", "e1")
        sync.compare(self.address, "geheim-123")
        job = self.wait(sync, "bereit", "fehler")
        text = browser.get("/neu/server-abgleich", base_url=BASE).get_data(as_text=True)
        self.assertIn("Übertragung gesperrt: Der Server hat neuere Daten als dieser PC.", text)
        self.assertIn("Nur dort gibt es: 1 Buchungen.", text)
        self.assertNotIn("Jetzt zum Server übertragen", text)
        self.assertNotIn("bekommt die Fassung dieses PCs", text)
        refused = post("/neu/server-abgleich/uebertragen", vorgang=job.id, verwerfen="1")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("gesperrt, weil sie dort verloren gingen", refused.get_data(as_text=True))
        fragment = browser.get("/neu/server-abgleich/lauf", base_url=BASE, headers={"HX-Request": "true"}).get_data(as_text=True)
        self.assertNotIn("<html", fragment)
        server_page = create_app(self.workflow, sync_receiver=self.receiver).test_client().get("/neu/server-abgleich", base_url=BASE).get_data(as_text=True)
        self.assertIn("Dieser Portman ist der Server", server_page)
        self.assertNotIn('name="kennwort"', server_page)


if __name__ == "__main__":
    unittest.main()
