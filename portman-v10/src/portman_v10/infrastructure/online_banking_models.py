"""Kurzlebige Ergebnisobjekte für Online-Abfragen; diese Werte werden nicht persistiert."""
from dataclasses import dataclass, field
from datetime import date
import hashlib
import json


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def asset_type(name, _isin=""):
    """Neutrale Bezeichnung für die reine Abrufanzeige; keine fachliche Einstufung."""
    return "Wertpapier"


@dataclass
class Position:
    key: str
    name: str
    isin: str = ""
    wkn: str = ""
    asset_type: str = "Wertpapier"
    quantity: str | None = None
    cost: str | None = None
    value: str | None = None
    currency: str = "EUR"
    quote_date: str | None = None


@dataclass
class Snapshot:
    account: str
    period: str
    as_of: str | None
    sheet: str
    positions: list[Position] = field(default_factory=list)
    complete: bool = True
    date_basis: str = "retrieval"
    warnings: list[str] = field(default_factory=list)


@dataclass
class Balance:
    period: str
    category: str
    account: str
    value: str
    sheet: str
    row: int
    priority: int = 20


@dataclass
class BankTransaction:
    account: str
    external_id: str
    date: str
    kind: str
    amount: str
    currency: str = "EUR"
    value_date: str = ""
    purpose: str = ""
    counterparty: str = ""
    bank_reference: str = ""
    operation: str = ""
    booking_text: str = ""
    counterparty_iban: str = ""
    counterparty_bic: str = ""
    raw_text: str = ""
    document_reference: str = ""


@dataclass
class BankDocument:
    account: str
    external_id: str
    title: str
    date: str
    content_b64: str = field(repr=False)
    media_type: str = "application/pdf"
    whole_customer: bool = False  # V10-479: Bank nennt kein Konto zum Dokument (comdirect-PostBox); der Beleg ordnet sich selbst zu


@dataclass(frozen=True)
class OnlineAccountSource:
    """Kennungen des eigenen Bankkontos aus der Bankantwort, unabhängig vom Empfänger."""
    kind: str
    iban: str = ""
    number: str = ""
    subaccount: str = ""
    currency: str | None = None


@dataclass
class ImportBatch:
    path: str
    file_hash: str
    source_sheet: str = ""
    snapshots: list[Snapshot] = field(default_factory=list)
    balances: list[Balance] = field(default_factory=list)
    transactions: list[BankTransaction] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    account_names: list[str] = field(default_factory=list)
    documents: list[BankDocument] = field(default_factory=list)
    history_end: str = ""
    source_details: dict[str, OnlineAccountSource] = field(default_factory=dict)
    notices: list[str] = field(default_factory=list)


ALL_HISTORY_START = date(1900, 1, 1)
