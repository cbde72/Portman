"""pbb direkt parser for statements and annual tax information."""

from datetime import date, datetime
from decimal import Decimal
import re

from portman_parsers.api import (
    Account, AccountBalance, AccountFunction, AccountType, Detection, Evidence, FieldValue,
    CashMovement, CashMovementType, CashStatus, FinancialEvent, Issue, IssueNature, IssueSeverity,
    AnnualTaxStatement, MissingValue, ParsedDocument, PdfDocument, TaxComponent, TaxEvent,
)
from portman_parsers.registry.allowlist import APPROVED_PLUGINS
from portman_parsers.utilities import stable_id


DATE = r"\d{2}\.\d{2}\.\d{4}"
AMOUNT = r"(?:\d{1,3}(?:\.\d{3})*|\d+),\d{2}"
BANK = re.compile(r"pbb\s*direkt|Deutsche Pfandbriefbank", re.I)
STATEMENT_NO = re.compile(r"Kontoauszug\s*(?:Nr\.?\s*)?:\s*(?P<value>\S+)", re.I)
# Echte Auszüge drucken „dazugehörige IBAN:“, ältere/synthetische „dazugeh. IBAN:“ (Auftrag 4.77).
ACCOUNT = re.compile(r"Kontonummer\s*:\s*(?P<number>\d+)(?:\s+dazugeh(?:\.|örige)\s*IBAN\s*:\s*(?P<iban>DE(?:\s*\d){20}))?", re.I)
ACCOUNT_TYPE = re.compile(r"Kontenart\s*:\s*(?P<value>[^\n]+)", re.I)
OPENING = re.compile(rf"Alter\s+Saldo\s+vom\s+(?P<date>{DATE})\s+in\s+EUR\s+(?P<amount>{AMOUNT})(?P<sign>[+-])", re.I)
CLOSING = re.compile(rf"Neuer\s+Saldo\s+(?P<date>{DATE})\s+Nr\.\s*\S+\s+Währung\s+EUR\s+(?P<amount>{AMOUNT})(?P<sign>[+-])", re.I)
CLOSE_OPENING = re.compile(rf"Saldo\s+vor\s+Rechnungsabschluss\s+zum\s+(?P<date>{DATE})\s*:\s*(?P<amount>{AMOUNT})\s+EUR", re.I)
CLOSE_CLOSING = re.compile(rf"Saldo\s+nach\s+Rechnungsabschluss\s+zum\s+(?P<date>{DATE})\s*:\s*(?P<amount>{AMOUNT})\s+EUR", re.I)
LETTER_DATE = re.compile(rf"Garching,\s*(?P<date>{DATE})", re.I)
TAX_YEAR = re.compile(r"(?:STEUERBESCHEINIGUNG|Kalenderjahr)\s*(?P<year>20\d{2})", re.I)
TAX_FIELDS = (
    ("taxable_amount", re.compile(rf"Höhe der Kapitalerträge\s+(?P<amount>{AMOUNT})\s+EUR", re.I)),
    ("exemption_order_used", re.compile(rf"Höhe des in Anspruch genommenen Sparer-Pauschbetrages\s+(?P<amount>{AMOUNT})\s+EUR", re.I)),
    ("capital_gains_tax", re.compile(rf"Kapitalertragsteuer\s+(?P<amount>{AMOUNT})\s+EUR", re.I)),
    ("solidarity_surcharge", re.compile(rf"Solidaritätszuschlag\s+(?P<amount>{AMOUNT})\s+EUR", re.I)),
    ("church_tax", re.compile(rf"Kirchensteuer\s+(?P<amount>{AMOUNT})\s+EUR", re.I)),
)
TAX_OPTIMIZATION_TITLE = re.compile(r"Steueroptimierung\s+zum\s+Jahresende\s+(?P<year>20\d{2})", re.I)
TAX_OPTIMIZATION_TOTAL = re.compile(rf"in\s+Höhe\s+von\s+(?P<amount>{AMOUNT})\s+EUR", re.I)
TAX_OPTIMIZATION_LINES = tuple(
    (name, re.compile(rf"{label}\s+(?P<amount>{AMOUNT})\s+EUR", re.I))
    for name, label in (("capital_gains_tax", "Kapitalertragsteuer"),
                        ("solidarity_surcharge", "Solidaritätszuschlag"), ("church_tax", "Kirchensteuer"))
)
TRANSACTION_NO = re.compile(r"Transaktions-Nr\.\s*(?P<value>\d+)", re.I)
BOOKING_ROW = re.compile(
    rf"^\s*(?P<booking>\d{{2}}\.\d{{2}}\.)\s+(?P<value>\d{{2}}\.\d{{2}}\.)\s+"
    rf"(?P<body>.*?)\s+(?P<amount>-?{AMOUNT})(?P<sign>[+-])\s*$", re.I)
