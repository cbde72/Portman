"""Neue Weboberfläche (ab 1. Dezember 2026, parallel zur bisherigen): reine Anzeigehelfer.

Nur Darstellung von Werten, die der Anwendungskern liefert: deutsche Zahlenschreibweise als Textumformung des exakten
Dezimaltexts (keine Gleitkommazahlen, keine Rundung), Datumstext und Summenzeilen aus ``DepotHoldings.totals``.
Keine eigenen Finanzregeln.
"""
from __future__ import annotations

from datetime import date
from fractions import Fraction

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


# Portfolioanalyse (8. Dezember 2026): Ringdiagramm mit höchstens 8 Farben in fester Reihenfolge, der Rest als
# „Sonstige“ (grau). Nur Geometrie der Anzeige; die Anteile sind exakte Kernwerte.
DONUT_SLOTS = 8


def donut_segments(ratios, *, size: int = 240, width: int = 46) -> tuple[dict, ...]:
    """SVG-Pfade je Anteil (Bruchteile von 1) im Uhrzeigersinn ab 12 Uhr; ein Anteil von 100 % als voller Ring."""
    from math import cos, pi, sin

    center, outer = size / 2, size / 2 - 2
    inner = outer - width
    shares = [_ratio_float(ratio) for ratio in ratios]
    result, start, placed = [], 0.0, []
    for share in shares:
        end = start + share
        if share <= 0:
            result.append(None)
            continue
        if share >= 0.99999:
            path = (f"M {center} {center - outer} A {outer} {outer} 0 1 1 {center} {center + outer} "
                    f"A {outer} {outer} 0 1 1 {center} {center - outer} Z "
                    f"M {center} {center - inner} A {inner} {inner} 0 1 0 {center} {center + inner} "
                    f"A {inner} {inner} 0 1 0 {center} {center - inner} Z")
        else:
            a0, a1 = 2 * pi * start - pi / 2, 2 * pi * end - pi / 2
            large = 1 if share > 0.5 else 0

            def point(radius, angle):
                return f"{center + radius * cos(angle):.2f} {center + radius * sin(angle):.2f}"
            path = (f"M {point(outer, a0)} A {outer} {outer} 0 {large} 1 {point(outer, a1)} "
                    f"L {point(inner, a1)} A {inner} {inner} 0 {large} 0 {point(inner, a0)} Z")
        # Beschriftung am äußeren Rand nur für Anteile ab 3 % (ausgewählte Direktbeschriftung, Rest im Tooltip).
        # Überdeckt sie eine frühere Beschriftung (Abstand < Breite des Schilds), entfällt sie.
        middle = 2 * pi * (start + share / 2) - pi / 2
        x, y = center + outer * cos(middle), center + outer * sin(middle)
        label = None
        if 0.03 <= share < 0.99999 and all(abs(x - px) >= 46 or abs(y - py) >= 18 for px, py in placed):
            placed.append((x, y))
            label = {"x": f"{x:.1f}", "y": f"{y:.1f}"}
        result.append({"path": path, "label_at": label})
        start = end
    return tuple(result)


MONTH_SHORT = ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez")
# Farbstufe je Betrag der Rendite in Prozent (grün positiv, rot negativ, grau nahe 0); Text trägt immer das Vorzeichen.
RETURN_LEVELS = (0.5, 2.0, 5.0, 10.0)


DAY_CHANGE_LEVELS = (0.1, 0.5, 1.0, 2.0)


def _ratio_float(ratio) -> float:
    """Exakter Bruch als Gleitkommazahl nur für Farbe/Balken; Zähler und Nenner können jede float-Grenze sprengen
    (OverflowError auf /neu/analyse, 19.12.2026) – Fraction dividiert erst exakt und rundet dann."""
    return float(Fraction(ratio.numerator, ratio.denominator))


def return_level(ratio, bounds=RETURN_LEVELS) -> int:
    """Stufe −4…4 einer Rendite (Bruchteil von 1) für die Farbe; 0 = nahe null oder unbekannt."""
    if ratio is None:
        return 0
    percent = _ratio_float(ratio) * 100
    level = sum(1 for bound in bounds if abs(percent) >= bound)
    return level if percent > 0 else -level


def return_cell(period) -> dict:
    """Anzeige einer Periodenrendite: Text mit Vorzeichen, Farbstufe, Kennzeichen Teilbestand/unbekannt/leer."""
    if period is None or period.status == "empty":
        return {"text": "", "level": 0, "status": "empty", "title": "Kein Bestand"}
    if period.ratio is None:
        title = "Nicht berechenbar: zu wenige Wertpapiere am Monatsanfang und -ende mit aktuellem Kurs bewertet"
        if period.holding_count:
            title += f" ({period.covered} von {period.holding_count})"
        return {"text": "–", "level": 0, "status": "unknown", "title": title}
    shown = (period.ratio * type(period.ratio)(100)).display(2)
    if not shown.strip("-0."):
        shown = shown.lstrip("-")  # −0,00 % als 0,00 %
    text = de_number(shown, min_decimals=2, signed=True) + " %"
    title = ""
    if period.status == "partial":
        title = f"Teilbestand: {period.covered} von {period.holding_count} Wertpapieren bewertet"
        if period.coverage is not None:
            title += f", rund {(period.coverage * type(period.coverage)(100)).display(0)} % des Kapitals"
        title += " (übrige ohne aktuellen Kurs)"
    return {"text": text, "level": return_level(period.ratio), "status": period.status, "title": title}


