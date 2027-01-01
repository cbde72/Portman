"""3. Dezember 2026: pbb-direkt- und finvesto-Konto-flex-Auszüge werden wie Renault (4.66 c) als Geldbuchung übernommen.

Vorher lehnte die Übernahme typisierte Auszugszeilen (Zinsgutschrift, Überweisung) auch nach ausdrücklichem Annehmen ab.
"""
from datetime import date
from decimal import Decimal
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_parsers.api import CashMovement, CashMovementType, CashStatus, FinancialEvent, ParsedDocument, TaxComponent, TaxEvent
from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, OpeningBalanceInput,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter, V10_STATEMENT_TAX_LINE_HANDLERS
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

PBB = """pbb direkt
Kontoauszug Nr.: 001/2025
Kontonummer: 1234567890 dazugeh. IBAN: DE00123456789012345678
Kontenart: Tagesgeldkonto
Alter Saldo vom 31.12.2024 in EUR 100,00+
02.01. 02.01. Zinsabschluss 01.10.2024 - 31.12.2024 0,12+
Neuer Saldo 31.12.2025 Nr. 001/2025 Währung EUR 100,12+
"""

# 4.77: echte pbb-Auszüge drucken „dazugehörige IBAN“; Festgeldlaufzeit steht in der Folgezeile (synthetisch).
PBB_FESTGELD = """pbb direkt
Kontoauszug Nr: 001/2023 Seite 1 von 1
Kontonummer : 1234567891 dazugehörige IBAN: DE00 1234 5678 9012 3456 81
Kontenart : Festgeldkonto
Kontowährung: EUR
Alter Saldo vom 11.12.2023 in EUR 0,00+
Buchungs- Valuta Buchungstext Betrag
datum in EUR
12.12. 12.12. Anlage Festgeld zu 4.250 % vom 5.000,00+
12.12.2023 bis 12.12.2033
Neuer Saldo 31.12.2023 Nr. 001/2023 Währung EUR 5.000,00+
Der ausgewiesene Kontosaldo kann durch abweichende Wertstellung (Valuta) vom
wertmäßigen Kontostand abweichen.
"""

FLEX = """FNZ Bank SE
Kontoauszug für Ihr finvesto Konto flex
Kontostand alt:
01.01.2023 10,00 EUR
Buchungstag Belegnummer Valuta Buchungstext/Zahlungsinformation Betrag Währung
02.01.2023 02.01.20234711 Überweisung -10,00 EUR
Kontostand neu:
02.01.2023 0,00 EUR
IBAN: DE00 1234 5678 9012 3456 79, BIC: TESTDEMMXXX
"""


# Parserauftrag 4.76: Chase Tagesgeld (synthetisch).
CHASE = """Kontoauszug – Chase Tagesgeld
Datum: 01. April 2026
Zeitraum: 01. März 2026 – 31. März 2026
IBAN: DE00 1234 5678 9012 3456 80
BIC: CHASDEF2
J.P. Morgan SE
Startsaldo: 0,00 €
Kontogutschriften: +250,00 €
Kontobelastungen: -0,00 €
Endsaldo: 250,00 €
Transaktionsübersicht
Datum Beschreibung Betrag Kontostand
01. März 2026 Startsaldo 0,00 €
05. März 2026 Von Erika Musterfrau
IBAN: DE00 9999 8888 7777 6666 55
Einlage
+250,00 € 250,00 €
31. März 2026 Endsaldo 250,00 €
Seite 1 von 1
"""

