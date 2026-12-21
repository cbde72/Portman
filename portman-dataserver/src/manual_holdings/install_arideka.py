"""Registriert den AriDeka-Halbjahresbericht im vorhandenen Positionskatalog."""

import argparse
import csv
import hashlib
import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ISIN = "DE0008474511"
AS_OF = "2026-06-30"
FILENAME = f"{ISIN}-{AS_OF}.csv"
PROVIDER = "Deka Investment – Halbjahresbericht"
NAV = Decimal("3308018407.68")
EQUITIES = Decimal("3228435042.27")


def atomic_write(path, content):
    temporary = path.with_suffix(path.suffix + ".arideka.tmp")
    temporary.write_bytes(content)
    if path.exists():
        mode = path.stat().st_mode
        temporary.chmod(mode & 0o777)
        if hasattr(os, "chown"):
            stat = path.stat()
            os.chown(temporary, stat.st_uid, stat.st_gid)
    temporary.replace(path)


def install(data_dir, source):
    content = source.read_bytes()
    with source.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != 165 or len({row["isin"] for row in rows}) != 165:
        raise ValueError("AriDeka-Snapshot muss 165 eindeutige Aktien enthalten.")
    if sum(Decimal(row["market_value_eur"]) for row in rows) != EQUITIES:
        raise ValueError("Kurswertsumme weicht vom Fondsbericht ab.")
    for row in rows:
        expected = Decimal(row["market_value_eur"]) / NAV * 100
        if abs(Decimal(row["weight_pct"]) - expected) > Decimal("0.0000000001"):
            raise ValueError(f"Falscher Prozentwert bei {row['isin']}.")

    index_path = data_dir / "etf_holdings.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    item = index["data"].setdefault(ISIN, {"isin": ISIN, "snapshots": []})
    target = data_dir / "etf_holdings" / ISIN / FILENAME
    snapshots = item["snapshots"]
    existing = next((snap for snap in snapshots if snap["as_of"] == AS_OF), None)
    if existing is not None:
        if existing["filename"] != FILENAME or not target.exists() or target.read_bytes() != content:
            raise ValueError("Abweichender Snapshot für diesen Stichtag existiert bereits.")
        return False

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and target.read_bytes() != content:
        raise ValueError("Abweichende Positionsdatei existiert bereits.")
    if not target.exists():
        atomic_write(target, content)
        if hasattr(os, "chown"):
            stat = index_path.stat()
            os.chown(target, stat.st_uid, stat.st_gid)
            os.chown(target.parent, stat.st_uid, stat.st_gid)
    item["name"] = "AriDeka CF"
    snapshots.append({"as_of": AS_OF, "provider": PROVIDER,
                      "source": "AriDeka Halbjahresbericht zum 30. Juni 2026, Vermögensaufstellung S. 8–10",
                      "filename": FILENAME, "format": "csv", "positions": len(rows),
                      "sha256": hashlib.sha256(content).hexdigest(),
                      "coverage_pct": str(EQUITIES / NAV * 100)})
    index["as_of"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    atomic_write(index_path, json.dumps(index, ensure_ascii=False, indent=2).encode("utf-8"))
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--source", type=Path, default=Path(__file__).with_name(FILENAME))
    args = parser.parse_args()
    print("AriDeka registriert." if install(args.data_dir, args.source) else "AriDeka bereits registriert.")
