"""Tagesbudget-gesteuerter EODHD-Abruf für die Yahoo-Wertpapierliste."""

from __future__ import annotations

import json
import hashlib
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import api_budget
import price_coverage


ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
YAHOO_FILE = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
OUTPUT = DATA_DIR / "eodhd_prices.json"
STATE_FILE = DATA_DIR / "eodhd_scheduler_state.json"
API_URL = "https://eodhd.com/api"
MAX_DAILY_CALLS = 20
REQUEST_DELAY_SECONDS = 1
DATASETS = ("eod", "dividends", "splits", "live")
OTHER_DATASETS = ("sentiment", "news", "news_word_weights")
# Kurse zuerst: Bei 20 Aufrufen am Tag kommt jedes Papier ohne weitere Quelle etwa alle drei bis vier Tage dran, Ausschüttungen und Splits alle 30 Tage.
# Nachrichten kosten je zehn Aufrufe und laufen nur, wenn sonst nichts fällig ist.
REFRESH_DAYS = {"eod": 3, "dividends": 30, "splits": 30, "live": 30, "sentiment": 30, "news": 30, "news_word_weights": 30}
SYMBOL_RETRY_DAYS = 30
COVERED_REFRESH_DAYS = 30   # andere Quellen liefern diese Papiere täglich
OVERLAP_DAYS = 10
_API_CALLS = 0
_RUN_BUDGET = MAX_DAILY_CALLS
_LAST_REQUEST_AT: float | None = None


class ProviderError(RuntimeError):
    """Lesbare Fehlermeldung des EODHD-Dienstes."""


class BudgetReached(ProviderError):
    """Das Tageskontingent ist aufgebraucht; kein Fehler des einzelnen Wertpapiers."""


def request_json(path: str, params: dict[str, str], api_key: str, call_cost: int = 1) -> Any:
    global _API_CALLS, _LAST_REQUEST_AT
    if _API_CALLS + call_cost > _RUN_BUDGET:
        raise BudgetReached("Tageslimit von 20 EODHD-Aufrufen erreicht.")
    if _LAST_REQUEST_AT is not None:
        delay = REQUEST_DELAY_SECONDS - (time.monotonic() - _LAST_REQUEST_AT)
        if delay > 0:
            time.sleep(delay)
    if call_cost:
        try:
            api_budget.reserve("eodhd", call_cost)
        except api_budget.BudgetExhausted as error:
            raise BudgetReached(str(error)) from None
    query = urllib.parse.urlencode({**params, "api_token": api_key})
    url = f"{API_URL}/{path}?{query}"
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "PortmanNL-local-data-server/0.1", "Accept": "application/json"},
    )
    _API_CALLS += call_cost
    _LAST_REQUEST_AT = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        try:
            detail = error.read().decode("utf-8", errors="replace")
        except OSError:
            detail = str(error)
        detail = detail.replace(api_key, "[API-Schlüssel ausgeblendet]")
        raise ProviderError(f"EODHD HTTP {error.code}: {detail[:500]}") from error
    except (OSError, json.JSONDecodeError) as error:
        message = str(error).replace(api_key, "[API-Schlüssel ausgeblendet]")
        raise ProviderError(f"EODHD-Anfrage fehlgeschlagen: {message}") from error

    if isinstance(data, dict) and (data.get("error") or data.get("message")):
        message = str(data.get("error") or data.get("message"))
        raise ProviderError(message.replace(api_key, "[API-Schlüssel ausgeblendet]"))
    return data


def _normalized_name(value: str) -> str:
    return " ".join("".join(char for char in value.casefold() if char.isalnum() or char.isspace()).split())


