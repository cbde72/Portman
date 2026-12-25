"""Zielschema (V10-405): Bausteine mit Zielprozenten, Zuordnung der Wertpapiere und Ist/Soll-Vergleich.

Reine Rechnung nach den Vorgaben des Nutzers, keine Empfehlung. Prozente gelten jeweils innerhalb der übergeordneten Gruppe.
Der Baustein eines Wertpapiers wird aus Name, Anlageklasse und ISIN nur vorgeschlagen; eine eigene Zuordnung geht vor."""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from portman_v10.application.portfolio_check import distribute_new_money
from portman_v10.domain.rational import RationalAmount

ZERO, ONE, HUNDRED = RationalAmount(0), RationalAmount(1), RationalAmount(100)
MAX_PARTS = 3


@dataclass(frozen=True, slots=True)
class Node:
    key: str
    parent: str | None
    label: str
    default: Decimal


def _node(key, parent, label, default):
    return Node(key, parent, label, Decimal(default))


NODES = (
    _node("aktien", None, "Aktien", 100),
    _node("entwickelt", "aktien", "Entwickelte Märkte", 55),
    _node("large", "entwickelt", "Large Caps Value", 40),
    _node("large_us", "large", "USA / Nordamerika", 40),
    _node("large_eu", "large", "Westeuropa", 40),
    _node("large_jp", "large", "Japan / Australien", 20),
    _node("mid", "entwickelt", "Mid Cap", 20),
    _node("mid_us", "mid", "USA / Nordamerika", 50),
    _node("mid_eu", "mid", "Europa", 50),
    _node("small", "entwickelt", "Small Caps Blend", 40),
    _node("small_us", "small", "USA / Nordamerika", 40),
    _node("small_eu", "small", "Westeuropa", 44),
    _node("small_jp", "small", "Japan / Australien", 16),
    _node("schwellen", "aktien", "Schwellenländer", 25),
    _node("immobilien", "aktien", "Immobilienaktien", 10),
    _node("rohstoffe", "aktien", "Commodities / Rohstoffe", 10),
    _node("anleihen", None, "Anleihen", 0),
    _node("staat_kurz", "anleihen", "Kurzlaufende deutsche Staatsanleihen", 100),
)
BY_KEY = {node.key: node for node in NODES}
CHILDREN = {parent: tuple(node.key for node in NODES if node.parent == parent) for parent in (None, *BY_KEY)}
LEAVES = tuple(node.key for node in NODES if not CHILDREN[node.key])


def path(key: str) -> tuple[Node, ...]:
    """Baustein mit seinen Gruppen, von oben nach unten."""
    result, current = [], key
    while current is not None:
        result.insert(0, BY_KEY[current])
        current = BY_KEY[current].parent
    return tuple(result)


@dataclass(frozen=True, slots=True)
class SchemeSettings:
    """percents: nur eigene Werte; assignments: Wertpapier → ((Baustein, Prozent), …), leer = nicht im Schema."""

    percents: tuple[tuple[str, Decimal], ...] = ()
    assignments: tuple[tuple[str, tuple[tuple[str, Decimal], ...]], ...] = ()

    def percent(self, key: str) -> Decimal:
        return dict(self.percents).get(key, BY_KEY[key].default)

    def problem(self) -> str | None:
        for key, value in self.percents:
            if key not in BY_KEY or not value.is_finite() or not 0 <= value <= 100:
                return "Zielprozente müssen zwischen 0 und 100 liegen."
        for parent, children in CHILDREN.items():
            total = sum((self.percent(key) for key in children), Decimal(0))
            if children and total != 100:
                shown = format(total.normalize(), "f").replace(".", ",")
                return f"Die Anteile in „{BY_KEY[parent].label if parent else 'Gesamt'}“ ergeben {shown} % statt 100 %."
        for _instrument, parts in self.assignments:
            if len(parts) > MAX_PARTS or len({key for key, _value in parts}) != len(parts) or any(key not in LEAVES for key, _value in parts):
                return "Eine Zuordnung nennt einen unbekannten oder doppelten Baustein."
            if any(not value.is_finite() or not 0 < value <= 100 for _key, value in parts) or sum(value for _key, value in parts) > 100:
                return "Die Anteile eines Wertpapiers müssen über 0 liegen und dürfen zusammen höchstens 100 % ergeben."
        return None


def _ratio(value: Decimal) -> RationalAmount:
    return RationalAmount.from_decimal(format(value, "f")) / HUNDRED


def absolute_targets(settings: SchemeSettings) -> dict[str, RationalAmount]:
    result: dict[str, RationalAmount] = {}
    for node in NODES:   # Gruppen stehen vor ihren Bausteinen
        result[node.key] = _ratio(settings.percent(node.key)) * (result[node.parent] if node.parent else ONE)
    return result


