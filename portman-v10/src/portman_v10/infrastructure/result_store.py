"""Dauerhafte Ablage vorberechneter Rechenergebnisse (docs/Hintergrunddienst.md, Stufe 3).

``rechenstand.sqlite`` liegt neben ``v10.sqlite`` und enthält nur abgeleitete Daten: Sie darf jederzeit gelöscht werden
und gehört nicht in die Sicherung. Jedes Ergebnis trägt einen Stempel aus Datenrevision, Fingerabdruck der
Buchungsarten und Rechenversion; ein abweichender Stempel muss vor einer Übernahme geprüft werden.

Die Ergebnisse sind die unveränderten Rückgabewerte des Kerns (Dataclasses mit exakten Brüchen) und werden mit
``pickle`` abgelegt. Die Datei schreibt nur V10 selbst ins Profilverzeichnis des Nutzers; sie darf nicht aus fremder
Quelle stammen. Nicht lesbare Einträge gelten als fehlend und werden neu gerechnet."""
from __future__ import annotations

import logging
import pickle
from contextlib import contextmanager
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from portman_v10.infrastructure.code_fingerprint import calculation_digest, raw_digest, source_files

logger = logging.getLogger(__name__)

FILE_NAME = "rechenstand.sqlite"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS ergebnisse (
    schluessel TEXT PRIMARY KEY,
    art TEXT NOT NULL,
    stempel TEXT NOT NULL,
    berechnet_am TEXT NOT NULL,
    vorberechnet INTEGER NOT NULL,
    daten BLOB NOT NULL,
    abhaengigkeit TEXT
)"""


_fingerprints: dict[str, str] = {}  # Prüfsumme aller Dateien → Prüfsumme des Rechencodes, je Prozess


def code_version(store: ResultStore | None = None) -> str:
    """Prüfsumme des Rechencodes: seine Änderung macht gespeicherte Ergebnisse ungültig (V10-376, code_fingerprint).
    Die Auswertung dauert Sekunden; mit Ablage wird sie je Codestand nur einmal ausgeführt."""
    files = source_files(Path(__file__).resolve().parent.parent)
    raw = raw_digest(files)
    known = _fingerprints.get(raw) or (store.code_fingerprint(raw) if store is not None else None)
    if known:
        _fingerprints[raw] = known
        return known
    try:
        value = calculation_digest(files)
    except Exception:  # lieber alles neu rechnen als einen veralteten Stand zeigen
        logger.exception("Rechencode nicht auswertbar; Prüfsumme über alle Module")
        return raw
    _fingerprints[raw] = value
    if store is not None:
        store.save_code_fingerprint(raw, value)
    return value


@dataclass(frozen=True, slots=True)
class StoredResult:
    stamp: str
    computed_at: str
    precomputed: bool
    value: Any
    archived: bool = False


class ResultStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(_SCHEMA)
            if "abhaengigkeit" not in {row[1] for row in connection.execute("PRAGMA table_info(ergebnisse)")}:
                connection.execute("ALTER TABLE ergebnisse ADD COLUMN abhaengigkeit TEXT")
            connection.execute("CREATE TABLE IF NOT EXISTS codestand (dateien TEXT PRIMARY KEY, rechencode TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS historie (stichtag TEXT PRIMARY KEY, stempel TEXT NOT NULL, "
                               "fehler INTEGER NOT NULL, abgeschlossen_am TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS historie_ergebnisse (stichtag TEXT NOT NULL, "
                               "schluessel TEXT NOT NULL, PRIMARY KEY(stichtag,schluessel))")
            connection.execute("CREATE INDEX IF NOT EXISTS historie_ergebnisse_schluessel ON historie_ergebnisse(schluessel)")

    @contextmanager
    def _connect(self):
        # „with sqlite3.connect()“ schließt nicht; hier wird je Zugriff bestätigt und geschlossen.
        connection = sqlite3.connect(self.path, timeout=30.0)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            with connection:
                yield connection
        finally:
            connection.close()

    def code_fingerprint(self, raw: str) -> str | None:
        try:
            with self._connect() as connection:
                row = connection.execute("SELECT rechencode FROM codestand WHERE dateien=?", (raw,)).fetchone()
        except sqlite3.Error:
            return None
        return row[0] if row else None

    def save_code_fingerprint(self, raw: str, value: str) -> None:
        try:
            with self._connect() as connection:
                connection.execute("DELETE FROM codestand")
                connection.execute("INSERT INTO codestand(dateien,rechencode) VALUES(?,?)", (raw, value))
        except sqlite3.Error:
            logger.exception("Codestand nicht schreibbar")

    def get(self, key: str, historical_day: str | None = None) -> StoredResult | None:
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT stempel,berechnet_am,vorberechnet,daten,EXISTS(SELECT 1 FROM historie_ergebnisse h "
                    "WHERE h.schluessel=ergebnisse.schluessel AND h.stichtag=?) FROM ergebnisse WHERE schluessel=?",
                    (historical_day, key)).fetchone()
        except sqlite3.Error:
            logger.exception("Rechenstand nicht lesbar")
            return None
        if row is None:
            return None
        try:
            value = pickle.loads(row[3])
        except Exception:  # alte oder beschädigte Einträge: neu rechnen statt abbrechen
            logger.warning("Rechenstand-Eintrag nicht lesbar, wird neu gerechnet: %s", key)
            return None
        return StoredResult(row[0], row[1], bool(row[2]), value, bool(row[4]))

    def put(self, key: str, kind: str, stamp: str, value: Any, precomputed: bool,
            dependency: str | None = None) -> None:
        data = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            with self._connect() as connection:
                # Ein vom Hintergrund gepflegter Eintrag bleibt vorberechnet, auch wenn die Oberfläche ihn frisch schreibt.
                connection.execute(
                    "INSERT INTO ergebnisse(schluessel,art,stempel,berechnet_am,vorberechnet,daten,abhaengigkeit) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(schluessel) DO UPDATE SET stempel=excluded.stempel,berechnet_am=excluded.berechnet_am,"
                    "vorberechnet=MAX(vorberechnet,excluded.vorberechnet),daten=excluded.daten,abhaengigkeit=excluded.abhaengigkeit",
                    (key, kind, stamp, now, int(precomputed), data, dependency))
                # Ungültige Einträge können bei einer späteren Abfrage selektiv noch übernommen werden.
                # Auch ohne Tray bleibt die Ablage durch eine zeitliche Begrenzung klein.
                limit = (datetime.now().astimezone() - timedelta(days=7)).isoformat(timespec="seconds")
                connection.execute("DELETE FROM ergebnisse WHERE vorberechnet=0 AND berechnet_am<? "
                                   "AND NOT EXISTS (SELECT 1 FROM historie_ergebnisse h WHERE h.schluessel=ergebnisse.schluessel)", (limit,))
        except sqlite3.Error:
            logger.exception("Rechenstand nicht schreibbar")

    def advance_stamp(self, key: str, previous: str, stamp: str, precomputed: bool = False) -> bool:
        """Übernimmt einen nachgewiesen unveränderten Stand ohne erneutes Serialisieren der Ergebnisdaten."""
        with self._connect() as connection:
            changed = connection.execute(
                "UPDATE ergebnisse SET stempel=?,vorberechnet=MAX(vorberechnet,?) WHERE schluessel=? AND stempel=?",
                (stamp, int(precomputed), key, previous)).rowcount
        return bool(changed)

    def dependencies(self) -> tuple[tuple[str, str, str | None], ...]:
        """Metadaten vorberechneter Ergebnisse, ohne die teilweise großen Ergebnisdaten zu laden."""
        with self._connect() as connection:
            return tuple(connection.execute("SELECT schluessel,stempel,abhaengigkeit FROM ergebnisse WHERE vorberechnet=1"))

    def mark_precomputed(self, key: str) -> None:
        """Ein von der Oberfläche schon passend gerechnetes Ergebnis übernimmt der Hintergrund ohne neue Rechnung."""
        try:
            with self._connect() as connection:
                connection.execute("UPDATE ergebnisse SET vorberechnet=1 WHERE schluessel=?", (key,))
        except sqlite3.Error:
            logger.exception("Rechenstand nicht schreibbar")

    def mark_historical(self, day: str, key: str) -> None:
        """Auch Teilergebnisse eines unterbrochenen historischen Laufs dauerhaft schützen."""
        with self._connect() as connection:
            connection.execute("INSERT OR IGNORE INTO historie_ergebnisse(stichtag,schluessel) "
                               "SELECT ?,schluessel FROM ergebnisse WHERE schluessel=?", (day, key))

    def historical_members(self, day: str) -> tuple[tuple[str, str, str | None], ...]:
        with self._connect() as connection:
            return tuple(connection.execute(
                "SELECT e.schluessel,e.stempel,e.abhaengigkeit FROM historie_ergebnisse h "
                "JOIN ergebnisse e USING(schluessel) WHERE h.stichtag=?", (day,)))

    def historical_index(self) -> tuple[dict, dict, int]:
        """Abgeschlossene Stichtage und Metadaten ihrer Ergebnisse; keine großen BLOBs laden."""
        with self._connect() as connection:
            dates = {row[0]: (row[1], row[2]) for row in connection.execute(
                "SELECT stichtag,stempel,fehler FROM historie")}
            members: dict[str, list] = {}
            for day, key, stamp, dep in connection.execute(
                    "SELECT h.stichtag,h.schluessel,e.stempel,e.abhaengigkeit FROM historie_ergebnisse h "
                    "LEFT JOIN ergebnisse e USING(schluessel)"):
                members.setdefault(day, []).append((key, stamp, dep))
            count = connection.execute(
                "SELECT COUNT(DISTINCT h.schluessel) FROM historie_ergebnisse h JOIN ergebnisse e USING(schluessel)").fetchone()[0]
        return dates, members, count

    def historical_overview(self, stamp: str) -> tuple[dict, dict, int]:
        """Wie historical_index für die reine Anzeige: je Stichtag (Ergebnisse, davon nicht aktuell). Die Abhängigkeiten
        liegen hinter den BLOBs; sie zu lesen kostet ein Vielfaches."""
        with self._connect() as connection:
            dates = {row[0]: (row[1], row[2]) for row in connection.execute("SELECT stichtag,stempel,fehler FROM historie")}
            members = {day: (total, outdated) for day, total, outdated in connection.execute(
                "SELECT h.stichtag,COUNT(*),SUM(e.stempel IS NULL OR e.stempel<>?) FROM historie_ergebnisse h "
                "LEFT JOIN ergebnisse e USING(schluessel) GROUP BY h.stichtag", (stamp,))}
            count = connection.execute(
                "SELECT COUNT(DISTINCT h.schluessel) FROM historie_ergebnisse h JOIN ergebnisse e USING(schluessel)").fetchone()[0]
        return dates, members, count

    def complete_historical(self, day: str, stamp: str, keep_keys: set[str], failed: int) -> bool:
        with self._connect() as connection:
            stored = {row[0] for row in connection.execute(
                "SELECT e.schluessel FROM historie_ergebnisse h JOIN ergebnisse e USING(schluessel) "
                "WHERE h.stichtag=? AND e.stempel=?", (day, stamp))}
            if not keep_keys <= stored:
                return False
            for key, in connection.execute("SELECT schluessel FROM historie_ergebnisse WHERE stichtag=?", (day,)).fetchall():
                if key not in keep_keys:
                    connection.execute("DELETE FROM historie_ergebnisse WHERE stichtag=? AND schluessel=?", (day, key))
            connection.execute(
                "INSERT INTO historie(stichtag,stempel,fehler,abgeschlossen_am) VALUES(?,?,?,?) "
                "ON CONFLICT(stichtag) DO UPDATE SET stempel=excluded.stempel,fehler=excluded.fehler,"
                "abgeschlossen_am=excluded.abgeschlossen_am",
                (day, stamp, failed, datetime.now().astimezone().isoformat(timespec="seconds")))
            return True

    def advance_historical_dates(self, validated: list[tuple[str, str, list]], stamp: str) -> None:
        """Übernimmt nachgewiesen unveränderte Monatsenden einschließlich ihrer Ergebnisstempel.

        Bei einer zwischenzeitlich geänderten Ergebniszeile bleibt der Monatsmarker vorsichtshalber offen.
        """
        with self._connect() as connection:
            for day, previous, rows in validated:
                connection.executemany("UPDATE ergebnisse SET stempel=? WHERE schluessel=? AND stempel=?",
                                       ((stamp, key, old_stamp) for key, old_stamp, _dep in rows if old_stamp != stamp))
                missing = connection.execute(
                    "SELECT 1 FROM historie_ergebnisse h LEFT JOIN ergebnisse e USING(schluessel) "
                    "WHERE h.stichtag=? AND (e.stempel IS NULL OR e.stempel<>?) LIMIT 1", (day, stamp)).fetchone()
                if missing is None:
                    connection.execute("UPDATE historie SET stempel=? WHERE stichtag=? AND stempel=?",
                                       (stamp, day, previous))

    def summary(self, stamp: str) -> tuple[int, int, str | None]:
        """Vorberechnete Einträge: (Anzahl, davon aktuell, ältester Berechnungszeitpunkt der veralteten bzw. aller)."""
        try:
            with self._connect() as connection:
                total, current = connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(stempel=?),0) FROM ergebnisse WHERE vorberechnet=1", (stamp,)).fetchone()
                stale_at = connection.execute(
                    "SELECT MIN(berechnet_am) FROM ergebnisse WHERE vorberechnet=1 AND stempel<>?", (stamp,)).fetchone()[0]
                newest = connection.execute("SELECT MAX(berechnet_am) FROM ergebnisse WHERE vorberechnet=1").fetchone()[0]
        except sqlite3.Error:
            return 0, 0, None
        return int(total), int(current), stale_at or newest

    def prune(self, keep_keys: set[str], keep_days: int = 7) -> int:
        """Hält weiterhin gepflegte Ergebnisse auch bei langem unverändertem Datenstand; räumt andere auf."""
        limit = (datetime.now().astimezone() - timedelta(days=keep_days)).isoformat(timespec="seconds")
        try:
            with self._connect() as connection:
                removed = 0
                for key, precomputed, computed_at, archived in connection.execute(
                        "SELECT schluessel,vorberechnet,berechnet_am,EXISTS(SELECT 1 FROM historie_ergebnisse h "
                        "WHERE h.schluessel=ergebnisse.schluessel) FROM ergebnisse").fetchall():
                    if archived:
                        if precomputed and key not in keep_keys:
                            connection.execute("UPDATE ergebnisse SET vorberechnet=0 WHERE schluessel=?", (key,))
                    elif (precomputed and key not in keep_keys) or (not precomputed and computed_at < limit):
                        connection.execute("DELETE FROM ergebnisse WHERE schluessel=?", (key,))
                        removed += 1
                return removed
        except sqlite3.Error:
            logger.exception("Rechenstand nicht bereinigt")
            return 0
