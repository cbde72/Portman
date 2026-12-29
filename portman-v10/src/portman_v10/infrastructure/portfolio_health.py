"""Datenbeschaffung für Risiko, Rebalancing, Kosten und Steuern (V10-358 bis V10-360), nur lesend.

Zielgewichte, Band, risikofreier Zins und die Regeln des Ist-Stands stehen als Anzeigeeinstellung in ``analyse-einstellungen.json`` im
Datenordner (kein Buchungsinhalt). Kurse für die Korrelation kommen ausschließlich aus dem lokalen Kurscache.
"""

from __future__ import annotations

import json
import os
from bisect import bisect_right
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.application.portfolio_check import PortfolioRules
from portman_v10.application.portfolio_health import AnalysisSettings, OpenLot, lot_position
from portman_v10.domain.rational import RationalAmount

SETTINGS_NAME = "analyse-einstellungen.json"
ZERO = RationalAmount(0)
ADVANCE_TAX_KINDS = frozenset({"CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE", "CHURCH_TAX"})


RULE_VALUES = ("max_single", "max_fund", "min_position", "max_ter", "max_overlap", "tolerance")
RULE_TARGETS = ("positions", "regions", "sectors")


def _rules(raw) -> PortfolioRules:
    """Unlesbare Regeln gelten als nicht gesetzt; die übrigen Einstellungen bleiben davon unberührt."""
    try:
        values = {key: Decimal(raw[key]) for key in RULE_VALUES if raw.get(key) is not None}
        targets = {key: tuple((str(name), Decimal(value)) for name, value in raw.get(key, {}).items()) for key in RULE_TARGETS}
        rules = PortfolioRules(**values, **targets)
        return PortfolioRules() if rules.problem() else rules
    except (ValueError, TypeError, AttributeError, InvalidOperation):
        return PortfolioRules()


def _rules_json(rules: PortfolioRules) -> dict:
    values = {key: format(getattr(rules, key), "f") for key in RULE_VALUES if getattr(rules, key) is not None}
    return {**values, **{key: {name: format(value, "f") for name, value in getattr(rules, key)} for key in RULE_TARGETS}}


def load_settings(folder: Path) -> AnalysisSettings:
    """Fehlende oder beschädigte Datei: Vorgaben ohne Zielgewichte."""
    try:
        raw = json.loads((folder / SETTINGS_NAME).read_text(encoding="utf-8"))
        settings = AnalysisSettings(tuple((str(key), Decimal(value)) for key, value in raw["targets"].items()),
                                    Decimal(raw["band"]), Decimal(raw["risk_free"]), _rules(raw.get("rules") or {}))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation):
        return AnalysisSettings()
    return AnalysisSettings() if settings.problem() else settings


def save_settings(folder: Path, settings: AnalysisSettings) -> AnalysisSettings:
    problem = settings.problem()
    if problem:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, problem)
    target = folder / SETTINGS_NAME
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps({"targets": {key: format(value, "f") for key, value in settings.targets},
                                     "band": format(settings.band, "f"), "risk_free": format(settings.risk_free, "f"),
                                     "rules": _rules_json(settings.rules)},
                                    ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, target)
    return settings


def cached_prices(cache, isins: dict[str, str], as_of: date) -> dict[str, dict[date, float]]:
    """Bereinigte Schlusskurse in EUR je Wertpapier aus dem lokalen Cache; Fremdwährung mit EZB-Kurs (≤ 7 Tage alt)."""
    start = as_of - timedelta(days=3 * 366 + 21)
    result: dict[str, dict[date, float]] = {}
    rates: dict[str, tuple[list[date], list[Decimal]]] = {}
    for key, isin in isins.items():
        try:
            rows = cache.read(isin, start, as_of)
        except ValueError:
            continue
        values = {}
        for row in rows:
            day, value, currency = date.fromisoformat(row["day"]), row["value"], row["currency"]
            if currency in {"GBp", "GBX"}:
                currency, value = "GBP", value / 100
            if currency != "EUR":
                if currency not in rates:
                    series = cache.read(currency, start - timedelta(days=7), as_of, provider="ecb", basis="per_eur", kind="fx")
                    rates[currency] = ([date.fromisoformat(item["day"]) for item in series], [item["value"] for item in series])
                days, numbers = rates[currency]
                index = bisect_right(days, day) - 1
                if index < 0 or (day - days[index]).days > 7:
                    continue
                value = value / numbers[index]
            values[day] = float(value)
        if values:
            result[key] = values
    return result


