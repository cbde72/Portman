"""V10-390: Ist-Stand nach eigenen Regeln – Einordnung, Überschneidung, Verkauf bis zur Grenze, neues Geld und Reiter."""
import json
import unittest
from datetime import date
from decimal import Decimal
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, DepotHoldings, InstrumentInput
from portman_v10.application.portfolio_check import (
    LookThrough, PortfolioRules, check_portfolio, company_exposure, distribute_new_money, fund_overlaps, quantity_to_limit, sale_effects, share_gaps)
from portman_v10.application.portfolio_health import AnalysisSettings, OpenLot, allocation_drift, lot_position, simulate_sale
from portman_v10.application.sector_analysis import SectorGroup
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.portfolio_health import SETTINGS_NAME, load_settings, save_settings
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from test_web_neu_analyse import BASE_URL, holding

D = Decimal
CLASSES = {"a": "stock", "b": "stock", "f": "ETF", "g": "ETF", "x": None}


def check(rules, groups, *, targets=(), unvalued=(), ters=None, look=None, band=D(5)):
    settings = AnalysisSettings(targets=targets, band=band, rules=rules)
    total = sum((amount for _key, amount in groups), R(0))
    classes = {}
    for key, amount in groups:
        classes[CLASSES[key] or "unbekannt"] = classes.get(CLASSES[key] or "unbekannt", R(0)) + amount
    drift = allocation_drift([(key, amount, amount / total) for key, amount in classes.items()], total, settings)
    report = check_portfolio([(key, amount, amount / total) for key, amount in groups], unvalued, total, CLASSES, ters or {},
                             {"f": "ISINF", "g": "ISING"}, settings, drift, look, None, 1)
    return {row.instrument_id: row for row in report.rows}


def codes(row):
    return [(item.status, item.code) for item in row.reasons]


