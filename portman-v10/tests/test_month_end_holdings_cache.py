"""Monatsend-Bestände je Datenstand für alle Depots einmal lesen und je Depot filtern (21.12.2026, Vorberechnung)."""
import unittest
from datetime import date
from types import SimpleNamespace

from portman_v10.infrastructure.performance_bridge import _month_end_holdings

DAYS = [date(2026, 1, 31), date(2026, 2, 28)]


class _Store:
    def __init__(self):
        self.calls = []

    def repair_stale_balance_index(self):
        pass

    def get_depot_holdings(self, day, depot_ids, **_kwargs):
        self.calls.append((day, tuple(depot_ids)))
        return SimpleNamespace(items=tuple(SimpleNamespace(account_id=depot, day=day) for depot in depot_ids))


class MonthEndHoldingsCacheTests(unittest.TestCase):
    def test_depot_scopes_reuse_the_all_depot_reading_of_the_same_data_state(self):
        store = _Store()
        everything = _month_end_holdings(store, ("a", "b"), DAYS, (1, 0, 0), ("a", "b"))
        only_b = _month_end_holdings(store, ("b",), DAYS, (1, 0, 0), ("a", "b"))
        self.assertEqual(2, len(store.calls), "je Stichtag ein Abruf aller Depots")
        self.assertEqual(["a", "b"], [item.account_id for item in everything[DAYS[0]]])
        self.assertEqual({day: ("b",) for day in DAYS},
                         {day: tuple(item.account_id for item in items) for day, items in only_b.items()})

    def test_new_data_state_reads_again(self):
        store = _Store()
        _month_end_holdings(store, ("a",), DAYS, (1, 0, 0), ("a", "b"))
        _month_end_holdings(store, ("a",), DAYS, (2, 0, 0), ("a", "b"))
        self.assertEqual(4, len(store.calls))

    def test_without_data_state_reads_only_the_requested_depots(self):
        store = _Store()
        _month_end_holdings(store, ("a",), DAYS)
        self.assertEqual({("a",)}, {ids for _day, ids in store.calls})


if __name__ == "__main__":
    unittest.main()
