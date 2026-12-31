"""V10-493: Depot einer Steuermitteilung, die nur die Kundennummer nennt (comdirect).

Die Kundennummer gilt für alle Depots des Kunden. Gehören sie zu verschiedenen Steuerbezügen, ist das Depot erst belegt,
wenn die Mitteilung an einer Ertragsbuchung mit bekanntem Depot hängt (Depots ohne Steuerbezug zählen nicht mit); bis dahin bleiben Jahresstand, Verlusttopf und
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


def _subjects(connection, depots) -> dict[str, frozenset[str]]:
    marks = ",".join("?" for _ in depots)
    subjects = {depot: set() for depot in depots}
    for row in connection.execute(f"SELECT account_id,tax_subject_id FROM tax_subject_accounts WHERE account_id IN ({marks})", tuple(depots)):
        subjects[row[0]].add(row[1])
    return {depot: frozenset(value) for depot, value in subjects.items()}


def _different_subjects(connection, depots) -> bool:
    return len(set(_subjects(connection, depots).values())) > 1


def _proven_depot(connection, item, depots) -> str | None:
    """Depot der verknüpften Ertragsbuchung. V10-496: Ohne Verknüpfung gilt der einzige Steuerbezug des Kunden; ein weiteres
    Depot ohne Steuerbezug (z. B. stillgelegt) macht ihn nicht mehrdeutig."""
    linked = _linked_depot(connection, item.document_id, depots)
    if linked is not None:
        return linked
    subjects = _subjects(connection, depots)
    known = sorted(depot for depot, value in subjects.items() if value)
    if len({subjects[depot] for depot in known}) != 1:
        return None
    named = {component.tax_account_id for component in item.components if component.category in {"tax_detail", "tax_state"}}
    return next((depot for depot in known if depot in named), known[0])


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
            unclear[item.document_id] = (depots, _proven_depot(connection, item, depots))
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


def _unclear_depots(connection, item) -> frozenset[str]:
    depots = customer_depots(connection, dict(item.references))
    return depots if len(depots) > 1 and item.document_id and _different_subjects(connection, depots) else frozenset()


def withdraw_other_accounts(connection, item, import_id) -> int:
    """V10-496: Nimmt Stände und Freistellungsverbrauch der Mitteilung von Depots desselben Kunden, für die sie nicht (mehr) belegt sind."""
    depots = _unclear_depots(connection, item)
    if not depots:
        return 0
    depot = _proven_depot(connection, item, depots)
    subjects = _subjects(connection, depots)
    wrong = sorted(depots - {depot})
    marks = ",".join("?" for _ in wrong)
    changed = connection.execute(f"UPDATE tax_year_states SET tax_account_id=NULL WHERE import_id=? AND document_id=? AND tax_account_id IN ({marks})",
                                 (import_id, item.document_id, *wrong)).rowcount
    changed += connection.execute(f"UPDATE loss_offset_statements SET depot_account_id=NULL WHERE import_id=? AND document_id=? "
                                  f"AND depot_account_id IN ({marks})", (import_id, item.document_id, *wrong)).rowcount
    foreign = sorted(frozenset().union(*subjects.values()) - subjects.get(depot, frozenset()))
    for key in {component.source_event_key for component in item.components if component.kind == "exemption_order_used" and component.source_event_key}:
        for row in connection.execute(
                "SELECT DISTINCT s.statement_id FROM tax_consumption_statements s JOIN tax_consumption_sources o ON o.statement_id=s.statement_id "
                f"WHERE s.source_event_key=? AND o.import_id=? AND s.tax_subject_id IN ({','.join('?' for _ in foreign) or 'NULL'})",
                (key, import_id, *foreign)).fetchall():
            connection.execute("DELETE FROM tax_consumption_sources WHERE statement_id=? AND import_id=?", (row[0], import_id))
            connection.execute("DELETE FROM tax_consumption_statements WHERE statement_id=? AND NOT EXISTS "
                               "(SELECT 1 FROM tax_consumption_sources x WHERE x.statement_id=?)", (row[0], row[0]))
            changed += 1
    return changed


def assign_linked_tax_account(store, connection, item, import_id, now) -> None:
    """Die Verknüpfung einer Mitteilung hat sich geändert (zugeordnet, gelöst, Depot bekannt): Stände und Verbrauch folgen ihr."""
    depots = _unclear_depots(connection, item)
    if not depots:
        return
    withdraw_other_accounts(connection, item, import_id)
    depot = _proven_depot(connection, item, depots)
    if depot is None:
        return
    settled = (_settled(item, depots, depot),)
    store._persist_tax_consumption(connection, settled, import_id)
    store._persist_tax_year_states(connection, settled, import_id, now)
    connection.execute("UPDATE loss_offset_statements SET depot_account_id=? WHERE import_id=? AND document_id=? "
                       "AND depot_account_id IS NULL AND account_id IS NULL", (depot, import_id, item.document_id))


def refresh_linked_tax_accounts(store, connection, event_ids, now) -> None:
    """V10-496: Das Depot dieser Buchungen wurde erst jetzt bekannt; Mitteilungen daran nachziehen."""
    for event_id in dict.fromkeys(event_ids):
        for row in connection.execute("SELECT import_id,candidate_json FROM document_assignments WHERE status='assigned' "
                                      "AND kind='information' AND assigned_event_id=?", (event_id,)).fetchall():
            assign_linked_tax_account(store, connection, store._decode_assignment_item(row["candidate_json"]), row["import_id"], now)
