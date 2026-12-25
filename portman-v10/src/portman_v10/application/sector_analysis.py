"""Sektoraggregation der über Fonds und ETFs aufgelösten Depotwerte."""
from dataclasses import dataclass
from decimal import Decimal

from portman_v10.domain.rational import RationalAmount


_SECTORS = {
    "Kommunikationsdienste": ("Communication Services", "Kommunikation", "Telecommunications", "Telekommunikation"),
    "Zyklische Konsumgüter": ("Consumer Discretionary", "Consumer Cyclical"),
    "Nichtzyklische Konsumgüter": ("Consumer Staples", "Consumer Defensive", "Basiskonsumgüter"),
    "Energie": ("Energy",),
    "Finanzwesen": ("Financials", "Financial Services", "Finanzen"),
    "Gesundheitswesen": ("Health Care", "Healthcare", "Gesundheitsversorgung"),
    "Industrie": ("Industrials",),
    "Informationstechnologie": ("Information Technology", "Technology", "IT"),
    "Grundstoffe": ("Materials", "Basic Materials", "Materialien"),
    "Immobilien": ("Real Estate",),
    "Versorger": ("Utilities",),
}
_ALIASES = {alias.strip().casefold(): sector for sector, aliases in _SECTORS.items() for alias in (sector, *aliases)}
UNCLASSIFIED = "Nicht zugeordnet"
SECTOR_NAMES = tuple(_SECTORS)
MANUAL = "von Hand"
FUNDS = "Fonds und ETFs"      # eigene Gruppe, wenn die Fonds nicht aufgelöst werden (X-Ray aus)

# GICS-Ebene 2: Branchengruppen. Codes sind stabiler als übersetzte Anlegertexte.
INDUSTRY_GROUPS = {
    "1010": "Energie", "1510": "Grundstoffe", "2010": "Investitionsgüter",
    "2020": "Kommerzielle und professionelle Dienstleistungen", "2030": "Transport",
    "2510": "Automobile und Komponenten", "2520": "Langlebige Konsumgüter und Bekleidung",
    "2530": "Konsumdienstleistungen", "2550": "Zyklischer Handel und Vertrieb",
    "3010": "Basiskonsumgüterhandel und Vertrieb", "3020": "Lebensmittel, Getränke und Tabak",
    "3030": "Haushalts- und Körperpflegeprodukte", "3510": "Gesundheitsausrüstung und -dienstleistungen",
    "3520": "Pharma, Biotechnologie und Lebenswissenschaften", "4010": "Banken",
    "4020": "Finanzdienstleistungen", "4030": "Versicherungen",
    "4510": "Software und Dienstleistungen", "4520": "Technologiehardware und -ausrüstung",
    "4530": "Halbleiter und Halbleiterausrüstung", "5010": "Telekommunikationsdienste",
    "5020": "Medien und Unterhaltung", "5510": "Versorger",
    "6010": "Immobilienfonds (Equity REITs)", "6020": "Immobilienverwaltung und -entwicklung",
}



def sector_label(value):
    """Ordnet bekannte Emittenten-/Anbieternamen den elf Wirtschaftssektoren zu."""
    return _ALIASES.get(str(value or "").strip().casefold())


@dataclass(frozen=True)
class SectorPosition:
    name: str
    isin: str | None
    ratio: RationalAmount
    classification_source: str | None = None


@dataclass(frozen=True)
class SectorGroup:
    name: str
    ratio: RationalAmount
    positions: tuple[SectorPosition, ...]


def row_ratio(row) -> RationalAmount:
    """Depotanteil einer Zeile: genau aus der Gewichtung oder als Prozentwert des Datenservers."""
    if "ratio" in row:
        return row["ratio"]
    return RationalAmount.from_decimal(format(Decimal(str(row["total_weight_pct"])), "f")) / RationalAmount(100)


def undissolved_rows(positions, resolved):
    """X-Ray aus: je gehaltenem Wertpapier (Name, ISIN, Anteil, ist Fonds) eine Zeile.

    Die Zuordnung direkt gehaltener Papiere kommt aus den aufgelösten Zeilen mit gleicher ISIN; Fonds bleiben ungeteilt."""
    known = {row["isin"]: row for row in resolved if row.get("isin")}
    return [{**({} if is_fund else known.get(isin, {})), "name": name, "isin": isin, "ratio": ratio, "is_fund": is_fund}
            for name, isin, ratio, is_fund in positions]


def sector_groups(rows, *, dimension="sector"):
    groups = {}
    for row in rows:
        ratio = row_ratio(row)
        if ratio.numerator == 0:
            continue
        classification = row.get("industry_classification") or {}
        if row.get("is_fund"):
            key, source = FUNDS, None
        elif dimension == "industry":
            key = INDUSTRY_GROUPS.get(str(classification.get("industry_group_code", ""))) or UNCLASSIFIED
            source = classification.get("classification_system") if key != UNCLASSIFIED else None
        else:
            key = sector_label(row.get("sector")) or UNCLASSIFIED
            source = row.get("sector_basis") if key != UNCLASSIFIED else None
        groups.setdefault(key, []).append(SectorPosition(row["name"], row.get("isin"), ratio, source))

    # Unaufgelöste Anteile, etwa nicht enthaltene Fondsbestandteile, gehören zum
    # Gesamtdepot. Sie bleiben ausdrücklich ohne Branchenzuordnung.
    total = sum((position.ratio for positions in groups.values() for position in positions), RationalAmount(0))
    remainder = RationalAmount(1) - total
    if remainder.numerator:
        groups.setdefault(UNCLASSIFIED, []).append(SectorPosition("Nicht aufgelöster Depotanteil", None, remainder))
    result = []
    for name, positions in groups.items():
        ordered = tuple(sorted(positions, key=lambda item: item.ratio, reverse=True))
        result.append(SectorGroup(name, sum((item.ratio for item in ordered), RationalAmount(0)), ordered))
    return tuple(sorted(result, key=lambda group: group.ratio, reverse=True))
