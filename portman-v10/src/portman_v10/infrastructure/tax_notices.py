"""Gemeinsame Regeln für das Lesen steuerlicher Vorgänge (V10-472): Steuertag, Zweitausfertigungen, jüngster Bankstand."""
from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Sequence

from portman_v10.domain.values import canonical_decimal

# Bei Verkäufen zählt der Abschluss des Geschäfts, bei Erträgen der Zufluss (Valuta der Abrechnung).
TAX_DAY_SQL = ("CASE WHEN {event}.kind IN ('SELL','REDEMPTION') THEN COALESCE({event}.trade_date,{event}.booking_date) "
               "ELSE COALESCE({event}.value_date,{event}.booking_date) END")
EVENT_TAX_DAY = TAX_DAY_SQL.format(event="e")
# Ein Storno im selben Steuerjahr hebt die Originalabrechnung auf. Später wirkt es nur für das Jahr des Stornos.
REVERSED_IN_SAME_YEAR = ("EXISTS (SELECT 1 FROM dividend_reversal_links r JOIN events rc ON rc.event_id=r.cash_event_id "
                         "WHERE r.original_event_id=e.event_id AND substr(" + TAX_DAY_SQL.format(event="rc") + ",1,4)=substr(" + EVENT_TAX_DAY + ",1,4))")


def later_reversals(connection, year: int):
    """In diesem Jahr stornierte Abrechnungen eines früheren Jahres: Buchung, Art, Stornotag, Beleg.

    Jede Abrechnung zählt einmal am Tag ihres ersten Stornos, auch wenn mehrere Buchungen mit ihr verknüpft sind."""
    return connection.execute(
        "SELECT * FROM (SELECT e.event_id AS event_id,e.kind AS kind,MIN(" + TAX_DAY_SQL.format(event="rc") + ") AS reversal_day,"
        "r.document_id AS document_id," + EVENT_TAX_DAY + " AS original_day FROM dividend_reversal_links r "
        "JOIN events rc ON rc.event_id=r.cash_event_id JOIN events e ON e.event_id=r.original_event_id GROUP BY e.event_id) "
        "WHERE substr(reversal_day,1,4)=? AND substr(original_day,1,4)<>? ORDER BY reversal_day,event_id",
        (f"{year:04d}", f"{year:04d}")).fetchall()


def distinct_notices(rows: Iterable) -> list:
    """Jede Steuermitteilung einmal, auch wenn sie in mehreren Belegen (z. B. als Zweitausfertigung) vorliegt.

    Gleich heißt: Art, Wertpapier, Depot, Steuertag und alle Beträge stimmen überein. Andere Beträge sind eine Korrektur,
    mehrere Mitteilungen desselben Belegs eigene Vorgänge, und ohne Depot bleibt offen, ob beide dasselbe Depot meinen."""
    first, result = {}, []
    for row in rows:
        if row["depot_account_id"] is not None:
            content = tuple(sorted(
                (str(item.get("category")), str(item.get("kind")), str(item.get("currency")),
                 canonical_decimal(item["amount"]) if item.get("amount") is not None else "")
                for item in json.loads(row["components_json"])))
            key = row["notice_kind"], row["instrument_id"], row["depot_account_id"], row["accrual_date"], content
            if first.setdefault(key, row["document_id"]) != row["document_id"]:
                continue
        result.append(row)
    return result


def last_state(entries: Sequence, before: Callable, after: Callable):
    """Letzter Stand einer nach Einlesezeit geordneten Folge desselben Tages: das eindeutige Ende der Kette „vorher“ → „nachher“.

    Die Einlesereihenfolge sagt nichts über die Reihenfolge bei der Bank. Nur ohne eindeutiges Ende gilt der zuletzt eingelesene."""
    open_ends = Counter(map(after, entries)) - Counter(map(before, entries))
    ends = [entry for entry in entries if open_ends[after(entry)]]
    return ends[-1] if len({after(entry) for entry in ends}) == 1 else entries[-1]
