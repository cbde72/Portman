"""Freiwillige Angaben von Hand je Wertpapier oder Unternehmen: Sektor, Branche, Land und Unternehmensgröße (V10-392).

Eine Angabe von Hand hat Vorrang vor dem Datenserver, ein leeres Feld lässt dessen Wert unverändert. Reine Anzeigeangabe
der Gewichtungen, kein Buchungsinhalt."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from portman_v10.application.company_size_analysis import SIZE_CLASSES, size_class
from portman_v10.application.region_analysis import country_code, country_names
from portman_v10.application.sector_analysis import INDUSTRY_GROUPS, MANUAL, SECTOR_NAMES, sector_label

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


@dataclass(frozen=True, slots=True)
class AutomaticValue:
    """Automatisch ermittelter Wert eines Feldes (Schlüssel wie bei der Angabe von Hand) und seine Quelle."""
    value: str
    source: str | None = None


def automatic_details(rows, as_of: date) -> dict[str, dict[str, AutomaticValue]]:
    """V10-432: je ISIN die Werte, die ohne Angabe von Hand gelten; unbekannte Felder fehlen."""
    result = {}
    for row in rows:
        found = {}
        sector = sector_label(row.get("sector"))
        if sector:
            found["sector"] = AutomaticValue(sector, row.get("sector_basis"))
        industry = row.get("industry_classification") or {}
        code = str(industry.get("industry_group_code") or "")
        if code in INDUSTRY_GROUPS:
            found["industry"] = AutomaticValue(code, industry.get("classification_system"))
        country = country_code(row.get("country_code") or row.get("country"))
        if country:
            found["country"] = AutomaticValue(country, row.get("country_basis"))
        size, _value, snapshot = size_class(row, as_of)
        if size:
            found["size"] = AutomaticValue(size, f"Marktkapitalisierung vom {date.fromisoformat(snapshot['as_of'][:10]):%d.%m.%Y}")
        result[row["isin"]] = found
    return result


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
