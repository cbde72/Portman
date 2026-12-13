"""Darstellungsgeometrie der EWMA- und CVaR-Diagnosen; keine Optimierungsregeln."""


def extended_charts(result, metrics, number):
    from portman_v10.web.optimization_constraint_charts import constraint_charts
    def label(value):
        return number(f"{value:.2f}")

    profile, risks, growth, budget = None, None, None, None
    model = result.get("ewma_model")
    if model:
        samples = model["profile"]
        high = max([point["weight_percent"] for point in samples] + [model["uniform_percent"], .01])*1.1
        def x(index):
            return f"{60+index/(model['observations']-1)*560:.2f}"
        def y(value):
            return f"{250-value/high*200:.2f}"
        profile = {"line": " ".join(x(point["index"])+","+y(point["weight_percent"]) for point in samples),
                   "uniform_y": y(model["uniform_percent"]), "uniform": label(model["uniform_percent"]),
                   "half_life": label(model["half_life"]), "effective": label(model["effective_observations"]),
                   "observations": model["observations"],
                   "xticks": [{"position": x(point["index"]), "label": point["date"]} for point in (samples[0], samples[-1])],
                   "yticks": [{"position": y(high*i/4), "label": label(high*i/4)} for i in range(5)]}
        rows = [row for row in metrics if row.get("ewma_risk") is not None]
        scale = max([value for row in rows for value in (row["risk"], row["ewma_risk"])] + [.01])
        risks = {"scale": label(scale), "rows": [{"label": row["label"], "cells": [
            {"label": title, "value": label(row[key]), "width": f"{row[key]/scale*100:.3f}", "color": color}
            for key, title, color in (("risk", "Standard", "var(--text-3)"), ("ewma_risk", "EWMA", "var(--accent)"))]} for row in rows],
            "reference": [{"isin": row["isin"], "standard": label(row["standard"]), "ewma": label(row["ewma"])}
                          for row in result.get("ewma_reference_weights", [])]}

    candidates = [row for row in metrics if row.get("log_growth") is not None and row.get("cvar") is not None]
    if candidates:
        limit = float(result.get("parameters", {}).get("cvar_limit", .01))*100
        low_x = min([row["cvar"] for row in candidates] + [0])
        high_x = max([row["cvar"] for row in candidates] + [limit, .01])
        span_x = high_x-low_x or 1
        high_x += span_x*.1
        low_y = min([row["log_growth"] for row in candidates] + [0])
        high_y = max([row["log_growth"] for row in candidates] + [1])
        padding = (high_y-low_y)*.1
        low_y, high_y = low_y-padding, high_y+padding
        def x(value):
            return f"{60+(value-low_x)/(high_x-low_x)*560:.2f}"
        def y(value):
            return f"{250-(value-low_y)/(high_y-low_y)*200:.2f}"
        colors = {"kelly_cvar": "var(--accent)", "kelly": "var(--warn)", "Ist-Auswahl": "var(--text-3)",
                  "Gleichgewichtung": "var(--text-2)", "Optimierte Auswahl": "var(--accent)"}
        colors.setdefault(result.get("method"), "var(--text)")
        points = [{"label": row["label"], "x": x(row["cvar"]), "y": y(row["log_growth"]),
                   "cvar": label(row["cvar"]), "growth": label(row["log_growth"]), "focus": row["label"] in colors,
                   "color": colors.get(row["label"], "var(--border)")} for row in candidates]
        # Hervorgehobene Referenzen zuletzt zeichnen, damit sie sichtbar bleiben.
        points.sort(key=lambda row: row["focus"])
        growth = {"points": points, "legend": [row for row in points if row["focus"]], "limit": label(limit), "limit_x": x(limit),
                  "xticks": [{"position": x(low_x+(high_x-low_x)*i/4), "label": label(low_x+(high_x-low_x)*i/4)} for i in range(5)],
                  "yticks": [{"position": y(low_y+(high_y-low_y)*i/4), "label": label(low_y+(high_y-low_y)*i/4)} for i in range(5)]}

    curve = result.get("cvar_budget_curve", [])
    valid = [point for point in curve if point["cvar_percent"] is not None]
    if valid:
        low = min([point["cvar_percent"] for point in valid] + [0])
        high = max([point["cvar_percent"] for point in valid] + [0])
        padding = max(high-low, .01)*.1
        low, high = low-padding, high+padding
        def x(value):
            return f"{60+value/100*560:.2f}"
        def y(value):
            return f"{250-(value-low)/(high-low)*200:.2f}"
        points, segments, segment = [], [], []
        for point in curve:
            entry = {"x": x(point["budget_percent"]), "budget": label(point["budget_percent"]),
                     "selected": point["selected"], "error": point["error"], "y": None, "cvar": None}
            if point["cvar_percent"] is None:
                if segment:
                    segments.append(" ".join(segment))
                    segment = []
            else:
                entry.update(y=y(point["cvar_percent"]), cvar=label(point["cvar_percent"]))
                segment.append(entry["x"]+","+entry["y"])
            points.append(entry)
        if segment:
            segments.append(" ".join(segment))
        budget = {"points": points, "segments": segments,
                  "xticks": [{"position": x(i*25), "label": str(i*25)} for i in range(5)],
                  "yticks": [{"position": y(low+(high-low)*i/4), "label": label(low+(high-low)*i/4)} for i in range(5)]}
    return {"ewma_profile": profile, "ewma_risks": risks, "cvar_growth": growth, "cvar_budget": budget,
            **budget_charts(result, metrics, number), **constraint_charts(result, metrics, number)}


