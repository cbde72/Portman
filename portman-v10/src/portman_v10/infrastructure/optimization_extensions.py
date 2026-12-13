"""Gewichtete Risikoschätzung und CVaR-Nebenbedingungen für lokale Modellrechnungen."""
from math import isfinite


def ewma_model(returns, half_life):
    """Exponentielle Beobachtungsgewichte mit gewichteter Zentrierung und Stichprobenkorrektur."""
    import numpy as np

    half_life = float(half_life)
    if not isfinite(half_life) or not 1 <= half_life <= 5000:
        raise ValueError("EWMA-Halbwertszeit muss zwischen 1 und 5000 Kurstagen liegen.")
    count = len(returns)
    ages = np.arange(count-1, -1, -1)
    weights = np.exp2(-ages / half_life)
    weights /= weights.sum()
    values = returns.values
    centered = values - weights @ values
    covariance = (centered.T * weights) @ centered / (1 - weights @ weights) * 252
    covariance = (covariance + covariance.T) / 2
    indices = np.unique(np.linspace(0, count-1, min(200, count), dtype=int))
    return {"half_life": half_life, "observations": count, "effective_observations": float(1/(weights @ weights)),
            "covariance": covariance.tolist(), "uniform_percent": 100/count,
            "profile": [{"index": int(i), "date": returns.index[i].date().isoformat(), "weight_percent": float(weights[i]*100)} for i in indices]}


def empirical_cvar(returns, weights, beta):
    """Empirischer Expected Shortfall mit anteiliger Randbeobachtung, in Tagesrenditeeinheiten."""
    import numpy as np

    losses = np.sort(-(returns.values @ weights))[::-1]
    mass = (1-beta)*len(losses)
    count = int(mass)
    return float((losses[:count].sum() + (mass-count)*losses[count])/mass)


def tail_allocation(returns, method, cap, beta, *, cvar_limit=.01, current=None, budget=.1, covariance=None):
    """Konvexe CVaR-Modelle; Gewichte sind vollständig investiert und nicht negativ."""
    import numpy as np
    import cvxpy as cp

    if len(returns) > 5000:
        raise ValueError("CVaR-Szenariooptimierung ist auf 5000 gemeinsame Tagesrenditen begrenzt. Zeitraum verkürzen.")
    if method not in ("kelly_cvar", "cvar_turnover", "tracking_cvar", "robust_cvar", "return_cvar"):
        raise ValueError("Unbekannte CVaR-Methode")
    if method in ("cvar_turnover", "tracking_cvar") and current is None:
        raise ValueError("Diese Methode benötigt eine vollständig bewertete Ist-Auswahl mit positivem Depotwert.")
    variable = cp.Variable(returns.shape[1])
    daily = returns.values @ variable
    constraints = [variable >= 0, variable <= cap, cp.sum(variable) == 1]
    if method != "robust_cvar":
        threshold = cp.Variable()
        excess = cp.Variable(len(returns), nonneg=True)
        cvar = threshold + cp.sum(excess)/(len(returns)*(1-beta))
        constraints += [excess >= -daily-threshold]
    if method == "kelly_cvar":
        constraints += [cvar <= cvar_limit]
        objective = -cp.sum(cp.log1p(daily))/len(returns)
    elif method == "cvar_turnover":
        constraints += [cp.norm1(variable-current)/2 <= budget]
        objective = cvar
    elif method == "tracking_cvar":
        constraints += [cvar <= cvar_limit]
        objective = cp.quad_form(variable-current, covariance / np.mean(np.diag(covariance)))
    elif method == "return_cvar":
        constraints += [cvar <= cvar_limit]
        objective = -(returns.values.mean(axis=0)*252) @ variable
    else:
        if len(returns) < 60:
            raise ValueError("Robuster CVaR benötigt mindestens 61 gemeinsame Kurstage (60 Tagesrenditen).")
        worst = cp.Variable()
        for indices in np.array_split(np.arange(len(returns)), 3):
            threshold_part = cp.Variable()
            excess_part = cp.Variable(len(indices), nonneg=True)
            constraints += [excess_part >= -daily[indices]-threshold_part,
                            threshold_part + cp.sum(excess_part)/(len(indices)*(1-beta)) <= worst]
        objective = worst
    try:
        problem = cp.Problem(cp.Minimize(objective), constraints)
        problem.solve(solver="CLARABEL", tol_gap_abs=1e-10, tol_gap_rel=1e-10, tol_feas=1e-10)
    except cp.error.SolverError as failure:
        raise ValueError("Das CVaR-Modell konnte nicht gelöst werden. Zeitraum und Grenzen prüfen.") from failure
    if problem.status != cp.OPTIMAL or variable.value is None:
        if method == "robust_cvar":
            raise ValueError("Für die drei CVaR-Zeitfenster wurde keine zulässige Lösung bestätigt. Auswahl und Positionsgrenze prüfen.")
        raise ValueError("CVaR-Tageslimit und Positionsgrenze sind nicht erfüllbar." if method in ("kelly_cvar", "tracking_cvar", "return_cvar") else
                         "Umschichtungsbudget und Positionsgrenze lassen keine zulässige Gewichtung zu.")
    weights = np.asarray(variable.value).ravel()
    if not np.isfinite(weights).all() or (weights < -1e-6).any() or abs(weights.sum()-1) > 1e-5:
        raise ValueError("CVaR-Modell lieferte keine gültige vollständige Gewichtung.")
    weights = np.maximum(weights, 0)
    weights /= weights.sum()
    if (weights > cap+1e-6).any():
        raise ValueError("Die Positionsgrenze wurde nicht eingehalten.")
    if method in ("kelly_cvar", "tracking_cvar", "return_cvar"):
        if method == "kelly_cvar" and (returns.values @ weights <= -1).any():
            raise ValueError("Kein endliches logarithmisches Wachstum berechenbar.")
        if empirical_cvar(returns, weights, beta) > cvar_limit+1e-6:
            raise ValueError("Das CVaR-Tageslimit wurde nicht eingehalten.")
    elif method == "cvar_turnover" and np.abs(weights-current).sum()/2 > budget+1e-6:
        raise ValueError("Das Umschichtungsbudget wurde nicht eingehalten.")
    elif method == "robust_cvar":
        measured = max(empirical_cvar(returns.iloc[indices], weights, beta) for indices in np.array_split(np.arange(len(returns)), 3))
        if measured > float(worst.value)+1e-6:
            raise ValueError("Die CVaR-Grenze der Zeitfenster wurde numerisch nicht eingehalten.")
    return weights


