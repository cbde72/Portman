"""Belegte Zuordnung von comdirect-Informationsdokumenten ohne Buchungswirkung."""

from datetime import datetime
import re

from portman_parsers.api import FinancialEvent, Issue, IssueSeverity, ParsedDocument
from portman_parsers.utilities import stable_id

INFORMATION_TITLES = (
    ("hauptversammlung", r"(?m)^\s*(?:Ordentliche\s+)?Hauptversammlung\s+der\b[^\n]*"),
    ("jahressteuerbescheinigung", r"(?m)^[ \t]*(?:Datum:\s*\d{2}\.\d{2}\.\d{4}[ \t]+)?(?:Jahressteuerbescheinigung|Steuerbescheinigung)(?:[ \t]*\(Kopie\))?[ \t]*$"),
)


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
    attributes, issues, events = {}, [], ()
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
        issues.append(Issue(stable_id("issue", document.document_id, "tax-values"), "COMDIRECT_ANNUAL_TAX_VALUES_NOT_PARSED",
                            IssueSeverity.WARNING, "Bescheinigung zugeordnet; Jahressummen und Steuerbeträge werden noch nicht ausgelesen.", title_id))
    return ParsedDocument(stable_id("result", document.document_id, metadata.version), document.document_id,
                          metadata.plugin_id, metadata.version, detection.handler_id, attributes=attributes,
                          evidence=tuple(evidence), issues=tuple(issues), events=events)
