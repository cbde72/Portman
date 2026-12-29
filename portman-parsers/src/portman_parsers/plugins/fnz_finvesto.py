"""Unabhängiger Parser für FNZ-/finvesto-Umsatzabrechnungen und Depotauszüge."""

from datetime import datetime
from decimal import Decimal
import json
import re

from portman_parsers.api import (
    AnnualTaxStatement, AnnualTaxValue, Account, AccountBalance, AccountType, CashMovement, CashMovementType, CashSettlementRoute, CashStatus, Depot, DepotPosition, DepotSnapshot,
    DepotType, Detection, Evidence, ExchangeRate, FeeEffect, FeeEvent, FieldValue, FinancialEvent,
    Issue, IssueNature, IssueSeverity, LossOffsetPot, LossOffsetPotState, LossOffsetSource, LossOffsetStatement, MissingValue,
    ParsedDocument, PdfDocument,
    ReviewStatus, SecurityMovement, SecurityTrade, SnapshotCompleteness, TaxComponent, TaxEvent,
)
from portman_parsers.registry.allowlist import APPROVED_PLUGINS
from portman_parsers.utilities import stable_id

DATE = r"\d{2}\.\d{2}\.\d{4}"
NUM = r"\d[\d.]*(?:,\d+)?"
MONEY = r"\d[\d.]*,\d{2}"
BANK = re.compile(r"FNZ\s*Bank|European\s*Bank\s*for\s*Financial\s*Services|\bebase\b", re.I)
TURNOVER = re.compile(r"Umsatzabrechnung\s+f.r\s+Ihr\s+finvesto\s+Depot", re.I)
STATEMENT = re.compile(r"Depotauszug\s+f.r\s+Ihr\s+finvesto\s+Depot", re.I)
DEPOT_NO = re.compile(r"Depot-Nr\.\s*(\d+)", re.I)
REFERENCE = re.compile(r"Ref\.\s*Nr\.\s*(?P<ref>\d+/\d+)\s*,?\s*Buchungsdatum\s*(?P<date>" + DATE + r")", re.I)
COURSE_DATE = re.compile(r"Kursdatum\s*(?P<date>" + DATE + r")", re.I)
# 4.80: Anteilsverkauf zur Entgeltbelastung (Kopf über mehrere Zeilen) und Fondsliquidation („Verkauf Gesamtbestand“).
MARKER = re.compile(
    r"(?P<dividend>Fondsertrag\s*\(Aussch.ttung\).*?Depotposition\s*\d+\.\d+)"
    r"|(?P<reinvest>Wiederanlage\s+Fondsertrag\s*" + MONEY + r"\s*[A-Z]{3}.*?Depotposition\s*\d+\.\d+)"
    r"|(?P<fee_sale>Entgeltbelastung\s+Verkauf\s*" + MONEY + r"\s*[A-Z]{3}\s+mit\s+Kursdatum\s+" + DATE
    + r"\s+aus\s+Depotposition\s*\d+\.\d+)"
    # 4.81: Anteilsverkauf zur Belastung der Steuer auf die Vorabpauschale.
    r"|(?P<advance_sale>Verkauf\s+wegen\s+Vorabpauschale\s*" + MONEY + r"\s*[A-Z]{3}\s+mit\s+Kursdatum\s+" + DATE
    + r"\s+aus\s+Depotposition\s*\d+\.\d+)"
    r"|(?P<buy>Kauf\s*" + MONEY + r"\s*[A-Z]{3}.*?Depotposition\s*\d+\.\d+)"
    r"|(?P<sell>(?:Fondsliquidation\s+)?Verkauf\s*(?:" + MONEY + r"\s*[A-Z]{3}|Gesamtbestand).*?Depotposition\s*\d+\.\d+)", re.I)
# 4.80: Abgänge (Verkauf, Entgeltbelastung) stehen mit negativer Anteilszahl in der Wertpapierzeile.
TRADE_ROW = re.compile(r"(?m)^\s*(?P<isin>[A-Z]{2}[A-Z0-9]{9}\d)\s+(?P<qty>-?" + NUM + r")\s+"
                       r"(?P<price>" + NUM + r")\s+(?P<price_currency>[A-Z]{3})(?:\s+(?P<fx>" + NUM + r"))?\s+"
                       r"(?P<amount>" + MONEY + r")\s+(?P<currency>[A-Z]{3})\s*$")
# 4.34: Entgelttabelle „Entgelte | Betrag | offene Forderung | belasteter Betrag“; ältere Belege nur mit Betrag.
FEE = re.compile(r"(?:ETF-)?Transaktionsentgelt\s+(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})"
                 r"(?:[ \t]+(?P<open>" + MONEY + r")\s*(?P<open_currency>[A-Z]{3})[ \t]+(?P<charged>" + MONEY + r")\s*(?P<charged_currency>[A-Z]{3}))?", re.I)
