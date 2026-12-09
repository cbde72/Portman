import unittest

from portman_v10.infrastructure.gleif import lookup, normalize_isin, suggestion_from


class GleifTests(unittest.TestCase):
    def setUp(self):
        self.isin = "US5949181045"
        self.payload = {"data": [{"id": "INR2EJN1ERAN0W5ZP974", "attributes": {
            "lei": "INR2EJN1ERAN0W5ZP974",
            "entity": {"legalName": {"name": "MICROSOFT CORPORATION"}, "legalAddress": {"country": "US"}},
        }}]}

    def test_normalize_isin_and_reject_invalid_format(self):
        self.assertEqual(normalize_isin(" us5949181045 "), self.isin)
        with self.assertRaises(ValueError):
            normalize_isin("invalid")
        with self.assertRaisesRegex(ValueError, "Prüfziffer"):
            normalize_isin("US5949181044")

    def test_lookup_returns_suggestion_and_identifiers_without_persisting(self):
        sent = []
        result, message = lookup(" us5949181045 ", lambda isin: (sent.append(isin) or 200, self.payload))
        self.assertIsNone(message)
        self.assertEqual(sent, [self.isin])
        self.assertEqual(result.legal_name, "MICROSOFT CORPORATION")
        self.assertEqual(result.country, "US")
        self.assertEqual([(item.identifier_type, item.context, item.value) for item in result.identifiers()], [
            ("LEI", f"isin:{self.isin}", "INR2EJN1ERAN0W5ZP974"),
            ("ISSUER_COUNTRY", f"isin:{self.isin}", "US"),
        ])

    def test_ambiguous_or_incomplete_results_are_not_guessed(self):
        multiple = {"data": [*self.payload["data"], *self.payload["data"]]}
        self.assertIsNone(suggestion_from(multiple, self.isin))
        broken = {"data": [{"id": "bad", "attributes": {"entity": {}}}]}
        self.assertIsNone(suggestion_from(broken, self.isin))

    def test_failed_request_returns_message(self):
        result, message = lookup(self.isin, lambda _isin: (503, None))
        self.assertIsNone(result)
        self.assertTrue(message)


if __name__ == "__main__":
    unittest.main()
