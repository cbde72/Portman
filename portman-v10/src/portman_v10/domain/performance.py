"""V10-192: Rechenregeln der Performance-Brücke nach Vorlage Portfolio Performance.

Exakt rational; keine SQL-, Parser- oder Oberflächenabhängigkeit. Formeln und Entscheidungen: docs/Performance.md.
"""
from dataclasses import dataclass

from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)

# Abspaltungen speichert die Kapitalmaßnahme als „capital_spin_off“ (20.12.2026: bisher nur „spin_off“ geprüft, die
# Abspaltung zählte als Einlieferung ohne Wert). Zuteilung und Verfall von Bezugsrechten sind ebenfalls Kapitalmaßnahmen
# ohne Zu- oder Abfluss (Nutzerentscheidung 20.12.2026).
CAPITAL_ACTION_KINDS = frozenset({"capital_split", "capital_reverse_split", "capital_exchange", "capital_merger", "capital_spin_off",
                                  "spin_off", "RIGHTS_ALLOCATION", "RIGHTS_EXPIRY"})
INCOME_KINDS = frozenset({"DIVIDEND", "INTEREST", "DISTRIBUTION", "INCOME"})
SALE_KINDS = frozenset({"SELL", "REDEMPTION"})
NEUTRAL_CLASSIFICATIONS = frozenset({"internal_transfer", "external_inflow", "external_outflow"})


@dataclass(frozen=True, slots=True)
class EventFacts:
    """Belegte Merkmale eines Vorgangs, aus denen die Brückenkategorie folgt (keine Texterkennung)."""

    kind: str
    cash_sign: int  # Vorzeichen der Summe aller Geldpositionen; 0 = keine Geldposition oder Summe 0
    has_stock: bool  # mindestens eine Stückposition
    attributed: bool  # Wertpapierzuordnung zum Vorgang (Parser-Wertpapierangaben)
    sale_document: bool  # Verkaufs-/Einlösungsbeleg verknüpft
    dividend_reversal: bool  # Geldbuchung eines Dividendenstornos
    has_fee: bool  # Komponente „fee“
    has_tax: bool  # Komponente „tax“
    has_income_detail: bool  # Komponente „other“ (Steuermitteilung zu einem Ertrag)
    classification: str | None  # Zahlungsstrom-Einordnung (V10-61), manuell vor Import
    movement_types: frozenset[str] = frozenset()  # V10-208: belegte Parser-Buchungsarten der Geldpositionen
    net_report_only: bool = False  # Prüfbefund 2 (12.12.2026): einziger Beleg nennt nur den Nettobetrag (Deka-Quartalsbericht)


# V10-208: belegte Buchungsart → Brückenkategorie (REVERSAL bleibt bei den Ersatzregeln).
MOVEMENT_TYPE_CATEGORIES = {
    "DIVIDEND_CREDIT": "income", "INTEREST_CREDIT": "income", "INTEREST_DEBIT": "income",
    "SECURITY_BUY": "buy", "SECURITY_SELL": "sell",
    "TAX_DEBIT": "tax", "TAX_REFUND": "tax", "FEE_DEBIT": "fee", "FEE_REFUND": "fee",
    "DEPOSIT": "neutral", "WITHDRAWAL": "neutral", "TRANSFER": "neutral", "STANDING_ORDER": "neutral",
    "DIRECT_DEBIT": "neutral", "CARD_PAYMENT": "neutral", "INTERNAL_TRANSFER": "neutral",
}


def classify_event(facts: EventFacts) -> tuple[str, str | None]:
    """Liefert (Kategorie, Hinweiscode).

    Kategorien: buy, sell, income, fee, tax, capital_action, stock_movement, neutral.
    Hinweiscodes: unclassified (Kontobuchung ohne Einordnung → neutral), untyped_security_credit
    (Gutschrift mit Wertpapierbezug ohne Buchungsart → neutral, nicht geraten).
    """
    kind = facts.kind
    if kind in CAPITAL_ACTION_KINDS:
        return "capital_action", None
    if kind == "BUY":
        return "buy", None
    if kind in SALE_KINDS:
        return "sell", None
    if kind in INCOME_KINDS or facts.dividend_reversal:
        return "income", None
    if facts.classification in NEUTRAL_CLASSIFICATIONS:
        return "neutral", None
    if facts.classification == "income":
        return "income", None
    if facts.classification == "expense":
        return "fee", None
    typed = {MOVEMENT_TYPE_CATEGORIES.get(value) for value in facts.movement_types}
    if len(typed) == 1 and None not in typed:
        return next(iter(typed)), None  # eindeutige belegte Buchungsart; mehrdeutig → Ersatzregeln
    if facts.cash_sign == 0 and facts.has_stock:
        return "stock_movement", None
    if facts.attributed and facts.sale_document:
        return "sell", None
    if facts.attributed and facts.has_income_detail and facts.cash_sign > 0:
        return "income", None
    if facts.has_fee:
        return "fee", None
    if facts.has_tax:
        return ("income", None) if facts.cash_sign > 0 else ("tax", None)
    if facts.attributed and facts.cash_sign < 0:
        return "buy", None
    if facts.attributed and facts.cash_sign > 0:
        return "neutral", "untyped_security_credit"
    if kind == "opening_balance":
        return "neutral", None
    return "neutral", "unclassified"



