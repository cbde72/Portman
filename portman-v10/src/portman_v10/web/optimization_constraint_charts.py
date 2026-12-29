"""Geometrie der Rendite-, Streuungs- und Fensterdiagramme aus fertigen Analysewerten."""


def constraint_charts(result, metrics, number):
    def label(value):
        return number(f"{value:.2f}")

    def curve_geometry(points, xkey, ykey, detail, references):
        valid = [point for point in points if point[ykey] is not None]
        if not valid:
            return None
        xs = [point[xkey] for point in points]+[row["x_value"] for row in references]
        ys = [point[ykey] for point in valid]+[row["y_value"] for row in references]+[0.]
        low_x, high_x = min(xs), max(xs)
        high_x += max(high_x-low_x, .01)*.05
        low_y, high_y = min(ys), max(ys)
        pad = max(high_y-low_y, .01)*.1
        low_y, high_y = low_y-pad if low_y < 0 else 0., high_y+pad
        def x(value):
            return f"{60+(value-low_x)/(high_x-low_x)*560:.2f}"
        def y(value):
            return f"{250-(value-low_y)/(high_y-low_y)*200:.2f}"
        rows, segments, segment = [], [], []
        for point in points:
            row = {"x": x(point[xkey]), "x_text": label(point[xkey]), "y": None, "y_text": None,
                   "selected": point["selected"], "error": point["error"], "detail": None}
            if point[ykey] is None:
                if segment:
                    segments.append(" ".join(segment))
                    segment = []
            else:
                row.update(y=y(point[ykey]), y_text=label(point[ykey]), detail=detail(point))
                segment.append(row["x"]+","+row["y"])
            rows.append(row)
        if segment:
            segments.append(" ".join(segment))
        return {"points": rows, "segments": segments,
                "references": [{**row, "x": x(row["x_value"]), "y": y(row["y_value"]),
                                "x_text": label(row["x_value"]), "y_text": label(row["y_value"])} for row in references],
                "xticks": [{"position": x(low_x+(high_x-low_x)*i/4), "label": label(low_x+(high_x-low_x)*i/4)} for i in range(5)],
                "yticks": [{"position": y(low_y+(high_y-low_y)*i/4), "label": label(low_y+(high_y-low_y)*i/4)} for i in range(5)]}

    return_refs = [{"label": row["label"], "x_value": row["cvar"], "y_value": row["return"], "color": color}
                   for row in metrics for name, color in (("Ist-Auswahl", "var(--text-3)"), ("Gleichgewichtung", "var(--text-2)"))
                   if row["label"] == name and row.get("cvar") is not None and row.get("return") is not None]
    return_curve = curve_geometry(result.get("return_cvar_curve", []), "limit_percent", "return_percent",
                                  lambda point: "Erreichter CVaR "+label(point["cvar_percent"])+" % / Tag", return_refs)
    spread_refs = [{"label": row["label"], "x_value": row["effective_positions"], "y_value": row["risk"], "color": color}
                   for row in metrics for name, color in (("Ist-Auswahl", "var(--text-3)"), ("Gleichgewichtung", "var(--text-2)"))
                   if row["label"] == name and row.get("effective_positions") is not None and row.get("risk") is not None]
    spread = curve_geometry(result.get("spread_curve", []), "minimum", "risk_percent",
                             lambda point: "Erreichte effektive Positionen "+label(point["effective_positions"]), spread_refs)
    weights = [{"isin": row["isin"], "cells": [{"label": title, "value": label(row[key]), "width": f"{row[key]:.3f}", "color": color}
                for key, title, color in (("current", "Ist-Auswahl", "var(--text-3)"), ("standard", "Ohne Mindeststreuung", "var(--text-2)"),
                                          ("spread", "Mit Mindeststreuung", "var(--accent)")) if row.get(key) is not None]}
               for row in result.get("spread_reference_weights", [])]
    windows = None
    models = result.get("window_models", [])
    focused = [row for row in metrics if row.get("window_returns") and row["label"] in
               ("max_window_return", "max_return", "Optimierte Auswahl", "Gleichgewichtung", "Ist-Auswahl")]
    if models and focused:
        values = [value for row in focused for value in row["window_returns"]]
        low, high = min(values+[0.]), max(values+[0., .01])
        def x(value):
            return (value-low)/(high-low)*320
        windows = {"low": label(low), "high": label(high), "zero": f"{x(0):.2f}", "periods": models,
                   "rows": [{"label": row["label"], "worst": label(min(row["window_returns"])), "cells": [
                       {"label": f"Fenster {i+1}", "value": label(value), "x": f"{min(x(0),x(value)):.2f}",
                        "width": f"{abs(x(value)-x(0)):.2f}", "color": color}
                       for i, (value, color) in enumerate(zip(row["window_returns"], ("var(--accent)", "var(--text-3)", "var(--warn)")))]}
                            for row in focused]}
    return {"return_cvar": return_curve, "spread_constraint": spread, "spread_weights": weights, "return_windows": windows}
