"""Vermögen je Bankinstitut (7. Dezember 2026): exakte Summen je Währung; unbekannt bleibt unbekannt, nie 0.
Alle Werte sind synthetisch."""
from datetime import date
import unittest

from portman_v10.application.contracts import Account, BalanceLine, DepotMetricTotal, Overview
from portman_v10.application.institution_totals import NO_INSTITUTION, wealth_by_institution
from portman_v10.domain.values import ExactValue

DAY = date(2026, 12, 31)


def cash(account_id, name, institution, currency="EUR", subtype="checking", active=True):
    return Account(account_id, name, "cash", subtype, institution, currency, None, active, 1)


def depot(account_id, name, institution, active=True):
    return Account(account_id, name, "position", "depot", institution, None, None, active, 1)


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

    def test_unknown_value_gives_no_partial_sum_and_counts_missing(self):
        accounts = (cash("g1", "Giro", "Bank A"), depot("d1", "Depot ohne Kurswert", "Bank A"),
                    cash("g2", "Giro ohne Stand", "Bank B"))
        overview = Overview(DAY, 1, (line("g1", "100"),))
        result = wealth_by_institution(accounts, overview, {"d1": market(None, completeness="incomplete")})
        self.assertEqual(texts(result.institutions[0].totals), [("EUR", None, 1)])
        self.assertEqual(texts(result.institutions[1].totals), [("EUR", None, 1)], "Konto ohne Stand ist unbekannt, nicht 0")
        self.assertEqual(texts(result.wealth), [("EUR", None, 2)])
        self.assertEqual(texts(result.cash), [("EUR", None, 1)])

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


if __name__ == "__main__":
    unittest.main()
