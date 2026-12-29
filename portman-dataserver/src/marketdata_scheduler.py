"""Kursabrufe für Tiingo, Twelve Data, FMP und Marketstack."""

from __future__ import annotations

import json
import os
import sys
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
SYMBOL_MAP_FILE = DATA_DIR / "provider_symbol_map.json"
PROVIDERS: dict[str, dict[str, Any]] = {
    "tiingo": {"name": "Tiingo", "key": "TIINGO_API_KEY", "file": "tiingo_prices.json", "initial_days": 365 * 5},
    "twelve_data": {"name": "Twelve Data", "key": "TWELVE_DATA_API_KEY", "file": "twelve_data_prices.json", "initial_days": 365 * 5},
    "fmp": {"name": "Financial Modeling Prep", "key": "FMP_API_KEY", "file": "fmp_prices.json", "initial_days": 365 * 5, "us_only": True},
    "marketstack": {"name": "Marketstack", "key": "MARKETSTACK_API_KEY", "file": "marketstack_prices.json", "initial_days": 365},
}
TODAY = date.today()
TWELVE_DATA_MIN_REQUEST_INTERVAL = 7.6
OVERLAP_DAYS = 10
UNSUPPORTED_CODES = {400, 402, 403, 404}
UNSUPPORTED_RETRY_DAYS = 7
MAX_DENIED_IN_A_ROW = 10
MARKETSTACK_BATCH = 3
_last_twelve_data_request = 0.0


class ApiError(RuntimeError):
    """Fehlerantwort eines Anbieters mit HTTP- oder Meldungscode."""

    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = code


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _securities() -> list[dict[str, Any]]:
    data = _read_json(YAHOO_FILE, {})
    return [item for item in data.get("securities", []) if item.get("isin")]


def _load_map() -> dict[str, dict[str, str]]:
    data = _read_json(SYMBOL_MAP_FILE, {})
    return data if isinstance(data, dict) else {}


def _symbol(provider: str, security: dict[str, Any], symbol_map: dict[str, dict[str, str]]) -> str:
    overrides = symbol_map.get(provider, {})
    provider_symbols = security.get("provider_symbols", {})
    specific = provider_symbols.get(provider) if isinstance(provider_symbols, dict) else None
    return str(overrides.get(str(security["isin"])) or specific or security.get("symbol") or "").strip()


def _request_json(url: str, headers: dict[str, str] | None = None) -> Any:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Portman-Dataserver/1.0 contact=local-user", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise ApiError(f"HTTP {error.code}", error.code) from None
    except (TimeoutError, urllib.error.URLError, OSError, json.JSONDecodeError) as error:
        raise ApiError(type(error).__name__) from None


def _twelve_data_request(url: str, key: str) -> Any:
    """Hält die Basic-Grenze von acht Twelve-Data-Credits pro Minute ein."""
    global _last_twelve_data_request
    api_budget.reserve("twelve_data")
    wait = TWELVE_DATA_MIN_REQUEST_INTERVAL - (time.monotonic() - _last_twelve_data_request)
    if wait > 0:
        time.sleep(wait)
    try:
        payload = _request_json(url, {"Authorization": f"apikey {key}"})
    finally:
        _last_twelve_data_request = time.monotonic()
    if not isinstance(payload, dict) or payload.get("status") == "error":
        details = payload if isinstance(payload, dict) else {}
        code = details.get("code")
        raise ApiError(str(details.get("message") or "Twelve Data lieferte keine Daten")[:160], code if isinstance(code, int) else 0)
    return payload


def _normalize(row: dict[str, Any], provider: str) -> dict[str, Any] | None:
    day = str(row.get("date") or row.get("datetime") or "")[:10]
    if not day:
        return None
    close = row.get("close") or row.get("price")
    if close is None:
        return None
    def numeric(*fields: str) -> float | None:
        for field in fields:
            try:
                value = row.get(field)
                return float(value) if value not in (None, "") else None
            except (TypeError, ValueError):
                continue
        return None
    try:
        volume_value = row.get("volume")
        volume = int(float(volume_value)) if volume_value not in (None, "") else None
    except (TypeError, ValueError):
        volume = None
    return {
        "date": day,
        "open": numeric("open"),
        "high": numeric("high"),
        "low": numeric("low"),
        "close": numeric("close", "price"),
        "adjusted_close": numeric("adjClose", "adj_close", "adjusted_close", "adjustedClose", "close"),
        "volume": volume,
    }


