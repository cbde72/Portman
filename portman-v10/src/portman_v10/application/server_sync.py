"""Abgleich vom PC zum Portman-Server (V10-404): Regeln und Datenformen ohne Netz und Dateien.

Es geht nur in eine Richtung: Der Server bekommt eine vollständige Kopie des PCs, zusammengeführt wird nichts."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
import re

DATABASE = "v10.sqlite"
RESULTS = "rechenstand.sqlite"
SETTINGS = "server-abgleich.json"
KNOWN_SETTINGS = "abgleich-einstellungen.json"   # auf dem Server: Einstellungen, wie sie der PC zuletzt übertragen hat
# Bleibt auf jedem Gerät für sich: Sicherungen, Protokolle, Belegordner-Einstellung und die Adresse des Servers.
# Schreibt der Onlineabruf selbst; keine Einstellung des Nutzers, sperrt daher nichts.
FETCH_FILES = frozenset({"online-balance-confirmations.json", "online-documents.json"})
LOCAL_FOLDERS = frozenset({"backups", "hintergrund"})
LOCAL_FILES = frozenset({"hintergrund.json", "kursserver-kontakt.json", SETTINGS, KNOWN_SETTINGS})
# Wählbare Teile. Die Datenbank geht immer mit; was nicht gewählt ist, behält der Server in seiner eigenen Fassung.
GROUPS = ("belege", "einstellungen", "kursdaten", "auswertungen")
MAX_FILES = 50_000
BATCH_BYTES = 24 * 1024 * 1024
MAX_BATCH_SEGMENTS = 4000
BLOCK_BYTES = 64 * 1024      # Datenbanken: gesendet werden nur Blöcke, die sich unterscheiden
# Bereiche mit Einzelvergleich (V10-438) und wie viele Einträge je Bereich und Art die Seite nennt.
AREAS = ("event", "document", "account", "instrument", "classification", "category", "rule", "exemption")
MAX_ITEMS = 50
_HASH = re.compile(r"[0-9a-f]{64}")


class SyncError(Exception):
    """Verständliche Meldung für die Oberfläche; enthält nie Kennwörter."""


@dataclass(frozen=True, slots=True)
class SyncSide:
    """Eckdaten eines Standes für die Gegenüberstellung."""
    commit: str
    schema: int
    events: int
    documents: int
    last_import: str | None
    last_change: str | None


@dataclass(frozen=True, slots=True)
class SyncItem:
    """Lesbare Angaben zu einem abweichenden Eintrag; kind, unit sind Kürzel für die Oberfläche."""
    text: str
    day: str | None = None
    kind: str | None = None
    amount: str | None = None
    unit: str | None = None


@dataclass(frozen=True, slots=True)
class SyncDifference:
    """state: new (nur PC), changed (beide, verschieden), gone (nur Server)."""
    state: str
    pc: SyncItem | None
    server: SyncItem | None


@dataclass(frozen=True, slots=True)
class SyncArea:
    key: str
    pc: int
    server: int
    new: int
    changed: int
    gone: int
    differences: tuple[SyncDifference, ...]   # je Art höchstens MAX_ITEMS

    @property
    def total(self) -> int:
        return self.new + self.changed + self.gone


@dataclass(frozen=True, slots=True)
class SyncDetails:
    areas: tuple[SyncArea, ...]
    settings: tuple[str, ...]       # Einstellungsdateien mit anderem Inhalt
    missing_documents: int          # Belege, die dem Server fehlen
    missing_bytes: int


@dataclass(frozen=True, slots=True)
class SyncComparison:
    pc: SyncSide
    server: SyncSide
    foreign: tuple[tuple[str, int], ...]   # Änderungen, die es nur auf dem Server gibt: (Art, Anzahl)
    sizes: tuple[tuple[str, int], ...] = ()   # Größe je wählbarem Teil auf dem PC
    same_code: bool = False                   # gleicher Rechencode: vorberechnete Ergebnisse gelten auch auf dem Server
    server_result: str | None = None       # Ergebnis des letzten Abgleichs laut Server
    last_transfer: str | None = None          # Zeitpunkt des letzten Abgleichs laut Server
    details: SyncDetails | None = None        # None: Der Server liefert noch keine Einzelheiten

    server_settings: tuple[str, ...] | None = None   # nur auf dem Server geänderte Einstellungsdateien; None: Server nennt sie noch nicht

    @property
    def server_newer(self) -> bool:
        """V10-507: Der Server hat Buchungen oder Zuordnungen, die dieser PC nicht kennt; die Übertragung ist ganz gesperrt."""
        return bool(self.foreign)

    @property
    def settings_newer(self) -> bool:
        """V10-507: Der Server hat Einstellungen, die der PC nicht kennt; gesperrt sind dann nur die Einstellungen.

        Ein älterer Server nennt sie nicht einzeln; dort zählt der Zeitpunkt der letzten Änderung."""
        if self.server_settings is not None:
            return bool(self.server_settings) and bool(self.server.events or self.server.documents)
        server, own = _moment(self.server.last_change), _moment(self.pc.last_change)
        return bool((self.server.events or self.server.documents) and server and (own is None or server > own))


@dataclass(slots=True)
class SyncJob:
    """Ein Vorgang auf dem PC, wie ihn die Seite anzeigt."""
    id: str
    address: str
    phase: str = "vergleich"     # vergleich, bereit, uebertragen, warten, fertig, fehler
    text: str = "Stände werden verglichen"
    comparison: SyncComparison | None = None
    done_bytes: int = 0
    total_bytes: int = 0
    verified: bool = False       # Zertifikat des Servers geprüft

    @property
    def running(self) -> bool:
        return self.phase in {"vergleich", "uebertragen", "warten"}


def _moment(value: str | None) -> datetime | None:
    """Zeitpunkt aus „<ISO-Zeit> <Art>“, wie ihn ``SyncSide.last_change`` führt."""
    try:
        return datetime.fromisoformat((value or "").partition(" ")[0]).astimezone()
    except ValueError:
        return None


def is_local(name: str) -> bool:
    path = PurePosixPath(name)
    return (path.parts[0] in LOCAL_FOLDERS or name in LOCAL_FILES or ".vor-" in path.name
            or path.name.endswith(("-wal", "-shm", "-journal", ".tmp")))


def group_of(name: str) -> str | None:
    """Teil, zu dem eine Datei gehört; None für die Datenbank."""
    if name == DATABASE:
        return None
    if name == RESULTS:
        return "auswertungen"
    if name.startswith("documents/"):
        return "belege"
    return "einstellungen" if "/" not in name and name.endswith(".json") else "kursdaten"


def checked_groups(raw) -> frozenset[str]:
    if not isinstance(raw, (list, tuple, set, frozenset)) or any(name not in GROUPS for name in raw):
        raise SyncError("Die Auswahl der Übertragung ist ungültig.")
    return frozenset(raw)


def checked_manifest(raw) -> dict[str, tuple[str, int]]:
    """{Name: (SHA-256, Größe)}; lehnt alles ab, was außerhalb des Profils landen oder dort nichts zu suchen hat."""
    if not isinstance(raw, dict) or not 0 < len(raw) <= MAX_FILES:
        raise SyncError("Das Verzeichnis der Übertragung ist ungültig.")
    result, folded = {}, set()
    for name, entry in raw.items():
        parts = name.split("/") if isinstance(name, str) else []
        if (not parts or len(name) > 400 or any(part in {"", ".", ".."} or part != part.strip() for part in parts)
                or any(char in '\\:*?"<>|' or ord(char) < 32 for char in name) or is_local(name) or name.casefold() in folded):
            raise SyncError("Die Übertragung enthält einen unzulässigen Dateinamen.")
        if not (isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], str) and _HASH.fullmatch(entry[0])
                and type(entry[1]) is int and entry[1] >= 0):
            raise SyncError("Das Verzeichnis der Übertragung ist ungültig.")
        folded.add(name.casefold())
        result[name] = (entry[0], entry[1])
    if DATABASE not in result:
        raise SyncError("In der Übertragung fehlt die Datenbank.")
    return result


def foreign_changes(server_rows, own_rows) -> tuple[tuple[str, int], ...]:
    """Zeilen (Art, Kennung, …), die nur der Server kennt, je Art gezählt."""
    known, counts = {tuple(row) for row in own_rows}, {}
    for row in server_rows:
        if tuple(row) not in known:
            counts[row[0]] = counts.get(row[0], 0) + 1
    return tuple(sorted(counts.items()))


def compare_entries(own, server) -> tuple[list[str], list[str], list[str]]:
    """Listen aus (Kennung, Prüfsumme) → Kennungen nur auf dem PC, auf beiden mit anderem Inhalt, nur auf dem Server."""
    mine, theirs = {key: value for key, value in own}, {key: value for key, value in server}
    return ([key for key in mine if key not in theirs], [key for key, value in mine.items() if theirs.get(key, value) != value],
            [key for key in theirs if key not in mine])


__all__ = ["AREAS", "BATCH_BYTES", "BLOCK_BYTES", "DATABASE", "FETCH_FILES", "GROUPS", "KNOWN_SETTINGS", "LOCAL_FILES", "MAX_BATCH_SEGMENTS", "MAX_ITEMS", "RESULTS", "SETTINGS", "SyncArea",
           "SyncComparison", "SyncDetails", "SyncDifference", "SyncError", "SyncItem", "SyncJob", "SyncSide", "checked_groups", "checked_manifest",
           "compare_entries", "foreign_changes", "group_of", "is_local"]
