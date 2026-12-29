"""Unabhängiger Parser für Deka-Quartalsberichte und Jahresdepotauszüge."""
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
import re

from portman_parsers.api import (
    AnnualTaxStatement, AnnualTaxValue, CashMovement, CashMovementType, CashStatus, Depot, DepotPosition,
    DepotSnapshot, DepotType, Detection, Evidence, FieldValue, FinancialEvent,
    Issue, IssueNature, IssueSeverity, MissingValue, ParsedDocument, SecurityMovement, SecurityTrade, SnapshotCompleteness, TaxComponent,
    TaxEvent,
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
# Deka D6 (0.66.0): Sparplan-Umsätze im Jahresbericht (2013/2014) – „Kauf“ bzw. „Lastschrifteinzug“ mit Betrag, Preis je
# Anteil und Anteilzugang. Nur übernommen, wenn Anteile × Preis den Betrag auf einen Cent treffen.
PURCHASE = re.compile(
    r"^\s*(?:Kauf|Lastschrifteinzug)\s+(" + AMOUNT + r")\s+([0-9.]+,\d+)\s+\+([0-9.]+,\d+)"
    r"\s+(" + DATE + r")\s+(" + DATE + r")\s*$"
)
# 0.71.0: „Thesaurierung / Kauf aus Ertrag“ (Januar 2018) mit Centbetrag und 0,000 Anteilen verändert den Bestand nicht.
WITHOUT_SHARES = re.compile(
    r"^\s*\S.*?\s+(" + AMOUNT + r")\s+([0-9.]+,\d+)\s+\+(0,0+)\s+(" + DATE + r")\s+(" + DATE + r")\s*$"
)


def _purchase_consistent(match) -> bool:
    """Anteile × Preis trifft den Betrag bis auf die Rundung der gedruckten Anteile (halber letzter Stellenwert × Preis)."""
    shares_text = match.group(3)
    step = Decimal(1).scaleb(-len(shares_text.split(",")[1]))
    price, shares, amount = number(match.group(2)), number(shares_text), number(match.group(1))
    return abs(price * shares - amount) <= price * step / 2 + Decimal("0.005")


# Deka D1 (11. Dezember 2026): eingebettete Steuerbescheinigung im Jahresdepotauszug bzw. Q4-Bericht. Übernommen werden
# nur Zeilen, in denen Bezeichnung, Betrag und „KAP: Zeile n“ zusammenstehen; in der Spalten-Textlage sind Beträge und
# Bezeichnungen getrennt und nicht eindeutig zuzuordnen – dort wird nichts geliefert.
CERTIFICATE = re.compile(r"werden\s+für\s+das\s+Kalenderjahr\s+(\d{4})\s+folgende\s+Angaben\s+bescheinigt", re.I)
CERTIFICATE_END = re.compile(r"Vermerke\s+des\s+bescheinigenden\s+Institut", re.I)
# Deka D5 (13. Dezember 2026): Depot-Tagesauszug „Ertragsausschüttung / Kauf aus Ertrag“ – Einzelabrechnung je Unterdepot.
# Zwei Textlagen: bis 2015 Werte in einer Zeile („= Wiederanlagebetrag EUR a EUR b EUR Kurs Anteilumsatz: n“), ab 2016
# untereinander („Kurs/Kaufpreis“ eigene Zeile); ab Ende 2017 ggf. „- Verrechnete Steuern EUR x“.
DAILY_TITLE = re.compile(r"Depot-Tagesauszug")
INCOME_BLOCK = re.compile(r"(?m)^[ \t]*ERTRAGSAUSSCHÜTTUNG(?:[ \t]*/[ \t]*KAUF[ \t]+AUS[ \t]+ERTRAG)?[ \t]*$")
QTY = r"\d{1,3}(?:\.\d{3})*,\d+"
INCOME_FIELDS = {
    "record_date": re.compile(r"Ertragstermin:[ \t]*(" + DATE + r")"),
    "record_quantity": re.compile(r"Anteilbestand[ \t]+am[ \t]+Ertragstermin:[ \t]*(" + QTY + r")"),
    "isin": re.compile(r"ISIN:[ \t]*([A-Z]{2}[A-Z0-9]{9}\d)"),
    "sub": re.compile(r"Unterdepot:[ \t]*(\d+)"),
    "order": re.compile(r"Auftragsnummer:[ \t]*(\d+(?:[ \t]\d+)*)"),
    "settlement_date": re.compile(r"Abrechnungstag:[ \t]*(" + DATE + r")"),
    "gross": re.compile(r"(?m)^[ \t]*Ausschüttung[ \t]+EUR[ \t]+(" + AMOUNT + r")"),
    "reinvested": re.compile(r"=[ \t]*Wiederanlagebetrag[ \t]+EUR[ \t]+(" + AMOUNT + r")"),
    "old": re.compile(r"Bestand[ \t]+alt:[ \t]*(" + QTY + r")"),
    "turnover": re.compile(r"Anteilumsatz:[ \t]*(" + QTY + r")"),
    "new": re.compile(r"Bestand[ \t]+neu:[ \t]*(" + QTY + r")"),
}
INCOME_TAX = re.compile(r"-[ \t]*Verrechnete[ \t]+Steuern[ \t]+EUR[ \t]+(" + AMOUNT + r")")
INCOME_PRICE = (re.compile(r"Kurs/Kaufpreis\s+EUR[ \t]+(\d{1,3}(?:\.\d{3})*,\d+)"),
                re.compile(r"Wiederanlagebetrag[ \t]+EUR[ \t]+" + AMOUNT + r"[ \t]+EUR[ \t]+" + AMOUNT
                           + r"[ \t]+EUR[ \t]+(\d{1,3}(?:\.\d{3})*,\d+)"))
CERTIFICATE_LINES = (
    ("income_after_loss_offset", r"Höhe\s+der\s+Kapitalerträge"),
    ("exemption_used", r"Höhe\s+des\s+in\s+Anspruch\s+genommenen\s+Sparer-Pauschbetrages"),
    ("capital_gains_tax", r"Kapitalertragsteuer"),
    ("solidarity_surcharge", r"Solidaritätszuschlag"),
    ("credited_foreign_tax", r"Summe\s+der\s+angerechneten\s+ausländischen\s+Steuer"),
    # Deka D7 (13. Dezember 2026): Die Kirchensteuer steht in allen Bescheinigungen ab 2016 auf drei Zeilen
    # (Bezeichnung, Betrag, „KAP: Zeile n“); nur für sie ist dieser Zeilenumbruch zugelassen.
    ("church_tax", r"Kirchensteuer\s+zur\s+Kapitalertragsteuer"),
)
CERTIFICATE_SPLIT_LINES = frozenset({"church_tax"})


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
        if re.search(r"Deka", document.text, re.I) and DAILY_TITLE.search(document.text) and INCOME_BLOCK.search(document.text):
            return (Detection(self.metadata.plugin_id, self.metadata.version, "ertragsabrechnung",
                              "Deka Ertragsabrechnung (Depot-Tagesauszug)", Decimal("0.97"),
                              "Deka-Depot-Tagesauszug mit Ertragsausschüttung erkannt"),)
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
        if detection.handler_id not in {"quartalsbericht", "steuerbescheinigung", "ertragsabrechnung"}:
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
        if detection.handler_id == "ertragsabrechnung":
            return self._income_document(document, detection, ev, evidence)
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
            # 0.69.3: Text vor dem ersten Unterdepotkopf einer Seite setzt das vorige Unterdepot fort
            # (Jahresdepotauszug 2013: Bestandszeile von Unterdepot 02 oben auf der Seite von 03 und 04).
            head = page.text[:blocks[0].start()] if blocks else page.text
            if current_key and head.strip():
                turnovers.setdefault(current_key, []).append((page.number, head))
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
                    purchase = PURCHASE.match(line.group(1)) if not dist else None
                    if purchase and _purchase_consistent(purchase):
                        amount, shares, when = number(purchase.group(1)), number(purchase.group(3)), date(purchase.group(4))
                        _, eid = ev("purchase", line.group(1), source_page)
                        buy_id = stable_id("event", stable_id("deka-event", depot_id, sub, isin, when, amount, shares), "purchase")
                        if not any(e.event_id == buy_id for e in events):
                            events.append(FinancialEvent(
                                buy_id, document.document_id, "BUY", when,
                                cash_movements=(CashMovement(stable_id("cash", buy_id), buy_id, -amount, "EUR", CashStatus.EXPECTED,
                                                             evidence_ids=(eid,), status_evidence_ids=(eid,),
                                                             movement_type=CashMovementType.SECURITY_BUY),),
                                security_movements=(SecurityMovement(stable_id("security", buy_id), buy_id, isin, shares, (eid,),
                                                                     depot_id=depot_id),),
                                evidence_ids=(eid,), security_isin=isin, security_identity_evidence_ids=(eid,)))
                        continue
                    empty = WITHOUT_SHARES.match(line.group(1)) if not dist else None
                    if empty and _purchase_consistent(empty):
                        _, eid = ev("turnover_without_shares", line.group(1), source_page)
                        issues.append(Issue(stable_id("issue", document.document_id, isin, sub, line.group(1)),
                                            "DEKA_TURNOVER_WITHOUT_SHARES", IssueSeverity.INFO,
                                            "Umsatzzeile ohne Anteilzugang (0,000 Anteile): Der Bestand bleibt unverändert, "
                                            "es fehlt keine Buchung.", evidence_id=eid))
                        continue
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

    def _income_document(self, document, detection, ev, evidence):
        """Deka D5: Ertragsabrechnung im Depot-Tagesauszug. Je Unterdepot Ausschüttung (brutto) und Wiederanlage wie im
        Quartalsbericht (gleiche Vorgangskennung: Depot, Unterdepot, Fonds, Tag, Wiederanlagebetrag, Stück), zusätzlich
        Kurs, Auftragsnummer und – falls gedruckt – die verrechneten Steuern als Gesamtsteuer (Aufteilung nicht gedruckt).
        Gedruckte Summen werden geprüft: Ausschüttung − Steuern = Wiederanlage, Bestand alt + Umsatz = Bestand neu."""
        depot_match = DEPOT.search(document.text)
        if not depot_match:
            raise DekaParseError("Deka-Depotnummer fehlt")
        depot_number = depot_match.group(1)
        depot_id = stable_id("depot", "deka", depot_number)
        depot_page, depot_ev = ev("depot_number", depot_match.group(0))
        depot = Depot(depot_id, bank_name=FieldValue.manual("Deka Investments"),
                      depot_number=FieldValue.from_pdf(depot_number, depot_page, depot_ev), base_currency=FieldValue.manual("EUR"),
                      depot_type=FieldValue.manual(DepotType.WERTPAPIER))
        events = []
        for page in document.pages:
            heads = list(INCOME_BLOCK.finditer(page.text))
            for index, head in enumerate(heads):
                block = page.text[head.start():heads[index + 1].start() if index + 1 < len(heads) else len(page.text)]
                found = {key: pattern.search(block) for key, pattern in INCOME_FIELDS.items()}
                if any(match is None for match in found.values()):
                    raise DekaParseError("Deka-Ertragsabrechnung unvollständig: " + ", ".join(k for k, m in found.items() if m is None))
                price_match = next((m for m in (pattern.search(block) for pattern in INCOME_PRICE) if m), None)
                tax_match = INCOME_TAX.search(block)

                def ref(field, match):
                    return ev(field, match.group(0).strip(), page.number)[1]

                gross, reinvested = number(found["gross"].group(1)), number(found["reinvested"].group(1))
                tax = number(tax_match.group(1)) if tax_match else Decimal(0)
                old, turnover, new = (number(found[key].group(1)) for key in ("old", "turnover", "new"))
                if gross - tax != reinvested or gross <= 0 or turnover <= 0 or old + turnover != new:
                    raise DekaParseError("Deka-Ertragsabrechnung: gedruckte Summen stimmen nicht überein")
                isin, sub = found["isin"].group(1), found["sub"].group(1)
                when = date(found["settlement_date"].group(1))
                gross_ev, reinvested_ev = ref("distribution", found["gross"]), ref("reinvestment", found["reinvested"])
                isin_ev, date_ev = ref("security_id", found["isin"]), ref("settlement_date", found["settlement_date"])
                turnover_ev, order_ev = ref("quantity", found["turnover"]), ref("order_reference", found["order"])
                stock_ev = tuple(ref(key, found[key]) for key in ("old", "new"))
                order = re.sub(r"\s+", "", found["order"].group(1))
                basis = stable_id("deka-event", depot_id, sub, isin, when, reinvested, turnover)
                dividend_id, buy_id = stable_id("event", basis, "dividend"), stable_id("event", basis, "reinvestment")
                tax_evidence = (ref("withheld_tax", tax_match),) if tax_match else (gross_ev, reinvested_ev)
                taxes = (TaxEvent(stable_id("tax", dividend_id), dividend_id, "WITHHOLDING_TAX",
                                  (TaxComponent("TOTAL_WITHHOLDING", tax, "EUR", tax_evidence),) if tax_match else (),
                                  evidence_ids=(gross_ev, *tax_evidence), depot_id=depot_id, isin=isin, bank_id="deka",
                                  accrual_date=date(found["record_date"].group(1)), booking_date=when,
                                  actually_withheld_tax=tax, gross_income=gross),)
                # Ohne tax_year: je Unterdepot ein Steuerereignis desselben Fonds; das Steuerjahr folgt dem Abrechnungstag.
                events.append(FinancialEvent(
                    dividend_id, document.document_id, "DIVIDEND", when,
                    cash_movements=(CashMovement(stable_id("cash", dividend_id), dividend_id, gross, "EUR", CashStatus.EXPECTED,
                                                 evidence_ids=(gross_ev,), status_evidence_ids=(gross_ev,),
                                                 movement_type=CashMovementType.DIVIDEND_CREDIT),),
                    tax_events=taxes, evidence_ids=(gross_ev, date_ev, *tax_evidence), security_isin=isin,
                    security_identity_evidence_ids=(isin_ev,), event_date_evidence_ids=(date_ev,),
                    order_reference=order, order_reference_evidence_ids=(order_ev,)))
                price = number(price_match.group(1)) if price_match else None
                price_ev = (ref("price", price_match),) if price_match else ()
                events.append(FinancialEvent(
                    buy_id, document.document_id, "REINVESTMENT", when,
                    cash_movements=(CashMovement(stable_id("cash", buy_id), buy_id, -reinvested, "EUR", CashStatus.EXPECTED,
                                                 evidence_ids=(reinvested_ev,), status_evidence_ids=(reinvested_ev,),
                                                 movement_type=CashMovementType.SECURITY_BUY),),
                    security_movements=(SecurityMovement(stable_id("security", buy_id), buy_id, isin, turnover,
                                                         (turnover_ev, *stock_ev), depot_id=depot_id),),
                    trades=(SecurityTrade(stable_id("trade", buy_id), buy_id, "BUY", isin=isin, quantity=turnover, trade_date=when,
                                          price=price if price is not None else MissingValue.UNKNOWN,
                                          price_currency="EUR" if price is not None else MissingValue.UNKNOWN,
                                          settlement_amount=reinvested, settlement_currency="EUR", depot_id=depot_id,
                                          evidence_ids=(reinvested_ev, turnover_ev, *price_ev)),),
                    evidence_ids=(reinvested_ev, turnover_ev, date_ev, *price_ev), security_isin=isin,
                    security_identity_evidence_ids=(isin_ev,), event_date_evidence_ids=(date_ev,),
                    order_reference=order, order_reference_evidence_ids=(order_ev,)))
        if not events:
            raise DekaParseError("Deka-Ertragsabrechnung ohne Ausschüttungsblock")
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, events=tuple(events), evidence=tuple(evidence), depots=(depot,))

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
                gap = r"(?:[ \t]+|[ \t]*\n[ \t]*)" if key in CERTIFICATE_SPLIT_LINES else r"[ \t]+"
                rows = list(re.finditer(r"(?m)^[ \t]*" + label + gap + r"(" + AMOUNT + r")" + gap + r"KAP:[ \t]*Zeile[ \t]+(\d+)",
                                        block))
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