def _merge(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = {str(row.get("date")): row for row in existing if row.get("date")}
    for row in incoming:
        if row.get("date"):
            # Der neuere Abruf gilt: Er ersetzt auch den Zwischenstand eines damals laufenden Handelstags.
            rows[str(row["date"])] = row
    return [rows[day] for day in sorted(rows)]


def _save(provider: str, records: dict[str, dict[str, Any]]) -> None:
    path = DATA_DIR / str(PROVIDERS[provider]["file"])
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(
            {"provider": PROVIDERS[provider]["name"], "fetched_at_utc": datetime.now(UTC).isoformat(), "securities": list(records.values())},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    temporary.replace(path)


def _fetch_tiingo(symbol: str, key: str, start: str) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"startDate": start, "endDate": TODAY.isoformat(), "format": "json"})
    url = f"https://api.tiingo.com/tiingo/daily/{urllib.parse.quote(symbol, safe='.-')}/prices?{query}"
    api_budget.reserve("tiingo")
    payload = _request_json(url, {"Authorization": f"Token {key}"})
    if not isinstance(payload, list):
        raise ApiError("Tiingo lieferte keine Kursreihe")
    return [row for value in payload if isinstance(value, dict) if (row := _normalize(value, "tiingo"))]


def _fetch_twelve_data(symbol: str, key: str, start: str) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"symbol": symbol, "interval": "1day", "start_date": start, "end_date": TODAY.isoformat(), "outputsize": 5000, "format": "JSON"})
    payload = _twelve_data_request(f"https://api.twelvedata.com/time_series?{query}", key)
    values = payload.get("values", [])
    return [row for value in values if isinstance(value, dict) if (row := _normalize(value, "twelve_data"))]


def _fetch_twelve_data_intraday(symbol: str, key: str) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"symbol": symbol, "interval": "1h", "outputsize": 72, "timezone": "UTC", "format": "JSON"})
    payload = _twelve_data_request(f"https://api.twelvedata.com/time_series?{query}", key)
    rows = []
    for value in payload.get("values", []):
        if not isinstance(value, dict):
            continue
        row = _normalize(value, "twelve_data")
        stamp = str(value.get("datetime") or "").strip()
        if row and stamp:
            row["datetime"] = stamp
            rows.append(row)
    return rows


def _fetch_twelve_data_live_quote(symbol: str, key: str) -> dict[str, Any]:
    query = urllib.parse.urlencode({"symbol": symbol})
    payload = _twelve_data_request(f"https://api.twelvedata.com/quote?{query}", key)
    try:
        price = float(payload.get("close") or payload.get("price"))
    except (TypeError, ValueError):
        raise ApiError("Twelve Data lieferte keinen Bitcoin-Kurs") from None
    return {"price": price, "datetime": payload.get("datetime"), "timestamp": payload.get("timestamp"), "volume": payload.get("volume")}


def _merge_intraday(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = {str(row.get("datetime")): row for row in existing if row.get("datetime")}
    for row in incoming:
        if row.get("datetime"):
            rows[str(row["datetime"])] = row
    cutoff = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    return [rows[stamp] for stamp in sorted(rows) if stamp >= cutoff]


def _fetch_fmp(symbol: str, key: str, start: str) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"symbol": symbol, "from": start, "to": TODAY.isoformat(), "apikey": key})
    api_budget.reserve("fmp")
    payload = _request_json(f"https://financialmodelingprep.com/stable/historical-price-eod/full?{query}")
    if not isinstance(payload, list):
        raise ApiError("FMP lieferte keine Kursreihe")
    return [row for value in payload if isinstance(value, dict) if (row := _normalize(value, "fmp"))]


def _fetch_marketstack(symbols: list[str], key: str, start: str) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    offset = 0
    while True:
        query = urllib.parse.urlencode({"access_key": key, "symbols": ",".join(symbols), "date_from": start, "date_to": TODAY.isoformat(), "limit": 1000, "offset": offset, "sort": "ASC"})
        # Marketstack zählt jedes Symbol einer Sammelanfrage einzeln.
        api_budget.reserve("marketstack", len(symbols))
        payload = _request_json(f"https://api.marketstack.com/v1/eod?{query}")
        if not isinstance(payload, dict) or payload.get("error"):
            raise ApiError("Marketstack-Anfrage fehlgeschlagen")
        page = payload.get("data", [])
        for value in page:
            if not isinstance(value, dict):
                continue
            row = _normalize(value, "marketstack")
            if row:
                grouped.setdefault(str(value.get("symbol", "")).upper(), []).append(row)
        pagination = payload.get("pagination", {})
        total = int(pagination.get("total", 0)) if isinstance(pagination, dict) else 0
        offset += len(page)
        if not page or not total or offset >= total:
            break
    return grouped


