"""Eng begrenzte Informationsbelege mit Datum, ohne abgeleitete Finanzbewegungen."""

from datetime import datetime
from decimal import Decimal
import re

from portman_parsers.api import Detection, Evidence, FieldValue, FinancialEvent, Issue, IssueSeverity, MissingValue, ParsedDocument
from portman_parsers.utilities import stable_id

DATE = r"\d{2}\.\d{2}\.\d{4}"
MONTHS = r"Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember"
LETTER_DATE = r"(?m)^[ \t]*(?P<date>"+DATE+r"|\d{1,2}\.\s*(?:"+MONTHS+r")\s*\d{4})[ \t]*$"
BAADER_DATE = r"(?:Karlsruhe|Unterschleißheim),?\s*(?P<date>"+DATE+r")"
BAADER_EX_ANTE_TITLE = r"Ex[- \t]+ante[ \t]+Kosteninformation"
# Pro Belegklasse: eigener Titel und ausdrücklich benannte Datumsrolle.
RULES = {
    "fnz.finvesto": (
        ("depotinformationen",r"Ausf.hrliche\s+Depotinformationen\s+f.r","report_date",r"Stand:\s*(?P<date>"+DATE+r")"),
        ("fondsmitteilung",r"Information\s+.ber\s+eine\s+Fondsliquidation|Wesentliche\s+.nderung\s+des\s+PRIIPs-Basisinformationsblattes|Informationen\s+zu\s+Ihrem\s+Depot","document_date",LETTER_DATE),
        ("kundeninformation",r"(?m)^\s*Kundeninformation\s*$|ebase\)\s+wurde\s+in\s+FNZ\s+Bank\s+umbenannt|Information\s+zur\s+elektronischen\s+Meldung\s+der\s+Verm.genswirksamen","document_date",LETTER_DATE),
        ("agb_information",r"Ihre\s+Zustimmung\s+zu\s+den\s+neuen\s+Bedingungen,\s*Preisen\s+und\s+Leistungen","document_date",LETTER_DATE),
        ("depotbestand_information", r"(?m)^\s*Depotbestand\s+"+DATE+r"\s+(?:[01]\d|2[0-3]):[0-5]\d\s+Uhr\b", "report_date",
         r"Depotbestand\s+(?P<date>"+DATE+r")\s+(?:[01]\d|2[0-3]):[0-5]\d\s+Uhr\b"),
        ("kosteninformation_aggregiert", r"Individuelle\s+Kosteninformation\s*\(Ex-post\)", "report_date",
         r"Berichtszeitraum\s+(?P<start>"+DATE+r")\s+bis\s+(?P<date>"+DATE+r")"),
        ("ertraegnisaufstellung_information", r"(?m)^\s*Ertr.gnisaufstellung\s*$", "tax_year",
         r"f.r\s+den\s+Zeitraum\s+(?P<start>"+DATE+r")\s*[-–]\s*(?P<date>"+DATE+r")"),
    ),
    "user.ing-wertpapiere": (
        ("orderbestaetigung_information",r"(?m)^\s*Order\s+Anlage\s*-\s*(?:Kauf|Verkauf)\s*$","document_date",r"Datum\s*:?\s*(?P<date>"+DATE+r")"),
        ("kapitalmassnahme_information",r"Sie\s+k.nnen\s+Ihre\s+Wertpapiere\s+bar\s+abfinden\s+lassen|Informationen\s+zu\s+Ihren\s+Aktien|Information\s+zur\s+Barabfindung","document_date",LETTER_DATE),
        ("kundeninformation",r"Ihre\s+aktuellen\s+Daten\s+sind\s+wichtig|Eine\s+Sammelklage\s+steht\s+an","document_date",LETTER_DATE),
        ("bargeld_aktivierung", r"Ihr\s+Service\s+ING\s+Bargeld\s+f.r\s+Ihr\s+Girokonto", "document_date",
         r"(?m)^[ \t]*(?P<date>"+DATE+r")[ \t]*$"),
        ("entgeltaufstellung_information", r"(?m)^\s*Entgeltaufstellung\s*$", "document_date",
         r"\bDatum\s*:?\s*(?P<date>"+DATE+r")"),
        ("order_loeschung_information", r"Ihre\s+Order\s+vom\s+"+DATE+r"\s+wurde\s+(?:im\s+Ordersystem|auftragsgem..)\s+gel.scht", "document_date",
         r"\bDatum\s*:?\s*(?P<date>"+DATE+r")"),
        ("verlustverrechnung_zusatzbeleg", r"Verlustverrechnung\s*/\s*(?:nachtr.gliche\s+Verlustverrechnung|Steuerverprobung)\s+Zusatzbeleg", "report_date",
         r"Verlustverrechnung\s+vom:\s*(?P<date>"+DATE+r")"),
        ("hauptversammlungsmitteilung", r"Besondere\s+Umst.nde\s+zur\s+Hauptversammlung|Sie\s+k.nnen\s+an\s+der\s+Hauptversammlung\s+teilnehmen", "event_date",
         r"Tag\s+der\s+Hauptversammlung:\s*(?P<date>"+DATE+r")"),
    ),
    "baader.pdf": (
        ("ex_ante_kosteninformation", r"(?m)^[ \t]*" + BAADER_EX_ANTE_TITLE + r"(?=[ \t]*(?:\d{2}\.|$))", "document_date",
         r"(?m)^[ \t]*" + BAADER_EX_ANTE_TITLE + r"\s*(?P<date>" + DATE + r")(?:[ \t]*\|[ \t]*\d{2}:\d{2})?[ \t]*$"),
        ("zinsinformation",r"Zins.nderungsmitteilung","document_date",BAADER_DATE),
        ("hauptversammlung",r"die\s+Gesellschaft\s+hat\s+eine\s+Hauptversammlung\s+einberufen","event_date",r"Datum/Uhrzeit\s+der\s+HV:\s*(?P<date>"+DATE+r")"),
        ("agb_information",r".nderung\s+der\s+Sonderkonditionen\s+zum\s+Preis-\s*und\s+Leistungsverzeichnis","document_date",BAADER_DATE),
        ("kapitalmassnahme_information",r"Informationen\s+zum\s+Umtausch|(?m:^\s*Kundenmitteilung\s*$)","document_date",BAADER_DATE),
        ("servicebestaetigung",r"Hinterlegung\s+Ihres\s+W8-BEN\s+Formulars|Freischaltung\s+f.r\s+den\s+Handel\s+von\s+Kryptowerten","document_date",BAADER_DATE),
        ("wertpapier_avis", r"(?m)^\s*(?:Übernahme-/Abfindungsangebot|Übernahmeangebot(?:\s*-\s*Änderung\s+Angebotspreis)?|Fristverlängerung|Verlängerung\s+der\s+Angebotsfrist\s+zum\s+Übernahmeangebot)\s*$", "document_date",
         r"(?m)^[^\n]*?(?P<date>"+DATE+r")[ \t]*$"),
        ("rechnungsabschluss_information", r"Rechnungsabschluss:\s*[A-Z]{3}\b", "report_date",
         r"f.r\s+den\s+Zeitraum\s+(?P<start>"+DATE+r")\s+bis\s+(?P<date>"+DATE+r")"),
    ),
    "user.comdirect-ertraege": (
        ("fondsfusion_information",r"(?m)^\s*FUSION\s*$","document_date",r"Datum:\s*(?P<date>"+DATE+r")"),
        ("ausfuehrungsbestaetigung_information",r"Entsprechend\s+Ihrem\s+Auftrag\s+haben\s+wir\s+f.r\s+Sie\s+folgendes\s+Gesch.ft\s+ausgef.hrt","document_date",r"Quickborn,\s*den\s*(?P<date>\d{1,2}\.\s*(?:"+MONTHS+r")\s*\d{4})"),
        ("verwahrentgelt_information", r"Abrechnung\s+Verwahrentgelt\s+Xetra\s+Gold", "document_date",
         r"(?m)^[ \t]*(?P<date>"+DATE+r")[ \t]*$"),
    ),
    "user.deka-quartalsbericht": (
        ("depottagesauszug_information",r"Wertpapierabrechnung\s+Depot-Tagesauszug","report_date",r"Ertragstermin:\s*(?P<date>"+DATE+r")"),
        ("marktinformation",r"WAS\s+IST\s+F.R\s+DIE\s+GELDANLEGER|Halten\s+Sie\s+Ihr\s+Depot\s+in\s+Schwung","document_date",LETTER_DATE),
        ("kundeninformation",r"Haben\s+Sie\s+Ver.nderungen\s+beim\s+Login|Der\s+Wechsel\s+beim\s+Design|wir\s+informieren\s+Sie,\s*dass\s+mit\s+Wirkung|weitere\s+Informationen\s+zu\s+Ihrem\s+Jahresdepotauszug|unser\s+neues\s+Webangebot\s+auf\s+deka\.de","document_date",LETTER_DATE),
        ("vertragsbedingungen", r"(?m)^\s*Vertragsbedingungen\s*$", "document_date",
         r"Ausgestellt\s+am\s*:?\s*(?P<date>"+DATE+r")"),
        ("agb_information", r"Änderung\s+der\s+Allgemeinen\s+Gesch.ftsbedingungen|Neufassung\s+bzw\.\s*.nderung\s+der\s+Sonderbedingungen|Urteil\s+des\s+Bundesgerichtshofs", "effective_date",
         r"zum\s+(?P<date>\d{1,2}\.\s*(?:Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember)\s+\d{4})"),
    ),
    "renault.kontoauszug": (
        ("umsatzuebersicht",r"Filterparameter\s+\d+\s+Tage\s+Buchungsdatum","report_date",r"Stand:\s*(?P<date>"+DATE+r")"),
        ("steuerbescheinigung", r"(?m)^\s*(?:Jahres-?)?Steuerbescheinigung\s*$", "document_date",
         r"Erstellt\s+am:\s*(?P<date>"+DATE+r")"),
    ),
    "user.bank-of-scotland-kontoauszug": (
        ("festgeldanlage_information",r"Er.ffnung\s+Ihres\s+Festgeldkontos","document_date",r"Berlin\s*(?P<date>"+DATE+r")"),
        ("festgeldschliessung_information",r"Schlie.ung\s+Ihres\s+Festgeldkontos","document_date",r"Berlin\s*(?P<date>"+DATE+r")"),
        ("zinsinformation",r"Extra\s+Zinsen\s+f.r\s+extra\s+Geld|[\d,.]+\s*%\s*p\.\s*a\.\s+auf\s+Ihr\s+(?:gesamtes\s+Tagesgeldguthaben|Bestandsguthaben|Tagesgeld)|Teilnahmebest.tigung\s+Bonuszinsaktion|Zins.nderung|Ihr\s+Tagesgeldzins\s+steigt|Jetzt\s+noch\s+mehr\s+Tagesgeldzinsen|Mehr\s+Zinsen\s+f.r\s+neue\s+Einzahlungen|Bonuszinsen\s+f.r\s+Ihr\s+Tagesgeldkonto","document_date",r"Berlin\s*(?P<date>"+DATE+r")"),
        ("bereitstellungsmitteilung",r"Bereitstellung\s+(?:Jahreskontoauszug|Jahressteuerbescheinigung)","document_date",r"Berlin\s*(?P<date>"+DATE+r")"),
        ("steuerbescheinigung_information",r"(?m)^\s*Steuerbescheinigung\s*$","document_date",r"Erstellt\s+am\s*(?P<date>"+DATE+r")"),
        ("einlagensicherung_information",r"Informationen\s+zur\s+Einlagensicherung","document_date",r"Berlin\s*(?P<date>"+DATE+r")"),
        ("kundeninformation",r"Information\s+zur\s+Kirchensteuerregelung|Wichtige\s+Neuigkeiten\s+zu\s+Ihrem\s+Konto","document_date",r"Berlin\s*(?P<date>"+DATE+r")"),
    ),
    "user.pbb-direkt": (
        ("festgeldbestaetigung_information",r"Best.tigung\s+.ber\s+die\s+Anlage\s+eines\s+Festgeldes","document_date",r"Garching,\s*(?P<date>"+DATE+r")"),
    ),
}
# Steuerbescheinigungen mit Jahressummen in Zeilenlage: Bankkennung und belegte Kundennummer (Bescheinigung gilt für alle
# Konten des Kunden, keine Depot-/Kontonummer gedruckt).
CERTIFICATE_BANKS = {
    ("renault.kontoauszug", "steuerbescheinigung"): ("renault", r"Kundennummer:\s*(\d{5,})\b"),
    ("user.bank-of-scotland-kontoauszug", "steuerbescheinigung_information"): ("bank_of_scotland", r"Kunden?nummer:?\s*(\d{5,})\b"),
}
BANKS = {"fnz.finvesto": r"FNZ\s*Bank|European\s*Bank\s*for\s*Financial\s*Services|\bebase\b",
         "user.ing-wertpapiere": r"ING-DiBa|ing\.de", "baader.pdf": r"Baader\s+Bank",
         "user.comdirect-ertraege": r"\bcomdirect\b", "user.deka-quartalsbericht": r"Deka\s*Bank|\bdeka\.de\b",
         "renault.kontoauszug": r"Renault\s+Bank\s+direkt",
         "user.bank-of-scotland-kontoauszug":r"Bank\s+of\s+Scotland",
         "user.pbb-direkt":r"pbb\s*direkt|Deutsche\s+Pfandbriefbank"}


