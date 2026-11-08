"""Stammdaten-Vorschläge über OpenFIGI (Abruf per ISIN oder WKN) mit Zwischenspeicher im Profil.

Nur Vorschlag zum Vorausfüllen der Instrumentmaske: Gespeichert wird weiterhin ausschließlich über
save_instrument, und Angaben aus Beleg oder Eingabe haben Vorrang. Nach außen geht nur die Kennung.
Abschaltbar mit PORTMAN_V10_ONLINE_LOOKUP=0; optionaler Schlüssel in PORTMAN_V10_OPENFIGI_KEY.
"""
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from portman_v10.web.logos import normalize_isin

OPENFIGI_URL = "https://api.openfigi.com/v3/mapping"
FOUND_TTL_SECONDS = 30 * 24 * 3600
MISSING_TTL_SECONDS = 7 * 24 * 3600
FETCH_TIMEOUT_SECONDS = 5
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
    )


def fetch_remote(id_type: str, value: str, api_key: str | None = None) -> tuple[int, object]:
    """(HTTP-Status, JSON-Antwort); Status 0 bei Netzfehler."""
    headers = {"Content-Type": "application/json", "User-Agent": "portman-v10-web"}
    if api_key:
        headers["X-OPENFIGI-APIKEY"] = api_key
    body = json.dumps([{"idType": id_type, "idValue": value}]).encode("ascii")
    try:
        with urlopen(Request(OPENFIGI_URL, data=body, headers=headers, method="POST"), timeout=FETCH_TIMEOUT_SECONDS) as response:  # noqa: S310 - feste https-Quelle
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                return 0, None
            return response.status, json.loads(raw)
    except HTTPError as error:
        return error.code, None
    except (URLError, OSError, TimeoutError, ValueError):
        return 0, None


class FigiLookup:
    def __init__(self, root: Path, fetcher=None, clock=time.time, enabled: bool = True, api_key: str | None = None):
        self.root = Path(root)
        self.enabled = enabled
        self._fetch = fetcher or (lambda id_type, value: fetch_remote(id_type, value, api_key))
        self._clock = clock
        self._lock = Lock()

    def _key(self, isin: str | None, wkn: str | None) -> tuple[str, str, str] | None:
        if normalize_isin(isin):
            value = normalize_isin(isin)
            return "ID_ISIN", value, f"ISIN {value}"
        if normalize_wkn(wkn):
            value = normalize_wkn(wkn)
            return "ID_WERTPAPIER", value, f"WKN {value}"
        return None

    def _read(self, path: Path) -> dict | None:
        try:
            if self._clock() - path.stat().st_mtime >= FOUND_TTL_SECONDS:
                return None
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if stored.get("found") is False and self._clock() - path.stat().st_mtime >= MISSING_TTL_SECONDS:
            return None
        return stored

    def _write(self, path: Path, payload: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=self.root, prefix=".tmp-", delete=False) as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(handle.name, path)

    def lookup(self, isin: str | None, wkn: str | None) -> LookupResult:
        if not self.enabled:
            return LookupResult(message="Online-Abruf ist abgeschaltet (PORTMAN_V10_ONLINE_LOOKUP=0).")
        key = self._key(isin, wkn)
        if key is None:
            return LookupResult(message="Für einen Vorschlag eine gültige ISIN oder WKN eingeben.")
        id_type, value, identifier = key
        path = self.root / f"{id_type}-{value}.json"
        with self._lock:
            stored = self._read(path)
            if stored is None:
                status, payload = self._fetch(id_type, value)
                first = payload[0] if isinstance(payload, list) and payload and isinstance(payload[0], dict) else None
                if status == 200 and first is not None and isinstance(first.get("data"), list):
                    suggestion = suggestion_from(first["data"], identifier)
                    stored = {"found": suggestion is not None, "suggestion": asdict(suggestion) if suggestion else None}
                    self._write(path, stored)
                elif status == 200 and first is not None and ("warning" in first or "error" in first):
                    stored = {"found": False, "suggestion": None}
                    self._write(path, stored)
                elif status == 429:
                    return LookupResult(message="OpenFIGI-Abrufgrenze erreicht (25 je Minute ohne Schlüssel); bitte gleich erneut versuchen.")
                else:
                    return LookupResult(message="OpenFIGI ist gerade nicht erreichbar; die Maske kann normal ausgefüllt werden.")
        if not stored.get("found") or not stored.get("suggestion"):
            return LookupResult(message=f"OpenFIGI kennt {identifier} nicht.")
        return LookupResult(suggestion=Suggestion(**stored["suggestion"]))
