"""Portman V10 als Windows-Hintergrundanwendung (docs/Hintergrunddienst.md, Stufe 1).

Kompositionswurzel wie ``web.server.main``: Store, Workflow, Web-App und Hintergrunddienst. Webserver waitress auf
127.0.0.1, Tray-Symbol (pystray) mit „Web-GUI öffnen“ (bisherige Oberfläche), „Web-GUI Neu“, „Status“, „Neu starten“, „Beenden“. Ein zweiter Start desselben Profils öffnet nur
den Browser. Start ohne Konsole: ``pythonw -m portman_v10.tray`` (siehe ``start_v10_tray.ps1``).

Menü „Datenbank“ (Nutzerauftrag 15. Dezember 2026): wählt unter den Profilordnern in ``data/`` (Ordner mit
``v10.sqlite``) das zu benutzende; die Wahl wird in ``data/tray-profil.json`` gemerkt und der Tray startet mit dem
neuen Profil neu. Ein ausdrückliches ``--profil`` bzw. ``PORTMAN_V10_WEB_DATA`` geht der gemerkten Wahl vor."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from threading import Event, Thread

from portman_v10.application.contracts import BackgroundStatus

logger = logging.getLogger("portman_v10.tray")

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
HOST = "127.0.0.1"
ERROR_ALREADY_EXISTS = 183
RESTART_WAIT_SECONDS = 20.0
PORT_WAIT_SECONDS = 90.0      # Server-Abgleich: so lange darf der Port nach dem Neustart noch belegt sein
EXIT_RESTART = 75
OUTCOME_TEXT = {"ok": "ok", "fehler": "Fehler", "nicht_eingerichtet": "nicht eingerichtet", "uebersprungen": "übersprungen"}
TASK_TEXT = {"kurse": "Kurse", "ordner": "Belegordner", "online": "Online-Abgleich", "rechnen": "Ansichten vorberechnen", "historie": "Historische Ansichten"}
DATA_ROOT = PACKAGE_ROOT / "data"
CHOICE_FILE = "tray-profil.json"
DATABASE_FILE = "v10.sqlite"
COURSE_SERVER_URL = "http://192.168.22.81:8765"
COURSE_API_URL = COURSE_SERVER_URL + "/api/v1"


def configure_course_api_environment(environ=os.environ) -> None:
    """Setzt den lokalen Dataserver, lässt aber eine eigene, ausdrücklich konfigurierte URL bestehen."""
    defaults = {
        "PORTMAN_V10_DATASERVER_URL": COURSE_SERVER_URL,
        "PORTMAN_V10_FX_API_URL": COURSE_API_URL,
        "PORTMAN_V10_FACTSHEET_API_URL": COURSE_SERVER_URL,
    }
    previous = {
        "PORTMAN_V10_DATASERVER_URL": {"http://gotify:8765"},
        "PORTMAN_V10_FX_API_URL": {"http://gotify:8765/api/v1", "http://gotify:8765"},
        "PORTMAN_V10_FACTSHEET_API_URL": {"http://gotify:8765"},
    }
    for key, default in defaults.items():
        current = environ.get(key, "").strip().rstrip("/")
        if not current or current in previous[key]:
            environ[key] = default


def list_profiles(root: Path, current: Path | None = None) -> list[Path]:
    """Profilordner direkt unter ``root`` mit einer V10-Datenbank, nach Name; das laufende Profil immer dabei.
    Sicherungsdateien (``v10.vor-*.sqlite``) sind keine Profile und werden nie angeboten."""
    found = []
    if root.is_dir():
        found = [path.resolve() for path in root.iterdir() if path.is_dir() and (path / DATABASE_FILE).is_file()]
    if current is not None and current.resolve() not in found:
        found.append(current.resolve())
    return sorted(found, key=lambda path: path.name.casefold())


def load_choice(root: Path) -> Path | None:
    """Gemerkte Profilwahl; fehlende, kaputte oder nicht mehr vorhandene Wahl = keine."""
    try:
        value = json.loads((root / CHOICE_FILE).read_text(encoding="utf-8")).get("profil")
    except (OSError, ValueError, AttributeError):
        return None
    path = Path(value) if isinstance(value, str) and value else None
    return path.resolve() if path is not None and (path / DATABASE_FILE).is_file() else None


def save_choice(root: Path, profile: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / (CHOICE_FILE + ".tmp")
    temporary.write_text(json.dumps({"profil": str(profile.resolve())}, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(root / CHOICE_FILE)


def default_profile(root: Path = DATA_ROOT) -> Path:
    """Ohne ausdrückliches Profil: Umgebungsvariable, sonst gemerkte Tray-Wahl, sonst ``data/web-test``."""
    if os.environ.get("PORTMAN_V10_WEB_DATA"):
        return Path(os.environ["PORTMAN_V10_WEB_DATA"])
    return load_choice(root) or root / "web-test"


class SingleInstance:
    """Benannter Windows-Mutex je Profil und Port. Andere Systeme: keine Sperre (nur Windows ist Zielplattform)."""

    def __init__(self, data_dir: Path, port: int):
        key = hashlib.sha256(f"{str(data_dir).casefold()}|{port}".encode("utf-8")).hexdigest()[:24]
        self.name = f"Local\\PortmanV10-{key}"
        self._handle = None

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        handle = kernel32.CreateMutexW(None, False, self.name)
        if not handle:
            raise OSError(ctypes.get_last_error(), "Einzelinstanz-Sperre konnte nicht angelegt werden")
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle is not None:
            import ctypes
            ctypes.WinDLL("kernel32").CloseHandle(self._handle)
            self._handle = None


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name == "posix":
            # Wie waitress: Unter Linux bleiben beendete Verbindungen noch eine Minute stehen (TIME_WAIT); der Port ist
            # trotzdem frei. Unter Windows hieße diese Option, einen belegten Port mitzubenutzen.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((HOST, port))
        except OSError:
            return False
    return True


class WebServer:
    """waitress in einem Thread; ohne waitress (nur Entwicklung/Test) der Werkzeug-Server mit Threads."""

    def __init__(self, app, port: int):
        self.port = port
        try:
            from waitress import create_server
        except ImportError:
            from werkzeug.serving import make_server
            self.kind = "werkzeug"
            self._server = make_server(HOST, port, app, threaded=True)
            self._run, self._close = self._server.serve_forever, self._server.shutdown
        else:
            self.kind = "waitress"
            self._server = create_server(app, host=HOST, port=port, threads=8, ident="Portman V10")
            self._run, self._close = self._server.run, self._close_waitress
        self._thread = Thread(target=self._serve, name="portman-v10-web", daemon=True)
        self._stopping = False

    def _serve(self) -> None:
        try:
            self._run()
        except Exception:
            logger.exception("Webserver beendet mit Fehler")

    def _close_waitress(self) -> None:
        # server.close() schließt nur den Lauschsocket; offene Browser-Verbindungen (keep-alive) hielten die
        # Ereignisschleife am Leben. Daher alle Kanäle im Schleifenthread schließen: leere Map beendet loop().
        from waitress import wasyncore
        socket_map = self._server._map
        self._server.trigger.pull_trigger(lambda: wasyncore.close_all(socket_map))
        self._server.task_dispatcher.shutdown(timeout=5)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> bool:
        if not self._stopping:  # zweimal schließen wäre ein Fehler (Weckkanal bereits zu)
            self._stopping = True
            self._close()
        self._thread.join(timeout)
        return not self._thread.is_alive()


def status_text(status: BackgroundStatus, url: str) -> str:
    lines = [f"Portman V10 läuft: {url}"]
    if status.pending_review:
        lines.append(f"{status.pending_review} neue Belege zu prüfen")
    latest = {}
    for run in status.runs:
        latest.setdefault(run.task, run)
    for task, run in latest.items():
        lines.append(f"{TASK_TEXT.get(task, task)}: {OUTCOME_TEXT.get(run.outcome, run.outcome)} ({run.started_at[11:16]})")
    if not status.folders:
        lines.append("Keine Belegordner eingerichtet (hintergrund.json)")
    return "\n".join(lines)


class PortmanTray:
    """Hält Webserver, Hintergrunddienst und Workflow zusammen und beendet sie in umgekehrter Reihenfolge."""

    def __init__(self, data_dir: Path, port: int, *, open_browser: bool = True, start_delay: float = 20.0, receive: bool = False):
        from portman_v10.infrastructure.background import BackgroundRunner
        from portman_v10.infrastructure.import_workflow import ImportWorkflow
        from portman_v10.infrastructure.openfigi import FigiLookup, lookup_enabled
        from portman_v10.infrastructure.result_store import FILE_NAME as RESULT_FILE, ResultStore
        from portman_v10.infrastructure.sqlite_store import SQLiteStore
        from portman_v10.web.server import _git_value, create_app

        self.data_dir, self.port = data_dir, port
        self.url = f"http://{HOST}:{port}/neu/"
        self.classic_url = f"http://{HOST}:{port}/"  # bisherige Oberfläche
        self.open_browser = open_browser
        self.stopped = Event()
        self._stop_wanted = Event()   # Beenden aus einem anderen Thread; heruntergefahren wird im Hauptthread
        self.restart_requested = False
        self.next_profile: Path | None = None  # vom Menü „Datenbank“ gewählt; main() startet damit neu
        branch = os.environ.get("PORTMAN_V10_BRANCH", _git_value("branch", "--show-current"))
        commit = os.environ.get("PORTMAN_V10_COMMIT", _git_value("rev-parse", "--short", "HEAD"))
        figi_lookup = FigiLookup(data_dir / "openfigi", enabled=lookup_enabled(), api_key=os.environ.get("PORTMAN_V10_OPENFIGI_KEY") or None)
        self.workflow = ImportWorkflow(SQLiteStore(data_dir / "v10.sqlite"), data_dir, figi_lookup=figi_lookup,
                                       result_store=ResultStore(data_dir / RESULT_FILE))
        # Stufe 3: Ansichten zeigen bis zur Neuberechnung den alten Stand mit Hinweis; der Hintergrund rechnet nach.
        self.workflow.serve_stale_results = True
        self.background = BackgroundRunner(self.workflow, data_dir, start_delay=start_delay, notify=self.notify, precompute=True, historical=True)
        from portman_v10.infrastructure.server_sync_client import ServerSyncClient
        from portman_v10.infrastructure.server_sync_receiver import SyncReceiver
        code = self.workflow._result_code   # Commits unterscheiden sich nach jedem Merge, der Rechencode nicht
        sync = {"sync_receiver": SyncReceiver(data_dir, commit, self.restart_with_new_data, code)} if receive else {"server_sync": ServerSyncClient(data_dir, commit, code)}
        app = create_app(self.workflow, branch=branch, commit=commit, profile=f"Hintergrundprofil · {data_dir / 'v10.sqlite'}",
                         background=self.background, xray_prefetch=True, **sync)
        self.server = WebServer(app, port)
        self._icon = None

    def start(self) -> None:
        self.server.start()
        self.background.start()
        logger.info("Portman V10 gestartet (%s, %s)", self.url, self.server.kind)
        if self.open_browser:
            webbrowser.open(self.url)

    def status(self) -> str:
        return status_text(self.background.get_background_status(10), self.url)

    def open_log(self) -> None:
        """Öffnet das Tray-Protokoll mit der unter Windows zugeordneten Textanwendung."""
        path = self.data_dir / "hintergrund" / "tray.log"
        if not path.is_file():
            self.notify("Die Tray-Logdatei wurde noch nicht angelegt")
            return
        try:
            os.startfile(str(path))
        except (AttributeError, OSError):
            logger.exception("Tray-Logdatei konnte nicht geöffnet werden")
            self.notify("Die Tray-Logdatei konnte nicht geöffnet werden")

    def notify(self, text: str) -> None:
        """Benachrichtigung aus dem Hintergrund-Thread (z. B. neue Belege); ohne Symbol nur im Protokoll."""
        icon = self._icon
        if icon is None:
            logger.info("Hinweis: %s", text)
            return
        icon.notify(f"{text}. Prüfen unter {self.url}hintergrund"[:250], "Portman V10")

    def restart(self) -> None:
        """Alles sauber beenden; main() startet danach einen neuen Prozess (lädt auch geänderten Code neu)."""
        self.restart_requested = True
        self.request_stop()

    def restart_with_new_data(self) -> None:
        """Vom Empfang des Server-Abgleichs: Hauptthread beendet geordnet, der nächste Start setzt die Daten ein."""
        time.sleep(3)   # der PC soll den Stand „startet neu“ noch abholen können
        self.restart_requested = True
        self._stop_wanted.set()

    def switch_profile(self, profile: Path) -> None:
        """Menü „Datenbank“: Wahl merken und mit dem neuen Profil neu starten; das laufende Profil ändert nichts."""
        if profile.resolve() == self.data_dir.resolve():
            return
        save_choice(DATA_ROOT, profile)
        logger.info("Datenbank gewechselt: %s", profile / DATABASE_FILE)
        self.next_profile = profile.resolve()
        self.restart()

    def profile_menu_items(self, pystray):
        """Untermenü „Datenbank“: je Profilordner ein Auswahlpunkt, das laufende Profil angehakt."""
        def choose(profile):
            return lambda icon, item: self.switch_profile(profile)
        current = self.data_dir.resolve()
        for profile in list_profiles(DATA_ROOT, current):
            yield pystray.MenuItem(profile.name, choose(profile), checked=lambda item, profile=profile: profile == current, radio=True)

    def request_stop(self) -> None:
        """Aus dem Tray-Menü: Symbol sofort entfernen; das eigentliche Beenden läuft danach im Hauptthread,
        damit die Ereignisschleife des Symbols nicht blockiert."""
        if self._icon is not None:
            self._icon.stop()
        else:
            self.shutdown()

    def shutdown(self) -> None:
        if self.stopped.is_set():
            return
        self.stopped.set()
        logger.info("Portman V10 wird beendet")
        self.background.stop()
        if not self.server.stop():
            logger.warning("Webserver hat sich nicht rechtzeitig beendet")
        # Ein laufender Import darf das Beenden nicht unbegrenzt aufhalten; die Jobs sind dauerhaft gespeichert
        # und werden beim nächsten Start als unterbrochen markiert.
        closer = Thread(target=self.workflow.close, name="portman-v10-close", daemon=True)
        closer.start()
        closer.join(15.0)
        if closer.is_alive():
            logger.warning("Importverarbeitung läuft noch; Beenden wartet nicht länger")
        logger.info("Portman V10 beendet")

    # Tray -------------------------------------------------------------------------------------------------------
    def run_with_icon(self) -> None:
        import pystray
        menu = pystray.Menu(
            # Beide Oberflächen (Nutzerauftrag 14. Dezember 2026); Doppelklick öffnet weiter die neue.
            pystray.MenuItem("Web-GUI öffnen", lambda: webbrowser.open(self.classic_url)),
            pystray.MenuItem("Web-GUI Neu", lambda: webbrowser.open(self.url), default=True),
            pystray.MenuItem("Status", lambda icon: icon.notify(self.status()[:250], "Portman V10")),
            pystray.MenuItem("Logdatei öffnen", lambda icon: self.open_log()),
            pystray.MenuItem("Datenbank", pystray.Menu(lambda: self.profile_menu_items(pystray))),
            pystray.MenuItem("Neu starten", lambda: self.restart()),
            pystray.MenuItem("Beenden", lambda: self.request_stop()),
        )
        self._icon = pystray.Icon("portman-v10", _icon_image(), "Portman V10", menu)
        self._icon.run()  # blockiert bis icon.stop()
        self._icon = None
        self.shutdown()

    def run_headless(self) -> None:
        """Ohne Tray-Symbol (Test, Server ohne Desktop): bis Strg+C bzw. shutdown()."""
        try:
            while not self.stopped.wait(1.0) and not self._stop_wanted.is_set():
                pass
        except KeyboardInterrupt:
            pass
        self.shutdown()


def _icon_image():
    from PIL import Image, ImageDraw
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((4, 4, 60, 60), radius=12, fill=(37, 99, 235, 255))
    try:
        draw.text((21, 12), "P", fill=(255, 255, 255, 255), font_size=36)
    except TypeError:  # Pillow < 10.1 kennt font_size nicht
        draw.text((28, 26), "P", fill=(255, 255, 255, 255))
    return image


def receives_sync(args) -> bool:
    """Nur der Portman-Server (systemd-Dienst ohne Symbol) nimmt Daten an, nie der PC; Test über Umgebungsvariable."""
    return args.ohne_symbol and (os.environ.get("PORTMAN_V10_EMPFANG") == "1" or (os.name == "posix" and bool(os.environ.get("INVOCATION_ID"))))


def _confirm_sync(data_dir: Path, port: int) -> None:
    """Neue Daten vom PC gelten erst, wenn Portman damit wirklich antwortet; sonst nimmt der nächste Start sie zurück."""
    from portman_v10.infrastructure.server_sync_receiver import confirm, read_state
    if read_state(data_dir).get("phase") != "eingesetzt":
        return
    from urllib.request import urlopen
    for _ in range(60):
        try:
            with urlopen(f"http://{HOST}:{port}/neu/import", timeout=60) as answer:
                if answer.status == 200:
                    return confirm(data_dir)
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError("Portman antwortet mit den neuen Daten nicht")


def _configure_logging(data_dir: Path) -> None:
    log_dir = data_dir / "hintergrund"
    log_dir.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(log_dir / "tray.log", encoding="utf-8")]
    if sys.stderr is not None:  # pythonw hat keine Konsole
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers, force=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="portman_v10.tray", description="Portman V10 im Hintergrund (Tray)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORTMAN_V10_WEB_PORT", "8765")))
    parser.add_argument("--profil", default=None, help="Profilordner (Vorgabe: PORTMAN_V10_WEB_DATA, gemerkte Tray-Wahl, data/web-test)")
    parser.add_argument("--ohne-symbol", action="store_true", help="kein Tray-Symbol (Test/Entwicklung)")
    parser.add_argument("--kein-browser", action="store_true", help="beim Start keinen Browser öffnen")
    parser.add_argument("--neustart", action="store_true", help=argparse.SUPPRESS)  # vom Tray-Neustart gesetzt
    args = parser.parse_args(argv)
    if not args.profil:
        args.profil = str(default_profile())
    data_dir = Path(args.profil).resolve()
    receive, applied = receives_sync(args), None
    if receive:
        from portman_v10.infrastructure.server_sync_receiver import apply_pending
        # Erst einsetzen, wenn der Start gelingen kann: Ein belegter Port sagt nichts über die neuen Daten.
        port_deadline = time.monotonic() + PORT_WAIT_SECONDS
        while not port_is_free(args.port):
            if time.monotonic() >= port_deadline:
                print(f"Port {args.port} ist belegt; Portman startet nicht, die Daten bleiben unverändert", file=sys.stderr)
                return 2
            time.sleep(0.5)
        applied = apply_pending(data_dir)   # vor dem ersten Öffnen einer Datei des Profils
    data_dir.mkdir(parents=True, exist_ok=True)
    configure_course_api_environment()
    _configure_logging(data_dir)
    if applied:
        logger.info("Server-Abgleich: %s", applied)
    url = f"http://{HOST}:{args.port}/neu/"

    instance = SingleInstance(data_dir, args.port)
    # Beim Neustart kann der alte Prozess Sperre und Port noch kurz halten: bis zu RESTART_WAIT_SECONDS warten.
    deadline = time.monotonic() + (RESTART_WAIT_SECONDS if args.neustart else 0)
    acquired = instance.acquire()
    while not acquired and time.monotonic() < deadline:
        time.sleep(0.5)
        acquired = instance.acquire()
    if not acquired:
        logger.info("Portman V10 läuft bereits für dieses Profil; öffne nur den Browser")
        if not args.kein_browser:
            webbrowser.open(url)
        return 0
    restart = False
    try:
        while not port_is_free(args.port) and time.monotonic() < deadline:
            time.sleep(0.5)
        if not port_is_free(args.port):
            logger.error("Port %s ist belegt (z. B. durch start_v10_web.ps1); Hintergrundanwendung startet nicht", args.port)
            return 2
        tray = PortmanTray(data_dir, args.port, open_browser=not args.kein_browser, receive=receive)
        tray.start()
        if receive:
            _confirm_sync(data_dir, args.port)
        if args.ohne_symbol:
            tray.run_headless()
        else:
            tray.run_with_icon()
        restart = tray.restart_requested
        next_profile = getattr(tray, "next_profile", None)
        if next_profile is not None:
            args.profil = str(next_profile)
        if restart and receive:
            restart = False   # systemd startet den Dienst nach diesem Rückgabewert selbst neu (Restart=on-failure)
            return EXIT_RESTART
        return 0
    except Exception:
        logger.exception("Portman V10 konnte nicht gestartet werden")
        return 1
    finally:
        instance.release()
        if restart:
            spawn_restart(args)


def spawn_restart(args) -> None:
    """Neuen Prozess mit denselben Einstellungen starten; Sperre ist bereits freigegeben. Kein erneutes Browserfenster."""
    command = [_gui_python(), "-m", "portman_v10.tray", "--profil", str(Path(args.profil).resolve()), "--port", str(args.port),
               "--kein-browser", "--neustart"]
    if args.ohne_symbol:
        command.append("--ohne-symbol")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    logger.info("Portman V10 wird neu gestartet")
    # Branch und Commit setzt das Startskript nur einmal; nach dem Neustart gilt der dann ausgecheckte Stand.
    environment = {key: value for key, value in os.environ.items() if key not in ("PORTMAN_V10_BRANCH", "PORTMAN_V10_COMMIT")}
    subprocess.Popen(command, cwd=str(PACKAGE_ROOT), env=environment, creationflags=flags, close_fds=True)


def _gui_python() -> str:
    """pythonw bevorzugen, damit auch der neue Prozess ohne Konsole läuft."""
    executable = Path(sys.executable)
    windowless = executable.with_name("pythonw.exe")
    return str(windowless if executable.name.casefold() == "python.exe" and windowless.is_file() else executable)


def _exit_process(code: int) -> None:
    """Nach dem geordneten Beenden: verbliebene Vordergrund-Threads (z. B. eine laufende Rechnung der Oberfläche)
    dürfen den Prozess nicht im Hintergrund weiterleben lassen; sie werden protokolliert."""
    import threading
    remaining = [thread.name for thread in threading.enumerate() if thread is not threading.main_thread() and not thread.daemon and thread.is_alive()]
    if remaining:
        logger.warning("Prozess wird trotz laufender Threads beendet: %s", ", ".join(remaining))
    logging.shutdown()
    os._exit(code)


if __name__ == "__main__":
    _exit_process(main())