def budget_charts(result, metrics, number):
    """Vorzeichenrichtige Diagramme für Risikovorgaben, Depotnähe und Fensterverluste."""
    def label(value):
        return number(f"{value:.2f}")

    def signed_scale(values):
        low, high = min(values+[0.]), max(values+[0., .01])
        def x(value):
            return (value-low)/(high-low)*320
        def bar(value):
            return {"value": label(value), "x": f"{min(x(0), x(value)):.2f}", "width": f"{abs(x(value)-x(0)):.2f}"}
        return low, high, f"{x(0):.2f}", bar

    targets = result.get("risk_budget_targets", [])
    contributions = {row["isin"]: row for row in result.get("risk_budget_contributions", result.get("risk_contributions", []))}
    rows = [{"isin": row["isin"], "target": row["target"], **contributions[row["isin"]]} for row in targets
            if row["isin"] in contributions and contributions[row["isin"]].get("risk_percent") is not None]
    risk_budget = None
    if rows:
        low, high, zero, bar = signed_scale([value for row in rows for value in (row["target"], row["risk_percent"], row["weight"])])
        risk_budget = {"low": label(low), "high": label(high), "zero": zero,
                       "deviation": label(max(abs(row["target"]-row["risk_percent"]) for row in rows)),
                       "constrained": any(abs(row["target"]-row["risk_percent"]) > .1 for row in rows),
                       "rows": [{"isin": row["isin"], "cells": [
                           {**bar(row[key]), "label": title, "color": color} for key, title, color in (
                               ("target", "Risikoziel", "var(--text-3)"), ("risk_percent", "Risikobeitrag", "var(--accent)"),
                               ("weight", "Kapitalanteil", "var(--warn)"))]} for row in rows]}

    windows = None
    models = result.get("window_models", [])
    focus = [row for row in metrics if row.get("window_cvars") and row["label"] in
             ("robust_cvar", "min_cvar", "Optimierte Auswahl", "Ist-Auswahl", "Gleichgewichtung")]
    if models and focus:
        low, high, zero, bar = signed_scale([value for row in focus for value in row["window_cvars"]])
        windows = {"low": label(low), "high": label(high), "zero": zero,
                   "periods": [{"label": f"Fenster {i+1}", **model} for i, model in enumerate(models)],
                   "rows": [{"label": row["label"], "worst": label(max(row["window_cvars"])), "cells": [
                       {**bar(value), "label": f"Fenster {i+1}", "color": color} for i, (value, color) in enumerate(
                           zip(row["window_cvars"], ("var(--accent)", "var(--text-3)", "var(--warn)")))]} for row in focus]}

    tracking = None
    curve = result.get("tracking_cvar_curve", [])
    valid = [point for point in curve if point["turnover_percent"] is not None]
    if valid:
        high_x = max([point["limit_percent"] for point in curve]+[.01])*1.05
        high_y = max([point["turnover_percent"] for point in valid]+[1.])*1.1
        def x(value):
            return f"{60+value/high_x*560:.2f}"
        def y(value):
            return f"{250-value/high_y*200:.2f}"
        points, segments, segment = [], [], []
        for point in curve:
            entry = {"x": x(point["limit_percent"]), "limit": label(point["limit_percent"]), "selected": point["selected"],
                     "error": point["error"], "y": None, "turnover": None, "tracking": None, "cvar": None}
            if point["turnover_percent"] is None:
                if segment:
                    segments.append(" ".join(segment))
                    segment = []
            else:
                entry.update(y=y(point["turnover_percent"]), turnover=label(point["turnover_percent"]),
                             tracking=label(point["tracking_percent"]), cvar=label(point["cvar_percent"]))
                segment.append(entry["x"]+","+entry["y"])
            points.append(entry)
        if segment:
            segments.append(" ".join(segment))
        tracking = {"points": points, "segments": segments,
                    "xticks": [{"position": x(high_x*i/4), "label": label(high_x*i/4)} for i in range(5)],
                    "yticks": [{"position": y(high_y*i/4), "label": label(high_y*i/4)} for i in range(5)]}
    return {"risk_budgets": risk_budget, "cvar_windows": windows, "tracking_cvar": tracking}
