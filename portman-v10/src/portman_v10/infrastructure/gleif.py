"""Explizite GLEIF-Abfrage für belegte Emittentenvorschläge anhand einer ISIN."""
from dataclasses import dataclass
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from portman_v10.application.contracts import InstrumentIdentifier

API_URL = "https://api.gleif.org/api/v1/lei-records"
FETCH_TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")
_LEI = re.compile(r"[A-Z0-9]{18}[0-9]{2}")


@dataclass(frozen=True, slots=True)
class IssuerSuggestion:
    isin: str
    lei: str
    legal_name: str
    country: str

    def identifiers(self) -> tuple[InstrumentIdentifier, InstrumentIdentifier]:
        """Kennungen zum ausdrücklichen Übernehmen in InstrumentInput."""
        context = f"isin:{self.isin}"
        return (
            InstrumentIdentifier("gleif", "LEI", context, self.lei),
            InstrumentIdentifier("gleif", "ISSUER_COUNTRY", context, self.country),
        )


def normalize_isin(value: str) -> str:
    isin = "".join(value.split()).upper()
    if not _ISIN.fullmatch(isin):
        raise ValueError("Ungültiges ISIN-Format")
    expanded = "".join(str(ord(character) - ord("A") + 10) if character.isalpha() else character for character in isin)
    digits = [int(character) for character in expanded]
    checksum = 0
    for index, digit in enumerate(reversed(digits)):
        transformed = digit * 2 if index % 2 else digit
        checksum += transformed // 10 + transformed % 10
    if checksum % 10:
        raise ValueError("Ungültige ISIN-Prüfziffer")
    return isin


def fetch_remote(isin: str) -> tuple[int, object]:
    """Liefert HTTP-Status und JSON-Antwort; ausschließlich die angegebene ISIN wird übertragen."""
    query = urlencode({"filter[isin]": normalize_isin(isin), "page[size]": "10"})
    request = Request(f"{API_URL}?{query}", headers={"Accept": "application/vnd.api+json", "User-Agent": "portman-v10"})
    try:
        with urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:  # noqa: S310 - feste HTTPS-GLEIF-Quelle
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                return 0, None
            return response.status, json.loads(raw)
    except HTTPError as error:
        return error.code, None
    except (URLError, TimeoutError, OSError, ValueError):
        return 0, None


def suggestion_from(payload: object, isin: str) -> IssuerSuggestion | None:
    """Akzeptiert nur genau einen gültigen Treffer mit Rechtsname, LEI und registriertem Land."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list) or len(payload["data"]) != 1:
        return None
    data = payload["data"][0]
    if not isinstance(data, dict) or not isinstance(data.get("attributes"), dict):
        return None
    attributes = data["attributes"]
    entity = attributes.get("entity")
    if not isinstance(entity, dict):
        return None
    lei = str(attributes.get("lei") or data.get("id") or "").upper()
    legal_name = entity.get("legalName")
    address = entity.get("legalAddress")
    name = legal_name.get("name") if isinstance(legal_name, dict) else None
    country = address.get("country") if isinstance(address, dict) else None
    if not _LEI.fullmatch(lei) or not isinstance(name, str) or not name.strip() or not isinstance(country, str) or not re.fullmatch(r"[A-Z]{2}", country):
        return None
    return IssuerSuggestion(normalize_isin(isin), lei, name.strip(), country)


def lookup(isin: str, transport=fetch_remote) -> tuple[IssuerSuggestion | None, str | None]:
    """Einzelabfrage ohne implizite Speicherung; Caller entscheidet über Anzeige und Übernahme."""
    normalized = normalize_isin(isin)
    status, payload = transport(normalized)
    if status != 200:
        return None, "GLEIF ist nicht erreichbar oder hat die Anfrage abgelehnt."
    result = suggestion_from(payload, normalized)
    if result is None:
        return None, "GLEIF liefert für diese ISIN keinen eindeutigen vollständigen Treffer."
    return result, None
