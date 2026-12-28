"""Seite Dividenden (21.12.2026): Daten für ``application.dividends`` – Zahlungen aus der Zahlungsauswertung
(dieselben Beträge und Einordnung wie Brücke und Reiter „Zahlungen“) und Stückzahlen aus dem Depotbestand."""
from __future__ import annotations

from datetime import date, timedelta

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.application.dividends import (DividendCalendar, announced_scales, basis_period, depot_summary,
                                               dividend_years, forecast)
from portman_v10.domain.rational import RationalAmount


def _quantities(items) -> tuple[dict, dict]:
    """Stückzahl je Wertpapier über die gewählten Depots und je (Depot, Wertpapier) am Tag (None = unbekannt)."""
    result: dict[str, RationalAmount | None] = {}
    by_depot: dict[tuple[str, str], RationalAmount | None] = {}
    for item in items:
        before = result.get(item.instrument_id, RationalAmount(0))
        quantity = item.current_quantity
        result[item.instrument_id] = None if before is None or quantity is None else before + quantity
        by_depot[(item.account_id, item.instrument_id)] = quantity
    return result, by_depot


def build_dividend_calendar(store, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR",
                            net: bool = True, outlook: dict | None = None) -> DividendCalendar:
    """Dividenden je Jahr und Monat bis ``as_of`` und Schätzung für das Folgejahr (netto = Gutschrift, sonst brutto).

    ``outlook``: angekündigte Dividenden je ISIN (``infrastructure.dividend_outlook``); leer = reine Hochrechnung."""
    from portman_v10.infrastructure.performance_bridge import _cache_stamp, _month_end_holdings, build_payments

    if not isinstance(as_of, date):
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Stichtag fehlt")
    account_ids = tuple(dict.fromkeys(account_ids))
    connection = store.connect()
    try:
        stamp = _cache_stamp(connection)
        accounts = {row[0]: row[1] for row in connection.execute("SELECT account_id,kind FROM accounts")}
        first = connection.execute("SELECT min(booking_date) FROM events").fetchone()[0]
    finally:
        connection.close()
    for account_id in account_ids:
        if account_id not in accounts:
            raise ApplicationError(ErrorCode.NOT_FOUND, f"Konto nicht gefunden: {account_id}")
        if accounts[account_id] != "position":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Dividenden nur für Depots")
    depot_ids = tuple(sorted(account_ids or (key for key, kind in accounts.items() if kind == "position")))
    basis_from, basis_to = basis_period(as_of)
    start = date.fromisoformat(first[:10]) - timedelta(days=1) if first else None
    if start is None or not start < as_of:
        empty, _ = forecast((), {}, {}, as_of.year + 1)
        return DividendCalendar(as_of, currency, tuple(sorted(account_ids)), None, net, (), empty, basis_from, basis_to, ())
    report = build_payments(store, start, as_of, "dividends", "month", account_ids, currency, net)
    basis = [entry for entry in report.entries if basis_from <= entry.date <= basis_to]
    connection = store.connect()
    try:
        event_depots: dict[str, set] = {}
        event_ids = sorted({entry.event_id for entry in report.entries})
        for index in range(0, len(event_ids), 500):
            chunk = event_ids[index:index + 500]
            for event_id, depot_id in connection.execute(
                    "SELECT event_id,depot_account_id FROM event_instrument_attributions WHERE depot_account_id IS NOT NULL "
                    f"AND event_id IN ({','.join('?' for _ in chunk)})", chunk):
                event_depots.setdefault(event_id, set()).add(depot_id)
    finally:
        connection.close()
    quantities_at, depot_quantities_at = {}, {}
    days = sorted({entry.date for entry in basis if entry.instrument_id is not None})
    # V10-436: Bestände aller Depots je Tag einmal je Datenstand lesen; brutto, netto und jede Depotauswahl teilen sie sich.
    all_depots = tuple(sorted(key for key, kind in accounts.items() if kind == "position"))
    items_at = (_month_end_holdings(store, depot_ids, [*(day - timedelta(days=1) for day in days), as_of], stamp, all_depots)
                if depot_ids else {})
    for day in days:
        holdings, by_depot = _quantities(items_at.get(day - timedelta(days=1), ()))
        for entry in basis:
            if entry.date == day and entry.instrument_id is not None:
                quantities_at[(entry.instrument_id, day)] = holdings.get(entry.instrument_id, RationalAmount(0))
                for depot in event_depots.get(entry.event_id, ()):
                    depot_quantities_at[((depot, entry.instrument_id), day)] = by_depot.get((depot, entry.instrument_id),
                                                                                         RationalAmount(0))
    now, depot_now = _quantities(items_at.get(as_of, ()))
    scales = {}
    if outlook:
        instruments = tuple(sorted({entry.instrument_id for entry in basis if entry.instrument_id is not None}))
        isin_of = {item.instrument_id: item.isin.upper() for item in store.get_instruments(instruments) if item.isin}
        scales = announced_scales(basis, isin_of, outlook, as_of.year + 1)
    estimate, lines = forecast(basis, quantities_at, now, as_of.year + 1, scales)
    depots = depot_summary(report.entries, basis, event_depots, depot_quantities_at, depot_now, as_of, scales)
    return DividendCalendar(as_of, currency, tuple(sorted(account_ids)), report.data_revision, net,
                            dividend_years(report.entries), estimate, basis_from, basis_to, lines, depots)
