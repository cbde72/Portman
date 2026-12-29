"""Kennzahlen je Wertpapier: Bewertung, Ertragskraft, Bilanz und Wachstum von Yahoo, Risiko aus gespeicherten Kursen.

Yahoo braucht keinen Schlüssel, ist aber keine zugesicherte Schnittstelle: wenige Abrufe, Pausen, Abbruch bei HTTP 429.
Verhältniswerte entstehen nur aus Angaben desselben Geschäftsjahrs. Fehlendes bleibt leer und wird nicht geschätzt."""

from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
CATALOG = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
PRICES = (DATA_DIR / "yahoo_initial_prices.json", DATA_DIR / "yahoo_added_prices.json", DATA_DIR / "yahoo_daily_updates.json")
OUTPUT = DATA_DIR / "key_figures.json"
HOST = "https://query1.finance.yahoo.com"
USER_AGENT = "Mozilla/5.0 (compatible; PortmanNL-local-data-server/0.1)"
REFRESH_DAYS = 7
PAUSE_SECONDS = 1.5
HISTORY_DAYS = 3 * 366 + 10

RATIOS = {"pe": "quarterlyPeRatio", "pb": "quarterlyPbRatio", "ps": "quarterlyPsRatio", "ev_ebitda": "quarterlyEnterprisesValueEBITDARatio"}
ANNUAL = {"revenue": "annualOperatingRevenue", "gross_profit": "annualGrossProfit", "operating_income": "annualOperatingIncome",
          "ebitda": "annualNormalizedEBITDA", "net_income": "annualNetIncomeCommonStockholders", "free_cash_flow": "annualFreeCashFlow",
          "operating_cash_flow": "annualOperatingCashFlow", "dividends_paid": "annualCashDividendsPaid", "total_debt": "annualTotalDebt",
          "net_debt": "annualNetDebt", "cash": "annualCashAndCashEquivalents", "equity": "annualStockholdersEquity",
          "total_assets": "annualTotalAssets", "current_assets": "annualCurrentAssets", "current_liabilities": "annualCurrentLiabilities",
          "shares": "annualOrdinarySharesNumber"}


class RateLimited(RuntimeError):
    pass


def _read(path: Path, fallback: Any, **options: Any) -> Any:
    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream, **options)
    except (OSError, json.JSONDecodeError):
        return fallback


