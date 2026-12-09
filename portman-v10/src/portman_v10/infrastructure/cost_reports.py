"""Parserauftrag 4.68 / V10-181: Ex-post-Kostenausweis (comdirect Jahresreport, ING Kostenaufstellung).

Der Adapter legt jeden vom Parser gelieferten Kostenausweis als Informationskandidat mit den Belegangaben ab; die
Übernahme speichert ihn in derselben Transaktion. Kosten sind reine Information: sie stecken bereits in Kursen,
Abrechnungen und Entgelten und werden nie gebucht. Fehlende Angaben bleiben unbekannt (``None``), nie 0.

Zuordnung bei der Übernahme, jeweils nur eindeutig, sonst offen:
- Depot über die belegte Depotnummer (ING) bzw. über den Depotvorschlag zur Stammnummer der comdirect-Kundennummer
  (Kundennummer = dreistellige Filialnummer + Stammnummer, wie Depot- und Kontonummern derselben Stammnummer).
- Wertpapier über ISIN, dann WKN, dann exakt gleichen Namen (Stammdaten oder Name laut Finanzreport/Depotübersicht).
Rücknahme über den Import (Abfragen sehen nur übernommene Importe; ``ON DELETE CASCADE`` beim Löschen).
"""
from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256

COST_REPORT_REFERENCE = "cost_report_json"


def _text(value) -> str | None:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and value.strip() and value not in {"UNKNOWN", "NOT_FOUND", "NOT_APPLICABLE"}:
        return value.strip()
    return None


def _lines(lines) -> list[dict]:
    return [{"category": line.category.value, "amount": format(line.amount, "f")} for line in lines]


def report_payload(report, depot_account_id: str | None, depot_match: str | None) -> str:
    """Belegangaben eines Kostenausweises als JSON-Referenz des Informationskandidaten."""
    return json.dumps({
        "report_id": report.report_id,
        "bank": report.bank_id,
        "period_start": report.period_start.isoformat(),
        "period_end": report.period_end.isoformat(),
        "depot_reference": _text(report.depot_number) or _text(report.customer_number),
        "depot_account_id": depot_account_id,
        "depot_match": depot_match,
        "currency": report.currency,
        "average_invested": _text(report.average_invested),
        "totals": _lines(report.totals),
        "positions": [{
            "position_id": position.position_id, "security_name": _text(position.security_name),
            "security_wkn": _text(position.security_wkn), "security_isin": _text(position.security_isin),
            "asset_class": _text(position.asset_class), "lines": _lines(position.lines),
        } for position in report.positions],
        "evidence_ids": list(dict.fromkeys((*report.evidence_ids,
                                            *(value for line in report.totals for value in line.evidence_ids),
                                            *(value for position in report.positions for value in position.evidence_ids),
                                            *(value for position in report.positions for line in position.lines
                                              for value in line.evidence_ids)))),
    }, sort_keys=True, ensure_ascii=False)


def _normal_name(value: str | None) -> str:
    return " ".join(str(value or "").split()).casefold()


def _match_instrument(connection, position: dict, names: dict[str, set[str]]) -> tuple[str | None, str | None]:
    for identifier_type, value in (("isin", position.get("security_isin")), ("wkn", position.get("security_wkn"))):
        if not value:
            continue
        rows = {row[0] for row in connection.execute(
            "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE lower(identifier_type)=? AND value=?",
            (identifier_type, value.upper()))}
        if len(rows) == 1:
            return rows.pop(), identifier_type
        if rows:
            return None, None  # mehrdeutige Kennung: nicht über den Namen ausweichen
    candidates = names.get(_normal_name(position.get("security_name")), set())
    return (next(iter(candidates)), "name") if len(candidates) == 1 else (None, None)


def _instrument_names(connection) -> dict[str, set[str]]:
    names: dict[str, set[str]] = {}
    for instrument_id, name in connection.execute(
            "SELECT instrument_id,name FROM instruments UNION SELECT instrument_id,security_name FROM depot_report_positions "
            "WHERE instrument_id IS NOT NULL AND security_name IS NOT NULL"):
        if name:
            names.setdefault(_normal_name(name), set()).add(instrument_id)
    return names


def record_cost_reports(connection, import_id: str, items) -> int:
    """Speichert die Kostenausweise übernommener Informationskandidaten (in der Übernahmetransaktion)."""
    now = datetime.now().astimezone().isoformat()
    names = None
    count = 0
    for item in items:
        payload = dict(item.references).get(COST_REPORT_REFERENCE)
        if not payload:
            continue
        data = json.loads(payload)
        if names is None:
            names = _instrument_names(connection)
        depot_id = data.get("depot_account_id")
        if depot_id and connection.execute("SELECT 1 FROM accounts WHERE account_id=?", (depot_id,)).fetchone() is None:
            depot_id = None
        record_id = sha256(f"{import_id}:{data['report_id']}".encode()).hexdigest()[:32]
        inserted = connection.execute(
            "INSERT OR IGNORE INTO cost_reports(record_id,import_id,document_id,report_id,bank,period_start,period_end,"
            "depot_account_id,depot_reference,depot_match,currency,average_invested_decimal,totals_json,evidence_ids_json,"
            "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (record_id, import_id, item.document_id or None, data["report_id"], data["bank"], data["period_start"],
             data["period_end"], depot_id, data.get("depot_reference"), data.get("depot_match") if depot_id else None,
             data.get("currency") or "EUR", _canonical(data.get("average_invested")),
             json.dumps(data.get("totals", []), sort_keys=True), json.dumps(data.get("evidence_ids", [])), now)).rowcount
        if not inserted:
            continue
        for index, position in enumerate(data.get("positions", [])):
            instrument_id, match = _match_instrument(connection, position, names)
            connection.execute(
                "INSERT INTO cost_report_positions(record_id,position_id,sort_index,instrument_id,instrument_match,security_name,"
                "security_wkn,security_isin,asset_class,lines_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (record_id, position["position_id"], index, instrument_id, match, position.get("security_name"),
                 position.get("security_wkn"), position.get("security_isin"), position.get("asset_class"),
                 json.dumps(position.get("lines", []), sort_keys=True)))
        count += 1
    return count


