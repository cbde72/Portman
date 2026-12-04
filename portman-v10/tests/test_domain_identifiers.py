"""WKN-Ableitung aus deutschen ISINs: nur als Vorschlag, nie geraten."""
import unittest

from portman_v10.domain.identifiers import isin_checksum_valid, wkn_from_german_isin


class WknFromGermanIsinTests(unittest.TestCase):
    def test_german_isin_with_embedded_wkn(self):
        for isin, wkn in (("DE000BASF111", "BASF11"), ("DE0007164600", "716460"), ("DE0008404005", "840400"),
                          ("DE000A111338", "A11133"), (" de0007100000 ", "710000")):
            with self.subTest(isin=isin):
                self.assertEqual(wkn_from_german_isin(isin), wkn)

    def test_no_derivation_for_foreign_wrong_checksum_or_other_national_part(self):
        for isin in ("US0378331005", "IE00BZ12WP82", "DE000BASF112", "DE1234567896", "DE000BASF11", "", None):
            with self.subTest(isin=isin):
                self.assertIsNone(wkn_from_german_isin(isin))

    def test_checksum(self):
        self.assertTrue(isin_checksum_valid("US0378331005"))
        self.assertFalse(isin_checksum_valid("US0378331006"))


if __name__ == "__main__":
    unittest.main()
