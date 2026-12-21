"""Sammelt öffentlich verfügbare Branchengruppen für den Datenserver.

Ausführung als einmaliger Import mit pandas/lxml; keine Depotwerte werden
an externe Datenquellen gesendet oder in der Ergebnisdatei gespeichert.
"""
import argparse
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

GICS_SOURCE = "https://en.wikipedia.org/wiki/Global_Industry_Classification_Standard"
STOXX_SOURCE = "https://en.wikipedia.org/wiki/STOXX_Europe_600"
SP_SOURCES = tuple(f"https://en.wikipedia.org/wiki/List_of_S%26P_{size}_companies" for size in (500, 400, 600))

# Nur ausreichend deckungsgleiche ICB-Supersektoren werden auf GICS-Gruppen
# abgebildet. Breitere Kategorien wie Technology und Healthcare bleiben offen.
ICB_GROUPS = {
    "Banks": "4010", "Insurance": "4030", "Financial Services": "4020",
    "Chemicals": "1510", "Basic Resources": "1510", "Energy": "1010",
    "Food, Beverage and Tobacco": "3020", "Automobiles and Parts": "2510",
    "Telecommunications": "5010", "Media": "5020", "Utilities": "5510",
}


def fetch(url):
    request = Request(url, headers={"User-Agent": "Portman industry classification import/1.0"})
    with urlopen(request, timeout=40) as response:
        return response.read()


def table(url, required):
    import pandas as pd
    return next(t for t in pd.read_html(io.BytesIO(fetch(url))) if required <= set(t.columns))


def normalize_name(value):
    text = re.sub(r"\b(?:USD|EUR|GBP|CAD|CHF|JPY|HKD)\s*[0-9.]*\b", " ", str(value).upper())
    words = re.findall(r"[A-Z0-9]+", text)
    ignored = {"INC", "CORP", "CORPORATION", "COMPANY", "CO", "THE", "PLC", "LTD", "LIMITED", "GROUP",
               "HOLDINGS", "HOLDING", "CLASS", "CL", "COM", "NPV", "REG", "SHARES", "COMMON", "STOCK", "A", "B", "C", "NV", "SA"}
    return tuple(word for word in words if word not in ignored and not word.isdigit())


def ticker_key(value):
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def matched_sp(record, by_ticker, by_name):
    name = normalize_name(record.get("name"))
    if not name:
        return None
    symbol = ticker_key(record.get("ticker"))
    candidate = by_ticker.get(symbol)
    if candidate and candidate["normalized_name"] and name[0] == candidate["normalized_name"][0]:
        return candidate
    # Bei fehlendem Ticker nur US-/CA-ISIN und eindeutig übereinstimmenden Namen.
    if str(record.get("isin") or "").startswith(("US", "CA")):
        candidates = by_name.get(name, ())
        if candidates and len({candidate["industry_group_code"] for candidate in candidates}) == 1:
            return candidates[0]
    return None


def collect(base):
    base = base.rstrip("/")
    def get(path):
        return json.loads(fetch(base + path))

    hierarchy = table(GICS_SOURCE, {"Industry Group", "Industry Group.1", "Sub-Industry.1"})
    code_by_subindustry = {str(r["Sub-Industry.1"]).strip().casefold(): str(r["Industry Group"])
                           for r in hierarchy.to_dict("records")}
    group_labels = {str(r["Industry Group"]): str(r["Industry Group.1"]) for r in hierarchy.to_dict("records")}
    by_ticker, by_name = {}, {}
    for source in SP_SOURCES:
        for record in table(source, {"Symbol", "Security", "GICS Sub-Industry"}).to_dict("records"):
            code = code_by_subindustry.get(str(record["GICS Sub-Industry"]).strip().casefold())
            if not code:
                continue
            candidate = {"industry_group_code": code, "industry_group": group_labels[code],
                         "subindustry": str(record["GICS Sub-Industry"]),
                         "source": source, "classification_system": "GICS",
                         "normalized_name": normalize_name(record["Security"])}
            by_ticker[ticker_key(record["Symbol"])] = candidate
            by_name.setdefault(candidate["normalized_name"], []).append(candidate)
    stoxx = table(STOXX_SOURCE, {"Company", "ISIN", "Supersector"})
    european = {}
    for record in stoxx.to_dict("records"):
        code = ICB_GROUPS.get(record["Supersector"])
        if code:
            european[str(record["ISIN"])] = {"industry_group_code": code, "industry_group": group_labels[code],
                                            "source": STOXX_SOURCE, "classification_system": "ICB to GICS (mapped)",
                                            "source_classification": record["Supersector"]}

    # Alle ETF-Positionen sind öffentliche Emittentenbestände. Die Gewichtung
    # wird hier nur intern zur Abdeckungsmessung verwendet.
    catalog = get("/holdings")
    depot = get("/depotstand")["rows"]
    total = sum(row["market_value"] for row in depot)
    allocations = {row["isin"]: row["market_value"] / total * 100 for row in depot if row.get("isin")}
    params = [("portfolio", "1"), ("limit", "500")]
    params += [("allocation", f"{fund['isin']}:{allocations.get(fund['isin'], 0)}")
               for fund in catalog["data"] if fund.get("latest")]
    all_rows = []
    offset = 0
    while True:
        response = get("/holdings/combined?" + urlencode(params + [("offset", str(offset))]))
        all_rows.extend(response["rows"])
        offset += len(response["rows"])
        if offset >= response["total"] or not response["rows"]:
            break

    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    classifications = {}
    for record in all_rows:
        isin = record.get("isin")
        if not isin or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin):
            continue
        match = matched_sp(record, by_ticker, by_name) or european.get(isin)
        if match:
            source = {key: value for key, value in match.items() if key != "normalized_name"}
            classifications[isin] = {**source, "as_of": timestamp[:10], "name": record["name"]}

    covered = sum(row["total_weight_pct"] for row in all_rows if row.get("isin") in classifications)
    print(f"{len(classifications)} ISIN-Zuordnungen; {covered:.2f} % des bewerteten Depots abgedeckt")
    print("Größte noch nicht klassifizierte Positionen:")
    for row in sorted(all_rows, key=lambda row: row["total_weight_pct"], reverse=True)[:100]:
        if row.get("isin") and row["isin"] not in classifications and row["total_weight_pct"] >= 0.1:
            print(row["isin"], row["name"], row.get("sector"), f"{row['total_weight_pct']:.2f} %")
    return {"as_of": timestamp, "classification_system": "GICS industry groups (public sources and conservative mappings)",
            "data": classifications}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default="http://192.168.22.81:8765/api/v1")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(collect(args.api_url), ensure_ascii=False, indent=2), encoding="utf-8")
