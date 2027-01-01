"""Vermögen je Bankinstitut (7. Dezember 2026): exakte Summen je Währung; unbekannt bleibt unbekannt, nie 0.
Alle Werte sind synthetisch."""
from datetime import date
import unittest

from portman_v10.application.contracts import Account, BalanceLine, DepotMetricTotal, Overview
from portman_v10.application.institution_totals import NO_INSTITUTION, CurrencyTotal, previous_month_end, profile_change, wealth_by_institution
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue

DAY = date(2026, 12, 31)


def cash(account_id, name, institution, currency="EUR", subtype="checking", active=True, include_in_total=True):
    return Account(account_id, name, "cash", subtype, institution, currency, None, active, 1,
                   include_in_total=include_in_total)


def depot(account_id, name, institution, active=True, include_in_total=True):
    return Account(account_id, name, "position", "depot", institution, None, None, active, 1,
                   include_in_total=include_in_total)


def line(account_id, value, currency="EUR", instrument_id=None):
    return BalanceLine(account_id, ExactValue(value) if value is not None else None, currency, instrument_id,
                       "complete" if value is not None else "unknown")


def market(value, currency="EUR", completeness="complete"):
    return (DepotMetricTotal("market_value", currency, ExactValue(value) if value is not None else None, completeness, 1,
                             0 if completeness == "complete" else 1),
            DepotMetricTotal("gain_loss", currency, ExactValue("999"), "complete", 1, 0))


def texts(totals):
    return [(total.currency, total.amount.text if total.amount else None, total.unavailable_count) for total in totals]


