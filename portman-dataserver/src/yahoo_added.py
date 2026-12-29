"""Nimmt neue Wertpapiere selbsttätig in den Kursabruf auf.

Quellen: die Wertpapierliste aus Portman-Anfragen (``depot_securities``) und ISINs, nach deren Kursen Portman vergeblich
gefragt hat. Aufgenommen wird nur, was Yahoo zur ISIN selbst findet; eine Suche nach dem Namen könnte das falsche Papier
treffen. ``add_one`` nimmt ein einzelnes Papier sofort auf (Watchlist in Portman). Die Grunddatei ``yahoo_initial_prices.json`` bleibt unangetastet, neue Papiere stehen in ``yahoo_added_prices.json``.
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import depot_securities
from portfolio_config import config_section
from yahoo_initial_fetch import SYMBOL_OVERRIDES, _fetch_history, _get_json

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
CATALOG = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
FILE_NAME = "yahoo_added_prices.json"
STATE_NAME = "yahoo_added_state.json"
MAX_PER_RUN = 10
MAX_CANDIDATES = 3
RETRY_DAYS = 30
CURRENT_DAYS = 14
PAUSE_SECONDS = 1.0


def _read(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


@contextmanager
def _exclusive():
    """Dienst und Server laufen als getrennte Prozesse und schreiben dieselben Dateien."""
    lock = DATA_DIR / "yahoo_added.lock"
    for _attempt in range(200):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except (FileExistsError, PermissionError):
            try:
                if time.time() - lock.stat().st_mtime > 60:     # Rest eines abgebrochenen Laufs
                    lock.unlink()
            except OSError:
                pass
            time.sleep(0.05)
    else:
        raise OSError("Die Liste der neuen Wertpapiere ist gesperrt.")
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def _save(isin: str, name: str, entry: dict[str, Any] | None, today: date) -> None:
    """Ergänzt den aktuellen Dateistand; ein inzwischen aufgenommenes Papier bleibt, wie es ist."""
    with _exclusive():
        state = _read(DATA_DIR / STATE_NAME, {})
        if entry is None:
            state[isin] = {"checked_on": today.isoformat(), "result": "not_found", "name": name or None}
        else:
            securities = _read(DATA_DIR / FILE_NAME, {"securities": []})["securities"]
            if all(item.get("isin") != isin for item in securities):
                _write(DATA_DIR / FILE_NAME, {"provider": "Yahoo Finance", "securities": [*securities, entry]})
            state[isin] = {"checked_on": today.isoformat(), "result": "added", "name": entry["name"], "symbol": entry["symbol"]}
        _write(DATA_DIR / STATE_NAME, state)


def _known() -> set[str]:
    known = {item.get("isin") for source in (_read(CATALOG, {}), _read(DATA_DIR / FILE_NAME, {})) for item in source.get("securities", [])}
    if not known:
        raise RuntimeError("Wertpapierliste fehlt; ohne sie würde alles als neu gelten.")
    return known


def add_one(isin: str, today: date | None = None, find_entry=None) -> str:
    """Sucht ein Papier sofort: ``known``, ``added``, ``excluded`` oder ``not_found``. Störungen bei Yahoo werden geworfen."""
    today = today or date.today()
    if isin in _known():
        return "known"
    if isin in set(config_section("auto_add_exclude", [])):
        return "excluded"
    entry = (find_entry or find)(isin, "", "", today)
    _save(isin, "", entry, today)
    return "added" if entry else "not_found"


def candidates(isin: str, ticker: str) -> list[dict[str, Any]]:
    """Treffer der Yahoo-Suche nach der ISIN; ein Symbol mit dem Ticker aus Portman steht vorn."""
    query = urllib.parse.urlencode({"q": isin, "quotesCount": 10, "newsCount": 0})
    found = _get_json(f"https://query1.finance.yahoo.com/v1/finance/search?{query}").get("quotes", [])
    rows = [row for row in found if row.get("quoteType") in {"EQUITY", "ETF", "MUTUALFUND"} and row.get("symbol")]
    ticker = ticker.strip().upper()
    return sorted(rows, key=lambda row: not ticker or ticker not in {row["symbol"].upper(), row["symbol"].upper().split(".")[0]})


def find(isin: str, name: str, ticker: str, today: date, search=candidates, fetch=_fetch_history) -> dict[str, Any] | None:
    """Erster Treffer mit aktuellem Kurs; sonst der mit den jüngsten Kursen (früher gehandelte Papiere)."""
    override = SYMBOL_OVERRIDES.get(isin)
    rows = [{"symbol": override}] if override else search(isin, ticker)
    best: dict[str, Any] | None = None
    for row in rows[:MAX_CANDIDATES]:
        time.sleep(PAUSE_SECONDS)
        history = fetch(row["symbol"])
        if not history.get("quotes") or not history.get("currency"):
            continue
        entry = {"isin": isin, "name": name if name and name != isin else row.get("longname") or row.get("shortname") or isin, "provider": "Yahoo Finance",
                 "symbol": row["symbol"], "exchange": row.get("exchange"), "price_type": "Yahoo chart daily close; adjusted_close separat",
                 "fetched_at_utc": datetime.now(UTC).isoformat(), "status": "ok", "added_automatically": today.isoformat(), **history}
        if entry["quotes"][-1]["date"] >= (today - timedelta(days=CURRENT_DAYS)).isoformat():
            return entry
        if best is None or entry["quotes"][-1]["date"] > best["quotes"][-1]["date"]:
            best = entry
    return best


def run(today: date | None = None, find_entry=find) -> dict[str, int]:
    today = today or date.today()
    state = _read(DATA_DIR / STATE_NAME, {})
    known = _known()
    excluded = set(config_section("auto_add_exclude", []))
    wanted = {isin: {"name": "", "ticker": ""} for isin in depot_securities.requested(DATA_DIR)}
    wanted.update({row["isin"]: {"name": row.get("name") or "", "ticker": row.get("ticker") or ""}
                   for row in depot_securities.load(DATA_DIR) if depot_securities.valid_isin(row.get("isin"))})
    oldest = (today - timedelta(days=RETRY_DAYS)).isoformat()
    due = [isin for isin in sorted(wanted) if isin not in known and isin not in excluded and str((state.get(isin) or {}).get("checked_on") or "") <= oldest]
    added = failed = 0
    for isin in due[:MAX_PER_RUN]:
        try:
            entry = find_entry(isin, wanted[isin]["name"], wanted[isin]["ticker"], today)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
            # Eine Störung bei Yahoo ist kein Urteil über das Papier: nächster Lauf statt 30 Tage Pause.
            failed += 1
            print(f"Neues Wertpapier {isin}: {type(error).__name__}, neuer Versuch im nächsten Lauf.", flush=True)
            if "429" in str(error):
                break
            continue
        _save(isin, wanted[isin]["name"], entry, today)
        if entry is None:
            print(f"Neues Wertpapier {isin}: Yahoo kennt zu dieser ISIN keine Kurse.", flush=True)
        else:
            added += 1
            print(f"Neues Wertpapier {isin}: {entry['symbol']} mit {len(entry['quotes'])} Kursen aufgenommen.", flush=True)
        time.sleep(PAUSE_SECONDS)
    print(f"Neue Wertpapiere-Zyklus: {added} aufgenommen, {failed} fehlgeschlagen, {max(0, len(due) - MAX_PER_RUN)} später.", flush=True)
    return {"added": added, "failed": failed, "due": len(due)}


def overview(data_dir: Path) -> list[dict[str, Any]]:
    """Aufgenommene und nicht gefundene Wertpapiere, die jüngsten zuerst."""
    rows = [{"isin": isin, **row} for isin, row in _read(data_dir / STATE_NAME, {}).items() if isinstance(row, dict)]
    return sorted(rows, key=lambda row: (row.get("checked_on") or "", row["isin"]), reverse=True)


if __name__ == "__main__":
    run()
