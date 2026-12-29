"""Tagesbudget-gesteuerter, fortsetzbarer Alpha-Vantage-Datenabruf."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import alpha_vantage_fetch as provider
import price_coverage


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "src" / "data"))
STATE_FILE = DATA_DIR / "alpha_vantage_scheduler_state.json"
MAX_CALLS_PER_CYCLE = 23
# 17 Tageskurse am Tag: Papiere ohne weitere Quelle kommen so etwa alle drei Tage dran.
DAILY_CALLS_PER_CYCLE = 17
BROKEN_RETRY_DAYS = 30
EXTRA_DATASETS = ("weekly", "monthly", "dividends", "splits")


def _read_state() -> dict[str, int]:
    if not STATE_FILE.is_file():
        return {"daily_cursor": 0, "extra_cursor": 0}
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"daily_cursor": 0, "extra_cursor": 0}
    return {
        "daily_cursor": int(state.get("daily_cursor", 0)),
        "extra_cursor": int(state.get("extra_cursor", 0)),
    }


def _write_state(state: dict[str, int]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_FILE.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(
            {**state, "updated_at_utc": datetime.now(UTC).isoformat()},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    temporary.replace(STATE_FILE)


def _initial_entry(security: dict[str, Any], match: dict[str, Any]) -> dict[str, Any]:
    return {
        "isin": security["isin"],
        "name": security["name"],
        "provider": "Alpha Vantage",
        "symbol": match["symbol"],
        "exchange": match.get("region"),
        "currency": match.get("currency"),
        "symbol_match": match,
        "price_type": "raw daily close; adjusted daily data requires Premium",
        "status": "pending",
        "quotes": [],
        "series": {"daily": [], "weekly": [], "monthly": []},
        "corporate_actions": {"dividends": [], "splits": []},
        "last_updated": {},
        "dataset_errors": {},
    }


def _merge_quotes(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Der kostenlose Abruf liefert nur rund 100 Tage; ältere, schon gespeicherte Kurse bleiben erhalten."""
    rows = {str(row["date"]): row for row in [*existing, *incoming] if row.get("date")}
    return [rows[day] for day in sorted(rows)]


def _broken(entry: dict[str, Any] | None, dataset: str, today: date) -> bool:
    """Kürzlich abgelehntes Symbol: Jeder neue Versuch kostet samt Symbolsuche mehrere Aufrufe."""
    entry = entry or {}
    return bool((entry.get("dataset_errors") or {}).get(dataset)) and \
        str((entry.get("last_updated") or {}).get(dataset) or "")[:10] > (today - timedelta(days=BROKEN_RETRY_DAYS)).isoformat()


def _fetch_dataset(
    security: dict[str, Any],
    current: dict[str, Any] | None,
    dataset: str,
    api_key: str,
) -> tuple[dict[str, Any], bool]:
    entry = dict(current or {})
    match = entry.get("symbol_match") or provider.suggested_symbol(security)
    if match is None:
        entry.update(_initial_entry(security, {"symbol": "", "region": None, "currency": None}))
        entry["status"] = "symbol_not_found"
        entry.setdefault("dataset_errors", {})[dataset] = "Kein Anbietersymbol verfügbar."
        return entry, False
    entry.setdefault("series", {"daily": [], "weekly": [], "monthly": []})
    entry.setdefault("corporate_actions", {"dividends": [], "splits": []})
    entry.setdefault("last_updated", {})
    entry.setdefault("dataset_errors", {})
    entry.update(
        {
            "isin": security["isin"],
            "name": security["name"],
            "provider": "Alpha Vantage",
            "symbol": match["symbol"],
            "exchange": match.get("region"),
            "currency": match.get("currency"),
            "symbol_match": match,
        }
    )
    try:
        if dataset in provider.SERIES_FUNCTIONS:
            rows = provider.fetch_series(match["symbol"], api_key, dataset)
            entry["series"][dataset] = rows
            if dataset == "daily":
                entry["quotes"] = _merge_quotes(entry.get("quotes", []), rows)
                entry["status"] = "ok" if entry["quotes"] else "no_quotes"
        else:
            rows = provider.fetch_actions(match["symbol"], api_key, dataset)
            entry["corporate_actions"][dataset] = rows
        entry["last_updated"][dataset] = datetime.now(UTC).isoformat()
        entry["dataset_errors"].pop(dataset, None)
        entry["fetched_at_utc"] = entry["last_updated"][dataset]
        return entry, True
    except provider.ProviderError as error:
        message = str(error).casefold()
        if "limit" in message or "frequency" in message or "requests per day" in message:
            raise
        # If the Yahoo-derived symbol is not valid at Alpha Vantage, use one provider search.
        try:
            discovered = provider.find_symbol(security, api_key)
            if discovered and discovered["symbol"] != match["symbol"]:
                entry["symbol_match"] = discovered
                entry["symbol"] = discovered["symbol"]
                entry["exchange"] = discovered["region"]
                entry["currency"] = discovered["currency"]
                if dataset in provider.SERIES_FUNCTIONS:
                    rows = provider.fetch_series(discovered["symbol"], api_key, dataset)
                    entry["series"][dataset] = rows
                    if dataset == "daily":
                        entry["quotes"] = _merge_quotes(entry.get("quotes", []), rows)
                        entry["status"] = "ok" if entry["quotes"] else "no_quotes"
                else:
                    rows = provider.fetch_actions(discovered["symbol"], api_key, dataset)
                    entry["corporate_actions"][dataset] = rows
                entry["last_updated"][dataset] = datetime.now(UTC).isoformat()
                entry["dataset_errors"].pop(dataset, None)
                entry["fetched_at_utc"] = entry["last_updated"][dataset]
                return entry, True
        except provider.ProviderError as nested:
            # Ein Limit beendet den Lauf; jeder andere Fehler betrifft nur dieses Papier und darf die Reihe nicht anhalten.
            if any(term in str(nested).casefold() for term in ("limit", "frequency", "requests per day")):
                raise
        entry["dataset_errors"][dataset] = str(error)
        entry["last_updated"][dataset] = datetime.now(UTC).isoformat()
        if dataset == "daily" and not entry.get("quotes"):
            entry["status"] = "error"
        return entry, True


