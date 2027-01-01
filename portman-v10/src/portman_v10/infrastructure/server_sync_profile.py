"""Gemeinsames für beide Seiten des Server-Abgleichs (V10-404): Eckdaten, Änderungen und Dateien eines Profils."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from portman_v10.application.server_sync import BLOCK_BYTES, DATABASE, FETCH_FILES, KNOWN_SETTINGS, SyncSide
from portman_v10.infrastructure.last_change import OWN_CHANGE, last_change, last_setting
from portman_v10.infrastructure.server_sync_details import settings_inventory
from portman_v10.infrastructure.sqlite_store import SQLiteStore


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def block_hashes(path: Path) -> list[str]:
    """Kurzprüfsumme je Block; ob das Ergebnis stimmt, entscheidet am Ende die SHA-256 der ganzen Datei."""
    with path.open("rb") as stream:
        return [hashlib.blake2b(block, digest_size=12).hexdigest() for block in iter(lambda: stream.read(BLOCK_BYTES), b"")]


def supported_schema(store: SQLiteStore) -> int:
    return len(tuple(store.migrations_dir.glob("[0-9][0-9][0-9][0-9]_*.sql")))


def side(store: SQLiteStore, commit: str) -> SyncSide:
    changed = last_change(store, store.path.parent)
    with closing(store.connect()) as connection:
        def one(sql):
            return connection.execute(sql).fetchone()[0]
        return SyncSide(commit, one("PRAGMA user_version"), one("SELECT count(*) FROM events"), one("SELECT count(*) FROM documents"),
                        store.get_last_import_at(), f"{changed[0].isoformat()} {changed[1]}" if changed else None)


def _user_settings(folder: Path) -> dict[str, str]:
    return {name: value for name, value in settings_inventory(folder).items() if name not in FETCH_FILES}


def change_key(store: SQLiteStore) -> str:
    """Ändert sich mit jeder eigenen Änderung (auch an Einstellungen, V10-507), nicht mit abgerufenen Kursen."""
    with closing(store.connect()) as connection:
        audit = connection.execute(f"SELECT max(audit_id) FROM manual_change_log WHERE {OWN_CHANGE}").fetchone()[0] or 0
        feed = connection.execute("SELECT max(entry_id) FROM change_feed").fetchone()[0] or 0
    settings = json.dumps(_user_settings(store.path.parent), sort_keys=True)
    return f"{audit}-{feed}-{hashlib.blake2b(settings.encode(), digest_size=8).hexdigest()}"


def own_settings(folder: Path, base: datetime | None) -> dict:
    """V10-507: Einstellungen, die seit der letzten Übertragung auf diesem Server geändert wurden: {„dateien“, „stempel“}.

    Verglichen wird mit dem gemerkten Stand der Übertragung. Ohne ihn (ältere Übertragung) zählt, ob danach gespeichert wurde
    (``base``); ist auch das unbekannt, entscheidet der PC anhand des Stempels, ob er die Änderung kennt."""
    current = _user_settings(folder)
    try:
        known = json.loads((folder / KNOWN_SETTINGS).read_text(encoding="utf-8"))
        return {"dateien": sorted(name for name in {*current, *known} - FETCH_FILES if current.get(name) != known.get(name)), "stempel": None}
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    saved = last_setting(folder)
    if saved is None or base is not None and saved[0] <= base:
        return {"dateien": [], "stempel": None}
    return {"dateien": sorted(current), "stempel": saved[0].isoformat() if base is None else None}


def remember_settings(folder: Path, known: dict[str, str]) -> None:
    (folder / KNOWN_SETTINGS).write_text(json.dumps(known, sort_keys=True), encoding="utf-8")


def change_rows(store: SQLiteStore, after_revision: int = 0) -> list[list]:
    with closing(store.connect()) as connection:
        manual = connection.execute(f"SELECT entity_type,entity_id,operation,occurred_at FROM manual_change_log WHERE {OWN_CHANGE} AND data_revision>?",
                                    (after_revision,)).fetchall()
        feed = connection.execute("SELECT entity_type,entity_id FROM change_feed WHERE data_revision>?", (after_revision,)).fetchall()
    return [list(row) for row in (*manual, *feed)]


def revision(store: SQLiteStore) -> int:
    with closing(store.connect()) as connection:
        return connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]


def copy_database(source: Path, target: Path) -> None:
    """Widerspruchsfreie Kopie bei laufendem Programm, als eine einzelne Datei."""
    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=60)) as origin, closing(sqlite3.connect(target)) as copy:
        origin.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")


def database_problem(folder: Path, manifest: dict[str, tuple[str, int]], documents: bool = True) -> str | None:
    """Prüft die übertragenen Datenbanken und, wenn Belege dabei sind, ob jeder genannte unverändert ankam."""
    for name in (name for name in manifest if name.endswith(".sqlite")):
        try:
            with closing(sqlite3.connect(f"{(folder / name).resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)) as connection:
                if name != DATABASE:
                    if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        return f"Datenbank beschädigt: {name}"
                    continue
                store = SQLiteStore(folder / name)
                store._configure_connection(connection)
                if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    return f"Datenbank beschädigt: {name}"
                if connection.execute("PRAGMA foreign_key_check").fetchone():
                    return "Die Datenbank enthält verwaiste Verknüpfungen."
                if connection.execute("PRAGMA user_version").fetchone()[0] > supported_schema(store):
                    return "Das Programm auf dem Server ist älter als die Datenbank. Bitte dort zuerst portman-aktualisieren ausführen."
                for path, digest in connection.execute("SELECT relative_path, sha256 FROM documents") if documents else ():
                    if manifest.get(path, (None, 0))[0] != digest:
                        return "Ein in der Datenbank genannter Beleg fehlt oder weicht ab."
        except sqlite3.DatabaseError:
            return f"Datenbank nicht lesbar: {name}"
    return None


__all__ = ["block_hashes", "change_key", "change_rows", "copy_database", "database_problem", "file_hash", "own_settings", "remember_settings", "revision", "side", "supported_schema"]
