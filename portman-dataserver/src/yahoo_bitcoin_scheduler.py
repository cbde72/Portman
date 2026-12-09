"""Lädt historische und aktuelle Tageskurse für Bitcoin/USD von Yahoo Finance."""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
OUTPUT = DATA_DIR / "bitcoin_yahoo_prices.json"
SYMBOL = "BTC-USD"
START_DATE = date(2014, 1, 1)
USER_AGENT = "Mozilla/5.0 (compatible; PortmanNL-local-data-server/0.1)"


def _request_json(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=40) as response:
        return json.load(response)


def _fetch(start: date) -> dict[str, Any]:
    query = urllib.parse.urlencode({
        "interval": "1d",
        "period1": int(datetime.combine(start, datetime.min.time(), UTC).timestamp()),
        "period2": int((datetime.now(UTC) + timedelta(days=1)).timestamp()),
    })
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{SYMBOL}?{query}"
    chart = _request_json(url).get("chart", {})
    if chart.get("error"):
        raise RuntimeError(str(chart["error"]))
    result = (chart.get("result") or [None])[0]
    if not result:
        raise RuntimeError("Yahoo lieferte keine Bitcoin-Kursreihe.")
    timestamps = result.get("timestamp") or []
    values = (result.get("indicators", {}).get("quote") or [{}])[0]
    meta = result.get("meta") or {}
    rows = []
    for index, timestamp in enumerate(timestamps):
        close = (values.get("close") or [None] * len(timestamps))[index]
        if close is None:
            continue
        rows.append({
            "date": datetime.fromtimestamp(timestamp, UTC).date().isoformat(),
            "open": (values.get("open") or [None] * len(timestamps))[index],
            "high": (values.get("high") or [None] * len(timestamps))[index],
            "low": (values.get("low") or [None] * len(timestamps))[index],
            "close": close,
            "adjusted_close": close,
            "volume": (values.get("volume") or [None] * len(timestamps))[index],
        })
    live_price = meta.get("regularMarketPrice")
    live_time = meta.get("regularMarketTime")
    return {
        "currency": meta.get("currency") or "USD",
        "quotes": rows,
        "live_quote": {"price": live_price, "timestamp": live_time} if live_price is not None else None,
    }


def run() -> int:
    previous: dict[str, Any] = {}
    if OUTPUT.is_file():
        payload = json.loads(OUTPUT.read_text(encoding="utf-8"))
        previous = next((item for item in payload.get("securities", []) if item.get("isin") == SYMBOL), {})
    existing = {str(row.get("date")): row for row in previous.get("quotes", []) if row.get("date")}
    latest = max((date.fromisoformat(day) for day in existing), default=START_DATE - timedelta(days=1))
    response = _fetch(max(START_DATE, latest - timedelta(days=7)))
    for row in response["quotes"]:
        existing.setdefault(row["date"], row)
    quotes = [existing[day] for day in sorted(existing)]
    item = {
        "isin": SYMBOL,
        "asset_type": "crypto",
        "name": "Bitcoin (USD)",
        "symbol": SYMBOL,
        "currency": response["currency"],
        "provider": "Yahoo Finance",
        "status": "ok" if quotes else "no_quotes",
        "fetched_at_utc": datetime.now(UTC).isoformat(),
        "live_quote": response.get("live_quote"),
        "quotes": quotes,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"provider": "Yahoo Finance", "securities": [item]}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(OUTPUT)
    print(f"Yahoo Bitcoin: {len(quotes)} Tageskurse; letzter Kurs {quotes[-1]['date'] if quotes else '—'}.", flush=True)
    return len(quotes)


if __name__ == "__main__":
    run()