def run_cycle() -> dict[str, int]:
    api_key = os.environ.get("ALPHA_VANTAGE_API_KEY")
    if not api_key:
        raise RuntimeError("ALPHA_VANTAGE_API_KEY ist nicht gesetzt.")
    provider._API_CALLS = 0
    provider._LAST_REQUEST_AT = None
    securities, existing = provider.load_securities()
    if not securities:
        raise RuntimeError("Keine Wertpapiere in der Yahoo-Datendatei gefunden.")

    results = dict(existing)
    state = _read_state()
    fetched_at = datetime.now(UTC).isoformat()
    today = date.today()
    covered = price_coverage.widely_covered(DATA_DIR, today)
    daily_securities = [row for row in securities if row["isin"] not in covered and not _broken(existing.get(row["isin"]), "daily", today)]
    daily_count = min(DAILY_CALLS_PER_CYCLE, len(daily_securities))
    daily_start = state["daily_cursor"]
    halted = False
    for offset in range(daily_count):
        if provider._API_CALLS >= MAX_CALLS_PER_CYCLE:
            break
        index = (daily_start + offset) % len(daily_securities)
        security = daily_securities[index]
        try:
            entry, processed = _fetch_dataset(
                security, results.get(security["isin"]), "daily", api_key
            )
        except provider.ProviderError as error:
            print(f"Alpha Vantage stoppt wegen Limit: {error}")
            halted = True
            break
        results[security["isin"]] = entry
        if processed:
            state["daily_cursor"] = (index + 1) % len(daily_securities)
            provider.save_results(results, fetched_at)
            _write_state(state)

    extra_tasks = [
        (security, dataset)
        for security in securities
        for dataset in EXTRA_DATASETS
        if not _broken(existing.get(security["isin"]), dataset, today)
    ]
    extra_count = min(
        MAX_CALLS_PER_CYCLE - DAILY_CALLS_PER_CYCLE, len(extra_tasks)
    )
    extra_start = state["extra_cursor"]
    for offset in range(0 if halted else extra_count):
        if provider._API_CALLS >= MAX_CALLS_PER_CYCLE:
            break
        index = (extra_start + offset) % len(extra_tasks)
        security, dataset = extra_tasks[index]
        try:
            entry, processed = _fetch_dataset(
                security, results.get(security["isin"]), dataset, api_key
            )
        except provider.ProviderError as error:
            print(f"Alpha Vantage stoppt wegen Limit: {error}")
            break
        results[security["isin"]] = entry
        if processed:
            state["extra_cursor"] = (index + 1) % len(extra_tasks)
            provider.save_results(results, fetched_at)
            _write_state(state)

    print(
        f"Alpha-Vantage-Zyklus beendet: {provider._API_CALLS} Aufrufe, "
        f"Cursor daily={state['daily_cursor']}, extras={state['extra_cursor']}."
    )
    return {"api_calls": provider._API_CALLS, "securities": len(securities)}


if __name__ == "__main__":
    run_cycle()
