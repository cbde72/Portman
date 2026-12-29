"""Registriert RICI-Sollgewichte und ein getrenntes Swap-Trägerportfolio."""

import argparse
import csv
import hashlib
import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from install_arideka import atomic_write

ISIN = "LU0249326488"
AS_OF = "2026-01-30"
REPORT_AS_OF = "2026-06-30"
INDEX_FILE = f"{ISIN}-{AS_OF}-index-target.csv"
BASKET_FILE = f"{ISIN}-{REPORT_AS_OF}-equity-basket.csv"
NAV = Decimal("54814360.90")
BASKET_VALUE = Decimal("55136402.42")


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def install(data_dir, source_dir):
    index_source = source_dir / INDEX_FILE
    basket_source = source_dir / BASKET_FILE
    index_rows = read_rows(index_source)
    basket_rows = read_rows(basket_source)
    if len(index_rows) != 38 or len({row["name"] for row in index_rows}) != 38:
        raise ValueError("RICI muss 38 eindeutige Indexkomponenten enthalten.")
    if sum(Decimal(row["weight_pct"]) for row in index_rows) != Decimal(100):
        raise ValueError("RICI-Zielgewichte müssen 100 % ergeben.")
    expected_groups = {"Energie": Decimal(40), "Metalle": Decimal("25.10"), "Agrarrohstoffe": Decimal("34.90")}
    for group, expected in expected_groups.items():
        if sum(Decimal(row["weight_pct"]) for row in index_rows if row["commodity_group"] == group) != expected:
            raise ValueError(f"Abweichendes Zielgewicht für {group}.")
    if len(basket_rows) != 24 or sum(Decimal(row["market_value_eur"]) for row in basket_rows) != BASKET_VALUE:
        raise ValueError("Das Trägerportfolio stimmt nicht mit dem Fondsbericht überein.")

    catalog_path = data_dir / "etf_holdings.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    item = catalog["data"].setdefault(ISIN, {"isin": ISIN, "snapshots": []})
    folder = data_dir / "etf_holdings" / ISIN
    contents = {INDEX_FILE: index_source.read_bytes(), BASKET_FILE: basket_source.read_bytes()}
    for name, content in contents.items():
        target = folder / name
        if target.exists() and target.read_bytes() != content:
            raise ValueError(f"Abweichende Snapshotdatei vorhanden: {name}")
    existing = next((snap for snap in item["snapshots"] if snap["as_of"] == AS_OF), None)
    if existing is not None and existing.get("filename") != INDEX_FILE:
        raise ValueError("Anderer Snapshot für diesen Indexstand vorhanden.")
    if any(snap.get("as_of", "") > AS_OF for snap in item["snapshots"]):
        raise ValueError("Neuerer Snapshot vorhanden; die Datenbasis muss vorab geprüft werden.")

    folder.mkdir(parents=True, exist_ok=True)
    stat = catalog_path.stat()
    for name, content in contents.items():
        target = folder / name
        if not target.exists():
            atomic_write(target, content)
            if hasattr(os, "chown"):
                os.chown(target, stat.st_uid, stat.st_gid)
                os.chown(folder, stat.st_uid, stat.st_gid)
    if existing is not None:
        return False

    item["name"] = "Market Access RICI UCITS ETF (Index-Zielgewichte)"
    item["snapshots"].append({
        "as_of": AS_OF,
        "provider": "Beeland Interests – bestätigte Index-Zielgewichte",
        "source": "https://www.beelandinterests.com/the-rici/",
        "confirmation_source": "https://www.prnewswire.com/news-releases/rogers-international-commodity-index-rici-composition-unchanged-302674780.html",
        "filename": INDEX_FILE,
        "format": "csv",
        "positions": 38,
        "weight_basis": "index_target_weights",
        "report_as_of": REPORT_AS_OF,
        "report_source": "Market Access Semi-Annual Report 2026, Seiten 5, 10, 15 und 17",
        "equity_basket_filename": BASKET_FILE,
        "equity_basket_positions": 24,
        "equity_basket_market_value_eur": str(BASKET_VALUE),
        "fund_nav_eur": str(NAV),
        "sha256": hashlib.sha256(contents[INDEX_FILE]).hexdigest()
    })
    item.pop("last_error", None)
    catalog["as_of"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    atomic_write(catalog_path, json.dumps(catalog, ensure_ascii=False, indent=2).encode("utf-8"))
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--source-dir", type=Path, default=Path(__file__).parent)
    args = parser.parse_args()
    print("RICI registriert." if install(args.data_dir, args.source_dir) else "RICI bereits registriert.")
