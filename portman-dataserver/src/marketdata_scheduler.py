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
_last_twelve_data_request = 0.0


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
        raise RuntimeError(f"HTTP {error.code}") from None
    except (TimeoutError, urllib.error.URLError, OSError, json.JSONDecodeError) as error:
        raise RuntimeError(type(error).__name__) from None


def _twelve_data_request(url: str, key: str) -> Any:
    """Hält die Basic-Grenze von acht Twelve-Data-Credits pro Minute ein."""
    global _last_twelve_data_request
    wait = TWELVE_DATA_MIN_REQUEST_INTERVAL - (time.monotonic() - _last_twelve_data_request)
    if wait > 0:
        time.sleep(wait)
    try:
        return _request_json(url, {"Authorization": f"apikey {key}"})
    finally:
        _last_twelve_data_request = time.monotonic()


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
            rows.setdefault(str(row["date"]), row)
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
    payload = _request_json(url, {"Authorization": f"Token {key}"})
    return [row for value in payload if isinstance(value, dict) if (row := _normalize(value, "tiingo"))]


def _fetch_twelve_data(symbol: str, key: str, start: str) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"symbol": symbol, "interval": "1day", "start_date": start, "end_date": TODAY.isoformat(), "outputsize": 5000, "format": "JSON"})
    payload = _twelve_data_request(f"https://api.twelvedata.com/time_series?{query}", key)
    if not isinstance(payload, dict) or payload.get("status") == "error":
        raise RuntimeError(str((payload or {}).get("message", "Twelve Data returned no series"))[:160])
    values = payload.get("values", [])
    return [row for value in values if isinstance(value, dict) if (row := _normalize(value, "twelve_data"))]


def _fetch_twelve_data_intraday(symbol: str, key: str) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"symbol": symbol, "interval": "1h", "outputsize": 72, "timezone": "UTC", "format": "JSON"})
    payload = _twelve_data_request(f"https://api.twelvedata.com/time_series?{query}", key)
    if not isinstance(payload, dict) or payload.get("status") == "error":
        raise RuntimeError(str((payload or {}).get("message", "Twelve Data returned no hourly series"))[:160])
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
    if not isinstance(payload, dict) or payload.get("status") == "error":
        raise RuntimeError(str((payload or {}).get("message", "Twelve Data returned no quote"))[:160])
    try:
        price = float(payload.get("close") or payload.get("price"))
    except (TypeError, ValueError):
        raise RuntimeError("Twelve Data returned no numeric Bitcoin quote") from None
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
    payload = _request_json(f"https://financialmodelingprep.com/stable/historical-price-eod/full?{query}")
    if not isinstance(payload, list):
        raise RuntimeError("FMP lieferte keine Kursreihe")
    return [row for value in payload if isinstance(value, dict) if (row := _normalize(value, "fmp"))]


