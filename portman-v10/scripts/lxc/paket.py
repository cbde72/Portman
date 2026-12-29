"""Profil von Portman V10 für den Umzug in den Container packen und dort prüfen (docs/Proxmox-Container.md).

Auf dem PC:     python scripts/lxc/paket.py packen --profil data/v10.1 --ziel data/umzug
Im Container:   python paket.py pruefen ORDNER

Liest das Profil nur. Datenbanken werden mit der SQLite-Sicherungsschnittstelle kopiert, also auch bei laufendem
Programm widerspruchsfrei. Mit der Python-Umgebung von Portman starten: Die Datenbank nutzt eigene Sortierungen."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

from portman_v10.infrastructure.sqlite_store import SQLiteStore

MANIFEST = "umzug.json"
ARCHIVE = "portman-profil.tar.gz"
DATABASE = "v10.sqlite"
FOLDERS_IN_CONTAINER = ["/var/lib/portman/belege"]
# Bleibt auf dem PC: Sicherungen, Protokolle und alte Kopien.
SKIPPED_FOLDERS = {"backups", "hintergrund"}
SETUP_FILES = ("container-erstellen.sh", "installieren.sh", "adresse-setzen.sh", "daten-einspielen.sh", "aktualisieren.sh", "aufraeumen.sh", "requirements.txt", "paket.py")


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def is_skipped(relative: Path) -> bool:
    name = relative.name
    return relative.parts[0] in SKIPPED_FOLDERS or ".vor-" in name or name.endswith(("-wal", "-shm", "-journal", ".tmp"))


def copy_database(source: Path, target: Path) -> None:
    origin = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=60)
    copy = sqlite3.connect(target)
    try:
        origin.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")  # eine einzelne Datei ohne -wal/-shm daneben
    finally:
        copy.close()
        origin.close()


def stage(profile: Path, target: Path) -> list[str]:
    """Kopiert das Profil; die Datenbank zuerst, damit jeder darin genannte Beleg danach vorhanden ist."""
    files = sorted((path for path in profile.rglob("*") if path.is_file()), key=lambda path: (path.name != DATABASE, path.as_posix()))
    skipped = []
    for source in files:
        relative = source.relative_to(profile)
        if is_skipped(relative):
            skipped.append(relative.as_posix())
            continue
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.suffix == ".sqlite":
            copy_database(source, destination)
        else:
            shutil.copyfile(source, destination)
    settings = target / "hintergrund.json"
    if settings.is_file():  # Belegordner des PCs gibt es im Container nicht
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["belegordner"] = FOLDERS_IN_CONTAINER
        settings.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return skipped


def write_manifest(folder: Path) -> dict:
    manifest = {path.relative_to(folder).as_posix(): file_hash(path) for path in sorted(folder.rglob("*")) if path.is_file()}
    (folder / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def check(folder: Path) -> list[str]:
    """Prüft Vollständigkeit, Prüfsummen, Datenbanken und Belege; leere Liste heißt in Ordnung."""
    manifest_file = folder / MANIFEST
    if not manifest_file.is_file():
        return [f"{MANIFEST} fehlt"]
    problems = []
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    present = {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()} - {MANIFEST}
    problems += [f"fehlt: {name}" for name in sorted(set(manifest) - present)]
    problems += [f"unerwartet: {name}" for name in sorted(present - set(manifest))]
    problems += [f"verändert: {name}" for name in sorted(present & set(manifest)) if file_hash(folder / name) != manifest[name]]
    if DATABASE not in present:
        return [*problems, f"{DATABASE} fehlt"]
    for name in sorted(name for name in present if name.endswith(".sqlite")):
        connection = sqlite3.connect(f"{(folder / name).resolve().as_uri()}?mode=ro", uri=True)
        try:
            if name == DATABASE:  # Prüfregeln und Sortierungen der Portman-Datenbank bekannt machen
                SQLiteStore(folder / name)._configure_connection(connection)
            result = connection.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                problems.append(f"Datenbank beschädigt: {name}")
            if name == DATABASE:
                if connection.execute("PRAGMA foreign_key_check").fetchone():
                    problems.append("Datenbank enthält verwaiste Verknüpfungen")
                for path, digest in connection.execute("SELECT relative_path, sha256 FROM documents"):
                    known = manifest.get(path) or manifest.get(f"documents/{path}")
                    if known != digest:
                        problems.append(f"Beleg fehlt oder weicht ab: {path}")
        except sqlite3.DatabaseError as error:
            problems.append(f"Datenbank nicht lesbar: {name} ({error})")
        finally:
            connection.close()
    return problems


def revision(folder: Path) -> int:
    """Datenrevision der Datenbank; sie steigt mit jeder Änderung an Buchungen und Stammdaten."""
    connection = sqlite3.connect(f"{(folder / DATABASE).resolve().as_uri()}?mode=ro", uri=True)
    try:
        return connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
    finally:
        connection.close()


def pack(profile: Path, target: Path) -> int:
    if not (profile / DATABASE).is_file():
        print(f"In {profile} liegt keine {DATABASE}.", file=sys.stderr)
        return 2
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target, prefix="arbeit-") as work:
        folder = Path(work) / "profil"
        folder.mkdir()
        skipped = stage(profile, folder)
        manifest = write_manifest(folder)
        problems = check(folder)
        if problems:
            print("Paket nicht erstellt:\n" + "\n".join(problems[:20]), file=sys.stderr)
            return 1
        partial = Path(work) / ARCHIVE
        with tarfile.open(partial, "w:gz", compresslevel=1) as archive:
            archive.add(folder, arcname="profil")
        partial.replace(target / ARCHIVE)
    (target / f"{ARCHIVE}.sha256").write_text(f"{file_hash(target / ARCHIVE)}  {ARCHIVE}\n", encoding="utf-8", newline="\n")
    for name in SETUP_FILES:  # immer LF, sonst startet die Shell die Skripte nicht
        text = (Path(__file__).parent / name).read_text(encoding="utf-8")
        (target / name).write_text(text, encoding="utf-8", newline="\n")
    size = (target / ARCHIVE).stat().st_size / 1e6
    print(f"Paket fertig: {target / ARCHIVE} ({size:.0f} MB, {len(manifest)} Dateien geprüft, {len(skipped)} Sicherungen/Protokolle ausgelassen)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Profil für den Portman-Container packen oder prüfen")
    commands = parser.add_subparsers(dest="command", required=True)
    packing = commands.add_parser("packen")
    packing.add_argument("--profil", type=Path, required=True)
    packing.add_argument("--ziel", type=Path, required=True)
    commands.add_parser("pruefen").add_argument("ordner", type=Path)
    commands.add_parser("revision").add_argument("ordner", type=Path)
    args = parser.parse_args(argv)
    if args.command == "packen":
        return pack(args.profil, args.ziel)
    if args.command == "revision":
        print(revision(args.ordner))
        return 0
    problems = check(args.ordner)
    print("\n".join(problems[:20]) if problems else "Daten vollständig und unbeschädigt.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
