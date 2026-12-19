"""Parserauftrag 4.42 (Nutzerentscheidung 19. November 2026): belegte Übertragsseiten paaren.

Ein comdirect-Depotausgang und ein ING-„Übertrag Eingang“ (allgemein: eine belegte Ausgangs- und eine belegte
Eingangsseite) mit gleicher ISIN und gleicher Stückzahl und höchstens ``PAIR_WINDOW_DAYS`` Tagen Abstand werden zu
einem Depotübertrag zwischen eigenen V10-Depots (V10-209) verbunden. Tranchen und Anschaffungsdaten wandern mit.
Gebucht wird am Tag des Ausgangs. Ein bereits manuell gebuchter, passender Übertrag wird nur verknüpft, nicht doppelt
gebucht. Ohne eindeutiges Gegenstück, ohne bekanntes V10-Depot oder Wertpapier bleibt die Seite zur Prüfung offen;
nichts wird geraten. Die Seiten entstehen atomar mit der Importübernahme; die Paarung läuft danach in einer eigenen
Transaktion. Bei Rücknahme eines Imports wird ein daraus erzeugter Übertrag mit zurückgenommen.
"""
from __future__ import annotations

from datetime import date, datetime
from hashlib import sha256

from portman_v10.application.contracts import (
    TRANSFER_PAIR_WINDOW_DAYS, ApplicationError, ErrorCode, SecurityDeliveryInput, SecurityTransferLeg,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue

PAIR_WINDOW_DAYS = TRANSFER_PAIR_WINDOW_DAYS
LEG_REFERENCE = "transfer_leg_direction"
AUTO_PREFIX = "transfer-"
MANUALLY_RELEASED = "Übertrag manuell zurückgenommen; Belegseite bleibt offen"
DUPLICATE = "Dublette einer bereits übernommenen Belegseite; zählt nicht"


def leg_references(direction: str, isin: str, quantity: str, transfer_date: str, depot_number: str,
                   counterpart: str | None, reference: str | None, bank: str) -> tuple[tuple[str, str | None], ...]:
    """Kandidatenreferenzen einer Übertragsseite (Adapter → Übernahme)."""
    return ((LEG_REFERENCE, direction), ("transfer_leg_isin", isin), ("transfer_leg_quantity", quantity),
            ("transfer_leg_date", transfer_date), ("transfer_leg_depot", depot_number),
            ("transfer_leg_counterpart", counterpart), ("transfer_leg_reference", reference), ("transfer_leg_bank", bank))


def record_transfer_legs(connection, import_id: str, items) -> int:
    """Speichert die Übertragsseiten übernommener Informationskandidaten (in der Übernahmetransaktion)."""
    now = datetime.now().astimezone().isoformat()
    count = 0
    for item in items:
        refs = dict(item.references)
        if item.review_status != "information" or refs.get(LEG_REFERENCE) not in {"inbound", "outbound"}:
            continue
        leg_id = sha256(f"{import_id}:{item.candidate_id}".encode()).hexdigest()[:32]
        connection.execute(
            "INSERT OR IGNORE INTO security_transfer_legs(leg_id,import_id,document_id,bank,direction,isin,quantity_decimal,"
            "transfer_date,depot_number,counterpart_depot,reference,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (leg_id, import_id, item.document_id or None, refs["transfer_leg_bank"], refs[LEG_REFERENCE],
             refs["transfer_leg_isin"], refs["transfer_leg_quantity"], refs["transfer_leg_date"], refs["transfer_leg_depot"],
             refs.get("transfer_leg_counterpart"), refs.get("transfer_leg_reference"), now))
        count += 1
    return count


def _depot(connection, bank: str, number: str) -> tuple[str | None, str | None]:
    rows = connection.execute(
        "SELECT DISTINCT ai.account_id FROM account_identifiers ai JOIN accounts a ON a.account_id=ai.account_id "
        "WHERE lower(ai.identifier_type)='depot_number' AND lower(ai.context)=lower(?) AND ai.value=? AND a.kind='position'",
        (bank, number)).fetchall()
    if len(rows) == 1:
        return rows[0][0], None
    if not rows:
        return None, f"Depot {number} ({bank}) ist in V10 nicht angelegt"
    return None, f"Depot {number} ({bank}) ist mehreren V10-Depots zugeordnet"


