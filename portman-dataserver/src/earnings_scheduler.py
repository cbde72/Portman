"""Termine der nächsten Quartalszahlen: Alpha Vantage für US-Börsen, Leeway für die übrigen Aktien.

Alpha Vantage liefert alle Termine der nächsten drei Monate in einem Aufruf (wöchentlich). Leeway nennt für diesen Abruf
keinen Preis; gebucht wird deshalb vorsichtig eine Einheit je Symbol, je Lauf für höchstens zehn Aktien.
"""
from __future__ import annotations

import csv
import io
import json
import os
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import api_budget
import leeway_scheduler

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
CATALOG = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
FILE_NAME = "earnings_calendar.json"
REFRESH_DAYS = 7
LEEWAY_REFRESH_DAYS = 14
LEEWAY_BATCH = 10
HORIZON_DAYS = 120


def _read(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def fetch_alpha(api_key: str) -> dict[str, dict[str, Any]]:
    """Nächster Termin je US-Symbol."""
    api_budget.reserve("alpha_vantage")
    query = urllib.parse.urlencode({"function": "EARNINGS_CALENDAR", "horizon": "3month", "apikey": api_key})
    try:
        with urllib.request.urlopen(f"https://www.alphavantage.co/query?{query}", timeout=60) as response:
            text = response.read().decode("utf-8-sig")
    except OSError as error:
        raise RuntimeError(f"Alpha Vantage: {type(error).__name__}") from None   # ohne Adresse, sie enthält den Schlüssel
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if "reportDate" not in (reader.fieldnames or ()):
        raise RuntimeError("Alpha Vantage: kein Terminkalender in der Antwort (Tageslimit?)")
    result: dict[str, dict[str, Any]] = {}
    for row in reader:
        day = _day(row.get("reportDate"))
        if day and (row["symbol"] not in result or day < result[row["symbol"]]["date"]):
            result[row["symbol"]] = {"date": day, "period": _day(row.get("fiscalDateEnding")), "source": "Alpha Vantage"}
    return result


def _day(value: Any) -> str | None:
    try:
        return date.fromisoformat(str(value or "")[:10]).isoformat()
    except ValueError:
        return None


def parse_leeway(payload: Any, today: date) -> dict[str, dict[str, Any]]:
    """Nächster Termin je Leeway-Symbol; Liste oder ``{"earnings": [...]}``."""
    rows = payload.get("earnings") if isinstance(payload, dict) else payload
    result: dict[str, dict[str, Any]] = {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("code") or row.get("symbol") or "").upper()
        day = _day(row.get("report_date") or row.get("reportDate"))
        if symbol and day and day >= today.isoformat() and (symbol not in result or day < result[symbol]["date"]):
            result[symbol] = {"date": day, "period": _day(row.get("date")), "source": "Leeway"}
    return result


def load(data_dir: Path, today: date | None = None) -> dict[str, Any]:
    """Bekannte künftige Termine, die nächsten zuerst."""
    today = today or date.today()
    document = _read(data_dir / FILE_NAME, {})
    rows = [{"isin": isin, **row} for isin, row in (document.get("dates") or {}).items() if str(row.get("date") or "") >= today.isoformat()]
    return {"updated_at": document.get("updated_at"), "count": len(rows), "data": sorted(rows, key=lambda row: (row["date"], row.get("name") or ""))}


def run(today: date | None = None) -> dict[str, int]:
    today = today or date.today()
    document = _read(DATA_DIR / FILE_NAME, {})
    dates, checked = dict(document.get("dates") or {}), dict(document.get("checked") or {})
    securities = {item["isin"]: item for item in _read(CATALOG, {}).get("securities", []) if item.get("isin")}
    funds = {row.get("isin") for row in _read(DATA_DIR / "factsheet_summary.json", {}).get("data", [])}
    shares = {isin: item for isin, item in securities.items() if isin not in funds and item.get("asset_type") != "crypto" and len(isin) == 12}

    def store(isin: str, found: dict[str, Any]) -> None:
        dates[isin] = {**found, "name": shares[isin].get("name")}

    alpha_key, leeway_key = os.environ.get("ALPHA_VANTAGE_API_KEY"), os.environ.get("LEEWAY_API_KEY")
    if alpha_key and str(checked.get("alpha") or "") <= (today - timedelta(days=REFRESH_DAYS)).isoformat():
        try:
            calendar = fetch_alpha(alpha_key)
            checked["alpha"] = today.isoformat()
            for isin, item in shares.items():
                symbol = str(item.get("symbol") or "")
                if "." not in symbol and symbol in calendar:
                    store(isin, calendar[symbol])
        except (RuntimeError, api_budget.BudgetExhausted) as error:
            print(f"Quartalstermine: {error}", flush=True)
    if leeway_key:
        stamps = checked.setdefault("leeway", {})
        oldest = (today - timedelta(days=LEEWAY_REFRESH_DAYS)).isoformat()
        symbols = {isin: str(item["symbol"]).upper() for item in _read(DATA_DIR / "leeway_prices.json", {}).get("securities", [])
                   if (isin := item.get("isin")) in shares and item.get("symbol") and "." in str(shares[isin].get("symbol") or "")}
        due = sorted((isin for isin in symbols if str(stamps.get(isin) or "") <= oldest), key=lambda isin: (stamps.get(isin) or "", isin))[:LEEWAY_BATCH]
        if due:
            try:
                payload = leeway_scheduler.get_json("events/earnings", leeway_key, {"symbols": ",".join(symbols[isin] for isin in due), "from": today.isoformat(),
                                                    "to": (today + timedelta(days=HORIZON_DAYS)).isoformat()}, len(due))
                calendar = parse_leeway(payload, today)
                for isin in due:
                    stamps[isin] = today.isoformat()
                    if symbols[isin] in calendar:
                        store(isin, calendar[symbols[isin]])
            except (leeway_scheduler.LeewayError, api_budget.BudgetExhausted) as error:
                print(f"Quartalstermine: {error}", flush=True)
    dates = {isin: row for isin, row in dates.items() if row["date"] >= today.isoformat()}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = DATA_DIR / (FILE_NAME + ".tmp")
    temporary.write_text(json.dumps({"updated_at": datetime.now(UTC).isoformat(), "dates": dates, "checked": checked}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(DATA_DIR / FILE_NAME)
    print(f"Quartalstermine-Zyklus: {len(dates)} künftige Termine bekannt, {len(shares)} Aktien.", flush=True)
    return {"dates": len(dates), "shares": len(shares)}


if __name__ == "__main__":
    run()
