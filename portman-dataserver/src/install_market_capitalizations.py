"""Registriert datierte Marktkapitalisierungen im zentralen ISIN-Stamm."""
import argparse
import json
import os
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile


def install(data_dir, source):
    incoming = json.loads(source.read_text(encoding="utf-8"))["data"]
    for isin, row in incoming.items():
        value = Decimal(str(row["market_cap_eur"]))
        if (not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin) or not value.is_finite()
                or value <= 0 or not row.get("source")):
            raise ValueError(f"Ungültige Marktkapitalisierung: {isin}")
        date.fromisoformat(row["as_of"])
    target = data_dir / "fundamentals.json"
    document = json.loads(target.read_text(encoding="utf-8"))
    rows = {item["isin"]: item for item in document.get("securities", ())}
    added = 0
    for isin, snapshot in incoming.items():
        row = rows.setdefault(isin, {"isin": isin, "name": snapshot["name"], "providers": {}})
        snapshots = row.setdefault("market_cap_snapshots", [])
        existing = next((item for item in snapshots if item["as_of"] == snapshot["as_of"]), None)
        if existing == snapshot:
            continue
        if existing:
            snapshots.remove(existing)
        snapshots.append(snapshot)
        snapshots.sort(key=lambda item: item["as_of"])
        added += 1
    document["securities"] = list(rows.values())
    if not added:
        return 0
    stat = target.stat()
    with NamedTemporaryFile(dir=data_dir, prefix="fundamentals.marketcap.", suffix=".tmp", delete=False) as stream:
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
    print(f"{install(args.data_dir, args.source)} Marktkapitalisierungen registriert.")
