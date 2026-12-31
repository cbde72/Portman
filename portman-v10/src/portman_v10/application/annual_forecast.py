"""Folgejahresvorschau aus belegten Erträgen, aktuellen Beständen und der Vorabpauschalenprognose."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from portman_v10.application.advance_tax import expected_tax_without_church_tax, taxable_after_partial_exemption
from portman_v10.application.dividends import basis_period
from portman_v10.application.portfolio_check import KNOWN_CLASSES
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)


@dataclass(frozen=True, slots=True)
class ForecastAmount:
    amount: RationalAmount | None
    incomplete: bool = False


def forecast_sum(values) -> ForecastAmount:
    values = tuple(values)
    known = [value.amount for value in values if value.amount is not None]
    amount = sum(known, ZERO) if known or not values else None
    return ForecastAmount(amount, any(value.incomplete or value.amount is None for value in values))


@dataclass(frozen=True, slots=True)
class ForecastMonth:
    month: int
    dividends: ForecastAmount
    interest: ForecastAmount
    income: ForecastAmount
    advance: ForecastAmount
    announced: bool


@dataclass(frozen=True, slots=True)
class ForecastTaxSubject:
    label: str
    taxable_income: ForecastAmount
    taxable_advance: ForecastAmount
    exemption: RationalAmount | None
    advance_tax: RationalAmount | None
    income_tax: RationalAmount | None
    total_tax: RationalAmount | None
    reasons: tuple[str, ...]
    tax_subject_id: str | None = None


@dataclass(frozen=True, slots=True)
class AnnualForecast:
    year: int
    basis_from: date
    basis_to: date
    dividends: ForecastAmount
    interest: ForecastAmount
    income: ForecastAmount
    advance: ForecastAmount
    taxable_advance: ForecastAmount
    taxes: ForecastAmount
    advance_tax: ForecastAmount
    income_tax: ForecastAmount
    net_income: ForecastAmount
    months: tuple[ForecastMonth, ...]
    tax_subjects: tuple[ForecastTaxSubject, ...]
    dividend_lines: tuple
    advance_lines: tuple
    data_revision: int | None


def _all_pages(method):
    items, cursor = [], None
    while True:
        page = method(cursor, 100)
        items.extend(page.items)
        cursor = page.next_cursor
        if not cursor:
            return tuple(items)


def _amount(value, completeness="complete"):
    return ForecastAmount(value, completeness != "complete" or value is None)


def build_annual_forecast(service, as_of: date, requested_depot: str = "") -> AnnualForecast:
    year = as_of.year + 1
    basis_from, basis_to = basis_period(as_of)
    accounts = {item.account_id: item for item in _all_pages(service.list_accounts)}
    depots = tuple(account.account_id for account in accounts.values()
                   if account.kind == "position" and (account.account_id == requested_depot if requested_depot else account.active))
    cash_ids = {account.account_id for account in accounts.values() if account.kind == "cash" and account.active}
    if requested_depot:
        account = accounts[requested_depot]
        linked = {account.reference_account_id} if account.reference_account_id else set()
        for link in service.list_depot_cash_account_links(requested_depot):
            if (link.valid_from is None or link.valid_from <= as_of.isoformat()) and (link.valid_to is None or link.valid_to >= as_of.isoformat()):
                linked.add(link.cash_account_id)
        cash_ids &= linked

    calendar = service.get_dividend_calendar(as_of, depots, "EUR", False) if depots else None
    payments = service.get_payments(basis_from - timedelta(days=1), basis_to, "interest", "month",
                                    tuple(sorted(cash_ids)), "EUR") if cash_ids else None
    advance = service.forecast_advance_tax(as_of)
    advance_lines = tuple(line for line in advance.lines if line.depot_account_id in depots)
    advance_total = forecast_sum(_amount(line.estimated_advance) for line in advance_lines)
    taxable_advance = forecast_sum(_amount(line.estimated_taxable) for line in advance_lines)
    dividend_lines = tuple(calendar.forecast_lines) if calendar else ()
    dividend = (_amount(calendar.forecast.total, calendar.forecast.completeness) if calendar else ForecastAmount(ZERO))
    interest = _amount(payments.total, payments.total_completeness) if payments else ForecastAmount(ZERO)
    income = forecast_sum((dividend, interest))

    subjects = {subject.tax_subject_id: subject for subject in _all_pages(service.list_tax_subjects)}
    owners = defaultdict(list)
    for subject in subjects.values():
        for account_id in subject.account_ids:
            owners[account_id].append(subject.tax_subject_id)

    def owner(account_id):
        matches = owners.get(account_id, ())
        return matches[0] if len(matches) == 1 else None

    # Prognose je Bank/Inhaber: Ausschüttungen über heutige Depotstücke zuordnen, Zinsen über Geldkonten.
    taxes = defaultdict(lambda: {"income": [], "advance": [], "reasons": set()})
    holdings = service.get_depot_holdings(as_of, depots, include_history=False, include_closed=False,
                                         include_costs=False, include_evidence=False) if depots else None
    by_instrument = defaultdict(list)
    for item in holdings.items if holdings else ():
        by_instrument[item.instrument_id].append(item)
    master_ids = tuple({line.instrument_id for line in dividend_lines if line.instrument_id})
    masters = {item.instrument_id: item for item in (service.get_instruments(master_ids) if master_ids else ())}
    for line in dividend_lines:
        if line.estimate == ZERO and (line.completeness == "complete" or line.quantity_now == ZERO):
            continue
        members = by_instrument.get(line.instrument_id, ())
        if not members or any(item.current_quantity is None for item in members):
            taxes[None]["income"].append(ForecastAmount(None, True))
            taxes[None]["reasons"].add("Ausschüttung ohne eindeutig zuordenbaren Bestand")
            continue
        quantity = sum((item.current_quantity for item in members), ZERO)
        if quantity.numerator <= 0:
            taxes[None]["income"].append(ForecastAmount(None, True))
            taxes[None]["reasons"].add("Ausschüttung ohne positiven Bestand")
            continue
        instrument = masters.get(line.instrument_id)
        quota = ZERO
        if instrument is None or (instrument.asset_type not in KNOWN_CLASSES and instrument.asset_type not in {"fonds", "etf"}):
            quota = None  # auch „security“ aus Depotberichten: Es kann ein Fonds sein.
        elif instrument.asset_type in {"ETF", "fund", "fonds", "etf"}:
            characteristic = service.get_fund_characteristic(line.instrument_id, as_of)
            quota = RationalAmount.from_decimal(characteristic.partial_exemption_rate.text) if characteristic else None
        for item in members:
            group = taxes[owner(item.account_id)]
            value = (taxable_after_partial_exemption(line.estimate * item.current_quantity / quantity, quota)
                     if quota is not None and line.estimate is not None else None)
            group["income"].append(_amount(value, line.completeness))
            if quota is None:
                group["reasons"].add("Teilfreistellung oder Anlageklasse unbekannt")
            if line.completeness != "complete":
                group["reasons"].add("Ausschüttungsdaten unvollständig")
    for entry in payments.entries if payments else ():
        group = taxes[owner(entry.account_id)]
        group["income"].append(_amount(entry.amount, entry.completeness))
        if entry.completeness != "complete":
            group["reasons"].add("Zinsbeträge unvollständig")
    for line in advance_lines:
        group = taxes[owner(line.depot_account_id)]
        group["advance"].append(_amount(line.estimated_taxable))
        if line.estimated_taxable is None:
            group["reasons"].add("Vorabpauschale teilweise unbekannt")
    prior = {subject.tax_subject_id: subject for subject in advance.subjects if subject.tax_subject_id is not None}
    tax_rows = []
    for subject_id, group in taxes.items():
        subject = subjects.get(subject_id)
        income_taxable = forecast_sum(group["income"])
        advance_taxable = forecast_sum(group["advance"])
        reasons = group["reasons"]
        exemption = total_tax = january_tax = current_tax = None
        if subject is None:
            reasons.add("Kein eindeutiger Steuerbezug")
        else:
            known = prior.get(subject_id)
            if known and known.exemption_available is not None:
                exemption = RationalAmount.from_decimal(known.exemption_available.text)
            else:
                # V10-492: Der Kern kennt die Übernahme aus Vorjahren; ein nur zeitweise gültiger Auftrag zählt ab Jahresbeginn.
                order = (service.get_tax_summary(subject_id, year).order
                         or service.get_tax_summary(subject_id, year, date(year, 1, 1)).order)
                if order is not None and order.carried_from is not None:
                    reasons.add("Freistellungsauftrag aus Vorjahr fortgeschrieben")
                if order is None:
                    previous = service.get_latest_exemption_order(subject_id, as_of.year)
                    if previous and (previous.valid_to is None or previous.valid_to >= date(year, 1, 1)):
                        order = previous
                        reasons.add("Freistellungsauftrag aus Vorjahr fortgeschrieben")
                if order is not None:
                    exemption = RationalAmount.from_decimal(order.amount.text)
            if exemption is None:
                reasons.add("Freistellungsauftrag unbekannt")
            if not subject.no_church_tax:
                reasons.add("Kirchensteuerpflicht nicht geklärt")
            if requested_depot and any(account_id in accounts and accounts[account_id].active
                                       and account_id not in set(depots) | cash_ids for account_id in subject.account_ids):
                reasons.add("Steuerbezug umfasst weitere Konten oder Depots")
                exemption = None
            if subject.no_church_tax and exemption is not None:
                if advance_taxable.amount is not None and not advance_taxable.incomplete:
                    january_tax = expected_tax_without_church_tax(advance_taxable.amount, exemption)
                if not income_taxable.incomplete and not advance_taxable.incomplete:
                    both = forecast_sum((income_taxable, advance_taxable))
                    if both.amount is not None:
                        total_tax = expected_tax_without_church_tax(both.amount, exemption)
                        current_tax = total_tax - (january_tax or ZERO)
        tax_rows.append(ForecastTaxSubject(subject.bank_owner_context if subject else "Ohne eindeutigen Steuerbezug",
                                           income_taxable, advance_taxable, exemption, january_tax, current_tax,
                                           total_tax, tuple(sorted(reasons)), subject_id if subject else None))
    tax_rows.sort(key=lambda row: row.label)
    total_tax = forecast_sum(ForecastAmount(row.total_tax, row.total_tax is None) for row in tax_rows)
    january_tax = forecast_sum(ForecastAmount(row.advance_tax, row.advance_tax is None) for row in tax_rows)
    income_tax = forecast_sum(ForecastAmount(row.income_tax, row.income_tax is None) for row in tax_rows)
    net = ForecastAmount(income.amount - total_tax.amount if income.amount is not None and total_tax.amount is not None
                         and not income.incomplete and not total_tax.incomplete else None,
                         income.incomplete or total_tax.incomplete)

    interest_months = defaultdict(list)
    for entry in payments.entries if payments else ():
        interest_months[entry.date.month].append(_amount(entry.amount, entry.completeness))
    months = []
    for index in range(12):
        div = (_amount(calendar.forecast.months[index], calendar.forecast.month_completeness[index])
               if calendar else ForecastAmount(ZERO))
        intr = forecast_sum(interest_months[index + 1])
        announced = bool(calendar and calendar.forecast.month_announced and calendar.forecast.month_announced[index])
        months.append(ForecastMonth(index + 1, div, intr, forecast_sum((div, intr)),
                                   advance_total if index == 0 else ForecastAmount(ZERO), announced))
    return AnnualForecast(year, basis_from, basis_to, dividend, interest, income, advance_total, taxable_advance,
                          total_tax, january_tax, income_tax, net, tuple(months), tuple(tax_rows), dividend_lines,
                          advance_lines, advance.data_revision)
