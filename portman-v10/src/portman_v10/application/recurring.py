"""Erkennt vorsichtige, belegte Muster aus wiederkehrenden Geldbuchungen."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from portman_v10.application.contracts import ApplicationError, ErrorCode, RecurringSuggestion
from portman_v10.domain.values import ExactValue


@dataclass(frozen=True, slots=True)
class CashOccurrence:
    account_id: str
    account_name: str
    currency: str
    amount: str
    description: str
    event_id: str
    booking_date: date


def _add_months(day: date, months: int) -> date:
    month_index = day.year * 12 + day.month - 1 + months
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    from calendar import monthrange
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def _cadence(dates: list[date]) -> tuple[str, int, int] | None:
    intervals = [(right - left).days for left, right in zip(dates, dates[1:])]
    candidates = (("weekly", 7, 2), ("monthly", 30, 5), ("quarterly", 91, 7), ("yearly", 365, 10))
    for name, nominal, tolerance in candidates:
        matches = [days for days in intervals if abs(days - nominal) <= tolerance]
        if len(matches) >= max(2, (len(intervals) * 3 + 3) // 4):
            return name, nominal, tolerance
    return None


def detect_recurring(occurrences: list[CashOccurrence], as_of: date, minimum_occurrences: int, revision: int) -> tuple[RecurringSuggestion, ...]:
    if minimum_occurrences < 3:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mindestens drei Vorkommen sind erforderlich")
    groups = defaultdict(list)
    for item in occurrences:
        if item.booking_date <= as_of:
            key = (item.account_id, item.currency, item.amount, " ".join(item.description.casefold().split()))
            groups[key].append(item)
    suggestions = []
    for (account_id, currency, amount, _normalized_description), items in groups.items():
        ordered = sorted(items, key=lambda item: (item.booking_date, item.event_id))
        dates = [item.booking_date for item in ordered]
        cadence = _cadence(dates)
        if len(ordered) < minimum_occurrences or cadence is None:
            continue
        frequency, months_or_days, tolerance = cadence
        last = dates[-1]
        expected = last + timedelta(days=months_or_days) if frequency == "weekly" else _add_months(last, {"monthly": 1, "quarterly": 3, "yearly": 12}[frequency])
        suggestions.append(RecurringSuggestion(
            account_id, ordered[-1].account_name, currency, ExactValue(amount), ordered[-1].description,
            frequency, tuple(item.event_id for item in ordered), last, expected,
            as_of > expected + timedelta(days=tolerance), revision,
        ))
    return tuple(sorted(suggestions, key=lambda item: (item.account_id, item.currency, item.description.casefold(), item.amount.text)))
