"""Renault Bank direkt: Tagesgeld-/Festgeld-Kontoauszüge (Layouts A, B und C) und Festgeld-Zinsmitteilung (4.66)."""

from datetime import date, datetime
from decimal import Decimal
import re

from portman_parsers.api import (
    Account, AccountBalance, AccountFunction, AccountType, CashMovement, CashMovementType,
    CashStatus, Detection, Evidence, FieldValue, FinancialEvent, Issue, IssueNature, IssueSeverity,
    MissingValue, ParsedDocument, PdfDocument, ReviewStatus, TaxComponent, TaxEvent,
)
from portman_parsers.registry.allowlist import APPROVED_PLUGINS
from portman_parsers.utilities import stable_id


BANK = "Renault Bank direkt"
DATE = r"\d{2}\.\d{2}\.\d{4}"
DAY = r"\d{2}\.\d{2}\."
AMOUNT = r"(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}"
IBAN = re.compile(r"IBAN:\s*(?P<value>DE(?:\s*\d){20})")
BIC = re.compile(r"BIC:\s*(?P<value>[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)\b")

# Layout A (bis 2020): Großbuchstaben-Rahmen, Beträge mit nachgestelltem +/-.
A_TITLE = re.compile(r"KONTOAUSZUG\s+Nr\.\s*(?P<value>\d+/\d{4})")
A_ACCOUNT_NO = re.compile(r"Kontonummer:\s*(?P<value>\d{3}(?: ?\d{3}){2,3})")
A_CREATED = re.compile(rf"erstellt am\s+(?P<value>{DATE})")
A_OLD = re.compile(rf"ALTER\s+KONTOSTAND\s+VOM\s+(?P<date>{DATE})\s+IN\s+EUR\s+(?P<amount>{AMOUNT})(?P<sign>[+-])")
A_NEW = re.compile(rf"NEUER\s+KONTOSTAND\s+VOM\s+(?P<date>{DATE})\s+IN\s+EUR\s+(?P<amount>{AMOUNT})(?P<sign>[+-])")
A_ROW = re.compile(rf"^\s*(?P<booked>{DAY})\s+(?:Wertstellung:\s*(?P<value>{DAY})\s+)?(?P<body>\S.*?)\s+"
                   rf"(?P<amount>{AMOUNT})(?P<sign>[+-])\s*$")
A_TOTAL = re.compile(rf"GESAMTUMSATZ\s+(?P<amounts>(?:{AMOUNT}[+-]\s*)+)")
A_SIGNED = re.compile(rf"(?P<amount>{AMOUNT})(?P<sign>[+-])")
A_DETAIL_END = re.compile(r"^\s*(?:Abrechnung vom|GESAMTUMSATZ|NEUER KONTOSTAND|ALTER KONTOSTAND|_{5})")
A_INTEREST_SUM = re.compile(rf"Summe\s+Zinsen/Kontoführung\s+EUR\s+(?P<amount>{AMOUNT})(?P<sign>[+-])")

# Layout B (ab 2020): Kopfblock mit Produkt, Spalten „Bu-Tag Wert Vorgang“, Beträge mit H/S.
B_TITLE = re.compile(r"(?m)^\s*K\s?o\s?n\s?t\s?o\s?a\s?u\s?s\s?z\s?u\s?g\s*$")
B_PRODUCT = re.compile(r"(?m)^\s*(?P<value>Tagesgeld|Festgeld)\s*$")
B_CREATED = re.compile(rf"(?m)^\s*(?P<value>{DATE})\s+\d{{2}}:\d{{2}}\b")
B_STATEMENT_NO = re.compile(r"(?m)^\s*(?P<value>\d{1,3}/\d{4})\s*$")
# Erstauszug eines Kontos: „alter Kontostand“ ohne Datum.
B_OLD = re.compile(rf"alter\s+Kontostand(?:\s+vom\s+(?P<date>{DATE}))?(?:\s+(?P<amount>{AMOUNT})\s*(?P<sign>[HS]))?\s*$")
B_NEW = re.compile(rf"neuer\s+Kontostand\s+vom\s+(?P<date>{DATE})(?:\s+(?P<amount>{AMOUNT})\s*(?P<sign>[HS]))?")
B_AMOUNT_LINE = re.compile(rf"^\s*(?P<amount>{AMOUNT})\s*(?P<sign>[HS])\s*$")
B_ROW = re.compile(rf"^\s*(?P<booked>{DAY})\s+(?P<value>{DAY})\s+(?P<body>\S.*?)\s+"
                   rf"(?P<amount>{AMOUNT})\s*(?P<sign>[HS])\s*$")
