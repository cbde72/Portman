"""Chase (J.P. Morgan SE) Tagesgeld-Kontoauszug (Parserauftrag 4.76).

Der Auszug druckt je Buchung Datum, Beschreibung (Gegenpartei, Gegenkonto-IBAN, Verwendungszweck), Betrag und den
laufenden Kontostand. Jede Buchung wird gegen den laufenden Kontostand, die Saldenkette und die Übersicht geprüft;
Abweichungen werden gemeldet, nicht korrigiert.

0.72.0: Chase schreibt Zinsen netto gut und nennt die einbehaltenen Steuern nur als Folgezeilen („Steuerabzüge:“).
0.72.1: Fehlt die Zeile des Solidaritätszuschlags, wird das gemeldet statt als vollständiger Abzug übernommen.
"""

from datetime import date, timedelta
from decimal import Decimal
import re

from portman_parsers.api import (
    Account, AccountBalance, AccountFunction, AccountType, CashMovement, CashMovementType, CashStatus, Detection,
    Evidence, FieldValue, FinancialEvent, Issue, IssueNature, IssueSeverity, MissingValue, ParsedDocument, PdfDocument,
    TaxComponent, TaxEvent,
)
from portman_parsers.registry.allowlist import APPROVED_PLUGINS
from portman_parsers.utilities import stable_id

AMOUNT = r"\d{1,3}(?:\.\d{3})*,\d{2}"
MONTHS = {"jan": 1, "feb": 2, "mär": 3, "mrz": 3, "apr": 4, "mai": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9,
          "okt": 10, "nov": 11, "dez": 12}
LONG_DATE = r"\d{1,2}\.\s*[A-Za-zÄÖÜäöü]+\.?\s+\d{4}"
TITLE = re.compile(r"Kontoauszug\s*[–-]\s*Chase(?P<product>[^\n]*)", re.I)
BANK = re.compile(r"CHASDEF2|J\.\s*P\.\s*Morgan\s+SE", re.I)
IBAN = re.compile(r"^IBAN:\s*(?P<iban>DE(?:\s*\d){20})\s*$", re.M)
PERIOD = re.compile(rf"Zeitraum:\s*(?P<start>{LONG_DATE})\s*[–-]\s*(?P<end>{LONG_DATE})", re.I)
OPENING = re.compile(rf"^Startsaldo:\s*(?P<amount>-?{AMOUNT})\s*€", re.M)
CLOSING = re.compile(rf"^Endsaldo:\s*(?P<amount>-?{AMOUNT})\s*€", re.M)
CREDITS = re.compile(rf"^Kontogutschriften:\s*\+?(?P<amount>{AMOUNT})\s*€", re.M)
DEBITS = re.compile(rf"^Kontobelastungen:\s*-?(?P<amount>{AMOUNT})\s*€", re.M)
TABLE_HEADER = re.compile(r"^Datum\s+Beschreibung\s+Betrag\s+Kontostand\s*$")
ROW_START = re.compile(rf"^(?P<date>{LONG_DATE})\s+(?P<text>.+)$")
AMOUNT_LINE = re.compile(rf"^(?P<sign>[+-])(?P<amount>{AMOUNT})\s*€\s+(?P<balance>-?{AMOUNT})\s*€$")
MARKER = re.compile(rf"^(?P<label>Startsaldo|Endsaldo)\s+(?P<amount>-?{AMOUNT})\s*€$")
COUNTERPARTY_IBAN = re.compile(r"^IBAN:\s*(?P<iban>[A-Z]{2}(?:\s*[0-9A-Z]){13,32})$")
PAGE_FOOTER = re.compile(r"^Seite\s+\d+\s+von\s+\d+$")
SECTION_END = re.compile(r"^Zinsen$")
TAX_HEADER = re.compile(r"^Steuerabz[uü]g", re.I)
TAX_LINE = re.compile(rf"^(?P<amount>{AMOUNT})\s*€\s+(?P<label>\S.*)$")
TAX_KINDS = ((re.compile(r"^Kapitalertrags?steuer$", re.I), "CAPITAL_GAINS_TAX"),
             (re.compile(r"^Solidaritätszuschlag$", re.I), "SOLIDARITY_SURCHARGE"),
             (re.compile(r"^Kirchensteuer$", re.I), "CHURCH_TAX"))


def _money(value: str) -> Decimal:
    negative = value.startswith("-")
    amount = Decimal(value.lstrip("-").replace(".", "").replace(",", "."))
    return -amount if negative else amount


def _date(value: str) -> date | None:
    match = re.fullmatch(r"(?P<day>\d{1,2})\.\s*(?P<month>[A-Za-zÄÖÜäöü]+)\.?\s+(?P<year>\d{4})", value.strip())
    if not match:
        return None
    month = MONTHS.get(match["month"][:3].casefold())
    if month is None:
        return None
    try:
        return date(int(match["year"]), month, int(match["day"]))
    except ValueError:
        return None


