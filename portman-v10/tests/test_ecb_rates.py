from datetime import date
from decimal import Decimal
from urllib.error import URLError
import unittest

from portman_v10.infrastructure.ecb_rates import EcbReferenceRateCache


class _Response:
    def __init__(self, payload: str):
        self.payload = payload.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.payload


def _csv(*observations: tuple[str, str], observation_date: str = "2026-07-01") -> str:
    rows = ["KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE"]
    rows.extend(f"D.{currency}.EUR.SP00.A,D,{currency},EUR,SP00,A,{observation_date},{value}" for currency, value in observations)
    return "\n".join(rows)


class EcbReferenceRateTests(unittest.TestCase):
    def test_exact_two_percent_boundary_is_within_tolerance_and_cached(self):
        requests = []

        def opener(request, timeout):
            requests.append((request.full_url, timeout))
            return _Response(_csv(("USD", "1.0000")))

        cache = EcbReferenceRateCache(opener=opener)
        rate_date = date(2026, 7, 1)
        self.assertEqual(cache.compare("EUR", "USD", rate_date, Decimal("1.02")).status, "within_tolerance")
        self.assertEqual(cache.compare("EUR", "USD", rate_date, Decimal("1.02000001")).status, "deviation")
        self.assertEqual(len(requests), 1)
        self.assertIn("D.USD.EUR.SP00.A", requests[0][0])
        self.assertIn("startPeriod=2026-07-01", requests[0][0])
        self.assertEqual(requests[0][1], 6.0)

    def test_inverse_pair_uses_same_exact_euro_reference(self):
        cache = EcbReferenceRateCache(opener=lambda *_args, **_kwargs: _Response(_csv(("USD", "1.02"))))
        result = cache.compare("USD", "EUR", date(2026, 7, 1), Decimal("0.96"))
        self.assertEqual(result.status, "deviation")

    def test_non_euro_cross_rate_is_compared_without_rounding(self):
        requests = []

        def opener(request, timeout):
            requests.append(request.full_url)
            return _Response(_csv(("USD", "2"), ("GBP", "0.5")))

        cache = EcbReferenceRateCache(opener=opener)
        self.assertEqual(cache.compare("USD", "GBP", date(2026, 7, 1), Decimal("0.255")).status, "within_tolerance")
        self.assertEqual(cache.compare("USD", "GBP", date(2026, 7, 1), Decimal("0.2551")).status, "deviation")
        self.assertEqual(len(requests), 1)
        self.assertIn("D.GBP+USD.EUR.SP00.A", requests[0])

    def test_missing_exact_day_or_currency_does_not_fall_back_to_another_day(self):
        cache = EcbReferenceRateCache(opener=lambda *_args, **_kwargs: _Response(_csv(("USD", "1.1"))))
        self.assertEqual(cache.compare("EUR", "GBP", date(2026, 7, 1), Decimal("0.8")).status, "unavailable")

    def test_previous_published_day_is_not_used_as_a_substitute(self):
        cache = EcbReferenceRateCache(
            opener=lambda *_args, **_kwargs: _Response(_csv(("USD", "1.1"), observation_date="2026-06-30")),
        )
        self.assertEqual(cache.compare("EUR", "USD", date(2026, 7, 1), Decimal("1.1")).status, "unavailable")

    def test_network_failure_is_nonfatal_and_invalid_pair_never_fetches(self):
        calls = []

        def opener(*_args, **_kwargs):
            calls.append(True)
            raise URLError("offline")

        cache = EcbReferenceRateCache(opener=opener)
        self.assertEqual(cache.compare("EUR", "USD", date(2026, 7, 1), Decimal("1.1")).status, "unavailable")
        self.assertEqual(cache.compare("EUR", "EUR", date(2026, 7, 1), Decimal("1")).status, "unavailable")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