B_INTEREST_DETAIL = re.compile(rf"^\s*\d+,\d+\s*%\s*Habenzins\b.*?(?P<amount>{AMOUNT})\s*(?P<sign>[HS])\s*$")
B_PREVIEW_TAX = re.compile(rf"^\s*>\s*(?P<kind>Kapitalertragsteuer|Solidaritätszuschlag|Kirchensteuer)\s+"
                           rf"(?P<amount>{AMOUNT})\s*(?P<sign>[HS])\s*$")
B_DETAIL_SKIP = re.compile(r"^\s*(?:>|Abschluss vom|für Konto|Rechnung Nr\.|USt\.)")
B_DETAIL_END = re.compile(r"^\s*(?:neuer Kontostand|alter Kontostand|Allgemeiner Hinweis)")
TAX_BASIS = re.compile(rf"EUR\s+(?P<amount>{AMOUNT})\s*-?\s*(?:Habenzins|KapSt)\b")

# Layout C (0.71.0, belegt 2014): „SALDO ALT/NEU“ ohne Datum, „Wert:“ vor dem Vorgang, IBAN ohne Doppelpunkt. Der Auszug
# über die Festgeldanlage enthält auf der Folgeseite die Vereinbarung (Laufzeit, Zinssatz).
C_TITLE = re.compile(r"(?m)^\s*K O N T O A U S Z U G\s*$")
C_IBAN = re.compile(r"(?m)^\s*IBAN\s+(?P<value>DE\d{2}(?: \d{4}){4} \d{2})\s*$")
C_BIC = re.compile(r"(?m)^\s*BIC\s+(?P<value>[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)\s*$")
C_ACCOUNT_NO = re.compile(r"(?m)^\s*Kontonummer\s+(?P<value>\d{3}(?: ?\d{3}){2,3})\s*$")
C_STATEMENT_NO = re.compile(r"(?m)^\s*Auszug\s+(?P<value>\d{1,3})\s*$")
C_CREATED = re.compile(r"(?m)^\s*Datum\s+(?P<value>\d{2}\.\d{2}\.\d{2})\s*$")
C_OLD = re.compile(rf"SALDO\s+ALT\s+EUR\s+(?P<amount>{AMOUNT})(?P<sign>[+-])")
C_NEW = re.compile(rf"SALDO\s+NEU\s+EUR\s+(?P<amount>{AMOUNT})(?P<sign>[+-])")
C_ROW = re.compile(rf"^\s*(?P<booked>{DAY})\s+(?:Wert:\s*(?P<value>{DAY})\s+)?(?P<body>\S.*?)\s+"
                   rf"(?P<amount>{AMOUNT})(?P<sign>[+-])\s*$")
C_DETAIL_END = re.compile(r"^\s*(?:SALDO\s+(?:ALT|NEU)|_{5})")
C_FIXED_TERM = re.compile(r"(?m)^\s*FESTGELD\s*$")
C_TERM = re.compile(rf"Laufzeit:\s*\d+\s+Tage\s+vom\s+(?P<start>{DATE})\s+bis\s+(?P<end>{DATE})")
C_RATE = re.compile(r"Zinssatz:\s*(?P<rate>\d+,\d+)\s*%")

# Zinsmitteilung Festgeld: Information zur Auszugsbuchung, keine eigene Bewegung.
Z_TITLE = re.compile(r"Zinsmitteilung\s+Festgeld\s+(?P<value>\d+)")
Z_BALANCE = re.compile(rf"Kontosaldo:\s*(?P<amount>{AMOUNT})\s*EUR\s+Zinssatz:\s*(?P<rate>\d+,\d+)\s*%")
Z_TERM = re.compile(rf"Laufzeit\s+von\s+(?P<start>{DATE})\s+bis\s+(?P<end>{DATE})")
Z_INTEREST = re.compile(rf"Zinsen\s+von\s+(?P<start>{DATE})\s+bis\s+(?P<end>{DATE}):\s*EUR\s+(?P<amount>{AMOUNT})")
Z_TAX = re.compile(rf"Einbehaltene\s+KapSt:\s*EUR\s+(?P<kapst>{AMOUNT})(?:\s+SolZ:\s*EUR\s+(?P<solz>{AMOUNT}))?"
                   rf"(?:\s+KiSt:\s*EUR\s+(?P<kist>{AMOUNT}))?")
