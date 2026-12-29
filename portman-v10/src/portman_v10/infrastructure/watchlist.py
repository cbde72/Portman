"""Ablage der Watchlist (V10-461) als ``watchlist.json`` im Datenordner; Kurse kommen aus dem lokalen Kurscache."""
from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.application.price_development import PERIODS, START_LOOKBACK_DAYS, months_before
from portman_v10.application.watchlist import MAX_ITEMS, WatchItem, WatchRow, watch_row
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.cached_closes import CACHE_NAME

WATCHLIST_NAME = "watchlist.json"


def _amount(row: dict, key: str) -> RationalAmount | None:
    return RationalAmount.from_storage_text(row[key]) if row.get(key) else None


def load_watchlist(folder: Path) -> tuple[WatchItem, ...]:
    """Nach Namen. Eine unlesbare Datei wird gemeldet, damit Speichern keine Einträge verwirft."""
    try:
        raw = json.loads((folder / WATCHLIST_NAME).read_text(encoding="utf-8"))
        items = [WatchItem(row["isin"], row["name"], date.fromisoformat(row["seit"]), _amount(row, "wunschkurs"), _amount(row, "stueck"),
                           row.get("art")) for row in raw["wertpapiere"]]
    except FileNotFoundError:
        return ()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation) as failure:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"{WATCHLIST_NAME} ist nicht lesbar.") from failure
    return tuple(sorted(items, key=lambda item: (item.name.casefold(), item.isin)))


def _store(folder: Path, items) -> None:
    rows = [{"isin": item.isin, "name": item.name, "seit": item.added.isoformat(),
             "wunschkurs": item.target.to_storage_text() if item.target is not None else None,
             "stueck": item.quantity.to_storage_text() if item.quantity is not None else None, "art": item.kind} for item in items]
    temporary = folder / f"{WATCHLIST_NAME}.tmp"
    temporary.write_text(json.dumps({"wertpapiere": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, folder / WATCHLIST_NAME)


def save_item(folder: Path, item: WatchItem) -> WatchItem:
    """Neu oder geändert; ein vorhandener Eintrag behält sein Aufnahmedatum."""
    if problem := item.problem():
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, problem)
    items = {known.isin: known for known in load_watchlist(folder)}
    if item.isin in items:
        item = replace(item, added=items[item.isin].added)
    elif len(items) >= MAX_ITEMS:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"Die Watchlist fasst höchstens {MAX_ITEMS} Wertpapiere.")
    _store(folder, {**items, item.isin: item}.values())
    return item


def remove_item(folder: Path, isin: str) -> None:
    items = load_watchlist(folder)
    if not any(item.isin == isin for item in items):
        raise ApplicationError(ErrorCode.NOT_FOUND, "Dieses Wertpapier steht nicht auf der Watchlist.")
    _store(folder, [item for item in items if item.isin != isin])


def known_name(service, isin: str, opener=urlopen) -> str | None:
    """Name aus dem Portman-Bestand, sonst vom Kursserver; None, wenn ihn niemand kennt."""
    for item in service._all_instruments().values():
        if item.isin == isin:
            return item.name
    base = os.environ.get("PORTMAN_V10_DATASERVER_URL", "").strip().rstrip("/")
    if not base:
        return None
    try:
        with opener(f"{base.removesuffix('/api/v1')}/api/v1/prices?{urlencode({'isin': isin, 'limit': 1})}", timeout=5) as response:
            name = json.loads(response.read().decode("utf-8")).get("name")
    except (OSError, HTTPException, ValueError, AttributeError):
        return None
    return name.strip()[:120] if isinstance(name, str) and name.strip() else None


def request_security(isin: str, opener=urlopen) -> bool:
    """Lässt den Kursserver ein unbekanntes Papier sofort suchen; True, wenn er danach Kurse dazu hat."""
    base = os.environ.get("PORTMAN_V10_DATASERVER_URL", "").strip().rstrip("/")
    if not base:
        return False
    request = Request(f"{base.removesuffix('/api/v1')}/api/v1/securities/add", data=json.dumps({"isin": isin}).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    try:
        with opener(request, timeout=45) as response:
            return json.loads(response.read().decode("utf-8")).get("result") in {"added", "known"}
    except (OSError, HTTPException, ValueError, AttributeError):   # auch ein Kursserver ohne diese Funktion
        return False


def build_rows(service, as_of: date) -> tuple[WatchRow, ...]:
    items = load_watchlist(service.store.path.parent)
    if not items:
        return ()
    if not (service.store.path.parent / CACHE_NAME).exists():
        return tuple(watch_row(item, as_of, [], []) for item in items)
    cache = service.market_data_cache()
    start = months_before(as_of, max(PERIODS)) - timedelta(days=START_LOOKBACK_DAYS)
    result = []
    with cache.connection() as db:
        rates: dict = {}

        def series(isin: str, basis: str) -> list[tuple[date, Decimal]]:
            try:
                rows = cache.eur_series(isin, start, as_of, basis=basis, _db=db, _rates=rates)
            except ValueError:           # mehrere Währungen im Cache
                return []
            return [(date.fromisoformat(row["day"]), row["value"]) for row in rows if row["value"] is not None]

        for item in items:
            currency = next(iter(cache._currencies(db, item.isin, "yahoo")), None)
            result.append(watch_row(item, as_of, series(item.isin, "close"), series(item.isin, "adjusted"),
                                    "GBP" if currency in {"GBp", "GBX"} else currency))
    return tuple(result)


__all__ = ["WATCHLIST_NAME", "build_rows", "known_name", "load_watchlist", "remove_item", "request_security", "save_item"]
