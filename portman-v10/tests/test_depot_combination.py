"""Nutzerwunsch 2. Dezember 2026: dasselbe Wertpapier aus mehreren Depots zusammenfassen (Kernregel)."""
from dataclasses import replace
from datetime import date
import unittest

from portman_v10.application.contracts import DepotHolding
from portman_v10.application.depot_totals import combine_holdings_by_instrument
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue

DAY = date(2026, 3, 31)


def q(text):
    return RationalAmount.from_decimal(text)


def holding(account_id, instrument_id="fonds", quantity="2", *, status="reported", report_as_of=DAY, market="200",
            purchase="150", gain="50", currency="EUR", entry="75", entry_source="reported", basis=None):
    return DepotHolding(
        account_id, instrument_id, DAY, report_as_of, q(quantity), q(quantity) if quantity is not None else None, status,
        market_value=ExactValue(market) if market is not None else None, market_value_currency=currency,
        purchase_value=ExactValue(purchase) if purchase is not None else None, purchase_value_currency=currency,
        gain_loss=ExactValue(gain) if gain is not None else None, gain_loss_currency=currency,
        entry_price=q(entry) if entry is not None else None, entry_price_currency=currency if entry is not None else None,
        entry_price_source=entry_source if entry is not None else None,
        entry_basis_quantity=q(basis) if basis is not None else None, security_wkn="A0B1C2")


class CombineHoldingsTests(unittest.TestCase):
    def test_sums_quantities_and_values_and_weights_entry_price_by_quantity(self):
        (item,) = combine_holdings_by_instrument((
            holding("depot-a", quantity="3", market="300", purchase="240", gain="60", entry="80"),
            holding("depot-b", quantity="1", market="100", purchase="90", gain="10", entry="90"),
        ))
        self.assertEqual(item.account_ids, ("depot-a", "depot-b"))
        self.assertEqual(item.current_quantity, q("4"))
        self.assertEqual((item.market_value, item.purchase_value, item.gain_loss),
                         (ExactValue("400"), ExactValue("330"), ExactValue("70")))
        self.assertEqual((item.entry_price, item.entry_price_currency, item.entry_price_source),
                         (q("82.5"), "EUR", "reported"))  # (80 × 3 + 90 × 1) ÷ 4
        self.assertEqual((item.status, item.report_as_of, item.security_wkn), ("reported", DAY, "A0B1C2"))

    def test_entry_price_uses_export_basis_quantity_and_is_calculated_when_one_part_is(self):
        (item,) = combine_holdings_by_instrument((
            holding("depot-a", quantity="3", entry="80", basis="1"),   # Bank-Einstand bezieht sich auf 1 Stück
            holding("depot-b", quantity="1", entry="90", entry_source="calculated"),
        ))
        self.assertEqual(item.entry_price, q("85"))  # (80 × 1 + 90 × 1) ÷ 2
        self.assertEqual(item.entry_price_source, "calculated")

    def test_unknown_part_makes_the_combined_value_unknown_not_partial(self):
        (item,) = combine_holdings_by_instrument((
            holding("depot-a", market=None, entry=None),
            holding("depot-b"),
        ))
        self.assertIsNone(item.market_value)
        self.assertIsNone(item.market_value_currency)
        self.assertIsNone(item.entry_price)
        self.assertEqual(item.purchase_value, ExactValue("300"))
        unknown_quantity = replace(holding("depot-b"), current_quantity=None)
        (item,) = combine_holdings_by_instrument((holding("depot-a"), unknown_quantity))
        self.assertIsNone(item.current_quantity)

    def test_different_currencies_are_not_added(self):
        (item,) = combine_holdings_by_instrument((holding("depot-a"), holding("depot-b", currency="USD")))
        self.assertIsNone(item.market_value)
        self.assertIsNone(item.purchase_value)
        self.assertIsNone(item.entry_price)

    def test_most_cautious_status_and_report_date_only_when_equal(self):
        (item,) = combine_holdings_by_instrument((
            holding("depot-a", status="calculated", report_as_of=date(2026, 2, 28)),
            holding("depot-b"),
        ))
        self.assertEqual((item.status, item.report_as_of), ("calculated", None))
        (item,) = combine_holdings_by_instrument((holding("depot-a", status="unknown"), holding("depot-b", status="calculated")))
        self.assertEqual(item.status, "unknown")

    def test_other_securities_stay_separate_in_order_of_first_appearance(self):
        combined = combine_holdings_by_instrument((
            holding("depot-a", "beta"), holding("depot-a", "alpha"), holding("depot-b", "beta"),
        ))
        self.assertEqual([(item.instrument_id, item.account_ids) for item in combined],
                         [("beta", ("depot-a", "depot-b")), ("alpha", ("depot-a",))])


