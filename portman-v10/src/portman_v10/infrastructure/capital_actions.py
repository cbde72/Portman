"""Kapitalmaßnahmen eines Depots anzeigen und manuell erfasste zurücknehmen (Prüfbefund 22. November 2026).

Buchung: ``SQLiteStore.apply_corporate_action`` (Quellstücke ab, Zielstücke zu, Tranchen mit Kosten übertragen).
Rücknahme: entfernt den Vorgang, seine Tranchen und Lotzuordnungen, stellt bei Spin-offs die Quellkosten wieder her
und baut den Bestandsindex der beiden Reihen neu auf. Gesperrt, solange neue Tranchen weiterverwendet werden, eine
spätere Kapitalmaßnahme auf einem der beiden Wertpapiere folgt oder der Zielbestand ohne die Maßnahme negativ würde.
Importierte Kapitalmaßnahmen werden nur über die Importrücknahme entfernt."""
from datetime import date

from portman_v10.application.contracts import (ApplicationError, CapitalAction, CapitalActionSuggestion, ErrorCode,
                                               ExactValue)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import canonical_decimal, sum_decimal_text
from portman_v10.infrastructure.sqlite_store import _EXPORT_REPORT_SQL

_KINDS = ("split", "reverse_split", "exchange", "merger", "spin_off")


def _positions(connection, event_id: str):
    source = connection.execute("SELECT * FROM positions WHERE position_id=?", (f"{event_id}:source",)).fetchone()
    destination = connection.execute("SELECT * FROM positions WHERE position_id=?", (f"{event_id}:destination",)).fetchone()
    return source, destination


def _is_manual(connection, event_id: str) -> bool:
    # 4.54: aus einem übernommenen Beleg gebuchte Maßnahmen sind nicht manuell (Rücknahme über den Import).
    return connection.execute(
        "SELECT 1 FROM import_contributions WHERE event_id=? AND source_kind='manual' AND field_name='capital_action' "
        "AND NOT EXISTS (SELECT 1 FROM document_corporate_actions d WHERE d.event_id=import_contributions.event_id) LIMIT 1",
        (event_id,)).fetchone() is not None


def revert_blockers(connection, event_id: str) -> list[str]:
    """Sperrgründe der Rücknahme; dieselbe Prüfung für Anzeige und Ausführung."""
    if not _is_manual(connection, event_id):
        return ["Importierte Kapitalmaßnahme: Rücknahme über den Import"]
    return dependency_blockers(connection, event_id)


def dependency_blockers(connection, event_id: str) -> list[str]:
    """Fachliche Sperrgründe (ohne Herkunftsprüfung); auch für die Importrücknahme belegter Maßnahmen (4.54)."""
    from portman_v10.infrastructure.security_deliveries import _later_points, _report_on_day

    source, destination = _positions(connection, event_id)
    if source is None or destination is None:
        return ["Kapitalmaßnahme unvollständig gespeichert"]
    blockers = []
    tables = ("sale_lot_allocations", "lot_quantity_consumptions", "lot_allocations", "corporate_action_lot_sources")
    used = " OR ".join(f"EXISTS (SELECT 1 FROM {table} WHERE lot_id=l.lot_id AND event_id<>?)" for table in tables)
    if connection.execute(f"SELECT 1 FROM acquisition_lots l WHERE l.origin_position_id=? AND ({used}) LIMIT 1",
                          (destination["position_id"], *((event_id,) * len(tables)))).fetchone():
        blockers.append("Die neuen Tranchen werden bereits von einem späteren Vorgang verwendet")
    if connection.execute(
            "SELECT 1 FROM corporate_action_resets WHERE event_id<>? AND effective_date>? AND "
            "((account_id=? AND instrument_id=?) OR (account_id=? AND instrument_id=?)) LIMIT 1",
            (event_id, source["effective_date"], source["account_id"], source["instrument_id"],
             destination["account_id"], destination["instrument_id"])).fetchone():
        blockers.append("Eine spätere Kapitalmaßnahme betrifft dasselbe Wertpapier; zuerst diese zurücknehmen")
    quantity = RationalAmount.from_decimal(destination["quantity_decimal"])
    # Bei Split/Reverse-Split liegen Quell- und Zielposition in derselben Bestandsreihe. Beim Entfernen
    # werden beide entfernt; entscheidend ist daher die Nettomenge (Zielzugang + negative Quellposition).
    minimum_after_revert = quantity
    if (source["account_id"], source["instrument_id"]) == (destination["account_id"], destination["instrument_id"]):
        minimum_after_revert += RationalAmount.from_decimal(source["quantity_decimal"])
    if not _report_on_day(connection, destination["account_id"], destination["effective_date"]):
        points = _later_points(connection, destination["account_id"], destination["instrument_id"],
                               destination["effective_date"])
        if minimum_after_revert.numerator > 0 and any(point is not None and point < minimum_after_revert for point in points):
            blockers.append("Ohne diese Kapitalmaßnahme würde der Bestand des neuen Wertpapiers später negativ")
    return blockers


