"""Optionale PyPortfolioOpt-Analyse aus einer rein lokalen EUR-Kursmatrix."""
import hashlib
import json
from math import isfinite


def optimise(matrix, method="min_volatility", max_weight="1", current_ratios=None, options=None, include_frontier=True, include_budget_curve=False):
    if method not in METHODS:
        raise ValueError("Unbekannte Optimierungsmethode")
    symbols = matrix["instruments"]
    if not 2 <= len(symbols) <= 80:
        raise ValueError("Bitte 2 bis 80 unterschiedliche Wertpapiere wählen.")
    if len(matrix["dates"]) < 60:
        raise ValueError("Mindestens 60 gemeinsame bereinigte EUR-Kurstage erforderlich. Cache aktualisieren oder Zeitraum erweitern.")
    try:
        import numpy as np
        import pandas as pd
        from pypfopt import EfficientFrontier, EfficientSemivariance, EfficientCVaR, EfficientCDaR, HRPOpt, risk_models
        from importlib.metadata import version
    except ImportError as failure:
        raise ValueError("Analyseabhängigkeit fehlt. Im V10-Paket pip install -e '.[analysis]' ausführen.") from failure
    frame = pd.DataFrame([[float(value) for value in row] for row in matrix["values"]],
                         index=pd.to_datetime(matrix["dates"]), columns=symbols)
    if not np.isfinite(frame.values).all() or (frame <= 0).any().any():
        raise ValueError("Kursmatrix enthält ungültige Werte.")
    returns = frame.pct_change(fill_method=None).dropna()
    if not np.isfinite(returns.values).all():
        raise ValueError("Renditereihe enthält ungültige Werte.")
    if (returns.std() < 1e-12).any():
        raise ValueError("Mindestens eine Reihe hat keine messbare Schwankung.")
    covariance = risk_models.CovarianceShrinkage(frame).ledoit_wolf()
    mu = returns.mean() * 252
    options = options or {}
    def setting(key, default):
        value = float(options.get(key, default))
        if not isfinite(value):
            raise ValueError("Parameter müssen endlich sein")
        return value
    rf = setting("risk_free_rate", ".02")
    beta = setting("beta", ".95")
    if not .5 < beta < 1:
        raise ValueError("Konfidenzniveau muss über 50 und unter 100 Prozent liegen.")
    robustness = setting("robustness", "1")
    if not 0 <= robustness <= 10:
        raise ValueError("Unsicherheitsfaktor muss zwischen 0 und 10 liegen.")
    # Standardfehler der annualisierten Mittelrendite bei unabhängigen Tagesrenditen.
    uncertainty_scale = np.sqrt(252 / len(returns))
    ratio_target = setting("ratio_target", "0")
    if not -1 <= ratio_target <= 1:
        raise ValueError("Mindestziel für Sortino/Omega muss zwischen −100 und 100 Prozent p. a. liegen.")
    daily_target = ratio_target / 252
    turnover_limit = setting("turnover_limit", ".1")
    if not 0 <= turnover_limit <= 1:
        raise ValueError("Umschichtungsbudget muss zwischen 0 und 100 Prozent liegen.")
    half_life = setting("ewma_halflife", "63")
    if not 1 <= half_life <= 5000:
        raise ValueError("EWMA-Halbwertszeit muss zwischen 1 und 5000 Kurstagen liegen.")
    cvar_limit = setting("cvar_limit", ".01")
    if not 0 <= cvar_limit <= 1:
        raise ValueError("CVaR-Tageslimit muss zwischen 0 und 100 Prozent liegen.")
    minimum_effective = setting("minimum_effective", "2")
    if not 1 <= minimum_effective <= 80:
        raise ValueError("Die Mindestzahl effektiver Positionen muss zwischen 1 und 80 liegen.")
    from portman_v10.infrastructure.optimization_extensions import (
        ewma_model, tail_allocation, cvar_budget_curve, normalized_risk_budgets, tracking_cvar_curve, empirical_cvar,
    )
    from portman_v10.infrastructure.optimization_constraints import constrained_allocation, return_cvar_curve, spread_curve
    risk_budgets = normalized_risk_budgets(symbols, options.get("risk_budgets")) if method == "risk_budget" else None
    ewma = ewma_model(returns, half_life) if include_frontier or method == "ewma_min_volatility" else None
    window_models = []
    if (include_frontier or method in ("min_window_risk", "robust_cvar", "max_window_return")) and len(returns) >= 60:
        for indices in np.array_split(np.arange(len(returns)), 3):
            part = returns.iloc[indices]
            model = risk_models.CovarianceShrinkage(part, returns_data=True, frequency=252).ledoit_wolf()
            window_models.append({"first": part.index[0].date().isoformat(), "last": part.index[-1].date().isoformat(),
                                  "observations": len(part), "covariance": model.values.tolist()})
    cap = float(max_weight) if method != "hrp" else 1.0
    if not isfinite(cap) or not 0 < cap <= 1 or len(symbols) * cap < 1 - 1e-10:
        raise ValueError("Positionsgrenze ist mit der Anzahl der Wertpapiere nicht erfüllbar.")
    def frontier():
        return EfficientFrontier(mu, covariance, weight_bounds=(0, cap), solver="CLARABEL",
                                 solver_options={"tol_gap_abs":1e-10,"tol_gap_rel":1e-10,"tol_feas":1e-10})
    best = np.zeros(len(symbols))
    remaining = 1.0
    for index in np.argsort(-mu.values):
        best[index] = min(cap, remaining)
        remaining -= best[index]
    current = None
    if current_ratios is not None:
        try:
            current = np.array([current_ratios[symbol].numerator / current_ratios[symbol].denominator for symbol in symbols])
        except (KeyError, AttributeError, TypeError, ZeroDivisionError) as failure:
            raise ValueError("Ungültige Ist-Gewichtung") from failure
        if not np.isfinite(current).all() or (current < 0).any() or abs(current.sum() - 1) > 1e-6:
            raise ValueError("Ungültige Ist-Gewichtung")
    try:
        if method == "ewma_min_volatility":
            model = EfficientFrontier(mu, np.array(ewma["covariance"]), weight_bounds=(0, cap), solver="CLARABEL",
                                      solver_options={"tol_gap_abs":1e-10,"tol_gap_rel":1e-10,"tol_feas":1e-10})
            weights = model.min_volatility()
        elif method in ("min_volatility_spread", "max_window_return"):
            weights = dict(zip(symbols, constrained_allocation(returns, covariance.values, method, cap, minimum_effective)))
        elif method in ("kelly_cvar", "cvar_turnover", "tracking_cvar", "robust_cvar", "return_cvar"):
            allocation = tail_allocation(returns, method, cap, beta, cvar_limit=cvar_limit, current=current,
                                         budget=turnover_limit, covariance=covariance.values)
            weights = dict(zip(symbols, allocation))
        elif method in RATIO_METHODS:
            import cvxpy as cp

            if len(returns) > 5000:
                raise ValueError("Verhältnisoptimierung ist auf 5000 gemeinsame Tagesrenditen begrenzt. Zeitraum verkürzen.")
            if float(best @ mu.values) <= ratio_target + 1e-12:
                raise ValueError("Keine positive geschätzte Überschussrendite über dem Mindestziel erreichbar. Mindestziel senken oder Auswahl ändern.")
            # Homogene Transformation der positiven Überschussrendite durch das Verlustmaß.
            scaled = cp.Variable(len(symbols), nonneg=True)
            shortfall = cp.Variable(len(returns), nonneg=True)
            excess = returns.values - daily_target
            constraints = [scaled <= cap * cp.sum(scaled), shortfall >= -excess @ scaled]
            if method == "max_sortino":
                constraints += [cp.norm(shortfall, 2) * np.sqrt(252 / len(returns)) <= 1]
            else:
                constraints += [cp.sum(shortfall) / len(returns) <= .01]
            problem = cp.Problem(cp.Maximize(excess.mean(axis=0) @ scaled), constraints)
            problem.solve(solver="CLARABEL", tol_gap_abs=1e-10, tol_gap_rel=1e-10, tol_feas=1e-10)
            if problem.status in (cp.UNBOUNDED, cp.UNBOUNDED_INACCURATE):
                raise ValueError("Verhältnis nicht endlich: Das Mindestziel lässt sich historisch ohne Unterschreitung erreichen. Mindestziel oder Methode ändern.")
            if problem.status != cp.OPTIMAL or scaled.value is None or scaled.value.sum() <= 1e-12:
                raise ValueError("Kein endliches Verhältnis mit positiver Überschussrendite berechenbar. Mindestziel und Positionsgrenze prüfen.")
            allocation = np.asarray(scaled.value).ravel()
            weights = dict(zip(symbols, allocation / allocation.sum()))
        elif method in SCENARIO_METHODS or method in SPREAD_METHODS or method in GROWTH_METHODS or method in CONSTRAINED_METHODS:
            import cvxpy as cp

            variable = cp.Variable(len(symbols))
            constraints = [variable >= 0, variable <= cap, cp.sum(variable) == 1]
            if method in SCENARIO_METHODS and len(returns) > 5000:
                raise ValueError("Szenariooptimierung ist auf 5000 gemeinsame Tagesrenditen begrenzt. Zeitraum verkürzen.")
            if method == "min_window_risk":
                if not window_models:
                    raise ValueError("Drei Zeitfenster benötigen mindestens 61 gemeinsame Kurstage (60 Tagesrenditen).")
                worst = cp.Variable(nonneg=True)
                constraints += [cp.quad_form(variable, np.array(window["covariance"])) <= worst for window in window_models]
                objective = worst
            elif method == "return_turnover":
                if current is None:
                    raise ValueError("Diese Methode benötigt eine vollständig bewertete Ist-Auswahl mit positivem Depotwert.")
                constraints += [cp.norm1(variable-current)/2 <= turnover_limit]
                objective = -mu.values @ variable
            elif method in ("min_max_drawdown", "min_drawdown_rms"):
                path = cp.Variable(len(returns) + 1)
                constraints += [path[0] == 0, path[1:] >= 0, path[1:] >= path[:-1] - returns.values @ variable]
                if method == "min_drawdown_rms":
                    objective = cp.sum_squares(path[1:]) / len(returns)
                else:
                    maximum = cp.Variable(nonneg=True)
                    constraints += [path[1:] <= maximum]
                    objective = maximum
            elif method == "min_worst_day":
                objective = cp.max(-returns.values @ variable)
            elif method == "min_regret":
                objective = cp.max(returns.values.max(axis=1) - returns.values @ variable)
            elif method == "kelly":
                objective = -cp.sum(cp.log1p(returns.values @ variable)) / len(returns)
            elif method == "robust_return":
                eigenvalues, eigenvectors = np.linalg.eigh(covariance.values)
                root = np.sqrt(np.maximum(eigenvalues, 0))[:, None] * eigenvectors.T
                objective = -mu.values @ variable + robustness * uncertainty_scale * cp.norm(root @ variable, 2)
            elif method == "max_entropy_risk":
                target = setting("target_risk", ".15")
                if target <= 0:
                    raise ValueError("Risikoziel muss positiv sein")
                constraints += [cp.quad_form(variable, covariance.values) <= target**2]
                objective = -cp.sum(cp.entr(variable))
            elif method == "min_mad":
                objective = cp.norm1((returns.values - returns.values.mean(axis=0)) @ variable) / len(returns)
            elif method == "min_average_loss":
                objective = cp.sum(cp.pos(-returns.values @ variable)) / len(returns)
            elif method == "regularized_volatility":
                strength = setting("regularization", "1")
                if not 0 <= strength <= 1000:
                    raise ValueError("L2-Streuungsstärke muss zwischen 0 und 1000 liegen.")
                cov = covariance.values
                objective = cp.quad_form(variable, cov / np.mean(np.diag(cov))) + strength * cp.sum_squares(variable)
            else:
                target = setting("target_return", ".08")
                if target < 0 or target > float(best @ mu.values) + 1e-8:
                    raise ValueError("Zielrendite mit dieser Auswahl und Positionsgrenze nicht erreichbar.")
                constraints += [mu.values @ variable >= target]
                objective = -cp.sum(cp.entr(variable))
            problem = cp.Problem(cp.Minimize(objective), constraints)
            problem.solve(solver="CLARABEL", tol_gap_abs=1e-10, tol_gap_rel=1e-10, tol_feas=1e-10)
            if problem.status != cp.OPTIMAL or variable.value is None:
                if method == "return_turnover":
                    raise ValueError("Umschichtungsbudget und Positionsgrenze lassen keine zulässige Gewichtung zu.")
                raise ValueError("Keine zulässige Lösung. Zielrendite, Risikolimit und Positionsgrenze prüfen.")
            weights = dict(zip(symbols, np.asarray(variable.value).ravel()))
        elif method in ALLOCATION_METHODS:
            import cvxpy as cp

            cov = covariance.values
            sigma = np.sqrt(np.diag(cov))
            variable = cp.Variable(len(symbols))
            constraints = [variable >= 0]
            if method in ("risk_parity", "risk_budget", "max_diversification"):
                # Homogene Transformation: erst skaliert lösen, dann auf 100 % normieren.
                constraints += [variable <= cap * cp.sum(variable)]
                if method in ("risk_parity", "risk_budget"):
                    budgets = np.array(risk_budgets) if risk_budgets is not None else np.ones(len(symbols))/len(symbols)
                    objective = .5 * cp.quad_form(variable, cov / np.mean(np.diag(cov))) - budgets @ cp.log(variable)
                else:
                    constraints += [sigma @ variable == 1]
                    objective = cp.quad_form(variable, cov)
            else:
                constraints += [cp.sum(variable) == 1, variable <= cap]
                if method == "min_correlation":
                    objective = cp.quad_form(variable, cov / np.outer(sigma, sigma))
                else:
                    if current is None:
                        raise ValueError("Diese Methode benötigt eine vollständig bewertete Ist-Auswahl mit positivem Depotwert.")
                    if method == "tracking_return":
                        target = setting("target_return", ".08")
                        if target < 0 or target > float(best @ mu.values) + 1e-8:
                            raise ValueError("Zielrendite mit dieser Auswahl und Positionsgrenze nicht erreichbar.")
                        constraints += [mu.values @ variable >= target]
                        objective = cp.quad_form(variable - current, cov)
                    else:
                        target = setting("target_risk", ".15")
                        if target <= 0:
                            raise ValueError("Risikoziel muss positiv sein")
                        constraints += [cp.quad_form(variable, cov) <= target**2]
                        objective = cp.norm1(variable - current) / 2
            problem = cp.Problem(cp.Minimize(objective), constraints)
            problem.solve(solver="CLARABEL", tol_gap_abs=1e-10, tol_gap_rel=1e-10, tol_feas=1e-10)
            if problem.status != cp.OPTIMAL or variable.value is None:
                raise ValueError("Keine zulässige Lösung. Zielrendite, Risikolimit und Positionsgrenze prüfen.")
            allocation = np.asarray(variable.value).ravel()
            if method in ("risk_parity", "risk_budget", "max_diversification"):
                allocation /= allocation.sum()
            weights = dict(zip(symbols, allocation))
        elif method in LOSS_METHODS:
            if len(returns) > 5000:
                raise ValueError("Verlustoptimierung ist auf 5000 gemeinsame Tagesrenditen begrenzt. Zeitraum verkürzen.")
            model_class = LOSS_METHODS[method]
            classes = {"semivariance": EfficientSemivariance, "cvar": EfficientCVaR, "cdar": EfficientCDaR}
            extra = {"frequency": 252, "benchmark": 0} if model_class == "semivariance" else {"beta": beta}
            model = classes[model_class](mu, returns, weight_bounds=(0, cap), solver="CLARABEL", **extra)
            if method.endswith("_return"):
                target = setting("target_return", ".08")
                if target < 0 or target > float(best @ mu.values) + 1e-8:
                    raise ValueError("Zielrendite mit dieser Auswahl und Positionsgrenze nicht erreichbar.")
                weights = model.efficient_return(target)
            else:
                weights = getattr(model, "min_" + model_class)()
        elif method == "hrp":
            weights = HRPOpt(returns=returns).optimize()
        elif method == "equal_weight":
            weights = dict(zip(symbols, np.ones(len(symbols)) / len(symbols)))
        elif method == "inverse_volatility":
            inverse = 1 / np.sqrt(np.diag(covariance))
            allocation = np.zeros(len(symbols))
            free = np.ones(len(symbols), dtype=bool)
            while free.any():
                proposal = inverse[free] / inverse[free].sum() * (1 - allocation.sum())
                capped = proposal > cap
                indices = np.flatnonzero(free)
                if not capped.any():
                    allocation[indices] = proposal
                    break
                allocation[indices[capped]] = cap
                free[indices[capped]] = False
            weights = dict(zip(symbols, allocation))
        elif method == "max_return":
            weights = dict(zip(symbols, best))
        elif method == "max_sharpe":
            if float(mu.max()) <= rf:
                raise ValueError("Keine geschätzte Rendite über dem risikofreien Zins. Andere Methode oder Zins wählen.")
            weights = frontier().max_sharpe(risk_free_rate=rf)
        elif method == "efficient_return":
            target = setting("target_return", ".08")
            if target < 0 or target > float(best @ mu.values) + 1e-8:
                raise ValueError("Zielrendite mit dieser Auswahl und Positionsgrenze nicht erreichbar.")
            weights = frontier().efficient_return(target)
        elif method == "efficient_risk":
            target = setting("target_risk", ".15")
            if target <= 0:
                raise ValueError("Risikoziel muss positiv sein")
            weights = frontier().efficient_risk(target)
        elif method == "max_utility":
            aversion = setting("risk_aversion", "1")
            if aversion <= 0:
                raise ValueError("Risikoaversion muss positiv sein")
            weights = frontier().max_quadratic_utility(risk_aversion=aversion)
        else:
            weights = frontier().min_volatility()
    except ValueError:
        raise
    except Exception as failure:
        raise ValueError("Keine zulässige Lösung. Zielrendite, Risikolimit und Positionsgrenze prüfen.") from failure
    array = np.array([weights[symbol] for symbol in symbols])
    if not np.isfinite(array).all() or (array < -1e-6).any() or abs(array.sum() - 1) > 1e-5:
        raise ValueError("Optimierer lieferte keine gültige vollständige Gewichtung.")
    if (array > cap + 1e-6).any():
        raise ValueError("Die Positionsgrenze wurde nicht eingehalten.")
    array = np.maximum(array, 0)
    array /= array.sum()
    weights = dict(zip(symbols, array))
    current_volatility = None
    if current is not None:
        current_volatility = f"{np.sqrt(current @ covariance.values @ current) * 100:.2f}"
    def volatility(vector):
        return f"{np.sqrt(vector @ covariance.values @ vector) * 100:.2f}"
    def metrics(vector, label):
        risk = float(np.sqrt(vector @ covariance.values @ vector))
        ret = float(vector @ mu.values)
        daily = returns.values @ vector
        shortfall = np.maximum(daily_target-daily, 0)
        target_downside = float(np.sqrt(np.mean(shortfall**2) * 252))
        mean_shortfall = float(shortfall.mean())
        # Exakter empirischer Expected Shortfall mit anteiligem Randbeobachtungstag.
        def tail_mean(losses):
            ordered = np.sort(losses)[::-1]
            mass = (1 - beta) * len(ordered)
            count = int(mass)
            return (ordered[:count].sum() + (mass - count) * ordered[count]) / mass
        cumulative = np.r_[0., np.cumsum(daily)]
        drawdown = (np.maximum.accumulate(cumulative) - cumulative)[1:]
        return {"label": label, "risk": risk * 100, "return": ret * 100,
                "diversification": float(vector @ np.sqrt(np.diag(covariance)) / risk) if risk > 1e-12 else None,
                "effective_positions": float(1 / (vector @ vector)),
                "weight_entropy": float(-np.sum(vector[vector > 0] * np.log(vector[vector > 0])) / np.log(len(symbols)) * 100),
                "turnover": float(np.abs(vector - current).sum() * 50) if current is not None else None,
                "tracking_error": float(np.sqrt(max(0, (vector-current) @ covariance.values @ (vector-current))) * 100) if current is not None else None,
                "downside": float(np.sqrt(np.mean(np.minimum(daily, 0)**2) * 252) * 100),
                "cvar": float(tail_mean(-daily) * 100), "cdar": float(tail_mean(drawdown) * 100),
                "mad": float(np.mean(np.abs(daily - daily.mean())) * 100),
                "average_loss": float(np.mean(np.maximum(-daily, 0)) * 100),
                "max_drawdown": float(drawdown.max() * 100),
                "drawdown_rms": float(np.sqrt(np.mean(drawdown**2)) * 100),
                "worst_day": float(-daily.min() * 100),
                "log_growth": float(np.log1p(daily).mean() * 252 * 100) if (daily > -1).all() else None,
                "mean_uncertainty": float(risk * uncertainty_scale * 100),
                "cautious_return": float((ret - robustness * risk * uncertainty_scale) * 100),
                "sortino": float((ret-ratio_target)/target_downside) if target_downside > 1e-12 else None,
                "omega": float(np.maximum(daily-daily_target, 0).mean()/mean_shortfall) if mean_shortfall > 1e-12 else None,
                "max_regret": float(max(0, np.max(returns.values.max(axis=1)-daily)) * 100),
                "target_downside_percent": target_downside * 100, "below_target_days": int((daily < daily_target).sum()),
                "window_risks": [float(np.sqrt(max(0, vector @ np.array(window["covariance"]) @ vector))*100) for window in window_models],
                "window_cvars": [empirical_cvar(returns.iloc[indices], vector, beta)*100
                                 for indices in np.array_split(np.arange(len(returns)), 3)] if window_models else [],
                "window_returns": [float(returns.iloc[indices].values.mean(axis=0) @ vector)*252*100
                                   for indices in np.array_split(np.arange(len(returns)), 3)] if window_models else [],
                "ewma_risk": float(np.sqrt(max(0, vector @ np.array(ewma["covariance"]) @ vector))*100) if ewma else None,
                "return_percent": f"{ret*100:.2f}", "risk_percent": f"{risk*100:.2f}",
                "sharpe": f"{(ret-rf)/risk:.2f}" if risk > 1e-12 else None}
    target_metrics = metrics(array, "Optimierte Auswahl")
    if method in ("return_turnover", "cvar_turnover") and target_metrics["turnover"] > turnover_limit*100 + 1e-4:
        raise ValueError("Das Umschichtungsbudget wurde nicht eingehalten.")
    if method in RATIO_METHODS and (target_metrics["sortino" if method == "max_sortino" else "omega"] is None or target_metrics["return"] <= ratio_target*100):
        raise ValueError("Kein endliches Verhältnis mit positiver Überschussrendite berechenbar. Mindestziel oder Methode ändern.")
    if method in ("kelly", "kelly_cvar") and target_metrics["log_growth"] is None:
        raise ValueError("Für diese Auswahl ist kein endliches logarithmisches Wachstum berechenbar.")
    if method in ("kelly_cvar", "tracking_cvar", "return_cvar") and target_metrics["cvar"] > cvar_limit*100 + 1e-4:
        raise ValueError("Das CVaR-Tageslimit wurde nicht eingehalten.")
    if method == "min_volatility_spread" and target_metrics["effective_positions"] < minimum_effective-1e-5:
        raise ValueError("Die Mindeststreuung wurde nicht eingehalten.")
    if method in ("efficient_risk", "min_turnover", "max_entropy_risk") and target_metrics["risk"] > setting("target_risk", ".15")*100 + 1e-4:
        raise ValueError("Das Risikolimit ist mit der Auswahl nicht erreichbar.")
    if method in ("efficient_return", "semivariance_return", "cvar_return", "cdar_return", "tracking_return", "max_entropy_return") and target_metrics["return"] < setting("target_return", ".08")*100 - 1e-4:
        raise ValueError("Die Zielrendite wurde nicht erreicht.")
    points = [target_metrics, metrics(np.ones(len(symbols))/len(symbols), "Gleichgewichtung")]
    if current_ratios is not None:
        points.append(metrics(current, "Ist-Auswahl"))
    minimum = np.array(list(frontier().min_volatility().values()))
    curve = [metrics(minimum, "Minimum-Volatilität")]
    lower, upper = float(minimum @ mu.values), float(best @ mu.values)
    if include_frontier and upper > lower + 1e-8:
        for target in np.linspace(lower, upper, 12)[1:]:
            try:
                candidate = frontier().efficient_return(float(target - 1e-10))
                vector = np.array([candidate[symbol] for symbol in symbols])
                curve.append(metrics(vector, "Effizienzkurve"))
            except Exception:
                continue
    fingerprint = hashlib.sha256(json.dumps(matrix, default=str, sort_keys=True).encode()).hexdigest()
    variance = float(array @ covariance.values @ array)
    contributions = array * (covariance.values @ array) / variance * 100 if variance > 1e-24 else None
    budget_curve = (cvar_budget_curve(returns, cap, beta, current, turnover_limit, array)
                    if method == "cvar_turnover" and (include_frontier or include_budget_curve) else [])
    tracking_curve = (tracking_cvar_curve(returns, cap, beta, current, covariance.values, cvar_limit, array)
                      if method == "tracking_cvar" and (include_frontier or include_budget_curve) else [])
    return_curve = (return_cvar_curve(returns, cap, beta, cvar_limit, array)
                    if method == "return_cvar" and (include_frontier or include_budget_curve) else [])
    concentration_curve = (spread_curve(returns, covariance.values, cap, minimum_effective, array)
                           if method == "min_volatility_spread" and (include_frontier or include_budget_curve) else [])
    history = []
    if include_frontier:
        history_vectors = [("Optimierte Auswahl", array), ("Gleichgewichtung", np.ones(len(symbols))/len(symbols))]
        if current is not None:
            history_vectors.append(("Ist-Auswahl", current))
        for label, vector in history_vectors:
            cumulative = np.r_[0., np.cumsum(returns.values @ vector)]
            drawdown = (np.maximum.accumulate(cumulative) - cumulative) * 100
            # Nur die Anzeige verdichten; je Abschnitt bleiben Tief- und Höchstwert erhalten.
            indices = {0, len(drawdown)-1}
            for bucket in np.array_split(np.arange(len(drawdown)), min(200, len(drawdown))):
                indices.update((int(bucket[np.argmin(drawdown[bucket])]), int(bucket[np.argmax(drawdown[bucket])])))
            history.append({"label": label, "points": [{"index": i, "date": matrix["dates"][i], "value": float(drawdown[i])} for i in sorted(indices)]})
    return {"method": method, "weights": [{"isin": symbol, "percent": f"{float(weights[symbol]) * 100:.2f}", "weight": f"{float(weights[symbol]):.17f}"} for symbol in symbols],
            "risk_contributions": [{"isin": symbol, "weight": float(array[i])*100,
                                    "risk_percent": float(contributions[i]) if contributions is not None else None} for i, symbol in enumerate(symbols)],
            "volatility_percent": volatility(array), "current_volatility_percent": current_volatility, "equal_weight_volatility_percent": volatility(np.ones(len(symbols))/len(symbols)),
            "observations": len(frame), "first": matrix["dates"][0], "last": matrix["dates"][-1],
            "fingerprint": fingerprint, "library_version": version("PyPortfolioOpt"), "coverage": matrix["coverage"],
            "provider": matrix["provider"], "annualisation": 252, "metrics": points, "frontier": curve,
            "drawdown_history": history, "history_observations": len(frame),
            "window_models": window_models,
            "ewma_model": ewma, "cvar_budget_curve": budget_curve,
            "tracking_cvar_curve": tracking_curve,
            "return_cvar_curve": return_curve, "spread_curve": concentration_curve,
            "spread_reference_weights": [{"isin": symbol, "standard": float(minimum[i])*100, "spread": float(array[i])*100,
                                           "current": float(current[i])*100 if current is not None else None}
                                          for i, symbol in enumerate(symbols)] if method == "min_volatility_spread" else [],
            "risk_budget_targets": [{"isin": symbol, "target": value*100} for symbol, value in zip(symbols, risk_budgets)] if risk_budgets else [],
            "ewma_reference_weights": [{"isin": symbol, "standard": float(minimum[i])*100, "ewma": float(array[i])*100}
                                       for i, symbol in enumerate(symbols)] if method == "ewma_min_volatility" else [],
            "parameters": {"risk_free_rate": rf, "max_weight": cap, "beta": beta,
                           "robustness": robustness,
                           "ratio_target": ratio_target,
                           "turnover_limit": turnover_limit,
                           "ewma_halflife": half_life, "cvar_limit": cvar_limit, "minimum_effective": minimum_effective,
                           **({"regularization": strength} if method == "regularized_volatility" else {}), **options},
            "tail_confidence_percent": f"{beta*100:g}", "tail_observations": (1-beta)*len(returns),
            "ratio_target_percent": f"{ratio_target*100:g}",
            "return_model": "Arithmetischer Mittelwert historischer Tagesrenditen × 252"}