# V10-498/499: Folgemonate mit Steuerabzügen; der Mai schließt an den April an.
CHASE_APRIL = """Kontoauszug – Chase Tagesgeld
Datum: 01. Mai 2026
Zeitraum: 01. April 2026 – 30. April 2026
IBAN: DE00 1234 5678 9012 3456 80
BIC: CHASDEF2
J.P. Morgan SE
Startsaldo: 250,00 €
Kontogutschriften: +7,37 €
Kontobelastungen: -0,00 €
Endsaldo: 257,37 €
Transaktionsübersicht
Datum Beschreibung Betrag Kontostand
01. April 2026 Startsaldo 250,00 €
30. April 2026 Zinsen
Steuerabzüge:
2,50 € Kapitalertragssteuer
0,13 € Solidaritätszuschlag
0,00 € Kirchensteuer
+7,37 € 257,37 €
30. April 2026 Endsaldo 257,37 €
Seite 1 von 1
"""
CHASE_MAI = """Kontoauszug – Chase Tagesgeld
Datum: 01. Juni 2026
Zeitraum: 01. Mai 2026 – 31. Mai 2026
IBAN: DE00 1234 5678 9012 3456 80
BIC: CHASDEF2
J.P. Morgan SE
Startsaldo: 257,37 €
Kontogutschriften: +1,00 €
Kontobelastungen: -0,00 €
Endsaldo: 258,37 €
Transaktionsübersicht
Datum Beschreibung Betrag Kontostand
01. Mai 2026 Startsaldo 257,37 €
05. Mai 2026 Von Erika Musterfrau
IBAN: DE00 9999 8888 7777 6666 55
Einlage
+1,00 € 258,37 €
31. Mai 2026 Endsaldo 258,37 €
Seite 1 von 1
"""

