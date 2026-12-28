"""V10-405: Zielschema – Ziele, Vorschläge, Aufteilung, Ist/Soll und Reiter (erfundene Bestände)."""
from datetime import date
from decimal import Decimal as D
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, ApplicationError, DepotHoldings, InstrumentInput
from portman_v10.application.target_scheme import CHILDREN, LEAVES, SchemeSettings, absolute_targets, scheme_report, suggest
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.infrastructure.target_scheme import SCHEME_NAME, load_scheme, save_scheme
from portman_v10.web.server import create_app
from test_web_neu_analyse import BASE_URL, holding


class SchemeTests(unittest.TestCase):
    def test_default_targets_add_up(self):
        targets = absolute_targets(SchemeSettings())
        self.assertIsNone(SchemeSettings().problem())
        self.assertEqual(sum((targets[key] for key in LEAVES), R(0)), R(1))
        self.assertEqual((targets["large_us"], targets["small_eu"], targets["schwellen"]), (R(88, 1000), R(968, 10000), R(1, 4)))

    def test_groups_must_add_up_to_100(self):
        self.assertIn("130 %", SchemeSettings(percents=(("anleihen", D(30)),)).problem())
        self.assertIsNone(SchemeSettings(percents=(("aktien", D(70)), ("anleihen", D(30)))).problem())
        self.assertIn("Aktien", SchemeSettings(percents=(("schwellen", D(20)),)).problem())
        for bad in (D(-1), D(101), D("NaN")):
            self.assertIsNotNone(SchemeSettings(percents=(("schwellen", bad),)).problem())
        for parts in ((("large", D(100)),), (("large_us", D(60)), ("large_eu", D(50))), (("large_us", D(0)),), (("mid_us", D(10)), ("mid_us", D(10)))):
            self.assertIsNotNone(SchemeSettings(assignments=(("a", parts),)).problem())

    def test_suggestions(self):
        for name, kind, isin, expected in (
                ("S&P 500 ACC", "ETF", "IE1", "large_us"), ("CORE EM IMI ACC", "ETF", "IE1", "schwellen"), ("MSCI EM SMALL CAP USD", "ETF", "IE1", "schwellen"),
                ("STOXX EUR MID200", "ETF", "DE1", "mid_eu"), ("S&P 400 US MID CAP", "ETF", "IE1", "mid_us"), ("MSCI JAPAN SMALL CAP", "ETF", "IE1", "small_jp"),
                ("FTSE EPRA EUR RL EST", "ETF", "LU1", "immobilien"), ("XETRA-GOLD", "etc", "DE1", "rohstoffe"), ("MSCI WORLD EUR", "ETF", "IE1", None),
                ("Aktie Gold AG", "stock", "DE1", "large_eu"), ("Alpha Inc", "stock", "US1", "large_us"), ("Beta", "stock", None, None),
                ("Bitcoin", "crypto", None, None), ("Bund 2030", "bond", "DE1", None), ("MID JAPAN", "ETF", "IE1", None)):
            with self.subTest(name=name):
                self.assertEqual(suggest(name, kind, isin), expected)

    def test_actual_against_target_with_split_and_exclusion(self):
        settings = SchemeSettings(assignments=(("w", (("large_us", D(70)), ("large_jp", D(10)))), ("x", ())))
        held = [("w", "Welt", "ETF", None, R(1000)), ("x", "Gold", "etc", None, R(500)), ("e", "EM IMI", "ETF", None, R(200)),
                ("s", "Aktie", "stock", "DE1", R(100)), ("n", "Ohne Kurs", "ETF", None, None), ("o", "Rätsel", "ETF", None, R(50))]
        report = scheme_report(held, settings)
        rows = {row.key: row for row in report.rows}
        self.assertEqual((report.total, report.outside), (R(1100), R(750)), "Rest der Aufteilung, Ausgenommenes und Offenes zählen nicht")
        self.assertEqual((rows["large_us"].amount, rows["large"].amount, rows["aktien"].amount), (R(700), R(900), R(1100)))
        self.assertEqual(rows["schwellen"].difference, R(200) - R(275))
        for parent, children in CHILDREN.items():
            if parent and children:
                self.assertEqual(rows[parent].amount, sum((rows[key].amount for key in children), R(0)))
        self.assertEqual({item.instrument_id: item.source for item in report.positions},
                         {"w": "eigen", "x": "ausgenommen", "e": "vorschlag", "s": "vorschlag", "n": "offen", "o": "offen"})
        without = scheme_report(held, settings, include_stocks=False)
        self.assertEqual((without.total, without.outside), (R(1000), R(850)))

    def test_new_money_and_empty_depot(self):
        report = scheme_report([], SchemeSettings(), new_money=R(1000))
        self.assertIsNone(report.rows[0].weight)
        self.assertEqual({row.key: row.share for row in report.money}["schwellen"], R(250))
        report = scheme_report([("a", "EM", "ETF", None, R(10000))], SchemeSettings(), new_money=R(10001, 100))
        self.assertEqual(sum((row.share for row in report.money), R(0)), R(10001, 100))
        self.assertEqual({row.key: row.share for row in report.money}["schwellen"], R(0))

    def test_storage_keeps_values_and_reports_damage(self):
        with TemporaryDirectory() as name:
            folder = Path(name)
            self.assertEqual(load_scheme(folder), SchemeSettings())
            value = SchemeSettings((("aktien", D("70.5")), ("anleihen", D("29.5"))), (("a", (("mid_us", D(40)),)), ("b", ())))
            save_scheme(folder, value)
            self.assertEqual(load_scheme(folder), value)
            with self.assertRaises(ApplicationError):
                save_scheme(folder, SchemeSettings(percents=(("aktien", D(1)),)))
            for text in ("{", "[]", '{"prozente": {"aktien": "1"}, "zuordnung": {}}'):
                (folder / SCHEME_NAME).write_text(text, encoding="utf-8")
                with self.assertRaises(ApplicationError):
                    load_scheme(folder)


class SchemePageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        store = SQLiteStore(folder / "v10.sqlite")
        store.migrate()
        depot = store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        self.share, self.fund, self.world = (store.save_instrument(InstrumentInput(name, kind, isin=isin), None).instrument_id for name, kind, isin in (
            ("Aktie Alpha", "stock", "DE0000000001"), ("Emerging Beta", "ETF", "DE0000000002"), ("World Gamma", "ETF", "DE0000000003")))
        self.workflow = ImportWorkflow(store, folder)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow).test_client()
        self.items = tuple(holding(depot.account_id, key, value) for key, value in ((self.share, "300"), (self.fund, "600"), (self.world, "100")))

    def request(self, call):
        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=lambda as_of, ids=(), **_kw: DepotHoldings(as_of, 3, self.items)):
            return unescape(call().get_data(as_text=True)).replace("\xa0", " ")

    def get(self, extra=""):
        return self.request(lambda: self.client.get(f"/neu/analyse?tab=ziele&date={date.today():%d.%m.%Y}{extra}", base_url=BASE_URL))

    def post(self, target, **data):
        self.get()
        with self.client.session_transaction(base_url=BASE_URL) as session:
            token = session["v10_csrf_token"]
        return self.request(lambda: self.client.post(f"/neu/analyse/zielschema/{target}", data={"_csrf_token": token, **data}, base_url=BASE_URL,
                                                     headers={"Origin": BASE_URL}, follow_redirects=True))

    def test_page_shows_scheme_suggestions_and_open_positions(self):
        text = self.get()
        self.assertIn("900,00 € zugeordnet", text)
        self.assertIn("Noch ohne Baustein: World Gamma (100,00 €)", text)
        self.assertIn("66,7 %", text)
        summary = text[text.index('id="an-target-summary"'):text.index('id="an-building"')]
        self.assertIn("noch keine Ziele", summary)
        self.assertIn("noch keine Regeln", summary)
        self.assertRegex(summary, r"Emerging|Schwellenländer")
        self.assertIn("600,00 € zugeordnet", self.get("&aktien=0"))
        money = self.get("&neu=1.000")
        self.assertIn('id="an-scheme-money-table"', money)
        self.assertIn("keine gültige Zahl", self.get("&neu=viel"))

    def test_assignment_split_exclusion_and_reset(self):
        text = self.post("zuordnung", papier=self.world, **{f"baustein_{self.world}": ["large_us", "large_eu", ""], f"anteil_{self.world}": ["70", "30", ""]})
        self.assertIn("Zuordnung gespeichert", text)
        self.assertNotIn("Noch ohne Baustein", text)
        self.assertIn("1.000,00 € zugeordnet", text)
        self.assertIn("bitte für jeden Baustein", self.post("zuordnung", papier=self.world, **{
            f"baustein_{self.world}": ["large_us", "large_eu"], f"anteil_{self.world}": ["70", ""]}))
        self.assertIn("auch den ersten Baustein", self.post("zuordnung", papier=self.world, **{
            f"baustein_{self.world}": ["", "large_eu"], f"anteil_{self.world}": ["", "30"]}))
        self.post("zuordnung", papier=self.fund, **{f"baustein_{self.fund}": "keiner", f"anteil_{self.fund}": ""})
        self.assertEqual(dict(self.workflow.get_scheme_settings().assignments),
                         {self.world: (("large_us", D(70)), ("large_eu", D(30))), self.fund: ()}, "andere Zuordnungen bleiben")
        self.post("zuordnung", papier=self.world, **{f"baustein_{self.world}": "", f"anteil_{self.world}": ""})
        self.assertEqual(dict(self.workflow.get_scheme_settings().assignments), {self.fund: ()})

    def test_targets_are_checked_saved_and_reset(self):
        values = {f"ziel_{key}": format(SchemeSettings().percent(key), "f") for keys in CHILDREN.values() for key in keys}
        self.assertIn("ergeben 130 % statt 100 %", self.post("ziele", **{**values, "ziel_anleihen": "30"}))
        self.assertEqual(self.workflow.get_scheme_settings(), SchemeSettings())
        self.assertIn("Ziele gespeichert", self.post("ziele", **{**values, "ziel_aktien": "69,5", "ziel_anleihen": "30,5"}))
        self.assertEqual(self.workflow.get_scheme_settings().percent("anleihen"), D("30.5"))
        self.assertEqual(self.workflow.get_last_change()[1], "Zielschema")
        self.post("ziele", vorgabe="1")
        self.assertEqual(self.workflow.get_scheme_settings().percents, ())


if __name__ == "__main__":
    unittest.main()
