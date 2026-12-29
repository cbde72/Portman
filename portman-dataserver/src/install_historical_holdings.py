"""Ergänzt geprüfte historische Fondsberichte im bestehenden Positionsindex."""
from __future__ import annotations

import argparse
import csv
from datetime import date
from decimal import Decimal
import io
import json
from pathlib import Path
import re
import os


def install(data_dir: Path, reports: list[dict]) -> int:
    index_path = data_dir / "etf_holdings.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    data = index["data"]
    prepared = []
    for report in reports:
        isin = report["isin"]
        stamp = date.fromisoformat(report["as_of"]).isoformat()
        positions = report["positions"]
        identifiers = [row["ISIN"] for row in positions]
        weights = [Decimal(row["Weight"]) for row in positions]
        expected = Decimal(report["reported_equity_pct"])
        if (isin not in data or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin)
                or not report["source"].startswith("https://")
                or not positions or len(set(identifiers)) != len(identifiers)
                or any(not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", item) for item in identifiers)
                or any(not value.is_finite() or value < 0 for value in weights)
                or not expected.is_finite() or not 90 <= expected <= 102
                or abs(sum(weights) - expected) > max(Decimal(".2"), Decimal(len(weights)) * Decimal(".006"))):
            raise ValueError(f"{isin} {stamp}: ungültiger oder unvollständiger Fondsbericht.")
        prepared.append((isin, stamp, report))
    count = 0
    for isin, stamp, report in prepared:
        item = data[isin]
        snapshots = item.setdefault("snapshots", [])
        if any(snapshot["as_of"] == stamp for snapshot in snapshots):
            continue
        filename = f"{isin}-{stamp}-bericht.csv"
        folder = data_dir / "etf_holdings" / isin
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / filename
        if not path.exists():
            buffer = io.StringIO(newline="")
            writer = csv.DictWriter(buffer, fieldnames=["ISIN", "Name", "Currency", "Weight", "Type"])
            writer.writeheader()
            writer.writerows(report["positions"])
            temporary = path.with_suffix(".part")
            temporary.write_bytes(buffer.getvalue().encode("utf-8-sig"))
            temporary.replace(path)
        snapshots.append({"as_of": stamp, "provider": report["provider"],
                          "source": report["source"], "filename": filename, "format": "csv",
                          "positions": len(report["positions"]),
                          "reported_equity_pct": report["reported_equity_pct"]})
        count += 1
    if count:
        temporary = index_path.with_suffix(".part")
        temporary.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        original = index_path.stat()
        if hasattr(os, "chown"):
            os.chown(temporary, original.st_uid, original.st_gid)
        temporary.chmod(original.st_mode & 0o777)
        temporary.replace(index_path)
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path)
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("PORTMAN_DATA_DIR", "data")))
    args = parser.parse_args()
    print(f"{install(args.data_dir, json.loads(args.reports.read_text(encoding='utf-8')))} historische Fondsberichte übernommen.")
