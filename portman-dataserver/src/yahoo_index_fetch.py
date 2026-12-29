"""Lädt Yahoo-Indexhistorien für Benchmarks der vorhandenen ETFs."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
CATALOG = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data")) / "yahoo_index_list.json"  # bestandsbezogen, nicht im Repository
OUTPUT = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data")) / "yahoo_index_prices.json"
INDEX_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data")) / "yahoo_indices"
USER_AGENT = "Mozilla/5.0 (compatible; PortmanNL-local-data-server/0.1)"


def _get_json(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def _fetch_history(symbol: str) -> dict[str, Any]:
    period2 = int(datetime.now(UTC).timestamp()) + 86_400
    query = urllib.parse.urlencode({"interval": "1d", "period1": 0, "period2": period2, "events": "div,splits"})
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol, safe='')}?{query}"
    result = _get_json(url).get("chart", {})
    if result.get("error"):
        raise RuntimeError(str(result["error"]))
    chart = (result.get("result") or [None])[0]
    if not chart:
        return {"currency": None, "quotes": [], "events": {}}
    timestamps = chart.get("timestamp") or []
    indicators = chart.get("indicators") or {}
    quote = (indicators.get("quote") or [{}])[0]
    closes = quote.get("close") or []
    adjusted = ((indicators.get("adjclose") or [{}])[0]).get("adjclose") or []
    rows = []
    today = datetime.now(UTC).date().isoformat()
    for index, timestamp in enumerate(timestamps):
        close = closes[index] if index < len(closes) else None
        # Der laufende Handelstag ist vorläufig und würde später nicht mehr ersetzt.
        if close is None or datetime.fromtimestamp(timestamp, UTC).date().isoformat() >= today:
            continue
        rows.append({
            "date": datetime.fromtimestamp(timestamp, UTC).date().isoformat(),
            "open": (quote.get("open") or [None] * len(timestamps))[index],
            "high": (quote.get("high") or [None] * len(timestamps))[index],
            "low": (quote.get("low") or [None] * len(timestamps))[index],
            "close": close,
            "adjusted_close": adjusted[index] if index < len(adjusted) else None,
            "volume": (quote.get("volume") or [None] * len(timestamps))[index],
        })
    meta = chart.get("meta") or {}
    return {"currency": meta.get("currency"), "quotes": rows, "events": chart.get("events") or {}}


def _save(document: dict[str, Any]) -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(OUTPUT)


def _save_index(index_id: str, entry: dict[str, Any]) -> None:
    INDEX_DIR.mkdir(parents=True, exist_ok=True)
    target = INDEX_DIR / f"{index_id}.json"
    if target.is_file():
        try:
            previous = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            previous = {}
        old_rows = {row.get("date"): row for row in previous.get("quotes", []) if row.get("date")}
        for row in entry.get("quotes", []):
            if row.get("date") in old_rows and row.get("adjusted_close") is not None:
                old_rows[row["date"]]["adjusted_close"] = row["adjusted_close"]
            elif row.get("date"):
                old_rows.setdefault(row["date"], row)
        entry["quotes"] = [old_rows[key] for key in sorted(old_rows)]
        new_events = entry.get("events", {})
        merged_events = {kind: dict(items) if isinstance(items, dict) else items for kind, items in new_events.items()}
        for kind, items in previous.get("events", {}).items():
            if isinstance(items, dict) and isinstance(merged_events.get(kind), dict):
                merged_events[kind].update(items)
            else:
                merged_events[kind] = items
        entry["events"] = merged_events
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(entry, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    temporary.replace(target)


def main() -> None:
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    document: dict[str, Any] = {
        "provider": "Yahoo Finance Chart API",
        "fetched_at_utc": datetime.now(UTC).isoformat(),
        "history_range": "all_available",
        "interval": "1d",
        "indices": {},
    }
    for position, index in enumerate(catalog["indices"], start=1):
        entry = {**index, "currency": None, "quotes": [], "events": {}, "status": "pending"}
        try:
            history = _fetch_history(index["symbol"])
            entry.update(history)
            entry["status"] = "ok" if history["quotes"] else "no_history"
        except (OSError, ValueError, RuntimeError, KeyError, urllib.error.URLError) as error:
            entry["status"] = "error"
            entry["error"] = f"{type(error).__name__}: {error}"
        _save_index(index["id"], entry)
        document["indices"][index["id"]] = {key: value for key, value in entry.items() if key != "quotes"} | {"quote_count": len(entry["quotes"])}
        document["fetched_at_utc"] = datetime.now(UTC).isoformat()
        _save(document)
        print(f"[{position}/{len(catalog['indices'])}] {index['name']}: {entry['status']} ({len(entry['quotes'])} Kurse)")
        if position < len(catalog["indices"]):
            time.sleep(0.35)
    print(f"Gespeichert: {OUTPUT}")


if __name__ == "__main__":
    main()
