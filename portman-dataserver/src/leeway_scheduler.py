"""Tagesbudget-gesteuerter, inkrementeller Leeway-Abruf."""

from __future__ import annotations

import json
import hashlib
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import api_budget
import price_coverage

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
YAHOO_FILE = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
OUTPUT = DATA_DIR / "leeway_prices.json"
STATE = DATA_DIR / "leeway_scheduler_state.json"
API = "https://api.leeway.tech/api/v1/public"
MAX_UNITS = 50
OVERLAP_DAYS = 10
# Preis je Abruf in Leeway-Einheiten und Abstand in Tagen: Bei rund 60 Wertpapieren kosten Kurse alle zwei Tage und
# monatliche Maßnahmen gut 30 der 50 Einheiten. Papiere, die andere Quellen täglich liefern, genügen einmal im Monat.
COST = {"resolve": 1, "quotes": 1, "dividends": 2, "splits": 1}
COVERED_INTERVAL_DAYS = 30
INTERVAL_DAYS = {"resolve": 30, "quotes": 2, "dividends": 30, "splits": 30}


class LeewayError(RuntimeError):
    pass


def get_json(path: str, api_key: str, params: dict[str, str] | None = None, cost: int = 1) -> Any:
    api_budget.reserve("leeway", cost)
    query = {**(params or {}), "apitoken": api_key}
    url = f"{API}/{path}?{urllib.parse.urlencode(query)}"
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "PortmanNL/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        # Never include the request URL: Leeway accepts its token in the query string.
        detail = error.read(300).decode("utf-8", "replace").replace(api_key, "[Schlüssel entfernt]")
        raise LeewayError(f"Leeway HTTP {error.code}; Antwort: {detail}") from None
    except (OSError, json.JSONDecodeError) as error:
        raise LeewayError(f"Leeway-Abfrage fehlgeschlagen: {error}") from None


def _read() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    source = json.loads(YAHOO_FILE.read_text(encoding="utf-8"))
    securities = [{"isin": item["isin"], "name": item.get("name") or item["isin"]} for item in source.get("securities", []) if item.get("isin")]
    data = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.is_file() else {}
    existing = {item["isin"]: item for item in data.get("securities", []) if item.get("isin")}
    return securities, existing


def _save(results: dict[str, dict[str, Any]], calls: int) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temp = OUTPUT.with_suffix(".json.tmp")
    temp.write_text(json.dumps({"provider": "Leeway", "fetched_at_utc": datetime.now(UTC).isoformat(), "api_calls_this_run": calls, "securities": list(results.values())}, ensure_ascii=False), encoding="utf-8")
    temp.replace(OUTPUT)


def _merge(existing: list[dict[str, Any]], incoming: list[dict[str, Any]], identity: str = "date") -> list[dict[str, Any]]:
    rows = {str(item.get(identity)): item for item in existing if item.get(identity)}
    for item in incoming:
        if item.get(identity):
            rows[str(item[identity])] = item
    return [rows[key] for key in sorted(rows)]


def _due(item: dict[str, Any], step: str, today: date, covered: bool = False) -> bool:
    checked = item.get("checked_through", {}).get(step)
    try:
        return checked is None or (today - date.fromisoformat(checked)).days >= (COVERED_INTERVAL_DAYS if covered else INTERVAL_DAYS[step])
    except (TypeError, ValueError):
        return True


