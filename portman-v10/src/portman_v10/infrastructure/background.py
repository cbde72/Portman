"""Hintergrunddienst (docs/Hintergrunddienst.md, Stufe 1): Kurse abrufen und Belegordner nach neuen PDFs durchsuchen.

Grundsatz „prüfen vor buchen“: Der Ordnerlauf legt nur Importvorschauen an, übernommen wird ausschließlich durch den
Nutzer. Alle Schreibzugriffe laufen über die Anwendungsschnittstelle (``ApplicationService``)."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from threading import Event, Lock, Thread, current_thread
from typing import Callable

from portman_v10.application.contracts import (
    ApplicationError, ApplicationService, BackgroundImport, BackgroundRun, BackgroundStatus, DocumentUpload, ErrorCode,
    ImportStart, OnlineSyncSource, normalize_source_folder,
)

logger = logging.getLogger(__name__)

SETTINGS_FILE = "hintergrund.json"
STATE_DIR = "hintergrund"
LOG_FILE = "protokoll.jsonl"
LEDGER_FILE = "belege.json"
LOG_ROTATE_BYTES = 1024 * 1024
OPEN_STATES = ("queued", "running", "needs_review")
LOCK_RETRY_DELAYS = (2.0, 4.0, 8.0)


@dataclass(frozen=True)
class BackgroundSettings:
    folders: tuple[Path, ...] = ()
    folder_minutes: int = 15
    prices_enabled: bool = True
    price_minutes: int = 360
    problem: str | None = None  # Lesefehler der Einstellungsdatei

    @classmethod
    def load(cls, data_dir: Path) -> "BackgroundSettings":
        path = data_dir / SETTINGS_FILE
        if not path.is_file():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("Objekt erwartet")
            folders = raw.get("belegordner", [])
            if not isinstance(folders, list) or not all(isinstance(item, str) and item.strip() for item in folders):
                raise ValueError("„belegordner“ muss eine Liste von Pfaden sein")
            return cls(tuple(Path(item).expanduser() for item in folders),
                       max(1, int(raw.get("ordner_minuten", 15))),
                       bool(raw.get("kurse", True)),
                       max(15, int(raw.get("kurse_minuten", 360))))
        except (OSError, ValueError, TypeError) as error:
            return cls(problem=f"{SETTINGS_FILE} ist nicht lesbar: {error}")


def is_database_locked(error: BaseException | None) -> bool:
    """Wahr, wenn irgendwo in der Ursachenkette „database is locked“ steht (auch eingepackt als ApplicationError)."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, sqlite3.OperationalError) and "locked" in str(error).casefold():
            return True
        error = error.__cause__ or error.__context__
    return False


def with_lock_retry(call: Callable, sleep: Callable[[float], None], delays=LOCK_RETRY_DELAYS):
    """Bei gesperrter Datenbank nach 2/4/8 s erneut versuchen; andere Fehler sofort weiterreichen."""
    for delay in (*delays, None):
        try:
            return call()
        except Exception as error:
            if delay is None or not is_database_locked(error):
                raise
            logger.info("Datenbank gesperrt, neuer Versuch in %s s", delay)
            sleep(delay)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class _Ledger:
    """Gedächtnis des Ordnerlaufs: SHA-256 → Fund; Importe des Ordnerlaufs (neueste zuletzt)."""
    documents: dict = field(default_factory=dict)
    imports: list = field(default_factory=list)


