"""Infrastrukturclient für explizite OpenFIGI-Instrumentvorschläge mit lokalem Zwischenspeicher.

Der Client speichert keine Instrumente. Onlineabruf und Cachepfad werden vom Anwendungskomponierer
festgelegt; ohne explizit aktivierten Client bleibt die Anwendung offline.
"""
from dataclasses import asdict, dataclass
from collections import deque
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from portman_v10.infrastructure.gleif import normalize_isin

OPENFIGI_URL = "http://gotify:8765/api/v1/openfigi/mapping"
FOUND_TTL_SECONDS = 30 * 24 * 3600
MISSING_TTL_SECONDS = 7 * 24 * 3600
FETCH_TIMEOUT_SECONDS = 10
# OpenFIGI-Grenzen je Anfrage: ohne Schlüssel 10 Kennungen, mit Schlüssel 100.
JOBS_PER_REQUEST = 10
JOBS_PER_REQUEST_WITH_KEY = 100
REQUESTS_PER_MINUTE = 25
REQUESTS_PER_MINUTE_WITH_KEY = 250
RATE_LIMIT_WINDOW_SECONDS = 60
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
# Deutsche Handelsplätze zuerst, damit der Name zur hiesigen Notierung passt.
PREFERRED_EXCHANGES = ("GR", "GY", "GF", "GD")
_WKN = re.compile(r"[A-Z0-9]{6}")


def lookup_enabled(environ=os.environ) -> bool:
    return environ.get("PORTMAN_V10_ONLINE_LOOKUP", "1").strip().lower() not in {"0", "false", "nein", "aus", "off"}


def normalize_wkn(value: str | None) -> str | None:
    text = "".join((value or "").split()).upper()
    return text if _WKN.fullmatch(text) else None


@dataclass(frozen=True, slots=True)
class Suggestion:
    name: str
    asset_type: str | None  # Wert aus INSTRUMENT_TYPE_LABELS oder None, wenn nicht eindeutig
    ticker: str | None
    figi: str | None
    security_type: str | None
    identifier: str  # „ISIN US0378331005“ bzw. „WKN 865985“
    exch_code: str | None = None  # Börsenplatz des gewählten Eintrags, Kontext für FIGI/Ticker


@dataclass(frozen=True, slots=True)
class LookupResult:
    suggestion: Suggestion | None = None
    message: str | None = None  # Hinweis, wenn kein Vorschlag (unbekannt, Grenze, nicht erreichbar)


def asset_type_from(entry: dict) -> str | None:
    """OpenFIGI-Wertpapiertyp → Instrumentart; Unklares bleibt offen statt geraten."""
    security_type = entry.get("securityType") or ""
    security_type2 = entry.get("securityType2") or ""
    if security_type == "ETP":
        if entry.get("marketSector") == "Comdty" or "Commodity" in security_type2:
            return "etc"
        return "ETF" if security_type2 in {"Mutual Fund", "ETP"} else None
    if security_type2 in {"Common Stock", "Preference", "Depositary Receipt"} or security_type in {"Common Stock", "ADR", "Preference"}:
        return "stock"
    return None


def suggestion_from(data: list[dict], identifier: str) -> Suggestion | None:
    entries = [entry for entry in data if isinstance(entry, dict) and entry.get("name")]
    if not entries:
        return None
    chosen = next((entry for code in PREFERRED_EXCHANGES for entry in entries if entry.get("exchCode") == code), entries[0])
    return Suggestion(
        name=str(chosen["name"]).strip(),
        asset_type=asset_type_from(chosen),
        ticker=chosen.get("ticker"),
        figi=chosen.get("figi"),
        security_type=chosen.get("securityType2") or chosen.get("securityType"),
        identifier=identifier,
        exch_code=chosen.get("exchCode"),
    )


def fetch_remote(jobs: list[tuple[str, str]], api_key: str | None = None) -> tuple[int, object]:
    """Eine Anfrage mit mehreren Kennungen; (HTTP-Status, JSON-Liste in Auftragsreihenfolge), 0 bei Netzfehler."""
    headers = {"Content-Type": "application/json", "User-Agent": "portman-v10"}
    base = os.environ.get("PORTMAN_V10_DATASERVER_URL", "http://gotify:8765").rstrip("/")
    endpoint = base + "/api/v1/openfigi/mapping"
    body = json.dumps([{"idType": id_type, "idValue": value} for id_type, value in jobs]).encode("ascii")
    try:
        with urlopen(Request(endpoint, data=body, headers=headers, method="POST"), timeout=FETCH_TIMEOUT_SECONDS) as response:  # noqa: S310 - feste https-Quelle
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                return 0, None
            return response.status, json.loads(raw)
    except HTTPError as error:
        return error.code, None
    except (URLError, OSError, TimeoutError, ValueError):
        return 0, None


UNREACHABLE = "OpenFIGI ist gerade nicht erreichbar; die Maske kann normal ausgefüllt werden."
RATE_LIMITED = "OpenFIGI-Anfragegrenze erreicht; bitte nach Ablauf des 60-Sekunden-Fensters erneut versuchen."


