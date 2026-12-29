"""Realisierte Gewinne: FIFO-Zuordnung von Verkäufen zu Kaufposten eines Depots (23. November 2026).

Regeln:
- Kaufposten (Lots) werden in der Reihenfolge ihres Anschaffungsdatums verbraucht (FIFO je Depot und Wertpapier). Ein
  Anfangsbestand ohne Anschaffungsdatum zählt mit seinem Tag (``latest_day``): spätestens dann wurde er erworben.
- Einstand eines Postens = seine belegten Anschaffungskosten (bei Käufen die Belastung einschließlich Kaufgebühren),
  anteilig nach Stück.
- Veräußerungserlös = Gutschrift + einbehaltene Steuern, also Kurswert abzüglich Verkaufskosten.
- Ergebnis = Erlös − Einstand. Fehlt ein Wert oder reichen die Posten nicht, bleibt das Ergebnis unbekannt (nie 0).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)


@dataclass(frozen=True, slots=True)
class FifoLot:
    lot_id: str
    acquired_on: date | None
    original_quantity: RationalAmount
    cost: RationalAmount | None
    fee: RationalAmount | None
    currency: str | None
    latest_day: date | None = None

    @property
    def order(self) -> tuple:
        return self.acquired_on or self.latest_day or date.max, self.lot_id


@dataclass(frozen=True, slots=True)
class FifoPart:
    lot: FifoLot
    quantity: RationalAmount
    cost: RationalAmount | None
    fee: RationalAmount | None


@dataclass(frozen=True, slots=True)
class FifoSale:
    parts: tuple[FifoPart, ...]
    uncovered: RationalAmount  # Stück ohne Kaufposten

    def cost(self, currency: str | None) -> RationalAmount | None:
        """Einstand in der Erlöswährung; unbekannt bei Lücke, fehlenden Kosten oder fremder Währung."""
        if self.uncovered != ZERO or not self.parts or currency is None:
            return None
        total = ZERO
        for part in self.parts:
            if part.cost is None or part.lot.currency != currency:
                return None
            total += part.cost
        return total

    def fees(self) -> RationalAmount | None:
        total = ZERO
        for part in self.parts:
            if part.fee is None:
                return None
            total += part.fee
        return total


class DepotLotFifo:
    """Restmengen der Kaufposten eines Depots für ein Wertpapier."""

    def __init__(self) -> None:
        self._lots: dict[str, FifoLot] = {}
        self._remaining: dict[str, RationalAmount] = {}

    def add(self, lot: FifoLot, quantity: RationalAmount) -> None:
        self._lots[lot.lot_id] = lot
        self._remaining[lot.lot_id] = self._remaining.get(lot.lot_id, ZERO) + quantity

    def remove(self, lot_id: str, quantity: RationalAmount) -> bool:
        """Gezielter Abgang (Übertrag, Kapitalmaßnahme). False, wenn der Posten dafür nicht reicht."""
        available = self._remaining.get(lot_id, ZERO)
        if available < quantity:
            self._remaining[lot_id] = ZERO
            return False
        self._remaining[lot_id] = available - quantity
        return True

    def remaining(self) -> RationalAmount:
        return sum((value for value in self._remaining.values() if ZERO < value), ZERO)

    def open_parts(self) -> tuple[FifoPart, ...]:
        """Offene Kaufposten in FIFO-Reihenfolge mit anteiligem Einstand; ändert die Restmengen nicht."""
        copy = DepotLotFifo()
        copy._lots, copy._remaining = dict(self._lots), dict(self._remaining)
        return copy.sell(self.remaining()).parts

    def sell(self, quantity: RationalAmount) -> FifoSale:
        order = sorted((lot for lot_id, lot in self._lots.items() if ZERO < self._remaining[lot_id]), key=lambda lot: lot.order)
        parts = []
        open_quantity = quantity
        for lot in order:
            if open_quantity == ZERO:
                break
            available = self._remaining[lot.lot_id]
            take = available if available < open_quantity else open_quantity
            self._remaining[lot.lot_id] = available - take
            open_quantity -= take
            share = take / lot.original_quantity
            parts.append(FifoPart(lot, take, lot.cost * share if lot.cost is not None else None,
                                  lot.fee * share if lot.fee is not None else None))
        return FifoSale(tuple(parts), open_quantity)