Z_NEW = re.compile(rf"Kontosaldo\s+neu:\s*EUR\s+(?P<amount>{AMOUNT})")


class RenaultParseError(ValueError):
    pass


def _money(value: str) -> Decimal:
    return Decimal(value.replace(".", "").replace(",", "."))


def _date(value: str) -> date:
    return datetime.strptime(value, "%d.%m.%Y").date()


def _day(value: str, reference: date, *, nearest: bool = False) -> date:
    """TT.MM. ohne Jahr: letzter passender Tag bis zum Stichtag bzw. (nearest) der nächstgelegene."""
    day, month = int(value[:2]), int(value[3:5])
    if nearest:
        candidates = []
        for offset in (-1, 0, 1):
            try:
                candidates.append(date(reference.year + offset, month, day))
            except ValueError:  # 29.02. nur in Schaltjahren
                pass
        if not candidates:
            raise RenaultParseError(f"Ungültiges Datum {value}")
        return min(candidates, key=lambda item: abs((item - reference).days))
    year = reference.year if (month, day) <= (reference.month, reference.day) else reference.year - 1
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise RenaultParseError(f"Ungültiges Datum {value} im Auszugszeitraum") from exc


def _field(value, page, evidence):
    return FieldValue.from_pdf(value, page, evidence, review_status=ReviewStatus.UNREVIEWED)


def _kind(body: str) -> str | None:
    lower = body.casefold()
    if re.search(r"kapitalertragsteuer|kap\.\s?steuer|solid|sol\.\s?zuschl|kirchenst", lower):
        return "TAX"
    if re.search(r"zins|abschluss", lower):
        return "INTEREST"
    if re.search(r"überweisung|gutschrift|umbuchung|neuanlage|anlagebetrag|spar/fest/termingeld|fälligkeit|dauerauftrag|lastschrift", lower):
        return "TRANSFER"
    return None


def _tax_kind(body: str) -> str:
    lower = body.casefold()
    return "SOLIDARITY_SURCHARGE" if re.search(r"solid|sol\.", lower) else "CHURCH_TAX" if "kirchen" in lower else "CAPITAL_GAINS_TAX"


