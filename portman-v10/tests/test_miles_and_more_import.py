"""Parser 0.68.0: Miles & More Kreditkarten-Umsatzabrechnung bucht auf das Kreditkarten-Geldkonto (synthetische Daten).

Zuordnung über die letzten vier Ziffern der Kartennummer (Kennung „card_number“ im Kontext „miles & more“); die
vollständige Kartennummer wird nie gespeichert oder angezeigt. Die Kartennummer ist die öffentliche Mastercard-Testnummer.
"""
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

STATEMENT = """Betrag in
EURKursBetrag Währung
Angabe des Unternehmens/Verwendungszweck
Datum
Buchung
Beleg-
datum
+100,00Saldoübertrag Vormonat03.02.2026
-50,00MUSTERMARKT 0001, Musterstadt, DEU09.02.2026 07.02.2026
+25Meilen
-20,221,17705-23,80USDBEISPIEL *ABO DIENST, SAN
FRANCISCO, CA
27.02.202626.02.2026
-0,39AUSLANDSEINSATZENTGELT
+10Meilen
+200,00ÜBERWEISUNG02.03.202601.03.2026
+0,02ZINSGUTSCHRIFT03.03.202602.03.2026
-0,01KAPITALERTRAGSTEUER03.03.202602.03.2026
-11,50MONATLICHER KARTENPREIS03.03.2026 03.03.2026
+217,90Saldo
Ihr ausgewiesenes Guthaben wird mit den nächsten Zahlungsforderungen verrechnet.
Deutsche Bank AG
Credit Card Service
Frau
Erika Musterfrau
Musterweg 1
12345 Musterstadt
Miles & More Gold Credit Card (Kreditkarte)
Umsatzabrechnung
AbrechnungsdatumMiles & More ServicekartennummerFilial-/KundennummerKreditkartennummerSeite
03. März 2026111111111111111222/33333335555 5555 5555 44441/1
Kartenausgebende Bank: Deutsche Bank AG
"""

