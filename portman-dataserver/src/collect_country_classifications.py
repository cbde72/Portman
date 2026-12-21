"""Ergänzt öffentliche Unternehmensländer für fehlende Country-of-Risk-Angaben."""
import argparse
import io
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from collect_industry_classifications import (
    SP_SOURCES, STOXX_SOURCE, fetch, table, normalize_name, ticker_key, matched_sp,
)


_US_STATES = set(("Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|Hawaii|Idaho|Illinois|"
                  "Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|"
                  "Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|"
                  "Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|"
                  "West Virginia|Wisconsin|Wyoming|D.C.|District of Columbia").split("|"))


def collect(records, country_data, count, base):
    countries = json.loads(country_data.read_text(encoding="utf-8"))["countries"]
    aliases = {alias.casefold(): code for code, country in countries.items() for alias in country["aliases"]}
    date = datetime.now(timezone.utc).date().isoformat()
    def entry(code, source, basis, name):
        return {"country_code": code, "country_name": countries[code]["name"],
                "source": source, "basis": basis, "as_of": date, "name": name}

    stoxx = table(STOXX_SOURCE, {"Company", "ISIN", "Country"})
    result = {}
    needed = {row["isin"] for row in records}
    for record in stoxx.to_dict("records"):
        isin, name = str(record["ISIN"]), str(record["Company"])
        country = aliases.get(str(record["Country"]).strip().casefold())
        if isin in needed and country:
            result[isin] = entry(country, STOXX_SOURCE, "Unternehmensland laut STOXX-Unternehmensliste", name)

    by_ticker, by_name = {}, {}
    for source in SP_SOURCES:
        for record in table(source, {"Symbol", "Security", "Headquarters Location"}).to_dict("records"):
            location = re.sub(r"\[\d+\]$", "", str(record["Headquarters Location"]).rsplit(",", 1)[-1].strip())
            code = "US" if location in _US_STATES else aliases.get(location.casefold())
            if not code:
                continue
            # matched_sp verwendet einen gemeinsamen Klassifikationswert, um
            # mehrere Aktienklassen mit identischer Benennung zusammenzuführen.
            candidate = {**entry(code, source, "Unternehmenssitz laut S&P-Indexliste", str(record["Security"])),
                         "industry_group_code": code, "normalized_name": normalize_name(record["Security"])}
            by_ticker[ticker_key(record["Symbol"])] = candidate
            by_name.setdefault(candidate["normalized_name"], []).append(candidate)
    fundamentals = json.loads(fetch(base.rstrip("/") + "/fundamentals"))
    industry = {item["isin"]: item.get("industry_classification") or {}
                for item in fundamentals.get("data", ()) if item.get("isin")}
    for record in records:
        isin = record["isin"]
        if isin not in result:
            match = matched_sp(record, by_ticker, by_name)
            if not match:
                # Bereits eindeutig über eine S&P-Quelle klassifizierte ISIN
                # (z. B. ausländische US-Indexgesellschaft) anhand derselben
                # Unternehmensbezeichnung und Quelle ergänzen.
                previous = industry.get(isin, {})
                candidates = [candidate for candidate in by_name.get(normalize_name(record["name"]), ())
                              if previous.get("source") == candidate["source"]]
                if candidates and len({candidate["country_code"] for candidate in candidates}) == 1:
                    match = candidates[0]
            if match:
                result[isin] = {key: value for key, value in match.items()
                                if key not in {"industry_group_code", "normalized_name"}}

    # Öffentlich einsehbare justETF-Unternehmensprofile nennen ausdrücklich
    # das Land des Unternehmenshauptsitzes. Auch bei ADRs zählt das Unternehmen.
    from lxml import html
    candidates = [row for row in records if row["isin"] not in result
                  and row["isin"] not in {"DE000A0S9GB0", "XC000A2YY6Q6"}
                  and re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", row["isin"])]
    for record in candidates[:count]:
        isin = record["isin"]
        url = f"https://www.justetf.com/en/stock-profiles/{isin}"
        try:
            page = html.fromstring(fetch(url))
            titles = page.xpath('//meta[@property="og:title"]/@content')
            if titles and isin in titles[0]:
                names = page.xpath('//span[contains(@title,"Country where the head office")]/ancestor::div[contains(@class,"d-flex-column")][1]//div[contains(@class,"val bold")]/text()')
                if len(names) == 1:
                    code = aliases.get(names[0].strip().casefold())
                    if code:
                        result[isin] = entry(code, url, "Unternehmenshauptsitz laut justETF-Unternehmensprofil", record["name"])
                        print(isin, countries[code]["name"], flush=True)
        except (OSError, ValueError):
            pass
        time.sleep(1)
    return {"as_of": date, "data": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--positions", type=Path, required=True)
    parser.add_argument("--country-data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--count", type=int, default=25)
    parser.add_argument("--api-url", default="http://192.168.22.81:8765/api/v1")
    args = parser.parse_args()
    records = json.loads(args.positions.read_text(encoding="utf-8"))
    data = collect(records, args.country_data, args.count, args.api_url)
    args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(data['data'])} Länderzuordnungen ergänzt.")
