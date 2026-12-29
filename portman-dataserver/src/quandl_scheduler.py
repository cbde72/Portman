"""Generischer Abruf konfigurierter Nasdaq Data Link/Quandl-Zeitreihen."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
YAHOO_FILE = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
MAP_FILE = DATA_DIR / "nasdaq_dataset_map.json"
OUTPUT = DATA_DIR / "quandl_prices.json"
STATE = DATA_DIR / "quandl_scheduler_state.json"
API = "https://data.nasdaq.com/api/v3/datasets"
MAX_CALLS = 50


class NasdaqDataLinkError(RuntimeError):
    pass


def get_dataset(code: str, api_key: str, params: dict[str, str]) -> dict[str, Any]:
    path = urllib.parse.quote(code.strip("/"), safe="/")
    query = urllib.parse.urlencode({**params, "api_key": api_key})
    request = urllib.request.Request(f"{API}/{path}.json?{query}", headers={"Accept": "application/json", "User-Agent": "PortmanNL/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read(400).decode("utf-8", "replace").replace(api_key, "[Schlüssel entfernt]")
        raise NasdaqDataLinkError(f"HTTP {error.code}: {detail}") from None
    except (OSError, json.JSONDecodeError) as error:
        raise NasdaqDataLinkError(f"Anfrage fehlgeschlagen: {error}") from None
    if not isinstance(body, dict) or not isinstance(body.get("dataset"), dict):
        raise NasdaqDataLinkError("Antwort enthält keinen dataset-Datensatz.")
    return body["dataset"]


def _column(columns: list[str], *names: str) -> int | None:
    normalized = [str(column).casefold().replace("_", " ").strip() for column in columns]
    for wanted in names:
        try:
            return normalized.index(wanted.casefold())
        except ValueError:
            continue
    return None


def run_cycle() -> dict[str, int]:
    api_key = os.environ.get("NASDAQ_DATA_LINK_API_KEY")
    if not api_key:
        raise NasdaqDataLinkError("NASDAQ_DATA_LINK_API_KEY ist nicht gesetzt.")
    if not YAHOO_FILE.is_file():
        raise FileNotFoundError(f"ISIN-Liste fehlt: {YAHOO_FILE}")
    source = json.loads(YAHOO_FILE.read_text(encoding="utf-8"))
    securities = [item for item in source.get("securities", []) if item.get("isin")]
    mappings = json.loads(MAP_FILE.read_text(encoding="utf-8")) if MAP_FILE.is_file() else {}
    old = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.is_file() else {}
    results = {item["isin"]: item for item in old.get("securities", []) if item.get("isin")}
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
        cursor = max(0, int(state.get("cursor", 0)))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        cursor = 0
    today = date.today()
    calls = visited = 0
    examined = 0
    while calls < MAX_CALLS and visited < len(securities):
        item = securities[cursor % len(securities)]
        cursor = (cursor + 1) % max(1, len(securities))
        visited += 1
        isin = item["isin"]
        ticker = str(item.get("symbol") or "")
        dataset_code = mappings.get(isin) or mappings.get(ticker)
        record = results.setdefault(isin, {"isin": isin, "name": item.get("name") or isin, "symbol": ticker or None, "currency": item.get("currency"), "provider": "Nasdaq Data Link", "quotes": [], "status": "dataset_required", "checked_through": None})
        if not dataset_code:
            record.update({"status": "dataset_required", "error": "Für diese ISIN fehlt ein freigeschalteter Nasdaq-Data-Link-Datasetcode in data/nasdaq_dataset_map.json."})
            continue
        if record.get("checked_through") == today.isoformat() or record.get("access_denied"):
            continue
        start = (date.fromisoformat(record["checked_through"]) + timedelta(days=1)).isoformat() if record.get("checked_through") else "1990-01-01"
        try:
            dataset = get_dataset(str(dataset_code), api_key, {"start_date": start, "end_date": today.isoformat(), "order": "asc", "rows": "10000"})
            calls += 1
            columns = dataset.get("column_names") or []
            date_i = _column(columns, "date", "date of record", "datetime")
            close_i = _column(columns, "adj. close", "adjusted close", "close", "last")
            open_i = _column(columns, "adj. open", "open")
            high_i = _column(columns, "adj. high", "high")
            low_i = _column(columns, "adj. low", "low")
            volume_i = _column(columns, "volume")
            incoming = []
            for row in dataset.get("data", []):
                try:
                    if date_i is None or close_i is None or row[date_i] is None or row[close_i] is None:
                        continue
                    close = float(row[close_i])
                    incoming.append({"date": str(row[date_i])[:10], "open": float(row[open_i]) if open_i is not None and row[open_i] is not None else None, "high": float(row[high_i]) if high_i is not None and row[high_i] is not None else None, "low": float(row[low_i]) if low_i is not None and row[low_i] is not None else None, "close": close, "adjusted_close": close, "volume": int(row[volume_i]) if volume_i is not None and row[volume_i] is not None else None})
                except (IndexError, TypeError, ValueError):
                    continue
            existing = {str(row.get("date")): row for row in record.get("quotes", []) if row.get("date")}
            for row in incoming:
                existing.setdefault(row["date"], row)
            record["quotes"] = [existing[key] for key in sorted(existing)]
            record["checked_through"] = today.isoformat()
            record["status"] = "ok" if record["quotes"] else "no_quotes"
            record.pop("error", None)
        except NasdaqDataLinkError as error:
            calls += 1
            record.update({"status": "error", "error": str(error)})
            if "http 403" in str(error).casefold() or "premium" in str(error).casefold():
                record["access_denied"] = True
            print(f"Nasdaq Data Link {isin}/{dataset_code}: {error}", flush=True)
        record["provider"] = "Nasdaq Data Link"
        record["fetched_at_utc"] = datetime.now(UTC).isoformat()
        temp = OUTPUT.with_suffix(".json.tmp")
        temp.write_text(json.dumps({"provider": "Nasdaq Data Link", "fetched_at_utc": datetime.now(UTC).isoformat(), "api_calls_this_run": calls, "securities": list(results.values())}, ensure_ascii=False), encoding="utf-8")
        temp.replace(OUTPUT)
        STATE.write_text(json.dumps({"cursor": cursor, "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
        examined += 1
    return {"api_calls": calls, "visited": visited, "cursor": cursor, "securities": len(results), "mapped_examined": examined}


if __name__ == "__main__":
    print(f"Nasdaq-Data-Link-Zyklus: {run_cycle()}", flush=True)
