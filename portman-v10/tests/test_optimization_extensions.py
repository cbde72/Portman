from datetime import date, timedelta
import unittest

import numpy as np
import pandas as pd

from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.optimization_extensions import ewma_model
from portman_v10.infrastructure.portfolio_optimizer import optimise
from test_portfolio_optimizer import matrix


class OptimizationExtensionsTests(unittest.TestCase):
    def test_ewma_covariance_matches_weighted_moments_and_half_life(self):
        values = np.array([[.01, -.02], [-.02, .01], [.03, .02], [.01, .04], [-.01, -.03], [.02, .01]])
        returns = pd.DataFrame(values, index=pd.date_range("2025-01-01", periods=6))
        result = ewma_model(returns, 2)
        weights = np.array([2**(-age/2) for age in range(5, -1, -1)])
        weights /= weights.sum()
        mean = sum(weight*row for weight, row in zip(weights, values))
        expected = sum(weight*np.outer(row-mean, row-mean) for weight, row in zip(weights, values))/(1-sum(weights**2))*252
        np.testing.assert_allclose(result["covariance"], expected, rtol=1e-12)
        self.assertAlmostEqual(result["effective_observations"], 1/sum(weights**2))
        self.assertAlmostEqual(result["profile"][-3]["weight_percent"]*2, result["profile"][-1]["weight_percent"])
        self.assertAlmostEqual(sum(point["weight_percent"] for point in result["profile"]), 100)

    def test_ewma_optimizer_tracks_recent_risk_and_respects_cap(self):
        rng = np.random.default_rng(42)
        daily = rng.normal(size=(180,2))*np.array([[.002,.02]]*90+[[.02,.002]]*90)
        prices = np.vstack([np.ones(2)*100, 100*np.cumprod(1+daily, axis=0)])
        data = matrix()
        data["dates"] = [(date(2025,1,1)+timedelta(days=i)).isoformat() for i in range(len(prices))]
        data["values"] = prices.tolist()
        result = optimise(data, "ewma_min_volatility", ".9", options={"ewma_halflife":"10"}, include_frontier=False)
        cov = np.array(result["ewma_model"]["covariance"])
        expected_a = np.clip((cov[1,1]-cov[0,1])/(cov[0,0]+cov[1,1]-2*cov[0,1]), .1, .9)
        self.assertAlmostEqual(float(result["weights"][0]["weight"]), expected_a, delta=1e-5)
        self.assertGreater(float(result["weights"][1]["weight"]), .75)
        self.assertLessEqual(result["metrics"][0]["ewma_risk"], result["metrics"][1]["ewma_risk"]+1e-6)
        self.assertEqual(len(result["ewma_reference_weights"]), 2)

    def test_kelly_cvar_meets_empirical_limit_and_maximizes_feasible_growth(self):
        data = matrix()
        prices = np.array(data["values"], dtype=float)
        daily = prices[1:]/prices[:-1]-1
        beta, limit = .95, .0015
        def loss(weights):
            ordered = sorted(-(daily @ weights), reverse=True)
            mass = (1-beta)*len(ordered)
            count = int(mass)
            return (sum(ordered[:count])+(mass-count)*ordered[count])/mass
        result = optimise(data, "kelly_cvar", ".8", options={"cvar_limit":str(limit)}, include_frontier=False)
        weights = [float(row["weight"]) for row in result["weights"]]
        self.assertAlmostEqual(result["metrics"][0]["cvar"], loss(weights)*100)
        self.assertLessEqual(loss(weights), limit+1e-6)
        growth = np.log1p(daily @ weights).mean()*252*100
        candidates = [np.log1p(daily @ [a,1-a]).mean()*252*100 for a in np.linspace(.2,.8,1001) if loss([a,1-a]) <= limit]
        self.assertTrue(candidates)
        self.assertGreaterEqual(growth, max(candidates)-1e-4)
        self.assertAlmostEqual(result["metrics"][0]["log_growth"], growth)
        self.assertTrue(all(0 <= weight <= .800001 for weight in weights))
        unconstrained = optimise(data, "kelly", ".8", include_frontier=False)
        self.assertGreater(unconstrained["metrics"][0]["cvar"], result["metrics"][0]["cvar"])

    def test_cvar_budget_limits_changes_and_curve_preserves_infeasible_points(self):
        ratios = {"A":R(7,10), "B":R(3,10)}
        for budget, expected_a in [("0", .7), (".05", .65), (".1", .6), ("1", .2)]:
            with self.subTest(budget=budget):
                result = optimise(matrix(), "cvar_turnover", ".8", ratios, {"turnover_limit":budget}, include_frontier=False)
                self.assertAlmostEqual(float(result["weights"][0]["weight"]), expected_a, delta=1e-5)
                self.assertLessEqual(result["metrics"][0]["turnover"], float(budget)*100+1e-4)
        result = optimise(matrix(), "cvar_turnover", ".6", ratios, {"turnover_limit":".1"})
        curve = result["cvar_budget_curve"]
        self.assertIsNone(curve[0]["cvar_percent"])
        self.assertTrue(curve[0]["error"])
        self.assertIsNone(curve[1]["cvar_percent"])
        values = [point["cvar_percent"] for point in curve if point["cvar_percent"] is not None]
        self.assertTrue(all(right <= left+1e-5 for left, right in zip(values, values[1:])))
        selected = next(point for point in curve if point["selected"])
        self.assertAlmostEqual(selected["cvar_percent"], result["metrics"][0]["cvar"])

    def test_cvar_limits_and_missing_current_are_explicit_errors(self):
        with self.assertRaisesRegex(ValueError, "CVaR-Tageslimit"):
            optimise(matrix(), "kelly_cvar", ".8", options={"cvar_limit":".000001"}, include_frontier=False)
        with self.assertRaisesRegex(ValueError, "bewertete Ist-Auswahl"):
            optimise(matrix(), "cvar_turnover", include_frontier=False)
        with self.assertRaisesRegex(ValueError, "Umschichtungsbudget und Positionsgrenze"):
            optimise(matrix(), "cvar_turnover", ".5", {"A":R(7,10),"B":R(3,10)}, {"turnover_limit":".1"}, include_frontier=False)
        for key, values in (("ewma_halflife", ("0", "5001", "nan")), ("cvar_limit", ("-.1", "1.1", "nan"))):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    optimise(matrix(), "ewma_min_volatility", options={key:value}, include_frontier=False)

    def test_negative_cvar_is_preserved_when_all_days_are_profitable(self):
        data = matrix()
        data["values"] = [(100*np.exp(.001*n+.0001*np.sin(n)),100*np.exp(.002*n+.0001*np.cos(n))) for n in range(120)]
        result = optimise(data, "kelly_cvar", ".8", options={"cvar_limit":"0"}, include_frontier=False)
        self.assertLess(result["metrics"][0]["cvar"], 0)
        self.assertGreater(result["metrics"][0]["log_growth"], 0)

    def test_tail_methods_reject_oversized_scenarios(self):
        data = matrix()
        count = 5002
        data["dates"] = [(date(2000,1,1)+timedelta(days=i)).isoformat() for i in range(count)]
        data["values"] = [(100*np.exp(.01*np.sin(i/4)),100*np.exp(.02*np.cos(i/7))) for i in range(count)]
        for method in ("kelly_cvar", "cvar_turnover", "tracking_cvar", "robust_cvar"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "5000"):
                optimise(data, method, include_frontier=False)

    def test_individual_risk_budgets_match_targets_and_are_scale_invariant(self):
        result = optimise(matrix(), "risk_budget", options={"risk_budgets":{"A":"3", "B":"1"}}, include_frontier=False)
        self.assertEqual([row["target"] for row in result["risk_budget_targets"]], [75,25])
        for row, expected in zip(result["risk_contributions"], (75,25)):
            self.assertAlmostEqual(row["risk_percent"], expected, delta=.01)
        scaled = optimise(matrix(), "risk_budget", options={"risk_budgets":{"A":"30", "B":"10"}}, include_frontier=False)
        np.testing.assert_allclose([float(row["weight"]) for row in result["weights"]],
                                   [float(row["weight"]) for row in scaled["weights"]], atol=1e-6)
        equal = optimise(matrix(), "risk_budget", include_frontier=False)
        parity = optimise(matrix(), "risk_parity", include_frontier=False)
        np.testing.assert_allclose([float(row["weight"]) for row in equal["weights"]],
                                   [float(row["weight"]) for row in parity["weights"]], atol=1e-6)

    def test_binding_cap_preserves_budget_targets_without_claiming_exact_contributions(self):
        result = optimise(matrix(), "risk_budget", ".5", options={"risk_budgets":{"A":"1", "B":"9"}}, include_frontier=False)
        self.assertEqual([row["target"] for row in result["risk_budget_targets"]], [10,90])
        self.assertTrue(all(abs(float(row["weight"])-.5) < 1e-6 for row in result["weights"]))
        self.assertGreater(abs(result["risk_contributions"][0]["risk_percent"]-10), 1)
        self.assertAlmostEqual(sum(row["risk_percent"] for row in result["risk_contributions"]), 100)
        for value in ("0", "-1", "nan", "inf", "10001", "abc", None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "Risikobudgets"):
                optimise(matrix(), "risk_budget", options={"risk_budgets":{"A":value}}, include_frontier=False)
        with self.assertRaisesRegex(ValueError, "Risikobudgets"):
            optimise(matrix(), "risk_budget", options={"risk_budgets":"A=3"}, include_frontier=False)

    def test_tracking_cvar_keeps_feasible_depot_and_matches_nearest_feasible_grid(self):
        ratios = {"A":R(7,10), "B":R(3,10)}
        unchanged = optimise(matrix(), "tracking_cvar", ".8", ratios, {"cvar_limit":".01"}, include_frontier=False)
        self.assertAlmostEqual(unchanged["metrics"][0]["tracking_error"], 0, delta=1e-4)
        self.assertAlmostEqual(unchanged["metrics"][0]["turnover"], 0, delta=1e-3)
        result = optimise(matrix(), "tracking_cvar", ".8", ratios, {"cvar_limit":".0015"})
        prices = np.array(matrix()["values"], dtype=float)
        daily = prices[1:]/prices[:-1]-1
        def loss(a):
            ordered = sorted(-(daily @ [a,1-a]), reverse=True)
            mass = .05*len(ordered)
            count = int(mass)
            return (sum(ordered[:count])+(mass-count)*ordered[count])/mass
        feasible = [a for a in np.linspace(.2,.8,10001) if loss(a) <= .0015]
        expected_a = min(feasible, key=lambda a:abs(a-.7))
        self.assertAlmostEqual(float(result["weights"][0]["weight"]), expected_a, delta=1e-4)
        self.assertLessEqual(result["metrics"][0]["cvar"], .15+1e-4)
        points = result["tracking_cvar_curve"]
        self.assertIsNone(points[0]["turnover_percent"])
        self.assertTrue(points[0]["error"])
        chosen = next(point for point in points if point["selected"])
        self.assertAlmostEqual(chosen["turnover_percent"], result["metrics"][0]["turnover"])
        self.assertAlmostEqual(chosen["tracking_percent"], result["metrics"][0]["tracking_error"])
        for point in points:
            if point["cvar_percent"] is not None:
                self.assertLessEqual(point["cvar_percent"], point["limit_percent"]+1e-4)

    def test_tracking_cvar_requires_current_and_rejects_impossible_limit(self):
        with self.assertRaisesRegex(ValueError, "bewertete Ist-Auswahl"):
            optimise(matrix(), "tracking_cvar", include_frontier=False)
        with self.assertRaisesRegex(ValueError, "CVaR-Tageslimit"):
            optimise(matrix(), "tracking_cvar", ".8", {"A":R(7,10),"B":R(3,10)}, {"cvar_limit":"0"}, include_frontier=False)

    def test_robust_cvar_matches_independent_minimax_grid_and_window_metrics(self):
        data = matrix()
        rng = np.random.default_rng(16)
        daily = rng.normal(.0003, 1, (120,2))*np.array([[.02,.002]]*40+[[.002,.02]]*40+[[.008,.005]]*40)
        data["dates"] = [(date(2025,1,1)+timedelta(days=i)).isoformat() for i in range(121)]
        data["values"] = np.vstack([np.ones(2)*100, 100*np.cumprod(1+daily, axis=0)]).tolist()
        result = optimise(data, "robust_cvar", ".8", options={"beta":".9"}, include_frontier=False)
        a = float(result["weights"][0]["weight"])
        def window_losses(a):
            # Bei 40 Tagen und beta=90 % ist der CVaR das Mittel der vier schlechtesten Tage.
            return [np.sort(-(part @ [a,1-a]))[-4:].mean()*100 for part in np.array_split(daily,3)]
        expected = min(max(window_losses(a)) for a in np.linspace(.2,.8,10001))
        observed = window_losses(a)
        np.testing.assert_allclose(result["metrics"][0]["window_cvars"], observed, atol=1e-9)
        self.assertAlmostEqual(max(observed), expected, delta=1e-4)
        self.assertEqual([window["observations"] for window in result["window_models"]], [40]*3)
        ordinary = optimise(data, "min_cvar", ".8", options={"beta":".9"}, include_frontier=False)
        ordinary_a = float(ordinary["weights"][0]["weight"])
        self.assertLessEqual(max(observed), max(window_losses(ordinary_a))+1e-6)

    def test_window_methods_require_sixty_returns_and_preserve_negative_tail(self):
        data = matrix()
        for key in ("dates", "values"):
            data[key] = data[key][:60]
        with self.assertRaisesRegex(ValueError, "61 gemeinsame Kurstage"):
            optimise(data, "robust_cvar", include_frontier=False)
        data = matrix()
        data["values"] = [(100*np.exp(.001*n+.0001*np.sin(n)),100*np.exp(.002*n+.0001*np.cos(n))) for n in range(120)]
        result = optimise(data, "robust_cvar", ".8", include_frontier=False)
        self.assertTrue(all(value < 0 for value in result["metrics"][0]["window_cvars"]))