def _instrument(connection, isin: str) -> tuple[str | None, str | None]:
    rows = connection.execute(
        "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE provider='instrument' AND lower(identifier_type)='isin' "
        "AND lower(context)='standard' AND value=?", (isin,)).fetchall()
    if len(rows) == 1:
        return rows[0][0], None
    return None, (f"Wertpapier {isin} ist in V10 nicht angelegt" if not rows else f"ISIN {isin} ist mehrdeutig")


def _quantity(text: str) -> RationalAmount:
    return RationalAmount.from_decimal(text)


def _leg_key(row) -> tuple:
    """Fachliche Identität einer Belegseite: derselbe Beleg erneut übernommen ergibt denselben Schlüssel."""
    return (row["bank"], row["direction"], row["isin"], _quantity(row["quantity_decimal"]), row["transfer_date"],
            row["depot_number"], row["reference"])


def _depot_digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit()).lstrip("0")


def _counterpart_fits(named: str | None, depot_number: str) -> bool:
    """Nennt der Beleg ein Gegendepot, muss es die Depotnummer der Gegenseite sein (Ziffern, ohne führende Nullen).

    Ohne Angabe bleibt der Abgleich offen und entscheidet nicht gegen die Paarung (ING nennt das abgebende Depot nicht)."""
    if not named or not _depot_digits(named):
        return True
    return _depot_digits(named) == _depot_digits(depot_number)


def _canonical_leg_ids(legs) -> set[str]:
    """Je fachlicher Identität zählt eine Seite: die verbundene, sonst die manuell gelöste, sonst die zuerst übernommene.

    Wird deren Import zurückgenommen, rückt beim nächsten Lauf die nächste Seite nach."""
    groups: dict[tuple, list] = {}
    for row in legs:
        groups.setdefault(_leg_key(row), []).append(row)
    return {min(rows, key=lambda row: (row["delivery_id"] is None, row["status_note"] != MANUALLY_RELEASED,
                                      row["created_at"], row["leg_id"]))["leg_id"] for rows in groups.values()}


def _note(connection, leg_ids, message: str | None) -> None:
    for leg_id in leg_ids:
        connection.execute("UPDATE security_transfer_legs SET status_note=? WHERE leg_id=?", (message, leg_id))


def _existing_transfer(connection, source: str, target: str, instrument_id: str, quantity: RationalAmount,
                       first: date, last: date) -> str | None:
    """Bereits manuell gebuchter, noch nicht verknüpfter Übertrag mit gleichen Eckdaten (V10-209)."""
    rows = connection.execute(
        "SELECT e.event_id,o.quantity_decimal,o.effective_date FROM events e "
        "JOIN positions o ON o.event_id=e.event_id AND o.position_id=e.event_id||'-out' "
        "JOIN positions i ON i.event_id=e.event_id AND i.position_id=e.event_id||'-in' "
        "WHERE e.kind='DEPOT_TRANSFER' AND o.account_id=? AND i.account_id=? AND o.instrument_id=?",
        (source, target, instrument_id)).fetchall()
    matches = []
    for row in rows:
        delivery_id = row["event_id"][len("delivery-"):]
        day = date.fromisoformat(row["effective_date"])
        if (_quantity(row["quantity_decimal"].lstrip("-")) == quantity and (first - day).days <= PAIR_WINDOW_DAYS
                and (day - last).days <= PAIR_WINDOW_DAYS
                and not connection.execute("SELECT 1 FROM security_transfer_legs WHERE delivery_id=?", (delivery_id,)).fetchone()):
            matches.append(delivery_id)
    return matches[0] if len(matches) == 1 else None


