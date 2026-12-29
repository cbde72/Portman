"""Baader-/finanzen.net-zero-Wertpapierbelege; Krypto nur als Kaufabrechnung (4.70), sonst ausgeschlossen."""

from datetime import datetime, timedelta
from decimal import Decimal
import re

from portman_parsers.api import (
    Account,
    AnnualTaxStatement,
    AnnualTaxValue,
    IssueNature,
    AdvanceTaxRow,
    AccountBalance,
    ValueSource,
    AccountFunction,
    AccountType,
    CashMovement,
    CashMovementType,
    CorporateActionDetails,
    CorporateActionType,
    CashStatus,
    Depot,
    DepotPosition,
    DepotSnapshot,
    SnapshotCompleteness,
    DepotType,
    Detection,
    Evidence,
    ExchangeRate,
    FeeEffect,
    FeeEvent,
    FieldValue,
    FinancialEvent,
    Issue,
    IssueSeverity,
    ParsedDocument,
    SecurityMovement,
    SecurityTrade,
    SecurityTransferDetails,
    TransferDirection,
    TaxComponent,
    LossOffsetPot,
    LossOffsetPotState,
    LossOffsetSource,
    LossOffsetStatement,
    LossOffsetTax,
    MissingValue,
    ReversalDetails,
    TaxEvent,
)
from portman_parsers.plugins import baader_zero_csv
from portman_parsers.registry.allowlist import APPROVED_PLUGINS
from portman_parsers.utilities import stable_id, valid_isin

NUM = r"\d[\d.]*(?:,\d+)?"
DAY = r"\d{2}\.\d{2}\.\d{4}"
DEPOT = re.compile(r"Depot-Nr\.:\s*(\d+)")
# Jahressteuerbescheinigung (11. Dezember 2026).
CERTIFICATE_TITLE = re.compile(r"(?m)^\s*Steuerbescheinigung\s*$")
CERTIFICATE_YEAR = re.compile(r"für\s+das\s+Kalenderjahr\s+(20\d{2})\s*\n\s*folgende\s+Angaben\s+bescheinigt:?")
CERTIFICATE_ROW_END = re.compile(r"(?m)^[ \t]*Zeile[ \t]+(\d+)(?:[ \t]+oder[ \t]+\d+)?[ \t]+Anlage[ \t]+KAP[ \t]*$")
CERTIFICATE_AMOUNT = re.compile(r"(?m)^[ \t]*(-?\d{1,3}(?:\.\d{3})*,\d{2})[ \t]*$")
CERTIFICATE_CUSTOMER = re.compile(r"Stamm-Nr\.:\s*(\d{5,})")
CERTIFICATE_LABEL_TEXT = (
    ("income_after_loss_offset", "Höhe der Kapitalerträge"),
    ("stock_gains_reported", "davon: Gewinn aus Aktienveräußerungen"),
    ("exemption_used", "Höhe des in Anspruch genommenen Sparer-Pauschbetrages"),
    ("capital_gains_tax", "Kapitalertragsteuer"),
    ("solidarity_surcharge", "Solidaritätszuschlag"),
    ("church_tax", "Kirchensteuer zur Kapitalertragsteuer"),
    ("credited_foreign_tax", "Summe der angerechneten ausländischen Steuer"),
)
CERTIFICATE_LABELS = (
    ("income_after_loss_offset", re.compile(r"(?m)^[ \t]*Höhe\s+der\s+Kapitalerträge[ \t]*$")),
    ("stock_gains_reported", re.compile(r"(?m)^[ \t]*davon:\s+Gewinn\s+aus\s+Aktienveräußerungen\b")),
    ("exemption_used", re.compile(r"(?m)^[ \t]*Höhe\s+des\s+in\s+Anspruch\s+genommenen\s+Sparer-Pauschbetrages\b")),
    ("capital_gains_tax", re.compile(r"(?m)^[ \t]*Kapitalertragsteuer[ \t]*$")),
    ("solidarity_surcharge", re.compile(r"(?m)^[ \t]*Solidaritätszuschlag[ \t]*$")),
    ("church_tax", re.compile(r"(?m)^[ \t]*Kirchensteuer\b")),
    ("credited_foreign_tax", re.compile(r"(?m)^[ \t]*Summe\s+der\s+angerechneten\s+ausländischen\s+Steuer[ \t]*$")),
)
REF = re.compile(r"Referenz-Nr\.:\s*(\d+)")
# Vorgangsnummer einer Dividendenabrechnung; der Kontoauszug nennt sie in der Buchungszeile (Schema 1.29.0).
ORDER_REF = re.compile(r"Vorgangs-Nr\.:[ \t]*(\d{6,})[ \t]*$", re.M)
# 4.26: "Zahltag" ist der steuerliche Zufluss (Vorabpauschale: erster Werktag nach dem Zahlungszeitraum).
PAYDAY = re.compile(r"Zahltag:\s*(" + DAY + r")")
# 4.82: Dividendenabrechnung druckt „Bruttobetrag EUR …“ (bei Fremdwährung zusätzlich „Bruttobetrag USD …“ und
# „Umrechnungskurs: EUR/USD …“). Nur der EUR-Betrag wird Bruttoertrag; keine Umrechnung im Parser.
GROSS_EUR = re.compile(r"(?m)^\s*Bruttobetrag\s+EUR\s+(" + NUM + r")\s*$")
DIVIDEND_FX = re.compile(r"Umrechnungskurs:\s*EUR/([A-Z]{3})\s+(" + NUM + r")")
# Parserauftrag B1 (11. Dezember 2026): „Bemessungsgrundlage zur Kapitalertragsteuer“ bzw. „… zur KESt (Inlandsdividenden)“
# / „… zur KESt (Aktiengewinne)“ mit den Spalten „Steuerpflicht brutto“ und „Steuerpflicht netto“ (je mit Minus).
SIGNED = r"(" + NUM + r")(\s*-)?"
BASIS_ROW = re.compile(r"(?m)^[ \t]*Bemessungsgrundlage\s+zur\s+(?:Kapitalertragsteuer|KESt\s+\([^)\n]+\))[ \t]+EUR[ \t]+" + SIGNED
                       + r"[ \t]+EUR[ \t]+" + SIGNED + r"[ \t]*$")
# B2: anrechenbare Quellensteuer = Erhöhung des Merkpostens „angerechnete QueSt.“ (vorher, Erhöhung, nachher).
CREDITED_POT_ROW = re.compile(r"(?m)^[ \t]*angerechnete\s+QueSt\.[^\n]*?EUR[ \t]+" + SIGNED + r"[ \t]+EUR[ \t]+" + SIGNED
                              + r"[ \t]+EUR[ \t]+" + SIGNED + r"[ \t]*$")
FOREIGN_TAX_REFERENCE = re.compile(r"Quellensteuer|QueSt\.|ausländische\s+Steuer", re.I)
# B2: Steuerbeträge im Berechnungsteil: Belastung („… EUR x - EUR x -“) und Rückgabe durch Anrechnung („… EUR x EUR x“).
CAPITAL_TAX_CHARGED = re.compile(r"(?m)^[ \t]*Kapitalertragsteuer[ \t]+[\d,]+[ \t]*%[ \t]+EUR[ \t]+(" + NUM + r")[ \t]*-[ \t]+EUR[ \t]+("
                                 + NUM + r")[ \t]*-[ \t]*$")
CAPITAL_TAX_CREDITED = re.compile(r"(?m)^[ \t]*Kapitalertragsteuer[ \t]+[\d,]+[ \t]*%[ \t]+EUR[ \t]+(" + NUM + r")[ \t]+EUR[ \t]+("
                                  + NUM + r")[ \t]*$")
# B3: Vorabpauschalenzeilen je Fondsart, Stufe und (zeitanteilig) Monat.
ADVANCE_ROW = re.compile(r"(?m)^[ \t]*Vorabpauschale[ \t]+(\S+(?:[ \t]\S+)*?)[ \t]+(vor|nach)[ \t]+Teilfreistellung(?:[ \t]+ab[ \t]+(\S+))?"
                         r"[ \t]+EUR[ \t]+" + SIGNED + r"[ \t]+EUR[ \t]+" + SIGNED + r"[ \t]*$")
MONTHS = {"jan": 1, "feb": 2, "mär": 3, "märz": 3, "mrz": 3, "apr": 4, "mai": 5, "jun": 6, "juni": 6, "jul": 7, "juli": 7,
          "aug": 8, "sep": 9, "sept": 9, "okt": 10, "nov": 11, "dez": 12}
# B7: steuerfreie Leistung aus dem steuerlichen Einlagekonto (§ 27 KStG) in den Bemessungsgrundlagen.
CAPITAL_REPAYMENT_ROW = re.compile(r"(?m)^[ \t]*Leistungen\s+steuerliches\s+Einlagekonto[^\n]*?EUR[ \t]+" + SIGNED
                                   + r"[ \t]+EUR[ \t]+" + SIGNED + r"[ \t]*$")
SEC = re.compile(r"Nominale\s+ISIN:\s*([A-Z0-9]{12})\s+WKN:\s*(\w{6})[^\n]*\n\s*STK\s+(" + NUM + r")\s+([^\n]+)")
POS = re.compile(r"(?m)^\s*Stück\s+(" + NUM + r")\s+WKN:\s*(\w{6})\s+([A-Z]{3})\s+(" + NUM + r")\s+(" + NUM + r")\s+(?:([A-Z]{3})\s*)?$")
TOTAL = re.compile(r"Depotwert\s+(" + NUM + r")\s+EUR")
# 4.62: Bestandszeile ohne Kurs („Kurs nicht vorhanden“) – Stückzahl belegt, Kurs und Kurswert unbekannt; der Depotwert
# enthält diese Position nicht.
POS_NO_PRICE = re.compile(r"(?m)^\s*Stück\s+(" + NUM + r")\s+WKN:\s*(\w{6})\s+Kurs\s+nicht\s+vorhanden\s*$")
POS_ANY = re.compile(r"(?m)^\s*Stück\s+" + NUM + r"\s+WKN:")
CRYPTO_TITLE = re.compile(r"Abrechnung\s+über\s+den\s+Kauf\s+von\s+Kryptowerten", re.I)
# 4.70: Kaufabrechnung eines Kryptowerts (finanzen.net zero, Ausführung außerbörslich). Keine ISIN/WKN, nur das Kürzel.
CRYPTO_REFERENCE = re.compile(r"Vorgangs-Nr\.:\s*(KRY\s*\d+)")
CRYPTO_ROW = re.compile(r"(?m)^\s*STK\s+(" + NUM + r")\s+(\S.*?)\s+([A-Z]{3})\s+(" + NUM + r")\s*$")
CRYPTO_EXECUTION = re.compile(r"(?m)^\s*STK\s+(" + NUM + r")\s+([A-Z]{3})\s+(" + NUM + r")\s+.+?\s+(" + DAY + r")\s+\d{2}:\d{2}")
DIVIDEND_TITLE = re.compile(
    r"(?m)^\s*(?:Dividendenabrechnung|Dividende\s+AbzStEntModG|Dividende\s+§\s*27|Anpassung\s+Quellensteuer\s+auf\s+[\d,]+\s*%"
    r"|Neuabrechnung\s+wegen\s+fehlender\s+Kapitalertragsteuer)")
# Buchungsanzeigen; der Text dieser Belege hat teils keine Wortabstände („KapitalveränderungBonusaktien“).
ACTION_TITLE = re.compile(r"(?m)^\s*(Split|Kapital\s*veränderung\s*Bonus\s*aktien|Neuabrechnung\s*mit\s*Anschaffungskosten"
                          r"|Anpassung\s*steuerlicher\s*Anschaffungskosten)\s*(STORNO)?\s*$")
