"""4.36: comdirect-Depotübersicht als CSV-Export (Webbanking „DEPOTÜBERSICHT“), synthetisch und korpusgeprüft.

Spalten werden über die Kopfzeile zugeordnet (der Export änderte Reihenfolge und Zusatzspalten mehrfach). Das Zahlenformat
(Punkt oder deutsches Komma mit Tausenderpunkt) gilt je Datei und wird an der Zeile „Depotwert“ erkannt. Keine
Rekonstruktion: unlesbares Datum oder unbekannter Aufbau führen zu einem Fehler-Issue ohne Bestand.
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

HANDLER = "depotuebersicht"
LABEL = "comdirect Depotübersicht (CSV)"
HEADER = re.compile(r"(?m)^St.ck ?/ ?Nom(?:\.|inale),")
CUSTOMER = re.compile(r"(?m)^Kundennummer: ?,(\d{3}) (\d{6,10})(?:,|$)")
COLUMNS = {
    "quantity": r"St.ck ?/ ?Nom(?:\.|inale)", "name": r"Bezeichnung", "wkn": r"WKN", "type": r"Typ",
    "currency": r"W.hrung", "price": r"Akt\. Kurs|Aktueller Kurs", "entry_price": r"Kaufkurs in EUR", "value": r"Wert in EUR", "cost": r"Kaufwert in EUR",
    "isin": r"ISIN", "price_day": r"Datum",
}
REQUIRED = ("quantity", "name", "wkn", "value", "cost")
DOT = re.compile(r"[+-]?\d+(?:\.\d+)?")
GERMAN = re.compile(r"[+-]?(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?")
ISO_DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2}) 00:00:00")
DE_DAY = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
WKN = re.compile(r"[A-Z0-9]{6}")
UNKNOWN_VALUES = {"", "--", "-"}
IGNORED_LABELS = re.compile(r"^(?:DEPOT.BERSICHT|Inhaber: ?|Datum: ?|Kundennummer: ?|Ver.nderung|Beleihungswert| |"
                            r"Enth.lt aktuell ausgef.hrte Orders: (?:Ja|Nein))$")
# Je Position höchstens ein halber Cent Rundung zwischen Einzelwerten und „Depotwert“ (comdirect summiert ungerundet).
ROUNDING_PER_POSITION = Decimal("0.005")


def detect(document, metadata):
    text = document.text
    if HEADER.search(text) and CUSTOMER.search(text) and re.search(r"(?m)^Depotwert,EUR,", text):
        return (Detection(metadata.plugin_id, metadata.version, HANDLER, LABEL, Decimal("0.95"),
                          "comdirect-Depotübersicht (CSV-Kopfzeile, Kundennummer, Depotwert) erkannt"),)
    return ()


def _day(value):
    if iso := ISO_DAY.fullmatch(value):
        return date(*(int(part) for part in iso.groups()))
    if german := DE_DAY.fullmatch(value):
        return date(int(german.group(3)), int(german.group(2)), int(german.group(1)))
    return None


def parse(document, metadata):
    if len(document.pages) != 1:
        raise ValueError("comdirect-Depotübersicht: genau eine Textseite erwartet")
    page = document.pages[0]
    evidence, issues = [], []

    def ev(field, excerpt):
        if not excerpt or excerpt not in page.text:
            raise ValueError(f"comdirect-Evidence fehlt im Originaltext: {field}")
        identity = stable_id("evidence", document.document_id, page.number, field, excerpt)
        if not any(item.evidence_id == identity for item in evidence):
            evidence.append(Evidence(identity, document.document_id, page.number, field, excerpt, f"page:{page.number}",
                                     document.source_hash, metadata.plugin_id, HANDLER, metadata.version))
        return identity

    def issue(code, message, evidence_id, severity=IssueSeverity.WARNING):
        issues.append(Issue(stable_id("issue", document.document_id, code, evidence_id), code, severity, message,
                            evidence_id, None, IssueNature.MISSING_INFORMATION))

    def result(depots=(), snapshots=()):
        return ParsedDocument(stable_id("result", document.document_id, metadata.version), document.document_id,
                              metadata.plugin_id, metadata.version, HANDLER, evidence=tuple(evidence), depots=depots,
                              depot_snapshots=snapshots, issues=tuple(issues))

    rows = [(line, next(csv.reader([line]), [])) for line in page.text.split("\n")]
    header_index = next(index for index, (line, _row) in enumerate(rows) if HEADER.match(line))
    header_line, header = rows[header_index]
    columns = {}
    for key, pattern in COLUMNS.items():
        columns[key] = next((index for index, name in enumerate(header) if re.fullmatch(pattern, name)), None)
    header_ev = ev("csv_header", header_line)
    if any(columns[key] is None for key in REQUIRED):
        issue("COMDIRECT_CSV_LAYOUT_UNBEKANNT", "Spaltenaufbau der comdirect-Depotübersicht unbekannt; keine Werte übernommen",
              header_ev, IssueSeverity.ERROR)
        return result()

    total_rows = [(line, row) for line, row in rows if row and row[0] in {"Depotwert", "Kaufwert"}]
    totals = {row[0]: (line, row) for line, row in total_rows}
    duplicate_totals = len(totals) != len(total_rows)
    total_text = totals["Depotwert"][1][2] if "Depotwert" in totals and len(totals["Depotwert"][1]) > 2 else ""
    german = "," in total_text
    pattern = GERMAN if german else DOT

    def number(value):
        text = value.strip()
        if not pattern.fullmatch(text):
            return None
        return Decimal(text.replace(".", "").replace(",", ".") if german else text)

    customer = CUSTOMER.search(page.text)
    customer_line = next(line for line, _row in rows if line.startswith("Kundennummer:"))
    depot_number = customer.group(2)
    depot_id = stable_id("depot", "comdirect", depot_number)
    depot = Depot(depot_id, bank_name=FieldValue.manual("comdirect"),
                  depot_number=FieldValue.from_pdf(depot_number, page.number, ev("depot_number", customer_line)),
                  base_currency=FieldValue.manual("EUR"), depot_type=FieldValue.manual(DepotType.WERTPAPIER))

    date_line, date_row = next(((line, row) for line, row in rows if row and re.fullmatch(r"Datum: ?", row[0])), ("", []))
    as_of = _day(date_row[1]) if len(date_row) > 1 else None
    if as_of is None:
        issue("COMDIRECT_CSV_DATUM_UNBEKANNT", "Stichtag der Depotübersicht nicht als Datum lesbar (z. B. Tabellenkalkulations-"
              "Seriennummer); keine Werte übernommen", ev("snapshot_date", date_line or header_line), IssueSeverity.ERROR)
        return result((depot,))
    date_ev = ev("snapshot_date", date_line)

    positions, unrecognized = [], []
    for index, (line, row) in enumerate(rows):
        if index == header_index or not any(cell.strip() for cell in row) or (index == 0 and (_day(row[0]) or row[0] == "Zeit")):
            continue
        if row[0] in totals or IGNORED_LABELS.match(row[0]):
            continue
        fields = _position(row, columns, number)
        if fields is None:
            unrecognized.append(line)
            continue
        row_ev = ev("depot_position", line)

        def pdf(value, row_ev=row_ev):
            return FieldValue.from_pdf(value, page.number, row_ev)

        wkn, isin, name, quantity, value, cost, price, currency, price_day, entry_price = fields
        positions.append(DepotPosition(
            stable_id("position", depot_id, isin or wkn), pdf(isin or wkn), pdf(quantity), security_name=pdf(name),
            market_value=pdf(value), currency=pdf("EUR"), market_value_currency=pdf("EUR"),
            price=pdf(price) if price is not None else FieldValue.unknown(),
            price_currency=pdf(currency) if price is not None and currency else FieldValue.unknown(),
            price_date=pdf(price_day) if price_day else FieldValue.unknown(),
            purchase_value=pdf(cost) if cost is not None else FieldValue.unknown(),
            purchase_value_currency=pdf("EUR") if cost is not None else FieldValue.unknown(),
            entry_price=pdf(entry_price) if entry_price is not None else FieldValue.unknown(),
            entry_price_currency=pdf("EUR") if entry_price is not None else FieldValue.unknown(),
            security_wkn=pdf(wkn) if isin else FieldValue.unknown(),
        ))

    for line in unrecognized:
        issue("COMDIRECT_CSV_ZEILE_UNERKANNT", "Zeile der Depotübersicht nicht erkannt; Vollständigkeit bleibt unbekannt",
              ev("unrecognized_position", line))
    if len({item.security_id.value for item in positions}) != len(positions):
        issue("COMDIRECT_CSV_KENNUNG_DOPPELT", "Wertpapierkennung mehrfach in der Depotübersicht; keine Werte übernommen",
              date_ev, IssueSeverity.ERROR)
        return result((depot,))

    total_value, total_currency, completeness = FieldValue.unknown(), FieldValue.unknown(), FieldValue.unknown()
    if set(totals) != {"Depotwert", "Kaufwert"} or duplicate_totals:
        total_line = next((line for line, row in total_rows if row[0] in {"Depotwert", "Kaufwert"}), date_line)
        issue("COMDIRECT_CSV_GESAMTWERT_FEHLT", "Depotwert oder Kaufwert fehlt oder ist doppelt ausgewiesen; Vollständigkeit bleibt unbekannt", ev("depot_total", total_line))
    else:
        value_line, value_row = totals["Depotwert"]
        cost_line, cost_row = totals["Kaufwert"]
        value_ev, cost_ev = ev("depot_total", value_line), ev("depot_purchase_total", cost_line)
        depot_value = number(value_row[2]) if len(value_row) > 2 and value_row[1] == "EUR" else None
        depot_cost = number(cost_row[2]) if len(cost_row) > 2 and cost_row[1] == "EUR" else None
        if depot_value is not None:
            total_value = FieldValue.from_pdf(depot_value, page.number, value_ev)
            total_currency = FieldValue.from_pdf("EUR", page.number, value_ev)
        value_sum = sum((item.market_value.value for item in positions), Decimal())
        cost_sum = sum((item.purchase_value.value for item in positions if isinstance(item.purchase_value.value, Decimal)),
                       Decimal())
        tolerance = ROUNDING_PER_POSITION * len(positions)
        if (depot_value is not None and depot_cost is not None and positions and not unrecognized
                and cost_sum == depot_cost and abs(value_sum - depot_value) <= tolerance):
            completeness = FieldValue.from_pdf(SnapshotCompleteness.COMPLETE, page.number, value_ev, cost_ev)
        elif not unrecognized:
            issue("COMDIRECT_CSV_SUMME_ABWEICHEND", f"Positionssummen (Wert {value_sum}, Kaufwert {cost_sum} EUR) passen nicht "
                  "zu Depotwert/Kaufwert; Vollständigkeit bleibt unbekannt", value_ev)
    snapshot = DepotSnapshot(stable_id("snapshot", depot_id, as_of, document.document_id), depot_id,
                             FieldValue.from_pdf(as_of, page.number, date_ev), tuple(positions), total_value, total_currency,
                             completeness)
    return result((depot,), (snapshot,))


def _position(row, columns, number):
    """Positionszeile oder None; Stück, WKN, Name und Wert in EUR sind Pflicht, Kaufwert darf „--“ sein."""
    def cell(key):
        index = columns.get(key)
        return row[index].strip() if index is not None and index < len(row) else ""

    quantity, value, wkn, name = number(cell("quantity")), number(cell("value")), cell("wkn"), " ".join(cell("name").split())
    if quantity is None or value is None or not WKN.fullmatch(wkn) or not name:
        return None
    cost_text = cell("cost")
    cost = None if cost_text in UNKNOWN_VALUES else number(cost_text)
    if cost is None and cost_text not in UNKNOWN_VALUES:
        return None
    currency = cell("currency")
    price = number(cell("price"))
    entry_price = number(cell("entry_price"))
    isin = cell("isin")
    return (wkn, isin if valid_isin(isin) else None, name, quantity, value, cost, price, currency or None,
            _day(cell("price_day")), entry_price)