def _initial_start(provider: str) -> str:
    days = int(PROVIDERS[provider]["initial_days"])
    return (TODAY - timedelta(days=days)).isoformat()


def run_provider(provider: str) -> dict[str, int]:
    if provider not in PROVIDERS:
        raise ValueError(f"Unbekannter Anbieter: {provider}")
    config = PROVIDERS[provider]
    key = os.environ.get(str(config["key"]), "").strip()
    if not key:
        raise RuntimeError(f"{config['key']} ist nicht gesetzt.")
    securities = _securities()
    if provider == "twelve_data":
        securities.insert(0, {"isin": "BTC-USD", "asset_type": "crypto", "name": "Bitcoin (USD)", "symbol": "BTC-USD",
                              "currency": "USD", "provider_symbols": {"twelve_data": "BTC/USD"}})
    if not securities:
        raise RuntimeError("Die lokale Yahoo-ISIN-Liste ist leer.")
    records_data = _read_json(DATA_DIR / str(config["file"]), {})
    records = {str(item["isin"]): item for item in records_data.get("securities", []) if item.get("isin")}
    symbol_map = _load_map()

    if provider == "marketstack":
        candidates = [(security, symbol) for security in securities if (symbol := _symbol(provider, security, symbol_map))]
        candidates.sort(key=lambda pair: str((records.get(str(pair[0]["isin"])) or {}).get("attempted_at_utc") or ""))
        batch = candidates[:MARKETSTACK_BATCH]
        if not batch:
            return {"api_calls": 0, "securities": 0}
        entries = []
        for security, symbol in batch:
            isin = str(security["isin"])
            entries.append((symbol, records.setdefault(isin, {"isin": isin, "name": security.get("name"), "symbol": symbol, "quotes": [], "status": "pending"})))
        start = min(_quote_start(provider, item) for _symbol_name, item in entries)
        try:
            grouped = _fetch_marketstack([symbol for symbol, _item in entries], key, start)
        except api_budget.BudgetExhausted as error:
            print(f"Marketstack: {error}", flush=True)
            return {"api_calls": 0, "securities": len(records)}
        except ApiError as error:
            print(f"Marketstack: {error}", flush=True)
            if error.code == 429:
                api_budget.block(provider, 24.0)
            grouped = None
        for symbol, item in entries:
            item["attempted_at_utc"] = datetime.now(UTC).isoformat()
            if grouped is None:
                item["status"] = "ok" if item.get("quotes") else "error"
                continue
            rows = grouped.get(symbol.upper(), [])
            item["quotes"] = _merge(item.get("quotes", []), rows)
            item.update({"checked_through": TODAY.isoformat(), "fetched_at_utc": datetime.now(UTC).isoformat(), "provider": config["name"],
                         "status": "ok" if item["quotes"] else "no_quotes"})
            if rows:
                item["gaps_checked"] = True
        _save(provider, records)
        return {"api_calls": len(batch), "securities": len(securities)}

    calls = denied_in_a_row = 0
    # Zuerst Papiere mit Kursen, jeweils die am längsten nicht geprüften: Bricht ein Lauf am Limit ab, kommen die übrigen zuerst dran.
    securities.sort(key=lambda security: (not (records.get(str(security["isin"])) or {}).get("quotes"),
                                          str((records.get(str(security["isin"])) or {}).get("attempted_at_utc") or "")))
    for security in securities:
        isin = str(security["isin"])
        symbol = _symbol(provider, security, symbol_map)
        item = records.setdefault(isin, {"isin": isin, "name": security.get("name"), "symbol": symbol or None, "quotes": [], "status": "pending"})
        for field in ("asset_type", "currency"):
            if security.get(field):
                item[field] = security[field]
        if not symbol:
            item.update({"status": "symbol_not_found", "error": "Für dieses Wertpapier ist kein Symbol zugeordnet."})
            continue
        if config.get("us_only") and "." in symbol:
            item.update({"status": "market_not_supported", "error": "Der Gratisplan von FMP deckt hier keine ausländische Börsennotierung ab."})
            continue
        if item.get("symbol") != symbol:
            item.pop("unsupported_until", None)
            item["symbol"] = symbol
        if str(item.get("unsupported_until") or "") > TODAY.isoformat():
            continue
        steps = _due_steps(provider, security, item)
        if not steps:
            continue
        item["attempted_at_utc"] = datetime.now(UTC).isoformat()
        stop = False
        for step in steps:
            try:
                _run_step(provider, step, symbol, key, item)
                calls += 1
                denied_in_a_row = 0
                item["provider"] = config["name"]
                item.setdefault("dataset_errors", {}).pop(step, None)
                item.pop("unsupported_until", None)
                if step == "quotes":
                    item.pop("error", None)
            except api_budget.BudgetExhausted as error:
                print(f"{config['name']}: {error}", flush=True)
                stop = True
            except ApiError as error:
                calls += 1
                item.setdefault("dataset_errors", {})[step] = str(error)
                print(f"{config['name']} {isin}/{symbol} ({step}): {error}", flush=True)
                if error.code == 429:
                    api_budget.block(provider, 6.0 if "day" in str(error).casefold() else 1.0)
                    stop = True
                elif error.code == 401:
                    stop = True
                elif error.code in UNSUPPORTED_CODES and not item.get("quotes"):
                    denied_in_a_row += 1
                    if denied_in_a_row >= MAX_DENIED_IN_A_ROW and not any(row.get("quotes") for row in records.values()):
                        # Noch nie ein Erfolg: eher ein Problem mit dem Schlüssel als mit jedem einzelnen Symbol.
                        print(f"{config['name']}: {denied_in_a_row} Ablehnungen nacheinander; Schlüssel und Tarif prüfen.", flush=True)
                        stop = True
                    else:
                        item.update({"status": "market_not_supported", "error": f"{config['name']} liefert dieses Symbol im genutzten Tarif nicht ({error}).",
                                     "unsupported_until": (TODAY + timedelta(days=UNSUPPORTED_RETRY_DAYS)).isoformat()})
                else:
                    item["status"] = "ok" if item.get("quotes") else "error"
                break
            if stop:
                break
        _save(provider, records)
        if stop:
            break
    _save(provider, records)
    print(f"{config['name']}-Zyklus: {calls} API-Aufrufe, {len(securities)} Wertpapiere geprüft.", flush=True)
    return {"api_calls": calls, "securities": len(securities)}


