"""Empfang des Server-Abgleichs (V10-404), nur auf dem Portman-Server.

Ablauf: ``begin`` legt neben dem Profil einen neuen Ordner an und übernimmt unveränderte Dateien des bisherigen Profils;
``receive`` ergänzt die fehlenden, bei Datenbanken nur die geänderten Blöcke; ``finish`` prüft alles und startet Portman neu. Getauscht wird erst beim Start
(``apply_pending``), wenn nichts mehr geöffnet ist. Startet Portman mit den neuen Daten nicht, nimmt der nächste Start
das bisherige Profil zurück. Die zwei letzten Profile bleiben als ``profil-bis-…`` liegen, wie bei ``portman-daten``."""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import time
import zlib
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock, Thread
from uuid import uuid4

from portman_v10.application.server_sync import (BATCH_BYTES, DATABASE, GROUPS, KNOWN_SETTINGS, LOCAL_FILES, MAX_BATCH_SEGMENTS, SETTINGS, SyncError, checked_groups,
                                                 checked_manifest, group_of, is_local)
from portman_v10.infrastructure import server_sync_details as details, server_sync_profile as profile
from portman_v10.infrastructure.sqlite_store import SQLiteStore

logger = logging.getLogger("portman_v10.server_sync")
STATE = "stand.json"
MARKER = "letzter-abgleich"     # wie scripts/lxc/daten-einspielen.sh: Datenrevision direkt nach dem Einspielen
RESERVE_BYTES = 500 * 1024 * 1024
KEEP = 2


def work_folder(data_dir: Path) -> Path:
    return data_dir.parent / "abgleich"


