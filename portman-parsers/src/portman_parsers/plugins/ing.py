"""ING-Wertpapierbelege ohne Abhängigkeit zur Desktopanwendung."""

import csv
import json
import re
from dataclasses import replace
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal

from portman_parsers.api import (
    Account,
    AccountBalance,
    AccountType,
    CashMovement,
    CashMovementType,
    CashStatus,
    Depot,
    DepotPosition,
    DepotSnapshot,
    DepotType,
    Detection,
    Evidence,
    FeeEffect,
    FeeEvent,
    FieldValue,
    FinancialEvent,
    Issue,
    IssueNature,
    IssueSeverity,
    LossOffsetPot,
    LossOffsetPotState,
    LossOffsetSource,
    LossOffsetStatement,
    LossOffsetTax,
    CostCategory,
    CostReport,
    CostReportLine,
    CostReportPosition,
    MissingValue,
    ParsedDocument,
    SecurityMovement,
    SecurityTrade,
    SecurityTransferDetails,
    CorporateActionDetails,
    CorporateActionType,
    SnapshotCompleteness,
    TaxComponent,
    TaxEvent,
    TransferDirection,
)
from portman_parsers.registry.allowlist import APPROVED_PLUGINS
from portman_parsers.utilities import stable_id, valid_isin

DAY = r"\d{2}\.\d{2}\.\d{4}"
AMOUNT = r"\d[\d.]*(?:,\d+)?"
QTY = AMOUNT
SECURITY = re.compile(r"ISIN\s*\(WKN\)\s+([A-Z]{2}[A-Z0-9]{9}\d)\s*\(([A-Z0-9]{6})\)")
NAME = re.compile(r"Wertpapierbezeichnung\s+(.+?)\s*(?=Nominale)", re.S)
DEPOT = re.compile(r"Direkt-Depot\s*Nr\.:\s*(\d+)")
IBAN = re.compile(r"(?:Abrechnungs-IBAN|Gegenkonto)\s+(DE(?:[ \t]*\d){20})")
VALUTA = re.compile(r"Valuta\s+(" + DAY + r")")
TOTALS = {
    "dividendengutschrift": re.compile(r"Gesamtbetrag\s+zu\s+Ihren\s+Gunsten\s+([A-Z]{3})\s+(" + AMOUNT + r")"),
    "kauf": re.compile(r"Endbetrag\s+zu\s+Ihren\s+Lasten\s+([A-Z]{3})\s+(" + AMOUNT + r")"),
    "verkauf": re.compile(r"Endbetrag\s+zu\s+Ihren\s+Gunsten\s+([A-Z]{3})\s+(" + AMOUNT + r")"),
    # 4.40: bei verrechnetem Sparer-Pauschbetrag „zu Ihren Gunsten EUR 0,00“ statt einer Belastung.
    "vorabpauschale": re.compile(r"Gesamtbetrag\s+zu\s+Ihren\s+(?:Lasten|Gunsten)\s+([A-Z]{3})\s*-?\s*(" + AMOUNT + r")"),
    "steuerverrechnung": re.compile(r"Erstattung/Belastung\s*\(-\)\s+(-)?\s*(" + AMOUNT + r")"),
}
# 4.50: Steuerzeilen von Abrechnung, Vorabpauschale und Steuerverrechnung zeilenweise. Gemeinschaftsdepot: je Inhaber eine
# Zeile „KapSt anteilig 50,00 % 25,00% EUR …“ bzw. „Solidaritätszuschlag 5,50 % EUR …“ – jede Zeile ist ein eigener Abzug.
TAX_KINDS = ("CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE", "CHURCH_TAX")
TAX_LINE = re.compile(
    r"(?m)^[ \t]*(KapSt|Kapitalertragsteuer|Solidaritätszuschlag|Kirchensteuer)\b(?!-)[^\n]*?EUR[ \t]*-?[ \t]*(" + AMOUNT + r")[ \t]*$"
)
# ING I1 (11. Dezember 2026): Stand des Sparer-Pauschbetrags vor/nach dem Ertrag (Gemeinschaftsdepot ohne Zeile
# „Mit Sparer-Pauschbetrag verrechnet“). Verbrauch = vor − nach, nur wenn beide Stände genau einmal gedruckt sind.
ALLOWANCE_BEFORE = re.compile(r"Sparer-Pauschbetrag\s+vor\s+Ertrag\s+(" + AMOUNT + r")\s+EUR")
ALLOWANCE_AFTER = re.compile(r"Sparer-Pauschbetrag\s+nach\s+Ertrag\s+(" + AMOUNT + r")\s+EUR")


def allowance_used(text, ev):
    """Verbrauch des Sparer-Pauschbetrags aus den gedruckten Ständen vor/nach Ertrag (exakt) mit beiden Fundstellen."""
    before, after = ALLOWANCE_BEFORE.findall(text), ALLOWANCE_AFTER.findall(text)
    if len(before) != 1 or len(after) != 1:
        return None, ()
    first, second = ALLOWANCE_BEFORE.search(text), ALLOWANCE_AFTER.search(text)
    return (number(first.group(1)) - number(second.group(1)),
            (ev("exemption_order_used", first.group(0))[0], ev("exemption_order_used", second.group(0))[0]))


DIVIDEND_TAX_LINE = re.compile(
    r"(?m)^[ \t]*(KapSt|Kapitalertragsteuer|Solidaritätszuschlag|Soli|Kirchensteuer|KiSt)\b(?!-)[^\n]*?EUR[ \t]+(" + AMOUNT + r")[ \t]*$"
)
INVENTORY_TITLE = re.compile(r"(?m)^\s*(Übertrag|Umtausch|Wertpapier)\s+(Eingang|Ausgang)\s*$")
INVENTORY_ROW = re.compile(r"(?m)^[ \t]*(" + QTY + r")[ \t]+Stück[ \t]+(" + DAY + r")[ \t]+(\d{6,12})[ \t]*(\S.*?)[ \t]*$")
STATEMENT_ROW = re.compile(r"(?m)^[ \t]*(" + QTY + r")[ \t]+Stück[ \t]+(\S.*?)[ \t]+([0-9.]+,\d+)[ \t]+([A-Z]{3})[ \t]+(" + AMOUNT + r")[ \t]+EUR[ \t]*$")
# 4.52: Bestandszeile ohne Kurs („Kurs fehlt“, z. B. Bezugsrechte) – Stückzahl belegt, Kurs und Kurswert unbekannt.
STATEMENT_ROW_NO_PRICE = re.compile(r"(?m)^[ \t]*(" + QTY + r")[ \t]+Stück[ \t]+(\S.*?)[ \t]+Kurs[ \t]+fehlt[ \t]*$")
# 4.53: Ein- und wertlose Ausbuchung von Bezugsrechten (Kapitalerhöhung) mit belegtem Erläuterungssatz.
RIGHTS_TYPE = re.compile(r"^[ \t]*\S*Bezugsrechte[ \t]*$")
RIGHTS_ALLOCATED = re.compile(r"Bezugsrechte\s+für\s+die\s+laufende\s+Kapitalerhöhung\s+eingebucht\.")
RIGHTS_EXPIRED = re.compile(r"nicht\s+ausgeübten\s+Bezugsrechte\s+wurde\s+kein\s+Erlös\s+gezahlt\.\s+Wir\s+haben\s+Ihren\s+Bestand\s+"
                            r"deshalb\s+wertlos\s+ausgebucht\.")
# 4.54: Split und Spin-off („Wertpapier Eingang“) mit belegtem Verhältnis „Bestand : Einbuchung“.
SPLIT_TYPE = re.compile(r"(?:Die\s+Gesellschaft\s+hat\s+einen\s+Aktiensplit\s+durchgeführt\.|Für\s+o\.g\.\s+Wertpapiergattung\s+wurde\s+"
                        r"ein\s+Split\s+durchgeführt\.)")
SPLIT_RATIO = re.compile(r"Das\s+Splitverhältnis\s+(?:lautet|ist)\s+(\d+):(\d+)\s+auf\s+Ihren\s+Bestand\s+vom\s+(" + DAY + r")\.")
SPIN_OFF_TYPE = re.compile(r"Die\s+Gesellschaft\s+hat\s+einen\s+Spin-off\s+durchgeführt\.")
SPIN_OFF_RATIO = re.compile(r"Die\s+Einbuchung\s+erfolgte\s+i\.V\.\s+(\d+):(\d+)\s+auf\s+Ihren\s+Bestand\s+in\s+der\s+WKN\s+([A-Z0-9]{6})\.")
# 4.59: Umtausch – Eingang nennt das alte Wertpapier, Ausgang das neue; Verhältnis „alt:neu“.
EXCHANGE_IN = re.compile(r"Ihre\s+Aktien\s+der\s+WKN\s+([A-Z0-9]{6})\s+wurden\s+im\s+Verhältnis\s+(\d+):(\d+)\s+umgetauscht")
EXCHANGE_OUT = re.compile(r"(?:wurden\s+Ihre\s+Aktien|Ihre\s+Aktien\s+wurden)\s+im\s+Verhältnis\s+(\d+):(\d+)\s+in\s+die\s+WKN\s+"
                          r"([A-Z0-9]{6})\s+umgetauscht")
STATEMENT_ISIN = re.compile(r"ISIN\s*\(WKN\):\s*([A-Z]{2}[A-Z0-9]{9}\d)\s*\(([A-Z0-9]{6})\)")
# 4.30: ING-Girokontoauszug. Buchungszeile „TT.MM.JJJJ <Art/Text> <Betrag>“, die Folgezeile ist immer die Valutazeile.
# 4.56: Extra-Konto (Tagesgeld) mit Jahresauszug „Kontoauszug JJJJ“ und anschließender Zinsabschlusstabelle.
GIRO_TITLE = re.compile(r"(?m)^(Girokonto|Extra-Konto) Nummer (\d+)$")
GIRO_MONTH = re.compile(r"(?m)^Kontoauszug (?:[A-ZÄÖÜ][a-zäöü]+ )?\d{4}$")
GIRO_CLOSING_TABLE = re.compile(r"^Abschluss für Konto \d+$")
GIRO_ROW = re.compile(r"^(" + DAY + r") (\S.*?) (-?\d{1,3}(?:\.\d{3})*,\d{2})(\d)?$")
GIRO_VALUTA = re.compile(r"^(" + DAY + r")(?: (.*))?$")
GIRO_STOP = re.compile(
    r"^(?:Buchung Buchung / Verwendungszweck|Valuta$|(?:Girokonto|Extra-Konto) Nummer \d|Kontoauszug (?:[A-ZÄÖÜ]|\d{4}$)|"
    r"Datum " + DAY + r"$|Seite \d+ von \d+$|Abschluss für Konto |"
    r"Auszugsnummer \d|Eingeräumte Kontoüberziehung|Alter Saldo |Neuer Saldo |IBAN |BIC |ING-DiBa AG|\d+(?:GKKA|EXMU)\d+_T$|\d[A-ZÄÖÜ])"
)
GIRO_SECURITY = re.compile(r"\bISIN ([A-Z]{2}[A-Z0-9]{9}\d)\b")
GIRO_SETTLEMENT = re.compile(r"\bWP-ABRECHNUNG (\d{10,})\b")
GIRO_TYPES = (
    (re.compile(r"^Wertpapierkauf\b"), CashMovementType.SECURITY_BUY),
    (re.compile(r"^Wertpapierverkauf\b"), CashMovementType.SECURITY_SELL),
    (re.compile(r"^Lastschrift\b(?!-Einzug)"), CashMovementType.DIRECT_DEBIT),
    (re.compile(r"^Dauerauftrag\b"), CashMovementType.STANDING_ORDER),
    (re.compile(r"^(?:Ueberweisung|Überweisung|Echtzeitüberweisung)\b"), CashMovementType.TRANSFER),
)
def _giro_booking_type(label: str, purpose: str, amount):
    """Parserauftrag 4.38: weitere Buchungsarten aus der belegten Buchungsart der Zeile plus Vorzeichen; None = keine Aussage."""
    if amount is None or amount == 0:
        return None
    credit = amount > 0
    if re.match(r"Wertpapiergutschrift\b", label):
        # Nutzerbefund 19.11.2026: bei der ING ist die Wertpapiergutschrift der Verkaufserlös.
        return CashMovementType.SECURITY_SELL if credit else None
    if re.match(r"Entgelt\b", label):
        return CashMovementType.FEE_REFUND if credit else CashMovementType.FEE_DEBIT
    if re.match(r"(?:Gutschrift|Gehalt/Rente)\b", label):
        return CashMovementType.DEPOSIT if credit else None
    # 4.56: Extra-Konto – Einzug vom Referenzkonto, Zinsertrag und Steuerabzug auf den Zins.
    if re.match(r"Lastschrift-Einzug\b", label):
        return CashMovementType.DEPOSIT if credit else None
    if re.match(r"Zinsertrag\b", label):
        return CashMovementType.INTEREST_CREDIT if credit else None
    if re.match(r"(?:Kapitalertragsteuer|Solidaritätszuschlag|Kirchensteuer)\b", label):
        return CashMovementType.TAX_REFUND if credit else CashMovementType.TAX_DEBIT
    if re.match(r"(?:Storno|Retoure)\b", label):
        return CashMovementType.REVERSAL
    if re.match(r"Abschluss\b", label):
        text = f"{label} {purpose}"
        if re.search(r"Sollzins", text, re.I) and not credit:
            return CashMovementType.INTEREST_DEBIT
        if re.search(r"Zins", text, re.I):
            return CashMovementType.INTEREST_CREDIT if credit else CashMovementType.INTEREST_DEBIT
        if re.search(r"Entgelt|Gebühr", text, re.I) and not credit:
            return CashMovementType.FEE_DEBIT
    return None


# 4.35: ING-Depotübersicht als CSV-Export (Webbanking „Depotbewertung“/„Depotübersicht“). Umlaute können in
# Altexporten verstümmelt sein („St³ck“, „Wõhrung“); daher ein Platzhalter je Umlautstelle.
CSV_COLUMNS = (
    r"ISIN", r"Wertpapiername", r"St.ck/Nominale", r"Einheitskennzeichen", r"Einstandskurs", r"W.hrung", r"Einstandswert",
    r"W.hrung", r"Bewertungskurs", r"W.hrung", r"Zeit", r"Handelsplatz", r"Kurswert", r"W.hrung", r"Gewinn/Verlust",
    r"W.hrung", r"Gewinn/Verlust \(%\)",
)
# 4.67: Der aktuelle Webbanking-Export trennt mit Semikolon und schreibt deutsche Zahlen („1.708,27“, „68,74%“);
# der ältere Export mit Komma und Punkt als Dezimaltrenner bleibt unverändert lesbar.
CSV_HEADER_START = re.compile(r"(?m)^ISIN([,;])Wertpapiername\1St.ck/Nominale\1Einheitskennzeichen\1Einstandskurs\1")
CSV_DEPOT = re.compile(r"(?m)^Depotnummer([,;])(\d{6,})(?:[,;]|$)")
CSV_TITLE = re.compile(r"^(Depot.bersicht|Depotbewertung) vom (" + DAY + r") (\d{2}:\d{2})$")
CSV_DECIMAL = re.compile(r"-?\d+(?:\.\d+)?")
CSV_GERMAN_DECIMAL = re.compile(r"-?(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?")


def csv_german_cell(cell):
    """4.67: Deutsche Zahl des Semikolon-Exports in Punktschreibweise; andere Zellen unverändert (keine Rundung)."""
    if CSV_GERMAN_DECIMAL.fullmatch(cell):
        return cell.replace(".", "").replace(",", ".")
    return cell
CSV_NUMBER_COLUMNS = {2: "Stück/Nominale", 4: "Einstandskurs", 6: "Einstandswert", 8: "Bewertungskurs", 12: "Kurswert",
                      14: "Gewinn/Verlust"}