def pair_transfer_legs(store) -> int:
    """Paart offene Seiten übernommener Importe; liefert die Anzahl neu verbundener Paare."""
    from portman_v10.infrastructure.security_deliveries import write_delivery

    paired = 0
    with store.transaction() as connection:
        # Hinweise offener Seiten werden je Lauf neu bestimmt (z. B. nachdem ein Depot angelegt wurde).
        connection.execute("UPDATE security_transfer_legs SET status_note=NULL WHERE delivery_id IS NULL AND status_note<>?",
                           (MANUALLY_RELEASED,))
        committed = connection.execute(
            "SELECT l.* FROM security_transfer_legs l JOIN imports i ON i.import_id=l.import_id WHERE i.status='committed' "
            "ORDER BY l.transfer_date,l.leg_id").fetchall()
        canonical = _canonical_leg_ids(committed)
        duplicates = [row["leg_id"] for row in committed if row["leg_id"] not in canonical and row["delivery_id"] is None
                      and row["status_note"] != MANUALLY_RELEASED]
        _note(connection, duplicates, DUPLICATE)
        legs = [row for row in committed if row["leg_id"] in canonical and row["delivery_id"] is None
                and row["status_note"] != MANUALLY_RELEASED]
        outbound = [row for row in legs if row["direction"] == "outbound"]
        inbound = [row for row in legs if row["direction"] == "inbound"]

        def fits(out_leg, in_leg):
            gap = abs((date.fromisoformat(in_leg["transfer_date"]) - date.fromisoformat(out_leg["transfer_date"])).days)
            return (out_leg["isin"] == in_leg["isin"] and gap <= PAIR_WINDOW_DAYS
                    and _quantity(out_leg["quantity_decimal"]) == _quantity(in_leg["quantity_decimal"])
                    and (out_leg["bank"], out_leg["depot_number"]) != (in_leg["bank"], in_leg["depot_number"])
                    and _counterpart_fits(out_leg["counterpart_depot"], in_leg["depot_number"])
                    and _counterpart_fits(in_leg["counterpart_depot"], out_leg["depot_number"]))

        for out_leg in outbound:
            partners = [in_leg for in_leg in inbound if fits(out_leg, in_leg)]
            if not partners:
                continue
            if len(partners) > 1 or any(other is not out_leg and fits(other, partners[0]) for other in outbound):
                _note(connection, [out_leg["leg_id"], *(row["leg_id"] for row in partners)],
                      "Mehrere passende Gegenbelege; bitte Übertrag manuell erfassen")
                continue
            in_leg = partners[0]
            leg_ids = (out_leg["leg_id"], in_leg["leg_id"])
            source, source_gap = _depot(connection, out_leg["bank"], out_leg["depot_number"])
            target, target_gap = _depot(connection, in_leg["bank"], in_leg["depot_number"])
            instrument_id, instrument_gap = _instrument(connection, out_leg["isin"])
            gap = source_gap or target_gap or instrument_gap
            if gap:
                _note(connection, leg_ids, gap)
                continue
            quantity = _quantity(out_leg["quantity_decimal"])
            out_day, in_day = date.fromisoformat(out_leg["transfer_date"]), date.fromisoformat(in_leg["transfer_date"])
            delivery_id = _existing_transfer(connection, source, target, instrument_id, quantity, min(out_day, in_day),
                                             max(out_day, in_day))
            if delivery_id is None:
                first, last = min(out_day, in_day), max(out_day, in_day)
                if first != last and connection.execute(
                        "SELECT 1 FROM depot_report_snapshots WHERE depot_account_id=? AND complete=1 AND as_of>=? AND as_of<? "
                        "LIMIT 1", (target, first.isoformat(), last.isoformat())).fetchone():
                    # Prüfbefund B3: gebucht wird am Ausgangstag; ein Zielreport zwischen Aus- und Eingang würde die
                    # Stücke verschlucken bzw. doppelt zählen.
                    _note(connection, leg_ids, "Übertrag nicht gebucht: Im Zieldepot liegt zwischen Ausgangs- und Eingangstag "
                                               "ein Finanzreport; bitte Übertrag manuell erfassen")
                    continue
                delivery_id = AUTO_PREFIX + out_leg["leg_id"][:24]
                revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
                reference = out_leg["reference"] or in_leg["reference"]
                value = SecurityDeliveryInput(
                    delivery_id, "transfer", source, instrument_id, ExactValue(out_leg["quantity_decimal"]), out_day, revision,
                    destination_account_id=target,
                    note="Übertrag aus Belegpaar" + (f" (Referenz {reference})" if reference else ""))
                connection.execute("SAVEPOINT transfer_pair")
                try:
                    write_delivery(connection, store, value)
                except ApplicationError as error:
                    connection.execute("ROLLBACK TO transfer_pair")
                    connection.execute("RELEASE transfer_pair")
                    _note(connection, leg_ids, f"Übertrag nicht gebucht: {error.message}")
                    continue
                connection.execute("RELEASE transfer_pair")
            for leg_id in leg_ids:
                connection.execute("UPDATE security_transfer_legs SET delivery_id=?,status_note=NULL WHERE leg_id=?",
                                   (delivery_id, leg_id))
            # Prüfbefund B6: Belegherkunft am Übertrag (Ausgang primär, Eingang ergänzend).
            for leg, role in ((out_leg, "primary"), (in_leg, "complement")):
                if leg["document_id"]:
                    connection.execute("INSERT OR IGNORE INTO event_documents(event_id,document_id,page_or_entry,source_role) "
                                       "VALUES(?,?,NULL,?)", (f"delivery-{delivery_id}", leg["document_id"], role))
            inbound.remove(in_leg)
            paired += 1
    return paired


