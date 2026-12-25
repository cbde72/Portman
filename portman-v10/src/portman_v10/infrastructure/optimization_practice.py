"""Praxistest der Optimierung (V10-395): Gewichte aus dem älteren Teil der Kurse, Ergebnis im jüngeren, nicht verwendeten Teil."""

from __future__ import annotations

TRAIN_PERCENT = 70
MINIMUM_DAYS = 90


def practice_test(matrix, method, max_weight="1", current_ratios=None, options=None) -> dict:
    """Kaufen und halten ab dem Trennungstag, ohne Kosten und Umschichtung. ``error`` statt Werten, wenn nicht berechenbar."""
    from portman_v10.infrastructure.portfolio_optimizer import optimise

    dates, count = matrix["dates"], len(matrix["dates"])
    if count < MINIMUM_DAYS:
        return {"error": f"Der Praxistest braucht mindestens {MINIMUM_DAYS} gemeinsame Kurstage, vorhanden sind {count}."}
    split = max(60, count * TRAIN_PERCENT // 100)
    try:
        trained = optimise({**matrix, "dates": dates[:split], "values": matrix["values"][:split]}, method, max_weight,
                           current_ratios, options, include_frontier=False)
    except ValueError as failure:
        return {"error": f"Mit dem älteren Teil der Kurse nicht berechenbar: {failure}"}
    import numpy as np

    prices = np.array([[float(value) for value in row] for row in matrix["values"][split - 1:]])
    growth = prices / prices[0]
    symbols = matrix["instruments"]
    weights = {row["isin"]: float(row["weight"]) for row in trained["weights"]}
    portfolios = [("target", "Optimierte Auswahl", np.array([weights[symbol] for symbol in symbols])),
                  ("equal", "Gleichgewichtung", np.ones(len(symbols)) / len(symbols))]
    if current_ratios is not None:
        portfolios.append(("current", "Ist-Auswahl", np.array([current_ratios[symbol].numerator / current_ratios[symbol].denominator
                                                              for symbol in symbols])))
    rows = []
    for key, label, vector in portfolios:
        value = growth @ vector
        daily = value[1:] / value[:-1] - 1
        rows.append({"key": key, "label": label, "return": float(value[-1] - 1) * 100, "risk": float(daily.std(ddof=1) * np.sqrt(252)) * 100,
                     "max_drawdown": float((1 - value / np.maximum.accumulate(value)).max()) * 100,
                     "series": [float(item - 1) * 100 for item in value]})
    return {"error": None, "train_first": dates[0], "train_last": dates[split - 1], "train_days": split,
            "test_first": dates[split], "test_last": dates[-1], "test_days": count - split, "rows": rows}
