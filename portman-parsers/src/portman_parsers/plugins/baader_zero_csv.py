"""4.65: finanzen.net-zero-Depotübersicht als CSV-Export („ZERO-pos-TT.MM.JJJJ.csv“), synthetisch und korpusgeprüft.

Der Export hat genau eine Kopfzeile, keine Summenzeile, keine Depotnummer und kein Exportdatum. Der Stichtag stammt aus dem
Dateinamen (Nutzerentscheidung 2. Dezember 2026). Vollständig ist die Liste, wenn jede Zeile erkannt ist, keine ISIN doppelt
vorkommt und je Zeile Anzahl × Kurs = Wert sowie Wert − Kaufwert = Erfolg [EUR] auf einen Cent stimmen. Krypto-Exporte
(ohne WKN-Spalte) und Orderlisten haben eine andere Kopfzeile und werden nicht erkannt.
"""

import csv
from datetime import date
from decimal import Decimal
import re

from portman_parsers.api import (
    Depot, DepotPosition, DepotSnapshot, DepotType, Detection, Evidence, FieldValue, Issue, IssueNature, IssueSeverity,
    ParsedDocument, SnapshotCompleteness,
)
from portman_parsers.utilities import stable_id, valid_isin

HANDLER = "zero_depotuebersicht"
LABEL = "finanzen.net zero Depotübersicht (CSV)"
BANK = "Baader Bank"
HEADER = ("Name", "ISIN", "WKN", "Art", "Anzahl", "Verfügbar", "Kaufkurs", "Kaufwert", "Kurs", "Kurszeit", "Kursdatum",
          "Wert", "Erfolg [%]", "Erfolg [EUR]", "Notiz")
FILENAME = re.compile(r"ZERO-pos-(\d{2})\.(\d{2})\.(\d{4})\.csv", re.I)
GERMAN = re.compile(r"[+-]?(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?")
DE_DAY = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
WKN = re.compile(r"[A-Z0-9]{6}")
KINDS = {"AKTIE", "ETF"}
TOLERANCE = Decimal("0.01")


def _cells(line):
    row = next(csv.reader([line], delimiter=";"), [])
    # Jede Zeile endet mit „;“; die leere Zelle danach gehört nicht zum Aufbau.
    return row[:-1] if row and row[-1] == "" and len(row) == len(HEADER) + 1 else row


def _header_line(document):
    lines = document.pages[0].text.split("\n") if len(document.pages) == 1 else []
    return lines[0] if lines and tuple(_cells(lines[0])) == HEADER else None


def detect(document, metadata):
    if _header_line(document) is None:
        return ()
    return (Detection(metadata.plugin_id, metadata.version, HANDLER, LABEL, Decimal("0.95"),
                      "finanzen.net-zero-Depotübersicht (CSV-Kopfzeile mit WKN und Art) erkannt"),)


def _number(text):
    text = text.strip()
    return Decimal(text.replace(".", "").replace(",", ".")) if GERMAN.fullmatch(text) else None


def _day(text):
    found = DE_DAY.fullmatch(text.strip())
    if not found:
        return None
    try:
        return date(int(found.group(3)), int(found.group(2)), int(found.group(1)))
    except ValueError:
        return None


