"""Seite Dividenden (Nutzerauftrag 21.12.2026): erhaltene Dividenden je Jahr und Monat sowie eine Schätzung für das
nächste Kalenderjahr. Reine Rechenregel ohne Persistenz; Beträge und Einordnung liefert die Zahlungsauswertung
(``build_payments``, Art „dividends“), Stückzahlen der Depotbestand.

Schätzung: Jede Dividende der letzten zwölf vollen Kalendermonate vor dem Stichtag zählt im selben Monat des
Schätzjahres, hochgerechnet auf den heutigen Bestand (heutige Stückzahl ÷ Stückzahl am Vortag der Zahlung). Verkaufte
Papiere fallen weg; Papiere ohne Zahlung in diesem Zeitraum (z. B. Neukäufe) fehlen. Ist die damalige Stückzahl
unbekannt, zählt der Betrag unverändert und die Schätzung ist unvollständig. Kürzungen, Erhöhungen und
Sonderausschüttungen sind nicht berücksichtigt – außer DivvyDiary meldet die Zahlung im Schätzjahr schon als bestätigt
(``announced_scales``): Dann zählt sie im angekündigten Monat mit dem Verhältnis neuer ÷ alter Betrag je Stück
(gleiche Währung; Steuerquote und Wechselkurs wie bei der Vorjahreszahlung) und ist als „angekündigt“ markiert."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from types import SimpleNamespace
from typing import Literal

from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
Completeness = Literal["complete", "incomplete", "unknown"]
_RANK = {"complete": 0, "incomplete": 1, "unknown": 2}


@dataclass(frozen=True, slots=True)
class DividendYear:
    """Ein Kalenderjahr: zwölf Monatssummen (0 = keine Zahlung) und die Jahressumme in der Berichtswährung."""

    year: int
    months: tuple[RationalAmount | None, ...]
    month_completeness: tuple[Completeness, ...]
    total: RationalAmount | None
    completeness: Completeness
    estimated: bool = False
    month_announced: tuple[bool, ...] = ()  # Schätzjahr: Monat enthält eine von DivvyDiary bestätigte Zahlung


@dataclass(frozen=True, slots=True)
class DividendForecastLine:
    """Schätzung je Wertpapier: Zahlungen im Bezugszeitraum, Stückzahl heute und geschätzte Summe im Schätzjahr."""

    instrument_id: str | None
    paid: RationalAmount | None
    quantity_now: RationalAmount | None
    estimate: RationalAmount | None
    months: tuple[RationalAmount | None, ...]
    completeness: Completeness
    payments: int


@dataclass(frozen=True, slots=True)
class DividendDepot:
    """Kachel „Dividenden je Depot“: Gesamt seit der ersten Zahlung, laufendes Jahr, Vorjahr und Schätzung je Depot
    (account_id None = kein eindeutiges Depot)."""

    account_id: str | None
    current: RationalAmount | None
    current_completeness: Completeness
    previous: RationalAmount | None
    previous_completeness: Completeness
    estimate: RationalAmount | None
    estimate_completeness: Completeness
    total: RationalAmount | None = None
    total_completeness: Completeness = "complete"


@dataclass(frozen=True, slots=True)
class DividendCalendar:
    as_of: date
    currency: str
    account_ids: tuple[str, ...]
    data_revision: int | None
    net: bool
    years: tuple[DividendYear, ...]  # neuestes Jahr zuerst
    forecast: DividendYear
    basis_from: date
    basis_to: date
    forecast_lines: tuple[DividendForecastLine, ...]
    depots: tuple[DividendDepot, ...] = ()


class _Sum:
    """Summe bekannter Werte mit schwächster Vollständigkeit; unbekannte Einzelwerte machen sie unvollständig."""

    __slots__ = ("amount", "completeness", "seen")

    def __init__(self):
        self.amount, self.completeness, self.seen = ZERO, "complete", False

    def add(self, value: RationalAmount | None, completeness: Completeness = "complete") -> None:
        self.seen = True
        if value is None:
            completeness = "incomplete"
        else:
            self.amount = self.amount + value
        if _RANK[completeness] > _RANK[self.completeness]:
            self.completeness = "incomplete" if completeness == "unknown" else completeness


def _year(year: int, cells: dict[int, _Sum], estimated: bool = False, announced=frozenset()) -> DividendYear:
    total = _Sum()
    months, flags = [], []
    for month in range(1, 13):
        cell = cells.get(month)
        if cell is None:
            months.append(ZERO)
            flags.append("complete")
            continue
        months.append(cell.amount)
        flags.append(cell.completeness)
        total.add(cell.amount, cell.completeness)
    return DividendYear(year, tuple(months), tuple(flags), total.amount, total.completeness, estimated,
                        tuple(month in announced for month in range(1, 13)) if estimated else ())


def dividend_years(entries) -> tuple[DividendYear, ...]:
    """Monatssummen je Kalenderjahr aus Zahlungseinträgen (``PaymentEntry``); neuestes Jahr zuerst."""
    cells: dict[int, dict[int, _Sum]] = {}
    for entry in entries:
        cells.setdefault(entry.date.year, {}).setdefault(entry.date.month, _Sum()).add(entry.amount, entry.completeness)
    return tuple(_year(year, cells[year]) for year in sorted(cells, reverse=True))


def basis_period(as_of: date) -> tuple[date, date]:
    """Bezugszeitraum der Schätzung: die zwölf vollen Kalendermonate vor dem Monat des Stichtags (jeder Monat genau
    einmal, auch wenn ein Zahltermin um einige Tage wandert)."""
    first = date(as_of.year - 1, as_of.month, 1)
    last = date(as_of.year, as_of.month, 1).toordinal() - 1
    return first, date.fromordinal(last)


def announced_scales(entries, isin_of, outlook, forecast_year: int, tolerance_days: int = 20) -> dict:
    """Bestätigte Zahlungen des Schätzjahres laut DivvyDiary je Vorgang des Bezugszeitraums.

    ``isin_of[instrument_id]``: ISIN; ``outlook[isin]``: Dividenden wie ``/api/v1/dividends/outlook`` (``pay_date``,
    ``amount`` als Dezimaltext, ``currency``, ``forecast``, ``special``). Zur Zahlung eines Vorgangs gehört der
    DivvyDiary-Eintrag mit dem nächsten Zahltag (höchstens ``tolerance_days`` entfernt), zur Ankündigung der bestätigte
    Eintrag im Schätzjahr rund ein Jahr später in derselben Währung. Ergebnis ``{event_id: (Faktor, Monat)}``."""
    def parsed(item):
        try:
            return date.fromisoformat(str(item["pay_date"])[:10]), RationalAmount.from_decimal(str(item["amount"]))
        except (KeyError, TypeError, ValueError):
            return None

    result = {}
    # Ankündigung → bisherige Zahlung: Mehrere Depots mit demselben Wertpapier teilen sich dieselbe Ankündigung.
    used: dict[tuple[str, date], date] = {}
    for entry in sorted(entries, key=lambda item: item.date):
        isin = isin_of.get(entry.instrument_id) if entry.instrument_id is not None else None
        rows = [(row, parsed(row)) for row in outlook.get(isin, ()) if not row.get("special")] if isin else []
        rows = [(row, value) for row, value in rows if value is not None and ZERO < value[1]]
        past = [(abs((day - entry.date).days), row, day, amount) for row, (day, amount) in rows
                if day.year < forecast_year and abs((day - entry.date).days) <= tolerance_days]
        if not past:
            continue
        _, prior, prior_day, prior_amount = min(past, key=lambda item: item[0])
        target = date(prior_day.year + 1, prior_day.month, min(prior_day.day, 28))
        coming = [(abs((day - target).days), day, amount) for row, (day, amount) in rows
                  if day.year == forecast_year and not row.get("forecast") and row.get("currency") == prior.get("currency")
                  and abs((day - target).days) <= tolerance_days + 10 and used.get((isin, day), prior_day) == prior_day]
        if not coming:
            continue
        _, day, amount = min(coming, key=lambda item: item[0])
        used[(isin, day)] = prior_day
        result[entry.event_id] = (amount / prior_amount, day.month)
    return result


def forecast(entries, quantities_at, quantities_now, forecast_year: int,
             scales=None) -> tuple[DividendYear, tuple[DividendForecastLine, ...]]:
    """Schätzung des Jahres ``forecast_year`` aus den Zahlungen des Bezugszeitraums.

    ``quantities_at[(instrument_id, tag)]``: Stückzahl am Vortag der Zahlung (None = unbekannt);
    ``quantities_now[instrument_id]``: Stückzahl heute (fehlt = 0, None = unbekannt);
    ``scales[event_id]``: (Faktor, Monat) einer angekündigten Zahlung aus ``announced_scales``."""
    scales = scales or {}
    announced: set[int] = set()
    total_cells: dict[int, _Sum] = {}
    lines: dict[str | None, dict] = {}
    for entry in entries:
        instrument = entry.instrument_id
        completeness = entry.completeness
        amount = entry.amount
        if instrument is None:
            estimate = amount  # Ertrag ohne eindeutiges Wertpapier: unverändert übernommen
            completeness = "incomplete" if completeness == "complete" else completeness
        else:
            now = quantities_now.get(instrument, ZERO)
            then = quantities_at.get((instrument, entry.date))
            if now is not None and now == ZERO:
                estimate = ZERO
            elif amount is None:
                estimate = None
            elif now is None or then is None or not ZERO < then:
                estimate = amount  # Stückzahl unbekannt: Betrag wie gezahlt, Schätzung unvollständig
                completeness = "incomplete" if completeness == "complete" else completeness
            else:
                estimate = amount * now / then
        month = entry.date.month
        scale = scales.get(getattr(entry, "event_id", None))
        if scale is not None and estimate is not None:
            estimate, month = estimate * scale[0], scale[1]
            announced.add(month)
        line = lines.setdefault(instrument, {"paid": _Sum(), "estimate": _Sum(), "months": {}, "count": 0,
                                             "now": quantities_now.get(instrument, ZERO) if instrument else None})
        line["paid"].add(amount, entry.completeness)
        line["estimate"].add(estimate, completeness)
        line["months"].setdefault(month, _Sum()).add(estimate, completeness)
        line["count"] += 1
        total_cells.setdefault(month, _Sum()).add(estimate, completeness)
    result = []
    for instrument, line in lines.items():
        months = tuple(line["months"][month].amount if month in line["months"] else ZERO for month in range(1, 13))
        result.append(DividendForecastLine(instrument, line["paid"].amount, line["now"], line["estimate"].amount, months,
                                           line["estimate"].completeness, line["count"]))
    result.sort(key=lambda line: (ZERO - (line.estimate or ZERO), line.instrument_id or ""))
    return _year(forecast_year, total_cells, estimated=True, announced=announced), tuple(result)


def depot_summary(entries, basis, event_depots, quantities_at, quantities_now, as_of: date,
                  scales=None) -> tuple[DividendDepot, ...]:
    """Je Depot: Dividenden des laufenden Jahres und des Vorjahres sowie die Schätzung des Folgejahres nach derselben
    Regel wie ``forecast``, aber mit Stückzahlen je Depot. ``event_depots[event_id]``: Depots der Wertpapierzuordnung;
    ein Vorgang mit keinem oder mehreren Depots zählt unter „ohne eindeutiges Depot“ (None).
    ``quantities_at[((depot, instrument), tag)]`` und ``quantities_now[(depot, instrument)]`` wie bei ``forecast``."""
    def depot_of(entry):
        depots = event_depots.get(entry.event_id, set())
        return next(iter(depots)) if len(depots) == 1 else None

    current: dict[str | None, _Sum] = {}
    previous: dict[str | None, _Sum] = {}
    totals: dict[str | None, _Sum] = {}
    for entry in entries:
        totals.setdefault(depot_of(entry), _Sum()).add(entry.amount, entry.completeness)
        target = current if entry.date.year == as_of.year else previous if entry.date.year == as_of.year - 1 else None
        if target is not None:
            target.setdefault(depot_of(entry), _Sum()).add(entry.amount, entry.completeness)
    estimates: dict[str | None, _Sum] = {}
    grouped: dict[str | None, list] = {}
    for entry in basis:
        depot = depot_of(entry)
        key = (depot, entry.instrument_id) if depot is not None and entry.instrument_id is not None else None
        grouped.setdefault(depot, []).append(SimpleNamespace(date=entry.date, amount=entry.amount, instrument_id=key,
                                                             completeness=entry.completeness, event_id=entry.event_id))
    for depot, items in grouped.items():
        year, _ = forecast(items, quantities_at, quantities_now, as_of.year + 1, scales)
        estimates.setdefault(depot, _Sum()).add(year.total, year.completeness)
    result = []
    empty = _Sum()
    for depot in set(totals) | set(estimates):
        parts = [current.get(depot, empty), previous.get(depot, empty), estimates.get(depot, empty), totals.get(depot, empty)]
        result.append(DividendDepot(depot, *(value for part in parts for value in (part.amount, part.completeness))))
    result.sort(key=lambda item: (item.account_id is None, ZERO - (item.estimate or ZERO), item.account_id or ""))
    return tuple(result)