def _canonical(value: str | None) -> str | None:
    from portman_v10.domain.values import canonical_decimal
    return canonical_decimal(value) if value is not None else None


def list_cost_reports(connection, depot_account_id: str | None = None, instrument_id: str | None = None):
    """Kostenausweise aus übernommenen Importen; derselbe Bankausweis (report_id) einmal, aus dem zuletzt übernommenen
    Import. Mit ``instrument_id`` nur Ausweise, deren gewählte Fassung dieses Wertpapier enthält, und nur dessen
    Positionen. Sortiert nach Berichtsende (neueste zuerst), Bank.

    Prüfbefund K1: Positionen ohne gespeichertes Wertpapier (bei der Übernahme unbekannt oder danach gelöscht) werden
    beim Lesen nach denselben Regeln wie bei der Übernahme aufgelöst; so erscheint ein später angelegtes Wertpapier ohne
    erneuten Import. Gespeichert wird dabei nichts."""
    from portman_v10.application.contracts import CostLineRecord, CostReportPositionRecord, CostReportRecord
    from portman_v10.domain.values import ExactValue

    def lines(text):
        return tuple(CostLineRecord(value["category"], ExactValue(_canonical(value["amount"]))) for value in json.loads(text))

    names = None

    def assignment(position) -> tuple[str | None, str | None]:
        nonlocal names
        if position["instrument_id"] is not None:
            return position["instrument_id"], position["instrument_match"]
        if names is None:
            names = _instrument_names(connection)
        return _match_instrument(connection, {"security_isin": position["security_isin"],
                                              "security_wkn": position["security_wkn"],
                                              "security_name": position["security_name"]}, names)

    # Prüfbefund P6: „zuletzt übernommen“ ist ``created_at`` des Ausweises (in der Übernahmetransaktion geschrieben),
    # nicht der Vorschaustart; als Zeitpunkt verglichen, weil der lokale Offset beim Sommerzeitwechsel springt.
    def committed(row):
        return datetime.fromisoformat(row["created_at"]).timestamp()

    rows = connection.execute(
        "SELECT r.* FROM cost_reports r JOIN imports i ON i.import_id=r.import_id AND i.status='committed' "
        "WHERE (? IS NULL OR r.depot_account_id=?)", (depot_account_id, depot_account_id)).fetchall()
    latest = {}
    for row in sorted(rows, key=lambda value: (committed(value), value["record_id"]), reverse=True):
        latest.setdefault(row["report_id"], row)
    records = []
    # Prüfbefund K2: bei gleichem Berichtsende und gleicher Bank zuerst der zuletzt übernommene Ausweis.
    for row in sorted(latest.values(), key=lambda value: (value["period_end"], value["bank"], committed(value),
                                                          value["record_id"]), reverse=True):
        positions = []
        for position in connection.execute(
                "SELECT * FROM cost_report_positions WHERE record_id=? ORDER BY sort_index", (row["record_id"],)):
            position_instrument, match = assignment(position)
            if instrument_id is not None and position_instrument != instrument_id:
                continue
            positions.append(CostReportPositionRecord(
                position["position_id"], position_instrument, match, position["security_name"],
                position["security_wkn"], position["security_isin"], position["asset_class"], lines(position["lines_json"])))
        if instrument_id is not None and not positions:
            continue
        records.append(CostReportRecord(
            row["record_id"], row["import_id"], row["document_id"], row["bank"], date.fromisoformat(row["period_start"]),
            date.fromisoformat(row["period_end"]), row["depot_account_id"], row["depot_reference"], row["depot_match"],
            row["currency"], ExactValue(_canonical(row["average_invested_decimal"])) if row["average_invested_decimal"] else None,
            lines(row["totals_json"]), tuple(positions)))
    return tuple(records)


def depot_year_costs(connection, depot_account_id: str) -> dict[tuple[int, str], tuple[str, str]]:
    """Belegte Gesamtkosten je (Kalenderjahr, Währung) eines Depots aus Kostenausweisen über genau ein Kalenderjahr:
    Betrag als Dezimaltext und Kennung des Ausweises. Mehrere Ausweise desselben Jahres werden nie summiert; es gilt
    der erste in der Sortierung von ``list_cost_reports``, also der zuletzt übernommene (Prüfbefund K2)."""
    result = {}
    for record in list_cost_reports(connection, depot_account_id):
        if (record.period_start.year != record.period_end.year or record.period_start != date(record.period_start.year, 1, 1)
                or record.period_end != date(record.period_end.year, 12, 31)):
            continue
        total = next((line.amount.text for line in record.totals if line.category == "TOTAL"), None)
        if total is not None:
            result.setdefault((record.period_end.year, record.currency), (total, record.record_id))
    return result
