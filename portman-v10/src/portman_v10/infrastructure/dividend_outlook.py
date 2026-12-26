"""Angekündigte Dividenden (21.12.2026) aus dem Datenserver (``/api/v1/dividends/outlook``, Quelle DivvyDiary).

Nur lesend; es werden keine Bestände übermittelt. Der Abruf hat eine kurze Zeitgrenze und wird je Prozess eine Stunde
gemerkt; ist der Datenserver nicht erreichbar, bleibt die Schätzung bei der reinen Hochrechnung (leeres Ergebnis)."""
from __future__ import annotations

import json
import os
import threading
import time
from http.client import HTTPException
from urllib.request import urlopen

_TTL_SECONDS = 3600
_LOCK = threading.Lock()
_CACHE: dict = {}


def _url() -> str | None:
    """Nur mit gesetztem ``PORTMAN_V10_DATASERVER_URL`` (Tray-Start); Tests und Profilkopien rufen nichts ab."""
    base = os.environ.get("PORTMAN_V10_DATASERVER_URL", "").strip().rstrip("/")
    if not base:
        return None
    if not base.endswith("/api/v1"):
        base += "/api/v1"
    return base + "/dividends/outlook"


def fetch_outlook(opener=urlopen, timeout: float = 5.0) -> tuple[str | None, dict[str, list[dict]]]:
    """(Stand des Datenservers, {ISIN: Dividenden}); bei Fehlern (None, {})."""
    if os.environ.get("PORTMAN_V10_DIVIDEND_OUTLOOK", "1") == "0":
        return None, {}
    url = _url()
    if url is None:
        return None, {}
    with _LOCK:
        hit = _CACHE.get(url)
        if hit is not None and time.monotonic() - hit[0] < _TTL_SECONDS:
            return hit[1]
    try:
        with opener(url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        securities = {str(item.get("isin") or "").upper(): list(item.get("dividends") or ())
                      for item in payload.get("securities") or () if isinstance(item, dict) and item.get("status") == "ok"}
        result = (payload.get("updated_at"), {isin: rows for isin, rows in securities.items() if isin})
    except (OSError, HTTPException, ValueError, AttributeError, TypeError):
        result = (None, {})
    with _LOCK:
        _CACHE[url] = (time.monotonic(), result)
    return result
