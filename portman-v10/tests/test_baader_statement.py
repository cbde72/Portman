"""Parserauftrag 4.60: Baader-Perioden-Kontoauszug bucht das Verrechnungskonto; die Wertpapierabrechnung ergänzt die
Kaufbuchung als Zweitbeleg und bringt Stücke und Anschaffungstranche. Synthetische Belege, keine echten Daten."""
import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, AssignDocument, CommitImport, DocumentUpload, ExecuteRollback, ImportStart, InstrumentInput,
    OpeningBalanceInput, ReleaseDocumentAssignments, ResolveUnknownQuantities, RollbackSelection, SecurityDeliveryInput, UnknownQuantityEntry,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

STATEMENT = """Baader Bank AG Musterstraße 1 85716 Unterschleißheim
Konto-Nr.: 1234567005
IBAN: DE00 7003 3100 1234 5670 05
Perioden-Kontoauszug: EUR-Konto
Periodenauszugs-Nr. 026001
Erläuterungen
Buchungstag
Valuta
Gutschrift
100,00
Belastung
in EUR
in EUR
Kontostand in EUR am 31.05.2026
01.06.2026
01.06.2026
250,00
Gutschrift
Max Muster
Einlage
Vorgangs-Nr.: 900000001
02.06.2026
04.06.2026
Kauf
120,00
-
BASF SE NA O.N.
ISIN DE000BASF111
Vorgangs-Nr.: WWUM 00000012345
Kontostand in EUR am 30.06.2026
230,00
Seite 1/1
"""
STATEMENT_WITH_QUANTITY = STATEMENT.replace("ISIN DE000BASF111\n", "ISIN DE000BASF111\nSTK 0,608\n")
DAILY = STATEMENT_WITH_QUANTITY.replace("Perioden-Kontoauszug", "Tageskontoauszug")
TRADE = """Baader Bank AG
Depot-Nr.: 1234567001
Referenz-Nr.: 55555
Wertpapierabrechnung: Kauf
ISIN: DE000BASF111 WKN: BASF11
STK 2  BASF SE  EUR 60,00
Kurswert EUR 120,00
Zu Lasten Konto 1234567005 Valuta: 04.06.2026 EUR 120,00
Details zur Ausführung:
Handelsdatum Handelsuhrzeit
02.06.2026 10:00:00
Verwahrart: Girosammelverwahrung
"""


ZERO_SALE = (TRADE.replace("Wertpapierabrechnung: Kauf", "Wertpapierabrechnung: Verkauf")
             .replace("STK 2  BASF SE  EUR 60,00", "STK 0,001  BASF SE  EUR 50,00")
             .replace("Kurswert EUR 120,00", "Kurswert EUR 0,05\nMindermengenzuschlag Finanzen.net EUR 0,05")
             .replace("Zu Lasten Konto 1234567005 Valuta: 04.06.2026 EUR 120,00", "Zu Gunsten Konto 1234567005 Valuta: 04.06.2026 EUR 0,00"))
INCOME_STATEMENT = """Baader Bank AG Musterstraße 1 85716 Unterschleißheim
Konto-Nr.: 1234567005
IBAN: DE00 7003 3100 1234 5670 05
Perioden-Kontoauszug: EUR-Konto
Periodenauszugs-Nr. 026002
Erläuterungen
Buchungstag
Valuta
Gutschrift
100,00
Belastung
in EUR
in EUR
Kontostand in EUR am 31.05.2026
18.05.2026 Coupons/Dividende 15.05.2026 1,70
MUS INC.
ISIN US0378331005
STK 10
Vorgangs-Nr.: WWEK 00000001
26.05.2026 Storno Coupons/Dividende 15.05.2026 1,70 - MUSTER INC.
ISIN
STK 10
Vorgangs-Nr.: WWEK 00000002
Kontostand in EUR am 30.06.2026
100,00
Seite 1/1
""".replace("31.05.2026", "30.04.2026")


def baader_income(storno=False):
    return ("Baader Bank\nDepot-Nr.: 1234567001\nDividendenabrechnung" + (" STORNO" if storno else "") + "\n"
            "Referenz-Nr.: " + ("555112" if storno else "555111") + "\nNominale ISIN: US0378331005 WKN: 865985 Ausschüttung\n"
            "STK 10,000 Muster Inc.\nQuellensteuer EUR 0,30\nZahltag: 15.05.2026\n"
            "Zu Gunsten Konto 1234567005 Valuta: 15.05.2026 EUR 1,70\n")


SPLIT_NOTICE = """Baader Bank AG
Depot-Nr.: 1234567001
Referenz-Nr.: 580000001
Buchungsanzeige
Split
Ausbuchung aus Depot 1234567001 per 10.06.2026
Nominale ISIN: DE000BASF111 WKN: BASF11
STK 1,75 BASF SE
Einbuchung in Depot 1234567001 per 10.06.2026
Nominale ISIN: DE000BASF111 WKN: BASF11
STK 17,50 BASF SE
Verhältnis: 1 : 10
"""
BONUS_NOTICE = """Baader Bank AG
Depot-Nr.: 1234567001
Referenz-Nr.: 790000001
Buchungsanzeige
KapitalveränderungBonusaktien
Ex-Tag: 10.06.2026
Nominale ISIN: WKN:A0M4W9
STK 7 Muster Co. Ltd.
EinbuchunginDepot1234567001per10.06.2026
Nominale ISIN: WKN:A0M4W9
STK 8,40 Muster Co. Ltd.
Verhältnis: 10:12
"""


