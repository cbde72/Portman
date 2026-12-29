"""Miles & More Credit Card (Kreditkarte) – monatliche Umsatzabrechnung (Parser 0.68.0, 14.12.2026).

Die Umsatzabrechnung druckt je Umsatz den Betrag in EUR, bei Fremdwährung zusätzlich Kurs, Betrag und Währung,
das Unternehmen bzw. den Verwendungszweck sowie Buchungs- und Belegdatum. Darunter stehen Meilenzeilen (keine
Geldbewegung). Ein Auslandseinsatzentgelt steht ohne eigene Datumsspalten direkt unter dem Fremdwährungsumsatz, zu dem
es gehört. Ein Guthaben der Vorabrechnung erscheint als „Saldoübertrag Vormonat“; ein Belastungssaldo wird zum
vereinbarten Zahlungstermin vom Referenzkonto eingezogen und erscheint nicht erneut. Die Abrechnung endet mit „Saldo“.

Das Kartenkonto wird nur über die maskierte Kartennummer (letzte vier Ziffern) gekennzeichnet; die vollständige Nummer
erscheint in keinem Ergebnisfeld und in keiner Fundstelle. Abweichungen werden gemeldet, nicht korrigiert.

0.71.0 (26.12.2026): zusätzlich die frühere Umsatzabrechnung der Deutschen Kreditbank AG (Lufthansa Card, belegt 2014 bis
2016). Sie nummeriert die Umsätze und druckt Beträge mit H (Gutschrift) bzw. S (Belastung), siehe ``_DkbStatement``.
"""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re

from portman_parsers.api import (
    Account, AccountBalance, AccountFunction, AccountType, CashMovement, CashMovementType, CashStatus, Detection,
    Evidence, ExchangeRate, FeeEffect, FeeEvent, FieldValue, FinancialEvent, Issue, IssueNature, IssueSeverity,
    MissingValue, ParsedDocument, PdfDocument, TaxComponent, TaxEvent,
)
from portman_parsers.registry.allowlist import APPROVED_PLUGINS
from portman_parsers.utilities import stable_id

AMOUNT = r"[+-]\d{1,3}(?:\.\d{3})*,\d{2}"
DATE = r"\d{2}\.\d{2}\.\d{4}"
MONTHS = {"januar": 1, "februar": 2, "märz": 3, "april": 4, "mai": 5, "juni": 6, "juli": 7, "august": 8,
          "september": 9, "oktober": 10, "november": 11, "dezember": 12}
PRODUCT = re.compile(r"^(?P<product>Miles\s*&\s*More\s+[A-Za-z ]*?Credit\s+Card)\s*\(Kreditkarte\)\s*$", re.M)
TITLE = re.compile(r"^Umsatzabrechnung\s*$", re.M)
HEAD_LABELS = re.compile(r"Abrechnungsdatum\s*Miles\s*&\s*More\s*Servicekartennummer.*Kreditkartennummer\s*Seite")
# „03. Februar 2026<Servicekartennr.><Filial-/Kundennr.>1234 5678 9012 34567/8“: Spalten ohne Trenner.
HEAD_VALUES = re.compile(
    r"^(?P<day>\d{1,2})\.\s*(?P<month>[A-Za-zÄÖÜäöü]+)\s*(?P<year>\d{4})(?P<middle>.*?)"
    r"(?P<card>\d{4}\s\d{4}\s\d{4}\s\d{4})\s*(?P<page>\d{1,2})/(?P<pages>\d{1,2})\s*$")
ISSUER = re.compile(r"^Kartenausgebende\s+Bank:\s*(?P<bank>.+?)\s*$", re.M)
TABLE_END_HEADER = re.compile(r"^[Dd]atum$")
TABLE_HEADER_PREVIOUS = re.compile(r"^Beleg-$")
ROW = re.compile(
    rf"^(?P<amount>{AMOUNT})(?:(?P<rate>\d+,\d+)(?P<fx>{AMOUNT})(?P<currency>[A-Z]{{3}}))?\s*(?P<rest>.*)$")
DATES_TAIL = re.compile(rf"^(?P<text>.*?)\s*(?P<booked>{DATE})\s*(?P<receipt>{DATE})\s*$")
MILES = re.compile(r"^[+-]\d{1,3}(?:\.\d{3})*\s*Meilen$")
CARRY = re.compile(rf"^(?P<amount>{AMOUNT})\s*Saldoübertrag\s+Vormonat\s*(?P<date>{DATE})\s*$")
CLOSING = re.compile(rf"^(?P<amount>{AMOUNT})\s*Saldo\s*$")
DEBIT_NOTE = re.compile(r"Der\s+ausgewiesene\s+Belastungsbetrag\s+wird\s+zu\s+dem\s+mit\s+Ihnen\s+vereinbarten\s+Zahlungstermin")
CREDIT_NOTE = re.compile(r"Ihr\s+ausgewiesenes\s+Guthaben\s+wird\s+mit\s+den\s+nächsten\s+Zahlungsforderungen\s+verrechnet")
LIMIT = re.compile(r"Der\s+monatliche\s+Verfügungsrahmen\s+Ihrer\s+.+?\s+beträgt\s+(?P<amount>\d{1,3}(?:\.\d{3})*(?:,\d{2})?)\s*EUR")
# Entgelt ohne eigene Datumsspalten, das zum unmittelbar vorstehenden Fremdwährungsumsatz gehört.
FX_FEE = re.compile(r"^AUSLANDSEINSATZENTGELT$")
MASK = "XXXX XXXX XXXX "