class BackgroundRunner:
    """Ein Daemon-Thread; jeder Auftrag hat sein Intervall. Die Einstellungen werden je Takt neu gelesen."""

    def __init__(self, service: ApplicationService, data_dir: str | Path, *, online_sources: tuple[OnlineSyncSource, ...] = (),
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 today: Callable[[], date] = date.today, settle_seconds: float = 30.0, start_delay: float = 20.0,
                 tick_seconds: float = 30.0):
        self.service = service
        self.data_dir = Path(data_dir)
        self.state_dir = self.data_dir / STATE_DIR
        self.online_sources = online_sources
        self._sleep, self._clock, self._today = sleep, clock, today
        self.settle_seconds, self.start_delay, self.tick_seconds = settle_seconds, start_delay, tick_seconds
        self._lock = Lock()
        self._log_lock = Lock()
        self._stop = Event()
        self._thread: Thread | None = None
        self._last: dict[str, float] = {}

    # Lebenszyklus -------------------------------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = Thread(target=self._loop, name="portman-v10-hintergrund", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 30.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _wait(self, seconds: float) -> None:
        # Wiederholungswartezeit bricht beim Beenden ab, damit „Beenden“ nicht bis zu 14 s hängt.
        if current_thread() is self._thread:
            self._stop.wait(seconds)
        else:
            self._sleep(seconds)

    def _loop(self) -> None:
        if self._stop.wait(self.start_delay):
            return
        self.run_online()
        while not self._stop.is_set():
            try:
                self.run_due()
            except Exception:  # der Thread darf nie still sterben
                logger.exception("Hintergrundlauf fehlgeschlagen")
            self._stop.wait(self.tick_seconds)

    def run_due(self) -> list[BackgroundRun]:
        settings = BackgroundSettings.load(self.data_dir)
        done = []
        if settings.problem and self._due("einstellungen", 60):
            done.append(self._record(BackgroundRun("ordner", _now(), _now(), "fehler", settings.problem)))
        if settings.folders and self._due("ordner", settings.folder_minutes * 60):
            done.append(self.run_folders(settings))
        if settings.prices_enabled and self._due("kurse", settings.price_minutes * 60):
            done.append(self.run_prices())
        return done

    def _due(self, task: str, interval: float) -> bool:
        now = self._clock()
        last = self._last.get(task)
        if last is not None and now - last < interval:
            return False
        self._last[task] = now
        return True

    # Aufträge -----------------------------------------------------------------------------------------------------
    def run_prices(self) -> BackgroundRun:
        started = _now()
        try:
            result = with_lock_retry(lambda: self.service.fetch_api_prices(self._today()), self._wait)
        except Exception as error:
            return self._record(BackgroundRun("kurse", started, _now(), "fehler", _error_text(error)))
        if result.get("api_url") is None:
            return self._record(BackgroundRun("kurse", started, _now(), "nicht_eingerichtet",
                                              "Keine Kurs-API eingerichtet (PORTMAN_V10_FX_API_URL)."))
        if result.get("unreachable"):
            return self._record(BackgroundRun("kurse", started, _now(), "fehler", "Kurs-API nicht erreichbar."))
        counts = tuple((key, int(result[key])) for key in ("saved", "missing", "rates", "without_rate") if key in result)
        return self._record(BackgroundRun("kurse", started, _now(), "ok",
                                          f"{result.get('saved', 0)} Kurse, {result.get('rates', 0)} Wechselkurse gespeichert.", counts))

    def run_online(self) -> BackgroundRun:
        """Stufe 1: nur Platzhalter. Online-Abgleich läuft nie unbeaufsichtigt (TAN/SCA durch den Nutzer)."""
        if not self.online_sources:
            return self._record(BackgroundRun("online", _now(), _now(), "nicht_eingerichtet", "Online-Abgleich ist noch nicht angebunden."))
        return self._record(BackgroundRun("online", _now(), _now(), "uebersprungen",
                                          "Online-Abgleich braucht die Bestätigung des Nutzers und läuft nicht im Hintergrund."))

    def run_folders(self, settings: BackgroundSettings | None = None) -> BackgroundRun:
        settings = settings or BackgroundSettings.load(self.data_dir)
        started = _now()
        counts = {"neu": 0, "bekannt": 0, "in_arbeit": 0, "abgelehnt": 0, "fehlende_ordner": 0}
        problems: list[str] = []
        try:
            with self._lock:
                ledger = self._load_ledger()
                fresh: list[tuple[str, str, str]] = []  # (sha256, document_id, Ordnerkennung)
                for folder in settings.folders:
                    if not folder.is_dir():
                        counts["fehlende_ordner"] += 1
                        problems.append(f"Ordner fehlt: {folder.name or folder}")
                        continue
                    label = normalize_source_folder(folder.name) or "Belegordner"
                    for path in sorted(item for item in folder.iterdir() if item.suffix.casefold() == ".pdf" and item.is_file()):
                        self._scan_file(path, label, ledger, fresh, counts, problems)
                # Hochgeladene, aber noch nicht gestartete Belege (z. B. Abbruch beim letzten Lauf) mitnehmen.
                known_fresh = {digest for digest, _, _ in fresh}
                for digest, entry in ledger.documents.items():
                    if entry.get("status") == "hochgeladen" and digest not in known_fresh:
                        fresh.append((digest, entry["document_id"], entry.get("ordner") or "Belegordner"))
                try:
                    if fresh:
                        self._start_preview(fresh, ledger)
                finally:
                    self._save_ledger(ledger)
        except Exception as error:
            return self._record(BackgroundRun("ordner", started, _now(), "fehler", _error_text(error), tuple(counts.items())))
        message = f"{counts['neu']} neue Belege zur Prüfung, {counts['bekannt']} bekannt übersprungen."
        if counts["in_arbeit"]:
            message += f" {counts['in_arbeit']} Dateien werden noch geschrieben."
        if problems:
            message += " " + "; ".join(problems[:5])
        outcome = "fehler" if counts["fehlende_ordner"] == len(settings.folders) and settings.folders else "ok"
        return self._record(BackgroundRun("ordner", started, _now(), outcome, message, tuple(counts.items())))

    def _scan_file(self, path: Path, label: str, ledger: _Ledger, fresh: list, counts: dict, problems: list) -> None:
        try:
            stat = path.stat()
            if time.time() - stat.st_mtime < self.settle_seconds:
                counts["in_arbeit"] += 1
                return
            content = path.read_bytes()
        except OSError as error:
            counts["abgelehnt"] += 1
            problems.append(f"{path.name}: nicht lesbar ({error.strerror or error})")
            return
        digest = sha256(content).hexdigest()
        if digest in ledger.documents:
            counts["bekannt"] += 1
            return
        found_at = _now()
        if with_lock_retry(lambda: self.service.find_document_by_sha256(digest), self._wait) is not None:
            ledger.documents[digest] = {"datei": path.name, "gefunden": found_at, "status": "bereits_gespeichert"}
            counts["bekannt"] += 1
            return
        try:
            result = with_lock_retry(lambda: self.service.upload_document(DocumentUpload(path.name, content)), self._wait)
        except ApplicationError as error:
            if is_database_locked(error):
                raise
            # Abgelehnte Datei (z. B. verschlüsselt, kein PDF) nicht jede Viertelstunde erneut versuchen.
            ledger.documents[digest] = {"datei": path.name, "gefunden": found_at, "status": f"abgelehnt:{error.code}"}
            counts["abgelehnt"] += 1
            problems.append(f"{path.name}: {error.message}")
            return
        if result.identical_content_already_stored:
            ledger.documents[digest] = {"datei": path.name, "gefunden": found_at, "status": "bereits_gespeichert"}
            counts["bekannt"] += 1
            return
        ledger.documents[digest] = {"datei": path.name, "gefunden": found_at, "status": "hochgeladen",
                                    "document_id": result.document.document_id, "ordner": label}
        # Sofort sichern: bricht der Importstart ab, holt der nächste Lauf den Beleg nach statt ihn als bekannt zu übergehen.
        self._save_ledger(ledger)
        fresh.append((digest, result.document.document_id, label))
        counts["neu"] += 1

    def _start_preview(self, fresh: list[tuple[str, str, str]], ledger: _Ledger) -> None:
        document_ids = tuple(document_id for _, document_id, _ in fresh)
        try:
            job = with_lock_retry(lambda: self.service.start_import(ImportStart(
                document_ids, source_folders=tuple((document_id, label) for _, document_id, label in fresh))), self._wait)
        except ApplicationError as error:
            if error.code != ErrorCode.NOT_FOUND:
                raise
            # Ein Dokument ist aus der Ablage verschwunden: nicht endlos erneut starten.
            for digest, _, _ in fresh:
                ledger.documents[digest]["status"] = "fehlt"
            raise
        started = _now()
        for digest, _, _ in fresh:
            ledger.documents[digest].update(status="vorschau", import_id=job.import_id)
        ledger.imports.append({"import_id": job.import_id, "gestartet": started,
                               "dateien": [ledger.documents[digest]["datei"] for digest, _, _ in fresh]})

    # Anzeige ------------------------------------------------------------------------------------------------------
    def get_background_status(self, limit: int = 20) -> BackgroundStatus:
        settings = BackgroundSettings.load(self.data_dir)
        with self._lock:
            ledger = self._load_ledger()
        imports, pending = [], 0
        # Offene Belege über alle Ordnerimporte zählen; angezeigt werden nur die neuesten ``limit``.
        for position, entry in enumerate(reversed(ledger.imports)):
            try:
                state = self.service.get_job_for_import(entry["import_id"]).state
            except ApplicationError:
                state = None
            files = tuple(entry.get("dateien", ()))
            if state in OPEN_STATES:
                pending += len(files)
            if position < limit:
                imports.append(BackgroundImport(entry["import_id"], entry["gestartet"], files, state))
        return BackgroundStatus(self.running, tuple(str(folder) for folder in settings.folders), self._read_runs(limit),
                                tuple(imports), pending)

    # Ablage -------------------------------------------------------------------------------------------------------
    def _record(self, run: BackgroundRun) -> BackgroundRun:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_dir / LOG_FILE
        line = json.dumps({"auftrag": run.task, "beginn": run.started_at, "ende": run.finished_at, "ergebnis": run.outcome,
                           "meldung": run.message, "zaehler": dict(run.counts)}, ensure_ascii=False)
        with self._log_lock:
            if path.is_file() and path.stat().st_size > LOG_ROTATE_BYTES:
                os.replace(path, path.with_suffix(".jsonl.1"))
            with path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line + "\n")
        logger.info("Hintergrundlauf %s: %s – %s", run.task, run.outcome, run.message)
        return run

    def _read_runs(self, limit: int) -> tuple[BackgroundRun, ...]:
        path = self.state_dir / LOG_FILE
        if not path.is_file():
            return ()
        with self._log_lock:
            lines = path.read_text(encoding="utf-8").splitlines()
        runs = []
        for line in reversed(lines):
            try:
                raw = json.loads(line)
                runs.append(BackgroundRun(raw["auftrag"], raw["beginn"], raw.get("ende"), raw["ergebnis"], raw.get("meldung", ""),
                                          tuple((str(key), int(value)) for key, value in (raw.get("zaehler") or {}).items())))
            except (ValueError, KeyError, TypeError):
                continue
            if len(runs) >= limit:
                break
        return tuple(runs)

    def _load_ledger(self) -> _Ledger:
        path = self.state_dir / LEDGER_FILE
        if not path.is_file():
            return _Ledger()
        raw = json.loads(path.read_text(encoding="utf-8"))
        return _Ledger(dict(raw.get("dokumente", {})), list(raw.get("importe", [])))

    def _save_ledger(self, ledger: _Ledger) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_dir / LEDGER_FILE
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"dokumente": ledger.documents, "importe": ledger.imports}, ensure_ascii=False, indent=1),
                             encoding="utf-8")
        os.replace(temporary, path)


def _error_text(error: BaseException) -> str:
    if is_database_locked(error):
        return "Datenbank blieb gesperrt; nächster Lauf versucht es erneut."
    if isinstance(error, ApplicationError):
        return error.message
    return f"{type(error).__name__}: {error}"