def _field(value, page: int, evidence_id: str):
    return FieldValue.from_pdf(value, page, evidence_id)


def _kind(first_line: str, amount: Decimal) -> tuple[str, CashMovementType]:
    text = first_line.casefold()
    if text.startswith(("von ", "an ")):
        return "TRANSFER", CashMovementType.TRANSFER
    if "zins" in text:
        return ("INTEREST_CREDIT", CashMovementType.INTEREST_CREDIT) if amount >= 0 else \
               ("INTEREST_DEBIT", CashMovementType.INTEREST_DEBIT)
    if "steuer" in text or "solidarit" in text:
        return ("TAX_REFUND", CashMovementType.TAX_REFUND) if amount >= 0 else ("TAX_DEBIT", CashMovementType.TAX_DEBIT)
    return "CASH_BOOKING", CashMovementType.DEPOSIT if amount >= 0 else CashMovementType.WITHDRAWAL


def _withheld_taxes(details) -> tuple[tuple[str, Decimal], ...] | None:
    """Steuerarten und Beträge nach „Steuerabzüge:“; leer ohne Steuerangabe, None bei nicht sicher lesbarer Angabe."""
    header = next((index for index, line in enumerate(details) if TAX_HEADER.match(line)), None)
    if header is None:
        return None if any("steuer" in line.casefold() or "solidarit" in line.casefold() for line in details) else ()
    found = []
    for line in details[header + 1:]:
        match = TAX_LINE.match(line)
        kind = next((kind for pattern, kind in TAX_KINDS if pattern.match(match["label"].strip())), None) if match else None
        if kind is None or any(kind == known for known, _amount in found):
            return None
        found.append((kind, _money(match["amount"])))
    # 0.72.1: Chase druckt beide Zeilen immer, auch mit 0,00 €; fehlt eine, wurde der Auszug nicht vollständig gelesen.
    return tuple(found) if {"CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE"} <= {kind for kind, _amount in found} else None


