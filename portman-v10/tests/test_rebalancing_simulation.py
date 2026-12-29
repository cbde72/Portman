"""V10-452: Rebalancing-Simulator – Steuerreihenfolge, FIFO über mehrere Aufträge, Gebühren, Vorschlag (erfundene Werte)."""
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from html import unescape
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, ApplicationError, DepotHoldings, InstrumentInput, TaxSubjectInput
from portman_v10.application.portfolio_health import OpenLot, lot_position
from portman_v10.application.rebalancing_simulation import Group, PlannedTrade, RebalancingPlan, TaxAssumption, TaxState, propose_sales, settle, simulate_plan
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.rebalancing_simulation import PLAN_NAME, load_plan, save_plan
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from test_web_neu_analyse import BASE_URL, holding

RATE = R(26375, 100000)
DAY = date(2020, 1, 1)


def position(key, quantity, price, *lots, kind="stock", exemption=None, account="d", advance=R(0)):
    return lot_position(account, key, R(quantity), R(price), tuple(OpenLot(DAY, R(count), R(cost), advance=advance) for count, cost in lots), kind, exemption, None)


def state(exemption=0, stock=0, other=0, church=0, **more):
    return TaxState("s", "Bank", *(None if value is None else R(value) for value in (exemption, stock, other, church)), **more)


def sell(key, value=None, fee=None, account="d"):
    return PlannedTrade("verkauf", account, key, None if value is None else D(value), None if fee is None else D(fee))


def run(trades, positions, tax=None, classes=None, **plan):
    kinds = classes or {item.instrument_id: "stock" for item in positions}
    return simulate_plan(RebalancingPlan(tuple(trades), **plan), positions, kinds, {"s": tax or state()}, {"d": "s", "e": "s"})


class TaxTests(unittest.TestCase):
    def test_stock_losses_only_reduce_stock_gains(self):
        self.assertEqual(settle(state(stock=500), R(300), R(400)).base, R(400))
        self.assertEqual(settle(state(stock=500), R(300), R(400)).stock_pot, R(200))
        end = settle(state(other=500), R(300), R(400))
        self.assertEqual((end.base, end.other_pot), (R(200), R(0)), "der allgemeine Topf mindert auch Aktiengewinne")
        end = settle(state(), R(-300), R(400))
        self.assertEqual((end.base, end.stock_pot), (R(400), R(300)))

    def test_exemption_follows_losses_and_church_tax_uses_formula(self):
        end = settle(state(exemption=100, stock=50), R(1150), R(0))
        self.assertEqual((end.base, end.exemption_used, end.tax), (R(1100), R(100), R(1000) * RATE))
        # 1.000 € ÷ 4,09 = 244,50 €; dazu 5,5 % Soli und 9 % Kirchensteuer
        self.assertEqual(settle(state(church=9), R(1000), R(0)).tax.display(2), "279.95")

    def test_unknown_state_counts_as_zero_and_is_named(self):
        unknown = state(exemption=None, stock=None, other=None, church=None)
        self.assertEqual(settle(unknown, R(1000), R(0)).tax, R(1000) * RATE)
        self.assertEqual(unknown.missing, ("exemption", "stock_pot", "other_pot", "church"))


