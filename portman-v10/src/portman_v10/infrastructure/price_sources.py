"""Stand der Kursquellen vom Kursserver (V10-459, ``/api/v1/status``); nur lesend, es wird nichts übermittelt.

Der Tag des letzten Kontakts steht in ``kursserver-kontakt.json`` im Datenordner, damit ein kurzer Ausfall keinen Hinweis
auslöst. Das Ergebnis wird je Prozess 15 Minuten gemerkt."""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import date
from http.client import HTTPException
from pathlib import Path
from urllib.request import urlopen

from portman_v10.application.price_sources import MAIN_SOURCES, OTHER_SOURCES, price_issue_hints, silent_source_hints, unreachable_hints

CONTACT_NAME = "kursserver-kontakt.json"
_TTL_SECONDS = 900
_LOCK = threading.Lock()
_CACHE: dict = {}


def _url() -> str | None:
    """Nur mit gesetztem ``PORTMAN_V10_DATASERVER_URL``; Tests und Profilkopien rufen nichts ab."""
    base = os.environ.get("PORTMAN_V10_DATASERVER_URL", "").strip().rstrip("/")
    return f"{base.removesuffix('/api/v1')}/api/v1/status" if base else None


def _parse(payload) -> tuple[dict[str, date], int]:
    """Letzter Kurstag je Quelle und Zahl auffälliger Kurse (V10-460); ältere Kursserver nennen nur den Zeitpunkt der letzten Datei."""
    found = {}
    for name in (*MAIN_SOURCES, *OTHER_SOURCES):
        entry = payload["providers"].get(name) or {}
        day = entry.get("latest_date") or entry.get("updated_at")
        if day:
            found[name] = date.fromisoformat(str(day)[:10])
    return found, int(payload.get("price_issues") or 0)


def fetch_status(url: str, opener=urlopen, timeout: float = 3.0) -> tuple[dict[str, date], int] | None:
    """None: Kursserver nicht erreichbar oder Antwort unbrauchbar."""
    with _LOCK:
        hit = _CACHE.get(url)
        if hit is not None and time.monotonic() - hit[0] < _TTL_SECONDS:
            return hit[1]
    try:
        with opener(url, timeout=timeout) as response:
            result = _parse(json.loads(response.read().decode("utf-8")))
    except (OSError, HTTPException, ValueError, AttributeError, TypeError, KeyError):
        result = None
    with _LOCK:
        _CACHE[url] = (time.monotonic(), result)
    return result


def _last_contact(folder: Path) -> date | None:
    try:
        return date.fromisoformat(json.loads((folder / CONTACT_NAME).read_text(encoding="utf-8"))["tag"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save_contact(folder: Path, day: date) -> None:
    target = folder / CONTACT_NAME
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps({"tag": day.isoformat()}), encoding="utf-8")
    os.replace(temporary, target)


def source_hints(folder: Path, as_of: date):
    """Ohne eingerichteten Kursserver keine Hinweise. Ein kurzer Ausfall ist ein Fehler dieser Prüfung, kein Hinweis."""
    url = _url()
    if url is None:
        return ()
    status, contact = fetch_status(url), _last_contact(folder)
    if status is not None:
        if contact != as_of:
            _save_contact(folder, as_of)
        return (*silent_source_hints(status[0], as_of), *price_issue_hints(status[1], as_of))
    if contact is None:            # noch nie erreicht: ab heute zählen
        _save_contact(folder, as_of)
        contact = as_of
    hints = unreachable_hints(contact, as_of)
    if not hints:
        raise OSError("Kursserver zurzeit nicht erreichbar")
    return hints
