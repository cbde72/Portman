"""Lädt ausgewählte US-Unternehmenskennzahlen aus SEC EDGAR Company Facts."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
YAHOO_FILE = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
OUTPUT = DATA_DIR / "sec_fundamentals.json"
TAGS = ("Assets", "Liabilities", "StockholdersEquity", "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "NetIncomeLoss", "EarningsPerShareBasic", "CashAndCashEquivalentsAtCarryingValue",
        "GrossProfit", "OperatingIncomeLoss", "EarningsPerShareDiluted", "NetCashProvidedByUsedInOperatingActivities", "PaymentsToAcquirePropertyPlantAndEquipment",
        "LongTermDebt", "InterestExpense", "CommonStockDividendsPerShareDeclared", "PaymentsOfDividends", "WeightedAverageNumberOfDilutedSharesOutstanding")


def _json(url: str, user_agent: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"HTTP {error.code}") from None


def _facts(company: dict[str, Any]) -> dict[str, Any]:
    selected: dict[str, Any] = {}
    for tag in TAGS:
        metric = company.get("facts", {}).get("us-gaap", {}).get(tag)
        if not isinstance(metric, dict):
            continue
        units: dict[str, list[dict[str, Any]]] = {}
        for unit, values in metric.get("units", {}).items():
            rows = [row for row in values if row.get("form") in {"10-K", "10-Q", "20-F", "40-F"} and row.get("fy") and row.get("end")]
            rows.sort(key=lambda row: (str(row.get("end")), str(row.get("filed", ""))))
            units[unit] = rows[-24:]
        if units:
            selected[tag] = {"label": metric.get("label"), "units": units}
    return selected


def run() -> dict[str, int]:
    user_agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if not user_agent or "@" not in user_agent:
        raise RuntimeError("SEC_USER_AGENT muss einen Kontakt mit E-Mail-Adresse enthalten.")
    securities = json.loads(YAHOO_FILE.read_text(encoding="utf-8")).get("securities", [])
    ticker_map = _json("https://www.sec.gov/files/company_tickers.json", user_agent)
    by_ticker = {str(row.get("ticker", "")).upper(): str(row.get("cik_str", "")).zfill(10) for row in ticker_map.values()}
    try:
        existing_data = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.is_file() else {}
    except json.JSONDecodeError:
        existing_data = {}
    existing = {str(item["isin"]): item for item in existing_data.get("securities", []) if item.get("isin")}
    calls = visited = 0
    for security in securities:
        symbol = str(security.get("symbol", "")).upper()
        if not symbol or "." in symbol:
            continue
        cik = by_ticker.get(symbol)
        if not cik:
            continue
        isin = str(security["isin"])
        old = existing.get(isin, {})
        if old.get("checked_on") == date.today().isoformat():
            continue
        try:
            payload = _json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", user_agent)
            calls += 1
            existing[isin] = {
                "isin": isin,
                "name": security.get("name"),
                "symbol": symbol,
                "provider": "SEC EDGAR",
                "cik": cik,
                "entity_name": payload.get("entityName"),
                "fundamentals": _facts(payload),
                "checked_on": date.today().isoformat(),
                "fetched_at_utc": datetime.now(UTC).isoformat(),
                "status": "ok",
            }
            visited += 1
        except (RuntimeError, urllib.error.URLError) as error:
            print(f"SEC {isin}/{symbol}: {error}", flush=True)
            if "HTTP 429" in str(error):
                break
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"provider": "SEC EDGAR", "fetched_at_utc": datetime.now(UTC).isoformat(), "securities": list(existing.values())}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(OUTPUT)
    print(f"SEC-Zyklus: {calls} API-Aufrufe, {visited} Unternehmen aktualisiert.", flush=True)
    return {"api_calls": calls, "securities": visited}


if __name__ == "__main__":
    print(f"Ergebnis: {run()}", flush=True)