def advance_tax_paid(overview, account_ids, as_of: date) -> tuple[RationalAmount, bool]:
    """Belegte Steuer auf Vorabpauschalen der Depots im Steuerjahr (EUR) und ob jeder Betrag bekannt ist."""
    total, complete = ZERO, True
    for entry in overview.advance_taxes:
        if entry.depot_account_id not in account_ids:
            complete = complete and entry.depot_account_id is not None
            continue
        if entry.accrual_date is not None and entry.accrual_date > as_of:
            continue
        for item in entry.components:
            if item.component_type != "advance_tax" or item.subtype not in ADVANCE_TAX_KINDS:
                continue
            if item.amount is None or item.currency != "EUR":
                complete = False
            else:
                total = total + RationalAmount.from_decimal(item.amount.text)
    return total, complete


def acquired_before(lot, year: int) -> date | None:
    """Kaufdatum für die Zwölftelung; ein Anfangsbestand ohne Kaufdatum aus einem früheren Jahr zählt sicher mit vollen
    zwölf Monaten (sein Tag genügt), im selben Jahr bleibt das Datum unbekannt."""
    if lot.acquired_on is None and lot.latest_day is not None and lot.latest_day.year < year:
        return lot.latest_day
    return lot.acquired_on


def lot_advances(connection, account_id: str, instrument_id: str, parts, as_of: date):
    """Belegte Vorabpauschalen je Stück der offenen Kaufposten und Kalenderjahre ohne zuordenbaren Betrag.

    Eine Mitteilung gilt für die am Ende des Vorjahres vorhandenen Kaufposten; Korrekturen (auch negative) zählen mit.
    Nichts wird geschätzt: Ein fehlendes Jahr bleibt genannt, denn die Steuer kann dann niedriger sein."""
    from portman_v10.application.advance_tax import FIRST_ADVANCE_YEAR, NO_ADVANCE_YEARS, allocate_to_lots
    from portman_v10.infrastructure.realized_gains import open_lots
    from portman_v10.infrastructure.tax_notices import distinct_notices

    totals: dict[int, RationalAmount | None] = {}
    for row in distinct_notices(connection.execute(
            "SELECT * FROM instrument_tax_notices WHERE notice_kind='ADVANCE_TAX' "
            "AND instrument_id=? AND depot_account_id=? AND accrual_date<=? ORDER BY created_at,notice_id",
            (instrument_id, account_id, as_of.isoformat()))):
        year = date.fromisoformat(row["accrual_date"]).year - 1
        stated = [item for item in json.loads(row["components_json"])
                  if item.get("category") == "tax_detail" and item.get("kind") == "advance_before_partial_exemption"]
        if len(stated) != 1 or stated[0].get("amount") is None or stated[0].get("currency") != "EUR":
            totals[year] = None
        elif totals.get(year, ZERO) is not None:
            totals[year] = totals.get(year, ZERO) + RationalAmount.from_decimal(stated[0]["amount"])
    per_unit = {part.lot.lot_id: ZERO for part in parts}
    gaps = set()
    # Ein Anfangsbestand ohne Kaufdatum lag spätestens an seinem Tag im Depot; ohne ihn fehlten ältere Jahre ohne Hinweis.
    known = [part.lot.acquired_on or part.lot.latest_day for part in parts]
    first = min((day.year for day in known if day), default=as_of.year)
    for year in range(max(FIRST_ADVANCE_YEAR, first), as_of.year):
        held = [part.lot.lot_id for part in parts if part.lot.acquired_on is None or part.lot.acquired_on.year <= year]
        if not held or (year not in totals and year in NO_ADVANCE_YEARS):
            continue
        shares = {}
        if totals.get(year) is not None:
            at_year_end, broken = open_lots(connection, account_id, instrument_id, date(year, 12, 31))
            if not broken:
                shares = allocate_to_lots(totals[year], [(part.lot.lot_id, acquired_before(part.lot, year), part.quantity)
                                                         for part in at_year_end], year)
        for lot_id in held:
            if lot_id in shares:
                per_unit[lot_id] = per_unit[lot_id] + shares[lot_id]
            else:
                gaps.add(year)
    return per_unit, tuple(sorted(gaps))


LEGACY_DAY = date(2017, 12, 31)
LEGACY_LOOKBACK_DAYS = 10


