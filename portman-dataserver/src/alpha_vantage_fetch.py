"""Ergänzender Abruf für Titel ohne Yahoo-Kurshistorie."""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import api_budget
from portfolio_config import config_section


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "src" / "data"))
YAHOO_FILE = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
OUTPUT = DATA_DIR / "alpha_vantage_prices.json"
API_URL = "https://www.alphavantage.co/query"
USER_AGENT = "PortmanNL-local-data-server/0.1"
REQUEST_DELAY_SECONDS = 12
MAX_DAILY_REQUESTS = 23
_API_CALLS = 0
_LAST_REQUEST_AT: float | None = None
SYMBOL_OVERRIDES = config_section("alpha_vantage_symbol_overrides", {})
EXCHANGE_SUFFIXES = {
    ".DE": ".DEX",
    ".L": ".LON",
    ".PA": ".PAR",
    ".MI": ".MIL",
    ".SW": ".SWX",
}


class ProviderError(RuntimeError):
    """Lesbare Antwort eines Datenproviders."""


def request_json(params: dict[str, str], api_key: str) -> dict[str, Any]:
    global _API_CALLS, _LAST_REQUEST_AT
    if _API_CALLS >= MAX_DAILY_REQUESTS:
        raise ProviderError("Tageslimit von 25 Alpha-Vantage-Aufrufen erreicht.")
    if _LAST_REQUEST_AT is not None:
        elapsed = time.monotonic() - _LAST_REQUEST_AT
        if elapsed < REQUEST_DELAY_SECONDS:
            time.sleep(REQUEST_DELAY_SECONDS - elapsed)
    try:
        api_budget.reserve("alpha_vantage")
    except api_budget.BudgetExhausted as error:
        raise ProviderError(str(error)) from None
    _API_CALLS += 1
    _LAST_REQUEST_AT = time.monotonic()
    request_params = {**params, "apikey": api_key}
    url = f"{API_URL}?{urllib.parse.urlencode(request_params)}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.load(response)
    except (OSError, json.JSONDecodeError) as error:
        raise ProviderError(f"Alpha-Vantage-Anfrage fehlgeschlagen: {error}") from error

    message = data.get("Error Message") or data.get("Note") or data.get("Information")
    if message:
        safe_message = str(message).replace(api_key, "[API-Schlüssel ausgeblendet]")
        if "requests per day" in safe_message.casefold():
            api_budget.block("alpha_vantage", 6.0)
        raise ProviderError(safe_message)
    return data


def choose_match(
    matches: list[dict[str, Any]], isin: str, name: str
) -> dict[str, Any] | None:
    if not matches:
        return None

    def score(match: dict[str, Any]) -> float:
        candidate_name = str(match.get("2. name") or "").casefold()
        name_score = SequenceMatcher(None, name.casefold(), candidate_name).ratio()
        symbol = str(match.get("1. symbol") or "").casefold()
        isin_score = 1.0 if isin.casefold() in symbol else 0.0
        return isin_score * 2 + name_score

    match = max(matches, key=score)
    if score(match) < 0.35:
        return None
    return match


def find_symbol(security: dict[str, str], api_key: str) -> dict[str, str] | None:
    override = SYMBOL_OVERRIDES.get(security["isin"])
    if override:
        return {
            "symbol": override,
            "name": security["name"],
            "type": "ETF",
            "region": "XETRA",
            "currency": "EUR",
            "match_score": 1.0,
        }
    data = request_json(
        {"function": "SYMBOL_SEARCH", "keywords": security["isin"]}, api_key
    )
    matches = data.get("bestMatches") or []
    match = choose_match(matches, security["isin"], security["name"])
    if match is None:
        data = request_json(
            {"function": "SYMBOL_SEARCH", "keywords": security["name"]}, api_key
        )
        matches = data.get("bestMatches") or []
        match = choose_match(matches, security["isin"], security["name"])
    if match is None:
        return None
    return {
        "symbol": str(match.get("1. symbol") or ""),
        "name": str(match.get("2. name") or ""),
        "type": str(match.get("3. type") or ""),
        "region": str(match.get("4. region") or ""),
        "currency": str(match.get("8. currency") or "") or None,
        "match_score": round(
            SequenceMatcher(
                None,
                security["name"].casefold(),
                str(match.get("2. name") or "").casefold(),
            ).ratio(),
            3,
        ),
    }