class ChasePlugin:
    metadata = next(item for item in APPROVED_PLUGINS if item.plugin_id == "chase.kontoauszug")

    def detect(self, document: PdfDocument) -> tuple[Detection, ...]:
        text = document.text
        if not (TITLE.search(text) and BANK.search(text) and OPENING.search(text) and CLOSING.search(text)):
            return ()
        return (Detection(self.metadata.plugin_id, self.metadata.version, "kontoauszug", "Chase Kontoauszug",
                          Decimal("0.98"), "Chase Kontoauszug erkannt"),)

    def parse(self, document: PdfDocument, detection: Detection) -> ParsedDocument:
        if detection.handler_id != "kontoauszug":
            raise ValueError("unsupported Chase handler")
        return self._statement(document, detection)

    def _evidence(self, document, detection, page_no, field, excerpt, line_no=None):
        location = f"page:{page_no}" if line_no is None else f"page:{page_no}:line:{line_no}"
        return Evidence(stable_id("evidence", document.document_id, location, field, excerpt),
                        document.document_id, page_no, field, excerpt, location,
                        document.source_hash, detection.plugin_id, detection.handler_id, self.metadata.version)

    def _page_of(self, document, needle, default=1):
        return next((page.number for page in document.pages if needle in page.text), default)

    def _issue(self, document, code, message, evidence_id, nature, key=None):
        return Issue(stable_id("issue", document.document_id, key or code), code, IssueSeverity.ERROR, message,
                     evidence_id=evidence_id, nature=nature)

    def _statement(self, document, detection):
        text = document.text
        title, iban_match, period = TITLE.search(text), IBAN.search(text), PERIOD.search(text)
        opening, closing = OPENING.search(text), CLOSING.search(text)
        start_day = _date(period["start"]) if period else None
        end_day = _date(period["end"]) if period else None
        if not (iban_match and start_day and end_day):
            raise ValueError("Chase Kontoidentität oder Zeitraum fehlen")
        iban = re.sub(r"\s+", "", iban_match["iban"])
        account_id = stable_id("account", self.metadata.plugin_id, iban)
        first_page = self._page_of(document, iban_match[0])
        account_ev = self._evidence(document, detection, first_page, "account_identity", iban_match[0])
        title_ev = self._evidence(document, detection, self._page_of(document, title[0]), "account_type", title[0])
        period_ev = self._evidence(document, detection, self._page_of(document, period[0]), "statement_period", period[0])
        opening_ev = self._evidence(document, detection, self._page_of(document, opening[0]), "opening_balance", opening[0])
        closing_ev = self._evidence(document, detection, self._page_of(document, closing[0]), "closing_balance", closing[0])
        currency_ev = self._evidence(document, detection, opening_ev.page_number, "currency", "€")
        evidence = [account_ev, title_ev, period_ev, opening_ev, closing_ev, currency_ev]
        account_type = AccountType.TAGESGELD if "tagesgeld" in title["product"].casefold() else AccountType.OTHER
        account = Account(account_id,
                          bank_name=_field("Chase", first_page, account_ev.evidence_id),
                          account_type=_field(account_type, title_ev.page_number, title_ev.evidence_id),
                          iban=_field(iban, first_page, account_ev.evidence_id),
                          currency=_field("EUR", currency_ev.page_number, currency_ev.evidence_id),
                          functions=(FieldValue.manual(AccountFunction.SAVINGS),))
        opening_amount, closing_amount = _money(opening["amount"]), _money(closing["amount"])
        # Der Startsaldo steht vor den Buchungen des ersten Tages: Stand am Ende des Vortags (wie „alter Kontostand vom“
        # anderer Banken); sonst fielen Buchungen des ersten Tages aus der Saldenkette.
        opening_day = start_day - timedelta(days=1)
        balances = (
            AccountBalance(stable_id("balance", account_id, "opening", opening_day), account_id,
                           _field(opening_day, period_ev.page_number, period_ev.evidence_id),
                           _field(opening_amount, opening_ev.page_number, opening_ev.evidence_id),
                           _field("EUR", currency_ev.page_number, currency_ev.evidence_id), FieldValue.manual("opening")),
            AccountBalance(stable_id("balance", account_id, "closing", end_day), account_id,
                           _field(end_day, period_ev.page_number, period_ev.evidence_id),
                           _field(closing_amount, closing_ev.page_number, closing_ev.evidence_id),
                           _field("EUR", currency_ev.page_number, currency_ev.evidence_id), FieldValue.manual("closing")),
        )
        rows, unparsed = self._rows(document)
        issues, events = [], []
        running = opening_amount
        for index, row in enumerate(rows):
            lines = row["lines"]
            excerpt = "\n".join(line for _no, line in lines)
            row_ev = self._evidence(document, detection, row["page"], "booking", excerpt, lines[0][0])
            evidence.append(row_ev)
            amount, booking_day = row["amount"], row["date"]
            running += amount
            if running != row["balance"]:
                issues.append(self._issue(document, "CHASE_RUNNING_BALANCE_MISMATCH",
                                          "Chase Kontoauszug: laufender Kontostand passt nicht zur Buchung.",
                                          row_ev.evidence_id, IssueNature.MATHEMATICAL_INCONSISTENCY, f"running-{index}"))
                running = row["balance"]
            first, details = row["first"], row["details"]
            kind, move_type = _kind(first, amount)
            party = re.match(r"^(?:Von|An)\s+(?P<name>.+)$", first)
            counterparty = party["name"].strip() if party else MissingValue.UNKNOWN
            purpose_lines = [line for line in details if not COUNTERPARTY_IBAN.match(line)]
            purpose = " ".join(purpose_lines) if purpose_lines else (MissingValue.UNKNOWN if party else first)
            event_id = stable_id("event", account_id, booking_day, excerpt, amount, index)
            cash = CashMovement(stable_id("cash", event_id), event_id, amount, "EUR", CashStatus.ACTUAL,
                                account_id=account_id, movement_type=move_type, evidence_ids=(row_ev.evidence_id,),
                                status_evidence_ids=(row_ev.evidence_id,), booking_date=booking_day,
                                booking_date_evidence_ids=(row_ev.evidence_id,))
            taxes = ()
            if kind == "INTEREST_CREDIT":
                withheld = _withheld_taxes(details)
                if withheld is None:
                    issues.append(Issue(stable_id("issue", document.document_id, "CHASE_TAX_UNRECOGNIZED", index),
                                        "CHASE_TAX_UNRECOGNIZED", IssueSeverity.WARNING,
                                        "Die Steuerabzüge einer Chase-Zinsgutschrift konnten nicht sicher gelesen werden; "
                                        "der Betrag ist übernommen, die Steuer fehlt.", evidence_id=row_ev.evidence_id,
                                        event_id=event_id, nature=IssueNature.MISSING_INFORMATION))
                elif withheld:
                    # Gutschrift ist netto: Ertrag vor Steuern = Gutschrift + gedruckte Abzüge.
                    proof, deducted = (row_ev.evidence_id,), sum((value for _kind, value in withheld), Decimal("0"))
                    taxes = (TaxEvent(
                        stable_id("tax", event_id), event_id, "INTEREST_TAX",
                        tuple(TaxComponent(tax_kind, value, "EUR", proof) for tax_kind, value in withheld),
                        cash_movement_id=cash.movement_id, account_id=account_id, bank_id="chase",
                        booking_date=booking_day, tax_year=booking_day.year, accrual_date=booking_day,
                        gross_income=amount + deducted, assessment_basis=amount + deducted, actually_withheld_tax=deducted,
                        evidence_ids=proof, assessment_basis_evidence_ids=proof, tax_year_evidence_ids=proof,
                        accrual_date_evidence_ids=proof),)
            events.append(FinancialEvent(
                event_id, document.document_id, kind, booking_day, cash_movements=(cash,), tax_events=taxes,
                evidence_ids=(row_ev.evidence_id,),
                counterparty=counterparty, counterparty_evidence_ids=(row_ev.evidence_id,) if party else (),
                purpose=purpose, purpose_evidence_ids=(row_ev.evidence_id,) if purpose is not MissingValue.UNKNOWN else ()))
        for page_no, line_no, line in unparsed[:1]:
            issue_ev = self._evidence(document, detection, page_no, "unparsed_booking", line, line_no)
            evidence.append(issue_ev)
            issues.append(self._issue(document, "CHASE_BOOKING_ROW_UNRECOGNIZED",
                                      "Eine Chase-Buchungszeile konnte nicht sicher ausgewertet werden.",
                                      issue_ev.evidence_id, IssueNature.MISSING_INFORMATION))
        total = sum((row["amount"] for row in rows), Decimal("0"))
        if opening_amount + total != closing_amount:
            issues.append(self._issue(document, "BALANCE_MISMATCH",
                                      "Chase Kontoauszug: Startsaldo plus Buchungen entspricht nicht dem Endsaldo.",
                                      closing_ev.evidence_id, IssueNature.MATHEMATICAL_INCONSISTENCY))
        credits, debits = CREDITS.search(text), DEBITS.search(text)
        if credits and debits:
            summary_ev = self._evidence(document, detection, opening_ev.page_number, "statement_summary",
                                        f"{credits[0]}\n{debits[0]}")
            evidence.append(summary_ev)
            credit_sum = sum((row["amount"] for row in rows if row["amount"] > 0), Decimal("0"))
            debit_sum = -sum((row["amount"] for row in rows if row["amount"] < 0), Decimal("0"))
            if credit_sum != _money(credits["amount"]) or debit_sum != _money(debits["amount"]):
                issues.append(self._issue(document, "CHASE_SUMMARY_MISMATCH",
                                          "Chase Kontoauszug: Summe der Gutschriften bzw. Belastungen weicht von der "
                                          "Übersicht ab.", summary_ev.evidence_id, IssueNature.MATHEMATICAL_INCONSISTENCY))
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, detection.plugin_id, self.metadata.version,
                              detection.handler_id, events=tuple(events), evidence=tuple(evidence),
                              issues=tuple(issues), accounts=(account,), account_balances=balances)

    @staticmethod
    def _rows(document):
        """Buchungsblöcke der Transaktionsübersicht: Datum + Beschreibung, Folgezeilen, Betragszeile."""
        rows, unparsed = [], []
        current = None
        done = False
        for page in document.pages:
            in_table = False
            for line_no, raw in enumerate(page.text.splitlines(), 1):
                line = raw.strip()
                if done:
                    break
                if TABLE_HEADER.match(line):
                    in_table = True
                    continue
                if not in_table or not line or PAGE_FOOTER.match(line):
                    continue
                if SECTION_END.match(line):
                    done = True
                    break
                start = ROW_START.match(line)
                if start and _date(start["date"]) is not None:
                    if current is not None:
                        unparsed.append((current["page"], *current["lines"][0]))
                    body = start["text"].strip()
                    marker = MARKER.match(body)
                    if marker or body.startswith("Kontoeröffnung"):
                        current = None
                        continue
                    current = {"page": page.number, "date": _date(start["date"]), "first": body, "details": [],
                               "lines": [(line_no, line)]}
                    continue
                if current is None:
                    # Folgezeile einer Sonderzeile (z. B. Uhrzeit der Kontoeröffnung).
                    if re.fullmatch(r"\d{1,2}:\d{2}\s+Uhr", line):
                        continue
                    unparsed.append((page.number, line_no, line))
                    continue
                current["lines"].append((line_no, line))
                amount = AMOUNT_LINE.match(line)
                if amount:
                    value = _money(amount["amount"])
                    current.update(amount=-value if amount["sign"] == "-" else value, balance=_money(amount["balance"]))
                    rows.append(current)
                    current = None
                else:
                    current["details"].append(line)
            if current is not None and not done:
                # Eine Buchung endet nie über den Seitenwechsel; sonst nicht sicher auswertbar.
                unparsed.append((current["page"], *current["lines"][0]))
                current = None
        return rows, unparsed
