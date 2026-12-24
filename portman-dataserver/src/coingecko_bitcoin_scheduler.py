"""Lädt Bitcoin-Kursreihe und aktuellen Preis über die CoinGecko-Demo-API."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import api_budget


ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
OUTPUT = DATA_DIR / "coingecko_prices.json"
API_KEY = os.environ.get("COINGECKO_API_KEY", "").strip()
BASE_URL = "https://api.coingecko.com/api/v3"
SECURITY_ID = "BTC-USD"


def _request_json(url: str) -> Any:
    api_budget.reserve("coingecko")
    request = urllib.request.Request(url, headers={"x-cg-demo-api-key": API_KEY, "User-Agent": "Portman-Dataserver/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"HTTP {error.code}") from None
    except (TimeoutError, urllib.error.URLError, OSError, json.JSONDecodeError) as error:
        raise RuntimeError(type(error).__name__) from None


def _market_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    prices = payload.get("prices", [])
    volumes = payload.get("total_volumes", [])
    grouped: dict[str, list[float]] = defaultdict(list)
    for timestamp, price in prices:
        day = datetime.fromtimestamp(float(timestamp) / 1000, UTC).date().isoformat()
        grouped[day].append(float(price))
    volume_by_day: dict[str, float] = {}
    for timestamp, volume in volumes:
        day = datetime.fromtimestamp(float(timestamp) / 1000, UTC).date().isoformat()
        volume_by_day[day] = float(volume)
    return [
        {"date": day, "open": values[0], "high": max(values), "low": min(values), "close": values[-1],
         "adjusted_close": values[-1], "volume": volume_by_day.get(day)}
        for day, values in sorted(grouped.items())
    ]


def _live_quote() -> dict[str, Any]:
    query = urllib.parse.urlencode({"ids": "bitcoin", "vs_currencies": "usd", "include_24hr_vol": "true",
                                    "include_24hr_change": "true", "include_market_cap": "true", "include_last_updated_at": "true"})
    payload = _request_json(f"{BASE_URL}/simple/price?{query}")
    bitcoin = payload.get("bitcoin", {}) if isinstance(payload, dict) else {}
    if not bitcoin.get("usd"):
        raise RuntimeError("CoinGecko lieferte keinen aktuellen Bitcoin-Preis.")
    return {"price": float(bitcoin["usd"]), "market_cap": bitcoin.get("usd_market_cap"),
            "volume_24h": bitcoin.get("usd_24h_vol"), "change_24h_pct": bitcoin.get("usd_24h_change"),
            "timestamp": bitcoin.get("last_updated_at")}


def run() -> int:
    if not API_KEY:
        raise RuntimeError("COINGECKO_API_KEY ist nicht gesetzt.")
    previous: dict[str, Any] = {}
    if OUTPUT.is_file():
        document = json.loads(OUTPUT.read_text(encoding="utf-8"))
        previous = next((item for item in document.get("securities", []) if item.get("isin") == SECURITY_ID), {})
    days = 365 if not previous.get("quotes") else 30
    query = urllib.parse.urlencode({"vs_currency": "usd", "days": days})
    chart = _request_json(f"{BASE_URL}/coins/bitcoin/market_chart?{query}")
    incoming = _market_rows(chart if isinstance(chart, dict) else {})
    known = {str(row.get("date")): row for row in previous.get("quotes", []) if row.get("date")}
    for row in incoming:
        known[row["date"]] = row
    quotes = [known[day] for day in sorted(known)]
    item = {
        "isin": SECURITY_ID, "asset_type": "crypto", "name": "Bitcoin (USD)", "symbol": "bitcoin",
        "currency": "USD", "provider": "CoinGecko", "status": "ok" if quotes else "no_quotes",
        "fetched_at_utc": datetime.now(UTC).isoformat(), "live_quote": _live_quote(), "quotes": quotes,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"provider": "CoinGecko", "securities": [item]}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(OUTPUT)
    print(f"CoinGecko Bitcoin: {len(quotes)} Tageswerte; letzter Kurs {quotes[-1]['date'] if quotes else '—'}.", flush=True)
    return len(quotes)


if __name__ == "__main__":
    run()