def parse(document, metadata):
    header_line = _header_line(document)
    if header_line is None:
        raise ValueError("finanzen.net-zero-Depotübersicht: Kopfzeile fehlt oder hat einen unbekannten Aufbau")
    page = document.pages[0]
    evidence, issues = [], []

    def ev(field, excerpt, source_ref=None):
        identity = stable_id("evidence", document.document_id, page.number, field, excerpt)
        if not any(item.evidence_id == identity for item in evidence):
            evidence.append(Evidence(identity, document.document_id, page.number, field, excerpt,
                                     source_ref or f"page:{page.number}", document.source_hash, metadata.plugin_id, HANDLER,
                                     metadata.version))
        return identity

    def row_ev(field, line):
        if line not in page.text:
            raise ValueError(f"zero-Evidence fehlt im Originaltext: {field}")
        return ev(field, line)

    def issue(code, message, evidence_id, severity=IssueSeverity.WARNING, nature=IssueNature.MISSING_INFORMATION):
        issues.append(Issue(stable_id("issue", document.document_id, code, evidence_id), code, severity, message,
                            evidence_id, None, nature))

    def result(depots=(), snapshots=()):
        return ParsedDocument(stable_id("result", document.document_id, metadata.version), document.document_id,
                              metadata.plugin_id, metadata.version, HANDLER, evidence=tuple(evidence), depots=depots,
                              depot_snapshots=snapshots, issues=tuple(issues))

    header_ev = row_ev("csv_header", header_line)
    # Ohne Depotnummer ist das Depot nur über die Bank bestimmt; die Zuordnung zum Depot trifft die Anwendung.
    depot_id = stable_id("depot", "baader", "zero-csv")
    depot = Depot(depot_id, bank_name=FieldValue.manual(BANK), depot_number=FieldValue.unknown(),
                  base_currency=FieldValue.manual("EUR"), depot_type=FieldValue.manual(DepotType.WERTPAPIER))

    name_match = FILENAME.fullmatch(document.filename or "")
    as_of = None
    if name_match:
        try:
            as_of = date(int(name_match.group(3)), int(name_match.group(2)), int(name_match.group(1)))
        except ValueError:
            as_of = None
    if as_of is None:
        issue("ZERO_CSV_DATUM_UNBEKANNT", "Stichtag nicht aus dem Dateinamen „ZERO-pos-TT.MM.JJJJ.csv“ lesbar; der Export "
              "enthält kein eigenes Datum, keine Werte übernommen", header_ev, IssueSeverity.ERROR)
        return result((depot,))
    date_ev = ev("snapshot_date", document.filename, "filename")

    positions, unrecognized, deviating = [], [], []
    for line in page.text.split("\n")[1:]:
        if not line.strip():
            continue
        fields = _position(_cells(line))
        if fields is None:
            unrecognized.append(line)
            continue
        evidence_id = row_ev("depot_position", line)

        def pdf(value, evidence_id=evidence_id):
            return FieldValue.from_pdf(value, page.number, evidence_id)

        name, isin, wkn, quantity, entry_price, cost, price, price_day, value, gain = fields
        if abs(quantity * price - value) > TOLERANCE or abs(value - cost - gain) > TOLERANCE:
            deviating.append(evidence_id)
        positions.append(DepotPosition(
            stable_id("position", depot_id, isin), pdf(isin), pdf(quantity), security_name=pdf(name),
            market_value=pdf(value), currency=pdf("EUR"), market_value_currency=pdf("EUR"),
            price=pdf(price), price_currency=pdf("EUR"),
            price_date=pdf(price_day) if price_day else FieldValue.unknown(),
            purchase_value=pdf(cost), purchase_value_currency=pdf("EUR"),
            entry_price=pdf(entry_price), entry_price_currency=pdf("EUR"),
            gain_loss=pdf(gain), gain_loss_currency=pdf("EUR"),
            security_wkn=pdf(wkn),
        ))

    for line in unrecognized:
        issue("ZERO_CSV_ZEILE_UNERKANNT", "Zeile der zero-Depotübersicht nicht erkannt; Vollständigkeit bleibt unbekannt",
              row_ev("unrecognized_position", line))
    if len({item.security_id.value for item in positions}) != len(positions):
        issue("ZERO_CSV_ISIN_DOPPELT", "ISIN mehrfach in der zero-Depotübersicht; keine Werte übernommen", header_ev,
              IssueSeverity.ERROR)
        return result((depot,))
    for evidence_id in deviating:
        issue("ZERO_CSV_WERT_ABWEICHEND", "Anzahl × Kurs oder Wert − Kaufwert passt nicht zur Zeile (mehr als 0,01 EUR); "
              "Vollständigkeit bleibt unbekannt", evidence_id, nature=IssueNature.MATHEMATICAL_INCONSISTENCY)

    completeness = FieldValue.unknown()
    if positions and not unrecognized and not deviating:
        completeness = FieldValue.from_pdf(SnapshotCompleteness.COMPLETE, page.number, header_ev)
    snapshot = DepotSnapshot(stable_id("snapshot", depot_id, as_of, document.document_id), depot_id,
                             FieldValue.from_pdf(as_of, page.number, date_ev), tuple(positions), FieldValue.unknown(),
                             FieldValue.unknown(), completeness)
    return result((depot,), (snapshot,))


def _position(row):
    """Positionszeile oder None; alle Wertspalten, gültige ISIN, WKN und Art AKTIE/ETF sind Pflicht."""
    if len(row) != len(HEADER):
        return None
    cells = dict(zip(HEADER, (cell.strip() for cell in row)))
    name = " ".join(cells["Name"].split())
    numbers = {key: _number(cells[key]) for key in ("Anzahl", "Kaufkurs", "Kaufwert", "Kurs", "Wert", "Erfolg [EUR]")}
    if (not name or not valid_isin(cells["ISIN"]) or not WKN.fullmatch(cells["WKN"]) or cells["Art"] not in KINDS
            or any(value is None for value in numbers.values()) or numbers["Anzahl"] <= 0):
        return None
    price_day = _day(cells["Kursdatum"]) if cells["Kursdatum"] else None
    if cells["Kursdatum"] and price_day is None:
        return None
    return (name, cells["ISIN"], cells["WKN"], numbers["Anzahl"], numbers["Kaufkurs"], numbers["Kaufwert"], numbers["Kurs"],
            price_day, numbers["Wert"], numbers["Erfolg [EUR]"])
