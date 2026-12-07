"""Neue Weboberfläche (ab 1. Dezember 2026, parallel zur bisherigen): reine Anzeigehelfer.

Nur Darstellung von Werten, die der Anwendungskern liefert: deutsche Zahlenschreibweise als Textumformung des exakten
Dezimaltexts (keine Gleitkommazahlen, keine Rundung), Datumstext und Summenzeilen aus ``DepotHoldings.totals``.
Keine eigenen Finanzregeln.
"""
from __future__ import annotations

from datetime import date

MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November",
          "Dezember")
CURRENCY_SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£", "CHF": "CHF"}
TOTAL_LABELS = {"market_value": "Kurswert", "purchase_value": "Kaufwert", "gain_loss": "Wertentwicklung",
                "accrued_interest": "Stückzinsen"}
STEP_SHORT = {"day": "Tag", "week": "Woche", "month": "Monat", "year": "Jahr"}


def german_date(value: date) -> str:
    return f"{value.day}. {MONTHS[value.month - 1]} {value.year}"


def de_number(text: str | None, *, min_decimals: int = 0, signed: bool = False) -> str:
    """Kanonischen Dezimaltext (z. B. „-1234.5“) als „-1.234,50“ schreiben; nur Zeichen umstellen, Ziffern bleiben exakt.

    Ein vorangestelltes „≈ “ (gerundete Anzeige eines Bruchs) bleibt erhalten. Unbekannt bleibt „–“."""
    if text is None or text in ("", "Unbekannt"):
        return "–"
    prefix = ""
    if text.startswith("≈ "):
        prefix, text = "≈ ", text[2:]
    if "/" in text:  # nicht abbrechender Bruch: unverändert, nichts erfinden
        return prefix + text
    sign = ""
    if text.startswith(("-", "+")):
        sign, text = ("−" if text[0] == "-" else ""), text[1:]
    whole, _, fraction = text.partition(".")
    if not whole.isdigit() or (fraction and not fraction.isdigit()):
        return prefix + sign + text
    fraction = fraction.ljust(min_decimals, "0")
    groups = []
    while len(whole) > 3:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    groups.insert(0, whole)
    if signed and not sign and (whole.strip("0") or fraction.strip("0")):
        sign = "+"
    return prefix + sign + ".".join(groups) + ("," + fraction if fraction else "")


def sort_value(text: str | None) -> str:
    """Sortierwert für die Spaltensortierung im Browser: kanonischer Dezimaltext (bei „≈“ der gerundete Anzeigewert);
    unbekannt oder Bruch = leer (steht beim Sortieren am Ende). Nur Anzeigereihenfolge, keine Rechnung."""
    if text is None:
        return ""
    text = text.removeprefix("≈ ")
    whole, _, fraction = text.lstrip("+-").partition(".")
    return text if whole.isdigit() and (not fraction or fraction.isdigit()) else ""


def money(view: dict | None, *, signed: bool = False) -> dict | None:
    """Betragsansicht des Servers (text/currency/tone/title) in deutscher Schreibweise mit Währungszeichen."""
    if not view:
        return None
    currency = view.get("currency") or ""
    return {"text": de_number(view["text"], min_decimals=2, signed=signed), "sort": sort_value(view["text"]),
            "currency": CURRENCY_SYMBOLS.get(currency, currency), "tone": view.get("tone") or "",
            "title": view.get("title")}


def percent_view(ratio) -> dict | None:
    """Exakter Bruch des Kerns (0,29 = 29 %) als „+29,00 %“; nur Darstellung, auf zwei Stellen gerundet."""
    if ratio is None:
        return None
    text = (ratio * type(ratio)(100)).display(2)
    zero = not text.lstrip("-").replace("0", "").replace(".", "")
    tone = "" if zero else ("negative" if text.startswith("-") else "positive")
    return {"text": de_number(text, min_decimals=2, signed=True), "currency": "%", "tone": tone, "title": None,
            "sort": text}


def totals_view(totals, money_view, returns=()) -> tuple[dict, ...]:
    """Summen je Kennzahl und Währung, wie sie der Kern in ``DepotHoldings.totals`` liefert.

    Stückzinsen zeigt die neue Oberfläche nicht (Nutzerentscheidung 2. Dezember 2026); nicht ausgewiesene Summen
    entfallen, Lücken bleiben als Anzahl sichtbar."""
    rows = []
    for total in totals:
        if total.completeness == "not_reported" or total.metric == "accrued_interest":
            continue
        signed = total.metric == "gain_loss"
        percent = None
        if total.metric == "gain_loss" and total.currency:
            # Wertentwicklung in % aus dem Kern (DepotHoldings.returns); unbekannt bleibt leer.
            percent = next((percent_view(item.ratio) for item in returns if item.currency == total.currency), None)
        rows.append({
            "percent": percent,
            "metric": total.metric, "label": TOTAL_LABELS.get(total.metric, total.metric),
            "amount": money(money_view(total.amount, total.currency, signed=signed), signed=signed),
            "currency_known": total.currency is not None,
            "completeness": total.completeness, "holding_count": total.holding_count,
            "unavailable_count": total.unavailable_count,
        })
    return tuple(rows)


# Seitenleiste der neuen Oberfläche (Anwendungsrahmen, 4. Dezember 2026): gleiche Gliederung wie die bisherige
# Oberfläche. ``True`` = Seite gibt es in der neuen Oberfläche; sonst führt der Eintrag in die bisherige („↗“).
# Die bisherige Seite „Bestände“ fehlt, weil „Depotbestand“ sie hier ersetzt (erreichbar über „Bisherige Oberfläche“).
NEU_NAV = (
    ("Vermögen", (("overview_page", "Übersicht", "grid", False), ("neu_institutions_page", "Banken", "briefcase", True),
                  ("neu_depot_holdings_page", "Depotbestand", "layers", True),
                  ("depots_page", "Depots", "briefcase", False), ("income_page", "Erträge", "wallet", False),
                  ("performance_page", "Performance", "chart", False), ("payments_page", "Zahlungen", "wallet", False),
                  ("realized_gains_page", "Realisierte Gewinne", "chart", False))),
    ("Buchungen", (("transactions_page", "Buchungen", "rows", False), ("transfers_page", "Überträge", "rows", False),
                   ("unknown_quantities_page", "Offene Stückzahlen", "rows", False),
                   ("categories_page", "Kategorien", "list", False))),
    ("Import", (("index", "Import", "upload", False), ("imports_page", "Importe", "list", False),
                ("assignments_page", "Belege", "doc", False))),
    ("Steuern", (("tax_page", "Steuern", "doc", False),)),
    ("Stammdaten", (("accounts_page", "Konten & Depots", "wallet", False), ("instruments_page", "Wertpapiere", "tag", False))),
    ("Hilfe", (("docs_page", "Doku", "help", False),)),
)


def quantity_text(text: str | None) -> str:
    """Stückzahl des Kerns (exakter Dezimaltext) in deutscher Schreibweise; unbekannt bleibt „unbekannt“."""
    return "unbekannt" if text in (None, "", "Unbekannt") else de_number(text)