class WealthByInstitutionTests(unittest.TestCase):
    def test_profile_allocation_uses_known_eur_cash_and_total_wealth(self):
        from portman_v10.application.institution_totals import profile_allocation
        from portman_v10.domain.rational import RationalAmount
        accounts = (cash("a", "Cash A", "Bank"), cash("unknown", "Unbekannt", "Bank"),
                    cash("usd", "Dollar", "Bank", "USD"), depot("d", "Depot", "Bank"))
        overview = Overview(DAY, 1, (line("a", "250"), line("usd", "100", "USD")))
        result = wealth_by_institution(accounts, overview, {"d": market("750")})
        allocation = profile_allocation(result)
        self.assertEqual((allocation.cash_ratio, allocation.securities_ratio),
                         (RationalAmount(1, 4), RationalAmount(3, 4)))
        self.assertTrue(allocation.incomplete)
        self.assertTrue(allocation.other_currency)
        no_cash = wealth_by_institution((depot("d", "Depot", "Bank"),), Overview(DAY, 1, ()), {"d": market("750")})
        self.assertEqual(profile_allocation(no_cash).securities_ratio, RationalAmount(1))
        empty = wealth_by_institution((), Overview(DAY, 1, ()), {})
        self.assertIsNone(profile_allocation(empty).cash_ratio)


    def test_profile_history_uses_exact_eur_totals_and_requested_boundaries(self):
        from portman_v10.application.institution_totals import profile_history_dates, profile_value_point
        from portman_v10.domain.rational import RationalAmount
        accounts = (cash("a", "Cash A", "Bank"), cash("b", "Cash B", "Bank"),
                    cash("usd", "Dollar", "Bank", "USD"), cash("excluded", "Excluded", "Bank", include_in_total=False),
                    depot("d", "Depot", "Bank"))
        overview = Overview(DAY, 1, (line("a", "100"), line("b", None), line("usd", "25", "USD"), line("excluded", "99")))
        totals = wealth_by_institution(accounts, overview, {"d": market("500")})
        cash_point = profile_value_point(DAY, totals.cash)
        wealth_point = profile_value_point(DAY, totals.wealth)
        self.assertEqual((cash_point.amount, cash_point.unavailable_count, cash_point.other_currency),
                         (RationalAmount(100), 1, True))
        self.assertEqual(wealth_point.amount, RationalAmount(600))
        self.assertEqual(profile_history_dates(None, DAY, date(2026, 12, 30)),
                         (date(2026, 12, 29), date(2026, 12, 30), DAY))
        self.assertEqual(profile_history_dates(date(2026, 10, 4), DAY),
                         (date(2026, 10, 31), date(2026, 11, 30), DAY))


    def test_sums_cash_and_depot_market_values_per_bank_and_overall(self):
        accounts = (cash("g1", "Giro", "Bank A"), cash("k1", "Kreditkarte", "Bank A", subtype="credit_card"),
                    depot("d1", "Depot A", "Bank A"), cash("t1", "Tagesgeld", "Bank B"), depot("d2", "Depot B", "Bank B"))
        overview = Overview(DAY, 7, (line("g1", "1200.50"), line("k1", "-200.25"), line("t1", "5000"),
                                     line("d1", "3", None, "inst-1")))  # Stückzeile zählt nicht als Geld
        result = wealth_by_institution(accounts, overview, {"d1": market("10000.10"), "d2": market("2500")})
        self.assertEqual([item.institution for item in result.institutions], ["Bank A", "Bank B"])
        bank_a = result.institutions[0]
        self.assertEqual([member.account.name for member in bank_a.accounts], ["Giro", "Kreditkarte", "Depot A"])
        self.assertEqual(texts(bank_a.totals), [("EUR", "11000.35", 0)])
        self.assertEqual(texts(result.institutions[1].totals), [("EUR", "7500", 0)])
        self.assertEqual(texts(result.wealth), [("EUR", "18500.35", 0)])
        self.assertEqual(texts(result.cash), [("EUR", "6000.25", 0)])

    def test_change_to_previous_month_end(self):
        def totals(amount, missing=0, currency="EUR"):
            return (CurrencyTotal(currency, ExactValue(amount) if amount else None, 1, missing),)
        since = previous_month_end(date(2026, 3, 31))
        self.assertEqual(since, date(2026, 2, 28))
        found = profile_change(since, totals("800"), totals("1000", 1))
        self.assertEqual((found.amount, found.ratio, found.complete), (RationalAmount(200), RationalAmount(1, 4), False))
        self.assertIsNone(profile_change(since, totals("-5"), totals("5")).ratio, "kein Prozentwert ohne positiven Ausgangswert")
        for before, after in ((totals(None), totals("5")), (totals("5"), totals("5", currency="USD")), ((), totals("5"))):
            self.assertIsNone(profile_change(since, before, after))

    def test_bank_totals_require_complete_values_and_profile_totals_count_missing(self):
        accounts = (cash("g1", "Giro", "Bank A"), depot("d1", "Depot ohne Kurswert", "Bank A"),
                    cash("g2", "Giro ohne Stand", "Bank B"))
        overview = Overview(DAY, 1, (line("g1", "100"),))
        result = wealth_by_institution(accounts, overview, {"d1": market(None, completeness="incomplete")})
        self.assertEqual(texts(result.institutions[0].totals), [("EUR", None, 1)])
        self.assertEqual(texts(result.institutions[1].totals), [("EUR", None, 1)], "Konto ohne Stand ist unbekannt, nicht 0")
        self.assertEqual(texts(result.wealth), [("EUR", "100", 2)])
        self.assertEqual(texts(result.cash), [("EUR", "100", 1)])

    def test_excluded_cash_and_depot_remain_visible_but_do_not_contribute_to_totals(self):
        accounts = (cash("included", "Giro", "Bank A"), cash("excluded", "Tagesgeld", "Bank A", include_in_total=False),
                    depot("included-depot", "Depot", "Bank A"), depot("excluded-depot", "Depot ausgeblendet", "Bank A",
                                                                            include_in_total=False))
        overview = Overview(DAY, 1, (line("included", "1000"), line("excluded", "2000")))
        result = wealth_by_institution(accounts, overview,
                                       {"included-depot": market("4000"), "excluded-depot": market("8000")})
        self.assertEqual(len(result.institutions[0].accounts), 4, "ausgeschlossene Konten bleiben einzeln sichtbar")
        self.assertEqual(texts(result.institutions[0].totals), [("EUR", "5000", 0)])
        self.assertEqual(texts(result.cash), [("EUR", "1000", 0)])
        self.assertEqual(texts(result.wealth), [("EUR", "5000", 0)])

    def test_currencies_stay_separate_and_value_without_currency_is_unknown(self):
        accounts = (cash("g1", "Giro", "Bank A"), cash("u1", "Dollarkonto", "Bank A", currency="USD"),
                    depot("d1", "Depot", "Bank A"))
        overview = Overview(DAY, 1, (line("g1", "100"), line("u1", "50", "USD")))
        result = wealth_by_institution(accounts, overview, {"d1": market("70", currency=None, completeness="unknown")})
        self.assertEqual(texts(result.institutions[0].totals), [("EUR", "100", 0), ("USD", "50", 0), (None, None, 1)])
        self.assertEqual(result.institutions[0].totals[2].completeness, "unknown")

    def test_inactive_accounts_are_left_out_empty_depot_adds_nothing_and_missing_bank_is_grouped_last(self):
        accounts = (cash("g1", "Giro", "  "), cash("x1", "Alt", "Bank A", active=False), depot("d1", "Leer", "Bank A"),
                    cash("g2", "Giro", "bank b"))
        overview = Overview(DAY, 1, (line("g1", "10"), line("x1", "99"), line("g2", "5")))
        result = wealth_by_institution(accounts, overview, {})
        self.assertEqual([item.institution for item in result.institutions], ["Bank A", "bank b", NO_INSTITUTION])
        self.assertEqual(texts(result.institutions[0].totals), [])
        self.assertEqual(result.institutions[0].accounts[0].values, ())
        self.assertEqual(texts(result.wealth), [("EUR", "15", 0)])

    def test_depot_without_report_counts_with_calculated_value_and_is_marked(self):
        """Nutzerentscheidung 8. Dezember 2026: Kurswert der letzten Abrechnung zählt mit und wird gekennzeichnet."""
        from portman_v10.application.contracts import DepotHolding
        from portman_v10.application.depot_totals import market_value_totals_with_calculated
        from portman_v10.domain.rational import RationalAmount

        reported = DepotHolding("d1", "i1", DAY, DAY, None, None, "reported", market_value=ExactValue("100"), market_value_currency="EUR")
        crypto = DepotHolding("k1", "btc", DAY, None, None, RationalAmount.from_decimal("0.0005"), "bookings_only",
                              last_trade_price=RationalAmount.from_decimal("50000.5"), last_trade_price_currency="EUR",
                              calculated_market_value=RationalAmount.from_decimal("25.00025"))
        unvalued = DepotHolding("k2", "eth", DAY, None, None, RationalAmount.from_decimal("1"), "bookings_only")
        totals, counts = market_value_totals_with_calculated((crypto,))
        self.assertEqual([(total.currency, total.amount.text, total.completeness) for total in totals], [("EUR", "25.00025", "complete")])
        self.assertEqual(counts, {"EUR": 1})
        accounts = (depot("d1", "Depot", "Bank A"), depot("k1", "Krypto", "Bank A"), depot("k2", "Krypto 2", "Bank B"))
        market = {"d1": market_value_totals_with_calculated((reported,)), "k1": (totals, counts),
                  "k2": market_value_totals_with_calculated((unvalued,))}
        result = wealth_by_institution(accounts, Overview(DAY, 1, ()), {key: value[0] for key, value in market.items()},
                                       {key: value[1] for key, value in market.items()})
        bank_a, bank_b = result.institutions
        self.assertEqual(texts(bank_a.totals), [("EUR", "125.00025", 0)])
        self.assertEqual(bank_a.totals[0].calculated_count, 1)
        self.assertEqual([value.calculated_count for member in bank_a.accounts for value in member.values], [0, 1])
        self.assertEqual((bank_b.totals[0].completeness, bank_b.totals[0].unavailable_count), ("not_reported", 1),
                         "ohne Abrechnungskurs fehlt der Kurswert; das ist keine unbekannte Währung")
        self.assertEqual(result.wealth[0].calculated_count, 1)