# 0.71.0: Umsatzabrechnung der Deutschen Kreditbank AG.
DKB_MONEY = r"\d{1,3}(?:\.\d{3})*,\d{2}"
DKB_ISSUER = re.compile(r"Lufthansa\s+(?P<product>Miles\s*&\s*More\s+Credit\s+Card)\s+ist\s+ein\s+Kooperationsprodukt\s+der\s+"
                        r"(?P<bank>Deutsche\s+Kreditbank\s+AG)")
DKB_CARD = re.compile(r"Lufthansa\s+Card:\s*\d{6}\s*[xX*]{4,8}\s*(?P<last_four>\d{4})(?!\d)")
DKB_NUMBER = re.compile(rf"Abrechnungs-Nr\.:\s*\d+\s+vom\s+(?P<date>{DATE})")
DKB_PERIOD = re.compile(rf"Abrechnungszeitraum\s+vom\s+(?P<start>{DATE})\s+bis\s+(?P<end>{DATE})")
DKB_LIMIT = re.compile(r"Verfügungsrahmen:\s*(?P<amount>\d{1,3}(?:\.\d{3})*(?:,\d{2})?)\s*EUR")
DKB_TABLE = re.compile(r"^Buch\.\s?Datum\b")
DKB_ROW_START = re.compile(r"^\d{1,3}\s+\d{2}\.\d{2}\.\d{2}\s")
DKB_ROW = re.compile(rf"^(?P<position>\d{{1,3}})\s+(?P<day>\d{{2}}\.\d{{2}}\.\d{{2}})\s+(?P<text>\S.*?)\s+(?P<currency>[A-Z]{{3}})\s+"
                     rf"(?P<net>{DKB_MONEY})\s+(?P<net_sign>[HS])\s+(?P<gross>{DKB_MONEY})\s+(?P<sign>[HS])a?$")
DKB_BOOKED = re.compile(r"^(?P<day>\d{2}\.\d{2}\.\d{2})(?:\s+(?P<text>\S.*))?$")
DKB_TOTAL = re.compile(rf"^Gesamtsumme\s+Abrechnung\s+EUR\s+{DKB_MONEY}\s+[HS]\s+(?P<amount>{DKB_MONEY})\s+(?P<sign>[HS])$")
DKB_SETTLEMENT = re.compile(rf"^Abrechnungsbetrag\s+EUR\s+(?P<amount>{DKB_MONEY})\s+(?P<sign>[HS])$")
DKB_FRAME = re.compile(r"^(?:-{5,}|={5,}|Übertrag\s+aller\s+Positionen\b|Zwischensumme\b)")
# Unternehmensangaben laufen höchstens über wenige Zeilen; danach ist es Seitenfuß oder Hinweistext.
MAX_CONTINUATION_LINES = 3


def _money(value: str) -> Decimal:
    return Decimal(value.replace(".", "").replace(",", "."))


def _date(value: str) -> date | None:
    try:
        day, month, year = (int(part) for part in value.split("."))
        return date(year, month, day)
    except ValueError:
        return None


def _long_date(day: str, month: str, year: str) -> date | None:
    number = MONTHS.get(month.casefold())
    if number is None:
        return None
    try:
        return date(int(year), number, int(day))
    except ValueError:
        return None


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def _field(value, page: int, evidence_id: str):
    return FieldValue.from_pdf(value, page, evidence_id)


def _classify(text: str, amount: Decimal) -> tuple[str, CashMovementType]:
    upper = text.upper()
    if upper.startswith(("ÜBERWEISUNG", "IHRE EINZAHLUNG")):
        return "TRANSFER", CashMovementType.TRANSFER
    if "KARTENPREIS" in upper or "ENTGELT" in upper or upper.startswith("JAHRESGEBÜHR"):
        return ("FEE_REFUND", CashMovementType.FEE_REFUND) if amount > 0 else ("FEE_DEBIT", CashMovementType.FEE_DEBIT)
    if upper.startswith(("ZINSGUTSCHRIFT", "ZINSBELASTUNG", "SOLLZINSEN", "GUTHABENZINSEN")):
        return ("INTEREST_CREDIT", CashMovementType.INTEREST_CREDIT) if amount > 0 else \
               ("INTEREST_DEBIT", CashMovementType.INTEREST_DEBIT)
    if upper.startswith(("KAPITALERTRAGSTEUER", "SOLIDARITÄTSZUSCHLAG", "KIRCHENSTEUER")):
        return ("TAX_REFUND", CashMovementType.TAX_REFUND) if amount > 0 else ("TAX_DEBIT", CashMovementType.TAX_DEBIT)
    return "CASH_BOOKING", CashMovementType.CARD_PAYMENT


