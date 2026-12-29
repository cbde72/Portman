"""Rücknahmepreise von AriDeka CF aus dem offiziellen Deka-Preisexport."""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
NAV_FILE = DATA_DIR / "fonds_nav_prices.json"
ISIN = "DE0008474511"
INCEPTION = date(1962, 2, 5)
DEM_PER_EUR = Decimal("1.95583")
SOURCE = "DekaBank – offizieller Anteilpreis"
PROFILE_URL = f"https://www.deka.de/privatkunden-legacy/fondsprofil?fl=1&id={ISIN}"
EXPORT_URL = "https://www.deka.de/site/privatkunden_site/wertentwicklung/12843335/index.html"
USER_AGENT = "Mozilla/5.0"


class ExportLink(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.href = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a" and "price-data__csv-link" in values.get("class", "").split():
            self.href = values.get("href")


def fetch_csv(start: date, end: date) -> bytes:
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    opener.addheaders = [("User-Agent", USER_AGENT)]
    query = urllib.parse.urlencode({
        "assetcategory": 10, "isin": ISIN, "action": "exportcsvDownloadView",
        "exporttype": "preisentwicklung", "von": start.strftime("%d.%m.%Y"),
        "bis": end.strftime("%d.%m.%Y"),
    })
    with opener.open(f"{EXPORT_URL}?{query}", timeout=45) as response:
        parser = ExportLink()
        parser.feed(response.read().decode(response.headers.get_content_charset() or "iso-8859-1"))
    if not parser.href:
        raise ValueError("Deka-Preisexport enthält keinen CSV-Download.")
    download_url = urllib.parse.urljoin(EXPORT_URL, parser.href)
    parsed = urllib.parse.urlsplit(download_url)
    query_parts = urllib.parse.parse_qs(parsed.query)
    if (parsed.scheme != "https" or parsed.netloc != "www.deka.de"
            or query_parts.get("action") != ["exportcsvDownloadFile"]
            or not query_parts.get("csvFile", [""])[0].startswith(f"{ISIN}_Preisexport_")):
        raise ValueError("Unerwarteter Deka-Preisexport-Link.")
    with opener.open(download_url, timeout=60) as response:
        return response.read()


def parse_csv(payload: bytes, start: date, end: date) -> list[dict]:
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = payload.decode("iso-8859-1")
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    if not {"Datum", "Währung", "Anteilpreis"}.issubset(reader.fieldnames or []):
        raise ValueError("Deka-CSV hat unerwartete Spalten.")
    by_date = {}
    for item in reader:
        if not (item.get("Datum") or "").strip():
            continue
        day = datetime.strptime(item["Datum"].strip(), "%d.%m.%Y").date()
        if not start <= day <= end:
            raise ValueError(f"Deka-Preis außerhalb des angeforderten Zeitraums: {day}")
        currency = item["Währung"].strip()
        original = Decimal(item["Anteilpreis"].strip().replace(".", "").replace(",", "."))
        if not original.is_finite() or original <= 0 or currency not in {"EUR", "DEM"}:
            raise ValueError(f"Ungültiger Deka-Anteilpreis am {day}: {original} {currency}")
        price = original if currency == "EUR" else (original / DEM_PER_EUR).quantize(Decimal("0.00000001"))
        row = {
            "date": day.isoformat(), "close": float(price), "open": None, "high": None,
            "low": None, "volume": None, "adjusted_close": None, "source": SOURCE,
            "source_url": PROFILE_URL, "original_currency": currency, "original_close": float(original),
        }
        if currency == "DEM":
            row["dem_per_eur"] = float(DEM_PER_EUR)
        previous = by_date.get(day)
        if previous is not None and previous != row:
            raise ValueError(f"Widersprüchliche Anteilpreise für {day}")
        by_date[day] = row
    if not by_date:
        raise ValueError("Deka-CSV enthält keine Anteilpreise.")
    return [by_date[day] for day in sorted(by_date)]


def fetch_history(start: date, end: date) -> list[dict]:
    # Der Deka-Download kann bei sehr langen Zeiträumen mit HTTP 500 abbrechen.
    # Begrenzte Blöcke halten auch die historische Erstbefüllung zuverlässig.
    result = []
    current = start
    while current <= end:
        last = min(end, date(current.year + 9, 12, 31))
        for attempt in range(3):
            try:
                result.extend(parse_csv(fetch_csv(current, last), current, last))
                break
            except (urllib.error.URLError, TimeoutError):
                if attempt == 2:
                    raise
                time.sleep(2 * (attempt + 1))
        current = last + timedelta(days=1)
    return result


def update(path: Path, *, backfill: bool = False, today: date | None = None) -> dict:
    today = today or datetime.now(ZoneInfo("Europe/Berlin")).date()
    document = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"securities": []}
    securities = document.setdefault("securities", [])
    item = next((entry for entry in securities if entry["isin"] == ISIN), None)
    if item is None:
        item = {"isin": ISIN, "name": "AriDeka CF", "symbol": ISIN, "asset_type": "fund",
                "currency": "EUR", "provider": "fonds_nav", "status": "ok", "quotes": []}
        securities.append(item)
    existing = {row["date"]: row for row in item.get("quotes", [])}
    if backfill or not existing or min(existing) > INCEPTION.isoformat():
        start = INCEPTION
    else:
        start = max(INCEPTION, date.fromisoformat(max(existing)) - timedelta(days=14))
    rows = fetch_history(start, today)
    additions = sum(row["date"] not in existing for row in rows)
    # Der Originalexport der Fondsgesellschaft hat bei überlappenden Tagen Vorrang.
    existing.update((row["date"], row) for row in rows)
    item["quotes"] = sorted(existing.values(), key=lambda row: row["date"])
    item["status"] = "ok"
    document["provider"] = "Fonds-Rücknahmepreise"
    document["updated_at_utc"] = datetime.now(UTC).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(document, stream, ensure_ascii=False, separators=(",", ":"))
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return {"new": additions, "total": len(existing), "first": min(existing), "last": max(existing)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backfill", action="store_true", help="Gesamthistorie erneut von Deka abrufen")
    args = parser.parse_args()
    result = update(NAV_FILE, backfill=args.backfill)
    print(f"Fonds-NAV-Abruf abgeschlossen: {ISIN}, {result['new']} neue Kurse, "
          f"{result['total']} insgesamt ({result['first']} bis {result['last']}).", flush=True)


if __name__ == "__main__":
    main()
