from datetime import date
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from portman_v10.application.optimization_comparison import depot_selection, compare_weights, market_symbol
from portman_v10.application.contracts import DepotHolding, InstrumentIdentifier
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore

DAY = date(2026,12,10)
MASTERS = [NS(instrument_id="a",isin="AAA",name="Aktie A"), NS(instrument_id="b",isin="BBB",name="Aktie B"),
           NS(instrument_id="c",isin="CCC",name="Neu")]


def holding(key, amount, account="depot", currency="EUR", quantity=R(1)):
    return DepotHolding(account,key,DAY,DAY,R(1),quantity,"reported",market_value=ExactValue(amount) if amount is not None else None,
                        market_value_currency=currency)


def selection(items):
    return depot_selection(NS(items=tuple(items),as_of=DAY,data_revision=42),MASTERS)


class ComparisonTests(unittest.TestCase):
    def test_crypto_uses_manual_ticker_as_usd_pair_instead_of_pseudo_isin(self):
        ticker = InstrumentIdentifier("manual","ticker","standard","btc")
        coin = NS(instrument_id="k",isin="XC0000000001",name="Kryptowert",asset_type="crypto",identifiers=(ticker,))
        self.assertEqual(market_symbol(coin),"BTC-USD")
        self.assertEqual(market_symbol(NS(instrument_id="k",isin="XC0000000001",asset_type="crypto",identifiers=())),"XC0000000001")
        stock = NS(instrument_id="s",isin="AAA",asset_type="stock",identifiers=(InstrumentIdentifier("openfigi","ticker","GR","AAA1"),))
        self.assertEqual(market_symbol(stock),"AAA")
        data = depot_selection(NS(items=(holding("k","50"),holding("a","150")),as_of=DAY,data_revision=1),[MASTERS[0],coin])
        self.assertEqual({row["isin"] for row in data["items"]},{"AAA","BTC-USD"})
        self.assertEqual(compare_weights(data,("AAA","BTC-USD"))["total_eur"],"200.00")

    def test_multiple_depots_aggregate_and_current_weights_use_full_selected_budget(self):
        data = selection([holding("a","100"),holding("a","200","second"),holding("b","100")])
        result = compare_weights(data,("AAA","BBB"),[{"isin":"AAA","weight":"0.5"},{"isin":"BBB","weight":"0.5"}])
        self.assertEqual(result["total_eur"],"400.00")
        self.assertEqual([r["current_percent"] for r in result["rows"]],["75.00","25.00"])
        self.assertEqual([r["delta_pp"] for r in result["rows"]],["-25.00","25.00"])
        self.assertEqual([r["delta_eur"] for r in result["rows"]],["-100.00","100.00"])

    def test_subset_and_new_target_do_not_liquidate_excluded_holdings(self):
        data = selection([holding("a","300"),holding("b","100")])
        result = compare_weights(data,("AAA","CCC"),[{"isin":"AAA","weight":"0.5"},{"isin":"CCC","weight":"0.5"}])
        self.assertEqual(result["outside_count"],1)
        self.assertEqual(result["total_eur"],"300.00")
        self.assertEqual(result["rows"][1]["current_percent"],"0.00")
        self.assertEqual(result["rows"][1]["delta_eur"],"150.00")

    def test_partial_missing_foreign_or_unknown_quantity_prevents_fake_comparison(self):
        for bad in (holding("a",None,"second"),holding("a","10","second",currency="USD"),holding("a","10","second",quantity=None)):
            data = selection([holding("a","100"),bad,holding("b","100")])
            result = compare_weights(data,("AAA","BBB"))
            self.assertIsNotNone(result["error"])
            self.assertIsNone(result["ratios"])
            self.assertIsNone(result["rows"][0]["current_eur"])

    def test_zero_budget_and_unknown_symbol_are_explicit(self):
        data = selection([])
        self.assertIsNotNone(compare_weights(data,("AAA","BBB"))["error"])
        with self.assertRaises(ValueError):
            compare_weights(data,("UNKNOWN",))

    def test_workflow_uses_same_selection_for_risk_and_comparison(self):
        with TemporaryDirectory() as tmp:
            workflow = ImportWorkflow(SQLiteStore(Path(tmp)/"v10.sqlite"),Path(tmp))
            try:
                data=selection([holding("a","300"),holding("b","100")])
                cache=NS(price_matrix=lambda *a,**k: {"provider":"synthetic","dates":()})
                answer={"weights":[{"isin":"AAA","weight":"0.5"},{"isin":"BBB","weight":"0.5"}]}
                with patch.object(workflow,"market_data_cache",return_value=cache), patch("portman_v10.infrastructure.portfolio_optimizer.optimise",return_value=answer) as optimize:
                    result=workflow.optimise_market_cache(("AAA","BBB"),DAY,DAY,selection=data)
                self.assertEqual(optimize.call_args.args[3],{"AAA":R(3,4),"BBB":R(1,4)})
                self.assertEqual(result["comparison"]["revision"],42)
            finally:
                workflow.close()

    def test_short_selection_excludes_59_but_keeps_60(self):
        from portman_v10.application.optimization_comparison import eligible_selection
        data={"items":[{"isin":"A","name":"Kurz","valid_days":59},{"isin":"B","name":"Genug","valid_days":60}]}
        result=eligible_selection(data,("A","B","B"))
        self.assertEqual(result["symbols"],("B",))
        self.assertEqual(result["excluded"][0]["isin"],"A")
