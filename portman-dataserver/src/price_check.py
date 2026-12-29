"""Vergleicht die Tageskurse der Anbieter miteinander und meldet Auffälligkeiten; gespeicherte Kurse bleiben unverändert.

Maßstab ist Yahoo, weil Portman damit bewertet. Verglichen werden nur Schlusskurse desselben Tages. Notiert ein Anbieter
in anderer Währung, wird über die EZB-Kurse in Euro umgerechnet; verschiedene Börsen schließen zu anderen Zeiten, deshalb
gilt dafür eine weitere Toleranz.
"""
from __future__ import annotations

import statistics
from datetime import date, timedelta
from typing import Any

WINDOW_DAYS = 60
COMMON_DAYS = 3            # so viele gemeinsame Tage braucht ein Vergleich mindestens
TOLERANCE = 0.02           # gleiche Währung
TOLERANCE_FX = 0.04        # andere Währung oder Börse
OUTLIER = 0.08             # einzelner Tag gegenüber dem üblichen Verhältnis der beiden Quellen
JUMP = 0.30                # Tagessprung ohne zweite Quelle
STALE_WEEKDAYS = 4
ENDED_DAYS = 365           # so lange ohne Kurs: nicht mehr gehandelt, keine Störung
SOURCES = ("alpha_vantage", "eodhd", "leeway", "finnhub", "sifting", "tiingo", "twelve_data", "coingecko", "fmp", "marketstack", "quandl", "fonds_nav")
MINOR = {"GBp": ("GBP", 100), "GBX": ("GBP", 100), "ZAc": ("ZAR", 100), "ILA": ("ILS", 100)}


def _weekdays(last: date, today: date) -> int:
    """Vollständig vergangene Werktage nach ``last``; der laufende Tag zählt nicht."""
    return sum((last + timedelta(days=step)).weekday() < 5 for step in range(1, (today - last).days))


def _closes(item: dict[str, Any], start: str) -> dict[str, float]:
    result = {}
    for row in item.get("quotes") or ():
        day, close = str(row.get("date") or "")[:10], row.get("close")
        if day >= start and isinstance(close, (int, float)) and not isinstance(close, bool) and close > 0:
            result[day] = float(close)
    return result


def _rates(ecb: list[dict[str, Any]], start: str) -> dict[str, dict[str, float]]:
    rates: dict[str, dict[str, float]] = {}
    for row in ecb:
        if str(row.get("date") or "") >= start and row.get("rate"):
            rates.setdefault(str(row["currency"]), {})[row["date"]] = float(row["rate"])
    return rates


def _in_euro(closes: dict[str, float], currency: str, rates: dict[str, dict[str, float]]) -> dict[str, float]:
    """Ohne EZB-Kurs desselben Tages entfällt der Tag; es wird nichts fortgeschrieben."""
    code, factor = MINOR.get(currency, (currency, 1))
    if code == "EUR":
        return {day: value / factor for day, value in closes.items()}
    known = rates.get(code, {})
    return {day: value / factor / known[day] for day, value in closes.items() if day in known}


RECENT_DAYS = 7


