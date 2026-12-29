"""Gemeinsame Regeln für das Lesen steuerlicher Vorgänge (V10-472): Steuertag, Zweitausfertigungen, jüngster Bankstand."""
from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from decimal import Decimal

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


def _content(row, sign: int = 1) -> tuple:
    """Inhalt einer Mitteilung; mit ``sign`` −1 der ihres Stornos (Sätze behalten ihr Vorzeichen)."""
    return tuple(sorted(
        (str(item.get("category")), str(item.get("kind")), str(item.get("currency")),
         "" if item.get("amount") is None
         else canonical_decimal(format(Decimal(item["amount"]) * (1 if item.get("kind") == "partial_exemption_rate" else sign), "f")))
        for item in json.loads(row["components_json"])))


def _is_reversal(row) -> bool:
    return sum((Decimal(item["amount"]) for item in json.loads(row["components_json"])
                if item.get("amount") is not None and item.get("kind") != "partial_exemption_rate"), Decimal(0)) < 0


def distinct_notices(rows: Iterable) -> list:
    """Jede Steuermitteilung einmal, auch wenn sie in mehreren Belegen (z. B. als Zweitausfertigung) vorliegt.

    Gleich heißt: Art, Wertpapier, Depot, Steuertag und alle Beträge stimmen überein. Andere Beträge sind eine Korrektur,
    mehrere Mitteilungen desselben Belegs eigene Vorgänge, und ohne Depot bleibt offen, ob beide dasselbe Depot meinen.
    Nach einem Storno kann dieselbe Mitteilung neu gebucht sein: Je Storno zählt deshalb ein weiterer gleicher Beleg."""
    rows, documents = list(rows), {}
    for row in rows:
        if row["depot_account_id"] is not None:
            found = documents.setdefault((_group(row), _content(row)), [])
            if row["document_id"] not in found:
                found.append(row["document_id"])
    result = []
    for row in rows:
        if row["depot_account_id"] is not None:
            opposite = len(documents.get((_group(row), _content(row, -1)), ())) if _content(row, -1) != _content(row) else 0
            limit = max(1, opposite) if _is_reversal(row) else opposite + 1
            if row["document_id"] not in documents[_group(row), _content(row)][:limit]:
                continue
        result.append(row)
    return result


def _group(row) -> tuple:
    return row["notice_kind"], row["instrument_id"], row["depot_account_id"], row["accrual_date"]


def last_state(entries: Sequence, *keys: tuple[Callable, Callable]):
    """Letzter Stand einer nach Einlesezeit geordneten Folge desselben Tages: das eindeutige Ende der Kette „vorher“ → „nachher“.

    ``keys`` sind Paare (vorher, nachher) in absteigendem Vorrang. Die Einlesereihenfolge sagt nichts über die Reihenfolge bei
    der Bank; nur ohne eindeutiges Ende gilt der zuletzt eingelesene. Eine Zweitausfertigung ist kein eigener Schritt."""
    for before, after in keys:
        steps = [(before(entry), after(entry)) for entry in entries]
        for chain in (steps, list(dict.fromkeys(steps))):
            ends = Counter(step[1] for step in chain) - Counter(step[0] for step in chain)
            if len(ends) == 1:
                return [entry for entry in entries if after(entry) in ends][-1]
    return entries[-1]


def holders(connection, instrument_id: str) -> tuple[str, ...]:
    """Depots, die das Wertpapier je führten: mögliche Empfänger einer Mitteilung ohne zugeordnetes Depot."""
    return tuple(row[0] for row in connection.execute(
        "SELECT DISTINCT account_id FROM positions WHERE instrument_id=? ORDER BY account_id", (instrument_id,)))
