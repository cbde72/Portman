"""DivvyDiary-Wertpapierseiten (21.12.2026): Forward-Dividende, Zahlweise und Dividendentermine je ISIN.

Liest die öffentlichen Seiten https://divvydiary.com/en/x-stock-<ISIN> (robots.txt erlaubt den Abruf; die Seite
leitet unabhängig vom Namensteil auf das Wertpapier um) für die ISINs der Wertpapierliste des Datenservers und
speichert je ISIN die Angaben aus dem eingebetteten Seitenzustand (``window.__REACT_QUERY_STATE__``):
``dividendRate`` (Forward-Dividende je Stück und Jahr laut DivvyDiary), ``dividendCurrency``, ``dividendFrequency``
und die Dividenden ab 400 Tagen vor dem Abruf, je mit ``forecast`` (False = bestätigt/gezahlt). Beträge bleiben als
Dezimaltext erhalten (keine Gleitkommarundung). Abgerufen werden nur öffentliche Seiten; es werden keine Bestände oder
Mengen übermittelt. Höchstens ein Abruf alle ``REQUEST_DELAY_SECONDS``.
"""
from __future__ import annotations

import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
CATALOG = Path(os.environ.get("PORTMAN_SECURITY_CATALOG", DATA_DIR / "yahoo_initial_prices.json"))
OUTPUT = DATA_DIR / "divvydiary_symbols.json"
PAGE_URL = "https://divvydiary.com/en/x-stock-{isin}"
REQUEST_DELAY_SECONDS = 3.0
HISTORY_DAYS = 400
ISIN = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
_STATE = re.compile(r'window\.__REACT_QUERY_STATE__\s*=\s*JSON\.parse\(("(?:[^"\\]|\\.)*")\)')


class PageError(RuntimeError):
    """Seite ohne verwertbaren Wertpapierzustand."""


def parse_symbol_page(html: str, isin: str, today: date) -> dict[str, Any]:
    """Wertpapierangaben aus einer DivvyDiary-Seite; Beträge als Dezimaltext."""
    match = _STATE.search(html)
    if match is None:
        raise PageError("Seitenzustand fehlt")
    state = json.loads(json.loads(match.group(1)), parse_float=str, parse_int=str)
    symbol = None
    for query in state.get("queries", ()):
        key = query.get("queryKey") or []
        data = (query.get("state") or {}).get("data")
        if key and key[0] == "/symbols" and isinstance(data, dict) and str(data.get("isin", "")).upper() == isin:
            symbol = data
            break
    if symbol is None:
        raise PageError("Wertpapier nicht gefunden")
    since = (today - timedelta(days=HISTORY_DAYS)).isoformat()
    dividends = []
    for item in symbol.get("dividends") or ():
        pay_day = str(item.get("payDate") or "")
        if not pay_day or pay_day < since or item.get("amount") in (None, ""):
            continue
        dividends.append({"ex_date": item.get("exDate"), "pay_date": pay_day, "amount": str(item["amount"]),
                          "currency": item.get("currency"), "forecast": bool(item.get("forecast")),
                          "special": bool(item.get("special"))})
    dividends.sort(key=lambda item: (item["pay_date"], item["ex_date"] or ""))

    def text(name):
        value = symbol.get(name)
        return None if value in (None, "", "None") else str(value)
    return {"isin": isin, "name": text("name"), "security_type": text("securityType"),
            "dividend_rate": text("dividendRate"), "dividend_currency": text("dividendCurrency"),
            "dividend_frequency": text("dividendFrequency"), "dividends": dividends}


def _catalog_isins() -> list[str]:
    try:
        source = json.loads(CATALOG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    found = {str(item.get("isin") or "").upper() for item in source.get("securities", ()) if isinstance(item, dict)}
    return sorted(isin for isin in found if ISIN.match(isin))


def _tls_context() -> ssl.SSLContext:
    """Aktuelle CA-Liste aus certifi, falls installiert (veraltete Systemspeicher melden sonst „certificate has expired“);
    die Zertifikatsprüfung bleibt immer an."""
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def _fetch(isin: str) -> str:
    request = urllib.request.Request(PAGE_URL.format(isin=isin), headers={
        "User-Agent": "Mozilla/5.0 (compatible; Portman-Datenserver)", "Accept": "text/html"})
    with urllib.request.urlopen(request, timeout=45, context=_tls_context()) as response:
        return response.read().decode("utf-8", "replace")


def run() -> int:
    isins = _catalog_isins()
    if not isins:
        print(f"DivvyDiary-Wertpapierseiten: keine ISINs in {CATALOG.name}.", flush=True)
        return 0
    previous: dict[str, Any] = {}
    if OUTPUT.is_file():
        try:
            previous = json.loads(OUTPUT.read_text(encoding="utf-8")).get("securities", {})
        except ValueError:
            previous = {}
    today = date.today()
    securities: dict[str, Any] = {}
    ok = missing = failed = 0
    for index, isin in enumerate(isins):
        if index:
            time.sleep(REQUEST_DELAY_SECONDS)
        fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            entry = parse_symbol_page(_fetch(isin), isin, today)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                securities[isin] = {"isin": isin, "status": "not_found", "fetched_at": fetched_at}
                missing += 1
            else:
                securities[isin] = {**previous.get(isin, {"isin": isin}), "status": "error", "error": f"HTTP {error.code}"}
                failed += 1
            continue
        except PageError as error:
            if previous.get(isin, {}).get("dividends"):
                # War schon einmal lesbar: eher eine geänderte Seite als ein verschwundenes Wertpapier.
                securities[isin] = {**previous[isin], "error": str(error)}
                failed += 1
            else:
                securities[isin] = {"isin": isin, "status": "not_found", "fetched_at": fetched_at}
                missing += 1
            continue
        except (OSError, ValueError) as error:
            securities[isin] = {**previous.get(isin, {"isin": isin}), "status": "error", "error": type(error).__name__}
            failed += 1
            continue
        securities[isin] = {**entry, "status": "ok", "fetched_at": fetched_at}
        ok += 1
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temp = OUTPUT.with_suffix(".json.tmp")
    temp.write_text(json.dumps({"source": "divvydiary.com (öffentliche Wertpapierseiten)",
                                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                "securities": securities}, ensure_ascii=False, indent=1), encoding="utf-8")
    temp.replace(OUTPUT)
    print(f"DivvyDiary-Wertpapierseiten: {ok} gelesen, {missing} ohne Eintrag, {failed} fehlgeschlagen.", flush=True)
    return 1 if failed and not ok else 0


def load(isins: list[str] | None = None) -> dict[str, Any]:
    """Gespeicherter Stand für den Endpunkt; ohne ISINs alle."""
    if not OUTPUT.is_file():
        return {"source": None, "updated_at": None, "securities": []}
    data = json.loads(OUTPUT.read_text(encoding="utf-8"))
    wanted = {isin.upper() for isin in isins} if isins else None
    items = [item for isin, item in sorted(data.get("securities", {}).items()) if wanted is None or isin in wanted]
    return {"source": data.get("source"), "updated_at": data.get("updated_at"), "securities": items}


if __name__ == "__main__":
    raise SystemExit(run())
