"""Konsistente Paket-Sicherung und Wiederherstellung eines lokalen V10-Profils."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
from uuid import uuid4

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.infrastructure.dashboard_cash import SELECTION_NAME
from portman_v10.infrastructure.everyday import EVERYDAY_NAME
from portman_v10.infrastructure.portfolio_health import SETTINGS_NAME
from portman_v10.infrastructure.price_marks import MARKS_NAME
from portman_v10.infrastructure.security_details import DETAILS_NAME
from portman_v10.infrastructure.household import HOUSEHOLD_NAME
from portman_v10.infrastructure.last_change import CHANGE_NAME
from portman_v10.infrastructure.optimization_settings import OPTIMIZATION_NAME
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.infrastructure.target_scheme import SCHEME_NAME
from portman_v10.infrastructure.rebalancing_simulation import PLAN_NAME
from portman_v10.infrastructure.watchlist import WATCHLIST_NAME
from portman_v10.infrastructure.wealth_table import WEALTH_TABLE_NAME

# V10-364: vom Nutzer eingetragene Angaben neben der Datenbank (Cash-Kachel, Zielgewichte, risikofreier Zins, Sparziel).
SETTINGS_FILES = (SELECTION_NAME, SETTINGS_NAME, EVERYDAY_NAME, DETAILS_NAME, MARKS_NAME, OPTIMIZATION_NAME, CHANGE_NAME, HOUSEHOLD_NAME, SCHEME_NAME, PLAN_NAME,
                  WATCHLIST_NAME, WEALTH_TABLE_NAME)
BUNDLE_DATABASE = "portman.sqlite3"                  # fester Name im Sicherungspaket
DATABASE_NAMES = ("v10.sqlite", BUNDLE_DATABASE)     # Name im Profil: Web und Tray, sonst älteres Kernprofil


def profile_database(folder: str | Path) -> Path:
    """Vorhandene Datenbank eines Profils; legt nie eine leere an."""
    for name in DATABASE_NAMES:
        path = Path(folder) / name
        if path.is_file() and path.stat().st_size:
            return path
    raise ApplicationError(ErrorCode.NOT_FOUND, f"Im Profil {folder} liegt keine Datenbank (v10.sqlite oder portman.sqlite3)")


class ProfileBackup:
    """Sichert SQLite per Online Backup API, die im Snapshot referenzierten Belege und vorhandene Einstellungsdateien."""

    FORMAT_VERSION = 1

    def __init__(self, store: SQLiteStore):
        self.store = store
        self.profile = store.path.parent.resolve()

    def create(self, destination: str | Path) -> Path:
        destination = Path(destination).resolve()
        if destination == self.profile or self.profile in destination.parents:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Sicherungsziel muss außerhalb des V10-Profils liegen")
        if destination.exists():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Sicherungsziel existiert bereits")
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
        staging.mkdir()
        try:
            snapshot = staging / "portman.sqlite3"
            source = self.store.connect()
            target_snapshot = sqlite3.connect(snapshot)
            try:
                source.backup(target_snapshot)
                target_snapshot.execute("PRAGMA journal_mode=DELETE")  # eine einzelne Datei, auch von schreibgeschützten Datenträgern lesbar
            finally:
                target_snapshot.close()
                source.close()
            target = SQLiteStore(snapshot).connect()
            try:
                rows = target.execute("SELECT relative_path,sha256 FROM documents ORDER BY relative_path").fetchall()
                if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ApplicationError(ErrorCode.STORAGE_ERROR, "SQLite-Snapshot ist nicht konsistent")
            finally:
                target.close()
            files = {"portman.sqlite3": _file_hash(snapshot)}
            for relative, expected_hash in rows:
                source_path = self.store._stored_document_path(relative)
                if source_path.is_symlink() or not source_path.is_file() or _file_hash(source_path) != expected_hash:
                    raise ApplicationError(ErrorCode.STORAGE_ERROR, "Ein referenzierter Beleg fehlt oder stimmt nicht mit dem Profil überein")
                target_path = staging / Path(relative)
                target_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_path, target_path)
                if _file_hash(target_path) != expected_hash:
                    raise ApplicationError(ErrorCode.STORAGE_ERROR, "Beleg konnte nicht unverändert gesichert werden")
                files[Path(relative).as_posix()] = expected_hash
            for name in SETTINGS_FILES:
                source_path = self.profile / name
                if source_path.is_symlink():
                    raise ApplicationError(ErrorCode.STORAGE_ERROR, f"Einstellungsdatei {name} ist eine Verknüpfung und wird nicht gesichert")
                if source_path.is_file():
                    content = source_path.read_bytes()
                    (staging / name).write_bytes(content)
                    files[name] = sha256(content).hexdigest()
            manifest = {"format_version": self.FORMAT_VERSION, "files": files,
                        "database_name": self.store.path.name if self.store.path.name in DATABASE_NAMES else BUNDLE_DATABASE}
            (staging / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2), encoding="utf-8")
            staging.replace(destination)
            return destination
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    @classmethod
    def restore(cls, bundle: str | Path, destination_profile: str | Path) -> SQLiteStore:
        bundle = Path(bundle).resolve()
        destination_profile = Path(destination_profile).resolve()
        if destination_profile.exists() and any(destination_profile.iterdir()):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Wiederherstellungsziel muss leer sein")
        manifest_path = bundle / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("format_version") != cls.FORMAT_VERSION or not isinstance(manifest.get("files"), dict):
                raise ValueError("unbekanntes Sicherungsformat")
            database_relative = "portman.sqlite3"
            database_name = manifest.get("database_name", BUNDLE_DATABASE)  # ältere Sicherungen ohne Angabe
            if database_name not in DATABASE_NAMES:
                raise ValueError("unbekannter Datenbankname im Manifest")
            if database_relative not in manifest["files"]:
                raise ValueError("Datenbankhash fehlt im Manifest")
            for relative, expected in manifest["files"].items():
                relative_path = Path(relative)
                if relative_path.is_absolute() or ".." in relative_path.parts:
                    raise ValueError("ungültiger Bundle-Pfad")
                if relative != database_relative and relative not in SETTINGS_FILES and not relative.startswith("documents/"):
                    raise ValueError("unerwarteter Dateipfad im Manifest")
                candidate = bundle / relative_path
                try:
                    candidate.resolve().relative_to(bundle)
                except ValueError as error:
                    raise ValueError("Bundle-Pfad verlässt die Sicherung") from error
                if candidate.is_symlink() or not candidate.is_file() or _file_hash(candidate) != expected:
                    raise ValueError("Datei fehlt oder Hash stimmt nicht")
            db_path = bundle / "portman.sqlite3"
            if _file_hash(db_path) != manifest["files"][database_relative]:
                raise ValueError("SQLite-Datei stimmt nicht mit ihrem Manifesthash überein")
            check = SQLiteStore(db_path).connect()
            try:
                if check.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("SQLite quick_check fehlgeschlagen")
                schema_version = check.execute("PRAGMA user_version").fetchone()[0]
                migrations_dir = SQLiteStore(db_path).migrations_dir
                supported_version = len(tuple(migrations_dir.glob("[0-9][0-9][0-9][0-9]_*.sql")))
                if schema_version > supported_version:
                    raise ValueError("Sicherung verwendet ein neueres, nicht unterstütztes Schema")
                migration_table = check.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
                ).fetchone()
                applied_version = check.execute("SELECT COALESCE(MAX(version),0) FROM schema_migrations").fetchone()[0] if migration_table else 0
                if applied_version != schema_version:
                    raise ValueError("SQLite-Schemaversion und Migrationsjournal weichen voneinander ab")
                stored = check.execute("SELECT relative_path,sha256 FROM documents ORDER BY relative_path").fetchall()
            finally:
                check.close()
            if {Path(path).as_posix(): digest for path, digest in stored} != {
                path: digest for path, digest in manifest["files"].items() if path.startswith("documents/")
            }:
                raise ValueError("Belegliste stimmt nicht mit SQLite-Snapshot überein")
        except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError, json.JSONDecodeError) as error:
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Sicherung ist ungültig oder unvollständig") from error
        destination_profile.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(bundle / "portman.sqlite3", destination_profile / database_name)
            for relative in manifest["files"]:
                if relative == "portman.sqlite3":
                    continue
                target = destination_profile / Path(relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(bundle / Path(relative), target)
            restored = SQLiteStore(destination_profile / database_name)
            restored.migrate()
            return restored
        except (OSError, RuntimeError, sqlite3.Error) as error:
            shutil.rmtree(destination_profile, ignore_errors=True)
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Profil konnte nicht vollständig wiederhergestellt werden") from error


def _file_hash(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
