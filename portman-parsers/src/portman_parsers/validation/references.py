import unicodedata

from portman_parsers.api import FinancialEvent, MissingValue


def _normalized_text(value: object) -> str | None:
    if isinstance(value, MissingValue) or not isinstance(value, str) or not value.strip():
        return None
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def _metadata_difference(first: FinancialEvent, second: FinancialEvent) -> bool:
    if (first.bank_reference_status == "RECOGNIZED" and second.bank_reference_status == "RECOGNIZED"
            and isinstance(first.bank_reference, str) and isinstance(second.bank_reference, str)
            and first.bank_reference != second.bank_reference):
        return True
    for field in ("purpose", "counterparty"):
        left = _normalized_text(getattr(first, field))
        right = _normalized_text(getattr(second, field))
        if left is not None and right is not None and left != right:
            return True
    return False


def possible_duplicate_events(events: tuple[FinancialEvent, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((first, second) for first, second, _ in possible_duplicate_event_details(events))


def possible_duplicate_event_details(events: tuple[FinancialEvent, ...]) -> tuple[tuple[str, str, str], ...]:
    seen: dict[tuple[object, ...], list[FinancialEvent]] = {}
    duplicates: list[tuple[str, str, str]] = []
    for event in events:
        security_identity = tuple((item.security_id, item.quantity) for item in event.security_movements)
        if not security_identity and not isinstance(event.security_isin, MissingValue):
            security_identity = ((event.security_isin, None),)
        signature = (
            event.kind, event.event_date,
            event.event_date_type,
            tuple((item.amount, item.currency, item.account_id or item.account_ref, item.movement_type)
                  for item in event.cash_movements),
            security_identity,
        )
        previous_events = seen.setdefault(signature, [])
        for previous in previous_events:
            if _metadata_difference(previous, event):
                continue
            same_reference = (previous.bank_reference_status == event.bank_reference_status == "RECOGNIZED"
                              and isinstance(previous.bank_reference, str)
                              and previous.bank_reference == event.bank_reference)
            same_text = any(
                _normalized_text(getattr(previous, field)) is not None
                and _normalized_text(getattr(previous, field)) == _normalized_text(getattr(event, field))
                for field in ("purpose", "counterparty")
            )
            reason = "gleiche Referenz" if same_reference else "gleicher Buchungstext" if same_text else "Referenz/Text unbekannt oder gleich"
            duplicates.append((previous.event_id, event.event_id, reason))
        previous_events.append(event)
    return tuple(duplicates)

