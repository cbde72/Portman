"""Gemeinsames, dauerhaft gespeichertes Abrufkontingent je Anbieter.

Jede Anfrage wird vor dem Senden gebucht, auch wenn sie danach fehlschlägt. Die Zählung liegt im
Datenverzeichnis und übersteht dadurch Neustarts. Tages- und Stundengrenzen gelten gleitend über die
letzten 24 Stunden bzw. 60 Minuten: So sind sie in jeder Zeitzone des Anbieters eingehalten.
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
FILE_NAME = "api_budget.json"
MAX_WAIT_SECONDS = 90.0
WINDOWS = {"minute": 60, "hour": 3600, "day": 86400}
# Werte knapp unter den kostenlosen Tarifen der Anbieter (Stand 24.12.2026, siehe ABRUFLIMITS.md).
LIMITS: dict[str, dict[str, int]] = {
    "alpha_vantage": {"day": 24},
    "eodhd": {"day": 20},
    "leeway": {"day": 50},
    "twelve_data": {"minute": 8, "day": 780},
    "tiingo": {"hour": 48, "day": 950},
    "fmp": {"day": 240},
    "marketstack": {"day": 3, "month": 95},
    "finnhub": {"minute": 55},
    "sifting": {"minute": 55, "day": 300, "month": 9500},
    "coingecko": {"minute": 25, "month": 9500},
}


class BudgetExhausted(RuntimeError):
    """Das Kontingent ist aufgebraucht oder der Anbieter hat eine Pause verlangt."""


def _path() -> Path:
    return Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data")) / FILE_NAME


def _read() -> dict[str, Any]:
    try:
        document = json.loads(_path().read_text(encoding="utf-8"))
        return document if isinstance(document, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write(document: dict[str, Any]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def _month(now: float) -> str:
    return datetime.fromtimestamp(now, UTC).strftime("%Y-%m")


def _entry(document: dict[str, Any], provider: str, now: float) -> dict[str, Any]:
    """Laufender Stand; abgelaufene Buchungen und ein vergangener Monat fallen weg."""
    entry = document.setdefault(provider, {})
    entry["calls"] = [row for row in entry.get("calls", []) if now - 86400 < row[0] <= now + 60]
    if entry.get("month") != _month(now):
        entry.update({"month": _month(now), "month_used": 0})
    return entry


def _wait_seconds(entry: dict[str, Any], limits: dict[str, int], cost: int, now: float) -> tuple[float, str]:
    """Wartezeit bis zur nächsten erlaubten Anfrage und die begrenzende Regel."""
    waiting, reason = 0.0, ""
    if "month" in limits and entry["month_used"] + cost > limits["month"]:
        return float("inf"), f"Monatslimit {limits['month']}"
    for name, seconds in WINDOWS.items():
        limit = limits.get(name)
        if limit is None:
            continue
        if cost > limit:
            return float("inf"), f"Limit {limit} je {name}"
        rows = [row for row in entry["calls"] if row[0] > now - seconds]
        excess = sum(row[1] for row in rows) + cost - limit
        for stamp, amount in rows:
            if excess <= 0:
                break
            excess -= amount
            if stamp + seconds - now > waiting:
                waiting, reason = stamp + seconds - now, {"minute": "Minutenlimit", "hour": "Stundenlimit", "day": "Tageslimit"}[name] + f" {limit}"
    return waiting, reason


def reserve(provider: str, cost: int = 1) -> None:
    """Bucht eine Anfrage; wartet kurz, wenn gleich wieder Platz ist, sonst BudgetExhausted."""
    limits = LIMITS[provider]
    waited = 0.0
    while True:
        now = time.time()
        document = _read()
        entry = _entry(document, provider, now)
        blocked = float(entry.get("blocked_until") or 0)
        if blocked > now:
            until = datetime.fromtimestamp(blocked, UTC).strftime("%d.%m.%Y %H:%M UTC")
            raise BudgetExhausted(f"{provider}: Anbieter verlangt eine Pause bis {until}; Limit erreicht.")
        waiting, reason = _wait_seconds(entry, limits, cost, now)
        if waiting <= 0:
            entry["calls"].append([now, cost])
            entry["month_used"] += cost
            _write(document)
            return
        if waited + waiting > MAX_WAIT_SECONDS:
            raise BudgetExhausted(f"{provider}: {reason} erreicht; der Abruf wird im nächsten Lauf fortgesetzt.")
        time.sleep(waiting + 0.05)
        waited += waiting + 0.05


def available(provider: str, cost: int = 1) -> bool:
    """Ob eine Anfrage dieser Größe jetzt oder nach kurzem Warten möglich ist."""
    now = time.time()
    entry = _entry(_read(), provider, now)
    return float(entry.get("blocked_until") or 0) <= now and _wait_seconds(entry, LIMITS[provider], cost, now)[0] <= MAX_WAIT_SECONDS


def block(provider: str, hours: float = 1.0) -> None:
    """Nach einer Limitmeldung des Anbieters (HTTP 429) vorerst keine weiteren Anfragen."""
    now = time.time()
    document = _read()
    entry = _entry(document, provider, now)
    entry["blocked_until"] = max(float(entry.get("blocked_until") or 0), now + hours * 3600)
    _write(document)


def overview() -> dict[str, dict[str, Any]]:
    """Verbrauch je Anbieter für die Statusseite; ohne Schlüssel oder Symbole."""
    now = time.time()
    document = _read()
    result: dict[str, dict[str, Any]] = {}
    for provider, limits in LIMITS.items():
        entry = _entry(document, provider, now)
        used = {name: sum(row[1] for row in entry["calls"] if row[0] > now - seconds) for name, seconds in WINDOWS.items()}
        used["month"] = entry["month_used"]
        blocked = float(entry.get("blocked_until") or 0)
        result[provider] = {
            "used": {name: used[name] for name in limits}, "limits": dict(limits),
            "blocked_until": datetime.fromtimestamp(blocked, UTC).isoformat() if blocked > now else None,
        }
    return result