class FigiLookup:
    def __init__(self, root: Path, fetcher=None, clock=time.time, enabled: bool = True, api_key: str | None = None,
                 request_clock=time.monotonic):
        self.root = Path(root)
        self.enabled = enabled
        self._fetch = fetcher or (lambda jobs: fetch_remote(jobs, api_key))
        self._chunk = JOBS_PER_REQUEST_WITH_KEY if api_key else JOBS_PER_REQUEST
        self._request_limit = REQUESTS_PER_MINUTE_WITH_KEY if api_key else REQUESTS_PER_MINUTE
        self._clock = clock
        self._request_clock = request_clock
        self._request_times = deque()
        self._lock = Lock()

    def _take_request_slot(self) -> bool:
        now = self._request_clock()
        while self._request_times and now - self._request_times[0] >= RATE_LIMIT_WINDOW_SECONDS:
            self._request_times.popleft()
        if len(self._request_times) >= self._request_limit:
            return False
        self._request_times.append(now)
        return True

    @staticmethod
    def key(isin: str | None, wkn: str | None) -> tuple[str, str, str] | None:
        """(idType, Wert, Anzeige) – ISIN hat Vorrang vor WKN."""
        if isin:
            try:
                value = normalize_isin(isin)
            except ValueError:
                value = None
            if value:
                return "ID_ISIN", value, f"ISIN {value}"
        if normalize_wkn(wkn):
            value = normalize_wkn(wkn)
            return "ID_WERTPAPIER", value, f"WKN {value}"
        return None

    def _path(self, key) -> Path:
        return self.root / f"{key[0]}-{key[1]}.json"

    def _read(self, path: Path, *, stale=False) -> dict | None:
        try:
            age = self._clock() - path.stat().st_mtime
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        ttl = FOUND_TTL_SECONDS if stored.get("found") else MISSING_TTL_SECONDS
        return stored if age < ttl or (stale and stored.get("found")) else None

    def _write(self, path: Path, payload: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=self.root, prefix=".tmp-", delete=False) as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(handle.name, path)

    @staticmethod
    def _result(stored: dict, identifier: str) -> LookupResult:
        if not stored.get("found") or not stored.get("suggestion"):
            return LookupResult(message=f"OpenFIGI kennt {identifier} nicht.")
        return LookupResult(suggestion=Suggestion(**stored["suggestion"]))

    def _store_answer(self, key, answer) -> LookupResult | None:
        """Antwort zu einer Kennung speichern; None, wenn die Antwort unbrauchbar ist (nicht vermerken)."""
        if not isinstance(answer, dict):
            return None
        if isinstance(answer.get("data"), list):
            suggestion = suggestion_from(answer["data"], key[2])
            stored = {"found": suggestion is not None, "suggestion": asdict(suggestion) if suggestion else None}
        elif "warning" in answer or "error" in answer:
            stored = {"found": False, "suggestion": None}
        else:
            return None
        self._write(self._path(key), stored)
        return self._result(stored, key[2])

    def lookup_many(self, items) -> list[LookupResult]:
        """Mehrere (ISIN, WKN)-Paare; Zwischenspeicher zuerst, Rest gebündelt. Bei Abrufgrenze stoppt der Abruf."""
        items = list(items)
        if not self.enabled:
            return [LookupResult(message="Online-Abruf ist abgeschaltet (PORTMAN_V10_ONLINE_LOOKUP=0).")] * len(items)
        results: list[LookupResult | None] = [None] * len(items)
        pending: dict[tuple, list[int]] = {}
        with self._lock:
            for index, (isin, wkn) in enumerate(items):
                key = self.key(isin, wkn)
                if key is None:
                    results[index] = LookupResult(message="Für einen Vorschlag eine gültige ISIN oder WKN eingeben.")
                    continue
                stored = self._read(self._path(key))
                if stored is not None:
                    results[index] = self._result(stored, key[2])
                else:
                    pending.setdefault(key, []).append(index)
            keys = list(pending)
            stop_message = None
            for start in range(0, len(keys), self._chunk):
                chunk = keys[start:start + self._chunk]
                if stop_message is None:
                    if not self._take_request_slot():
                        stop_message = RATE_LIMITED
                    else:
                        status, payload = self._fetch([(key[0], key[1]) for key in chunk])
                        if status == 429:
                            stop_message = RATE_LIMITED
                        elif status != 200 or not isinstance(payload, list) or len(payload) != len(chunk):
                            stop_message = UNREACHABLE
                        else:
                            for key, answer in zip(chunk, payload):
                                result = self._store_answer(key, answer) or LookupResult(message=UNREACHABLE)
                                for index in pending[key]:
                                    results[index] = result
                            continue
                for key in chunk:
                    for index in pending[key]:
                        cached = self._read(self._path(key), stale=True)
                        results[index] = self._result(cached, key[2]) if cached else LookupResult(message=stop_message)
        return [result or LookupResult(message=UNREACHABLE) for result in results]

    def lookup(self, isin: str | None, wkn: str | None) -> LookupResult:
        return self.lookup_many([(isin, wkn)])[0]
