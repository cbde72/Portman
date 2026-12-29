"""Kurs-API-Adapter (Nutzerentscheidung 8. Dezember 2026, „Kurse abrufen“): Schlusskurse exakt aus dem JSON-Text."""
from datetime import date, datetime, timezone
from decimal import Decimal
from http.client import IncompleteRead
import io
import json
import unittest

from portman_v10.application.contracts import DepotHolding
from portman_v10.application.depot_totals import holdings_totals
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.price_api import SecurityPriceApi


def opener_for(payloads: dict, calls: list):
    def opener(request, timeout):
        calls.append(request.full_url)
        for key, payload in payloads.items():
            if key in request.full_url:
                body = payload if isinstance(payload, str) else json.dumps(payload)
                return io.BytesIO(body.encode("utf-8"))
        raise OSError("nicht erreichbar")
    return opener


class SecurityPriceApiTests(unittest.TestCase):
    def test_latest_close_rounds_float_noise_and_converts_pence(self):
        calls = []
        usd = ('{"isin":"US0000000001","provider":"yahoo","symbol":"X","currency":"USD","status":"ok","data":['
               '{"date":"2026-12-04","close":110.5},{"date":"2026-12-07","close":113.9800033569336},'
               '{"date":"2026-12-08","close":120.0}]}')
        gbp = {"isin": "GB0000000002", "provider": "yahoo", "symbol": "Y.L", "currency": "GBp", "status": "ok",
               "data": [{"date": "2026-12-07", "close": 1900}]}
        api = SecurityPriceApi("http://kurs-api.test/api/v1/", opener=opener_for({"US0000000001": usd, "GB0000000002": gbp}, calls))
        close = api.latest_close("US0000000001", date(2026, 12, 8), today=date(2026, 12, 8))
        # Laufender Tag (8.12.) ist noch kein Schlusskurs; Rauschen auf 4 Nachkommastellen gerundet.
        self.assertEqual((close.day, close.price, close.currency, close.provider), (date(2026, 12, 7), Decimal("113.98"), "USD", "yahoo"))
        self.assertIn("to=2026-12-07", calls[0])
        pence = api.latest_close("GB0000000002", date(2026, 12, 8), today=date(2026, 12, 9))
        self.assertEqual((pence.price, pence.currency), (Decimal("19"), "GBP"))
        # Krypto (21.12.2026): mit include_today zählt der Tageswert des laufenden Tages als aktueller Kurs.
        live = api.latest_close("US0000000001", date(2026, 12, 8), today=date(2026, 12, 8), include_today=True)
        self.assertEqual((live.day, live.price), (date(2026, 12, 8), Decimal("120")))
        self.assertIn("to=2026-12-08", calls[-1])

    def test_online_refresh_uses_quote_date_currency_and_actual_time(self):
        stamp = int(datetime(2026, 12, 21, 14, 30, tzinfo=timezone.utc).timestamp())
        calls = []
        quote = {"source": "Yahoo Finance", "timestamp": stamp, "price": 1900, "currency": "GBp", "symbol": "TEST.L"}
        api = SecurityPriceApi("http://kurs-api.test/api/v1", opener=opener_for({"yahoo/refresh": {
            "data": {"GB0000000002": quote, "OLD": {**quote, "timestamp": stamp - 86400}}}}, calls))
        result = api.refresh_online(date(2026, 12, 21))
        self.assertEqual(list(result), ["GB0000000002"])
        self.assertEqual((result["GB0000000002"].price, result["GB0000000002"].currency,
                          result["GB0000000002"].provider, result["GB0000000002"].quote_time),
                         (Decimal("19"), "GBP", "yahoo-live", "2026-12-21T15:30:00+01:00"))
        self.assertEqual(calls, ["http://kurs-api.test/api/v1/yahoo/refresh"])

    def test_missing_unknown_or_unconfigured_api_gives_none(self):
        calls = []
        api = SecurityPriceApi("http://kurs-api.test/api/v1", opener=opener_for(
            {"EMPTY": {"status": "ok", "currency": "EUR", "data": []}, "BAD": {"status": "not_found"}}, calls))
        for symbol in ("EMPTY", "BAD", "OFFLINE"):
            self.assertIsNone(api.latest_close(symbol, date(2026, 12, 8), today=date(2026, 12, 9)), symbol)
        self.assertIsNone(SecurityPriceApi("", opener=opener_for({}, calls)).latest_close("X", date(2026, 12, 8)))

    def test_broken_answer_skips_only_this_security(self):
        class Broken(io.BytesIO):
            def read(self, *_args):
                raise IncompleteRead(b"{", 100)

        good = opener_for({"GUT": {"status": "ok", "currency": "EUR", "symbol": "GUT", "provider": "yahoo",
                                   "data": [{"date": "2026-12-08", "close": 12.5}]}}, [])
        api = SecurityPriceApi("http://kurs-api.test/api/v1", opener=lambda request, timeout:
                               Broken() if "KAPUTT" in request.full_url else good(request, timeout))
        self.assertIsNone(api.latest_close("KAPUTT", date(2026, 12, 8), today=date(2026, 12, 9)))
        self.assertFalse(api.unreachable)  # der Kursverlauf läuft mit dem nächsten Wertpapier weiter
        self.assertEqual(api.latest_close("GUT", date(2026, 12, 8), today=date(2026, 12, 9)).price, Decimal("12.5"))
        self.assertEqual(SecurityPriceApi("http://kurs-api.test/api/v1", opener=lambda *_a, **_k: Broken()).refresh_online(), {})

    def test_crypto_symbol_needs_unique_crypto_hit(self):
        api = SecurityPriceApi("http://kurs-api.test/api/v1", opener=opener_for({
            "q=Bitcoin": {"data": [{"isin": "BTC-USD", "asset_type": "crypto", "status": "ok"},
                                   {"isin": "DE0000000003", "asset_type": "equity", "status": "ok"}]},
            "q=Coin": {"data": [{"isin": "A-USD", "asset_type": "crypto"}, {"isin": "B-USD", "asset_type": "crypto"}]}}, []))
        self.assertEqual(api.crypto_symbol("Bitcoin"), "BTC-USD")
        self.assertIsNone(api.crypto_symbol("Coin"))


