"""Inkrementeller Abruf täglicher EZB-Referenzkurse gegenüber dem Euro."""

from __future__ import annotations

import csv
import io
import json
import os
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
OUTPUT = DATA_DIR / "ecb_fx_rates.json"
URL = "https://data-api.ecb.europa.eu/service/data/EXR/D..EUR.SP00.A"


def run() -> int:
    existing: dict[tuple[str, str], dict] = {}
    if OUTPUT.is_file():
        data = json.loads(OUTPUT.read_text(encoding="utf-8"))
        existing = {(row["date"], row["currency"]): row for row in data.get("rates", [])}
    first_date = min((date.fromisoformat(k[0]) for k in existing), default=date(1999, 1, 4))
    start = max(date(1999, 1, 4), first_date if not existing else date.fromisoformat(max(k[0] for k in existing)) + timedelta(days=1))
    query = urllib.parse.urlencode({"startPeriod": start.isoformat(), "format": "csvdata"})
    request = urllib.request.Request(URL + "?" + query, headers={"Accept": "text/csv", "User-Agent": "PortmanNL/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        rows = csv.DictReader(io.TextIOWrapper(response, encoding="utf-8-sig", newline=""))
        count = 0
        for row in rows:
            try:
                value = float(row["OBS_VALUE"])
            except (KeyError, TypeError, ValueError):
                continue
            item = {"date": row["TIME_PERIOD"], "currency": row["CURRENCY"], "base": "EUR", "rate": value, "unit": f"{row['CURRENCY']} pro EUR"}
            key = item["date"], item["currency"]
            if existing.get(key) != item:
                existing[key] = item
                count += 1
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temp = OUTPUT.with_suffix(".json.tmp")
    temp.write_text(json.dumps({"provider": "EZB", "fetched_at_utc": datetime.now(UTC).isoformat(), "rates": sorted(existing.values(), key=lambda x: (x["date"], x["currency"]))}, ensure_ascii=False), encoding="utf-8")
    temp.replace(OUTPUT)
    print(f"EZB: {count} Wechselkurszeilen aktualisiert; insgesamt {len(existing)} gespeichert.", flush=True)
    return count


if __name__ == "__main__":
    run()
