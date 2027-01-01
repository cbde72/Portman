"""V10-501: gespeicherte Kurse eines Wertpapiers anzeigen, falsche löschen und wiederherstellen.

Der gelöschte Kurs bleibt im Änderungsprotokoll. Daran erkennt der Kursabruf ihn und speichert denselben Wert für denselben
Tag und dieselbe Quelle nicht erneut; ein anderer Wert der Quelle wird übernommen. Von Hand erfasste Kurse sind frei.
"""
from __future__ import annotations

import json
from datetime import date

from portman_v10.application.contracts import ApplicationError, ErrorCode, StoredPrice, StoredPrices

_COLUMNS = ("price_id", "instrument_id", "as_of", "price_decimal", "currency", "source", "fetched_at", "completeness", "revision")
# Gelöscht ist ein protokollierter Kurs, den es nicht mehr gibt und dessen jüngster Eintrag die Löschung ist. Die Suche nach
# fehlenden Kursen kommt mit dem Index aus; sie läuft beim Kursabruf je Wertpapier.
_DELETED = ("SELECT l.entity_id,l.before_json FROM (SELECT entity_id,max(audit_id) last FROM manual_change_log WHERE entity_type='market_price' "
            "AND NOT EXISTS (SELECT 1 FROM market_prices p WHERE p.price_id=entity_id) GROUP BY entity_id) gone "
            "JOIN manual_change_log l ON l.audit_id=gone.last WHERE l.operation='delete'")


def deleted_price_keys(connection) -> frozenset[tuple]:
    """(Wertpapier, Tag, Quelle, Kurs, Währung) der gelöschten Kurse, die ein Abruf nicht wieder anlegen darf."""
    rows = (json.loads(row["before_json"]) for row in connection.execute(_DELETED))
    return frozenset((row["instrument_id"], row["as_of"], row["source"], row["price_decimal"], row["currency"])
                     for row in rows if not row["source"].startswith("manuell"))


def _price(row) -> StoredPrice:
    return StoredPrice(row["price_id"], date.fromisoformat(row["as_of"]), row["price_decimal"], row["currency"], row["source"], row["revision"])


def _known(connection, instrument_id: str) -> None:
    if connection.execute("SELECT 1 FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone() is None:
        raise ApplicationError(ErrorCode.NOT_FOUND, "Wertpapier nicht gefunden")


def list_stored_prices(store, instrument_id: str, year: int | None = None) -> StoredPrices:
    """Kurse eines Jahres, neueste zuerst; ohne Angabe das jüngste Jahr mit Kursen."""
    connection = store.connect()
    try:
        connection.execute("BEGIN")
        _known(connection, instrument_id)
        years = tuple(int(row[0]) for row in connection.execute(
            "SELECT DISTINCT substr(as_of,1,4) y FROM market_prices WHERE instrument_id=? ORDER BY y DESC", (instrument_id,)))
        chosen = year if year in years else years[0] if years else None
        rows = connection.execute("SELECT * FROM market_prices WHERE instrument_id=? AND as_of BETWEEN ? AND ? ORDER BY as_of DESC,source",
                                  (instrument_id, f"{chosen:04d}-01-01", f"{chosen:04d}-12-31")).fetchall() if chosen else ()
        deleted = [item for item in (json.loads(row["before_json"]) for row in connection.execute(_DELETED)) if item["instrument_id"] == instrument_id]
        deleted.sort(key=lambda item: (item["as_of"], item["source"]), reverse=True)
        return StoredPrices(years, chosen, tuple(map(_price, rows)), tuple(map(_price, deleted)))
    finally:
        connection.close()


def delete_stored_prices(store, instrument_id: str, prices: tuple[tuple[str, int], ...]) -> int:
    """Löscht die genannten Kurse (Kennung, erwartete Revision) in einer Transaktion: alle oder keinen."""
    chosen = dict(prices)
    if not chosen:
        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kein Kurs ausgewählt")
    with store.transaction() as connection:
        _known(connection, instrument_id)
        rows = []
        for price_id, revision in chosen.items():
            row = connection.execute("SELECT * FROM market_prices WHERE price_id=? AND instrument_id=?", (price_id, instrument_id)).fetchone()
            if row is None or row["revision"] != revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Ein ausgewählter Kurs hat sich geändert; bitte neu auswählen")
            rows.append(dict(row))
        data_revision = store._bump_metadata_revision(connection)
        for row in rows:
            connection.execute("DELETE FROM market_prices WHERE price_id=?", (row["price_id"],))
            store._record_manual_change(connection, data_revision, "market_price", row["price_id"], "delete", row, None)
    return len(rows)


def restore_stored_price(store, instrument_id: str, price_id: str) -> None:
    with store.transaction() as connection:
        found = connection.execute(_DELETED + " AND l.entity_id=?", (price_id,)).fetchone()
        row = json.loads(found["before_json"]) if found else None
        if row is None or row["instrument_id"] != instrument_id:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Gelöschter Kurs nicht gefunden")
        if connection.execute("SELECT 1 FROM market_prices WHERE instrument_id=? AND as_of=? AND source=?",
                              (instrument_id, row["as_of"], row["source"])).fetchone():
            raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Für diesen Tag liegt inzwischen ein anderer Kurs derselben Quelle vor")
        row["revision"] += 1
        connection.execute(f"INSERT INTO market_prices({','.join(_COLUMNS)}) VALUES({','.join('?' * len(_COLUMNS))})", [row[name] for name in _COLUMNS])
        store._record_manual_change(connection, store._bump_metadata_revision(connection), "market_price", price_id, "create", None, row)
