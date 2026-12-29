"""Volatilität eines Wertpapiers (V10-435): Schwankung der Tagesrenditen der letzten 12 Monate, hochgerechnet auf ein Jahr.

Standardabweichung der Tagesrenditen in EUR × Wurzel der Kurstage pro Jahr (Aktien rund 250, Krypto 365; aus der Reihe
gezählt). Fehlkurse, die am nächsten Kurstag wieder verschwinden, zählen nicht. Reicht die Reihe nicht, bleibt der Wert
unbekannt."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from portman_v10.application.price_development import months_before
from portman_v10.domain.rational import RationalAmount

MONTHS = 12
MIN_RETURNS, MIN_DAYS = 120, 180     # rund ein halbes Jahr
END_LOOKBACK_DAYS = 45               # der Kurscache wird nicht täglich gefüllt
SPIKE, BACK = Decimal("0.10"), Decimal("0.01")   # über 10 % weg und am nächsten Kurstag wieder auf 1 % genau zurück
JUMP = Decimal(3)                    # Verdreifachung über Nacht: Kursreihe wechselt die Notierung


@dataclass(frozen=True, slots=True)
class PriceVolatility:
    ratio: RationalAmount | None     # p. a., 0,2 = 20 %
    start: date | None = None
    end: date | None = None
    skipped: int = 0                 # weggelassene Fehlkurse
    reason: str | None = None        # warum unbekannt


def _without_spikes(closes: list[tuple[date, Decimal]]) -> list[tuple[date, Decimal]]:
    kept = closes[:1]
    for index in range(1, len(closes)):
        previous, value = kept[-1][1], closes[index][1]
        following = closes[index + 1][1] if index + 1 < len(closes) else None
        if following is not None and abs(value / previous - 1) > SPIKE and abs(following / previous - 1) <= BACK:
            continue
        kept.append(closes[index])
    return kept


def price_volatility(as_of: date, closes) -> PriceVolatility:
    """``closes``: (Tag, Schlusskurs in EUR), aufsteigend, um Splits und Ausschüttungen bereinigt."""
    known = [(day, value) for day, value in closes if value > 0 and day <= as_of]
    if not known or (as_of - known[-1][0]).days > END_LOOKBACK_DAYS:
        return PriceVolatility(None, reason="keine aktuellen Tageskurse im Kurscache")
    end = known[-1][0]
    window = [item for item in known if item[0] >= months_before(end, MONTHS)]
    with localcontext() as context:
        context.prec = 28
        kept = _without_spikes(window)
        start, count = kept[0][0], len(kept) - 1
        if count < MIN_RETURNS or (end - start).days < MIN_DAYS:
            return PriceVolatility(None, start, end, reason="weniger als ein halbes Jahr Tageskurse im Kurscache")
        factors = [value / previous for (_day, previous), (_next, value) in zip(kept, kept[1:])]
        if any(factor > JUMP or factor * JUMP < 1 for factor in factors):
            return PriceVolatility(None, start, end, reason="Kursreihe mit Bruch im Kurscache")
        mean = sum(factors, Decimal(0)) / count
        variance = sum(((factor - mean) ** 2 for factor in factors), Decimal(0)) / (count - 1)
        yearly = (variance * count * 365 / (end - start).days).sqrt().quantize(Decimal("1e-10"))
    return PriceVolatility(RationalAmount.from_decimal(format(yearly, "f")), start, end, len(window) - len(kept))


__all__ = ["END_LOOKBACK_DAYS", "MONTHS", "PriceVolatility", "price_volatility"]
