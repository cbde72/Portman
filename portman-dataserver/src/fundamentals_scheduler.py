"""Holt Fundamentalkennzahlen schrittweise bei konfigurierten Datenanbietern."""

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

from status_log import send_gotify

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
SOURCE_FILE = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
OUTPUT = DATA_DIR / "fundamentals.json"
SYMBOL_MAP = DATA_DIR / "provider_symbol_map.json"
REFRESH_DAYS = 30
REQUEST_DELAY_SECONDS = 1.0
PROVIDER_KEYS = {
    "alpha_vantage": "ALPHA_VANTAGE_API_KEY",
    "eodhd": "EODHD_API_KEY",
    "finnhub": "FINNHUB_API_KEY",
    "fmp": "FMP_API_KEY",
}


def _read(path: Path, fallback: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback


def _get(url: str, headers: dict[str, str] | None = None) -> Any:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Portman-Dataserver/1.0 (local fundamentals fetcher)", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=35) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"HTTP {error.code}") from None
    except (TimeoutError, urllib.error.URLError, OSError, json.JSONDecodeError) as error:
        raise RuntimeError(type(error).__name__) from None


def _symbol(provider: str, security: dict[str, Any], symbol_map: dict[str, Any], cached: dict[str, Any]) -> str:
    isin = str(security.get("isin") or "")
    value = (symbol_map.get(provider) or {}).get(isin)
    if not value:
        value = (cached.get(isin) or {}).get("providers", {}).get(provider, {}).get("symbol")
    if not value and provider == "eodhd":
        value = (symbol_map.get("eodhd") or {}).get(isin)
        if not value:
            value = next((str(item.get("symbol")) for item in _read(DATA_DIR / "eodhd_prices.json", {}).get("securities", []) if item.get("isin") == isin), "")
    if not value:
        value = security.get("symbol") or security.get("yahoo_symbol") or ""
    symbol = str(value).strip()
    if provider in {"alpha_vantage", "finnhub", "fmp"} and "." in symbol:
        return ""
    if provider == "eodhd" and "." not in symbol:
        symbol = f"{symbol}.US"
    return symbol


def _fetch(provider: str, symbol: str, key: str) -> Any:
    encoded = urllib.parse.quote(symbol, safe=".-^")
    if provider == "alpha_vantage":
        query = urllib.parse.urlencode({"function": "OVERVIEW", "symbol": symbol, "apikey": key})
        payload = _get(f"https://www.alphavantage.co/query?{query}")
        if payload.get("Note") or payload.get("Information") or payload.get("Error Message"):
            raise RuntimeError(str(payload.get("Note") or payload.get("Information") or payload.get("Error Message"))[:160])
        if not payload or not payload.get("Symbol"):
            raise RuntimeError("Keine Alpha-Vantage-Overview für dieses Symbol")
        return payload
    if provider == "eodhd":
        query = urllib.parse.urlencode({"api_token": key, "fmt": "json"})
        payload = _get(f"https://eodhd.com/api/fundamentals/{encoded}?{query}")
        if not isinstance(payload, dict) or not payload:
            raise RuntimeError("Keine EODHD-Fundamentaldaten für dieses Symbol")
        return payload
    if provider == "finnhub":
        query = urllib.parse.urlencode({"symbol": symbol, "metric": "all", "token": key})
        payload = _get(f"https://finnhub.io/api/v1/stock/metric?{query}")
        if not isinstance(payload, dict) or not payload.get("metric"):
            raise RuntimeError("Keine Finnhub-Kennzahlen für dieses Symbol")
        return payload
    if provider == "fmp":
        query = urllib.parse.urlencode({"symbol": symbol, "apikey": key})
        metrics = _get(f"https://financialmodelingprep.com/stable/key-metrics?{query}")
        ratios = _get(f"https://financialmodelingprep.com/stable/ratios-ttm?{query}")
        if not metrics and not ratios:
            raise RuntimeError("Keine FMP-Kennzahlen für dieses Symbol")
        return {"key_metrics": metrics, "ratios_ttm": ratios}
    raise RuntimeError("Unbekannter Anbieter")


def run() -> dict[str, int]:
    securities = [item for item in _read(SOURCE_FILE, {}).get("securities", []) if item.get("isin")]
    if not securities:
        raise RuntimeError("Wertpapierliste fehlt oder ist leer")
    document = _read(OUTPUT, {"provider": "Fundamentaldaten", "securities": [], "cursors": {}})
    existing = {str(item["isin"]): item for item in document.get("securities", []) if item.get("isin")}
    symbol_map = _read(SYMBOL_MAP, {})
    today = date.today()
    updated = failed = waiting = 0
    provider_status = document.setdefault("provider_status", {})

    for provider, env_name in PROVIDER_KEYS.items():
        key = os.environ.get(env_name)
        if not key:
            waiting += 1
            print(f"{provider}: wartet auf {env_name}.", flush=True)
            continue
        blocked = provider_status.get(provider, {})
        if blocked.get("retry_after") and str(blocked["retry_after"]) >= today.isoformat():
            print(f"{provider}: pausiert bis {blocked['retry_after']} ({blocked.get('reason', 'Zugang nicht freigeschaltet')}).", flush=True)
            continue
        provider_status.pop(provider, None)
        eligible = []
        for security in securities:
            isin = str(security["isin"])
            entry = existing.setdefault(isin, {"isin": isin, "name": security.get("name"), "symbol": security.get("symbol"), "providers": {}})
            previous = (entry.get("providers") or {}).get(provider, {})
            checked_on = str(previous.get("checked_on") or "")
            if checked_on == today.isoformat():
                continue
            try:
                due = not checked_on or date.fromisoformat(checked_on) <= today - timedelta(days=REFRESH_DAYS)
            except ValueError:
                due = True
            if due and _symbol(provider, security, symbol_map, existing):
                eligible.append(security)
        if not eligible:
            print(f"{provider}: keine überfällige Kennzahlabfrage.", flush=True)
            continue

        cursor = int((document.get("cursors") or {}).get(provider, 0))
        security = eligible[cursor % len(eligible)]
        isin = str(security["isin"])
        symbol = _symbol(provider, security, symbol_map, existing)
        try:
            # EODHD rechnet Fundamentaldaten mit zehn, FMP braucht hier zwei Anfragen.
            api_budget.reserve(provider, {"eodhd": 10, "fmp": 2}.get(provider, 1))
        except api_budget.BudgetExhausted as error:
            print(f"{provider}: {error}", flush=True)
            continue
        try:
            metrics = _fetch(provider, symbol, key)
            entry = existing[isin]
            provider_data = entry.setdefault("providers", {}).setdefault(provider, {"history": []})
            stamp = datetime.now(UTC).isoformat()
            day = today.isoformat()
            history = provider_data.setdefault("history", [])
            if not any(row.get("date") == day for row in history):
                history.append({"date": day, "fetched_at_utc": stamp, "metrics": metrics})
                history.sort(key=lambda row: row["date"])
            provider_data.update({"symbol": symbol, "checked_on": day, "fetched_at_utc": stamp, "metrics": metrics, "status": "ok"})
            provider_status[provider] = {"status": "ok", "checked_on": day, "last_success_isin": isin}
            document.setdefault("cursors", {})[provider] = cursor + 1
            updated += 1
            print(f"{provider}: {isin} ({symbol}) aktualisiert; historische Snapshots bleiben erhalten.", flush=True)
            send_gotify("Portman: Kennzahl aktualisiert", f"{provider} · {security.get('name') or isin} · {isin}", priority=1)
        except (RuntimeError, ValueError, KeyError) as error:
            existing[isin].setdefault("providers", {}).setdefault(provider, {}).update({"symbol": symbol, "checked_on": today.isoformat(), "status": "error", "error": str(error)[:180]})
            document.setdefault("cursors", {})[provider] = cursor + 1
            failed += 1
            print(f"{provider}: {isin} ({symbol}) fehlgeschlagen: {error}", flush=True)
            message = str(error)
            if "premium endpoint" in message.lower() or "http 403" in message.lower():
                reason = "Premium-Zugang erforderlich" if "premium endpoint" in message.lower() else "HTTP 403: Fundamentals-Zugang nicht freigeschaltet"
                provider_status[provider] = {"status": "access_denied", "reason": reason, "checked_on": today.isoformat(), "retry_after": (today + timedelta(days=30)).isoformat()}
        time.sleep(REQUEST_DELAY_SECONDS)

    document.update({"provider": "Fundamentaldaten", "fetched_at_utc": datetime.now(UTC).isoformat(), "securities": list(existing.values())})
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    temporary.replace(OUTPUT)
    print(f"Fundamentalkennzahlen-Zyklus: {updated} Datensätze ergänzt, {failed} Fehler, {waiting} Anbieter ohne Schlüssel.", flush=True)
    return {"updated": updated, "failed": failed, "waiting": waiting}


if __name__ == "__main__":
    print(f"Ergebnis: {run()}", flush=True)