BOOKING_ROW_START = re.compile(r"^\s*\d{2}\.\d{2}\.\s+\d{2}\.\d{2}\.")
# Folgezeilen einer Buchung enden an der nächsten Buchung, am neuen Saldo, am Seitenkopf oder am Fußtext (4.77).
BOOKING_CONTINUATION_END = re.compile(
    r"^\s*(?:Neuer\s+Saldo|Alter\s+Saldo|Übertrag|Der\s+ausgewiesene|Kontoauszug\s*(?:Nr\.?\s*)?:|Seite\s+\d|Vorstand:|BIC\s+[A-Z]|"
    r"Buchungs-|datum\s+in\s+EUR)", re.I)
BIC_LINE = re.compile(r"^[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?$")
IBAN_LINE = re.compile(r"^[A-Z]{2}\d{2}(?:\s?[A-Z0-9]){10,30}$")


def _money(value: str) -> Decimal:
    return Decimal(value.replace(".", "").replace(",", "."))


def _signed(match) -> Decimal:
    value = _money(match["amount"])
    return -value if match["sign"] == "-" else value


def _day(value: str) -> date:
    return datetime.strptime(value, "%d.%m.%Y").date()


def _field(value, page: int, evidence_id: str):
    return FieldValue.from_pdf(value, page, evidence_id)


def _period_day(day_month: str, opening: date, closing: date) -> date | None:
    day, month = (int(part) for part in day_month.rstrip(".").split("."))
    candidates = []
    for year in range(opening.year - 1, closing.year + 2):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if opening <= candidate <= closing:
            candidates.append(candidate)
    return candidates[0] if len(candidates) == 1 else None


