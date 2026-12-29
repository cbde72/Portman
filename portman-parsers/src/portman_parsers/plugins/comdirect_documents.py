"""Belegte Zuordnung von comdirect-Informationsdokumenten ohne Buchungswirkung."""

from datetime import date, datetime
from decimal import Decimal
import re

from portman_parsers.api import AnnualTaxStatement, AnnualTaxValue, FinancialEvent, Issue, IssueSeverity, MissingValue, ParsedDocument
from portman_parsers.utilities import stable_id

INFORMATION_TITLES = (
    ("hauptversammlung", r"(?m)^\s*(?:Ordentliche\s+)?Hauptversammlung\s+der\b[^\n]*"),
    ("jahressteuerbescheinigung", r"(?m)^[ \t]*(?:Datum:\s*\d{2}\.\d{2}\.\d{4}[ \t]+)?(?:Jahressteuerbescheinigung|Steuerbescheinigung)(?:[ \t]*\(Kopie\))?[ \t]*$"),
)


_AMOUNT = r"-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}"
_FORM = r"Zeile[ \t]+(?P<line>\d+)(?:[ \t]+oder[ \t]+\d+)?[ \t]+Anlage[ \t]+KAP\b"
# P6 (0.66.0): Schlüssel nach Bezeichnung, nicht nach Formularzeile (die Nummern wechseln je Steuerjahr).
# (Schlüssel, Bedingung an die Zeile, Bedingung an den Block seit der vorigen Formularzeile)
_CERTIFICATE_ROWS = (
    ("income_after_loss_offset", r"^Zeile[ \t]+7[ \t]", r"Höhe[ \t]+der[ \t]+Kapitalerträge"),
    ("stock_gains_reported", r"^Zeile[ \t]+8[ \t]", r"Gewinn[ \t]+aus[ \t]+Aktienveräußerungen"),
    ("exemption_used", r"^Zeile[ \t]+\d+[ \t]+oder[ \t]", r"Sparer-Pauschbetrages"),
    ("capital_gains_tax", r"^Kapitalertragsteuer[ \t]+Zeile", None),
    ("solidarity_surcharge", r"^Solidaritätszuschlag[ \t]+Zeile", None),
    ("credited_foreign_tax", r"^Summe[ \t]+der[ \t]+angerechneten[ \t]+ausländischen[ \t]+Steuer[ \t]+Zeile", None),
)


def _number(value):
    return Decimal(value.replace(".", "").replace(",", "."))