class SimulationTests(unittest.TestCase):
    def test_each_trade_shows_all_steps(self):
        result = run([sell("a", 10)], [position("a", 20, 100, (10, 400), (10, 900))], state(exemption=100, stock=190), fee_fixed=D(5), fee_percent=D("0.5"))
        row = result.trades[0]
        self.assertEqual((row.volume, row.fee, row.cost, row.gain), (R(1000), R(10), R(400), R(590)))
        self.assertEqual((row.offset, row.exemption_used, row.tax), (R(190), R(100), R(300) * RATE))
        self.assertEqual(row.net, R(990) - R(300) * RATE)
        self.assertEqual((result.net, result.left), (row.net, row.net))

    def test_second_order_of_same_position_continues_fifo(self):
        result = run([sell("a", 5), sell("a")], [position("a", 20, 100, (10, 400), (10, 900))])
        self.assertEqual([row.cost for row in result.trades], [R(200), R(1100)])
        self.assertEqual([(lot.quantity, lot.cost) for lot in result.trades[1].lots], [(R(5), R(200)), (R(10), R(900))])
        self.assertEqual(run([sell("a", 15), sell("a", 6)], [position("a", 20, 100, (20, 400))]).trades[1].problem, "Mehr Stück als im Bestand.")

    def test_later_loss_returns_tax_of_the_plan(self):
        result = run([sell("a"), sell("b")], [position("a", 10, 100, (10, 400)), position("b", 10, 10, (10, 300))], state(exemption=500))
        first, second = result.trades
        self.assertEqual(first.tax, R(100) * RATE)
        self.assertEqual((second.tax, second.exemption_used, second.to_pot), (R(-100) * RATE, R(-100), R(0)))
        self.assertEqual(result.tax, R(0))
        alone = run([sell("b")], [position("b", 10, 10, (10, 300))]).trades[0]
        self.assertEqual((alone.to_pot, alone.tax, alone.net), (R(200), R(0), R(100)))

    def test_fund_uses_partial_exemption_and_advance_for_gain_after_fee(self):
        fund = position("f", 10, 100, (10, 500), kind="ETF", exemption=R(3, 10), advance=R(50))
        row = run([sell("f", fee=20)], [fund], classes={"f": "ETF"}).trades[0]
        self.assertEqual((row.gain, row.taxable), (R(480), R(430) * R(7, 10)))

    def test_unknown_tax_stays_open_and_out_of_the_sums(self):
        gold = position("g", 1, 100, (1, 50), kind="etc")
        odd = position("o", 1, 100, (1, 50), kind="security")
        result = run([sell("g"), sell("o"), sell("weg"), sell("a")], [gold, odd, position("a", 1, 10, (1, 10))], classes={"g": "etc", "o": "security", "a": "stock"})
        self.assertEqual((result.open_count, result.proceeds), (3, R(10)))
        self.assertTrue(all(row.tax is None and row.problem for row in result.trades[:3]))

    def test_purchases_groups_and_next_year(self):
        plan = RebalancingPlan((sell("a"), PlannedTrade("kauf", "d", "b", D(300), D(10))))
        result = simulate_plan(plan, [position("a", 10, 100, (10, 600)), position("b", 1, 100, (1, 100))], {"a": "stock", "b": "stock"},
                               {"s": state(next_exemption=R(1000))}, {"d": "s"}, [Group("x", R(1000), R(1, 2)), Group("y", R(100), R(1, 2))],
                               {"a": (("x", R(1)),), "b": (("y", R(1)),)})
        self.assertEqual((result.purchases, result.left), (R(310), R(690) - R(400) * RATE))
        self.assertEqual({row.key: row.planned for row in result.groups}, {"x": R(0), "y": R(400)})
        self.assertLess(result.groups[0].share + result.groups[1].share - result.left, R(1, 100))
        self.assertEqual((result.tax, result.next_year_tax), (R(400) * RATE, R(0)))


class ProposalTests(unittest.TestCase):
    groups = [Group("x", R(3000), R(1, 2)), Group("y", R(1000), R(1, 2))]
    parts = {key: (("x", R(1)),) for key in "abc"}

    def propose(self, positions, tax=None, parts=None, classes=None, **plan):
        return propose_sales(RebalancingPlan(min_order=D(100), **plan), positions, classes or dict.fromkeys("abc", "stock"), {"s": tax or state()},
                             {"d": "s", "e": "s"}, self.groups, parts or self.parts)

    def test_cheapest_sales_come_first(self):
        positions = [position("a", 10, 100, (10, 100)), position("b", 5, 100, (5, 700)), position("c", 15, 100, (15, 1400))]
        found = self.propose(positions)
        self.assertEqual([(item.instrument_id, item.value) for item in found.trades], [("b", None), ("c", D(5))])
        self.assertEqual(found.unmet, ())

    def test_same_security_is_sold_from_the_cheaper_depot(self):
        positions = [position("a", 15, 100, (15, 100)), position("a", 15, 100, (15, 1400), account="e")]
        self.assertEqual([(item.account_id, item.value) for item in self.propose(positions).trades], [("e", D(10))])

    def test_tax_limit_stops_and_names_the_rest(self):
        found = self.propose([position("a", 30, 100, (30, 1500))], state(exemption=200), max_tax=D(0))
        self.assertEqual(found.trades[0].value, D(4), "4 × 50 € Gewinn bleiben im Freistellungsauftrag")
        self.assertEqual(found.unmet, (("x", R(600)),))

    def test_threshold_and_unusable_securities(self):
        self.assertEqual(self.propose([position("a", 30, 100, (30, 1500))], threshold=D(30)).trades, ())
        found = self.propose([position("a", 30, 100, (30, 1500), kind="etc")], classes={"a": "etc"})
        self.assertEqual((found.trades, found.skipped), ((), ("a",)))
        split = self.propose([position("a", 30, 100, (30, 1500))], parts={"a": (("x", R(1, 2)), ("y", R(1, 2)))})
        self.assertEqual(split.skipped, ("a",))