def _fetch_marketstack(symbols: list[str], key: str, start: str) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    offset = 0
    while True:
        query = urllib.parse.urlencode({"access_key": key, "symbols": ",".join(symbols), "date_from": start, "date_to": TODAY.isoformat(), "limit": 1000, "offset": offset, "sort": "ASC"})
        payload = _request_json(f"https://api.marketstack.com/v1/eod?{query}")
        if not isinstance(payload, dict) or payload.get("error"):
            raise RuntimeError("Marketstack-Anfrage fehlgeschlagen")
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
        symbols: list[str] = []
        security_by_symbol: dict[str, dict[str, Any]] = {}
        for security in securities:
            symbol = _symbol(provider, security, symbol_map)
            if symbol:
                symbols.append(symbol)
                security_by_symbol[symbol.upper()] = security
        if not symbols:
            return {"api_calls": 0, "securities": 0}
        start = min(
            (date.fromisoformat((records.get(str(security["isin"])) or {}).get("checked_through", _initial_start(provider))) for security in securities),
            default=TODAY - timedelta(days=int(config["initial_days"])),
        ).isoformat()
        try:
            grouped = _fetch_marketstack(symbols, key, start)
        except RuntimeError as error:
            print(f"Marketstack: {error}", flush=True)
            return {"api_calls": 1, "securities": len(records)}
        for symbol, security in security_by_symbol.items():
            isin = str(security["isin"])
            item = records.setdefault(isin, {"isin": isin, "name": security.get("name"), "symbol": symbol, "quotes": [], "status": "pending"})
            item["quotes"] = _merge(item.get("quotes", []), grouped.get(symbol, []))
            item["checked_through"] = TODAY.isoformat()
            item["fetched_at_utc"] = datetime.now(UTC).isoformat()
            item["provider"] = config["name"]
            item["status"] = "ok" if item["quotes"] else "no_quotes"
        _save(provider, records)
        return {"api_calls": 1, "securities": len(securities)}

    calls = 0
    for security in securities:
        isin = str(security["isin"])
        symbol = _symbol(provider, security, symbol_map)
        item = records.setdefault(isin, {"isin": isin, "name": security.get("name"), "symbol": symbol or None, "quotes": [], "status": "pending"})
        if security.get("asset_type"):
            item["asset_type"] = security["asset_type"]
        if security.get("currency"):
            item["currency"] = security["currency"]
        if not symbol:
            item.update({"status": "symbol_not_found", "error": "Für dieses Wertpapier ist kein Symbol zugeordnet."})
            _save(provider, records)
            continue
        if config.get("us_only") and "." in symbol:
            item.update({"status": "market_not_supported", "error": "Der Gratisplan von FMP deckt hier keine ausländische Börsennotierung ab."})
            _save(provider, records)
            continue
        checked = item.get("checked_through")
        start = (date.fromisoformat(checked) + timedelta(days=1)).isoformat() if checked else _initial_start(provider)
        is_crypto = security.get("asset_type") == "crypto"
        if start > TODAY.isoformat() and not is_crypto and provider != "twelve_data":
            continue
        series_error: RuntimeError | None = None
        if provider == "twelve_data":
            try:
                intraday = _fetch_twelve_data_intraday(symbol, key)
                item["intraday_quotes"] = _merge_intraday(item.get("intraday_quotes", []), intraday)
                item["intraday_fetched_at_utc"] = datetime.now(UTC).isoformat()
                item["provider"] = config["name"]
                item["status"] = "ok"
                item.setdefault("dataset_errors", {}).pop("intraday_quotes", None)
                calls += 1
            except RuntimeError as error:
                series_error = error
                item.setdefault("dataset_errors", {})["intraday_quotes"] = str(error)
                print(f"{config['name']} {isin}/{symbol} stündlich: {error}", flush=True)

            if series_error is None and start <= TODAY.isoformat():
                try:
                    rows = _fetch_twelve_data(symbol, key, start)
                    item["quotes"] = _merge(item.get("quotes", []), rows)
                    item.update({"checked_through": TODAY.isoformat(), "fetched_at_utc": datetime.now(UTC).isoformat(), "provider": config["name"], "status": "ok" if item["quotes"] else "no_quotes"})
                    item.setdefault("dataset_errors", {}).pop("quotes", None)
                    calls += 1
                except RuntimeError as error:
                    series_error = error
                    item.setdefault("dataset_errors", {})["quotes"] = str(error)
                    print(f"{config['name']} {isin}/{symbol}: {error}", flush=True)

            if series_error is None and is_crypto:
                try:
                    item["live_quote"] = _fetch_twelve_data_live_quote(symbol, key)
                    item["live_quote_fetched_at_utc"] = datetime.now(UTC).isoformat()
                    item.setdefault("dataset_errors", {}).pop("live_quote", None)
                    calls += 1
                except RuntimeError as error:
                    series_error = error
                    item.setdefault("dataset_errors", {})["live_quote"] = str(error)
                    print(f"{config['name']} {isin}/{symbol} live: {error}", flush=True)

            _save(provider, records)
            if series_error and any(marker in str(series_error).casefold() for marker in ("http 401", "http 403", "http 429", "limit", "credits", "quota")):
                break
            continue

        try:
            if start <= TODAY.isoformat():
                if provider == "tiingo":
                    rows = _fetch_tiingo(symbol, key, start)
                else:
                    rows = _fetch_fmp(symbol, key, start)
                calls += 1
                item["quotes"] = _merge(item.get("quotes", []), rows)
                item.update({"checked_through": TODAY.isoformat(), "fetched_at_utc": datetime.now(UTC).isoformat(), "provider": config["name"], "status": "ok" if item["quotes"] else "no_quotes"})
                item.pop("error", None)
            _save(provider, records)
        except RuntimeError as error:
            series_error = error
            item.setdefault("dataset_errors", {})["quotes"] = str(error)
            item["status"] = "error" if not item.get("quotes") else "ok"
            _save(provider, records)
            print(f"{config['name']} {isin}/{symbol}: {error}", flush=True)
        if series_error and any(marker in str(series_error).casefold() for marker in ("http 401", "http 403", "http 429", "limit", "credits", "quota")):
            break
    print(f"{config['name']}-Zyklus: {calls} API-Aufrufe, {len(securities)} Wertpapiere geprüft.", flush=True)
    return {"api_calls": calls, "securities": len(securities)}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Nutzung: python marketdata_scheduler.py tiingo|twelve_data|fmp|marketstack")
    print(f"Ergebnis: {run_provider(sys.argv[1])}", flush=True)
