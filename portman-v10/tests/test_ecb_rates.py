from datetime import date, timedelta
from decimal import Decimal
import os
from urllib.error import URLError
import unittest
from unittest.mock import patch

from portman_v10.infrastructure.ecb_rates import FX_API_URL_ENV, EcbReferenceRateCache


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


def _series(*observations: tuple[str, str], currency: str = "USD") -> str:
    """USD-Zeitreihe mit mehreren Beobachtungstagen."""
    rows = ["KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE"]
    rows.extend(f"D.{currency}.EUR.SP00.A,D,{currency},EUR,SP00,A,{day},{value}" for day, value in observations)
    return "\n".join(rows)


class EcbReferenceRateTests(unittest.TestCase):
    def setUp(self):
        # Eine auf dem Rechner eingerichtete Kurs-API würde zuerst gefragt; hier zählt nur der EZB-Weg.
        environment = patch.dict("os.environ")
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(FX_API_URL_ENV, None)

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

    def test_long_series_is_fetched_in_parts_below_the_row_limit(self):
        spans, broken = [], []

        def observations(_currencies, start, end):
            spans.append((start, end))
            return None if broken and len(spans) > 1 else {"USD": {end: {Decimal("1.1")}}}
        cache = EcbReferenceRateCache(opener=lambda *_args, **_kwargs: None)
        with patch.object(cache, "_api_observations", side_effect=observations):
            first, last = date(1999, 1, 4), date(2026, 12, 24)
            found = cache.reference_rate_series("USD", first, last)
            self.assertEqual((spans[0][0], spans[-1][1], max(found)), (first, last, last))
            self.assertTrue(all((end - start).days < 5000 for start, end in spans))
            self.assertTrue(all(after[0] == before[1] + timedelta(days=1) for before, after in zip(spans, spans[1:])))
            spans.clear()
            broken.append(True)
            self.assertEqual(cache.reference_rate_series("USD", first, last), {}, "keine still verkürzte Reihe")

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

    def test_latest_reference_rate_falls_back_to_last_publication_day_and_is_cached(self):
        requests = []

        def opener(request, timeout):
            requests.append(request.full_url)
            return _Response(_series(("2026-09-17", "1.1500"), ("2026-09-18", "1.1600")))

        cache = EcbReferenceRateCache(opener=opener)
        # Sonntag 20.09.2026: letzter Referenzkurs vom Freitag.
        self.assertEqual(cache.latest_reference_rate("usd", date(2026, 9, 20)), (Decimal("1.1600"), date(2026, 9, 18)))
        self.assertEqual(cache.latest_reference_rate("USD", date(2026, 9, 20)), (Decimal("1.1600"), date(2026, 9, 18)))
        self.assertEqual(len(requests), 1)
        self.assertIn("D.USD.EUR.SP00.A", requests[0])
        self.assertIn("startPeriod=2026-09-13", requests[0])

    def test_latest_reference_rate_is_unknown_on_failure_ambiguity_or_euro(self):
        def failing(*_args, **_kwargs):
            raise URLError("offline")

        pauses = []
        self.assertIsNone(EcbReferenceRateCache(opener=failing, pause=pauses.append).latest_reference_rate("USD", date(2026, 9, 20)))
        self.assertEqual(pauses, [1.0, 2.0])
        ambiguous = _series(("2026-09-18", "1.1"), ("2026-09-18", "1.2"))
        self.assertIsNone(EcbReferenceRateCache(opener=lambda *_a, **_k: _Response(ambiguous)).latest_reference_rate("USD", date(2026, 9, 20)))
        self.assertIsNone(EcbReferenceRateCache(opener=lambda *_a, **_k: _Response(_csv())).latest_reference_rate("USD", date(2026, 9, 20)))
        self.assertIsNone(EcbReferenceRateCache(opener=failing, pause=pauses.append).latest_reference_rate("EUR", date(2026, 9, 20)))


def _api(*observations: tuple[str, str], currency: str = "USD", provider: str = "ecb") -> str:
    data = ",".join(f'{{"date":"{day}","currency":"{currency}","base":"EUR","rate":{value}}}' for day, value in observations)
    return f'{{"provider":"{provider}","base":"EUR","data":[{data}],"meta":{{"total":{len(observations)}}}}}'


class LocalFxApiTests(unittest.TestCase):
    """Optionale lokale Kurs-API mit gespiegelten EZB-Kursen: zuerst gefragt, sonst EZB-Datendienst."""

    def test_api_rate_is_used_exactly_without_calling_the_ecb(self):
        requests = []

        def opener(request, timeout):
            requests.append(request.full_url)
            return _Response(_api(("2026-09-17", "1.1500"), ("2026-09-18", "1.1607")))

        cache = EcbReferenceRateCache(opener=opener, api_url="http://kurse.test/api/v1/")
        self.assertEqual(cache.latest_reference_rate("USD", date(2026, 9, 20)), (Decimal("1.1607"), date(2026, 9, 18)))
        self.assertEqual(cache.compare("EUR", "USD", date(2026, 9, 18), Decimal("1.1607")).status, "within_tolerance")
        self.assertTrue(all(url.startswith("http://kurse.test/api/v1/fx?") for url in requests), requests)
        self.assertIn("currency=USD", requests[0])
        self.assertIn("from=2026-09-13", requests[0])

    def test_failure_empty_answer_or_other_provider_falls_back_to_ecb(self):
        for api_answer in (URLError("offline"), _api(), _api(("2026-09-18", "1.2"), provider="yahoo")):
            requests = []

            def opener(request, timeout, answer=api_answer):
                requests.append(request.full_url)
                if "kurse.test" in request.full_url:
                    if isinstance(answer, Exception):
                        raise answer
                    return _Response(answer)
                return _Response(_series(("2026-09-18", "1.1600")))

            cache = EcbReferenceRateCache(opener=opener, api_url="http://kurse.test/api/v1", pause=lambda _s: None)
            self.assertEqual(cache.latest_reference_rate("USD", date(2026, 9, 20)), (Decimal("1.1600"), date(2026, 9, 18)))
            self.assertEqual(len(requests), 2, requests)
            self.assertIn("data-api.ecb.europa.eu", requests[1])

    def test_without_configured_api_only_the_ecb_is_asked(self):
        requests = []

        def opener(request, timeout):
            requests.append(request.full_url)
            return _Response(_series(("2026-09-18", "1.1600")))

        EcbReferenceRateCache(opener=opener, api_url="").latest_reference_rate("USD", date(2026, 9, 20))
        self.assertEqual(len(requests), 1)
        self.assertIn("data-api.ecb.europa.eu", requests[0])


if __name__ == "__main__":
    unittest.main()
