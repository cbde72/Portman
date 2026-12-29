"""Inflation und Leitzinsen aus dem Datenportal der EZB; ohne Zugangsschlüssel."""
from __future__ import annotations

import csv
import io
import json
import os
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
FILE_NAME = "economy.json"
HOST = "https://data-api.ecb.europa.eu/service/data"
# Leitzinsen als Änderungstage (B): Zwischen zwei Einträgen gilt der ältere Satz weiter.
SERIES = {
    "inflation_de": ("Inflation Deutschland (HVPI, zum Vorjahr)", "%", "HICP/M.DE.N.000000.4D0.ANR"),
    "inflation_euro": ("Inflation Euroraum (HVPI, zum Vorjahr)", "%", "HICP/M.U2.N.000000.4D0.ANR"),
    "price_index_de": ("Verbraucherpreisindex Deutschland (HVPI)", "Index", "HICP/M.DE.N.000000.4D0.INX"),
    "ecb_deposit_rate": ("EZB-Einlagesatz", "%", "FM/B.U2.EUR.4F.KR.DFR.LEV"),
    "ecb_main_rate": ("EZB-Hauptrefinanzierungssatz", "%", "FM/B.U2.EUR.4F.KR.MRR_FR.LEV"),
}


def fetch(key: str) -> list[dict[str, Any]]:
    request = urllib.request.Request(f"{HOST}/{key}?startPeriod=1999-01&format=csvdata",
                                     headers={"Accept": "text/csv", "User-Agent": "PortmanNL/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode("utf-8-sig")
    rows = {}
    for row in csv.DictReader(io.StringIO(text, newline="")):
        try:
            rows[row["TIME_PERIOD"]] = float(row["OBS_VALUE"])
        except (KeyError, TypeError, ValueError):
            continue
    return [{"date": day, "value": value} for day, value in sorted(rows.items()) if value == value]


def load(data_dir: Path) -> dict[str, Any]:
    try:
        return json.loads((data_dir / FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"provider": "EZB", "fetched_at_utc": None, "series": {}}


def run() -> int:
    series = dict(load(DATA_DIR).get("series") or {})
    updated = 0
    for name, (label, unit, key) in SERIES.items():
        entry = {**series.get(name, {}), "name": label, "unit": unit, "key": key}
        try:
            rows = fetch(key)
            if not rows:
                raise ValueError("leere Reihe")
            entry.update(data=rows, error=None)
            updated += 1
        except (OSError, ValueError) as error:   # bisherige Werte bleiben mit ihrem Datum stehen
            entry["error"] = f"{type(error).__name__}: {error}"[:160]
            print(f"{label}: {entry['error']}", flush=True)
        series[name] = entry
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = DATA_DIR / (FILE_NAME + ".tmp")
    temporary.write_text(json.dumps({"provider": "EZB", "fetched_at_utc": datetime.now(UTC).isoformat(), "series": series}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(DATA_DIR / FILE_NAME)
    print(f"Wirtschaftsdaten-Zyklus: {updated} von {len(SERIES)} Reihen aktualisiert.", flush=True)
    if not updated:
        raise SystemExit(1)
    return updated


if __name__ == "__main__":
    run()