def return_bars(periods, labels, *, width: int = 1000, height: int = 220) -> dict:
    """Balken je Periode um die Nulllinie (SVG-Koordinaten), Achsenmarken in Prozent und höchstens 12 Beschriftungen."""
    from math import ceil, floor

    values = [_ratio_float(p.ratio) * 100 if p.ratio is not None else None for p in periods]
    known = [value for value in values if value is not None]
    if not periods or not known:
        return {"bars": (), "ticks": (), "labels": (), "width": width, "height": height}
    top, bottom = max(0.0, max(known)), min(0.0, min(known))
    span = top - bottom or 1.0
    raw_step = span / 4
    magnitude = 10 ** floor(__import__("math").log10(raw_step))
    step = next(factor * magnitude for factor in (1, 2, 2.5, 5, 10) if factor * magnitude >= raw_step)
    top, bottom = ceil(top / step) * step, floor(bottom / step) * step
    span = top - bottom or step
    plot_top, plot_bottom = 10.0, height - 24.0

    def y(value):
        return plot_top + (top - value) / span * (plot_bottom - plot_top)

    slot = width / len(periods)
    bar = max(2.0, slot * 0.6)
    zero = y(0)
    bars = []
    for index, (period, value) in enumerate(zip(periods, values)):
        x = index * slot + (slot - bar) / 2
        cell = return_cell(period)
        if value is None:
            bars.append({"x": f"{x:.1f}", "y": f"{zero - 1:.1f}", "w": f"{bar:.1f}", "h": "2", "level": 0,
                         "status": cell["status"], "tip": f"{labels[index]}: {cell['text'] or 'kein Bestand'}"})
            continue
        y0, y1 = sorted((zero, y(value)))
        bars.append({"x": f"{x:.1f}", "y": f"{y0:.1f}", "w": f"{bar:.1f}", "h": f"{max(1.0, y1 - y0):.1f}",
                     "level": 1 if value >= 0 else -1, "status": cell["status"],
                     "tip": f"{labels[index]}: {cell['text']}" + (f" ({cell['title']})" if cell["title"] else "")})
    ticks = []
    value = bottom
    while value <= top + step / 2:
        ticks.append({"y": f"{y(value):.1f}", "text": de_number(f"{value:g}") + " %", "zero": abs(value) < step / 1000})
        value += step
    every = max(1, ceil(len(periods) / 12))
    shown = tuple({"x": f"{index * slot + slot / 2:.1f}", "text": labels[index]}
                  for index in range(len(periods)) if index % every == 0)
    return {"bars": tuple(bars), "ticks": tuple(ticks), "labels": shown, "width": width, "height": height,
            "zero": f"{zero:.1f}"}


def treemap(items, x: float, y: float, width: float, height: float) -> list[tuple[object, float, float, float, float]]:
    """Squarified Treemap: (Element, x, y, Breite, Höhe) je Element mit positivem Gewicht ``item[0]`` (absteigend sortiert)."""
    items = [item for item in items if item[0] > 0]
    total = sum(item[0] for item in items)
    if not items or total <= 0 or width <= 0 or height <= 0:
        return []
    scale = width * height / total
    areas = [(item[0] * scale, item) for item in sorted(items, key=lambda entry: entry[0], reverse=True)]
    result = []

    def worst(row, side):
        summed = sum(area for area, _ in row)
        return max(max(side * side * area / (summed * summed), (summed * summed) / (side * side * area)) for area, _ in row)

    while areas:
        side = min(width, height)
        row = [areas.pop(0)]
        while areas and worst(row + [areas[0]], side) <= worst(row, side):
            row.append(areas.pop(0))
        summed = sum(area for area, _ in row)
        if width >= height:
            column = summed / height
            offset = y
            for area, item in row:
                part = area / column
                result.append((item, x, offset, column, part))
                offset += part
            x, width = x + column, width - column
        else:
            band = summed / width
            offset = x
            for area, item in row:
                part = area / band
                result.append((item, offset, y, part, band))
                offset += part
            y, height = y + band, height - band
    return result


def totals_view(totals, money_view, returns=(), calculated=None, report_fallback=None) -> tuple[dict, ...]:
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
            # Anzahl berechneter Werte in der Summe (Nutzerentscheidung 8. Dezember 2026), nur bei bekannter Summe.
            "calculated_count": (calculated or {}).get((total.metric, total.currency), 0) if total.amount is not None else 0,
            "report_fallback_count": ((report_fallback or {}).get(total.currency, 0)
                                      if total.metric in {"purchase_value", "gain_loss"} else 0),
        })
    return tuple(rows)


# Seitenleiste der neuen Oberfläche (Anwendungsrahmen, 4. Dezember 2026). Seit 14. Dezember 2026 getrennt
# (Nutzerauftrag): nur Seiten der neuen Oberfläche; die bisherige ist über den Knopf „Zur bisherigen Oberfläche“
# (neuer Tab) erreichbar, auch für Seiten, die es hier noch nicht gibt.
BACKGROUND_OUTCOME = {"ok": "ok", "fehler": "Fehler", "nicht_eingerichtet": "nicht eingerichtet", "uebersprungen": "übersprungen"}
BACKGROUND_TASK = {"kurse": "Kurse", "ordner": "Belegordner", "online": "Online-Abgleich", "rechnen": "Ansichten vorberechnen", "historie": "Historische Ansichten"}
BACKGROUND_JOB_STATE = {"queued": "wartet", "running": "liest ein", "needs_review": "zu prüfen", "completed": "übernommen",
                        "cancelled": "verworfen", "failed": "fehlgeschlagen", None: "unbekannt"}

