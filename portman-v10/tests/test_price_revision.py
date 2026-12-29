"""Unveränderte Kurse und Wechselkurse erhöhen die Datenrevision nicht (20.12.2026).

Der regelmäßige Kursabruf speichert jeden Kurs einzeln; mit neuer Revision galten danach alle vorberechneten Ergebnisse
als veraltet und der Hintergrund rechnete alle paar Minuten alles neu."""
import sqlite3
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from portman_v10.application.contracts import ExchangeRateInput, InstrumentInput, MarketPriceInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.sqlite_store import SQLiteStore

DAY = date(2026, 12, 18)


class UnchangedPriceRevisionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = SQLiteStore(Path(temporary.name) / "v10.sqlite")
        self.store.migrate()
        self.fund = self.store.save_instrument(InstrumentInput("Fonds", "fund", isin="DE0008474511"), None)

    def _revision(self):
        connection = sqlite3.connect(self.store.path)
        try:
            return connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        finally:
            connection.close()

    def _price(self, value, fetched_at, source="kurs-api", currency="EUR"):
        return self.store.save_market_price(MarketPriceInput(self.fund.instrument_id, DAY, ExactValue(value), currency, source,
                                                             fetched_at, "complete"))

    def _rate(self, value, fetched_at):
        return self.store.save_exchange_rate(ExchangeRateInput("EUR", "USD", DAY, ExactValue(value), "ezb", fetched_at))

    def test_same_price_keeps_revision_and_row(self):
        first = self._price("10.5", "2026-12-18T18:00:00+00:00")
        revision = self._revision()
        again = self._price("10.5", "2026-12-20T09:00:00+00:00")  # gleicher Wert, spätere Abrufzeit
        self.assertEqual(self._revision(), revision)
        self.assertEqual((again.price_id, again.revision, again.fetched_at), (first.price_id, 1, "2026-12-18T18:00:00+00:00"))

    def test_changed_price_or_currency_increases_revision(self):
        self._price("10.5", "2026-12-18T18:00:00+00:00")
        revision = self._revision()
        changed = self._price("10.6", "2026-12-20T09:00:00+00:00")
        self.assertEqual((self._revision(), changed.revision), (revision + 1, 2))
        self._price("10.6", "2026-12-20T09:05:00+00:00", currency="USD")
        self.assertEqual(self._revision(), revision + 2)
        self._price("10.6", "2026-12-20T09:05:00+00:00", source="manual")  # neue Quelle = neuer Kurs
        self.assertEqual(self._revision(), revision + 3)

    def test_same_exchange_rate_keeps_revision_changed_rate_increases_it(self):
        first = self._rate("1.04", "2026-12-18T16:00:00+00:00")
        revision = self._revision()
        again = self._rate("1.04", "2026-12-20T09:00:00+00:00")
        self.assertEqual((self._revision(), again.rate_id, again.revision), (revision, first.rate_id, 1))
        self._rate("1.05", "2026-12-20T09:00:00+00:00")
        self.assertEqual(self._revision(), revision + 1)


if __name__ == "__main__":
    unittest.main()
