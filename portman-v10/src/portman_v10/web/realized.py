"""Übersicht realisierte Gewinne: Anzeige von get_realized_gains (keine eigene Rechnung in der GUI)."""
from __future__ import annotations

from portman_v10.web.performance import money, quantity

STATUS_LABELS = {"known": "", "uncertain": "unsicher", "unknown": "unbekannt"}


def realized_view(report, accounts: dict, instruments: dict, account_url, instrument_url, transaction_url,
                  delivery_url) -> dict:
    rows = []
    for item in report.items:
        rows.append({
            "date": item.sale_date.isoformat(), "event_url": transaction_url(item.event_id),
            "account": accounts.get(item.account_id, "Konto nicht verfügbar"), "account_url": account_url(item.account_id),
            "instrument": instruments.get(item.instrument_id, item.instrument_id),
            "instrument_url": instrument_url(item.instrument_id),
            "quantity": quantity(item.quantity), "currency": item.currency or "",
            "credited": money(item.credited), "taxes": money(item.taxes), "sale_fees": money(item.sale_fees),
            "proceeds": money(item.proceeds), "cost": money(item.cost), "purchase_fees": money(item.purchase_fees),
            "result": money(item.result), "status": STATUS_LABELS[item.status], "reason": item.reason,
            "uncertain": item.status == "uncertain" and item.result is not None,
            "lots": [{"acquired_on": lot.acquired_on.isoformat() if lot.acquired_on else "unbekannt",
                      "quantity": quantity(lot.quantity), "cost": money(lot.cost), "currency": lot.currency or ""}
                     for lot in item.lots],
            "uncovered": quantity(item.uncovered_quantity) if item.uncovered_quantity.numerator else None,
            "delivery_url": delivery_url(item) if item.uncovered_quantity.numerator else None,
        })
    totals = [{"currency": total.currency, "proceeds": money(total.proceeds), "cost": money(total.cost),
               "result": money(total.result), "gains": money(total.gains), "losses": money(total.losses),
               "count": total.count, "excluded": total.excluded_count} for total in report.totals]
    return {"rows": rows, "totals": totals, "data_revision": report.data_revision}