DIVIDEND_KINDS = frozenset({"DIVIDEND", "DISTRIBUTION"})
DIVIDEND_MOVEMENT_TYPES = frozenset({"DIVIDEND_CREDIT"})
INTEREST_MOVEMENT_TYPES = frozenset({"INTEREST_CREDIT", "INTEREST_DEBIT"})


def income_type(facts: EventFacts) -> str:
    """V10-196: Art eines Ertrags – dividend (Dividende/Ausschüttung samt Storno), interest oder other.

    Nur aus Vorgangsart oder eindeutiger belegter Buchungsart; ohne solchen Beleg „other“, nicht geraten."""
    if facts.kind in DIVIDEND_KINDS or facts.dividend_reversal:
        return "dividend"
    if facts.kind == "INTEREST":
        return "interest"
    if facts.movement_types and facts.movement_types <= DIVIDEND_MOVEMENT_TYPES:
        return "dividend"
    if facts.movement_types and facts.movement_types <= INTEREST_MOVEMENT_TYPES:
        return "interest"
    return "other"


def income_tax_documented(facts: EventFacts) -> bool:
    """Steuer eines Ertrags ist belegt, wenn eine Abrechnung oder Steuermitteilung vorliegt (Ertragsvorgang,
    Dividendenstorno, Steuer- oder Steuermitteilungskomponente). Fehlende Steuer gilt dann als 0 laut Beleg;
    sonst ist sie unbekannt (Nutzerentscheidung 19. November 2026)."""
    if facts.dividend_reversal or facts.has_tax or facts.has_income_detail:
        return True
    # Prüfbefund 2 (12.12.2026): ein Bericht, der nur den wiederangelegten Nettobetrag nennt (Deka), belegt keine Steuer.
    return facts.kind in INCOME_KINDS and not facts.net_report_only

def _min(left: RationalAmount, right: RationalAmount) -> RationalAmount:
    return left if left < right else right