def _auto_deliveries(connection, import_ids) -> list[str]:
    marks = ",".join("?" for _ in import_ids)
    return sorted({row[0] for row in connection.execute(
        f"SELECT DISTINCT delivery_id FROM security_transfer_legs WHERE import_id IN ({marks}) AND delivery_id LIKE ?",
        (*import_ids, AUTO_PREFIX + "%"))})


def rollback_transfer_impact(connection, import_ids, removable_events=()) -> tuple[list[str], list[tuple[str, str, str]]]:
    """Rücknahme-Vorschau: aus Belegpaaren dieser Importe erzeugte Überträge werden mit entfernt.

    Liefert (Sperrgründe, Bestandswirkungen als (Konto, Asset, entfernte Menge))."""
    from portman_v10.infrastructure.security_deliveries import (_SQL_EVENT_EXCLUSION_LIMIT,
                                                                _prepare_rollback_exclusions, removal_conflicts)

    dependencies, impacts = [], []
    deliveries = _auto_deliveries(connection, import_ids)
    exclusions_prepared = len(removable_events) > _SQL_EVENT_EXCLUSION_LIMIT
    if exclusions_prepared and deliveries:
        _prepare_rollback_exclusions(connection, removable_events)
    for delivery_id in deliveries:
        event_id = f"delivery-{delivery_id}"
        dependencies.extend(f"Übertrag {event_id} aus Belegpaar: {reason}; Rücknahme nicht möglich"
                            for reason in removal_conflicts(connection, delivery_id, removable_events,
                                                            exclusions_prepared=exclusions_prepared))
        for row in connection.execute("SELECT account_id,instrument_id,quantity_decimal FROM positions WHERE event_id=?",
                                      (event_id,)):
            impacts.append((row["account_id"], f"INSTRUMENT:{row['instrument_id']}", row["quantity_decimal"]))
    return dependencies, impacts