def _information_date(value):
    months = ("januar","februar","märz","april","mai","juni","juli","august","september","oktober","november","dezember")
    match = re.fullmatch(r"(\d{1,2})\.\s*([A-Za-zä]+)\s*(\d{4})",value,re.I)
    if match:
        month = months.index(match.group(2).casefold()) + 1
        return datetime(int(match.group(3)),month,int(match.group(1))).date()
    return datetime.strptime(re.sub(r"\s","",value),"%d.%m.%Y").date()


def detect_information(document, metadata, excluded=()):
    if not re.search(BANKS[metadata.plugin_id], document.text, re.I):
        return ()
    for handler, title, _, _ in RULES[metadata.plugin_id]:
        if handler not in excluded and re.search(title, document.pages[0].text, re.I):
            label = next(item.document_type for item in metadata.handlers if item.handler_id == handler)
            return (Detection(metadata.plugin_id, metadata.version, handler, label, Decimal("0.98"),
                              "Bank und genauer Informationsbelegtitel erkannt"),)
    return ()


def is_information(metadata, handler):
    return any(rule[0] == handler for rule in RULES.get(metadata.plugin_id, ()))


def parse_information(document, detection, metadata):
    rule = next(rule for rule in RULES[metadata.plugin_id] if rule[0] == detection.handler_id)
    _, title_pattern, role, date_pattern = rule
    evidence, attributes, events, issues = [], {}, (), []

    def record(field, page, excerpt):
        identity = stable_id("evidence", document.document_id, page.number, field, excerpt)
        if any(item.evidence_id == identity for item in evidence):
            return identity
        evidence.append(Evidence(identity, document.document_id, page.number, field, excerpt, f"page:{page.number}",
                                 document.source_hash, metadata.plugin_id, detection.handler_id, metadata.version))
        return identity

    page = document.pages[0]
    title = re.search(title_pattern, page.text, re.I)
    title_id = record("document_type", page, title.group(0))
    date_text = page.text[:title.start()] if detection.handler_id == "wertpapier_avis" else page.text
    if metadata.plugin_id == "fnz.finvesto" and role == "document_date":
        greeting = re.search(r"Sehr\s+geehrt|Guten\s+Tag",date_text,re.I)
        if greeting:
            date_text = date_text[:greeting.start()]
    matches = list(re.finditer(date_pattern, date_text, re.I))
    if not matches:
        # Gedruckter Briefmonat belegt ein Jahr, ohne einen Tag zu erfinden.
        header = "\n".join(date_text.splitlines()[:30])
        matches = list(re.finditer(r"(?im)^[ \t]*(?:Im\s+)?(?P<date>(?:"+MONTHS+r")\s+(?:19|20|21)\d{2})[ \t]*$",header))
        if matches:
            role = "document_year"
    dates = {}
    for match in matches:
        try:
            value = int(re.search(r"\d{4}$",match.group("date")).group(0)) if role == "document_year" else _information_date(match.group("date"))
            if match.groupdict().get("start"):
                start = datetime.strptime(match.group("start"), "%d.%m.%Y").date()
                if start > value or (role == "tax_year" and start.year != value.year):
                    continue
        except ValueError:
            continue
        dates.setdefault(value, match)
    if len(dates) == 1:
        value, match = next(iter(dates.items()))
        if role == "report_date" and match.groupdict().get("start"):
            record("period", page, match.group(0))
            date_id = record(role, page, match.group("date"))
        else:
            date_id = record(role, page, match.group(0))
        if role == "event_date":
            attributes["meeting_date"] = value.isoformat()
            events = (FinancialEvent(stable_id("event", document.document_id, "meeting"), document.document_id,
                                    "MEETING_INFORMATION", event_date=value, event_date_evidence_ids=(date_id,),
                                    evidence_ids=(title_id,date_id)),)
        elif role == "effective_date":
            attributes[role] = FieldValue.from_pdf(value,page.number,date_id)
        elif role == "document_year":
            attributes[role] = str(value)
        elif role == "document_date" and not re.fullmatch(DATE,match.group("date")):
            attributes[role] = FieldValue.from_pdf(value,page.number,date_id)
        else:
            attributes[role] = str(value.year) if role == "tax_year" else value.isoformat()
    else:
        issues.append(Issue(stable_id("issue", document.document_id, "information-date"), "INFORMATION_DATE_UNCLEAR",
                            IssueSeverity.WARNING, "Kein eindeutiges belegtes Datum oder Berichtsjahr; bitte prüfen.", title_id))
    if detection.handler_id in {"steuerbescheinigung", "steuerbescheinigung_information"}:
        year_matches = list(re.finditer(r"f.r\s+das\s+Kalenderjahr\s+((?:19|20|21)\d{2})\b",page.text,re.I))
        years = {match.group(1) for match in year_matches}
        if len(years) == 1:
            attributes["tax_year"] = next(iter(years))
            record("tax_year",page,year_matches[0].group(0))
        elif len(years) > 1:
            issues.append(Issue(stable_id("issue",document.document_id,"tax-year"),"INFORMATION_TAX_YEAR_UNCLEAR",
                                IssueSeverity.WARNING,"Mehrere Kalenderjahre; Steuerjahr bitte prüfen.",title_id))
    annual = ()
    if (metadata.plugin_id, detection.handler_id) in CERTIFICATE_BANKS:
        # Renault ab 2020 / Bank of Scotland: Jahressummen nur aus eindeutiger Zeilenlage (Spaltenlage → keine Werte).
        from .tax_certificate_lines import certificate_statement
        bank_id, number_pattern = CERTIFICATE_BANKS[(metadata.plugin_id, detection.handler_id)]
        numbers = {match.group(1) for match in re.finditer(number_pattern, page.text)}
        customer = MissingValue.UNKNOWN
        if len(numbers) == 1:
            customer = next(iter(numbers))
            record("customer_number", page, re.search(number_pattern, page.text).group(0))
        statement = certificate_statement(document, page, bank_id, customer, record)
        annual = (statement,) if statement else ()
        if not annual:
            issues.append(Issue(stable_id("issue", document.document_id, "certificate-layout"), "TAX_CERTIFICATE_LAYOUT_UNSUPPORTED",
                                IssueSeverity.WARNING, "Steuerbescheinigung zugeordnet; Beträge stehen nicht eindeutig bei ihren "
                                "Bezeichnungen (z. B. Spaltenlage), keine Jahressummen übernommen.", title_id))
    handler = next(item for item in metadata.handlers if item.handler_id == detection.handler_id)
    if handler.readiness == "PARTIAL" and not annual:
        issues.append(Issue(stable_id("issue", document.document_id, "information-only"), "INFORMATION_VALUES_NOT_PARSED",
                            IssueSeverity.WARNING, "Informationsbeleg zugeordnet; Beträge, Jahressummen und Buchungswirkung werden noch nicht ausgewertet.", title_id))
    return ParsedDocument(stable_id("result", document.document_id, metadata.version), document.document_id,
                          metadata.plugin_id, metadata.version, detection.handler_id, attributes=attributes,
                          events=events, evidence=tuple(evidence), issues=tuple(issues), annual_tax_statements=annual)
