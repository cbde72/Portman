"""Aktuellen Yahoo-Kurs je registriertem Symbol mit echtem Kurszeitpunkt abrufen."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
import time
from urllib.parse import quote

from yahoo_daily_scheduler import get_json


def refresh(instruments, path: Path):
    previous = json.loads(path.read_text(encoding="utf-8"))["data"] if path.is_file() else {}
    quotes = dict(previous)
    errors = []
    updated = current = 0
    now = datetime.now(timezone.utc)
    for isin, instrument in sorted(instruments.items()):
        symbol = instrument.get("symbol")
        if not symbol:
            errors.append({"isin": isin, "error": "Kein Yahoo-Symbol"})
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
            updated += 1
            if datetime.fromtimestamp(stamp, timezone.utc).date() == now.date():
                current += 1
        except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
            errors.append({"isin": isin, "symbol": symbol, "error": str(error)[:160]})
        time.sleep(0.35)
    result = {"fetched_at": datetime.now(timezone.utc).isoformat(), "total": len(instruments),
              "updated": updated, "current": current, "errors": errors, "data": quotes}
    if updated:
        temporary = path.with_suffix(".part")
        temporary.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    return result
