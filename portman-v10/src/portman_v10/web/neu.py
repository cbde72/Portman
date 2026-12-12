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


# Portfolioanalyse (8. Dezember 2026): Ringdiagramm mit höchstens 8 Farben in fester Reihenfolge, der Rest als
# „Sonstige“ (grau). Nur Geometrie der Anzeige; die Anteile sind exakte Kernwerte.
DONUT_SLOTS = 8


def donut_segments(ratios, *, size: int = 240, width: int = 46) -> tuple[dict, ...]:
    """SVG-Pfade je Anteil (Bruchteile von 1) im Uhrzeigersinn ab 12 Uhr; ein Anteil von 100 % als voller Ring."""
    from math import cos, pi, sin

    center, outer = size / 2, size / 2 - 2
    inner = outer - width
    shares = [float(ratio.numerator) / float(ratio.denominator) for ratio in ratios]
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


def return_level(ratio, bounds=RETURN_LEVELS) -> int:
    """Stufe −4…4 einer Rendite (Bruchteil von 1) für die Farbe; 0 = nahe null oder unbekannt."""
    if ratio is None:
        return 0
    percent = float(ratio.numerator) / float(ratio.denominator) * 100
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

    values = [float(p.ratio.numerator) / float(p.ratio.denominator) * 100 if p.ratio is not None else None for p in periods]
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


def totals_view(totals, money_view, returns=(), calculated=None) -> tuple[dict, ...]:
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
        })
    return tuple(rows)


# Seitenleiste der neuen Oberfläche (Anwendungsrahmen, 4. Dezember 2026): gleiche Gliederung wie die bisherige
# Oberfläche. ``True`` = Seite gibt es in der neuen Oberfläche; sonst führt der Eintrag in die bisherige („↗“).
# Die bisherige Seite „Bestände“ fehlt, weil „Depotbestand“ sie hier ersetzt (erreichbar über „Bisherige Oberfläche“).
BACKGROUND_OUTCOME = {"ok": "ok", "fehler": "Fehler", "nicht_eingerichtet": "nicht eingerichtet", "uebersprungen": "übersprungen"}
BACKGROUND_TASK = {"kurse": "Kurse", "ordner": "Belegordner", "online": "Online-Abgleich"}
BACKGROUND_JOB_STATE = {"queued": "wartet", "running": "liest ein", "needs_review": "zu prüfen", "completed": "übernommen",
                        "cancelled": "verworfen", "failed": "fehlgeschlagen", None: "unbekannt"}

NEU_NAV = (
    ("Vermögen", (("neu_dashboard_page", "Dashboard", "pie", True), ("overview_page", "Übersicht", "grid", False),
                  ("neu_institutions_page", "Banken", "briefcase", True),
                  ("neu_depot_holdings_page", "Depotbestand", "layers", True),
                  ("neu_analysis_page", "Portfolioanalyse", "pie", True),
                  ("depots_page", "Depots", "briefcase", False), ("income_page", "Erträge", "wallet", False),
                  ("performance_page", "Performance", "chart", False), ("payments_page", "Zahlungen", "wallet", False),
                  ("realized_gains_page", "Realisierte Gewinne", "chart", False))),
    ("Buchungen", (("transactions_page", "Buchungen", "rows", False), ("transfers_page", "Überträge", "rows", False),
                   ("unknown_quantities_page", "Offene Stückzahlen", "rows", False),
                   ("categories_page", "Kategorien", "list", False))),
    ("Import", (("index", "Import", "upload", False), ("imports_page", "Importe", "list", False),
                ("assignments_page", "Belege", "doc", False), ("neu_background_page", "Hintergrund", "list", True))),
    ("Steuern", (("tax_page", "Steuern", "doc", False),)),
    ("Stammdaten", (("accounts_page", "Konten & Depots", "wallet", False), ("instruments_page", "Wertpapiere", "tag", False))),
    ("Hilfe", (("docs_page", "Doku", "help", False),)),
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
    hits = tuple({"x": f"{max(0.0, index * slot - slot / 2):.1f}", "w": f"{slot:.1f}", "label": label,
                  "text": "–" if value is None else de_number(f"{value:.2f}", min_decimals=2, signed=True) + " %"}
                 for index, ((label, _ratio), value) in enumerate(zip(points, values)))
    last = values[-1]
    return {"line": line, "area": area, "ticks": tuple(ticks), "labels": labels, "hits": hits, "width": width,
            "height": height, "zero": f"{zero:.1f}", "negative": last is not None and last < 0}