class StorageTests(unittest.TestCase):
    def test_plan_survives_and_bad_values_are_rejected(self):
        with TemporaryDirectory() as name:
            folder = Path(name)
            self.assertEqual(load_plan(folder), RebalancingPlan())
            plan = RebalancingPlan((sell("a", "1.5", 3), sell("b"), PlannedTrade("kauf", "d", "c", D(5))), D(5), D("0.25"), D(70),
                                   (TaxAssumption("s", D(1), None, D(2), D(9)),), "klassen", D(2), D(100), D(0))
            save_plan(folder, plan)
            self.assertEqual(load_plan(folder), plan)
            for bad in (RebalancingPlan(fee_fixed=D(-1)), RebalancingPlan((PlannedTrade("kauf", "d", "c", None),)), RebalancingPlan((sell("a", 0),)),
                        RebalancingPlan(basis="x"), RebalancingPlan(assumptions=(TaxAssumption("s", church=D(5)),)), RebalancingPlan(max_tax=D("NaN"))):
                with self.assertRaises(ApplicationError):
                    save_plan(folder, bad)
            (folder / PLAN_NAME).write_text("{", encoding="utf-8")
            with self.assertRaises(ApplicationError):
                load_plan(folder)


class PageTests(unittest.TestCase):
    """Echter Kern mit erfundenen Käufen; Kurs aus dem Finanzstatus des Bestands."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        store = SQLiteStore(folder / "v10.sqlite")
        store.migrate()
        self.depot = store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None).account_id
        self.share, self.fund = (store.save_instrument(InstrumentInput(name, kind, isin=isin), None).instrument_id for name, kind, isin in (
            ("Aktie Alpha", "stock", "DE0000000001"), ("Emerging Beta", "ETF", "IE0000000002")))
        self.subject = store.save_tax_subject(TaxSubjectInput("Bank A", "Muster", (self.depot,), None, no_church_tax=True)).tax_subject_id
        self.workflow = ImportWorkflow(store, folder)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow).test_client()
        positions = (position(self.share, 20, 100, (20, 1000), account=self.depot), position(self.fund, 10, 50, (10, 300), kind="ETF", exemption=R(3, 10), account=self.depot))
        items = tuple(holding(self.depot, key, value) for key, value in ((self.share, "2000"), (self.fund, "500")))
        for target, value in (("portman_v10.infrastructure.portfolio_health.open_positions", lambda *_args: positions),
                              ("portman_v10.infrastructure.sqlite_store.SQLiteStore.get_depot_holdings",
                               lambda _self, as_of, _ids=(), **_kw: DepotHoldings(as_of, 3, items))):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def get(self, extra=""):
        response = self.client.get(f"/neu/analyse?tab=simulation{extra}", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True)).replace("\xa0", " ")

    def post(self, **data):
        self.get()
        with self.client.session_transaction(base_url=BASE_URL) as session:
            token = session["v10_csrf_token"]
        base = {"_csrf_token": token, "basis": "bausteine", "threshold": "1", "min_order": "100", "bezug": self.subject}
        response = self.client.post("/neu/analyse/rebalancing", base_url=BASE_URL, data={**base, **data}, headers={"Origin": BASE_URL}, follow_redirects=True)
        return unescape(response.get_data(as_text=True)).replace("\xa0", " ")

    def sale(self, key, value="", fee=""):
        return {"verkauf_position": f"{self.depot}:{key}", "verkauf_wert": value, "verkauf_gebuehr": fee}

    def test_plan_is_calculated_saved_and_kept(self):
        page = self.post(**self.sale(self.share, "10", "10"), **{f"exemption_{self.subject}": "90", f"stock_pot_{self.subject}": "100"})
        for text in ("Verkauf: Aktie Alpha", "1.000,00 €", "+490,00 €", "100,00 €", "90,00 €", "79,13 €", "+910,88 €"):
            self.assertIn(text, page)
        self.assertEqual(self.workflow.get_rebalancing_plan().trades[0].value, D(10))
        self.assertIn("+910,88 €", self.get())
        page = self.post(aktion="leeren")
        self.assertNotIn('id="an-sim-result"', page)

    def test_proposal_and_unknown_pots_are_named(self):
        page = self.post(aktion="vorschlag", max_tax="0", **{f"exemption_{self.subject}": "200"})
        self.assertIn("Verkauf vorgeschlagen", page)
        self.assertIn("Bei mindestens einer Bank fehlen", page)
        self.assertIn("Gewichtung danach", page)
        self.assertEqual(self.workflow.simulate_rebalancing(self.workflow.get_rebalancing_plan(), date.today()).result.tax, R(0))

    def test_bad_input_changes_nothing(self):
        for data in (self.sale(self.share, "abc"), {**self.sale("", "5"), "verkauf_position": ""}, self.sale(self.share, "-1"),
                     {"kauf_position": f"{self.depot}:{self.share}", "kauf_wert": "", "kauf_gebuehr": ""}, {"fee_percent": "11"}):
            with self.subTest(data=data):
                self.assertIn("Nicht übernommen", self.post(**data))
        self.assertEqual(self.workflow.get_rebalancing_plan(), RebalancingPlan())
        self.assertIn("Mehr Stück als im Bestand.", self.post(**self.sale(self.share, "1.000")))


if __name__ == "__main__":
    unittest.main()
