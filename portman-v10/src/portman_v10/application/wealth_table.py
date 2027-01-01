"""V10-502: Monatstabelle beim Sparziel – Haus, Gesamtvermögen, Festgeld (Cash) und Wertpapiere mit Veränderungen.

Eingetragene Monate gelten wie angegeben. Für Monate danach liefert Portman Cashbestand und Depotwert, der Hauswert gilt bis zur
nächsten Eingabe weiter. Das Gesamtvermögen läuft mit Portmans Veränderung weiter: Was Portman nicht kennt (z. B. Altersvorsorge
abzüglich Darlehen), ergibt sich aus der letzten Angabe minus Portmans eigenem Stand desselben Monats. So zählt ein Konto, das
in der eingetragenen Tabelle nur im Gesamtvermögen steckt, in Portman aber zum Cash gehört, nicht doppelt.
Veränderungen werden nur zwischen Werten derselben Quelle gebildet; unbekannt bleibt unbekannt.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

FIELDS = ("house", "total", "cash", "securities")
LIMIT = Decimal(10) ** 10
Month = tuple[int, int]


@dataclass(frozen=True, slots=True)
class MonthEntry:
    """Eingetragene Werte eines Monatsendes in EUR; ``other`` ersetzt ``total``, wenn Portman Cash und Depots liefert."""
    house: Decimal | None = None
    total: Decimal | None = None
    cash: Decimal | None = None
    securities: Decimal | None = None
    other: Decimal | None = None

    def problem(self) -> str | None:
        values = [value for value in (self.house, self.total, self.cash, self.securities, self.other) if value is not None]
        if any(not value.is_finite() or abs(value) > LIMIT for value in values):
            return "Die Beträge müssen gültige Zahlen unter 10 Milliarden Euro sein."
        if (self.cash is None) != (self.securities is None):
            return "Festgeld und Wertpapiere bitte beide angeben oder beide leer lassen; leer rechnet Portman."
        if self.total is not None and self.other is not None:
            return "Bitte entweder das Gesamtvermögen oder das übrige Vermögen angeben."
        return None


@dataclass(frozen=True, slots=True)
class MonthValue:
    """Cash und Depotwert laut Portman am Monatsende (laufender Monat: heute)."""
    cash: Decimal | None
    securities: Decimal | None
    complete: bool = True


@dataclass(frozen=True, slots=True)
class Change:
    amount: Decimal | None = None
    ratio: Decimal | None = None


@dataclass(frozen=True, slots=True)
class WealthRow:
    month: Month
    house: Decimal | None
    total: Decimal | None
    cash: Decimal | None
    securities: Decimal | None
    both: Decimal | None
    cash_change: Change
    securities_change: Change
    both_change: Change
    year_growth: Decimal | None    # Gesamt gegenüber Januar des Vorjahrs (Januarzeile) bzw. Januar des Jahres (jüngste Zeile je Quelle)
    computed: bool                 # Cash und Wertpapiere aus Portman
    complete: bool
    carried: bool                  # Haus oder übriges Vermögen aus einem früheren Monat


@dataclass(frozen=True, slots=True)
class WealthTable:
    rows: tuple[WealthRow, ...] = ()     # ältester Monat zuerst
    means: tuple[Change, Change, Change] = (Change(), Change(), Change())
    gains: tuple[Decimal | None, Decimal | None, Decimal | None] = (None, None, None)
    data_revision: int | None = None


@dataclass(frozen=True, slots=True)
class ParsedTable:
    entries: dict[Month, MonthEntry] = field(default_factory=dict)
    notes: tuple[str, ...] = ()


def next_month(month: Month) -> Month:
    return (month[0] + month[1] // 12, month[1] % 12 + 1)


def previous_month(month: Month) -> Month:
    return (month[0] - 1, 12) if month[1] == 1 else (month[0], month[1] - 1)


def _number(text: str) -> Decimal | None:
    value = re.sub(r"[\s€\u00a0]", "", text)
    if not value:
        return None
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", value) or "," in value:
        value = value.replace(".", "").replace(",", ".")
    if not re.fullmatch(r"-?\d{1,10}(\.\d{1,8})?", value):
        raise ValueError(f"„{text.strip()}“ ist keine gültige Zahl.")
    return Decimal(value)


def parse_table(text: str) -> ParsedTable:
    """Aus der Tabellenkalkulation eingefügte Zeilen: Jahr, Monat, Haus, Gesamt, –, Festgeld, –, –, Wertpapier, –, –, Summe.

    Veränderungen und Prozente werden nicht übernommen, sondern neu gerechnet. Eine Zeile mit falschem Jahr zwischen zwei
    Nachbarmonaten wird der Reihenfolge nach eingeordnet und gemeldet."""
    entries: dict[Month, MonthEntry] = {}
    notes: list[str] = []
    last: Month | None = None
    for cells in csv.reader(io.StringIO(text.replace("\r\n", "\n").replace("\r", "\n")), delimiter="\t"):
        cells = [cell.strip() for cell in cells]
        if not cells or not re.fullmatch(r"(19|20)\d\d", cells[0]):
            continue   # Überschriften, Summen und Leerzeilen
        number = re.match(r"(\d{1,2})(?!\d)", cells[1]) if len(cells) > 1 else None
        if number is None or not 1 <= int(number.group(1)) <= 12:
            raise ValueError(f"Zeile „{cells[0]}“: Monat nicht erkannt. Bitte die Spalten ab dem Jahr kopieren.")
        month = (int(cells[0]), int(number.group(1)))
        if last is not None and month != next_month(last) and month[1] == next_month(last)[1]:
            notes.append(f"{month[1]:02}/{month[0]} steht nach {last[1]:02}/{last[0]} und wurde als {month[1]:02}/{next_month(last)[0]} übernommen.")
            month = next_month(last)
        if month in entries:
            raise ValueError(f"Der Monat {month[1]:02}/{month[0]} kommt doppelt vor.")
        cells += [""] * (12 - len(cells))
        entry = MonthEntry(*(_number(cells[index]) for index in (2, 3, 5, 8)))
        if problem := entry.problem():
            raise ValueError(f"{month[1]:02}/{month[0]}: {problem}")
        both = _number(cells[11])
        if both is not None and entry.cash is not None and abs(entry.cash + entry.securities - both) > 2:
            notes.append(f"{month[1]:02}/{month[0]}: Festgeld und Wertpapiere ergeben nicht die angegebene Summe; gerechnet wird mit den Einzelwerten.")
        if entry != MonthEntry():
            entries[month] = entry
        last = month
    if not entries:
        raise ValueError("Keine Monatszeile erkannt. Bitte die Zeilen mit Jahr und Monat in den ersten beiden Spalten einfügen.")
    return ParsedTable(entries, tuple(notes))


def _change(before: Decimal | None, after: Decimal | None) -> Change:
    if before is None or after is None:
        return Change()
    return Change(after - before, (after - before) / before if before > 0 else None)


def _mean(values) -> Decimal | None:
    known = [value for value in values if value is not None]
    return sum(known) / len(known) if known else None


def months_to_compute(entries: dict[Month, MonthEntry], today: date, limit: int = 36) -> tuple[Month, ...]:
    """Monate ohne eingetragenes Festgeld samt Vormonat als Vergleich, höchstens die jüngsten ``limit``."""
    current = (today.year, today.month)
    first = min((month for month in entries if month <= current), default=(today.year - 1, 1))
    wanted, month = set(), first
    while month <= current:
        if entries.get(month, MonthEntry()).cash is None:
            wanted |= {month} | ({previous_month(month)} if month != first else set())
        month = next_month(month)
    stated = max((month for month, entry in entries.items() if entry.total is not None and month <= current), default=None)
    if wanted and stated is not None:
        wanted.add(stated)   # Vergleichsstand für das Gesamtvermögen
    return tuple(sorted(wanted)[-limit:])


def build_table(entries: dict[Month, MonthEntry], values: dict[Month, MonthValue], today: date, data_revision: int | None = None) -> WealthTable:
    current = (today.year, today.month)
    months = sorted(month for month in {*entries, *values} if month <= current)
    if entries and months:
        months = [month for month in months if month >= min(entries)]
    last_entered = max((month for month, entry in entries.items() if entry.cash is not None), default=None)
    rows: list[WealthRow] = []
    house = other = None
    for month in months:
        entry = entries.get(month, MonthEntry())
        computed = entry.cash is None
        value = values.get(month) if computed else MonthValue(entry.cash, entry.securities)
        cash, securities = (value.cash, value.securities) if value else (None, None)
        both = cash + securities if cash is not None and securities is not None else None
        if entry.total is not None:
            known = values.get(month)
            other = entry.total - known.cash - known.securities if known and known.cash is not None and known.securities is not None else None
        elif entry.other is not None:
            other = entry.other
        # Fortgeschrieben wird nur nach der eingetragenen Tabelle; Lücken darin bleiben sichtbar.
        after = last_entered is None or month > last_entered
        carried = after and ((entry.house is None and house is not None) or (entry.total is None and entry.other is None and other is not None))
        house = entry.house if entry.house is not None else house
        total = entry.total if entry.total is not None else both + other if (after or entry.other is not None) and both is not None and other is not None else None
        before = rows[-1] if rows and rows[-1].month == previous_month(month) else None
        if before is None:
            earlier = MonthValue(None, None)
        elif before.computed == computed:
            earlier = MonthValue(before.cash, before.securities)
        elif computed:   # Wechsel von der eingetragenen Tabelle zu Portman: mit Portmans eigenem Vormonat vergleichen
            earlier = values.get(before.month) or MonthValue(None, None)
        else:
            earlier = MonthValue(None, None)
        earlier_both = earlier.cash + earlier.securities if earlier.cash is not None and earlier.securities is not None else None
        rows.append(WealthRow(month, entry.house if not after else house, total, cash, securities, both,
                              _change(earlier.cash, cash), _change(earlier.securities, securities), _change(earlier_both, both), None,
                              computed, value is not None and value.complete, carried))
    by_month = {row.month: row for row in rows}
    for index, row in enumerate(rows):
        year, month = row.month
        newest = index == len(rows) - 1 or rows[index + 1].computed != row.computed
        base = by_month.get((year - 1, 1)) if month == 1 else by_month.get((year, 1)) if newest else None
        if base is not None and base.total is not None and base.total > 0 and row.total is not None and base.computed == row.computed:
            rows[index] = WealthRow(**{name: getattr(row, name) for name in WealthRow.__slots__} | {"year_growth": (row.total - base.total) / base.total})
    names = ("cash", "securities", "both")
    changes = [[getattr(row, f"{name}_change") for row in rows] for name in names]
    return WealthTable(tuple(rows), tuple(Change(_mean(item.amount for item in group), _mean(item.ratio for item in group)) for group in changes),
                       tuple(sum(amounts) if (amounts := [item.amount for item in group if item.amount is not None]) else None for group in changes), data_revision)