LOSS_METHODS = {"min_semivariance": "semivariance", "semivariance_return": "semivariance",
                "min_cvar": "cvar", "cvar_return": "cvar", "min_cdar": "cdar", "cdar_return": "cdar"}
ALLOCATION_METHODS = ("risk_parity", "max_diversification", "min_correlation", "tracking_return", "min_turnover", "risk_budget")
SCENARIO_METHODS = ("min_max_drawdown", "min_mad", "min_average_loss", "min_drawdown_rms", "min_worst_day", "kelly", "min_regret")
SPREAD_METHODS = ("regularized_volatility", "max_entropy_return")
GROWTH_METHODS = ("robust_return", "max_entropy_risk")
RATIO_METHODS = ("max_sortino", "max_omega")
CONSTRAINED_METHODS = ("min_window_risk", "return_turnover")
EXTENDED_METHODS = ("ewma_min_volatility", "kelly_cvar", "cvar_turnover", "tracking_cvar", "robust_cvar",
                    "return_cvar", "min_volatility_spread", "max_window_return")
METHODS = ("min_volatility", "hrp", "max_sharpe", "efficient_return", "efficient_risk", "max_utility", "equal_weight", "inverse_volatility", "max_return", *LOSS_METHODS, *ALLOCATION_METHODS, *SCENARIO_METHODS, *SPREAD_METHODS, *GROWTH_METHODS, *RATIO_METHODS, *CONSTRAINED_METHODS, *EXTENDED_METHODS)


