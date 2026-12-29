"""Independent Bank of Scotland Tagesgeld/Festgeld statement parser."""

from datetime import datetime
from decimal import Decimal
import re

from portman_parsers.api import (
    Account, AccountBalance, AccountFunction, AccountType, CashMovement, CashMovementType,
    CashStatus, Detection, Evidence, ExchangeRate, FeeEffect, FeeEvent, FieldValue, FinancialEvent,
    Issue, IssueNature, IssueSeverity, MissingValue, ParsedDocument, PdfDocument, ReviewStatus,
    TaxComponent, TaxEvent,
)
from portman_parsers.registry.allowlist import APPROVED_PLUGINS
from portman_parsers.utilities import stable_id


DATE = r"\d{2}\.\d{2}\.\d{4}"
AMOUNT = r"(?:\d{1,3}(?:\.\d{3})*|\d+),\d{2}"
HEADER = re.compile(r"Buchungstag\s+Wertstellung\s+Beschreibung\s+(?:Soll|Belastungen)\s+(?:Haben|Gutschriften)", re.I)
ROW = re.compile(rf"^\s*(?P<booked>{DATE})\s+(?P<value>{DATE})\s+(?P<body>.*?)\s+(?P<amount>{AMOUNT})\s*$")
ROW_START = re.compile(rf"^\s*{DATE}\s+{DATE}(?:\s+|$)")
TOTALS = re.compile(rf"Gesamtsummen?\s+in\s+Euro:\s*(?P<debit>{AMOUNT})\s+(?P<credit>{AMOUNT})", re.I)
OLD = re.compile(rf"Alter\s+Saldo:\s*(?P<value>-?{AMOUNT})", re.I)
NEW = re.compile(rf"Neuer\s+Saldo:\s*(?P<value>-?{AMOUNT})", re.I)
STATEMENT_DATE = re.compile(rf"Datum:\s*(?P<value>{DATE})", re.I)
IBAN = re.compile(r"IBAN:\s*(?P<value>DE(?:\s*\d){20})", re.I)
ACCOUNT_NO = re.compile(r"Kontonummer:\s*(?P<value>\d+)", re.I)
BIC = re.compile(r"BIC:\s*(?P<value>[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)", re.I)
HOLDER = re.compile(r"Kontoinhaber(?:in)?:\s*(?P<value>[^\n]+)", re.I)
STATEMENT_NO = re.compile(r"Auszugsnummer:\s*(?P<value>\S+)", re.I)
COUNTERPARTY = re.compile(
    r"(?:Auftraggeber|Empfänger|Zahlungsempfänger)\s*:\s*(?P<value>.+?)"
    r"(?=\s+(?:Auftraggeber|Empfänger|Zahlungsempfänger|Verwendungszweck|Zahlungsreferenz)\s*:|$)", re.I)
PURPOSE = re.compile(
    r"(?:Verwendungszweck|Zahlungsreferenz)\s*:\s*(?P<value>.+?)"
    r"(?=\s+(?:Auftraggeber|Empfänger|Zahlungsempfänger|Verwendungszweck|Zahlungsreferenz)\s*:|$)", re.I)
EXPLICIT_EXCHANGE_RATE = re.compile(
    r"(?<!\w)1\s+(?P<base>[A-Z]{3})\s*(?:=|entspricht)\s*"
    r"(?P<rate>(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?)\s*(?P<quote>[A-Z]{3})(?!\w)", re.I)


class BankOfScotlandParseError(ValueError):
    pass


def _date(value: str):
    return datetime.strptime(value, "%d.%m.%Y").date()


def _money(value: str) -> Decimal:
    return Decimal(value.replace(".", "").replace(",", "."))


def _sign_hint(description: str) -> int | None:
    value = description.casefold()
    if re.search(r"überweisung.*referenzkonto|lastschrift|kap\.ertr\.st\.", value):
        return -1
    if "einzug referenzkonto" in value or "prämie" in value:
        return 1
    if re.search(r"zins|gutschrift|einlage|bonuszins|habenzins", value):
        return 1
    if re.search(r"steuer|kapst|abgeltung|soli|solidarit|kirchensteuer|gebühr|entgelt", value):
        return -1
    return None


def _rate(value: str) -> Decimal:
    if "," in value:
        return Decimal(value.replace(".", "").replace(",", "."))
    return Decimal(value)


def _field(value, page, evidence):
    return FieldValue.from_pdf(value, page, evidence, review_status=ReviewStatus.UNREVIEWED)