def _action(connection, event, manual_check=True) -> CapitalAction:
    event_id = event["event_id"]
    source, destination = _positions(connection, event_id)
    source_quantity = source["quantity_decimal"].lstrip("-")
    covered = connection.execute(
        "SELECT COALESCE(portman_sum_decimal(quantity_decimal),'0') FROM lot_allocations WHERE event_id=?",
        (event_id,)).fetchone()[0]
    uncovered = sum_decimal_text((source_quantity, "-" + covered))
    return CapitalAction(
        event_id, event["kind"].removeprefix("capital_"), date.fromisoformat(event["booking_date"]), source["account_id"],
        source["instrument_id"], destination["instrument_id"], ExactValue(source_quantity),
        ExactValue(destination["quantity_decimal"]), ExactValue(covered), ExactValue(uncovered),
        event["original_text"] or "", _is_manual(connection, event_id),
        tuple(revert_blockers(connection, event_id)) if manual_check else ())


def list_capital_actions(store, account_id: str | None = None) -> tuple[CapitalAction, ...]:
    kinds = tuple(f"capital_{kind}" for kind in _KINDS)
    marks = ",".join("?" for _ in kinds)
    connection = store.connect()
    try:
        rows = connection.execute(
            f"SELECT e.* FROM events e WHERE e.kind IN ({marks}) AND EXISTS (SELECT 1 FROM positions p WHERE "
            "p.position_id=e.event_id||':source' AND (? IS NULL OR p.account_id=?)) ORDER BY e.booking_date DESC,e.event_id",
            (*kinds, account_id, account_id)).fetchall()
        return tuple(_action(connection, row) for row in rows)
    finally:
        connection.close()


def revert_capital_action(store, event_id: str, expected_data_revision: int) -> int:
    with store.transaction() as connection:
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        if revision != expected_data_revision:
            raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Rücknahme neu prüfen")
        event = connection.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        if event is None or not event["kind"].startswith("capital_"):
            raise ApplicationError(ErrorCode.NOT_FOUND, "Kapitalmaßnahme nicht gefunden")
        blockers = revert_blockers(connection, event_id)
        if blockers:
            raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT, blockers[0])
        action = _action(connection, event, manual_check=False)
        source, destination = _positions(connection, event_id)
        remove_action_rows(connection, event)
        new_revision = store._bump_metadata_revision(connection, refresh_index_revision=False)
        store._refresh_balance_index_assets(connection, touched_series(source, destination), new_revision)
        store._record_manual_change(connection, new_revision, "capital_action", event_id, "delete", {
            "kind": action.kind, "effective_date": action.effective_date.isoformat(),
            "source_account_id": source["account_id"], "source_instrument_id": source["instrument_id"],
            "destination_account_id": destination["account_id"], "destination_instrument_id": destination["instrument_id"],
            "source_quantity": action.source_quantity.text, "destination_quantity": action.destination_quantity.text,
            "uncovered_quantity": action.uncovered_quantity.text, "description": action.description,
        }, None)
        return new_revision


def touched_series(source, destination) -> set:
    return {(source["account_id"], f"INSTRUMENT:{source['instrument_id']}", None, source["instrument_id"]),
            (destination["account_id"], f"INSTRUMENT:{destination['instrument_id']}", None, destination["instrument_id"])}


def remove_action_rows(connection, event) -> None:
    """Entfernt Vorgang, Tranchen, Lotzuordnungen und Rücksetzungen einer Kapitalmaßnahme (ohne Index/Revision)."""
    event_id = event["event_id"]
    _source, destination = _positions(connection, event_id)
    # Spin-off: Quelltranchen wurden auf ihren Restkostenanteil gesetzt – Ursprungswerte wiederherstellen.
    for row in connection.execute(
            "SELECT lot_id,original_cost_decimal,cost_currency,original_fee_decimal,original_fee_currency "
            "FROM corporate_action_lot_sources WHERE event_id=?", (event_id,)).fetchall():
        if event["kind"] == "capital_spin_off":
            connection.execute(
                "UPDATE acquisition_lots SET original_cost_decimal=?,cost_currency=?,fee_decimal=?,fee_currency=? WHERE lot_id=?",
                (row["original_cost_decimal"], row["cost_currency"], row["original_fee_decimal"],
                 row["original_fee_currency"], row["lot_id"]))
    connection.execute("DELETE FROM lot_allocations WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM corporate_action_lot_sources WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM corporate_action_resets WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM acquisition_lots WHERE origin_position_id=?", (destination["position_id"],))
    connection.execute("DELETE FROM import_contributions WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM event_documents WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM event_components WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM positions WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM events WHERE event_id=?", (event_id,))


