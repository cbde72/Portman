"""Feste transportneutrale Ein-/Ausgabeverträge der Anwendungsschicht."""
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Callable, Protocol, Literal
from .online_banking import OnlineBankingService
from datetime import date as DateType

from portman_v10.domain.values import ExactValue, canonical_decimal, compare_decimal_text
from portman_v10.domain.rational import RationalAmount

if TYPE_CHECKING:  # nur Typangabe; institution_totals importiert contracts
    from portman_v10.application.institution_totals import ProfileValuePoint, WealthByInstitution
    from portman_v10.application.dividends import DividendCalendar


# Für die Stichtagsübernahme eines Depotreports freigegebene Parserhandler (plugin_id, handler_id).
# V10-161: ING-Jahresdepotauszug ab Parser 0.12.2 (belegte Vollständigkeit der Depotliste).
ONLINE_REPORT_HANDLERS = frozenset(('online.'+bank,'holdings') for bank in ('ing','baader','comdirect','renault','fnz'))
ONLINE_CASH_HANDLERS = frozenset(('online.'+bank,'transactions') for bank in ('ing','baader','comdirect','renault','milesandmore','fnz'))
REPORT_SNAPSHOT_HANDLERS = ONLINE_REPORT_HANDLERS | frozenset({
    ("comdirect.finanzreport", "finanzreport"),
    ("user.ing-wertpapiere", "jahresdepotauszug"),
    # V10-183: ING-Depotübersicht als CSV-Export (Parser 0.16.0: Depot-Gesamtwert = Positionssumme → COMPLETE).
    ("user.ing-wertpapiere", "depotuebersicht"),
    # V10-184: comdirect-Depotübersicht als CSV-Export (Parser 0.17.0: Kaufwert exakt, Depotwert bis ½ Cent je Position).
    ("comdirect.finanzreport", "depotuebersicht"),
    # V10-144: Baader-Quartalsaufstellung und -Jahresdepotauszug (Parser 0.11.1: Depotwert = Positionssumme → COMPLETE).
    ("baader.pdf", "quartalsaufstellung"),
    ("baader.pdf", "jahresdepotauszug"),
    # Parserauftrag 4.65: finanzen.net-zero-Depotübersicht (CSV, Parser 0.35.6: Zeilenprüfung → COMPLETE, Stichtag aus dem
    # Dateinamen, ohne Depotnummer).
    ("baader.pdf", "zero_depotuebersicht"),
    # V10-166: FNZ-Depotauszug nur mit ausdrücklich belegtem Stichtag und bestätigter Gesamtsumme.
    ("fnz.finvesto", "depotauszug"),
    # V10-165: Deka-Quartalsbericht/-Jahresdepotauszug (Parser 4.25: Gesamtwert = Positionssumme → COMPLETE).
    ("user.deka-quartalsbericht", "quartalsbericht"),
})


# Kontoauszüge, deren Buchungszeilen tatsächliche Geldbewegungen sind (CASH_BOOKING, ACTUAL); gleiche Regeln für
# Dubletten ohne Referenz, Kein-Treffer-Neuanlage, Zweitbelege und Saldenprüfung. V10-164: ING-Girokontoauszug.
STATEMENT_CASH_HANDLERS = ONLINE_CASH_HANDLERS | frozenset({
    ("comdirect.finanzreport", "finanzreport"),
    ("user.ing-wertpapiere", "girokontoauszug"),
    # Parserauftrag 4.60: Baader-Perioden-Kontoauszug (Verrechnungskonto); Tagesauszüge bleiben Information.
    ("baader.pdf", "periodenkontoauszug"),
    # Parserauftrag: pbb direkt Kontoauszug (Saldo- und Bewegungsabgleich im Parser und Import).
    ("user.pbb-direkt", "kontoauszug"),
    # V10-170: finvesto Konto-flex-Auszug mit tatsächlichen Cash-Bewegungen.
    ("fnz.finvesto", "kontoauszug"),
    # Parserauftrag 4.66: Renault Bank direkt Tagesgeld/Festgeld (Saldenprüfung im Parser; Zuordnung über IBAN).
    ("renault.kontoauszug", "kontoauszug"),
    # Parserauftrag 4.76: Chase Tagesgeld (Saldenprüfung samt laufendem Kontostand im Parser; Zuordnung über IBAN).
    ("chase.kontoauszug", "kontoauszug"),
    # BoS-Anbindung (Parser 0.67.0): Bank of Scotland Tagesgeld/Festgeld (Saldenprüfung im Parser; Zuordnung über IBAN).
    ("user.bank-of-scotland-kontoauszug", "kontoauszug"),
    # Parser 0.68.0: Miles & More Kreditkarten-Umsatzabrechnung (Saldenprüfung im Parser; Zuordnung über die letzten
    # vier Ziffern der Kartennummer an ein Kreditkarten-Geldkonto).
    ("miles-and-more.kreditkarte", "umsatzabrechnung"),
})
# Abrechnungen und Ertragsbelege, die eine Kontoauszugsbuchung (STATEMENT_CASH_HANDLERS) als Zweitbeleg ergänzen.
# V10-138: ING-Kauf/Verkauf/Dividende; ihre Geldbewegung ist nur erwartet und wird erst durch die Auszugsbuchung belegt.
TRANSACTION_DOCUMENT_KINDS = frozenset({
    ("user.comdirect-ertraege", "wertpapierkauf", "BUY"),
    ("user.comdirect-ertraege", "wertpapierverkauf", "SELL"),
    ("user.comdirect-ertraege", "einloesung", "REDEMPTION"),
    ("user.comdirect-ertraege", "dividendengutschrift", "DIVIDEND"),
    ("user.comdirect-ertraege", "ertragsgutschrift", "DIVIDEND"),
    ("user.ing-wertpapiere", "kauf", "BUY"),
    ("user.ing-wertpapiere", "verkauf", "SELL"),
    ("user.ing-wertpapiere", "dividendengutschrift", "DIVIDEND"),
    # V10-141: Baader-Dividende nur als Zweitbeleg einer tatsächlichen Kontobuchung (Geld laut Beleg nur erwartet).
    ("baader.pdf", "dividende", "DIVIDEND"),
    # 4.60: Baader-Wertpapierabrechnung als Zweitbeleg der Buchung im Perioden-Kontoauszug.
    ("baader.pdf", "wertpapierabrechnung", "BUY"),
    ("baader.pdf", "wertpapierabrechnung", "SELL"),
    # 4.70: Baader-Kryptoabrechnung (Kauf) als Zweitbeleg der Buchung „Krypto Kauf KRY …“ im Perioden-Kontoauszug.
    ("baader.pdf", "kryptoabrechnung", "BUY"),
})
# Baader-Handelsbelege: Geld laut Beleg nur erwartet, Zuordnung nur als Zweitbeleg einer tatsächlichen Kontobuchung.
BAADER_TRADE_KINDS = frozenset({
    ("baader.pdf", "wertpapierabrechnung", "BUY"),
    ("baader.pdf", "wertpapierabrechnung", "SELL"),
    ("baader.pdf", "kryptoabrechnung", "BUY"),  # 4.70
})


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    STALE_REVISION = "STALE_REVISION"
    POSSIBLE_DUPLICATE = "POSSIBLE_DUPLICATE"
    SOURCE_CONFLICT = "SOURCE_CONFLICT"
    DEPENDENCY_CONFLICT = "DEPENDENCY_CONFLICT"
    UNRESOLVED_ACCOUNT = "UNRESOLVED_ACCOUNT"
    NOT_FOUND = "NOT_FOUND"
    CANCELLED = "CANCELLED"
    REQUEST_ID_REUSED = "REQUEST_ID_REUSED"
    INVALID_DOCUMENT = "INVALID_DOCUMENT"
    ENCRYPTED_DOCUMENT = "ENCRYPTED_DOCUMENT"
    UNSUPPORTED_DOCUMENT = "UNSUPPORTED_DOCUMENT"
    PARSER_ERROR = "PARSER_ERROR"
    INCOMPLETE_RESULT = "INCOMPLETE_RESULT"
    STORAGE_ERROR = "STORAGE_ERROR"
    JOB_INTERRUPTED = "JOB_INTERRUPTED"


