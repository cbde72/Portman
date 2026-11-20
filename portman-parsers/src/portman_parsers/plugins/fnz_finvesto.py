"""Unabhängiger Parser für FNZ-/finvesto-Umsatzabrechnungen und Depotauszüge."""

from datetime import datetime
from decimal import Decimal
import re

from portman_parsers.api import (
    Account, AccountBalance, AccountType, CashMovement, CashMovementType, CashSettlementRoute, CashStatus, Depot, DepotPosition, DepotSnapshot,
    DepotType, Detection, Evidence, FeeEffect, FeeEvent, FieldValue, FinancialEvent,
    Issue, IssueNature, IssueSeverity, MissingValue, ParsedDocument, PdfDocument,
    ReviewStatus, SecurityMovement, SecurityTrade, TaxComponent, TaxEvent,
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
MARKER = re.compile(
    r"(?P<dividend>Fondsertrag\s*\(Aussch.ttung\).*?Depotposition\s*\d+\.\d+)"
    r"|(?P<reinvest>Wiederanlage\s+Fondsertrag\s*" + MONEY + r"\s*[A-Z]{3}.*?Depotposition\s*\d+\.\d+)"
    r"|(?P<buy>Kauf\s*" + MONEY + r"\s*[A-Z]{3}.*?Depotposition\s*\d+\.\d+)"
    r"|(?P<sell>Verkauf\s*" + MONEY + r"\s*[A-Z]{3}.*?Depotposition\s*\d+\.\d+)", re.I)
TRADE_ROW = re.compile(r"(?m)^\s*(?P<isin>[A-Z]{2}[A-Z0-9]{9}\d)\s+(?P<qty>" + NUM + r")\s+"
                       r"(?P<price>" + NUM + r")\s+(?P<price_currency>[A-Z]{3})(?:\s+(?P<fx>" + NUM + r"))?\s+"
                       r"(?P<amount>" + MONEY + r")\s+(?P<currency>[A-Z]{3})\s*$")
# 4.34: Entgelttabelle „Entgelte | Betrag | offene Forderung | belasteter Betrag“; ältere Belege nur mit Betrag.
FEE = re.compile(r"(?:ETF-)?Transaktionsentgelt\s+(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})"
                 r"(?:[ \t]+(?P<open>" + MONEY + r")\s*(?P<open_currency>[A-Z]{3})[ \t]+(?P<charged>" + MONEY + r")\s*(?P<charged_currency>[A-Z]{3}))?", re.I)
PAYMENT = re.compile(r"Zahlungsbetrag(?P<transfer>\s*aus\s+.berweisung)?\s*(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
REINVEST_TO = re.compile(r"Wiederanlage\s+des\s+Zahlungsbetrags\s+erfolgt\s+in\s+Depotposition\s*[\d.]+\s+mit\s+Ref\.\s*Nr\.\s*(?P<ref>\d+/\d+)", re.I)
REINVEST_FROM = re.compile(r"Wiederanlage\s+Fondsertrag\s+erfolgt\s+aus\s+Depotposition\s*[\d.]+\s+mit\s+Ref\.\s*Nr\.\s*(?P<ref>\d+/\d+)", re.I)
VL = re.compile(r"verm.gens\s*wirksame\s+Leistungen", re.I)
FX_MARGIN = re.compile(r"gezahlte\s+Devisenkursmarge\s+(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})\s+bei\s+einem\s+Mittelkurs\s+von\s+"
                       r"(?P<rate>" + NUM + r")\s*[A-Z]{3}/[A-Z]{3}\s*\(im\s+Devisenkurs\s+enthalten\)", re.I)
# 4.34: Kontoauszug „finvesto Konto flex“ (Verrechnungskonto für Verkaufserlöse).
ACCOUNT_STATEMENT = re.compile(r"Kontoauszug\s+f.r\s+Ihr\s+finvesto\s+Konto\s+flex", re.I)
ACCOUNT_IBAN = re.compile(r"IBAN:\s*(?P<iban>DE\d{2}(?: ?\d{4}){4} ?\d{2})")
BALANCE_OLD = re.compile(r"Kontostand\s+alt:\s*(?P<date>" + DATE + r")\s+(?P<amount>-?" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
BALANCE_NEW = re.compile(r"Kontostand\s+neu:\s*(?P<date>" + DATE + r")\s+(?P<amount>-?" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
BOOKING_HEADER = re.compile(r"Buchungstag\s+Belegnummer\s+Valuta\s+Buchungstext/Zahlungsinformation\s+Betrag\s+W.hrung", re.I)
TAX = re.compile(r"abzgl\.\s*Steuern\s*(?P<amount>" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
TAX_COMPONENTS = re.compile(
    r"Kapitalertragsteuer\s+Solidarit.tszuschlag\s+Kirchensteuer\s+Devisenkurs\s+abzgl\.\s*Steuern\s+"
    r"(?P<capital>" + MONEY + r")\s*EUR\s+(?P<solidarity>" + MONEY + r")\s*EUR\s+"
    r"(?P<church>" + MONEY + r")\s*EUR\s+(?P<fx>" + NUM + r")\s+"
    r"(?P<total>" + MONEY + r")\s*(?P<currency>[A-Z]{3})", re.I)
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
        if BANK.search(document.text) and ACCOUNT_STATEMENT.search(document.text) and ACCOUNT_IBAN.search(document.text):
            label = next(item.document_type for item in self.metadata.handlers if item.handler_id == "kontoauszug")
            return (Detection(self.metadata.plugin_id, self.metadata.version, "kontoauszug", label,
                              Decimal("0.99"), "finvesto-Konto-flex-Titel und IBAN erkannt"),)
        if not BANK.search(document.text) or not DEPOT_NO.search(document.text):
            return ()
        handler = "umsatzabrechnung" if TURNOVER.search(document.text) else "depotauszug" if STATEMENT.search(document.text) else None
        if not handler:
            return ()
        label = next(item.document_type for item in self.metadata.handlers if item.handler_id == handler)
        return (Detection(self.metadata.plugin_id, self.metadata.version, handler, label,
                          Decimal("0.99"), "FNZ-/finvesto-Titel und Depotnummer erkannt"),)

    def parse(self, document: PdfDocument, detection: Detection) -> ParsedDocument:
        depot_match = DEPOT_NO.search(document.text)
        if not depot_match and detection.handler_id != "kontoauszug":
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
            accounts, balances = self._account_statement(document, ev, field, bank_ev)
            return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                                  document.document_id, self.metadata.plugin_id, self.metadata.version,
                                  detection.handler_id, evidence=tuple(evidence), accounts=accounts,
                                  account_balances=balances)
        depot_no = depot_match.group(1)
        depot_ev = ev("depot_number", depot_match.group(0))
        depot_id = stable_id("depot", "fnz", depot_no)
        depot = Depot(depot_id, bank_name=field("FNZ Bank", bank_ev),
                      depot_number=field(depot_no, depot_ev), base_currency=field("EUR", depot_ev),
                      depot_type=FieldValue.manual(DepotType.WERTPAPIER))
        snapshot, snapshot_issues = self._snapshot(document, depot_id, detection.handler_id == "depotauszug", ev, field)
        events, event_issues = self._transactions(document, depot_id, ev) if detection.handler_id == "umsatzabrechnung" else ((), ())
        return ParsedDocument(stable_id("result", document.document_id, self.metadata.version),
                              document.document_id, self.metadata.plugin_id, self.metadata.version,
                              detection.handler_id, events=events, evidence=tuple(evidence),
                              issues=(*snapshot_issues, *event_issues), depots=(depot,),
                              depot_snapshots=(snapshot,) if snapshot else ())

    def _transactions(self, document: PdfDocument, depot_id: str, ev):
        text = document.text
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
            kind = "DIVIDEND" if marker.group("dividend") else "BUY" if marker.group("buy") else "SELL" if marker.group("sell") else "REINVESTMENT"
            qty, gross = _number(row.group("qty")), _number(row.group("amount"))
            booked = _date(reference.group("date")); currency = row.group("currency")
            price = _number(row.group("price"))
            if qty <= 0 or gross <= 0 or price <= 0:
                raise FnzFinvestoParseError("FNZ-Umsatz enthält eine nicht positive Stückzahl, einen nicht positiven Kurs oder Betrag")
            calculated = qty * price
            if row.group("price_currency") == currency and abs(calculated - gross) > Decimal("0.01"):
                raise FnzFinvestoParseError("FNZ-Stückzahl und Kurs stimmen nicht mit dem Bruttobetrag überein")
            if row.group("price_currency") != currency and not row.group("fx"):
                raise FnzFinvestoParseError("FNZ-Fremdwährungsgeschäft besitzt keinen Wechselkurs")
            payment = PAYMENT.search(body); fee = FEE.search(body); tax_components = TAX_COMPONENTS.search(body)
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
                                 evidence_ids, depot_id=depot_id),)
            fee_amount = _number(fee.group("amount")) if fee else Decimal("0")
            open_fee = Decimal("0")
            if fee and fee.group("charged"):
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
            if payment:
                settlement = _number(payment.group("amount"))
                expected = gross + fee_amount + tax_amount if kind in {"BUY", "REINVESTMENT"} else gross - fee_amount - tax_amount
                if payment.group("currency") != currency or abs(settlement - expected) > Decimal("0.01"):
                    raise FnzFinvestoParseError("FNZ-Abrechnungsbetrag stimmt nicht mit Brutto, Gebühren und Steuern überein")
            fees: tuple[FeeEvent, ...] = ()
            taxes: tuple[TaxEvent, ...] = ()
            cash: tuple[CashMovement, ...] = ()
            trades: tuple[SecurityTrade, ...] = ()
            # Ein ausgewiesener Abrechnungsbetrag bleibt erwartet und wird nie zur tatsächlichen Kontobuchung.
            if payment:
                cash_value = _number(payment.group("amount"))
                sign = 1 if kind in {"DIVIDEND", "SELL"} else -1
                cash_id = stable_id("expected-settlement", event_id)
                # 4.34: belegter Zahlungsweg – Überweisung von außen bzw. Wiederanlage ohne Kontobuchung.
                route, route_evidence = MissingValue.UNKNOWN, ()
                if payment.group("transfer") and kind == "BUY":
                    route, route_evidence = CashSettlementRoute.EXTERNAL_TRANSFER, (payment_evidence,)
                elif link_evidence:
                    route, route_evidence = CashSettlementRoute.REINVESTMENT, (link_evidence,)
                cash = (CashMovement(cash_id, event_id, cash_value * sign, payment.group("currency"),
                                     CashStatus.EXPECTED, evidence_ids=evidence_ids,
                                     movement_type=CashMovementType.DIVIDEND_CREDIT if kind == "DIVIDEND" else
                                     CashMovementType.SECURITY_SELL if kind == "SELL" else CashMovementType.SECURITY_BUY,
                                     settlement_route=route, settlement_route_evidence_ids=route_evidence),)
            if fee:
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
                    exchange_rate = _number(tax_components.group("fx"))
                    components = tuple(
                        TaxComponent(label, (_number(tax_components.group(group)) * exchange_rate).quantize(Decimal("0.01")),
                                     tax_components.group("currency"))
                        for label, group in (("CAPITAL_GAINS_TAX", "capital"),
                                             ("SOLIDARITY_SURCHARGE", "solidarity"),
                                             ("CHURCH_TAX", "church")))
                    if abs(sum((item.amount for item in components), Decimal()) - tax_amount) > Decimal("0.01"):
                        raise FnzFinvestoParseError("FNZ-Steuerkomponenten stimmen nicht mit dem ausgewiesenen Gesamtbetrag überein")
                else:
                    components = (TaxComponent("TOTAL_WITHHOLDING", tax_amount, tax.group("currency")),)
                taxes = (TaxEvent(stable_id("tax", event_id), event_id, "WITHHOLDING_TAX",
                                  components, evidence_ids=evidence_ids, depot_id=depot_id,
                                  isin=row.group("isin"), bank_id="fnz", currency=(tax_components or tax).group("currency"),
                                  actually_withheld_tax=tax_amount),)
            if kind in {"BUY", "SELL", "REINVESTMENT"}:
                course_date = COURSE_DATE.search(marker.group(0))
                trades = (SecurityTrade(stable_id("trade", event_id), event_id,
                                        "SELL" if kind == "SELL" else "BUY", isin=row.group("isin"),
                                        quantity=qty, trade_date=_date(course_date.group("date")) if course_date else MissingValue.UNKNOWN,
                                        price_currency=row.group("price_currency"), market_value=gross,
                                        gross_amount=gross,
                                        exchange_rate=_number(row.group("fx")) if row.group("fx") else MissingValue.UNKNOWN,
                                        settlement_amount=_number(payment.group("amount")) if payment else MissingValue.UNKNOWN,
                                        settlement_currency=payment.group("currency") if payment else MissingValue.UNKNOWN,
                                        depot_id=depot_id, evidence_ids=evidence_ids),)
            events.append(FinancialEvent(event_id, document.document_id, kind, booked, cash, security,
                                         taxes, fee_events=fees, trades=trades, evidence_ids=evidence_ids,
                                         security_isin=row.group("isin"), security_identity_evidence_ids=(row_evidence,),
                                         bank_reference=reference.group("ref"), bank_reference_status="RECOGNIZED",
                                         bank_reference_evidence_ids=(reference_evidence,),
                                         purpose=vl.group(0) if vl else MissingValue.UNKNOWN,
                                         purpose_evidence_ids=(vl_evidence,) if vl else (),
                                         related_bank_reference=link.group("ref") if link else MissingValue.UNKNOWN,
                                         related_bank_reference_evidence_ids=(link_evidence,) if link else ()))
            link_info[reference.group("ref")] = (kind, event_id, _number(payment.group("amount")) if payment else None,
                                                 payment.group("currency") if payment else None)
        if not events:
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
        """4.34: Kontoauszug „finvesto Konto flex“ – Konto und Kontostand alt/neu. Buchungszeilen ohne geprüftes Layout brechen ab."""
        text = document.text
        iban, old, new, header = (ACCOUNT_IBAN.search(text), BALANCE_OLD.search(text), BALANCE_NEW.search(text),
                                  BOOKING_HEADER.search(text))
        if not (iban and old and new and header):
            raise FnzFinvestoParseError("finvesto-Kontoauszug: IBAN, Kontostand alt/neu oder Buchungstabelle fehlt")
        if text[header.end():new.start()].strip():
            # Bisher sind nur Auszüge ohne Buchungen belegt; Buchungszeilen werden nicht geraten.
            raise FnzFinvestoParseError("finvesto-Kontoauszug enthält Buchungszeilen; Layout noch nicht geprüft")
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
                           field(_date(old.group("date")), old_ev), field(_number(old.group("amount")), old_ev),
                           field(old.group("currency"), old_ev), FieldValue.manual("opening")),
            AccountBalance(stable_id("balance", account_id, document.document_id, "closing"), account_id,
                           field(_date(new.group("date")), new_ev), field(_number(new.group("amount")), new_ev),
                           field(new.group("currency"), new_ev), FieldValue.manual("closing")),
        )
        return (account,), balances

    def _snapshot(self, document: PdfDocument, depot_id: str, complete: bool, ev, field):
        header = POSITION_HEADER.search(document.text)
        if not header:
            if complete:
                raise FnzFinvestoParseError("FNZ-Bestandsabschnitt fehlt")
            return None, ()
        positions = []
        rows = list(POSITION_ROW.finditer(document.text, header.end()))
        vertical = not rows
        if vertical:
            rows = list(POSITION_ROW_VERTICAL.finditer(document.text, header.end()))
        for row in rows:
            evidence_id = ev("depot_position", row.group(0).strip())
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
                                           price=pdf(_number(values["price"])), price_date=pdf(_date(values["date"]))))
        if not positions:
            raise FnzFinvestoParseError("Keine FNZ-Depotposition erkannt")
        total = TOTAL.search(document.text)
        total_ev = ev("depot_total", total.group(0)) if total else None
        total_value = field(_number(total.group("amount")), total_ev) if total else FieldValue.unknown()
        as_of = max(item.price_date.value for item in positions)
        snapshot = DepotSnapshot(stable_id("snapshot", depot_id, as_of, document.document_id), depot_id,
                                 field(as_of, positions[0].price_date.evidence_ids[0]),
                                 tuple(positions), total_value,
                                 field(total.group("currency"), total_ev) if total else FieldValue.unknown())
        issues = []
        if total:
            calculated = sum((item.market_value.value for item in positions), Decimal())
            reported = _number(total.group("amount"))
            if calculated != reported:
                issues.append(Issue(stable_id("issue", snapshot.snapshot_id, "total"), "DEPOT_TOTAL_MISMATCH",
                                    IssueSeverity.ERROR, f"Positionssumme weicht um {reported - calculated} EUR ab",
                                    evidence_id=total_ev, nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
        elif complete:
            issues.append(Issue(stable_id("issue", snapshot.snapshot_id, "total-missing"), "DEPOT_TOTAL_MISSING",
                                IssueSeverity.WARNING, "Depotgesamtwert fehlt.", nature=IssueNature.MISSING_INFORMATION))
        return snapshot, tuple(issues)