# Vorschlag -----------------------------------------------------------------------------------------------------------
_EUROPE = frozenset("DE AT CH FR NL BE LU IT ES PT IE GB DK SE NO FI".split())
_RULES = tuple((re.compile(pattern), key) for pattern, key in (
    (r"\bgold\b|\bxetra-gold|commodit|cmdty|rohstoff|rogers", "rohstoffe"),
    (r"epra|real est|\brl est|propert|immobil|\breit", "immobilien"),
    (r"emerging|\bem\b|schwellenl", "schwellen"),
    (r"world|wrld|\bwelt|global|all.?country|acwi", None),
))
_SMALL = re.compile(r"small|\bsmc\b|scvw|\bsm\.? ?ca?p?\b")
_MID = re.compile(r"\bmid")
_JAPAN = re.compile(r"japan|pacific|\baps\b|austral|nikkei|topix")
_USA = re.compile(r"s&p|s\+p|nasdaq|\bus\b|\busa\b|u\.s\.|dow jones ind")
_EUROPA = re.compile(r"europ|stoxx|\berp\b|\beur\b|\bdax\b|arideka|\bemu\b")


def suggest(name: str, asset_type: str | None, isin: str | None) -> str | None:
    """Vorgeschlagener Baustein oder None. Bei Einzelaktien zählt das Land der ISIN; die Größe ist nicht bekannt (Large Cap)."""
    if asset_type == "stock":
        country = (isin or "")[:2]
        return {"US": "large_us", "CA": "large_us", "JP": "large_jp", "AU": "large_jp"}.get(country) or ("large_eu" if country in _EUROPE else None)
    if asset_type == "bond":
        return None   # Laufzeit und Schuldner sind nicht hinterlegt
    if asset_type not in {"ETF", "fund", "etc"}:
        return None
    text = name.casefold()
    for pattern, key in _RULES:
        if pattern.search(text):
            return key
    size = "small" if _SMALL.search(text) else "mid" if _MID.search(text) else "large"
    region = "jp" if _JAPAN.search(text) else "us" if _USA.search(text) else "eu" if _EUROPA.search(text) else None
    key = f"{size}_{region}"
    return key if key in LEAVES else None


# Vergleich -----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SchemeRow:
    key: str
    level: int
    leaf: bool
    percent: Decimal                        # Ziel innerhalb der Gruppe
    amount: RationalAmount
    weight: RationalAmount | None           # Anteil an allen zugeordneten Werten; None ohne Werte
    target: RationalAmount                  # Ziel am Gesamten
    drift: RationalAmount | None
    difference: RationalAmount              # Betrag über (+) oder unter (−) dem Ziel


@dataclass(frozen=True, slots=True)
class SchemePosition:
    instrument_id: str
    name: str
    asset_type: str | None
    amount: RationalAmount | None           # None: ohne Kurswert
    parts: tuple[tuple[str, Decimal], ...]
    source: str                             # eigen, vorschlag, offen, ausgenommen, aktie_aus


@dataclass(frozen=True, slots=True)
class SchemeReport:
    settings: SchemeSettings
    total: RationalAmount                   # Summe der zugeordneten Werte = Basis der Anteile
    outside: RationalAmount                 # bewertet, aber nicht im Schema
    rows: tuple[SchemeRow, ...]
    positions: tuple[SchemePosition, ...]
    money: tuple                            # NewMoneyRow je Baustein
    data_revision: int


def scheme_report(holdings, settings: SchemeSettings, *, include_stocks: bool = True, new_money: RationalAmount | None = None,
                  data_revision: int = 0) -> SchemeReport:
    """``holdings``: (Wertpapier, Name, Anlageklasse, ISIN, Betrag oder None)."""
    own: Mapping = dict(settings.assignments)
    amounts, outside, positions = dict.fromkeys(LEAVES, ZERO), ZERO, []
    for instrument, name, asset_type, isin, amount in holdings:
        if instrument in own:
            parts, source = own[instrument], "eigen" if own[instrument] else "ausgenommen"
        else:
            key = suggest(name, asset_type, isin)
            parts, source = (((key, Decimal(100)),), "vorschlag") if key else ((), "offen")
        if asset_type == "stock" and not include_stocks:
            source = "aktie_aus"
        elif amount is not None:
            left = amount
            for key, value in parts:
                share = amount * _ratio(value)
                amounts[key], left = amounts[key] + share, left - share
            outside = outside + left
        if source == "aktie_aus" and amount is not None:
            outside = outside + amount
        positions.append(SchemePosition(instrument, name, asset_type, amount, parts, source))
    for node in reversed(NODES):            # Gruppen aus ihren Bausteinen
        if node.key not in amounts:
            amounts[node.key] = sum((amounts[key] for key in CHILDREN[node.key]), ZERO)
    total, targets, rows = sum((amounts[key] for key in LEAVES), ZERO), absolute_targets(settings), []
    for node in NODES:
        weight = amounts[node.key] / total if ZERO < total else None
        rows.append(SchemeRow(node.key, len(path(node.key)) - 1, not CHILDREN[node.key], settings.percent(node.key), amounts[node.key], weight,
                              targets[node.key], weight - targets[node.key] if weight is not None else None,
                              amounts[node.key] - targets[node.key] * total))
    money = distribute_new_money(new_money, [row for row in rows if row.leaf], total) if new_money is not None else ()
    positions.sort(key=lambda item: ZERO - (item.amount or ZERO))
    return SchemeReport(settings, total, outside, tuple(rows), tuple(positions), money, data_revision)


__all__ = ["BY_KEY", "CHILDREN", "LEAVES", "MAX_PARTS", "NODES", "Node", "SchemePosition", "SchemeReport", "SchemeRow", "SchemeSettings",
           "absolute_targets", "path", "scheme_report", "suggest"]
