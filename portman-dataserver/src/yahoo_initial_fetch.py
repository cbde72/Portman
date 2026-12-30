"""Einmaliger Yahoo-Finance-Abruf für die ISIN-Liste unter export/."""

from __future__ import annotations

import csv
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from depot_securities import without_price
from portfolio_config import config_section


ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "export" / "depot-wertpapiere-2026-12-03.csv"
OUTPUT = Path(__file__).resolve().parent / "data" / "yahoo_initial_prices.json"
USER_AGENT = "Mozilla/5.0 (compatible; PortmanNL-local-data-server/0.1)"
SYMBOL_OVERRIDES = config_section("yahoo_symbol_overrides", {})


def _get_json(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.load(response)


def _search_symbol(isin: str, ticker: str, name: str) -> tuple[str | None, str | None]:
    query = urllib.parse.urlencode(
        {"q": isin, "quotesCount": 10, "newsCount": 0}
    )
    result = _get_json(f"https://query1.finance.yahoo.com/v1/finance/search?{query}")
    quotes = result.get("quotes", [])
    if not quotes:
        query = urllib.parse.urlencode(
            {"q": name, "quotesCount": 10, "newsCount": 0}
        )
        result = _get_json(f"https://query1.finance.yahoo.com/v1/finance/search?{query}")
        quotes = result.get("quotes", [])

    ticker = ticker.strip().upper()
    candidates = [
        item
        for item in quotes
        if item.get("quoteType") in {"EQUITY", "ETF", "MUTUALFUND"}
        and item.get("symbol")
    ]
    if not candidates:
        return None, None

    exact_ticker = next(
        (item for item in candidates if item["symbol"].upper() == ticker), None
    )
    chosen = exact_ticker or candidates[0]
    return chosen["symbol"], chosen.get("exchange")


def _fetch_history(symbol: str) -> dict[str, Any]:
    period2 = int(datetime.now(UTC).timestamp()) + 86_400
    query = urllib.parse.urlencode(
        {
            "interval": "1d",
            "period1": 0,
            "period2": period2,
            "events": "div,splits",
        }
    )
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol, safe='')}?{query}"
    result = _get_json(url).get("chart", {})
    if result.get("error"):
        raise RuntimeError(str(result["error"]))
    chart = (result.get("result") or [None])[0]
    if not chart:
        return {"currency": None, "quotes": [], "events": {}}

    timestamps = chart.get("timestamp") or []
    indicators = chart.get("indicators") or {}
    quote = (indicators.get("quote") or [{}])[0]
    adj_close = ((indicators.get("adjclose") or [{}])[0]).get("adjclose") or []
    meta = chart.get("meta") or {}
    rows = []
    today = datetime.now(UTC).date().isoformat()
    for index, timestamp in enumerate(timestamps):
        close = (quote.get("close") or [None] * len(timestamps))[index]
        # Der laufende Handelstag ist vorläufig und würde später nicht mehr ersetzt.
        if close is None or datetime.fromtimestamp(timestamp, UTC).date().isoformat() >= today:
            continue
        rows.append(
            {
                "date": datetime.fromtimestamp(timestamp, UTC).date().isoformat(),
                "open": (quote.get("open") or [None] * len(timestamps))[index],
                "high": (quote.get("high") or [None] * len(timestamps))[index],
                "low": (quote.get("low") or [None] * len(timestamps))[index],
                "close": close,
                "adjusted_close": adj_close[index] if index < len(adj_close) else None,
                "volume": (quote.get("volume") or [None] * len(timestamps))[index],
            }
        )
    events = chart.get("events") or {}
    return {"currency": meta.get("currency"), "quotes": rows, "events": events}


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    previous: dict[str, dict[str, Any]] = {}
    if OUTPUT.is_file():
        existing_document = json.loads(OUTPUT.read_text(encoding="utf-8"))
        previous = {item["isin"]: item for item in existing_document.get("securities", []) if item.get("isin")}
    with INPUT.open(encoding="utf-8-sig", newline="") as stream:
        securities = list(csv.DictReader(stream, delimiter=";"))

    fetched_at = datetime.now(UTC).isoformat()
    output: list[dict[str, Any]] = []
    for index, security in enumerate(securities, start=1):
        isin = (security.get("ISIN") or "").strip()
        name = (security.get("Name") or "").strip()
        cached = previous.get(isin)
        if cached and cached.get("quotes"):
            output.append(cached)
            print(f"[{index}/{len(securities)}] {isin} {cached.get('symbol') or '-'}: vorhandene {len(cached['quotes'])} Kurse beibehalten")
            continue
        entry: dict[str, Any] = {
            "isin": isin,
            "name": name,
            "provider": "Yahoo Finance",
            "fetched_at_utc": fetched_at,
            "symbol": None,
            "exchange": None,
            "currency": None,
            "price_type": "Yahoo chart daily close; adjusted_close separat",
            "quotes": [],
            "events": {},
            "status": "pending",
        }
        try:
            symbol = SYMBOL_OVERRIDES.get(isin)
            exchange = "GER" if symbol else None
            if not symbol and not without_price(isin):
                symbol, exchange = _search_symbol(
                    isin, security.get("Ticker") or "", name
                )
            if not symbol:
                entry["status"] = "symbol_not_found"
            else:
                entry["symbol"] = symbol
                entry["exchange"] = exchange
                history = _fetch_history(symbol)
                entry.update(history)
                entry["status"] = (
                    "ok" if history["quotes"] else "no_quotes_in_range"
                )
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            entry["status"] = "error"
            entry["error"] = f"{type(error).__name__}: {error}"
        output.append(entry)
        print(
            f"[{index}/{len(securities)}] {isin} "
            f"{entry['symbol'] or '-'}: {entry['status']} "
            f"({len(entry['quotes'])} Kurse)"
        )
        if index < len(securities):
            time.sleep(0.35)

    included = {item["isin"] for item in output}
    output.extend(item for isin, item in previous.items() if isin not in included)

    document = {
        "provider": "Yahoo Finance Chart API",
        "fetched_at_utc": fetched_at,
        "history_range": "all_available",
        "interval": "1d",
        "source_file": INPUT.name,
        "securities": output,
    }
    OUTPUT.write_text(
        json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    ok = sum(item["status"] == "ok" for item in output)
    print(f"Ergebnis: {ok}/{len(output)} Wertpapiere mit Kursen")
    print(f"Gespeichert: {OUTPUT}")


if __name__ == "__main__":
    main()