def find_symbol(security: dict[str, Any], api_key: str) -> dict[str, Any] | None:
    isin = str(security["isin"]).upper()
    candidates = request_json(f"search/{urllib.parse.quote(isin, safe='')}", {}, api_key)
    if not isinstance(candidates, list):
        return None
    exact = [candidate for candidate in candidates if str(candidate.get("ISIN") or "").upper() == isin]
    if exact:
        candidate = exact[0]
    else:
        target = _normalized_name(str(security.get("name") or ""))
        scored = [
            (SequenceMatcher(None, target, _normalized_name(str(item.get("Name") or ""))).ratio(), item)
            for item in candidates
        ]
        score, candidate = max(scored, default=(0.0, None), key=lambda row: row[0])
        if candidate is None or score < 0.88:
            return None
        candidate = {**candidate, "match_score": round(score, 3)}

    code = str(candidate.get("Code") or "")
    exchange = str(candidate.get("Exchange") or "")
    if not code or not exchange:
        return None
    return {
        "symbol": f"{code}.{exchange}",
        "name": str(candidate.get("Name") or security.get("name") or isin),
        "exchange": exchange,
        "currency": candidate.get("Currency") or security.get("currency"),
        "isin": candidate.get("ISIN"),
        "match_score": candidate.get("match_score", 1.0 if exact else None),
    }


