"""Kleiner, read-only Webserver für die lokal gespeicherten Yahoo-Kurse."""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from status_log import configure_logging, send_gotify, status


ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
DATA_FILE = DATA_DIR / "yahoo_initial_prices.json"
ALPHA_VANTAGE_FILE = DATA_DIR / "alpha_vantage_prices.json"
EODHD_FILE = DATA_DIR / "eodhd_prices.json"
LEEWAY_FILE = DATA_DIR / "leeway_prices.json"
ECB_FILE = DATA_DIR / "ecb_fx_rates.json"
FINNHUB_FILE = DATA_DIR / "finnhub_prices.json"
SIFTING_FILE = DATA_DIR / "sifting_prices.json"
QUANDL_FILE = DATA_DIR / "quandl_prices.json"
DIVVYDIARY_FILE = DATA_DIR / "divvydiary_calendar.ics"
WEB_DIR = ROOT / "web"


def load_yahoo_data() -> dict[str, Any]:
    if not DATA_FILE.is_file():
        raise FileNotFoundError(
            f"Kursdatei fehlt: {DATA_FILE}. Zuerst python src/yahoo_initial_fetch.py ausführen."
        )
    with DATA_FILE.open(encoding="utf-8") as stream:
        data = json.load(stream)
    return {item["isin"]: item for item in data.get("securities", [])}


def load_alpha_data() -> dict[str, Any]:
    if not ALPHA_VANTAGE_FILE.is_file():
        return {}
    with ALPHA_VANTAGE_FILE.open(encoding="utf-8") as stream:
        data = json.load(stream)
    return {item["isin"]: item for item in data.get("securities", [])}


def load_eodhd_data() -> dict[str, Any]:
    if not EODHD_FILE.is_file():
        return {}
    with EODHD_FILE.open(encoding="utf-8") as stream:
        data = json.load(stream)
    return {item["isin"]: item for item in data.get("securities", [])}


def load_eodhd_news() -> list[dict[str, Any]]:
    if not EODHD_FILE.is_file():
        return []
    with EODHD_FILE.open(encoding="utf-8") as stream:
        return json.load(stream).get("news", [])


def load_provider_data(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as stream:
        data = json.load(stream)
    return {item["isin"]: item for item in data.get("securities", [])}


class DataStore:
    """Hält die Kursdateien im Speicher und lädt Änderungen neu."""

    def __init__(self) -> None:
        self.yahoo = load_yahoo_data()
        self.alpha_vantage = load_alpha_data()
        self.alpha_mtime = self._mtime(ALPHA_VANTAGE_FILE)
        self.eodhd = load_eodhd_data()
        self.eodhd_news = load_eodhd_news()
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
        with ECB_FILE.open(encoding="utf-8") as stream:
            return json.load(stream).get("rates", [])

    @staticmethod
    def _mtime(path: Path) -> int | None:
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return None

    def get(self) -> dict[str, dict[str, Any]]:
        with self.lock:
            current_mtime = self._mtime(ALPHA_VANTAGE_FILE)
            if current_mtime != self.alpha_mtime:
                self.alpha_vantage = load_alpha_data()
                self.alpha_mtime = current_mtime
            current_mtime = self._mtime(EODHD_FILE)
            if current_mtime != self.eodhd_mtime:
                self.eodhd = load_eodhd_data()
                self.eodhd_news = load_eodhd_news()
                self.eodhd_mtime = current_mtime
            current_mtime = self._mtime(LEEWAY_FILE)
            if current_mtime != self.leeway_mtime:
                self.leeway = load_provider_data(LEEWAY_FILE)
                self.leeway_mtime = current_mtime
            current_mtime = self._mtime(ECB_FILE)
            if current_mtime != self.ecb_mtime:
                self.ecb = self._load_ecb()
                self.ecb_mtime = current_mtime
            for name, file_path in (("finnhub", FINNHUB_FILE), ("sifting", SIFTING_FILE), ("quandl", QUANDL_FILE)):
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
            }


