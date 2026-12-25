"""Rendite je Wertpapier (V10-399): TTWROR, IZF und Gewinn aus denselben Monatsstücken wie die Depotrendite.

TTWROR: Zwischen zwei Käufen oder Verkäufen wird der gehaltene Bestand mit dem Handelskurs bewertet; der Einfluss von
Zeitpunkt und Höhe der Käufe fällt dadurch heraus. Erträge erhöhen, Gebühren und Steuern mindern das Ergebnis.
IZF: Zinssatz p. a., mit dem alle Ein- und Auszahlungen den Endwert ergeben. Fehlt in einem Monat ein Kurs, eine
Stückzahl oder ein Betrag, beginnt der Zeitraum erst danach; unbekannte Werte bleiben None (nie 0)."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta
from itertools import groupby

from portman_v10.application.return_metrics import annualized, internal_rate
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
ONE = RationalAmount(1)
MIN_ANNUAL_DAYS = 365   # darunter keine Jahreswerte: Hochrechnen weniger Wochen ergibt Scheinrenditen


@dataclass(frozen=True, slots=True)
class InstrumentEvent:
    """kind: buy, sell, split, earnings, fees oder taxes; value ist stets positiv gemeint (Rückbuchung negativ)."""
    day: date | None
    kind: str
    quantity: RationalAmount | None
    value: RationalAmount | None


@dataclass(frozen=True, slots=True)
class InstrumentMonth:
    """Ein Monat eines Wertpapiers bzw. einer Kette aus Umtausch, Fusion oder Abspaltung (mehrere Kennungen)."""
    instrument_ids: tuple[str, ...]
    period_start: date
    period_end: date
    start_value: RationalAmount
    end_value: RationalAmount
    start_units: RationalAmount | None
    end_units: RationalAmount | None
    price_gain: RationalAmount
    earnings: RationalAmount
    fees: RationalAmount
    taxes: RationalAmount
    problem: str | None              # price, quantity, movement oder category; None = vollständig bewertbar
    events: tuple[InstrumentEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class InstrumentReturnPoint:
    day: date
    value: RationalAmount
    invested: RationalAmount
    ttwror: RationalAmount | None
    gain: RationalAmount             # aufgelaufen seit Beginn, nach Gebühren und Steuern
    earnings: RationalAmount         # aufgelaufene Erträge vor Steuern


@dataclass(frozen=True, slots=True)
class InstrumentYear:
    year: int
    ratio: RationalAmount | None     # TTWROR im Jahr; None = nicht bestimmbar
    gain: RationalAmount
    earnings: RationalAmount


@dataclass(frozen=True, slots=True)
class InstrumentReturn:
    """Ergebnis eines Wertpapiers im letzten lückenlos bewertbaren Zeitraum. complete = seit dem ersten Kauf."""
    instrument_ids: tuple[str, ...]
    held: bool
    complete: bool
    current: bool                    # reicht bis zum Stichtag bzw. bis zum Verkauf
    problem: str | None              # Grund der jüngsten Lücke
    since: date | None = None
    until: date | None = None
    start_value: RationalAmount | None = None
    end_value: RationalAmount | None = None
    buys: RationalAmount | None = None
    sells: RationalAmount | None = None
    price_gain: RationalAmount | None = None
    earnings: RationalAmount | None = None
    fees: RationalAmount | None = None
    taxes: RationalAmount | None = None
    gain: RationalAmount | None = None
    ttwror: RationalAmount | None = None
    ttwror_annual: RationalAmount | None = None
    irr: RationalAmount | None = None
    points: tuple[InstrumentReturnPoint, ...] = ()


@dataclass(frozen=True, slots=True)
class InstrumentReturns:
    as_of: date
    currency: str
    account_ids: tuple[str, ...]
    data_revision: int
    lines: tuple[InstrumentReturn, ...]

    def line(self, instrument_id: str) -> InstrumentReturn | None:
        return next((line for line in self.lines if instrument_id in line.instrument_ids), None)


def _income(event: InstrumentEvent) -> RationalAmount:
    return event.value if event.kind == "earnings" else ZERO - event.value


def _day(month: InstrumentMonth, event: InstrumentEvent) -> date:
    return event.day or month.period_start + (month.period_end - month.period_start) // 2


class _Growth:
    """Verkettet die Teilzeiträume zwischen den Geschäften; factor None = nicht bestimmbar."""

    def __init__(self):
        self.factor: RationalAmount | None = ONE
        self.base: RationalAmount | None = None   # letzter Wert, auf den sich spätere Zahlungen beziehen

    def _apply(self, numerator: RationalAmount, denominator: RationalAmount) -> None:
        if self.factor is not None:
            ratio = numerator / denominator if ZERO < denominator else None
            self.factor = self.factor * ratio if ratio is not None and not ratio < ZERO else None

    def month(self, month: InstrumentMonth) -> None:
        if len(month.instrument_ids) > 1 or month.start_units is None:
            return self._chained(month)
        units, value, pending = month.start_units, month.start_value, ZERO
        ordered = sorted(month.events, key=lambda event: _day(month, event))
        for _key, group in groupby(ordered, key=lambda event: _day(month, event)):
            events = list(group)
            income = sum((_income(event) for event in events if event.kind in ("earnings", "fees", "taxes")), ZERO)
            units = sum((event.quantity for event in events if event.kind == "split"), units)
            trades = [event for event in events if event.kind in ("buy", "sell")]
            traded = sum((event.quantity for event in trades), ZERO)
            if trades and ZERO < traded:
                price = sum((event.value for event in trades), ZERO) / traded
                before = units * price
                if ZERO < units:
                    self._apply(before + pending, value)
                    pending = ZERO
                units = sum((event.quantity if event.kind == "buy" else ZERO - event.quantity for event in trades), units)
                value = units * price
                self.base = before if value < before else value
                if income != ZERO:
                    self._apply(self.base + income, self.base)
            elif ZERO < units:
                pending = pending + income
            elif income != ZERO and self.base is not None:
                self._apply(self.base + income, self.base)   # Zahlung nach dem Verkauf zählt zum letzten Bestand
        if ZERO < units:
            self._apply(month.end_value + pending, value)
            self.base = month.end_value

    def _chained(self, month: InstrumentMonth) -> None:
        """Umtauschmonat: Stückzahlen sind nicht vergleichbar, daher Modified Dietz über den gehaltenen Zeitraum."""
        flows = [(_day(month, event), event.value if event.kind == "buy" else ZERO - event.value)
                 for event in month.events if event.kind in ("buy", "sell")]
        start = month.period_start - timedelta(days=1) if month.start_value != ZERO or not flows else min(flows)[0]
        end = month.period_end if month.end_value != ZERO or not flows else max(flows)[0]
        span = (end - start).days
        capital = month.start_value
        for day, amount in flows:
            weight = RationalAmount(max(0, min(span, (end - day).days)), span) if span > 0 else ONE if ZERO < amount else ZERO
            capital = capital + amount * weight
        gain = month.price_gain + month.earnings - month.fees - month.taxes
        self._apply(capital + gain, capital)
        self.base = month.end_value if month.end_value != ZERO else capital


def _line(ids: tuple[str, ...], months: list[InstrumentMonth], as_of: date) -> InstrumentReturn | None:
    last = months[-1]
    held = last.period_end == as_of and (last.end_units is None or last.end_units != ZERO or last.end_value != ZERO)
    gaps = [index for index, month in enumerate(months) if month.problem]
    problem = months[gaps[-1]].problem if gaps else None
    # Jüngster lückenloser Abschnitt: hinter der letzten Lücke, sonst (Lücke am Ende) davor.
    end = len(months)
    while end and months[end - 1].problem:
        end -= 1
    start = end
    while start and not months[start - 1].problem:
        start -= 1
    run = months[start:end]
    if not run:
        if all(month.start_value == ZERO and month.end_value == ZERO for month in months) and not held:
            return None   # z. B. verfallene Bezugsrechte ohne Kurs
        return InstrumentReturn(ids, held, False, False, problem)
    trades = [(_day(month, event), event) for month in run for event in month.events if event.kind in ("buy", "sell")]
    opening = run[0].start_value
    first = run[0].period_start - timedelta(days=1) if opening != ZERO or not trades else min(day for day, _event in trades)
    end_value = run[-1].end_value
    until = run[-1].period_end
    if end_value == ZERO and trades:
        until = max(day for day, _event in trades)
        # Wertlos geworden statt verkauft: bis zum Monat, in dem der Wert verschwunden ist.
        until = max([until, *(month.period_end for month in run if month.start_value != ZERO and month.end_value == ZERO
                              and not any(event.kind == "sell" for event in month.events))])
    growth, invested, points = _Growth(), opening, [InstrumentReturnPoint(first, opening, opening, ZERO, ZERO, ZERO)]
    flows: dict[date, RationalAmount] = {first: opening} if opening != ZERO else {}
    gain = earnings = ZERO
    for month in run:
        growth.month(month)
        earnings = earnings + month.earnings
        gain = gain + month.price_gain + month.earnings - month.fees - month.taxes
        for event in month.events:
            if event.kind in ("buy", "sell"):
                flow = event.value if event.kind == "buy" else ZERO - event.value
                invested = invested + flow
            elif event.kind in ("earnings", "fees", "taxes"):
                flow = ZERO - _income(event)
            else:
                continue
            # Zahlungen nach dem Verkauf (z. B. Steuerkorrektur) zählen am Verkaufstag.
            day = min(_day(month, event), until)
            flows[day] = flows.get(day, ZERO) + flow
        ratio = growth.factor - ONE if growth.factor is not None else None
        point = InstrumentReturnPoint(min(month.period_end, until), month.end_value, invested, ratio, gain, earnings)
        if month.start_value != ZERO or month.end_value != ZERO or trades and points[-1].day < point.day:
            points.append(point)
        else:
            points[-1] = replace(point, day=points[-1].day)   # nur eine Zahlung ohne Bestand: zum letzten Stand
    totals = {name: sum((getattr(month, name) for month in run), ZERO) for name in ("price_gain", "earnings", "fees", "taxes")}
    ttwror = growth.factor - ONE if growth.factor is not None and growth.base is not None else None
    long_enough = (until - first).days >= MIN_ANNUAL_DAYS
    return InstrumentReturn(
        ids, held, not gaps, end == len(months), problem, first, until, opening, end_value,
        sum((event.value for _day_, event in trades if event.kind == "buy"), ZERO),
        sum((event.value for _day_, event in trades if event.kind == "sell"), ZERO),
        totals["price_gain"], totals["earnings"], totals["fees"], totals["taxes"],
        gain,
        ttwror, annualized(ttwror, (until - first).days) if long_enough else None,
        internal_rate(sorted(flows.items()), until, end_value) if long_enough else None, tuple(points))


def yearly_returns(line: InstrumentReturn) -> tuple[InstrumentYear, ...]:
    """Kalenderjahre aus den aufgelaufenen Werten; Anfangs- und Endjahr zählen nur ab Kauf bzw. bis Verkauf."""
    years, previous = [], line.points[0] if line.points else None
    for year, group in groupby(line.points[1:], key=lambda point: point.day.year):
        last = list(group)[-1]
        ratio = None
        if last.ttwror is not None and previous.ttwror is not None and ZERO < previous.ttwror + ONE:
            ratio = (last.ttwror + ONE) / (previous.ttwror + ONE) - ONE
        years.append(InstrumentYear(year, ratio, last.gain - previous.gain, last.earnings - previous.earnings))
        previous = last
    return tuple(years)


def instrument_returns(pieces, as_of: date) -> tuple[InstrumentReturn, ...]:
    """pieces: alle InstrumentMonth zeitlich geordnet. Umtausch, Fusion und Abspaltung verbinden Wertpapiere zu einer
    Kette; deren Monate werden zusammengezählt, denn der Wert geht ohne Geldfluss vom alten auf das neue Papier über."""
    pieces = list(pieces)
    chains: dict[str, frozenset[str]] = {}
    for piece in pieces:
        members = frozenset().union(*(chains.get(key, frozenset((key,))) for key in piece.instrument_ids))
        for key in members:
            chains[key] = members
    grouped: dict[frozenset[str], dict[date, list[InstrumentMonth]]] = {}
    for piece in pieces:
        grouped.setdefault(chains[piece.instrument_ids[0]], {}).setdefault(piece.period_end, []).append(piece)
    lines = []
    for members, by_month in grouped.items():
        ids = tuple(sorted(members))
        months = [parts[0] if len(parts) == 1 else _combined(ids, parts) for _day_, parts in sorted(by_month.items())]
        line = _line(ids, months, as_of)
        if line is not None:
            lines.append(line)
    return tuple(sorted(lines, key=lambda line: (not line.held, line.instrument_ids)))


def _combined(ids, parts) -> InstrumentMonth:
    def total(name):
        return sum((getattr(part, name) for part in parts), ZERO)
    counts = [part.end_units for part in parts]
    return InstrumentMonth(
        ids, parts[0].period_start, parts[0].period_end, total("start_value"), total("end_value"), None,
        None if any(value is None for value in counts) else sum(counts, ZERO), total("price_gain"), total("earnings"),
        total("fees"), total("taxes"), next((part.problem for part in parts if part.problem), None),
        tuple(event for part in parts for event in part.events))


__all__ = ["InstrumentEvent", "InstrumentMonth", "InstrumentReturn", "InstrumentReturnPoint", "InstrumentReturns",
           "InstrumentYear", "MIN_ANNUAL_DAYS", "instrument_returns", "yearly_returns"]