def annual_tax_certificate(document, ev, tax_year):
    """P6 (0.66.0): Jahressummen der comdirect-Steuerbescheinigung aus den nach Textposition aufgebauten Zeilen
    („… Zeile n Anlage KAP <Betrag> EUR“, siehe ``extraction.pdf._tax_form_rows``).

    Jeder Schlüssel muss genau einmal vorkommen, sonst bleibt er unbekannt (nie 0). Kirchensteuer: Betrag in der Zeile
    nach „Kirchensteuer zur Kapitalertragsteuer Zeile n“; bei mehreren Feldern nur, wenn alle 0 sind (nie summiert)."""
    page = next((page for page in document.pages if "folgende Angaben bescheinigt" in page.text), None)
    if page is None or tax_year is None:
        return None
    offset = document.text.find(page.text)
    lines = [(match.start() + offset, match.group(0)) for match in re.finditer(r"(?m)^[^\n]*$", page.text)]
    found: dict[str, list] = {}
    block_start = 0
    for index, (start, line) in enumerate(lines):
        text = line.strip()
        if not re.search(_FORM, text):
            continue
        block = "\n".join(item for _start, item in lines[block_start:index + 1])
        block_start = index + 1
        church = re.match(r"Kirchensteuer[ \t]+zur[ \t]+Kapitalertragsteuer[ \t]+" + _FORM, text)
        if church:
            # Betrag an der Formularzeile selbst (geometrisch zugeordnet) oder in der Folgezeile ohne eigene Formularzeile.
            inline = re.search(r"(?P<amount>" + _AMOUNT + r")[ \t]+EUR$", text)
            follow = lines[index + 1][1].strip() if index + 1 < len(lines) else ""
            after = re.search(r"(?P<amount>" + _AMOUNT + r")[ \t]+EUR$", follow) if "Zeile" not in follow else None
            if inline or after:
                found.setdefault("church_tax", []).append(((inline or after).group("amount"), int(church.group("line")),
                                                           index if inline else index + 1))
            continue
        amount = re.search(r"(?P<amount>" + _AMOUNT + r")[ \t]+EUR$", text)
        if amount is None:
            continue
        for key, row_pattern, block_pattern in _CERTIFICATE_ROWS:
            if re.search(row_pattern, text) and (block_pattern is None or re.search(block_pattern, block)):
                found.setdefault(key, []).append((amount.group("amount"), int(re.search(_FORM, text).group("line")), index))
    labels = {"income_after_loss_offset": "Höhe der Kapitalerträge", "stock_gains_reported": "Gewinn aus Aktienveräußerungen",
              "exemption_used": "Höhe des in Anspruch genommenen Sparer-Pauschbetrages", "capital_gains_tax": "Kapitalertragsteuer",
              "solidarity_surcharge": "Solidaritätszuschlag", "church_tax": "Kirchensteuer zur Kapitalertragsteuer",
              "credited_foreign_tax": "Summe der angerechneten ausländischen Steuer"}
    values = []
    for key in labels:
        rows = found.get(key, [])
        if key == "church_tax" and len(rows) > 1:
            if any(_number(amount) for amount, _line, _index in rows):
                continue
            rows = rows[:1]
        if len(rows) != 1:
            continue
        amount, form_line, index = rows[0]
        start, line = lines[index]
        evidence_id = ev("annual_" + key, line.strip(), offset=start)
        values.append(AnnualTaxValue(key, _number(amount), labels[key], form_line, (evidence_id,)))
    if not values:
        return None
    customer = re.search(r"Kundennummer[^\n]*\n[ \t]*(\d{3})[ \t]?(\d{7})\b", document.text)
    customer_number = customer.group(1) + customer.group(2) if customer else MissingValue.UNKNOWN
    year = int(tax_year)
    identity = stable_id("annual-tax", "comdirect", customer_number if customer else document.document_id, year)
    return AnnualTaxStatement(identity, document.document_id, "comdirect", year, date(year, 1, 1), date(year, 12, 31),
                              tuple(values), evidence_ids=tuple(i for value in values for i in value.evidence_ids),
                              customer_number=customer_number)


def cost_document_date(document, ev):
    """Ausstellungsdatum aus dem datierten Uhrzeitkopf, mit Kontrolle der Seitenfüße."""
    pattern = r"(?m)^[ \t]*(\d{2}\.\d{2}\.\d{4})[ \t]*[-–][ \t]*(\d{1,2}:\d{2})[ \t]*Uhr\b"
    matches = list(re.finditer(pattern, document.pages[0].text, re.I))
    dates = {}
    for match in matches:
        try:
            value = datetime.strptime(match.group(1) + " " + match.group(2), "%d.%m.%Y %H:%M").date()
        except ValueError:
            continue
        dates.setdefault(value, match)
    footer_dates = set()
    for match in re.finditer(r"(?m)^[ \t]*(\d{2}\.\d{2}\.\d{4})[ \t]*[-–][ \t]*Seite\b", document.text, re.I):
        try:
            footer_dates.add(datetime.strptime(match.group(1), "%d.%m.%Y").date())
        except ValueError:
            continue
    if not matches and footer_dates:
        # Ältere Köpfe nennen nur das Datum; ein übereinstimmender datierter Seitenfuß bestätigt es.
        for match in re.finditer(r"(?m)^[ \t]*(\d{2}\.\d{2}\.\d{4})[ \t]*$",document.pages[0].text):
            try:
                value = datetime.strptime(match.group(1),"%d.%m.%Y").date()
            except ValueError:
                continue
            dates.setdefault(value,match)
    if len(dates) == 1 and (not footer_dates or footer_dates == set(dates)):
        value, match = next(iter(dates.items()))
        ev("document_date", match)
        return {"document_date": value.isoformat()}, ()
    if len(dates) > 1 or (dates and footer_dates and footer_dates != set(dates)):
        return {}, (Issue(stable_id("issue", document.document_id, "cost-dates"), "COMDIRECT_COST_DATE_AMBIGUOUS",
                          IssueSeverity.WARNING, "Ausstellungsdaten in Kosteninformation widersprechen sich; Datum manuell prüfen."),)
    return {}, ()


