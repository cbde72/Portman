"""Abruf täglicher US-Aktienkurse und letzter Trades von SiftingIO."""

from __future__ import annotations

import gzip
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import api_budget

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
YAHOO_FILE = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
OUTPUT = DATA_DIR / "sifting_prices.json"
STATE = DATA_DIR / "sifting_scheduler_state.json"
API = "https://api.sifting.io/v1"
MAX_CALLS = 300
OVERLAP_DAYS = 10


class SiftingError(RuntimeError):
    pass


def get_json(path: str, api_key: str, params: dict[str, str] | None = None, compressed: bool = False) -> Any:
    api_budget.reserve("sifting")
    url = f"{API}/{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {"X-API-Key": api_key, "Accept": "application/json", "User-Agent": "PortmanNL/1.0"}
    if compressed:
        headers["Accept-Encoding"] = "gzip"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read()
            if response.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return json.loads(body)
    except urllib.error.HTTPError as error:
        detail = error.read(400).decode("utf-8", "replace").replace(api_key, "[Schlüssel entfernt]")
        raise SiftingError(f"HTTP {error.code}: {detail}") from None
    except (OSError, json.JSONDecodeError) as error:
        raise SiftingError(f"Anfrage fehlgeschlagen: {error}") from None


def _read() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    source = json.loads(YAHOO_FILE.read_text(encoding="utf-8"))
    securities = [{"isin": item["isin"], "name": item.get("name") or item["isin"], "symbol": item.get("symbol"), "currency": item.get("currency")} for item in source.get("securities", []) if item.get("isin")]
    old = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.is_file() else {}
    return securities, {item["isin"]: item for item in old.get("securities", []) if item.get("isin")}


def _save(results: dict[str, dict[str, Any]], calls: int) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temp = OUTPUT.with_suffix(".json.tmp")
    temp.write_text(json.dumps({"provider": "SiftingIO", "fetched_at_utc": datetime.now(UTC).isoformat(), "api_calls_this_run": calls, "securities": list(results.values())}, ensure_ascii=False), encoding="utf-8")
    temp.replace(OUTPUT)


def _date_from_ms(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp / 1000, UTC).date().isoformat()


def _merge(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = {str(row.get("date")): row for row in existing if row.get("date")}
    for row in incoming:
        if row.get("date"):
            rows[str(row["date"])] = row
    return [rows[key] for key in sorted(rows)]


def run_cycle() -> dict[str, int]:
    api_key = os.environ.get("SIFTING_API_KEY")
    if not api_key:
        raise SiftingError("SIFTING_API_KEY ist nicht gesetzt.")
    securities, results = _read()
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
        cursor = max(0, int(state.get("cursor", 0)))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        state, cursor = {}, 0
    today = date.today()
    if state.get("quota_exhausted_on") == today.isoformat():
        return {"api_calls": 0, "securities": len(results), "cursor": cursor}
    tasks = [(s["isin"], kind) for s in securities for kind in ("quotes", "live")]
    if not tasks:
        return {"api_calls": 0, "securities": 0, "cursor": cursor}
    calls = visited = 0
    while calls < MAX_CALLS and visited < len(tasks) * 8:
        slot = cursor % len(tasks)
        isin, kind = tasks[slot]
        security = next(s for s in securities if s["isin"] == isin)
        symbol = str(security.get("symbol") or "").upper()
        cursor += 1
        visited += 1
        item = results.setdefault(isin, {"isin": isin, "name": security["name"], "symbol": symbol or None, "currency": security.get("currency"), "provider": "SiftingIO", "status": "pending", "quotes": [], "live_quote": {}})
        if not symbol or "." in symbol:
            item["status"] = "market_not_supported"
            item["error"] = "Sifting-Aktienkurse decken hier US-Ticker ab; das Yahoo-Symbol ist nicht als US-Ticker zugeordnet."
            continue
        if kind == "live" and item.get("live_checked_on") == today.isoformat():
            continue
        if kind == "quotes" and item.get("quotes_checked_on") == today.isoformat():
            continue
        if kind == "quotes" and item.get("history_complete") and item.get("checked_through") == today.isoformat():
            continue
        if kind == "quotes" and not item.get("gaps_checked") and not item.get("history_cursor"):
            # Einmalig die ganze Reihe neu lesen, damit frühere Lücken geschlossen werden.
            item["history_complete"] = False
        params = {"interval": "1d", "limit": "1000", "end": today.isoformat()}
        if item.get("history_cursor"):
            params["start"] = str(item.get("history_start") or "1990-01-01")
            params["cursor"] = str(item["history_cursor"])
        elif not item.get("history_complete"):
            params["start"] = "1990-01-01"
            item["history_start"] = params["start"]
        else:
            params["start"] = (date.fromisoformat(item["checked_through"]) + timedelta(days=OVERLAP_DAYS)).isoformat()
        try:
            if kind == "quotes":
                payload = get_json(f"hist/stocks/{urllib.parse.quote(symbol, safe='')}/bars", api_key, params, compressed=True)
                calls += 1
                incoming = []
                for row in payload.get("data", []) if isinstance(payload, dict) else []:
                    try:
                        incoming.append({"date": _date_from_ms(int(row["t"])), "open": float(row["o"]), "high": float(row["h"]), "low": float(row["l"]), "close": float(row["c"]), "adjusted_close": None, "volume": int(row["v"]) if row.get("v") is not None else None})
                    except (KeyError, TypeError, ValueError, OSError):
                        continue
                item["quotes"] = _merge(item.get("quotes", []), incoming)
                next_cursor = (payload.get("meta") or {}).get("next_cursor") if isinstance(payload, dict) else None
                item["history_cursor"] = next_cursor
                if next_cursor is None:
                    item["history_complete"] = item["gaps_checked"] = True
                    item["checked_through"] = today.isoformat()
                    item.pop("history_start", None)
                item["status"] = "ok" if item["quotes"] else "no_quotes"
            else:
                payload = get_json(f"last/trade/stocks/{urllib.parse.quote(symbol, safe='')}", api_key)
                calls += 1
                item["live_quote"] = payload
                item["live_checked_on"] = today.isoformat()
            item["fetched_at_utc"] = datetime.now(UTC).isoformat()
            item["dataset_errors"] = {}
        except api_budget.BudgetExhausted as error:
            print(f"Sifting: {error}", flush=True)
            STATE.write_text(json.dumps({"cursor": cursor - 1, "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
            break
        except SiftingError as error:
            calls += 1
            item.setdefault("dataset_errors", {})[kind] = str(error)
            item["status"] = "error" if not item.get("quotes") else item.get("status", "ok")
            if "http 400" in str(error).casefold() and "invalid symbol for venue" in str(error).casefold():
                item[f"{kind}_checked_on"] = today.isoformat()
            print(f"Sifting {isin}/{symbol} ({kind}): {error}", flush=True)
            if "http 429" in str(error).casefold():
                STATE.write_text(json.dumps({"cursor": cursor - 1, "quota_exhausted_on": today.isoformat(), "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
                break
        _save(results, calls)
        STATE.write_text(json.dumps({"cursor": cursor, "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
        time.sleep(1.1)
    return {"api_calls": calls, "visited_steps": visited, "cursor": cursor, "securities": len(results)}


if __name__ == "__main__":
    print(f"Sifting-Zyklus: {run_cycle()}", flush=True)