def read_state(data_dir: Path) -> dict:
    try:
        value = json.loads((work_folder(data_dir) / STATE).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(data_dir: Path, **values) -> None:
    folder = work_folder(data_dir)
    temporary = folder / f"{STATE}.tmp"
    temporary.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(temporary, folder / STATE)
            return
        except PermissionError:   # Windows: Die Datei wird gerade gelesen
            if attempt == 19:
                raise
            time.sleep(0.05)


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _free_name(data_dir: Path, kind: str) -> str:
    """Noch freier Ordnername; zwei Wechsel in derselben Sekunde erhalten „-2“, „-3“ … und bleiben so in Reihenfolge."""
    name, number = f"{data_dir.name}-{kind}-{_stamp()}", 1
    free = name
    while (data_dir.parent / free).exists():
        number += 1
        free = f"{name}-{number}"
    return free


def apply_pending(data_dir: Path) -> str | None:
    """Vor dem Öffnen der Datenbank: geprüftes Profil einsetzen oder ein nicht gestartetes zurücknehmen."""
    state = read_state(data_dir)
    phase, new = state.get("phase"), work_folder(data_dir) / "neu"
    if phase == "bereit" and new.is_dir():
        state.update(phase="wechsel", alt=_free_name(data_dir, "bis"))
        write_state(data_dir, **state)
        phase = "wechsel"
    if phase == "wechsel":
        old = data_dir.parent / state["alt"]
        if new.is_dir():         # sonst war der Tausch vor einem Abbruch schon fertig
            if data_dir.exists() and not old.exists():
                data_dir.rename(old)
            new.rename(data_dir)
        write_state(data_dir, **state | {"phase": "eingesetzt"})
        return "Neue Daten vom PC eingesetzt"
    if phase == "eingesetzt":    # der letzte Start hat die neuen Daten nie bestätigt
        old = data_dir.parent / state["alt"]
        if old.is_dir():
            if data_dir.exists():
                data_dir.rename(data_dir.parent / _free_name(data_dir, "fehlerhaft"))
            old.rename(data_dir)
            write_state(data_dir, **state | {"phase": "zurueck"})
            return "Portman startete mit den neuen Daten nicht; die bisherigen sind wieder aktiv"
    return None


def confirm(data_dir: Path) -> None:
    """Nach einem gelungenen Start: Abgleich bestätigen und nur die eigenen älteren Kopien entfernen."""
    state = read_state(data_dir)
    if state.get("phase") != "eingesetzt":
        return
    write_state(data_dir, **state | {"phase": "bestaetigt", "am": datetime.now().astimezone().isoformat(timespec="seconds")})
    try:
        marker = data_dir.parent / f"{MARKER}.tmp"
        marker.write_text(f"{profile.revision(SQLiteStore(data_dir / DATABASE))}\n", encoding="utf-8")
        os.replace(marker, data_dir.parent / MARKER)
        for old in sorted(path for path in data_dir.parent.glob(f"{data_dir.name}-bis-*") if path.is_dir())[:-KEEP]:
            shutil.rmtree(old, ignore_errors=True)
    except OSError:
        logger.exception("Nacharbeiten des Abgleichs unvollständig")


class SyncReceiver:
    def __init__(self, data_dir: Path, commit: str, restart, code: str = ""):
        self.data_dir, self.commit, self._restart, self.code = data_dir, commit, restart, code
        self.store = SQLiteStore(data_dir / DATABASE)
        self._lock = Lock()
        self._id: str | None = None
        self._manifest: dict[str, tuple[str, int]] = {}
        self._missing: set[str] = set()
        self._groups = frozenset(GROUPS)
        self._based: set[str] = set()   # Datenbanken, die auf der bisherigen Fassung des Servers aufbauen
        self._key = ""
        self._phase, self._text = "", ""

    @property
    def _new(self) -> Path:
        return work_folder(self.data_dir) / "neu"

    def _own_settings(self) -> dict:
        try:
            base = datetime.fromtimestamp((self.data_dir.parent / MARKER).stat().st_mtime, UTC)
        except OSError:
            base = None
        return profile.own_settings(self.data_dir, base)

    def status(self) -> dict:
        state = read_state(self.data_dir)
        try:
            base = int((self.data_dir.parent / MARKER).read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            base = 0
        return {"seite": asdict(profile.side(self.store, self.commit)), "schema": profile.supported_schema(self.store), "rechencode": self.code,
                "stand": profile.change_key(self.store), "aenderungen": profile.change_rows(self.store, base),
                "letzter": {"id": state.get("id"), "phase": state.get("phase"), "am": state.get("am")}, "eigene_einstellungen": self._own_settings(), "einzelheiten": details.inventory(self.store)}

    def items(self, wanted) -> dict:
        """V10-438: Texte zu einzelnen Einträgen, damit der PC Abweichungen benennen kann."""
        found = details.items(self.store, details.checked_request(wanted))
        return {"eintraege": {area: {key: asdict(item) for key, item in entries.items()} for area, entries in found.items()}}

    def progress(self) -> dict:
        state = read_state(self.data_dir)
        return {"id": self._id, "phase": self._phase, "text": self._text, "letzter": {"id": state.get("id"), "phase": state.get("phase")}}

    def begin(self, raw_manifest, key: str, groups=GROUPS) -> dict:
        """groups: übertragene Teile; von den übrigen bleibt die Fassung des Servers."""
        manifest, groups = checked_manifest(raw_manifest), checked_groups(groups)
        if any(group_of(name) not in groups | {None} for name in manifest):
            raise SyncError("Die Übertragung enthält nicht ausgewählte Daten.")
        if not self._lock.acquire(blocking=False):
            raise SyncError("Auf dem Server läuft gerade ein anderer Abgleich.")
        try:
            if self._phase in {"pruefen", "neustart"}:   # der geprüfte Ordner darf nicht mehr verändert werden
                raise SyncError("Auf dem Server wird gerade ein anderer Abgleich übernommen.")
            self._id, self._phase = None, ""
            work_folder(self.data_dir).mkdir(mode=0o700, exist_ok=True)
            shutil.rmtree(self._new, ignore_errors=True)   # Rest eines abgebrochenen Abgleichs
            missing = [name for name, (digest, size) in manifest.items() if not self._same(name, digest, size)]
            needed = sum(manifest[name][1] for name in missing)
            if shutil.disk_usage(self.data_dir.parent).free < needed + RESERVE_BYTES:
                raise SyncError(f"Auf dem Server ist zu wenig Speicherplatz frei; nötig sind rund {(needed + RESERVE_BYTES) // 10**6} MB.")
            self._new.mkdir(mode=0o700)
            for name in manifest.keys() - set(missing):
                self._adopt(self.data_dir / name, self._new / name)
            self._keep(groups)
            for name in LOCAL_FILES - {SETTINGS}:
                if (self.data_dir / name).is_file():
                    shutil.copyfile(self.data_dir / name, self._new / name)
            blocks = {}
            for name in missing:
                (self._new / name).parent.mkdir(parents=True, exist_ok=True)
                if name.endswith(".sqlite") and (known := self._base(name, manifest[name][1])) is not None:
                    blocks[name] = known
                else:
                    (self._new / name).write_bytes(b"")
            self._id, self._manifest, self._missing, self._based, self._key = uuid4().hex, manifest, set(missing), set(blocks), key
            self._groups = groups
            self._phase, self._text = "empfang", "Daten werden empfangen"
            return {"id": self._id, "fehlt": missing, "bloecke": blocks}
        finally:
            self._lock.release()

    def _keep(self, groups: frozenset[str]) -> None:
        for path in [path for path in self.data_dir.rglob("*") if path.is_file() and not path.is_symlink()]:
            name = path.relative_to(self.data_dir).as_posix()
            if is_local(name) or group_of(name) in groups | {None}:
                continue
            if path.suffix == ".sqlite":
                (self._new / name).parent.mkdir(parents=True, exist_ok=True)
                try:
                    profile.copy_database(path, self._new / name)
                except sqlite3.Error:   # nur Zwischenspeicher; entsteht neu
                    (self._new / name).unlink(missing_ok=True)
            else:
                self._adopt(path, self._new / name)

    def _same(self, name: str, digest: str, size: int) -> bool:
        path = self.data_dir / name
        return (not name.endswith(".sqlite") and path.is_file() and not path.is_symlink() and path.stat().st_size == size
                and profile.file_hash(path) == digest)

    def _base(self, name: str, size: int) -> list[str] | None:
        """Kopie der bisherigen Datenbank als Grundlage; None, wenn es keine brauchbare gibt."""
        source, target = self.data_dir / name, self._new / name
        if not source.is_file() or source.is_symlink():
            return None
        try:
            profile.copy_database(source, target)
        except sqlite3.Error:
            return None
        if target.stat().st_size > size:
            os.truncate(target, size)
        return profile.block_hashes(target)

    @staticmethod
    def _adopt(source: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.suffix == ".pdf":   # Belege ändern sich nie: Verweis statt zweiter Kopie
            try:
                os.link(source, target)
                return
            except OSError:
                pass
        shutil.copyfile(source, target)

    def _require(self, sync_id: str) -> None:
        if not sync_id or sync_id != self._id or self._phase != "empfang":
            raise SyncError("Der Abgleich wurde auf dem Server beendet oder durch einen neuen ersetzt. Bitte neu beginnen.")

    def receive(self, sync_id: str, segments, payload: bytes) -> None:
        """segments: [Name, Position, Länge] in der Reihenfolge der gepackten Daten. Neue Dateien wachsen lückenlos;
        bei Datenbanken werden Blöcke ersetzt; die Prüfsumme am Ende deckt jede Lücke auf."""
        with self._lock:
            self._require(sync_id)
            if not isinstance(segments, list) or not 0 < len(segments) <= MAX_BATCH_SEGMENTS:
                raise SyncError("Ein Teil der Übertragung ist ungültig.")
            for entry in segments:
                if not (isinstance(entry, list) and len(entry) == 3 and isinstance(entry[0], str) and entry[0] in self._missing
                        and all(type(value) is int and value >= 0 for value in entry[1:]) and entry[1] + entry[2] <= self._manifest[entry[0]][1]):
                    raise SyncError("Ein Teil der Übertragung ist ungültig.")
            total = sum(entry[2] for entry in segments)
            if total > BATCH_BYTES:
                raise SyncError("Ein Teil der Übertragung ist zu groß.")
            try:
                unpacker = zlib.decompressobj()
                data = unpacker.decompress(payload, total + 1)
            except zlib.error:
                raise SyncError("Ein Teil der Übertragung ist beschädigt.") from None
            if len(data) != total or not unpacker.eof:
                raise SyncError("Ein Teil der Übertragung ist beschädigt.")
            position = 0
            for name, offset, length in segments:
                with (self._new / name).open("r+b") as stream:
                    end = stream.seek(0, os.SEEK_END)
                    if name in self._based:
                        stream.seek(offset)
                    elif end != offset:
                        raise SyncError("Die Teile der Übertragung passen nicht aneinander. Bitte neu beginnen.")
                    stream.write(memoryview(data)[position:position + length])
                position += length

    def finish(self, sync_id: str) -> None:
        with self._lock:
            self._require(sync_id)
            self._phase, self._text = "pruefen", "Der Server prüft die Daten"
        Thread(target=self._verify, name="portman-v10-abgleich", daemon=True).start()

    def _verify(self) -> None:
        try:
            for name, (digest, size) in self._manifest.items():
                path = self._new / name
                if path.stat().st_size != size or profile.file_hash(path) != digest:
                    raise SyncError(f"Nach der Übertragung unvollständig oder verändert: {Path(name).name}")
            problem = profile.database_problem(self._new, self._manifest, "belege" in self._groups)
            if problem:
                raise SyncError(problem)
            if profile.change_key(self.store) != self._key:
                raise SyncError("Auf dem Server wurde während des Abgleichs etwas geändert. Bitte neu vergleichen.")
            if "einstellungen" in self._groups:
                profile.remember_settings(self._new, details.settings_inventory(self._new))
            elif not (self._new / KNOWN_SETTINGS).is_file():   # erste Übertragung ohne Einstellungen: eigene bleiben als solche erkennbar
                profile.remember_settings(self._new, {} if self._own_settings()["dateien"] else details.settings_inventory(self._new))
            write_state(self.data_dir, phase="bereit", id=self._id)
            self._phase, self._text = "neustart", "Der Server startet mit den neuen Daten"
        except Exception as error:
            if not isinstance(error, SyncError):
                logger.exception("Prüfung des Abgleichs fehlgeschlagen")
            self._phase, self._text = "fehler", str(error) if isinstance(error, SyncError) else "Die Prüfung auf dem Server ist fehlgeschlagen."
            shutil.rmtree(self._new, ignore_errors=True)
            return
        self._restart()


__all__ = ["SyncReceiver", "apply_pending", "confirm", "read_state", "work_folder"]