def check(providers: dict[str, dict[str, Any]], ecb: list[dict[str, Any]], today: date) -> dict[str, Any]:
    start = (today - timedelta(days=WINDOW_DAYS)).isoformat()
    rates = _rates(ecb, start)
    issues: list[dict[str, Any]] = []
    single: list[dict[str, Any]] = []
    compared = 0
    for isin, item in providers.get("yahoo", {}).items():
        name = item.get("name") or isin
        all_days = [str(row["date"])[:10] for row in item.get("quotes") or () if row.get("date") and row.get("close") is not None]
        if not all_days:
            continue
        last = date.fromisoformat(max(all_days))
        if (today - last).days > ENDED_DAYS:
            continue
        base = {"isin": isin, "name": name, "symbol": item.get("symbol")}
        currency = str(item.get("currency") or "")
        own = _closes(item, start)
        sources, newest = [], (last, "yahoo")
        for source in SOURCES:
            other = providers.get(source, {}).get(isin)
            closes = _closes(other, start) if other else {}
            if not closes:
                continue
            newest = max(newest, (date.fromisoformat(max(closes)), source))
            other_currency = str(other.get("currency") or currency)
            same = MINOR.get(other_currency, (other_currency, 1)) == MINOR.get(currency, (currency, 1))
            left, right = (own, closes) if same else (_in_euro(own, currency, rates), _in_euro(closes, other_currency, rates))
            days = sorted(set(left) & set(right))
            if len(days) < COMMON_DAYS:
                continue
            sources.append((source, same, {day: right[day] / left[day] for day in days}, other_currency))
        if missing := _weekdays(last, today):
            if missing >= STALE_WEEKDAYS:
                issues.append({**base, "kind": "veraltet", "day": last.isoformat(),
                               "text": f"Yahoo liefert seit {missing} Werktagen keinen neuen Kurs."
                                       + (f" {newest[1]} hat einen vom {newest[0]:%d.%m.%Y}." if newest[0] > last else "")})
        if sources:
            compared += 1
        else:
            single.append(base)
        outliers: dict[str, list[tuple[str, float]]] = {}
        for source, same, ratios, other_currency in sources:
            recent = [ratios[day] for day in sorted(ratios)[-10:]]
            usual = statistics.median(recent)
            if abs(usual - 1) > (TOLERANCE if same else TOLERANCE_FX):
                issues.append({**base, "kind": "abweichung", "source": source, "day": max(ratios), "percent": round((usual - 1) * 100, 2),
                               "text": f"{source} weicht dauerhaft um {(usual - 1) * 100:+.1f} % ab (Median von {len(recent)} Tagen"
                                       + ("" if same else f", {other_currency} in Euro umgerechnet") + ")."})
            middle = statistics.median(ratios.values())
            for day, ratio in ratios.items():
                if abs(ratio / middle - 1) > OUTLIER:
                    outliers.setdefault(day, []).append((source, ratio / middle - 1))
        for day, found in sorted(outliers.items()):
            voices = sum(day in ratios for _source, _same, ratios, _currency in sources)
            # Weichen alle übrigen Quellen am selben Tag ab, liegt der Fehler eher bei Yahoo.
            suspect = "yahoo" if len(found) == voices and voices > 1 else "unklar" if voices == 1 else ", ".join(source for source, _value in found)
            issues.append({**base, "kind": "ausreisser", "source": ", ".join(source for source, _value in found), "day": day, "suspect": suspect,
                           "percent": round(max((value for _source, value in found), key=abs) * 100, 2),
                           "text": f"Einzelner Tag weicht ab gegenüber {', '.join(source for source, _value in found)}; "
                                   + ("mehrere Quellen sprechen gegen den Yahoo-Kurs." if suspect == "yahoo" else
                                      "ohne dritte Quelle ist offen, welcher Kurs stimmt." if suspect == "unklar" else "andere Quellen bestätigen Yahoo.")})
        if not sources:
            days = sorted(own)
            for before, day in zip(days, days[1:]):
                change = own[day] / own[before] - 1
                if abs(change) > JUMP:
                    issues.append({**base, "kind": "sprung", "day": day, "percent": round(change * 100, 2),
                                   "text": f"Kurssprung von {change * 100:+.0f} % an einem Tag; keine zweite Quelle zum Bestätigen."})
    order = {"abweichung": 0, "ausreisser": 1, "sprung": 2, "veraltet": 3}
    issues.sort(key=lambda row: (order[row["kind"]], -abs(row.get("percent") or 0), row["name"].casefold()))
    single.sort(key=lambda row: row["name"].casefold())
    return {"as_of": today.isoformat(), "window_days": WINDOW_DAYS, "compared": compared, "issues": issues,
            # Hinweis in Portman nur, wenn es den heutigen Wert betrifft: ein einzelner Tag also nur in der letzten Woche.
            "affecting_portman": sum(row["kind"] in {"abweichung", "veraltet"} or (row.get("suspect", "yahoo") in {"yahoo", "unklar"}
                                     and str(row["day"]) >= (today - timedelta(days=RECENT_DAYS)).isoformat()) for row in issues),
            "without_second_source": single}