def compare_methods(matrix, max_weight="1", current_ratios=None, options=None):
    """Alle Methoden auf derselben Matrix; unerreichbare Einzelziele bleiben sichtbar."""
    results, failures, base = [], [], None
    for method in METHODS:
        try:
            result = optimise(matrix, method, max_weight, current_ratios, options, include_frontier=base is None, include_budget_curve=True)
        except ValueError as failure:
            failures.append({"method": method, "error": str(failure)})
            continue
        if base is None:
            base = result
        if result["cvar_budget_curve"]:
            base["cvar_budget_curve"] = result["cvar_budget_curve"]
        if result["ewma_reference_weights"]:
            base["ewma_reference_weights"] = result["ewma_reference_weights"]
        if result["tracking_cvar_curve"]:
            base["tracking_cvar_curve"] = result["tracking_cvar_curve"]
        if result["risk_budget_targets"]:
            base["risk_budget_targets"] = result["risk_budget_targets"]
            base["risk_budget_contributions"] = result["risk_contributions"]
        for key in ("return_cvar_curve", "spread_curve", "spread_reference_weights"):
            if result[key]:
                base[key] = result[key]
        results.append({"method": method, "metrics": result["metrics"][0], "weights": result["weights"]})
    if base is None:
        raise ValueError(failures[0]["error"] if failures else "Keine Methode konnte berechnet werden.")
    base["method_comparison"] = results
    base["method_failures"] = failures
    if base["window_models"]:
        import numpy as np
        import pandas as pd
        from portman_v10.infrastructure.optimization_extensions import empirical_cvar
        returns = pd.DataFrame(matrix["values"], dtype=float).pct_change(fill_method=None).dropna()
        for entry in results:
            vector = np.array([float(row["weight"]) for row in entry["weights"]])
            entry["metrics"]["window_risks"] = [float(np.sqrt(max(0, vector @ np.array(window["covariance"]) @ vector))*100)
                                                 for window in base["window_models"]]
            entry["metrics"]["window_cvars"] = [empirical_cvar(returns.iloc[indices], vector, float(base["parameters"]["beta"]))*100
                                                 for indices in np.array_split(np.arange(len(returns)), 3)]
            entry["metrics"]["window_returns"] = [float(returns.iloc[indices].values.mean(axis=0) @ vector)*252*100
                                                   for indices in np.array_split(np.arange(len(returns)), 3)]
    if base["ewma_model"]:
        import numpy as np
        ewma_covariance = np.array(base["ewma_model"]["covariance"])
        for entry in results:
            vector = np.array([float(row["weight"]) for row in entry["weights"]])
            entry["metrics"]["ewma_risk"] = float(np.sqrt(max(0, vector @ ewma_covariance @ vector))*100)
    base["frontier_metrics"] = [{**entry["metrics"], "label": entry["method"]} for entry in results]
    base["frontier_metrics"] += [row for row in base["metrics"] if row["label"] != "Optimierte Auswahl"]
    return base
