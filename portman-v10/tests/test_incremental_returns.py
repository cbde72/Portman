"""Monatsrenditen über Datenstände übernehmen (21.12.2026): Nach einer protokollierten Änderung werden nur die Monate ab
deren frühestem Datum (abzüglich Kursabstand) neu gerechnet; das Ergebnis gleicht immer einer vollen Rechnung."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import portman_v10.infrastructure.performance_bridge as bridge
from portman_v10.application.contracts import AccountIdentifier, AccountInput, InstrumentInput, MarketPriceInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.performance_bridge import _cache_stamp, _change_floor, build_period_returns
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore

AS_OF = date(2026, 6, 30)


class IncrementalReturnsTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = SQLiteStore(Path(temp.name) / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput(
            "Giro", "cash", "checking", "Testbank", "EUR",
            identifiers=(AccountIdentifier("iban", "testbank", "DE00000000000000000099"),)), None)
        self.depot = self.store.save_account(AccountInput(
            "Depot", "position", "depot", "Testbank", identifiers=(AccountIdentifier("depot_number", "testbank", "999"),)), None)
        self.fund = self.store.save_instrument(InstrumentInput("Fonds A", "fund", isin="DE0008474511"), None)
        day = date(2026, 1, 15)
        self.store.save_event(PersistedEventInput(EventInput("buy", "BUY", day), (
            PositionInput("buy-cash", self.cash.account_id, day, "EUR", ExactValue("-1000")),
            PositionInput("buy-qty", self.depot.account_id, day, instrument_id=self.fund.instrument_id, quantity=ExactValue("10")))))
        self._prices((date(2026, 1, 15), "100"), (date(2026, 1, 30), "105"), (date(2026, 2, 27), "110"),
                     (date(2026, 3, 31), "99"), (date(2026, 4, 30), "101"), (date(2026, 5, 29), "104"))
        self.addCleanup(bridge._MONTH_CACHE.clear)
        self.addCleanup(bridge._CACHE.clear)

    def _prices(self, *closes):
        return self.store.save_market_prices(tuple(
            MarketPriceInput(self.fund.instrument_id, day, ExactValue(price), "EUR", "kurs-api:test",
                             "2026-06-01T00:00:00+00:00", "complete") for day, price in closes))

    def _stamp(self):
        connection = self.store.connect()
        try:
            return _cache_stamp(connection)
        finally:
            connection.close()

    def _floor(self, old):
        connection = self.store.connect()
        try:
            return _change_floor(connection, old, self._stamp())
        finally:
            connection.close()

    def _counted(self):
        calls = []
        original = bridge._Builder.build

        def build(builder, *args, **kwargs):
            calls.append(builder.date_to)
            return original(builder, *args, **kwargs)
        return calls, patch.object(bridge._Builder, "build", build)

    def test_new_price_recomputes_only_months_from_its_date_and_equals_a_full_run(self):
        build_period_returns(self.store, AS_OF)
        self._prices((date(2026, 4, 15), "100.5"))
        calls, patcher = self._counted()
        with patcher:
            reused = build_period_returns(self.store, AS_OF)
        self.assertTrue(calls)
        self.assertGreaterEqual(min(calls), date(2026, 3, 31), "Monate vor April (abzüglich 8 Tagen) werden übernommen")
        bridge._MONTH_CACHE.clear()
        bridge._CACHE.clear()
        fresh = build_period_returns(self.store, AS_OF)
        self.assertEqual(fresh.months, reused.months)
        self.assertEqual(fresh.capital, reused.capital)

    def test_second_change_still_reuses_months_kept_after_the_first(self):
        build_period_returns(self.store, AS_OF)
        self._prices((date(2026, 5, 20), "103"))
        build_period_returns(self.store, AS_OF)
        self._prices((date(2026, 4, 20), "100.7"))
        calls, patcher = self._counted()
        with patcher:
            build_period_returns(self.store, AS_OF)
        self.assertGreaterEqual(min(calls), date(2026, 3, 31), "Januar bis März bleiben auch nach der zweiten Änderung")

    def test_floor_is_change_date_minus_price_margin(self):
        old = self._stamp()
        self._prices((date(2026, 4, 15), "100.5"))
        self.assertEqual(date(2026, 4, 7), self._floor(old))

    def test_new_booking_counts_from_its_earliest_date(self):
        old = self._stamp()
        day = date(2026, 3, 10)
        self.store.save_event(PersistedEventInput(EventInput("sell", "SELL", day), (
            PositionInput("sell-cash", self.cash.account_id, day, "EUR", ExactValue("200")),
            PositionInput("sell-qty", self.depot.account_id, day, instrument_id=self.fund.instrument_id, quantity=ExactValue("-2")))))
        self.assertIsNone(self._floor(old), "ohne Protokolleintrag (direkt gespeichert): volle Rechnung")
        with self.store.transaction() as connection:
            # wie commit_import: jede übernommene Buchung steht im change_feed ihrer Revision
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            connection.execute("INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id) "
                               "VALUES(?, 'transaction', 'sell', NULL)", (revision,))
        self.assertEqual(date(2026, 3, 2), self._floor(old))

    def test_unlogged_revision_forces_full_recompute(self):
        old = self._stamp()
        with self.store.transaction() as connection:
            connection.execute("UPDATE app_state SET data_revision=data_revision+1 WHERE singleton=1")
        self.assertIsNone(self._floor(old))

    def test_removed_booking_forces_full_recompute(self):
        old = self._stamp()
        day = date(2026, 3, 10)
        self.store.save_event(PersistedEventInput(EventInput("gone", "SELL", day), (
            PositionInput("gone-cash", self.cash.account_id, day, "EUR", ExactValue("200")),)))
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM positions WHERE event_id='gone'")
            connection.execute("DELETE FROM events WHERE event_id='gone'")
        self.assertIsNone(self._floor(old), "Datum eines entfernten Vorgangs ist nicht mehr lesbar")


if __name__ == "__main__":
    unittest.main()