def csv_number(text):
    """4.63: Dezimaltext der ING-Depotübersicht; Gleitkommarest des Exports bereinigt.

    Die ING schreibt teils die Darstellung einer gerechneten Double-Zahl (z. B. ``0.12345000000000003``). Hat der Text
    mindestens 16 signifikante Ziffern und bleiben nach exakter Dezimalrundung auf 15 signifikante Ziffern (Genauigkeit
    einer Double-Zahl) höchstens 12 übrig, steckt das Rauschen nur in den letzten Stellen: dann gilt der gerundete Wert.
    Sonst bleibt der Wert unverändert; keine feste Stellenzahl. Rückgabe: (Wert, bereinigt).
    """
    value = Decimal(text)
    digits = value.as_tuple().digits
    significant = len("".join(map(str, digits)).lstrip("0"))
    if significant < 16:
        return value, False
    rounded = value.quantize(Decimal(1).scaleb(value.adjusted() - 14), rounding=ROUND_HALF_EVEN)
    reduced = rounded.normalize()
    if len(reduced.as_tuple().digits) > 12:
        return value, False
    if reduced.as_tuple().exponent > 0:
        reduced = reduced.quantize(Decimal(1))
    return reduced, True
CSV_UNIT = re.compile(r"St.ck")
CSV_CURRENCY = re.compile(r"[A-Z]{3}")
CSV_PRICE_TIME = re.compile(r"\d{2}:\d{2} Uhr")
CSV_PRICE_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2}) 00:00:00")
CSV_PRICE_DAY = re.compile(DAY)
# 4.83: Titel einer nachträglich in einer Tabellenkalkulation gespeicherten Datei, über Zellen verteilt (mit Leerzeichen
# verbunden): Datum deutsch oder ISO (optional „00:00:00“), Uhrzeit optional mit Sekunden.
CSV_TITLE_REALIGNED = re.compile(r"^(Depot.bersicht|Depotbewertung) vom (" + DAY + r"|\d{4}-\d{2}-\d{2})(?: 00:00:00)?"
                                 r"(?: (\d{2}:\d{2})(?::\d{2})?)?$")
CSV_HEADER_NAMES = ("ISIN", "Wertpapiername", "Stück/Nominale", "Einheitskennzeichen", "Einstandskurs", "Währung",
                    "Einstandswert", "Währung", "Bewertungskurs", "Währung", "Zeit", "Handelsplatz", "Kurswert", "Währung",
                    "Gewinn/Verlust", "Währung", "Gewinn/Verlust (%)")
CSV_EXTRA_ROW = re.compile(r"-?\d+(?:\.\d+)?")
REFERENCE = re.compile(
    r"(?:End-to-End-(?:Ref(?:erenz)?\.?)|Buchungsreferenz|Kundenreferenz|Mandatsreferenz|Vorgangs(?:nummer|-Nr\.)|Transaktions(?:nummer|-Nr\.)|Referenz(?:-Nr\.)?)(?=\s|:|$)\s*:?[ \t]*([^\r\n]+)",
    re.I,
)


# 4.68: Kostenaufstellung (MiFID II ex post). Labels exakt wie im Beleg; Zuwendungen sind „davon“-Angaben.
COST_OVERVIEW = re.compile(r"(?m)^Aggregierte Kostenübersicht im Berichts?zeitraum\s*$")
COST_PERIOD = re.compile(r"(?m)^Berichtszeitraum (" + DAY + r") - (" + DAY + r")\s*$")
COST_LINE = re.compile(r"(?m)^[ \t]*(\S[^\n]*?)[ \t]*$")
COST_ISIN = re.compile(r"(?m)^ISIN ([A-Z]{2}[A-Z0-9]{9}\d) \(WKN ([A-Z0-9]{6})\)\s*$")
COST_POSITION_END = re.compile(r"(?m)^Die Rendite Ihres Wertpapiers verringerte sich")
COST_IGNORED = re.compile(r"^(?:Die Rendite Ihres|Dies entspricht im Verhältnis)")
COST_COMPONENTS = (CostCategory.SERVICE, CostCategory.FOREIGN_EXCHANGE, CostCategory.PRODUCT)
COST_TOTAL_LABELS = {"Wertpapierdienstleistungskosten": CostCategory.SERVICE,
                     "Fremdwährungskosten - Laufend": CostCategory.FOREIGN_EXCHANGE,
                     "Produktkosten gem. Emittent": CostCategory.PRODUCT,
                     "Aggregierte Kosten gesamt": CostCategory.TOTAL,
                     "Zusätzlich erhielten wir Zuwendungen": CostCategory.INDUCEMENT}
COST_POSITION_LABELS = {"Wertpapierdienstleistungskosten": CostCategory.SERVICE,
                        "Fremdwährungskosten - Laufend": CostCategory.FOREIGN_EXCHANGE,
                        "Produktkosten": CostCategory.PRODUCT,
                        "Gesamtkosten Gattung": CostCategory.TOTAL,
                        "Zusätzlich erhielten wir Zuwendungen": CostCategory.INDUCEMENT}


def number(value):
    return Decimal(value.replace(".", "").replace(",", "."))


def day(value):
    return datetime.strptime(value, "%d.%m.%Y").date()


def required(pattern, text, label):
    match = pattern.search(text) if hasattr(pattern, "search") else re.search(pattern, text, re.M)
    if not match:
        raise ValueError(f"ING-Beleg: {label} fehlt oder ist mehrdeutig")
    return match