# Suchbudget je Auszug. Ein abgebrochener Eindeutigkeitsnachweis liefert keine Vorzeichen.
MAX_SIGN_STATES = 20_000


def _resolve_signs(signs, amounts, delta, debit_total=None):
    unknown = [i for i, sign in enumerate(signs) if sign is None]
    target = delta - sum(amount * sign for amount, sign in zip(amounts, signs) if sign is not None)
    if not unknown:
        return None if target == 0 else "BALANCE_MISMATCH"
    if debit_total is not None:
        # Gedruckte Soll-/Haben-Summen disambiguieren Zeilen, deren PDF-Textextraktion
        # die Spalten verloren hat. Der Saldo bleibt eine unabhängige Gegenprobe.
        known_debit = sum(amount for amount, sign in zip(amounts, signs) if sign == -1)
        remaining_debit = debit_total - known_debit
        if remaining_debit < 0:
            return "BALANCE_MISMATCH"
        states: dict[int, list[tuple[int, ...]]] = {0: [()]}
        for index in unknown:
            cents = int(amounts[index] * 100)
            updated = {value: list(paths) for value, paths in states.items()}
            for value, paths in states.items():
                new_value = value + cents
                for path in paths:
                    bucket = updated.setdefault(new_value, [])
                    if len(bucket) < 2:
                        bucket.append((*path, index))
            if len(updated) > MAX_SIGN_STATES:
                return "BOOKING_DIRECTION_LIMIT"
            states = updated
        matches = states.get(int(remaining_debit * 100), [])
        if not matches:
            return "BALANCE_MISMATCH"
        if len(matches) > 1:
            return "BOOKING_DIRECTION_AMBIGUOUS"
        debit_rows = set(matches[0])
        for index in unknown:
            signs[index] = -1 if index in debit_rows else 1
        return None if sum(amount * sign for amount, sign in zip(amounts, signs)) == delta else "BALANCE_MISMATCH"
    unknown.sort(key=lambda i: amounts[i], reverse=True)
    remaining = sum(amounts[i] for i in unknown)
    if abs(target) > remaining:
        return "BALANCE_MISMATCH"
    if amounts[unknown[-1]] > 0 and abs(target) == remaining:
        for i in unknown:
            signs[i] = 1 if target > 0 else -1
        return None
    if len(unknown) > 64:
        return "BOOKING_DIRECTION_LIMIT"
    # Größte Beträge zuerst. Ein Zweig entfällt, sobald die Restsumme nicht ausreicht.
    stack = [(0, target, remaining, ())]
    solution = None
    for _ in range(MAX_SIGN_STATES):
        if not stack:
            break
        depth, needed, rest, path = stack.pop()
        if abs(needed) > rest:
            continue
        if depth == len(unknown):
            if solution is not None:
                return "BOOKING_DIRECTION_AMBIGUOUS"
            solution = path
            continue
        amount = amounts[unknown[depth]]
        for sign in (-1, 1):
            stack.append((depth + 1, needed - sign * amount, rest - amount, path + (sign,)))
    if stack:
        return "BOOKING_DIRECTION_LIMIT"
    if solution is None:
        return "BALANCE_MISMATCH"
    for i, sign in zip(unknown, solution):
        signs[i] = sign
    return None


