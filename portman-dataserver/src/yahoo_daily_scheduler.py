"""Fügt täglich nur neue abgeschlossene Yahoo-Tageskurse hinzu."""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from depot_securities import without_price

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
BASE_FILE = DATA_DIR / "yahoo_initial_prices.json"
UPDATES_FILE = DATA_DIR / "yahoo_daily_updates.json"
BITCOIN_FILE = DATA_DIR / "bitcoin_yahoo_prices.json"
ADDED_FILE = DATA_DIR / "yahoo_added_prices.json"
USER_AGENT = "Mozilla/5.0 (compatible; PortmanNL-local-data-server/0.1)"


def get_json(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def fetch(symbol: str, start_date: str) -> list[dict[str, Any]]:
    period1 = int(datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=UTC).timestamp())
    period2 = int(datetime.now(UTC).timestamp())
    query = urllib.parse.urlencode({"interval": "1d", "period1": period1, "period2": period2, "events": "div,splits"})
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol, safe='')}?{query}"
    chart = (get_json(url).get("chart", {}).get("result") or [None])[0]
    if not chart:
        return []
    timestamps = chart.get("timestamp") or []
    quotes = (chart.get("indicators", {}).get("quote") or [{}])[0]
    adjusted = ((chart.get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose") or []
    today = datetime.now(UTC).date().isoformat()
    rows = []
    for i, stamp in enumerate(timestamps):
        day = datetime.fromtimestamp(stamp, UTC).date().isoformat()
        close = (quotes.get("close") or [None] * len(timestamps))[i]
        if close is None or day >= today:
            continue
        rows.append({"date": day, "open": (quotes.get("open") or [None] * len(timestamps))[i],
                     "high": (quotes.get("high") or [None] * len(timestamps))[i],
                     "low": (quotes.get("low") or [None] * len(timestamps))[i], "close": close,
                     "adjusted_close": adjusted[i] if i < len(adjusted) else None,
                     "volume": (quotes.get("volume") or [None] * len(timestamps))[i]})
    return rows


def atomic_write(document: dict[str, Any]) -> None:
    temp = UPDATES_FILE.with_suffix(".json.tmp")
    temp.write_text(json.dumps(document, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    temp.replace(UPDATES_FILE)


def main() -> None:
    # Für den Ergänzungslauf werden nur bekannte Tage benötigt, keine OHLCV-Werte.
    # Bereits während des Decodierens verwerfen, bevor die gesamte Historie im RAM liegt.
    def dates_only(record):
        return record["date"] if "date" in record and "close" in record else record

    with BASE_FILE.open(encoding="utf-8") as stream:
        base = json.load(stream, object_hook=dates_only)
    old = json.loads(UPDATES_FILE.read_text(encoding="utf-8")) if UPDATES_FILE.exists() else {"securities": []}
    old_by_isin = {item["isin"]: item for item in old.get("securities", [])}
    new_total = updated = unchanged = errors = 0
    today = datetime.now(UTC).date()
    securities = [item for item in base.get("securities", []) if item.get("symbol") and item.get("quotes")]
    securities = [item for item in securities if not without_price(item["isin"])]
    known_isins = {item["isin"] for item in securities}
    for path in (BITCOIN_FILE, ADDED_FILE):
        if path.is_file():
            extra = json.loads(path.read_text(encoding="utf-8"), object_hook=dates_only)
            securities.extend(item for item in extra.get("securities", []) if item.get("symbol") and item.get("quotes") and item["isin"] not in known_isins)
    print(f"Yahoo-Tagesabruf: {len(securities)} Wertpapiere; bestehende Historien bleiben unverändert.", flush=True)
    for index, base_item in enumerate(securities, 1):
        isin, symbol = base_item["isin"], base_item["symbol"]
        overlay = old_by_isin.get(isin, {"isin": isin, "symbol": symbol, "quotes": [], "events": {}})
        known = {row if isinstance(row, str) else row.get("date") for row in base_item.get("quotes", [])}
        base_days = {day for day in known if day and day < today.isoformat()}
        base_latest = max(base_days, default=None)
        known.update(row.get("date") for row in overlay.get("quotes", []))
        latest = max((d for d in known if d), default=(today - timedelta(days=14)).isoformat())
        # Überlappung fängt verspätet veröffentlichte/ korrigierte Tageswerte ab;
        # bereits gespeicherte Tage werden dabei nie überschrieben.
        # Der Abruf beginnt am Ende der Grundhistorie: Nach einer Ausschüttung oder einem Split ändern sich dort die
        # bereinigten Kurse; der Server rechnet die ältere Historie damit um (reference).
        start = (datetime.strptime(min(latest, base_latest or latest), "%Y-%m-%d").date() - timedelta(days=7)).isoformat()
        try:
            fetched = fetch(symbol, start)
            provisional = {row["date"] for row in overlay.get("quotes", []) if row.get("source") == "yahoo_previous_close"}
            additions = [row for row in fetched if row["date"] not in known or row["date"] in provisional]
            adjusted = {row["date"]: row["adjusted_close"] for row in fetched if row["adjusted_close"] is not None}
            for row in overlay.get("quotes", []):
                if row.get("adjusted_close") is not None and row.get("date") in adjusted:
                    row["adjusted_close"] = adjusted[row["date"]]
            reference = [{"date": day, "adjusted_close": value} for day, value in sorted(adjusted.items()) if day in base_days]
            if reference:
                overlay["reference"] = reference
                old_by_isin[isin] = overlay
            if additions:
                by_date = {row["date"]: row for row in overlay.get("quotes", [])}
                by_date.update((row["date"], row) for row in additions)
                overlay["quotes"] = sorted(by_date.values(), key=lambda row: row["date"])
                old_by_isin[isin] = overlay
                count = len(additions)
                new_total += count
                updated += 1
                print(f"[{isin}] {symbol}: +{count} Kurse ({additions[0]['date']} bis {additions[-1]['date']})", flush=True)
            else:
                unchanged += 1
                print(f"[{isin}] {symbol}: keine neuen Kurse (letzter Stand {latest})", flush=True)
        except Exception as error:  # einen Ausfall nicht die übrigen ISINs verhindern lassen
            errors += 1
            print(f"[{isin}] {symbol}: Fehler {type(error).__name__}: {error}", flush=True)
        if index < len(securities):
            time.sleep(0.35)
    atomic_write({"provider": "Yahoo Finance", "updated_at_utc": datetime.now(UTC).isoformat(),
                  "securities": sorted(old_by_isin.values(), key=lambda item: item["isin"])})
    print(f"YAHOO_DAILY_RESULT new_quotes={new_total} securities_updated={updated} unchanged={unchanged} errors={errors}", flush=True)
    if errors == len(securities):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
