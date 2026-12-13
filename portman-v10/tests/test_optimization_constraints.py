from datetime import date, timedelta
import unittest

import numpy as np
import pandas as pd

from portman_v10.infrastructure.optimization_constraints import constrained_allocation
from portman_v10.infrastructure.portfolio_optimizer import optimise
from portman_v10.domain.rational import RationalAmount as R
from test_portfolio_optimizer import matrix


class OptimizationConstraintsTests(unittest.TestCase):
    def test_return_cvar_matches_independent_feasible_grid_and_curve(self):
        prices = np.array(matrix()["values"], dtype=float)
        daily = prices[1:]/prices[:-1]-1
        def loss(a):
            ordered = sorted(-(daily @ [a,1-a]), reverse=True)
            mass = .05*len(ordered)
            count = int(mass)
            return (sum(ordered[:count])+(mass-count)*ordered[count])/mass
        result = optimise(matrix(), "return_cvar", ".8", options={"cvar_limit":".0015"})
        a = float(result["weights"][0]["weight"])
        feasible = [float(daily.mean(axis=0) @ [a,1-a])*252*100 for a in np.linspace(.2,.8,10001) if loss(a) <= .0015]
        self.assertAlmostEqual(result["metrics"][0]["return"], max(feasible), delta=.003)
        self.assertLessEqual(loss(a), .0015+1e-6)
        self.assertTrue(.199999 <= a <= .800001)
        curve = result["return_cvar_curve"]
        self.assertIsNone(curve[0]["return_percent"])
        self.assertTrue(curve[0]["error"])
        chosen = next(point for point in curve if point["selected"])
        self.assertAlmostEqual(chosen["return_percent"], result["metrics"][0]["return"])
        valid = [point for point in curve if point["return_percent"] is not None]
        self.assertTrue(all(right["return_percent"] >= left["return_percent"]-1e-5 for left, right in zip(valid,valid[1:])))
        self.assertTrue(all(point["cvar_percent"] <= point["limit_percent"]+1e-4 for point in valid))

    def test_return_cvar_loose_limit_matches_maximum_and_impossible_limit_fails(self):
        plain = optimise(matrix(), "max_return", ".8", include_frontier=False)
        limited = optimise(matrix(), "return_cvar", ".8", options={"cvar_limit":"1"}, include_frontier=False)
        self.assertAlmostEqual(plain["metrics"][0]["return"], limited["metrics"][0]["return"], delta=1e-5)
        with self.assertRaisesRegex(ValueError, "CVaR-Tageslimit"):
            optimise(matrix(), "return_cvar", ".8", options={"cvar_limit":"0"}, include_frontier=False)

    def test_spread_model_matches_two_asset_analytic_bound_and_endpoints(self):
        returns = pd.DataFrame([[.01,-.01],[-.01,.01],[.02,-.02]])
        covariance = np.diag([.01,.04])
        loose = constrained_allocation(returns, covariance, "min_volatility_spread", .9, 1)
        np.testing.assert_allclose(loose, [.8,.2], atol=1e-5)
        tight = constrained_allocation(returns, covariance, "min_volatility_spread", .9, 1.8)
        # (a²+(1-a)²) <= 1/1.8 begrenzt das bevorzugte erste Gewicht auf 2/3.
        np.testing.assert_allclose(tight, [2/3,1/3], atol=1e-5)
        capped = constrained_allocation(returns, covariance, "min_volatility_spread", .6, 1)
        np.testing.assert_allclose(capped, [.6,.4], atol=1e-5)
        np.testing.assert_allclose(constrained_allocation(returns, covariance, "min_volatility_spread", .9, 2), [.5,.5])

    def test_spread_result_curve_and_reference_weights_stay_consistent(self):
        result = optimise(matrix(), "min_volatility_spread", ".8", {"A":R(7,10), "B":R(3,10)}, {"minimum_effective":"1.8"})
        self.assertGreaterEqual(result["metrics"][0]["effective_positions"], 1.8-1e-5)
        curve = result["spread_curve"]
        chosen = next(point for point in curve if point["selected"])
        self.assertAlmostEqual(chosen["risk_percent"], result["metrics"][0]["risk"])
        self.assertAlmostEqual(chosen["effective_positions"], result["metrics"][0]["effective_positions"])
        values = [point["risk_percent"] for point in curve]
        self.assertTrue(all(right >= left-1e-5 for left,right in zip(values, values[1:])))
        self.assertAlmostEqual(curve[-1]["effective_positions"], 2)
        for row, weight in zip(result["spread_reference_weights"], result["weights"]):
            self.assertAlmostEqual(row["spread"], float(weight["weight"])*100)
        self.assertAlmostEqual(result["spread_reference_weights"][0]["current"], 70)
        ordinary = optimise(matrix(), "min_volatility", ".8", include_frontier=False)
        np.testing.assert_allclose([row["standard"] for row in result["spread_reference_weights"]],
                                   [float(row["weight"])*100 for row in ordinary["weights"]], atol=1e-6)

    def test_spread_validation_does_not_break_other_methods_in_comparison(self):
        from portman_v10.infrastructure.portfolio_optimizer import compare_methods
        for value in ("0", "81", "nan", "2.01"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "Mindestzahl|Parameter"):
                optimise(matrix(), "min_volatility_spread", options={"minimum_effective":value}, include_frontier=False)
        result = compare_methods(matrix(), options={"minimum_effective":"3", "target_return":".1", "target_risk":".3"})
        failures = {row["method"]:row["error"] for row in result["method_failures"]}
        self.assertIn("Mindestzahl", failures["min_volatility_spread"])
        self.assertIn("min_volatility", {row["method"] for row in result["method_comparison"]})

    def test_robust_return_matches_independent_maximin_grid_with_negative_window(self):
        rng = np.random.default_rng(77)
        daily = rng.normal(0,.0001,(120,2)) + np.array([[.003,-.002]]*40+[[-.002,.003]]*40+[[.0005,.0005]]*40)
        data = matrix()
        data["dates"] = [(date(2025,1,1)+timedelta(days=i)).isoformat() for i in range(121)]
        data["values"] = np.vstack([np.ones(2)*100,100*np.cumprod(1+daily,axis=0)]).tolist()
        means = np.array([part.mean(axis=0)*252*100 for part in np.array_split(daily,3)])
        result = optimise(data, "max_window_return", ".8", include_frontier=False)
        weights = np.array([float(row["weight"]) for row in result["weights"]])
        observed = means @ weights
        expected = max(min(means @ [a,1-a]) for a in np.linspace(.2,.8,10001))
        self.assertAlmostEqual(min(observed), expected, delta=.002)
        np.testing.assert_allclose(result["metrics"][0]["window_returns"], observed, atol=1e-9)
        ordinary = optimise(data, "max_return", ".8", include_frontier=False)
        plain = np.array([float(row["weight"]) for row in ordinary["weights"]])
        self.assertGreaterEqual(min(observed), min(means @ plain)-1e-5)
        self.assertTrue(any(value < 0 for value in means @ plain))
        self.assertEqual([row["observations"] for row in result["window_models"]], [40]*3)

    def test_robust_return_keeps_negative_optimum_and_rejects_short_history(self):
        data = matrix()
        data["values"] = [(100*np.exp(-.001*n+.0001*np.sin(n)),100*np.exp(-.002*n+.0001*np.cos(n))) for n in range(120)]
        result = optimise(data, "max_window_return", ".8", include_frontier=False)
        self.assertLess(max(result["metrics"][0]["window_returns"]), 0)
        for key in ("dates", "values"):
            data[key] = data[key][:60]
        with self.assertRaisesRegex(ValueError, "61 gemeinsame Kurstage"):
            optimise(data, "max_window_return", include_frontier=False)

    def test_return_cvar_preserves_negative_tail_and_rejects_oversized_scenarios(self):
        data = matrix()
        data["values"] = [(100*np.exp(.001*n+.0001*np.sin(n)),100*np.exp(.002*n+.0001*np.cos(n))) for n in range(120)]
        result = optimise(data, "return_cvar", ".8", options={"cvar_limit":"0"}, include_frontier=False)
        self.assertLess(result["metrics"][0]["cvar"], 0)
        from portman_v10.infrastructure.optimization_extensions import tail_allocation
        with self.assertRaisesRegex(ValueError, "5000"):
            tail_allocation(pd.DataFrame(np.zeros((5001,2))), "return_cvar", .8, .95)
