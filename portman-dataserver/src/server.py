"""Kleiner, read-only Webserver für die lokal gespeicherten Yahoo-Kurse."""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
import re
import shutil
import statistics
import zipfile
from functools import lru_cache
from datetime import date, datetime, time as datetime_time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import holdings_scheduler
from holdings_scheduler import ishares_rows, xlsx_to_rows
from yahoo_live_quotes import refresh as refresh_yahoo_live_quotes
import api_budget
import backup_scheduler
import depot_securities
import earnings_scheduler
import economy_scheduler
import market_cap_store
import price_check
import yahoo_added
from status_log import configure_logging, send_gotify, status

from portfolio_config import config_section
from openfigi_service import OpenFigiService


ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("portman")
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
BERLIN_TZ = ZoneInfo("Europe/Berlin")
DEPOT_GONE = ("Der Datenserver speichert keinen Depotbestand mehr. Bitte Portman aktualisieren oder den Bestand mit "
              "POST /api/v1/holdings/combined mitschicken.")
FETCH_RUNS_FILE = DATA_DIR / "fetch_last_runs.json"
PREVIOUS_CLOSE_STATE_FILE = DATA_DIR / "previous_close_run.json"
YAHOO_PRICE_UNIT_FIXES = {isin: tuple(fix) for isin, fix in config_section("yahoo_price_unit_fixes", {}).items()}