def fetch_eod(symbol: str, api_key: str, from_date: str) -> list[dict[str, Any]]:
    rows = request_json(
        f"eod/{urllib.parse.quote(symbol, safe='.')}",
        {"fmt": "json", "period": "d", "from": from_date},
        api_key,
    )
    if not isinstance(rows, list):
        raise ProviderError("EODHD hat keine tägliche Kursliste zurückgegeben.")
    result = []
    for row in rows:
        try:
            result.append(
                {
                    "date": row["date"],
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "adjusted_close": float(row["adjusted_close"]),
                    "volume": int(row["volume"]),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    return result


def fetch_actions(symbol: str, api_key: str, dataset: str, from_date: str) -> list[dict[str, Any]]:
    endpoint = {"dividends": "div", "splits": "splits"}[dataset]
    rows = request_json(
        f"{endpoint}/{urllib.parse.quote(symbol, safe='.')}",
        {"fmt": "json", "from": from_date},
        api_key,
    )
    if not isinstance(rows, list):
        raise ProviderError(f"EODHD hat keine {dataset}-Liste zurückgegeben.")
    return rows


def fetch_live_quote(symbol: str, api_key: str) -> dict[str, Any]:
    data = request_json(
        f"real-time/{urllib.parse.quote(symbol, safe='.')}", {"fmt": "json"}, api_key
    )
    if not isinstance(data, dict):
        raise ProviderError("EODHD hat keine aktuelle verzögerte Notierung zurückgegeben.")
    return data


def fetch_sentiment(symbol: str, api_key: str, from_date: str, to_date: str) -> list[dict[str, Any]]:
    data = request_json(
        "sentiments",
        {"fmt": "json", "s": symbol, "from": from_date, "to": to_date},
        api_key,
        call_cost=10,
    )
    rows = data.get(symbol, []) if isinstance(data, dict) else []
    if not isinstance(rows, list):
        raise ProviderError("EODHD hat keine Sentiment-Liste zurückgegeben.")
    return rows


def fetch_news(symbol: str, api_key: str, from_date: str, to_date: str, offset: int) -> list[dict[str, Any]]:
    rows = request_json(
        "news",
        {"fmt": "json", "s": symbol, "from": from_date, "to": to_date, "limit": "1000", "offset": str(offset), "direction": "1"},
        api_key,
        call_cost=10,
    )
    if not isinstance(rows, list):
        raise ProviderError("EODHD hat keine News-Liste zurückgegeben.")
    return rows


def fetch_news_word_weights(symbol: str, api_key: str, from_date: str, to_date: str) -> dict[str, Any]:
    data = request_json(
        "news-word-weights",
        {
            "fmt": "json",
            "s": symbol,
            "filter[date_from]": from_date,
            "filter[date_to]": to_date,
            "page[limit]": "100",
        },
        api_key,
        call_cost=10,
    )
    if not isinstance(data, dict):
        raise ProviderError("EODHD hat keine News-Wortgewichte zurückgegeben.")
    return {
        "from": from_date,
        "to": to_date,
        "words": data.get("data", {}),
        "meta": data.get("meta", {}),
    }


def _merge_rows(existing: list[dict[str, Any]], incoming: list[dict[str, Any]], dataset: str) -> list[dict[str, Any]]:
    merged = {str(row.get("date")): row for row in existing if row.get("date")}
    for row in incoming:
        key = str(row.get("date") or row.get("dateTime") or row.get("publishedAt") or "")
        if key:
            merged[key] = row
    return [merged[key] for key in sorted(merged)]


def _merge_news(existing: dict[str, dict[str, Any]], rows: list[dict[str, Any]], isin: str) -> None:
    for row in rows:
        identity = str(row.get("link") or row.get("id") or "")
        if not identity:
            identity = "|".join(str(row.get(field) or "") for field in ("date", "title", "source"))
        article_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        article = existing.setdefault(article_id, {**row, "id": article_id, "isins": []})
        article.setdefault("isins", [])
        if isin not in article["isins"]:
            article["isins"].append(isin)


def _read_state() -> int:
    try:
        return max(0, int(json.loads(STATE_FILE.read_text(encoding="utf-8")).get("cursor", 0)))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return 0


def _write_state(cursor: int) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = STATE_FILE.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps({"cursor": cursor, "updated_at_utc": datetime.now(UTC).isoformat()}, indent=2),
        encoding="utf-8",
    )
    temporary.replace(STATE_FILE)


def _load_securities() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    source = json.loads(YAHOO_FILE.read_text(encoding="utf-8"))
    securities = [
        {
            "isin": item["isin"],
            "name": item.get("name") or item["isin"],
            "currency": item.get("currency"),
        }
        for item in source.get("securities", [])
        if item.get("isin")
    ]
    existing: dict[str, dict[str, Any]] = {}
    if OUTPUT.is_file():
        data = json.loads(OUTPUT.read_text(encoding="utf-8"))
        existing = {item["isin"]: item for item in data.get("securities", []) if item.get("isin")}
    old_news = data.get("news", []) if OUTPUT.is_file() else []
    news = {str(item.get("id")): item for item in old_news if item.get("id")}
    return securities, existing, news


def _save(results: dict[str, dict[str, Any]], news: dict[str, dict[str, Any]], fetched_at: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(
            {
                "provider": "EODHD",
                "fetched_at_utc": fetched_at,
                "history_range": "letzte 12 Monate im kostenlosen Tarif",
                "api_calls_this_run": _API_CALLS,
                "securities": list(results.values()),
                "news": list(news.values()),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    temporary.replace(OUTPUT)


def due_tasks(securities: list[dict[str, Any]], results: dict[str, dict[str, Any]], datasets: tuple[str, ...],
              today: date, covered: frozenset[str] = frozenset()) -> list[tuple[dict[str, Any], str]]:
    """Fällige Abrufe: Kurse vor Ausschüttungen und Splits vor dem Rest, darin die ältesten zuerst."""
    rank = {"eod": 0, "dividends": 1, "splits": 1, "live": 2}
    due: list[tuple[int, str, int, dict[str, Any], str]] = []
    for position, security in enumerate(securities):
        entry = results.get(security["isin"], {})
        if entry.get("status") == "symbol_not_found":
            checked = str(entry.get("symbol_checked_on") or "")
            if checked and date.fromisoformat(checked) > today - timedelta(days=SYMBOL_RETRY_DAYS):
                continue
        for dataset in datasets:
            last = max(str((entry.get("checked_through") or {}).get(dataset) or ""), str((entry.get("attempted_on") or {}).get(dataset) or ""))
            interval = max(REFRESH_DAYS[dataset], COVERED_REFRESH_DAYS if security["isin"] in covered else 0)
            if last and date.fromisoformat(last) > today - timedelta(days=interval):
                continue
            due.append((rank.get(dataset, 3), last, position, security, dataset))
    due.sort(key=lambda row: row[:3])
    return [(security, dataset) for _rank, _last, _position, security, dataset in due]


def run_cycle() -> dict[str, int]:
    global _API_CALLS, _RUN_BUDGET, _LAST_REQUEST_AT
    _API_CALLS = 0
    _RUN_BUDGET = MAX_DAILY_CALLS
    _LAST_REQUEST_AT = None
    api_key = os.environ.get("EODHD_API_KEY")
    if not api_key:
        raise ProviderError("EODHD_API_KEY ist nicht gesetzt.")
    if not YAHOO_FILE.is_file():
        raise FileNotFoundError(f"Wertpapierliste fehlt: {YAHOO_FILE}")
    securities, results, news = _load_securities()
    if not securities:
        raise ProviderError("Die Yahoo-Datei enthält keine Wertpapiere mit ISIN.")

    try:
        usage = request_json("user", {"fmt": "json"}, api_key, call_cost=0)
        if isinstance(usage, dict):
            allowed = int(usage.get("dailyRateLimit", MAX_DAILY_CALLS))
            spent = int(usage.get("apiRequests", 0)) if usage.get("apiRequestsDate") == date.today().isoformat() else 0
            _RUN_BUDGET = max(0, min(MAX_DAILY_CALLS, allowed - spent))
    except ProviderError as error:
        if "http 401" in str(error).casefold() or "http 403" in str(error).casefold():
            print(f"EODHD-Schlüssel oder Berechtigung nicht akzeptiert: {error}", flush=True)
            return {"api_calls": 0, "securities_visited": 0}
        print("EODHD-Verbrauch konnte nicht gelesen werden; lokales Tagesbudget wird verwendet.", flush=True)
    except (TypeError, ValueError):
        print("EODHD-Verbrauch konnte nicht gelesen werden; lokales Tagesbudget wird verwendet.", flush=True)
    if _RUN_BUDGET == 0:
        print("EODHD-Tagesbudget ist bereits ausgeschöpft.", flush=True)
        return {"api_calls": 0, "securities_visited": 0}

    datasets = (*DATASETS, *OTHER_DATASETS)
    today = date.today()
    tasks = due_tasks(securities, results, datasets, today, price_coverage.widely_covered(DATA_DIR, today))
    task_count = len(tasks)
    cursor = 0
    fetched_at = datetime.now(UTC).isoformat()
    visited = 0
    while visited < task_count and _API_CALLS < _RUN_BUDGET:
        security, dataset = tasks[cursor]
        isin = security["isin"]
        entry = results.get(
            isin,
            {
                "isin": isin,
                "name": security["name"],
                "provider": "EODHD",
                "status": "pending",
                "quotes": [],
                "corporate_actions": {"dividends": [], "splits": []},
                "sentiment": [],
                "news_word_weights": [],
                "checked_through": {},
            },
        )
        if entry.get("status") == "symbol_not_found" and entry.get("symbol_checked_on") == today.isoformat():
            cursor += 1
            visited += 1
            continue
        try:
            match = entry.get("symbol_match")
            if not match:
                match = find_symbol(security, api_key)
                if match is None:
                    entry.update({"status": "symbol_not_found", "error": "Kein eindeutiger EODHD-Ticker zur ISIN gefunden.",
                                  "symbol_checked_on": today.isoformat()})
                    results[isin] = entry
                    cursor += 1
                    visited += 1
                    _save(results, news, fetched_at)
                    continue
                entry.update({"symbol": match["symbol"], "symbol_match": match, "currency": match.get("currency")})
                results[isin] = entry
                _save(results, news, fetched_at)
            call_cost = 10 if dataset in OTHER_DATASETS else 1
            if _API_CALLS + call_cost > _RUN_BUDGET:
                cursor += 1
                visited += 1
                _write_state(cursor)
                continue
            checked_through = dict(entry.get("checked_through") or {})
            last_checked = checked_through.get(dataset)
            from_date = (
                (date.fromisoformat(last_checked) + timedelta(days=-OVERLAP_DAYS if dataset in {"eod", "dividends", "splits"} else 1)).isoformat()
                if last_checked and (dataset != "eod" or entry.get("gaps_checked"))
                else (today - timedelta(days=370)).isoformat()
            )
            if from_date > today.isoformat():
                cursor += 1
                visited += 1
                continue

            if dataset == "eod":
                quotes = fetch_eod(str(match["symbol"]), api_key, from_date)
                entry["quotes"] = _merge_rows(entry.get("quotes", []), quotes, dataset)
                entry["price_type"] = "EODHD adjusted close"
                entry["status"] = "ok" if entry["quotes"] else "no_quotes"
                entry.pop("error", None)
                if quotes:
                    entry["gaps_checked"] = True
            elif dataset in {"dividends", "splits"}:
                actions = fetch_actions(str(match["symbol"]), api_key, dataset, from_date)
                corporate_actions = dict(entry.get("corporate_actions") or {})
                corporate_actions[dataset] = _merge_rows(corporate_actions.get(dataset, []), actions, dataset)
                entry["corporate_actions"] = corporate_actions
            elif dataset == "sentiment":
                rows = fetch_sentiment(str(match["symbol"]), api_key, from_date, today.isoformat())
                entry["sentiment"] = _merge_rows(entry.get("sentiment", []), rows, dataset)
            elif dataset == "live":
                entry["live_quote"] = fetch_live_quote(str(match["symbol"]), api_key)
            elif dataset == "news":
                news_offset = int(entry.get("news_offset", 0))
                if last_checked and news_offset:
                    news_from = last_checked
                elif last_checked:
                    news_from = (date.fromisoformat(last_checked) + timedelta(days=1)).isoformat()
                else:
                    news_from = (today - timedelta(days=30)).isoformat()
                news_rows = fetch_news(str(match["symbol"]), api_key, news_from, today.isoformat(), news_offset)
                _merge_news(news, news_rows, isin)
                if len(news_rows) >= 1000:
                    entry["news_offset"] = news_offset + len(news_rows)
                    checked_through[dataset] = news_from
                else:
                    entry["news_offset"] = 0
                    checked_through[dataset] = today.isoformat()
            elif dataset == "news_word_weights":
                window = fetch_news_word_weights(
                    str(match["symbol"]), api_key, from_date, today.isoformat()
                )
                windows = list(entry.get("news_word_weights", []))
                windows.append(window)
                entry["news_word_weights"] = windows
            checked_through[dataset] = checked_through.get(dataset, today.isoformat())
            entry["checked_through"] = checked_through
            last_updated = dict(entry.get("last_updated") or {})
            last_updated[dataset] = fetched_at
            entry["last_updated"] = last_updated
            entry.update(
                {
                    "isin": isin,
                    "name": security["name"],
                    "provider": "EODHD",
                    "symbol": match["symbol"],
                    "currency": match.get("currency"),
                    "fetched_at_utc": fetched_at,
                    "dataset_errors": entry.get("dataset_errors") or {},
                }
            )
        except BudgetReached as error:
            print(f"EODHD: {error}", flush=True)
            break
        except ProviderError as error:
            attempts = dict(entry.get("attempted_on") or {})
            attempts[dataset] = today.isoformat()
            entry["attempted_on"] = attempts
            safe_error = str(error).replace(api_key, "[API-Schlüssel ausgeblendet]")
            if dataset == "eod":
                entry.update({"status": "ok" if entry.get("quotes") else "error", "error": safe_error})
            else:
                errors = dict(entry.get("dataset_errors") or {})
                errors[dataset] = safe_error
                entry["dataset_errors"] = errors
            print(f"EODHD {isin} ({dataset}): {safe_error}", flush=True)
            results[isin] = entry
            _save(results, news, fetched_at)
            if any(term in str(error).casefold() for term in ("api limit", "requests limit", "quota", "http 402", "http 429")):
                api_budget.block("eodhd", 6.0)
                break
            if "http 401" in str(error).casefold():
                break
        results[isin] = entry
        _save(results, news, fetched_at)
        cursor += 1
        visited += 1
        _write_state(cursor)

    _write_state(cursor)
    print(
        f"EODHD-Zyklus beendet: {_API_CALLS} Aufrufe, {visited} Datensätze durchlaufen, Cursor={cursor}.",
        flush=True,
    )
    return {"api_calls": _API_CALLS, "securities_visited": visited}


if __name__ == "__main__":
    run_cycle()
