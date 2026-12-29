"""Ergänzt Herkunftsländer im zentralen ISIN-Fundamentaldatenkatalog."""
import argparse
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile


def install(data_dir, source):
    incoming = json.loads(source.read_text(encoding="utf-8"))["data"]
    for isin, row in incoming.items():
        if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin) or not re.fullmatch(r"[A-Z]{2}", row.get("country_code", "")):
            raise ValueError(f"Ungültige Länderzuordnung: {isin}")
        if not row.get("source") or not row.get("as_of") or not row.get("basis"):
            raise ValueError(f"Quelle, Stand oder Basis fehlt: {isin}")
    target = data_dir / "fundamentals.json"
    document = json.loads(target.read_text(encoding="utf-8"))
    rows = {item["isin"]: item for item in document.get("securities", ())}
    added = 0
    for isin, classification in incoming.items():
        row = rows.setdefault(isin, {"isin": isin, "name": classification["name"], "providers": {}})
        previous = row.get("country_classification")
        if previous and (previous.get("as_of", "") > classification["as_of"]
                         or previous.get("basis") == "Country of risk"):
            continue
        if previous != classification:
            row["country_classification"] = classification
            added += 1
    document["securities"] = list(rows.values())
    if not added:
        return 0
    stat = target.stat()
    with NamedTemporaryFile(dir=data_dir, prefix="fundamentals.country.", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    try:
        temporary.chmod(stat.st_mode & 0o777)
        if hasattr(os, "chown"):
            os.chown(temporary, stat.st_uid, stat.st_gid)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return added


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    print(f"{install(args.data_dir, args.source)} Länderzuordnungen registriert.")
