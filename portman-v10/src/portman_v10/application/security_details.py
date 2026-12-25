"""Freiwillige Angaben von Hand je Wertpapier oder Unternehmen: Sektor, Branche, Land und Unternehmensgröße (V10-392).

Eine Angabe von Hand hat Vorrang vor dem Datenserver, ein leeres Feld lässt dessen Wert unverändert. Reine Anzeigeangabe
der Gewichtungen, kein Buchungsinhalt."""

from __future__ import annotations

from dataclasses import dataclass

from portman_v10.application.company_size_analysis import SIZE_CLASSES
from portman_v10.application.region_analysis import country_names
from portman_v10.application.sector_analysis import INDUSTRY_GROUPS, MANUAL, SECTOR_NAMES

SIZE_NAMES = tuple(name for _threshold, name in SIZE_CLASSES)
FIELDS = ("sector", "industry", "country", "size")


@dataclass(frozen=True, slots=True)
class SecurityDetails:
    name: str
    sector: str | None = None       # Name aus SECTOR_NAMES
    industry: str | None = None     # Schlüssel der GICS-Branchengruppe
    country: str | None = None      # ISO-Ländercode
    size: str | None = None         # Name aus SIZE_CLASSES

    def is_empty(self) -> bool:
        return not any(getattr(self, field) for field in FIELDS)

    def problem(self) -> str | None:
        for value, allowed, label in ((self.sector, SECTOR_NAMES, "Sektor"), (self.industry, INDUSTRY_GROUPS, "Branche"),
                                      (self.country, country_names(), "Land"), (self.size, SIZE_NAMES, "Unternehmensgröße")):
            if value and value not in allowed:
                return f"{label}: Der Wert ist nicht in der Auswahl."
        return None


def details_key(isin: str | None, name: str) -> str:
    """ISIN, sonst der Name (z. B. Kryptowerte ohne ISIN)."""
    return (isin or name).strip()


def apply_details(rows, details):
    """Zeilen mit den Angaben von Hand; ungeteilte Fonds bleiben unberührt. Die übergebenen Zeilen werden nicht verändert."""
    if not details:
        return rows
    result = []
    for row in rows:
        entry = None if row.get("is_fund") else details.get(details_key(row.get("isin"), row.get("name") or ""))
        if entry is not None:
            row = dict(row)
            if entry.sector:
                row.update(sector=entry.sector, sector_basis=MANUAL)
            if entry.industry:
                row["industry_classification"] = {"industry_group_code": entry.industry, "classification_system": MANUAL}
            if entry.country:
                row.update(country_code=entry.country, country_basis=MANUAL)
            if entry.size:
                row["size_class"] = entry.size
        result.append(row)
    return result