def release_import_legs(connection, store, import_ids) -> set:
    """Rücknahme (in der Rücknahmetransaktion, nach dem Neuaufbau des Bestandsindex): erzeugte Überträge entfernen,
    verknüpfte lösen, Seiten löschen. Liefert die berührten Indexreihen zum Fortschreiben."""
    from portman_v10.infrastructure.security_deliveries import remove_delivery

    marks = ",".join("?" for _ in import_ids)
    revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
    deliveries = {row[0] for row in connection.execute(
        f"SELECT DISTINCT delivery_id FROM security_transfer_legs WHERE import_id IN ({marks}) AND delivery_id IS NOT NULL",
        tuple(import_ids))}
    touched = set()
    for delivery_id in sorted(deliveries):
        documents = tuple(row[0] for row in connection.execute(
            f"SELECT DISTINCT document_id FROM security_transfer_legs WHERE delivery_id=? AND import_id IN ({marks}) "
            "AND document_id IS NOT NULL", (delivery_id, *import_ids)))
        if delivery_id.startswith(AUTO_PREFIX):
            try:
                removed = remove_delivery(connection, store, delivery_id, revision)
                touched |= {(account, f"INSTRUMENT:{removed.instrument_id}", None, removed.instrument_id)
                            for account in (removed.account_id, removed.destination_account_id) if account}
                # Prüfbefund B6: Entfernen durch Importrücknahme im Änderungsprotokoll (wie die Anlage).
                store._record_manual_change(connection, revision, "security_delivery", delivery_id, "delete", {
                    "kind": removed.kind, "account_id": removed.account_id,
                    "destination_account_id": removed.destination_account_id, "instrument_id": removed.instrument_id,
                    "quantity": removed.quantity.text, "effective_date": removed.effective_date.isoformat(),
                    "reason": "import_rollback", "import_ids": sorted(import_ids)}, None)
            except ApplicationError as error:
                if error.code == ErrorCode.NOT_FOUND:
                    pass
                else:
                    raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT,
                                           f"Übertrag aus Belegpaar kann nicht zurückgenommen werden: {error.message}") from error
        elif documents:
            # Verknüpfter manueller Übertrag bleibt; nur die Belegherkunft des zurückgenommenen Imports entfällt.
            connection.execute(
                f"DELETE FROM event_documents WHERE event_id=? AND document_id IN ({','.join('?' for _ in documents)})",
                (f"delivery-{delivery_id}", *documents))
        connection.execute("UPDATE security_transfer_legs SET delivery_id=NULL,status_note=NULL WHERE delivery_id=?",
                           (delivery_id,))
    connection.execute(f"DELETE FROM security_transfer_legs WHERE import_id IN ({marks})", tuple(import_ids))
    return touched


def release_manually_deleted(connection, delivery_id: str) -> None:
    """Manuell gelöster Übertrag: alle Seiten derselben fachlichen Identität (auch Dubletten) bleiben offen und werden
    nicht erneut automatisch gepaart (Prüfbefund B8)."""
    linked = connection.execute("SELECT * FROM security_transfer_legs WHERE delivery_id=?", (delivery_id,)).fetchall()
    keys = {_leg_key(row) for row in linked}
    connection.execute("UPDATE security_transfer_legs SET delivery_id=NULL,status_note=? WHERE delivery_id=?",
                       (MANUALLY_RELEASED, delivery_id))
    if keys:
        for row in connection.execute("SELECT * FROM security_transfer_legs WHERE delivery_id IS NULL").fetchall():
            if _leg_key(row) in keys:
                connection.execute("UPDATE security_transfer_legs SET status_note=? WHERE leg_id=?",
                                   (MANUALLY_RELEASED, row["leg_id"]))


def list_transfer_legs(store, account_id: str | None = None) -> tuple[SecurityTransferLeg, ...]:
    connection = store.connect()
    try:
        rows = connection.execute(
            "SELECT l.* FROM security_transfer_legs l JOIN imports i ON i.import_id=l.import_id WHERE i.status='committed' "
            "ORDER BY l.transfer_date DESC,l.leg_id").fetchall()
        result = []
        for row in rows:
            depot_id, _gap = _depot(connection, row["bank"], row["depot_number"])
            if account_id is not None and depot_id != account_id:
                continue
            result.append(SecurityTransferLeg(
                row["leg_id"], row["import_id"], row["document_id"], row["bank"], row["direction"], row["isin"],
                ExactValue(row["quantity_decimal"]), date.fromisoformat(row["transfer_date"]), row["depot_number"],
                row["counterpart_depot"], row["reference"], depot_id, row["delivery_id"],
                row["status_note"] or (None if row["delivery_id"] else "Kein passender Gegenbeleg übernommen")))
        return tuple(result)
    finally:
        connection.close()
