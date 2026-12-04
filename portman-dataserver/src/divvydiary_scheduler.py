"""Aktualisiert einen bereitgestellten DivvyDiary-iCalendar-Export."""

from __future__ import annotations

import os
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
OUTPUT = DATA_DIR / "divvydiary_calendar.ics"


def run() -> int:
    feed_url = os.environ.get("DIVVYDIARY_ICAL_URL", "").strip()
    if not feed_url:
        print("DivvyDiary wartet auf DIVVYDIARY_ICAL_URL oder einen manuell abgelegten Kalenderexport.", flush=True)
        return 0
    if feed_url.startswith("webcal://"):
        feed_url = "https://" + feed_url.removeprefix("webcal://")
    request = urllib.request.Request(feed_url, headers={"Accept": "text/calendar", "User-Agent": "PortmanNL/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            calendar_data = response.read()
    except urllib.error.HTTPError as error:
        # Feed URLs may contain private tokens. Do not print the URL or response body.
        print(f"DivvyDiary-Kalenderabruf fehlgeschlagen (HTTP {error.code}).", flush=True)
        return 1
    except OSError:
        print("DivvyDiary-Kalenderabruf fehlgeschlagen (Netzwerkfehler).", flush=True)
        return 1
    if b"BEGIN:VCALENDAR" not in calendar_data or b"END:VCALENDAR" not in calendar_data:
        print("DivvyDiary-Antwort ist keine vollständige iCalendar-Datei.", flush=True)
        return 1
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temp = OUTPUT.with_suffix(".ics.tmp")
    temp.write_bytes(calendar_data)
    temp.replace(OUTPUT)
    print(f"DivvyDiary-Kalender aktualisiert ({len(calendar_data)} Bytes).", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