def run_cycle() -> dict[str, int]:
    api_key = os.environ.get("LEEWAY_API_KEY")
    if not api_key:
        raise LeewayError("LEEWAY_API_KEY ist nicht gesetzt.")
    key_fingerprint = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    securities, results = _read()
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
        cursor = max(0, int(state.get("cursor", 0)))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        state = {}
        cursor = 0
    if state.get("quota_exhausted_on") == date.today().isoformat():
        print("Leeway meldet für diesen Schlüssel ein Tageskontingent von 0; heute wird nicht erneut angefragt.", flush=True)
        return {"api_calls": 0, "visited_steps": 0, "cursor": cursor, "securities": len(results)}
    if state.get("auth_error_key_hash") == key_fingerprint:
        print("Leeway wartet auf einen gültigen API-Schlüssel; mit diesem Schlüssel wird nicht erneut angefragt.", flush=True)
        return {"api_calls": 0, "visited_steps": 0, "cursor": cursor, "securities": len(results)}
    if not securities:
        raise LeewayError("Keine ISINs in der Yahoo-Wertpapierliste.")
    calls = visited = units = 0
    today = date.today()
    covered = price_coverage.widely_covered(DATA_DIR, today)
    steps = ("resolve", "quotes", "dividends", "splits")
    while units < MAX_UNITS and visited < len(securities) * len(steps):
        idx = cursor % (len(securities) * len(steps))
        security = securities[idx // len(steps)]
        step = steps[idx % len(steps)]
        isin = security["isin"]
        item = results.setdefault(isin, {"isin": isin, "name": security["name"], "provider": "Leeway", "status": "pending", "quotes": [], "corporate_actions": {"dividends": [], "splits": []}, "checked_through": {}})
        cursor += 1
        visited += 1
        symbol = item.get("symbol")
        if step == "resolve" and symbol:
            continue
        if not _due(item, step, today, isin in covered):
            continue
        if step != "resolve" and not symbol:
            continue
        try:
            if step == "resolve":
                found = get_json(f"general/isin/{urllib.parse.quote(isin, safe='')}", api_key)
                calls += 1
                units += COST[step]
                item.setdefault("checked_through", {})["resolve"] = today.isoformat()
                if isinstance(found, list):
                    match = next((row for row in found if str(row.get("ISIN") or "").upper() == isin.upper()), None)
                    if match is None and len(found) == 1:
                        match = found[0]
                    if match and match.get("Code") and match.get("Exchange"):
                        item.update({"symbol": f"{match['Code']}.{match['Exchange']}", "currency": match.get("currencyCode"), "status": "resolved"})
                    else:
                        item.update({"status": "symbol_not_found"})
            elif step == "quotes":
                checked = item.get("checked_through", {}).get("quotes")
                start = (date.fromisoformat(checked) - timedelta(days=OVERLAP_DAYS)).isoformat() if checked else "1999-01-01"
                rows = get_json(f"historicalquotes/{urllib.parse.quote(symbol, safe='.')}", api_key, {"from": start, "to": today.isoformat()})
                calls += 1
                units += COST[step]
                if isinstance(rows, list):
                    normalized = []
                    for row in rows:
                        try:
                            normalized.append({"date": str(row["date"]), "open": float(row["open"]) if row.get("open") is not None else None, "high": float(row["high"]) if row.get("high") is not None else None, "low": float(row["low"]) if row.get("low") is not None else None, "close": float(row["close"]), "adjusted_close": float(row["adjusted_close"]) if row.get("adjusted_close") is not None else None, "volume": row.get("volume")})
                        except (KeyError, TypeError, ValueError):
                            continue
                    item["quotes"] = _merge(item.get("quotes", []), normalized)
                    item["checked_through"]["quotes"] = today.isoformat()
                    item["status"] = "ok" if item["quotes"] else "no_quotes"
            elif step == "dividends":
                checked = item.get("checked_through", {}).get("dividends")
                start = (date.fromisoformat(checked) - timedelta(days=OVERLAP_DAYS)).isoformat() if checked else "1999-01-01"
                rows = get_json(f"dividends/{urllib.parse.quote(symbol, safe='.')}", api_key, {"from": start, "to": today.isoformat()}, COST[step])
                calls += 1
                units += COST[step]
                if isinstance(rows, list):
                    item["corporate_actions"]["dividends"] = _merge(item["corporate_actions"].get("dividends", []), rows)
                    item["checked_through"]["dividends"] = today.isoformat()
            elif step == "splits":
                checked = item.get("checked_through", {}).get("splits")
                start = (date.fromisoformat(checked) - timedelta(days=OVERLAP_DAYS)).isoformat() if checked else "1999-01-01"
                rows = get_json(f"splits/{urllib.parse.quote(symbol, safe='.')}", api_key, {"from": start, "to": today.isoformat()})
                calls += 1
                units += COST[step]
                if isinstance(rows, list):
                    item["corporate_actions"]["splits"] = _merge(item["corporate_actions"].get("splits", []), rows)
                    item["checked_through"]["splits"] = today.isoformat()
            item["fetched_at_utc"] = datetime.now(UTC).isoformat()
            item["provider"] = "Leeway"
            item["dataset_errors"] = {}
        except api_budget.BudgetExhausted as error:
            print(f"Leeway: {error}", flush=True)
            STATE.write_text(json.dumps({"cursor": cursor - 1, "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
            break
        except LeewayError as error:
            calls += 1
            units += COST[step]
            item.setdefault("dataset_errors", {})[step] = str(error)
            print(f"Leeway {isin} ({step}): {error}", flush=True)
            if "http 429" in str(error).casefold() and "limit of 0 requests per day" in str(error).casefold():
                STATE.write_text(json.dumps({"cursor": cursor, "quota_exhausted_on": today.isoformat(), "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
                break
            if "http 401" in str(error).casefold() and "apitoken is not valid" in str(error).casefold():
                STATE.write_text(json.dumps({"cursor": cursor, "auth_error_key_hash": key_fingerprint, "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
                break
            if "http 429" in str(error).casefold():
                # Kontingent verbraucht: an derselben Stelle später weitermachen statt alle übrigen Schritte zu verlieren.
                api_budget.block("leeway", 6)
                STATE.write_text(json.dumps({"cursor": cursor - 1, "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
                break
        _save(results, calls)
        STATE.write_text(json.dumps({"cursor": cursor, "updated_at_utc": datetime.now(UTC).isoformat()}), encoding="utf-8")
        time.sleep(0.25)
    return {"api_calls": calls, "units": units, "visited_steps": visited, "cursor": cursor, "securities": len(results)}


if __name__ == "__main__":
    print(f"Leeway-Zyklus: {run_cycle()}", flush=True)