def assert_statement_reimport_links(test, text, targets):
    """P7: Wiederimport desselben Perioden-Kontoauszugs (andere Bytes) – jede Buchungszeile wird automatisch als weiterer
    Beleg verknüpft, auch wenn sie inzwischen Kauf ist; nach Übernahme keine neue Buchung, Position oder Tranche."""
    counts = [test._query(f"SELECT count(*) FROM {table}") for table in ("events", "positions", "acquisition_lots")]
    job, preview, review = test._import("baader-periode-kopie.pdf", text + "\n ")
    actions = [(state.automatic_action, state.blocker_code) for state in review.items
               if any(item.candidate_id == state.candidate_id and item.movements for item in preview.items)]
    test.assertTrue(actions)
    test.assertTrue(all(action == "link" for action, _code in actions), actions)
    test.assertTrue(review.commit_ready)
    test.workflow.commit_import(CommitImport(job.import_id, preview.revision, "kopie"))
    test.assertEqual([test._query(f"SELECT count(*) FROM {table}") for table in ("events", "positions", "acquisition_lots")],
                     counts)
    for event_id in targets:
        test.assertEqual(test._query("SELECT kind FROM events WHERE event_id=?", event_id), [("BUY",)])
        test.assertEqual(test._query("SELECT count(*) FROM event_documents ed JOIN import_job_documents jd "
                                     "ON jd.document_id=ed.document_id WHERE ed.event_id=? "
                                     "AND jd.handler_id='periodenkontoauszug'", event_id), [(2,)])


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class BaaderStatementTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput(
            "Baader Verrechnungskonto", "cash", "settlement", "Baader Bank", currency="EUR",
            identifiers=(AccountIdentifier("account_number", "baader bank", "1234567005"),)), None)
        self.depot = self.store.save_account(AccountInput(
            "Baader Depot", "position", "depot", "Baader Bank", reference_account_id=self.cash.account_id,
            identifiers=(AccountIdentifier("depot_number", "baader bank", "1234567001"),)), None)
        self.instrument = self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None)
        self.store.record_opening(OpeningBalanceInput("baader-opening", self.cash.account_id, date(2026, 5, 31), "EUR", ExactValue("100")))
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self, name, text):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        return job, self.workflow.get_import_preview(job.import_id), self.workflow.get_import_review_state(job.import_id)

    def _query(self, sql, *args):
        connection = self.store.connect()
        try:
            return [tuple(row) for row in connection.execute(sql, args)]
        finally:
            connection.close()

    def test_period_statement_books_rows_and_trade_note_completes_purchase_with_lot(self, _link):
        job, preview, review = self._import("baader-periode.pdf", STATEMENT)
        rows = [item for item in preview.items if item.kind == "CASH_BOOKING"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(item.movements[0].account_id == self.cash.account_id for item in rows))
        self.assertTrue(review.commit_ready, [(s.blocker_code, s.blocker_message) for s in review.items])
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-periode"))
        # Endsaldo laut Auszug: 100 + 250 - 120 = 230.
        line = next(line for line in self.workflow.get_overview(date(2026, 6, 30), (self.cash.account_id,)).lines if line.instrument_id is None)
        self.assertEqual(line.value.text, "230")
        job, preview, review = self._import("baader-kauf.pdf", TRADE)
        state = review.items[0]
        self.assertEqual(state.automatic_action, "link", (state.blocker_code, state.blocker_message))
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-kauf"))
        self.assertEqual((report.created_event_ids, len(report.linked_event_ids)), ((), 1))
        self.assertEqual(self._query("SELECT kind FROM events WHERE event_id=?", report.linked_event_ids[0]), [("BUY",)])
        self.assertEqual(self._query("SELECT original_quantity_decimal,original_cost_decimal,fee_decimal FROM acquisition_lots "
                                     "WHERE account_id=?", self.depot.account_id), [("2", "120", "0")])

    def test_period_statement_quantity_and_settlement_are_one_purchase_in_either_order(self, _link):
        trade = TRADE.replace("STK 2  BASF SE  EUR 60,00", "STK 0,608  BASF SE  EUR 197,3684")
        for reverse in (False, True):
            with self.subTest(settlement_first=reverse):
                documents = [("statement.pdf", STATEMENT_WITH_QUANTITY), ("trade.pdf", trade)]
                if reverse:
                    documents.reverse()
                import_ids = []
                for index, (name, body) in enumerate(documents):
                    job, preview, review = self._import(name, body + ("\n\n" if reverse else ""))
                    self.assertTrue(review.commit_ready, review.items)
                    self.workflow.commit_import(CommitImport(job.import_id, preview.revision, f"baader-stock-{reverse}-{index}"))
                    import_ids.append(job.import_id)
                    if index == 0 and not reverse:
                        self.assertEqual(self._lots(), [("0.608", None, None, None, None)])
                self.assertEqual(self._query(
                    "SELECT p.quantity_decimal FROM positions p JOIN events e USING(event_id) "
                    "WHERE e.kind='BUY' AND p.instrument_id IS NOT NULL"), [("0.608",)])
                self.assertEqual(self._lots(), [("0.608", "120", "EUR", "0", "EUR")])
                self.assertEqual(self._query(
                    "SELECT count(*) FROM event_documents d JOIN events e USING(event_id) WHERE e.kind='BUY'"), [(2,)])
                trade_id, statement_id = import_ids if reverse else import_ids[::-1]
                for index, import_id in enumerate((trade_id, statement_id)):
                    rollback = self.workflow.preview_rollback(RollbackSelection((import_id,)))
                    self.workflow.execute_rollback(ExecuteRollback(
                        rollback.plan_id, rollback.revision, f"baader-stock-rollback-{reverse}-{index}"))
                    self.assertEqual(self._lots(), [("0.608", None, None, None, None)] if index == 0 else [])

    def test_statement_purchase_reparse_backfills_legacy_cash_booking_once(self, _link):
        with patch("portman_v10.infrastructure.statement_crypto.SECURITY_QUANTITY_REFERENCE", "legacy"):
            job, preview, _review = self._import("statement.pdf", STATEMENT_WITH_QUANTITY)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-stock-legacy"))
        self.assertEqual(self._lots(), [])
        for _attempt in range(2):
            self.workflow.start_reparse()
            self.workflow.wait_reparse(None)
            self.assertEqual(self._lots(), [("0.608", None, None, None, None)])

    def test_statement_purchase_creates_missing_instrument_from_printed_isin(self, _link):
        body = STATEMENT_WITH_QUANTITY.replace("DE000BASF111", "US0378331005").replace("BASF SE NA O.N.", "Muster Inc.")
        job, preview, review = self._import("statement.pdf", body)
        self.assertTrue(review.commit_ready, review.items)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-stock-new"))
        self.assertEqual(self._query(
            "SELECT i.name,p.quantity_decimal FROM positions p JOIN instruments i USING(instrument_id) "
            "JOIN instrument_identifiers ident USING(instrument_id) WHERE ident.value='US0378331005'"),
            [("Muster Inc.", "0.608")])

    def test_statement_purchase_with_conflicting_settlement_quantity_keeps_one_position(self, _link):
        job, preview, _review = self._import("statement.pdf", STATEMENT_WITH_QUANTITY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-stock-conflict-statement"))
        job, preview, review = self._import("trade.pdf", TRADE)
        self.assertNotEqual(review.items[0].automatic_action, "link")
        if review.commit_ready:
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-stock-conflict-trade"))
        self.assertEqual(self._lots(), [("0.608", None, None, None, None)])

    def test_daily_statement_is_information_without_bookings(self, _link):
        job, preview, _review = self._import("baader-tag.pdf", DAILY)
        self.assertEqual(preview.documents[0].handler_id, "tageskontoauszug")
        self.assertEqual(preview.documents[0].status, "information")
        self.assertIsNone(preview.documents[0].error_code)
        item, = preview.items
        self.assertEqual(item.kind, "information_document")
        self.assertFalse(item.movements)
        self.assertIn("booking", {evidence.field for evidence in item.source_evidence})
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-tag"))
        self.assertEqual(report.created_event_ids, ())
        self.assertEqual(self._query("SELECT count(*) FROM events WHERE kind='CASH_BOOKING'"), [(0,)])

        period, preview, _review = self._import("baader-periode.pdf", STATEMENT)
        self.workflow.commit_import(CommitImport(period.import_id, preview.revision, "baader-periode"))
        self.assertEqual(self._query("SELECT count(*) FROM events WHERE kind='CASH_BOOKING'"), [(2,)])

    def test_ex_ante_cost_information_does_not_book_forecast_costs(self, _link):
        events_before = self._query("SELECT event_id FROM events ORDER BY event_id")
        job, preview, _review = self._import(
            "kosteninformation.pdf",
            "EX-ANTE KOSTENINFORMATION12.05.2024 | 11:34\nBaader Bank AG\n"
            "Kostenaufstellung vor Ordererteilung\nGesamtkosten 8,25 EUR",
        )
        document, = preview.documents
        self.assertEqual((document.status, document.handler_id, document.error_code), ("information", "ex_ante_kosteninformation", None))
        item, = preview.items
        self.assertEqual(item.kind, "information_document")
        self.assertFalse(item.movements)
        self.assertFalse(item.components)
        self.assertIn("document_date", {evidence.field for evidence in item.source_evidence})
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-ex-ante"))
        self.assertEqual(report.created_event_ids, ())
        self.assertEqual(self._query("SELECT event_id FROM events ORDER BY event_id"), events_before)


    def _holding(self, day, instrument):
        items = [item for item in self.workflow.get_depot_holdings(day, (self.depot.account_id,)).items
                 if item.instrument_id == instrument.instrument_id]
        return SQLiteStore._rational_decimal_text(items[0].current_quantity) if items and items[0].current_quantity is not None else None

    def test_split_and_wkn_only_bonus_shares_are_booked_over_known_holding_4_61(self, _link):
        """Parserauftrag 4.61: Baader-Buchungsanzeigen; die Bonusaktien-Anzeige nennt nur die WKN."""
        bonus = self.store.save_instrument(InstrumentInput("Muster Co. Ltd.", "stock", isin="CNE000000001", wkn="A0M4W9"), None)
        for opening_id, instrument, quantity in (("split-bestand", self.instrument, "1.75"), ("bonus-bestand", bonus, "7")):
            self.store.record_opening(OpeningBalanceInput(opening_id, self.depot.account_id, date(2026, 5, 31),
                                                          instrument_id=instrument.instrument_id, quantity=ExactValue(quantity)))
        # Zwei Einbuchungen am selben Tag (BYD: 10:12 und 10:8) beziehen sich beide auf den Bestand vor dem Tag.
        bonus_two = BONUS_NOTICE.replace("790000001", "790000002").replace("8,40", "5,60").replace("10:12", "10:8")
        for name, text in (("split.pdf", SPLIT_NOTICE), ("bonus.pdf", BONUS_NOTICE), ("bonus-2.pdf", bonus_two)):
            job, preview, _review = self._import(name, text)
            self.assertEqual([item.review_status for item in preview.items], ["information"])
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
        self.assertEqual(self._holding(date(2026, 6, 9), self.instrument), "1.75")
        self.assertEqual(self._holding(date(2026, 6, 10), self.instrument), "17.5")
        self.assertEqual(self._holding(date(2026, 6, 10), bonus), "21")
        self.assertEqual(self._query("SELECT count(*) FROM document_corporate_actions WHERE event_id IS NULL"), [(0,)])


    def test_dividend_links_to_statement_row_and_storno_links_original_and_debit_4_61(self, _link):
        """Nutzerentscheidung 24. November 2026: Baader-Dividende und -Storno an die Buchungen des Periodenauszugs."""
        self.store.save_instrument(InstrumentInput("Muster Inc.", "stock", isin="US0378331005"), None)
        job, preview, review = self._import("baader-periode-ertrag.pdf", INCOME_STATEMENT)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "periode-ertrag"))
        job, preview, review = self._import("baader-dividende.pdf", baader_income())
        self.assertEqual(review.items[0].automatic_action, "link", (review.items[0].blocker_code, review.items[0].blocker_message))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "dividende"))
        self.assertEqual(self._query("SELECT kind,booking_date FROM events WHERE kind='DIVIDEND'"), [("DIVIDEND", "2026-05-18")])
        job, preview, review = self._import("baader-storno.pdf", baader_income(storno=True))
        item = preview.items[0]
        targets = self.store.dividend_reversal_targets(item)
        self.assertEqual(len(targets), 1)
        self.assertEqual(review.items[0].blocker_code, "REVERSAL_LINK_REQUIRED")
        from portman_v10.application.contracts import ConflictDecision
        preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(
            item.candidate_id, "link", target_id=targets[0].original_event_id, candidate_revision=item.revision,
            related_event_id=targets[0].cash_event_id), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "storno"))
        self.assertEqual(self._query("SELECT count(*) FROM dividend_reversal_links"), [(1,)])
        line = next(line for line in self.workflow.get_overview(date(2026, 6, 30), (self.cash.account_id,)).lines if line.instrument_id is None)
        self.assertEqual(line.value.text, "100")


    def test_storno_row_with_reference_of_booked_dividend_is_booked_as_counter_entry(self, _link):
        """Nutzerbefund 17.12.2026: Baader führt „Storno Coupons/Dividende“ unter der Vorgangs-Nr. der Originalgutschrift.
        Gegenbetrag auf demselben Konto an einem anderen Tag ist kein Referenzwiderspruch; gleiches Vorzeichen bleibt einer."""
        self.store.save_instrument(InstrumentInput("Muster Inc.", "stock", isin="US0378331005"), None)
        may = INCOME_STATEMENT.split("26.05.2026 Storno")[0] + "Kontostand in EUR am 31.05.2026\n101,70\nSeite 1/1\n"
        june_rows = ("Kontostand in EUR am 31.05.2026\n101,70\n"
                     "{row}\nMUS INC.\nISIN US0378331005\nSTK 10\nVorgangs-Nr.: WWEK 00000001\n"
                     "Kontostand in EUR am 30.06.2026\n{closing}\nSeite 1/1\n")
        head = INCOME_STATEMENT.split("Kontostand in EUR am 30.04.2026")[0].replace("026002", "026003").replace("Gutschrift\n100,00", "Gutschrift\n101,70")
        storno = head + june_rows.format(row="10.06.2026 Storno Coupons/Dividende 15.05.2026 1,70 -", closing="100,00")
        same_sign = head + june_rows.format(row="10.06.2026 Coupons/Dividende 15.05.2026 1,70", closing="103,40")
        for name, text in (("periode-mai.pdf", may), ("dividende.pdf", baader_income())):
            job, preview, _review = self._import(name, text)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
        self.assertEqual(self._query("SELECT kind,bank_reference FROM events WHERE kind<>'opening_balance'"), [("DIVIDEND", "1")])

        _job, _preview, review = self._import("periode-juni-gleiches-vorzeichen.pdf", same_sign)
        self.assertEqual([state.blocker_code for state in review.items if state.blocker_code], ["SOURCE_CONFLICT"])

        job, preview, review = self._import("periode-juni.pdf", storno)
        self.assertTrue(review.commit_ready, [(s.blocker_code, s.blocker_message) for s in review.items])
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "periode-juni"))
        self.assertEqual(self._query("SELECT kind,booking_date,reference_context IS NULL FROM events WHERE bank_reference='1' "
                                     "ORDER BY booking_date"), [("DIVIDEND", "2026-05-18", 0), ("CASH_BOOKING", "2026-06-10", 1)])
        line = next(line for line in self.workflow.get_overview(date(2026, 6, 30), (self.cash.account_id,)).lines if line.instrument_id is None)
        # Eröffnungsbestand 100 am 31.05. enthält die Dividende vom 18.05.; danach nur das Storno.
        self.assertEqual(line.value.text, "98.3")

    def test_dividend_without_isin_in_statement_links_by_order_reference(self, _link):
        """Baader-Ersatzabrechnung (12.12.2026): Die Auszugszeile nennt keine ISIN, aber die Vorgangs-Nr. des Belegs –
        sie belegt den Vorgang (Betrag und Konto weiter Pflicht); ohne Vorgangs-Nr. im Beleg keine Zuordnung."""
        self.store.save_instrument(InstrumentInput("Muster Inc.", "stock", isin="US0378331005"), None)
        statement = (INCOME_STATEMENT.split("18.05.2026 Coupons/Dividende")[0]
                     + "01.07.2026 Coupons/Dividende 15.05.2026 1,70\nMUS INC.\nISIN\nSTK 10\n53690318\nVorgangs-Nr.: WWEK 00000003\n"
                     + "Kontostand in EUR am 30.06.2026\n101,70\nSeite 1/1\n")
        job, preview, review = self._import("baader-periode-ersatz.pdf", statement)
        self.assertEqual([item.automatic_action for item in review.items], ["create"])
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "periode-ersatz"))
        _job, _preview, review = self._import("baader-ersatz-ohne-nr.pdf", baader_income())
        self.assertNotEqual(review.items[0].automatic_action, "link", "ohne Vorgangs-Nr. kein Textbeweis")
        with_order = baader_income().replace("Referenz-Nr.: 555111", "Vorgangs-Nr.: 53690318\nReferenz-Nr.: 555113")
        job, preview, review = self._import("baader-ersatz.pdf", with_order)
        self.assertEqual(review.items[0].automatic_action, "link", (review.items[0].blocker_code, review.items[0].blocker_message))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ersatz"))
        self.assertEqual(self._query("SELECT e.kind,count(d.document_id) FROM events e JOIN event_documents d USING(event_id) GROUP BY e.event_id"),
                         [("DIVIDEND", 2)], "eine Buchung mit Auszug und Ersatzabrechnung, keine zweite Gutschrift")

    def test_dividend_gross_in_eur_reaches_income_overview_and_reparse_fills_it_4_82(self, _link):
        """Parserauftrag 4.82: „Bruttobetrag EUR“ der Dividendenabrechnung ist der Bruttoertrag; ein älterer Stand ohne
        Bruttobetrag erhält ihn per Nachauswertung."""
        self.store.save_instrument(InstrumentInput("Muster Inc.", "stock", isin="US0378331005"), None)
        job, preview, _review = self._import("baader-periode-ertrag.pdf", INCOME_STATEMENT)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "periode-ertrag"))
        text = baader_income().replace("Zahltag:", "Bruttobetrag EUR 2,00\nZahltag:")
        job, preview, review = self._import("baader-dividende.pdf", text)
        self.assertEqual(review.items[0].automatic_action, "link", (review.items[0].blocker_code, review.items[0].blocker_message))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "dividende"))

        def gross():
            line, = [line for line in self.workflow.get_income_overview(date(2026, 12, 31)).instruments if line.year == 2026]
            return (line.gross.amount.text if line.gross.amount else None, line.gross.completeness)

        self.assertEqual(gross(), ("2", "complete"))
        connection = self.store.connect()
        try:
            connection.execute("UPDATE event_components SET amount_decimal=NULL WHERE component_type='other' AND component_subtype='gross_income'")
            connection.execute("UPDATE app_state SET data_revision=data_revision+1")
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(gross(), (None, "unknown"))
        run = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertGreaterEqual(dict(run.counts).get("Steuerdetails ergänzt", 0), 1, run.counts)
        self.assertEqual(gross(), ("2", "complete"))

    def test_storno_debit_needs_original_value_date_behind_coupons_dividende_n1(self, _link):
        """Prüfbefund N1: Ohne ISIN im Auszugstext belegt nur die Valuta hinter „Storno Coupons/Dividende“ den Bezug;
        dasselbe Datum an anderer Stelle der Zeile genügt nicht."""
        self.store.save_instrument(InstrumentInput("Muster Inc.", "stock", isin="US0378331005"), None)
        other_valuta = INCOME_STATEMENT.replace("26.05.2026 Storno Coupons/Dividende 15.05.2026 1,70 - MUSTER INC.",
                                                "26.05.2026 Storno Coupons/Dividende 14.05.2026 1,70 - MUSTER INC. EX 15.05.2026")
        for name, text in (("periode-ertrag.pdf", other_valuta), ("dividende.pdf", baader_income())):
            job, preview, _review = self._import(name, text)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
        job, preview, _review = self._import("storno.pdf", baader_income(storno=True))
        self.assertEqual(self.store.dividend_reversal_targets(preview.items[0]), ())

    def test_wkn_lookup_ignores_case_and_non_standard_identifiers_n4(self, _link):
        """Prüfbefund N4: WKN-Suche wie die ISIN-Suche – nur Standardkennung, ohne Groß-/Kleinschreibung."""
        from portman_v10.infrastructure.document_actions import _instrument_by_isin_or_wkn
        bonus = self.store.save_instrument(InstrumentInput("Muster Co. Ltd.", "stock", isin="CNE000000001", wkn="A0M4W9"), None)
        connection = self.store.connect()
        try:
            connection.execute(
                "INSERT INTO instrument_identifiers(identifier_id,instrument_id,provider,identifier_type,context,value) "
                "VALUES('fremd-wkn',?,'instrument','wkn','boerse','A0M4W9')", (self.instrument.instrument_id,))
            self.assertEqual(_instrument_by_isin_or_wkn(connection, "a0m4w9"), (bonus.instrument_id, None))
        finally:
            connection.close()

    def test_purchase_without_unique_debit_gets_lot_with_unknown_cost_n5(self, _link):
        """Prüfbefund N5: Ohne eindeutige Belastung entsteht die Tranche mit unbekanntem Einstand statt gar keiner."""
        from types import SimpleNamespace
        self.store.record_opening(OpeningBalanceInput("kaufbestand", self.depot.account_id, date(2026, 6, 2),
                                                      instrument_id=self.instrument.instrument_id, quantity=ExactValue("2")))
        position_id, = self._query("SELECT position_id FROM positions WHERE account_id=? AND instrument_id=?",
                                   self.depot.account_id, self.instrument.instrument_id)[0]
        quantity = SimpleNamespace(instrument_id=self.instrument.instrument_id, account_id=self.depot.account_id,
                                   amount=ExactValue("2"), date=date(2026, 6, 2))
        with self.store.transaction() as connection:
            self.store._insert_purchase_lot(connection, SimpleNamespace(components=()), quantity, position_id, None, None)
        self.assertEqual(self._query("SELECT original_quantity_decimal,acquired_on,original_cost_decimal,fee_decimal "
                                     "FROM acquisition_lots WHERE origin_position_id=?", position_id),
                         [("2", "2026-06-02", None, None)])

    def test_zero_total_sale_books_only_the_quantity_4_61(self, _link):
        """Nutzerentscheidung 24. November 2026: Verkauf 0,001 Stück, Kurswert = Mindermengenzuschlag, Total 0,00 EUR."""
        self.store.record_opening(OpeningBalanceInput("bestand", self.depot.account_id, date(2026, 5, 31),
                                                      instrument_id=self.instrument.instrument_id, quantity=ExactValue("1")))
        text = (TRADE.replace("Wertpapierabrechnung: Kauf", "Wertpapierabrechnung: Verkauf").replace("STK 2  BASF SE  EUR 60,00", "STK 0,001  BASF SE  EUR 50,00")
                .replace("Kurswert EUR 120,00", "Kurswert EUR 0,05\nMindermengenzuschlag Finanzen.net EUR 0,05")
                .replace("Zu Lasten Konto 1234567005 Valuta: 04.06.2026 EUR 120,00", "Zu Gunsten Konto 1234567005 Valuta: 04.06.2026 EUR 0,00"))
        job, preview, review = self._import("baader-nullverkauf.pdf", text)
        item = preview.items[0]
        self.assertEqual([(m.movement_type, m.amount.text) for m in item.movements], [("quantity", "-0.001")])
        # Zweitbelegart: keine Automatik, aber ausdrücklich annehmbar (kein Ablegen als offener Beleg).
        self.assertEqual((item.review_status, review.items[0].allowed_actions), ("complete_candidate", ("ignore", "accept")))
        from portman_v10.application.contracts import ConflictDecision
        preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision),
                                                    preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "nullverkauf"))
        self.assertEqual(self._holding(date(2026, 6, 4), self.instrument), "0.999")
        self.assertEqual(self._query("SELECT count(*) FROM positions p JOIN events e USING(event_id) WHERE e.kind='SELL' AND p.currency IS NOT NULL"), [(0,)])
        # Prüfbefund 3: gedruckter Betrag 0 ist gespeichert; Kapital/Rendite kennt den Verkauf als belegt 0, nicht unbekannt.
        self.assertEqual(self._query("SELECT c.amount_decimal,c.currency FROM event_components c JOIN events e USING(event_id) "
                                     "WHERE e.kind='SELL' AND c.component_subtype='settlement_amount'"), [("0", "EUR")])
        from portman_v10.infrastructure.performance_bridge import build_performance_bridge
        bridge = build_performance_bridge(self.store, date(2026, 1, 1), date(2026, 12, 31), (self.depot.account_id,))
        sale_id, = self._query("SELECT event_id FROM events WHERE kind='SELL'")[0]
        self.assertNotIn(sale_id, {event for note in bridge.notes if note.code == "amount_unknown" for event in note.event_ids})


    def test_zero_total_sale_imported_twice_is_a_duplicate_and_flag_is_required_4_61(self, _link):
        """Prüfbefunde H2/M1 (25. November 2026): zweite Kopie mit anderen Bytes bucht nicht doppelt; ohne belegtes
        Total 0,00 bleibt eine Baader-Abrechnung ohne Geld nur als Zweitbeleg zulässig."""
        from portman_v10.application.contracts import ConflictDecision
        from portman_v10.infrastructure.sqlite_store import _is_zero_total_trade
        self.store.record_opening(OpeningBalanceInput("bestand", self.depot.account_id, date(2026, 5, 31),
                                                      instrument_id=self.instrument.instrument_id, quantity=ExactValue("1")))
        job, preview, _review = self._import("nullverkauf-a.pdf", ZERO_SALE)
        item = preview.items[0]
        self.assertTrue(_is_zero_total_trade(item))
        preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision),
                                                    preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "a"))
        job, preview, review = self._import("nullverkauf-b.pdf", ZERO_SALE + "Seite 1/1\n")
        self.assertNotIn("accept", review.items[0].allowed_actions, [c.message for c in preview.items[0].conflicts])
        self.assertEqual(self._holding(date(2026, 6, 4), self.instrument), "0.999")
        unflagged = replace(item, references=tuple(value for value in item.references if value[0] != "zero_total_trade"))
        self.assertFalse(_is_zero_total_trade(unflagged))


    def test_same_day_bonus_stays_open_when_holding_also_changed_by_a_trade_4_61(self, _link):
        """Prüfbefund M2 (25. November 2026): Kauf am Stichtag würde mitskaliert – Einbuchung bleibt offen."""
        basf = self.store.get_instrument(self.instrument.instrument_id)
        self.store.save_instrument(InstrumentInput(basf.name, basf.asset_type, basf.isin, "BASF11", basf.instrument_id), basf.revision)
        self.store.record_opening(OpeningBalanceInput("vortag", self.depot.account_id, date(2026, 5, 31),
                                                      instrument_id=self.instrument.instrument_id, quantity=ExactValue("7")))
        statement = STATEMENT.replace("02.06.2026\n04.06.2026\nKauf", "10.06.2026\n12.06.2026\nKauf")
        trade = TRADE.replace("Valuta: 04.06.2026", "Valuta: 12.06.2026").replace("02.06.2026 10:00:00", "10.06.2026 10:00:00")
        bonus = BONUS_NOTICE.replace("WKN:A0M4W9", "WKN:BASF11").replace("STK 7 ", "STK 7 ")
        for name, text in (("periode.pdf", statement), ("kauf.pdf", trade), ("bonus.pdf", bonus)):
            job, preview, _review = self._import(name, text)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
        self.assertEqual(self._holding(date(2026, 6, 10), self.instrument), "9")
        notes = self._query("SELECT status_note FROM document_corporate_actions WHERE event_id IS NULL")
        self.assertEqual(len(notes), 1)
        self.assertIn("nicht nur durch Kapitalmaßnahmen", notes[0][0])

    def test_trade_before_statement_is_parked_and_assigned_with_lot_when_statement_arrives_4_61(self, _link):
        """Prüfbefund M3 (25. November 2026): Abrechnung vor dem Periodenauszug ist keine Sackgasse."""
        job, preview, review = self._import("baader-kauf-zuerst.pdf", TRADE)
        self.assertEqual(review.items[0].automatic_action, "park", (review.items[0].blocker_code, review.items[0].allowed_actions))
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "kauf-zuerst"))
        self.assertEqual(len(report.parked_assignment_ids), 1)
        job, preview, _review = self._import("baader-periode.pdf", STATEMENT)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "periode"))
        self.assertEqual(self._query("SELECT status FROM document_assignments"), [("assigned",)])
        self.assertEqual(self._query("SELECT original_quantity_decimal,original_cost_decimal FROM acquisition_lots WHERE account_id=?",
                                     self.depot.account_id), [("2", "120")])

    def _statement_then_manual_quantity(self):
        job, preview, _review = self._import("baader-periode.pdf", STATEMENT)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "periode-ohne-stueck"))
        open_items = self.store.list_unknown_quantity_purchases(self.depot.account_id)
        purchase, = open_items.items
        self.store.resolve_unknown_quantities(ResolveUnknownQuantities(
            (UnknownQuantityEntry(purchase.event_id, ExactValue("2")),), open_items.data_revision))
        return purchase.event_id

    def _park_and_assign(self, event_id):
        """Wie im Profil: Die Buchung hat schon Stücke, die Abrechnung wird abgelegt und von Hand zugeordnet."""
        job, preview, review = self._import("baader-kauf.pdf", TRADE)
        self.assertEqual(review.items[0].automatic_action, "park")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "kauf-danach"))
        assignment, = self.workflow.list_document_assignments("open").items
        self.assertEqual([value.event_id for value in assignment.suggestions], [event_id])
        self.workflow.assign_document(AssignDocument(assignment.assignment_id, event_id, assignment.revision))
        return job

    def _lots(self):
        return self._query("SELECT original_quantity_decimal,original_cost_decimal,cost_currency,fee_decimal,fee_currency "
                           "FROM acquisition_lots WHERE account_id=?", self.depot.account_id)

    def test_trade_note_completes_cost_of_manually_resolved_purchase_and_rollback_restores_unknown(self, _link):
        """Befund 3. Dezember 2026: Stückzahl von Hand nachgetragen, Abrechnung danach zugeordnet – die Tranche erhält
        Einstand und Gebühr aus der Abrechnung; die Rücknahme der Abrechnung stellt „unbekannt“ wieder her."""
        event_id = self._statement_then_manual_quantity()
        self.assertEqual(self._lots(), [("2", None, None, None, None)])
        job = self._park_and_assign(event_id)
        self.assertEqual(self._lots(), [("2", "120", "EUR", "0", "EUR")])
        self.assertEqual(self._query("SELECT count(*) FROM positions WHERE event_id=? AND instrument_id IS NOT NULL", event_id), [(1,)])
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "kauf-danach-zurueck"))
        self.assertEqual(self._lots(), [("2", None, None, None, None)])
        self.assertEqual(self._query("SELECT quantity_decimal FROM positions WHERE event_id=? AND instrument_id IS NOT NULL", event_id),
                         [("2",)])

    def test_trade_note_leaves_cost_unknown_when_lot_was_already_transferred_t1(self, _link):
        """Prüfbefund 4.69 T1: Ein Teil der Tranche wurde vorher in ein anderes Depot übertragen; die abgeleitete Tranche
        trägt „unbekannt“. Die Abrechnung ergänzt dann auch die Ursprungstranche nicht, statt nur sie zu ändern."""
        event_id = self._statement_then_manual_quantity()
        other = self.store.save_account(AccountInput("Zweitdepot", "position", "depot", "Baader Bank"), None)
        # Belegter Ausgangsbestand (1 Stück, ohne Anschaffungsdatum), damit der Übertrag den Bestand kennt; er ist älter als
        # der Kauf und geht zuerst über, vom Kauf folgt ein Stück (V10-437).
        self.store.record_opening(OpeningBalanceInput("depot-bestand", self.depot.account_id, date(2026, 5, 31),
                                                      instrument_id=self.instrument.instrument_id, quantity=ExactValue("1")))
        with self.store.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "uebertrag-1", "transfer", self.depot.account_id, self.instrument.instrument_id, ExactValue("2"),
            date(2026, 6, 20), revision, destination_account_id=other.account_id))
        lots = ("SELECT lot_id,account_id,original_quantity_decimal,original_cost_decimal,cost_currency,fee_decimal,"
                "original_cost_rational FROM acquisition_lots ORDER BY lot_id")
        before = self._query(lots)
        self.assertEqual(self._query("SELECT count(*) FROM acquisition_lots WHERE account_id=?", other.account_id), [(2,)])
        self.assertTrue(self._query("SELECT 1 FROM lot_quantity_consumptions q JOIN acquisition_lots l ON l.lot_id=q.lot_id "
                                    "WHERE l.origin_position_id IN (SELECT position_id FROM positions WHERE event_id=?)", event_id))
        job = self._park_and_assign(event_id)
        self.assertEqual(self._query(lots), before)
        # Der Beleg ist trotzdem zugeordnet; die Rücknahme ändert an den Tranchen nichts.
        self.assertTrue(self._query("SELECT 1 FROM event_documents WHERE event_id=?", event_id))
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "kauf-danach-zurueck"))
        self.assertEqual(self._query(lots), before)

    def _set_lot(self, assignments):
        connection = self.store.connect()
        try:
            with connection:
                connection.execute(f"UPDATE acquisition_lots SET {assignments} WHERE account_id=?", (self.depot.account_id,))
        finally:
            connection.close()

    def _rollback(self, job):
        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, f"zurueck-{job.import_id}"))
        return rollback

    def test_trade_note_does_not_overwrite_a_known_cost_of_the_existing_lot(self, _link):
        """Bekannter Einstand bleibt; Prüfbefund 4.69 T3: die noch unbekannte Gebühr wird ergänzt und mit der
        Rücknahme wieder unbekannt."""
        event_id = self._statement_then_manual_quantity()
        self._set_lot("original_cost_decimal='118',cost_currency='EUR'")
        job = self._park_and_assign(event_id)
        self.assertEqual(self._lots(), [("2", "118", "EUR", "0", "EUR")])
        self._rollback(job)
        self.assertEqual(self._lots(), [("2", "118", "EUR", None, None)])

    def test_trade_note_completes_missing_cost_when_only_the_fee_is_known_t3(self, _link):
        """Prüfbefund 4.69 T3: Ist nur die Gebühr bekannt, ergänzt ein vollständiger Beleg den Einstand; die bekannte
        Gebühr bleibt, die Rücknahme stellt den Stand vor dem Beleg wieder her."""
        event_id = self._statement_then_manual_quantity()
        self._set_lot("fee_decimal='1.5',fee_currency='EUR'")
        job = self._park_and_assign(event_id)
        self.assertEqual(self._lots(), [("2", "120", "EUR", "1.5", "EUR")])
        plan = self._rollback(job)
        self.assertEqual(self._lots(), [("2", None, None, "1.5", "EUR")])
        # Prüfbefund 4.69 T2: die Vorschau nennt die Wirkung auf die Tranche.
        change, = plan.cost_basis_changes
        self.assertIn("BASF SE in Baader Depot", change)
        self.assertTrue(change.endswith(": Einstand 120 EUR, Gebühr 1.5 EUR → Einstand unbekannt, Gebühr 1.5 EUR"), change)

    def test_rollback_preview_names_completed_cost_that_stays_after_later_change_t2(self, _link):
        """Prüfbefund 4.69 T2: Wurde die Tranche nach der Ergänzung geändert, bleibt sie bei der Rücknahme stehen –
        die Vorschau sagt das, auch im Web."""
        event_id = self._statement_then_manual_quantity()
        job = self._park_and_assign(event_id)
        self._set_lot("original_cost_decimal='125'")
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        change, = plan.cost_basis_changes
        self.assertTrue(change.endswith(": bleibt bei Einstand 125 EUR, Gebühr 0 EUR, weil die Tranche seit dem Beleg "
                                        "geändert wurde"), change)
        from portman_v10.web.server import create_app
        import re
        client = create_app(self.workflow, profile="test-web").test_client()
        base_url = "http://127.0.0.1:8765"
        token = re.search(r'name="_csrf_token" value="([^"]+)"',
                          client.get("/", base_url=base_url).get_data(as_text=True)).group(1)
        html = client.post("/rollbacks/preview", data={"_csrf_token": token, "import_id": job.import_id}, base_url=base_url,
                           headers={"Origin": base_url, "Referer": base_url + "/imports"}).get_data(as_text=True)
        self.assertIn("Einstand ergänzter Tranchen", html)
        self.assertIn("weil die Tranche seit dem Beleg geändert wurde", html)
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "zurueck-geaendert"))
        self.assertEqual(self._lots(), [("2", "125", "EUR", "0", "EUR")])

    def test_complete_lot_is_left_unchanged(self, _link):
        """Sind Einstand und Gebühr bekannt, ergänzt der Beleg nichts und legt keinen Beitrag an."""
        event_id = self._statement_then_manual_quantity()
        self._set_lot("original_cost_decimal='118',cost_currency='EUR',fee_decimal='1',fee_currency='EUR'")
        self._park_and_assign(event_id)
        self.assertEqual(self._lots(), [("2", "118", "EUR", "1", "EUR")])
        self.assertEqual(self._query("SELECT count(*) FROM import_contributions WHERE field_name LIKE 'lot_cost:%'"), [(0,)])

    def _sell_after_completion(self):
        """Null-Verkauf (Total 0,00) von 0,001 Stück am 10.06.2026; verbraucht FIFO die ergänzte Kauftranche."""
        from portman_v10.application.contracts import ConflictDecision
        sale = (ZERO_SALE.replace("04.06.2026", "10.06.2026").replace("02.06.2026", "10.06.2026")
                .replace("Referenz-Nr.: 55555", "Referenz-Nr.: 66666"))
        job, preview, _review = self._import("baader-verkauf.pdf", sale)
        item = preview.items[0]
        preview = self.workflow.resolve_import_item(
            job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "verkauf"))
        self.assertTrue(self._query("SELECT 1 FROM sale_lot_allocations"))

    def test_zero_total_sale_realizes_known_cost_p8(self, _link):
        """Prüfbefund P8: Verkauf mit Total 0,00 verbraucht eine Tranche mit bekanntem Einstand; die Zuteilung trägt
        anteiligen Einstand, Erlös 0 in Belegwährung und das realisierte Ergebnis, ohne Prüfhinweis."""
        job, preview, _review = self._import("baader-periode.pdf", STATEMENT)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "periode"))
        job, preview, _review = self._import("baader-kauf.pdf", TRADE)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "kauf"))
        self.assertEqual(self._lots(), [("2", "120", "EUR", "0", "EUR")])
        self._sell_after_completion()
        # 120 EUR × 0,001 / 2 = 0,06 EUR = 3/50; Erlös 0; Ergebnis −3/50.
        self.assertEqual(self._query("SELECT quantity_decimal,cost_rational,cost_currency,proceeds_rational,"
                                     "realized_result_rational FROM sale_lot_allocations"),
                         [("0.001", "3/50", "EUR", "0/1", "-3/50")])
        self.assertEqual(self._query("SELECT status FROM sale_lot_reviews"), [])

    def _assert_rollback_blocked(self, job):
        """Prüfbefund P1: Vorschau nennt die Sperre, Ausführung lehnt ab, Tranchen bleiben unverändert."""
        from portman_v10.application.contracts import ApplicationError, ErrorCode
        before = self._query("SELECT lot_id,original_cost_decimal,cost_currency,fee_decimal,fee_currency FROM acquisition_lots "
                             "ORDER BY lot_id")
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        dependency, = plan.unresolved_dependencies
        self.assertIn("bereits von Verkauf, Umbuchung oder Kapitalmaßnahme verwendet", dependency)
        change, = plan.cost_basis_changes
        self.assertIn("weil die Tranche bereits durch Verkauf, Umbuchung oder Kapitalmaßnahme verwendet ist", change)
        with self.assertRaises(ApplicationError) as raised:
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "p1-zurueck"))
        self.assertEqual(raised.exception.code, ErrorCode.DEPENDENCY_CONFLICT)
        self.assertEqual(self._query("SELECT lot_id,original_cost_decimal,cost_currency,fee_decimal,fee_currency "
                                     "FROM acquisition_lots ORDER BY lot_id"), before)

    def test_rollback_is_blocked_when_completed_lot_was_sold_p1(self, _link):
        """Prüfbefund P1: Einstand und Gebühr ergänzt, danach verkauft – vorher scheiterte die Ausführung am
        Verkaufsschutz der Datenbank (Speicherfehler), obwohl die Vorschau „→ unbekannt“ ankündigte."""
        event_id = self._statement_then_manual_quantity()
        job = self._park_and_assign(event_id)
        self._sell_after_completion()
        self._assert_rollback_blocked(job)
        self.assertEqual(self._lots(), [("2", "120", "EUR", "0", "EUR")])

    def test_rollback_is_blocked_when_only_the_completed_fee_was_sold_p1(self, _link):
        """Prüfbefund P1: Nur die Gebühr ergänzt (Einstand bekannt) – ohne Sperre wurde die Gebühr der Tranche
        „unbekannt“, während die Verkaufszuteilung den Gebührenanteil behielt."""
        event_id = self._statement_then_manual_quantity()
        self._set_lot("original_cost_decimal='118',cost_currency='EUR'")
        job = self._park_and_assign(event_id)
        self._sell_after_completion()
        self._assert_rollback_blocked(job)
        self.assertEqual(self._lots(), [("2", "118", "EUR", "0", "EUR")])
        self.assertEqual(self._query("SELECT fee_rational FROM sale_lot_allocations"), [("0/1",)])

    def test_rollback_is_blocked_when_completed_lot_was_transferred_p1(self, _link):
        """Prüfbefund P1: Ergänzt, danach in ein Zweitdepot übertragen – ohne Sperre war die Ursprungstranche
        „unbekannt“, die abgeleitete Tranche behielt 120 EUR."""
        event_id = self._statement_then_manual_quantity()
        job = self._park_and_assign(event_id)
        other = self.store.save_account(AccountInput("Zweitdepot", "position", "depot", "Baader Bank"), None)
        self.store.record_opening(OpeningBalanceInput("depot-bestand", self.depot.account_id, date(2026, 5, 31),
                                                      instrument_id=self.instrument.instrument_id, quantity=ExactValue("1")))
        revision = self._query("SELECT data_revision FROM app_state")[0][0]
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "uebertrag-p1", "transfer", self.depot.account_id, self.instrument.instrument_id, ExactValue("3"),
            date(2026, 6, 20), revision, destination_account_id=other.account_id))
        self._assert_rollback_blocked(job)
        self.assertEqual(self._query("SELECT original_quantity_decimal,original_cost_decimal FROM acquisition_lots WHERE account_id=? "
                                     "ORDER BY original_quantity_decimal", other.account_id), [("1", None), ("2", "120")])
        # Nach Rücknahme des Übertrags ist die Tranche frei, und die Rücknahme stellt „unbekannt“ wieder her.
        revision = self._query("SELECT data_revision FROM app_state")[0][0]
        self.workflow.delete_security_delivery("uebertrag-p1", revision)
        self._rollback(job)
        self.assertEqual(self._query("SELECT original_cost_decimal,fee_decimal FROM acquisition_lots WHERE account_id=? "
                                     "AND original_quantity_decimal='2'", self.depot.account_id), [(None, None)])

    def _release(self, assignment):
        revision = self._query("SELECT data_revision FROM app_state")[0][0]
        return self.store.release_document_assignments(ReleaseDocumentAssignments(revision, (assignment.assignment_id,)))

    def _lot_cost_contributions(self):
        return self._query("SELECT count(*) FROM import_contributions WHERE field_name LIKE 'lot_cost:%'")[0][0]

    def test_release_restores_unknown_cost_and_reassign_completes_again_p2(self, _link):
        """Prüfbefund P2: Lösen des Kauf-Zweitbelegs stellt den vorherigen Stand der Tranche wieder her; die von Hand
        nachgetragene Stückposition bleibt. Erneutes Zuordnen ergänzt wieder, samt Herkunftsbeitrag."""
        event_id = self._statement_then_manual_quantity()
        self._park_and_assign(event_id)
        assignment, = self.workflow.list_document_assignments("assigned").items
        self.assertEqual(self._lots(), [("2", "120", "EUR", "0", "EUR")])
        self.assertEqual(self._release(assignment).released_assignment_ids, (assignment.assignment_id,))
        self.assertEqual(self._lots(), [("2", None, None, None, None)])
        self.assertEqual(self._lot_cost_contributions(), 0)
        self.assertEqual(self._query("SELECT quantity_decimal FROM positions WHERE event_id=? AND instrument_id IS NOT NULL",
                                     event_id), [("2",)])
        reopened, = self.workflow.list_document_assignments("open").items
        self.workflow.assign_document(AssignDocument(reopened.assignment_id, event_id, reopened.revision))
        self.assertEqual(self._lots(), [("2", "120", "EUR", "0", "EUR")])
        self.assertEqual(self._lot_cost_contributions(), 1)

    def test_release_restores_only_the_completed_field_p2(self, _link):
        """Prüfbefund P2 wie T3: Der bekannte Einstand bleibt, nur die ergänzte Gebühr wird wieder „unbekannt“."""
        event_id = self._statement_then_manual_quantity()
        self._set_lot("original_cost_decimal='118',cost_currency='EUR'")
        self._park_and_assign(event_id)
        assignment, = self.workflow.list_document_assignments("assigned").items
        self._release(assignment)
        self.assertEqual(self._lots(), [("2", "118", "EUR", None, None)])

    def test_release_is_retained_when_completed_lot_was_transferred_p2(self, _link):
        """Prüfbefund P2: Ist die ergänzte Tranche weiterverwendet, bleibt der Beleg zugeordnet (Grund gemeldet) und der
        ergänzte Einstand behält seinen Herkunftsbeitrag; nach Rücknahme des Übertrags lässt er sich lösen."""
        event_id = self._statement_then_manual_quantity()
        self._park_and_assign(event_id)
        assignment, = self.workflow.list_document_assignments("assigned").items
        other = self.store.save_account(AccountInput("Zweitdepot", "position", "depot", "Baader Bank"), None)
        self.store.record_opening(OpeningBalanceInput("depot-bestand", self.depot.account_id, date(2026, 5, 31),
                                                      instrument_id=self.instrument.instrument_id, quantity=ExactValue("1")))
        revision = self._query("SELECT data_revision FROM app_state")[0][0]
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "uebertrag-p2", "transfer", self.depot.account_id, self.instrument.instrument_id, ExactValue("2"),
            date(2026, 6, 20), revision, destination_account_id=other.account_id))
        result = self._release(assignment)
        self.assertEqual(result.released_assignment_ids, ())
        (retained_id, reason), = result.retained
        self.assertEqual(retained_id, assignment.assignment_id)
        self.assertIn("bereits von Verkauf, Umbuchung oder Kapitalmaßnahme verwendet", reason)
        self.assertEqual(self._lot_cost_contributions(), 1)
        self.assertEqual(self._query("SELECT original_cost_decimal FROM acquisition_lots WHERE account_id=? "
                                     "AND original_quantity_decimal='2'", self.depot.account_id), [("120",)])
        revision = self._query("SELECT data_revision FROM app_state")[0][0]
        self.workflow.delete_security_delivery("uebertrag-p2", revision)
        self.assertEqual(self._release(assignment).released_assignment_ids, (assignment.assignment_id,))
        self.assertEqual(self._query("SELECT original_cost_decimal FROM acquisition_lots WHERE account_id=? "
                                     "AND original_quantity_decimal='2'", self.depot.account_id), [(None,)])

    def _two_documents_complete_one_lot(self):
        """Nachprüfung N2: Beleg A ergänzt nur den Einstand, ein späterer Import B nur die Gebühr derselben Tranche.
        Einen realistischen Ablauf mit zwei ergänzenden Belegen gibt es nicht; A ist die echte Abrechnung (auf „nur
        Einstand“ zurückgesetzt), B ein synthetischer zweiter Import mit eigenem Herkunftsbeitrag."""
        event_id = self._statement_then_manual_quantity()
        job_a = self._park_and_assign(event_id)
        lot_id = self._query("SELECT lot_id FROM acquisition_lots WHERE account_id=?", self.depot.account_id)[0][0]
        unknown, cost_only, both = [None] * 4, ["120", "EUR", None, None], ["120", "EUR", "0.5", "EUR"]
        import_b = "n2-zweitbeleg"
        connection = self.store.connect()
        try:
            with connection:
                connection.execute("UPDATE acquisition_lots SET fee_decimal=NULL,fee_currency=NULL WHERE lot_id=?", (lot_id,))
                connection.execute("UPDATE import_contributions SET previous_value_text=?,value_text=? WHERE import_id=? "
                                   "AND field_name=?", (json.dumps(unknown), json.dumps(cost_only), job_a.import_id, f"lot_cost:{lot_id}"))
                connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES(?,?,'committed',1)",
                                   (import_b, "2999-01-01T00:00:00"))
                connection.execute(
                    "INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,"
                    "field_name,action,previous_value_text,value_text,created_at) VALUES(?,?,?,NULL,'import','event',?,'set',?,?,?)",
                    ("n2-beitrag", import_b, event_id, f"lot_cost:{lot_id}", json.dumps(cost_only), json.dumps(both),
                     "2999-01-01T00:00:00"))
                connection.execute("UPDATE acquisition_lots SET fee_decimal='0.5',fee_currency='EUR' WHERE lot_id=?", (lot_id,))
        finally:
            connection.close()
        self.assertEqual(self._lots(), [("2", "120", "EUR", "0.5", "EUR")])
        return job_a, SimpleNamespace(import_id=import_b)

    def test_rollback_of_both_documents_restores_unknown_in_any_order_n2(self, _link):
        """Nachprüfung N2: Wird zuerst A zurückgenommen, bleibt die Tranche (B hat sie danach geändert), B rechnet aber
        nicht mehr mit A's Einstand. Nach Rücknahme von B ist alles wieder „unbekannt“ – wie in der Gegenreihenfolge."""
        job_a, job_b = self._two_documents_complete_one_lot()
        self._rollback(job_a)
        self.assertEqual(self._lots(), [("2", "120", "EUR", "0.5", "EUR")])
        plan = self.workflow.preview_rollback(RollbackSelection((job_b.import_id,)))
        change, = plan.cost_basis_changes
        self.assertTrue(change.endswith(": Einstand 120 EUR, Gebühr 0.5 EUR → Einstand unbekannt, Gebühr unbekannt"), change)
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "zurueck-n2-b"))
        self.assertEqual(self._lots(), [("2", None, None, None, None)])

    def test_rollback_in_creation_order_reversed_restores_unknown_n2(self, _link):
        job_a, job_b = self._two_documents_complete_one_lot()
        self._rollback(job_b)
        self.assertEqual(self._lots(), [("2", "120", "EUR", None, None)])
        self._rollback(job_a)
        self.assertEqual(self._lots(), [("2", None, None, None, None)])

    def test_release_of_first_document_then_rollback_of_second_restores_unknown_n2(self, _link):
        """Nachprüfung N2 beim Lösen: A wird gelöst (Beitrag entfällt), danach B zurückgenommen."""
        job_a, job_b = self._two_documents_complete_one_lot()
        assignment, = self.workflow.list_document_assignments("assigned").items
        self.assertEqual(self._release(assignment).released_assignment_ids, (assignment.assignment_id,))
        self.assertEqual(self._lots(), [("2", "120", "EUR", "0.5", "EUR")])
        self._rollback(job_b)
        self.assertEqual(self._lots(), [("2", None, None, None, None)])

    def test_reimport_after_trade_note_links_purchase_row_p7(self, _link):
        """Prüfbefund P7 (4.60): Die Zeile „Kauf“ ist durch die Wertpapierabrechnung zum Kauf geworden; der Wiederimport
        des Auszugs ist Zweitbeleg statt Quellkonflikt."""
        job, preview, _review = self._import("baader-periode.pdf", STATEMENT)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "periode"))
        job, preview, _review = self._import("baader-kauf.pdf", TRADE)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "kauf"))
        purchase, = [row[0] for row in self._query("SELECT event_id FROM events WHERE kind='BUY'")]
        assert_statement_reimport_links(self, STATEMENT, (purchase,))


if __name__ == "__main__":
    unittest.main()