def legacy_gains(connection, instrument, parts, closes, as_of: date) -> dict[str, tuple[RationalAmount, bool]]:
    """V10-453: Je Kaufposten von vor 2018 der Gewinn bis 31.12.2017 (EUR) und ob er unbekannt ist (§ 56 Abs. 2 und 3 InvStG).

    Der Wert stammt vom letzten Schlusskurs 2017. Nach einer Fusion gilt der Wert des Vorgängerfonds; er ist nicht
    gespeichert, deshalb bleiben Posten unbekannt, die erst mit oder nach der Fusion in dieses Papier kamen."""
    old = [part for part in parts if part.lot.acquired_on is None or part.lot.acquired_on <= LEGACY_DAY]
    if not old:
        return {}
    marks = ",".join("?" for _ in old)
    available = {row[0]: row[1] for row in connection.execute(
        "SELECT l.lot_id,COALESCE(p.effective_date,o.effective_date,l.acquired_on) FROM acquisition_lots l "
        "LEFT JOIN positions p ON p.position_id=l.origin_position_id LEFT JOIN opening_entries o ON o.lot_id=l.lot_id "
        f"WHERE l.lot_id IN ({marks})", [part.lot.lot_id for part in old])}
    merged = connection.execute(
        "SELECT MIN(p.effective_date) FROM positions p JOIN events e ON e.event_id=p.event_id WHERE p.instrument_id=? "
        "AND e.kind IN ('capital_exchange','capital_merger','capital_spin_off') AND p.effective_date>? "
        "AND p.quantity_decimal NOT LIKE '-%'", (instrument.instrument_id, LEGACY_DAY.isoformat())).fetchone()[0]
    close = closes.last(instrument, LEGACY_DAY, LEGACY_LOOKBACK_DAYS, as_of)
    result = {}
    for part in old:
        since = available.get(part.lot.lot_id)
        dated = part.lot.acquired_on or (part.lot.latest_day if part.lot.latest_day and part.lot.latest_day <= LEGACY_DAY else None)
        if (close is None or dated is None or part.cost is None or part.lot.currency != "EUR"
                or merged is not None and (since is None or merged <= since)):
            result[part.lot.lot_id] = ZERO, True
        else:
            result[part.lot.lot_id] = close[1] * part.quantity - part.cost, False
    return result


def open_positions(store, holdings, classes, as_of: date):
    """Offene Kaufposten je Depot und Wertpapier nach FIFO, bewertet mit dem Kurswert des Bestands."""
    from portman_v10.application.depot_totals import _with_calculated
    from portman_v10.infrastructure.cached_closes import CachedCloses
    from portman_v10.infrastructure.realized_gains import open_lots
    from portman_v10.infrastructure.split_prices import SplitPriceAdjuster

    funds = {item.instrument_id for item in holdings.items if classes.get(item.instrument_id) in {"ETF", "fund"}}
    masters = {item.instrument_id: item for item in store.get_instruments(tuple(funds))} if funds else {}
    connection = store.connect()
    closes = None
    try:
        connection.execute("BEGIN")
        closes = CachedCloses(store.path.parent, SplitPriceAdjuster(connection)).__enter__()
        result = []
        for item in holdings.items:
            quantity = item.current_quantity
            if quantity is None or not ZERO < quantity:
                continue
            valued = _with_calculated(item, {})
            price = None
            if valued.market_value is not None and valued.market_value_currency == "EUR":
                price = RationalAmount.from_decimal(valued.market_value.text) / quantity
            parts, broken = open_lots(connection, item.account_id, item.instrument_id, as_of)
            asset_class = classes.get(item.instrument_id)
            advances, gaps = lot_advances(connection, item.account_id, item.instrument_id, parts, as_of) if asset_class in {"ETF", "fund"} else ({}, ())
            legacy = legacy_gains(connection, masters[item.instrument_id], parts, closes, as_of) if item.instrument_id in masters else {}
            lots = tuple(OpenLot(part.lot.acquired_on, part.quantity, part.cost if part.lot.currency == "EUR" else None, None, None, None,
                                 advances.get(part.lot.lot_id, ZERO) * part.quantity, *legacy.get(part.lot.lot_id, (ZERO, False)))
                         for part in parts)
            covered = sum((lot.quantity for lot in lots), ZERO)
            problem = None
            if broken or covered != quantity:
                shown = [value.display(6).rstrip("0").rstrip(".").replace(".", ",") for value in (covered, quantity)]
                problem = (f"Die Kaufposten ergeben {shown[0]} Stück, der Bestand ist {shown[1]} Stück. "
                           "Die Zuordnung ist damit unsicher; Steuer nicht berechnet.")
            exemption = None
            if asset_class in {"ETF", "fund"}:
                characteristic = store.get_fund_characteristic(item.instrument_id, as_of)
                if characteristic is not None:
                    exemption = RationalAmount.from_decimal(characteristic.partial_exemption_rate.text)
            result.append(lot_position(item.account_id, item.instrument_id, quantity, price, lots, asset_class, exemption, problem, gaps))
        return tuple(result)
    finally:
        if closes is not None:
            closes.__exit__(None, None, None)
        connection.close()