class PeriodFifo:
    """FIFO je Wertpapier innerhalb des Zeitraums (PP-Methode).

    Basis des Anfangsbestands ist sein Wert am Anfangsstichtag, Basis eines Kaufs im Zeitraum sein Kurswert ohne
    Gebühren und Steuern. Realisiert = Erlös ohne Gebühren/Steuern − verbrauchte Basis. Fehlende Menge oder Basis
    macht das realisierte Ergebnis unbekannt, sobald ein Verkauf sie verbrauchen müsste.
    """

    def __init__(self, quantity: RationalAmount | None, value: RationalAmount | None):
        self._lots: list[list[RationalAmount | None]] = []
        self._realized = ZERO
        self._sold_basis = ZERO
        self._known = True
        self._has_sale = False
        if quantity is None:
            self._lots.append([None, None])
        elif ZERO < quantity:
            self._lots.append([quantity, value])

    def buy(self, quantity: RationalAmount | None, value: RationalAmount | None) -> None:
        self._lots.append([quantity, value])

    def sell(self, quantity: RationalAmount | None, proceeds: RationalAmount | None) -> None:
        self._has_sale = True
        if quantity is None or proceeds is None or not self._known:
            self._known = False
            return
        remaining = quantity
        basis = ZERO
        while ZERO < remaining:
            if not self._lots:
                self._known = False
                return
            lot = self._lots[0]
            lot_quantity, lot_value = lot
            if lot_quantity is None or lot_value is None:
                self._known = False
                return
            take = _min(lot_quantity, remaining)
            part = lot_value * take / lot_quantity
            basis = basis + part
            lot[0] = lot_quantity - take
            lot[1] = lot_value - part
            remaining = remaining - take
            if lot[0] == ZERO:
                self._lots.pop(0)
        self._realized = self._realized + proceeds - basis
        self._sold_basis = self._sold_basis + basis

    def split(self, delta: RationalAmount | None) -> None:
        """Reiner Split (gleiches Wertpapier, kein Geld): Stücke aller Lots im Verhältnis neu/alt, Basis unverändert.

        ``delta`` ist die Stückänderung der Kapitalmaßnahme; ohne belegte Lotmengen bleibt die Zuordnung unbekannt."""
        if delta is None or any(lot[0] is None for lot in self._lots):
            self._known = False
            return
        total = ZERO
        for lot in self._lots:
            total = total + lot[0]
        if not ZERO < total or not ZERO < total + delta:
            self._known = False
            return
        factor = (total + delta) / total
        for lot in self._lots:
            lot[0] = lot[0] * factor

    def deliver(self, quantity: RationalAmount, value: RationalAmount | None) -> None:
        """Stücke zu Käufen ohne Stückzahl: Deren Beträge (und ``value`` für den Rest) sind die Basis der gelieferten Stücke."""
        paid = [lot for lot in self._lots if lot[0] is None]
        self._lots = [lot for lot in self._lots if lot[0] is not None]
        values = [value, *(lot[1] for lot in paid)]
        self._lots.append([quantity, None if any(item is None for item in values) else sum(values, ZERO)])

    def move_out(self, quantity: RationalAmount) -> tuple[RationalAmount, bool]:
        """Fusion/Umtausch: gibt ``quantity`` Stücke samt Basis ab (kein Verkauf). Ergebnis: Basis und ob sie belegt ist.

        Reichen die belegten Stücke nicht aus oder fehlt eine Stückzahl, gehen alle Lots mit ihren bekannten Beträgen über."""
        quantities = [lot[0] for lot in self._lots]
        if any(item is None for item in quantities) or not quantity < sum(quantities, ZERO):
            basis = sum((lot[1] for lot in self._lots if lot[1] is not None), ZERO)
            proven = (self._known and bool(self._lots) and all(lot[1] is not None for lot in self._lots)
                      and (any(item is None for item in quantities) or sum(quantities, ZERO) == quantity))
            self._lots = []
            return basis, proven
        basis, proven, remaining = ZERO, self._known, quantity
        while ZERO < remaining:
            lot = self._lots[0]
            take = _min(lot[0], remaining)
            if lot[1] is None:
                proven = False
            else:
                part = lot[1] * take / lot[0]
                basis, lot[1] = basis + part, lot[1] - part
            lot[0], remaining = lot[0] - take, remaining - take
            if lot[0] == ZERO:
                self._lots.pop(0)
        return basis, proven

    def spin_off(self, value: RationalAmount) -> None:
        """Abspaltung: Die Stücke bleiben, ``value`` geht als Basis anteilig an das neue Wertpapier über."""
        if any(lot[1] is None for lot in self._lots):
            self._known = False
            return
        total = sum((lot[1] for lot in self._lots), ZERO)
        if not ZERO < total:
            self._known = False
            return
        for lot in self._lots:
            lot[1] = lot[1] * (total - value) / total

    def move_in(self, quantity: RationalAmount, basis: RationalAmount, proven: bool) -> None:
        self._lots.append([quantity, basis])
        self._known = self._known and proven

    def mark_unknown(self) -> None:
        self._known = False

    @property
    def has_sale(self) -> bool:
        return self._has_sale

    @property
    def realized(self) -> RationalAmount | None:
        """0 ohne Verkauf im Zeitraum; None, wenn die Zuordnung nicht belegt ist."""
        if not self._has_sale:
            return ZERO
        return self._realized if self._known else None

    @property
    def sold_basis(self) -> RationalAmount | None:
        """Basis (Einstand) der verkauften Stücke; None, wenn die Zuordnung nicht belegt ist."""
        return self._sold_basis if self._known or not self._has_sale else None


def total_capital_gain(start_value: RationalAmount | None, end_value: RationalAmount | None,
                       trade_flows: RationalAmount | None) -> RationalAmount | None:
    """Kurserfolg gesamt eines Wertpapiers: Endwert − Anfangswert − (Käufe − Verkäufe ± Ein-/Auslieferungen)."""
    if start_value is None or end_value is None or trade_flows is None:
        return None
    return end_value - start_value - trade_flows