class WealthServiceTests(unittest.TestCase):
    """10. Dezember 2026: Seite Banken holt das Vermögen je Bank über die Anwendungsschnittstelle (vorher in der Ansicht)."""

    def test_service_groups_open_holdings_per_depot_with_calculated_values_and_revision(self):
        from unittest.mock import patch
        from portman_v10.application.contracts import AccountPage, DepotHolding, DepotHoldings
        from portman_v10.application.fake_service import FakeService
        from portman_v10.domain.rational import RationalAmount

        accounts = (cash("c1", "Giro", "Bank A"), depot("d1", "Depot", "Bank A"), depot("k1", "Krypto", "Bank B"))
        items = (DepotHolding("d1", "i1", DAY, DAY, None, None, "reported", market_value=ExactValue("100"), market_value_currency="EUR"),
                 DepotHolding("d1", "i2", DAY, DAY, None, None, "reported", market_value=ExactValue("50"), market_value_currency="EUR"),
                 DepotHolding("k1", "btc", DAY, None, None, RationalAmount.from_decimal("1"), "bookings_only",
                              last_trade_price=RationalAmount(30), last_trade_price_currency="EUR",
                              calculated_market_value=RationalAmount(30)))
        service = FakeService()
        with patch.object(FakeService, "list_accounts", return_value=AccountPage(accounts, None, 1)),                 patch.object(FakeService, "get_overview", return_value=Overview(DAY, 42, (line("c1", "10"),))),                 patch.object(FakeService, "get_depot_holdings", return_value=DepotHoldings(DAY, 42, items)) as holdings:
            result = service.get_wealth_by_institution(DAY)
        self.assertEqual(holdings.call_args.kwargs, {"include_history": False, "include_closed": False})
        self.assertEqual(result.data_revision, 42)
        self.assertEqual(texts(result.wealth), [("EUR", "190", 0)])
        self.assertEqual(texts(result.cash), [("EUR", "10", 0)])
        krypto = result.institutions[1].accounts[0]
        self.assertEqual([(value.amount.text, value.calculated_count) for value in krypto.values], [("30", 1)])


if __name__ == "__main__":
    unittest.main()
