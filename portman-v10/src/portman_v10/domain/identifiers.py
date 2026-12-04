"""Wertpapierkennungen; keine Oberfläche und keine Persistenzabhängigkeit."""
import re

_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")
_GERMAN_WKN_ISIN = re.compile(r"DE000([A-Z0-9]{6})[0-9]")


def isin_checksum_valid(isin: str) -> bool:
    """Prüfziffer nach ISO 6166 (Luhn über die in Ziffern umgesetzten Zeichen)."""
    if not isinstance(isin, str) or not _ISIN.fullmatch(isin):
        return False
    digits = "".join(str(int(char, 36)) for char in isin[:-1])
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char) * (2 if index % 2 == 0 else 1)
        total += value // 10 + value % 10
    return (10 - total % 10) % 10 == int(isin[-1])


def wkn_from_german_isin(isin: str | None) -> str | None:
    """WKN aus einer deutschen ISIN, deren nationaler Teil „000“ + WKN ist (z. B. DE000BASF111 → BASF11).

    Nur für gültige DE-ISINs dieser Form; sonst unbekannt (None). Ergebnis ist eine Ableitung, kein Beleg.
    """
    if not isin:
        return None
    value = isin.strip().upper()
    if not isin_checksum_valid(value):
        return None
    match = _GERMAN_WKN_ISIN.fullmatch(value)
    return match.group(1) if match else None