class MilesAndMorePlugin:
    metadata = next(item for item in APPROVED_PLUGINS if item.plugin_id == "miles-and-more.kreditkarte")

    def detect(self, document: PdfDocument) -> tuple[Detection, ...]:
        text = document.text
        if DKB_ISSUER.search(text) and TITLE.search(text) and DKB_CARD.search(text) and DKB_NUMBER.search(text):
            return (Detection(self.metadata.plugin_id, self.metadata.version, "umsatzabrechnung",
                              "Miles & More Kreditkarten-Umsatzabrechnung (Deutsche Kreditbank AG)", Decimal("0.97"),
                              "Lufthansa Miles & More Credit Card der DKB, Umsatzabrechnung und Kartennummer erkannt"),)
        if not (PRODUCT.search(text) and TITLE.search(text) and HEAD_LABELS.search(text)):
            return ()
        return (Detection(self.metadata.plugin_id, self.metadata.version, "umsatzabrechnung",
                          "Miles & More Kreditkarten-Umsatzabrechnung", Decimal("0.97"),
                          "Miles & More Credit Card, Umsatzabrechnung und Kopfzeile erkannt"),)

    def parse(self, document: PdfDocument, detection: Detection) -> ParsedDocument:
        if detection.handler_id != "umsatzabrechnung":
            raise ValueError("unsupported Miles & More handler")
        statement = _DkbStatement if DKB_ISSUER.search(document.text) and DKB_CARD.search(document.text) else _Statement
        return statement(self, document, detection).parse()