def _due_steps(provider: str, security: dict[str, Any], item: dict[str, Any]) -> list[str]:
    """Tageskurse einmal je Tag, Stundenkurse und Livekurs bei jedem Lauf (nur Twelve Data)."""
    steps = ["quotes"] if item.get("checked_through") != TODAY.isoformat() or not item.get("gaps_checked") else []
    if provider == "twelve_data":
        steps.append("intraday_quotes")
        if security.get("asset_type") == "crypto":
            steps.append("live_quote")
    return steps


def _quote_start(provider: str, item: dict[str, Any]) -> str:
    """Überlappt mit den letzten Tagen: Ein Lauf vor Börsenschluss kennt den Schlusskurs des Tages noch nicht."""
    checked = item.get("checked_through")
    if checked and item.get("gaps_checked"):
        return (date.fromisoformat(checked) - timedelta(days=OVERLAP_DAYS)).isoformat()
    # Einmalig die ganze Reihe, damit frühere Lücken geschlossen werden.
    known = [str(row["date"]) for row in item.get("quotes", []) if row.get("date")]
    return min([_initial_start(provider), *known])


def _run_step(provider: str, step: str, symbol: str, key: str, item: dict[str, Any]) -> None:
    stamp = datetime.now(UTC).isoformat()
    if step == "intraday_quotes":
        item["intraday_quotes"] = _merge_intraday(item.get("intraday_quotes", []), _fetch_twelve_data_intraday(symbol, key))
        item["intraday_fetched_at_utc"] = stamp
        item["status"] = "ok"
    elif step == "live_quote":
        item["live_quote"] = _fetch_twelve_data_live_quote(symbol, key)
        item["live_quote_fetched_at_utc"] = stamp
    else:
        fetch = {"tiingo": _fetch_tiingo, "fmp": _fetch_fmp, "twelve_data": _fetch_twelve_data}[provider]
        rows = fetch(symbol, key, _quote_start(provider, item))
        item["quotes"] = _merge(item.get("quotes", []), rows)
        item.update({"checked_through": TODAY.isoformat(), "fetched_at_utc": stamp, "status": "ok" if item["quotes"] else "no_quotes"})
        if rows:
            item["gaps_checked"] = True


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Nutzung: python marketdata_scheduler.py tiingo|twelve_data|fmp|marketstack")
    print(f"Ergebnis: {run_provider(sys.argv[1])}", flush=True)
