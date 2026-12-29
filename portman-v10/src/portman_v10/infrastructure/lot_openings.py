"""V10-437: Ein Anfangsbestand in Stück ersetzt alle früheren Kaufposten desselben Depots und Wertpapiers.

Der Bestandsindex beginnt am Tag eines Anfangsbestands neu bei null; nur Vorgänge dieses und späterer Tage zählen dazu.
Für Kaufposten gilt dieselbe Regel, sonst zählen nachträglich eingelesene frühere Käufe ein zweites Mal."""
from __future__ import annotations

# Für Abfragen mit ``acquisition_lots l``; der Platzhalter ist der Stichtag. Bis zum Tag vor dem Anfangsbestand gelten
# die früheren Posten unverändert.
SUPERSEDED_LOT_SQL = (
    "EXISTS (SELECT 1 FROM opening_entries reset JOIN positions reset_position ON reset_position.position_id=reset.position_id "
    "WHERE reset_position.account_id=l.account_id AND reset_position.instrument_id=l.instrument_id AND reset.effective_date<=? "
    "AND reset.effective_date>COALESCE((SELECT bought.effective_date FROM positions bought WHERE bought.position_id=l.origin_position_id),"
    "(SELECT own.effective_date FROM opening_entries own WHERE own.lot_id=l.lot_id),l.acquired_on))")

# Verkaufsreihenfolge (FIFO). Ein Anfangsbestand ohne Kaufdatum wurde spätestens an seinem Tag erworben und liegt daher vor
# allen späteren Käufen; andere Posten ohne Kaufdatum stehen am Ende.
LOT_ORDER_DAY_SQL = "COALESCE(l.acquired_on,(SELECT own.effective_date FROM opening_entries own WHERE own.lot_id=l.lot_id),'9999-12-31')"


def opening_days(connection, account_id: str, instrument_id: str) -> tuple[str, ...]:
    """Tage der Anfangsbestände eines Wertpapiers im Depot, aufsteigend."""
    return tuple(row[0] for row in connection.execute(
        "SELECT DISTINCT o.effective_date FROM opening_entries o JOIN positions p ON p.position_id=o.position_id "
        "WHERE p.account_id=? AND p.instrument_id=? ORDER BY o.effective_date", (account_id, instrument_id)))