class CombinedPriceAndReturnTests(unittest.TestCase):
    """10. Dezember 2026: Kursauswahl und Wertentwicklung der Zusammenfassung im Kern (vorher Weboberfläche)."""

    def priced(self, account_id, price, day, quantity="2", currency="EUR"):
        return replace(holding(account_id, quantity=quantity), price=ExactValue(price), price_currency=currency, price_date=day)

    def test_newest_price_date_wins_and_names_source_depot(self):
        (item,) = combine_holdings_by_instrument((self.priced("depot-a", "10", date(2026, 3, 30)),
                                                  self.priced("depot-b", "11", date(2026, 3, 31))))
        self.assertEqual((item.price, item.price_currency, item.price_date, item.price_account_id),
                         (ExactValue("11"), "EUR", date(2026, 3, 31), "depot-b"))

    def test_same_day_different_prices_larger_quantity_else_unknown(self):
        (item,) = combine_holdings_by_instrument((self.priced("depot-a", "10", DAY, quantity="5"),
                                                  self.priced("depot-b", "11", DAY, quantity="2")))
        self.assertEqual((item.price, item.price_account_id), (ExactValue("10"), "depot-a"))
        (item,) = combine_holdings_by_instrument((self.priced("depot-a", "10", DAY), self.priced("depot-b", "11", DAY)))
        self.assertEqual((item.price, item.price_date), (None, None), "Gleichstand: Kurs unbekannt, nie geraten")

    def test_same_price_everywhere_has_no_source_depot_and_undated_needs_agreement(self):
        (item,) = combine_holdings_by_instrument((self.priced("depot-a", "10", DAY), self.priced("depot-b", "10", DAY)))
        self.assertEqual((item.price, item.price_account_id), (ExactValue("10"), None))
        (item,) = combine_holdings_by_instrument((self.priced("depot-a", "10", None), self.priced("depot-b", "11", None)))
        self.assertIsNone(item.price)
        (item,) = combine_holdings_by_instrument((self.priced("depot-a", "10", None), self.priced("depot-b", "10", None)))
        self.assertEqual((item.price, item.price_date), (ExactValue("10"), None))

    def test_return_ratio_over_parts_and_per_position(self):
        from portman_v10.application.contracts import DepotHoldings
        from portman_v10.application.depot_totals import with_position_values
        parts = (holding("depot-a"), holding("depot-b", purchase="250", gain="-50", market="200"))
        (item,) = combine_holdings_by_instrument(parts)
        self.assertEqual(item.return_ratio, RationalAmount(0), "G/V 50 − 50 = 0 ÷ Kaufwert 400")
        (item,) = combine_holdings_by_instrument((holding("depot-a"), holding("depot-b", currency="USD")))
        self.assertIsNone(item.return_ratio, "zwei Währungen: unbekannt")
        enriched = with_position_values(DepotHoldings(DAY, 1, parts), include_combined=True)
        self.assertEqual([part.report_return_ratio for part in enriched.items], [RationalAmount(1, 3), RationalAmount(-1, 5)])
        self.assertEqual(len(enriched.combined), 1)
        self.assertEqual(with_position_values(DepotHoldings(DAY, 1, parts)).combined, ())


if __name__ == "__main__":
    unittest.main()
