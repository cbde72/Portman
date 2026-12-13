"""Zusätzliche lokale Zielmodelle und kleine Sensitivitätskurven, ohne Buchungszugriff."""


def constrained_allocation(returns, covariance, method, cap, minimum_effective=2):
    import numpy as np
    import cvxpy as cp

    count = returns.shape[1]
    if method == "min_volatility_spread":
        if not np.isfinite(minimum_effective) or not 1 <= minimum_effective <= count:
            raise ValueError("Die Mindestzahl effektiver Positionen muss zwischen 1 und der Zahl gewählter Wertpapiere liegen.")
        # Bei N_eff = N ist nur die Gleichgewichtung möglich; keine Slater-Bedingung.
        if abs(minimum_effective-count) < 1e-12:
            return np.ones(count)/count
    elif method == "max_window_return":
        if len(returns) < 60:
            raise ValueError("Robuste Fensterrendite benötigt mindestens 61 gemeinsame Kurstage (60 Tagesrenditen).")
    else:
        raise ValueError("Unbekannte Optimierung mit Nebenbedingung")
    variable = cp.Variable(count)
    constraints = [variable >= 0, variable <= cap, cp.sum(variable) == 1]
    if method == "min_volatility_spread":
        constraints += [cp.sum_squares(variable) <= 1/minimum_effective]
        objective = cp.Minimize(cp.quad_form(variable, covariance / np.mean(np.diag(covariance))))
    else:
        floor = cp.Variable()
        means = np.array([returns.iloc[indices].values.mean(axis=0)*252
                          for indices in np.array_split(np.arange(len(returns)), 3)])
        constraints += [means @ variable >= floor]
        objective = cp.Maximize(floor)
    try:
        problem = cp.Problem(objective, constraints)
        problem.solve(solver="CLARABEL", tol_gap_abs=1e-10, tol_gap_rel=1e-10, tol_feas=1e-10)
    except cp.error.SolverError as failure:
        raise ValueError("Die Modellrechnung konnte nicht gelöst werden. Auswahl und Grenzen prüfen.") from failure
    if problem.status != cp.OPTIMAL or variable.value is None:
        raise ValueError("Keine zulässige Lösung für Mindeststreuung beziehungsweise Zeitfenster und Positionsgrenze bestätigt.")
    weights = np.asarray(variable.value).ravel()
    if not np.isfinite(weights).all() or (weights < -1e-6).any() or abs(weights.sum()-1) > 1e-5:
        raise ValueError("Das Modell lieferte keine gültige vollständige Gewichtung.")
    weights = np.maximum(weights, 0)
    weights /= weights.sum()
    if (weights > cap+1e-6).any():
        raise ValueError("Die Positionsgrenze wurde nicht eingehalten.")
    if method == "min_volatility_spread" and 1/(weights @ weights) < minimum_effective-1e-5:
        raise ValueError("Die Mindeststreuung wurde numerisch nicht eingehalten.")
    if method == "max_window_return" and float((means @ weights).min()) < float(floor.value)-1e-6:
        raise ValueError("Die Renditeuntergrenze der Zeitfenster wurde numerisch nicht eingehalten.")
    return weights


def return_cvar_curve(returns, cap, beta, selected_limit, selected_weights):
    from portman_v10.infrastructure.optimization_extensions import tail_allocation, empirical_cvar

    anchor = max(float(selected_limit), .001)
    points = []
    for limit in sorted({0., anchor*.5, anchor, min(1., anchor*1.5), min(1., anchor*2), float(selected_limit)}):
        point = {"limit_percent": limit*100, "selected": abs(limit-selected_limit) < 1e-12}
        try:
            weights = selected_weights if point["selected"] else tail_allocation(returns, "return_cvar", cap, beta, cvar_limit=limit)
            point.update(return_percent=float(returns.values.mean(axis=0) @ weights)*252*100,
                         cvar_percent=empirical_cvar(returns, weights, beta)*100, error=None)
        except ValueError as failure:
            point.update(return_percent=None, cvar_percent=None, error=str(failure))
        points.append(point)
    return points


def spread_curve(returns, covariance, cap, selected_minimum, selected_weights):
    import numpy as np

    points = []
    for minimum in sorted({*map(float, np.linspace(1, returns.shape[1], 6)), float(selected_minimum)}):
        point = {"minimum": minimum, "selected": abs(minimum-selected_minimum) < 1e-12}
        try:
            weights = selected_weights if point["selected"] else constrained_allocation(
                returns, covariance, "min_volatility_spread", cap, minimum)
            point.update(risk_percent=float(np.sqrt(max(0, weights @ covariance @ weights)))*100,
                         effective_positions=float(1/(weights @ weights)), error=None)
        except ValueError as failure:
            point.update(risk_percent=None, effective_positions=None, error=str(failure))
        points.append(point)
    return points
