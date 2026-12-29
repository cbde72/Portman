"""Kreditkarte ausgleichen (V10-413): ordnet Zahlungen vom Girokonto den Kartenabrechnungen zu. Reine Zuordnung ohne Speicherzugriff.

Zwei Fälle: Eine Überweisung auf die Karte steht dort schon als Gutschrift und wird nur verknüpft. Der Einzug des
Belastungssaldos steht auf keiner Kartenabrechnung; ihm fehlt die Gutschrift auf dem Kartenkonto. Zugeordnet wird nur bei
exakt gleichem Betrag und eindeutigem Treffer, sonst bleibt die Zahlung offen."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import re
from typing import Literal
import unicodedata

CARD_CONTEXTS = frozenset({"miles & more"})   # Abrechnungen dieser Karten nennen den Einzug nicht
MIN_CARD_DIGITS = 12                          # letzte vier Ziffern wären im Buchungstext nicht eindeutig
CREDIT_DAYS = 5                               # Überweisung → Gutschrift auf der Karte
DEBIT_DAYS = 31                               # letzter Umsatz der Abrechnung → Einzug


PAYMENT_TEXT = re.compile(r"^\W*(?:ihre\s+)?(?:überweisung|ueberweisung|einzahlung|zahlung|lastschrift|einzug|ausgleich)", re.IGNORECASE)


def is_card_payment_text(*texts: str | None) -> bool:
    """Umsatztext der Karte nennt eine Zahlung des Inhabers (V10-447); sonst ist die Gutschrift eine Erstattung."""
    return any(PAYMENT_TEXT.match(unicodedata.normalize("NFKC", text)) for text in texts if text)


@dataclass(frozen=True, slots=True)
class CardPayment:
    """Zahlung von einem eigenen Geldkonto an die Karte; amount positiv."""

    event_id: str
    account_id: str
    account_name: str
    day: date
    amount: Decimal


@dataclass(frozen=True, slots=True)
class CardCredit:
    event_id: str
    day: date
    amount: Decimal
    recognized: bool | None = True            # Zahlung an die Karte; False = Erstattung eines Händlers, None = unklar


@dataclass(frozen=True, slots=True)
class CardStatement:
    """Abrechnung mit letztem Umsatztag und Saldo; negativ = wird eingezogen, positiv = Guthaben wird vorgetragen."""

    document_id: str
    day: date
    balance: Decimal


@dataclass(frozen=True, slots=True)
class CardSettlement:
    payment: CardPayment
    kind: Literal["book", "link"]             # book: Gutschrift buchen und verknüpfen; link: vorhandene Gutschrift verknüpfen
    day: date                                 # Umsatztag der Abrechnung bzw. Tag der Gutschrift
    credit_event_id: str | None = None        # bei link
    document_id: str | None = None            # bei book


@dataclass(frozen=True, slots=True)
class CardSettlementPlan:
    account_id: str
    account_name: str
    currency: str
    supported: bool                           # vollständige Kartennummer hinterlegt und Kartenart bekannt
    proposals: tuple[CardSettlement, ...]
    settled: tuple[CardSettlement, ...]
    unmatched: tuple[CardPayment, ...]        # kein oder kein eindeutiger Treffer
    earlier: int                              # Zahlungen vor dem ersten Kartenumsatz
    open_statements: tuple[CardStatement, ...]
    balance: Decimal | None                   # Kartenstand laut Bestandsindex; None = unbekannt (kein Anfangsbestand)
    balance_after: Decimal | None
    data_revision: int


def card_numbers(account) -> tuple[str, ...]:
    """Vollständige Kartennummern eines unterstützten Kartenkontos; gekürzte Kennungen reichen nicht."""
    return tuple(item.value for item in account.identifiers if item.identifier_type == "card_number" and item.context.casefold() in CARD_CONTEXTS
                 and item.value.isdigit() and len(item.value) >= MIN_CARD_DIGITS)


def _unique_pairs(payments, targets, fits):
    """Paare, bei denen beide Seiten genau einen Partner haben; dazu alle Zahlungen mit mindestens einem Treffer."""
    options = {payment.event_id: [target for target in targets if fits(payment, target)] for payment in payments}
    uses: dict[int, int] = {}
    for found in options.values():
        for target in found:
            uses[id(target)] = uses.get(id(target), 0) + 1
    pairs = [(payment, options[payment.event_id][0]) for payment in payments
             if len(options[payment.event_id]) == 1 and uses[id(options[payment.event_id][0])] == 1]
    return pairs, {key for key, found in options.items() if found}


def _credit_fits(payment: CardPayment, credit: CardCredit) -> bool:
    return credit.amount == payment.amount and 0 <= (credit.day - payment.day).days <= CREDIT_DAYS


def statement_fits(payment: CardPayment, statement: CardStatement) -> bool:
    return statement.balance == -payment.amount and 0 <= (payment.day - statement.day).days <= DEBIT_DAYS


def match_payments(payments, credits, statements) -> tuple[tuple[CardSettlement, ...], tuple[CardPayment, ...]]:
    """(Vorschläge, offene Zahlungen). Eine passende Gutschrift geht vor: sonst stünde die Zahlung zweimal auf der Karte.

    V10-447: Eine gleich hohe Erstattung eines Händlers ist keine Zahlung an die Karte. Passt eine Gutschrift mit unklarem
    Text, bleibt die Zahlung offen; Portman bucht dann keine zweite Gutschrift."""
    linked, touched = _unique_pairs(payments, [item for item in credits if item.recognized], _credit_fits)
    touched |= {payment.event_id for payment in payments for item in credits if item.recognized is None and _credit_fits(payment, item)}
    booked, _found = _unique_pairs([item for item in payments if item.event_id not in touched], statements, statement_fits)
    proposals = [CardSettlement(payment, "link", credit.day, credit_event_id=credit.event_id) for payment, credit in linked]
    proposals += [CardSettlement(payment, "book", statement.day, document_id=statement.document_id) for payment, statement in booked]
    known = {item.payment.event_id for item in proposals}
    return (tuple(sorted(proposals, key=lambda item: (item.payment.day, item.payment.event_id))),
            tuple(item for item in payments if item.event_id not in known))


__all__ = ["CARD_CONTEXTS", "MIN_CARD_DIGITS", "CardCredit", "CardPayment", "CardSettlement", "CardSettlementPlan", "CardStatement",
           "card_numbers", "is_card_payment_text", "match_payments", "statement_fits"]
