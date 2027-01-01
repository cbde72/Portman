"""Vermögen je Bankinstitut (Nutzerauftrag 7. Dezember 2026): exakte, währungsgetrennte Summen aus Kernwerten.

Geldkonten zählen mit ihrem Stand laut Bestandsindex (``Overview``), Depots mit dem Kurswert laut Finanzreport
(``DepotMetricTotal`` „market_value“); ohne Report zählt der berechnete Kurswert der letzten Abrechnung und wird
gezählt (``calculated_count``, Nutzerentscheidung 8. Dezember 2026). Banksummen erfordern vollständige Werte.
Cash und Gesamtvermögen des Profils zeigen gekennzeichnet die Summe der bekannten Werte.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from calendar import monthrange
from typing import Literal

from portman_v10.application.contracts import Account, DepotMetricTotal, Overview
from portman_v10.domain.values import ExactValue, sum_decimal_text
from portman_v10.domain.rational import RationalAmount

NO_INSTITUTION = ""


@dataclass(frozen=True, slots=True)
class AccountValue:
    """Wert eines Kontos in einer Währung; ``amount`` None = unbekannt. Ohne Währung: Wert im Beleg ohne Währung."""
    account_id: str
    kind: Literal["cash", "position"]
    currency: str | None
    amount: ExactValue | None
    calculated_count: int = 0  # darin enthaltene berechnete Werte (Kurswert aus letzter Abrechnung)
    reported: bool = True  # False: weder Wert noch Währung belegt (kein Kurswert), nicht „Wert ohne Währung“


@dataclass(frozen=True, slots=True)
class CurrencyTotal:
    currency: str | None
    amount: ExactValue | None
    value_count: int
    unavailable_count: int
    calculated_count: int = 0
    not_reported: bool = False  # Gruppe ohne Währung besteht nur aus Werten ohne belegten Kurswert

    @property
    def completeness(self) -> Literal["complete", "incomplete", "unknown", "not_reported"]:
        if self.currency is None:
            return "not_reported" if self.not_reported else "unknown"
        return "incomplete" if self.unavailable_count else "complete"


@dataclass(frozen=True, slots=True)
class InstitutionAccount:
    account: Account
    values: tuple[AccountValue, ...]


@dataclass(frozen=True, slots=True)
class InstitutionTotal:
    institution: str  # NO_INSTITUTION: Konten ohne Bankangabe
    accounts: tuple[InstitutionAccount, ...]
    totals: tuple[CurrencyTotal, ...]

    @property
    def cash(self) -> tuple[CurrencyTotal, ...]:
        """Cash-Bestand der einbezogenen Geldkonten, mit derselben Teilsummenregel wie beim Gesamt-Cash."""
        return currency_totals((value for member in self.accounts if member.account.include_in_total
                                for value in member.values if value.kind == "cash"), allow_partial=True)


@dataclass(frozen=True, slots=True)
class WealthByInstitution:
    institutions: tuple[InstitutionTotal, ...]
    wealth: tuple[CurrencyTotal, ...]  # Gesamtvermögen: Geldkonten und Depots aller Banken
    cash: tuple[CurrencyTotal, ...]  # davon Geldkonten
    data_revision: int | None = None


@dataclass(frozen=True, slots=True)
class ProfileAllocation:
    cash_ratio: RationalAmount | None
    securities_ratio: RationalAmount | None
    incomplete: bool
    other_currency: bool


def profile_allocation(totals: WealthByInstitution, currency: str = "EUR") -> ProfileAllocation:
    """Anteile am bekannten Gesamtvermögen derselben Währung wie die Profil-Kennzahlen."""
    wealth = next((total for total in totals.wealth if total.currency == currency), None)
    cash = next((total for total in totals.cash if total.currency == currency), None)
    incomplete = any(total.unavailable_count for total in (*totals.wealth, *totals.cash)
                     if total.currency in (None, currency))
    other_currency = any(total.currency not in (None, currency) for total in totals.wealth)
    total_value = RationalAmount.from_decimal(wealth.amount.text) if wealth and wealth.amount is not None else None
    cash_value = (RationalAmount(0) if cash is None else
                  RationalAmount.from_decimal(cash.amount.text) if cash.amount is not None else None)
    if total_value is None or total_value.numerator <= 0 or cash_value is None:
        return ProfileAllocation(None, None, incomplete, other_currency)
    cash_ratio = cash_value / total_value
    return ProfileAllocation(cash_ratio, RationalAmount(1) - cash_ratio, incomplete, other_currency)


def currency_totals(values, *, allow_partial: bool = False) -> tuple[CurrencyTotal, ...]:
    """Summe je Währung; unbekannte Werte sperren die Summe, außer `allow_partial` zeigt ausdrücklich eine Zwischensumme.
    Werte ohne Währung bleiben eine eigene, unbekannte Gruppe (nie in eine Währung gemischt)."""
    groups: dict[str | None, list[AccountValue]] = {}
    for value in values:
        groups.setdefault(value.currency or None, []).append(value)
    totals = []
    for currency in sorted(groups, key=lambda item: (item is None, item or "")):
        members = groups[currency]
        missing = sum(1 for value in members if value.amount is None or currency is None)
        known = [value for value in members if value.amount is not None]
        amount = (ExactValue(sum_decimal_text([value.amount.text for value in known]))
                  if currency is not None and known and (allow_partial or not missing) else None)
        totals.append(CurrencyTotal(currency, amount, len(members), missing,
                                    sum(value.calculated_count for value in members) if amount is not None else 0,
                                    currency is None and not any(value.reported for value in members)))
    return tuple(totals)


def wealth_by_institution(accounts: tuple[Account, ...], overview: Overview,
                          depot_totals: dict[str, tuple[DepotMetricTotal, ...]],
                          calculated: dict[str, dict[str, int]] | None = None) -> WealthByInstitution:
    """Aktive Konten nach Bankinstitut; Geldkonten aus ``overview`` (je Währungszeile), Depots aus ``depot_totals``
    (Kurswert je Währung, Schlüssel = Depot-ID). Ein Depot ohne Bestand trägt nichts bei; ein Depot mit Bestand, aber
    ohne Kurswert, ist unbekannt. ``calculated`` (Depot-ID → Währung → Anzahl) nennt berechnete Kurswerte in
    ``depot_totals``. Ein Geldkonto ohne Stand im Index ist unbekannt in seiner Kontowährung."""
    cash_lines: dict[str, list] = {}
    for line in overview.lines:
        if line.instrument_id is None:
            cash_lines.setdefault(line.account_id, []).append(line)
    by_institution: dict[str, list[InstitutionAccount]] = {}
    for account in accounts:
        if not account.active:
            continue
        if account.kind == "cash":
            lines = cash_lines.get(account.account_id, ())
            values = (tuple(AccountValue(account.account_id, "cash", line.currency, line.value) for line in lines)
                      or (AccountValue(account.account_id, "cash", account.currency, None),))
        else:
            counts = (calculated or {}).get(account.account_id, {})
            values = tuple(AccountValue(account.account_id, "position", total.currency,
                                        total.amount if total.completeness == "complete" else None,
                                        counts.get(total.currency, 0) if total.currency else 0,
                                        total.completeness != "not_reported")
                           for total in depot_totals.get(account.account_id, ()) if total.metric == "market_value")
        institution = (account.institution or "").strip() or NO_INSTITUTION
        by_institution.setdefault(institution, []).append(InstitutionAccount(account, values))
    institutions = tuple(
        InstitutionTotal(name, tuple(sorted(members, key=lambda item: (item.account.kind != "cash",
                                                                         item.account.name.casefold()))),
                         currency_totals(value for member in members if member.account.include_in_total
                                         for value in member.values))
        for name, members in sorted(by_institution.items(), key=lambda item: (item[0] == NO_INSTITUTION, item[0].casefold())))
    every_value = tuple(value for institution in institutions for member in institution.accounts
                        if member.account.include_in_total for value in member.values)
    return WealthByInstitution(institutions, currency_totals(every_value, allow_partial=True),
                               currency_totals((value for value in every_value if value.kind == "cash"),
                                               allow_partial=True))


@dataclass(frozen=True, slots=True)
class ProfileValuePoint:
    day: date
    amount: RationalAmount | None
    unavailable_count: int
    other_currency: bool


def profile_history_dates(first: date | None, as_of: date, date_from: date | None = None) -> tuple[date, ...]:
    """Tageswerte bis 31 Tage, sonst Monatsenden und der gewählte Stichtag."""
    if date_from is not None:
        opening = date_from - timedelta(days=1)
        if (as_of - date_from).days < 31:
            return tuple(opening + timedelta(days=index) for index in range((as_of - opening).days + 1))
        first = date_from
        days = [opening]
    else:
        days = []
    if first is None or first > as_of:
        return ()
    cursor = first.replace(day=1)
    while cursor <= as_of:
        end = cursor.replace(day=monthrange(cursor.year, cursor.month)[1])
        days.append(min(end, as_of))
        if end >= as_of:
            break
        cursor = end + timedelta(days=1)
    return tuple(days)


@dataclass(frozen=True, slots=True)
class ProfileChange:
    """Veränderung der EUR-Summe gegenüber dem Ende des Vormonats (V10-503)."""
    since: date
    amount: RationalAmount
    ratio: RationalAmount | None    # ohne positiven Ausgangswert kein Prozentwert
    complete: bool


def previous_month_end(as_of: date) -> date | None:
    first = as_of.replace(day=1)
    return first - timedelta(days=1) if first > date.min else None


def profile_change(since: date, before: tuple[CurrencyTotal, ...], after: tuple[CurrencyTotal, ...]) -> ProfileChange | None:
    """None, wenn an einem der Tage keine EUR-Summe bekannt ist."""
    first, last = (next((total for total in totals if total.currency == "EUR" and total.amount is not None), None) for totals in (before, after))
    if first is None or last is None:
        return None
    start, end = RationalAmount.from_decimal(first.amount.text), RationalAmount.from_decimal(last.amount.text)
    return ProfileChange(since, end - start, (end - start) / start if RationalAmount(0) < start else None,
                         not first.unavailable_count and not last.unavailable_count)


def profile_value_point(day: date, totals: tuple[CurrencyTotal, ...]) -> ProfileValuePoint:
    """Dieselbe EUR-Teilsumme wie die Kennzahl im Dashboard; andere Währungen nicht addieren."""
    eur = next((total for total in totals if total.currency == "EUR"), None)
    amount = RationalAmount.from_decimal(eur.amount.text) if eur and eur.amount is not None else None
    return ProfileValuePoint(day, amount, eur.unavailable_count if eur else 0,
                             any(total.currency not in (None, "EUR") for total in totals))