NEU_NAV = (
    ("Vermögen", (("neu_dashboard_page", "Dashboard", "pie"), ("neu_institutions_page", "Banken", "briefcase"),
                  ("neu_everyday_page", "Überblick", "calendar"), ("neu_household_page", "Haushaltsbuch", "wallet"),
                  ("neu_depot_holdings_page", "Depotbestand", "layers"),
                  ("neu_analysis_page", "Portfolioanalyse", "pie"),
                  ("neu_dividends_page", "Dividenden", "grid"),
                  ("neu_market_optimization", "Optimierung", "pie"))),
    ("Import", (("neu_import_page", "Import", "upload"),
                ("neu_background_page", "Hintergrund", "list"),
                ("neu_server_sync_page", "Zum Server", "upload"),)),
)


def quantity_text(text: str | None) -> str:
    """Stückzahl des Kerns (exakter Dezimaltext) in deutscher Schreibweise; unbekannt bleibt „unbekannt“."""
    return "unbekannt" if text in (None, "", "Unbekannt") else de_number(text)


# Reiter Kapital (9. Dezember 2026): Linien-/Flächendiagramm und Kapitalfluss-Balken in Euro; nur Geometrie und
# Achsen der Anzeige, die Werte sind Kernwerte (exakte Brüche, hier für die Zeichnung in float umgerechnet).
def _nice_axis(low: float, high: float, count: int = 4) -> tuple[float, float, float]:
    from math import ceil, floor, log10
    span = (high - low) or abs(high) or 1.0
    raw = span / count
    magnitude = 10 ** floor(log10(raw))
    step = next(factor * magnitude for factor in (1, 2, 2.5, 5, 10) if factor * magnitude >= raw)
    return floor(low / step) * step, ceil(high / step) * step, step


def _f(value) -> float:
    """Exakter Kernwert (RationalAmount) oder float als float für die SVG-Geometrie (nur Zeichnung)."""
    return value.numerator / value.denominator if hasattr(value, "numerator") else value


def _nonzero(value) -> bool:
    return value is not None and _f(value) != 0


def _euro_tick(value: float) -> str:
    return de_number(f"{value:.0f}") + " €"


def capital_chart(points, *, width: int = 1000, height: int = 260) -> dict:
    """points: (Beschriftung, Depotwert|None, investiert|None) je Monat. Depotwert als Linie, investiertes Kapital als
    Fläche, beide auf einer Euro-Achse; unbekannte Werte unterbrechen die Linie (nie 0)."""
    from math import ceil

    known = [_f(v) for _label, value, invested in points for v in (value, invested) if v is not None]
    if not points or not known:
        return {"value_path": "", "invested_path": "", "area_path": "", "ticks": (), "labels": (), "hits": (),
                "width": width, "height": height}
    bottom, top, step = _nice_axis(min(0.0, min(known)), max(known))
    plot_top, plot_bottom = 10.0, height - 24.0
    slot = width / max(1, len(points) - 1)

    def x(index):
        return index * slot if len(points) > 1 else width / 2

    def y(value):
        return plot_top + (top - value) / ((top - bottom) or step) * (plot_bottom - plot_top)

    def path(series):
        parts, pen = [], False
        for index, value in enumerate(series):
            if value is None:
                pen = False
                continue
            parts.append(f"{'L' if pen else 'M'}{x(index):.1f},{y(_f(value)):.1f}")
            pen = True
        return " ".join(parts)

    values = [value for _label, value, _invested in points]
    invested = [item for _label, _value, item in points]
    area_parts, run = [], []
    for index, value in enumerate(invested + [None]):
        if value is not None:
            run.append((x(index), y(_f(value))))
            continue
        if run:
            area_parts.append(f"M{run[0][0]:.1f},{y(0):.1f} " + " ".join(f"L{px:.1f},{py:.1f}" for px, py in run)
                              + f" L{run[-1][0]:.1f},{y(0):.1f} Z")
            run = []
    ticks, tick = [], bottom
    while tick <= top + step / 2:
        ticks.append({"y": f"{y(tick):.1f}", "text": _euro_tick(tick), "zero": abs(tick) < step / 1000})
        tick += step
    years = [index for index, (label, _v, _i) in enumerate(points) if label.startswith("Jan ")]
    every = max(1, ceil(len(years) / 10))
    labels = tuple({"x": f"{x(index):.1f}", "text": "20" + points[index][0][-2:]} for n, index in enumerate(years)
                   if n % every == 0)
    if points[0][0][:2].isdigit():
        indices = sorted({round(index * (len(points) - 1) / 5) for index in range(6)})
        labels = tuple({"x": f"{x(index):.1f}", "text": points[index][0]} for index in indices)
    half = slot / 2
    hits = tuple({"x": f"{max(0.0, x(index) - half):.1f}", "w": f"{slot:.1f}", "label": label, "value": value,
                  "invested": item} for index, (label, value, item) in enumerate(points))
    return {"value_path": path(values), "invested_path": path(invested), "area_path": " ".join(area_parts),
            "ticks": tuple(ticks), "labels": labels, "hits": hits, "width": width, "height": height,
            "last_value_y": next((f"{y(_f(v)):.1f}" for v in reversed(values) if v is not None), None),
            "last_invested_y": next((f"{y(_f(v)):.1f}" for v in reversed(invested) if v is not None), None)}


