"""Lokaler Zwischenspeicher für Instrumentlogos (Elbstream, Abruf per ISIN).

Jede ISIN wird höchstens einmal je Gültigkeitszeitraum bei Elbstream abgefragt; der Browser
lädt Logos nur vom lokalen Server. Unbekannte ISINs (404) werden ebenfalls vermerkt.
Netzwerk- oder Serverfehler werden nicht gespeichert und beim nächsten Aufruf erneut versucht.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

LOGO_SOURCE = "https://api.elbstream.com/logos/isin/"
LOGO_TTL_SECONDS = 30 * 24 * 3600
MISSING_TTL_SECONDS = 7 * 24 * 3600
MAX_LOGO_BYTES = 512 * 1024
FETCH_TIMEOUT_SECONDS = 5
# Endung je erlaubtem Bildtyp; andere Antworttypen werden verworfen.
IMAGE_TYPES = {"image/svg+xml": ".svg", "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")


OFF_VALUES = {"0", "false", "nein", "aus", "off"}


def logos_enabled(environ=os.environ) -> bool:
    """V10-39: PORTMAN_V10_LOGOS=0 (bzw. false/nein/aus/off) schaltet den Elbstream-Abruf ab; Standard ist an."""
    return environ.get("PORTMAN_V10_LOGOS", "1").strip().lower() not in OFF_VALUES


def normalize_isin(value: str | None) -> str | None:
    """Formal gültige ISIN in Großschreibung, sonst None; nur sie darf in Pfad und Abruf-URL."""
    text = (value or "").strip().upper()
    return text if _ISIN.fullmatch(text) else None


@dataclass(frozen=True, slots=True)
class FetchResult:
    status: int  # 200 Bild, 404 unbekannt, sonst vorübergehender Fehler
    content_type: str = ""
    body: bytes = b""


def fetch_remote(isin: str) -> FetchResult:
    request = Request(LOGO_SOURCE + isin, headers={"User-Agent": "portman-v10-web", "Accept": ", ".join(IMAGE_TYPES)})
    try:
        with urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:  # noqa: S310 - feste https-Quelle
            content_type = response.headers.get_content_type()
            body = response.read(MAX_LOGO_BYTES + 1)
            return FetchResult(response.status, content_type, body)
    except HTTPError as error:
        return FetchResult(error.code)
    except (URLError, OSError, TimeoutError):
        return FetchResult(0)


class LogoCache:
    def __init__(self, root: Path, fetcher=None, clock=time.time, enabled: bool = True):
        self.root = Path(root)
        self.enabled = enabled
        self._fetch = fetcher or fetch_remote
        self._clock = clock
        self._lock = Lock()

    def _fresh(self, path: Path, ttl: int) -> bool:
        try:
            return self._clock() - path.stat().st_mtime < ttl
        except OSError:
            return False

    def _cached(self, isin: str, ttl: float = LOGO_TTL_SECONDS) -> tuple[Path, str] | None:
        for content_type, suffix in IMAGE_TYPES.items():
            path = self.root / f"{isin}{suffix}"
            if self._fresh(path, ttl):
                return path, content_type
        return None

    def _write(self, path: Path, body: bytes) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.root, prefix=".tmp-", delete=False) as handle:
            handle.write(body)
        os.replace(handle.name, path)

    def get(self, isin: str) -> tuple[Path, str] | None:
        """Pfad und Bildtyp des Logos; None, wenn unbekannt oder gerade nicht abrufbar."""
        isin = normalize_isin(isin)
        if isin is None or not self.enabled:
            return None  # abgeschaltet: kein Abruf, Seiten zeigen nur Initialen
        missing = self.root / f"{isin}.missing"
        with self._lock:
            cached = self._cached(isin)
            if cached or self._fresh(missing, MISSING_TTL_SECONDS):
                return cached
            result = self._fetch(isin)
            suffix = IMAGE_TYPES.get(result.content_type)
            if result.status == 200 and suffix and 0 < len(result.body) <= MAX_LOGO_BYTES:
                for other in IMAGE_TYPES.values():
                    (self.root / f"{isin}{other}").unlink(missing_ok=True)
                missing.unlink(missing_ok=True)
                path = self.root / f"{isin}{suffix}"
                self._write(path, result.body)
                return path, result.content_type
            if result.status == 404:
                for other in IMAGE_TYPES.values():
                    (self.root / f"{isin}{other}").unlink(missing_ok=True)
                self._write(missing, b"")
                return None
            # Vorübergehender Fehler: abgelaufenes Logo weiter zeigen, nichts vermerken.
            return self._cached(isin, float("inf"))