class RenaultPlugin:
    metadata = next(item for item in APPROVED_PLUGINS if item.plugin_id == "renault.kontoauszug")

    def detect(self, document: PdfDocument) -> tuple[Detection, ...]:
        from .document_information import detect_information
        information = detect_information(document,self.metadata)
        if information:
            return information
        text = document.text
        if BANK not in text:
            return ()
        if Z_TITLE.search(text):
            return (Detection(self.metadata.plugin_id, self.metadata.version, "zinsmitteilung",
                              "Renault Zinsmitteilung", Decimal("0.95"), "Zinsmitteilung Festgeld erkannt"),)
        if (A_TITLE.search(text) and A_NEW.search(text)) or (
                B_TITLE.search(text) and "Bu-Tag" in text and B_NEW.search(text)):
            return (Detection(self.metadata.plugin_id, self.metadata.version, "kontoauszug",
                              "Renault Kontoauszug", Decimal("0.95"), "Auszugstitel und Kontostandsrahmen erkannt"),)
        if C_TITLE.search(text) and C_IBAN.search(text) and C_CREATED.search(text) and C_OLD.search(text) and C_NEW.search(text):
            return (Detection(self.metadata.plugin_id, self.metadata.version, "kontoauszug",
                              "Renault Kontoauszug", Decimal("0.95"), "Auszug mit SALDO ALT und SALDO NEU erkannt"),)
        return ()

    def parse(self, document: PdfDocument, detection: Detection) -> ParsedDocument:
        from .document_information import is_information, parse_information
        if is_information(self.metadata,detection.handler_id):
            return parse_information(document,detection,self.metadata)
        if detection.handler_id not in {"kontoauszug", "zinsmitteilung"}:
            raise RenaultParseError("unsupported handler")
        evidence: list[Evidence] = []

        def ev(field, page, excerpt, *, line=None):
            location = f"page:{page}" if line is None else f"page:{page}:line:{line}"
            item = Evidence(stable_id("evidence", document.document_id, location, field, excerpt),
                            document.document_id, page, field, excerpt, location, document.source_hash,
                            self.metadata.plugin_id, detection.handler_id, self.metadata.version)
            evidence.append(item)
            return item.evidence_id

        def find(pattern):
            for page in document.pages:
                match = pattern.search(page.text)
                if match:
                    return page.number, match
            return None, None

        layout_c = detection.handler_id == "kontoauszug" and self._is_layout_c(document.text)
        iban_page, iban_match = find(C_IBAN if layout_c else IBAN)
        if not iban_match:
            raise RenaultParseError("IBAN nicht erkannt")
        iban = re.sub(r"\s+", "", iban_match["value"])
        account_id = stable_id("account", "renault", iban)
        if detection.handler_id == "zinsmitteilung":
            return self._interest_notice(document, detection, ev, find, evidence, iban, iban_page, iban_match, account_id)
        return self._statement(document, detection, ev, find, evidence, iban, iban_page, iban_match, account_id)

    @staticmethod
    def _is_layout_c(text):
        return bool(C_TITLE.search(text) and C_OLD.search(text) and not A_TITLE.search(text) and not B_NEW.search(text))

    def _account(self, document, ev, find, iban, iban_page, iban_match, account_id, account_type, attributes,
                 account_number=None):
        bic_page, bic = find(C_BIC if self._is_layout_c(document.text) else BIC)
        return Account(
            account_id, bank_name=_field(BANK, iban_page, ev("bank_name", iban_page, BANK)),
            account_type=_field(account_type, iban_page, ev("account_type", iban_page, account_type.value)),
            account_number=account_number or FieldValue.unknown(),
            iban=_field(iban, iban_page, ev("account_identity", iban_page, iban_match.group(0))),
            bic=_field(bic["value"], bic_page, ev("bic", bic_page, bic.group(0))) if bic else FieldValue.unknown(),
            currency=_field("EUR", iban_page, ev("currency", iban_page, "EUR")),
            attributes=attributes, functions=(FieldValue.manual(AccountFunction.SAVINGS),))

    def _statement(self, document, detection, ev, find, evidence, iban, iban_page, iban_match, account_id):
        text = document.text
        layout_a = bool(A_TITLE.search(text))
        layout_c = self._is_layout_c(text)
        old_re, new_re, row_re = ((C_OLD, C_NEW, C_ROW) if layout_c else (A_OLD, A_NEW, A_ROW) if layout_a
                                  else (B_OLD, B_NEW, B_ROW))
        lines = [(page.number, number, line) for page in document.pages
                 for number, line in enumerate(page.text.splitlines(), 1)]
        issues: list[Issue] = []

        def balance(pattern, field):
            for index, (page, number, line) in enumerate(lines):
                match = pattern.search(line)
                if not match:
                    continue
                amount, sign, excerpt = match["amount"], match["sign"], line.strip()
                if amount is None:  # Layout B: Betrag des alten Kontostands steht einige Zeilen tiefer.
                    for _, _, follow in lines[index + 1:index + 5]:
                        found = B_AMOUNT_LINE.match(follow)
                        if found:
                            amount, sign, excerpt = found["amount"], found["sign"], f"{excerpt} {follow.strip()}"
                            break
                if amount is None:
                    return None
                value = _money(amount) * (-1 if sign in {"-", "S"} else 1)
                day = _date(match["date"]) if "date" in pattern.groupindex and match["date"] else None
                return index, day, value, page, ev(field, page, excerpt, line=number)
            return None

        opening, closing = balance(old_re, "opening_balance"), balance(new_re, "closing_balance")
        if not (opening and closing):
            raise RenaultParseError("Alter oder neuer Kontostand fehlt")
        start, opening_date, opening_value, opening_page, opening_ev = opening
        end, closing_date, closing_value, closing_page, closing_ev = closing

        attributes = {}
        closing_day_page, closing_day_ev = closing_page, closing_ev
        if layout_c:  # Layout C druckt die Salden ohne Datum; der Endsaldo gilt zum Auszugsdatum.
            closing_day_page, printed_day = find(C_CREATED)
            closing_date = _date(f"{printed_day['value'][:6]}20{printed_day['value'][6:]}")
            closing_day_ev = ev("closing_date", closing_day_page, printed_day.group(0).strip())
        title_page, title = find(C_STATEMENT_NO if layout_c else A_TITLE if layout_a else B_STATEMENT_NO)
        if title:
            attributes["statement_number"] = _field(title["value"], title_page, ev("statement_number", title_page, title.group(0).strip()))
        created_page, created = find(C_CREATED if layout_c else A_CREATED if layout_a else B_CREATED)
        if created:
            attributes["statement_date"] = _field(created["value"], created_page, ev("statement_date", created_page, created.group(0).strip()))
        product_page, product = (None, None) if layout_a or layout_c else find(B_PRODUCT)
        fixed_term = bool(product and product["value"] == "Festgeld") or (layout_c and bool(C_FIXED_TERM.search(text)))
        account_type = AccountType.FESTGELD if fixed_term else AccountType.TAGESGELD
        if layout_c and fixed_term:
            term_page, term = find(C_TERM)
            if term:
                term_ev = ev("term", term_page, term.group(0))
                attributes["term_start"] = _field(_date(term["start"]), term_page, term_ev)
                attributes["term_end"] = _field(_date(term["end"]), term_page, term_ev)
            rate_page, rate = find(C_RATE)
            if rate:
                attributes["interest_rate_percent"] = _field(Decimal(rate["rate"].replace(",", ".")), rate_page,
                                                             ev("interest_rate", rate_page, rate.group(0)))
        number_page, number = find(C_ACCOUNT_NO if layout_c else A_ACCOUNT_NO) if layout_a or layout_c else (None, None)
        account_number = (_field(number["value"].replace(" ", ""), number_page,
                                 ev("account_number", number_page, number.group(0))) if number else None)
        account = self._account(document, ev, find, iban, iban_page, iban_match, account_id, account_type,
                                attributes, account_number)

        # Buchungszeilen zwischen altem und neuem Kontostand, Folgezeilen als Detail.
        rows, current, interest_details, preview_taxes, previous_page = [], None, [], [], None
        for page, number, line in lines[start + 1:end]:
            if page != previous_page:  # Seitenwechsel: Kopf/Fuß der Folgeseite gehört zu keiner Buchung.
                current, previous_page = None, page
            match = row_re.match(line)
            if match:
                current = {**match.groupdict(), "page": page, "line": number, "raw": line.strip(), "details": []}
                rows.append(current)
                continue
            if not (layout_a or layout_c):
                detail = B_INTEREST_DETAIL.match(line)
                if detail:
                    interest_details.append((current, _money(detail["amount"]) * (1 if detail["sign"] == "H" else -1)))
                    continue
                preview = B_PREVIEW_TAX.match(line)
                if preview:
                    preview_taxes.append((_tax_kind(preview["kind"]), _money(preview["amount"])))
                    continue
            if current is None or not line.strip():
                continue
            if (C_DETAIL_END if layout_c else A_DETAIL_END if layout_a else B_DETAIL_END).match(line):
                current = None
            elif layout_a or layout_c or not B_DETAIL_SKIP.match(line):
                current["details"].append(" ".join(line.split()))

        events, total = [], Decimal("0")
        tax_bookings: list[tuple[str, Decimal]] = []
        for index, row in enumerate(rows, 1):
            positive = row["sign"] in {"+", "H"}
            amount = _money(row["amount"])
            signed = amount if positive else -amount
            total += signed
            booked = _day(row["booked"], closing_date)
            try:
                value_day = _day(row["value"], booked, nearest=True) if row["value"] else booked
            except RenaultParseError:  # Zinswertstellung „30.02.“ (30/360): kein Kalendertag, bleibt unbekannt.
                value_day = MissingValue.UNKNOWN
            body = " ".join(row["body"].split())
            row_ev = ev("booking", row["page"], row["raw"], line=row["line"])
            value_ev = (row_ev,) if value_day is not MissingValue.UNKNOWN else ()
            kind = _kind(body)
            event_id = stable_id("event", account_id, booked, value_day, signed, body, index)
            cash_id = stable_id("cash", event_id)
            details = row["details"]
            counterparty = details[0] if kind == "TRANSFER" and details else MissingValue.UNKNOWN
            purpose_lines = details[1:] if kind == "TRANSFER" else details
            purpose = " ".join(purpose_lines) if purpose_lines else MissingValue.UNKNOWN
            detail_ev = (ev("booking_detail", row["page"], " | ".join(details), line=row["line"]),) if details else ()
            tax_events = ()
            if kind == "TAX":
                event_kind = "TAX_DEBIT" if not positive else "TAX_REFUND"
                movement = CashMovementType.TAX_DEBIT if not positive else CashMovementType.TAX_REFUND
                tax_kind = _tax_kind(body)
                if not positive:  # Vorschau im Abschlussblock nennt nur Belastungen, keine Erstattungen.
                    tax_bookings.append((tax_kind, amount))
                basis = TAX_BASIS.search(" ".join(details))
                tax_events = (TaxEvent(stable_id("tax", event_id), event_id, tax_kind,
                                       (TaxComponent(tax_kind, amount, "EUR"),),
                                       taxable_basis=_money(basis["amount"]) if basis else None,
                                       cash_movement_id=cash_id, evidence_ids=(row_ev, *detail_ev),
                                       tax_year=booked.year, booking_date=booked, value_date=value_day,
                                       bank_id="renault", account_id=account_id),)
            elif kind == "INTEREST":
                event_kind = "INTEREST_CREDIT" if positive else "INTEREST_DEBIT"
                movement = CashMovementType.INTEREST_CREDIT if positive else CashMovementType.INTEREST_DEBIT
            elif kind == "TRANSFER":
                event_kind, movement = "TRANSFER", CashMovementType.TRANSFER
            else:
                event_kind = "CASH_BOOKING"
                movement = CashMovementType.DEPOSIT if positive else CashMovementType.WITHDRAWAL
                issues.append(Issue(stable_id("issue", event_id, "unknown"), "UNKNOWN_BOOKING_TYPE", IssueSeverity.ERROR,
                                    f"Unbekannter Vorgang „{body}“; Betrag übernommen, Art nicht bestimmt.",
                                    evidence_id=row_ev, event_id=event_id, nature=IssueNature.MISSING_INFORMATION))
            cash = CashMovement(cash_id, event_id, signed, "EUR", CashStatus.ACTUAL, account_id=account_id,
                                movement_type=movement, evidence_ids=(row_ev,), status_evidence_ids=(row_ev,),
                                booking_date=booked, booking_date_evidence_ids=(row_ev,),
                                value_date=value_day, value_date_evidence_ids=value_ev)
            events.append(FinancialEvent(
                event_id, document.document_id, event_kind, booked, (cash,), tax_events=tax_events,
                evidence_ids=(row_ev, *detail_ev), counterparty=counterparty,
                counterparty_evidence_ids=detail_ev if counterparty is not MissingValue.UNKNOWN else (),
                purpose=purpose, purpose_evidence_ids=detail_ev if purpose is not MissingValue.UNKNOWN else (),
                value_date=value_day, value_date_evidence_ids=value_ev))

        def problem(code, message, evidence_id, severity=IssueSeverity.ERROR):
            issues.append(Issue(stable_id("issue", document.document_id, code, message), code, severity, message,
                                evidence_id=evidence_id, nature=IssueNature.MATHEMATICAL_INCONSISTENCY))

        if opening_value + total != closing_value:
            problem("BALANCE_MISMATCH", f"Alter Kontostand {opening_value} + Buchungen {total} ≠ neuer Kontostand {closing_value}.",
                    closing_ev)
        if layout_a:
            total_page, printed = find(A_TOTAL)
            if printed:
                parts = [_money(item["amount"]) * (1 if item["sign"] == "+" else -1)
                         for item in A_SIGNED.finditer(printed["amounts"])]
                if sum(parts) != total and not (len(parts) == 2 and parts[0] + parts[1] == total):
                    problem("TOTAL_MISMATCH", f"GESAMTUMSATZ {printed['amounts'].strip()} passt nicht zu den Buchungen ({total}).",
                            ev("gesamtumsatz", total_page, printed.group(0).strip()))
            sum_page, interest_sum = find(A_INTEREST_SUM)
            booked_interest = [row for row in rows if _kind(row["body"]) == "INTEREST"]
            if interest_sum and len(booked_interest) == 1:
                expected = _money(interest_sum["amount"]) * (1 if interest_sum["sign"] == "+" else -1)
                actual = _money(booked_interest[0]["amount"]) * (1 if booked_interest[0]["sign"] == "+" else -1)
                if expected != actual:
                    problem("INTEREST_DETAIL_MISMATCH", "Summe Zinsen/Kontoführung im Rechnungsabschluss ≠ Buchung.",
                            ev("interest_summary", sum_page, interest_sum.group(0)))
        else:
            for row in rows:
                parts = [value for owner, value in interest_details if owner is row]
                if parts and sum(parts) != _money(row["amount"]) * (1 if row["sign"] == "H" else -1):
                    problem("INTEREST_DETAIL_MISMATCH", "Summe der Habenzinszeilen ≠ Abschlussbuchung.",
                            ev("interest_detail", row["page"], row["raw"], line=row["line"]))
            if preview_taxes and sorted(preview_taxes) != sorted(tax_bookings):
                problem("TAX_DETAIL_MISMATCH", "Steuern im Abschlussblock ≠ gebuchte Steuerbuchungen.", closing_ev)

        balances = (
            AccountBalance(stable_id("balance", account_id, "opening", opening_date), account_id,
                           (_field(opening_date, opening_page, opening_ev) if opening_date else FieldValue.unknown()),
                           _field(opening_value, opening_page, opening_ev),
                           _field("EUR", opening_page, opening_ev), FieldValue.manual("opening")),
            AccountBalance(stable_id("balance", account_id, "closing", closing_date), account_id,
                           _field(closing_date, closing_day_page, closing_day_ev), _field(closing_value, closing_page, closing_ev),
                           _field("EUR", closing_page, closing_ev), FieldValue.manual("closing")),
        )
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, events=tuple(events), evidence=tuple(evidence),
                              issues=tuple(issues), accounts=(account,), account_balances=balances)

    def _interest_notice(self, document, detection, ev, find, evidence, iban, iban_page, iban_match, account_id):
        parts = {}
        for key, pattern in (("title", Z_TITLE), ("balance", Z_BALANCE), ("term", Z_TERM),
                             ("interest", Z_INTEREST), ("tax", Z_TAX), ("new", Z_NEW)):
            page, match = find(pattern)
            if not match:
                raise RenaultParseError(f"Zinsmitteilung: Angabe „{key}“ fehlt")
            parts[key] = (page, match, ev(key, page, match.group(0)))
        (_, balance, balance_ev), (_, interest, interest_ev) = parts["balance"], parts["interest"]
        (_, taxes, tax_ev), (_, new, new_ev), (_, term, term_ev) = parts["tax"], parts["new"], parts["term"]
        page = parts["title"][0]
        old_value, new_value = _money(balance["amount"]), _money(new["amount"])
        interest_value = _money(interest["amount"])
        withheld = {name: _money(taxes[name]) for name in ("kapst", "solz", "kist") if taxes[name]}
        attributes = {
            "fixed_term_number": _field(parts["title"][1]["value"], page, parts["title"][2]),
            "interest_rate_percent": _field(Decimal(balance["rate"].replace(",", ".")), page, balance_ev),
            "term_start": _field(_date(term["start"]), page, term_ev),
            "term_end": _field(_date(term["end"]), page, term_ev),
            "interest_amount": _field(interest_value, page, interest_ev),
            "balance_before": _field(old_value, page, balance_ev),
            "interest_start": _field(_date(interest["start"]), page, interest_ev),
            **{f"withheld_{name}": _field(value, page, tax_ev) for name, value in withheld.items()},
        }
        account = self._account(document, ev, find, iban, iban_page, iban_match, account_id,
                                AccountType.FESTGELD, attributes)
        issues = []
        if old_value + interest_value - sum(withheld.values()) != new_value:
            issues.append(Issue(stable_id("issue", document.document_id, "INTEREST_NOTICE_MISMATCH"),
                                "INTEREST_NOTICE_MISMATCH", IssueSeverity.ERROR,
                                "Kontosaldo + Zinsen − Steuern ≠ Kontosaldo neu.", evidence_id=new_ev,
                                nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
        end = _date(interest["end"])
        # Nur der neue Saldo als Kontostand: ohne eigene Bewegung wäre ein Anfangssaldo nicht abstimmbar.
        balances = (
            AccountBalance(stable_id("balance", account_id, "closing", end), account_id,
                           _field(end, page, interest_ev), _field(new_value, page, new_ev),
                           _field("EUR", page, new_ev), FieldValue.manual("closing")),
        )
        # Zweitbeleg: die Bewegung steht im Festgeld-Kontoauszug, daher keine Ereignisse.
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, events=(), evidence=tuple(evidence),
                              issues=tuple(issues), accounts=(account,), account_balances=balances)
