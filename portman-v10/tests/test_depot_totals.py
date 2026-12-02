from datetime import date
import unittest

from portman_v10.application.contracts import DepotHolding
from portman_v10.application.depot_totals import depot_metric_totals, depot_return_totals
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue


def holding(instrument_id, *, market=None, market_currency=None, purchase=None, purchase_currency=None,
            gain=None, gain_currency=None, interest=None, interest_currency=None):
    return DepotHolding(
        "depot", instrument_id, date(2026, 1, 31), date(2026, 1, 31), None, None, "reported",
        market_value=ExactValue(market) if market is not None else None,
        market_value_currency=market_currency,
        purchase_value=ExactValue(purchase) if purchase is not None else None,
        purchase_value_currency=purchase_currency,
        gain_loss=ExactValue(gain) if gain is not None else None,
        gain_loss_currency=gain_currency,
        accrued_interest=ExactValue(interest) if interest is not None else None,
        accrued_interest_currency=interest_currency,
    )


class DepotTotalsTests(unittest.TestCase):
    def test_totals_sum_exactly_per_metric_and_currency_without_mixing(self):
        totals = depot_metric_totals((
            holding("eur-a", market="0.1", market_currency="EUR", purchase="0.08", purchase_currency="EUR"),
            holding("eur-b", market="0.2", market_currency="EUR", purchase="0.12", purchase_currency="EUR"),
            holding("usd", market="5", market_currency="USD", purchase="4", purchase_currency="USD"),
        ))
        values = {(item.metric, item.currency): item for item in totals}
        self.assertEqual((values[("market_value", "EUR")].amount, values[("market_value", "EUR")].completeness),
                         (ExactValue("0.3"), "complete"))
        self.assertEqual((values[("market_value", "USD")].amount, values[("market_value", "USD")].completeness),
                         (ExactValue("5"), "complete"))
        self.assertEqual(values[("purchase_value", "EUR")].amount, ExactValue("0.2"))
        self.assertEqual(values[("purchase_value", "USD")].amount, ExactValue("4"))

    def test_incomplete_and_unassigned_values_never_produce_partial_totals(self):
        totals = depot_metric_totals((
            holding("eur-known", market="10", market_currency="EUR", gain="2", gain_currency="EUR"),
            holding("eur-missing", market=None, market_currency="EUR", gain=None, gain_currency="EUR"),
            holding("currency-missing", market="7", market_currency=None, gain="1", gain_currency=None),
        ))
        values = {(item.metric, item.currency): item for item in totals}
        market_eur = values[("market_value", "EUR")]
        self.assertEqual((market_eur.amount, market_eur.completeness, market_eur.unavailable_count),
                         (None, "incomplete", 1))
        market_unknown = values[("market_value", None)]
        self.assertEqual((market_unknown.amount, market_unknown.completeness, market_unknown.unavailable_count),
                         (None, "unknown", 1))
        gain_eur = values[("gain_loss", "EUR")]
        self.assertEqual((gain_eur.amount, gain_eur.completeness), (None, "incomplete"))
        self.assertEqual(values[("gain_loss", None)].completeness, "unknown")

        self.assertEqual(values[("market_value", None)].unavailable_instrument_ids, ("currency-missing",))
        self.assertEqual(market_eur.unavailable_instrument_ids, ("eur-missing",))

    def test_missing_value_without_currency_is_not_reported_rather_than_unknown_currency(self):
        """29. November 2026: Ohne Wert und ohne Währung ist der Wert im Beleg nicht ausgewiesen (z. B. Stückzinsen
        bei Aktien, Position ohne Report) – keine fehlende Währung."""
        totals = depot_metric_totals((
            holding("aktie-a", market="10", market_currency="EUR"),
            holding("aktie-b", market="5", market_currency="EUR"),
            holding("ohne-report"),
        ))
        values = {(item.metric, item.currency): item for item in totals}
        interest = values[("accrued_interest", None)]
        self.assertEqual((interest.completeness, interest.holding_count, interest.unavailable_count),
                         ("not_reported", 3, 3))
        market_gap = values[("market_value", None)]
        self.assertEqual((market_gap.completeness, market_gap.unavailable_instrument_ids), ("not_reported", ("ohne-report",)))
        self.assertEqual(values[("market_value", "EUR")].amount, ExactValue("15"))


if __name__ == "__main__":
    unittest.main()


class DepotReturnTotalsTests(unittest.TestCase):
    """Nutzerwunsch 2. Dezember 2026: Wertentwicklung in % = Summe G/V ÷ Summe Kaufwert laut Report."""

    def test_ratio_is_exact_per_currency_over_identical_positions(self):
        returns = depot_return_totals((
            holding("a", purchase="100", purchase_currency="EUR", gain="30", gain_currency="EUR"),
            holding("a", purchase="100", purchase_currency="EUR", gain="30", gain_currency="EUR"),  # zweites Depot
            holding("b", purchase="100", purchase_currency="EUR", gain="-10", gain_currency="EUR"),
            holding("u", purchase="50", purchase_currency="USD", gain="5", gain_currency="USD"),
            holding("none"),  # nichts ausgewiesen: zählt nicht
        ))
        values = {item.currency: item for item in returns}
        self.assertEqual(values["EUR"].ratio, RationalAmount.from_decimal("50") / RationalAmount.from_decimal("300"))
        self.assertEqual((values["EUR"].holding_count, values["EUR"].unavailable_count), (3, 0))
        self.assertEqual(values["USD"].ratio, RationalAmount.from_decimal("0.1"))
        self.assertEqual(set(values), {"EUR", "USD"})

    def test_missing_or_mismatched_values_and_zero_purchase_give_unknown_not_zero(self):
        cases = {
            "gain fehlt": (holding("a", purchase="100", purchase_currency="EUR", gain="5", gain_currency="EUR"),
                           holding("b", purchase="100", purchase_currency="EUR")),
            "Kaufwert fehlt": (holding("a", purchase="100", purchase_currency="EUR", gain="5", gain_currency="EUR"),
                               holding("b", gain="3", gain_currency="EUR")),
            "Währung abweichend": (holding("a", purchase="100", purchase_currency="EUR", gain="5", gain_currency="USD"),),
            "Kaufwert 0": (holding("a", purchase="0", purchase_currency="EUR", gain="5", gain_currency="EUR"),),
        }
        for label, holdings in cases.items():
            with self.subTest(label):
                eur = next(item for item in depot_return_totals(holdings) if item.currency == "EUR")
                self.assertIsNone(eur.ratio)
        eur = next(item for item in depot_return_totals(cases["gain fehlt"]) if item.currency == "EUR")
        self.assertEqual((eur.holding_count, eur.unavailable_count), (2, 1))
