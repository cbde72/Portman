"""Unabhängiger Parser für Deka-Quartalsberichte und Jahresdepotauszüge."""
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
import re

from portman_parsers.api import (
    AnnualTaxStatement, AnnualTaxValue, CashMovement, CashMovementType, CashStatus, Depot, DepotPosition,
    DepotSnapshot, DepotType, Detection, Evidence, FieldValue, FinancialEvent,
    Issue, IssueNature, IssueSeverity, ParsedDocument, SecurityMovement, SnapshotCompleteness,
)
from portman_parsers.registry.allowlist import APPROVED_PLUGINS
from portman_parsers.utilities import stable_id

DATE = r"\d{2}\.\d{2}\.\d{4}"
AMOUNT = r"\d{1,3}(?:\.\d{3})*,\d{2}"
TITLE = re.compile(r"(Quartalsbericht|Jahresdepotauszug)\s+per\s+(" + DATE + r")")
OVERVIEW = re.compile(r"(?m)^\s*Depot(?:übersicht|�bersicht)\s*$")
TURNOVER = re.compile(r"(?m)^\s*Umsatz(?:übersicht|�bersicht|[-\xad�]Jahres(?:übersicht|�bersicht))(?:\s+Seite\s+\d+)?\s*$")
DEPOT = re.compile(r"Depot:\s*(\d{6,})")
# Deka D2 (11. Dezember 2026): eigenständige Jahressteuerbescheinigung (Anschreiben zum Jahresdepotauszug).
# Deka D4 (13. Dezember 2026): Seit dem Jahresdepotauszug 2025 kommt die Bescheinigung im Anschreiben „Jahresdepotauszug
# <Jahr> und Allgemeine Geschäftsbedingungen“; die Depotnummer steht dort nur im Betreff „Mitteilung zu Ihrem DekaBank Depot“.
CERTIFICATE_DEPOT = re.compile(r"(?:DekaBank\s+Depot\s+Nr\.|Mitteilung\s+zu\s+Ihrem\s+DekaBank\s+Depot)\s*(\d{6,})")
ROW = re.compile(r"(?m)^\s*([A-Z]{2}[A-Z0-9]{9}\d)\s+(\d{2})\s+(\S.*?)\s+(" + AMOUNT + r")\s+[+-]" + AMOUNT + r"\s*$")
TOTAL = re.compile(r"Gesamt\s+in\s+EUR\s+(" + AMOUNT + r")\s+[+-]" + AMOUNT)
BLOCK = re.compile(r"ISIN:\s*([A-Z]{2}[A-Z0-9]{9}\d)\s+Unterdepot:\s*(\d+)")
STOCK = re.compile(r"Bestand\s+am\s+(" + DATE + r")\s+(" + AMOUNT + r")\s+([0-9.]+,\d+)\s+([0-9.]+,\d+)")
# 4.75: Spaltenkopf der Umsatzübersicht belegt die Währung des Anteilpreises („Preis je Anteil EUR“, ein- oder mehrzeilig).
PRICE_HEADER = re.compile(r"Preis\s+je\s+Anteil\s+([A-Z]{3})\b")
VALUATION = re.compile(r"Bewertung\s+mit\s+dem\s+Rücknahmepreis\s+vom\s+(" + DATE + r")")
DATED = re.compile(r"(?m)^([^\n]*" + DATE + r"\s+" + DATE + r")\s*$")
DISTRIBUTION = re.compile(
    r"(?:Ausschüttung\s*/\s*Kauf\s+aus\s+Ertrag|Abrechnungsbetrag\s+Ausschüttung)"
    r"\s+(" + AMOUNT + r")\s+([0-9.]+,\d+)\s+([+-][0-9.]+,\d+)"
    r"\s+(" + DATE + r")\s+(" + DATE + r")"
)
# Deka D1 (11. Dezember 2026): eingebettete Steuerbescheinigung im Jahresdepotauszug bzw. Q4-Bericht. Übernommen werden
# nur Zeilen, in denen Bezeichnung, Betrag und „KAP: Zeile n“ zusammenstehen; in der Spalten-Textlage sind Beträge und
# Bezeichnungen getrennt und nicht eindeutig zuzuordnen – dort wird nichts geliefert.
CERTIFICATE = re.compile(r"werden\s+für\s+das\s+Kalenderjahr\s+(\d{4})\s+folgende\s+Angaben\s+bescheinigt", re.I)
CERTIFICATE_END = re.compile(r"Vermerke\s+des\s+bescheinigenden\s+Institut", re.I)
CERTIFICATE_LINES = (
    ("income_after_loss_offset", r"Höhe\s+der\s+Kapitalerträge"),
    ("exemption_used", r"Höhe\s+des\s+in\s+Anspruch\s+genommenen\s+Sparer-Pauschbetrages"),
    ("capital_gains_tax", r"Kapitalertragsteuer"),
    ("solidarity_surcharge", r"Solidaritätszuschlag"),
    ("credited_foreign_tax", r"Summe\s+der\s+angerechneten\s+ausländischen\s+Steuer"),
)


