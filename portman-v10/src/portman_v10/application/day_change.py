"""Gewinn zum Vortag (V10-407): Summe der im Kern je Position berechneten Tagesgewinne, unbekannte bleiben ausgewiesen."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from portman_v10.application.contracts import DepotHolding
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)


@dataclass(frozen=True, slots=True)
class DayChange:
    """gain in EUR und ratio = gain ÷ Wert zum jeweils vorletzten Kurs; None = keine Position vergleichbar.

    Die Kurstage sind je Wertpapier verschieden (Feiertage, Fonds, Krypto); first_day und last_day nennen die Spanne."""
    gain: RationalAmount | None
    ratio: RationalAmount | None
    first_day: date | None
    last_day: date | None
    previous_day: date | None    # nur bei einheitlichem Vergleichstag
    missing: int                 # Wertpapiere ohne vergleichbaren Kurs


def day_change(holdings: tuple[DepotHolding, ...]) -> DayChange:
    items = [item for item in holdings if item.current_quantity is None or item.current_quantity != ZERO]
    known = [item for item in items if item.api_day_gain is not None and item.api_day_previous_value is not None]
    missing = len({item.instrument_id for item in items if item.api_day_gain is None or item.api_day_previous_value is None})
    if not known:
        return DayChange(None, None, None, None, None, missing)
    gain = sum((item.api_day_gain for item in known), ZERO)
    before = sum((item.api_day_previous_value for item in known), ZERO)
    days = [item.api_price_date for item in known]
    previous = {item.api_previous_price_date for item in known}
    return DayChange(gain, gain / before if ZERO < before else None, min(days), max(days),
                     previous.pop() if len(previous) == 1 else None, missing)