def cvar_budget_curve(returns, cap, beta, current, selected_budget, selected_weights):
    """Kleine Budgetkurve mit expliziten Lücken für unzulässige Einstellungen."""
    points = []
    for budget in sorted({0., .05, .1, .2, .4, 1., float(selected_budget)}):
        point = {"budget_percent": budget*100, "selected": abs(budget-selected_budget) < 1e-12}
        try:
            weights = selected_weights if point["selected"] else tail_allocation(returns, "cvar_turnover", cap, beta, current=current, budget=budget)
            point.update(cvar_percent=empirical_cvar(returns, weights, beta)*100, error=None)
        except ValueError as failure:
            point.update(cvar_percent=None, error=str(failure))
        points.append(point)
    return points


def normalized_risk_budgets(symbols, raw):
    """Positive relative Vorgaben gelten ausschließlich für die gewählte ISIN-Auswahl."""
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("Risikobudgets müssen je gewähltem Wertpapier angegeben werden.")
    values = []
    for symbol in symbols:
        try:
            value = float((raw or {}).get(symbol, 1))
        except (TypeError, ValueError, OverflowError) as failure:
            raise ValueError("Risikobudgets müssen positive endliche Zahlen sein.") from failure
        if not isfinite(value) or not .01 <= value <= 10000:
            raise ValueError("Relative Risikobudgets müssen zwischen 0,01 und 10000 liegen.")
        values.append(value)
    total = sum(values)
    return [value/total for value in values]


def tracking_cvar_curve(returns, cap, beta, current, covariance, selected_limit, selected_weights):
    """Depotnächste Lösungen je Tageslimit; Umschichtung ist hier keine Zielfunktion."""
    import numpy as np

    anchor = max(float(selected_limit), .001)
    limits = sorted({0., anchor*.5, anchor, anchor*1.5, min(1., anchor*2), float(selected_limit)})
    points = []
    for limit in limits:
        if limit > 1:
            continue
        point = {"limit_percent": limit*100, "selected": abs(limit-selected_limit) < 1e-12}
        try:
            weights = selected_weights if point["selected"] else tail_allocation(
                returns, "tracking_cvar", cap, beta, current=current, covariance=covariance, cvar_limit=limit)
            delta = weights-current
            point.update(turnover_percent=float(np.abs(delta).sum()*50),
                         tracking_percent=float(np.sqrt(max(0, delta @ covariance @ delta))*100),
                         cvar_percent=empirical_cvar(returns, weights, beta)*100, error=None)
        except ValueError as failure:
            point.update(turnover_percent=None, tracking_percent=None, cvar_percent=None, error=str(failure))
        points.append(point)
    return points