def number(value):
    return Decimal(value.replace(".", "").replace(",", "."))


def date(value):
    return datetime.strptime(value, "%d.%m.%Y").date()


class DekaParseError(ValueError):
    pass


class DekaQuartalsberichtPlugin:
    metadata = next(p for p in APPROVED_PLUGINS if p.plugin_id == "user.deka-quartalsbericht")

    def detect(self, document):
        if (re.search(r"Deka", document.text, re.I) and not (TITLE.search(document.text) and OVERVIEW.search(document.text))
                and CERTIFICATE.search(document.text) and CERTIFICATE_DEPOT.search(document.text)):
            return (Detection(self.metadata.plugin_id, self.metadata.version, "steuerbescheinigung",
                              "Deka Jahressteuerbescheinigung", Decimal("0.95"),
                              "Deka-Steuerbescheinigung mit Depotnummer erkannt"),)
        from .document_information import detect_information
        information = detect_information(document,self.metadata) if not (TITLE.search(document.text) and OVERVIEW.search(document.text)) else ()
        if information:
            return information
        if not (re.search(r"Deka", document.text, re.I)
                and TITLE.search(document.text) and OVERVIEW.search(document.text)):
            return ()
        return (Detection(self.metadata.plugin_id, self.metadata.version, "quartalsbericht",
                          "Deka Quartalsbericht/Jahresdepotauszug", Decimal("0.95"),
                          "Deka-Berichtstitel und Depotübersicht erkannt"),)

    def parse(self, document, detection):
        from .document_information import is_information, parse_information
        if is_information(self.metadata,detection.handler_id):
            return parse_information(document,detection,self.metadata)
        if detection.handler_id not in {"quartalsbericht", "steuerbescheinigung"}:
            raise DekaParseError("Nicht unterstützter Deka-Handler")
        evidence, issues, events, positions = [], [], [], []

        def ev(field, excerpt, source_page=None):
            page = source_page or next((p.number for p in document.pages if excerpt in p.text), None)
            if page is None:
                raise DekaParseError("Evidence ist auf keiner PDF-Seite vorhanden: " + field)
            source = next((p for p in document.pages if p.number == page), None)
            if source is None or excerpt not in source.text:
                raise DekaParseError("Evidence ist nicht auf der angegebenen PDF-Seite vorhanden: " + field)
            identifier = stable_id("evidence", document.document_id, page, field, excerpt)
            if not any(item.evidence_id == identifier for item in evidence):
                evidence.append(Evidence(identifier, document.document_id, page, field,
                                         excerpt, f"page:{page}", document.source_hash,
                                         self.metadata.plugin_id, detection.handler_id,
                                         self.metadata.version))
            return page, identifier

        if detection.handler_id == "steuerbescheinigung":
            return self._certificate_document(document, detection, ev, evidence)
        title, depot_match = TITLE.search(document.text), DEPOT.search(document.text)
        if not title or not depot_match:
            raise DekaParseError("Deka-Berichtsstichtag oder Depotnummer fehlt")
        as_of, depot_number = date(title.group(2)), depot_match.group(1)
        depot_id = stable_id("depot", "deka", depot_number)

        def pdf(field, excerpt, value, source_page=None):
            page, eid = ev(field, excerpt, source_page)
            return FieldValue.from_pdf(value, page, eid)

        depot_evidence = pdf("depot_number", depot_match.group(0), depot_number)
        depot = Depot(depot_id, bank_name=FieldValue.manual("Deka Investments"),
                      depot_number=depot_evidence, base_currency=FieldValue.manual("EUR"),
                      depot_type=FieldValue.manual(DepotType.WERTPAPIER))
        overview = "\n".join(p.text for p in document.pages if OVERVIEW.search(p.text))
        rows = list(ROW.finditer(overview))
        match_total = TOTAL.search(overview)
        if not rows or not match_total:
            raise DekaParseError("Deka-Positionen oder ausgewiesener Gesamtwert fehlen")
        expected = number(match_total.group(1))
        if sum((number(r.group(4)) for r in rows), Decimal(0)) != expected:
            raise DekaParseError("Deka-Positionswerte stimmen nicht mit dem Gesamtwert überein")

        # Wiederholte Unterdepotköpfe auf Folgeseiten gehören zum selben Bestand.
        turnovers = {}
        current_key = None
        for page in (item for item in document.pages if TURNOVER.search(item.text)):
            blocks = list(BLOCK.finditer(page.text))
            if not blocks and current_key:
                turnovers.setdefault(current_key, []).append((page.number, page.text))
            for index, block in enumerate(blocks):
                end = blocks[index + 1].start() if index + 1 < len(blocks) else len(page.text)
                current_key = (block.group(1), block.group(2))
                turnovers.setdefault(current_key, []).append((page.number, page.text[block.start():end]))

        for row in rows:
            isin, sub, name, value_text = row.groups()
            key, market_value = (isin, sub), number(value_text)
            parts = turnovers.get(key, [])
            body = "\n".join(part for _, part in parts)
            matching = [m for m in STOCK.finditer(body) if date(m.group(1)) == as_of]
            quantity = FieldValue.unknown()
            price = FieldValue.unknown()
            price_date = FieldValue.unknown()
            price_currency = FieldValue.unknown()
            if len(matching) == 1:
                stock = matching[0]
                if number(stock.group(2)) != market_value:
                    raise DekaParseError("Deka-Unterdepotwert stimmt nicht mit der Übersicht überein")
                stock_page = next(page for page, part in parts if stock.group(0) in part)
                quantity = pdf("quantity", stock.group(0), number(stock.group(4)), stock_page)
                price = pdf("price", stock.group(0), number(stock.group(3)), stock_page)
                page_text = next(p.text for p in document.pages if p.number == stock_page)
                headers = {header.group(1): header for header in PRICE_HEADER.finditer(page_text)}
                if len(headers) == 1:
                    header = next(iter(headers.values()))
                    price_currency = pdf("price_currency", header.group(0), header.group(1), stock_page)
                valuation = VALUATION.search(body, stock.end())
                if valuation:
                    valuation_page = next(page for page, part in parts if valuation.group(0) in part)
                    price_date = pdf("price_date", valuation.group(0), date(valuation.group(1)), valuation_page)
            else:
                issues.append(Issue(stable_id("issue", document.document_id, isin, sub, "quantity"),
                                    "DEKA_QUANTITY_UNVERIFIED", IssueSeverity.WARNING,
                                    "Stückzahl des Unterdepots zum Berichtsstichtag ist nicht eindeutig belegt.",
                                    nature=IssueNature.MISSING_INFORMATION))
            positions.append(DepotPosition(
                stable_id("position", depot_id, isin, sub),
                pdf("security_id", row.group(0), isin), quantity,
                security_name=pdf("security_name", row.group(0), name),
                market_value=pdf("market_value", row.group(0), market_value),
                currency=FieldValue.manual("EUR"), price=price, price_currency=price_currency, price_date=price_date,
            ))

            # Ausschüttung und Wiederanlage bleiben getrennte EXPECTED-Vorgänge.
            for source_page, part in parts:
                for line in DATED.finditer(part):
                    dist = DISTRIBUTION.search(line.group(1))
                    if not dist:
                        issues.append(Issue(stable_id("issue", document.document_id, isin, sub, line.group(1)),
                                            "DEKA_TURNOVER_UNSUPPORTED", IssueSeverity.WARNING,
                                            "Nicht unterstützte Umsatzzeile wurde nicht importiert.",
                                            nature=IssueNature.MISSING_INFORMATION))
                        continue
                    amount, shares = number(dist.group(1)), number(dist.group(3).lstrip("+"))
                    if not dist.group(3).startswith("+") or shares <= 0 or amount <= 0:
                        raise DekaParseError("Ungültiger Deka-Wiederanlagebetrag oder ungültige Stückzahl")
                    when = date(dist.group(4))
                    excerpt = line.group(1)
                    _, eid = ev("distribution", excerpt, source_page)
                    basis = stable_id("deka-event", depot_id, sub, isin, when, amount, shares)
                    dividend_id = stable_id("event", basis, "dividend")
                    buy_id = stable_id("event", basis, "reinvestment")
                    if any(e.event_id in (dividend_id, buy_id) for e in events):
                        continue
                    events.append(FinancialEvent(
                        dividend_id, document.document_id, "DIVIDEND", when,
                        cash_movements=(CashMovement(stable_id("cash", dividend_id), dividend_id,
                                                    amount, "EUR", CashStatus.EXPECTED,
                                                    evidence_ids=(eid,), status_evidence_ids=(eid,),
                                                    movement_type=CashMovementType.DIVIDEND_CREDIT),),
                        evidence_ids=(eid,), security_isin=isin,
                        security_identity_evidence_ids=(eid,)))
                    events.append(FinancialEvent(
                        buy_id, document.document_id, "REINVESTMENT", when,
                        cash_movements=(CashMovement(stable_id("cash", buy_id), buy_id,
                                                    -amount, "EUR", CashStatus.EXPECTED,
                                                    evidence_ids=(eid,), status_evidence_ids=(eid,),
                                                    movement_type=CashMovementType.SECURITY_BUY),),
                        security_movements=(SecurityMovement(stable_id("security", buy_id), buy_id,
                                                             isin, shares, (eid,), depot_id=depot_id),),
                        evidence_ids=(eid,), security_isin=isin,
                        security_identity_evidence_ids=(eid,)))

        if "Informationen über Kosten und Nebenkosten" in document.text:
            excerpt = "Informationen über Kosten und Nebenkosten"
            _, cost_evidence = ev("cost_information", excerpt)
            issues.append(Issue(stable_id("issue", document.document_id, "cost-information"),
                                "DEKA_COST_INFORMATION_NOT_IMPORTED", IssueSeverity.WARNING,
                                "Vorhandene Informationen über Kosten und Nebenkosten wurden nicht importiert.",
                                evidence_id=cost_evidence, nature=IssueNature.MISSING_INFORMATION))

        # 4.25: Die Depotübersicht weist den Gesamtwert aus; die Positionssumme ist oben exakt abgestimmt.
        total_value = pdf("total_value", match_total.group(0), expected)
        snapshot = DepotSnapshot(
            stable_id("snapshot", depot_id, as_of, document.document_id), depot_id,
            pdf("report_date", title.group(0), as_of), tuple(positions), total_value, FieldValue.manual("EUR"),
            FieldValue.from_pdf(SnapshotCompleteness.COMPLETE, total_value.page_number, *total_value.evidence_ids))
        annual = self._certificate(document, depot_number, ev)
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, events=tuple(events), evidence=tuple(evidence),
                              issues=tuple(issues), depots=(depot,), depot_snapshots=(snapshot,),
                              annual_tax_statements=annual)

    def _certificate_document(self, document, detection, ev, evidence):
        """Deka D2: eigenständige Jahressteuerbescheinigung → nur Jahressummen laut Bank (keine Buchung, kein Depotstand).
        Ohne eindeutige Zeilen (Spaltenlage) keine Werte, nur Hinweis."""
        depot = CERTIFICATE_DEPOT.search(document.text)
        _, depot_ev = ev("depot_number", depot.group(0))
        annual = self._certificate(document, depot.group(1), ev)
        if annual:
            statement = annual[0]
            annual = (replace(statement, evidence_ids=(*statement.evidence_ids, depot_ev)),)
        issues = () if annual else (Issue(stable_id("issue", document.document_id, "annual-certificate-layout"),
                                          "DEKA_STEUERBESCHEINIGUNG_TEXTLAGE", IssueSeverity.WARNING,
                                          "Deka-Steuerbescheinigung: Beträge sind den Bezeichnungen in dieser Textlage nicht "
                                          "eindeutig zuzuordnen; keine Jahressummen übernommen.",
                                          evidence_id=depot_ev, nature=IssueNature.MISSING_INFORMATION),)
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, evidence=tuple(evidence), issues=issues, annual_tax_statements=annual)

    @staticmethod
    def _certificate(document, depot_number, ev):
        """Deka D1: Jahreswerte der eingebetteten Steuerbescheinigung als Jahressummen laut Bank (nie summiert, nur
        angezeigt und abgeglichen). Je Bezeichnung genau eine Zeile „Bezeichnung Betrag KAP: Zeile n“, sonst unbekannt.
        Die Bescheinigung kann mehrere Depots desselben Kunden zusammenfassen; zugeordnet wird das Depot des Berichts."""
        for page in document.pages:
            header = CERTIFICATE.search(page.text)
            if not header:
                continue
            end = CERTIFICATE_END.search(page.text, header.end())
            block = page.text[header.end():end.start() if end else len(page.text)]
            values = []
            for key, label in CERTIFICATE_LINES:
                rows = list(re.finditer(r"(?m)^[ \t]*" + label + r"[ \t]+(" + AMOUNT + r")[ \t]+KAP:[ \t]*Zeile[ \t]+(\d+)", block))
                if len(rows) != 1:
                    continue
                row = rows[0]
                _, eid = ev("annual_" + key, row.group(0).strip(), page.number)
                values.append(AnnualTaxValue(key, number(row.group(1)), re.sub(r"\s+", " ", label.replace("\\s+", " ")),
                                             int(row.group(2)), (eid,)))
            if not values:
                return ()
            year = int(header.group(1))
            _, header_ev = ev("tax_year", header.group(0), page.number)
            from datetime import date as day
            return (AnnualTaxStatement(stable_id("annual-tax", "deka", document.document_id, year), document.document_id, "deka",
                                       year, day(year, 1, 1), day(year, 12, 31), tuple(values), depot_number=depot_number,
                                       evidence_ids=(header_ev, *(eid for value in values for eid in value.evidence_ids))),)
        return ()
