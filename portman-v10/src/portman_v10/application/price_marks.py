"""Kursmarken (V10-400): eigene Kursgrenzen in EUR je Wertpapier und der Hinweis, wenn eine erreicht ist."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from portman_v10.application.everyday import Hint
from portman_v10.domain.rational import RationalAmount

MAX_NOTE = 200
STALE_DAYS = 7    # ältere Kurse gelten für eine Marke nicht mehr als aktuell


@dataclass(frozen=True, slots=True)
class PriceMarks:
    lower: Decimal | None = None
    upper: Decimal | None = None
    note: str = ""

    def is_empty(self) -> bool:
        return self.lower is None and self.upper is None

    def problem(self) -> str | None:
        for label, value in (("Untere", self.lower), ("Obere", self.upper)):
            if value is not None and (not value.is_finite() or not Decimal(0) < value <= Decimal(10_000_000)):
                return f"{label} Kursmarke muss größer als 0 und höchstens 10 Millionen Euro sein."
        if self.lower is not None and self.upper is not None and not self.lower < self.upper:
            return "Die untere Kursmarke muss unter der oberen liegen."
        if self.is_empty() and self.note.strip():
            return "Zur Notiz fehlt eine Kursmarke."
        return f"Die Notiz darf höchstens {MAX_NOTE} Zeichen haben." if len(self.note) > MAX_NOTE else None


@dataclass(frozen=True, slots=True)
class MarkQuote:
    price: RationalAmount
    day: date


def reached(marks: PriceMarks, price: RationalAmount) -> str | None:
    """unten, oben oder None; der Kurs genau auf der Marke zählt als erreicht."""
    if marks.lower is not None and not RationalAmount.from_decimal(format(marks.lower, "f")) < price:
        return "unten"
    if marks.upper is not None and not price < RationalAmount.from_decimal(format(marks.upper, "f")):
        return "oben"
    return None


def mark_hints(marks, quotes, as_of: date) -> tuple[Hint, ...]:
    """Ohne Kurs der letzten Tage wird das gemeldet, statt die Marke stillschweigend nicht zu prüfen."""
    hints = []
    for instrument_id, value in sorted(marks.items()):
        quote = quotes.get(instrument_id)
        if quote is None or (as_of - quote.day).days > STALE_DAYS:
            hints.append(Hint("kursmarke", False, instrument_id, quote.day if quote else None, note="ohne-kurs"))
        elif (side := reached(value, quote.price)) is not None:
            hints.append(Hint("kursmarke", True, instrument_id, quote.day, quote.price, note=side))
    return tuple(hints)


__all__ = ["MarkQuote", "PriceMarks", "STALE_DAYS", "mark_hints", "reached"]
