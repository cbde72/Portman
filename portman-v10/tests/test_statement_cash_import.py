"""3. Dezember 2026: pbb-direkt- und finvesto-Konto-flex-Auszüge werden wie Renault (4.66 c) als Geldbuchung übernommen.

Vorher lehnte die Übernahme typisierte Auszugszeilen (Zinsgutschrift, Überweisung) auch nach ausdrücklichem Annehmen ab.
"""
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_parsers.api import CashMovement, CashMovementType, CashStatus, FinancialEvent, ParsedDocument, TaxComponent, TaxEvent
from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ImportStart, OpeningBalanceInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter, V10_STATEMENT_TAX_LINE_HANDLERS
from portman_v10.infrastructure.sqlite_store import SQLiteStore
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


if __name__ == "__main__":
    unittest.main()
