"""Webhilfen der Portfoliooptimierung (V10-395): gespeicherte Eingaben und Kurvenbild des Praxistests; keine Finanzregeln."""

from __future__ import annotations

COLORS = {"target": "var(--accent)", "equal": "var(--warn)", "current": "var(--text-3)"}


def split_ids(value):
    return tuple(item for item in (value or "").split(",") if item)


def form_state(values, *, depots, period, start, end, provider, method, cap, parameters):
    """Eingaben eines abgeschickten Formulars in der Form der gespeicherten Einstellungen."""
    checked = [symbol.strip().upper() for symbol in values.getlist("symbols") if symbol.strip()]
    held, blocked = split_ids(values.get("held")), set(split_ids(values.get("blocked")))
    changed = depots_changed(values, depots)          # neues Depot: wieder genau dessen Wertpapiere
    return {"depots": list(depots), "period": period, "start": start, "end": end, "provider": provider, "method": method, "cap": cap,
            "parameters": parameters, "minimum": values.get("minimum") or "0",
            "no_sales": values.get("no_sales") == "1", "show_all": values.get("show_all") == "1",
            "off": [] if changed else [symbol for symbol in held if symbol not in checked and symbol not in blocked],
            "extra": [] if changed or not held else [symbol for symbol in checked if symbol not in held],
            "risk_budgets": {key.removeprefix("risk_budget_"): value for key, value in values.items()
                             if key.startswith("risk_budget_") and value not in {"", "1"}}}


def depots_changed(values, depots):
    return "loaded_depots" in values and set(split_ids(values["loaded_depots"])) != set(depots)


def practice_chart(practice):
    if not practice or practice.get("error"):
        return None
    points = [value for row in practice["rows"] for value in row["series"]]
    low, high = min(points), max(points)
    span = (high - low) or 1
    low, high = low - span * .05, high + span * .05

    def y(value):
        return round(20 + (high - value) / (high - low) * 250, 2)

    lines = []
    for row in practice["rows"]:
        last = len(row["series"]) - 1
        lines.append({"label": row["label"], "color": COLORS[row["key"]],
                      "line": " ".join(f"{60 + 560 * index / last:.2f},{y(value)}" for index, value in enumerate(row["series"]))})
    return {"lines": lines, "zero": y(0), "ticks": [{"position": y(value), "label": f"{value:.0f}".replace("-", "−")}
                                                   for value in (low + (high - low) * step / 4 for step in range(5))]}