def flow_bars(periods, *, width: int = 1000, height: int = 220) -> dict:
    """periods: (Beschriftung, Zufluss|None, Abfluss|None, Tooltip). Zufluss nach oben, Abfluss nach unten, Saldo als
    Marke; Periode mit unbekanntem Anteil gekennzeichnet (is-partial)."""
    from math import ceil

    known = [value for _label, inflow, outflow, _tip in periods
             for value in (_f(inflow) if inflow is not None else None, -_f(outflow) if outflow is not None else None)
             if value is not None]
    if not periods or not known:
        return {"bars": (), "ticks": (), "labels": (), "width": width, "height": height}
    bottom, top, step = _nice_axis(min(0.0, min(known)), max(0.0, max(known)))
    plot_top, plot_bottom = 10.0, height - 24.0

    def y(value):
        return plot_top + (top - value) / ((top - bottom) or step) * (plot_bottom - plot_top)

    slot = width / len(periods)
    bar = max(2.0, slot * 0.6)
    zero = y(0)
    bars = []
    for index, (label, inflow, outflow, tip) in enumerate(periods):
        left = index * slot + (slot - bar) / 2
        entry = {"x": f"{left:.1f}", "w": f"{bar:.1f}", "tip": f"{label}: {tip}", "partial": inflow is None or outflow is None}
        if _nonzero(inflow):
            top_y = y(_f(inflow))
            entry["in"] = {"y": f"{top_y:.1f}", "h": f"{max(1.0, zero - top_y):.1f}"}
        if _nonzero(outflow):
            bottom_y = y(-_f(outflow))
            entry["out"] = {"y": f"{zero:.1f}", "h": f"{max(1.0, bottom_y - zero):.1f}"}
        if inflow is not None and outflow is not None and (_nonzero(inflow) or _nonzero(outflow)):
            entry["net"] = {"y": f"{y(_f(inflow - outflow)):.1f}", "x1": f"{left - 1:.1f}", "x2": f"{left + bar + 1:.1f}"}
        bars.append(entry)
    ticks, tick = [], bottom
    while tick <= top + step / 2:
        ticks.append({"y": f"{y(tick):.1f}", "text": _euro_tick(tick), "zero": abs(tick) < step / 1000})
        tick += step
    every = max(1, ceil(len(periods) / 12))
    labels = tuple({"x": f"{index * slot + slot / 2:.1f}", "text": periods[index][0]}
                   for index in range(len(periods)) if index % every == 0)
    return {"bars": tuple(bars), "ticks": tuple(ticks), "labels": labels, "width": width, "height": height,
            "zero": f"{zero:.1f}"}


def amount_bars(periods, *, width: int = 1000, height: int = 200) -> dict:
    """Reiter Steuern (9. Dezember 2026): periods = (Beschriftung, Betrag|None, Tooltip, unvollständig). Positiv nach oben
    (Steuer einbehalten), negativ nach unten (Erstattung); None = nichts belegt, kein Balken. Nur Geometrie."""
    known = [_f(value) for _label, value, _tip, _partial in periods if value is not None]
    if not periods or not known or not any(known):
        return {"bars": (), "ticks": (), "labels": (), "width": width, "height": height}
    bottom, top, step = _nice_axis(min(0.0, min(known)), max(0.0, max(known)))
    plot_top, plot_bottom = 10.0, height - 24.0

    def y(value):
        return plot_top + (top - value) / ((top - bottom) or step) * (plot_bottom - plot_top)

    slot = width / len(periods)
    bar = max(2.0, slot * 0.55)
    zero = y(0)
    bars = []
    for index, (label, value, tip, partial) in enumerate(periods):
        left = index * slot + (slot - bar) / 2
        if value is None or not _nonzero(value):
            continue
        end = y(_f(value))
        bars.append({"x": f"{left:.1f}", "w": f"{bar:.1f}", "y": f"{min(end, zero):.1f}",
                     "h": f"{max(1.0, abs(zero - end)):.1f}", "negative": _f(value) < 0, "partial": partial,
                     "tip": f"{label}: {tip}"})
    ticks, tick = [], bottom
    while tick <= top + step / 2:
        ticks.append({"y": f"{y(tick):.1f}", "text": _euro_tick(tick), "zero": abs(tick) < step / 1000})
        tick += step
    labels = tuple({"x": f"{index * slot + slot / 2:.1f}", "text": periods[index][0]} for index in range(len(periods)))
    return {"bars": tuple(bars), "ticks": tuple(ticks), "labels": labels, "width": width, "height": height}


