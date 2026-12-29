"""Ergänzt Wertpapiere, die nicht mehr im Depotexport stehen (z. B. bereits verkaufte), in der Yahoo-Ausgangsdatei.

Die ISIN-Liste des Servers ist ``yahoo_initial_prices.json``; der Tagesabruf ergänzt nur Wertpapiere, die dort stehen.
Für die Rendite in Portman braucht es aber auch die Kursverläufe früher gehaltener Wertpapiere.

Aufruf je Wertpapier ``--add ISIN SYMBOL NAME``. Standardmäßig wird nur abgerufen und geprüft. Mit ``--apply`` wird
zuerst eine vollständige Sicherung der Kursdatei angelegt; danach werden die neuen Einträge angehängt. Eine ISIN,
die schon in der Datei steht, wird nie überschrieben. Der Server liest die Ausgangsdatei nur beim Start: danach
den Container neu starten.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from yahoo_initial_fetch import _fetch_history


DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", Path(__file__).resolve().parent / "data"))
PRICE_FILE = DATA_DIR / "yahoo_initial_prices.json"


def build_entry(isin: str, symbol: str, name: str, fetched_at: str, fetch=_fetch_history) -> dict[str, Any]:
    """Eintrag im Format von yahoo_initial_fetch; ohne Kurse bleibt der Status sichtbar statt eines leeren Erfolgs."""
    entry: dict[str, Any] = {
        "isin": isin, "name": name, "provider": "Yahoo Finance", "fetched_at_utc": fetched_at,
        "symbol": symbol, "exchange": None, "currency": None,
        "price_type": "Yahoo chart daily close; adjusted_close separat",
        "quotes": [], "events": {}, "status": "pending", "added_manually": True,
    }
    try:
        history = fetch(symbol)
        entry.update(history)
        entry["status"] = "ok" if history["quotes"] else "no_quotes_in_range"
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        entry["status"] = "error"
        entry["error"] = f"{type(error).__name__}: {error}"
    return entry


def merge(document: dict[str, Any], entries: list[dict[str, Any]]) -> list[str]:
    """Hängt neue Einträge an; vorhandene ISINs bleiben unverändert. Liefert die tatsächlich ergänzten ISINs."""
    known = {item.get("isin") for item in document.get("securities", [])}
    added = []
    for entry in entries:
        if entry["isin"] in known or entry["status"] != "ok":
            continue
        document.setdefault("securities", []).append(entry)
        known.add(entry["isin"])
        added.append(entry["isin"])
    return added


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--add", nargs=3, action="append", metavar=("ISIN", "SYMBOL", "NAME"), required=True,
                        help="Wertpapier ergänzen, z. B. --add DE000CBK1001 CBK.DE \"COMMERZBANK AG\"")
    parser.add_argument("--apply", action="store_true", help="Sicherung anlegen und die neuen Einträge speichern")
    args = parser.parse_args()

    document = json.loads(PRICE_FILE.read_text(encoding="utf-8"))
    known = {item.get("isin") for item in document.get("securities", [])}
    fetched_at = datetime.now(UTC).isoformat()
    entries = []
    for index, (isin, symbol, name) in enumerate(args.add):
        if isin in known:
            print(f"{isin}: bereits vorhanden, bleibt unverändert")
            continue
        entry = build_entry(isin, symbol, name, fetched_at)
        quotes = entry["quotes"]
        span = f"{quotes[0]['date']} bis {quotes[-1]['date']}" if quotes else "-"
        print(f"{isin} {symbol} ({entry.get('currency') or '?'}): {entry['status']}, {len(quotes)} Kurse, {span}"
              + (f" – {entry['error']}" if entry.get("error") else ""))
        entries.append(entry)
        if index < len(args.add) - 1:
            time.sleep(0.35)

    if not args.apply:
        print("Nur geprüft. Mit --apply speichern.")
        return
    if not any(entry["status"] == "ok" for entry in entries):
        print("Nichts zu speichern.")
        return
    backup = PRICE_FILE.with_name(f"{PRICE_FILE.stem}.vor-ergaenzung-{datetime.now(UTC):%Y%m%dT%H%M%SZ}{PRICE_FILE.suffix}")
    shutil.copy2(PRICE_FILE, backup)
    added = merge(document, entries)
    temp = PRICE_FILE.with_suffix(".json.tmp")
    temp.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(PRICE_FILE)
    print(f"Sicherung: {backup.name}")
    print(f"Ergänzt: {', '.join(added) or 'nichts'}. Danach den Container neu starten.")


if __name__ == "__main__":
    main()