@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class StatementCashImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.pbb = self.store.save_account(AccountInput(
            "pbb Tagesgeld", "cash", "savings", "pbb direkt", "EUR",
            identifiers=(AccountIdentifier("iban", "pbb direkt", "DE00123456789012345678"),)), None)
        self.flex = self.store.save_account(AccountInput(
            "Konto flex", "cash", "settlement", "FNZ Bank", "EUR",
            identifiers=(AccountIdentifier("iban", "fnz bank", "DE00123456789012345679"),)), None)
        self.store.record_opening(OpeningBalanceInput("pbb-opening", self.pbb.account_id, date(2024, 12, 31), "EUR", ExactValue("100")))
        self.festgeld = self.store.save_account(AccountInput(
            "pbb Festgeld", "cash", "fixed_term", "pbb direkt", "EUR",
            identifiers=(AccountIdentifier("iban", "pbb direkt", "DE00123456789012345681"),)), None)
        self.store.record_opening(OpeningBalanceInput("festgeld-opening", self.festgeld.account_id, date(2023, 12, 11), "EUR", ExactValue("0")))
        self.chase = self.store.save_account(AccountInput(
            "Chase Tagesgeld", "cash", "savings", "Chase", "EUR",
            identifiers=(AccountIdentifier("iban", "chase", "DE00123456789012345680"),)), None)
        self.store.record_opening(OpeningBalanceInput("chase-opening", self.chase.account_id, date(2026, 3, 1), "EUR", ExactValue("0")))
        self.store.record_opening(OpeningBalanceInput("flex-opening", self.flex.account_id, date(2023, 1, 1), "EUR", ExactValue("10")))
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self, name, text):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        return job, self.workflow.get_import_preview(job.import_id), self.workflow.get_import_review_state(job.import_id)

    def _balance(self, account_id, as_of):
        line = next(line for line in self.workflow.get_overview(as_of, (account_id,)).lines if line.instrument_id is None)
        return Decimal(line.value.text)

    def test_pbb_finvesto_and_chase_keep_tax_details_on_tax_cash_rows(self, _link):
        tax_event = TaxEvent("tax-1", "event-1", "CAPITAL_GAINS_TAX",
                             (TaxComponent("CAPITAL_GAINS_TAX", Decimal("0.19"), "EUR"),))
        event = FinancialEvent("event-1", "doc-1", "TAX_DEBIT", cash_movements=(
            CashMovement("cash-1", "event-1", Decimal("-0.19"), "EUR", CashStatus.ACTUAL,
                         movement_type=CashMovementType.TAX_DEBIT),), tax_events=(tax_event,))
        for plugin, handler in (("user.pbb-direkt", "kontoauszug"), ("fnz.finvesto", "kontoauszug"),
                                ("chase.kontoauszug", "kontoauszug")):
            with self.subTest(plugin=plugin):
                result = ParsedDocument("result-1", "doc-1", plugin, "test", handler, events=(event,))
                imported = PortmanParserAdapter._statement_cash_events(
                    result, keep_tax_lines=(plugin, handler) in V10_STATEMENT_TAX_LINE_HANDLERS)
                self.assertEqual(imported.events[0].kind, "CASH_BOOKING")
                self.assertEqual(imported.events[0].tax_events, (tax_event,))

    def _book_and_reimport(self, text, account_id, as_of, expected_balance, purpose):
        job, preview, review = self._import("auszug.pdf", text)
        (item,) = preview.items
        self.assertEqual((item.kind, item.movements[0].account_id), ("CASH_BOOKING", account_id))
        self.assertEqual(item.purpose, purpose)
        self.assertEqual({state.automatic_action for state in review.items}, {"create"})
        self.assertTrue(review.commit_ready)
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "erst"))
        self.assertEqual(len(report.created_event_ids), 1)
        self.assertEqual(self._balance(account_id, as_of), expected_balance)
        # Inhaltsgleicher Auszug mit anderen Dateibytes: nur verknüpfen, nicht doppelt buchen.
        job, preview, review = self._import("auszug-kopie.pdf", text + "\n ")
        self.assertEqual({state.automatic_action for state in review.items}, {"link"})
        again = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "kopie"))
        self.assertEqual(again.created_event_ids, ())
        self.assertEqual(self._balance(account_id, as_of), expected_balance)

    def test_pbb_statement_is_booked_once(self, _link):
        self._book_and_reimport(PBB, self.pbb.account_id, date(2025, 1, 2), Decimal("100.12"),
                                "Zinsabschluss 01.10.2024 - 31.12.2024")

    def test_pbb_festgeld_statement_with_full_iban_label_is_assigned_and_booked_once_4_77(self, _link):
        self._book_and_reimport(PBB_FESTGELD, self.festgeld.account_id, date(2023, 12, 31), Decimal("5000"),
                                "Anlage Festgeld zu 4.250 % vom 12.12.2023 bis 12.12.2033")

    def test_finvesto_statement_is_booked_once(self, _link):
        self._book_and_reimport(FLEX, self.flex.account_id, date(2023, 1, 2), Decimal("0"), "Überweisung")

    def test_chase_statement_is_booked_once_4_76(self, _link):
        self._book_and_reimport(CHASE, self.chase.account_id, date(2026, 3, 5), Decimal("250"),
                                "Von Erika Musterfrau – Einlage")

    def _commit(self, name, text):
        job, preview, review = self._import(name, text)
        self.assertTrue(review.commit_ready, review.items)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
        return job

    def test_chase_interest_keeps_net_booking_and_shows_deducted_taxes(self, _link):
        """V10-498: Steuerabzüge stehen an der Zinsbuchung; Nachauswertung ergänzt sie an älteren Importen genau einmal."""
        with patch("portman_parsers.plugins.chase._withheld_taxes", return_value=()):  # Import mit früherem Parser
            self._commit("maerz.pdf", CHASE)
            self._commit("april.pdf", CHASE_APRIL)
        gross = lambda: self.workflow.get_payments(date(2025, 12, 31), date(2026, 4, 30), "interest", "month", (), "EUR").total
        taxes = lambda: self.workflow.get_payments(date(2025, 12, 31), date(2026, 4, 30), "taxes", "month", (), "EUR").total
        self.assertEqual(gross(), RationalAmount.from_decimal("7.37"))
        for added in (3, 0):
            self.workflow.start_reparse()
            counts = dict(self.workflow.wait_reparse(30).counts)
            self.assertEqual(counts.get("Steuerbeträge ergänzt", 0), added)
            self.assertEqual(self._balance(self.chase.account_id, date(2026, 4, 30)), Decimal("257.37"))
            self.assertEqual((gross(), taxes()), (RationalAmount.from_decimal("10"), RationalAmount.from_decimal("2.63")))

    def test_chase_taxes_are_booked_with_a_new_import(self, _link):
        self._commit("maerz.pdf", CHASE)
        job = self._commit("april.pdf", CHASE_APRIL)
        (item,) = self.workflow.get_import_preview(job.import_id).items
        values = {(part.category, part.kind): part.amount.text for part in item.components if part.amount is not None}
        self.assertEqual(Decimal(values["tax_detail", "gross_income"]), Decimal("10"))
        self.assertEqual(Decimal(values["tax_detail", "actually_withheld_tax"]), Decimal("2.63"))
        self.assertEqual(Decimal(values["tax", "CAPITAL_GAINS_TAX"]), Decimal("2.50"))

    def test_consecutive_statements_match_and_a_missing_one_is_reported_until_it_is_imported(self, _link):
        """V10-499: Die Warnung erscheint vor und nach der Übernahme und verschwindet mit dem fehlenden Auszug."""
        client = create_app(self.workflow, profile="test-web").test_client()
        get = lambda url: unescape(client.get(url, base_url="http://127.0.0.1:8765").get_data(as_text=True))
        self._commit("maerz.pdf", CHASE)
        self.assertEqual(self.workflow.list_statement_gaps(), ())
        job, preview, _review = self._import("mai.pdf", CHASE_MAI)
        (gap,) = self.workflow.get_import_statement_gaps(job.import_id)
        self.assertEqual((gap.account_id, gap.day, gap.stated, gap.booked, gap.difference),
                         (self.chase.account_id, date(2026, 4, 30), "257.37", "250", "7.37"))
        self.assertIn("7,37 € zu wenig in Portman", get(f"/jobs/{job.job_id}"))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "mai"))
        (gap,) = self.workflow.list_statement_gaps()
        self.assertEqual((gap.difference, gap.last_match), ("7.37", None))
        for url in (f"/jobs/{job.job_id}", "/neu/import", "/neu/import/salden", "/neu/analyse?tab=ueberblick"):
            self.assertIn("Chase Tagesgeld: Auszug schließt nicht an den Kontostand an", get(url), url)
        self.assertIn("dringend", get("/neu/ueberblick/anzahl"))
        april, preview, _review = self._import("april.pdf", CHASE_APRIL)
        section, = preview.documents[0].account_sections
        self.assertEqual(section.chain_status, "matched", "Der Abschluss am Tag des Alten Saldos ist der Vorgänger")
        self.assertEqual(self.workflow.get_import_statement_gaps(april.import_id), ())
        self.workflow.commit_import(CommitImport(april.import_id, preview.revision, "april"))
        self.assertEqual(self.workflow.list_statement_gaps(), ())
        self.assertEqual(self.workflow.get_import_statement_gaps(job.import_id), ())
        self.assertEqual(get("/neu/import/salden").strip(), "")

    def test_statement_gap_ignores_inactive_accounts_and_later_matching_statements(self, _link):
        self._commit("maerz.pdf", CHASE)
        self._commit("mai.pdf", CHASE_MAI)
        with self.store.transaction() as connection:
            connection.execute("UPDATE accounts SET active=0 WHERE account_id=?", (self.chase.account_id,))
        self.assertEqual(self.workflow.list_statement_gaps(), ())
        with self.store.transaction() as connection:
            connection.execute("UPDATE accounts SET active=1 WHERE account_id=?", (self.chase.account_id,))
            (import_id, document_id), = connection.execute("SELECT import_id,document_id FROM report_section_balances ORDER BY opening_date DESC LIMIT 1")
            connection.execute("INSERT INTO report_section_balances(import_id,document_id,account_id,currency,opening_date,opening_balance_decimal) "
                               "VALUES(?,?,?,'EUR','2026-05-31','251')", (import_id, document_id, self.chase.account_id))
        self.assertEqual(self.workflow.list_statement_gaps(), (), "Der jüngste Auszug passt wieder")


if __name__ == "__main__":
    unittest.main()
