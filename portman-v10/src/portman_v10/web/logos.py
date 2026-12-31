"""Lokaler Zwischenspeicher für Instrumentlogos (Elbstream, Abruf per ISIN).

Jede ISIN wird höchstens einmal je Gültigkeitszeitraum bei Elbstream abgefragt; der Browser
lädt Logos nur vom lokalen Server. Unbekannte ISINs (404) werden ebenfalls vermerkt.
Netzwerk- oder Serverfehler werden nicht gespeichert und beim nächsten Aufruf erneut versucht.

Banklogos (V10-361) nutzen denselben Speicher; Quelle ist je Bank das Symbol ihrer eigenen Webseite (feste Adressen).
"""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import ssl
from tempfile import NamedTemporaryFile
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

LOGO_SOURCE = "https://api.elbstream.com/logos/isin/"
LOGO_TTL_SECONDS = 30 * 24 * 3600
MISSING_TTL_SECONDS = 7 * 24 * 3600
MAX_LOGO_BYTES = 512 * 1024
BANK_RETRY_SECONDS = 300
FETCH_TIMEOUT_SECONDS = 5
# Endung je erlaubtem Bildtyp; andere Antworttypen werden verworfen.
IMAGE_TYPES = {"image/svg+xml": ".svg", "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")


OFF_VALUES = {"0", "false", "nein", "aus", "off"}


# V10-489: mitgelieferte Logos für ISINs, die Elbstream nicht kennt (Dateien unter static/logos).
BUILTIN_LOGOS = {"XC000A2YY6Q6": "bitcoin.svg"}


def builtin_logo(isin: str) -> tuple[Path, str] | None:
    name = BUILTIN_LOGOS.get(isin)
    return (Path(__file__).parent / "static" / "logos" / name, "image/svg+xml") if name else None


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


# Offizielle Symbole von den Webseiten der Banken; Schlüssel = Dateiname im Profil. Die Bilder selbst (Marken der Banken)
# liegen nur im Profil, nie im Repository.
BANK_ICONS = {
    "baader": "https://www.baaderbank.de/apple-icon.png",
    "bankofscotland": "https://www.bankofscotland.de/.resources/bos-light-module/webresources/apple-touch-icon.png",
    "chase": "https://www.chase.de/apple-icon.png",
    "comdirect": "https://www.comdirect.de/apple-touch-icon.png",
    "deka": "https://www.deka.de/apple-touch-icon.png",
    "fnz": "https://fnz.de/fileadmin/templates/fnz/images/favicon/apple-touch-icon.png",
    "ing": LOGO_SOURCE + "NL0011821202",  # ing.de beantwortet automatische Abrufe nicht zuverlässig
    "milesandmore": "https://www.miles-and-more-kreditkarte.com/etc/designs/db-eccs-mm/assets/favicon-32x32.svg",
    "pbb": "https://www.pbbdirekt.com/apple-touch-icon.png",
    "renault": "https://www.renault-bank-direkt.de/images/favicon.svg",
    "sparkasse": "https://www.sparkasse.de/apple-touch-icon.png",
}
_BANK_WORDS = {"baader": "baader", "comdirect": "comdirect", "chase": "chase", "deka": "deka", "dekabank": "deka", "fnz": "fnz",
               "ing": "ing", "pbb": "pbb", "renault": "renault", "sparkasse": "sparkasse", "stadtsparkasse": "sparkasse",
               "kreissparkasse": "sparkasse"}


def bank_logo_key(institution: str | None) -> str | None:
    """Schlüssel in BANK_ICONS zum Banknamen der Kontenpflege; nur ganze Wörter („ING“ passt nicht auf „Holding“)."""
    words = re.findall(r"[a-zäöüß0-9]+", (institution or "").casefold())
    if "bank of scotland" in " ".join(words):
        return "bankofscotland"
    if "miles" in words and "more" in words:
        return "milesandmore"
    return next((_BANK_WORDS[word] for word in words if word in _BANK_WORDS), None)


def _known_bank_key(value: str | None) -> str | None:
    return value if value in BANK_ICONS else None


def _bank_ssl_context() -> ssl.SSLContext | None:
    """Zertifikatsliste von certifi (kommt mit requests): Der Windows-Speicher kann abgelaufene Zwischenketten enthalten."""
    try:
        import certifi
    except ImportError:
        return None
    return ssl.create_default_context(cafile=certifi.where())


def fetch_bank_icon(key: str) -> FetchResult:
    request = Request(BANK_ICONS[key], headers={"User-Agent": "portman-v10-web", "Accept": ", ".join(IMAGE_TYPES)})
    try:
        with urlopen(request, timeout=FETCH_TIMEOUT_SECONDS, context=_bank_ssl_context()) as response:  # noqa: S310 - feste https-Quellen
            content_type, body = response.headers.get_content_type(), response.read(MAX_LOGO_BYTES + 1)
    except HTTPError as error:
        return FetchResult(error.code)
    except (URLError, OSError, TimeoutError):
        return FetchResult(0)
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        content_type = "image/png"  # comdirect liefert das Bild als text/plain
    return FetchResult(response.status, content_type, body)


class LogoCache:
    _normalize = staticmethod(normalize_isin)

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
        isin = self._normalize(isin)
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


class BankLogoCache(LogoCache):
    """Banklogos unter logos/banken; Schlüssel aus BANK_ICONS statt ISIN."""

    _normalize = staticmethod(_known_bank_key)

    def __init__(self, root: Path, fetcher=None, clock=time.time, enabled: bool = True):
        super().__init__(root, fetcher or fetch_bank_icon, clock, enabled)
        self._failed: dict[str, float] = {}

    def get(self, key: str) -> tuple[Path, str] | None:
        """Vorhandene Logos ohne Warten auf laufende Abrufe; nach einem Fehler fünf Minuten kein neuer Versuch."""
        key = self._normalize(key)
        if key is None or not self.enabled:
            return None
        cached = self._cached(key)
        if cached or self._clock() < self._failed.get(key, 0):
            return cached or self._cached(key, float("inf"))
        found = super().get(key)
        if found is None:
            self._failed[key] = self._clock() + BANK_RETRY_SECONDS
        return found
