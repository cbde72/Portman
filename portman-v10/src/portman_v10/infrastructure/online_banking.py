"""Anzeige der normalisierten Online-Bankdaten."""
from datetime import date
import re
from .online_banking_models import ImportBatch
from .online_jobs import OnlineBankingJobs, OnlineBankingError  # noqa: F401


def _display_batches(batches: list[ImportBatch]) -> dict:
    result = {"accounts": [], "transactions": [], "warnings": [], "errors": [], "as_of": date.today().isoformat()}
    for batch in batches:
        result["warnings"].extend(_mask_account(value) for value in (*batch.notices, *batch.warnings))
        result["errors"].extend(_mask_account(value) for value in batch.errors)
        for balance in batch.balances:
            result["accounts"].append({"name": _mask_account(balance.account), "type": "Geldkonto", "date": balance.sheet.rsplit("·", 1)[-1].strip(),
                                       "balance": f"{balance.value} EUR"})
        for snapshot in batch.snapshots:
            positions = snapshot.positions or []
            result["accounts"].append({"name": _mask_account(snapshot.account), "type": "Depot", "date": snapshot.as_of or "unbekannt",
                "position_count": len(positions), "market_value": _with_currency(_decimal_sum([p.value for p in positions]), "EUR"),
                "balance": _with_currency(_decimal_sum([p.value for p in positions]), "EUR")})
            for position in positions:
                result.setdefault("positions", []).append({"account": _mask_account(snapshot.account), "name": position.name,
                    "isin": position.isin, "wkn": position.wkn, "quantity": position.quantity,
                    "market_value": _with_currency(position.value, position.currency), "date": position.quote_date or snapshot.as_of})
        for transaction in batch.transactions:
            result["transactions"].append({"account": _mask_account(transaction.account), "date": transaction.date,
                "value_date": transaction.value_date, "amount": _with_currency(transaction.amount, transaction.currency),
                "counterparty": _mask_account(transaction.counterparty),
                "purpose": _mask_account(transaction.purpose or transaction.booking_text or transaction.operation)})
    result["transactions"].sort(key=lambda row: (row["date"], row["account"]), reverse=True)
    result["accounts"].sort(key=lambda row: row["name"].casefold())
    return result


def _mask_account(value: str) -> str:
    return re.sub(r"(?<!\d)\d{5,}(?!\d)", lambda match: "••" + match.group()[-4:], value or "")


def _with_currency(value, currency):
    return f"{value} {currency}" if value is not None else "unbekannt"


def _decimal_sum(values):
    from decimal import Decimal, InvalidOperation
    if not values or any(value is None for value in values):
        return None
    try:
        return format(sum((Decimal(value) for value in values if value is not None), Decimal(0)), "f")
    except (InvalidOperation, TypeError, ValueError):
        return None
