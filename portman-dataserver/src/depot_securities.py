"""Merkt sich, welche Wertpapiere angefragte Depots enthalten: nur Kennung und Name, nie Stückzahl oder Wert.

Die Marktkapitalisierungen und Branchenzuordnungen brauchen diese Liste für Aktien, die in keinem Fonds vorkommen.
"""
from __future__ import annotations

import json
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

FILE_NAME = "depot_securities.json"
KEEP_DAYS = 90
MAX_ROWS = 2000
_LOCK = threading.Lock()


def _read(data_dir: Path) -> dict[str, dict[str, Any]]:
    try:
        stored = json.loads((data_dir / FILE_NAME).read_text(encoding="utf-8"))["securities"]
        return {str(key): row for key, row in stored.items() if isinstance(row, dict)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def load(data_dir: Path) -> list[dict[str, Any]]:
    return [{field: row.get(field) for field in ("isin", "ticker", "name", "is_fund")} for _key, row in sorted(_read(data_dir).items())]


def remember(data_dir: Path, rows: list[dict[str, Any]], today: date | None = None) -> None:
    """Ergänzt die Liste; Wertpapiere, die 90 Tage in keiner Anfrage vorkamen, entfallen."""
    today = today or date.today()
    with _LOCK:
        before = _read(data_dir)
        merged = dict(before)
        for row in rows:
            key = str(row.get("isin") or row.get("ticker") or "").strip().upper()
            if key:
                merged[key] = {"isin": row.get("isin"), "ticker": row.get("ticker"), "name": str(row.get("name") or key)[:200],
                               "is_fund": row.get("is_fund") is True, "last_seen": today.isoformat()}
        oldest = (today - timedelta(days=KEEP_DAYS)).isoformat()
        kept = sorted(((key, row) for key, row in merged.items() if str(row.get("last_seen") or "") >= oldest),
                      key=lambda item: item[1]["last_seen"], reverse=True)[:MAX_ROWS]
        merged = dict(kept)
        if merged == before:
            return
        data_dir.mkdir(parents=True, exist_ok=True)
        temporary = data_dir / (FILE_NAME + ".tmp")
        temporary.write_text(json.dumps({"securities": merged}, ensure_ascii=False, indent=1), encoding="utf-8")
        temporary.replace(data_dir / FILE_NAME)


def combined_rows(base: str, catalog: dict[str, Any], limit: int | None = None) -> list[dict[str, Any]]:
    """Kombinierte Positionen der gemerkten Wertpapiere, alle gleich gewichtet (für die Sammelskripte)."""
    base = base.rstrip("/")
    with urlopen(base + "/depotstand", timeout=60) as response:
        held = [{**row, "quantity": 1, "price": 1} for row in json.load(response)["rows"]]
    if not held:
        raise SystemExit("Keine Wertpapiere bekannt: zuerst in Portman eine Gewichtung mit X-Ray öffnen.")
    share = 100 / len(held)
    isins = {row.get("isin") for row in held}
    allocation = [f"{fund['isin']}:{share if fund['isin'] in isins else 0}" for fund in catalog["data"] if fund.get("latest")]
    rows: list[dict[str, Any]] = []
    while True:
        body = json.dumps({"rows": held, "allocation": allocation, "limit": 500, "offset": len(rows)}).encode("utf-8")
        request = Request(base + "/holdings/combined", data=body, headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=120) as response:
            page = json.load(response)
        rows.extend(page["rows"])
        if not page["rows"] or len(rows) >= page["total"] or (limit and len(rows) >= limit):
            return rows