def suggested_symbol(security: dict[str, Any]) -> dict[str, Any] | None:
    isin = str(security["isin"])
    if isin in SYMBOL_OVERRIDES:
        return {
            "symbol": SYMBOL_OVERRIDES[isin],
            "name": security["name"],
            "type": "ETF",
            "region": "XETRA",
            "currency": "EUR",
            "match_score": 1.0,
        }
    yahoo_symbol = str(security.get("yahoo_symbol") or "")
    if not yahoo_symbol:
        return None
    symbol = yahoo_symbol
    for yahoo_suffix, alpha_suffix in EXCHANGE_SUFFIXES.items():
        if symbol.endswith(yahoo_suffix):
            symbol = symbol[: -len(yahoo_suffix)] + alpha_suffix
            break
    else:
        if "-" in symbol:
            symbol = symbol.replace("-", ".")
    return {
        "symbol": symbol,
        "name": security["name"],
        "type": "Equity/ETF",
        "region": security.get("exchange"),
        "currency": security.get("currency"),
        "match_score": None,
    }


SERIES_FUNCTIONS = {
    "daily": ("TIME_SERIES_DAILY", "Time Series (Daily)", False),
    "weekly": ("TIME_SERIES_WEEKLY_ADJUSTED", "Weekly Adjusted Time Series", True),
    "monthly": ("TIME_SERIES_MONTHLY_ADJUSTED", "Monthly Adjusted Time Series", True),
}


def fetch_series(symbol: str, api_key: str, interval: str) -> list[dict[str, Any]]:
    function, series_name, adjusted = SERIES_FUNCTIONS[interval]
    data = request_json(
        {
            "function": function,
            "symbol": symbol,
        },
        api_key,
    )
    if series_name not in data:
        raise ProviderError(
            str(data.get("Error Message") or data.get("Information") or f"Keine {interval}-Reihe in der Antwort")
        )
    rows = []
    for day, values in sorted(data[series_name].items()):
        rows.append(
            {
                "date": day,
                "open": float(values["1. open"]),
                "high": float(values["2. high"]),
                "low": float(values["3. low"]),
                "close": float(values["4. close"]),
                "adjusted_close": float(values["5. adjusted close"]) if adjusted else None,
                "volume": int(values["6. volume"] if adjusted else values["5. volume"]),
                "dividend": float(values["7. dividend amount"]) if adjusted else None,
            }
        )
    return rows


def fetch_daily(symbol: str, api_key: str, full_history: bool = False) -> dict[str, Any]:
    if full_history:
        raise ProviderError(
            "Alpha Vantage bietet outputsize=full für TIME_SERIES_DAILY nur mit Premium."
        )
    return {"quotes": fetch_series(symbol, api_key, "daily"), "events": {}}


def fetch_actions(symbol: str, api_key: str, action: str) -> list[dict[str, Any]]:
    function = {"dividends": "DIVIDENDS", "splits": "SPLITS"}[action]
    data = request_json({"function": function, "symbol": symbol}, api_key)
    rows = data.get("data")
    if rows is None:
        if "Error Message" in data or "Information" in data:
            raise ProviderError(str(data.get("Error Message") or data.get("Information")))
        return []
    return rows


def load_securities() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    if not YAHOO_FILE.is_file():
        raise FileNotFoundError(f"Yahoo-Datendatei fehlt: {YAHOO_FILE}")
    yahoo_data = json.loads(YAHOO_FILE.read_text(encoding="utf-8"))
    securities = []
    for item in yahoo_data.get("securities", []):
        isin = item.get("isin")
        securities.append(
            {
                "isin": isin,
                "name": item.get("name") or isin,
                "yahoo_symbol": item.get("symbol"),
                "exchange": item.get("exchange"),
                "currency": item.get("currency"),
            }
        )
    existing: dict[str, dict[str, Any]] = {}
    if OUTPUT.is_file():
        current = json.loads(OUTPUT.read_text(encoding="utf-8"))
        existing = {
            item["isin"]: item
            for item in current.get("securities", [])
            if item.get("isin")
        }
    return securities, existing