def get_json(path: str, params: dict[str, Any]) -> Any:
    request = urllib.request.Request(f"{HOST}{path}?{urllib.parse.urlencode(params)}", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 429:
            raise RateLimited("Yahoo begrenzt die Abrufe (HTTP 429)") from None
        raise RuntimeError(f"HTTP {error.code}") from None
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(type(error).__name__) from None


def parse_series(payload: Any) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Letzte Bewertungsverhältnisse und Jahresabschlüsse (Stichtag → Werte samt Berichtswährung)."""
    found: dict[str, list[tuple[str, float, str | None]]] = {}
    for item in (payload.get("timeseries") or {}).get("result") or ():
        name = ((item.get("meta") or {}).get("type") or [None])[0]
        for row in item.get(name) or ():
            value = ((row or {}).get("reportedValue") or {}).get("raw")
            if isinstance(value, (int, float)) and math.isfinite(value) and row.get("asOfDate"):
                found.setdefault(name, []).append((row["asOfDate"], float(value), row.get("currencyCode")))
    ratios = {}
    for key, name in RATIOS.items():
        if found.get(name):
            as_of, value, _currency = max(found[name])
            ratios[key] = {"value": round(value, 2), "as_of": as_of}
    years: dict[str, dict[str, Any]] = {}
    for key, name in ANNUAL.items():
        for as_of, value, currency in found.get(name, ()):
            year = years.setdefault(as_of, {})
            year[key] = abs(value) if key == "dividends_paid" else value
            if key != "shares" and currency:
                year.setdefault("currency", currency)
    return ratios, dict(sorted(years.items()))


def dividend_yield(payload: Any, today: date) -> dict[str, Any] | None:
    """Ausschüttungen der letzten zwölf Monate ÷ aktueller Kurs derselben Börse."""
    chart = ((payload.get("chart") or {}).get("result") or [None])[0] or {}
    meta = chart.get("meta") or {}
    price, currency = meta.get("regularMarketPrice"), meta.get("currency")
    if not price or price <= 0 or currency in {None, "GBp", "GBX", "ILA", "ZAc"}:   # Kurs in Pence, Ausschüttung oft in Pfund
        return None
    start = today - timedelta(days=365)
    paid = sum(float(row["amount"]) for row in ((chart.get("events") or {}).get("dividends") or {}).values()
               if start < datetime.fromtimestamp(row["date"], UTC).date() <= today)
    return {"value": round(paid / price * 100, 2), "as_of": today.isoformat(), "per_share": round(paid, 6), "currency": currency}


def _ratio(year: dict[str, Any], top: str, bottom: str, factor: float = 100, positive_top: bool = False) -> float | None:
    a, b = year.get(top), year.get(bottom)
    if a is None or b is None or b <= 0 or (positive_top and a < 0):
        return None
    return round(a / b * factor, 2)


def derive(years: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Kennzahlen des letzten Geschäftsjahrs und Wachstum; nur Prozentwerte und Vielfache, daher währungsneutral."""
    if not years:
        return {}
    as_of = max((day for day, year in years.items() if year.get("net_income") is not None or year.get("equity") is not None), default=max(years))
    last = years[as_of]
    values = {
        "return_on_equity": _ratio(last, "net_income", "equity"), "return_on_assets": _ratio(last, "net_income", "total_assets"),
        "gross_margin": _ratio(last, "gross_profit", "revenue"), "operating_margin": _ratio(last, "operating_income", "revenue"),
        "net_margin": _ratio(last, "net_income", "revenue"), "free_cash_flow_margin": _ratio(last, "free_cash_flow", "revenue"),
        "payout_ratio": _ratio(last, "dividends_paid", "net_income"), "equity_ratio": _ratio(last, "equity", "total_assets"),
        "debt_to_equity": _ratio(last, "total_debt", "equity", 1), "net_debt_to_ebitda": _ratio(last, "net_debt", "ebitda", 1),
        "current_ratio": _ratio(last, "current_assets", "current_liabilities", 1)}

    def growth(key: str, count: int) -> float | None:
        target = date.fromisoformat(as_of)
        before = next((year for day, year in years.items()
                       if abs((target - date.fromisoformat(day)).days - count * 365.25) <= 20), None)
        if before is None or not before.get(key) or before[key] <= 0 or not last.get(key) or last[key] <= 0:
            return None
        if before.get("currency") != last.get("currency"):
            return None
        return round(((last[key] / before[key]) ** (1 / count) - 1) * 100, 2)

    for key in ("revenue", "net_income"):
        values[f"{key}_growth_1y"], values[f"{key}_growth_3y"] = growth(key, 1), growth(key, 3)
    return {key: {"value": value, "as_of": as_of} for key, value in values.items() if value is not None}


def price_figures(quotes: list[tuple[str, float]], today: date) -> dict[str, dict[str, Any]]:
    """Entwicklung und Risiko aus bereinigten Tageskursen in Börsenwährung."""
    rows = [(date.fromisoformat(day), value) for day, value in sorted(quotes) if value and value > 0]
    if not rows or (today - rows[-1][0]).days > 14:
        return {}
    last_day, last = rows[-1]
    result: dict[str, float] = {}

    def since(years: int) -> list[tuple[date, float]] | None:
        start = last_day - timedelta(days=round(years * 365.25))
        before = [row for row in rows if row[0] <= start]
        if not before or (start - before[-1][0]).days > 14:
            return None
        return [before[-1], *(row for row in rows if row[0] > start)]

    year, three = since(1), since(3)
    if year and len(year) >= 200:
        changes = [math.log(b[1] / a[1]) for a, b in zip(year, year[1:])]
        mean = sum(changes) / len(changes)
        result["return_1y"] = (last / year[0][1] - 1) * 100
        result["volatility_1y"] = math.sqrt(sum((value - mean) ** 2 for value in changes) / (len(changes) - 1) * 252) * 100
        high, low = max(value for _day, value in year), min(value for _day, value in year)
        result["below_high_52w"], result["above_low_52w"] = (last / high - 1) * 100, (last / low - 1) * 100
    if three and len(three) >= 600:
        result["return_3y"] = ((last / three[0][1]) ** (1 / 3) - 1) * 100
        peak, worst = three[0][1], 0.0
        for _day, value in three:
            peak = max(peak, value)
            worst = min(worst, value / peak - 1)
        result["max_drawdown_3y"] = worst * 100
    return {key: {"value": round(value, 2), "as_of": last_day.isoformat()} for key, value in result.items()}


def load_quotes(today: date) -> tuple[list[dict[str, Any]], dict[str, dict[str, float]]]:
    """Wertpapierliste und bereinigte Kurse; ältere und unnötige Werte entfallen schon beim Lesen (Arbeitsspeicher)."""
    start = (today - timedelta(days=HISTORY_DAYS)).isoformat()

    def slim(record: dict[str, Any]) -> Any:
        if "date" in record and "close" in record:
            return (record["date"], record.get("adjusted_close") or record["close"]) if record["date"] >= start else None
        return record

    securities, quotes = [], {}
    for item in _read(CATALOG, {}, object_hook=slim).get("securities", []):
        if item.get("isin") and item.get("symbol"):
            securities.append({key: item.get(key) for key in ("isin", "name", "symbol", "currency")})
            quotes[item["isin"]] = {}
    # Der Katalog des Servers enthält nur Stammdaten; die Kurse stehen in den Kursdateien.
    for path in PRICES:
        for item in _read(path, {}, object_hook=slim).get("securities", []):
            if item.get("isin") in quotes:
                for row in item.get("quotes") or ():
                    if row:
                        quotes[item["isin"]].setdefault(*row)
    return securities, quotes


def fetch(symbol: str, today: date) -> dict[str, Any]:
    path = urllib.parse.quote(symbol, safe="")
    now = int(time.time())
    series = get_json(f"/ws/fundamentals-timeseries/v1/finance/timeseries/{path}",
                      {"symbol": symbol, "type": ",".join([*RATIOS.values(), *ANNUAL.values()]), "period1": now - 6 * 366 * 86400, "period2": now})
    time.sleep(PAUSE_SECONDS)
    chart = get_json(f"/v8/finance/chart/{path}", {"interval": "1mo", "range": "2y", "events": "div"})
    ratios, years = parse_series(series)
    return {"valuation": ratios, "financials": years, "dividend_yield": dividend_yield(chart, today)}


def run() -> dict[str, int]:
    today = datetime.now(UTC).date()
    securities, quotes = load_quotes(today)
    if not securities:
        raise RuntimeError("Wertpapierliste fehlt oder ist leer")
    old = {item["isin"]: item for item in _read(OUTPUT, {}).get("securities", []) if item.get("isin")}
    updated = failed = 0
    limited = False
    result = []
    for security in sorted(securities, key=lambda item: old.get(item["isin"], {}).get("checked_on") or ""):
        item = {**old.get(security["isin"], {}), **security}
        due = (item.get("checked_on") or "") <= (today - timedelta(days=REFRESH_DAYS)).isoformat()
        if due and not limited:
            try:
                item["yahoo"] = fetch(security["symbol"], today)
                item.update(checked_on=today.isoformat(), error=None)
                updated += 1
            except RateLimited as error:
                limited = True
                print(f"Kennzahlen: {error}; der Lauf endet, morgen geht es weiter.", flush=True)
            except (RuntimeError, ValueError, KeyError, TypeError, AttributeError) as error:
                # Bisherige Werte bleiben samt ihrem Stichtag stehen; morgen folgt der nächste Versuch.
                item["error"] = str(error)[:180]
                failed += 1
                print(f"Kennzahlen {security['isin']}/{security['symbol']}: {error}", flush=True)
            time.sleep(PAUSE_SECONDS)
        yahoo = item.get("yahoo") or {}
        item["figures"] = {**(yahoo.get("valuation") or {}), **({"dividend_yield": yahoo["dividend_yield"]} if yahoo.get("dividend_yield") else {}),
                           **derive(yahoo.get("financials") or {}), **price_figures(list(quotes[security["isin"]].items()), today)}
        result.append(item)
    document = {"provider": "Kennzahlen", "fetched_at_utc": datetime.now(UTC).isoformat(), "securities": sorted(result, key=lambda item: item["isin"])}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    temporary.replace(OUTPUT)
    print(f"Kennzahlen-Zyklus: {updated} Wertpapiere abgerufen, {failed} Fehler, {len(result)} berechnet.", flush=True)
    return {"updated": updated, "failed": failed, "securities": len(result)}


if __name__ == "__main__":
    run()
