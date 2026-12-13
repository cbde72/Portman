from datetime import date, timedelta
from decimal import Decimal
from math import exp, sin, cos
import unittest

from portman_v10.infrastructure.portfolio_optimizer import optimise


def matrix():
    days = [(date(2025,1,1) + timedelta(days=n)).isoformat() for n in range(120)]
    values = [(Decimal(str(100 * exp(.001*n + .02*sin(n/4)))),
               Decimal(str(100 * exp(.0003*n + .008*cos(n/7))))) for n in range(120)]
    return {"instruments": ("A", "B"), "dates": days, "values": values,
            "provider": "synthetic", "currency": "EUR", "basis": "adjusted", "coverage": {}}


class PortfolioOptimizerTests(unittest.TestCase):
    def test_both_methods_return_finite_full_long_only_weights(self):
        for method in ("min_volatility", "hrp"):
            result = optimise(matrix(), method)
            weights = [float(row["percent"]) for row in result["weights"]]
            self.assertAlmostEqual(sum(weights), 100, delta=.02)
            self.assertTrue(all(0 <= weight <= 100 for weight in weights))
            self.assertGreater(float(result["volatility_percent"]), 0)
            if method == "min_volatility":
                self.assertLessEqual(float(result["volatility_percent"]), float(result["equal_weight_volatility_percent"]) + .01)

    def test_cap_is_respected_and_impossible_cap_rejected(self):
        result = optimise(matrix(), "min_volatility", ".5")
        self.assertTrue(all(abs(float(row["percent"]) - 50) < .02 for row in result["weights"]))
        with self.assertRaises(ValueError):
            optimise(matrix(), "min_volatility", ".4")

    def test_short_history_and_constant_prices_rejected(self):
        data = matrix()
        data["dates"] = data["dates"][:10]
        data["values"] = data["values"][:10]
        with self.assertRaises(ValueError):
            optimise(data)
        data = matrix()
        data["values"] = [(Decimal(1), Decimal(1)) for _ in data["dates"]]
        with self.assertRaises(ValueError):
            optimise(data)

    def test_current_risk_uses_supplied_weights_and_same_covariance(self):
        from portman_v10.domain.rational import RationalAmount as R
        result=optimise(matrix(),current_ratios={"A":R(1,2),"B":R(1,2)})
        self.assertEqual(result["current_volatility_percent"],result["equal_weight_volatility_percent"])
        self.assertTrue(all("weight" in row for row in result["weights"]))

    def test_additional_methods_and_frontier(self):
        for method in ["max_sharpe","efficient_return","efficient_risk","max_utility","equal_weight","inverse_volatility","max_return"]:
            with self.subTest(method=method):
                result=optimise(matrix(),method,".8",options={"target_return":".1","target_risk":".3","risk_free_rate":".01","risk_aversion":"3"})
                self.assertAlmostEqual(sum(float(row["percent"]) for row in result["weights"]),100,delta=.02)
                self.assertTrue(all(float(row["percent"])<=80.01 for row in result["weights"]))
                self.assertGreaterEqual(len(result["frontier"]),2)
                self.assertEqual(len(result["metrics"]),2)
                if method=="efficient_return":
                    self.assertGreaterEqual(result["metrics"][0]["return"],10-1e-4)
                if method=="efficient_risk":
                    self.assertLessEqual(result["metrics"][0]["risk"],30+1e-4)

    def test_impossible_targets_rejected(self):
        for method,options in [("efficient_return",{"target_return":"100"}), ("efficient_risk",{"target_risk":".000001"}),
                               ("max_sharpe",{"risk_free_rate":"100"}), ("max_utility",{"risk_aversion":"0"})]:
            with self.subTest(method=method), self.assertRaises(ValueError):
                optimise(matrix(),method,options=options)

    def test_batch_keeps_feasible_methods_when_target_is_impossible(self):
        from portman_v10.infrastructure.portfolio_optimizer import compare_methods
        result=compare_methods(matrix(),".8",options={"target_return":"100"})
        self.assertTrue(any(row["method"]=="efficient_return" for row in result["method_failures"]))
        self.assertTrue(any(row["method"]=="hrp" for row in result["method_comparison"]))
        self.assertGreaterEqual(len(result["frontier_metrics"]),7)

    def test_loss_methods_minimize_their_own_risk_and_respect_caps(self):
        for family, metric in [("semivariance", "downside"), ("cvar", "cvar"), ("cdar", "cdar")]:
            for method in ("min_" + family, family + "_return"):
                with self.subTest(method=method):
                    result = optimise(matrix(), method, ".8", options={"target_return": ".1"})
                    self.assertAlmostEqual(sum(float(row["weight"]) for row in result["weights"]), 1)
                    self.assertTrue(all(0 <= float(row["weight"]) <= .800001 for row in result["weights"]))
                    if method.startswith("min_"):
                        self.assertLessEqual(result["metrics"][0][metric], result["metrics"][1][metric] + .001)
                    else:
                        self.assertGreaterEqual(result["metrics"][0]["return"], 10 - 1e-4)

    def test_fractional_tail_metrics_and_additive_drawdown(self):
        data = matrix()
        result = optimise(data, "equal_weight", options={"beta": ".975"})
        daily = [sum(float(data["values"][i][j]) / float(data["values"][i-1][j]) - 1 for j in range(2))/2
                 for i in range(1, len(data["values"]))]
        # 119 Tagesrenditen: schlechtester 2,5%-Anteil = 2 ganze + 0,975 Randtag.
        def worst_tail(values):
            worst = sorted(values, reverse=True)
            return (worst[0] + worst[1] + .975 * worst[2]) / 2.975 * 100
        cumulative = peak = 0
        drawdowns = []
        for value in daily:
            cumulative += value
            peak = max(peak, cumulative)
            drawdowns.append(peak - cumulative)
        metrics = result["metrics"][0]
        self.assertAlmostEqual(metrics["cvar"], worst_tail([-value for value in daily]))
        self.assertAlmostEqual(metrics["cdar"], worst_tail(drawdowns))
        self.assertAlmostEqual(metrics["downside"], (sum(min(value, 0)**2 for value in daily)/len(daily)*252)**.5*100)
        self.assertAlmostEqual(result["tail_observations"], 2.975)

    def test_loss_targets_and_confidence_validation(self):
        for method in ("semivariance_return", "cvar_return", "cdar_return"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "nicht erreichbar"):
                optimise(matrix(), method, options={"target_return": "100"})
        for beta in (".5", "1", "nan"):
            with self.subTest(beta=beta), self.assertRaises(ValueError):
                optimise(matrix(), "min_cvar", options={"beta": beta})

    def test_comparison_contains_all_forty_four_methods(self):
        from portman_v10.infrastructure.portfolio_optimizer import compare_methods, METHODS
        from portman_v10.domain.rational import RationalAmount as R
        result = compare_methods(matrix(), ".8", current_ratios={"A": R(1,2), "B": R(1,2)},
                                 options={"target_return": ".1", "target_risk": ".3", "risk_budgets":{"A":"3", "B":"1"}})
        self.assertEqual(len(METHODS), 44)
        self.assertFalse(result["method_failures"])
        self.assertEqual({row["method"] for row in result["method_comparison"]}, set(METHODS))
        self.assertEqual([row["target"] for row in result["risk_budget_targets"]], [75,25])
        self.assertAlmostEqual(result["risk_budget_contributions"][0]["risk_percent"], 75, delta=.01)
        self.assertTrue(all(len(row["metrics"]["window_cvars"]) == 3 for row in result["method_comparison"]))
        self.assertTrue(all(len(row["metrics"]["window_returns"]) == 3 for row in result["method_comparison"]))
        self.assertTrue(result["return_cvar_curve"])
        self.assertTrue(result["spread_curve"])
        self.assertTrue(result["spread_reference_weights"])
        tracking = next(row for row in result["method_comparison"] if row["method"] == "tracking_cvar")
        chosen = next(point for point in result["tracking_cvar_curve"] if point["selected"])
        self.assertAlmostEqual(chosen["turnover_percent"], tracking["metrics"]["turnover"])

    def test_risk_parity_equalizes_contributions_without_binding_cap(self):
        result = optimise(matrix(), "risk_parity")
        self.assertAlmostEqual(sum(row["risk_percent"] for row in result["risk_contributions"]), 100)
        for row in result["risk_contributions"]:
            self.assertAlmostEqual(row["risk_percent"], 50, delta=.01)
        capped = optimise(matrix(), "risk_parity", ".5")
        self.assertTrue(all(abs(float(row["weight"])-.5) < 1e-6 for row in capped["weights"]))

    def test_diversification_maximum_and_correlation_allocation(self):
        result = optimise(matrix(), "max_diversification", ".8")
        self.assertGreaterEqual(result["metrics"][0]["diversification"], result["metrics"][1]["diversification"] - 1e-6)
        self.assertTrue(all(float(row["weight"]) <= .800001 for row in result["weights"]))
        correlation = optimise(matrix(), "min_correlation", ".8")
        # Bei zwei standardisierten Reihen liegt das symmetrische Minimum bei 50/50.
        for row in correlation["weights"]:
            self.assertAlmostEqual(float(row["weight"]), .5, delta=1e-6)

    def test_rebalancing_methods_keep_feasible_current_and_meet_new_targets(self):
        from portman_v10.domain.rational import RationalAmount as R
        ratios = {"A": R(7,10), "B": R(3,10)}
        for method in ("tracking_return", "min_turnover"):
            unchanged = optimise(matrix(), method, ".8", ratios, {"target_return": ".1", "target_risk": ".1"})
            self.assertAlmostEqual(unchanged["metrics"][0]["turnover"], 0, delta=1e-4)
            self.assertAlmostEqual(unchanged["metrics"][0]["tracking_error"], 0, delta=1e-4)
        tracking = optimise(matrix(), "tracking_return", ".8", ratios, {"target_return": ".17"})
        self.assertGreaterEqual(tracking["metrics"][0]["return"], 17 - 1e-4)
        self.assertGreater(tracking["metrics"][0]["turnover"], 0)
        turnover = optimise(matrix(), "min_turnover", ".8", ratios, {"target_risk": ".025"})
        self.assertLessEqual(turnover["metrics"][0]["risk"], 2.5 + 1e-4)
        # Bei zwei Positionen ist das kleinste nötige Umschichten genau an der Risikogrenze.
        self.assertAlmostEqual(turnover["metrics"][0]["risk"], 2.5, delta=1e-4)
        target_a = float(turnover["weights"][0]["weight"])
        self.assertAlmostEqual(turnover["metrics"][0]["turnover"], (.7-target_a)*100)

    def test_depot_methods_fail_explicitly_without_valuation_or_with_impossible_targets(self):
        from portman_v10.domain.rational import RationalAmount as R
        from portman_v10.infrastructure.portfolio_optimizer import compare_methods
        for method in ("tracking_return", "min_turnover", "return_turnover", "cvar_turnover", "tracking_cvar"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "bewertete Ist-Auswahl"):
                optimise(matrix(), method)
        for method, options in [("tracking_return", {"target_return": "100"}), ("min_turnover", {"target_risk": ".000001"})]:
            with self.subTest(method=method), self.assertRaises(ValueError):
                optimise(matrix(), method, current_ratios={"A": R(1,2), "B": R(1,2)}, options=options)
        result = compare_methods(matrix(), options={"target_return": ".1", "target_risk": ".3"})
        self.assertEqual({row["method"] for row in result["method_failures"]}, {"tracking_return", "min_turnover", "return_turnover", "cvar_turnover", "tracking_cvar"})

    def test_current_relative_metrics_use_same_covariance_and_half_l1_change(self):
        from portman_v10.domain.rational import RationalAmount as R
        result = optimise(matrix(), "equal_weight", current_ratios={"A": R(7,10), "B": R(3,10)})
        target, equal, current = result["metrics"]
        self.assertAlmostEqual(target["turnover"], 20)
        self.assertEqual(target["tracking_error"], equal["tracking_error"])
        self.assertAlmostEqual(current["turnover"], 0)
        self.assertAlmostEqual(current["tracking_error"], 0)
        self.assertAlmostEqual(target["effective_positions"], 2)

    def test_risk_contributions_preserve_negative_hedging_effects(self):
        # Die Kursreihen bewegen sich fast gegenläufig; eine kleine Position mindert Risiko.
        from unittest.mock import patch
        import pandas as pd
        covariance = pd.DataFrame([[.04, -.015], [-.015, .01]], index=["A", "B"], columns=["A", "B"])
        with patch("pypfopt.risk_models.CovarianceShrinkage.ledoit_wolf", return_value=covariance):
            result = optimise(matrix(), "max_return", ".8", include_frontier=False)
        contributions = result["risk_contributions"]
        self.assertAlmostEqual(sum(row["risk_percent"] for row in contributions), 100)
        self.assertLess(contributions[1]["risk_percent"], 0)

    def test_new_scenario_objectives_match_empirical_metrics_and_grid_minima(self):
        import numpy as np
        data = matrix()
        prices = np.array(data["values"], dtype=float)
        daily = prices[1:] / prices[:-1] - 1
        def loss(vector, metric):
            series = daily @ vector
            if metric == "mad":
                return np.abs(series-series.mean()).mean()*100
            if metric == "average_loss":
                return np.maximum(-series, 0).mean()*100
            accumulated = np.r_[0., series.cumsum()]
            return (np.maximum.accumulate(accumulated)-accumulated).max()*100
        for method, metric in [("min_max_drawdown", "max_drawdown"), ("min_mad", "mad"), ("min_average_loss", "average_loss")]:
            with self.subTest(method=method):
                result = optimise(data, method, ".8", include_frontier=False)
                weights = np.array([float(row["weight"]) for row in result["weights"]])
                observed = result["metrics"][0][metric]
                self.assertAlmostEqual(observed, loss(weights, metric), places=8)
                candidates = [loss([weight, 1-weight], metric) for weight in np.linspace(.2, .8, 61)]
                self.assertLessEqual(observed, min(candidates) + 1e-5)
                self.assertAlmostEqual(weights.sum(), 1)
                self.assertTrue((weights <= .800001).all())

    def test_l2_strength_moves_weights_towards_equal_and_zero_preserves_minimum(self):
        plain = optimise(matrix(), "min_volatility", include_frontier=False)
        zero = optimise(matrix(), "regularized_volatility", options={"regularization":"0"}, include_frontier=False)
        strong = optimise(matrix(), "regularized_volatility", options={"regularization":"1000"}, include_frontier=False)
        for left, right in zip(plain["weights"], zero["weights"]):
            self.assertAlmostEqual(float(left["weight"]), float(right["weight"]), delta=1e-5)
        self.assertGreater(strong["metrics"][0]["effective_positions"], zero["metrics"][0]["effective_positions"])
        self.assertGreater(strong["metrics"][0]["weight_entropy"], 99.9)
        self.assertAlmostEqual(strong["metrics"][1]["weight_entropy"], 100)
        for strength in ("-1", "1001", "nan"):
            with self.subTest(strength=strength), self.assertRaises(ValueError):
                optimise(matrix(), "regularized_volatility", options={"regularization":strength})

    def test_entropy_is_equal_when_feasible_and_meets_higher_target(self):
        equal = optimise(matrix(), "max_entropy_return", options={"target_return":".1"}, include_frontier=False)
        self.assertAlmostEqual(equal["metrics"][0]["weight_entropy"], 100, delta=1e-5)
        result = optimise(matrix(), "max_entropy_return", ".8", options={"target_return":".17"}, include_frontier=False)
        self.assertAlmostEqual(result["metrics"][0]["return"], 17, delta=1e-4)
        self.assertTrue(all(float(row["weight"]) <= .800001 for row in result["weights"]))
        with self.assertRaisesRegex(ValueError, "nicht erreichbar"):
            optimise(matrix(), "max_entropy_return", options={"target_return":"100"})

    def test_drawdown_history_preserves_endpoints_and_maximum_when_reduced(self):
        data = matrix()
        count = 1201
        data["dates"] = [(date(2020,1,1) + timedelta(days=n)).isoformat() for n in range(count)]
        data["values"] = [(100*exp(.0001*n+.02*sin(n/4)), 100*exp(.0002*n+.01*cos(n/7))) for n in range(count)]
        result = optimise(data, "equal_weight")
        self.assertEqual(result["history_observations"], count)
        self.assertEqual(len(result["drawdown_history"]), 2)
        for row, metrics in zip(result["drawdown_history"], result["metrics"]):
            points = row["points"]
            self.assertLessEqual(len(points), 402)
            self.assertEqual(points[0], {"index":0, "date":data["dates"][0], "value":0})
            self.assertEqual(points[-1]["index"], count-1)
            self.assertEqual([point["index"] for point in points], sorted({point["index"] for point in points}))
            self.assertAlmostEqual(max(point["value"] for point in points), metrics["max_drawdown"])

    def test_scenario_size_limit_is_explicit(self):
        data = matrix()
        count = 5002
        data["dates"] = [(date(2000,1,1)+timedelta(days=n)).isoformat() for n in range(count)]
        data["values"] = [(100*exp(.02*sin(n/4)), 100*exp(.01*cos(n/7))) for n in range(count)]
        for method in ("min_max_drawdown", "min_mad", "min_average_loss", "min_drawdown_rms", "min_worst_day", "kelly", "min_regret", "max_sortino", "max_omega"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "5000"):
                optimise(data, method, include_frontier=False)

    def test_kelly_optimizes_log_growth_instead_of_arithmetic_return(self):
        import numpy as np
        data = matrix()
        prices = [[100., 100.]]
        for index in range(1, len(data["dates"])):
            changes = (.5, .01) if index % 2 else (-.4, -.005)
            prices.append([prices[-1][j]*(1+changes[j]) for j in range(2)])
        data["values"] = prices
        result = optimise(data, "kelly", ".8", include_frontier=False)
        daily = np.array(prices[1:]) / np.array(prices[:-1]) - 1
        weights = [float(row["weight"]) for row in result["weights"]]
        growth = float(np.log1p(daily @ weights).mean()*252*100)
        candidates = [np.log1p(daily @ [weight,1-weight]).mean()*252*100 for weight in np.linspace(.2,.8,121)]
        self.assertAlmostEqual(result["metrics"][0]["log_growth"], growth)
        self.assertGreaterEqual(growth, max(candidates)-1e-4)
        self.assertLess(weights[0], .5)
        self.assertTrue(all(0 <= weight <= .800001 for weight in weights))

    def test_drawdown_depth_and_worst_day_match_grid_objectives(self):
        import numpy as np
        data = matrix()
        prices = np.array(data["values"], dtype=float)
        returns = prices[1:]/prices[:-1]-1
        def loss(weights, key):
            daily = returns @ weights
            if key == "worst_day":
                return -daily.min()*100
            cumulative = np.r_[0., daily.cumsum()]
            drawdown = (np.maximum.accumulate(cumulative)-cumulative)[1:]
            return np.sqrt(np.mean(drawdown**2))*100
        for method, key in [("min_drawdown_rms", "drawdown_rms"), ("min_worst_day", "worst_day")]:
            result = optimise(data, method, ".8", include_frontier=False)
            weights = [float(row["weight"]) for row in result["weights"]]
            actual = result["metrics"][0][key]
            self.assertAlmostEqual(actual, loss(weights, key))
            candidates = [loss([weight,1-weight], key) for weight in np.linspace(.2,.8,61)]
            self.assertLessEqual(actual, min(candidates)+1e-5)
            self.assertTrue(all(0 <= weight <= .800001 for weight in weights))
        data["values"] = [(100*exp(.001*n+.0001*sin(n)),100*exp(.002*n+.0001*cos(n))) for n in range(120)]
        positive = optimise(data, "min_worst_day", ".8", include_frontier=False)
        self.assertLess(positive["metrics"][0]["worst_day"], 0)

    def test_robust_return_matches_ellipsoidal_penalty_and_zero_factor(self):
        import numpy as np
        result = optimise(matrix(), "robust_return", ".8", options={"robustness":"10"}, include_frontier=False)
        actual = result["metrics"][0]
        self.assertAlmostEqual(actual["mean_uncertainty"], actual["risk"]*np.sqrt(252/119))
        self.assertAlmostEqual(actual["cautious_return"], actual["return"]-10*actual["mean_uncertainty"])
        self.assertGreaterEqual(actual["cautious_return"], result["metrics"][1]["cautious_return"]-1e-6)
        zero = optimise(matrix(), "robust_return", ".8", options={"robustness":"0"}, include_frontier=False)
        maximum = optimise(matrix(), "max_return", ".8", include_frontier=False)
        for left, right in zip(zero["weights"], maximum["weights"]):
            self.assertAlmostEqual(float(left["weight"]), float(right["weight"]), delta=1e-5)
        self.assertAlmostEqual(zero["metrics"][0]["cautious_return"], zero["metrics"][0]["return"])
        for factor in ("-1", "11", "nan"):
            with self.subTest(factor=factor), self.assertRaises(ValueError):
                optimise(matrix(), "robust_return", options={"robustness":factor})

    def test_entropy_risk_preserves_equal_when_feasible_and_respects_tighter_limit(self):
        equal = optimise(matrix(), "max_entropy_risk", ".8", options={"target_risk":".1"}, include_frontier=False)
        self.assertAlmostEqual(equal["metrics"][0]["weight_entropy"], 100, delta=1e-5)
        tight = optimise(matrix(), "max_entropy_risk", ".8", options={"target_risk":".025"}, include_frontier=False)
        self.assertLessEqual(tight["metrics"][0]["risk"], 2.5+1e-4)
        self.assertAlmostEqual(tight["metrics"][0]["risk"], 2.5, delta=1e-4)
        self.assertTrue(all(float(row["weight"]) <= .800001 for row in tight["weights"]))
        for target in ("0", ".000001"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                optimise(matrix(), "max_entropy_risk", options={"target_risk":target})

    def test_sortino_and_omega_match_empirical_ratios_and_grid_maxima(self):
        import numpy as np
        data = matrix()
        prices = np.array(data["values"], dtype=float)
        daily = prices[1:]/prices[:-1]-1
        target = .02
        def ratio(weights, method):
            excess = daily @ weights - target/252
            shortfall = np.maximum(-excess, 0)
            if method == "max_sortino":
                return excess.mean()*252 / np.sqrt(np.mean(shortfall**2)*252)
            return np.maximum(excess, 0).mean()/shortfall.mean()
        for method, key in [("max_sortino", "sortino"), ("max_omega", "omega")]:
            with self.subTest(method=method):
                result = optimise(data, method, ".8", options={"ratio_target":str(target)}, include_frontier=False)
                weights = [float(row["weight"]) for row in result["weights"]]
                actual = result["metrics"][0][key]
                self.assertAlmostEqual(actual, ratio(weights, method))
                candidates = [ratio([weight,1-weight], method) for weight in np.linspace(.2,.8,121)]
                self.assertGreaterEqual(actual, max(candidates)-1e-5)
                self.assertAlmostEqual(sum(weights), 1)
                self.assertTrue(all(0 <= weight <= .800001 for weight in weights))
                self.assertEqual(result["ratio_target_percent"], "2")

    def test_ratios_reject_unbounded_and_nonpositive_excess_explicitly(self):
        data = matrix()
        data["values"] = [(100*exp(.001*n+.0001*sin(n)),100*exp(.002*n+.0001*cos(n))) for n in range(120)]
        for method in ("max_sortino", "max_omega"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "nicht endlich"):
                optimise(data, method, ".8", include_frontier=False)
        ordinary = optimise(data, "equal_weight", include_frontier=False)
        self.assertIsNone(ordinary["metrics"][0]["sortino"])
        self.assertIsNone(ordinary["metrics"][0]["omega"])
        for method in ("max_sortino", "max_omega"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "positive.*Überschussrendite"):
                optimise(matrix(), method, options={"ratio_target":"1"}, include_frontier=False)
        for target in ("-1.1", "1.1", "nan"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                optimise(matrix(), "max_sortino", options={"ratio_target":target})

    def test_minimax_regret_matches_hindsight_reference_and_grid(self):
        import numpy as np
        data = matrix()
        prices = np.array(data["values"], dtype=float)
        daily = prices[1:]/prices[:-1]-1
        best_daily = daily.max(axis=1)
        result = optimise(data, "min_regret", ".8", include_frontier=False)
        weights = [float(row["weight"]) for row in result["weights"]]
        observed = result["metrics"][0]["max_regret"]
        self.assertAlmostEqual(observed, np.max(best_daily-daily @ weights)*100)
        candidates = [np.max(best_daily-daily @ [weight,1-weight])*100 for weight in np.linspace(.2,.8,121)]
        self.assertLessEqual(observed, min(candidates)+1e-5)
        self.assertTrue(all(0 <= weight <= .800001 for weight in weights))
        self.assertGreaterEqual(observed, 0)

    def test_window_risk_minimizes_largest_of_three_covariance_models(self):
        import numpy as np
        result = optimise(matrix(), "min_window_risk", ".8", include_frontier=False)
        models = result["window_models"]
        self.assertEqual(len(models), 3)
        self.assertEqual(sum(model["observations"] for model in models), 119)
        self.assertTrue(all(model["observations"] >= 20 for model in models))
        self.assertTrue(all(models[i]["last"] < models[i+1]["first"] for i in range(2)))
        weights = np.array([float(row["weight"]) for row in result["weights"]])
        covariances = [np.array(model["covariance"]) for model in models]
        values = [np.sqrt(weights @ cov @ weights)*100 for cov in covariances]
        for reported, expected in zip(result["metrics"][0]["window_risks"], values):
            self.assertAlmostEqual(reported, expected)
        grid = [max(np.sqrt(np.array([a,1-a]) @ cov @ np.array([a,1-a]))*100 for cov in covariances) for a in np.linspace(.2,.8,121)]
        self.assertLessEqual(max(values), min(grid)+1e-4)
        self.assertTrue(all(weight <= .800001 for weight in weights))

    def test_window_risk_requires_sixty_daily_returns(self):
        data = matrix()
        data["dates"], data["values"] = data["dates"][:60], data["values"][:60]
        with self.assertRaisesRegex(ValueError, "61 gemeinsame"):
            optimise(data, "min_window_risk", include_frontier=False)
        self.assertEqual(optimise(data, "equal_weight")["window_models"], [])
        data = matrix()
        data["dates"], data["values"] = data["dates"][:61], data["values"][:61]
        result = optimise(data, "min_window_risk", include_frontier=False)
        self.assertEqual([model["observations"] for model in result["window_models"]], [20,20,20])

    def test_return_turnover_budget_limits_changes_and_rejects_infeasible_caps(self):
        from portman_v10.domain.rational import RationalAmount as R
        ratios = {"A":R(7,10), "B":R(3,10)}
        for budget, expected_a in [("0", .7), (".05", .75), ("1", .8)]:
            with self.subTest(budget=budget):
                result = optimise(matrix(), "return_turnover", ".8", ratios, {"turnover_limit":budget}, include_frontier=False)
                self.assertAlmostEqual(float(result["weights"][0]["weight"]), expected_a, delta=1e-5)
                self.assertLessEqual(result["metrics"][0]["turnover"], float(budget)*100+1e-4)
        with self.assertRaisesRegex(ValueError, "Umschichtungsbudget und Positionsgrenze"):
            optimise(matrix(), "return_turnover", ".5", ratios, {"turnover_limit":".1"}, include_frontier=False)
        for budget in ("-.1", "1.1", "nan"):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                optimise(matrix(), "return_turnover", ".8", ratios, {"turnover_limit":budget}, include_frontier=False)