def percent_lines(points, series, *, width: int = 1000, height: int = 260) -> dict:
    """Performance mit Vergleich (V10-356): Hauptreihe und Vergleichsreihen als Linien auf einer Prozentachse.
    points wie ``percent_area``; series: (Platz 1–4, Name, Brüche|None je Punkt). Nur Zeichnung, Werte aus dem Kern."""
    base = percent_area(points, width=width, height=height)
    if not base["line"]:
        return base
    rows = [(0, "Portfolio", [ratio for _label, ratio in points]), *series]
    percents = [(slot, name, [None if ratio is None else _f(ratio) * 100 for ratio in values]) for slot, name, values in rows]
    known = [value for _slot, _name, values in percents for value in values if value is not None]
    bottom, top, step = _nice_axis(min(0.0, min(known)), max(0.0, max(known)))
    if bottom < 0 and min(known) > -step / 10:
        bottom = 0.0  # kaum sichtbare Werte unter null brauchen keinen eigenen Achsenabschnitt
    plot_top, plot_bottom = 10.0, height - 24.0
    slot_width = width / (len(points) - 1)

    def y(value):
        return plot_top + (top - value) / ((top - bottom) or step) * (plot_bottom - plot_top)

    def text(value):
        return "–" if value is None else de_number(f"{value:.2f}", min_decimals=2, signed=True) + " %"

    lines, tags = [], []
    for slot, name, values in percents:
        path, pen_down, last = [], False, None
        for index, value in enumerate(values):
            if value is None:
                pen_down = False
                continue
            path.append(f"{'L' if pen_down else 'M'}{index * slot_width:.1f},{y(value):.1f}")
            pen_down, last = True, value
        lines.append({"slot": slot, "name": name, "path": " ".join(path)})
        if last is not None:
            tags.append({"slot": slot, "at": y(last), "text": text(last)})
    # Endwerte rechts: Mindestabstand 17, damit sich die Schilder nicht überdecken.
    tags.sort(key=lambda tag: tag["at"])
    for previous, tag in zip(tags, tags[1:]):
        tag["at"] = max(tag["at"], previous["at"] + 17)
    limit = plot_bottom
    for tag in reversed(tags):
        tag["at"] = min(tag["at"], limit)
        limit = tag["at"] - 17
    ticks, tick = [], bottom
    while tick <= top + step / 2:
        at = y(tick)
        ticks.append({"y": f"{at:.1f}", "text": de_number(f"{tick:g}") + " %", "zero": abs(tick) < step / 1000,
                      "covered": any(abs(at - tag["at"]) < 14 for tag in tags)})
        tick += step
    hits = tuple({**hit, "text": " · ".join(f"{name} {text(values[index])}" for _slot, name, values in percents)}
                 for index, hit in enumerate(base["hits"]))
    return {**base, "lines": tuple(lines), "tags": tuple({**tag, "y": f"{tag['at']:.1f}"} for tag in tags),
            "ticks": tuple(ticks), "hits": hits}


def percent_area(points, *, width: int = 1000, height: int = 260) -> dict:
    """Dashboard Performance (9. Dezember 2026): kumulierte Rendite je Monatsende als Fläche zur Nulllinie.
    points: (Beschriftung, Bruch|None); 0,1 = 10 %. Nur Zeichnung, Werte aus dem Kern."""
    from math import ceil

    values = [None if ratio is None else _f(ratio) * 100 for _label, ratio in points]
    known = [value for value in values if value is not None]
    if len(points) < 2 or not known:
        return {"line": "", "area": "", "ticks": (), "labels": (), "hits": (), "width": width, "height": height}
    bottom, top, step = _nice_axis(min(0.0, min(known)), max(0.0, max(known)))
    plot_top, plot_bottom = 10.0, height - 24.0
    slot = width / (len(points) - 1)

    def y(value):
        return plot_top + (top - value) / ((top - bottom) or step) * (plot_bottom - plot_top)

    coords = [(index * slot, y(value)) for index, value in enumerate(values) if value is not None]
    line = " ".join(f"{'M' if index == 0 else 'L'}{x:.1f},{yy:.1f}" for index, (x, yy) in enumerate(coords))
    zero = y(0)
    area = (f"M{coords[0][0]:.1f},{zero:.1f} " + " ".join(f"L{x:.1f},{yy:.1f}" for x, yy in coords)
            + f" L{coords[-1][0]:.1f},{zero:.1f} Z")
    ticks, tick = [], bottom
    while tick <= top + step / 2:
        ticks.append({"y": f"{y(tick):.1f}", "text": de_number(f"{tick:g}") + " %", "zero": abs(tick) < step / 1000})
        tick += step
    years = [index for index, (label, _ratio) in enumerate(points) if label.startswith("Jan ")]
    every = max(1, ceil(len(years) / 10))
    labels = tuple({"x": f"{index * slot:.1f}", "text": "20" + points[index][0][-2:]}
                   for n, index in enumerate(years) if n % every == 0)
    if points[0][0][:2].isdigit():
        indices = sorted({round(index * (len(points) - 1) / 5) for index in range(6)})
        labels = tuple({"x": f"{index * slot:.1f}", "text": points[index][0]} for index in indices)
    hits = tuple({"x": f"{max(0.0, index * slot - slot / 2):.1f}", "w": f"{slot:.1f}", "label": label,
                  "text": "–" if value is None else de_number(f"{value:.2f}", min_decimals=2, signed=True) + " %"}
                 for index, ((label, _ratio), value) in enumerate(zip(points, values)))
    last = values[-1]
    return {"line": line, "area": area, "ticks": tuple(ticks), "labels": labels, "hits": hits, "width": width,
            "height": height, "zero": f"{zero:.1f}", "negative": last is not None and last < 0}


