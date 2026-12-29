"""Tägliche Sicherung der gespeicherten Kurse und Zustände als ein Archiv unter ``data/sicherungen``.

Behalten werden die letzten sieben Tage und je Woche die jüngste der letzten vier Wochen. Das schützt vor beschädigten oder
versehentlich geleerten Dateien, nicht vor einem Ausfall der Festplatte: Dafür die Sicherung herunterladen oder den ganzen
Rechner sichern. Positionslisten und PDF-Dateien sind nicht enthalten; der Server lädt sie bei Bedarf neu.
"""
from __future__ import annotations

import os
import re
import shutil
import tarfile
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
FOLDER = "sicherungen"
SUFFIXES = {".json", ".sqlite", ".db", ".ics"}
MAIN_FILE = "yahoo_initial_prices.json"
KEEP_DAYS, KEEP_WEEKS = 7, 4
SHRINK = 0.8
_NAME = re.compile(r"kurse-(\d{4}-\d{2}-\d{2})\.tar\.gz")


def archives(data_dir: Path) -> list[dict[str, Any]]:
    folder = data_dir / FOLDER
    found = []
    for path in folder.glob("kurse-*.tar.gz") if folder.is_dir() else ():
        if match := _NAME.fullmatch(path.name):
            found.append({"day": match[1], "name": path.name, "bytes": path.stat().st_size})
    return sorted(found, key=lambda row: row["day"], reverse=True)


def keep(days: list[str]) -> set[str]:
    """Die letzten sieben Sicherungen und je Kalenderwoche die jüngste, zusammen für vier Wochen."""
    ordered = sorted(days, reverse=True)
    weekly: dict[tuple[int, int], str] = {}
    for day in ordered:
        weekly.setdefault(date.fromisoformat(day).isocalendar()[:2], day)
    return {*ordered[:KEEP_DAYS], *list(weekly.values())[:KEEP_WEEKS]}


def _complete(path: Path) -> bool:
    """Grobe Prüfung ohne Einlesen: Eine abgebrochene JSON-Datei endet nicht mit einer schließenden Klammer."""
    if path.suffix != ".json":
        return True
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 64))
        return stream.read().rstrip().endswith((b"}", b"]"))


def run(today: date | None = None) -> str:
    today = today or date.today()
    folder = DATA_DIR / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    files = sorted(path for path in DATA_DIR.iterdir() if path.is_file() and path.suffix in SUFFIXES)
    if not files:
        raise RuntimeError("Keine Daten zum Sichern gefunden.")
    if broken := [path.name for path in files if not _complete(path)]:
        raise RuntimeError(f"Unvollständige Dateien, vorhandene Sicherungen bleiben unverändert: {', '.join(broken)}")
    size = sum(path.stat().st_size for path in files)
    if shutil.disk_usage(folder).free < size + 500_000_000:
        raise RuntimeError("Zu wenig freier Speicher für eine Sicherung.")
    target = folder / f"kurse-{today.isoformat()}.tar.gz"
    temporary = target.with_suffix(".tmp")
    before = archives(DATA_DIR)
    try:
        with tarfile.open(temporary, "w:gz", compresslevel=6) as archive:
            for path in files:
                archive.add(path, arcname=path.name)
        with tarfile.open(temporary) as archive:   # liest das Archiv samt Prüfsumme einmal ganz durch
            names = {member.name for member in archive}
        if names != {path.name for path in files}:
            raise RuntimeError("Das Archiv ist unvollständig.")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    previous = next((row for row in before if row["day"] != today.isoformat()), None)
    if previous and target.stat().st_size < previous["bytes"] * SHRINK:
        # Auffällig wenig Daten: ältere Sicherungen dürfen jetzt nicht verfallen.
        result = "Sicherung deutlich kleiner als die vorige; ältere Sicherungen bleiben alle erhalten."
    else:
        rows = archives(DATA_DIR)
        kept = keep([row["day"] for row in rows])
        for row in rows:
            if row["day"] not in kept:
                (folder / row["name"]).unlink()
        result = f"{len(files)} Dateien, {target.stat().st_size / 1e6:.0f} MB, {len(kept)} Sicherungen vorhanden."
    print(f"Sicherung-Zyklus: {result}", flush=True)
    return result


if __name__ == "__main__":
    run()
