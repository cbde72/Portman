from datetime import date
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, InstrumentInput
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import import_run  # noqa: E402

FIRST = ("comdirect\nFinanzreport Nr. 1 per 01.06.2026\nGirokonto DE00000000000000000001\nAlter Saldo 01.05.2026 100,00\n"
         "01.06.2026 01.06.2026 Habenzinsen +10,00\nNeuer Saldo 01.06.2026 110,00")
SECOND = ("comdirect\nFinanzreport Nr. 2 per 01.07.2026\nGirokonto DE00000000000000000001\nAlter Saldo 01.06.2026 110,00\n"
          "01.07.2026 01.07.2026 Kartenzahlung -2,50\nNeuer Saldo 01.07.2026 107,50")


class ImportRunTests(unittest.TestCase):
    """Messlauf: chronologisch, Dubletten per Hash einmal, Stammdaten aus Seed-Profil, nur Kennzahlen im Ergebnis."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "belege"
        (self.source / "2026").mkdir(parents=True)
        # Absichtlich vertauschte Ablage und eine inhaltsgleiche Kopie im Jahresordner.
        (self.source / "2026-07-01_Finanzreport_Nr._2_X.pdf").write_bytes(make_text_pdf(SECOND))
        (self.source / "2026-06-01_Finanzreport_Nr._1_X.pdf").write_bytes(make_text_pdf(FIRST))
        (self.source / "2026" / "2026-06-01_Finanzreport_Nr._1_X.pdf").write_bytes(make_text_pdf(FIRST))
        seed = self.root / "seed"
        seed.mkdir()
        store = SQLiteStore(seed / "v10.sqlite")
        store.migrate()
        giro = store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                               identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        store.save_account(AccountInput("Depot", "position", "depot", "comdirect", reference_account_id=giro.account_id,
                                        identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        self.seed = seed

    def test_documents_are_unique_and_chronological(self):
        documents = import_run.unique_documents(self.source)
        self.assertEqual([value[0] for value in documents], [date(2026, 6, 1), date(2026, 7, 1)])

    def test_run_commits_in_order_and_reports_only_metrics(self):
        report = import_run.run(self.source, self.seed, self.root / "out")
        self.assertEqual(report["documents"], 2)
        self.assertEqual(report["seed"], {"accounts": 2, "instruments": 1})
        self.assertEqual([entry["committed"] for entry in report["per_document"]], [True, True], report["per_document"])
        year = report["years"]["2026"]
        self.assertEqual((year["belege"], year["übernommen"]), (2, 2))
        self.assertEqual(year.get("saldo_stimmt"), 2, "Schlusssaldo je Report stimmt mit dem V10-Stand überein")
        self.assertEqual(year["sperrgründe"], {})
        stored = Path(report["output"]).read_text(encoding="utf-8")
        for secret in ("DE00000000000000000001", "110", "Habenzinsen", "Kartenzahlung"):
            self.assertNotIn(secret, stored.replace(report["profile_dir"].replace("\\", "\\\\"), ""))
        self.assertEqual(json.loads(stored)["years"], report["years"])

    def test_missing_booking_shows_as_balance_deviation(self):
        """Fehlt eine Buchung (Saldo laut Report passt nicht zu den übernommenen Zeilen), meldet der Lauf eine Abweichung."""
        broken = SECOND.replace("Neuer Saldo 01.07.2026 107,50", "Neuer Saldo 01.07.2026 100,00")
        (self.source / "2026-07-01_Finanzreport_Nr._2_X.pdf").write_bytes(make_text_pdf(broken))
        report = import_run.run(self.source, self.seed, self.root / "out")
        year = report["years"]["2026"]
        if year["übernommen"] == 2:
            self.assertEqual((year.get("saldo_stimmt"), year.get("saldo_weicht_ab")), (1, 1))
        else:
            self.assertTrue(year["sperrgründe"], "ohne Übernahme muss ein Sperrgrund genannt sein")


if __name__ == "__main__":
    unittest.main()
