"""Ergänzt den zentralen ISIN-Stamm im dynamisch gelesenen Fundamentaldatenkatalog."""
import argparse
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

VALID_GROUPS = {"1010", "1510", "2010", "2020", "2030", "2510", "2520", "2530", "2550",
                "3010", "3020", "3030", "3510", "3520", "4010", "4020", "4030", "4510",
                "4520", "4530", "5010", "5020", "5510", "6010", "6020"}


def install(data_dir, source):
    incoming = json.loads(source.read_text(encoding="utf-8"))["data"]
    for isin, row in incoming.items():
        if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin) or row.get("industry_group_code") not in VALID_GROUPS:
            raise ValueError(f"Ungültige Branchenzuordnung: {isin}")
        if not row.get("source") or not row.get("as_of"):
            raise ValueError(f"Quelle oder Datum fehlt: {isin}")
    target = data_dir / "fundamentals.json"
    document = json.loads(target.read_text(encoding="utf-8"))
    rows = {item["isin"]: item for item in document.get("securities", ())}
    added = 0
    for isin, classification in incoming.items():
        row = rows.setdefault(isin, {"isin": isin, "name": classification["name"], "providers": {}})
        previous = row.get("industry_classification")
        # Eine vorhandene, eindeutig bessere GICS-Quelle darf nicht von einer
        # ICB-Übertragung oder einer älteren Klassifikation verdrängt werden.
        if previous and (previous.get("classification_system", "").startswith("GICS")
                         and not classification.get("classification_system", "").startswith("GICS")
                         or previous.get("as_of", "") > classification["as_of"]):
            continue
        if previous != classification:
            row["industry_classification"] = classification
            added += 1
    document["securities"] = list(rows.values())
    if not added:
        return 0
    stat = target.stat()
    with NamedTemporaryFile(dir=data_dir, prefix="fundamentals.industry.", suffix=".tmp", delete=False) as stream:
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
    print(f"{install(args.data_dir, args.source)} Branchenzuordnungen registriert.")