def suggest_capital_actions(store, account_id: str) -> tuple[CapitalActionSuggestion, ...]:
    """Erkennt Wechsel zwischen aufeinanderfolgenden vollständigen Reports eines Depots (nur lesend).

    Ein Wertpapier fehlt im neueren Report, ein anderes erscheint dort neu mit exakt derselben Stückzahl. Mehrere
    Reports am selben Stichtag werden je Wertpapier zusammengeführt; widersprüchliche Mengen an einem Tag schließen das
    Wertpapier für diesen Tag aus. Bereits gebuchte Kapitalmaßnahmen (gleiches Paar, Stichtag im Zeitraum) entfallen.
    Nur Verhältnis 1:1 wird erkannt; andere Umtauschverhältnisse bleiben der Maske überlassen."""
    connection = store.connect()
    try:
        if connection.execute("SELECT 1 FROM accounts WHERE account_id=? AND kind='position'", (account_id,)).fetchone() is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Depot nicht gefunden")
        days: dict[str, dict[str, str | None]] = {}
        # Nutzerentscheidung 28. November 2026: Reports vom Tagesende haben am selben Stichtag Vorrang vor CSV-Exporten.
        by_kind: dict[tuple[str, str], dict[bool, set]] = {}
        for row in connection.execute(
                "SELECT s.as_of,s.report_id,p.instrument_id,portman_sum_decimal(p.quantity_decimal) quantity,"
                + _EXPORT_REPORT_SQL.format(alias="s") + " is_export "
                "FROM depot_report_snapshots s JOIN depot_report_positions p ON p.report_id=s.report_id "
                "WHERE s.depot_account_id=? AND s.complete=1 GROUP BY s.report_id,p.instrument_id ORDER BY s.as_of",
                (account_id,)):
            quantity = canonical_decimal(row["quantity"]) if row["quantity"] is not None else None
            by_kind.setdefault((row["as_of"], row["instrument_id"]), {}).setdefault(bool(row["is_export"]), set()).add(quantity)
        for (day, instrument_id), kinds in sorted(by_kind.items()):
            quantities = kinds.get(False) or kinds[True]
            # widersprüchliche Reports derselben Art am selben Tag schließen das Wertpapier für diesen Tag aus
            days.setdefault(day, {})[instrument_id] = next(iter(quantities)) if len(quantities) == 1 else None
        # Vollständige Reports ohne Positionen (leeres Depot) zählen als Stichtag mit leerem Bestand.
        for row in connection.execute("SELECT as_of FROM depot_report_snapshots WHERE depot_account_id=? AND complete=1",
                                      (account_id,)):
            days.setdefault(row["as_of"], {})
        ordered = sorted(days)
        seen_until: dict[str, list[str]] = {}
        for day in ordered:
            for instrument_id in days[day]:
                seen_until.setdefault(instrument_id, []).append(day)
        booked = {(row["source"], row["destination"], row["day"]) for row in connection.execute(
            "SELECT s.instrument_id source,d.instrument_id destination,s.effective_date day FROM events e "
            "JOIN positions s ON s.position_id=e.event_id||':source' JOIN positions d ON d.position_id=e.event_id||':destination' "
            "WHERE e.kind LIKE 'capital_%' AND s.account_id=?", (account_id,))}
        suggestions = []
        for previous, current in zip(ordered, ordered[1:]):
            before, after = days[previous], days[current]
            gone = {i: q for i, q in before.items() if i not in after and q is not None and q != "0"}
            new = {i: q for i, q in after.items() if i not in before and q is not None and q != "0"}
            for source, quantity in sorted(gone.items()):
                matches = [destination for destination, value in sorted(new.items()) if value == quantity]
                for destination in matches:
                    if any(s == source and d == destination and previous < day <= current for s, d, day in booked):
                        continue
                    warnings = []
                    if len(matches) > 1 or sum(1 for value in gone.values() if value == quantity) > 1:
                        warnings.append("Stückzahl passt zu mehreren Wertpapieren; Zuordnung prüfen")
                    if any(day < previous for day in seen_until.get(destination, ())):
                        warnings.append("Das neue Wertpapier war schon früher im Depot; möglicherweise doppelt angelegt")
                    if any(day > current for day in seen_until.get(source, ())):
                        warnings.append("Das alte Wertpapier taucht später wieder auf; möglicherweise doppelt angelegt")
                    suggestions.append(CapitalActionSuggestion(
                        account_id, date.fromisoformat(previous), date.fromisoformat(current), source, destination,
                        ExactValue(quantity), tuple(warnings)))
        return tuple(sorted(suggestions, key=lambda item: (item.report_as_of, item.source_instrument_id)))
    finally:
        connection.close()