class RuleTests(unittest.TestCase):
    def test_without_rules_nothing_is_rated(self):
        rows = check(PortfolioRules(), [("a", R(90)), ("f", R(10))], unvalued=("b",))
        self.assertEqual({row.status for row in rows.values()}, {"ohne"})

    def test_limits_apply_per_class_and_the_exact_limit_is_allowed(self):
        rows = check(PortfolioRules(max_single=D(10), max_fund=D(50)), [("a", R(10)), ("b", R(15)), ("f", R(75))])
        self.assertEqual({key: row.status for key, row in rows.items()}, {"a": "rahmen", "b": "ueber", "f": "ueber"})

    def test_worst_finding_decides_and_all_reasons_stay_visible(self):
        rows = check(PortfolioRules(max_fund=D(50), max_ter=D("0.3"), min_position=D(20)), [("f", R(90)), ("g", R(10))],
                     ters={"f": R(1, 2)})
        self.assertEqual((rows["f"].status, codes(rows["f"])), ("ueber", [("ueber", "hoechstanteil"), ("pruefen", "teuer")]))
        self.assertEqual((rows["g"].status, codes(rows["g"])), ("pruefen", [("pruefen", "klein"), ("daten", "ter")]))

    def test_unknown_values_are_never_in_range(self):
        rows = check(PortfolioRules(max_single=D(50), max_ter=D(1)), [("f", R(50)), ("x", R(50)), ("a", R(10))], unvalued=("b", "a"))
        self.assertEqual({key: codes(row) for key, row in rows.items()},
                         {"f": [("daten", "ter")], "x": [("daten", "klasse")], "a": [("daten", "teilwert")], "b": [("daten", "kurswert")]})
        self.assertEqual(rows["a"].status, "daten", "Der bekannte Teil allein beweist keine Einhaltung")

    def test_targets_of_position_and_class(self):
        rules = PortfolioRules(tolerance=D(1), positions=(("a", D(20)), ("b", D(10))))
        rows = check(rules, [("a", R(10)), ("b", R(11)), ("f", R(79))], targets=(("ETF", D(60)), ("stock", D(40))))
        self.assertEqual(codes(rows["a"]), [("unter", "ziel"), ("unter", "anlageklasse")])
        self.assertEqual(codes(rows["b"]), [("unter", "anlageklasse")], "11 % liegt in der Toleranz um 10 %")
        self.assertEqual(rows["f"].status, "ohne")

    def test_invalid_rules_are_refused(self):
        for rules in (PortfolioRules(max_single=D(0)), PortfolioRules(max_overlap=D(101)), PortfolioRules(min_position=D(-1)),
                      PortfolioRules(regions=(("Europa", D(60)), ("Japan", D(50)))), PortfolioRules(max_ter=D("NaN"))):
            self.assertIsNotNone(rules.problem(), rules)

    def test_settings_survive_storage_and_broken_rules_do_not_drop_targets(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            value = AnalysisSettings(targets=(("ETF", D(100)),), rules=PortfolioRules(max_single=D("7.5"), sectors=(("Energie", D(5)),)))
            save_settings(folder, value)
            self.assertEqual(load_settings(folder), value)
            raw = json.loads((folder / SETTINGS_NAME).read_text(encoding="utf-8"))
            for broken in ({"max_single": "viel"}, {"regions": 3}, [1], {"max_fund": "900"}):
                (folder / SETTINGS_NAME).write_text(json.dumps({**raw, "rules": broken}), encoding="utf-8")
                self.assertEqual(load_settings(folder), AnalysisSettings(targets=(("ETF", D(100)),)), broken)
            del raw["rules"]
            (folder / SETTINGS_NAME).write_text(json.dumps(raw), encoding="utf-8")
            self.assertEqual(load_settings(folder).targets, (("ETF", D(100)),), "ältere Datei ohne Regeln")


def company(name, direct=0, **funds):
    allocation = 40
    parts = [{"isin": key, "name": key, "allocation_pct": 0 if key == "FREMD" else allocation, "holding_weight_pct": value,
              "contribution_pct": value * allocation / 100 if key != "FREMD" else 0} for key, value in funds.items()]
    return {"name": name, "isin": None, "funds": parts, "direct_holding": {"contribution_pct": direct} if direct else None,
            "total_weight_pct": direct + sum(item["contribution_pct"] for item in parts)}


class LookThroughTests(unittest.TestCase):
    ROWS = [company("Eins", 5, ISINF=60, ISING=30, FREMD=50), company("Zwei", ISINF=40, ISING=10), company("Drei", ISING=60), company("Vier", KLEIN=50)]

    def test_overlap_sums_smaller_weights_of_held_funds_with_enough_coverage(self):
        pairs, covered = fund_overlaps(self.ROWS)
        self.assertEqual(covered, {"ISINF", "ISING"}, "nicht gehaltene und lückenhafte Fonds bleiben außen vor")
        self.assertEqual([(pair.left, pair.right, round(pair.overlap, 6)) for pair in pairs], [("ISINF", "ISING", 0.4)])

    def test_overlap_rule_marks_both_funds_and_missing_lists_stay_unknown(self):
        pairs, covered = fund_overlaps(self.ROWS)
        look = LookThrough(pairs, covered, (), (), (), R(0), R(0), None)
        groups = [("f", R(50)), ("g", R(50))]
        rows = check(PortfolioRules(max_overlap=D(30)), groups, look=look)
        self.assertEqual([(rows[key].status, rows[key].reasons[0].subject) for key in "fg"], [("pruefen", "ISING"), ("pruefen", "ISINF")])
        self.assertEqual(check(PortfolioRules(max_overlap=D(40)), groups, look=look)["f"].status, "rahmen", "genau die Grenze ist erlaubt")
        empty = LookThrough((), frozenset(), (), (), (), R(0), R(0), None)
        self.assertEqual(check(PortfolioRules(max_overlap=D(30)), groups, look=empty)["f"].status, "daten")

    def test_company_adds_direct_and_fund_shares(self):
        first = company_exposure(self.ROWS)[0]
        self.assertEqual((first.name, first.total, first.direct), ("Eins", R(41, 100), R(5, 100)))
        self.assertEqual([name for name, _value in first.funds], ["ISINF", "ISING"])

    def test_gap_is_uncertain_when_unclassified_share_could_close_it(self):
        def gap(unknown):
            groups = (SectorGroup("Energie", R(2, 100), ()), SectorGroup("Nicht zugeordnet", unknown, ()))
            (row,), rest = share_gaps(groups, (("Energie", D(10)),), D(5), "Nicht zugeordnet")
            self.assertEqual((row.drift, row.outside, rest), (R(-8, 100), True, unknown))
            return row.uncertain
        self.assertEqual((gap(R(2, 100)), gap(R(3, 100))), (False, True))


class SaleAndMoneyTests(unittest.TestCase):
    def test_selling_to_the_limit_hits_it_exactly_without_reinvesting(self):
        quantity = quantity_to_limit(R(400), R(1000), R(1, 4), R(10))
        self.assertEqual(quantity, R(20))
        position = lot_position("depot", "a", R(40), R(10), (OpenLot(date(2024, 1, 1), R(40), R(200)),), "stock", None, None)
        limited, everything = sale_effects((position,), simulate_sale, R(400), R(700), R(1000), R(1, 4))
        self.assertEqual((limited.kind, limited.weight, limited.class_weight, limited.sale.gain), ("grenze", R(1, 4), R(5, 8), R(100)))
        self.assertEqual((everything.kind, everything.weight, everything.class_weight), ("alles", R(0), R(1, 2)))
        self.assertEqual([item.kind for item in sale_effects((position,), simulate_sale, R(400), R(700), R(1000), R(1, 2))], ["alles"])

    def _money(self, amount, targets, groups):
        total = sum((value for _key, value in groups), R(0))
        settings = AnalysisSettings(targets=targets)
        rows = distribute_new_money(amount, allocation_drift([(key, value, value / total) for key, value in groups], total, settings), total)
        self.assertEqual(sum((row.share for row in rows), R(0)), amount, "jeder Cent ist verteilt")
        self.assertEqual(sum((row.after_weight for row in rows), R(0)), R(1))
        return {row.key: row.share for row in rows}

    def test_enough_money_reaches_the_targets(self):
        self.assertEqual(self._money(R(100), (("ETF", D(50)), ("stock", D(50))), [("ETF", R(100)), ("stock", R(150))]),
                         {"ETF": R(75), "stock": R(25)})

    def test_little_money_goes_to_the_largest_gaps_and_never_sells(self):
        shares = self._money(R(30), (("ETF", D(40)), ("bond", D(30)), ("stock", D(30))), [("ETF", R(100)), ("bond", R(90)), ("stock", R(810))])
        self.assertEqual(shares, {"ETF": R(30), "bond": R(0), "stock": R(0)})
        shares = self._money(R(1, 1) * R(10001, 100), (("ETF", D(50)), ("bond", D(50))), [("ETF", R(1)), ("bond", R(1)), ("stock", R(998))])
        self.assertEqual(sorted((shares["ETF"], shares["bond"])), [R(5000, 100), R(5001, 100)])
        self.assertEqual(shares["stock"], R(0))


class CheckPageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.store = SQLiteStore(folder / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        self.share, self.fund = (self.store.save_instrument(InstrumentInput(name, kind, isin=isin), None)
                                 for name, kind, isin in (("Aktie Alpha", "stock", "DE0000000001"), ("Fonds Beta", "ETF", "DE0000000002")))
        self.workflow = ImportWorkflow(self.store, folder)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.items = (holding(self.depot.account_id, self.share.instrument_id, "300"),
                      holding(self.depot.account_id, self.fund.instrument_id, "700"))

    def _request(self, call):
        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=lambda as_of, ids=(), **_kw: DepotHoldings(as_of, 3, self.items)):
            return call()

    def _get(self, url="/neu/analyse?tab=ziele", status=200):
        response = self._request(lambda: self.client.get(url, base_url=BASE_URL))
        self.assertEqual(response.status_code, status)
        return unescape(response.get_data(as_text=True))

    def _save(self, **data):
        self._get()
        with self.client.session_transaction(base_url=BASE_URL) as session:
            token = session["v10_csrf_token"]
        response = self._request(lambda: self.client.post("/neu/analyse/ist-stand/regeln", data={"_csrf_token": token, "tolerance": "1", **data},
                                                          base_url=BASE_URL, headers={"Origin": BASE_URL}, follow_redirects=True))
        return unescape(response.get_data(as_text=True))

    def test_rules_are_empty_at_first_then_saved_and_explained(self):
        self.assertIn("Noch keine Regeln gespeichert", self._get())
        html = self._save(max_single="20", min_position="10.000")
        self.assertIn("Regeln gespeichert", html)
        self.assertIn("Anteil 30,00\xa0%, deine Grenze ist 20,00\xa0%.", html)
        self.assertEqual(self.workflow.get_analysis_settings().rules.min_position, D(10000), "Punkt trennt Tausender")
        self.assertIn("Über Grenze: 1", html)
        self.assertIn("Überprüfen: 1", html)

    def test_errors_keep_the_saved_rules_and_missing_token_is_refused(self):
        self._save(max_single="20")
        self.assertIn("keine gültige Zahl", self._save(max_single="viel"))
        self.assertIn("höchstens bei 100 %", self._save(max_single="120"))
        self.assertEqual(self.workflow.get_analysis_settings().rules.max_single, D(20))
        refused = self.client.post("/neu/analyse/ist-stand/regeln", data={"max_single": "5"}, base_url=BASE_URL, headers={"Origin": BASE_URL})
        self.assertGreaterEqual(refused.status_code, 400)

    def test_targets_not_shown_in_the_form_are_kept(self):
        settings = self.workflow.get_analysis_settings()
        self.workflow.save_analysis_settings(AnalysisSettings(settings.targets, settings.band, settings.risk_free,
                                                              PortfolioRules(positions=(("verkauft", D(3)), (self.share.instrument_id, D(9))))))
        self._save(**{f"pos_{self.share.instrument_id}": "", f"pos_{self.fund.instrument_id}": "40"})
        self.assertEqual(dict(self.workflow.get_analysis_settings().rules.positions), {"verkauft": D(3), self.fund.instrument_id: D(40)})

    def test_look_through_updates_the_list_and_failure_is_named(self):
        self._save(max_overlap="50", sectors="", **{"bra_Energie": "10"})
        rows = [{"name": "Gamma", "isin": "DE0000000003", "sector": "Energy", "total_weight_pct": 70, "direct_holding": None, "funds": [
            {"isin": "DE0000000002", "name": "Fonds Beta", "allocation_pct": 70, "holding_weight_pct": 100, "contribution_pct": 70}]}]
        with patch.object(ImportWorkflow, "get_xray_positions", return_value={"rows": rows, "data_as_of": "2026-01-01"}):
            html = self._get("/neu/analyse/ist-stand/durchschau")
        self.assertIn('id="an-check-list" hx-swap-oob="true"', html)
        self.assertIn("Gamma", html)
        self.assertIn("über Ziel", html)
        with patch.object(ImportWorkflow, "get_xray_positions", side_effect=OSError("aus")):
            self.assertIn("Fondsdurchschau nicht verfügbar", self._get("/neu/analyse/ist-stand/durchschau"))

    def test_new_money_needs_class_targets(self):
        self.assertIn("Dafür fehlen die Zielgewichte", self._get("/neu/analyse?tab=ziele&neu=500"))
        self.workflow.save_analysis_settings(AnalysisSettings(targets=(("ETF", D(50)), ("stock", D(50)))))
        html = self._get("/neu/analyse?tab=ziele&neu=1.000")
        table = html[html.index('id="an-money-table"'):]
        self.assertIn("300,00\xa0€", table)
        self.assertIn("700,00\xa0€", table)
        self.assertIn("keine gültige Zahl", self._get("/neu/analyse?tab=ziele&neu=viel"))
        self.assertIn("über 0 €", self._get("/neu/analyse?tab=ziele&neu=0"))

    def test_sale_effect_names_unsafe_lots_and_unknown_securities(self):
        html = self._get(f"/neu/analyse/ist-stand/verkauf?wertpapier={self.share.instrument_id}")
        self.assertIn("Depot A", html)
        self.assertIn("Steuer nicht berechnet", html, "ohne Kaufposten keine Steuer")
        self.assertIn("nicht im Bestand", self._get("/neu/analyse/ist-stand/verkauf?wertpapier=fremd"))


if __name__ == "__main__":
    unittest.main()
