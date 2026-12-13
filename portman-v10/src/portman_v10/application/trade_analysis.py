"""Reiter Trades der Portfolioanalyse (10. Dezember 2026): Käufe und Verkäufe eines Kalenderjahrs.

Alle Summen, Status und Reihenfolgen entstehen hier; die Weboberfläche beschriftet und formatiert nur. Beträge kommen
aus den Geldpositionen der Vorgänge (search_transactions); ohne Geldbuchung gilt der nachgetragene, sonst der gedruckte
Abrechnungsbetrag (12. Dezember 2026, wie Kapital/Rendite). Ergebnisse aus der FIFO-Auswertung (get_realized_gains).
Summen nur in EUR; unbekannte Beträge machen eine Summe unvollständig, nie 0.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date

from portman_v10.application.contracts import (Search, TradeAmount, TradeAnalysis, TradeInstrumentRow, TradeMonth,
                                               TradeRow)
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
BUY_KINDS = ("BUY",)
SELL_KINDS = ("SELL", "REDEMPTION")
TRADE_KINDS = BUY_KINDS + SELL_KINDS
CURRENCY = "EUR"


def total(values) -> TradeAmount:
    """Summe bekannter EUR-Beträge; None-Einträge sind unbekannt und machen die Summe unvollständig."""
    values = list(values)
    if not values:
        return TradeAmount(None, None, 0)
    known = [value for value in values if value is not None]
    amount = sum(known, ZERO) if known else None
    status = "complete" if len(known) == len(values) else ("incomplete" if known else "unknown")
    return TradeAmount(amount, status, len(values))


def _volume(item) -> RationalAmount | None:
    if item.amount is None:
        return None
    value = RationalAmount.from_decimal(item.amount.text)
    return ZERO - value if value < ZERO else value


def _eur(row: TradeRow, value):
    """Betrag für EUR-Summen: bekannt nur in EUR; ohne Währung unbekannt; Fremdwährung gehört nicht in die Summe."""
    return value if row.currency == CURRENCY else None


def trade_analysis(year: int, account_ids: tuple[str, ...], data_revision: int, transactions, realized,
                   depot_ids: set[str], manual_amounts=(), printed_amounts=()) -> TradeAnalysis:
    """manual_amounts: manuell nachgetragene Beträge (ManualTradeAmount); gelten nur für Trades ohne Geldbuchung und
    zählen als bekannt, gekennzeichnet über TradeRow.manual und TradeAmount.manual_count. printed_amounts: gedruckte
    Abrechnungsbeträge (PrintedTradeAmount) ohne Geldbuchung; gelten, wenn nichts nachgetragen ist (TradeRow.printed)."""
    results = {item.event_id: item for item in realized.items}
    manual = {item.event_id: item for item in manual_amounts}
    printed = {item.event_id: item for item in printed_amounts}
    rows: list[TradeRow] = []
    foreign: set[str] = set()
    for item in transactions:
        if item.kind not in TRADE_KINDS or item.booking_date.year != year:
            continue
        depot = next((account for account in item.account_ids if account in depot_ids),
                     item.account_ids[0] if item.account_ids else None)
        instrument = item.quantity_instrument_id or (item.instrument_ids[0] if item.instrument_ids else None)
        quantity = RationalAmount.from_decimal(item.quantity.text) if item.quantity is not None else None
        gain = results.get(item.event_id) if item.kind in SELL_KINDS else None
        entry = manual.get(item.event_id) if item.amount is None else None
        document = printed.get(item.event_id) if item.amount is None else None
        stated = document if entry is None else None
        source = entry or stated
        volume = RationalAmount.from_decimal(source.amount.text) if source is not None else _volume(item)
        row = TradeRow(item.event_id, item.booking_date, item.kind, depot, instrument, quantity, volume,
                       source.currency if source is not None else item.currency,
                       gain.result if gain is not None and gain.status == "known" else None,
                       gain.status if gain is not None else ("unknown" if item.kind in SELL_KINDS else None),
                       gain.reason if gain is not None else None,
                       entry is not None, entry.note if entry is not None else None, stated is not None,
                       entry.purpose if entry is not None else None,
                       document is not None and RationalAmount.from_decimal(document.amount.text) == ZERO)
        if row.currency not in (None, CURRENCY) and row.volume is not None:
            foreign.add(row.currency)
        rows.append(row)
    rows.sort(key=lambda row: (row.booking_date, row.event_id), reverse=True)

    def eur_rows(selection):
        return [row for row in selection if row.currency in (None, CURRENCY)]

    def volume_sum(selection):
        selected = eur_rows(selection)
        return replace(total(_eur(row, row.volume) for row in selected),
                       manual_count=sum(row.manual and row.currency == CURRENCY for row in selected))

    def result_sum(selection):
        sells = [row for row in eur_rows(selection) if row.kind in SELL_KINDS]
        return total(row.result if row.result_status == "known" and row.currency == CURRENCY else None for row in sells)

    buys = [row for row in rows if row.kind in BUY_KINDS]
    sells = [row for row in rows if row.kind in SELL_KINDS]
    known_results = [row.result for row in eur_rows(sells) if row.result_status == "known" and row.currency == CURRENCY]
    months = tuple(TradeMonth(month, volume_sum(row for row in buys if row.booking_date.month == month),
                              volume_sum(row for row in sells if row.booking_date.month == month))
                   for month in range(1, 13))
    by_instrument: dict = {}
    for row in rows:
        by_instrument.setdefault(row.instrument_id, []).append(row)
    instruments = [TradeInstrumentRow(instrument_id,
                                      volume_sum(row for row in items if row.kind in BUY_KINDS),
                                      volume_sum(row for row in items if row.kind in SELL_KINDS),
                                      result_sum(items))
                   for instrument_id, items in by_instrument.items()]
    instruments.sort(key=lambda item: (ZERO - (item.buys.amount or ZERO) - (item.sells.amount or ZERO),
                                       item.instrument_id or ""))
    return TradeAnalysis(
        year, account_ids, data_revision, volume_sum(buys), volume_sum(sells), result_sum(sells),
        sum((value for value in known_results if ZERO < value), ZERO) if known_results else None,
        sum((value for value in known_results if value < ZERO), ZERO) if known_results else None,
        months, tuple(instruments), tuple(rows), tuple(sorted(foreign)), tuple(realized.years))


def build_trade_analysis(service, year: int, account_ids: tuple[str, ...] = ()) -> TradeAnalysis:
    """Liest über die Anwendungsschnittstelle (ImportWorkflow oder FakeService) und rechnet mit trade_analysis."""
    depot_ids, cursor = set(), None
    while True:
        page = service.list_accounts(cursor, 500)
        depot_ids.update(item.account_id for item in page.items if item.kind == "position")
        cursor = page.next_cursor
        if cursor is None:
            break
    transactions, cursor, revision = [], None, None
    while True:
        page = service.search_transactions(Search(account_ids=tuple(account_ids), kinds=TRADE_KINDS,
                                                  date_from=date(year, 1, 1), date_to=date(year, 12, 31),
                                                  cursor=cursor, limit=500))
        transactions.extend(page.items)
        revision = page.data_revision if revision is None else revision
        cursor = page.next_cursor
        if cursor is None:
            break
    realized = service.get_realized_gains(year, tuple(account_ids))
    printed = service.list_printed_trade_amounts() if hasattr(service, "list_printed_trade_amounts") else ()
    return trade_analysis(year, tuple(account_ids), realized.data_revision, transactions, realized, depot_ids,
                          service.list_manual_trade_amounts(), printed)
