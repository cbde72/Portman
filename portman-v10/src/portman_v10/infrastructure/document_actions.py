"""Parserauftrag 4.54 (Nutzerentscheidung 23. November 2026): belegte Kapitalmaßnahmen automatisch buchen.

Ein ING-Beleg „Wertpapier Eingang“ zu einem Aktiensplit nennt die eingebuchten Stücke, das Verhältnis
„Bestand : Einbuchung“ und den Bestandsstichtag. Die Übernahme speichert diese Angaben atomar mit dem Import; danach
bucht ein eigener Schritt eine Kapitalmaßnahme (Split) über den bekannten Bestand – nur wenn Depot und Wertpapier
eindeutig in V10 bekannt sind, der Bestand am Stichtag bekannt ist, bis zum Schlusstag unverändert bleibt und
Bestand × Einbuchung ÷ Bestandsanteil exakt die eingebuchte Stückzahl ergibt. Sonst bleibt der Eintrag mit Grund
offen; nichts wird geraten. Spin-offs (Nutzerentscheidung 24. November 2026) bucht derselbe Schritt über den bekannten
Bestand des Quellwertpapiers; die eingebuchten Stücke bleiben ohne Einstand, solange das Quellwertpapier keine Tranchen
mit Einstand hat (die Kostenaufteilung nennt der Beleg nicht). Ein Umtausch (4.59, Nutzerentscheidung 24. November 2026)
wird aus Ausgangs- und Eingangsbeleg gepaart und als Kapitalmaßnahme „Umtausch“ gebucht; Tranchen gehen mit Einstand
über. Die Rücknahme des Imports entfernt eine daraus gebuchte Maßnahme mit; der Gegenbeleg wird wieder offen.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from hashlib import sha256

from portman_v10.application.contracts import ApplicationError, ErrorCode, OpenDocumentCapitalAction
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue, canonical_decimal

ACTION_REFERENCE = "corporate_action_type"
EVENT_PREFIX = "corporate-"
DUPLICATE = "Dublette eines bereits gebuchten Kapitalmaßnahmen-Belegs; zählt nicht"
# 4.59 (Nutzerentscheidung 24. November 2026): Umtausch aus Ausgangs- und Eingangsbeleg.
EXCHANGE_TYPES = ("EXCHANGE_IN", "EXCHANGE_OUT")
EXCHANGE_WAITING = "Umtausch: Gegenbeleg (Ein-/Ausgang) fehlt noch"


def list_open_document_capital_actions(store, account_id: str) -> tuple[OpenDocumentCapitalAction, ...]:
    """Noch nicht gebuchte Belegmaßnahmen für ein eindeutig hinterlegtes Depot auflisten."""
    connection = store.connect()
    try:
        rows = connection.execute(
            "SELECT DISTINCT d.* FROM document_corporate_actions d "
            "JOIN imports i ON i.import_id=d.import_id "
            "JOIN account_identifiers ai ON ai.account_id=? AND lower(ai.identifier_type)='depot_number' "
            "AND lower(ai.context)=lower(d.bank) AND ai.value=d.depot_number "
            "WHERE i.status='committed' AND d.event_id IS NULL "
            "ORDER BY d.effective_date,d.record_id", (account_id,)).fetchall()
        return tuple(OpenDocumentCapitalAction(
            row["record_id"], row["import_id"], row["document_id"], row["action_type"], row["isin"],
            ExactValue(row["quantity_decimal"]), date.fromisoformat(row["effective_date"]),
            date.fromisoformat(row["record_date"]) if row["record_date"] else None,
            row["ratio_held"], row["ratio_received"], row["status_note"], row["reference"])
            for row in rows)
    finally:
        connection.close()


def action_references(action_type: str, isin: str, quantity: str, effective_date: str, record_date: str | None,
                      ratio_held: str | None, ratio_received: str | None, source_wkn: str | None, depot_number: str,
                      reference: str | None, bank: str, security_wkn: str | None = None,
                      target_wkn: str | None = None) -> tuple[tuple[str, str | None], ...]:
    """Kandidatenreferenzen einer belegten Kapitalmaßnahme (Adapter → Übernahme)."""
    references = ((ACTION_REFERENCE, action_type), ("corporate_action_isin", isin), ("corporate_action_quantity", quantity),
                  ("corporate_action_effective_date", effective_date), ("corporate_action_record_date", record_date),
                  ("corporate_action_ratio_held", ratio_held), ("corporate_action_ratio_received", ratio_received),
                  ("corporate_action_source_wkn", source_wkn), ("corporate_action_depot", depot_number),
                  ("corporate_action_reference", reference), ("corporate_action_bank", bank))
    if action_type in EXCHANGE_TYPES:
        references += (("corporate_action_security_wkn", security_wkn), ("corporate_action_target_wkn", target_wkn))
    return references


def record_document_actions(connection, import_id: str, items) -> int:
    """Speichert belegte Kapitalmaßnahmen übernommener Informationskandidaten (in der Übernahmetransaktion)."""
    now = datetime.now().astimezone().isoformat()
    count = 0
    for item in items:
        refs = dict(item.references)
        if item.review_status != "information" or refs.get(ACTION_REFERENCE) not in {"STOCK_SPLIT", "SPIN_OFF", *EXCHANGE_TYPES}:
            continue
        record_id = sha256(f"{import_id}:{item.candidate_id}".encode()).hexdigest()[:32]
        connection.execute(
            "INSERT OR IGNORE INTO document_corporate_actions(record_id,import_id,document_id,bank,action_type,isin,"
            "quantity_decimal,effective_date,record_date,ratio_held,ratio_received,source_wkn,depot_number,reference,created_at,"
            "security_wkn,target_wkn) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (record_id, import_id, item.document_id or None, refs["corporate_action_bank"], refs[ACTION_REFERENCE],
             refs["corporate_action_isin"], refs["corporate_action_quantity"], refs["corporate_action_effective_date"],
             refs.get("corporate_action_record_date"), refs.get("corporate_action_ratio_held"),
             refs.get("corporate_action_ratio_received"), refs.get("corporate_action_source_wkn"),
             refs["corporate_action_depot"], refs.get("corporate_action_reference"), now,
             refs.get("corporate_action_security_wkn"), refs.get("corporate_action_target_wkn")))
        count += 1
    return count


def _instrument_by_isin_or_wkn(connection, security_id: str):
    """4.61: Baader-Buchungsanzeigen nennen teils nur die WKN (ISIN im Beleg unvollständig); dann eindeutig über die WKN."""
    from portman_v10.infrastructure.transfer_legs import _instrument

    if len(security_id) != 6:
        return _instrument(connection, security_id)
    rows = connection.execute(
        "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE provider='instrument' AND lower(identifier_type)='wkn' "
        "AND value=?", (security_id,)).fetchall()
    if len(rows) == 1:
        return rows[0][0], None
    return None, (f"Wertpapier mit WKN {security_id} ist in V10 nicht angelegt" if not rows else f"WKN {security_id} ist mehrdeutig")


def _split_input(connection, store, row):
    """Kapitalmaßnahme (Split) aus einem Eintrag oder ``(None, Grund)``."""
    from portman_v10.infrastructure.security_deliveries import _available
    from portman_v10.infrastructure.sqlite_store import CorporateActionInput
    from portman_v10.infrastructure.transfer_legs import _depot

    if not row["record_date"] or not row["ratio_held"] or not row["ratio_received"]:
        return None, "Verhältnis oder Bestandsstichtag ist nicht belegt"
    account_id, reason = _depot(connection, row["bank"], row["depot_number"])
    if account_id is None:
        return None, reason
    instrument_id, reason = _instrument_by_isin_or_wkn(connection, row["isin"])
    if instrument_id is None:
        return None, reason
    if connection.execute("SELECT 1 FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? LIMIT 1",
                          (account_id, f"INSTRUMENT:{instrument_id}", row["record_date"])).fetchone() is None:
        # Ohne Indexpunkt (kein Report/Eröffnungsbestand) ist der Bestand unbekannt, nicht 0.
        return None, f"Bestand am Stichtag {row['record_date']} ist unbekannt (kein Depotreport bzw. Eröffnungsbestand)"
    if row["record_date"] == row["effective_date"]:
        # 4.61: Stichtag = Buchungstag (Baader „Einbuchung … per“): maßgeblich ist der Bestand vor diesem Tag; mehrere
        # Einbuchungen desselben Tags (BYD-Bonusaktien 10:12 und 10:8) beziehen sich alle auf diesen Bestand.
        prior = (date.fromisoformat(row["record_date"]) - timedelta(days=1)).isoformat()
        held_at_record = held_before = _available(connection, account_id, instrument_id, prior)
        # Gebucht wird auf den aktuellen Bestand des Tages (enthält eine frühere Einbuchung desselben Tags).
        current = _available(connection, account_id, instrument_id, row["effective_date"])
        # Prüfbefund M2: Der Tagesbestand darf sich gegenüber dem Vortag nur durch Kapitalmaßnahmen desselben Tags
        # verändert haben; ein Kauf/Verkauf am Stichtag würde mitskaliert und die Tranchen falsch verteilen.
        same_day = RationalAmount(0)
        for (quantity,) in connection.execute(
                "SELECT p.quantity_decimal FROM positions p JOIN events e ON e.event_id=p.event_id "
                "WHERE e.kind LIKE 'capital_%' AND p.account_id=? AND p.instrument_id=? AND p.effective_date=?",
                (account_id, instrument_id, row["effective_date"])):
            same_day += RationalAmount.from_decimal(quantity)
        if held_at_record is not None and current is not None and current - held_at_record != same_day:
            return None, (f"Bestand hat sich am {row['effective_date']} nicht nur durch Kapitalmaßnahmen geändert "
                          "(Kauf/Verkauf am Stichtag); Einbuchung nicht eindeutig")
    else:
        held_at_record = _available(connection, account_id, instrument_id, row["record_date"])
        held_before = _available(connection, account_id, instrument_id, row["effective_date"])
        current = held_at_record
    if held_at_record is None or held_before is None or current is None:
        return None, f"Bestand am Stichtag {row['record_date']} ist unbekannt (kein Depotreport bzw. Eröffnungsbestand)"
    if held_at_record.numerator <= 0:
        return None, f"Kein Bestand am Stichtag {row['record_date']}"
    booked = RationalAmount.from_decimal(row["quantity_decimal"])
    expected = held_at_record * RationalAmount.from_decimal(row["ratio_received"]) / RationalAmount.from_decimal(row["ratio_held"])
    held_text = store._rational_decimal_text(held_at_record)
    if expected != booked:
        return None, (f"Eingebuchte Stücke {row['quantity_decimal']} passen nicht zu Bestand {held_text} × "
                      f"{row['ratio_received']} ÷ {row['ratio_held']}")
    if held_at_record != held_before:
        return None, "Bestand hat sich zwischen Stichtag und Schlusstag geändert; Split nicht eindeutig"
    description = (f"Aktiensplit laut Beleg: {row['ratio_held']}:{row['ratio_received']} auf den Bestand vom "
                   f"{date.fromisoformat(row['record_date']).strftime('%d.%m.%Y')}, {row['quantity_decimal']} Stück eingebucht")
    return CorporateActionInput(
        EVENT_PREFIX + row["record_id"], "split", date.fromisoformat(row["effective_date"]), account_id, instrument_id,
        account_id, instrument_id, ExactValue(store._rational_decimal_text(current)), ExactValue(store._rational_decimal_text(current + booked)),
        description), None


def _german_isin(wkn: str) -> str:
    """ISIN „DE000“ + WKN + Prüfziffer (ISO 6166, Luhn über die Ziffernfolge)."""
    body = "DE000" + wkn.upper()
    digits = "".join(str(int(character, 36)) for character in body)
    total = 0
    for index, character in enumerate(reversed(digits)):
        value = int(character) * (2 if index % 2 == 0 else 1)
        total += value // 10 + value % 10
    return body + str((10 - total % 10) % 10)


def _source_instrument(connection, wkn: str) -> tuple[str | None, str | None]:
    """Quellwertpapier des Spin-offs über die belegte WKN: WKN-Kennung, sonst deutsche ISIN aus der WKN."""
    from portman_v10.infrastructure.transfer_legs import _instrument

    rows = connection.execute(
        "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE lower(identifier_type)='wkn' AND upper(value)=?",
        (wkn.upper(),)).fetchall()
    if len(rows) == 1:
        return rows[0][0], None
    if len(rows) > 1:
        return None, f"WKN {wkn} ist mehrdeutig"
    instrument_id, _reason = _instrument(connection, _german_isin(wkn))
    return (instrument_id, None) if instrument_id else (None, f"Quellwertpapier WKN {wkn} ist in V10 nicht angelegt")


def _spin_off_input(connection, store, row):
    """Spin-off (Nutzerentscheidung 24. November 2026) über den bekannten Bestand des Quellwertpapiers am Schlusstag.

    Die eingebuchten Stücke erhalten keinen Einstand (der Beleg beziffert die Kostenaufteilung nicht); das
    Quellwertpapier bleibt unverändert. Hat das Quellwertpapier Tranchen mit Einstand, lehnt die Kapitalmaßnahme
    die Buchung ohne Kostenanteile ab und der Eintrag bleibt mit Grund offen."""
    from portman_v10.infrastructure.security_deliveries import _available
    from portman_v10.infrastructure.sqlite_store import CorporateActionInput
    from portman_v10.infrastructure.transfer_legs import _depot, _instrument

    if not row["source_wkn"] or not row["ratio_held"] or not row["ratio_received"]:
        return None, "Verhältnis oder Quellwertpapier ist nicht belegt"
    account_id, reason = _depot(connection, row["bank"], row["depot_number"])
    if account_id is None:
        return None, reason
    source_id, reason = _source_instrument(connection, row["source_wkn"])
    if source_id is None:
        return None, reason
    destination_id, reason = _instrument(connection, row["isin"])
    if destination_id is None:
        return None, reason
    if source_id == destination_id:
        return None, "Spin-off nennt dasselbe Wertpapier als Quelle und Ziel"
    day = row["effective_date"]
    if connection.execute("SELECT 1 FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? LIMIT 1",
                          (account_id, f"INSTRUMENT:{source_id}", day)).fetchone() is None:
        return None, f"Bestand des Quellwertpapiers am {day} ist unbekannt (kein Depotreport bzw. Eröffnungsbestand)"
    held = _available(connection, account_id, source_id, day)
    if held is None:
        return None, f"Bestand des Quellwertpapiers am {day} ist unbekannt (kein Depotreport bzw. Eröffnungsbestand)"
    if held.numerator <= 0:
        return None, f"Kein Bestand des Quellwertpapiers am {day}"
    expected = held * RationalAmount.from_decimal(row["ratio_received"]) / RationalAmount.from_decimal(row["ratio_held"])
    held_text = store._rational_decimal_text(held)
    if expected != RationalAmount.from_decimal(row["quantity_decimal"]):
        return None, (f"Eingebuchte Stücke {row['quantity_decimal']} passen nicht zu Bestand {held_text} × "
                      f"{row['ratio_received']} ÷ {row['ratio_held']}")
    description = (f"Spin-off laut Beleg: {row['ratio_held']}:{row['ratio_received']} auf den Bestand in WKN "
                   f"{row['source_wkn']}, {row['quantity_decimal']} Stück eingebucht (Einstand unbekannt)")
    return CorporateActionInput(
        EVENT_PREFIX + row["record_id"], "spin_off", date.fromisoformat(day), account_id, source_id, account_id,
        destination_id, ExactValue(held_text), ExactValue(canonical_decimal(row["quantity_decimal"])), description), None


def _exchange_input(connection, store, row):
    """4.59: Umtausch aus Ausgang (altes Wertpapier) und Eingang (neues) – ``(Eingabe, Grund, Eingang, Ausgang)``.

    Gepaart wird nur eindeutig: gleiche Bank, gleiches Depot, gleicher Schlusstag und die WKN über Kreuz (Eingang nennt
    die alte, Ausgang die neue WKN). Beide belegten Verhältnisse müssen exakt zu den Stückzahlen passen, und der Bestand
    des alten Wertpapiers am Schlusstag muss bekannt sein und der ausgebuchten Stückzahl entsprechen."""
    from portman_v10.infrastructure.security_deliveries import _available
    from portman_v10.infrastructure.sqlite_store import CorporateActionInput
    from portman_v10.infrastructure.transfer_legs import _depot, _instrument

    inbound = row["action_type"] == "EXCHANGE_IN"
    if inbound:
        if not row["source_wkn"] or not row["security_wkn"]:
            return None, "Umtausch: alte oder neue WKN ist nicht belegt", None, None
        wkn_filter = (row["source_wkn"], row["security_wkn"])  # Partner: eigene WKN = alte, Ziel-WKN = neue
    else:
        if not row["target_wkn"] or not row["security_wkn"]:
            return None, "Umtausch: alte oder neue WKN ist nicht belegt", None, None
        wkn_filter = (row["target_wkn"], row["security_wkn"])  # Partner: eigene WKN = neue, Quell-WKN = alte
    partners = connection.execute(
        "SELECT d.* FROM document_corporate_actions d JOIN imports i ON i.import_id=d.import_id WHERE i.status='committed' "
        "AND d.action_type=? AND d.bank=? AND d.depot_number=? AND d.effective_date=? AND d.event_id IS NULL "
        "AND d.paired_record_id IS NULL AND d.security_wkn=? AND " + ("d.target_wkn=?" if inbound else "d.source_wkn=?"),
        ("EXCHANGE_OUT" if inbound else "EXCHANGE_IN", row["bank"], row["depot_number"], row["effective_date"],
         *wkn_filter)).fetchall()
    if not partners:
        return None, EXCHANGE_WAITING, None, None
    if len(partners) > 1:
        return None, "Umtausch: mehrere passende Gegenbelege; bitte als Kapitalmaßnahme erfassen", None, None
    incoming, outgoing = (row, partners[0]) if inbound else (partners[0], row)
    out_qty = RationalAmount.from_decimal(outgoing["quantity_decimal"])
    in_qty = RationalAmount.from_decimal(incoming["quantity_decimal"])
    for side in (outgoing, incoming):
        if not side["ratio_held"] or not side["ratio_received"]:
            return None, "Umtausch: Verhältnis ist nicht belegt", incoming, outgoing
        if out_qty * RationalAmount.from_decimal(side["ratio_received"]) / RationalAmount.from_decimal(side["ratio_held"]) != in_qty:
            return None, (f"Umtausch: Verhältnis {side['ratio_held']}:{side['ratio_received']} laut "
                          f"{'Eingang' if side is incoming else 'Ausgang'} passt nicht zu {outgoing['quantity_decimal']} → "
                          f"{incoming['quantity_decimal']} Stück"), incoming, outgoing
    account_id, reason = _depot(connection, row["bank"], row["depot_number"])
    if account_id is None:
        return None, reason, incoming, outgoing
    source_id, reason = _instrument(connection, outgoing["isin"])
    if source_id is None:
        return None, reason, incoming, outgoing
    destination_id, reason = _instrument(connection, incoming["isin"])
    if destination_id is None:
        return None, reason, incoming, outgoing
    day = row["effective_date"]
    if connection.execute("SELECT 1 FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? LIMIT 1",
                          (account_id, f"INSTRUMENT:{source_id}", day)).fetchone() is None:
        return None, f"Bestand des alten Wertpapiers am {day} ist unbekannt (kein Depotreport bzw. Eröffnungsbestand)", incoming, outgoing
    held = _available(connection, account_id, source_id, day)
    if held is None or held != out_qty:
        held_text = store._rational_decimal_text(held) if held is not None else "unbekannt"
        return None, (f"Umtausch: Bestand des alten Wertpapiers am {day} ({held_text}) entspricht nicht den ausgebuchten "
                      f"{outgoing['quantity_decimal']} Stück"), incoming, outgoing
    description = (f"Umtausch laut Beleg: {outgoing['quantity_decimal']} Stück WKN {outgoing['security_wkn']} im Verhältnis "
                   f"{outgoing['ratio_held']}:{outgoing['ratio_received']} in {incoming['quantity_decimal']} Stück WKN "
                   f"{incoming['security_wkn']}")
    return CorporateActionInput(
        EVENT_PREFIX + incoming["record_id"], "exchange", date.fromisoformat(day), account_id, source_id, account_id,
        destination_id, ExactValue(canonical_decimal(outgoing["quantity_decimal"])), ExactValue(canonical_decimal(incoming["quantity_decimal"])), description), \
        None, incoming, outgoing


def apply_document_actions(store) -> int:
    """Bucht offene belegte Kapitalmaßnahmen übernommener Importe in Datumsfolge; liefert die Anzahl neu gebuchter."""
    booked = 0
    connection = store.connect()
    try:
        rows = connection.execute(
            "SELECT d.record_id FROM document_corporate_actions d JOIN imports i ON i.import_id=d.import_id "
            "WHERE i.status='committed' AND d.event_id IS NULL AND d.paired_record_id IS NULL "
            "ORDER BY d.effective_date,d.record_id").fetchall()
    finally:
        connection.close()
    for (record_id,) in rows:
        connection = store.connect()
        try:
            row = connection.execute("SELECT * FROM document_corporate_actions WHERE record_id=? AND event_id IS NULL "
                                     "AND paired_record_id IS NULL", (record_id,)).fetchone()
            if row is None:
                continue  # inzwischen als Gegenbeleg eines Umtauschs gebucht
            duplicate = connection.execute(
                "SELECT 1 FROM document_corporate_actions WHERE (event_id IS NOT NULL OR paired_record_id IS NOT NULL) "
                "AND action_type=? AND isin=? AND effective_date=? AND quantity_decimal=? AND depot_number=? AND bank=? LIMIT 1",
                (row["action_type"], row["isin"], row["effective_date"], row["quantity_decimal"], row["depot_number"],
                 row["bank"])).fetchone()
            pair = None
            if duplicate:
                value, note = None, DUPLICATE
            elif row["action_type"] in EXCHANGE_TYPES:
                value, note, incoming, outgoing = _exchange_input(connection, store, row)
                pair = (incoming, outgoing)
            else:
                builder = _spin_off_input if row["action_type"] == "SPIN_OFF" else _split_input
                value, note = builder(connection, store, row)
        finally:
            connection.close()
        if value is not None:
            origin_row = pair[0] if pair else row
            try:
                store.apply_corporate_action(value, None, origin=(origin_row["record_id"], origin_row["document_id"]))
                booked += 1
            except ApplicationError as error:
                note = error.message
            else:
                if pair:
                    _link_exchange_pair(store, *pair)
                continue
        with store.transaction() as connection:
            connection.execute("UPDATE document_corporate_actions SET status_note=? WHERE record_id=? AND event_id IS NULL",
                               (note, row["record_id"]))
            if pair and pair[0] is not None and pair[1] is not None:
                other = pair[1] if row["record_id"] == pair[0]["record_id"] else pair[0]
                connection.execute("UPDATE document_corporate_actions SET status_note=? WHERE record_id=? AND event_id IS NULL",
                                   (note, other["record_id"]))
    return booked


def _link_exchange_pair(store, incoming, outgoing) -> None:
    """Ausgang an die am Eingang gebuchte Umtauschmaßnahme binden (Beleg als Ergänzung an der Buchung)."""
    with store.transaction() as connection:
        event_id = connection.execute("SELECT event_id FROM document_corporate_actions WHERE record_id=?",
                                      (incoming["record_id"],)).fetchone()[0]
        connection.execute("UPDATE document_corporate_actions SET paired_record_id=? WHERE record_id=?",
                           (outgoing["record_id"], incoming["record_id"]))
        connection.execute("UPDATE document_corporate_actions SET paired_record_id=?,status_note=NULL WHERE record_id=?",
                           (incoming["record_id"], outgoing["record_id"]))
        if outgoing["document_id"] and not connection.execute(
                "SELECT 1 FROM event_documents WHERE event_id=? AND document_id=?", (event_id, outgoing["document_id"])).fetchone():
            connection.execute("INSERT INTO event_documents(event_id,document_id,source_role) VALUES(?,?,'complement')",
                               (event_id, outgoing["document_id"]))


def _import_action_events(connection, import_ids) -> list[str]:
    """Aus Belegen dieser Importe gebuchte Maßnahmen – auch ein Umtausch, dessen Ausgang zu diesen Importen gehört."""
    marks = ",".join("?" for _ in import_ids)
    return [row[0] for row in connection.execute(
        f"SELECT event_id FROM document_corporate_actions WHERE import_id IN ({marks}) AND event_id IS NOT NULL "
        f"UNION SELECT p.event_id FROM document_corporate_actions d JOIN document_corporate_actions p "
        f"ON p.record_id=d.paired_record_id WHERE d.import_id IN ({marks}) AND p.event_id IS NOT NULL",
        (*import_ids, *import_ids)).fetchall()]


def rollback_action_impact(connection, import_ids, removable_events=()) -> tuple[list[str], list[tuple[str, str, str]]]:
    """Rücknahme-Vorschau: aus Belegen dieser Importe gebuchte Kapitalmaßnahmen werden mit entfernt."""
    from portman_v10.infrastructure.capital_actions import dependency_blockers

    dependencies, impacts = [], []
    for event_id in _import_action_events(connection, tuple(import_ids)):
        dependencies.extend(f"Kapitalmaßnahme {event_id} aus Beleg: {reason}; Rücknahme nicht möglich"
                            for reason in dependency_blockers(connection, event_id))
        for row in connection.execute("SELECT account_id,instrument_id,quantity_decimal FROM positions WHERE event_id=?",
                                      (event_id,)):
            impacts.append((row["account_id"], f"INSTRUMENT:{row['instrument_id']}", row["quantity_decimal"]))
    return dependencies, impacts


def release_import_actions(connection, import_ids) -> set:
    """Rücknahme (in der Rücknahmetransaktion): gebuchte Maßnahmen entfernen, Einträge löschen; liefert berührte Reihen."""
    from portman_v10.infrastructure.capital_actions import _positions, dependency_blockers, remove_action_rows, touched_series

    marks = ",".join("?" for _ in import_ids)
    touched = set()
    removed = _import_action_events(connection, tuple(import_ids))
    for event_id in removed:
        event = connection.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        if event is None:
            continue
        blockers = dependency_blockers(connection, event_id)
        if blockers:
            raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT,
                                   f"Kapitalmaßnahme aus Beleg kann nicht zurückgenommen werden: {blockers[0]}")
        source, destination = _positions(connection, event_id)
        touched |= touched_series(source, destination)
        remove_action_rows(connection, event)
    # 4.59: Gegenbeleg eines entfernten Umtauschs (anderer Import) wird wieder offen und beim nächsten Lauf neu gepaart.
    if removed:
        event_marks = ",".join("?" for _ in removed)
        connection.execute(
            f"UPDATE document_corporate_actions SET event_id=NULL,paired_record_id=NULL,status_note=NULL "
            f"WHERE event_id IN ({event_marks}) OR paired_record_id IN (SELECT record_id FROM document_corporate_actions "
            f"WHERE event_id IN ({event_marks}) OR import_id IN ({marks}))", (*removed, *removed, *import_ids))
    connection.execute(
        f"UPDATE document_corporate_actions SET paired_record_id=NULL WHERE paired_record_id IN "
        f"(SELECT record_id FROM document_corporate_actions WHERE import_id IN ({marks}))", tuple(import_ids))
    connection.execute(f"DELETE FROM document_corporate_actions WHERE import_id IN ({marks})", tuple(import_ids))
    return touched
