"""Quellenvergleich: Yahoo gegen die übrigen Anbieter, je Tag und in gleicher Währung."""
from datetime import date, timedelta
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import price_check  # noqa: E402

TODAY = date(2026, 12, 18)   # Freitag
ISIN = "DE0000000001"


def series(value, count=20, last=date(2026, 12, 17), currency="EUR", changes=None):
    days, day = [], last
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return {"isin": ISIN, "name": "Beispiel", "symbol": "X", "currency": currency,
            "quotes": [{"date": item.isoformat(), "close": (changes or {}).get(item.isoformat(), value)} for item in reversed(days)]}


def check(yahoo, ecb=(), **others):
    return price_check.check({"yahoo": {ISIN: yahoo}, **{name: {ISIN: item} for name, item in others.items()}}, list(ecb), TODAY)


class PriceCheckTests(unittest.TestCase):
    def kinds(self, result):
        return [(row["kind"], row.get("source"), row.get("suspect")) for row in result["issues"]]

    def test_agreement_is_silent(self):
        result = check(series(100), leeway=series(100.5))
        self.assertEqual((result["issues"], result["compared"], result["affecting_portman"]), ([], 1, 0))

    def test_lasting_deviation(self):
        result = check(series(100), leeway=series(110))
        self.assertEqual(self.kinds(result), [("abweichung", "leeway", None)])
        self.assertEqual(result["issues"][0]["percent"], 10.0)

    def test_pence_and_foreign_currency_are_converted(self):
        rates = [{"date": row["date"], "currency": code, "rate": rate} for row in series(1)["quotes"] for code, rate in (("GBP", 0.8), ("USD", 1.25))]
        self.assertEqual(check(series(8000, currency="GBp"), rates, leeway=series(100), eodhd=series(125, currency="USD"))["issues"], [])
        self.assertEqual(check(series(8000, currency="GBp"), rates, leeway=series(80, currency="GBP"))["issues"], [], "Pence gegen Pfund")

    def test_missing_rate_gives_no_comparison(self):
        result = check(series(100), leeway=series(400, currency="XXX"))
        self.assertEqual((result["issues"], len(result["without_second_source"])), ([], 1))

    def test_single_day_names_the_likely_source(self):
        wrong = {"2026-12-10": 150}
        self.assertEqual(self.kinds(check(series(100, changes=wrong), leeway=series(100), eodhd=series(100))), [("ausreisser", "eodhd, leeway", "yahoo")])
        result = check(series(100), leeway=series(100, changes=wrong), eodhd=series(100))
        self.assertEqual((self.kinds(result), result["affecting_portman"]), ([("ausreisser", "leeway", "leeway")], 0))
        unclear = [check(series(100), leeway=series(100, changes={day: 150})) for day in ("2026-12-14", "2026-12-01")]
        self.assertEqual([self.kinds(row) for row in unclear], [[("ausreisser", "leeway", "unklar")]] * 2)
        self.assertEqual([row["affecting_portman"] for row in unclear], [1, 0], "ein alter Einzeltag ist kein Hinweis mehr")

    def test_jump_without_second_source(self):
        self.assertEqual([row["day"] for row in check(series(100, changes={"2026-12-10": 150}))["issues"]], ["2026-12-10", "2026-12-11"])

    def test_stale_quote_and_ended_security(self):
        stale = check(series(100, last=date(2026, 12, 11)), leeway=series(100))
        self.assertEqual(self.kinds(stale), [("veraltet", None, None)])
        self.assertIn("leeway hat einen vom 17.12.2026", stale["issues"][0]["text"])
        ended = check(series(100, last=date(2012, 12, 28)))
        self.assertEqual((ended["issues"], ended["without_second_source"]), ([], []))


if __name__ == "__main__":
    unittest.main()
