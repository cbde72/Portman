"""Nur lesender Zugang zu einem Profil neben dem laufenden Portman (V10-440, MCP-Server).

Der übliche Start (``ImportWorkflow``) migriert das Schema, markiert unterbrochene Importe, löscht vorgemerkte Belege und
baut veraltete Bestände neu auf. Ein zweiter Prozess darf nichts davon: Beide Datenbanken werden mit ``mode=ro`` geöffnet,
SQLite selbst lehnt damit jede Änderung ab.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.result_store import FILE_NAME as RESULT_FILE, ResultStore
from portman_v10.infrastructure.sqlite_store import SQLiteStore


class ReadOnlyStore(SQLiteStore):
    def _open_connection(self) -> sqlite3.Connection:
        uri = self.path.resolve().as_uri() + "?mode=ro"
        return self._configure_connection(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=30.0))

    def migrate(self) -> tuple[str, ...]:
        """Migriert nie, sondern prüft nur, ob Programm und Datenbank zusammenpassen."""
        known = {path.name for path in self.migrations_dir.glob("[0-9][0-9][0-9][0-9]_*.sql")}
        connection = self.connect()
        try:
            applied = {row["name"] for row in connection.execute("SELECT name FROM schema_migrations")}
        finally:
            connection.close()
        if applied != known:
            raise RuntimeError("Datenbank und Programm haben verschiedene Stände. Bitte Portman einmal neu starten.")
        return ()

    def process_document_delete_outbox(self, delete_file) -> int:
        return 0

    def mark_interrupted_import_jobs(self) -> int:
        return 0

    def repair_stale_balance_index(self) -> bool:
        return False


class ReadOnlyResultStore(ResultStore):
    """Nutzt vom Portman-Hintergrund berechnete Ergebnisse, legt aber keine eigenen ab."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
        try:
            yield connection
        finally:
            connection.close()

    def save_code_fingerprint(self, raw, value) -> None:
        pass

    def put(self, key, kind, stamp, value, precomputed, dependency=None) -> None:
        pass

    def advance_stamp(self, key, previous, stamp, precomputed=False) -> bool:
        return False

    def mark_precomputed(self, key) -> None:
        pass

    def mark_historical(self, day, key) -> None:
        pass

    def complete_historical(self, day, stamp, keep_keys, failed) -> bool:
        return False

    def advance_historical_dates(self, validated, stamp) -> None:
        pass

    def prune(self, keep_keys, keep_days=7) -> int:
        return 0


def open_read_only(data_dir: str | Path) -> ImportWorkflow:
    folder = Path(data_dir).resolve()
    database = folder / "v10.sqlite"
    if not database.is_file():
        raise FileNotFoundError(f"Keine Portman-Datenbank gefunden: {database}")
    results = folder / RESULT_FILE
    return ImportWorkflow(ReadOnlyStore(database), folder, result_store=ReadOnlyResultStore(results) if results.is_file() else None)