class BankOfScotlandPlugin:
    metadata = next(item for item in APPROVED_PLUGINS
                    if item.plugin_id == "user.bank-of-scotland-kontoauszug")

    def detect(self, document: PdfDocument) -> tuple[Detection, ...]:
        # BoS-Anbindung (0.67.0): Der Kontoauszug zuerst – sein Fußtext „Weitere Informationen zur Einlagensicherung …“
        # traf sonst das Muster der Einlagensicherungsinformation, und echte Auszüge blieben ohne Buchungen.
        text = document.text
        if re.search(r"Bank of Scotland|Lloyds Bank GmbH", text, re.I) and HEADER.search(text) \
                and re.search(r"RECHNUNGSABSCHLUSS", text, re.I):
            return (Detection(self.metadata.plugin_id, self.metadata.version, "kontoauszug",
                              "Bank of Scotland Kontoauszug", Decimal("0.95"),
                              "Bank, Rechnungsabschluss und Buchungstabelle erkannt"),)
        from .document_information import detect_information
        return detect_information(document,self.metadata)

    def parse(self, document: PdfDocument, detection: Detection) -> ParsedDocument:
        from .document_information import is_information, parse_information
        if is_information(self.metadata,detection.handler_id):
            return parse_information(document,detection,self.metadata)
        if detection.handler_id != "kontoauszug":
            raise BankOfScotlandParseError("unsupported handler")
        text = document.text
        iban_match, number_match = IBAN.search(text), ACCOUNT_NO.search(text)
        if not (iban_match or number_match):
            raise BankOfScotlandParseError("Weder IBAN noch Kontonummer erkannt")
        old, new, statement_day = OLD.search(text), NEW.search(text), STATEMENT_DATE.search(text)
        if not (old and new and statement_day):
            raise BankOfScotlandParseError("Anfangssaldo, Endsaldo oder Auszugsdatum fehlt")
        identity = re.sub(r"\s+", "", iban_match.group("value")) if iban_match else number_match.group("value")
        account_id = stable_id("account", "bank-of-scotland", identity)
        evidence = []

        def ev(field, page, excerpt, *, line=None):
            location = f"page:{page}" if line is None else f"page:{page}:line:{line}"
            item = Evidence(stable_id("evidence", document.document_id, page if line is None else location, field, excerpt),
                            document.document_id, page, field, excerpt, location,
                            document.source_hash, self.metadata.plugin_id, detection.handler_id,
                            self.metadata.version)
            evidence.append(item)
            return item.evidence_id

        header_page = next(page.number for page in document.pages
                           if (IBAN.search(page.text) or ACCOUNT_NO.search(page.text)))
        bank_ev = ev("bank_name", header_page, "Bank of Scotland")
        id_ev = ev("account_identity", header_page, identity)
        type_value = AccountType.FESTGELD if re.search(r"Festgeld", text, re.I) else AccountType.TAGESGELD
        type_ev = ev("account_type", header_page, type_value.value)
        attributes = {}
        for key, pattern in (("statement_date", STATEMENT_DATE), ("statement_number", STATEMENT_NO)):
            match = pattern.search(text)
            if match:
                attributes[key] = _field(match.group("value"), header_page,
                                         ev(key, header_page, match.group(0)))
        account = Account(
            account_id, bank_name=_field("Bank of Scotland", header_page, bank_ev),
            account_type=_field(type_value, header_page, type_ev),
            account_number=_field(number_match.group("value"), header_page, id_ev) if number_match else FieldValue.unknown(),
            iban=_field(identity, header_page, id_ev) if iban_match else FieldValue.unknown(),
            bic=_field(BIC.search(text).group("value"), header_page,
                       ev("bic", header_page, BIC.search(text).group(0))) if BIC.search(text) else FieldValue.unknown(),
            currency=_field("EUR", header_page, ev("currency", header_page, "EUR")),
            holder_name=_field(HOLDER.search(text).group("value").strip(), header_page,
                               ev("holder", header_page, HOLDER.search(text).group(0))) if HOLDER.search(text) else FieldValue.unknown(),
            attributes=attributes,
            functions=(FieldValue.manual(AccountFunction.SAVINGS),))
        rows = []
        for page in document.pages:
            if not HEADER.search(page.text):
                if any(ROW.match(line) for line in page.text.splitlines()):
                    raise BankOfScotlandParseError(f"Seite {page.number}: Buchungszeile ohne Tabellenkopf")
                continue
            has_balance_columns = False
            pending: tuple[int, str] | None = None

            def flush_pending() -> None:
                nonlocal pending
                if pending is None:
                    return
                line_no, raw = pending
                raw = re.sub(r"\s+Seite\s+\d+\s+von\s+\d+\s*$", "", raw, flags=re.I)
                match = ROW.match(" ".join(raw.split()))
                if match:
                    sign = None
                    cells = [cell.strip() for cell in raw.split("\t")]
                    if has_balance_columns and len(cells) == 5:
                        if cells[-2:] == [match["amount"], ""]:
                            sign = -1
                        elif cells[-2:] == ["", match["amount"]]:
                            sign = 1
                    if sign is None:
                        sign = _sign_hint(match["body"])
                    rows.append({**match.groupdict(), "sign": sign, "page": page.number,
                                 "line": line_no, "raw": " ".join(raw.split())})
                pending = None

            for line_no, line in enumerate(page.text.splitlines(), 1):
                cells = [cell.strip() for cell in line.split("\t")]
                if HEADER.search(line):
                    has_balance_columns = (len(cells) == 5 and
                                           cells[-2].casefold() in {"soll", "belastungen"} and
                                           cells[-1].casefold() in {"haben", "gutschriften"})
                if ROW_START.match(line):
                    flush_pending()
                    pending = (line_no, line.strip())
                elif pending is not None:
                    if re.search(r"Gesamtsummen?\s+in\s+Euro|\*{3}\s*RECHNUNGSABSCHLUSS", line, re.I):
                        flush_pending()
                    elif line.strip():
                        pending = (pending[0], f"{pending[1]} {line.strip()}")
            flush_pending()
        opening, closing = _money(old.group("value")), _money(new.group("value"))
        amounts = [_money(row["amount"]) for row in rows]
        selected_signs = [row["sign"] for row in rows]
        totals = tuple(TOTALS.finditer(text))
        debit_total = _money(totals[0]["debit"]) if len(totals) == 1 else None
        if debit_total is not None and debit_total + _money(totals[0]["credit"]) != sum(amounts):
            debit_total = None
        problem = _resolve_signs(selected_signs, amounts, closing - opening, debit_total)
        events, fees, issues = [], [], []
        for index, (row, amount, sign) in enumerate(zip(rows, amounts, selected_signs), 1):
            row_ev = ev("booking", row["page"], row["raw"], line=row["line"])
            if sign is None:
                events.append(FinancialEvent(stable_id("event", document.document_id, "unresolved", index),
                                             document.document_id, "CASH_BOOKING", _date(row["booked"]),
                                             evidence_ids=(row_ev,)))
                continue
            signed = amount * sign
            description = " ".join(row["body"].split())
            lower = description.lower()
            kind, movement_type = "CASH_BOOKING", CashMovementType.DEPOSIT if sign > 0 else CashMovementType.WITHDRAWAL
            if "zins" in lower:
                kind = "INTEREST_CREDIT" if sign > 0 else "INTEREST_DEBIT"
                movement_type = CashMovementType.INTEREST_CREDIT if sign > 0 else CashMovementType.INTEREST_DEBIT
            elif any(token in lower for token in ("steuer", "solidar", "kirchen")):
                kind = "TAX_REFUND" if sign > 0 else "TAX_DEBIT"
                movement_type = CashMovementType.TAX_REFUND if sign > 0 else CashMovementType.TAX_DEBIT
            elif any(token in lower for token in ("gebühr", "entgelt", "provision")):
                kind = "FEE_REFUND" if sign > 0 else "FEE_DEBIT"
                movement_type = CashMovementType.FEE_REFUND if sign > 0 else CashMovementType.FEE_DEBIT
            elif "überweisung" in lower:
                kind, movement_type = "TRANSFER", CashMovementType.TRANSFER
            event_id = stable_id("event", account_id, row["booked"], row["value"], signed, description, index)
            cash_id = stable_id("cash", event_id)
            counterparty_matches = tuple(COUNTERPARTY.finditer(row["body"]))
            purpose_matches = tuple(PURPOSE.finditer(row["body"]))
            counterparty = counterparty_matches[0].group("value").strip() if len(counterparty_matches) == 1 else MissingValue.UNKNOWN
            purpose = purpose_matches[0].group("value").strip() if len(purpose_matches) == 1 else MissingValue.UNKNOWN
            counterparty_evidence = (ev("counterparty", row["page"], row["raw"], line=row["line"]),) if counterparty_matches and counterparty is not MissingValue.UNKNOWN else ()
            purpose_evidence = (ev("purpose", row["page"], row["raw"], line=row["line"]),) if purpose_matches and purpose is not MissingValue.UNKNOWN else ()
            if len(counterparty_matches) > 1:
                issues.append(Issue(stable_id("issue", event_id, "counterparty"), "COUNTERPARTY_AMBIGUOUS",
                                    IssueSeverity.WARNING, "Mehrere ausdrücklich markierte Gegenparteien in einer Buchungszeile; Feld bleibt unbekannt.",
                                    evidence_id=row_ev, event_id=event_id, nature=IssueNature.MISSING_INFORMATION))
            if len(purpose_matches) > 1:
                issues.append(Issue(stable_id("issue", event_id, "purpose"), "PURPOSE_AMBIGUOUS",
                                    IssueSeverity.WARNING, "Mehrere ausdrücklich markierte Verwendungszwecke in einer Buchungszeile; Feld bleibt unbekannt.",
                                    evidence_id=row_ev, event_id=event_id, nature=IssueNature.MISSING_INFORMATION))
            rate_matches = tuple(EXPLICIT_EXCHANGE_RATE.finditer(row["body"]))
            exchange_rates = ()
            if len(rate_matches) == 1:
                match_rate = rate_matches[0]
                rate_evidence = ev("exchange_rate", row["page"], row["raw"], line=row["line"])
                exchange_rates = (ExchangeRate(
                    stable_id("exchange-rate", event_id, match_rate.group("base"), match_rate.group("quote"), match_rate.group("rate")),
                    event_id, _rate(match_rate.group("rate")), match_rate.group("base"), match_rate.group("quote"),
                    evidence_ids=(rate_evidence,),
                ),)
            elif len(rate_matches) > 1:
                issues.append(Issue(stable_id("issue", event_id, "exchange-rate"), "EXCHANGE_RATE_AMBIGUOUS",
                                    IssueSeverity.WARNING, "Mehrere explizite Wechselkurse in einer Buchungszeile; kein Kurs wird ausgewählt.",
                                    evidence_id=row_ev, event_id=event_id, nature=IssueNature.MISSING_INFORMATION))
            cash = CashMovement(cash_id, event_id, signed, "EUR", CashStatus.ACTUAL,
                                account_id=account_id, movement_type=movement_type,
                                evidence_ids=(row_ev,), status_evidence_ids=(row_ev,))
            tax_events = ()
            fee_events = ()
            if kind.startswith("TAX"):
                tax_kind = "solidarity_surcharge" if "solidar" in lower else \
                    "church_tax" if "kirchen" in lower else "capital_gains_tax"
                tax_events = (TaxEvent(stable_id("tax", event_id), event_id, tax_kind,
                                       (TaxComponent(tax_kind, amount, "EUR"),),
                                       cash_movement_id=cash_id, evidence_ids=(row_ev,)),)
            if kind.startswith("FEE"):
                fee_item = FeeEvent(stable_id("fee", event_id), "banking", "bank_charge", amount,
                                    "EUR", _date(row["booked"]),
                                    FeeEffect.REFUND if sign > 0 else FeeEffect.ACTUAL_BOOKED,
                                    document.document_id, "bank-of-scotland", account_id=account_id,
                                    transaction_id=event_id, cash_movement_id=cash_id,
                                    external_reference=description, evidence_ids=(row_ev,))
                fees.append(fee_item); fee_events = (fee_item,)
            events.append(FinancialEvent(event_id, document.document_id, kind, _date(row["booked"]),
                                         (cash,), tax_events=tax_events, fee_events=fee_events,
                                         evidence_ids=(row_ev,), exchange_rates=exchange_rates,
                                         counterparty=counterparty, counterparty_evidence_ids=counterparty_evidence,
                                         purpose=purpose, purpose_evidence_ids=purpose_evidence))
        statement_date = _date(statement_day.group("value"))
        open_ev = ev("opening_balance", header_page, old.group(0))
        close_ev = ev("closing_balance", header_page, new.group(0))
        opening_date = min((event.event_date for event in events), default=None)
        balances = (
            AccountBalance(stable_id("balance", account_id, "opening", statement_date), account_id,
                           _field(opening_date, header_page, open_ev) if opening_date else FieldValue.unknown(),
                           _field(opening, header_page, open_ev), _field("EUR", header_page, open_ev),
                           FieldValue.manual("opening")),
            AccountBalance(stable_id("balance", account_id, "closing", statement_date), account_id,
                           _field(statement_date, header_page, close_ev), _field(closing, header_page, close_ev),
                           _field("EUR", header_page, close_ev), FieldValue.manual("closing")),)
        if problem:
            messages = {
                "BALANCE_MISMATCH": "Buchungen und belegte Salden sind nicht vereinbar.",
                "BOOKING_DIRECTION_AMBIGUOUS": "Mehrere Soll-/Haben-Zuordnungen passen zu den Salden.",
                "BOOKING_DIRECTION_LIMIT": "Soll-/Haben-Zuordnung innerhalb der Suchgrenze nicht geklärt.",
            }
            nature = (IssueNature.MATHEMATICAL_INCONSISTENCY if problem == "BALANCE_MISMATCH"
                      else IssueNature.MISSING_INFORMATION)
            issues.append(Issue(stable_id("issue", document.document_id, problem), problem, IssueSeverity.ERROR,
                                messages[problem], evidence_id=close_ev, nature=nature))
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, events=tuple(events), evidence=tuple(evidence),
                              issues=tuple(issues), accounts=(account,), account_balances=balances)

