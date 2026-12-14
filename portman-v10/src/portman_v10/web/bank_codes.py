"""V10-41: Bank und BIC aus einer deutschen IBAN lokal bestimmen – ohne IBAN-Onlinedienst.

Grundlage ist die Bankleitzahlendatei der Deutschen Bundesbank (vierteljährlich, Format „Bankleitzahlen-
datei ungepackt“, feste Satzlänge, ISO-8859-1). Sie wird vom Nutzer als ``bankleitzahlen.txt`` in das
Profilverzeichnis gelegt; fehlt sie, wird nur die Prüfziffer gerechnet.
"""
from dataclasses import dataclass
from pathlib import Path
import re
from threading import Lock

BANK_CODE_FILE = "bankleitzahlen.txt"
_GERMAN_IBAN = re.compile(r"DE\d{20}")


def compact_iban(value: str | None) -> str:
    return "".join(str(value or "").split()).upper()


def iban_checksum_valid(value: str | None) -> bool:
    """Prüfziffer nach ISO 13616 (Modulo 97) für beliebige Länder; ohne Netzzugriff."""
    iban = compact_iban(value)
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", iban):
        return False
    digits = "".join(str(int(char, 36)) for char in iban[4:] + iban[:4])
    return int(digits) % 97 == 1


def german_bank_code(value: str | None) -> str | None:
    """Bankleitzahl einer deutschen IBAN mit gültiger Prüfziffer, sonst None."""
    iban = compact_iban(value)
    return iban[4:12] if _GERMAN_IBAN.fullmatch(iban) and iban_checksum_valid(iban) else None


@dataclass(frozen=True, slots=True)
class BankCode:
    bank_code: str
    name: str
    short_name: str
    bic: str | None


def parse_bank_code_line(line: str) -> tuple[BankCode, bool] | None:
    """Ein Satz der Bundesbank-Datei; liefert (Eintrag, ist_zahlungsdienstleister) oder None bei Fremdzeilen."""
    if len(line) < 150 or not line[:8].isdigit() or line[8] not in "12":
        return None
    name = line[9:67].strip()
    short_name = line[107:134].strip() or name
    bic = line[139:150].strip() or None
    return BankCode(line[:8], name, short_name, bic), line[8] == "1"


class BankCodeDirectory:
    """Liest die Bankleitzahlendatei bei Bedarf neu (Änderungszeit), sonst aus dem Speicher."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = Lock()
        self._stamp: float | None = None
        self._codes: dict[str, BankCode] = {}

    @property
    def available(self) -> bool:
        return self.path.is_file()

    def _load(self) -> dict[str, BankCode]:
        try:
            stamp = self.path.stat().st_mtime
        except OSError:
            self._stamp, self._codes = None, {}
            return self._codes
        if stamp == self._stamp:
            return self._codes
        codes: dict[str, BankCode] = {}
        with self.path.open(encoding="iso-8859-1") as handle:
            for raw in handle:
                parsed = parse_bank_code_line(raw.rstrip("\r\n"))
                if parsed is None:
                    continue
                entry, primary = parsed
                # Merkmal 1 (Zahlungsdienstleister) hat Vorrang vor Filialsätzen mit Merkmal 2.
                if primary or entry.bank_code not in codes:
                    codes[entry.bank_code] = entry
        self._stamp, self._codes = stamp, codes
        return codes

    def lookup(self, bank_code: str | None) -> BankCode | None:
        if not bank_code:
            return None
        with self._lock:
            return self._load().get(bank_code)


# Bankkontexte, unter denen der Import Kontokennungen sucht (Parseradapter: comdirect als Standard,
# _PARSER_BANK_CONTEXT für die übrigen Plugins). Ein vorausgefüllter Bankname muss diesem Kontext
# entsprechen, sonst findet der Import das Konto nicht; ein Test hält die Liste mit dem Adapter gleich.
IMPORT_BANK_CONTEXTS = ("comdirect", "Baader Bank", "ING", "Deka", "FNZ", "Renault Bank direkt", "Chase", "Bank of Scotland", "Miles & More")


def import_bank_name(name: str | None) -> str | None:
    """Kontext des Imports, wenn der Name aus der Bankleitzahlendatei ihn enthält (z. B. „comdirect Quickborn“ → „comdirect“)."""
    text = (name or "").casefold()
    for context in IMPORT_BANK_CONTEXTS:
        wanted = context.casefold()
        if text.startswith(wanted) or re.search(rf"\b{re.escape(wanted)}\b", text):
            return context
    return None
