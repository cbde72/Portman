"""Welche Wertpapiere die großzügigen Gratisquellen schon täglich liefern.

Alpha Vantage, EODHD und Leeway erlauben nur wenige Abrufe am Tag. Sie sollen den Papieren zugutekommen, für die es sonst
nur Yahoo gibt (vor allem europäische Notierungen).
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

BROAD = ("tiingo", "twelve_data", "sifting", "fmp")
FRESH_DAYS = 7
MIN_SOURCES = 2


def widely_covered(data_dir: Path, today: date) -> frozenset[str]:
    """ISINs mit frischen Kursen aus mindestens zwei der großzügigen Quellen."""
    oldest = (today - timedelta(days=FRESH_DAYS)).isoformat()
    count: dict[str, int] = {}
    for name in BROAD:
        try:
            rows = json.loads((data_dir / f"{name}_prices.json").read_text(encoding="utf-8")).get("securities", [])
        except (OSError, json.JSONDecodeError, AttributeError):
            continue
        for row in rows:
            if row.get("isin") and max((str(quote.get("date") or "") for quote in row.get("quotes") or ()), default="") >= oldest:
                count[row["isin"]] = count.get(row["isin"], 0) + 1
    return frozenset(isin for isin, sources in count.items() if sources >= MIN_SOURCES)