class PbbDirektPlugin:
    metadata = next(item for item in APPROVED_PLUGINS if item.plugin_id == "user.pbb-direkt")

    def detect(self, document: PdfDocument) -> tuple[Detection, ...]:
        from .document_information import detect_information
        information = detect_information(document,self.metadata)
        if information:
            return information
        text = document.text
        if not BANK.search(text):
            return ()
        handler = None
        label = None
        if TAX_OPTIMIZATION_TITLE.search(text) and TAX_OPTIMIZATION_TOTAL.search(text):
            handler, label = "steueroptimierung", "pbb direkt Steueroptimierung"
        elif re.search(r"STEUERREPORT", text, re.I):
            handler, label = "steuerreport", "pbb direkt Steuerreport"
        elif re.search(r"STEUERBESCHEINIGUNG", text, re.I):
            handler, label = "steuerbescheinigung", "pbb direkt Steuerbescheinigung"
        elif STATEMENT_NO.search(text) and OPENING.search(text) and CLOSING.search(text):
            handler, label = "kontoauszug", "pbb direkt Kontoauszug"
        elif re.search(r"Rechnungsabschluss\s*:", text, re.I) and CLOSE_OPENING.search(text) and CLOSE_CLOSING.search(text):
            handler, label = "rechnungsabschluss", "pbb direkt Konto-Rechnungsabschluss"
        elif re.search(r"Einlagensicherung|Informationsbogen für den Einleger", text, re.I):
            handler, label = "archiv", "pbb direkt Informationsdokument"
        if handler is None:
            return ()
        return (Detection(self.metadata.plugin_id, self.metadata.version, handler, label,
                          Decimal("0.98"), f"pbb direkt {label.removeprefix('pbb direkt ')} erkannt"),)

    def parse(self, document: PdfDocument, detection: Detection) -> ParsedDocument:
        from .document_information import is_information, parse_information
        if is_information(self.metadata,detection.handler_id):
            return parse_information(document,detection,self.metadata)
        if detection.handler_id == "steuerbescheinigung":
            return self._tax_certificate(document, detection)
        if detection.handler_id == "steuerreport":
            return self._tax_report(document, detection)
        if detection.handler_id == "steueroptimierung":
            return self._tax_optimization(document, detection)
        if detection.handler_id == "archiv":
            return self._archive(document, detection)
        if detection.handler_id in {"kontoauszug", "rechnungsabschluss"}:
            return self._statement(document, detection)
        raise ValueError("unsupported pbb handler")

    def _evidence(self, document, detection, page_no, field, excerpt, line_no=None):
        location = f"page:{page_no}" if line_no is None else f"page:{page_no}:line:{line_no}"
        evidence = Evidence(stable_id("evidence", document.document_id, location, field, excerpt),
                            document.document_id, page_no, field, excerpt, location,
                            document.source_hash, detection.plugin_id, detection.handler_id,
                            self.metadata.version)
        return evidence

    def _statement(self, document, detection):
        text = document.text
        account_match = ACCOUNT.search(text)
        opening = (CLOSE_OPENING if detection.handler_id == "rechnungsabschluss" else OPENING).search(text)
        closing = (CLOSE_CLOSING if detection.handler_id == "rechnungsabschluss" else CLOSING).search(text)
        if not (account_match and opening and closing):
            raise ValueError("pbb Kontoidentität oder ausgewiesene Salden fehlen")
        number = account_match["number"]
        iban = re.sub(r"\s+", "", account_match["iban"]) if account_match["iban"] else None
        identity = iban or number
        account_id = stable_id("account", self.metadata.plugin_id, identity)
        account_page = next((page.number for page in document.pages if ACCOUNT.search(page.text)), 1)
        account_ev = self._evidence(document, detection, account_page, "account_identity", account_match[0])
        opening_ev = self._evidence(document, detection, opening_page := next(
            (page.number for page in document.pages if opening[0] in page.text), account_page), "opening_balance", opening[0])
        closing_ev = self._evidence(document, detection, closing_page := next(
            (page.number for page in document.pages if closing[0] in page.text), account_page), "closing_balance", closing[0])
        type_match = ACCOUNT_TYPE.search(text)
        type_text = type_match["value"].strip() if type_match else ""
        if "festgeld" in type_text.casefold():
            account_type = AccountType.FESTGELD
        elif "tagesgeld" in type_text.casefold():
            account_type = AccountType.TAGESGELD
        elif "kontokorrent" in type_text.casefold():
            account_type = AccountType.GIRO
        else:
            account_type = AccountType.OTHER
        type_ev = self._evidence(document, detection, account_page, "account_type", type_match[0]) if type_match else account_ev
        currency_ev = self._evidence(document, detection, account_page, "currency", "EUR")
        account = Account(account_id,
                          bank_name=_field("pbb direkt", account_page, account_ev.evidence_id),
                          account_type=_field(account_type, account_page, type_ev.evidence_id),
                          account_number=_field(number, account_page, account_ev.evidence_id),
                          iban=_field(iban, account_page, account_ev.evidence_id) if iban else FieldValue.unknown(),
                          currency=_field("EUR", account_page, currency_ev.evidence_id),
                          functions=(FieldValue.manual(AccountFunction.SAVINGS if account_type != AccountType.GIRO
                                                       else AccountFunction.PAYMENT),))
        opening_amount, closing_amount = _signed(opening) if "sign" in opening.groupdict() else _money(opening["amount"]), \
                                         _signed(closing) if "sign" in closing.groupdict() else _money(closing["amount"])
        opening_day = _day(opening["date"])
        closing_day = _day(closing["date"])
        balances = (
            AccountBalance(stable_id("balance", account_id, "opening", opening_day), account_id,
                           _field(opening_day, opening_page, opening_ev.evidence_id),
                           _field(opening_amount, opening_page, opening_ev.evidence_id),
                           _field("EUR", opening_page, opening_ev.evidence_id), FieldValue.manual("opening")),
            AccountBalance(stable_id("balance", account_id, "closing", closing_day), account_id,
                           _field(closing_day, closing_page, closing_ev.evidence_id),
                           _field(closing_amount, closing_page, closing_ev.evidence_id),
                           _field("EUR", closing_page, closing_ev.evidence_id), FieldValue.manual("closing")),
        )
        evidence = [account_ev, opening_ev, closing_ev, currency_ev]
        if type_match:
            evidence.append(type_ev)
        issues = []
        events = []
        if detection.handler_id == "kontoauszug":
            no_bookings = re.search(r"keine\s+Umsätze", text, re.I)
            parsed_rows = 0
            unparsed_row = None
            for page in document.pages:
                page_lines = page.text.splitlines()
                for line_no, line in enumerate(page_lines, 1):
                    if not BOOKING_ROW_START.match(line):
                        continue
                    row = BOOKING_ROW.match(line)
                    if not row:
                        unparsed_row = (page.number, line_no, line.strip())
                        continue
                    booking_day = _period_day(row["booking"], opening_day, closing_day)
                    value_day = _period_day(row["value"], opening_day, closing_day)
                    if booking_day is None or value_day is None:
                        unparsed_row = (page.number, line_no, line.strip())
                        continue
                    amount_text = row["amount"]
                    magnitude = _money(amount_text.lstrip("-"))
                    signed_amount = -magnitude if row["sign"] == "-" or amount_text.startswith("-") else magnitude
                    description = " ".join(row["body"].split())
                    # Folgezeilen (4.77): BIC weglassen, IBAN nur in der Fundstelle, Zeile nach der IBAN = Gegenpartei,
                    # übrige Zeilen ergänzen den Verwendungszweck (z. B. Festgeldlaufzeit).
                    continuation = []
                    for follow in page_lines[line_no:]:
                        if not follow.strip() or BOOKING_ROW_START.match(follow) or BOOKING_CONTINUATION_END.match(follow):
                            break
                        continuation.append(" ".join(follow.split()))
                    purpose_parts, counterparty, seen_iban = [description], None, False
                    for follow in continuation:
                        if BIC_LINE.match(follow):
                            continue
                        if IBAN_LINE.match(follow):
                            seen_iban = True
                            continue
                        if seen_iban and counterparty is None:
                            counterparty = follow
                        else:
                            purpose_parts.append(follow)
                    row_ev = self._evidence(document, detection, page.number, "booking",
                                            "\n".join([line.strip(), *continuation]), line_no)
                    evidence.append(row_ev)
                    event_id = stable_id("event", account_id, booking_day, value_day, description, signed_amount, parsed_rows)
                    if "zins" in description.casefold():
                        kind, move_type = "INTEREST_CREDIT" if signed_amount >= 0 else "INTEREST_DEBIT", \
                                          CashMovementType.INTEREST_CREDIT if signed_amount >= 0 else CashMovementType.INTEREST_DEBIT
                    elif "steuertopf" in description.casefold():
                        kind, move_type = "TAX_REFUND" if signed_amount >= 0 else "TAX_DEBIT", \
                                          CashMovementType.TAX_REFUND if signed_amount >= 0 else CashMovementType.TAX_DEBIT
                    elif "überweisung" in description.casefold():
                        kind, move_type = "TRANSFER", CashMovementType.TRANSFER
                    else:
                        kind, move_type = "CASH_BOOKING", \
                                          CashMovementType.DEPOSIT if signed_amount >= 0 else CashMovementType.WITHDRAWAL
                    cash = CashMovement(stable_id("cash", event_id), event_id, signed_amount,
                                        "EUR", CashStatus.ACTUAL, account_id=account_id,
                                        movement_type=move_type, evidence_ids=(row_ev.evidence_id,),
                                        status_evidence_ids=(row_ev.evidence_id,),
                                        booking_date=booking_day, booking_date_evidence_ids=(row_ev.evidence_id,),
                                        value_date=value_day, value_date_evidence_ids=(row_ev.evidence_id,))
                    events.append(FinancialEvent(event_id, document.document_id, kind, booking_day,
                                                 cash_movements=(cash,), evidence_ids=(row_ev.evidence_id,),
                                                 purpose=" ".join(purpose_parts), purpose_evidence_ids=(row_ev.evidence_id,),
                                                 **({"counterparty": counterparty,
                                                     "counterparty_evidence_ids": (row_ev.evidence_id,)} if counterparty else {}),
                                                 value_date=value_day, value_date_evidence_ids=(row_ev.evidence_id,)))
                    parsed_rows += 1
            if unparsed_row:
                page_no, line_no, excerpt = unparsed_row
                issue_ev = self._evidence(document, detection, page_no, "unparsed_booking", excerpt, line_no)
                evidence.append(issue_ev)
                issues.append(Issue(stable_id("issue", document.document_id, "unparsed-booking"),
                                    "PBB_BOOKING_ROW_UNRECOGNIZED", IssueSeverity.ERROR,
                                    "Eine pbb Buchungszeile konnte nicht sicher ausgewertet werden.",
                                    evidence_id=issue_ev.evidence_id, nature=IssueNature.MISSING_INFORMATION))
            if not no_bookings and parsed_rows == 0 and unparsed_row is None:
                issue_ev = self._evidence(document, detection, account_page, "unsupported_booking_table", "Buchungstabelle")
                evidence.append(issue_ev)
                issues.append(Issue(stable_id("issue", document.document_id, "bookings-unrecognized"),
                                    "PBB_BOOKINGS_UNRECOGNIZED", IssueSeverity.ERROR,
                                    "pbb Kontoauszug enthält eine nicht erkannte Buchungstabelle.",
                                    evidence_id=issue_ev.evidence_id, nature=IssueNature.MISSING_INFORMATION))
            no_ev = self._evidence(document, detection, account_page, "no_bookings", no_bookings[0]) if no_bookings else None
            if no_ev:
                evidence.append(no_ev)
            movement_sum = sum((movement.amount for event in events for movement in event.cash_movements), Decimal("0"))
            if (no_bookings and opening_amount != closing_amount) or (
                    parsed_rows and movement_sum != closing_amount - opening_amount):
                issues.append(Issue(stable_id("issue", document.document_id, "balance-mismatch"),
                                    "BALANCE_MISMATCH", IssueSeverity.ERROR,
                                    "pbb Kontoauszug: Anfangssaldo plus Buchungen entspricht nicht dem Endsaldo.",
                                    evidence_id=closing_ev.evidence_id, nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
        else:
            # Ein Rechnungsabschluss belegt Zinsen und Steuerberechnung, aber keine Kontobewegung.
            interest = re.search(rf"Summe\s+Zinsen\s*:\s*(?P<amount>{AMOUNT})\s+EUR", text, re.I)
            if interest:
                interest_ev = self._evidence(document, detection, account_page, "interest_summary", interest[0])
                evidence.append(interest_ev)
                info_event_id = stable_id("event", document.document_id, "interest-summary", interest[0])
                tax_event = TaxEvent(stable_id("tax", info_event_id), info_event_id,
                                     "ACCOUNT_INTEREST_SUMMARY", gross_income=_money(interest["amount"]),
                                     currency="EUR", account_id=account_id, evidence_ids=(interest_ev.evidence_id,))
                events.append(FinancialEvent(info_event_id, document.document_id, "TAX_INFORMATION",
                                             _day(closing["date"]), tax_events=(tax_event,),
                                             evidence_ids=(interest_ev.evidence_id,)))
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, detection.plugin_id, self.metadata.version,
                              detection.handler_id, events=tuple(events), evidence=tuple(evidence),
                              issues=tuple(issues), accounts=(account,), account_balances=balances)

    def _tax_certificate(self, document, detection):
        text = document.text
        year = TAX_YEAR.search(text)
        if not year:
            year = re.search(r"Kalenderjahr\s+(?P<year>20\d{2})", text, re.I)
        day_match = LETTER_DATE.search(text)
        day = _day(day_match["date"]) if day_match else None
        evidence = []
        facts = {}
        for name, pattern in TAX_FIELDS:
            match = pattern.search(text)
            if match:
                page = next((page.number for page in document.pages if match[0] in page.text), 1)
                item = self._evidence(document, detection, page, name, match[0])
                evidence.append(item)
                facts[name] = (_money(match["amount"]), item.evidence_id)
        year_value = int(year["year"]) if year else None
        year_ev = self._evidence(document, detection, 1, "tax_year", year[0]) if year else None
        if year_ev:
            evidence.append(year_ev)
        components = tuple(TaxComponent(name.upper(), value, "EUR", (evidence_id,))
                           for name, (value, evidence_id) in facts.items()
                           if name in {"capital_gains_tax", "solidarity_surcharge", "church_tax"})
        event_id = stable_id("event", document.document_id, "annual-tax-certificate", year_value)
        tax = TaxEvent(
            stable_id("tax", event_id), event_id, "ANNUAL_TAX_CERTIFICATE", components,
            taxable_amount=facts["taxable_amount"][0] if "taxable_amount" in facts else None,
            evidence_ids=tuple(item.evidence_id for item in evidence), tax_year=year_value,
            accrual_date=day, tax_year_evidence_ids=(year_ev.evidence_id,) if year_ev else (),
            bank_id="pbb-direkt", currency="EUR",
            exemption_order_used=facts["exemption_order_used"][0] if "exemption_order_used" in facts else FieldValue.unknown().value,
            exemption_order_used_evidence_ids=(facts["exemption_order_used"][1],) if "exemption_order_used" in facts else (),
        )
        event = FinancialEvent(event_id, document.document_id, "TAX_INFORMATION", day,
                               tax_events=(tax,), evidence_ids=tuple(item.evidence_id for item in evidence))
        issues = () if year_value is not None and "taxable_amount" in facts else (
            Issue(stable_id("issue", document.document_id, "tax-fields-incomplete"),
                  "PBB_TAX_CERTIFICATE_INCOMPLETE", IssueSeverity.WARNING,
                  "Steuerjahr oder Höhe der Kapitalerträge fehlt; nicht ausgewiesene Steuerwerte bleiben unbekannt.",
                  evidence_id=year_ev.evidence_id if year_ev else (evidence[0].evidence_id if evidence else None),
                  nature=IssueNature.MISSING_INFORMATION),)
        annual = self._annual_statement(document, detection, year_value, evidence)
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, detection.plugin_id, self.metadata.version,
                              detection.handler_id, events=(event,), evidence=tuple(evidence), issues=issues,
                              annual_tax_statements=annual)

    def _annual_statement(self, document, detection, year_value, evidence):
        """pbb-Anbindung (0.67.0): Jahressummen laut Bank wie Renault/Bank of Scotland. Nur die Lage „<Bezeichnung>
        <Betrag> EUR / -Zeile n Anlage KAP-“, jeder Schlüssel genau einmal über alle Seiten (sonst unbekannt, nie 0);
        Kundennummer nur, wenn auf allen Seiten dieselbe „Kunde: n“ steht."""
        from .tax_certificate_lines import inline_rows, inline_value

        if year_value is None:
            return ()
        rows = {}
        for page in document.pages:
            for key, label, match in inline_rows(page.text):
                rows.setdefault(key, []).append((page.number, label, match))
        values = []
        for key, found in rows.items():
            if len(found) != 1:
                continue
            page_no, label, match = found[0]
            item = self._evidence(document, detection, page_no, "annual_" + key, match.group(0).strip())
            evidence.append(item)
            values.append(inline_value(key, label, match, item.evidence_id))
        if not values:
            return ()
        customers = {match.group(1) for page in document.pages for match in re.finditer(r"Kunde:\s*(\d{6,12})\b", page.text)}
        customer = next(iter(customers)) if len(customers) == 1 else MissingValue.UNKNOWN
        if len(customers) == 1:
            first = next(page for page in document.pages if re.search(r"Kunde:\s*" + customer, page.text))
            evidence.append(self._evidence(document, detection, first.number, "customer_number",
                                           re.search(r"Kunde:\s*" + customer, first.text).group(0)))
        identity = stable_id("annual-tax", "pbb-direkt", customer if len(customers) == 1 else document.document_id, year_value)
        return (AnnualTaxStatement(identity, document.document_id, "pbb-direkt", year_value, date(year_value, 1, 1),
                                   date(year_value, 12, 31), tuple(values),
                                   evidence_ids=tuple(i for value in values for i in value.evidence_ids),
                                   customer_number=customer),)

    def _tax_report(self, document, detection):
        text = document.text
        title = re.search(r"STEUERREPORT\s+(?P<start>\d{2}\.\d{2}\.\d{2,4})\s*-\s*(?P<end>\d{2}\.\d{2}\.\d{2,4})", text, re.I)
        if not title:
            raise ValueError("pbb Steuerreport-Zeitraum fehlt")
        year = int(title["end"].rsplit(".", 1)[-1])
        year = year + 2000 if year < 100 else year
        title_ev = self._evidence(document, detection, 1, "tax_period", title[0])
        rows = []
        # Reportzeilen bleiben als belegte Information erhalten; die verdichteten Jahressalden
        # haben eine eigene Spaltensemantik und werden nicht als Cashbuchungen ausgegeben.
        row_pattern = re.compile(r"^\s*(?P<day>\d{2}\.\d{2}\.\d{2})\s+(?P<kind>SSALDO|ESALDO|ZSALDO|VAP|STOPT|ZINSEN|FSA|KAUF|VK|A-DIVI|I-DIVI)\b.*$", re.I)
        for page in document.pages:
            for line_no, line in enumerate(page.text.splitlines(), 1):
                match = row_pattern.match(line)
                if not match:
                    continue
                line_ev = self._evidence(document, detection, page.number, "tax_report_row", line.strip(), line_no)
                rows.append((match, line_ev))
        evidence = [title_ev, *(item for _, item in rows)]
        events = []
        for index, (match, row_ev) in enumerate(rows):
            date_text = match["day"]
            fmt = "%d.%m.%y" if len(date_text.rsplit(".", 1)[-1]) == 2 else "%d.%m.%Y"
            report_day = datetime.strptime(date_text, fmt).date()
            event_id = stable_id("event", document.document_id, "tax-report", index, row_ev.evidence_id)
            tax = TaxEvent(stable_id("tax", event_id), event_id, "PBB_TAX_REPORT_ROW",
                           tax_year=year, bank_id="pbb-direkt", currency="EUR",
                           evidence_ids=(row_ev.evidence_id,), tax_year_evidence_ids=(title_ev.evidence_id,))
            events.append(FinancialEvent(event_id, document.document_id, "TAX_INFORMATION", report_day,
                                         tax_events=(tax,), evidence_ids=(row_ev.evidence_id,)))
        if not rows:
            issue = Issue(stable_id("issue", document.document_id, "tax-report-rows-missing"),
                          "PBB_TAX_REPORT_ROWS_UNRECOGNIZED", IssueSeverity.WARNING,
                          "Steuerreport erkannt, aber seine Detailzeilen konnten nicht sicher segmentiert werden.",
                          evidence_id=title_ev.evidence_id, nature=IssueNature.MISSING_INFORMATION)
            issues = (issue,)
        else:
            issues = ()
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, detection.plugin_id, self.metadata.version,
                              detection.handler_id, events=tuple(events), evidence=tuple(evidence), issues=issues,
                              attributes={"tax_year": str(year), "tax_period": title[0]})

    def _tax_optimization(self, document, detection):
        title = TAX_OPTIMIZATION_TITLE.search(document.text)
        total = TAX_OPTIMIZATION_TOTAL.search(document.text)
        if not title or not total:
            raise ValueError("pbb Steueroptimierung-Jahreswert fehlt")
        fields = []
        for kind, pattern in TAX_OPTIMIZATION_LINES:
            match = pattern.search(document.text)
            if match:
                page_no = next((page.number for page in document.pages if match[0] in page.text), 1)
                fields.append((kind, _money(match["amount"]),
                               self._evidence(document, detection, page_no, kind, match[0])))
        total_page = next((page.number for page in document.pages if total[0] in page.text), 1)
        total_ev = self._evidence(document, detection, total_page, "tax_optimization_total", total[0])
        year_value = int(title["year"])
        year_ev = self._evidence(document, detection, 1, "tax_year", title[0])
        date_match = LETTER_DATE.search(document.text)
        date_ev = self._evidence(document, detection, 1, "document_date", date_match[0]) if date_match else None
        transaction = TRANSACTION_NO.search(document.text)
        reference_ev = self._evidence(document, detection, 1, "transaction_reference", transaction[0]) if transaction else None
        evidence = (total_ev, year_ev, *(item for _, _, item in fields),
                    *((date_ev,) if date_ev else ()), *((reference_ev,) if reference_ev else ()))
        components = tuple(TaxComponent(f"{kind.upper()}_REFUND", amount, "EUR", (item.evidence_id,))
                           for kind, amount, item in fields)
        event_id = stable_id("event", document.document_id, "tax-optimization", year_value,
                             transaction["value"] if transaction else "")
        tax = TaxEvent(stable_id("tax", event_id), event_id, "TAX_OPTIMIZATION_REFUND", components,
                       evidence_ids=tuple(item.evidence_id for item in evidence), tax_year=year_value,
                       accrual_date=_day(date_match["date"]) if date_match else None,
                       tax_year_evidence_ids=(year_ev.evidence_id,), bank_id="pbb-direkt", currency="EUR")
        event = FinancialEvent(event_id, document.document_id, "TAX_INFORMATION",
                               _day(date_match["date"]) if date_match else None, tax_events=(tax,),
                               evidence_ids=tuple(item.evidence_id for item in evidence),
                               bank_reference=transaction["value"] if transaction else "UNKNOWN",
                               bank_reference_status="RECOGNIZED" if transaction else "MISSING",
                               bank_reference_evidence_ids=(reference_ev.evidence_id,) if reference_ev else ())
        issues = ()
        if fields and sum((amount for _, amount, _ in fields), Decimal("0")) != _money(total["amount"]):
            issues = (Issue(stable_id("issue", document.document_id, "tax-refund-total"),
                            "PBB_TAX_REFUND_COMPONENTS_MISMATCH", IssueSeverity.ERROR,
                            "Die Summe der ausgewiesenen Steuererstattungen passt nicht zum Gesamtbetrag.",
                            evidence_id=total_ev.evidence_id, nature=IssueNature.MATHEMATICAL_INCONSISTENCY),)
        elif not fields:
            issues = (Issue(stable_id("issue", document.document_id, "tax-refund-components-missing"),
                            "PBB_TAX_REFUND_COMPONENTS_MISSING", IssueSeverity.WARNING,
                            "Erstattungsbetrag erkannt; Einzelsteuerarten fehlen und bleiben unbekannt.",
                            evidence_id=total_ev.evidence_id, nature=IssueNature.MISSING_INFORMATION),)
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, detection.plugin_id, self.metadata.version,
                              detection.handler_id, events=(event,), evidence=evidence, issues=issues,
                              attributes={"tax_year": str(year_value), "tax_refund_total": total["amount"]})

    def _archive(self, document, detection):
        phrase = re.search(r"Einlagensicherung|Informationsbogen für den Einleger", document.text, re.I)
        excerpt = " ".join(phrase[0].split()) if phrase else "pbb direkt Informationsdokument"
        item = self._evidence(document, detection, 1, "document_information_type", excerpt)
        evidence, attributes, issues = [item], {"information_type":"deposit_protection"}, []
        matches = list(re.finditer(r"Garching,\s*(\d{2}\s*\.\s*\d{2}\s*\.\s*\d{4})",document.pages[0].text))
        dates = {}
        for match in matches:
            try:
                value = datetime.strptime(re.sub(r"\s","",match.group(1)),"%d.%m.%Y").date()
            except ValueError:
                continue
            dates.setdefault(value,match)
        if len(dates) == 1:
            value, match = next(iter(dates.items()))
            attributes["document_date"] = value.isoformat()
            evidence.append(self._evidence(document,detection,1,"document_date",match.group(0)))
        elif len(dates) > 1:
            issues.append(Issue(stable_id("issue",document.document_id,"dates"),"PBB_DOCUMENT_DATE_UNCLEAR",
                                IssueSeverity.WARNING,"Widersprüchliche Ausstellungsdaten; Datum bitte prüfen.",item.evidence_id))
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, detection.plugin_id, self.metadata.version,
                              detection.handler_id, evidence=tuple(evidence), issues=tuple(issues), attributes=attributes)
