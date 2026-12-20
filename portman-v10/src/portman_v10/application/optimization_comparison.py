"""Exakter Vergleich belegter Depotwerte mit Modellgewichten für eine explizite Auswahl."""
from portman_v10.application.portfolio_weights import portfolio_weights
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
HUNDRED = RationalAmount(100)


def market_symbol(instrument):
    """Kennung im Kurscache: ISIN; Kryptowerte (Nutzerauftrag 20. Dezember 2026) über ihr manuell gepflegtes Kürzel als
    USD-Paar des Dataservers (Kürzel BTC → ``BTC-USD``), weil deren Pseudo-ISIN dort keine Kursreihe hat."""
    if getattr(instrument, "asset_type", None) == "crypto":
        tickers = {item.value.strip().upper() for item in getattr(instrument, "identifiers", ())
                   if item.identifier_type == "ticker" and item.provider == "manual" and item.value.strip()}
        if len(tickers) == 1:
            return tickers.pop() + "-USD"
    return instrument.isin


def depot_selection(holdings, instruments):
    masters = {item.instrument_id: item for item in instruments}
    active = tuple(item for item in holdings.items if item.current_quantity is None or item.current_quantity.numerator)
    symbol = {key: market_symbol(item) or "instrument:" + key for key, item in masters.items()}
    breakdown = portfolio_weights(active, lambda item: symbol.get(item.instrument_id, "instrument:" + item.instrument_id))
    amounts = {entry.key: entry.amount for entry in breakdown.entries}
    invalid = set(breakdown.unvalued_instrument_ids)
    invalid.update(item.instrument_id for item in active if item.status in {"unknown", "conflict"} or item.current_quantity is None)
    held_ids = {item.instrument_id for item in active}
    rows = {}
    for item in instruments:
        key = market_symbol(item)
        if not key:
            continue
        row = rows.setdefault(key, {"isin": key, "name": item.name, "held": False, "invalid": False})
        row["held"] |= item.instrument_id in held_ids
        row["invalid"] |= item.instrument_id in invalid
    for isin, row in rows.items():
        value = amounts.get(isin, ZERO)
        if value < ZERO:
            row["invalid"] = True
        row["value"] = None if row["invalid"] else value.to_storage_text()
        row["value_text"] = None if row["invalid"] else value.display(2)
    return {"as_of": holdings.as_of.isoformat(), "revision": holdings.data_revision,
            "items": sorted(rows.values(), key=lambda row: (not row["held"], row["name"].casefold(), row["isin"])),
            "unvalued_positions": len(invalid), "unselectable_positions": len({item.instrument_id for item in active if item.instrument_id not in masters or not market_symbol(masters[item.instrument_id])})}


def compare_weights(selection, symbols, target_weights=None):
    rows = {row["isin"]: row for row in selection["items"]}
    if any(symbol not in rows for symbol in symbols):
        raise ValueError("Mindestens ein Wertpapier gehört nicht zur aktuellen Auswahl.")
    chosen = [rows[symbol] for symbol in symbols]
    omitted = [row for row in rows.values() if row["held"] and row["isin"] not in symbols]
    result = {"as_of": selection["as_of"], "revision": selection["revision"], "rows": [],
              "outside_count": len(omitted), "unvalued_positions": selection["unvalued_positions"],
              "unselectable_positions": selection["unselectable_positions"], "error": None,
              "total_eur": None, "ratios": None}
    if any(row["value"] is None for row in chosen):
        result["error"] = "Ist-Vergleich nicht verfügbar: ausgewählte Positionen haben keine eindeutige nichtnegative EUR-Bewertung."
    values = {row["isin"]: RationalAmount.from_storage_text(row["value"]) for row in chosen if row["value"] is not None}
    total = sum(values.values(), ZERO)
    if result["error"] is None and not ZERO < total:
        result["error"] = "Ist-Vergleich nicht verfügbar: die Auswahl besitzt keinen positiven bewerteten Depotwert."
    targets = {row["isin"]: RationalAmount.from_decimal(row["weight"]) for row in target_weights or []}
    for item in chosen:
        target = targets.get(item["isin"])
        row = {"isin": item["isin"], "name": item["name"], "current_percent": None, "target_percent": (target * HUNDRED).display(2) if target is not None else None,
               "delta_pp": None, "current_eur": item["value_text"], "target_eur": None, "delta_eur": None}
        if result["error"] is None:
            value = values[item["isin"]]
            current = value / total
            row["current_percent"] = (current * HUNDRED).display(2)
            if target is not None:
                row.update(delta_pp=((target-current)*HUNDRED).display(2),
                           target_eur=(total*target).display(2), delta_eur=(total*target-value).display(2))
        result["rows"].append(row)
    if result["error"] is None:
        result["total_eur"] = total.display(2)
        result["ratios"] = {key: (value / total).to_storage_text() for key, value in values.items()}
    return result


def eligible_selection(selection, symbols):
    """Kurze Einzelreihen ausdrücklich ausschließen; eine gemeinsame Historie bleibt zusätzlich erforderlich."""
    rows = {row["isin"]: row for row in selection["items"]}
    accepted, excluded = [], []
    for symbol in dict.fromkeys(symbols):
        row = rows.get(symbol)
        days = row.get("valid_days") if row else None
        if days is not None and days < 60:
            excluded.append({"isin": symbol, "name": row["name"], "valid_days": days})
        else:
            accepted.append(symbol)
    return {"symbols": tuple(accepted), "excluded": excluded}
