"""Datenbeschaffung für Risiko, Rebalancing, Kosten und Steuern (V10-358 bis V10-360), nur lesend.

Zielgewichte, Band und risikofreier Zins stehen als Anzeigeeinstellung in ``analyse-einstellungen.json`` im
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
from portman_v10.application.portfolio_health import AnalysisSettings, OpenLot, lot_position
from portman_v10.domain.rational import RationalAmount

SETTINGS_NAME = "analyse-einstellungen.json"
ZERO = RationalAmount(0)
ADVANCE_TAX_KINDS = frozenset({"CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE", "CHURCH_TAX"})


def load_settings(folder: Path) -> AnalysisSettings:
    """Fehlende oder beschädigte Datei: Vorgaben ohne Zielgewichte."""
    try:
        raw = json.loads((folder / SETTINGS_NAME).read_text(encoding="utf-8"))
        settings = AnalysisSettings(tuple((str(key), Decimal(value)) for key, value in raw["targets"].items()),
                                    Decimal(raw["band"]), Decimal(raw["risk_free"]))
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
                                     "band": format(settings.band, "f"), "risk_free": format(settings.risk_free, "f")},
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


def open_positions(store, holdings, classes, as_of: date):
    """Offene Kaufposten je Depot und Wertpapier nach FIFO, bewertet mit dem Kurswert des Bestands."""
    from portman_v10.application.depot_totals import _with_calculated
    from portman_v10.infrastructure.realized_gains import open_lots

    connection = store.connect()
    try:
        connection.execute("BEGIN")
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
            lots = tuple(OpenLot(part.lot.acquired_on, part.quantity, part.cost if part.lot.currency == "EUR" else None)
                         for part in parts)
            covered = sum((lot.quantity for lot in lots), ZERO)
            problem = None
            if broken or covered != quantity:
                shown = [value.display(6).rstrip("0").rstrip(".").replace(".", ",") for value in (covered, quantity)]
                problem = (f"Die Kaufposten ergeben {shown[0]} Stück, der Bestand ist {shown[1]} Stück. "
                           "Die Zuordnung ist damit unsicher; Steuer nicht berechnet.")
            asset_class = classes.get(item.instrument_id)
            exemption = None
            if asset_class in {"ETF", "fund"}:
                characteristic = store.get_fund_characteristic(item.instrument_id, as_of)
                if characteristic is not None:
                    exemption = RationalAmount.from_decimal(characteristic.partial_exemption_rate.text)
            result.append(lot_position(item.account_id, item.instrument_id, quantity, price, lots, asset_class, exemption, problem))
        return tuple(result)
    finally:
        connection.close()
