"""Kleine SQLite-Migrations- und Persistenzbasis; kein vollständiger Importservice."""
from bisect import bisect_right
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from importlib.resources import files
from hashlib import sha256
import getpass
import json
import socket
import threading
import unicodedata
from typing import Literal
from pathlib import Path
import re
import sqlite3
from typing import Iterator
from uuid import uuid4

from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue, canonical_decimal, compare_decimal_text, sum_decimal_text
from portman_v10.infrastructure.sqlite_decimal import register_decimal_collation, register_rational_collation
from portman_v10.application.contracts import (
    Account, AccountIdentifier, AccountInput, AccountPage, ApplicationError,
    DepotCashAccountLink, DepotCashAccountLinkInput,
    CapitalActionInput, CapitalActionReport,
    BaseRate, BaseRateInput, FundCharacteristic, FundCharacteristicInput,
    CashFlowClassification, CashFlowClassificationInput, ClearCashFlowClassificationInput, TransferConfirmationSummary,
    TransferSuggestion, TransferSuggestionLeg, TransferSuggestionPage,
    AssignDocument, DismissDocumentAssignment, DocumentAssignment,
    CashFlowCategory, CashFlowCategoryInput, CashFlowCategoryPage, CashFlowCategoryRule, CashFlowCategoryRulePage, CashFlowCategoryRuleInput, AssignCashFlowCategory,
    DividendReversalTarget,
    UnknownQuantityPurchase, UnknownQuantityPurchases, ResolveUnknownQuantities, UnknownQuantityResolution,
    MarketPrice, MarketPriceInput, MarketValueLine, MarketValueReport,
    ExchangeRate, ExchangeRateInput, CurrencyConversion, CurrencyConversionInput,
    ErrorCode, Instrument, InstrumentIdentifier, InstrumentInput, InstrumentPage,
    OpeningBalance, OpeningBalanceInput, Document, ImportJob, ImportPage, ImportSummary, ImportDocumentResult,
    BalanceLine, BalanceHistoryPoint, BalanceHistoryPage, Overview, DepotHolding, DepotHoldings, DepotReportBooking, DepotReportReconciliation, DerivedBalancesRebuildReport, FieldEvidence, PreviewEvidence, ExemptionOrder, ExemptionOrderInput, TaxConsumption, TaxConsumptionInput,
    TaxSubject, TaxSubjectInput, TaxSubjectPage, TaxInstitutionSetting, TaxInstitutionSettingInput, TaxSummary,
    IntegrityFinding, IntegrityReport,
    DuplicatePositionFact, ExportPage, ONLINE_REPORT_HANDLERS, ONLINE_CASH_HANDLERS, REPORT_SNAPSHOT_HANDLERS, STATEMENT_CASH_HANDLERS, TRANSACTION_DOCUMENT_KINDS, BAADER_TRADE_KINDS, PossibleDuplicatePage, PossibleDuplicatePair, Search,
    RecurringSuggestion,
    AuditChange, AuditPage, ChangeFeedItem, ChangeFeedPage,
)
from portman_v10.application.depot_totals import holdings_totals
from portman_v10.application.exporting import BALANCE_FIELDS, TRANSACTION_FIELDS, export_cursor, render_export_page
from portman_v10.application.recurring import CashOccurrence, detect_recurring

BANK_REFERENCE_NOTICE = "Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden"
# Konflikt „gleiche Zeile mehrfach im selben Kontoauszug“ (ohne vorhandene Zielbuchung), gesetzt in der Klassifizierung.
IN_DOCUMENT_DUPLICATE_MESSAGE = ("Mehrere Finanzreportzeilen haben dasselbe Konto, dieselbe Währung, denselben Betrag und dasselbe "
                                 "Datum; Referenz/Text sind gleich oder unbekannt, bitte einzeln prüfen")
_INCOME_EVENT_KINDS = frozenset({"DIVIDEND", "INTEREST", "DISTRIBUTION", "INCOME"})
# V10-216: Sätze/Quoten (Anteil, ohne Währung) sind Steuermerkmale, keine Beträge – nie in Summen.
_TAX_RATE_KINDS = frozenset({"partial_exemption_rate"})


def _tax_total_rows(bucket) -> tuple:
    """Steuersummen je (Bestandteil, Art, Währung) aus {Schlüssel: [Beträge, Anzahl, fehlend]}; exakt, fehlend = unbekannt."""
    from portman_v10.application.contracts import TaxComponentTotal

    rows = []
    for (component_type, subtype, currency), (amounts, count, missing) in sorted(
            bucket.items(), key=lambda entry: tuple(value or "" for value in entry[0])):
        completeness = "complete" if not missing else ("unknown" if missing == count else "incomplete")
        amount = ExactValue(sum_decimal_text(amounts)) if amounts else None
        rows.append(TaxComponentTotal(component_type, subtype, currency, amount, count, completeness))
    return tuple(rows)


def _infer_preview_exemption_zero(item):
    """Übernimmt den belegten Verbrauch von 0 EUR in Einzelbelegwerte, wenn volle Steuerlast ihn nachweist."""
    from portman_v10.application.contracts import TaxComponentValue
    from portman_v10.application.tax_analysis import infer_zero_exemption_if_full_tax

    values = tuple(TaxComponentValue(
        "tax" if component.category == "tax" else "other", component.kind, component.currency, component.amount)
        for component in item.components if component.category in {"tax", "tax_detail"})
    inferred = infer_zero_exemption_if_full_tax(values)
    if not any(value.component_type == "other" and value.subtype == "exemption_order_used"
               and value.amount is not None and value.amount.text == "0" and value.derived for value in inferred):
        return item
    usages = [component for component in item.components
              if component.category == "tax_detail" and component.kind == "exemption_order_used"]
    if not usages or all(component.amount is not None for component in usages):
        return item
    evidence = tuple(dict.fromkeys(
        evidence_id
        for component in item.components
        if (component.category == "tax" and component.kind in {"CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE"}
                or component.category == "tax_detail" and component.kind in {"assessment_basis", "taxable_amount"})
        for evidence_id in component.source_evidence_ids))
    from dataclasses import replace

    components = tuple(
        replace(component, amount=ExactValue("0"),
                source_evidence_ids=tuple(dict.fromkeys((*component.source_evidence_ids, *evidence))))
        if component.category == "tax_detail" and component.kind == "exemption_order_used" and component.amount is None
        else component for component in item.components)
    return replace(item, components=components)


def _financial_component_type(item, component) -> str | None:
    if component.category in {"fee", "tax"}:
        return component.category
    if (component.category == "trade_detail" and component.kind == "price"
            and component.amount is not None and component.currency):
        return "trade_value"
    if component.category == "tax_detail":
        # Steuerbasen und Steuermerkmale sind Buchungsdetails, aber keine Steuerzahlungssumme.
        return "other"
    if (component.category == "trade_detail" and component.kind == "gross_amount"
            and item.kind in _INCOME_EVENT_KINDS):
        return "gross"
    if _is_printed_settlement(item, component):
        return "trade_value"
    return None


def _is_printed_settlement(item, component) -> bool:
    """Nutzerauftrag 8. Dezember 2026: Der gedruckte Zahlungsbetrag einer FNZ-Abrechnung wird gespeichert, weil diese
    Vorgänge keine V10-Geldposition haben (VL-Kauf per Überweisung, Wiederanlage, Verkauf nur als Stückabgang); die
    Aktivitätenliste zeigt ihn als Betrag „laut Beleg“. Er ist kein Kontobestand und geht in keine Summe ein."""
    return (component.category == "trade_detail" and component.kind == "settlement_amount"
            and component.amount is not None and bool(component.currency)
            and ((item.plugin_id, item.handler_id) in _FNZ_TRANSACTION_HANDLERS
                 or (item.plugin_id, item.handler_id, item.kind) in _DEKA_REINVESTMENT_KEYS
                 # Prüfbefund 3 (12.12.2026): Baader-Abrechnung mit Total 0,00 hat keine Geldposition; ohne den gedruckten
                 # Betrag 0 wäre sie in Kapital/Rendite unbekannt statt belegt 0.
                 or _is_zero_total_trade(item)))


_INCOME_DOCUMENT_KEYS = frozenset({
    ("user.comdirect-ertraege", "dividendengutschrift", "DIVIDEND"),
    ("user.comdirect-ertraege", "ertragsgutschrift", "DIVIDEND"),
    # V10-151: Einlösung (Fondsauflösung) – Report bucht nach Steuern, Text nennt „Abr.Betrag Brutto“ und WKN.
    ("user.comdirect-ertraege", "einloesung", "REDEMPTION"),
    # V10-138: ING-Dividende ↔ Girokontoauszug („Zins/Dividende … ISIN …“).
    ("user.ing-wertpapiere", "dividendengutschrift", "DIVIDEND"),
    # 4.61: Baader-Dividende ↔ Perioden-Kontoauszug („Coupons/Dividende … ISIN …“, Nettobetrag, Buchung bis 10 Tage nach Valuta).
    ("baader.pdf", "dividende", "DIVIDEND"),
})
# Fehlende Angaben, die eine textbelegte Zuordnung zulässt: Referenz fehlt; Gutschrift zum Belegdatum nur erwartet
# (die Reportbuchung belegt die tatsächliche Gutschrift).
_TEXT_LINK_TOLERATED_CODES = frozenset({"BANK_REFERENCE_MISSING", "CASH_EXPECTED_ONLY"})
# Warnungen, die die textbelegte Reportbuchung beantwortet (Parser: „Endbetrag ist separat zu belegen“).
_REPORT_CONFIRMED_WARNINGS = frozenset({"COMDIRECT_LIQUIDATION_ADJUSTMENT_UNCONFIRMED"})
_REPORT_ROW_DATES = re.compile(r"^\s*(\d{2}\.\d{2}\.\d{4})\s+(\d{2}\.\d{2}\.\d{4})")


# 4.61: Baader-Periodenauszug in Zeilenform („Buchungstag [Storno ]Coupons/Dividende Valuta Betrag …“).
_BAADER_INCOME_ROW_DATES = re.compile(r"^\s*(\d{2}\.\d{2}\.\d{4})\s+(?:Storno\s+)?Coupons/Dividende\s+(\d{2}\.\d{2}\.\d{4})")
# Nutzerentscheidung 28. November 2026: Ein Depotreport aus einem CSV-Export (Belegart, bankneutral) ist ein Stand aus
# dem Tagesverlauf; am selben Stichtag hat ein Report vom Tagesende (PDF) für die Stückzahl Vorrang.
_EXPORT_REPORT_SQL = ("COALESCE((SELECT export_document.media_type='text/csv' FROM documents export_document "
                      "WHERE export_document.document_id={alias}.document_id),0)")
# N1 (Prüfbefund 25. November 2026): Die Valuta der Ursprungsgutschrift steht in der Storno-Zeile direkt hinter
# „Coupons/Dividende“; ein gleiches Datum an anderer Stelle des Auszugstexts belegt den Bezug nicht.
_BAADER_STORNO_VALUE_DATE = re.compile(r"\bStorno\s+Coupons/Dividende\s+(\d{2}\.\d{2}\.\d{4})")

# Nutzerentscheidung 29. November 2026: Kauf laut Kontobuchung ohne belegte Stückzahl. Kennzeichen kommen aus Parser und
# Import (Buchungsart Wertpapierkauf je Geldposition, eindeutige Depot-/Wertpapierzuordnung), nicht aus dem Buchungstext.
_UNKNOWN_QUANTITY_PURCHASE_SQL = (
    "SELECT e.event_id,e.booking_date,cp.account_id cash_account_id,cp.currency,cp.amount_decimal,cp.effective_date,"
    "MIN(a.depot_account_id) depot_account_id,MIN(a.instrument_id) instrument_id "
    "FROM events e JOIN positions cp ON cp.event_id=e.event_id AND cp.currency IS NOT NULL "
    "JOIN position_cash_types t ON t.position_id=cp.position_id AND t.movement_type='SECURITY_BUY' "
    "JOIN event_instrument_attributions a ON a.event_id=e.event_id AND a.depot_account_id IS NOT NULL "
    "WHERE NOT EXISTS (SELECT 1 FROM positions q WHERE q.event_id=e.event_id AND q.instrument_id IS NOT NULL) "
    "AND (SELECT count(*) FROM positions c2 WHERE c2.event_id=e.event_id AND c2.currency IS NOT NULL)=1 "
    "AND cp.amount_decimal LIKE '-%' {where} "
    "GROUP BY e.event_id HAVING count(DISTINCT a.depot_account_id)=1 AND count(DISTINCT a.instrument_id)=1 "
    "ORDER BY cp.effective_date,e.event_id"
)


def _negated_decimal(text: str) -> str:
    """Vorzeichen eines kanonischen Dezimaltexts umkehren (exakt, ohne Gleitkomma)."""
    return text[1:] if text.startswith("-") else ("0" if text == "0" else "-" + text)


def _is_zero_total_trade(item) -> bool:
    """Prüfbefund M1: belegte Baader-Abrechnung mit Total 0,00 (Kennzeichen des Adapters), ohne Geldbewegung."""
    return ((item.plugin_id, item.handler_id) == ("baader.pdf", "wertpapierabrechnung")
            and dict(item.references).get("zero_total_trade") == "true"
            and not any(movement.movement_type == "cash" for movement in item.movements))


def _zero_total_proceeds(item) -> tuple[str | None, str | None]:
    """Prüfbefund P8: Erlös einer Abrechnung mit Total 0,00 ist belegt 0 in der Belegwährung (sonst unbekannt)."""
    currency = dict(item.references).get("zero_total_currency") if _is_zero_total_trade(item) else None
    return ("0", currency) if currency else (None, None)


def _report_value_date(original_text: str | None):
    """Wertstellung einer Finanzreportzeile: zweites Datum am Zeilenanfang („Buchungstag Wertstellung …“)."""
    match = _REPORT_ROW_DATES.match(original_text or "") or _BAADER_INCOME_ROW_DATES.match(original_text or "")
    if not match:
        return None
    day, month, year = match.group(2).split(".")
    return date(int(year), int(month), int(day))
_GERMAN_AMOUNT = r"(\d{1,3}(?:\.\d{3})*(?:,\d+)?|\d+(?:,\d+)?)"


def _german_decimal_text(value: str) -> str:
    return value.replace(".", "").replace(",", ".")


# V10-126: Zweitbelege, deren Zuordnung im Fenster „Belege“ gelöst werden kann.
_RELEASABLE_COMPLEMENT_PLUGINS = frozenset({"user.comdirect-ertraege", "baader.pdf"})
# Kaufabrechnungen, aus denen eine Anschaffungstranche entsteht (Kostenregel in _insert_purchase_lot ist bankneutral).
# Befund 24. November 2026: ING-Käufe fehlten hier, alle ING-Positionen blieben ohne Einstand.
_PURCHASE_LOT_KEYS = frozenset({("user.comdirect-ertraege", "wertpapierkauf", "BUY"), ("user.ing-wertpapiere", "kauf", "BUY"),
                                # 4.60: Baader-Kauf als Zweitbeleg der Buchung im Perioden-Kontoauszug.
                                ("baader.pdf", "wertpapierabrechnung", "BUY"),
                                # 4.70: Kryptokauf als Zweitbeleg der Buchung „Krypto Kauf“ im Perioden-Kontoauszug.
                                ("baader.pdf", "kryptoabrechnung", "BUY"),
                                # FNZ-VL-Depot (V10-170): Kauf per Überweisung von außen und wiederangelegter Fondsertrag,
                                # beide ohne V10-Geldposition; Einstand aus dem belegten Zahlungsbetrag.
                                # Parserauftrag 4.80: dieselben Umsätze auch aus dem Quartalsdepotauszug.
                                ("fnz.finvesto", "umsatzabrechnung", "BUY"), ("fnz.finvesto", "umsatzabrechnung", "DIVIDEND"),
                                ("fnz.finvesto", "depotauszug", "BUY"), ("fnz.finvesto", "depotauszug", "DIVIDEND"),
                                # V10-140: Deka-Wiederanlage (Ertrag mit Stückzugang ohne Geldposition).
                                ("user.deka-quartalsbericht", "quartalsbericht", "DIVIDEND"),
                                # Deka D5: dieselbe Wiederanlage aus dem Depot-Tagesauszug (Ertragsabrechnung).
                                ("user.deka-quartalsbericht", "ertragsabrechnung", "DIVIDEND")})
# FNZ-Belege mit Umsätzen (Parserauftrag 4.80: auch der Quartalsdepotauszug).
_FNZ_TRANSACTION_HANDLERS = frozenset({("fnz.finvesto", "umsatzabrechnung"), ("fnz.finvesto", "depotauszug")})
# Käufe ohne V10-Geldposition: Der belegte Zahlungsbetrag der Abrechnung gilt als Belastung der Tranche.
_PRINTED_SETTLEMENT_LOT_KEYS = frozenset({("fnz.finvesto", "umsatzabrechnung", "BUY"),
                                          ("fnz.finvesto", "umsatzabrechnung", "DIVIDEND"),
                                          ("fnz.finvesto", "depotauszug", "BUY"), ("fnz.finvesto", "depotauszug", "DIVIDEND"),
                                          ("user.deka-quartalsbericht", "quartalsbericht", "DIVIDEND"),
                                          ("user.deka-quartalsbericht", "ertragsabrechnung", "DIVIDEND")})
# V10-140 (Nutzerentscheidung 12. Dezember 2026): Deka „Ausschüttung / Kauf aus Ertrag“ – Einstand der neuen Stücke ist der
# gedruckte Wiederanlagebetrag; eine Gebühr nennt der Bericht nicht, sie bleibt unbekannt.
# Deka D5 (13. Dezember 2026): ebenso die Ertragsabrechnung im Depot-Tagesauszug (gleicher Vorgang, zusätzlich Steuern).
_DEKA_REINVESTMENT_KEYS = frozenset({("user.deka-quartalsbericht", "quartalsbericht", "DIVIDEND"),
                                     ("user.deka-quartalsbericht", "ertragsabrechnung", "DIVIDEND")})
# Prüfbefund H1 (25. November 2026): Verkäufe, die Tranchen FIFO verbrauchen – auch als Zweitbeleg der Kontobuchung.
_SALE_LOT_KEYS = frozenset({("user.comdirect-ertraege", "wertpapierverkauf", "SELL"), ("user.ing-wertpapiere", "verkauf", "SELL"),
                            ("baader.pdf", "wertpapierabrechnung", "SELL"),
                            # FNZ-VL-Depot (Nutzerauftrag 7. Dezember 2026): Gutschrift auf dem Referenzkonto des Depots.
                            ("fnz.finvesto", "umsatzabrechnung", "SELL"), ("fnz.finvesto", "depotauszug", "SELL")})
# Verkäufe, deren Gutschrift auf einem anderen Konto als dem Depot liegt: Erlös = einzige positive Geldposition des Belegs;
# ohne Geldposition (Parserauftrag 4.80: Entgeltbelastung, Verkauf im Depotauszug) der belegte Bruttobetrag der Abrechnung.
_REFERENCE_CREDIT_SALE_KEYS = frozenset({("fnz.finvesto", "umsatzabrechnung", "SELL"), ("fnz.finvesto", "depotauszug", "SELL")})
_PURCHASE_DOCUMENT_KEYS = {("user.comdirect-ertraege", "wertpapierkauf", "BUY"), ("user.comdirect-ertraege", "wertpapierverkauf", "SELL"),
                           # V10-138: ING-Abrechnung ↔ Girokontoauszug („WP-ABRECHNUNG … ISIN …“).
                           ("user.ing-wertpapiere", "kauf", "BUY"), ("user.ing-wertpapiere", "verkauf", "SELL"),
                           # 4.60: Baader-Abrechnung ↔ Buchung im Perioden-Kontoauszug („Kauf … ISIN …“).
                           ("baader.pdf", "wertpapierabrechnung", "BUY"), ("baader.pdf", "wertpapierabrechnung", "SELL"),
                           # 4.70: Kryptoabrechnung ↔ Auszugsbuchung „Krypto Kauf KRY …“ (Treffer über die Vorgangsnummer).
                           ("baader.pdf", "kryptoabrechnung", "BUY")}
# 4.70: Kryptowerte haben keine ISIN/WKN; die Auszugsbuchung nennt dieselbe Vorgangsnummer wie die Abrechnung.
_CRYPTO_TRADE_KEYS = frozenset({("baader.pdf", "kryptoabrechnung", "BUY")})
# Prüfbefund 24. November 2026: Buchungstext eines Wertpapiergeschäfts (Kauf/Verkauf, Abrechnung, ISIN/WKN, Sparplan, Depot).
# N2 (Prüfbefund 25. November 2026): nur ganze Wörter – „Kaufland“ oder „Depotgebühr“ sind kein Wertpapiergeschäft.
_SECURITY_TRADE_TEXT = re.compile(r"(?i)wertpapier|WP-ABRECHNUNG|\bWP\b|\b(?:ver)?kauf(?:s?abrechnung|en)?\b|\bISIN\b|\bWKN\b"
                                  r"|\b[A-Z]{2}[A-Z0-9]{9}\d\b|\bsparplan\b|\bdepot\b")
_INSTRUMENT_TOKEN = re.compile(r"(?<![A-Z0-9])(?:[A-Z]{2}[A-Z0-9]{9}[0-9]|[A-Z0-9]{6})(?![A-Z0-9])")
def _instrument_attribution_pairs(rows) -> tuple[tuple[str, str | None], ...]:
    """Zuordnungen je Instrument; „Depot offen“ nur, wenn für das Instrument kein Depot belegt ist."""
    with_depot = {row[0] for row in rows if row[1]}
    return tuple((row[0], row[1]) for row in rows if row[1] or row[0] not in with_depot)


_MAX_INCOME_TAX_SHARE = Decimal("0.26375")  # 25 % Kapitalertragsteuer + 5,5 % Solidaritätszuschlag darauf


def _income_text_contradicts(original_text: str | None, item) -> bool:
    """Reportbuchungstext nennt ein anderes Wertpapier als der Ertragsbeleg (ISIN oder comdirect-Zeile „WKN Währung Satz“),
    nicht aber WKN/ISIN des Belegs. Dann ist ein bloßer Betragstreffer kein Zweitbeleg (Nutzerbefund 13. November 2026:
    Ertragsgutschrift A0D8QZ 10,68 vor Steuern an Reportzeile A0H074 +10,68 netto gehängt)."""
    if not original_text or (item.plugin_id, item.handler_id, item.kind) not in _INCOME_DOCUMENT_KEYS:
        return False
    references = dict(item.references)
    identifiers = [value.upper() for value in (references.get("security_wkn"), references.get("security_isin")) if value]
    if not identifiers:
        return False
    upper = " ".join(original_text.split()).upper()
    if any(re.search(r"(?<![A-Z0-9])" + re.escape(value) + r"(?![A-Z0-9])", upper) for value in identifiers):
        return False
    named = re.findall(r"(?<![A-Z0-9])[A-Z]{2}[A-Z0-9]{9}\d(?![A-Z0-9])", upper)
    named += [value for value in re.findall(r"(?<![A-Z0-9])([A-Z0-9]{6})\s+[A-Z]{3}\s+\d", upper) if re.search(r"\d", value)]
    return bool(named)


_CURRENCY_CODES = frozenset({"EUR", "USD", "CHF", "GBP", "JPY", "HKD", "CNY", "CAD", "AUD", "SEK", "NOK", "DKK", "PLN", "CZK",
                             "HUF", "NZD", "SGD", "ZAR", "TRY", "INR", "BRL", "MXN", "KRW", "ILS"})


def _income_text_proves(original_text: str | None, item, booking_amount: str | None = None) -> bool:
    """V10-120: Originalbuchungstext der Reportbuchung enthält den Betrag und das Wertpapier der Gutschrift.

    Nutzerregel 12. November 2026: Steht der Betrag der Gutschrift im Originalbuchungstext, ist die Gutschrift
    Zweitbeleg dieser Buchung. Die Stelle ist gleich (comdirect: „Abr.Betrag Brutto 56,12 EUR“ bei Netto +45,76,
    mit Freibetrag der Buchungsbetrag selbst). Betrag = deutsch formatierter Betrag mit zwei Nachkommastellen;
    folgt eine Währung, muss sie passen. Zusätzlich muss der Text WKN oder ISIN des Belegs nennen. Nennen Text
    und Beleg einen Depotbestand bzw. eine Stückzahl, müssen beide übereinstimmen.

    Nutzerregel (12. November 2026): Der gebuchte Betrag liegt höchstens 26,375 % (Kapitalertragsteuer und
    Solidaritätszuschlag) unter dem Belegbetrag und nie darüber; ein Cent Rundungsspielraum.
    """
    if not original_text or (item.plugin_id, item.handler_id, item.kind) not in _INCOME_DOCUMENT_KEYS:
        return False
    cash = tuple(movement for movement in item.movements if movement.movement_type == "cash")
    if len(cash) != 1 or cash[0].amount is None or not cash[0].currency:
        return False
    if booking_amount is not None:
        document_value = abs(Decimal(cash[0].amount.text))
        booked_value = Decimal(booking_amount)
        # Ein Cent Spielraum: Kapitalertragsteuer und Solidaritätszuschlag werden einzeln auf Cent gerundet
        # (Messlauf: 25,93 EUR brutto, Steuerabzug 6,84 EUR = 26,379 %).
        if not (document_value * (1 - _MAX_INCOME_TAX_SHARE) - Decimal("0.01") <= booked_value <= document_value):
            return False
    references = dict(item.references)
    identifiers = [value.upper() for value in (references.get("security_wkn"), references.get("security_isin")) if value]
    # Baader-Ersatzabrechnung (12.12.2026): nennt die Auszugszeile keine ISIN, belegt die gedruckte Vorgangs-Nr. des
    # Belegs (mindestens sechs Ziffern, als ganzes Wort) den Vorgang; Betrag und Konto bleiben Pflicht.
    order_reference = references.get("order_reference")
    if order_reference and re.fullmatch(r"\d{6,}", order_reference):
        identifiers.append(order_reference)
    quantities = tuple(movement.amount.text for movement in item.movements
                       if movement.movement_type == "quantity" and movement.amount is not None)
    return _income_text_mentions(original_text, cash[0].amount.text, cash[0].currency, identifiers, quantities)


def _income_text_mentions(original_text: str, document_amount: str, currency: str, identifiers, quantities=()) -> bool:
    """Gemeinsamer Textbeweis (V10-120, 4.73): Buchungstext nennt den Belegbetrag und WKN oder ISIN des Belegs;
    nennen Text und Beleg einen Depotbestand bzw. eine Stückzahl, müssen beide übereinstimmen."""
    text = " ".join(original_text.split())
    amounts = [(_german_decimal_text(amount), text_currency) for amount, text_currency in re.findall(
        r"(?<![\d.,])[+-]?(\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2})-?(?![\d,])(?:\s+([A-Z]{3})(?![A-Za-z]))?", text)]
    # ING-Girokontoauszug: Fußnotenziffer direkt am Betrag („Zins/Dividende WP 14,451“ = 14,45 mit Fußnote 1); der
    # Parser bucht 14,45, der Originaltext behält die Ziffer. Nur in dieser Auszugszeile (sonst wäre z. B. eine Stückzahl
    # „1.234,560“ ein Betrag) und nur genau eine Ziffer hinter zwei Nachkommastellen.
    amounts += [(_german_decimal_text(amount), None) for amount in re.findall(
        r"Zins/Dividende WP (\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2})\d(?![\d,])", text)]
    # Neuaufbau 25. November 2026: Auf den Betrag folgende Großbuchstaben sind nur dann eine Währung, wenn es ein
    # Währungskürzel ist („26,89 ABC AG …“ im Baader-Auszug nennt das Wertpapier, keine Währung „ABC“).
    if not any((not text_currency or text_currency not in _CURRENCY_CODES or text_currency == currency)
               and compare_decimal_text(amount, document_amount.lstrip("-")) == 0
               for amount, text_currency in amounts):
        return False
    upper = text.upper()
    if not identifiers or not any(re.search(r"(?<![A-Z0-9])" + re.escape(value) + r"(?![A-Z0-9])", upper)
                                  for value in identifiers):
        return False
    holding = re.search(r"DEPOTBESTAND:?\s*" + _GERMAN_AMOUNT, text, flags=re.IGNORECASE)
    if holding and len(quantities) == 1:
        return compare_decimal_text(_german_decimal_text(holding.group(1)), quantities[0].lstrip("-")) == 0
    return True


def _summarize_quantity(positions):
    """Gibt nur eine vollständige Summe für genau ein Instrument zurück."""
    relevant = tuple((instrument_id, value.text if isinstance(value, ExactValue) else value)
                     for instrument_id, value in positions if instrument_id is not None or value is not None)
    instruments = {instrument_id for instrument_id, _value in relevant}
    if not relevant or len(instruments) != 1 or None in instruments or any(value is None for _instrument, value in relevant):
        return None, None
    return ExactValue(sum_decimal_text([value for _instrument, value in relevant])), next(iter(instruments))


def _valid_isin(value: str | None) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", value):
        return False
    expanded = "".join(str(ord(char) - 55) if char.isalpha() else char for char in value)
    checksum = 0
    for index, char in enumerate(expanded):
        digit = int(char) * (2 if (len(expanded) - index) % 2 == 0 else 1)
        checksum += digit // 10 + digit % 10
    return checksum % 10 == 0


@dataclass(frozen=True, slots=True)
class EventInput:
    event_id: str
    kind: str
    booking_date: date
    completeness: str = "complete"
    original_text: str | None = None
    trade_date: date | None = None
    value_date: date | None = None
    correction_of_event_id: str | None = None
    revision: int = 1
    counterparty: str | None = None
    purpose: str | None = None
    counterparty_evidence_ids: tuple[str, ...] = ()
    purpose_evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PositionInput:
    position_id: str
    account_id: str
    effective_date: date
    currency: str | None = None
    amount: ExactValue | None = None
    instrument_id: str | None = None
    quantity: ExactValue | None = None


@dataclass(frozen=True, slots=True)
class ComponentInput:
    component_id: str
    component_type: str
    amount: ExactValue | None
    currency: str | None
    subtype: str | None = None
    source_evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DocumentInput:
    document_id: str
    sha256: str
    original_name: str
    relative_path: str
    media_type: str | None
    imported_at: str


@dataclass(frozen=True, slots=True)
class EventDocumentInput:
    document_id: str
    source_role: str
    page_or_entry: str | None = None


@dataclass(frozen=True, slots=True)
class ContributionInput:
    contribution_id: str
    source_kind: str
    target_type: str
    target_id: str
    field_name: str
    action: str
    created_at: str
    import_id: str | None = None
    document_id: str | None = None
    previous_value_text: str | None = None
    value_text: str | None = None


@dataclass(frozen=True, slots=True)
class AcquisitionLotInput:
    lot_id: str
    account_id: str
    instrument_id: str
    quantity: ExactValue
    acquired_on: date | None
    original_cost: ExactValue | None
    cost_currency: str | None
    origin_position_id: str | None = None


@dataclass(frozen=True, slots=True)
class LotAllocationInput:
    position_id: str
    lot_id: str
    source_account_id: str
    destination_account_id: str | None
    quantity: ExactValue
    cost: RationalAmount | None


@dataclass(frozen=True, slots=True)
class CorporateActionInput:
    """Explizite, geldneutrale Umbuchung von Wertpapiermengen und Anschaffungskosten."""
    event_id: str
    kind: str
    effective_date: date
    source_account_id: str
    source_instrument_id: str
    destination_account_id: str
    destination_instrument_id: str
    source_quantity: ExactValue
    destination_quantity: ExactValue
    description: str
    # Beim Spin-off je Quelllot explizit belegter Kostenanteil (0..100 %).
    spin_off_cost_fractions: tuple[tuple[str, RationalAmount], ...] = ()


@dataclass(frozen=True, slots=True)
class CorporateActionReport:
    event_id: str
    created_lot_ids: tuple[str, ...]
    data_revision: int
    uncovered_quantity: str = "0"  # Stücke ohne belegte Tranche (Einstand unbekannt), nur Fusion/Umtausch


@dataclass(frozen=True, slots=True)
class PersistedEventInput:
    event: EventInput
    positions: tuple[PositionInput, ...]
    components: tuple[ComponentInput, ...] = ()
    documents: tuple[DocumentInput, ...] = ()
    event_documents: tuple[EventDocumentInput, ...] = ()
    contributions: tuple[ContributionInput, ...] = ()
    lots: tuple[AcquisitionLotInput, ...] = ()
    lot_allocations: tuple[LotAllocationInput, ...] = ()


@dataclass(frozen=True, slots=True)
class StoredPosition:
    position_id: str
    account_id: str
    currency: str | None
    amount: ExactValue | None
    instrument_id: str | None
    quantity: ExactValue | None
    effective_date: date


@dataclass(frozen=True, slots=True)
class StoredComponent:
    component_id: str
    component_type: str
    amount: ExactValue | None
    currency: str | None
    subtype: str | None = None
    source_evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StoredContribution:
    contribution_id: str
    import_id: str | None
    document_id: str | None
    source_kind: str
    target_type: str
    field_name: str
    action: str
    previous_value_text: str | None
    value_text: str | None


@dataclass(frozen=True, slots=True)
class StoredLot:
    lot_id: str
    account_id: str
    instrument_id: str
    quantity: ExactValue
    acquired_on: date | None
    original_cost: ExactValue | None
    cost_currency: str | None
    origin_position_id: str | None = None


@dataclass(frozen=True, slots=True)
class StoredLotAllocation:
    position_id: str
    lot_id: str
    source_account_id: str
    destination_account_id: str | None
    quantity: ExactValue
    cost: RationalAmount | None


@dataclass(frozen=True, slots=True)
class StoredEvent:
    event: EventInput
    positions: tuple[StoredPosition, ...]
    components: tuple[StoredComponent, ...]
    document_ids: tuple[str, ...]
    contributions: tuple[StoredContribution, ...]
    lots: tuple[StoredLot, ...]
    lot_allocations: tuple[StoredLotAllocation, ...]


class _DecimalSum:
    def __init__(self):
        self.values = []

    def step(self, value):
        if value is not None:
            self.values.append(value)

    def finalize(self):
        return sum_decimal_text(self.values) if self.values else None


def _elapsed_seconds(started_at: str | None, finished_at: str | None) -> int | None:
    """Ganze Sekunden zwischen zwei gespeicherten ISO-Zeitpunkten; unbekannt bleibt None."""
    if not started_at or not finished_at:
        return None
    try:
        start, end = datetime.fromisoformat(started_at), datetime.fromisoformat(finished_at)
        if (start.tzinfo is None) != (end.tzinfo is None):
            return None
        seconds = round((end - start).total_seconds())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


class SQLiteStore:
    """Versionierte SQLite-Datei mit schmalen Schreib-/Lesebelegen."""

    def __init__(self, path: str | Path, migrations_dir: str | Path | None = None, *, actor_id: str | None = None, device_id: str | None = None):
        self.path = Path(path)
        self.migrations_dir = Path(migrations_dir) if migrations_dir else Path(str(files("portman_v10.infrastructure.migrations")))
        # Je Thread: Datenbankkopie für Ergänzungsprobeläufe innerhalb eines Prüfdurchlaufs (complement_preview_session).
        self._complement_snapshot = threading.local()
        local_actor = getpass.getuser().strip() or None
        local_device = socket.gethostname().strip() or None
        self.actor_id = actor_id.strip() if actor_id and actor_id.strip() else local_actor
        self.device_id = device_id.strip() if device_id and device_id.strip() else local_device

    def _record_manual_change(self, connection: sqlite3.Connection, revision: int, entity_type: str, entity_id: str,
                              operation: str, before: dict | None, after: dict | None) -> None:
        connection.execute(
            "INSERT INTO manual_change_log(data_revision,actor_id,device_id,entity_type,entity_id,operation,before_json,after_json) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (revision, self.actor_id, self.device_id, entity_type, entity_id, operation,
             json.dumps(before, ensure_ascii=False, sort_keys=True, separators=(",", ":")) if before is not None else None,
             json.dumps(after, ensure_ascii=False, sort_keys=True, separators=(",", ":")) if after is not None else None),
        )

    @staticmethod
    def _counterparty_key(value: str | None) -> str | None:
        return " ".join(value.casefold().split()) if value and value.strip() else None

    @staticmethod
    def _account_audit_state(connection: sqlite3.Connection, account_id: str) -> dict | None:
        row = connection.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
        if row is None:
            return None
        state = dict(row)
        subtype = connection.execute("SELECT subtype FROM account_subtype_extensions WHERE account_id=?", (account_id,)).fetchone()
        if subtype is not None:
            state["subtype"] = subtype["subtype"]
        state["identifiers"] = [dict(item) for item in connection.execute(
            "SELECT identifier_type,context,value FROM account_identifiers WHERE account_id=? ORDER BY identifier_type,context,value", (account_id,))]
        return state

    @staticmethod
    def _instrument_audit_state(connection: sqlite3.Connection, instrument_id: str) -> dict | None:
        row = connection.execute("SELECT * FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone()
        if row is None:
            return None
        state = dict(row)
        state["identifiers"] = [dict(item) for item in connection.execute(
            "SELECT provider,identifier_type,context,value FROM instrument_identifiers WHERE instrument_id=? ORDER BY provider,identifier_type,context,value", (instrument_id,))]
        return state

    @staticmethod
    def _event_audit_state(connection: sqlite3.Connection, event_id: str | None) -> dict | None:
        if event_id is None:
            return None
        event = connection.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        if event is None:
            return None
        return {
            "event": dict(event),
            "positions": [dict(row) for row in connection.execute("SELECT * FROM positions WHERE event_id=? ORDER BY position_id", (event_id,))],
            "components": [dict(row) for row in connection.execute("SELECT * FROM event_components WHERE event_id=? ORDER BY component_id", (event_id,))],
        }

    def list_audit_changes(self, entity_type: str | None = None, entity_id: str | None = None,
                           cursor: str | None = None, limit: int = 100) -> AuditPage:
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        filter_hash = sha256(json.dumps((entity_type,entity_id), ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            high_water = connection.execute("SELECT COALESCE(MAX(audit_id),0) FROM manual_change_log").fetchone()[0]
            before_id = high_water + 1
            if cursor:
                try:
                    cursor_revision, raw_before, raw_high, cursor_filter_hash = cursor.split(":", 3)
                    if int(cursor_revision) != revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Änderungsprotokoll wurde geändert; Liste neu starten")
                    if cursor_filter_hash != filter_hash:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Filter des Änderungsprotokolls wurden geändert; Liste neu starten")
                    before_id, token_high = int(raw_before), int(raw_high)
                    if before_id < 1 or token_high < before_id or token_high > high_water:
                        raise ValueError("ungültiger Protokollcursor")
                    high_water = token_high
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Protokollcursor ungültig") from error
            clauses = ["data_revision<=?"]
            params: list[object] = [revision]
            if entity_type is not None:
                clauses.append("entity_type=?")
                params.append(entity_type)
            if entity_id is not None:
                clauses.append("entity_id=?")
                params.append(entity_id)
            rows = connection.execute(
                "SELECT * FROM manual_change_log WHERE " + " AND ".join(clauses) +
                " AND audit_id<=? AND audit_id<? ORDER BY audit_id DESC LIMIT ?",
                (*params, high_water, before_id, limit + 1),
            ).fetchall()
            more = len(rows) > limit
            items = tuple(AuditChange(row["audit_id"], row["data_revision"], row["occurred_at"], row["actor_id"], row["device_id"],
                                      row["entity_type"], row["entity_id"], row["operation"], row["before_json"], row["after_json"])
                          for row in rows[:limit])
            next_cursor = f"{revision}:{items[-1].audit_id}:{high_water}:{filter_hash}" if more and items else None
            return AuditPage(items, next_cursor, revision)
        finally:
            connection.close()

    def list_changes_since(self, since_revision: int, cursor: str | None = None, limit: int = 100) -> ChangeFeedPage:
        if since_revision < 0 or not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "since_revision muss nichtnegativ und limit zwischen 1 und 500 sein")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if since_revision > revision:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "since_revision liegt hinter der aktuellen Datenrevision")
            offset = 0
            if cursor:
                try:
                    cursor_revision, cursor_since, raw_offset = cursor.split(":", 2)
                    if int(cursor_revision) != revision or int(cursor_since) != since_revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Änderungsfeed ist veraltet; Abfrage neu starten")
                    offset = int(raw_offset)
                    if offset < 0:
                        raise ValueError("negativer Offset")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Änderungsfeed-Cursor ungültig") from error
            rows = connection.execute(
                "WITH changes AS ("
                " SELECT data_revision AS revision,entity_type,entity_id FROM manual_change_log"
                " WHERE data_revision>? AND data_revision<=?"
                " UNION ALL"
                " SELECT data_revision AS revision,entity_type,entity_id FROM change_feed"
                " WHERE data_revision>? AND data_revision<=?"
                ") SELECT revision,entity_type,entity_id FROM changes"
                " GROUP BY revision,entity_type,entity_id"
                " ORDER BY revision,entity_type,entity_id LIMIT ? OFFSET ?",
                (since_revision, revision, since_revision, revision, limit + 1, offset),
            ).fetchall()
            more = len(rows) > limit
            items = tuple(ChangeFeedItem(row["revision"], row["entity_type"], row["entity_id"]) for row in rows[:limit])
            next_cursor = f"{revision}:{since_revision}:{offset + limit}" if more else None
            return ChangeFeedPage(items, next_cursor, revision)
        finally:
            connection.close()

    @staticmethod
    def _record_import_change_feed(connection: sqlite3.Connection, import_ids: tuple[str, ...], revision: int) -> None:
        for import_id in sorted(set(import_ids)):
            connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) VALUES(?, 'import', ?, ?)",
                               (revision, import_id, import_id))
            connection.execute(
                "INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) "
                "SELECT DISTINCT ?, 'transaction',event_id,? FROM import_contributions WHERE import_id=? AND event_id IS NOT NULL",
                (revision, import_id, import_id),
            )
            connection.execute(
                "INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) "
                "SELECT DISTINCT ?, 'instrument',instrument_id,? FROM import_contributions WHERE import_id=? AND instrument_id IS NOT NULL",
                (revision, import_id, import_id),
            )
            connection.execute(
                "INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) "
                "SELECT DISTINCT ?, 'depot_report',report_id,? FROM depot_report_snapshot_sources WHERE import_id=?",
                (revision, import_id, import_id),
            )

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, isolation_level=None, timeout=30.0)
        self._configure_connection(connection)
        return connection

    def _configure_connection(self, connection: sqlite3.Connection) -> sqlite3.Connection:
        connection.row_factory = sqlite3.Row
        connection.create_function("portman_is_decimal", 1, self._is_canonical_decimal, deterministic=True)
        connection.create_function("portman_is_decimal_positive", 1, self._is_positive_decimal, deterministic=True)
        connection.create_function("portman_is_rational", 1, self._is_canonical_rational, deterministic=True)
        connection.create_aggregate("portman_sum_decimal", 1, _DecimalSum)
        register_decimal_collation(connection)
        register_rational_collation(connection)
        connection.execute("PRAGMA foreign_keys = ON")
        if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            connection.close()
            raise RuntimeError("SQLite-Fremdschlüssel konnten nicht aktiviert werden")
        return connection

    def check_integrity(self) -> IntegrityReport:
        """Vergleicht persistierte Kerndaten read-only; repariert oder schreibt nichts."""
        uri = self.path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.create_aggregate("portman_sum_decimal", 1, _DecimalSum)
        register_decimal_collation(connection)
        register_rational_collation(connection)
        try:
            connection.execute("BEGIN")
            revision_row = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()
            revision = int(revision_row[0]) if revision_row else 0
            findings: list[IntegrityFinding] = []

            stale_rows = connection.execute(
                "SELECT count(*) FROM balance_index WHERE data_revision<>?", (revision,)).fetchone()[0]
            expected = self._expected_balance_index(connection)
            actual = {(row["account_id"], row["asset_key"], row["as_of"]):
                      (row["value_decimal"], row["value_rational"], row["completeness"])
                      for row in connection.execute("SELECT * FROM balance_index")}
            mismatch_count = sum(actual.get(key) != value for key, value in expected.items())
            mismatch_count += sum(key not in expected for key in actual)
            if stale_rows or mismatch_count:
                findings.append(IntegrityFinding("balance_index", "error",
                    "Bestandsindex weicht von Positionen oder Datenrevision ab.", int(stale_rows) + mismatch_count))

            document_rows = connection.execute("SELECT document_id,sha256,relative_path FROM documents").fetchall()
            known_paths = set()
            missing = 0
            for row in document_rows:
                relative = Path(row["relative_path"])
                if relative.is_absolute() or ".." in relative.parts:
                    missing += 1
                    continue
                candidate = self.path.parent / relative
                try:
                    candidate.resolve().relative_to((self.path.parent / "documents").resolve())
                    known_paths.add(candidate.resolve())
                    if candidate.is_symlink() or not candidate.is_file() or sha256(candidate.read_bytes()).hexdigest() != row["sha256"]:
                        missing += 1
                except (OSError, ValueError):
                    missing += 1
            if missing:
                findings.append(IntegrityFinding("missing_document", "error", "Belegdatei fehlt, ist unsicher abgelegt oder stimmt nicht mit ihrem Hash überein.", missing))
            docs_root = self.path.parent / "documents"
            orphans = 0
            if docs_root.is_dir() and not docs_root.is_symlink():
                for candidate in docs_root.rglob("*"):
                    if ".incoming" in candidate.parts:
                        continue
                    if candidate.is_symlink():
                        orphans += 1
                    elif candidate.is_file() and candidate.resolve() not in known_paths:
                        orphans += 1
            if orphans:
                findings.append(IntegrityFinding("orphan_document", "warning", "Dateien in der Belegablage haben keinen Datenbankeintrag.", orphans))

            conflicts = connection.execute(
                "SELECT count(*) FROM (SELECT provider,identifier_type,context,value FROM instrument_identifiers "
                "GROUP BY provider,identifier_type,context,value HAVING count(DISTINCT instrument_id)>1)").fetchone()[0]
            if conflicts:
                findings.append(IntegrityFinding("identifier_conflict", "error", "Eine Instrumentkennung ist mehreren Instrumenten zugeordnet.", int(conflicts)))
            sale_groups = connection.execute(
                "SELECT s.event_id,s.position_id,p.quantity_decimal,s.lot_id,s.allocation_order,s.quantity_decimal AS allocated_quantity,"
                "s.cost_rational,s.proceeds_rational,s.realized_result_rational FROM sale_lot_allocations s "
                "JOIN positions p ON p.position_id=s.position_id ORDER BY s.event_id,s.position_id,s.allocation_order").fetchall()
            grouped_sales = {}
            for row in sale_groups:
                grouped_sales.setdefault((row["event_id"],row["position_id"]),[]).append(row)
            sale_mismatches = 0
            for (_event_id,_position_id),rows in grouped_sales.items():
                allocated = sum_decimal_text([row["allocated_quantity"] for row in rows])
                if rows[0]["quantity_decimal"] is None or compare_decimal_text(allocated, rows[0]["quantity_decimal"].lstrip("-")) != 0:
                    sale_mismatches += 1
                for row in rows:
                    if row["realized_result_rational"] and row["cost_rational"] and row["proceeds_rational"]:
                        result = RationalAmount.from_storage_text(row["realized_result_rational"])
                        cost = RationalAmount.from_storage_text(row["cost_rational"])
                        proceeds = RationalAmount.from_storage_text(row["proceeds_rational"])
                        if result != proceeds - cost:
                            sale_mismatches += 1
            unexplained_sales = connection.execute(
                "SELECT count(*) FROM positions p JOIN events e ON e.event_id=p.event_id "
                "WHERE e.kind='SELL' AND p.quantity_decimal COLLATE PORTMAN_DECIMAL < '0' "
                "AND NOT EXISTS (SELECT 1 FROM sale_lot_allocations a WHERE a.position_id=p.position_id) "
                "AND NOT EXISTS (SELECT 1 FROM sale_lot_reviews r WHERE r.position_id=p.position_id)"
            ).fetchone()[0]
            sale_mismatches += int(unexplained_sales)
            reviews = connection.execute(
                "SELECT r.event_id AS review_event_id,r.position_id,r.sold_quantity_decimal,r.status,p.event_id,p.quantity_decimal,"
                "EXISTS(SELECT 1 FROM sale_lot_allocations a WHERE a.position_id=p.position_id) AS has_allocations "
                "FROM sale_lot_reviews r JOIN positions p ON p.position_id=r.position_id "
                "JOIN events e ON e.event_id=p.event_id WHERE e.kind='SELL'"
            ).fetchall()
            for review in reviews:
                if (review["review_event_id"] != review["event_id"]
                        or review["quantity_decimal"] is None
                        or review["quantity_decimal"].startswith("-") is False
                        or compare_decimal_text(review["sold_quantity_decimal"], review["quantity_decimal"].lstrip("-")) != 0
                        or review["status"] == "unmatched_lots" and review["has_allocations"]
                        or review["status"] == "unknown_costs" and not review["has_allocations"]):
                    sale_mismatches += 1
            if sale_mismatches:
                findings.append(IntegrityFinding("sale_lot_allocation", "error", "FIFO-Zuordnungen, Verkaufsmenge, Ergebnisanteile oder Lot-Prüfvermerke sind unvollständig.", int(sale_mismatches)))
            audit_guard_count = connection.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='trigger' AND name IN ('manual_change_log_no_update','manual_change_log_no_delete')"
            ).fetchone()[0]
            future_audit_rows = connection.execute("SELECT count(*) FROM manual_change_log WHERE data_revision>?", (revision,)).fetchone()[0]
            if audit_guard_count != 2 or future_audit_rows:
                findings.append(IntegrityFinding("audit_log", "error", "Änderungsprotokoll-Schutz oder Revisionsbezug ist beschädigt.",
                                                 int(2 - audit_guard_count) + int(future_audit_rows)))
            pending = connection.execute("SELECT count(*) FROM document_delete_outbox").fetchone()[0]
            if pending:
                findings.append(IntegrityFinding("pending_outbox", "warning", "Dateilöschungen warten in der Outbox.", int(pending)))
            connection.rollback()
            return IntegrityReport(revision, tuple(findings))
        finally:
            connection.close()

    @staticmethod
    def _expected_balance_index(connection: sqlite3.Connection):
        keys = connection.execute(
            "SELECT DISTINCT p.account_id,p.currency,p.instrument_id FROM positions p "
            "UNION SELECT DISTINCT s.depot_account_id,NULL,p.instrument_id FROM depot_report_snapshots s "
            "JOIN depot_report_positions p ON p.report_id=s.report_id"
        ).fetchall()
        expected = {}
        for key in keys:
            account_id, currency, instrument_id = key["account_id"], key["currency"], key["instrument_id"]
            asset_key = f"CURRENCY:{currency}" if currency else f"INSTRUMENT:{instrument_id}"
            params = (account_id, currency, currency, instrument_id, instrument_id)
            openings = connection.execute(
                "SELECT o.effective_date,p.amount_decimal,p.quantity_decimal FROM opening_entries o JOIN positions p ON p.position_id=o.position_id "
                "WHERE p.account_id=? AND ((? IS NOT NULL AND p.currency=?) OR (? IS NOT NULL AND p.instrument_id=?)) ORDER BY o.effective_date", params).fetchall()
            positions = connection.execute(
                "SELECT p.effective_date,p.amount_decimal,p.quantity_decimal," + SQLiteStore._depot_booked_column(connection)
                + ",e.completeness,e.event_id FROM positions p JOIN events e ON e.event_id=p.event_id "
                "LEFT JOIN opening_entries o ON o.event_id=e.event_id WHERE p.account_id=? AND o.event_id IS NULL "
                "AND ((? IS NOT NULL AND p.currency=?) OR (? IS NOT NULL AND p.instrument_id=?)) ORDER BY p.effective_date,p.position_id", params).fetchall()
            resets = connection.execute("SELECT effective_date,residual_quantity FROM corporate_action_resets WHERE account_id=? AND instrument_id=? ORDER BY effective_date", (account_id,instrument_id)).fetchall() if instrument_id else ()
            reports = connection.execute(
                "SELECT s.report_id,s.as_of,portman_sum_decimal(p.quantity_decimal) quantity_decimal FROM depot_report_snapshots s "
                "JOIN depot_report_positions p ON p.report_id=s.report_id "
                "WHERE s.depot_account_id=? AND p.instrument_id=? GROUP BY s.report_id,s.as_of ORDER BY s.as_of,s.report_id",
                (account_id, instrument_id),
            ).fetchall() if instrument_id else ()
            by_date = {}
            for row in openings:
                by_date.setdefault(row["effective_date"], {"openings": [], "positions": [], "reports": []})["openings"].append(row)
            for row in positions:
                by_date.setdefault(row["effective_date"], {"openings": [], "positions": [], "reports": []})["positions"].append(row)
            for row in resets:
                by_date.setdefault(row["effective_date"], {"openings": [], "positions": [], "reports": []})["openings"].append(row)
            for row in reports:
                by_date.setdefault(row["as_of"], {"openings": [], "positions": [], "reports": []})["reports"].append(row)
            # Wie _refresh_balance_index_assets: Kryptokonto ohne Report gilt ab der ersten Stückbuchung als bekannt.
            running, complete = "0", True
            known = (SQLiteStore._bookings_anchor_bestand(connection, account_id, instrument_id, reports)
                     or SQLiteStore._bookings_match_first_report(positions, reports, openings, resets))
            for day in sorted(by_date):
                opening_rows = by_date[day]["openings"]
                position_rows = by_date[day]["positions"]
                if opening_rows:
                    known, running, complete = True, "0", True
                    reset_rows = [row for row in opening_rows if "residual_quantity" in row.keys()]
                    if reset_rows:
                        running = reset_rows[-1]["residual_quantity"]
                        opening_rows = [row for row in opening_rows if "residual_quantity" not in row.keys()]
                if resets and day in {row["effective_date"] for row in resets}:
                    reset_event_ids = {row[0] for row in connection.execute("SELECT event_id FROM corporate_action_resets WHERE account_id=? AND instrument_id=? AND effective_date=?", (account_id,instrument_id,day))}
                    position_rows = [row for row in position_rows if row["event_id"] not in reset_event_ids]
                day_rows = (*opening_rows, *position_rows)
                values = [row["amount_decimal"] if currency else row["quantity_decimal"] for row in day_rows]
                if known:
                    running = sum_decimal_text((running, *(value for value in values if value is not None)))
                    complete = complete and all(value is not None and ("completeness" not in row.keys() or row["completeness"] == "complete") for row, value in zip(day_rows, values))
                report_rows = by_date[day]["reports"]
                if report_rows:
                    report_quantities = {row["quantity_decimal"] for row in report_rows}
                    if len(report_quantities) == 1:
                        # Wie _refresh_balance_index_assets (4.81): nach dem Stichtag gebuchte Stücke zählen zusätzlich.
                        running = sum_decimal_text([next(iter(report_quantities)),
                                                    *SQLiteStore._late_booked_values(SQLiteStore._late_booked_rows(positions), day)])
                        known, complete = True, True
                    else:
                        running, known, complete = "0", False, False
                expected[(account_id, asset_key, day)] = (running if known else None, None, ("complete" if complete else "incomplete") if known else "unknown")
        return expected

    def _stored_document_path(self, relative_path: str) -> Path:
        relative = Path(relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Dokumentpfad muss relativ und innerhalb der V10-Dokumentablage liegen")
        documents_root = (self.path.parent / "documents").resolve()
        candidate = (self.path.parent / relative).resolve()
        try:
            candidate.relative_to(documents_root)
        except ValueError as error:
            raise ValueError("Dokumentpfad verlässt die V10-Dokumentablage") from error
        return candidate

    def register_document(self, *, document_id: str, digest: str, name: str, relative_path: str, media_type: str | None, imported_at: str) -> tuple[Document, bool]:
        """Registriert Metadaten. Rückgabe-Bool besagt, ob die Datei schon bekannt war."""
        with self.transaction() as connection:
            existing = connection.execute("SELECT * FROM documents WHERE sha256 = ?", (digest,)).fetchone()
            if existing is not None:
                size = self._stored_document_path(existing["relative_path"]).stat().st_size
                return Document(existing["document_id"], existing["original_name"], existing["media_type"] or "application/pdf", size, digest), True
            file_path = self._stored_document_path(relative_path)
            if not file_path.is_file():
                raise ValueError("Dokument muss vor den Metadaten atomar abgelegt sein")
            connection.execute("INSERT INTO documents(document_id, sha256, original_name, relative_path, media_type, imported_at) VALUES (?, ?, ?, ?, ?, ?)",
                               (document_id, digest, name, relative_path, media_type, imported_at))
            # Ein neuer Beleg ändert keine Bestände; der unveränderte Index bleibt
            # fachlich gültig und muss nur auf die gemeinsame Datenrevision folgen.
            self._bump_metadata_revision(connection)
            return Document(document_id, name, media_type or "application/pdf", file_path.stat().st_size, digest), False

    def find_document_by_hash(self, digest: str) -> Document | None:
        connection = self.connect()
        try:
            row = connection.execute("SELECT * FROM documents WHERE sha256=?", (digest,)).fetchone()
            if row is None:
                return None
            size = self._stored_document_path(row["relative_path"]).stat().st_size
            return Document(row["document_id"], row["original_name"], row["media_type"] or "application/pdf", size, digest)
        finally:
            connection.close()

    def match_account_identifier(self, identifier_type: str, context: str | None, value: str) -> tuple[str, ...]:
        connection = self.connect()
        try:
            return tuple(row[0] for row in connection.execute(
                "SELECT DISTINCT account_id FROM account_identifiers WHERE lower(identifier_type)=lower(?) AND (? IS NULL OR lower(context)=lower(?)) AND value=? ORDER BY account_id",
                (identifier_type, context, context, value)))
        finally:
            connection.close()

    def match_depots_by_customer_number(self, context: str, customer_number: str) -> tuple[str, ...]:
        """Baader-Steuerbescheinigung (11.12.2026): Depots, deren belegte Depotnummer mit der Stamm-/Kundennummer beginnt
        und länger ist (Stammnummer + Unterkonto, z. B. „1234567-001“). Nur Ziffern, ohne Bindestrich."""
        if not re.fullmatch(r"\d{5,}", customer_number or ""):
            return ()
        connection = self.connect()
        try:
            rows = connection.execute(
                "SELECT DISTINCT a.account_id,ai.value FROM accounts a JOIN account_identifiers ai ON ai.account_id=a.account_id "
                "WHERE a.kind='position' AND lower(ai.identifier_type)='depot_number' AND lower(ai.context)=lower(?) "
                "ORDER BY a.account_id", (context,)).fetchall()
            return tuple(dict.fromkeys(row[0] for row in rows
                                       if (digits := re.sub(r"\D", "", row[1] or "")).startswith(customer_number)
                                       and len(digits) > len(customer_number)))
        finally:
            connection.close()

    def match_credit_card_accounts_by_last_four(self, context: str, last_four: str) -> tuple[str, ...]:
        """Gleicht einen belegten Kartensuffix ab, ohne Kennungen außerhalb des Stores zurückzugeben."""
        if not re.fullmatch(r"\d{4}", last_four or ""):
            return ()
        connection = self.connect()
        try:
            rows = connection.execute(
                "SELECT a.account_id,ai.value FROM accounts a "
                "LEFT JOIN account_subtype_extensions ase ON ase.account_id=a.account_id "
                "JOIN account_identifiers ai ON ai.account_id=a.account_id "
                "WHERE a.kind='cash' AND COALESCE(ase.subtype,a.subtype)='credit_card' "
                "AND lower(ai.identifier_type)='card_number' "
                "AND lower(ai.context)=lower(?) ORDER BY a.account_id,ai.value",
                (context,),
            ).fetchall()
            matches = set()
            for row in rows:
                digits = "".join(character for character in row["value"] if character.isdigit())
                if len(digits) >= 4 and digits[-4:] == last_four:
                    matches.add(row["account_id"])
            return tuple(sorted(matches))
        finally:
            connection.close()

    def crypto_accounts_for_reference(self, reference_account_id: str) -> tuple[str, ...]:
        """4.70: aktive Kryptokonten (Bestandskonto), deren Referenzkonto das angegebene Geldkonto ist."""
        connection = self.connect()
        try:
            return tuple(row[0] for row in connection.execute(
                "SELECT account_id FROM accounts WHERE kind='position' AND subtype='crypto' AND active=1 "
                "AND reference_account_id=? ORDER BY account_id", (reference_account_id,)))
        finally:
            connection.close()

    def match_instrument_identifier(self, identifier_type: str, context: str, value: str) -> tuple[str, ...]:
        connection = self.connect()
        try:
            return tuple(row[0] for row in connection.execute(
                "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE lower(identifier_type)=lower(?) AND lower(context)=lower(?) AND value=? ORDER BY instrument_id",
                (identifier_type, context, value)))
        finally:
            connection.close()

    def account_exists(self, account_id: str) -> bool:
        connection = self.connect()
        try:
            return connection.execute("SELECT 1 FROM accounts WHERE account_id=?", (account_id,)).fetchone() is not None
        finally:
            connection.close()

    def account_kind(self, account_id: str) -> str | None:
        connection = self.connect()
        try:
            row = connection.execute("SELECT kind FROM accounts WHERE account_id=?", (account_id,)).fetchone()
            return row[0] if row else None
        finally:
            connection.close()

    def document_record(self, document_id: str) -> tuple[Document, str] | None:
        connection = self.connect()
        try:
            row = connection.execute("SELECT * FROM documents WHERE document_id = ?", (document_id,)).fetchone()
            if row is None:
                return None
            size = self._stored_document_path(row["relative_path"]).stat().st_size
            return Document(row["document_id"], row["original_name"], row["media_type"] or "application/pdf", size, row["sha256"]), row["relative_path"]
        finally:
            connection.close()

    def create_import_job(self, job: ImportJob, document_ids: tuple[str, ...], account_hint: str | None, parser_version: str, api_version: str, schema_version: str,
                          source_folders: dict | None = None) -> None:
        with self.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id, started_at, status, preview_revision, parser_version, schema_version, parser_api_version) VALUES (?, ?, 'started', 1, ?, ?, ?)",
                               (job.import_id, datetime.now().astimezone().isoformat(), parser_version, schema_version, api_version))
            connection.execute("INSERT INTO import_jobs(job_id, import_id, state, progress, revision, document_count, completed_documents, account_hint, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (job.job_id, job.import_id, job.state, job.progress, job.revision, len(document_ids), 0, account_hint, datetime.now().astimezone().isoformat()))
            folders = source_folders or {}
            connection.executemany("INSERT INTO import_documents(import_id, document_id, source_folder) VALUES (?, ?, ?)",
                                   ((job.import_id, item, folders.get(item)) for item in document_ids))
            connection.executemany("INSERT INTO import_job_documents(job_id, document_id, ordinal, status) VALUES (?, ?, ?, 'queued')", ((job.job_id, item, index) for index, item in enumerate(document_ids)))

    def mark_interrupted_import_jobs(self) -> int:
        with self.transaction() as connection:
            connection.execute("UPDATE reparse_runs SET status='interrupted',finished_at=? WHERE status='running'",
                               (datetime.now().astimezone().isoformat(),))
            rows = connection.execute("SELECT import_id FROM import_jobs WHERE state IN ('queued', 'running')").fetchall()
            connection.execute("UPDATE import_jobs SET state='failed', error_code='JOB_INTERRUPTED', revision=revision+1, updated_at=? WHERE state IN ('queued', 'running')", (datetime.now().astimezone().isoformat(),))
            connection.execute("UPDATE import_job_documents SET status='failed', error_code='JOB_INTERRUPTED' WHERE status='queued' AND job_id IN (SELECT job_id FROM import_jobs WHERE error_code='JOB_INTERRUPTED' AND state='failed')")
            connection.execute("UPDATE import_job_documents SET status='failed', error_code='JOB_INTERRUPTED' WHERE status='queued' AND job_id IN (SELECT job_id FROM import_jobs WHERE error_code='JOB_INTERRUPTED' AND state='failed')")
            connection.execute("UPDATE imports SET status='failed' WHERE status='started' AND import_id IN (SELECT import_id FROM import_jobs WHERE state='failed' AND error_code='JOB_INTERRUPTED')")
            return len(rows)

    def save_import_progress(self, job: ImportJob, documents: tuple[ImportDocumentResult, ...], preview_json: str | None, data_revision: int) -> None:
        with self.transaction() as connection:
            current = connection.execute("SELECT revision FROM import_jobs WHERE job_id=?", (job.job_id,)).fetchone()
            if current is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Importjob nicht gefunden")
            if current[0] != job.revision - 1:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Importjob wurde parallel geändert")
            now = datetime.now().astimezone().isoformat()
            # Erster Abschluss des Einlesens bleibt fest (Dauer); spätere Schritte ändern ihn nicht.
            finished = now if job.state in {"needs_review", "failed", "cancelled", "completed"} else None
            connection.execute("UPDATE import_jobs SET state=?, progress=?, revision=?, completed_documents=?, cancel_requested=?, error_code=?, updated_at=?, "
                               "read_finished_at=COALESCE(read_finished_at, ?) WHERE job_id=?",
                               (job.state, job.progress, job.revision, job.completed_documents, int(job.cancel_requested), job.error_code.value if job.error_code else None, now, finished, job.job_id))
            for index, document in enumerate(documents):
                connection.execute("UPDATE import_job_documents SET status=?, document_type=?, plugin_id=?, plugin_version=?, parser_package_version=?, parser_api_version=?, handler_id=?, parser_schema_version=?, extraction_preparation_version=?, warning_messages_json=?, error_code=? WHERE job_id=? AND document_id=?",
                                   (document.status, document.document_type, document.plugin_id, document.plugin_version, document.parser_package_version, document.parser_api_version, document.handler_id, document.parser_schema_version, document.extraction_preparation_version, json.dumps(document.warning_messages, ensure_ascii=False), document.error_code.value if document.error_code else None, job.job_id, document.document_id))
            if job.state == "cancelled":
                connection.execute("UPDATE import_job_documents SET status='cancelled', error_code='CANCELLED' WHERE job_id=? AND status='queued'", (job.job_id,))
            import_status = "preview" if job.state == "needs_review" else job.state if job.state in {"failed", "cancelled", "completed"} else "started"
            connection.execute("UPDATE imports SET status=?, preview_revision=? WHERE import_id=?",
                               (import_status, 1, job.import_id))
            if preview_json is not None:
                connection.execute("INSERT INTO import_previews(import_id, revision, data_revision, normalized_preview_json, updated_at) VALUES (?, 1, ?, ?, ?) ON CONFLICT(import_id) DO UPDATE SET revision=excluded.revision, data_revision=excluded.data_revision, normalized_preview_json=excluded.normalized_preview_json, updated_at=excluded.updated_at",
                                   (job.import_id, data_revision, preview_json, datetime.now().astimezone().isoformat()))

    def load_import_job(self, job_id: str) -> tuple[ImportJob, tuple[ImportDocumentResult, ...]] | None:
        connection = self.connect()
        try:
            row = connection.execute("SELECT j.*,i.started_at FROM import_jobs j LEFT JOIN imports i ON i.import_id=j.import_id WHERE j.job_id=?", (job_id,)).fetchone()
            if row is None:
                return None
            from portman_v10.application.contracts import ErrorCode
            job = ImportJob(row["job_id"], row["import_id"], row["state"], row["progress"], row["revision"], ErrorCode(row["error_code"]) if row["error_code"] else None, row["document_count"], row["completed_documents"], bool(row["cancel_requested"]),
                            _elapsed_seconds(row["started_at"], row["read_finished_at"]))
            rows = connection.execute("SELECT d.document_id, f.original_name, d.status, d.document_type, d.plugin_id, d.plugin_version, d.parser_package_version, d.parser_api_version, d.handler_id, d.parser_schema_version, d.extraction_preparation_version, d.warning_messages_json, d.error_code FROM import_job_documents d JOIN documents f ON f.document_id=d.document_id WHERE d.job_id=? ORDER BY d.ordinal", (job_id,)).fetchall()
            results = tuple(ImportDocumentResult(r["document_id"], r["original_name"], r["status"], r["document_type"], r["plugin_id"], r["plugin_version"], r["handler_id"], r["parser_schema_version"], tuple(json.loads(r["warning_messages_json"])), ErrorCode(r["error_code"]) if r["error_code"] else None, r["parser_package_version"], r["parser_api_version"], r["extraction_preparation_version"]) for r in rows)
            return job, results
        finally:
            connection.close()

    def load_import_preview_json(self, import_id: str) -> str | None:
        connection = self.connect()
        try:
            row = connection.execute("SELECT normalized_preview_json FROM import_previews WHERE import_id=?", (import_id,)).fetchone()
            return row[0] if row else None
        finally:
            connection.close()

    def find_job_by_import(self, import_id: str) -> str | None:
        connection = self.connect()
        try:
            row = connection.execute("SELECT job_id FROM import_jobs WHERE import_id=?", (import_id,)).fetchone()
            return row[0] if row else None
        finally:
            connection.close()

    def load_import_commit_report(self, import_id: str):
        connection = self.connect()
        try:
            row = connection.execute("SELECT result_text FROM operations WHERE command_type='commit_import' ORDER BY completed_at DESC").fetchall()
            for value in row:
                report = json.loads(value[0])
                if report.get("import_id") == import_id:
                    return report
            return None
        finally:
            connection.close()

    def load_import_preview_revision(self, import_id: str) -> tuple[int, int] | None:
        connection = self.connect()
        try:
            row = connection.execute("SELECT revision, data_revision FROM import_previews WHERE import_id=?", (import_id,)).fetchone()
            return (row[0], row[1]) if row else None
        finally:
            connection.close()

    def load_review_decisions(self, import_id: str) -> tuple[tuple[str, int, int, str], ...]:
        connection = self.connect()
        try:
            return tuple((row["candidate_id"], row["candidate_revision"], row["preview_revision"], row["decision_json"]) for row in connection.execute(
                "SELECT candidate_id, candidate_revision, preview_revision, decision_json FROM import_review_decisions WHERE import_id=? ORDER BY candidate_id, preview_revision DESC", (import_id,)))
        finally:
            connection.close()

    def load_import_preview_bundle(self, import_id: str):
        """Liest Vorschau, Revision und manuelle Entscheidungen aus einem Snapshot."""
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            row = connection.execute("SELECT normalized_preview_json, revision, data_revision FROM import_previews WHERE import_id=?", (import_id,)).fetchone()
            if row is None:
                return None
            decisions = tuple((item["candidate_id"], item["candidate_revision"], item["preview_revision"], item["decision_json"]) for item in connection.execute(
                "SELECT candidate_id, candidate_revision, preview_revision, decision_json FROM import_review_decisions WHERE import_id=? ORDER BY candidate_id, preview_revision DESC", (import_id,)))
            connection.commit()
            return row["normalized_preview_json"], row["revision"], row["data_revision"], decisions
        finally:
            connection.close()

    def load_import_review_guard(self, import_id: str):
        """Liest Importstatus, Vorschau- und aktuelle Datenrevision für die Commit-Vorprüfung."""
        connection = self.connect()
        try:
            row = connection.execute(
                "SELECT i.status AS import_status,p.revision AS preview_revision,p.generation_started_revision,"
                "p.data_revision AS preview_data_revision,"
                "a.data_revision AS current_data_revision FROM imports i "
                "JOIN import_previews p ON p.import_id=i.import_id "
                "JOIN app_state a ON a.singleton=1 WHERE i.import_id=?",
                (import_id,),
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            connection.close()

    def validate_review_generation(self, import_id: str, expected_revision: int) -> bool:
        """True, wenn die Clientrevision zur aktuellen Vorschaugeneration gehört."""
        connection = self.connect()
        try:
            row = connection.execute(
                "SELECT revision,generation_started_revision FROM import_previews WHERE import_id=?", (import_id,)
            ).fetchone()
            return row is not None and row["generation_started_revision"] <= expected_revision <= row["revision"]
        finally:
            connection.close()

    def discard_import(self, import_id: str, expected_revision: int) -> ImportJob:
        """Verwirft eine offene Vorschau atomar; Quelldokumente und Importhistorie bleiben erhalten."""
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT j.*, i.status AS import_status, p.revision AS preview_revision "
                "FROM import_jobs j JOIN imports i ON i.import_id=j.import_id "
                "LEFT JOIN import_previews p ON p.import_id=i.import_id WHERE i.import_id=?",
                (import_id,),
            ).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Import nicht gefunden")
            if row["import_status"] != "preview" or row["state"] != "needs_review" or row["preview_revision"] is None:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur eine offene Vorschau kann verworfen werden")
            if row["preview_revision"] != expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau-Revision ist veraltet")
            updated_revision = row["revision"] + 1
            connection.execute(
                "UPDATE imports SET status='cancelled' WHERE import_id=? AND status='preview'", (import_id,)
            )
            connection.execute(
                "UPDATE import_jobs SET state='cancelled', progress=100, revision=?, cancel_requested=0, updated_at=? "
                "WHERE import_id=? AND state='needs_review'",
                (updated_revision, datetime.now().astimezone().isoformat(), import_id),
            )
            connection.execute("DELETE FROM import_review_decisions WHERE import_id=?", (import_id,))
            connection.execute("DELETE FROM import_previews WHERE import_id=?", (import_id,))
            return ImportJob(
                row["job_id"], import_id, "cancelled", 100, updated_revision, None,
                row["document_count"], row["completed_documents"], False,
            )

    def preview_delete_imports(self, import_ids: tuple[str, ...]):
        """Liefert ohne Schreibzugriff Buchungsblocker und Instrumentherkünfte der Auswahl."""
        from portman_v10.application.contracts import DeleteImportContribution, DeleteImportPreview

        selected = tuple(sorted(set(value for value in import_ids if value)))
        if not selected:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mindestens ein Import muss ausgewählt sein")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            marks = ",".join("?" for _ in selected)
            found = {row[0] for row in connection.execute(
                f"SELECT import_id FROM imports WHERE import_id IN ({marks})", selected)}
            if found != set(selected):
                raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein Import wurde nicht gefunden")
            blocking = tuple(DeleteImportContribution(
                row["import_id"], row["target_type"], row["target_id"],
                "Buchungsbeitrag" if row["target_type"] in {"event", "account"} else "Nicht freigebbare Instrumentherkunft",
            ) for row in connection.execute(
                f"SELECT c.import_id,c.target_type,COALESCE(c.event_id,c.account_id,c.instrument_id) AS target_id "
                f"FROM import_contributions c WHERE c.import_id IN ({marks}) AND NOT (c.target_type='instrument' AND c.action='create') "
                "ORDER BY c.import_id,c.target_type,target_id", selected))
            origins = []
            for row in connection.execute(
                f"SELECT c.import_id,c.instrument_id,i.name FROM import_contributions c JOIN instruments i ON i.instrument_id=c.instrument_id "
                f"WHERE c.import_id IN ({marks}) AND c.target_type='instrument' AND c.action='create' ORDER BY c.import_id,c.instrument_id", selected):
                used_position = connection.execute("SELECT 1 FROM positions WHERE instrument_id=? LIMIT 1", (row["instrument_id"],)).fetchone()
                used_lot = connection.execute("SELECT 1 FROM acquisition_lots WHERE instrument_id=? LIMIT 1", (row["instrument_id"],)).fetchone()
                active_origin = connection.execute(
                    "SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id "
                    "WHERE c.instrument_id=? AND c.target_type='instrument' AND c.action='create' AND i.status='committed' LIMIT 1",
                    (row["instrument_id"],)).fetchone()
                reason = ("Instrument ist in einer Position verwendet" if used_position else
                          "Instrument ist in einem Anschaffungslot verwendet" if used_lot else
                          "Instrumentherkunft eines aktiven Imports" if active_origin else
                          f"Instrumentherkunft kann freigegeben werden: {row['name']}")
                origins.append(DeleteImportContribution(row["import_id"], "instrument", row["instrument_id"], reason, row["name"]))
            connection.commit()
            return DeleteImportPreview(selected, revision, blocking, tuple(origins))
        finally:
            connection.close()

    def delete_imports(self, import_ids: tuple[str, ...], expected_data_revision: int, request_id: str | None = None,
                       release_instrument_origins: bool = False) -> int:
        """Löscht eine Auswahl atomar und plant nicht mehr referenzierte Dokumente zur Bereinigung ein."""
        import_ids = tuple(sorted(set(value for value in import_ids if value)))
        if not import_ids:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mindestens ein Import muss ausgewählt sein")
        input_hash = sha256(json.dumps({"import_ids": import_ids, "expected_data_revision": expected_data_revision,
                                        "release_instrument_origins": release_instrument_origins},
                                       sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        request_id = request_id or f"delete-imports-{input_hash}"
        if not request_id.strip():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "request_id darf nicht leer sein")
        with self.transaction() as connection:
            previous = connection.execute("SELECT command_type,input_hash,result_text FROM operations WHERE request_id=?", (request_id,)).fetchone()
            if previous:
                if previous["command_type"] != "delete_imports" or previous["input_hash"] != input_hash:
                    raise ApplicationError(ErrorCode.REQUEST_ID_REUSED, "request_id wurde bereits für eine andere Eingabe verwendet")
                return int(json.loads(previous["result_text"])["deleted_count"])
            current_revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if current_revision != expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Datenrevision ist veraltet")
            placeholders = ",".join("?" for _ in import_ids)
            rows = connection.execute(
                f"SELECT i.import_id,i.status AS import_status,j.job_id,j.state AS job_status "
                f"FROM imports i LEFT JOIN import_jobs j ON j.import_id=i.import_id "
                f"WHERE i.import_id IN ({placeholders})", import_ids,
            ).fetchall()
            if len(rows) != len(import_ids):
                raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein Import wurde nicht gefunden")
            for row in rows:
                allowed = row["import_status"] in {"cancelled", "failed"} and row["job_status"] == row["import_status"]
                allowed = allowed or (row["import_status"] == "rolled_back" and row["job_status"] == "completed")
                if not allowed:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur abgebrochene, fehlgeschlagene oder zurückgenommene Importe können gelöscht werden")
            contribution_rows = connection.execute(
                f"SELECT c.import_id,c.target_type,c.action,c.instrument_id,i.name "
                f"FROM import_contributions c LEFT JOIN instruments i ON i.instrument_id=c.instrument_id "
                f"WHERE c.import_id IN ({placeholders})", import_ids,
            ).fetchall()
            origins_to_release = []
            for contribution in contribution_rows:
                if contribution["target_type"] != "instrument" or contribution["action"] != "create":
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mindestens ein Import hat noch Buchungsbeiträge; nichts wurde gelöscht")
                instrument_id = contribution["instrument_id"]
                if not release_instrument_origins:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mindestens ein Import hat noch eine verbliebene Instrumentherkunft; nichts wurde gelöscht")
                if connection.execute("SELECT 1 FROM positions WHERE instrument_id=? LIMIT 1", (instrument_id,)).fetchone():
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"Instrumentherkunft {instrument_id} ist noch in einer Position verwendet; nichts wurde gelöscht")
                if connection.execute("SELECT 1 FROM acquisition_lots WHERE instrument_id=? LIMIT 1", (instrument_id,)).fetchone():
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"Instrumentherkunft {instrument_id} ist noch in einem Anschaffungslot verwendet; nichts wurde gelöscht")
                if connection.execute(
                    "SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id "
                    "WHERE c.instrument_id=? AND c.import_id NOT IN (" + placeholders + ") "
                    "AND c.target_type='instrument' AND c.action='create' AND i.status='committed' LIMIT 1",
                    (instrument_id, *import_ids),
                ).fetchone():
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"Instrumentherkunft {instrument_id} wird von einem aktiven Import verwendet; nichts wurde gelöscht")
                origins_to_release.append((contribution["import_id"], instrument_id, contribution["name"]))
            if origins_to_release:
                revision_for_audit = current_revision + 1
                for origin_import_id, instrument_id, instrument_name in origins_to_release:
                    self._record_manual_change(connection, revision_for_audit, "instrument_origin", instrument_id,
                                               "update", {"import_id": origin_import_id, "name": instrument_name},
                                               {"origin_released": True})
                    # Stammsatz bleibt; nur der Herkunftsverweis auf den gelöschten Import wird gelöst (Fremdschlüssel).
                    connection.execute("UPDATE instruments SET created_by_import_id=NULL WHERE instrument_id=? AND created_by_import_id=?",
                                       (instrument_id, origin_import_id))
                connection.execute(
                    f"DELETE FROM import_contributions WHERE import_id IN ({placeholders}) AND target_type='instrument' AND action='create'",
                    import_ids,
                )
                connection.execute(f"DELETE FROM document_assignments WHERE import_id IN ({placeholders})", import_ids)

            connection.execute(f"DELETE FROM tax_consumption_sources WHERE import_id IN ({placeholders})", import_ids)
            connection.execute("DELETE FROM tax_consumption_statements WHERE NOT EXISTS (SELECT 1 FROM tax_consumption_sources s WHERE s.statement_id=tax_consumption_statements.statement_id)")

            document_ids = {row[0] for row in connection.execute(
                f"SELECT document_id FROM import_documents WHERE import_id IN ({placeholders}) "
                f"UNION SELECT jd.document_id FROM import_job_documents jd JOIN import_jobs j ON j.job_id=jd.job_id "
                f"WHERE j.import_id IN ({placeholders})", (*import_ids, *import_ids))}
            job_ids = tuple(row["job_id"] for row in rows if row["job_id"])
            # Rücknahmeberichte sind gespeicherte Replay-Ergebnisse. Entferne ganze
            # Berichte, die eine dauerhaft gelöschte Import-ID nennen.
            connection.execute(
                "DELETE FROM operations WHERE command_type='rollback_imports' AND request_id IN ("
                "SELECT o.request_id FROM operations o, json_each(o.result_text,'$.removed_import_ids') r "
                f"WHERE r.value IN ({placeholders}))", import_ids,
            )
            connection.execute(f"DELETE FROM import_review_decisions WHERE import_id IN ({placeholders})", import_ids)
            connection.execute(f"DELETE FROM import_previews WHERE import_id IN ({placeholders})", import_ids)
            if job_ids:
                connection.execute(f"DELETE FROM import_job_documents WHERE job_id IN ({','.join('?' for _ in job_ids)})", job_ids)
            connection.execute(f"DELETE FROM import_documents WHERE import_id IN ({placeholders})", import_ids)
            connection.execute(f"DELETE FROM import_jobs WHERE import_id IN ({placeholders})", import_ids)
            # Der Änderungsfeed bleibt als historischer Sync-Nachweis bestehen,
            # auch wenn ein abgeschlossener Import endgültig entfernt wird.
            connection.execute(f"UPDATE change_feed SET source_import_id=NULL WHERE source_import_id IN ({placeholders})", import_ids)
            connection.execute(f"DELETE FROM depot_report_snapshot_sources WHERE import_id IN ({placeholders})", import_ids)
            connection.execute("DELETE FROM depot_report_snapshots WHERE NOT EXISTS (SELECT 1 FROM depot_report_snapshot_sources s WHERE s.report_id=depot_report_snapshots.report_id)")
            connection.execute(f"DELETE FROM imports WHERE import_id IN ({placeholders})", import_ids)

            for document_id in document_ids:
                referenced = connection.execute(
                    "SELECT 1 FROM event_documents WHERE document_id=? "
                    "UNION ALL SELECT 1 FROM import_documents WHERE document_id=? "
                    "UNION ALL SELECT 1 FROM import_job_documents WHERE document_id=? "
                    "UNION ALL SELECT 1 FROM import_contributions WHERE document_id=? "
                    "UNION ALL SELECT 1 FROM tax_consumption_sources WHERE document_id=? "
                    "UNION ALL SELECT 1 FROM depot_report_snapshots WHERE document_id=? LIMIT 1",
                    (document_id, document_id, document_id, document_id, document_id, document_id),
                ).fetchone()
                if referenced:
                    continue
                document = connection.execute("SELECT relative_path FROM documents WHERE document_id=?", (document_id,)).fetchone()
                if document is None:
                    continue
                connection.execute(
                    "INSERT OR IGNORE INTO document_delete_outbox(document_id,relative_path,created_at) VALUES(?,?,?)",
                    (document_id, document["relative_path"], datetime.now().astimezone().isoformat()),
                )
                connection.execute("DELETE FROM documents WHERE document_id=?", (document_id,))
            # Gelöschte Importe haben keine Buchungen mehr; der Bestandsindex bleibt gültig und
            # muss die neue Revision tragen, sonst gilt er danach überall als veraltet.
            revision = self._bump_metadata_revision(connection, refresh_index_revision=True)
            connection.execute("DELETE FROM rollback_plans WHERE data_revision<>?", (revision,))
            connection.execute("INSERT INTO operations(request_id,command_type,input_hash,result_text,completed_at) VALUES(?, 'delete_imports', ?, ?, ?)",
                               (request_id, input_hash, json.dumps({"deleted_count": len(import_ids)}, sort_keys=True), datetime.now().astimezone().isoformat()))
            return len(import_ids)

    def process_document_delete_outbox(self, delete_file) -> int:
        """Löscht Outboxdateien unter Schreibsperre; Fehler lassen den Auftrag wiederholbar stehen."""
        removed = 0
        while True:
            try:
                with self.transaction() as connection:
                    row = connection.execute(
                        "SELECT document_id,relative_path FROM document_delete_outbox ORDER BY created_at,document_id LIMIT 1"
                    ).fetchone()
                    if row is None:
                        return removed
                    if connection.execute("SELECT 1 FROM documents WHERE relative_path=? LIMIT 1", (row["relative_path"],)).fetchone():
                        connection.execute("DELETE FROM document_delete_outbox WHERE document_id=?", (row["document_id"],))
                        continue
                    delete_file(row["relative_path"])
                    connection.execute("DELETE FROM document_delete_outbox WHERE document_id=?", (row["document_id"],))
                    removed += 1
            except OSError:
                return removed

    def save_review_decision(self, import_id: str, candidate_id: str, preview_revision: int, candidate_revision: int, decision_json: str, *, preview_json: str | None = None) -> None:
        with self.transaction() as connection:
            previous = connection.execute("SELECT candidate_revision,decision_json FROM import_review_decisions WHERE import_id=? AND candidate_id=? ORDER BY preview_revision DESC LIMIT 1", (import_id,candidate_id)).fetchone()
            current = connection.execute("SELECT revision,generation_started_revision FROM import_previews WHERE import_id=?", (import_id,)).fetchone()
            if current is None:
                raise KeyError(import_id)
            if not current["generation_started_revision"] <= preview_revision <= current["revision"]:
                raise ValueError("stale preview revision")
            if previous is not None and previous["candidate_revision"] == candidate_revision:
                try:
                    same_decision = json.loads(previous["decision_json"]) == json.loads(decision_json)
                except (TypeError, json.JSONDecodeError):
                    same_decision = previous["decision_json"] == decision_json
                if same_decision:
                    return
                if preview_revision < current["revision"]:
                    raise ValueError("candidate decision was already changed")
            connection.execute("INSERT INTO import_review_decisions(import_id, candidate_id, candidate_revision, preview_revision, decision_json, created_at) VALUES (?, ?, ?, ?, ?, ?)", (import_id, candidate_id, candidate_revision, current["revision"], decision_json, datetime.now().astimezone().isoformat()))
            connection.execute("UPDATE import_previews SET revision=revision+1, normalized_preview_json=COALESCE(?, normalized_preview_json) WHERE import_id=?", (preview_json, import_id))
            connection.execute("UPDATE imports SET preview_revision=preview_revision+1 WHERE import_id=?", (import_id,))
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            self._record_manual_change(connection, revision, "import_review_decision", f"{import_id}:{candidate_id}", "decision",
                                       {"decision_json": previous["decision_json"]} if previous else None, {"decision_json": decision_json})

    def save_review_decisions(self, import_id: str, preview_revision: int, decisions: tuple[tuple[str, int, str], ...]) -> None:
        """Speichert mehrere Kandidatenentscheidungen atomar innerhalb derselben Vorschaugeneration."""
        with self.transaction() as connection:
            current = connection.execute(
                "SELECT revision,generation_started_revision FROM import_previews WHERE import_id=?", (import_id,)
            ).fetchone()
            if current is None:
                raise KeyError(import_id)
            if not current["generation_started_revision"] <= preview_revision <= current["revision"]:
                raise ValueError("stale preview revision")
            if len({candidate_id for candidate_id, _revision, _json in decisions}) != len(decisions):
                raise ValueError("duplicate candidate decision")
            previous_values = {}
            for candidate_id, candidate_revision, decision_json in decisions:
                previous = connection.execute(
                    "SELECT candidate_revision,decision_json FROM import_review_decisions "
                    "WHERE import_id=? AND candidate_id=? ORDER BY preview_revision DESC LIMIT 1",
                    (import_id, candidate_id),
                ).fetchone()
                previous_values[candidate_id] = previous
                if previous is not None and previous["candidate_revision"] == candidate_revision:
                    try:
                        same = json.loads(previous["decision_json"]) == json.loads(decision_json)
                    except (TypeError, json.JSONDecodeError):
                        same = previous["decision_json"] == decision_json
                    if same:
                        continue
                    if preview_revision < current["revision"]:
                        raise ValueError("candidate decision was already changed")
            changed = []
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            for candidate_id, candidate_revision, decision_json in decisions:
                previous = previous_values[candidate_id]
                if previous is not None and previous["candidate_revision"] == candidate_revision:
                    try:
                        if json.loads(previous["decision_json"]) == json.loads(decision_json):
                            continue
                    except (TypeError, json.JSONDecodeError):
                        if previous["decision_json"] == decision_json:
                            continue
                connection.execute(
                    "INSERT INTO import_review_decisions(import_id,candidate_id,candidate_revision,preview_revision,decision_json,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (import_id, candidate_id, candidate_revision, current["revision"], decision_json,
                     datetime.now().astimezone().isoformat()),
                )
                self._record_manual_change(
                    connection, revision, "import_review_decision", f"{import_id}:{candidate_id}", "decision",
                    {"decision_json": previous["decision_json"]} if previous else None,
                    {"decision_json": decision_json},
                )
                changed.append(candidate_id)
            if changed:
                connection.execute("UPDATE import_previews SET revision=revision+? WHERE import_id=?", (len(changed), import_id))
                connection.execute("UPDATE imports SET preview_revision=preview_revision+? WHERE import_id=?", (len(changed), import_id))

    def replace_import_preview_items(self, import_id: str, expected_revision: int, preview_json: str) -> None:
        with self.transaction() as connection:
            row = connection.execute("SELECT revision FROM import_previews WHERE import_id=?", (import_id,)).fetchone()
            if row is None or row[0] != expected_revision:
                raise ValueError("stale preview revision")
            connection.execute("UPDATE import_previews SET normalized_preview_json=? WHERE import_id=?", (preview_json, import_id))

    def rebuild_import_preview_items(self, import_id: str, expected_revision: int, preview_json: str) -> int:
        """Eröffnet eine neue Vorschaugeneration; alte Prüfentscheidungen können sie nicht verändern."""
        with self.transaction() as connection:
            row = connection.execute("SELECT revision FROM import_previews WHERE import_id=?", (import_id,)).fetchone()
            if row is None or row[0] != expected_revision:
                raise ValueError("stale preview revision")
            new_revision = row[0] + 1
            connection.execute(
                "UPDATE import_previews SET normalized_preview_json=?,revision=?,generation_started_revision=? WHERE import_id=?",
                (preview_json, new_revision, new_revision, import_id),
            )
            connection.execute("UPDATE imports SET preview_revision=? WHERE import_id=?", (new_revision, import_id))
            return new_revision

    def commit_import(self, command, preview, decisions):
        """Revalidiert und übernimmt eine Vorschau atomar; BEGIN IMMEDIATE serialisiert Writer."""
        from portman_v10.application.contracts import ApplicationError, CommitReport, ErrorCode

        command_text = json.dumps({"import_id": command.import_id, "preview_revision": command.preview_revision}, sort_keys=True, separators=(",", ":"))
        input_hash = sha256(command_text.encode()).hexdigest()
        with self.transaction() as connection:
            unknown_purchases_before = self._unknown_purchase_keys(connection)
            operation = connection.execute("SELECT command_type, input_hash, result_text FROM operations WHERE request_id=?", (command.request_id,)).fetchone()
            if operation:
                if operation["command_type"] != "commit_import" or operation["input_hash"] != input_hash:
                    raise ApplicationError(ErrorCode.REQUEST_ID_REUSED, "request_id wurde bereits für eine andere Eingabe verwendet")
                raw = json.loads(operation["result_text"])
                return CommitReport(raw["import_id"], tuple(raw["event_ids"]), raw["data_revision"], True,
                                    tuple(raw.get("created_event_ids", ())), tuple(raw.get("linked_event_ids", ())),
                                    tuple(raw.get("created_instrument_ids", ())), tuple(raw.get("report_snapshot_ids", ())),
                                    tuple(raw.get("parked_assignment_ids", ())))

            stored = connection.execute("SELECT revision, data_revision FROM import_previews WHERE import_id=?", (command.import_id,)).fetchone()
            current_revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if stored is None or stored["revision"] != command.preview_revision or stored["data_revision"] != current_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Vorschau oder Datenbestand hat sich geändert; bitte neu prüfen")
            if preview.revision != stored["revision"] or preview.data_revision != stored["data_revision"]:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Übergebene Vorschau ist nicht mehr aktuell")
            if any(check.data_revision is not None and check.data_revision != current_revision
                   for item in preview.items for check in item.balance_checks):
                raise ApplicationError(ErrorCode.STALE_REVISION, "Bestandsindex änderte sich während der Saldenprüfung; bitte Import erneut prüfen")
            import_row = connection.execute("SELECT status, parser_version, schema_version FROM imports WHERE import_id=?", (command.import_id,)).fetchone()
            if import_row is None or import_row["status"] != "preview":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Dieser Import ist nicht übernahmebereit")
            decision_rows = connection.execute("SELECT candidate_id, candidate_revision, preview_revision, decision_json FROM import_review_decisions WHERE import_id=? ORDER BY candidate_id, preview_revision DESC", (command.import_id,)).fetchall()
            latest_decisions = {}
            for row in decision_rows:
                if row["candidate_id"] in latest_decisions:
                    continue
                latest_decisions[row["candidate_id"]] = (row["candidate_revision"], row["preview_revision"], json.loads(row["decision_json"]))
            preview_items = {item.candidate_id: item for item in preview.items}
            candidates = []
            reversal_cash_targets = {}
            automatically_decided = set()
            for candidate_id, item in sorted(preview_items.items()):
                if item.review_status in {"information", "error", "duplicate_file"}:
                    if not self._is_tax_information_candidate(item):
                        continue
                    decision_record = latest_decisions.get(candidate_id)
                    if not decision_record and self._is_advance_tax_notice(item):
                        automatically_decided.add(candidate_id)
                        candidates.append((item, "record_tax_notice", None) if self._advance_tax_notice_ready(item) else (item, "park", None))
                        continue
                    if not decision_record:
                        tax_targets = self._tax_information_target_ids(connection, item)
                        if not tax_targets:
                            automatically_decided.add(candidate_id)
                            candidates.append((item, "park", None))
                        elif len(tax_targets) == 1:
                            automatically_decided.add(candidate_id)
                            linkable = self._can_link_tax_information(connection, item, tax_targets[0], command.import_id)
                            candidates.append((item, "link_tax_details", tax_targets[0]) if linkable else (item, "park", None))
                        continue
                    candidate_revision, decision_revision, decision = decision_record
                    if candidate_revision != item.revision or decision_revision > stored["revision"]:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Kandidatenentscheidung ist nicht zur aktuellen Vorschau passend")
                    if decision["decision"] == "ignore":
                        continue
                    if decision["decision"] == "park":
                        candidates.append((item, "park", None))
                        continue
                    if decision["decision"] == "accept" and self._is_advance_tax_notice(item):
                        if not self._advance_tax_notice_ready(item):
                            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Vorabpauschale ohne eindeutiges Instrument oder Zuflusstag")
                        candidates.append((item, "record_tax_notice", None))
                        continue
                    target_id = decision.get("target_id")
                    if (decision["decision"] != "link" or not target_id
                            or not self._can_link_tax_information(connection, item, target_id, command.import_id)):
                        raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Steuerdetails können nicht sicher an dieses Ertragsereignis ergänzt werden")
                    candidates.append((item, "link_tax_details", target_id))
                    continue
                decision_record = latest_decisions.get(candidate_id)
                if not decision_record:
                    automatically_decided.add(candidate_id)
                    already = self._already_imported_action(connection, item)
                    auto_link_target = None if already else (self._auto_finanzreport_link_target(connection, item)
                                                             or self._deka_auto_link_target(connection, item))
                    if already is not None:
                        decision = {"decision": already[0], "target_id": already[1]}
                    elif auto_link_target:
                        decision = {"decision": "link", "target_id": auto_link_target}
                    elif self._can_park_document_candidate(item):
                        decision = {"decision": "park"}
                    elif (self._can_accept_unmatched_finanzreport(item)
                          or self._can_accept_unreferenced_comdirect_income(item)
                          or self._can_auto_accept_with_store(connection, item)):
                        decision = {"decision": "accept"}
                    else:
                        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Jeder Buchungskandidat muss ausdrücklich angenommen oder ignoriert werden")
                    candidate_revision, decision_revision = item.revision, stored["revision"]
                else:
                    candidate_revision, decision_revision, decision = decision_record
                if candidate_revision != item.revision or decision_revision > stored["revision"]:
                    raise ApplicationError(ErrorCode.STALE_REVISION, "Kandidatenentscheidung ist nicht zur aktuellen Vorschau passend")
                action = decision["decision"]
                if action == "ignore":
                    continue
                if action == "park":
                    if not self._can_park_document_candidate(item):
                        raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                               "Nur vollständige Wertpapierabrechnungen, Ertrags-/Dividendengutschriften und Steuermitteilungen können als offener Beleg abgelegt werden")
                    candidates.append((item, "park", None))
                    continue
                if self._is_dividend_reversal_candidate(item):
                    if action != "link":
                        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Dividendenstorno muss einer Originalgutschrift und einer tatsächlichen Kontobelastung zugeordnet oder ignoriert werden")
                    original_id = decision.get("target_id")
                    cash_id = decision.get("related_event_id")
                    if not any(target.original_event_id == original_id and target.cash_event_id == cash_id
                               for target in self._dividend_reversal_targets(connection, item)):
                        raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Stornoziele sind nicht mehr belegbar oder passen nicht zusammen")
                    reversal_cash_targets[item.candidate_id] = cash_id
                    candidates.append((item, "link_reversal", original_id))
                    continue
                if item.report_snapshot is not None:
                    snapshot = item.report_snapshot
                    if (item.plugin_id, item.handler_id) not in REPORT_SNAPSHOT_HANDLERS:
                        raise ApplicationError(ErrorCode.UNSUPPORTED_DOCUMENT, "Stichtagsübernahme ist für diesen Belegtyp nicht freigegeben")
                    if action != "accept" or not snapshot.complete:
                        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Depotbestand benötigt eindeutige Zuordnungen und eine ausdrückliche Bestätigung")
                    if not snapshot.depot_account_id or not snapshot.as_of or (not snapshot.positions and (item.plugin_id,item.handler_id) not in ONLINE_REPORT_HANDLERS):
                        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Depotbestand hat kein Depot, keinen Stichtag oder keine Positionen")
                    if any((not position.instrument_id and not (
                            position.security_id and position.security_identifier_type in {"ISIN", "WKN"}
                            and (position.security_identifier_type != "ISIN" or _valid_isin(position.security_id))
                            and (position.security_identifier_type != "WKN" or re.fullmatch(r"[A-Z0-9]{6}", position.security_id))
                        )) or not position.quantity or Decimal(position.quantity.text) < 0 for position in snapshot.positions):
                        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Depotbestand enthält eine nicht zugeordnete oder ungültige Position")
                    candidates.append((item, action, None))
                    continue
                if (not any(value.value is not None for value in item.dates)
                        and not any(movement.date is not None for movement in item.movements)):
                    raise ApplicationError(
                        ErrorCode.VALIDATION_ERROR,
                        f"Kandidat {item.candidate_id}: belegtes Buchungsdatum fehlt",
                    )
                self._validate_comdirect_sale_quantity(item)
                self._validate_import_candidate_targets(connection, item)
                repeated_document_link = action == "link" and any(value.code == ErrorCode.POSSIBLE_DUPLICATE and value.related_event_id for value in item.conflicts) and connection.execute("SELECT 1 FROM event_documents WHERE event_id=? AND document_id=?", (decision.get("target_id"), item.document_id)).fetchone() is not None
                if repeated_document_link:
                    if not decision.get("target_id"):
                        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Wiederimport benötigt das bereits verknüpfte Zielereignis")
                    candidates.append((item, action, decision.get("target_id")))
                    continue
                if item.conflicts and not (action == "link" and all(value.code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT} for value in item.conflicts)) \
                        and not (action == "accept_unmatched" and (self._can_accept_unmatched_finanzreport(item)
                                                                   or self._can_accept_in_document_duplicate(item))):
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Widersprüchliche Kandidaten können nicht übernommen werden")
                unmatched_finanzreport = ((action in {"accept", "accept_unmatched"} and self._can_accept_unmatched_finanzreport(item))
                                          or (action == "accept_unmatched" and self._can_accept_in_document_duplicate(item)))
                unreferenced_comdirect_income = action == "accept" and self._can_accept_unreferenced_comdirect_income(item)
                baader_candidate = (item.plugin_id, item.handler_id, item.kind) in BAADER_TRADE_KINDS
                if unmatched_finanzreport:
                    movement = item.movements[0]
                    account = connection.execute("SELECT kind,currency FROM accounts WHERE account_id=?", (movement.account_id,)).fetchone()
                    if account is None or account["kind"] != "cash" or account["currency"] != movement.currency:
                        raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT, "Finanzreport-Ziel muss ein Geldkonto mit derselben Währung sein")
                report_candidate = (item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS)
                recognized_reference = dict(item.references).get("bank_reference")
                recognized_report_link = False
                if (action == "link" and report_candidate and recognized_reference
                        and dict(item.references).get("bank_reference_status") == "RECOGNIZED"
                        and item.review_status == "complete_candidate" and not item.missing_fields
                        and not item.missing_codes and not item.warnings and len(item.conflicts) == 1
                        and item.conflicts[0].code == ErrorCode.POSSIBLE_DUPLICATE
                        and item.conflicts[0].related_event_id == decision.get("target_id")):
                    recognized_target = connection.execute(
                        "SELECT kind,bank_reference,reference_context FROM events WHERE event_id=?",
                        (decision.get("target_id"),),
                    ).fetchone()
                    recognized_report_link = bool(
                        recognized_target
                        and len(item.movements) == 1
                        and (recognized_target["kind"] != "CASH_BOOKING"
                             or (recognized_target["bank_reference"] == recognized_reference
                                 and recognized_target["reference_context"] == item.movements[0].account_id))
                        and self._can_link_finanzreport_evidence(
                            connection, item, decision.get("target_id"), recognized_target["kind"],
                        )
                    )
                linked_finanzreport_match = (
                    action == "link"
                    and (recognized_report_link or (
                        ((item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS)
                        or (item.plugin_id, item.handler_id, item.kind) in TRANSACTION_DOCUMENT_KINDS
                    )
                    and set(item.missing_codes) == {"BANK_REFERENCE_MISSING"}
                    and item.review_status == "needs_review"
                    and decision.get("target_id")
                    and any(value.code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT}
                            and value.related_event_id == decision.get("target_id") for value in item.conflicts)
                    ))
                )
                target = connection.execute("SELECT kind FROM events WHERE event_id=?", (decision.get("target_id"),)).fetchone() if decision.get("target_id") else None
                linked_unreferenced_comdirect_income = (
                    action == "link" and self._is_unreferenced_comdirect_income_candidate(item)
                    and target is not None and len(item.conflicts) > 0
                    and all(value.code == ErrorCode.POSSIBLE_DUPLICATE for value in item.conflicts)
                    and any(value.related_event_id == decision.get("target_id") for value in item.conflicts)
                    and self._can_link_finanzreport_evidence(connection, item, decision.get("target_id"), target["kind"])
                )
                # V10-120: Ziel durch den Buchungstext der Reportbuchung belegt (Bruttobetrag, WKN/ISIN).
                linked_income_text = (
                    action == "link" and target is not None
                    and (item.plugin_id, item.handler_id, item.kind) in _INCOME_DOCUMENT_KEYS
                    and self._explicit_text_link_warnings_ok(item)
                    and all(code in _TEXT_LINK_TOLERATED_CODES for code in item.missing_codes)
                    and decision.get("target_id") in {event_id for event_id, _effective in self._income_text_targets(connection, item)}
                    and self._can_link_finanzreport_evidence(connection, self._align_income_to_text_target(
                        connection, item, decision.get("target_id")), decision.get("target_id"), target["kind"])
                )
                linked_purchase_text = (
                    action == "link" and target is not None
                    and self._purchase_text_link_allowed(connection, item, decision.get("target_id"), target["kind"])
                )
                linked_baader_complement = (
                    action == "link" and baader_candidate and not item.warnings
                    and set(item.missing_codes) == {"CASH_EXPECTED_ONLY"}
                    and item.review_status == "needs_review" and target is not None
                    and self._can_link_finanzreport_evidence(connection, item, decision.get("target_id"), target["kind"])
                    and any(value.code == ErrorCode.POSSIBLE_DUPLICATE and value.related_event_id == decision.get("target_id") for value in item.conflicts)
                )
                # 4.61: Abrechnung mit Total 0,00 ohne Geldposition darf als reine Stückbuchung angenommen werden.
                if baader_candidate and action not in {"link", "park"} and not _is_zero_total_trade(item):
                    raise ApplicationError(ErrorCode.UNSUPPORTED_DOCUMENT, "Baader-Wertpapierabrechnungen dürfen nur als Zweitbeleg zu einer tatsächlichen Kontobewegung verknüpft werden")
                reviewed_snapshot_accept = item.report_snapshot is not None and action == "accept"
                reviewed_warning_accept = (
                    action == "accept" and item.review_status == "needs_review" and bool(item.warnings)
                    and all(value.severity == "WARNING" for value in item.warnings)
                    and not item.missing_fields and not item.missing_codes and not item.conflicts
                    and item.disposition != "conflict"
                )
                if (item.missing_fields or (item.review_status != "complete_candidate"
                                            and not reviewed_snapshot_accept and not reviewed_warning_accept)) and not (
                    unmatched_finanzreport or unreferenced_comdirect_income or linked_unreferenced_comdirect_income
                    or linked_finanzreport_match or linked_baader_complement or linked_income_text or linked_purchase_text
                ):
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Unvollständige Kandidaten können nicht übernommen werden")
                if item.report_snapshot is None and not self._is_released_booking_candidate(item):
                    raise ApplicationError(ErrorCode.UNSUPPORTED_DOCUMENT, "Für diesen Parserhandler und Vorgangstyp ist noch kein sicherer V10-Übernahmepfad implementiert")
                if action not in {"accept", "accept_unmatched", "link"}:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kandidat hat keine gültige Übernahmeentscheidung")
                candidates.append((item, action, decision.get("target_id")))

            duplicate_reference_candidates = self._duplicate_import_bank_reference_candidates(
                tuple(item for item, _action, _target_id in candidates
                      if not self._is_dividend_reversal_candidate(item)))
            if duplicate_reference_candidates:
                raise ApplicationError(ErrorCode.POSSIBLE_DUPLICATE, "Mehrere ausgewählte Belege teilen dieselbe sichere Bankreferenz")
            ambiguous_references = self._ambiguous_document_reference_candidates(
                tuple(item for item, _action, _target_id in candidates))
            for item, action, target_id in candidates:
                if action == "link" and not target_id:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Verknüpfungsentscheidung benötigt ein Zielereignis")

            created, linked, created_instruments, report_snapshot_ids, parked = [], [], [], [], []
            now = datetime.now().astimezone().isoformat()
            for candidate_index, (item, action, target_id) in enumerate(candidates):
                automatic_notice = None
                if item.candidate_id in automatically_decided:
                    automatic_notice = (
                        "Automatisch zugeordnet: eindeutiger passender Vorgang wurde als Zweitbeleg verknüpft."
                        if action == "link" else
                        "Automatisch angenommen: vollständiger Kandidat ohne Warnung."
                        if self._can_auto_accept_with_store(connection, item) else
                        "Automatisch angenommen: kein sicherer Treffer; neue Buchung angelegt."
                    )
                if action == "park":
                    parked.append(self._park_document_candidate(connection, item, command.import_id, now))
                    continue
                if action == "record_tax_notice":
                    self._record_instrument_tax_notice(connection, item, command.import_id, now)
                    continue
                if action == "link_tax_details":
                    target = connection.execute("SELECT kind FROM events WHERE event_id=?", (target_id,)).fetchone()
                    if target is None or not self._can_link_tax_information(connection, item, target_id, command.import_id):
                        raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Steuerdetails passen nicht mehr zur ausgewählten Ertragsbuchung")
                    linked_item = replace(item, kind=target["kind"], review_status="complete_candidate", missing_fields=())
                    self._link_complement(connection, linked_item, target_id, command.import_id, now, assignment_item=item)
                    linked.append(target_id)
                    continue
                if item.report_snapshot is not None:
                    snapshot = item.report_snapshot
                    prior = connection.execute("SELECT report_id FROM depot_report_snapshots WHERE document_id=? AND parser_snapshot_id=?",
                                               (item.document_id, snapshot.snapshot_id)).fetchone()
                    report_id = prior["report_id"] if prior else uuid4().hex
                    if prior:
                        stored_snapshot = connection.execute("SELECT depot_account_id,as_of FROM depot_report_snapshots WHERE report_id=?", (report_id,)).fetchone()
                        stored_rows = connection.execute(
                            "SELECT instrument_id,parser_position_id,quantity_decimal,market_value_decimal,market_value_currency,"
                            "purchase_value_decimal,purchase_value_currency,gain_loss_decimal,accrued_interest_decimal,"
                            "gain_loss_currency,accrued_interest_currency FROM depot_report_positions WHERE report_id=?", (report_id,)
                        ).fetchall()
                        stored_has_position_ids = any(row["parser_position_id"] for row in stored_rows)
                        if stored_has_position_ids and any(not row["parser_position_id"] for row in stored_rows):
                            raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Report enthält gemischte Parser-Positionskennungen")
                        stored_positions = {(row["parser_position_id"] if stored_has_position_ids else row["instrument_id"]): (row["quantity_decimal"], row["market_value_decimal"],
                                             row["market_value_currency"], row["purchase_value_decimal"],
                                             row["purchase_value_currency"], row["gain_loss_decimal"],
                                             row["accrued_interest_decimal"], row["gain_loss_currency"],
                                             row["accrued_interest_currency"])
                                            for row in stored_rows}
                        incoming_positions = {(position.parser_position_id if stored_has_position_ids and position.parser_position_id
                                               else position.instrument_id): (position.quantity.text,
                                               self._decimal(position.market_value), position.market_value_currency,
                                               self._decimal(position.purchase_value), position.purchase_value_currency,
                                               self._decimal(position.gain_loss), self._decimal(position.accrued_interest),
                                               position.gain_loss_currency, position.accrued_interest_currency)
                                              for position in snapshot.positions}
                        if (len(stored_positions) != len(stored_rows) or len(incoming_positions) != len(snapshot.positions)
                                or stored_snapshot["depot_account_id"] != snapshot.depot_account_id
                                or stored_snapshot["as_of"] != snapshot.as_of.isoformat()
                                or stored_positions != incoming_positions):
                            raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Derselbe Dokument-/Snapshotbezug lieferte abweichende Depotdaten")
                    if not prior:
                        connection.execute(
                            "INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,depot_number,as_of,complete) VALUES(?,?,?,?,?,?,?)",
                            (report_id, snapshot.snapshot_id, item.document_id, snapshot.depot_account_id,
                             snapshot.depot_number, snapshot.as_of.isoformat(), int(snapshot.complete)),
                        )
                    connection.execute("INSERT OR IGNORE INTO depot_report_snapshot_sources(report_id,import_id) VALUES(?,?)",
                                       (report_id, command.import_id))
                    for position in snapshot.positions:
                        instrument_id = position.instrument_id
                        if instrument_id is None:
                            identifier_type = position.security_identifier_type
                            identifier = position.security_id
                            matches = connection.execute(
                                "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE provider='instrument' "
                                "AND lower(identifier_type)=lower(?) AND lower(context)='standard' AND value=? ORDER BY instrument_id",
                                (identifier_type, identifier),
                            ).fetchall()
                            if len(matches) > 1:
                                raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Depotposition passt zu mehreren Instrumenten")
                            if matches:
                                instrument_id = matches[0][0]
                            else:
                                other_type = "WKN" if identifier_type == "ISIN" else "ISIN"
                                other_identifier = position.security_id
                                conflicting = connection.execute(
                                    "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE provider='instrument' "
                                    "AND lower(identifier_type)=lower(?) AND lower(context)='standard' AND value=? ORDER BY instrument_id",
                                    (other_type, other_identifier),
                                ).fetchall()
                                # Parser 0.13.0: eine zusätzlich belegte WKN darf keinem anderen Instrument gehören.
                                extra_wkn = position.security_wkn if identifier_type == "ISIN" else None
                                if extra_wkn and connection.execute(
                                        "SELECT 1 FROM instrument_identifiers WHERE provider='instrument' AND lower(identifier_type)='wkn' "
                                        "AND lower(context)='standard' AND value=? LIMIT 1", (extra_wkn,)).fetchone():
                                    conflicting = True
                                if conflicting:
                                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Depotposition widerspricht einer vorhandenen Instrumentkennung")
                                display_name = position.security_name.strip() if position.security_name and position.security_name.strip() else f"Instrument {identifier}"
                                instrument_id = uuid4().hex
                                connection.execute(
                                    "INSERT INTO instruments(instrument_id,name,asset_type,revision,review_status,created_by_import_id) "
                                    "VALUES(?,?, 'security',1,'auto_created',?)", (instrument_id, display_name, command.import_id),
                                )
                                connection.execute(
                                    "INSERT INTO instrument_identifiers(identifier_id,instrument_id,provider,identifier_type,context,value) "
                                    "VALUES(?,?,'instrument',?,'standard',?)", (uuid4().hex, instrument_id, identifier_type, identifier),
                                )
                                if extra_wkn:
                                    connection.execute(
                                        "INSERT INTO instrument_identifiers(identifier_id,instrument_id,provider,identifier_type,context,value) "
                                        "VALUES(?,?,'instrument','WKN','standard',?)", (uuid4().hex, instrument_id, extra_wkn),
                                    )
                                created_instruments.append(instrument_id)
                                connection.execute(
                                    "INSERT INTO import_contributions(contribution_id,import_id,instrument_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
                                    "VALUES(?,?,?,?,'import','instrument','instrument','create',?,?)",
                                    (uuid4().hex, command.import_id, instrument_id, item.document_id,
                                     json.dumps({"name": display_name, "asset_type": "security", identifier_type.casefold(): identifier,
                                                 **({"wkn": extra_wkn} if extra_wkn else {})}, ensure_ascii=False), now),
                                )
                        if connection.execute("SELECT 1 FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone() is None:
                            raise ApplicationError(ErrorCode.NOT_FOUND, "Depotbestand verweist auf ein nicht vorhandenes Instrument")
                        if position.security_wkn:
                            wkn_match = connection.execute(
                                "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE provider='instrument' "
                                "AND lower(identifier_type)='wkn' AND lower(context)='standard' AND value=?", (position.security_wkn,)
                            ).fetchall()
                            if wkn_match and any(row[0] != instrument_id for row in wkn_match):
                                raise ApplicationError(ErrorCode.SOURCE_CONFLICT,
                                    f"Beleg-WKN {position.security_wkn} gehört zu einem anderen Instrument; Stammdaten bleiben unverändert")
                        if not prior:
                            connection.execute(
                                "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,security_id,security_name,quantity_decimal,evidence_ids_json,"
                                "market_value_decimal,market_value_currency,purchase_value_decimal,purchase_value_currency,gain_loss_decimal,accrued_interest_decimal,financial_evidence_ids_json,"
                                "gain_loss_currency,accrued_interest_currency,financial_evidence_json,price_decimal,price_date,price_currency,custody_type,"
                                "entry_price_decimal,entry_price_currency,security_wkn,parser_position_id) "
                                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (report_id, instrument_id, f"{snapshot.snapshot_id}:{position.parser_position_id or instrument_id}", position.security_id,
                                 position.security_name, position.quantity.text, json.dumps(position.evidence_ids),
                                 self._decimal(position.market_value), position.market_value_currency,
                                 self._decimal(position.purchase_value), position.purchase_value_currency,
                                 self._decimal(position.gain_loss), self._decimal(position.accrued_interest),
                                 json.dumps(position.financial_evidence_ids), position.gain_loss_currency,
                                 position.accrued_interest_currency,
                                 json.dumps([asdict(evidence) for evidence in position.financial_evidence], sort_keys=True),
                                 self._decimal(position.price), position.price_date.isoformat() if position.price_date else None,
                                 position.price_currency, position.custody_type, self._decimal(position.entry_price),
                                 position.entry_price_currency, position.security_wkn, position.parser_position_id),
                            )
                        if prior:
                            prior_position = None
                            if position.parser_position_id:
                                prior_position = connection.execute(
                                    "SELECT * FROM depot_report_positions WHERE report_id=? AND parser_position_id=?",
                                    (report_id, position.parser_position_id),
                                ).fetchone()
                            if prior_position is None:
                                legacy_matches = connection.execute(
                                    "SELECT * FROM depot_report_positions WHERE report_id=? AND instrument_id=? AND parser_position_id IS NULL",
                                    (report_id, instrument_id),
                                ).fetchall()
                                if len(legacy_matches) == 1:
                                    prior_position = legacy_matches[0]
                                elif len(legacy_matches) > 1:
                                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT,
                                        "Alte Reportpositionen desselben Instruments sind ohne Positionskennung nicht eindeutig zuordenbar")
                            if prior_position is None:
                                raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Reportposition kann beim Wiederimport keinem vorhandenen Instrument zugeordnet werden")
                            entry_price = self._decimal(position.entry_price)
                            price = self._decimal(position.price)
                            if ((prior_position["price_decimal"] is not None and price is not None and prior_position["price_decimal"] != price)
                                    or (prior_position["price_currency"] is not None and position.price_currency is not None
                                        and prior_position["price_currency"] != position.price_currency)
                                    or (prior_position["price_date"] is not None and position.price_date is not None
                                        and prior_position["price_date"] != position.price_date.isoformat())
                                    or (prior_position["entry_price_decimal"] is not None and entry_price is not None
                                        and prior_position["entry_price_decimal"] != entry_price)
                                    or (prior_position["entry_price_currency"] is not None and position.entry_price_currency is not None
                                        and prior_position["entry_price_currency"] != position.entry_price_currency)
                                    or (prior_position["security_wkn"] is not None and position.security_wkn is not None
                                        and prior_position["security_wkn"] != position.security_wkn)):
                                raise ApplicationError(ErrorCode.SOURCE_CONFLICT,
                                    "Wiederimport enthält einen abweichenden belegten Depot- oder Einstandskurs")
                            prior_financial_evidence = json.loads(prior_position["financial_evidence_json"])
                            incoming_financial_evidence = [asdict(evidence) for evidence in position.financial_evidence]
                            merged_financial_evidence = list({json.dumps(evidence, sort_keys=True): evidence
                                for evidence in (*prior_financial_evidence, *incoming_financial_evidence)}.values())
                            merged_evidence_ids = tuple(dict.fromkeys((
                                *json.loads(prior_position["financial_evidence_ids_json"]),
                                *position.financial_evidence_ids)))
                            connection.execute(
                                "UPDATE depot_report_positions SET price_decimal=COALESCE(price_decimal,?),price_date=COALESCE(price_date,?),"
                                "price_currency=COALESCE(price_currency,?),custody_type=COALESCE(custody_type,?),"
                                "entry_price_decimal=COALESCE(entry_price_decimal,?),entry_price_currency=COALESCE(entry_price_currency,?),"
                                "security_wkn=COALESCE(security_wkn,?),financial_evidence_json=?,financial_evidence_ids_json=? "
                                "WHERE report_id=? AND source_position_id=?",
                                (price, position.price_date.isoformat() if position.price_date else None,
                                 position.price_currency, position.custody_type, entry_price, position.entry_price_currency,
                                 position.security_wkn, json.dumps(merged_financial_evidence, sort_keys=True),
                                 json.dumps(merged_evidence_ids), report_id, prior_position["source_position_id"]),
                            )
                    report_snapshot_ids.append(report_id)
                    continue
                if action == "link_reversal":
                    cash_id = reversal_cash_targets[item.candidate_id]
                    link_id = uuid4().hex
                    connection.execute(
                        "INSERT INTO dividend_reversal_links(link_id,import_id,candidate_id,document_id,original_event_id,cash_event_id,source_evidence_ids_json,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (link_id, command.import_id, item.candidate_id, item.document_id, target_id, cash_id,
                         json.dumps(tuple(value.evidence_id for value in item.source_evidence if value.field.startswith("reversal_"))), now),
                    )
                    for event_id, related_id in ((target_id, cash_id), (cash_id, target_id)):
                        connection.execute(
                            "INSERT OR IGNORE INTO event_documents(event_id,document_id,page_or_entry,source_role) VALUES(?,?,?,'correction')",
                            (event_id, item.document_id, item.candidate_id),
                        )
                        connection.execute(
                            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at,source_evidence_ids_json) "
                            "VALUES(?,?,?,?,'import','event',?,'link',NULL,?,?,?)",
                            (uuid4().hex, command.import_id, event_id, item.document_id,
                             f"dividend_reversal:{link_id}", related_id, now,
                             json.dumps(tuple(value.evidence_id for value in item.source_evidence if value.field.startswith("reversal_")))),
                        )
                    linked.extend((target_id, cash_id))
                    continue
                reference = dict(item.references).get("bank_reference")
                reference_status = dict(item.references).get("bank_reference_status")
                cash_accounts = self._reference_context_accounts(item)
                context = "|".join(sorted(cash_accounts)) if reference and reference_status == "RECOGNIZED" and cash_accounts else None
                if item.candidate_id in ambiguous_references:
                    # Im Beleg mehrfach vergeben: Referenz bleibt als Text erhalten, gilt aber nicht als sichere Zuordnung.
                    context = None
                existing = None
                recurring_reference = item.candidate_id in ambiguous_references
                if reference and context:
                    stored_rows = connection.execute("SELECT event_id,kind,booking_date FROM events WHERE reference_context=? AND bank_reference=? ORDER BY event_id", (context, reference.strip())).fetchall()
                    rows = self._reference_rows_without_counter_booking(
                        connection, item, self._report_reference_rows_same_day(item, stored_rows))
                    if len(rows) > 1:
                        raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Bankreferenz ist im Kontokontext nicht eindeutig")
                    existing = rows[0][0] if rows else None
                    if stored_rows and not rows:
                        # Nutzerbefund 23.11.2026: Dieselbe Reportreferenz ist schon an einem anderen Buchungstag gespeichert
                        # (wiederkehrende Kennung aus einem früheren Import). Wie innerhalb eines Belegs: Referenz bleibt Text,
                        # gilt aber nicht als sichere Zuordnung – sonst verletzt die neue Buchung die Eindeutigkeit im Kontext.
                        context = None
                        recurring_reference = True
                if action == "link":
                    if existing and existing != target_id:
                        raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Sichere Referenz zeigt auf ein anderes Ereignis als die Entscheidung")
                    event_id = target_id
                    item = self._align_income_to_text_target(connection, item, event_id)
                    stored_event = connection.execute("SELECT kind FROM events WHERE event_id=?", (event_id,)).fetchone()
                    if stored_event is None or (stored_event["kind"] != item.kind
                                                and not self._can_link_finanzreport_evidence(connection, item, event_id, stored_event["kind"])):
                        raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Verknüpfungsziel fehlt oder hat einen anderen Vorgangstyp")
                    self._link_complement(connection, item, event_id, command.import_id, now, automatic_notice)
                    linked.append(event_id)
                elif item.disposition in {"conflict", "complement", "existing"} and action != "accept_unmatched":
                    related = next((value.related_event_id for value in item.conflicts if value.related_event_id), None)
                    if not related:
                        raise ApplicationError(ErrorCode.POSSIBLE_DUPLICATE, "Vorschau enthält einen ungeklärten Dublettenhinweis")
                    event_id = related
                    self._link_complement(connection, item, event_id, command.import_id, now, automatic_notice)
                    linked.append(event_id)
                elif existing:
                    self._link_complement(connection, item, existing, command.import_id, now, automatic_notice)
                    linked.append(existing)
                else:
                    event_id = uuid4().hex
                    if (item.instrument_resolution == "will_create"
                            and not any(movement.movement_type == "quantity" for movement in item.movements)
                            and item.plugin_id in {"user.comdirect-ertraege", "user.ing-wertpapiere"}):
                        item, new_instruments = self._resolve_import_security_reference(connection, item, command.import_id, now)
                        created_instruments.extend(new_instruments)
                    item, new_instruments = self._resolve_import_instruments(connection, item, command.import_id, now)
                    candidates[candidate_index] = (item, action, target_id)
                    created_instruments.extend(new_instruments)
                    self._insert_import_event(connection, item, event_id, command.import_id, now, reference, context, import_row, automatic_notice)
                    if recurring_reference:
                        connection.execute(
                            "INSERT OR IGNORE INTO event_completeness_items(item_id,event_id,item_text,item_kind,source_import_id) VALUES(?,?,?,'notice',?)",
                            (uuid4().hex, event_id, "Bankreferenz ist mehrfach vergeben (verschiedene Beträge oder Buchungstage); "
                             "sie wird nicht zur Dublettenerkennung genutzt", command.import_id))
                    created.append(event_id)

            self._persist_tax_consumption(connection, tuple(preview_items.values()), command.import_id)
            self._persist_tax_year_states(connection, tuple(preview_items.values()), command.import_id, now)
            auto_assigned = self._auto_assign_open_documents(connection, tuple(created), now, tuple(linked))
            linked.extend(event_id for _item, event_id in auto_assigned)
            self._refresh_open_instrument_depots(connection, self._event_instruments(connection, (*created, *linked)))
            self._record_instrument_wkns(connection, command.import_id, tuple(value[0] for value in candidates), now)
            revision = self._bump_metadata_revision(connection, refresh_index_revision=False)
            self._record_import_change_feed(connection, (command.import_id,), revision)
            self._refresh_touched_balance_index(
                connection,
                tuple(value for value in candidates if not self._is_dividend_reversal_candidate(value[0]))
                + tuple((item, "link", event_id) for item, event_id in auto_assigned),
                created,
                revision,
            )
            report = CommitReport(command.import_id, tuple(dict.fromkeys((*created, *linked))), revision, False,
                                  tuple(created), tuple(linked), tuple(dict.fromkeys(created_instruments)), tuple(dict.fromkeys(report_snapshot_ids)),
                                  tuple(parked))
            result = json.dumps({"import_id": report.import_id, "event_ids": report.event_ids, "data_revision": report.data_revision,
                                 "created_event_ids": report.created_event_ids, "linked_event_ids": report.linked_event_ids,
                                 "created_instrument_ids": report.created_instrument_ids,
                                 "report_snapshot_ids": report.report_snapshot_ids,
                                 "parked_assignment_ids": report.parked_assignment_ids}, sort_keys=True)
            connection.execute("INSERT INTO operations(request_id, command_type, input_hash, result_text, completed_at) VALUES (?, 'commit_import', ?, ?, ?)", (command.request_id, input_hash, result, now))
            connection.execute("UPDATE imports SET status='committed' WHERE import_id=?", (command.import_id,))
            connection.execute("UPDATE import_jobs SET state='completed',progress=100,completed_documents=document_count,revision=revision+1,updated_at=? WHERE import_id=?",
                               (now, command.import_id))
            # Prüfbefund P4: Der Alte Saldo steht vor allen Abschnittsbuchungen, auch ignorierten oder übersprungenen;
            # daher alle Vorschaueinträge wie Migration 0063, nicht nur die übernommenen Kandidaten.
            section_keys = self._record_report_section_balances(
                connection, command.import_id, preview.items, preview.documents)
            touched = self._refresh_report_openings(connection, section_keys, now)
            if touched:
                self._refresh_balance_index_assets(
                    connection, {(account_id, f"CURRENCY:{currency}", currency, None) for account_id, currency in touched}, revision)
            # V10-208: belegte Parser-Buchungsart je Geldposition, atomar mit der Übernahme.
            from portman_v10.infrastructure.cash_movement_types import fill_cash_movement_types
            fill_cash_movement_types(connection, command.import_id, tuple(value[0] for value in candidates), "import")
            # Parserauftrag 4.71: Krypto-Kauf laut Baader-Auszug mit gedruckter Stückzahl, atomar mit der Übernahme.
            from portman_v10.infrastructure.statement_crypto import book_statement_crypto_purchases
            _crypto_counts, crypto_touched = book_statement_crypto_purchases(
                connection, command.import_id, tuple(value[0] for value in candidates), now)
            if crypto_touched:
                self._refresh_balance_index_assets(connection, crypto_touched, revision)
            self._refresh_unknown_purchase_series(connection, unknown_purchases_before, revision)
            # Parserauftrag 4.42: belegte Übertragsseiten atomar mit der Übernahme speichern (Paarung danach).
            from portman_v10.infrastructure.transfer_legs import record_transfer_legs
            record_transfer_legs(connection, command.import_id, preview.items)
            # Parserauftrag 4.54: belegte Kapitalmaßnahmen atomar mit der Übernahme speichern (Buchung danach).
            from portman_v10.infrastructure.document_actions import record_document_actions
            record_document_actions(connection, command.import_id, preview.items)
            # Parserauftrag 4.55: Verlustverrechnung bzw. Jahresstand laut Bank atomar mit der Übernahme speichern.
            from portman_v10.infrastructure.loss_offsets import record_loss_offsets
            record_loss_offsets(connection, command.import_id, preview.items)
            from portman_v10.infrastructure.loss_pot_activity import record_itemized_tax_bases
            _, tax_events = record_itemized_tax_bases(connection, command.import_id, preview.items, now)
            for event_id in sorted(tax_events):
                connection.execute("UPDATE events SET revision=revision+1 WHERE event_id=?", (event_id,))
                connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) VALUES(?, 'transaction', ?, ?)",
                                   (revision, event_id, command.import_id))
            # Baader B6: Jahressummen laut Bank (Erträgnisaufstellung) atomar mit der Übernahme speichern.
            from portman_v10.infrastructure.annual_tax import record_annual_tax_statements
            record_annual_tax_statements(connection, command.import_id, preview.items)
            # Parserauftrag 4.68: Ex-post-Kostenausweis atomar mit der Übernahme speichern (reine Information).
            from portman_v10.infrastructure.cost_reports import record_cost_reports
            record_cost_reports(connection, command.import_id, preview.items)
            return report

    @staticmethod
    def _record_report_section_balances(connection, import_id, items, documents) -> set:
        """Speichert die „Alter Saldo“-Angaben zugeordneter Finanzreport-Kontoabschnitte dieses Imports.

        Auftrag 4.74: Der Alte Saldo steht vor allen Buchungen seines Abschnitts. Druckt der Report kein Saldodatum
        (comdirect-Altlayout bis September 2009), gilt er zum Vortag der frühesten Abschnittsbuchung, ohne Buchungen
        zum Abschlussdatum (Alter gleich Neuer Saldo). Ältere Vorschauen tragen dort das Abschlussdatum, obwohl
        Abschnittsbuchungen an oder vor diesem Tag liegen; dieser Widerspruch wird ebenso aufgelöst."""
        earliest = {}
        for item in items:
            for movement in item.movements:
                if movement.movement_type == "cash" and movement.report_section_id and movement.date:
                    key = (item.document_id, movement.report_section_id)
                    earliest[key] = min(earliest.get(key, movement.date), movement.date)

        def opening_day(document_id, section_id, stated, closing):
            first = earliest.get((document_id, section_id))
            if stated is None:
                return first - timedelta(days=1) if first else closing
            if first is not None and stated == closing and first <= stated:
                return first - timedelta(days=1)
            return stated

        rows = set()
        for item in items:
            for movement in item.movements:
                if (movement.movement_type == "cash" and movement.report_section_id and movement.account_id
                        and movement.section_opening_balance and movement.section_currency):
                    day = opening_day(item.document_id, movement.report_section_id, movement.section_opening_date,
                                      movement.section_closing_date)
                    if day is not None:
                        rows.add((item.document_id, movement.account_id, movement.section_currency,
                                  day.isoformat(), canonical_decimal(movement.section_opening_balance.text)))
        for document in documents or ():
            for section in document.account_sections:
                if section.account_id and section.opening_balance and section.currency:
                    day = opening_day(document.document_id, section.section_id, section.opening_date, section.closing_date)
                    if day is not None:
                        rows.add((document.document_id, section.account_id, section.currency,
                                  day.isoformat(), canonical_decimal(section.opening_balance.text)))
        for document_id, account_id, currency, opening_date, balance in sorted(rows):
            if connection.execute("SELECT 1 FROM accounts WHERE account_id=?", (account_id,)).fetchone() is None:
                continue
            connection.execute(
                "INSERT OR IGNORE INTO report_section_balances(import_id,document_id,account_id,currency,opening_date,opening_balance_decimal) "
                "VALUES(?,?,?,?,?,?)", (import_id, document_id, account_id, currency, opening_date, balance))
        return {(account_id, currency) for _document_id, account_id, currency, _date, _balance in rows}

    @staticmethod
    def _refresh_report_openings(connection, keys, now: str) -> set:
        """Eröffnungsbestand je Geldkonto = Alter Saldo des frühesten übernommenen Finanzreports, zum Folgetag.

        Manuelle Eröffnungen haben Vorrang; ohne passenden Report entfällt die automatische Eröffnung. Liefert die
        (Konto, Währung)-Paare, deren Eröffnung sich geändert hat."""
        changed = set()
        for account_id, currency in sorted(keys):
            account = connection.execute("SELECT kind,currency FROM accounts WHERE account_id=?", (account_id,)).fetchone()
            manual = connection.execute(
                "SELECT 1 FROM opening_entries o JOIN positions p ON p.position_id=o.position_id "
                "WHERE o.source_kind='manual' AND p.account_id=? AND p.currency=? LIMIT 1", (account_id, currency)).fetchone()
            desired = None
            if account is not None and account["kind"] == "cash" and account["currency"] == currency and not manual:
                row = connection.execute(
                    "SELECT b.* FROM report_section_balances b JOIN imports i ON i.import_id=b.import_id AND i.status='committed' "
                    "WHERE b.account_id=? AND b.currency=? ORDER BY b.opening_date,b.import_id,b.document_id LIMIT 1",
                    (account_id, currency)).fetchone()
                if row is not None:
                    effective = (date.fromisoformat(row["opening_date"]) + timedelta(days=1)).isoformat()
                    desired = (effective, row["opening_balance_decimal"], row["import_id"], row["document_id"], row["opening_date"])
            existing = connection.execute(
                "SELECT o.opening_id,o.event_id,o.position_id,o.effective_date,o.import_id,o.document_id,p.amount_decimal "
                "FROM opening_entries o JOIN positions p ON p.position_id=o.position_id "
                "WHERE o.source_kind='report' AND p.account_id=? AND p.currency=?", (account_id, currency)).fetchall()
            if (desired is not None and len(existing) == 1
                    and (existing[0]["effective_date"], existing[0]["amount_decimal"], existing[0]["import_id"], existing[0]["document_id"])
                    == desired[:4]):
                continue
            for row in existing:
                connection.execute("DELETE FROM opening_entries WHERE opening_id=?", (row["opening_id"],))
                connection.execute("DELETE FROM event_documents WHERE event_id=?", (row["event_id"],))
                connection.execute("DELETE FROM positions WHERE position_id=?", (row["position_id"],))
                connection.execute("DELETE FROM events WHERE event_id=?", (row["event_id"],))
            if desired is not None:
                effective, balance, import_id, document_id, balance_date = desired
                opening_id = uuid4().hex
                event_id, position_id = f"opening-event-{opening_id}", f"opening-position-{opening_id}"
                note = f"Alter Saldo laut Finanzreport per {balance_date}: {balance} {currency}"
                connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES(?, 'opening_balance', ?, ?, 'complete', 1)",
                                   (event_id, effective, note))
                connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) "
                                   "VALUES(?,?,?,?,?,NULL,NULL,?)", (position_id, event_id, account_id, currency, balance, effective))
                connection.execute("INSERT INTO opening_entries(opening_id,event_id,position_id,opening_kind,effective_date,cost_basis_status,lot_id,note,"
                                   "source_kind,history_scope,import_id,document_id) VALUES(?,?,?,'money',?,'not_applicable',NULL,?,'report','starting_balance',?,?)",
                                   (opening_id, event_id, position_id, effective, note, import_id, document_id))
                if connection.execute("SELECT 1 FROM documents WHERE document_id=?", (document_id,)).fetchone():
                    connection.execute("INSERT OR IGNORE INTO event_documents(event_id,document_id,page_or_entry,source_role) VALUES(?,?,?, 'primary')",
                                       (event_id, document_id, f"opening:{balance_date}"))
            if existing or desired is not None:
                changed.add((account_id, currency))
        return changed

    def _backfill_report_openings(self, connection, replace: bool = False) -> None:
        """Migration 0042: Abschnittssalden aus gespeicherten Vorschauen übernommener Importe nachtragen.

        Migration 0063 (``replace``): je lesbarer Vorschau die gespeicherten Abschnittssalden neu bestimmen (Auftrag 4.74)."""
        from portman_v10.infrastructure.preview_codec import decode_preview

        keys = set()
        for row in connection.execute(
                "SELECT p.import_id,p.normalized_preview_json FROM import_previews p JOIN imports i ON i.import_id=p.import_id "
                "WHERE i.status='committed' ORDER BY p.import_id").fetchall():
            try:
                preview = decode_preview(row["normalized_preview_json"])
            except (KeyError, TypeError, ValueError):
                continue
            if replace:
                keys |= {(value[0], value[1]) for value in connection.execute(
                    "SELECT account_id,currency FROM report_section_balances WHERE import_id=?", (row["import_id"],))}
                connection.execute("DELETE FROM report_section_balances WHERE import_id=?", (row["import_id"],))
            keys |= self._record_report_section_balances(connection, row["import_id"], preview.items, preview.documents)
        if self._refresh_report_openings(connection, keys, datetime.now().astimezone().isoformat()):
            # Prüfbefund P5: Geänderte Eröffnungen sind eine fachliche Änderung; vorher erstellte Vorschauen und
            # Rücknahmepläne gelten danach als veraltet, und der Bestandsindex trägt die neue Revision.
            revision = self._bump_metadata_revision(connection, refresh_index_revision=False)
            self._rebuild_balance_index(connection, revision)

    @staticmethod
    def _backfill_complement_quantity_dates(connection) -> int:
        """Migration 0061: Stückposition einer Kauf-/Verkaufsabrechnung an einer Reportbuchung ab deren Buchungstag.

        Gleiche Bedingung wie ``_link_complement`` seit 29. November 2026: Die Abrechnung hat die Vorgangsart der
        Reportbuchung (CASH_BOOKING) gesetzt, und die nicht von ihr angelegten Geldpositionen tragen genau einen
        Buchungstag. Positionsbeitrag wird mitgeführt; Tranche und Anschaffungsdatum bleiben. Rückgabe: Anzahl.
        """
        rows = connection.execute(
            "SELECT q.position_id, q.effective_date, cq.contribution_id, cq.value_text, "
            "(SELECT group_concat(DISTINCT p.effective_date) FROM positions p WHERE p.event_id=e.event_id "
            " AND p.instrument_id IS NULL AND p.currency IS NOT NULL AND NOT EXISTS(SELECT 1 FROM import_contributions x "
            " WHERE x.event_id=e.event_id AND x.field_name='position:'||p.position_id AND x.action='create' "
            " AND x.document_id=cq.document_id)) AS report_dates "
            "FROM positions q JOIN events e ON e.event_id=q.event_id "
            "JOIN import_contributions cq ON cq.event_id=e.event_id AND cq.field_name='position:'||q.position_id "
            " AND cq.action='create' AND cq.source_kind='import' "
            "WHERE q.instrument_id IS NOT NULL AND e.kind IN ('BUY','SELL') AND EXISTS(SELECT 1 FROM import_contributions k "
            " WHERE k.event_id=e.event_id AND k.import_id=cq.import_id AND k.document_id=cq.document_id "
            " AND k.field_name='kind' AND k.action='set' AND k.previous_value_text='CASH_BOOKING') "
            "ORDER BY q.position_id").fetchall()
        changed = 0
        for row in rows:
            report_date = row["report_dates"]
            if not report_date or "," in report_date or report_date == row["effective_date"]:
                continue
            connection.execute("UPDATE positions SET effective_date=? WHERE position_id=?", (report_date, row["position_id"]))
            try:
                signature = json.loads(row["value_text"] or "")
            except ValueError:
                signature = None
            if isinstance(signature, dict) and signature.get("effective_date") == row["effective_date"]:
                signature["effective_date"] = report_date
                connection.execute("UPDATE import_contributions SET value_text=? WHERE contribution_id=?",
                                   (json.dumps(signature, sort_keys=True), row["contribution_id"]))
            changed += 1
        if changed:
            connection.execute("UPDATE app_state SET data_revision=data_revision+1 WHERE singleton=1")
        return changed

    def list_cost_reports(self, depot_account_id: str | None = None, instrument_id: str | None = None):
        """Parserauftrag 4.68 / V10-181: Ex-post-Kostenausweise (nur übernommene Importe), optional je Depot/Wertpapier."""
        from portman_v10.infrastructure.cost_reports import list_cost_reports
        connection = self.connect()
        try:
            return list_cost_reports(connection, depot_account_id, instrument_id)
        finally:
            connection.close()

    def list_annual_tax_statements(self, tax_year: int, tax_subject_id: str | None = None):
        """Baader B6: Jahressummen laut Bank eines Steuerjahres (nur übernommene Importe), optional je Steuerbezug."""
        from portman_v10.infrastructure.annual_tax import list_annual_tax_statements
        connection = self.connect()
        try:
            account_ids = None
            if tax_subject_id is not None:
                account_ids = tuple(row[0] for row in connection.execute(
                    "SELECT account_id FROM tax_subject_accounts WHERE tax_subject_id=?", (tax_subject_id,)))
            return list_annual_tax_statements(connection, int(tax_year), account_ids)
        finally:
            connection.close()

    def list_loss_offsets(self, tax_year: int):
        """Parserauftrag 4.55: Verlustverrechnungen und Jahresstände laut Bank eines Steuerjahres (nur übernommene Importe)."""
        from portman_v10.infrastructure.loss_offsets import list_loss_offsets
        connection = self.connect()
        try:
            return list_loss_offsets(connection, int(tax_year))
        finally:
            connection.close()

    @staticmethod
    def _persist_tax_year_states(connection, items, import_id, now):
        """Parser 0.10.8: Jahresstand laut Steuermitteilung je Beleg speichern (Referenz der Bank, kumuliert, nie summiert)."""
        for item in items:
            groups = {}
            for component in item.components:
                if component.category == "tax_state" and component.source_event_key and component.tax_year:
                    groups.setdefault(component.source_event_key, []).append(component)
            for source_event_key, components in groups.items():
                if any(component.amount is None for component in components):
                    continue  # unvollständiger Stand wird nicht gespeichert (nichts raten)
                first = components[0]
                account_ok = first.tax_account_id and connection.execute(
                    "SELECT 1 FROM accounts WHERE account_id=?", (first.tax_account_id,)).fetchone()
                connection.execute(
                    "INSERT OR IGNORE INTO tax_year_states(state_id,import_id,document_id,source_event_key,tax_account_id,tax_year,as_of,"
                    "currency,values_json,evidence_ids_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (uuid4().hex, import_id, item.document_id, source_event_key, first.tax_account_id if account_ok else None,
                     first.tax_year, first.tax_as_of.isoformat() if first.tax_as_of else None, first.currency or "EUR",
                     json.dumps({component.kind: component.amount.text for component in components}, sort_keys=True),
                     json.dumps(sorted({value for component in components for value in component.source_evidence_ids})), now))

    # --- Nachträgliches Einlesen (Parser 0.10.8): nur fehlende Werte ergänzen, nie neue Buchungen -------------------

    def reparse_documents(self) -> tuple[tuple[str, str], ...]:
        """(Import, Beleg) aus übernommenen Importen; je Beleg der zuletzt übernommene Import."""
        connection = self.connect()
        try:
            rows = connection.execute(
                "SELECT d.document_id, (SELECT d2.import_id FROM import_documents d2 JOIN imports i2 ON i2.import_id=d2.import_id "
                "WHERE d2.document_id=d.document_id AND i2.status='committed' ORDER BY i2.started_at DESC LIMIT 1) AS import_id "
                "FROM import_documents d JOIN imports i ON i.import_id=d.import_id WHERE i.status='committed' "
                "GROUP BY d.document_id ORDER BY d.document_id").fetchall()
            return tuple((row["import_id"], row["document_id"]) for row in rows if row["import_id"])
        finally:
            connection.close()

    def reparse_document_names(self) -> dict[str, str]:
        """Dateinamen der übernommenen Belege ohne Zugriff auf den Originalpfad (auch bei fehlender Datei)."""
        connection = self.connect()
        try:
            rows = connection.execute(
                "SELECT d.document_id,d.original_name FROM documents d WHERE EXISTS ("
                "SELECT 1 FROM import_documents x JOIN imports i ON i.import_id=x.import_id "
                "WHERE x.document_id=d.document_id AND i.status='committed') ORDER BY d.document_id").fetchall()
            return {row["document_id"]: row["original_name"] for row in rows}
        finally:
            connection.close()

    def reprocessing_document_options(self) -> dict[str, tuple[str, ...]]:
        """Filterwerte aus dem jeweils letzten Parserlauf je gespeicherten Beleg."""
        connection = self.connect()
        try:
            latest = (
                "WITH latest AS (SELECT jd.document_id,jd.plugin_id,jd.handler_id,jd.document_type,jd.plugin_version,jd.parser_package_version,"
                "ROW_NUMBER() OVER (PARTITION BY jd.document_id ORDER BY i.started_at DESC,i.import_id DESC) rn "
                "FROM import_job_documents jd JOIN import_jobs j ON j.job_id=jd.job_id "
                "JOIN imports i ON i.import_id=j.import_id) "
            )
            row = connection.execute(latest +
                "SELECT (SELECT group_concat(plugin_id,'|') FROM (SELECT DISTINCT plugin_id FROM latest WHERE rn=1 AND plugin_id IS NOT NULL ORDER BY plugin_id)) banks,"
                "(SELECT group_concat(document_type,'|') FROM (SELECT DISTINCT plugin_id||':'||handler_id document_type FROM latest WHERE rn=1 AND plugin_id IS NOT NULL AND handler_id IS NOT NULL ORDER BY document_type)) types,"
                "(SELECT group_concat(parser_package_version,'|') FROM (SELECT DISTINCT parser_package_version FROM latest WHERE rn=1 AND parser_package_version IS NOT NULL ORDER BY parser_package_version)) versions").fetchone()
            return {"banks": tuple(row["banks"].split("|")) if row["banks"] else (),
                    "document_types": tuple(row["types"].split("|")) if row["types"] else (),
                    "parser_versions": tuple(row["versions"].split("|")) if row["versions"] else ()}
        finally:
            connection.close()

    def list_reprocessing_documents(self, *, query: str = "", bank: str = "", document_type: str = "",
                                    parser_version: str = "", document_status: str = "all", page: int = 1,
                                    page_size: int = 100) -> tuple[tuple[dict, ...], int]:
        """Gespeicherte Quellen mit letzter Import-/Parserherkunft, gefiltert und seitenweise."""
        page = max(1, int(page)); page_size = min(200, max(1, int(page_size)))
        filters = ["1=1"]
        parameters: list[object] = []
        if query.strip():
            filters.append("d.original_name LIKE ? ESCAPE '\\'")
            escaped = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            parameters.append(f"%{escaped}%")
        if bank:
            filters.append("COALESCE(latest.plugin_id,'')=?"); parameters.append(bank)
        if document_type:
            filters.append("COALESCE(latest.plugin_id,'')||':'||COALESCE(latest.handler_id,'')=?"); parameters.append(document_type)
        if parser_version:
            filters.append("COALESCE(latest.parser_package_version,'')=?"); parameters.append(parser_version)
        if document_status == "unsupported":
            filters.append("latest.status='unsupported'")
        elif document_status == "eligible":
            filters.append("COALESCE(latest.status,'')<>'unsupported'")
        where = " AND ".join(filters)
        cte = (
            "WITH ranked AS (SELECT jd.document_id,jd.plugin_id,jd.handler_id,jd.plugin_version,jd.document_type,jd.status,jd.parser_package_version,"
            "jd.parser_api_version,jd.parser_schema_version,i.import_id,i.status import_status,i.parser_version,di.source_folder,"
            "ROW_NUMBER() OVER (PARTITION BY jd.document_id ORDER BY i.started_at DESC,i.import_id DESC) rn "
            "FROM import_job_documents jd JOIN import_jobs j ON j.job_id=jd.job_id JOIN imports i ON i.import_id=j.import_id "
            "JOIN import_documents di ON di.import_id=i.import_id AND di.document_id=jd.document_id), "
            "latest AS (SELECT * FROM ranked WHERE rn=1) "
        )
        connection = self.connect()
        try:
            total = connection.execute(cte + f"SELECT count(*) FROM documents d JOIN latest ON latest.document_id=d.document_id WHERE {where}", parameters).fetchone()[0]
            rows = connection.execute(cte +
                f"SELECT d.document_id,d.original_name,d.sha256,latest.plugin_id,latest.handler_id,latest.plugin_version,latest.document_type,latest.status document_status,"
                f"latest.parser_package_version,latest.parser_api_version,latest.parser_schema_version,latest.parser_version,latest.import_id,latest.import_status,latest.source_folder "
                f"FROM documents d JOIN latest ON latest.document_id=d.document_id WHERE {where} "
                "ORDER BY d.original_name COLLATE NOCASE,d.document_id LIMIT ? OFFSET ?",
                (*parameters, page_size, (page - 1) * page_size)).fetchall()
            return tuple(dict(row) for row in rows), int(total)
        finally:
            connection.close()

    def reprocessing_document_sources(self, document_ids: tuple[str, ...]) -> dict[str, dict]:
        """Aktuelle Herkunft je gewähltem Beleg; auf höchstens 200 IDs begrenzt."""
        document_ids = tuple(dict.fromkeys(value for value in document_ids if value))
        if not document_ids or len(document_ids) > 200:
            return {}
        marks = ",".join("?" for _ in document_ids)
        connection = self.connect()
        try:
            rows = connection.execute(
                "SELECT d.document_id,d.original_name,d.sha256,src.source_folder,src.import_id,src.import_status,src.parser_version,"
                "src.plugin_id,src.handler_id,src.plugin_version,src.document_type,src.status document_status,"
                "src.parser_package_version,src.parser_api_version,src.parser_schema_version FROM documents d JOIN ("
                "SELECT ranked.* FROM (SELECT jd.document_id,jd.plugin_id,jd.handler_id,jd.plugin_version,jd.document_type,jd.status,"
                "jd.parser_package_version,jd.parser_api_version,jd.parser_schema_version,i.import_id,i.status import_status,i.parser_version,di.source_folder,"
                "ROW_NUMBER() OVER (PARTITION BY jd.document_id ORDER BY i.started_at DESC,i.import_id DESC) rn "
                "FROM import_job_documents jd JOIN import_jobs j ON j.job_id=jd.job_id JOIN imports i ON i.import_id=j.import_id "
                "JOIN import_documents di ON di.import_id=i.import_id AND di.document_id=jd.document_id) ranked WHERE rn=1"
                f") src ON src.document_id=d.document_id WHERE d.document_id IN ({marks})", document_ids
            ).fetchall()
            return {row["document_id"]: dict(row) for row in rows}
        finally:
            connection.close()

    def create_reparse_run(self, run_id: str, parser_version: str | None, document_count: int):
        from portman_v10.application.contracts import ApplicationError, ErrorCode

        with self.transaction() as connection:
            if connection.execute("SELECT 1 FROM reparse_runs WHERE status='running'").fetchone():
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Es läuft bereits ein nachträgliches Einlesen")
            connection.execute("INSERT INTO reparse_runs(run_id,started_at,status,parser_version,document_count) VALUES(?,?, 'running',?,?)",
                               (run_id, datetime.now().astimezone().isoformat(), parser_version, document_count))

    def update_reparse_run(self, run_id: str, processed: int, counts: dict, status: str = "running", message: str | None = None):
        with self.transaction() as connection:
            connection.execute(
                "UPDATE reparse_runs SET processed=?,counts_json=?,status=?,message=?,finished_at=CASE WHEN ?='running' THEN NULL ELSE ? END "
                "WHERE run_id=?", (processed, json.dumps(counts, sort_keys=True), status, message, status,
                                   datetime.now().astimezone().isoformat(), run_id))

    def get_latest_reparse(self):
        from portman_v10.application.contracts import ReparseRun

        connection = self.connect()
        try:
            row = connection.execute("SELECT * FROM reparse_runs ORDER BY started_at DESC LIMIT 1").fetchone()
            if row is None:
                return None
            return ReparseRun(row["run_id"], row["started_at"], row["finished_at"], row["status"], row["parser_version"],
                              row["document_count"], row["processed"], tuple(sorted(json.loads(row["counts_json"]).items())), row["message"])
        finally:
            connection.close()

    @staticmethod
    def _reparse_add_tax_components(connection, import_id, document_id, item, now, bump, touched) -> None:
        """Nutzerentscheidung 19.11.2026: Steuerbeträge, die ein neuerer Parser erstmals liest (z. B. einbehaltene KapSt
        der ING-Dividende), an den mit diesem Beleg verknüpften Buchungen ergänzen – nur wenn die Buchung für diese
        Steuerart noch keinen Wert hat. Vorhandene Werte bleiben; Herkunft = ursprünglicher Import (Rücknahme entfernt sie)."""
        taxes: dict[str, list] = {}
        for component in item.components:
            if component.category == "tax":
                taxes.setdefault(component.kind, []).append(component)
        if not taxes:
            return
        event_ids = [row[0] for row in connection.execute(
            "SELECT DISTINCT event_id FROM import_contributions WHERE import_id=? AND document_id=? "
            "AND ((field_name='evidence' AND value_text LIKE ?) OR (field_name='event' AND value_text LIKE ?))",
            (import_id, document_id, f'%"{item.candidate_id}"%', f'%"candidate_id": "{item.candidate_id}"%'))]
        for event_id in event_ids:
            for kind, components in taxes.items():
                if any(component.amount is None or not component.currency for component in components):
                    continue
                stored = connection.execute(
                    "SELECT amount_decimal FROM event_components WHERE event_id=? AND component_type='tax' AND component_subtype=?",
                    (event_id, kind)).fetchall()
                wanted = sorted(canonical_decimal(component.amount.text) for component in components)
                if stored:
                    if sorted(row["amount_decimal"] for row in stored if row["amount_decimal"] is not None) != wanted:
                        bump("abweichende bekannte Steuerbeträge (unverändert)")
                    continue
                for component in components:
                    component_id = uuid4().hex
                    amount = canonical_decimal(component.amount.text)
                    connection.execute(
                        "INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype,source_evidence_ids_json) "
                        "VALUES(?,?,'tax',?,?,?,?)", (component_id, event_id, amount, component.currency, kind,
                                                      json.dumps(tuple(getattr(component, "source_evidence_ids", ())))))
                    connection.execute(
                        "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
                        "VALUES(?,?,?,?,'import','event',?,'create',?,?)",
                        (uuid4().hex, import_id, event_id, document_id, f"component:{component_id}", f"{amount}|{component.currency}", now))
                    bump("Steuerbeträge ergänzt")
                touched.add(event_id)

    @staticmethod
    def _reparse_add_printed_settlement(connection, import_id, document_id, item, now, bump, touched) -> None:
        """Nutzerauftrag 8. Dezember 2026: gedruckten FNZ-Zahlungsbetrag (``_is_printed_settlement``) an schon gebuchten
        Vorgängen nachtragen, wenn er dort fehlt. Vorhandene Werte bleiben; Herkunft = ursprünglicher Import."""
        settlements = [component for component in item.components if _is_printed_settlement(item, component)]
        if len(settlements) != 1:
            return
        component = settlements[0]
        amount = canonical_decimal(component.amount.text)
        # Zuordnung wie beim Tranchen-Nachtrag über die Belegstelle (FNZ-Buchungen tragen keine Fundstellen-Verknüpfung).
        event_ids = [row[0] for row in connection.execute(
            "SELECT ed.event_id FROM event_documents ed JOIN events e ON e.event_id=ed.event_id "
            "WHERE ed.document_id=? AND ed.page_or_entry=? AND e.kind=?", (document_id, item.candidate_id, item.kind))]
        for event_id in event_ids:
            stored = connection.execute(
                "SELECT amount_decimal,currency FROM event_components WHERE event_id=? AND component_type='trade_value' "
                "AND component_subtype='settlement_amount'", (event_id,)).fetchall()
            if stored:
                if [(row["amount_decimal"], row["currency"]) for row in stored] != [(amount, component.currency)]:
                    bump("abweichender bekannter Zahlungsbetrag (unverändert)")
                continue
            component_id = uuid4().hex
            connection.execute(
                "INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype,source_evidence_ids_json) "
                "VALUES(?,?,'trade_value',?,?,'settlement_amount',?)",
                (component_id, event_id, amount, component.currency,
                 json.dumps(tuple(getattr(component, "source_evidence_ids", ())))))
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
                "VALUES(?,?,?,?,'import','event',?,'create',?,?)",
                (uuid4().hex, import_id, event_id, document_id, f"component:{component_id}", f"{amount}|{component.currency}", now))
            bump("Zahlungsbeträge laut Beleg ergänzt")
            touched.add(event_id)

    @staticmethod
    def _reparse_add_printed_price(connection, import_id, document_id, item, now, bump, touched) -> None:
        """Nutzerauftrag 8. Dezember 2026: gedruckten Kurs (``trade_detail``/``price``) an schon gebuchten Käufen und
        Verkäufen nachtragen, wenn er dort fehlt (z. B. Baader-Kontoauszug „Krypto Kauf … Kurs EUR …“, importiert vor
        dem Speichern des Kurses). Er bewertet Positionen ohne Report (letzter Abrechnungskurs). Vorhandene Werte bleiben."""
        prices = [component for component in item.components
                  if component.category == "trade_detail" and component.kind == "price"
                  and component.amount is not None and component.currency]
        if len(prices) != 1:
            return
        component = prices[0]
        amount = canonical_decimal(component.amount.text)
        event_ids = [row[0] for row in connection.execute(
            "SELECT DISTINCT ed.event_id FROM event_documents ed JOIN events e ON e.event_id=ed.event_id "
            "WHERE ed.document_id=? AND ed.page_or_entry=? AND e.kind IN ('BUY','SELL')", (document_id, item.candidate_id))]
        for event_id in event_ids:
            stored = connection.execute(
                "SELECT amount_decimal,currency FROM event_components WHERE event_id=? AND component_type='trade_value' "
                "AND component_subtype='price'", (event_id,)).fetchall()
            if stored:
                known = {(canonical_decimal(row["amount_decimal"]), row["currency"]) for row in stored}
                if known != {(amount, component.currency)}:
                    bump("abweichender bekannter Kurs (unverändert)")
                continue
            component_id = uuid4().hex
            connection.execute(
                "INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype,source_evidence_ids_json) "
                "VALUES(?,?,'trade_value',?,?,'price',?)",
                (component_id, event_id, amount, component.currency,
                 json.dumps(tuple(getattr(component, "source_evidence_ids", ())))))
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
                "VALUES(?,?,?,?,'import','event',?,'create',?,?)",
                (uuid4().hex, import_id, event_id, document_id, f"component:{component_id}", f"{amount}|{component.currency}", now))
            bump("Kurse laut Beleg ergänzt")
            touched.add(event_id)

    @staticmethod
    def _reparse_add_depot_booking_date(connection, document_id, item, bump, touched, assets) -> None:
        """Auftrag 4.81: Depotbuchungstag laut Beleg an schon gebuchten Stückpositionen nachtragen, wenn er fehlt.
        Zuordnung über die Belegstelle und die gleiche Stückzahl; ein vorhandener Wert bleibt."""
        movements = [movement for movement in item.movements
                     if movement.movement_type == "quantity" and movement.booking_date is not None and movement.amount is not None]
        if not movements:
            return
        event_ids = [row[0] for row in connection.execute(
            "SELECT ed.event_id FROM event_documents ed JOIN events e ON e.event_id=ed.event_id "
            "WHERE ed.document_id=? AND ed.page_or_entry=? AND e.kind=?", (document_id, item.candidate_id, item.kind))]
        for event_id in event_ids:
            for movement in movements:
                rows = connection.execute(
                    "SELECT position_id,account_id,instrument_id,depot_booked_on FROM positions WHERE event_id=? "
                    "AND instrument_id IS NOT NULL AND quantity_decimal=?",
                    (event_id, canonical_decimal(movement.amount.text))).fetchall()
                if len(rows) != 1:
                    continue
                booked = movement.booking_date.isoformat()
                if rows[0]["depot_booked_on"] is not None:
                    if rows[0]["depot_booked_on"] != booked:
                        bump("abweichender bekannter Depotbuchungstag (unverändert)")
                    continue
                connection.execute("UPDATE positions SET depot_booked_on=? WHERE position_id=?", (booked, rows[0]["position_id"]))
                bump("Depotbuchungstage ergänzt")
                touched.add(event_id)
                assets.add((rows[0]["account_id"], f"INSTRUMENT:{rows[0]['instrument_id']}", None, rows[0]["instrument_id"]))

    @staticmethod
    def _reparse_add_trade_value_date(connection, import_id, document_id, item, now, bump, touched) -> None:
        """Nur belegte Valuta eindeutig zugeordneter Wertpapierabrechnungen ergänzen."""
        if item.kind not in {"BUY", "SELL", "REDEMPTION"}:
            return
        dates = {entry.value for entry in item.dates if entry.meaning == "value_date" and entry.value is not None}
        dates.update(movement.value_date for movement in item.movements
                     if movement.movement_type == "cash" and movement.value_date is not None)
        if len(dates) != 1:
            return
        value_date = next(iter(dates))
        value = value_date.isoformat()
        references = dict(item.references)
        reference = references.get("bank_reference") if references.get("bank_reference_status") == "RECOGNIZED" else None
        rows = connection.execute(
            "SELECT DISTINCT e.event_id,e.value_date FROM event_documents ed JOIN events e ON e.event_id=ed.event_id "
            "WHERE ed.document_id=? AND e.kind=? AND (ed.page_or_entry=? OR e.bank_reference=?)",
            (document_id, item.kind, item.candidate_id, reference),
        ).fetchall()
        if len(rows) != 1:
            return
        event_id, previous = rows[0]
        if previous is not None:
            if previous != value:
                bump("abweichende bekannte Valuta (unverändert)")
            return
        sources = tuple(dict.fromkeys(
            evidence_id for movement in item.movements if movement.value_date == value_date
            for evidence_id in movement.value_date_evidence_ids
        ))
        connection.execute("UPDATE events SET value_date=? WHERE event_id=?", (value, event_id))
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,"
            "field_name,action,value_text,created_at,source_evidence_ids_json) VALUES(?,?,?,?,'import','event','value_date','set',?,?,?)",
            (uuid4().hex, import_id, event_id, document_id, value, now, json.dumps(sources)),
        )
        bump("Valuta von Wertpapierabrechnungen ergänzt")
        touched.add(event_id)

    def enrich_document_from_reparse(self, import_id: str, document_id: str, items) -> dict:
        """Ergänzt aus einem neu geparsten Beleg nur, was bisher unbekannt war; Herkunft = ursprünglicher Import.

        Steuerdetails an verknüpften Buchungen (fehlende Beträge, neue Felder), gespeicherte Kandidaten offener/zugeordneter
        Belege, Vorabpauschalen, Jahresstand, Freistellungsverbrauch und im Zeilenumbruch abgeschnittene Bankreferenzen.
        Bekannte, abweichende Werte bleiben unverändert und werden gezählt."""
        from portman_v10.infrastructure.preview_codec import decode_preview, encode_preview
        from portman_v10.application.contracts import ImportPreview

        counts = {}

        def bump(key, value=1):
            counts[key] = counts.get(key, 0) + value

        now = datetime.now().astimezone().isoformat()
        corrections = []
        with self.transaction() as connection:
            touched = set()
            booked_assets = set()
            for item in items:
                item = _infer_preview_exemption_zero(item)
                self._reparse_add_tax_components(connection, import_id, document_id, item, now, bump, touched)
                self._reparse_add_printed_settlement(connection, import_id, document_id, item, now, bump, touched)
                self._reparse_add_printed_price(connection, import_id, document_id, item, now, bump, touched)
                self._reparse_add_depot_booking_date(connection, document_id, item, bump, touched, booked_assets)
                self._reparse_add_trade_value_date(connection, import_id, document_id, item, now, bump, touched)
                # 4.46: Vorabpauschale, die beim ursprünglichen Import noch nicht als Steuerinformation gespeichert wurde
                # (z. B. ING vor Parser 0.25.0), mit der Herkunft dieses Imports nachtragen.
                if (self._is_advance_tax_notice(item) and self._advance_tax_notice_ready(item)
                        and not connection.execute("SELECT 1 FROM instrument_tax_notices WHERE import_id=? AND candidate_id=?",
                                                   (import_id, item.candidate_id)).fetchone()
                        and not connection.execute("SELECT 1 FROM instrument_tax_notices WHERE document_id=?",
                                                   (item.document_id,)).fetchone()):
                    self._record_instrument_tax_notice(connection, item, import_id, now)
                    bump("Vorabpauschalen als Steuerinformation angelegt")
                details = [component for component in item.components if component.category == "tax_detail"]
                if details:
                    event_ids = [row[0] for row in connection.execute(
                        "SELECT DISTINCT event_id FROM import_contributions WHERE import_id=? AND document_id=? "
                        "AND ((field_name='evidence' AND value_text LIKE ?) OR (field_name='event' AND value_text LIKE ?))",
                        (import_id, document_id, f'%"{item.candidate_id}"%',
                         f'%"candidate_id": "{item.candidate_id}"%'))]
                    for event_id in event_ids:
                        for component in details:
                            if component.amount is None:
                                # ING-Folge (11.12.2026): einen unbekannten Freistellungsverbrauch wie beim Erstimport anlegen, wenn
                                # die Buchung diese Angabe noch gar nicht führt – sonst gälte ein Jahr mit unbekanntem Verbrauch als
                                # vollständig. Andere fehlende Felder nicht: V10 unterscheidet hier „unbekannt“ nicht von „nicht
                                # anwendbar“ (z. B. Vorabpauschalen-Werte an einer Ausschüttung).
                                if component.kind == "exemption_order_used" and not connection.execute(
                                        "SELECT 1 FROM event_components WHERE event_id=? AND component_type='other' AND component_subtype=?",
                                        (event_id, component.kind)).fetchone():
                                    component_id = uuid4().hex
                                    connection.execute(
                                        "INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype,"
                                        "source_evidence_ids_json) VALUES(?,?,'other',NULL,?,?,?)",
                                        (component_id, event_id, component.currency, component.kind, json.dumps(component.source_evidence_ids)))
                                    connection.execute(
                                        "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at,source_evidence_ids_json) "
                                        "VALUES(?,?,?,?,'import','event',?,'create',?,?,?)",
                                        (uuid4().hex, import_id, event_id, document_id, f"component:{component_id}", f"None|{component.currency}", now,
                                         json.dumps(component.source_evidence_ids)))
                                    bump("unbekannte Steuerdetails angelegt"); touched.add(event_id)
                                continue
                            stored = connection.execute(
                                "SELECT component_id,amount_decimal,currency,source_evidence_ids_json FROM event_components WHERE event_id=? AND component_type='other' "
                                "AND component_subtype=?", (event_id, component.kind)).fetchall()
                            amount = canonical_decimal(component.amount.text)
                            if not stored:
                                component_id = uuid4().hex
                                connection.execute(
                                    "INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype,source_evidence_ids_json) "
                                    "VALUES(?,?,'other',?,?,?,?)", (component_id, event_id, amount, component.currency, component.kind,
                                                                    json.dumps(component.source_evidence_ids)))
                                connection.execute(
                                    "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at,source_evidence_ids_json) "
                                    "VALUES(?,?,?,?,'import','event',?,'create',?,?,?)",
                                    (uuid4().hex, import_id, event_id, document_id, f"component:{component_id}", f"{amount}|{component.currency}", now,
                                     json.dumps(component.source_evidence_ids)))
                                bump("Steuerdetails ergänzt"); touched.add(event_id)
                            elif len(stored) == 1 and stored[0]["amount_decimal"] == amount:
                                previous_evidence = tuple(json.loads(stored[0]["source_evidence_ids_json"]))
                                evidence = tuple(dict.fromkeys((*previous_evidence, *component.source_evidence_ids)))
                                if evidence != previous_evidence:
                                    evidence_json = json.dumps(evidence)
                                    connection.execute("UPDATE event_components SET source_evidence_ids_json=? WHERE component_id=?",
                                                       (evidence_json, stored[0]["component_id"]))
                                    connection.execute(
                                        "UPDATE import_contributions SET source_evidence_ids_json=? WHERE import_id=? AND event_id=? "
                                        "AND document_id=? AND field_name=?",
                                        (evidence_json, import_id, event_id, document_id, f"component:{stored[0]['component_id']}"))
                                    bump("Steuerbelegstellen ergänzt"); touched.add(event_id)
                            elif len(stored) == 1 and stored[0]["amount_decimal"] is None:
                                connection.execute("UPDATE event_components SET amount_decimal=?,currency=?,source_evidence_ids_json=? WHERE component_id=?",
                                                   (amount, component.currency, json.dumps(component.source_evidence_ids), stored[0]["component_id"]))
                                connection.execute("UPDATE import_contributions SET value_text=? WHERE import_id=? AND event_id=? AND field_name=?",
                                                   (f"{amount}|{component.currency}", import_id, event_id, f"component:{stored[0]['component_id']}"))
                                bump("Steuerdetails ergänzt"); touched.add(event_id)
                            elif any(row["amount_decimal"] is not None and row["amount_decimal"] != amount for row in stored):
                                if (component.kind == "taxable_amount" and len(stored) == 1
                                        and self._taxable_amount_checks(details, amount)
                                        and not self._component_has_other_source(connection, event_id, stored[0]["component_id"], import_id, document_id)):
                                    # Nutzerentscheidung 13.11.: alter Parserfehler (Wert vor Freistellung) aus genau diesem Beleg korrigieren.
                                    previous = stored[0]["amount_decimal"]
                                    connection.execute("UPDATE event_components SET amount_decimal=?,source_evidence_ids_json=? WHERE component_id=?",
                                                       (amount, json.dumps(component.source_evidence_ids), stored[0]["component_id"]))
                                    connection.execute("UPDATE import_contributions SET value_text=? WHERE import_id=? AND event_id=? AND field_name=?",
                                                       (f"{amount}|{component.currency}", import_id, event_id, f"component:{stored[0]['component_id']}"))
                                    corrections.append((event_id, stored[0]["component_id"], previous, amount))
                                    bump("steuerpflichtiger Betrag korrigiert"); touched.add(event_id)
                                else:
                                    bump("abweichende bekannte Werte (unverändert)")
                    encoded = encode_preview(ImportPreview(import_id, 1, 0, (item,), ()))
                    cursor = connection.execute("UPDATE document_assignments SET candidate_json=? WHERE import_id=? AND candidate_id=?",
                                                (encoded, import_id, item.candidate_id))
                    bump("Belegeinträge aktualisiert", cursor.rowcount)
                    for row in connection.execute("SELECT notice_id,components_json FROM instrument_tax_notices WHERE import_id=? AND candidate_id=?",
                                                  (import_id, item.candidate_id)).fetchall():
                        stored_components = json.loads(row["components_json"])
                        known = {(value.get("category"), value.get("kind")): value for value in stored_components}
                        changed = False
                        for component in item.components:
                            if component.category not in {"tax", "tax_detail"} or component.amount is None:
                                continue
                            current = known.get((component.category, component.kind))
                            if current is None:
                                stored_components.append({"category": component.category, "kind": component.kind,
                                                          "amount": canonical_decimal(component.amount.text), "currency": component.currency,
                                                          "evidence_ids": list(component.source_evidence_ids)})
                                changed = True
                            elif current.get("amount") is None:
                                current["amount"] = canonical_decimal(component.amount.text); changed = True
                        if changed:
                            connection.execute("UPDATE instrument_tax_notices SET components_json=? WHERE notice_id=?",
                                               (json.dumps(stored_components, sort_keys=True), row["notice_id"]))
                            bump("Vorabpauschalen ergänzt")
                    # Freistellungsverbrauch: unbekannten Eintrag desselben Vorgangs durch den belegten ersetzen – ebenso einen
                    # undatierten, wenn der Parser jetzt den Zuflusstag liefert (sonst stünden zwei abweichende Einträge da).
                    for component in details:
                        if (component.kind == "exemption_order_used" and component.amount is not None and component.source_event_key
                                and self._consumption_subject(connection, component) is not None):
                            # Prüfbefund B11: nur ersetzen, wenn der belegte Eintrag tatsächlich angelegt werden kann.
                            dated = component.tax_as_of is not None
                            stale = [row[0] for row in connection.execute(
                                "SELECT s.statement_id FROM tax_consumption_statements s JOIN tax_consumption_sources src ON src.statement_id=s.statement_id "
                                "WHERE s.source_event_key=? AND src.import_id=? AND (s.amount_decimal IS NULL OR (? AND s.as_of IS NULL))",
                                (component.source_event_key, import_id, int(dated)))]
                            for statement_id in stale:
                                connection.execute("DELETE FROM tax_consumption_sources WHERE statement_id=? AND import_id=?", (statement_id, import_id))
                                connection.execute("DELETE FROM tax_consumption_statements WHERE statement_id=? AND NOT EXISTS "
                                                   "(SELECT 1 FROM tax_consumption_sources x WHERE x.statement_id=?)", (statement_id, statement_id))
                    before = connection.execute("SELECT count(*) FROM tax_consumption_statements").fetchone()[0]
                    self._persist_tax_consumption(connection, (item,), import_id)
                    bump("Freistellungsverbrauch nachgetragen", connection.execute("SELECT count(*) FROM tax_consumption_statements").fetchone()[0] - before)
                if any(component.category == "tax_state" for component in item.components):
                    before = connection.execute("SELECT count(*) FROM tax_year_states").fetchone()[0]
                    self._persist_tax_year_states(connection, (item,), import_id, now)
                    bump("Jahresstände nachgetragen", connection.execute("SELECT count(*) FROM tax_year_states").fetchone()[0] - before)
                references = dict(item.references)
                new_reference = (references.get("bank_reference") or "").strip()
                if references.get("bank_reference_status") == "RECOGNIZED" and new_reference:
                    cash = next((movement for movement in item.movements if movement.movement_type == "cash" and movement.amount and movement.date), None)
                    if cash is not None:
                        rows = connection.execute(
                            "SELECT c.event_id,c.value_text FROM import_contributions c JOIN positions p ON p.event_id=c.event_id "
                            "WHERE c.import_id=? AND c.document_id=? AND c.field_name='bank_reference' AND c.action IN ('create','set') "
                            "AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL AND p.effective_date=?",
                            (import_id, document_id, cash.amount.text, cash.date.isoformat())).fetchall()
                        for row in rows:
                            old = row["value_text"] or ""
                            suffix = new_reference[len(old):]
                            if old and new_reference != old and new_reference.startswith(old) and suffix.isdigit() and len(suffix) <= 3:
                                connection.execute("UPDATE events SET bank_reference=?,revision=revision+1 WHERE event_id=? AND bank_reference=?",
                                                   (new_reference, row["event_id"], old))
                                connection.execute("UPDATE import_contributions SET value_text=? WHERE import_id=? AND event_id=? AND field_name='bank_reference'",
                                                   (new_reference, import_id, row["event_id"]))
                                bump("Referenzen vervollständigt"); touched.add(row["event_id"])
            added_wkns = self._record_instrument_wkns(connection, import_id, tuple(items), now, document_id)
            if added_wkns:
                bump("WKN aus Beleg nachgetragen", added_wkns)
            # Deka D1 (11.12.2026): Jahressummen laut Bank, die ein neuerer Parser in einem bereits übernommenen Beleg findet
            # (z. B. eingebettete Steuerbescheinigung im Jahresdepotauszug); idempotent über Import und Vorgang.
            from portman_v10.infrastructure.annual_tax import complete_annual_tax_statements, record_annual_tax_statements
            # Deka D7 (13.12.2026): zuerst fehlende Zeilen vorhandener Jahressummen ergänzen, dann neue Jahressummen.
            completed_annual = complete_annual_tax_statements(connection, import_id, tuple(items))
            if completed_annual:
                bump("Jahressummen laut Bank ergänzt", completed_annual)
                added_wkns += completed_annual
            annual_before = connection.execute("SELECT count(*) FROM annual_tax_statements").fetchone()[0]
            record_annual_tax_statements(connection, import_id, tuple(items))
            added_annual = connection.execute("SELECT count(*) FROM annual_tax_statements").fetchone()[0] - annual_before
            if added_annual:
                bump("Jahressummen laut Bank nachgetragen", added_annual)
                added_wkns += added_annual  # Metadatenrevision erhöhen, auch wenn keine Buchung berührt wurde
            # comdirect C1 (11.12.2026): ebenso Verlustverrechnungen/Jahresstände laut Bank (z. B. Steuerübersicht im
            # Finanzreport), die ein neuerer Parser in einem bereits übernommenen Beleg findet; idempotent.
            from portman_v10.infrastructure.loss_offsets import record_loss_offsets
            added_offsets = record_loss_offsets(connection, import_id, tuple(items), enrich=True)
            if added_offsets:
                bump("Bankstand Verlustverrechnung nachgetragen", added_offsets)
                added_wkns += added_offsets
            from portman_v10.infrastructure.loss_pot_activity import record_itemized_tax_bases
            itemized_count, tax_events = record_itemized_tax_bases(connection, import_id, items, now)
            if itemized_count:
                bump("Steuerbasen aus Einzelaufstellung ergänzt", itemized_count)
                added_wkns += itemized_count
                touched.update(tax_events)
            from portman_v10.infrastructure.ing_loss_offset_addendum import ADDENDUM

            for item in items:
                if ADDENDUM not in dict(item.references):
                    continue
                saved = connection.execute(
                    "SELECT normalized_preview_json FROM import_previews WHERE import_id=?", (import_id,),
                ).fetchone()
                if saved and (preview := decode_preview(saved[0])) and item.candidate_id not in {v.candidate_id for v in preview.items}:
                    documents = tuple(replace(v, status="information", document_type=item.document_type, plugin_id=item.plugin_id,
                                              plugin_version=item.plugin_version, handler_id=item.handler_id,
                                              error_code=None, warning_messages=(), parser_issues=())
                                      if v.document_id == document_id else v for v in preview.documents)
                    connection.execute("UPDATE import_previews SET normalized_preview_json=?,updated_at=? WHERE import_id=?",
                                       (encode_preview(replace(preview, items=(*preview.items, item), documents=documents)), now, import_id))
                updated = connection.execute(
                    "UPDATE import_job_documents SET status='information',document_type=?,plugin_id=?,plugin_version=?,handler_id=?,"
                    "error_code=NULL,warning_messages_json='[]' WHERE document_id=? AND status='unsupported' "
                    "AND job_id IN (SELECT job_id FROM import_jobs WHERE import_id=?)",
                    (item.document_type, item.plugin_id, item.plugin_version, item.handler_id, document_id, import_id),
                ).rowcount
                if updated:
                    bump("ING-Zusatzbelege nachträglich erkannt")
                    added_wkns += 1
            report_prices = self._reparse_fill_report_price(connection, document_id, items)
            if report_prices:
                bump("Kurs im Depotstand nachgetragen", report_prices)
            price_currencies = self._reparse_fill_report_price_currency(connection, document_id, items)
            if price_currencies:
                bump("Kurswährung im Depotstand nachgetragen", price_currencies)
            price_currencies += report_prices
            if (added_wkns or price_currencies) and not touched:
                self._bump_metadata_revision(connection)
            if touched:
                for event_id in touched:
                    connection.execute("UPDATE events SET revision=revision+1 WHERE event_id=?", (event_id,))
                revision = self._bump_metadata_revision(connection)
                for event_id in sorted(touched):
                    connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) VALUES(?, 'transaction', ?, ?)",
                                       (revision, event_id, import_id))
                if booked_assets:
                    # 4.81: Der Depotbuchungstag ändert den Reportabgleich und den Bestand am Stichtag.
                    self._refresh_balance_index_assets(connection, booked_assets, revision)
                for event_id, component_id, previous, amount in corrections:
                    self._record_manual_change(connection, revision, "event_component", component_id, "update",
                                               {"event_id": event_id, "taxable_amount": previous, "document_id": document_id},
                                               {"event_id": event_id, "taxable_amount": amount, "document_id": document_id,
                                                "source": "reparse_correction"})
        return counts

    @staticmethod
    def _reparse_fill_report_price(connection, document_id, items) -> int:
        """Kurs einer gespeicherten Reportposition nachtragen, wenn er bisher fehlte (ältere Parserstände lasen
        Fremdwährungskurse nicht). Nur bei gleicher Reportposition, gleicher Stückzahl und gleichem oder fehlendem
        Kursdatum; ein vorhandener Kurs bleibt unverändert."""
        filled = 0
        for item in items:
            snapshot = getattr(item, "report_snapshot", None)
            if snapshot is None:
                continue
            reports = "(SELECT report_id FROM depot_report_snapshots WHERE document_id=? AND parser_snapshot_id=?)"
            for position in snapshot.positions:
                if position.price is None or not position.price_currency:
                    continue
                price = SQLiteStore._decimal(position.price)
                price_date = position.price_date.isoformat() if position.price_date else None
                values = (price, position.price_currency, price_date)
                condition = ("price_decimal IS NULL AND (price_currency IS NULL OR price_currency=?) "
                             "AND (price_date IS NULL OR price_date=?) AND quantity_decimal=? COLLATE PORTMAN_DECIMAL ")
                common = (position.price_currency, price_date, position.quantity.text)
                if position.parser_position_id:
                    changed = connection.execute(
                        "UPDATE depot_report_positions SET price_decimal=?,price_currency=?,price_date=COALESCE(price_date,?) "
                        f"WHERE {condition} AND parser_position_id=? AND report_id IN {reports}",
                        (*values, *common, position.parser_position_id, document_id, snapshot.snapshot_id)).rowcount
                    if changed:
                        filled += changed
                        continue
                if position.instrument_id:
                    filled += connection.execute(
                        "UPDATE depot_report_positions SET price_decimal=?,price_currency=?,price_date=COALESCE(price_date,?) "
                        f"WHERE {condition} AND parser_position_id IS NULL AND instrument_id=? AND report_id IN {reports} "
                        "AND (SELECT count(*) FROM depot_report_positions other WHERE other.report_id=depot_report_positions.report_id "
                        "AND other.instrument_id=depot_report_positions.instrument_id)=1",
                        (*values, *common, position.instrument_id, document_id, snapshot.snapshot_id)).rowcount
        return filled

    @staticmethod
    def _reparse_fill_report_price_currency(connection, document_id, items) -> int:
        """Parserauftrag 4.75: Kurswährung einer gespeicherten Reportposition nachtragen, wenn sie bisher fehlte.

        Nur bei gleicher Reportposition (Beleg, Parser-Stand, Positionskennung) und gleichem Kurs; ein vorhandener Wert
        bleibt. Ohne Kurswährung blendet der Kursverlauf die Reportkurse aus."""
        filled = 0
        for item in items:
            snapshot = getattr(item, "report_snapshot", None)
            if snapshot is None:
                continue
            reports = "(SELECT report_id FROM depot_report_snapshots WHERE document_id=? AND parser_snapshot_id=?)"
            for position in snapshot.positions:
                if not position.price_currency or position.price is None:
                    continue
                price = SQLiteStore._decimal(position.price)
                if position.parser_position_id:
                    changed = connection.execute(
                        "UPDATE depot_report_positions SET price_currency=? WHERE price_currency IS NULL AND parser_position_id=? "
                        f"AND price_decimal=? AND report_id IN {reports}",
                        (position.price_currency, position.parser_position_id, price, document_id, snapshot.snapshot_id)).rowcount
                    if changed:
                        filled += changed
                        continue
                if position.instrument_id:
                    # Ältere Reportstände ohne gespeicherte Positionskennung: wie beim Wiederimport über das Wertpapier,
                    # nur wenn es im Reportstand genau einmal vorkommt.
                    filled += connection.execute(
                        "UPDATE depot_report_positions SET price_currency=? WHERE price_currency IS NULL AND parser_position_id IS NULL "
                        f"AND instrument_id=? AND price_decimal=? AND report_id IN {reports} AND (SELECT count(*) FROM "
                        "depot_report_positions other WHERE other.report_id=depot_report_positions.report_id "
                        "AND other.instrument_id=depot_report_positions.instrument_id)=1",
                        (position.price_currency, position.instrument_id, price, document_id, snapshot.snapshot_id)).rowcount
        return filled

    @staticmethod
    def _taxable_amount_checks(details, taxable) -> bool:
        """Kontrollrechnung des neu gelesenen Belegs: Grundlage − Freistellung − Verluste = steuerpflichtig."""
        values = {component.kind: component.amount.text for component in details if component.amount is not None}
        if "assessment_basis" not in values or "exemption_order_used" not in values:
            return False
        parts = [values["assessment_basis"], "-" + values["exemption_order_used"].lstrip("-")]
        if "loss_offset_used" in values:
            parts.append("-" + values["loss_offset_used"].lstrip("-"))
        return compare_decimal_text(sum_decimal_text(parts), taxable) == 0

    @staticmethod
    def _component_has_other_source(connection, event_id, component_id, import_id, document_id) -> bool:
        return connection.execute(
            "SELECT 1 FROM import_contributions WHERE event_id=? AND field_name=? AND NOT (import_id IS ? AND document_id IS ?) LIMIT 1",
            (event_id, f"component:{component_id}", import_id, document_id)).fetchone() is not None

    @staticmethod
    def _consumption_subject(connection, component) -> str | None:
        """Steuerbezug eines Freistellungsverbrauchs: nur bei Jahr, Vorgangsschlüssel und genau einem Bezug des Kontos."""
        if not component.tax_year or not component.source_event_key or not component.tax_account_id:
            return None
        subjects = tuple(row[0] for row in connection.execute(
            "SELECT tax_subject_id FROM tax_subject_accounts WHERE account_id=? ORDER BY tax_subject_id",
            (component.tax_account_id,)))
        return subjects[0] if len(subjects) == 1 else None

    def _persist_tax_consumption(self, connection, items, import_id):
        for item in items:
            item = _infer_preview_exemption_zero(item)
            if not item.document_id:
                continue
            source_documents = tuple(value for value in item.document_id.split("|") if value)
            for component in item.components:
                if component.category != "tax_detail" or component.kind != "exemption_order_used":
                    continue
                subject = self._consumption_subject(connection, component)
                if subject is None:
                    continue
                self._insert_tax_consumption(connection, TaxConsumptionInput(
                    subject, component.tax_year, component.amount, "individual", component.tax_as_of,
                    "complete" if component.amount is not None else "unknown", component.source_event_key,
                    source_documents, import_id,
                ))

    @staticmethod
    def _can_accept_unmatched_finanzreport(item):
        """Automatische Neuanlage nur nach dokumentiertem Kein-Treffer und belegter Einzel-Geldzeile."""
        if (item.kind != "CASH_BOOKING" or (item.plugin_id, item.handler_id) not in STATEMENT_CASH_HANDLERS):
            return False
        references = dict(item.references)
        bank_reference = (references.get("bank_reference") or "").strip()
        recognized_reference = references.get("bank_reference_status") == "RECOGNIZED" and bool(bank_reference)
        reference_is_missing = (
            not recognized_reference and not bank_reference
            and set(item.missing_codes) == {"BANK_REFERENCE_MISSING"}
        )
        if (item.review_status not in {"needs_review", "complete_candidate"}
                or not (reference_is_missing or recognized_reference)
                or (recognized_reference and (item.missing_fields or item.missing_codes))
                or not any(warning.code == "FINANZREPORT_NO_MATCH" for warning in item.warnings)
                or any(warning.severity == "ERROR" for warning in item.warnings)):
            return False
        if item.conflicts:
            return False
        if len(item.movements) != 1:
            return False
        movement = item.movements[0]
        if (movement.movement_type != "cash" or movement.amount is None or movement.amount.text == "0"
                or not movement.currency or not movement.account_id or not movement.date or movement.status != "ACTUAL"):
            return False
        return True

    @staticmethod
    def _can_accept_in_document_duplicate(item):
        """Nutzerauftrag 17. November 2026: Gleiche Zeilen im selben Kontoauszug (z. B. drei gleiche Gutschriften am selben
        Tag) dürfen einzeln und ausdrücklich als eigene Buchung angenommen werden – nur ohne vorhandenen Treffer in der
        Datenbank (Kein-Treffer-Prüfung), nie automatisch und nie per Sammelaktion."""
        if (item.kind != "CASH_BOOKING" or (item.plugin_id, item.handler_id) not in STATEMENT_CASH_HANDLERS
                or item.review_status != "needs_review" or set(item.missing_codes) != {"BANK_REFERENCE_MISSING"}):
            return False
        references = dict(item.references)
        if references.get("bank_reference_status") == "RECOGNIZED" or (references.get("bank_reference") or "").strip():
            return False
        if (not item.conflicts or any(conflict.code != ErrorCode.POSSIBLE_DUPLICATE or conflict.related_event_id
                                      or conflict.message != IN_DOCUMENT_DUPLICATE_MESSAGE for conflict in item.conflicts)):
            return False
        if (not any(warning.code == "FINANZREPORT_NO_MATCH" for warning in item.warnings)
                or any(warning.severity != "WARNING" or warning.code not in {"FINANZREPORT_NO_MATCH", "POSSIBLE_DUPLICATE"}
                       for warning in item.warnings)):
            return False
        if len(item.movements) != 1:
            return False
        movement = item.movements[0]
        return (movement.movement_type == "cash" and movement.amount is not None and movement.amount.text != "0"
                and bool(movement.currency) and bool(movement.account_id) and movement.date is not None
                and movement.status == "ACTUAL")

    def preview_auto_action(self, item) -> tuple[str | None, str | None]:
        """Gibt dieselbe automatische Aktion zurück, die commit_import ohne Nutzerwahl nutzt."""
        with self._review_reader() as connection:
            return self._preview_auto_action_with(connection, item)

    def _preview_auto_action_with(self, connection, item) -> tuple[str | None, str | None]:
        already = self._already_imported_action(connection, item)
        if already is not None:
            return already
        if self._is_advance_tax_notice(item):
            # V10-123: Vorabpauschale ohne Geldbewegung wird Steuerinformation am Instrument (keine Buchung).
            return ("accept", None) if self._advance_tax_notice_ready(item) else ("park", None)
        if self._is_tax_information_candidate(item):
            # Steuermitteilung: mit passender Ertragsbuchung ausdrücklich zuordnen, sonst offener Beleg (V10-117).
            targets = self._tax_information_target_ids(connection, item)
            if not targets:
                return "park", None
            # Genau ein Ziel: Vorschlag „link“; die Probeverknüpfung prüft der Commit (sonst offener Beleg).
            return ("link", targets[0]) if len(targets) == 1 else (None, None)
        try:
            self._validate_import_candidate_targets(connection, item)
        except ApplicationError:
            return None, None
        target = self._auto_finanzreport_link_target(connection, item)
        if target:
            return "link", target
        deka_target = self._deka_auto_link_target(connection, item)
        if deka_target:
            return "link", deka_target
        if self._can_park_document_candidate(item):
            return "park", None
        if self._can_accept_unmatched_finanzreport(item) or self._can_accept_unreferenced_comdirect_income(item):
            return "create", None
        if self._can_auto_accept_with_store(connection, item):
            return "accept", None
        return None, None

    @staticmethod
    def _already_imported_action(connection, item):
        """Dieselbe Datei erneut importiert: Zeile bzw. Bestand ist bereits genau so übernommen (12. November 2026).

        Eine Belegzeile, deren Kandidat (Dokument + Parser-Ereignis) schon mit genau einer Buchung verknüpft ist,
        wird mit dieser Buchung verknüpft (unverändert, idempotent). Ein Depotbestand derselben Datei und desselben
        Parser-Snapshots wird angenommen; der Commit erkennt ihn wieder und legt nichts doppelt an.
        """
        if not item.document_id:
            return None
        snapshot = item.report_snapshot
        if snapshot is not None:
            stored = connection.execute(
                "SELECT 1 FROM depot_report_snapshots WHERE document_id=? AND parser_snapshot_id=? LIMIT 1",
                (item.document_id, snapshot.snapshot_id)).fetchone()
            return ("accept", None) if stored else None
        rows = connection.execute(
            "SELECT DISTINCT event_id FROM event_documents WHERE document_id=? AND page_or_entry=?",
            (item.document_id, item.candidate_id)).fetchall()
        targets = {value.related_event_id for value in item.conflicts if value.related_event_id}
        if len(rows) != 1 or targets != {rows[0][0]} or item.warnings or item.missing_fields:
            return None
        return "link", rows[0][0]

    @classmethod
    def _can_auto_accept_with_store(cls, connection, item) -> bool:
        """Wie _can_auto_accept_candidate; ein zweiter Depotbestand zu Depot und Stichtag braucht eine Entscheidung."""
        if not cls._can_auto_accept_candidate(item):
            return False
        snapshot = item.report_snapshot
        if snapshot is not None and connection.execute(
                "SELECT 1 FROM depot_report_snapshots WHERE depot_account_id=? AND as_of=? AND document_id<>? LIMIT 1",
                (snapshot.depot_account_id, snapshot.as_of.isoformat(), item.document_id)).fetchone():
            return False
        return True

    @staticmethod
    def _can_auto_accept_candidate(item) -> bool:
        """Nutzerentscheidung 12. November 2026: ohne Warnung, Konflikt und fehlende Angabe automatisch annehmen.

        Gilt für freigegebene Buchungskandidaten und belegte Depotbestände laut Report. Jede Warnung, jeder
        Dublettenhinweis und jede Lücke verlangt weiterhin eine Entscheidung; der Commit prüft wie bei „Annehmen“.
        """
        snapshot = item.report_snapshot
        # Parserauftrag 4.63: beim Depotbestand sperren reine INFO-Hinweise nicht (z. B. bereinigter Gleitkommarest);
        # Buchungskandidaten behalten die strenge Regel.
        warnings = [value for value in item.warnings if not (snapshot is not None and value.severity == "INFO")]
        if warnings or item.conflicts or item.missing_fields or item.missing_codes:
            return False
        if snapshot is not None:
            return bool(snapshot.depot_account_id and snapshot.as_of and (snapshot.positions or (item.plugin_id,item.handler_id) in ONLINE_REPORT_HANDLERS)
                        and (item.plugin_id, item.handler_id) in REPORT_SNAPSHOT_HANDLERS
                        and all(position.instrument_id and position.quantity and not position.quantity.text.startswith("-")
                                for position in snapshot.positions))
        if item.review_status != "complete_candidate" or not item.movements:
            return False
        if not SQLiteStore._is_released_booking_candidate(item) or SQLiteStore._is_secondary_document_candidate(item):
            return False
        if any(movement.account_id is None or movement.date is None for movement in item.movements):
            return False
        try:
            SQLiteStore._validate_comdirect_sale_quantity(item)
        except ApplicationError:
            return False
        return True

    @staticmethod
    def _can_park_document_candidate(item) -> bool:
        """Offen abgelegt wird nur ein vollständiger Zweitbeleg, der später sicher ergänzen kann."""
        if not SQLiteStore._is_secondary_document_candidate(item):
            return False
        if _is_zero_total_trade(item):
            return False  # 4.61: Abrechnung mit Total 0,00 hat keine Kontobuchung, die sie später ergänzen könnte
        if SQLiteStore._is_tax_information_candidate(item):
            return True
        # Vollständig heißt: höchstens die fehlende Bankreferenz offen (comdirect-Belege ohne Referenzzeile).
        # Treffer oder Dublettenhinweise verlangen eine Entscheidung (zuordnen/ignorieren), keine Ablage.
        # Einlösung und ING-Abrechnungen (V10-138): Geld ist laut Beleg nur erwartet; die spätere Auszugsbuchung belegt es.
        tolerated = _TEXT_LINK_TOLERATED_CODES if (item.plugin_id, item.handler_id, item.kind) in {
            ("user.comdirect-ertraege", "einloesung", "REDEMPTION"),
            ("user.ing-wertpapiere", "kauf", "BUY"), ("user.ing-wertpapiere", "verkauf", "SELL"),
            ("user.ing-wertpapiere", "dividendengutschrift", "DIVIDEND"),
            ("baader.pdf", "dividende", "DIVIDEND"),  # V10-141
            # Prüfbefund M3: Baader-Abrechnung vor ihrem Periodenauszug wird abgelegt und mit dem Auszug zugeordnet.
            ("baader.pdf", "wertpapierabrechnung", "BUY"), ("baader.pdf", "wertpapierabrechnung", "SELL"),
            ("baader.pdf", "kryptoabrechnung", "BUY"),  # 4.70
        } else {"BANK_REFERENCE_MISSING"}
        if (item.review_status not in {"complete_candidate", "needs_review"} or item.conflicts
                or any(code not in tolerated for code in item.missing_codes)
                or (tolerated == {"BANK_REFERENCE_MISSING"}
                    and any("bankreferenz" not in field.casefold() for field in item.missing_fields))):
            return False
        try:
            SQLiteStore._validate_comdirect_sale_quantity(item)
        except ApplicationError:
            return False
        return True

    @staticmethod
    def _is_secondary_document_candidate(item) -> bool:
        """Zweitbelege nach V10-117: Buchung kommt aus dem Finanzreport, der Beleg wird zugeordnet statt gebucht."""
        if item.report_snapshot is not None or not item.document_id:
            return False
        if SQLiteStore._is_tax_information_candidate(item):
            return True
        return (item.plugin_id, item.handler_id, item.kind) in TRANSACTION_DOCUMENT_KINDS

    def validate_import_candidate_targets(self, item) -> None:
        with self._review_reader() as connection:
            self._validate_import_candidate_targets(connection, item)

    @staticmethod
    def _is_released_booking_candidate(item) -> bool:
        """Eine gemeinsame Freigabeliste für Review und Commit; unbekannte Handler bleiben gesperrt."""
        if item.report_snapshot is not None or item.plugin_id is None:
            return True
        if (item.plugin_id,item.handler_id) in ONLINE_CASH_HANDLERS:
            return item.kind == 'CASH_BOOKING'
        booking_kinds = {
            ("user.comdirect-ertraege", "wertpapierkauf"): {"BUY"},
            ("user.comdirect-ertraege", "wertpapierverkauf"): {"SELL"},
            ("user.comdirect-ertraege", "einloesung"): {"REDEMPTION"},
            ("user.comdirect-ertraege", "dividendengutschrift"): {"DIVIDEND"},
            ("user.comdirect-ertraege", "ertragsgutschrift"): {"DIVIDEND"},
            ("comdirect.finanzreport", "finanzreport"): {"CASH_BOOKING"},
            ("user.ing-wertpapiere", "girokontoauszug"): {"CASH_BOOKING"},
            ("baader.pdf", "periodenkontoauszug"): {"CASH_BOOKING"},  # 4.60
            # Auszugszeilen als Geldbuchung: Renault (4.66 Entscheidung c), pbb direkt und finvesto Konto flex (3. Dezember 2026).
            ("renault.kontoauszug", "kontoauszug"): {"CASH_BOOKING"},
            ("chase.kontoauszug", "kontoauszug"): {"CASH_BOOKING"},  # 4.76
            ("user.bank-of-scotland-kontoauszug", "kontoauszug"): {"CASH_BOOKING"},  # BoS-Anbindung (0.67.0)
            ("miles-and-more.kreditkarte", "umsatzabrechnung"): {"CASH_BOOKING"},  # Parser 0.68.0
            ("user.pbb-direkt", "kontoauszug"): {"CASH_BOOKING"},
            ("fnz.finvesto", "kontoauszug"): {"CASH_BOOKING"},
            ("user.ing-wertpapiere", "kauf"): {"BUY"},
            ("user.ing-wertpapiere", "verkauf"): {"SELL"},
            ("user.ing-wertpapiere", "dividendengutschrift"): {"DIVIDEND"},
            ("baader.pdf", "wertpapierabrechnung"): {"BUY", "SELL"},
            ("baader.pdf", "kryptoabrechnung"): {"BUY"},  # 4.70: nur Zweitbeleg/offener Beleg
            ("baader.pdf", "dividende"): {"DIVIDEND"},  # V10-141: nur Zweitbeleg/offener Beleg
            # V10-143: belegter einseitiger Depoteingang (Hinweis „einseitig“ verlangt ausdrückliche Annahme).
            ("baader.pdf", "depotuebertrag"): {"TRANSFER_IN"},
            # V10-170: FNZ-VL-Depot (VL-Kauf ohne Geld, Ausschüttung mit Wiederanlage, Verkauf auf Referenzkonto).
            ("fnz.finvesto", "umsatzabrechnung"): {"BUY", "SELL", "DIVIDEND"},
            ("fnz.finvesto", "depotauszug"): {"BUY", "SELL", "DIVIDEND"},  # 4.80: Umsätze im Quartalsdepotauszug
            # V10-140 (Nutzerentscheidung 12.12.2026): Deka-Ausschüttung mit Wiederanlage als Ertrag mit Stückzugang.
            ("user.deka-quartalsbericht", "quartalsbericht"): {"DIVIDEND"},
            ("user.deka-quartalsbericht", "ertragsabrechnung"): {"DIVIDEND"},  # D5: Tagesauszug, gleicher Vorgang
            # Parserauftrag 4.53: Bezugsrechte – Einbuchung und wertlose Ausbuchung als reine Stückbewegung.
            ("user.ing-wertpapiere", "bestandsveraenderung"): {"RIGHTS_ALLOCATION", "RIGHTS_EXPIRY"},
        }
        return item.kind in booking_kinds.get((item.plugin_id, item.handler_id), set())

    @staticmethod
    def _reference_context_accounts(item) -> set[str]:
        """Kontext der sicheren Bankreferenz: Geldkonten; beim Depotübertrag (ohne Geld) Depot und Wertpapier (V10-143).

        Eine Übertragsreferenz kann mehrere Wertpapiere umfassen; deshalb gehört die belegte ISIN (sonst WKN) zum
        Kontext. Ohne Wertpapierkennung gibt es keinen sicheren Referenzkontext.
        """
        cash = {movement.account_id for movement in item.movements if movement.movement_type == "cash" and movement.account_id}
        # V10-170: FNZ-VL-Kauf und Wiederanlage bewegen kein V10-Geld; Kontext wie beim Übertrag Depot + Wertpapier.
        # 4.53: Bezugsrechte-Ein-/Ausbuchung ist ebenfalls geldlos.
        # Prüfbefund H2: Baader-Abrechnung mit Total 0,00 hat kein Geld; Kontext Depot + Wertpapier wie beim Übertrag.
        if cash or (item.kind not in {"TRANSFER_IN", "TRANSFER_OUT", "RIGHTS_ALLOCATION", "RIGHTS_EXPIRY"}
                    and item.plugin_id != "fnz.finvesto" and not _is_zero_total_trade(item)):
            return cash
        references = dict(item.references)
        security = references.get("security_isin") or references.get("security_wkn")
        if not security:
            return set()
        return {f"{movement.account_id}#{security}" for movement in item.movements
                if movement.movement_type == "quantity" and movement.account_id}

    @staticmethod
    def _is_dividend_reversal_candidate(item) -> bool:
        return item.kind == "REVERSAL" and (
            (item.plugin_id == "user.comdirect-ertraege" and item.handler_id in {"dividendengutschrift", "ertragsgutschrift"})
            # 4.61 (Nutzerentscheidung 24. November 2026): Baader-Storno ↔ Ursprungsdividende und Storno-Buchung im Auszug.
            or (item.plugin_id == "baader.pdf" and item.handler_id == "dividende"))

    @staticmethod
    def _dividend_reversal_targets(connection, item) -> tuple[DividendReversalTarget, ...]:
        """Liefert nur beleggestützte Paare; der Stornobetrag dient ausdrücklich nicht als Debitbetrag."""
        if not SQLiteStore._is_dividend_reversal_candidate(item):
            return ()
        cash_movements = tuple(value for value in item.movements if value.movement_type == "cash")
        instrument_ids = tuple(item.instrument_ids)
        references = dict(item.references)
        original_reference = references.get("reversal_original_reference")
        original_booking_date = references.get("reversal_original_booking_date")
        original_value_date = references.get("reversal_original_value_date")
        if not original_value_date:
            original_value_date = references.get("reversal_original_payment_date")
        original_business_date = references.get("reversal_original_business_date")
        reference_evidenced = any(
            value.field == "reversal_original_reference"
            and value.excerpt.strip() == original_reference.strip()
            for value in item.source_evidence
        ) if original_reference and original_reference.strip() else False
        reversal_bank_reference = references.get("bank_reference")
        reversal_reference_recognized = references.get("bank_reference_status") == "RECOGNIZED"
        if len(cash_movements) != 1 or len(instrument_ids) != 1:
            return ()
        # V10-122: Ohne belegte Ursprungsreferenz (z. B. comdirect-Storno „Storno unserer Gutschrift vom …“) zählt
        # der Betrag: Gutschrift und Belastung entsprechen genau dem Stornobetrag, gleiches Wertpapier und Konto.
        by_reference = bool(reference_evidenced and original_reference and original_reference.strip())
        movement = cash_movements[0]
        # 4.61: Der Baader-Storno nennt die Gutschrift nur als erwartet (Valuta = Zahltag der Ursprungsdividende); die
        # tatsächliche Belastung steht im Perioden-Kontoauszug („Storno Coupons/Dividende … ISIN …“), bis 60 Tage später.
        baader = item.plugin_id == "baader.pdf"
        baader_isins = {row[0] for row in connection.execute(
            "SELECT value FROM instrument_identifiers WHERE instrument_id=? AND lower(identifier_type)='isin'", (instrument_ids[0],))
        } if baader else set()
        if (movement.status != ("EXPECTED" if baader else "ACTUAL") or movement.amount is None
                or compare_decimal_text(movement.amount.text, "0") >= 0
                or not movement.account_id or not movement.currency or movement.date is None):
            return ()
        reversal_date = movement.date
        reversal_debits = []
        debit_rows = connection.execute(
            "SELECT e.event_id,e.booking_date,e.bank_reference,e.reference_context,e.original_text,p.account_id,p.currency,p.amount_decimal,"
            "p.effective_date,(SELECT count(*) FROM positions cp WHERE cp.event_id=e.event_id AND cp.currency IS NOT NULL) AS cash_count "
            "FROM events e JOIN positions p ON p.event_id=e.event_id "
            "WHERE e.kind='CASH_BOOKING' AND p.currency IS NOT NULL AND p.account_id=? AND p.currency=? "
            "AND NOT EXISTS (SELECT 1 FROM dividend_reversal_links r WHERE r.cash_event_id=e.event_id) "
            "ORDER BY e.booking_date,e.event_id",
            (movement.account_id, movement.currency),
        ).fetchall()
        for row in debit_rows:
            if row["cash_count"] != 1 or row["amount_decimal"] is None or compare_decimal_text(row["amount_decimal"], "0") >= 0:
                continue
            if by_reference and reversal_reference_recognized and (
                    row["bank_reference"] != reversal_bank_reference
                    or row["reference_context"] != movement.account_id):
                continue
            if not by_reference and compare_decimal_text(row["amount_decimal"], movement.amount.text) != 0:
                continue
            effective_date = date.fromisoformat(row["effective_date"])
            day_difference = abs((effective_date - reversal_date).days)
            if baader:
                text = " ".join((row["original_text"] or "").split())
                # Wertpapier über die ISIN im Text; fehlt sie im Auszugstext (nur „ISIN“), belegt die Valuta der
                # Ursprungsgutschrift in der Storno-Zeile den Bezug (Betrag, Konto und Zeitraum sind ohnehin geprüft).
                storno_value_dates = set(_BAADER_STORNO_VALUE_DATE.findall(text))
                if (not 0 <= (effective_date - reversal_date).days <= 60 or not storno_value_dates
                        or not (any(isin in text for isin in baader_isins)
                                or reversal_date.strftime("%d.%m.%Y") in storno_value_dates)):
                    continue
            elif day_difference > 3:
                continue
            reversal_debits.append((row, effective_date, day_difference))

        original_rows = connection.execute(
            "SELECT DISTINCT e.event_id,e.booking_date,e.value_date,e.bank_reference,e.reference_context,p.account_id,p.currency,p.amount_decimal,p.effective_date,"
            "a.instrument_id,(SELECT count(*) FROM positions cp WHERE cp.event_id=e.event_id AND cp.currency IS NOT NULL) AS cash_count "
            "FROM events e JOIN positions p ON p.event_id=e.event_id "
            "JOIN event_instrument_attributions a ON a.event_id=e.event_id "
            "WHERE e.kind='DIVIDEND' AND p.currency IS NOT NULL AND p.account_id=? AND p.currency=? "
            "AND a.instrument_id=? ORDER BY e.booking_date,e.event_id",
            (movement.account_id, movement.currency, instrument_ids[0]),
        ).fetchall()
        originals = []
        reversed_originals = {row[0] for row in connection.execute("SELECT original_event_id FROM dividend_reversal_links")}
        storno_depots = SQLiteStore._document_depot_ids(connection, references)
        for row in original_rows:
            if (row["cash_count"] != 1 or row["amount_decimal"] is None
                    or compare_decimal_text(row["amount_decimal"], "0") <= 0):
                continue
            if by_reference and (row["bank_reference"] != original_reference
                                 or row["reference_context"] != movement.account_id):
                continue
            if not by_reference:
                if (row["event_id"] in reversed_originals
                        or compare_decimal_text(row["amount_decimal"], movement.amount.text.lstrip("-")) != 0):
                    continue
                if storno_depots and not connection.execute(
                        "SELECT 1 FROM event_instrument_attributions WHERE event_id=? AND instrument_id=? "
                        "AND (depot_account_id IS NULL OR depot_account_id=?)",
                        (row["event_id"], instrument_ids[0], next(iter(storno_depots)))).fetchone():
                    continue
                if baader:
                    # Ursprungsgutschrift im Auszug: gebucht ab der Valuta, bei Neuabrechnungen bis 60 Tage später.
                    if not 0 <= (date.fromisoformat(row["effective_date"]) - reversal_date).days <= 60:
                        continue
                elif not (original_booking_date or original_value_date):
                    original_day = date.fromisoformat(row["effective_date"])
                    if original_business_date:
                        # Parser 0.10.6: „Storno unserer Gutschrift vom …“ = Geschäftstag der Ursprungsgutschrift;
                        # comdirect bucht Ertragsgutschriften bis zehn Tage danach (vgl. V10-120).
                        offset = (original_day - date.fromisoformat(original_business_date)).days
                        if not 0 <= offset <= 10:
                            continue
                    elif abs((original_day - reversal_date).days) > 3:
                        continue
            if original_booking_date and row["booking_date"] != original_booking_date:
                continue
            if original_value_date and original_value_date not in {row["value_date"], row["effective_date"]}:
                continue
            originals.append(row)

        results = []
        for original in originals:
            for debit, _effective_date, day_difference in reversal_debits:
                results.append(DividendReversalTarget(
                    original["event_id"], date.fromisoformat(original["booking_date"]),
                    ExactValue(original["amount_decimal"]), original["currency"], original["account_id"],
                    instrument_ids[0], debit["event_id"], date.fromisoformat(debit["booking_date"]),
                    ExactValue(debit["amount_decimal"]), debit["currency"], debit["account_id"],
                    ("Ursprungsreferenz stimmt exakt; tatsächliche Belastung liegt auf demselben Konto und innerhalb von drei Tagen."
                     if by_reference else
                     "Ohne Ursprungsreferenz: Gutschrift desselben Wertpapiers über den Stornobetrag auf demselben Konto"
                     + (" am belegten Ursprungsdatum" if original_booking_date or original_value_date
                        else " bis zehn Tage nach dem belegten Gutschriftsdatum" if original_business_date
                        else " innerhalb von drei Tagen")
                     + ("; Belastung in gleicher Höhe im Baader-Auszug bis 60 Tage nach der Valuta." if baader
                        else "; Belastung in gleicher Höhe innerhalb von drei Tagen.")),
                ))
        return tuple(results)

    def dividend_reversal_targets(self, item) -> tuple[DividendReversalTarget, ...]:
        connection = self.connect()
        try:
            return self._dividend_reversal_targets(connection, item)
        finally:
            connection.close()

    @staticmethod
    def _bank_reference_groups(items) -> dict:
        grouped = {}
        for item in items:
            references = dict(item.references)
            reference = references.get("bank_reference")
            if not reference or references.get("bank_reference_status") != "RECOGNIZED":
                continue
            account_ids = {movement.account_id for movement in item.movements
                           if movement.movement_type == "cash" and movement.account_id}
            if account_ids:
                grouped.setdefault(("|".join(sorted(account_ids)), reference.strip()), []).append(item)
        return grouped

    @staticmethod
    def _is_report_cash_booking(item) -> bool:
        return (item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS)

    @staticmethod
    def _report_reference_rows_same_day(item, rows):
        """Nutzerbefund 14.11.: Wiederkehrende Lastschriften (2009) tragen jeden Monat dieselbe Kennung „ID … / …“.

        Dieselbe Reportbuchung erscheint in einem weiteren Report immer mit demselben Buchungstag. Für eine
        Finanzreport-Buchung zählt eine vorhandene Reportbuchung mit gleicher Referenz, aber anderem Buchungstag,
        daher nicht als derselbe Vorgang. Andere Vorgangsarten (Zweitbelege mit Handels-/Valutadatum) bleiben unberührt."""
        if not SQLiteStore._is_report_cash_booking(item):
            return tuple(rows)
        days = {movement.date.isoformat() for movement in item.movements if movement.movement_type == "cash" and movement.date}
        return tuple(row for row in rows if row["kind"] != "CASH_BOOKING" or row["booking_date"] in days)

    @staticmethod
    def _reference_rows_without_counter_booking(connection, item, rows):
        """Nutzerbefund 17.12.2026: Baader führt „Storno Coupons/Dividende“ im Periodenauszug unter der Vorgangs-Nr. der
        Originalgutschrift. Eine Auszugsbuchung mit genau einer Geldbewegung ist nicht derselbe Vorgang wie eine
        vorhandene Buchung mit gleicher Referenz, wenn diese an einem anderen Buchungstag gebucht ist und auf demselben
        Konto in derselben Währung genau den Gegenbetrag trägt. Gleicher Tag oder anderer Betrag bleiben unverändert."""
        cash = [movement for movement in item.movements if movement.movement_type == "cash"]
        if not SQLiteStore._is_report_cash_booking(item) or len(cash) != 1:
            return tuple(rows)
        movement = cash[0]
        if (movement.amount is None or movement.date is None or not movement.account_id or not movement.currency
                or compare_decimal_text(movement.amount.text, "0") == 0):
            return tuple(rows)
        counter = canonical_decimal(format(-Decimal(movement.amount.text), "f"))
        kept = []
        for row in rows:
            positions = connection.execute(
                "SELECT account_id,currency,amount_decimal FROM positions WHERE event_id=? AND currency IS NOT NULL",
                (row["event_id"],)).fetchall()
            counter_booking = (
                row["booking_date"] != movement.date.isoformat() and len(positions) == 1
                and positions[0]["account_id"] == movement.account_id and positions[0]["currency"] == movement.currency
                and positions[0]["amount_decimal"] is not None and compare_decimal_text(positions[0]["amount_decimal"], counter) == 0
            )
            if not counter_booking:
                kept.append(row)
        return tuple(kept)

    @staticmethod
    def _recurring_report_reference_candidates(items) -> frozenset[str]:
        """Finanzreport-Buchungen mit gleicher Referenz an paarweise verschiedenen Buchungstagen (Nutzerbefund 14.11.)."""
        result = set()
        for group in SQLiteStore._bank_reference_groups(items).values():
            if len(group) < 2 or not all(SQLiteStore._is_report_cash_booking(item) for item in group):
                continue
            days = [tuple(sorted({movement.date for movement in item.movements
                                  if movement.movement_type == "cash" and movement.date})) for item in group]
            if all(len(value) == 1 for value in days) and len(set(days)) == len(group):
                result.update(item.candidate_id for item in group)
        return frozenset(result)

    @staticmethod
    def _ambiguous_document_reference_candidates(items) -> frozenset[str]:
        """Nutzerbefund 13.11.: Die Bank vergibt dieselbe Referenz mehrfach im selben Beleg (z. B. zwei Lastschriften).

        Gleiche Referenz, gleicher Beleg, paarweise verschiedene Geldbewegungen → zwei Vorgänge; die Referenz ist dann
        nicht eindeutig und wird nicht zur Dublettenerkennung genutzt. Ebenso (Nutzerbefund 14.11.) gleiche Referenz
        in Finanzreport-Buchungen an paarweise verschiedenen Buchungstagen (wiederkehrende Lastschrift)."""
        result = set()
        for group in SQLiteStore._bank_reference_groups(items).values():
            if len(group) < 2:
                continue
            recurring = SQLiteStore._recurring_report_reference_candidates(group)
            if len({item.document_id for item in group}) != 1 and not recurring:
                continue
            signatures = [tuple(sorted((movement.account_id, movement.currency, movement.amount.text if movement.amount else None,
                                        movement.date.isoformat() if movement.date else None)
                                       for movement in item.movements if movement.movement_type == "cash"))
                          for item in group]
            if all(signature and all(value[2] is not None for value in signature) for signature in signatures) \
                    and len(set(signatures)) == len(signatures):
                result.update(item.candidate_id for item in group)
        return frozenset(result)

    @staticmethod
    def _duplicate_import_bank_reference_candidates(items) -> frozenset[str]:
        """Kandidaten, die beim gemeinsamen Import dieselbe sichere Referenz auf dasselbe Konto verwenden.

        Ausgenommen: im selben Beleg mehrfach vergebene Referenz bei verschiedenen Bewegungen (dann nicht eindeutig)."""
        ambiguous = SQLiteStore._ambiguous_document_reference_candidates(items)
        return frozenset(item.candidate_id for group in SQLiteStore._bank_reference_groups(items).values() if len(group) > 1
                         for item in group if item.candidate_id not in ambiguous)

    @staticmethod
    def _validate_import_candidate_targets(connection, item):
        """Prüft die verpflichtenden Bewegungsfakten und Kontoziele vor Review und Commit."""
        if item.report_snapshot is None and not item.movements:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bestandswirksame Geld- oder Mengenbewegung fehlt")
        for movement in item.movements:
            if movement.movement_type not in {"cash", "quantity"}:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bewegungsart ist unbekannt")
            if movement.amount is None:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bewegung hat keinen belegten Betrag oder keine belegte Menge")
            if movement.date is None:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Bewegung hat kein belegtes Buchungsdatum")
            if movement.movement_type == "cash" and not movement.currency:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geldbewegung hat keine belegte Währung")
            if movement.movement_type == "quantity" and not movement.instrument_id:
                references = dict(item.references)
                can_create_instrument = (
                    item.instrument_resolution == "will_create"
                    and (_valid_isin(references.get("security_isin"))
                         or bool(re.fullmatch(r"[A-Z0-9]{6}", references.get("security_wkn") or "")))
                    and item.plugin_id is not None
                )
                if not can_create_instrument:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mengenbewegung hat keine eindeutige Instrumentzuordnung")
            if not movement.account_id:
                continue  # Fehlende Zuordnung wird separat als Kandidatenblocker behandelt.
            account = connection.execute("SELECT kind,currency FROM accounts WHERE account_id=?", (movement.account_id,)).fetchone()
            if account is None:
                raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT, "Zielkonto der Bewegung ist nicht vorhanden")
            if movement.movement_type == "cash":
                if account["kind"] != "cash":
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geldbewegung ist keinem Geldkonto zugeordnet")
                if movement.currency and account["currency"] != movement.currency:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Währung der Geldbewegung stimmt nicht mit dem Geldkonto überein")
            elif movement.movement_type == "quantity" and account["kind"] != "position":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Stückbewegung ist keinem Bestandskonto zugeordnet")

    @staticmethod
    def _purchase_text_link_allowed(connection, item, target_id, target_kind) -> bool:
        """V10-124/V10-138: Abrechnung ↔ Kontoauszugsbuchung, deren Text das Wertpapier nennt (exakter Betrag, ±10 Tage).

        Offen dürfen nur „Referenz fehlt“ und „Geld nur erwartet“ sein (die Auszugsbuchung belegt die Zahlung).
        Warnungen sperren nur die Automatik, nicht die ausdrückliche Verknüpfung; Fehler sperren beides.
        """
        return ((item.plugin_id, item.handler_id, item.kind) in _PURCHASE_DOCUMENT_KEYS
                and all(code in _TEXT_LINK_TOLERATED_CODES for code in item.missing_codes)
                and SQLiteStore._explicit_text_link_warnings_ok(item)
                and target_id in SQLiteStore._purchase_instrument_targets(connection, item, (target_id,))
                and SQLiteStore._can_link_finanzreport_evidence(
                    connection, SQLiteStore._align_income_to_text_target(connection, item, target_id), target_id, target_kind))

    def can_link_incomplete_candidate(self, item, target_id: str) -> bool:
        """Prüft, ob ein unvollständiger Kandidat genau in einem Commit-Sonderpfad verknüpft werden darf."""
        if not target_id or not any(conflict.related_event_id == target_id and
                                    conflict.code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT}
                                    for conflict in item.conflicts):
            return False
        connection = self.connect()
        try:
            try:
                self._validate_import_candidate_targets(connection, item)
            except ApplicationError:
                return False
            target = connection.execute("SELECT kind FROM events WHERE event_id=?", (target_id,)).fetchone()
            if target is None:
                return False
            if connection.execute("SELECT 1 FROM event_documents WHERE event_id=? AND document_id=?", (target_id, item.document_id)).fetchone():
                return any(conflict.code == ErrorCode.POSSIBLE_DUPLICATE and conflict.related_event_id == target_id
                           for conflict in item.conflicts)
            report_or_transaction_link = (
                ((item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS)
                 or (item.plugin_id, item.handler_id, item.kind) in TRANSACTION_DOCUMENT_KINDS)
                and item.review_status == "needs_review"
                and set(item.missing_codes) == {"BANK_REFERENCE_MISSING"}
                and not item.warnings
                and len(item.conflicts) == 1
                and item.conflicts[0].code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT}
                and item.conflicts[0].related_event_id == target_id
            )
            if report_or_transaction_link and self._can_link_finanzreport_evidence(connection, item, target_id, target["kind"]):
                return True
            if (self._is_unreferenced_comdirect_income_candidate(item)
                    and all(conflict.code == ErrorCode.POSSIBLE_DUPLICATE for conflict in item.conflicts)
                    and self._can_link_finanzreport_evidence(connection, item, target_id, target["kind"])):
                return True
            if ((item.plugin_id, item.handler_id, item.kind) in _INCOME_DOCUMENT_KEYS and self._explicit_text_link_warnings_ok(item)
                    and all(code in _TEXT_LINK_TOLERATED_CODES for code in item.missing_codes)
                    and target_id in {event_id for event_id, _effective in self._income_text_targets(connection, item)}
                    and self._can_link_finanzreport_evidence(
                        connection, self._align_income_to_text_target(connection, item, target_id), target_id, target["kind"])):
                return True  # V10-120: Ziel durch Originalbuchungstext belegt (gleiche Regel wie im Commit)
            if self._purchase_text_link_allowed(connection, item, target_id, target["kind"]):
                return True  # V10-138: gleiche Regel wie im Commit
            baader_candidate = (item.plugin_id, item.handler_id, item.kind) in BAADER_TRADE_KINDS
            return (baader_candidate and item.review_status == "needs_review" and not item.warnings
                    and set(item.missing_codes) == {"CASH_EXPECTED_ONLY"}
                    and self._can_link_finanzreport_evidence(connection, item, target_id, target["kind"]))
        finally:
            connection.close()

    @staticmethod
    def _can_accept_unreferenced_comdirect_income(item):
        """Lässt nur geprüfte tatsächliche comdirect-Ertragsgutschriften ohne Bankreferenz annehmen."""
        if (not SQLiteStore._is_unreferenced_comdirect_income_candidate(item)
                or item.review_status != "complete_candidate"
                or item.warnings or item.conflicts or item.disposition == "conflict"):
            return False
        return True

    @staticmethod
    def _is_unreferenced_comdirect_income_candidate(item):
        if ((item.plugin_id, item.handler_id, item.kind) not in {
                ("user.comdirect-ertraege", "dividendengutschrift", "DIVIDEND"),
                ("user.comdirect-ertraege", "ertragsgutschrift", "DIVIDEND"),
            }
                or set(item.missing_codes) != {"BANK_REFERENCE_MISSING"}):
            return False
        if dict(item.references).get("bank_reference_status") == "RECOGNIZED" or dict(item.references).get("bank_reference"):
            return False
        if len(item.movements) != 1:
            return False
        movement = item.movements[0]
        return (
            movement.movement_type == "cash" and movement.amount is not None and compare_decimal_text(movement.amount.text, "0") > 0
            and movement.currency is not None and movement.account_id is not None and movement.date is not None
            and movement.status == "ACTUAL"
        )

    @staticmethod
    def _auto_finanzreport_link_target(connection, item):
        """Liefert nur ein einziges, in der Vorschau exakt geprüftes Verknüpfungsziel."""
        report_candidate = (item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS)
        if not report_candidate:
            return SQLiteStore._auto_finanzreport_target_for_transaction(connection, item)
        reference = dict(item.references).get("bank_reference")
        reference_status = dict(item.references).get("bank_reference_status")
        if reference_status == "RECOGNIZED" and reference:
            if (item.review_status not in {"complete_candidate", "needs_review"}
                    or item.missing_fields or item.missing_codes or item.warnings
                    or len(item.conflicts) != 1
                    or item.conflicts[0].code != ErrorCode.POSSIBLE_DUPLICATE
                    or not item.conflicts[0].related_event_id or len(item.movements) != 1):
                return None
            movement = item.movements[0]
            target_id = item.conflicts[0].related_event_id
            target = connection.execute(
                "SELECT kind,bank_reference,reference_context FROM events WHERE event_id=?", (target_id,),
            ).fetchone()
            if target is None or not SQLiteStore._can_link_finanzreport_evidence(connection, item, target_id, target["kind"]):
                return None
            # Reine Geldbuchung: nur dieselbe Referenz im selben Kontokontext ist derselbe Vorgang.
            # Abrechnung/Ertragsbeleg: Report-Buchungsreferenz und Abrechnungsreferenz sind verschiedene
            # Kennungen desselben Vorgangs; die exakte Kontobewegung am Buchungstag entscheidet.
            if target["kind"] == "CASH_BOOKING" and (target["bank_reference"] != reference
                                                     or target["reference_context"] != movement.account_id):
                return None
            return target_id
        if (item.review_status != "needs_review" or set(item.missing_codes) != {"BANK_REFERENCE_MISSING"}
                or item.warnings or len(item.conflicts) != 1
                or item.conflicts[0].code != ErrorCode.POSSIBLE_DUPLICATE
                or not item.conflicts[0].related_event_id):
            return None
        target_id = item.conflicts[0].related_event_id
        target = connection.execute("SELECT kind FROM events WHERE event_id=?", (target_id,)).fetchone()
        if target is None or not SQLiteStore._can_link_finanzreport_evidence(connection, item, target_id, target["kind"]):
            return None
        return target_id

    @staticmethod
    def _auto_finanzreport_target_for_transaction(connection, item):
        """Verknüpft eine Abrechnung automatisch zu genau einer exakten Report-Geldbuchung."""
        supported = TRANSACTION_DOCUMENT_KINDS
        if ((item.plugin_id, item.handler_id, item.kind) in _INCOME_DOCUMENT_KEYS
                and item.review_status in {"complete_candidate", "needs_review"}
                and not SQLiteStore._text_link_blocking_warnings(item)
                and all(conflict.code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT} for conflict in item.conflicts)
                and all(code in _TEXT_LINK_TOLERATED_CODES for code in item.missing_codes)):
            # V10-120: Der Buchungstext (Bruttobetrag, WKN/ISIN) entscheidet vor einem bloßen Betragstreffer;
            # Brutto ≠ Netto oder ein zufällig gleicher Nettobetrag einer anderen Gutschrift. Eindeutig am selben Tag.
            found = tuple(event_id for event_id, _effective in SQLiteStore._income_text_targets(connection, item))
            if found:
                if len(found) == 1 and SQLiteStore._can_link_finanzreport_evidence(
                        connection, SQLiteStore._align_income_to_text_target(connection, item, found[0]), found[0], "CASH_BOOKING"):
                    return found[0]
                return None
            if not item.conflicts:
                return None
        if ((item.plugin_id, item.handler_id, item.kind) in _PURCHASE_DOCUMENT_KEYS
                and item.review_status in {"complete_candidate", "needs_review"} and not item.warnings
                and all(conflict.code in {ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT} for conflict in item.conflicts)
                and all(code in _TEXT_LINK_TOLERATED_CODES for code in item.missing_codes)):
            # V10-124: Wertpapier im Buchungstext + exakter Betrag hat Vorrang vor dem Tagesabgleich.
            found = SQLiteStore._purchase_instrument_targets(connection, item)
            if len(found) == 1 and SQLiteStore._can_link_finanzreport_evidence(
                    connection, SQLiteStore._align_income_to_text_target(connection, item, found[0]), found[0], "CASH_BOOKING"):
                return found[0]
            if len(found) > 1:
                return None
        if ((item.plugin_id, item.handler_id, item.kind) not in supported
                or item.review_status not in {"complete_candidate", "needs_review"}
                or item.warnings or len(item.conflicts) != 1
                or item.conflicts[0].code != ErrorCode.POSSIBLE_DUPLICATE
                or not item.conflicts[0].related_event_id
                or any(code not in {"BANK_REFERENCE_MISSING"} for code in item.missing_codes)):
            return None
        target_id = item.conflicts[0].related_event_id
        target = connection.execute("SELECT kind,original_text FROM events WHERE event_id=?", (target_id,)).fetchone()
        if (target is None or target["kind"] != "CASH_BOOKING"
                or _income_text_contradicts(target["original_text"], item)
                or not SQLiteStore._can_link_finanzreport_evidence(connection, item, target_id, target["kind"])):
            return None
        return target_id

    def preview_rollback(self, selection):
        """Erstellt und speichert einen revisionsgebundenen, unverändernden Rücknahmeplan."""
        from portman_v10.application.contracts import ApplicationError, ErrorCode, RollbackContribution, RollbackPreview

        plan_id = uuid4().hex
        try:
            # Die Wirkungsberechnung kann bei tausenden Beiträgen deutlich über 30 s dauern. Sie liest nur und
            # läuft daher ohne Schreibsperre im Autocommit (keine lange Lesetransaktion, die im Journalmodus
            # DELETE das Commit anderer Schreiber blockieren würde). Gespeichert wird der Plan danach in einer
            # kurzen Transaktion – nur wenn sich die Datenrevision seit Beginn nicht geändert hat.
            connection = self.connect()
            try:
                revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
                if selection.all_imports:
                    import_ids = tuple(row[0] for row in connection.execute(
                        "SELECT import_id FROM imports WHERE status='committed' ORDER BY import_id"))
                else:
                    import_ids = tuple(sorted(set(selection.import_ids)))
                    for import_id in import_ids:
                        row = connection.execute("SELECT status FROM imports WHERE import_id=?", (import_id,)).fetchone()
                        if row is None:
                            raise ApplicationError(ErrorCode.NOT_FOUND, f"Import nicht gefunden: {import_id}")
                        has_contributions = connection.execute(
                            "SELECT 1 FROM import_contributions WHERE import_id=? LIMIT 1", (import_id,)
                        ).fetchone()
                        if row[0] != "committed" and not (row[0] == "rolled_back" and has_contributions):
                            raise ApplicationError(ErrorCode.VALIDATION_ERROR, f"Import {import_id} ist nicht mehr übernahmeaktiv")
                if not import_ids:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Die Rücknahmeauswahl enthält keine aktiven Importe")
                details = self._rollback_impact(connection, import_ids)
            finally:
                connection.close()
            with self.transaction() as connection:
                current = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
                if current != revision:
                    raise ApplicationError(
                        ErrorCode.STALE_REVISION,
                        "Die Daten haben sich während der Rücknahmevorschau geändert; bitte die Vorschau neu erstellen.")
                connection.execute("DELETE FROM rollback_plans WHERE data_revision<>?", (revision,))
                connection.execute("INSERT INTO rollback_plans(plan_id,data_revision,import_ids_json,created_at) VALUES(?,?,?,?)",
                                   (plan_id, revision, json.dumps(import_ids), datetime.now().astimezone().isoformat()))
            return RollbackPreview(plan_id, revision, import_ids, details["events"], details["dependencies"],
                                   details["contributions"], details["document_links"], details["instruments"],
                                   details["balance_impacts"], details["removable_instruments"],
                                   tuple(RollbackContribution(**value) for value in details["contribution_details"]),
                                   details["retained_reasons"], details["cost_basis_changes"])
        except ApplicationError:
            raise
        except sqlite3.Error as error:
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Rücknahmevorschau konnte nicht erstellt werden") from error

    def previous_imports_for_documents(self, document_ids):
        """Übernommene oder offene Importe, die einen dieser Belege enthalten (für Überspringen/Überschreiben)."""
        document_ids = tuple(dict.fromkeys(value for value in document_ids if value))
        if not document_ids:
            return ()
        marks = ",".join("?" for _ in document_ids)
        connection = self.connect()
        try:
            return tuple(connection.execute(
                f"SELECT DISTINCT jd.document_id, d.original_name, i.import_id, i.status, "
                f"(SELECT count(DISTINCT c.event_id) FROM import_contributions c WHERE c.import_id=i.import_id AND c.event_id IS NOT NULL "
                f"AND c.target_type='event' AND c.field_name='event' AND c.action='create') AS event_count "
                f"FROM import_job_documents jd JOIN import_jobs j ON j.job_id=jd.job_id JOIN imports i ON i.import_id=j.import_id "
                f"JOIN documents d ON d.document_id=jd.document_id "
                f"WHERE jd.document_id IN ({marks}) AND i.status IN ('committed','preview') ORDER BY jd.document_id, i.import_id",
                document_ids).fetchall())
        finally:
            connection.close()

    def overwrite_dependencies(self, import_ids):
        """Rücknahmehindernisse dieser Importe, abgesehen von manuellen Zahlungsstrom-Einordnungen (die löst Überschreiben)."""
        # Probe auf einem Snapshot im Arbeitsspeicher: die echte Datenbank wird nur gelesen und braucht keine
        # Schreibsperre (Nutzerbefund 12. November 2026: „database is locked“ während eines laufenden Imports).
        source = self.connect()
        connection = self._configure_connection(sqlite3.connect(":memory:", isolation_level=None))
        try:
            source.backup(connection)
            events = self._import_created_event_ids(connection, import_ids)
            if events:
                marks = ",".join("?" for _ in events)
                connection.execute(f"DELETE FROM cash_flow_classifications WHERE source_kind='manual' AND "
                                   f"(event_id IN ({marks}) OR linked_event_id IN ({marks}))", (*events, *events))
            impact = self._rollback_impact(connection, tuple(import_ids))
            # Eine selbst angelegte Buchung, die ein anderer Import ergänzt, bliebe nach der Rücknahme stehen und
            # verhinderte das Löschen; Überschreiben bricht dann vorab ab, statt halb auszuführen.
            retained = tuple(reason for reason in impact["retained_reasons"] if "nicht angelegt" not in reason)
            return tuple(impact["dependencies"]) + retained
        finally:
            source.close()
            connection.close()

    def manual_classification_event_ids(self, import_ids):
        connection = self.connect()
        try:
            events = self._import_created_event_ids(connection, import_ids)
            if not events:
                return ()
            marks = ",".join("?" for _ in events)
            return tuple(row[0] for row in connection.execute(
                f"SELECT DISTINCT event_id FROM cash_flow_classifications WHERE source_kind='manual' AND event_id IN ({marks}) ORDER BY event_id",
                events))
        finally:
            connection.close()

    @staticmethod
    def _import_created_event_ids(connection, import_ids):
        import_ids = tuple(import_ids)
        if not import_ids:
            return ()
        marks = ",".join("?" for _ in import_ids)
        return tuple(row[0] for row in connection.execute(
            f"SELECT DISTINCT event_id FROM import_contributions WHERE import_id IN ({marks}) AND event_id IS NOT NULL ORDER BY event_id",
            import_ids))

    @staticmethod
    def _rollback_impact(connection, import_ids):
        marks = ",".join("?" for _ in import_ids)
        contributions = connection.execute(
            f"SELECT * FROM import_contributions WHERE import_id IN ({marks}) ORDER BY contribution_id", import_ids).fetchall()
        events = tuple(sorted({row["event_id"] for row in contributions if row["event_id"]}))
        dependencies = []
        removable_events = []
        retained_events = set()
        retained_reasons = []
        remove_position_ids = set()
        if events:
            for event_id in events:
                selected_creation = connection.execute(
                    "SELECT 1 FROM import_contributions WHERE event_id=? AND target_type='event' AND field_name='event' AND action='create' LIMIT 1",
                    (event_id,)).fetchone()
                remaining = connection.execute(
                    f"SELECT 1 FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id WHERE c.event_id=? AND (c.source_kind='manual' OR (c.import_id NOT IN ({marks}) AND i.status='committed')) LIMIT 1",
                    (event_id, *import_ids)).fetchone()
                manual_classification = connection.execute(
                    "SELECT 1 FROM cash_flow_classifications WHERE event_id=? AND source_kind='manual' LIMIT 1", (event_id,)
                ).fetchone()
                if not remaining:
                    remaining = manual_classification
                if remaining:
                    retained_events.add(event_id)
                    manual_change = connection.execute(
                        "SELECT 1 FROM import_contributions WHERE event_id=? AND source_kind='manual' LIMIT 1", (event_id,)
                    ).fetchone()
                    active_source = connection.execute(
                        f"SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id "
                        f"WHERE c.event_id=? AND c.import_id NOT IN ({marks}) AND i.status='committed' LIMIT 1",
                        (event_id, *import_ids),
                    ).fetchone()
                    reasons = []
                    if manual_change:
                        reasons.append("manueller Änderung")
                    if active_source:
                        reasons.append("weiterem aktivem Importbeleg")
                    if manual_classification:
                        reasons.append("manueller Einordnung")
                    reason = " und ".join(reasons) or "verbleibender Herkunft"
                    retained_reasons.append(f"Vorgang {event_id} bleibt wegen {reason} erhalten")
                    continue
                if not selected_creation:
                    retained_events.add(event_id)
                    retained_reasons.append(f"Vorgang {event_id} bleibt erhalten, weil die ausgewählten Importe ihn nicht angelegt haben")
                    continue
                opening = connection.execute("SELECT 1 FROM opening_entries WHERE event_id=?", (event_id,)).fetchone()
                correction = connection.execute("SELECT event_id FROM events WHERE correction_of_event_id=? ORDER BY event_id", (event_id,)).fetchall()
                allocation = connection.execute("SELECT 1 FROM lot_allocations WHERE event_id=? LIMIT 1", (event_id,)).fetchone()
                corporate_action = connection.execute("SELECT 1 FROM corporate_action_resets WHERE event_id=? LIMIT 1", (event_id,)).fetchone()
                dependent_action = connection.execute("SELECT event_id FROM corporate_action_lot_sources WHERE lot_id IN (SELECT lot_id FROM corporate_action_lot_sources WHERE event_id=?) AND event_id<>? ORDER BY event_id LIMIT 1", (event_id,event_id)).fetchone() if corporate_action else None
                manual = connection.execute(
                    f"SELECT 1 FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id WHERE c.event_id=? AND (c.source_kind='manual' OR (c.import_id NOT IN ({marks}) AND i.status='committed')) LIMIT 1",
                    (event_id, *import_ids)).fetchone()
                if not manual:
                    manual = connection.execute(
                        "SELECT 1 FROM cash_flow_classifications WHERE event_id=? AND source_kind='manual' LIMIT 1", (event_id,)
                    ).fetchone()
                if opening:
                    dependencies.append(f"Vorgang {event_id}: manueller Eröffnungsbestand bleibt erhalten und blockiert die Löschung")
                if correction:
                    dependencies.append(f"Vorgang {event_id}: wird von späterer Korrektur {correction[0][0]} referenziert")
                if allocation:
                    dependencies.append(f"Vorgang {event_id}: besitzt Anschaffungstranchen-/Transferzuordnungen ohne selektive Provenienz")
                if dependent_action:
                    dependencies.append(f"Vorgang {event_id}: wird von späterer Kapitalmaßnahme {dependent_action[0]} verwendet")
                sale_dependency = connection.execute("SELECT event_id FROM sale_lot_allocations WHERE lot_id IN (SELECT lot_id FROM acquisition_lots WHERE origin_position_id IN (SELECT position_id FROM positions WHERE event_id=?)) LIMIT 1", (event_id,)).fetchone()
                if sale_dependency:
                    dependencies.append(f"Vorgang {event_id}: Anschaffungslot wird von Verkauf {sale_dependency[0]} verwendet")
                if manual:
                    dependencies.append(f"Vorgang {event_id}: enthält manuell oder durch verbleibende Quellen getragene Beiträge")
                if not (opening or correction or allocation or dependent_action or sale_dependency or manual):
                    removable_events.append(event_id)

        for contribution in contributions:
            if contribution["target_type"] != "event" or not contribution["field_name"].startswith("position:") or not contribution["event_id"]:
                continue
            position_id = contribution["field_name"].split(":", 1)[1]
            remaining_position_source = connection.execute(
                f"SELECT 1 FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id WHERE c.event_id=? AND c.field_name=? AND (c.source_kind='manual' OR (c.import_id NOT IN ({marks}) AND i.status='committed')) LIMIT 1",
                (contribution["event_id"], contribution["field_name"], *import_ids)).fetchone()
            if not remaining_position_source:
                manual_classification = connection.execute(
                    "SELECT 1 FROM cash_flow_classifications WHERE event_id=? AND source_kind='manual' LIMIT 1",
                    (contribution["event_id"],),
                ).fetchone()
                selected_event_creation = connection.execute(
                    f"SELECT 1 FROM import_contributions WHERE event_id=? AND target_type='event' AND field_name='event' AND action='create' AND import_id IN ({marks}) LIMIT 1",
                    (contribution["event_id"], *import_ids),
                ).fetchone()
                # Eine manuelle Klassifikation schützt beim Rollback des ursprünglichen
                # Imports dessen Buchung. Beim Rollback eines bloßen Ergänzungsbelegs
                # bleibt sie am Vorgang, hält aber dessen ergänzte Position nicht fest.
                if manual_classification and selected_event_creation:
                    continue
                allocation = connection.execute("SELECT event_id FROM lot_allocations WHERE position_id=? LIMIT 1", (position_id,)).fetchone()
                action_allocation = connection.execute("SELECT event_id FROM corporate_action_lot_sources WHERE source_position_id=? ORDER BY event_id LIMIT 1", (position_id,)).fetchone()
                sale_allocation = connection.execute("SELECT event_id FROM sale_lot_allocations WHERE lot_id IN (SELECT lot_id FROM acquisition_lots WHERE origin_position_id=?) LIMIT 1", (position_id,)).fetchone()
                if allocation or action_allocation or sale_allocation:
                    dependency_event = allocation[0] if allocation else action_allocation[0] if action_allocation else sale_allocation[0]
                    dependencies.append(f"Position {position_id}: durch Anschaffungstranche/Transfer {dependency_event} referenziert")
                else:
                    remove_position_ids.add(position_id)

        # Ein Kapitalmaßnahmen-Ereignis ist selbst Quelle der Folge-Lots.
        # Seine Herkunftsposition darf nur entfallen, wenn das Event entfernbar ist.
        for event_id in removable_events:
            remove_position_ids.update(row[0] for row in connection.execute("SELECT position_id FROM positions WHERE event_id=?", (event_id,)))

        for position_id in sorted(remove_position_ids):
            removable_event_marks = ",".join("?" for _ in removable_events)
            dependent_transfer = connection.execute(
                f"SELECT a.event_id FROM acquisition_lots l JOIN lot_allocations a ON a.lot_id=l.lot_id "
                f"WHERE l.origin_position_id=? AND a.event_id NOT IN ({removable_event_marks}) ORDER BY a.event_id LIMIT 1",
                (position_id, *removable_events),
            ).fetchone() if removable_events else connection.execute(
                "SELECT a.event_id FROM acquisition_lots l JOIN lot_allocations a ON a.lot_id=l.lot_id "
                "WHERE l.origin_position_id=? ORDER BY a.event_id LIMIT 1", (position_id,)
            ).fetchone()
            dependent_action = connection.execute(
                "SELECT event_id FROM corporate_action_lot_sources WHERE source_position_id=? AND event_id NOT IN (" + removable_event_marks + ") ORDER BY event_id LIMIT 1",
                (position_id, *removable_events),
            ).fetchone() if removable_events else connection.execute(
                "SELECT event_id FROM corporate_action_lot_sources WHERE source_position_id=? ORDER BY event_id LIMIT 1", (position_id,)
            ).fetchone()
            if dependent_transfer:
                dependencies.append(f"Position {position_id}: Herkunftslot wird von späterem Transfer {dependent_transfer[0]} verwendet")
            if dependent_action:
                dependencies.append(f"Position {position_id}: wird von späterer Kapitalmaßnahme {dependent_action[0]} verwendet")

        # Migration 0006 kann auf Datenstände treffen, deren ältere Imports noch keine
        # positionspezifischen Beiträge geschrieben haben. In dem Fall schützt eine
        # verbleibende Ereignis-/Belegquelle alle Positionen; eine manuelle Feldnotiz allein
        # schützt sie nicht vor dem Wegfall des selektierten Importursprungs.
        for event_id in events:
            has_position_sources = connection.execute(
                "SELECT 1 FROM import_contributions WHERE event_id=? AND field_name LIKE 'position:%' LIMIT 1", (event_id,)).fetchone()
            if has_position_sources or event_id in removable_events:
                continue
            selected_creator = connection.execute(
                f"SELECT 1 FROM import_contributions WHERE event_id=? AND target_type='event' AND field_name='event' AND action='create' AND import_id IN ({marks}) LIMIT 1",
                (event_id, *import_ids)).fetchone()
            if not selected_creator:
                continue
            other_position_support = connection.execute(
                f"SELECT 1 FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id WHERE c.event_id=? AND c.import_id NOT IN ({marks}) AND i.status='committed' AND (c.field_name='event' OR c.field_name='evidence' OR c.field_name LIKE 'position:%') LIMIT 1",
                (event_id, *import_ids)).fetchone()
            manual_position_support = connection.execute(
                "SELECT 1 FROM import_contributions WHERE event_id=? AND source_kind='manual' AND (field_name='event' OR field_name LIKE 'position:%') LIMIT 1",
                (event_id,)).fetchone()
            if not manual_position_support:
                manual_position_support = connection.execute(
                    "SELECT 1 FROM cash_flow_classifications WHERE event_id=? AND source_kind='manual' LIMIT 1", (event_id,)
                ).fetchone()
            if not other_position_support and not manual_position_support:
                remove_position_ids.update(row[0] for row in connection.execute("SELECT position_id FROM positions WHERE event_id=?", (event_id,)))

        # Nur instrumenteigenständige Herkunftsbeiträge markieren. Die tatsächliche Löschfreigabe
        # prüft beim Ausführen zusätzlich Revision und jede Fremdreferenz unter BEGIN IMMEDIATE.
        instruments = {row["instrument_id"] for row in contributions if row["target_type"] == "instrument" and row["instrument_id"]}
        if remove_position_ids:
            position_marks = ",".join("?" for _ in remove_position_ids)
            instruments.update(row[0] for row in connection.execute(
                f"SELECT DISTINCT instrument_id FROM positions WHERE position_id IN ({position_marks}) AND instrument_id IS NOT NULL", tuple(sorted(remove_position_ids))))
        instruments = tuple(sorted(instruments))
        removable_instruments = []
        for instrument_id in instruments:
            origin = connection.execute(
                "SELECT 1 FROM import_contributions WHERE instrument_id=? AND target_type='instrument' AND action='create' LIMIT 1",
                (instrument_id,)).fetchone()
            if not origin:
                continue
            remaining_origin = connection.execute(
                f"SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id WHERE c.instrument_id=? AND c.target_type='instrument' AND c.action='create' AND c.import_id NOT IN ({marks}) AND i.status='committed' LIMIT 1",
                (instrument_id, *import_ids)).fetchone()
            if remove_position_ids:
                position_marks = ",".join("?" for _ in remove_position_ids)
                used = connection.execute(f"SELECT 1 FROM positions WHERE instrument_id=? AND position_id NOT IN ({position_marks}) LIMIT 1", (instrument_id,*sorted(remove_position_ids))).fetchone()
            else:
                used = connection.execute("SELECT 1 FROM positions WHERE instrument_id=? LIMIT 1", (instrument_id,)).fetchone()
            if remove_position_ids:
                position_marks = ",".join("?" for _ in remove_position_ids)
                lot = connection.execute(
                    f"SELECT 1 FROM acquisition_lots WHERE instrument_id=? "
                    f"AND (origin_position_id IS NULL OR origin_position_id NOT IN ({position_marks})) LIMIT 1",
                    (instrument_id, *sorted(remove_position_ids)),
                ).fetchone()
            else:
                lot = connection.execute("SELECT 1 FROM acquisition_lots WHERE instrument_id=? LIMIT 1", (instrument_id,)).fetchone()
            metadata = connection.execute("SELECT revision FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone()
            if not (remaining_origin or used or lot) and metadata and metadata[0] == 1:
                removable_instruments.append(instrument_id)
            elif used:
                # An event position sourced by one of the selected imports disappears only when
                # its event is deletable. Re-evaluate this case after event decisions below.
                if not any(event_id in removable_events for event_id in events):
                    continue

        link_ids = tuple(sorted({f"{row['event_id']}:{row['document_id']}" for row in contributions if row["event_id"] and row["document_id"]}))
        impacts = {}
        if remove_position_ids:
            position_marks = ",".join("?" for _ in remove_position_ids)
            for row in connection.execute(
                f"SELECT p.event_id,p.account_id,p.currency,p.instrument_id,p.amount_decimal,p.quantity_decimal "
                f"FROM positions p WHERE p.position_id IN ({position_marks})", tuple(sorted(remove_position_ids))):
                asset = f"CURRENCY:{row['currency']}" if row["currency"] else f"INSTRUMENT:{row['instrument_id']}"
                value = row["amount_decimal"] if row["currency"] else row["quantity_decimal"]
                key = (row["account_id"], asset)
                impacts.setdefault(key, []).append(value)
        # Parserauftrag 4.42: mit entfernte Überträge aus Belegpaaren in Sperrgründen und Bestandswirkung zeigen.
        from portman_v10.infrastructure.transfer_legs import rollback_transfer_impact
        transfer_dependencies, transfer_impacts = rollback_transfer_impact(connection, import_ids, removable_events)
        dependencies.extend(transfer_dependencies)
        for account, asset, value in transfer_impacts:
            impacts.setdefault((account, asset), []).append(value)
        # Parserauftrag 4.54: aus Belegen gebuchte Kapitalmaßnahmen werden mit entfernt.
        from portman_v10.infrastructure.document_actions import rollback_action_impact
        action_dependencies, action_impacts = rollback_action_impact(connection, import_ids, removable_events)
        dependencies.extend(action_dependencies)
        for account, asset, value in action_impacts:
            impacts.setdefault((account, asset), []).append(value)
        # Prüfbefund P1: ergänzte Tranchenwerte, die Verkauf, Übertrag oder Kapitalmaßnahme schon übernommen haben.
        dependencies.extend(SQLiteStore._lot_cost_rollback_blockers(connection, contributions))
        from portman_v10.domain.values import sum_decimal_text
        balance_impacts = tuple(f"{account}|{asset}|{sum_decimal_text(values)}" for (account, asset), values in sorted(impacts.items()))
        return {"events": events, "removable_events": tuple(sorted(removable_events)), "dependencies": tuple(sorted(set(dependencies))),
                "retained_reasons": tuple(sorted(set(retained_reasons))),
                "cost_basis_changes": SQLiteStore._lot_cost_rollback_effects(connection, contributions),
                "remove_position_ids": tuple(sorted(remove_position_ids)),
                "contributions": tuple(row["contribution_id"] for row in contributions),
                "contribution_details": tuple({"contribution_id": row["contribution_id"], "import_id": row["import_id"],
                                                "event_id": row["event_id"], "document_id": row["document_id"],
                                                "target_type": row["target_type"], "field_name": row["field_name"],
                                                "action": row["action"], "value_text": row["value_text"]} for row in contributions),
                "document_links": link_ids, "instruments": instruments,
                "balance_impacts": balance_impacts, "removable_instruments": tuple(sorted(removable_instruments))}

    def execute_rollback(self, command):
        """Nimmt selektierte Importbeiträge samt Index atomar zurück; request_id ist dauerhaft."""
        from portman_v10.application.contracts import ApplicationError, ErrorCode, RollbackReport

        request_text = json.dumps({"plan_id": command.plan_id, "expected_revision": command.expected_revision}, sort_keys=True, separators=(",", ":"))
        input_hash = sha256(request_text.encode()).hexdigest()
        try:
            with self.transaction() as connection:
                old = connection.execute("SELECT command_type,input_hash,result_text FROM operations WHERE request_id=?", (command.request_id,)).fetchone()
                if old:
                    if old["command_type"] != "rollback_imports" or old["input_hash"] != input_hash:
                        raise ApplicationError(ErrorCode.REQUEST_ID_REUSED, "request_id wurde bereits für eine andere Eingabe verwendet")
                    data = json.loads(old["result_text"])
                    return RollbackReport(tuple(data["removed_import_ids"]), tuple(data["retained_event_ids"]), data["data_revision"], True,
                                          tuple(data.get("removed_event_ids", ())), tuple(data.get("removed_instrument_ids", ())),
                                          tuple(data.get("removed_position_ids", ())))
                plan = connection.execute("SELECT data_revision,import_ids_json FROM rollback_plans WHERE plan_id=?", (command.plan_id,)).fetchone()
                current = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
                if plan is None or plan["data_revision"] != command.expected_revision or current != command.expected_revision:
                    raise ApplicationError(ErrorCode.STALE_REVISION, "Rücknahmeplan ist veraltet; bitte neu vorschauen")
                import_ids = tuple(json.loads(plan["import_ids_json"]))
                details = self._rollback_impact(connection, import_ids)
                if details["dependencies"]:
                    raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT, "; ".join(details["dependencies"]))
                selected_events = set(details["events"])
                connection.execute(
                    f"DELETE FROM dividend_reversal_links WHERE import_id IN ({','.join('?' for _ in import_ids)})",
                    import_ids,
                )
                connection.execute(
                    f"DELETE FROM event_instrument_attributions WHERE import_id IN ({','.join('?' for _ in import_ids)})",
                    import_ids,
                )
                self._release_instrument_wkns(connection, import_ids)
                connection.execute(
                    f"DELETE FROM instrument_tax_notices WHERE import_id IN ({','.join('?' for _ in import_ids)})",
                    import_ids,
                )
                contribution_rows = connection.execute(
                    f"SELECT * FROM import_contributions WHERE import_id IN ({','.join('?' for _ in import_ids)}) ORDER BY contribution_id", import_ids).fetchall()
                removed_events = set(details["removable_events"])
                # Felder werden unabhängig von der Lebensdauer des Vorgangs zurückgenommen.
                # Frühere Herkunftsmarken bleiben relevant, wenn ein späterer Beleg dasselbe
                # Feld getragen hat und anschließend seinerseits zurückgenommen wird.
                affected_fields = {(row["event_id"], row["field_name"]) for row in contribution_rows if row["event_id"]}
                placeholders = ",".join("?" for _ in import_ids)
                for event_id, field in affected_fields:
                    if field == 'online_pdf_priority':
                        from .online_precedence import restore
                        for contribution in contribution_rows:
                            if contribution['event_id']==event_id and contribution['field_name']==field:
                                restore(connection,contribution,import_ids)
                        continue
                    if field.startswith("lot_cost:"):
                        self._restore_completed_lot(connection, field, [
                            row for row in contribution_rows if row["event_id"] == event_id and row["field_name"] == field])
                        continue
                    remaining = connection.execute(
                        f"SELECT 1 FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id "
                        f"WHERE c.event_id=? AND c.field_name=? AND (c.import_id IS NULL OR (c.import_id NOT IN ({placeholders}) AND i.status='committed')) LIMIT 1",
                        (event_id, field, *import_ids)).fetchone()
                    if remaining:
                        if field in {"counterparty", "purpose"}:
                            evidence_rows = connection.execute(
                                f"SELECT c.source_evidence_ids_json FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id "
                                f"WHERE c.event_id=? AND c.field_name=? AND (c.import_id IS NULL OR (c.import_id NOT IN ({placeholders}) AND i.status='committed'))",
                                (event_id, field, *import_ids),
                            ).fetchall()
                            active_evidence = tuple(sorted({evidence_id for item in evidence_rows
                                                            for evidence_id in json.loads(item[0] or "[]")}))
                            connection.execute(f"UPDATE events SET {field}_evidence_ids_json=?,revision=revision+1 WHERE event_id=?",
                                               (json.dumps(active_evidence), event_id))
                        continue
                    origins = connection.execute(
                        "SELECT * FROM import_contributions WHERE event_id=? AND field_name=? AND action IN ('create','set') AND value_text IS NOT NULL ORDER BY created_at DESC, contribution_id DESC",
                        (event_id, field)).fetchall()
                    if not origins:
                        continue
                    origin = origins[0]
                    if field in {"original_text", "bank_reference", "kind"}:
                        current_row = connection.execute(f"SELECT {field} FROM events WHERE event_id=?", (event_id,)).fetchone()
                        if current_row and current_row[0] == origin["value_text"]:
                            if field == "bank_reference":
                                connection.execute("UPDATE events SET bank_reference=?,reference_context=NULL,revision=revision+1 WHERE event_id=?", (origin["previous_value_text"], event_id))
                            elif field == "original_text":
                                connection.execute("UPDATE events SET original_text=?,revision=revision+1 WHERE event_id=?", (origin["previous_value_text"], event_id))
                            else:
                                connection.execute("UPDATE events SET kind=?,revision=revision+1 WHERE event_id=?", (origin["previous_value_text"], event_id))
                    elif field == "value_date":
                        # Nachprüfung N4: Valuta der Ertragsabrechnung geht mit dem Beleg.
                        connection.execute("UPDATE events SET value_date=?,revision=revision+1 WHERE event_id=? AND value_date IS ?",
                                           (origin["previous_value_text"], event_id, origin["value_text"]))
                    elif field in {"counterparty", "purpose"}:
                        current_row = connection.execute(f"SELECT {field} FROM events WHERE event_id=?", (event_id,)).fetchone()
                        if current_row and current_row[0] == origin["value_text"]:
                            key_reset = ",counterparty_key=NULL" if field == "counterparty" else ""
                            connection.execute(f"UPDATE events SET {field}=NULL,{field}_evidence_ids_json='[]'{key_reset},revision=revision+1 WHERE event_id=?", (event_id,))
                    elif field.startswith("component:"):
                        component_id = field.split(":", 1)[1]
                        component = connection.execute("SELECT amount_decimal,currency FROM event_components WHERE component_id=?", (component_id,)).fetchone()
                        value_text = f"{component['amount_decimal']}|{component['currency']}" if component else None
                        if component and value_text == origin["value_text"]:
                            connection.execute("DELETE FROM event_components WHERE component_id=?", (component_id,))
                    elif field.startswith("cash_booking:"):
                        if self._restore_cash_booking(connection, field, origin):
                            # Nachprüfung N5: Betrag/Tag des Vorgangs geändert, daher neue Vorgangsrevision.
                            connection.execute("UPDATE events SET revision=revision+1 WHERE event_id=?", (event_id,))

                # Entferne Beleglinks nur, wenn keine verbleibende Importquelle diesen Link trägt.
                for row in contribution_rows:
                    if row["event_id"] and row["document_id"]:
                        other = connection.execute(
                            "SELECT 1 FROM import_contributions WHERE event_id=? AND document_id=? AND (import_id IS NULL OR import_id NOT IN (" + ",".join("?" for _ in import_ids) + ")) LIMIT 1",
                            (row["event_id"], row["document_id"], *import_ids)).fetchone()
                        if not other:
                            connection.execute("DELETE FROM event_documents WHERE event_id=? AND document_id=?", (row["event_id"], row["document_id"]))
                # Import, der ein gemeinsames Ereignis angelegt hat, bleibt als inaktive
                # Herkunftsmarke erhalten, bis auch die letzte aktive Quelle zurückgenommen ist.
                retained_creation_ids = tuple(event_id for event_id in selected_events - removed_events)
                retained_instrument_origins = tuple(instrument_id for instrument_id in details["instruments"] if instrument_id not in details["removable_instruments"])
                keep_clauses, keep_params = [], []
                if retained_creation_ids:
                    keep_clauses.append("(target_type='event' AND field_name='event' AND action='create' AND event_id IN (" + ",".join("?" for _ in retained_creation_ids) + "))")
                    keep_params.extend(retained_creation_ids)
                if retained_instrument_origins:
                    keep_clauses.append("(target_type='instrument' AND action='create' AND instrument_id IN (" + ",".join("?" for _ in retained_instrument_origins) + "))")
                    keep_params.extend(retained_instrument_origins)
                # Unveränderte Ursprungswerte bleiben als Provenienz erhalten, solange
                # eine verbleibende aktive Quelle dasselbe Feld noch trägt.
                retained_fields = []
                for event_id, field in affected_fields:
                    if field == 'online_pdf_priority':
                        from .online_precedence import restore
                        for contribution in contribution_rows:
                            if contribution['event_id']==event_id and contribution['field_name']==field:
                                restore(connection,contribution,import_ids)
                        continue
                    has_active = connection.execute(
                        f"SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id "
                        f"WHERE c.event_id=? AND c.field_name=? AND i.status='committed' AND c.import_id NOT IN ({placeholders}) LIMIT 1",
                        (event_id, field, *import_ids)).fetchone()
                    if has_active:
                        retained_fields.append((event_id, field))
                if retained_fields:
                    for event_id, field in retained_fields:
                        keep_clauses.append("(event_id=? AND field_name=? AND action IN ('create','set'))")
                        keep_params.extend((event_id, field))
                if keep_clauses:
                    connection.execute(f"DELETE FROM import_contributions WHERE import_id IN ({','.join('?' for _ in import_ids)}) AND NOT ({' OR '.join(keep_clauses)})", (*import_ids,*keep_params))
                else:
                    connection.execute(f"DELETE FROM import_contributions WHERE import_id IN ({','.join('?' for _ in import_ids)})", import_ids)

                # Nur Events ohne verbleibende Evidenz löschen. SQLite-FKs und explizite
                # Abhängigkeitsprüfung verhindern das Entfernen manueller/gekoppelter Daten.
                if details["removable_events"]:
                    removable_marks = ",".join("?" for _ in details["removable_events"])
                    # Allokationen eines gemeinsam zurückgenommenen Transfers lösen sich vor
                    # den Positionen; Herkunftslots werden danach durch den FK mit entfernt.
                    connection.execute(f"DELETE FROM lot_allocations WHERE event_id IN ({removable_marks})", details["removable_events"])
                connection.execute(
                    f"DELETE FROM cash_flow_classifications WHERE source_kind='import' AND import_id IN ({','.join('?' for _ in import_ids)})",
                    import_ids,
                )
                connection.execute(
                    f"DELETE FROM event_category_assignments WHERE source_kind='rule' AND import_id IN ({','.join('?' for _ in import_ids)})",
                    import_ids,
                )
                # V10-126: Belegeinträge der zurückgenommenen Importe entfallen vor den Buchungen; Einträge anderer
                # Importe, die auf eine entfallende Buchung zeigen, werden wieder offen (FK assigned_event_id).
                connection.execute(f"DELETE FROM document_assignments WHERE import_id IN ({','.join('?' for _ in import_ids)})", import_ids)
                if removed_events:
                    connection.execute(
                        f"UPDATE document_assignments SET status='open',assigned_by=NULL,assigned_event_id=NULL,revision=revision+1 "
                        f"WHERE assigned_event_id IN ({','.join('?' for _ in removed_events)})", tuple(sorted(removed_events)))
                for position_id in details["remove_position_ids"]:
                    connection.execute("DELETE FROM positions WHERE position_id=?", (position_id,))
                for event_id in sorted(removed_events):
                    remaining = connection.execute("SELECT 1 FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id WHERE c.event_id=? AND (c.source_kind='manual' OR i.status='committed') UNION ALL SELECT 1 FROM cash_flow_classifications WHERE event_id=? AND source_kind='manual' UNION ALL SELECT 1 FROM event_category_assignments WHERE event_id=? AND source_kind='manual' LIMIT 1", (event_id, event_id, event_id)).fetchone()
                    if remaining:
                        continue
                    action_sources = connection.execute(
                        "SELECT lot_id,original_cost_decimal,cost_currency,original_fee_decimal,original_fee_currency "
                        "FROM corporate_action_lot_sources WHERE event_id=?", (event_id,)).fetchall()
                    for action_source in action_sources:
                        connection.execute(
                            "UPDATE acquisition_lots SET original_cost_decimal=?,cost_currency=?,fee_decimal=?,fee_currency=? WHERE lot_id=?",
                            (action_source["original_cost_decimal"], action_source["cost_currency"],
                             action_source["original_fee_decimal"], action_source["original_fee_currency"], action_source["lot_id"]))
                    connection.execute("DELETE FROM corporate_action_resets WHERE event_id=?", (event_id,))
                    connection.execute("DELETE FROM corporate_action_lot_sources WHERE event_id=?", (event_id,))
                    connection.execute("DELETE FROM import_contributions WHERE event_id=?", (event_id,))
                    connection.execute("DELETE FROM event_documents WHERE event_id=?", (event_id,))
                    connection.execute("DELETE FROM event_components WHERE event_id=?", (event_id,))
                    connection.execute("DELETE FROM positions WHERE event_id=?", (event_id,))
                    connection.execute("DELETE FROM events WHERE event_id=?", (event_id,))

                connection.execute(f"DELETE FROM depot_report_snapshot_sources WHERE import_id IN ({','.join('?' for _ in import_ids)})", import_ids)
                connection.execute("DELETE FROM depot_report_snapshots WHERE NOT EXISTS (SELECT 1 FROM depot_report_snapshot_sources s WHERE s.report_id=depot_report_snapshots.report_id)")

                section_keys = {(row["account_id"], row["currency"]) for row in connection.execute(
                    f"SELECT DISTINCT account_id,currency FROM report_section_balances WHERE import_id IN ({','.join('?' for _ in import_ids)})",
                    import_ids)}
                connection.execute(f"DELETE FROM report_section_balances WHERE import_id IN ({','.join('?' for _ in import_ids)})", import_ids)
                section_keys |= {(row["account_id"], row["currency"]) for row in connection.execute(
                    "SELECT p.account_id,p.currency FROM opening_entries o JOIN positions p ON p.position_id=o.position_id "
                    f"WHERE o.source_kind='report' AND o.import_id IN ({','.join('?' for _ in import_ids)})", import_ids)}
                self._refresh_report_openings(connection, section_keys, datetime.now().astimezone().isoformat())

                # Alte Instrumentindexzeilen werden gemeinsam mit der Neuberechnung entfernt.
                connection.execute("DELETE FROM balance_index")
                removed_instruments = []
                for instrument_id in details["removable_instruments"]:
                    # Prüft Herkunft und Nutzungen in der gesperrten Transaktion erneut.
                    used = connection.execute("SELECT 1 FROM positions WHERE instrument_id=? UNION ALL SELECT 1 FROM acquisition_lots WHERE instrument_id=? LIMIT 1", (instrument_id, instrument_id)).fetchone()
                    instrument = connection.execute("SELECT revision FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone()
                    if used or not instrument or instrument[0] != 1:
                        continue
                    connection.execute("DELETE FROM instrument_identifiers WHERE instrument_id=?", (instrument_id,))
                    connection.execute("DELETE FROM import_contributions WHERE instrument_id=?", (instrument_id,))
                    connection.execute("DELETE FROM instruments WHERE instrument_id=?", (instrument_id,))
                    removed_instruments.append(instrument_id)

                connection.execute(f"DELETE FROM tax_consumption_sources WHERE import_id IN ({','.join('?' for _ in import_ids)})", import_ids)
                connection.execute(f"DELETE FROM tax_year_states WHERE import_id IN ({','.join('?' for _ in import_ids)})", import_ids)
                connection.execute("DELETE FROM tax_consumption_statements WHERE NOT EXISTS (SELECT 1 FROM tax_consumption_sources s WHERE s.statement_id=tax_consumption_statements.statement_id)")
                connection.execute(f"DELETE FROM document_assignments WHERE import_id IN ({','.join('?' for _ in import_ids)})", import_ids)
                connection.execute(f"UPDATE imports SET status='rolled_back' WHERE import_id IN ({','.join('?' for _ in import_ids)})", import_ids)
                connection.execute(
                    f"UPDATE event_completeness_items SET resolved_by_import_id=NULL WHERE resolved_by_import_id IN ({','.join('?' for _ in import_ids)})",
                    import_ids,
                )
                connection.execute(
                    f"DELETE FROM event_completeness_items WHERE source_import_id IN ({','.join('?' for _ in import_ids)})",
                    import_ids,
                )
                for event_id in selected_events - set(removed_events):
                    self._refresh_event_completeness(connection, event_id)
                # V10-208: Buchungsarten zurückgenommener Importe entfernen, damit ein späterer Import sie neu setzen kann.
                # Prüfbefund B1 (30. November 2026): vor dem Neuaufbau, damit ein verbleibender Vorgang nicht weiter als
                # Kauf ohne Stückzahl gilt.
                connection.execute(f"DELETE FROM position_cash_types WHERE import_id IN ({','.join('?' for _ in import_ids)})",
                                   import_ids)
                revision = self._bump_metadata_revision(connection, refresh_index_revision=False)
                self._record_import_change_feed(connection, import_ids, revision)
                self._rebuild_balance_index(connection, revision)
                # Parserauftrag 4.42: aus Belegpaaren erzeugte Überträge mit zurücknehmen – geprüft gegen den neu
                # aufgebauten Index (ohne die Wirkung der zurückgenommenen Importe), danach betroffene Reihen fortschreiben.
                from portman_v10.infrastructure.transfer_legs import release_import_legs
                transfer_touched = release_import_legs(connection, self, import_ids)
                # Parserauftrag 4.54: aus Belegen dieser Importe gebuchte Kapitalmaßnahmen entfernen.
                from portman_v10.infrastructure.document_actions import release_import_actions
                transfer_touched |= release_import_actions(connection, import_ids)
                if transfer_touched:
                    self._refresh_balance_index_assets(connection, transfer_touched, revision)
                retained = tuple(sorted(selected_events - set(removed_events)))
                report = RollbackReport(import_ids, retained, revision, False, tuple(sorted(removed_events)),
                                        tuple(removed_instruments), details["remove_position_ids"])
                result = json.dumps({"removed_import_ids": report.removed_import_ids, "retained_event_ids": report.retained_event_ids,
                                     "data_revision": revision, "removed_event_ids": report.removed_event_ids,
                                     "removed_instrument_ids": report.removed_instrument_ids,
                                     "removed_position_ids": report.removed_position_ids}, sort_keys=True)
                connection.execute("INSERT INTO operations(request_id,command_type,input_hash,result_text,completed_at) VALUES(?,'rollback_imports',?,?,?)",
                                   (command.request_id, input_hash, result, datetime.now().astimezone().isoformat()))
                connection.execute("DELETE FROM rollback_plans WHERE plan_id=?", (command.plan_id,))
                return report
        except ApplicationError:
            raise
        except Exception as error:
            raise ApplicationError(ErrorCode.STORAGE_ERROR, "Rücknahme wurde vollständig zurückgerollt") from error

    def orphaned_rollback_imports(self) -> tuple[str, ...]:
        """Zurückgenommene Importe mit verbliebenen Buchungen, die inzwischen keine aktive Quelle mehr haben.

        Entsteht, wenn eine Buchung bei der Rücknahme ihres anlegenden Imports wegen eines anderen Belegs blieb und dieser
        andere Import später ebenfalls zurückgenommen wurde. Gleiche Abhängigkeitsprüfung wie jede Rücknahme."""
        connection = self.connect()
        try:
            candidates = [row[0] for row in connection.execute(
                "SELECT DISTINCT c.import_id FROM import_contributions c JOIN imports i ON i.import_id=c.import_id "
                "WHERE i.status='rolled_back' AND c.target_type='event' AND c.action='create' ORDER BY c.import_id")]
            result = []
            for import_id in candidates:
                details = self._rollback_impact(connection, (import_id,))
                if details["removable_events"] and not details["dependencies"]:
                    result.append(import_id)
            return tuple(result)
        finally:
            connection.close()

    def repair_stale_balance_index(self) -> bool:
        """Baut einen Bestandsindex auf alter Datenrevision neu auf; True, wenn repariert wurde.

        Ein solcher Index entstand bis 12. November 2026 durch Schreibvorgänge ohne Bestandsänderung
        (z. B. Importe löschen) und sperrte Übersicht, Depotstände und Finanzreport-Vorschau.
        """
        probe = self.connect()
        try:
            if not probe.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='balance_index'").fetchone():
                return False
            revision = probe.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if not probe.execute("SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (revision,)).fetchone():
                return False
        finally:
            probe.close()
        with self.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if not connection.execute("SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (revision,)).fetchone():
                return False
            self._rebuild_balance_index(connection, revision)
            return True

    def rebuild_derived_balances(self, expected_data_revision: int) -> DerivedBalancesRebuildReport:
        """Rechnet Bestandsindex und Reportabgleich aus gespeicherten Buchungen/Reports neu, ohne Fachrevision oder Buchungen zu ändern."""
        from portman_v10.application.contracts import ApplicationError, ErrorCode

        def capture(connection, sql, key_columns, value_columns):
            return {tuple(row[index] for index in key_columns): tuple(row[index] for index in value_columns)
                    for row in connection.execute(sql)}

        with self.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if revision != expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Daten haben sich geändert; bitte Bestandsabgleich neu laden")
            before_index = capture(connection,
                "SELECT account_id,asset_key,as_of,value_decimal,value_rational,completeness,data_revision FROM balance_index",
                (0, 1, 2), (3, 4, 5, 6))
            has_reconciliations = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='depot_report_reconciliations'").fetchone()
            before_reports = capture(connection,
                "SELECT report_id,instrument_id,expected_quantity_decimal,data_revision FROM depot_report_reconciliations",
                (0, 1), (2, 3)) if has_reconciliations else {}
            tax_state_rows = connection.execute("SELECT count(*) FROM tax_year_states").fetchone()[0]

            # Beide Tabellen sind abgeleitete Werte. Die Quellbuchungen, Reports, Steuerstände und data_revision bleiben stehen.
            self._rebuild_balance_index(connection, revision)

            after_index = capture(connection,
                "SELECT account_id,asset_key,as_of,value_decimal,value_rational,completeness,data_revision FROM balance_index",
                (0, 1, 2), (3, 4, 5, 6))
            after_reports = capture(connection,
                "SELECT report_id,instrument_id,expected_quantity_decimal,data_revision FROM depot_report_reconciliations",
                (0, 1), (2, 3)) if has_reconciliations else {}
            if connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0] != revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Fachrevision änderte sich während des Neuaufbaus")
            changed_index = sum(before_index.get(key) != after_index.get(key) for key in before_index.keys() | after_index.keys())
            changed_reports = sum(before_reports.get(key) != after_reports.get(key) for key in before_reports.keys() | after_reports.keys())
            return DerivedBalancesRebuildReport(revision, len(after_index), changed_index, len(after_reports), changed_reports,
                                                tax_state_rows)

    @staticmethod
    def _rebuild_balance_index(connection, revision):
        """Rekonstruiert alle betroffenen Reihen aus den verbleibenden Positionen in derselben Transaktion."""
        touched = connection.execute(
            "SELECT DISTINCT account_id,currency,instrument_id FROM positions "
            "UNION SELECT DISTINCT p.account_id,p.currency,p.instrument_id FROM opening_entries o JOIN positions p ON p.position_id=o.position_id "
            "UNION SELECT DISTINCT s.depot_account_id,NULL,p.instrument_id FROM depot_report_snapshots s JOIN depot_report_positions p ON p.report_id=s.report_id "
            "UNION SELECT DISTINCT account_id,currency,instrument_id FROM balance_index").fetchall()
        connection.execute("DELETE FROM balance_index")
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='depot_report_reconciliations'").fetchone():
            connection.execute("DELETE FROM depot_report_reconciliations")
        keys = {(row["account_id"], f"CURRENCY:{row['currency']}" if row["currency"] else f"INSTRUMENT:{row['instrument_id']}",
                 row["currency"], row["instrument_id"]) for row in touched}
        SQLiteStore._refresh_balance_index_assets(connection, keys, revision)

    def _resolve_import_instruments(self, connection, item, import_id, now):
        """Resolve or create quantity instruments inside the enclosing commit transaction."""
        from portman_v10.application.contracts import ApplicationError, ErrorCode

        quantity_movements = [movement for movement in item.movements if movement.movement_type == "quantity"]
        if not quantity_movements:
            return item, ()
        references = dict(item.references)
        isin = references.get("security_isin")
        wkn = references.get("security_wkn")
        name = references.get("security_name")
        if (item.plugin_id, item.handler_id, item.kind) not in {
                ("user.comdirect-ertraege", "wertpapierkauf", "BUY"),
                ("user.comdirect-ertraege", "wertpapierverkauf", "SELL"),
                ("user.comdirect-ertraege", "einloesung", "REDEMPTION"),
                ("baader.pdf", "depotuebertrag", "TRANSFER_IN"),  # V10-143: ISIN aus dem Übertragsbeleg
                # 4.61: Baader-Abrechnung mit Total 0,00 als reine Stückbuchung (nur dieser Weg nimmt sie an).
                ("baader.pdf", "wertpapierabrechnung", "BUY"), ("baader.pdf", "wertpapierabrechnung", "SELL"),
                # 4.53: Bezugsrechte; die Ausbuchung legt nichts an (Adapter bietet dafür keine Neuanlage an).
                ("user.ing-wertpapiere", "bestandsveraenderung", "RIGHTS_ALLOCATION"),
                ("user.ing-wertpapiere", "bestandsveraenderung", "RIGHTS_EXPIRY"),
                # V10-170: FNZ-VL-Depot – ISIN aus der Wertpapierzeile der Umsatzabrechnung.
                ("fnz.finvesto", "umsatzabrechnung", "BUY"), ("fnz.finvesto", "umsatzabrechnung", "SELL"),
                ("fnz.finvesto", "umsatzabrechnung", "DIVIDEND"),
                ("fnz.finvesto", "depotauszug", "BUY"), ("fnz.finvesto", "depotauszug", "SELL"),
                ("fnz.finvesto", "depotauszug", "DIVIDEND"),
                # V10-140: Deka-Wiederanlage – Fonds per ISIN (in der Regel schon über die Bestandsstände angelegt).
                ("user.deka-quartalsbericht", "quartalsbericht", "DIVIDEND"),
                ("user.deka-quartalsbericht", "ertragsabrechnung", "DIVIDEND"),
        }:
            raise ApplicationError(ErrorCode.UNSUPPORTED_DOCUMENT, "Automatische Instrumentanlage ist für diesen Parser-/Vorgangstyp nicht freigegeben")
        if (item.plugin_id, item.handler_id) == ("baader.pdf", "wertpapierabrechnung") and not _is_zero_total_trade(item):
            # Prüfbefund M1: sonst nur als Zweitbeleg der Kontobuchung (dort ist das Instrument bereits aufgelöst).
            raise ApplicationError(ErrorCode.UNSUPPORTED_DOCUMENT, "Baader-Abrechnung ohne Total 0,00 nur als Zweitbeleg der Kontobuchung")
        if not isin and not wkn:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Wertpapierbewegung benötigt eine belegte ISIN oder WKN")
        if isin and not _valid_isin(isin):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Belegte ISIN ist ungültig; Instrument wird nicht angelegt")
        if wkn and not re.fullmatch(r"[A-Z0-9]{6}", wkn):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Belegte WKN ist ungültig; Instrument wird nicht angelegt")

        def matches(identifier_type, value):
            if not value:
                return ()
            return tuple(row[0] for row in connection.execute(
                "SELECT DISTINCT instrument_id FROM instrument_identifiers "
                "WHERE provider='instrument' AND lower(identifier_type)=lower(?) AND lower(context)='standard' AND value=? ORDER BY instrument_id",
                (identifier_type, value)))

        isin_matches = matches("ISIN", isin)
        wkn_matches = matches("WKN", wkn)
        if len(isin_matches) > 1 or len(wkn_matches) > 1:
            raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Mehrdeutige Instrumentzuordnung für die belegte ISIN/WKN")
        if isin and not isin_matches and wkn_matches:
            raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Belegte ISIN und WKN verweisen auf unterschiedliche Instrumente")
        instrument_id = isin_matches[0] if isin_matches else wkn_matches[0] if not isin and wkn_matches else None
        if isin_matches and wkn_matches and isin_matches[0] != wkn_matches[0]:
            raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Belegte ISIN und WKN verweisen auf unterschiedliche Instrumente")
        created = []
        if instrument_id:
            if item.instrument_resolution == "will_create" and isin_matches:
                # Eine andere Übernahme kann die ISIN seit der Vorschau angelegt haben.
                pass
            row = connection.execute("SELECT name FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Instrumentkennung verweist auf einen fehlenden Stammsatz")
            stored_wkn = connection.execute(
                "SELECT value FROM instrument_identifiers WHERE instrument_id=? AND provider='instrument' AND lower(identifier_type)='wkn' AND lower(context)='standard' ORDER BY value",
                (instrument_id,)).fetchall()
            if wkn and stored_wkn and (len(stored_wkn) != 1 or stored_wkn[0][0] != wkn):
                raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Belegte ISIN/WKN widerspricht der vorhandenen Instrumentkennung")
        else:
            if not isin and not wkn:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Neue Instrumente benötigen eine belegte ISIN oder WKN")
            if item.instrument_resolution != "will_create":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Instrumentanlage wurde in der Vorschau nicht freigegeben")
            display_name = name.strip() if name and name.strip() else f"Instrument {isin or wkn}"
            instrument_id = uuid4().hex
            connection.execute("INSERT INTO instruments(instrument_id,name,asset_type,revision,review_status,created_by_import_id) VALUES(?,?,?,1,'auto_created',?)",
                               (instrument_id, display_name, "security", import_id))
            identifiers = [("ISIN", isin)] if isin else []
            if wkn:
                identifiers.append(("WKN", wkn))
            connection.executemany(
                "INSERT INTO instrument_identifiers(identifier_id,instrument_id,provider,identifier_type,context,value) VALUES(?,?,'instrument',?,'standard',?)",
                ((uuid4().hex, instrument_id, identifier_type, value) for identifier_type, value in identifiers))
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,instrument_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','instrument','instrument','create',?,?)",
                (uuid4().hex, import_id, instrument_id, item.document_id,
                 json.dumps({"name": display_name, "asset_type": "security", "isin": isin, "wkn": wkn}, ensure_ascii=False), now))
            created.append(instrument_id)

        movements = tuple(replace(movement, instrument_id=instrument_id) if movement.movement_type == "quantity" else movement
                          for movement in item.movements)
        resolved = replace(item, movements=movements, instrument_ids=(instrument_id,), instrument_resolution="existing")
        return resolved, tuple(created)

    def _resolve_import_security_reference(self, connection, item, import_id, now):
        """Legt ein belegtes Wertpapier ohne Stückbewegung (z. B. Dividende) revidierbar an."""
        references = dict(item.references)
        isin, wkn, name = references.get("security_isin"), references.get("security_wkn"), references.get("security_name")
        if isin and not _valid_isin(isin):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Belegte ISIN ist ungültig")
        if wkn and not re.fullmatch(r"[A-Z0-9]{6}", wkn):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Belegte WKN ist ungültig")
        identifiers = tuple((kind, value) for kind, value in (("ISIN", isin), ("WKN", wkn)) if value)
        if not identifiers:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Wertpapierbezug benötigt eine belegte ISIN oder WKN")
        found = {}
        for kind, value in identifiers:
            found[kind] = tuple(row[0] for row in connection.execute(
                "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE provider='instrument' AND lower(identifier_type)=lower(?) "
                "AND lower(context)='standard' AND value=? ORDER BY instrument_id", (kind, value)))
            if len(found[kind]) > 1:
                raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Mehrdeutige Instrumentzuordnung für belegte Kennung")
        matched_ids = {values[0] for values in found.values() if values}
        if len(matched_ids) > 1:
            raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Belegte ISIN und WKN verweisen auf unterschiedliche Instrumente")
        if matched_ids:
            return replace(item, instrument_ids=tuple(matched_ids), instrument_resolution="existing"), ()
        display_name = name.strip() if name and name.strip() else f"Instrument {isin or wkn}"
        instrument_id = uuid4().hex
        connection.execute("INSERT INTO instruments(instrument_id,name,asset_type,revision,review_status,created_by_import_id) VALUES(?,?, 'security',1,'auto_created',?)",
                           (instrument_id, display_name, import_id))
        connection.executemany(
            "INSERT INTO instrument_identifiers(identifier_id,instrument_id,provider,identifier_type,context,value) VALUES(?,?,'instrument',?,'standard',?)",
            ((uuid4().hex, instrument_id, kind, value) for kind, value in identifiers),
        )
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,instrument_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
            "VALUES(?,?,?,?,'import','instrument','instrument','create',?,?)",
            (uuid4().hex, import_id, instrument_id, item.document_id,
             json.dumps({"name": display_name, "asset_type": "security", "isin": isin, "wkn": wkn}, ensure_ascii=False), now),
        )
        return replace(item, instrument_ids=(instrument_id,), instrument_resolution="existing"), (instrument_id,)

    @staticmethod
    def _depot_booked_on(movement) -> str | None:
        """4.81: Depotbuchungstag einer Stückbewegung laut Beleg (Vorschau: booking_date der Stückbewegung)."""
        booked = getattr(movement, "booking_date", None)
        return booked.isoformat() if movement.movement_type == "quantity" and booked is not None else None

    def _insert_import_event(self, connection, item, event_id, import_id, now, reference, context, import_row, automatic_notice=None):
        dates = {date.meaning: date.value for date in item.dates}
        dates.update({"event_date": next((movement.date for movement in item.movements if movement.date), None)})
        booking_date = dates.get("event_date") or next((value for value in dates.values() if value), None)
        if booking_date is None:
            raise ValueError("Übernommener Vorgang benötigt ein belegtes Buchungsdatum")
        missing_codes = item.missing_codes
        if len(missing_codes) != len(item.missing_fields):
            # Alte Vorschauen speicherten keine codes bzw. deduplizierten sie;
            # nur dort bleibt die frühere Textkompatibilität als Rückfall.
            missing_codes = tuple("BANK_REFERENCE_MISSING" if value == BANK_REFERENCE_NOTICE else "UNKNOWN"
                                  for value in item.missing_fields)
        missing_items = tuple(zip(item.missing_fields, missing_codes))
        completeness = "incomplete" if any(code != "BANK_REFERENCE_MISSING" for _value, code in missing_items) else "complete"
        connection.execute("INSERT INTO events(event_id,kind,booking_date,trade_date,value_date,original_text,completeness,revision,bank_reference,reference_context,counterparty,counterparty_key,purpose,counterparty_evidence_ids_json,purpose_evidence_ids_json) VALUES(?,?,?,?,?,?,?,1,?,?,?,?,?,?,?)",
                           (event_id, item.kind, booking_date.isoformat(), self._date(dates.get("trade_date")), self._date(dates.get("value_date")), item.original_text, completeness, reference.strip() if reference else None, context,
                            item.counterparty, self._counterparty_key(item.counterparty), item.purpose, json.dumps(item.counterparty_evidence_ids), json.dumps(item.purpose_evidence_ids)))
        for value, code in missing_items:
            item_kind = "notice" if code == "BANK_REFERENCE_MISSING" else "reason"
            connection.execute(
                "INSERT OR IGNORE INTO event_completeness_items(item_id,event_id,item_text,item_kind,source_import_id) VALUES(?,?,?,?,?)",
                (uuid4().hex, event_id, value, item_kind, import_id),
            )
        self._persist_import_notices(connection, item, event_id, import_id, automatic_notice)
        for field, value in (("original_text", item.original_text), ("bank_reference", reference.strip() if reference else None),
                             ("counterparty", item.counterparty), ("purpose", item.purpose)):
            if value is not None:
                evidence_ids = getattr(item, f"{field}_evidence_ids", ()) if field in {"counterparty", "purpose"} else ()
                connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at,source_evidence_ids_json) VALUES(?,?,?,?,'import','event',?,'create',NULL,?,?,?)",
                                   (uuid4().hex, import_id, event_id, item.document_id, field, value, now, json.dumps(evidence_ids)))
        persisted_positions = []
        for movement in item.movements:
            if movement.account_id is None or movement.date is None or movement.amount is None:
                raise ValueError("Unvollständige Bewegung trotz Übernahmefreigabe")
            position_id = uuid4().hex
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date,depot_booked_on) VALUES (?,?,?,?,?,?,?,?,?)",
                               (position_id, event_id, movement.account_id, movement.currency if movement.movement_type == "cash" else None,
                                self._decimal(movement.amount) if movement.movement_type == "cash" else None,
                                movement.instrument_id if movement.movement_type == "quantity" else None,
                                self._decimal(movement.amount) if movement.movement_type == "quantity" else None, movement.date.isoformat(),
                                self._depot_booked_on(movement)))
            signature = {"account_id": movement.account_id, "currency": movement.currency if movement.movement_type == "cash" else None,
                         "amount": self._decimal(movement.amount) if movement.movement_type == "cash" else None,
                         "instrument_id": movement.instrument_id if movement.movement_type == "quantity" else None,
                         "quantity": self._decimal(movement.amount) if movement.movement_type == "quantity" else None,
                         "effective_date": movement.date.isoformat()}
            connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event',?,'create',?,?)",
                               (uuid4().hex, import_id, event_id, item.document_id, f"position:{position_id}", json.dumps(signature, sort_keys=True), now))
            persisted_positions.append((movement, position_id))
            if (item.plugin_id, item.handler_id, item.kind) in _SALE_LOT_KEYS and movement.movement_type == "quantity":
                cash = next((value for value in item.movements if value.movement_type == "cash" and value.account_id == movement.account_id and value.currency), None)
                if cash is None and (item.plugin_id, item.handler_id, item.kind) in _REFERENCE_CREDIT_SALE_KEYS:
                    credits = [value for value in item.movements if value.movement_type == "cash" and value.currency
                               and value.amount is not None and compare_decimal_text(value.amount.text, "0") > 0]
                    cash = credits[0] if len(credits) == 1 else None
                proceeds_text, proceeds_currency = (cash.amount.text, cash.currency) if cash else _zero_total_proceeds(item)
                if cash is None and (item.plugin_id, item.handler_id, item.kind) in _REFERENCE_CREDIT_SALE_KEYS:
                    proceeds_text, proceeds_currency = self._printed_sale_proceeds(item)
                self._allocate_sale_lots(connection, event_id, position_id, movement.account_id, movement.instrument_id,
                                         movement.amount.text, proceeds_text, proceeds_currency)
        if (item.plugin_id, item.handler_id, item.kind) in _PURCHASE_LOT_KEYS:
            quantities = [(movement, position_id) for movement, position_id in persisted_positions
                          if movement.movement_type == "quantity" and movement.instrument_id
                          and compare_decimal_text(movement.amount.text, "0") > 0]
            cash_positions = [movement for movement, _position_id in persisted_positions
                              if movement.movement_type == "cash" and movement.amount is not None
                              and compare_decimal_text(movement.amount.text, "0") < 0 and movement.currency]
            if len(quantities) == 1:
                # Prüfbefund N5: Ohne genau eine Belastung bleibt der Einstand unbekannt – die Tranche entsteht trotzdem,
                # damit spätere Verkäufe die gekauften Stücke FIFO verbrauchen.
                quantity, origin_position_id = quantities[0]
                cash = cash_positions[0] if len(cash_positions) == 1 else None
                charge_text, charge_currency = (cash.amount.text, cash.currency) if cash else (None, None)
                if not cash_positions and (item.plugin_id, item.handler_id, item.kind) in _PRINTED_SETTLEMENT_LOT_KEYS:
                    charge_text, charge_currency = self._printed_settlement_charge(item)
                self._insert_purchase_lot(connection, item, quantity, origin_position_id, charge_text, charge_currency)
        for component in item.components:
            component_type = _financial_component_type(item, component)
            if component_type is None:
                continue
            component_id = uuid4().hex
            amount = self._decimal(component.amount)
            connection.execute("INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype,source_evidence_ids_json) VALUES (?,?,?,?,?,?,?)",
                               (component_id, event_id, component_type, amount, component.currency, component.kind,
                                json.dumps(component.source_evidence_ids, ensure_ascii=False)))
            connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event',?,'create',?,?)",
                               (uuid4().hex, import_id, event_id, item.document_id, f"component:{component_id}", f"{amount}|{component.currency}", now))
        document = connection.execute("SELECT * FROM documents WHERE document_id=?", (item.document_id,)).fetchone()
        if document is None:
            raise ValueError("Quellbeleg fehlt")
        connection.execute("INSERT OR IGNORE INTO event_documents(event_id,document_id,page_or_entry,source_role) VALUES (?,?,?,?)",
                           (event_id, item.document_id, item.candidate_id, "primary"))
        connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES (?,?,?,?,'import','event','event','create',?,?)",
                           (uuid4().hex, import_id, event_id, item.document_id, json.dumps({"candidate_id": item.candidate_id}), now))
        self._insert_import_cash_flow_classification(connection, item, event_id, import_id)
        self._persist_event_instrument_attribution(connection, item, event_id, import_id)
        self._apply_category_rule_to_event(connection, event_id, import_id)

    @staticmethod
    def _instruments_named_in_text(connection, text: str | None) -> set[str]:
        """V10-121: Instrumente, deren WKN oder ISIN im Originaltext steht (nur bekannte Kennungen)."""
        tokens = set(_INSTRUMENT_TOKEN.findall(text or ""))
        if not tokens:
            return set()
        marks = ",".join("?" for _ in tokens)
        return {row[0] for row in connection.execute(
            f"SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE identifier_type IN ('WKN','ISIN') AND value IN ({marks})",
            tuple(sorted(tokens)))}

    @staticmethod
    def _document_depot_ids(connection, references) -> set[str]:
        """Genau ein V10-Depot zur belegten Depotnummer (Referenz `depot_number`), sonst leer."""
        number = references.get("depot_number")
        if not number:
            return set()
        bank = references.get("depot_bank")
        numbered = {row[0] for row in connection.execute(
            "SELECT DISTINCT i.account_id FROM account_identifiers i JOIN accounts a ON a.account_id=i.account_id "
            "WHERE a.kind='position' AND lower(i.identifier_type)='depot_number' AND i.value=? "
            "AND (? IS NULL OR i.context IS NULL OR lower(i.context)=lower(?))",
            (number, bank, bank))}
        return numbered if len(numbered) == 1 else set()

    @staticmethod
    def _attribution_depot(connection, instrument_id: str, quantity_depots, account_ids, cash_account_days) -> str | None:
        """Eindeutiges Depot einer Wertpapierzuordnung oder None („Depot offen“); nie geraten."""
        depots = set(quantity_depots)
        if not depots and account_ids:
            account_ids = tuple(account_ids)
            depots.update(row[0] for row in connection.execute(
                f"SELECT account_id FROM accounts WHERE kind='position' AND account_id IN ({','.join('?' for _ in account_ids)})",
                account_ids,
            ))
        if not depots and cash_account_days:
            depot_sets = []
            for cash_account_id, effective_date in cash_account_days:
                day = effective_date.isoformat()
                depot_sets.append({row[0] for row in connection.execute(
                    "SELECT DISTINCT depot_account_id FROM depot_cash_account_links WHERE cash_account_id=? "
                    "AND (valid_from IS NULL OR valid_from<=?) AND (valid_to IS NULL OR valid_to>=?)",
                    (cash_account_id, day, day),
                )})
            if depot_sets and all(depot_sets):
                common_depots = set.intersection(*depot_sets)
                if len(common_depots) > 1:
                    # Mehrere verknüpfte Depots: nur das Depot zählt, in dem das Wertpapier bis zum
                    # Buchungstag bereits belegt ist (Stückposition oder frühere Zuordnung).
                    latest_day = max(day for _account, day in cash_account_days).isoformat()
                    placeholders = ",".join("?" for _ in common_depots)
                    held = {row[0] for row in connection.execute(
                        f"SELECT DISTINCT account_id FROM positions WHERE instrument_id=? AND effective_date<=? "
                        f"AND account_id IN ({placeholders})", (instrument_id, latest_day, *sorted(common_depots)))}
                    held.update(row[0] for row in connection.execute(
                        f"SELECT DISTINCT a.depot_account_id FROM event_instrument_attributions a JOIN events e ON e.event_id=a.event_id "
                        f"WHERE a.instrument_id=? AND e.booking_date<=? AND a.depot_account_id IN ({placeholders})",
                        (instrument_id, latest_day, *sorted(common_depots))))
                    if len(held) == 1:
                        common_depots = held
                if len(common_depots) == 1:
                    depots.update(common_depots)
        return next(iter(depots)) if len(depots) == 1 else None

    @staticmethod
    def _persist_event_instrument_attribution(connection, item, event_id: str, import_id: str) -> None:
        """Persistiert die belegte Wertpapierzuordnung einer Buchung (V10-90, V10-121).

        Instrument: aus dem Beleg; fehlt es dort, eine im Originaltext genannte bekannte WKN/ISIN. Mehrere
        Instrumente bleiben ohne Zuordnung. Das Depot wird nur bei Eindeutigkeit gesetzt, sonst „Depot offen“.
        """
        instruments = set(item.instrument_ids)
        instruments.update(movement.instrument_id for movement in item.movements
                           if movement.movement_type == "quantity" and movement.instrument_id)
        if not instruments:
            instruments = SQLiteStore._instruments_named_in_text(connection, item.original_text)
        if len(instruments) != 1:
            return
        instrument_id = next(iter(instruments))
        quantity_depots = {movement.account_id for movement in item.movements
                           if movement.movement_type == "quantity" and movement.account_id}
        if not quantity_depots:
            # Depotnummer aus dem Beleg (Abrechnung, Ertragsgutschrift, Steuermitteilung) hat Vorrang vor der
            # Ableitung über das Verrechnungskonto: gleiche Instrumente können in mehreren Depots liegen.
            quantity_depots = SQLiteStore._document_depot_ids(connection, dict(item.references))
        cash_movements = tuple(movement for movement in item.movements
                               if movement.movement_type == "cash" and movement.account_id)
        cash_account_days = None
        if all(movement.date is not None for movement in cash_movements):
            cash_account_days = [(movement.account_id, movement.date) for movement in cash_movements]
            cash_account_days.extend(
                (component.tax_account_id, component.tax_as_of)
                for component in item.components
                if component.category == "tax_detail" and component.tax_account_id and component.tax_as_of is not None
            )
        depot_id = SQLiteStore._attribution_depot(connection, instrument_id, quantity_depots, item.account_ids, cash_account_days)
        connection.execute(
            "INSERT OR IGNORE INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
            (event_id, import_id, depot_id, instrument_id),
        )

    @staticmethod
    def _record_instrument_wkns(connection, import_id: str, items, now: str, document_id: str | None = None) -> int:
        """Nutzerauftrag 1. Dezember 2026: belegte WKN an einem vorhandenen Wertpapier nachtragen, das noch keine hat.

        Quellen: Belegbezug (security_isin + security_wkn, z. B. ING-Abrechnung) und gespeicherte Reportpositionen dieses
        Imports (security_wkn). Nur wenn die ISIN genau ein Wertpapier trifft, der Import für dieses Wertpapier genau eine
        WKN belegt und die WKN keinem anderen Wertpapier gehört. Herkunft als Importbeitrag ``identifier:WKN``; die
        Rücknahme des Imports entfernt die Kennung wieder, wenn kein anderer übernommener Import sie belegt."""
        candidates: dict[str, dict[str, str | None]] = {}

        def add(instrument_id, wkn, source_document_id):
            if instrument_id and wkn:
                candidates.setdefault(instrument_id, {}).setdefault(wkn.strip().upper(), source_document_id)

        for item in items:
            references = dict(item.references)
            isin, wkn = references.get("security_isin"), references.get("security_wkn")
            if not (isin and wkn and _valid_isin(isin)):
                continue
            matches = connection.execute(
                "SELECT DISTINCT instrument_id FROM instrument_identifiers WHERE provider='instrument' AND lower(identifier_type)='isin' "
                "AND lower(context)='standard' AND value=?", (isin,)).fetchall()
            if len(matches) == 1:
                add(matches[0][0], wkn, item.document_id)
        for row in connection.execute(
                "SELECT p.instrument_id,p.security_wkn,s.document_id FROM depot_report_positions p "
                "JOIN depot_report_snapshots s ON s.report_id=p.report_id "
                "JOIN depot_report_snapshot_sources src ON src.report_id=s.report_id "
                "WHERE src.import_id=? AND (? IS NULL OR s.document_id=?) AND p.security_wkn IS NOT NULL AND p.instrument_id IS NOT NULL",
                (import_id, document_id, document_id)):
            add(row["instrument_id"], row["security_wkn"], row["document_id"])
        added = 0
        for instrument_id, wkns in sorted(candidates.items()):
            if len(wkns) != 1:
                continue  # widersprüchliche WKN im selben Import: nichts nachtragen
            ((wkn, source_document_id),) = wkns.items()
            if not re.fullmatch(r"[A-Z0-9]{6}", wkn):
                continue
            if connection.execute(
                    "SELECT 1 FROM instrument_identifiers WHERE provider='instrument' AND lower(identifier_type)='wkn' "
                    "AND lower(context)='standard' AND (instrument_id=? OR value=?) LIMIT 1", (instrument_id, wkn)).fetchone():
                continue  # Wertpapier hat schon eine WKN oder die WKN gehört einem anderen Wertpapier
            connection.execute(
                "INSERT INTO instrument_identifiers(identifier_id,instrument_id,provider,identifier_type,context,value) "
                "VALUES(?,?,'instrument','WKN','standard',?)", (uuid4().hex, instrument_id, wkn))
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,instrument_id,document_id,source_kind,target_type,"
                "field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','instrument','identifier:WKN','set',?,?)",
                (uuid4().hex, import_id, instrument_id, source_document_id, wkn, now))
            added += 1
        return added

    @staticmethod
    def _release_instrument_wkns(connection, import_ids) -> None:
        """Rücknahme: aus diesen Importen nachgetragene WKN entfernen, sofern kein anderer übernommener Import sie belegt."""
        marks = ",".join("?" for _ in import_ids)
        rows = connection.execute(
            f"SELECT contribution_id,instrument_id,value_text FROM import_contributions WHERE import_id IN ({marks}) "
            "AND target_type='instrument' AND field_name='identifier:WKN'", tuple(import_ids)).fetchall()
        for row in rows:
            remaining = connection.execute(
                "SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id WHERE c.instrument_id=? "
                "AND c.target_type='instrument' AND c.field_name='identifier:WKN' AND c.value_text=? "
                f"AND c.import_id NOT IN ({marks}) AND i.status='committed' LIMIT 1",
                (row["instrument_id"], row["value_text"], *import_ids)).fetchone()
            if not remaining:
                connection.execute(
                    "DELETE FROM instrument_identifiers WHERE instrument_id=? AND provider='instrument' AND identifier_type='WKN' "
                    "AND context='standard' AND value=?", (row["instrument_id"], row["value_text"]))
            connection.execute("DELETE FROM import_contributions WHERE contribution_id=?", (row["contribution_id"],))

    @staticmethod
    def _refresh_open_instrument_depots(connection, instrument_ids=None) -> None:
        """V10-121: Ergänzt das Depot offener Wertpapierzuordnungen, sobald es eindeutig belegt ist (z. B. nach dem Kauf)."""
        sql = "SELECT rowid,event_id,import_id,instrument_id FROM event_instrument_attributions WHERE depot_account_id IS NULL"
        params: tuple = ()
        if instrument_ids is not None:
            instrument_ids = tuple(sorted(set(instrument_ids)))
            if not instrument_ids:
                return
            sql += f" AND instrument_id IN ({','.join('?' for _ in instrument_ids)})"
            params = instrument_ids
        for row in connection.execute(sql, params).fetchall():
            positions = connection.execute(
                "SELECT account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date FROM positions WHERE event_id=?",
                (row["event_id"],)).fetchall()
            quantity_depots = {value["account_id"] for value in positions
                               if value["instrument_id"] == row["instrument_id"] and value["quantity_decimal"] is not None}
            cash_days = [(value["account_id"], date.fromisoformat(value["effective_date"])) for value in positions
                         if value["currency"] and value["amount_decimal"] is not None and value["effective_date"]]
            depot_id = SQLiteStore._attribution_depot(
                connection, row["instrument_id"], quantity_depots, tuple(value["account_id"] for value in positions), cash_days)
            if depot_id is None:
                continue
            exists = connection.execute(
                "SELECT 1 FROM event_instrument_attributions WHERE event_id=? AND import_id=? AND instrument_id=? AND depot_account_id=?",
                (row["event_id"], row["import_id"], row["instrument_id"], depot_id)).fetchone()
            if exists:
                connection.execute("DELETE FROM event_instrument_attributions WHERE rowid=?", (row["rowid"],))
            else:
                connection.execute("UPDATE event_instrument_attributions SET depot_account_id=? WHERE rowid=?", (depot_id, row["rowid"]))

    @staticmethod
    def _backfill_instrument_attributions(connection) -> None:
        """V10-121 (Migration 0037): Bestehende Buchungen ohne Wertpapierzuordnung über WKN/ISIN im Originaltext nachtragen."""
        rows = connection.execute(
            "SELECT e.event_id,e.original_text,(SELECT c.import_id FROM import_contributions c WHERE c.event_id=e.event_id "
            "AND c.target_type='event' AND c.action='create' ORDER BY c.created_at LIMIT 1) AS import_id FROM events e "
            "WHERE NOT EXISTS (SELECT 1 FROM event_instrument_attributions a WHERE a.event_id=e.event_id) "
            "AND NOT EXISTS (SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.instrument_id IS NOT NULL)"
        ).fetchall()
        for row in rows:
            if row["import_id"] is None:
                continue
            instruments = SQLiteStore._instruments_named_in_text(connection, row["original_text"])
            if len(instruments) != 1:
                continue
            connection.execute(
                "INSERT OR IGNORE INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,NULL,?)",
                (row["event_id"], row["import_id"], next(iter(instruments))))
        SQLiteStore._refresh_open_instrument_depots(connection)

    @staticmethod
    def _event_instruments(connection, event_ids) -> tuple[str, ...]:
        """Instrumente mit Stückposition in den Buchungen (Anlass, offene Depots dieser Instrumente neu zu prüfen)."""
        event_ids = tuple(dict.fromkeys(event_ids))
        if not event_ids:
            return ()
        return tuple(row[0] for row in connection.execute(
            f"SELECT DISTINCT instrument_id FROM positions WHERE instrument_id IS NOT NULL AND event_id IN ({','.join('?' for _ in event_ids)})",
            event_ids))

    @staticmethod
    def _validate_comdirect_sale_quantity(item) -> None:
        """Hält fehlerhaft signierte Comdirect-Verkäufe auch am Commit zurück."""
        if (item.plugin_id, item.handler_id, item.kind) != (
                "user.comdirect-ertraege", "wertpapierverkauf", "SELL"):
            return
        quantities = tuple(movement for movement in item.movements if movement.movement_type == "quantity")
        if (len(quantities) != 1 or quantities[0].amount is None
                or compare_decimal_text(quantities[0].amount.text, "0") >= 0):
            raise ApplicationError(
                ErrorCode.INCOMPLETE_RESULT,
                "Comdirect-Verkauf benötigt genau eine negative Stückbewegung",
            )

    @staticmethod
    def _completeness_values(connection, event_id: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        rows = connection.execute(
            "SELECT item_text,item_kind FROM event_completeness_items WHERE event_id=? "
            "AND (resolved_by_import_id IS NULL OR EXISTS (SELECT 1 FROM imports i WHERE i.import_id=resolved_by_import_id AND i.status='rolled_back')) "
            "ORDER BY item_kind,item_text,item_id", (event_id,),
        ).fetchall()
        reasons = tuple(dict.fromkeys(row["item_text"] for row in rows if row["item_kind"] == "reason"))
        notices = tuple(dict.fromkeys(row["item_text"] for row in rows if row["item_kind"] == "notice"))
        return reasons, notices

    @classmethod
    def _refresh_event_completeness(cls, connection, event_id: str) -> None:
        reasons, _ = cls._completeness_values(connection, event_id)
        status = "incomplete" if reasons else "complete"
        connection.execute("UPDATE events SET completeness=?,revision=revision+1 WHERE event_id=? AND completeness<>?",
                           (status, event_id, status))

    @classmethod
    def _matching_category_rule(cls, connection, row):
        rule = None
        if row["counterparty_key"]:
            rule = connection.execute(
                "SELECT rule_id,category_id FROM cash_flow_category_rules WHERE counterparty_key=? AND enabled=1 AND search_pattern IS NULL",
                (row["counterparty_key"],),
            ).fetchone()
        if rule is None:
            searchable = " ".join((row["original_text"] or "", row["counterparty"] or "", row["purpose"] or "")).casefold()
            patterns = connection.execute(
                "SELECT rule_id,category_id,search_pattern FROM cash_flow_category_rules "
                "WHERE enabled=1 AND search_pattern IS NOT NULL ORDER BY length(search_pattern) DESC,rule_id"
            ).fetchall()
            rule = next((candidate for candidate in patterns if candidate["search_pattern"].casefold() in searchable), None)
        return rule

    @classmethod
    def _apply_category_rule_to_event(cls, connection, event_id: str, import_id: str | None) -> None:
        row = connection.execute("SELECT counterparty_key,original_text,counterparty,purpose FROM events WHERE event_id=?", (event_id,)).fetchone()
        if row is None:
            return
        if connection.execute("SELECT 1 FROM positions WHERE event_id=? AND currency IS NOT NULL AND amount_decimal IS NOT NULL LIMIT 1", (event_id,)).fetchone() is None:
            return
        rule = cls._matching_category_rule(connection, row)
        if rule is None:
            return
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        connection.execute(
            "INSERT OR IGNORE INTO event_category_assignments(assignment_id,event_id,category_id,source_kind,import_id,rule_id,revision,created_at) VALUES(?,?,?,'rule',?,?,?,?)",
            (uuid4().hex, event_id, rule["category_id"], import_id, rule["rule_id"], revision, datetime.now().astimezone().isoformat()),
        )

    @classmethod
    def _insert_import_cash_flow_classification(cls, connection, item, event_id: str, import_id: str) -> bool:
        # Nur der strukturierte Dividendengutschrift-Handler belegt hier sicher einen Ertrag.
        # Käufe, Verkäufe, Reportzeilen und sonstige Geldbewegungen bleiben offen.
        if (item.plugin_id, item.handler_id, item.kind) not in {
            ("user.comdirect-ertraege", "dividendengutschrift", "DIVIDEND"),
            ("user.comdirect-ertraege", "ertragsgutschrift", "DIVIDEND"),
        }:
            return False
        legs = cls._cash_flow_legs(connection, event_id)
        if len(legs) != 1 or compare_decimal_text(legs[0]["amount_decimal"], "0") <= 0:
            return False
        revision = connection.execute(
            "SELECT COALESCE(MAX(revision),0)+1 FROM cash_flow_classifications WHERE event_id=?", (event_id,)
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO cash_flow_classifications(classification_id,event_id,classification,source_kind,import_id,document_id,revision) VALUES(?,?,'income','import',?,?,?)",
            (uuid4().hex, event_id, import_id, item.document_id, revision),
        )
        return True

    def _park_document_candidate(self, connection, item, import_id: str, now: str, assigned_event_id: str | None = None) -> str:
        """Legt einen Zweitbeleg ohne Buchung als offenen Beleg ab (V10-117).

        Mit `assigned_event_id` entsteht der Eintrag gleich als „zugeordnet“ (V10-126: automatisch verknüpfte
        Zweitbelege erscheinen im Fenster „Belege“ und lassen sich dort auflösen)."""
        from portman_v10.application.contracts import ImportPreview
        from portman_v10.infrastructure.preview_codec import encode_preview

        existing = connection.execute("SELECT assignment_id FROM document_assignments WHERE import_id=? AND candidate_id=?",
                                      (import_id, item.candidate_id)).fetchone()
        if existing:
            return existing[0]
        if assigned_event_id is None:
            # V10-141: derselbe Beleg (gleicher Inhalt) aus einem weiteren Import liegt schon offen ab – nicht doppelt ablegen.
            same_document = connection.execute(
                "SELECT assignment_id FROM document_assignments WHERE document_id=? AND candidate_id=? AND status='open' LIMIT 1",
                (item.document_id, item.candidate_id)).fetchone()
            if same_document:
                return same_document[0]
        assignment_id = uuid4().hex
        payload = encode_preview(ImportPreview(import_id, 1, 0, (item,), ()))
        cash = next((movement for movement in item.movements if movement.movement_type == "cash" and movement.account_id), None)
        details = tuple(component for component in item.components if component.category == "tax_detail")
        match_account = cash.account_id if cash else next((component.tax_account_id for component in details if component.tax_account_id), None)
        match_date = (cash.date if cash and cash.date else next((component.tax_as_of for component in details if component.tax_as_of), None))
        connection.execute(
            "INSERT INTO document_assignments(assignment_id,import_id,document_id,candidate_id,kind,status,candidate_json,"
            "assigned_event_id,match_account_id,match_currency,match_amount,match_date,revision,created_at,updated_at,assigned_by) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)",
            (assignment_id, import_id, item.document_id, item.candidate_id, item.kind,
             "assigned" if assigned_event_id else "open", payload, assigned_event_id,
             match_account, cash.currency if cash else None, cash.amount.text if cash and cash.amount else None,
             match_date.isoformat() if match_date else None, now, now, "auto" if assigned_event_id else None),
        )
        return assignment_id

    def _auto_assign_purchase_by_instrument(self, connection, created_event_ids, now: str, taken_event_ids):
        """V10-124: Offene Kauf-/Verkaufsabrechnungen zur neuen Reportbuchung mit gleichem Wertpapier und Betrag (±10 Tage)."""
        rows = connection.execute(
            "SELECT assignment_id, import_id, candidate_json FROM document_assignments WHERE status='open' AND kind IN ('BUY','SELL') "
            "ORDER BY created_at, assignment_id").fetchall()
        candidates = {}
        claimed = {}
        for row in rows:
            item = self._decode_assignment_item(row["candidate_json"])
            found = tuple(event_id for event_id in self._purchase_instrument_targets(connection, item, created_event_ids)
                          if event_id not in taken_event_ids)
            all_found = self._purchase_instrument_targets(connection, item)
            if len(found) != 1 or len(all_found) != 1:
                continue  # mehrdeutig oder Ziel bereits vorhanden: bleibt im Fenster „Belege“
            candidates[row["assignment_id"]] = (row, item, found[0])
            claimed.setdefault(found[0], []).append(row["assignment_id"])
        linked = []
        for assignment_id, (row, item, event_id) in candidates.items():
            if len(claimed[event_id]) != 1:
                continue
            aligned = self._align_income_to_text_target(connection, item, event_id)
            if not self._can_link_finanzreport_evidence(connection, aligned, event_id, "CASH_BOOKING"):
                continue
            try:
                connection.execute("SAVEPOINT auto_assign_purchase")
                self._link_complement(connection, aligned, event_id, row["import_id"], now,
                                      "Automatisch zugeordnet: Reportbuchung nennt das Wertpapier der Abrechnung; Konto, Währung und Betrag stimmen (Buchungstag bis 10 Tage).")
                connection.execute("RELEASE auto_assign_purchase")
            except ApplicationError:
                connection.execute("ROLLBACK TO auto_assign_purchase")
                connection.execute("RELEASE auto_assign_purchase")
                continue
            connection.execute(
                "UPDATE document_assignments SET status='assigned', assigned_by='auto', assigned_event_id=?, revision=revision+1, updated_at=? WHERE assignment_id=?",
                (event_id, now, assignment_id))
            linked.append((aligned, event_id))
        return tuple(linked)

    def _auto_assign_open_documents(self, connection, created_event_ids, now: str, linked_event_ids=()):
        """Ordnet offene Zweitbelege automatisch zu, sobald ihre Reportbuchung entsteht (V10-117, exakter Treffer).

        Gleiches Konto, gleiche Währung, gleicher Betrag und gleicher Buchungstag; genau ein Beleg je Buchung und
        genau eine Buchung je Beleg. Steuermitteilungen folgen, sobald ihre Ertragsbuchung eindeutig ist.
        """
        if not created_event_ids:
            # Nur verknüpft (z. B. Ertragsgutschrift an vorhandener Reportzeile): Steuermitteilungen trotzdem nachziehen.
            return self._auto_assign_tax_notices(connection, tuple(linked_event_ids), now)
        placeholders = ",".join("?" for _ in created_event_ids)
        # Die Abrechnung nennt die Valuta, der Report den Buchungstag; sie liegen bis zu drei Tage auseinander.
        matches = connection.execute(
            f"SELECT a.assignment_id, a.import_id, a.candidate_json, e.event_id, e.kind, e.original_text, "
            f"abs(julianday(e.booking_date)-julianday(a.match_date)) AS distance "
            f"FROM document_assignments a JOIN positions p ON p.account_id=a.match_account_id AND p.currency=a.match_currency "
            f"AND p.amount_decimal=a.match_amount COLLATE PORTMAN_DECIMAL AND p.instrument_id IS NULL "
            f"JOIN events e ON e.event_id=p.event_id AND e.booking_date BETWEEN date(a.match_date,'-3 days') AND date(a.match_date,'+3 days') "
            f"WHERE a.status='open' AND a.kind<>'information' AND e.event_id IN ({placeholders}) ORDER BY a.created_at, a.assignment_id",
            tuple(created_event_ids),
        ).fetchall()
        by_assignment = {}
        by_event = {}
        for row in matches:
            decoded = self._decode_assignment_item(row["candidate_json"])
            if _income_text_contradicts(row["original_text"], decoded):
                continue  # Reporttext nennt ein anderes Wertpapier: Betragsgleichheit ist Zufall
            if (decoded.kind in {"BUY", "SELL"} and row["original_text"]
                    and not _SECURITY_TRADE_TEXT.search(row["original_text"])):
                # Prüfbefund 24. November 2026: Kauf-/Verkaufsabrechnung nur zu einer Buchung, deren Text ein
                # Wertpapiergeschäft erkennen lässt (z. B. nicht zur gleich hohen Bargeldauszahlung zwei Tage vorher).
                continue
            by_assignment.setdefault(row["assignment_id"], []).append(row)
            by_event.setdefault(row["event_id"], []).append(row["assignment_id"])
        linked = []
        for assignment_id, rows in by_assignment.items():
            if len(rows) != 1 or len(by_event[rows[0]["event_id"]]) != 1:
                continue  # mehrdeutig: bleibt offen und erscheint im Fenster mit Vorschlägen
            row = rows[0]
            item = self._align_cash_movement_to_target(connection, self._decode_assignment_item(row["candidate_json"]), row["event_id"])
            if not self._can_link_finanzreport_evidence(connection, item, row["event_id"], row["kind"]):
                continue
            try:
                connection.execute("SAVEPOINT auto_assign")
                self._link_complement(connection, item, row["event_id"], row["import_id"], now,
                                      "Automatisch zugeordnet: offener Beleg passt zur neuen Reportbuchung (Konto, Währung, Betrag, Buchungstag bis 3 Tage)."
                                      if row["distance"] else
                                      "Automatisch zugeordnet: offener Beleg passt exakt zur neuen Reportbuchung.")
                connection.execute("RELEASE auto_assign")
            except ApplicationError:
                connection.execute("ROLLBACK TO auto_assign")
                connection.execute("RELEASE auto_assign")
                continue
            connection.execute(
                "UPDATE document_assignments SET status='assigned', assigned_by='auto', assigned_event_id=?, revision=revision+1, updated_at=? WHERE assignment_id=?",
                (row["event_id"], now, assignment_id),
            )
            linked.append((item, row["event_id"]))
        linked.extend(self._auto_assign_income_by_text(connection, created_event_ids, now, {event_id for _item, event_id in linked}))
        linked.extend(self._auto_assign_purchase_by_instrument(connection, created_event_ids, now, {event_id for _item, event_id in linked}))
        linked.extend(self._auto_assign_tax_notices(
            connection, (*created_event_ids, *(event_id for _item, event_id in linked), *linked_event_ids), now))
        return tuple(linked)

    def _auto_assign_tax_notices(self, connection, event_ids, now: str):
        """Offene Steuermitteilungen zu jetzt eindeutigen Ertragsbuchungen (neu angelegt oder gerade ergänzt)."""
        linked = []
        dates = set()
        for event_id in dict.fromkeys(event_ids):
            dates.update(row[0] for row in connection.execute("SELECT booking_date FROM events WHERE event_id=?", (event_id,)))
        if dates:
            # Vorfilter großzügig: Zufluss einer Einlösungs-Steuermitteilung kann Monate vor der Buchung liegen (V10-151);
            # entschieden wird in _tax_information_target_ids (Wertpapier, Depot, Valuta/Fenster, ggf. Nettobetrag).
            earliest = (date.fromisoformat(min(dates)) - timedelta(days=150)).isoformat()
            tax_rows = connection.execute(
                "SELECT assignment_id, import_id, candidate_json FROM document_assignments WHERE status='open' AND kind='information' "
                "AND match_date BETWEEN ? AND ? ORDER BY created_at, assignment_id", (earliest, max(dates)),
            ).fetchall()
            for row in tax_rows:
                item = self._decode_assignment_item(row["candidate_json"])
                targets = self._tax_information_target_ids(connection, item)
                if len(targets) != 1 or not self._can_link_tax_information(connection, item, targets[0], row["import_id"]):
                    continue
                target = connection.execute("SELECT kind FROM events WHERE event_id=?", (targets[0],)).fetchone()
                linked_item = replace(item, kind=target["kind"], review_status="complete_candidate", missing_fields=())
                try:
                    connection.execute("SAVEPOINT auto_assign_tax")
                    self._link_complement(connection, linked_item, targets[0], row["import_id"], now)
                    connection.execute("RELEASE auto_assign_tax")
                except ApplicationError:
                    connection.execute("ROLLBACK TO auto_assign_tax")
                    connection.execute("RELEASE auto_assign_tax")
                    continue
                connection.execute(
                    "UPDATE document_assignments SET status='assigned', assigned_by='auto', assigned_event_id=?, revision=revision+1, updated_at=? WHERE assignment_id=?",
                    (targets[0], now, row["assignment_id"]),
                )
                linked.append((item, targets[0]))
        return tuple(linked)

    def _auto_assign_income_by_text(self, connection, created_event_ids, now: str, taken_event_ids):
        """V10-120: Offene Gutschrift ↔ neue Reportbuchung, deren Text Bruttobetrag und Wertpapier nennt.

        Eindeutig auf beiden Seiten (ein Textziel je Beleg, ein Beleg je Buchung); sonst bleibt der Beleg mit
        Vorschlag im Fenster „Belege“.
        """
        placeholders = ",".join("?" for _ in created_event_ids)
        rows = connection.execute(
            "SELECT DISTINCT a.assignment_id, a.import_id, a.candidate_json, a.created_at FROM document_assignments a "
            "JOIN events e ON e.booking_date BETWEEN date(a.match_date,'-10 days') AND date(a.match_date,'+90 days') "
            f"WHERE a.status='open' AND a.kind IN ('DIVIDEND','REDEMPTION') AND e.event_id IN ({placeholders}) "
            "ORDER BY a.created_at, a.assignment_id", tuple(created_event_ids),
        ).fetchall()
        targets = {}
        claims = {}
        for row in rows:
            item = self._decode_assignment_item(row["candidate_json"])
            found = tuple(event_id for event_id, _effective in self._income_text_targets(connection, item, event_ids=created_event_ids)
                          if event_id not in taken_event_ids)
            targets[row["assignment_id"]] = (row, item, found)
            for event_id in found:
                claims.setdefault(event_id, []).append(row["assignment_id"])
        linked = []
        for assignment_id, (row, item, found) in targets.items():
            if len(found) != 1 or len(claims[found[0]]) != 1:
                continue
            event_id = found[0]
            try:
                connection.execute("SAVEPOINT auto_assign_text")
                aligned = self._align_income_to_text_target(connection, item, event_id)
                self._link_complement(connection, aligned, event_id, row["import_id"], now,
                                      "Automatisch zugeordnet: Buchungstext der Reportbuchung nennt Bruttobetrag und Wertpapier des Belegs.")
                connection.execute("RELEASE auto_assign_text")
            except ApplicationError:
                connection.execute("ROLLBACK TO auto_assign_text")
                connection.execute("RELEASE auto_assign_text")
                continue
            connection.execute(
                "UPDATE document_assignments SET status='assigned', assigned_by='auto', assigned_event_id=?, revision=revision+1, updated_at=? WHERE assignment_id=?",
                (event_id, now, assignment_id),
            )
            linked.append((aligned, event_id))
        return linked

    @staticmethod
    def _decode_assignment_item(payload: str):
        from portman_v10.infrastructure.preview_codec import decode_preview

        return decode_preview(payload).items[0]

    def _assignment_record(self, connection, row, item) -> DocumentAssignment:
        document = connection.execute("SELECT original_name FROM documents WHERE document_id=?", (row["document_id"],)).fetchone()
        cash = next((movement for movement in item.movements if movement.movement_type == "cash"), None)
        details = tuple(component for component in item.components if component.category == "tax_detail")
        booking_date = cash.date if cash and cash.date else next((component.tax_as_of for component in details if component.tax_as_of), None)
        if booking_date is None:
            booking_date = next((value.value for value in item.dates if value.value is not None), None)
        account_id = cash.account_id if cash else next((component.tax_account_id for component in details if component.tax_account_id), None)
        references = dict(item.references)
        return DocumentAssignment(
            row["assignment_id"], row["import_id"], row["document_id"], document["original_name"] if document else row["document_id"],
            row["candidate_id"], row["kind"], row["status"], booking_date,
            cash.amount if cash else None, cash.currency if cash else None, account_id,
            next(iter(item.instrument_ids), None), references.get("security_name"),
            row["revision"], row["assigned_event_id"], (), row["assigned_by"],
        )

    def list_document_assignment_items(self, status: str = "open", limit: int = 200, assigned_by: str | None = None):
        """Liefert (Beleg, Kandidat) je Zuordnung; Vorschläge ergänzt der Workflow."""
        if (status not in {"open", "assigned", "dismissed"} or not 1 <= limit <= 1000
                or assigned_by not in (None, "auto", "manual")):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ungültiger Status oder ungültige Grenze für offene Belege")
        connection = self.connect()
        try:
            rows = connection.execute(
                "SELECT * FROM document_assignments WHERE status=? AND (? IS NULL OR assigned_by=?) "
                "ORDER BY created_at, assignment_id LIMIT ?",
                (status, assigned_by, assigned_by, limit + 1),
            ).fetchall()
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            items = tuple((self._assignment_record(connection, row, item), item)
                          for row in rows[:limit] for item in (self._decode_assignment_item(row["candidate_json"]),))
            return items, revision, len(rows) > limit
        finally:
            connection.close()

    @staticmethod
    def _income_text_targets(connection, item, days: int = 10, event_ids=None):
        """V10-120: Reportbuchungen, deren Originalbuchungstext Betrag und Wertpapier der Gutschrift nennt.

        Nur reine Geldbuchungen (genau eine Position) auf dem Gutschriftskonto in Belegwährung, Buchungstag bis
        `days` Tage neben der Valuta (Messlauf: Fremdwährungsausschüttungen bis zehn Tage später gebucht).
        Liefert (event_id, effective_date der Geldposition), nächster Tag zuerst.
        """
        if (item.plugin_id, item.handler_id, item.kind) not in _INCOME_DOCUMENT_KEYS:
            return ()
        cash = tuple(movement for movement in item.movements if movement.movement_type == "cash")
        if (len(cash) != 1 or not cash[0].account_id or not cash[0].currency or cash[0].amount is None
                or cash[0].date is None):
            return ()
        movement = cash[0]
        sql = ("SELECT e.event_id, e.original_text, p.effective_date, p.amount_decimal FROM events e JOIN positions p ON p.event_id=e.event_id "
               "WHERE e.kind='CASH_BOOKING' AND p.account_id=? AND p.currency=? AND p.instrument_id IS NULL "
               "AND e.booking_date BETWEEN ? AND ? AND e.original_text IS NOT NULL "
               "AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id)=1")
        # V10-151: Buchungstag kann weit nach der Wertstellung liegen (Restzahlung einer Fondsauflösung: 42 Tage);
        # vorgefiltert wird großzügig, entschieden wird über Buchungstag ±days oder Wertstellung = Belegdatum.
        params = [movement.account_id, movement.currency, (movement.date - timedelta(days=days)).isoformat(),
                  (movement.date + timedelta(days=max(days, 90))).isoformat()]
        if event_ids is not None:
            event_ids = tuple(event_ids)
            if not event_ids:
                return ()
            sql += " AND e.event_id IN (" + ",".join("?" for _ in event_ids) + ")"
            params.extend(event_ids)
        sql += " ORDER BY abs(julianday(e.booking_date)-julianday(?)), e.event_id"
        params.append(movement.date.isoformat())
        return tuple((row["event_id"], date.fromisoformat(row["effective_date"]))
                     for row in connection.execute(sql, tuple(params)).fetchall()
                     if row["amount_decimal"] is not None
                     and (abs((date.fromisoformat(row["effective_date"]) - movement.date).days) <= days
                          or _report_value_date(row["original_text"]) == movement.date)
                     and _income_text_proves(row["original_text"], item, row["amount_decimal"]))

    @staticmethod
    def _income_report_targets(connection, item, days: int = 10, event_ids=None) -> tuple[str, ...]:
        """4.73: Reportbuchung nach einer schon gebuchten Gutschrift (umgekehrte Reihenfolge zu V10-120).

        Die comdirect-Ertragsgutschrift druckt „Zu Ihren Gunsten vor Steuern“ und ist daher brutto gebucht; die
        Reportzeile bucht netto am Buchungstag der Bank. Ziel ist eine Gutschrift (DIVIDEND) aus einem
        comdirect-Ertragsbeleg mit genau einer Geldposition auf dem Reportkonto in Reportwährung, höchstens `days`
        Tage entfernt und noch ohne Kontoauszugsbeleg. Beweis wie V10-120: Der Buchungstext der Reportzeile nennt
        den gebuchten Belegbetrag und WKN oder ISIN des zugeordneten Wertpapiers; der Reportbetrag liegt höchstens
        26,375 % (Kapitalertragsteuer und Solidaritätszuschlag, ein Cent Rundung) darunter und nie darüber.
        """
        if not (item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS):
            return ()
        if len(item.movements) != 1 or not item.original_text:
            return ()
        movement = item.movements[0]
        if (movement.movement_type != "cash" or movement.status != "ACTUAL" or not movement.account_id
                or not movement.currency or movement.amount is None or movement.date is None):
            return ()
        booked = Decimal(movement.amount.text)
        if booked <= 0:
            return ()
        statements = tuple(sorted(STATEMENT_CASH_HANDLERS))
        sql = ("SELECT e.event_id, p.amount_decimal FROM events e JOIN positions p ON p.event_id=e.event_id "
               "WHERE e.kind='DIVIDEND' AND p.account_id=? AND p.currency=? AND p.instrument_id IS NULL "
               "AND p.amount_decimal IS NOT NULL AND p.effective_date BETWEEN ? AND ? "
               "AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id)=1 "
               "AND EXISTS (SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
               "WHERE ed.event_id=e.event_id AND jd.plugin_id='user.comdirect-ertraege' "
               "AND jd.handler_id IN ('dividendengutschrift','ertragsgutschrift')) "
               "AND NOT EXISTS (SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
               "WHERE ed.event_id=e.event_id AND (" + " OR ".join("(jd.plugin_id=? AND jd.handler_id=?)" for _ in statements) + "))")
        params = [movement.account_id, movement.currency, (movement.date - timedelta(days=days)).isoformat(),
                  (movement.date + timedelta(days=days)).isoformat(), *(part for origin in statements for part in origin)]
        if event_ids is not None:
            event_ids = tuple(event_ids)
            if not event_ids:
                return ()
            sql += " AND e.event_id IN (" + ",".join("?" for _ in event_ids) + ")"
            params.extend(event_ids)
        found = []
        for row in connection.execute(sql + " ORDER BY e.event_id", tuple(params)).fetchall():
            gross = Decimal(row["amount_decimal"])
            if not (gross * (1 - _MAX_INCOME_TAX_SHARE) - Decimal("0.01") <= booked <= gross):
                continue
            instruments = {value[0] for value in connection.execute(
                "SELECT DISTINCT instrument_id FROM event_instrument_attributions WHERE event_id=?", (row["event_id"],))}
            if len(instruments) != 1:
                continue
            identifiers = [value[0].upper() for value in connection.execute(
                "SELECT value FROM instrument_identifiers WHERE instrument_id=? AND identifier_type IN ('WKN','ISIN') "
                "AND context='standard' ORDER BY value", (next(iter(instruments)),))]
            if row["event_id"] not in found and _income_text_mentions(
                    item.original_text, row["amount_decimal"], movement.currency, identifiers):
                found.append(row["event_id"])
        return tuple(found)

    def income_report_targets(self, item) -> tuple[str, ...]:
        connection = self.connect()
        try:
            return self._income_report_targets(connection, item)
        finally:
            connection.close()

    @staticmethod
    def _align_income_to_text_target(connection, item, event_id):
        """Gutschrift mit Textbeweis bzw. Abrechnung mit Instrumenttreffer (V10-124) übernimmt den Tag der Reportbuchung,
        damit keine zweite Geldposition entsteht."""
        key = (item.plugin_id, item.handler_id, item.kind)
        if key in _INCOME_DOCUMENT_KEYS and event_id in {
                target_id for target_id, _effective in SQLiteStore._income_text_targets(connection, item, event_ids=(event_id,))}:
            return SQLiteStore._confirm_expected_cash_by_report(SQLiteStore._align_cash_movement_to_target(connection, item, event_id))
        if key in _PURCHASE_DOCUMENT_KEYS and event_id in SQLiteStore._purchase_instrument_targets(connection, item, (event_id,)):
            return SQLiteStore._align_cash_movement_to_target(connection, item, event_id)
        return item

    @staticmethod
    def _confirm_expected_cash_by_report(item):
        """V10-151: Die textbelegte Reportbuchung belegt die tatsächliche Gutschrift einer nur erwarteten Zahlung
        (Liquidationsnachzahlung). Nur die Sperre „nur erwartet“ und die Warnung „Endbetrag separat belegen“ entfallen."""
        if not any(movement.movement_type == "cash" and movement.status == "EXPECTED" for movement in item.movements):
            return item
        movements = tuple(replace(movement, status="ACTUAL") if movement.movement_type == "cash" and movement.status == "EXPECTED"
                          else movement for movement in item.movements)
        kept = tuple((field, code) for field, code in zip(item.missing_fields, item.missing_codes) if code != "CASH_EXPECTED_ONLY")
        warnings = tuple(warning for warning in item.warnings if warning.code not in _REPORT_CONFIRMED_WARNINGS)
        status = item.review_status
        if status == "needs_review" and not kept and not warnings:
            status = "complete_candidate"
        return replace(item, movements=movements, missing_fields=tuple(field for field, _code in kept),
                       missing_codes=tuple(code for _field, code in kept), warnings=warnings, review_status=status)

    @staticmethod
    def _text_link_blocking_warnings(item):
        return tuple(warning for warning in item.warnings if warning.code not in _REPORT_CONFIRMED_WARNINGS)

    @staticmethod
    def _explicit_text_link_warnings_ok(item) -> bool:
        """Ausdrückliche Verknüpfung trotz Hinweis: bei ING-Belegen (V10-138) genügen Warnungen der Stufe WARNING –
        die Verknüpfung mit der Auszugsbuchung erzeugt keine zweite Geldbewegung. Sonst gilt die bisherige Sperre."""
        if item.plugin_id == "user.ing-wertpapiere":
            return all(warning.severity == "WARNING" for warning in item.warnings)
        return not SQLiteStore._text_link_blocking_warnings(item)

    @staticmethod
    def _purchase_instrument_targets(connection, item, event_ids=None, days: int = 10) -> tuple[str, ...]:
        """V10-124: Reportbuchungen zu einer Kauf-/Verkaufsabrechnung über Wertpapier statt Tag.

        Reine Geldbuchung (eine Geldposition) auf dem Abrechnungskonto in Belegwährung, exakt der Abrechnungsbetrag,
        Buchungstag bis ±10 Tage zur Valuta, und der Buchungstext nennt das Wertpapier der Abrechnung
        (Instrumentzuordnung V10-121). Sparpläne mit gleich hohen Raten werden so über die WKN getrennt.
        """
        if (item.plugin_id, item.handler_id, item.kind) not in _PURCHASE_DOCUMENT_KEYS:
            return ()
        instruments = set(item.instrument_ids) | {movement.instrument_id for movement in item.movements
                                                  if movement.movement_type == "quantity" and movement.instrument_id}
        cash = tuple(movement for movement in item.movements if movement.movement_type == "cash")
        if len(instruments) != 1 or len(cash) != 1:
            return ()
        movement = cash[0]
        if not (movement.account_id and movement.currency and movement.amount is not None and movement.date):
            return ()
        params = [movement.account_id, movement.currency, movement.amount.text,
                  (movement.date - timedelta(days=days)).isoformat(), (movement.date + timedelta(days=days)).isoformat(),
                  next(iter(instruments))]
        restriction = ""
        if event_ids is not None:
            event_ids = tuple(event_ids)
            if not event_ids:
                return ()
            restriction = f" AND e.event_id IN ({','.join('?' for _ in event_ids)})"
            params.extend(event_ids)
        if (item.plugin_id, item.handler_id, item.kind) in _CRYPTO_TRADE_KEYS:
            # 4.70: Ohne ISIN/WKN gibt es keine Instrumentzuordnung des Buchungstexts. Beweis ist die Vorgangsnummer
            # der Abrechnung („KRY …“), die die Auszugsbuchung im Buchungstext nennt; sonst wie oben.
            reference = dict(item.references).get("bank_reference")
            digits = re.fullmatch(r"KRY\s*(\d+)", reference or "")
            if not digits or dict(item.references).get("bank_reference_status") != "RECOGNIZED":
                return ()
            pattern = re.compile(r"(?<![A-Z0-9])KRY\s*" + digits.group(1) + r"(?!\d)")
            # 4.71: Ziel ist auch ein schon aus dem Kontoauszug gebuchter Kauf (genau eine Stückposition mit derselben
            # Stückzahl, noch ohne Kryptoabrechnung); die Abrechnung wird dann reiner Zweitbeleg.
            quantities = [movement.amount.text for movement in item.movements
                          if movement.movement_type == "quantity" and movement.amount is not None]
            rows = connection.execute(
                "SELECT DISTINCT e.event_id,e.original_text,e.purpose FROM events e JOIN positions p ON p.event_id=e.event_id "
                "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
                "AND p.instrument_id IS NULL AND p.effective_date BETWEEN ? AND ? "
                "AND ((e.kind='CASH_BOOKING' AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id) = 1) "
                "OR (e.kind='BUY' AND ? IS NOT NULL AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id) = 2 "
                "AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id AND q.instrument_id IS NOT NULL "
                "AND q.quantity_decimal=? COLLATE PORTMAN_DECIMAL) = 1 "
                "AND NOT EXISTS (SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                "WHERE ed.event_id=e.event_id AND jd.plugin_id='baader.pdf' AND jd.handler_id='kryptoabrechnung')))"
                + restriction + " ORDER BY e.event_id",
                (*params[:5], *([quantities[0]] * 2 if len(quantities) == 1 else [None, None]), *params[6:]))
            return tuple(row["event_id"] for row in rows
                         if pattern.search(" ".join(f"{row['original_text'] or ''} {row['purpose'] or ''}".split())))
        return tuple(row[0] for row in connection.execute(
            "SELECT DISTINCT e.event_id FROM events e JOIN positions p ON p.event_id=e.event_id "
            "JOIN event_instrument_attributions a ON a.event_id=e.event_id "
            "WHERE e.kind='CASH_BOOKING' AND p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL "
            "AND p.instrument_id IS NULL AND p.effective_date BETWEEN ? AND ? AND a.instrument_id=? "
            "AND (SELECT count(*) FROM positions q WHERE q.event_id=e.event_id) = 1"
            + restriction + " ORDER BY e.event_id", tuple(params)))

    def purchase_instrument_targets(self, item) -> tuple[str, ...]:
        connection = self.connect()
        try:
            return self._purchase_instrument_targets(connection, item)
        finally:
            connection.close()

    @staticmethod
    def _deka_reinvestment_signature(item):
        """V10-140: (Depot, Fonds, Tag, Stück) einer Deka-Wiederanlage mit genau einem belegten Stückzugang, sonst None."""
        if (item.plugin_id, item.handler_id, item.kind) not in _DEKA_REINVESTMENT_KEYS:
            return None
        quantities = [movement for movement in item.movements if movement.movement_type == "quantity"]
        if (len(quantities) != 1 or not quantities[0].account_id or not quantities[0].instrument_id
                or quantities[0].amount is None or quantities[0].date is None):
            return None
        movement = quantities[0]
        return (movement.account_id, movement.instrument_id, canonical_decimal(movement.amount.text), movement.date.isoformat())

    @classmethod
    def _deka_auto_link_target(cls, connection, item) -> str | None:
        """V10-140: derselbe Wiederanlagevorgang aus einem weiteren Deka-Bericht → Zweitbeleg der vorhandenen Buchung
        (genau ein Treffer, den auch die Vorschau als Ziel nennt; ohne Warnung oder fehlende Angabe)."""
        signature = cls._deka_reinvestment_signature(item)
        if signature is None or item.warnings or item.missing_fields:
            return None
        targets = cls._deka_reinvestment_targets(connection, signature)
        related = {value.related_event_id for value in item.conflicts if value.related_event_id}
        return targets[0] if len(targets) == 1 and related == {targets[0]} else None

    @staticmethod
    def _deka_reinvestment_targets(connection, signature) -> tuple[str, ...]:
        """Gebuchte Deka-Erträge mit genau diesem Stückzugang (Zweitbeleg eines weiteren Berichts)."""
        account_id, instrument_id, quantity, day = signature
        return tuple(row[0] for row in connection.execute(
            "SELECT DISTINCT e.event_id FROM events e JOIN positions p ON p.event_id=e.event_id "
            "WHERE e.kind='DIVIDEND' AND p.account_id=? AND p.instrument_id=? AND p.quantity_decimal=? COLLATE PORTMAN_DECIMAL "
            "AND p.effective_date=? AND EXISTS (SELECT 1 FROM event_documents d JOIN import_job_documents j ON j.document_id=d.document_id "
            "WHERE d.event_id=e.event_id AND j.plugin_id='user.deka-quartalsbericht') ORDER BY e.event_id",
            (account_id, instrument_id, quantity, day)))

    def income_text_targets(self, item) -> tuple[str, ...]:
        connection = self.connect()
        try:
            return tuple(event_id for event_id, _effective in self._income_text_targets(connection, item))
        finally:
            connection.close()

    @staticmethod
    def _align_cash_movement_to_target(connection, item, event_id):
        cash = next((movement for movement in item.movements if movement.movement_type == "cash" and movement.account_id
                     and movement.amount and movement.currency), None)
        if cash is None:
            return item
        target = connection.execute(
            "SELECT p.effective_date FROM positions p WHERE p.event_id=? AND p.account_id=? AND p.currency=? "
            "AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL AND p.instrument_id IS NULL ORDER BY p.position_id LIMIT 1",
            (event_id, cash.account_id, cash.currency, cash.amount.text),
        ).fetchone()
        if target is None:
            # V10-120: Bruttobetrag des Belegs ≠ Nettobetrag der Reportbuchung; der Buchungstext belegt den Vorgang.
            # Die Geldposition der Reportbuchung bleibt maßgeblich, der Beleg übernimmt nur ihr Datum.
            text_target = next((effective for target_id, effective in SQLiteStore._income_text_targets(
                connection, item, event_ids=(event_id,)) if target_id == event_id), None)
            if text_target is None:
                raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Zielbuchung hat keine Geldposition mit Konto, Währung und Betrag des Belegs")
            target = {"effective_date": text_target.isoformat()}
        target_date = date.fromisoformat(target["effective_date"])
        if cash.date == target_date:
            return item
        from portman_v10.application.contracts import PreviewDate

        # Nachprüfung N4: Die Valuta der Abrechnung bleibt als Datum des Belegs erhalten (Steuerjahr).
        dates = item.dates if any(value.meaning == "value_date" and value.value for value in item.dates) or cash.date is None \
            else (*item.dates, PreviewDate(cash.date, "value_date"))
        return replace(item, dates=dates, movements=tuple(replace(movement, date=target_date) if movement is cash else movement
                                                          for movement in item.movements))

    def find_cash_booking_matches(self, account_id: str, currency: str, amount_text: str, booking_date, days: int = 3):
        """Buchungen mit gleicher Geldposition am Buchungstag (exakt) oder bis zu `days` Tage daneben (nahe); rein lesend."""
        connection = self.connect()
        try:
            rows = connection.execute(
                "SELECT DISTINCT e.event_id, e.kind, e.booking_date FROM positions p JOIN events e ON e.event_id=p.event_id "
                "WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL AND p.instrument_id IS NULL "
                "AND e.booking_date BETWEEN ? AND ? ORDER BY abs(julianday(e.booking_date)-julianday(?)), e.event_id",
                (account_id, currency, amount_text, (booking_date - timedelta(days=days)).isoformat(),
                 (booking_date + timedelta(days=days)).isoformat(), booking_date.isoformat()),
            ).fetchall()
            return tuple((row["event_id"], row["kind"], date.fromisoformat(row["booking_date"])) for row in rows)
        finally:
            connection.close()

    def get_document_assignment_item(self, assignment_id: str):
        connection = self.connect()
        try:
            row = connection.execute("SELECT * FROM document_assignments WHERE assignment_id=?", (assignment_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Offener Beleg nicht gefunden")
            item = self._decode_assignment_item(row["candidate_json"])
            return self._assignment_record(connection, row, item), item
        finally:
            connection.close()

    def assign_document(self, command: AssignDocument) -> DocumentAssignment:
        """Verknüpft einen offenen Beleg als Zweitbeleg mit einer vorhandenen Buchung (dieselbe Ergänzungslogik wie der Import)."""
        now = datetime.now().astimezone().isoformat()
        with self.transaction() as connection:
            unknown_purchases_before = self._unknown_purchase_keys(connection)
            row = connection.execute("SELECT * FROM document_assignments WHERE assignment_id=?", (command.assignment_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Offener Beleg nicht gefunden")
            if row["revision"] != command.expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Der Beleg wurde zwischenzeitlich geändert; bitte neu laden")
            if row["status"] != "open":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur offene Belege können zugeordnet werden")
            item = self._decode_assignment_item(row["candidate_json"])
            target = connection.execute("SELECT kind FROM events WHERE event_id=?", (command.event_id,)).fetchone()
            if target is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Zielbuchung nicht gefunden")
            if self._is_tax_information_candidate(item):
                if not self._can_link_tax_information(connection, item, command.event_id, row["import_id"], manual=True):
                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Steuerdetails passen nicht zu dieser Ertragsbuchung")
                linked_item = replace(item, kind=target["kind"], review_status="complete_candidate", missing_fields=())
                self._link_complement(connection, linked_item, command.event_id, row["import_id"], now)
            else:
                # Nahe Reportbuchung (Buchungstag weicht ab): Die Geldbewegung der Reportbuchung gilt; der Beleg
                # ergänzt Stück und Details. Dazu übernimmt seine Geldbewegung den Buchungstag der Reportbuchung,
                # sonst entstünde eine zweite Geldposition.
                text_aligned = self._align_income_to_text_target(connection, item, command.event_id)
                item = text_aligned if text_aligned is not item else self._align_cash_movement_to_target(connection, item, command.event_id)
                if target["kind"] != item.kind and not self._can_link_finanzreport_evidence(connection, item, command.event_id, target["kind"]):
                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Beleg passt nicht zur gewählten Buchung (Konto, Währung oder Betrag weichen ab)")
                self._link_complement(connection, item, command.event_id, row["import_id"], now)
            connection.execute(
                "UPDATE document_assignments SET status='assigned', assigned_by='manual', assigned_event_id=?, revision=revision+1, updated_at=? WHERE assignment_id=?",
                (command.event_id, now, command.assignment_id),
            )
            if not self._is_tax_information_candidate(item):
                # Gutschrift macht die Buchung zur Ertragsbuchung: passende offene Steuermitteilung nachziehen.
                self._auto_assign_tax_notices(connection, (command.event_id,), now)
            self._refresh_open_instrument_depots(connection, self._event_instruments(connection, (command.event_id,)))
            revision = self._bump_metadata_revision(connection, refresh_index_revision=False)
            self._refresh_touched_balance_index(connection, ((item, "link", command.event_id),), (), revision)
            self._refresh_unknown_purchase_series(connection, unknown_purchases_before, revision)
            self._record_manual_change(connection, revision, "document_assignment", command.assignment_id, "update",
                                       {"status": "open"}, {"status": "assigned", "event_id": command.event_id})
            updated = connection.execute("SELECT * FROM document_assignments WHERE assignment_id=?", (command.assignment_id,)).fetchone()
            return self._assignment_record(connection, updated, item)

    def _backfill_complement_assignments(self, connection) -> None:
        """V10-126: bestehende automatisch verknüpfte Zweitbelege als „zugeordnet“ in die Belegliste aufnehmen.

        Kandidat aus der gespeicherten Importvorschau; fehlt er, bleibt die Verknüpfung unverändert und erscheint
        nicht im Fenster (Rücknahme des Imports bleibt möglich)."""
        from portman_v10.infrastructure.preview_codec import decode_preview

        rows = connection.execute(
            "SELECT DISTINCT c.import_id,c.event_id,c.document_id,c.value_text,c.created_at FROM import_contributions c "
            "JOIN event_documents ed ON ed.event_id=c.event_id AND ed.document_id=c.document_id AND ed.source_role='complement' "
            "JOIN imports i ON i.import_id=c.import_id AND i.status='committed' "
            "WHERE c.field_name='evidence' AND c.action='link' ORDER BY c.created_at,c.import_id,c.event_id").fetchall()
        previews = {}
        for row in rows:
            try:
                candidate_id = json.loads(row["value_text"] or "{}").get("candidate_id")
            except ValueError:
                continue
            if not candidate_id:
                continue
            if row["import_id"] not in previews:
                stored = connection.execute("SELECT normalized_preview_json FROM import_previews WHERE import_id=?",
                                            (row["import_id"],)).fetchone()
                previews[row["import_id"]] = ({value.candidate_id: value for value in decode_preview(stored[0]).items}
                                              if stored and stored[0] else {})
            item = previews[row["import_id"]].get(candidate_id)
            if item is None or item.plugin_id not in _RELEASABLE_COMPLEMENT_PLUGINS or item.document_id != row["document_id"]:
                continue
            self._park_document_candidate(connection, item, row["import_id"], row["created_at"], assigned_event_id=row["event_id"])

    @staticmethod
    def _complement_release_blocker(connection, import_id, document_id, event_id) -> str | None:
        """Grund, warum ein Zweitbeleg nicht einzeln gelöst werden darf (abhängige Daten), sonst None."""
        if event_id is None or connection.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone() is None:
            return "Zugeordnete Buchung nicht gefunden"
        # Nachprüfung N3: Der Import, der die Buchung angelegt hat, ist zurückgenommen und kein anderer aktiver Beleg und
        # keine manuelle Angabe trägt sie mehr. Lösen ließe sie ohne Beleg und ohne Herkunft stehen; die Rücknahme des
        # Belegimports entfernt sie dagegen vollständig.
        inactive_creator = connection.execute(
            "SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id WHERE c.event_id=? "
            "AND c.field_name='event' AND c.action='create' AND i.status<>'committed' LIMIT 1", (event_id,)).fetchone()
        if inactive_creator and not connection.execute(
                "SELECT 1 FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id WHERE c.event_id=? "
                "AND NOT (c.import_id IS ? AND c.document_id IS ?) AND (c.source_kind='manual' OR i.status='committed') "
                "UNION ALL SELECT 1 FROM cash_flow_classifications WHERE event_id=? AND source_kind='manual' LIMIT 1",
                (event_id, import_id, document_id, event_id)).fetchone():
            return ("Die Buchung wird nur noch von diesem Beleg getragen (ihr Ursprungsimport ist zurückgenommen); "
                    "statt die Zuordnung zu lösen, den Import des Belegs zurücknehmen")
        created = [row["field_name"].split(":", 1)[1] for row in connection.execute(
            "SELECT field_name FROM import_contributions WHERE import_id=? AND document_id=? AND event_id=? "
            "AND action='create' AND field_name LIKE 'position:%'", (import_id, document_id, event_id))]
        for position_id in created:
            if connection.execute(
                    "SELECT 1 FROM import_contributions WHERE event_id=? AND field_name=? AND NOT (import_id IS ? AND document_id IS ?) LIMIT 1",
                    (event_id, f"position:{position_id}", import_id, document_id)).fetchone():
                return "Eine vom Beleg angelegte Position wird auch von einem anderen Beleg getragen"
            if connection.execute(
                    "SELECT 1 FROM sale_lot_allocations WHERE position_id=? UNION ALL SELECT 1 FROM lot_quantity_consumptions WHERE position_id=? "
                    "UNION ALL SELECT 1 FROM lot_allocations WHERE position_id=? UNION ALL SELECT 1 FROM opening_entries WHERE position_id=? LIMIT 1",
                    (position_id, position_id, position_id, position_id)).fetchone():
                return "Verkaufs- oder Tranchenzuordnung hängt an der Position; nur über die Rücknahme des Imports lösbar"
            if connection.execute(
                    "SELECT 1 FROM acquisition_lots l WHERE l.origin_position_id=? AND ("
                    "EXISTS (SELECT 1 FROM sale_lot_allocations s WHERE s.lot_id=l.lot_id) "
                    "OR EXISTS (SELECT 1 FROM lot_quantity_consumptions q WHERE q.lot_id=l.lot_id) "
                    "OR EXISTS (SELECT 1 FROM lot_allocations a WHERE a.lot_id=l.lot_id) "
                    "OR EXISTS (SELECT 1 FROM opening_entries o WHERE o.lot_id=l.lot_id) "
                    "OR EXISTS (SELECT 1 FROM corporate_action_lot_sources c WHERE c.lot_id=l.lot_id)) LIMIT 1",
                    (position_id,)).fetchone():
                return "Die Tranche des Kaufs ist bereits durch Verkauf, Umbuchung oder Kapitalmaßnahme verwendet"
        # Prüfbefund P2: Vom Beleg ergänzter Einstand bzw. ergänzte Gebühr einer inzwischen weiterverwendeten Tranche
        # sperrt das Lösen wie die Rücknahme (P1).
        lot_costs = connection.execute(
            "SELECT * FROM import_contributions WHERE import_id=? AND document_id=? AND event_id=? "
            "AND field_name LIKE 'lot_cost:%'", (import_id, document_id, event_id)).fetchall()
        blockers = SQLiteStore._lot_cost_rollback_blockers(connection, lot_costs)
        return blockers[0] if blockers else None

    @staticmethod
    def _restore_cash_booking(connection, field, contribution) -> bool:
        """4.73: Von einer Reportbuchung übernommenen Betrag/Tag zurücksetzen, sofern die Position noch diese Werte trägt.
        Gibt zurück, ob zurückgesetzt wurde (Nachprüfung N5: Revision des Vorgangs)."""
        position = connection.execute(
            "SELECT p.amount_decimal,p.effective_date,p.event_id,e.booking_date,e.value_date FROM positions p "
            "JOIN events e ON e.event_id=p.event_id WHERE p.position_id=?", (field.split(":", 1)[1],)).fetchone()
        if position is None or not contribution["previous_value_text"]:
            return False
        taken_over = json.loads(contribution["value_text"])
        # Prüfbefund P9: Beiträge vor P9 tragen keinen Buchungstag; dann bleibt der Vorgangstag unberührt. Ebenso
        # Beiträge vor N4 ohne Valuta.
        current = {"amount": position["amount_decimal"], "effective_date": position["effective_date"],
                   "booking_date": position["booking_date"], "value_date": position["value_date"]}
        if any(current[key] != value for key, value in taken_over.items()):
            return False
        previous = json.loads(contribution["previous_value_text"])
        connection.execute("UPDATE positions SET amount_decimal=?,effective_date=? WHERE position_id=?",
                           (previous["amount"], previous["effective_date"], field.split(":", 1)[1]))
        if "booking_date" in previous and "booking_date" in taken_over:
            connection.execute("UPDATE events SET booking_date=? WHERE event_id=?", (previous["booking_date"], position["event_id"]))
        if "value_date" in previous and "value_date" in taken_over:
            connection.execute("UPDATE events SET value_date=? WHERE event_id=?", (previous["value_date"], position["event_id"]))
        return True

    @staticmethod
    def _link_cash_booking(connection, import_id, event_id, document_id, position_id, now) -> None:
        """Nachprüfung N1: Ein weiterer Beleg (z. B. Kopie des Reports) trifft eine Geldposition, deren Betrag/Tag eine
        Reportbuchung übernommen hat (4.73), und bestätigt genau diese Werte. Er belegt dann auch das Feld
        ``cash_booking:<id>``; die Rücknahme des ersten Reports lässt die Werte stehen, solange er aktiv bleibt."""
        field = f"cash_booking:{position_id}"
        if connection.execute("SELECT 1 FROM import_contributions WHERE event_id=? AND field_name=? AND action='set' LIMIT 1",
                              (event_id, field)).fetchone() is None:
            return
        current = connection.execute(
            "SELECT p.amount_decimal,p.effective_date,e.booking_date,e.value_date FROM positions p JOIN events e ON e.event_id=p.event_id "
            "WHERE p.position_id=?", (position_id,)).fetchone()
        value = json.dumps({"amount": current["amount_decimal"], "effective_date": current["effective_date"],
                            "booking_date": current["booking_date"], "value_date": current["value_date"]}, sort_keys=True)
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
            "VALUES(?,?,?,?,'import','event',?,'link',?,?)", (uuid4().hex, import_id, event_id, document_id, field, value, now))

    def _release_complement(self, connection, import_id, document_id, event_id) -> None:
        """Nimmt genau die Beiträge eines Zweitbelegs an einer Buchung zurück (V10-126).

        Die Buchung und alle Beiträge anderer Belege bleiben; Felder werden nur zurückgesetzt, wenn sie noch den
        Wert dieses Belegs tragen und kein anderer Beleg dasselbe Feld belegt."""
        contributions = connection.execute(
            "SELECT * FROM import_contributions WHERE import_id=? AND document_id=? AND event_id=? ORDER BY created_at,contribution_id",
            (import_id, document_id, event_id)).fetchall()

        def carried_elsewhere(field):
            return connection.execute(
                "SELECT 1 FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id "
                "WHERE c.event_id=? AND c.field_name=? AND NOT (c.import_id IS ? AND c.document_id IS ?) "
                "AND (c.import_id IS NULL OR i.status='committed') LIMIT 1",
                (event_id, field, import_id, document_id)).fetchone() is not None

        for row in contributions:
            field = row["field_name"]
            if field == 'online_pdf_priority':
                from .online_precedence import restore
                restore(connection,row,(import_id,))
                continue
            if field.startswith("lot_cost:"):
                # Prüfbefund P2: Jeder Beleg nimmt nur seine eigene Ergänzung zurück – nur solange die Tranche noch
                # dessen Ergebnis trägt –, daher ohne ``carried_elsewhere``.
                self._restore_completed_lot(connection, field, [row])
                continue
            if row["action"] not in {"set", "create"} or carried_elsewhere(field):
                continue
            if field in {"kind", "original_text", "bank_reference", "counterparty", "purpose", "value_date"}:
                current = connection.execute(f"SELECT {field} FROM events WHERE event_id=?", (event_id,)).fetchone()
                if current is None or current[0] != row["value_text"]:
                    continue
                if field == "bank_reference":
                    connection.execute("UPDATE events SET bank_reference=?,reference_context=NULL WHERE event_id=?",
                                       (row["previous_value_text"], event_id))
                elif field in {"counterparty", "purpose"}:
                    key_reset = ",counterparty_key=NULL" if field == "counterparty" else ""
                    connection.execute(f"UPDATE events SET {field}=NULL,{field}_evidence_ids_json='[]'{key_reset} WHERE event_id=?", (event_id,))
                else:
                    connection.execute(f"UPDATE events SET {field}=? WHERE event_id=?", (row["previous_value_text"], event_id))
            elif field.startswith("component:"):
                component_id = field.split(":", 1)[1]
                component = connection.execute("SELECT amount_decimal,currency FROM event_components WHERE component_id=?", (component_id,)).fetchone()
                if component and f"{component['amount_decimal']}|{component['currency']}" == row["value_text"]:
                    connection.execute("DELETE FROM event_components WHERE component_id=?", (component_id,))
            elif field.startswith("cash_booking:"):
                self._restore_cash_booking(connection, field, row)
            elif field.startswith("position:"):
                # Die Tranche des Kaufs hängt per FK an der Stückposition und verschwindet mit ihr.
                connection.execute("DELETE FROM positions WHERE position_id=? AND event_id=?", (field.split(":", 1)[1], event_id))
        connection.execute("DELETE FROM import_contributions WHERE import_id=? AND document_id=? AND event_id=?",
                           (import_id, document_id, event_id))
        if not connection.execute("SELECT 1 FROM import_contributions WHERE event_id=? AND document_id=? LIMIT 1",
                                  (event_id, document_id)).fetchone():
            connection.execute("DELETE FROM event_documents WHERE event_id=? AND document_id=?", (event_id, document_id))
        if not connection.execute("SELECT 1 FROM import_contributions WHERE event_id=? AND import_id=? LIMIT 1",
                                  (event_id, import_id)).fetchone():
            # Weitere importgebundene Ableitungen dieses Belegimports an der Buchung.
            connection.execute("DELETE FROM event_instrument_attributions WHERE event_id=? AND import_id=?", (event_id, import_id))
            connection.execute("DELETE FROM cash_flow_classifications WHERE event_id=? AND source_kind='import' AND import_id=?", (event_id, import_id))
            connection.execute("DELETE FROM event_category_assignments WHERE event_id=? AND source_kind='rule' AND import_id=?", (event_id, import_id))
            connection.execute("DELETE FROM event_completeness_items WHERE event_id=? AND source_import_id=?", (event_id, import_id))
            connection.execute("UPDATE event_completeness_items SET resolved_by_import_id=NULL WHERE event_id=? AND resolved_by_import_id=?",
                               (event_id, import_id))
        self._refresh_event_completeness(connection, event_id)
        connection.execute("UPDATE events SET revision=revision+1 WHERE event_id=?", (event_id,))

    def release_document_assignments(self, command):
        """V10-126: Zuordnung ausgewählter oder aller Zweitbelege atomar lösen; die Belege werden wieder offen.

        Belege mit abhängigen Daten (z. B. verkaufte Tranche) bleiben zugeordnet und werden mit Grund gemeldet."""
        from portman_v10.application.contracts import DocumentAssignmentRelease

        now = datetime.now().astimezone().isoformat()
        with self.transaction() as connection:
            current = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if current != command.expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Die Daten haben sich inzwischen geändert; bitte neu laden")
            if command.all_assigned:
                rows = connection.execute(
                    "SELECT * FROM document_assignments WHERE status='assigned' AND (? IS NULL OR assigned_by=?) "
                    "ORDER BY created_at,assignment_id", (command.assigned_by, command.assigned_by)).fetchall()
            else:
                rows = []
                for assignment_id in dict.fromkeys(command.assignment_ids):
                    row = connection.execute("SELECT * FROM document_assignments WHERE assignment_id=?", (assignment_id,)).fetchone()
                    if row is None:
                        raise ApplicationError(ErrorCode.NOT_FOUND, "Beleg nicht gefunden")
                    if row["status"] != "assigned":
                        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur zugeordnete Belege können aufgelöst werden")
                    rows.append(row)
            released, retained = [], []
            for row in rows:
                blocker = self._complement_release_blocker(connection, row["import_id"], row["document_id"], row["assigned_event_id"])
                if blocker:
                    retained.append((row["assignment_id"], blocker))
                    continue
                self._release_complement(connection, row["import_id"], row["document_id"], row["assigned_event_id"])
                connection.execute(
                    "UPDATE document_assignments SET status='open',assigned_by=NULL,assigned_event_id=NULL,revision=revision+1,updated_at=? WHERE assignment_id=?",
                    (now, row["assignment_id"]))
                released.append(row)
            revision = current
            if released:
                revision = self._bump_metadata_revision(connection, refresh_index_revision=False)
                self._rebuild_balance_index(connection, revision)
                for row in released:
                    connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) VALUES(?, 'transaction', ?, ?)",
                                       (revision, row["assigned_event_id"], row["import_id"]))
                    self._record_manual_change(connection, revision, "document_assignment", row["assignment_id"], "update",
                                               {"status": "assigned", "event_id": row["assigned_event_id"]}, {"status": "open"})
            return DocumentAssignmentRelease(tuple(row["assignment_id"] for row in released), tuple(retained), revision)

    def refresh_document_assignments(self) -> dict:
        """„Vorschläge aktualisieren“: automatische Zuordnung für alle offenen Belege erneut gegen die vorhandenen Buchungen.

        Dieselben Regeln wie beim Import (eindeutig auf beiden Seiten); Mehrdeutiges bleibt offen mit Vorschlägen."""
        now = datetime.now().astimezone().isoformat()
        with self.transaction() as connection:
            dates = [row[0] for row in connection.execute(
                "SELECT match_date FROM document_assignments WHERE status='open' AND match_date IS NOT NULL")]
            open_before = connection.execute("SELECT count(*) FROM document_assignments WHERE status='open'").fetchone()[0]
            if not dates:
                return {"zugeordnet": 0, "offen": open_before}
            first = (date.fromisoformat(min(dates)) - timedelta(days=10)).isoformat()
            last = (date.fromisoformat(max(dates)) + timedelta(days=150)).isoformat()
            event_ids = tuple(row[0] for row in connection.execute(
                "SELECT event_id FROM events WHERE booking_date BETWEEN ? AND ? AND kind<>'opening_balance' ORDER BY booking_date,event_id",
                (first, last)))
            linked = self._auto_assign_open_documents(connection, event_ids, now) if event_ids else ()
            if linked:
                self._refresh_open_instrument_depots(connection, self._event_instruments(connection, tuple(event_id for _item, event_id in linked)))
                revision = self._bump_metadata_revision(connection, refresh_index_revision=False)
                self._rebuild_balance_index(connection, revision)
                for _item, event_id in linked:
                    connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) VALUES(?, 'transaction', ?, NULL)",
                                       (revision, event_id))
            open_after = connection.execute("SELECT count(*) FROM document_assignments WHERE status='open'").fetchone()[0]
            return {"zugeordnet": open_before - open_after, "offen": open_after}

    def dismiss_document_assignment(self, command: DismissDocumentAssignment) -> DocumentAssignment:
        now = datetime.now().astimezone().isoformat()
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM document_assignments WHERE assignment_id=?", (command.assignment_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Offener Beleg nicht gefunden")
            if row["revision"] != command.expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Der Beleg wurde zwischenzeitlich geändert; bitte neu laden")
            if row["status"] != "open":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nur offene Belege können verworfen werden")
            connection.execute("UPDATE document_assignments SET status='dismissed', revision=revision+1, updated_at=? WHERE assignment_id=?",
                               (now, command.assignment_id))
            revision = self._bump_metadata_revision(connection)
            self._record_manual_change(connection, revision, "document_assignment", command.assignment_id, "update",
                                       {"status": "open"}, {"status": "dismissed"})
            updated = connection.execute("SELECT * FROM document_assignments WHERE assignment_id=?", (command.assignment_id,)).fetchone()
            return self._assignment_record(connection, updated, self._decode_assignment_item(updated["candidate_json"]))

    @contextmanager
    def complement_preview_session(self) -> Iterator[None]:
        """Performance 14. November 2026: Ein Datenbanksnapshot je Prüfdurchlauf statt je Kandidat.

        Vorher kopierte jeder Ergänzungsprobelauf die gesamte Datenbank in den Speicher (bei 600 Kandidaten
        mehrere tausend Kopien). Jeder Probelauf wird per Savepoint vollständig zurückgerollt; die Kopie bleibt
        daher unverändert und kann innerhalb des Durchlaufs wiederverwendet werden. Verschachtelung ist erlaubt."""
        state = self._complement_snapshot
        state.depth = getattr(state, "depth", 0) + 1
        try:
            yield
        finally:
            state.depth -= 1
            if state.depth == 0:
                for name in ("connection", "reader"):
                    if getattr(state, name, None) is not None:
                        getattr(state, name).close()
                        setattr(state, name, None)

    @contextmanager
    def _review_reader(self) -> Iterator[sqlite3.Connection]:
        """Performance 14. November 2026: rein lesende Prüfhelfer teilen innerhalb eines Prüfdurchlaufs eine Verbindung.

        Jede neue Verbindung kostet rund 2,5 ms (Schema einlesen); die Prüfseite öffnete sonst tausende. Die Verbindung
        bleibt ohne Transaktion (Autocommit), sieht also stets den aktuellen Stand. Außerhalb einer Session wie bisher."""
        state = self._complement_snapshot
        if getattr(state, "depth", 0) > 0:
            if getattr(state, "reader", None) is None:
                state.reader = self.connect()
            if state.reader.in_transaction:
                state.reader.rollback()
            yield state.reader
            return
        connection = self.connect()
        try:
            yield connection
        finally:
            connection.close()

    def _complement_snapshot_connection(self) -> tuple[sqlite3.Connection, bool]:
        """Liefert (Snapshotverbindung, gehört dem Aufrufer). Innerhalb einer Session wird sie wiederverwendet."""
        state = self._complement_snapshot
        if getattr(state, "depth", 0) > 0 and getattr(state, "connection", None) is not None:
            return state.connection, False
        source = self.connect()
        connection = self._configure_connection(sqlite3.connect(":memory:", isolation_level=None))
        try:
            source.backup(connection)
        except BaseException:
            connection.close()
            raise
        finally:
            source.close()
        if getattr(state, "depth", 0) > 0:
            state.connection = connection
            return connection, False
        return connection, True

    def preview_complement_link(self, item, event_id: str, import_id: str) -> None:
        """Prüft dieselbe Ergänzungslogik wie der Commit auf einem temporären Datenbanksnapshot."""
        connection, owned = self._complement_snapshot_connection()
        try:
            connection.execute("SAVEPOINT preview_complement")
            try:
                item = self._align_income_to_text_target(connection, item, event_id)
                self._link_complement(connection, item, event_id, import_id, datetime.now().astimezone().isoformat())
            except Exception:
                connection.execute("ROLLBACK TO preview_complement")
                connection.execute("RELEASE preview_complement")
                raise
            connection.execute("ROLLBACK TO preview_complement")
            connection.execute("RELEASE preview_complement")
        finally:
            if owned:
                connection.close()

    def can_link_candidate(self, item, event_id: str, import_id: str) -> bool:
        """Prüft, ob der Commit die Ergänzung dieses Kandidaten an genau dieses Ereignis akzeptiert."""
        from portman_v10.application.contracts import ApplicationError

        try:
            self.validate_import_candidate_targets(item)
            self.preview_complement_link(item, event_id, import_id)
        except ApplicationError:
            return False
        return True

    @staticmethod
    def _is_tax_information_candidate(item) -> bool:
        # Parser 4.22: Steuermitteilungen zum (fiktiven) Fondsverkauf haben keine Ertragsbuchung als Ziel;
        # sie bleiben reine Information und werden weder ergänzt noch als offener Beleg abgelegt.
        # Parserauftrag 4.46 (Nutzerauftrag 20.11.2026): auch ING-Vorabpauschalen sind Steuerinformation am Instrument.
        # V10-142: ebenso die Baader-Vorabpauschale (Belastung nur erwartet, keine Bewegung aus dem Beleg).
        ing_advance = item.plugin_id in {"user.ing-wertpapiere", "baader.pdf"} and item.handler_id == "vorabpauschale"
        return ((item.plugin_id == "user.comdirect-ertraege" or ing_advance) and item.review_status == "information"
                and (item.handler_id != "verkauf_investmentfonds_steuer"
                     or dict(item.references).get("tax_notice_kind") == "SALE")
                and any(component.category == "tax_detail" for component in item.components))

    @staticmethod
    def _is_advance_tax_notice(item) -> bool:
        """V10-123: Vorabpauschale-Mitteilung ohne Geldbewegung (Steuer über Freistellungsauftrag gedeckt)."""
        return (SQLiteStore._is_tax_information_candidate(item) and item.handler_id == "vorabpauschale"
                and not any(movement.movement_type == "cash" for movement in item.movements))

    @staticmethod
    def _advance_tax_notice_ready(item) -> bool:
        dates = {component.tax_as_of for component in item.components if component.category == "tax_detail"}
        return len(set(item.instrument_ids)) == 1 and len(dates) == 1 and None not in dates

    def advance_tax_notice_ready(self, item) -> bool:
        return self._is_advance_tax_notice(item) and self._advance_tax_notice_ready(item)

    @staticmethod
    def _record_instrument_tax_notice(connection, item, import_id: str, now: str) -> None:
        """Speichert die Vorabpauschale als Steuerinformation je Instrument/Depot – ohne Buchung (Nutzerentscheidung V10-123)."""
        if connection.execute("SELECT 1 FROM instrument_tax_notices WHERE document_id=? AND candidate_id=? LIMIT 1",
                              (item.document_id, item.candidate_id)).fetchone():
            return  # V10-142: derselbe Beleg (gleicher Inhalt) in einem weiteren Import – Mitteilung schon gespeichert
        instrument_id = next(iter(set(item.instrument_ids)))
        details = tuple(component for component in item.components if component.category == "tax_detail")
        accrual = next(component.tax_as_of for component in details if component.tax_as_of)
        depots = SQLiteStore._document_depot_ids(connection, dict(item.references))
        if not depots:
            tax_accounts = {component.tax_account_id for component in details if component.tax_account_id}
            if len(tax_accounts) == 1:
                depots = {row[0] for row in connection.execute(
                    "SELECT account_id FROM accounts WHERE kind='position' AND account_id=?", (next(iter(tax_accounts)),))}
        tax_years = {component.tax_year for component in details if component.tax_year}
        components = [{"category": component.category, "kind": component.kind,
                       "amount": component.amount.text if component.amount is not None else None,
                       "currency": component.currency, "evidence_ids": list(component.source_evidence_ids)}
                      for component in item.components if component.category in {"tax", "tax_detail"}]
        connection.execute(
            "INSERT INTO instrument_tax_notices(notice_id,import_id,candidate_id,document_id,notice_kind,instrument_id,depot_account_id,"
            "tax_year,accrual_date,components_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (uuid4().hex, import_id, item.candidate_id, item.document_id, "ADVANCE_TAX", instrument_id,
             next(iter(depots)) if len(depots) == 1 else None,
             next(iter(tax_years)) if len(tax_years) == 1 else accrual.year, accrual.isoformat(),
             json.dumps(components, sort_keys=True), now))

    def get_tax_year_overview(self, tax_year: int, tax_subject_id: str | None = None, limit: int = 500):
        """V10-129: Steuerjahr nach Valuta der Abrechnung, ohne Valuta nach Buchungstag des Zuflusses (Nachprüfung N4,
        Nutzerentscheidung 7. Dezember 2026); Summen je Bestandteil exakt, fehlende Werte bleiben unbekannt.

        Mit Steuerbezug zählen nur Buchungen mit einer Position auf dessen Konten/Depots und Vorabpauschalen in dessen
        Depots. Summen laufen über alle Treffer; die Einzelliste ist auf `limit` begrenzt (truncated)."""
        from portman_v10.application.contracts import (
            AdvanceTaxEntry, TaxComponentValue, TaxMonthTotal, TaxNoticeEntry, TaxYearOverview, TaxYearStateEntry,
        )
        from portman_v10.application.tax_analysis import (infer_zero_exemption_for_advance, infer_zero_exemption_if_full_tax,
                                                          taxable_gross_components)
        from portman_v10.infrastructure.ing_loss_offset_addendum import advance_components_from_addenda

        if not 1900 <= tax_year <= 2100 or not 1 <= limit <= 2000:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ungültiges Steuerjahr oder ungültige Grenze")
        connection = self.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            account_ids = None
            if tax_subject_id is not None:
                if connection.execute("SELECT 1 FROM tax_subjects WHERE tax_subject_id=?", (tax_subject_id,)).fetchone() is None:
                    raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden")
                account_ids = tuple(row[0] for row in connection.execute(
                    "SELECT account_id FROM tax_subject_accounts WHERE tax_subject_id=? ORDER BY account_id", (tax_subject_id,)))
            if account_ids is not None and not account_ids:
                return TaxYearOverview(tax_year, tax_subject_id, (), (), (), False, revision)
            events = self._tax_year_events(connection, tax_year, account_ids)
            totals = {}
            months = {}

            def add(key, amount, month=None):
                targets = [totals]
                # Monatsansicht: Ertrag brutto, Steuern, verbrauchter Freistellungsauftrag, Steuer auf Vorabpauschalen.
                if month is not None and (key[0] in {"tax", "advance_tax"} or key[:2] in self._TAX_MONTH_OTHER_KEYS):
                    targets.append(months.setdefault(month, {}))
                for target in targets:
                    entry = target.setdefault(key, [[], 0, 0])
                    entry[1] += 1
                    if amount is None:
                        entry[2] += 1
                    else:
                        entry[0].append(amount)

            notices = []
            for row, components in events:
                # Gemeinsame, bankenunabhängige Ableitung für beide Steueransichten: im Beleg gespeicherte NULL-Werte
                # bleiben erhalten; nur die gelieferte Jahresansicht erhält 0, wenn KapESt und Soli zur vollen Basis passen.
                components = infer_zero_exemption_if_full_tax(components)
                month = int(row["tax_day"][5:7])
                # Baader B7: Summen „Ertrag brutto“ ohne Leistung aus dem steuerlichen Einlagekonto; die Einzelmitteilung
                # zeigt weiter den belegten Bruttobetrag.
                for value in taxable_gross_components(components):
                    if value.subtype in _TAX_RATE_KINDS:
                        continue
                    add((value.component_type, value.subtype, value.currency), value.amount.text if value.amount else None, month)
                if len(notices) < limit:
                    instruments = tuple(sorted({item[0] for item in connection.execute(
                        "SELECT instrument_id FROM positions WHERE event_id=? AND instrument_id IS NOT NULL "
                        "UNION SELECT instrument_id FROM event_instrument_attributions WHERE event_id=?",
                        (row["event_id"], row["event_id"]))}))
                    accounts = tuple(item[0] for item in connection.execute(
                        "SELECT DISTINCT account_id FROM positions WHERE event_id=? ORDER BY account_id", (row["event_id"],)))
                    documents = tuple(item[0] for item in connection.execute(
                        "SELECT document_id FROM event_documents WHERE event_id=? ORDER BY source_role DESC,document_id", (row["event_id"],)))
                    notices.append(TaxNoticeEntry(row["event_id"], date.fromisoformat(row["tax_day"]), row["kind"],
                                                  row["original_text"] or row["kind"], instruments, accounts, documents, components))
            advance_clause, advance_params = "", [tax_year]
            if account_ids is not None:
                advance_clause = " AND depot_account_id IN (" + ",".join("?" for _ in account_ids) + ")"
                advance_params.extend(account_ids)
            advance = []
            for row in connection.execute(
                    "SELECT notice_id,instrument_id,depot_account_id,accrual_date,document_id,components_json FROM instrument_tax_notices "
                    "WHERE tax_year=?" + advance_clause + " ORDER BY accrual_date,notice_id", advance_params):
                values = []
                components = advance_components_from_addenda(connection, row["notice_id"], json.loads(row["components_json"]))
                for item in infer_zero_exemption_for_advance(components):
                    component_type = "advance_tax" if item.get("category") == "tax" else "advance_detail"
                    amount = item.get("amount")
                    values.append(TaxComponentValue(component_type, item.get("kind"), item.get("currency"),
                                                    ExactValue(amount) if amount is not None else None, bool(item.get("derived"))))
                    if item.get("kind") in _TAX_RATE_KINDS:
                        continue
                    add((component_type, item.get("kind"), item.get("currency")), amount,
                        int(row["accrual_date"][5:7]) if row["accrual_date"] else None)
                advance.append(AdvanceTaxEntry(row["notice_id"], row["instrument_id"], row["depot_account_id"],
                                               date.fromisoformat(row["accrual_date"]) if row["accrual_date"] else None,
                                               row["document_id"], tuple(values)))
            total_rows = _tax_total_rows(totals)
            month_rows = tuple(TaxMonthTotal(month, _tax_total_rows(bucket)) for month, bucket in sorted(months.items()))
            # Letzter Jahresstand laut Bank je Steuerkonto (übernommene Importe; kumuliert, nie summiert).
            state_clause, state_params = "", [tax_year]
            if account_ids is not None:
                state_clause = " AND s.tax_account_id IN (" + ",".join("?" for _ in account_ids) + ")"
                state_params.extend(account_ids)
            latest_states = {}
            for row in connection.execute(
                    "SELECT s.* FROM tax_year_states s JOIN imports i ON i.import_id=s.import_id AND i.status='committed' "
                    "WHERE s.tax_year=?" + state_clause + " ORDER BY s.as_of,s.created_at,s.state_id", state_params):
                latest_states[row["tax_account_id"]] = row
            checks, checked = self._tax_state_checks(connection, tax_year, account_ids)
            pot_checks, pot_checked = self._foreign_tax_pot_checks(connection, tax_year, account_ids)
            checks += pot_checks
            checked += pot_checked
            checks += self._tax_booking_checks(connection, notices)
            if tax_subject_id is not None:
                checks += self._zero_order_checks(connection, tax_subject_id, tax_year, notices, advance)
            bank_states = tuple(TaxYearStateEntry(
                row["tax_account_id"], date.fromisoformat(row["as_of"]) if row["as_of"] else None, row["document_id"], row["currency"],
                tuple((key, ExactValue(value)) for key, value in sorted(json.loads(row["values_json"]).items())))
                for row in latest_states.values())
            return TaxYearOverview(tax_year, tax_subject_id, tuple(total_rows), tuple(notices), tuple(advance),
                                   len(events) > limit, revision, bank_states, tuple(checks), checked, month_rows)

        finally:
            connection.close()

    def _tax_year_events(self, connection, tax_year: int, account_ids):
        """Steuerbelege des Jahres (Valuta, sonst Buchungstag) mit ihren Steuerbestandteilen; gemeinsame Grundlage von
        get_tax_year_overview und get_tax_by_instrument. ``account_ids`` None = alle Konten."""
        from portman_v10.application.contracts import TaxComponentValue

        first, last = f"{tax_year:04d}-01-01", f"{tax_year:04d}-12-31"
        account_clause, params = "", [first, last]
        if account_ids is not None:
            account_clause = (" AND EXISTS (SELECT 1 FROM positions sp WHERE sp.event_id=e.event_id AND sp.account_id IN ("
                              + ",".join("?" for _ in account_ids) + "))")
            params.extend(account_ids)
        events = connection.execute(
            "SELECT e.event_id,COALESCE(e.value_date,e.booking_date) AS tax_day,e.kind,e.original_text FROM events e "
            "WHERE COALESCE(e.value_date,e.booking_date) BETWEEN ? AND ? "
            "AND EXISTS (SELECT 1 FROM event_components c WHERE c.event_id=e.event_id AND c.component_type IN ('tax','other'))"
            # Baader-Neuabrechnung (12.12.2026): eine per Storno verknüpfte Originalabrechnung ist aufgehoben; ihre Steuern und
            # Erträge zählen nicht mehr (die Stornobuchung selbst trägt keine Steuerbestandteile).
            " AND NOT EXISTS (SELECT 1 FROM dividend_reversal_links r WHERE r.original_event_id=e.event_id)"
            + account_clause + " ORDER BY tax_day,e.event_id", params).fetchall()
        # Nutzerentscheidung 20.11.2026: Steuerbezug ohne Kirchensteuerpflicht → fehlende KiSt gilt als 0 (manuell).
        no_church_tax_accounts = {row[0] for row in connection.execute(
            "SELECT a.account_id FROM tax_subject_accounts a JOIN tax_subjects s ON s.tax_subject_id=a.tax_subject_id "
            "WHERE s.no_church_tax=1")}
        subject_accounts = {row[0] for row in connection.execute("SELECT account_id FROM tax_subject_accounts")}
        result = []
        for row in events:
            components = tuple(TaxComponentValue(
                item["component_type"], item["component_subtype"], item["currency"],
                ExactValue(item["amount_decimal"]) if item["amount_decimal"] is not None else None)
                for item in connection.execute(
                    "SELECT component_type,component_subtype,currency,amount_decimal FROM event_components "
                    "WHERE event_id=? AND component_type IN ('tax','other','gross') ORDER BY component_type,component_subtype,component_id",
                    (row["event_id"],)))
            capital_gains_tax = next((value for value in components
                                      if value.component_type == "tax" and value.subtype == "CAPITAL_GAINS_TAX"), None)
            # Prüfbefund B10: nur neben belegter KapSt, in deren Währung, und nur wenn alle Steuerbezugs-Konten des
            # Vorgangs keine Kirchensteuerpflicht haben; als abgeleitet gekennzeichnet.
            if (no_church_tax_accounts and capital_gains_tax is not None
                    and not any(value.component_type == "tax" and value.subtype == "CHURCH_TAX" for value in components)):
                event_accounts = {item[0] for item in connection.execute(
                    "SELECT DISTINCT account_id FROM positions WHERE event_id=?", (row["event_id"],))} & subject_accounts
                if event_accounts and event_accounts <= no_church_tax_accounts:
                    components = (*components, TaxComponentValue("tax", "CHURCH_TAX", capital_gains_tax.currency,
                                                                 ExactValue("0"), derived=True))
            if any(value.component_type == "other" and value.subtype == "creditable_foreign_tax" and value.amount is None
                   for value in components):
                derived_foreign_tax = self._creditable_foreign_tax_from_state(connection, row["event_id"])
                if derived_foreign_tax is not None:
                    components = tuple(
                        TaxComponentValue("other", "creditable_foreign_tax", value.currency or "EUR", ExactValue(derived_foreign_tax),
                                          derived=True)
                        if value.component_type == "other" and value.subtype == "creditable_foreign_tax" and value.amount is None
                        else value for value in components)
            result.append((row, components))
        return result

    @staticmethod
    def _creditable_foreign_tax_from_state(connection, event_id: str) -> str | None:
        """comdirect C2 (11.12.2026): anrechenbare ausländische Quellensteuer einer Steuermitteilung, die keine eigene Zeile
        druckt, aus ihrem eigenen Jahresstand vor/nach: Zuwachs „angerechnet“ + Zuwachs des Topfs „anrechenbar“ (den die Bank
        negativ führt), also Δangerechnet − ΔTopf. Umbuchungen Topf → angerechnet heben sich auf. Nur bei genau einem Stand
        der Belege des Vorgangs mit allen vier Werten und nicht negativem Ergebnis; sonst unbekannt."""
        documents = tuple(item[0] for item in connection.execute("SELECT document_id FROM event_documents WHERE event_id=?", (event_id,)))
        if not documents:
            return None
        states = connection.execute(
            "SELECT s.values_json FROM tax_year_states s JOIN imports i ON i.import_id=s.import_id AND i.status='committed' "
            "WHERE s.document_id IN (" + ",".join("?" for _ in documents) + ")", documents).fetchall()
        if len(states) != 1:
            return None
        values = json.loads(states[0][0])
        keys = ("creditable_foreign_tax_before", "creditable_foreign_tax_after", "credited_foreign_tax_before", "credited_foreign_tax_after")
        if any(values.get(key) is None for key in keys):
            return None
        pot_before, pot_after, credited_before, credited_after = (Decimal(values[key]) for key in keys)
        result = (credited_after - credited_before) - (pot_after - pot_before)
        return canonical_decimal(format(result, "f")) if result >= 0 else None

    def get_tax_by_instrument(self, tax_year: int, tax_subject_id: str | None = None):
        """V10-230 Stufe 3: Steuerbestandteile je Wertpapier, aus denselben Belegen und Regeln wie get_tax_year_overview.

        Ein Vorgang zählt beim Wertpapier, wenn er genau eines nennt (Position oder Zuordnung); mit mehreren Wertpapieren
        steht er unter „mehrere“, ohne Wertpapier unter „ohne“ – nie geschätzt aufgeteilt. Vorabpauschalen zählen beim
        Wertpapier ihrer Steuerinformation. Summen exakt, fehlende Werte unbekannt (nie 0)."""
        from portman_v10.application.contracts import TaxByInstrument, TaxInstrumentRow
        from portman_v10.application.tax_analysis import (infer_zero_exemption_for_advance, infer_zero_exemption_if_full_tax,
                                                          taxable_gross_components)

        if not 1900 <= tax_year <= 2100:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ungültiges Steuerjahr")
        connection = self.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            account_ids = None
            if tax_subject_id is not None:
                if connection.execute("SELECT 1 FROM tax_subjects WHERE tax_subject_id=?", (tax_subject_id,)).fetchone() is None:
                    raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden")
                account_ids = tuple(row[0] for row in connection.execute(
                    "SELECT account_id FROM tax_subject_accounts WHERE tax_subject_id=? ORDER BY account_id", (tax_subject_id,)))
                if not account_ids:
                    return TaxByInstrument(tax_year, tax_subject_id, (), revision)
            buckets: dict[tuple[str, str | None], dict] = {}
            counts: dict[tuple[str, str | None], list[int]] = {}

            def add(group_key, key, amount):
                entry = buckets.setdefault(group_key, {}).setdefault(key, [[], 0, 0])
                entry[1] += 1
                if amount is None:
                    entry[2] += 1
                else:
                    entry[0].append(amount)

            for row, components in self._tax_year_events(connection, tax_year, account_ids):
                instruments = sorted({item[0] for item in connection.execute(
                    "SELECT instrument_id FROM positions WHERE event_id=? AND instrument_id IS NOT NULL "
                    "UNION SELECT instrument_id FROM event_instrument_attributions WHERE event_id=?",
                    (row["event_id"], row["event_id"]))})
                group_key = (("instrument", instruments[0]) if len(instruments) == 1
                             else ("multiple", None) if instruments else ("none", None))
                counts.setdefault(group_key, [0, 0])[0] += 1
                for value in taxable_gross_components(infer_zero_exemption_if_full_tax(components)):
                    if value.subtype in _TAX_RATE_KINDS:
                        continue
                    add(group_key, (value.component_type, value.subtype, value.currency), value.amount.text if value.amount else None)
            advance_clause, advance_params = "", [tax_year]
            if account_ids is not None:
                advance_clause = " AND depot_account_id IN (" + ",".join("?" for _ in account_ids) + ")"
                advance_params.extend(account_ids)
            for row in connection.execute(
                    "SELECT instrument_id,components_json FROM instrument_tax_notices WHERE tax_year=?" + advance_clause,
                    advance_params):
                group_key = ("instrument", row["instrument_id"])
                counts.setdefault(group_key, [0, 0])[1] += 1
                buckets.setdefault(group_key, {})
                for item in infer_zero_exemption_for_advance(json.loads(row["components_json"])):
                    if item.get("kind") in _TAX_RATE_KINDS:
                        continue
                    component_type = "advance_tax" if item.get("category") == "tax" else "advance_detail"
                    add(group_key, (component_type, item.get("kind"), item.get("currency")), item.get("amount"))
            order = {"instrument": 0, "multiple": 1, "none": 2}
            rows = tuple(TaxInstrumentRow(group, instrument_id, _tax_total_rows(buckets.get((group, instrument_id), {})),
                                          *counts[(group, instrument_id)])
                         for group, instrument_id in sorted(counts, key=lambda key: (order[key[0]], key[1] or "")))
            return TaxByInstrument(tax_year, tax_subject_id, rows, revision)
        finally:
            connection.close()

    _TAX_MONTH_OTHER_KEYS = frozenset({("other", "gross_income"), ("other", "exemption_order_used"),
                                       ("other", "issuer_withheld_capital_gains_tax"),
                                       ("other", "issuer_withheld_solidarity_surcharge")})

    _STATE_CHAIN = (("exemption_available", "verfügbarer Freistellungsauftrag"), ("capital_gains_tax", "einbehaltene Kapitalertragsteuer"),
                    ("solidarity_surcharge", "einbehaltener Solidaritätszuschlag"), ("church_tax", "einbehaltene Kirchensteuer"),
                    ("other_balance", "Verrechnungssaldo sonstige"), ("stock_balance", "Verrechnungssaldo Aktien"))

    @staticmethod
    def _tax_state_checks(connection, tax_year, account_ids):
        """V10-148: Stand „vor“ jeder Mitteilung = Stand „nach“ der vorigen (je Steuerkonto und Jahr). Abweichung → vermutlich
        fehlende Mitteilung. Mitteilungen desselben Tages werden in die Reihenfolge gebracht, die die Kette schließt."""
        from portman_v10.application.contracts import TaxCheck

        clause, params = "", [tax_year]
        if account_ids is not None:
            if not account_ids:
                return [], 0
            clause = " AND s.tax_account_id IN (" + ",".join("?" for _ in account_ids) + ")"
            params.extend(account_ids)
        rows = connection.execute(
            "SELECT s.* FROM tax_year_states s JOIN imports i ON i.import_id=s.import_id AND i.status='committed' "
            "WHERE s.tax_year=? AND s.as_of IS NOT NULL" + clause + " ORDER BY s.tax_account_id,s.as_of,s.created_at,s.state_id",
            params).fetchall()
        # Ein Freistellungsauftrag gilt je Bank/Inhaber: Mitteilungen über Depot und Geldkonto bilden eine gemeinsame Kette
        # (Steuerbezug); ohne Steuerbezug je Konto.
        subject_of = {row[0]: row[1] for row in connection.execute("SELECT account_id,tax_subject_id FROM tax_subject_accounts")}
        groups = {}
        for row in rows:
            key = subject_of.get(row["tax_account_id"]) or row["tax_account_id"]
            groups.setdefault(key, []).append((row, json.loads(row["values_json"])))
        checks = []
        def key_of(values, side):
            return tuple(canonical_decimal(values[f"{key}_{side}"]) if values.get(f"{key}_{side}") is not None else None
                         for key, _label in SQLiteStore._STATE_CHAIN)

        for states in groups.values():
            remaining = list(states)
            after_keys = {key_of(values, "after") for _row, values in remaining}
            current = None
            while remaining:
                if current is None:
                    # Anfang: Mitteilung, deren Stand „vor“ keiner anderen als „nach“ folgt. Die Bank verarbeitet nicht in der
                    # Reihenfolge des Zuflusses (Vorabpauschalen mit Zufluss 02.01. nach einer Ausschüttung vom 15.01.).
                    chosen = next((entry for entry in remaining if key_of(entry[1], "before") not in after_keys), remaining[0])
                else:
                    wanted = key_of(current[1], "after")
                    chosen = next((entry for entry in remaining if key_of(entry[1], "before") == wanted), None)
                    if chosen is None:
                        # Keine Fortsetzung: nächste Mitteilung nach Datum, die selbst keinen Vorgänger in der Restmenge hat.
                        rest_after = {key_of(values, "after") for _row, values in remaining}
                        chosen = next((entry for entry in remaining if key_of(entry[1], "before") not in rest_after), remaining[0])
                        differences = [(label, current[1].get(f"{key}_after"), chosen[1].get(f"{key}_before"))
                                       for key, label in SQLiteStore._STATE_CHAIN
                                       if current[1].get(f"{key}_after") is not None and chosen[1].get(f"{key}_before") is not None
                                       and compare_decimal_text(current[1][f"{key}_after"], chosen[1][f"{key}_before"]) != 0]
                        explanation = SQLiteStore._explain_state_gap(connection, account_ids, current, chosen) if differences else None
                        if differences and explanation:
                            event_id, text = explanation
                            checks.append(TaxCheck(
                                "explained", date.fromisoformat(chosen[0]["as_of"]),
                                f"Zwischen den Mitteilungen vom {current[0]['as_of']} und {chosen[0]['as_of']}: {text}",
                                (current[0]["document_id"], chosen[0]["document_id"]), event_id))
                        elif differences:
                            label, after, before = differences[0]
                            delta = sum_decimal_text([before, ("-" + after) if not after.startswith("-") else after.lstrip("-")])
                            checks.append(TaxCheck(
                                "gap", date.fromisoformat(chosen[0]["as_of"]),
                                f"Zwischen den Mitteilungen vom {current[0]['as_of']} und {chosen[0]['as_of']} fehlt vermutlich ein Beleg: "
                                f"{label} nach der früheren {after}, vor der späteren {before} (Differenz {delta})"
                                + (f"; außerdem {len(differences) - 1} weitere Werte" if len(differences) > 1 else "") + ".",
                                (current[0]["document_id"], chosen[0]["document_id"])))
                remaining.remove(chosen)
                current = chosen
        return checks, len(rows)

    @staticmethod
    def _foreign_tax_pot_checks(connection, tax_year, account_ids):
        """Kette des Quellensteuertopfs laut Bank (z. B. Baader, die keine kumulierten Jahresstände druckt): Stand „vor“ jeder
        Mitteilung = Stand „nach“ der vorigen; der Topf beginnt jedes Jahr bei null. Abweichung → vermutlich fehlender Beleg."""
        from portman_v10.application.contracts import TaxCheck

        clause, params = "", [tax_year]
        if account_ids is not None:
            if not account_ids:
                return [], 0
            marks = ",".join("?" for _ in account_ids)
            clause = " AND (l.account_id IN (" + marks + ") OR l.depot_account_id IN (" + marks + "))"
            params.extend([*account_ids, *account_ids])
        rows = connection.execute(
            "SELECT l.bank,l.as_of,l.document_id,l.pots_json FROM loss_offset_statements l JOIN imports i ON i.import_id=l.import_id "
            "AND i.status='committed' WHERE l.tax_year=? AND l.as_of IS NOT NULL" + clause + " ORDER BY l.as_of,l.created_at,l.record_id",
            params).fetchall()
        groups = {}
        for row in rows:
            pot = next((pot for pot in json.loads(row["pots_json"]) if pot.get("pot") == "CREDITED_FOREIGN_TAX"
                        and pot.get("before") is not None and pot.get("after") is not None), None)
            if pot is not None:
                groups.setdefault(row["bank"], []).append((row, canonical_decimal(pot["before"]), canonical_decimal(pot["after"])))
        checks, count = [], 0
        for entries in groups.values():
            count += len(entries)
            remaining, current, previous = list(entries), canonical_decimal("0"), None
            while remaining:
                # Mitteilungen desselben Tages verarbeitet die Bank nicht zwingend in Belegreihenfolge: passende Fortsetzung zuerst.
                chosen = next((entry for entry in remaining if compare_decimal_text(entry[1], current) == 0), None)
                if chosen is None:
                    chosen = remaining[0]
                    delta = sum_decimal_text([chosen[1], current[1:] if current.startswith("-") else "-" + current])
                    where = (f"zwischen den Mitteilungen vom {previous[0]['as_of']} und {chosen[0]['as_of']}" if previous
                             else f"vor der ersten Mitteilung vom {chosen[0]['as_of']}")
                    checks.append(TaxCheck(
                        "gap", date.fromisoformat(chosen[0]["as_of"]),
                        f"Quellensteuertopf {where}: fehlt vermutlich ein Beleg; Stand laut Kette {current}, "
                        f"laut Mitteilung vorher {chosen[1]} (Differenz {delta}).",
                        tuple(document for document in ((previous[0]["document_id"] if previous else None), chosen[0]["document_id"])
                              if document)))
                remaining.remove(chosen)
                current, previous = chosen[2], chosen
        return checks, count

    @staticmethod
    def _explain_state_gap(connection, account_ids, previous, following):
        """Lücke ohne Steuermitteilung erklärbar: Zinsabschlüsse stehen nur im Finanzreport. Erklärt, wenn die Kapitalertragsteuer
        der Buchungen im Zeitraum genau der Veränderung entspricht, oder – ohne Steuer – eine Zinsgutschrift dem verbrauchten
        Freistellungsauftrag entspricht. Liefert (Buchung, Text) oder None."""
        after, before = previous[1], following[1]

        def delta(key):
            if after.get(f"{key}_after") is None or before.get(f"{key}_before") is None:
                return None
            return sum_decimal_text([before[f"{key}_before"], "-" + after[f"{key}_after"].lstrip("-")]
                                    if not after[f"{key}_after"].startswith("-") else [before[f"{key}_before"], after[f"{key}_after"].lstrip("-")])

        start, end = sorted((previous[0]["as_of"], following[0]["as_of"]))
        clause, params = "", [start, end]
        if account_ids:
            clause = " AND p.account_id IN (" + ",".join("?" for _ in account_ids) + ")"
            params.extend(account_ids)
        notice_documents = {row[0] for row in connection.execute("SELECT document_id FROM tax_year_states")}
        rows = connection.execute(
            "SELECT DISTINCT e.event_id,e.booking_date,e.original_text,p.amount_decimal FROM events e JOIN positions p ON p.event_id=e.event_id "
            "WHERE e.booking_date BETWEEN ? AND ? AND p.instrument_id IS NULL AND p.amount_decimal IS NOT NULL" + clause
            + " ORDER BY e.booking_date,e.event_id", params).fetchall()
        candidates = []
        for row in rows:
            documents = {item[0] for item in connection.execute("SELECT document_id FROM event_documents WHERE event_id=?", (row["event_id"],))}
            if documents & notice_documents:
                continue  # Buchung einer Steuermitteilung ist bereits Teil der Kette
            taxes = {item[0]: item[1] for item in connection.execute(
                "SELECT component_subtype,amount_decimal FROM event_components WHERE event_id=? AND component_type='tax'", (row["event_id"],))}
            interest = bool(re.search(r"Zinsen|Abschluss", row["original_text"] or "", re.I))
            if taxes or interest:
                candidates.append((row, taxes, interest))
        cgt_delta = delta("capital_gains_tax")
        if cgt_delta is not None and compare_decimal_text(cgt_delta, "0") > 0:
            for row, taxes, _interest in candidates:
                if taxes.get("CAPITAL_GAINS_TAX") is not None and compare_decimal_text(taxes["CAPITAL_GAINS_TAX"], cgt_delta) == 0:
                    return row["event_id"], (f"Veränderung durch die Buchung vom {row['booking_date']} erklärt (Kapitalertragsteuer "
                                             f"{cgt_delta}, z. B. Zinsabschluss ohne eigene Steuermitteilung).")
        fsa_delta = delta("exemption_available")
        if (fsa_delta is not None and compare_decimal_text(fsa_delta, "0") < 0
                and (cgt_delta is None or compare_decimal_text(cgt_delta, "0") == 0)):
            used = fsa_delta.lstrip("-")
            for row, _taxes, interest in candidates:
                if interest and compare_decimal_text(row["amount_decimal"], used) == 0:
                    return row["event_id"], (f"Verbrauch {used} des Freistellungsauftrags durch die Zinsgutschrift vom "
                                             f"{row['booking_date']} erklärt (ohne eigene Steuermitteilung).")
        return None

    @staticmethod
    def _zero_order_checks(connection, tax_subject_id, tax_year, notices, advance):
        """Baader B5 (11.12.2026): Gilt ganzjährig ein Freistellungsauftrag über 0 €, darf kein Beleg einen Verbrauch > 0
        ausweisen. Ein solcher Beleg ist ein Prüfhinweis (Auftrag oder Beleg prüfen), keine Korrektur."""
        from portman_v10.application.contracts import ExemptionOrder, TaxCheck
        from portman_v10.application.tax_analysis import zero_order_covers_year

        row = connection.execute(
            "SELECT valid_from,valid_to,amount_decimal,revision FROM exemption_orders WHERE tax_subject_id=? AND tax_year=? "
            "ORDER BY revision DESC LIMIT 1", (tax_subject_id, tax_year)).fetchone()
        if row is None:
            return []
        order = ExemptionOrder(tax_subject_id, tax_year, date.fromisoformat(row["valid_from"]),
                               date.fromisoformat(row["valid_to"]) if row["valid_to"] else None, ExactValue(row["amount_decimal"]),
                               row["revision"])
        if not zero_order_covers_year(order, tax_year, min(date(tax_year, 12, 31), date.today())):
            return []

        def used(components):
            return [value.amount.text for value in components if value.component_type == "other"
                    and value.subtype == "exemption_order_used" and value.amount is not None
                    and compare_decimal_text(value.amount.text, "0") > 0]

        checks = []
        for notice in notices:
            for amount in used(notice.components):
                checks.append(TaxCheck(
                    "zero_order_used", notice.booking_date,
                    f"Beleg vom {notice.booking_date.isoformat()} weist {amount} € Freistellungsverbrauch aus, obwohl ganzjährig "
                    "ein Freistellungsauftrag über 0 € gilt – Auftrag oder Beleg prüfen.", notice.document_ids, notice.event_id))
        for entry in advance:
            for amount in used(entry.components):
                checks.append(TaxCheck(
                    "zero_order_used", entry.accrual_date,
                    f"Vorabpauschale weist {amount} € Freistellungsverbrauch aus, obwohl ganzjährig ein Freistellungsauftrag über "
                    "0 € gilt – Auftrag oder Beleg prüfen.", (entry.document_id,) if entry.document_id else ()))
        return checks

    @staticmethod
    def _tax_booking_checks(connection, notices):
        """V10-148: Gutschrift der Buchung = Ertrag brutto − abgeführte Steuern laut Mitteilung (nur bei vollständigen Werten)."""
        from portman_v10.application.contracts import TaxCheck

        checks = []
        for notice in notices:
            values = {(value.component_type, value.subtype): value.amount for value in notice.components}
            gross, withheld = values.get(("other", "gross_income")), values.get(("other", "actually_withheld_tax"))
            if gross is None or withheld is None:
                continue
            cash = connection.execute("SELECT amount_decimal FROM positions WHERE event_id=? AND instrument_id IS NULL AND amount_decimal IS NOT NULL",
                                      (notice.event_id,)).fetchall()
            if len(cash) != 1:
                continue
            expected = sum_decimal_text([gross.text, "-" + withheld.text.lstrip("-")])
            if compare_decimal_text(cash[0][0], expected) != 0:
                checks.append(TaxCheck(
                    "booking_mismatch", notice.booking_date,
                    f"Buchung vom {notice.booking_date.isoformat()}: gutgeschrieben {cash[0][0]}, laut Mitteilung brutto {gross.text} − "
                    f"abgeführt {withheld.text.lstrip('-')} = {expected}.", notice.document_ids, notice.event_id))
        return checks

    def list_instrument_tax_notices(self, instrument_id: str | None = None):
        """Steuerinformationen je Instrument/Depot (V10-123); Grundlage der Auswertung V10-125."""
        from portman_v10.infrastructure.ing_loss_offset_addendum import advance_components_from_addenda

        connection = self.connect()
        try:
            sql = ("SELECT notice_id,notice_kind,instrument_id,depot_account_id,tax_year,accrual_date,components_json,document_id,import_id "
                   "FROM instrument_tax_notices")
            params: tuple = ()
            if instrument_id:
                sql += " WHERE instrument_id=?"
                params = (instrument_id,)
            return tuple(dict(row, components=advance_components_from_addenda(connection, row["notice_id"], json.loads(row["components_json"])))
                         for row in connection.execute(sql + " ORDER BY accrual_date,notice_id", params))
        finally:
            connection.close()

    @staticmethod
    def _tax_information_target_ids(connection, item) -> tuple[str, ...]:
        """Ertragsbuchungen, an die eine Steuermitteilung ihre Steuerdetails ergänzen darf (V10-123).

        Gleiches Instrument (Zuordnung V10-121), Depot laut Depotnummer des Belegs bzw. über das Steuerkonto,
        Buchungstag am Zuflusstag oder bis zehn Tage danach (Fremdwährungserträge bucht comdirect später).
        Gibt es Treffer am Zuflusstag selbst, zählen nur diese.
        """
        details = tuple(component for component in item.components if component.category == "tax_detail")
        instruments = tuple(dict.fromkeys(item.instrument_ids))
        accounts = {component.tax_account_id for component in details}
        dates = {component.tax_as_of for component in details}
        if (details and len(instruments) == 1 and instruments[0] and accounts == {None} and len(dates) == 1 and None not in dates
                and not SQLiteStore._document_depot_ids(connection, dict(item.references))):
            # Nutzerentscheidung 14. November 2026: Beleg ohne Depotnummer nur bei eindeutigem, exaktem Treffer zuordnen.
            return SQLiteStore._tax_notice_targets_without_depot(connection, item, details, instruments[0], next(iter(dates)))
        if (not details or len(instruments) != 1 or not next(iter(instruments), None)
                or len(accounts) != 1 or None in accounts or len(dates) != 1 or None in dates):
            return ()
        tax_account_id = next(iter(accounts))
        tax_day = next(iter(dates))
        tax_date = tax_day.isoformat()
        account = connection.execute("SELECT kind FROM accounts WHERE account_id=?", (tax_account_id,)).fetchone()
        if account is None or account["kind"] not in {"position", "cash"}:
            return ()
        document_depots = SQLiteStore._document_depot_ids(connection, dict(item.references))
        if account["kind"] == "position":
            depot_ids = {tax_account_id}
        else:
            depot_ids = {row[0] for row in connection.execute(
                "SELECT DISTINCT depot_account_id FROM depot_cash_account_links WHERE cash_account_id=? "
                "AND role IN ('income_credit','settlement') AND (valid_from IS NULL OR valid_from<=?) "
                "AND (valid_to IS NULL OR valid_to>=?) ORDER BY depot_account_id",
                (tax_account_id, tax_date, tax_date),
            )}
        if document_depots:
            depot_ids = document_depots if not depot_ids or document_depots & depot_ids or account["kind"] == "cash" else set()
        if not depot_ids and account["kind"] == "position":
            return ()
        latest = (tax_day + timedelta(days=10)).isoformat()
        depot_marks = ",".join("?" for _ in depot_ids) or "NULL"
        # Nutzerbefund 13.11.: Ohne Ertrags-/Einlösungsbeleg bleibt die Reportzeile eine Geldbuchung. Sie ist Ziel, wenn ihr
        # Betrag exakt dem Nettobetrag laut Mitteilung entspricht (Ertrag brutto − abgeführte Steuern).
        detail_values = {component.kind: component.amount.text for component in details if component.amount is not None}
        net_text = (sum_decimal_text([detail_values["gross_income"], "-" + detail_values["actually_withheld_tax"].lstrip("-")])
                    if "gross_income" in detail_values and "actually_withheld_tax" in detail_values else None)

        def net_credit_matches(event_id):
            if net_text is None or compare_decimal_text(net_text, "0") <= 0:
                return False
            cash = connection.execute("SELECT amount_decimal FROM positions WHERE event_id=? AND instrument_id IS NULL "
                                      "AND amount_decimal IS NOT NULL", (event_id,)).fetchall()
            return len(cash) == 1 and compare_decimal_text(cash[0][0], net_text) == 0

        if item.handler_id in {"einloesung_steuer", "verkauf_investmentfonds_steuer"}:
            # V10-151: Mitteilung zur Einlösung bzw. zum (echten) Verkauf → Einlösungs-/Verkaufsbuchung desselben Wertpapiers
            # und Depots, deren Wertstellung der Valuta der Mitteilung entspricht oder bis zehn Tage danach gebucht ist.
            value_day = next((value.value for value in item.dates
                              if value.meaning in {"value_date", "tax_value_date"} and value.value), None)
            if value_day is None:
                return ()
            rows = connection.execute(
                "SELECT DISTINCT e.event_id,e.booking_date,e.original_text,e.kind FROM event_instrument_attributions a JOIN events e ON e.event_id=a.event_id "
                "WHERE a.instrument_id=? AND e.kind IN ('REDEMPTION','SELL','CASH_BOOKING') AND e.booking_date BETWEEN ? AND ? "
                f"AND (a.depot_account_id IN ({depot_marks}) OR a.depot_account_id IS NULL) ORDER BY e.booking_date,e.event_id",
                (instruments[0], value_day.isoformat(), (value_day + timedelta(days=90)).isoformat(), *sorted(depot_ids)),
            ).fetchall()
            # Report-Geldbuchung ohne Einlösungs-/Verkaufsbeleg nur mit exaktem Nettobetrag (Nutzerbefund 13.11., 0E5417).
            return tuple(row["event_id"] for row in rows
                         if (_report_value_date(row["original_text"]) == value_day
                             or (date.fromisoformat(row["booking_date"]) - value_day).days <= 10)
                         and (row["kind"] != "CASH_BOOKING" or net_credit_matches(row["event_id"])))
        rows = connection.execute(
            "SELECT DISTINCT e.event_id,e.booking_date,e.value_date,e.kind FROM event_instrument_attributions a JOIN events e ON e.event_id=a.event_id "
            "WHERE a.instrument_id=? AND e.kind IN ('DIVIDEND','INTEREST','DISTRIBUTION','INCOME','CASH_BOOKING') AND e.booking_date BETWEEN ? AND ? "
            f"AND (a.depot_account_id IN ({depot_marks}) OR (a.depot_account_id IS NULL AND ?='cash' "
            "AND EXISTS (SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.account_id=? AND p.currency IS NOT NULL))) "
            "AND NOT EXISTS (SELECT 1 FROM event_instrument_attributions other WHERE other.event_id=e.event_id "
            "AND other.instrument_id=a.instrument_id AND other.depot_account_id IS NOT NULL "
            f"AND {'other.depot_account_id NOT IN (' + ','.join('?' for _ in document_depots) + ')' if document_depots else '0'}) "
            "ORDER BY e.booking_date,e.event_id",
            (instruments[0], tax_date, latest, *sorted(depot_ids), account["kind"], tax_account_id, *sorted(document_depots)),
        ).fetchall()
        rows = [row for row in rows if row["kind"] != "CASH_BOOKING" or net_credit_matches(row["event_id"])]
        same_day = tuple(row["event_id"] for row in rows if (row["value_date"] or row["booking_date"]) == tax_date)
        return same_day or tuple(row["event_id"] for row in rows)

    @staticmethod
    def _tax_notice_credit_without_tax(item, details) -> str | None:
        """Gutschriftsbetrag einer Steuermitteilung ohne Steuerabzug: alle Steuern belegt 0, abgeführt 0, dann gilt der
        Bruttoertrag bzw. ersatzweise die Bemessungsgrundlage. Sonst unbekannt (keine Schätzung)."""
        taxes = tuple(component for component in item.components if component.category == "tax")
        values = {component.kind: component.amount.text for component in details if component.amount is not None}
        if (not taxes or any(component.amount is None or compare_decimal_text(component.amount.text, "0") != 0 for component in taxes)
                or "actually_withheld_tax" not in values or compare_decimal_text(values["actually_withheld_tax"], "0") != 0):
            return None
        credit = values.get("gross_income") or values.get("assessment_basis")
        return credit if credit is not None and compare_decimal_text(credit, "0") > 0 else None

    @staticmethod
    def _tax_notice_targets_without_depot(connection, item, details, instrument_id, tax_day) -> tuple[str, ...]:
        """Steuermitteilung ohne Depotnummer (Nutzerentscheidung 14. November 2026): genau eine Ertragsbuchung desselben
        Wertpapiers am Zuflusstag oder bis zehn Tage danach, deren einzige Geldposition exakt der Gutschrift entspricht
        (Steuer belegt 0). Mehrere oder keine Treffer: nichts zuordnen."""
        credit = SQLiteStore._tax_notice_credit_without_tax(item, details)
        if credit is None:
            return ()
        rows = connection.execute(
            "SELECT DISTINCT e.event_id FROM event_instrument_attributions a JOIN events e ON e.event_id=a.event_id "
            "WHERE a.instrument_id=? AND e.kind IN ('DIVIDEND','INTEREST','DISTRIBUTION','INCOME','CASH_BOOKING') "
            "AND e.booking_date BETWEEN ? AND ? ORDER BY e.event_id",
            (instrument_id, tax_day.isoformat(), (tax_day + timedelta(days=10)).isoformat()),
        ).fetchall()
        matches = []
        for row in rows:
            cash = connection.execute("SELECT amount_decimal FROM positions WHERE event_id=? AND instrument_id IS NULL "
                                      "AND amount_decimal IS NOT NULL", (row[0],)).fetchall()
            if len(cash) == 1 and compare_decimal_text(cash[0][0], credit) == 0:
                matches.append(row[0])
        return tuple(matches) if len(matches) == 1 else ()

    @staticmethod
    def _manual_tax_notice_target_ids(connection, item, limit: int = 15) -> tuple[str, ...]:
        """Nutzerentscheidung 14. November 2026: Buchungen, die der Nutzer einer Steuermitteilung ausdrücklich zuordnen darf.

        Positive Buchungen vom Zufluss-/Valutatag minus fünf bis 45 Tage nach dem späteren der beiden Tage, die demselben
        Wertpapier zugeordnet sind oder Ertragsbuchungen ohne Wertpapierbezug sind; sortiert nach Abstand zum Valutatag (sonst Zuflusstag). Nur Auswahl;
        die Verknüpfung prüft der Kern beim Zuordnen."""
        if not SQLiteStore._is_tax_information_candidate(item):
            return ()
        instruments = tuple(dict.fromkeys(value for value in item.instrument_ids if value))
        days = {component.tax_as_of for component in item.components if component.category == "tax_detail" and component.tax_as_of}
        days.update(value.value for value in item.dates if value.meaning == "value_date" and value.value)
        if len(instruments) != 1 or not days:
            return ()
        earliest, latest = min(days) - timedelta(days=5), max(days) + timedelta(days=45)
        anchor = next((value.value for value in item.dates if value.meaning == "value_date" and value.value), min(days))
        rows = connection.execute(
            "SELECT e.event_id FROM events e WHERE e.kind IN ('DIVIDEND','INTEREST','DISTRIBUTION','INCOME','CASH_BOOKING') "
            "AND e.booking_date BETWEEN ? AND ? "
            "AND (SELECT count(*) FROM positions p WHERE p.event_id=e.event_id AND p.instrument_id IS NULL AND p.amount_decimal IS NOT NULL) = 1 "
            "AND EXISTS (SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.instrument_id IS NULL "
            "AND p.amount_decimal IS NOT NULL AND p.amount_decimal NOT LIKE '-%' AND p.amount_decimal<>'0') "
            # Nutzerbefund 14. November 2026: Gehalt/Überweisungen nicht anbieten. Zulässig sind Buchungen desselben Wertpapiers
            # oder echte Ertragsbuchungen ohne Bezug zu einem anderen Wertpapier; reine Geldbuchungen ohne Wertpapierbezug nicht.
            "AND (EXISTS (SELECT 1 FROM event_instrument_attributions a WHERE a.event_id=e.event_id AND a.instrument_id=?) "
            "OR (e.kind<>'CASH_BOOKING' AND NOT EXISTS (SELECT 1 FROM event_instrument_attributions a WHERE a.event_id=e.event_id))) "
            "ORDER BY abs(julianday(e.booking_date)-julianday(?)), e.booking_date, e.event_id LIMIT ?",
            (earliest.isoformat(), latest.isoformat(), instruments[0], anchor.isoformat(), limit),
        ).fetchall()
        return tuple(row[0] for row in rows)

    def manual_tax_notice_targets(self, item) -> tuple[str, ...]:
        connection = self.connect()
        try:
            return self._manual_tax_notice_target_ids(connection, item)
        finally:
            connection.close()

    def tax_information_targets(self, item) -> tuple[str, ...]:
        if not self._is_tax_information_candidate(item):
            return ()
        connection = self.connect()
        try:
            return self._tax_information_target_ids(connection, item)
        finally:
            connection.close()

    def can_link_tax_information(self, item, event_id: str, import_id: str) -> bool:
        """Vorschau-/Entscheidungsprüfung. Die Probeverknüpfung braucht kurz die Schreibsperre; läuft gerade eine Übernahme,
        nicht 30 s warten und die Prüfansicht abbrechen, sondern nur das Ziel prüfen. Verbindlich prüft der Commit erneut
        in seiner eigenen Transaktion (dort ohne diesen Ausweg)."""
        connection = self.connect()
        try:
            connection.execute("PRAGMA busy_timeout = 2000")
            try:
                return self._can_link_tax_information(connection, item, event_id, import_id)
            except sqlite3.OperationalError as error:
                if "locked" not in str(error) and "busy" not in str(error):
                    raise
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                return event_id in self._tax_information_target_ids(connection, item)
        finally:
            connection.close()

    def _can_link_tax_information(self, connection, item, event_id: str, import_id: str, *, manual: bool = False) -> bool:
        from portman_v10.application.contracts import ApplicationError

        allowed = self._tax_information_target_ids(connection, item)
        if manual and event_id not in allowed:
            allowed = self._manual_tax_notice_target_ids(connection, item)
        if event_id not in allowed:
            return False
        try:
            row = connection.execute("SELECT kind FROM events WHERE event_id=?", (event_id,)).fetchone()
            if row is None:
                return False
            link_item = replace(item, kind=row["kind"], review_status="complete_candidate", missing_fields=())
            connection.execute("SAVEPOINT preview_tax_information_link")
            try:
                self._link_complement(connection, link_item, event_id, import_id, datetime.now().astimezone().isoformat())
            except Exception:
                connection.execute("ROLLBACK TO preview_tax_information_link")
                connection.execute("RELEASE preview_tax_information_link")
                raise
            connection.execute("ROLLBACK TO preview_tax_information_link")
            connection.execute("RELEASE preview_tax_information_link")
            return True
        except ApplicationError:
            return False

    def backfill_printed_settlement_lots(self, connection, document_id: str, items) -> dict[str, int]:
        """Nachauswertung: fehlende Tranchen für schon gebuchte Käufe ohne V10-Geldposition (FNZ-VL-Kauf, Wiederanlage)
        nachtragen – gleiche Regel wie bei der Übernahme (``_printed_settlement_charge``, ``_purchase_lot_cost``,
        ``_reinvestment_in_eur``). Nur Ereignisse dieses Belegs mit genau einer Stückzugangsposition und ohne Tranche; die
        Tranche hängt an der Position und verschwindet mit ihrer Rücknahme. Vorhandene Tranchen bleiben unverändert."""
        from types import SimpleNamespace

        counts: dict[str, int] = {}
        for item in items:
            if (item.plugin_id, item.handler_id, item.kind) not in _PRINTED_SETTLEMENT_LOT_KEYS:
                continue
            events = connection.execute(
                "SELECT ed.event_id FROM event_documents ed JOIN events e ON e.event_id=ed.event_id "
                "WHERE ed.document_id=? AND ed.page_or_entry=? AND e.kind=?",
                (document_id, item.candidate_id, item.kind)).fetchall()
            if len(events) != 1:
                continue
            event_id = events[0][0]
            positions = connection.execute(
                "SELECT position_id,account_id,instrument_id,quantity_decimal,amount_decimal,effective_date FROM positions "
                "WHERE event_id=?", (event_id,)).fetchall()
            held = [row for row in positions if row["instrument_id"] is not None]
            if (len(held) != 1 or len(held) != len(positions) or held[0]["quantity_decimal"] is None
                    or compare_decimal_text(held[0]["quantity_decimal"], "0") <= 0):
                counts["Tranche nachtragen: Buchung nicht eindeutig"] = counts.get("Tranche nachtragen: Buchung nicht eindeutig", 0) + 1
                continue
            if connection.execute("SELECT 1 FROM acquisition_lots l JOIN positions p ON p.position_id=l.origin_position_id "
                                  "WHERE p.event_id=? LIMIT 1", (event_id,)).fetchone():
                continue
            row = held[0]
            quantity = SimpleNamespace(instrument_id=row["instrument_id"], account_id=row["account_id"],
                                       amount=ExactValue(row["quantity_decimal"]),
                                       date=date.fromisoformat(row["effective_date"]) if row["effective_date"] else None)
            charge_text, charge_currency = self._printed_settlement_charge(item)
            self._insert_purchase_lot(connection, item, quantity, row["position_id"], charge_text, charge_currency)
            counts["Tranchen nachgetragen"] = counts.get("Tranchen nachgetragen", 0) + 1
        if counts.get("Tranchen nachgetragen"):
            self._bump_metadata_revision(connection)
        return counts

    def backfill_reference_credit_sales(self, connection, document_id: str, items) -> dict[str, int]:
        """Nachauswertung: schon gebuchte FNZ-Verkäufe ohne FIFO-Zuordnung (weder Zuordnung noch Prüfvermerk) den
        Tranchen zuordnen – gleiche Regel wie bei der Übernahme (Erlös = einzige Gutschrift der Buchung). Aufruf nach
        allen Kauftranchen des Laufs; die Zuordnung hängt an der Verkaufsposition und verschwindet mit ihrer Rücknahme."""
        counts: dict[str, int] = {}
        for item in items:
            if (item.plugin_id, item.handler_id, item.kind) not in _REFERENCE_CREDIT_SALE_KEYS:
                continue
            events = connection.execute(
                "SELECT ed.event_id FROM event_documents ed JOIN events e ON e.event_id=ed.event_id "
                "WHERE ed.document_id=? AND ed.page_or_entry=? AND e.kind=?",
                (document_id, item.candidate_id, item.kind)).fetchall()
            if len(events) != 1:
                continue
            event_id = events[0][0]
            positions = connection.execute(
                "SELECT position_id,account_id,instrument_id,quantity_decimal,amount_decimal,currency FROM positions WHERE event_id=?",
                (event_id,)).fetchall()
            held = [row for row in positions if row["instrument_id"] is not None]
            credits = [row for row in positions if row["instrument_id"] is None and row["amount_decimal"] is not None
                       and compare_decimal_text(row["amount_decimal"], "0") > 0 and row["currency"]]
            if (len(held) != 1 or held[0]["quantity_decimal"] is None
                    or compare_decimal_text(held[0]["quantity_decimal"], "0") >= 0):
                continue
            row = held[0]
            if connection.execute("SELECT 1 FROM sale_lot_allocations WHERE position_id=? UNION ALL "
                                  "SELECT 1 FROM sale_lot_reviews WHERE position_id=? LIMIT 1",
                                  (row["position_id"], row["position_id"])).fetchone():
                continue
            credit = credits[0] if len(credits) == 1 else None
            proceeds_text, proceeds_currency = ((credit["amount_decimal"], credit["currency"]) if credit
                                                else self._printed_sale_proceeds(item) if not credits else (None, None))
            self._allocate_sale_lots(connection, event_id, row["position_id"], row["account_id"], row["instrument_id"],
                                     row["quantity_decimal"], proceeds_text, proceeds_currency)
            counts["Verkäufe FIFO zugeordnet"] = counts.get("Verkäufe FIFO zugeordnet", 0) + 1
        if counts:
            self._bump_metadata_revision(connection)
        return counts

    @staticmethod
    def _printed_sale_proceeds(item):
        """Parserauftrag 4.80: Erlös eines FNZ-Verkaufs ohne V10-Geldposition (Anteilsverkauf zur Entgeltbelastung mit
        Zahlungsbetrag 0,00; Verkauf im Depotauszug, dessen Gutschrift der Konto-flex-Auszug bucht) = belegter
        Bruttobetrag der Abrechnung (genau ein positiver ``gross_amount`` mit Währung), sonst unbekannt. Entgelte und
        Steuern mindern den Erlös nicht; sie stehen als eigene Bestandteile am Ereignis."""
        printed = [component for component in item.components
                   if component.category == "trade_detail" and component.kind == "gross_amount"
                   and component.amount is not None and component.currency]
        if len(printed) != 1 or compare_decimal_text(printed[0].amount.text, "0") <= 0:
            return None, None
        return printed[0].amount.text, printed[0].currency

    @staticmethod
    def _printed_settlement_charge(item):
        """Belegter Zahlungsbetrag (genau ein positiver ``settlement_amount`` mit Währung) als Belastungstext, sonst
        (None, None). Nur für Käufe ohne V10-Geldposition (FNZ-VL-Kauf, Wiederanlage); die Gebührenregel von
        ``_purchase_lot_cost`` gilt unverändert."""
        printed = [component for component in item.components
                   if component.category == "trade_detail" and component.kind == "settlement_amount"
                   and component.amount is not None and component.currency]
        if len(printed) != 1 or compare_decimal_text(printed[0].amount.text, "0") <= 0:
            return None, None
        return "-" + printed[0].amount.text, printed[0].currency

    @staticmethod
    def _reinvestment_in_eur(item, cost, fee_total, currency):
        """Parserauftrag 4.79: Wiederanlage in Fondswährung zum belegten Devisenkurs der Ausschüttung (EUR-Basis, Kurs-
        währung = Wiederanlagewährung), sonst zum EZB-Referenzkurs aus der Vorschau, in EUR, kaufmännisch auf Cent gerundet. Ohne genau einen passenden Kurs oder
        ohne bekannten Einstand bleibt die Tranche in Fondswährung."""
        def matching(kind):
            return [component for component in item.components
                    if component.category == "exchange_rate" and component.kind == kind and component.amount is not None
                    and component.rate_base_currency == "EUR" and component.rate_quote_currency == currency]

        # Nutzerentscheidung 7. Dezember 2026: ohne gedruckten Kurs der EZB-Referenzkurs am Kursdatum der Wiederanlage.
        rates = matching("printed_rate") or matching("ecb_reference_rate")
        if cost is None or fee_total is None or currency == "EUR" or len(rates) != 1:
            return cost, fee_total, currency
        rate = Decimal(rates[0].amount.text)
        if rate <= 0:
            return cost, fee_total, currency

        def convert(value):
            return ExactValue(canonical_decimal(format((Decimal(value.text) / rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")))

        return convert(cost), convert(fee_total), "EUR"

    @staticmethod
    def _purchase_lot_cost(item, cash_amount_text, cash_currency):
        """Einstand und Gebühr einer Kauftranche (Regel siehe ``_insert_purchase_lot``); je None, wenn nicht belegt."""
        fee_details = [component for component in item.components if component.category == "fee"]
        fees_known = bool(fee_details) and all(
            component.amount is not None and component.currency == cash_currency for component in fee_details
        )
        fee_total = ExactValue(sum_decimal_text([component.amount.text for component in fee_details])) if fees_known else None
        if not fee_details and cash_amount_text.startswith("-"):
            # FNZ-Kauf: Der Betrag der Abrechnung steht in Abrechnungswährung (``gross_amount``); ``market_value`` trägt dort
            # die Kurswährung und taugt nicht als Vergleich.
            invested = ("gross_amount" if (item.plugin_id, item.handler_id) in _FNZ_TRANSACTION_HANDLERS and item.kind == "BUY"
                        else "market_value")
            printed = {component.kind: component.amount.text for component in item.components
                       if component.category == "trade_detail" and component.kind in (invested, "settlement_amount")
                       and component.amount is not None and component.currency == cash_currency}
            if (len(printed) == 2 and compare_decimal_text(printed[invested], printed["settlement_amount"]) == 0
                    and compare_decimal_text(printed["settlement_amount"], cash_amount_text[1:]) == 0):
                fees_known, fee_total = True, ExactValue("0")
        cost = ExactValue(cash_amount_text[1:]) if fees_known and cash_amount_text.startswith("-") else None
        return cost, fee_total

    @staticmethod
    def _lot_in_use(connection, lot_id) -> bool:
        """Tranche schon weiterverwendet (Verkauf, Aus-/Einlieferung, Übertrag oder Kapitalmaßnahme) – dieselben
        Verwendungstabellen wie bei der Ergänzung (4.69 T1)."""
        return connection.execute(
            "SELECT 1 FROM sale_lot_allocations WHERE lot_id=? UNION ALL SELECT 1 FROM lot_quantity_consumptions WHERE lot_id=? "
            "UNION ALL SELECT 1 FROM lot_allocations WHERE lot_id=? UNION ALL SELECT 1 FROM corporate_action_lot_sources WHERE lot_id=? "
            "LIMIT 1", (lot_id, lot_id, lot_id, lot_id)).fetchone() is not None

    @staticmethod
    def _lot_cost_rollback_plan(connection, contributions):
        """Je Tranche mit Beitrag ``lot_cost:`` dieser Rücknahme: (Tranche, Stand vorher, Stand nachher, ob sich etwas
        ändert), in derselben Kette wie ``_restore_completed_lot`` (je Tranche neuester Beitrag zuerst), nur gelesen."""
        by_lot: dict[str, list] = {}
        for row in contributions:
            if row["field_name"].startswith("lot_cost:") and row["action"] == "set" and row["value_text"] is not None:
                by_lot.setdefault(row["field_name"].split(":", 1)[1], []).append(row)
        plan = []
        for lot_id, rows in sorted(by_lot.items()):
            lot = connection.execute(
                "SELECT l.lot_id,l.original_cost_decimal,l.cost_currency,l.fee_decimal,l.fee_currency,l.acquired_on,"
                "l.original_quantity_decimal,i.name AS instrument_name,a.name AS account_name FROM acquisition_lots l "
                "LEFT JOIN instruments i ON i.instrument_id=l.instrument_id LEFT JOIN accounts a ON a.account_id=l.account_id "
                "WHERE l.lot_id=?", (lot_id,)).fetchone()
            if lot is None:
                continue
            current = [lot["original_cost_decimal"], lot["cost_currency"], lot["fee_decimal"], lot["fee_currency"]]
            before = list(current)
            changed = False
            for origin in sorted(rows, key=lambda row: (row["created_at"], row["contribution_id"]), reverse=True):
                if json.dumps(current) == origin["value_text"]:
                    current = json.loads(origin["previous_value_text"]) if origin["previous_value_text"] else [None] * 4
                    changed = True
            plan.append((lot, before, current, changed))
        return tuple(plan)

    @staticmethod
    def _lot_label(lot) -> str:
        return (f"{lot['instrument_name'] or 'Wertpapier'} in {lot['account_name'] or 'Depot'}, Tranche "
                f"{lot['original_quantity_decimal']} Stück vom {lot['acquired_on'] or 'unbekannten Datum'}")

    @staticmethod
    def _lot_cost_rollback_blockers(connection, contributions) -> tuple[str, ...]:
        """Prüfbefund P1 (5. Dezember 2026): Würde die Rücknahme vom Zweitbeleg ergänzte Tranchenwerte zurücksetzen, die
        Tranche ist aber inzwischen weiterverwendet, tragen Verkauf, Übertrag oder Kapitalmaßnahme diese Werte schon. Die
        Rücknahme wird dann gesperrt – wie die eines Kaufs, dessen Tranche verkauft ist –, statt nur die Ursprungstranche
        auf „unbekannt“ zu setzen oder am Verkaufsschutz der Datenbank zu scheitern."""
        return tuple(f"{SQLiteStore._lot_label(lot)}: vom Beleg ergänzter Einstand bzw. ergänzte Gebühr wird bereits von "
                     "Verkauf, Umbuchung oder Kapitalmaßnahme verwendet; diese zuerst zurücknehmen"
                     for lot, _before, _after, changed in SQLiteStore._lot_cost_rollback_plan(connection, contributions)
                     if changed and SQLiteStore._lot_in_use(connection, lot["lot_id"]))

    @staticmethod
    def _lot_cost_rollback_effects(connection, contributions) -> tuple[str, ...]:
        """Prüfbefund 4.69 T2: Wirkung der Rücknahme auf vom Zweitbeleg ergänzte Tranchenwerte, nur gelesen."""
        def text(values):
            cost = f"{values[0]} {values[1]}" if values[0] is not None else "unbekannt"
            fee = f"{values[2]} {values[3]}" if values[2] is not None else "unbekannt"
            return f"Einstand {cost}, Gebühr {fee}"

        effects = []
        for lot, before, after, changed in SQLiteStore._lot_cost_rollback_plan(connection, contributions):
            label = SQLiteStore._lot_label(lot)
            if not changed:
                effects.append(f"{label}: bleibt bei {text(before)}, weil die Tranche seit dem Beleg geändert wurde")
            elif SQLiteStore._lot_in_use(connection, lot["lot_id"]):
                effects.append(f"{label}: bleibt bei {text(before)}, weil die Tranche bereits durch Verkauf, Umbuchung "
                               "oder Kapitalmaßnahme verwendet ist (Rücknahme gesperrt)")
            else:
                effects.append(f"{label}: {text(before)} → {text(after)}")
        return tuple(effects)

    @staticmethod
    def _restore_completed_lot(connection, field, contributions):
        """Rücknahme vom Zweitbeleg ergänzter Tranchenwerte (Befund 3. Dezember 2026, 4.69 T3). Je zurückgenommenem
        Beitrag, neuester zuerst: Stimmt die Tranche noch mit seinem Ergebnis überein, gilt wieder sein vorheriger Stand
        (ältere Beiträge ohne vorherigen Stand: alles „unbekannt“). Weitere aktive Belege derselben Tranche behalten
        ihre Ergänzung, weil jeder Beitrag nur seine eigene Änderung zurücknimmt.

        Prüfbefund P1: Eine weiterverwendete Tranche bleibt unverändert (die Rücknahmeplanung sperrt diesen Fall bereits
        über ``_lot_cost_rollback_blockers``).

        Nachprüfung N2 (7. Dezember 2026): Hat ein späterer Beleg die Tranche auf dem Ergebnis dieses Beitrags weiter
        ergänzt, bleibt die Tranche stehen, aber der spätere Beitrag setzt bei seiner Rücknahme auf den Stand vor
        diesem Beitrag zurück. So hängt das Ergebnis nicht von der Reihenfolge ab, in der beide Belege gehen."""
        lot_id = field.split(":", 1)[1]
        in_use = SQLiteStore._lot_in_use(connection, lot_id)
        for origin in sorted(contributions, key=lambda row: (row["created_at"], row["contribution_id"]), reverse=True):
            if origin["action"] != "set" or origin["value_text"] is None:
                continue
            previous_text = origin["previous_value_text"] or json.dumps([None, None, None, None])
            lot = connection.execute("SELECT original_cost_decimal,cost_currency,fee_decimal,fee_currency FROM acquisition_lots "
                                     "WHERE lot_id=?", (lot_id,)).fetchone()
            if lot and json.dumps(list(lot)) == origin["value_text"]:
                if not in_use:
                    connection.execute("UPDATE acquisition_lots SET original_cost_decimal=?,cost_currency=?,fee_decimal=?,"
                                       "fee_currency=? WHERE lot_id=?", (*json.loads(previous_text), lot_id))
                continue
            connection.execute(
                "UPDATE import_contributions SET previous_value_text=? WHERE field_name=? AND action='set' "
                "AND previous_value_text=? AND contribution_id<>? AND (created_at>? OR (created_at=? AND contribution_id>?))",
                (previous_text, field, origin["value_text"], origin["contribution_id"], origin["created_at"],
                 origin["created_at"], origin["contribution_id"]))

    def _complete_existing_purchase_lot(self, connection, item, event_id, import_id, position_id, now):
        """Befund 3. Dezember 2026: Ein Kauf-Zweitbeleg trifft eine schon vorhandene gleiche Stückposition (z. B. von Hand
        nachgetragene Stückzahl). Hat deren Tranche weder Einstand noch Gebühr, ergänzt der Beleg beides nach derselben
        Regel wie bei einer neuen Tranche. Ein bekannter Wert wird nie überschrieben. Die Rücknahme des Imports stellt
        „unbekannt“ wieder her (Beitrag ``lot_cost:<lot_id>``).

        Prüfbefund 4.69 T1: Ist die Tranche schon weiterverwendet (Verkauf, Aus-/Einlieferung, Übertrag oder
        Kapitalmaßnahme), wurden ihre Kosten dort mit „unbekannt“ übernommen bzw. anteilig gespeichert. Die Ergänzung
        unterbleibt dann; der Einstand bleibt überall gleich „unbekannt“ statt nur an der Ursprungstranche bekannt.

        Prüfbefund 4.69 T3: Ergänzt wird je Feld – fehlt nur Einstand oder nur Gebühr, wird nur dieses ergänzt; ein
        bekannter Wert bleibt. Der Beitrag speichert den vorherigen Stand (``previous_value_text``); die Rücknahme stellt
        ihn wieder her. Ältere Beiträge ohne vorherigen Stand setzen wie bisher alles auf „unbekannt“ zurück."""
        lots = connection.execute(
            "SELECT lot_id,original_cost_decimal,cost_currency,fee_decimal,fee_currency,original_cost_rational,fee_rational "
            "FROM acquisition_lots l WHERE origin_position_id=? "
            "AND ((original_cost_decimal IS NULL AND original_cost_rational IS NULL) OR (fee_decimal IS NULL AND fee_rational IS NULL)) "
            "AND NOT EXISTS (SELECT 1 FROM sale_lot_allocations s WHERE s.lot_id=l.lot_id) "
            "AND NOT EXISTS (SELECT 1 FROM lot_quantity_consumptions q WHERE q.lot_id=l.lot_id) "
            "AND NOT EXISTS (SELECT 1 FROM lot_allocations a WHERE a.lot_id=l.lot_id) "
            "AND NOT EXISTS (SELECT 1 FROM corporate_action_lot_sources c WHERE c.lot_id=l.lot_id)", (position_id,)).fetchall()
        cash_rows = connection.execute(
            "SELECT amount_decimal,currency FROM positions WHERE event_id=? AND instrument_id IS NULL "
            "AND amount_decimal IS NOT NULL AND amount_decimal LIKE '-%'", (event_id,)).fetchall()
        if len(lots) != 1 or len(cash_rows) != 1:
            return
        lot = lots[0]
        currency = cash_rows[0]["currency"]
        cost, fee_total = self._purchase_lot_cost(item, cash_rows[0]["amount_decimal"], currency)
        previous = (lot["original_cost_decimal"], lot["cost_currency"], lot["fee_decimal"], lot["fee_currency"])
        cost_known = lot["original_cost_decimal"] is not None or lot["original_cost_rational"] is not None
        fee_known = lot["fee_decimal"] is not None or lot["fee_rational"] is not None
        values = (
            *(previous[:2] if cost_known or cost is None else (self._decimal(cost), currency)),
            *(previous[2:] if fee_known or fee_total is None else (self._decimal(fee_total), currency)),
        )
        if values == previous:
            return
        connection.execute("UPDATE acquisition_lots SET original_cost_decimal=?,cost_currency=?,fee_decimal=?,fee_currency=? WHERE lot_id=?",
                           (*values, lot["lot_id"]))
        connection.execute(
            "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at) "
            "VALUES(?,?,?,?,'import','event',?,'set',?,?,?)",
            (uuid4().hex, import_id, event_id, item.document_id, f"lot_cost:{lot['lot_id']}", json.dumps(list(previous)),
             json.dumps(values), now))

    def _insert_purchase_lot(self, connection, item, quantity, origin_position_id, cash_amount_text, cash_currency):
        """Anschaffungstranche eines Kaufs: Kosten = tatsächliche Belastung, Gebühren aus dem Kaufbeleg.

        Ohne belegte Gebührenangabe bleibt die Kostenbasis unbekannt statt eine fehlende Provision als 0 zu
        behandeln. Ausnahme: Der Beleg weist Kurswert und Endbetrag in Kontowährung aus, beide sind gleich und
        gleich der tatsächlichen Belastung – dann ist belegt, dass keine Gebühr anfiel (gebührenfreier Kauf).
        Die Tranche hängt an der Stückposition und verschwindet mit ihr (Rücknahme). Ohne eindeutige Belastung
        (``cash_amount_text`` None) entsteht die Tranche mit unbekanntem Einstand und unbekannten Gebühren.
        """
        if cash_amount_text is None:
            connection.execute(
                "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,origin_position_id) "
                "VALUES(?,?,?,?,?,?)",
                (uuid4().hex, quantity.instrument_id, quantity.account_id, quantity.amount.text,
                 quantity.date.isoformat() if quantity.date else None, origin_position_id),
            )
            return
        cost, fee_total = self._purchase_lot_cost(item, cash_amount_text, cash_currency)
        if (item.plugin_id, item.handler_id, item.kind) in _DEKA_REINVESTMENT_KEYS and cash_amount_text.startswith("-"):
            cost, fee_total = ExactValue(cash_amount_text[1:]), None
        if (item.plugin_id, item.handler_id) in _FNZ_TRANSACTION_HANDLERS and item.kind == "DIVIDEND":
            cost, fee_total, cash_currency = self._reinvestment_in_eur(item, cost, fee_total, cash_currency)
        connection.execute(
            "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,original_cost_decimal,cost_currency,origin_position_id,fee_decimal,fee_currency) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uuid4().hex, quantity.instrument_id, quantity.account_id, quantity.amount.text,
             quantity.date.isoformat() if quantity.date else None, self._decimal(cost), cash_currency if cost else None,
             origin_position_id, self._decimal(fee_total), cash_currency if fee_total else None),
        )

    def _link_complement(self, connection, item, event_id, import_id, now, automatic_notice=None, assignment_item=None):
        from portman_v10.application.contracts import ApplicationError, ErrorCode

        event = connection.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        if event is None or (event["kind"] != item.kind
                             and not self._can_link_finanzreport_evidence(connection, item, event_id, event["kind"])):
            raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Ergänzungsbeleg passt nicht zum vorhandenen Vorgang")
        from .online_precedence import guard_online_link, pair as online_pdf_pair, has_pdf, capture, promote
        guard_online_link(connection,item,event_id)
        online_pair = online_pdf_pair(connection,item,event_id)
        online_before = capture(connection,event_id) if online_pair and not has_pdf(connection,event_id) else None
        existing_documents = {row[0] for row in connection.execute("SELECT document_id FROM event_documents WHERE event_id=?", (event_id,))}
        existing_positions = connection.execute("SELECT position_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date FROM positions WHERE event_id=? ORDER BY position_id", (event_id,)).fetchall()
        by_signature = {}
        by_dimension = {}
        for row in existing_positions:
            signature = (row["account_id"], row["currency"], row["amount_decimal"], row["instrument_id"], row["quantity_decimal"], row["effective_date"])
            dimension = (row["account_id"], row["currency"], row["instrument_id"], row["effective_date"])
            by_signature.setdefault(signature, []).append(row["position_id"])
            by_dimension.setdefault(dimension, []).append(signature)
        seen_incoming = set()
        event_changed = False
        report_transaction_pair = online_pair or (
            (event["kind"] == "CASH_BOOKING" and (item.plugin_id, item.handler_id, item.kind) in TRANSACTION_DOCUMENT_KINDS)
            or ((item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS)
                and event["kind"] == "CASH_BOOKING"
                and dict(item.references).get("bank_reference_status") == "RECOGNIZED"
                and bool(dict(item.references).get("bank_reference"))
                and event["bank_reference"] == dict(item.references).get("bank_reference")
                and event["reference_context"] == next((movement.account_id for movement in item.movements
                                                         if movement.movement_type == "cash"), None))
            or ((item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS)
                and event["kind"] in {"BUY", "SELL", "REDEMPTION", "DIVIDEND", "INTEREST", "DISTRIBUTION", "INCOME"})
            # 4.71: Kryptoabrechnung an einem schon aus dem Kontoauszug gebuchten Kauf (Stück am Buchungstag).
            or (event["kind"] == "BUY" and (item.plugin_id, item.handler_id, item.kind) in _CRYPTO_TRADE_KEYS)
        )
        income_report_pair = (event["kind"] == "DIVIDEND" and bool(self._income_report_targets(connection, item, event_ids=(event_id,))))
        metadata_conflict_notices = []
        for field in ("counterparty", "purpose"):
            value = getattr(item, field)
            if not value:
                continue
            current = event[field]
            if current and current != value:
                if report_transaction_pair:
                    metadata_conflict_notices.append(
                        f"Ergänzungsbeleg enthält eine abweichende Angabe für {field}; die vorhandene Buchungsangabe bleibt erhalten."
                    )
                    evidence_ids = getattr(item, f"{field}_evidence_ids")
                    connection.execute(
                        "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at,source_evidence_ids_json) "
                        "VALUES(?,?,?,?,'import','event',?,'link',NULL,?,?,?)",
                        (uuid4().hex, import_id, event_id, item.document_id, field, value, now, json.dumps(evidence_ids)),
                    )
                    continue
                raise ApplicationError(ErrorCode.SOURCE_CONFLICT, f"Ergänzungsbeleg enthält eine abweichende Angabe für {field}")
            action = "link" if current == value else "set"
            evidence_ids = getattr(item, f"{field}_evidence_ids")
            if action == "set":
                connection.execute(f"UPDATE events SET {field}=?,{field}_evidence_ids_json=? WHERE event_id=?",
                                   (value, json.dumps(evidence_ids), event_id))
                event_changed = True
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at,source_evidence_ids_json) "
                "VALUES(?,?,?,?,'import','event',?,?,NULL,?,?,?)",
                (uuid4().hex, import_id, event_id, item.document_id, field, action, value, now, json.dumps(evidence_ids)),
            )
        if event["kind"] == "CASH_BOOKING" and (item.plugin_id, item.handler_id, item.kind) in TRANSACTION_DOCUMENT_KINDS:
            connection.execute("UPDATE events SET kind=? WHERE event_id=?", (item.kind, event_id))
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at) VALUES(?,?,?,?,'import','event','kind','set',?,?,?)",
                (uuid4().hex, import_id, event_id, item.document_id, event["kind"], item.kind, now),
            )
            event_changed = True
        elif item.kind != "CASH_BOOKING" and event["kind"] == item.kind and connection.execute(
                "SELECT 1 FROM import_contributions WHERE event_id=? AND field_name='kind' AND action='set' AND value_text=? LIMIT 1",
                (event_id, item.kind)).fetchone():
            # Prüfbefund P3: Ein anderer Beleg hat die Vorgangsart erst gesetzt (z. B. Krypto-Kauf laut Auszug, 4.71).
            # Dieser Beleg belegt sie ebenfalls; nimmt man den anderen zurück, bleibt die Vorgangsart passend zu den
            # weiterhin getragenen Stückpositionen.
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event','kind','link',?,?)",
                (uuid4().hex, import_id, event_id, item.document_id, item.kind, now),
            )
        has_cash_movement =any(movement.movement_type == "cash" for movement in item.movements)
        # Kauf/Verkauf als Ergänzung einer Reportbuchung: Der Depotbestand der Bank folgt dem Buchungstag der
        # Reportbuchung, nicht Handelstag oder Valuta der Abrechnung. Die Tranche behält den Handelstag (movement.date).
        report_booking_dates = {row["effective_date"] for row in existing_positions if row["instrument_id"] is None and row["currency"]}
        report_booking_date = (next(iter(report_booking_dates)) if report_transaction_pair and item.kind in ("BUY", "SELL")
                               and len(report_booking_dates) == 1 else None)
        for movement in item.movements:
            account_id = movement.account_id
            if not account_id or movement.amount is None or movement.date is None:
                raise ApplicationError(ErrorCode.INCOMPLETE_RESULT, "Ergänzungsbeleg enthält keine vollständige Geld-/Stückposition")
            if movement.movement_type == "quantity" and not movement.instrument_id:
                raise ApplicationError(ErrorCode.INCOMPLETE_RESULT, "Ergänzungsbeleg enthält eine Stückposition ohne zugeordnetes Instrument")
            effective_date = (report_booking_date if report_booking_date and movement.movement_type == "quantity"
                              else movement.date.isoformat())
            signature = (account_id, movement.currency if movement.movement_type == "cash" else None,
                         self._decimal(movement.amount) if movement.movement_type == "cash" else None,
                         movement.instrument_id if movement.movement_type == "quantity" else None,
                         self._decimal(movement.amount) if movement.movement_type == "quantity" else None, effective_date)
            if signature in seen_incoming:
                raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Ergänzungsbeleg enthält dieselbe Position mehrfach; Zuordnung ist mehrdeutig")
            seen_incoming.add(signature)
            signature_json = json.dumps({"account_id": account_id, "currency": signature[1], "amount": signature[2],
                                         "instrument_id": signature[3], "quantity": signature[4],
                                         "effective_date": signature[5]}, sort_keys=True)
            matches = by_signature.get(signature, ())
            if matches:
                if len(matches) != 1:
                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Vorhandene Position ist mehrfach vorhanden; Ergänzung bleibt mehrdeutig")
                position_id = matches[0]
                connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event',?,'link',?,?)",
                                   (uuid4().hex, import_id, event_id, item.document_id, f"position:{position_id}", signature_json, now))
                if movement.movement_type == "cash":
                    self._link_cash_booking(connection, import_id, event_id, item.document_id, position_id, now)
                if ((item.plugin_id, item.handler_id, item.kind) in _PURCHASE_LOT_KEYS
                        and movement.movement_type == "quantity" and movement.instrument_id
                        and compare_decimal_text(movement.amount.text, "0") > 0):
                    self._complete_existing_purchase_lot(connection, item, event_id, import_id, position_id, now)
                continue
            if income_report_pair and movement.movement_type == "cash":
                # 4.73: Die Reportzeile ist die tatsächliche Gutschrift (netto, Buchungstag der Bank). Sie übernimmt
                # Betrag und Tag der brutto gebuchten Geldposition; die Rücknahme stellt beide Werte wieder her.
                cash_rows = tuple(row for row in existing_positions if row["instrument_id"] is None)
                if len(cash_rows) != 1 or cash_rows[0]["account_id"] != account_id or cash_rows[0]["currency"] != movement.currency:
                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Gutschrift hat keine eindeutige Geldposition auf dem Reportkonto")
                cash_row = cash_rows[0]
                # Prüfbefund P9: auch der Buchungstag des Vorgangs folgt dem Tag der Bank (wie bei V10-120), damit
                # Listen, Suche und spätere Abgleiche Vorgang und Geldposition am selben Tag sehen.
                event_day, value_day = connection.execute(
                    "SELECT booking_date,value_date FROM events WHERE event_id=?", (event_id,)).fetchone()
                # Nachprüfung N4 (Nutzerentscheidung 7. Dezember 2026): Das Steuerjahr folgt der Valuta der Abrechnung.
                # Ohne belegte Valuta hält ``value_date`` den Tag der Gutschrift fest, bevor der Bankbuchungstag gilt.
                tax_day = value_day or cash_row["effective_date"]
                previous = json.dumps({"amount": cash_row["amount_decimal"], "effective_date": cash_row["effective_date"],
                                       "booking_date": event_day, "value_date": value_day}, sort_keys=True)
                replacement = json.dumps({"amount": signature[2], "effective_date": signature[5],
                                          "booking_date": signature[5], "value_date": tax_day}, sort_keys=True)
                connection.execute("UPDATE positions SET amount_decimal=?,effective_date=? WHERE position_id=?",
                                   (signature[2], signature[5], cash_row["position_id"]))
                connection.execute("UPDATE events SET booking_date=?,value_date=? WHERE event_id=?", (signature[5], tax_day, event_id))
                connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event',?,'link',?,?)",
                                   (uuid4().hex, import_id, event_id, item.document_id, f"position:{cash_row['position_id']}", signature_json, now))
                connection.execute(
                    "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at) "
                    "VALUES(?,?,?,?,'import','event',?,'set',?,?,?)",
                    (uuid4().hex, import_id, event_id, item.document_id, f"cash_booking:{cash_row['position_id']}", previous, replacement, now))
                metadata_conflict_notices.append(
                    "Reportbuchung bestätigt die Gutschrift; Betrag und Buchungstag der Geldposition folgen der Reportbuchung (nach Steuern).")
                event_changed = True
                continue
            dimension = (account_id, signature[1], signature[3], signature[5])
            linked_cash_position = None
            if report_transaction_pair and movement.movement_type == "cash":
                candidate_depot_ids = tuple(sorted({entry.account_id for entry in item.movements
                                                    if entry.movement_type == "quantity" and entry.account_id}))
                cash_matches = tuple(row for row in existing_positions
                                     if row["instrument_id"] is None and row["currency"] == movement.currency
                                     and row["effective_date"] == movement.date.isoformat()
                                     and (row["account_id"] == account_id or self._cash_accounts_share_depot_link(
                                         connection, event_id, account_id, row["account_id"], movement.date, candidate_depot_ids)))
                if len(cash_matches) == 1 and cash_matches[0]["amount_decimal"] != movement.amount.text:
                    linked_cash_position = cash_matches[0]
            if by_dimension.get(dimension) or linked_cash_position is not None:
                if linked_cash_position is None:
                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Ergänzungsbeleg nennt für Konto, Anlage und Datum einen abweichenden Geld-/Stückbetrag")
                metadata_conflict_notices.append(
                    "Ergänzungsbeleg nennt für dieselbe Geldbewegung einen abweichenden Betrag; der vorhandene Buchungsbetrag bleibt erhalten."
                )
                incoming_text = json.dumps({"incoming": signature_json,
                                            "existing_amount": linked_cash_position["amount_decimal"]}, sort_keys=True)
                connection.execute(
                    "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
                    "VALUES(?,?,?,?,'import','event',?,'link',?,?)",
                    (uuid4().hex, import_id, event_id, item.document_id,
                     f"position:{linked_cash_position['position_id']}", incoming_text, now),
                )
                event_changed = True
                continue
            position_id = uuid4().hex
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date,depot_booked_on) VALUES(?,?,?,?,?,?,?,?,?)",
                               (position_id, event_id, account_id, signature[1], signature[2], signature[3], signature[4], signature[5],
                                self._depot_booked_on(movement)))
            if ((item.plugin_id, item.handler_id, item.kind) in _PURCHASE_LOT_KEYS
                    and movement.movement_type == "quantity" and movement.instrument_id
                    and compare_decimal_text(movement.amount.text, "0") > 0):
                # V10-117: Kauf als Zweitbeleg an der Reportbuchung. Kosten aus der tatsächlichen Belastung der
                # Buchung (einzige negative Geldposition), Gebühren aus der Abrechnung.
                cash_rows = connection.execute(
                    "SELECT amount_decimal,currency FROM positions WHERE event_id=? AND instrument_id IS NULL "
                    "AND amount_decimal IS NOT NULL AND amount_decimal LIKE '-%'", (event_id,)).fetchall()
                lot_exists = connection.execute(
                    "SELECT 1 FROM acquisition_lots l JOIN positions p ON p.position_id=l.origin_position_id "
                    "WHERE p.event_id=? LIMIT 1", (event_id,)).fetchone()
                if not lot_exists:
                    # Prüfbefund N5: ohne eindeutige Belastung Tranche mit unbekanntem Einstand.
                    cash_row = cash_rows[0] if len(cash_rows) == 1 else None
                    self._insert_purchase_lot(connection, item, movement, position_id,
                                              cash_row["amount_decimal"] if cash_row else None,
                                              cash_row["currency"] if cash_row else None)
            if ((item.plugin_id, item.handler_id, item.kind) in _SALE_LOT_KEYS
                    and movement.movement_type == "quantity" and movement.instrument_id
                    and compare_decimal_text(movement.amount.text, "0") < 0):
                # Prüfbefund H1 (25. November 2026): Verkauf als Zweitbeleg verbraucht die Tranchen FIFO wie der
                # comdirect-Primärbeleg; Erlös = tatsächliche Gutschrift der Buchung (einzige positive Geldposition).
                proceeds = connection.execute(
                    "SELECT amount_decimal,currency FROM positions WHERE event_id=? AND instrument_id IS NULL "
                    "AND amount_decimal IS NOT NULL AND amount_decimal NOT LIKE '-%'", (event_id,)).fetchall()
                proceeds_text, proceeds_currency = ((proceeds[0]["amount_decimal"], proceeds[0]["currency"])
                                                    if len(proceeds) == 1 else _zero_total_proceeds(item))
                self._allocate_sale_lots(connection, event_id, position_id, movement.account_id, movement.instrument_id,
                                         movement.amount.text, proceeds_text, proceeds_currency)
            connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event',?,'create',?,?)",
                               (uuid4().hex, import_id, event_id, item.document_id, f"position:{position_id}", signature_json, now))
            by_signature[signature] = [position_id]
            by_dimension.setdefault(dimension, []).append(signature)
            event_changed = True
        cash_days = ({value.value for value in item.dates if value.meaning == "value_date" and value.value}
                     or {movement.date for movement in item.movements if movement.movement_type == "cash" and movement.date})
        if (item.kind in _INCOME_EVENT_KINDS and (item.plugin_id, item.handler_id) not in STATEMENT_CASH_HANDLERS
                and len(cash_days) == 1):
            # Nachprüfung N4 (Nutzerentscheidung 7. Dezember 2026): Die Ertragsabrechnung an einer schon gebuchten
            # Reportzeile (V10-120) nennt die Valuta; sie bestimmt das Steuerjahr, der Buchungstag der Bank bleibt.
            # Die Geldbewegung trägt dann schon den Banktag (_align_cash_movement_to_target), die Valuta steht in dates.
            valuta = next(iter(cash_days)).isoformat()
            dates = connection.execute("SELECT booking_date,value_date FROM events WHERE event_id=?", (event_id,)).fetchone()
            if dates["value_date"] is None and dates["booking_date"] != valuta:
                connection.execute("UPDATE events SET value_date=? WHERE event_id=?", (valuta, event_id))
                connection.execute(
                    "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at) "
                    "VALUES(?,?,?,?,'import','event','value_date','set',NULL,?,?)",
                    (uuid4().hex, import_id, event_id, item.document_id, valuta, now))
                event_changed = True
        current_text = connection.execute("SELECT original_text FROM events WHERE event_id=?", (event_id,)).fetchone()[0]
        if item.original_text and current_text == item.original_text:
            connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event','original_text','link',?,?)",
                               (uuid4().hex, import_id, event_id, item.document_id, item.original_text, now))
        # Vor diesem Beleg gespeicherte Bestandteile, je Wert einzeln gezählt: Ein Beleg darf dieselbe Steuerart mehrfach
        # nennen (Gemeinschaftsdepot: Kapitalertragsteuer und Soli je Inhaber, z. B. 3,51 und 3,50 EUR). Widerspruch
        # besteht nur zu einem bereits gespeicherten abweichenden Wert, nicht zwischen den Zeilen desselben Belegs.
        stored_ids = {}
        stored_amounts = {}
        for row in connection.execute("SELECT component_id,component_type,component_subtype,amount_decimal,currency FROM event_components "
                                      "WHERE event_id=? ORDER BY component_id", (event_id,)):
            stored_ids.setdefault((row["component_type"], row["component_subtype"], row["amount_decimal"], row["currency"]), []).append(row["component_id"])
            stored_amounts.setdefault((row["component_type"], row["component_subtype"], row["currency"]), set()).add(row["amount_decimal"])
        for component in item.components:
            component_type = _financial_component_type(item, component)
            if component_type is None:
                continue
            key = (component_type, component.kind, self._decimal(component.amount), component.currency)
            if stored_ids.get(key):
                component_id = stored_ids[key].pop(0)
                connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event',?,'link',?,?)",
                                   (uuid4().hex, import_id, event_id, item.document_id, f"component:{component_id}", f"{key[2]}|{key[3]}", now))
                continue
            same_kind = stored_amounts.get((component_type, component.kind, component.currency), set())
            # Prüfbefund M4: Liegt für diese Art schon ein bekannter Wert eines anderen Belegs vor und ist kein gleicher
            # Wert mehr frei, wäre ein weiteres Exemplar eine Doppelzählung – auch bei gleichem Betrag.
            conflicting_known = component.amount is not None and any(value is not None for value in same_kind)
            if conflicting_known:
                raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Gebühren- oder Steuerbeleg widerspricht einem bereits gespeicherten Wert")
            component_id = uuid4().hex
            connection.execute("INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype,source_evidence_ids_json) VALUES (?,?,?,?,?,?,?)",
                               (component_id, event_id, component_type, key[2], key[3], component.kind,
                                json.dumps(component.source_evidence_ids, ensure_ascii=False)))
            connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event',?,'create',?,?)",
                               (uuid4().hex, import_id, event_id, item.document_id, f"component:{component_id}", f"{key[2]}|{key[3]}", now))
            event_changed = True
        if item.document_id not in existing_documents:
            connection.execute("INSERT OR IGNORE INTO event_documents(event_id,document_id,page_or_entry,source_role) VALUES (?,?,?,?)",
                               (event_id, item.document_id, item.candidate_id, "complement"))
        if item.original_text:
            current = connection.execute("SELECT original_text FROM events WHERE event_id=?", (event_id,)).fetchone()[0]
            # Der Zeilentext ist beleggebundener Quellenkontext. Ein Ergänzungsbeleg
            # darf einen abweichenden Text mitbringen, ohne den Primärtext zu ersetzen.
            if not current:
                connection.execute("UPDATE events SET original_text=? WHERE event_id=?", (item.original_text, event_id))
                connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at) VALUES(?,?,?,?,'import','event','original_text','set',NULL,?,?)",
                                   (uuid4().hex, import_id, event_id, item.document_id, item.original_text, now))
                event_changed = True
        if reference := dict(item.references).get("bank_reference"):
            context = event["reference_context"]
            if event["bank_reference"]:
                # Reportzeile und Abrechnung/Ertragsbeleg tragen verschiedene Referenzarten desselben Vorgangs –
                # in beiden Richtungen. Die vorhandene Referenz bleibt, die andere wird als Beitrag festgehalten.
                report_to_transaction = (
                    ((item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS)
                     and event["kind"] != "CASH_BOOKING")
                    or (item.plugin_id == "user.comdirect-ertraege" and event["kind"] == "CASH_BOOKING"
                        and connection.execute(
                            "SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                            "WHERE ed.event_id=? AND jd.plugin_id='comdirect.finanzreport' LIMIT 1", (event_id,)).fetchone() is not None))
                if event["bank_reference"] != reference and item.plugin_id != "baader.pdf" and not report_to_transaction:
                    raise ApplicationError(ErrorCode.SOURCE_CONFLICT, "Ergänzungsbeleg enthält eine abweichende Bankreferenz")
                if event["bank_reference"] == reference or report_to_transaction:
                    # Bei Abrechnung/Ertragsbeleg bleibt die Abrechnungsreferenz am Vorgang; die
                    # Report-Buchungsreferenz wird als Beitrag des Zweitbelegs festgehalten.
                    connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,?,?,'import','event','bank_reference','link',?,?)",
                                       (uuid4().hex, import_id, event_id, item.document_id, reference, now))
            else:
                cash_accounts = sorted({movement.account_id for movement in item.movements if movement.movement_type == "cash" and movement.account_id})
                context = "|".join(cash_accounts) if cash_accounts else None
                if context:
                    connection.execute("UPDATE events SET bank_reference=?, reference_context=? WHERE event_id=?", (reference, context, event_id))
                    connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at) VALUES(?,?,?,?,'import','event','bank_reference','set',NULL,?,?)",
                                       (uuid4().hex, import_id, event_id, item.document_id, reference, now))
                    event_changed = True
        if self._insert_import_cash_flow_classification(connection, item, event_id, import_id):
            event_changed = True
        if has_cash_movement:
            connection.execute(
                "UPDATE event_completeness_items SET resolved_by_import_id=? WHERE event_id=? AND item_kind='reason' AND item_text='Geldbewegung ist nur erwartet, noch nicht tatsächlich gebucht' AND resolved_by_import_id IS NULL",
                (import_id, event_id),
            )
        if dict(item.references).get("bank_reference"):
            connection.execute(
                "UPDATE event_completeness_items SET resolved_by_import_id=? WHERE event_id=? AND item_kind='notice' AND item_text=? AND resolved_by_import_id IS NULL",
                (import_id, event_id, BANK_REFERENCE_NOTICE),
            )
        event_changed = self._persist_import_notices(connection, item, event_id, import_id, automatic_notice,
                                                     tuple(metadata_conflict_notices)) or event_changed
        self._persist_event_instrument_attribution(connection, item, event_id, import_id)
        self._refresh_event_completeness(connection, event_id)
        self._apply_category_rule_to_event(connection, event_id, import_id)
        if event_changed:
            connection.execute("UPDATE events SET revision=revision+1 WHERE event_id=?", (event_id,))
        connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES (?,?,?,?,'import','event','evidence','link',?,?)",
                           (uuid4().hex, import_id, event_id, item.document_id, json.dumps({"candidate_id": item.candidate_id}), now))
        promote(connection,item,event_id,import_id,now,online_before)
        listed = assignment_item or item
        if listed.plugin_id in _RELEASABLE_COMPLEMENT_PLUGINS:
            # V10-126: vorhandener Eintrag (offener Beleg) bleibt; der Aufrufer setzt ihn auf „zugeordnet“.
            self._park_document_candidate(connection, listed, import_id, now, assigned_event_id=event_id)

    @staticmethod
    def _persist_import_notices(connection, item, event_id, import_id, automatic_notice=None, extra_notices=()):
        notices = []
        if automatic_notice:
            notices.append(automatic_notice)
        notices.extend(warning.message.strip() for warning in item.warnings if warning.message.strip())
        notices.extend(value.strip() for value in extra_notices if value and value.strip())
        inserted = False
        for notice in dict.fromkeys(notices):
            cursor = connection.execute(
                "INSERT OR IGNORE INTO event_completeness_items(item_id,event_id,item_text,item_kind,source_import_id) VALUES(?,?,?,'notice',?)",
                (uuid4().hex, event_id, notice, import_id),
            )
            inserted = inserted or cursor.rowcount > 0
        return inserted

    @staticmethod
    def _cash_accounts_share_depot_link(connection, event_id, candidate_cash_account_id, stored_cash_account_id, booking_date, candidate_depot_ids=()):
        stored_depot_ids = {row[0] for row in connection.execute(
            "SELECT DISTINCT account_id FROM positions WHERE event_id=? AND instrument_id IS NOT NULL", (event_id,))}
        if candidate_depot_ids and stored_depot_ids:
            depots = set(candidate_depot_ids) & stored_depot_ids
            if not depots:
                return False
        else:
            depots = set(candidate_depot_ids) or stored_depot_ids
        day = booking_date.isoformat()
        for depot_id in depots:
            def linked(cash_account_id):
                return connection.execute(
                    "SELECT 1 FROM depot_cash_account_links WHERE depot_account_id=? AND cash_account_id=? "
                    "AND (valid_from IS NULL OR valid_from<=?) AND (valid_to IS NULL OR valid_to>=?) LIMIT 1",
                    (depot_id, cash_account_id, day, day),
                ).fetchone() is not None
            if linked(candidate_cash_account_id) and linked(stored_cash_account_id):
                return True
        return False

    @staticmethod
    def _has_statement_origin(connection, item, event_id):
        """P7: Vorgang ist schon aus einer Buchungszeile desselben Kontoauszugstyps belegt."""
        if not (item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS):
            return False
        return connection.execute(
            "SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
            "WHERE ed.event_id=? AND jd.plugin_id=? AND jd.handler_id=? LIMIT 1",
            (event_id, item.plugin_id, item.handler_id),
        ).fetchone() is not None

    @staticmethod
    def _can_link_finanzreport_evidence(connection, item, event_id, stored_kind):
        """Erlaubt Zweitbelege nur bei exakt gleicher Kontobewegung und passender Belegherkunft."""
        from .online_precedence import pair as online_pdf_pair
        if online_pdf_pair(connection,item,event_id):
            return True
        report_candidate = (item.kind == "CASH_BOOKING" and (item.plugin_id, item.handler_id) in STATEMENT_CASH_HANDLERS)
        if report_candidate and stored_kind == "DIVIDEND" and SQLiteStore._income_report_targets(
                connection, item, event_ids=(event_id,)):
            # 4.73: Textbeweis gegen eine schon brutto gebuchte Gutschrift; Betrag und Tag übernimmt die Reportbuchung.
            return True
        if report_candidate:
            report_cash = tuple(movement for movement in item.movements if movement.movement_type == "cash")
            target = connection.execute("SELECT booking_date FROM events WHERE event_id=?", (event_id,)).fetchone()
            if (len(report_cash) != 1 or report_cash[0].date is None or target is None
                    or target["booking_date"] != report_cash[0].date.isoformat()):
                return False
        supported_events = TRANSACTION_DOCUMENT_KINDS
        baader_candidate = (item.plugin_id, item.handler_id, item.kind) in BAADER_TRADE_KINDS
        transaction_candidate = (item.plugin_id, item.handler_id, item.kind) in supported_events or baader_candidate
        if report_candidate:
            if stored_kind == "CASH_BOOKING":
                # Eine einzelne Reportzeile darf eine bereits vorhandene reine Geldbuchung als Zweitbeleg bestätigen.
                position_count = connection.execute(
                    "SELECT count(*) FROM positions WHERE event_id=?", (event_id,),
                ).fetchone()[0]
                if position_count != 1:
                    return False
            else:
                if stored_kind not in {value[2] for value in supported_events}:
                    return False
                origins = tuple((value[0], value[1]) for value in supported_events if value[2] == stored_kind)
                source_exists = connection.execute(
                    "SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                    "WHERE ed.event_id=? AND (" + " OR ".join("(jd.plugin_id=? AND jd.handler_id=?)" for _ in origins) + ") LIMIT 1",
                    (event_id, *(part for origin in origins for part in origin)),
                ).fetchone()
                # P7: Der Vorgang stammt aus einer Zeile desselben Kontoauszugstyps und wurde erst durch Stückangabe
                # (4.71) oder Abrechnung (4.60) zum Kauf/Verkauf; ein Wiederimport des Auszugs ist dann Zweitbeleg.
                if source_exists is None and not SQLiteStore._has_statement_origin(connection, item, event_id):
                    return False
        elif transaction_candidate:
            # 4.60: Ziel ist auch die Buchung im Baader-Perioden-Kontoauszug (CASH_BOOKING, Herkunft unten geprüft).
            if baader_candidate and stored_kind not in {item.kind, "CASH_BOOKING"}:
                return False
            if stored_kind == "CASH_BOOKING":
                # Ziel muss eine Kontoauszugsbuchung sein (comdirect-Finanzreport, ING-Girokontoauszug).
                statements = tuple(sorted(STATEMENT_CASH_HANDLERS))
                source_exists = connection.execute(
                    "SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                    "WHERE ed.event_id=? AND (" + " OR ".join("(jd.plugin_id=? AND jd.handler_id=?)" for _ in statements) + ") LIMIT 1",
                    (event_id, *(part for origin in statements for part in origin)),
                ).fetchone()
            elif (item.plugin_id, item.handler_id, item.kind) in {
                    ("user.comdirect-ertraege", "dividendengutschrift", "DIVIDEND"),
                    ("user.comdirect-ertraege", "ertragsgutschrift", "DIVIDEND"),
                } and stored_kind == "DIVIDEND":
                source_exists = connection.execute(
                    "SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                    "WHERE ed.event_id=? AND jd.plugin_id='user.comdirect-ertraege' "
                    "AND jd.handler_id IN ('dividendengutschrift','ertragsgutschrift') LIMIT 1",
                    (event_id,),
                ).fetchone()
            elif baader_candidate and stored_kind == item.kind:
                source_handler = "wertpapierkauf" if item.kind == "BUY" else "wertpapierverkauf"
                source_exists = connection.execute(
                    "SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                    "WHERE ed.event_id=? AND ((jd.plugin_id='user.comdirect-ertraege' AND jd.handler_id=?) "
                    "OR (jd.plugin_id='baader.pdf' AND jd.handler_id IN ('wertpapierabrechnung','kryptoabrechnung'))"
                    # 4.71: Krypto-Kauf, dessen Stücke schon aus dem Perioden-Kontoauszug gebucht sind.
                    " OR (? AND jd.plugin_id='baader.pdf' AND jd.handler_id='periodenkontoauszug')) LIMIT 1",
                    (event_id, source_handler, (item.plugin_id, item.handler_id, item.kind) in _CRYPTO_TRADE_KEYS),
                ).fetchone()
            else:
                return False
            if source_exists is None:
                return False
        else:
            return False

        cash = tuple(movement for movement in item.movements if movement.movement_type == "cash")
        # Baader- und ING-Abrechnungen belegen keine Kontobuchung (Geld nur erwartet); die Auszugsbuchung belegt sie (V10-138).
        # ING-Gutschriften sind nach dem Textbeweis bereits als durch die Auszugsbuchung bestätigt markiert (ACTUAL).
        ing_settlement = item.plugin_id == "user.ing-wertpapiere" and item.kind in {"BUY", "SELL", "DIVIDEND"}
        # V10-141: Baader-Dividende belegt keine Kontobuchung (Gutschrift nur erwartet); Ziel ist die Auszugsbuchung.
        baader_income = (item.plugin_id, item.handler_id, item.kind) == ("baader.pdf", "dividende", "DIVIDEND")
        # 4.61: Nach dem Textbeweis ist auch die Baader-Gutschrift durch die Auszugsbuchung bestätigt (ACTUAL).
        allowed_cash_status = ({"EXPECTED"} if baader_candidate
                               else {"EXPECTED", "ACTUAL"} if ing_settlement or baader_income else {"ACTUAL"})
        if (len(cash) != 1 or cash[0].amount is None or not cash[0].account_id or not cash[0].currency
                or not cash[0].date or cash[0].status not in allowed_cash_status):
            return False
        if baader_candidate:
            quantity = tuple(movement for movement in item.movements if movement.movement_type == "quantity")
            if (len(quantity) != 1 or not quantity[0].account_id or not quantity[0].instrument_id
                    or quantity[0].amount is None or not quantity[0].date):
                return False
        movement = cash[0]
        position_date_column = "e.booking_date" if report_candidate else "p.effective_date"
        rows = connection.execute(
            "SELECT p.position_id,p.account_id FROM positions p JOIN events e ON e.event_id=p.event_id "
            "WHERE p.event_id=? AND p.instrument_id IS NULL AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL AND "
            + position_date_column + "=? ORDER BY p.position_id",
            (event_id, movement.currency, movement.amount.text, movement.date.isoformat()),
        ).fetchall()
        candidate_depot_ids = tuple(sorted({entry.account_id for entry in item.movements
                                            if entry.movement_type == "quantity" and entry.account_id}))
        rows = tuple(row for row in rows if row["account_id"] == movement.account_id or
                     SQLiteStore._cash_accounts_share_depot_link(connection, event_id, movement.account_id,
                                                                 row["account_id"], movement.date, candidate_depot_ids))
        if len(rows) != 1:
            if rows:
                return False
            if baader_candidate:
                return False
            mismatches = connection.execute(
                "SELECT position_id,account_id,amount_decimal FROM positions WHERE event_id=? AND instrument_id IS NULL "
                "AND currency=? AND effective_date=? ORDER BY position_id",
                (event_id, movement.currency, movement.date.isoformat()),
            ).fetchall()
            mismatches = tuple(row for row in mismatches if row["account_id"] == movement.account_id or
                               SQLiteStore._cash_accounts_share_depot_link(connection, event_id, movement.account_id,
                                                                           row["account_id"], movement.date, candidate_depot_ids))
            if len(mismatches) != 1 or mismatches[0]["amount_decimal"] == movement.amount.text:
                return False
        if baader_candidate and stored_kind == item.kind:
            # Ziel ist ein vorhandener Kauf/Verkauf: er muss die Stücke bereits tragen. Eine reine Auszugsbuchung
            # (4.60) erhält die Stückbewegung erst durch diese Abrechnung.
            quantity = next(movement for movement in item.movements if movement.movement_type == "quantity")
            quantity_day = quantity.date.isoformat()
            if (item.plugin_id, item.handler_id, item.kind) in _CRYPTO_TRADE_KEYS:
                # 4.71: Aus dem Kontoauszug gebuchte Stücke liegen am Buchungstag der Geldposition, nicht am Handelstag.
                booked = connection.execute("SELECT DISTINCT effective_date FROM positions WHERE event_id=? AND instrument_id IS NULL",
                                            (event_id,)).fetchall()
                quantity_day = booked[0][0] if len(booked) == 1 else quantity_day
            quantity_rows = connection.execute(
                "SELECT position_id FROM positions WHERE event_id=? AND account_id=? AND instrument_id=? "
                "AND quantity_decimal=? COLLATE PORTMAN_DECIMAL AND effective_date=? ORDER BY position_id",
                (event_id, quantity.account_id, quantity.instrument_id, quantity.amount.text, quantity_day),
            ).fetchall()
            return len(quantity_rows) == 1
        return True

    def _refresh_touched_balance_index(self, connection, candidates, created_event_ids, revision):
        touched = set()
        for item, _action, _target_id in candidates:
            for movement in item.movements:
                if not movement.account_id:
                    continue
                asset_key = f"CURRENCY:{movement.currency}" if movement.movement_type == "cash" else f"INSTRUMENT:{movement.instrument_id}"
                touched.add((movement.account_id, asset_key, movement.currency if movement.movement_type == "cash" else None, movement.instrument_id if movement.movement_type == "quantity" else None))
            if item.report_snapshot is not None:
                snapshot = item.report_snapshot
                if snapshot.depot_account_id:
                    for position in snapshot.positions:
                        if position.instrument_id:
                            touched.add((snapshot.depot_account_id, f"INSTRUMENT:{position.instrument_id}", None, position.instrument_id))
        self._refresh_balance_index_assets(connection, touched, revision)

    @staticmethod
    def _unknown_purchase_keys(connection) -> frozenset:
        """Depot, Wertpapier und Tag aller Käufe ohne belegte Stückzahl (Kennzeichen für den Bestandsindex)."""
        if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='position_cash_types'").fetchone() is None:
            return frozenset()
        return frozenset((row["depot_account_id"], row["instrument_id"], row["effective_date"])
                         for row in connection.execute(_UNKNOWN_QUANTITY_PURCHASE_SQL.format(where="")))

    @staticmethod
    def _refresh_unknown_purchase_series(connection, before: frozenset, revision) -> None:
        """Prüfbefund B1 (30. November 2026): Buchungsart und Wertpapierzuordnung eines Kaufs ohne Stückzahl berühren
        keine Stückposition; die Depot-/Wertpapierreihe wird daher neu gebaut, sobald sich ein Kennzeichen ändert."""
        changed = {(depot, instrument) for depot, instrument, _day in before ^ SQLiteStore._unknown_purchase_keys(connection)}
        if changed:
            SQLiteStore._refresh_balance_index_assets(
                connection, {(depot, f"INSTRUMENT:{instrument}", None, instrument) for depot, instrument in changed}, revision)

    @staticmethod
    def _late_booked_rows(rows) -> tuple:
        """4.81: Stückpositionen, deren Depotbuchungstag laut Beleg nach dem Handelstag liegt: (Handelstag, Buchungstag, Stück)."""
        return tuple((row["effective_date"], row["depot_booked_on"], row["quantity_decimal"]) for row in rows
                     if row["depot_booked_on"] and row["quantity_decimal"] is not None
                     and row["depot_booked_on"] > row["effective_date"])

    @staticmethod
    def _depot_booked_column(connection) -> str:
        """Ältere Schemastände (vor Migration 0064) kennen keinen Depotbuchungstag: dann unbekannt."""
        columns = {row[1] for row in connection.execute("PRAGMA table_info(positions)")}
        return "p.depot_booked_on" if "depot_booked_on" in columns else "NULL AS depot_booked_on"

    @staticmethod
    def _negated_decimal(text: str) -> str:
        value = canonical_decimal(text)
        return value[1:] if value.startswith("-") else value if value == "0" else "-" + value

    @staticmethod
    def _late_booked_values(late_rows, report_day: str) -> list[str]:
        """Stück, die am Reportstichtag gehandelt, aber erst danach im Depot gebucht sind (im Report nicht enthalten)."""
        return [quantity for traded, booked, quantity in late_rows if traded <= report_day < booked]

    @staticmethod
    def _refresh_balance_index_assets(connection, touched, revision):
        """Baut nur berührte Konten-/Währungs- oder Konten-/Instrumentreihen aus der Buchungsquelle neu."""
        # Ältere Schemastände (Migrationen vor 0049) kennen noch keine Buchungsarten je Geldposition.
        has_cash_types = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='position_cash_types'").fetchone() is not None
        booked_column = SQLiteStore._depot_booked_column(connection)
        for account_id, asset_key, currency, instrument_id in touched:
            opening_rows = connection.execute("SELECT o.effective_date,p.amount_decimal,p.quantity_decimal FROM opening_entries o JOIN positions p ON p.position_id=o.position_id WHERE p.account_id=? AND ((? IS NOT NULL AND p.currency=?) OR (? IS NOT NULL AND p.instrument_id=?)) ORDER BY o.effective_date", (account_id, currency, currency, instrument_id, instrument_id)).fetchall()
            rows = connection.execute("SELECT p.effective_date,p.amount_decimal,p.quantity_decimal," + booked_column + ",e.completeness,e.event_id FROM positions p JOIN events e ON e.event_id=p.event_id LEFT JOIN opening_entries o ON o.event_id=e.event_id WHERE p.account_id=? AND o.event_id IS NULL AND ((? IS NOT NULL AND p.currency=?) OR (? IS NOT NULL AND p.instrument_id=?)) ORDER BY p.effective_date,p.position_id", (account_id, currency, currency, instrument_id, instrument_id)).fetchall()
            resets = connection.execute("SELECT effective_date,residual_quantity FROM corporate_action_resets WHERE account_id=? AND instrument_id=? ORDER BY effective_date", (account_id, instrument_id)).fetchall() if instrument_id else ()
            late_booked = SQLiteStore._late_booked_rows(rows) if instrument_id else ()
            unknown_purchase_days = {row["effective_date"] for row in connection.execute(
                "SELECT effective_date FROM (" + _UNKNOWN_QUANTITY_PURCHASE_SQL.format(where="") + ") "
                "WHERE depot_account_id=? AND instrument_id=?", (account_id, instrument_id))} if instrument_id and has_cash_types else set()
            reports = connection.execute(
                    "SELECT s.report_id,s.as_of,portman_sum_decimal(p.quantity_decimal) quantity_decimal,"
                    + _EXPORT_REPORT_SQL.format(alias="s") + " is_export FROM depot_report_snapshots s "
                "JOIN depot_report_positions p ON p.report_id=s.report_id "
                    "WHERE s.depot_account_id=? AND p.instrument_id=? GROUP BY s.report_id,s.as_of ORDER BY s.as_of,s.report_id",
                (account_id, instrument_id),
            ).fetchall() if instrument_id else ()
            dates = sorted({row["effective_date"] for row in (*opening_rows, *rows)} | {row["effective_date"] for row in resets}
                           | {row["as_of"] for row in reports} | unknown_purchase_days)
            by_date = {}
            for row in opening_rows:
                by_date.setdefault(row["effective_date"], {"openings": [], "positions": [], "reports": []})["openings"].append(row)
            for row in rows:
                by_date.setdefault(row["effective_date"], {"openings": [], "positions": [], "reports": []})["positions"].append(row)
            for row in resets:
                by_date.setdefault(row["effective_date"], {"openings": [], "positions": [], "reports": []})["reset"] = row["residual_quantity"]
            for day in unknown_purchase_days:
                by_date.setdefault(day, {"openings": [], "positions": [], "reports": []})["unknown_purchase"] = True
            for row in reports:
                by_date.setdefault(row["as_of"], {"openings": [], "positions": [], "reports": []})["reports"].append(row)
            connection.execute("DELETE FROM balance_index WHERE account_id=? AND asset_key=?", (account_id, asset_key))
            running = "0"
            # Nutzerauftrag 7. Dezember 2026: Ein Kryptokonto ohne Report gilt ab der ersten Stückbuchung als aus Buchungen
            # berechnet (Kryptokonten haben keine Depotauszüge). Depots bleiben ohne Anker (Eröffnung/Report) unbekannt
            # (V10-209: sonst fehlten nicht importierte frühere Käufe unbemerkt).
            known = (SQLiteStore._bookings_anchor_bestand(connection, account_id, instrument_id, reports)
                     or SQLiteStore._bookings_match_first_report(rows, reports, opening_rows, resets, unknown_purchase_days))
            complete = True
            has_prior_report = False
            for day in dates:
                opening_rows_for_day = by_date[day]["openings"]
                positions_for_day = by_date[day]["positions"]
                if opening_rows_for_day:
                    known = True
                    running = "0"
                    complete = True
                reset = by_date[day].get("reset")
                if reset is not None:
                    known, running, complete = True, reset, True
                    reset_event_ids = {row[0] for row in connection.execute("SELECT event_id FROM corporate_action_resets WHERE account_id=? AND instrument_id=? AND effective_date=?", (account_id,instrument_id,day))}
                    positions_for_day = [row for row in positions_for_day if row["event_id"] not in reset_event_ids]
                day_rows = (*opening_rows_for_day, *positions_for_day)
                day_values = [row["amount_decimal"] if currency else row["quantity_decimal"] for row in day_rows
                              if (row["amount_decimal"] if currency else row["quantity_decimal"]) is not None]
                # Bestand vor den Bewegungen des Tages (nur ohne Eröffnung/Rücksetzung am selben Tag belastbar).
                unknown_purchase = by_date[day].get("unknown_purchase", False)
                before_day = (running if known and complete and has_prior_report and not opening_rows_for_day and reset is None
                              and day_values and not unknown_purchase else None)
                if known and unknown_purchase:
                    # Kauf ohne belegte Stückzahl: Bestand ab diesem Tag unvollständig, bis ein Report ihn wieder belegt.
                    complete = False
                if known:
                    running = sum_decimal_text([running, *day_values])
                    complete = complete and all(
                        (row["amount_decimal"] if currency else row["quantity_decimal"]) is not None
                        and ("completeness" not in row.keys() or row["completeness"] == "complete") for row in day_rows
                    )
                report_rows = by_date[day]["reports"]
                if report_rows:
                    # Nutzerentscheidung 28. November 2026: Ein Report vom Tagesende (Finanzreport/Depotauszug) bestimmt
                    # den Stichtagsbestand vor einem CSV-Export desselben Tages (im Tagesverlauf gezogen); der Export
                    # wird nur gegen den erwarteten Bestand abgeglichen.
                    governing = [row for row in report_rows if not row["is_export"]] or report_rows
                    report_quantities = {row["quantity_decimal"] for row in governing}
                    # Auftrag 4.81: Stücke mit Handelstag bis zum Stichtag, die die Bank erst danach im Depot bucht, enthält
                    # der Report noch nicht – Abgleich ohne sie, danach zählen sie zusätzlich zum Reportbestand.
                    late_values = SQLiteStore._late_booked_values(late_booked, day)
                    expected_quantity = (sum_decimal_text([running, *(SQLiteStore._negated_decimal(value) for value in late_values)])
                                         if has_prior_report and known and complete else None)
                    # Nutzerentscheidung 28. November 2026: Ein CSV-Export, der exakt den Bestand vor den Bewegungen des
                    # Stichtags zeigt, wurde vor diesen Buchungen gezogen – Abgleich gegen diesen Stand, und der Bestand
                    # läuft einschließlich der Tagesbewegungen weiter.
                    before_day_export = (
                        before_day is not None and all(row["is_export"] for row in governing) and len(report_quantities) == 1
                        and compare_decimal_text(next(iter(report_quantities)), before_day) == 0
                        and compare_decimal_text(next(iter(report_quantities)), running) != 0)
                    if before_day_export:
                        expected_quantity = before_day
                    # Gruppe 2 der comdirect-Abweichungen (29. November 2026): Gibt es am selben Tag zusätzlich einen
                    # Report vom Tagesende, gilt für einen Export, der exakt den Stand vor den Tagesbewegungen zeigt,
                    # dieselbe Regel – er wird gegen diesen Stand abgeglichen; der Tagesend-Report bestimmt den Bestand.
                    exports_before_day = {
                        row["report_id"] for row in report_rows
                        if row["is_export"] and before_day is not None and len(report_quantities) == 1
                        and compare_decimal_text(row["quantity_decimal"], before_day) == 0
                        and compare_decimal_text(row["quantity_decimal"], running) != 0}
                    for report in report_rows:
                        # Migration 0055: je Report UND Wertpapier (vorher überschrieb jede Reihe den Wert der vorherigen).
                        expected_for_report = (before_day if report["report_id"] in exports_before_day
                                               else expected_quantity if len(report_quantities) == 1 else None)
                        connection.execute(
                            "INSERT INTO depot_report_reconciliations(report_id,instrument_id,expected_quantity_decimal,data_revision) "
                            "VALUES(?,?,?,?) ON CONFLICT(report_id,instrument_id) DO UPDATE SET "
                            "expected_quantity_decimal=excluded.expected_quantity_decimal,data_revision=excluded.data_revision",
                            (report["report_id"], instrument_id, expected_for_report, revision),
                        )
                    if before_day_export:
                        has_prior_report = True  # running (inkl. Tagesbewegungen), known und complete bleiben
                    elif len(report_quantities) == 1:
                        running, known, complete = sum_decimal_text([next(iter(report_quantities)), *late_values]), True, True
                        has_prior_report = True
                    else:
                        running, known, complete = "0", False, False
                        has_prior_report = False
                value = running if known else None
                status = ("complete" if complete else "incomplete") if known else "unknown"
                connection.execute("INSERT INTO balance_index(account_id,asset_key,currency,instrument_id,as_of,value_decimal,value_rational,completeness,data_revision) VALUES (?,?,?,?,?,?,NULL,?,?)", (account_id, asset_key, currency, instrument_id, day, value, status, revision))
        # Nicht berührte Reihen bleiben fachlich gleich, gehören aber nach dem
        # atomaren Update ebenfalls zur jetzt veröffentlichten Gesamtrevision.
        connection.execute("UPDATE balance_index SET data_revision=? WHERE data_revision<>?", (revision, revision))
        connection.execute("UPDATE depot_report_reconciliations SET data_revision=? WHERE data_revision<>?", (revision, revision))

    def save_tax_subject(self, value: TaxSubjectInput) -> TaxSubject:
        requested_id = value.tax_subject_id or uuid4().hex
        account_ids = tuple(sorted(set(value.account_ids)))
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM tax_subjects WHERE tax_subject_id=?", (requested_id,)).fetchone()
            if row is None and value.expected_revision is not None:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Steuerbezug wurde geändert oder entfernt")
            if row is not None and row["revision"] != value.expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Steuerbezug wurde geändert; bitte neu laden")
            before = None if row is None else {
                "bank_owner_context": row["bank_owner_context"], "owner_label": row["owner_label"],
                "account_ids": [item[0] for item in connection.execute(
                    "SELECT account_id FROM tax_subject_accounts WHERE tax_subject_id=? ORDER BY account_id", (requested_id,))],
                "revision": row["revision"], "no_church_tax": bool(row["no_church_tax"]),
            }
            found = {row[0] for row in connection.execute(
                f"SELECT account_id FROM accounts WHERE account_id IN ({','.join('?' for _ in account_ids)})", account_ids)}
            if found != set(account_ids):
                raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein zugeordnetes Konto wurde nicht gefunden")
            revision = 1 if row is None else row["revision"] + 1
            if row is None:
                connection.execute("INSERT INTO tax_subjects(tax_subject_id,bank_owner_context,owner_label,revision,no_church_tax) "
                                   "VALUES(?,?,?,?,?)", (requested_id, value.bank_owner_context.strip(), value.owner_label.strip(),
                                                         revision, int(value.no_church_tax)))
            else:
                connection.execute("UPDATE tax_subjects SET bank_owner_context=?,owner_label=?,revision=?,no_church_tax=? WHERE tax_subject_id=?",
                                   (value.bank_owner_context.strip(), value.owner_label.strip(), revision, int(value.no_church_tax),
                                    requested_id))
                connection.execute("DELETE FROM tax_subject_accounts WHERE tax_subject_id=?", (requested_id,))
            connection.executemany("INSERT INTO tax_subject_accounts(tax_subject_id,account_id) VALUES(?,?)",
                                   ((requested_id, account_id) for account_id in account_ids))
            data_revision = self._bump_metadata_revision(connection)
            after = {"bank_owner_context": value.bank_owner_context.strip(), "owner_label": value.owner_label.strip(),
                     "account_ids": list(account_ids), "revision": revision, "no_church_tax": value.no_church_tax}
            self._record_manual_change(connection, data_revision, "tax_subject", requested_id,
                                       "update" if before else "create", before, after)
            return TaxSubject(requested_id, value.bank_owner_context.strip(), value.owner_label.strip(), account_ids, revision,
                              value.no_church_tax)

    def get_tax_institution_setting(self, institution: str) -> TaxInstitutionSetting:
        label = institution.strip()
        if not label:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geldinstitut fehlt")
        key = label.casefold()
        connection = self.connect()
        try:
            row = connection.execute("SELECT institution,track_loss_pots,revision FROM tax_institution_settings WHERE institution_key=?",
                                     (key,)).fetchone()
            return (TaxInstitutionSetting(row["institution"], bool(row["track_loss_pots"]), row["revision"])
                    if row else TaxInstitutionSetting(label, True, 0))
        finally:
            connection.close()

    def save_tax_institution_setting(self, value: TaxInstitutionSettingInput) -> TaxInstitutionSetting:
        label = value.institution.strip()
        key = label.casefold()
        with self.transaction() as connection:
            row = connection.execute("SELECT institution,track_loss_pots,revision FROM tax_institution_settings WHERE institution_key=?",
                                     (key,)).fetchone()
            revision = row["revision"] if row else 0
            if revision != value.expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Einstellung wurde geändert; bitte neu laden")
            before = ({"institution": row["institution"], "track_loss_pots": bool(row["track_loss_pots"]), "revision": revision}
                      if row else None)
            new_revision = revision + 1
            connection.execute(
                "INSERT INTO tax_institution_settings(institution_key,institution,track_loss_pots,revision) VALUES(?,?,?,?) "
                "ON CONFLICT(institution_key) DO UPDATE SET institution=excluded.institution,"
                "track_loss_pots=excluded.track_loss_pots,revision=excluded.revision",
                (key, label, int(value.track_loss_pots), new_revision),
            )
            data_revision = self._bump_metadata_revision(connection)
            self._record_manual_change(connection, data_revision, "tax_institution_setting", key,
                                       "update" if before else "create", before,
                                       {"institution": label, "track_loss_pots": value.track_loss_pots, "revision": new_revision})
            return TaxInstitutionSetting(label, value.track_loss_pots, new_revision)

    def get_tax_subject(self, tax_subject_id: str) -> TaxSubject:
        connection = self.connect()
        try:
            row = connection.execute("SELECT * FROM tax_subjects WHERE tax_subject_id=?", (tax_subject_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden")
            account_ids = tuple(item[0] for item in connection.execute(
                "SELECT account_id FROM tax_subject_accounts WHERE tax_subject_id=? ORDER BY account_id", (tax_subject_id,)))
            return TaxSubject(row["tax_subject_id"], row["bank_owner_context"], row["owner_label"], account_ids, row["revision"],
                              bool(row["no_church_tax"]))
        finally:
            connection.close()

    def list_tax_subjects(self, cursor: str | None = None, limit: int = 100) -> TaxSubjectPage:
        """Listet Steuerbezüge stabil und revisionsgebunden mit ihren Kontenzuordnungen."""
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            offset = 0
            if cursor:
                try:
                    cursor_revision, raw_offset = cursor.split(":", 1)
                    if int(cursor_revision) != revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Steuerbezüge wurden geändert; Liste neu starten")
                    offset = int(raw_offset)
                    if offset < 0:
                        raise ValueError("negativer Steuerbezugscursor")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Steuerbezugscursor ungültig") from error
            rows = connection.execute(
                "SELECT tax_subject_id,bank_owner_context,owner_label,revision,no_church_tax FROM tax_subjects "
                "ORDER BY bank_owner_context,owner_label,tax_subject_id LIMIT ? OFFSET ?", (limit + 1, offset),
            ).fetchall()
            more = len(rows) > limit
            selected = rows[:limit]
            account_ids: dict[str, list[str]] = {row["tax_subject_id"]: [] for row in selected}
            if selected:
                subject_ids = tuple(row["tax_subject_id"] for row in selected)
                marks = ",".join("?" for _ in subject_ids)
                for row in connection.execute(
                    f"SELECT tax_subject_id,account_id FROM tax_subject_accounts WHERE tax_subject_id IN ({marks}) ORDER BY tax_subject_id,account_id",
                    subject_ids,
                ):
                    account_ids[row["tax_subject_id"]].append(row["account_id"])
            items = tuple(TaxSubject(row["tax_subject_id"], row["bank_owner_context"], row["owner_label"],
                                     tuple(account_ids[row["tax_subject_id"]]), row["revision"], bool(row["no_church_tax"]))
                          for row in selected)
            next_cursor = f"{revision}:{offset + limit}" if more else None
            connection.commit()
            return TaxSubjectPage(items, next_cursor, revision)
        finally:
            connection.close()

    def save_exemption_order(self, value: ExemptionOrderInput) -> ExemptionOrder:
        with self.transaction() as connection:
            if connection.execute("SELECT 1 FROM tax_subjects WHERE tax_subject_id=?", (value.tax_subject_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden")
            row = connection.execute("SELECT revision FROM exemption_orders WHERE tax_subject_id=? AND tax_year=? ORDER BY revision DESC LIMIT 1",
                                     (value.tax_subject_id, value.tax_year)).fetchone()
            current_revision = row["revision"] if row else None
            if current_revision != value.expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Freistellungsauftrag wurde geändert; bitte neu laden")
            revision = 1 if current_revision is None else current_revision + 1
            before = None
            if current_revision is not None:
                previous = connection.execute(
                    "SELECT valid_from,valid_to,amount_decimal,revision FROM exemption_orders WHERE tax_subject_id=? AND tax_year=? AND revision=?",
                    (value.tax_subject_id, value.tax_year, current_revision),
                ).fetchone()
                before = {"valid_from": previous["valid_from"], "valid_to": previous["valid_to"],
                          "amount": previous["amount_decimal"], "revision": previous["revision"]}
            connection.execute("INSERT INTO exemption_orders(order_id,tax_subject_id,tax_year,valid_from,valid_to,amount_decimal,revision) VALUES(?,?,?,?,?,?,?)",
                               (uuid4().hex, value.tax_subject_id, value.tax_year, value.valid_from.isoformat(),
                                value.valid_to.isoformat() if value.valid_to else None, self._decimal(value.amount), revision))
            data_revision = self._bump_metadata_revision(connection)
            self._record_manual_change(connection, data_revision, "exemption_order", f"{value.tax_subject_id}:{value.tax_year}",
                                       "update" if before else "create", before, {
                                           "valid_from": value.valid_from.isoformat(),
                                           "valid_to": value.valid_to.isoformat() if value.valid_to else None,
                                           "amount": value.amount.text, "revision": revision,
                                       })
            return ExemptionOrder(value.tax_subject_id, value.tax_year, value.valid_from, value.valid_to, value.amount, revision)

    def get_latest_exemption_order(self, tax_subject_id: str, tax_year: int) -> ExemptionOrder | None:
        if tax_year < 1900:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Steuerjahr ungültig")
        connection = self.connect()
        try:
            if connection.execute("SELECT 1 FROM tax_subjects WHERE tax_subject_id=?", (tax_subject_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden")
            row = connection.execute(
                "SELECT valid_from,valid_to,amount_decimal,revision FROM exemption_orders WHERE tax_subject_id=? AND tax_year=? ORDER BY revision DESC LIMIT 1",
                (tax_subject_id, tax_year),
            ).fetchone()
            if row is None:
                return None
            return ExemptionOrder(tax_subject_id, tax_year, date.fromisoformat(row["valid_from"]),
                                  date.fromisoformat(row["valid_to"]) if row["valid_to"] else None,
                                  ExactValue(row["amount_decimal"]), row["revision"])
        finally:
            connection.close()

    def save_tax_consumption(self, value: TaxConsumptionInput) -> None:
        """Speichert belegte Verbrauchsfakten; gleiche Ereignisfakten sind idempotent."""
        with self.transaction() as connection:
            statement_id = self._tax_consumption_statement_id(value)
            before = self._tax_consumption_audit_state(connection, statement_id)
            if self._insert_tax_consumption(connection, value):
                data_revision = self._bump_metadata_revision(connection)
                if value.import_id is None:
                    self._record_manual_change(connection, data_revision, "tax_consumption", statement_id,
                                               "update" if before else "create", before,
                                               self._tax_consumption_audit_state(connection, statement_id))

    def _tax_consumption_statement_id(self, value: TaxConsumptionInput) -> str:
        facts = (value.tax_subject_id, value.tax_year, value.source_event_key, value.meaning, self._decimal(value.amount),
                 value.as_of.isoformat() if value.as_of else None, value.completeness)
        return sha256(json.dumps(facts, separators=(",", ":")).encode("utf-8")).hexdigest()

    @staticmethod
    def _tax_consumption_audit_state(connection: sqlite3.Connection, statement_id: str) -> dict | None:
        statement = connection.execute("SELECT * FROM tax_consumption_statements WHERE statement_id=?", (statement_id,)).fetchone()
        if statement is None:
            return None
        sources = [dict(row) for row in connection.execute(
            "SELECT document_id,import_id,source_role FROM tax_consumption_sources WHERE statement_id=? ORDER BY document_id,import_id,source_role",
            (statement_id,),
        )]
        return {"tax_subject_id": statement["tax_subject_id"], "tax_year": statement["tax_year"],
                "meaning": statement["meaning"], "amount": statement["amount_decimal"], "as_of": statement["as_of"],
                "completeness": statement["completeness"], "source_event_key": statement["source_event_key"], "sources": sources}

    def _insert_tax_consumption(self, connection: sqlite3.Connection, value: TaxConsumptionInput) -> bool:
        if connection.execute("SELECT 1 FROM tax_subjects WHERE tax_subject_id=?", (value.tax_subject_id,)).fetchone() is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden")
        if value.import_id and connection.execute("SELECT 1 FROM imports WHERE import_id=?", (value.import_id,)).fetchone() is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Importquelle nicht gefunden")
        amount = self._decimal(value.amount)
        statement_id = self._tax_consumption_statement_id(value)
        document_ids = tuple(sorted(set(value.source_document_ids)))
        existing_docs = {row[0] for row in connection.execute(
            f"SELECT document_id FROM documents WHERE document_id IN ({','.join('?' for _ in document_ids)})", document_ids)}
        if existing_docs != set(document_ids):
            raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein Steuerbeleg wurde nicht gefunden")
        cursor = connection.execute(
            "INSERT OR IGNORE INTO tax_consumption_statements(statement_id,tax_subject_id,tax_year,meaning,amount_decimal,as_of,completeness,source_event_key) VALUES(?,?,?,?,?,?,?,?)",
            (statement_id, value.tax_subject_id, value.tax_year, value.meaning, amount,
             value.as_of.isoformat() if value.as_of else None, value.completeness, value.source_event_key))
        changed = cursor.rowcount > 0
        for document_id in document_ids:
            source_id = sha256(f"{statement_id}|{document_id}|{value.import_id or ''}|primary".encode("utf-8")).hexdigest()
            cursor = connection.execute(
                "INSERT OR IGNORE INTO tax_consumption_sources(source_id,statement_id,document_id,import_id,source_role) VALUES(?,?,?,?, 'primary')",
                (source_id, statement_id, document_id, value.import_id))
            changed = changed or cursor.rowcount > 0
        return changed

    def get_tax_summary(self, tax_subject_id: str, tax_year: int, as_of: date | None = None) -> TaxSummary:
        if tax_year < 1900:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Steuerjahr ungültig")
        as_of = as_of or date(tax_year, 12, 31)
        if as_of.year != tax_year:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Stichtag muss im abgefragten Steuerjahr liegen")
        connection = self.connect()
        try:
            if connection.execute("SELECT 1 FROM tax_subjects WHERE tax_subject_id=?", (tax_subject_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Steuerbezug nicht gefunden")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            order_row = connection.execute(
                "SELECT * FROM exemption_orders WHERE tax_subject_id=? AND tax_year=? AND valid_from<=? AND (valid_to IS NULL OR valid_to>=?) ORDER BY revision DESC LIMIT 1",
                (tax_subject_id, tax_year, as_of.isoformat(), as_of.isoformat())).fetchone()
            order = ExemptionOrder(tax_subject_id, tax_year, date.fromisoformat(order_row["valid_from"]),
                                   date.fromisoformat(order_row["valid_to"]) if order_row["valid_to"] else None,
                                   ExactValue(order_row["amount_decimal"]), order_row["revision"]) if order_row else None
            rows = connection.execute(
                "SELECT DISTINCT s.* FROM tax_consumption_statements s JOIN tax_consumption_sources src ON src.statement_id=s.statement_id "
                "WHERE s.tax_subject_id=? AND s.tax_year=? AND (s.as_of IS NULL OR s.as_of<=?) ORDER BY s.as_of,s.statement_id",
                (tax_subject_id, tax_year, as_of.isoformat())).fetchall()
            source_dates = [date.fromisoformat(row["as_of"]) for row in rows if row["as_of"]]
            source_as_of = max(source_dates) if source_dates else None
            consumptions = []
            grouped = {}
            for row in rows:
                sources = tuple(item[0] for item in connection.execute(
                    "SELECT DISTINCT document_id FROM tax_consumption_sources WHERE statement_id=? ORDER BY document_id", (row["statement_id"],)))
                value = TaxConsumption(ExactValue(row["amount_decimal"]) if row["amount_decimal"] is not None else None,
                                       row["meaning"], date.fromisoformat(row["as_of"]) if row["as_of"] else None,
                                       sources, row["completeness"])
                consumptions.append(value)
                grouped.setdefault((row["source_event_key"] or row["statement_id"], row["meaning"]), []).append(value)

            facts = []
            conflict = False
            for observations in grouped.values():
                signatures = {(item.amount.text if item.amount else None, item.as_of, item.completeness) for item in observations}
                if len(signatures) > 1:
                    conflict = True
                    continue
                facts.append(observations[0])
            unknown = any(item.amount is None or item.as_of is None or item.completeness == "unknown" for item in facts)
            partial = conflict or unknown or any(item.completeness == "incomplete" for item in facts)
            cumulative = [item for item in facts if item.meaning == "cumulative"]
            individual = [item for item in facts if item.meaning == "individual"]
            used = None
            unresolved_chronology = False
            conflicting_baseline = False
            if facts and not conflict and not unknown:
                latest_date = max((item.as_of for item in cumulative if item.as_of), default=None)
                baselines = [item for item in cumulative if item.as_of == latest_date]
                if latest_date is None:
                    baselines = cumulative
                    unresolved_chronology = bool(cumulative and individual)
                elif any(item.as_of is None for item in individual):
                    unresolved_chronology = True
                conflicting_baseline = len({item.amount.text for item in baselines if item.amount}) > 1
                if conflicting_baseline or unresolved_chronology:
                    partial = True
                else:
                    base = baselines[0].amount.text if baselines and baselines[0].amount else "0"
                    additions = [item.amount.text for item in individual if latest_date is None or item.as_of is None or item.as_of > latest_date]
                    used = ExactValue(sum_decimal_text((base, *additions)))
            if not facts:
                completeness = "unknown"
            elif partial:
                completeness = "incomplete"
            else:
                completeness = "complete"
            available = None
            if used is not None and used.text.startswith("-"):
                # Nur Rückgaben belegt (negativer Einzelverbrauch): der vorherige Verbrauch fehlt.
                completeness = "incomplete"
            if order and used is not None and completeness == "complete":
                difference = sum_decimal_text((order.amount.text, "-" + used.text))
                if not difference.startswith("-"):
                    available = ExactValue(difference)
                else:
                    completeness = "incomplete"
            # V10-148: Jahresstand laut Bank (letzte Mitteilung bis zum Stichtag) ist die Referenz für „verfügbar“.
            account_ids = tuple(row[0] for row in connection.execute(
                "SELECT account_id FROM tax_subject_accounts WHERE tax_subject_id=?", (tax_subject_id,)))
            state = None
            if account_ids:
                state = connection.execute(
                    "SELECT s.* FROM tax_year_states s JOIN imports i ON i.import_id=s.import_id AND i.status='committed' "
                    "WHERE s.tax_year=? AND s.as_of IS NOT NULL AND s.as_of<=? AND s.tax_account_id IN ("
                    + ",".join("?" for _ in account_ids) + ") ORDER BY s.as_of DESC,s.created_at DESC LIMIT 1",
                    (tax_year, as_of.isoformat(), *account_ids)).fetchone()
            bank_available = bank_as_of = bank_document = None
            if state is not None:
                values = json.loads(state["values_json"])
                if "exemption_available_after" in values:
                    bank_available = ExactValue(values["exemption_available_after"])
                    bank_as_of = date.fromisoformat(state["as_of"])
                    bank_document = state["document_id"]
            # comdirect C1 / FNZ-Folge (11.12.2026): auch der Freibetragsstand laut Bank aus Verlustverrechnungen und
            # Jahresständen (z. B. Steuerübersicht im Finanzreport, FNZ-Freistellungsgründe) – der jüngste Stand gilt.
            if account_ids:
                marks = ",".join("?" for _ in account_ids)
                for row in connection.execute(
                        "SELECT l.as_of,l.document_id,l.pots_json FROM loss_offset_statements l JOIN imports i ON i.import_id=l.import_id "
                        "AND i.status='committed' WHERE l.tax_year=? AND l.as_of<=? AND (l.account_id IN (" + marks + ") OR "
                        "l.depot_account_id IN (" + marks + ")) ORDER BY l.as_of DESC,l.created_at DESC",
                        (tax_year, as_of.isoformat(), *account_ids, *account_ids)):
                    pot = next((pot for pot in json.loads(row["pots_json"])
                                if pot.get("pot") == "EXEMPTION_REMAINING" and pot.get("after") is not None), None)
                    if pot is None:
                        continue
                    pot_as_of = date.fromisoformat(row["as_of"])
                    if bank_as_of is None or pot_as_of > bank_as_of:
                        bank_available, bank_as_of, bank_document = ExactValue(pot["after"]), pot_as_of, row["document_id"]
                    break
            if bank_available is not None:
                later = [item for item in consumptions if item.meaning == "individual" and item.as_of and item.as_of > bank_as_of]
                if any(item.amount is None for item in later):
                    completeness = "incomplete"
                    used = available = None
                else:
                    available_text = sum_decimal_text([bank_available.text, *("-" + item.amount.text for item in later)])
                    available = ExactValue(available_text) if not available_text.startswith("-") else None
                    if order is not None and available is not None:
                        used = ExactValue(sum_decimal_text([order.amount.text, "-" + available.text]))
                        completeness = "complete" if not used.text.startswith("-") else "incomplete"
                        if completeness != "complete":
                            used = None
                    else:
                        used = None
                        completeness = "incomplete"
                source_as_of = max(filter(None, (source_as_of, bank_as_of)))

            # Wenn alle Einzelmitteilungen ihren Freistellungsverbrauch belegen (einschließlich der
            # bankenübergreifend erkannten 0 EUR bei voller Steuerlast), ist deren Summe die Kachelgrundlage.
            # So wird ein kumulierter Bankstand nicht zu einem Einzelverbrauch umgedeutet; er bleibt separat
            # als „Verfügbar laut Bank“ sichtbar. Unvollständige Einzelwerte fallen auf die bisherige Quellenkette zurück.
            if account_ids:
                from portman_v10.application.tax_analysis import infer_zero_exemption_if_full_tax

                detail_values = []
                detail_dates = []
                dated_details = []
                detail_count = 0
                detail_incomplete = False
                for event, components in self._tax_year_events(connection, tax_year, account_ids):
                    components = infer_zero_exemption_if_full_tax(components)
                    for component in components:
                        if component.component_type != "other" or component.subtype != "exemption_order_used":
                            continue
                        detail_count += 1
                        if component.amount is None or (component.currency or "EUR") != "EUR":
                            detail_incomplete = True
                            continue
                        detail_values.append(component.amount.text)
                        detail_dates.append(date.fromisoformat(event["tax_day"]))
                        dated_details.append((detail_dates[-1], component.amount.text))
                advance_rows = connection.execute(
                    "SELECT accrual_date,components_json FROM instrument_tax_notices WHERE tax_year=? AND depot_account_id IN ("
                    + ",".join("?" for _ in account_ids) + ")", (tax_year, *account_ids)).fetchall()
                from portman_v10.application.tax_analysis import infer_zero_exemption_for_advance

                for advance_row in advance_rows:
                    for component in infer_zero_exemption_for_advance(json.loads(advance_row["components_json"])):
                        if component.get("category") != "tax_detail" or component.get("kind") != "exemption_order_used":
                            continue
                        detail_count += 1
                        amount, currency = component.get("amount"), component.get("currency")
                        if amount is None or (currency or "EUR") != "EUR":
                            detail_incomplete = True
                            continue
                        detail_values.append(amount)
                        if advance_row["accrual_date"]:
                            detail_dates.append(date.fromisoformat(advance_row["accrual_date"]))
                        dated_details.append((date.fromisoformat(advance_row["accrual_date"]) if advance_row["accrual_date"] else None,
                                              amount))
                if detail_count and not detail_incomplete:
                    used = ExactValue(sum_decimal_text(detail_values or ["0"]))
                    available = None
                    if order is not None:
                        difference = sum_decimal_text((order.amount.text, "-" + used.text.lstrip("-")))
                        if used.text.startswith("-"):
                            difference = sum_decimal_text((order.amount.text, used.text.lstrip("-")))
                        if not difference.startswith("-"):
                            available = ExactValue(difference)
                            completeness = "complete"
                        else:
                            completeness = "incomplete"
                    else:
                        completeness = "complete"
                    if detail_dates:
                        source_as_of = max(filter(None, (source_as_of, max(detail_dates))))
                    # FNZ-Folge (11.12.2026): Der Bankstand „verbleibend“ belegt den Verbrauch bis zu seinem Stichtag. Ergibt
                    # Auftrag − Summe der Einzelverbräuche bis dahin einen anderen Rest, fehlt ein Beleg: nicht „vollständig“.
                    # („vorher“ ist nicht bankübergreifend der eingereichte Auftrag, z. B. ING: Rest vor dem Geschäft.)
                    if (completeness == "complete" and order is not None and bank_available is not None
                            and all(day is not None for day, _ in dated_details)):
                        own_used = sum_decimal_text([amount for day, amount in dated_details if day <= bank_as_of] or ["0"])
                        if Decimal(order.amount.text) - Decimal(own_used) != Decimal(bank_available.text):
                            completeness = "incomplete"
            # Baader B5: Ein ganzjähriger Auftrag über 0 € lässt keine Freistellung zu. Fehlt ein belegter Verbrauch, ist er 0 und
            # nichts verfügbar – als abgeleitet gekennzeichnet. Ein belegter Verbrauch > 0 bleibt stehen (dann „unvollständig“).
            from portman_v10.application.tax_analysis import zero_order_covers_year

            derived = False
            if used is None and zero_order_covers_year(order, tax_year, as_of):
                used, available, completeness, derived = ExactValue("0"), ExactValue("0"), "complete", True
            return TaxSummary(tax_subject_id, tax_year, order, tuple(consumptions), used, available,
                             source_as_of, completeness, revision, bank_available, bank_as_of, bank_document, derived)
        finally:
            connection.close()

    def list_possible_duplicate_transactions(self, cursor: str | None = None, limit: int = 100):
        """Listet mögliche bestehende Doppelbuchungen lesend auf; es wird nichts zusammengeführt oder gelöscht."""
        from itertools import combinations
        from portman_v10.application.contracts import ApplicationError, ErrorCode

        if not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            offset = 0
            if cursor:
                try:
                    cursor_revision, cursor_offset = cursor.split(":", 1)
                    if int(cursor_revision) != revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Dublettenliste wurde geändert; Liste neu starten")
                    offset = int(cursor_offset)
                    if offset < 0:
                        raise ValueError("negativer Dublettencursor")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Dubletten-Cursor ungültig") from error

            rows = connection.execute(
                "WITH candidate_groups AS ("
                " SELECT kind,booking_date FROM events e WHERE EXISTS(SELECT 1 FROM positions p WHERE p.event_id=e.event_id)"
                " GROUP BY kind,booking_date HAVING COUNT(*)>1) "
                "SELECT e.event_id,e.kind,e.booking_date,e.bank_reference,e.reference_context,e.counterparty,e.purpose,"
                "p.account_id,p.currency,p.amount_decimal,p.instrument_id,p.quantity_decimal,p.effective_date "
                "FROM candidate_groups g JOIN events e ON e.kind=g.kind AND e.booking_date=g.booking_date "
                "JOIN positions p ON p.event_id=e.event_id ORDER BY e.booking_date,e.kind,e.event_id,"
                "p.account_id,p.currency,p.amount_decimal,p.instrument_id,p.quantity_decimal,p.effective_date"
            ).fetchall()
            events: dict[str, dict] = {}
            for row in rows:
                event = events.setdefault(row["event_id"], {
                    "kind": row["kind"], "booking_date": row["booking_date"],
                    "bank_reference": row["bank_reference"], "reference_context": row["reference_context"],
                    "counterparty": row["counterparty"], "purpose": row["purpose"], "positions": [],
                })
                event["positions"].append((row["account_id"], row["currency"], row["amount_decimal"],
                                            row["instrument_id"], row["quantity_decimal"], row["effective_date"]))

            def normalized(value: str | None) -> str | None:
                if not value or not value.strip():
                    return None
                return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()

            grouped: dict[tuple, list[tuple[str, dict]]] = {}
            for event_id, event in events.items():
                signature = (event["kind"], event["booking_date"], tuple(event["positions"]))
                grouped.setdefault(signature, []).append((event_id, event))

            pairs = []
            for (kind, booking_date, position_signature), members in grouped.items():
                if len(members) < 2:
                    continue
                for (first_id, first), (second_id, second) in combinations(sorted(members, key=lambda value: value[0]), 2):
                    first_reference = ((first["reference_context"].strip(), first["bank_reference"].strip())
                                       if first["reference_context"] and first["bank_reference"]
                                       and first["reference_context"].strip() and first["bank_reference"].strip() else None)
                    second_reference = ((second["reference_context"].strip(), second["bank_reference"].strip())
                                        if second["reference_context"] and second["bank_reference"]
                                        and second["reference_context"].strip() and second["bank_reference"].strip() else None)
                    if first_reference and second_reference and first_reference != second_reference:
                        continue
                    known_text_differs = False
                    uncertain = []
                    for field, label in (("counterparty", "counterparty"), ("purpose", "purpose")):
                        left, right = normalized(first[field]), normalized(second[field])
                        if left is not None and right is not None and left != right:
                            known_text_differs = True
                            break
                        if left is None or right is None:
                            uncertain.append(label)
                    if known_text_differs:
                        continue
                    if first_reference is None or second_reference is None:
                        uncertain.append("bank_reference")
                    facts = tuple(DuplicatePositionFact(
                        account_id=account_id, currency=currency,
                        amount=ExactValue(amount) if amount is not None else None,
                        instrument_id=instrument_id,
                        quantity=ExactValue(quantity) if quantity is not None else None,
                        effective_date=date.fromisoformat(effective_date),
                    ) for account_id, currency, amount, instrument_id, quantity, effective_date in position_signature)
                    pairs.append(PossibleDuplicatePair(
                        (first_id, second_id), date.fromisoformat(booking_date), kind, facts,
                        tuple(dict.fromkeys(uncertain)),
                    ))
            pairs.sort(key=lambda item: (item.booking_date, item.event_ids[0], item.event_ids[1]))
            page = pairs[offset:offset + limit]
            next_cursor = f"{revision}:{offset + limit}" if offset + limit < len(pairs) else None
            return PossibleDuplicatePage(tuple(page), next_cursor, revision, len(pairs))
        finally:
            connection.close()

    def search_transactions(self, query, *, _connection: sqlite3.Connection | None = None):
        from portman_v10.application.contracts import Search, TransactionPage, TransactionSummary

        if not isinstance(query, Search):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Suchanfrage hat den falschen Vertragstyp")
        owns_connection = _connection is None
        connection = _connection or self.connect()
        try:
            if owns_connection:
                connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            offset = 0
            if query.cursor:
                try:
                    cursor_revision, cursor_offset = query.cursor.split(":", 1)
                    if int(cursor_revision) != revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Buchungssuche wurde geändert; Suche neu starten")
                    offset = int(cursor_offset)
                    if offset < 0:
                        raise ValueError("negativer Suchcursor")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Suchcursor ungültig") from error

            # Eröffnungsbestand laut Finanzreport ist Startwert, keine Buchung: nicht in der Buchungsliste.
            clauses = ["1=1", "NOT EXISTS (SELECT 1 FROM opening_entries ro WHERE ro.event_id=e.event_id AND ro.source_kind='report')"]
            params = []
            if query.text.strip():
                needle = query.text.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                pattern = f"%{needle}%"
                # 30.11.2026: Treffer über Belege, Konten, Wertpapiere und Kennungen einmal je Abfrage als Menge sammeln
                # (nicht korrelierte UNION, Einstieg über die kleinen Stammtabellen) statt je Buchung sechs Unterabfragen;
                # gleiche Treffer, auf der Profilkopie gezielte Suchen etwa 0,23 s → 0,08 s je Abfrage.
                clauses.append("(lower(e.kind || ' ' || COALESCE(e.original_text,'') || ' ' || COALESCE(e.bank_reference,'') || ' ' || COALESCE(e.counterparty,'') || ' ' || COALESCE(e.purpose,'')) LIKE ? ESCAPE '\\' "
                               "OR e.event_id IN ("
                               "SELECT ed.event_id FROM documents d JOIN event_documents ed ON ed.document_id=d.document_id WHERE lower(d.original_name) LIKE ? ESCAPE '\\' "
                               "UNION SELECT p.event_id FROM accounts a JOIN positions p ON p.account_id=a.account_id WHERE lower(a.name || ' ' || COALESCE(a.institution,'')) LIKE ? ESCAPE '\\' "
                               "UNION SELECT p.event_id FROM instruments i JOIN positions p ON p.instrument_id=i.instrument_id WHERE lower(i.name) LIKE ? ESCAPE '\\' "
                               "UNION SELECT p.event_id FROM instrument_identifiers ii JOIN positions p ON p.instrument_id=ii.instrument_id WHERE lower(ii.value) LIKE ? ESCAPE '\\' "
                               "UNION SELECT p.event_id FROM account_identifiers ai JOIN positions p ON p.account_id=ai.account_id WHERE lower(ai.value) LIKE ? ESCAPE '\\' "
                               "UNION SELECT p.event_id FROM positions p WHERE lower(COALESCE(p.instrument_id,'')) LIKE ? ESCAPE '\\' OR lower(COALESCE(p.account_id,'')) LIKE ? ESCAPE '\\'))")
                params.extend((pattern,) * 8)
            if query.account_ids:
                marks = ",".join("?" for _ in query.account_ids)
                clauses.append(f"EXISTS (SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.account_id IN ({marks}))")
                params.extend(query.account_ids)
            if query.instrument_ids:
                marks = ",".join("?" for _ in query.instrument_ids)
                clauses.append(f"(EXISTS (SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.instrument_id IN ({marks})) "
                               f"OR EXISTS (SELECT 1 FROM event_instrument_attributions a WHERE a.event_id=e.event_id AND a.instrument_id IN ({marks})))")
                params.extend(query.instrument_ids)
                params.extend(query.instrument_ids)
            if query.kinds:
                marks = ",".join("?" for _ in query.kinds)
                clauses.append(f"e.kind IN ({marks})")
                params.extend(query.kinds)
            if query.completeness:
                clauses.append("e.completeness=?")
                params.append(query.completeness)
            if query.category_id:
                clauses.append(
                    "EXISTS (SELECT 1 FROM event_category_assignments ca WHERE ca.event_id=e.event_id AND ca.category_id=? "
                    "AND (ca.source_kind='manual' OR NOT EXISTS (SELECT 1 FROM event_category_assignments manual "
                    "WHERE manual.event_id=e.event_id AND manual.source_kind='manual')))"
                )
                params.append(query.category_id)
            for field in ("counterparty", "purpose"):
                value = getattr(query, field)
                if value and value.strip():
                    clauses.append(f"lower(COALESCE(e.{field},'')) LIKE ? ESCAPE '\\'")
                    params.append("%" + value.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
            if query.date_from:
                clauses.append("e.booking_date>=?")
                params.append(query.date_from.isoformat())
            if query.date_to:
                clauses.append("e.booking_date<=?")
                params.append(query.date_to.isoformat())
            if not query.include_inactive_accounts:
                clauses.append("NOT EXISTS (SELECT 1 FROM positions p JOIN accounts a ON a.account_id=p.account_id WHERE p.event_id=e.event_id AND a.active=0)")
            if query.currency:
                clauses.append("EXISTS (SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.currency=? AND p.amount_decimal IS NOT NULL)")
                params.append(query.currency)
            if query.minimum or query.maximum:
                amount_filters = []
                amount_params = []
                if query.minimum:
                    amount_filters.append("portman_sum_decimal(p.amount_decimal) COLLATE PORTMAN_DECIMAL>=?")
                    amount_params.append(query.minimum.text)
                if query.maximum:
                    amount_filters.append("portman_sum_decimal(p.amount_decimal) COLLATE PORTMAN_DECIMAL<=?")
                    amount_params.append(query.maximum.text)
                clauses.append("EXISTS (SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.amount_decimal IS NOT NULL "
                               + ("AND p.currency=? " if query.currency else "") + "GROUP BY p.currency HAVING " + " AND ".join(amount_filters) + ")")
                if query.currency:
                    params.append(query.currency)
                params.extend(amount_params)
            total_count = connection.execute(
                "SELECT COUNT(*) FROM events e WHERE " + " AND ".join(clauses), tuple(params),
            ).fetchone()[0]
            total_rows = connection.execute(
                "SELECT p.currency,portman_sum_decimal(p.amount_decimal) AS amount FROM events e "
                "JOIN positions p ON p.event_id=e.event_id AND p.instrument_id IS NULL "
                "AND p.currency IS NOT NULL AND p.amount_decimal IS NOT NULL WHERE " + " AND ".join(clauses) +
                " GROUP BY p.currency ORDER BY p.currency", tuple(params),
            ).fetchall()
            amount_totals = tuple((row["currency"], ExactValue(row["amount"])) for row in total_rows if row["amount"] is not None)
            rows = connection.execute(
                "SELECT e.event_id,e.booking_date,e.kind,e.completeness,e.original_text,e.bank_reference,e.counterparty,e.purpose,e.counterparty_evidence_ids_json,e.purpose_evidence_ids_json "
                "FROM events e WHERE " + " AND ".join(clauses) +
                " ORDER BY e.booking_date DESC,e.event_id DESC LIMIT ? OFFSET ?",
                (*params, query.limit + 1, offset),
            ).fetchall()
            has_more = len(rows) > query.limit
            selected = rows[:query.limit]
            event_ids = tuple(row["event_id"] for row in selected)
            position_groups = {event_id: [] for event_id in event_ids}
            classification_groups = {}
            if event_ids:
                marks = ",".join("?" for _ in event_ids)
                for row in connection.execute(
                    f"SELECT p.event_id,p.account_id,p.currency,p.amount_decimal,p.instrument_id,p.quantity_decimal,a.active "
                    f"FROM positions p JOIN accounts a ON a.account_id=p.account_id WHERE p.event_id IN ({marks}) ORDER BY p.event_id,p.position_id",
                    event_ids,
                ):
                    position_groups[row["event_id"]].append(row)
                attributed_instruments: dict[str, set[str]] = {}
                for attribution in connection.execute(
                    f"SELECT DISTINCT event_id,instrument_id FROM event_instrument_attributions WHERE event_id IN ({marks})", event_ids,
                ):
                    attributed_instruments.setdefault(attribution["event_id"], set()).add(attribution["instrument_id"])
                classification_groups = {row["event_id"]: row for row in connection.execute(
                    f"SELECT event_id,classification,source_kind,linked_event_id FROM (SELECT event_id,classification,source_kind,linked_event_id,ROW_NUMBER() OVER(PARTITION BY event_id ORDER BY CASE source_kind WHEN 'manual' THEN 0 ELSE 1 END,revision DESC,classification_id DESC) AS row_number FROM cash_flow_classifications WHERE event_id IN ({marks})) WHERE row_number=1",
                    event_ids,
                )}
                category_groups = {}
                for category in connection.execute(
                    f"SELECT a.event_id,a.category_id,c.name,a.source_kind,a.rule_id FROM event_category_assignments a "
                    f"JOIN cash_flow_categories c ON c.category_id=a.category_id WHERE a.event_id IN ({marks}) "
                    "ORDER BY a.event_id,CASE a.source_kind WHEN 'manual' THEN 0 ELSE 1 END,a.revision DESC,a.assignment_id",
                    event_ids,
                ):
                    category_groups.setdefault(category["event_id"], category)
            else:
                category_groups = {}
            summaries = []
            for row in selected:
                positions = position_groups[row["event_id"]]
                accounts = tuple(sorted({item["account_id"] for item in positions}))
                instruments = tuple(sorted({item["instrument_id"] for item in positions if item["instrument_id"]}
                                           | attributed_instruments.get(row["event_id"], set())))
                currencies = {item["currency"] for item in positions if item["currency"] and item["amount_decimal"] is not None}
                currency = next(iter(currencies)) if len(currencies) == 1 else None
                money = [item["amount_decimal"] for item in positions if item["currency"] == currency and item["amount_decimal"] is not None] if currency else []
                amount = ExactValue(sum_decimal_text(money)) if money else None
                quantity, quantity_instrument_id = _summarize_quantity(
                    (item["instrument_id"], item["quantity_decimal"]) for item in positions
                )
                summaries.append(TransactionSummary(
                    row["event_id"], date.fromisoformat(row["booking_date"]), row["kind"],
                    row["original_text"] or row["kind"], accounts, instruments, amount, currency,
                    all(bool(item["active"]) for item in positions), row["completeness"], quantity, quantity_instrument_id,
                    classification_groups[row["event_id"]]["classification"] if row["event_id"] in classification_groups else "unknown",
                    classification_groups[row["event_id"]]["source_kind"] if row["event_id"] in classification_groups else None,
                    classification_groups[row["event_id"]]["linked_event_id"] if row["event_id"] in classification_groups else None,
                    row["counterparty"], row["purpose"], tuple(json.loads(row["counterparty_evidence_ids_json"])),
                    tuple(json.loads(row["purpose_evidence_ids_json"])),
                    category_groups[row["event_id"]]["category_id"] if row["event_id"] in category_groups else None,
                    category_groups[row["event_id"]]["name"] if row["event_id"] in category_groups else None,
                    category_groups[row["event_id"]]["source_kind"] if row["event_id"] in category_groups else None,
                    category_groups[row["event_id"]]["rule_id"] if row["event_id"] in category_groups else None,
                    *self._completeness_values(connection, row["event_id"]),
                ))
            cursor = f"{revision}:{offset + query.limit}" if has_more else None
            return TransactionPage(tuple(summaries), cursor, revision, total_count, amount_totals)
        finally:
            if owns_connection:
                connection.close()

    def export_transactions(self, query: Search, format: Literal["csv", "json"] = "json") -> ExportPage:
        """Exportiert Buchungspositionen einer Suchseite aus einem konsistenten Snapshot."""
        from portman_v10.application.contracts import ApplicationError, ErrorCode
        if format not in {"csv", "json"}:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Exportformat muss csv oder json sein")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            page = self.search_transactions(query, _connection=connection)
            ids = tuple(item.event_id for item in page.items)
            rows = []
            positions = {event_id: [] for event_id in ids}
            if ids:
                marks = ",".join("?" for _ in ids)
                for position in connection.execute(
                    f"SELECT p.event_id,p.account_id,a.name account_name,p.currency,p.amount_decimal,p.instrument_id,i.name instrument_name,p.quantity_decimal "
                    f"FROM positions p JOIN accounts a ON a.account_id=p.account_id LEFT JOIN instruments i ON i.instrument_id=p.instrument_id "
                    f"WHERE p.event_id IN ({marks}) ORDER BY p.event_id,p.position_id", ids,
                ):
                    positions[position["event_id"]].append(position)
            for item in page.items:
                legs = positions[item.event_id] or [None]
                for leg in legs:
                    rows.append({
                        "event_id": item.event_id, "booking_date": item.booking_date.isoformat(), "kind": item.kind,
                        "description": item.description, "completeness": item.completeness,
                        "cash_flow_classification": item.cash_flow_classification,
                        "transfer_pair_event_id": item.transfer_pair_event_id,
                        "account_id": leg["account_id"] if leg else None, "account": leg["account_name"] if leg else None,
                        "currency": leg["currency"] if leg else None, "amount": leg["amount_decimal"] if leg else None,
                        "instrument_id": leg["instrument_id"] if leg else None,
                        "instrument": leg["instrument_name"] if leg else None,
                        "quantity": leg["quantity_decimal"] if leg else None,
                    })
            return ExportPage(format, render_export_page(rows, format, TRANSACTION_FIELDS), page.next_cursor, page.data_revision, len(rows))
        finally:
            connection.close()

    def export_balances(self, as_of: date, format: Literal["csv", "json"] = "json", cursor: str | None = None, limit: int = 100) -> ExportPage:
        """Liest und serialisiert nur eine Stichtagsseite; Cursor bindet an Datenrevision."""
        from portman_v10.application.contracts import ApplicationError, ErrorCode
        if format not in {"csv", "json"}:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Exportformat muss csv oder json sein")
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            offset = export_cursor(cursor, revision)
            if connection.execute("SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (revision,)).fetchone():
                raise ApplicationError(ErrorCode.STALE_REVISION, "Bestandsindex ist veraltet und muss neu aufgebaut werden")
            rows = connection.execute(
                "SELECT current.*,a.name account_name,i.name instrument_name FROM balance_index current "
                "JOIN accounts a ON a.account_id=current.account_id LEFT JOIN instruments i ON i.instrument_id=current.instrument_id "
                "WHERE current.as_of<=? AND NOT EXISTS (SELECT 1 FROM balance_index later WHERE later.account_id=current.account_id "
                "AND later.asset_key=current.asset_key AND later.as_of<=? AND later.as_of>current.as_of) "
                "ORDER BY current.account_id,current.asset_key LIMIT ? OFFSET ?",
                (as_of.isoformat(), as_of.isoformat(), limit + 1, offset),
            ).fetchall()
            more = len(rows) > limit
            selected = rows[:limit]
            exported = [{
                "as_of": as_of.isoformat(), "account_id": row["account_id"], "account": row["account_name"],
                "asset_key": row["asset_key"], "currency": row["currency"], "instrument_id": row["instrument_id"],
                "instrument": row["instrument_name"], "value": row["value_decimal"],
                "rational_value": row["value_rational"],
                "completeness": row["completeness"] if row["value_decimal"] is not None or row["value_rational"] is not None else "unknown",
            } for row in selected]
            next_cursor = f"{revision}:{offset + limit}" if more else None
            return ExportPage(format, render_export_page(exported, format, BALANCE_FIELDS), next_cursor, revision, len(exported))
        finally:
            connection.close()

    def suggest_recurring(self, as_of: date, minimum_occurrences: int = 3) -> tuple[RecurringSuggestion, ...]:
        """Erkennt Muster aus Einzel-Geldpositionen; schreibt keine Buchungen."""
        from portman_v10.application.contracts import ApplicationError, ErrorCode
        if minimum_occurrences < 3:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mindestens drei Vorkommen sind erforderlich")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            rows = connection.execute(
                "SELECT p.account_id,a.name account_name,p.currency,p.amount_decimal,e.original_text,e.event_id,e.booking_date "
                "FROM positions p JOIN events e ON e.event_id=p.event_id JOIN accounts a ON a.account_id=p.account_id "
                "WHERE p.currency IS NOT NULL AND p.amount_decimal IS NOT NULL AND e.booking_date<=? "
                "AND NOT EXISTS (SELECT 1 FROM positions other WHERE other.event_id=p.event_id AND other.currency IS NOT NULL "
                "AND other.amount_decimal IS NOT NULL AND other.position_id<>p.position_id) "
                "AND NOT EXISTS (SELECT 1 FROM opening_entries o WHERE o.event_id=e.event_id) "
                "AND COALESCE(e.original_text,'')<>'' ORDER BY p.account_id,p.currency,p.amount_decimal,e.original_text,e.booking_date,e.event_id",
                (as_of.isoformat(),),
            ).fetchall()
            occurrences = [CashOccurrence(row["account_id"], row["account_name"], row["currency"], row["amount_decimal"],
                                          row["original_text"], row["event_id"], date.fromisoformat(row["booking_date"])) for row in rows]
            return detect_recurring(occurrences, as_of, minimum_occurrences, revision)
        finally:
            connection.close()

    @staticmethod
    def _cash_flow_legs(connection: sqlite3.Connection, event_id: str):
        return connection.execute(
            "SELECT p.account_id,p.currency,p.amount_decimal FROM positions p JOIN accounts a ON a.account_id=p.account_id "
            "WHERE p.event_id=? AND p.currency IS NOT NULL AND p.amount_decimal IS NOT NULL AND a.kind='cash' ORDER BY p.position_id",
            (event_id,),
        ).fetchall()

    @classmethod
    def _validate_cash_flow_classification(cls, connection: sqlite3.Connection, value: CashFlowClassificationInput) -> None:
        legs = cls._cash_flow_legs(connection, value.event_id)
        if not legs:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Vorgang enthält keine Geldbewegung")
        if value.classification == "unknown":
            return
        if value.classification == "internal_transfer":
            if value.linked_event_id:
                other = cls._cash_flow_legs(connection, value.linked_event_id)
                if len(legs) != 1 or len(other) != 1:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Verknüpfte Überträge benötigen je Vorgang genau eine Geldbewegung")
                left, right = legs[0], other[0]
                if (left["account_id"] == right["account_id"] or left["currency"] != right["currency"]
                        or compare_decimal_text(left["amount_decimal"], "0") == 0
                        or compare_decimal_text(right["amount_decimal"], "0") == 0
                        or sum_decimal_text((left["amount_decimal"], right["amount_decimal"])) != "0"):
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Überträge benötigen verschiedene Geldkonten, dieselbe Währung und exakt entgegengesetzte Beträge")
            else:
                currencies = {leg["currency"] for leg in legs}
                accounts = {leg["account_id"] for leg in legs}
                if (len(legs) < 2 or len(currencies) != 1 or len(accounts) != len(legs)
                        or any(compare_decimal_text(leg["amount_decimal"], "0") == 0 for leg in legs)
                        or sum_decimal_text([leg["amount_decimal"] for leg in legs]) != "0"):
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Interner Übertrag benötigt ausgeglichene Geldpositionen auf verschiedenen Konten")
            return
        if len(legs) != 1:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ein-/Ausgang, Ertrag oder Kosten benötigen genau eine Geldbewegung")
        comparison = compare_decimal_text(legs[0]["amount_decimal"], "0")
        positive = value.classification in {"external_inflow", "income"}
        negative = value.classification in {"external_outflow", "expense"}
        if (positive and comparison <= 0) or (negative and comparison >= 0):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Einordnung passt nicht zum Vorzeichen der Geldbewegung")

    def list_unknown_quantity_purchases(self, depot_account_id: str | None = None) -> UnknownQuantityPurchases:
        """Käufe laut Kontobuchung ohne belegte Stückzahl, mit Vorschlag aus zwei Reports, falls eindeutig."""
        with self._review_reader() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            rows = self._unknown_quantity_rows(connection, depot_account_id=depot_account_id)
            items = []
            for row in rows:
                suggestion = self._unknown_quantity_suggestion(connection, row, rows)
                items.append(UnknownQuantityPurchase(
                    row["event_id"], row["depot_account_id"], row["instrument_id"], date.fromisoformat(row["effective_date"]),
                    row["cash_account_id"], ExactValue(row["amount_decimal"]), row["currency"], *suggestion))
            return UnknownQuantityPurchases(revision, tuple(items))

    @staticmethod
    def _unknown_quantity_rows(connection, *, depot_account_id=None, event_ids=None):
        clauses, params = [], []
        if event_ids is not None:
            clauses.append("AND e.event_id IN (" + ",".join("?" for _ in event_ids) + ")")
            params.extend(event_ids)
        rows = connection.execute(_UNKNOWN_QUANTITY_PURCHASE_SQL.format(where=" ".join(clauses)), params).fetchall()
        return [row for row in rows if depot_account_id is None or row["depot_account_id"] == depot_account_id]

    @staticmethod
    def _governing_report_quantities(connection, depot_account_id, instrument_id):
        """Stückzahl je Reporttag (Tagesend-Report vor CSV-Export); vollständige Reports ohne das Wertpapier = 0.

        Rückgabe: {as_of: (Stückzahl oder None, nur Export)}; None bei widersprüchlichen Reports desselben Tages.
        """
        snapshots = connection.execute(
            "SELECT s.report_id,s.as_of,s.complete," + _EXPORT_REPORT_SQL.format(alias="s") + " is_export,"
            "(SELECT portman_sum_decimal(p.quantity_decimal) FROM depot_report_positions p WHERE p.report_id=s.report_id "
            "AND p.instrument_id=?) quantity FROM depot_report_snapshots s WHERE s.depot_account_id=? ORDER BY s.as_of,s.report_id",
            (instrument_id, depot_account_id)).fetchall()
        by_day: dict[str, list] = {}
        for row in snapshots:
            quantity = row["quantity"] if row["quantity"] is not None else ("0" if row["complete"] else None)
            by_day.setdefault(row["as_of"], []).append((quantity, bool(row["is_export"])))
        result = {}
        for day, values in by_day.items():
            governing = [value for value in values if not value[1]] or values
            quantities = {value[0] for value in governing}
            result[day] = (next(iter(quantities)) if len(quantities) == 1 else None, all(value[1] for value in governing))
        return result

    def _unknown_quantity_suggestion(self, connection, row, pending_rows):
        """Vorschlag = Folgereport − Vorreport − bekannte Stückbewegungen dazwischen, nur bei genau einem offenen Kauf."""
        none = (None, None, None, None)
        day = row["effective_date"]
        reports = self._governing_report_quantities(connection, row["depot_account_id"], row["instrument_id"])
        previous = max((value for value in reports if value < day), default=None)
        # Ein Export vom selben Tag zeigt den Stand vor den Tagesbuchungen und belegt den Kauf daher nicht.
        following = min((value for value in reports if value > day or (value == day and not reports[value][1])), default=None)
        if previous is None or following is None:
            return none
        previous_quantity, following_quantity = reports[previous][0], reports[following][0]
        if previous_quantity is None or following_quantity is None:
            return none
        others = [other for other in pending_rows
                  if other["event_id"] != row["event_id"] and other["depot_account_id"] == row["depot_account_id"]
                  and other["instrument_id"] == row["instrument_id"] and previous < other["effective_date"] <= following]
        if others or connection.execute(
                "SELECT 1 FROM corporate_action_resets WHERE account_id=? AND instrument_id=? AND effective_date>? AND effective_date<=? LIMIT 1",
                (row["depot_account_id"], row["instrument_id"], previous, following)).fetchone():
            return none
        known = [value for (value,) in connection.execute(
            "SELECT quantity_decimal FROM positions WHERE account_id=? AND instrument_id=? AND effective_date>? AND effective_date<=?",
            (row["depot_account_id"], row["instrument_id"], previous, following))]
        known_total = sum_decimal_text(known) if known else "0"
        suggestion = sum_decimal_text([following_quantity, _negated_decimal(previous_quantity), _negated_decimal(known_total)])
        if compare_decimal_text(suggestion, "0") <= 0:
            return none
        basis = (f"Report {previous}: {previous_quantity} Stück, Report {following}: {following_quantity} Stück"
                 + (f", bekannte Stückbewegungen dazwischen {known_total}" if known else ""))
        return ExactValue(suggestion), basis, date.fromisoformat(previous), date.fromisoformat(following)

    def resolve_unknown_quantities(self, command: ResolveUnknownQuantities) -> UnknownQuantityResolution:
        """Stückzahlen offener Käufe nachtragen (Nutzerbestätigung); atomar für alle Einträge des Befehls."""
        if not isinstance(command, ResolveUnknownQuantities):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Nachtrag hat den falschen Vertragstyp")
        if not command.entries:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Keine Stückzahl angegeben")
        event_ids = [entry.event_id for entry in command.entries]
        if len(set(event_ids)) != len(event_ids):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ein Kauf ist mehrfach angegeben")
        for entry in command.entries:
            if not isinstance(entry.quantity, ExactValue) or compare_decimal_text(entry.quantity.text, "0") <= 0:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Stückzahl muss größer als 0 sein")
        with self.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if revision != command.expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; offene Käufe neu laden")
            rows = {row["event_id"]: row for row in self._unknown_quantity_rows(connection, event_ids=event_ids)}
            missing = [event_id for event_id in event_ids if event_id not in rows]
            if missing:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kauf ist nicht mehr offen: " + ", ".join(missing))
            new_revision = self._bump_metadata_revision(connection)
            now = datetime.now().astimezone().isoformat()
            touched = set()
            for entry in command.entries:
                row = rows[entry.event_id]
                quantity = canonical_decimal(entry.quantity.text)
                position_id = uuid4().hex
                connection.execute(
                    "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) "
                    "VALUES(?,?,?,NULL,NULL,?,?,?)",
                    (position_id, entry.event_id, row["depot_account_id"], row["instrument_id"], quantity, row["effective_date"]))
                # Manuelle Herkunft: die Rücknahme des Reportimports behält den Vorgang samt Nachtrag.
                connection.execute(
                    "INSERT INTO import_contributions(contribution_id,source_kind,target_type,event_id,field_name,action,created_at,value_text) "
                    "VALUES(?,'manual','event',?,?,'create',?,?)",
                    (uuid4().hex, entry.event_id, f"position:{position_id}", now, quantity))
                # Kostenbasis bleibt unbekannt: Gebühren sind ohne Abrechnung nicht belegt (wie beim Kauf ohne Gebührenangabe).
                connection.execute(
                    "INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,origin_position_id) "
                    "VALUES(?,?,?,?,?,?)",
                    (uuid4().hex, row["instrument_id"], row["depot_account_id"], quantity, row["effective_date"], position_id))
                before = connection.execute("SELECT kind FROM events WHERE event_id=?", (entry.event_id,)).fetchone()
                connection.execute("UPDATE events SET kind='BUY',revision=revision+1 WHERE event_id=?", (entry.event_id,))
                self._record_manual_change(connection, new_revision, "event", entry.event_id, "update",
                                           {"kind": before["kind"], "quantity": None},
                                           {"kind": "BUY", "quantity": quantity, "position_id": position_id,
                                            "depot_account_id": row["depot_account_id"], "instrument_id": row["instrument_id"]})
                touched.add((row["depot_account_id"], f"INSTRUMENT:{row['instrument_id']}", None, row["instrument_id"]))
            self._refresh_balance_index_assets(connection, touched, new_revision)
            return UnknownQuantityResolution(tuple(event_ids), new_revision)

    def classify_cash_flow(self, value: CashFlowClassificationInput) -> CashFlowClassification:
        if not isinstance(value, CashFlowClassificationInput):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Einordnung hat den falschen Vertragstyp")
        with self.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if revision != value.expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Einordnung neu laden")
            if connection.execute("SELECT 1 FROM events WHERE event_id=?", (value.event_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Vorgang nicht gefunden")
            if connection.execute("SELECT 1 FROM positions WHERE event_id=? AND currency IS NOT NULL AND amount_decimal IS NOT NULL LIMIT 1", (value.event_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kategorien können nur Geldbuchungen zugeordnet werden")
            if value.linked_event_id and connection.execute("SELECT 1 FROM events WHERE event_id=?", (value.linked_event_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Verknüpfter Übertragsvorgang nicht gefunden")
            self._validate_cash_flow_classification(connection, value)
            previous = connection.execute("SELECT linked_event_id,source_kind FROM cash_flow_classifications WHERE event_id=? ORDER BY CASE source_kind WHEN 'manual' THEN 0 ELSE 1 END,revision DESC LIMIT 1", (value.event_id,)).fetchone()
            affected = {value.event_id}
            before_states = {}
            row = connection.execute("SELECT classification,source_kind,linked_event_id,revision FROM cash_flow_classifications WHERE event_id=? ORDER BY CASE source_kind WHEN 'manual' THEN 0 ELSE 1 END,revision DESC,classification_id DESC LIMIT 1", (value.event_id,)).fetchone()
            before_states[value.event_id] = dict(row) if row else None
            if previous and previous["source_kind"] == "manual" and previous["linked_event_id"]:
                affected.add(previous["linked_event_id"])
                row = connection.execute("SELECT classification,source_kind,linked_event_id,revision FROM cash_flow_classifications WHERE event_id=? ORDER BY CASE source_kind WHEN 'manual' THEN 0 ELSE 1 END,revision DESC,classification_id DESC LIMIT 1", (previous["linked_event_id"],)).fetchone()
                before_states[previous["linked_event_id"]] = dict(row) if row else None
                connection.execute("DELETE FROM cash_flow_classifications WHERE event_id=? AND source_kind='manual'", (previous["linked_event_id"],))
            if value.linked_event_id:
                other = connection.execute("SELECT linked_event_id FROM cash_flow_classifications WHERE event_id=? ORDER BY CASE source_kind WHEN 'manual' THEN 0 ELSE 1 END,revision DESC,classification_id DESC LIMIT 1", (value.linked_event_id,)).fetchone()
                if other and other["linked_event_id"] not in (None, value.event_id):
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Der zweite Vorgang ist bereits mit einem anderen Übertrag verknüpft")
                affected.add(value.linked_event_id)
                if value.linked_event_id not in before_states:
                    row = connection.execute("SELECT classification,source_kind,linked_event_id,revision FROM cash_flow_classifications WHERE event_id=? ORDER BY CASE source_kind WHEN 'manual' THEN 0 ELSE 1 END,revision DESC,classification_id DESC LIMIT 1", (value.linked_event_id,)).fetchone()
                    before_states[value.linked_event_id] = dict(row) if row else None
            new_revision = self._bump_metadata_revision(connection)
            connection.execute("UPDATE events SET revision=revision+1 WHERE event_id IN (" + ",".join("?" for _ in affected) + ")", tuple(affected))
            def save(event_id: str, linked_event_id: str | None) -> None:
                connection.execute("DELETE FROM cash_flow_classifications WHERE event_id=? AND source_kind='manual'", (event_id,))
                classification_revision = connection.execute(
                    "SELECT COALESCE(MAX(revision),0)+1 FROM cash_flow_classifications WHERE event_id=?", (event_id,)
                ).fetchone()[0]
                connection.execute(
                    "INSERT INTO cash_flow_classifications(classification_id,event_id,classification,linked_event_id,source_kind,revision) VALUES(?,?,?,?,'manual',?)",
                    (uuid4().hex, event_id, value.classification, linked_event_id, classification_revision),
                )
            save(value.event_id, value.linked_event_id)
            if value.linked_event_id:
                save(value.linked_event_id, value.event_id)
            for event_id in affected:
                row = connection.execute("SELECT classification,source_kind,linked_event_id,revision FROM cash_flow_classifications WHERE event_id=? ORDER BY CASE source_kind WHEN 'manual' THEN 0 ELSE 1 END,revision DESC,classification_id DESC LIMIT 1", (event_id,)).fetchone()
                operation = "delete" if row is None else "update" if before_states[event_id] else "decision"
                self._record_manual_change(connection, new_revision, "cash_flow_classification", event_id,
                                           operation, before_states[event_id], dict(row) if row else None)
            return CashFlowClassification(value.event_id, value.classification, "manual", value.linked_event_id, new_revision)

    def clear_cash_flow_classification(self, value: ClearCashFlowClassificationInput) -> int:
        """Hebt manuelle Einordnungen auf; ein manuell verknüpftes Paar wird gemeinsam gelöst."""
        if not isinstance(value, ClearCashFlowClassificationInput):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Aufhebung hat den falschen Vertragstyp")
        with self.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if revision != value.expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Einordnung neu laden")
            if connection.execute("SELECT 1 FROM events WHERE event_id=?", (value.event_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Vorgang nicht gefunden")

            current = connection.execute(
                "SELECT classification,source_kind,linked_event_id,revision FROM cash_flow_classifications "
                "WHERE event_id=? AND source_kind='manual' ORDER BY revision DESC,classification_id DESC LIMIT 1",
                (value.event_id,),
            ).fetchone()
            if current is None:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Für den Vorgang gibt es keine manuelle Einordnung")

            affected = {value.event_id}
            if current["linked_event_id"]:
                pair_id = current["linked_event_id"]
                pair = connection.execute(
                    "SELECT classification,source_kind,linked_event_id,revision FROM cash_flow_classifications "
                    "WHERE event_id=? AND source_kind='manual' ORDER BY revision DESC,classification_id DESC LIMIT 1",
                    (pair_id,),
                ).fetchone()
                if pair is None or pair["linked_event_id"] != value.event_id:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Die manuelle Übertragsverknüpfung ist nicht symmetrisch")
                affected.add(pair_id)

            before = {}
            for event_id in affected:
                row = connection.execute(
                    "SELECT classification,source_kind,linked_event_id,revision FROM cash_flow_classifications "
                    "WHERE event_id=? AND source_kind='manual' ORDER BY revision DESC,classification_id DESC LIMIT 1",
                    (event_id,),
                ).fetchone()
                before[event_id] = dict(row) if row else None
            new_revision = self._bump_metadata_revision(connection)
            marks = ",".join("?" for _ in affected)
            connection.execute(f"UPDATE events SET revision=revision+1 WHERE event_id IN ({marks})", tuple(sorted(affected)))
            connection.execute(
                f"DELETE FROM cash_flow_classifications WHERE source_kind='manual' AND event_id IN ({marks})", tuple(sorted(affected))
            )
            for event_id in sorted(affected):
                self._record_manual_change(connection, new_revision, "cash_flow_classification", event_id,
                                           "delete", before[event_id], None)
            return new_revision

    def get_transfer_confirmation_summary(self) -> TransferConfirmationSummary:
        connection = self.connect()
        try:
            row = connection.execute(
                "SELECT COUNT(*) FROM cash_flow_classifications WHERE source_kind='manual' "
                "AND classification='internal_transfer' AND linked_event_id IS NOT NULL AND event_id<linked_event_id"
            ).fetchone()
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            return TransferConfirmationSummary(int(row[0]), revision)
        finally:
            connection.close()

    def clear_all_transfer_confirmations(self, expected_data_revision: int) -> int:
        """Löst alle manuell bestätigten, symmetrisch gespeicherten Übertragspaare atomar."""
        if not isinstance(expected_data_revision, int) or isinstance(expected_data_revision, bool) or expected_data_revision < 1:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "expected_data_revision muss positiv sein")
        with self.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if revision != expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Übertragsbestätigungen neu laden")
            pairs = connection.execute(
                "SELECT event_id,linked_event_id FROM cash_flow_classifications WHERE source_kind='manual' "
                "AND classification='internal_transfer' AND linked_event_id IS NOT NULL AND event_id<linked_event_id "
                "ORDER BY event_id,linked_event_id"
            ).fetchall()
            if not pairs:
                return 0

            affected = tuple(sorted({event_id for pair in pairs for event_id in (pair["event_id"], pair["linked_event_id"])}))
            before = {}
            for event_id in affected:
                row = connection.execute(
                    "SELECT classification,source_kind,linked_event_id,revision FROM cash_flow_classifications "
                    "WHERE event_id=? AND source_kind='manual' ORDER BY revision DESC,classification_id DESC LIMIT 1",
                    (event_id,),
                ).fetchone()
                if row is None or row["classification"] != "internal_transfer":
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Übertragsbestätigung ist unvollständig; keine Bestätigung wurde aufgehoben")
                before[event_id] = dict(row)
            for pair in pairs:
                left, right = pair["event_id"], pair["linked_event_id"]
                if (before[left]["linked_event_id"] != right or before[right]["linked_event_id"] != left):
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Übertragspaar ist nicht symmetrisch; keine Bestätigung wurde aufgehoben")

            new_revision = self._bump_metadata_revision(connection)
            marks = ",".join("?" for _ in affected)
            connection.execute(f"UPDATE events SET revision=revision+1 WHERE event_id IN ({marks})", affected)
            connection.execute(
                f"DELETE FROM cash_flow_classifications WHERE source_kind='manual' AND event_id IN ({marks})", affected,
            )
            for event_id in affected:
                self._record_manual_change(connection, new_revision, "cash_flow_classification", event_id,
                                           "delete", before[event_id], None)
            return len(pairs)

    def list_transfer_suggestions(self, max_day_difference: int = 3, limit: int = 100) -> TransferSuggestionPage:
        """Mögliche interne Überträge: je Vorschlagsseite eine Geldposition auf einem Geldkonto, verschiedene Konten,
        gleiche Währung, exakt entgegengesetzter Betrag, Wirksamkeitstage höchstens max_day_difference auseinander.

        Nur Vorschläge; nichts wird verknüpft. Vorgänge mit Übertragsverknüpfung oder bewusster manueller Einordnung
        entfallen. ambiguous markiert Vorgänge, die in mehr als einem Vorschlag vorkommen.
        """
        if not 0 <= max_day_difference <= 31:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "max_day_difference muss zwischen 0 und 31 liegen")
        if not 1 <= limit <= 10_000:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 10000 liegen")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            # Beträge sind kanonisch gespeichert (CHECK portman_is_decimal); Textgleichheit ist daher exakte Gleichheit
            # und vermeidet die Python-Kollation PORTMAN_DECIMAL im paarweisen Join.
            rows = connection.execute(
                "WITH legs AS MATERIALIZED (SELECT p.position_id,p.event_id,p.account_id,p.currency,p.amount_decimal,p.effective_date,"
                "p.amount_decimal COLLATE BINARY AS amount_key,"
                "CASE WHEN p.amount_decimal LIKE '-%' THEN substr(p.amount_decimal,2) END COLLATE BINARY AS outflow_key,"
                "COALESCE(e.counterparty,e.purpose,e.kind) AS description "
                "FROM positions p JOIN accounts a ON a.account_id=p.account_id "
                "JOIN events e ON e.event_id=p.event_id "
                "WHERE a.kind='cash' AND p.currency IS NOT NULL AND p.amount_decimal IS NOT NULL "
                "AND p.amount_decimal COLLATE BINARY<>'0' AND p.effective_date IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM positions other_position LEFT JOIN accounts other_account "
                "ON other_account.account_id=other_position.account_id WHERE other_position.event_id=p.event_id "
                "AND (other_account.kind<>'cash' OR other_position.currency IS NULL OR other_position.amount_decimal IS NULL)) "
                "AND NOT EXISTS (SELECT 1 FROM cash_flow_classifications c WHERE c.event_id=p.event_id "
                "AND (c.linked_event_id IS NOT NULL OR (c.source_kind='manual' AND c.classification<>'unknown')))) "
                "SELECT o.position_id AS o_position,i.position_id AS i_position,o.event_id AS o_event,o.account_id AS o_account,o.currency AS currency,o.amount_decimal AS o_amount,"
                "o.effective_date AS o_date,o.description AS o_description,i.event_id AS i_event,i.account_id AS i_account,"
                "i.amount_decimal AS i_amount,i.effective_date AS i_date,i.description AS i_description,"
                "CAST(abs(julianday(i.effective_date)-julianday(o.effective_date)) AS INTEGER) AS days,"
                "COUNT(*) OVER (PARTITION BY o.event_id) AS o_matches,COUNT(*) OVER (PARTITION BY i.event_id) AS i_matches "
                "FROM legs o JOIN legs i ON i.currency=o.currency AND i.account_id<>o.account_id AND i.event_id<>o.event_id "
                "AND o.outflow_key IS NOT NULL AND i.amount_key=o.outflow_key "
                "AND abs(julianday(i.effective_date)-julianday(o.effective_date))<=? "
                "ORDER BY o.effective_date DESC,o.event_id,o.position_id,i.effective_date,i.event_id,i.position_id LIMIT ?",
                (max_day_difference, limit + 1),
            ).fetchall()
            connection.commit()
        finally:
            connection.close()
        truncated = len(rows) > limit
        rows = rows[:limit]
        items = tuple(TransferSuggestion(
            TransferSuggestionLeg(row["o_event"], row["o_account"], date.fromisoformat(row["o_date"]), ExactValue(row["o_amount"]),
                                  row["currency"], row["o_description"], row["o_position"]),
            TransferSuggestionLeg(row["i_event"], row["i_account"], date.fromisoformat(row["i_date"]), ExactValue(row["i_amount"]),
                                  row["currency"], row["i_description"], row["i_position"]),
            row["days"], row["o_matches"] > 1 or row["i_matches"] > 1,
        ) for row in rows)
        return TransferSuggestionPage(items, revision, truncated)

    def list_cash_flow_categories(self, cursor: str | None = None, limit: int = 100) -> CashFlowCategoryPage:
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            offset = 0
            if cursor:
                try:
                    cursor_revision, raw_offset = cursor.split(":", 1)
                    if int(cursor_revision) != revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Kategorien wurden geändert; Liste neu starten")
                    offset = int(raw_offset)
                    if offset < 0:
                        raise ValueError("negativer Kategoriekursor")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kategoriekursor ungültig") from error
            rows = connection.execute("SELECT category_id,name,revision FROM cash_flow_categories ORDER BY name,category_id LIMIT ? OFFSET ?", (limit + 1, offset)).fetchall()
            more = len(rows) > limit
            items = tuple(CashFlowCategory(row["category_id"], row["name"], row["revision"]) for row in rows[:limit])
            connection.commit()
            return CashFlowCategoryPage(items, f"{revision}:{offset + limit}" if more else None, revision)
        finally:
            connection.close()

    def list_cash_flow_category_rules(self, cursor: str | None = None, limit: int = 100) -> CashFlowCategoryRulePage:
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            offset = 0
            if cursor:
                try:
                    cursor_revision, raw_offset = cursor.split(":", 1)
                    if int(cursor_revision) != revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Kategorienregeln wurden geändert; Liste neu starten")
                    offset = int(raw_offset)
                    if offset < 0:
                        raise ValueError("negativer Regelkursor")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Regelkursor ungültig") from error
            rows = connection.execute(
                "SELECT rule_id,counterparty,category_id,enabled,revision,search_pattern FROM cash_flow_category_rules "
                "ORDER BY COALESCE(search_pattern,counterparty),rule_id LIMIT ? OFFSET ?", (limit + 1, offset),
            ).fetchall()
            more = len(rows) > limit
            items = tuple(CashFlowCategoryRule(row["rule_id"], row["counterparty"], row["category_id"], bool(row["enabled"]), row["revision"], row["search_pattern"])
                          for row in rows[:limit])
            connection.commit()
            return CashFlowCategoryRulePage(items, f"{revision}:{offset + limit}" if more else None, revision)
        finally:
            connection.close()

    def save_cash_flow_category(self, value: CashFlowCategoryInput) -> CashFlowCategory:
        requested_id = value.category_id or uuid4().hex
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM cash_flow_categories WHERE category_id=?", (requested_id,)).fetchone()
            if (row is None and value.expected_revision is not None) or (row is not None and row["revision"] != value.expected_revision):
                raise ApplicationError(ErrorCode.STALE_REVISION, "Kategorie wurde geändert oder entfernt")
            before = dict(row) if row else None
            revision = 1 if row is None else row["revision"] + 1
            try:
                if row:
                    connection.execute("UPDATE cash_flow_categories SET name=?,revision=? WHERE category_id=?", (value.name.strip(), revision, requested_id))
                else:
                    connection.execute("INSERT INTO cash_flow_categories(category_id,name,revision) VALUES(?,?,?)", (requested_id, value.name.strip(), revision))
            except sqlite3.IntegrityError as error:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Der Kategoriename ist bereits vergeben") from error
            data_revision = self._bump_metadata_revision(connection)
            after = {"category_id": requested_id, "name": value.name.strip(), "revision": revision}
            self._record_manual_change(connection, data_revision, "cash_flow_category", requested_id,
                                       "update" if before else "create", before, after)
            return CashFlowCategory(requested_id, value.name.strip(), revision)

    def save_cash_flow_category_rule(self, value: CashFlowCategoryRuleInput) -> CashFlowCategoryRule:
        rule_id = value.rule_id or uuid4().hex
        search_pattern = " ".join((value.search_pattern or "").split()) or None
        counterparty = " ".join((value.counterparty or "").split())
        if search_pattern and len(search_pattern) > 200:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Suchmuster darf höchstens 200 Zeichen lang sein")
        if not search_pattern and not counterparty:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Gegenpartei oder Suchmuster angeben")
        counterparty_key = self._counterparty_key(counterparty)
        with self.transaction() as connection:
            if connection.execute("SELECT 1 FROM cash_flow_categories WHERE category_id=?", (value.category_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Kategorie nicht gefunden")
            row = connection.execute("SELECT * FROM cash_flow_category_rules WHERE rule_id=?", (rule_id,)).fetchone()
            if (row is None and value.expected_revision is not None) or (row is not None and row["revision"] != value.expected_revision):
                raise ApplicationError(ErrorCode.STALE_REVISION, "Kategorienregel wurde geändert oder entfernt")
            before = dict(row) if row else None
            revision = 1 if row is None else row["revision"] + 1
            try:
                if row:
                    connection.execute("UPDATE cash_flow_category_rules SET counterparty=?,counterparty_key=?,category_id=?,enabled=?,revision=?,search_pattern=? WHERE rule_id=?",
                                       (counterparty or search_pattern, ("pattern:" + search_pattern.casefold()) if search_pattern else counterparty_key,
                                        value.category_id, int(value.enabled), revision, search_pattern, rule_id))
                else:
                    connection.execute("INSERT INTO cash_flow_category_rules(rule_id,counterparty,counterparty_key,category_id,enabled,revision,search_pattern) VALUES(?,?,?,?,?,?,?)",
                                       (rule_id, counterparty or search_pattern,
                                        ("pattern:" + search_pattern.casefold()) if search_pattern else counterparty_key,
                                        value.category_id, int(value.enabled), revision, search_pattern))
            except sqlite3.IntegrityError as error:
                message = "Für dieses Suchmuster besteht bereits eine Regel" if search_pattern else "Für diese Gegenpartei besteht bereits eine Regel"
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, message) from error
            data_revision = self._bump_metadata_revision(connection)
            connection.execute("DELETE FROM event_category_assignments WHERE rule_id=?", (rule_id,))
            if value.enabled:
                candidate_events = connection.execute(
                    "SELECT e.event_id,e.counterparty_key,e.original_text,e.counterparty,e.purpose FROM events e WHERE "
                    + ("1=1" if search_pattern else "e.counterparty_key=?") + " AND EXISTS ("
                    "SELECT 1 FROM positions p WHERE p.event_id=e.event_id AND p.currency IS NOT NULL AND p.amount_decimal IS NOT NULL) "
                    "ORDER BY e.event_id",
                    (() if search_pattern else (counterparty_key,)),
                ).fetchall()
                if search_pattern:
                    needle = search_pattern.casefold()
                    events = [event for event in candidate_events if needle in " ".join(
                        (event["original_text"] or "", event["counterparty"] or "", event["purpose"] or "")).casefold()]
                else:
                    events = candidate_events
                for event in events:
                    winning_rule = self._matching_category_rule(connection, event)
                    if winning_rule is None:
                        continue
                    imports = tuple(row[0] for row in connection.execute(
                        "SELECT DISTINCT c.import_id FROM import_contributions c JOIN imports i ON i.import_id=c.import_id "
                        "WHERE c.event_id=? AND c.field_name='counterparty' AND i.status='committed' ORDER BY c.import_id",
                        (event["event_id"],)))
                    sources = imports or (None,)
                    for import_id in sources:
                        connection.execute(
                            "INSERT OR IGNORE INTO event_category_assignments(assignment_id,event_id,category_id,source_kind,import_id,rule_id,revision,created_at) VALUES(?,?,?,'rule',?,?,?,?)",
                            (uuid4().hex, event["event_id"], winning_rule["category_id"], import_id,
                             winning_rule["rule_id"], data_revision, datetime.now().astimezone().isoformat()),
                        )
            after = {"rule_id": rule_id, "counterparty": counterparty or search_pattern, "counterparty_key": counterparty_key,
                     "category_id": value.category_id, "enabled": value.enabled, "revision": revision}
            self._record_manual_change(connection, data_revision, "cash_flow_category_rule", rule_id,
                                       "update" if before else "create", before, after)
            return CashFlowCategoryRule(rule_id, counterparty or search_pattern, value.category_id, value.enabled, revision, search_pattern)

    def assign_cash_flow_category(self, value: AssignCashFlowCategory) -> int:
        with self.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if revision != value.expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Kategorie neu laden")
            if connection.execute("SELECT 1 FROM events WHERE event_id=?", (value.event_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Vorgang nicht gefunden")
            if value.category_id is not None and connection.execute(
                "SELECT 1 FROM positions WHERE event_id=? AND currency IS NOT NULL AND amount_decimal IS NOT NULL LIMIT 1",
                (value.event_id,),
            ).fetchone() is None:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kategorien können nur Geldbuchungen zugeordnet werden")
            if value.category_id is not None and connection.execute("SELECT 1 FROM cash_flow_categories WHERE category_id=?", (value.category_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Kategorie nicht gefunden")
            previous = connection.execute("SELECT category_id FROM event_category_assignments WHERE event_id=? AND source_kind='manual'", (value.event_id,)).fetchone()
            data_revision = self._bump_metadata_revision(connection)
            connection.execute("DELETE FROM event_category_assignments WHERE event_id=? AND source_kind='manual'", (value.event_id,))
            if value.category_id is not None:
                connection.execute("INSERT INTO event_category_assignments(assignment_id,event_id,category_id,source_kind,revision,created_at) VALUES(?,?,?,'manual',?,?)",
                                   (uuid4().hex, value.event_id, value.category_id, data_revision, datetime.now().astimezone().isoformat()))
            connection.execute("UPDATE events SET revision=revision+1 WHERE event_id=?", (value.event_id,))
            self._record_manual_change(connection, data_revision, "event_category", value.event_id,
                                       "update" if previous else "create", dict(previous) if previous else None,
                                       {"category_id": value.category_id})
            return data_revision

    def get_transaction(self, event_id: str):
        from portman_v10.application.contracts import TransactionDetail, TransactionSummary

        connection = self.connect()
        try:
            connection.execute("BEGIN")
            event = self.load_event(event_id, connection=connection)
            if event is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Buchung nicht gefunden")
            account_ids = tuple(sorted({item.account_id for item in event.positions}))
            active_by_account = {}
            if account_ids:
                marks = ",".join("?" for _ in account_ids)
                active_by_account = {row["account_id"]: bool(row["active"]) for row in connection.execute(
                    f"SELECT account_id,active FROM accounts WHERE account_id IN ({marks})", account_ids)}
            cash_currencies = {item.currency for item in event.positions if item.currency and item.amount is not None}
            quantity, quantity_instrument_id = _summarize_quantity(
                (item.instrument_id, item.quantity) for item in event.positions
            )
            cash_flow_classification = connection.execute(
                "SELECT classification,source_kind,linked_event_id FROM cash_flow_classifications WHERE event_id=? ORDER BY CASE source_kind WHEN 'manual' THEN 0 ELSE 1 END,revision DESC,classification_id DESC LIMIT 1", (event_id,)
            ).fetchone()
            category = connection.execute(
                "SELECT a.category_id,c.name,a.source_kind,a.rule_id FROM event_category_assignments a "
                "JOIN cash_flow_categories c ON c.category_id=a.category_id WHERE a.event_id=? "
                "ORDER BY CASE a.source_kind WHEN 'manual' THEN 0 ELSE 1 END,a.revision DESC,a.assignment_id LIMIT 1",
                (event_id,),
            ).fetchone()
            completeness_reasons, notices = self._completeness_values(connection, event_id)
            currency = next(iter(cash_currencies)) if len(cash_currencies) == 1 else None
            cash_amounts = [item.amount.text for item in event.positions if item.currency == currency and item.amount is not None] if currency else []
            attribution_rows = connection.execute(
                "SELECT instrument_id,depot_account_id FROM event_instrument_attributions WHERE event_id=? "
                "GROUP BY instrument_id,depot_account_id ORDER BY instrument_id,depot_account_id IS NULL,depot_account_id",
                (event_id,)).fetchall()
            summary = TransactionSummary(
                event_id, event.event.booking_date, event.event.kind, event.event.original_text or event.event.kind,
                account_ids, tuple(sorted({item.instrument_id for item in event.positions if item.instrument_id}
                                          | {row[0] for row in attribution_rows})),
                ExactValue(sum_decimal_text(cash_amounts)) if cash_amounts else None, currency,
                all(active_by_account.values()), event.event.completeness,
                quantity, quantity_instrument_id,
                cash_flow_classification["classification"] if cash_flow_classification else "unknown",
                cash_flow_classification["source_kind"] if cash_flow_classification else None,
                cash_flow_classification["linked_event_id"] if cash_flow_classification else None,
                event.event.counterparty, event.event.purpose,
                event.event.counterparty_evidence_ids, event.event.purpose_evidence_ids,
                category["category_id"] if category else None, category["name"] if category else None,
                category["source_kind"] if category else None, category["rule_id"] if category else None,
                completeness_reasons, notices,
            )
            positions = tuple((item.account_id, item.currency or item.instrument_id or "", item.amount or item.quantity,
                               item.currency, item.effective_date) for item in event.positions
                              if item.amount is not None or item.quantity is not None)
            components = tuple((item.component_type, item.amount, item.currency) for item in event.components)
            lots = tuple((lot.lot_id, lot.quantity, lot.original_cost, lot.cost_currency, lot.acquired_on) for lot in event.lots)
            allocations = tuple((allocation.position_id, allocation.lot_id, allocation.quantity, allocation.cost)
                               for allocation in event.lot_allocations)
            sale_allocations = tuple((item["lot_id"],item["allocation_order"],ExactValue(item["quantity_decimal"]),
                                      RationalAmount.from_storage_text(item["cost_rational"]) if item["cost_rational"] else None,
                                      RationalAmount.from_storage_text(item["proceeds_rational"]) if item["proceeds_rational"] else None,
                                      RationalAmount.from_storage_text(item["realized_result_rational"]) if item["realized_result_rational"] else None,
                                      item["cost_currency"]) for item in connection.execute("SELECT * FROM sale_lot_allocations WHERE event_id=? ORDER BY position_id,allocation_order",(event_id,)))
            acquisition_lot_fees = tuple((item["lot_id"], ExactValue(item["fee_decimal"]), item["fee_currency"])
                                         for item in connection.execute(
                                             "SELECT lot_id,fee_decimal,fee_currency FROM acquisition_lots WHERE fee_decimal IS NOT NULL AND ("
                                             "origin_position_id IN (SELECT position_id FROM positions WHERE event_id=?) OR "
                                             "lot_id IN (SELECT lot_id FROM opening_entries WHERE event_id=?)) ORDER BY lot_id",
                                             (event_id, event_id)))
            sale_fee_allocations = tuple((item["lot_id"], item["allocation_order"],
                                          RationalAmount.from_storage_text(item["fee_rational"]),
                                          item["fee_currency"])
                                         for item in connection.execute(
                                             "SELECT a.lot_id,a.allocation_order,a.fee_rational,l.fee_currency "
                                             "FROM sale_lot_allocations a JOIN acquisition_lots l ON l.lot_id=a.lot_id "
                                             "WHERE a.event_id=? AND a.fee_rational IS NOT NULL ORDER BY a.position_id,a.allocation_order",
                                             (event_id,)))
            component_details = tuple((item["component_type"], item["component_subtype"],
                                       ExactValue(item["amount_decimal"]) if item["amount_decimal"] is not None else None,
                                       item["currency"], tuple(json.loads(item["source_evidence_ids_json"])))
                                      for item in connection.execute(
                                          "SELECT component_type,component_subtype,amount_decimal,currency,source_evidence_ids_json "
                                          "FROM event_components WHERE event_id=? ORDER BY component_id", (event_id,)))
            sale_review_row = connection.execute("SELECT status,note FROM sale_lot_reviews WHERE event_id=? ORDER BY position_id LIMIT 1",(event_id,)).fetchone()
            sale_review = (sale_review_row["status"],sale_review_row["note"]) if sale_review_row else None
            return TransactionDetail(summary, positions, components, event.document_ids, event.event.revision, lots,
                                     allocations, sale_allocations, sale_review, acquisition_lot_fees,
                                     sale_fee_allocations, component_details,
                                     _instrument_attribution_pairs(attribution_rows))
        finally:
            connection.close()

    @staticmethod
    def _document_entry_price(connection, account_id: str, instrument_id: str, day: date, basis_quantity, reuse=None):
        """Kaufkurs aus Belegen am ``day``: Restkosten der offenen Tranchen (ohne Gebühren) je Stück; nur wenn alle Kosten
        bekannt sind und der Bestand laut Index genau ``basis_quantity`` ist (Nutzerauftrag 1. Dezember 2026)."""
        if basis_quantity is None or basis_quantity.numerator <= 0:
            return None, None
        cost, currency, status = reuse if reuse is not None else SQLiteStore._fifo_cost_basis(
            connection, account_id, instrument_id, day)[:3]
        if status != "known" or cost is None or not currency:
            return None, None
        stock = SQLiteStore._index_quantity(connection.execute(
            "SELECT * FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? ORDER BY as_of DESC LIMIT 1",
            (account_id, f"INSTRUMENT:{instrument_id}", day.isoformat())).fetchone())
        if stock is None or stock != basis_quantity:
            return None, None
        return cost / stock, currency

    @staticmethod
    def _index_quantity(row):
        if row is None or row["completeness"] != "complete":
            return None
        if row["value_rational"] is not None:
            return RationalAmount.from_storage_text(row["value_rational"])
        return RationalAmount.from_decimal(row["value_decimal"]) if row["value_decimal"] is not None else None

    @staticmethod
    def _bookings_anchor_bestand(connection, account_id, instrument_id, reports) -> bool:
        """Kryptokonto (Unterart ``crypto``) ohne Report: Stückbuchungen bestimmen den Bestand von Anfang an."""
        if not instrument_id or reports:
            return False
        row = connection.execute(
            "SELECT COALESCE(ase.subtype,a.subtype) FROM accounts a "
            "LEFT JOIN account_subtype_extensions ase ON ase.account_id=a.account_id WHERE a.account_id=?",
            (account_id,)).fetchone()
        return row is not None and row[0] == "crypto"

    @staticmethod
    def _bookings_match_first_report(positions, reports, openings=(), resets=(), unknown_purchase_days=()) -> bool:
        """V10-350 (Nutzerentscheidung 17. Dezember 2026): Stückbuchungen vor dem ersten Report gelten ab der ersten
        Buchung als bekannt, wenn sie vom Nullbestand aus genau den Bestand dieses Reports ergeben.

        Damit belegt der erste Report, dass vor den gebuchten Käufen kein Bestand bestand (V10-209 bleibt gewahrt:
        fehlt ein früherer Kauf, stimmt die Summe nicht und der Bestand bleibt bis zum Report unbekannt). Ohne Report,
        mit Eröffnung/Rücksetzung oder unbelegter Stückzahl bis zum Reportstichtag gilt die Regel nicht."""
        if not reports:
            return False
        day = reports[0]["as_of"]
        governing = [row for row in reports if row["as_of"] == day
                     and not ("is_export" in row.keys() and row["is_export"])]
        quantities = {row["quantity_decimal"] for row in governing}
        if len(quantities) != 1 or None in quantities:
            return False
        if (any(row["effective_date"] <= day for row in (*openings, *resets))
                or any(value <= day for value in unknown_purchase_days)):
            return False
        before = [row for row in positions if row["effective_date"] <= day]
        if not before or any(row["quantity_decimal"] is None or row["completeness"] != "complete" for row in before):
            return False
        late = SQLiteStore._late_booked_values(SQLiteStore._late_booked_rows(positions), day)
        booked = sum_decimal_text([*(row["quantity_decimal"] for row in before),
                                   *(SQLiteStore._negated_decimal(value) for value in late)])
        return compare_decimal_text(booked, next(iter(quantities))) == 0

    @staticmethod
    def _calculated_performance(connection, account_id: str, instrument_id: str, report_day: date,
                                report_quantity: RationalAmount | None, market_text: str | None, market_currency: str | None):
        """Wertentwicklung aus Buchungen zum Reportstichtag (Nutzerauftrag 8. Dezember 2026): (Einstand, G/V, Rendite,
        Währung) oder None. Einstand = FIFO-Restkosten der Tranchen, die genau die Reportmenge decken."""
        if market_text is None or not market_currency or report_quantity is None or report_quantity.numerator <= 0:
            return None
        cost, currency, status = SQLiteStore._fifo_cost_basis(
            connection, account_id, instrument_id, report_day, report_quantity)[:3]
        if status != "known" or cost is None or currency != market_currency or cost.numerator <= 0:
            return None
        gain = RationalAmount.from_decimal(market_text) - cost
        return cost, gain, gain / cost, currency

    @staticmethod
    def _last_trade_price(connection, account_id: str, instrument_id: str, as_of: date):
        """Gedruckter Kurs der letzten Kauf-/Verkaufsabrechnung bis ``as_of`` (Nutzerauftrag 8. Dezember 2026):
        (Kurs, Währung, Handelstag, event_id) oder None. Nennt die letzte Abrechnung keinen eindeutigen Kurs (z. B. nur
        aus dem Kontoauszug gebucht), bleibt der Kurs unbekannt; ein älterer Kurs wird nicht fortgeschrieben."""
        row = connection.execute(
            "SELECT e.event_id,p.effective_date FROM positions p JOIN events e ON e.event_id=p.event_id "
            "WHERE p.account_id=? AND p.instrument_id=? AND p.effective_date<=? AND e.kind IN ('BUY','SELL') "
            "ORDER BY p.effective_date DESC,e.booking_date DESC,e.event_id DESC LIMIT 1",
            (account_id, instrument_id, as_of.isoformat())).fetchone()
        if row is None:
            return None
        prices = {(item[0], item[1]) for item in connection.execute(
            "SELECT amount_decimal,currency FROM event_components WHERE event_id=? AND component_type='trade_value' "
            "AND component_subtype='price' AND amount_decimal IS NOT NULL AND currency IS NOT NULL", (row["event_id"],))}
        if len(prices) != 1:
            return None
        price, currency = next(iter(prices))
        value = RationalAmount.from_decimal(price)
        if value.numerator <= 0:
            return None
        return value, currency, date.fromisoformat(row["effective_date"]), row["event_id"]

    @staticmethod
    def _fifo_entry_price(cost_basis, cost_currency, cost_status, quantity):
        """Kaufkurs je Stück aus dem FIFO-Einstand (exakt, rational); nur bei bekanntem Einstand und Bestand ≠ 0.

        _fifo_cost_basis liefert „known“ nur, wenn die Resttranchen genau den bekannten Indexbestand decken."""
        if cost_status != "known" or cost_basis is None or not cost_currency or quantity is None or quantity.numerator <= 0:
            return None
        return cost_basis / quantity, cost_currency

    @staticmethod
    def _fifo_cost_basis(connection: sqlite3.Connection, account_id: str, instrument_id: str, as_of: date,
                         report_quantity: RationalAmount | None = None):
        """Summiert bekannte Restkosten der Lots; unbekannte Lots/Aktionen ergeben keinen Teilwert.

        Mit report_quantity gilt as_of als Reportstichtag (Nutzerauftrag 8. Dezember 2026, Wertentwicklung aus
        Buchungen): Stückbewegungen, die bis zum Stichtag gehandelt, aber erst danach im Depot gebucht sind, zählen
        nicht (Variante A); „known“ nur, wenn die Resttranchen genau die Reportmenge decken."""
        if connection.execute(
            "SELECT 1 FROM corporate_action_resets r JOIN events e ON e.event_id=r.event_id "
            "WHERE r.account_id=? AND r.instrument_id=? AND r.effective_date<=? "
            "AND e.kind NOT IN ('capital_split','capital_reverse_split','capital_exchange','capital_merger','capital_spin_off') LIMIT 1",
            (account_id, instrument_id, as_of.isoformat()),
        ).fetchone():
            return None, None, "unknown", None, None
        booked_column = SQLiteStore._depot_booked_column(connection)
        report_mode = report_quantity is not None
        late_filter = (" AND (p.depot_booked_on IS NULL OR p.depot_booked_on<=?)"
                       if report_mode and booked_column == "p.depot_booked_on" else "")
        rows = connection.execute(
            f"SELECT l.*,{booked_column},COALESCE(l.acquired_on,p.effective_date,o.effective_date,e.booking_date) AS basis_date,"
            "CASE WHEN e.kind IN ('DELIVERY_INBOUND','DEPOT_TRANSFER') THEN p.effective_date END AS available_from "
            "FROM acquisition_lots l LEFT JOIN positions p ON p.position_id=l.origin_position_id "
            "LEFT JOIN opening_entries o ON o.lot_id=l.lot_id LEFT JOIN events e ON e.event_id=COALESCE(p.event_id,o.event_id) "
            "WHERE l.instrument_id=? ORDER BY COALESCE(l.acquired_on,p.effective_date,o.effective_date,e.booking_date),l.lot_id",
            (instrument_id,),
        ).fetchall()
        if not rows:
            return None, None, "unknown", None, None
        ids = tuple(row["lot_id"] for row in rows)
        marks = ",".join("?" for _ in ids)
        transfer_rows = connection.execute(
            "SELECT la.lot_id,la.source_account_id,la.destination_account_id,portman_sum_decimal(la.quantity_decimal) AS quantity "
            "FROM lot_allocations la JOIN events e ON e.event_id=la.event_id "
            f"WHERE la.lot_id IN ({marks}) AND e.booking_date<=? GROUP BY la.lot_id,la.source_account_id,la.destination_account_id",
            (*ids, as_of.isoformat()),
        ).fetchall()
        consumption_rows = connection.execute(
            "SELECT c.lot_id,p.account_id,portman_sum_decimal(c.quantity_decimal) AS quantity "
            "FROM lot_quantity_consumptions c JOIN positions p ON p.position_id=c.position_id "
            f"WHERE c.lot_id IN ({marks}) AND p.effective_date<=?{late_filter} GROUP BY c.lot_id,p.account_id",
            (*ids, as_of.isoformat(), *((as_of.isoformat(),) if late_filter else ())),
        ).fetchall()
        transfers: dict[str, RationalAmount] = {}
        for item in transfer_rows:
            quantity = RationalAmount.from_decimal(item["quantity"])
            if item["source_account_id"] == account_id and item["destination_account_id"] not in (None, account_id):
                transfers[item["lot_id"]] = transfers.get(item["lot_id"], RationalAmount(0)) - quantity
            if item["destination_account_id"] == account_id and item["source_account_id"] != account_id:
                transfers[item["lot_id"]] = transfers.get(item["lot_id"], RationalAmount(0)) + quantity
        consumed = {item["lot_id"]: RationalAmount.from_decimal(item["quantity"])
                    for item in consumption_rows if item["account_id"] == account_id}
        action_consumptions = connection.execute(
            "SELECT s.lot_id,portman_sum_decimal(s.allocation_quantity) AS quantity "
            "FROM corporate_action_lot_sources s JOIN events e ON e.event_id=s.event_id "
            "WHERE s.account_id=? AND s.instrument_id=? AND e.kind IN ('capital_split','capital_reverse_split','capital_exchange','capital_merger') "
            "AND e.booking_date<=? GROUP BY s.lot_id",
            (account_id, instrument_id, as_of.isoformat()),
        ).fetchall()
        consumed_by_action = {item["lot_id"]: RationalAmount.from_decimal(item["quantity"]) for item in action_consumptions}
        total = RationalAmount(0)
        covered_quantity = RationalAmount(0)
        currency = None
        fees = RationalAmount(0)
        fee_currency = None
        cost_known = fee_known = True
        included = 0
        for row in rows:
            initial = RationalAmount.from_decimal(row["original_quantity_decimal"]) \
                if row["account_id"] == account_id else RationalAmount(0)
            moved = transfers.get(row["lot_id"], RationalAmount(0))
            sold = consumed.get(row["lot_id"], RationalAmount(0))
            action_consumed = consumed_by_action.get(row["lot_id"], RationalAmount(0))
            remaining = initial + moved - sold - action_consumed
            if remaining.numerator <= 0:
                continue
            # Prüfbefund B1: eingelieferte/übertragene Tranchen zählen erst ab dem Liefertag; das übernommene
            # Anschaffungsdatum bestimmt nur die FIFO-Reihenfolge.
            if row["available_from"] is not None and date.fromisoformat(row["available_from"]) > as_of:
                continue
            if report_mode and row["depot_booked_on"] and row["depot_booked_on"] > as_of.isoformat():
                continue  # am/vor dem Stichtag gehandelt, erst danach gebucht: nicht im Report enthalten
            if row["basis_date"] is None:
                cost_known = fee_known = False
                included += 1
                covered_quantity += remaining
                continue
            if date.fromisoformat(row["basis_date"]) > as_of:
                continue
            included += 1
            covered_quantity += remaining
            original_quantity = RationalAmount.from_decimal(row["original_quantity_decimal"])
            fraction = remaining / original_quantity
            lot_cost, lot_fee = SQLiteStore._lot_cost(row), SQLiteStore._lot_fee(row)
            lot_currency = SQLiteStore._lot_cost_currency(row)
            if lot_cost is None or not lot_currency:
                cost_known = False
            else:
                if currency is not None and currency != lot_currency:
                    cost_known = False
                currency = lot_currency
                total += lot_cost * fraction
            if lot_fee is None or not row["fee_currency"]:
                fee_known = False
            else:
                if fee_currency is not None and fee_currency != row["fee_currency"]:
                    fee_known = False
                fee_currency = row["fee_currency"]
                fees += lot_fee * fraction
        if not included:
            return None, None, "unknown", None, None
        stock_row = connection.execute(
            "SELECT * FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? ORDER BY as_of DESC LIMIT 1",
            (account_id, f"INSTRUMENT:{instrument_id}", as_of.isoformat()),
        ).fetchone()
        known_stock = report_quantity if report_mode else SQLiteStore._index_quantity(stock_row)
        if known_stock is not None and covered_quantity != known_stock:
            return None, None, "unknown", None, None
        basis = (total, currency, "known") if cost_known and currency else (None, None, "unknown")
        fee_values = (fees, fee_currency) if fee_known and fee_currency else (None, None)
        return basis[0], basis[1], basis[2], fee_values[0], fee_values[1]

    def get_depot_activity(self, account_id: str, instrument_id: str, as_of: date,
                           date_from: date | None = None):
        """Aggregiert belegte Ertragsbuchungen und Gebühren/Steuern je Depotposition."""
        return self._depot_activity(account_id, instrument_id, as_of, date_from)[None]

    def _depot_activity(self, account_id: str, instrument_id: str, as_of: date, date_from: date | None = None, *,
                        by_year: bool = False, connection: sqlite3.Connection | None = None):
        """Depotaktivität als {None: Summe} oder mit by_year={Buchungsjahr: Summe} (V10-179: Erträge je Jahr in einem
        Durchgang, dieselben Regeln wie get_depot_activity). Eine übergebene Verbindung bleibt offen."""
        from portman_v10.application.contracts import DepotActivityLine, DepotActivitySummary

        if date_from is not None and date_from > as_of:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "date_from darf as_of nicht überschreiten")
        own_connection = connection is None
        connection = connection or self.connect()
        try:
            account = connection.execute("SELECT kind FROM accounts WHERE account_id=?", (account_id,)).fetchone()
            if account is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Depot nicht gefunden")
            if account["kind"] != "position":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Depotaktivität benötigt ein Depotkonto")
            if connection.execute("SELECT 1 FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Wertpapier nicht gefunden")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            date_filter = " AND e.booking_date<=?"
            params = [account_id, instrument_id, as_of.isoformat()]
            if date_from is not None:
                date_filter += " AND e.booking_date>=?"
                params.append(date_from.isoformat())
            event_rows = connection.execute(
                "SELECT DISTINCT e.event_id,e.kind,e.booking_date FROM event_instrument_attributions a "
                "JOIN events e ON e.event_id=a.event_id WHERE a.depot_account_id=? AND a.instrument_id=?" + date_filter +
                " ORDER BY e.booking_date,e.event_id", params,
            ).fetchall()
            reversal_params = [account_id, instrument_id, as_of.isoformat()]
            reversal_date_filter = " AND cash.booking_date<=?"
            if date_from is not None:
                reversal_date_filter += " AND cash.booking_date>=?"
                reversal_params.append(date_from.isoformat())
            reversal_rows = connection.execute(
                "SELECT DISTINCT cash.event_id,cash.kind,cash.booking_date FROM dividend_reversal_links r "
                "JOIN event_instrument_attributions a ON a.event_id=r.original_event_id "
                "JOIN events original ON original.event_id=r.original_event_id "
                "JOIN events cash ON cash.event_id=r.cash_event_id "
                "WHERE a.depot_account_id=? AND a.instrument_id=? AND original.kind='DIVIDEND'" + reversal_date_filter +
                " ORDER BY cash.booking_date,cash.event_id", reversal_params,
            ).fetchall()
            reversal_event_ids = {row["event_id"] for row in reversal_rows}
            event_rows_by_id = {row["event_id"]: row for row in (*event_rows, *reversal_rows)}
            event_rows = tuple(event_rows_by_id[event_id] for event_id in sorted(event_rows_by_id))
            event_ids = tuple(event_rows_by_id)
            empty = {None: DepotActivitySummary(account_id, instrument_id, as_of, date_from, revision, (), 0, "unknown")}
            if not event_ids:
                return {} if by_year else empty
            marks = ",".join("?" for _ in event_ids)
            component_rows = connection.execute(
                f"SELECT event_id,component_type,component_subtype,amount_decimal,currency FROM event_components "
                f"WHERE event_id IN ({marks}) AND (component_type IN ('gross','tax','fee') "
                f"OR (component_type='other' AND component_subtype='gross_income')) ORDER BY event_id,component_id",
                event_ids,
            ).fetchall()
            components_by_event: dict[str, list[sqlite3.Row]] = {}
            for row in component_rows:
                components_by_event.setdefault(row["event_id"], []).append(row)
            # V10-125: Eine Report-Geldbuchung mit zugeordneter Steuermitteilung (Ertrag brutto, V10-145) ist ein Ertrag.
            # Verkauf/Einlösung nicht: dort ist „vor Steuern“ der Erlös, kein Ertrag.
            def sale_document(event_id):
                return connection.execute(
                    "SELECT 1 FROM event_documents ed JOIN import_job_documents jd ON jd.document_id=ed.document_id "
                    "WHERE ed.event_id=? AND jd.handler_id IN ('einloesung','einloesung_steuer','wertpapierverkauf',"
                    "'verkauf_investmentfonds_steuer') LIMIT 1", (event_id,)).fetchone() is not None

            income_events = {row["event_id"] for row in event_rows
                             if row["kind"] in _INCOME_EVENT_KINDS
                             or (row["kind"] == "CASH_BOOKING" and any(
                                 component["component_type"] == "other" for component in components_by_event.get(row["event_id"], ()))
                                 and not sale_document(row["event_id"]))}
            relevant_ids = {event_id for event_id in event_ids
                             if event_id in income_events or event_id in reversal_event_ids
                             or any(row["component_type"] in {"fee", "tax"}
                                    for row in components_by_event.get(event_id, ())) }
            if not relevant_ids:
                return {} if by_year else empty
            year_of = {event_id: int(row["booking_date"][:4]) if by_year else None for event_id, row in event_rows_by_id.items()}
            # V10-140 (Nutzerentscheidung 12.12.2026): Deka-Ausschüttung mit Wiederanlage hat keine Geldposition; Ertrag
            # netto = gedruckter Ausschüttungsbetrag, der wiederangelegt wurde (brutto bleibt unbekannt).
            deka_net = {row["event_id"]: (row["amount_decimal"], row["currency"]) for row in connection.execute(
                f"SELECT c.event_id,c.amount_decimal,c.currency FROM event_components c WHERE c.event_id IN ({marks}) "
                "AND c.component_type='trade_value' AND c.component_subtype='settlement_amount' AND c.amount_decimal IS NOT NULL "
                "AND EXISTS (SELECT 1 FROM event_documents d JOIN import_job_documents j ON j.document_id=d.document_id "
                "WHERE d.event_id=c.event_id AND j.plugin_id='user.deka-quartalsbericht' AND j.handler_id IN ('quartalsbericht','ertragsabrechnung'))",
                event_ids)}

            # Werte werden als kanonische Dezimalstrings summiert; unbekannte Einzelwerte
            # machen ausschließlich ihre jeweilige Kategorie/Währung unvollständig.
            buckets: dict[tuple[int | None, str, str | None, str | None], dict] = {}

            def add(category: str, subtype: str | None, currency: str | None,
                    amount: str | None, event_id: str) -> None:
                key = (year_of[event_id], category, subtype, currency)
                bucket = buckets.setdefault(key, {"values": [], "events": set(), "unknown": False})
                bucket["events"].add(event_id)
                if amount is None or currency is None:
                    bucket["unknown"] = True
                else:
                    bucket["values"].append(amount)

            for row in event_rows:
                event_id = row["event_id"]
                if event_id not in relevant_ids:
                    continue
                event_components = components_by_event.get(event_id, ())
                for component in event_components:
                    if component["component_type"] in {"gross", "tax", "fee"}:
                        add(component["component_type"], component["component_subtype"], component["currency"],
                            component["amount_decimal"], event_id)
                if event_id in income_events or event_id in reversal_event_ids:
                    if event_id in income_events:
                        gross_facts = [component for component in event_components if component["component_type"] == "gross"]
                        if not gross_facts:
                            # V10-125: Ertrag brutto laut Steuermitteilung, wenn eindeutig (gleicher Wert aus mehreren
                            # Mitteilungen zählt einmal; abweichende oder fehlende Werte bleiben unbekannt).
                            stated = {(component["amount_decimal"] and canonical_decimal(component["amount_decimal"]), component["currency"])
                                      for component in event_components
                                      if component["component_type"] == "other" and component["component_subtype"] == "gross_income"}
                            if len(stated) == 1 and all(amount is not None and currency for amount, currency in stated):
                                amount, currency = next(iter(stated))
                                add("gross", None, currency, amount, event_id)
                            else:
                                add("gross", None, None, None, event_id)
                    cash_rows = connection.execute(
                        "SELECT p.amount_decimal,p.currency FROM positions p JOIN accounts a ON a.account_id=p.account_id "
                        "WHERE p.event_id=? AND a.kind='cash' ORDER BY p.position_id", (event_id,),
                    ).fetchall()
                    if not cash_rows and event_id in deka_net and event_id in income_events:
                        add("net", None, deka_net[event_id][1], deka_net[event_id][0], event_id)
                    elif not cash_rows:
                        add("net", None, None, None, event_id)
                    else:
                        for cash in cash_rows:
                            add("net", None, cash["currency"], cash["amount_decimal"], event_id)
            lines_by_year: dict[int | None, list] = {}
            for (year, category, subtype, currency), bucket in sorted(
                    buckets.items(), key=lambda entry: (entry[0][0] or 0, entry[0][1], entry[0][2] or "", entry[0][3] or "")):
                unknown = bucket["unknown"]
                amount = ExactValue(sum_decimal_text(bucket["values"])) if bucket["values"] and not unknown else None
                completeness = "incomplete" if unknown and bucket["values"] else "unknown" if unknown else "complete"
                lines_by_year.setdefault(year, []).append(DepotActivityLine(category, subtype, currency, amount,
                                                                            len(bucket["events"]), completeness))
            result = {}
            for year, lines in lines_by_year.items():
                count = sum(1 for event_id in relevant_ids if year_of[event_id] == year)
                completeness = "complete" if lines and all(line.completeness == "complete" for line in lines) else "incomplete"
                start = date_from if year is None else max(date_from or date(year, 1, 1), date(year, 1, 1))
                end = as_of if year is None else min(as_of, date(year, 12, 31))
                result[year] = DepotActivitySummary(account_id, instrument_id, end, start, revision, tuple(lines), count, completeness)
            return result if by_year else (result or empty)
        finally:
            if own_connection:
                connection.close()

    def get_instrument_result(self, instrument_id: str, as_of: date):
        """V10-125: Kosten und Ergebnis je Instrument und Depot bis zum Stichtag.

        Anschaffungskosten aus Tranchen, realisiertes Ergebnis aus FIFO-Verkaufszuordnungen, Erträge/Steuern/Gebühren aus
        der Depotaktivität (Belegbestandteile), Vorabpauschale aus Steuerinformationen, sonstige Geldbuchungen mit
        Wertpapierbezug getrennt als „nicht eingeordnet“. Fehlende Einzelwerte machen die Zeile unvollständig, nie null.
        """
        from portman_v10.application.contracts import InstrumentDepotResult, InstrumentResult, InstrumentResultLine
        from portman_v10.domain.rational import RationalAmount

        day = as_of.isoformat()
        connection = self.connect()
        try:
            if connection.execute("SELECT 1 FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Wertpapier nicht gefunden")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            depots = {row[0] for row in connection.execute(
                "SELECT account_id FROM acquisition_lots WHERE instrument_id=? AND (acquired_on IS NULL OR acquired_on<=?) "
                "UNION SELECT a.depot_account_id FROM event_instrument_attributions a JOIN events e ON e.event_id=a.event_id "
                "WHERE a.instrument_id=? AND e.booking_date<=? "
                "UNION SELECT depot_account_id FROM instrument_tax_notices WHERE instrument_id=? AND accrual_date<=?",
                (instrument_id, day, instrument_id, day, instrument_id, day))}
            buckets: dict[tuple, dict] = {}

            def add(depot, category, subtype, currency, amount, key):
                bucket = buckets.setdefault((depot, category, subtype, currency), {"values": [], "keys": set(), "unknown": False})
                bucket["keys"].add(key)
                if amount is None or currency is None:
                    bucket["unknown"] = True
                else:
                    bucket["values"].append(amount)

            for depot in sorted(value for value in depots if value):
                for lot in connection.execute(
                        "SELECT lot_id,original_cost_decimal,original_cost_rational,cost_currency,rational_cost_currency "
                        "FROM acquisition_lots "
                        "WHERE instrument_id=? AND account_id=? AND (acquired_on IS NULL OR acquired_on<=?)",
                        (instrument_id, depot, day)):
                    add(depot, "acquisition_cost", None, SQLiteStore._lot_cost_currency(lot), SQLiteStore._lot_cost(lot),
                        lot["lot_id"])
                for sale in connection.execute(
                        "SELECT s.event_id,s.lot_id,s.realized_result_rational,s.cost_currency FROM sale_lot_allocations s "
                        "JOIN acquisition_lots l ON l.lot_id=s.lot_id JOIN events e ON e.event_id=s.event_id "
                        "WHERE l.instrument_id=? AND l.account_id=? AND e.booking_date<=?", (instrument_id, depot, day)):
                    result = sale["realized_result_rational"]
                    add(depot, "realized_result", None, sale["cost_currency"],
                        RationalAmount.from_storage_text(result) if result else None, (sale["event_id"], sale["lot_id"]))
                activity = self.get_depot_activity(depot, instrument_id, as_of)
                for line in activity.lines:
                    category = {"gross": "income_gross", "net": "income_net"}.get(line.category, line.category)
                    bucket = buckets.setdefault((depot, category, line.subtype, line.currency),
                                                {"values": [], "keys": set(), "unknown": False, "count": 0})
                    bucket["count"] = bucket.get("count", 0) + line.booking_count
                    if line.amount is None or line.completeness != "complete":
                        bucket["unknown"] = True
                    if line.amount is not None:
                        bucket["values"].append(RationalAmount.from_decimal(line.amount.text))
            for notice in connection.execute(
                    "SELECT notice_id,depot_account_id,components_json FROM instrument_tax_notices WHERE instrument_id=? AND accrual_date<=?",
                    (instrument_id, day)):
                for component in json.loads(notice["components_json"]):
                    if component["category"] != "tax_detail" or component["kind"] in _TAX_RATE_KINDS:
                        continue
                    add(notice["depot_account_id"], "advance_tax", component["kind"], component["currency"],
                        RationalAmount.from_decimal(component["amount"]) if component["amount"] is not None else None,
                        notice["notice_id"])
            # Geldbuchungen mit Wertpapierbezug ohne Vorgangsart/Bestandteile (z. B. Entgelte, nicht zugeordnete Raten).
            for row in connection.execute(
                    "SELECT DISTINCT e.event_id,a.depot_account_id,p.currency,p.amount_decimal FROM event_instrument_attributions a "
                    "JOIN events e ON e.event_id=a.event_id JOIN positions p ON p.event_id=e.event_id AND p.currency IS NOT NULL "
                    "WHERE a.instrument_id=? AND e.kind='CASH_BOOKING' AND e.booking_date<=? "
                    "AND NOT EXISTS (SELECT 1 FROM event_components c WHERE c.event_id=e.event_id) "
                    "AND NOT EXISTS (SELECT 1 FROM event_instrument_attributions b WHERE b.event_id=e.event_id "
                    "AND b.instrument_id=a.instrument_id AND b.depot_account_id IS NOT NULL AND a.depot_account_id IS NULL)",
                    (instrument_id, day)):
                amount = row["amount_decimal"]
                add(row["depot_account_id"], "unclassified_cash", "debit" if amount and amount.startswith("-") else "credit",
                    row["currency"], RationalAmount.from_decimal(amount) if amount is not None else None, row["event_id"])
            order = ("acquisition_cost", "realized_result", "income_gross", "income_net", "tax", "fee", "advance_tax", "unclassified_cash")
            by_depot: dict[str | None, list] = {}
            for (depot, category, subtype, currency), bucket in sorted(
                    buckets.items(), key=lambda entry: (entry[0][0] is None, entry[0][0] or "", order.index(entry[0][1]),
                                                        entry[0][2] or "", entry[0][3] or "")):
                total = None
                for value in bucket["values"]:
                    total = value if total is None else total + value
                unknown = bucket["unknown"]
                completeness = "complete" if not unknown else "incomplete" if bucket["values"] else "unknown"
                by_depot.setdefault(depot, []).append(InstrumentResultLine(
                    category, subtype, currency, None if unknown and not bucket["values"] else total,
                    bucket.get("count") or len(bucket["keys"]), completeness))
            return InstrumentResult(instrument_id, as_of, revision,
                                    tuple(InstrumentDepotResult(depot, tuple(lines)) for depot, lines in by_depot.items()))
        finally:
            connection.close()

    def list_depot_activities(self, account_id: str, kinds: tuple[str, ...] = (), cursor: str | None = None,
                              limit: int = 50):
        """V10-180: Zeitleiste eines Depots – Vorgänge mit Stückposition im Depot oder Wertpapierzuordnung zum Depot."""
        return self._list_activities(None, account_id, kinds, cursor, limit)

    def list_instrument_activities(self, instrument_id: str, kinds: tuple[str, ...] = (), cursor: str | None = None,
                                   limit: int = 50):
        return self._list_activities(instrument_id, None, kinds, cursor, limit)

    def _list_activities(self, instrument_id: str | None, depot_id: str | None, kinds: tuple[str, ...] = (),
                         cursor: str | None = None, limit: int = 50):
        """V10-177: Vorgänge zu einem Wertpapier (Position oder Wertpapierzuordnung), neueste zuerst, seitenweise.

        Je Vorgang Stück, Geldbetrag, belegte Gebühren/Steuern, Ertrag brutto und bei Kauf/Verkauf der Kurs je Stück:
        Kauf (−Betrag − Gebühren − Steuern) ÷ |Stück|, Verkauf (Betrag + Gebühren + Steuern) ÷ |Stück|. Ein unbekannter
        Einzelwert macht die Summe unbekannt (None); ohne belegte Gebühr/Steuer zählt der Kurs ohne diesen Abzug.
        """
        from portman_v10.application.contracts import InstrumentActivity, InstrumentActivityPage

        if not 1 <= limit <= 200:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 200 liegen")
        connection = self.connect()
        try:
            if instrument_id is not None and connection.execute(
                    "SELECT 1 FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Wertpapier nicht gefunden")
            if depot_id is not None:
                depot = connection.execute("SELECT kind FROM accounts WHERE account_id=?", (depot_id,)).fetchone()
                if depot is None:
                    raise ApplicationError(ErrorCode.NOT_FOUND, "Depot nicht gefunden")
                if depot["kind"] != "position":
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Zeitleiste benötigt ein Depotkonto")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            offset = 0
            if cursor:
                cursor_revision, separator, cursor_offset = cursor.partition(":")
                if not separator or not cursor_revision.isdigit() or not cursor_offset.isdigit():
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ungültiger Seitenzeiger")
                if int(cursor_revision) != revision:
                    raise ApplicationError(ErrorCode.STALE_REVISION, "Die Vorgänge haben sich geändert; bitte von vorn laden")
                offset = int(cursor_offset)
            if depot_id is None:
                clauses = ["e.event_id IN (SELECT event_id FROM positions WHERE instrument_id=? "
                           "UNION SELECT event_id FROM event_instrument_attributions WHERE instrument_id=?)"]
                params: list = [instrument_id, instrument_id]
            else:
                clauses = ["e.event_id IN (SELECT event_id FROM positions WHERE account_id=? "
                           "UNION SELECT event_id FROM event_instrument_attributions WHERE depot_account_id=?)"]
                params = [depot_id, depot_id]
            if kinds:
                clauses.append("e.kind IN (" + ",".join("?" for _ in kinds) + ")")
                params.extend(kinds)
            where = " AND ".join(clauses)
            total = connection.execute(f"SELECT COUNT(*) FROM events e WHERE {where}", params).fetchone()[0]
            rows = connection.execute(
                f"SELECT e.event_id,e.kind,e.booking_date,e.completeness FROM events e WHERE {where} "
                "ORDER BY e.booking_date DESC,e.event_id DESC LIMIT ? OFFSET ?", (*params, limit + 1, offset)).fetchall()
            selected = rows[:limit]
            event_ids = tuple(row["event_id"] for row in selected)
            positions: dict[str, list] = {event_id: [] for event_id in event_ids}
            components: dict[str, list] = {event_id: [] for event_id in event_ids}
            depots: dict[str, set] = {event_id: set() for event_id in event_ids}
            documents: dict[str, int] = {}
            if event_ids:
                marks = ",".join("?" for _ in event_ids)
                for row in connection.execute(
                        f"SELECT p.event_id,p.account_id,a.kind account_kind,p.currency,p.amount_decimal,p.instrument_id,p.quantity_decimal "
                        f"FROM positions p JOIN accounts a ON a.account_id=p.account_id WHERE p.event_id IN ({marks}) "
                        f"ORDER BY p.event_id,p.position_id", event_ids):
                    positions[row["event_id"]].append(row)
                for row in connection.execute(
                        f"SELECT event_id,component_type,component_subtype,amount_decimal,currency FROM event_components "
                        f"WHERE event_id IN ({marks}) AND (component_type IN ('fee','tax','gross') "
                        f"OR (component_type='trade_value' AND component_subtype IN ('price','settlement_amount')) "
                        f"OR (component_type='other' AND component_subtype='gross_income')) ORDER BY event_id,component_id", event_ids):
                    components[row["event_id"]].append(row)
                attributed_instruments: dict[str, set] = {event_id: set() for event_id in event_ids}
                for row in connection.execute(
                        f"SELECT DISTINCT event_id,depot_account_id,instrument_id FROM event_instrument_attributions "
                        f"WHERE event_id IN ({marks})", event_ids):
                    if instrument_id is not None and row["instrument_id"] != instrument_id:
                        continue
                    if depot_id is not None and row["depot_account_id"] != depot_id:
                        continue
                    if row["depot_account_id"] is not None:
                        depots[row["event_id"]].add(row["depot_account_id"])
                    attributed_instruments[row["event_id"]].add(row["instrument_id"])
                documents = {row[0]: row[1] for row in connection.execute(
                    f"SELECT event_id,COUNT(DISTINCT document_id) FROM event_documents WHERE event_id IN ({marks}) GROUP BY event_id",
                    event_ids)}

            def total_of(values):
                """(Status, Summe, Währung): absent = nichts belegt; unknown = Einzelwert unbekannt oder Währungen uneinheitlich."""
                if not values:
                    return "absent", None, None
                currencies = {value["currency"] for value in values}
                if any(value["amount_decimal"] is None for value in values) or len(currencies) != 1 or None in currencies:
                    return "unknown", None, None
                return "known", sum_decimal_text([value["amount_decimal"] for value in values]), next(iter(currencies))

            items = []
            for row in selected:
                event_id = row["event_id"]
                if instrument_id is not None:
                    own = [value for value in positions[event_id] if value["instrument_id"] == instrument_id]
                else:
                    own = [value for value in positions[event_id] if value["account_id"] == depot_id and value["instrument_id"]]
                event_instruments = {value["instrument_id"] for value in own} or (
                    attributed_instruments.get(event_id, set()) if event_ids else set())
                if instrument_id is None and len({value["instrument_id"] for value in own}) > 1:
                    own = []  # mehrere Wertpapiere in einem Vorgang: keine gemeinsame Stückzahl
                quantity = (sum_decimal_text([value["quantity_decimal"] for value in own])
                            if own and all(value["quantity_decimal"] is not None for value in own) else None)
                depot_ids = {value["account_id"] for value in own} or depots[event_id]
                cash = [value for value in positions[event_id] if value["account_kind"] == "cash" and value["currency"]]
                cash_status, amount, currency = total_of(cash)
                cash_accounts = {value["account_id"] for value in cash}
                amount_source = "cash" if cash_status == "known" else None
                if cash_status == "absent":
                    # Nutzerauftrag 8. Dezember 2026: ohne Geldposition der gedruckte Zahlungsbetrag (FNZ), Vorzeichen wie
                    # eine Kontobuchung (Kauf belastet, Verkauf/Ertrag schreibt gut); nur Anzeige, keine Summe.
                    printed_settlements = {(v["amount_decimal"], v["currency"]) for v in components[event_id]
                                           if v["component_type"] == "trade_value" and v["component_subtype"] == "settlement_amount"
                                           and v["amount_decimal"] is not None and v["currency"]}
                    if len(printed_settlements) == 1 and row["kind"] in {"BUY", "SELL", "DIVIDEND"}:
                        amount, currency = next(iter(printed_settlements))
                        if row["kind"] == "BUY" and compare_decimal_text(amount, "0") != 0:
                            amount = canonical_decimal("-" + amount.lstrip("-"))
                        amount_source = "printed"
                fee_status, fees, fee_currency = total_of([value for value in components[event_id] if value["component_type"] == "fee"])
                tax_status, taxes, tax_currency = total_of([value for value in components[event_id] if value["component_type"] == "tax"])
                gross_status, gross, _gross_currency = total_of(
                    [value for value in components[event_id] if value["component_type"] == "gross"])
                if gross_status == "absent":
                    stated = {(canonical_decimal(value["amount_decimal"]), value["currency"])
                              for value in components[event_id] if value["component_type"] == "other" and value["amount_decimal"]}
                    gross = next(iter(stated))[0] if len(stated) == 1 else None
                printed_prices = {(v["amount_decimal"], v["currency"]) for v in components[event_id]
                                  if v["component_type"] == "trade_value" and v["component_subtype"] == "price"
                                  and v["amount_decimal"] and v["currency"]}
                unit_price = None
                price_currency = None
                price_source = None
                if len(printed_prices) == 1 and len({v["instrument_id"] for v in positions[event_id] if v["instrument_id"]}) <= 1:
                    printed, price_currency = next(iter(printed_prices))
                    unit_price = RationalAmount.from_decimal(printed)
                    price_source = "printed"
                elif (not printed_prices and row["kind"] in {"BUY", "SELL"} and cash_status == "known" and quantity is not None
                        and fee_status != "unknown" and tax_status != "unknown"
                        and fee_currency in (None, currency) and tax_currency in (None, currency)):
                    pieces = RationalAmount.from_decimal(quantity)
                    cash_value = RationalAmount.from_decimal(amount)
                    costs = RationalAmount(0)
                    for value in (fees, taxes):
                        if value is not None:
                            costs = costs + RationalAmount.from_decimal(value)
                    if pieces.numerator != 0:
                        if row["kind"] == "BUY":
                            market = RationalAmount(-cash_value.numerator, cash_value.denominator) - costs
                        else:
                            market = cash_value + costs
                        price = market / RationalAmount(abs(pieces.numerator), pieces.denominator)
                        if price.numerator > 0:
                            unit_price = price
                            price_currency = currency
                            price_source = "calculated"
                items.append(InstrumentActivity(
                    event_id, date.fromisoformat(row["booking_date"]), row["kind"],
                    next(iter(depot_ids)) if len(depot_ids) == 1 else None,
                    next(iter(cash_accounts)) if len(cash_accounts) == 1 else None,
                    ExactValue(quantity) if quantity is not None else None,
                    ExactValue(amount) if amount is not None else None, currency,
                    ExactValue(fees) if fees is not None else None, ExactValue(taxes) if taxes is not None else None,
                    ExactValue(gross) if gross is not None else None, unit_price,
                    documents.get(event_id, 0), row["completeness"],
                    instrument_id if instrument_id is not None else (next(iter(event_instruments)) if len(event_instruments) == 1 else None),
                    price_currency, price_source, amount_source))
            next_cursor = f"{revision}:{offset + limit}" if len(rows) > limit else None
            return InstrumentActivityPage(tuple(items), next_cursor, revision, total)
        finally:
            connection.close()

    def set_instrument_ter(self, instrument_id: str, ter_percent: ExactValue | None, expected_revision: int):
        """V10-180: TER-Satz in % p. a. setzen (None = unbekannt); Revision und Änderungsprotokoll wie Stammdaten."""
        if ter_percent is not None:
            try:
                text = canonical_decimal(ter_percent.text)
            except (ValueError, ArithmeticError) as error:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "TER muss eine Dezimalzahl sein") from error
            if text.startswith("-") or compare_decimal_text(text, "100") > 0:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "TER muss zwischen 0 und 100 % liegen")
        else:
            text = None
        with self.transaction() as connection:
            existing = connection.execute("SELECT revision FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone()
            if existing is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument nicht gefunden")
            if existing["revision"] != expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Instrument-Revision ist veraltet")
            before = self._instrument_audit_state(connection, instrument_id)
            connection.execute("UPDATE instruments SET ter_percent_decimal=?, revision=revision+1 WHERE instrument_id=?",
                               (text, instrument_id))
            data_revision = self._bump_metadata_revision(connection)
            self._record_manual_change(connection, data_revision, "instrument", instrument_id, "update", before,
                                       self._instrument_audit_state(connection, instrument_id))
            row = connection.execute("SELECT * FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone()
            return self._instrument_from_row(connection, row)

    def get_factsheet_cache(self, isins):
        """Liefert gespeicherte Factsheet-Werte; reine Cache-Metadaten ändern keine Instrumentrevision."""
        values = tuple(dict.fromkeys(value for value in isins if value))
        if not values:
            return {}
        connection = self.connect()
        try:
            marks = ",".join("?" for _ in values)
            rows = connection.execute(f"SELECT * FROM instrument_factsheet_cache WHERE isin IN ({marks})", values).fetchall()
            return {row["isin"]: dict(row) for row in rows}
        finally:
            connection.close()

    def save_factsheet_cache(self, value):
        """Speichert genau die API-Antworten pro ISIN, getrennt von manuell gepflegter TER."""
        with self.transaction() as connection:
            connection.execute("""INSERT INTO instrument_factsheet_cache
                (isin,ter_text,ter_percent_decimal,distribution_text,distribution_kind,as_of,source,fetched_at,http_status)
                VALUES (:isin,:ter_text,:ter_percent_decimal,:distribution_text,:distribution_kind,:as_of,:source,:fetched_at,:http_status)
                ON CONFLICT(isin) DO UPDATE SET ter_text=excluded.ter_text,ter_percent_decimal=excluded.ter_percent_decimal,
                distribution_text=excluded.distribution_text,distribution_kind=excluded.distribution_kind,as_of=excluded.as_of,
                source=excluded.source,fetched_at=excluded.fetched_at,http_status=excluded.http_status""", value)
        return value

    def get_depot_development(self, account_id: str, as_of: date):
        """V10-180: Entwicklung eines Depots je Kalenderjahr und Währung bis zum Stichtag.

        Vorgänge des Depots = Stückposition im Depot oder Wertpapierzuordnung zum Depot. Käufe/Verkäufe = Geldpositionen
        der Vorgänge BUY bzw. SELL/REDEMPTION; Geldfluss = alle Geldpositionen dieser Vorgänge. Erträge, Steuern und
        Gebühren aus der Depotaktivität je Wertpapier (gleiche Regeln wie get_depot_activity/Seite „Erträge“).
        Marktwert am Jahresende = Summe laut Report (get_depot_holdings) zum 31.12. bzw. Stichtag. TER-Schätzung =
        Σ TER % × Marktwert laut Report je Position, im laufenden Jahr anteilig (Tage/Jahrestage); Positionen ohne
        Marktwert oder ohne gepflegten TER-Satz (bei ETF/Fonds) machen sie unvollständig. Unbekanntes nie 0.
        """
        from portman_v10.application.contracts import DepotDevelopment, DepotYear, DepotYearFee, IncomeAmount

        rank = {"complete": 0, "incomplete": 1, "unknown": 2}

        def combine(parts):
            known = [part.amount.text for part in parts if part.amount is not None]
            amount = ExactValue(sum_decimal_text(known)) if known else None
            worst = max((part.completeness for part in parts), key=rank.__getitem__, default="unknown")
            if amount is None:
                worst = "unknown"
            elif worst == "unknown":
                worst = "incomplete"
            return IncomeAmount(amount, worst)

        unknown = IncomeAmount(None, "unknown")
        connection = self.connect()
        try:
            account = connection.execute("SELECT kind FROM accounts WHERE account_id=?", (account_id,)).fetchone()
            if account is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Depot nicht gefunden")
            if account["kind"] != "position":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Depotentwicklung benötigt ein Depotkonto")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            day = as_of.isoformat()
            from portman_v10.infrastructure.cost_reports import depot_year_costs
            reported_costs = depot_year_costs(connection, account_id)
            events = connection.execute(
                "SELECT e.event_id,e.kind,e.booking_date FROM events e WHERE e.booking_date<=? AND "
                "e.event_id IN (SELECT event_id FROM positions WHERE account_id=? "
                "UNION SELECT event_id FROM event_instrument_attributions WHERE depot_account_id=?)",
                (day, account_id, account_id)).fetchall()
            cash: dict[tuple[int, str], dict[str, list]] = {}
            counts: dict[int, int] = {}
            if events:
                kinds = {row["event_id"]: (row["kind"], int(row["booking_date"][:4])) for row in events}
                marks = ",".join("?" for _ in kinds)
                for row in connection.execute(
                        f"SELECT p.event_id,p.currency,p.amount_decimal FROM positions p JOIN accounts a ON a.account_id=p.account_id "
                        f"WHERE p.event_id IN ({marks}) AND a.kind='cash' AND p.currency IS NOT NULL", tuple(kinds)):
                    kind, year = kinds[row["event_id"]]
                    part = IncomeAmount(ExactValue(row["amount_decimal"]), "complete") if row["amount_decimal"] is not None else unknown
                    bucket = cash.setdefault((year, row["currency"]), {"all": [], "buy": [], "sell": []})
                    bucket["all"].append(part)
                    if kind == "BUY":
                        bucket["buy"].append(part)
                    elif kind in {"SELL", "REDEMPTION"}:
                        bucket["sell"].append(part)
                for kind, year in kinds.values():
                    counts[year] = counts.get(year, 0) + 1
            activity: dict[tuple[int, str], dict[str, list]] = {}
            instruments = [row[0] for row in connection.execute(
                "SELECT DISTINCT instrument_id FROM event_instrument_attributions WHERE depot_account_id=? "
                "UNION SELECT DISTINCT instrument_id FROM positions WHERE account_id=? AND instrument_id IS NOT NULL",
                (account_id, account_id))]
            for instrument in instruments:
                for year, summary in self._depot_activity(account_id, instrument, as_of, by_year=True, connection=connection).items():
                    for line in summary.lines:
                        if not line.currency:
                            # Wert ohne Währung: macht jede Währung dieses Jahres in der Kategorie unvollständig
                            for (bucket_year, _currency), bucket in activity.items():
                                if bucket_year == year:
                                    bucket.setdefault(("missing", line.category), []).append(unknown)
                            activity.setdefault((year, None), {}).setdefault(("missing", line.category), []).append(unknown)
                            continue
                        part = IncomeAmount(line.amount, line.completeness) if line.amount is not None else IncomeAmount(None, line.completeness)
                        bucket = activity.setdefault((year, line.currency), {})
                        bucket.setdefault((line.category, line.subtype if line.category == "fee" else None), []).append(part)
            years = sorted({year for year, _currency in cash} | {year for year, currency in activity if currency}
                           | {year for year, _currency in reported_costs if year <= as_of.year}, reverse=True)
            ter_rows = {row["instrument_id"]: (row["ter_percent_decimal"], row["asset_type"]) for row in connection.execute(
                "SELECT instrument_id,ter_percent_decimal,asset_type FROM instruments")}
            snapshots = connection.execute(
                "SELECT report_id,as_of,complete FROM depot_report_snapshots WHERE depot_account_id=? AND as_of<=? "
                "ORDER BY as_of,report_id", (account_id, day)).fetchall()
            latest_by_year: dict[int, sqlite3.Row] = {}
            for snapshot in snapshots:
                latest_by_year[int(snapshot["as_of"][:4])] = snapshot  # sortiert: letzter Report des Jahres gewinnt
            report_positions: dict[str, list] = {}
            chosen = tuple(snapshot["report_id"] for snapshot in latest_by_year.values())
            if chosen:
                marks = ",".join("?" for _ in chosen)
                for row in connection.execute(
                        f"SELECT report_id,instrument_id,quantity_decimal,market_value_decimal,market_value_currency,"
                        f"purchase_value_currency,price_currency FROM depot_report_positions WHERE report_id IN ({marks})", chosen):
                    report_positions.setdefault(row["report_id"], []).append(row)
        finally:
            connection.close()

        def negate(text):
            return text[1:] if text.startswith("-") else "-" + text

        def difference(total, parts):
            """total − Σ parts; unbekannt, sobald ein Wert fehlt; Vollständigkeit wie der schwächste Wert."""
            values = [total, *parts]
            if any(value.amount is None for value in values):
                return IncomeAmount(None, "unknown")
            amount = sum_decimal_text([total.amount.text, *(negate(value.amount.text) for value in parts)])
            worst = max((value.completeness for value in values), key=rank.__getitem__)
            return IncomeAmount(ExactValue(amount), "complete" if worst == "complete" else "incomplete")

        results = []
        market_end: dict[tuple[int, str], tuple[IncomeAmount, date]] = {}
        ter: dict[tuple[int, str], tuple[IncomeAmount, tuple[str, ...]]] = {}
        snapshot_years = sorted(latest_by_year)
        for year in sorted(set(years) | set(snapshot_years)):
            earlier = [value for value in snapshot_years if value <= year]
            if not earlier:
                continue
            snapshot = latest_by_year[earlier[-1]]
            report_day = date.fromisoformat(snapshot["as_of"])
            positions = report_positions.get(snapshot["report_id"], [])
            values: dict[str | None, list] = {}
            for position in positions:
                currency = position["market_value_currency"]
                if position["market_value_decimal"] is None or not currency:
                    values.setdefault(currency, []).append(unknown)
                else:
                    values.setdefault(currency, []).append(IncomeAmount(ExactValue(position["market_value_decimal"]),
                                                                         "complete" if snapshot["complete"] else "incomplete"))
            unknown_currency = values.pop(None, [])
            for currency, parts in values.items():
                market_end[(year, currency)] = (combine(parts + unknown_currency), report_day)
            end = min(as_of, date(year, 12, 31))
            share = RationalAmount((end - date(year, 1, 1)).days + 1, (date(year, 12, 31) - date(year, 1, 1)).days + 1)
            per_currency: dict[str | None, list] = {}
            missing: dict[str | None, set] = {}
            for position in positions:
                rate, asset_type = ter_rows.get(position["instrument_id"], (None, None))
                currency = position["market_value_currency"] or position["purchase_value_currency"] or position["price_currency"]
                if rate is None:
                    if asset_type in {"ETF", "fund"}:
                        missing.setdefault(currency, set()).add(position["instrument_id"])
                        per_currency.setdefault(currency, []).append(unknown)
                    continue
                if position["market_value_decimal"] is None or not position["market_value_currency"]:
                    per_currency.setdefault(currency, []).append(unknown)
                    continue
                cost = (RationalAmount.from_decimal(position["market_value_decimal"]) * RationalAmount.from_decimal(rate)
                        / RationalAmount(100) * share)
                per_currency.setdefault(currency, []).append(IncomeAmount(ExactValue(cost.display(2)), "complete"))
            unknown_ter = per_currency.pop(None, [])
            for currency, parts in per_currency.items():
                ter[(year, currency)] = (combine(parts + unknown_ter),
                                         tuple(sorted(missing.get(currency, set()) | missing.get(None, set()))))
        zero = IncomeAmount(ExactValue("0"), "complete")
        for year in years:
            currencies = sorted({currency for bucket_year, currency in cash if bucket_year == year}
                                | {currency for bucket_year, currency in activity if bucket_year == year and currency}
                                | {currency for bucket_year, currency in reported_costs if bucket_year == year})
            for currency in currencies:
                flows = cash.get((year, currency), {"all": [], "buy": [], "sell": []})
                parts = activity.get((year, currency), {})
                missing_parts = activity.get((year, None), {})

                def value(category, subtype=None):
                    found = list(parts.get((category, subtype), []))
                    found += missing_parts.get(("missing", category), [])
                    return combine(found) if found else IncomeAmount(None, "unknown")

                fees = tuple(DepotYearFee(subtype, combine(values + missing_parts.get(("missing", "fee"), [])))
                             for (category, subtype), values in sorted(parts.items(), key=lambda entry: str(entry[0]))
                             if category == "fee")
                end_value, end_day = market_end.get((year, currency), (IncomeAmount(None, "unknown"), None))
                previous, previous_day = market_end.get((year - 1, currency), (None, None))
                if (end_day is not None and end_day.year == year and previous is not None
                        and previous_day is not None and previous_day.year == year - 1):
                    change = difference(end_value, [previous])
                else:
                    change = IncomeAmount(None, "unknown")
                ter_value, ter_missing = ter.get((year, currency), (IncomeAmount(None, "unknown"), ()))
                purchases = combine(flows["buy"]) if flows["buy"] else zero
                sales = combine(flows["sell"]) if flows["sell"] else zero
                cash_flow = combine(flows["all"]) if flows["all"] else zero
                income_net = value("net")
                other = difference(cash_flow, [purchases, sales, income_net if income_net.amount is not None or
                                               parts.get(("net", None)) else zero])
                reported, reported_id = reported_costs.get((year, currency), (None, None))
                results.append(DepotYear(
                    year, currency, purchases, sales, income_net, value("gross"), cash_flow, other,
                    value("tax"), fees, ter_value, ter_missing, end_value, end_day, change, counts.get(year, 0),
                    ExactValue(reported) if reported is not None else None, reported_id))
        return DepotDevelopment(account_id, as_of, revision, tuple(results))

    def get_income_overview(self, as_of: date):
        """V10-179: Erträge je Kalenderjahr, Depot und Wertpapier aus der Depotaktivität (dieselben Regeln wie
        get_depot_activity, je Paar ein Durchgang) und Summen je Depot bzw. insgesamt, getrennt je Währung.

        Ertragsbeträge ohne Währung (z. B. Brutto unbekannt) machen die Werte jeder Währung desselben Paares und Jahres
        unvollständig; fehlt für eine Währung jeder Wert, bleibt sie unbekannt. Summen addieren nur bekannte Werte und
        übernehmen die schwächste Vollständigkeit; nie wird Unbekanntes als 0 gezählt.
        """
        from portman_v10.application.contracts import IncomeAmount, IncomeLine, IncomeOverview

        rank = {"complete": 0, "incomplete": 1, "unknown": 2}

        def combine(parts):
            known = [part.amount.text for part in parts if part.amount is not None]
            amount = ExactValue(sum_decimal_text(known)) if known else None
            worst = max((part.completeness for part in parts), key=rank.__getitem__, default="unknown")
            if amount is None:
                worst = "unknown"
            elif worst == "unknown":
                worst = "incomplete"
            return IncomeAmount(amount, worst)

        connection = self.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            pairs = connection.execute(
                "SELECT DISTINCT a.depot_account_id,a.instrument_id FROM event_instrument_attributions a "
                "JOIN events e ON e.event_id=a.event_id JOIN accounts acc ON acc.account_id=a.depot_account_id "
                "WHERE a.depot_account_id IS NOT NULL AND acc.kind='position' AND e.booking_date<=? "
                "ORDER BY a.depot_account_id,a.instrument_id", (as_of.isoformat(),)).fetchall()
            lines = []
            for depot_id, instrument_id in pairs:
                for year, summary in sorted(self._depot_activity(depot_id, instrument_id, as_of, by_year=True,
                                                                 connection=connection).items()):
                    income = [line for line in summary.lines if line.category in {"gross", "net"}]
                    if not income:
                        continue
                    count = max((line.booking_count for line in income if line.category == "net"), default=0)
                    currencies = sorted({line.currency for line in income if line.currency})
                    for currency in currencies:
                        values = {}
                        for category in ("gross", "net"):
                            parts = [IncomeAmount(line.amount, line.completeness) for line in income
                                     if line.category == category and line.currency == currency]
                            unknown = [line for line in income if line.category == category and not line.currency]
                            if unknown or not parts:
                                parts.append(IncomeAmount(None, "unknown"))
                            values[category] = combine(parts)
                        lines.append(IncomeLine(year, depot_id, instrument_id, currency, values["gross"], values["net"], count))

            def grouped(key):
                groups: dict[tuple, list] = {}
                for line in lines:
                    groups.setdefault(key(line), []).append(line)
                return tuple(IncomeLine(year, depot, None, currency, combine([line.gross for line in members]),
                                        combine([line.net for line in members]), sum(line.booking_count for line in members))
                             for (year, depot, currency), members in sorted(groups.items(), key=lambda entry: (
                                 -(entry[0][0] or 0), entry[0][1] or "", entry[0][2])))

            ordered = tuple(sorted(lines, key=lambda line: (-line.year, line.depot_account_id or "", line.instrument_id or "",
                                                            line.currency)))
            return IncomeOverview(as_of, revision, ordered,
                                  grouped(lambda line: (line.year, line.depot_account_id, line.currency)),
                                  grouped(lambda line: (line.year, None, line.currency)),
                                  grouped(lambda line: (None, line.depot_account_id, line.currency)),
                                  grouped(lambda line: (None, None, line.currency)))
        finally:
            connection.close()

    def get_instrument_report_history(self, instrument_id: str, as_of: date):
        """V10-178: je Depot und Finanzreport-Stichtag der belegte Stand (spätester Report je Tag). Rendite laut Report
        = Gewinn/Verlust ÷ Kaufwert, nur bei gemeinsamer Währung und Kaufwert ≠ 0. Keine Kursquelle, keine Schätzung."""
        from portman_v10.application.contracts import InstrumentReportHistory, InstrumentReportPoint

        connection = self.connect()
        try:
            if connection.execute("SELECT 1 FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Wertpapier nicht gefunden")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            rows = connection.execute(
                "SELECT s.report_id,s.depot_account_id,s.as_of,p.quantity_decimal,p.price_decimal,p.price_currency,p.price_date,"
                "p.market_value_decimal,p.market_value_currency,p.purchase_value_decimal,p.purchase_value_currency,"
                "p.gain_loss_decimal,p.gain_loss_currency FROM depot_report_snapshots s "
                "JOIN depot_report_positions p ON p.report_id=s.report_id "
                "WHERE p.instrument_id=? AND s.as_of<=? AND s.depot_account_id IS NOT NULL "
                "ORDER BY s.depot_account_id,s.as_of,s.report_id", (instrument_id, as_of.isoformat())).fetchall()
            reports: dict[tuple[str, str], dict[str, list]] = {}
            for row in rows:
                reports.setdefault((row["depot_account_id"], row["as_of"]), {}).setdefault(row["report_id"], []).append(row)

            def summed(values, field, currency_field=None):
                if not values or any(value[field] is None for value in values):
                    return None, None
                currencies = {value[currency_field] for value in values} if currency_field else {None}
                if len(currencies) != 1:
                    return None, None
                return sum_decimal_text([value[field] for value in values]), next(iter(currencies))

            points = []
            for (depot, day), by_report in sorted(reports.items()):
                values = by_report[max(by_report)]  # gleicher Stichtag mehrfach: spätester Report wie im Bestand
                quantity, _ = summed(values, "quantity_decimal")
                market, market_currency = summed(values, "market_value_decimal", "market_value_currency")
                purchase, purchase_currency = summed(values, "purchase_value_decimal", "purchase_value_currency")
                gain, gain_currency = summed(values, "gain_loss_decimal", "gain_loss_currency")
                prices = {(value["price_decimal"], value["price_currency"], value["price_date"]) for value in values}
                price, price_currency, price_date = next(iter(prices)) if len(prices) == 1 else (None, None, None)
                known = {value for value in (market_currency, purchase_currency, gain_currency) if value}
                currency = next(iter(known)) if len(known) == 1 else None
                report_return = None
                if (gain is not None and purchase is not None and currency and gain_currency == currency
                        and purchase_currency == currency and RationalAmount.from_decimal(purchase).numerator != 0):
                    report_return = RationalAmount.from_decimal(gain) / RationalAmount.from_decimal(purchase)
                points.append(InstrumentReportPoint(
                    depot, date.fromisoformat(day), ExactValue(quantity) if quantity is not None else None,
                    ExactValue(price) if price is not None else None, price_currency,
                    date.fromisoformat(price_date) if price_date else None,
                    ExactValue(market) if market is not None else None, ExactValue(purchase) if purchase is not None else None,
                    ExactValue(gain) if gain is not None else None, currency, report_return))
            return InstrumentReportHistory(instrument_id, as_of, revision, tuple(points))
        finally:
            connection.close()

    @staticmethod
    def _same_day_export_entry(connection, account_id: str, instrument_id: str, as_of_text: str):
        """Einstand aus genau einem CSV-Export desselben Depots und Stichtags: (Kurs, Währung, Quelle, Stückzahl, Beleg).

        Belegter Einstandskurs hat Vorrang; sonst Einstandswert ÷ Exportstückzahl („berechnet“). Mehrere Exporte mit
        unterschiedlichen Angaben oder fehlende Werte ergeben None (dann gilt der Einstand des gewählten Reports)."""
        rows = connection.execute(
            "SELECT s.document_id,portman_sum_decimal(p.quantity_decimal) quantity_decimal,"
            "CASE WHEN COUNT(p.entry_price_decimal)=COUNT(*) AND COUNT(DISTINCT p.entry_price_decimal)=1 THEN MIN(p.entry_price_decimal) END entry_price_decimal,"
            "CASE WHEN COUNT(p.entry_price_currency)=COUNT(*) AND COUNT(DISTINCT p.entry_price_currency)=1 THEN MIN(p.entry_price_currency) END entry_price_currency,"
            "CASE WHEN COUNT(p.purchase_value_decimal)=COUNT(*) THEN portman_sum_decimal(p.purchase_value_decimal) END purchase_value_decimal,"
            "CASE WHEN COUNT(p.purchase_value_decimal)=COUNT(*) AND COUNT(DISTINCT p.purchase_value_currency)=1 THEN MIN(p.purchase_value_currency) END purchase_value_currency "
            "FROM depot_report_snapshots s JOIN depot_report_positions p ON p.report_id=s.report_id "
            "WHERE s.depot_account_id=? AND s.as_of=? AND p.instrument_id=? AND " + _EXPORT_REPORT_SQL.format(alias="s")
            + " GROUP BY s.report_id,s.document_id", (account_id, as_of_text, instrument_id)).fetchall()
        candidates = set()
        for row in rows:
            quantity = RationalAmount.from_decimal(row["quantity_decimal"])
            if row["entry_price_decimal"] is not None:
                candidates.add((RationalAmount.from_decimal(row["entry_price_decimal"]),
                                row["entry_price_currency"] or row["purchase_value_currency"], "reported", quantity, row["document_id"]))
            elif row["purchase_value_decimal"] is not None and quantity.numerator != 0:
                candidates.add((RationalAmount.from_decimal(row["purchase_value_decimal"]) / quantity,
                                row["purchase_value_currency"], "calculated", quantity, row["document_id"]))
        if len({candidate[:4] for candidate in candidates}) != 1:
            return None
        return min(candidates, key=lambda candidate: candidate[4])

    @classmethod
    def _previous_export_entry(cls, connection, account_id: str, instrument_id: str, report_as_of_text: str,
                               report_quantity: RationalAmount):
        """Einstand aus dem letzten CSV-Export des Depots vor dem Reportstichtag: (Stichtag, Einstandstupel) oder (None, None).

        Nutzerentscheidung 1. Dezember 2026: nur wenn der Export dieselbe Stückzahl wie der Report nennt und zwischen
        Export- und Reportstichtag (Exporttag ausgeschlossen, Reporttag eingeschlossen) keine Stückbuchung liegt."""
        row = connection.execute(
            "SELECT MAX(s.as_of) FROM depot_report_snapshots s WHERE s.depot_account_id=? AND s.as_of<? AND "
            + _EXPORT_REPORT_SQL.format(alias="s"), (account_id, report_as_of_text)).fetchone()
        export_day = row[0] if row else None
        if export_day is None:
            return None, None
        export = cls._same_day_export_entry(connection, account_id, instrument_id, export_day)
        if export is None or export[3] != report_quantity:
            return None, None
        if connection.execute(
                "SELECT 1 FROM positions WHERE account_id=? AND instrument_id=? AND effective_date>? AND effective_date<=? LIMIT 1",
                (account_id, instrument_id, export_day, report_as_of_text)).fetchone():
            return None, None
        return date.fromisoformat(export_day), export

    @staticmethod
    def _with_api_prices(connection, items: list[DepotHolding], as_of: date) -> list[DepotHolding]:
        """Bewertung mit dem letzten abgerufenen API-Schlusskurs (Nutzerentscheidung 8. Dezember 2026); siehe
        ``DepotHolding.api_*``. Ohne gespeicherte API-Kurse bleiben die Positionen unverändert."""
        prices, previous = {}, {}
        # Letzter und vorletzter Kurstag je Wertpapier (je Tag eine Quelle); der vorletzte für die Tagesveränderung.
        for row in connection.execute(
                "SELECT instrument_id,as_of,price_decimal,currency,source,rank FROM (SELECT m.*,ROW_NUMBER() OVER("
                "PARTITION BY instrument_id ORDER BY as_of DESC,fetched_at DESC,source) rank FROM (SELECT * FROM ("
                "SELECT p.*,ROW_NUMBER() OVER(PARTITION BY instrument_id,as_of ORDER BY fetched_at DESC,source) day_rank "
                "FROM market_prices p WHERE source LIKE 'kurs-api:%' AND price_decimal IS NOT NULL AND as_of<=?) "
                "WHERE day_rank=1) m) WHERE rank<=2", (as_of.isoformat(),)):
            (prices if row["rank"] == 1 else previous)[row["instrument_id"]] = row
        if not prices:
            return items
        rates: dict[tuple[str, str], RationalAmount | None] = {}

        def euro_rate(currency: str, day: str) -> RationalAmount | None:
            if (currency, day) not in rates:
                found = connection.execute(
                    "SELECT rate_decimal FROM exchange_rates WHERE base_currency='EUR' AND quote_currency=? AND as_of<=? "
                    "AND as_of>=date(?, '-7 days') ORDER BY as_of DESC, source LIMIT 1", (currency, day, day)).fetchone()
                rates[(currency, day)] = RationalAmount.from_decimal(found[0]) if found else None
            return rates[(currency, day)]

        result = []
        for item in items:
            row = prices.get(item.instrument_id)
            if row is None:
                result.append(item)
                continue
            day = date.fromisoformat(row["as_of"])
            price = RationalAmount.from_decimal(row["price_decimal"])
            changes = {"api_price": price, "api_price_currency": row["currency"], "api_price_date": day,
                       "api_price_source": row["source"]}
            before = previous.get(item.instrument_id)
            if (before is not None and before["currency"] == row["currency"]
                    and (day - date.fromisoformat(before["as_of"])).days <= 7):
                # Tagesveränderung (Performance Map): letzter ÷ vorletzter Schlusskurs − 1, nur bei höchstens 7 Tagen Abstand.
                earlier = RationalAmount.from_decimal(before["price_decimal"])
                if earlier.numerator > 0:
                    changes.update(api_previous_price=earlier, api_previous_price_date=date.fromisoformat(before["as_of"]),
                                   api_day_change_ratio=price / earlier - RationalAmount(1))
            known_days = [value for value in (item.price_date, item.report_as_of, item.last_trade_price_date) if value]
            quantity = item.current_quantity
            if (not known_days or day > max(known_days)) and quantity is not None and quantity.numerator >= 0:
                rate = RationalAmount(1) if row["currency"] == "EUR" else euro_rate(row["currency"], row["as_of"])
                if rate is not None and rate.numerator > 0:
                    value = quantity * price / rate
                    purchase, purchase_source = None, None
                    if (item.purchase_value is not None and item.purchase_value_currency == "EUR"
                            and item.report_quantity is not None and item.report_quantity == quantity):
                        purchase, purchase_source = RationalAmount.from_decimal(item.purchase_value.text), "reported"
                    elif (item.calculated_purchase_value is not None and item.calculated_value_currency == "EUR"
                            and item.report_quantity is not None and item.report_quantity == quantity):
                        purchase, purchase_source = item.calculated_purchase_value, "calculated"
                    elif (item.fifo_cost_status == "known" and item.fifo_cost_basis is not None
                            and item.fifo_cost_currency == "EUR" and item.fifo_cost_basis.numerator > 0):
                        purchase, purchase_source = item.fifo_cost_basis, "calculated"
                    gain = value - purchase if purchase is not None else None
                    changes.update(api_fx_rate=rate if row["currency"] != "EUR" else None, api_market_value=value,
                                   api_purchase_value=purchase, api_purchase_source=purchase_source, api_gain_loss=gain,
                                   api_return_ratio=gain / purchase if gain is not None else None,
                                   api_value_currency="EUR")
            result.append(replace(item, **changes))
        return result

    def get_depot_holdings(self, as_of: date, account_ids: tuple[str, ...] = (), *,
                           include_history: bool = True, include_closed: bool = True,
                           include_costs: bool = True, include_market_data: bool = True,
                           repair_index: bool = True, include_evidence: bool = True) -> DepotHoldings:
        """Liefert den letzten Bankbestand je Depot/Instrument und dessen Fortschreibung aus dem Index.

        include_closed=False lässt Positionen mit bekanntem Bestand 0 am Stichtag weg (vollständig ausgebucht, auch wenn
        der letzte Report sie noch führt); Summen gelten dann nur für die gelieferten Positionen. Unbekannte Bestände
        bleiben enthalten.

        include_history=False lässt den Reportverlauf (report_history) leer; nur für interne Aufrufer, die ihn nicht
        lesen (Performance-Brücke), weil die Verlaufsabfrage über alle Reportpositionen den Großteil der Zeit kostet.

        include_costs=False lässt FIFO-Einstand, berechnete Wertentwicklung und Belegeinstand leer (unbekannt); nur für
        interne Aufrufer, die allein Stück, Report und Kurs lesen (Monatsrendite), weil die FIFO-Rechnung je Position
        den Großteil der übrigen Zeit kostet. include_evidence=False lässt Reportbelegevidenz aus, wenn sie nicht
        angezeigt oder ausgewertet wird. repair_index=False ist nur nach einer vorherigen Indexprüfung zulässig."""
        if repair_index:
            self.repair_stale_balance_index()
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if connection.execute("SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (revision,)).fetchone():
                raise ApplicationError(ErrorCode.STALE_REVISION, "Bestandsindex ist veraltet und muss neu aufgebaut werden")
            params = [as_of.isoformat()]
            account_filter = ""
            if account_ids:
                account_filter = " AND s.depot_account_id IN (" + ",".join("?" for _ in account_ids) + ")"
                params.extend(account_ids)
            # Letzter Report je Depot/Wertpapier einmal per Fensterfunktion statt je Positionszeile per Unterabfrage
            # (29.11.2026, Stichtagsblättern); Reihenfolge unverändert: Stichtag, Tagesend-Report vor CSV-Export, report_id.
            report_rows = connection.execute(
                "WITH candidates AS (SELECT DISTINCT s2.report_id,s2.depot_account_id,p2.instrument_id,s2.as_of,"
                + _EXPORT_REPORT_SQL.format(alias="s2") + " is_export FROM depot_report_snapshots s2 "
                "JOIN depot_report_positions p2 ON p2.report_id=s2.report_id WHERE s2.as_of<=?"
                + account_filter.replace("s.depot_account_id", "s2.depot_account_id") + "), "
                "latest AS (SELECT report_id,depot_account_id,instrument_id FROM (SELECT report_id,depot_account_id,instrument_id,"
                "ROW_NUMBER() OVER (PARTITION BY depot_account_id,instrument_id ORDER BY as_of DESC,is_export,report_id DESC) rank "
                "FROM candidates) WHERE rank=1) "
                "SELECT s.report_id,s.depot_account_id,s.as_of,s.document_id,p.instrument_id,portman_sum_decimal(p.quantity_decimal) quantity_decimal, "
                "CASE WHEN COUNT(p.market_value_decimal)=COUNT(*) THEN portman_sum_decimal(p.market_value_decimal) END market_value_decimal, "
                "CASE WHEN COUNT(p.market_value_decimal)=COUNT(*) AND COUNT(DISTINCT p.market_value_currency)=1 THEN MIN(p.market_value_currency) END market_value_currency, "
                "CASE WHEN COUNT(p.purchase_value_decimal)=COUNT(*) THEN portman_sum_decimal(p.purchase_value_decimal) END purchase_value_decimal, "
                "CASE WHEN COUNT(p.purchase_value_decimal)=COUNT(*) AND COUNT(DISTINCT p.purchase_value_currency)=1 THEN MIN(p.purchase_value_currency) END purchase_value_currency, "
                "CASE WHEN COUNT(p.gain_loss_decimal)=COUNT(*) THEN portman_sum_decimal(p.gain_loss_decimal) END gain_loss_decimal, "
                "CASE WHEN COUNT(p.gain_loss_decimal)=COUNT(*) AND COUNT(DISTINCT p.gain_loss_currency)=1 THEN MIN(p.gain_loss_currency) END gain_loss_currency, "
                "CASE WHEN COUNT(p.accrued_interest_decimal)=COUNT(*) THEN portman_sum_decimal(p.accrued_interest_decimal) END accrued_interest_decimal, "
                "CASE WHEN COUNT(p.accrued_interest_decimal)=COUNT(*) AND COUNT(DISTINCT p.accrued_interest_currency)=1 THEN MIN(p.accrued_interest_currency) END accrued_interest_currency, "
                "CASE WHEN COUNT(p.price_decimal)=COUNT(*) AND COUNT(DISTINCT p.price_decimal)=1 THEN MIN(p.price_decimal) END price_decimal, "
                "CASE WHEN COUNT(p.price_date)=COUNT(*) AND COUNT(DISTINCT p.price_date)=1 THEN MIN(p.price_date) END price_date, "
                "CASE WHEN COUNT(p.price_currency)=COUNT(*) AND COUNT(DISTINCT p.price_currency)=1 THEN MIN(p.price_currency) END price_currency, "
                "CASE WHEN COUNT(p.custody_type)=COUNT(*) AND COUNT(DISTINCT p.custody_type)=1 THEN MIN(p.custody_type) END custody_type, "
                "CASE WHEN COUNT(p.entry_price_decimal)=COUNT(*) AND COUNT(DISTINCT p.entry_price_decimal)=1 THEN MIN(p.entry_price_decimal) END entry_price_decimal, "
                "CASE WHEN COUNT(p.entry_price_currency)=COUNT(*) AND COUNT(DISTINCT p.entry_price_currency)=1 THEN MIN(p.entry_price_currency) END entry_price_currency, "
                "CASE WHEN COUNT(p.security_wkn)=COUNT(*) AND COUNT(DISTINCT p.security_wkn)=1 THEN MIN(p.security_wkn) END security_wkn, "
                # Widerspruch nur unter Reports derselben Art wie der gewählte (Tagesende vor CSV-Export).
                "(SELECT COUNT(DISTINCT report_total.quantity_decimal) FROM (SELECT portman_sum_decimal(p3.quantity_decimal) quantity_decimal "
                "FROM depot_report_snapshots s3 JOIN depot_report_positions p3 ON p3.report_id=s3.report_id "
                "WHERE s3.depot_account_id=s.depot_account_id AND s3.as_of=s.as_of AND p3.instrument_id=p.instrument_id "
                "AND " + _EXPORT_REPORT_SQL.format(alias="s3") + "=" + _EXPORT_REPORT_SQL.format(alias="s")
                + " GROUP BY s3.report_id) report_total) report_variants, "
                + _EXPORT_REPORT_SQL.format(alias="s") + " is_export "
                "FROM latest JOIN depot_report_snapshots s ON s.report_id=latest.report_id "
                "JOIN depot_report_positions p ON p.report_id=s.report_id AND p.instrument_id=latest.instrument_id "
                "GROUP BY s.report_id,s.depot_account_id,s.as_of,s.document_id,p.instrument_id ORDER BY s.depot_account_id,p.instrument_id",
                (as_of.isoformat(), *(account_ids or ())),
            ).fetchall()
            items = []
            keys = {(row["depot_account_id"], row["instrument_id"]): row for row in report_rows}
            # V10-182: Letzter belegt vollständiger Report je Depot. Fehlt eine Position darin, ist ihr Bestand laut Bank
            # ab diesem Stichtag 0 – ältere Reportwerte werden nicht fortgeschrieben.
            complete_params = [as_of.isoformat()]
            complete_filter = ""
            if account_ids:
                complete_filter = " AND depot_account_id IN (" + ",".join("?" for _ in account_ids) + ")"
                complete_params.extend(account_ids)
            latest_complete = {}
            for row in connection.execute(
                    "SELECT depot_account_id,as_of,document_id FROM depot_report_snapshots WHERE complete=1 AND as_of<=?"
                    + complete_filter + " ORDER BY depot_account_id,as_of,report_id", complete_params):
                latest_complete[row["depot_account_id"]] = (date.fromisoformat(row["as_of"]), row["document_id"])
            series_params = [as_of.isoformat()]
            series_filter = ""
            if account_ids:
                series_filter = " AND series.account_id IN (" + ",".join("?" for _ in account_ids) + ")"
                series_params.extend(account_ids)
            series = connection.execute(
                "SELECT series.account_id,series.instrument_id,current.* FROM balance_index_series series "
                "JOIN balance_index current ON current.account_id=series.account_id AND current.asset_key=series.asset_key "
                "AND current.as_of=(SELECT MAX(point.as_of) FROM balance_index point WHERE point.account_id=series.account_id AND point.asset_key=series.asset_key AND point.as_of<=?) "
                "WHERE series.instrument_id IS NOT NULL" + series_filter,
                series_params,
            ).fetchall()
            for row in series:
                keys.setdefault((row["account_id"], row["instrument_id"]), None)
            # Erwarteter Bestand je Report und Wertpapier (Migration 0055); einmal laden statt je Zeile abfragen.
            # include_market_data=False (interner Schalter der Monatsrendite, 9. Dezember 2026): ohne Report-Erwartungswerte
            # und ohne Kurs-API-Felder; die Brücke liest beides nicht.
            reconciliations = {(row[0], row[1]): row[2] for row in connection.execute(
                "SELECT report_id,instrument_id,expected_quantity_decimal FROM depot_report_reconciliations")} \
                if include_market_data else {}
            for (account_id, instrument_id), report in sorted(keys.items()):
                fifo_cost_basis, fifo_cost_currency, fifo_cost_status, fifo_fees, fifo_fee_currency = (
                    self._fifo_cost_basis(connection, account_id, instrument_id, as_of) if include_costs
                    else (None, None, "unknown", None, None))
                current_row = connection.execute(
                    "SELECT * FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? ORDER BY as_of DESC LIMIT 1",
                    (account_id, f"INSTRUMENT:{instrument_id}", as_of.isoformat()),
                ).fetchone()
                current_index = self._index_quantity(current_row)
                fifo_entry = self._fifo_entry_price(fifo_cost_basis, fifo_cost_currency, fifo_cost_status, current_index)
                if report is None:
                    status = "bookings_only" if current_index is not None else "unknown"
                    last_trade = self._last_trade_price(connection, account_id, instrument_id, as_of)
                    valued = calculated = None
                    if last_trade is not None and current_index is not None and current_index.numerator >= 0:
                        # Nutzerauftrag 8. Dezember 2026: Kurswert aus dem letzten Abrechnungskurs; Wertentwicklung gegen
                        # den FIFO-Einstand des aktuellen Bestands (ohne Gebühren), nur bei gleicher Währung.
                        valued = current_index * last_trade[0]
                        if (fifo_cost_status == "known" and fifo_cost_basis is not None and fifo_cost_basis.numerator > 0
                                and fifo_cost_currency == last_trade[1]):
                            gain = valued - fifo_cost_basis
                            calculated = (fifo_cost_basis, gain, gain / fifo_cost_basis, last_trade[1])
                    items.append(DepotHolding(account_id, instrument_id, as_of, None, None, current_index, status,
                                              entry_price=fifo_entry[0] if fifo_entry else None,
                                              entry_price_currency=fifo_entry[1] if fifo_entry else None,
                                              entry_price_source="calculated" if fifo_entry else None,
                                              fifo_cost_basis=fifo_cost_basis, fifo_cost_currency=fifo_cost_currency,
                                              fifo_cost_status=fifo_cost_status, fifo_fees=fifo_fees,
                                              fifo_fee_currency=fifo_fee_currency,
                                              calculated_purchase_value=calculated[0] if calculated else None,
                                              calculated_gain_loss=calculated[1] if calculated else None,
                                              calculated_return_ratio=calculated[2] if calculated else None,
                                              calculated_value_currency=calculated[3] if calculated else None,
                                              last_trade_price=last_trade[0] if last_trade else None,
                                              last_trade_price_currency=last_trade[1] if last_trade else None,
                                              last_trade_price_date=last_trade[2] if last_trade else None,
                                              last_trade_event_id=last_trade[3] if last_trade else None,
                                              calculated_market_value=valued))
                    continue
                report_day = date.fromisoformat(report["as_of"])
                closing = latest_complete.get(account_id)
                if closing is not None and closing[0] > report_day:
                    # V10-182: im neueren vollständigen Report nicht mehr enthalten → laut Bank 0 Stück, 0 Wert.
                    if current_index is not None and current_index.numerator == 0:
                        continue
                    closed_day, closed_document = closing
                    zero = ExactValue("0")
                    items.append(DepotHolding(
                        account_id, instrument_id, as_of, closed_day, RationalAmount(0),
                        RationalAmount(0) if closed_day == as_of else current_index,
                        "reported" if closed_day == as_of else ("calculated" if current_index is not None else "unknown"),
                        closed_document,
                        market_value=zero if report["market_value_currency"] else None,
                        market_value_currency=report["market_value_currency"],
                        purchase_value=zero if report["purchase_value_currency"] else None,
                        purchase_value_currency=report["purchase_value_currency"],
                        gain_loss=zero if report["gain_loss_currency"] else None,
                        gain_loss_currency=report["gain_loss_currency"],
                        fifo_cost_basis=fifo_cost_basis, fifo_cost_currency=fifo_cost_currency,
                        fifo_cost_status=fifo_cost_status, fifo_fees=fifo_fees, fifo_fee_currency=fifo_fee_currency))
                    continue
                report_quantity = RationalAmount.from_decimal(report["quantity_decimal"])
                expected_text = reconciliations.get((report["report_id"], instrument_id))
                report_conflict = report["report_variants"] > 1
                calculated = None
                if (include_costs and not report_conflict and report["gain_loss_decimal"] is None
                        and report["purchase_value_decimal"] is None):
                    calculated = self._calculated_performance(
                        connection, account_id, instrument_id, report_day, report_quantity,
                        report["market_value_decimal"], report["market_value_currency"])
                expected_from_previous = (RationalAmount.from_decimal(expected_text)
                                          if not report_conflict and expected_text is not None else None)
                difference = report_quantity - expected_from_previous if expected_from_previous is not None else None
                purchase_value = ExactValue(report["purchase_value_decimal"]) if report["purchase_value_decimal"] is not None else None
                reported_entry_price = (RationalAmount.from_decimal(report["entry_price_decimal"])
                                        if not report_conflict and report["entry_price_decimal"] is not None else None)
                entry_price = (reported_entry_price if reported_entry_price is not None else
                               RationalAmount.from_decimal(purchase_value.text) / report_quantity
                               if not report_conflict and purchase_value is not None and report_quantity.numerator != 0 else None)
                entry_source = "reported" if reported_entry_price is not None else "calculated" if entry_price is not None else None
                entry_currency = (report["entry_price_currency"] or report["purchase_value_currency"]) if entry_price is not None else None
                entry_basis_quantity = entry_document_id = None
                if include_costs and not report_conflict and not report["is_export"]:
                    # Nutzerentscheidung 28. November 2026: Einstand aus dem CSV-Export desselben Stichtags, bezogen auf
                    # dessen eigene Stückzahl (der Export kann vor den Bewegungen des Tages gezogen sein).
                    export = self._same_day_export_entry(connection, account_id, instrument_id, report["as_of"])
                    if export is not None:
                        entry_price, entry_currency, entry_source, entry_basis_quantity, entry_document_id = export
                entry_basis_date = None
                if include_costs and not report_conflict and not report["is_export"] and entry_price is None:
                    export_day, export = self._previous_export_entry(connection, account_id, instrument_id, report["as_of"],
                                                                     report_quantity)
                    if export is not None:
                        entry_price, entry_currency, entry_source, entry_basis_quantity, entry_document_id = export
                        entry_basis_date = export_day
                document_entry_price = document_entry_currency = entry_difference = None
                if include_costs and entry_source == "reported" and entry_price is not None and entry_currency:
                    # Bezugsstand des Bank-Einstands: Reportstichtag; ein CSV-Export vor den Tagesbewegungen bezieht
                    # sich auf den Stand am Vortag.
                    basis_quantity = entry_basis_quantity if entry_basis_quantity is not None else report_quantity
                    basis_day = (report_day if entry_basis_quantity is None or entry_basis_quantity == report_quantity
                                 else report_day - timedelta(days=1))
                    reuse = (fifo_cost_basis, fifo_cost_currency, fifo_cost_status) if basis_day == as_of else None
                    document_entry_price, document_entry_currency = self._document_entry_price(
                        connection, account_id, instrument_id, basis_day, basis_quantity, reuse)
                    if document_entry_price is not None and document_entry_currency == entry_currency:
                        entry_difference = entry_price - document_entry_price
                if include_evidence:
                    evidence_rows = connection.execute(
                            "SELECT financial_evidence_json,financial_evidence_ids_json FROM depot_report_positions WHERE report_id=? AND instrument_id=?",
                            (report["report_id"], instrument_id),
                        ).fetchall()
                    financial_evidence = tuple(FieldEvidence(
                        entry["field_name"], tuple(PreviewEvidence(**raw_evidence) for raw_evidence in entry.get("evidence", ()))
                    ) for evidence_row in evidence_rows for entry in json.loads(evidence_row["financial_evidence_json"]))
                    financial_evidence_ids = tuple(dict.fromkeys((
                        *(evidence_id for evidence_row in evidence_rows
                          for evidence_id in json.loads(evidence_row["financial_evidence_ids_json"])),
                        *(evidence.evidence_id for field_evidence in financial_evidence
                          for evidence in field_evidence.evidence),
                    )))
                else:
                    financial_evidence = financial_evidence_ids = ()
                if report_conflict:
                    report_quantity = projected = None
                    status = "conflict"
                elif report_day == as_of and current_index is not None and current_index != report_quantity:
                    # CSV-Export vor den Bewegungen des Stichtags: der Bestand am Tagesende enthält sie (Index).
                    # 4.81: ebenso am Stichtag gehandelte, erst danach im Depot gebuchte Stücke (nicht im Report).
                    projected, status = current_index, "calculated"
                elif report_day == as_of:
                    projected, status = report_quantity, "reported"
                else:
                    projected = current_index
                    status = "calculated" if projected is not None else "unknown"
                if entry_price is None and not report_conflict and projected is not None:
                    # Nutzerauftrag 7. Dezember 2026: Report ohne Kaufwert/Einstand (z. B. FNZ) → Kaufkurs aus dem
                    # FIFO-Einstand der gebuchten Tranchen je Stück des aktuellen Bestands, als „berechnet“.
                    fifo_entry = self._fifo_entry_price(fifo_cost_basis, fifo_cost_currency, fifo_cost_status, projected)
                    if fifo_entry is not None:
                        entry_price, entry_currency, entry_source = (*fifo_entry, "calculated")
                items.append(DepotHolding(account_id, instrument_id, as_of, report_day, report_quantity, projected,
                                          status, report["document_id"], expected_from_previous, difference,
                                          market_value=ExactValue(report["market_value_decimal"]) if report["market_value_decimal"] is not None else None,
                                          market_value_currency=report["market_value_currency"],
                                          purchase_value=purchase_value,
                                          purchase_value_currency=report["purchase_value_currency"],
                                          gain_loss=ExactValue(report["gain_loss_decimal"]) if report["gain_loss_decimal"] is not None else None,
                                          gain_loss_currency=report["gain_loss_currency"],
                                          accrued_interest=ExactValue(report["accrued_interest_decimal"]) if report["accrued_interest_decimal"] is not None else None,
                                          accrued_interest_currency=report["accrued_interest_currency"],
                                          financial_evidence_ids=financial_evidence_ids,
                                          financial_evidence=financial_evidence,
                                          price=ExactValue(report["price_decimal"]) if report["price_decimal"] is not None else None,
                                          price_currency=report["price_currency"],
                                          price_date=date.fromisoformat(report["price_date"]) if report["price_date"] else None,
                                          custody_type=report["custody_type"],
                                          entry_price=entry_price,
                                          entry_price_currency=entry_currency,
                                          entry_price_source=entry_source,
                                          security_wkn=report["security_wkn"],
                                          fifo_cost_basis=fifo_cost_basis, fifo_cost_currency=fifo_cost_currency,
                                          fifo_cost_status=fifo_cost_status, fifo_fees=fifo_fees,
                                          fifo_fee_currency=fifo_fee_currency,
                                          entry_basis_quantity=entry_basis_quantity, entry_document_id=entry_document_id,
                                          entry_basis_date=entry_basis_date,
                                          document_entry_price=document_entry_price,
                                          document_entry_price_currency=document_entry_currency,
                                          entry_price_difference=entry_difference,
                                          calculated_purchase_value=calculated[0] if calculated else None,
                                          calculated_gain_loss=calculated[1] if calculated else None,
                                          calculated_return_ratio=calculated[2] if calculated else None,
                                          calculated_value_currency=calculated[3] if calculated else None))
            if include_market_data:
                items = self._with_api_prices(connection, items, as_of)
            if not include_closed:
                # Prüfbefund B4 (30. November 2026): Regel im Kern, damit Positionen und Summen zusammenpassen.
                items = [item for item in items if item.current_quantity is None or item.current_quantity != RationalAmount(0)]
            if not include_history:
                holdings = tuple(items)
                return DepotHoldings(as_of, revision, holdings, (), **holdings_totals(holdings))
            history_params = [as_of.isoformat()]
            history_filter = ""
            if account_ids:
                history_filter = " AND s.depot_account_id IN (" + ",".join("?" for _ in account_ids) + ")"
                history_params.extend(account_ids)
            history_rows = connection.execute(
                "SELECT s.report_id,s.depot_account_id,s.as_of,s.document_id,p.instrument_id,portman_sum_decimal(p.quantity_decimal) quantity_decimal, "
                "(SELECT COUNT(DISTINCT report_total.quantity_decimal) FROM (SELECT portman_sum_decimal(p3.quantity_decimal) quantity_decimal "
                "FROM depot_report_snapshots s3 JOIN depot_report_positions p3 ON p3.report_id=s3.report_id "
                "WHERE s3.depot_account_id=s.depot_account_id AND s3.as_of=s.as_of AND p3.instrument_id=p.instrument_id GROUP BY s3.report_id) report_total) report_variants "
                "FROM depot_report_snapshots s JOIN depot_report_positions p ON p.report_id=s.report_id "
                "WHERE s.as_of<=?" + history_filter + " GROUP BY s.report_id,s.depot_account_id,s.as_of,s.document_id,p.instrument_id "
                "ORDER BY s.as_of,s.depot_account_id,p.instrument_id,s.report_id",
                history_params,
            ).fetchall()
            # Stückpositionen je Depot und Wertpapier (Buchungstag aufsteigend) für „Buchungen seit Vorreport“.
            booking_params: list = []
            booking_filter = ""
            if account_ids:
                booking_filter = " AND account_id IN (" + ",".join("?" for _ in account_ids) + ")"
                booking_params.extend(account_ids)
            bookings: dict[tuple[str, str], tuple[list[str], list[tuple]]] = {}
            for row in connection.execute(
                    "SELECT p.account_id,p.instrument_id,p.effective_date,p.event_id,p.quantity_decimal,e.kind FROM positions p "
                    "JOIN events e ON e.event_id=p.event_id WHERE p.instrument_id IS NOT NULL"
                    + booking_filter.replace("account_id", "p.account_id") + " ORDER BY p.effective_date,p.position_id",
                    booking_params):
                days, values = bookings.setdefault((row["account_id"], row["instrument_id"]), ([], []))
                days.append(row["effective_date"])
                values.append((row["event_id"], row["quantity_decimal"], row["effective_date"], row["kind"]))
            report_history = []
            # Vorreport: letzter frühere Stichtag je Depot/Wertpapier; mehrere abweichende Reports an einem Tag → keiner.
            day_state: dict[tuple[str, str], tuple[str, RationalAmount | None]] = {}
            previous: dict[tuple[str, str], tuple[str, RationalAmount | None]] = {}
            for row in history_rows:
                key = row["depot_account_id"], row["instrument_id"]
                reported = RationalAmount.from_decimal(row["quantity_decimal"])
                expected_text = reconciliations.get((row["report_id"], row["instrument_id"]))
                expected = (RationalAmount.from_decimal(expected_text)
                            if row["report_variants"] == 1 and expected_text is not None else None)
                current = day_state.get(key)
                if current is not None and current[0] != row["as_of"]:
                    previous[key] = current
                day_state[key] = (row["as_of"], reported if row["report_variants"] == 1 else None)
                prior = previous.get(key)
                prior_day = prior_quantity = booked = None
                count = 0
                window_bookings: tuple = ()
                if prior is not None and prior[1] is not None:
                    prior_day, prior_quantity = prior
                    days, values = bookings.get(key, ([], []))
                    window = values[bisect_right(days, prior_day):bisect_right(days, row["as_of"])]
                    count = len({value[0] for value in window})
                    window_bookings = tuple(DepotReportBooking(
                        event_id, date.fromisoformat(day), kind,
                        RationalAmount.from_decimal(quantity) if quantity is not None else None)
                        for event_id, quantity, day, kind in window)
                    if all(item.quantity is not None for item in window_bookings):
                        booked = sum((item.quantity for item in window_bookings), RationalAmount(0))
                report_history.append(DepotReportReconciliation(
                    row["report_id"], key[0], key[1], date.fromisoformat(row["as_of"]), reported,
                    expected, reported - expected if expected is not None else None, row["document_id"],
                    date.fromisoformat(prior_day) if prior_day else None, prior_quantity, booked, count, window_bookings,
                ))
            holdings = tuple(items)
            return DepotHoldings(as_of, revision, holdings, tuple(report_history), **holdings_totals(holdings))
        finally:
            connection.close()

    def get_overview(self, as_of: date, account_ids: tuple[str, ...] = (), *, include_zero: bool = True) -> Overview:
        """Liest je Konto und Anlage die letzte gültige Indexzeile am oder vor dem Stichtag."""
        self.repair_stale_balance_index()
        connection = self.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            stale = connection.execute("SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (revision,)).fetchone()
            if stale:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Bestandsindex ist veraltet und muss neu aufgebaut werden")
            lines = self._overview_lines(connection, as_of, account_ids)
            zero_lines = tuple(line for line in lines if line.value is not None and compare_decimal_text(line.value.text, "0") == 0)
            if not include_zero:
                lines = tuple(line for line in lines if line not in zero_lines)
            return Overview(as_of, revision, lines, 0 if include_zero else len(zero_lines))
        finally:
            connection.close()

    @staticmethod
    def _overview_lines(connection, as_of: date, account_ids: tuple[str, ...] = ()) -> tuple[BalanceLine, ...]:
        """Je Konto und Anlage die letzte Indexzeile am oder vor dem Stichtag, in der übergebenen Verbindung."""
        params = [as_of.isoformat()]
        account_filter = ""
        if account_ids:
            account_filter = " AND series.account_id IN (" + ",".join("?" for _ in account_ids) + ")"
            params.extend(account_ids)
        rows = connection.execute(
            "SELECT current.* FROM balance_index_series series CROSS JOIN balance_index current "
            "WHERE current.account_id=series.account_id AND current.asset_key=series.asset_key AND current.as_of=("
            "SELECT point.as_of FROM balance_index point WHERE point.account_id=series.account_id "
            "AND point.asset_key=series.asset_key AND point.as_of<=? ORDER BY point.as_of DESC LIMIT 1) "
            + account_filter + " ORDER BY current.account_id,current.asset_key", params).fetchall()
        return tuple(BalanceLine(
            row["account_id"], ExactValue(row["value_decimal"]) if row["value_decimal"] is not None else None,
            row["currency"], row["instrument_id"], row["completeness"] if row["value_decimal"] is not None else "unknown",
        ) for row in rows)

    def list_balance_history(self, account_ids: tuple[str, ...] = (), instrument_id: str | None = None,
                             currency: str | None = None, date_from: date | None = None,
                             date_to: date | None = None, cursor: str | None = None,
                             limit: int = 100) -> BalanceHistoryPage:
        """Liest ausschließlich gespeicherte Änderungstage des Bestandsindex."""
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        if instrument_id and currency:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "instrument_id und currency können nicht gemeinsam gesetzt werden")
        if date_from and date_to and date_from > date_to:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "date_from darf date_to nicht überschreiten")
        self.repair_stale_balance_index()
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if connection.execute("SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (revision,)).fetchone():
                raise ApplicationError(ErrorCode.STALE_REVISION, "Bestandsindex ist veraltet und muss neu aufgebaut werden")
            offset = 0
            if cursor:
                try:
                    cursor_revision, raw_offset = cursor.split(":", 1)
                    if int(cursor_revision) != revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Bestandsverlauf wurde geändert; Liste neu starten")
                    offset = int(raw_offset)
                    if offset < 0:
                        raise ValueError("negativer Verlaufscursor")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Verlaufscursor ungültig") from error
            clauses = ["1=1"]
            params = []
            if account_ids:
                clauses.append("account_id IN (" + ",".join("?" for _ in account_ids) + ")")
                params.extend(tuple(sorted(set(account_ids))))
            if instrument_id:
                clauses.append("instrument_id=?")
                params.append(instrument_id)
            if currency:
                clauses.append("currency=?")
                params.append(currency)
            if date_from:
                clauses.append("as_of>=?")
                params.append(date_from.isoformat())
            if date_to:
                clauses.append("as_of<=?")
                params.append(date_to.isoformat())
            rows = connection.execute(
                "SELECT account_id,as_of,value_decimal,value_rational,currency,instrument_id,completeness "
                "FROM balance_index WHERE " + " AND ".join(clauses) +
                " ORDER BY as_of,account_id,asset_key LIMIT ? OFFSET ?",
                (*params, limit + 1, offset),
            ).fetchall()
            more = len(rows) > limit
            selected = rows[:limit]
            causes = self._balance_history_causes(connection, selected)
            items = tuple(BalanceHistoryPoint(
                row["account_id"], date.fromisoformat(row["as_of"]),
                ExactValue(row["value_decimal"]) if row["value_decimal"] is not None else None,
                RationalAmount.from_storage_text(row["value_rational"]) if row["value_rational"] is not None else None,
                row["currency"], row["instrument_id"], row["completeness"],
                *causes[(row["account_id"], row["instrument_id"], row["currency"], row["as_of"])],
            ) for row in selected)
            next_cursor = f"{revision}:{offset + limit}" if more else None
            connection.commit()
            return BalanceHistoryPage(items, next_cursor, revision)
        finally:
            connection.close()

    @staticmethod
    def _balance_history_causes(connection, rows) -> dict:
        """Nutzerauftrag 8. Dezember 2026: Ursache je Änderungstag einer Verlaufsseite – Vorgangsarten, Eröffnungsbestand,
        Depotreport und für Stückreihen die Grundlage (Report / berechnet nach Report / nur Stückbewegungen). Gleiche
        Quellen wie der Indexaufbau (``_refresh_balance_index_assets``); je Reihe eine Abfrage, nur die Tage der Seite."""
        series: dict[tuple, list[str]] = {}
        for row in rows:
            series.setdefault((row["account_id"], row["instrument_id"], row["currency"]), []).append(row["as_of"])
        result = {}
        for (account_id, instrument_id, currency), days in series.items():
            marks = ",".join("?" for _ in days)
            asset = "p.instrument_id=?" if instrument_id else "p.currency=? AND p.instrument_id IS NULL"
            kinds: dict[str, list[str]] = {}
            openings: set[str] = set()
            for item in connection.execute(
                    f"SELECT p.effective_date,e.kind,o.event_id IS NOT NULL is_opening FROM positions p "
                    f"JOIN events e ON e.event_id=p.event_id LEFT JOIN opening_entries o ON o.position_id=p.position_id "
                    f"WHERE p.account_id=? AND {asset} AND p.effective_date IN ({marks}) "
                    f"ORDER BY p.effective_date,e.booking_date,p.position_id",
                    (account_id, instrument_id or currency, *days)):
                if item["is_opening"]:
                    openings.add(item["effective_date"])
                elif item["kind"] not in kinds.setdefault(item["effective_date"], []):
                    kinds[item["effective_date"]].append(item["kind"])
            reports = sorted({item[0] for item in connection.execute(
                "SELECT DISTINCT s.as_of FROM depot_report_snapshots s JOIN depot_report_positions r ON r.report_id=s.report_id "
                "WHERE s.depot_account_id=? AND r.instrument_id=? AND s.as_of<=?", (account_id, instrument_id, max(days)))}
                if instrument_id else ())
            for day in days:
                report = day in reports
                basis = None
                if instrument_id:
                    basis = "report" if report else "calculated" if reports and reports[0] < day else "movements"
                result[(account_id, instrument_id, currency, day)] = (tuple(kinds.get(day, ())), day in openings, report, basis)
        return result

    @staticmethod
    def _is_canonical_decimal(value: object) -> int:
        if not isinstance(value, str):
            return 0
        try:
            return int(canonical_decimal(value) == value)
        except ValueError:
            return 0

    @staticmethod
    def _is_canonical_rational(value: object) -> int:
        if not isinstance(value, str):
            return 0
        try:
            RationalAmount.from_storage_text(value)
            return 1
        except (ValueError, ZeroDivisionError):
            return 0

    @classmethod
    def _is_positive_decimal(cls, value: object) -> int:
        if not cls._is_canonical_decimal(value):
            return 0
        from portman_v10.domain.values import compare_decimal_text
        return int(compare_decimal_text(value, "0") > 0)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def migrate(self) -> tuple[str, ...]:
        if sqlite3.sqlite_version_info < (3, 37, 0):
            raise RuntimeError("V10-Schema benötigt SQLite 3.37.0 oder neuer (STRICT-Tabellen)")
        migrations = sorted(self.migrations_dir.glob("[0-9][0-9][0-9][0-9]_*.sql"))
        if not migrations:
            raise RuntimeError("Keine SQLite-Migrationen gefunden")
        applied_now: list[str] = []
        with self.transaction() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, checksum TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP) STRICT"
            )
            applied = {row["version"]: (row["name"], row["checksum"]) for row in connection.execute("SELECT version, name, checksum FROM schema_migrations")}
            for expected, path in enumerate(migrations, start=1):
                version = int(path.name[:4])
                if version != expected:
                    raise RuntimeError(f"Migrationslücke vor {path.name}")
                raw_sql = path.read_bytes()
                checksum = sha256(raw_sql).hexdigest()
                if version in applied:
                    if applied[version] != (path.name, checksum):
                        raise RuntimeError(f"Versionsnummer {version} ist bereits anders belegt")
                    continue
                sql = raw_sql.decode("utf-8")
                statement = ""
                for line in sql.splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        if statement.strip():
                            connection.execute(statement)
                        statement = ""
                if statement.strip():
                    raise RuntimeError(f"Unvollständiges SQL-Statement in {path.name}")
                connection.execute("INSERT INTO schema_migrations(version, name, checksum) VALUES (?, ?, ?)", (version, path.name, checksum))
                applied_now.append(path.name)
            if "0037_instrument_attribution_open_depot.sql" in applied_now:
                self._backfill_instrument_attributions(connection)
            if "0039_release_document_assignments.sql" in applied_now:
                self._backfill_complement_assignments(connection)
            if "0042_report_opening_balances.sql" in applied_now:
                self._backfill_report_openings(connection)
            if "0063_report_opening_undated.sql" in applied_now:
                self._backfill_report_openings(connection, replace=True)
            repaired_quantity_dates = ("0061_complement_quantity_report_booking_date.sql" in applied_now
                                       and self._backfill_complement_quantity_dates(connection))
            if ("0021_depot_report_index.sql" in applied_now
                    or "0055_depot_report_reconciliation_per_instrument.sql" in applied_now
                    or repaired_quantity_dates):
                # 0055: erwarteter Bestand je Report und Wertpapier wird beim Neuaufbau neu geschrieben.
                revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
                self._rebuild_balance_index(connection, revision)
            elif connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='balance_index'").fetchone():
                # Selbstheilung beim Start: Ein Index auf alter Datenrevision sperrt sonst Übersicht,
                # Depotstände und Finanzreport-Vorschau mit STALE_REVISION.
                revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
                if connection.execute("SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (revision,)).fetchone():
                    self._rebuild_balance_index(connection, revision)
        return tuple(applied_now)

    @staticmethod
    def _decimal(value: ExactValue | None) -> str | None:
        if value is None:
            return None
        canonical = canonical_decimal(value.text)
        if canonical != value.text:
            raise ValueError("Zahlen müssen gemäß V10-05 kanonisch als Dezimaltext vorliegen")
        return canonical

    @staticmethod
    def _date(value: date | None) -> str | None:
        return value.isoformat() if value is not None else None

    @staticmethod
    def _bump_metadata_revision(connection: sqlite3.Connection, *, refresh_index_revision: bool = True) -> int:
        connection.execute("UPDATE app_state SET data_revision = data_revision + 1 WHERE singleton = 1")
        revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton = 1").fetchone()[0]
        if refresh_index_revision:
            connection.execute("UPDATE balance_index SET data_revision = ?", (revision,))
        return revision

    @staticmethod
    def _account_identifiers(connection: sqlite3.Connection, account_id: str) -> tuple[AccountIdentifier, ...]:
        return tuple(AccountIdentifier(row["identifier_type"], row["context"], row["value"]) for row in connection.execute(
            "SELECT identifier_type, context, value FROM account_identifiers WHERE account_id = ? ORDER BY identifier_type, context, value", (account_id,)
        ))

    @classmethod
    def _account_from_row(cls, connection: sqlite3.Connection, row: sqlite3.Row) -> Account:
        extension = connection.execute("SELECT subtype FROM account_subtype_extensions WHERE account_id=?", (row["account_id"],)).fetchone()
        subtype = extension["subtype"] if extension is not None else row["subtype"]
        return Account(row["account_id"], row["name"], row["kind"], subtype, row["institution"], row["currency"],
                       row["reference_account_id"], bool(row["active"]), row["revision"],
                       cls._account_identifiers(connection, row["account_id"]),
                       bool(row["include_in_total"]) if "include_in_total" in row.keys() else True)

    @staticmethod
    def _instrument_identifiers(connection: sqlite3.Connection, instrument_id: str) -> tuple[InstrumentIdentifier, ...]:
        return tuple(InstrumentIdentifier(row["provider"], row["identifier_type"], row["context"], row["value"]) for row in connection.execute(
            "SELECT provider, identifier_type, context, value FROM instrument_identifiers WHERE instrument_id = ? ORDER BY provider, identifier_type, context, value", (instrument_id,)
        ) if not (row["provider"] == "instrument" and row["identifier_type"] in ("ISIN", "WKN")))

    @classmethod
    def _instrument_from_row(cls, connection: sqlite3.Connection, row: sqlite3.Row) -> Instrument:
        identifiers = tuple(InstrumentIdentifier(item["provider"], item["identifier_type"], item["context"], item["value"]) for item in connection.execute(
            "SELECT provider, identifier_type, context, value FROM instrument_identifiers WHERE instrument_id = ? ORDER BY provider, identifier_type, context, value", (row["instrument_id"],)
        ))
        standard = {(item.identifier_type): item.value for item in identifiers if item.provider == "instrument"}
        available_columns = set(row.keys())
        return Instrument(row["instrument_id"], row["name"], row["asset_type"], standard.get("ISIN"), standard.get("WKN"),
                          row["revision"], tuple(item for item in identifiers if item.provider != "instrument"),
                          row["review_status"] if "review_status" in available_columns else "confirmed",
                          row["created_by_import_id"] if "created_by_import_id" in available_columns else None,
                          row["reviewed_at"] if "reviewed_at" in available_columns else None,
                          ExactValue(row["ter_percent_decimal"]) if "ter_percent_decimal" in available_columns
                          and row["ter_percent_decimal"] is not None else None)

    def list_accounts(self, cursor: str | None = None, limit: int = 100) -> AccountPage:
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        connection = self.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton = 1").fetchone()[0]
            offset = 0
            if cursor:
                try:
                    cursor_revision, cursor_offset = cursor.split(":", 1)
                    if int(cursor_revision) != revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Kontenliste wurde geändert; Liste neu laden")
                    offset = int(cursor_offset)
                    if offset < 0:
                        raise ValueError("negativer Cursor")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kontencursor ungültig") from error
            rows = connection.execute("SELECT * FROM accounts ORDER BY account_id LIMIT ? OFFSET ?", (limit + 1, offset)).fetchall()
            has_more = len(rows) > limit
            items = tuple(self._account_from_row(connection, row) for row in rows[:limit])
            next_cursor = f"{revision}:{offset + limit}" if has_more else None
            return AccountPage(items, next_cursor, revision)
        finally:
            connection.close()

    _FOLDER_STATUS = {"committed": "committed", "started": "open", "preview": "open", "rolled_back": "rolled_back",
                      "failed": "failed", "cancelled": "failed"}

    def list_import_folders(self):
        """V10-130: Ordner der importierten Belege mit Zählern je Importstatus, Elternordner summieren Unterordner.

        Gezählt wird je Import und Beleg; datenbankseitig gruppiert, Belege ohne Ordner unter None („Ordner unbekannt“)."""
        from portman_v10.application.contracts import ImportFolderPage, ImportFolderSummary

        connection = self.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            rows = connection.execute(
                "SELECT d.source_folder AS folder,i.status,count(*) AS files,max(i.started_at) AS last_started "
                "FROM import_documents d JOIN imports i ON i.import_id=d.import_id GROUP BY d.source_folder,i.status").fetchall()
        finally:
            connection.close()
        totals = {}

        def bucket(key):
            return totals.setdefault(key, {"files": 0, "direct": 0, "committed": 0, "open": 0, "rolled_back": 0, "failed": 0, "last": None})

        for row in rows:
            folder = row["folder"]
            category = self._FOLDER_STATUS.get(row["status"], "open")
            keys = [None] if folder is None else ["/".join(folder.split("/")[:depth]) for depth in range(1, folder.count("/") + 2)]
            for key in keys:
                entry = bucket(key)
                entry["files"] += row["files"]
                entry[category] += row["files"]
                entry["last"] = max(filter(None, (entry["last"], row["last_started"])), default=None)
            bucket(folder)["direct"] += row["files"]
        known = sorted((key for key in totals if key is not None), key=lambda value: [part.casefold() for part in value.split("/")])
        items = tuple(ImportFolderSummary(
            key, "Ordner unbekannt" if key is None else key.rsplit("/", 1)[-1], 0 if key is None else key.count("/"),
            totals[key]["files"], totals[key]["direct"], totals[key]["committed"], totals[key]["open"],
            totals[key]["rolled_back"], totals[key]["failed"], totals[key]["last"],
        ) for key in (*known, *((None,) if None in totals else ())))
        return ImportFolderPage(items, revision)

    def list_import_folder_files(self, folder: str | None, cursor: str | None = None, limit: int = 50):
        """V10-130: Dateien genau dieses Ordners (ohne Unterordner), neueste Importe zuerst, seitenweise."""
        from portman_v10.application.contracts import ImportFolderFile, ImportFolderFilePage, normalize_source_folder

        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        try:
            folder = normalize_source_folder(folder)
        except ValueError as error:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, str(error)) from error
        connection = self.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            offset = 0
            if cursor:
                try:
                    cursor_revision, cursor_offset = cursor.split(":", 1)
                    offset = int(cursor_offset)
                    if offset < 0:
                        raise ValueError("negativer Cursor")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ordnercursor ungültig") from error
                if int(cursor_revision) != revision:
                    raise ApplicationError(ErrorCode.STALE_REVISION, "Importliste wurde geändert; Liste neu laden")
            rows = connection.execute(
                "SELECT d.document_id,doc.original_name,i.import_id,j.job_id,i.started_at,i.status,jd.status AS document_status "
                "FROM import_documents d JOIN imports i ON i.import_id=d.import_id JOIN import_jobs j ON j.import_id=i.import_id "
                "JOIN documents doc ON doc.document_id=d.document_id "
                "LEFT JOIN import_job_documents jd ON jd.job_id=j.job_id AND jd.document_id=d.document_id "
                "WHERE d.source_folder IS ? ORDER BY i.started_at DESC,doc.original_name,d.document_id,i.import_id LIMIT ? OFFSET ?",
                (folder, limit + 1, offset)).fetchall()
            items = tuple(ImportFolderFile(row["document_id"], row["original_name"], row["import_id"], row["job_id"],
                                           row["started_at"], row["status"], row["document_status"]) for row in rows[:limit])
            return ImportFolderFilePage(folder, items, f"{revision}:{offset + limit}" if len(rows) > limit else None, revision)
        finally:
            connection.close()

    def list_import_folder_first_files(self, limit: int = 50):
        """Erste Dateiseite jedes Ordners mit einer Abfrage (30.11.2026; Importseite statt einer Abfrage je Ordner).

        Gleiche Reihenfolge und gleicher Folgecursor wie list_import_folder_files(folder, None, limit)."""
        from portman_v10.application.contracts import ImportFolderFile, ImportFolderFilePage

        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        connection = self.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            rows = connection.execute(
                "SELECT * FROM (SELECT d.source_folder,d.document_id,doc.original_name,i.import_id,j.job_id,i.started_at,i.status,"
                "jd.status AS document_status,ROW_NUMBER() OVER (PARTITION BY d.source_folder "
                "ORDER BY i.started_at DESC,doc.original_name,d.document_id,i.import_id) AS position "
                "FROM import_documents d JOIN imports i ON i.import_id=d.import_id JOIN import_jobs j ON j.import_id=i.import_id "
                "JOIN documents doc ON doc.document_id=d.document_id "
                "LEFT JOIN import_job_documents jd ON jd.job_id=j.job_id AND jd.document_id=d.document_id) "
                "WHERE position<=? ORDER BY source_folder,position",
                (limit + 1,)).fetchall()
            grouped: dict[str | None, list] = {}
            for row in rows:
                grouped.setdefault(row["source_folder"], []).append(row)
            return tuple(ImportFolderFilePage(
                folder,
                tuple(ImportFolderFile(row["document_id"], row["original_name"], row["import_id"], row["job_id"],
                                       row["started_at"], row["status"], row["document_status"]) for row in values[:limit]),
                f"{revision}:{limit}" if len(values) > limit else None, revision,
            ) for folder, values in grouped.items())
        finally:
            connection.close()

    def list_imports(self, cursor: str | None = None, limit: int = 100) -> ImportPage:
        return self.search_imports(cursor=cursor, limit=limit)

    def search_imports(self, *, cursor: str | None = None, limit: int = 50, status: str | None = None,
                       query: str | None = None, bank: str | None = None, date_from: str | None = None,
                       date_to: str | None = None) -> ImportPage:
        """Importe datenbankseitig filtern und stabil seitenweise anzeigen."""
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        allowed_statuses = {"started", "preview", "committed", "cancelled", "failed", "rolled_back"}
        if status and status not in allowed_statuses | {"pending", "history"}:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Importstatus ungültig")
        clauses, params = [], []
        if status == "pending":
            clauses.append("(i.status IN ('started','preview','failed') OR j.state IN ('queued','running','needs_review','failed'))")
        elif status == "history":
            clauses.append("i.status IN ('committed','cancelled','rolled_back')")
        elif status:
            clauses.append("i.status=?")
            params.append(status)
        if query and query.strip():
            needle = query.strip().casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("(EXISTS (SELECT 1 FROM import_job_documents qd JOIN documents qdoc ON qdoc.document_id=qd.document_id "
                           "WHERE qd.job_id=j.job_id AND lower(qdoc.original_name) LIKE ? ESCAPE '\\') "
                           "OR EXISTS (SELECT 1 FROM import_job_documents qd WHERE qd.job_id=j.job_id AND lower(COALESCE(qd.plugin_id,'')) LIKE ? ESCAPE '\\'))")
            params.extend((f"%{needle}%", f"%{needle}%"))
        if bank and bank.strip():
            needle = bank.strip().casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("EXISTS (SELECT 1 FROM import_job_documents bd WHERE bd.job_id=j.job_id AND lower(COALESCE(bd.plugin_id,'')) LIKE ? ESCAPE '\\')")
            params.append(f"%{needle}%")
        if date_from:
            clauses.append("substr(i.started_at,1,10)>=?")
            params.append(date_from)
        if date_to:
            clauses.append("substr(i.started_at,1,10)<=?")
            params.append(date_to)
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton = 1").fetchone()[0]
            open_count = connection.execute("SELECT count(*) FROM imports WHERE status IN ('started','preview')").fetchone()[0]
            offset = 0
            if cursor:
                try:
                    cursor_revision, cursor_offset = cursor.split(":", 1)
                    if int(cursor_revision) != revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Importliste wurde geändert; Liste neu laden")
                    offset = int(cursor_offset)
                    if offset < 0:
                        raise ValueError("negativer Cursor")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Importcursor ungültig") from error
            where_sql = " WHERE " + " AND ".join(clauses) if clauses else ""
            rows = connection.execute(
                "SELECT i.import_id,j.job_id,i.started_at,j.read_finished_at,i.status AS import_status,j.state AS job_status,j.error_code,"
                "COALESCE((SELECT json_array_length(p.normalized_preview_json,'$.items') FROM import_previews p WHERE p.import_id=i.import_id),0) AS candidate_count,"
                "(SELECT json_group_array(files.original_name) FROM ("
                "SELECT d.original_name FROM import_job_documents jd JOIN documents d ON d.document_id=jd.document_id "
                "WHERE jd.job_id=j.job_id ORDER BY jd.ordinal) AS files) AS filenames,"
                "(SELECT group_concat(DISTINCT bank.plugin_id) FROM import_job_documents bank WHERE bank.job_id=j.job_id AND bank.plugin_id IS NOT NULL) AS bank "
                "FROM imports i JOIN import_jobs j ON j.import_id=i.import_id" + where_sql +
                " ORDER BY i.started_at DESC,i.import_id DESC LIMIT ? OFFSET ?", (*params, limit + 1, offset)).fetchall()
            has_more = len(rows) > limit
            items = tuple(ImportSummary(
                row["import_id"], row["job_id"], row["started_at"], row["import_status"], row["job_status"],
                tuple(json.loads(row["filenames"] or "[]")), row["candidate_count"],
                row["import_status"] in {"committed", "rolled_back"},
                _elapsed_seconds(row["started_at"], row["read_finished_at"]),
                row["bank"],
                row["error_code"],
            ) for row in rows[:limit])
            next_cursor = f"{revision}:{offset + limit}" if has_more else None
            return ImportPage(items, next_cursor, revision, open_count)
        finally:
            connection.close()

    def get_account(self, account_id: str) -> Account:
        connection = self.connect()
        try:
            row = connection.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden")
            return self._account_from_row(connection, row)
        finally:
            connection.close()

    @staticmethod
    def _depot_cash_link(row) -> DepotCashAccountLink:
        return DepotCashAccountLink(row["link_id"], row["depot_account_id"], row["cash_account_id"], row["role"],
                                    row["valid_from"], row["valid_to"], bool(row["is_default"]), row["revision"])

    @staticmethod
    def _validate_depot_cash_link(connection, value: DepotCashAccountLinkInput, *, exclude_link_id: str | None = None) -> None:
        depot = connection.execute("SELECT kind FROM accounts WHERE account_id=?", (value.depot_account_id,)).fetchone()
        cash = connection.execute("SELECT kind FROM accounts WHERE account_id=?", (value.cash_account_id,)).fetchone()
        if depot is None or cash is None:
            raise ApplicationError(ErrorCode.NOT_FOUND, "Depot- oder Geldkonto nicht gefunden")
        if depot["kind"] != "position":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Depotverknüpfung benötigt ein Bestandskonto")
        if cash["kind"] != "cash":
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Verknüpftes Konto muss ein Geldkonto sein")
        if value.depot_account_id == value.cash_account_id:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ein Depot kann nicht sein eigenes Verrechnungskonto sein")
        if value.is_default:
            rows = connection.execute(
                "SELECT link_id, valid_from, valid_to FROM depot_cash_account_links WHERE depot_account_id=? AND is_default=1 AND (? IS NULL OR link_id<>?)",
                (value.depot_account_id, exclude_link_id, exclude_link_id),
            )
            start = value.valid_from or "0000-01-01"
            end = value.valid_to or "9999-12-31"
            for row in rows:
                other_start = row["valid_from"] or "0000-01-01"
                other_end = row["valid_to"] or "9999-12-31"
                if start <= other_end and other_start <= end:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Standard-Verrechnungskonto überschneidet sich zeitlich")

    @staticmethod
    def _sync_legacy_depot_reference(connection, depot_account_id: str) -> None:
        default = connection.execute(
            "SELECT cash_account_id FROM depot_cash_account_links WHERE depot_account_id=? AND role='settlement' "
            "AND is_default=1 AND valid_from IS NULL AND valid_to IS NULL ORDER BY link_id LIMIT 1", (depot_account_id,),
        ).fetchone()
        reference_account_id = default["cash_account_id"] if default else None
        current = connection.execute("SELECT reference_account_id FROM accounts WHERE account_id=?", (depot_account_id,)).fetchone()
        if current is not None and current["reference_account_id"] != reference_account_id:
            connection.execute("UPDATE accounts SET reference_account_id=?, revision=revision+1 WHERE account_id=?",
                               (reference_account_id, depot_account_id))

    def list_depot_cash_account_links(self, depot_account_id: str) -> tuple[DepotCashAccountLink, ...]:
        connection = self.connect()
        try:
            account = connection.execute("SELECT kind FROM accounts WHERE account_id=?", (depot_account_id,)).fetchone()
            if account is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Depot nicht gefunden")
            if account["kind"] != "position":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kontoverknüpfungen können nur für Depots abgefragt werden")
            rows = connection.execute("SELECT * FROM depot_cash_account_links WHERE depot_account_id=? ORDER BY role, valid_from, link_id", (depot_account_id,))
            return tuple(self._depot_cash_link(row) for row in rows)
        finally:
            connection.close()

    def save_depot_cash_account_link(self, value: DepotCashAccountLinkInput, expected_revision: int | None = None) -> DepotCashAccountLink:
        link_id = value.link_id or uuid4().hex
        with self.transaction() as connection:
            current = connection.execute("SELECT * FROM depot_cash_account_links WHERE link_id=?", (link_id,)).fetchone()
            if current is None and expected_revision is not None:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Neuer Depot-Kontobezug darf keine erwartete Revision haben")
            if current is not None and expected_revision != current["revision"]:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Depot-Kontobezug wurde geändert; bitte neu laden")
            self._validate_depot_cash_link(connection, value, exclude_link_id=link_id if current else None)
            revision = current["revision"] + 1 if current else 1
            parameters = (value.depot_account_id, value.cash_account_id, value.role, value.valid_from, value.valid_to, int(value.is_default), revision, link_id)
            if current is None:
                connection.execute("INSERT INTO depot_cash_account_links(depot_account_id,cash_account_id,role,valid_from,valid_to,is_default,revision,link_id) VALUES (?,?,?,?,?,?,?,?)", parameters)
            else:
                connection.execute("UPDATE depot_cash_account_links SET depot_account_id=?,cash_account_id=?,role=?,valid_from=?,valid_to=?,is_default=?,revision=? WHERE link_id=?", parameters)
                if current["depot_account_id"] != value.depot_account_id:
                    self._sync_legacy_depot_reference(connection, current["depot_account_id"])
            self._sync_legacy_depot_reference(connection, value.depot_account_id)
            self._bump_metadata_revision(connection)
            row = connection.execute("SELECT * FROM depot_cash_account_links WHERE link_id=?", (link_id,)).fetchone()
            return self._depot_cash_link(row)

    def close_depot_cash_account_link(self, link_id: str, valid_to: str, expected_revision: int) -> DepotCashAccountLink:
        try:
            if date.fromisoformat(valid_to).isoformat() != valid_to:
                raise ValueError
        except ValueError as exc:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Gültigkeitsende muss ein ISO-Datum sein") from exc
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM depot_cash_account_links WHERE link_id=?", (link_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Depot-Kontobezug nicht gefunden")
            if expected_revision != row["revision"]:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Depot-Kontobezug wurde geändert; bitte neu laden")
            if row["valid_from"] and valid_to < row["valid_from"]:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Gültigkeitsende liegt vor dem Beginn")
            connection.execute("UPDATE depot_cash_account_links SET valid_to=?,revision=revision+1 WHERE link_id=?", (valid_to, link_id))
            self._sync_legacy_depot_reference(connection, row["depot_account_id"])
            self._bump_metadata_revision(connection)
            return self._depot_cash_link(connection.execute("SELECT * FROM depot_cash_account_links WHERE link_id=?", (link_id,)).fetchone())

    def save_account(self, value: AccountInput, expected_revision: int | None = None) -> Account:
        if not value.name.strip():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kontoname ist erforderlich")
        if value.reference_account_id == value.account_id and value.account_id is not None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ein Konto darf nicht sich selbst als Referenzkonto haben")
        account_id = value.account_id or uuid4().hex
        with self.transaction() as connection:
            existing = connection.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
            subtype_extension = (connection.execute("SELECT subtype FROM account_subtype_extensions WHERE account_id=?", (account_id,)).fetchone()
                                 if existing is not None else None)
            existing_subtype = subtype_extension["subtype"] if subtype_extension is not None else existing["subtype"] if existing else None
            before = self._account_audit_state(connection, account_id)
            if existing is None and expected_revision is not None:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Neues Konto darf keine erwartete Revision haben")
            if existing is not None and expected_revision != existing["revision"]:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
            if existing is not None and connection.execute("SELECT 1 FROM positions WHERE account_id = ? LIMIT 1", (account_id,)).fetchone():
                if (existing["kind"], existing_subtype, existing["currency"]) != (value.kind, value.subtype, value.currency):
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kontotyp, Unterart und Währung historischer Konten sind unveränderlich")
            if existing is not None and value.kind != "cash" and (
                connection.execute("SELECT 1 FROM accounts WHERE reference_account_id = ? LIMIT 1", (account_id,)).fetchone()
                or connection.execute("SELECT 1 FROM depot_cash_account_links WHERE cash_account_id=? LIMIT 1", (account_id,)).fetchone()
            ):
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ein als Referenz verwendetes Konto muss ein Geldkonto bleiben")
            if value.reference_account_id:
                reference = connection.execute("SELECT kind FROM accounts WHERE account_id = ?", (value.reference_account_id,)).fetchone()
                if reference is None:
                    raise ApplicationError(ErrorCode.NOT_FOUND, "Referenzkonto nicht gefunden")
                if reference["kind"] != "cash":
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Referenzkonto muss ein Geldkonto sein")
            revision = existing["revision"] + 1 if existing else 1
            stored_subtype = "checking" if value.subtype == "credit_card" else value.subtype
            if existing is not None and value.kind != "cash" and subtype_extension is not None:
                connection.execute("DELETE FROM account_subtype_extensions WHERE account_id=?", (account_id,))
            if existing is None:
                connection.execute("INSERT INTO accounts(account_id, name, kind, subtype, institution, currency, reference_account_id, active, revision) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)", (account_id, value.name, value.kind, stored_subtype, value.institution, value.currency, value.reference_account_id, revision))
            else:
                if value.subtype != "credit_card" and subtype_extension is not None and value.kind == "cash":
                    connection.execute("DELETE FROM account_subtype_extensions WHERE account_id=?", (account_id,))
                connection.execute("UPDATE accounts SET name=?, kind=?, subtype=?, institution=?, currency=?, reference_account_id=?, revision=? WHERE account_id=?", (value.name, value.kind, stored_subtype, value.institution, value.currency, value.reference_account_id, revision, account_id))
            if value.subtype == "credit_card":
                connection.execute("INSERT INTO account_subtype_extensions(account_id,subtype) VALUES(?,'credit_card') "
                                   "ON CONFLICT(account_id) DO UPDATE SET subtype=excluded.subtype", (account_id,))
            if value.kind == "position":
                legacy_link_id = f"legacy-{account_id}"
                if value.reference_account_id:
                    self._validate_depot_cash_link(connection, DepotCashAccountLinkInput(
                        account_id, value.reference_account_id, "settlement", is_default=True,
                    ), exclude_link_id=legacy_link_id)
                    connection.execute(
                        "INSERT INTO depot_cash_account_links(link_id,depot_account_id,cash_account_id,role,valid_from,valid_to,is_default,revision) "
                        "VALUES (?,?,?,'settlement',NULL,NULL,1,1) ON CONFLICT(link_id) DO UPDATE SET "
                        "cash_account_id=excluded.cash_account_id, revision=depot_cash_account_links.revision+1",
                        (legacy_link_id, account_id, value.reference_account_id),
                    )
                else:
                    connection.execute("DELETE FROM depot_cash_account_links WHERE link_id=?", (legacy_link_id,))
            connection.execute("DELETE FROM account_identifiers WHERE account_id = ?", (account_id,))
            connection.executemany("INSERT INTO account_identifiers(identifier_id, account_id, identifier_type, context, value) VALUES (?, ?, ?, ?, ?)", ((uuid4().hex, account_id, item.identifier_type, item.context, item.value) for item in value.identifiers))
            data_revision = self._bump_metadata_revision(connection)
            after = self._account_audit_state(connection, account_id)
            self._record_manual_change(connection, data_revision, "account", account_id, "update" if before else "create", before, after)
            row = connection.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
            return self._account_from_row(connection, row)

    def rename_account(self, account_id: str, name: str, expected_revision: int) -> Account:
        if not isinstance(name, str) or not name.strip():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kontoname ist erforderlich")
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden")
            if row["revision"] != expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
            before = self._account_audit_state(connection, account_id)
            connection.execute("UPDATE accounts SET name=?,revision=revision+1 WHERE account_id=?", (name.strip(), account_id))
            revision = self._bump_metadata_revision(connection)
            after = self._account_audit_state(connection, account_id)
            self._record_manual_change(connection, revision, "account", account_id, "update", before, after)
            return self._account_from_row(connection, connection.execute(
                "SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone())

    def delete_account(self, account_id: str, expected_revision: int) -> None:
        """Löscht ein unbenutztes Konto und seine reinen Stammdaten atomar."""
        cleanup_references = (
            ("account_identifiers", "account_id"),
            ("account_subtype_extensions", "account_id"),
            ("fixed_term_details", "account_id"),
            ("balance_index_series", "account_id"),
            ("balance_index", "account_id"),
            ("depot_cash_account_links", "depot_account_id"),
        )
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden")
            if row["revision"] != expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
            blockers = []
            tables = tuple(value[0] for value in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"))
            for table in tables:
                quoted_table = '"' + table.replace('"', '""') + '"'
                for foreign_key in connection.execute(f"PRAGMA foreign_key_list({quoted_table})"):
                    if foreign_key["table"] != "accounts":
                        continue
                    column = foreign_key["from"]
                    if table == "accounts" and column == "account_id":
                        continue
                    quoted_column = '"' + column.replace('"', '""') + '"'
                    count = connection.execute(
                        f"SELECT count(*) FROM {quoted_table} WHERE {quoted_column}=?", (account_id,)).fetchone()[0]
                    if count and (table, column) not in cleanup_references:
                        blockers.append(table)
            if blockers:
                names = ", ".join(sorted(set(blockers)))
                raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                       f"Konto wird noch fachlich verwendet ({names}); zuerst die Verknüpfungen oder Buchungen bereinigen")
            before = self._account_audit_state(connection, account_id)
            for table, column in cleanup_references:
                connection.execute(f'DELETE FROM "{table}" WHERE "{column}"=?', (account_id,))
            try:
                connection.execute("DELETE FROM accounts WHERE account_id=?", (account_id,))
            except sqlite3.IntegrityError as error:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                       "Konto kann wegen einer fachlichen Verknüpfung nicht gelöscht werden") from error
            revision = self._bump_metadata_revision(connection)
            self._record_manual_change(connection, revision, "account", account_id, "delete", before, None)

    def deactivate_account(self, account_id: str, expected_revision: int, closing_date: date | None = None,
                           target_account_id: str | None = None) -> Account:
        """Deaktiviert ein Konto. Nutzerwunsch 7. Dezember 2026: Ein Geldkonto steht danach auf Saldo 0. Ein Restsaldo am
        Abschlusstag (Standard heute) geht als Übertrag auf ein eigenes aktives Geldkonto derselben Währung; er wird als
        Buchung ``INTERNAL_TRANSFER`` mit beiden Seiten festgehalten, das Gesamtvermögen bleibt gleich. Ein unbekannter
        Saldo, Buchungen nach dem Abschlusstag oder Bestände in anderen Währungen sperren. Depots bleiben unverändert."""
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden")
            if expected_revision != row["revision"]:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
            if row["active"]:
                before = self._account_audit_state(connection, account_id)
                closing = (self._account_closing_transfer(connection, row, closing_date or date.today(), target_account_id)
                           if row["kind"] == "cash" else None)
                connection.execute("UPDATE accounts SET active = 0, revision = revision + 1 WHERE account_id = ?", (account_id,))
                data_revision = self._bump_metadata_revision(connection, refresh_index_revision=closing is None)
                if closing is not None:
                    currency = closing["currency"]
                    self._refresh_balance_index_assets(
                        connection, {(account, f"CURRENCY:{currency}", currency, None) for account in (account_id, closing["target_account_id"])},
                        data_revision)
                after = self._account_audit_state(connection, account_id)
                self._record_manual_change(connection, data_revision, "account", account_id, "deactivate", before,
                                           {**after, "closing_transfer": closing} if closing is not None else after)
            updated = connection.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
            return self._account_from_row(connection, updated)

    def activate_account(self, account_id: str, expected_revision: int) -> Account:
        """Aktiviert ein Konto revisionsgeprüft, ohne frühere Abschlussüberträge zu verändern."""
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden")
            if expected_revision != row["revision"]:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
            if row["active"]:
                return self._account_from_row(connection, row)
            before = self._account_audit_state(connection, account_id)
            connection.execute("UPDATE accounts SET active=1,revision=revision+1 WHERE account_id=?", (account_id,))
            revision = self._bump_metadata_revision(connection)
            after = self._account_audit_state(connection, account_id)
            self._record_manual_change(connection, revision, "account", account_id, "update", before, after)
            return self._account_from_row(connection, connection.execute(
                "SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone())

    def set_account_total_inclusion(self, account_id: str, expected_revision: int, include: bool) -> Account:
        """Speichert den unabhängigen Einbezug eines Kontos in Profilgesamtsummen."""
        if not isinstance(include, bool):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Gesamtsaldo-Einstellung muss wahr oder falsch sein")
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Konto nicht gefunden")
            if expected_revision != row["revision"]:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Konto-Revision ist veraltet")
            if bool(row["include_in_total"]) == include:
                return self._account_from_row(connection, row)
            before = self._account_audit_state(connection, account_id)
            connection.execute("UPDATE accounts SET include_in_total=?,revision=revision+1 WHERE account_id=?",
                               (int(include), account_id))
            revision = self._bump_metadata_revision(connection)
            after = self._account_audit_state(connection, account_id)
            self._record_manual_change(connection, revision, "account", account_id, "update", before, after)
            return self._account_from_row(connection, connection.execute(
                "SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone())

    def _account_closing_transfer(self, connection, account, day: date, target_account_id: str | None) -> dict | None:
        """Restsaldo eines Geldkontos beim Deaktivieren auf ein eigenes Konto übertragen (siehe ``deactivate_account``).
        Liefert die Angaben der Buchung oder None, wenn der Saldo schon 0 ist bzw. das Konto nie bebucht wurde."""
        account_id, day_text = account["account_id"], day.isoformat()
        if connection.execute("SELECT 1 FROM positions WHERE account_id=? AND effective_date>? LIMIT 1",
                              (account_id, day_text)).fetchone():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                   f"Nach dem Abschlusstag {day.strftime('%d.%m.%Y')} gibt es noch Buchungen auf dem Konto; "
                                   "bitte einen späteren Abschlusstag wählen")
        balances = {}
        for key, in connection.execute("SELECT DISTINCT asset_key FROM balance_index WHERE account_id=? AND asset_key LIKE 'CURRENCY:%'",
                                       (account_id,)).fetchall():
            line = connection.execute("SELECT value_decimal,completeness FROM balance_index WHERE account_id=? AND asset_key=? "
                                      "AND as_of<=? ORDER BY as_of DESC LIMIT 1", (account_id, key, day_text)).fetchone()
            if line is None:
                continue
            if line["completeness"] != "complete" or line["value_decimal"] is None:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                       f"Saldo am Abschlusstag ({key.split(':', 1)[1]}) ist unbekannt; bitte zuerst einen "
                                       "Eröffnungsbestand erfassen")
            if canonical_decimal(line["value_decimal"]) != "0":
                balances[key.split(":", 1)[1]] = canonical_decimal(line["value_decimal"])
        if not balances:
            return None
        currency = account["currency"]
        if set(balances) != {currency}:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                   "Das Konto hat Bestände in einer anderen Währung als der Kontowährung; bitte zuerst klären")
        amount = balances[currency]
        if not target_account_id:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                   f"Restsaldo {amount} {currency}: bitte ein Zielkonto für den Übertrag wählen")
        target = connection.execute("SELECT * FROM accounts WHERE account_id=?", (target_account_id,)).fetchone()
        if target is None or target_account_id == account_id or target["kind"] != "cash" or not target["active"] \
                or target["currency"] != currency:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                   f"Zielkonto muss ein anderes aktives Geldkonto in {currency} sein")
        # Wie bestätigte Überträge: je Konto ein Vorgang mit einer Geldposition, gegenseitig als interner Übertrag
        # verknüpft; so zeigt jede Kontoliste ihren eigenen Betrag.
        closing_id = uuid4().hex
        event_id, target_event_id = f"closing-{closing_id}-out", f"closing-{closing_id}-in"
        text = f"Kontoauflösung: Restsaldo von {account['name']} auf {target['name']} übertragen"
        negated = amount[1:] if amount.startswith("-") else f"-{amount}"
        now = datetime.now().astimezone().isoformat()
        for current_event, position_account, value in ((event_id, account_id, negated), (target_event_id, target_account_id, amount)):
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) "
                               "VALUES(?,'INTERNAL_TRANSFER',?,?,'complete',1)", (current_event, day_text, text))
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) "
                               "VALUES(?,?,?,?,?,?)", (f"{current_event}-cash", current_event, position_account, currency, value, day_text))
            connection.execute(
                "INSERT INTO import_contributions(contribution_id,source_kind,target_type,event_id,field_name,action,created_at,value_text) "
                "VALUES(?, 'manual','event',?,'event','create',?,'INTERNAL_TRANSFER')", (uuid4().hex, current_event, now))
        for current_event, other_event in ((event_id, target_event_id), (target_event_id, event_id)):
            connection.execute(
                "INSERT INTO cash_flow_classifications(classification_id,event_id,classification,linked_event_id,source_kind,revision) "
                "VALUES(?,?,'internal_transfer',?,'manual',1)", (uuid4().hex, current_event, other_event))
        return {"event_id": event_id, "target_event_id": target_event_id, "target_account_id": target_account_id, "currency": currency,
                "amount": amount, "effective_date": day_text}

    def get_instrument(self, instrument_id: str) -> Instrument:
        connection = self.connect()
        try:
            row = connection.execute("SELECT * FROM instruments WHERE instrument_id = ?", (instrument_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument nicht gefunden")
            return self._instrument_from_row(connection, row)
        finally:
            connection.close()

    def get_instruments(self, instrument_ids: tuple[str, ...]) -> tuple[Instrument, ...]:
        """Lädt mehrere Instrumente samt Kennungen mit einer festen Zahl von Abfragen."""
        ordered_ids = tuple(dict.fromkeys(instrument_ids))
        if not ordered_ids:
            return ()
        found: dict[str, Instrument] = {}
        connection = self.connect()
        try:
            # In 500er-Gruppen bleiben die IN-Abfragen unter älteren SQLite-Variablengrenzen.
            for start in range(0, len(ordered_ids), 500):
                ids = ordered_ids[start:start + 500]
                marks = ",".join("?" for _ in ids)
                rows = connection.execute(f"SELECT * FROM instruments WHERE instrument_id IN ({marks})", ids).fetchall()
                if not rows:
                    continue
                identifiers: dict[str, list[InstrumentIdentifier]] = {row["instrument_id"]: [] for row in rows}
                identifier_rows = connection.execute(
                    f"SELECT instrument_id,provider,identifier_type,context,value FROM instrument_identifiers "
                    f"WHERE instrument_id IN ({marks}) ORDER BY instrument_id,provider,identifier_type,context,value", ids,
                ).fetchall()
                for item in identifier_rows:
                    identifiers[item["instrument_id"]].append(
                        InstrumentIdentifier(item["provider"], item["identifier_type"], item["context"], item["value"]))
                for row in rows:
                    items = tuple(identifiers[row["instrument_id"]])
                    standard = {item.identifier_type: item.value for item in items if item.provider == "instrument"}
                    available_columns = set(row.keys())
                    instrument = Instrument(
                        row["instrument_id"], row["name"], row["asset_type"], standard.get("ISIN"), standard.get("WKN"),
                        row["revision"], tuple(item for item in items if item.provider != "instrument"),
                        row["review_status"] if "review_status" in available_columns else "confirmed",
                        row["created_by_import_id"] if "created_by_import_id" in available_columns else None,
                        row["reviewed_at"] if "reviewed_at" in available_columns else None,
                        ExactValue(row["ter_percent_decimal"]) if "ter_percent_decimal" in available_columns
                        and row["ter_percent_decimal"] is not None else None,
                    )
                    found[instrument.instrument_id] = instrument
        finally:
            connection.close()
        return tuple(found[value] for value in ordered_ids if value in found)

    def confirm_instrument_review(self, instrument_id: str, expected_revision: int) -> Instrument:
        """Bestätigt die manuelle Prüfung eines automatisch angelegten Instruments."""
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument nicht gefunden")
            if row["revision"] != expected_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Instrument-Revision ist veraltet")
            if row["review_status"] == "confirmed":
                return self._instrument_from_row(connection, row)
            before = self._instrument_audit_state(connection, instrument_id)
            reviewed_at = datetime.now().astimezone().isoformat()
            connection.execute("UPDATE instruments SET review_status='confirmed',reviewed_at=?,revision=revision+1 WHERE instrument_id=?",
                               (reviewed_at, instrument_id))
            revision = self._bump_metadata_revision(connection)
            self._record_manual_change(connection, revision, "instrument", instrument_id, "update", before,
                                       self._instrument_audit_state(connection, instrument_id))
            updated = connection.execute("SELECT * FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone()
            return self._instrument_from_row(connection, updated)

    def list_instruments(self, cursor: str | None = None, limit: int = 100) -> InstrumentPage:
        if not 1 <= limit <= 500:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "limit muss zwischen 1 und 500 liegen")
        connection = self.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton = 1").fetchone()[0]
            offset = 0
            if cursor:
                try:
                    cursor_revision, cursor_offset = cursor.split(":", 1)
                    if int(cursor_revision) != revision:
                        raise ApplicationError(ErrorCode.STALE_REVISION, "Instrumentliste wurde geändert; Liste neu laden")
                    offset = int(cursor_offset)
                    if offset < 0:
                        raise ValueError("negativer Cursor")
                except ValueError as error:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Instrumentcursor ungültig") from error
            rows = connection.execute("SELECT * FROM instruments ORDER BY instrument_id LIMIT ? OFFSET ?", (limit + 1, offset)).fetchall()
            items = tuple(self._instrument_from_row(connection, row) for row in rows[:limit])
            next_cursor = f"{revision}:{offset + limit}" if len(rows) > limit else None
            return InstrumentPage(items, next_cursor, revision)
        finally:
            connection.close()

    def save_fund_characteristic(self, value: FundCharacteristicInput) -> FundCharacteristic:
        if not isinstance(value, FundCharacteristicInput):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Fondsmerkmal hat den falschen Vertragstyp")
        with self.transaction() as connection:
            if connection.execute("SELECT 1 FROM instruments WHERE instrument_id=?", (value.instrument_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument nicht gefunden")
            if connection.execute("SELECT 1 FROM documents WHERE document_id=?", (value.source_document_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Belegquelle für Fondsmerkmal nicht gefunden")
            row = connection.execute("SELECT characteristic_id,revision FROM fund_characteristics WHERE instrument_id=? AND valid_from=? AND source_document_id=? ORDER BY revision DESC LIMIT 1",
                                     (value.instrument_id,value.valid_from.isoformat(),value.source_document_id)).fetchone()
            if (row is None and value.expected_revision is not None) or (row is not None and row["revision"] != value.expected_revision):
                raise ApplicationError(ErrorCode.STALE_REVISION, "Fondsmerkmal-Revision ist veraltet")
            revision = row["revision"] + 1 if row else 1
            characteristic_id = row["characteristic_id"] if row else uuid4().hex
            before = dict(connection.execute("SELECT * FROM fund_characteristics WHERE characteristic_id=?", (characteristic_id,)).fetchone()) if row else None
            if row:
                connection.execute("UPDATE fund_characteristics SET fund_type=?,partial_exemption_rate=?,valid_to=?,revision=? WHERE characteristic_id=?",
                                   (value.fund_type,value.partial_exemption_rate.text,value.valid_to.isoformat() if value.valid_to else None,revision,characteristic_id))
            else:
                connection.execute("INSERT INTO fund_characteristics(characteristic_id,instrument_id,fund_type,partial_exemption_rate,valid_from,valid_to,source_document_id,revision) VALUES(?,?,?,?,?,?,?,?)",
                                   (characteristic_id,value.instrument_id,value.fund_type,value.partial_exemption_rate.text,value.valid_from.isoformat(),value.valid_to.isoformat() if value.valid_to else None,value.source_document_id,revision))
            data_revision = self._bump_metadata_revision(connection)
            after = dict(connection.execute("SELECT * FROM fund_characteristics WHERE characteristic_id=?", (characteristic_id,)).fetchone())
            self._record_manual_change(connection, data_revision, "fund_characteristic", characteristic_id, "update" if before else "create", before, after)
            return FundCharacteristic(value.instrument_id,value.fund_type,value.partial_exemption_rate,value.valid_from,value.valid_to,value.source_document_id,revision)

    def get_fund_characteristic(self, instrument_id: str, as_of: date) -> FundCharacteristic | None:
        connection = self.connect()
        try:
            return self._fund_characteristic(connection, instrument_id, as_of)
        finally:
            connection.close()

    @staticmethod
    def _fund_characteristic(connection, instrument_id: str, as_of: date) -> FundCharacteristic | None:
        """Wie get_fund_characteristic in einer vorhandenen Verbindung (Vorabpauschale je Fonds ohne neue Verbindung)."""
        rows = connection.execute(
            "SELECT * FROM fund_characteristics WHERE instrument_id=? AND valid_from<=? "
            "AND (valid_to IS NULL OR valid_to>=?) ORDER BY valid_from DESC,source_document_id,revision DESC,characteristic_id",
            (instrument_id,as_of.isoformat(),as_of.isoformat()),
        ).fetchall()
        if not rows:
            return None
        latest_valid_from = rows[0]["valid_from"]
        latest = [item for item in rows if item["valid_from"] == latest_valid_from]
        distinct_values = {(item["fund_type"],item["partial_exemption_rate"],item["valid_to"]) for item in latest}
        if len(distinct_values) > 1:
            return None
        row = latest[0]
        return FundCharacteristic(row["instrument_id"],row["fund_type"],ExactValue(row["partial_exemption_rate"]),date.fromisoformat(row["valid_from"]),date.fromisoformat(row["valid_to"]) if row["valid_to"] else None,row["source_document_id"],row["revision"])

    @staticmethod
    def _base_rate_from_row(row) -> BaseRate:
        return BaseRate(row["tax_year"], ExactValue(row["rate_decimal"]), row["source"],
                        date.fromisoformat(row["published_on"]) if row["published_on"] else None, row["revision"])

    def save_base_rate(self, value: BaseRateInput) -> BaseRate:
        """V10-218: Basiszins je Kalenderjahr anlegen/ändern; Revision je Jahr, Änderungsprotokoll."""
        if not isinstance(value, BaseRateInput):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Basiszins hat den falschen Vertragstyp")
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM advance_tax_base_rates WHERE tax_year=?", (value.tax_year,)).fetchone()
            if (row is None) != (value.expected_revision is None) or (row is not None and row["revision"] != value.expected_revision):
                raise ApplicationError(ErrorCode.STALE_REVISION, "Basiszins-Revision ist veraltet")
            before = dict(row) if row else None
            now = datetime.now().astimezone().isoformat()
            published = value.published_on.isoformat() if value.published_on else None
            if row:
                connection.execute("UPDATE advance_tax_base_rates SET rate_decimal=?,source=?,published_on=?,revision=revision+1,"
                                   "updated_at=? WHERE tax_year=?", (value.rate.text, value.source.strip(), published, now, value.tax_year))
            else:
                connection.execute("INSERT INTO advance_tax_base_rates(tax_year,rate_decimal,source,published_on,revision,updated_at) "
                                   "VALUES(?,?,?,?,1,?)", (value.tax_year, value.rate.text, value.source.strip(), published, now))
            data_revision = self._bump_metadata_revision(connection)
            saved = connection.execute("SELECT * FROM advance_tax_base_rates WHERE tax_year=?", (value.tax_year,)).fetchone()
            self._record_manual_change(connection, data_revision, "base_rate", str(value.tax_year),
                                       "update" if before else "create", before, dict(saved))
            return self._base_rate_from_row(saved)

    def list_base_rates(self) -> tuple[BaseRate, ...]:
        connection = self.connect()
        try:
            return tuple(self._base_rate_from_row(row) for row in
                         connection.execute("SELECT * FROM advance_tax_base_rates ORDER BY tax_year"))
        finally:
            connection.close()

    @staticmethod
    def _require_current_balance_index(connection, revision: int) -> None:
        """Wie get_overview: Bestände nur aus einem Index derselben Datenrevision lesen."""
        if connection.execute("SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (revision,)).fetchone():
            raise ApplicationError(ErrorCode.STALE_REVISION, "Bestandsindex ist veraltet und muss neu aufgebaut werden")

    def _advance_tax_inputs(self, connection, prices, instrument_id: str, depot_id: str, year: int, currency: str,
                            until: date | None = None, overviews: dict | None = None):
        """V10-219/220: Eingangsgrößen der Vorabpauschale eines Kalenderjahres für Fonds und Depot (nur lesend).

        Liefert (Stücke Jahresende, im Jahr erworbene Tranchen, Kurs Jahresanfang, Kurs Jahresende, Ausschüttungen je
        Anteil, Gründe). Kurse wie die Performance-Brücke (letzter belegter Kurs am/vor dem Stichtag, D5)."""
        reasons: list[str] = []
        overviews = {} if overviews is None else overviews
        euro_rates: dict[tuple[str, date], RationalAmount | None] = {}

        def in_currency(amount: RationalAmount, source: str, day: date) -> RationalAmount | None:
            """11.12.2026: Kurs bzw. Ausschüttung in Fremdwährung mit dem EZB-Referenzkurs (EUR je Fremdwährung) des Tages
            in die Rechenwährung umrechnen – höchstens 7 Tage zurück (Wochenende, Feiertage); sonst unbekannt."""
            if source == currency:
                return amount
            if currency != "EUR":
                return None
            key = (source, day)
            if key not in euro_rates:
                found = connection.execute(
                    "SELECT rate_decimal FROM exchange_rates WHERE base_currency='EUR' AND quote_currency=? AND as_of<=? "
                    "AND as_of>=? AND completeness<>'unknown' ORDER BY as_of DESC, source LIMIT 1",
                    (source, day.isoformat(), (day - timedelta(days=7)).isoformat())).fetchone()
                euro_rates[key] = RationalAmount.from_decimal(found[0]) if found and found[0] is not None else None
            rate = euro_rates[key]
            return amount / rate if rate is not None and RationalAmount(0) < rate else None

        def holding(day: date):
            # 30.11.2026: Stückbestand direkt aus dem Bestandsindex in derselben Verbindung (wie get_overview: letzte
            # Indexzeile am oder vor dem Tag); statt je Tag und Depot eine Bestandsübersicht samt Reparaturprüfung.
            key = (day, depot_id, instrument_id)
            if key not in overviews:
                row = connection.execute(
                    "SELECT value_decimal,currency,completeness FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? "
                    "ORDER BY as_of DESC LIMIT 1", (depot_id, f"INSTRUMENT:{instrument_id}", day.isoformat())).fetchone()
                overviews[key] = None if row is None else BalanceLine(
                    depot_id, ExactValue(row["value_decimal"]) if row["value_decimal"] is not None else None, row["currency"],
                    instrument_id, row["completeness"] if row["value_decimal"] is not None else "unknown")
            return overviews[key]

        year_end = until or date(year, 12, 31)  # V10-220: Prognose bis zum Stichtag
        split_steps = self.instrument_split_steps(instrument_id)

        def split_factor(after: date) -> RationalAmount | None:
            """11.12.2026: gebuchte Splits nach ``after`` bis zum Jahresende (neue ÷ alte Stücke). Kurse und Ausschüttungen je
            Stück vor einem Split gelten für die damals gehandelten Stücke und werden auf die Stücke am Jahresende umgerechnet."""
            factor = RationalAmount(1)
            for step_day, ratio in split_steps:
                if after < step_day <= year_end:
                    if ratio is None:
                        return None
                    factor = factor * RationalAmount.from_decimal(format(ratio, "f"))
            return factor

        line = holding(year_end)
        units = RationalAmount.from_decimal(line.value.text) if line is not None and line.value is not None else None
        if units is None:
            reasons.append(f"Bestand am {year_end.isoformat()} unbekannt")
        lots, undated = [], False
        for row in connection.execute(
                "SELECT l.original_quantity_decimal,COALESCE(l.acquired_on,p.effective_date,o.effective_date) AS basis_date "
                "FROM acquisition_lots l LEFT JOIN positions p ON p.position_id=l.origin_position_id "
                "LEFT JOIN opening_entries o ON o.lot_id=l.lot_id WHERE l.account_id=? AND l.instrument_id=? "
                # 11.12.2026: nur Tranchen, die am Jahresende bestehen – entstanden bis dahin (eine Split-Tranche trägt das
                # ursprüngliche Anschaffungsdatum, entsteht aber erst am Splittag) und nicht bis dahin durch eine
                # Kapitalmaßnahme ersetzt (sonst zählten alte und neue Tranche doppelt).
                "AND COALESCE(p.effective_date,o.effective_date,l.acquired_on)<=? "
                "AND NOT EXISTS (SELECT 1 FROM corporate_action_lot_sources s JOIN events e ON e.event_id=s.event_id "
                "WHERE s.lot_id=l.lot_id AND e.booking_date<=?)",
                (depot_id, instrument_id, year_end.isoformat(), year_end.isoformat())):
            if row["basis_date"] is None:
                undated = True
            elif row["basis_date"][:4] == str(year):
                lots.append((date.fromisoformat(row["basis_date"]), RationalAmount.from_decimal(row["original_quantity_decimal"])))
        if undated:
            reasons.append("Tranche ohne Anschaffungsdatum – Zwölftelung unbekannt")
        def own_report_price(day: date):
            """12.12.2026: Widersprechen sich die Kursquellen am maßgeblichen Tag (z. B. zwei Banken mit verschiedenen
            Kursen, Kurswert ÷ Stück je Unterdepot mit Cent-Rundung), gilt der Kurs aus dem letzten Depotauszug dieses
            Depots am/vor dem Tag – damit rechnet auch die Bank. Nur ein eindeutiger gedruckter Kurs; sonst unbekannt."""
            from portman_v10.infrastructure.performance_bridge import _Price
            rows = connection.execute(
                "SELECT p.price_decimal,p.price_currency,COALESCE(p.price_date,s.as_of) AS price_day "
                "FROM depot_report_positions p JOIN depot_report_snapshots s ON s.report_id=p.report_id "
                "WHERE s.depot_account_id=? AND p.instrument_id=? AND s.as_of=("
                "SELECT MAX(s2.as_of) FROM depot_report_snapshots s2 JOIN depot_report_positions p2 ON p2.report_id=s2.report_id "
                "WHERE s2.depot_account_id=? AND p2.instrument_id=? AND p2.price_decimal IS NOT NULL AND s2.as_of<=?)",
                (depot_id, instrument_id, depot_id, instrument_id, day.isoformat())).fetchall()
            values = {(RationalAmount.from_decimal(row["price_decimal"]), row["price_currency"], row["price_day"])
                      for row in rows if row["price_decimal"] is not None}
            if len(values) != 1:
                return None
            value, source_currency, price_day = next(iter(values))
            if not source_currency or price_day is None or not RationalAmount(0) < value:
                return None
            return _Price(value, source_currency, date.fromisoformat(price_day), "report")

        points = []
        for day in (date(year - 1, 12, 31), year_end):
            price = prices.at(instrument_id, day)
            if price is None and prices.conflict:
                price = own_report_price(day)
                if price is not None:
                    reasons.append(f"Kurs zum {day.isoformat()} laut Depotauszug dieses Depots (Kursquellen widersprechen sich)")
            if price is not None and price.currency != currency:
                converted = in_currency(price.price, price.currency, price.day)
                if converted is None:
                    reasons.append(f"Kurs zum {day.isoformat()} in {price.currency}: EZB-Kurs vom {price.day.isoformat()} fehlt")
                    points.append(None)
                    continue
                price = replace(price, price=converted, currency=currency)
            if price is not None:
                factor = split_factor(price.day)
                if factor is None:
                    reasons.append(f"Split nach dem {price.day.isoformat()} ohne eindeutiges Verhältnis – Kurs nicht vergleichbar")
                    points.append(None)
                    continue
                if factor != RationalAmount(1):
                    price = replace(price, price=price.price / factor)
            if price is None:
                reasons.append(f"Kurs zum {day.isoformat()} unbekannt")
                points.append(None)
            else:
                if price.day < day - timedelta(days=31):
                    reasons.append(f"Kurs zum {day.isoformat()} stammt vom {price.day.isoformat()}")
                points.append(price)
        distributions, distributions_known = RationalAmount(0), True
        for event in connection.execute(
                "SELECT DISTINCT e.event_id,e.booking_date FROM events e JOIN event_instrument_attributions a ON a.event_id=e.event_id "
                "WHERE a.instrument_id=? AND a.depot_account_id=? AND e.kind IN ('DIVIDEND','DISTRIBUTION','INCOME') "
                "AND e.booking_date BETWEEN ? AND ?", (instrument_id, depot_id, f"{year}-01-01", year_end.isoformat())):
            gross = connection.execute(
                "SELECT amount_decimal,currency FROM event_components WHERE event_id=? AND component_type='gross'",
                (event["event_id"],)).fetchall()
            if not gross:
                # 12.12.2026: wie die Ertragsübersicht (V10-125) – ohne Bruttokomponente gilt der eindeutige Ertrag brutto
                # laut Steuermitteilung (gleicher Wert aus mehreren Mitteilungen zählt einmal; abweichend bleibt unbekannt).
                stated = {(canonical_decimal(row["amount_decimal"]), row["currency"]) for row in connection.execute(
                    "SELECT amount_decimal,currency FROM event_components WHERE event_id=? AND component_type='other' "
                    "AND component_subtype='gross_income'", (event["event_id"],)) if row["amount_decimal"] is not None}
                if len(stated) == 1:
                    amount_text, stated_currency = next(iter(stated))
                    gross = [{"amount_decimal": amount_text, "currency": stated_currency}]
            booked = date.fromisoformat(event["booking_date"])
            held = holding(booked)
            amount = (in_currency(RationalAmount.from_decimal(gross[0]["amount_decimal"]), gross[0]["currency"], booked)
                      if len(gross) == 1 and gross[0]["amount_decimal"] is not None and gross[0]["currency"] else None)
            if (amount is None or held is None or held.value is None
                    or not RationalAmount(0) < RationalAmount.from_decimal(held.value.text)):
                distributions_known = False
                reasons.append(f"Ausschüttung vom {event['booking_date']} ohne eindeutigen Bruttobetrag oder Bestand")
                continue
            factor = split_factor(booked)
            if factor is None:
                distributions_known = False
                reasons.append(f"Ausschüttung vom {event['booking_date']}: Split danach ohne eindeutiges Verhältnis")
                continue
            distributions = distributions + amount / RationalAmount.from_decimal(held.value.text) / factor
        return (units, None if undated else tuple(lots), points[0], points[1],
                distributions if distributions_known else None, reasons)

    def forecast_advance_tax(self, as_of: date):
        """V10-220: Vorabpauschale des Kalenderjahres von ``as_of`` (Zufluss am ersten Werktag des Folgejahres).

        Je Fonds/ETF mit Bestand am Stichtag: Obergrenze ohne Deckel und Schätzung mit dem letzten belegten Kurs; je
        Steuerbezug Summe gegen den Freistellungsauftrag des Zuflussjahres und erwartete Steuer (E2/E4). Nur lesend."""
        from portman_v10.application.advance_tax import (
            advance_per_unit, expected_tax_without_church_tax, taxable_after_partial_exemption, weighted_units)
        from portman_v10.application.contracts import AdvanceTaxForecast, AdvanceTaxForecastLine, AdvanceTaxForecastSubject
        from portman_v10.infrastructure.performance_bridge import _PriceBook
        year = as_of.year
        rates = {rate.tax_year: rate for rate in self.list_base_rates()}
        base_rate = rates.get(year)
        accounts, cursor = {}, None
        while True:
            page = self.list_accounts(cursor, 500)
            accounts.update((account.account_id, account) for account in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        self.repair_stale_balance_index()
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            self._require_current_balance_index(connection, revision)
            funds = {row[0] for row in connection.execute("SELECT instrument_id FROM instruments WHERE asset_type IN ('ETF','fund')")}
            prices = _PriceBook(connection)
            overviews: dict = {}
            lines = []
            # Prüfbefund B6 (30. November 2026): Zeilenauswahl aus derselben Transaktion wie die Stückbestände.
            for line in self._overview_lines(connection, as_of):
                account = accounts.get(line.account_id)
                if (line.instrument_id not in funds or account is None or account.kind != "position" or line.value is None
                        or not RationalAmount(0) < RationalAmount.from_decimal(line.value.text)):
                    continue
                units, lots, start, estimate, distributions, reasons = self._advance_tax_inputs(
                    connection, prices, line.instrument_id, line.account_id, year, "EUR", until=as_of, overviews=overviews)
                reasons = list(reasons)
                if base_rate is None:
                    reasons.append(f"Basiszins {year} nicht gepflegt")
                upper = estimated = None
                if start is not None and distributions is not None and base_rate is not None:
                    rate_value = RationalAmount.from_decimal(base_rate.rate.text)
                    upper = advance_per_unit(start.price, None, rate_value, distributions)
                    if estimate is not None:
                        estimated = advance_per_unit(start.price, estimate.price, rate_value, distributions)
                weighted = weighted_units(units, lots, year) if units is not None and lots is not None else None
                upper_total = upper.advance * weighted if upper is not None and weighted is not None else None
                estimated_total = estimated.advance * weighted if estimated is not None and weighted is not None else None
                characteristic = self._fund_characteristic(connection, line.instrument_id, date(year + 1, 1, 1))
                if characteristic is None:
                    reasons.append("Teilfreistellungsquote nicht bestätigt")
                quota = characteristic.partial_exemption_rate if characteristic is not None else None
                quota_value = RationalAmount.from_decimal(quota.text) if quota is not None else None
                lines.append(AdvanceTaxForecastLine(
                    line.account_id, line.instrument_id, units, weighted, start.price if start else None,
                    start.day if start else None, estimate.price if estimate else None, estimate.day if estimate else None,
                    base_rate.rate if base_rate else None, distributions, upper_total, estimated_total, quota,
                    taxable_after_partial_exemption(upper_total, quota_value) if upper_total is not None and quota_value is not None else None,
                    taxable_after_partial_exemption(estimated_total, quota_value) if estimated_total is not None and quota_value is not None else None,
                    tuple(dict.fromkeys(reasons))))
        finally:
            connection.close()
        subjects = []
        assigned: dict[str, list[str]] = {}
        all_subjects = []
        cursor = None
        while True:
            page = self.list_tax_subjects(cursor)
            all_subjects.extend(page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        for subject in all_subjects:
            for account_id in subject.account_ids:
                assigned.setdefault(account_id, []).append(subject.tax_subject_id)
        depots_with_lines = {line.depot_account_id for line in lines}
        groups: dict[str | None, list[str]] = {}
        for depot_id in sorted(depots_with_lines):
            owners = assigned.get(depot_id, [])
            groups.setdefault(owners[0] if len(owners) == 1 else None, []).append(depot_id)
        by_id = {subject.tax_subject_id: subject for subject in all_subjects}

        def total(values):
            values = list(values)
            if not values or any(value is None for value in values):
                return None
            result = RationalAmount(0)
            for value in values:
                result = result + value
            return result

        for subject_id, depot_ids in sorted(groups.items(), key=lambda item: (item[0] is None, item[0] or "")):
            subject = by_id.get(subject_id)
            reasons = []
            members = [line for line in lines if line.depot_account_id in depot_ids]
            upper_taxable = total(line.upper_taxable for line in members)
            estimated_taxable = total(line.estimated_taxable for line in members)
            if any(line.upper_taxable is None for line in members):
                reasons.append("Mindestens ein Fonds ohne berechenbaren steuerpflichtigen Betrag")
            available = None
            if subject is None:
                reasons.append("Depot keinem oder mehreren Steuerbezügen zugeordnet")
            else:
                summary = self.get_tax_summary(subject.tax_subject_id, year + 1)
                available = summary.available if summary.order is not None else None
                if summary.order is None:
                    # Aufträge gelten weiter, bis ein neuerer Betrag erfasst wird. Für eine Prognose im Folgejahr
                    # daher den zuletzt erfassten, am Zufluss gültigen Auftrag fortschreiben.
                    order_connection = self.connect()
                    try:
                        carried = order_connection.execute(
                            "SELECT tax_year,valid_from,valid_to,amount_decimal FROM exemption_orders "
                            "WHERE tax_subject_id=? AND tax_year<? AND valid_from<=? AND (valid_to IS NULL OR valid_to>=?) "
                            "ORDER BY tax_year DESC,revision DESC LIMIT 1",
                            (subject.tax_subject_id, year + 1, date(year + 1, 1, 1).isoformat(),
                             date(year + 1, 1, 1).isoformat())).fetchone()
                    finally:
                        order_connection.close()
                    if carried is not None:
                        available = ExactValue(carried["amount_decimal"])
                        reasons.append(f"Freistellungsauftrag {carried['tax_year']} mangels neuerer Angabe für {year + 1} fortgeschrieben")
                    else:
                        reasons.append(f"Freistellungsauftrag {year + 1} nicht erfasst")
                elif available is None and not summary.consumptions:
                    # Vor dem Zufluss (erster Werktag des Folgejahres) ist der Auftrag des Zuflussjahres meist unberührt.
                    available = summary.order.amount
                    reasons.append(f"Freistellungsauftrag {year + 1} ohne belegten Verbrauch – voller Auftrag angesetzt")
                elif available is None:
                    reasons.append(f"Verfügbarer Freistellungsauftrag {year + 1} unbekannt")
            upper_tax = estimated_tax = estimated_capital_gains_tax = estimated_solidarity_surcharge = exemption_after_estimate = None
            if subject is not None and not subject.no_church_tax:
                reasons.append("Kirchensteuerpflicht: Satz nicht erfasst, erwartete Steuer unbekannt")
            elif available is not None:
                exemption = RationalAmount.from_decimal(available.text)
                upper_tax = expected_tax_without_church_tax(upper_taxable, exemption) if upper_taxable is not None else None
                estimated_tax = expected_tax_without_church_tax(estimated_taxable, exemption) if estimated_taxable is not None else None
                if estimated_taxable is not None:
                    remaining_exemption = exemption - estimated_taxable
                    exemption_after_estimate = remaining_exemption if RationalAmount(0) < remaining_exemption else RationalAmount(0)
                    taxable_after_exemption = estimated_taxable - exemption
                    if RationalAmount(0) < taxable_after_exemption:
                        estimated_capital_gains_tax = taxable_after_exemption * RationalAmount(1, 4)
                        estimated_solidarity_surcharge = estimated_capital_gains_tax * RationalAmount(55, 1000)
                    else:
                        estimated_capital_gains_tax = estimated_solidarity_surcharge = RationalAmount(0)
            cash_accounts = tuple(sorted({accounts[depot].reference_account_id for depot in depot_ids
                                          if depot in accounts and accounts[depot].reference_account_id}))
            if not cash_accounts:
                reasons.append("Kein Referenzkonto: Belastung unbekannt (bei FNZ Verkauf von Fondsanteilen)")
            subjects.append(AdvanceTaxForecastSubject(
                subject_id, subject.bank_owner_context if subject else "ohne eindeutigen Steuerbezug", tuple(depot_ids),
                upper_taxable, estimated_taxable, available, upper_tax, estimated_tax, estimated_capital_gains_tax,
                estimated_solidarity_surcharge, exemption_after_estimate, cash_accounts, tuple(reasons)))
        return AdvanceTaxForecast(year, year + 1, as_of, tuple(lines), tuple(subjects), revision)

    def recalculate_advance_tax(self, tax_year: int):
        """V10-219: Rückrechnung aller belegten Vorabpauschalen mit Zufluss im Steuerjahr (Kalenderjahr = Zuflussjahr − 1)."""
        from portman_v10.application.advance_tax import (
            advance_per_unit, compare, taxable_after_partial_exemption, weighted_units)
        from portman_v10.application.contracts import AdvanceTaxCheck, AdvanceTaxRecalculation
        from portman_v10.infrastructure.performance_bridge import _PriceBook
        rates = {rate.tax_year: rate for rate in self.list_base_rates()}
        self.repair_stale_balance_index()
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            self._require_current_balance_index(connection, revision)
            prices = _PriceBook(connection)
            overviews: dict = {}
            checks = []
            for row in connection.execute(
                    "SELECT * FROM instrument_tax_notices WHERE tax_year=? ORDER BY accrual_date,notice_id", (tax_year,)).fetchall():
                accrual = date.fromisoformat(row["accrual_date"])
                year = accrual.year - 1
                details = {item.get("kind"): item for item in json.loads(row["components_json"]) if item.get("category") == "tax_detail"}
                stated_advance = (details.get("advance_before_partial_exemption") or {}).get("amount")
                stated_taxable = ((details.get("assessment_basis") or {}).get("amount")
                                  or (details.get("taxable_amount") or {}).get("amount"))
                currency = next((item.get("currency") for item in details.values() if item.get("currency")), None) or "EUR"
                reasons: list[str] = []
                depot_id = row["depot_account_id"]
                units = lots = start = end = distributions = None
                if depot_id is None:
                    reasons.append("Depot der Mitteilung nicht zugeordnet")
                else:
                    units, lots, start, end, distributions, found = self._advance_tax_inputs(
                        connection, prices, row["instrument_id"], depot_id, year, currency, overviews=overviews)
                    reasons.extend(found)
                base_rate = rates.get(year)
                if base_rate is None:
                    reasons.append(f"Basiszins {year} nicht gepflegt")
                per_unit = None
                if start is not None and end is not None and distributions is not None and base_rate is not None:
                    per_unit = advance_per_unit(start.price, end.price, RationalAmount.from_decimal(base_rate.rate.text), distributions)
                weighted = weighted_units(units, lots, year) if units is not None and lots is not None else None
                advance = per_unit.advance * weighted if per_unit is not None and weighted is not None else None
                characteristic = self._fund_characteristic(connection, row["instrument_id"], accrual)
                if characteristic is None:
                    reasons.append("Teilfreistellungsquote nicht bestätigt")
                rate = characteristic.partial_exemption_rate if characteristic is not None else None
                taxable = (taxable_after_partial_exemption(advance, RationalAmount.from_decimal(rate.text))
                           if advance is not None and rate is not None else None)
                advance_difference, advance_status = compare(advance, stated_advance)
                taxable_difference, taxable_status = compare(taxable, stated_taxable)
                status = advance_status if advance_status != "unknown" else taxable_status
                if stated_advance is None and stated_taxable is None:
                    reasons.append("Beleg nennt weder Vorabpauschale noch Bemessungsgrundlage")
                implied = None
                if (stated_advance is not None and per_unit is not None and weighted is not None and RationalAmount(0) < weighted
                        and distributions == RationalAmount(0) and RationalAmount(0) < per_unit.advance
                        and per_unit.advance == per_unit.base_yield):
                    # Ungedeckelt ohne Ausschüttung gilt Vorabpauschale = Kurs × Basiszins × 0,7 × gewichtete Stücke.
                    implied = RationalAmount.from_decimal(stated_advance) / (
                        weighted * RationalAmount.from_decimal(base_rate.rate.text) * RationalAmount(7, 10))
                checks.append(AdvanceTaxCheck(
                    row["notice_id"], row["document_id"], row["instrument_id"], depot_id, year, accrual, currency,
                    units, weighted, start.price if start else None, start.day if start else None,
                    end.price if end else None, end.day if end else None, base_rate.rate if base_rate else None,
                    distributions, per_unit.base_yield if per_unit else None, per_unit.cap if per_unit else None,
                    per_unit.advance if per_unit else None, advance, rate, taxable,
                    ExactValue(stated_advance) if stated_advance is not None else None,
                    ExactValue(stated_taxable) if stated_taxable is not None else None,
                    advance_difference, taxable_difference, status, tuple(dict.fromkeys(reasons)), implied))
        finally:
            connection.close()
        return AdvanceTaxRecalculation(tax_year, tuple(checks), revision)

    def suggest_fund_characteristic(self, instrument_id: str, as_of: date):
        """V10-217: Teilfreistellungsquote aus Vorabpauschalen und Steuermitteilungen des Fonds vorschlagen (nur lesend)."""
        from portman_v10.application.fund_characteristics import evidence_from_components, suggest
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            if connection.execute("SELECT 1 FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument nicht gefunden")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            kinds = ("partial_exemption_rate", "advance_before_partial_exemption", "assessment_basis")
            evidence = []
            for row in connection.execute(
                    "SELECT document_id,accrual_date,components_json FROM instrument_tax_notices WHERE instrument_id=? "
                    "AND accrual_date<=? ORDER BY accrual_date,notice_id", (instrument_id, as_of.isoformat())):
                components = tuple((item.get("kind"), item.get("amount")) for item in json.loads(row["components_json"])
                                   if item.get("category") == "tax_detail" and item.get("kind") in kinds)
                found = evidence_from_components(row["document_id"], date.fromisoformat(row["accrual_date"]), components)
                if found is not None:
                    evidence.append(found)
            # Steuermitteilungen zu Buchungen (z. B. Investment-Ausschüttung) tragen den Satz als Bestandteil „other“.
            events = connection.execute(
                "SELECT DISTINCT e.event_id,e.booking_date FROM events e WHERE e.booking_date<=? AND e.event_id IN ("
                "SELECT event_id FROM positions WHERE instrument_id=? UNION "
                "SELECT event_id FROM event_instrument_attributions WHERE instrument_id=?) AND EXISTS ("
                "SELECT 1 FROM event_components c WHERE c.event_id=e.event_id AND c.component_type='other' "
                "AND c.component_subtype IN (?,?,?)) ORDER BY e.booking_date,e.event_id",
                (as_of.isoformat(), instrument_id, instrument_id, *kinds)).fetchall()
            for event in events:
                document = connection.execute(
                    "SELECT document_id FROM event_documents WHERE event_id=? ORDER BY source_role DESC,document_id LIMIT 1",
                    (event["event_id"],)).fetchone()
                if document is None:
                    continue
                components = tuple((row[0], row[1]) for row in connection.execute(
                    "SELECT component_subtype,amount_decimal FROM event_components WHERE event_id=? AND component_type='other' "
                    "AND component_subtype IN (?,?,?)", (event["event_id"], *kinds)))
                found = evidence_from_components(document[0], date.fromisoformat(event["booking_date"]), components)
                if found is not None:
                    evidence.append(found)
        finally:
            connection.close()
        return suggest(instrument_id, evidence, self.get_fund_characteristic(instrument_id, as_of), revision)

    def save_market_price(self, value: MarketPriceInput) -> MarketPrice:
        with self.transaction() as connection:
            if connection.execute("SELECT 1 FROM instruments WHERE instrument_id=?", (value.instrument_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument für Kurs nicht gefunden")
            existing = connection.execute(
                "SELECT * FROM market_prices WHERE instrument_id=? AND as_of=? AND source=?",
                (value.instrument_id, value.as_of.isoformat(), value.source.strip()),
            ).fetchone()
            price_id = existing["price_id"] if existing else uuid4().hex
            before = dict(existing) if existing else None
            revision = existing["revision"] + 1 if existing else 1
            connection.execute(
                "INSERT INTO market_prices(price_id,instrument_id,as_of,price_decimal,currency,source,fetched_at,completeness,revision) "
                "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(instrument_id,as_of,source) DO UPDATE SET "
                "price_decimal=excluded.price_decimal,currency=excluded.currency,fetched_at=excluded.fetched_at,"
                "completeness=excluded.completeness,revision=excluded.revision",
                (price_id,value.instrument_id,value.as_of.isoformat(),self._decimal(value.price),value.currency.strip().upper(),
                 value.source.strip(),value.fetched_at,value.completeness,revision),
            )
            data_revision = self._bump_metadata_revision(connection)
            after = dict(connection.execute("SELECT * FROM market_prices WHERE price_id=?", (price_id,)).fetchone())
            self._record_manual_change(connection, data_revision, "market_price", price_id,
                                       "update" if before else "create", before, after)
            return MarketPrice(price_id,value.instrument_id,value.as_of,value.price,value.currency.strip().upper(),
                               value.source.strip(),value.fetched_at,value.completeness,revision)

    def save_market_prices(self, values: tuple[MarketPriceInput, ...]) -> int:
        """Kursverlauf (Nutzerentscheidung 9. Dezember 2026): viele Kurse in einer Transaktion mit einer Datenrevision
        speichern; gleiche Regeln und Änderungsprotokoll wie ``save_market_price``. Liefert die Zahl geänderter Kurse
        (unveränderte Kurse zählen nicht und erzeugen keinen Protokolleintrag)."""
        if not values:
            return 0
        changed = 0
        with self.transaction() as connection:
            known = {row[0] for row in connection.execute("SELECT instrument_id FROM instruments")}
            data_revision = None
            for value in values:
                if value.instrument_id not in known:
                    raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument für Kurs nicht gefunden")
                source = value.source.strip()
                currency = value.currency.strip().upper()
                price = self._decimal(value.price)
                existing = connection.execute(
                    "SELECT * FROM market_prices WHERE instrument_id=? AND as_of=? AND source=?",
                    (value.instrument_id, value.as_of.isoformat(), source),
                ).fetchone()
                if (existing is not None and existing["price_decimal"] == price and existing["currency"] == currency
                        and existing["completeness"] == value.completeness):
                    continue
                price_id = existing["price_id"] if existing else uuid4().hex
                connection.execute(
                    "INSERT INTO market_prices(price_id,instrument_id,as_of,price_decimal,currency,source,fetched_at,completeness,revision) "
                    "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(instrument_id,as_of,source) DO UPDATE SET "
                    "price_decimal=excluded.price_decimal,currency=excluded.currency,fetched_at=excluded.fetched_at,"
                    "completeness=excluded.completeness,revision=excluded.revision",
                    (price_id, value.instrument_id, value.as_of.isoformat(), price, currency, source, value.fetched_at,
                     value.completeness, existing["revision"] + 1 if existing else 1),
                )
                if data_revision is None:
                    data_revision = self._bump_metadata_revision(connection)
                after = dict(connection.execute("SELECT * FROM market_prices WHERE price_id=?", (price_id,)).fetchone())
                self._record_manual_change(connection, data_revision, "market_price", price_id,
                                           "update" if existing else "create", dict(existing) if existing else None, after)
                changed += 1
        return changed

    def instrument_holding_spans(self, account_ids: tuple[str, ...] = ()) -> dict[str, tuple[date, date | None]]:
        """Erster und letzter Tag mit Bestand je Wertpapier in Depots (Bestandsindex und Reports; leer = alle Depots).

        Letzter Tag ``None``: am letzten bekannten Stand noch im Bestand. Für den Kursverlauf (Abrufzeitraum)."""
        connection = self.connect()
        try:
            marks = ",".join("?" for _ in account_ids)
            depot_filter = f" AND a.account_id IN ({marks})" if account_ids else ""
            points: dict[str, dict[date, bool]] = {}
            for row in connection.execute(
                    "SELECT b.instrument_id,b.as_of,b.value_decimal,b.value_rational,b.completeness FROM balance_index b "
                    "JOIN accounts a ON a.account_id=b.account_id WHERE a.kind='position' AND b.instrument_id IS NOT NULL"
                    + depot_filter.replace("a.account_id", "b.account_id"), account_ids):
                quantity = self._index_quantity(row)
                held = quantity is None or quantity.numerator != 0
                days = points.setdefault(row["instrument_id"], {})
                days[date.fromisoformat(row["as_of"])] = days.get(date.fromisoformat(row["as_of"]), False) or held
            for row in connection.execute(
                    "SELECT p.instrument_id,s.as_of,p.quantity_decimal FROM depot_report_positions p "
                    "JOIN depot_report_snapshots s ON s.report_id=p.report_id JOIN accounts a ON a.account_id=s.depot_account_id "
                    "WHERE p.instrument_id IS NOT NULL" + depot_filter, account_ids):
                held = row["quantity_decimal"] is None or Decimal(row["quantity_decimal"]) != 0
                days = points.setdefault(row["instrument_id"], {})
                day = date.fromisoformat(row["as_of"])
                days[day] = days.get(day, False) or held
        finally:
            connection.close()
        spans = {}
        for instrument_id, days in points.items():
            held_days = [day for day, held in days.items() if held]
            if not held_days:
                continue
            last_day = max(days)
            spans[instrument_id] = (min(held_days), None if days[last_day] else last_day)
        return spans

    def instrument_split_steps(self, instrument_id: str) -> tuple[tuple[date, Decimal | None], ...]:
        """Gebuchte Splits und Zusammenlegungen eines Wertpapiers: je Tag das Verhältnis neue ÷ alte Stücke (über alle
        Vorgänge des Tages je Depot multipliziert). ``None``, wenn Depots am selben Tag Verschiedenes buchen."""
        connection = self.connect()
        try:
            rows = connection.execute(
                "SELECT e.event_id,e.booking_date,p.account_id,p.quantity_decimal FROM events e JOIN positions p ON p.event_id=e.event_id "
                "WHERE e.kind IN ('capital_split','capital_reverse_split') AND p.instrument_id=? AND p.quantity_decimal IS NOT NULL",
                (instrument_id,)).fetchall()
        finally:
            connection.close()
        legs: dict[tuple[str, str, str], list[Decimal]] = {}
        for row in rows:
            legs.setdefault((row["booking_date"], row["account_id"], row["event_id"]), []).append(Decimal(row["quantity_decimal"]))
        per_day: dict[date, dict[str, Decimal | None]] = {}
        for (day_text, account_id, _event_id), quantities in legs.items():
            old = -sum((value for value in quantities if value < 0), Decimal(0))
            new = sum((value for value in quantities if value > 0), Decimal(0))
            ratio = new / old if old > 0 and new > 0 else None
            accounts = per_day.setdefault(date.fromisoformat(day_text), {})
            if account_id in accounts:
                previous = accounts[account_id]
                accounts[account_id] = previous * ratio if previous is not None and ratio is not None else None
            else:
                accounts[account_id] = ratio
        result = []
        for day in sorted(per_day):
            values = set(per_day[day].values())
            result.append((day, values.pop() if len(values) == 1 else None))
        return tuple(result)

    def instrument_report_prices(self, instrument_id: str) -> tuple[tuple[date, Decimal, str], ...]:
        """Gedruckte Reportkurse eines Wertpapiers (Kursdatum, sonst Stichtag) zur Plausibilitätsprüfung abgerufener Kurse."""
        connection = self.connect()
        try:
            rows = connection.execute(
                "SELECT COALESCE(p.price_date,s.as_of) day,p.price_decimal,p.price_currency FROM depot_report_positions p "
                "JOIN depot_report_snapshots s ON s.report_id=p.report_id WHERE p.instrument_id=? AND p.price_decimal IS NOT NULL "
                "AND p.price_currency IS NOT NULL", (instrument_id,)).fetchall()
        finally:
            connection.close()
        return tuple(sorted((date.fromisoformat(row["day"]), Decimal(row["price_decimal"]), row["price_currency"].upper())
                            for row in rows if Decimal(row["price_decimal"]) > 0))

    def get_market_values(self, as_of: date, account_ids: tuple[str, ...] = ()) -> MarketValueReport:
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            data_revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if account_ids:
                marks = ",".join("?" for _ in account_ids)
                found = {row[0] for row in connection.execute(
                    f"SELECT account_id FROM accounts WHERE account_id IN ({marks})", account_ids)}
                if found != set(account_ids):
                    raise ApplicationError(ErrorCode.NOT_FOUND, "Mindestens ein Konto für die Marktwertabfrage wurde nicht gefunden")
            clauses = ["b.as_of<=?", "b.instrument_id IS NOT NULL"]
            params: list[object] = [as_of.isoformat()]
            if account_ids:
                clauses.append(f"b.account_id IN ({','.join('?' for _ in account_ids)})")
                params.extend(account_ids)
            rows = connection.execute(
                "WITH latest AS (SELECT b.*,ROW_NUMBER() OVER(PARTITION BY b.account_id,b.asset_key ORDER BY b.as_of DESC) AS row_number "
                "FROM balance_index b WHERE " + " AND ".join(clauses) + ") "
                "SELECT instrument_id,value_decimal,completeness FROM latest WHERE row_number=1 ORDER BY instrument_id,account_id",
                tuple(params),
            ).fetchall()
            quantities: dict[str, list[sqlite3.Row]] = {}
            for row in rows:
                quantities.setdefault(row["instrument_id"], []).append(row)
            lines = []
            for instrument_id, balance_rows in sorted(quantities.items()):
                balance_statuses = {row["completeness"] for row in balance_rows}
                quantity_complete = balance_statuses == {"complete"} and all(row["value_decimal"] is not None for row in balance_rows)
                quantity = ExactValue(sum_decimal_text([row["value_decimal"] for row in balance_rows])) if quantity_complete else None
                price_rows = connection.execute(
                    "SELECT as_of,price_decimal,currency,source,completeness FROM market_prices "
                    "WHERE instrument_id=? AND as_of=(SELECT MAX(as_of) FROM market_prices WHERE instrument_id=? AND as_of<=?) "
                    "ORDER BY source", (instrument_id,instrument_id,as_of.isoformat()),
                ).fetchall()
                price = None
                price_as_of = None
                currency = None
                value_total = None
                sources = tuple(row["source"] for row in price_rows)
                if not quantity_complete:
                    completeness = "incomplete" if "incomplete" in balance_statuses else "unknown"
                elif not price_rows or any(row["price_decimal"] is None or row["completeness"] == "unknown" for row in price_rows):
                    completeness = "unknown"
                else:
                    signatures = {(row["price_decimal"],row["currency"]) for row in price_rows}
                    if len(signatures) != 1:
                        completeness = "incomplete"
                    else:
                        price_text, currency = next(iter(signatures))
                        price_as_of = date.fromisoformat(price_rows[0]["as_of"])
                        price = ExactValue(price_text)
                        completeness = "complete" if all(row["completeness"] == "complete" for row in price_rows) else "incomplete"
                        value_total = RationalAmount.from_decimal(quantity.text) * RationalAmount.from_decimal(price.text)
                lines.append(MarketValueLine(instrument_id,quantity,price,price_as_of,currency,value_total,completeness,sources))
            return MarketValueReport(as_of,tuple(lines),data_revision)
        finally:
            connection.close()

    def save_exchange_rate(self, value: ExchangeRateInput) -> ExchangeRate:
        base, quote = value.base_currency.strip().upper(), value.quote_currency.strip().upper()
        source = value.source.strip()
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM exchange_rates WHERE base_currency=? AND quote_currency=? AND as_of=? AND source=?",
                (base,quote,value.as_of.isoformat(),source),
            ).fetchone()
            rate_id = existing["rate_id"] if existing else uuid4().hex
            before = dict(existing) if existing else None
            revision = existing["revision"] + 1 if existing else 1
            connection.execute(
                "INSERT INTO exchange_rates(rate_id,base_currency,quote_currency,as_of,rate_decimal,source,fetched_at,completeness,revision) "
                "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(base_currency,quote_currency,as_of,source) DO UPDATE SET "
                "rate_decimal=excluded.rate_decimal,fetched_at=excluded.fetched_at,completeness=excluded.completeness,revision=excluded.revision",
                (rate_id,base,quote,value.as_of.isoformat(),self._decimal(value.rate),source,value.fetched_at,value.completeness,revision),
            )
            data_revision = self._bump_metadata_revision(connection)
            after = dict(connection.execute("SELECT * FROM exchange_rates WHERE rate_id=?", (rate_id,)).fetchone())
            self._record_manual_change(connection,data_revision,"exchange_rate",rate_id,"update" if before else "create",before,after)
            return ExchangeRate(rate_id,base,quote,value.as_of,value.rate,source,value.fetched_at,value.completeness,revision)

    @staticmethod
    def _exchange_rate_from_row(row: sqlite3.Row) -> ExchangeRate:
        return ExchangeRate(row["rate_id"],row["base_currency"],row["quote_currency"],date.fromisoformat(row["as_of"]),
                            ExactValue(row["rate_decimal"]),row["source"],row["fetched_at"],row["completeness"],row["revision"])

    def get_exchange_rate(self, rate_id: str) -> ExchangeRate:
        connection = self.connect()
        try:
            row = connection.execute("SELECT * FROM exchange_rates WHERE rate_id=?", (rate_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Wechselkurs nicht gefunden")
            return self._exchange_rate_from_row(row)
        finally:
            connection.close()

    def convert_currency(self, value: CurrencyConversionInput) -> CurrencyConversion:
        from_currency, to_currency = value.from_currency.strip().upper(), value.to_currency.strip().upper()
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            data_revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if data_revision != value.expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Wechselkursbestand wurde geändert; bitte neu prüfen")
            row = connection.execute("SELECT * FROM exchange_rates WHERE rate_id=?", (value.rate_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Wechselkurs nicht gefunden")
            if row["completeness"] != "complete":
                raise ApplicationError(ErrorCode.INCOMPLETE_RESULT, "Unvollständiger Wechselkurs kann nicht zur Umrechnung verwendet werden")
            rate = self._exchange_rate_from_row(row)
            amount = RationalAmount.from_decimal(value.amount.text)
            if (from_currency,to_currency) == (rate.base_currency,rate.quote_currency):
                converted = amount * RationalAmount.from_decimal(rate.rate.text)
            elif (from_currency,to_currency) == (rate.quote_currency,rate.base_currency):
                converted = amount / RationalAmount.from_decimal(rate.rate.text)
            else:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Ausgewählter Wechselkurs passt nicht zur angeforderten Währungsrichtung")
            return CurrencyConversion(value.amount,converted,from_currency,to_currency,rate.rate_id,rate.rate,
                                      rate.as_of,rate.source,True,data_revision)
        finally:
            connection.close()

    def save_instrument(self, value: InstrumentInput, expected_revision: int | None = None) -> Instrument:
        instrument_id = value.instrument_id or uuid4().hex
        with self.transaction() as connection:
            existing = connection.execute("SELECT * FROM instruments WHERE instrument_id = ?", (instrument_id,)).fetchone()
            before = self._instrument_audit_state(connection, instrument_id)
            if value.instrument_id is not None and existing is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument nicht gefunden")
            if value.instrument_id is None and expected_revision is not None:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Neues Instrument darf keine erwartete Revision haben")
            if existing is None and expected_revision is not None:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Neues Instrument darf keine erwartete Revision haben")
            if existing is not None and expected_revision != existing["revision"]:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Instrument-Revision ist veraltet")
            revision = existing["revision"] + 1 if existing else 1
            if existing is None:
                connection.execute("INSERT INTO instruments(instrument_id, name, asset_type, revision) VALUES (?, ?, ?, ?)", (instrument_id, value.name, value.asset_type, revision))
            else:
                connection.execute("UPDATE instruments SET name=?, asset_type=?, revision=? WHERE instrument_id=?", (value.name, value.asset_type, revision, instrument_id))
            connection.execute("DELETE FROM instrument_identifiers WHERE instrument_id = ?", (instrument_id,))
            identifiers = list(value.identifiers)
            if value.isin:
                identifiers.append(InstrumentIdentifier("instrument", "ISIN", "standard", value.isin))
            if value.wkn:
                identifiers.append(InstrumentIdentifier("instrument", "WKN", "standard", value.wkn))
            connection.executemany("INSERT INTO instrument_identifiers(identifier_id, instrument_id, provider, identifier_type, context, value) VALUES (?, ?, ?, ?, ?, ?)", ((uuid4().hex, instrument_id, item.provider, item.identifier_type, item.context, item.value) for item in identifiers))
            data_revision = self._bump_metadata_revision(connection)
            self._record_manual_change(connection, data_revision, "instrument", instrument_id, "update" if before else "create",
                                       before, self._instrument_audit_state(connection, instrument_id))
            row = connection.execute("SELECT * FROM instruments WHERE instrument_id = ?", (instrument_id,)).fetchone()
            return self._instrument_from_row(connection, row)

    def record_opening(self, value: OpeningBalanceInput) -> OpeningBalance:
        event_id = f"opening-event-{value.opening_id}"
        position_id = f"opening-position-{value.opening_id}"
        has_quantity = value.quantity is not None and compare_decimal_text(value.quantity.text, "0") > 0
        lot_id = f"opening-lot-{value.opening_id}" if value.instrument_id is not None and has_quantity else None
        money = value.currency is not None
        with self.transaction() as connection:
            account = connection.execute("SELECT kind, currency FROM accounts WHERE account_id = ?", (value.account_id,)).fetchone()
            if account is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Eröffnungskonto nicht gefunden")
            if money and (account["kind"] != "cash" or account["currency"] != value.currency):
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Geld-Eröffnung muss zur Kontowährung passen")
            if not money and account["kind"] != "position":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Mengen-Eröffnung benötigt ein Bestandskonto")
            if not money and connection.execute("SELECT 1 FROM instruments WHERE instrument_id = ?", (value.instrument_id,)).fetchone() is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Eröffnungsinstrument nicht gefunden")
            event = EventInput(event_id, "opening_balance", value.effective_date, "complete", value.note)
            position = PositionInput(position_id, value.account_id, value.effective_date, currency=value.currency, amount=value.amount, instrument_id=value.instrument_id, quantity=value.quantity)
            connection.execute("INSERT INTO events(event_id, kind, booking_date, original_text, completeness, revision) VALUES (?, ?, ?, ?, ?, 1)", (event.event_id, event.kind, event.booking_date.isoformat(), event.original_text, event.completeness))
            connection.execute("INSERT INTO positions(position_id, event_id, account_id, currency, amount_decimal, instrument_id, quantity_decimal, effective_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (position.position_id, event.event_id, position.account_id, position.currency, self._decimal(position.amount), position.instrument_id, self._decimal(position.quantity), position.effective_date.isoformat()))
            if not money and lot_id is not None:
                connection.execute("INSERT INTO acquisition_lots(lot_id, instrument_id, account_id, original_quantity_decimal, acquired_on, original_cost_decimal, cost_currency) VALUES (?, ?, ?, ?, ?, ?, ?)", (lot_id, value.instrument_id, value.account_id, self._decimal(value.quantity), self._date(value.acquired_on), self._decimal(value.acquisition_cost), value.cost_currency))
            basis = "not_applicable" if money or not has_quantity else "known" if value.acquisition_cost is not None else "unknown"
            connection.execute("INSERT INTO opening_entries(opening_id, event_id, position_id, opening_kind, effective_date, cost_basis_status, lot_id, note, source_kind, history_scope) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'manual', 'starting_balance')", (value.opening_id, event_id, position_id, "money" if money else "quantity", value.effective_date.isoformat(), basis, lot_id, value.note))
            if money:
                # Manuelle Eröffnung hat Vorrang vor dem Alten Saldo laut Finanzreport.
                self._refresh_report_openings(connection, {(value.account_id, value.currency)}, datetime.now().astimezone().isoformat())
            revision = self._bump_metadata_revision(connection, refresh_index_revision=False)
            asset_key = f"CURRENCY:{value.currency}" if money else f"INSTRUMENT:{value.instrument_id}"
            self._refresh_balance_index_assets(connection, ((value.account_id, asset_key, value.currency, value.instrument_id),), revision)
            self._record_manual_change(connection, revision, "opening", value.opening_id, "create", None, {
                "account_id": value.account_id, "effective_date": value.effective_date.isoformat(), "currency": value.currency,
                "amount": self._decimal(value.amount), "instrument_id": value.instrument_id, "quantity": self._decimal(value.quantity),
                "acquired_on": self._date(value.acquired_on), "acquisition_cost": self._decimal(value.acquisition_cost),
                "cost_currency": value.cost_currency, "note": value.note,
            })
            return OpeningBalance(value.opening_id, event_id, position_id, lot_id, value.account_id, value.effective_date, value.amount, value.quantity, value.currency, value.instrument_id, basis, value.acquired_on, value.acquisition_cost, value.cost_currency, value.note, "manual", "starting_balance")

    def apply_corporate_action(self, value: CorporateActionInput, expected_data_revision: int | None = None,
                               origin: tuple[str, str | None] | tuple[str, str | None, str, str | None] | None = None
                               ) -> CorporateActionReport:
        """Speichert eine geldneutrale Kapitalmaßnahme inkl. exakter Lotkosten.

        ``origin`` (Parserauftrag 4.54): (Eintrag in ``document_corporate_actions``, Beleg) – die Maßnahme stammt aus einem
        übernommenen Beleg; sie wird mit ihm verknüpft und nur über die Rücknahme des Imports entfernt. Beim Umtausch
        (4.59) folgen Eintrag und Beleg des Gegenbelegs (Ausgang); die Paarung entsteht in derselben Transaktion wie die
        Buchung (Prüfbefund N3), damit kein gebuchter Eingang mit ungepaartem Ausgang zurückbleibt."""
        kinds = {"split", "reverse_split", "exchange", "merger", "spin_off"}
        if not isinstance(value, CorporateActionInput):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kapitalmaßnahme hat den falschen Vertragstyp")
        if value.kind not in kinds or not value.event_id.strip() or not value.description.strip():
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kapitalmaßnahme oder Beschreibung ist ungültig")
        if compare_decimal_text(value.source_quantity.text, "0") <= 0 or compare_decimal_text(value.destination_quantity.text, "0") <= 0:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kapitalmaßnahmen benötigen positive Quell- und Zielmengen")
        if value.kind in {"split", "reverse_split"} and value.source_instrument_id != value.destination_instrument_id:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Split und Reverse-Split behalten dasselbe Instrument")
        if value.kind != "spin_off" and value.spin_off_cost_fractions:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kostenanteile sind ausschließlich für Spin-offs zulässig")
        if value.kind == "spin_off" and value.source_instrument_id == value.destination_instrument_id:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Spin-off benötigt ein anderes Zielinstrument")
        fraction_map = dict(value.spin_off_cost_fractions)
        if len(fraction_map) != len(value.spin_off_cost_fractions):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Spin-off-Kostenanteile dürfen nicht doppelt sein")
        if any(fraction < RationalAmount(0) or RationalAmount(1) < fraction for fraction in fraction_map.values()):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Spin-off-Kostenanteil muss zwischen 0 und 1 liegen")

        with self.transaction() as connection:
            current_revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if expected_data_revision is not None and current_revision != expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Kapitalmaßnahme neu prüfen")
            if connection.execute("SELECT 1 FROM events WHERE event_id=?", (value.event_id,)).fetchone():
                raise ApplicationError(ErrorCode.POSSIBLE_DUPLICATE, "Kapitalmaßnahmen-ID ist bereits vergeben")
            account_rows = connection.execute(
                "SELECT account_id,kind FROM accounts WHERE account_id IN (?,?)",
                (value.source_account_id, value.destination_account_id)).fetchall()
            accounts = {row["account_id"]: row["kind"] for row in account_rows}
            if accounts.get(value.source_account_id) != "position" or accounts.get(value.destination_account_id) != "position":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kapitalmaßnahmen benötigen Bestandskonten")
            for instrument_id in {value.source_instrument_id, value.destination_instrument_id}:
                if connection.execute("SELECT 1 FROM instruments WHERE instrument_id=?", (instrument_id,)).fetchone() is None:
                    raise ApplicationError(ErrorCode.NOT_FOUND, "Instrument der Kapitalmaßnahme nicht gefunden")

            # Zielanker aus Fusion/Umtausch (Bestand des neuen Wertpapiers) sind keine Rücksetzung der Quelle.
            reset_row = connection.execute(
                "SELECT r.event_id,r.effective_date,r.residual_quantity FROM corporate_action_resets r JOIN events e ON e.event_id=r.event_id "
                "WHERE r.account_id=? AND r.instrument_id=? AND r.effective_date<=? AND NOT (e.kind IN ('capital_exchange','capital_merger') "
                "AND EXISTS (SELECT 1 FROM positions d WHERE d.position_id=r.event_id||':destination' AND d.instrument_id=r.instrument_id "
                "AND d.account_id=r.account_id)) ORDER BY r.effective_date DESC LIMIT 1",
                (value.source_account_id,value.source_instrument_id,value.effective_date.isoformat())).fetchone()
            later_action = connection.execute(
                "SELECT event_id,effective_date FROM corporate_action_resets WHERE account_id=? AND instrument_id=? "
                "AND effective_date>? ORDER BY effective_date LIMIT 1",
                (value.source_account_id,value.source_instrument_id,value.effective_date.isoformat())).fetchone()
            if later_action:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Rückdatierte Kapitalmaßnahmen vor späteren Maßnahmen müssen chronologisch neu aufgebaut werden")
            source_rows = connection.execute(
                "SELECT l.*, p.effective_date FROM acquisition_lots l LEFT JOIN positions p ON p.position_id=l.origin_position_id "
                "WHERE l.account_id=? AND l.instrument_id=? AND (p.effective_date IS NULL OR p.effective_date<=?) "
                "ORDER BY COALESCE(l.acquired_on,'9999-12-31'),l.lot_id",
                (value.source_account_id, value.source_instrument_id, value.effective_date.isoformat())).fetchall()
            prior_actions = connection.execute(
                "SELECT s.source_position_id,s.allocation_quantity FROM corporate_action_lot_sources s "
                "JOIN events e ON e.event_id=s.event_id WHERE s.account_id=? AND s.instrument_id=? AND e.kind<>'capital_spin_off'",
                (value.source_account_id,value.source_instrument_id)).fetchall()
            if value.kind in {"split", "reverse_split"} and value.source_account_id != value.destination_account_id:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Split und Reverse-Split müssen im selben Depot erfolgen")
            if value.kind in {"exchange", "merger", "spin_off"} and value.source_account_id != value.destination_account_id:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Instrumentmaßnahmen müssen innerhalb desselben Depots erfolgen")
            allocations = connection.execute(
                "SELECT la.lot_id,la.quantity_decimal,la.event_id FROM lot_allocations la JOIN events e ON e.event_id=la.event_id "
                "WHERE la.source_account_id=? AND e.booking_date<=? AND e.kind<>'capital_spin_off' AND la.lot_id IN "
                "(SELECT lot_id FROM acquisition_lots WHERE account_id=? AND instrument_id=?)",
                (value.source_account_id,value.effective_date.isoformat(),value.source_account_id, value.source_instrument_id)).fetchall()
            allocated_by_lot: dict[str, str] = {}
            for item in allocations:
                allocated_by_lot[item["lot_id"]] = sum_decimal_text((allocated_by_lot.get(item["lot_id"], "0"), item["quantity_decimal"]))
            sold_by_lot: dict[str, str] = {}
            if source_rows:
                lot_marks = ",".join("?" for _ in source_rows)
                for item in connection.execute(
                    "SELECT c.lot_id,portman_sum_decimal(c.quantity_decimal) sold FROM lot_quantity_consumptions c "
                    "JOIN positions p ON p.position_id=c.position_id WHERE p.effective_date<=? "
                    f"AND c.lot_id IN ({lot_marks}) GROUP BY c.lot_id",
                    (value.effective_date.isoformat(), *(row["lot_id"] for row in source_rows)),
                ):
                    sold_by_lot[item["lot_id"]] = item["sold"]
            action_consumed: dict[str, str] = {}
            for item in (() if reset_row else prior_actions):
                if item["source_position_id"].startswith("legacy-lot:"):
                    legacy_lot_id = item["source_position_id"].removeprefix("legacy-lot:")
                    action_consumed[legacy_lot_id] = sum_decimal_text((action_consumed.get(legacy_lot_id,"0"),item["allocation_quantity"]))
                else:
                    action_consumed[item["source_position_id"]] = sum_decimal_text((action_consumed.get(item["source_position_id"],"0"),item["allocation_quantity"]))
            remaining = []
            for lot in source_rows:
                if lot["origin_position_id"] is None and lot["lot_id"].startswith("opening-lot-"):
                    opening_key = lot["lot_id"].removeprefix("opening-lot-")
                    opening_row = connection.execute("SELECT position_id FROM opening_entries WHERE opening_id=?", (opening_key,)).fetchone()
                    if opening_row:
                        lot = dict(lot)
                        lot["origin_position_id"] = opening_row["position_id"]
                qty = sum_decimal_text((lot["original_quantity_decimal"], "-" + allocated_by_lot.get(lot["lot_id"], "0"),
                                        "-" + action_consumed.get(lot["origin_position_id"] or lot["lot_id"], "0"),
                                        "-" + sold_by_lot.get(lot["lot_id"], "0")))
                if compare_decimal_text(qty, "0") > 0:
                    remaining.append((lot, qty))
            available = sum_decimal_text([quantity for _lot, quantity in remaining]) if remaining else "0"
            uncovered = "0"
            # 4.54: Split/Reverse-Split wie Fusion/Umtausch auch über den bekannten Bestand ohne (vollständige) Tranchen;
            # Spin-off (Nutzerentscheidung 24. November 2026) nur ganz ohne Tranchen – dann gibt es keine Kosten aufzuteilen.
            if not remaining and value.kind not in {"exchange", "merger", "split", "reverse_split", "spin_off"}:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Für das Quellinstrument sind keine belegten Lotmengen verfügbar")
            if reset_row and remaining:
                later_sales = connection.execute(
                    "SELECT COALESCE(portman_sum_decimal(c.quantity_decimal),'0') FROM lot_quantity_consumptions c "
                    "JOIN positions p ON p.position_id=c.position_id WHERE p.effective_date>? AND p.effective_date<=? "
                    "AND c.lot_id IN (SELECT lot_id FROM acquisition_lots WHERE account_id=? AND instrument_id=?)",
                    (reset_row["effective_date"], value.effective_date.isoformat(), value.source_account_id, value.source_instrument_id),
                ).fetchone()[0]
                expected_quantity = sum_decimal_text((reset_row["residual_quantity"], "-" + later_sales))
                if available != expected_quantity:
                    raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Lotrest stimmt nicht mit Kapitalmaßnahme und späteren Verkäufen überein")
            if available != value.source_quantity.text:
                # Prüfbefund 22. November 2026: Fusion/Umtausch über den bekannten Bestand am Stichtag (Bankreport bzw.
                # Fortschreibung). Belegte Tranchen gehen mit Kosten über, der Rest ohne Tranche (Einstand unbekannt, nie 0).
                from portman_v10.infrastructure.security_deliveries import _available
                known = _available(connection, value.source_account_id, value.source_instrument_id,
                                   value.effective_date.isoformat())
                source = RationalAmount.from_decimal(value.source_quantity.text)
                coverable = value.kind in {"exchange", "merger", "split", "reverse_split"} or (value.kind == "spin_off" and not remaining)
                if (coverable and known is not None and known == source
                        and compare_decimal_text(available, value.source_quantity.text) < 0):
                    uncovered = sum_decimal_text((value.source_quantity.text, "-" + available))
                else:
                    known_text = self._rational_decimal_text(known) if known is not None else "unbekannt"
                    raise ApplicationError(
                        ErrorCode.VALIDATION_ERROR,
                        f"Quellmenge {value.source_quantity.text} passt weder zum belegten Tranchenrest {available} noch "
                        f"zum bekannten Bestand am Stichtag ({known_text})")
            if fraction_map and set(fraction_map) != {lot["lot_id"] for lot, _quantity in remaining}:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Spin-off benötigt je vorhandenem Quelllot genau einen Kostenanteil")
            if value.kind == "spin_off" and remaining and not fraction_map:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Spin-off benötigt belegte Kostenanteile je Quelllot")
            if value.kind == "spin_off" and any(self._lot_cost(lot) is None for lot, _ in remaining):
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Spin-off-Kostenanteil kann bei unbekannten Quellkosten nicht zugeordnet werden")
            if value.kind == "spin_off" and any(lot["original_cost_rational"] is not None or lot["fee_rational"] is not None
                                                for lot, _ in remaining):
                raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                       "Spin-off auf Tranchen mit Bruchkosten (aus Teilübertrag) wird noch nicht unterstützt")
            source_position_id = f"{value.event_id}:source"
            destination_position_id = f"{value.event_id}:destination"
            created_lot_ids = []
            event = EventInput(value.event_id, f"capital_{value.kind}", value.effective_date, "complete", value.description)
            positions = (
                PositionInput(source_position_id, value.source_account_id, value.effective_date,
                              instrument_id=value.source_instrument_id, quantity=ExactValue("-" + value.source_quantity.text)),
                PositionInput(destination_position_id, value.destination_account_id, value.effective_date,
                              instrument_id=value.destination_instrument_id, quantity=value.destination_quantity),
            )
            connection.execute(
                "INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision,counterparty,purpose,counterparty_evidence_ids_json,purpose_evidence_ids_json) VALUES(?,?,?,?,?,1,?,?,?,?)",
                (event.event_id,event.kind,event.booking_date.isoformat(),event.original_text,event.completeness,event.counterparty,event.purpose,json.dumps(event.counterparty_evidence_ids),json.dumps(event.purpose_evidence_ids)))
            connection.execute("INSERT INTO import_contributions(contribution_id,source_kind,target_type,event_id,field_name,action,created_at,value_text) VALUES(?, 'manual','event',?,'event','create',?,?)",
                               (uuid4().hex,event.event_id,datetime.now().astimezone().isoformat(),event.kind))
            for position in positions:
                connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,instrument_id,quantity_decimal,effective_date) VALUES(?,?,?,NULL,NULL,?,?,?)",
                                   (position.position_id,event.event_id,position.account_id,position.instrument_id,position.quantity.text,position.effective_date.isoformat()))
            if not RationalAmount.from_decimal(value.destination_quantity.text).is_exact_at_scale(18):
                # Prüfbefund B2 (30. November 2026): Tranchen tragen höchstens 18 Nachkommastellen; eine feinere Zielmenge
                # würde stillschweigend gerundet und Tranchensumme und Bestand auseinanderlaufen lassen.
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Zielmenge darf höchstens 18 Nachkommastellen haben")
            target_quantity_texts = self._allocate_target_quantities(
                [RationalAmount.from_decimal(value.destination_quantity.text) * RationalAmount.from_decimal(quantity)
                 / RationalAmount.from_decimal(value.source_quantity.text) for _lot, quantity in remaining])
            for index, (lot, quantity) in enumerate(remaining):
                original_quantity = RationalAmount.from_decimal(lot["original_quantity_decimal"])
                lot_cost, lot_fee = self._lot_cost(lot), self._lot_fee(lot)
                remaining_cost = (lot_cost * (RationalAmount.from_decimal(quantity) / original_quantity)
                                  if lot_cost is not None else None)
                remaining_fee = (lot_fee * (RationalAmount.from_decimal(quantity) / original_quantity)
                                 if lot_fee is not None else None)
                if value.kind != "spin_off":
                    transferred_cost = remaining_cost
                    residual_cost = None
                    transferred_fee = remaining_fee
                    residual_fee = None
                else:
                    fraction = fraction_map[lot["lot_id"]]
                    transferred_cost = remaining_cost * fraction if remaining_cost is not None else None
                    residual_cost = remaining_cost * (RationalAmount(1) - fraction) if remaining_cost is not None else None
                    transferred_fee = remaining_fee * fraction if remaining_fee is not None else None
                    residual_fee = remaining_fee * (RationalAmount(1) - fraction) if remaining_fee is not None else None
                    if remaining_cost is not None and self._lot_cost_currency(lot) is None:
                        raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kostenwährung des Spin-off-Quelllots fehlt")
                    if residual_cost is not None or residual_fee is not None:
                        # Verkaufte Stücke bleiben mit ihrem historischen Kostenanteil
                        # gebucht. Kosten und Gebühren auf dem Lotrest so skalieren, dass spätere
                        # FIFO-Verkäufe weiterhin über original_quantity korrekt anteilig rechnen.
                        updates = []
                        parameters = []
                        if residual_cost is not None:
                            normalized_cost = residual_cost * (original_quantity / RationalAmount.from_decimal(quantity))
                            updates.append("original_cost_decimal=?")
                            parameters.append(self._rational_decimal_text(normalized_cost))
                        if residual_fee is not None:
                            normalized_fee = residual_fee * (original_quantity / RationalAmount.from_decimal(quantity))
                            updates.append("fee_decimal=?")
                            parameters.append(self._rational_decimal_text(normalized_fee))
                        if updates:
                            connection.execute(f"UPDATE acquisition_lots SET {','.join(updates)} WHERE lot_id=?",
                                               (*parameters, lot["lot_id"]))
                target_quantity_text = target_quantity_texts[index]
                # Prüfbefund B12: nicht endlich darstellbare Anteile exakt als Bruch (wie beim Teilübertrag, Migration 0052).
                target_cost_text, target_cost_rational = self._exact_storage(transferred_cost)
                target_fee_text, target_fee_rational = self._exact_storage(transferred_fee)
                target_fee_currency = lot["fee_currency"] if transferred_fee is not None else None
                target_cost_currency = self._lot_cost_currency(lot) if transferred_cost is not None else None
                new_lot_id = f"{value.event_id}:lot:{index}"
                created_lot_ids.append(new_lot_id)
                acquisition_date = date.fromisoformat(lot["acquired_on"]) if lot["acquired_on"] else value.effective_date
                connection.execute("INSERT INTO acquisition_lots(lot_id,instrument_id,account_id,original_quantity_decimal,acquired_on,original_cost_decimal,cost_currency,original_cost_rational,rational_cost_currency,origin_position_id,fee_decimal,fee_rational,fee_currency) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                   (new_lot_id,value.destination_instrument_id,value.destination_account_id,target_quantity_text,
                                    acquisition_date.isoformat(),target_cost_text,
                                    target_cost_currency if target_cost_text is not None else None,
                                    target_cost_rational, target_cost_currency if target_cost_rational is not None else None,
                                    destination_position_id, target_fee_text, target_fee_rational, target_fee_currency))
                connection.execute("INSERT INTO lot_allocations(event_id,position_id,lot_id,source_account_id,destination_account_id,quantity_decimal,cost_rational) VALUES(?,?,?,?,?,?,?)",
                                   (event.event_id,source_position_id,lot["lot_id"],value.source_account_id,
                                    value.destination_account_id if value.destination_account_id != value.source_account_id else None,
                                    quantity,transferred_cost.to_storage_text() if transferred_cost is not None else None))
                connection.execute("INSERT INTO corporate_action_lot_sources(event_id,lot_id,account_id,instrument_id,source_position_id,allocation_quantity,allocated_cost_rational,retained_cost_rational,original_cost_decimal,cost_currency,original_fee_decimal,original_fee_currency) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                   (event.event_id,lot["lot_id"],value.source_account_id,value.source_instrument_id,
                                    lot["origin_position_id"] or f"legacy-lot:{lot['lot_id']}",quantity,
                                    transferred_cost.to_storage_text() if transferred_cost is not None else None,
                                    residual_cost.to_storage_text() if residual_cost is not None else None,
                                    lot["original_cost_decimal"],lot["cost_currency"],lot["fee_decimal"],lot["fee_currency"]))
            connection.execute("INSERT INTO corporate_action_resets(event_id,account_id,instrument_id,effective_date,residual_quantity) VALUES(?,?,?,?,?)",
                               (event.event_id,value.source_account_id,value.source_instrument_id,value.effective_date.isoformat(),
                                "0" if value.kind in {"exchange","merger"} else value.source_quantity.text if value.kind == "spin_off" else value.destination_quantity.text))
            if value.kind == "spin_off":
                connection.execute("INSERT INTO corporate_action_resets(event_id,account_id,instrument_id,effective_date,residual_quantity) VALUES(?,?,?,?,?)",
                                   (event.event_id,value.destination_account_id,value.destination_instrument_id,value.effective_date.isoformat(),value.destination_quantity.text))
            elif value.kind in {"exchange", "merger"}:
                # Prüfbefund 22. November 2026: Zielbestand nach Fusion/Umtausch bekannt machen (vorher „unbekannt“ bis
                # zum nächsten Report). Vorbestand des Ziels laut Index vor dem Stichtag, 0 ohne jede frühere Zeile;
                # ein unbekannter Vorbestand bleibt unbekannt (kein Anker).
                previous_day = (value.effective_date - timedelta(days=1)).isoformat()
                prior = connection.execute(
                    "SELECT value_decimal,completeness FROM balance_index WHERE account_id=? AND asset_key=? AND as_of<=? "
                    "ORDER BY as_of DESC LIMIT 1",
                    (value.destination_account_id, f"INSTRUMENT:{value.destination_instrument_id}", previous_day)).fetchone()
                if prior is None or (prior["completeness"] == "complete" and prior["value_decimal"] is not None):
                    residual = sum_decimal_text((prior["value_decimal"] if prior is not None else "0",
                                                 value.destination_quantity.text))
                    connection.execute(
                        "INSERT INTO corporate_action_resets(event_id,account_id,instrument_id,effective_date,residual_quantity) "
                        "VALUES(?,?,?,?,?)", (event.event_id, value.destination_account_id, value.destination_instrument_id,
                                              value.effective_date.isoformat(), residual))
            connection.execute("INSERT INTO import_contributions(contribution_id,source_kind,target_type,event_id,field_name,action,created_at,value_text) VALUES(?, 'manual','event',?,'capital_action','create',?,?)",
                               (uuid4().hex,event.event_id,datetime.now().astimezone().isoformat(),value.kind))
            if origin is not None:
                record_id, document_id = origin[0], origin[1]
                if document_id:
                    connection.execute("INSERT INTO event_documents(event_id,document_id,source_role) VALUES(?,?,'primary')",
                                       (event.event_id, document_id))
                connection.execute("UPDATE document_corporate_actions SET event_id=?,status_note=NULL WHERE record_id=?",
                                   (event.event_id, record_id))
                if len(origin) == 4:
                    paired_record_id, paired_document_id = origin[2], origin[3]
                    connection.execute("UPDATE document_corporate_actions SET paired_record_id=? WHERE record_id=?",
                                       (paired_record_id, record_id))
                    connection.execute("UPDATE document_corporate_actions SET paired_record_id=?,status_note=NULL WHERE record_id=?",
                                       (record_id, paired_record_id))
                    if paired_document_id and not connection.execute(
                            "SELECT 1 FROM event_documents WHERE event_id=? AND document_id=?",
                            (event.event_id, paired_document_id)).fetchone():
                        connection.execute("INSERT INTO event_documents(event_id,document_id,source_role) VALUES(?,?,'complement')",
                                           (event.event_id, paired_document_id))
            revision = self._bump_metadata_revision(connection, refresh_index_revision=False)
            touched = {
                (value.source_account_id, f"INSTRUMENT:{value.source_instrument_id}", None, value.source_instrument_id),
                (value.destination_account_id, f"INSTRUMENT:{value.destination_instrument_id}", None, value.destination_instrument_id),
            }
            self._refresh_balance_index_assets(connection, touched, revision)
            if origin is not None:
                return CorporateActionReport(value.event_id, tuple(created_lot_ids), revision, uncovered)
            self._record_manual_change(connection, revision, "capital_action", value.event_id, "create", None, {
                "kind": value.kind, "effective_date": value.effective_date.isoformat(),
                "source_account_id": value.source_account_id, "source_instrument_id": value.source_instrument_id,
                "destination_account_id": value.destination_account_id, "destination_instrument_id": value.destination_instrument_id,
                "source_quantity": value.source_quantity.text, "destination_quantity": value.destination_quantity.text,
                "description": value.description, "created_lot_ids": created_lot_ids, "uncovered_quantity": uncovered,
            })
            return CorporateActionReport(value.event_id, tuple(created_lot_ids), revision, uncovered)

    def apply_capital_action(self, value: CapitalActionInput) -> CapitalActionReport:
        if not isinstance(value, CapitalActionInput):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Kapitalmaßnahme hat den falschen Vertragstyp")
        if value.kind == "spin_off":
            try:
                fractions = tuple((lot_id, RationalAmount.from_decimal(fraction)) for lot_id, fraction in value.spin_off_cost_fractions)
            except (ValueError, TypeError) as error:
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Spin-off-Kostenanteile müssen exakte Dezimalwerte sein") from error
        else:
            fractions = ()
        command = CorporateActionInput(
            value.event_id,value.kind,value.effective_date,value.source_account_id,value.source_instrument_id,
            value.destination_account_id,value.destination_instrument_id,value.source_quantity,value.destination_quantity,
            value.description,fractions)
        report = self.apply_corporate_action(command,value.expected_data_revision)
        return CapitalActionReport(report.event_id,report.created_lot_ids,report.data_revision,
                                   ExactValue(report.uncovered_quantity))

    def list_capital_actions(self, account_id: str | None = None):
        from portman_v10.infrastructure.capital_actions import list_capital_actions
        return list_capital_actions(self, account_id)

    def revert_capital_action(self, event_id: str, expected_data_revision: int) -> int:
        from portman_v10.infrastructure.capital_actions import revert_capital_action
        return revert_capital_action(self, event_id, expected_data_revision)

    def suggest_capital_actions(self, account_id: str):
        from portman_v10.infrastructure.capital_actions import suggest_capital_actions
        return suggest_capital_actions(self, account_id)

    def list_open_document_capital_actions(self, account_id: str):
        from portman_v10.infrastructure.document_actions import list_open_document_capital_actions
        return list_open_document_capital_actions(self, account_id)

    @staticmethod
    def _allocate_sale_lots(connection: sqlite3.Connection, event_id: str, position_id: str,
                            account_id: str, instrument_id: str, quantity_text: str,
                            proceeds_text: str | None, currency: str | None):
        """Ordnet einen Verkauf FIFO zu; bei ungedeckter Menge werden keine Teilwerte veröffentlicht."""
        signed_quantity = RationalAmount.from_decimal(quantity_text)
        if signed_quantity.numerator >= 0:
            raise ApplicationError(ErrorCode.INCOMPLETE_RESULT, "Verkaufsmenge muss negativ sein")
        requested = RationalAmount(-signed_quantity.numerator, signed_quantity.denominator)
        sale_position = connection.execute(
            "SELECT effective_date FROM positions WHERE position_id=? AND event_id=? AND account_id=? AND instrument_id=?",
            (position_id,event_id,account_id,instrument_id),
        ).fetchone()
        if sale_position is None:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Verkaufsposition für die Lotzuordnung fehlt")
        rows = connection.execute(
            "SELECT l.* FROM acquisition_lots l "
            "LEFT JOIN positions origin ON origin.position_id=l.origin_position_id "
            "LEFT JOIN opening_entries opening ON opening.lot_id=l.lot_id "
            "WHERE l.account_id=? AND l.instrument_id=? "
            "AND COALESCE(origin.effective_date,opening.effective_date,l.acquired_on)<=? "
            "ORDER BY COALESCE(l.acquired_on,'9999-12-31'),l.lot_id",
            (account_id,instrument_id,sale_position["effective_date"])).fetchall()
        candidates = []
        for row in rows:
            consumed = RationalAmount(0)
            for allocation in connection.execute(
                "SELECT a.quantity_decimal FROM lot_allocations a JOIN events e ON e.event_id=a.event_id "
                "WHERE a.lot_id=? AND e.kind<>'capital_spin_off' UNION ALL "
                "SELECT quantity_decimal FROM lot_quantity_consumptions WHERE lot_id=?",
                (row["lot_id"],row["lot_id"])):
                consumed += RationalAmount.from_decimal(allocation[0])
            for allocation in connection.execute(
                "SELECT s.allocation_quantity FROM corporate_action_lot_sources s JOIN events e ON e.event_id=s.event_id "
                "WHERE s.lot_id=? AND e.kind<>'capital_spin_off'", (row["lot_id"],)):
                consumed += RationalAmount.from_decimal(allocation[0])
            remaining = RationalAmount.from_decimal(row["original_quantity_decimal"]) - consumed
            if remaining.numerator > 0:
                candidates.append((row,remaining))
        if sum((qty for _,qty in candidates),RationalAmount(0)) < requested:
            connection.execute("INSERT INTO sale_lot_reviews(event_id,position_id,account_id,instrument_id,sold_quantity_decimal,status,note) VALUES(?,?,?,?,?,'unmatched_lots',?)",
                               (event_id,position_id,account_id,instrument_id,SQLiteStore._rational_decimal_text(requested),"Keine vollständige Erwerbslotdeckung; realisiertes Ergebnis bleibt unbekannt."))
            return
        allocations = []
        remaining = requested
        known_total_cost = RationalAmount(0)
        all_costs_known = True
        for row, available in candidates:
            if remaining.numerator == 0:
                break
            used = available if available < remaining else remaining
            remaining -= used
            basis = SQLiteStore._lot_cost(row)
            lot_fee = SQLiteStore._lot_fee(row)
            fee = lot_fee * (used / RationalAmount.from_decimal(row["original_quantity_decimal"])) \
                if lot_fee is not None and row["fee_currency"] else None
            if basis is not None and SQLiteStore._lot_cost_currency(row) == currency:
                allocated_cost = basis * (used / RationalAmount.from_decimal(row["original_quantity_decimal"]))
                known_total_cost += allocated_cost
            else:
                allocated_cost = None
                all_costs_known = False
            allocations.append((row,used,allocated_cost,fee))
        if remaining.numerator:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Verkauf konnte nicht vollständig Lots zugeordnet werden")
        if not all_costs_known:
            # Prüfbefund P8: ohne belegte Verkaufswährung nicht behaupten, der Tranche fehlten Kosten.
            note = ("Verkaufswährung unbekannt; Einstand nicht zuordenbar, Ergebnis bleibt unbekannt." if currency is None
                    else "Mindestens ein FIFO-Lot hat keine Kosten in der Verkaufwährung; Ergebnis bleibt unbekannt.")
            connection.execute("INSERT INTO sale_lot_reviews(event_id,position_id,account_id,instrument_id,sold_quantity_decimal,status,note) VALUES(?,?,?,?,?,'unknown_costs',?)",
                               (event_id,position_id,account_id,instrument_id,SQLiteStore._rational_decimal_text(requested),note))
        for index,(row,used,cost,fee) in enumerate(allocations):
            allocated_proceeds = RationalAmount.from_decimal(proceeds_text)*(used/requested) if proceeds_text is not None else None
            connection.execute(
                "INSERT INTO sale_lot_allocations(event_id,position_id,lot_id,allocation_order,quantity_decimal,cost_rational,proceeds_rational,realized_result_rational,cost_currency,fee_rational) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (event_id,position_id,row["lot_id"],index+1,SQLiteStore._rational_decimal_text(used),
                 cost.to_storage_text() if cost is not None else None,
                 allocated_proceeds.to_storage_text() if allocated_proceeds is not None else None,
                 (allocated_proceeds-cost).to_storage_text() if allocated_proceeds is not None and cost is not None else None,
                 SQLiteStore._lot_cost_currency(row) if cost is not None else None,
                 fee.to_storage_text() if fee is not None else None))
            quantity_text = SQLiteStore._rational_decimal_text(used)
            connection.execute("INSERT INTO lot_quantity_consumptions(event_id,position_id,lot_id,quantity_decimal) VALUES(?,?,?,?)",
                               (event_id,position_id,row["lot_id"],quantity_text))

    @staticmethod
    def _allocate_target_quantities(targets: list[RationalAmount], scale: int = 18) -> list[str]:
        """Zielstücke je Tranche einer Kapitalmaßnahme als Dezimaltext (30.11.2026).

        Endlich darstellbare Anteile bleiben exakt. Sonst (z. B. Fondsfusion 7 → 2) Größte-Reste-Verfahren auf
        ``scale`` Nachkommastellen: jede Tranche weicht um weniger als 10^-scale vom exakten Anteil ab, die Summe der
        Tranchen ist gleich der exakten Summe der Anteile, sofern diese auf ``scale`` Stellen darstellbar ist (sonst
        kaufmännisch auf ``scale`` Stellen gerundet). Gleiche Reste: frühere Tranche zuerst (FIFO-Reihenfolge)."""
        def text(units: int) -> str:
            integer, fraction = divmod(units, 10**scale)
            return canonical_decimal(f"{integer}.{str(fraction).rjust(scale, '0')}")

        if all(target.is_exact_at_scale(scale) for target in targets):
            return [text(target.numerator * 10**scale // target.denominator) for target in targets]
        if any(target < RationalAmount(0) for target in targets):
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Zielmengen einer Kapitalmaßnahme müssen positiv sein")
        floors, remainders = [], []
        for target in targets:
            units, remainder = divmod(target.numerator * 10**scale, target.denominator)
            floors.append(units)
            remainders.append(RationalAmount(remainder, target.denominator))
        total = sum(targets, RationalAmount(0))
        total_units, total_remainder = divmod(total.numerator * 10**scale, total.denominator)
        if total_remainder * 2 >= total.denominator:
            total_units += 1
        missing = total_units - sum(floors)
        order = sorted(range(len(targets)), key=lambda index: (RationalAmount(0) - remainders[index], index))
        for index in order[:missing]:
            floors[index] += 1
        if any(units == 0 and target > RationalAmount(0) for units, target in zip(floors, targets)):
            # Prüfbefund B3 (30. November 2026): eine Tranche ohne Stücke trüge Kosten, die FIFO nie ausbucht.
            raise ApplicationError(ErrorCode.VALIDATION_ERROR,
                                   f"Zielmenge einer Tranche wäre auf {scale} Nachkommastellen 0; Mengenverhältnis prüfen")
        return [text(units) for units in floors]

    @staticmethod
    def _lot_amount(row, decimal_key: str, rational_key: str) -> RationalAmount | None:
        """Tranchenbetrag exakt: Bruch (Migration 0052) vorrangig, sonst Dezimalwert; fehlend bleibt unbekannt."""
        if rational_key in row.keys() and row[rational_key] is not None:
            return RationalAmount.from_storage_text(row[rational_key])
        value = row[decimal_key]
        return RationalAmount.from_decimal(value) if value is not None else None

    @staticmethod
    def _lot_cost(row) -> RationalAmount | None:
        return SQLiteStore._lot_amount(row, "original_cost_decimal", "original_cost_rational")

    @staticmethod
    def _lot_fee(row) -> RationalAmount | None:
        return SQLiteStore._lot_amount(row, "fee_decimal", "fee_rational")

    @staticmethod
    def _lot_cost_currency(row) -> str | None:
        """Währung der Tranchenkosten; bei Bruchkosten aus der eigenen Spalte (Migration 0052)."""
        if "original_cost_rational" in row.keys() and row["original_cost_rational"] is not None:
            return row["rational_cost_currency"]
        return row["cost_currency"]

    @staticmethod
    def _exact_storage(value: RationalAmount | None) -> tuple[str | None, str | None]:
        """(Dezimaltext, Bruchtext) für Tranchenkosten: endlich darstellbar als Dezimalwert, sonst exakt als Bruch."""
        if value is None:
            return None, None
        try:
            return SQLiteStore._rational_decimal_text(value), None
        except ApplicationError:
            return None, value.to_storage_text()

    @staticmethod
    def _rational_decimal_text(value: RationalAmount) -> str:
        denominator = value.denominator
        twos = fives = 0
        while denominator % 2 == 0:
            denominator //= 2
            twos += 1
        while denominator % 5 == 0:
            denominator //= 5
            fives += 1
        if denominator != 1:
            raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Anschaffungskosten sind nicht endlich dezimal darstellbar")
        scale = max(twos, fives)
        coefficient = value.numerator * (2 ** (scale - twos)) * (5 ** (scale - fives))
        sign = "-" if coefficient < 0 else ""
        digits = str(abs(coefficient)).rjust(scale + 1, "0")
        return canonical_decimal(sign + (digits if not scale else f"{digits[:-scale]}.{digits[-scale:]}"))

    def get_opening(self, opening_id: str) -> OpeningBalance:
        connection = self.connect()
        try:
            row = connection.execute("SELECT o.*, p.account_id, p.currency, p.amount_decimal, p.instrument_id, p.quantity_decimal, l.acquired_on, l.original_cost_decimal, l.cost_currency FROM opening_entries o JOIN positions p ON p.position_id=o.position_id LEFT JOIN acquisition_lots l ON l.lot_id=o.lot_id WHERE o.opening_id=?", (opening_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Eröffnungsbestand nicht gefunden")
            return OpeningBalance(row["opening_id"], row["event_id"], row["position_id"], row["lot_id"], row["account_id"], date.fromisoformat(row["effective_date"]), ExactValue(row["amount_decimal"]) if row["amount_decimal"] is not None else None, ExactValue(row["quantity_decimal"]) if row["quantity_decimal"] is not None else None, row["currency"], row["instrument_id"], row["cost_basis_status"], date.fromisoformat(row["acquired_on"]) if row["acquired_on"] else None, ExactValue(row["original_cost_decimal"]) if row["original_cost_decimal"] is not None else None, row["cost_currency"], row["note"], row["source_kind"], row["history_scope"])
        finally:
            connection.close()

    def delete_opening(self, opening_id: str, expected_data_revision: int) -> int:
        """Nimmt einen manuellen Eröffnungsbestand revisionssicher zurück; Report-Eröffnungen folgen dem Import."""
        with self.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            if revision != expected_data_revision:
                raise ApplicationError(ErrorCode.STALE_REVISION, "Daten wurden geändert; Rücknahme neu prüfen")
            row = connection.execute(
                "SELECT o.*,p.account_id,p.currency,p.instrument_id,p.amount_decimal,p.quantity_decimal,"
                "l.acquired_on,l.original_cost_decimal,l.cost_currency "
                "FROM opening_entries o JOIN positions p ON p.position_id=o.position_id "
                "LEFT JOIN acquisition_lots l ON l.lot_id=o.lot_id WHERE o.opening_id=?",
                (opening_id,)).fetchone()
            if row is None:
                raise ApplicationError(ErrorCode.NOT_FOUND, "Eröffnungsbestand nicht gefunden")
            if row["source_kind"] != "manual":
                raise ApplicationError(ErrorCode.VALIDATION_ERROR, "Report-Eröffnungen werden über die Rücknahme des Reports entfernt")
            if row["lot_id"] and any(connection.execute(sql, (row["lot_id"],)).fetchone() for sql in (
                "SELECT 1 FROM lot_allocations WHERE lot_id=? LIMIT 1",
                "SELECT 1 FROM sale_lot_allocations WHERE lot_id=? LIMIT 1",
                "SELECT 1 FROM corporate_action_lot_sources WHERE lot_id=? LIMIT 1")):
                raise ApplicationError(ErrorCode.DEPENDENCY_CONFLICT, "Eröffnungsbestand wird bereits in einer FIFO- oder Kapitalmaßnahme verwendet")
            before = {key: row[key] for key in ("account_id", "effective_date", "currency", "amount_decimal", "instrument_id", "quantity_decimal", "acquired_on", "original_cost_decimal", "cost_currency", "note", "source_kind", "history_scope")}
            connection.execute("DELETE FROM opening_entries WHERE opening_id=?", (opening_id,))
            if row["lot_id"]:
                connection.execute("DELETE FROM acquisition_lots WHERE lot_id=?", (row["lot_id"],))
            connection.execute("DELETE FROM event_documents WHERE event_id=?", (row["event_id"],))
            connection.execute("DELETE FROM event_components WHERE event_id=?", (row["event_id"],))
            connection.execute("DELETE FROM positions WHERE event_id=?", (row["event_id"],))
            connection.execute("DELETE FROM events WHERE event_id=?", (row["event_id"],))
            new_revision = self._bump_metadata_revision(connection, refresh_index_revision=False)
            asset_key = f"CURRENCY:{row['currency']}" if row["currency"] else f"INSTRUMENT:{row['instrument_id']}"
            self._refresh_balance_index_assets(connection, ((row["account_id"], asset_key, row["currency"], row["instrument_id"]),), new_revision)
            self._record_manual_change(connection, new_revision, "opening", opening_id, "delete", before, None)
            return new_revision

    def save_event(self, record: PersistedEventInput) -> None:
        event = record.event
        with self.transaction() as connection:
            correction_before = self._event_audit_state(connection, event.correction_of_event_id) if event.correction_of_event_id else None
            connection.execute(
                "INSERT INTO events(event_id,kind,booking_date,trade_date,value_date,original_text,completeness,correction_of_event_id,revision,counterparty,counterparty_key,purpose,counterparty_evidence_ids_json,purpose_evidence_ids_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (event.event_id, event.kind, event.booking_date.isoformat(), self._date(event.trade_date), self._date(event.value_date), event.original_text, event.completeness, event.correction_of_event_id, event.revision, event.counterparty, self._counterparty_key(event.counterparty), event.purpose, json.dumps(event.counterparty_evidence_ids), json.dumps(event.purpose_evidence_ids)),
            )
            if event.completeness == "incomplete":
                connection.execute(
                    "INSERT INTO event_completeness_items(item_id,event_id,item_text,item_kind) VALUES(?,?,'unbekannt','reason')",
                    (uuid4().hex, event.event_id),
                )
            for position in record.positions:
                connection.execute(
                    "INSERT INTO positions(position_id, event_id, account_id, currency, amount_decimal, instrument_id, quantity_decimal, effective_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (position.position_id, event.event_id, position.account_id, position.currency, self._decimal(position.amount), position.instrument_id, self._decimal(position.quantity), position.effective_date.isoformat()),
                )
            for lot in record.lots:
                connection.execute(
                    "INSERT INTO acquisition_lots(lot_id, instrument_id, account_id, original_quantity_decimal, acquired_on, original_cost_decimal, cost_currency, origin_position_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (lot.lot_id, lot.instrument_id, lot.account_id, self._decimal(lot.quantity), self._date(lot.acquired_on), self._decimal(lot.original_cost), lot.cost_currency, lot.origin_position_id),
                )
            for allocation in record.lot_allocations:
                connection.execute(
                    "INSERT INTO lot_allocations(event_id, position_id, lot_id, source_account_id, destination_account_id, quantity_decimal, cost_rational) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (event.event_id, allocation.position_id, allocation.lot_id, allocation.source_account_id, allocation.destination_account_id, self._decimal(allocation.quantity), allocation.cost.to_storage_text() if allocation.cost is not None else None),
                )
            for component in record.components:
                connection.execute(
                    "INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype,source_evidence_ids_json) VALUES (?,?,?,?,?,?,?)",
                    (component.component_id, event.event_id, component.component_type, self._decimal(component.amount),
                     component.currency, component.subtype, json.dumps(component.source_evidence_ids, ensure_ascii=False)),
                )
            for document in record.documents:
                connection.execute(
                    "INSERT INTO documents(document_id, sha256, original_name, relative_path, media_type, imported_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (document.document_id, document.sha256, document.original_name, document.relative_path, document.media_type, document.imported_at),
                )
            for link in record.event_documents:
                connection.execute(
                    "INSERT INTO event_documents(event_id, document_id, page_or_entry, source_role) VALUES (?, ?, ?, ?)",
                    (event.event_id, link.document_id, link.page_or_entry, link.source_role),
                )
            for contribution in record.contributions:
                event_target = event.event_id if contribution.target_type == "event" else None
                account_target = contribution.target_id if contribution.target_type == "account" else None
                instrument_target = contribution.target_id if contribution.target_type == "instrument" else None
                connection.execute(
                    "INSERT INTO import_contributions(contribution_id, import_id, event_id, account_id, instrument_id, document_id, source_kind, target_type, field_name, action, previous_value_text, value_text, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (contribution.contribution_id, contribution.import_id, event_target, account_target, instrument_target, contribution.document_id, contribution.source_kind, contribution.target_type, contribution.field_name, contribution.action, contribution.previous_value_text, contribution.value_text, contribution.created_at),
                )
            revision = self._bump_metadata_revision(connection, refresh_index_revision=False)
            touched = set()
            for position in record.positions:
                asset_key = f"CURRENCY:{position.currency}" if position.currency else f"INSTRUMENT:{position.instrument_id}"
                touched.add((position.account_id, asset_key, position.currency, position.instrument_id))
            self._refresh_balance_index_assets(connection, touched, revision)
            self._apply_category_rule_to_event(connection, event.event_id, None)
            if event.correction_of_event_id and not any(item.source_kind == "import" for item in record.contributions):
                self._record_manual_change(connection, revision, "correction", event.event_id, "create", correction_before,
                                           self._event_audit_state(connection, event.event_id))

    def load_event(self, event_id: str, *, connection: sqlite3.Connection | None = None) -> StoredEvent | None:
        owns_connection = connection is None
        connection = connection or self.connect()
        try:
            row = connection.execute("SELECT * FROM events WHERE event_id = ?", (event_id,)).fetchone()
            if row is None:
                return None
            event = EventInput(row["event_id"], row["kind"], date.fromisoformat(row["booking_date"]), row["completeness"], row["original_text"], date.fromisoformat(row["trade_date"]) if row["trade_date"] else None, date.fromisoformat(row["value_date"]) if row["value_date"] else None, row["correction_of_event_id"], row["revision"], row["counterparty"], row["purpose"], tuple(json.loads(row["counterparty_evidence_ids_json"])), tuple(json.loads(row["purpose_evidence_ids_json"])))
            positions = tuple(StoredPosition(item["position_id"], item["account_id"], item["currency"], ExactValue(item["amount_decimal"]) if item["amount_decimal"] is not None else None, item["instrument_id"], ExactValue(item["quantity_decimal"]) if item["quantity_decimal"] is not None else None, date.fromisoformat(item["effective_date"])) for item in connection.execute("SELECT * FROM positions WHERE event_id = ? ORDER BY position_id", (event_id,)))
            components = tuple(StoredComponent(item["component_id"], item["component_type"],
                                               ExactValue(item["amount_decimal"]) if item["amount_decimal"] is not None else None,
                                               item["currency"], item["component_subtype"],
                                               tuple(json.loads(item["source_evidence_ids_json"])))
                              for item in connection.execute("SELECT * FROM event_components WHERE event_id = ? ORDER BY component_id", (event_id,)))
            documents = tuple(item[0] for item in connection.execute("SELECT document_id FROM event_documents WHERE event_id = ? ORDER BY document_id", (event_id,)))
            contributions = tuple(StoredContribution(item["contribution_id"], item["import_id"], item["document_id"], item["source_kind"], item["target_type"], item["field_name"], item["action"], item["previous_value_text"], item["value_text"]) for item in connection.execute("SELECT * FROM import_contributions WHERE event_id = ? ORDER BY contribution_id", (event_id,)))
            lots = tuple(StoredLot(item["lot_id"], item["account_id"], item["instrument_id"], ExactValue(item["original_quantity_decimal"]), date.fromisoformat(item["acquired_on"]) if item["acquired_on"] else None, ExactValue(item["original_cost_decimal"]) if item["original_cost_decimal"] is not None else None, item["cost_currency"], item["origin_position_id"]) for item in connection.execute("SELECT l.* FROM acquisition_lots l WHERE l.origin_position_id IN (SELECT position_id FROM positions WHERE event_id=?) OR l.lot_id IN (SELECT lot_id FROM lot_allocations WHERE event_id=?) OR l.lot_id IN (SELECT lot_id FROM opening_entries WHERE position_id IN (SELECT position_id FROM positions WHERE event_id=?)) ORDER BY l.lot_id", (event_id, event_id, event_id)))
            lot_allocations = tuple(StoredLotAllocation(item["position_id"], item["lot_id"], item["source_account_id"], item["destination_account_id"], ExactValue(item["quantity_decimal"]), RationalAmount.from_storage_text(item["cost_rational"]) if item["cost_rational"] else None) for item in connection.execute("SELECT * FROM lot_allocations WHERE event_id = ? ORDER BY lot_id, position_id", (event_id,)))
            return StoredEvent(event, positions, components, documents, contributions, lots, lot_allocations)
        finally:
            if owns_connection:
                connection.close()

    def put_balance_index(self, *, account_id: str, currency: str | None, instrument_id: str | None, as_of: date, value: ExactValue | None, rational_value: RationalAmount | None, completeness: str, data_revision: int) -> None:
        if (currency is None) == (instrument_id is None):
            raise ValueError("Genau Währung oder Instrument muss gesetzt sein")
        if value is not None and rational_value is not None:
            raise ValueError("Indexwert darf nur eine Zahlenrepräsentation enthalten")
        decimal_text = self._decimal(value)
        rational_text = rational_value.to_storage_text() if rational_value is not None else None
        if rational_text is not None and RationalAmount.from_storage_text(rational_text) != rational_value:
            raise ValueError("Rationalwert ist nicht kanonisch")
        asset_key = f"CURRENCY:{currency}" if currency is not None else f"INSTRUMENT:{instrument_id}"
        with self.transaction() as connection:
            current_revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton = 1").fetchone()[0]
            if data_revision != current_revision:
                raise ValueError("Bestandsindex muss der aktuell veröffentlichten gemeinsamen Datenrevision entsprechen")
            connection.execute(
                "INSERT INTO balance_index(account_id, asset_key, currency, instrument_id, as_of, value_decimal, value_rational, completeness, data_revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(account_id, asset_key, as_of) DO UPDATE SET value_decimal=excluded.value_decimal, value_rational=excluded.value_rational, completeness=excluded.completeness, data_revision=excluded.data_revision",
                (account_id, asset_key, currency, instrument_id, as_of.isoformat(), decimal_text, rational_text, completeness, data_revision),
            )
