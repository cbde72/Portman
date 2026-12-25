"""V10-395: Depotauswahl, gemerkter Zeitraum, Umschichtungsplan und Praxistest der Portfoliooptimierung."""
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.optimization_comparison import trade_plan
from portman_v10.application.optimization_periods import period_range
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.backup import SETTINGS_FILES
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.optimization_practice import practice_test
from portman_v10.infrastructure.optimization_settings import OPTIMIZATION_NAME, load_optimization, save_optimization
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE = "http://127.0.0.1:8765"


def item(isin, value="100/1", held=True, days=500, first="2020-01-02"):
    return {"isin": isin, "name": "Papier " + isin, "held": held, "value": value, "value_text": "100.00", "invalid": value is None,
            "valid_days": days, "first_day": first}


def weights(**parts):
    return [{"isin": key, "weight": value} for key, value in parts.items()]


class TradePlanTests(unittest.TestCase):
    SELECTION = {"items": [item("A", "300/1"), item("B", "100/1"), item("C", "0/1", held=False)]}

    def amounts(self, plan):
        return {row["isin"]: (row["action"], row["amount"]) for row in plan["rows"]}

    def test_sales_and_purchases_balance_with_fresh_money(self):
        plan = trade_plan(self.SELECTION, weights(A="0.5", B="0.5"), fresh="100")
        self.assertEqual(self.amounts(plan), {"A": ("Verringern", "50.00"), "B": ("Erhöhen", "150.00")})
        self.assertEqual((plan["bought"], plan["sold"], plan["rest"]), ("150.00", "50.00", "0.00"))
        self.assertEqual([row["after_percent"] for row in plan["rows"]], ["50.00", "50.00"])

    def test_without_sales_only_fresh_money_is_spread(self):
        plan = trade_plan(self.SELECTION, weights(A="0.2", B="0.4", C="0.4"), fresh="100", allow_sales=False)
        self.assertEqual(self.amounts(plan), {"B": ("Erhöhen", "33.33"), "C": ("Erhöhen", "66.67")})
        self.assertEqual((plan["sold"], plan["rest"]), ("0.00", "0.00"))
        with self.assertRaisesRegex(ValueError, "neues Geld"):
            trade_plan(self.SELECTION, weights(A="0.5", B="0.5"), allow_sales=False)

    def test_minimum_drops_small_amounts_and_never_spends_missing_money(self):
        selection = {"items": [item("A", "130/1"), item("B", "130/1"), item("C", "40/1")]}
        plan = trade_plan(selection, weights(A="0.4", B="0.4", C="0.2"), minimum="15")
        self.assertEqual((plan["rows"], plan["skipped"], plan["rest"]), ([], 3, "0.00"), "ohne Verkäufe kein Geld für C")
        self.assertIsNone(trade_plan({"items": [item("A", None), item("B")]}, weights(A="0.5", B="0.5")))
        with self.assertRaises(ValueError):
            trade_plan(selection, weights(A="1"), fresh="-1")


class PracticeTests(unittest.TestCase):
    @staticmethod
    def matrix(count):
        start, rows = date(2025, 1, 1), []
        split = count * 70 // 100
        a = b = 100.0
        for index in range(count):
            rows.append((a, b))
            wave = .01 if index % 2 else -.01
            a *= 1 + (wave * .2 if index < split else 0)      # ruhig, danach unverändert
            b *= 1 + (wave * 2 if index % 3 else wave)
        return {"instruments": ("A", "B"), "provider": "yahoo", "dates": tuple((start + timedelta(days=i)).isoformat() for i in range(count)),
                "values": tuple(rows), "coverage": {key: {"valid_days": count, "omitted_days": 0} for key in "AB"}}

    def test_weights_use_only_the_older_part(self):
        matrix = self.matrix(200)
        ratios = {"A": RationalAmount(1), "B": RationalAmount(0)}
        result = practice_test(matrix, "min_volatility", "1", ratios)
        self.assertIsNone(result["error"])
        self.assertEqual((result["train_days"], result["test_days"], result["test_first"]), (140, 60, matrix["dates"][140]))
        current = next(row for row in result["rows"] if row["key"] == "current")
        self.assertAlmostEqual(current["return"], (matrix["values"][-1][0] / matrix["values"][139][0] - 1) * 100)
        changed = {**matrix, "values": matrix["values"][:140] + tuple((x, y * 3) for x, y in matrix["values"][140:])}
        with patch("portman_v10.infrastructure.portfolio_optimizer.optimise", return_value={"weights": weights(A="1", B="0")}) as call:
            practice_test(changed, "hrp")
        self.assertEqual(call.call_args.args[0]["values"], matrix["values"][:140])

    def test_short_history_and_failing_method_are_reported(self):
        self.assertIn("mindestens 90", practice_test(self.matrix(89), "min_volatility")["error"])
        self.assertIn("nicht berechenbar", practice_test(self.matrix(120), "tracking_return")["error"])


class SettingsTests(unittest.TestCase):
    def test_period_moves_with_today(self):
        self.assertEqual(period_range("3y", date(2026, 12, 25)), (date(2023, 12, 24), date(2026, 12, 24)))
        self.assertEqual(period_range("1y", date(2028, 3, 1)), (date(2027, 2, 28), date(2028, 2, 29)))
        with self.assertRaises(ValueError):
            period_range("7y", date(2026, 12, 25))

    def test_broken_or_foreign_content_counts_as_unset(self):
        self.assertIn(OPTIMIZATION_NAME, SETTINGS_FILES)
        with TemporaryDirectory() as name:
            folder = Path(name)
            self.assertEqual(load_optimization(folder)["depots"], [])
            (folder / OPTIMIZATION_NAME).write_text("{kaputt", encoding="utf-8")
            self.assertNotIn("period", load_optimization(folder))
            save_optimization(folder, {"period": "5y", "depots": ["a", 3], "unbekannt": 1, "no_sales": "ja"})
            self.assertEqual({key: value for key, value in load_optimization(folder).items() if value}, {"period": "5y", "depots": ["a"]})


class OptimizationPageTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.workflow = ImportWorkflow(SQLiteStore(self.root / "v10.sqlite"), self.root)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow).test_client()
        self.client.get("/neu/optimierung", base_url=BASE)
        with self.client.session_transaction(base_url=BASE) as session:
            self.token = session["v10_csrf_token"]
        content = {"d1": ["AAA", "BBB"], "d2": ["CCC"]}

        def selection(as_of, account_ids=(), **_ignored):
            if set(account_ids) - set(content):
                raise ValueError("Unbekanntes Depot")
            held = {isin for depot in account_ids or content for isin in content[depot]}
            return {"as_of": as_of.isoformat(), "revision": 1, "unvalued_positions": 0, "unselectable_positions": 0,
                    "depots": [{"id": key, "name": "Depot " + key} for key in content],
                    "items": [item(isin, held=isin in held, first=first) for isin, first in
                              (("AAA", "2015-05-04"), ("BBB", "2022-03-01"), ("CCC", "2019-01-02"), ("DDD", "2010-01-04"))]}
        patcher = patch.object(self.workflow, "optimization_selection", side_effect=selection)
        self.selection = patcher.start()
        self.addCleanup(patcher.stop)

    def page(self, url="/neu/optimierung"):
        response = self.client.get(url, base_url=BASE)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def choose(self, target="/neu/optimierung/auswahl", **values):
        return self.client.post(target, base_url=BASE, data={"_csrf_token": self.token, **values})

    @staticmethod
    def checked(text):
        import re
        return re.findall(r'name="symbols"[^>]*value="([A-Z]+)"[^>]* checked', text)

    def test_depots_limit_the_list_and_everything_is_remembered(self):
        text = self.page()
        self.assertEqual(self.checked(text), ["AAA", "BBB", "CCC"])
        self.assertNotIn("Papier DDD", text)
        response = self.choose(depot=["d1"], loaded_depots="", held="AAA,BBB,CCC", blocked="", symbols=["AAA", "BBB", "CCC"],
                               period="3y", provider="eodhd", method="hrp", cap="40")
        self.assertEqual((response.status_code, response.headers["Location"]), (303, "/neu/optimierung"))
        text = self.page()
        self.assertEqual(self.checked(text), ["AAA", "BBB"])
        self.assertNotIn("Papier CCC", text)
        for part in ('value="d1" checked', '<option value="3y" selected>', '<option value="eodhd" selected>', 'value="hrp" checked', 'name="cap" value="40"'):
            self.assertIn(part, text)
        expected = period_range("3y", date.today())
        self.assertEqual((self.selection.call_args.kwargs["start"], self.selection.call_args.kwargs["end"]), expected)

    def test_unchecked_and_additional_securities_survive_until_the_depot_changes(self):
        form = dict(depot=["d1"], loaded_depots="d1", held="AAA,BBB", blocked="", symbols=["AAA", "DDD"], period="custom",
                    start="2024-01-01", end="2024-12-31")
        self.choose(**form)
        text = self.page()
        self.assertEqual(self.checked(text), ["AAA", "DDD"])
        self.assertIn('name="start" value="2024-01-01"', text)
        self.choose(**{**form, "depot": ["d1", "d2"]})
        self.assertEqual(self.checked(self.page()), ["AAA", "BBB", "CCC"])
        self.choose(**{**form, "symbols": ["AAA"], "blocked": "BBB"})
        self.assertEqual(self.checked(self.page()), ["AAA", "BBB"], "nur wegen kurzer Historie gesperrt ist nicht abgewählt")

    def test_longest_common_period_names_the_limiting_security(self):
        text = self.page("/neu/optimierung?period=max&depot=d1")
        self.assertIn('name="start" value="2022-03-01"', text)
        self.assertIn("Begrenzt durch Papier BBB", text)

    def test_missing_remembered_depot_falls_back_and_reset_clears(self):
        save_optimization(self.root, {"depots": ["weg"], "period": "5y"})
        self.assertEqual(self.checked(self.page()), ["AAA", "BBB", "CCC"])
        self.assertEqual(self.choose("/neu/optimierung/zuruecksetzen").status_code, 303)
        self.assertNotIn("period", json.loads((self.root / OPTIMIZATION_NAME).read_text(encoding="utf-8")))
        self.assertEqual(self.client.post("/neu/optimierung/auswahl", base_url=BASE, data={}).status_code, 403)

    def test_changed_depot_wins_over_old_checks_when_calculating(self):
        with patch.object(self.workflow, "optimise_market_cache", side_effect=ValueError("Test")) as optimize:
            self.choose("/neu/optimierung", depot=["d1"], loaded_depots="d2", held="CCC", blocked="", symbols=["CCC"], period="1y",
                        fresh="500", minimum="50", no_sales="1")
        self.assertEqual((optimize.call_args.args[0], optimize.call_args.kwargs["account_ids"]), (("AAA", "BBB"), ("d1",)))
        self.assertEqual(optimize.call_args.kwargs["plan"], {"fresh": "500", "minimum": "50", "allow_sales": False})
        self.assertEqual((load_optimization(self.root)["minimum"], load_optimization(self.root)["no_sales"]), ("50", True))

    def test_bad_input_shows_a_message(self):
        response = self.choose(period="custom", start="2030-01-01", end="2030-02-01")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Zeitraum bis gestern", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