def record_trade_document_date(document, ev):
    """Belegdatum einer Abrechnung getrennt von Geschäftstag und Valuta belegen."""
    dates = {}
    for match in re.finditer(r"(?m)^[ \t]*Datum:\s*(\d{2}\.\d{2}\.\d{4})[ \t]*$",document.pages[0].text,re.I):
        try:
            value = datetime.strptime(match.group(1),"%d.%m.%Y").date()
        except ValueError:
            continue
        dates.setdefault(value,match)
    if len(dates) == 1:
        ev("document_date",next(iter(dates.values())))


def parse_information(document, detection, metadata, ev, evidence):
    """Nur Datum, Steuerjahr und Einladungstermin liefern; keine Beträge ableiten."""
    title = re.search(dict(INFORMATION_TITLES)[detection.handler_id], document.text, re.I)
    title_id = ev("document_type", title)
    attributes, issues, events, annual = {}, [], (), ()
    first_page = document.pages[0].text
    date_matches = list(re.finditer(r"\bDatum:\s*(\d{2}\.\d{2}\.\d{4})\b", first_page, re.I))
    dates = {}
    for match in date_matches:
        try:
            value = datetime.strptime(match.group(1), "%d.%m.%Y").date()
        except ValueError:
            continue
        dates.setdefault(value, match)
    if len(dates) == 1:
        value, match = next(iter(dates.items()))
        if detection.handler_id == "hauptversammlung":
            date_id = ev("event_date", match)
            attributes["meeting_date"] = value.isoformat()
            events = (FinancialEvent(stable_id("event", document.document_id, "meeting"), document.document_id,
                                    "MEETING_INFORMATION", event_date=value, evidence_ids=(title_id, date_id)),)
        else:
            ev("document_date", match)
            attributes["document_date"] = value.isoformat()
    elif len(dates) > 1:
        issues.append(Issue(stable_id("issue", document.document_id, "dates"), "COMDIRECT_DOCUMENT_DATE_AMBIGUOUS",
                            IssueSeverity.WARNING, "Mehrere unterschiedliche Datumsangaben; Datum manuell prüfen.", title_id))
    if detection.handler_id == "jahressteuerbescheinigung":
        matches = list(re.finditer(r"f.r\s+das\s+Kalenderjahr\s+((?:19|20|21)\d{2})\b", document.text, re.I))
        years = {match.group(1) for match in matches}
        if len(years) == 1:
            attributes["tax_year"] = next(iter(years))
            for match in matches:
                ev("tax_year", match)
        elif len(years) > 1:
            issues.append(Issue(stable_id("issue", document.document_id, "years"), "COMDIRECT_TAX_YEAR_AMBIGUOUS",
                                IssueSeverity.WARNING, "Mehrere Steuerjahre; Steuerjahr manuell prüfen.", title_id))
        statement = annual_tax_certificate(document, ev, attributes.get("tax_year"))
        if statement is not None:
            annual = (statement,)
        else:
            issues.append(Issue(stable_id("issue", document.document_id, "tax-values"), "COMDIRECT_ANNUAL_TAX_VALUES_NOT_PARSED",
                                IssueSeverity.WARNING, "Bescheinigung zugeordnet; Jahressummen und Steuerbeträge nicht eindeutig lesbar.", title_id))
    return ParsedDocument(stable_id("result", document.document_id, metadata.version), document.document_id,
                          metadata.plugin_id, metadata.version, detection.handler_id, attributes=attributes,
                          evidence=tuple(evidence), issues=tuple(issues), events=events, annual_tax_statements=annual)
