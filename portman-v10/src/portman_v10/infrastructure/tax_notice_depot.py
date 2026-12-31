"""V10-493: Depot einer Steuermitteilung, die nur die Kundennummer nennt (comdirect).

Die Kundennummer gilt für alle Depots des Kunden. Gehören sie zu verschiedenen Steuerbezügen, ist das Depot erst belegt,
wenn die Mitteilung an einer Ertragsbuchung mit bekanntem Depot hängt; bis dahin bleiben Jahresstand, Verlusttopf und
Freistellungsverbrauch ohne Konto.
"""
from dataclasses import replace
import json

from portman_v10.infrastructure.loss_offsets import LOSS_OFFSET_REFERENCE


def customer_depots(connection, references) -> frozenset[str]:
    """Depots, deren Nummer mit der belegten Kundennummer beginnt; leer, wenn der Beleg eine echte Depotnummer nennt."""
    number = "".join((references.get("depot_number") or "").split())
    if references.get("depot_number_source") != "customer_number" or not number:
        return frozenset()
    bank = references.get("depot_bank")
    return frozenset(row[0] for row in connection.execute(
        "SELECT i.account_id FROM account_identifiers i JOIN accounts a ON a.account_id=i.account_id "
        "WHERE a.kind='position' AND lower(i.identifier_type)='depot_number' AND substr(replace(i.value,' ',''),1,?)=? "
        "AND (? IS NULL OR i.context IS NULL OR lower(i.context)=lower(?))", (len(number), number, bank, bank)))


def _different_subjects(connection, depots) -> bool:
    marks = ",".join("?" for _ in depots)
    subjects = {depot: set() for depot in depots}
    for row in connection.execute(f"SELECT account_id,tax_subject_id FROM tax_subject_accounts WHERE account_id IN ({marks})", tuple(depots)):
        subjects[row[0]].add(row[1])
    return len({frozenset(value) for value in subjects.values()}) > 1 or not all(subjects.values())


def _linked_depot(connection, document_id, depots) -> str | None:
    marks = ",".join("?" for _ in depots)
    found = connection.execute(
        "SELECT DISTINCT a.depot_account_id FROM event_documents d JOIN event_instrument_attributions a ON a.event_id=d.event_id "
        f"WHERE d.document_id=? AND a.depot_account_id IN ({marks})", (document_id, *sorted(depots))).fetchall()
    return found[0][0] if len(found) == 1 else None


def settle_customer_items(connection, items) -> tuple:
    """Ersetzt das nur über die Kundennummer gefundene Depot durch das belegte oder durch „unbekannt“."""
    items = tuple(items)
    unclear = {}
    for item in items:
        depots = customer_depots(connection, dict(item.references))
        if len(depots) > 1 and item.document_id and _different_subjects(connection, depots):
            unclear[item.document_id] = (depots, _linked_depot(connection, item.document_id, depots))
    return tuple(_settled(item, *unclear[item.document_id]) if item.document_id in unclear else item for item in items)


def _settled(item, depots, depot):
    def owner(account_id):
        return depot if account_id is None or account_id in depots else account_id

    references = []
    for key, value in item.references:
        if key == LOSS_OFFSET_REFERENCE:
            payload = json.loads(value)
            payload["depot_account_id"] = owner(payload.get("depot_account_id"))
            value = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        references.append((key, value))
    return replace(item, references=tuple(references), components=tuple(
        replace(component, tax_account_id=owner(component.tax_account_id)) if component.category in {"tax_detail", "tax_state"} else component
        for component in item.components))


def assign_linked_tax_account(store, connection, item, import_id, now) -> None:
    """Eine offene Mitteilung hängt jetzt an einer Buchung: Stände ohne Konto dem nun belegten Depot zuordnen."""
    depots = customer_depots(connection, dict(item.references))
    if len(depots) < 2 or not item.document_id or not _different_subjects(connection, depots):
        return
    depot = _linked_depot(connection, item.document_id, depots)
    if depot is None:
        return
    settled = (_settled(item, depots, depot),)
    store._persist_tax_consumption(connection, settled, import_id)
    store._persist_tax_year_states(connection, settled, import_id, now)
    connection.execute("UPDATE loss_offset_statements SET depot_account_id=? WHERE import_id=? AND document_id=? "
                       "AND depot_account_id IS NULL AND account_id IS NULL", (depot, import_id, item.document_id))