class ApiValuationTotalsTests(unittest.TestCase):
    def test_api_valuation_replaces_report_value_and_counts_as_calculated(self):
        day = date(2026, 12, 8)
        report = DepotHolding("d1", "i1", day, date(2026, 12, 1), RationalAmount(10), RationalAmount(10), "calculated",
                              market_value=ExactValue("100"), market_value_currency="EUR", purchase_value=ExactValue("80"),
                              purchase_value_currency="EUR", gain_loss=ExactValue("20"), gain_loss_currency="EUR",
                              api_price=RationalAmount(11), api_price_currency="EUR", api_price_date=date(2026, 12, 7),
                              api_market_value=RationalAmount(110), api_purchase_value=RationalAmount(80),
                              api_purchase_source="reported", api_gain_loss=RationalAmount(30), api_value_currency="EUR")
        result = holdings_totals((report,))
        self.assertEqual({(t.metric, t.currency): t.amount.text for t in result["totals"] if t.amount}[("market_value", "EUR")], "100")
        calculated = {(t.metric, t.currency): t.amount.text for t in result["totals_with_calculated"] if t.amount}
        self.assertEqual((calculated[("market_value", "EUR")], calculated[("purchase_value", "EUR")], calculated[("gain_loss", "EUR")]),
                         ("110", "80", "30"))
        # Kaufwert laut Report zählt nicht als berechnet.
        self.assertEqual(result["calculated_counts"], (("gain_loss", "EUR", 1), ("market_value", "EUR", 1)))


if __name__ == "__main__":
    unittest.main()
