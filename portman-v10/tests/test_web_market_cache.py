from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE = "http://127.0.0.1:8765"


class MarketCacheWebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.workflow = ImportWorkflow(SQLiteStore(root / "v10.sqlite"), root)
        self.addCleanup(self.workflow.close)
        self.app = create_app(self.workflow)
        self.client = self.app.test_client()
        self.form = dict(isin="US0378331005", start="2026-12-01", end="2026-12-09", provider="yahoo")
        self.client.get("/neu/kurscache", base_url=BASE)
        with self.client.session_transaction(base_url=BASE) as session:
            self.form["_csrf_token"] = session["v10_csrf_token"]

    def get(self, **kwargs):
        return self.client.get("/neu/kurscache", base_url=BASE, query_string={k:v for k,v in self.form.items() if k != "_csrf_token"}, **kwargs)

    def post(self, **kwargs):
        return self.client.post("/neu/kurscache/aktualisieren", base_url=BASE, data=self.form, **kwargs)

    def test_quality_page_is_offline_and_in_navigation(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("Netzabruf")):
            response = self.get()
        self.assertEqual(response.status_code, 200)
        text = response.get_data(as_text=True)
        self.assertIn('href="/neu/kurscache?oberflaeche=klassisch"', text)
        self.assertIn("Keine lokalen Kurse vorhanden", text)
        self.assertIn("Fehlende Wechselkurse", text)
        self.assertIn("Datenqualität prüfen", text)

    def test_csrf_and_invalid_input_do_not_start_network(self):
        with patch.object(self.workflow, "refresh_market_cache") as refresh:
            self.form["_csrf_token"] = "wrong"
            self.assertEqual(self.post().status_code, 403)
            with self.client.session_transaction(base_url=BASE) as session:
                self.form["_csrf_token"] = session["v10_csrf_token"]
            self.form["start"] = "2027-01-01"
            self.assertEqual(self.post().status_code, 400)
            refresh.assert_not_called()

    def test_background_refresh_progress_and_duplicate_start(self):
        started, release = Event(), Event()
        self.addCleanup(release.set)
        def refresh(*args):
            started.set()
            args[-1]("Wechselkurse werden geladen")
            release.wait(5)
            return {"reports": [{"instrument": "USD", "provider": "ecb", "updated": 5, "error": None}]}
        with patch.object(self.workflow, "refresh_market_cache", side_effect=refresh):
            self.assertEqual(self.post().status_code, 303)
            self.assertTrue(started.wait(2))
            self.assertEqual(self.post().status_code, 409)
            state = self.app.extensions["market_cache_job"]
            job = state["job"]
            status_url = "/neu/kurscache/status/" + job["id"]
            response = self.client.get(status_url, base_url=BASE)
            self.assertIn("Wechselkurse werden geladen", response.get_data(as_text=True))
            release.set()
            state["thread"].join(3)
            response = self.client.get(status_url, base_url=BASE, headers={"HX-Request": "true"})
            self.assertEqual(response.headers.get("HX-Refresh"), "true")
            self.assertIn("5 Kurs-/Wechselkurswerte abgeglichen", response.get_data(as_text=True))
            self.assertTrue(job["done"])

    def test_refresh_failure_still_allows_offline_quality(self):
        with patch.object(self.workflow, "refresh_market_cache", side_effect=OSError("offline")):
            self.post()
            self.app.extensions["market_cache_job"]["thread"].join(3)
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertIn("Vorhandene lokale Daten bleiben verfügbar", response.get_data(as_text=True))

    def test_workflow_refresh_includes_fx(self):
        from portman_v10.infrastructure.market_cache import MarketDataCache
        cache = MarketDataCache(Path(self.tmp.name) / "market.sqlite")
        calls = []
        def refresh(symbol, start, end, **kwargs):
            calls.append((symbol, kwargs))
            return {"instrument": symbol, "error": None}
        with patch.object(self.workflow, "market_data_cache", return_value=cache), patch.object(cache, "refresh", side_effect=refresh), patch.object(cache, "read", return_value=({"currency": "GBp"},)), patch.object(cache, "quality", return_value={}):
            self.workflow.refresh_market_cache("US0378331005", date(2026,12,1), date(2026,12,9))
        self.assertEqual(calls[1][0], "GBP")
        self.assertEqual(calls[1][1]["kind"], "fx")


    def test_bulk_button_works_without_isin_and_keeps_settings(self):
        self.form["isin"] = ""
        self.form["full"] = "1"
        result = {"reports": [], "total": 0, "skipped": 0}
        with patch.object(self.workflow, "refresh_all_market_cache", return_value=result) as refresh:
            response = self.client.post("/neu/kurscache/alle", base_url=BASE, data=self.form)
            self.assertEqual(response.status_code, 303)
            self.app.extensions["market_cache_job"]["thread"].join(3)
            args = refresh.call_args.args
            self.assertEqual(args[:4], (date(2026,12,1), date(2026,12,9), "yahoo", True))
        text = self.client.get(response.location, base_url=BASE).get_data(as_text=True)
        self.assertIn("Alle Wertpapiere aktualisieren", text)
        self.assertIn("Keine Wertpapiere in V10 erfasst", text)

    def test_bulk_workflow_paginates_deduplicates_and_loads_fx_once(self):
        from types import SimpleNamespace as NS
        from portman_v10.infrastructure.market_cache import MarketDataCache
        cache = MarketDataCache(Path(self.tmp.name) / "bulk.sqlite")
        pages = [NS(items=[NS(isin="US0378331005",name="A"),NS(isin=None,name="Ohne Kennung")], next_cursor="second"),
                 NS(items=[NS(isin="US0378331005",name="Doppelt"),NS(isin="IE00B4L5Y983",name="B")], next_cursor=None)]
        calls, progress = [], []
        def refresh(symbol, start, end, **kwargs):
            calls.append(symbol)
            return {"instrument":symbol,"provider":kwargs.get("provider","ecb"),"updated":1,"error":"kein Kurs" if symbol.startswith("US") else None}
        with patch.object(self.workflow,"list_instruments",side_effect=pages), patch.object(self.workflow,"market_data_cache",return_value=cache), patch.object(cache,"refresh",side_effect=refresh), patch.object(cache,"read",return_value=({"currency":"USD"},)):
            result = self.workflow.refresh_all_market_cache(date(2026,12,1),date(2026,12,9),progress=progress.append)
        self.assertEqual(calls, ["US0378331005","IE00B4L5Y983","USD"])
        self.assertEqual((result["total"],result["skipped"]),(2,1))
        self.assertEqual(len(result["reports"]),4)
        self.assertTrue(any("2 von 2" in item for item in progress))

    def test_bulk_workflow_loads_crypto_over_ticker_symbol(self):
        from types import SimpleNamespace as NS
        from portman_v10.application.contracts import InstrumentIdentifier
        from portman_v10.infrastructure.market_cache import MarketDataCache
        cache = MarketDataCache(Path(self.tmp.name) / "crypto.sqlite")
        coin = NS(isin="XC0000000001",name="Kryptowert",asset_type="crypto",identifiers=(InstrumentIdentifier("manual","ticker","standard","BTC"),))
        calls = []
        def refresh(symbol, start, end, **kwargs):
            calls.append(symbol)
            return {"instrument":symbol,"provider":"yahoo","updated":1,"error":None}
        with patch.object(self.workflow,"list_instruments",return_value=NS(items=[coin],next_cursor=None)), patch.object(self.workflow,"market_data_cache",return_value=cache), patch.object(cache,"refresh",side_effect=refresh), patch.object(cache,"read",return_value=()):
            result = self.workflow.refresh_all_market_cache(date(2026,12,1),date(2026,12,9))
        self.assertEqual(calls, ["BTC-USD"])
        self.assertEqual(result["total"], 1)

    def test_optimization_get_is_offline_and_post_calls_application(self):
        page = self.client.get("/neu/optimierung", base_url=BASE)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Minimum-Volatilität", page.get_data(as_text=True))
        for heading in ("1. Depot und Kurszeitraum", "2. Wertpapiere und Risikobudgets", "3. Anlageziel und Methode", "Erweiterte Modellparameter"):
            self.assertIn(heading, page.get_data(as_text=True))
        form = {**self.form, "symbols": "US0378331005\nIE00B4L5Y983", "method": "hrp", "cap": "100"}
        with patch.object(self.workflow,"optimise_market_cache",side_effect=ValueError("60 gemeinsame Kurstage erforderlich")) as optimize:
            response = self.client.post("/neu/optimierung",base_url=BASE,data=form)
            self.assertEqual(response.status_code,400)
            self.assertIn("60 gemeinsame Kurstage",response.get_data(as_text=True))
            self.assertEqual(optimize.call_args.args[0],("US0378331005","IE00B4L5Y983"))

    def test_optimization_displays_application_result(self):
        data = {"method":"min_volatility","weights":[{"isin":"US0378331005","percent":"50.00"}],
                "volatility_percent":"10.00","equal_weight_volatility_percent":"12.00","observations":120,
                "first":"2026-01-01","last":"2026-06-30","provider":"yahoo","annualisation":252,
                "library_version":"test","fingerprint":"snapshot","coverage":{"US0378331005":{"valid_days":120,"omitted_days":0}}}
        form = {**self.form,"symbols":"US0378331005 IE00B4L5Y983","method":"min_volatility","cap":"50"}
        with patch.object(self.workflow,"optimise_market_cache",return_value=data):
            response = self.client.post("/neu/optimierung",base_url=BASE,data=form)
        self.assertEqual(response.status_code,200)
        self.assertIn("50,00 %",response.get_data(as_text=True))
        self.assertIn("snapshot",response.get_data(as_text=True))
        self.assertIn('id="optimization-result"',response.get_data(as_text=True))
        self.assertIn('opt-weights-title',response.get_data(as_text=True))
        self.assertIn('opt-risk-title',response.get_data(as_text=True))

    def test_optimization_checkbox_selection_and_depot_scope(self):
        options={"as_of":"2026-12-10","revision":1,"items":[
            {"isin":"US0378331005","name":"Aktie A","held":True,"value_text":"300.00","value":"300/1","invalid":False},
            {"isin":"IE00B4L5Y983","name":"Fonds B","held":False,"value_text":"0.00","value":"0/1","invalid":False}],
            "depots":[{"id":"depot-a","name":"Mein Depot"}],"unvalued_positions":0,"unselectable_positions":0}
        with patch.object(self.workflow,"optimization_selection",return_value=options):
            response=self.client.get("/neu/optimierung",base_url=BASE)
            text=response.get_data(as_text=True)
            self.assertIn('type="checkbox" name="symbols"',text)
            self.assertIn("Aktie A",text)
            self.assertNotIn("<textarea",text)
            form={**self.form,"symbols":["US0378331005","IE00B4L5Y983"],"depot":"depot-a","as_of":"2026-12-10","method":"hrp","cap":"100"}
            with patch.object(self.workflow,"optimise_market_cache",side_effect=ValueError("60 gemeinsame Kurstage")) as optimize:
                response=self.client.post("/neu/optimierung",base_url=BASE,data=form)
            self.assertEqual(response.status_code,400)
            self.assertEqual(optimize.call_args.kwargs["account_ids"],("depot-a",))
            self.assertEqual(optimize.call_args.kwargs["as_of"],date(2026,12,10))
            self.assertIn('value="US0378331005" id="opt-1" checked',response.get_data(as_text=True))

    def test_comparison_table_shows_current_target_and_differences(self):
        data={"method":"min_volatility","weights":[{"isin":"US0378331005","percent":"50.00"}],
              "volatility_percent":"10.00","current_volatility_percent":"14.00","equal_weight_volatility_percent":"12.00",
              "observations":120,"first":"2026-01-01","last":"2026-06-30","provider":"yahoo","annualisation":252,
              "library_version":"test","fingerprint":"snapshot","coverage":{"US0378331005":{"valid_days":120,"omitted_days":0}},
              "comparison":{"as_of":"2026-12-10","revision":7,"outside_count":1,"unvalued_positions":0,
                            "unselectable_positions":0,"error":None,"total_eur":"400.00","rows":[
                            {"name":"Aktie A","isin":"US0378331005","current_percent":"75.00","target_percent":"50.00",
                             "delta_pp":"-25.00","current_eur":"300.00","target_eur":"200.00","delta_eur":"-100.00"}]}}
        form={**self.form,"symbols":["US0378331005","IE00B4L5Y983"],"method":"min_volatility","cap":"50"}
        with patch.object(self.workflow,"optimise_market_cache",return_value=data):
            response=self.client.post("/neu/optimierung",base_url=BASE,data=form)
        text=response.get_data(as_text=True)
        self.assertEqual(response.status_code,200)
        for expected in ["Istanteil","Zielanteil","Differenz<br>Prozentpunkte","75,00 %","50,00 %","-25,00 PP","-100,00 EUR","14,00 %"]:
            self.assertIn(expected,text)

    def test_short_histories_are_red_but_sixty_days_are_not(self):
        import re
        options={"as_of":"2026-12-10","revision":1,"items":[
            {"isin":"AAA","name":"Kurz","held":True,"value_text":"1.00","valid_days":59},
            {"isin":"BBB","name":"Genug","held":True,"value_text":"1.00","valid_days":60},
            {"isin":"CCC","name":"Leer","held":False,"value_text":"0.00","valid_days":0}],"depots":[]}
        with patch.object(self.workflow,"optimization_selection",return_value=options) as selection:
            response=self.client.get("/neu/optimierung?start=2026-01-01&end=2026-12-09&provider=eodhd&show_all=1",base_url=BASE)
        text=response.get_data(as_text=True)
        rows=re.findall(r'<tr([^>]*)>(.*?)</tr>',text,re.S)
        self.assertIn('opt-insufficient',next(attrs for attrs,body in rows if 'Kurz' in body))
        self.assertNotIn('opt-insufficient',next(attrs for attrs,body in rows if 'Genug' in body))
        self.assertIn('opt-insufficient',next(attrs for attrs,body in rows if 'Leer' in body))
        self.assertIn('59 · weniger als 60',text)
        self.assertEqual(selection.call_args.kwargs['provider'],'eodhd')
        self.assertEqual(selection.call_args.kwargs['start'],date(2026,1,1))

    def test_short_rows_are_unchecked_disabled_and_removed_from_post(self):
        options={"as_of":"2026-12-10","revision":1,"items":[
            {"isin":"AAA","name":"Kurz","held":True,"value_text":"1.00","valid_days":59},
            {"isin":"BBB","name":"Genug B","held":True,"value_text":"1.00","valid_days":60},
            {"isin":"CCC","name":"Genug C","held":True,"value_text":"1.00","valid_days":61}],"depots":[]}
        with patch.object(self.workflow,"optimization_selection",return_value=options):
            response=self.client.get("/neu/optimierung",base_url=BASE)
            text=response.get_data(as_text=True)
            self.assertIn('value="AAA" id="opt-1" disabled',text)
            self.assertNotIn('value="AAA" id="opt-1" checked',text)
            self.assertIn('Automatisch abgewählt',text)
            form={**self.form,"symbols":["AAA","BBB","CCC"],"method":"hrp","cap":"100"}
            with patch.object(self.workflow,"optimise_market_cache",side_effect=ValueError("gemeinsame Historie prüfen")) as optimize:
                self.client.post("/neu/optimierung",base_url=BASE,data=form)
            self.assertEqual(optimize.call_args.args[0],("BBB","CCC"))

    def test_too_few_remaining_symbols_do_not_call_optimizer(self):
        options={"items":[{"isin":"AAA","name":"Kurz","held":True,"value_text":"1.00","valid_days":0},
                          {"isin":"BBB","name":"Genug","held":True,"value_text":"1.00","valid_days":60}],"depots":[]}
        form={**self.form,"symbols":["AAA","BBB"]}
        with patch.object(self.workflow,"optimization_selection",return_value=options), patch.object(self.workflow,"optimise_market_cache") as optimize:
            response=self.client.post("/neu/optimierung",base_url=BASE,data=form)
            self.assertEqual(response.status_code,400)
            optimize.assert_not_called()
            self.assertIn("mindestens zwei Wertpapiere",response.get_data(as_text=True))

    def test_graphics_scroll_region_and_calculation_status_are_present(self):
        from portman_v10.web.neu import optimization_charts
        charts=optimization_charts({"weights":[{"isin":"A","percent":"60.00"}],"volatility_percent":"8.50", "equal_weight_volatility_percent":"10.00"})
        self.assertEqual(charts["weights"][0]["target"]["width"],"60.000")
        self.assertIsNone(charts["weights"][0]["current"]["width"])
        self.assertEqual(charts["risks"][1]["width"],"85.000")
        response=self.client.get("/neu/optimierung",base_url=BASE)
        text=response.get_data(as_text=True)
        self.assertIn('holdings-view optimization-view',text)
        self.assertIn('id="opt-progress"',text)
        self.assertIn('Berechnung läuft',text)
        self.assertIn('id="optimization-form"',text)
        css=(Path(__file__).parents[1]/"src/portman_v10/web/static/css/neu.css").read_text(encoding="utf-8")
        self.assertIn('.holdings-view.optimization-view { display:block;',css)
        self.assertIn('overflow-y:scroll',css)

    def test_additional_methods_and_model_parameters_in_form(self):
        page=self.client.get("/neu/optimierung",base_url=BASE).get_data(as_text=True)
        for method in ["max_sharpe","efficient_return","efficient_risk","max_utility","equal_weight","inverse_volatility","max_return",
                       "min_semivariance", "semivariance_return", "min_cvar", "cvar_return", "min_cdar", "cdar_return",
                       "risk_parity", "max_diversification", "min_correlation", "tracking_return", "min_turnover",
                       "min_max_drawdown", "min_mad", "min_average_loss", "regularized_volatility", "max_entropy_return",
                       "kelly", "min_drawdown_rms", "min_worst_day", "robust_return", "max_entropy_risk",
                       "max_sortino", "max_omega", "min_regret", "min_window_risk", "return_turnover",
                       "ewma_min_volatility", "kelly_cvar", "cvar_turnover", "risk_budget", "tracking_cvar", "robust_cvar", "return_cvar", "min_volatility_spread", "max_window_return"]:
            self.assertIn('value="'+method+'"',page)
        form={**self.form,"symbols":["US0378331005","IE00B4L5Y983"],"method":"efficient_risk","cap":"80",
              "risk_free_rate":"3","target_return":"9","target_risk":"12","risk_aversion":"4", "beta":"97.5", "regularization":"2.5", "robustness":"3.5", "ratio_target":"2.5", "turnover_limit":"7.5", "ewma_halflife":"21", "cvar_limit":"0.5", "minimum_effective":"1.75"}
        with patch.object(self.workflow,"optimise_market_cache",side_effect=ValueError("test")) as optimize:
            self.client.post("/neu/optimierung",base_url=BASE,data=form)
        self.assertEqual(optimize.call_args.kwargs["options"]["target_risk"],"0.12")
        self.assertEqual(optimize.call_args.kwargs["options"]["risk_aversion"],"4")
        self.assertEqual(optimize.call_args.kwargs["options"]["beta"],"0.975")
        self.assertEqual(optimize.call_args.kwargs["options"]["regularization"],"2.5")
        self.assertEqual(optimize.call_args.kwargs["options"]["robustness"],"3.5")
        self.assertEqual(optimize.call_args.kwargs["options"]["ratio_target"],"0.025")
        self.assertEqual(optimize.call_args.kwargs["options"]["turnover_limit"],"0.075")
        self.assertEqual(optimize.call_args.kwargs["options"]["ewma_halflife"],"21")
        self.assertEqual(optimize.call_args.kwargs["options"]["cvar_limit"],"0.005")
        self.assertEqual(optimize.call_args.kwargs["options"]["minimum_effective"],"1.75")

    def test_method_tabs_cover_every_method_once_and_restore_selected_group(self):
        from portman_v10.web.market_cache import METHODS, METHOD_GROUPS
        from html.parser import HTMLParser
        grouped = [code for group in METHOD_GROUPS for code, _ in group["methods"]]
        self.assertEqual(len(grouped), len(set(grouped)))
        self.assertEqual(set(grouped), {code for code, _ in METHODS})
        class MethodParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.choices, self.panels = [], []
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "input" and attrs.get("name") == "method":
                    self.choices.append(attrs)
                if tag == "section" and "data-method-panel" in attrs:
                    self.panels.append(attrs)
        for selected, group in [("min_cvar", "verluste"), ("return_turnover", "depot"), ("max_omega", "kennzahlen"),
                                ("ewma_min_volatility", "rendite"), ("kelly_cvar", "kennzahlen"), ("cvar_turnover", "depot"), ("risk_budget", "streuung"), ("tracking_cvar", "depot"), ("robust_cvar", "verluste"), ("return_cvar", "rendite"), ("min_volatility_spread", "streuung"), ("max_window_return", "rendite")]:
            with self.subTest(selected=selected):
                page = self.client.get("/neu/optimierung", base_url=BASE, query_string={"method":selected}).get_data(as_text=True)
                parser = MethodParser()
                parser.feed(page)
                self.assertEqual(len(parser.choices), 44)
                self.assertTrue(all(choice["type"] == "radio" for choice in parser.choices))
                self.assertEqual([choice["value"] for choice in parser.choices if "checked" in choice], [selected])
                self.assertEqual(len(parser.panels), 5)
                self.assertTrue(all("hidden" not in panel for panel in parser.panels), "Ohne JavaScript müssen alle Gruppen nutzbar bleiben.")
                self.assertIn('data-active-group="'+group+'"', page)

    def test_method_tab_selection_survives_calculation_error(self):
        form = {**self.form, "symbols":["US0378331005", "IE00B4L5Y983"], "method":"return_turnover", "cap":"80"}
        with patch.object(self.workflow, "optimise_market_cache", side_effect=ValueError("Budget nicht erfüllbar")) as optimize:
            response = self.client.post("/neu/optimierung", base_url=BASE, data=form)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(optimize.call_args.args[4], "return_turnover")
        page = response.get_data(as_text=True)
        self.assertIn('data-active-group="depot"', page)
        self.assertIn('value="return_turnover" checked', page)
        self.assertIn("Budget nicht erfüllbar", page)

    def test_risk_budget_inputs_preserve_values_and_only_forward_selected_symbols(self):
        items = [{"isin": symbol, "name": name, "held": True, "valid_days":120, "value_text":"100.00"}
                 for symbol, name in [("US0378331005", "Test A"), ("IE00B4L5Y983", "Test B"), ("DE0000000001", "Test C")]]
        form = {**self.form, "symbols":["US0378331005", "IE00B4L5Y983"], "method":"risk_budget",
                "risk_budget_US0378331005":"3", "risk_budget_IE00B4L5Y983":"1", "risk_budget_DE0000000001":"-9"}
        with patch.object(self.workflow, "optimization_selection", return_value={"items":items, "depots":[]}), \
             patch.object(self.workflow, "optimise_market_cache", side_effect=ValueError("Risikobudget-Test")) as optimize:
            response = self.client.post("/neu/optimierung", base_url=BASE, data=form)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(optimize.call_args.kwargs["options"]["risk_budgets"], {"US0378331005":"3", "IE00B4L5Y983":"1"})
        page = response.get_data(as_text=True)
        self.assertIn('name="risk_budget_US0378331005" value="3"', page)
        self.assertIn('value="risk_budget" checked', page)
        self.assertIn('data-active-group="streuung"', page)

    def test_budget_charts_keep_signed_risk_and_tail_values_and_tracking_curve_gaps(self):
        from portman_v10.web.neu import optimization_charts
        data = {"risk_budget_targets":[{"isin":"A", "target":75}, {"isin":"B", "target":25}],
                "risk_contributions":[{"isin":"A", "risk_percent":120, "weight":60}, {"isin":"B", "risk_percent":-20, "weight":40}],
                "window_models":[{"first":"2025-01-01", "last":"2025-01-20", "observations":20}]*3,
                "metrics":[{"label":"Optimierte Auswahl", "window_cvars":[-1,2,3]}],
                "tracking_cvar_curve":[{"limit_percent":0, "turnover_percent":10, "tracking_percent":2, "cvar_percent":-.1, "selected":False, "error":None},
                                       {"limit_percent":1, "turnover_percent":None, "tracking_percent":None, "cvar_percent":None, "selected":False, "error":"Nicht erfüllbar"},
                                       {"limit_percent":2, "turnover_percent":0, "tracking_percent":0, "cvar_percent":1, "selected":True, "error":None}]}
        charts = optimization_charts(data)
        budget = charts["risk_budgets"]
        self.assertTrue(budget["constrained"])
        self.assertEqual(budget["deviation"], "45,00")
        self.assertEqual(budget["low"], "−20,00")
        self.assertEqual(budget["rows"][1]["cells"][1]["x"], "0.00")
        self.assertEqual(charts["cvar_windows"]["low"], "−1,00")
        self.assertEqual(charts["cvar_windows"]["rows"][0]["worst"], "3,00")
        curve = charts["tracking_cvar"]
        self.assertEqual(len(curve["segments"]), 2)
        self.assertIsNone(curve["points"][1]["y"])
        self.assertEqual(curve["points"][2]["y"], "250.00")
        self.assertTrue(curve["points"][2]["selected"])

    def test_return_and_spread_charts_keep_negative_values_gaps_and_missing_current(self):
        from portman_v10.web.neu import optimization_charts
        data = {"metrics":[{"label":"Ist-Auswahl", "cvar":-.1, "return":-3, "effective_positions":1.5, "risk":2},
                           {"label":"max_window_return", "window_returns":[-2,1,-1]}],
                "window_models":[{"first":"2025-01-01", "last":"2025-01-20", "observations":20}]*3,
                "return_cvar_curve":[{"limit_percent":0, "return_percent":-2, "cvar_percent":-.05, "selected":True, "error":None},
                                     {"limit_percent":.1, "return_percent":None, "cvar_percent":None, "selected":False, "error":"Nicht erfüllt"},
                                     {"limit_percent":.2, "return_percent":-1, "cvar_percent":.2, "selected":False, "error":None}],
                "spread_curve":[{"minimum":1, "risk_percent":1, "effective_positions":1.1, "selected":False, "error":None},
                                 {"minimum":2, "risk_percent":2, "effective_positions":2, "selected":True, "error":None}],
                "spread_reference_weights":[{"isin":"A", "current":None, "standard":80, "spread":50}]}
        charts = optimization_charts(data)
        curve = charts["return_cvar"]
        self.assertEqual(len(curve["segments"]), 2)
        self.assertIsNone(curve["points"][1]["y"])
        self.assertEqual(curve["points"][0]["y_text"], "−2,00")
        self.assertEqual(curve["references"][0]["x_text"], "−0,10")
        self.assertTrue(curve["points"][0]["selected"])
        self.assertLess(float(curve["points"][2]["y"]), float(curve["points"][0]["y"]))
        self.assertEqual(charts["spread_constraint"]["points"][1]["detail"], "Erreichte effektive Positionen 2,00")
        self.assertEqual(len(charts["spread_weights"][0]["cells"]), 2)
        windows = charts["return_windows"]
        self.assertEqual(windows["low"], "−2,00")
        self.assertEqual(windows["rows"][0]["worst"], "−2,00")
        self.assertEqual(windows["rows"][0]["cells"][0]["x"], "0.00")
        self.assertGreater(float(windows["rows"][0]["cells"][0]["width"]), 0)
        self.assertIsNone(optimization_charts({"metrics":[]})["spread_constraint"])

    def test_minimum_spread_parameter_survives_calculation_error(self):
        form = {**self.form, "symbols":["US0378331005", "IE00B4L5Y983"], "method":"min_volatility_spread", "minimum_effective":"2.01"}
        with patch.object(self.workflow, "optimise_market_cache", side_effect=ValueError("Mindestzahl nicht erreichbar")) as optimize:
            response = self.client.post("/neu/optimierung", base_url=BASE, data=form)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(optimize.call_args.kwargs["options"]["minimum_effective"], "2.01")
        page = response.get_data(as_text=True)
        self.assertIn('name="minimum_effective" value="2.01"', page)
        self.assertIn('value="min_volatility_spread" checked', page)
        self.assertIn('data-active-group="streuung"', page)

    def test_frontier_geometry_includes_negative_return(self):
        from portman_v10.web.neu import optimization_charts
        model={"weights":[],"metrics":[{"risk":10,"return":-2,"risk_percent":"10.00","return_percent":"-2.00","label":"Ist-Auswahl"}],
               "frontier":[{"risk":5,"return":-1},{"risk":12,"return":3}]}
        chart=optimization_charts(model)["frontier"]
        self.assertEqual(len(chart["points"]),1)
        self.assertTrue(20 <= float(chart["points"][0]["y"]) <= 270)
        self.assertIn("2,00",chart["points"][0]["return_text"])
        self.assertTrue(chart["points"][0]["return_text"].startswith("−"))

    def test_batch_comparison_renders_heatmap_and_frontier(self):
        from test_portfolio_optimizer import matrix
        from portman_v10.infrastructure.portfolio_optimizer import compare_methods
        from portman_v10.domain.rational import RationalAmount as R
        data=compare_methods(matrix(),".8",current_ratios={"A":R(7,10), "B":R(3,10)}, options={"target_return":"100"})
        data["coverage"]={key:{"valid_days":120,"omitted_days":0} for key in ["A","B"]}
        form={**self.form,"symbols":["US0378331005","IE00B4L5Y983"],"method":"min_volatility","cap":"80"}
        with patch.object(self.workflow,"optimise_market_cache",return_value=data) as optimize:
            response=self.client.post("/neu/optimierung/vergleich",base_url=BASE,data=form)
        self.assertEqual(response.status_code,200)
        self.assertTrue(optimize.call_args.kwargs["compare"])
        text=response.get_data(as_text=True)
        for expected in ["opt-kpis", "Was bedeutet das Ergebnis für die Auswahl?", "Zielgewichtung und Umschichtung", "Datenbasis und Berechnungsdetails", "Prozentpunkte", "opt-heatmap", "opt-comparison-table", "Rendite p. a.", "Gewählt", "Name nicht verfügbar", "Rendite &amp; Risiko: Renditeziele", "Effizienzkurve","Nicht berechenbare Methoden","Maximale Sharpe-Ratio",
                         "opt-loss-downside", "opt-loss-cvar", "opt-loss-cdar", "Bilderklärung:", "additive Rückgänge",
                         "opt-contributions-title", "opt-diversification-title", "opt-rebalancing-title",
                         "Minimum-Korrelation", "Minimale Umschichtung bei Risikolimit",
                         "opt-loss-max_drawdown", "opt-loss-mad", "opt-loss-average_loss",
                         "opt-drawdown-history-title", "opt-concentration-title", "kein unabhängiger Backtest",
                         "opt-growth-title", "opt-estimates-title", "opt-loss-worst_day", "opt-loss-drawdown_rms",
                         "kein kalibriertes Konfidenzintervall", "Log-% p. a.",
                         "opt-ratio-sortino", "opt-ratio-omega", "opt-ratio-max_regret", "Prozentpunkte",
                         "keine vorab handelbare Strategie", "opt-windows-title", "opt-budget-title",
                         "opt-dashboard", "opt-metric-card", "opt-chart-body",
                         "opt-ewma-profile-title", "opt-ewma-risk-title", "opt-cvar-growth-title", "opt-cvar-budget-title", "opt-risk-budgets-title", "opt-tracking-cvar-title", "opt-cvar-windows-title", "opt-return-cvar-title", "opt-spread-constraint-title", "opt-spread-weights-title", "opt-return-windows-title"]:
            self.assertIn(expected,text)
        from html.parser import HTMLParser
        class ExplanationParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.figures = []
                self.current = None
            def handle_starttag(self, tag, attrs):
                if tag == "figure":
                    self.current = False
                elif tag == "p" and self.current is not None and "opt-explanation" in dict(attrs).get("class", "").split():
                    self.current = True
            def handle_endtag(self, tag):
                if tag == "figure":
                    self.figures.append(self.current)
                    self.current = None
        parser = ExplanationParser()
        parser.feed(text)
        self.assertGreaterEqual(len(parser.figures), 34)
        self.assertTrue(all(parser.figures), "Jede Grafik braucht eine Bilderklärung innerhalb ihrer Figure.")

    def test_loss_diagram_handles_negative_cvar_and_zero_risk(self):
        from portman_v10.web.neu import optimization_charts
        result = {"metrics": [{"label": "A", "cvar": -2, "downside": 0, "cdar": 0},
                              {"label": "B", "cvar": 3, "downside": 1, "cdar": 0}]}
        charts = {row["key"]: row for row in optimization_charts(result)["losses"]}
        self.assertEqual(charts["cvar"]["zero"], "160.00")
        self.assertEqual(charts["cvar"]["rows"][0]["x"], "0.00")
        self.assertEqual(charts["cvar"]["rows"][0]["width"], "160.00")
        self.assertEqual(charts["cvar"]["rows"][1]["x"], "160.00")
        self.assertEqual(charts["cdar"]["rows"][0]["width"], "0.00")

    def test_structure_diagrams_handle_signed_contributions_and_missing_current(self):
        from portman_v10.web.neu import optimization_charts
        model = {"risk_contributions": [{"isin":"A", "weight":80, "risk_percent":120},
                                        {"isin":"B", "weight":20, "risk_percent":-20}],
                 "metrics": [{"label":"Ziel", "diversification":1.5, "turnover":None, "tracking_error":None}]}
        charts = optimization_charts(model)
        self.assertIsNone(charts["rebalancing"])
        self.assertEqual(charts["contributions"]["low"], "−20,00")
        self.assertEqual(charts["contributions"]["high"], "120,00")
        self.assertEqual(charts["contributions"]["rows"][1]["risk"]["x"], "0.00")
        self.assertGreater(float(charts["contributions"]["rows"][1]["risk"]["width"]), 0)
        self.assertEqual(charts["diversification"][0]["width"], "100.000")
        model["metrics"] = [{"label":"Ist", "turnover":0, "tracking_error":0},
                            {"label":"Ziel", "turnover":100, "tracking_error":5}]
        chart = optimization_charts(model)["rebalancing"]
        self.assertEqual(chart["points"][0]["x"], "60.00")
        self.assertEqual(chart["points"][0]["y"], "270.00")
        self.assertEqual(chart["points"][1]["x"], "620.00")
        self.assertTrue(20 <= float(chart["points"][1]["y"]) < 270)

    def test_drawdown_plot_and_concentration_keep_units_and_zero_series(self):
        from portman_v10.web.neu import optimization_charts
        data = {"history_observations": 61,
                "drawdown_history": [{"label":"Optimierte Auswahl", "points":[
                    {"index":0,"date":"2025-01-01","value":0},
                    {"index":30,"date":"2025-01-31","value":10},
                    {"index":60,"date":"2025-03-02","value":0}]}],
                "metrics":[{"label":"Ziel","weight_entropy":100,"effective_positions":2}]}
        charts = optimization_charts(data)
        chart = charts["history"]
        self.assertEqual(chart["series"][0]["maximum"], "10,00")
        self.assertTrue(chart["series"][0]["line"].startswith("60.00,20.00"))
        self.assertTrue(chart["series"][0]["line"].endswith("620.00,20.00"))
        middle = chart["series"][0]["line"].split()[1].split(",")
        self.assertEqual(float(middle[0]), 340)
        self.assertGreater(float(middle[1]), 250)
        self.assertTrue(chart["yticks"][-1]["label"].startswith("−"))
        self.assertEqual(charts["concentration"][0]["width"], "100.000")
        self.assertEqual(charts["concentration"][0]["effective"], "2,00")
        data["drawdown_history"][0]["points"][1]["value"] = 0
        zero = optimization_charts(data)["history"]
        self.assertTrue(all(point.endswith(",20.00") for point in zero["series"][0]["line"].split()))

    def test_growth_and_uncertainty_plots_handle_negative_and_missing_values(self):
        from portman_v10.web.neu import optimization_charts
        data = {"metrics":[{"label":"A", "log_growth":2, "return":4, "cautious_return":-2, "mean_uncertainty":3},
                           {"label":"B", "log_growth":-2, "return":-1, "cautious_return":-3, "mean_uncertainty":1},
                           {"label":"Unbekannt", "log_growth":None}]}
        charts = optimization_charts(data)
        growth = charts["growth"]
        self.assertEqual(len(growth["rows"]), 2)
        self.assertEqual(growth["zero"], "200.00")
        self.assertEqual(growth["rows"][1]["x"], "0.00")
        self.assertEqual(growth["rows"][1]["width"], "200.00")
        estimate = charts["estimates"]
        self.assertEqual(estimate["low"], "−3,00")
        self.assertEqual(estimate["high"], "4,00")
        self.assertEqual(estimate["rows"][0]["nominal_x"], "390.00")
        self.assertEqual(estimate["rows"][1]["adjusted_x"], "10.00")
        for row in estimate["rows"]:
            self.assertLess(float(row["adjusted_x"]), float(row["nominal_x"]))
        empty = optimization_charts({"metrics":[{"label":"Unbekannt", "log_growth":None}]})
        self.assertIsNone(empty["growth"])
        self.assertIsNone(empty["estimates"])

    def test_ratio_diagrams_preserve_units_negative_sortino_and_unknown_ratios(self):
        from portman_v10.web.neu import optimization_charts
        data = {"metrics":[{"label":"A", "sortino":-2, "omega":.5, "max_regret":1},
                           {"label":"B", "sortino":2, "omega":2, "max_regret":0},
                           {"label":"Unbekannt", "sortino":None, "omega":None, "max_regret":3}]}
        charts = {row["key"]:row for row in optimization_charts(data)["ratios"]}
        self.assertEqual(charts["sortino"]["unit"], "×")
        self.assertEqual(charts["omega"]["unit"], "×")
        self.assertEqual(charts["max_regret"]["unit"], "Prozentpunkte")
        self.assertEqual(len(charts["sortino"]["rows"]), 2)
        self.assertEqual(charts["sortino"]["zero"], "200.00")
        self.assertEqual(charts["sortino"]["rows"][0]["x"], "0.00")
        self.assertEqual(charts["sortino"]["rows"][0]["width"], "200.00")
        self.assertEqual(charts["omega"]["rows"][0]["value"], "0,50")
        self.assertEqual(charts["max_regret"]["rows"][1]["width"], "0.00")
        missing = optimization_charts({"metrics":[{"label":"Unbekannt", "sortino":None, "omega":None}]})
        self.assertEqual(missing["ratios"], [])

    def test_window_and_budget_charts_use_separate_scales(self):
        from portman_v10.web.neu import optimization_charts
        data = {"volatility_percent":"10", "equal_weight_volatility_percent":"20",
                "window_models":[{"first":"2025-01-01", "last":"2025-01-20", "observations":20} for _ in range(3)],
                "metrics":[{"label":"Ziel", "window_risks":[5,10,15], "turnover":25}],
                "parameters":{"turnover_limit":".25"}}
        charts = optimization_charts(data)
        self.assertEqual(charts["windows"]["scale"], "15,00")
        self.assertEqual(charts["windows"]["rows"][0]["cells"][2]["width"], "100.000")
        self.assertEqual(charts["risks"][1]["width"], "50.000")
        self.assertEqual(charts["turnover"]["marker"], "25.000")
        self.assertEqual(charts["turnover"]["rows"][0]["width"], "25.000")
        self.assertIsNone(optimization_charts({"metrics":[]})["turnover"])

    def test_ewma_and_cvar_diagnostics_keep_negative_values_and_curve_gaps(self):
        from portman_v10.web.neu import optimization_charts
        data = {"volatility_percent":"10", "equal_weight_volatility_percent":"20",
                "metrics":[{"label":"A", "risk":10, "return":-2, "ewma_risk":12, "cvar":-1, "log_growth":-2},
                           {"label":"B", "risk":8, "return":1, "ewma_risk":6, "cvar":.3, "log_growth":1}],
                "ewma_model":{"observations":3, "half_life":2, "effective_observations":2.5, "uniform_percent":100/3,
                              "profile":[{"index":0,"date":"2025-01-01","weight_percent":20},
                                         {"index":1,"date":"2025-01-02","weight_percent":30},
                                         {"index":2,"date":"2025-01-03","weight_percent":50}]},
                "parameters":{"cvar_limit":".0015"},
                "cvar_budget_curve":[{"budget_percent":0,"cvar_percent":.3,"selected":False,"error":None},
                                     {"budget_percent":5,"cvar_percent":None,"selected":False,"error":"Nicht erfüllbar"},
                                     {"budget_percent":10,"cvar_percent":.2,"selected":True,"error":None},
                                     {"budget_percent":100,"cvar_percent":-.1,"selected":False,"error":None}]}
        charts = optimization_charts(data)
        self.assertEqual(charts["ewma_risks"]["scale"], "12,00")
        self.assertEqual(charts["ewma_risks"]["rows"][0]["cells"][1]["width"], "100.000")
        self.assertEqual(charts["risks"][1]["width"], "50.000")
        self.assertTrue(charts["ewma_profile"]["line"].startswith("60.00,"))
        self.assertTrue(charts["ewma_profile"]["line"].split()[-1].startswith("620.00,"))
        self.assertEqual(charts["cvar_growth"]["limit"], "0,15")
        self.assertEqual(charts["cvar_growth"]["points"][0]["cvar"], "−1,00")
        self.assertEqual(len(charts["cvar_budget"]["segments"]), 2)
        self.assertIsNone(charts["cvar_budget"]["points"][1]["y"])
        self.assertEqual(charts["cvar_budget"]["points"][-1]["cvar"], "−0,10")
        self.assertTrue(charts["cvar_budget"]["points"][2]["selected"])