def _correct_yahoo_price_units(isin: str, provider: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize Yahoo's 100x SPXS.L history discontinuity before 2014-01-02."""
    correction = YAHOO_PRICE_UNIT_FIXES.get(isin) if provider == "yahoo" else None
    if not correction:
        return rows
    before_date, factor = correction
    price_fields = ("open", "high", "low", "close", "adjusted_close")
    corrected = []
    for row in rows:
        if str(row.get("date") or "") >= before_date:
            corrected.append(row)
            continue
        adjusted = dict(row)
        for field in price_fields:
            value = adjusted.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                adjusted[field] = value * factor
        corrected.append(adjusted)
    return corrected


def _correct_yahoo_item(isin: str, provider: str, item: dict[str, Any]) -> dict[str, Any]:
    """Apply quote-unit corrections to the API view without changing stored history."""
    if provider != "yahoo" or isin not in YAHOO_PRICE_UNIT_FIXES:
        return item
    corrected = dict(item)
    corrected["quotes"] = _correct_yahoo_price_units(isin, provider, item.get("quotes", []))
    if isinstance(item.get("series"), dict):
        corrected["series"] = {key: _correct_yahoo_price_units(isin, provider, rows) if isinstance(rows, list) else rows for key, rows in item["series"].items()}
    return corrected


def _rebase_adjusted(quotes: dict[str, dict[str, Any]], reference: list[dict[str, Any]]) -> None:
    """Passt bereinigte Kurse der Grundhistorie an spätere Ausschüttungen und Splits an; Schlusskurse bleiben unverändert.

    ``reference``: heutige bereinigte Kurse der letzten Tage der Grundhistorie. Der Median schützt vor einem einzelnen
    abweichenden Tag. Wiederholtes Anwenden ändert nichts, weil gegen den schon umgerechneten Stand verglichen wird."""
    factors = []
    for row in reference:
        old = (quotes.get(row.get("date")) or {}).get("adjusted_close")
        new = row.get("adjusted_close")
        if isinstance(old, (int, float)) and isinstance(new, (int, float)) and old > 0 and new > 0:
            factors.append(new / old)
    if not factors:
        return
    factor = statistics.median(factors)
    if abs(factor - 1) < 1e-5:   # nur Rundung
        return
    until = max(row["date"] for row in reference if row.get("date"))
    for day, row in quotes.items():
        if day and day <= until and row.get("adjusted_close") is not None:
            row["adjusted_close"] *= factor


@lru_cache(maxsize=32768)
def _shared_date(value: str) -> str:
    """Teilt wiederkehrende Handelstage zwischen Kursreihen; Cache bleibt begrenzt."""
    return value


class _QuoteRecord:
    """CPython teilt Feldnamen zwischen gleich aufgebauten Kurs-Dictionaries."""


class _RateRecord:
    """Eigener Feldnamensatz für Wechselkurse."""


_QUOTE_FIELDS = frozenset({"date", "datetime", "open", "high", "low", "close", "adjusted_close", "volume"})
_RATE_FIELDS = frozenset({"date", "currency", "rate"})
_FETCH_LOCK = threading.Lock()
_YAHOO_LIVE_LOCK = threading.Lock()
_ADD_LOCK = threading.Lock()
_HOURLY_RUN: dict[str, Any] = {"running": False, "started_at": None, "finished_at": None, "next_at": None, "updated": 0, "errors": 0, "total": 0, "error_items": []}
_HOURLY_RUN_LOCK = threading.Lock()


def _compact_record(record: dict[str, Any]) -> dict[str, Any]:
    """Behält das JSON-Format bei und vermeidet mehrfach belegte Datumsstrings."""
    for key in ("date", "datetime"):
        value = record.get(key)
        if isinstance(value, str) and len(value) <= 32:
            record[key] = _shared_date(value)
    # Das Ergebnis bleibt ein echtes dict, einschließlich unveränderter JSON-Ausgabe.
    # Attribut-Dictionaries teilen ihre Schlüsselstruktur statt sie je Zeile zu halten.
    record_type = (_QuoteRecord if "close" in record and record.keys() <= _QUOTE_FIELDS else
                   _RateRecord if "rate" in record and record.keys() <= _RATE_FIELDS else None)
    if record_type is not None:
        compact = record_type()
        for key, value in record.items():
            setattr(compact, key, value)
        return compact.__dict__
    return record


def _load_market_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        return json.load(stream, object_hook=_compact_record)


def _latest_quote_date(item: dict[str, Any] | None) -> str | None:
    if not item:
        return None
    dates = (str(row.get("date") or row.get("datetime") or "")[:10]
             for row in item.get("quotes", []) if row.get("close") is not None)
    return max((day for day in dates if day), default=None)


def _freshest_daily_source(providers: dict[str, dict[str, Any]], isin: str, requested: str) -> tuple[str, str | None]:
    """Use a newer stored daily history if the requested source is behind."""
    if requested != "yahoo":
        return requested, None
    source_dates = {name: _latest_quote_date(rows.get(isin)) for name, rows in providers.items()}
    best = max(source_dates, key=lambda name: source_dates[name] or "")
    requested_date, best_date = source_dates.get(requested), source_dates.get(best)
    if best_date and (not requested_date or best_date > requested_date):
        return best, requested_date
    return requested, None


def _read_holdings_file(isin: str, snapshot: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    filename = snapshot.get("filename")
    if not filename or Path(filename).name != filename:
        raise FileNotFoundError(f"Ungültiger Positionsdateiname für {isin}")
    content = (DATA_DIR / "etf_holdings" / isin / filename).read_bytes()
    file_format = snapshot.get("format")
    if file_format == "csv":
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
        return reader.fieldnames or [], list(reader)
    if file_format == "xlsx":
        columns, matrix = xlsx_to_rows(content)
        rows = [dict(zip(columns, row[:len(columns)] + [""] * max(0, len(columns) - len(row)))) for row in matrix if row != columns and any(str(value).strip() for value in row)]
        return columns, rows
    if file_format == "json":
        payload = json.loads(content.decode("utf-8-sig"))
        _, columns, rows = ishares_rows(payload)
        return columns, rows
    raise ValueError(f"Nicht unterstütztes Positionsformat: {file_format}")


def _first_value(row: dict[str, Any], *keys: str) -> Any:
    return next((row[key] for key in keys if row.get(key) not in (None, "")), None)


def _holding_weight(row: dict[str, Any]) -> float | None:
    value = _first_value(row, "holdingPercent", "Weight %", "weightPercent", "weight_pct", "weight", "Weight")
    if value is None:
        return None
    try:
        number = float(str(value).strip().replace("%", "").replace(",", "."))
    except ValueError:
        return None
    return number if number == number and abs(number) < 1_000_000 else None


def classify_replication(value: Any) -> tuple[str, str]:
    """Map factsheet wording to a replication type and method without guessing missing detail."""
    raw = str(value or "").strip().lower()
    if not raw:
        return "—", "—"
    if any(term in raw for term in ("swap", "synthetic", "synthetisch", "indirect")):
        return "Synthetisch", "Swap-basiert" if "swap" in raw else "Synthetische Nachbildung"
    if any(term in raw for term in ("optimis", "optimized", "optimiert", "sampling", "sample")):
        return "Physisch", "Optimierte Auswahl (Sampling)"
    if any(term in raw for term in ("full replication", "fully replicated", "vollständig", "full physical")):
        return "Physisch", "Vollständige Replikation"
    if any(term in raw for term in ("physical", "physisch", "replicated", "replication", "repliz")):
        return "Physisch", "Physisch; Umfang im Factsheet nicht angegeben"
    return "—", str(value).strip()
DATA_FILE = DATA_DIR / "yahoo_initial_prices.json"
YAHOO_DAILY_UPDATES_FILE = DATA_DIR / "yahoo_daily_updates.json"
YAHOO_BITCOIN_FILE = DATA_DIR / "bitcoin_yahoo_prices.json"
YAHOO_ADDED_FILE = DATA_DIR / yahoo_added.FILE_NAME
ALPHA_VANTAGE_FILE = DATA_DIR / "alpha_vantage_prices.json"
EODHD_FILE = DATA_DIR / "eodhd_prices.json"
LEEWAY_FILE = DATA_DIR / "leeway_prices.json"
ECB_FILE = DATA_DIR / "ecb_fx_rates.json"
FINNHUB_FILE = DATA_DIR / "finnhub_prices.json"
SIFTING_FILE = DATA_DIR / "sifting_prices.json"
QUANDL_FILE = DATA_DIR / "quandl_prices.json"
DIVVYDIARY_FILE = DATA_DIR / "divvydiary_calendar.ics"
TIINGO_FILE = DATA_DIR / "tiingo_prices.json"
FONDS_NAV_FILE = DATA_DIR / "fonds_nav_prices.json"
YAHOO_LIVE_FILE = DATA_DIR / "yahoo_live_quotes.json"
TWELVE_DATA_FILE = DATA_DIR / "twelve_data_prices.json"
COINGECKO_FILE = DATA_DIR / "coingecko_prices.json"
FMP_FILE = DATA_DIR / "fmp_prices.json"
MARKETSTACK_FILE = DATA_DIR / "marketstack_prices.json"
SEC_FILE = DATA_DIR / "sec_fundamentals.json"
YAHOO_INDEX_CATALOG = DATA_DIR / "yahoo_index_list.json"  # bestandsbezogen, nicht im Repository
YAHOO_INDEX_FILE = DATA_DIR / "yahoo_index_prices.json"
WEB_DIR = ROOT / "web"
_YAHOO_INDEX_CACHE: dict[str, Any] | None = None
_YAHOO_INDEX_CACHE_MTIME: float | None = None
_YAHOO_INDEX_CACHE_LOCK = threading.Lock()
DEPOTSTAND_FILE = DATA_DIR / "depotstand.json"  # Altbestand mit Stückzahlen; wird beim Start aufgelöst


# Alle Seiten der Weboberfläche: Adresse -> Datei und Name in der gemeinsamen Navigation (ohne Namen: Unterseite, gehört zu …).
WEB_PAGES = {
    "/": ("index.html", "Kursverlauf"),
    "/kurse": ("quotes.html", "Kursübersicht"),
    "/dividends": ("dividends.html", "Dividenden"),
    "/factsheets": ("factsheets.html", "Factsheets"),
    "/factsheets/help": ("factsheets-help.html", None),
    "/holdings": ("holdings.html", "ETF-Positionen"),
    "/holdings/positions": ("holdings-positions.html", "ETF-Bestandteile"),
    "/holdings/combined": ("holdings-combined.html", "Kombinierte Bestände"),
    "/fundamentals": ("fundamentals.html", "Kennzahlen"),
    "/pruefung": ("check.html", "Prüfung"),
    "/wirtschaft": ("economy.html", "Termine & Zinsen"),
    "/howto": ("howto.html", "Datenquellen"),
    "/install": ("installation.html", "Installation"),
    "/api/v1/docs": ("api.html", "API"),
}
NAVIGATION_STYLE = """<style>
.pm-nav{display:flex;flex-wrap:wrap;gap:2px 4px;margin:0;padding:8px 18px;background:#fff;border-bottom:1px solid #e4eae5;font:14px/1.4 "Segoe UI",system-ui,sans-serif;white-space:normal}
.pm-nav a{display:inline-block;margin:0;padding:6px 10px;border-radius:8px;color:#4d5d54;font-size:14px;font-weight:400;text-decoration:none}
.pm-nav a:hover,.pm-nav a:focus-visible{background:#edf6f0;color:#18764b;text-decoration:none}
.pm-nav a[aria-current]{background:#e2f0e7;color:#125c3a;font-weight:650}
</style>"""


def web_page(path: str) -> bytes:
    """Seite mit der gemeinsamen Navigation direkt nach ``<body>``; die aktuelle Seite ist darin hervorgehoben."""
    name, label = WEB_PAGES[path]
    text = (WEB_DIR / name).read_text(encoding="utf-8")
    if text.count("<body>") != 1:
        raise ValueError(f"{name}: <body> fehlt oder ist mehrdeutig")
    current = path if label else path.rsplit("/", 1)[0]
    mark = ' aria-current="page"' if label else ' aria-current="true"'
    links = "".join(f'<a href="{target}"{mark if target == current else ""}>{title}</a>' for target, (_, title) in WEB_PAGES.items() if title)
    return text.replace("<body>", f'<body>{NAVIGATION_STYLE}<nav class="pm-nav" aria-label="Seiten">{links}</nav>').encode()


def _normalize_depotstand(rows: Any) -> list[dict[str, Any]]:
    """Prüft einen vollständigen Depotimport vor dem Ersetzen des bisherigen Stands."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("Die Datei enthält keine Depotpositionen.")
    aliases = {
        "isin": ("isin", "wertpapierkennnummer"), "name": ("name", "wertpapier", "bezeichnung", "security"),
        "ticker": ("ticker", "symbol"), "quantity": ("stückzahl", "stueckzahl", "stücke", "stuecke", "quantity", "shares", "bestand"),
        "price": ("kurs", "kurswert", "preis", "price", "quote"), "currency": ("währung", "waehrung", "currency"),
    }
    result: dict[str, dict[str, Any]] = {}
    for number, raw in enumerate(rows, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"Zeile {number}: Ungültiger Datensatz.")
        values = {str(key).strip().casefold(): value for key, value in raw.items()}
        row = {field: next((values[a] for a in names if values.get(a) not in (None, "")), None) for field, names in aliases.items()}
        isin = re.sub(r"\s+", "", str(row["isin"] or "")).upper()
        ticker = str(row["ticker"] or "").strip().upper()
        if not isin and not ticker:
            raise ValueError(f"Zeile {number}: ISIN oder Ticker fehlt.")
        try:
            def number_value(value: Any) -> float:
                text = str(value or "").strip().replace(" ", "")
                if "," in text:
                    text = text.replace(".", "").replace(",", ".")
                return float(text)
            quantity, price = number_value(row["quantity"]), number_value(row["price"])
        except ValueError:
            raise ValueError(f"Zeile {number}: Stückzahl und Kurs müssen Zahlen sein.") from None
        if not (0 < quantity < 1e15 and 0 <= price < 1e15):
            raise ValueError(f"Zeile {number}: Stückzahl muss positiv und Kurs nichtnegativ sein.")
        key = f"isin:{isin}" if isin else f"ticker:{ticker}"
        if key in result:
            raise ValueError(f"Zeile {number}: Wertpapier {isin or ticker} ist doppelt vorhanden.")
        result[key] = {"isin": isin or None, "ticker": ticker or None, "name": str(row["name"] or ticker or isin).strip(),
                       "quantity": quantity, "price": price, "market_value": quantity * price, "is_fund": values.get("is_fund") is True,
                       "currency": str(row["currency"] or "EUR").strip().upper()}
    return list(result.values())


def migrate_depotstand() -> None:
    """Früher gespeicherten Depotstand auf die Wertpapierliste ohne Stückzahlen und Werte verkürzen."""
    if not DEPOTSTAND_FILE.is_file():
        return
    try:
        rows = json.loads(DEPOTSTAND_FILE.read_text(encoding="utf-8"))["rows"]
        depot_securities.remember(DATA_DIR, rows)
        DEPOTSTAND_FILE.unlink()
        LOG.info("Gespeicherter Depotstand entfernt; nur die Wertpapierliste bleibt erhalten.")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        LOG.warning("Alter Depotstand konnte nicht aufgelöst werden: %s", type(error).__name__)


def load_yahoo_indices() -> tuple[dict[str, Any], dict[str, Any]]:
    """Lädt Katalog und kleine Indexmetadaten; Historien werden einzeln gelesen."""
    global _YAHOO_INDEX_CACHE, _YAHOO_INDEX_CACHE_MTIME
    catalog = json.loads(YAHOO_INDEX_CATALOG.read_text(encoding="utf-8"))
    try:
        mtime = YAHOO_INDEX_FILE.stat().st_mtime
    except OSError:
        return catalog, {"indices": {}}
    with _YAHOO_INDEX_CACHE_LOCK:
        if _YAHOO_INDEX_CACHE is None or _YAHOO_INDEX_CACHE_MTIME != mtime:
            _YAHOO_INDEX_CACHE = json.loads(YAHOO_INDEX_FILE.read_text(encoding="utf-8"))
            _YAHOO_INDEX_CACHE_MTIME = mtime
        return catalog, _YAHOO_INDEX_CACHE


def _by_isin(data: dict[str, Any]) -> dict[str, Any]:
    """Wertpapiere einer Anbieterdatei; Papiere, die dort nur falsch zugeordnet sein können, entfallen."""
    return {item["isin"]: item for item in data.get("securities", []) if not depot_securities.without_price(item["isin"])}


def load_yahoo_data() -> dict[str, Any]:
    if not DATA_FILE.is_file():
        raise FileNotFoundError(
            f"Kursdatei fehlt: {DATA_FILE}. Zuerst python src/yahoo_initial_fetch.py ausführen."
        )
    return _by_isin(_load_market_json(DATA_FILE))


def load_yahoo_bitcoin_data() -> dict[str, Any]:
    if not YAHOO_BITCOIN_FILE.is_file():
        return {}
    data = _load_market_json(YAHOO_BITCOIN_FILE)
    return {item["isin"]: item for item in data.get("securities", []) if item.get("isin")}


def load_alpha_data() -> dict[str, Any]:
    if not ALPHA_VANTAGE_FILE.is_file():
        return {}
    return _by_isin(_load_market_json(ALPHA_VANTAGE_FILE))


def load_eodhd_data() -> dict[str, Any]:
    if not EODHD_FILE.is_file():
        return {}
    return _by_isin(_load_market_json(EODHD_FILE))


def load_eodhd_news() -> list[dict[str, Any]]:
    if not EODHD_FILE.is_file():
        return []
    with EODHD_FILE.open(encoding="utf-8") as stream:
        return json.load(stream).get("news", [])


def load_provider_data(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return _by_isin(_load_market_json(path))


class DataStore:
    """Hält die Kursdateien im Speicher und lädt Änderungen neu."""

    def __init__(self) -> None:
        self.yahoo = load_yahoo_data()
        self.yahoo.update(load_yahoo_bitcoin_data())
        self.yahoo_bitcoin_mtime = self._mtime(YAHOO_BITCOIN_FILE)
        self.yahoo_added_mtime = None
        self._merge_added()
        self.yahoo_live_mtime = None
        self.yahoo_live_quotes = {}
        self.yahoo_daily_mtime = None
        self._merge_yahoo_daily_updates()
        self.alpha_vantage = load_alpha_data()
        self.alpha_mtime = self._mtime(ALPHA_VANTAGE_FILE)
        eodhd = _load_market_json(EODHD_FILE) if EODHD_FILE.is_file() else {}
        self.eodhd = _by_isin(eodhd)
        self.eodhd_news = eodhd.get("news", [])
        self.eodhd_mtime = self._mtime(EODHD_FILE)
        self.leeway = load_provider_data(LEEWAY_FILE)
        self.leeway_mtime = self._mtime(LEEWAY_FILE)
        self.ecb_mtime = self._mtime(ECB_FILE)
        self.ecb = self._load_ecb()
        self.finnhub = load_provider_data(FINNHUB_FILE)
        self.finnhub_mtime = self._mtime(FINNHUB_FILE)
        self.sifting = load_provider_data(SIFTING_FILE)
        self.sifting_mtime = self._mtime(SIFTING_FILE)
        self.quandl = load_provider_data(QUANDL_FILE)
        self.quandl_mtime = self._mtime(QUANDL_FILE)
        self.divvydiary_mtime = self._mtime(DIVVYDIARY_FILE)
        self.divvydiary = self._load_divvydiary()
        self.tiingo = load_provider_data(TIINGO_FILE)
        self.tiingo_mtime = self._mtime(TIINGO_FILE)
        self.twelve_data = load_provider_data(TWELVE_DATA_FILE)
        self.twelve_data_mtime = self._mtime(TWELVE_DATA_FILE)
        self.coingecko = load_provider_data(COINGECKO_FILE)
        self.coingecko_mtime = self._mtime(COINGECKO_FILE)
        self.fmp = load_provider_data(FMP_FILE)
        self.fmp_mtime = self._mtime(FMP_FILE)
        self.marketstack = load_provider_data(MARKETSTACK_FILE)
        self.marketstack_mtime = self._mtime(MARKETSTACK_FILE)
        self.fonds_nav = load_provider_data(FONDS_NAV_FILE)
        self.fonds_nav_mtime = self._mtime(FONDS_NAV_FILE)
        self.sec = load_provider_data(SEC_FILE)
        self.sec_mtime = self._mtime(SEC_FILE)
        self.lock = threading.RLock()

    @staticmethod
    def _load_divvydiary() -> list[dict[str, Any]]:
        if not DIVVYDIARY_FILE.is_file():
            return []
        events: list[dict[str, Any]] = []
        current: dict[str, str] | None = None
        for line in DIVVYDIARY_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line == "BEGIN:VEVENT":
                current = {}
            elif line == "END:VEVENT" and current is not None:
                event = {
                    "date": current.get("DTSTART", "")[:10].replace("-", ""),
                    "summary": current.get("SUMMARY", ""),
                    "description": current.get("DESCRIPTION", ""),
                    "uid": current.get("UID", ""),
                }
                if event["date"]:
                    event["date"] = f"{event['date'][:4]}-{event['date'][4:6]}-{event['date'][6:8]}"
                    events.append(event)
                current = None
            elif current is not None and ":" in line and not line.startswith((" ", "\t")):
                key, value = line.split(":", 1)
                key = key.split(";", 1)[0]
                if key in {"DTSTART", "SUMMARY", "DESCRIPTION", "UID"}:
                    current[key] = value.replace("\\n", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")
        unique = {event["uid"] or f"{event['date']}|{event['summary']}": event for event in events}
        return sorted(unique.values(), key=lambda event: event["date"])

    @staticmethod
    def _load_ecb() -> list[dict[str, Any]]:
        if not ECB_FILE.is_file():
            return []
        return _load_market_json(ECB_FILE).get("rates", [])

    @staticmethod
    def _mtime(path: Path) -> int | None:
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return None

    def _merge_added(self) -> bool:
        """Selbsttätig aufgenommene Wertpapiere; vorhandene Kursreihen werden nie ersetzt. Liefert, ob neue dazukamen."""
        mtime = self._mtime(YAHOO_ADDED_FILE)
        if mtime == self.yahoo_added_mtime:
            return False
        new = {isin: item for isin, item in load_provider_data(YAHOO_ADDED_FILE).items() if isin not in self.yahoo}
        self.yahoo.update(new)
        self.yahoo_added_mtime = mtime
        return bool(new)

    def _merge_yahoo_daily_updates(self) -> None:
        """Hängt fehlende Tage aus dem kleinen Yahoo-Overlay an die Basis-Historie an."""
        if not YAHOO_DAILY_UPDATES_FILE.is_file():
            self.yahoo_daily_mtime = self._mtime(YAHOO_DAILY_UPDATES_FILE)
            return
        document = json.loads(YAHOO_DAILY_UPDATES_FILE.read_text(encoding="utf-8"))
        for update in document.get("securities", []):
            item = self.yahoo.get(update.get("isin"))
            if not item:
                continue
            existing = {row.get("date"): row for row in item.get("quotes", [])}
            for row in update.get("quotes", []):
                previous = existing.get(row.get("date"))
                if previous is None or (previous.get("source") == "yahoo_previous_close" and row.get("source") != "yahoo_previous_close"):
                    existing[row.get("date")] = row
                elif row.get("adjusted_close") is not None and previous.get("adjusted_close") is not None:
                    previous["adjusted_close"] = row["adjusted_close"]
            _rebase_adjusted(existing, update.get("reference") or [])
            item["quotes"] = sorted(existing.values(), key=lambda row: row.get("date", ""))
        self.yahoo_daily_mtime = self._mtime(YAHOO_DAILY_UPDATES_FILE)

    def get(self) -> dict[str, dict[str, Any]]:
        with self.lock:
            current_mtime = self._mtime(YAHOO_BITCOIN_FILE)
            if current_mtime != self.yahoo_bitcoin_mtime:
                for symbol in ("BTC-USD", "BTC-EUR"):  # Bitcoin-Paare aus bitcoin_yahoo_prices.json neu laden
                    self.yahoo.pop(symbol, None)
                self.yahoo.update(load_yahoo_bitcoin_data())
                self.yahoo_bitcoin_mtime = current_mtime
            added = self._merge_added()
            current_mtime = self._mtime(YAHOO_DAILY_UPDATES_FILE)
            if added or current_mtime != self.yahoo_daily_mtime:
                self._merge_yahoo_daily_updates()
            if added and os.environ.get("PORTMAN_SECURITY_CATALOG"):
                write_catalog(self.yahoo)   # damit auch die übrigen Anbieter die neuen Papiere abrufen
            current_mtime = self._mtime(YAHOO_LIVE_FILE)
            if current_mtime != self.yahoo_live_mtime:
                self.yahoo_live_quotes = json.loads(YAHOO_LIVE_FILE.read_text(encoding="utf-8")).get("data", {}) if YAHOO_LIVE_FILE.is_file() else {}
                self.yahoo_live_mtime = current_mtime
            for isin, quote in self.yahoo_live_quotes.items():
                item = self.yahoo.get(isin)
                if item and quote.get("symbol") == item.get("symbol") and quote.get("timestamp", 0) >= (item.get("live_quote") or {}).get("timestamp", 0):
                    item["live_quote"] = quote
            current_mtime = self._mtime(ALPHA_VANTAGE_FILE)
            if current_mtime != self.alpha_mtime:
                self.alpha_vantage = load_alpha_data()
                self.alpha_mtime = current_mtime
            current_mtime = self._mtime(EODHD_FILE)
            if current_mtime != self.eodhd_mtime:
                eodhd = _load_market_json(EODHD_FILE) if EODHD_FILE.is_file() else {}
                self.eodhd = _by_isin(eodhd)
                self.eodhd_news = eodhd.get("news", [])
                self.eodhd_mtime = current_mtime
            current_mtime = self._mtime(LEEWAY_FILE)
            if current_mtime != self.leeway_mtime:
                self.leeway = load_provider_data(LEEWAY_FILE)
                self.leeway_mtime = current_mtime
            current_mtime = self._mtime(ECB_FILE)
            if current_mtime != self.ecb_mtime:
                self.ecb = self._load_ecb()
                self.ecb_mtime = current_mtime
            for name, file_path in (
                ("finnhub", FINNHUB_FILE), ("sifting", SIFTING_FILE), ("quandl", QUANDL_FILE),
                ("tiingo", TIINGO_FILE), ("twelve_data", TWELVE_DATA_FILE), ("fmp", FMP_FILE),
                ("coingecko", COINGECKO_FILE), ("marketstack", MARKETSTACK_FILE), ("sec", SEC_FILE),
                ("fonds_nav", FONDS_NAV_FILE),
            ):
                current_mtime = self._mtime(file_path)
                if current_mtime != getattr(self, f"{name}_mtime"):
                    setattr(self, name, load_provider_data(file_path))
                    setattr(self, f"{name}_mtime", current_mtime)
            current_mtime = self._mtime(DIVVYDIARY_FILE)
            if current_mtime != self.divvydiary_mtime:
                self.divvydiary = self._load_divvydiary()
                self.divvydiary_mtime = current_mtime
            return {
                "yahoo": self.yahoo,
                "alpha_vantage": self.alpha_vantage,
                "eodhd": self.eodhd,
                "leeway": self.leeway,
                "finnhub": self.finnhub,
                "sifting": self.sifting,
                "quandl": self.quandl,
                "tiingo": self.tiingo,
                "twelve_data": self.twelve_data,
                "coingecko": self.coingecko,
                "fmp": self.fmp,
                "marketstack": self.marketstack,
                "sec": self.sec,
                "fonds_nav": self.fonds_nav,
            }


def write_catalog(yahoo: dict[str, dict[str, Any]]) -> Path:
    """Stammdaten für die Anbieterabrufe, ohne die große Kurshistorie."""
    catalog = DATA_DIR / "fetcher_security_catalog.json"
    temporary = catalog.with_suffix(".json.tmp")
    securities = [{key: value for key, value in item.items() if key not in {"quotes", "intraday_quotes", "events", "series"}} for item in yahoo.values()]
    temporary.write_text(json.dumps({"securities": securities}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(catalog)
    return catalog


# Zugang je Quelle: Name der Umgebungsvariable und, was ohne ihn oder trotz seiner fehlt.
PROVIDER_ACCESS = {
    "alpha_vantage": "ALPHA_VANTAGE_API_KEY", "eodhd": "EODHD_API_KEY", "leeway": "LEEWAY_API_KEY", "finnhub": "FINNHUB_API_KEY",
    "sifting": "SIFTING_API_KEY", "quandl": "NASDAQ_DATA_LINK_API_KEY", "divvydiary": "DIVVYDIARY_ICAL_URL", "tiingo": "TIINGO_API_KEY",
    "twelve_data": "TWELVE_DATA_API_KEY", "coingecko": "COINGECKO_API_KEY", "fmp": "FMP_API_KEY", "marketstack": "MARKETSTACK_API_KEY",
}


def provider_state(name: str) -> dict[str, Any]:
    """Ob ein Zugang eingerichtet ist und warum eine Quelle dauerhaft leer bleibt; der Zugang selbst wird nie ausgegeben."""
    variable = PROVIDER_ACCESS.get(name)
    configured = variable is None or bool(os.environ.get(variable))
    note = None
    if not configured:
        note = ("Kein Kalenderlink eingerichtet; Dividendentermine kommen von den öffentlichen Wertpapierseiten." if name == "divvydiary"
                else "Kein Zugangsschlüssel eingerichtet.")
    elif name == "finnhub":
        note = "Der kostenlose Zugang liefert keine Tageskurse, nur aktuelle Kurse für US-Aktien."
    elif name == "quandl" and not (DATA_DIR / "nasdaq_dataset_map.json").is_file():
        note = "Zuordnung nasdaq_dataset_map.json fehlt; ohne sie wird nichts abgerufen."
    return {"configured": configured, "note": note}


_QUALITY_LOCK = threading.Lock()
_QUALITY: tuple[float, Any] = (0.0, None)
QUALITY_SECONDS = 600


def quality(store) -> dict[str, Any]:
    """Quellenvergleich, höchstens alle zehn Minuten neu berechnet."""
    global _QUALITY
    with _QUALITY_LOCK:
        stamp, result = _QUALITY
        if result is None or time.monotonic() - stamp > QUALITY_SECONDS:
            providers = store.get()
            view = {**providers, "yahoo": {isin: _correct_yahoo_item(isin, "yahoo", item) for isin, item in providers.get("yahoo", {}).items()}}
            result = price_check.check(view, store.ecb, datetime.now(BERLIN_TZ).date())
            _QUALITY = (time.monotonic(), result)
        return result


def price_issues(store) -> int | None:
    """Zahl für die Statusseite; ein Fehler im Vergleich darf die Statusabfrage (auch der Aktualisierung) nicht stören."""
    try:
        return quality(store)["affecting_portman"]
    except Exception:  # noqa: BLE001
        LOG.exception("Quellenvergleich fehlgeschlagen")
        return None


def load_last_runs() -> dict[str, float]:
    """Letzte abgeschlossene Läufe als Unixzeit; Angaben aus der Zukunft gelten nicht."""
    try:
        stored = json.loads(FETCH_RUNS_FILE.read_text(encoding="utf-8"))
        now = time.time()
        return {str(name): float(stamp) for name, stamp in stored.items() if float(stamp) <= now}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def save_last_run(provider: str, stamp: float) -> None:
    runs = {**load_last_runs(), provider: stamp}
    try:
        FETCH_RUNS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = FETCH_RUNS_FILE.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(runs, ensure_ascii=False), encoding="utf-8")
        temporary.replace(FETCH_RUNS_FILE)
    except OSError as error:
        status(logging.WARNING, f"Zeitpunkt des Abrufs konnte nicht gespeichert werden ({type(error).__name__}).")


FETCH_TIMEOUT_SECONDS = 3 * 3600  # längster erlaubter Einzelabruf; danach wird der Prozess beendet
RETRY_SECONDS = 15 * 60


def run_fetch_process(command: list[str], on_line, timeout: float | None = None) -> tuple[int, bool]:
    """Startet einen Abruf und meldet jede Ausgabezeile; liefert Rückgabewert und ob die Zeitgrenze griff."""
    timed_out = threading.Event()
    with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace", bufsize=1) as process:
        def stop() -> None:
            timed_out.set()
            process.kill()

        watchdog = threading.Timer(FETCH_TIMEOUT_SECONDS if timeout is None else timeout, stop)
        watchdog.daemon = True
        watchdog.start()
        try:
            assert process.stdout is not None
            for line in process.stdout:
                on_line(line.rstrip())
            return process.wait(), timed_out.is_set()
        except BaseException:
            process.kill()
            raise
        finally:
            watchdog.cancel()


def run_forever(name: str, step) -> None:
    """Führt ``step`` dauerhaft aus; ein unerwarteter Fehler beendet den Hintergrunddienst nicht.

    ``step`` liefert die Wartezeit bis zum nächsten Durchlauf in Sekunden."""
    while True:
        try:
            delay = step()
        except Exception as error:  # noqa: BLE001 - der Dienst muss weiterlaufen
            LOG.exception("%s: unerwarteter Fehler", name)
            status(logging.ERROR, f"{name}: unerwarteter Fehler ({type(error).__name__}); neuer Versuch in 15 Minuten.")
            delay = RETRY_SECONDS
        time.sleep(max(1.0, delay))


def start_fetcher(interval_hours: float) -> None:
    providers = (
        ("Fonds-Rücknahmepreise", "fonds_nav_scheduler.py", None),
        ("Yahoo Finance täglich", "yahoo_daily_scheduler.py", None),
        ("Yahoo Bitcoin", "yahoo_bitcoin_scheduler.py", None),
        ("Twelve Data", "marketdata_scheduler.py", "TWELVE_DATA_API_KEY", "twelve_data"),
        ("CoinGecko Bitcoin", "coingecko_bitcoin_scheduler.py", "COINGECKO_API_KEY"),
        ("Alpha Vantage", "alpha_scheduler.py", "ALPHA_VANTAGE_API_KEY"),
        ("EODHD", "eodhd_scheduler.py", "EODHD_API_KEY"),
        ("Leeway", "leeway_scheduler.py", "LEEWAY_API_KEY"),
        ("EZB", "ecb_fetch.py", None),
        ("Finnhub", "finnhub_scheduler.py", "FINNHUB_API_KEY"),
        ("Sifting", "sifting_scheduler.py", "SIFTING_API_KEY"),
        ("Nasdaq Data Link", "quandl_scheduler.py", "NASDAQ_DATA_LINK_API_KEY"),
        ("DivvyDiary", "divvydiary_scheduler.py", "DIVVYDIARY_ICAL_URL"),
        ("DivvyDiary Wertpapierseiten", "divvydiary_symbols_scheduler.py", None),
        ("Tiingo", "marketdata_scheduler.py", "TIINGO_API_KEY", "tiingo"),
        ("Financial Modeling Prep", "marketdata_scheduler.py", "FMP_API_KEY", "fmp"),
        ("Marketstack", "marketdata_scheduler.py", "MARKETSTACK_API_KEY", "marketstack"),
        ("SEC EDGAR", "sec_scheduler.py", "SEC_USER_AGENT"),
        ("Fundamentalkennzahlen", "fundamentals_scheduler.py", None),
        ("Kennzahlen", "key_figures_scheduler.py", None),
        ("ETF-Positionslisten", "holdings_scheduler.py", None),
        ("Marktkapitalisierungen", "market_cap_scheduler.py", None),
        ("Neue Wertpapiere", "yahoo_added.py", None),
        ("Wirtschaftsdaten", "economy_scheduler.py", None),
        ("Quartalstermine", "earnings_scheduler.py", None),
        ("Sicherung", "backup_scheduler.py", None),
    )
    provider_intervals = {
        "Yahoo Finance täglich": 2.0,
        "Yahoo Bitcoin": 2.0,
        # Basic-Tarif: maximal 800 API-Credits/Tag und 8 Credits/Minute.
        # Bei etwa 50 Wertpapieren bleiben zwölf Läufe plus Tageswerte unter 800 Credits/Tag.
        "Twelve Data": 2.0,
        # CoinGecko Demo: 10.000 API-Aufrufe pro Monat; zwei Aufrufe je Lauf.
        "CoinGecko Bitcoin": 4.0,
        # Nach erfolgreichem Tages-Snapshot werden weitere Prüfungen desselben Tages übersprungen.
        "Marktkapitalisierungen": 2.0,
        "Fonds-Rücknahmepreise": 24.0,
        # Je Wertpapier zwei Yahoo-Abrufe alle sieben Tage; Risiko und Entwicklung täglich aus gespeicherten Kursen.
        "Kennzahlen": 24.0,
        # Öffentliche Seiten, je ISIN ein Abruf mit 3 s Abstand: einmal am Tag genügt (Termine ändern sich selten).
        "DivvyDiary Wertpapierseiten": 24.0,
        # Meist ohne Internetabruf: Nur unbekannte ISINs werden gesucht, eine erfolglose Suche ruht 30 Tage.
        "Neue Wertpapiere": 2.0,
        "Wirtschaftsdaten": 24.0,
        "Quartalstermine": 24.0,
        "Sicherung": 24.0,
    }

    # Nach einem Neustart nur nachholen, was wirklich fällig ist.
    last_run = {name: time.monotonic() - (time.time() - stamp) for name, stamp in load_last_runs().items()}

    def run_round() -> float:
        cycle_started = time.monotonic()
        completed = failed = 0
        waiting: list[str] = []
        status(logging.INFO, "Anbieter-Abrufrunde gestartet; Fetcher laufen nacheinander, um RAM-Spitzen zu vermeiden.")
        for provider, script_name, env_name, *script_args in providers:
            provider_interval = provider_intervals.get(provider, interval_hours)
            now = time.monotonic()
            previous_run = last_run.get(provider)
            if previous_run is not None and now - previous_run < provider_interval * 3600:
                continue
            if provider == "Marktkapitalisierungen" and market_cap_store.completed(
                    DATA_DIR / market_cap_store.FILE_NAME, datetime.now(BERLIN_TZ).date().isoformat()):
                last_run[provider] = now
                continue
            if env_name and not os.environ.get(env_name):
                waiting.append(provider)
                status(logging.WARNING, f"{provider}: Abruf übersprungen; Umgebungsvariable {env_name} fehlt.")
                last_run[provider] = time.monotonic()
                continue

            status(logging.INFO, f"{provider}: Abruf gestartet.")
            started = time.monotonic()
            started_at = time.time()
            last_run[provider] = started
            try:
                provider_result = None

                def on_line(line: str, provider: str = provider) -> None:
                    nonlocal provider_result
                    if not line:
                        return
                    status(logging.INFO, f"[{provider}] {line}")
                    if line.startswith("YAHOO_DAILY_RESULT "):
                        provider_result = line.removeprefix("YAHOO_DAILY_RESULT ")
                    elif any(marker in line.casefold() for marker in (
                        "zyklus beendet", "-zyklus:", "abruf beendet", "abruf abgeschlossen",
                        "positionsabruf beendet", "kalender aktualisiert", "wechselkurszeilen aktualisiert",
                        "kennzahlabfrage", "ergebnis:", "tagesbudget", "kontingent", "wartet auf",
                        "stoppt wegen limit", "keine überfällige",
                    )):
                        provider_result = line

                with _FETCH_LOCK:
                    return_code, timed_out = run_fetch_process(
                        [sys.executable, str(ROOT / script_name), *script_args], on_line)
                duration = time.monotonic() - started
                save_last_run(provider, started_at)
                if return_code == 0:
                    completed += 1
                    if provider == "Yahoo Finance täglich" and provider_result:
                        fields = dict(part.split("=", 1) for part in provider_result.split() if "=" in part)
                        message = (f"Yahoo Finance: {fields.get('new_quotes', '0')} neue Tageskurse für "
                                   f"{fields.get('securities_updated', '0')} Wertpapiere; "
                                   f"{fields.get('unchanged', '0')} unverändert, {fields.get('errors', '0')} Fehler.")
                    elif provider_result:
                        message = f"{provider}: {provider_result}"
                    else:
                        message = f"{provider}: Update erfolgreich ({duration:.0f} s)."
                    status(
                        logging.INFO,
                        message,
                        notify_title="Portman: Yahoo-Kurse aktualisiert" if provider == "Yahoo Finance täglich" else f"Portman: {provider}-Abruf abgeschlossen",
                        priority=2,
                    )
                else:
                    failed += 1
                    status(
                        logging.ERROR,
                        f"{provider}: Abruf fehlgeschlagen nach {duration:.0f} Sekunden ({'Zeitgrenze überschritten' if timed_out else f'Exit {return_code}'}).",
                        notify_title="Portman: Abruffehler",
                        priority=8,
                    )
            except Exception as error:  # noqa: BLE001 - ein Anbieter darf die übrigen nicht aufhalten
                failed += 1
                status(
                    logging.ERROR,
                    f"{provider}: Abruf abgebrochen ({type(error).__name__}: {error}).",
                    notify_title="Portman: Abruffehler",
                    priority=8,
                )

        duration = time.monotonic() - cycle_started
        summary = (
            f"Abrufrunde beendet: {completed} erfolgreich, {failed} fehlgeschlagen, "
            f"{len(waiting)} ohne Zugangsdaten; Laufzeit {duration:.0f} Sekunden."
        )
        status(logging.INFO if failed == 0 else logging.WARNING, summary)
        if waiting:
            send_gotify(
                "Portman: Anbieter warten auf Zugangsdaten",
                "Noch nicht konfiguriert: " + ", ".join(waiting),
                priority=5,
            )
        scheduled_runs = [last_run.get(provider, time.monotonic()) + provider_intervals.get(provider, interval_hours) * 3600
                          for provider, *_ in providers]
        return min(scheduled_runs) - time.monotonic()

    threading.Thread(target=run_forever, args=("Anbieter-Abrufrunde", run_round), name="provider-fetcher", daemon=True).start()


def start_previous_close_scheduler() -> None:
    """Aktualisiert jeden Morgen um 06:00 Europe/Berlin fehlende Yahoo-Schlusskurse."""
    def step() -> float:
        now = datetime.now(BERLIN_TZ)
        run_at = datetime.combine(now.date(), datetime_time(6, 0), tzinfo=BERLIN_TZ)
        if now >= run_at:
            try:
                state = json.loads(PREVIOUS_CLOSE_STATE_FILE.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                state = {}
            if not isinstance(state, dict):
                state = {}
            already_ran = state.get("scheduled_date") == now.date().isoformat() and state.get("success") is True
            if not already_ran:
                status(logging.INFO, "06-Uhr-Lauf: Yahoo-Schlusskurse werden auf fehlende Vortagswerte geprüft.")
                started_at = datetime.now(BERLIN_TZ).isoformat()
                try:
                    with _FETCH_LOCK:
                        result = subprocess.run(
                            [sys.executable, str(ROOT / "yahoo_daily_scheduler.py")],
                            cwd=ROOT, capture_output=True, text=True, errors="replace", check=False,
                            timeout=FETCH_TIMEOUT_SECONDS,
                        )
                    output = (result.stdout or "").strip()
                    if output:
                        status(logging.INFO, output[-4000:])
                    success = result.returncode == 0
                    report = {
                        "scheduled_date": now.date().isoformat(), "started_at": started_at,
                        "finished_at": datetime.now(BERLIN_TZ).isoformat(), "success": success,
                        "exit_code": result.returncode,
                    }
                    PREVIOUS_CLOSE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
                    temp = PREVIOUS_CLOSE_STATE_FILE.with_suffix(".json.tmp")
                    temp.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
                    temp.replace(PREVIOUS_CLOSE_STATE_FILE)
                    status(logging.INFO if success else logging.ERROR,
                           "06-Uhr-Lauf der Vortagsschlusskurse abgeschlossen." if success else "06-Uhr-Lauf der Vortagsschlusskurse fehlgeschlagen; erneuter Versuch in 15 Minuten.")
                    if not success:
                        return RETRY_SECONDS
                except (OSError, subprocess.SubprocessError) as error:
                    status(logging.ERROR, f"06-Uhr-Lauf abgebrochen: {type(error).__name__}; erneuter Versuch in 15 Minuten.")
                    return RETRY_SECONDS
            next_run = datetime.combine(now.date() + timedelta(days=1), datetime_time(6, 0), tzinfo=BERLIN_TZ)
        else:
            next_run = run_at
        return (next_run - datetime.now(BERLIN_TZ)).total_seconds()

    threading.Thread(target=run_forever, args=("06-Uhr-Lauf", step), name="previous-close-scheduler", daemon=True).start()


def start_hourly_quotes_scheduler(store) -> None:
    """Holt Yahoo-Livekurse einmal pro Stunde; manueller Lauf nutzt denselben Lock."""
    def run_once() -> float:
        if not _YAHOO_LIVE_LOCK.acquire(blocking=False):
            return 3600
        try:
            started = datetime.now(BERLIN_TZ).isoformat(timespec="seconds")
            total = len(store.get()["yahoo"])
            with _HOURLY_RUN_LOCK:
                _HOURLY_RUN.update(running=True, started_at=started, total=total, updated=0, errors=0, error_items=[])
            instruments = {isin: {"symbol": item.get("symbol"), "currency": item.get("currency")}
                           for isin, item in store.get()["yahoo"].items()}
            result = refresh_yahoo_live_quotes(instruments, YAHOO_LIVE_FILE)
            store.get()
            with _HOURLY_RUN_LOCK:
                _HOURLY_RUN.update(updated=result["updated"], errors=len(result["errors"]), error_items=result["errors"])
        except Exception as error:  # noqa: BLE001 - die Sperre muss frei und der Dienst am Leben bleiben
            LOG.exception("Stündlicher Yahoo-Abruf fehlgeschlagen: %s", error)
            with _HOURLY_RUN_LOCK:
                _HOURLY_RUN.update(errors=_HOURLY_RUN["total"], error_items=[{"error": str(error)[:160]}])
        finally:
            finished = datetime.now(BERLIN_TZ)
            with _HOURLY_RUN_LOCK:
                _HOURLY_RUN.update(running=False, finished_at=finished.isoformat(timespec="seconds"), next_at=(finished + timedelta(hours=1)).isoformat(timespec="seconds"))
            _YAHOO_LIVE_LOCK.release()
        return 3600

    threading.Thread(target=run_forever, args=("Stündlicher Yahoo-Abruf", run_once), name="hourly-yahoo-quotes", daemon=True).start()


def _aggregate_quotes(quotes: list[dict[str, Any]], interval: str) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for quote in quotes:
        date = quote.get("date", "")
        if interval == "weekly":
            try:
                parsed_date = datetime.fromisoformat(date)
                key = f"{parsed_date.isocalendar().year}-W{parsed_date.isocalendar().week:02d}"
            except ValueError:
                continue
        else:
            key = date[:7]
        buckets.setdefault(key, []).append(quote)
    result = []
    for rows in buckets.values():
        closes = [row.get("close") for row in rows if row.get("close") is not None]
        highs = [row.get("high") for row in rows if row.get("high") is not None]
        lows = [row.get("low") for row in rows if row.get("low") is not None]
        if not closes:
            continue
        result.append(
            {
                "date": rows[-1]["date"],
                "open": rows[0].get("open"),
                "high": max(highs) if highs else None,
                "low": min(lows) if lows else None,
                "close": closes[-1],
                "adjusted_close": rows[-1].get("adjusted_close"),
                "volume": sum(row.get("volume") or 0 for row in rows),
            }
        )
    return result


def _api_window(rows: list[Any], query: dict[str, list[str]]) -> tuple[list[Any], dict[str, int]]:
    start = query.get("from", [""])[0]
    end = query.get("to", [""])[0]
    if start or end:
        rows = [
            row for row in rows
            if isinstance(row, dict)
            and (not start or str(row.get("date") or row.get("publishedAt") or row.get("dateTime") or "")[:10] >= start[:10])
            and (not end or str(row.get("date") or row.get("publishedAt") or row.get("dateTime") or "")[:10] <= end[:10])
        ]
    try:
        offset = max(0, int(query.get("offset", ["0"])[0]))
        limit = min(5000, max(1, int(query.get("limit", ["1000"])[0])))
    except ValueError:
        raise ValueError("limit und offset müssen ganze Zahlen sein.") from None
    return rows[offset : offset + limit], {"total": len(rows), "offset": offset, "limit": limit}


def api_openapi_spec() -> dict[str, Any]:
    query = lambda name, description, required=False: {
        "name": name, "in": "query", "required": required,
        "description": description, "schema": {"type": "string"},
    }
    ok = {"description": "JSON-Antwort"}
    return {
        "openapi": "3.1.0",
        "info": {"title": "Portman Datenserver API", "version": "1.0.0", "description": "Read-only API für lokal gespeicherte Kurs-, Wechselkurs-, Kapitalmaßnahmen- und Kalenderdaten."},
        "servers": [{"url": "/"}],
        "paths": {
            "/api/v1/providers": {"get": {"summary": "Datenanbieter und Datensätze auflisten", "responses": {"200": ok}}},
            "/api/v1/status": {"get": {"summary": "Lokalen Datenbestand und Größen anzeigen", "responses": {"200": ok}}},
            "/api/v1/quality": {"get": {"summary": "Quellenvergleich: abweichende, sprunghafte und veraltete Kurse", "responses": {"200": ok}}},
            "/api/v1/maintenance": {"get": {"summary": "Automatisch aufgenommene Wertpapiere und vorhandene Sicherungen", "responses": {"200": ok}}},
            "/api/v1/backups/{name}": {"get": {"summary": "Sicherung der Kursdaten herunterladen", "parameters": [{"name": "name", "in": "path", "required": True, "schema": {"type": "string"}}], "responses": {"200": {"description": "Archiv"}, "404": {"description": "Nicht vorhanden"}}}},
            "/api/v1/economy": {"get": {"summary": "Inflation und Leitzinsen (EZB)", "responses": {"200": ok}}},
            "/api/v1/earnings": {"get": {"summary": "Termine der nächsten Quartalszahlen", "responses": {"200": ok}}},
            "/api/v1/securities": {"get": {"summary": "Wertpapierliste abfragen", "parameters": [query("provider", "Anbieter-ID oder all"), query("q", "Suche nach ISIN, Name oder Symbol"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}},
            "/api/v1/security/{isin}": {"get": {"summary": "Alle lokal gespeicherten Daten eines Wertpapiers abrufen", "parameters": [{"name": "isin", "in": "path", "required": True, "schema": {"type": "string"}}, query("provider", "Anbieter-ID")], "responses": {"200": ok, "404": {"description": "ISIN nicht gefunden"}}}},
            "/api/v1/yahoo/refresh": {"post": {"summary": "Aktuelle Yahoo-Notierungen aller Wertpapiere abrufen", "responses": {"200": ok}}},
            "/api/v1/previous-close": {"get": {"summary": "Letzte Schlusskurse bis zu einem Stichtag abrufen", "parameters": [query("date", "Stichtag YYYY-MM-DD; Standard ist gestern"), query("isin", "Optionaler ISIN-Filter")], "responses": {"200": ok}}},
            "/api/v1/prices": {"get": {"summary": "Kurse mit Zeitraum und Intervall abfragen", "parameters": [query("isin", "ISIN", True), query("provider", "Anbieter-ID"), query("from", "Startdatum YYYY-MM-DD"), query("to", "Enddatum YYYY-MM-DD"), query("interval", "daily, hourly (Twelve Data), weekly oder monthly"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}},
            "/api/v1/securities/add": {"post": {"summary": "Wertpapier anhand der ISIN sofort in den Kursabruf aufnehmen (Yahoo)", "responses": {"200": ok, "400": {"description": "Ungültige ISIN"}, "502": {"description": "Yahoo nicht erreichbar"}}}},
            "/api/v1/holdings/add": {"post": {"summary": "Positionsliste eines ETF anhand der ISIN sofort laden und regelmäßig erneuern", "responses": {"200": ok, "400": {"description": "Ungültige ISIN"}, "502": {"description": "Quelle nicht erreichbar"}}}},
            "/api/v1/data": {"get": {"summary": "Datensatz eines Anbieters abfragen", "parameters": [query("provider", "Anbieter-ID, ecb, divvydiary oder all", True), query("dataset", "all, quotes, intraday_quotes, actions, dividends, splits, live, sentiment, news, news_word_weights, fx oder calendar"), query("isin", "Optionaler Wertpapierfilter"), query("currency", "Währungsfilter für EZB"), query("from", "Startdatum YYYY-MM-DD"), query("to", "Enddatum YYYY-MM-DD"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}},
            "/api/v1/fx": {"get": {"summary": "EZB-Wechselkurse abrufen", "parameters": [query("currency", "ISO-Währungscode"), query("from", "Startdatum YYYY-MM-DD"), query("to", "Enddatum YYYY-MM-DD"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}},
            "/api/v1/dividends/outlook": {"get": {"summary": "DivvyDiary je ISIN: Forward-Dividende, Zahlweise, Termine (forecast=False bestätigt)", "parameters": [query("isin", "ISIN, mehrfach oder kommagetrennt; leer = alle")], "responses": {"200": ok}}},
            "/api/v1/dividends": {"get": {"summary": "Importierte DivvyDiary-Termine abrufen", "parameters": [query("from", "Startdatum YYYY-MM-DD"), query("to", "Enddatum YYYY-MM-DD"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}},
            "/api/v1/factsheet-summary": {"get": {"summary": "Zusammengefasste Daten aller lokalen ETF-Factsheets abrufen", "responses": {"200": ok}}},
            "/api/v1/factsheets/{isin}/ter": {"get": {"summary": "TER eines ETF anhand der ISIN abrufen", "parameters": [{"name": "isin", "in": "path", "required": True, "schema": {"type": "string"}}], "responses": {"200": ok, "404": {"description": "ISIN nicht im Factsheet-Katalog"}}}},
            "/api/v1/factsheets/{isin}/distribution": {"get": {"summary": "Ausschüttungsart eines ETF anhand der ISIN abrufen", "parameters": [{"name": "isin", "in": "path", "required": True, "schema": {"type": "string"}}], "responses": {"200": ok, "404": {"description": "ISIN nicht im Factsheet-Katalog"}}}},
            "/api/v1/holdings": {"get": {"summary": "Verfügbare ETF-Positionslisten und historische Snapshots auflisten", "parameters": [query("as_of", "Letzte Positionsliste bis zum Stichtag YYYY-MM-DD")], "responses": {"200": ok}}},
            "/api/v1/depotstand": {"get": {"summary": "Wertpapiere der zuletzt angefragten Depots (ohne Stückzahlen und Werte)", "responses": {"200": ok}}},
            "/api/v1/depotstand/pruefen": {"post": {"summary": "Depotpositionen prüfen und vereinheitlichen, ohne sie zu speichern", "responses": {"200": ok, "400": {"description": "Ungültige Depotpositionen"}}}},
            "/api/v1/holdings/combined": {"get": {"summary": "ETF-Positionen und direkte Depotbestände nach Gesamtgewicht zusammenfassen", "parameters": [query("allocation", "ETF-Anteil: ISIN:Prozent; mehrfach angeben"), query("as_of", "Letzte Positionsliste bis zum Stichtag YYYY-MM-DD"), query("q", "Positionssuche"), query("limit", "Zeilen pro Seite, maximal 500"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}, "post": {"summary": "Wie GET, zusätzlich mit Depotpositionen (rows) in der Anfrage; nichts davon wird mit Stückzahl oder Wert gespeichert", "responses": {"200": ok, "400": {"description": "Ungültige Depotpositionen"}}}},
            "/api/v1/holdings/{isin}/positions": {"get": {"summary": "Bestandteile eines ETF als tabellarische JSON-Zeilen abrufen", "parameters": [{"name": "isin", "in": "path", "required": True, "schema": {"type": "string"}}, query("as_of", "Optionaler Stichtag YYYY-MM-DD"), query("q", "Optionale Suche in den Positionsfeldern"), query("limit", "Zeilen pro Seite, maximal 500"), query("offset", "Ergebnisoffset")], "responses": {"200": ok, "404": {"description": "Keine Positionsliste gefunden"}}}},
            "/api/v1/holdings/{isin}.{format}": {"get": {"summary": "ETF-Positionsliste als CSV oder Excel herunterladen", "parameters": [{"name": "isin", "in": "path", "required": True, "schema": {"type": "string"}}, {"name": "format", "in": "path", "required": True, "schema": {"type": "string", "enum": ["csv", "xlsx", "json"]}}], "responses": {"200": {"description": "Positionsdatei"}, "404": {"description": "Positionsdatei nicht gefunden"}}}},
            "/api/v1/market-capitalizations": {"get": {"summary": "Letzte Marktkapitalisierung je ISIN bis Stichtag (EUR)", "parameters": [query("as_of", "Stichtag YYYY-MM-DD"), query("isin", "Optionaler ISIN-Filter")], "responses": {"200": ok, "400": {"description": "Unzulässiges Datum"}}}},
            "/api/v1/key-figures": {"get": {"summary": "Einheitliche Kennzahlen je Wertpapier (Bewertung, Ertragskraft, Bilanz, Wachstum, Risiko)", "parameters": [query("isin", "Optionaler ISIN-Filter")], "responses": {"200": ok}}},
            "/api/v1/fundamentals": {"get": {"summary": "Lokal gespeicherte Fundamentalkennzahlen abrufen", "parameters": [query("isin", "Optionaler ISIN-Filter")], "responses": {"200": ok}}},
            "/api/v1/indices": {"get": {"summary": "ETF-Benchmarks und Yahoo-Indexhistorien auflisten", "responses": {"200": ok}}},
            "/api/v1/indices/{id}": {"get": {"summary": "Yahoo-Indexhistorie abrufen", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}, query("from", "Startdatum YYYY-MM-DD"), query("to", "Enddatum YYYY-MM-DD"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok, "404": {"description": "Index nicht gefunden"}}}},
            "/api/v1/prospectuses": {"get": {"summary": "Prospekte aus dem lokalen Dokumentbestand auflisten", "responses": {"200": ok}}},
            "/api/v1/prospectuses/{isin}.pdf": {"get": {"summary": "Prospekt eines Wertpapiers als PDF herunterladen", "parameters": [{"name": "isin", "in": "path", "required": True, "schema": {"type": "string"}}], "responses": {"200": {"description": "PDF-Datei"}, "404": {"description": "Prospekt nicht gefunden"}}}},
        },
    }


def make_handler(store: DataStore) -> type[BaseHTTPRequestHandler]:
    figi_service = OpenFigiService(DATA_DIR / "openfigi")

    class Handler(BaseHTTPRequestHandler):
        server_version = "PortmanKursserver/0.1"

        def _send(self, status: int, content_type: str, body: bytes, headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
            self._send(status, "application/json; charset=utf-8", body)

        def do_POST(self) -> None:  # noqa: N802
            if urlparse(self.path).path == "/api/v1/openfigi/mapping":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 32768:
                        raise ValueError("Anfrage zu groß oder leer.")
                    jobs = json.loads(self.rfile.read(length))
                    code, answer = figi_service.mapping(jobs)
                except (ValueError, TypeError, UnicodeDecodeError):
                    code, answer = 400, {"error": "Ungültige Mapping-Anfrage."}
                except OSError:
                    code, answer = 503, {"error": "OpenFIGI-Cache nicht verfügbar."}
                self._json(code, answer)
                return

            if urlparse(self.path).path == "/api/v1/securities/add":
                self._add_security()
                return

            if urlparse(self.path).path == "/api/v1/holdings/add":
                self._add_holdings()
                return

            if urlparse(self.path).path == "/api/v1/yahoo/refresh":
                if not _YAHOO_LIVE_LOCK.acquire(blocking=False):
                    self._json(409, {"error": "Ein manueller Yahoo-Abruf läuft bereits."})
                    return
                try:
                    instruments = {isin: {"symbol": item.get("symbol"), "currency": item.get("currency")}
                                   for isin, item in store.get()["yahoo"].items()}
                    with _HOURLY_RUN_LOCK:
                        _HOURLY_RUN.update(running=True, started_at=datetime.now(BERLIN_TZ).isoformat(timespec="seconds"), total=len(instruments), updated=0, errors=0, error_items=[])
                    result = refresh_yahoo_live_quotes(instruments, YAHOO_LIVE_FILE)
                    store.get()
                    with _HOURLY_RUN_LOCK:
                        finished = datetime.now(BERLIN_TZ)
                        _HOURLY_RUN.update(running=False, finished_at=finished.isoformat(timespec="seconds"), next_at=(finished + timedelta(hours=1)).isoformat(timespec="seconds"), updated=result["updated"], errors=len(result["errors"]), error_items=result["errors"])
                    self._json(200, result)
                except Exception as error:  # noqa: BLE001 - jede Anfrage erhält eine Antwort
                    LOG.warning("Manueller Yahoo-Abruf fehlgeschlagen: %s", error)
                    self._json(502, {"error": "Yahoo-Abruf konnte nicht abgeschlossen werden."})
                finally:
                    with _HOURLY_RUN_LOCK:
                        _HOURLY_RUN["running"] = False
                    _YAHOO_LIVE_LOCK.release()
                return
            path = urlparse(self.path).path
            try:
                payload = self._json_body()
            except (ValueError, UnicodeDecodeError) as error:
                self._json(400, {"error": str(error)})
                return
            if path == "/api/v1/depotstand":
                self._json(410, {"error": DEPOT_GONE})
                return
            if path not in {"/api/v1/depotstand/pruefen", "/api/v1/holdings/combined"}:
                self._json(404, {"error": "Unbekannter Import-Endpunkt."})
                return
            try:
                rows = _normalize_depotstand(payload.get("rows"))
                params = {key: [str(payload[key])] for key in ("as_of", "q", "limit", "offset") if payload.get(key) not in (None, "")}
                allocations = payload.get("allocation") or []
                if not isinstance(allocations, list):
                    raise ValueError("allocation muss eine Liste mit ISIN:Prozent sein.")
                params["allocation"] = [str(entry) for entry in allocations]
            except ValueError as error:
                self._json(400, {"error": str(error)})
                return
            if path == "/api/v1/depotstand/pruefen":
                self._json(200, {"count": len(rows), "rows": rows})
                return
            try:
                depot_securities.remember(DATA_DIR, rows)
            except OSError as error:
                LOG.warning("Wertpapierliste konnte nicht gespeichert werden: %s", type(error).__name__)
            self._combined_holdings(params, rows)

        def _requested_isin(self) -> str | None:
            """ISIN aus der Anfrage; ohne gültige ISIN ist die Antwort schon gesendet."""
            try:
                isin = str(self._json_body().get("isin") or "").strip().upper()
            except (ValueError, UnicodeDecodeError):
                isin = ""
            if depot_securities.valid_isin(isin):
                return isin
            self._json(400, {"error": "Gültige ISIN erforderlich."})
            return None

        def _add_holdings(self) -> None:
            """Holt die Positionsliste eines ETF sofort und nimmt ihn in den regelmäßigen Abruf auf."""
            isin = self._requested_isin()
            if isin is None:
                return
            item = store.get()["yahoo"].get(isin) or {}
            name = str(item.get("name") or "")
            if item.get("quote_type") == "EQUITY":
                self._json(200, {"isin": isin, "result": "no_fund", "positions": 0, "as_of": None, "fund": False})
                return
            if not _ADD_LOCK.acquire(timeout=20):
                self._json(409, {"error": "Es wird gerade ein anderes Wertpapier gesucht."})
                return
            try:
                answer = holdings_scheduler.add_one(isin, name or None)
            except Exception as error:  # noqa: BLE001 - jede Anfrage erhält eine Antwort
                LOG.warning("ETF-Positionsliste konnte nicht geladen werden: %s", type(error).__name__)
                self._json(502, {"error": "Quelle der Positionslisten nicht erreichbar."})
                return
            finally:
                _ADD_LOCK.release()
            fund = answer["positions"] > 0 or item.get("quote_type") in {"ETF", "MUTUALFUND"} or bool(re.search(r"\b(?:ETF|UCITS)\b", name, re.I))
            self._json(200, {"isin": isin, **answer, "fund": fund})

        def _add_security(self) -> None:
            """Nimmt ein Wertpapier sofort in den Kursabruf auf, statt auf den nächsten Lauf zu warten."""
            isin = self._requested_isin()
            if isin is None:
                return
            result = "known"
            if isin not in store.get()["yahoo"]:
                if not _ADD_LOCK.acquire(timeout=20):
                    self._json(409, {"error": "Es wird gerade ein anderes Wertpapier gesucht."})
                    return
                try:
                    result = yahoo_added.add_one(isin)
                except Exception as error:  # noqa: BLE001 - jede Anfrage erhält eine Antwort
                    LOG.warning("Wertpapier konnte nicht aufgenommen werden: %s", type(error).__name__)
                    self._remember_unknown(isin)
                    self._json(502, {"error": "Yahoo-Suche fehlgeschlagen; der nächste Lauf versucht es erneut."})
                    return
                finally:
                    _ADD_LOCK.release()
            item = store.get()["yahoo"].get(isin) or {}
            self._json(200, {"isin": isin, "result": result, "name": item.get("name"), "symbol": item.get("symbol"), "currency": item.get("currency")})

        def _remember_unknown(self, isin: str) -> None:
            """Unbekanntes Wertpapier für die automatische Aufnahme vormerken; die Antwort hängt nicht davon ab."""
            try:
                depot_securities.remember_request(DATA_DIR, isin)
            except OSError as error:
                LOG.warning("Unbekannte ISIN konnte nicht vorgemerkt werden: %s", type(error).__name__)

        def _json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 5_000_000:
                raise ValueError("Importdatei fehlt oder ist größer als 5 MB.")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Ungültige Anfrage.")
            return payload

        def _combined_holdings(self, params: dict[str, list[str]], depot_rows: list[dict[str, Any]] | None) -> None:
            """Kombinierte Positionsliste; ein Depotbestand kommt mit der Anfrage und wird nicht gespeichert."""
            portfolio_mode = depot_rows is not None
            requested_date = params.get("as_of", [None])[0]
            try:
                if requested_date:
                    requested_date = date.fromisoformat(requested_date).isoformat()
            except ValueError:
                self._json(400, {"error": "Ungültiger Stichtag."})
                return
            try:
                limit = min(500, max(1, int(params.get("limit", ["100"])[0])))
                offset = max(0, int(params.get("offset", ["0"])[0]))
                search = params.get("q", [""])[0].strip().casefold()
                index = json.loads((DATA_DIR / "etf_holdings.json").read_text(encoding="utf-8"))
                facts = json.loads((DATA_DIR / "factsheet_summary.json").read_text(encoding="utf-8"))
                names = {str(row.get("isin") or ""): row.get("name") for row in facts.get("data", [])}
            except (OSError, json.JSONDecodeError, TypeError, ValueError) as error:
                LOG.warning("Kombinierte ETF-Positionsliste kann nicht vorbereitet werden: %s", error)
                self._json(500, {"error": "ETF-Positionskatalog konnte nicht gelesen werden."})
                return

            funds = []
            for fund_isin, item in index.get("data", {}).items():
                snapshots = sorted(item.get("snapshots", []), key=lambda row: str(row.get("as_of") or ""), reverse=True)
                snapshot = next((row for row in snapshots if not requested_date or row.get("as_of", "") <= requested_date), None)
                if not snapshot:
                    continue
                try:
                    _, rows = _read_holdings_file(fund_isin, snapshot)
                except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
                    LOG.warning("ETF-Bestand %s wird in der kombinierten Ansicht übersprungen: %s", fund_isin, error)
                    continue
                funds.append({"isin": fund_isin, "name": item.get("name") or names.get(fund_isin) or fund_isin, "as_of": snapshot.get("as_of"), "provider": snapshot.get("provider"), "rows": rows})

            # Beschreibende Angaben gelten vom ersten Fonds, der sie nennt. DWS teilt Länder und Sektoren anders ein und kommt deshalb zuletzt.
            funds.sort(key=lambda fund: str(fund["provider"]).startswith("DWS"))
            allocation_values: dict[str, float] = {}
            supplied_allocations = params.get("allocation", [])
            if supplied_allocations:
                try:
                    for entry in supplied_allocations:
                        fund_isin, raw_value = entry.split(":", 1)
                        allocation_values[fund_isin.upper()] = float(raw_value)
                    if any(not (value >= 0 and value < 100_000) for value in allocation_values.values()):
                        raise ValueError("ETF-Anteile müssen nichtnegative Prozentwerte sein.")
                    unknown = sorted(set(allocation_values) - {fund["isin"] for fund in funds})
                    if unknown:
                        raise ValueError(f"Keine Bestandsliste für ETF {unknown[0]}.")
                except (ValueError, TypeError) as error:
                    self._json(400, {"error": f"Ungültige ETF-Gewichtung: {error}"})
                    return
                allocation_total = sum(allocation_values.values())
                if allocation_total <= 0 and not portfolio_mode:
                    self._json(400, {"error": "Die Summe der ETF-Gewichtungen muss größer als null sein."})
                    return
                if portfolio_mode:
                    if allocation_total > 100.000001:
                        self._json(400, {"error": "Die ETF-Anteile am Gesamtdepot dürfen zusammen höchstens 100 % betragen."})
                        return
                    allocations = {fund["isin"]: allocation_values.get(fund["isin"], 0.0) for fund in funds}
                    allocation_basis = "depot_portfolio"
                else:
                    allocations = {fund["isin"]: allocation_values.get(fund["isin"], 0.0) * 100.0 / allocation_total for fund in funds}
                    allocation_basis = "user_defined"
            else:
                allocations = {fund["isin"]: 0.0 if portfolio_mode else 100.0 / len(funds) for fund in funds}
                allocation_basis = "depot_portfolio" if portfolio_mode else "equal_weight"

            grouped: dict[str, dict[str, Any]] = {}
            weighted_rows = unknown_weight_rows = 0
            for fund in funds:
                fund_positions: dict[str, dict[str, Any]] = {}
                for row_number, raw in enumerate(fund["rows"]):
                    position_isin = str(_first_value(raw, "isin", "ISIN", "securityIsin") or "").strip().upper()
                    ticker = str(_first_value(raw, "ticker", "Ticker", "symbol", "Symbol") or "").strip()
                    name = str(_first_value(raw, "issueName", "Name", "name", "Security", "securityName") or ticker or position_isin or f"Unbenannte Position {row_number + 1}").strip()
                    normalized_name = " ".join(name.casefold().split())
                    key = f"isin:{position_isin}" if position_isin else f"ticker:{ticker.casefold()}" if ticker else f"name:{normalized_name}"
                    weight = _holding_weight(raw)
                    position = fund_positions.setdefault(key, {"isin": position_isin or None, "name": name, "ticker": ticker or None, "asset_class": _first_value(raw, "assetClass", "Type", "type"), "sector": _first_value(raw, "sectorName", "Sector", "sector"), "country": _first_value(raw, "countryOfRisk", "Country", "country"), "currency": _first_value(raw, "marketCurrencyCode", "Currency", "currency"), "holding_weight_pct": 0.0, "weight_known": True})
                    if weight is None:
                        position["weight_known"] = False
                        unknown_weight_rows += 1
                    else:
                        position["holding_weight_pct"] += weight
                        weighted_rows += 1

                for key, position in fund_positions.items():
                    entry = grouped.setdefault(key, {"isin": position["isin"], "name": position["name"], "ticker": position["ticker"], "asset_class": position["asset_class"], "sector": position["sector"], "country": position["country"], "currency": position["currency"], "total_weight_pct": 0.0, "weight_complete": True, "fund_count": 0, "funds": []})
                    for field in ("ticker", "asset_class", "sector", "country", "currency"):
                        entry[field] = entry[field] or position[field]
                    if position["weight_known"]:
                        contribution = position["holding_weight_pct"] * allocations[fund["isin"]] / 100.0
                        entry["total_weight_pct"] += contribution
                        entry["funds"].append({"isin": fund["isin"], "name": fund["name"], "as_of": fund["as_of"], "allocation_pct": allocations[fund["isin"]], "holding_weight_pct": position["holding_weight_pct"], "contribution_pct": contribution})
                    else:
                        entry["weight_complete"] = False
                        entry["funds"].append({"isin": fund["isin"], "name": fund["name"], "as_of": fund["as_of"], "allocation_pct": allocations[fund["isin"]], "holding_weight_pct": None, "contribution_pct": None})
                    entry["fund_count"] += 1

            direct_count = 0
            unresolved_funds = []
            if portfolio_mode:
                portfolio_value = sum(float(row.get("market_value") or 0) for row in depot_rows if isinstance(row, dict))
                fund_isins = {fund["isin"].upper() for fund in funds}
                known_fund_isins = set(index.get("data", {}))
                if portfolio_value > 0:
                    for held in depot_rows:
                        if not isinstance(held, dict):
                            continue
                        isin = str(held.get("isin") or "").strip().upper()
                        ticker = str(held.get("ticker") or "").strip()
                        name = str(held.get("name") or ticker or isin or "Unbenannte Depotposition").strip()
                        if not isin and not ticker:
                            continue
                        if isin in fund_isins:
                            continue
                        if isin in known_fund_isins or held.get("is_fund") is True:
                            unresolved_funds.append({"isin": isin, "name": name,
                                "weight_pct": round(float(held.get("market_value") or 0) * 100.0 / portfolio_value, 8)})
                            continue
                        key = f"isin:{isin}" if isin else f"ticker:{ticker.casefold()}"
                        contribution = float(held.get("market_value") or 0) * 100.0 / portfolio_value
                        entry = grouped.setdefault(key, {"isin": isin or None, "name": name, "ticker": ticker or None,
                                                         "asset_class": "Direkter Depotbestand", "sector": None, "country": None,
                                                         "currency": held.get("currency"), "total_weight_pct": 0.0,
                                                         "weight_complete": True, "fund_count": 0, "funds": []})
                        entry["total_weight_pct"] += contribution
                        entry["direct_holding"] = {"quantity": held.get("quantity"), "price": held.get("price"),
                                                    "market_value": held.get("market_value"), "currency": held.get("currency"),
                                                    "contribution_pct": contribution}
                        if not entry.get("isin"):
                            entry["isin"] = isin or None
                        if not entry.get("ticker"):
                            entry["ticker"] = ticker or None
                        direct_count += 1

            rows = list(grouped.values())
            if search:
                rows = [row for row in rows if search in " ".join([str(row.get(field) or "") for field in ("isin", "name", "ticker", "sector", "country")] + [str(fund.get("name") or "") for fund in row["funds"]]).casefold()]
            rows.sort(key=lambda row: (-row["total_weight_pct"], str(row.get("name") or "").casefold()))
            total = len(rows)
            page = rows[offset:offset + limit]
            for row in page:
                row["total_weight_pct"] = round(row["total_weight_pct"], 8)
                if row.get("direct_holding"):
                    row["direct_holding"]["contribution_pct"] = round(row["direct_holding"]["contribution_pct"], 8)
                row["funds"].sort(key=lambda fund: (fund.get("contribution_pct") is None, -(fund.get("contribution_pct") or 0)))
                for fund in row["funds"]:
                    if fund["contribution_pct"] is not None:
                        fund["contribution_pct"] = round(fund["contribution_pct"], 8)
                        fund["holding_weight_pct"] = round(fund["holding_weight_pct"], 8)
                        fund["allocation_pct"] = round(fund["allocation_pct"], 8)
            allocation_rows = [{"isin": fund["isin"], "name": fund["name"], "allocation_pct": round(allocations[fund["isin"]], 6), "as_of": fund["as_of"], "provider": fund["provider"]} for fund in funds]
            self._json(200, {"allocation_basis": allocation_basis, "allocation_total_pct": round(sum(allocations.values()), 6), "fund_count": len(funds), "direct_position_count": direct_count, "unresolved_funds": unresolved_funds, "fund_allocations": allocation_rows, "positions_with_weight": weighted_rows, "positions_without_weight": unknown_weight_rows, "data_as_of": max((fund["as_of"] for fund in funds if fund.get("as_of") and (not portfolio_mode or allocations[fund["isin"]] > 0)), default=None), "rows": page, "count": len(page), "total": total, "offset": offset, "limit": limit})

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/v1/depotstand":
                rows = depot_securities.load(DATA_DIR)
                self._json(200, {"rows": rows, "count": len(rows)})
                return
            if parsed.path in WEB_PAGES:
                try:
                    body = web_page(parsed.path)
                except (OSError, ValueError):
                    self._send(500, "text/plain; charset=utf-8", "Diese Seite fehlt auf dem Kursserver.".encode())
                    return
                self._send(200, "text/html; charset=utf-8", body)
                return

            if parsed.path == "/api/v1/quotes/overview":
                yahoo = store.get()["yahoo"]
                try:
                    history = json.loads((DATA_DIR / "yahoo_hourly_quote_history.json").read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    history = {"quotes": {}, "status": {}, "last_run": {}}
                cards = []
                for isin, item in yahoo.items():
                    rows = history.get("quotes", {}).get(isin, [])
                    latest = rows[-1] if rows else None
                    prior = rows[-2] if len(rows) > 1 else None
                    change = ((latest["price"] / prior["price"] - 1) * 100) if latest and prior and prior.get("price") else None
                    cards.append({"isin": isin, "name": item.get("name") or isin, "symbol": item.get("symbol"), "currency": item.get("currency"), "icon": (item.get("logo_url") or item.get("logo")), "latest": latest, "change_percent": change, "status": history.get("status", {}).get(isin, {"status": "pending", "checked_at": None, "error": None}), "history_count": len(rows)})
                with _HOURLY_RUN_LOCK:
                    run = dict(_HOURLY_RUN)
                if run.get("running") and run.get("started_at"):
                    started_utc = datetime.fromisoformat(run["started_at"]).astimezone(BERLIN_TZ).astimezone(ZoneInfo("UTC"))
                    checked = []
                    for value in history.get("status", {}).values():
                        try:
                            if datetime.fromisoformat(value.get("checked_at", "")).astimezone(ZoneInfo("UTC")) >= started_utc:
                                checked.append(value)
                        except ValueError:
                            continue
                    run["processed"] = min(run.get("total", 0), len(checked))
                else:
                    run["processed"] = run.get("total", 0) if run.get("finished_at") else 0
                self._json(200, {"cards": cards, "run": run, "last_run": history.get("last_run", {})})
                return

            factsheet_attribute = re.fullmatch(r"/api/v1/factsheets/([A-Za-z0-9]{12})/(ter|distribution)", parsed.path)
            if factsheet_attribute:
                isin, attribute = factsheet_attribute.groups()
                summary_path = DATA_DIR / "factsheet_summary.json"
                try:
                    payload = json.loads(summary_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    payload = {"as_of": None, "source": "", "data": []}
                item = next((row for row in payload.get("data", []) if str(row.get("isin", "")).upper() == isin.upper()), None)
                if item is None:
                    self._json(404, {"error": "ISIN ist im lokalen Factsheet-Katalog nicht vorhanden.", "isin": isin.upper()})
                    return
                self._json(200, {"isin": isin.upper(), attribute: item.get(attribute), "as_of": payload.get("as_of"), "source": payload.get("source")})
                return

            if parsed.path == "/api/v1/factsheet-summary":
                summary_path = DATA_DIR / "factsheet_summary.json"
                try:
                    payload = json.loads(summary_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    payload = {"as_of": None, "source": "", "data": []}
                try:
                    _, yahoo_data = load_yahoo_indices()
                    for row in payload.get("data", []):
                        index_data = yahoo_data.get("indices", {}).get(row.get("yahoo_index_id") or "", {})
                        row["yahoo_index_quote_count"] = index_data.get("quote_count", 0)
                except (OSError, json.JSONDecodeError, KeyError, TypeError):
                    pass
                for row in payload.get("data", []):
                    row["replication_type"], row["replication_method"] = classify_replication(row.get("replication"))
                self._json(200, payload)
                return

            if parsed.path == "/api/v1/market-capitalizations":
                params = parse_qs(parsed.query)
                as_of = params.get("as_of", [datetime.now(BERLIN_TZ).date().isoformat()])[0]
                isin = params.get("isin", [None])[0]
                try:
                    path = DATA_DIR / market_cap_store.FILE_NAME
                    rows = market_cap_store.latest(path, as_of, isin.upper() if isin else None)
                    self._json(200, {"as_of": as_of, "count": len(rows), "data": rows,
                                     "last_run": market_cap_store.run_status(path)})
                except ValueError:
                    self._json(400, {"error": "as_of muss als Datum YYYY-MM-DD angegeben werden."})
                return

            if parsed.path == "/api/v1/key-figures":
                try:
                    payload = json.loads((DATA_DIR / "key_figures.json").read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    payload = {}
                wanted = parse_qs(parsed.query).get("isin", [""])[0].upper()
                rows = [{"isin": item["isin"], "name": item.get("name"), "symbol": item.get("symbol"), "currency": item.get("currency"),
                         "checked_on": item.get("checked_on"), "error": item.get("error"), "figures": item.get("figures") or {},
                         "financials": (item.get("yahoo") or {}).get("financials") or {}}
                        for item in payload.get("securities", [])
                        if (not wanted or item["isin"].upper() == wanted) and not depot_securities.without_price(item["isin"])]
                self._json(200, {"fetched_at_utc": payload.get("fetched_at_utc"), "count": len(rows), "data": rows})
                return

            if parsed.path == "/api/v1/fundamentals":
                fundamentals_path = DATA_DIR / "fundamentals.json"
                try:
                    payload = json.loads(fundamentals_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    payload = {"provider": "Fundamentaldaten", "securities": []}
                isin_filter = parse_qs(parsed.query).get("isin", [""])[0].upper()
                rows = [dict(item) for item in payload.get("securities", [])]
                try:
                    sec_data = json.loads(SEC_FILE.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    sec_data = {}
                rows_by_isin = {str(item.get("isin", "")).upper(): item for item in rows}
                for sec_item in sec_data.get("securities", []):
                    sec_isin = str(sec_item.get("isin", "")).upper()
                    if not sec_isin:
                        continue
                    target = rows_by_isin.setdefault(sec_isin, {"isin": sec_isin, "name": sec_item.get("name"), "symbol": sec_item.get("symbol"), "providers": {}})
                    target.setdefault("providers", {})["sec_edgar"] = sec_item
                rows = [item for isin, item in rows_by_isin.items() if not depot_securities.without_price(isin)]
                if isin_filter:
                    rows = [item for item in rows if str(item.get("isin", "")).upper() == isin_filter]
                self._json(200, {"provider": payload.get("provider", "Fundamentaldaten"), "fetched_at_utc": payload.get("fetched_at_utc"), "provider_status": payload.get("provider_status", {}), "count": len(rows), "data": rows})
                return

            if parsed.path == "/api/v1/factsheets":
                index_path = DATA_DIR / "etf_factsheets.json"
                try:
                    index = json.loads(index_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    index = {}
                rows = []
                for isin, item in index.items():
                    rows.append({**item, "isin": isin, "url": f"/api/v1/factsheets/{isin}.pdf" if item.get("status") == "downloaded" else None})
                self._json(200, {"data": rows, "count": len(rows)})
                return

            if parsed.path == "/api/v1/holdings":
                requested_date = parse_qs(parsed.query).get("as_of", [None])[0]
                try:
                    if requested_date:
                        requested_date = date.fromisoformat(requested_date).isoformat()
                except ValueError:
                    self._json(400, {"error": "Ungültiger Stichtag."})
                    return
                index_path = DATA_DIR / "etf_holdings.json"
                try:
                    payload = json.loads(index_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    payload = {"as_of": None, "data": {}}
                try:
                    factsheet_payload = json.loads((DATA_DIR / "factsheet_summary.json").read_text(encoding="utf-8"))
                    security_names = {str(row.get("isin") or ""): row.get("name") for row in factsheet_payload.get("data", [])}
                except (OSError, json.JSONDecodeError, TypeError):
                    security_names = {}
                rows = []
                for isin, item in payload.get("data", {}).items():
                    snapshots = sorted(item.get("snapshots", []), key=lambda row: str(row.get("as_of") or ""), reverse=True)
                    latest = next((row for row in snapshots if not requested_date or row.get("as_of", "") <= requested_date), {})
                    rows.append({**item, "isin": isin, "name": item.get("name") or security_names.get(isin), "latest": latest or None, "snapshots": snapshots,
                                 "download_url": f"/api/v1/holdings/{isin}.{latest.get('format')}?as_of={latest['as_of']}" if latest else None})
                rows.sort(key=lambda row: str(row.get("isin") or ""))
                self._json(200, {"as_of": payload.get("as_of"), "data": rows, "count": len(rows), "available": sum(bool(row.get("latest")) for row in rows),
                                 "depot_in_request": True})
                return

            if parsed.path == "/api/v1/holdings/combined":
                params = parse_qs(parsed.query)
                if params.get("portfolio", ["0"])[0].strip().lower() in {"1", "true", "yes"}:
                    self._json(410, {"error": DEPOT_GONE})
                    return
                self._combined_holdings(params, None)
                return

            holdings_positions_match = re.fullmatch(r"/api/v1/holdings/([A-Z0-9]{12})/positions", parsed.path)
            if holdings_positions_match:
                isin = holdings_positions_match.group(1)
                params = parse_qs(parsed.query)
                requested_date = params.get("as_of", [None])[0]
                search = params.get("q", [""])[0].strip().casefold()
                try:
                    limit = min(500, max(1, int(params.get("limit", ["100"])[0])))
                    offset = max(0, int(params.get("offset", ["0"])[0]))
                    payload = json.loads((DATA_DIR / "etf_holdings.json").read_text(encoding="utf-8"))
                    item = payload.get("data", {}).get(isin, {})
                    snapshots = sorted(item.get("snapshots", []), key=lambda row: str(row.get("as_of") or ""), reverse=True)
                    snapshot = next((row for row in snapshots if row.get("as_of") == requested_date), None) if requested_date else (snapshots[0] if snapshots else None)
                    if not snapshot:
                        self._json(404, {"error": "Keine Positionsliste für diese ISIN und diesen Stichtag gefunden."})
                        return
                    file_format = snapshot.get("format")
                    columns, position_rows = _read_holdings_file(isin, snapshot)
                except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
                    LOG.warning("ETF-Positionen %s konnten nicht gelesen werden: %s", isin, error)
                    self._json(404, {"error": "Die lokale Positionsdatei konnte nicht als Tabelle gelesen werden."})
                    return
                if search:
                    position_rows = [row for row in position_rows if search in " ".join(str(value or "") for value in row.values()).casefold()]
                total = len(position_rows)
                page = position_rows[offset:offset + limit]
                self._json(200, {"isin": isin, "as_of": snapshot.get("as_of"), "provider": snapshot.get("provider"), "source": snapshot.get("source"), "format": file_format, "columns": columns, "rows": page, "count": len(page), "total": total, "offset": offset, "limit": limit})
                return

            if parsed.path == "/api/v1/kids":
                index_path = DATA_DIR / "etf_kids.json"
                try:
                    index = json.loads(index_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    index = {}
                rows = []
                for isin, item in index.items():
                    rows.append({**item, "isin": isin, "url": f"/api/v1/kids/{isin}.pdf" if item.get("status") == "downloaded" else None})
                self._json(200, {"data": rows, "count": len(rows)})
                return

            if parsed.path == "/api/v1/prospectuses":
                index_path = DATA_DIR / "etf_prospectuses.json"
                try:
                    index = json.loads(index_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    index = {}
                rows = []
                for isin, item in index.items():
                    rows.append({**item, "isin": isin, "url": f"/api/v1/prospectuses/{isin}.pdf" if item.get("status") == "downloaded" else None})
                self._json(200, {"data": rows, "count": len(rows)})
                return

            factsheet_match = re.fullmatch(r"/api/v1/factsheets/([A-Z0-9]{12})\.pdf", parsed.path)
            if factsheet_match:
                isin = factsheet_match.group(1)
                factsheet_path = DATA_DIR / "factsheets" / f"{isin}.pdf"
                try:
                    content = factsheet_path.read_bytes()
                except OSError:
                    self._json(404, {"error": "Factsheet für diese ISIN nicht heruntergeladen."})
                    return
                if not content.startswith(b"%PDF-"):
                    self._json(404, {"error": "Die gespeicherte Datei ist kein PDF."})
                    return
                self._send(200, "application/pdf", content)
                return

            holdings_file_match = re.fullmatch(r"/api/v1/holdings/([A-Z0-9]{12})\.(csv|xlsx|json)", parsed.path)
            if holdings_file_match:
                isin, extension = holdings_file_match.groups()
                index_path = DATA_DIR / "etf_holdings.json"
                try:
                    payload = json.loads(index_path.read_text(encoding="utf-8"))
                    item = payload.get("data", {}).get(isin, {})
                    requested_date = parse_qs(parsed.query).get("as_of", [None])[0]
                    snapshots = sorted(item.get("snapshots", []), key=lambda row: row["as_of"], reverse=True)
                    snapshots = [row for row in snapshots if not requested_date or row["as_of"] <= requested_date]
                    snapshot = next((row for row in snapshots if row.get("format") == extension), None)
                    filename = (snapshot or {}).get("filename")
                    if extension == "json" and not filename:
                        snapshot = next((row for row in snapshots if row.get("json_filename")), None)
                        filename = (snapshot or {}).get("json_filename")
                    if not filename or Path(filename).name != filename:
                        raise FileNotFoundError
                    content = (DATA_DIR / "etf_holdings" / isin / filename).read_bytes()
                except (OSError, json.JSONDecodeError, TypeError):
                    self._json(404, {"error": "Keine lokale Positionsdatei für diese ISIN und dieses Format gefunden."})
                    return
                content_type = {"csv": "text/csv; charset=utf-8", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "json": "application/json; charset=utf-8"}[extension]
                self._send(200, content_type, content, headers={"Content-Disposition": f'attachment; filename="{filename}"'})
                return

            kid_match = re.fullmatch(r"/api/v1/kids/([A-Z0-9]{12})\.pdf", parsed.path)
            if kid_match:
                isin = kid_match.group(1)
                kid_path = DATA_DIR / "kids" / f"{isin}.pdf"
                try:
                    content = kid_path.read_bytes()
                except OSError:
                    self._json(404, {"error": "KID für diese ISIN nicht heruntergeladen."})
                    return
                if not content.startswith(b"%PDF-"):
                    self._json(404, {"error": "Die gespeicherte Datei ist kein PDF."})
                    return
                self._send(200, "application/pdf", content)
                return

            prospectus_match = re.fullmatch(r"/api/v1/prospectuses/([A-Z0-9]{12})\.pdf", parsed.path)
            if prospectus_match:
                isin = prospectus_match.group(1)
                prospectus_path = DATA_DIR / "prospectuses" / f"{isin}.pdf"
                try:
                    content = prospectus_path.read_bytes()
                except OSError:
                    self._json(404, {"error": "Prospekt für diese ISIN nicht heruntergeladen."})
                    return
                if not content.startswith(b"%PDF-"):
                    self._json(404, {"error": "Die gespeicherte Datei ist kein PDF."})
                    return
                self._send(200, "application/pdf", content)
                return

            if parsed.path == "/api/v1/indices" or parsed.path.startswith("/api/v1/indices/"):
                try:
                    catalog, saved = load_yahoo_indices()
                except (OSError, json.JSONDecodeError) as error:
                    self._json(500, {"error": f"Indexkatalog konnte nicht gelesen werden: {error}"})
                    return
                if parsed.path == "/api/v1/indices":
                    rows = []
                    for index in catalog.get("indices", []):
                        downloaded = saved.get("indices", {}).get(index["id"], {})
                        rows.append({**index, "status": downloaded.get("status", "not_downloaded"), "quote_count": downloaded.get("quote_count", len(downloaded.get("quotes", []))), "currency": downloaded.get("currency"), "fetched_at_utc": downloaded.get("fetched_at_utc") or saved.get("fetched_at_utc")})
                    self._json(200, {"provider": "Yahoo Finance", "benchmarks": catalog.get("benchmarks", []), "indices": rows, "count": len(rows)})
                    return
                match = re.fullmatch(r"/api/v1/indices/([a-z0-9_]+)", parsed.path)
                index_id = match.group(1) if match else ""
                index_path = DATA_DIR / "yahoo_indices" / f"{index_id}.json"
                try:
                    item = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else saved.get("indices", {}).get(index_id)
                except (OSError, json.JSONDecodeError) as error:
                    self._json(500, {"error": f"Indexhistorie konnte nicht gelesen werden: {error}"})
                    return
                if item is None:
                    self._json(404, {"error": "Index nicht gefunden oder noch nicht heruntergeladen.", "indices": "/api/v1/indices"})
                    return
                if "quotes" not in item:
                    self._json(404, {"error": "Indexhistorie wurde noch nicht heruntergeladen.", "indices": "/api/v1/indices"})
                    return
                try:
                    quotes, pagination = _api_window(item.get("quotes", []), parse_qs(parsed.query))
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                    return
                self._json(200, {key: value for key, value in item.items() if key != "quotes"} | {"quotes": quotes, "pagination": pagination})
                return

            if parsed.path in {"/api/v1", "/api/v1/"}:
                self._json(200, {"name": "Portman Datenserver API", "version": "1.0.0", "openapi": "/api/v1/openapi.json", "docs": "/api/v1/docs", "status": "/api/v1/status", "providers": "/api/v1/providers", "data": "/api/v1/data", "indices": "/api/v1/indices", "factsheets": "/api/v1/factsheets", "factsheet_summary": "/api/v1/factsheet-summary", "fundamentals": "/api/v1/fundamentals", "key_figures": "/api/v1/key-figures", "holdings": "/api/v1/holdings", "kids": "/api/v1/kids", "prospectuses": "/api/v1/prospectuses"})
                return

            if parsed.path == "/api/v1/openapi.json":
                self._json(200, api_openapi_spec())
                return

            if parsed.path == "/api/v1/providers":
                self._json(200, [
                    {"id": "yahoo", "name": "Yahoo Finance", "datasets": ["quotes"]},
                    {"id": "alpha_vantage", "name": "Alpha Vantage", "datasets": ["quotes", "weekly", "monthly", "corporate_actions"]},
                    {"id": "eodhd", "name": "EODHD", "datasets": ["quotes", "corporate_actions", "live", "sentiment", "news", "news_word_weights"]},
                    {"id": "leeway", "name": "Leeway", "datasets": ["quotes", "corporate_actions"]},
                    {"id": "finnhub", "name": "Finnhub", "datasets": ["quotes", "corporate_actions", "live"]},
                    {"id": "sifting", "name": "SiftingIO", "datasets": ["quotes", "live"]},
                    {"id": "quandl", "name": "Quandl / Nasdaq Data Link", "datasets": ["quotes"]},
                    {"id": "tiingo", "name": "Tiingo", "datasets": ["quotes", "actions"]},
                    {"id": "twelve_data", "name": "Twelve Data", "datasets": ["quotes", "intraday_quotes", "actions", "live"]},
                    {"id": "coingecko", "name": "CoinGecko", "datasets": ["quotes", "live"]},
                    {"id": "fmp", "name": "Financial Modeling Prep", "datasets": ["quotes", "actions"]},
                    {"id": "marketstack", "name": "Marketstack", "datasets": ["quotes", "actions"]},
                    {"id": "fonds_nav", "name": "Fonds-Rücknahmepreise", "datasets": ["quotes"]},
                    {"id": "sec", "name": "SEC EDGAR", "datasets": ["fundamentals"]},
                    {"id": "ecb", "name": "EZB", "datasets": ["fx"]},
                    {"id": "divvydiary", "name": "DivvyDiary", "datasets": ["calendar"]},
                ])
                return

            if parsed.path == "/api/v1/status":
                providers = store.get()
                files = {
                    "yahoo": DATA_FILE, "alpha_vantage": ALPHA_VANTAGE_FILE, "eodhd": EODHD_FILE,
                    "leeway": LEEWAY_FILE, "sifting": SIFTING_FILE, "finnhub": FINNHUB_FILE,
                    "quandl": QUANDL_FILE, "ecb": ECB_FILE, "divvydiary": DIVVYDIARY_FILE,
                    "tiingo": TIINGO_FILE, "twelve_data": TWELVE_DATA_FILE, "coingecko": COINGECKO_FILE, "fmp": FMP_FILE,
                    "marketstack": MARKETSTACK_FILE, "sec": SEC_FILE, "fonds_nav": FONDS_NAV_FILE,
                }

                def latest_date(name, items):
                    """Letzter gespeicherter Kurstag; updated_at ändert sich auch ohne neue Kurse."""
                    rows = store.ecb if name == "ecb" else (row for item in items.values() for row in item.get("quotes", []))
                    return max((str(row.get("date") or "")[:10] for row in rows), default="") or None

                self._json(200, {
                    "status": "ok",
                    "limits": api_budget.overview(),
                    "providers": {
                        name: {
                            "securities": len(providers.get(name, {})),
                            "quotes": sum(len(item.get("quotes", [])) for item in providers.get(name, {}).values()),
                            "intraday_quotes": sum(len(item.get("intraday_quotes", [])) for item in providers.get(name, {}).values()),
                            "latest_date": latest_date(name, providers.get(name, {})),
                            **provider_state(name),
                            "file_bytes": path.stat().st_size if path.is_file() else 0,
                            "updated_at": datetime.fromtimestamp(max(path.stat().st_mtime, YAHOO_DAILY_UPDATES_FILE.stat().st_mtime) if name == "yahoo" and YAHOO_DAILY_UPDATES_FILE.is_file() else path.stat().st_mtime).astimezone().isoformat() if path.is_file() else None,
                        }
                        for name, path in files.items()
                    },
                    "ecb_rates": len(store.ecb),
                    "divvydiary_events": len(store.divvydiary),
                    "eodhd_news": len(store.eodhd_news),
                    "sec_companies": len(providers.get("sec", {})),
                    "price_issues": price_issues(store),
                })
                return

            if parsed.path == "/api/v1/quality":
                self._json(200, quality(store))
                return

            if parsed.path == "/api/v1/maintenance":
                self._json(200, {"new_securities": yahoo_added.overview(DATA_DIR), "backups": backup_scheduler.archives(DATA_DIR)})
                return

            if parsed.path == "/api/v1/economy":
                self._json(200, economy_scheduler.load(DATA_DIR))
                return

            if parsed.path == "/api/v1/earnings":
                self._json(200, earnings_scheduler.load(DATA_DIR))
                return

            backup_match = re.fullmatch(r"/api/v1/backups/(kurse-\d{4}-\d{2}-\d{2}\.tar\.gz)", parsed.path)
            if backup_match:
                try:
                    with (DATA_DIR / backup_scheduler.FOLDER / backup_match.group(1)).open("rb") as stream:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/gzip")
                        self.send_header("Content-Length", str(os.fstat(stream.fileno()).st_size))
                        self.send_header("Content-Disposition", f'attachment; filename="{backup_match.group(1)}"')
                        self.end_headers()
                        shutil.copyfileobj(stream, self.wfile)
                except FileNotFoundError:
                    self._json(404, {"error": "Diese Sicherung gibt es nicht."})
                return

            if parsed.path == "/api/v1/securities":
                providers = store.get()
                query = parse_qs(parsed.query)
                provider = query.get("provider", ["yahoo"])[0]
                search = query.get("q", [""])[0].casefold()
                try:
                    limit = min(5000, max(1, int(query.get("limit", ["1000"])[0])))
                    offset = max(0, int(query.get("offset", ["0"])[0]))
                except ValueError:
                    self._json(400, {"error": "limit und offset müssen ganze Zahlen sein."})
                    return
                if provider == "all":
                    result = {name: list(rows.values()) for name, rows in providers.items()}
                elif provider not in providers:
                    self._json(400, {"error": "Unbekannter Kursanbieter"})
                    return
                else:
                    base = providers["yahoo"]
                    all_isins = set(base) | set(providers[provider])
                    result = [
                        {
                            "isin": isin,
                            "name": (providers[provider].get(isin) or base.get(isin) or {}).get("name", isin),
                            "symbol": (providers[provider].get(isin) or base.get(isin) or {}).get("symbol"),
                            "currency": (providers[provider].get(isin) or base.get(isin) or {}).get("currency"),
                            "asset_type": (providers[provider].get(isin) or base.get(isin) or {}).get("asset_type", "equity"),
                            "status": (providers[provider].get(isin) or {}).get("status", "not_downloaded"),
                            "quote_count": len((providers[provider].get(isin) or {}).get("quotes", [])),
                        }
                        for isin in all_isins
                    ]
                    if search:
                        result = [row for row in result if search in " ".join(str(row.get(field) or "") for field in ("isin", "name", "symbol")).casefold()]
                    result.sort(key=lambda row: str(row.get("name") or row.get("isin") or "").casefold())
                    result = {"data": result[offset : offset + limit], "meta": {"total": len(result), "offset": offset, "limit": limit, "provider": provider}}
                self._json(200, result)
                return

            if parsed.path.startswith("/api/v1/security/"):
                providers = store.get()
                query = parse_qs(parsed.query)
                isin = parsed.path.rsplit("/", 1)[-1]
                provider = query.get("provider", ["yahoo"])[0]
                if provider not in providers:
                    self._json(400, {"error": "Unbekannter Kursanbieter"})
                    return
                item = providers[provider].get(isin)
                if item is None and isin in providers["yahoo"]:
                    source = providers["yahoo"][isin]
                    item = {"isin": isin, "name": source.get("name"), "symbol": source.get("symbol"), "currency": source.get("currency"), "provider": provider, "status": "not_downloaded", "quotes": []}
                if item is None:
                    self._json(404, {"error": "ISIN nicht gefunden"})
                    return
                item = _correct_yahoo_item(isin, provider, item)
                self._json(200, item)
                return

            if parsed.path == "/api/v1/prices":
                providers = store.get()
                query = parse_qs(parsed.query)
                isin = query.get("isin", [""])[0]
                provider = query.get("provider", ["yahoo"])[0]
                interval = query.get("interval", ["daily"])[0]
                if provider not in providers or not isin:
                    self._json(400, {"error": "provider und isin müssen gültig angegeben sein."})
                    return
                if interval not in {"daily", "hourly", "weekly", "monthly"}:
                    self._json(400, {"error": "interval muss daily, hourly, weekly oder monthly sein."})
                    return
                if interval == "hourly" and provider != "twelve_data":
                    self._json(400, {"error": "Stündliche Kurse sind nur für Twelve Data verfügbar."})
                    return
                item = providers[provider].get(isin)
                if item is None:
                    base = providers["yahoo"].get(isin)
                    if base is None:
                        self._remember_unknown(isin)
                        self._json(404, {"error": "ISIN nicht gefunden"})
                        return
                    item = {"isin": isin, "name": base.get("name"), "symbol": base.get("symbol"), "currency": base.get("currency"), "provider": provider, "status": "not_downloaded", "quotes": []}
                if interval == "hourly":
                    rows = item.get("intraday_quotes", [])
                elif provider == "alpha_vantage" and interval != "daily":
                    rows = (item.get("series") or {}).get(interval, [])
                else:
                    rows = item.get("quotes", [])
                    rows = _correct_yahoo_price_units(isin, provider, rows)
                    if interval != "daily":
                        rows = _aggregate_quotes(rows, interval)
                try:
                    rows, meta = _api_window(rows, query)
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                    return
                self._json(200, {"isin": isin, "name": item.get("name"), "asset_type": item.get("asset_type", "equity"), "provider": provider, "symbol": item.get("symbol"), "currency": item.get("currency"), "live_quote": item.get("live_quote"), "status": item.get("status", "not_downloaded"), "data": rows, "meta": meta})
                return

            if parsed.path == "/api/v1/previous-close":
                yahoo = store.get().get("yahoo", {})
                query = parse_qs(parsed.query)
                requested_date = query.get("date", [(datetime.now(BERLIN_TZ).date() - timedelta(days=1)).isoformat()])[0]
                try:
                    cutoff = datetime.strptime(requested_date, "%Y-%m-%d").date().isoformat()
                except ValueError:
                    self._json(400, {"error": "date muss ein Datum im Format YYYY-MM-DD sein."})
                    return
                isin_filter = query.get("isin", [""])[0]
                securities = [yahoo[isin_filter]] if isin_filter in yahoo else list(yahoo.values()) if not isin_filter else []
                if isin_filter and not securities:
                    self._json(404, {"error": "ISIN nicht gefunden"})
                    return
                rows = []
                for item in securities:
                    isin = item.get("isin")
                    quotes = _correct_yahoo_price_units(isin, "yahoo", item.get("quotes", []))
                    quote = next((row for row in reversed(quotes) if row.get("date") and row["date"] <= cutoff and row.get("close") is not None), None)
                    if quote is None:
                        continue
                    rows.append({
                        "isin": isin, "name": item.get("name"), "symbol": item.get("symbol"),
                        "currency": item.get("currency"), "date": quote["date"],
                        "close": quote.get("close"), "adjusted_close": quote.get("adjusted_close"),
                    })
                rows.sort(key=lambda row: row.get("isin") or "")
                try:
                    schedule = json.loads(PREVIOUS_CLOSE_STATE_FILE.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    schedule = None
                self._json(200, {
                    "provider": "yahoo", "requested_date": cutoff, "count": len(rows), "data": rows,
                    "scheduled_update": schedule,
                })
                return

            if parsed.path == "/api/v1/fx":
                store.get()
                query = parse_qs(parsed.query)
                currency = query.get("currency", [""])[0].upper()
                rows = [row for row in store.ecb if not currency or row.get("currency") == currency]
                try:
                    rows, meta = _api_window(rows, query)
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                    return
                self._json(200, {"provider": "ecb", "base": "EUR", "unit": "Fremdwährung pro EUR", "data": rows, "meta": meta})
                return

            if parsed.path == "/api/v1/dividends/outlook":
                import divvydiary_symbols_scheduler

                query = parse_qs(parsed.query)
                isins = [value.strip().upper() for item in query.get("isin", []) for value in item.split(",") if value.strip()]
                self._json(200, {"provider": "divvydiary", **divvydiary_symbols_scheduler.load(isins or None)})
                return

            if parsed.path == "/api/v1/dividends":
                store.get()
                query = parse_qs(parsed.query)
                try:
                    rows, meta = _api_window(store.divvydiary, query)
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                    return
                self._json(200, {"provider": "divvydiary", "data": rows, "meta": meta})
                return

            if parsed.path == "/api/v1/data":
                providers = store.get()
                query = parse_qs(parsed.query)
                provider = query.get("provider", [""])[0].casefold()
                dataset = query.get("dataset", ["all"])[0].casefold()
                isin = query.get("isin", [""])[0]
                if not provider:
                    self._json(400, {"error": "provider ist erforderlich; siehe /api/v1/providers."})
                    return
                if provider == "all":
                    self._json(200, {"providers": providers, "ecb": {"rates": store.ecb}, "divvydiary": {"calendar": store.divvydiary}, "eodhd": {"news": store.eodhd_news}})
                    return
                if provider == "ecb":
                    currency = query.get("currency", [""])[0].upper()
                    rows = [row for row in store.ecb if not currency or row.get("currency") == currency]
                    try:
                        rows, meta = _api_window(rows, query)
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
                        return
                    self._json(200, {"provider": "ecb", "dataset": "fx", "data": rows, "meta": meta})
                    return
                if provider == "divvydiary":
                    try:
                        rows, meta = _api_window(store.divvydiary, query)
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
                        return
                    self._json(200, {"provider": provider, "dataset": "calendar", "data": rows, "meta": meta})
                    return
                if provider not in providers:
                    self._json(400, {"error": "Unbekannter Kursanbieter"})
                    return
                if dataset == "news" and provider != "eodhd":
                    self._json(400, {"error": "Nachrichten sind für EODHD verfügbar."})
                    return
                if dataset == "news":
                    rows = store.eodhd_news
                    if isin:
                        rows = [row for row in rows if isin in row.get("isins", [])]
                elif isin:
                    item = providers[provider].get(isin)
                    if item is None and dataset != "all":
                        self._json(404, {"error": "ISIN nicht gefunden oder dieser Anbieter hat das Wertpapier noch nicht gespeichert."})
                        return
                    item = item or {"isin": isin, "status": "not_downloaded", "quotes": []}
                    if dataset == "all":
                        item = _correct_yahoo_item(isin, provider, item)
                        self._json(200, {"provider": provider, "isin": isin, "data": item})
                        return
                    if dataset == "actions":
                        rows = item.get("corporate_actions", {})
                    elif dataset in {"dividends", "splits"}:
                        rows = (item.get("corporate_actions") or {}).get(dataset, [])
                    elif dataset == "weekly" or dataset == "monthly":
                        rows = (item.get("series") or {}).get(dataset, [])
                    elif dataset == "live":
                        self._json(200, {"provider": provider, "isin": isin, "dataset": dataset, "data": item.get("live_quote", {})})
                        return
                    elif dataset in item:
                        rows = item[dataset]
                    else:
                        self._json(400, {"error": "Unbekannter Datensatz. Für alle Felder dataset=all verwenden.", "available": sorted(item.keys())})
                        return
                elif dataset == "all":
                    all_rows = [_correct_yahoo_item(row.get("isin", ""), provider, row) for row in providers[provider].values()]
                    self._json(200, {"provider": provider, "data": all_rows})
                    return
                elif dataset in {"quotes", "actions", "dividends", "splits", "live", "sentiment", "news_word_weights", "weekly", "monthly", "fundamentals"}:
                    rows = []
                    for security_isin, item in providers[provider].items():
                        if dataset == "actions":
                            value = item.get("corporate_actions", {})
                        elif dataset in {"dividends", "splits"}:
                            value = (item.get("corporate_actions") or {}).get(dataset, [])
                        elif dataset == "live":
                            value = item.get("live_quote", {})
                        elif dataset in {"weekly", "monthly"}:
                            value = (item.get("series") or {}).get(dataset, [])
                        else:
                            value = item.get(dataset, [])
                        if isinstance(value, list):
                            rows.extend({**row, "isin": security_isin} if isinstance(row, dict) else {"isin": security_isin, "value": row} for row in value)
                        elif value:
                            rows.append({"isin": security_isin, "value": value})
                else:
                    self._json(400, {"error": "Unbekannter Datensatz. Für alle Felder dataset=all verwenden."})
                    return
                if not isinstance(rows, list):
                    self._json(200, {"provider": provider, "dataset": dataset, "data": rows})
                    return
                if dataset in {"quotes", "weekly", "monthly"}:
                    if isin:
                        rows = _correct_yahoo_price_units(isin, provider, rows)
                    elif provider == "yahoo":
                        rows = [_correct_yahoo_price_units(row.get("isin", ""), provider, [row])[0] for row in rows]
                try:
                    rows, meta = _api_window(rows, query)
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                    return
                self._json(200, {"provider": provider, "dataset": dataset, "isin": isin or None, "data": rows, "meta": meta})
                return

            if parsed.path == "/api/securities":
                providers = store.get()
                base_securities = providers.get("yahoo", {})
                all_isins = set(base_securities)
                for provider_data in providers.values():
                    all_isins.update(provider_data)
                provider = parse_qs(parsed.query).get("provider", ["yahoo"])[0]
                if provider not in providers:
                    self._json(400, {"error": "Unbekannter Kursanbieter"})
                    return
                provider_securities = providers[provider]
                result = [
                    {
                        "isin": base_securities.get(isin, provider_securities.get(isin, {})).get("isin", isin),
                        "name": base_securities.get(isin, provider_securities.get(isin, {})).get("name", isin),
                        "symbol": (provider_securities.get(isin) or {}).get("symbol"),
                        "currency": (provider_securities.get(isin) or {}).get("currency"),
                        "asset_type": (provider_securities.get(isin) or base_securities.get(isin) or {}).get("asset_type", "equity"),
                        "status": (provider_securities.get(isin) or {}).get("status", "not_downloaded"),
                        "quote_count": len((provider_securities.get(isin) or {}).get("quotes", [])),
                    }
                    for isin in all_isins
                ]
                result.sort(key=lambda item: item["name"].casefold())
                self._json(200, result)
                return

            if parsed.path == "/api/fx":
                store.get()
                query = parse_qs(parsed.query)
                currency = query.get("currency", [""])[0].upper()
                rates = [row for row in store.ecb if not currency or row.get("currency") == currency]
                self._json(200, {"provider": "EZB", "base": "EUR", "unit": "Fremdwährung pro EUR", "rates": rates})
                return

            if parsed.path == "/api/dividends":
                store.get()
                provider = parse_qs(parsed.query).get("provider", ["divvydiary"])[0]
                if provider == "divvydiary":
                    self._json(200, store.divvydiary)
                    return
                self._json(400, {"error": "Unbekannter Dividendenkalender"})
                return

            if parsed.path == "/api/prices":
                providers = store.get()
                base_securities = providers.get("yahoo", {})
                query = parse_qs(parsed.query)
                isin = query.get("isin", [""])[0]
                provider = query.get("provider", ["yahoo"])[0]
                requested_provider = provider
                interval = query.get("interval", ["daily"])[0]
                if interval not in {"daily", "hourly", "weekly", "monthly"}:
                    self._json(400, {"error": "Unbekannter Kursintervall"})
                    return
                if interval == "hourly" and provider != "twelve_data":
                    self._json(400, {"error": "Stündliche Kurse sind nur für Twelve Data verfügbar."})
                    return
                if provider not in providers:
                    self._json(400, {"error": "Unbekannter Kursanbieter"})
                    return
                fallback_from_date = None
                if interval == "daily":
                    provider, fallback_from_date = _freshest_daily_source(providers, isin, provider)
                item = providers[provider].get(isin)
                base = base_securities.get(isin)
                if item is None and base is None:
                    self._remember_unknown(isin)
                    self._json(404, {"error": "Wertpapier nicht gefunden"})
                    return
                if item is None:
                    item = {
                        "isin": isin,
                        "name": base.get("name"),
                        "provider": provider,
                        "status": "not_downloaded",
                        "quotes": [],
                    }
                if interval == "hourly":
                    quotes = item.get("intraday_quotes", [])
                elif provider == "alpha_vantage":
                    if interval == "daily":
                        quotes = item.get("quotes", [])
                    else:
                        quotes = (item.get("series") or {}).get(interval, [])
                else:
                    quotes = _correct_yahoo_price_units(isin, provider, item.get("quotes", []))
                    if interval != "daily":
                        quotes = _aggregate_quotes(quotes, interval)
                self._json(
                    200,
                    {
                        "isin": item["isin"],
                        "name": item.get("name"),
                        "asset_type": item.get("asset_type", "equity"),
                        "symbol": item.get("symbol"),
                        "currency": item.get("currency"),
                        "live_quote": base.get("live_quote") if requested_provider == "yahoo" and base else item.get("live_quote"),
                        "provider": item.get("provider"),
                        "requested_provider": requested_provider,
                        "automatic_fallback": provider != requested_provider,
                        "fallback_from_latest_date": fallback_from_date,
                        "fetched_at_utc": item.get("fetched_at_utc"),
                        "status": item.get("status"),
                        "quotes": [
                            [quote.get("datetime", quote["date"]), quote.get("close"), quote.get("adjusted_close")]
                            for quote in quotes
                        ],
                        "interval": interval,
                    },
                )
                return

            if parsed.path == "/api/actions":
                providers = store.get()
                query = parse_qs(parsed.query)
                isin = query.get("isin", [""])[0]
                provider = query.get("provider", ["yahoo"])[0]
                item = providers.get(provider, {}).get(isin)
                if item is None:
                    self._json(404, {"error": "Wertpapier oder Kursanbieter nicht gefunden"})
                    return
                self._json(200, item.get("corporate_actions", {}))
                return

            if parsed.path == "/api/sentiment":
                query = parse_qs(parsed.query)
                isin = query.get("isin", [""])[0]
                provider = query.get("provider", ["eodhd"])[0]
                if provider != "eodhd":
                    self._json(400, {"error": "Sentiment ist für diesen Kursanbieter nicht verfügbar"})
                    return
                item = store.get().get(provider, {}).get(isin)
                if item is None:
                    self._json(404, {"error": "Wertpapier oder Kursanbieter nicht gefunden"})
                    return
                self._json(200, item.get("sentiment", []))
                return

            if parsed.path == "/api/live":
                query = parse_qs(parsed.query)
                isin = query.get("isin", [""])[0]
                provider = query.get("provider", ["eodhd"])[0]
                if provider not in {"eodhd", "finnhub", "sifting", "twelve_data", "coingecko", "yahoo"}:
                    self._json(400, {"error": "Verzögerte Notierungen sind für diesen Kursanbieter nicht verfügbar"})
                    return
                item = store.get().get(provider, {}).get(isin)
                if item is None:
                    self._json(404, {"error": "Wertpapier oder Kursanbieter nicht gefunden"})
                    return
                self._json(200, item.get("live_quote", {}))
                return

            if parsed.path == "/api/news":
                query = parse_qs(parsed.query)
                isin = query.get("isin", [""])[0]
                provider = query.get("provider", ["eodhd"])[0]
                if provider != "eodhd":
                    self._json(400, {"error": "Nachrichten sind für diesen Kursanbieter nicht verfügbar"})
                    return
                store.get()
                articles = store.eodhd_news
                if isin:
                    articles = [article for article in articles if isin in article.get("isins", [])]
                self._json(200, articles)
                return

            if parsed.path == "/api/news-word-weights":
                query = parse_qs(parsed.query)
                isin = query.get("isin", [""])[0]
                provider = query.get("provider", ["eodhd"])[0]
                if provider != "eodhd":
                    self._json(400, {"error": "News-Wortgewichte sind für diesen Kursanbieter nicht verfügbar"})
                    return
                item = store.get().get("eodhd", {}).get(isin)
                if item is None:
                    self._json(404, {"error": "Wertpapier oder Kursanbieter nicht gefunden"})
                    return
                self._json(200, item.get("news_word_weights", []))
                return

            self._send(404, "text/plain; charset=utf-8", b"Nicht gefunden")

        def log_message(self, format: str, *args: Any) -> None:
            logging.getLogger("portman").info("HTTP %s", format % args)

    return Handler


def main() -> None:
    logger = configure_logging()
    parser = argparse.ArgumentParser(description="Lokaler Portman-Kursserver")
    parser.add_argument("--host", default="127.0.0.1", help="Standard: nur dieser Rechner")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--auto-fetch", action="store_true", help="Alle konfigurierten Anbieter im Hintergrund abrufen")
    parser.add_argument("--fetch-interval-hours", type=float, default=24.0)
    args = parser.parse_args()

    migrate_depotstand()
    try:
        store = DataStore()
    except (OSError, json.JSONDecodeError) as error:
        parser.error(str(error))

    server = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    status(logging.INFO, f"Portman-Kursserver gestartet: http://{args.host}:{args.port}")
    status(logging.INFO, f"{len(store.yahoo)} Wertpapiere aus {DATA_FILE} geladen.")
    if not os.environ.get("GOTIFY_APP_TOKEN"):
        logger.warning("Gotify-Push deaktiviert: GOTIFY_APP_TOKEN ist nicht gesetzt.")
    else:
        send_gotify("Portman-Datenserver gestartet", f"Webserver lauscht auf {args.host}:{args.port}.", priority=3)
    if args.auto_fetch:
        # Anbieter brauchen Stammdaten statt der großen Yahoo-Kurshistorie.
        os.environ["PORTMAN_SECURITY_CATALOG"] = str(write_catalog(store.yahoo))
        start_fetcher(args.fetch_interval_hours)
        start_previous_close_scheduler()
        start_hourly_quotes_scheduler(store)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        status(logging.INFO, "Portman-Kursserver wird beendet.")
    finally:
        server.server_close()
        status(logging.INFO, "Portman-Kursserver beendet.")


if __name__ == "__main__":
    main()
