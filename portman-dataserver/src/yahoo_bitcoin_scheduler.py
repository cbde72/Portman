"""Lädt historische und aktuelle Tageskurse für Bitcoin in USD und EUR (BTC-EUR seit 21.12.2026: Bewertung in Euro
ohne Umweg über den Dollarkurs) von Yahoo Finance."""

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
SYMBOLS = ("BTC-USD", "BTC-EUR")
START_DATE = date(2014, 1, 1)
USER_AGENT = "Mozilla/5.0 (compatible; PortmanNL-local-data-server/0.1)"


def _request_json(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=40) as response:
        return json.load(response)


def _fetch(symbol: str, start: date) -> dict[str, Any]:
    query = urllib.parse.urlencode({
        "interval": "1d",
        "period1": int(datetime.combine(start, datetime.min.time(), UTC).timestamp()),
        "period2": int((datetime.now(UTC) + timedelta(days=1)).timestamp()),
    })
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{query}"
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
        "currency": meta.get("currency") or symbol.rsplit("-", 1)[-1],
        "quotes": rows,
        "live_quote": {"price": live_price, "timestamp": live_time} if live_price is not None else None,
    }


def _merge(previous: dict[str, Any], response: dict[str, Any]) -> list[dict[str, Any]]:
    """Gespeicherte Tageskurse mit dem neuen Abruf zusammenführen; neu geladene Tage ersetzen alte Zeilen (der Kurs des
    laufenden und der letzten Tage ändert sich noch, Krypto wird rund um die Uhr gehandelt)."""
    existing = {str(row.get("date")): row for row in previous.get("quotes", []) if row.get("date")}
    for row in response["quotes"]:
        existing[row["date"]] = row
    return [existing[day] for day in sorted(existing)]


def run() -> int:
    stored: dict[str, dict[str, Any]] = {}
    if OUTPUT.is_file():
        payload = json.loads(OUTPUT.read_text(encoding="utf-8"))
        stored = {item.get("isin"): item for item in payload.get("securities", []) if item.get("isin")}
    items = []
    for symbol in SYMBOLS:
        previous = stored.get(symbol, {})
        days = [date.fromisoformat(str(row["date"])) for row in previous.get("quotes", []) if row.get("date")]
        latest = max(days, default=START_DATE - timedelta(days=1))
        try:
            response = _fetch(symbol, max(START_DATE, latest - timedelta(days=7)))
        except (OSError, ValueError, RuntimeError) as error:
            if previous:
                items.append(previous)  # Abruf gescheitert: bisherigen Stand behalten
            print(f"Yahoo Bitcoin {symbol}: Abruf fehlgeschlagen ({type(error).__name__}).", flush=True)
            continue
        quotes = _merge(previous, response)
        items.append({
            "isin": symbol,
            "asset_type": "crypto",
            "name": f"Bitcoin ({symbol.rsplit('-', 1)[-1]})",
            "symbol": symbol,
            "currency": response["currency"],
            "provider": "Yahoo Finance",
            "status": "ok" if quotes else "no_quotes",
            "fetched_at_utc": datetime.now(UTC).isoformat(),
            "live_quote": response.get("live_quote"),
            "quotes": quotes,
        })
        print(f"Yahoo Bitcoin {symbol}: {len(quotes)} Tageskurse; letzter Kurs {quotes[-1]['date'] if quotes else '—'}.",
              flush=True)
    if not items:
        return 0
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"provider": "Yahoo Finance", "securities": items}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(OUTPUT)
    return sum(len(item.get("quotes", ())) for item in items)


if __name__ == "__main__":
    run()
