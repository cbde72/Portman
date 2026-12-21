"""Täglicher Marktkapitalisierungsabruf mit persistenten ISIN-Snapshots."""
from __future__ import annotations

import csv
from datetime import datetime, timedelta
from decimal import Decimal
import html
import io
import json
import os
from pathlib import Path
import re
import time
import zipfile
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from collect_industry_classifications import normalize_name, ticker_key
from holdings_scheduler import xlsx_to_rows
from market_cap_store import FILE_NAME, completed, connect, latest, migrate_legacy, save

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
SOURCE = "https://companiesmarketcap.com/?download=csv"
JUSTETF_PREFIX = "https://www.justetf.com/en/stock-profiles/"


def fetch(url):
    request = Request(url, headers={"User-Agent": "Portman-Dataserver/1.0 (market capitalization downloader)"})
    with urlopen(request, timeout=45) as response:
        return response.read()


def source_companies(content):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    if not {"Name", "Symbol", "marketcap"} <= set(reader.fieldnames or ()):
        raise ValueError("Keine gültige Marktkapitalisierungsliste erhalten.")
    companies = []
    for row in reader:
        if not row.get("marketcap") or not row.get("Name") or not row.get("Symbol"):
            continue
        value = Decimal(row["marketcap"])
        if value.is_finite() and value > 0:
            companies.append({"name": row["Name"], "symbol": row["Symbol"], "usd": value})
    if not companies:
        raise ValueError("Marktkapitalisierungsliste ist leer.")
    return companies


def company_matcher(companies):
    by_symbol, by_name, by_first = {}, {}, {}
    for company in companies:
        name = normalize_name(company["name"])
        if not name:
            continue
        by_name.setdefault(name, []).append(company)
        by_first.setdefault(name[0], []).append(company)
        for ticker in {ticker_key(company["symbol"]), ticker_key(company["symbol"].split(".")[0])}:
            if ticker:
                by_symbol.setdefault(ticker, []).append(company)

    def unique(candidates):
        if candidates and len({(item["name"], item["usd"]) for item in candidates}) == 1:
            return candidates[0]
        return None

    def match(record):
        name = normalize_name(record.get("name"))
        if not name:
            return None
        symbol = ticker_key(record.get("ticker"))
        result = unique([company for company in by_symbol.get(symbol, ()) if
                         normalize_name(company["name"])[0] == name[0]])
        if result:
            return result
        result = unique(by_name.get(name, ()))
        if result:
            return result
        # Eine gekürzte Firmenbezeichnung darf nur auf eine einzige passende
        # Unternehmenszeile in der globalen Liste führen.
        candidates = [company for company in by_first.get(name[0], ()) if len(name[0]) >= 4
                      and (normalize_name(company["name"])[:len(name)] == name
                           or name[:len(normalize_name(company["name"]))] == normalize_name(company["name"]))]
        return unique(candidates)

    return match


def _first(row, *keys):
    return next((row[key] for key in keys if row.get(key) not in (None, "")), None)


def universe(data_dir):
    """Alle aktuellen Fondsbestände und direkte Wertpapiere, auch ohne Depotgewicht."""
    index = json.loads((data_dir / "etf_holdings.json").read_text(encoding="utf-8"))
    funds = index.get("data", {})
    result = {}
    for fund_isin, item in funds.items():
        snapshots = item.get("snapshots", ())
        if not snapshots:
            continue
        snapshot = max(snapshots, key=lambda row: row["as_of"])
        filename = snapshot["filename"]
        if Path(filename).name != filename:
            continue
        path = data_dir / "etf_holdings" / fund_isin / filename
        try:
            if snapshot.get("format") == "csv":
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    records = list(csv.DictReader(stream))
            elif snapshot.get("format") == "xlsx":
                columns, rows = xlsx_to_rows(path.read_bytes())
                records = [dict(zip(columns, row)) for row in rows if row != columns]
            else:
                continue
        except (OSError, ValueError, UnicodeError, zipfile.BadZipFile):
            continue
        for row in records:
            isin = str(_first(row, "isin", "ISIN", "securityIsin") or "").upper()
            name = _first(row, "issueName", "Name", "name", "Security", "securityName")
            ticker = _first(row, "ticker", "Ticker", "symbol", "Symbol")
            kind = str(_first(row, "assetClass", "Type", "type") or "").casefold()
            if (not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin) or not name or isin in funds
                    or kind.startswith(("cash", "barmittel", "rohstoff", "derivative", "bond", "anleihe"))):
                continue
            if isin not in result or (ticker and not result[isin].get("ticker")):
                result[isin] = {"name": name, "ticker": ticker}
    depot = data_dir / "depotstand.json"
    if depot.exists():
        for row in json.loads(depot.read_text(encoding="utf-8")).get("rows", ()):
            isin = str(row.get("isin") or "").upper()
            if (re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin) and isin not in funds
                    and isin not in {"DE000A0S9GB0", "XC000A2YY6Q6"}):
                result.setdefault(isin, {"name": row.get("name") or isin, "ticker": row.get("ticker")})
    return result


