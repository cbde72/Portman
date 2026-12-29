"""Datenbankverbindungen innerhalb eines lesenden Seitenaufrufs wiederverwenden (V10-446).

Jede neue Verbindung kostet rund 2 ms, weil SQLite das Schema neu einliest; eine Seite öffnete bis zu 60. Innerhalb eines
Bereichs legt ``close()`` die Verbindung zurück, statt sie zu schließen. Der Bereich gilt nur für den Thread, der ihn beginnt,
und schließt am Ende alles: Zwischen zwei Aufrufen bleibt keine Datei offen (Sicherung, Serverabgleich, Rücksicherung).

Verbindungen laufen im Autocommit und sehen deshalb weiterhin den jeweils aktuellen Stand, auch nach fremden Änderungen.
Schreibende Transaktionen (``SQLiteStore.transaction``) verwenden immer eine eigene, neue Verbindung.
"""
from __future__ import annotations

import sqlite3
import threading
from typing import Callable
import weakref

BUSY_TIMEOUT_SECONDS = 30.0


class LeasedConnection:
    """Einmalige Ausgabe einer Verbindung: nach ``close()`` ungültig, auch wenn die Verbindung schon weitergegeben wurde.

    Offene Cursor werden beim Zurücklegen geschlossen; sonst hielten sie im WAL-Modus einen alten Lesestand fest."""

    __slots__ = ("_raw", "_scope", "_cursors", "_prune_at")

    def __init__(self, raw: sqlite3.Connection, scope: "_Scope") -> None:
        self._raw: sqlite3.Connection | None = raw
        self._scope: _Scope | None = scope
        self._cursors: list[weakref.ref] = []
        self._prune_at = 64

    def _connection(self) -> sqlite3.Connection:
        if self._raw is None:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        return self._raw

    def _track(self, cursor: sqlite3.Cursor) -> sqlite3.Cursor:
        if len(self._cursors) >= self._prune_at:
            self._cursors = [known for known in self._cursors if known() is not None]
            self._prune_at = max(64, 2 * len(self._cursors))
        self._cursors.append(weakref.ref(cursor))
        return cursor

    def execute(self, *arguments) -> sqlite3.Cursor:
        return self._track(self._connection().execute(*arguments))

    def executemany(self, *arguments) -> sqlite3.Cursor:
        return self._track(self._connection().executemany(*arguments))

    def executescript(self, script: str) -> sqlite3.Cursor:
        return self._track(self._connection().executescript(script))

    def cursor(self, *arguments) -> sqlite3.Cursor:
        return self._track(self._connection().cursor(*arguments))

    def __getattr__(self, name: str):
        return getattr(self._connection(), name)

    def __enter__(self) -> "LeasedConnection":
        self._connection().__enter__()
        return self

    def __exit__(self, *error) -> bool | None:
        return self._connection().__exit__(*error)

    def close(self) -> None:
        raw, self._raw = self._raw, None
        if raw is None:
            return
        for known in self._cursors:
            cursor = known()
            if cursor is not None:
                cursor.close()
        self._cursors = []
        self._scope.give_back(raw)


class _Scope:
    def __init__(self) -> None:
        self.free: list[sqlite3.Connection] = []
        self.ended = False

    def take(self, open_connection: Callable[[], sqlite3.Connection]) -> LeasedConnection:
        return LeasedConnection(self.free.pop() if self.free else open_connection(), self)

    def give_back(self, raw: sqlite3.Connection) -> None:
        if not self.ended and self._reset(raw):
            self.free.append(raw)
        else:
            raw.close()

    @staticmethod
    def _reset(raw: sqlite3.Connection) -> bool:
        """Grundzustand herstellen; False bei temporären Tabellen oder Fehlern, dann wird nicht weitergegeben."""
        try:
            if raw.in_transaction:
                raw.rollback()
            raw.execute(f"PRAGMA busy_timeout = {int(BUSY_TIMEOUT_SECONDS * 1000)}")
            raw.execute("PRAGMA foreign_keys = ON")
            return raw.execute("SELECT 1 FROM temp.sqlite_master LIMIT 1").fetchone() is None
        except sqlite3.Error:
            return False

    def end(self) -> None:
        self.ended = True  # noch ausgegebene Verbindungen schließt der Verwender selbst
        while self.free:
            self.free.pop().close()


class ConnectionReuse:
    """Hält je Thread höchstens einen Bereich; verschachtelte Bereiche teilen den äußeren."""

    def __init__(self) -> None:
        self._local = threading.local()

    def begin(self) -> None:
        depth = getattr(self._local, "depth", 0)
        if depth == 0:
            self._local.scope = _Scope()
        self._local.depth = depth + 1

    def end(self) -> None:
        depth = getattr(self._local, "depth", 0)
        if depth == 0:
            return
        self._local.depth = depth - 1
        if depth == 1:
            scope, self._local.scope = self._local.scope, None
            scope.end()

    def connect(self, open_connection: Callable[[], sqlite3.Connection]) -> sqlite3.Connection | LeasedConnection:
        scope = getattr(self._local, "scope", None)
        return open_connection() if scope is None else scope.take(open_connection)