def save_results(results: dict[str, dict[str, Any]], fetched_at: str) -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "provider": "Alpha Vantage",
        "fetched_at_utc": fetched_at,
        "history_range": {
            "daily": "compact (letzte 100 Handelstage)",
            "weekly": "voll verfügbare adjustierte Historie",
            "monthly": "voll verfügbare adjustierte Historie",
        },
        "daily_adjusted": False,
        "api_calls_this_run": _API_CALLS,
        "securities": list(results.values()),
    }
    temporary = OUTPUT.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary.replace(OUTPUT)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Ergänzt Yahoo-Lücken mit Alpha Vantage Tageskursen."
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Alle Wertpapiere erneut abrufen, auch abgeschlossene.",
    )
    parser.add_argument(
        "--isin",
        action="append",
        default=[],
        help="Nur diese ISIN abrufen; mehrfach angebbar.",
    )
    args = parser.parse_args()

    api_key = os.environ.get("ALPHA_VANTAGE_API_KEY")
    if not api_key:
        parser.error(
            "ALPHA_VANTAGE_API_KEY ist nicht gesetzt. "
            "Lege den Schlüssel als lokale Umgebungsvariable fest."
        )

    source_securities, existing = load_securities()
    by_isin = {item["isin"]: item for item in source_securities}
    results = {**existing}
    if args.isin:
        requested = list(
            {isin: by_isin[isin] for isin in args.isin if isin in by_isin}.values()
        )
    else:
        requested = [
            item
            for item in source_securities
            if args.all or existing.get(item["isin"], {}).get("status") != "ok"
        ]

    if not requested:
        parser.error("Keine passenden Wertpapiere zum Abrufen gefunden.")

    fetched_at = datetime.now(UTC).isoformat()
    for index, security in enumerate(requested, start=1):
        entry = results.get(security["isin"], {})
        entry.update(
            {
                "isin": security["isin"],
                "name": security["name"],
                "provider": "Alpha Vantage",
                "fetched_at_utc": fetched_at,
                "price_type": "raw daily close; adjusted data not requested",
            }
        )
        try:
            match = suggested_symbol(security)
            if match is None:
                entry["status"] = "symbol_not_found"
            else:
                try:
                    history = fetch_daily(match["symbol"], api_key, False)
                except ProviderError as direct_error:
                    text = str(direct_error).casefold()
                    if "limit" in text or "frequency" in text or "requests per day" in text:
                        raise
                    discovered = find_symbol(security, api_key)
                    if discovered is None or discovered["symbol"] == match["symbol"]:
                        raise direct_error
                    match = discovered
                    history = fetch_daily(match["symbol"], api_key, False)
                entry.update(
                    {
                        "symbol": match["symbol"],
                        "exchange": match["region"],
                        "currency": match["currency"],
                        "symbol_match": match,
                        "status": "ok" if history["quotes"] else "no_quotes",
                    }
                )
                old_quotes = {str(row.get("date")): row for row in entry.get("quotes", []) if row.get("date")}
                for row in history.get("quotes", []):
                    if row.get("date"):
                        old_quotes.setdefault(str(row["date"]), row)
                entry["quotes"] = [old_quotes[key] for key in sorted(old_quotes)]
                if history.get("events"):
                    old_events = entry.get("events", {})
                    new_events = history["events"]
                    merged_events = {}
                    for kind in set(old_events) | set(new_events):
                        rows = {str(item.get("date")): item for item in old_events.get(kind, []) if item.get("date")}
                        for item in new_events.get(kind, []):
                            if item.get("date"):
                                rows.setdefault(str(item["date"]), item)
                        merged_events[kind] = [rows[key] for key in sorted(rows)]
                    entry["events"] = merged_events
        except ProviderError as error:
            entry["status"] = "error"
            entry["error"] = str(error)
            results[security["isin"]] = entry
            save_results(results, fetched_at)
            print(f"Abruf gestoppt oder fehlgeschlagen: {error}")
            if _API_CALLS >= MAX_DAILY_REQUESTS or "limit" in str(error).casefold() or "frequency" in str(error).casefold():
                break
            continue
        results[security["isin"]] = entry
        save_results(results, fetched_at)
        print(
            f"[{index}/{len(requested)}] {security['isin']} "
            f"{entry.get('symbol', '-')}: {entry['status']} "
            f"({len(entry.get('quotes', []))} Kurse; {_API_CALLS} API-Aufrufe)"
        )
    print(f"Ergebnis gespeichert: {OUTPUT}")


if __name__ == "__main__":
    main()
