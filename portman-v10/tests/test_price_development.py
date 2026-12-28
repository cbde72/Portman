"""V10-429: Kursentwicklung über 3 Monate bis 10 Jahre aus dem Kurscache, ohne Netzabruf."""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from statistics import stdev
import unittest

from portman_v10.application.contracts import InstrumentInput
from portman_v10.application.price_development import months_before, price_development
from portman_v10.application.volatility import price_volatility
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore

ISIN = "DE0007164600"
TODAY = date(2026, 3, 31)


class RuleTests(unittest.TestCase):
    def test_ratio_leap_day_and_unknown_cases(self):
        self.assertEqual(months_before(date(2024, 2, 29), 12), date(2023, 2, 28))
        self.assertEqual(months_before(date(2026, 5, 31), 3), date(2026, 2, 28), "Monatsletzter")
        self.assertEqual(months_before(date(2026, 3, 31), 3), date(2025, 12, 31), "über den Jahreswechsel")
        start, end = (date(2025, 3, 31), RationalAmount(80)), (TODAY, RationalAmount(100))
        self.assertEqual(price_development(TODAY, 12, start, end).ratio, RationalAmount(1, 4))
        self.assertIsNone(price_development(TODAY, 12, None, end).ratio)
        self.assertIsNone(price_development(TODAY, 12, start, None).ratio)
        self.assertIsNone(price_development(TODAY, 12, (date(2025, 3, 31), RationalAmount(0)), end).ratio)
        other_scale = price_development(TODAY, 12, start, (TODAY, RationalAmount(30000)), RationalAmount(95))
        self.assertIsNone(other_scale.ratio, "Zertifikat in anderer Notierung: unbekannt statt tausende Prozent")
        self.assertIn("passen nicht zusammen", other_scale.reason)


class VolatilityTests(unittest.TestCase):
    def _closes(self, values, step=1):
        return [(TODAY - timedelta(days=step * (len(values) - 1 - index)), Decimal(value)) for index, value in enumerate(values)]

    def test_known_series_is_scaled_with_the_counted_price_days(self):
        # Abwechselnd +10 % und zurück: 365 Kurstage im Jahr (Krypto), von Hand nachgerechnet mit statistics.stdev.
        closes = self._closes(["100", "105"] * 150)
        found = price_volatility(TODAY, closes)
        changes = [float(b / a) for (_x, a), (_y, b) in zip(closes, closes[1:])]
        self.assertAlmostEqual(found.ratio.numerator / found.ratio.denominator, stdev(changes) * 365 ** 0.5, places=8)
        weekdays = price_volatility(TODAY, self._closes(["100", "105"] * 90, step=2))
        self.assertLess(weekdays.ratio, found.ratio, "weniger Kurstage pro Jahr, kleinere Hochrechnung")
        self.assertEqual(price_volatility(TODAY, self._closes(["100"] * 200)).ratio, RationalAmount(0))

    def test_single_wrong_price_is_left_out_but_a_lasting_move_counts(self):
        quiet = ["100", "101"] * 100
        clean = price_volatility(TODAY, self._closes(quiet))
        wrong = price_volatility(TODAY, self._closes(quiet[:80] + ["118"] + quiet[80:]))
        self.assertEqual(wrong.skipped, 1)
        self.assertLess(wrong.ratio, clean.ratio * RationalAmount(11, 10))
        crash = price_volatility(TODAY, self._closes(quiet[:100] + ["80", "81"] * 50))
        self.assertEqual(crash.skipped, 0)
        self.assertLess(clean.ratio * RationalAmount(3, 2), crash.ratio)

    def test_short_old_or_broken_series_stay_unknown(self):
        self.assertIn("halbes Jahr", price_volatility(TODAY, self._closes(["100", "101"] * 50)).reason)
        self.assertIn("aktuellen", price_volatility(TODAY + timedelta(days=60), self._closes(["100", "101"] * 150)).reason)
        self.assertIn("aktuellen", price_volatility(TODAY, []).reason)
        self.assertIn("Bruch", price_volatility(TODAY, self._closes(["1"] * 100 + ["20"] * 100)).reason)


class CacheTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.store = SQLiteStore(self.folder / "v10.sqlite")
        self.store.migrate()
        self.instrument = self.store.save_instrument(InstrumentInput("Testaktie", "stock", isin=ISIN), None).instrument_id
        self.workflow = ImportWorkflow(self.store, self.folder)
        self.addCleanup(self.workflow.close)

    def _prices(self, currency, *values, kind="price", instrument=ISIN, provider="yahoo", basis="close"):
        with self.workflow.market_data_cache().connection() as db:
            db.executemany("INSERT INTO observations VALUES(?,?,?,?,?,?,?,'2026-03-31')",
                           [(kind, instrument, provider, currency, basis, day, value) for day, value in values])

    def _development(self, months=12, as_of=TODAY):
        return self.workflow.get_price_developments(as_of, (months,), (self.instrument,))[self.instrument][months]

    def test_volatility_uses_adjusted_closes_in_euro(self):
        days = [(TODAY - timedelta(days=index)).isoformat() for index in range(250)]
        self._prices("USD", *((day, "110" if index % 2 else "100") for index, day in enumerate(days)), basis="adjusted")
        self._prices("EUR", *((day, "1") for day in days), kind="price", instrument="US0000000001")
        self.assertIsNone(self.workflow.get_volatilities(TODAY, (self.instrument,))[self.instrument].ratio, "ohne Wechselkurs unbekannt")
        self._prices("EUR", *((day, "1.1" if index % 2 else "1") for index, day in enumerate(days)), kind="fx", instrument="USD",
                     provider="ecb", basis="per_eur")
        found = self.workflow.get_volatilities(TODAY, (self.instrument,))[self.instrument]
        self.assertEqual(found.ratio, RationalAmount(0), "Kurs und Wechselkurs heben sich auf")

    def test_missing_cache_is_unknown_and_not_created(self):
        self.assertIsNone(self._development().ratio)
        self.assertIsNone(self.workflow.get_volatilities(TODAY, (self.instrument,))[self.instrument].ratio)
        self.assertFalse((self.folder / "market_cache.sqlite").exists())

    def test_last_close_before_the_anniversary_and_new_cache_data(self):
        self._prices("EUR", ("2025-03-28", "80"), ("2025-04-01", "1"), ("2026-03-30", "100"))
        found = self._development()
        self.assertEqual((found.ratio, found.start, found.end), (RationalAmount(1, 4), date(2025, 3, 28), date(2026, 3, 30)))
        self.assertIsNone(self._development(36).ratio, "kein Kurs von vor drei Jahren")
        self._prices("EUR", ("2023-03-31", "50"))
        self.assertEqual(self._development(36).ratio, RationalAmount(1))
        self.assertIsNone(self._development(as_of=date(2026, 9, 30)).ratio, "letzter Kurs zu alt")

    def test_several_periods_at_once(self):
        self._prices("EUR", ("2016-03-31", "25"), ("2025-12-31", "125"), ("2026-03-31", "100"))
        found = self.workflow.get_price_developments(TODAY, (3, 12, 120), (self.instrument,))[self.instrument]
        self.assertEqual({months: item.ratio for months, item in found.items()},
                         {3: RationalAmount(-1, 5), 12: None, 120: RationalAmount(3)})

    def test_foreign_currency_needs_the_exchange_rate_of_the_day(self):
        self._prices("USD", ("2025-03-31", "100"), ("2026-03-31", "120"))
        self.assertIsNone(self._development().ratio)
        self._prices("USD", ("2025-03-31", "1"), ("2026-03-31", "1.2"), kind="fx", instrument="USD", provider="ecb", basis="per_eur")
        self.assertEqual(self._development().ratio, RationalAmount(0))


if __name__ == "__main__":
    unittest.main()