def optimization_charts(result):
    """Nur Geometrie und Beschriftung bereits berechneter Modellwerte."""
    from math import isfinite
    from portman_v10.web.optimization_details import extended_charts

    def number(value):
        try:
            parsed = float(value)
            return parsed if isfinite(parsed) and parsed >= 0 else None
        except (ValueError, TypeError):
            return None

    def bar(value, scale=100):
        parsed = number(value)
        return {"width": f"{min(100, parsed / scale * 100):.3f}" if parsed is not None else None,
                "label": de_number(str(value), min_decimals=2) + " %" if parsed is not None else "unbekannt"}

    rows = (result.get("comparison") or {}).get("rows")
    if rows is None:
        rows = [{"isin": row["isin"], "name": row["isin"], "target_percent": row["percent"], "current_percent": None}
                for row in result.get("weights", [])]
    weights = [{"name": row.get("name") or row["isin"], "isin": row["isin"],
                "current": bar(row.get("current_percent")), "target": bar(row.get("target_percent")),
                "delta": de_number(row["delta_pp"], signed=True) + " Prozentpunkte" if row.get("delta_pp") is not None else None}
               for row in rows]
    risks = [("Ist-Auswahl", result.get("current_volatility_percent"), "current"),
             ("Optimierte Auswahl", result.get("volatility_percent"), "target"),
             ("Gleichgewichtete Auswahl", result.get("equal_weight_volatility_percent"), "equal")]
    scale = max([number(value) or 0 for _, value, _ in risks] + [1])
    frontier = None
    metrics = result.get("frontier_metrics", result.get("metrics", []))
    windows = None
    models = result.get("window_models", [])
    window_rows = [row for row in metrics if len(row.get("window_risks", [])) == 3]
    if models and window_rows:
        window_scale = max([value for row in window_rows for value in row["window_risks"]] + [.01])
        colors = ("var(--accent)", "var(--warn)", "var(--text-3)")
        windows = {"scale": de_number(f"{window_scale:.2f}"),
                   "periods": [{"label": f"Fenster {i+1}", "first": model["first"], "last": model["last"],
                                "observations": model["observations"], "color": colors[i]} for i, model in enumerate(models)],
                   "rows": [{"label": row["label"], "cells": [{"label": f"Fenster {i+1}", "value": de_number(f"{value:.2f}"),
                              "width": f"{value/window_scale*100:.3f}", "color": colors[i]} for i, value in enumerate(row["window_risks"])]} for row in window_rows]}
    turnover = None
    turnover_rows = [row for row in metrics if row.get("turnover") is not None]
    if turnover_rows:
        limit = float(result.get("parameters", {}).get("turnover_limit", .1))*100
        turnover = {"limit": de_number(f"{limit:.2f}"), "marker": f"{limit:.3f}",
                    "rows": [{"label": row["label"], "value": de_number(f"{row['turnover']:.2f}"),
                              "width": f"{min(100,max(0,row['turnover'])):.3f}"} for row in turnover_rows]}
    curve = result.get("frontier", [])
    if metrics and curve:
        all_points = metrics + curve
        xmax = max([float(row["risk"]) for row in all_points] + [1]) * 1.1
        low = min([float(row["return"]) for row in all_points] + [0])
        high = max([float(row["return"]) for row in all_points] + [1])
        span = high - low or 1
        low, high = low-span*.1, high+span*.1
        def x(value):
            return f"{60+float(value)/xmax*560:.2f}"
        def y(value):
            return f"{270-(float(value)-low)/(high-low)*250:.2f}"
        colors = {"Optimierte Auswahl": "var(--accent)", "Ist-Auswahl": "var(--text-3)", "Gleichgewichtung": "var(--warn)"}
        frontier = {"line": " ".join(x(row["risk"])+","+y(row["return"]) for row in curve),
                    "points": [{"x": x(row["risk"]), "y": y(row["return"]), "label": row["label"],
                                "risk": de_number(row["risk_percent"]), "return_text": de_number(row["return_percent"]),
                                "color": colors.get(row["label"], "var(--accent)")} for row in metrics],
                    "xticks": [{"position": x(xmax*i/4), "label": de_number(f"{xmax*i/4:.1f}")} for i in range(5)],
                    "yticks": [{"position": y(low+(high-low)*i/4), "label": de_number(f"{low+(high-low)*i/4:.1f}")} for i in range(5)]}
    method_weights = [{"method": entry["method"], "cells": [{"isin": row["isin"], "percent": de_number(row["percent"]),
                      "opacity": f"{.08 + min(100, max(0, float(row['percent'])))/100*.8:.3f}"} for row in entry["weights"]]}
                      for entry in result.get("method_comparison", [])]
    def signed_chart(key, title, explanation, unit="%"):
        entries = [(row["label"], float(row[key])) for row in metrics if row.get(key) is not None]
        if not entries:
            return None
        low = min([value for _, value in entries] + [0.])
        high = max([value for _, value in entries] + [0.])
        span = high - low or 1
        zero = -low / span * 400
        return {"key": key, "title": title, "explanation": explanation, "unit": unit,
                "low": de_number(f"{low:.2f}"), "high": de_number(f"{high:.2f}"), "zero": f"{zero:.2f}",
                "rows": [{"label": label, "value": de_number(f"{value:.2f}"),
                          "x": f"{min(zero, (value-low)/span*400):.2f}",
                          "width": f"{abs(value)/span*400:.2f}"} for label, value in entries]}

    losses = []
    for key, title, explanation in (
        ("downside", "Abwärtsschwankung · % p. a.", "Berücksichtigt nur negative Tagesrenditen gegenüber null. Die Semideviation ist mit 252 Kurstagen annualisiert. Ein kürzerer Balken bedeutet geringere historische Abwärtsschwankung."),
        ("cvar", "CVaR · Tagesverlust in %", "Durchschnittlicher Verlust im schlechtesten Anteil der Tagesrenditen beim gewählten Konfidenzniveau. Kleinere Werte bedeuten geringere historische Tagesverluste. Negative Werte bedeuten, dass selbst dieser Anteil im Mittel Gewinne enthielt."),
        ("cdar", "CDaR · additive Rückgänge in %", "Durchschnitt der größten historischen Rückgänge vom bisherigen Höchststand der aufsummierten Tagesrenditen beim gewählten Konfidenzniveau. Kleinere Werte bedeuten geringere Rückgänge. Ohne Zinseszins; kein maximaler Depotverlust und keine jährliche Kennzahl."),
        ("max_drawdown", "Größter additiver Rückgang · %", "Größter Rückgang vom bisherigen Höchststand der aufsummierten Tagesrenditen im gewählten Zeitraum. Ein kürzerer Balken bedeutet einen kleineren historischen Extremrückgang. Ohne Zinseszins und ohne Annualisierung; kein geometrischer maximaler Depotverlust."),
        ("mad", "MAD · mittlere Tagesabweichung in %", "Mittlerer absoluter Abstand der täglichen Portfoliorendite von ihrem historischen Mittelwert. Positive und negative Abweichungen zählen gleichermaßen. Kleinere Werte bedeuten geringere typische Abweichungen; kein maximaler Verlust und keine jährliche Kennzahl."),
        ("average_loss", "Durchschnittlicher Tagesverlust · %", "Negative Tagesrenditen werden als Verluste gemittelt; Gewinn- und Nulltage zählen mit null und bleiben im Nenner enthalten. Ein kürzerer Balken bedeutet geringere durchschnittliche Tagesverluste über alle gemeinsamen Tage. Gewinne werden nicht gegengerechnet; keine Verlustobergrenze und keine jährliche Kennzahl."),
        ("drawdown_rms", "Quadratische Rückgangstiefe · additiv in %", "Wurzel aus dem Mittel der quadrierten additiven Rückgänge. Tiefe Rückgänge werden stärker gewichtet; lange Rückgangsphasen fließen über mehr Beobachtungstage ein. Ein kürzerer Balken bedeutet eine geringere Rückgangsbelastung im Modell. Ohne Zinseszins, nicht annualisiert und kein maximaler Depotverlust."),
        ("worst_day", "Schlechtester beobachteter Tag · Verlust in %", "Verlust am schlechtesten gemeinsamen Renditetag bei konstanten Gewichten. Ein kleinerer Wert bedeutet einen weniger ungünstigen historischen Einzeltag. Ein negativer Wert bedeutet, dass auch der schlechteste Tag einen Gewinn zeigte. Keine Obergrenze für künftige Verluste und keine jährliche Kennzahl."),
    ):
        chart = signed_chart(key, title, explanation)
        if chart:
            losses.append(chart)
    growth = signed_chart("log_growth", "Logarithmisches Wachstum · Log-% p. a.",
                          "Gezeigt wird das Mittel von log(1 + Tagesrendite), multipliziert mit 252 und 100. Höhere Werte bedeuten stärkeres historisches logarithmisches Wachstum bei konstanten Gewichten. Log-Prozent sind keine gewöhnlichen Renditeprozente. Die Kelly-Methode maximiert dieses Maß ohne Hebel, unter der Positionsgrenze. Berechnung mit denselben Daten wie die Optimierung, ohne Kosten und Steuern; keine Prognose und kein unabhängiger Backtest. Nicht berechenbare logarithmische Wachstumswerte werden ausgelassen.")
    ratios = []
    for key, title, explanation, unit in (
        ("sortino", "Sortino-Ratio · annualisiert", "Jahresrenditeschätzung oberhalb des Mindestziels geteilt durch die jährliche Abwärtsschwankung unter diesem Ziel. Die quadrierten Unterschreitungen werden über alle gemeinsamen Tagesrenditen gemittelt; bessere Tage zählen mit null. Höhere Werte bedeuten mehr historischen Überschuss je Einheit Abwärtsrisiko. Bei fehlender Abwärtsschwankung ist das Verhältnis nicht endlich und wird ausgelassen. Die Optimierung setzt einen erreichbaren positiven Überschuss voraus. Keine Zusage künftiger Renditen oder Verluste.", "×"),
        ("omega", "Omega-Ratio · Gewinne zu Unterschreitungen", "Summe der täglichen Überschreitungen des Mindestziels geteilt durch die Summe der Unterschreitungen. 1 bedeutet gleich große Summen, über 1 überwiegen Überschreitungen. Höhere Werte sind im historischen Modell günstiger. Ohne Unterschreitungen ist das Verhältnis nicht endlich und wird ausgelassen. Die konvexe Optimierung ist auf positive erwartete Überschüsse und damit Omega über 1 beschränkt; kleinere Kennzahlen anderer Vergleichsportfolios bleiben sichtbar. Kein jährlicher Prozentwert und keine Prognose.", "×"),
        ("max_regret", "Größter täglicher Renditerückstand", "Größter Abstand der Portfoliorendite zur besten Einzelrendite innerhalb der Auswahl am selben Tag. Ein kürzerer Balken bedeutet einen geringeren maximalen historischen Rückstand. Die Referenz wechselt rückblickend täglich zum Gewinner und ist keine vorab handelbare Strategie. Das Maß ist weder ein Depotverlust noch ein Vergleich mit einem realen Index; es wird nicht annualisiert.", "Prozentpunkte"),
    ):
        chart = signed_chart(key, title, explanation, unit)
        if chart:
            ratios.append(chart)
    estimates = None
    estimate_rows = [row for row in metrics if row.get("cautious_return") is not None and row.get("mean_uncertainty") is not None]
    if estimate_rows:
        low = min([row["cautious_return"] for row in estimate_rows] + [0])
        high = max([row["return"] for row in estimate_rows] + [0])
        span = high - low or 1
        def estimate_x(value):
            return f"{10+(value-low)/span*380:.2f}"
        estimates = {"low": de_number(f"{low:.2f}"), "high": de_number(f"{high:.2f}"), "zero": estimate_x(0),
                     "rows": [{"label": row["label"], "nominal_x": estimate_x(row["return"]),
                               "adjusted_x": estimate_x(row["cautious_return"]),
                               "nominal": de_number(f"{row['return']:.2f}"), "adjusted": de_number(f"{row['cautious_return']:.2f}"),
                               "uncertainty": de_number(f"{row['mean_uncertainty']:.2f}")} for row in estimate_rows]}
    diversification = [(row["label"], row["diversification"]) for row in metrics if row.get("diversification") is not None]
    diversification_scale = max([value for _, value in diversification] + [1])
    diversification_bars = [{"label": label, "value": de_number(f"{value:.2f}"),
                             "width": f"{value/diversification_scale*100:.3f}"} for label, value in diversification]
    contributions = result.get("risk_contributions", [])
    contribution_chart = None
    if contributions:
        low = min([row["risk_percent"] for row in contributions if row["risk_percent"] is not None] + [0])
        high = max([row["risk_percent"] for row in contributions if row["risk_percent"] is not None] + [100])
        span = high - low
        def segment(value):
            return {"x": f"{(min(value, 0)-low)/span*400:.2f}", "width": f"{abs(value)/span*400:.2f}",
                    "label": de_number(f"{value:.2f}")} if value is not None else None
        names = {row["isin"]: row["name"] for row in weights}
        contribution_chart = {"low": de_number(f"{low:.2f}"), "high": de_number(f"{high:.2f}"),
                              "zero": f"{-low/span*400:.2f}",
                              "rows": [{"isin": row["isin"], "name": names.get(row["isin"], row["isin"]),
                                        "capital": segment(row["weight"]), "risk": segment(row["risk_percent"])} for row in contributions]}
    rebalancing = None
    changes = [row for row in metrics if row.get("turnover") is not None and row.get("tracking_error") is not None]
    if changes:
        ymax = max([row["tracking_error"] for row in changes] + [1]) * 1.1
        rebalancing = {"points": [{"label": row["label"], "x": f"{60+row['turnover']/100*560:.2f}",
                                   "y": f"{270-row['tracking_error']/ymax*250:.2f}",
                                   "turnover": de_number(f"{row['turnover']:.2f}"),
                                   "tracking_error": de_number(f"{row['tracking_error']:.2f}")} for row in changes],
                       "xticks": [{"position": 60+i*140, "label": str(i*25)} for i in range(5)],
                       "yticks": [{"position": 270-i*62.5, "label": de_number(f"{ymax*i/4:.1f}")} for i in range(5)]}
    concentration = [{"label": row["label"], "value": de_number(f"{row['weight_entropy']:.2f}"),
                      "width": f"{min(100, max(0, row['weight_entropy'])):.3f}",
                      "effective": de_number(f"{row['effective_positions']:.2f}")} for row in metrics
                     if row.get("weight_entropy") is not None and row.get("effective_positions") is not None]
    history = None
    series = result.get("drawdown_history", [])
    if series:
        count = result["history_observations"]
        ymax = max([point["value"] for row in series for point in row["points"]] + [.01]) * 1.05
        colors = {"Optimierte Auswahl": "var(--accent)", "Gleichgewichtung": "var(--warn)", "Ist-Auswahl": "var(--text-3)"}
        def history_x(index):
            return f"{60+index/(count-1)*560:.2f}"
        history = {"series": [{"label": row["label"], "color": colors.get(row["label"], "var(--accent)"),
                                "line": " ".join(history_x(point["index"])+","+f"{20+point['value']/ymax*250:.2f}" for point in row["points"]),
                                "maximum": de_number(f"{max(point['value'] for point in row['points']):.2f}")} for row in series],
                   "xticks": [{"position": history_x(point["index"]), "label": point["date"]}
                              for point in [series[0]["points"][0], series[0]["points"][-1]]],
                   "yticks": [{"position": 20+i*62.5, "label": de_number(f"{-ymax*i/4:.2f}")} for i in range(5)]}
    return {**extended_charts(result, metrics, de_number), "diversification": diversification_bars, "diversification_scale": de_number(f"{diversification_scale:.2f}"),
            "concentration": concentration, "history": history, "growth": growth, "estimates": estimates, "ratios": ratios,
            "windows": windows, "turnover": turnover,
            "contributions": contribution_chart, "rebalancing": rebalancing,
            "losses": losses, "method_weights": method_weights, "frontier": frontier, "weights": weights, "risks": [{"name": name, "kind": kind, **bar(value, scale)} for name, value, kind in risks],
            "risk_scale": de_number(f"{scale:.2f}") + " %"}
