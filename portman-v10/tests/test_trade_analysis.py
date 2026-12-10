"""Reiter Trades im Kern (10. Dezember 2026): Volumen, Status, Ergebnis, Monate, Wertpapiere, Reihenfolge."""
from datetime import date
import unittest

from portman_v10.application.contracts import RealizedGain, RealizedGainsReport, TransactionSummary
from portman_v10.application.trade_analysis import total, trade_analysis
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.domain.values import ExactValue

YEAR = 2025
DEPOTS = {"d1", "d2"}


def trade(event_id, day, kind, amount, instrument="i1", currency="EUR", depot="d1", quantity="1"):
    return TransactionSummary(event_id, day, kind, kind, (depot, "cash"), (instrument,),
                              ExactValue(amount) if amount is not None else None, currency if amount is not None else None,
                              quantity=ExactValue(quantity), quantity_instrument_id=instrument)


def gain(event_id, result, status="known"):
    return RealizedGain(event_id, date(YEAR, 6, 1), "d1", "i1", R(1), "EUR", None, None, None, None, None, None,
                        R.from_decimal(result) if result is not None else None, status,
                        None if status == "known" else "Kaufposten fehlt", (), R(0))


def report(*items):
    return RealizedGainsReport(YEAR, (), 4, (YEAR,), items, ())


class TotalTests(unittest.TestCase):
    def test_status_rules(self):
        self.assertEqual(total(()).status, None)
        self.assertEqual((total((R(2), R(3))).amount, total((R(2), R(3))).status), (R(5), "complete"))
        self.assertEqual((total((R(2), None)).amount, total((R(2), None)).status, total((R(2), None)).count),
                         (R(2), "incomplete", 2))
        self.assertEqual((total((None,)).amount, total((None,)).status), (None, "unknown"), "unbekannt, nie 0")


class TradeAnalysisTests(unittest.TestCase):
    def test_volumes_results_months_and_order(self):
        transactions = (
            trade("b1", date(YEAR, 1, 5), "BUY", "-100.50"),
            trade("b2", date(YEAR, 1, 20), "BUY", None, instrument="i2", depot="d2"),  # ohne Geldbuchung
            trade("b3", date(YEAR, 3, 2), "BUY", "-1000", instrument="i2", depot="d2"),
            trade("s1", date(YEAR, 6, 1), "SELL", "250"),
            trade("s2", date(YEAR, 7, 1), "REDEMPTION", "80", instrument="i3"),
            trade("u1", date(YEAR, 8, 1), "BUY", "-30", instrument="i4", currency="USD"),
            trade("x1", date(YEAR, 8, 1), "DIVIDEND", "5"),  # keine Tradeart
            trade("old", date(YEAR - 1, 12, 31), "BUY", "-1"),  # anderes Jahr
        )
        result = trade_analysis(YEAR, (), 4, transactions, report(gain("s1", "40"), gain("s2", None, "unknown")), DEPOTS)
        self.assertEqual((result.buys.amount, result.buys.status, result.buys.count), (R.from_decimal("1100.50"), "incomplete", 3),
                         "Fremdwährung nicht in der EUR-Summe, fehlender Betrag macht sie unvollständig")
        self.assertEqual((result.sells.amount, result.sells.status, result.sells.count), (R(330), "complete", 2))
        self.assertEqual((result.result.amount, result.result.status), (R(40), "incomplete"))
        self.assertEqual((result.gains, result.losses), (R(40), R(0)))
        self.assertEqual(result.foreign_currencies, ("USD",))
        self.assertEqual([row.event_id for row in result.trades], ["u1", "s2", "s1", "b3", "b2", "b1"], "neueste zuerst")
        first = result.trades[-1]
        self.assertEqual((first.account_id, first.volume, first.quantity), ("d1", R.from_decimal("100.50"), R(1)))
        self.assertEqual(result.trades[2].result_status, "known")
        self.assertEqual((result.trades[1].result, result.trades[1].result_status), (None, "unknown"))
        self.assertEqual(len(result.months), 12)
        january = result.months[0]
        self.assertEqual((january.buys.amount, january.buys.status, january.buys.count), (R.from_decimal("100.50"), "incomplete", 2))
        self.assertIsNone(result.months[1].buys.status)
        self.assertEqual([row.instrument_id for row in result.by_instrument], ["i2", "i1", "i3", "i4"],
                         "absteigend nach EUR-Volumen")
        self.assertEqual((result.by_instrument[1].result.amount, result.by_instrument[1].result.status), (R(40), "complete"))
        self.assertIsNone(result.by_instrument[0].result.status, "ohne Verkauf kein Ergebnis")

    def test_no_known_result_means_unknown_gains(self):
        result = trade_analysis(YEAR, (), 4, (trade("s1", date(YEAR, 6, 1), "SELL", "250"),),
                                report(gain("s1", None, "uncertain")), DEPOTS)
        self.assertEqual((result.result.amount, result.result.status), (None, "unknown"))
        self.assertEqual((result.gains, result.losses), (None, None), "kein bekanntes Ergebnis → unbekannt, nicht 0")


if __name__ == "__main__":
    unittest.main()