# 4.60: Kontoauszug des Verrechnungskontos (täglich bzw. Periode). Zwei Textlagen: eine Angabe je Zeile oder eine
# Buchung je Zeile („Buchungstag Erläuterung Valuta Betrag [-] Rest“); beide werden auf die erste zurückgeführt.
STATEMENT_TITLE = re.compile(r"(?m)^\s*(Tageskontoauszug|Perioden-Kontoauszug):\s*([A-Z]{3})-Konto\s*$")
STATEMENT_AMOUNT = r"\d{1,3}(?:\.\d{3})*,\d{2}"
STATEMENT_ROW = re.compile(r"^(" + DAY + r") (.+?) (" + DAY + r") (" + STATEMENT_AMOUNT + r")(?: (-))?(?: (.*))?$")
STATEMENT_BALANCE = re.compile(r"^Kontostand in ([A-Z]{3}) am (" + DAY + r")(?: (" + STATEMENT_AMOUNT + r")(?: (-))?)?$")
STATEMENT_STOP = re.compile(r"^(?:Übertrag:|Kontostand in [A-Z]{3} am|Seite \d+/\d+|Dieses Dokument|KKTKK|Bitte beachten)")
# 4.71: Buchungstext „Krypto Kauf KRY <Nr> <Name> STK <Stück> Kurs <Währung> <Kurs> …“ im Perioden-/Tageskontoauszug.
STATEMENT_SHARE_QUANTITY = re.compile(r"(?<!\S)STK\s+(\d+(?:\.\d{3})*(?:,\d+)?)(?=\s|$)")
STATEMENT_CRYPTO_BUY = re.compile(r"^Krypto Kauf\s+KRY\s*(\d+)\s+(.+?)\s+STK\s+(" + NUM + r")\s+Kurs\s+([A-Z]{3})\s+(" + NUM + r")(?=\s|$)")
STATEMENT_TYPES = (
    (re.compile(r"^Kauf$"), CashMovementType.SECURITY_BUY, None),
    (re.compile(r"^Verkauf$"), CashMovementType.SECURITY_SELL, None),
    (re.compile(r"^Storno\b"), CashMovementType.REVERSAL, None),
    (re.compile(r"^Coupons/Dividende$"), CashMovementType.DIVIDEND_CREDIT, True),
    (re.compile(r"^(?:Gutschrift|Lastschrift aktiv)$"), CashMovementType.DEPOSIT, True),
    (re.compile(r"^Vorabpauschale\b"), CashMovementType.TAX_DEBIT, False),
    (re.compile(r"^Steuerausgleich$"), None, None),
)


# B6: Erträgnisaufstellung – Summennachweis „EUR / Betrag / [-] / Bezeichnung / [(Zeile n Anlage KAP)]“ je Zeile.
SUMMARY_TITLE = re.compile(r"Summennachweis\s+der\s+Kapitalerträge\s+für\s+den\s+Zeitraum\s+vom\s+(" + DAY + r")\s+bis\s+(" + DAY + r")")
SUMMARY_ROW = re.compile(r"(?m)^[ \t]*EUR[ \t]*\n[ \t]*(" + NUM + r")[ \t]*\n(?:[ \t]*(-)[ \t]*\n)?[ \t]*([^\n]*?\S)[ \t]*"
                         r"(?:\n[ \t]*\(Zeile[ \t]+(\d+)[ \t]+Anlage[ \t]+KAP\))?[ \t]*$")
SUMMARY_LABELS = (
    (re.compile(r"^Positive laufende Erträge\b"), "positive_current_income"),
    (re.compile(r"^Aktien-Veräußerungsgewinne\b.*\bNr\.\s*1\b"), "stock_gains"),
    (re.compile(r"^Aktien-Veräußerungsgewinne\b"), "stock_gains_reported"),
    (re.compile(r"^Aktien-Veräußerungsverluste\b"), "stock_losses"),
    (re.compile(r"^Erhöhung Aktien-Verlustverrechnungstopf$"), "stock_loss_pot_increase"),
    (re.compile(r"^Inanspruchnahme Aktien-Verlustverrechnungstopf$"), "stock_loss_pot_used"),
    (re.compile(r"^Höhe der Kapitalerträge nach Verlustverrechnung$"), "income_after_loss_offset"),
    (re.compile(r"^Reduzierung Bemessungsgrundlage aufgrund Quellensteueranrechnung$"), "basis_reduction_foreign_tax"),
    (re.compile(r"^Bemessungsgrundlage zur Kapitalertragsteuer$"), "capital_gains_tax_basis"),
    (re.compile(r"^(?:[\d,]+\s*%\s*)?Kapitalertragsteuer$"), "capital_gains_tax"),
    (re.compile(r"^(?:[\d,]+\s*%\s*)?Solidaritätszuschlag$"), "solidarity_surcharge"),
    (re.compile(r"^(?:[\d,]+\s*%\s*)?Kirchensteuer$"), "church_tax"),
    (re.compile(r"^Quellensteuer-Abzug$"), "foreign_tax_withheld"),
    (re.compile(r"^In Einzelerträgen entstandene anrechenbare Quellensteuer$"), "creditable_foreign_tax_arisen"),
    (re.compile(r"^Angerechnete Quellensteuer$"), "credited_foreign_tax"),
    (re.compile(r"^Erhöhung Quellensteuertopf$"), "foreign_tax_pot_increase"),
    (re.compile(r"^Inanspruchnahme Quellensteuertopf$"), "foreign_tax_pot_used"),
    (re.compile(r"Sparer-Pauschbetrag", re.I), "exemption_used"),
)


def money(value):
    return Decimal(value.replace(".", "").replace(",", "."))


def signed_amount(match, index):
    """Betrag aus Gruppe ``index`` mit nachgestelltem Minus aus Gruppe ``index + 1``."""
    return money(match.group(index)) * (-1 if match.group(index + 1) else 1)


def tax_bases(text, ev):
    """B1: Bemessungsgrundlage brutto/netto. Genau eine Zeile → (brutto, netto, Fundstelle); sonst unbekannt (keine Summe).
    Zusätzlich die netto-Spalte der letzten Zeile als bisheriges ``taxable_basis``."""
    rows = list(BASIS_ROW.finditer(text))
    if not rows:
        return MissingValue.UNKNOWN, MissingValue.UNKNOWN, (), None, None
    last = rows[-1]
    last_ev = ev("taxable_basis", last.group(0).strip())[0]
    if len({row.group(0).strip() for row in rows}) != 1:
        return MissingValue.UNKNOWN, MissingValue.UNKNOWN, (), signed_amount(last, 3), last_ev
    return signed_amount(last, 1), signed_amount(last, 3), (last_ev,), signed_amount(last, 3), last_ev


def date(value):
    return datetime.strptime(value, "%d.%m.%Y").date()


def required(pattern, text, label):
    found = pattern.search(text) if hasattr(pattern, "search") else re.search(pattern, text, re.M)
    if not found:
        raise ValueError(f"Baader-Beleg: {label} fehlt oder hat ein unbekanntes Format")
    return found