DKB_STATEMENT = """Die Lufthansa Miles & More Credit Card ist ein Kooperationsprodukt der Deutsche Kreditbank AG und der
Deutsche Lufthansa AG.
Umsatzabrechnung
Lufthansa Card: 555555 xxxxxx 4444
Abrechnungs-Nr.: 12345678 vom 28.04.2015
Verfügungsrahmen: 5.000 EUR (inkl. Zusatz)
Pos. Kauf-Datum Umsatzbeschreibung Währung Netto Brutto EUR
Buch.Datum Kurs(zum Euro)
1 31.03.15 Saldovortrag EUR 1.000,00 H 1.000,00 H
2 01.04.15 Ihre Einzahlung vom 01.04.2015 EUR 200,00 H 200,00 H
3 29.04.15 Guthabenzinsen EUR 0,50 H 0,50 H
4 29.04.15 Kapitalertragsteuer EUR 0,12 S 0,12 S
5 29.03.15 Musterversand SE EUR 100,00 S 100,00 Sa
30.03.15 Internet
6 14.04.15 Musterladen EUR 60,00 S 60,00 Sa
15.04.15 Musterstadt
Gesamtsumme Abrechnung EUR 1.040,38 H 1.040,38 H
Abrechnungsbetrag EUR 1.040,38 H
Diese Abrechnung enthält alle Umsätze im Abrechnungszeitraum vom 29.03.2015 bis 28.04.2015.
"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class MilesAndMoreImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _card(self, context="miles & more", value="KARTE-4444"):
        return self.store.save_account(AccountInput(
            "Miles & More Kreditkarte", "cash", "credit_card", "Miles & More", "EUR",
            identifiers=(AccountIdentifier("card_number", context, value),)), None)

    def _import(self, name="miles-and-more-2026-03.pdf", text=STATEMENT):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        return job, self.workflow.get_import_preview(job.import_id), self.workflow.get_import_review_state(job.import_id)

    def _balance(self, account_id):
        line = next(line for line in self.workflow.get_overview(date(2026, 3, 31), (account_id,)).lines
                    if line.instrument_id is None)
        return Decimal(line.value.text)

    def test_statement_books_on_credit_card_account_by_last_four(self, _link):
        card = self._card()
        job, preview, review = self._import()
        document, = preview.documents
        self.assertEqual((document.plugin_id, document.handler_id), ("miles-and-more.kreditkarte", "umsatzabrechnung"))
        rows = list(preview.items)
        self.assertEqual({item.kind for item in rows}, {"CASH_BOOKING"})
        movements = [movement for item in rows for movement in item.movements]
        self.assertTrue(all(movement.account_id == card.account_id for movement in movements), movements)
        self.assertEqual({movement.account_reference for movement in movements}, {"Karte ···· 4444"})
        self.assertEqual(sorted(movement.amount.text for movement in movements),
                         ["-0.01", "-0.39", "-11.5", "-20.22", "-50", "0.02", "200"])
        market = next(item for item in rows if item.purpose == "MUSTERMARKT 0001, Musterstadt, DEU")
        self.assertEqual((market.movements[0].date, market.movements[0].booking_date), (date(2026, 2, 9), date(2026, 2, 9)))
        purposes = {item.purpose for item in rows}
        self.assertIn("MUSTERMARKT 0001, Musterstadt, DEU", purposes)
        self.assertIn("BEISPIEL *ABO DIENST, SAN FRANCISCO, CA", purposes)
        section, = document.account_sections
        self.assertEqual((section.account_id, section.card_last_four), (card.account_id, "4444"))
        self.assertNotIn("5555 5555 5555 4444", repr(preview))
        self.assertTrue(review.commit_ready, [(state.candidate_id, state.allowed_actions) for state in review.items])
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "miles-1"))
        self.assertEqual(len(report.created_event_ids), 7)
        # Der Saldoübertrag (100,00) wird Anfangsbestand des leeren Kartenkontos: Kontostand = Saldo laut Beleg.
        self.assertEqual(self._balance(card.account_id), Decimal("217.90"))
        fee = next(item for item in rows if item.movements[0].amount.text == "-0.39")
        self.assertEqual(fee.purpose, "AUSLANDSEINSATZENTGELT – BEISPIEL *ABO DIENST, SAN FRANCISCO, CA")
        self.assertEqual((fee.movements[0].date, fee.movements[0].booking_date), (date(2026, 2, 27), None))
        taxes = [(component.kind, component.amount.text) for item in rows for component in item.components
                 if component.category == "tax"]
        self.assertEqual(taxes, [("CAPITAL_GAINS_TAX", "0.01")])
        interest = next(item for item in rows if item.purpose == "ZINSGUTSCHRIFT")
        self.assertEqual([(component.kind, component.amount.text) for component in interest.components
                          if component.category == "tax"], [("CAPITAL_GAINS_TAX", "0.01")])
        tax_line = next(item for item in rows if item.purpose == "KAPITALERTRAGSTEUER")
        self.assertEqual(tax_line.movements[0].amount.text, "-0.01")
        self.assertFalse(any(component.category == "tax" for component in tax_line.components))

        # Gleicher Beleg erneut: nur verknüpfen, nicht doppelt buchen.
        job, preview, review = self._import("miles-and-more-2026-03-kopie.pdf", STATEMENT + "\n ")
        self.assertEqual({state.automatic_action for state in review.items}, {"link"})

    def test_former_dkb_statement_books_on_its_own_card_account(self, _link):
        """Parser 0.71.0: frühere Abrechnung der Deutschen Kreditbank AG; Vortrag als Anfangsbestand, Steuer am Zinsertrag."""
        card = self._card()
        _job, preview, review = self._import("abrechnung-2015-04.pdf", DKB_STATEMENT)
        self.assertEqual((preview.documents[0].plugin_id, preview.documents[0].handler_id),
                         ("miles-and-more.kreditkarte", "umsatzabrechnung"))
        self.assertTrue(review.commit_ready, [(state.candidate_id, state.allowed_actions) for state in review.items])
        self.assertEqual(sorted(movement.amount.text for item in preview.items for movement in item.movements),
                         ["-0.12", "-100", "-60", "0.5", "200"])
        report = self.workflow.commit_import(CommitImport(preview.import_id, preview.revision, "dkb-1"))
        self.assertEqual(len(report.created_event_ids), 5)
        self.assertEqual(self._balance(card.account_id), Decimal("1040.38"))
        interest = next(item for item in preview.items if item.purpose == "Guthabenzinsen")
        self.assertEqual([(component.kind, component.amount.text) for component in interest.components
                          if component.category == "tax"], [("CAPITAL_GAINS_TAX", "0.12")])

    def test_card_of_other_context_is_not_matched(self, _link):
        self._card(context="comdirect")
        _job, preview, review = self._import()
        self.assertTrue(all(movement.account_id is None for item in preview.items for movement in item.movements))
        self.assertFalse(review.commit_ready)


if __name__ == "__main__":
    unittest.main()
