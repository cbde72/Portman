"""Kachel „Cash“ im Dashboard (V10-362): ausgewählte Geldkonten mit Stand, Zinsen der letzten 12 Monate und Anteil am Vermögen."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)


@dataclass(frozen=True, slots=True)
class CashRow:
    account_id: str
    name: str
    institution: str | None
    currency: str | None
    balance: RationalAmount | None        # None: unbekannt, nie 0
    interest: RationalAmount | None       # brutto, nur EUR; None: unbekannt
    interest_complete: bool
    interest_rate: RationalAmount | None  # p. a. auf den mittleren Kontostand im Verzinsungszeitraum
    share: RationalAmount | None          # Anteil am bekannten EUR-Gesamtvermögen


@dataclass(frozen=True, slots=True)
class CashTile:
    rows: tuple[CashRow, ...]
    selected: int                          # gewählte Konten einschließlich inzwischen deaktivierter
    interest_from: date
    total: RationalAmount | None           # nur EUR
    total_interest: RationalAmount | None
    total_share: RationalAmount | None
    data_revision: int | None


def balance_days(points, start: date, end: date) -> tuple[RationalAmount, int] | None:
    """(Summe Stand × Tage, Tage mit bekanntem Stand) von start bis einschließlich end; None bei unbekanntem Stand.
    points: Änderungstage (Tag, Stand) aufsteigend; der letzte vor start gilt weiter, davor bestand das Konto nicht."""
    total, days = ZERO, 0
    for index, (day, value) in enumerate(points):
        until = min(points[index + 1][0] if index + 1 < len(points) else end + timedelta(days=1), end + timedelta(days=1))
        length = (until - max(day, start)).days
        if length <= 0:
            continue
        if value is None:
            return None
        total, days = total + value * RationalAmount(length), days + length
    return total, days


def accrual_period(postings, start: date, end: date) -> tuple[date, date] | None:
    """Zeitraum, für den die Zinsen aus start..end anfielen: ab der letzten Gutschrift vor start bis zum Tag vor der letzten
    Gutschrift. So passt eine jährliche Gutschrift zum Guthaben ihres Jahres und nicht zum späteren Stand.
    Ohne frühere Gutschrift: höchstens ein Jahr vor der ersten."""
    inside = [day for day in postings if start <= day <= end]
    if not inside:
        return None
    earlier = [day for day in postings if day < start]
    first = max(earlier) if earlier else min(inside) - timedelta(days=365)
    return first, max(inside) - timedelta(days=1)


def yearly_rate(interest: RationalAmount | None, weighted: tuple[RationalAmount, int] | None) -> RationalAmount | None:
    """Zinsen ÷ (Stand × Tage) × 365; None ohne positiven mittleren Stand."""
    if interest is None or interest.numerator == 0 or weighted is None or weighted[0].numerator <= 0:
        return None
    return interest / weighted[0] * RationalAmount(365)


def cash_tile(accounts, balances, interest, weighted, wealth, selected: int, start: date, as_of: date, data_revision) -> CashTile:
    """balances: Konto → (Währung, Stand); interest: Konto → (Betrag, vollständig); weighted: Konto → balance_days über den
    Verzinsungszeitraum; wealth: EUR-Gesamtvermögen oder None."""
    rows = []
    for account in accounts:
        currency, balance = balances.get(account.account_id, (account.currency, None))
        paid, complete = interest.get(account.account_id, (ZERO, True)) if currency == "EUR" else (None, True)
        share = balance / wealth if balance is not None and currency == "EUR" and wealth is not None and wealth.numerator > 0 else None
        rate = yearly_rate(paid, weighted.get(account.account_id))
        rows.append(CashRow(account.account_id, account.name, account.institution, currency, balance, paid, complete, rate, share))
    rows.sort(key=lambda row: (row.balance is None, -(row.balance.numerator / row.balance.denominator) if row.balance is not None else 0, row.name))

    def total(values):
        values = tuple(values)
        return sum(values, ZERO) if values and None not in values else None
    euro = [row for row in rows if row.currency == "EUR"]
    return CashTile(tuple(rows), selected, start, total(row.balance for row in euro), total(row.interest for row in euro),
                    total(row.share for row in euro), data_revision)
