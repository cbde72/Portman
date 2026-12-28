"""Gewichtung nach datierter Marktkapitalisierung in EUR."""
from dataclasses import dataclass
from decimal import Decimal
from datetime import date

from portman_v10.application.sector_analysis import FUNDS, MANUAL, UNCLASSIFIED, row_ratio
from portman_v10.domain.rational import RationalAmount


SIZE_CLASSES = (
    (Decimal("200000000000"), "Mega Cap"),
    (Decimal("10000000000"), "Large Cap"),
    (Decimal("2000000000"), "Mid Cap"),
    (Decimal("300000000"), "Small Cap"),
    (Decimal(0), "Micro Cap"),
)


@dataclass(frozen=True)
class SizePosition:
    name: str
    isin: str | None
    ratio: RationalAmount
    market_cap_eur: Decimal | None
    market_cap_as_of: str | None
    classification_source: str | None = None


@dataclass(frozen=True)
class SizeGroup:
    name: str
    ratio: RationalAmount
    positions: tuple[SizePosition, ...]


def size_class(row, as_of: date):
    """Größenklasse, Marktkapitalisierung in EUR und deren Datensatz laut Datenserver; None = unbekannt."""
    snapshots = [item for item in row.get("market_cap_snapshots", ()) if item.get("as_of", "") <= as_of.isoformat()
                 and item.get("market_cap_eur") is not None]
    snapshot = max(snapshots, key=lambda item: item["as_of"], default=None)
    value = Decimal(str(snapshot["market_cap_eur"])) if snapshot else None
    if value is None or not value.is_finite() or value <= 0:
        return None, None, None
    return next(name for threshold, name in SIZE_CLASSES if value >= threshold), value, snapshot


def size_groups(rows, as_of: date):
    groups = {}
    total = RationalAmount(0)
    for row in rows:
        ratio = row_ratio(row)
        if not ratio.numerator:
            continue
        label, value, snapshot = size_class(row, as_of)
        if label is None:
            label = FUNDS if row.get("is_fund") else UNCLASSIFIED
        source = snapshot.get("source") if value is not None else None
        if row.get("size_class"):       # Angabe von Hand
            label, source = row["size_class"], MANUAL
        position = SizePosition(row["name"], row.get("isin"), ratio, value, snapshot.get("as_of") if value is not None else None, source)
        groups.setdefault(label, []).append(position)
        total += ratio
    remainder = RationalAmount(1) - total
    if remainder.numerator:
        groups.setdefault(UNCLASSIFIED, []).append(SizePosition("Nicht aufgelöster Depotanteil", None, remainder, None, None))
    result = []
    for name, positions in groups.items():
        ordered = tuple(sorted(positions, key=lambda position: position.ratio, reverse=True))
        result.append(SizeGroup(name, sum((position.ratio for position in ordered), RationalAmount(0)), ordered))
    return tuple(sorted(result, key=lambda group: group.ratio, reverse=True))
