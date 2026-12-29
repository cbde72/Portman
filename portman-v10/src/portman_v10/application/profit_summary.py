"""Kachel Rendite im Dashboard (V10-365): Gewinn vor und nach Gebühren und Steuern aus den Kategorien der Berechnungsbrücke."""
from __future__ import annotations

from dataclasses import dataclass

from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)


@dataclass(frozen=True, slots=True)
class ProfitLine:
    amount: RationalAmount | None         # None: unbekannt, nie 0
    complete: bool
    ratio: RationalAmount | None = None   # nur mit positivem Einstand und einem Betrag ungleich 0


@dataclass(frozen=True, slots=True)
class ProfitSummary:
    """gain = Kursgewinn + Realisiert + Dividenden + Zinsen; net = gain − Gebühren − Steuern. Bekannte Teilbeträge werden summiert
    und als unvollständig gekennzeichnet. Quoten: Kursgewinn auf den Einstand der gehaltenen, Realisiert auf den der verkauften
    Stücke, Dividenden und Zinsen auf beide zusammen."""
    capital_gains: ProfitLine
    realized: ProfitLine
    dividends: ProfitLine
    interest: ProfitLine
    gain: ProfitLine
    fees: ProfitLine
    taxes: ProfitLine
    net: ProfitLine


def profit_summary(categories) -> ProfitSummary | None:
    parts = {item.category: item for item in categories or ()}
    if not {"capital_gains", "realized_capital_gains", "earnings", "fees", "taxes"} <= parts.keys():
        return None

    def ratio(amount, basis):
        return amount / basis if amount is not None and amount != ZERO and basis is not None and ZERO < basis else None

    def line(name, basis=None):
        item = parts[name]
        return ProfitLine(item.amount, item.completeness == "complete", ratio(item.amount, basis))

    held, sold, earnings = parts["capital_gains"].basis, parts["realized_capital_gains"].basis, parts["earnings"]
    basis = held + sold if held is not None and sold is not None else None

    def income(interest: bool):
        # Erträge ohne Wertpapier sind Kontozinsen, Erträge mit Wertpapier Dividenden und Ausschüttungen.
        if earnings.amount is None and not earnings.positions:
            return ProfitLine(None, False)
        rows = [item for item in earnings.positions if (item.instrument_id is None) == interest]
        known = [item.amount for item in rows if item.amount is not None]
        amount = sum(known, ZERO) if known or not rows else None
        return ProfitLine(amount, all(item.completeness == "complete" for item in rows), ratio(amount, basis))

    def total(added, deducted=()):
        lines = (*added, *deducted)
        if all(item.amount is None for item in lines):
            return ProfitLine(None, False)
        amount = sum((item.amount for item in added if item.amount is not None), ZERO)
        for item in deducted:
            amount = amount - item.amount if item.amount is not None else amount
        return ProfitLine(amount, all(item.complete and item.amount is not None for item in lines))

    gains = (line("capital_gains", held), line("realized_capital_gains", sold), income(False), income(True))
    fees, taxes = line("fees"), line("taxes")
    return ProfitSummary(*gains, total(gains), fees, taxes, total(gains, (fees, taxes)))
