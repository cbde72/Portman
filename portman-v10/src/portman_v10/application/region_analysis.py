"""Regionen, Länder und Unternehmensgewichte aus aufgelösten Depotpositionen."""
from dataclasses import dataclass
import json
from pathlib import Path

from portman_v10.application.sector_analysis import FUNDS, SectorPosition, UNCLASSIFIED, row_ratio
from portman_v10.domain.rational import RationalAmount

_COUNTRIES = json.loads(Path(__file__).with_name("country_regions.json").read_text(encoding="utf-8"))["countries"]
_ALIASES = {alias.strip().casefold(): code for code, country in _COUNTRIES.items() for alias in country["aliases"]}


def country_code(value):
    """Normalisiert ISO-Codes sowie englische und deutsche Ländernamen."""
    return _ALIASES.get(" ".join(str(value or "").split()).casefold())


def country_names() -> dict[str, str]:
    return {code: country["name"] for code, country in _COUNTRIES.items()}


def region_names() -> tuple[str, ...]:
    return tuple(sorted({country["region"] for country in _COUNTRIES.values() if country.get("region")}))


@dataclass(frozen=True)
class CountryGroup:
    name: str
    ratio: RationalAmount
    positions: tuple[SectorPosition, ...]


@dataclass(frozen=True)
class RegionGroup:
    name: str
    ratio: RationalAmount
    countries: tuple[CountryGroup, ...]


def region_groups(rows):
    grouped = {}
    total = RationalAmount(0)
    for row in rows:
        ratio = row_ratio(row)
        if not ratio.numerator:
            continue
        code = country_code(row.get("country_code") or row.get("country"))
        country = _COUNTRIES.get(code, {})
        region_name = country.get("region", UNCLASSIFIED)
        country_name = country.get("name", UNCLASSIFIED)
        if row.get("is_fund"):
            region_name = country_name = FUNDS
        position = SectorPosition(row["name"], row.get("isin"), ratio, row.get("country_basis") if code else None)
        grouped.setdefault(region_name, {}).setdefault(country_name, []).append(position)
        total += ratio

    remainder = RationalAmount(1) - total
    if remainder.numerator:
        grouped.setdefault(UNCLASSIFIED, {}).setdefault(UNCLASSIFIED, []).append(
            SectorPosition("Nicht aufgelöster Depotanteil", None, remainder))

    regions = []
    for name, countries in grouped.items():
        country_groups = []
        for country_name, positions in countries.items():
            ordered = tuple(sorted(positions, key=lambda position: position.ratio, reverse=True))
            country_groups.append(CountryGroup(country_name, sum((position.ratio for position in ordered),
                                                                   RationalAmount(0)), ordered))
        ordered_countries = tuple(sorted(country_groups, key=lambda country: country.ratio, reverse=True))
        regions.append(RegionGroup(name, sum((country.ratio for country in ordered_countries), RationalAmount(0)),
                                   ordered_countries))
    return tuple(sorted(regions, key=lambda region: region.ratio, reverse=True))


def country_groups(rows):
    """Alle Länder aus derselben vollständigen geografischen Depotanalyse."""
    countries = (country for region in region_groups(rows) for country in region.countries)
    return tuple(sorted(countries, key=lambda country: country.ratio, reverse=True))
