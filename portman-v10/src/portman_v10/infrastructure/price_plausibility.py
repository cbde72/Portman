"""Plausibilität abgerufener Kurse gegen die gedruckten Kurse der Bankreports (V10-403).

Die Kurs-API kann eine ISIN dem falschen Papier zuordnen, z. B. einem Zertifikat die Aktie des Emittenten. Ein Kurs, der
weit neben dem nächstgelegenen Reportkurs derselben Währung liegt, wird deshalb nicht gespeichert."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

NEAR_DAYS, NEAR_FACTOR = 5, 2        # praktisch derselbe Tag: z. B. nicht gebuchter Split
FAR_DAYS, FAR_FACTOR = 400, 10       # älterer Report: nur eine andere Größenordnung ist verdächtig


def plausible(price: Decimal, currency: str, day: date, reports, steps=()) -> bool:
    """reports: (Tag, Kurs, Währung); steps: gebuchte Splits (Tag, neue ÷ alte Stücke). Ohne Vergleichskurs gilt True."""
    nearby = [(abs((report_day - day).days), report_day, value) for report_day, value, report_currency in reports
              if report_currency == currency and abs((report_day - day).days) <= FAR_DAYS]
    if not nearby:
        return True
    distance, report_day, reference = min(nearby)
    for step_day, ratio in steps:
        if min(day, report_day) < step_day <= max(day, report_day):
            if ratio is None:
                return True   # Verhältnis unbekannt: kein Vergleich möglich
            reference = reference / ratio if day > report_day else reference * ratio
    factor = NEAR_FACTOR if distance <= NEAR_DAYS else FAR_FACTOR
    return reference / factor <= price <= reference * factor


__all__ = ["plausible"]
