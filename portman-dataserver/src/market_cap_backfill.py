from __future__ import annotations

import argparse
from datetime import date
from decimal import Decimal
import html
import json
import re
from collections import defaultdict

from market_cap_scheduler import DATA_DIR, SOURCE, exchange_rate, fetch
from market_cap_store import FILE_NAME, connect, latest, save

ARCHIVE = "https://raw.githubusercontent.com/datadrivendecisions/marketcap/2ebbd6d5297ecac75420ccd8fe0b92e5482eebd7/data/sources/companiesmarketcap_yearend_history_2026-09-04.json"


def name_key(name):
    return " ".join(html.unescape(name).casefold().split())


def archive_index(companies):
    index = defaultdict(list)
    for slug, company in companies.items():
        name, ticker = company["name"], company.get("ticker")
        if not ticker:
            match = re.fullmatch(r"(.+?)\s+\(([^()\s]+)\)\s+- Market capitalization", name, re.DOTALL)
            if match:
                name, ticker = match.groups()
        if ticker:
            index[(ticker, name_key(name))].append((slug, company))
    return index


def run(data_dir=DATA_DIR, *, first_year=2014, dry_run=False):
    """Jahresendwerte der eindeutig identifizierten Unternehmen bis 2025 ergänzen."""
    index = archive_index(json.loads(fetch(ARCHIVE))["companies"])
    path = data_dir / FILE_NAME
    known = latest(path, date.today().isoformat())
    connection = connect(path)
    try:
        existing = {(row["isin"], row["as_of"]) for row in connection.execute(
            "SELECT isin, as_of FROM snapshots WHERE as_of < '2026-01-01'"
        )}
        rates = {year: exchange_rate(date(year, 12, 31)) for year in range(first_year, 2026)}
        records = []
        for security in known:
            if security["source"] != SOURCE:
                continue
            candidates = index.get((security["source_symbol"], name_key(security["source_name"])), ())
            if len(candidates) != 1:
                continue
            slug, company = candidates[0]
            for year_text, value in company["yearend_marketcap_usd"].items():
                year = int(year_text)
                if year not in rates or not isinstance(value, int) or value <= 0:
                    continue
                stamp = date(year, 12, 31).isoformat()
                isin = security["isin"]
                if (isin, stamp) in existing:
                    continue
                rate, fx_date = rates[year]
                records.append((isin, {
                    "name": security["name"], "as_of": stamp,
                    "market_cap_eur": int((Decimal(value) / rate).quantize(Decimal(1))),
                    "market_cap_usd": value, "fx_rate": str(rate), "fx_date": fx_date,
                    "source": ARCHIVE, "source_symbol": security["source_symbol"],
                    "source_name": security["source_name"],
                }))
        print(f"{len(records)} historische Jahresendwerte für {len({isin for isin, _ in records})} ISINs.", flush=True)
        if not dry_run:
            save(connection, records)
        return len(records)
    finally:
        connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=run.__doc__)
    parser.add_argument("--first-year", type=int, default=2014)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    run(first_year=args.first_year, dry_run=args.dry_run)
