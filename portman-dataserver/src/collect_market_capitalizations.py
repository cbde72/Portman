"""Importiert datierte Marktkapitalisierungen in EUR aus öffentlichen Unternehmensdaten."""
import argparse
import csv
import io
import json
import re
import time
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from collect_industry_classifications import fetch, normalize_name, ticker_key

SOURCE = "https://companiesmarketcap.com/?download=csv"


def collect(base, country_data, enrich_count):
    from lxml import html
    base = base.rstrip("/")
    def get(path):
        return json.loads(fetch(base + path), parse_float=Decimal)
    date = datetime.now(timezone.utc).date()
    fx = get(f"/fx?currency=USD&from={date-timedelta(days=14)}&to={date}")
    rate_row = max((row for row in fx["data"] if row["date"] <= date.isoformat()), key=lambda row: row["date"])
    rate = Decimal(str(rate_row["rate"]))
    countries = json.loads(country_data.read_text(encoding="utf-8"))["countries"]
    aliases = {alias.casefold(): code for code, country in countries.items() for alias in country["aliases"]}
    source_rows = list(csv.DictReader(io.StringIO(fetch(SOURCE).decode("utf-8-sig"))))
    by_ticker, by_name, by_first = {}, {}, {}
    for rec in source_rows:
        if not rec.get("marketcap") or not rec.get("Name"):
            continue
        name = normalize_name(rec["Name"])
        if not name:
            continue
        item = {"name": name, "country": aliases.get(rec.get("country", "").casefold()),
                "usd": Decimal(rec["marketcap"]), "symbol": rec.get("Symbol", ""),
                "source_name": rec["Name"]}
        if item["usd"] <= 0:
            continue
        by_name.setdefault(name, []).append(item)
        by_first.setdefault(name[0], []).append(item)
        for ticker in {ticker_key(item["symbol"]), ticker_key(item["symbol"].split(".")[0])}:
            if ticker:
                by_ticker.setdefault(ticker, []).append(item)

    def choose(candidates, country):
        if country:
            matching = [candidate for candidate in candidates if candidate["country"] == country]
            if matching:
                candidates = matching
        values = {candidate["usd"] for candidate in candidates}
        return candidates[0] if candidates and len(values) == 1 else None

    def match(row, country):
        name = normalize_name(row.get("name"))
        if not name:
            return None
        symbol = ticker_key(row.get("ticker"))
        match = choose([item for item in by_ticker.get(symbol, ()) if item["name"][0] == name[0]], country)
        if match:
            return match
        match = choose(by_name.get(name, ()), country)
        if match:
            return match
        candidates = [item for item in by_first.get(name[0], ()) if
                      (item["name"][:len(name)] == name or name[:len(item["name"])] == item["name"])
                      and len(name[0]) >= 4]
        if country:
            candidates = [item for item in candidates if item["country"] == country]
        return choose(candidates, country)

    catalog = get("/holdings")
    depot = get("/depotstand")["rows"]
    total = sum(row["market_value"] for row in depot)
    allocations = {row["isin"]: row["market_value"] / total * 100 for row in depot if row.get("isin")}
    params = [("portfolio", "1"), ("limit", "500")]
    params += [("allocation", f"{fund['isin']}:{allocations.get(fund['isin'], 0)}")
               for fund in catalog["data"] if fund.get("latest")]
    rows, offset = [], 0
    while True:
        page = get("/holdings/combined?" + urlencode(params + [("offset", str(offset))]))
        rows.extend(page["rows"])
        offset += len(page["rows"])
        if offset >= page["total"] or not page["rows"]:
            break
    fundamentals = get("/fundamentals")
    country_by_isin = {item["isin"]: (item.get("country_classification") or {}).get("country_code")
                       for item in fundamentals["data"]}
    result = {}
    eligible = [row for row in rows if row.get("isin") and row["total_weight_pct"] > 0
                and row["isin"] not in {"DE000A0S9GB0","XC000A2YY6Q6"}
                and not str(row.get("asset_class") or "").lower().startswith(("rohstoff", "cash", "barmittel", "derivative"))]
    for row in eligible:
        country = country_by_isin.get(row["isin"]) or aliases.get(str(row.get("country") or "").casefold())
        candidate = match(row, country)
        if candidate:
            result[row["isin"]] = {"name": row["name"], "as_of": date.isoformat(), "market_cap_eur": str((candidate["usd"]/rate).quantize(Decimal(1))),
                                   "market_cap_usd": str(candidate["usd"]), "fx_rate": str(rate), "fx_date": rate_row["date"],
                                   "source": SOURCE, "source_symbol": candidate["symbol"], "source_name": candidate["source_name"]}

    # Eindeutige ISIN-Unternehmensprofile schließen die größten Datenlücken.
    missing = [row for row in eligible if row["isin"] not in result]
    for row in missing[:enrich_count]:
        isin = row["isin"]
        url = f"https://www.justetf.com/en/stock-profiles/{isin}"
        try:
            page = html.fromstring(fetch(url))
            titles = page.xpath('//meta[@property="og:title"]/@content')
            if titles and isin in titles[0]:
                nodes = page.xpath('//div[contains(@class,"vallabel") and contains(normalize-space(.),"Market cap (in EUR)")]/ancestor::div[contains(@class,"d-flex-column")][1]//div[contains(@class,"val bold")]/text()')
                if len(nodes) == 1:
                    text = nodes[0].strip().replace(",", "").replace(" ", "")
                    m = re.fullmatch(r"([0-9.]+)([mbt]?)", text, re.IGNORECASE)
                    if m and m[2]:
                        mult = {"m": Decimal(10)**6, "b": Decimal(10)**9, "t": Decimal(10)**12}[m[2].lower()]
                        value = Decimal(m[1]) * mult
                        if value > 0:
                            result[isin] = {"name": row["name"], "as_of": date.isoformat(),
                                            "market_cap_eur": str(value.quantize(Decimal(1))), "source": url}
                            print(isin, value, flush=True)
        except (OSError, ValueError):
            pass
        time.sleep(1)
    covered = sum(row["total_weight_pct"] for row in rows if row.get("isin") in result)
    print(f"{len(result)} ISINs; {covered:.2f} % des Depotwerts zugeordnet", flush=True)
    return {"as_of": date.isoformat(), "data": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default="http://192.168.22.81:8765/api/v1")
    parser.add_argument("--country-data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--enrich-count", type=int, default=20)
    args = parser.parse_args()
    args.output.write_text(json.dumps(collect(args.api_url, args.country_data, args.enrich_count), ensure_ascii=False, indent=2), encoding="utf-8")