def exchange_rate(day):
    # Der Kursserver hält die EZB-Kurse bereits im Speicher. Nur die letzten
    # USD-Zeilen abrufen, um zusätzliche RAM-Spitzen auf der VM zu vermeiden.
    base = os.environ.get("PORTMAN_MARKETCAP_API_URL", "http://127.0.0.1:8765/api/v1").rstrip("/")
    payload = json.loads(fetch(f"{base}/fx?currency=USD&from={day-timedelta(days=14)}&to={day}"), parse_float=Decimal)
    if payload.get("base") != "EUR" or payload.get("provider") != "ecb":
        raise ValueError("Kein EZB-USD/EUR-Kurs verfügbar.")
    row = max((item for item in payload["data"] if item["date"] <= day.isoformat()), key=lambda item: item["date"])
    rate = Decimal(str(row["rate"]))
    if rate <= 0:
        raise ValueError("Ungültiger EZB-Wechselkurs.")
    return rate, row["date"]


def justetf_market_cap(isin):
    url = JUSTETF_PREFIX + isin
    page = fetch(url).decode("utf-8")
    title = re.search(r'<meta property="og:title" content="([^"]+)"', page)
    if title is None or isin not in html.unescape(title[1]):
        return None
    match = re.search(r'Market cap \(in EUR\).*?<div class="val bold">([^<]+)</div>', page, flags=re.DOTALL)
    if not match:
        return None
    value = html.unescape(match[1]).replace(",", "").replace(" ", "").replace("\xa0", "")
    number = re.fullmatch(r"([0-9.]+)([mbt])", value, re.IGNORECASE)
    if not number:
        return None
    return Decimal(number[1]) * {"m": Decimal(10)**6, "b": Decimal(10)**9, "t": Decimal(10)**12}[number[2].lower()]


def run(data_dir=DATA_DIR, *, force=False):
    day = datetime.now(ZoneInfo("Europe/Berlin")).date()
    stamp = day.isoformat()
    path = data_dir / FILE_NAME
    migrated = migrate_legacy(data_dir)
    if migrated:
        print(f"{migrated} vorhandene Snapshots übernommen.", flush=True)
    if not force and completed(path, stamp):
        print(f"Marktkapitalisierungen für {stamp} bereits aktualisiert.", flush=True)
        return 0
    known = {row["isin"]: row for row in latest(path, stamp)}
    companies = source_companies(fetch(SOURCE))
    match = company_matcher(companies)
    symbols = {(row["symbol"], row["name"]): row for row in companies}
    rate, fx_date = exchange_rate(day)
    securities = universe(data_dir)
    records = []
    missing = 0

    def bulk_snapshot(isin, name, candidate):
        return (isin, {"name": name, "as_of": stamp, "market_cap_eur": str((candidate["usd"] / rate).quantize(Decimal(1))),
                       "market_cap_usd": str(candidate["usd"]), "source": SOURCE, "source_symbol": candidate["symbol"],
                       "source_name": candidate["name"], "fx_rate": str(rate), "fx_date": fx_date})

    for isin in sorted(set(known) | set(securities)):
        previous = known.get(isin)
        current = securities.get(isin) or {"name": previous["name"] if previous else isin}
        candidate = None
        # Etablierte Quellenkennung weiterverwenden, auch wenn ein Wertpapier
        # zwischenzeitlich aus allen Fonds verschwunden ist.
        if previous and previous["source"] == SOURCE:
            candidate = symbols.get((previous["source_symbol"], previous["source_name"]))
        if candidate is None:
            candidate = match(current)
        if candidate:
            records.append(bulk_snapshot(isin, current["name"], candidate))
            continue
        if previous and previous["source"] == JUSTETF_PREFIX + isin:
            try:
                value = justetf_market_cap(isin)
                if value is not None and value > 0:
                    records.append((isin, {"name": current["name"], "as_of": stamp,
                                           "market_cap_eur": str(value.quantize(Decimal(1))), "source": previous["source"]}))
                    time.sleep(1)
                    continue
            except (OSError, ValueError):
                pass
            time.sleep(1)
        missing += 1
    if not records:
        raise ValueError("Keine Marktkapitalisierungen ermittelt; bisherige Daten bleiben erhalten.")
    connection = connect(path)
    try:
        count = save(connection, records, completed_day=stamp)
    finally:
        connection.close()
    print(f"Marktkapitalisierungen Zyklus beendet: {stamp}, {count} gespeichert, {missing} ohne neuen Wert.", flush=True)
    return count


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="Heutigen Snapshot erneut abrufen")
    parser.add_argument("--migrate-only", action="store_true")
    args = parser.parse_args()
    if args.migrate_only:
        print(f"{migrate_legacy(DATA_DIR)} vorhandene Snapshots übernommen.")
    else:
        run(force=args.force)