class BaaderPlugin:
    metadata = next(item for item in APPROVED_PLUGINS if item.plugin_id == "baader.pdf")

    def detect(self, document):
        from .document_information import detect_information
        information = detect_information(document, self.metadata)
        if information:
            return information
        # 4.65: finanzen.net-zero-Depotübersicht (CSV) – erkannt allein an der vollständigen Kopfzeile.
        csv_detection = baader_zero_csv.detect(document, self.metadata)
        if csv_detection:
            return csv_detection
        text = document.text
        statement = STATEMENT_TITLE.search(text)
        if "Baader Bank" in text and statement and re.search(r"Konto-Nr\.:\s*\d+", text):
            handler = "tageskontoauszug" if statement.group(1) == "Tageskontoauszug" else "periodenkontoauszug"
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == handler)
            return (Detection(self.metadata.plugin_id, self.metadata.version, handler, label, Decimal("0.99"),
                              "Baader Bank, Kontonummer und Kontoauszugstitel erkannt"),)
        # 4.55: Steuerausgleichsrechnung (Verrechnungstöpfe, Erstattung) – ohne Depotnummer.
        if "Baader Bank" in text and re.search(r"(?m)^\s*Steuerausgleichsrechnung\s*$", text) and re.search(r"Verrechnungstöpfe", text):
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "steuerausgleich")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "steuerausgleich", label, Decimal("0.99"),
                              "Baader Bank und Steuerausgleichsrechnung erkannt"),)
        # Jahressteuerbescheinigung (11. Dezember 2026): für alle Konten/Depots eines Kunden, nur Stamm-Nr.
        if "Baader Bank" in text and CERTIFICATE_TITLE.search(text) and CERTIFICATE_YEAR.search(text):
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "steuerbescheinigung")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "steuerbescheinigung", label, Decimal("0.99"),
                              "Baader Bank und Jahressteuerbescheinigung erkannt"),)
        # B6: Erträgnisaufstellung mit Summennachweis (Jahressummen der Bank, ohne Depot-Nr. im Kopf).
        if "Baader Bank" in text and "Erträgnisaufstellung" in text and SUMMARY_TITLE.search(text):
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "ertraegnisaufstellung")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "ertraegnisaufstellung", label, Decimal("0.99"),
                              "Baader Bank, Erträgnisaufstellung mit Summennachweis erkannt"),)
        if "Baader Bank" in text and CRYPTO_TITLE.search(text) and CRYPTO_REFERENCE.search(text) and "Kennung:" in text:
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "kryptoabrechnung")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "kryptoabrechnung", label, Decimal("0.99"),
                              "Baader Bank, Krypto-Kaufabrechnung mit Vorgangsnummer erkannt"),)
        if "Baader Bank" not in text or not DEPOT.search(text) or CRYPTO_TITLE.search(text):
            return ()
        # 4.61: weitere Dividendentitel (Dividende nach AbzStEntModG/§ 27, Neuabrechnung, Quellensteueranpassung) und
        # Buchungsanzeigen zu Kapitalmaßnahmen (Split, Bonusaktien, Anpassung der Anschaffungskosten).
        income_title = DIVIDEND_TITLE.search(text)
        action_title = ACTION_TITLE.search(text) if re.search(r"Buchungsanzeige", text) else None
        pairs = (
            ("quartalsaufstellung", "Quartalsaufstellung"),
            ("jahresdepotauszug", "Depotauszug per"),
            ("dividende", income_title.group(0) if income_title else "Dividendenabrechnung"),
            ("kapitalmassnahme", action_title.group(0) if action_title else None),
            ("vorabpauschale", "Vorabpauschale"),
            ("depotuebertrag", "Depoteinlieferung" if "Depoteinlieferung" in text else "Depotauslieferung"),
            ("wertpapierabrechnung", "Wertpapierabrechnung:"),
        )
        handler = next((key for key, marker in pairs if marker and marker in text), None)
        if not handler:
            return ()
        label = next(item.document_type for item in self.metadata.handlers if item.handler_id == handler)
        return (
            Detection(self.metadata.plugin_id, self.metadata.version, handler, label, Decimal("0.99"), "Baader Bank, Depotnummer und Dokumenttitel erkannt"),
        )

    def parse(self, document, detection):
        from .document_information import is_information, parse_information
        if is_information(self.metadata, detection.handler_id):
            return parse_information(document, detection, self.metadata)
        if detection.handler_id == baader_zero_csv.HANDLER:
            return baader_zero_csv.parse(document, self.metadata)
        if detection.handler_id in {"tageskontoauszug", "periodenkontoauszug"}:
            return self._statement(document, detection)
        if detection.handler_id == "steuerausgleich":
            return self._tax_adjustment(document, detection)
        if detection.handler_id == "kryptoabrechnung":
            return self._crypto_trade(document, detection)
        if detection.handler_id == "ertraegnisaufstellung":
            return self._annual_statement(document, detection)
        if detection.handler_id == "steuerbescheinigung":
            return self._tax_certificate(document, detection)
        depot_match = required(DEPOT, document.text, "Depotnummer")
        depot_no = depot_match.group(1)
        depot_id = stable_id("depot", "baader", depot_no)
        evidences = []

        def evidence(field, excerpt, page=None):
            source = next((p for p in document.pages if (page is None or p.number == page) and excerpt in p.text), None)
            if not source:
                raise ValueError(f"Baader-Evidence fehlt auf der Originalseite: {field}")
            identity = stable_id("evidence", document.document_id, source.number, field, excerpt)
            if not any(item.evidence_id == identity for item in evidences):
                evidences.append(
                    Evidence(
                        identity,
                        document.document_id,
                        source.number,
                        field,
                        excerpt,
                        f"page:{source.number}",
                        document.source_hash,
                        self.metadata.plugin_id,
                        detection.handler_id,
                        self.metadata.version,
                    )
                )
            return identity, source.number

        depot_ev, depot_page = evidence("depot_number", depot_match.group(0))
        depot = Depot(
            depot_id,
            bank_name=FieldValue.manual("Baader Bank"),
            depot_name=FieldValue.manual("finanzen.net zero Depot"),
            depot_number=FieldValue.from_pdf(depot_no, depot_page, depot_ev),
            base_currency=FieldValue.manual("EUR"),
            depot_type=FieldValue.manual(DepotType.WERTPAPIER),
        )
        if detection.handler_id in {"quartalsaufstellung", "jahresdepotauszug"}:
            events, snapshots = (), (self._snapshot(document, detection.handler_id, depot_id, evidence),)
        else:
            events, snapshots = ((self._capital_action(document, depot_id, evidence) if detection.handler_id == "kapitalmassnahme"
                                  else self._event(document, detection.handler_id, depot_id, evidence)),), ()
        attributes = {}
        issues = self._gross_check(events) if detection.handler_id == "dividende" else ()
        if detection.handler_id in {"dividende", "vorabpauschale"}:
            attributes["quantity"] = str(money(required(SEC, document.text, "Wertpapierkopf").group(3)))
        loss_offsets = (self._tax_pot_state(document, depot_no, events[0], evidence)
                        if detection.handler_id in {"dividende", "vorabpauschale", "wertpapierabrechnung"} and events else ())
        return ParsedDocument(
            stable_id("result", document.document_id, self.metadata.version),
            document.document_id,
            self.metadata.plugin_id,
            self.metadata.version,
            detection.handler_id,
            events=events,
            evidence=tuple(evidences),
            depots=(depot,),
            depot_snapshots=snapshots,
            attributes=attributes,
            loss_offsets=loss_offsets,
            issues=issues,
        )

    @staticmethod
    def _gross_check(events):
        """4.82: Kontrolle Bruttobetrag EUR − Steuern = Gutschrift (nur EUR-Gutschrift); Abweichung als Hinweis, der
        Bruttobetrag bleibt laut Beleg."""
        issues = []
        for event in events:
            tax = event.tax_events[0] if event.tax_events else None
            if tax is None or not isinstance(tax.gross_income, Decimal) or not event.cash_movements:
                continue
            cash = event.cash_movements[0]
            if cash.currency != "EUR":
                continue
            taxes = sum((item.amount for item in tax.components), Decimal())
            if tax.gross_income - taxes != abs(cash.amount):
                issues.append(Issue(stable_id("issue", event.event_id, "gross-check"), "BAADER_GROSS_MISMATCH", IssueSeverity.WARNING,
                                    "Bruttobetrag EUR abzüglich Steuern ergibt nicht die Gutschrift; Bruttobetrag laut Beleg übernommen.",
                                    event_id=event.event_id))
        return tuple(issues)

    def _tax_pot_state(self, document, depot_no, event, ev):
        """4.48/4.55: „Merkposten / Steuertöpfe vorher – Erhöhung/Reduktion – nachher“ als Quellenstand im Schema der
        Verlustverrechnung. Mehrere Zeilen derselben Art bilden eine Kette (nachher = vorher der nächsten Zeile)."""
        text = document.text
        start = text.find("Merkposten")
        if start < 0 or not hasattr(event.event_date, "isoformat"):
            return ()
        end = text.find("Bemessungsgrundlagen", start)
        signed = r"(\d[\d.]*,\d{2})(\s*-)?"
        row = re.compile(r"(?m)^\s*(Kapitalertragsteuer|Solidaritätszuschlag|Kirchensteuer|angerechnete QueSt\.[^\n]*?|Quellensteuertopf"
                         r"|Aktienverlusttopf(?:[ \t]+\(AVT\))?|Allgemeiner Verlusttopf|Verlusttopf allgemein)"
                         r"\s+EUR\s+" + signed + r"\s+EUR\s+" + signed + r"\s+EUR\s+" + signed + r"\s*$")
        kinds = {"Kapitalertragsteuer": "CAPITAL_GAINS_TAX", "Solidaritätszuschlag": "SOLIDARITY_SURCHARGE", "Kirchensteuer": "CHURCH_TAX"}
        chains = {}
        for found in row.finditer(text[start : end if end >= 0 else len(text)]):
            values = [money(found.group(index)) * (-1 if found.group(index + 1) else 1) for index in (2, 4, 6)]
            if values[0] + values[1] != values[2]:
                raise ValueError("Baader-Steuertopf: vorher + Erhöhung/Reduktion ≠ nachher")
            label = found.group(1)
            if label.startswith("Aktienverlusttopf"):
                key = LossOffsetPot.STOCK_LOSSES
            elif label.startswith(("Allgemeiner Verlusttopf", "Verlusttopf allgemein")):
                key = LossOffsetPot.OTHER_LOSSES
            else:
                key = kinds.get(label) or (LossOffsetPot.CREDITED_FOREIGN_TAX if label.startswith("angerechnete") else LossOffsetPot.FOREIGN_TAX)
            evidence_id, _page = ev("loss_offset_pot_state", found.group(0).strip())
            chain = chains.setdefault(key, [])
            if chain and chain[-1][1] != values[0]:
                raise ValueError("Baader-Steuertopf: Zeilen derselben Art bilden keine Kette")
            chain.append((values[0], values[2], evidence_id))
        if not chains:
            return ()
        pots, taxes = [], []
        for key, chain in chains.items():
            evs = tuple(item[2] for item in chain)
            if isinstance(key, LossOffsetPot):
                pots.append(LossOffsetPotState(key, chain[0][0], chain[-1][1], evs))
            else:
                taxes.append(LossOffsetTax(key, 0, MissingValue.UNKNOWN, chain[0][0], chain[-1][1], evidence_ids=evs))
        value_date = event.trades[0].value_date if len(event.trades) == 1 else MissingValue.UNKNOWN
        return (LossOffsetStatement(
            stable_id("loss-offset", "baader", event.event_id), document.document_id, "baader", LossOffsetSource.TAX_NOTICE_STATE,
            event.event_date.year, event.event_date, value_date=value_date, depot_number=depot_no, pots=tuple(pots), taxes=tuple(taxes),
            evidence_ids=tuple(item[2] for chain in chains.values() for item in chain)),)

    def _snapshot(self, document, handler, depot_id, ev):
        text = document.text
        pattern = r"MIFID II per\s+(" + DAY + r")" if handler == "quartalsaufstellung" else r"Depotauszug\s+per\s+(" + DAY + r")"
        dated = required(pattern, text, "Bestandsstichtag")
        as_of = date(dated.group(1))
        positions = []
        for page in document.pages:
            rows = sorted([*POS.finditer(page.text), *POS_NO_PRICE.finditer(page.text)], key=lambda match: match.start())
            if len(POS_ANY.findall(page.text)) != len(rows):
                raise ValueError("Baader-Depotstand: Bestandszeile mit unbekanntem Format")
            for index, row in enumerate(rows):
                block = page.text[row.start() : rows[index + 1].start() if index + 1 < len(rows) else len(page.text)]
                isin = required(r"ISIN:\s*([A-Z0-9]{12})", block, "Bestands-ISIN").group(1)
                if not valid_isin(isin):
                    raise ValueError("Ungültige ISIN im Baader-Depotstand")
                name = required(r"ISIN:[^\n]*\n\s*([^\n]+)", block, "Wertpapiername").group(1).strip()
                if row.re is POS_NO_PRICE:
                    quantity = money(row.group(1))
                    if quantity <= 0:
                        raise ValueError("Unzulässige Baader-Bestandswerte")
                    eid, pno = ev("depot_position", row.group(0).strip(), page.number)
                    positions.append(DepotPosition(
                        stable_id("position", depot_id, isin), FieldValue.from_pdf(isin, pno, eid), FieldValue.from_pdf(quantity, pno, eid),
                        security_name=FieldValue.from_pdf(name, pno, eid), security_wkn=FieldValue.from_pdf(row.group(2), pno, eid)))
                    continue
                quantity, price, value = money(row.group(1)), money(row.group(4)), money(row.group(5))
                if quantity <= 0 or value < 0 or (row.group(6) or "EUR") != "EUR":
                    raise ValueError("Unzulässige Baader-Bestandswerte")
                if row.group(3) == "EUR" and abs(quantity * price - value) > Decimal("0.02"):
                    raise ValueError("Baader-Stückzahl, Kurs und Kurswert stimmen nicht überein")
                eid, pno = ev("depot_position", row.group(0).strip(), page.number)
                pdf = lambda value: FieldValue.from_pdf(value, pno, eid)
                positions.append(
                    DepotPosition(
                        stable_id("position", depot_id, isin),
                        pdf(isin),
                        pdf(quantity),
                        security_name=pdf(name),
                        market_value=pdf(value),
                        currency=pdf("EUR"),
                        price=pdf(price),
                        price_currency=pdf(row.group(3)),
                        price_date=pdf(as_of),
                        security_wkn=pdf(row.group(2)),
                    )
                )
        total_match = required(TOTAL, text, "Depotwert")
        total = money(total_match.group(1))
        if not positions or len({p.security_id.value for p in positions}) != len(positions):
            raise ValueError("Keine eindeutigen Baader-Positionen erkannt")
        # 4.62: Positionen ohne Kurs zählen nicht zum Depotwert; jede Bestandszeile ist oben erkannt (sonst Fehler).
        if sum((p.market_value.value for p in positions if not isinstance(p.market_value.value, MissingValue)), Decimal()) != total:
            raise ValueError("Baader-Positionssumme stimmt nicht mit dem Depotwert überein")
        total_ev, total_page = ev("depot_total", total_match.group(0))
        date_ev, date_page = ev("snapshot_date", dated.group(0))
        return DepotSnapshot(
            stable_id("snapshot", depot_id, as_of, document.document_id),
            depot_id,
            FieldValue.from_pdf(as_of, date_page, date_ev),
            tuple(positions),
            FieldValue.from_pdf(total, total_page, total_ev),
            FieldValue.from_pdf("EUR", total_page, total_ev),
            # 4.25: Depotwert ausgewiesen und Positionssumme oben exakt abgestimmt.
            FieldValue.from_pdf(SnapshotCompleteness.COMPLETE, total_page, total_ev),
        )

    def _event(self, document, handler, depot_id, ev):
        if handler == "wertpapierabrechnung":
            return self._trade(document, depot_id, ev)
        text = document.text
        sec = required(SEC, text, "Wertpapierkopf")
        isin, wkn, quantity, name = sec.group(1), sec.group(2), money(sec.group(3)), sec.group(4).strip()
        if not valid_isin(isin) or quantity <= 0:
            raise ValueError("Ungültige ISIN oder Stückzahl im Baader-Ereignis")
        sec_ev, _ = ev("security", sec.group(0))
        if handler == "depotuebertrag":
            # 4.24: Richtung nur aus dem Belegtitel; das eigene Depot ist Ziel (Einlieferung) bzw. Quelle
            # (Auslieferung). Die Gegenstelle nennt der Beleg nicht – sie bleibt unbekannt.
            titles = {match.group(1) for match in re.finditer(r"(?m)^\s*(Depoteinlieferung|Depotauslieferung)\s*$", text)}
            if len(titles) != 1:
                raise ValueError("Baader-Beleg: Übertragsrichtung fehlt oder ist widersprüchlich")
            title = titles.pop()
            inbound = title == "Depoteinlieferung"
            title_ev, _ = ev("transfer_direction", title)
            depot_match = DEPOT.search(text)
            own_depot_ev, _ = ev("depot_number", depot_match.group(0))
            valued = required(r"Lagerstelle:\s*\d+\s+Valuta:\s*(" + DAY + r")", text, "Übertragsvaluta")
            referenced = required(r"(?:EINLIEFERUNG|AUSLIEFERUNG)-(\d+[.]\d+)", text, "Übertragsreferenz")
            when, reference = date(valued.group(1)), referenced.group(1)
            val_ev, _ = ev("value_date", valued.group(0))
            ref_ev, _ = ev("reference", referenced.group(0))
            event_id = stable_id("event", "baader-transfer", reference, isin)
            movement = SecurityMovement(stable_id("security", event_id), event_id, isin, quantity if inbound else -quantity, (sec_ev, val_ev), depot_id)
            own = {"target_depot_ref" if inbound else "source_depot_ref": depot_match.group(1),
                   "target_depot_ref_evidence_ids" if inbound else "source_depot_ref_evidence_ids": (own_depot_ev,)}
            details = SecurityTransferDetails(
                direction=TransferDirection.INBOUND if inbound else TransferDirection.OUTBOUND,
                direction_evidence_ids=(title_ev,),
                security_isin=isin, security_isin_evidence_ids=(sec_ev,),
                quantity=quantity, quantity_evidence_ids=(sec_ev,),
                transfer_date=when, transfer_date_evidence_ids=(val_ev,),
                reference=reference, reference_evidence_ids=(ref_ev,),
                **own,
            )
            return FinancialEvent(
                event_id,
                document.document_id,
                "TRANSFER_IN" if inbound else "TRANSFER_OUT",
                when,
                security_movements=(movement,),
                evidence_ids=(title_ev, sec_ev, val_ev, ref_ev),
                security_name=name,
                security_wkn=wkn,
                security_isin=isin,
                security_identity_evidence_ids=(sec_ev,),
                bank_reference=reference,
                bank_reference_status="RECOGNIZED",
                bank_reference_evidence_ids=(ref_ev,),
                transfer_details=details,
            )
        referenced = required(REF, text, "Referenznummer")
        reference = referenced.group(1)
        ref_ev, _ = ev("reference", referenced.group(0))
        direction = "Gunsten" if handler == "dividende" else "Lasten"
        settled = required(r"Zu\s+" + direction + r"\s+Konto\s+(\d+)\s+Valuta:\s*(" + DAY + r")\s+([A-Z]{3})\s+(" + NUM + r")", text, "Abrechnung")
        when, currency, amount = date(settled.group(2)), settled.group(3), money(settled.group(4))
        settle_ev, _ = ev("settlement", settled.group(0))
        components, tax_evs = [], []
        for kind, label in (
            ("CAPITAL_GAINS_TAX", "Kapitalertragsteuer"),
            ("SOLIDARITY_SURCHARGE", "Solidaritätszuschlag"),
            ("CHURCH_TAX", "Kirchensteuer"),
            ("WITHHOLDING_TAX", "Quellensteuer"),
        ):
            match = re.search(r"(?m)^\s*(?:US-)?" + label + r"\s+EUR\s+(" + NUM + r")\s*-?\s*$", text)
            # B2: eine gedruckte 0,00 ist ein belegter Betrag (bisher verworfen); eine fehlende Zeile bleibt unbekannt.
            if match:
                tax_ev = ev("tax", match.group(0).strip())[0]
                components.append(TaxComponent(kind, money(match.group(1)), "EUR", (tax_ev,)))
                tax_evs.append(tax_ev)
        if handler == "dividende" and not any(item.kind == "CAPITAL_GAINS_TAX" for item in components):
            # B2: Kopfzeile fehlt, weil die angerechnete Quellensteuer die KapESt vollständig deckt: belegt durch genau eine
            # Belastungs- und genau eine Rückgabezeile mit gleichem Betrag (netto). Keine Rechnung über Sätze.
            charged, credited = list(CAPITAL_TAX_CHARGED.finditer(text)), list(CAPITAL_TAX_CREDITED.finditer(text))
            if (len(charged) == 1 and len(credited) == 1 and money(charged[0].group(2)) == money(credited[0].group(2))
                    and not re.search(r"(?m)^\s*Kapitalertragsteuer\s+EUR\s+" + NUM + r"\s*-?\s*$", text)):
                zero_evs = (ev("tax", charged[0].group(0).strip())[0], ev("tax", credited[0].group(0).strip())[0])
                components.insert(0, TaxComponent("CAPITAL_GAINS_TAX", Decimal("0"), "EUR", zero_evs))
                tax_evs.extend(zero_evs)
        tax_total = sum((item.amount for item in components), Decimal())
        if handler == "vorabpauschale" and abs(tax_total - amount) > Decimal("0.01"):
            raise ValueError("Baader-Steuerkomponenten passen nicht zur Vorabpauschalen-Belastung")
        reversal = bool(re.search(r"\bStorno\b|\bStornierung\b", text, re.I))
        # Ein Baader-Storno wiederholt die Abrechnung mit „STORNO“, nennt aber keine Referenz des Originals.
        # Keine geratene Verknüpfung: reversal_of_event_id bleibt leer, belegt ist nur die stornierte Stückzahl.
        reversal_details = ReversalDetails(quantity=quantity, quantity_evidence_ids=(sec_ev,)) if reversal else None
        event_id = stable_id("event", "baader-income" if handler == "dividende" else "baader-advance", reference, isin)
        signed = amount if handler == "dividende" else -amount
        if reversal:
            signed = -signed
        cash_id = stable_id("cash", event_id)
        cash = CashMovement(
            cash_id,
            event_id,
            signed,
            currency,
            CashStatus.EXPECTED,
            account_ref="Baader Konto " + settled.group(1),
            evidence_ids=(settle_ev,),
            status_evidence_ids=(settle_ev,),
            value_date=when,
            value_date_evidence_ids=(settle_ev,),
            movement_type=CashMovementType.REVERSAL if reversal else CashMovementType.DIVIDEND_CREDIT if handler == "dividende" else CashMovementType.TAX_DEBIT,
        )
        orders = {match.group(1): match for match in ORDER_REF.finditer(text)}
        order_match = next(iter(orders.values())) if len(orders) == 1 and handler == "dividende" else None
        order_ev = ev("order_reference", order_match.group(0).strip())[0] if order_match else None
        payday = PAYDAY.search(text)
        payday_ev = ev("tax_accrual_date", payday.group(0))[0] if payday else None
        accrual = date(payday.group(1)) if payday else None
        # Steuerjahr = Jahr des belegten Zuflusses; ohne Zahltag bleibt es bei der Vorabpauschale unbekannt
        # (Dividenden behalten das bisherige Valutajahr ohne eigene Fundstelle).
        tax_year = accrual.year if accrual else (None if handler == "vorabpauschale" else when.year)
        assessment_basis, taxable_amount, basis_evs, taxable_basis, basis_ev = tax_bases(text, ev)
        credited_rows = list(CREDITED_POT_ROW.finditer(text))
        creditable, creditable_evs = MissingValue.UNKNOWN, ()
        if handler == "dividende" and len(credited_rows) == 1:
            creditable = signed_amount(credited_rows[0], 3)
            creditable_evs = (ev("creditable_foreign_tax", credited_rows[0].group(0).strip())[0],)
        repayment_rows = list(CAPITAL_REPAYMENT_ROW.finditer(text))
        repayment, repayment_evs = MissingValue.UNKNOWN, ()
        if handler == "dividende" and len(repayment_rows) == 1:
            repayment = signed_amount(repayment_rows[0], 1)
            repayment_evs = (ev("capital_repayment", repayment_rows[0].group(0).strip())[0],)
        printed_rows, fund_types, fund_evs = [], set(), ()
        if handler == "vorabpauschale":
            for row in ADVANCE_ROW.finditer(text):
                row_ev = ev("advance_row", row.group(0).strip())[0]
                month = MONTHS.get((row.group(3) or "").rstrip(".").casefold(), MissingValue.UNKNOWN)
                fund_types.add(row.group(1))
                printed_rows.append(AdvanceTaxRow(
                    "BEFORE_PARTIAL_EXEMPTION" if row.group(2) == "vor" else "AFTER_PARTIAL_EXEMPTION", row.group(1),
                    signed_amount(row, 4), signed_amount(row, 6), month, (row_ev,)))
                fund_evs = fund_evs or (row_ev,)
        # 4.48: Vorabpauschale vor Teilfreistellung nur als einzelne ausgewiesene Zeile; mehrere Monatszeilen (Zwölftelung)
        # werden nicht addiert (keine Berechnung im Parser).
        advance_rows = list(re.finditer(r"(?m)^\s*Vorabpauschale\s+[^\n]*?vor\s+Teilfreistellung[^\n]*?EUR\s+(" + NUM + r")\s+EUR\s+" + NUM, text))
        advance_base = money(advance_rows[0].group(1)) if handler == "vorabpauschale" and len(advance_rows) == 1 else MissingValue.UNKNOWN
        if advance_rows and len(advance_rows) == 1 and handler == "vorabpauschale":
            tax_evs.append(ev("advance_tax_base", advance_rows[0].group(0).strip())[0])
        gross, gross_ev, exchange_rates = MissingValue.UNKNOWN, None, ()
        if handler == "dividende" and not reversal:
            printed = list(GROSS_EUR.finditer(text))
            if printed and len({money(match.group(1)) for match in printed}) == 1:
                gross = money(printed[0].group(1))
                gross_ev = ev("gross_income", printed[0].group(0).strip())[0]
            # Mini-Dividenden (z. B. NVIDIA): Wenn die vollständige Steuerberechnung und der Geldbetrag
            # exakt aufgehen, ist auch ohne eigene Quellensteuerzeile der Nullbetrag belegbar.
            # Eine ausländische Steuer, Anrechnung oder Rückgabe kann sonst im Geldbetrag verborgen sein.
            if (creditable is MissingValue.UNKNOWN and not credited_rows and currency == "EUR" and gross_ev
                    and gross == assessment_basis == taxable_amount and gross - amount == tax_total
                    and "Darstellung der steuerlichen Berechnungsgrundlagen" in text
                    and not FOREIGN_TAX_REFERENCE.search(text)
                    and not CAPITAL_TAX_CREDITED.search(text)):
                charged = list(CAPITAL_TAX_CHARGED.finditer(text))
                capital = [component for component in components if component.kind == "CAPITAL_GAINS_TAX"]
                if (len(charged) == len(capital) == 1
                        and money(charged[0].group(1)) == money(charged[0].group(2)) == capital[0].amount
                        and all(component.kind in {"CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE", "CHURCH_TAX"}
                                and component.amount >= 0 for component in components)):
                    creditable = Decimal("0")
                    creditable_evs = tuple(dict.fromkeys((gross_ev, settle_ev, *tax_evs, *basis_evs)))
            # Vollständige Einlagenrückgewähr (Vonovia): Brutto = Auszahlung = Einlagenrückgewähr und keine Steuer.
            if (creditable is MissingValue.UNKNOWN and currency == "EUR" and gross_ev and repayment_evs
                    and gross == amount == repayment and tax_total == 0
                    and "Darstellung der steuerlichen Berechnungsgrundlagen" in text
                    and not FOREIGN_TAX_REFERENCE.search(text)):
                creditable = Decimal("0")
                creditable_evs = tuple(dict.fromkeys((gross_ev, settle_ev, *repayment_evs)))
            rates = list(DIVIDEND_FX.finditer(text))
            if len(rates) == 1 and money(rates[0].group(2)) > 0:
                fx_ev = ev("exchange_rate", rates[0].group(0))[0]
                exchange_rates = (ExchangeRate(stable_id("exchange-rate", event_id), event_id, money(rates[0].group(2)), "EUR",
                                               rates[0].group(1), evidence_ids=(fx_ev,)),)
        taxes = (
            (
                TaxEvent(
                    stable_id("tax", event_id),
                    event_id,
                    "WITHHOLDING_TAX" if handler == "dividende" else "ADVANCE_TAX",
                    tuple(components),
                    taxable_basis=taxable_basis,
                    cash_movement_id=cash_id,
                    evidence_ids=tuple(dict.fromkeys(x for x in (*tax_evs, basis_ev, gross_ev) if x)) or (settle_ev,),
                    depot_id=depot_id,
                    isin=isin,
                    tax_year=tax_year,
                    tax_year_evidence_ids=(payday_ev,) if payday_ev else (),
                    gross_income=gross,
                    accrual_date=accrual,
                    accrual_date_evidence_ids=(payday_ev,) if payday_ev else (),
                    # Kein Buchungstag im Beleg (Zahlung nur erwartet); die Valuta bleibt Valuta.
                    booking_date=MissingValue.UNKNOWN,
                    value_date=when,
                    bank_id="baader",
                    currency=currency,
                    actually_withheld_tax=tax_total if components or handler == "vorabpauschale" else MissingValue.UNKNOWN,
                    advance_before_partial_exemption=advance_base,
                    assessment_basis=assessment_basis,
                    assessment_basis_evidence_ids=basis_evs,
                    taxable_amount=taxable_amount,
                    taxable_amount_evidence_ids=basis_evs,
                    creditable_foreign_tax=creditable,
                    creditable_foreign_tax_evidence_ids=creditable_evs,
                    fund_type=next(iter(fund_types)) if len(fund_types) == 1 else MissingValue.UNKNOWN,
                    fund_type_evidence_ids=fund_evs if len(fund_types) == 1 else (),
                    advance_rows=tuple(printed_rows),
                    capital_repayment=repayment,
                    capital_repayment_evidence_ids=repayment_evs,
                ),
            )
            if components or handler == "vorabpauschale" or gross_ev or basis_ev or creditable_evs or repayment_evs
            else ()
        )
        return FinancialEvent(
            event_id,
            document.document_id,
            "REVERSAL" if reversal else "DIVIDEND" if handler == "dividende" else "ADVANCE_TAX",
            when,
            cash_movements=(cash,),
            tax_events=taxes,
            reversal_details=reversal_details,
            exchange_rates=exchange_rates,
            order_reference=order_match.group(1) if order_match else MissingValue.UNKNOWN,
            order_reference_evidence_ids=(order_ev,) if order_ev else (),
            evidence_ids=tuple(dict.fromkeys(x for x in (sec_ev, settle_ev, ref_ev, basis_ev, payday_ev, gross_ev, *tax_evs, *creditable_evs,
                                                         *repayment_evs, *(i for r in printed_rows for i in r.evidence_ids)) if x)),
            security_name=name,
            security_wkn=wkn,
            security_isin=isin,
            security_identity_evidence_ids=(sec_ev,),
            bank_reference=reference,
            bank_reference_status="RECOGNIZED",
            bank_reference_evidence_ids=(ref_ev,),
        )

    def _trade(self, document, depot_id, ev):
        text = document.text
        if re.search(r"\bStorno\b|\bStornierung\b", text, re.I):
            raise ValueError("Baader-Stornobeleg muss mit der ursprünglichen Abrechnung abgeglichen werden")
        side_match = required(r"Wertpapierabrechnung:\s*(Kauf|Verkauf)\b", text, "Geschäftsart")
        side = "BUY" if side_match.group(1) == "Kauf" else "SELL"
        referenced = required(REF, text, "Referenznummer")
        reference = referenced.group(1)
        isin = required(r"ISIN:\s*([A-Z0-9]{12})", text, "ISIN").group(1)
        if not valid_isin(isin):
            raise ValueError("Ungültige ISIN in der Baader-Abrechnung")
        wkn_match = required(r"WKN:\s*(\w{6})", text, "WKN")
        nominal = required(r"^\s*STK\s+(" + NUM + r")\s+(.+?)\s+([A-Z]{3})\s+(" + NUM + r")\s*$", text, "Nominale")
        quantity, price = money(nominal.group(1)), money(nominal.group(4))
        if quantity <= 0:
            raise ValueError("Ungültige Stückzahl in der Baader-Abrechnung")
        execution = required(r"Details zur Ausführung:([\s\S]*?)Verwahrart:", text, "Ausführung").group(1)
        dates = set(re.findall(DAY, execution))
        if len(dates) != 1:
            raise ValueError("Kein eindeutiger Baader-Handelstag")
        traded = date(next(iter(dates)))
        settled = required(r"(?:Zu (Lasten|Gunsten) Konto\s+(\d+)|Total)\s+Valuta:\s*(" + DAY + r")\s+([A-Z]{3})\s+(" + NUM + r")", text, "Abrechnungsbetrag")
        direction, account, valued, currency, total = settled.group(1), settled.group(2), date(settled.group(3)), settled.group(4), money(settled.group(5))
        if direction is None and total != 0:
            raise ValueError("Baader-Abrechnung ohne Belastungs- oder Gutschriftrichtung")
        if direction and (side == "BUY") != (direction == "Lasten"):
            raise ValueError("Baader-Geschäftsart widerspricht Belastung oder Gutschrift")
        if nominal.group(3) != currency:
            raise ValueError("Baader-Kurs- und Abrechnungswährung weichen ab")
        gross_match = required(r"^\s*Kurswert\s+" + currency + r"\s+(" + NUM + r")\s*$", text, "Kurswert")
        gross = money(gross_match.group(1))
        # 4.69: seit November 2026 ohne Zusatz „Finanzen.net“ gedruckt
        fee_matches = list(re.finditer(r"(?m)^\s*Mindermengenzuschlag(?: Finanzen\.net)?\s+" + currency + r"\s+(" + NUM + r")", text))
        fees = sum((money(x.group(1)) for x in fee_matches), Decimal())
        tax_matches = [
            (kind, match)
            for kind, label in (("CAPITAL_GAINS_TAX", "Kapitalertragsteuer"), ("SOLIDARITY_SURCHARGE", "Solidaritätszuschlag"), ("CHURCH_TAX", "Kirchensteuer"))
            for match in [re.search(r"(?m)^[ \t]*" + label + r"[ \t]+" + currency + r"[ \t]+(" + NUM + r")[ \t]*-?[ \t]*$", text)]
            if match
        ]
        tax_total = sum((money(x.group(1)) for _, x in tax_matches), Decimal())
        if abs(gross - quantity * price) > Decimal("0.02"):
            raise ValueError("Baader-Stückzahl und Kurs passen nicht zum Kurswert")
        if gross + (fees + tax_total) * (1 if side == "BUY" else -1) != total:
            raise ValueError("Baader-Kurswert, Gebühren und Steuern passen nicht zum Abrechnungsbetrag")
        row_ev, _ = ev("trade", nominal.group(0).strip())
        gross_ev, _ = ev("gross", gross_match.group(0).strip())
        ref_ev, _ = ev("reference", referenced.group(0))
        settle_ev, _ = ev("settlement", settled.group(0))
        fee_evs = tuple(ev("fee", x.group(0).strip())[0] for x in fee_matches)
        tax_evs = tuple(ev("tax", x.group(0).strip())[0] for _, x in tax_matches)
        # Auch eine Verlustabrechnung ohne Steuerabzug kann eine Bemessungsgrundlage ausweisen.
        assessment_basis, taxable_amount, basis_evs, taxable_basis, basis_ev = (
            tax_bases(text, ev) if tax_matches or side == "SELL" else (MissingValue.UNKNOWN, MissingValue.UNKNOWN, (), None, None))
        # Bei einer vollständigen Verkaufsabrechnung ohne Quellensteuerbezug schließt die exakte Abrechnung
        # (Kurswert − Gebühren − Steuern = Auszahlung) auch einen neu entstandenen Quellensteuerbetrag aus.
        creditable, creditable_evs = MissingValue.UNKNOWN, ()
        if (side == "SELL" and currency == "EUR" and basis_ev
                and "Darstellung der steuerlichen Berechnungsgrundlagen" in text
                and not FOREIGN_TAX_REFERENCE.search(text)):
            creditable = Decimal("0")
            creditable_evs = tuple(dict.fromkeys((gross_ev, settle_ev, *fee_evs, *tax_evs, *basis_evs)))
        event_id = stable_id("event", "baader-trade", DEPOT.search(text).group(1), reference)
        cash_id = stable_id("cash", event_id)
        cash = CashMovement(
            cash_id,
            event_id,
            -total if side == "BUY" else total,
            currency,
            CashStatus.EXPECTED,
            account_ref="Baader Konto " + account if account else "",
            evidence_ids=(settle_ev,),
            status_evidence_ids=(settle_ev,),
            value_date=valued,
            value_date_evidence_ids=(settle_ev,),
            movement_type=CashMovementType.SECURITY_BUY if side == "BUY" else CashMovementType.SECURITY_SELL,
        )
        security = SecurityMovement(stable_id("security", event_id), event_id, isin, quantity if side == "BUY" else -quantity, (row_ev,), depot_id)
        trade = SecurityTrade(
            stable_id("trade", event_id),
            event_id,
            side,
            security_name=nominal.group(2).strip(),
            isin=isin,
            quantity=quantity,
            trade_date=traded,
            value_date=valued,
            price=price,
            price_currency=nominal.group(3),
            market_value=gross,
            gross_amount=gross,
            settlement_amount=total,
            settlement_currency=currency,
            depot_id=depot_id,
            evidence_ids=(row_ev, gross_ev, settle_ev),
        )
        fee_events = (
            (
                FeeEvent(
                    stable_id("fee", event_id),
                    "trading",
                    "minimum_quantity_surcharge",
                    fees,
                    currency,
                    traded,
                    FeeEffect.INCLUDED_IN_SETTLEMENT,
                    document.document_id,
                    "baader",
                    depot_id=depot_id,
                    transaction_id=event_id,
                    cash_movement_id=cash_id,
                    evidence_ids=fee_evs,
                ),
            )
            if fees
            else ()
        )
        tax_events = (
            (
                TaxEvent(
                    stable_id("tax", event_id),
                    event_id,
                    "TRADE_TAX" if tax_matches else "INCOME_TAX_STATUS",
                    tuple(TaxComponent(kind, money(x.group(1)), currency) for kind, x in tax_matches),
                    taxable_basis=taxable_basis,
                    cash_movement_id=cash_id,
                    evidence_ids=tuple(dict.fromkeys((*tax_evs, *((basis_ev,) if basis_ev else ())))),
                    depot_id=depot_id,
                    isin=isin,
                    tax_year=traded.year,
                    booking_date=traded,
                    value_date=valued,
                    bank_id="baader",
                    currency=currency,
                    actually_withheld_tax=tax_total,
                    assessment_basis=assessment_basis,
                    assessment_basis_evidence_ids=basis_evs,
                    taxable_amount=taxable_amount,
                    taxable_amount_evidence_ids=basis_evs,
                    creditable_foreign_tax=creditable,
                    creditable_foreign_tax_evidence_ids=creditable_evs,
                ),
            )
            if tax_matches or basis_ev
            else ()
        )
        return FinancialEvent(
            event_id,
            document.document_id,
            side,
            traded,
            cash_movements=(cash,),
            security_movements=(security,),
            tax_events=tax_events,
            fee_events=fee_events,
            trades=(trade,),
            evidence_ids=tuple(dict.fromkeys((row_ev, gross_ev, settle_ev, ref_ev, *fee_evs, *tax_evs, *((basis_ev,) if basis_ev else ())))),
            security_name=nominal.group(2).strip(),
            security_wkn=wkn_match.group(1),
            security_isin=isin,
            security_identity_evidence_ids=(row_ev,),
            bank_reference=reference,
            bank_reference_status="RECOGNIZED",
            bank_reference_evidence_ids=(ref_ev,),
        )

    def _annual_statement(self, document, detection):
        """B6: Summennachweis der Erträgnisaufstellung als Jahressummen der Bank. Nur ein volles Kalenderjahr; jede Zeile mit
        Fundstelle; eine unbekannte Zeile wird als Hinweis gemeldet und nicht übernommen. Keine Summen, keine Ableitung –
        auch kein Freistellungsverbrauch, wenn der Beleg keinen Sparer-Pauschbetrag nennt."""
        evidences, issues = [], []

        def ev(field, excerpt, page):
            identity = stable_id("evidence", document.document_id, page.number, field, excerpt)
            if not any(item.evidence_id == identity for item in evidences):
                evidences.append(Evidence(identity, document.document_id, page.number, field, excerpt, f"page:{page.number}",
                                          document.source_hash, self.metadata.plugin_id, detection.handler_id, self.metadata.version))
            return identity

        pages = [page for page in document.pages if SUMMARY_TITLE.search(page.text)]
        periods = {SUMMARY_TITLE.search(page.text).groups() for page in pages}
        if len(periods) != 1:
            raise ValueError("Baader-Erträgnisaufstellung: Zeitraum des Summennachweises fehlt oder ist widersprüchlich")
        start, end = (date(value) for value in periods.pop())
        if (start.month, start.day, end.month, end.day) != (1, 1, 12, 31) or start.year != end.year:
            raise ValueError("Baader-Erträgnisaufstellung: nur ein volles Kalenderjahr wird unterstützt")
        title_ev = ev("annual_period", SUMMARY_TITLE.search(pages[0].text).group(0), pages[0])
        values = {}
        for page in pages:
            section = page.text[SUMMARY_TITLE.search(page.text).start():]
            stop = section.find("Einzelnachweis")
            section = section[: stop if stop >= 0 else len(section)]
            for row in SUMMARY_ROW.finditer(section):
                label = " ".join(row.group(3).split())
                key = next((key for pattern, key in SUMMARY_LABELS if pattern.search(label)), None)
                evidence_id = ev("annual_value", row.group(0).strip(), page)
                if key is None:
                    issues.append(Issue(stable_id("issue", document.document_id, "annual-unknown", label), "BAADER_SUMMARY_UNKNOWN_LINE",
                                        IssueSeverity.WARNING, f"Unbekannte Zeile im Summennachweis nicht übernommen: {label}",
                                        evidence_id=evidence_id))
                    continue
                amount = money(row.group(1)) * (-1 if row.group(2) else 1)
                if key in values and values[key].amount != amount:
                    raise ValueError("Baader-Erträgnisaufstellung: Summenzeile mehrfach mit abweichendem Betrag")
                values.setdefault(key, AnnualTaxValue(key, amount, label, int(row.group(4)) if row.group(4) else MissingValue.UNKNOWN,
                                                      (evidence_id,)))
        if not values:
            raise ValueError("Baader-Erträgnisaufstellung: Summennachweis ohne lesbare Zeile")
        depots = {match.group(1).replace("-", "") for match in re.finditer(r"Depotnummer:\s*(\d+-\d+)", document.text)}
        statement = AnnualTaxStatement(
            stable_id("annual-tax", "baader", document.document_id, start.year), document.document_id, "baader", start.year, start, end,
            tuple(values.values()), depots.pop() if len(depots) == 1 else MissingValue.UNKNOWN, "EUR", (title_ev,))
        return ParsedDocument(
            stable_id("result", document.document_id, self.metadata.version), document.document_id, self.metadata.plugin_id,
            self.metadata.version, detection.handler_id, evidence=tuple(evidences), annual_tax_statements=(statement,),
            issues=tuple(issues))

    def _tax_certificate(self, document, detection):
        """Jahressteuerbescheinigung (11. Dezember 2026) als Jahressummen laut Bank. Die Textlage ist blockweise:
        „Betrag / Bezeichnung / EUR / Zeile n Anlage KAP“. Ein Block wird nur übernommen, wenn er genau einen Betrag und
        genau eine bekannte Bezeichnung enthält; sonst Hinweis. Depot: nur die Stamm-Nr. des Kunden (keine Depotnummer)."""
        evidences, issues, values = [], [], {}

        def ev(field, excerpt, page):
            identity = stable_id("evidence", document.document_id, page.number, field, excerpt)
            if not any(item.evidence_id == identity for item in evidences):
                evidences.append(Evidence(identity, document.document_id, page.number, field, excerpt, f"page:{page.number}",
                                          document.source_hash, self.metadata.plugin_id, detection.handler_id, self.metadata.version))
            return identity

        page = next(page for page in document.pages if CERTIFICATE_YEAR.search(page.text))
        header = CERTIFICATE_YEAR.search(page.text)
        year = int(header.group(1))
        header_ev = ev("tax_year", header.group(0), page)
        start = header.end()
        for close in CERTIFICATE_ROW_END.finditer(page.text, header.end()):
            block = page.text[start:close.end()]
            start = close.end()
            amounts = CERTIFICATE_AMOUNT.findall(block)
            keys = [key for key, pattern in CERTIFICATE_LABELS if pattern.search(block)]
            excerpt = block.strip()
            evidence_id = ev("annual_value", excerpt, page)
            if len(amounts) != 1 or len(keys) != 1 or keys[0] in values:
                issues.append(Issue(stable_id("issue", document.document_id, "certificate-row", close.group(1), excerpt),
                                    "BAADER_STEUERBESCHEINIGUNG_ZEILE", IssueSeverity.WARNING,
                                    f"Zeile {close.group(1)} der Steuerbescheinigung nicht eindeutig zuzuordnen; nicht übernommen.",
                                    evidence_id=evidence_id, nature=IssueNature.MISSING_INFORMATION))
                continue
            label = next(text for key, text in CERTIFICATE_LABEL_TEXT if key == keys[0])
            amount = money(amounts[0].lstrip("-")) * (-1 if amounts[0].startswith("-") else 1)
            values[keys[0]] = AnnualTaxValue(keys[0], amount, label, int(close.group(1)), (evidence_id,))
        customers = {match.group(1) for match in CERTIFICATE_CUSTOMER.finditer(document.text)}
        first = CERTIFICATE_CUSTOMER.search(document.text)
        customer_evs = ((ev("customer_number", first.group(0), next(p for p in document.pages if first.group(0) in p.text)),)
                        if first and len(customers) == 1 else ())
        statements = ()
        if values:
            statements = (AnnualTaxStatement(
                stable_id("annual-tax", "baader-certificate", document.document_id, year), document.document_id, "baader", year,
                datetime(year, 1, 1).date(), datetime(year, 12, 31).date(), tuple(values.values()), MissingValue.UNKNOWN, "EUR",
                (header_ev, *customer_evs), customers.pop() if len(customers) == 1 else MissingValue.UNKNOWN),)
        return ParsedDocument(
            stable_id("result", document.document_id, self.metadata.version), document.document_id, self.metadata.plugin_id,
            self.metadata.version, detection.handler_id, evidence=tuple(evidences), annual_tax_statements=statements,
            issues=tuple(issues))

    def _crypto_trade(self, document, detection):
        """4.70: Kaufabrechnung eines Kryptowerts. Gedruckte Werte bleiben unverändert; geprüft wird Stück × Kurs ≈ Kurswert
        und Kurswert + Entgelte = Belastung. Ohne Depotnummer: der Kern ordnet den Bestand dem Kryptokonto zu, das zum
        belasteten Verrechnungskonto gehört. Geld ist erwartet; gebucht wird es über den Kontoauszug („Krypto Kauf“)."""
        text = document.text
        if re.search(r"\bStorno\b|\bStornierung\b|Verkauf\s+von\s+Kryptowerten", text, re.I):
            raise ValueError("Baader-Kryptoabrechnung: nur Käufe ohne Storno werden unterstützt")
        evidences = []

        def ev(field, excerpt):
            source = next((p for p in document.pages if excerpt in p.text), None)
            if not source:
                raise ValueError(f"Baader-Evidence fehlt auf der Originalseite: {field}")
            identity = stable_id("evidence", document.document_id, source.number, field, excerpt)
            if not any(item.evidence_id == identity for item in evidences):
                evidences.append(Evidence(identity, document.document_id, source.number, field, excerpt, f"page:{source.number}",
                                          document.source_hash, self.metadata.plugin_id, detection.handler_id,
                                          self.metadata.version))
            return identity

        referenced = required(CRYPTO_REFERENCE, text, "Vorgangsnummer")
        reference = re.sub(r"\s+", " ", referenced.group(1))
        ticker_match = required(r"Kennung:\s*([A-Z0-9]{2,12})\b", text, "Kennung")
        row = required(CRYPTO_ROW, text, "Nominale")
        quantity, name, price_currency, price = money(row.group(1)), row.group(2).strip(), row.group(3), money(row.group(4))
        if quantity <= 0 or price <= 0:
            raise ValueError("Ungültige Stückzahl oder ungültiger Kurs in der Baader-Kryptoabrechnung")
        execution = required(CRYPTO_EXECUTION, text, "Ausführung")
        if money(execution.group(1)) != quantity or money(execution.group(3)) != price:
            raise ValueError("Baader-Kryptoabrechnung: Ausführungszeile widerspricht der Nominale")
        traded = date(execution.group(4))
        settled = required(r"Zu Lasten Konto\s+(\d+)\s+Valuta:\s*(" + DAY + r")\s+([A-Z]{3})\s+(" + NUM + r")", text, "Abrechnungsbetrag")
        account, valued, currency, total = settled.group(1), date(settled.group(2)), settled.group(3), money(settled.group(4))
        if price_currency != currency:
            raise ValueError("Baader-Kryptoabrechnung: Kurs- und Abrechnungswährung weichen ab")
        gross_match = required(r"(?m)^\s*Kurswert\s+" + currency + r"\s+(" + NUM + r")\s*$", text, "Kurswert")
        gross = money(gross_match.group(1))
        if abs(gross - quantity * price) > Decimal("0.01"):
            raise ValueError("Baader-Kryptoabrechnung: Stückzahl und Kurs passen nicht zum Kurswert")
        if re.search(r"(?m)^\s*(?:Provision|Entgelt|Mindermengenzuschlag|Kapitalertragsteuer|Spread)\b", text):
            raise ValueError("Baader-Kryptoabrechnung mit Entgelt oder Steuer ist noch nicht unterstützt")
        if gross != total:
            raise ValueError("Baader-Kryptoabrechnung: Kurswert passt nicht zum Abrechnungsbetrag")
        row_ev, gross_ev = ev("trade", row.group(0).strip()), ev("gross", gross_match.group(0).strip())
        ticker_ev, ref_ev = ev("security_ticker", ticker_match.group(0)), ev("reference", referenced.group(0))
        settle_ev, exec_ev = ev("settlement", settled.group(0)), ev("execution", execution.group(0).strip())
        ticker = ticker_match.group(1)
        event_id = stable_id("event", "baader-crypto", account, reference)
        cash_id = stable_id("cash", event_id)
        cash = CashMovement(cash_id, event_id, -total, currency, CashStatus.EXPECTED, account_ref="Baader Konto " + account,
                            evidence_ids=(settle_ev,), status_evidence_ids=(settle_ev,), value_date=valued,
                            value_date_evidence_ids=(settle_ev,), movement_type=CashMovementType.SECURITY_BUY)
        security = SecurityMovement(stable_id("security", event_id), event_id, ticker, quantity, (row_ev, ticker_ev))
        trade = SecurityTrade(stable_id("trade", event_id), event_id, "BUY", security_name=name, quantity=quantity,
                              trade_date=traded, execution_date=traded, value_date=valued, price=price,
                              price_currency=price_currency, market_value=gross, gross_amount=gross, settlement_amount=total,
                              settlement_currency=currency, evidence_ids=(row_ev, gross_ev, settle_ev, exec_ev))
        event = FinancialEvent(
            event_id, document.document_id, "BUY", traded, cash_movements=(cash,), security_movements=(security,),
            trades=(trade,), evidence_ids=(row_ev, gross_ev, settle_ev, ref_ev, ticker_ev, exec_ev), security_name=name,
            security_identity_evidence_ids=(row_ev, ticker_ev), bank_reference=reference, bank_reference_status="RECOGNIZED",
            bank_reference_evidence_ids=(ref_ev,), security_ticker=ticker)
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version), document.document_id,
                              self.metadata.plugin_id, self.metadata.version, detection.handler_id, events=(event,),
                              evidence=tuple(evidences))

    def _statement(self, document, detection):
        """4.60: Kontoauszug des Baader-Verrechnungskontos – jede Buchung ist eine tatsächliche Kontobewegung (ACTUAL).

        Belastungen tragen ein eigenes „-“ hinter dem Betrag, Gutschriften nicht. Anfangs- und Endsaldo laut Beleg; den
        Saldoabgleich prüft der gemeinsame Kern (BALANCE_MISMATCH)."""
        handler, evidence = detection.handler_id, []

        def ev(field, excerpt, page):
            identity = stable_id("evidence", document.document_id, page, field, excerpt)
            if not any(item.evidence_id == identity for item in evidence):
                evidence.append(Evidence(identity, document.document_id, page, field, excerpt, f"page:{page}", document.source_hash,
                                         self.metadata.plugin_id, handler, self.metadata.version))
            return identity

        def first(pattern, label):
            for page in document.pages:
                found = re.search(pattern, page.text, re.M)
                if found:
                    return found, page.number
            raise ValueError(f"Baader-Kontoauszug: {label} fehlt")

        title, title_page = first(STATEMENT_TITLE.pattern, "Titel")
        currency = title.group(2)
        number_match, number_page = first(r"Konto-Nr\.:\s*(\d+)", "Kontonummer")
        iban_match, iban_page = first(r"IBAN:\s*(DE\d{2}(?: ?\d{4}){4} ?\d{2})", "IBAN")
        iban = re.sub(r"\s", "", iban_match.group(1))
        account_id = stable_id("account", "baader", iban)
        title_ev = ev("account", title.group(0).strip(), title_page)
        account = Account(
            account_id,
            bank_name=FieldValue.manual("Baader Bank"),
            account_name=FieldValue.from_pdf(f"{currency}-Konto", title_page, title_ev),
            account_type=FieldValue.manual(AccountType.OTHER),
            account_number=FieldValue.from_pdf(number_match.group(1), number_page, ev("account_number", number_match.group(0), number_page)),
            iban=FieldValue.from_pdf(iban, iban_page, ev("iban", iban_match.group(0), iban_page)),
            currency=FieldValue.from_pdf(currency, title_page, title_ev),
            functions=(FieldValue.manual(AccountFunction.SETTLEMENT),),
        )
        events, balances = [], []
        opening = closing = None
        opening_date_derived = False
        for page in document.pages:
            raw = page.text.split("\n")
            # Normalform: (Angabe, Quellzeile); eine Buchungszeile wird in Buchungstag, Valuta, Erläuterung, Betrag, [-], Rest zerlegt.
            tokens = []
            for line_no, line in enumerate(raw):
                stripped = line.strip()
                if not stripped:
                    continue
                row = STATEMENT_ROW.match(stripped)
                if row:
                    parts = [row.group(1), row.group(3), row.group(2), row.group(4)] + (["-"] if row.group(5) else []) + ([row.group(6)] if row.group(6) else [])
                    tokens += [(part, line_no) for part in parts]
                else:
                    tokens.append((stripped, line_no))
            values = [value for value, _line in tokens]

            def excerpt(start, end, raw=raw, tokens=tokens):
                return "\n".join(raw[tokens[start][1] : tokens[end][1] + 1]).strip()

            for index, value in enumerate(values):
                found = STATEMENT_BALANCE.match(value)
                undated_opening = (
                    handler == "periodenkontoauszug" and page.number == 1 and opening is None and not events
                    and value == f"Kontostand in {currency} am"
                    and len(values[index + 1:index + 3]) == 2
                    and all(re.fullmatch(DAY, day) for day in values[index + 1:index + 3])
                )
                if not undated_opening and (not found or found.group(1) != currency):
                    continue
                if found and found.group(3):
                    amount = money(found.group(3)) * (-1 if found.group(4) else 1)
                    source = (index, index)
                elif opening is None and not events:
                    # Erste Textlage: der Anfangssaldo steht im Tabellenkopf hinter „Gutschrift“, vor der Kontostandszeile.
                    heads = [n for n in range(index) if values[n] == "Gutschrift" or values[n].endswith(" Gutschrift")]
                    candidates = [n for n in range(heads[-1] + 1, index) if re.fullmatch(STATEMENT_AMOUNT, values[n])] if heads else []
                    if len(candidates) != 1:
                        raise ValueError("Baader-Kontoauszug: Anfangssaldo nicht eindeutig")
                    at = candidates[0]
                    amount = money(values[at]) * (-1 if values[at + 1] == "-" else 1)
                    source = (at, index)
                else:
                    if index + 1 >= len(values) or not re.fullmatch(STATEMENT_AMOUNT, values[index + 1]):
                        raise ValueError("Baader-Kontoauszug: Betrag zum Kontostand fehlt")
                    amount = money(values[index + 1]) * (-1 if index + 2 < len(values) and values[index + 2] == "-" else 1)
                    source = (index, index + 1)
                if undated_opening:
                    # Der erste Auszug kann den gedruckten Nullsaldo ohne Datum nennen.
                    # Der Index braucht den Stand vor der ersten Buchung. Das Datum ist abgeleitet.
                    if amount != 0:
                        raise ValueError("Baader-Kontoauszug: Datum des Anfangssaldos fehlt")
                    as_of = date(values[index + 1]) - timedelta(days=1)
                    opening_date_derived = True
                    source = (source[0], index + 2)
                else:
                    as_of = date(found.group(2))
                if opening is None and not events:
                    opening = (as_of, amount, ev("opening_balance", excerpt(*source), page.number), page.number)
                else:
                    closing = (as_of, amount, ev("closing_balance", excerpt(*source), page.number), page.number)
            index = 0
            while index < len(values) - 1:
                if not (re.fullmatch(DAY, values[index]) and re.fullmatch(DAY, values[index + 1])):
                    index += 1
                    continue
                cursor = index + 2
                while (cursor < len(values) and not STATEMENT_STOP.match(values[cursor])
                       and not (re.fullmatch(DAY, values[cursor]) and cursor + 1 < len(values) and re.fullmatch(DAY, values[cursor + 1]))):
                    cursor += 1
                block = values[index + 2 : cursor]
                position = next((n for n, value in enumerate(block[:2]) if re.fullmatch(STATEMENT_AMOUNT, value)), None)
                if position is None or len(block) < 2:
                    raise ValueError("Baader-Kontoauszug: Buchung ohne Betrag an erwarteter Stelle")
                debit = position + 1 < len(block) and block[position + 1] == "-"
                label = block[1] if position == 0 else block[0]
                amount = money(block[position]) * (-1 if debit else 1)
                skip = {position, 1 - position} | ({position + 1} if debit else set())
                purpose = " ".join([label] + [value for n, value in enumerate(block) if n not in skip])
                booked, valued = date(values[index]), date(values[index + 1])
                row_ev = ev("booking", excerpt(index, cursor - 1), page.number)
                movement_type = CashMovementType.OTHER
                for pattern, kind, credit in STATEMENT_TYPES:
                    if pattern.match(label):
                        if kind is None:  # Steuerausgleich: Richtung aus dem Vorzeichen
                            movement_type = CashMovementType.TAX_REFUND if amount > 0 else CashMovementType.TAX_DEBIT
                        elif credit is None or credit == (amount > 0):
                            movement_type = kind
                        break
                security = re.search(r"\bISIN ([A-Z]{2}[A-Z0-9]{9}\d)\b", purpose)
                isin = security.group(1) if security and valid_isin(security.group(1)) else None
                order = re.search(r"Vorgangs-Nr\.:\s*(?:[A-Z]+ )?0*(\d+)", purpose)
                event_id = stable_id("event", "baader-konto", account_id, document.document_id, page.number, index, amount)
                trades = ()
                crypto = STATEMENT_CRYPTO_BUY.match(purpose) if label == "Krypto Kauf" and debit else None
                if crypto:
                    # 4.71: Stück und Kurs laut Buchungstext als gedruckte Kaufangabe (Kursabrechnung ist teils reines Bild).
                    # Nur wenn Stück × Kurs zur Belastung passt (±0,01) und Kurswährung = Kontowährung; sonst bleibt die
                    # Zeile eine reine Geldbuchung. Kein Kürzel im Auszug: nur der gedruckte Name.
                    quantity, price = money(crypto.group(3)), money(crypto.group(5))
                    if (quantity > 0 and price > 0 and crypto.group(4) == currency
                            and abs(quantity * price + amount) <= Decimal("0.01")):
                        trades = (SecurityTrade(
                            stable_id("trade", event_id), event_id, "BUY", security_name=crypto.group(2).strip(),
                            quantity=quantity, price=price, price_currency=currency, settlement_amount=-amount,
                            settlement_currency=currency, account_id=account_id, evidence_ids=(row_ev,),
                            booking_date=booked, booking_date_evidence_ids=(row_ev,)),)
                movement = CashMovement(stable_id("cash", event_id), event_id, amount, currency, CashStatus.ACTUAL, account_id=account_id,
                                        evidence_ids=(row_ev,), movement_type=movement_type, status_evidence_ids=(row_ev,),
                                        booking_date=booked, booking_date_evidence_ids=(row_ev,),
                                        value_date=valued, value_date_evidence_ids=(row_ev,))
                if detection.handler_id == "periodenkontoauszug" and label == "Kauf" and debit and isin:
                    quantities = STATEMENT_SHARE_QUANTITY.findall(purpose)
                    if len(quantities) == 1 and len(re.findall(r"(?<!\S)STK(?=\s|$)", purpose)) == 1:
                        quantity = money(quantities[0])
                        if quantity > 0:
                            name = purpose[len(label):security.start()].strip()
                            trades = (SecurityTrade(stable_id("trade", event_id), event_id, "BUY",
                                                    security_name=name or MissingValue.UNKNOWN,
                                                    isin=isin, quantity=quantity, evidence_ids=(row_ev,)),)
                events.append(FinancialEvent(
                    event_id, document.document_id, "CASH_BOOKING", booked, (movement,), evidence_ids=(row_ev,),
                    security_isin=isin or MissingValue.UNKNOWN, security_identity_evidence_ids=(row_ev,) if isin else (),
                    bank_reference=order.group(1) if order else MissingValue.UNKNOWN,
                    bank_reference_status="RECOGNIZED" if order else "MISSING",
                    bank_reference_evidence_ids=(row_ev,) if order else (),
                    purpose=purpose, purpose_evidence_ids=(row_ev,), event_date_type="booking_date", event_date_evidence_ids=(row_ev,),
                    value_date=valued, value_date_evidence_ids=(row_ev,), trades=trades,
                ))
                index = cursor
        if opening is None or closing is None:
            raise ValueError("Baader-Kontoauszug: Anfangs- oder Endsaldo fehlt")
        for kind, (as_of, amount, balance_ev, page_number) in (("opening", opening), ("closing", closing)):
            balance_date = (FieldValue(as_of, ValueSource.DERIVED, evidence_ids=(balance_ev,))
                            if kind == "opening" and opening_date_derived else FieldValue.from_pdf(as_of, page_number, balance_ev))
            balances.append(AccountBalance(
                stable_id("balance", account_id, document.document_id, kind), account_id,
                balance_date, FieldValue.from_pdf(amount, page_number, balance_ev),
                FieldValue.from_pdf(currency, page_number, balance_ev), FieldValue.manual(kind)))
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version), document.document_id, self.metadata.plugin_id,
                              self.metadata.version, handler, events=tuple(events), evidence=tuple(evidence),
                              accounts=(account,), account_balances=tuple(balances))

    def _capital_action(self, document, depot_id, ev):
        """4.61: Buchungsanzeige zu einer Kapitalmaßnahme.

        - „Split“: Ausbuchung a Stück und Einbuchung b Stück desselben Wertpapiers im Verhältnis x:y (Bestand × y ÷ x =
          Einbuchung). Gebucht wird der Zugang b − a als ``STOCK_SPLIT`` mit ``ratio_held``=x und ``ratio_received``=y − x
          (zusätzliche Stücke je x, wie bei ING); beide Stückzahlen müssen zum Verhältnis passen.
        - „Kapitalveränderung Bonusaktien“: Einbuchung zusätzlicher Stücke im Verhältnis x:y auf den Bestand → ``STOCK_SPLIT``.
        - „Neuabrechnung mit Anschaffungskosten“ und „Anpassung steuerlicher Anschaffungskosten“ (auch Storno): nur die
          steuerlichen Anschaffungskosten einer bereits gebuchten Einbuchung → ``CORPORATE_ACTION_NOTICE`` ohne Stücke.
        Der Text dieser Belege hat teils keine Wortabstände; die Muster lassen Leerraum daher optional zu."""
        text = document.text
        title = required(ACTION_TITLE, text, "Titel der Buchungsanzeige")
        word = re.sub(r"\s+", "", title.group(1))
        storno = bool(title.group(2))
        referenced = required(REF, text, "Referenznummer")
        reference = referenced.group(1)
        ref_ev, _ = ev("reference", referenced.group(0))
        title_ev, _ = ev("corporate_action_type", title.group(0).strip())
        wkn_match = required(r"WKN:\s*([A-Z0-9]{6})", text, "WKN")
        wkn = wkn_match.group(1)
        isin_match = re.search(r"ISIN:\s*([A-Z]{2}[A-Z0-9]{9}\d)", text)
        isin = isin_match.group(1) if isin_match and valid_isin(isin_match.group(1)) else None
        security_ev, _ = ev("security", isin_match.group(0) if isin else wkn_match.group(0))
        name_match = re.search(r"WKN:\s*[A-Z0-9]{6}[^\n]*\n\s*STK\s+" + NUM + r"\s+([^\n]+)", text)
        common = dict(security_name=name_match.group(1).strip() if name_match else MissingValue.UNKNOWN,
                      security_wkn=wkn, security_isin=isin or MissingValue.UNKNOWN, security_identity_evidence_ids=(security_ev,),
                      bank_reference=reference, bank_reference_status="RECOGNIZED", bank_reference_evidence_ids=(ref_ev,))
        booked_in = re.search(r"Einbuchung\s*in\s*Depot\s*\d+\s*per\s*(" + DAY + r")[^\n]*\n\s*Nominale[^\n]*\n\s*STK\s+(" + NUM + r")", text)
        if word in {"NeuabrechnungmitAnschaffungskosten", "AnpassungsteuerlicherAnschaffungskosten"}:
            date_source = booked_in or required(r"Ex-Tag:\s*(" + DAY + r")", text, "Ex-Tag")
            when = date(date_source.group(1))
            date_ev, _ = ev("event_date", date_source.group(1))
            event_id = stable_id("event", "baader-action-notice", reference, wkn)
            return FinancialEvent(event_id, document.document_id, "CORPORATE_ACTION_NOTICE", when, evidence_ids=(title_ev, ref_ev, security_ev, date_ev),
                                  event_date_evidence_ids=(date_ev,), **common)
        if storno:
            raise ValueError("Baader-Storno einer Stückeinbuchung muss mit der ursprünglichen Buchungsanzeige abgeglichen werden")
        if not booked_in:
            raise ValueError("Baader-Kapitalmaßnahme: Einbuchung fehlt oder hat ein unbekanntes Format")
        ratio = required(r"Verhältnis:\s*(\d+)\s*:\s*(\d+)", text, "Verhältnis")
        held, received = Decimal(ratio.group(1)), Decimal(ratio.group(2))
        effective, incoming = date(booked_in.group(1)), money(booked_in.group(2))
        in_ev, _ = ev("corporate_action_booking", booked_in.group(0))
        ratio_ev, _ = ev("corporate_action_ratio", ratio.group(0))
        if held <= 0 or received <= 0 or incoming <= 0:
            raise ValueError("Baader-Kapitalmaßnahme: Verhältnis oder Stückzahl unzulässig")
        if word == "Split":
            booked_out = required(r"Ausbuchung\s*aus\s*Depot\s*\d+\s*per\s*(" + DAY + r")[^\n]*\n\s*Nominale[^\n]*\n\s*STK\s+(" + NUM + r")",
                                  text, "Ausbuchung")
            outgoing = money(booked_out.group(2))
            if date(booked_out.group(1)) != effective or outgoing * received / held != incoming or received <= held:
                raise ValueError("Baader-Split: Aus- und Einbuchung passen nicht zum Verhältnis")
            out_ev, _ = ev("corporate_action_booking", booked_out.group(0))
            quantity, ratio_received, quantity_evs = incoming - outgoing, received - held, (out_ev, in_ev)
        else:
            base = required(r"Nominale[^\n]*\n\s*STK\s+(" + NUM + r")", text, "Bestand")
            if money(base.group(1)) * received / held != incoming:
                raise ValueError("Baader-Bonusaktien: Einbuchung passt nicht zu Bestand und Verhältnis")
            base_ev, _ = ev("corporate_action_holding", base.group(0))
            quantity, ratio_received, quantity_evs = incoming, received, (base_ev, in_ev)
        details = CorporateActionDetails(
            CorporateActionType.STOCK_SPLIT, (title_ev,), ratio_held=held, ratio_received=ratio_received, ratio_evidence_ids=(ratio_ev,),
            record_date=effective, record_date_evidence_ids=(in_ev,))
        event_id = stable_id("event", "baader-action", reference, wkn)
        movement = SecurityMovement(stable_id("security", event_id), event_id, isin or wkn, quantity, quantity_evs, depot_id)
        return FinancialEvent(event_id, document.document_id, "STOCK_SPLIT", effective, security_movements=(movement,),
                              evidence_ids=(title_ev, ref_ev, ratio_ev, *quantity_evs), corporate_action_details=details, **common)

    def _tax_adjustment(self, document, detection):
        """4.55: Baader-Steuerausgleichsrechnung – Verrechnungstöpfe und bezahlte Steuern (vorher, Anpassung, nachher)
        sowie Erstattung bzw. Nachbelastung je Steuerart. Je Zeile muss vorher + Anpassung = nachher gelten; die
        Erstattungen je Steuerart ergeben den ausgewiesenen Betrag. Ein Minus steht als eigene Angabe hinter dem Betrag."""
        handler, evidence = detection.handler_id, []
        text = document.text

        def ev(field, excerpt):
            source = next((page for page in document.pages if excerpt in page.text), None)
            if source is None:
                raise ValueError(f"Baader-Evidence fehlt auf der Originalseite: {field}")
            identity = stable_id("evidence", document.document_id, source.number, field, excerpt)
            if not any(item.evidence_id == identity for item in evidence):
                evidence.append(Evidence(identity, document.document_id, source.number, field, excerpt, f"page:{source.number}",
                                         document.source_hash, self.metadata.plugin_id, handler, self.metadata.version))
            return identity

        lines = [line.strip() for line in text.splitlines() if line.strip()]
        amount = re.compile(r"^-?\d{1,3}(?:\.\d{3})*,\d{2}-?$")

        def signed(index):
            """Betrag ab Zeile ``index`` (mit Minus in derselben oder der Folgezeile) und nächste Zeilennummer."""
            value = lines[index]
            negative = value.startswith("-") or value.endswith("-")
            nxt = index + 1
            if nxt < len(lines) and lines[nxt] == "-":
                negative, nxt = True, nxt + 1
            return money(value.strip("-")) * (-1 if negative else 1), nxt

        def triple(index):
            values = []
            cursor = index
            while len(values) < 3:
                if cursor >= len(lines) or not amount.match(lines[cursor]):
                    raise ValueError("Baader-Steuerausgleich: Zeile ohne Saldo vorher/Anpassung/nachher")
                value, cursor = signed(cursor)
                values.append(value)
            if values[0] + values[1] != values[2]:
                raise ValueError("Baader-Steuerausgleich: Saldo vorher + Anpassung ≠ Saldo nachher")
            return values

        reference = required(REF, text, "Referenznummer")
        order = re.search(r"Vorgangs-Nr\.:\s*(\d+)", text)
        dated = required(r"(?m)^\s*(" + DAY + r")\s*$", text, "Belegdatum")
        refund_line = required(r"Den Betrag in Höhe von\s+(\d{1,3}(?:\.\d{3})*,\d{2})(-)?\s+EUR\s+(erstatten|belasten) wir dem Konto\s+(\d+)",
                               text, "Erstattungsbetrag")
        refund_total = money(refund_line.group(1)) * (-1 if refund_line.group(2) or refund_line.group(3) == "belasten" else 1)
        base_evs = (ev("reference", reference.group(0)), ev("document_date", dated.group(0).strip()),
                    ev("loss_offset_refund_total", refund_line.group(0)))
        kinds = (("Kapitalertragsteuer", "CAPITAL_GAINS_TAX"), ("Solidaritätszuschlag", "SOLIDARITY_SURCHARGE"),
                 ("Kirchensteuer", "CHURCH_TAX"))
        pot_names = (("Aktienverlusttopf", LossOffsetPot.STOCK_LOSSES), ("Quellensteuertopf", LossOffsetPot.FOREIGN_TAX),
                     ("Allgemeiner Verlusttopf", LossOffsetPot.OTHER_LOSSES), ("Verlusttopf allgemein", LossOffsetPot.OTHER_LOSSES))

        def index_of(label, start=0):
            return next((n for n in range(start, len(lines)) if lines[n].startswith(label)), None)

        # Erstattung bzw. Nachbelastung je Steuerart (Abschnitt bis zur Summenzeile „Erstattung“/„Nachbelastung“).
        head = index_of("Rückerstattung bereits gezahlter") or index_of("Nachbelastung von")
        if head is None:
            raise ValueError("Baader-Steuerausgleich: Abschnitt Erstattung/Nachbelastung fehlt")
        sign = 1 if lines[head].startswith("Rückerstattung") else -1
        refunds, evs = {}, {}
        cursor = head + 1
        while cursor < len(lines) and lines[cursor] not in {"Erstattung", "Nachbelastung"}:
            kind = next((code for label, code in kinds if lines[cursor].startswith(label)), None)
            if kind and cursor + 2 < len(lines) and lines[cursor + 1] == "EUR" and amount.match(lines[cursor + 2]):
                value, nxt = signed(cursor + 2)
                refunds[kind] = refunds.get(kind, Decimal()) + sign * abs(value)
                evs.setdefault(kind, []).append(ev("loss_offset_tax", lines[cursor]))
                cursor = nxt
                continue
            cursor += 1
        if sum(refunds.values(), Decimal()) != refund_total:
            raise ValueError("Baader-Steuerausgleich: Summe der Erstattungen passt nicht zum ausgewiesenen Betrag")
        # Verrechnungstöpfe und bezahlte Steuern (vorher, Anpassung, nachher).
        pots, paid = [], {}
        pots_at, taxes_at = index_of("Verrechnungstöpfe"), index_of("Bezahlte Kapitalertragsteuer")
        if pots_at is None or taxes_at is None:
            raise ValueError("Baader-Steuerausgleich: Tabelle der Verrechnungstöpfe oder Steuern fehlt")
        for number_of_line in range(pots_at, taxes_at):
            pot = next((kind for label, kind in pot_names if lines[number_of_line].startswith(label)), None)
            if pot is not None:
                before, _adjust, after = triple(number_of_line + 1)
                pots.append(LossOffsetPotState(pot, before, after, (ev("loss_offset_pot_state", lines[number_of_line]),)))
            elif re.search(r"topf", lines[number_of_line], re.I) and lines[number_of_line] != "Verrechnungstöpfe":
                raise ValueError(f"Baader-Steuerausgleich: unbekannter Verrechnungstopf „{lines[number_of_line]}“")
        for number_of_line in range(taxes_at + 1, len(lines)):
            label = lines[number_of_line]
            kind = next((code for name, code in kinds if label.startswith(name)), None)
            if label.startswith("angerechnete QueSt"):
                before, _adjust, after = triple(number_of_line + 1)
                pots.append(LossOffsetPotState(LossOffsetPot.CREDITED_FOREIGN_TAX, before, after, (ev("loss_offset_pot_state", label),)))
            elif kind and number_of_line + 1 < len(lines) and amount.match(lines[number_of_line + 1]):
                before, _adjust, after = triple(number_of_line + 1)
                old = paid.get(kind, (Decimal(), Decimal()))
                paid[kind] = (old[0] + before, old[1] + after)
                evs.setdefault(kind, []).append(ev("loss_offset_tax", label))
        taxes = []
        for _label, kind in kinds:
            if kind not in refunds and kind not in paid:
                continue
            before, after = paid.get(kind, (MissingValue.UNKNOWN, MissingValue.UNKNOWN))
            refund = refunds.get(kind, MissingValue.UNKNOWN)
            if kind in paid and kind in refunds and before - after != refund:
                raise ValueError("Baader-Steuerausgleich: Erstattung passt nicht zu den bezahlten Steuern vorher/nachher")
            taxes.append(LossOffsetTax(kind, 0, MissingValue.UNKNOWN, before, after, refund, tuple(dict.fromkeys(evs.get(kind, ())))))
        as_of = date(dated.group(1))
        statement = LossOffsetStatement(
            stable_id("loss-offset", "baader", reference.group(1)), document.document_id, "baader", LossOffsetSource.TAX_ADJUSTMENT,
            # Der Beleg nennt kein Steuerjahr; der Ausgleich wirkt im Jahr des Belegs.
            as_of.year, as_of, reference=order.group(1) if order else reference.group(1),
            account_number=refund_line.group(4), pots=tuple(pots), taxes=tuple(taxes), refund_total=refund_total, evidence_ids=base_evs)
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version), document.document_id,
                              self.metadata.plugin_id, self.metadata.version, handler, evidence=tuple(evidence), loss_offsets=(statement,))