PAYMENT = re.compile(r"Zahlungsbetrag(?P<transfer>\s*aus\s+.berweisung)?\s*(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
# 4.80: Verkaufserlös mit Zahlungsweg „Abwicklung über IBAN | Institut | Zahlungsbetrag“ (Fondsliquidation im Depotauszug).
PAYMENT_IBAN = re.compile(r"Abwicklung\s+.ber\s+IBAN\s+Institut\s+Zahlungsbetrag\s+(?P<iban>[A-Z]{2}\d{2}[A-Z0-9]{10,30})\s+"
                          r"[^\n]*?\s(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
# 4.80: Summe der durch den Anteilsverkauf beglichenen Entgelte.
FEE_SALE_CHARGE = re.compile(r"Belastete\s+Entgelte\s+abzgl\.\s*Entgelte\s+Summe\s+(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
# 4.81: Aus dem Verkaufserlös einbehaltene Steuer auf die Vorabpauschale („Zahlungsbetrag Verkauf | abzgl. Steuereinbehalt“).
ADVANCE_TAX_WITHHELD = re.compile(r"abzgl\.\s*Steuereinbehalt\s*(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
VL_CONTRACT_FEE = re.compile(r"VL-Vertragsentgelt", re.I)
REINVEST_TO = re.compile(r"Wiederanlage\s+des\s+Zahlungsbetrags\s+erfolgt\s+in\s+Depotposition\s*[\d.]+\s+mit\s+Ref\.\s*Nr\.\s*(?P<ref>\d+/\d+)", re.I)
REINVEST_FROM = re.compile(r"Wiederanlage\s+Fondsertrag\s+erfolgt\s+aus\s+Depotposition\s*[\d.]+\s+mit\s+Ref\.\s*Nr\.\s*(?P<ref>\d+/\d+)", re.I)
VL = re.compile(r"verm.gens\s*wirksame\s+Leistungen", re.I)
FX_MARGIN = re.compile(r"gezahlte\s+Devisenkursmarge\s+(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})\s+bei\s+einem\s+Mittelkurs\s+von\s+"
                       r"(?P<rate>" + NUM + r")\s*[A-Z]{3}/[A-Z]{3}\s*\(im\s+Devisenkurs\s+enthalten\)", re.I)
# 4.34: Kontoauszug „finvesto Konto flex“ (Verrechnungskonto für Verkaufserlöse).
ACCOUNT_STATEMENT = re.compile(r"Kontoauszug\s+f.r\s+Ihr\s+finvesto\s+Konto\s+flex", re.I)
ACCOUNT_IBAN = re.compile(r"IBAN:\s*(?P<iban>DE\d{2}(?:\s*\d{4}){4}\s*\d{2})(?!\s*\d)")
BALANCE_AMOUNT = r"-?\d[\d.]*\s*,\s*\d{2}"
BALANCE_OLD = re.compile(r"Kontostand\s+alt:\s*(?P<date>" + DATE + r")\s+(?P<amount>" + BALANCE_AMOUNT + r")\s*(?P<currency>[A-Z]{3})", re.I)
BALANCE_NEW = re.compile(r"Kontostand\s+neu:\s*(?P<date>" + DATE + r")\s+(?P<amount>" + BALANCE_AMOUNT + r")\s*(?P<currency>[A-Z]{3})", re.I)
BOOKING_HEADER = re.compile(r"Buchungstag\s+Belegnummer\s+Valuta\s+Buchungstext/Zahlungsinformation\s+Betrag\s+W.hrung", re.I)
TAX = re.compile(r"abzgl\.\s*Steuern\s*(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
TAX_COMPONENTS = re.compile(
    r"Kapitalertragsteuer\s+Solidarit.tszuschlag\s+Kirchensteuer\s+Devisenkurs\s+abzgl\.\s*Steuern\s+"
    r"(?P<capital>" + MONEY + r")\s*EUR\s+(?P<solidarity>" + MONEY + r")\s*EUR\s+"
    r"(?P<church>" + MONEY + r")\s*EUR\s+(?P<fx>" + NUM + r")\s+"
    r"(?P<total>" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
# 4.80: Steuertabelle eines EUR-Verkaufs ohne Spalte „Devisenkurs“.
TAX_COMPONENTS_EUR = re.compile(
    r"Kapitalertragsteuer\s+Solidarit.tszuschlag\s+Kirchensteuer\s+abzgl\.\s*Steuern\s+"
    r"(?P<capital>" + MONEY + r")\s*EUR\s+(?P<solidarity>" + MONEY + r")\s*EUR\s+"
    r"(?P<church>" + MONEY + r")\s*EUR\s+(?P<total>" + MONEY + r")\s*(?P<currency>EUR)", re.I)
POSITION_HEADER = re.compile(r"Bestand\s+(?:der\s+)?Depotpositionen", re.I)
POSITION_ROW = re.compile(r"(?m)^\s*(?P<sub>\d{2})\s+(?P<isin>[A-Z]{2}[A-Z0-9]{9}\d)\s+"
                          r"(?P<qty>" + NUM + r")\s+(?P<price>" + NUM + r")\s+(?P<price_currency>[A-Z]{3})\s+"
                          r"(?P<date>" + DATE + r")\s+(?P<fx>" + NUM + r")\s+(?P<value>" + MONEY + r")\s+EUR\s*$")
POSITION_ROW_VERTICAL = re.compile(
    r"(?m)^\s*(?P<sub>\d{2})\s*\n\s*(?P<isin>[A-Z]{2}[A-Z0-9]{9}\d)\s*\n\s*"
    r"(?P<qty_int>\d[\d.]*)\s*\n\s*,(?P<qty_dec>\d+)\s*\n\s*"
    r"(?P<price_int>\d[\d.]*)\s*\n\s*,(?P<price_dec>\d+)\s+(?P<price_currency>[A-Z]{3})\s*\n\s*"
    r"(?P<date>" + DATE + r")\s*\n\s*(?P<fx_int>\d[\d.]*)\s*\n\s*,(?P<fx_dec>\d+)\s*\n\s*"
    r"(?P<value_int>\d[\d.]*)\s*\n\s*,(?P<value_dec>\d+)\s+EUR\s*$")
TOTAL = re.compile(r"Depotgesamtwert\s*(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
REPORT_AS_OF = re.compile(r"(?im)^\s*(?:Depotauszug\s+(?:per|zum|vom)|Depotbestand\s+(?:per|zum)|Stichtag\s*:?)\s*(?P<date>" + DATE + r")\s*$")
# 4.64: Quartalsdepotauszüge (ebase/FNZ) nennen nur den Berichtszeitraum; Stichtag ist das Bis-Datum.
# \s+ deckt auch die wortweise zerlegte Textlage (2026) ab.
SECTION_END = re.compile(r"F.r\s+die\s+im\s+Depot\s+verbuchten|Depotauszug-Nr\.", re.I)
# VL-Sperrhinweis im Bestandsabschnitt: keine Position, keine eigene Menge.
VL_LOCK = re.compile(r"Bis\s+" + DATE + r"\s+sind\s+" + NUM + r"\s+Anteile\s+gem..\s+Verm.gensbildungsgesetz\s+gesperrt\.?", re.I)
REPORT_PERIOD = re.compile(r"f.r\s+den\s+Zeitraum\s+vom\s+(?P<start>" + DATE + r")\s+bis\s+(?P<date>" + DATE + r")", re.I)
POSITION_LIKE = re.compile(r"(?m)^\s*\d{2}\b[^\n]*")
FNZ_TAX_YEAR = re.compile(
    r"(?:Steuerbescheinigung\s+(?:für\s+(?:das\s+)?Kalenderjahr\s+)?|Kalenderjahr\s+|"
    r"Erträgnisaufstellung\s+für\s+den\s+Zeitraum\s+\d{2}\.\d{2}\.\d{4}\s*-\s*\d{2}\.\d{2}\.)(?P<year>20\d{2})", re.I)
FNZ_ADVANCE_POSITION = re.compile(
    r"Vorabpauschale\s+in\s+Depotposition\s+(?P<position>[\d.]+)\s*\n\s*"
    r"(?P<isin>[A-Z]{2}[A-Z0-9]{9}\d)\s*-\s*(?P<name>[^\n]+)", re.I)
FNZ_ADVANCE_AMOUNT = re.compile(r"(?:(?P<amount_before>" + MONEY + r")\s*Vorabpauschale\b|"
                                r"Vorabpauschale\s+(?P<amount_after>" + MONEY + r"))", re.I)

# FNZ F1 (11. Dezember 2026): Freistellungsstand am Ende der Umsatzabrechnung (vorangestellte Fußnotenziffer möglich).
FNZ_ORDER = re.compile(r"Ihr\s+Freistellungsauftrag\s+in\s+H.he\s+von\s+(?P<amount>" + MONEY + r")\s*EUR\s+ist\s+vorgemerkt", re.I)
FNZ_REMAINING = re.compile(r"Sie\s+haben\s+einen\s+verbleibenden\s+Freistellungsbetrag\s+in\s+H.he\s+von\s+(?P<amount>" + MONEY + r")\s*EUR", re.I)
# FNZ F2: Tabelle „Freistellungsgründe | Gesamt | Inanspruchnahme / Verrechnung | Verfügbar“ der Erträgnisaufstellung.
FNZ_EXEMPTION_TABLE = re.compile(r"Freistellungsgr.nde\s+Gesamt", re.I)
FNZ_EXEMPTION_ROW = re.compile(
    r"(?m)^[ \t]*(?P<label>Verlusttopf\s+Aktien|Verlusttopf\s+Sonstige|Sparerpauschbetrag|Ausl.ndische\s+Quellensteuer)"
    r"[ \t]+Zeile[^\n]*?[ \t](?P<total>-?" + MONEY + r")[ \t]+(?P<used>-?" + MONEY + r")[ \t]+(?P<available>-?" + MONEY + r")[ \t]*$", re.I)
FNZ_EXEMPTION_POTS = (("verlusttopf aktien", LossOffsetPot.STOCK_LOSSES), ("verlusttopf sonstige", LossOffsetPot.OTHER_LOSSES),
                      ("sparerpauschbetrag", LossOffsetPot.EXEMPTION_REMAINING), ("quellensteuer", LossOffsetPot.FOREIGN_TAX))
FNZ_PERIOD = re.compile(r"Erträgnisaufstellung\s+für\s+den\s+Zeitraum\s+(?P<start>" + DATE + r")\s*-\s*(?P<end>" + DATE + r")", re.I)
# FNZ F2: Beginn des Abschnitts einer Depotposition in der Erträgnisaufstellung.
FNZ_POSITION_START = re.compile(r"\bin\s+Depotposition\s+[\d.]+", re.I)
ITEMIZED_TITLE = "Aufstellung der steuerrelevanten Umsätze"
FNZ_BOOKING_DATE = re.compile(r"Buchungsdatum\s+(?P<date>" + DATE + r")", re.I)

# FNZ F3 (11. Dezember 2026): Jahressteuerbescheinigung („Steuerbescheinigung JJJJ … folgende Angaben bescheinigt“).
FNZ_CERTIFICATE_TITLE = re.compile(r"Steuerbescheinigung\s+20\d{2}", re.I)
FNZ_CERTIFICATE = re.compile(r"für\s+das\s+Kalenderjahr\s+(?P<year>20\d{2})(?P<rest>[^\n]*)\n(?:[^\n]*\n){0,2}?[^\n]*folgende\s+Angaben\s+bescheinigt", re.I)
FNZ_CERTIFICATE_DEPOT = re.compile(r"Depot-/Konto-Nr:?\s*(\d{6,})", re.I)
# Nur Zeilen „Zeile n [oder m] Bezeichnung … Betrag“ (Betrag am Zeilenende); jede Bezeichnung genau einmal.
FNZ_CERTIFICATE_LINES = (
    ("income_after_loss_offset", r"Höhe\s+der\s+Kapitalerträge", "Höhe der Kapitalerträge"),
    ("stock_gains_reported", r"davon:\s+Gewinn\s+aus\s+Aktienveräußerungen", "davon: Gewinn aus Aktienveräußerungen"),
    ("exemption_used", r"Höhe\s+des\s+in\s+Anspruch\s+genommenen\s+Sparer-Pauschbetrages",
     "Höhe des in Anspruch genommenen Sparer-Pauschbetrages"),
    ("capital_gains_tax", r"Kapitalertragsteuer", "Kapitalertragsteuer"),
    ("solidarity_surcharge", r"Solidaritätszuschlag", "Solidaritätszuschlag"),
    ("church_tax", r"Kirchensteuer", "Kirchensteuer"),
    ("credited_foreign_tax", r"Summe\s+der\s+angerechneten\s+ausländischen\s+Steuer", "Summe der angerechneten ausländischen Steuer"),
)
# Parser 0.62.0 (12. Dezember 2026): Wort-für-Wort-Textlage der Bescheinigung 2025 – „Zeile n [oder m]“, Euro-Teil und
# „,Cent“ je auf eigener Zeile, danach die Bezeichnung Wort für Wort bis zur nächsten „Zeile“.
FNZ_CERTIFICATE_WORD_ROW = re.compile(
    r"(?m)^[ \t]*Zeile[ \t]+(?P<line>\d+)(?:[ \t]+oder[ \t]+\d+)?[ \t]*\n[ \t]*(?P<euro>-?\d{1,3}(?:\.\d{3})*)[ \t]*\n"
    r"[ \t]*(?P<cent>,\d{2})[ \t]*$")
FNZ_CERTIFICATE_NEXT_ROW = re.compile(r"(?m)^[ \t]*Zeile\b")
FNZ_CERTIFICATE_PERIOD = re.compile(r"Zeitraum\s+(?:vom\s+)?(?P<start>" + DATE + r")\s*(?:-|bis)\s*(?P<end>" + DATE + r")", re.I)


def _number(value: str) -> Decimal:
    return Decimal(value.replace(".", "").replace(",", "."))


def _text(value: Decimal) -> str:
    return format(value, "f").replace(".", ",")


def _date(value: str):
    return datetime.strptime(value, "%d.%m.%Y").date()


class FnzFinvestoParseError(ValueError):
    pass


class FnzFinvestoPlugin:
    metadata = next(item for item in APPROVED_PLUGINS if item.plugin_id == "fnz.finvesto")

    def detect(self, document: PdfDocument) -> tuple[Detection, ...]:
        from .document_information import detect_information
        itemized = (BANK.search(document.text) and FNZ_PERIOD.search(document.text)
                    and ITEMIZED_TITLE in document.text and FNZ_EXEMPTION_TABLE.search(document.text))
        excluded = ("ertraegnisaufstellung_information",) if FNZ_ADVANCE_POSITION.search(document.text) or itemized else ()
        information = detect_information(document, self.metadata, excluded)
        if information:
            return information
        if BANK.search(document.text) and ACCOUNT_STATEMENT.search(document.text) and ACCOUNT_IBAN.search(document.text):
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "kontoauszug")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "kontoauszug", label,
                              Decimal("0.99"), "finvesto-Konto-flex-Titel und IBAN erkannt"),)
        if BANK.search(document.text) and FNZ_CERTIFICATE_TITLE.search(document.text) and FNZ_CERTIFICATE.search(document.text):
            handler = "steuerbescheinigung"
        elif BANK.search(document.text) and FNZ_TAX_YEAR.search(document.text) and FNZ_ADVANCE_POSITION.search(document.text):
            handler = "vorabpauschale"
        elif itemized:
            # 0.70.0: Erträgnisaufstellung mit „Aufstellung der steuerrelevanten Umsätze“ ohne Vorabpauschale.
            handler = "ertraegnisaufstellung"
        elif not BANK.search(document.text) or not DEPOT_NO.search(document.text):
            return ()
        else:
            handler = "umsatzabrechnung" if TURNOVER.search(document.text) else "depotauszug" if STATEMENT.search(document.text) else None
        if not handler:
            return ()
        label = next(item.document_type for item in self.metadata.handlers if item.handler_id == handler)
        return (Detection(self.metadata.plugin_id, self.metadata.version, handler, label,
                          Decimal("0.99"), "FNZ-/finvesto-Titel und Depotnummer erkannt"),)

    def parse(self, document: PdfDocument, detection: Detection) -> ParsedDocument:
        from .document_information import is_information, parse_information
        if is_information(self.metadata, detection.handler_id):
            return parse_information(document, detection, self.metadata)
        depot_match = DEPOT_NO.search(document.text)
        if not depot_match and detection.handler_id not in {"kontoauszug", "vorabpauschale", "steuerbescheinigung", "ertraegnisaufstellung"}:
            raise FnzFinvestoParseError("FNZ-Depotnummer fehlt")
        evidence: list[Evidence] = []
        evidence_pages: dict[str, int] = {}

        page_offsets = []
        offset = 0
        for page_item in document.pages:
            page_offsets.append((offset, offset + len(page_item.text), page_item))
            offset += len(page_item.text) + 1

        def ev(field: str, excerpt: str, source_offset: int | None = None) -> str:
            source = next((page_item for start, end, page_item in page_offsets
                           if source_offset is not None and start <= source_offset <= end), None)
            page = source.number if source else next((p.number for p in document.pages if excerpt in p.text), None)
            if page is None:
                raise FnzFinvestoParseError("FNZ-Evidence ist auf keiner PDF-Seite vorhanden: " + field)
            if excerpt not in next(p.text for p in document.pages if p.number == page):
                raise FnzFinvestoParseError("FNZ-Evidence ist nicht auf der angegebenen PDF-Seite vorhanden: " + field)
            identity = stable_id("evidence", document.document_id, page, field, excerpt)
            if identity not in evidence_pages:
                evidence.append(Evidence(identity, document.document_id, page, field, excerpt,
                                         f"page:{page}", document.source_hash, self.metadata.plugin_id,
                                         detection.handler_id, self.metadata.version))
                evidence_pages[identity] = page
            return identity

        bank_ev = ev("bank", BANK.search(document.text).group(0))
        field = lambda value, evidence_id: FieldValue.from_pdf(value, evidence_pages[evidence_id], evidence_id,
                                                                review_status=ReviewStatus.UNREVIEWED)
        if detection.handler_id == "kontoauszug":
            accounts, balances, account_events = self._account_statement(document, ev, field, bank_ev)
            return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                                  document.document_id, self.metadata.plugin_id, self.metadata.version,
                                  detection.handler_id, events=account_events, evidence=tuple(evidence), accounts=accounts,
                                  account_balances=balances)
        if detection.handler_id == "vorabpauschale":
            return self._advance_tax_certificate(document, detection, ev, field, evidence)
        if detection.handler_id == "steuerbescheinigung":
            return self._annual_certificate(document, detection, ev, evidence)
        if detection.handler_id == "ertraegnisaufstellung":
            return self._income_statement(document, detection, ev, field, evidence)
        depot_no = depot_match.group(1)
        depot_ev = ev("depot_number", depot_match.group(0))
        depot_id = stable_id("depot", "fnz", depot_no)
        depot = Depot(depot_id, bank_name=field("FNZ Bank", bank_ev),
                      depot_number=field(depot_no, depot_ev), base_currency=field("EUR", depot_ev),
                      depot_type=FieldValue.manual(DepotType.WERTPAPIER))
        snapshot, snapshot_issues = None, ()
        if detection.handler_id == "depotauszug":
            as_of_match = REPORT_AS_OF.search(document.text) or REPORT_PERIOD.search(document.text)
            if as_of_match is None:
                issue_ev = ev("depot_date_missing", DEPOT_NO.search(document.text).group(0),
                              DEPOT_NO.search(document.text).start())
                snapshot_issues = (Issue(stable_id("issue", document.document_id, "as-of-missing"),
                                         "FNZ_DEPOT_AS_OF_MISSING", IssueSeverity.ERROR,
                                         "FNZ-Depotauszug enthält keinen belegten Depotstichtag; kein Bestand übernommen.",
                                         evidence_id=issue_ev, nature=IssueNature.MISSING_INFORMATION),)
            else:
                date_ev = ev("snapshot_date", as_of_match.group(0).strip(), as_of_match.start())
                snapshot, snapshot_issues = self._snapshot(document, depot_id, _date(as_of_match.group("date")),
                                                           date_ev, ev, field)
        loss_offsets, attributes = (), {}
        if detection.handler_id == "umsatzabrechnung":
            events, event_issues = self._transactions(document, depot_id, ev)
            loss_offsets, attributes = self._exemption_notice(document, depot_no, ev)
        else:
            events, event_issues = self._statement_transactions(document, depot_id, ev)
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, events=events, evidence=tuple(evidence),
                              issues=(*snapshot_issues, *event_issues), depots=(depot,),
                              depot_snapshots=(snapshot,) if snapshot else (), loss_offsets=loss_offsets,
                              attributes=attributes)

    def _exemption_notice(self, document, depot_no, ev):
        """FNZ F1: „Ihr Freistellungsauftrag in Höhe von … ist vorgemerkt“ und „verbleibender Freistellungsbetrag …“ als
        Bankstand nach den Umsätzen dieser Abrechnung (Sparer-Pauschbetrag „nach“; „vor“ bleibt unbekannt). Stichtag ist das
        späteste Buchungsdatum; liegen die Buchungen in verschiedenen Jahren oder fehlt eine Zeile, wird nichts geliefert.
        Den Verbrauch je Umsatz leitet der Parser nicht ab."""
        text = document.text
        orders, remaining = list(FNZ_ORDER.finditer(text)), list(FNZ_REMAINING.finditer(text))
        dates = {_date(match.group("date")) for match in REFERENCE.finditer(text)}
        if len(orders) != 1 or len(remaining) != 1 or not dates or len({item.year for item in dates}) != 1:
            return (), {}
        order_ev = ev("exemption_order", orders[0].group(0), orders[0].start())
        remaining_ev = ev("loss_offset_pot_state", remaining[0].group(0), remaining[0].start())
        as_of = max(dates)
        statement = LossOffsetStatement(
            stable_id("loss-offset", "fnz", document.document_id), document.document_id, "fnz", LossOffsetSource.TAX_NOTICE_STATE,
            as_of.year, as_of, depot_number=depot_no,
            pots=(LossOffsetPotState(LossOffsetPot.EXEMPTION_REMAINING, MissingValue.UNKNOWN, _number(remaining[0].group("amount")),
                                     (remaining_ev,)),),
            evidence_ids=(order_ev, remaining_ev))
        return (statement,), {"exemption_order_amount": orders[0].group("amount")}

    def _annual_certificate(self, document, detection, ev, evidence):
        """FNZ F3: Jahressteuerbescheinigung als Jahressummen laut Bank (nur angezeigt und abgeglichen, nie gebucht).
        Werte aus Zeilen „Zeile n Bezeichnung … Betrag“, sonst aus der Wort-für-Wort-Textlage (0.62.0); bleibt beides leer,
        nur ein Hinweis."""
        text = document.text
        header = FNZ_CERTIFICATE.search(text)
        year = int(header.group("year"))
        header_ev = ev("tax_year", header.group(0), header.start())
        depot = FNZ_CERTIFICATE_DEPOT.search(text)
        depot_number = depot.group(1) if depot else MissingValue.UNKNOWN
        depot_ev = (ev("depot_number", depot.group(0), depot.start()),) if depot else ()
        block = text[header.end():]
        values = []
        for key, label, label_text in FNZ_CERTIFICATE_LINES:
            rows = list(re.finditer(r"(?m)^[ \t]*Zeile[ \t]+(?P<line>\d+)(?:[ \t]+oder[ \t]+\d+)?[ \t]+" + label
                                    + r"\b[^\n]*?[ \t](?P<amount>-?" + MONEY + r")[ \t]*$", block))
            if len(rows) != 1:
                continue
            row = rows[0]
            row_ev = ev("annual_" + key, row.group(0).strip(), header.end() + row.start())
            amount = _number(row.group("amount").lstrip("-"))
            values.append(AnnualTaxValue(key, -amount if row.group("amount").startswith("-") else amount,
                                         label_text, int(row.group("line")), (row_ev,)))
        if not values:
            values = self._annual_certificate_words(block, header.end(), ev)
        issues = []
        statements = ()
        # Angekreuzter Teilzeitraum (Daten hinter „für den Zeitraum“) statt Kalenderjahr; ohne Daten das Kalenderjahr.
        period = FNZ_CERTIFICATE_PERIOD.search(header.group(0))
        start, end = ((_date(period.group("start")), _date(period.group("end"))) if period
                      else (datetime(year, 1, 1).date(), datetime(year, 12, 31).date()))
        if values:
            statements = (AnnualTaxStatement(stable_id("annual-tax", "fnz", document.document_id, year), document.document_id,
                                             "fnz", year, start, end,
                                             tuple(values), depot_number=depot_number,
                                             evidence_ids=(header_ev, *depot_ev,
                                                           *(eid for value in values for eid in value.evidence_ids))),)
        else:
            issues.append(Issue(stable_id("issue", document.document_id, "annual-certificate-layout"),
                                "FNZ_STEUERBESCHEINIGUNG_TEXTLAGE", IssueSeverity.WARNING,
                                "FNZ-Steuerbescheinigung: Beträge sind den Bezeichnungen in dieser Textlage nicht eindeutig "
                                "zuzuordnen; keine Jahressummen übernommen.",
                                evidence_id=header_ev, nature=IssueNature.MISSING_INFORMATION))
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, evidence=tuple(evidence), issues=tuple(issues),
                              annual_tax_statements=statements)

    @staticmethod
    def _annual_certificate_words(block, offset, ev):
        """Wort-für-Wort-Textlage: Betrag = Euro-Teil + Cent-Zeile direkt unter „Zeile n“; die Bezeichnung (Leerraum
        zusammengefasst) muss mit der bekannten Bezeichnung beginnen. Jede Bezeichnung genau einmal, sonst unbekannt."""
        rows = list(FNZ_CERTIFICATE_WORD_ROW.finditer(block))
        found: dict[str, list] = {}
        for row in rows:
            following = FNZ_CERTIFICATE_NEXT_ROW.search(block, row.end())
            end = following.start() if following else len(block)
            label = " ".join(block[row.end():end].split())
            for key, pattern, label_text in FNZ_CERTIFICATE_LINES:
                if re.match(pattern + r"\b", label):
                    found.setdefault(key, []).append((row, label_text, block[row.start():end].strip()[:400]))
        values = []
        for key, _pattern, _label_text in FNZ_CERTIFICATE_LINES:
            if len(found.get(key, ())) != 1:
                continue
            row, label_text, excerpt = found[key][0]  # Fundstelle wörtlich wie im Beleg
            raw = row.group("euro") + row.group("cent")
            row_ev = ev("annual_" + key, excerpt, offset + row.start())
            amount = _number(raw.lstrip("-"))
            values.append(AnnualTaxValue(key, -amount if raw.startswith("-") else amount, label_text, int(row.group("line")),
                                         (row_ev,)))
        return values

    def _advance_tax_certificate(self, document, detection, ev, field, evidence):
        text = document.text
        year_match = FNZ_TAX_YEAR.search(text)
        if not year_match:
            raise FnzFinvestoParseError("FNZ-Steuerbescheinigung enthält kein Steuerjahr")
        year_evidence = ev("tax_year", year_match.group(0), year_match.start())
        bases = self._itemized_tax_bases(document, int(year_match.group("year")), ev)
        rows = list(FNZ_ADVANCE_POSITION.finditer(text))
        events = []
        # An online tax certificate may repeat this section; each position remains separately evidenced.
        for index, row in enumerate(rows):
            next_start = rows[index + 1].start() if index + 1 < len(rows) else len(text)
            section = text[row.end():next_start]
            amount = FNZ_ADVANCE_AMOUNT.search(section)
            if not amount:
                continue
            amount_offset = row.end() + amount.start()
            row_ev = ev("advance_tax_position", row.group(0), row.start())
            amount_ev = ev("advance_before_partial_exemption", amount.group(0), amount_offset)
            amount_value = amount.group("amount_before") or amount.group("amount_after")
            event_id = stable_id("event", document.document_id, "advance-tax", year_match.group("year"),
                                 row.group("position"), row.group("isin"), index)
            # FNZ F2: nur der eigene Abschnitt dieser Depotposition (bis zum nächsten „… in Depotposition“).
            # Die Zeile „Inanspruchnahme Sparerpauschbetrag“ wird bewusst NICHT als Einzelverbrauch geliefert: Die
            # Ausschüttungen derselben Aufstellung haben in V10 keine Steuermitteilung, so dass ein belegter Verbrauch nur
            # der Vorabpauschalen den Jahresverbrauch fälschlich als vollständig erscheinen ließe (Profilprüfung 11.12.2026).
            # Der Jahresstand laut Bank steht in der Tabelle „Freistellungsgründe“ (loss_offsets).
            own_end = FNZ_POSITION_START.search(text, row.end())
            own = text[row.end():own_end.start() if own_end else next_start]
            booked = FNZ_BOOKING_DATE.search(own)
            details = {}
            if booked and _date(booked.group("date")).year == int(year_match.group("year")):
                booked_ev = ev("accrual_date", booked.group(0), row.end() + booked.start())
                details.update(accrual_date=_date(booked.group("date")), accrual_date_evidence_ids=(booked_ev,))
                matching = [basis for basis in bases if basis["kind"] == "ADVANCE" and basis["isin"] == row.group("isin")
                            and basis["date"] == details["accrual_date"].isoformat()]
                if len(matching) == 1:
                    details.update(assessment_basis=Decimal(matching[0]["amount"]),
                                   assessment_basis_evidence_ids=tuple(matching[0]["evidence_ids"]))
            tax = TaxEvent(stable_id("tax", event_id), event_id, "ADVANCE_TAX",
                           evidence_ids=(year_evidence, row_ev, amount_ev),
                           depot_id=stable_id("depot", "fnz", row.group("position").rsplit(".", 1)[0]),
                           isin=row.group("isin"), tax_year=int(year_match.group("year")), bank_id="FNZ",
                           currency="EUR", advance_before_partial_exemption=_number(amount_value),
                           tax_year_evidence_ids=(year_evidence,), **details)
            events.append(FinancialEvent(event_id, document.document_id, "ADVANCE_TAX", None,
                                         tax_events=(tax,), security_isin=row.group("isin"),
                                         security_name=field(row.group("name").strip(), row_ev),
                                         security_identity_evidence_ids=(row_ev,),
                                         evidence_ids=(year_evidence, row_ev, amount_ev)))
        if not events:
            raise FnzFinvestoParseError("FNZ-Steuerbescheinigung enthält keine belegte Vorabpauschale je Depotposition")
        position = rows[0]
        depot_number = position.group("position").rsplit(".", 1)[0]
        depot_id = stable_id("depot", "fnz", depot_number)
        depot_ev = ev("depot_number", position.group("position"), position.start())
        depots = (Depot(depot_id, bank_name=field("FNZ Bank", ev("bank", BANK.search(text).group(0))),
                        depot_number=field(depot_number, depot_ev), base_currency=FieldValue.manual("EUR"),
                        depot_type=FieldValue.manual(DepotType.WERTPAPIER)),)
        loss_offsets, issues = self._exemption_table(document, depot_number, int(year_match.group("year")), ev)
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, events=tuple(events), evidence=tuple(evidence), depots=depots,
                              loss_offsets=loss_offsets, issues=issues,
                              attributes={"itemized_tax_bases": json.dumps(bases)} if bases else {})

    def _income_statement(self, document, detection, ev, field, evidence):
        """0.70.0 (Nutzerauftrag 19.12.2026): FNZ-Erträgnisaufstellung ohne Vorabpauschale – Freistellungsstand laut Bank
        und Einzelzeilen der steuerrelevanten Umsätze (Referenz, Buchungsdatum, Bruttoertrag, ggf. Nachweis „keine Steuer“).
        Keine Buchung; V10 ordnet die Zeilen über die Referenz vorhandenen Vorgängen zu."""
        text = document.text
        period = FNZ_PERIOD.search(text)
        year = _date(period.group("end")).year
        position = FNZ_POSITION_START.search(text, text.find(ITEMIZED_TITLE))
        if not position:
            raise FnzFinvestoParseError("FNZ-Erträgnisaufstellung ohne Depotposition")
        depot_number = re.search(r"([\d.]+)", position.group(0)).group(1).rsplit(".", 1)[0]
        depot_ev = ev("depot_number", position.group(0), position.start())
        depots = (Depot(stable_id("depot", "fnz", depot_number), bank_name=field("FNZ Bank", ev("bank", BANK.search(text).group(0))),
                        depot_number=field(depot_number, depot_ev), base_currency=FieldValue.manual("EUR"),
                        depot_type=FieldValue.manual(DepotType.WERTPAPIER)),)
        bases = self._itemized_tax_bases(document, year, ev)
        loss_offsets, issues = self._exemption_table(document, depot_number, year, ev)
        if not loss_offsets:
            raise FnzFinvestoParseError("FNZ-Erträgnisaufstellung ohne belegte Freistellungstabelle")
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, evidence=tuple(evidence), depots=depots,
                              loss_offsets=loss_offsets, issues=issues,
                              attributes={"itemized_tax_bases": json.dumps(bases)} if bases else {})

    @staticmethod
    def _itemized_tax_bases(document, tax_year, ev):
        """Nur Einzelzeilen der steuerrelevanten Umsätze mit Referenz, ISIN und übereinstimmender Summe."""
        text = document.text
        start = text.find("Aufstellung der steuerrelevanten Umsätze")
        if start < 0:
            return ()
        # 0.70.0: „Fondsliquidation Verkauf“ begrenzt den vorigen Abschnitt. 0.70.3: Ihre Bemessungsgrundlage zählt (die Bank
        # rechnet sie in Zeile 7 ein); „Steuer 0“ wird aus ihr nie abgeleitet, weil die Steuerspalten leer bleiben.
        header = re.compile(r"(?m)^[ \t]*(Entgeltbelastung Verkauf|Fondsertrag|Vorabpauschale|Korrektur Veräußerungsergebnis|"
                            r"Fondsliquidation Verkauf)[ \t]+in Depotposition[ \t]+\d+\.\d+[ \t]*$")
        kinds = {"Entgeltbelastung Verkauf": ("SELL", "Sonstige Veräußerungsgewinne"),
                 "Fondsertrag": ("DIVIDEND", "Ausschüttung"), "Vorabpauschale": ("ADVANCE", "Vorabpauschale"),
                 "Korrektur Veräußerungsergebnis": ("CORRECTION", "Sonstige Veräußerungsgewinne"),
                 "Fondsliquidation Verkauf": ("SELL", "Sonstige Veräußerungsgewinne")}
        rows = list(header.finditer(text, start))
        bases = []
        tax_word = re.compile(r"KESt|Kapitalertragsteuer|SolZ|Solidarit|KiSt|Kirchensteuer")
        column_header = re.compile(r"[ \t]*Ertrag[ \t]+KESt[ \t]+SolZ[ \t]+KiSt\b")
        for index, row in enumerate(rows):
            if row.group(1) not in kinds:
                continue
            body = text[row.end():rows[index + 1].start() if index + 1 < len(rows) else len(text)]
            notes = re.search(r"Hinweise\s+zu\s+der\s+Ertr.gnisaufstellung", body)
            body = body[:notes.start()] if notes else body  # 0.70.0: Hinweistext gehört zu keiner Zeile
            reference = REFERENCE.search(body)
            # 0.70.0: ältere Aufstellungen (2021) drucken die ISIN ohne Wertpapiernamen.
            identity = re.search(r"(?m)^[ \t]*([A-Z]{2}[A-Z0-9]{10})(?:[ \t]+-|[ \t]*$)", body)
            subtotal = re.search(r"(?m)^[ \t]*Summe Bruttoertrag[ \t]+(-?" + MONEY + r")[ \t]*$", body)
            kind, label = kinds[row.group(1)]
            amount = re.search(r"(?m)^[ \t]*(?:" + label + r"[ \t]*(-?" + MONEY
                               + r")|(-?" + MONEY + r")[ \t]*" + label + r")[ \t]*$", body)
            # 0.70.0: Die Steuerspalten einer Zeile sind kein Nachweis (bei einer Liquidation mit Steuer blieben sie leer).
            # „Keine Steuer“ ist nur belegt, wenn Verlusttopf-Abbau („Abbau VVT …“) und Sparerpauschbetrag
            # („Inanspruchnahme … Sparerpauschbetrag“) den Bruttoertrag vollständig decken bzw. ein Verkauf nur einen
            # Verlust in den Topf stellt („Aufbau VVT …“) – jeweils ohne weitere Steuerangabe in der Zeile.
            other_tax = [line for line in body.splitlines() if tax_word.search(line) and not column_header.match(line)]
            if not (reference and identity and re.match(r"[ \t]+EUR\b", body[reference.end():])):
                continue
            day = _date(reference.group("date"))
            if day.year != tax_year:
                continue
            build_ups = list(re.finditer(r"(?m)^[ \t]*(?:Aufbau[ \t]+VVT[ \t]+(?:Sonstige|Aktien)[ \t]+(" + MONEY + r")|(" + MONEY
                                         + r")[ \t]*Aufbau[ \t]+VVT[ \t]+(?:Sonstige|Aktien))[ \t]*$", body))
            if kind == "SELL" and not amount and not subtotal and len(build_ups) == 1 and not other_tax:
                loss = _number(build_ups[0].group(1) or build_ups[0].group(2))
                if loss > 0:
                    loss_ev = ev("loss_pot_build_up", build_ups[0].group(0).strip(), row.end() + build_ups[0].start())
                    bases.append({"kind": kind, "reference": reference.group("ref"), "date": day.isoformat(),
                                  "isin": identity.group(1), "amount": str(-loss),
                                  "evidence_ids": [ev("assessment_basis", part.group(0), row.end() + part.start())
                                                   for part in (reference, identity)] + [loss_ev],
                                  "zero_tax_evidence_ids": [loss_ev]})
                continue
            if not (amount and subtotal):
                continue
            value = _number(amount.group(1) or amount.group(2))
            if value != _number(subtotal.group(1)):
                continue
            row_data = {"kind": kind, "reference": reference.group("ref"), "date": day.isoformat(),
                        "isin": identity.group(1), "amount": str(value),
                        "evidence_ids": [ev("assessment_basis", part.group(0), row.end() + part.start())
                                         for part in (reference, identity, amount, subtotal)]}
            # Betrag hinter oder (Textlage 2025) vor der Bezeichnung.
            used = list(re.finditer(r"(?m)^[ \t]*(?:Inanspruchnahme[ \t]+(-" + MONEY + r")|(-" + MONEY + r")[ \t]*Inanspruchnahme)"
                                    r"[ \t]*\n[ \t]*Sparerpauschbetrag[ \t]*$", body))
            pots = list(re.finditer(r"(?m)^[ \t]*(?:Abbau[ \t]+VVT[ \t]+(?:Sonstige|Aktien)[ \t]+(-" + MONEY + r")|(-" + MONEY
                                    + r")[ \t]*Abbau[ \t]+VVT[ \t]+(?:Sonstige|Aktien))[ \t]*$", body))
            covered = -sum((_number(item.group(1) or item.group(2)) for item in (*used, *pots)), Decimal())
            liquidation = row.group(1) == "Fondsliquidation Verkauf"
            if not liquidation and len(used) <= 1 and (used or pots) and not other_tax and value > 0 and covered == value:
                row_data["zero_tax_evidence_ids"] = [
                    ev("exemption_used" if item in used else "loss_pot_used", item.group(0).strip().splitlines()[0].strip(),
                       row.end() + item.start()) for item in (*pots, *used)]
            bases.append(row_data)
        return tuple(bases)

    def _exemption_table(self, document, depot_number, tax_year, ev):
        """FNZ F2: Tabelle „Freistellungsgründe“ als Jahresstand laut Bank zum Ende des Zeitraums: vor = „Gesamt“,
        nach = „Verfügbar“. Jede Zeile muss Gesamt − Inanspruchnahme = Verfügbar erfüllen, sonst wird sie nicht übernommen
        und als Hinweis gemeldet."""
        text = document.text
        table, period = FNZ_EXEMPTION_TABLE.search(text), FNZ_PERIOD.search(text)
        if not table or not period or _date(period.group("end")).year != tax_year:
            return (), ()
        section = text[table.end():table.end() + 1500]
        pots, issues, seen = [], [], set()
        for row in FNZ_EXEMPTION_ROW.finditer(section):
            pot = next(kind for key, kind in FNZ_EXEMPTION_POTS if key in row.group("label").lower())
            if pot in seen:
                continue
            seen.add(pot)
            row_ev = ev("loss_offset_pot_state", row.group(0).strip(), table.end() + row.start())
            total, used, available = (abs(_number(row.group(name))) for name in ("total", "used", "available"))
            if total - used != available:
                issues.append(Issue(stable_id("issue", document.document_id, "exemption-table", pot.value),
                                    "FNZ_FREISTELLUNG_TABELLE_WIDERSPRUCH", IssueSeverity.WARNING,
                                    "FNZ-Freistellungsgründe: Gesamt − Inanspruchnahme ≠ Verfügbar; Zeile nicht übernommen.",
                                    evidence_id=row_ev, nature=IssueNature.MISSING_INFORMATION))
                continue
            pots.append(LossOffsetPotState(pot, total, available, (row_ev,)))
        if not pots:
            return (), tuple(issues)
        period_ev = ev("tax_year", period.group(0), period.start())
        as_of = _date(period.group("end"))
        statement = LossOffsetStatement(
            stable_id("loss-offset", "fnz", document.document_id, "freistellungsgruende"), document.document_id, "fnz",
            LossOffsetSource.TAX_NOTICE_STATE, tax_year, as_of, depot_number=depot_number, pots=tuple(pots),
            evidence_ids=(period_ev, *(state.evidence_ids[0] for state in pots)))
        return (statement,), tuple(issues)

    def _statement_transactions(self, document: PdfDocument, depot_id: str, ev):
        """4.80: Ein Quartalsdepotauszug weist Umsätze seit der letzten Umsatzabrechnung vor dem Bestandsabschnitt aus
        (gleicher Aufbau wie in der Umsatzabrechnung). Ein unlesbarer Umsatz sperrt nur die Umsätze, nicht den Bestand."""
        header = POSITION_HEADER.search(document.text)
        section = document.text[:header.start()] if header else document.text
        if not MARKER.search(section):
            return (), ()
        try:
            return self._transactions(document, depot_id, ev, section=section, required=False)
        except FnzFinvestoParseError as error:
            marker = MARKER.search(section)
            issue_ev = ev("transaction", marker.group(0).strip(), marker.start())
            return (), (Issue(stable_id("issue", document.document_id, "statement-transactions"),
                              "FNZ_STATEMENT_TRANSACTION_UNREADABLE", IssueSeverity.ERROR,
                              f"Umsatz im Depotauszug nicht übernommen: {error}", evidence_id=issue_ev,
                              nature=IssueNature.MISSING_INFORMATION),)

    def _transactions(self, document: PdfDocument, depot_id: str, ev, section: str | None = None, required: bool = True):
        text = document.text if section is None else section
        markers = list(MARKER.finditer(text))
        events: list[FinancialEvent] = []
        issues: list[Issue] = []
        seen: set[str] = set()
        link_info: dict[str, tuple[str, str, Decimal | None, str | None]] = {}
        for index, marker in enumerate(markers):
            body = text[marker.start():markers[index + 1].start() if index + 1 < len(markers) else len(text)]
            # 4.34: Der Bestandsabschnitt (mit eigenem VL-Hinweis) gehört nicht mehr zum Umsatz.
            position_header = POSITION_HEADER.search(body)
            if position_header:
                body = body[:position_header.start()]
            reference, row = REFERENCE.search(body), TRADE_ROW.search(body)
            if not reference or not row or reference.group("ref") in seen:
                raise FnzFinvestoParseError("FNZ-Umsatz besitzt keine eindeutige Referenz oder Wertpapierzeile")
            seen.add(reference.group("ref"))
            fee_sale = bool(marker.group("fee_sale"))
            advance_sale = bool(marker.group("advance_sale"))
            kind = ("DIVIDEND" if marker.group("dividend") else "BUY" if marker.group("buy")
                    else "SELL" if marker.group("sell") or fee_sale or advance_sale else "REINVESTMENT")
            qty, gross = _number(row.group("qty")), _number(row.group("amount"))
            booked = _date(reference.group("date")); currency = row.group("currency")
            price = _number(row.group("price"))
            if qty < 0 and kind == "SELL":
                # 4.80: Abgang mit negativem Vorzeichen; die Richtung ergibt sich aus der Umsatzart.
                qty = -qty
            if qty <= 0 or gross <= 0 or price <= 0:
                raise FnzFinvestoParseError("FNZ-Umsatz enthält eine nicht positive Stückzahl, einen nicht positiven Kurs oder Betrag")
            calculated = qty * price
            if row.group("price_currency") == currency and abs(calculated - gross) > Decimal("0.01"):
                raise FnzFinvestoParseError("FNZ-Stückzahl und Kurs stimmen nicht mit dem Bruttobetrag überein")
            if row.group("price_currency") != currency and not row.group("fx"):
                raise FnzFinvestoParseError("FNZ-Fremdwährungsgeschäft besitzt keinen Wechselkurs")
            payment = PAYMENT.search(body) or (PAYMENT_IBAN.search(body) if kind == "SELL" else None)
            fee = FEE_SALE_CHARGE.search(body) if fee_sale else FEE.search(body)
            tax_components = TAX_COMPONENTS.search(body) or TAX_COMPONENTS_EUR.search(body)
            tax = None if tax_components else TAX.search(body)
            link_pattern = REINVEST_TO if kind == "DIVIDEND" else REINVEST_FROM if kind == "REINVESTMENT" else None
            link = link_pattern.search(body) if link_pattern else None
            vl = VL.search(body) if kind == "BUY" else None
            margin = FX_MARGIN.search(body)
            evidence_matches = ((marker, marker.start()),
                                (reference, marker.start() + reference.start()),
                                (row, marker.start() + row.start()),
                                (payment, marker.start() + payment.start() if payment else None),
                                (fee, marker.start() + fee.start() if fee else None),
                                (tax_components or tax, marker.start() + (tax_components or tax).start() if (tax_components or tax) else None))
            evidence_ids = tuple(ev("transaction", match.group(0).strip(), source_offset)
                                 for match, source_offset in evidence_matches if match)
            row_evidence, reference_evidence = evidence_ids[2], evidence_ids[1]
            date_match = FNZ_BOOKING_DATE.search(reference.group(0))
            date_evidence = ev("event_date", date_match.group(0), marker.start() + reference.start() + date_match.start())
            evidence_ids = (*evidence_ids, date_evidence)
            payment_evidence = ev("transaction", payment.group(0).strip(), marker.start() + payment.start()) if payment else None
            fee_evidence = ev("transaction", fee.group(0).strip(), marker.start() + fee.start()) if fee else None

            def located(match, name):
                return ev(name, match.group(0).strip(), marker.start() + match.start())

            link_evidence = located(link, "reinvestment_link") if link else None
            vl_evidence = located(vl, "purpose") if vl else None
            margin_evidence = located(margin, "fx_margin") if margin else None
            evidence_ids = tuple(dict.fromkeys((*evidence_ids, *(item for item in (link_evidence, vl_evidence, margin_evidence) if item))))
            event_id = stable_id("event", depot_id, reference.group("ref"), kind, row.group("isin"))
            security = () if kind == "DIVIDEND" else (
                SecurityMovement(stable_id("security-movement", event_id), event_id,
                                 row.group("isin"), qty if kind in {"BUY", "REINVESTMENT"} else -qty,
                                 evidence_ids, depot_id=depot_id,
                                 # 4.81: „Ref. Nr. …, Buchungsdatum …“ ist der Buchungstag der Anteile im Depot;
                                 # der Depotauszug enthält nur bis zu seinem Stichtag verbuchte Umsätze.
                                 depot_booking_date=booked, depot_booking_date_evidence_ids=(reference_evidence,)),)
            fee_amount = _number(fee.group("amount")) if fee else Decimal("0")
            open_fee = Decimal("0")
            if fee and fee.groupdict().get("charged"):
                # 4.34: Nur der belastete Betrag steckt im Zahlungsbetrag; eine offene Forderung wird später belastet.
                open_fee, charged = _number(fee.group("open")), _number(fee.group("charged"))
                if ({fee.group("open_currency"), fee.group("charged_currency")} != {fee.group("currency")}
                        or open_fee + charged != fee_amount):
                    issues.append(Issue(stable_id("issue", event_id, "fee-table"), "FNZ_FEE_TABLE_MISMATCH", IssueSeverity.ERROR,
                                        "Entgelt: Betrag ist nicht offene Forderung + belasteter Betrag",
                                        fee_evidence, event_id, IssueNature.MATHEMATICAL_INCONSISTENCY))
                    open_fee = Decimal("0")
                else:
                    fee_amount = charged
            tax_amount = _number((tax_components or tax).group("total" if tax_components else "amount")) if (tax_components or tax) else Decimal("0")
            # 4.81: Beim Verkauf wegen Vorabpauschale begleicht der Erlös die Steuer; ohne belegten Einbehalt kein Abgleich.
            advance_withheld = ADVANCE_TAX_WITHHELD.search(body) if advance_sale else None
            if advance_sale and (not advance_withheld or not payment):
                raise FnzFinvestoParseError("FNZ-Verkauf wegen Vorabpauschale ohne belegten Steuereinbehalt oder Zahlungsbetrag")
            advance_amount = _number(advance_withheld.group("amount")) if advance_withheld else Decimal("0")
            if payment:
                settlement = _number(payment.group("amount"))
                expected = (gross + fee_amount + tax_amount if kind in {"BUY", "REINVESTMENT"}
                            else gross - fee_amount - tax_amount - advance_amount)
                if advance_withheld and advance_withheld.group("currency") != payment.group("currency"):
                    raise FnzFinvestoParseError("FNZ-Steuereinbehalt in anderer Währung als der Zahlungsbetrag")
                if payment.group("currency") != currency or abs(settlement - expected) > Decimal("0.01"):
                    raise FnzFinvestoParseError("FNZ-Abrechnungsbetrag stimmt nicht mit Brutto, Gebühren und Steuern überein")
            fees: tuple[FeeEvent, ...] = ()
            taxes: tuple[TaxEvent, ...] = ()
            cash: tuple[CashMovement, ...] = ()
            trades: tuple[SecurityTrade, ...] = ()
            exchange_rates: tuple[ExchangeRate, ...] = ()
            # Ein ausgewiesener Abrechnungsbetrag bleibt erwartet und wird nie zur tatsächlichen Kontobuchung.
            # 4.80: Beim Anteilsverkauf zur Entgeltbelastung ist der Zahlungsbetrag 0,00 – keine Geldbewegung.
            if payment and _number(payment.group("amount")) != 0:
                cash_value = _number(payment.group("amount"))
                sign = 1 if kind in {"DIVIDEND", "SELL"} else -1
                cash_id = stable_id("expected-settlement", event_id)
                # 4.34: belegter Zahlungsweg – Überweisung von außen bzw. Wiederanlage ohne Kontobuchung.
                route, route_evidence = MissingValue.UNKNOWN, ()
                if payment.groupdict().get("transfer") and kind == "BUY":
                    route, route_evidence = CashSettlementRoute.EXTERNAL_TRANSFER, (payment_evidence,)
                elif link_evidence:
                    route, route_evidence = CashSettlementRoute.REINVESTMENT, (link_evidence,)
                cash = (CashMovement(cash_id, event_id, cash_value * sign, payment.group("currency"),
                                     CashStatus.EXPECTED, account_ref=payment.groupdict().get("iban") or "",
                                     evidence_ids=evidence_ids,
                                     status_evidence_ids=(payment_evidence,),
                                     movement_type=CashMovementType.DIVIDEND_CREDIT if kind == "DIVIDEND" else
                                     CashMovementType.SECURITY_SELL if kind == "SELL" else CashMovementType.SECURITY_BUY,
                                     settlement_route=route, settlement_route_evidence_ids=route_evidence),)
            if fee and fee_sale:
                # 4.80: Das mit dem Verkaufserlös beglichene Entgelt (z. B. VL-Vertragsentgelt) mindert den Zahlungsbetrag.
                fees = (FeeEvent(stable_id("fee", event_id), "custody",
                                 "vl_contract_fee" if VL_CONTRACT_FEE.search(body) else "account_fee", fee_amount,
                                 fee.group("currency"), booked, FeeEffect.INCLUDED_IN_SETTLEMENT,
                                 document.document_id, "fnz", depot_id=depot_id,
                                 transaction_id=event_id, evidence_ids=evidence_ids),)
            elif fee:
                fees = (FeeEvent(stable_id("fee", event_id), "trading", "transaction_fee", fee_amount,
                                 fee.group("currency"), booked, FeeEffect.INCLUDED_IN_SETTLEMENT,
                                 document.document_id, "fnz", depot_id=depot_id,
                                 transaction_id=event_id, evidence_ids=evidence_ids),)
                if open_fee > 0:
                    fees += (FeeEvent(stable_id("fee", event_id, "open"), "trading", "transaction_fee_open", open_fee,
                                      fee.group("currency"), booked, FeeEffect.INFORMATIONAL,
                                      document.document_id, "fnz", depot_id=depot_id,
                                      transaction_id=event_id, evidence_ids=(fee_evidence,)),)
                    issues.append(Issue(stable_id("issue", event_id, "fee-open"), "FNZ_FEE_OPEN", IssueSeverity.WARNING,
                                        f"Offene Entgeltforderung {_text(open_fee)} {fee.group('currency')}: nicht im Zahlungsbetrag, "
                                        "spätere Belastung nicht belegt", fee_evidence, event_id, IssueNature.MISSING_INFORMATION))
            if margin:
                # Im Devisenkurs enthalten: reine Kostenangabe, nie zusätzlich abziehen.
                fees += (FeeEvent(stable_id("fee", event_id, "fx-margin"), "fx", "fx_margin", _number(margin.group("amount")),
                                  margin.group("currency"), booked, FeeEffect.INFORMATIONAL, document.document_id, "fnz",
                                  depot_id=depot_id, transaction_id=event_id, evidence_ids=(margin_evidence,)),)
            if tax_components or tax:
                if tax_components:
                    # 4.80: EUR-Steuertabelle ohne Devisenkursspalte – Beträge stehen bereits in EUR.
                    exchange_rate = _number(tax_components.group("fx")) if tax_components.groupdict().get("fx") else Decimal("1")
                    # 4.79: Devisenkurs der Ausschüttung (Fondswährung je EUR) mit Fundstelle der Steuertabelle; kein Kursdatum belegt.
                    if kind == "DIVIDEND" and tax_components.group("currency") != "EUR" and exchange_rate > 0:
                        exchange_rates = (ExchangeRate(stable_id("exchange-rate", event_id), event_id, exchange_rate, "EUR",
                                                       tax_components.group("currency"),
                                                       evidence_ids=(located(tax_components, "exchange_rate"),)),)
                    # 0.70.1 (Nutzerentscheidung 19.12.2026): KapSt/Soli/KiSt so übernehmen, wie der Beleg sie druckt – in EUR,
                    # nicht in die Fondswährung umgerechnet (bisher × Devisenkurs, gerundet). Der Gesamtabzug „abzgl. Steuern“
                    # bleibt in der Fondswährung (actually_withheld_tax); Abgleich über den gedruckten Devisenkurs.
                    tax_evidence = (located(tax_components, "tax_components"),)
                    components = tuple(
                        TaxComponent(label, _number(tax_components.group(group)), "EUR", tax_evidence)
                        for label, group in (("CAPITAL_GAINS_TAX", "capital"),
                                             ("SOLIDARITY_SURCHARGE", "solidarity"),
                                             ("CHURCH_TAX", "church")))
                    converted = sum((item.amount * exchange_rate for item in components), Decimal())
                    if abs(converted - tax_amount) > Decimal("0.01") * len(components):
                        raise FnzFinvestoParseError("FNZ-Steuerkomponenten stimmen nicht mit dem ausgewiesenen Gesamtbetrag überein")
                else:
                    components = (TaxComponent("TOTAL_WITHHOLDING", tax_amount, tax.group("currency")),)
                taxes = (TaxEvent(stable_id("tax", event_id), event_id, "WITHHOLDING_TAX",
                                  components, evidence_ids=evidence_ids, depot_id=depot_id,
                                  isin=row.group("isin"), bank_id="fnz", currency=(tax_components or tax).group("currency"),
                                  actually_withheld_tax=tax_amount),)
            if kind == "DIVIDEND" and currency != "EUR" and not exchange_rates:
                # 0.70.2 (Nutzerentscheidung 19.12.2026, „Kurs vom Beleg“): Ohne Steuertabelle druckt FNZ keinen Devisenkurs
                # der Ausschüttung. Dann gilt der Devisenkurs der Bestandszeile desselben Fonds in diesem Auszug
                # (Bewertung zum Kursdatum der Wiederanlage) – nur bei genau einer Zeile in der Fondswährung.
                valuations = [match for pattern in (POSITION_ROW, POSITION_ROW_VERTICAL) for match in pattern.finditer(text)
                              if match.group("isin") == row.group("isin") and match.group("price_currency") == currency]
                if len(valuations) == 1:
                    valuation = valuations[0]
                    fx_text = (valuation.group("fx") if "fx" in valuation.groupdict() and valuation.groupdict().get("fx")
                               else valuation.group("fx_int") + "," + valuation.group("fx_dec"))
                    valuation_rate = _number(fx_text)
                    if valuation_rate > 0:
                        exchange_rates = (ExchangeRate(stable_id("exchange-rate", event_id, "valuation"), event_id, valuation_rate,
                                                       "EUR", currency, rate_date=_date(valuation.group("date")),
                                                       rate_type="DEPOT_VALUATION",
                                                       evidence_ids=(ev("exchange_rate", valuation.group(0).strip(), valuation.start()),)),)
            if kind == "DIVIDEND":
                # FNZ-Wiederanlage: Die Wertpapierzeile nennt den Bruttoertrag; der Zahlungsbetrag ist nach Steuern
                # kleiner. Als eigenes Steuerdetail speichern, damit Brutto und Währung erhalten bleiben, ohne die
                # EUR-Steuerkomponenten am WithholdingTax-Detail umzudeuten.
                taxes += (TaxEvent(stable_id("tax", event_id, "gross-income"), event_id, "GROSS_INCOME", (),
                                   evidence_ids=(row_evidence,), depot_id=depot_id, isin=row.group("isin"),
                                   bank_id="fnz", currency=currency, gross_income=gross),)
            if advance_withheld:
                # 4.81: Steuer auf die Vorabpauschale, aus dem Verkaufserlös einbehalten (Erläuterung, keine Geldbewegung).
                advance_evidence = located(advance_withheld, "transaction")
                taxes += (TaxEvent(stable_id("tax", event_id, "advance"), event_id, "ADVANCE_TAX",
                                   (TaxComponent("TOTAL_WITHHOLDING", advance_amount, advance_withheld.group("currency")),),
                                   evidence_ids=(advance_evidence,), depot_id=depot_id, isin=row.group("isin"),
                                   bank_id="fnz", currency=advance_withheld.group("currency"),
                                   actually_withheld_tax=advance_amount),)
            if kind in {"BUY", "SELL", "REINVESTMENT"}:
                course_date = COURSE_DATE.search(marker.group(0))
                trades = (SecurityTrade(stable_id("trade", event_id), event_id,
                                        "SELL" if kind == "SELL" else "BUY", isin=row.group("isin"),
                                        quantity=qty, trade_date=_date(course_date.group("date")) if course_date else MissingValue.UNKNOWN,
                                        price=price, price_currency=row.group("price_currency"), market_value=gross,
                                        gross_amount=gross,
                                        exchange_rate=_number(row.group("fx")) if row.group("fx") else MissingValue.UNKNOWN,
                                        settlement_amount=_number(payment.group("amount")) if payment else MissingValue.UNKNOWN,
                                        settlement_currency=payment.group("currency") if payment else MissingValue.UNKNOWN,
                                        depot_id=depot_id, evidence_ids=evidence_ids),)
            events.append(FinancialEvent(event_id, document.document_id, kind, booked, cash, security,
                                         taxes, fee_events=fees, trades=trades, exchange_rates=exchange_rates, evidence_ids=evidence_ids,
                                          event_date_evidence_ids=(date_evidence,),
                                         security_isin=row.group("isin"), security_identity_evidence_ids=(row_evidence,),
                                         bank_reference=reference.group("ref"), bank_reference_status="RECOGNIZED",
                                         bank_reference_evidence_ids=(reference_evidence,),
                                         purpose=vl.group(0) if vl else MissingValue.UNKNOWN,
                                         purpose_evidence_ids=(vl_evidence,) if vl else (),
                                         related_bank_reference=link.group("ref") if link else MissingValue.UNKNOWN,
                                         related_bank_reference_evidence_ids=(link_evidence,) if link else ()))
            link_info[reference.group("ref")] = (kind, event_id, _number(payment.group("amount")) if payment else None,
                                                 payment.group("currency") if payment else None)
        if required and not events and not issues:
            raise FnzFinvestoParseError("Kein unterstützter FNZ-Umsatz gefunden")
        issues.extend(self._reinvestment_link_issues(events, link_info))
        return tuple(events), tuple(issues)

    @staticmethod
    def _reinvestment_link_issues(events, link_info):
        """4.34: Ausschüttung und Wiederanlage verweisen wechselseitig aufeinander, mit gleichem Zahlungsbetrag und gleicher Währung."""
        counterpart = {"DIVIDEND": "REINVESTMENT", "REINVESTMENT": "DIVIDEND"}
        issues = []
        for event in events:
            if event.kind not in counterpart:
                continue
            problem = None
            if event.related_bank_reference is MissingValue.UNKNOWN:
                problem = "Gegenreferenz zur Wiederanlage/Ausschüttung fehlt"
            else:
                other = link_info.get(event.related_bank_reference)
                if other is None or other[0] != counterpart[event.kind]:
                    problem = "Gegenreferenz zeigt auf keinen passenden Umsatz in diesem Beleg"
                else:
                    other_event = next(item for item in events if item.event_id == other[1])
                    own = link_info[event.bank_reference]
                    if other_event.related_bank_reference != event.bank_reference:
                        problem = "Gegenreferenz ist nicht wechselseitig"
                    elif own[2] is None or (own[2], own[3]) != (other[2], other[3]):
                        problem = "Zahlungsbetrag von Ausschüttung und Wiederanlage weicht ab"
            if problem:
                issues.append(Issue(stable_id("issue", event.event_id, "reinvestment-link"), "FNZ_REINVESTMENT_LINK",
                                    IssueSeverity.ERROR, problem,
                                    event.related_bank_reference_evidence_ids[0] if event.related_bank_reference_evidence_ids else None,
                                    event.event_id, IssueNature.MISSING_INFORMATION))
        return issues

    def _account_statement(self, document: PdfDocument, ev, field, bank_ev):
        """Parse FNZ Konto-flex balances and confirmed cash-booking rows."""
        text = document.text
        iban, old, new, header = (ACCOUNT_IBAN.search(text), BALANCE_OLD.search(text), BALANCE_NEW.search(text),
                                  BOOKING_HEADER.search(text))
        if not (iban and old and new and header):
            raise FnzFinvestoParseError("finvesto-Kontoauszug: IBAN, Kontostand alt/neu oder Buchungstabelle fehlt")
        if old.group("currency") != new.group("currency"):
            raise FnzFinvestoParseError("finvesto-Kontoauszug verwendet unterschiedliche Saldenwährungen")
        iban_value = re.sub(r"\s", "", iban.group("iban"))
        account_id = stable_id("account", "fnz", iban_value)
        title = ACCOUNT_STATEMENT.search(text)
        iban_ev, title_ev = ev("iban", iban.group(0), iban.start()), ev("account", title.group(0), title.start())
        old_ev, new_ev = ev("opening_balance", old.group(0), old.start()), ev("closing_balance", new.group(0), new.start())
        account = Account(account_id, bank_name=field("FNZ Bank", bank_ev), account_name=field("finvesto Konto flex", title_ev),
                          account_type=field(AccountType.OTHER, title_ev), iban=field(iban_value, iban_ev),
                          currency=field(new.group("currency"), new_ev))
        balances = (
            AccountBalance(stable_id("balance", account_id, document.document_id, "opening"), account_id,
                           field(_date(old.group("date")), old_ev), field(_number(re.sub(r"\s", "", old.group("amount"))), old_ev),
                           field(old.group("currency"), old_ev), FieldValue.manual("opening")),
            AccountBalance(stable_id("balance", account_id, document.document_id, "closing"), account_id,
                           field(_date(new.group("date")), new_ev), field(_number(re.sub(r"\s", "", new.group("amount"))), new_ev),
                           field(new.group("currency"), new_ev), FieldValue.manual("closing")),
        )
        section_start, section_end = header.end(), new.start()
        section = text[section_start:section_end]
        events = []
        for line_match in re.finditer(r"(?m)^.*\S.*$", section):
            line = line_match.group(0).strip()
            dates = tuple(re.finditer(DATE, line))
            amounts = tuple(re.finditer(r"-?" + MONEY, line))
            currencies = tuple(re.finditer(r"\b[A-Z]{3}\b", line))
            # Confirmed FNZ row: two dates, one amount and currency on one extracted line.
            # The receipt number is not needed for a cash movement.
            if len(dates) != 2 or len(amounts) != 1:
                continue
            if not currencies or currencies[-1].group(0) != old.group("currency"):
                raise FnzFinvestoParseError("finvesto-Buchungszeile hat keine eindeutige Saldenwährung")
            booking_date, value_date = (_date(item.group(0)) for item in dates)
            amount_text = amounts[0].group(0)
            amount = _number(amount_text.lstrip("-"))
            if amount <= 0:
                raise FnzFinvestoParseError("finvesto-Buchungszeile enthält keinen positiven Betrag")
            description = line.casefold()
            signed_amount = -amount if amount_text.startswith("-") else amount
            if "gutschrift" in description and signed_amount < 0:
                raise FnzFinvestoParseError("finvesto-Gutschrift hat ein widersprüchliches negatives Vorzeichen")
            if "lastschrift" in description and signed_amount > 0:
                raise FnzFinvestoParseError("finvesto-Lastschrift hat ein widersprüchliches positives Vorzeichen")
            if "überweisung" in description or "ueberweisung" in description:
                movement_type, event_kind = CashMovementType.TRANSFER, "TRANSFER"
            elif "gutschrift" in description:
                movement_type, event_kind = CashMovementType.DEPOSIT, "CASH_BOOKING"
            elif "lastschrift" in description:
                movement_type, event_kind = CashMovementType.DIRECT_DEBIT, "CASH_BOOKING"
            elif "zins" in description:
                movement_type = CashMovementType.INTEREST_CREDIT if signed_amount > 0 else CashMovementType.INTEREST_DEBIT
                event_kind = "INTEREST_CREDIT" if signed_amount > 0 else "INTEREST_DEBIT"
            else:
                movement_type, event_kind = CashMovementType.OTHER, "CASH_BOOKING"

            line_offset = section_start + line_match.start()
            row_ev = ev("account_booking", line, line_offset)
            booking_ev = ev("booking_date", dates[0].group(0), line_offset + dates[0].start())
            value_ev = ev("value_date", dates[1].group(0), line_offset + dates[1].start())
            event_id = stable_id("event", account_id, document.document_id, booking_date, value_date,
                                 amount, event_kind, len(events))
            cash = CashMovement(
                stable_id("cash", event_id), event_id, signed_amount, currencies[-1].group(0), CashStatus.ACTUAL,
                account_id=account_id, movement_type=movement_type, evidence_ids=(row_ev,),
                status_evidence_ids=(row_ev,), booking_date=booking_date, booking_date_evidence_ids=(booking_ev,),
                value_date=value_date, value_date_evidence_ids=(value_ev,),
            )
            events.append(FinancialEvent(event_id, document.document_id, event_kind, booking_date,
                                         cash_movements=(cash,), evidence_ids=(row_ev,),
                                         event_date_evidence_ids=(booking_ev,), value_date=value_date,
                                         value_date_evidence_ids=(value_ev,)))

        opening, closing = (_number(re.sub(r"\s", "", item.group("amount"))) for item in (old, new))
        movement_total = sum((event.cash_movements[0].amount for event in events), Decimal("0"))
        if section.strip() and not events:
            raise FnzFinvestoParseError("finvesto-Kontoauszug enthält keine unterstützte Buchungszeile")
        if events and movement_total != closing - opening:
            raise FnzFinvestoParseError("finvesto-Buchungen stimmen nicht mit der Saldenänderung überein")
        return (account,), balances, tuple(events)

    def _snapshot(self, document: PdfDocument, depot_id: str, as_of, date_evidence_id: str, ev, field):
        header = POSITION_HEADER.search(document.text)
        if not header:
            issue_ev = ev("depot_section_missing", header.group(0) if header else DEPOT_NO.search(document.text).group(0),
                          header.start() if header else DEPOT_NO.search(document.text).start())
            return None, (Issue(stable_id("issue", document.document_id, "position-section-missing"),
                                "FNZ_DEPOT_SECTION_MISSING", IssueSeverity.ERROR,
                                "FNZ-Depotauszug enthält keinen Bestandsabschnitt; kein Bestand übernommen.",
                                evidence_id=issue_ev, nature=IssueNature.MISSING_INFORMATION),)
        total = TOTAL.search(document.text, header.end())
        # 4.64: Ohne Depotgesamtwert endet der Bestandsabschnitt am Schutzhinweis bzw. an der Auszugsnummer;
        # Fußzeilen (Telefon, Anschrift) sind keine Positionszeilen.
        section_close = SECTION_END.search(document.text, header.end())
        section_end = min(item.start() for item in (total, section_close) if item) if (total or section_close) else len(document.text)
        section = document.text[header.end():section_end]
        vl_lock_spans = tuple((item.start(), item.end()) for item in VL_LOCK.finditer(section))
        positions = []
        rows = list(POSITION_ROW.finditer(section))
        vertical = not rows
        if vertical:
            rows = list(POSITION_ROW_VERTICAL.finditer(section))
        for row in rows:
            evidence_id = ev("depot_position", row.group(0).strip(), header.end() + row.start())
            pdf = lambda value: field(value, evidence_id)
            values = row.groupdict()
            if vertical:
                values.update(qty=values["qty_int"] + "," + values["qty_dec"],
                              price=values["price_int"] + "," + values["price_dec"],
                              fx=values["fx_int"] + "," + values["fx_dec"],
                              value=values["value_int"] + "," + values["value_dec"])
            positions.append(DepotPosition(stable_id("position", depot_id, row.group("sub"), row.group("isin")),
                                           pdf(values["isin"]), pdf(_number(values["qty"])),
                                           market_value=pdf(_number(values["value"])), currency=pdf("EUR"),
                                           price=pdf(_number(values["price"])), price_currency=pdf(values["price_currency"]),
                                           price_date=pdf(_date(values["date"]))))
        recognized_spans = tuple((row.start(), row.end()) for row in rows) + vl_lock_spans
        unknown_position_rows = []
        for candidate in POSITION_LIKE.finditer(section):
            if not any(start <= candidate.start() < end for start, end in recognized_spans):
                unknown_position_rows.append(candidate)
        issues = []
        for candidate in unknown_position_rows:
            unknown_ev = ev("unrecognized_depot_position", candidate.group(0).strip(), header.end() + candidate.start())
            issues.append(Issue(stable_id("issue", document.document_id, "unrecognized-position", unknown_ev),
                                "FNZ_DEPOT_POSITION_UNRECOGNIZED", IssueSeverity.ERROR,
                                "Positionsähnliche Zeile im FNZ-Bestandsabschnitt wurde nicht erkannt; Vollständigkeit bleibt unbekannt.",
                                evidence_id=unknown_ev, nature=IssueNature.MISSING_INFORMATION))
        total_ev = ev("depot_total", total.group(0)) if total else None
        total_value = field(_number(total.group("amount")), total_ev) if total else FieldValue.unknown()
        # 4.64 (Nutzerentscheidung 2. Dezember 2026): FNZ weist den Depotgesamtwert nur bei mehreren Positionen aus.
        # Ein Auszug mit genau einer erkannten Position, ohne unerkannte Zeile und mit belegtem Abschnittsende gilt
        # als vollständig; der Gesamtwert bleibt unbekannt (nicht nachgerechnet).
        single_position_complete = (not total and len(positions) == 1 and not unknown_position_rows
                                    and section_close is not None)
        completeness_ev = (total_ev if total else
                           ev("depot_section_end", section_close.group(0), section_close.start()) if single_position_complete else None)
        snapshot = DepotSnapshot(stable_id("snapshot", depot_id, as_of, document.document_id), depot_id,
                                 field(as_of, date_evidence_id),
                                 tuple(positions), total_value,
                                 field(total.group("currency"), total_ev) if total else FieldValue.unknown(),
                                 field(SnapshotCompleteness.COMPLETE, completeness_ev)
                                 if single_position_complete or (
                                     total and positions and not unknown_position_rows
                                     and total.group("currency") == "EUR"
                                     and sum((item.market_value.value for item in positions), Decimal())
                                     == _number(total.group("amount"))) else FieldValue.unknown())
        if total:
            calculated = sum((item.market_value.value for item in positions), Decimal())
            reported = _number(total.group("amount"))
            if calculated != reported:
                issues.append(Issue(stable_id("issue", snapshot.snapshot_id, "total"), "DEPOT_TOTAL_MISMATCH",
                                    IssueSeverity.ERROR, f"Positionssumme weicht um {reported - calculated} EUR ab",
                                    evidence_id=total_ev, nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
            elif total.group("currency") != "EUR":
                issues.append(Issue(stable_id("issue", snapshot.snapshot_id, "total-currency"),
                                    "DEPOT_TOTAL_CURRENCY_MISMATCH", IssueSeverity.ERROR,
                                    "Depotgesamtwert und Positionswerte verwenden unterschiedliche Währungen; Vollständigkeit bleibt unbekannt.",
                                    evidence_id=total_ev, nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
        elif single_position_complete:
            issues.append(Issue(stable_id("issue", snapshot.snapshot_id, "single-position"), "FNZ_DEPOT_SINGLE_POSITION_COMPLETE",
                                IssueSeverity.INFO,
                                "Depotgesamtwert nicht ausgewiesen; Auszug mit genau einer Position gilt als vollständig.",
                                evidence_id=completeness_ev, nature=IssueNature.MISSING_INFORMATION))
        else:
            issues.append(Issue(stable_id("issue", snapshot.snapshot_id, "total-missing"), "DEPOT_TOTAL_MISSING",
                                IssueSeverity.WARNING, "Depotgesamtwert fehlt; Vollständigkeit bleibt unbekannt.",
                                evidence_id=date_evidence_id, nature=IssueNature.MISSING_INFORMATION))
        return snapshot, tuple(issues)