class ApplicationError(Exception):
    def __init__(self, code: ErrorCode, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _required(value: str, name: str) -> None:
    if not value.strip():
        raise ValueError(f"{name} darf nicht leer sein")


def _decimal(value: ExactValue | None, name: str, *, required: bool = False) -> None:
    if required and value is None:
        raise ValueError(f"{name} ist erforderlich")
    if value is not None:
        if canonical_decimal(value.text) != value.text:
            raise ValueError(f"{name} muss kanonisch serialisiert sein")


@dataclass(frozen=True, slots=True)
class AccountIdentifier:
    identifier_type: str
    context: str
    value: str

    def __post_init__(self):
        if not self.identifier_type.strip() or not self.context.strip() or not self.value.strip():
            raise ValueError("Kontokennung benötigt Typ, Kontext und Wert")


@dataclass(frozen=True, slots=True)
class Account:
    account_id: str
    name: str
    kind: Literal["cash", "position"]
    subtype: Literal["checking", "savings", "fixed_term", "settlement", "credit_card", "depot", "crypto"]
    institution: str | None
    currency: str | None
    reference_account_id: str | None
    active: bool
    revision: int
    identifiers: tuple[AccountIdentifier, ...] = ()
    include_in_total: bool = True

    def __post_init__(self):
        _required(self.account_id, "account_id")
        _required(self.name, "name")
        if self.revision < 1:
            raise ValueError("revision muss positiv sein")
        if self.kind == "cash" and not self.currency:
            raise ValueError("Geldkonten benötigen eine Währung")
        if self.kind == "position" and self.currency is not None:
            raise ValueError("Bestandskonten führen keine Kontowährung")


@dataclass(frozen=True, slots=True)
class AccountInput:
    name: str
    kind: Literal["cash", "position"]
    subtype: Literal["checking", "savings", "fixed_term", "settlement", "credit_card", "depot", "crypto"]
    institution: str | None = None
    currency: str | None = None
    reference_account_id: str | None = None
    account_id: str | None = None
    identifiers: tuple[AccountIdentifier, ...] = ()

    def __post_init__(self):
        _required(self.name, "name")
        if self.kind == "cash":
            if self.subtype not in ("checking", "savings", "fixed_term", "settlement", "credit_card") or not self.currency:
                raise ValueError("Geldkonto benötigt passende Unterart und Währung")
        elif self.kind == "position":
            if self.subtype not in ("depot", "crypto") or self.currency is not None:
                raise ValueError("Bestandskonto benötigt Depot-/Krypto-Unterart ohne Kontowährung")
        else:
            raise ValueError("Unbekannter Kontotyp")
        if self.reference_account_id == self.account_id and self.account_id is not None:
            raise ValueError("Ein Konto darf nicht sich selbst als Referenzkonto haben")
        if any(not item.identifier_type.strip() or not item.context.strip() or not item.value.strip() for item in self.identifiers):
            raise ValueError("Kontokennungen benötigen Typ, Kontext und Wert")
        if self.subtype == "credit_card" and not any(item.identifier_type == "card_number" for item in self.identifiers):
            raise ValueError("Kreditkartenkonto benötigt eine Kartennummer-Kennung")


@dataclass(frozen=True, slots=True)
class DepotCashAccountLink:
    link_id: str
    depot_account_id: str
    cash_account_id: str
    role: Literal["settlement", "income_credit"]
    valid_from: str | None
    valid_to: str | None
    is_default: bool
    revision: int


@dataclass(frozen=True, slots=True)
class DepotCashAccountLinkInput:
    depot_account_id: str
    cash_account_id: str
    role: Literal["settlement", "income_credit"]
    valid_from: str | None = None
    valid_to: str | None = None
    is_default: bool = False
    link_id: str | None = None

    def __post_init__(self):
        _required(self.depot_account_id, "depot_account_id")
        _required(self.cash_account_id, "cash_account_id")
        if self.role not in ("settlement", "income_credit"):
            raise ValueError("Unbekannte Depot-Kontorolle")
        for value in (self.valid_from, self.valid_to):
            if value is not None:
                try:
                    if date.fromisoformat(value).isoformat() != value:
                        raise ValueError
                except ValueError as exc:
                    raise ValueError("Gültigkeitsdaten müssen ISO-Daten sein") from exc
        if self.valid_from and self.valid_to and self.valid_from > self.valid_to:
            raise ValueError("Gültigkeitsende liegt vor dem Beginn")


@dataclass(frozen=True, slots=True)
class InstrumentIdentifier:
    provider: str
    identifier_type: str
    context: str
    value: str

    def __post_init__(self):
        if not self.provider.strip() or not self.identifier_type.strip() or not self.context.strip() or not self.value.strip():
            raise ValueError("Instrumentkennung benötigt Anbieter, Typ, Kontext und Wert")


@dataclass(frozen=True, slots=True)
class Instrument:
    instrument_id: str
    name: str
    asset_type: str
    isin: str | None = None
    wkn: str | None = None
    revision: int = 1
    identifiers: tuple[InstrumentIdentifier, ...] = ()
    review_status: Literal["auto_created", "confirmed"] = "confirmed"
    created_by_import_id: str | None = None
    reviewed_at: str | None = None
    ter_percent: ExactValue | None = None  # V10-180: laufende Kosten in % p. a., gepflegt; None = unbekannt


@dataclass(frozen=True, slots=True)
class InstrumentInput:
    name: str
    asset_type: str
    isin: str | None = None
    wkn: str | None = None
    instrument_id: str | None = None
    identifiers: tuple[InstrumentIdentifier, ...] = ()

    def __post_init__(self):
        _required(self.name, "name")
        _required(self.asset_type, "asset_type")
        if any(not item.provider.strip() or not item.identifier_type.strip() or not item.context.strip() or not item.value.strip() for item in self.identifiers):
            raise ValueError("Instrumentkennungen benötigen Anbieter, Typ, Kontext und Wert")
        supplied = [(item.provider, item.identifier_type, item.context, item.value) for item in self.identifiers]
        if len(supplied) != len(set(supplied)):
            raise ValueError("Instrumentkennungen dürfen nicht doppelt angegeben werden")
        if any(item.provider == "instrument" and item.identifier_type in {"ISIN", "WKN"} for item in self.identifiers):
            raise ValueError("ISIN/WKN werden über die dedizierten Felder angegeben")


@dataclass(frozen=True, slots=True)
class OpenFigiSuggestion:
    name: str
    asset_type: str | None
    ticker: str | None
    figi: str | None
    security_type: str | None
    identifier: str
    exch_code: str | None = None

    def __post_init__(self):
        _required(self.name, "name")
        _required(self.identifier, "identifier")


@dataclass(frozen=True, slots=True)
class OpenFigiLookupResult:
    instrument_id: str | None
    instrument_revision: int | None
    suggestion: OpenFigiSuggestion | None = None
    message: str | None = None


@dataclass(frozen=True, slots=True)
class FundCharacteristic:
    instrument_id: str
    fund_type: Literal["equity", "mixed", "real_estate", "other"]
    partial_exemption_rate: ExactValue
    valid_from: date
    valid_to: date | None
    source_document_id: str
    revision: int


@dataclass(frozen=True, slots=True)
class FundCharacteristicInput:
    instrument_id: str
    fund_type: Literal["equity", "mixed", "real_estate", "other"]
    partial_exemption_rate: ExactValue
    valid_from: date
    valid_to: date | None
    source_document_id: str
    expected_revision: int | None

    def __post_init__(self):
        _required(self.instrument_id, "instrument_id")
        _required(self.source_document_id, "source_document_id")
        _decimal(self.partial_exemption_rate, "partial_exemption_rate", required=True)
        if self.fund_type not in {"equity", "mixed", "real_estate", "other"}:
            raise ValueError("Fondstyp ungültig")
        if compare_decimal_text(self.partial_exemption_rate.text, "0") < 0 or compare_decimal_text(self.partial_exemption_rate.text, "1") > 0:
            raise ValueError("Teilfreistellungsquote muss zwischen 0 und 1 liegen")
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("Gültigkeitszeitraum ist ungültig")
        if self.expected_revision is not None and self.expected_revision < 1:
            raise ValueError("Erwartete Revision muss positiv sein")


LEGAL_PARTIAL_EXEMPTION_RATES = {"0": "other", "0.15": "mixed", "0.3": "equity", "0.6": "real_estate", "0.8": "real_estate"}
"""V10-217: gesetzliche Teilfreistellungssätze (§ 20 InvStG) als kanonischer Dezimaltext → Fondsart."""


@dataclass(frozen=True, slots=True)
class FundCharacteristicEvidence:
    """Ein Beleg zur Teilfreistellungsquote: ausgewiesener Satz (``stated``) oder aus Vorabpauschale vor Teilfreistellung
    und Bemessungsgrundlage abgeleitet (``derived``, nur bei gesetzlichem Satz)."""
    document_id: str
    as_of: date | None
    rate: ExactValue
    source: Literal["stated", "derived"]


@dataclass(frozen=True, slots=True)
class FundCharacteristicSuggestion:
    """V10-217: Vorschlag der Teilfreistellungsquote je Fonds aus Belegen; gilt erst nach Bestätigung.

    ``status``: ``none`` (kein Beleg), ``suggested`` (ein gesetzlicher Satz), ``conflict`` (Belege widersprechen sich
    oder nennen keinen gesetzlichen Satz), ``confirmed`` (bestätigte Quote passt zu allen Belegen), ``contradicted``
    (bestätigte Quote, aber ein Beleg nennt einen anderen Satz)."""
    instrument_id: str
    status: Literal["none", "suggested", "conflict", "confirmed", "contradicted"]
    fund_type: Literal["equity", "mixed", "real_estate", "other"] | None
    rate: ExactValue | None
    valid_from: date | None
    source_document_id: str | None
    evidence: tuple[FundCharacteristicEvidence, ...]
    confirmed: FundCharacteristic | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class BaseRateInput:
    """V10-218: Basiszins der Vorabpauschale eines Kalenderjahres als Anteil (0.0253 = 2,53 %), mit Quelle."""
    tax_year: int
    rate: ExactValue
    source: str
    published_on: date | None
    expected_revision: int | None

    def __post_init__(self):
        if not isinstance(self.tax_year, int) or not 2018 <= self.tax_year <= 2100:
            raise ValueError("Steuerjahr muss zwischen 2018 und 2100 liegen")
        _decimal(self.rate, "rate", required=True)
        if compare_decimal_text(self.rate.text, "-1") < 0 or compare_decimal_text(self.rate.text, "1") > 0:
            raise ValueError("Basiszins muss als Anteil zwischen -1 und 1 angegeben werden")
        _required(self.source, "source")
        if self.expected_revision is not None and self.expected_revision < 1:
            raise ValueError("Erwartete Revision muss positiv sein")


@dataclass(frozen=True, slots=True)
class BaseRate:
    tax_year: int
    rate: ExactValue
    source: str
    published_on: date | None
    revision: int


@dataclass(frozen=True, slots=True)
class AdvanceTaxCheck:
    """V10-219: Rückrechnung einer belegten Vorabpauschale (je Mitteilung, Fonds und Depot) gegen den Beleg.

    Berechnete Werte exakt (RationalAmount); None = unbekannt, Gründe in ``reasons``. ``units`` sind die Stücke am
    Jahresende, ``weighted_units`` nach Zwölftelung. ``status``: match (≤ 0,01), rounding (≤ 0,10), price (≤ 1 %), deviation, unknown;
    maßgeblich ist der Vergleich der Vorabpauschale, sonst der steuerpflichtige Betrag."""
    notice_id: str
    document_id: str
    instrument_id: str
    depot_account_id: str | None
    calendar_year: int
    accrual_date: date
    currency: str | None
    units: RationalAmount | None
    weighted_units: RationalAmount | None
    price_start: RationalAmount | None
    price_start_date: date | None
    price_end: RationalAmount | None
    price_end_date: date | None
    base_rate: ExactValue | None
    distributions_per_unit: RationalAmount | None
    base_yield_per_unit: RationalAmount | None
    cap_per_unit: RationalAmount | None
    advance_per_unit: RationalAmount | None
    advance: RationalAmount | None
    partial_exemption_rate: ExactValue | None
    taxable: RationalAmount | None
    stated_advance: ExactValue | None
    stated_taxable: ExactValue | None
    advance_difference: RationalAmount | None
    taxable_difference: RationalAmount | None
    status: Literal["match", "rounding", "price", "deviation", "unknown"]
    reasons: tuple[str, ...]
    # Prüfhilfe: Jahresanfangskurs, mit dem die Bank laut Beleg gerechnet haben muss (nur ohne Deckel und Ausschüttung).
    implied_price_start: RationalAmount | None = None


@dataclass(frozen=True, slots=True)
class AdvanceTaxForecastLine:
    """V10-220: Prognose der Vorabpauschale des laufenden Kalenderjahres je Fonds und Depot (berechnet, nicht belegt).

    ``upper_*`` = Obergrenze ohne Deckel (nur bisherige Ausschüttungen), ``estimated_*`` = Schätzung mit dem letzten
    belegten Kurs als Jahresendkurs (Kursdatum ``price_estimate_date``). Stücke: heutiger Bestand bis Jahresende."""
    depot_account_id: str
    instrument_id: str
    units: RationalAmount | None
    weighted_units: RationalAmount | None
    price_start: RationalAmount | None
    price_start_date: date | None
    price_estimate: RationalAmount | None
    price_estimate_date: date | None
    base_rate: ExactValue | None
    distributions_per_unit: RationalAmount | None
    upper_advance: RationalAmount | None
    estimated_advance: RationalAmount | None
    partial_exemption_rate: ExactValue | None
    upper_taxable: RationalAmount | None
    estimated_taxable: RationalAmount | None
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AdvanceTaxForecastSubject:
    """Summe je Steuerbezug (Bank/Inhaber) gegen den Freistellungsauftrag des Zuflussjahres und erwartete Steuer.

    Summen nur, wenn alle Zeilen bekannt sind (sonst None). Steuer: KapSt 25 % und Soli 5,5 % auf den die Freistellung
    übersteigenden Betrag; mit Kirchensteuerpflicht unbekannt (Satz nicht erfasst). ``cash_account_ids``: Referenz-
    konten der Depots, über die die Steuer im Januar belastet wird (leer = keine Angabe, z. B. Anteilsverkauf bei FNZ)."""
    tax_subject_id: str | None
    label: str
    depot_account_ids: tuple[str, ...]
    upper_taxable: RationalAmount | None
    estimated_taxable: RationalAmount | None
    exemption_available: ExactValue | None
    upper_tax: RationalAmount | None
    estimated_tax: RationalAmount | None
    estimated_capital_gains_tax: RationalAmount | None
    estimated_solidarity_surcharge: RationalAmount | None
    exemption_after_estimate: RationalAmount | None
    cash_account_ids: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AdvanceTaxForecast:
    calendar_year: int
    accrual_year: int
    as_of: date
    lines: tuple[AdvanceTaxForecastLine, ...]
    subjects: tuple[AdvanceTaxForecastSubject, ...]
    data_revision: int


@dataclass(frozen=True, slots=True)
class AdvanceTaxRecalculation:
    tax_year: int
    checks: tuple[AdvanceTaxCheck, ...]
    data_revision: int


@dataclass(frozen=True, slots=True)
class MarketPriceInput:
    instrument_id: str
    as_of: date
    price: ExactValue | None
    currency: str
    source: str
    fetched_at: str
    completeness: Literal["complete", "incomplete", "unknown"]

    def __post_init__(self):
        _required(self.instrument_id, "instrument_id")
        _required(self.currency, "currency")
        _required(self.source, "source")
        _required(self.fetched_at, "fetched_at")
        try:
            fetched = datetime.fromisoformat(self.fetched_at)
        except ValueError as error:
            raise ValueError("fetched_at muss ein ISO-Zeitstempel sein") from error
        if fetched.tzinfo is None or fetched.utcoffset() is None:
            raise ValueError("fetched_at benötigt eine Zeitzone")
        if self.completeness not in {"complete", "incomplete", "unknown"}:
            raise ValueError("Kursvollständigkeit muss complete, incomplete oder unknown sein")
        if self.price is None and self.completeness != "unknown":
            raise ValueError("Fehlender Kurs muss als unknown markiert sein")
        if self.price is not None:
            _decimal(self.price, "price", required=True)
            if compare_decimal_text(self.price.text, "0") < 0:
                raise ValueError("Kurs darf nicht negativ sein")


@dataclass(frozen=True, slots=True)
class MarketPrice:
    price_id: str
    instrument_id: str
    as_of: date
    price: ExactValue | None
    currency: str
    source: str
    fetched_at: str
    completeness: Literal["complete", "incomplete", "unknown"]
    revision: int


@dataclass(frozen=True, slots=True)
class StoredPrice:
    """V10-501: ein gespeicherter oder gelöschter Kurs."""
    price_id: str
    day: date
    price: str | None
    currency: str
    source: str
    revision: int


@dataclass(frozen=True, slots=True)
class StoredPrices:
    """V10-501: Kurse eines Wertpapiers in einem Jahr, neueste zuerst; dazu alle gelöschten."""
    years: tuple[int, ...]
    year: int | None
    prices: tuple[StoredPrice, ...]
    deleted: tuple[StoredPrice, ...]


@dataclass(frozen=True, slots=True)
class MarketValueLine:
    instrument_id: str
    quantity: ExactValue | None
    price: ExactValue | None
    price_as_of: date | None
    currency: str | None
    value: RationalAmount | None
    completeness: Literal["complete", "incomplete", "unknown"]
    sources: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MarketValueReport:
    as_of: date
    lines: tuple[MarketValueLine, ...]
    data_revision: int


@dataclass(frozen=True, slots=True)
class ExchangeRateInput:
    base_currency: str
    quote_currency: str
    as_of: date
    rate: ExactValue
    source: str
    fetched_at: str
    completeness: Literal["complete", "incomplete", "unknown"] = "complete"

    def __post_init__(self):
        _required(self.base_currency, "base_currency")
        _required(self.quote_currency, "quote_currency")
        _required(self.source, "source")
        _required(self.fetched_at, "fetched_at")
        base, quote = self.base_currency.strip().upper(), self.quote_currency.strip().upper()
        if len(base) != 3 or not base.isalpha() or len(quote) != 3 or not quote.isalpha() or base == quote:
            raise ValueError("Wechselkurs benötigt zwei verschiedene dreistellige Währungscodes")
        _decimal(self.rate, "rate", required=True)
        if compare_decimal_text(self.rate.text, "0") <= 0:
            raise ValueError("Wechselkurs muss positiv sein")
        try:
            fetched = datetime.fromisoformat(self.fetched_at)
        except ValueError as error:
            raise ValueError("fetched_at muss ein ISO-Zeitstempel sein") from error
        if fetched.tzinfo is None or fetched.utcoffset() is None:
            raise ValueError("fetched_at benötigt eine Zeitzone")
        if self.completeness not in {"complete", "incomplete", "unknown"}:
            raise ValueError("Kursvollständigkeit ungültig")


@dataclass(frozen=True, slots=True)
class ExchangeRate:
    rate_id: str
    base_currency: str
    quote_currency: str
    as_of: date
    rate: ExactValue
    source: str
    fetched_at: str
    completeness: Literal["complete", "incomplete", "unknown"]
    revision: int


@dataclass(frozen=True, slots=True)
class CurrencyConversionInput:
    amount: ExactValue
    from_currency: str
    to_currency: str
    rate_id: str
    expected_data_revision: int

    def __post_init__(self):
        _decimal(self.amount, "amount", required=True)
        _required(self.from_currency, "from_currency")
        _required(self.to_currency, "to_currency")
        _required(self.rate_id, "rate_id")
        if self.expected_data_revision < 1:
            raise ValueError("expected_data_revision muss positiv sein")
        if self.from_currency.strip().upper() == self.to_currency.strip().upper():
            raise ValueError("Umrechnung benötigt verschiedene Währungen")


@dataclass(frozen=True, slots=True)
class CurrencyConversion:
    amount: ExactValue
    converted_amount: RationalAmount
    from_currency: str
    to_currency: str
    rate_id: str
    rate: ExactValue
    rate_as_of: date
    source: str
    converted: Literal[True] = True
    data_revision: int = 1


@dataclass(frozen=True, slots=True)
class OpeningBalanceInput:
    opening_id: str
    account_id: str
    effective_date: date
    currency: str | None = None
    amount: ExactValue | None = None
    instrument_id: str | None = None
    quantity: ExactValue | None = None
    acquired_on: date | None = None
    acquisition_cost: ExactValue | None = None
    cost_currency: str | None = None
    note: str | None = None

    def __post_init__(self):
        _required(self.opening_id, "opening_id")
        _required(self.account_id, "account_id")
        money = self.currency is not None or self.amount is not None
        quantity = self.instrument_id is not None or self.quantity is not None or self.acquisition_cost is not None or self.cost_currency is not None or self.acquired_on is not None
        if money == quantity:
            raise ValueError("Eröffnung muss genau eine Geld- oder Mengenposition enthalten")
        if money:
            _required(self.currency or "", "currency")
            _decimal(self.amount, "amount", required=True)
        else:
            _required(self.instrument_id or "", "instrument_id")
            _decimal(self.quantity, "quantity", required=True)
            if compare_decimal_text(self.quantity.text, "0") < 0:
                raise ValueError("Eröffnungsmenge muss positiv sein")
            if compare_decimal_text(self.quantity.text, "0") == 0 and (self.acquired_on is not None or self.acquisition_cost is not None):
                raise ValueError("Ein Eröffnungsbestand von 0 Stück hat kein Anschaffungsdatum und keine Anschaffungskosten")
            _decimal(self.acquisition_cost, "acquisition_cost")
            if self.acquisition_cost is not None and (self.acquisition_cost.text.startswith("-") or not self.cost_currency):
                raise ValueError("Bekannte Anschaffungskosten benötigen Währung und dürfen nicht negativ sein")
            if self.acquisition_cost is None and self.cost_currency is not None:
                raise ValueError("Kostenwährung ohne belegten Kostenbetrag bleibt unbekannt")


@dataclass(frozen=True, slots=True)
class OpeningBalance:
    opening_id: str
    event_id: str
    position_id: str
    lot_id: str | None
    account_id: str
    effective_date: date
    amount: ExactValue | None
    quantity: ExactValue | None
    currency: str | None
    instrument_id: str | None
    cost_basis_status: Literal["not_applicable", "known", "unknown"]
    acquired_on: date | None = None
    acquisition_cost: ExactValue | None = None
    cost_currency: str | None = None
    note: str | None = None
    source_kind: Literal["manual", "report"] = "manual"
    history_scope: Literal["starting_balance"] = "starting_balance"


@dataclass(frozen=True, slots=True)
class AccountPage:
    items: tuple[Account, ...]
    next_cursor: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class InstrumentPage:
    items: tuple[Instrument, ...]
    next_cursor: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class ImportSummary:
    import_id: str
    job_id: str
    started_at: str
    import_status: Literal["started", "preview", "committed", "cancelled", "failed", "rolled_back"]
    job_status: Literal["queued", "running", "needs_review", "completed", "failed", "cancelled"]
    filenames: tuple[str, ...]
    candidate_count: int
    committed: bool
    # Sekunden vom Start bis zum ersten Abschluss des Einlesens; None = noch laufend oder vor Migration 0047 unbekannt.
    read_seconds: int | None = None
    bank: str | None = None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class ImportPage:
    items: tuple[ImportSummary, ...]
    next_cursor: str | None
    data_revision: int
    open_count: int = 0


@dataclass(frozen=True, slots=True)
class ImportFolderSummary:
    """V10-130: ein Ordner der Importübersicht; Zähler enthalten Unterordner, direct_count nur eigene Dateien."""

    folder: str | None
    name: str
    depth: int
    file_count: int
    direct_count: int
    committed: int
    open: int
    rolled_back: int
    failed: int
    last_started_at: str | None


@dataclass(frozen=True, slots=True)
class ImportFolderPage:
    items: tuple[ImportFolderSummary, ...]
    data_revision: int


@dataclass(frozen=True, slots=True)
class ImportFolderFile:
    document_id: str
    name: str
    import_id: str
    job_id: str
    started_at: str
    import_status: str
    document_status: str | None


@dataclass(frozen=True, slots=True)
class ImportFolderFilePage:
    folder: str | None
    items: tuple[ImportFolderFile, ...]
    next_cursor: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class DeleteImportContribution:
    import_id: str
    target_type: str
    target_id: str
    reason: str
    name: str | None = None


@dataclass(frozen=True, slots=True)
class DeleteImportPreview:
    import_ids: tuple[str, ...]
    data_revision: int
    blocking_contributions: tuple[DeleteImportContribution, ...]
    instrument_origins: tuple[DeleteImportContribution, ...]


def normalize_source_folder(value: str | None) -> str | None:
    """V10-130: relativer Ordner eines hochgeladenen Belegs (ohne Dateiname); leer → None.

    Schrägstriche vereinheitlicht, leere und „.“-Teile entfernt; „..“, Steuerzeichen und überlange Pfade sind ungültig."""
    if value is None:
        return None
    parts = [part.strip() for part in str(value).replace("\\", "/").split("/")]
    parts = [part for part in parts if part and part != "."]
    if not parts:
        return None
    if any(part == ".." or len(part) > 200 or any(ord(char) < 32 for char in part) for part in parts):
        raise ValueError("Ordnerangabe ist ungültig")
    folder = "/".join(parts)
    if len(folder) > 500:
        raise ValueError("Ordnerangabe ist zu lang")
    return folder


@dataclass(frozen=True, slots=True)
class ImportStart:
    document_ids: tuple[str, ...]
    account_hint: str | None = None
    source_folders: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        if not self.document_ids or any(not value.strip() for value in self.document_ids):
            raise ValueError("Mindestens eine Dokument-ID ist erforderlich")
        normalized = {}
        for document_id, folder in self.source_folders:
            if document_id not in self.document_ids:
                raise ValueError("Ordnerangabe für ein Dokument außerhalb des Imports")
            value = normalize_source_folder(folder)
            if value is not None:
                normalized.setdefault(document_id, value)
        object.__setattr__(self, "source_folders", tuple(normalized.items()))


@dataclass(frozen=True, slots=True)
class DocumentUpload:
    """Bytes aus einem Upload; enthält ausdrücklich keinen Serverpfad."""
    original_name: str
    content: bytes
    account_hint: str | None = None
    password: str | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        _required(self.original_name, "original_name")
        if not isinstance(self.content, bytes) or not self.content:
            raise ValueError("PDF-Inhalt muss als nichtleerer Bytewert vorliegen")


@dataclass(frozen=True, slots=True)
class ImportJob:
    job_id: str
    import_id: str
    state: Literal["queued", "running", "needs_review", "completed", "cancelled", "failed"]
    progress: int
    revision: int
    error_code: ErrorCode | None = None
    document_count: int = 0
    completed_documents: int = 0
    cancel_requested: bool = False
    # Sekunden vom Start bis zum ersten Abschluss des Einlesens; None = noch laufend oder unbekannt.
    read_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class StatementGap:
    """V10-499: Startsaldo eines Auszugs weicht vom gebuchten Stand ab; ``difference`` = Auszug minus Portman."""
    account_id: str
    currency: str
    day: date
    stated: str
    booked: str
    difference: str
    last_match: date | None = None
    undercounted_start: bool = False  # V10-500: erste Buchungen fehlen im Saldo, Startsaldo ist berichtigbar
    stale_closing: bool = False      # V10-504: Restsaldo einer Kontoauflösung passt nach einem späteren Import nicht mehr


@dataclass(frozen=True, slots=True)
class OpeningCorrectionAccount:
    """V10-500: Konto einer Startsaldo-Korrektur mit heutigem Stand vorher und nachher."""
    account_id: str
    currency: str
    old_opening: date | None
    new_opening: date | None
    balance_before: str | None
    balance_after: str | None
    unbalanced: bool = False         # aufgelöstes Konto stand auf 0 und stünde danach nicht mehr auf 0


@dataclass(frozen=True, slots=True)
class OpeningCorrectionEntry:
    entry_id: str
    account_id: str
    day: date
    amount: str
    currency: str
    text: str | None
    selected: bool
    new_amount: str | None = None    # Kontoauflösung: berichtigter Betrag, sonst entfällt die Umbuchung
    credit_kept: bool = False        # Gutschrift ist belegt und bleibt; nur die Abbuchung am aufgelösten Konto entfällt


@dataclass(frozen=True, slots=True)
class OpeningCorrection:
    """Ergebnis bzw. Vorschau: Konten, entfallende Kontoauflösungen, wählbare manuelle Buchungen, verbleibende Lücken."""
    accounts: tuple[OpeningCorrectionAccount, ...]
    closings: tuple[OpeningCorrectionEntry, ...]
    manual_bookings: tuple[OpeningCorrectionEntry, ...]
    remaining_gaps: tuple[StatementGap, ...]
    data_revision: int


@dataclass(frozen=True, slots=True)
class PreviewAccountSection:
    section_id: str
    account_id: str | None
    account_context: str | None
    report_section: str | None
    account_suggestions: tuple[str, ...] = ()
    opening_date: date | None = None
    opening_balance: ExactValue | None = None
    closing_date: date | None = None
    closing_balance: ExactValue | None = None
    currency: str | None = None
    evidence_ids: tuple[str, ...] = ()
    previous_closing_date: date | None = None
    previous_closing_balance: ExactValue | None = None
    chain_status: Literal["matched", "mismatch", "gap", "unknown"] = "unknown"
    chain_message: str | None = None
    card_last_four: str | None = None


@dataclass(frozen=True, slots=True)
class ImportDocumentResult:
    document_id: str
    name: str
    status: Literal["queued", "parsed", "needs_review", "information", "unsupported", "failed", "cancelled", "duplicate_file"]
    document_type: str | None
    plugin_id: str | None
    plugin_version: str | None
    handler_id: str | None
    parser_schema_version: str | None
    warning_messages: tuple[str, ...] = ()
    error_code: ErrorCode | None = None
    parser_package_version: str | None = None
    parser_api_version: str | None = None
    extraction_preparation_version: str | None = None
    parser_issues: tuple["PreviewIssue", ...] = ()
    account_sections: tuple[PreviewAccountSection, ...] = ()


@dataclass(frozen=True, slots=True)
class Conflict:
    code: ErrorCode
    message: str
    candidate_id: str
    related_event_id: str | None = None


@dataclass(frozen=True, slots=True)
class LinkTarget:
    event_id: str
    kind: str
    booking_date: date
    amount: ExactValue | None
    currency: str | None
    account_ids: tuple[str, ...]
    reason: str
    # Buchungsbeschreibung des Ziels (TransactionSummary.description); None in älteren Vorschauen.
    description: str | None = None


@dataclass(frozen=True, slots=True)
class DividendReversalTarget:
    """Ein bestätigbares Paar aus ursprünglicher Gutschrift und tatsächlicher Kontobelastung."""

    original_event_id: str
    original_booking_date: date
    original_amount: ExactValue
    original_currency: str
    original_account_id: str
    instrument_id: str
    cash_event_id: str
    cash_booking_date: date
    cash_amount: ExactValue
    cash_currency: str
    cash_account_id: str
    match_reason: str


@dataclass(frozen=True, slots=True)
class PreviewItem:
    candidate_id: str
    kind: str
    disposition: Literal["unclassified", "existing", "complement", "conflict"]
    account_ids: tuple[str, ...]
    instrument_ids: tuple[str, ...]
    amounts: tuple[tuple[str, ExactValue | None, str | None], ...]
    effective_dates: tuple[date | None, ...]
    description: str | None
    conflicts: tuple[Conflict, ...] = ()
    document_id: str = ""
    document_name: str = ""
    document_type: str | None = None
    plugin_id: str | None = None
    plugin_version: str | None = None
    handler_id: str | None = None
    parser_schema_version: str | None = None
    suggested_kind: str | None = None
    movements: tuple["PreviewMovement", ...] = ()
    components: tuple["PreviewComponent", ...] = ()
    dates: tuple["PreviewDate", ...] = ()
    references: tuple[tuple[str, str | None], ...] = ()
    original_text: str | None = None
    source_evidence: tuple["PreviewEvidence", ...] = ()
    warnings: tuple["PreviewIssue", ...] = ()
    balance_checks: tuple["PreviewBalanceCheck", ...] = ()
    missing_fields: tuple[str, ...] = ()
    missing_codes: tuple[str, ...] = ()  # Code je missing_fields-Eintrag, gleiche Reihenfolge; alte DTOs dürfen leer sein.
    review_status: Literal["complete_candidate", "needs_review", "error", "information", "duplicate_file"] = "needs_review"
    revision: int = 1
    parser_package_version: str | None = None
    parser_api_version: str | None = None
    extraction_preparation_version: str | None = None
    instrument_resolution: Literal["not_applicable", "existing", "will_create", "unresolved"] = "not_applicable"
    instrument_message: str | None = None
    counterparty: str | None = None
    counterparty_evidence_ids: tuple[str, ...] = ()
    purpose: str | None = None
    purpose_evidence_ids: tuple[str, ...] = ()
    report_snapshot: "PreviewReportSnapshot | None" = None
    link_targets: tuple[LinkTarget, ...] = ()


@dataclass(frozen=True, slots=True)
class FieldEvidence:
    field_name: str
    evidence: tuple["PreviewEvidence", ...] = ()

    def __post_init__(self):
        _required(self.field_name, "field_name")


@dataclass(frozen=True, slots=True)
class PreviewReportPosition:
    instrument_id: str | None
    security_id: str | None
    security_name: str | None
    quantity: ExactValue | None
    evidence_ids: tuple[str, ...] = ()
    market_value: ExactValue | None = None
    market_value_currency: str | None = None
    purchase_value: ExactValue | None = None
    purchase_value_currency: str | None = None
    gain_loss: ExactValue | None = None
    gain_loss_currency: str | None = None
    accrued_interest: ExactValue | None = None
    accrued_interest_currency: str | None = None
    financial_evidence_ids: tuple[str, ...] = ()
    financial_evidence: tuple[FieldEvidence, ...] = ()
    price: ExactValue | None = None
    price_currency: str | None = None
    price_date: date | None = None
    custody_type: str | None = None
    security_identifier_type: Literal["ISIN", "WKN"] | None = None
    # Parser 0.13.0 (Auftrag 4.29): zusätzlich belegte WKN neben einer ISIN-Kennung.
    security_wkn: str | None = None
    entry_price: ExactValue | None = None
    entry_price_currency: str | None = None
    parser_position_id: str | None = None


@dataclass(frozen=True, slots=True)
class PreviewReportSnapshot:
    snapshot_id: str
    depot_account_id: str | None
    depot_number: str | None
    as_of: date | None
    positions: tuple[PreviewReportPosition, ...]
    complete: bool
    evidence_ids: tuple[str, ...] = ()
    # Bei nicht zugeordneter Depotnummer: vorgeschlagene V10-Depots (comdirect-Unterkontoregel oder Referenzkonto-IBAN).
    depot_suggestions: tuple[str, ...] = ()

    def __post_init__(self):
        _required(self.snapshot_id, "snapshot_id")


@dataclass(frozen=True, slots=True)
class PreviewMovement:
    movement_type: Literal["cash", "quantity"]
    amount: ExactValue | None
    currency: str | None = None
    instrument_id: str | None = None
    instrument_name: str | None = None
    instrument_isin: str | None = None
    instrument_wkn: str | None = None
    instrument_isin_evidence_ids: tuple[str, ...] = ()
    instrument_wkn_evidence_ids: tuple[str, ...] = ()
    instrument_name_evidence_ids: tuple[str, ...] = ()
    instrument_resolution: Literal["not_applicable", "existing", "will_create", "unresolved"] = "not_applicable"
    instrument_resolution_code: str | None = None
    account_id: str | None = None
    account_reference: str | None = None
    #date: date | None = None
    date: DateType | None = None
    date_meaning: str | None = None
    status: str | None = None
    status_evidence_ids: tuple[str, ...] = ()
    booking_date: DateType | None = None
    booking_date_evidence_ids: tuple[str, ...] = ()
    value_date: DateType | None = None
    value_date_evidence_ids: tuple[str, ...] = ()
    direction: str | None = None
    account_assignment: Literal["exact_identifier", "user_hint", "unresolved", "conflict", "depot_reference"] = "unresolved"
    account_context: str | None = None
    # Historischer Finanzreport ohne Konto-IBAN: Kennung „<Stammnummer>/<Abschnittsname>“ des Kontoabschnitts
    # und vorgeschlagene V10-Geldkonten (gleiche BLZ/Stammnummer in der IBAN, passende Kontoart).
    report_section: str | None = None
    account_suggestions: tuple[str, ...] = ()
    report_section_id: str | None = None
    section_opening_date: DateType | None = None
    section_opening_balance: ExactValue | None = None
    section_closing_date: DateType | None = None
    section_closing_balance: ExactValue | None = None
    section_currency: str | None = None
    section_evidence_ids: tuple[str, ...] = ()
    section_previous_closing_date: DateType | None = None
    section_previous_closing_balance: ExactValue | None = None
    section_chain_status: Literal["matched", "mismatch", "gap", "unknown"] = "unknown"
    section_chain_message: str | None = None


@dataclass(frozen=True, slots=True)
class PreviewComponent:
    category: str
    kind: str
    amount: ExactValue | None
    currency: str | None
    effect: str
    counts_as_movement: bool = False
    source_event_key: str | None = None
    tax_year: int | None = None
    tax_account_id: str | None = None
    source_evidence_ids: tuple[str, ...] = ()
    tax_as_of: date | None = None
    rate_base_currency: str | None = None
    rate_quote_currency: str | None = None
    rate_as_of: date | None = None
    rate_type: str | None = None


@dataclass(frozen=True, slots=True)
class PreviewDate:
    value: date | None
    meaning: str
    unknown_reason: str | None = None


@dataclass(frozen=True, slots=True)
class PreviewEvidence:
    evidence_id: str
    page_number: int | None
    field: str | None
    excerpt: str | None
    source_ref: str | None


@dataclass(frozen=True, slots=True)
class PreviewIssue:
    code: str
    severity: str
    message: str
    evidence_id: str | None = None


@dataclass(frozen=True, slots=True)
class PreviewBalanceCheck:
    balance_type: Literal["opening", "closing"]
    status: Literal["matched", "mismatch", "unknown"]
    account_id: str | None
    as_of: date | None
    reported_amount: ExactValue | None
    indexed_amount: ExactValue | None
    currency: str | None
    message: str
    source_evidence: tuple["PreviewEvidence", ...] = ()
    data_revision: int | None = None


@dataclass(frozen=True, slots=True)
class ImportPreview:
    import_id: str
    revision: int
    data_revision: int
    items: tuple[PreviewItem, ...]
    documents: tuple[ImportDocumentResult, ...] = ()
    decisions: tuple["RecordedDecision", ...] = ()


@dataclass(frozen=True, slots=True)
class CandidateReviewState:
    candidate_id: str
    candidate_revision: int
    decision: str | None
    allowed_actions: tuple[str, ...]
    automatic_action: str | None
    automatic_target_id: str | None
    blocker_code: str | None
    blocker_message: str | None
    resolved: bool
    group: str
    bulk_acceptable: bool
    bulk_unmatched: bool


@dataclass(frozen=True, slots=True)
class ImportReviewState:
    import_id: str
    preview_revision: int
    items: tuple[CandidateReviewState, ...]
    events: int
    cash_movements: int
    quantity_movements: int
    unresolved: int
    undecided: int
    auto_accept: int
    pending: int
    commit_ready: bool
    commit_blocker_code: str | None = None
    commit_blocker_message: str | None = None


@dataclass(frozen=True, slots=True)
class RecordedDecision:
    candidate_id: str
    candidate_revision: int
    preview_revision: int
    decision: "ConflictDecision"


@dataclass(frozen=True, slots=True)
class ConflictDecision:
    candidate_id: str
    decision: Literal["accept", "accept_unmatched", "link", "ignore", "assign_account", "park"]
    target_id: str | None = None
    account_id: str | None = None
    candidate_revision: int = 1
    related_event_id: str | None = None

    def __post_init__(self):
        _required(self.candidate_id, "candidate_id")
        if self.candidate_revision < 1:
            raise ValueError("candidate_revision muss positiv sein")


@dataclass(frozen=True, slots=True)
class CommitImport:
    import_id: str
    preview_revision: int
    request_id: str

    def __post_init__(self):
        _required(self.import_id, "import_id")
        _required(self.request_id, "request_id")
        if self.preview_revision < 1:
            raise ValueError("preview_revision muss positiv sein")


@dataclass(frozen=True, slots=True)
class CommitReport:
    import_id: str
    event_ids: tuple[str, ...]
    data_revision: int
    replayed: bool
    created_event_ids: tuple[str, ...] = ()
    linked_event_ids: tuple[str, ...] = ()
    created_instrument_ids: tuple[str, ...] = ()
    report_snapshot_ids: tuple[str, ...] = ()
    parked_assignment_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RollbackSelection:
    import_ids: tuple[str, ...] = ()
    all_imports: bool = False

    def __post_init__(self):
        if bool(self.import_ids) == self.all_imports or any(not value.strip() for value in self.import_ids):
            raise ValueError("Entweder Import-IDs oder ausdrücklich alle Importe auswählen")


@dataclass(frozen=True, slots=True)
class RollbackContribution:
    contribution_id: str
    import_id: str
    event_id: str | None
    document_id: str | None
    target_type: str
    field_name: str
    action: str
    value_text: str | None


@dataclass(frozen=True, slots=True)
class RollbackPreview:
    plan_id: str
    revision: int
    import_ids: tuple[str, ...]
    affected_event_ids: tuple[str, ...]
    unresolved_dependencies: tuple[str, ...]
    affected_contribution_ids: tuple[str, ...] = ()
    affected_document_links: tuple[str, ...] = ()
    affected_instrument_ids: tuple[str, ...] = ()
    balance_impacts: tuple[str, ...] = ()
    removable_instrument_ids: tuple[str, ...] = ()
    affected_contributions: tuple[RollbackContribution, ...] = ()
    retained_reasons: tuple[str, ...] = ()
    cost_basis_changes: tuple[str, ...] = ()  # 4.69 T2: Wirkung auf vom Zweitbeleg ergänzte Tranchenwerte, je Tranche ein Text
    warnings: tuple[str, ...] = ()  # V10-447: Folgen außerhalb der Auswahl, z. B. Belege mit übersprungener gleicher Zeile


@dataclass(frozen=True, slots=True)
class ExecuteRollback:
    plan_id: str
    expected_revision: int
    request_id: str

    def __post_init__(self):
        _required(self.plan_id, "plan_id")
        _required(self.request_id, "request_id")


@dataclass(frozen=True, slots=True)
class RollbackReport:
    removed_import_ids: tuple[str, ...]
    retained_event_ids: tuple[str, ...]
    data_revision: int
    replayed: bool
    removed_event_ids: tuple[str, ...] = ()
    removed_instrument_ids: tuple[str, ...] = ()
    removed_position_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Search:
    text: str = ""
    account_ids: tuple[str, ...] = ()
    instrument_ids: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    completeness: str | None = None
    counterparty: str | None = None
    purpose: str | None = None
    category_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    currency: str | None = None
    minimum: ExactValue | None = None
    maximum: ExactValue | None = None
    include_inactive_accounts: bool = True
    cursor: str | None = None
    limit: int = 100

    def __post_init__(self):
        _decimal(self.minimum, "minimum")
        _decimal(self.maximum, "maximum")
        if self.minimum and self.maximum and self.minimum.text and self.maximum.text:
            from portman_v10.domain.values import compare_decimal_text
            if compare_decimal_text(self.minimum.text, self.maximum.text) > 0:
                raise ValueError("minimum darf maximum nicht überschreiten")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from darf date_to nicht überschreiten")
        if self.completeness not in (None, "complete", "incomplete", "unknown"):
            raise ValueError("completeness muss complete, incomplete oder unknown sein")
        if not 1 <= self.limit <= 500:
            raise ValueError("limit muss zwischen 1 und 500 liegen")


@dataclass(frozen=True, slots=True)
class TransactionSummary:
    event_id: str
    booking_date: date
    kind: str
    description: str
    account_ids: tuple[str, ...] = ()
    instrument_ids: tuple[str, ...] = ()
    amount: ExactValue | None = None
    currency: str | None = None
    active: bool = True
    completeness: str = "complete"
    quantity: ExactValue | None = None
    quantity_instrument_id: str | None = None
    cash_flow_classification: Literal["external_inflow", "external_outflow", "internal_transfer", "income", "expense", "unknown"] = "unknown"
    cash_flow_source: Literal["manual", "import"] | None = None
    transfer_pair_event_id: str | None = None
    counterparty: str | None = None
    purpose: str | None = None
    counterparty_evidence_ids: tuple[str, ...] = ()
    purpose_evidence_ids: tuple[str, ...] = ()
    category_id: str | None = None
    category_name: str | None = None
    category_source: Literal["manual", "rule"] | None = None
    category_rule_id: str | None = None
    completeness_reasons: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CashFlowClassificationInput:
    event_id: str
    classification: Literal["external_inflow", "external_outflow", "internal_transfer", "income", "expense", "unknown"]
    expected_data_revision: int
    linked_event_id: str | None = None

    def __post_init__(self):
        _required(self.event_id, "event_id")
        if self.classification not in {"external_inflow", "external_outflow", "internal_transfer", "income", "expense", "unknown"}:
            raise ValueError("Ungültige Zahlungsstrom-Einordnung")
        if self.expected_data_revision < 1:
            raise ValueError("expected_data_revision muss positiv sein")
        if self.linked_event_id is not None:
            _required(self.linked_event_id, "linked_event_id")
            if self.linked_event_id == self.event_id:
                raise ValueError("Ein Vorgang kann nicht mit sich selbst verknüpft werden")
        if self.classification != "internal_transfer" and self.linked_event_id is not None:
            raise ValueError("Nur interne Überträge dürfen mit einem zweiten Vorgang verknüpft werden")


@dataclass(frozen=True, slots=True)
class ClearCashFlowClassificationInput:
    event_id: str
    expected_data_revision: int

    def __post_init__(self):
        _required(self.event_id, "event_id")
        if self.expected_data_revision < 1:
            raise ValueError("expected_data_revision muss positiv sein")


@dataclass(frozen=True, slots=True)
class TransferConfirmationSummary:
    pair_count: int
    data_revision: int


@dataclass(frozen=True, slots=True)
class CashFlowClassification:
    event_id: str
    classification: Literal["external_inflow", "external_outflow", "internal_transfer", "income", "expense", "unknown"]
    source_kind: Literal["manual", "import"] | None
    linked_event_id: str | None
    revision: int


@dataclass(frozen=True, slots=True)
class TransferSuggestionLeg:
    """Eine Seite eines vorgeschlagenen Übertrags: eine einzelne Geldposition auf einem Geldkonto."""

    event_id: str
    account_id: str
    effective_date: date
    amount: ExactValue
    currency: str
    description: str
    position_id: str = ""


@dataclass(frozen=True, slots=True)
class TransferSuggestion:
    """Vorschlag für einen internen Übertrag; wird erst durch classify_cash_flow bestätigt, nie automatisch."""

    outflow: TransferSuggestionLeg
    inflow: TransferSuggestionLeg
    day_difference: int
    ambiguous: bool


@dataclass(frozen=True, slots=True)
class TransferSuggestionPage:
    items: tuple[TransferSuggestion, ...]
    data_revision: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class AmbiguousTransferPlan:
    """Eindeutig auflösbare Paare aus mehrdeutigen Übertragsvorschlägen (application/transfer_matching.py); verknüpft
    wird erst per classify_cash_flow. open_group_count: Gruppen mit mehreren gleich guten, verschiedenen Zuordnungen."""

    pairs: tuple[TransferSuggestion, ...]
    group_count: int
    open_group_count: int
    data_revision: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class PreviousImport:
    """Ein Beleg dieses Uploads ist schon in einem übernommenen oder offenen Import enthalten."""

    document_id: str
    document_name: str
    import_id: str
    status: Literal["committed", "preview"]
    event_count: int


@dataclass(frozen=True, slots=True)
class OverwriteReport:
    """Ergebnis von „Alten Import inklusive Buchungen überschreiben“; document_ids sind für den neuen Import bereit."""

    removed_import_ids: tuple[str, ...]
    removed_event_ids: tuple[str, ...]
    cleared_classification_event_ids: tuple[str, ...]
    document_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DocumentAssignmentSuggestion:
    """Vorgeschlagene vorhandene Buchung für einen offenen Beleg; verknüpft wird erst durch assign_document."""

    event_id: str
    kind: str
    booking_date: date | None
    amount: ExactValue | None
    currency: str | None
    account_id: str | None
    description: str
    # "manual": keine automatische Zuordnung möglich; Buchung im Zeitraum zur ausdrücklichen Wahl (Steuermitteilung).
    match: Literal["exact", "text", "nearby", "tax", "manual"]


@dataclass(frozen=True, slots=True)
class DocumentAssignment:
    """Offener, zugeordneter oder verworfener Zweitbeleg (V10-117)."""

    assignment_id: str
    import_id: str
    document_id: str
    document_name: str
    candidate_id: str
    kind: str
    status: Literal["open", "assigned", "dismissed"]
    booking_date: date | None
    amount: ExactValue | None
    currency: str | None
    account_id: str | None
    instrument_id: str | None
    security_name: str | None
    revision: int
    assigned_event_id: str | None = None
    suggestions: tuple[DocumentAssignmentSuggestion, ...] = ()
    assigned_by: Literal["auto", "manual"] | None = None


@dataclass(frozen=True, slots=True)
class DocumentAssignmentPage:
    items: tuple[DocumentAssignment, ...]
    data_revision: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class AssignDocument:
    assignment_id: str
    event_id: str
    expected_revision: int
    separate_purchase: bool = False  # V10-481: eigener Kauf trotz gleicher Einlieferung von Hand

    def __post_init__(self):
        _required(self.assignment_id, "assignment_id")
        _required(self.event_id, "event_id")
        if self.expected_revision < 1:
            raise ValueError("expected_revision muss positiv sein")


@dataclass(frozen=True, slots=True)
class ReleaseDocumentAssignments:
    """V10-126: zugeordnete Zweitbelege lösen – ausgewählte oder ausdrücklich alle."""

    expected_data_revision: int
    assignment_ids: tuple[str, ...] = ()
    all_assigned: bool = False
    assigned_by: Literal["auto", "manual"] | None = None

    def __post_init__(self):
        if bool(self.assignment_ids) == self.all_assigned or any(not value.strip() for value in self.assignment_ids):
            raise ValueError("Entweder Belege auswählen oder ausdrücklich alle Zuordnungen")
        if self.assigned_by not in (None, "auto", "manual"):
            raise ValueError("assigned_by muss auto, manual oder leer sein")
        if self.expected_data_revision < 0:
            raise ValueError("expected_data_revision darf nicht negativ sein")


@dataclass(frozen=True, slots=True)
class DocumentAssignmentRelease:
    released_assignment_ids: tuple[str, ...]
    retained: tuple[tuple[str, str], ...]
    data_revision: int


@dataclass(frozen=True, slots=True)
class DismissDocumentAssignment:
    assignment_id: str
    expected_revision: int

    def __post_init__(self):
        _required(self.assignment_id, "assignment_id")
        if self.expected_revision < 1:
            raise ValueError("expected_revision muss positiv sein")


@dataclass(frozen=True, slots=True)
class DuplicatePositionFact:
    """Eine identische, exakt belegte Position aus zwei möglichen Doppelbuchungen."""

    account_id: str
    effective_date: date
    currency: str | None = None
    amount: ExactValue | None = None
    instrument_id: str | None = None
    quantity: ExactValue | None = None


@dataclass(frozen=True, slots=True)
class PossibleDuplicatePair:
    """Lesender Hinweis auf zwei Buchungen mit identischer wirtschaftlicher Positionierung."""

    event_ids: tuple[str, str]
    booking_date: date
    kind: str
    positions: tuple[DuplicatePositionFact, ...]
    uncertain_fields: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PossibleDuplicatePage:
    items: tuple[PossibleDuplicatePair, ...]
    next_cursor: str | None
    data_revision: int
    total_count: int


@dataclass(frozen=True, slots=True)
class CashFlowCategory:
    category_id: str
    name: str
    revision: int


@dataclass(frozen=True, slots=True)
class CashFlowCategoryPage:
    items: tuple[CashFlowCategory, ...]
    next_cursor: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class CashFlowCategoryInput:
    name: str
    expected_revision: int | None
    category_id: str | None = None

    def __post_init__(self):
        _required(self.name, "name")
        if self.expected_revision is not None and self.expected_revision < 1:
            raise ValueError("expected_revision muss positiv sein")


@dataclass(frozen=True, slots=True)
class CashFlowCategoryRule:
    rule_id: str
    counterparty: str
    category_id: str
    enabled: bool
    revision: int
    search_pattern: str | None = None


@dataclass(frozen=True, slots=True)
class CashFlowCategoryRulePage:
    items: tuple[CashFlowCategoryRule, ...]
    next_cursor: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class CashFlowCategoryRuleInput:
    counterparty: str
    category_id: str
    expected_revision: int | None = None
    rule_id: str | None = None
    enabled: bool = True
    search_pattern: str | None = None

    def __post_init__(self):
        if self.search_pattern and self.search_pattern.strip():
            object.__setattr__(self, "search_pattern", self.search_pattern.strip())
        else:
            _required(self.counterparty, "counterparty")
        _required(self.category_id, "category_id")
        if self.expected_revision is not None and self.expected_revision < 1:
            raise ValueError("expected_revision muss positiv sein")


@dataclass(frozen=True, slots=True)
class AssignCashFlowCategory:
    event_id: str
    category_id: str | None
    expected_data_revision: int

    def __post_init__(self):
        _required(self.event_id, "event_id")
        if self.expected_data_revision < 1:
            raise ValueError("expected_data_revision muss positiv sein")


@dataclass(frozen=True, slots=True)
class TransactionDetail:
    summary: TransactionSummary
    positions: tuple[tuple[str, str, ExactValue, str | None, date], ...]
    components: tuple[tuple[str, ExactValue | None, str | None], ...]
    source_document_ids: tuple[str, ...]
    revision: int
    acquisition_lots: tuple[tuple[str, ExactValue, ExactValue | None, str | None, date | None], ...] = ()
    lot_allocations: tuple[tuple[str, str, ExactValue, RationalAmount | None], ...] = ()
    sale_allocations: tuple[tuple[str, int, ExactValue, RationalAmount | None, RationalAmount | None, RationalAmount | None, str | None], ...] = ()
    sale_review: tuple[str, str] | None = None
    acquisition_lot_fees: tuple[tuple[str, ExactValue, str], ...] = ()
    sale_fee_allocations: tuple[tuple[str, int, RationalAmount, str], ...] = ()
    component_details: tuple[tuple[str, str | None, ExactValue | None, str | None, tuple[str, ...]], ...] = ()
    # V10-121: belegte Wertpapierzuordnung (instrument_id, depot_account_id oder None = „Depot offen“).
    instrument_attributions: tuple[tuple[str, str | None], ...] = ()


@dataclass(frozen=True, slots=True)
class TransactionPage:
    items: tuple[TransactionSummary, ...]
    next_cursor: str | None
    data_revision: int
    total_count: int | None = None
    amount_totals: tuple[tuple[str, ExactValue], ...] = ()


@dataclass(frozen=True, slots=True)
class ExportPage:
    format: Literal["csv", "json"]
    content: str
    next_cursor: str | None
    data_revision: int
    row_count: int


@dataclass(frozen=True, slots=True)
class RecurringSuggestion:
    account_id: str
    account_name: str
    currency: str
    amount: ExactValue
    description: str
    frequency: Literal["weekly", "monthly", "quarterly", "yearly"]
    event_ids: tuple[str, ...]
    last_seen: date
    expected_next: date
    missing: bool
    data_revision: int


@dataclass(frozen=True, slots=True)
class Document:
    document_id: str
    name: str
    media_type: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class DocumentContent:
    metadata: Document
    content: bytes


@dataclass(frozen=True, slots=True)
class DocumentUploadResult:
    document: Document
    identical_content_already_stored: bool


@dataclass(frozen=True, slots=True)
class BalanceLine:
    account_id: str
    value: ExactValue | None
    currency: str | None
    instrument_id: str | None
    completeness: Literal["complete", "incomplete", "unknown"]


@dataclass(frozen=True, slots=True)
class Overview:
    as_of: date
    data_revision: int
    lines: tuple[BalanceLine, ...]
    hidden_zero_count: int = 0


@dataclass(frozen=True, slots=True)
class DepotValuation:
    """Bewertung der Stückzahl am gewählten Stichtag mit dem letzten bekannten Einheitskurs."""

    price: RationalAmount | None = None
    price_currency: str | None = None
    price_date: date | None = None
    source: Literal["report", "report_value", "trade", "api"] | None = None  # report_value: Kurswert ÷ Stück laut Bank
    unit_value: RationalAmount | None = None  # Bewertungskurs in der Bewertungswährung (ggf. umgerechnet)
    currency: str | None = None
    market_value: RationalAmount | None = None
    purchase_value: RationalAmount | None = None
    gain_loss: RationalAmount | None = None
    return_ratio: RationalAmount | None = None
    # partial (V10-482): Kaufwert und Gewinn nur für die Stücke mit belegtem Kaufpreis; uncovered_quantity sind die übrigen.
    purchase_source: Literal["fifo", "report", "mixed", "partial"] | None = None
    purchase_report_dates: tuple[date, ...] = ()
    uncovered_quantity: RationalAmount | None = None


@dataclass(frozen=True, slots=True)
class PendingPurchase:
    """V10-475: Kauf laut Abrechnung, dessen Belastung noch nicht gebucht ist (offener Beleg, keine Buchung)."""

    depot_account_id: str
    instrument_id: str
    trade_date: date
    quantity: ExactValue
    amount: ExactValue  # angekündigte Belastung (negativ)
    currency: str
    cost: ExactValue | None  # Einstand nach der Regel der späteren Buchung
    fee: ExactValue | None
    document_id: str
    cash_account_id: str | None = None  # Konto der angekündigten Belastung
    debit_date: date | None = None  # angekündigter Tag der Belastung
    included: bool = False  # V10-480: Stücke und Einstand stehen schon in der Position laut Bank (nur an DepotHolding)


@dataclass(frozen=True, slots=True)
class DepotHolding:
    account_id: str
    instrument_id: str
    as_of: date
    report_as_of: date | None
    report_quantity: RationalAmount | None
    current_quantity: RationalAmount | None
    status: Literal["reported", "calculated", "bookings_only", "unknown", "conflict"]
    source_document_id: str | None = None
    expected_from_previous_report: RationalAmount | None = None
    report_difference: RationalAmount | None = None
    market_value: ExactValue | None = None
    market_value_currency: str | None = None
    purchase_value: ExactValue | None = None
    purchase_value_currency: str | None = None
    gain_loss: ExactValue | None = None
    gain_loss_currency: str | None = None
    accrued_interest: ExactValue | None = None
    accrued_interest_currency: str | None = None
    financial_evidence_ids: tuple[str, ...] = ()
    financial_evidence: tuple[FieldEvidence, ...] = ()
    price: ExactValue | None = None
    price_currency: str | None = None
    price_date: date | None = None
    custody_type: str | None = None
    entry_price: RationalAmount | None = None
    entry_price_currency: str | None = None
    entry_price_source: Literal["reported", "calculated"] | None = None
    security_wkn: str | None = None
    fifo_cost_basis: RationalAmount | None = None
    fifo_cost_currency: str | None = None
    fifo_cost_status: Literal["known", "unknown", "not_applicable"] = "not_applicable"
    fifo_fees: RationalAmount | None = None
    fifo_fee_currency: str | None = None
    # Nutzerentscheidung 28. November 2026: Stammt der Einstand aus einem CSV-Export desselben Stichtags (im
    # Tagesverlauf gezogen), nennt entry_basis_quantity dessen Stückzahl und entry_document_id den Export.
    entry_basis_quantity: RationalAmount | None = None
    entry_document_id: str | None = None
    # Nutzerentscheidung 1. Dezember 2026: Nennt der Report keinen Einstand (z. B. ING-Depotauszug als PDF), gilt der
    # Einstand des letzten CSV-Exports davor, wenn dessen Stückzahl gleich ist und dazwischen keine Stückbuchung liegt;
    # entry_basis_date ist dann dessen Stichtag (sonst None).
    entry_basis_date: date | None = None
    # Nutzerauftrag 1. Dezember 2026: Kaufkurs aus Belegen zum Bezugsstand des Bank-Einstandskurses (Restkosten der
    # offenen Tranchen ohne Gebühren je Stück, FIFO) und Differenz Bank minus Belege. None, wenn nicht vergleichbar:
    # Einstand nicht von der Bank ausgewiesen, Kosten einer Tranche unbekannt, Stückzahl am Bezugstag weicht ab oder
    # Währungen verschieden.
    document_entry_price: RationalAmount | None = None
    document_entry_price_currency: str | None = None
    entry_price_difference: RationalAmount | None = None
    # Nutzerauftrag 8. Dezember 2026: Report ohne G/V und ohne Kaufwert (z. B. FNZ) → Wertentwicklung aus Buchungen zum
    # Reportstichtag: Kurswert laut Report minus FIFO-Einstand (ohne Gebühren) der Tranchen, die genau die Reportmenge
    # decken; Rendite = G/V ÷ Einstand. None, wenn nicht vergleichbar (Einstand unbekannt, Tranchen decken die
    # Reportmenge nicht, Währung abweichend, Kurswert fehlt).
    calculated_purchase_value: RationalAmount | None = None
    calculated_gain_loss: RationalAmount | None = None
    calculated_return_ratio: RationalAmount | None = None
    calculated_value_currency: str | None = None
    # Nutzerauftrag 8. Dezember 2026: Position ohne Report (z. B. Krypto) → letzter bekannter Kurs = gedruckter Kurs der
    # letzten Kauf-/Verkaufsabrechnung bis zum Stichtag; Kurswert = aktueller Bestand × diesen Kurs. Kein Bankwert.
    # None, wenn die letzte Abrechnung keinen eindeutigen Kurs nennt oder der Bestand unbekannt ist.
    last_trade_price: RationalAmount | None = None
    last_trade_price_currency: str | None = None
    last_trade_price_date: date | None = None
    last_trade_event_id: str | None = None
    calculated_market_value: RationalAmount | None = None
    # Nutzerentscheidung 8. Dezember 2026 („Kurse abrufen“): letzter gespeicherter Schlusskurs der Kurs-API (Quelle
    # ``kurs-api:…``). Ist er neuer als Report-Kursdatum, Reportstichtag und letzte Abrechnung, bewertet er die Position:
    # api_market_value = aktueller Bestand × Kurs ÷ EZB-Kurs (EUR je Fremdwährung des Kurstags), in EUR; Kaufwert laut
    # Report bei unveränderter Stückzahl, sonst aus Buchungen (FIFO-Einstand ohne Gebühren); api_gain_loss = Differenz.
    # Berechnet, kein Bankwert. api_market_value None, wenn Bestand oder EZB-Kurs fehlt oder der Kurs nicht neuer ist.
    api_price: RationalAmount | None = None
    api_price_currency: str | None = None
    api_price_date: date | None = None
    api_price_source: str | None = None
    api_price_timestamp: str | None = None
    api_fx_rate: RationalAmount | None = None
    api_market_value: RationalAmount | None = None
    api_purchase_value: RationalAmount | None = None
    api_purchase_source: Literal["reported", "calculated"] | None = None
    api_gain_loss: RationalAmount | None = None
    api_return_ratio: RationalAmount | None = None
    api_value_currency: str | None = None
    # Vorletzter API-Schlusskurs (höchstens 7 Tage vor dem letzten) und Tagesveränderung letzter ÷ vorletzter − 1.
    api_previous_price: RationalAmount | None = None
    api_previous_price_date: date | None = None
    api_day_change_ratio: RationalAmount | None = None
    # Gewinn zum Vortag in EUR (V10-407): aktueller Bestand × (letzter Kurs ÷ EZB-Kurs − vorletzter Kurs ÷ dessen
    # EZB-Kurs) und Wert zum vorletzten Kurs. None ohne beide Kurse, ohne EZB-Kurs, bei unbekanntem Bestand oder wenn
    # der letzte Kurs älter als 7 Tage ist. Käufe zwischen den Kurstagen zählen mit dem vollen heutigen Bestand.
    api_day_gain: RationalAmount | None = None
    api_day_previous_value: RationalAmount | None = None
    # Wertentwicklung der Position (10. Dezember 2026: im Kern statt in der Oberfläche): G/V ÷ Kaufwert laut Report,
    # nur bei einer Währung; None = unbekannt. Gefüllt von der Anwendungsschnittstelle (get_depot_holdings).
    report_return_ratio: RationalAmount | None = None
    valuation: DepotValuation | None = None
    # V10-475: Käufe laut Abrechnung ohne gebuchte Belastung. pending_in_cost: Ihre Stücke stehen schon im Bestand laut
    # Bank und ihr Einstand ist in fifo_cost_basis enthalten; sonst sind sie weder in Stückzahl noch Kaufwert enthalten.
    pending_purchases: tuple[PendingPurchase, ...] = ()
    pending_in_cost: bool = False
    # V10-482: Einstand nur der belegten Stücke, wenn höchstens ein Zehntel des Bestands keinen Kaufpreis hat (z. B. neue
    # Sparrate, deren Abrechnung fehlt). fifo_cost_basis bleibt dann unbekannt; Steuer und Verkauf nutzen dies nicht.
    covered_cost: RationalAmount | None = None
    covered_cost_currency: str | None = None
    covered_quantity: RationalAmount | None = None


@dataclass(frozen=True, slots=True)
class CombinedDepotHolding:
    """Ein Wertpapier über mehrere Depots zusammengefasst (Nutzerwunsch 2. Dezember 2026, Ansicht „Alle Depots“).

    Summen nur, wenn alle Teilpositionen den Wert in derselben Währung ausweisen; sonst None (unbekannt, nicht 0).
    Kaufkurs = mit der Bezugsstückzahl des Bank-Einstands gewichteter Durchschnitt (Bezug: CSV-Exportstückzahl, sonst
    Reportstückzahl); Herkunft „reported“ nur, wenn alle Teilkurse belegt sind. Status ist der vorsichtigste der Teile
    (conflict > unknown > bookings_only > calculated > reported); report_as_of nur bei gleichem Reportstichtag."""
    instrument_id: str
    account_ids: tuple[str, ...]
    holdings: tuple[DepotHolding, ...]
    current_quantity: RationalAmount | None
    status: Literal["reported", "calculated", "bookings_only", "unknown", "conflict"]
    report_as_of: date | None
    market_value: ExactValue | None
    market_value_currency: str | None
    purchase_value: ExactValue | None
    purchase_value_currency: str | None
    gain_loss: ExactValue | None
    gain_loss_currency: str | None
    entry_price: RationalAmount | None
    entry_price_currency: str | None
    entry_price_source: Literal["reported", "calculated"] | None
    security_wkn: str | None
    # Kurs-API (8. Dezember 2026): Summen nur, wenn jede Teilposition API-bewertet ist; Kurs der ersten Teilposition.
    api_price: RationalAmount | None = None
    api_price_currency: str | None = None
    api_price_date: date | None = None
    api_price_source: str | None = None
    api_price_timestamp: str | None = None
    api_fx_rate: RationalAmount | None = None
    api_market_value: RationalAmount | None = None
    api_purchase_value: RationalAmount | None = None
    api_purchase_source: Literal["reported", "calculated"] | None = None
    api_gain_loss: RationalAmount | None = None
    api_return_ratio: RationalAmount | None = None
    api_value_currency: str | None = None
    # Bewertungskurs (Nutzerentscheidung 3. Dezember 2026, seit 10. Dezember 2026 im Kern): neuestes belegtes Kursdatum;
    # abweichende Kurse am selben Tag → Depot mit mehr Stücken, bei Gleichstand unbekannt. Ohne Kursdatum nur ein Kurs,
    # den alle Teilpositionen nennen. price_account_id nur, wenn nicht alle Depots denselben Kurs/Tag nennen.
    price: ExactValue | None = None
    price_currency: str | None = None
    price_date: date | None = None
    price_account_id: str | None = None
    return_ratio: RationalAmount | None = None  # G/V ÷ Kaufwert laut Report über die Teilpositionen, eine Währung
    fifo_cost_basis: RationalAmount | None = None
    fifo_cost_currency: str | None = None
    valuation: DepotValuation | None = None


@dataclass(frozen=True, slots=True)
class DepotMetricTotal:
    metric: Literal["market_value", "purchase_value", "gain_loss", "accrued_interest"]
    currency: str | None
    amount: ExactValue | None
    # not_reported: Wert und Währung fehlen im Beleg (z. B. keine Stückzinsen, kein Report); unknown: Wert ohne Währung.
    completeness: Literal["complete", "incomplete", "unknown", "not_reported"]
    holding_count: int
    unavailable_count: int
    unavailable_instrument_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DepotReturnTotal:
    """Wertentwicklung in Prozent je Währung = Summe G/V ÷ Summe Kaufwert laut Report (Nutzerwunsch 2. Dezember 2026).

    Nur wenn beide Summen vollständig sind und dieselben Positionen umfassen; sonst ratio None (unbekannt, nicht 0).
    ratio ist der exakte Bruch (0,29 = 29 %)."""
    currency: str
    ratio: RationalAmount | None
    holding_count: int
    unavailable_count: int


@dataclass(frozen=True, slots=True)
class DepotHoldings:
    as_of: date
    data_revision: int
    items: tuple[DepotHolding, ...]
    report_history: tuple["DepotReportReconciliation", ...] = ()
    totals: tuple[DepotMetricTotal, ...] = ()
    returns: tuple[DepotReturnTotal, ...] = ()
    # Nutzerentscheidung 8. Dezember 2026: Summen mit berechneten Werten an Stelle fehlender Reportwerte (Kurswert der
    # letzten Abrechnung, Kaufwert und Wertentwicklung aus Buchungen). None = nicht geliefert; ``calculated_counts`` je
    # (Kennzahl, Währung, Anzahl berechneter Werte). ``totals``/``returns`` bleiben die reinen Reportsummen.
    totals_with_calculated: tuple[DepotMetricTotal, ...] | None = None
    returns_with_calculated: tuple[DepotReturnTotal, ...] | None = None
    calculated_counts: tuple[tuple[str, str, int], ...] = ()
    # Ansicht „Alle Depots“: Wertpapiere über Depots zusammengefasst (nur mit include_combined=True geliefert).
    combined: tuple[CombinedDepotHolding, ...] = ()


@dataclass(frozen=True, slots=True)
class UnknownQuantityPurchase:
    """Kauf laut Kontobuchung (Buchungsart Wertpapierkauf, Depot und Wertpapier zugeordnet) ohne belegte Stückzahl.

    Nutzerentscheidung 29. November 2026: Die Stückzahl bleibt unbekannt (nicht 0); der Reportabgleich zeigt bis zum
    nächsten Report „unbekannt“. ``suggested_quantity`` ist nur ein Vorschlag aus zwei Reports (Bestandsdifferenz
    abzüglich bekannter Stückbewegungen), wenn genau dieser eine Kauf dazwischen unbekannt ist; gebucht wird nichts
    ohne Bestätigung.
    """
    event_id: str
    depot_account_id: str
    instrument_id: str
    booking_date: date
    cash_account_id: str
    cash_amount: ExactValue
    currency: str
    suggested_quantity: ExactValue | None = None
    suggestion_basis: str | None = None
    previous_report_as_of: date | None = None
    next_report_as_of: date | None = None


@dataclass(frozen=True, slots=True)
class UnknownQuantityPurchases:
    data_revision: int
    items: tuple[UnknownQuantityPurchase, ...]
    # V10-456: Käufe, deren Stücke bereits als Einlieferung gebucht sind; sie brauchen keinen Nachtrag.
    delivered_event_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class UnknownQuantityEntry:
    event_id: str
    quantity: ExactValue


@dataclass(frozen=True, slots=True)
class ResolveUnknownQuantities:
    """Stückzahlen nachtragen – einzeln oder mehrere zusammen in einer atomaren Änderung."""
    entries: tuple[UnknownQuantityEntry, ...]
    expected_data_revision: int


@dataclass(frozen=True, slots=True)
class UnknownQuantityResolution:
    resolved_event_ids: tuple[str, ...]
    data_revision: int


@dataclass(frozen=True, slots=True)
class DepotActivityLine:
    category: Literal["gross", "net", "tax", "fee"]
    subtype: str | None
    currency: str | None
    amount: ExactValue | None
    booking_count: int
    completeness: Literal["complete", "incomplete", "unknown"]


@dataclass(frozen=True, slots=True)
class DepotActivitySummary:
    account_id: str
    instrument_id: str
    as_of: date
    date_from: date | None
    data_revision: int
    lines: tuple[DepotActivityLine, ...]
    booking_count: int
    completeness: Literal["complete", "incomplete", "unknown"]


@dataclass(frozen=True, slots=True)
class InstrumentResultLine:
    """V10-125: eine Kosten-/Ergebniszeile je Depot, Kategorie, Unterart und Währung; exakt, nie geschätzt."""

    category: Literal["acquisition_cost", "realized_result", "income_gross", "income_net", "tax", "fee",
                      "advance_tax", "unclassified_cash"]
    subtype: str | None
    currency: str | None
    amount: RationalAmount | None
    count: int
    completeness: Literal["complete", "incomplete", "unknown"]


@dataclass(frozen=True, slots=True)
class InstrumentDepotResult:
    depot_account_id: str | None  # None = Wertpapierzuordnung ohne belegtes Depot („Depot offen“)
    lines: tuple[InstrumentResultLine, ...]


@dataclass(frozen=True, slots=True)
class InstrumentResult:
    instrument_id: str
    as_of: date
    data_revision: int
    depots: tuple[InstrumentDepotResult, ...]


@dataclass(frozen=True, slots=True)
class InstrumentActivity:
    """V10-177: ein Vorgang zu einem Wertpapier für die Aktivitätenliste; fehlend bleibt None (unbekannt), nie 0."""

    event_id: str
    booking_date: date
    kind: str
    depot_account_id: str | None
    cash_account_id: str | None
    quantity: ExactValue | None  # Stückbewegung dieses Wertpapiers (Vorzeichen wie gebucht)
    amount: ExactValue | None  # Geldbewegung (Vorzeichen wie gebucht)
    currency: str | None
    fees: ExactValue | None  # Summe belegter Gebühren; None = keine belegt oder Einzelwert unbekannt
    taxes: ExactValue | None
    gross: ExactValue | None  # Ertrag brutto (nur Erträge)
    unit_price: RationalAmount | None  # Belegkurs oder aus der Abrechnung berechneter Stückkurs
    document_count: int
    completeness: str
    instrument_id: str | None = None  # Wertpapier der Stückbewegung bzw. Zuordnung
    unit_price_currency: str | None = None
    unit_price_source: Literal["printed", "calculated"] | None = None
    # Herkunft von ``amount``: Geldposition oder (ohne Geldposition) gedruckter Zahlungsbetrag des Belegs (FNZ, 8.12.2026).
    amount_source: Literal["cash", "printed"] | None = None


@dataclass(frozen=True, slots=True)
class InstrumentActivityPage:
    items: tuple[InstrumentActivity, ...]
    next_cursor: str | None
    data_revision: int
    total_count: int


@dataclass(frozen=True, slots=True)
class UnbookedStockChange:
    """V10-474: Stückänderung laut Depotbestand der Bank, zu der noch keine Buchung vorliegt (nur Anzeige)."""

    depot_account_id: str
    instrument_id: str
    as_of: date  # erster Depotbestand mit der Änderung
    quantity: ExactValue


@dataclass(frozen=True, slots=True)
class InstrumentReportPoint:
    """V10-178: belegter Stand eines Wertpapiers je Depot am Finanzreport-Stichtag; Rendite = G/V ÷ Kaufwert laut Report."""

    depot_account_id: str
    as_of: date
    quantity: ExactValue | None
    price: ExactValue | None
    price_currency: str | None
    price_date: date | None
    market_value: ExactValue | None
    purchase_value: ExactValue | None
    gain_loss: ExactValue | None
    currency: str | None  # gemeinsame Währung von Markt-/Kaufwert/G/V; None = uneinheitlich oder unbekannt
    report_return: RationalAmount | None


@dataclass(frozen=True, slots=True)
class InstrumentReportHistory:
    instrument_id: str
    as_of: date
    data_revision: int
    points: tuple[InstrumentReportPoint, ...]


@dataclass(frozen=True, slots=True)
class IncomeAmount:
    """V10-179: Summe von Ertragsbeträgen; complete = alle Einzelwerte bekannt, incomplete = Teilsumme der bekannten,
    unknown = kein Wert bekannt (amount None). Nie 0 für Unbekanntes."""

    amount: ExactValue | None
    completeness: Literal["complete", "incomplete", "unknown"]


@dataclass(frozen=True, slots=True)
class IncomeLine:
    """V10-179: Erträge eines Kalenderjahrs; year/instrument_id/depot_account_id None = Summe über diese Ebene."""

    year: int | None
    depot_account_id: str | None
    instrument_id: str | None
    currency: str
    gross: IncomeAmount
    net: IncomeAmount
    booking_count: int


@dataclass(frozen=True, slots=True)
class IncomeOverview:
    as_of: date
    data_revision: int
    instruments: tuple[IncomeLine, ...]  # je Jahr, Depot, Wertpapier, Währung
    depots: tuple[IncomeLine, ...]  # je Jahr, Depot, Währung
    totals: tuple[IncomeLine, ...]  # je Jahr und Währung
    depot_totals: tuple[IncomeLine, ...] = ()  # alle Jahre je Depot und Währung
    grand_totals: tuple[IncomeLine, ...] = ()  # alle Jahre je Währung


@dataclass(frozen=True, slots=True)
class DepotYearFee:
    subtype: str | None
    amount: "IncomeAmount"


@dataclass(frozen=True, slots=True)
class DepotYear:
    """V10-180: Entwicklung eines Depots in einem Kalenderjahr und einer Währung.

    Beträge mit Vorzeichen wie gebucht (Kauf negativ). Geldfluss = alle Geldpositionen der Depotvorgänge; Steuern und
    Gebühren sind darin bereits enthalten und nur aufgeschlüsselt. TER ist eine Schätzung aus gepflegtem Satz × Marktwert
    laut letztem Report bis Jahresende (laufendes Jahr anteilig), keine Buchung."""

    year: int
    currency: str
    purchases: "IncomeAmount"
    sales: "IncomeAmount"
    income_net: "IncomeAmount"
    income_gross: "IncomeAmount"
    cash_flow: "IncomeAmount"
    other_cash: "IncomeAmount"  # Geldfluss − Käufe − Verkäufe − Erträge netto (z. B. Sparraten, Entgelte)
    taxes: "IncomeAmount"
    fees: tuple[DepotYearFee, ...]
    ter_estimate: "IncomeAmount"
    ter_missing_instrument_ids: tuple[str, ...]
    market_value_end: "IncomeAmount"  # laut letztem Finanzreport des Depots bis Jahresende
    market_value_as_of: date | None
    market_value_change: "IncomeAmount"  # nur wenn Reports dieses und des Vorjahres vorliegen
    booking_count: int
    # V10-181: Gesamtkosten laut Ex-post-Kostenausweis der Bank für genau dieses Kalenderjahr (Beleg statt TER-Schätzung);
    # None = kein Ausweis übernommen.
    reported_costs: ExactValue | None = None
    reported_cost_record_id: str | None = None


@dataclass(frozen=True, slots=True)
class DepotDevelopment:
    account_id: str
    as_of: date
    data_revision: int
    years: tuple[DepotYear, ...]  # neuestes Jahr zuerst


@dataclass(frozen=True, slots=True)
class DepotReportBooking:
    """Stückposition eines Vorgangs zwischen Vorreport und Reportstichtag (Tag der Position)."""

    event_id: str
    effective_date: date
    kind: str
    quantity: RationalAmount | None  # None: Position ohne Stückzahl


@dataclass(frozen=True, slots=True)
class DepotReportReconciliation:
    report_id: str
    account_id: str
    instrument_id: str
    report_as_of: date
    reported_quantity: RationalAmount
    expected_quantity: RationalAmount | None
    difference: RationalAmount | None
    source_document_id: str
    # Nachvollziehbarkeit „Laut Buchungen“ = Vorreport + Stückbuchungen danach bis einschließlich Reportstichtag.
    previous_report_as_of: date | None = None  # letzter früherer Stichtag mit eindeutigem Bankbestand
    previous_reported_quantity: RationalAmount | None = None
    booked_quantity: RationalAmount | None = None  # None: kein Vorreport oder eine Buchung ohne Stückzahl
    booking_count: int = 0  # Vorgänge mit Stückposition im Zeitraum
    bookings: tuple[DepotReportBooking, ...] = ()  # die summierten Stückpositionen, Tag aufsteigend


@dataclass(frozen=True, slots=True)
class DerivedBalancesRebuildReport:
    """Nachweis eines reinen Neuaufbaus abgeleiteter Bestandsdaten ohne Buchungsrevision."""

    data_revision: int
    index_points: int
    changed_index_points: int
    report_rows: int
    changed_report_rows: int
    tax_state_rows: int


@dataclass(frozen=True, slots=True)
class BalanceHistoryPoint:
    account_id: str
    as_of: date
    value: ExactValue | None
    rational_value: RationalAmount | None
    currency: str | None
    instrument_id: str | None
    completeness: Literal["complete", "incomplete", "unknown"]
    # Ursache des Änderungstags (Nutzerauftrag 8. Dezember 2026): Vorgangsarten der an diesem Tag wirksamen Positionen
    # (Reihenfolge der Buchung), Eröffnungsbestand, belegter Depotreport am Stichtag; nur Anzeige.
    event_kinds: tuple[str, ...] = ()
    opening: bool = False
    report: bool = False
    # Nur Stückreihen: „report“ = Reportbestand am Stichtag, „calculated“ = nach einem Report mit Stückbewegungen
    # fortgeschrieben, „movements“ = ohne vorherigen Report nur aus Stückbewegungen.
    basis: Literal["report", "calculated", "movements"] | None = None


@dataclass(frozen=True, slots=True)
class BalanceHistoryPage:
    items: tuple[BalanceHistoryPoint, ...]
    next_cursor: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class IntegrityFinding:
    code: Literal["balance_index", "missing_document", "orphan_document", "identifier_conflict", "pending_outbox", "sale_lot_allocation", "audit_log"]
    severity: Literal["error", "warning"]
    message: str
    count: int = 1


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    data_revision: int
    findings: tuple[IntegrityFinding, ...]

    @property
    def is_clean(self) -> bool:
        return not self.findings


@dataclass(frozen=True, slots=True)
class AuditChange:
    audit_id: int
    data_revision: int
    occurred_at: str
    actor_id: str | None
    device_id: str | None
    entity_type: str
    entity_id: str
    operation: Literal["create", "update", "deactivate", "decision"]
    before_json: str | None
    after_json: str


@dataclass(frozen=True, slots=True)
class AuditPage:
    items: tuple[AuditChange, ...]
    next_cursor: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class ChangeFeedItem:
    revision: int
    entity_type: str
    entity_id: str


@dataclass(frozen=True, slots=True)
class ChangeFeedPage:
    items: tuple[ChangeFeedItem, ...]
    next_cursor: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class CapitalActionInput:
    event_id: str
    kind: Literal["split", "reverse_split", "exchange", "merger", "spin_off"]
    effective_date: date
    source_account_id: str
    source_instrument_id: str
    destination_account_id: str
    destination_instrument_id: str
    source_quantity: ExactValue
    destination_quantity: ExactValue
    description: str
    expected_data_revision: int
    spin_off_cost_fractions: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        for value, name in ((self.event_id,"event_id"),(self.source_account_id,"source_account_id"),
                            (self.source_instrument_id,"source_instrument_id"),(self.destination_account_id,"destination_account_id"),
                            (self.destination_instrument_id,"destination_instrument_id"),(self.description,"description")):
            _required(value,name)
        _decimal(self.source_quantity,"source_quantity",required=True)
        _decimal(self.destination_quantity,"destination_quantity",required=True)
        if self.expected_data_revision < 1 or compare_decimal_text(self.source_quantity.text,"0") <= 0 or compare_decimal_text(self.destination_quantity.text,"0") <= 0:
            raise ValueError("Kapitalmaßnahme benötigt positive Mengen und Datenrevision")


@dataclass(frozen=True, slots=True)
class CapitalActionReport:
    event_id: str
    created_lot_ids: tuple[str, ...]
    data_revision: int
    uncovered_quantity: ExactValue | None = None  # Stücke ohne belegte Tranche, Einstand unbekannt (Fusion/Umtausch)


@dataclass(frozen=True, slots=True)
class CapitalAction:
    """Gebuchte Kapitalmaßnahme eines Depots (Anzeige und Rücknahme).

    covered_quantity: Quellstücke aus belegten Tranchen (Kosten, Gebühren und Kaufdatum übertragen);
    uncovered_quantity: Rest ohne Tranche (Einstand unbekannt). revert_blockers leer = zurücknehmbar."""

    event_id: str
    kind: Literal["split", "reverse_split", "exchange", "merger", "spin_off"]
    effective_date: date
    account_id: str
    source_instrument_id: str
    destination_instrument_id: str
    source_quantity: ExactValue
    destination_quantity: ExactValue
    covered_quantity: ExactValue
    uncovered_quantity: ExactValue
    description: str
    manual: bool
    revert_blockers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CapitalActionSuggestion:
    """Aus zwei aufeinanderfolgenden vollständigen Reports eines Depots erkannter Wechsel: ein Wertpapier verschwindet,
    ein anderes erscheint mit genau derselben Stückzahl. Nur ein Vorschlag; gebucht wird ausschließlich über
    apply_capital_action nach Bestätigung. warnings: Hinweise, die gegen eine Kapitalmaßnahme sprechen können."""

    account_id: str
    previous_report_as_of: date
    report_as_of: date
    source_instrument_id: str
    destination_instrument_id: str
    quantity: ExactValue
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OpenDocumentCapitalAction:
    """Aus einem übernommenen Beleg erkannte, noch nicht gebuchte Kapitalmaßnahme."""

    record_id: str
    import_id: str
    document_id: str | None
    action_type: str
    isin: str
    quantity: ExactValue
    effective_date: date
    record_date: date | None
    ratio_held: str | None
    ratio_received: str | None
    status_note: str | None
    reference: str | None


# V10-488: Ab diesem Steuerjahr gelten unbefristete Aufträge weiter; frühere Jahre bleiben, wie sie eingetragen sind.
EXEMPTION_CARRY_FROM_YEAR = 2027


@dataclass(frozen=True, slots=True)
class ExemptionOrder:
    tax_subject_id: str
    tax_year: int
    valid_from: date
    valid_to: date | None
    amount: ExactValue
    revision: int                      # 0 = für dieses Jahr nicht selbst eingetragen (carried_from)
    carried_from: int | None = None    # V10-488: aus diesem früheren Jahr übernommen

    def carried_to(self, tax_year: int) -> "ExemptionOrder | None":
        """V10-488: Ein Auftrag gilt in späteren Jahren weiter, bis dort ein eigener eingetragen ist; V10-493: ein befristeter bis zu seinem Ende."""
        if tax_year <= self.tax_year or (self.valid_to is not None and self.valid_to < date(tax_year, 1, 1)):
            return None
        return ExemptionOrder(self.tax_subject_id, tax_year, date(tax_year, 1, 1), self.valid_to, self.amount, 0, self.tax_year)


@dataclass(frozen=True, slots=True)
class ExemptionOrderInput:
    tax_subject_id: str
    tax_year: int
    valid_from: date
    valid_to: date | None
    amount: ExactValue
    expected_revision: int | None

    def __post_init__(self):
        _required(self.tax_subject_id, "tax_subject_id")
        _decimal(self.amount, "amount", required=True)
        if self.tax_year < 1900 or (self.valid_to and self.valid_to < self.valid_from):
            raise ValueError("Steuerjahr oder Gültigkeitszeitraum ungültig")
        if self.amount.text.startswith("-"):
            raise ValueError("Freistellungsbetrag darf nicht negativ sein")


@dataclass(frozen=True, slots=True)
class TaxSubject:
    tax_subject_id: str
    bank_owner_context: str
    owner_label: str
    account_ids: tuple[str, ...]
    revision: int
    no_church_tax: bool = False  # Nutzerangabe: keine Kirchensteuerpflicht → KiSt in der Steuerübersicht 0 (manuell)


@dataclass(frozen=True, slots=True)
class TaxSubjectPage:
    items: tuple[TaxSubject, ...]
    next_cursor: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class TaxSubjectInput:
    bank_owner_context: str
    owner_label: str
    account_ids: tuple[str, ...]
    expected_revision: int | None
    tax_subject_id: str | None = None
    no_church_tax: bool = False

    def __post_init__(self):
        _required(self.bank_owner_context, "bank_owner_context")
        _required(self.owner_label, "owner_label")
        if not self.account_ids or len(set(self.account_ids)) != len(self.account_ids):
            raise ValueError("Steuerbezug benötigt eine nichtleere, eindeutige Kontenauswahl")
        if self.tax_subject_id is None and self.expected_revision is not None:
            raise ValueError("Neuer Steuerbezug darf keine erwartete Revision haben")


@dataclass(frozen=True, slots=True)
class TaxInstitutionSetting:
    institution: str
    track_loss_pots: bool
    revision: int


@dataclass(frozen=True, slots=True)
class TaxInstitutionSettingInput:
    institution: str
    track_loss_pots: bool
    expected_revision: int

    def __post_init__(self):
        _required(self.institution, "institution")
        if self.expected_revision < 0:
            raise ValueError("erwartete Revision darf nicht negativ sein")


@dataclass(frozen=True, slots=True)
class LossPotOpening:
    bank: str
    scope_id: str
    pot: Literal["STOCK_LOSSES", "OTHER_LOSSES"]
    tax_year: int
    day: date
    amount: ExactValue
    document_id: str | None
    revision: int


@dataclass(frozen=True, slots=True)
class LossPotOpeningInput:
    bank: str
    scope_id: str
    pot: Literal["STOCK_LOSSES", "OTHER_LOSSES"]
    tax_year: int
    day: date
    amount: ExactValue
    document_id: str
    expected_revision: int
    expected_data_revision: int

    def __post_init__(self):
        _required(self.bank, "bank")
        _required(self.scope_id, "scope_id")
        _required(self.document_id, "document_id")
        if self.pot not in {"STOCK_LOSSES", "OTHER_LOSSES"} or not 1900 <= self.tax_year <= 2100 or self.day.year != self.tax_year:
            raise ValueError("Verlusttopf oder Anfangsdatum ungültig")
        if compare_decimal_text(self.amount.text, "0") < 0 or self.expected_revision < 0 or self.expected_data_revision < 0:
            raise ValueError("Anfangsstand und Revision müssen nichtnegativ sein")


@dataclass(frozen=True, slots=True)
class TaxConsumptionInput:
    tax_subject_id: str
    tax_year: int
    amount: ExactValue | None
    meaning: Literal["individual", "cumulative"]
    as_of: date | None
    completeness: Literal["complete", "incomplete", "unknown"]
    source_event_key: str
    source_document_ids: tuple[str, ...]
    import_id: str | None = None

    def __post_init__(self):
        _required(self.tax_subject_id, "tax_subject_id")
        _required(self.source_event_key, "source_event_key")
        if self.tax_year < 1900 or not self.source_document_ids:
            raise ValueError("Steuerverbrauch benötigt Steuerjahr und mindestens einen Beleg")
        if self.amount is None and self.completeness != "unknown":
            raise ValueError("Fehlender Steuerbetrag muss als unbekannt markiert sein")
        # Nutzerentscheidung 14. November 2026: Ein belegter negativer Einzelverbrauch ist eine Rückgabe bereits
        # verbrauchten Freistellungsbetrags (z. B. Verlust aus fiktivem Fondsverkauf) und wird gespeichert.
        # Ein kumulierter Verbrauchsstand kann nicht negativ sein.
        if self.amount is not None and self.amount.text.startswith("-") and self.meaning != "individual":
            raise ValueError("Kumulierter Steuerverbrauch darf nicht negativ sein")


@dataclass(frozen=True, slots=True)
class TaxConsumption:
    amount: ExactValue | None
    meaning: Literal["individual", "cumulative"]
    as_of: date | None
    source_document_ids: tuple[str, ...]
    completeness: Literal["complete", "incomplete", "unknown"]


@dataclass(frozen=True, slots=True)
class TaxSummary:
    tax_subject_id: str
    tax_year: int
    order: ExemptionOrder | None
    consumptions: tuple[TaxConsumption, ...]
    used: ExactValue | None
    available: ExactValue | None
    source_as_of: date | None
    completeness: Literal["complete", "incomplete", "unknown"]
    data_revision: int
    bank_available: ExactValue | None = None
    bank_as_of: date | None = None
    bank_document_id: str | None = None
    # Baader B5: Verbrauch/Verfügbar aus einem ganzjährigen Auftrag über 0 € abgeleitet (nicht belegt).
    derived: bool = False
    # V10-453: noch frei für weitere Verkäufe: letzter Bankstand abzüglich späterer belegter Verbräuche, sonst Auftrag abzüglich
    # vollständig belegter Verbräuche; None = nicht bestimmbar. ``free_as_of`` ist der Tag des Bankstands (None = ohne Bankstand).
    free: ExactValue | None = None
    free_as_of: date | None = None


@dataclass(frozen=True, slots=True)
class TaxComponentValue:
    """V10-129: ein Steuerbestandteil eines Belegs (tax = einbehaltene Steuer, other = Steuerdetail, gross = Ertrag brutto)."""

    component_type: Literal["tax", "other", "gross"]
    subtype: str | None
    currency: str | None
    amount: ExactValue | None
    # Prüfbefund B10: aus dem Steuerbezug abgeleitet (z. B. KiSt 0 ohne Kirchensteuerpflicht), nicht im Beleg.
    derived: bool = False


@dataclass(frozen=True, slots=True)
class TaxComponentTotal:
    component_type: Literal["tax", "other", "gross", "advance_tax", "advance_detail"]
    subtype: str | None
    currency: str | None
    amount: ExactValue | None
    count: int
    completeness: Literal["complete", "incomplete", "unknown"]


@dataclass(frozen=True, slots=True)
class TaxMonthTotal:
    """Monatssummen der Steuerübersicht (Monat des Zuflusses bzw. der Vorabpauschale); dieselben Regeln wie die Jahressummen."""

    month: int
    totals: tuple[TaxComponentTotal, ...]


@dataclass(frozen=True, slots=True)
class TaxNoticeEntry:
    event_id: str
    # Steuertag: Valuta der Abrechnung, sonst Buchungstag (Nachprüfung N4, 7. Dezember 2026).
    booking_date: date
    kind: str
    description: str
    instrument_ids: tuple[str, ...]
    account_ids: tuple[str, ...]
    document_ids: tuple[str, ...]
    components: tuple[TaxComponentValue, ...]


@dataclass(frozen=True, slots=True)
class TaxOnlyNoticeEntry:
    """Steuermitteilung ohne eigene Ertragsbuchung; ``counted`` falsch bei einem Storno ohne gespeicherte Ursprungsmitteilung
    (dann ist die Jahressumme unbekannt)."""

    notice_id: str
    notice_kind: str
    instrument_id: str
    depot_account_id: str | None
    accrual_date: date
    document_id: str | None
    components: tuple[TaxComponentValue, ...]
    counted: bool = True
    # Jahressummen-Abgleich (19.12.2026): Storno einer Ursprungsmitteilung, die Portman in keinem Jahr kennt. Beide heben sich
    # auf (die Bank zählt beide); der Storno zählt dann nicht und macht die Jahressumme nicht unbekannt.
    offsets_missing_original: bool = False


@dataclass(frozen=True, slots=True)
class AdvanceTaxEntry:
    notice_id: str
    instrument_id: str
    depot_account_id: str | None
    accrual_date: date | None
    document_id: str | None
    components: tuple[TaxComponentValue, ...]


@dataclass(frozen=True, slots=True)
class ReparseRun:
    """Nachträgliches Einlesen gespeicherter Belege mit dem aktuellen Parser (nur Ergänzungen, keine neuen Buchungen)."""

    run_id: str
    started_at: str
    finished_at: str | None
    status: Literal["running", "completed", "failed", "interrupted"]
    parser_version: str | None
    document_count: int
    processed: int
    counts: tuple[tuple[str, int], ...]
    message: str | None = None


@dataclass(frozen=True, slots=True)
class ReprocessingDocument:
    """Gespeichertes Original mit stabiler Hash- und letzter Parserherkunft."""

    document_id: str
    original_name: str
    sha256: str
    plugin_id: str | None
    handler_id: str | None
    plugin_version: str | None
    document_type: str | None
    document_status: str
    parser_package_version: str | None
    parser_api_version: str | None
    parser_schema_version: str | None
    parser_version: str | None
    import_id: str
    import_status: str
    source_folder: str | None
    source_available: bool
    needs_reprocessing: bool
    current_parser_version: str
    current_plugin_version: str | None = None


@dataclass(frozen=True, slots=True)
class ReprocessingDocumentPage:
    documents: tuple[ReprocessingDocument, ...]
    total: int


@dataclass(frozen=True, slots=True)
class ReprocessingDocumentOptions:
    banks: tuple[str, ...] = ()
    document_types: tuple[str, ...] = ()
    parser_versions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ImportRejection:
    rejection_id: str
    original_name: str
    source_path: str | None
    reason: str
    parser_version: str | None
    rejected_at: str


@dataclass(frozen=True, slots=True)
class TaxStateGap:
    """Jahressummen-Abgleich (19.12.2026): Kette der Jahresstände (Verrechnungstopf vorher/nachher je Steuermitteilung) eines
    Steuerjahres für eine Größe (``income`` = sonstige + Aktien-Salden, sonst Steuerart). ``final`` = Endstand der Kette,
    ``documented`` = Summe der belegten Änderungen; die Differenz entstand ohne eigene Steuermitteilung (``gaps`` Stellen,
    die erste unmittelbar vor ``first_gap_before``). ``unlinked``: Bemessungsgrundlagen von Buchungen des Jahres ohne
    Steuermitteilung mit Jahresstand (z. B. Zinsen), die Portman zählt und die Bank in diesen Lücken führt (nur ``income``)."""

    key: str
    final: RationalAmount
    documented: RationalAmount
    gaps: int
    first_gap_before: date | None
    unlinked: RationalAmount = RationalAmount(0)


@dataclass(frozen=True, slots=True)
class TaxYearStateEntry:
    """Parser 0.10.8: letzter Jahresstand laut Steuermitteilung (kumulierte Bankwerte nach dem Vorgang) je Steuerkonto."""

    tax_account_id: str | None
    as_of: date | None
    document_id: str
    currency: str
    values: tuple[tuple[str, ExactValue], ...]


@dataclass(frozen=True, slots=True)
class TaxCheck:
    """V10-148: Abgleich mit dem Jahresstand der Bank (Hinweis, keine Korrektur)."""

    kind: Literal["gap", "explained", "booking_mismatch", "zero_order_used"]
    as_of: date | None
    message: str
    document_ids: tuple[str, ...] = ()
    event_id: str | None = None


@dataclass(frozen=True, slots=True)
class LossOffsetPotRecord:
    """Parserauftrag 4.55: Verrechnungstopf laut Bank (vor/nach dem Lauf); ``None`` = nicht ausgewiesen."""

    pot: str
    before: ExactValue | None
    after: ExactValue | None


@dataclass(frozen=True, slots=True)
class LossOffsetTaxRecord:
    """Steuerart je Inhaber (0 = ohne Aufteilung): vorher, nachher, Erstattung (+) bzw. Nachbelastung (−)."""

    kind: str
    holder: int
    share: ExactValue | None
    before: ExactValue | None
    after: ExactValue | None
    refund: ExactValue | None


@dataclass(frozen=True, slots=True)
class LossOffsetRecord:
    """Parserauftrag 4.55 (bankneutral): Verlustverrechnung, Steuerausgleich oder Jahresstand einer Steuermitteilung."""

    record_id: str
    import_id: str
    document_id: str | None
    bank: str
    source: str
    tax_year: int
    as_of: date
    value_date: date | None
    reference: str | None
    account_id: str | None
    depot_account_id: str | None
    account_reference: str | None
    refund_total: ExactValue | None
    currency: str
    pots: tuple[LossOffsetPotRecord, ...]
    taxes: tuple[LossOffsetTaxRecord, ...]


@dataclass(frozen=True, slots=True)
class LossPotActivity:
    """Steuerlicher Vorgang für die Fortschreibung, mit Betrag vor Verlustverrechnung soweit belegt."""

    day: date | None
    kind: str
    account_ids: tuple[str, ...]
    instrument_ids: tuple[str, ...]
    document_ids: tuple[str, ...]
    basis: ExactValue | None


@dataclass(frozen=True, slots=True)
class AnnualTaxValueRecord:
    """Baader B6: eine gedruckte Summenzeile laut Bank (Schlüssel wie Parser ANNUAL_TAX_KEYS, Verluste negativ)."""

    key: str
    amount: ExactValue
    label: str
    form_line: int | None  # Zeile der Anlage KAP, sofern gedruckt


@dataclass(frozen=True, slots=True)
class AnnualTaxRecord:
    """Baader B6: Jahressummen laut Bank (Erträgnisaufstellung) eines Depots und Steuerjahres; nie summiert oder gebucht."""

    record_id: str
    import_id: str
    document_id: str | None
    bank: str
    tax_year: int
    period_start: date
    period_end: date
    depot_account_id: str | None
    depot_reference: str | None
    currency: str
    values: tuple[AnnualTaxValueRecord, ...]
    # P5 (14.12.2026): belegte Kundennummer (Bescheinigung je Kunde ohne Depot) und ob alle Konten des abgefragten
    # Steuerbezugs sie als Kennung tragen (nur dann Abgleich gegen die Portman-Summe).
    customer_reference: str | None = None
    covers_subject: bool = False
    # Jahressummen je Bank und Jahr (20.12.2026): Konten des abgefragten Steuerbezugs, die die Kundennummer tragen (nur
    # bei Bescheinigungen je Kunde, wenn alle Träger der Kundennummer zum Steuerbezug gehören).
    subject_holder_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AnnualTaxComparison:
    """Baader B6: Bankwert gegen Portman-Summe desselben Steuerbezugs. portman None = nicht vergleichbar (kein Steuerbezug
    gewählt, Summe unvollständig oder unbekannt); differs nur bei zwei bekannten Werten."""

    key: str
    label: str
    form_line: int | None
    bank: RationalAmount | None  # Jahressummen je Bank und Jahr (20.12.2026): None = keine Bescheinigung, nur Portman
    portman: RationalAmount | None
    differs: bool
    # Jahressummen-Abgleich (19.12.2026): belegte Ursache einer Abweichung bzw. eines fehlenden Portman-Werts; ``explained``
    # nur, wenn die Ursache die Abweichung vollständig erklärt.
    note: str | None = None
    explained: bool = False


@dataclass(frozen=True, slots=True)
class AnnualTaxSummary:
    """Baader B6: Jahressummen laut Bank je Beleg mit Abgleich (Kern)."""

    record: AnnualTaxRecord
    rows: tuple[AnnualTaxComparison, ...]
    # Jahressummen je Bank und Jahr (20.12.2026): Steuerbezug, gegen den gerechnet wurde, und ob für ihn im Jahr keine
    # Jahressumme der Bank vorliegt (dann nur die selbst berechnete Portman-Summe).
    tax_subject_id: str | None = None
    portman_only: bool = False


@dataclass(frozen=True, slots=True)
class CostLineRecord:
    """Kostenart laut Ausweis: SERVICE, THIRD_PARTY_SERVICE, PRODUCT, FOREIGN_EXCHANGE, ACCOUNT_FEES, TOTAL sowie die
    „davon“-Angaben INDUCEMENT und REFUNDED (nicht zusätzlich). Nicht ausgewiesene Arten fehlen, nie 0."""

    category: str
    amount: ExactValue


@dataclass(frozen=True, slots=True)
class CostReportPositionRecord:
    position_id: str
    instrument_id: str | None  # eindeutig zugeordnetes Wertpapier, sonst None
    instrument_match: str | None  # isin, wkn oder name
    security_name: str | None
    security_wkn: str | None
    security_isin: str | None
    asset_class: str | None
    lines: tuple[CostLineRecord, ...]


@dataclass(frozen=True, slots=True)
class CostReportRecord:
    """Parserauftrag 4.68 / V10-181: belegter Ex-post-Kostenausweis einer Bank je Depot und Berichtszeitraum. Reine
    Information – die Kosten stecken bereits in Kursen, Abrechnungen und Entgelten."""

    record_id: str
    import_id: str
    document_id: str | None
    bank: str
    period_start: date
    period_end: date
    depot_account_id: str | None
    depot_reference: str | None  # Depot- bzw. Kundennummer laut Beleg
    depot_match: str | None  # depot_number oder customer_number
    currency: str
    average_invested: ExactValue | None
    totals: tuple[CostLineRecord, ...]
    positions: tuple[CostReportPositionRecord, ...]


@dataclass(frozen=True, slots=True)
class TaxYearOverview:
    """V10-129: Steuerjahr je Steuerbezug (oder über alle Konten): exakte Summen und Einzelbelege; fehlend = unbekannt."""

    tax_year: int
    tax_subject_id: str | None
    totals: tuple[TaxComponentTotal, ...]
    notices: tuple[TaxNoticeEntry, ...]
    advance_taxes: tuple[AdvanceTaxEntry, ...]
    truncated: bool
    data_revision: int
    bank_states: tuple[TaxYearStateEntry, ...] = ()
    checks: tuple[TaxCheck, ...] = ()
    checked_states: int = 0
    months: tuple[TaxMonthTotal, ...] = ()
    # comdirect-Steuerabgleich (19.12.2026): Steuermitteilungen ohne eigene Ertragsbuchung (fiktiver Verkauf, dessen Storno,
    # Thesaurierung, Steuerkorrektur Vorjahr); ihre Werte zählen in ``totals`` unter „tax“/„other“ wie die einer Buchung.
    tax_only_notices: tuple[TaxOnlyNoticeEntry, ...] = ()
    # Jahressummen-Abgleich (19.12.2026): Kette der Jahresstände je Größe, Ertragsbuchungen ganz ohne Steuerangaben (zählen
    # nicht in ``totals``) und erste Buchung des Steuerbezugs (Erfassungsbeginn).
    state_gaps: tuple[TaxStateGap, ...] = ()
    untaxed_income_events: int = 0
    first_booking: date | None = None


@dataclass(frozen=True, slots=True)
class TaxInstrumentRow:
    """V10-230 Stufe 3: Steuerbestandteile je Wertpapier im Steuerjahr (dieselben Regeln wie TaxYearOverview.totals).

    ``group``: ``instrument`` = Vorgang mit genau einem Wertpapier bzw. Vorabpauschale; ``multiple`` = Vorgang mit
    mehreren Wertpapieren (nicht aufteilbar, ``instrument_id`` None); ``none`` = Vorgang ohne Wertpapier (z. B. Zinsen)."""

    group: Literal["instrument", "multiple", "none"]
    instrument_id: str | None
    totals: tuple[TaxComponentTotal, ...]
    notice_count: int
    advance_count: int


@dataclass(frozen=True, slots=True)
class TaxByInstrument:
    tax_year: int
    tax_subject_id: str | None
    rows: tuple[TaxInstrumentRow, ...]
    data_revision: int


@dataclass(frozen=True, slots=True)
class TaxAmount:
    """Summe eines oder mehrerer Steuerbestandteile in EUR. status None = nicht vorhanden; ``unknown`` = Bestandteil
    vorhanden, Betrag unbekannt (amount None, nie 0); ``incomplete`` = Teilsumme der bekannten Beträge."""

    amount: RationalAmount | None
    status: Literal["complete", "incomplete", "unknown"] | None
    count: int = 0


@dataclass(frozen=True, slots=True)
class TaxNoticePart:
    """Bestandteil einer Einzelmitteilung: present False = nicht genannt; amount None bei present = unbekannt."""

    present: bool
    amount: RationalAmount | None
    derived: bool


@dataclass(frozen=True, slots=True)
class TaxNoticeRow:
    event_id: str
    booking_date: date
    kind: str
    instrument_ids: tuple[str, ...]
    parts: tuple[TaxNoticePart, ...]  # je Eintrag in tax_analysis.WITHHELD_KEYS
    gross_income: TaxNoticePart  # Ausschüttung/Ertrag brutto, nur wenn als EUR-Betrag belegt
    # Steuermitteilungen (20.12.2026): Konten des Vorgangs (für das Bankinstitut) und Hinweis bei einer Zeile ohne Werte.
    account_ids: tuple[str, ...] = ()
    note: str | None = None


@dataclass(frozen=True, slots=True)
class TaxMonthRow:
    """Monat 1–12: einbehaltene Steuer (Summe), deren Teile und die Tabellenspalten (tax_analysis.MONTH_COLUMN_KEYS)."""

    month: int
    withheld: TaxAmount
    withheld_parts: tuple[TaxAmount, ...]
    columns: tuple[TaxAmount, ...]
    notices: tuple[TaxNoticeRow, ...]
    has_data: bool


@dataclass(frozen=True, slots=True)
class TaxKindRow:
    component_type: str
    subtype: str | None
    amount: TaxAmount


@dataclass(frozen=True, slots=True)
class TaxOrderRow:
    """Freistellungsauftrag je Steuerbezug; used_ratio = verbraucht ÷ Auftrag, auf 0…1 begrenzt (nur Darstellung der Quote)."""

    tax_subject_id: str
    order: RationalAmount | None
    used: RationalAmount | None
    available: RationalAmount | None
    used_ratio: RationalAmount | None
    completeness: Literal["complete", "incomplete", "unknown"]
    source_as_of: date | None
    bank_available: RationalAmount | None
    bank_as_of: date | None
    bank_document_id: str | None
    bank_differs: bool
    derived: bool = False


@dataclass(frozen=True, slots=True)
class TaxInstrumentSummary:
    """Zeile „Steuern nach Wertpapier“: Wertpapiere absteigend nach einbehaltener Steuer, Sammelzeilen zuletzt."""

    group: Literal["instrument", "multiple", "none"]
    instrument_id: str | None
    withheld: TaxAmount
    advance: TaxAmount
    gross: TaxAmount
    count: int


@dataclass(frozen=True, slots=True)
class TaxAnalysis:
    """Reiter Steuern (10. Dezember 2026: alle Summen im Kern). Kennzahlen nur EUR; foreign_currencies nennt andere
    Währungen (nicht umgerechnet). exemption_used/-_order: Summe über die Steuerbezüge nur, wenn jeder Wert bekannt ist.
    checks: offene Hinweise zuerst."""

    tax_year: int
    tax_subject_id: str | None
    data_revision: int
    withheld: TaxAmount
    gross: TaxAmount
    creditable: TaxAmount
    advance_tax: TaxAmount
    foreign_currencies: tuple[str, ...]
    orders: tuple[TaxOrderRow, ...]
    exemption_used: RationalAmount | None
    exemption_order: RationalAmount | None
    months: tuple[TaxMonthRow, ...]
    kinds: tuple[TaxKindRow, ...]
    by_instrument: tuple[TaxInstrumentSummary, ...]
    checks: tuple[TaxCheck, ...]
    open_check_count: int
    truncated: bool
    checked_states: int
    bank_sums: tuple[AnnualTaxSummary, ...] = ()


@dataclass(frozen=True, slots=True)
class ManualTradeAmount:
    """Manuell nachgetragener Betrag (ohne Vorzeichen) eines Kaufs/Verkaufs ohne Geldbuchung (Nutzerauftrag 10. Dezember
    2026). Der Beleg bleibt unverändert; jede Änderung steht im Änderungsprotokoll (entity_type manual_trade_amount)."""

    event_id: str
    amount: ExactValue
    currency: str
    note: str | None
    revision: int
    data_revision: int
    updated_at: str
    # 13.12.2026: "fee" = Verkauf zur Begleichung von Depotgebühren (Erlös ist Gebühr, keine Entnahme); None = gewöhnlich.
    purpose: str | None = None


@dataclass(frozen=True, slots=True)
class PrintedTradeAmount:
    """Gedruckter Abrechnungsbetrag (ohne Vorzeichen) eines Kaufs/Verkaufs ohne Geldbuchung (12. Dezember 2026), z. B.
    FNZ-Sparplan mit Lastschrift außerhalb von Portman. Gilt, solange kein Betrag nachgetragen ist."""

    event_id: str
    amount: ExactValue
    currency: str


@dataclass(frozen=True, slots=True)
class ManualTradeAmountInput:
    event_id: str
    amount: ExactValue
    currency: str
    note: str | None
    expected_data_revision: int
    purpose: str | None = None  # None oder "fee" (nur Verkauf/Rückzahlung), siehe ManualTradeAmount

    def __post_init__(self):
        _decimal(self.amount, "amount")


@dataclass(frozen=True, slots=True)
class TradeAmount:
    """Summe von Tradebeträgen in EUR: complete = alle bekannt, incomplete = Teilsumme der bekannten, unknown = keiner
    bekannt (amount None, nie 0); status None = kein Trade. count = Anzahl der Trades."""

    amount: RationalAmount | None
    status: Literal["complete", "incomplete", "unknown"] | None
    count: int = 0
    manual_count: int = 0  # davon Beträge manuell nachgetragen (zählen als bekannt)


@dataclass(frozen=True, slots=True)
class TradeRow:
    """Ein Kauf, Verkauf oder eine Rückzahlung. volume = Betrag laut Geldposition ohne Vorzeichen (None = unbekannt);
    result nur bei Verkäufen, aus der FIFO-Auswertung (result_status known/uncertain/unknown)."""

    event_id: str
    booking_date: date
    kind: str
    account_id: str | None
    instrument_id: str | None
    quantity: RationalAmount | None
    volume: RationalAmount | None
    currency: str | None
    result: RationalAmount | None = None
    result_status: Literal["known", "uncertain", "unknown"] | None = None
    result_reason: str | None = None
    manual: bool = False  # volume manuell nachgetragen (keine Geldbuchung)
    manual_note: str | None = None
    printed: bool = False  # volume = gedruckter Abrechnungsbetrag (keine Geldbuchung, nichts nachgetragen)
    manual_purpose: str | None = None  # 13.12.2026: "fee" = Verkauf zur Gebührenzahlung
    # 13.12.2026: Beleg weist Zahlungsbetrag 0 aus (Erlös für Gebühren/Steuern einbehalten) – nichts nachzutragen.
    printed_zero: bool = False


@dataclass(frozen=True, slots=True)
class TradeMonth:
    month: int
    buys: TradeAmount
    sells: TradeAmount


@dataclass(frozen=True, slots=True)
class TradeInstrumentRow:
    instrument_id: str | None
    buys: TradeAmount
    sells: TradeAmount
    result: TradeAmount


@dataclass(frozen=True, slots=True)
class TradeAnalysis:
    """Reiter Trades (10. Dezember 2026): Käufe und Verkäufe eines Kalenderjahrs nach Buchungstag. Summen nur in EUR
    (andere Währungen in foreign_currencies genannt); realisiertes Ergebnis nur aus Verkäufen mit bekanntem Ergebnis."""

    year: int
    account_ids: tuple[str, ...]
    data_revision: int
    buys: TradeAmount
    sells: TradeAmount
    result: TradeAmount
    gains: RationalAmount | None  # Summe der bekannten Gewinne; None, wenn kein Ergebnis bekannt ist
    losses: RationalAmount | None
    months: tuple[TradeMonth, ...]
    by_instrument: tuple[TradeInstrumentRow, ...]
    trades: tuple[TradeRow, ...]  # neueste zuerst
    foreign_currencies: tuple[str, ...]
    years: tuple[int, ...]  # Jahre mit realisierten Verkäufen laut FIFO-Auswertung


@dataclass(frozen=True, slots=True)
class SecurityDeliveryInput:
    """V10-209: nachträgliche Einlieferung (extern → Depot), Auslieferung (Depot → extern) oder Übertrag zwischen
    eigenen Depots. Reiner Stückvorgang ohne Geld; Anschaffungsdaten nur bei Einlieferung und optional (fehlend =
    unbekannt). delivery_id ist der Wiederholungsschutz (zweite Einreichung → POSSIBLE_DUPLICATE)."""

    delivery_id: str
    kind: Literal["inbound", "outbound", "transfer"]
    account_id: str  # Einlieferung: Zieldepot; Auslieferung/Übertrag: Quelldepot
    instrument_id: str
    quantity: ExactValue
    effective_date: date
    expected_data_revision: int
    destination_account_id: str | None = None  # nur Übertrag
    acquired_on: date | None = None
    acquisition_cost: ExactValue | None = None
    cost_currency: str | None = None
    note: str | None = None
    separate_from_purchase: bool = False  # V10-483: Zugang neben einem schon gebuchten gleichen Kauf ausdrücklich bestätigt

    def __post_init__(self):
        _required(self.delivery_id, "delivery_id")
        _required(self.account_id, "account_id")
        _required(self.instrument_id, "instrument_id")
        if self.kind not in {"inbound", "outbound", "transfer"}:
            raise ValueError("Lieferart muss inbound, outbound oder transfer sein")
        _decimal(self.quantity, "quantity", required=True)
        if compare_decimal_text(self.quantity.text, "0") <= 0:
            raise ValueError("Stückzahl muss positiv sein")
        if not isinstance(self.effective_date, date):
            raise ValueError("Wirksamkeitsdatum fehlt")
        if self.kind == "transfer":
            _required(self.destination_account_id or "", "destination_account_id")
            if self.destination_account_id == self.account_id:
                raise ValueError("Übertrag benötigt ein anderes Zieldepot")
        elif self.destination_account_id is not None:
            raise ValueError("Gegendepot nur beim Übertrag")
        if self.kind != "inbound" and (self.acquired_on is not None or self.acquisition_cost is not None
                                       or self.cost_currency is not None):
            raise ValueError("Anschaffungsdaten nur bei Einlieferungen; Überträge übernehmen sie aus den Tranchen")
        _decimal(self.acquisition_cost, "acquisition_cost")
        if self.acquisition_cost is not None and (self.acquisition_cost.text.startswith("-") or not self.cost_currency):
            raise ValueError("Bekannte Anschaffungskosten benötigen Währung und dürfen nicht negativ sein")
        if self.acquisition_cost is None and self.cost_currency is not None:
            raise ValueError("Kostenwährung ohne belegten Kostenbetrag bleibt unbekannt")


@dataclass(frozen=True, slots=True)
class SecurityDelivery:
    """V10-209: gespeicherte Lieferung. uncovered_quantity = Stücke ohne Tranchendeckung (Kosten unbekannt)."""

    delivery_id: str
    event_id: str
    kind: Literal["inbound", "outbound", "transfer"]
    account_id: str
    destination_account_id: str | None
    instrument_id: str
    quantity: ExactValue
    effective_date: date
    lot_ids: tuple[str, ...]
    uncovered_quantity: ExactValue | None
    cost_basis_status: Literal["known", "unknown", "not_applicable"]
    note: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class ManualCashBookingInput:
    """Nutzerauftrag 21.12.2026: Geldbuchung ohne Beleg auf einem Geldkonto (Einzahlung positiv, Auszahlung negativ).

    Wird ein gewöhnlicher Geldvorgang (CASH_BOOKING) mit Herkunft „manuell“; booking_id ist der Wiederholungsschutz
    (zweite Einreichung → POSSIBLE_DUPLICATE). Die Währung muss die Kontowährung sein."""

    booking_id: str
    account_id: str
    effective_date: date
    amount: ExactValue
    currency: str
    expected_data_revision: int
    purpose: str | None = None
    counterparty: str | None = None

    def __post_init__(self):
        _required(self.booking_id, "booking_id")
        _required(self.account_id, "account_id")
        _required(self.currency, "currency")
        _decimal(self.amount, "amount", required=True)
        if compare_decimal_text(self.amount.text, "0") == 0:
            raise ValueError("Betrag darf nicht 0 sein")
        if not isinstance(self.effective_date, date):
            raise ValueError("Buchungsdatum fehlt")


@dataclass(frozen=True, slots=True)
class ManualCashBooking:
    """Gespeicherte manuelle Geldbuchung (Nutzerauftrag 21.12.2026)."""

    booking_id: str
    event_id: str
    account_id: str
    effective_date: date
    amount: ExactValue
    currency: str
    purpose: str | None
    counterparty: str | None
    data_revision: int


# Parserauftrag 4.42: höchster Abstand in Kalendertagen zwischen Ausgang und Eingang eines gepaarten Übertrags.
TRANSFER_PAIR_WINDOW_DAYS = 14


@dataclass(frozen=True, slots=True)
class SecurityTransferLeg:
    """Parserauftrag 4.42: belegte Seite eines Depotübertrags aus einem übernommenen Import (nur Belegangaben).

    account_id: eindeutig zugeordnetes V10-Depot, sonst None. delivery_id: verbundener Übertrag (V10-209), sonst None;
    status_note nennt dann den Grund, warum die Seite offen ist."""

    leg_id: str
    import_id: str
    document_id: str | None
    bank: str
    direction: Literal["inbound", "outbound"]
    isin: str
    quantity: ExactValue
    transfer_date: date
    depot_number: str
    counterpart_depot: str | None
    reference: str | None
    account_id: str | None
    delivery_id: str | None
    status_note: str | None


@dataclass(frozen=True, slots=True)
class IncomeTaxStatus:
    """Steuerbeleg eines Vorgangs, den die Performance-Brücke als Ertrag einordnet.

    tax_documented: Abrechnung oder Steuermitteilung liegt vor (fehlende Steuer = 0 laut Beleg).
    confirmed_no_tax: Nutzer hat bestätigt, dass keine Steuer einbehalten wurde (nur ohne Beleg möglich)."""

    event_id: str
    is_income: bool
    tax_documented: bool
    confirmed_no_tax: bool
    confirmed_at: str | None
    data_revision: int


@dataclass(frozen=True, slots=True)
class IncomeTaxCandidate:
    """Ertrag eines Jahres ohne Abrechnung oder Steuermitteilung (12. Dezember 2026): Steuer unbekannt, bis der Nutzer
    „keine Steuer einbehalten“ bestätigt. amount = Gutschrift laut Geldbuchung (None = unbekannt)."""

    event_id: str
    booking_date: date
    amount: RationalAmount | None
    currency: str | None
    instrument_id: str | None
    account_id: str | None
    confirmed_no_tax: bool


PerformanceCompleteness = Literal["complete", "incomplete", "unknown"]


@dataclass(frozen=True, slots=True)
class PaymentEntry:
    """Reiter „Zahlungen“: Betrag eines Vorgangs in der gewählten Art (Ertrag brutto, Gebühr oder Steuer)."""

    event_id: str
    date: date
    instrument_id: str | None
    account_id: str | None
    currency: str | None  # nur ohne Wertpapier/Konto
    amount: RationalAmount | None
    completeness: Literal["complete", "incomplete", "unknown"]
    income_type: Literal["dividend", "interest", "other"] | None = None  # nur bei Erträgen


@dataclass(frozen=True, slots=True)
class PaymentRow:
    """Summen eines Wertpapiers bzw. Kontos je Periode (gleiche Reihenfolge wie PaymentsReport.periods)."""

    instrument_id: str | None
    account_id: str | None
    currency: str | None
    amounts: tuple[RationalAmount | None, ...]
    completeness: tuple[str, ...]
    total: RationalAmount | None
    total_completeness: str


@dataclass(frozen=True, slots=True)
class RealizedGainLot:
    """Anteil eines Kaufpostens an einem Verkauf (FIFO)."""

    lot_id: str
    acquired_on: date | None
    quantity: RationalAmount
    cost: RationalAmount | None
    currency: str | None


@dataclass(frozen=True, slots=True)
class RealizedGain:
    """Ein Verkauf mit Erlös, FIFO-Einstand und Ergebnis. Unbekannte Werte bleiben None, nie 0."""

    event_id: str
    sale_date: date
    account_id: str
    instrument_id: str
    quantity: RationalAmount
    currency: str | None
    credited: RationalAmount | None  # Gutschrift laut Buchung
    taxes: RationalAmount | None  # einbehaltene Steuern laut Beleg
    sale_fees: RationalAmount | None  # Verkaufskosten laut Beleg (nur Anzeige, in der Gutschrift enthalten)
    proceeds: RationalAmount | None  # Gutschrift + Steuern
    cost: RationalAmount | None  # FIFO-Einstand inkl. Kaufgebühren
    purchase_fees: RationalAmount | None  # davon Kaufgebühren
    result: RationalAmount | None
    status: Literal["known", "uncertain", "unknown"]
    reason: str | None
    lots: tuple[RealizedGainLot, ...]
    uncovered_quantity: RationalAmount


@dataclass(frozen=True, slots=True)
class RealizedGainTotal:
    currency: str
    proceeds: RationalAmount
    cost: RationalAmount
    result: RationalAmount
    gains: RationalAmount
    losses: RationalAmount
    count: int
    excluded_count: int  # Verkäufe mit unsicherem/unbekanntem Ergebnis, nicht in den Summen


@dataclass(frozen=True, slots=True)
class RealizedGainsReport:
    year: int | None
    account_ids: tuple[str, ...]
    data_revision: int
    years: tuple[int, ...]
    items: tuple[RealizedGain, ...]
    totals: tuple[RealizedGainTotal, ...]


@dataclass(frozen=True, slots=True)
class PaymentsReport:
    """Erträge (alle, Dividenden, Zinsen; brutto oder netto), Gebühren oder Steuern je Monat/Quartal/Jahr nach den
    Regeln der Performance-Brücke. cumulative_totals: laufende Summe ab Zeitraumbeginn je Periode."""

    date_from: date
    date_to: date
    mode: Literal["earnings", "dividends", "interest", "fees", "taxes"]
    granularity: Literal["month", "quarter", "year"]
    currency: str
    account_ids: tuple[str, ...]
    data_revision: int
    periods: tuple[str, ...]
    rows: tuple[PaymentRow, ...]
    period_totals: tuple[RationalAmount | None, ...]
    period_completeness: tuple[str, ...]
    total: RationalAmount | None
    total_completeness: str
    entries: tuple[PaymentEntry, ...]
    net: bool = False
    cumulative_totals: tuple[RationalAmount | None, ...] = ()
    cumulative_completeness: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PerformanceValuationLine:
    """V10-192: Bewertung eines Geldkontos bzw. einer Depotposition am Stichtag (Vermögensaufstellung).

    value in Berichtswährung; reported = Bankstand am Stichtag, calculated = fortgeschrieben (Bestand oder Kurs älter
    als der Stichtag), unknown = nicht bewertbar (nie 0)."""

    account_id: str
    instrument_id: str | None
    quantity: RationalAmount | None
    original_value: RationalAmount | None  # Kontowährung bzw. Kurswährung
    original_currency: str | None
    price: RationalAmount | None
    price_currency: str | None
    price_date: date | None
    price_source: Literal["market", "report", "report_value", "trade"] | None
    value: RationalAmount | None
    status: Literal["reported", "calculated", "unknown"]


@dataclass(frozen=True, slots=True)
class PerformanceBridgePosition:
    """V10-192: Anteil einer Brückenkategorie je Wertpapier, Konto oder (Währungsgewinne) Fremdwährung."""

    instrument_id: str | None
    account_id: str | None
    currency: str | None
    amount: RationalAmount | None
    completeness: PerformanceCompleteness
    event_count: int


@dataclass(frozen=True, slots=True)
class PerformanceBridgeCategory:
    """V10-192: Brückenzeile. Gebühren und Steuern sind als positive Beträge geführt und werden abgezogen."""

    category: Literal["initial_value", "capital_gains", "realized_capital_gains", "earnings", "fees", "taxes",
                      "currency_gains", "neutral_transfers", "final_value"]
    amount: RationalAmount | None
    completeness: PerformanceCompleteness
    positions: tuple[PerformanceBridgePosition, ...] = ()
    basis: RationalAmount | None = None  # nur Kurserfolge: Einstand der gehaltenen bzw. verkauften Stücke mit bekanntem Erfolg


@dataclass(frozen=True, slots=True)
class PerformanceBridgeNote:
    """V10-192: Hinweis zur Vollständigkeit oder zu einer angewandten Regel (Anzahl und Beispiel-IDs)."""

    code: str
    message: str
    count: int
    event_ids: tuple[str, ...] = ()
    instrument_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PerformanceBridge:
    """V10-192: Berechnungsbrücke Anfangswert → Endwert nach Vorlage Portfolio Performance.

    Endwert = Anfangswert + Kurserfolge + realisierte Kurserfolge + Erträge − Gebühren − Steuern
    + Währungsgewinne Cash + performanceneutrale Bewegungen + difference. difference = 0 heißt: Brücke geht exakt
    auf; sonst ist sie der ausgewiesene, nicht aufgeteilte Rest (None = nicht berechenbar). Bewegungen zählen ab dem
    Tag nach date_from bis einschließlich date_to."""

    date_from: date
    date_to: date
    currency: str
    account_ids: tuple[str, ...]
    data_revision: int
    categories: tuple[PerformanceBridgeCategory, ...]
    difference: RationalAmount | None
    completeness: PerformanceCompleteness
    neutral_inflows: RationalAmount | None
    neutral_outflows: RationalAmount | None
    start_lines: tuple[PerformanceValuationLine, ...]
    end_lines: tuple[PerformanceValuationLine, ...]
    notes: tuple[PerformanceBridgeNote, ...] = ()


@dataclass(frozen=True, slots=True)
class PeriodReturn:
    """Rendite der Depots in einem Monat, Quartal oder Jahr (Nutzerentscheidung 9. Dezember 2026, Reiter Rendite).

    Monat: zeitgewichtet nach Modified Dietz, Erfolg ÷ (Anfangswert + tagesgewichtete Zu-/Abflüsse); Erfolg =
    Kurserfolge + realisierte Kurserfolge + Erträge − Gebühren − Steuern laut Brücke. Quartal und Jahr: Monate verkettet.
    status: complete = alle Wertpapiere am Monatsanfang und -ende mit höchstens 7 Tage altem Kurs bewertet; partial =
    nur über die bewertbaren Wertpapiere (covered von holding_count), wenn sie mindestens die Hälfte des Kapitals tragen;
    unknown = nicht berechenbar (ratio None, nie 0);
    empty = kein Bestand und keine Bewegung."""

    period_start: date
    period_end: date
    ratio: RationalAmount | None
    status: Literal["complete", "partial", "unknown", "empty"]
    gain: RationalAmount | None = None
    capital: RationalAmount | None = None
    covered: int = 0
    holding_count: int = 0
    excluded_instrument_ids: tuple[str, ...] = ()
    # Anteil des bewerteten Kapitals (Teilbestand; unter 50 % wird der Monat unbekannt). None = nicht bestimmbar.
    coverage: RationalAmount | None = None
    # Monatserfolg ohne Erträge und realisierte Kurserfolge; Gebühren und Steuern bleiben enthalten.
    gain_without_income: RationalAmount | None = None
    # V10-497: Rendite ohne Erträge, wenn der Monat an einer großen Bewegung geteilt wurde; sonst gain_without_income ÷ capital.
    ratio_without_income: RationalAmount | None = None


@dataclass(frozen=True, slots=True)
class CapitalMonth:
    """Reiter Kapital (Nutzerentscheidung 9. Dezember 2026, Variante A): Depotwert am Monatsende und Kapitalbewegungen.

    Käufe/Verkäufe = Brückenwerte der Wertpapiervorgänge (Verkauf mit Erlös), Ein-/Auslieferungen = Stückbewegungen
    ohne Geld und erste Reports (bewertet). invested = kumuliert Käufe − Verkäufe + Einlieferungen − Auslieferungen
    seit dem ersten Bestand über die bewerteten Bewegungen; unvalued_moves = Anzahl Bewegungen ohne Wert bis zu diesem
    Monat (dann ist invested unvollständig und wird so gekennzeichnet). Monatswerte None = nicht belegt (nie 0);
    value_end None = Position ohne Bewertung."""

    period_start: date
    period_end: date
    value_end: RationalAmount | None
    buys: RationalAmount | None
    sells: RationalAmount | None
    transfers_in: RationalAmount | None
    transfers_out: RationalAmount | None
    invested: RationalAmount | None
    unvalued_moves: int = 0
    value_start: RationalAmount | None = None


@dataclass(frozen=True, slots=True)
class CapitalFlowPeriod:
    """Kapitalfluss eines Monats oder Jahres: Zufluss = Käufe + Einlieferungen, Abfluss = Verkäufe + Auslieferungen.
    None = mindestens eine Bewegung ohne Wert (nie 0)."""

    label_start: date
    inflow: RationalAmount | None
    outflow: RationalAmount | None


@dataclass(frozen=True, slots=True)
class CapitalYear:
    """Jahreszeile des Reiters Kapital. change = Depotwert Jahresende − Depotwert Vorjahresende − Netto (Wertzuwachs)."""

    year: int
    buys: RationalAmount | None
    sells: RationalAmount | None
    transfers_in: RationalAmount | None
    transfers_out: RationalAmount | None
    net: RationalAmount | None
    value_end: RationalAmount | None
    change: RationalAmount | None


@dataclass(frozen=True, slots=True)
class CapitalOverview:
    """Reiter Kapital (9. Dezember 2026): alle Kennzahlen aus den Kapitalmonaten im Kern; die Oberfläche formatiert nur.

    months: Monate mit Bestand oder Bewegung (wie angezeigt); gain = Depotwert − investiert, gain_ratio = gain ÷
    investiert; net_12 = Netto-Zufluss der letzten 12 angezeigten Monate über die bewerteten Monate (net_12_partial,
    wenn ein Monat mit Bewegung ohne Wert ausgelassen wurde). month_flows/year_flows für die Kapitalfluss-Balken."""

    currency: str
    data_revision: int
    months: tuple[CapitalMonth, ...]
    value: RationalAmount | None
    invested: RationalAmount | None
    unvalued_moves: int
    gain: RationalAmount | None
    gain_ratio: RationalAmount | None
    net_12: RationalAmount
    net_12_partial: bool
    month_flows: tuple[CapitalFlowPeriod, ...]
    year_flows: tuple[CapitalFlowPeriod, ...]
    years: tuple[CapitalYear, ...]


@dataclass(frozen=True, slots=True)
class WeightGroup:
    """Gruppe einer Gewichtung: Kurswert in der Bezugswährung, Anteil am Gesamtwert (exakter Bruch)."""

    key: str
    amount: RationalAmount
    ratio: RationalAmount
    holding_count: int
    calculated_count: int


@dataclass(frozen=True, slots=True)
class WeightDimension:
    """Gewichtung nach einer Dimension (asset = Wertpapier, klasse = Anlageklasse, depot, waehrung = Kurswährung).

    groups absteigend nach Kurswert; other_ratio = Anteil aller Gruppen nach den ersten ``slots`` (Ringdiagramm
    „Sonstige“, None ohne weitere Gruppen), other_count deren Anzahl."""

    key: Literal["asset", "klasse", "depot", "waehrung"]
    total: RationalAmount
    groups: tuple[WeightGroup, ...]
    other_ratio: RationalAmount | None
    other_count: int
    calculated_count: int
    unvalued_instrument_ids: tuple[str, ...]

    @property
    def other_amount(self) -> RationalAmount | None:
        """Kurswert aller Gruppen, die im Ringdiagramm unter „Sonstige“ stehen."""
        return None if self.total is None or self.other_ratio is None else self.total * self.other_ratio


@dataclass(frozen=True, slots=True)
class PortfolioWeighting:
    """Reiter Gewichtung und Dashboard (9. Dezember 2026: Rechnung im Kern). Offene Positionen am Stichtag;
    asset_class_count zählt die Anlageklassen aller offenen Positionen (auch ohne Kurswert)."""

    as_of: date
    currency: str
    data_revision: int
    dimensions: tuple[WeightDimension, ...]
    asset_class_count: int
    account_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PerformanceMapTile:
    """Kachel der Performance Map: Kurswert und Tagesveränderung letzter ÷ vorletzter API-Schlusskurs (None = unbekannt)."""

    instrument_id: str
    amount: RationalAmount
    day_change_ratio: RationalAmount | None
    price_date: date | None
    previous_price_date: date | None


@dataclass(frozen=True, slots=True)
class PerformanceMapGroup:
    asset_class: str
    amount: RationalAmount
    tiles: tuple[PerformanceMapTile, ...]


@dataclass(frozen=True, slots=True)
class PerformanceMap:
    """Performance Map (Reiter Rendite): Kacheln je Wertpapier, gruppiert nach Anlageklasse, absteigend nach Kurswert."""

    as_of: date
    currency: str
    data_revision: int
    groups: tuple[PerformanceMapGroup, ...]
    without_change_count: int
    unvalued_count: int


@dataclass(frozen=True, slots=True)
class CumulativeReturn:
    """Kumulierte Rendite über die letzte lückenlose Folge bekannter Monate (unbekannt ist nie 0 %).

    points: (Tag, kumulierte Rendite) – erster Punkt Monatsanfang mit 0, danach jeweils der Tag nach dem Monatsende."""

    since: date
    points: tuple[tuple[date, RationalAmount], ...]
    ratio: RationalAmount
    partial_count: int


@dataclass(frozen=True, slots=True)
class Drawdown:
    """Rückgang der zeitgewichteten Rendite vom bisherigen Höchststand (V10-357); Einzahlungen und Entnahmen wirken nicht.

    points wie ``CumulativeReturn``, Werte ≤ 0. ``maximum`` ist der tiefste davon, ``peak``/``trough`` Höchststand davor
    und Tiefpunkt, ``recovered`` der erste Punkt danach auf altem Höchststand (None = noch nicht erreicht)."""

    points: tuple[tuple[date, RationalAmount], ...]
    maximum: RationalAmount
    current: RationalAmount
    peak: date
    trough: date
    recovered: date | None


@dataclass(frozen=True, slots=True)
class ReturnYear:
    """Kachel Rendite (20.12.2026): Kalenderjahr (laufendes Jahr bis zum Stichtag). ttwr = verkettete Monatsrenditen
    (None = unbekannt, nie 0); change = Wertzuwachs in Berichtswährung (Depotwert Jahresende − Vorjahresende − Netto)."""

    year: int
    ttwr: RationalAmount | None
    ttwr_status: Literal["complete", "partial", "unknown", "empty"]
    change: RationalAmount | None


@dataclass(frozen=True, slots=True)
class ReturnMetrics:
    """Kachel Rendite (Nutzerauftrag 20.12.2026) über den Zeitraum der kumulierten Rendite (since bis until).

    irr = interner Zinsfuß p. a. (geldgewichtet): Anfangswert am Vortag von since, Netto-Kapitalfluss je Monat zur
    Monatsmitte, Depotwert am Stichtag; None mit irr_note, wenn ein Wert fehlt oder keine Lösung existiert.
    ttwr = kumulierte zeitgewichtete Rendite, ttwr_annual = auf ein Jahr umgerechnet (365 Tage)."""

    since: date
    until: date
    start_value: RationalAmount | None
    end_value: RationalAmount | None
    net_flow: RationalAmount | None
    gain: RationalAmount | None  # Wertzuwachs im Zeitraum = Depotwert am Stichtag − Anfangswert − Netto-Kapitalfluss
    irr: RationalAmount | None
    irr_note: str | None
    ttwr: RationalAmount | None
    ttwr_annual: RationalAmount | None
    years: tuple[ReturnYear, ...]


@dataclass(frozen=True, slots=True)
class DashboardReturns:
    """Dashboard-Werte, die die Monatsrechnung brauchen. gain_ratio = (Depotwert lt. Bestand − investiert) ÷ investiert.

    bridge: Berechnungsbrücke seit dem ersten Kapitalmonat bis zum Stichtag (None mit bridge_error, wenn sie scheitert)."""

    currency: str
    data_revision: int
    capital: CapitalOverview | None
    gain_ratio: RationalAmount | None
    cumulative: CumulativeReturn | None
    bridge: tuple[PerformanceBridgeCategory, ...] | None
    bridge_error: str | None
    metrics: ReturnMetrics | None = None
    simple: CumulativeReturn | None = None
    simple_without_income: CumulativeReturn | None = None
    cumulative_without_income: CumulativeReturn | None = None


@dataclass(frozen=True, slots=True)
class PortfolioReturns:
    currency: str
    account_ids: tuple[str, ...]
    data_revision: int
    months: tuple[PeriodReturn, ...]
    quarters: tuple[PeriodReturn, ...]
    years: tuple[PeriodReturn, ...]
    capital: tuple[CapitalMonth, ...] = ()  # je Monat wie months (Reiter Kapital)
    opening_value: RationalAmount | None = RationalAmount(0)


@dataclass(frozen=True, slots=True)
class FundCostLine:
    """Reiter Gebühren (Nutzerauftrag 9. Dezember 2026): ein ETF/Fonds über die letzten 12 Monate, Berichtswährung.

    average_value = zeitgewichteter Kurswert (Monatsabschnitte, Käufe/Verkäufe tagesgewichtet, Kursänderung je Abschnitt
    hälftig); cost = average_value × gepflegte TER (Schätzung, keine Buchung). gain = Kurserfolg realisiert und
    unrealisiert, earnings = Erträge brutto laut Brücke; Quoten auf das tagesgewichtete Kapital (Modified Dietz).
    None = unbekannt (nie 0); gain_known False = Kurs veraltet, Kategorie unvollständig oder Mengenabgleich offen."""

    instrument_id: str
    current_value: RationalAmount | None
    average_value: RationalAmount | None
    gain: RationalAmount | None
    gain_ratio: RationalAmount | None
    earnings: RationalAmount | None
    earnings_ratio: RationalAmount | None
    ter_percent: ExactValue | None
    cost: RationalAmount | None
    sold: bool  # am Stichtag kein Bestand mehr, im Zeitraum gehalten


@dataclass(frozen=True, slots=True)
class FundCosts:
    as_of: date
    date_from: date
    currency: str
    account_ids: tuple[str, ...]
    data_revision: int
    lines: tuple[FundCostLine, ...]  # höchste Gebühr zuerst, ohne TER danach
    total_cost: RationalAmount  # Summe der bekannten Gebühren
    cost_ratio: RationalAmount | None  # total_cost ÷ Durchschnittsposition der Fonds mit TER
    ter_missing_instrument_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PrecomputeDetail:
    """Laufzeit eines frisch gerechneten und gespeicherten einzelnen Ergebnisses."""
    view: str
    scope: str
    period: str
    variant: str
    seconds: float
    own_seconds: float


@dataclass(frozen=True, slots=True)
class HistoricalPrecomputeStatus:
    total: int
    completed: int
    next_as_of: str | None
    archived_results: int
    active_as_of: str | None = None
    failed_months: int = 0


@dataclass(frozen=True, slots=True)
class BackgroundRun:
    """Ein protokollierter Lauf des Hintergrunddienstes (Kurse, Belegordner, Online-Abgleich)."""
    task: Literal["kurse", "ordner", "online", "rechnen", "historie"]
    started_at: str
    finished_at: str | None
    outcome: Literal["ok", "fehler", "nicht_eingerichtet", "uebersprungen"]
    message: str
    counts: tuple[tuple[str, int], ...] = ()
    details: tuple[PrecomputeDetail, ...] = ()


@dataclass(frozen=True, slots=True)
class BackgroundImport:
    """Import, den der Ordnerlauf als Vorschau gestartet hat; übernommen wird nur durch den Nutzer."""
    import_id: str
    started_at: str
    file_names: tuple[str, ...]
    state: str | None  # Jobstatus; None = Job nicht (mehr) auffindbar


@dataclass(frozen=True, slots=True)
class BackgroundStatus:
    running: bool
    folders: tuple[str, ...]
    runs: tuple[BackgroundRun, ...]  # neueste zuerst
    imports: tuple[BackgroundImport, ...]  # neueste zuerst
    pending_review: int  # Belege in Ordnerimporten mit Status queued/running/needs_review
    history: HistoricalPrecomputeStatus | None = None


@dataclass(frozen=True, slots=True)
class BackgroundSettingsView:
    """Einstellungen des Hintergrunddienstes (``hintergrund.json`` im Profil). ``revision`` schützt vor dem Überschreiben
    einer zwischenzeitlich geänderten Datei; leer, solange keine Datei existiert."""
    folders: tuple[str, ...]
    folder_minutes: int
    prices_enabled: bool
    price_minutes: int
    revision: str
    problem: str | None = None  # Lesefehler der Datei; Speichern ersetzt sie dann
    history_enabled: bool = True


@dataclass(frozen=True, slots=True)
class BackgroundSettingsInput:
    folders: tuple[str, ...]
    folder_minutes: int
    prices_enabled: bool
    price_minutes: int
    expected_revision: str
    history_enabled: bool = True


class BackgroundService(Protocol):
    """Blick der Oberflächen auf den Hintergrunddienst (docs/Hintergrunddienst.md). Schreibt nur seine eigenen
    Einstellungen; Läufe legen höchstens Importvorschauen an, übernommen wird nur durch den Nutzer."""
    def get_background_status(self, limit: int = 20) -> BackgroundStatus: ...
    def get_background_settings(self) -> BackgroundSettingsView: ...
    def save_background_settings(self, value: BackgroundSettingsInput) -> BackgroundSettingsView: ...
    def request_background_run(self, task: Literal["ordner", "kurse"]) -> None: ...
    def get_background_run_details(self, started_at: str, task: str) -> tuple[PrecomputeDetail, ...]: ...
    def note_user_activity(self) -> None: ...  # Seite wurde geöffnet: die historische Rechnung macht Pause


@dataclass(frozen=True, slots=True)
class PrecomputeStatus:
    """Stand der vorberechneten Ansichten (docs/Hintergrunddienst.md, Stufe 3)."""
    enabled: bool  # Ergebnisablage eingerichtet
    stored: int  # vorberechnete Ergebnisse in der Ablage
    current: int  # davon passend zum aktuellen Datenstand
    computed_at: str | None  # Berechnungszeitpunkt des ältesten veralteten (sonst des neuesten) Ergebnisses
    running: bool  # Hintergrund rechnet gerade
    serves_stale: bool  # Ansichten zeigen bis zur Neuberechnung den alten Stand (nur mit laufendem Hintergrund)

    @property
    def stale(self) -> bool:
        return self.enabled and self.stored > self.current


@dataclass(frozen=True, slots=True)
class PrecomputeReport:
    computed: int
    failed: int
    seconds: float
    complete: bool  # False: Daten änderten sich während der Rechnung, Ergebnisse nicht gespeichert
    messages: tuple[str, ...] = ()
    recomputed: int = 0  # tatsächlich frisch gespeicherte Ergebnisse, einschließlich Teilrechnungen
    reused: int = 0  # aus der Ablage übernommene Ergebnisse
    result_stamp: str | None = None  # tatsächlich abgearbeiteter Datenstand
    details: tuple[PrecomputeDetail, ...] = ()


class OnlineSyncSource(Protocol):
    """Platzhalter für den späteren Online-Abgleich: liefert nur Belege/Umsätze zur Vorschau, bucht nie selbst.
    Zugangsdaten nur aus dem Windows-Anmeldetresor, TAN/SCA immer durch den Nutzer."""
    name: str
    def collect(self) -> tuple[DocumentUpload, ...]: ...


class ApplicationService(OnlineBankingService, Protocol):
    def check_integrity(self) -> IntegrityReport: ...
    def list_audit_changes(self, entity_type: str | None = None, entity_id: str | None = None, cursor: str | None = None, limit: int = 100) -> AuditPage: ...
    def list_changes_since(self, since_revision: int, cursor: str | None = None, limit: int = 100) -> ChangeFeedPage: ...
    def apply_capital_action(self, value: CapitalActionInput) -> CapitalActionReport: ...
    def list_capital_actions(self, account_id: str | None = None) -> tuple[CapitalAction, ...]: ...
    def revert_capital_action(self, event_id: str, expected_data_revision: int) -> int: ...
    def suggest_capital_actions(self, account_id: str) -> tuple[CapitalActionSuggestion, ...]: ...
    def list_open_document_capital_actions(self, account_id: str) -> tuple[OpenDocumentCapitalAction, ...]: ...
    def list_accounts(self, cursor: str | None = None, limit: int = 100) -> AccountPage: ...
    def find_accounts_by_identifier(self, kind: str, context: str | None, value: str) -> tuple[str, ...]: ...
    def find_instruments_by_identifier(self, kind: str, context: str, value: str) -> tuple[str, ...]: ...
    def get_job_for_import(self, import_id: str) -> ImportJob: ...
    def get_commit_report(self, import_id: str) -> CommitReport | None: ...
    def list_imports(self, cursor: str | None = None, limit: int = 100) -> ImportPage: ...
    def get_last_import_at(self) -> str | None: ...
    def begin_page_reads(self) -> None:
        """Beginn eines lesenden Seitenaufrufs; endet mit ``end_page_reads`` im selben Thread."""
        ...

    def end_page_reads(self) -> None: ...
    def get_last_change(self) -> tuple[datetime, str] | None: ...
    def search_imports(self, *, cursor: str | None = None, limit: int = 50, status: str | None = None,
                       query: str | None = None, bank: str | None = None, date_from: str | None = None,
                       date_to: str | None = None) -> ImportPage: ...
    def list_import_folders(self) -> ImportFolderPage: ...
    def list_import_folder_files(self, folder: str | None, cursor: str | None = None, limit: int = 50) -> ImportFolderFilePage: ...
    def list_import_folder_first_files(self, limit: int = 50) -> tuple[ImportFolderFilePage, ...]: ...
    def save_account(self, value: AccountInput, expected_revision: int | None) -> Account: ...
    def rename_account(self, account_id: str, name: str, expected_revision: int) -> Account: ...
    def delete_account(self, account_id: str, expected_revision: int) -> None: ...
    def get_account(self, account_id: str) -> Account: ...
    def list_depot_cash_account_links(self, depot_account_id: str) -> tuple[DepotCashAccountLink, ...]: ...
    def save_depot_cash_account_link(self, value: DepotCashAccountLinkInput, expected_revision: int | None) -> DepotCashAccountLink: ...
    def close_depot_cash_account_link(self, link_id: str, valid_to: str, expected_revision: int) -> DepotCashAccountLink: ...
    def deactivate_account(self, account_id: str, expected_revision: int, closing_date: date | None = None,
                           target_account_id: str | None = None) -> Account: ...
    def activate_account(self, account_id: str, expected_revision: int) -> Account: ...
    def set_account_total_inclusion(self, account_id: str, expected_revision: int, include: bool) -> Account: ...
    def save_instrument(self, value: InstrumentInput, expected_revision: int | None) -> Instrument: ...
    def get_instrument(self, instrument_id: str) -> Instrument: ...
    def get_instruments(self, instrument_ids: tuple[str, ...]) -> tuple[Instrument, ...]: ...
    def confirm_instrument_review(self, instrument_id: str, expected_revision: int) -> Instrument: ...
    def list_instruments(self, cursor: str | None = None, limit: int = 100) -> InstrumentPage: ...
    def suggest_instrument(self, instrument_id: str | None = None, isin: str | None = None,
                           wkn: str | None = None) -> OpenFigiLookupResult: ...
    def list_instrument_suggestions(self) -> tuple[OpenFigiLookupResult, ...]: ...
    def online_lookup_enabled(self) -> bool: ...
    def apply_instrument_suggestion(self, instrument_id: str, expected_revision: int,
                                    suggestion: OpenFigiSuggestion, accepted_fields: tuple[str, ...]) -> Instrument: ...
    def save_fund_characteristic(self, value: FundCharacteristicInput) -> FundCharacteristic: ...
    def get_fund_characteristic(self, instrument_id: str, as_of: date) -> FundCharacteristic | None: ...
    def suggest_fund_characteristic(self, instrument_id: str, as_of: date) -> FundCharacteristicSuggestion: ...
    def save_base_rate(self, value: BaseRateInput) -> BaseRate: ...
    def list_base_rates(self) -> tuple[BaseRate, ...]: ...
    def recalculate_advance_tax(self, tax_year: int) -> AdvanceTaxRecalculation: ...
    def forecast_advance_tax(self, as_of: date) -> AdvanceTaxForecast: ...
    def save_market_price(self, value: MarketPriceInput) -> MarketPrice: ...
    def list_stored_prices(self, instrument_id: str, year: int | None = None) -> StoredPrices: ...
    def delete_stored_prices(self, instrument_id: str, prices: tuple[tuple[str, int], ...]) -> int: ...
    def restore_stored_price(self, instrument_id: str, price_id: str) -> None: ...
    def get_market_values(self, as_of: date, account_ids: tuple[str, ...] = ()) -> MarketValueReport: ...
    def save_exchange_rate(self, value: ExchangeRateInput) -> ExchangeRate: ...
    def get_exchange_rate(self, rate_id: str) -> ExchangeRate: ...
    def convert_currency(self, value: CurrencyConversionInput) -> CurrencyConversion: ...
    def record_opening(self, value: OpeningBalanceInput) -> OpeningBalance: ...
    def get_opening(self, opening_id: str) -> OpeningBalance: ...
    def delete_opening(self, opening_id: str, expected_data_revision: int) -> int: ...
    def upload_document(self, upload: DocumentUpload) -> DocumentUploadResult: ...
    def find_document_by_sha256(self, digest: str) -> Document | None: ...
    def fetch_api_prices(self, as_of: date, account_ids: tuple[str, ...] = (), price_api=None, *, online=False) -> dict: ...
    # Vorberechnete Ansichten (docs/Hintergrunddienst.md, Stufe 3)
    def get_result_stamp(self) -> str: ...
    def get_precompute_status(self) -> PrecomputeStatus: ...
    def precompute_views(self, as_of: date, should_stop: Callable[[], bool] | None = None) -> PrecomputeReport: ...
    def next_historical_date(self, today: date) -> date | None: ...
    def precompute_historical_views(self, as_of: date, should_stop: Callable[[], bool] | None = None) -> PrecomputeReport: ...
    def get_historical_precompute_status(self, today: date) -> HistoricalPrecomputeStatus: ...
    # ETF-Durchschau über den Datenserver (X-Ray, Sektor, Branche, Region, Land, Unternehmensgröße)
    def get_xray_positions(self, weighting, holdings, masters, **options) -> dict: ...
    # Vergleich im Diagramm Performance (application/comparison.py): Index oder Wertpapier vom Datenserver
    def list_comparison_options(self): ...
    def get_comparison_series(self, key: str, days: tuple[date, ...]): ...
    # Risiko, Rebalancing, Kosten und Steuern (application/portfolio_health.py)
    def get_position_correlation(self, as_of: date, account_ids: tuple[str, ...] = (), years: int = 3, *, watchlist: bool = False): ...
    # Watchlist (application/watchlist.py): beobachtete Wertpapiere ohne Bestand
    def get_watchlist(self, as_of: date) -> tuple: ...
    def save_watch_item(self, item) -> tuple: ...
    def remove_watch_item(self, isin: str) -> None: ...
    def get_instrument_returns(self, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR", *, only_ready: bool = False): ...
    def get_price_history(self, instrument_id: str): ...
    # Kursentwicklung über N Jahre je Wertpapier (application/price_development.py); ohne Netzabruf
    def get_price_developments(self, as_of: date, periods: tuple[int, ...], instrument_ids: tuple[str, ...]) -> dict: ...
    def get_volatilities(self, as_of: date, instrument_ids: tuple[str, ...]) -> dict: ...
    def get_price_marks(self) -> dict: ...
    def save_price_marks(self, instrument_id: str, value) -> None: ...
    def get_mark_quotes(self, instrument_ids: tuple[str, ...], today: date | None = None) -> dict: ...
    def get_security_details(self) -> dict: ...
    def save_security_details(self, key: str, value) -> None: ...
    def get_automatic_security_details(self, isins, as_of: date | None = None) -> dict: ...
    def get_analysis_settings(self): ...
    def save_analysis_settings(self, value): ...
    def get_rebalancing(self, as_of: date, account_ids: tuple[str, ...] = ()): ...
    def get_net_efficiency(self, as_of: date, account_ids: tuple[str, ...] = ()): ...
    def get_allocation_drift(self, as_of: date, account_ids: tuple[str, ...] = ()): ...
    # Zielschema (application/target_scheme.py)
    def get_scheme_settings(self): ...
    def save_scheme_settings(self, value): ...
    def get_scheme_report(self, as_of: date, account_ids: tuple[str, ...] = (), *, include_stocks: bool = True, new_money=None): ...
    # Ist-Stand nach eigenen Regeln (application/portfolio_check.py)
    def get_portfolio_check(self, as_of: date, account_ids: tuple[str, ...] = (), look_through: bool = False): ...
    def get_sale_effects(self, as_of: date, instrument_id: str, account_ids: tuple[str, ...] = ()): ...
    def get_new_money_plan(self, as_of: date, amount, account_ids: tuple[str, ...] = ()): ...
    # Rebalancing-Simulator (application/rebalancing_simulation.py)
    def get_rebalancing_plan(self): ...
    def save_rebalancing_plan(self, value): ...
    def simulate_rebalancing(self, plan, today: date): ...
    def propose_rebalancing(self, plan, today: date, account_ids: tuple[str, ...] = ()): ...
    # Überblick (application/everyday.py)
    def get_everyday_settings(self): ...
    def save_everyday_settings(self, value): ...
    def get_wealth_table(self, today: date): ...
    def save_wealth_entries(self, changes: dict, *, replace: bool = False) -> None: ...
    def get_hints(self, as_of: date): ...
    def list_statement_gaps(self) -> tuple[StatementGap, ...]: ...
    def get_import_statement_gaps(self, import_id: str) -> tuple[StatementGap, ...]: ...
    def preview_opening_correction(self, manual_booking_ids: tuple[str, ...] = ()) -> OpeningCorrection | None: ...
    def apply_opening_correction(self, manual_booking_ids: tuple[str, ...], expected_data_revision: int) -> OpeningCorrection: ...
    def get_month_report(self, year: int, month: int, today: date): ...
    def get_exemption_plan(self, as_of: date): ...
    def get_savings_projection(self, goal, today: date): ...
    # Kreditkarte ausgleichen (application/card_settlement.py)
    def get_card_settlement(self, account_id: str): ...
    def settle_card(self, account_id: str, payment_event_ids: tuple[str, ...], expected_data_revision: int) -> int: ...
    def unsettle_card(self, account_id: str, payment_event_id: str, expected_data_revision: int) -> None: ...

    # Haushaltsbuch (application/household.py)
    def get_household_settings(self): ...
    def save_household_settings(self, value): ...
    def get_household_book(self): ...
    def add_household_categories(self) -> int: ...
    def save_household_rules(self, values: tuple[tuple[str, str], ...]) -> int: ...  # (Suchtext, Kategorie-ID)
    def list_dashboard_cash_accounts(self) -> tuple[str, ...]: ...
    def set_dashboard_cash_account(self, account_id: str, selected: bool) -> tuple[str, ...]: ...
    def list_cash_terms(self) -> dict: ...  # Konto → CashTerms, nur Konten mit Angaben
    def save_cash_terms(self, values: dict) -> None: ...  # Konto → CashTerms (application/dashboard_cash.py)
    def get_dashboard_cash(self, as_of: date): ...
    def warm_xray_positions(self, weighting, holdings, masters, *, holdings_as_of: date | None = None) -> bool: ...
    def start_import(self, value: ImportStart) -> ImportJob: ...
    def get_job(self, job_id: str) -> ImportJob: ...
    def get_import_document_results(self, job_id: str) -> tuple[ImportDocumentResult, ...]: ...
    def cancel_job(self, job_id: str, expected_revision: int) -> ImportJob: ...
    def get_import_preview(self, import_id: str) -> ImportPreview: ...
    def get_import_review_state(self, import_id: str, *, include_stale: bool = False) -> ImportReviewState: ...
    def renew_import_preview(self, import_id: str) -> ImportJob: ...
    def list_dividend_reversal_targets(self, import_id: str, candidate_id: str) -> tuple[DividendReversalTarget, ...]: ...
    def assign_depot_number(self, import_id: str, candidate_id: str, account_id: str, expected_revision: int) -> Account: ...
    def assign_report_section(self, import_id: str, candidate_id: str, account_id: str, expected_revision: int) -> Account: ...
    def discard_import(self, import_id: str, expected_revision: int) -> ImportJob: ...
    def preview_delete_imports(self, import_ids: tuple[str, ...]) -> DeleteImportPreview: ...
    def delete_imports(self, import_ids: tuple[str, ...], expected_data_revision: int, request_id: str | None = None, release_instrument_origins: bool = False) -> int: ...
    def resolve_import_item(self, import_id: str, decision: ConflictDecision, expected_revision: int) -> ImportPreview: ...
    def resolve_import_items(self, import_id: str, decisions: tuple[ConflictDecision, ...], expected_revision: int) -> ImportPreview: ...
    def commit_import(self, command: CommitImport) -> CommitReport: ...
    def preview_rollback(self, selection: RollbackSelection) -> RollbackPreview: ...
    def execute_rollback(self, command: ExecuteRollback) -> RollbackReport: ...
    def search_transactions(self, query: Search) -> TransactionPage: ...
    def list_possible_duplicate_transactions(self, cursor: str | None = None, limit: int = 100) -> PossibleDuplicatePage: ...
    def list_balance_history(self, account_ids: tuple[str, ...] = (), instrument_id: str | None = None,
                             currency: str | None = None, date_from: date | None = None,
                             date_to: date | None = None, cursor: str | None = None,
                             limit: int = 100) -> BalanceHistoryPage: ...
    def export_transactions(self, query: Search, format: Literal["csv", "json"] = "json") -> ExportPage: ...
    def export_balances(self, as_of: date, format: Literal["csv", "json"] = "json", cursor: str | None = None, limit: int = 100) -> ExportPage: ...
    def suggest_recurring(self, as_of: date, minimum_occurrences: int = 3) -> tuple[RecurringSuggestion, ...]: ...
    def get_transaction(self, event_id: str) -> TransactionDetail: ...
    def classify_cash_flow(self, value: CashFlowClassificationInput) -> CashFlowClassification: ...
    def clear_cash_flow_classification(self, value: ClearCashFlowClassificationInput) -> int: ...
    def get_transfer_confirmation_summary(self) -> TransferConfirmationSummary: ...
    def clear_all_transfer_confirmations(self, expected_data_revision: int) -> int: ...
    def list_transfer_suggestions(self, max_day_difference: int = 3, limit: int = 100) -> TransferSuggestionPage: ...
    def plan_ambiguous_transfers(self, max_day_difference: int = 3, limit: int = 10_000) -> AmbiguousTransferPlan: ...
    def list_document_assignments(self, status: str = "open", limit: int = 200,
                                  assigned_by: str | None = None) -> DocumentAssignmentPage: ...
    def find_previous_imports(self, document_ids: tuple[str, ...]) -> tuple[PreviousImport, ...]: ...
    def new_parser_version_available(self, document_id: str) -> bool | None: ...
    def record_import_rejection(self, original_name: str, source_path: str | None, reason: str,
                                parser_version: str | None = None, sha256: str | None = None) -> ImportRejection: ...
    def list_import_rejections(self, limit: int = 500) -> tuple[ImportRejection, ...]: ...
    def overwrite_previous_imports(self, document_ids: tuple[str, ...], expected_data_revision: int) -> OverwriteReport: ...
    def assign_document(self, command: AssignDocument) -> DocumentAssignment: ...
    def dismiss_document_assignment(self, command: DismissDocumentAssignment) -> DocumentAssignment: ...
    def release_document_assignments(self, command: ReleaseDocumentAssignments) -> DocumentAssignmentRelease: ...
    def refresh_document_assignments(self) -> dict: ...
    def list_cash_flow_categories(self, cursor: str | None = None, limit: int = 100) -> CashFlowCategoryPage: ...
    def list_cash_flow_category_rules(self, cursor: str | None = None, limit: int = 100) -> CashFlowCategoryRulePage: ...
    def save_cash_flow_category(self, value: CashFlowCategoryInput) -> CashFlowCategory: ...
    def save_cash_flow_category_rule(self, value: CashFlowCategoryRuleInput) -> CashFlowCategoryRule: ...
    def assign_cash_flow_category(self, value: AssignCashFlowCategory) -> int: ...
    def get_document(self, document_id: str) -> DocumentContent: ...
    def get_document_metadata(self, document_id: str) -> Document: ...
    def get_overview(self, as_of: date, account_ids: tuple[str, ...] = (), *, include_zero: bool = True) -> Overview: ...
    def get_depot_holdings(self, as_of: date, account_ids: tuple[str, ...] = (), *,
                           include_history: bool = True, include_closed: bool = True,
                           include_combined: bool = False, include_costs: bool = True,
                           include_evidence: bool = True) -> DepotHoldings: ...
    def rebuild_derived_balances(self, expected_data_revision: int) -> DerivedBalancesRebuildReport: ...
    def get_wealth_by_institution(self, as_of: date) -> "WealthByInstitution": ...
    def get_profile_value_history(self, as_of: date, date_from: date | None = None, kind: str = "cash",
                                  progress=None) -> tuple["ProfileValuePoint", ...]: ...
    def list_unknown_quantity_purchases(self, depot_account_id: str | None = None) -> UnknownQuantityPurchases: ...
    def resolve_unknown_quantities(self, command: ResolveUnknownQuantities) -> UnknownQuantityResolution: ...
    def get_depot_activity(self, account_id: str, instrument_id: str, as_of: date, date_from: date | None = None) -> DepotActivitySummary: ...
    def get_instrument_result(self, instrument_id: str, as_of: date) -> InstrumentResult: ...
    def get_performance_bridge(self, date_from: date, date_to: date, account_ids: tuple[str, ...] = (),
                               currency: str = "EUR") -> PerformanceBridge: ...
    def get_period_returns(self, date_to: date, account_ids: tuple[str, ...] = (), currency: str = "EUR",
                           progress=None, *, date_from: date | None = None) -> PortfolioReturns: ...
    def get_capital_overview(self, date_to: date, account_ids: tuple[str, ...] = (), currency: str = "EUR",
                             progress=None) -> CapitalOverview | None: ...
    def get_portfolio_weighting(self, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR",
                                slots: int = 8) -> PortfolioWeighting: ...
    def get_performance_map(self, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR") -> PerformanceMap: ...
    def get_dashboard_returns(self, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR",
                              progress=None, weighting: PortfolioWeighting | None = None, *, date_from: date | None = None) -> DashboardReturns: ...
    def get_fund_costs(self, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR",
                       include_sold: bool = False) -> FundCosts: ...
    def get_payments(self, date_from: date, date_to: date, mode: str = "earnings", granularity: str = "year",
                     account_ids: tuple[str, ...] = (), currency: str = "EUR", net: bool = False) -> PaymentsReport: ...
    def get_dividend_calendar(self, as_of: date, account_ids: tuple[str, ...] = (), currency: str = "EUR",
                              net: bool = True) -> "DividendCalendar": ...
    def get_income_tax_status(self, event_id: str) -> IncomeTaxStatus: ...
    def get_realized_gains(self, year: int | None = None, account_ids: tuple[str, ...] = ()) -> RealizedGainsReport: ...
    def set_income_tax_confirmation(self, event_id: str, confirmed: bool, expected_data_revision: int) -> IncomeTaxStatus: ...
    def list_income_tax_candidates(self, year: int, account_ids: tuple[str, ...] = ()) -> tuple[IncomeTaxCandidate, ...]: ...
    def record_security_delivery(self, value: SecurityDeliveryInput) -> SecurityDelivery: ...
    def list_security_deliveries(self, account_id: str | None = None) -> tuple[SecurityDelivery, ...]: ...
    def delete_security_delivery(self, delivery_id: str, expected_data_revision: int) -> int: ...
    def record_manual_cash_booking(self, value: ManualCashBookingInput) -> ManualCashBooking: ...
    def list_manual_cash_bookings(self, account_id: str | None = None) -> tuple[ManualCashBooking, ...]: ...
    def delete_manual_cash_booking(self, booking_id: str, expected_data_revision: int) -> int: ...
    def list_transfer_legs(self, account_id: str | None = None) -> tuple[SecurityTransferLeg, ...]: ...
    def pair_transfer_legs(self) -> int: ...
    def save_exemption_order(self, value: ExemptionOrderInput) -> ExemptionOrder: ...
    def get_latest_exemption_order(self, tax_subject_id: str, tax_year: int) -> ExemptionOrder | None: ...
    def get_planned_exemption_order(self, tax_subject_id: str, tax_year: int) -> tuple[ExemptionOrder | None, tuple[str, ...]]: ...
    def save_tax_subject(self, value: TaxSubjectInput) -> TaxSubject: ...
    def get_tax_subject(self, tax_subject_id: str) -> TaxSubject: ...
    def list_tax_subjects(self, cursor: str | None = None, limit: int = 100) -> TaxSubjectPage: ...
    def get_tax_institution_setting(self, institution: str) -> TaxInstitutionSetting: ...
    def save_tax_institution_setting(self, value: TaxInstitutionSettingInput) -> TaxInstitutionSetting: ...
    def list_loss_pot_openings(self, through_year: int) -> tuple[LossPotOpening, ...]: ...
    def save_loss_pot_opening(self, value: LossPotOpeningInput) -> LossPotOpening: ...
    def save_tax_consumption(self, value: TaxConsumptionInput) -> None: ...
    def get_tax_summary(self, tax_subject_id: str, tax_year: int, as_of: date | None = None) -> TaxSummary: ...
    def get_tax_year_overview(self, tax_year: int, tax_subject_id: str | None = None, limit: int = 500) -> TaxYearOverview: ...
    def get_tax_by_instrument(self, tax_year: int, tax_subject_id: str | None = None) -> TaxByInstrument: ...
    def get_tax_analysis(self, tax_year: int, tax_subject_id: str | None = None) -> TaxAnalysis: ...
    def get_trade_analysis(self, year: int, account_ids: tuple[str, ...] = ()) -> TradeAnalysis: ...
    def list_manual_trade_amounts(self) -> tuple[ManualTradeAmount, ...]: ...
    def list_printed_trade_amounts(self) -> tuple[PrintedTradeAmount, ...]: ...
    def save_manual_trade_amount(self, value: ManualTradeAmountInput) -> ManualTradeAmount: ...
    def delete_manual_trade_amount(self, event_id: str, expected_data_revision: int) -> int: ...
    def undo_manual_trade_amount(self, event_id: str, expected_data_revision: int) -> ManualTradeAmount | None: ...
    def list_loss_offsets(self, tax_year: int) -> tuple[LossOffsetRecord, ...]: ...
    def list_loss_pot_activity(self, tax_year: int) -> tuple[LossPotActivity, ...]: ...
    def first_loss_pot_reference_year(self, through_year: int) -> int: ...
    def list_annual_tax_statements(self, tax_year: int, tax_subject_id: str | None = None) -> tuple[AnnualTaxRecord, ...]: ...
    def list_cost_reports(self, depot_account_id: str | None = None,
                          instrument_id: str | None = None) -> tuple[CostReportRecord, ...]: ...
    def start_reparse(self) -> ReparseRun: ...
    def list_reprocessing_documents(self, *, query: str = "", bank: str = "", document_type: str = "",
                                    parser_version: str = "", document_status: str = "all", page: int = 1,
                                    page_size: int = 100) -> ReprocessingDocumentPage: ...
    def reprocessing_document_options(self) -> ReprocessingDocumentOptions: ...
    def start_reprocessing_import(self, document_ids: tuple[str, ...]) -> tuple[ImportJob | None, tuple[str, ...]]: ...
    def list_unsupported_documents(self) -> tuple[Document, ...]: ...
    def count_unsupported_documents(self) -> int: ...
    def get_latest_reparse(self) -> ReparseRun | None: ...
