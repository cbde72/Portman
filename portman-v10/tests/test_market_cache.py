from datetime import date
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qs, urlparse

from portman_v10.infrastructure.market_cache import MarketDataCache


class MarketCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []
        self.currency = "USD"
        self.rows = [{"date": "2026-12-07", "close": "12", "adjusted_close": "10"},
                     {"date": "2026-12-08", "close": "13", "adjusted_close": "11"}]
        self.fx = [{"date": "2026-12-07", "currency": "USD", "rate": "2"}]
        self.fail_offset = None
        self.offline = False
        self.cache = MarketDataCache(Path(self.tmp.name) / "cache.sqlite", "http://example.test", opener=self.open)
        self.start, self.end = date(2026, 12, 7), date(2026, 12, 9)
        self.today = date(2026, 12, 10)

    def open(self, url, timeout):
        self.calls.append(url)
        if self.offline:
            raise OSError("offline")
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        offset = int(query["offset"][0])
        if offset == self.fail_offset:
            raise OSError("Seitenfehler")
        is_fx = parsed.path.endswith("/fx")
        rows = self.fx if is_fx else self.rows
        data = rows[offset:offset + 1]
        result = {"data": data, "meta": {"total": len(rows)}, "provider": "ecb" if is_fx else "yahoo"}
        if is_fx:
            result["base"] = "EUR"
        else:
            result.update(status="ok", isin="US0378331005", currency=self.currency, symbol="AAPL")
        return BytesIO(json.dumps(result).encode())

    def refresh(self, **kw):
        return self.cache.refresh("US0378331005", self.start, self.end, today=self.today, **kw)

    def test_pagination_corrections_and_no_duplicates(self):
        self.assertIsNone(self.refresh()["error"])
        self.rows[0]["adjusted_close"] = "9"
        self.assertIsNone(self.refresh()["error"])
        rows = self.cache.read("US0378331005", self.start, self.end)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["value"], Decimal(9))
        self.assertTrue(any("offset=1" in call for call in self.calls))

    def test_failed_page_preserves_previous_snapshot(self):
        self.refresh()
        self.rows[0]["adjusted_close"] = "99"
        self.fail_offset = 1
        self.assertIsNotNone(self.refresh()["error"])
        self.assertEqual(self.cache.read("US0378331005", self.start, self.end)[0]["value"], Decimal(10))

    def test_offline_reopen_and_fx_without_future_rate(self):
        self.refresh()
        self.cache.refresh("USD", self.start, self.end, kind="fx", today=self.today)
        self.offline = True
        cache = MarketDataCache(self.cache.path, opener=lambda *a, **k: self.fail("Netzabruf beim Lesen"))
        rows = cache.eur_series("US0378331005", self.start, self.end)
        self.assertEqual([r["value"] for r in rows], [Decimal(5), Decimal("5.5")])
        self.assertIsNotNone(self.refresh()["error"])
        self.assertEqual(len(cache.read("US0378331005", self.start, self.end)), 2)

    def test_fx_rate_is_at_most_seven_days_old_and_may_precede_the_series(self):
        """V10-370: gesammelt gelesene Kurse behalten die Sieben-Tage-Regel, auch vor dem Reihenbeginn."""
        self.rows = [{"date": day, "close": "10", "adjusted_close": "10"} for day in ("2026-12-07", "2026-12-08", "2026-12-09")]
        self.refresh()
        self.fx = [{"date": "2026-12-01", "currency": "USD", "rate": "2"}]
        self.cache.refresh("USD", date(2026, 11, 30), self.end, kind="fx", today=self.today)
        rows = self.cache.eur_series("US0378331005", self.start, self.end)
        self.assertEqual([(row["value"], row["fx_date"]) for row in rows],
                         [(Decimal(5), "2026-12-01"), (Decimal(5), "2026-12-01"), (None, None)])
        self.assertEqual(self.cache.valid_day_counts(("US0378331005",), self.start, self.end), {"US0378331005": 2})

    def test_changed_adjustment_reloads_the_whole_series_once(self):
        """V10-414: Nach Ausschüttung oder Split passen alte bereinigte Kurse nicht mehr zu den neuen."""
        days = ("2026-10-01", "2026-11-02", "2026-12-07", "2026-12-08")
        self.rows = [{"date": day, "close": "10", "adjusted_close": "10"} for day in days]
        start = date(2026, 10, 1)

        def refresh():
            self.calls.clear()
            self.assertIsNone(self.cache.refresh("US0378331005", start, self.end, today=self.today)["error"])
            return {parse_qs(urlparse(call).query)["from"][0] for call in self.calls}
        opener = self.cache.opener

        def from_day(url, timeout):   # die Testschnittstelle kennt sonst keinen Zeitraum
            rows, first = self.rows, parse_qs(urlparse(url).query)["from"][0]
            self.rows = [row for row in rows if row["date"] >= first]
            try:
                return opener(url, timeout)
            finally:
                self.rows = rows
        self.cache.opener = from_day
        self.assertEqual(refresh(), {"2026-10-01"})
        self.assertEqual(refresh(), {"2026-12-02"})
        for row in self.rows:
            row["adjusted_close"] = "9.8"
        self.assertEqual(refresh(), {"2026-12-02", "2026-10-01"})
        rows = self.cache.read("US0378331005", start, self.end)
        self.assertEqual({row["value"] for row in rows}, {Decimal("9.8")})
        self.assertEqual({row["value"] for row in self.cache.read("US0378331005", start, self.end, basis="close")}, {Decimal(10)})
        self.assertEqual(refresh(), {"2026-12-02"})

    def test_counted_days_equal_the_converted_series(self):
        """V10-414: gezählt wird ohne Umrechnung; Lücken, alte Wechselkurse und Pence müssen dieselben Tage ergeben."""
        days = [f"2026-11-{day:02d}" for day in (2, 3, 9, 10, 11, 17, 18, 25, 26)]
        self.rows = [{"date": day, "close": "10", "adjusted_close": "10"} for day in days]
        start = date(2026, 11, 1)
        for currency, fx in (("USD", "USD"), ("GBp", "GBP"), ("EUR", None)):
            with self.subTest(currency), TemporaryDirectory() as folder:
                cache = MarketDataCache(Path(folder) / "cache.sqlite", "http://example.test", opener=self.open)
                self.currency = currency
                self.fx = [{"date": day, "currency": fx, "rate": "2"} for day in ("2026-10-26", "2026-11-03", "2026-11-18")]
                cache.refresh("US0378331005", start, self.end, today=self.today)
                if fx:
                    cache.refresh(fx, date(2026, 10, 20), self.end, kind="fx", today=self.today)
                expected = sum(row["value"] is not None for row in cache.eur_series("US0378331005", start, self.end))
                self.assertEqual(expected, 9 if fx is None else 6)
                self.assertEqual(cache.valid_day_counts(["US0378331005"], start, self.end), {"US0378331005": expected})

    def test_pence_and_missing_fx_are_explicit(self):
        self.currency = "GBp"
        self.refresh()
        self.assertIsNone(self.cache.eur_series("US0378331005", self.start, self.end)[0]["value"])
        self.fx = [{"date": "2026-12-08", "currency": "GBP", "rate": "0.5"}]
        self.cache.refresh("GBP", self.start, self.end, kind="fx", today=self.today)
        rows = self.cache.eur_series("US0378331005", self.start, self.end)
        self.assertIsNone(rows[0]["value"])
        self.assertEqual(rows[1]["value"], Decimal("0.22"))

    def test_invalid_or_conflicting_values_are_rejected(self):
        for value in ["NaN", "-1", "Infinity", "0"]:
            self.rows[0]["close"] = value
            self.assertIsNotNone(self.refresh()["error"])
        self.rows = [dict(date="2026-12-07", close="1"), dict(date="2026-12-07", close="2")]
        self.assertIsNotNone(self.refresh()["error"])
        self.assertEqual(self.cache.read("US0378331005", self.start, self.end), ())

    def test_currency_change_and_missing_adjusted(self):
        self.refresh()
        self.currency = "EUR"
        self.assertIsNotNone(self.refresh()["error"])
        self.currency = "USD"
        self.rows[0]["adjusted_close"] = None
        self.refresh()
        quality = self.cache.quality("US0378331005", self.start, self.end, today=self.today)
        self.assertEqual(quality["missing_adjusted_days"], ["2026-12-07"])
        self.assertIn("2026-12-09", quality["unobserved_weekdays"])

    def test_read_with_one_or_several_currencies(self):
        """V10-436: Die Abkürzung über die Währung darf andere Währungen weder verlieren noch verdecken."""
        def store(currency, basis, day):
            with self.cache.connection() as db:
                db.execute("INSERT INTO observations(kind,instrument,provider,currency,basis,day,value,fetched_at) "
                           "VALUES('price','US0378331005','yahoo',?,?,?,'1','2026-12-10T00:00:00+00:00')", (currency, basis, day))
        self.assertEqual(self.cache.read("US0378331005", self.start, self.end), ())
        store("USD", "adjusted", "2026-12-04")
        store("USD", "adjusted", "2026-12-08")
        self.assertEqual([row["day"] for row in self.cache.read("US0378331005", self.start, self.end)], ["2026-12-08"])
        store("EUR", "close", "2026-12-07")
        self.assertEqual([row["currency"] for row in self.cache.read("US0378331005", self.start, self.end)], ["USD"])
        self.assertEqual([row["currency"] for row in self.cache.read("US0378331005", self.start, self.end, basis="close")], ["EUR"])
        self.assertEqual(self.cache.read("US0378331005", self.start, self.end, currency="EUR"), ())
        store("EUR", "adjusted", "2026-12-07")
        with self.assertRaises(ValueError):
            self.cache.read("US0378331005", self.start, self.end)

    def test_incremental_overlap_and_explicit_full_refresh(self):
        self.rows = [{"date": "2026-12-09", "close": "1", "adjusted_close": "1"}]
        self.cache.refresh("US0378331005", date(2020, 1, 1), self.end, today=self.today)
        self.refresh()
        self.assertEqual(parse_qs(urlparse(self.calls[-1]).query)["from"], ["2026-12-07"])
        self.cache.refresh("US0378331005", date(2020, 1, 1), self.end, today=self.today)
        self.assertEqual(parse_qs(urlparse(self.calls[-1]).query)["from"], ["2026-12-02"])
        self.cache.refresh("US0378331005", date(2020, 1, 1), self.end, today=self.today, full=True)
        self.assertEqual(parse_qs(urlparse(self.calls[-1]).query)["from"], ["2020-01-01"])

    def test_matrix_requires_common_eur_days_without_filling(self):
        self.currency = "EUR"
        self.refresh()
        matrix = self.cache.price_matrix(["US0378331005", "US0378331005"], self.start, self.end)
        self.assertEqual(matrix["instruments"], ("US0378331005",))
        self.assertEqual(matrix["values"], ((Decimal(10),), (Decimal(11),)))
        missing = self.cache.price_matrix(["US0378331005", "IE00B4L5Y983"], self.start, self.end)
        self.assertEqual(missing["dates"], ())
        self.assertEqual(missing["coverage"]["US0378331005"]["omitted_days"], 2)

    def test_valid_day_counts_require_adjusted_prices_and_fx(self):
        self.refresh()
        counts=self.cache.valid_day_counts(["US0378331005"],self.start,self.end)
        self.assertEqual(counts["US0378331005"],0)
        self.cache.refresh("USD",self.start,self.end,kind="fx",today=self.today)
        self.assertEqual(self.cache.valid_day_counts(["US0378331005"],self.start,self.end)["US0378331005"],2)
        self.rows[0]["adjusted_close"]=None
        self.refresh()
        self.assertEqual(self.cache.valid_day_counts(["US0378331005"],self.start,self.end)["US0378331005"],1)
