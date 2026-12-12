"""V10-142: Baader-Vorabpauschale als Steuerinformation (keine Geld- oder Stückbewegung aus diesem Beleg).

Synthetischer Beleg; keine echten Depot- oder Kontodaten.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, InstrumentInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf


def baader_advance(payday: str = "Zahltag: 02.01.2026\n") -> str:
    return ("Baader Bank\nDepot-Nr.: 1234567\nVorabpauschale\nReferenz-Nr.: 987654\n"
            "Nominale ISIN: IE00B4L5Y983 WKN: A0RPWH\nSTK 10,000 Muster Welt ETF\n"
            "Kapitalertragsteuer EUR 2,50\nSolidaritätszuschlag EUR 0,13\n"
            "Bemessungsgrundlage zur Kapitalertragsteuer EUR 14,30 EUR 10,01\n" + payday +
            "Zu Lasten Konto 12345 Valuta: 02.01.2026 EUR 2,63\n")


class BaaderAdvanceTaxTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "Baader Depot", "position", "depot", "Baader Bank",
            identifiers=(AccountIdentifier("depot_number", "baader bank", "1234567"),)), None)
        self.fund = self.store.save_instrument(InstrumentInput("Muster Welt ETF", "ETF", isin="IE00B4L5Y983"), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _import(self, text, name="baader-vap.pdf"):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
        return preview

    def _count(self, table):
        connection = self.store.connect()
        try:
            return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        finally:
            connection.close()

    def test_notice_is_information_without_movements(self):
        preview = self._import(baader_advance())
        item, = preview.items
        self.assertEqual((item.review_status, item.movements), ("information", ()))
        self.assertEqual((self._count("events"), self._count("positions")), (0, 0), "keine Buchung aus diesem Beleg")
        entry, = self.store.get_tax_year_overview(2026).advance_taxes
        values = {value.subtype: value.amount for value in entry.components}
        self.assertEqual((entry.instrument_id, entry.depot_account_id), (self.fund.instrument_id, self.depot.account_id))
        self.assertEqual((values["CAPITAL_GAINS_TAX"], values["SOLIDARITY_SURCHARGE"]), (ExactValue("2.5"), ExactValue("0.13")))
        self.assertEqual(values["actually_withheld_tax"], ExactValue("2.63"))

    def test_same_document_again_creates_no_second_notice(self):
        self._import(baader_advance())
        self._import(baader_advance(), "baader-vap-kopie.pdf")
        self.assertEqual(len(self.store.get_tax_year_overview(2026).advance_taxes), 1)

    def test_without_payday_the_tax_year_stays_unknown_and_nothing_is_stored(self):
        preview = self._import(baader_advance(""))
        self.assertFalse(any(item.movements for item in preview.items))
        self.assertEqual(self._count("instrument_tax_notices"), 0)
        self.assertEqual(self._count("events"), 0)

    def test_month_rows_fund_type_and_full_tax_give_exact_details_b3_b4(self):
        """Baader B3/B4: Summe der Monatszeilen vor Teilfreistellung exakt, Satz aus belegter Fondsart, Verbrauch 0 abgeleitet."""
        text = ("Baader Bank\nDepot-Nr.: 1234567\nVorabpauschale\nReferenz-Nr.: 987655\n"
                "Nominale ISIN: IE00B4L5Y983 WKN: A0RPWH\nSTK 10,000 Muster Welt ETF\n"
                "Kapitalertragsteuer EUR 2,50 -\nSolidaritätszuschlag EUR 0,13 -\nZahltag: 02.01.2026\n"
                "Zu Lasten Konto 12345 Valuta: 02.01.2026 EUR 2,63\n"
                "Bemessungsgrundlagen Steuerpflicht brutto Steuerpflicht netto\n"
                "Vorabpauschale Aktienfonds vor Teilfreistellung ab Jan EUR 9,52 EUR 9,52\n"
                "Vorabpauschale Aktienfonds vor Teilfreistellung ab Mrz EUR 4,77 EUR 4,77\n"
                "Vorabpauschale Aktienfonds nach Teilfreistellung ab Jan EUR 6,66 EUR 6,66\n"
                "Vorabpauschale Aktienfonds nach Teilfreistellung ab Mrz EUR 3,34 EUR 3,34\n"
                "Bemessungsgrundlage zur Kapitalertragsteuer EUR 10,00 EUR 10,00\n")
        self._import(text, "baader-vap-zeilen.pdf")
        entry, = self.store.get_tax_year_overview(2026).advance_taxes
        values = {value.subtype: value for value in entry.components}
        self.assertEqual(values["advance_before_partial_exemption"].amount, ExactValue("14.29"))
        self.assertEqual(values["partial_exemption_rate"].amount, ExactValue("0.3"))
        self.assertEqual((values["exemption_order_used"].amount, values["exemption_order_used"].derived), (ExactValue("0"), True))

    def test_net_basis_below_gross_basis_derives_no_zero_exemption_b4(self):
        """Steuer passt zur Basis nach Freistellung (Netto 10,01 von Brutto 14,30): kein abgeleiteter Nullverbrauch."""
        self._import(baader_advance())
        entry, = self.store.get_tax_year_overview(2026).advance_taxes
        used = next(value for value in entry.components if value.subtype == "exemption_order_used")
        self.assertIsNone(used.amount)


if __name__ == "__main__":
    unittest.main()