class _Statement:
    def __init__(self, plugin, document, detection):
        self.plugin, self.document, self.detection = plugin, document, detection
        self.version = plugin.metadata.version
        self.evidence: list[Evidence] = []
        self.issues: list[Issue] = []

    def ev(self, page_no, field, excerpt, line_no=None):
        location = f"page:{page_no}" if line_no is None else f"page:{page_no}:line:{line_no}"
        item = Evidence(stable_id("evidence", self.document.document_id, location, field, excerpt),
                        self.document.document_id, page_no, field, excerpt, location, self.document.source_hash,
                        self.detection.plugin_id, self.detection.handler_id, self.version)
        self.evidence.append(item)
        return item.evidence_id

    def issue(self, code, message, evidence_id, nature, key=None, severity=IssueSeverity.ERROR, event_id=None):
        self.issues.append(Issue(stable_id("issue", self.document.document_id, key or code), code, severity, message,
                                 evidence_id=evidence_id, event_id=event_id, nature=nature))

    # Kopf: Abrechnungsdatum und Kartennummer je Seite; nur die letzten vier Ziffern verlassen den Parser.
    def _heads(self):
        heads = []
        for page in self.document.pages:
            lines = page.text.splitlines()
            for line_no, raw in enumerate(lines, 1):
                if not HEAD_LABELS.search(raw) or line_no >= len(lines):
                    continue
                match = HEAD_VALUES.match(lines[line_no].strip())
                if match:
                    heads.append((page.number, line_no + 1, match))
        return heads

    def parse(self):
        document, text = self.document, self.document.text
        heads = self._heads()
        product = PRODUCT.search(text)
        if not heads:
            raise ValueError("Miles & More: Kopfzeile mit Abrechnungsdatum und Kartennummer fehlt")
        statement_days = {_long_date(m["day"], m["month"], m["year"]) for _p, _l, m in heads}
        cards = {re.sub(r"\s+", "", m["card"]) for _p, _l, m in heads}
        if len(statement_days) != 1 or None in statement_days:
            raise ValueError("Miles & More: Abrechnungsdatum fehlt oder ist widersprüchlich")
        statement_day = statement_days.pop()
        head_page, head_line, head = heads[0]
        day_ev = self.ev(head_page, "statement_date", f"Abrechnungsdatum {head['day']}. {head['month']} {head['year']}",
                         head_line)
        last_four = None
        if len(cards) == 1 and _luhn(next(iter(cards))) and len(next(iter(cards))) == 16:
            last_four = next(iter(cards))[-4:]
        if last_four is None:
            self.issue("MILESMORE_CARD_NUMBER_UNRECOGNIZED",
                       "Miles & More: Kreditkartennummer fehlt, ist widersprüchlich oder ungültig; Kartenkonto bleibt "
                       "unbekannt.", day_ev, IssueNature.MISSING_INFORMATION)
        masked = MASK + last_four if last_four else None
        card_ev = self.ev(head_page, "account_identity", f"Kreditkartennummer {masked}", head_line) if masked else None
        product_page = next((p.number for p in document.pages if product[0] in p.text), 1)
        product_ev = self.ev(product_page, "account_type", product[0].strip())
        account_id = stable_id("account", "miles-and-more-card", masked) if masked else \
            stable_id("account", "miles-and-more-card-unidentified", document.document_id)
        currency_ev = self.ev(1, "currency", "Betrag in EUR")
        issuer = ISSUER.search(text)
        issuer_ev = self.ev(next((p.number for p in document.pages if issuer[0] in p.text), 1), "bank_name",
                            issuer[0].strip()) if issuer else None
        attributes = {"statement_date": _field(statement_day, head_page, day_ev)}
        limit = LIMIT.search(text)
        if limit:
            limit_ev = self.ev(next((p.number for p in document.pages if limit[0] in p.text), 1), "monthly_limit",
                               limit[0])
            attributes["monthly_limit"] = _field(_money(limit["amount"] if "," in limit["amount"]
                                                        else limit["amount"] + ",00"), self._page(limit_ev),
                                                 limit_ev)

        rows, carry, closing = self._rows()
        if closing is None:
            raise ValueError("Miles & More: Saldo fehlt")
        closing_amount = _money(closing["amount"])
        closing_ev = self.ev(closing["page"], "closing_balance", closing["line"], closing["line_no"])
        balances = []
        if carry is not None:
            carry_day = _date(carry["date"])
            carry_ev = self.ev(carry["page"], "opening_balance", carry["line"], carry["line_no"])
            balances.append(AccountBalance(
                stable_id("balance", account_id, "opening", statement_day), account_id,
                _field(carry_day, carry["page"], carry_ev) if carry_day else FieldValue.unknown(),
                _field(_money(carry["amount"]), carry["page"], carry_ev),
                _field("EUR", 1, currency_ev), FieldValue.manual("opening")))
        balances.append(AccountBalance(
            stable_id("balance", account_id, "closing", statement_day), account_id,
            _field(statement_day, head_page, day_ev), _field(closing_amount, closing["page"], closing_ev),
            _field("EUR", 1, currency_ev), FieldValue.manual("closing")))

        events = self._events(rows, account_id, card_ev)
        total = sum((row["amount"] for row in rows if not row.get("unparsed")), Decimal("0"))
        opening_amount = _money(carry["amount"]) if carry is not None else Decimal("0")
        if opening_amount + total != closing_amount:
            self.issue("BALANCE_MISMATCH",
                       "Miles & More: Saldoübertrag plus Umsätze entspricht nicht dem ausgewiesenen Saldo."
                       if carry is not None else
                       "Miles & More: Summe der Umsätze entspricht nicht dem ausgewiesenen Saldo (ohne Saldoübertrag).",
                       closing_ev, IssueNature.MATHEMATICAL_INCONSISTENCY)

        # Abrechnungsbetrag: Belastungssaldo wird vom Referenzkonto eingezogen, Guthaben wird vorgetragen.
        note = DEBIT_NOTE.search(text) if closing_amount < 0 else CREDIT_NOTE.search(text) if closing_amount > 0 else None
        if note:
            note_ev = self.ev(next((p.number for p in document.pages if note[0] in p.text), 1), "settlement", note[0])
            attributes["settlement_amount"] = _field(abs(closing_amount), closing["page"], closing_ev)
            attributes["settlement_kind"] = _field("REFERENCE_ACCOUNT_DEBIT" if closing_amount < 0 else "CARRIED_FORWARD",
                                                   self._page(note_ev), note_ev)
        elif closing_amount != 0:
            self.issue("MILESMORE_SETTLEMENT_UNKNOWN",
                       "Miles & More: Hinweis zur Begleichung des Saldos fehlt; Abrechnungsbetrag bleibt unbekannt.",
                       closing_ev, IssueNature.MISSING_INFORMATION, severity=IssueSeverity.WARNING)

        bank_value = issuer["bank"] if issuer else None
        account = Account(
            account_id,
            bank_name=_field(bank_value, self._page(issuer_ev), issuer_ev) if issuer else FieldValue.unknown(),
            account_name=_field(" ".join(product["product"].split()), product_page, product_ev),
            account_type=_field(AccountType.CREDIT_CARD, product_page, product_ev),
            account_number=_field(masked, head_page, card_ev) if masked else FieldValue.unknown(),
            currency=_field("EUR", 1, currency_ev), attributes=attributes,
            functions=(FieldValue.manual(AccountFunction.PAYMENT),))
        return ParsedDocument(stable_id("result", document.document_id, self.version), document.document_id,
                              self.detection.plugin_id, self.version, self.detection.handler_id,
                              events=tuple(events), evidence=tuple(self.evidence), issues=tuple(self.issues),
                              accounts=(account,), account_balances=tuple(balances))

    def _page(self, evidence_id):
        return next(item.page_number for item in self.evidence if item.evidence_id == evidence_id)

    def _rows(self):
        """Umsatzzeilen je Seite zwischen Tabellenkopf und erster Fremdzeile; Fortsetzungszeilen bis zu den Daten."""
        rows, carry, closing = [], None, None
        for page in self.document.pages:
            lines = [line.strip() for line in page.text.splitlines()]
            in_table, current = False, None
            for line_no, line in enumerate(lines, 1):
                if not in_table:
                    if TABLE_END_HEADER.match(line) and line_no > 1 and TABLE_HEADER_PREVIOUS.match(lines[line_no - 2]):
                        in_table = True
                    continue
                if current is not None and not current.get("booked"):
                    tail = DATES_TAIL.match(line)
                    if tail and not ROW.match(line):
                        if tail["text"]:
                            current["text"] = f"{current['text']} {tail['text']}".strip()
                        current.update(booked=tail["booked"], receipt=tail["receipt"])
                        current["lines"].append((line_no, line))
                        continue
                if MILES.match(line):
                    continue
                if (match := CARRY.match(line)):
                    carry = {"amount": match["amount"], "date": match["date"], "page": page.number, "line": line,
                             "line_no": line_no}
                    current = None
                    continue
                if (match := CLOSING.match(line)):
                    closing = {"amount": match["amount"], "page": page.number, "line": line, "line_no": line_no}
                    in_table = False
                    break
                row = ROW.match(line)
                if row and row["rest"] and not row["rest"].startswith("Meilen"):
                    current = {"page": page.number, "amount": _money(row["amount"]), "rate": row["rate"],
                               "fx": row["fx"], "currency": row["currency"], "lines": [(line_no, line)]}
                    tail = DATES_TAIL.match(row["rest"])
                    if tail:
                        current.update(text=tail["text"].strip(), booked=tail["booked"], receipt=tail["receipt"])
                    else:
                        current.update(text=row["rest"].strip(), booked=None, receipt=None)
                    rows.append(current)
                    continue
                if (current is not None and not current.get("booked") and not FX_FEE.match(current["text"])
                        and len(current["lines"]) <= MAX_CONTINUATION_LINES):
                    current["text"] = f"{current['text']} {line}".strip()
                    current["lines"].append((line_no, line))
                    continue
                break  # Seitenfuß oder Hinweistext: Tabelle dieser Seite endet.
        return rows, carry, closing

    def _events(self, rows, account_id, card_ev):
        events, previous = [], None
        for index, row in enumerate(rows):
            excerpt = "\n".join(line for _no, line in row["lines"])
            row_ev = self.ev(row["page"], "booking", excerpt, row["lines"][0][0])
            amount, text = row["amount"], " ".join(row["text"].split())
            if not row["booked"]:
                if FX_FEE.match(text) and previous is not None and previous["row"]["currency"]:
                    events[-1] = self._attach_fx_fee(previous, row, amount, text, row_ev, account_id)
                    previous = None
                    continue
                event_id = stable_id("event", account_id, "undated", excerpt, amount, index)
                self.issue("MILESMORE_BOOKING_DATE_MISSING",
                           "Miles & More: Umsatz ohne Buchungsdatum und ohne zugehörigen Fremdwährungsumsatz; das Datum "
                           "bleibt unbekannt.", row_ev, IssueNature.MISSING_INFORMATION, key=f"undated-{index}",
                           event_id=event_id)
                kind, move_type = _classify(text, amount)
                cash = CashMovement(stable_id("cash", event_id), event_id, amount, "EUR", CashStatus.ACTUAL,
                                    account_id=account_id, movement_type=move_type, evidence_ids=(row_ev,),
                                    status_evidence_ids=(row_ev,))
                events.append(FinancialEvent(event_id, self.document.document_id, kind, None, cash_movements=(cash,),
                                             evidence_ids=(row_ev,), purpose=text or MissingValue.UNKNOWN,
                                             purpose_evidence_ids=(row_ev,) if text else ()))
                previous = None
                continue
            booked, receipt = _date(row["booked"]), _date(row["receipt"])
            if booked is None or receipt is None:
                self.issue("MILESMORE_DATE_INVALID", "Miles & More: ungültiges Buchungs- oder Belegdatum.", row_ev,
                           IssueNature.MISSING_INFORMATION, key=f"date-{index}")
            event_id = stable_id("event", account_id, row["booked"], row["receipt"], excerpt, amount, index)
            cash_id = stable_id("cash", event_id)
            kind, move_type = _classify(text, amount)
            original = {}
            rates = ()
            if row["currency"]:
                fx_amount, rate = _money(row["fx"]), _money(row["rate"])
                original = {"original_amount": fx_amount, "original_currency": row["currency"],
                            "original_amount_evidence_ids": (row_ev,)}
                rates = (ExchangeRate(stable_id("exchange-rate", event_id, row["currency"], row["rate"]), event_id, rate,
                                      "EUR", row["currency"], evidence_ids=(row_ev,)),)
                expected = (abs(fx_amount) / rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if rate <= 0 or abs(expected - abs(amount)) > Decimal("0.01") or (fx_amount < 0) != (amount < 0):
                    self.issue("MILESMORE_FX_MISMATCH",
                               "Miles & More: Fremdwährungsbetrag, Kurs und EUR-Betrag passen nicht zusammen.", row_ev,
                               IssueNature.MATHEMATICAL_INCONSISTENCY, key=f"fx-{index}", event_id=event_id)
            cash = CashMovement(cash_id, event_id, amount, "EUR", CashStatus.ACTUAL, account_id=account_id,
                                movement_type=move_type, evidence_ids=(row_ev,), status_evidence_ids=(row_ev,),
                                booking_date=booked if booked else MissingValue.UNKNOWN,
                                booking_date_evidence_ids=(row_ev,) if booked else (), **original)
            fees, taxes = (), ()
            if kind in {"FEE_DEBIT", "FEE_REFUND"} and booked:
                fees = (FeeEvent(stable_id("fee", event_id), "banking", "card_fee", abs(amount), "EUR", booked,
                                 FeeEffect.REFUND if amount > 0 else FeeEffect.ACTUAL_BOOKED, self.document.document_id,
                                 "miles-and-more", account_id=account_id, transaction_id=event_id, cash_movement_id=cash_id,
                                 external_reference=text, evidence_ids=(row_ev,)),)
            if kind in {"TAX_DEBIT", "TAX_REFUND"}:
                upper = text.upper()
                tax_kind = "SOLIDARITY_SURCHARGE" if upper.startswith("SOLIDAR") else \
                    "CHURCH_TAX" if upper.startswith("KIRCHEN") else "CAPITAL_GAINS_TAX"
                taxes = (TaxEvent(stable_id("tax", event_id), event_id, tax_kind,
                                  (TaxComponent(tax_kind, abs(amount), "EUR"),), cash_movement_id=cash_id,
                                  evidence_ids=(row_ev,)),)
            event = FinancialEvent(event_id, self.document.document_id, kind, booked, cash_movements=(cash,),
                                   tax_events=taxes, fee_events=fees, evidence_ids=(row_ev,), exchange_rates=rates,
                                   purpose=text or MissingValue.UNKNOWN, purpose_evidence_ids=(row_ev,) if text else (),
                                   event_date_type="booking_date" if booked else MissingValue.UNKNOWN,
                                   event_date_evidence_ids=(row_ev,) if booked else ())
            events.append(event)
            previous = {"row": row, "event": event, "evidence": row_ev}
        return events

    def _attach_fx_fee(self, previous, row, amount, text, row_ev, account_id):
        """Auslandseinsatzentgelt: zweite Geldbewegung des vorstehenden Fremdwährungsumsatzes (gleiches Ereignis).

        Die Entgeltzeile trägt kein eigenes Datum; ihr Buchungsdatum bleibt unbekannt. Der Vorgang hat das Buchungsdatum
        des Fremdwährungsumsatzes, zu dem die Entgeltzeile unmittelbar gehört."""
        from dataclasses import replace
        event = previous["event"]
        cash_id = stable_id("cash", event.event_id, "fx-fee")
        move_type = CashMovementType.FEE_REFUND if amount > 0 else CashMovementType.FEE_DEBIT
        cash = CashMovement(cash_id, event.event_id, amount, "EUR", CashStatus.ACTUAL, account_id=account_id,
                            movement_type=move_type, evidence_ids=(row_ev,), status_evidence_ids=(row_ev,))
        fees = event.fee_events
        if event.event_date:
            fees = (*fees, FeeEvent(stable_id("fee", event.event_id, "fx-fee"), "banking", "foreign_transaction_fee",
                                    abs(amount), "EUR", event.event_date,
                                    FeeEffect.REFUND if amount > 0 else FeeEffect.ACTUAL_BOOKED,
                                    self.document.document_id, "miles-and-more", account_id=account_id,
                                    transaction_id=event.event_id, cash_movement_id=cash_id, external_reference=text,
                                    evidence_ids=(row_ev,)))
        return replace(event, cash_movements=(*event.cash_movements, cash), fee_events=fees,
                       evidence_ids=(*event.evidence_ids, row_ev))


def _dkb_signed(amount: str, sign: str) -> Decimal:
    return _money(amount) if sign == "H" else -_money(amount)


def _long_year(value: str) -> str:
    """TT.MM.JJ → TT.MM.JJJJ; die Karte gab es nur in diesem Jahrhundert."""
    return f"{value[:6]}20{value[6:]}"


class _DkbStatement(_Statement):
    """Umsatzabrechnung der Deutschen Kreditbank AG (0.71.0).

    Je Umsatz eine nummerierte Zeile mit Kaufdatum, Text, Währung, Netto und Brutto in EUR; darunter Buchungsdatum und Ort.
    Einzahlungen, Zinsen und Steuern haben nur ein Datum. Eine lückenlose Nummernfolge und die Gesamtsumme belegen, dass
    kein Umsatz fehlt. Einzahlungskonto und Verfügungskonto werden nicht übernommen."""

    def _find(self, pattern):
        for page in self.document.pages:
            for line_no, line in enumerate(page.text.splitlines(), 1):
                match = pattern.search(line)
                if match:
                    return page.number, line_no, match
        return None

    def parse(self):
        document = self.document
        issuer_page, issuer_line, issuer = self._find(DKB_ISSUER)
        number_page, number_line, number = self._find(DKB_NUMBER)
        days = {match["date"] for page in document.pages for match in DKB_NUMBER.finditer(page.text)}
        statement_day = _date(number["date"])
        if len(days) != 1 or statement_day is None:
            raise ValueError("Miles & More (DKB): Abrechnungsdatum fehlt oder ist widersprüchlich")
        day_ev = self.ev(number_page, "statement_date", number[0], number_line)
        cards = {match["last_four"] for page in document.pages for match in DKB_CARD.finditer(page.text)}
        masked = MASK + next(iter(cards)) if len(cards) == 1 else None
        card_page, card_line, _card = self._find(DKB_CARD)
        card_ev = self.ev(card_page, "account_identity", f"Lufthansa Card {masked}", card_line) if masked else None
        if masked is None:
            self.issue("MILESMORE_CARD_NUMBER_UNRECOGNIZED",
                       "Miles & More: Kreditkartennummer ist widersprüchlich; Kartenkonto bleibt unbekannt.", day_ev,
                       IssueNature.MISSING_INFORMATION)
        account_id = stable_id("account", "miles-and-more-card-dkb", masked) if masked else \
            stable_id("account", "miles-and-more-card-unidentified", document.document_id)
        product_ev = self.ev(issuer_page, "account_type", issuer["product"], issuer_line)
        issuer_ev = self.ev(issuer_page, "bank_name", issuer["bank"], issuer_line)
        currency_ev = self.ev(1, "currency", "Brutto EUR")
        attributes = {"statement_date": _field(statement_day, number_page, day_ev)}
        limit = self._find(DKB_LIMIT)
        if limit:
            amount = limit[2]["amount"]
            attributes["monthly_limit"] = _field(_money(amount if "," in amount else amount + ",00"), limit[0],
                                                 self.ev(limit[0], "monthly_limit", limit[2][0], limit[1]))

        rows, carry, total = self._table()
        if total is None:
            raise ValueError("Miles & More (DKB): Gesamtsumme fehlt")
        balances = []
        if carry is not None:
            # Der Saldovortrag trägt einen Tag nach den ersten Umsätzen; er gilt ab Beginn des Abrechnungszeitraums.
            carry_ev = self.ev(carry["page"], "opening_balance", carry["line"], carry["line_no"])
            opening_day, opening_page, opening_day_ev = _date(carry["booked"]), carry["page"], carry_ev
            period = self._find(DKB_PERIOD)
            start = _date(period[2]["start"]) if period else None
            if start and opening_day and start < opening_day:
                opening_day, opening_page = start, period[0]
                opening_day_ev = self.ev(period[0], "statement_period", period[2][0], period[1])
            balances.append(AccountBalance(
                stable_id("balance", account_id, "opening", statement_day), account_id,
                _field(opening_day, opening_page, opening_day_ev) if opening_day else FieldValue.unknown(),
                _field(carry["amount"], carry["page"], carry_ev), _field("EUR", 1, currency_ev), FieldValue.manual("opening")))

        events = self._events(rows, account_id, card_ev)
        for index, (row, event) in enumerate(zip(rows, events, strict=True)):
            if row["currency_printed"] != "EUR" or row["net"] != row["amount"]:
                self.issue("MILESMORE_NET_GROSS_DIFFERENCE",
                           "Miles & More: Netto und Brutto weichen ab (Fremdwährung oder Entgelt); gebucht ist der Bruttobetrag in "
                           "EUR, die Aufteilung bleibt unbekannt.", event.evidence_ids[0], IssueNature.MISSING_INFORMATION,
                           key=f"net-{index}", severity=IssueSeverity.WARNING, event_id=event.event_id)

        closing_amount = total["amount"]
        closing_ev = self.ev(total["page"], "closing_balance", total["line"], total["line_no"])
        # Guthabenzinsen und Steuern sind auf den Tag nach dem Abrechnungsdatum gebucht, aber in der Summe enthalten.
        closing_day, closing_day_page, closing_day_ev = statement_day, number_page, day_ev
        last = max((event for event in events if event.event_date), key=lambda event: event.event_date, default=None)
        if last is not None and last.event_date > closing_day:
            closing_day, closing_day_ev = last.event_date, last.evidence_ids[0]
            closing_day_page = self._page(closing_day_ev)
        balances.append(AccountBalance(
            stable_id("balance", account_id, "closing", statement_day), account_id,
            _field(closing_day, closing_day_page, closing_day_ev), _field(closing_amount, total["page"], closing_ev),
            _field("EUR", 1, currency_ev), FieldValue.manual("closing")))

        opening_amount = carry["amount"] if carry is not None else Decimal("0")
        if opening_amount + sum((row["amount"] for row in rows), Decimal("0")) != closing_amount:
            self.issue("BALANCE_MISMATCH",
                       "Miles & More: Saldovortrag plus Umsätze entspricht nicht der ausgewiesenen Gesamtsumme.", closing_ev,
                       IssueNature.MATHEMATICAL_INCONSISTENCY)
        positions = sorted(row["position"] for row in (*rows, *((carry,) if carry else ())))
        if positions != list(range(1, len(positions) + 1)):
            self.issue("MILESMORE_POSITIONS_INCOMPLETE",
                       "Miles & More: Die Nummern der Umsätze sind nicht lückenlos; mindestens ein Umsatz wurde nicht gelesen.",
                       closing_ev, IssueNature.MISSING_INFORMATION)
        settlement = self._find(DKB_SETTLEMENT)
        if settlement:
            settled = _dkb_signed(settlement[2]["amount"], settlement[2]["sign"])
            settlement_ev = self.ev(settlement[0], "settlement", settlement[2][0], settlement[1])
            attributes["settlement_amount"] = _field(abs(settled), settlement[0], settlement_ev)
            if settled != closing_amount:
                self.issue("BALANCE_MISMATCH", "Miles & More: Abrechnungsbetrag und Gesamtsumme stimmen nicht überein.",
                           settlement_ev, IssueNature.MATHEMATICAL_INCONSISTENCY, key="settlement")

        account = Account(
            account_id, bank_name=_field(" ".join(issuer["bank"].split()), issuer_page, issuer_ev),
            account_name=_field("Lufthansa " + " ".join(issuer["product"].split()), issuer_page, product_ev),
            account_type=_field(AccountType.CREDIT_CARD, issuer_page, product_ev),
            account_number=_field(masked, card_page, card_ev) if masked else FieldValue.unknown(),
            currency=_field("EUR", 1, currency_ev), attributes=attributes,
            functions=(FieldValue.manual(AccountFunction.PAYMENT),))
        return ParsedDocument(stable_id("result", document.document_id, self.version), document.document_id,
                              self.detection.plugin_id, self.version, self.detection.handler_id,
                              events=tuple(events), evidence=tuple(self.evidence), issues=tuple(self.issues),
                              accounts=(account,), account_balances=tuple(balances))

    def _table(self):
        """Nummerierte Umsätze aller Seiten in der Form, die ``_events`` erwartet, dazu Saldovortrag und Gesamtsumme."""
        rows, carry, total = [], None, None
        for page in self.document.pages:
            in_table, current = False, None
            for line_no, raw in enumerate(page.text.splitlines(), 1):
                line = raw.strip()
                if not in_table:
                    in_table = bool(DKB_TABLE.match(line))
                    continue
                if not line:
                    continue
                if (match := DKB_TOTAL.match(line)):
                    total = {"amount": _dkb_signed(match["amount"], match["sign"]), "page": page.number, "line": line,
                             "line_no": line_no}
                    break
                if DKB_FRAME.match(line):
                    current = None
                    continue
                if (match := DKB_ROW.match(line)):
                    day = _long_year(match["day"])
                    row = {"position": int(match["position"]), "page": page.number, "line": line, "line_no": line_no,
                           "amount": _dkb_signed(match["gross"], match["sign"]), "net": _dkb_signed(match["net"], match["net_sign"]),
                           "currency_printed": match["currency"], "rate": None, "fx": None, "currency": None,
                           "text": match["text"], "booked": day, "receipt": day, "lines": [(line_no, line)]}
                    if match["text"].casefold() == "saldovortrag":
                        carry, current = row, None
                    else:
                        rows.append(row)
                        current = row
                    continue
                if DKB_ROW_START.match(line):  # Umsatz in unbekannter Form: Nummernfolge und Summe melden ihn.
                    current = None
                    continue
                if current is None or len(current["lines"]) > MAX_CONTINUATION_LINES:
                    continue
                if len(current["lines"]) == 1 and (match := DKB_BOOKED.match(line)):
                    current["booked"], line_text = _long_year(match["day"]), match["text"] or ""
                else:
                    line_text = line
                current["text"] = f"{current['text']} {line_text}".strip()
                current["lines"].append((line_no, line))
        return rows, carry, total
