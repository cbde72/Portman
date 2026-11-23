"""ING-Wertpapierbelege ohne Abhängigkeit zur Desktopanwendung."""

import csv
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
import re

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
    MissingValue,
    ParsedDocument,
    SecurityMovement,
    SecurityTrade,
    SecurityTransferDetails,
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
DIVIDEND_TAX_LINE = re.compile(
    r"(?m)^[ \t]*(KapSt|Kapitalertragsteuer|Solidaritätszuschlag|Soli|Kirchensteuer|KiSt)\b(?!-)[^\n]*?EUR[ \t]+(" + AMOUNT + r")[ \t]*$"
)
INVENTORY_TITLE = re.compile(r"(?m)^\s*(Übertrag|Umtausch|Wertpapier)\s+(Eingang|Ausgang)\s*$")
INVENTORY_ROW = re.compile(r"(?m)^[ \t]*(" + QTY + r")[ \t]+Stück[ \t]+(" + DAY + r")[ \t]+(\d{6,12})[ \t]*(\S.*?)[ \t]*$")
STATEMENT_ROW = re.compile(r"(?m)^[ \t]*(" + QTY + r")[ \t]+Stück[ \t]+(\S.*?)[ \t]+([0-9.]+,\d+)[ \t]+[A-Z]{3}[ \t]+(" + AMOUNT + r")[ \t]+EUR[ \t]*$")
STATEMENT_ISIN = re.compile(r"ISIN\s*\(WKN\):\s*([A-Z]{2}[A-Z0-9]{9}\d)\s*\(([A-Z0-9]{6})\)")
# 4.30: ING-Girokontoauszug. Buchungszeile „TT.MM.JJJJ <Art/Text> <Betrag>“, die Folgezeile ist immer die Valutazeile.
GIRO_TITLE = re.compile(r"(?m)^Girokonto Nummer (\d+)$")
GIRO_MONTH = re.compile(r"(?m)^Kontoauszug [A-ZÄÖÜ][a-zäöü]+ \d{4}$")
GIRO_ROW = re.compile(r"^(" + DAY + r") (\S.*?) (-?\d{1,3}(?:\.\d{3})*,\d{2})(\d)?$")
GIRO_VALUTA = re.compile(r"^(" + DAY + r")(?: (.*))?$")
GIRO_STOP = re.compile(
    r"^(?:Buchung Buchung / Verwendungszweck|Valuta$|Girokonto Nummer \d|Kontoauszug [A-ZÄÖÜ]|Datum " + DAY + r"$|Seite \d+ von \d+$|"
    r"Auszugsnummer \d|Eingeräumte Kontoüberziehung|Alter Saldo |Neuer Saldo |IBAN |BIC |ING-DiBa AG|\d+GKKA\d+_T$|\d[A-ZÄÖÜ])"
)
GIRO_SECURITY = re.compile(r"\bISIN ([A-Z]{2}[A-Z0-9]{9}\d)\b")
GIRO_SETTLEMENT = re.compile(r"\bWP-ABRECHNUNG (\d{10,})\b")
GIRO_TYPES = (
    (re.compile(r"^Wertpapierkauf\b"), CashMovementType.SECURITY_BUY),
    (re.compile(r"^Wertpapierverkauf\b"), CashMovementType.SECURITY_SELL),
    (re.compile(r"^Lastschrift\b"), CashMovementType.DIRECT_DEBIT),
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
CSV_HEADER_START = re.compile(r"(?m)^ISIN,Wertpapiername,St.ck/Nominale,Einheitskennzeichen,Einstandskurs,")
CSV_DEPOT = re.compile(r"(?m)^Depotnummer,(\d{6,})(?:,|$)")
CSV_TITLE = re.compile(r"^(Depot.bersicht|Depotbewertung) vom (" + DAY + r") (\d{2}:\d{2})$")
CSV_DECIMAL = re.compile(r"-?\d+(?:\.\d+)?")
CSV_UNIT = re.compile(r"St.ck")
CSV_CURRENCY = re.compile(r"[A-Z]{3}")
CSV_PRICE_TIME = re.compile(r"\d{2}:\d{2} Uhr")
CSV_PRICE_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2}) 00:00:00")
CSV_PRICE_DAY = re.compile(DAY)
REFERENCE = re.compile(
    r"(?:End-to-End-(?:Ref(?:erenz)?\.?)|Buchungsreferenz|Kundenreferenz|Mandatsreferenz|Vorgangs(?:nummer|-Nr\.)|Transaktions(?:nummer|-Nr\.)|Referenz(?:-Nr\.)?)(?=\s|:|$)\s*:?[ \t]*([^\r\n]+)",
    re.I,
)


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
        if CSV_HEADER_START.search(text) and CSV_DEPOT.search(text):
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "depotuebersicht")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "depotuebersicht", label, Decimal("0.95"),
                              "ING-Depotübersicht (CSV-Kopfzeile und Depotnummer) erkannt"),)
        if not re.search(r"ING-DiBa|ing\.de", text):
            return ()
        if GIRO_TITLE.search(text) and GIRO_MONTH.search(text) and re.search(r"(?m)^Neuer Saldo ", text):
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "girokontoauszug")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "girokontoauszug", label, Decimal("0.98"), "ING-DiBa Girokontoauszug erkannt"),)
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
        text = document.text
        if handler == "girokontoauszug":
            return self._giro(document)
        if handler == "depotuebersicht":
            return self._csv_overview(document)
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
        )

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
        if (taxable and offset and not deducted and number(taxable.group(1)) > 0
                and number(offset.group(1)) == number(taxable.group(1))):
            # 4.43 (Nutzerentscheidung 20.11.2026): voll mit dem Pauschbetrag verrechnet und kein Steuerabzug ausgewiesen
            # → KapSt und Soli sind belegt 0 (Fundstelle: Verrechnungszeile). Kirchensteuer bleibt offen (nicht genannt).
            components = components + (TaxComponent("CAPITAL_GAINS_TAX", Decimal("0"), "EUR", (offset_ev,)),
                                       TaxComponent("SOLIDARITY_SURCHARGE", Decimal("0"), "EUR", (offset_ev,)))
            tax_ev = tax_ev or offset_ev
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
        if taxes and (taxable or offset):
            # 4.43: Rückseite als Steuerdetails (Grundlage, verrechneter Freistellungsauftrag) mit eigener Fundstelle.
            taxes = (replace(taxes[0],
                             taxable_amount=number(taxable.group(1)) if taxable else MissingValue.UNKNOWN,
                             exemption_order_used=number(offset.group(1)) if offset else MissingValue.UNKNOWN,
                             exemption_order_used_evidence_ids=(offset_ev,) if offset_ev else ()),)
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
                    exemption_order_used=number(offset.group(1)) if offset else MissingValue.UNKNOWN,
                    exemption_order_used_evidence_ids=(offset_ev,) if offset_ev else (),
                    evidence_ids=tuple(x for x in (taxable_ev, offset_ev) if x),
                    depot_id=depot_id,
                    isin=isin,
                    tax_year=valued.year,
                    booking_date=valued,
                    value_date=valued,
                    bank_id="ing",
                ),
            )
        if taxes:
            # 4.46 (Nachtrag): Zufluss = Valuta der Gutschrift, damit der Freistellungsverbrauch zeitlich einzuordnen ist.
            taxes = (replace(taxes[0], accrual_date=valued, accrual_date_evidence_ids=(value_ev,) if value_ev else (),
                             tax_year=valued.year, tax_year_evidence_ids=(value_ev,) if value_ev else ()),)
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
                    or re.search(r"Vorabpauschale\s+gem\.[^\n]*?EUR\s+(" + AMOUNT + r")", text))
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
        taxes = (replace(
            taxes[0],
            taxable_amount=taxable_value,
            exemption_order_used=(-number(offset.group(1)) if offset else Decimal("0") if taxable_value == 0
                                  else MissingValue.UNKNOWN),
            exemption_order_used_evidence_ids=(offset_ev,) if offset_ev else (),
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

    def _statement(self, document, depot_id, ev):
        if any(page.extraction_method == "ocr_required" for page in document.pages):
            raise ValueError("ING-Depotauszug benötigt eingebetteten Text")
        text = document.text
        dated = re.search(r"zum\s+(" + DAY + r")\s+abgeschlossene\s+Aufstellung", text) or re.search(r"Depotauszug\s+per\s+(" + DAY + r")", text)
        if dated is None:
            raise ValueError("ING-Bestandsstichtag fehlt")
        as_of = day(dated.group(1))
        positions, running, unrecognized = [], Decimal(), []
        for page in document.pages:
            current = None
            for line in page.text.splitlines():
                row = STATEMENT_ROW.match(line)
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
                    qty, price, value = number(current.group(1)), number(current.group(3)), number(current.group(4))
                    row_ev = ev("depot_position", current.group(0).strip(), page.number)[0]
                    isin_ev = ev("position_isin", isin_match.group(0), page.number)[0]
                    pdf = lambda value: FieldValue.from_pdf(value, page.number, row_ev)
                    positions.append(
                        DepotPosition(
                            stable_id("position", depot_id, isin),
                            FieldValue.from_pdf(isin, page.number, isin_ev),
                            pdf(qty),
                            security_name=pdf(" ".join(current.group(2).split())),
                            market_value=pdf(value),
                            currency=pdf("EUR"),
                            price=pdf(price),
                            price_date=pdf(as_of),
                            security_wkn=FieldValue.from_pdf(wkn, page.number, isin_ev),
                        )
                    )
                    running += value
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
        completeness = FieldValue.unknown()
        if running == number(total.group(1)) and not unrecognized:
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

        Nur der unveränderte Exportaufbau (Titelzeile, 17 Spalten, Punkt als Dezimaltrenner) wird gelesen. Verschobene
        Spalten aus einer nachträglich in einer Tabellenkalkulation gespeicherten Datei werden nicht rekonstruiert.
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

        rows = [(line, next(csv.reader([line]), [])) for line in page.text.split("\n")]
        header_index = next(index for index, (line, _row) in enumerate(rows) if CSV_HEADER_START.match(line))
        header_line, header = rows[header_index]
        first = rows[0][1] if rows and rows[0][1] else [""]
        title = CSV_TITLE.match(first[0])
        if (title is None or any(first[1:]) or len(header) != len(CSV_COLUMNS)
                or not all(re.fullmatch(pattern, value) for pattern, value in zip(CSV_COLUMNS, header))):
            issue("ING_CSV_LAYOUT_UNBEKANNT", "Spaltenaufbau der ING-Depotübersicht weicht vom Export ab (z. B. nachträglich "
                  "in einer Tabellenkalkulation verschobene Spalten); keine Werte übernommen", ev("csv_header", header_line),
                  IssueSeverity.ERROR)
            return result()
        as_of = day(title.group(2))
        date_ev = ev("snapshot_date", title.group(0))
        depot_number = CSV_DEPOT.search(page.text).group(1)
        depot_id = stable_id("depot", "ing", depot_number)
        depot = Depot(depot_id, bank_name=FieldValue.manual("ING"),
                      depot_number=FieldValue.from_pdf(depot_number, page.number, ev("depot_number", f"Depotnummer,{depot_number}")),
                      base_currency=FieldValue.manual("EUR"), depot_type=FieldValue.manual(DepotType.WERTPAPIER))

        positions, unrecognized, totals = [], [], []
        for line, row in rows[header_index + 1:]:
            if not any(cell.strip() for cell in row):
                continue
            if len(row) == len(CSV_COLUMNS) and row[5] == "Depot-Gesamtwert" and not any(row[:5]):
                totals.append((line, row))
                continue
            fields = self._csv_position_fields(row)
            if fields is None:
                unrecognized.append(line)
                continue
            row_ev = ev("depot_position", line)

            def pdf(value, row_ev=row_ev):
                return FieldValue.from_pdf(value, page.number, row_ev)

            isin, name, quantity, purchase, purchase_currency, price, price_time, market, currency, gain, gain_currency = fields
            price_day = as_of if CSV_PRICE_TIME.fullmatch(price_time) else None
            if price_day is None and (iso := CSV_PRICE_ISO.fullmatch(price_time)):
                price_day = datetime(*(int(part) for part in iso.groups())).date()
            if price_day is None and CSV_PRICE_DAY.fullmatch(price_time):
                price_day = day(price_time)
            positions.append(DepotPosition(
                stable_id("position", depot_id, isin), pdf(isin), pdf(quantity), security_name=pdf(name),
                market_value=pdf(market), currency=pdf(currency), price=pdf(price),
                price_date=pdf(price_day) if price_day else FieldValue.unknown(),
                purchase_value=pdf(purchase), purchase_value_currency=pdf(purchase_currency),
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
                total_value = FieldValue.from_pdf(Decimal(row[12]), page.number, total_ev)
                total_currency = FieldValue.from_pdf(row[13], page.number, total_ev)
            market_sum = sum((item.market_value.value for item in positions), Decimal())
            purchase_sum = sum((item.purchase_value.value for item in positions), Decimal())
            same_currency = all(item.market_value_currency.value == row[13] for item in positions)
            purchase_ok = not row[6] or (CSV_DECIMAL.fullmatch(row[6]) and Decimal(row[6]) == purchase_sum)
            if (isinstance(total_value.value, Decimal) and market_sum == total_value.value and same_currency and purchase_ok
                    and positions and not unrecognized):
                completeness = FieldValue.from_pdf(SnapshotCompleteness.COMPLETE, page.number, total_ev)
            elif not unrecognized:
                issue("ING_CSV_SUMME_ABWEICHEND", f"Positionssumme {market_sum} {row[13]} (Einstand {purchase_sum}) stimmt nicht mit "
                      "dem Depot-Gesamtwert überein; Vollständigkeit bleibt unbekannt", total_ev)
        snapshot = DepotSnapshot(stable_id("snapshot", depot_id, as_of, document.document_id), depot_id,
                                 FieldValue.from_pdf(as_of, page.number, date_ev), tuple(positions), total_value, total_currency,
                                 completeness)
        return result((depot,), (snapshot,))

    @staticmethod
    def _csv_position_fields(row):
        """Positionszeile im Exportaufbau oder None; ohne Rekonstruktion abweichender Zeilen."""
        if len(row) != len(CSV_COLUMNS) or not valid_isin(row[0]) or not row[1].strip() or not CSV_UNIT.fullmatch(row[3]):
            return None
        if not all(CSV_DECIMAL.fullmatch(row[index]) for index in (2, 6, 8, 12, 14)):
            return None
        if not all(CSV_CURRENCY.fullmatch(row[index]) for index in (7, 9, 13, 15)) or row[9] != row[13]:
            return None
        return (row[0], " ".join(row[1].split()), Decimal(row[2]), Decimal(row[6]), row[7], Decimal(row[8]), row[10],
                Decimal(row[12]), row[13], Decimal(row[14]), row[15])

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
        account = Account(account_id, bank_name=FieldValue.from_pdf("ING", title_page, title_ev),
                          account_name=FieldValue.from_pdf("Girokonto", title_page, title_ev),
                          account_type=FieldValue.from_pdf(AccountType.GIRO, title_page, title_ev),
                          account_number=FieldValue.from_pdf(title.group(1), title_page, title_ev),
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
                events.append(FinancialEvent(
                    event_id, document.document_id, "CASH_BOOKING", booked, (movement,), evidence_ids=(row_ev, value_ev, purpose_ev),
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