def start_fetcher(interval_hours: float) -> None:
    providers = (
        ("Alpha Vantage", "alpha_scheduler.py", "ALPHA_VANTAGE_API_KEY"),
        ("EODHD", "eodhd_scheduler.py", "EODHD_API_KEY"),
        ("Leeway", "leeway_scheduler.py", "LEEWAY_API_KEY"),
        ("EZB", "ecb_fetch.py", None),
        ("Finnhub", "finnhub_scheduler.py", "FINNHUB_API_KEY"),
        ("Sifting", "sifting_scheduler.py", "SIFTING_API_KEY"),
        ("Nasdaq Data Link", "quandl_scheduler.py", "NASDAQ_DATA_LINK_API_KEY"),
        ("DivvyDiary", "divvydiary_scheduler.py", "DIVVYDIARY_ICAL_URL"),
    )

    def loop() -> None:
        while True:
            cycle_started = time.monotonic()
            completed = failed = 0
            waiting: list[str] = []
            status(logging.INFO, "Anbieter-Abrufrunde gestartet; Fetcher laufen nacheinander, um RAM-Spitzen zu vermeiden.")
            for provider, script_name, env_name in providers:
                if env_name and not os.environ.get(env_name):
                    waiting.append(provider)
                    status(logging.WARNING, f"{provider}: Abruf übersprungen; Umgebungsvariable {env_name} fehlt.")
                    continue

                status(logging.INFO, f"{provider}: Abruf gestartet.")
                started = time.monotonic()
                try:
                    process = subprocess.Popen(
                        [sys.executable, str(ROOT / script_name)],
                        cwd=ROOT,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1,
                    )
                    assert process.stdout is not None
                    for line in process.stdout:
                        line = line.rstrip()
                        if line:
                            status(logging.INFO, f"[{provider}] {line}")
                    return_code = process.wait()
                    duration = time.monotonic() - started
                    if return_code == 0:
                        completed += 1
                        status(
                            logging.INFO,
                            f"{provider}: Abruf erfolgreich beendet nach {duration:.0f} Sekunden (Exit 0).",
                            notify_title="Portman: Abruf abgeschlossen",
                            priority=2,
                        )
                    else:
                        failed += 1
                        status(
                            logging.ERROR,
                            f"{provider}: Abruf fehlgeschlagen nach {duration:.0f} Sekunden (Exit {return_code}).",
                            notify_title="Portman: Abruffehler",
                            priority=8,
                        )
                except OSError as error:
                    failed += 1
                    status(
                        logging.ERROR,
                        f"{provider}: Fetcher konnte nicht gestartet werden ({type(error).__name__}: {error}).",
                        notify_title="Portman: Fetcher-Startfehler",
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
            if interval_hours > 0:
                time.sleep(max(1.0, interval_hours * 3600))

    threading.Thread(target=loop, name="provider-fetcher", daemon=True).start()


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
            "/api/v1/securities": {"get": {"summary": "Wertpapierliste abfragen", "parameters": [query("provider", "Anbieter-ID oder all"), query("q", "Suche nach ISIN, Name oder Symbol"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}},
            "/api/v1/security/{isin}": {"get": {"summary": "Alle lokal gespeicherten Daten eines Wertpapiers abrufen", "parameters": [{"name": "isin", "in": "path", "required": True, "schema": {"type": "string"}}, query("provider", "Anbieter-ID")], "responses": {"200": ok, "404": {"description": "ISIN nicht gefunden"}}}},
            "/api/v1/prices": {"get": {"summary": "Kurse mit Zeitraum und Intervall abfragen", "parameters": [query("isin", "ISIN", True), query("provider", "Anbieter-ID"), query("from", "Startdatum YYYY-MM-DD"), query("to", "Enddatum YYYY-MM-DD"), query("interval", "daily, weekly oder monthly"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}},
            "/api/v1/data": {"get": {"summary": "Datensatz eines Anbieters abfragen", "parameters": [query("provider", "Anbieter-ID, ecb, divvydiary oder all", True), query("dataset", "all, quotes, actions, dividends, splits, live, sentiment, news, news_word_weights, fx oder calendar"), query("isin", "Optionaler Wertpapierfilter"), query("currency", "Währungsfilter für EZB"), query("from", "Startdatum YYYY-MM-DD"), query("to", "Enddatum YYYY-MM-DD"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}},
            "/api/v1/fx": {"get": {"summary": "EZB-Wechselkurse abrufen", "parameters": [query("currency", "ISO-Währungscode"), query("from", "Startdatum YYYY-MM-DD"), query("to", "Enddatum YYYY-MM-DD"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}},
            "/api/v1/dividends": {"get": {"summary": "Importierte DivvyDiary-Termine abrufen", "parameters": [query("from", "Startdatum YYYY-MM-DD"), query("to", "Enddatum YYYY-MM-DD"), query("limit", "Maximal 5000 Zeilen"), query("offset", "Ergebnisoffset")], "responses": {"200": ok}}},
        },
    }


def make_handler(store: DataStore) -> type[BaseHTTPRequestHandler]:

    class Handler(BaseHTTPRequestHandler):
        server_version = "PortmanKursserver/0.1"

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
            self._send(status, "application/json; charset=utf-8", body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/":
                try:
                    body = (WEB_DIR / "index.html").read_bytes()
                except OSError:
                    self._send(500, "text/plain; charset=utf-8", b"Weboberflaeche fehlt")
                    return
                self._send(200, "text/html; charset=utf-8", body)
                return

            if parsed.path == "/howto":
                try:
                    body = (WEB_DIR / "howto.html").read_bytes()
                except OSError:
                    self._send(500, "text/plain; charset=utf-8", b"Howto fehlt")
                    return
                self._send(200, "text/html; charset=utf-8", body)
                return

            if parsed.path == "/install":
                try:
                    body = (WEB_DIR / "installation.html").read_bytes()
                except OSError:
                    self._send(500, "text/plain; charset=utf-8", b"Installationsanleitung fehlt")
                    return
                self._send(200, "text/html; charset=utf-8", body)
                return

            if parsed.path == "/dividends":
                try:
                    body = (WEB_DIR / "dividends.html").read_bytes()
                except OSError:
                    self._send(500, "text/plain; charset=utf-8", b"Dividendenkalender fehlt")
                    return
                self._send(200, "text/html; charset=utf-8", body)
                return

            if parsed.path == "/api/v1/docs":
                try:
                    body = (WEB_DIR / "api.html").read_bytes()
                except OSError:
                    self._send(500, "text/plain; charset=utf-8", b"API-Dokumentation fehlt")
                    return
                self._send(200, "text/html; charset=utf-8", body)
                return

            if parsed.path in {"/api/v1", "/api/v1/"}:
                self._json(200, {"name": "Portman Datenserver API", "version": "1.0.0", "openapi": "/api/v1/openapi.json", "docs": "/api/v1/docs", "status": "/api/v1/status", "providers": "/api/v1/providers", "data": "/api/v1/data"})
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
                }
                self._json(200, {
                    "status": "ok",
                    "providers": {
                        name: {
                            "securities": len(providers.get(name, {})),
                            "quotes": sum(len(item.get("quotes", [])) for item in providers.get(name, {}).values()),
                            "file_bytes": path.stat().st_size if path.is_file() else 0,
                            "updated_at": datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat() if path.is_file() else None,
                        }
                        for name, path in files.items()
                    },
                    "ecb_rates": len(store.ecb),
                    "divvydiary_events": len(store.divvydiary),
                    "eodhd_news": len(store.eodhd_news),
                })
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
                if interval not in {"daily", "weekly", "monthly"}:
                    self._json(400, {"error": "interval muss daily, weekly oder monthly sein."})
                    return
                item = providers[provider].get(isin)
                if item is None:
                    base = providers["yahoo"].get(isin)
                    if base is None:
                        self._json(404, {"error": "ISIN nicht gefunden"})
                        return
                    item = {"isin": isin, "name": base.get("name"), "symbol": base.get("symbol"), "currency": base.get("currency"), "provider": provider, "status": "not_downloaded", "quotes": []}
                if provider == "alpha_vantage" and interval != "daily":
                    rows = (item.get("series") or {}).get(interval, [])
                else:
                    rows = item.get("quotes", [])
                    if interval != "daily":
                        rows = _aggregate_quotes(rows, interval)
                try:
                    rows, meta = _api_window(rows, query)
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                    return
                self._json(200, {"isin": isin, "provider": provider, "symbol": item.get("symbol"), "currency": item.get("currency"), "status": item.get("status", "not_downloaded"), "data": rows, "meta": meta})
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
                    self._json(200, {"provider": provider, "data": list(providers[provider].values())})
                    return
                elif dataset in {"quotes", "actions", "dividends", "splits", "live", "sentiment", "news_word_weights", "weekly", "monthly"}:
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
                interval = query.get("interval", ["daily"])[0]
                if interval not in {"daily", "weekly", "monthly"}:
                    self._json(400, {"error": "Unbekannter Kursintervall"})
                    return
                if provider not in providers:
                    self._json(400, {"error": "Unbekannter Kursanbieter"})
                    return
                item = providers[provider].get(isin)
                base = base_securities.get(isin)
                if item is None and base is None:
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
                if provider == "alpha_vantage":
                    if interval == "daily":
                        quotes = item.get("quotes", [])
                    else:
                        quotes = (item.get("series") or {}).get(interval, [])
                else:
                    quotes = item.get("quotes", [])
                    if interval != "daily":
                        quotes = _aggregate_quotes(quotes, interval)
                self._json(
                    200,
                    {
                        "isin": item["isin"],
                        "name": item.get("name"),
                        "symbol": item.get("symbol"),
                        "currency": item.get("currency"),
                        "provider": item.get("provider"),
                        "fetched_at_utc": item.get("fetched_at_utc"),
                        "status": item.get("status"),
                        "quotes": [
                            [quote["date"], quote.get("close"), quote.get("adjusted_close")]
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
                if provider not in {"eodhd", "finnhub", "sifting"}:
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
        start_fetcher(args.fetch_interval_hours)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        status(logging.INFO, "Portman-Kursserver wird beendet.")
    finally:
        server.server_close()
        status(logging.INFO, "Portman-Kursserver beendet.")


if __name__ == "__main__":
    main()
