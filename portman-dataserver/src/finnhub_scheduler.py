"""Inkrementeller Finnhub-Abruf für Kurse, Kapitalmaßnahmen und Quote."""

from __future__ import annotations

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
OUTPUT = DATA_DIR / "finnhub_prices.json"
STATE = DATA_DIR / "finnhub_scheduler_state.json"
API = "https://finnhub.io/api/v1"
# Im kostenlosen Tarif gibt es nur eine Minutengrenze; 240 Schritte dauern gut vier Minuten.
MAX_CALLS = 240
DENIED_RETRY_DAYS = 30
OVERLAP_DAYS = 10


class FinnhubError(RuntimeError):
    pass


def get_json(path: str, params: dict[str, str], api_key: str) -> Any:
    api_budget.reserve("finnhub")
    query = urllib.parse.urlencode({**params, "token": api_key})
    request = urllib.request.Request(f"{API}/{path}?{query}", headers={"Accept": "application/json", "User-Agent": "PortmanNL/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read(400).decode("utf-8", "replace").replace(api_key, "[Schlüssel entfernt]")
        raise FinnhubError(f"HTTP {error.code}: {detail}") from None
    except (OSError, json.JSONDecodeError) as error:
        raise FinnhubError(f"Anfrage fehlgeschlagen: {error}") from None
    if isinstance(data, dict) and data.get("error"):
        raise FinnhubError(str(data["error"]).replace(api_key, "[Schlüssel entfernt]"))
    return data


def _merge(existing: list[dict[str, Any]], incoming: list[dict[str, Any]], key: str = "date") -> list[dict[str, Any]]:
    rows = {str(row.get(key)): row for row in existing if row.get(key)}
    for row in incoming:
        if row.get(key):
            rows[str(row[key])] = row
    return [rows[k] for k in sorted(rows)]


def _read() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    source = json.loads(YAHOO_FILE.read_text(encoding="utf-8"))
    securities = [{"isin": item["isin"], "name": item.get("name") or item["isin"], "symbol": item.get("symbol"), "currency": item.get("currency")} for item in source.get("securities", []) if item.get("isin")]
    old = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.is_file() else {}
    return securities, {item["isin"]: item for item in old.get("securities", []) if item.get("isin")}


def _save(results: dict[str, dict[str, Any]], calls: int) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = OUTPUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"provider": "Finnhub", "fetched_at_utc": datetime.now(UTC).isoformat(), "api_calls_this_run": calls, "securities": list(results.values())}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(OUTPUT)


def run_cycle() -> dict[str, int]:
    api_key = os.environ.get("FINNHUB_API_KEY")
    if not api_key:
        raise FinnhubError("FINNHUB_API_KEY ist nicht gesetzt.")
    securities, results = _read()
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
        cursor = max(0, int(state.get("cursor", 0)))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        cursor = 0
    today = date.today()
    tasks = [(s["isin"], kind) for s in securities for kind in ("quotes", "dividends", "splits", "live")]
    calls = visited = 0
    while calls < MAX_CALLS and visited < len(tasks):
        isin, kind = tasks[cursor % len(tasks)]
        cursor = (cursor + 1) % len(tasks)
        visited += 1
        security = next(s for s in securities if s["isin"] == isin)
        symbol = str(security.get("symbol") or "")
        item = results.setdefault(isin, {"isin": isin, "name": security["name"], "symbol": symbol or None, "currency": security.get("currency"), "provider": "Finnhub", "status": "pending", "quotes": [], "corporate_actions": {"dividends": [], "splits": []}, "checked_through": {}})
        if not symbol:
            continue
        checked = item.get("checked_through", {}).get(kind)
        if checked == today.isoformat():
            continue
        if str((item.get("denied_until") or {}).get(kind) or "") > today.isoformat():
            continue
        from_date = (date.fromisoformat(checked) + timedelta(days=-OVERLAP_DAYS)).isoformat() if checked else "1990-01-01"
        start = int(datetime.combine(date.fromisoformat(from_date), datetime.min.time(), UTC).timestamp())
        end = int(datetime.combine(today, datetime.max.time(), UTC).timestamp())
        try:
            if kind == "quotes":
                payload = get_json("stock/candle", {"symbol": symbol, "resolution": "D", "from": str(start), "to": str(end)}, api_key)
                calls += 1
                incoming = []
                if isinstance(payload, dict) and payload.get("s") == "ok":
                    for i, stamp in enumerate(payload.get("t", [])):
                        try:
                            incoming.append({"date": datetime.fromtimestamp(stamp, UTC).date().isoformat(), "open": float(payload["o"][i]), "high": float(payload["h"][i]), "low": float(payload["l"][i]), "close": float(payload["c"][i]), "adjusted_close": float(payload["c"][i]), "volume": int(payload["v"][i])})
                        except (IndexError, TypeError, ValueError, OSError):
                            continue
                item["quotes"] = _merge(item.get("quotes", []), incoming)
                item["checked_through"][kind] = today.isoformat()
                item["status"] = "ok" if item["quotes"] else "no_quotes"
            elif kind in {"dividends", "splits"}:
                endpoint = "stock/dividend" if kind == "dividends" else "stock/split"
                rows = get_json(endpoint, {"symbol": symbol, "from": from_date, "to": today.isoformat()}, api_key)
                calls += 1
                if isinstance(rows, list):
                    actions = dict(item.get("corporate_actions") or {})
                    actions[kind] = _merge(actions.get(kind, []), rows)
                    item["corporate_actions"] = actions
                item["checked_through"][kind] = today.isoformat()
            else:
                item["live_quote"] = get_json("quote", {"symbol": symbol}, api_key)
                calls += 1
                item["checked_through"][kind] = today.isoformat()
            item["fetched_at_utc"] = datetime.now(UTC).isoformat()
            item["dataset_errors"] = {}
        except api_budget.BudgetExhausted as error:
            print(f"Finnhub: {error}", flush=True)
            cursor = (cursor - 1) % len(tasks)
            STATE.write_text(json.dumps({"cursor": cursor, "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
            break
        except FinnhubError as error:
            if "http 403" in str(error).casefold():
                item.setdefault("denied_until", {})[kind] = (today + timedelta(days=DENIED_RETRY_DAYS)).isoformat()
            elif "http 429" in str(error).casefold():
                api_budget.block("finnhub", 0.05)
            calls += 1
            item.setdefault("dataset_errors", {})[kind] = str(error)
            print(f"Finnhub {isin}/{symbol} ({kind}): {error}", flush=True)
        _save(results, calls)
        STATE.write_text(json.dumps({"cursor": cursor, "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
        time.sleep(1.05)
    return {"api_calls": calls, "visited_steps": visited, "cursor": cursor, "securities": len(results)}


if __name__ == "__main__":
    print(f"Finnhub-Zyklus: {run_cycle()}", flush=True)
