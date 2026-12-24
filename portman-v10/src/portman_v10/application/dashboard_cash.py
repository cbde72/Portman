"""Kachel „Cash“ im Dashboard (V10-362): ausgewählte Geldkonten mit Stand, Zinsen der letzten 12 Monate und Anteil am Vermögen."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)


@dataclass(frozen=True, slots=True)
class CashTerms:
    """V10-363: vom Nutzer eingetragene Kondition eines Geldkontos; verändert keine Buchung; daraus rechnet
    nur expected_interest (V10-373)."""
    rate: Decimal | None = None   # Prozent p. a.
    start: date | None = None
    end: date | None = None       # letzter Tag der Laufzeit

    def problem(self) -> str | None:
        if self.rate is not None and (not self.rate.is_finite() or not 0 <= self.rate <= 100 or self.rate.as_tuple().exponent < -4):
            return "Der Zinssatz muss zwischen 0 und 100 % liegen und darf höchstens vier Nachkommastellen haben."
        if self.start is not None and self.end is not None and self.end < self.start:
            return "Das Laufzeitende liegt vor dem Beginn."
        return None

    def days_left(self, as_of: date) -> int | None:
        """Tage bis zum Laufzeitende; negativ nach Ablauf."""
        return (self.end - as_of).days if self.end is not None else None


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
    terms: CashTerms = CashTerms()
    expected: RationalAmount | None = None  # V10-373: Zinsen eines Jahres aus Stand und eingetragenem Satz, Kontowährung

    @property
    def expected_month(self) -> RationalAmount | None:
        """Durchschnitt je Monat: ein Zwölftel der berechneten Jahreszinsen (V10-380)."""
        return self.expected / RationalAmount(12) if self.expected is not None else None


@dataclass(frozen=True, slots=True)
class CashTile:
    rows: tuple[CashRow, ...]
    selected: int                          # gewählte Konten einschließlich inzwischen deaktivierter
    interest_from: date
    total: RationalAmount | None           # nur EUR
    total_interest: RationalAmount | None
    total_share: RationalAmount | None
    data_revision: int | None
    total_expected: RationalAmount | None = None  # nur EUR-Konten mit eingetragenem Satz

    @property
    def total_expected_month(self) -> RationalAmount | None:
        """Durchschnitt je Monat: ein Zwölftel der berechneten Jahreszinsen (V10-380)."""
        return self.total_expected / RationalAmount(12) if self.total_expected is not None else None


def expected_interest(balance: RationalAmount | None, terms: CashTerms, as_of: date) -> RationalAmount | None:
    """Bruttozinsen eines Jahres: Stand am Stichtag × eingetragener Satz, ohne Zinseszins.
    None ohne Satz, bei unbekanntem Stand oder nach Laufzeitende; negativer Stand verzinst sich nicht."""
    left = terms.days_left(as_of)
    if terms.rate is None or balance is None or (left is not None and left < 0):
        return None
    return balance * RationalAmount.from_decimal(format(terms.rate, "f")) / RationalAmount(100) if balance.numerator > 0 else ZERO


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


def cash_tile(accounts, balances, interest, weighted, wealth, selected: int, start: date, as_of: date, data_revision,
              terms=None) -> CashTile:
    """balances: Konto → (Währung, Stand); interest: Konto → (Betrag, vollständig); weighted: Konto → balance_days über den
    Verzinsungszeitraum; wealth: EUR-Gesamtvermögen oder None; terms: Konto → CashTerms."""
    rows = []
    for account in accounts:
        currency, balance = balances.get(account.account_id, (account.currency, None))
        paid, complete = interest.get(account.account_id, (ZERO, True)) if currency == "EUR" else (None, True)
        share = balance / wealth if balance is not None and currency == "EUR" and wealth is not None and wealth.numerator > 0 else None
        rate = yearly_rate(paid, weighted.get(account.account_id))
        entered = (terms or {}).get(account.account_id, CashTerms())
        rows.append(CashRow(account.account_id, account.name, account.institution, currency, balance, paid, complete, rate, share,
                            entered, expected_interest(balance, entered, as_of)))
    rows.sort(key=lambda row: (row.balance is None, -(row.balance.numerator / row.balance.denominator) if row.balance is not None else 0, row.name))

    def total(values):
        values = tuple(values)
        return sum(values, ZERO) if values and None not in values else None
    euro = [row for row in rows if row.currency == "EUR"]
    return CashTile(tuple(rows), selected, start, total(row.balance for row in euro), total(row.interest for row in euro),
                    total(row.share for row in euro), data_revision,
                    total(row.expected for row in euro if row.expected is not None))
