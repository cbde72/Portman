"""Aktuellen Yahoo-Kurs je registriertem Symbol mit echtem Kurszeitpunkt abrufen."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
import time
from urllib.parse import quote

from yahoo_daily_scheduler import get_json


def refresh(instruments, path: Path):
    previous = json.loads(path.read_text(encoding="utf-8"))["data"] if path.is_file() else {}
    quotes = dict(previous)
    errors = []
    history_path = path.with_name("yahoo_hourly_quote_history.json")
    try:
        history = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        history = {"quotes": {}, "status": {}}
    history.setdefault("quotes", {})
    history.setdefault("status", {})
    updated = current = 0
    now = datetime.now(timezone.utc)
    for isin, instrument in sorted(instruments.items()):
        symbol = instrument.get("symbol")
        if not symbol:
            errors.append({"isin": isin, "error": "Kein Yahoo-Symbol"})
            history["status"][isin] = {"status": "error", "checked_at": datetime.now(timezone.utc).isoformat(), "error": "Kein Yahoo-Symbol"}
            continue
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}?interval=5m&range=1d"
            meta = get_json(url)["chart"]["result"][0]["meta"]
            price, stamp = meta["regularMarketPrice"], meta["regularMarketTime"]
            currency = meta["currency"]
            if (not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0
                    or not isinstance(stamp, int) or stamp <= 0 or stamp > now.timestamp() + 60
                    or currency != instrument.get("currency")):
                raise ValueError("Keine eindeutige Notierung in der hinterlegten Kurswährung")
            if stamp >= quotes.get(isin, {}).get("timestamp", 0):
                quotes[isin] = {"price": price, "timestamp": stamp, "currency": currency,
                               "symbol": symbol, "source": "Yahoo Finance", "date": datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()}
                rows = history["quotes"].setdefault(isin, [])
                if not any(row.get("timestamp") == stamp for row in rows):
                    rows.append({"price": price, "timestamp": stamp, "currency": currency,
                                 "symbol": symbol, "date": datetime.fromtimestamp(stamp, timezone.utc).date().isoformat(),
                                 "datetime": datetime.fromtimestamp(stamp, timezone.utc).isoformat(), "source": "Yahoo Finance"})
                    rows.sort(key=lambda row: row["timestamp"])
            history["status"][isin] = {"status": "ok", "checked_at": datetime.now(timezone.utc).isoformat(), "error": None}
            updated += 1
            if datetime.fromtimestamp(stamp, timezone.utc).date() == now.date():
                current += 1
        except (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError) as error:
            errors.append({"isin": isin, "symbol": symbol, "error": str(error)[:160]})
            history["status"][isin] = {"status": "error", "checked_at": datetime.now(timezone.utc).isoformat(), "error": str(error)[:160]}
        time.sleep(0.35)
    result = {"fetched_at": datetime.now(timezone.utc).isoformat(), "total": len(instruments),
              "updated": updated, "current": current, "errors": errors, "data": quotes}
    if updated:
        temporary = path.with_suffix(".part")
        temporary.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    history["updated_at"] = result["fetched_at"]
    history["last_run"] = {key: result[key] for key in ("total", "updated", "current", "errors")}
    temporary = history_path.with_suffix(".part")
    temporary.write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
    temporary.replace(history_path)
    return result