class IngPlugin:
    metadata = next(item for item in APPROVED_PLUGINS if item.plugin_id == "user.ing-wertpapiere")

    def detect(self, document):
        text = document.text
        from .document_information import detect_information
        information = detect_information(document, self.metadata)
        if information:
            return information
        if CSV_HEADER_START.search(text) and CSV_DEPOT.search(text):
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "depotuebersicht")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "depotuebersicht", label, Decimal("0.95"),
                              "ING-Depotübersicht (CSV-Kopfzeile und Depotnummer) erkannt"),)
        if not re.search(r"ING-DiBa|ing\.de", text):
            return ()
        if GIRO_TITLE.search(text) and GIRO_MONTH.search(text) and re.search(r"(?m)^Neuer Saldo ", text):
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "girokontoauszug")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "girokontoauszug", label, Decimal("0.98"), "ING-DiBa Girokontoauszug erkannt"),)
        if COST_OVERVIEW.search(text) and COST_PERIOD.search(text):
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "kostenaufstellung")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "kostenaufstellung", label, Decimal("0.98"),
                              "ING-Kostenaufstellung (aggregierte Kostenübersicht) erkannt"),)
        choices = (
            # 4.39: Fondsausschüttung („Ertragsgutschrift“) hat denselben Aufbau wie die Dividendengutschrift.
            ("dividendengutschrift", bool(re.search(r"(?m)^\s*(?:Dividendengutschrift|Ertragsgutschrift)\s*$", text))),
            ("kauf", bool(re.search(r"Wertpapierabrechnung\s+Kauf", text))),
            ("verkauf", bool(re.search(r"Wertpapierabrechnung\s+Verkauf", text))),
            ("vorabpauschale", bool(re.search(r"(?m)^\s*Vorabpauschale\s*$", text))),
            ("steuerverrechnung", bool(re.search(r"Verlustverrechnung", text, re.I))),
            # 4.41: unterjähriger „Depotauszug per TT.MM.JJJJ“ hat denselben Aufbau wie der Jahresdepotauszug.
            ("jahresdepotauszug", bool(re.search(r"(?m)^\s*(?:Jahresdepotauszug\s*$|Depotauszug\s+per\s+" + DAY + r")", text))),
            # 4.42: Bestandsveränderung (Übertrag, Umtausch, Wertpapier Eingang/Ausgang).
            ("bestandsveraenderung", bool(INVENTORY_TITLE.search(text))),
        )
        found = [handler for handler, title in choices
                 if title and (handler in {"jahresdepotauszug", "bestandsveraenderung"} or TOTALS[handler].search(text))]
        if len(found) != 1:
            return ()
        handler = found[0]
        label = next(item.document_type for item in self.metadata.handlers if item.handler_id == handler)
        return (Detection(self.metadata.plugin_id, self.metadata.version, handler, label, Decimal("0.98"), "ING-DiBa und Belegart erkannt"),)

    def parse(self, document, detection):
        handler = detection.handler_id
        from .document_information import is_information, parse_information
        if handler == "verlustverrechnung_zusatzbeleg":
            return self._loss_offset_addendum(document, parse_information(document, detection, self.metadata))
        if is_information(self.metadata, handler):
            return parse_information(document, detection, self.metadata)
        text = document.text
        if handler == "girokontoauszug":
            return self._giro(document)
        if handler == "depotuebersicht":
            return self._csv_overview(document)
        if handler == "kostenaufstellung":
            return self._cost_report(document, detection)
        if handler == "steuerverrechnung" and re.search(r"(?m)^\s*Verrechnungstopfnr\.\s+\d+", text):
            return self._loss_offset(document, detection)  # 4.55: Verlustverrechnung ohne Depotnummer
        depot_match = DEPOT.search(text)
        if not depot_match and handler != "dividendengutschrift":
            raise ValueError("ING-Depotnummer nicht erkannt")
        evidence = []

        def ev(field, excerpt, page=None):
            source = next((p for p in document.pages if (page is None or p.number == page) and excerpt in p.text), None)
            if source is None:
                raise ValueError(f"ING-Evidence fehlt auf der Originalseite: {field}")
            identity = stable_id("evidence", document.document_id, source.number, field, excerpt)
            if not any(item.evidence_id == identity for item in evidence):
                evidence.append(
                    Evidence(
                        identity,
                        document.document_id,
                        source.number,
                        field,
                        excerpt,
                        f"page:{source.number}",
                        document.source_hash,
                        self.metadata.plugin_id,
                        handler,
                        self.metadata.version,
                    )
                )
            return identity, source.number

        depot_id = stable_id("depot", "ing", depot_match.group(1)) if depot_match else None
        depots = ()
        if depot_match:
            eid, page = ev("depot_number", depot_match.group(0))
            depots = (
                Depot(
                    depot_id,
                    bank_name=FieldValue.manual("ING"),
                    depot_number=FieldValue.from_pdf(depot_match.group(1), page, eid),
                    base_currency=FieldValue.manual("EUR"),
                    depot_type=FieldValue.manual(DepotType.WERTPAPIER),
                ),
            )
        if handler == "jahresdepotauszug":
            snapshot, issues = self._statement(document, depot_id, ev)
            snapshots, events = (snapshot,), ()
        elif handler == "bestandsveraenderung":
            events, issues = self._inventory_change(document, depot_id, depot_match, ev)
            snapshots = ()
        else:
            event, issues = self._event(document, handler, depot_id, ev)
            snapshots, events = (), (event,)
        attributes = self._attributes(document, handler, ev)
        loss_offsets = self._allowance_state(document, handler, events, depot_match, ev)
        return ParsedDocument(
            stable_id("result", document.document_id, self.metadata.version),
            document.document_id,
            self.metadata.plugin_id,
            self.metadata.version,
            handler,
            events=events,
            evidence=tuple(evidence),
            depots=depots,
            depot_snapshots=snapshots,
            issues=issues,
            attributes=attributes,
            loss_offsets=loss_offsets,
        )

    def _allowance_state(self, document, handler, events, depot_match, ev):
        """4.48/4.55: Quellenstand der Ertrags- bzw. Vorabpauschale-Mitteilung im Schema der Verlustverrechnung –
        Sparer-Pauschbetrag und Quellensteuertopf vor/nach Ertrag, soweit beide Werte ausgewiesen sind."""
        if handler not in {"dividendengutschrift", "vorabpauschale", "verkauf"} or not events:
            return ()
        text = document.text
        pots = []
        # ING I2: Verkaufsabrechnungen nennen die Stände „vor/nach Geschäft“, den Sparer-Pauschbetrag nur „nach Geschäft“
        # (vorher bleibt unbekannt). Ertragsmitteilungen weiter nur mit beiden Ständen.
        anchor = r"Geschäft" if handler == "verkauf" else r"Ertrag"
        labels = [(LossOffsetPot.EXEMPTION_REMAINING, r"Sparer-Pauschbetrag"),
                  (LossOffsetPot.FOREIGN_TAX, r"Verrechnungstopf\s+ausländ\.\s+Quellenst(?:euer|\.)")]
        if handler == "verkauf":
            labels.extend(((LossOffsetPot.STOCK_LOSSES, r"Verrechnungstopf[ \t]+Aktien"),
                           (LossOffsetPot.OTHER_LOSSES, r"Verrechnungstopf[ \t]+Allgemein")))
        for kind, label in labels:
            before = re.search(label + r"\s+vor\s+" + anchor + r"\s+(" + AMOUNT + r")\s+EUR", text)
            after = re.search(label + r"\s+nach\s+" + anchor + r"\s+(" + AMOUNT + r")\s+EUR", text)
            if after and (before or handler == "verkauf"):
                pots.append(LossOffsetPotState(kind, number(before.group(1)) if before else MissingValue.UNKNOWN, number(after.group(1)),
                                               tuple(ev("loss_offset_pot_state", match.group(0))[0] for match in (before, after) if match)))
        event = events[0]
        as_of = event.event_date if hasattr(event.event_date, "isoformat") else None
        if not pots or as_of is None:
            return ()
        value_date = event.trades[0].value_date if len(event.trades) == 1 else MissingValue.UNKNOWN
        return (LossOffsetStatement(
            stable_id("loss-offset", "ing", event.event_id), document.document_id, "ing", LossOffsetSource.TAX_NOTICE_STATE,
            as_of.year, as_of, value_date=value_date, depot_number=depot_match.group(1) if depot_match else MissingValue.UNKNOWN, pots=tuple(pots),
            evidence_ids=tuple(evidence_id for state in pots for evidence_id in state.evidence_ids)),)

    def _attributes(self, document, handler, ev):
        """V09-Zusatzfelder ohne eigene Kern-DTO-Spalte mit Originalbeleg bewahren."""
        if handler == "jahresdepotauszug":
            values = {}
            for page in document.pages:
                isin = None
                for line in page.text.splitlines():
                    found = STATEMENT_ISIN.search(line)
                    if found:
                        isin = found.group(1)
                        continue
                    custody = re.match(r"^[ \t]*(Verwahrart|Lagerland):\s*(\S.*?)\s*$", line)
                    if custody and isin:
                        field = "custody_type" if custody.group(1) == "Verwahrart" else "custody_country"
                        key = f"position.{isin}.{field}"
                        ev(key, custody.group(0).strip(), page.number)
                        values[key] = custody.group(2)
            return values
        text = document.text
        if handler in {"kauf", "verkauf"}:
            patterns = {
                "order_id": (r"Ordernummer\s+([0-9.]+)", 1),
                "venue": (r"Handelsplatz\s+(\S[^\n]*?)\s*(?:\n|$)", 1),
                "execution_time": (r"Ausführungstag(?:\s*/\s*-zeit)?\s+" + DAY + r"\s+um\s+(\d{2}:\d{2}:\d{2})", 1),
            }
            title = re.search(r"Wertpapierabrechnung\s+(?:Kauf|Verkauf)[^\n]*", text)
            values = self._matched_attributes(text, patterns, ev)
            if "venue" in values:
                values["venue"] = " ".join(values["venue"].split())
            if title:
                if "Sparplan" in title.group(0):
                    ev("order_subtype", title.group(0))
                    values["order_subtype"] = "sparplan"
                elif "Wiederanlage" in title.group(0):
                    ev("order_subtype", title.group(0))
                    values["order_subtype"] = "wiederanlage"
            return values
        if handler == "vorabpauschale":
            return self._matched_attributes(
                text,
                {
                    "per_unit": (r"Vorabpauschale\s+(?:pro|per)\s+Stück\s+(?:EUR\s+)?(" + AMOUNT + r")", 1),
                    "taxable_income": (r"KapSt-pflichtiger\s+Kapitalertrag\s+(" + AMOUNT + r")\s+EUR", 1),
                    "partial_exemption_amount": (r"Teilfreistellung[^\n]*?(" + AMOUNT + r")\s+EUR", 1),
                    "allowance_before": (r"Sparer-Pauschbetrag\s+vor\s+Ertrag\s+(" + AMOUNT + r")\s+EUR", 1),
                    "allowance_after": (r"Sparer-Pauschbetrag\s+nach\s+Ertrag\s+(" + AMOUNT + r")\s+EUR", 1),
                },
                ev,
            )
        if handler != "dividendengutschrift":
            return {}
        patterns = {
            "quantity": (r"Nominale\s+(" + QTY + r")\s+Stück", 1),
            "ex_date": (r"Ex-Tag\s+(" + DAY + r")", 1),
            "pay_date": (r"Zahltag\s+(" + DAY + r")", 1),
            "per_share_amount": (r"(?:Zins-/Dividendensatz|Ertragsausschüttung\s+per\s+Stück)\s+([0-9.]+,\d+)\s+[A-Z]{3}", 1),
            "per_share_currency": (r"(?:Zins-/Dividendensatz|Ertragsausschüttung\s+per\s+Stück)\s+[0-9.]+,\d+\s+([A-Z]{3})", 1),
            "gross_income": (r"Brutto\s+[A-Z]{3}\s+(" + AMOUNT + r")", 1),
            "gross_currency": (r"Brutto\s+([A-Z]{3})\s+" + AMOUNT, 1),
            "fx_rate": (r"Umg\.\s*z\.\s*Dev\.-Kurs\s*\(([0-9.,]+)\)", 1),
            "withholding_tax": (r"QuSt\s+[\d,]+\s*%\s*\(EUR\s+(" + AMOUNT + r")\)", 1),
            "taxable_income": (r"KapSt-pflichtiger\s+Kapitalertrag\s+(" + AMOUNT + r")\s+EUR", 1),
            "creditable_withholding": (r"Anrechenbare\s+ausländische\s+Quellensteuer\s+(" + AMOUNT + r")\s+EUR", 1),
            "allowance_before": (r"Sparer-Pauschbetrag\s+vor\s+Ertrag\s+(" + AMOUNT + r")\s+EUR", 1),
            "allowance_after": (r"Sparer-Pauschbetrag\s+nach\s+Ertrag\s+(" + AMOUNT + r")\s+EUR", 1),
            "withholding_pot_before": (r"Verrechnungstopf\s+ausländ\.\s+Quellenst\.\s+vor\s+Ertrag\s+(" + AMOUNT + r")\s+EUR", 1),
            "withholding_pot_after": (r"Verrechnungstopf\s+ausländ\.\s+Quellenst\.\s+nach\s+Ertrag\s+(" + AMOUNT + r")\s+EUR", 1),
        }
        values = self._matched_attributes(text, patterns, ev)
        title = re.search(r"(?m)^\s*Ertragsgutschrift\s*$", text)
        if title:
            ev("income_kind", title.group(0).strip())
            values["income_kind"] = "ertragsausschuettung"
        if values.get("gross_currency") and values["gross_currency"] != "EUR" and values.get("fx_rate"):
            values["original_amount"] = values["gross_income"]
            values["original_currency"] = values["gross_currency"]
        return values

    @staticmethod
    def _matched_attributes(text, patterns, ev):
        values = {}
        for field, (pattern, group) in patterns.items():
            match = re.search(pattern, text)
            if match:
                ev(field, match.group(0))
                values[field] = match.group(group)
        return values

    def _event(self, document, handler, depot_id, ev):
        text = document.text
        total_pattern = TOTALS[handler]
        located = [(page, match) for page in document.pages for match in total_pattern.finditer(page.text)]
        if len(located) != 1:
            raise ValueError("Genau ein ING-Abrechnungsbetrag pro PDF erwartet")
        total_page, total = located[0]
        total_ev, _ = ev("settlement", total.group(0), total_page.number)
        if handler == "steuerverrechnung":
            return self._tax_settlement(document, total, total_ev, depot_id, ev), ()
        if total.group(1) != "EUR":
            raise ValueError("ING-Abrechnung nicht in EUR")
        sec = required(SECURITY, text, "ISIN/WKN")
        isin, wkn = sec.group(1, 2)
        if not valid_isin(isin):
            raise ValueError("Ungültige ING-ISIN")
        name = " ".join(required(NAME, text, "Wertpapierbezeichnung").group(1).split())
        iban = required(IBAN, text, "Abrechnungs-IBAN")
        account = "IBAN " + re.sub(r"\s+", "", iban.group(1))
        valued = VALUTA.search(text)
        if valued is None and handler == "vorabpauschale":
            valued = re.search(r"Zahltag\s+(" + DAY + r")", text)  # 4.40: Mitteilung ohne Valuta, Stichtag = Zahltag
        if valued is None:
            raise ValueError("ING-Valuta fehlt")
        value_date = day(valued.group(1))
        amount = number(total.group(2))
        sec_ev, _ = ev("security", sec.group(0))
        iban_ev, _ = ev("account", iban.group(0))
        value_ev, _ = ev("value_date", valued.group(0))
        reference = REFERENCE.search(text)
        ref_ev = ev("reference", reference.group(0))[0] if reference else None
        ref = reference.group(1).strip() if reference else None
        quantity_pattern = r"Nominale\s+(?:Stück\s+)?(" + QTY + r")\s*(?:Stück)?"
        quantity_match = required(quantity_pattern, text, "Stückzahl")
        quantity = number(quantity_match.group(1))
        if quantity <= 0:
            raise ValueError("ING-Stückzahl muss positiv sein")
        qty_ev, _ = ev("quantity", quantity_match.group(0))
        order_identity = re.search(r"Ordernummer\s+([0-9.]+)", text)
        identity = order_identity.group(1) if order_identity else (account, isin, value_date, amount, quantity)
        event_id = stable_id("event", "ing", handler, depot_id or account, identity, isin)
        cash_id = stable_id("cash", event_id)
        sign = -1 if handler == "kauf" or (handler == "vorabpauschale" and "Lasten" in total.group(0)) else 1
        cash = CashMovement(
            cash_id,
            event_id,
            sign * amount,
            "EUR",
            CashStatus.EXPECTED,
            account_ref=account,
            evidence_ids=(total_ev, iban_ev),
            status_evidence_ids=(total_ev,),
            value_date=value_date,
            value_date_evidence_ids=(value_ev,),
            movement_type={
                "kauf": CashMovementType.SECURITY_BUY,
                "verkauf": CashMovementType.SECURITY_SELL,
                "dividendengutschrift": CashMovementType.DIVIDEND_CREDIT,
                "vorabpauschale": CashMovementType.TAX_DEBIT,
            }[handler],
        )
        if handler in {"kauf", "verkauf"}:
            return self._trade(
                document, handler, event_id, depot_id, name, isin, wkn, quantity, value_date, amount, cash, sec_ev, qty_ev, total_ev, value_ev, ref, ref_ev, ev
            )
        if handler == "dividendengutschrift":
            return self._dividend(
                document, event_id, depot_id, name, isin, wkn, quantity, value_date, amount, cash, sec_ev, qty_ev, total_ev, value_ev, ref, ref_ev, ev
            )
        return self._advance(
            document, event_id, depot_id, name, isin, wkn, quantity, value_date, amount, cash, sec_ev, qty_ev, total_ev, value_ev, ref, ref_ev, ev
        )

    def _trade(
        self, document, handler, event_id, depot_id, name, isin, wkn, quantity, valued, amount, cash, sec_ev, qty_ev, total_ev, value_ev, ref, ref_ev, ev
    ):
        text = document.text
        order = required(r"Ordernummer\s+([0-9.]+)", text, "Ordernummer")
        execution = required(r"Ausführungstag(?:\s*/\s*-zeit)?\s+(" + DAY + r")", text, "Ausführungstag")
        traded = day(execution.group(1))
        order_ev, _ = ev("order", order.group(0))
        execution_ev, _ = ev("trade_date", execution.group(0))
        gross_match = re.search(r"Kurswert\s+EUR\s+(" + AMOUNT + r")", text)
        price_match = re.search(r"\bKurs(?:[ \t]*\([^)\n]*\))?\s+EUR\s+(" + AMOUNT + r")", text)
        gross = number(gross_match.group(1)) if gross_match else None
        price = number(price_match.group(1)) if price_match else None
        gross_ev = ev("market_value", gross_match.group(0))[0] if gross_match else None
        price_ev = ev("price", price_match.group(0))[0] if price_match else None
        issues = []
        if gross is not None and price is not None and abs(price * quantity - gross) > Decimal("0.02"):
            issues.append(self._issue(document, event_id, "ING_KURS_ABWEICHUNG", "Kurs mal Stückzahl passt nicht zum Kurswert; Original prüfen", gross_ev))
        components, tax_evs = self._taxes(text, ev)
        if not components and handler == "verkauf":
            zero_evs = self._sale_zero_tax_evidence(text, ev)
            if zero_evs:
                # 0.70.0: kein Steuerabzug laut Beleg → KapSt und Soli belegt 0 (Kirchensteuer bleibt offen, nicht genannt).
                components = (TaxComponent("CAPITAL_GAINS_TAX", Decimal("0"), "EUR", zero_evs),
                              TaxComponent("SOLIDARITY_SURCHARGE", Decimal("0"), "EUR", zero_evs))
                tax_evs = zero_evs
        tax_total = sum((item.amount for item in components), Decimal())
        fees = None
        fee_events = ()
        if gross is not None:
            diff = amount - gross if handler == "kauf" else gross - amount
            fees = diff - tax_total
            if diff < 0 or fees < 0:
                raise ValueError("ING-Endbetrag, Kurswert und Steuerkomponenten widersprechen sich")
            if fees:
                fee_match = re.search(r"Provision\s+EUR\s+(" + AMOUNT + r")", text)
                fee_ev = ev("fee", fee_match.group(0))[0] if fee_match else gross_ev
                fee_events = (
                    FeeEvent(
                        stable_id("fee", event_id),
                        "trading",
                        "provision" if fee_match else "entgelt",
                        fees,
                        "EUR",
                        traded,
                        FeeEffect.INCLUDED_IN_SETTLEMENT,
                        document.document_id,
                        "ing",
                        depot_id=depot_id,
                        transaction_id=event_id,
                        cash_movement_id=cash.movement_id,
                        evidence_ids=(fee_ev,),
                    ),
                )
                issues.append(
                    self._issue(
                        document, event_id, "ING_ENTGELT_UEBERNOMMEN", "Endbetrag weicht vom Kurswert ab; nach Steuerabzug als Entgelt übernommen", fee_ev
                    )
                )
            elif tax_total:
                issues.append(
                    self._issue(document, event_id, "ING_STEUER_UEBERNOMMEN", "Endbetragsabweichung ist vollständig durch Steuern belegt", tax_evs[0])
                )
        tax_events = self._tax_event(event_id, depot_id, isin, traded, valued, cash.movement_id, components, tax_evs, "TRADE_TAX")
        if handler == "verkauf":
            tax_events = self._sale_tax_details(text, event_id, depot_id, isin, traded, valued, tax_events, ev)
        trade = SecurityTrade(
            stable_id("trade", event_id),
            event_id,
            "BUY" if handler == "kauf" else "SELL",
            security_name=name,
            isin=isin,
            wkn=wkn,
            quantity=quantity,
            trade_date=traded,
            value_date=valued,
            price=price if price is not None else MissingValue.UNKNOWN,
            price_currency="EUR" if price is not None else MissingValue.UNKNOWN,
            market_value=gross if gross is not None else MissingValue.UNKNOWN,
            gross_amount=gross if gross is not None else MissingValue.UNKNOWN,
            settlement_amount=amount,
            settlement_currency="EUR",
            depot_id=depot_id,
            evidence_ids=tuple(x for x in (qty_ev, gross_ev, price_ev, total_ev, execution_ev) if x),
        )
        movement = SecurityMovement(stable_id("security", event_id), event_id, isin, quantity if handler == "kauf" else -quantity, (qty_ev,), depot_id)
        event = FinancialEvent(
            event_id,
            document.document_id,
            "BUY" if handler == "kauf" else "SELL",
            traded,
            cash_movements=(cash,),
            security_movements=(movement,),
            trades=(trade,),
            fee_events=fee_events,
            tax_events=tax_events,
            evidence_ids=tuple(x for x in (sec_ev, qty_ev, total_ev, value_ev, order_ev, execution_ev, gross_ev, price_ev, ref_ev, *tax_evs) if x),
            security_name=name,
            security_wkn=wkn,
            security_isin=isin,
            security_identity_evidence_ids=(sec_ev,),
            bank_reference=ref or MissingValue.UNKNOWN,
            bank_reference_status="RECOGNIZED" if ref else "MISSING",
            bank_reference_evidence_ids=(ref_ev,) if ref_ev else (),
        )
        if gross is None:
            issues.append(self._issue(document, event_id, "ING_KURSWERT_FEHLT", "Kurswert fehlt; Entgelt nicht prüfbar", total_ev))
        return event, tuple(issues)

    @staticmethod
    def _sale_zero_tax_evidence(text, ev):
        """0.70.0 (Nutzerauftrag 19.12.2026): Verkauf ohne Steuerzeile, bei dem der Beleg belegt, dass nichts zu versteuern
        war – Fundstellen oder ``None``:

        * Veräußerungsverlust nach Differenzmethode (< 0), mit dem Verrechnungstopf Aktien verrechnet, ohne positiven
          KapSt-pflichtigen Kapitalertrag und ohne Bemessungsgrundlage;
        * KapSt-pflichtiger Kapitalertrag > 0, vollständig durch „Mit Verrechnungstopf Aktien/Allgemein verrechnet“ und
          „Mit Sparer-Pauschbetrag verrechnet“ (je negativ) gedeckt, ohne Bemessungsgrundlage für KapSt.
        Jede Angabe muss genau einmal vorkommen; sonst ``None`` (keine erfundene 0)."""
        if re.search(r"Bemessungsgrundlage\s+für\s+KapSt", text):
            return None
        taxable = list(re.finditer(r"KapSt-pflichtiger\s+Kapitalertrag\s+(-?" + AMOUNT + r")\s+EUR", text))
        if len(taxable) > 1:
            return None
        stock = list(re.finditer(r"(?m)^[ \t]*Veräußerungs(gewinn|verlust)[ \t]+nach[ \t]+Differenzmethode[ \t]+(-?"
                                 + AMOUNT + r")[ \t]+EUR[ \t]*$", text))
        if not taxable:
            if (len(stock) == 1 and stock[0].group(1) == "verlust" and number(stock[0].group(2)) < 0
                    and len(re.findall(r"Mit[ \t]+Verrechnungstopf[ \t]+Aktien[ \t]+verrechnet", text)) == 1):
                return (ev("realized_loss", stock[0].group(0).strip())[0],)
            return None
        value = number(taxable[0].group(1))
        if value <= 0:
            return None
        offsets, covered = [], Decimal()
        for label, pot in ((r"Mit\s+Verrechnungstopf\s+Aktien\s+verrechnet", True), (r"Mit\s+Verrechnungstopf\s+Allgemein\s+verrechnet", True),
                           (r"Mit\s+Sparer-Pauschbetrag\s+verrechnet", False)):
            found = list(re.finditer(label + r"\s+(-?" + AMOUNT + r")\s+EUR", text))
            if len(found) > 1:
                return None
            for item in found:
                amount = number(item.group(1))
                # Verlusttöpfe stehen negativ; der Pauschbetrag steht auf Verkaufsabrechnungen ohne Vorzeichen.
                if amount == 0 or (pot and amount > 0):
                    return None
                covered += abs(amount)
                offsets.append(item)
        if not offsets or covered != value:
            return None
        return (ev("taxable_income", taxable[0].group(0))[0], *(ev("loss_offset", item.group(0))[0] for item in offsets))

    def _sale_tax_details(self, text, event_id, depot_id, isin, traded, valued, tax_events, ev):
        """ING I2 (11. Dezember 2026): Steuerangaben der Verkaufsabrechnung – steuerpflichtiger Kapitalertrag, mit dem
        Sparer-Pauschbetrag verrechneter Betrag und angerechnete ausländische Quellensteuer, je mit Fundstelle. Ein Gewinn
        ohne Steuerabzug ergibt eine Steuerinformation. Die Differenzmethode liefert bei belegten Aktiengeschäften
        den Gewinn oder Verlust vor Verrechnung."""
        taxable = re.findall(r"KapSt-pflichtiger\s+Kapitalertrag\s+(-?" + AMOUNT + r")\s+EUR", text)
        offset = re.findall(r"Mit\s+Sparer-Pauschbetrag\s+verrechnet\s+(-?" + AMOUNT + r")\s+EUR", text)
        credited = re.findall(r"Auf\s+Kapitalertrag\s+angerechn\.\s+ausl\.\s+QuSt\s+(-?" + AMOUNT + r")\s+EUR", text)
        if len(taxable) > 1 or len(offset) > 1 or len(credited) > 1:
            return tax_events  # mehrdeutig: nichts übernehmen

        def found(pattern, field):
            match = re.search(pattern, text)
            return ev(field, match.group(0))[0]

        details = {}
        stock_result = list(re.finditer(
            r"(?m)^[ \t]*Veräußerungs(gewinn|verlust)[ \t]+nach[ \t]+Differenzmethode[ \t]+(-?"
            + AMOUNT + r")[ \t]+EUR[ \t]*$", text))
        if len(stock_result) == 1 and re.search(r"Mit[ \t]+Verrechnungstopf[ \t]+Aktien[ \t]+verrechnet", text):
            proof = stock_result[0]
            basis = number(proof.group(2))
            if (proof.group(1) == "verlust") == (basis < 0):
                details["assessment_basis"] = basis
                details["assessment_basis_evidence_ids"] = (ev("assessment_basis", proof.group(0))[0],)
        if taxable:
            details["taxable_amount"] = number(taxable[0])
            details["taxable_basis"] = number(taxable[0])
        if offset:
            details["exemption_order_used"] = abs(number(offset[0]))
            details["exemption_order_used_evidence_ids"] = (found(r"Mit\s+Sparer-Pauschbetrag\s+verrechnet[^\n]*", "exemption_order_used"),)
        if credited:
            details["creditable_foreign_tax"] = abs(number(credited[0]))
            details["creditable_foreign_tax_evidence_ids"] = (found(r"Auf\s+Kapitalertrag\s+angerechn\.[^\n]*", "creditable_foreign_tax"),)
        if not details:
            return tax_events
        taxable_ev = found(r"KapSt-pflichtiger\s+Kapitalertrag[^\n]*", "taxable_income") if taxable else None
        if not tax_events:
            if "assessment_basis" not in details and (not taxable or number(taxable[0]) <= 0):
                return tax_events
            tax_events = (TaxEvent(stable_id("tax", event_id), event_id, "INCOME_TAX_STATUS",
                                   evidence_ids=(taxable_ev,) if taxable_ev else (),
                                   depot_id=depot_id, isin=isin, tax_year=traded.year, booking_date=traded, value_date=valued,
                                   bank_id="ing"),)
        evidence = tuple(dict.fromkeys((*tax_events[0].evidence_ids, *(x for x in (taxable_ev,) if x),
                                        *details.get("assessment_basis_evidence_ids", ()),
                                        *details.get("exemption_order_used_evidence_ids", ()),
                                        *details.get("creditable_foreign_tax_evidence_ids", ()))))
        return (replace(tax_events[0], evidence_ids=evidence, **details),)

    def _taxes(self, text, ev):
        found = []
        for match in TAX_LINE.finditer(text):
            label = match.group(1)
            kind = "CAPITAL_GAINS_TAX" if label.startswith("Kap") else "SOLIDARITY_SURCHARGE" if label.startswith("Soli") else "CHURCH_TAX"
            if number(match.group(2)):
                found.append((kind, number(match.group(2)), ev("tax", match.group(0).strip())[0]))
        found.sort(key=lambda item: TAX_KINDS.index(item[0]))  # stabil: Zeilenfolge je Steuerart bleibt erhalten
        components = tuple(TaxComponent(kind, amount, "EUR") for kind, amount, _ in found)
        return components, tuple(dict.fromkeys(evidence_id for _, _, evidence_id in found))

    def _tax_event(self, event_id, depot_id, isin, booked, valued, cash_id, components, tax_evs, kind, taxable=None):
        if not components:
            return ()
        return (
            TaxEvent(
                stable_id("tax", event_id),
                event_id,
                kind,
                components,
                taxable_basis=taxable,
                cash_movement_id=cash_id,
                evidence_ids=tax_evs,
                depot_id=depot_id,
                isin=isin,
                tax_year=booked.year,
                booking_date=booked,
                value_date=valued,
                bank_id="ing",
                actually_withheld_tax=sum((item.amount for item in components), Decimal()),
            ),
        )

    def _issue(self, document, event_id, code, message, evidence_id):
        return Issue(
            stable_id("issue", document.document_id, code), code, IssueSeverity.WARNING, message, evidence_id, event_id, IssueNature.MISSING_INFORMATION
        )

    def _dividend(self, document, event_id, depot_id, name, isin, wkn, quantity, valued, amount, cash, sec_ev, qty_ev, total_ev, value_ev, ref, ref_ev, ev):
        text = document.text
        withholding = re.search(r"QuSt\s+([\d,]+)\s*%\s*\(EUR\s+(" + AMOUNT + r")\)\s+([A-Z]{3})\s+(" + AMOUNT + r")", text)
        components = (TaxComponent("WITHHOLDING_TAX", number(withholding.group(2)), "EUR"),) if withholding else ()
        tax_ev = ev("withholding_tax", withholding.group(0))[0] if withholding else None
        # 4.39: einbehaltene KapSt/Soli/KiSt der Vorderseite, je Zeile (Gemeinschaftsdepot: „anteilig“ je Inhaber).
        deducted, deducted_evs = [], []
        for line in DIVIDEND_TAX_LINE.finditer(text):
            kind = "CAPITAL_GAINS_TAX" if line.group(1).startswith("Kap") else (
                "SOLIDARITY_SURCHARGE" if line.group(1).startswith("Soli") else "CHURCH_TAX")
            deducted.append(TaxComponent(kind, number(line.group(2)), "EUR"))
            deducted_evs.append(ev(f"withheld_{kind.lower()}", line.group(0).strip())[0])
        components = components + tuple(deducted)
        tax_ev = tax_ev or (deducted_evs[0] if deducted_evs else None)
        taxable = re.search(r"KapSt-pflichtiger\s+Kapitalertrag\s+(" + AMOUNT + r")\s+EUR", text)
        taxable_ev = ev("taxable_income", taxable.group(0))[0] if taxable else None
        # 4.43: Rückseite – mit dem Sparer-Pauschbetrag (Freistellungsauftrag) verrechneter Betrag.
        offset = re.search(r"Mit\s+Sparer-Pauschbetrag\s+verrechnet\s+-?\s*(" + AMOUNT + r")\s+EUR", text)
        offset_ev = ev("exemption_order_used", offset.group(0))[0] if offset else None
        used, used_evs = (number(offset.group(1)), (offset_ev,)) if offset else allowance_used(text, ev)
        if (taxable and offset and not deducted and number(taxable.group(1)) > 0
                and number(offset.group(1)) == number(taxable.group(1))):
            # 4.43 (Nutzerentscheidung 20.11.2026): voll mit dem Pauschbetrag verrechnet und kein Steuerabzug ausgewiesen
            # → KapSt und Soli sind belegt 0 (Fundstelle: Verrechnungszeile). Kirchensteuer bleibt offen (nicht genannt).
            components = components + (TaxComponent("CAPITAL_GAINS_TAX", Decimal("0"), "EUR", (offset_ev,)),
                                       TaxComponent("SOLIDARITY_SURCHARGE", Decimal("0"), "EUR", (offset_ev,)))
            tax_ev = tax_ev or offset_ev
        elif not deducted and not withholding:
            # 0.69.4 (Nutzerauftrag 19.12.2026): Bemessungsgrundlage vor QuSt vollständig mit angerechneter ausländischer
            # Quellensteuer (Verrechnungstopf) gedeckt und kein Steuerabzug ausgewiesen → KapSt und Soli belegt 0
            # (Fundstellen: beide Rückseitenzeilen). Kirchensteuer bleibt offen (nicht genannt).
            basis = re.search(r"Bemessungsgrundlage\s+für\s+KapSt\s+vor\s+QuSt\s+(" + AMOUNT + r")\s+EUR", text)
            credited = re.search(r"Auf\s+Kapitalertrag\s+angerechn\.\s+ausl\.\s+QuSt\s+(" + AMOUNT + r")\s+EUR", text)
            if basis and credited and number(basis.group(1)) > 0 and number(basis.group(1)) == number(credited.group(1)):
                credit_evs = (ev("assessment_basis_before_withholding", basis.group(0))[0],
                              ev("credited_foreign_withholding", credited.group(0))[0])
                components = components + (TaxComponent("CAPITAL_GAINS_TAX", Decimal("0"), "EUR", credit_evs),
                                           TaxComponent("SOLIDARITY_SURCHARGE", Decimal("0"), "EUR", credit_evs))
                tax_ev = tax_ev or credit_evs[0]
            else:
                # 0.70.0 (Nutzerauftrag 19.12.2026): Die Gutschrift erfolgt laut Beleg ausdrücklich steuerfrei (z. B.
                # verzinste Barabfindung, „tarifbesteuert“) und kein Steuerabzug ist ausgewiesen → KapSt und Soli belegt 0
                # (Fundstelle: Hinweiszeile). Kirchensteuer bleibt offen (nicht genannt).
                exempt = re.findall(r"Die\s+Gutschrift\s+erfolgt\s+steuerfrei", text)
                if len(exempt) == 1:
                    exempt_ev = (ev("tax_exempt_credit", re.search(r"Die\s+Gutschrift\s+erfolgt\s+steuerfrei[^\n]*", text).group(0))[0],)
                    components = components + (TaxComponent("CAPITAL_GAINS_TAX", Decimal("0"), "EUR", exempt_ev),
                                               TaxComponent("SOLIDARITY_SURCHARGE", Decimal("0"), "EUR", exempt_ev))
                    tax_ev = tax_ev or exempt_ev[0]
        taxes = self._tax_event(
            event_id,
            depot_id,
            isin,
            valued,
            valued,
            cash.movement_id,
            components,
            tuple(dict.fromkeys(x for x in (tax_ev, *deducted_evs, taxable_ev, offset_ev) if x)),
            "WITHHOLDING_TAX" if components else "INCOME_TAX_STATUS",
            number(taxable.group(1)) if taxable else None,
        )
        if taxes and (taxable or used is not None):
            # 4.43: Rückseite als Steuerdetails (Grundlage, verrechneter Freistellungsauftrag) mit eigener Fundstelle.
            # ING I1: ohne Verrechnungszeile Verbrauch = Stand vor − nach Ertrag (beide Fundstellen).
            taxes = (replace(taxes[0],
                             taxable_amount=number(taxable.group(1)) if taxable else MissingValue.UNKNOWN,
                             exemption_order_used=used if used is not None else MissingValue.UNKNOWN,
                             exemption_order_used_evidence_ids=used_evs),)
        if taxes and amount > 0:
            # 4.44 (20.11.2026, Nutzer ohne Präferenz → empfohlene Variante): Ertrag in EUR vor deutschen Steuern =
            # Gesamtbetrag zu Ihren Gunsten + ausgewiesene KapSt/Soli/KiSt (wie comdirect „Zu Ihren Gunsten vor Steuern“,
            # nach ausländischer Quellensteuer). Nur aus belegten Zeilen; ohne Gesamtbetrag kein Wert.
            taxes = (replace(taxes[0], gross_income=amount + sum((item.amount for item in deducted), Decimal())),)
        if taxable and not taxes:
            taxes = (
                TaxEvent(
                    stable_id("tax", event_id),
                    event_id,
                    "INCOME_TAX_STATUS",
                    taxable_basis=number(taxable.group(1)),
                    taxable_amount=number(taxable.group(1)),
                    exemption_order_used=used if used is not None else MissingValue.UNKNOWN,
                    exemption_order_used_evidence_ids=used_evs,
                    evidence_ids=tuple(x for x in (taxable_ev, *used_evs) if x),
                    depot_id=depot_id,
                    isin=isin,
                    tax_year=valued.year,
                    booking_date=valued,
                    value_date=valued,
                    bank_id="ing",
                ),
            )
        if taxes:
            if taxable and len(re.findall(r"KapSt-pflichtiger[ 	]+Kapitalertrag", text)) == 1:
                taxes = (replace(taxes[0], assessment_basis=number(taxable.group(1)),
                                 assessment_basis_evidence_ids=(taxable_ev,)),)
            # 4.46 (Nachtrag): Zufluss = Valuta der Gutschrift, damit der Freistellungsverbrauch zeitlich einzuordnen ist.
            taxes = (replace(taxes[0], accrual_date=valued, accrual_date_evidence_ids=(value_ev,) if value_ev else (),
                             tax_year=valued.year, tax_year_evidence_ids=(value_ev,) if value_ev else ()),)
            # ING I3: Teilfreistellungssatz einer Fondsausschüttung, nur wenn genau ein Satz gedruckt ist.
            rates = set(re.findall(r"abzgl\.\s+Teilfreistellungsbetrag\s+(\d{1,3},\d{2})\s*%", text))
            if len(rates) == 1:
                rate_match = re.search(r"abzgl\.\s+Teilfreistellungsbetrag\s+\d{1,3},\d{2}\s*%[^\n]*", text)
                taxes = (replace(taxes[0], partial_exemption_rate=number(rates.pop()) / Decimal(100),
                                 evidence_ids=(*taxes[0].evidence_ids, ev("partial_exemption", rate_match.group(0).strip())[0])),)
            # 4.47: anrechenbare ausländische Quellensteuer der Rückseite (Steuerwert, keine Zahlung).
            creditable = re.search(r"Anrechenbare\s+ausländische\s+Quellensteuer\s+(" + AMOUNT + r")\s+EUR", text)
            if creditable:
                creditable_ev = ev("creditable_foreign_tax", creditable.group(0))[0]
                taxes = (replace(taxes[0], creditable_foreign_tax=number(creditable.group(1)),
                                 creditable_foreign_tax_evidence_ids=(creditable_ev,)),)
        gross = re.search(r"Brutto\s+([A-Z]{3})\s+(" + AMOUNT + r")", text)
        fx = re.search(r"Umg\.\s*z\.\s*Dev\.-Kurs\s*\(([0-9.,]+)\)", text)
        issues = []
        subtotal = re.search(r"Zwischensumme\s+([A-Z]{3})\s+(" + AMOUNT + r")", text)
        deducted_total = sum((item.amount for item in deducted), Decimal())
        if subtotal and fx and abs(number(subtotal.group(2)) / number(fx.group(1)) - deducted_total - amount) > Decimal("0.015"):
            subtotal_ev = ev("subtotal", subtotal.group(0))[0]
            issues.append(
                self._issue(
                    document, event_id, "ING_FX_ZWISCHENSUMME", "Gesamtbetrag passt nicht zu Zwischensumme und Devisenkurs; Original prüfen", subtotal_ev
                )
            )
        if gross and gross.group(1) != "EUR" and fx:
            expected = number(gross.group(2)) / number(fx.group(1))
            if abs(expected - amount - sum((x.amount for x in components), Decimal())) > Decimal("0.02"):
                issues.append(
                    self._issue(document, event_id, "ING_FX_ABWEICHUNG", "Brutto, Devisenkurs und Quellensteuer weichen vom Gesamtbetrag ab", total_ev)
                )
        if re.search(r"automatisch\s+wieder\s+an", text):
            issues.append(self._issue(document, event_id, "ING_WIEDERANLAGE", "Wiederanlage separat belegt; keinen zweiten Cashflow erzeugen", total_ev))
        event = FinancialEvent(
            event_id,
            document.document_id,
            "DIVIDEND",
            valued,
            cash_movements=(cash,),
            tax_events=taxes,
            evidence_ids=tuple(x for x in (sec_ev, qty_ev, total_ev, value_ev, tax_ev, taxable_ev, ref_ev) if x),
            security_name=name,
            security_wkn=wkn,
            security_isin=isin,
            security_identity_evidence_ids=(sec_ev,),
            bank_reference=ref or MissingValue.UNKNOWN,
            bank_reference_status="RECOGNIZED" if ref else "MISSING",
            bank_reference_evidence_ids=(ref_ev,) if ref_ev else (),
        )
        return event, tuple(issues)

    def _advance(self, document, event_id, depot_id, name, isin, wkn, quantity, valued, amount, cash, sec_ev, qty_ev, total_ev, value_ev, ref, ref_ev, ev):
        text = document.text
        # 4.40: ältere Mitteilung ohne Belastung nennt keinen Satz je Stück, nur „Vorabpauschale gem. … EUR x“.
        per_unit = (re.search(r"Vorabpauschale\s+(?:pro|per)\s+Stück\s+(?:EUR\s+(" + AMOUNT + r")|(" + AMOUNT + r")\s+EUR)", text)
                    or re.search(r"Vorabpauschale\s+gem\.[^\n]*?EUR\s+(-?" + AMOUNT + r")", text))
        if per_unit is None:
            raise ValueError("ING-Beleg: Vorabpauschale je Stück fehlt oder ist mehrdeutig")
        # Korrekturmitteilung: negative Vorabpauschale (Vorzeichen bleibt erhalten).
        taxable = re.search(r"KapSt-pflichtiger\s+Kapitalertrag\s+(?:(-?" + AMOUNT + r")\s+EUR|EUR\s+(-?" + AMOUNT + r"))", text)
        if taxable is None:
            raise ValueError("ING-Beleg: steuerpflichtiger Ertrag fehlt oder ist mehrdeutig")
        components, tax_evs = self._taxes(text, ev)
        charged = cash.amount < 0
        if charged and abs(sum((x.amount for x in components), Decimal()) - amount) > Decimal("0.01"):
            raise ValueError("ING-Steuerkomponenten passen nicht zur Vorabpauschalen-Belastung")
        unit_ev = ev("advance_per_unit", per_unit.group(0))[0]
        basis_ev = ev("taxable_basis", taxable.group(0))[0]
        taxes = self._tax_event(
            event_id, depot_id, isin, valued, valued, cash.movement_id, components, (*tax_evs, unit_ev, basis_ev), "ADVANCE_TAX", number(taxable.group(1) or taxable.group(2))
        )
        if not taxes:
            # 4.40: Vorabpauschale ohne Steuerabzug (Sparer-Pauschbetrag verrechnet): Steuerinformation ohne Geld.
            taxes = (
                TaxEvent(
                    stable_id("tax", event_id),
                    event_id,
                    "ADVANCE_TAX",
                    taxable_basis=number(taxable.group(1) or taxable.group(2)),
                    evidence_ids=(unit_ev, basis_ev),
                    depot_id=depot_id,
                    isin=isin,
                    tax_year=valued.year,
                    booking_date=valued,
                    value_date=valued,
                    bank_id="ing",
                ),
            )
        # 4.46: steuerliche Angaben der Vorabpauschale – Grundlage und mit dem Sparer-Pauschbetrag verrechneter Betrag
        # (Freistellungsverbrauch), Zufluss = Zahltag/Valuta; ohne Verrechnungszeile bleibt der Verbrauch unbekannt.
        offset = re.search(r"Mit\s+Sparer-Pauschbetrag\s+verrechnet\s+(-?" + AMOUNT + r")\s+EUR", text)
        offset_ev = ev("exemption_order_used", offset.group(0))[0] if offset else None
        taxable_value = number(taxable.group(1) or taxable.group(2))
        if offset is None and taxable_value == 0:
            # Vorabpauschale 0,00 („keine Steuerbelastung“): ohne steuerpflichtigen Ertrag wird nichts verrechnet.
            offset_ev = basis_ev
        state_used, state_evs = allowance_used(text, ev) if offset is None and taxable_value != 0 else (None, ())
        # 4.48: Vorabpauschale vor Teilfreistellung und Teilfreistellungssatz, soweit ausgewiesen (keine Berechnung).
        # ING I4: auch älteres Format „… InvStG EUR x“ und Korrekturen mit Minus (Vorzeichen bleibt).
        advance = re.search(r"Vorabpauschale\s+gem\.\s+§\s*18\s+InvStG\s+(?:(-?" + AMOUNT + r")\s+EUR|EUR\s+(-?" + AMOUNT + r"))", text)
        partial = re.search(r"Teilfreistellungsbetrag\s+(\d{1,3},\d{2})\s*%", text)
        extra_evs = tuple(ev(field, match.group(0))[0] for field, match in (("advance_tax_base", advance), ("partial_exemption", partial)) if match)
        taxes = (replace(
            taxes[0],
            advance_before_partial_exemption=number(advance.group(1) or advance.group(2)) if advance else MissingValue.UNKNOWN,
            partial_exemption_rate=number(partial.group(1)) / Decimal(100) if partial else MissingValue.UNKNOWN,
            evidence_ids=(*taxes[0].evidence_ids, *extra_evs),
            taxable_amount=taxable_value,
            assessment_basis=taxable_value if len(re.findall(r"KapSt-pflichtiger[ 	]+Kapitalertrag", text)) == 1 else MissingValue.UNKNOWN,
            assessment_basis_evidence_ids=(basis_ev,) if len(re.findall(r"KapSt-pflichtiger[ 	]+Kapitalertrag", text)) == 1 else (),
            exemption_order_used=(-number(offset.group(1)) if offset else Decimal("0") if taxable_value == 0
                                  else state_used if state_used is not None else MissingValue.UNKNOWN),
            exemption_order_used_evidence_ids=(offset_ev,) if offset_ev else state_evs,
            accrual_date=valued, accrual_date_evidence_ids=(value_ev,) if value_ev else (),
            tax_year=valued.year, tax_year_evidence_ids=(value_ev,) if value_ev else (),
        ),)
        event = FinancialEvent(
            event_id,
            document.document_id,
            "ADVANCE_TAX",
            valued,
            cash_movements=(cash,) if amount else (),  # 4.40: keine Geldbewegung bei 0,00
            tax_events=taxes,
            evidence_ids=tuple(x for x in (sec_ev, qty_ev, total_ev, value_ev, ref_ev, unit_ev, basis_ev, *tax_evs) if x),
            security_name=name,
            security_wkn=wkn,
            security_isin=isin,
            security_identity_evidence_ids=(sec_ev,),
            bank_reference=ref or MissingValue.UNKNOWN,
            bank_reference_status="RECOGNIZED" if ref else "MISSING",
            bank_reference_evidence_ids=(ref_ev,) if ref_ev else (),
        )
        return event, ()

    def _cost_report(self, document, detection):
        """4.68: ING-Kostenaufstellung (MiFID II ex post) je Depot und Wertpapier.

        Je Ebene muss gelten: Wertpapierdienstleistungs- + Fremdwährungs- + Produktkosten = Gesamtkosten. Zuwendungen sind
        darin enthalten und werden nicht addiert. Unbekannte Kostenzeilen führen zum Fehler statt zu geratenen Werten."""
        text, handler, evidence = document.text, detection.handler_id, []

        def ev(field, match):
            excerpt = match.group(0).strip()
            source = next((page for page in document.pages if excerpt in page.text), None)
            if source is None:
                raise ValueError(f"ING-Evidence fehlt auf der Originalseite: {field}")
            identity = stable_id("evidence", document.document_id, source.number, field, excerpt, match.start())
            if not any(item.evidence_id == identity for item in evidence):
                evidence.append(Evidence(identity, document.document_id, source.number, field, excerpt, f"page:{source.number}",
                                         document.source_hash, self.metadata.plugin_id, handler, self.metadata.version))
            return identity

        def check(values, owner):
            if CostCategory.TOTAL not in values:
                raise ValueError(f"ING-Kostenaufstellung: Gesamtkosten fehlen ({owner})")
            parts = sum((values[k].amount for k in COST_COMPONENTS if k in values), Decimal(0))
            if parts != values[CostCategory.TOTAL].amount:
                raise ValueError(f"ING-Kostenaufstellung: Summe der Kostenarten {parts} ungleich Gesamtkosten "
                                 f"{values[CostCategory.TOTAL].amount} ({owner})")

        def read(block_start, block_end, labels, owner):
            values = {}
            for line in COST_LINE.finditer(text, block_start, block_end):
                found = re.match(r"^(.+?) (" + AMOUNT + r") EUR(?: -?" + AMOUNT + r" ?%)?$", line.group(1))
                category = labels.get(found.group(1)) if found else None
                if category is None:
                    if re.search(r"kosten|zuwendung", line.group(1), re.I) and not COST_IGNORED.match(line.group(1)):
                        raise ValueError(f"ING-Kostenaufstellung: unbekannte Kostenzeile „{line.group(1)[:60]}“ ({owner})")
                    continue
                if category in values:
                    raise ValueError(f"ING-Kostenaufstellung: Kostenart {category.value} doppelt ({owner})")
                values[category] = CostReportLine(category, number(found.group(2)), (ev("cost_line", line),))
            check(values, owner)
            return values

        period = required(COST_PERIOD, text, "Berichtszeitraum")
        depot = required(r"Direkt-Depot Nr\.:?\s+(\d{6,})", text, "Depotnummer")
        overview = required(COST_OVERVIEW, text, "aggregierte Kostenübersicht")
        detail = required(r"(?m)^Detaillierte Kostenübersicht im Berichtszeitraum auf Wertpapierebene\s*$", text,
                          "Kostenübersicht auf Wertpapierebene")
        average = re.search(r"(?m)^Durchschnittlicher Depotbestand im Berichtszeitraum (" + AMOUNT + r") EUR\s*$", text)
        totals = read(overview.end(), detail.start(), COST_TOTAL_LABELS, "Gesamtübersicht")
        heads = list(COST_ISIN.finditer(text, detail.end()))
        if not heads:
            raise ValueError("ING-Kostenaufstellung: keine Wertpapiere auf Wertpapierebene")
        positions = []
        for head in heads:
            stop = COST_POSITION_END.search(text, head.end())
            if stop is None:
                raise ValueError("ING-Kostenaufstellung: Abschluss einer Wertpapierposition fehlt")
            name = re.search(r"(?m)^[ \t]*(\S[^\n]*?)[ \t]*\n\Z", text[: head.start()])
            if name is None:
                raise ValueError("ING-Kostenaufstellung: Wertpapiername fehlt")
            isin, wkn = head.group(1), head.group(2)
            values = read(head.end(), stop.start(), COST_POSITION_LABELS, isin)
            name_match = re.compile(re.escape(name.group(1))).search(text, name.start(1))
            positions.append(CostReportPosition(
                stable_id("cost-position", document.document_id, isin, len(positions)), name.group(1), wkn, isin,
                lines=tuple(values.values()), evidence_ids=(ev("security_name", name_match), ev("security_identity", head))))
        report_id = stable_id("cost-report", "ing", depot.group(1), period.group(1), period.group(2))
        issues = []
        position_total = sum((position_line.amount for position in positions for position_line in position.lines
                              if position_line.category is CostCategory.TOTAL), Decimal(0))
        if position_total != totals[CostCategory.TOTAL].amount:
            issues.append(Issue(stable_id("issue", report_id, "position-total"), "COST_REPORT_POSITIONS_DIFFER", IssueSeverity.WARNING,
                                f"Summe der Wertpapiere {position_total} weicht von den Gesamtkosten {totals[CostCategory.TOTAL].amount} ab.",
                                nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
        report = CostReport(
            report_id, document.document_id, "ing", day(period.group(1)), day(period.group(2)), depot_number=depot.group(1),
            average_invested=number(average.group(1)) if average else MissingValue.UNKNOWN, totals=tuple(totals.values()),
            positions=tuple(positions),
            evidence_ids=tuple(ev(field, match) for field, match in (
                ("document_type", overview), ("period", period), ("depot_number", depot), ("average_invested", average)) if match))
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version), document.document_id,
                              self.metadata.plugin_id, self.metadata.version, handler, evidence=tuple(evidence),
                              issues=tuple(issues), cost_reports=(report,))

    def _loss_offset_addendum(self, document, result):
        """Liest Einzelvorgänge aus dem Zusatzbeleg. Summen und der fiktive Ausgleich sind keine Erträge."""
        types = {
            "Inländ. Dividende": "DIVIDEND", "Ausl.Divid./Gen.sch.": "DIVIDEND", "Investment Ausschütt": "DIVIDEND",
            "Inv. Vorabpauschale": "ADVANCE", "Inv. Vorabpauschale Storno": "ADVANCE",
            "Kursgewinn Aktien": "SELL", "Kursverlust Aktien": "SELL", "Zinsen Einlagen": "INTEREST",
        }
        amount = r"-?" + AMOUNT
        pair = rf"({amount})[ \t]+({amount})"
        row_start = rf"(?m)^[ \t]*({'|'.join(map(re.escape, types))})[ \t]+{pair}[ \t]*"
        row = re.compile(
            row_start + "\n"
            rf"[ \t]*(WKN|Kontonummer)[ \t]+([A-Z\d]+)[ \t]+{pair}[ \t]*\n"
            rf"[ \t]*Buchungsdatum[ \t]+({DAY})[ \t]+({amount})[ \t]*"
            rf"(?:\n[ \t]*Depotnummer[ \t]+(\d+)[ \t]+{pair}[ \t]*"
            rf"(?:\n[ \t]*Beleg-Nr\.[ \t]+(\d+)[ \t]+({amount})[ \t]*)?)?"
        )
        report_year = re.search(r"(?m)^\s*Verrechnungstopfjahr[ \t]+(\d{4})[ \t]*$", document.text)
        if report_year is None:
            raise ValueError("ING-Zusatzbeleg: Verrechnungstopfjahr fehlt")
        tax_year = int(report_year.group(1))
        rows, evidence, issues = [], list(result.evidence), list(result.issues)
        for page in document.pages:
            if not all(label in page.text for label in ("Gewinn Aktien Verlust Aktien", "Ertrag Allgemein Verlust Allgemein")):
                continue
            page_rows = list(row.finditer(page.text))
            if len(page_rows) != len(re.findall(row_start + "$", page.text)):
                issues.append(self._issue(document, None, f"ING_ZUSATZBELEG_ZEILE_{page.number}",
                                          f"Einzelzeile auf Seite {page.number} nicht vollständig erkannt", result.evidence[0].evidence_id))
            for matched in page_rows:
                label, stock_gain, stock_loss, identifier_type, identifier, income, loss, booked, source_tax, depot, _, _, reference, _ = matched.groups()
                kind = types[label]
                identity_ok = (identifier_type == "Kontonummer" and identifier.isdigit()) if kind == "INTEREST" else (
                    identifier_type == "WKN" and re.fullmatch(r"[A-Z0-9]{6}", identifier) and depot is not None)
                ev = stable_id("evidence", document.document_id, page.number, matched.start(), "tax_offset_item")
                evidence.append(Evidence(ev, document.document_id, page.number, "tax_offset_item", matched.group(),
                                         f"page:{page.number}", document.source_hash, self.metadata.plugin_id,
                                         result.handler_id, self.metadata.version))
                # Die Aktien- und allgemeinen Spalten haben unterschiedliche Bedeutung und dürfen nicht addiert werden.
                summed = number(stock_gain) - number(stock_loss) if kind == "SELL" else number(income) - number(loss)
                if not identity_ok or (kind == "SELL" and not reference):
                    issues.append(self._issue(document, None, f"ING_ZUSATZBELEG_IDENTITAET_{page.number}_{matched.start()}",
                                              "Einzelvorgang im Zusatzbeleg ohne vollständige Kennung", ev))
                    continue
                rows.append(dict(kind=kind, label=label, date=day(booked).isoformat(), tax_year=tax_year,
                                 wkn=identifier if depot else None, depot_number=depot, account_number=identifier if not depot else None,
                                 reference=reference, amount=str(summed), source_tax=str(number(source_tax)), evidence_ids=[ev]))
        if not rows:
            raise ValueError("ING-Zusatzbeleg: keine vollständigen Einzelvorgänge erkannt")
        return replace(result, evidence=tuple(evidence), issues=tuple(issues),
                       attributes={**result.attributes, "ing_loss_offset_items": json.dumps(rows, ensure_ascii=False)})

    def _loss_offset(self, document, detection):
        """4.55: ING-Verlustverrechnung (Haupt-Beleg) – Topfstände vor/nach, Steuern je Inhaber und Erstattung.

        Der Beleg nennt Verrechnungstopf und Gegenkonto, keine Depotnummer. Je Steuerart und Inhaber muss gelten:
        bisher einbehalten − Steuerschuld nach Verrechnung = Erstattung; die Summe der Erstattungen ist der ausgewiesene
        Gesamtbetrag. Sonst Fehler statt geratener Werte."""
        text, handler, evidence = document.text, detection.handler_id, []
        amount = r"(-?\d{1,3}(?:\.\d{3})*,\d{2})"

        def ev(field, excerpt):
            source = next((page for page in document.pages if excerpt in page.text), None)
            if source is None:
                raise ValueError(f"ING-Evidence fehlt auf der Originalseite: {field}")
            identity = stable_id("evidence", document.document_id, source.number, field, excerpt)
            if not any(item.evidence_id == identity for item in evidence):
                evidence.append(Evidence(identity, document.document_id, source.number, field, excerpt, f"page:{source.number}",
                                         document.source_hash, self.metadata.plugin_id, handler, self.metadata.version))
            return identity

        pot = required(r"(?m)^\s*Verrechnungstopfnr\.\s+(\d+)\s*$", text, "Verrechnungstopfnummer")
        year = required(r"(?m)^\s*Verrechnungstopfjahr\s+(\d{4})\s*$", text, "Verrechnungstopfjahr")
        run = required(r"Verlustverrechnung vom:\s*(" + DAY + r")\s*/\s*(\d+)", text, "Datum der Verlustverrechnung")
        valued = required(r"(?m)^\s*Valuta\s+(" + DAY + r")\s*$", text, "Valuta")
        account = required(r"(?m)^\s*Gegenkonto\s+(DE\d{2}(?: ?\d{4}){4} ?\d{2})\s*$", text, "Gegenkonto")
        total = required(r"Erstattung/Belastung\s*\(-\)\s+" + amount, text, "Erstattung/Belastung")
        base_evs = tuple(ev(field, match.group(0).strip()) for field, match in (
            ("loss_offset_pot", pot), ("tax_year", year), ("loss_offset_run", run), ("value_date", valued), ("account", account),
            ("loss_offset_refund_total", total)))

        def section(start, end):
            begin = text.find(start)
            if begin < 0:
                raise ValueError(f"ING-Verlustverrechnung: Abschnitt „{start}“ fehlt")
            stop = text.find(end, begin + len(start)) if end else -1
            return text[begin : stop if stop >= 0 else len(text)]

        labels = (
            ("Nicht verrechnete Verluste Aktien", LossOffsetPot.STOCK_LOSSES),
            ("Nicht verrechnete Gewinne Aktien", LossOffsetPot.STOCK_GAINS),
            ("Nicht verrechnete Verluste Allgemein", LossOffsetPot.OTHER_LOSSES),
            ("Nicht verrechnete Gewinne Allgemein", LossOffsetPot.OTHER_GAINS),
            ("Nicht verrechnete ausländische Quellensteuer", LossOffsetPot.FOREIGN_TAX),
            ("nachbelastete negative ausl. Quellensteuer", LossOffsetPot.NEGATIVE_FOREIGN_TAX),
            ("Nicht verbrauchter Sparer-Pauschbetrag", LossOffsetPot.EXEMPTION_REMAINING),
        )
        before = section("Vor Verlustverrechnung:", "1. Verrechnung")
        after = section("Nach Verlustverrechnung:", "Verrechnungstopfnr.")
        pots = []
        for label, kind in labels:
            values, evs = [], []
            for block in (before, after):
                found = re.search(r"(?m)^\s*" + re.escape(label) + r"\s+" + amount + r"\s*$", block)
                if not found:
                    raise ValueError(f"ING-Verlustverrechnung: „{label}“ fehlt")
                values.append(number(found.group(1)))
                evs.append(ev("loss_offset_pot_state", found.group(0).strip()))
            pots.append(LossOffsetPotState(kind, values[0], values[1], tuple(dict.fromkeys(evs))))

        refund_block = section("4. Ermittlung Steuererstattung/-belastung", "Nach Verlustverrechnung:")
        blocks = {}
        for name, start, end in (("before", "Bisher einbehaltene Steuern", "Errechnete Steuerschuld"),
                                 ("after", "Errechnete Steuerschuld", "Erstattung/Belastung (-) von Steuern"),
                                 ("refund", "Erstattung/Belastung (-) von Steuern", "Erstattung/Belastung(-)")):
            begin = refund_block.find(start)
            stop = refund_block.find(end, begin + len(start))
            if begin < 0 or stop < 0:
                raise ValueError(f"ING-Verlustverrechnung: Steuerblock „{start}“ fehlt")
            blocks[name] = refund_block[begin:stop]
        kinds = {"KapSt": "CAPITAL_GAINS_TAX", "SolZ": "SOLIDARITY_SURCHARGE", "KiSt": "CHURCH_TAX"}
        values = {}
        for name, block in blocks.items():
            for found in re.finditer(r"(?m)^\s*(KapSt|SolZ|KiSt) Person (\d)\s+" + amount + r"\s*$", block):
                key = (kinds[found.group(1)], int(found.group(2)))
                if (name, key) in values:
                    raise ValueError("ING-Verlustverrechnung: Steuerzeile doppelt")
                values[(name, key)] = (number(found.group(3)), ev("loss_offset_tax", found.group(0).strip()))
        shares = [number(value) / Decimal(100) for value in re.findall(r"Anteil\s+(\d{1,3},\d{3})%", blocks["before"])]
        taxes = []
        for key in sorted({key for _name, key in values}, key=lambda item: (item[1], item[0])):
            if any((name, key) not in values for name in ("before", "after", "refund")):
                raise ValueError("ING-Verlustverrechnung: Steuerangabe unvollständig")
            withheld, due, refund = (values[(name, key)][0] for name in ("before", "after", "refund"))
            if withheld - due != refund:
                raise ValueError("ING-Verlustverrechnung: Erstattung passt nicht zu einbehaltenen Steuern und Steuerschuld")
            holder = key[1]
            taxes.append(LossOffsetTax(key[0], holder, shares[holder - 1] if len(shares) >= holder else MissingValue.UNKNOWN,
                                       withheld, due, refund, tuple(values[(name, key)][1] for name in ("before", "after", "refund"))))
        refund_total = number(total.group(1))
        if sum((tax.refund for tax in taxes), Decimal()) != refund_total:
            raise ValueError("ING-Verlustverrechnung: Summe der Erstattungen passt nicht zum ausgewiesenen Betrag")
        statement = LossOffsetStatement(
            stable_id("loss-offset", "ing", pot.group(1), run.group(1), run.group(2)), document.document_id, "ing",
            LossOffsetSource.LOSS_OFFSET, int(year.group(1)), day(run.group(1)), value_date=day(valued.group(1)),
            reference=f"{pot.group(1)}/{run.group(2)}", account_iban=re.sub(r"\s", "", account.group(1)),
            pots=tuple(pots), taxes=tuple(taxes), refund_total=refund_total, evidence_ids=base_evs)
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version), document.document_id,
                              self.metadata.plugin_id, self.metadata.version, handler, evidence=tuple(evidence),
                              loss_offsets=(statement,))

    def _tax_settlement(self, document, total, total_ev, depot_id, ev):
        text = document.text
        iban = required(IBAN, text, "Gegenkonto")
        valued = required(VALUTA, text, "Valuta")
        amount = number(total.group(2))
        components, tax_evs = self._taxes(text, ev)
        if not components or abs(sum((x.amount for x in components), Decimal()) - amount) > Decimal("0.01"):
            raise ValueError("ING-Steuerkomponenten passen nicht zum Erstattungs-/Belastungsbetrag")
        account = "IBAN " + re.sub(r"\s+", "", iban.group(1))
        booked = day(valued.group(1))
        iban_ev = ev("account", iban.group(0))[0]
        value_ev = ev("value_date", valued.group(0))[0]
        reference = REFERENCE.search(text)
        ref = reference.group(1).strip() if reference else None
        ref_ev = ev("reference", reference.group(0))[0] if reference else None
        charge = bool(total.group(1))
        event_id = stable_id("event", "ing-tax-settlement", depot_id, account, booked, charge, amount, ref)
        cash_id = stable_id("cash", event_id)
        cash = CashMovement(
            cash_id,
            event_id,
            -amount if charge else amount,
            "EUR",
            CashStatus.EXPECTED,
            account_ref=account,
            evidence_ids=(total_ev, iban_ev),
            status_evidence_ids=(total_ev,),
            value_date=booked,
            value_date_evidence_ids=(value_ev,),
            movement_type=CashMovementType.TAX_DEBIT if charge else CashMovementType.TAX_REFUND,
        )
        taxes = self._tax_event(event_id, depot_id, None, booked, booked, cash_id, components, tax_evs, "TAX_CHARGE" if charge else "TAX_REFUND")
        return FinancialEvent(
            event_id,
            document.document_id,
            "TAX" if charge else "TAX_REFUND",
            booked,
            cash_movements=(cash,),
            tax_events=taxes,
            evidence_ids=tuple(x for x in (total_ev, iban_ev, value_ev, ref_ev, *tax_evs) if x),
            bank_reference=ref or MissingValue.UNKNOWN,
            bank_reference_status="RECOGNIZED" if ref else "MISSING",
            bank_reference_evidence_ids=(ref_ev,) if ref_ev else (),
        )

    def _inventory_change(self, document, depot_id, depot_match, ev):
        """4.42: Bestandsveränderung. „Übertrag Eingang/Ausgang“ = Depotübertrag mit Stückbewegung und Belegangaben;
        „Umtausch …“ und „Wertpapier …“ = Kapitalmaßnahmen-Information ohne Bestandsbuchung (Nutzerentscheidung)."""
        text = document.text
        title = INVENTORY_TITLE.search(text)
        title_ev = ev("document_type", title.group(0).strip())[0]
        kind_word, direction_word = title.group(1), title.group(2)
        transfer = kind_word == "Übertrag"
        inbound = direction_word == "Eingang"
        depot_number = depot_match.group(1)
        depot_ev = ev("depot_number", depot_match.group(0))[0]
        events = []
        lines = text.splitlines()
        for index, line in enumerate(lines):
            row = INVENTORY_ROW.match(line)
            if not row:
                continue
            isin_match = next((STATEMENT_ISIN.search(candidate) for candidate in lines[index + 1:index + 5]
                               if STATEMENT_ISIN.search(candidate)), None)
            if isin_match is None or not valid_isin(isin_match.group(1)):
                raise ValueError("ING-Bestandsveränderung: ISIN zur Position fehlt")
            isin, wkn = isin_match.group(1, 2)
            quantity = number(row.group(1))
            if quantity <= 0:
                raise ValueError("ING-Stückzahl muss positiv sein")
            traded, reference, name = day(row.group(2)), row.group(3), " ".join(row.group(4).split())
            row_ev = ev("inventory_position", row.group(0).strip())[0]
            isin_ev = ev("position_isin", isin_match.group(0))[0]
            event_id = stable_id("event", "ing", "bestandsveraenderung", depot_id, reference, isin, direction_word)
            common = dict(security_name=name, security_wkn=wkn, security_isin=isin, security_identity_evidence_ids=(isin_ev,),
                          bank_reference=reference, bank_reference_status="RECOGNIZED", bank_reference_evidence_ids=(row_ev,))
            # 4.53: Bezugsrechte aus einer Kapitalerhöhung – Einbuchung bzw. wertlose Ausbuchung mit Stückbewegung, ohne Geld.
            rights_type = next((RIGHTS_TYPE.match(candidate) for candidate in lines[index + 1:index + 4]
                                if RIGHTS_TYPE.match(candidate)), None)
            rights_text = (RIGHTS_ALLOCATED if inbound else RIGHTS_EXPIRED).search(text)
            if kind_word == "Wertpapier" and rights_type and rights_text:
                rights_evs = (ev("security_type", rights_type.group(0).strip())[0], ev("rights_action", rights_text.group(0))[0])
                movement = SecurityMovement(stable_id("security", event_id), event_id, isin, quantity if inbound else -quantity,
                                            (row_ev,), depot_id)
                events.append(FinancialEvent(event_id, document.document_id, "RIGHTS_ALLOCATION" if inbound else "RIGHTS_EXPIRY",
                                             traded, security_movements=(movement,),
                                             evidence_ids=(title_ev, row_ev, isin_ev, *rights_evs), **common))
                continue
            # 4.54: Split bzw. Spin-off mit belegter Art und belegtem Verhältnis – Einbuchung als Stückbewegung (+),
            # Verhältnis, Stichtag und Quellwertpapier als Details. Ohne vollständige Belegangaben bleibt es Information.
            action = self._corporate_action(text, ev) if kind_word == "Wertpapier" and inbound and len(
                INVENTORY_ROW.findall(text)) == 1 else None
            if action is not None:
                movement = SecurityMovement(stable_id("security", event_id), event_id, isin, quantity, (row_ev,), depot_id)
                kind = "STOCK_SPLIT" if action.action_type is CorporateActionType.STOCK_SPLIT else "SPIN_OFF"
                events.append(FinancialEvent(event_id, document.document_id, kind, traded, security_movements=(movement,),
                                             evidence_ids=(title_ev, row_ev, isin_ev, *action.action_type_evidence_ids,
                                                           *action.ratio_evidence_ids),
                                             corporate_action_details=action, **common))
                continue
            # 4.59: Umtausch mit belegtem Verhältnis und Gegenwertpapier – je Beleg eine Seite (Ein- bzw. Ausbuchung).
            exchange = (EXCHANGE_IN if inbound else EXCHANGE_OUT).search(text) if kind_word == "Umtausch" and len(
                INVENTORY_ROW.findall(text)) == 1 else None
            if exchange is not None:
                exchange_ev = ev("corporate_action_ratio", exchange.group(0))[0]
                held, received, other = ((exchange.group(2), exchange.group(3), exchange.group(1)) if inbound
                                         else (exchange.group(1), exchange.group(2), exchange.group(3)))
                action = CorporateActionDetails(
                    CorporateActionType.EXCHANGE, (title_ev,), ratio_held=number(held), ratio_received=number(received),
                    ratio_evidence_ids=(exchange_ev,),
                    **({"source_security_wkn": other, "source_security_evidence_ids": (exchange_ev,)} if inbound
                       else {"target_security_wkn": other, "target_security_evidence_ids": (exchange_ev,)}))
                movement = SecurityMovement(stable_id("security", event_id), event_id, isin, quantity if inbound else -quantity,
                                            (row_ev,), depot_id)
                events.append(FinancialEvent(event_id, document.document_id, "EXCHANGE_IN" if inbound else "EXCHANGE_OUT", traded,
                                             security_movements=(movement,), evidence_ids=(title_ev, row_ev, isin_ev, exchange_ev),
                                             corporate_action_details=action, **common))
                continue
            if not transfer:
                events.append(FinancialEvent(event_id, document.document_id, "CORPORATE_ACTION_NOTICE", traded,
                                             evidence_ids=(title_ev, row_ev, isin_ev), **common))
                continue
            details = SecurityTransferDetails(
                direction=TransferDirection.INBOUND if inbound else TransferDirection.OUTBOUND, direction_evidence_ids=(title_ev,),
                target_depot_ref=depot_number if inbound else MissingValue.UNKNOWN,
                target_depot_ref_evidence_ids=(depot_ev,) if inbound else (),
                source_depot_ref=MissingValue.UNKNOWN if inbound else depot_number,
                source_depot_ref_evidence_ids=() if inbound else (depot_ev,),
                security_isin=isin, security_isin_evidence_ids=(isin_ev,), quantity=quantity, quantity_evidence_ids=(row_ev,),
                transfer_date=traded, transfer_date_evidence_ids=(row_ev,), reference=reference, reference_evidence_ids=(row_ev,),
            )
            movement = SecurityMovement(stable_id("security", event_id), event_id, isin, quantity if inbound else -quantity, (row_ev,), depot_id)
            events.append(FinancialEvent(event_id, document.document_id, "TRANSFER_IN" if inbound else "TRANSFER_OUT", traded,
                                         security_movements=(movement,), evidence_ids=(title_ev, row_ev, isin_ev),
                                         transfer_details=details, **common))
        if not events:
            raise ValueError("ING-Bestandsveränderung ohne erkannte Position")
        return tuple(events), ()

    @staticmethod
    def _corporate_action(text, ev):
        """4.54: Split („Splitverhältnis a:b auf Ihren Bestand vom …“) oder Spin-off („i.V. a:b auf Ihren Bestand in der WKN …“)."""
        split_type, split_ratio = SPLIT_TYPE.search(text), SPLIT_RATIO.search(text)
        spin_type, spin_ratio = SPIN_OFF_TYPE.search(text), SPIN_OFF_RATIO.search(text)
        if split_type and split_ratio and not spin_type:
            ratio_ev = ev("corporate_action_ratio", split_ratio.group(0))[0]
            return CorporateActionDetails(
                CorporateActionType.STOCK_SPLIT, (ev("corporate_action_type", split_type.group(0))[0],),
                ratio_held=number(split_ratio.group(1)), ratio_received=number(split_ratio.group(2)), ratio_evidence_ids=(ratio_ev,),
                record_date=day(split_ratio.group(3)), record_date_evidence_ids=(ratio_ev,))
        if spin_type and spin_ratio and not split_type:
            ratio_ev = ev("corporate_action_ratio", spin_ratio.group(0))[0]
            return CorporateActionDetails(
                CorporateActionType.SPIN_OFF, (ev("corporate_action_type", spin_type.group(0))[0],),
                ratio_held=number(spin_ratio.group(1)), ratio_received=number(spin_ratio.group(2)), ratio_evidence_ids=(ratio_ev,),
                source_security_wkn=spin_ratio.group(3), source_security_evidence_ids=(ratio_ev,))
        return None

    def _statement(self, document, depot_id, ev):
        if any(page.extraction_method == "ocr_required" for page in document.pages):
            raise ValueError("ING-Depotauszug benötigt eingebetteten Text")
        text = document.text
        dated = re.search(r"zum\s+(" + DAY + r")\s+abgeschlossene\s+Aufstellung", text) or re.search(r"Depotauszug\s+per\s+(" + DAY + r")", text)
        if dated is None:
            raise ValueError("ING-Bestandsstichtag fehlt")
        as_of = day(dated.group(1))
        positions, running, unrecognized, unpriced = [], Decimal(), [], 0
        for page in document.pages:
            current = None
            for line in page.text.splitlines():
                row = STATEMENT_ROW.match(line) or STATEMENT_ROW_NO_PRICE.match(line)
                if not row and re.search(r"\d[ \t]+Stück\b", line):
                    # 4.28: positionsähnliche Zeile ohne erkanntes Layout – Liste nicht als vollständig belegen.
                    unrecognized.append((page.number, line.strip()))
                if row:
                    if current is not None:
                        raise ValueError("ING-Position ohne ISIN")
                    current = row
                    continue
                isin_match = STATEMENT_ISIN.search(line)
                if isin_match and current is not None:
                    isin, wkn = isin_match.group(1, 2)
                    if not valid_isin(isin):
                        raise ValueError("Ungültige ING-Bestands-ISIN")
                    priced = current.re is STATEMENT_ROW
                    row_ev = ev("depot_position", current.group(0).strip(), page.number)[0]
                    isin_ev = ev("position_isin", isin_match.group(0), page.number)[0]
                    pdf = lambda value: FieldValue.from_pdf(value, page.number, row_ev)
                    # 4.52: ohne Kurs bleiben Kurs, Kurswert, Währung und Kursdatum unbekannt (nicht null).
                    # 4.75: Kurswährung wie gedruckt (Gruppe 4), Kurswert in EUR (Gruppe 5).
                    valued = dict(market_value=pdf(number(current.group(5))), currency=pdf("EUR"),
                                  price=pdf(number(current.group(3))), price_currency=pdf(current.group(4)),
                                  price_date=pdf(as_of)) if priced else {}
                    positions.append(
                        DepotPosition(
                            stable_id("position", depot_id, isin),
                            FieldValue.from_pdf(isin, page.number, isin_ev),
                            pdf(number(current.group(1))),
                            security_name=pdf(" ".join(current.group(2).split())),
                            security_wkn=FieldValue.from_pdf(wkn, page.number, isin_ev),
                            **valued,
                        )
                    )
                    if priced:
                        running += number(current.group(5))
                    else:
                        unpriced += 1
                    current = None
            if current is not None:
                raise ValueError("ING-Position am Seitenende ohne ISIN")
            carry = re.search(r"Übertrag\s+Kurswert\s+(" + AMOUNT + r")\s+EUR", page.text)
            if carry and abs(running - number(carry.group(1))) > Decimal("0.005"):
                raise ValueError("ING-Seitenübertrag stimmt nicht mit Positionen überein")
        total = required(r"Gesamtkurswert\s+(" + AMOUNT + r")\s+EUR", text, "Gesamtkurswert")
        count = re.search(r"Anzahl\s+Posten:\s*(\d+)", text)
        if not positions or len({p.security_id.value for p in positions}) != len(positions):
            raise ValueError("Keine eindeutigen ING-Positionen")
        # 4.41: Mit unerkannter Positionszeile (z. B. „Kurs fehlt“) bleibt die Liste nur unvollständig statt abgelehnt.
        if not unrecognized and (abs(running - number(total.group(1))) > Decimal("0.005") or (count and int(count.group(1)) != len(positions))):
            raise ValueError("ING-Positionssumme oder Anzahl stimmt nicht mit dem Auszug überein")
        total_ev, total_page = ev("depot_total", total.group(0))
        date_ev, date_page = ev("snapshot_date", dated.group(0))
        issues = tuple(
            Issue(stable_id("issue", document.document_id, "ING_POSITIONSZEILE_UNERKANNT", page_number, line),
                  "ING_POSITIONSZEILE_UNERKANNT", IssueSeverity.WARNING,
                  "Positionsähnliche Zeile nicht erkannt; Vollständigkeit der Depotliste bleibt unbekannt",
                  ev("unrecognized_position", line, page_number)[0], None, IssueNature.MISSING_INFORMATION)
            for page_number, line in unrecognized
        )
        # 4.28: Vollständig nur bei exakter Summe (Überträge oben geprüft), passender Postenanzahl und ohne unerkannte Zeile.
        # 4.52: Positionen ohne Kurs zählen nur über die belegte Postenanzahl; ohne „Anzahl Posten“ bleibt die Liste unbelegt.
        completeness = FieldValue.unknown()
        if running == number(total.group(1)) and not unrecognized and (not unpriced or count):
            completeness_evidence = (total_ev, ev("depot_position_count", count.group(0))[0]) if count else (total_ev,)
            completeness = FieldValue.from_pdf(SnapshotCompleteness.COMPLETE, total_page, *completeness_evidence)
        return DepotSnapshot(
            stable_id("snapshot", depot_id, as_of, document.document_id),
            depot_id,
            FieldValue.from_pdf(as_of, date_page, date_ev),
            tuple(positions),
            FieldValue.from_pdf(number(total.group(1)), total_page, total_ev),
            FieldValue.from_pdf("EUR", total_page, total_ev),
            completeness,
        ), issues

    def _csv_overview(self, document):
        """4.35: ING-Depotübersicht (CSV) – belegter Bestand je Position zum Exportdatum.

        Nur der unveränderte Exportaufbau (Titelzeile, 17 Spalten) wird gelesen: älterer Export mit Komma und Punkt als
        Dezimaltrenner oder (4.67) aktueller Export mit Semikolon und deutschen Zahlen. Verschobene Spalten aus einer
        nachträglich in einer Tabellenkalkulation gespeicherten Datei werden nicht rekonstruiert.
        """
        handler = "depotuebersicht"
        if len(document.pages) != 1:
            raise ValueError("ING-Depotübersicht: genau eine Textseite erwartet")
        page = document.pages[0]
        evidence, issues = [], []

        def ev(field, excerpt):
            if not excerpt or excerpt not in page.text:
                raise ValueError(f"ING-Evidence fehlt im Originaltext: {field}")
            identity = stable_id("evidence", document.document_id, page.number, field, excerpt)
            if not any(item.evidence_id == identity for item in evidence):
                evidence.append(Evidence(identity, document.document_id, page.number, field, excerpt, f"page:{page.number}",
                                         document.source_hash, self.metadata.plugin_id, handler, self.metadata.version))
            return identity

        def issue(code, message, evidence_id, severity=IssueSeverity.WARNING):
            issues.append(Issue(stable_id("issue", document.document_id, code, evidence_id), code, severity, message,
                                evidence_id, None, IssueNature.MISSING_INFORMATION))

        def result(depots=(), snapshots=()):
            return ParsedDocument(stable_id("result", document.document_id, self.metadata.version), document.document_id,
                                  self.metadata.plugin_id, self.metadata.version, handler, evidence=tuple(evidence),
                                  depots=depots, depot_snapshots=snapshots, issues=tuple(issues))

        def cleaned_issue(column, original, value, evidence_id):
            # 4.63: Hinweis je bereinigtem Feld; Fundstelle (Originalzeile) bleibt unverändert.
            code = "ING_CSV_GLEITKOMMAREST_BEREINIGT"
            issues.append(Issue(stable_id("issue", document.document_id, code, evidence_id, column), code, IssueSeverity.INFO,
                                f"{column}: Exportwert {original} enthält einen Gleitkommarest; verwendet wird {value}",
                                evidence_id, None, IssueNature.MISSING_INFORMATION))

        separator = CSV_HEADER_START.search(page.text).group(1)
        rows = [(line, next(csv.reader([line], delimiter=separator), [])) for line in page.text.split("\n")]
        header_index = next(index for index, (line, _row) in enumerate(rows) if CSV_HEADER_START.match(line))
        if separator == ";":
            # 4.67: Zahlen der Datenzeilen in Punktschreibweise; die Fundstelle bleibt die unveränderte Originalzeile.
            rows[header_index + 1:] = [(line, [csv_german_cell(cell) for cell in row]) for line, row in rows[header_index + 1:]]
        header_line, header = rows[header_index]
        first = rows[0][1] if rows and rows[0][1] else [""]
        title = CSV_TITLE.match(first[0])
        realigned = False
        if (title is None or any(first[1:]) or len(header) != len(CSV_COLUMNS)
                or not all(re.fullmatch(pattern, value) for pattern, value in zip(CSV_COLUMNS, header))):
            # 4.83 (Nutzerentscheidung 8. Dezember 2026): Datei aus einer Tabellenkalkulation mit an Leerzeichen
            # zerfallenen Zellen – Zeilen über ISIN und Einheit lesen; nur wenn jede Zeile eindeutig ist.
            rebuilt = self._csv_realigned(rows, header_index)
            if rebuilt is None:
                issue("ING_CSV_LAYOUT_UNBEKANNT", "Spaltenaufbau der ING-Depotübersicht weicht vom Export ab (z. B. nachträglich "
                      "in einer Tabellenkalkulation verschobene Spalten); keine Werte übernommen", ev("csv_header", header_line),
                      IssueSeverity.ERROR)
                return result()
            title, rows = rebuilt
            realigned = True
        if realigned:
            day_text = title.group(2)
            as_of = (datetime.strptime(day_text, "%Y-%m-%d").date() if "-" in day_text else day(day_text))
            date_ev = ev("snapshot_date", rows[0][0])
            issue("ING_CSV_SPALTEN_REKONSTRUIERT", "Depotübersicht nachträglich in einer Tabellenkalkulation gespeichert; "
                  "Spalten über ISIN und Einheit zugeordnet, Wertpapiername nicht übernommen", ev("csv_header", header_line))
        else:
            as_of = day(title.group(2))
            date_ev = ev("snapshot_date", title.group(0))
        depot_match = CSV_DEPOT.search(page.text)
        depot_number = depot_match.group(2)
        depot_excerpt = f"Depotnummer{depot_match.group(1)}{depot_number}"
        depot_id = stable_id("depot", "ing", depot_number)
        depot = Depot(depot_id, bank_name=FieldValue.manual("ING"),
                      depot_number=FieldValue.from_pdf(depot_number, page.number, ev("depot_number", depot_excerpt)),
                      base_currency=FieldValue.manual("EUR"), depot_type=FieldValue.manual(DepotType.WERTPAPIER))

        positions, unrecognized, totals = [], [], []
        for line, row in rows[header_index + 1:]:
            if not any(cell.strip() for cell in row):
                continue
            if len(row) == len(CSV_COLUMNS) and row[5] == "Depot-Gesamtwert" and not any(row[:5]):
                totals.append((line, row))
                continue
            if totals and all(not cell.strip() or CSV_EXTRA_ROW.fullmatch(cell.strip()) for cell in row):
                # 4.83: nach der Gesamtwertzeile nachträglich eingefügte Zahlenzeile (keine Bankzeile) – übergehen.
                code = "ING_CSV_ZUSATZZEILE_IGNORIERT"
                extra_ev = ev("ignored_row", line)
                issues.append(Issue(stable_id("issue", document.document_id, code, extra_ev), code, IssueSeverity.INFO,
                                    "Zeile nach dem Depot-Gesamtwert enthält nur Zahlen (nachträglich eingefügt); nicht gelesen",
                                    extra_ev, None, IssueNature.MISSING_INFORMATION))
                continue
            recognized = self._csv_position_fields(row, name_known=not realigned)
            if recognized is None:
                unrecognized.append(line)
                continue
            fields, cleaned = recognized
            row_ev = ev("depot_position", line)
            for column, original, value in cleaned:
                cleaned_issue(column, original, value, row_ev)

            def pdf(value, row_ev=row_ev):
                return FieldValue.from_pdf(value, page.number, row_ev)

            (isin, name, quantity, purchase, purchase_currency, price, price_time, market, currency, gain,
             gain_currency, entry_price, entry_price_currency, price_currency) = fields
            price_day = as_of if CSV_PRICE_TIME.fullmatch(price_time) else None
            if price_day is None and (iso := CSV_PRICE_ISO.fullmatch(price_time)):
                price_day = datetime(*(int(part) for part in iso.groups())).date()
            if price_day is None and CSV_PRICE_DAY.fullmatch(price_time):
                price_day = day(price_time)
            positions.append(DepotPosition(
                stable_id("position", depot_id, isin), pdf(isin), pdf(quantity),
                security_name=pdf(name) if name else FieldValue.unknown(),
                market_value=pdf(market), currency=pdf(currency), price=pdf(price),
                price_currency=pdf(price_currency),
                price_date=pdf(price_day) if price_day else FieldValue.unknown(),
                purchase_value=pdf(purchase), purchase_value_currency=pdf(purchase_currency),
                entry_price=pdf(entry_price) if entry_price != "" else FieldValue.unknown(),
                entry_price_currency=pdf(entry_price_currency) if entry_price_currency else FieldValue.unknown(),
                gain_loss=pdf(gain), gain_loss_currency=pdf(gain_currency), market_value_currency=pdf(currency),
            ))

        for line in unrecognized:
            issue("ING_CSV_ZEILE_UNERKANNT", "Zeile der Depotübersicht nicht erkannt; Vollständigkeit der Depotliste bleibt unbekannt",
                  ev("unrecognized_position", line))
        if len({item.security_id.value for item in positions}) != len(positions):
            issue("ING_CSV_ISIN_DOPPELT", "ISIN mehrfach in der Depotübersicht; keine Werte übernommen", date_ev, IssueSeverity.ERROR)
            return result((depot,))
        total_value, total_currency, completeness = FieldValue.unknown(), FieldValue.unknown(), FieldValue.unknown()
        if len(totals) != 1:
            issue("ING_CSV_GESAMTWERT_FEHLT", "Depot-Gesamtwert fehlt oder ist mehrdeutig; Vollständigkeit bleibt unbekannt", date_ev)
        else:
            line, row = totals[0]
            total_ev = ev("depot_total", line)
            if CSV_DECIMAL.fullmatch(row[12]) and CSV_CURRENCY.fullmatch(row[13]):
                total, changed = csv_number(row[12])
                if changed:
                    cleaned_issue("Depot-Gesamtwert", row[12], total, total_ev)
                total_value = FieldValue.from_pdf(total, page.number, total_ev)
                total_currency = FieldValue.from_pdf(row[13], page.number, total_ev)
            market_sum = sum((item.market_value.value for item in positions), Decimal())
            purchase_sum = sum((item.purchase_value.value for item in positions), Decimal())
            same_currency = all(item.market_value_currency.value == row[13] for item in positions)
            purchase_currency_ok = not row[6] or (CSV_CURRENCY.fullmatch(row[7]) and
                                                  all(item.purchase_value_currency.value == row[7] for item in positions))
            purchase_ok = not row[6] or (CSV_DECIMAL.fullmatch(row[6]) and csv_number(row[6])[0] == purchase_sum
                                         and purchase_currency_ok)
            if (isinstance(total_value.value, Decimal) and market_sum == total_value.value and same_currency and purchase_ok
                    and positions and not unrecognized):
                completeness = FieldValue.from_pdf(SnapshotCompleteness.COMPLETE, page.number, total_ev)
            elif not unrecognized:
                purchase_currency_issue = ("Einstandswährung stimmt nicht mit der ausgewiesenen Einstandssumme überein; "
                                           if not purchase_currency_ok else "")
                issue("ING_CSV_SUMME_ABWEICHEND", f"Positionssumme {market_sum} {row[13]} (Einstand {purchase_sum}) stimmt nicht mit "
                      f"dem Depot-Gesamtwert überein; {purchase_currency_issue}Vollständigkeit bleibt unbekannt", total_ev)
        snapshot = DepotSnapshot(stable_id("snapshot", depot_id, as_of, document.document_id), depot_id,
                                 FieldValue.from_pdf(as_of, page.number, date_ev), tuple(positions), total_value, total_currency,
                                 completeness)
        return result((depot,), (snapshot,))

    @staticmethod
    def _csv_position_fields(row, name_known=True):
        """Positionszeile im Exportaufbau oder None. ``name_known=False`` (4.83, rekonstruierte Zeile): Name unbekannt."""
        if (len(row) != len(CSV_COLUMNS) or not valid_isin(row[0]) or (name_known and not row[1].strip())
                or not CSV_UNIT.fullmatch(row[3])):
            return None
        if (not all(CSV_DECIMAL.fullmatch(row[index]) for index in (2, 6, 8, 12, 14))
                or (row[4] and not CSV_DECIMAL.fullmatch(row[4]))):
            return None
        if (not all(CSV_CURRENCY.fullmatch(row[index]) for index in (7, 9, 13, 15))
                or (row[4] and row[5] and not CSV_CURRENCY.fullmatch(row[5]))):
            return None
        numbers = {index: csv_number(row[index]) for index in CSV_NUMBER_COLUMNS if row[index]}
        cleaned = tuple((CSV_NUMBER_COLUMNS[index], row[index], value) for index, (value, changed) in numbers.items() if changed)
        return (row[0], " ".join(row[1].split()) if name_known else None, numbers[2][0], numbers[6][0], row[7], numbers[8][0], row[10],
                numbers[12][0], row[13], numbers[14][0], row[15], numbers[4][0] if 4 in numbers else "", row[5], row[9]), cleaned

    @staticmethod
    def _csv_realigned(rows, header_index):
        """4.83: Zeilen einer nachträglich in einer Tabellenkalkulation gespeicherten Depotübersicht in den Exportaufbau
        zurückführen, oder None. Nur zusätzliche leere Zellen am Zeilenende und an Leerzeichen zerfallene Zellen sind
        zulässig: Titel aus den verbundenen Zellen der ersten Zeile; Kopfzeile unverändert; Datenzeile = gültige ISIN,
        Namenszellen (verworfen), Stückzahl, genau eine Einheit, danach die 13 Exportspalten; Gesamtwertzeile mit
        unverändertem Aufbau. Leere Zeilen, Kunden- und Depotnummernzeile vor der Kopfzeile bleiben unberücksichtigt."""
        def trimmed(row):
            cells = list(row)
            while cells and not cells[-1].strip():
                cells.pop()
            return cells

        first_line, first_row = rows[0] if rows else ("", [])
        title = CSV_TITLE_REALIGNED.match(" ".join(cell.strip() for cell in trimmed(first_row) if cell.strip()))
        header_line, header = rows[header_index]
        header = trimmed(header)
        # Auch die Kopfzeile kann zerfallen sein („Gewinn/Verlust (%)“ in zwei Zellen): verbunden vergleichen.
        if title is None or not re.fullmatch(" ".join(CSV_COLUMNS), " ".join(cell.strip() for cell in header)):
            return None
        header = list(CSV_HEADER_NAMES)
        result = list(rows[:header_index]) + [(header_line, header)]
        width = len(CSV_COLUMNS)
        for line, row in rows[header_index + 1:]:
            cells = trimmed(row)
            if not cells:
                result.append((line, cells))
                continue
            if "Depot-Gesamtwert" in cells:
                if len(cells) > width or cells[5:6] != ["Depot-Gesamtwert"]:
                    return None
                result.append((line, cells + [""] * (width - len(cells))))
                continue
            if all(not cell.strip() or CSV_EXTRA_ROW.fullmatch(cell.strip()) for cell in cells):
                result.append((line, cells))  # Zusatzzeile: Prüfung im Handler
                continue
            units = [index for index, cell in enumerate(cells) if CSV_UNIT.fullmatch(cell)]
            if not valid_isin(cells[0]) or len(units) != 1 or units[0] < 2:
                return None
            unit = units[0]
            tail = cells[unit + 1:]
            if len(tail) > width - 4:
                return None
            result.append((line, [cells[0], "", cells[unit - 1], cells[unit]] + tail + [""] * (width - 4 - len(tail))))
        return title, result

    def _giro(self, document):
        """4.30: Girokontoauszug – jede Buchungszeile ist eine tatsächlich gebuchte Kontobewegung (ACTUAL)."""
        if any(page.extraction_method == "ocr_required" for page in document.pages):
            raise ValueError("ING-Kontoauszug benötigt eingebetteten Text")
        handler, text, evidence = "girokontoauszug", document.text, []

        def ev(field, excerpt, page):
            identity = stable_id("evidence", document.document_id, page, field, excerpt)
            if not any(item.evidence_id == identity for item in evidence):
                evidence.append(Evidence(identity, document.document_id, page, field, excerpt, f"page:{page}", document.source_hash,
                                         self.metadata.plugin_id, handler, self.metadata.version))
            return identity

        def first(pattern, label):
            for page in document.pages:
                match = pattern.search(page.text) if hasattr(pattern, "search") else re.search(pattern, page.text, re.M)
                if match:
                    return match, page.number
            raise ValueError(f"ING-Kontoauszug: {label} fehlt")

        title, title_page = first(GIRO_TITLE, "Kontonummer")
        iban, iban_page = first(r"^IBAN (DE\d{2}(?: ?\d{4}){4} ?\d{2})$", "IBAN")
        dated, dated_page = first(r"^Datum (" + DAY + r")$", "Auszugsdatum")
        old, old_page = first(r"^Alter Saldo (-?\d{1,3}(?:\.\d{3})*,\d{2}) Euro$", "alter Saldo")
        new, new_page = first(r"^Neuer Saldo (-?\d{1,3}(?:\.\d{3})*,\d{2}) Euro$", "neuer Saldo")
        iban_value = re.sub(r"\s", "", iban.group(1))
        account_id = stable_id("account", "ing", iban_value)
        title_ev, iban_ev = ev("account", title.group(0), title_page), ev("iban", iban.group(0), iban_page)
        extra = title.group(1) == "Extra-Konto"
        account = Account(account_id, bank_name=FieldValue.from_pdf("ING", title_page, title_ev),
                          account_name=FieldValue.from_pdf(title.group(1), title_page, title_ev),
                          account_type=FieldValue.from_pdf(AccountType.TAGESGELD if extra else AccountType.GIRO, title_page, title_ev),
                          account_number=FieldValue.from_pdf(title.group(2), title_page, title_ev),
                          iban=FieldValue.from_pdf(iban_value, iban_page, iban_ev), currency=FieldValue.manual("EUR"))
        as_of = day(dated.group(1))
        dated_ev = ev("closing_date", dated.group(0), dated_page)
        old_ev, new_ev = ev("opening_balance", old.group(0), old_page), ev("closing_balance", new.group(0), new_page)
        balances = (
            AccountBalance(stable_id("balance", account_id, document.document_id, "opening"), account_id, FieldValue.unknown(),
                           FieldValue.from_pdf(number(old.group(1)), old_page, old_ev), FieldValue.from_pdf("EUR", old_page, old_ev),
                           FieldValue.manual("opening")),
            AccountBalance(stable_id("balance", account_id, document.document_id, "closing"), account_id,
                           FieldValue.from_pdf(as_of, dated_page, dated_ev), FieldValue.from_pdf(number(new.group(1)), new_page, new_ev),
                           FieldValue.from_pdf("EUR", new_page, new_ev), FieldValue.manual("closing")),
        )
        # Fußnotenzeichen direkt am Betrag („-50,001“) nur, wenn der Auszug die Fußnote („1Bitte beachten …“) erklärt.
        footnotes = set(re.findall(r"(?m)^(\d)[A-ZÄÖÜ]", text))
        events, issues = [], []
        for page in document.pages:
            lines = page.text.splitlines()
            index = 0
            while index < len(lines):
                if GIRO_CLOSING_TABLE.match(lines[index]):
                    break  # 4.56: Zinsabschluss („TT.MM.JJJJ bis TT.MM.JJJJ … Zins 0,01“) erläutert die Zinsbuchung, ist keine Buchung
                row = GIRO_ROW.match(lines[index])
                if not row:
                    if re.match(DAY + r" ", lines[index]):
                        issues.append(Issue(stable_id("issue", document.document_id, "ING_BUCHUNGSZEILE_UNERKANNT", page.number, index),
                                            "ING_BUCHUNGSZEILE_UNERKANNT", IssueSeverity.ERROR, "Datumszeile ohne erkennbaren Betrag; Original prüfen",
                                            ev("unrecognized_booking", lines[index], page.number), None, IssueNature.MISSING_INFORMATION))
                    index += 1
                    continue
                if row.group(4) and row.group(4) not in footnotes:
                    raise ValueError("ING-Kontoauszug: Betrag mit unerklärter Zusatzziffer")
                valuta = GIRO_VALUTA.match(lines[index + 1]) if index + 1 < len(lines) else None
                if valuta is None:
                    raise ValueError("ING-Kontoauszug: Valutazeile fehlt")
                body, cursor = [row.group(2)] + ([valuta.group(2)] if valuta.group(2) else []), index + 2
                while cursor < len(lines) and lines[cursor].strip() and not GIRO_ROW.match(lines[cursor]) and not GIRO_STOP.match(lines[cursor]):
                    body.append(lines[cursor].strip())
                    cursor += 1
                amount, booked, valued = number(row.group(3)), day(row.group(1)), day(valuta.group(1))
                # 0.14.1: Fundstelle „booking“ ist der ganze Buchungsblock (wie beim comdirect-Finanzreport) – Originaltext vollständig.
                block = "\n".join(lines[index:cursor])
                row_ev, value_ev = ev("booking", block, page.number), ev("value_date", lines[index + 1], page.number)
                purpose = " ".join(body)
                purpose_ev = ev("purpose", block, page.number)
                movement_type = next((kind for pattern, kind in GIRO_TYPES if pattern.match(row.group(2))), CashMovementType.OTHER)
                if movement_type == CashMovementType.OTHER:
                    movement_type = _giro_booking_type(row.group(2), " ".join(body), number(row.group(3))) or CashMovementType.OTHER
                security = GIRO_SECURITY.search(purpose)
                if row.group(2).startswith("Zins/Dividende") and security:
                    movement_type = CashMovementType.DIVIDEND_CREDIT
                settlement = GIRO_SETTLEMENT.search(purpose)
                event_id = stable_id("event", "ing-giro", account_id, document.document_id, page.number, index, amount)
                movement = CashMovement(stable_id("cash", event_id), event_id, amount, "EUR", CashStatus.ACTUAL, account_id=account_id,
                                        evidence_ids=(row_ev,), movement_type=movement_type, status_evidence_ids=(row_ev,),
                                        booking_date=booked, booking_date_evidence_ids=(row_ev,),
                                        value_date=valued, value_date_evidence_ids=(value_ev,))
                taxes = ()
                # Die eigene Zeile „Zinsertrag“ belegt den Bruttozins. Steuerabzüge stehen in separaten Buchungen.
                if movement_type == CashMovementType.INTEREST_CREDIT and row.group(2).strip() == "Zinsertrag":
                    taxes = (TaxEvent(
                        stable_id("tax", event_id), event_id, "INCOME_TAX_STATUS", account_id=account_id, bank_id="ing",
                        booking_date=booked, value_date=valued, accrual_date=valued, tax_year=valued.year,
                        assessment_basis=amount, assessment_basis_evidence_ids=(row_ev,),
                        evidence_ids=(row_ev, value_ev), accrual_date_evidence_ids=(value_ev,), tax_year_evidence_ids=(value_ev,),
                    ),)
                # 0.69.2: Steuerabzug auf den Zins (Extra-Konto, „… 2. Kontoinhaber“ je Inhaber) als Steuerbestandteil der
                # Abbuchung. Nachträge der Verlustverrechnung bleiben reine Geldbuchungen: ihre Aufteilung in KapESt/Soli
                # steht nur im Verlustverrechnungsbeleg.
                tax_line = re.match(r"(Kapitalertragsteuer|Solidaritätszuschlag|Kirchensteuer)\b", row.group(2).strip())
                if (movement_type == CashMovementType.TAX_DEBIT and tax_line and amount < 0
                        and not re.search(r"Verlustverrechnung", purpose, re.I)):
                    tax_kind = {"Kapitalertragsteuer": "CAPITAL_GAINS_TAX", "Solidaritätszuschlag": "SOLIDARITY_SURCHARGE",
                                "Kirchensteuer": "CHURCH_TAX"}[tax_line.group(1)]
                    taxes = (TaxEvent(
                        stable_id("tax", event_id), event_id, "TAX_CHARGE", (TaxComponent(tax_kind, -amount, "EUR", (row_ev,)),),
                        cash_movement_id=movement.movement_id, account_id=account_id, bank_id="ing",
                        booking_date=booked, value_date=valued, tax_year=valued.year, evidence_ids=(row_ev, value_ev),
                        actually_withheld_tax=-amount,
                    ),)
                events.append(FinancialEvent(
                    event_id, document.document_id, "CASH_BOOKING", booked, (movement,), tax_events=taxes,
                    evidence_ids=(row_ev, value_ev, purpose_ev),
                    security_isin=security.group(1) if security else MissingValue.UNKNOWN,
                    security_identity_evidence_ids=(purpose_ev,) if security else (),
                    bank_reference=settlement.group(1) if settlement else MissingValue.UNKNOWN,
                    bank_reference_status="RECOGNIZED" if settlement else "MISSING",
                    bank_reference_evidence_ids=(purpose_ev,) if settlement else (),
                    purpose=purpose, purpose_evidence_ids=(purpose_ev,), event_date_type="booking_date", event_date_evidence_ids=(row_ev,),
                    value_date=valued, value_date_evidence_ids=(value_ev,),
                ))
                index = cursor
        # Saldoabgleich (alter Saldo + Buchungen = neuer Saldo) prüft der gemeinsame Kern als BALANCE_MISMATCH.
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version), document.document_id, self.metadata.plugin_id,
                              self.metadata.version, handler, events=tuple(events), evidence=tuple(evidence), issues=tuple(issues),
                              accounts=(account,), account_balances=balances)
