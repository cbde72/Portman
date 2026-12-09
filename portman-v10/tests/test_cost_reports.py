"""Parserauftrag 4.68 / V10-181: Ex-post-Kostenausweis (ING Kostenaufstellung, comdirect Jahresreport) als Information
speichern, Depot und Wertpapier eindeutig zuordnen, in der Depotentwicklung zeigen und mit dem Import zurücknehmen.
Synthetische Belege, keine echten Daten."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ExecuteRollback, ImportStart, InstrumentInput,
    RollbackSelection,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ING = """ING-DiBa AG
Information über die jährlichen Kosten Ihres Direkt-Depots für das Jahr 2025
Direkt-Depot Nr. 1234567890
Berichtszeitraum 01.01.2025 - 31.12.2025
Durchschnittlicher Depotbestand im Berichtszeitraum 10.000,00 EUR
Aggregierte Kostenübersicht im Berichtzeitraum
Wertpapierdienstleistungskosten 9,00 EUR 0,09%
Fremdwährungskosten - Laufend 0,10 EUR 0,00%
Produktkosten gem. Emittent 2,00 EUR 0,02%
Aggregierte Kosten gesamt 11,10 EUR 0,11%
Zusätzlich erhielten wir Zuwendungen 0,50 EUR 0,01%
Detaillierte Kostenübersicht im Berichtszeitraum auf Wertpapierebene
MUSTER AG NA O.N.
ISIN DE000MUSTER5 (WKN MUSTER)
Wertpapierdienstleistungskosten 4,00 EUR
Produktkosten 0,00 EUR
Gesamtkosten Gattung 4,00 EUR
Zusätzlich erhielten wir Zuwendungen 0,20 EUR
Die Rendite Ihres Wertpapiers verringerte sich aufgrund der angefallenen Kosten um 4,00 EUR.
MUSTER WORLD ETF
ISIN IE00MUSTER01 (WKN A1MUST)
Wertpapierdienstleistungskosten 5,00 EUR
Fremdwährungskosten - Laufend 0,10 EUR
Produktkosten 2,00 EUR
Gesamtkosten Gattung 7,10 EUR
Zusätzlich erhielten wir Zuwendungen 0,30 EUR
Die Rendite Ihres Wertpapiers verringerte sich aufgrund der angefallenen Kosten um 7,10 EUR.
"""

COMDIRECT = """Kosteninformation zum Wertpapiergeschäft
Jahresreport
Zeitraum: 01.01.2024 - 31.12.2024
Gesamtkosten im Detail und Auswirkung auf die Rendite
Summe Dienstleistungskosten der Bank
davon erhält die Bank als Zahlung von Dritten 0,00 EUR
-0,10 %
2,00
Summe Dienstleistungskosten fremd
0,00 %
0,00
Summe Produktkosten (nach Zahlung von Dritten)
-0,20 %
3,00
Gesamtkosten
-0,30 %
5,00
Wertentwicklung vor und nach Kosten
comdirect – eine Marke der Musterbank
Kundennummer:
111 2223334
Gesamtkosten auf Einzelproduktebene
Wertpapierart: Aktien
MUSTER EUROPA ETF /
5,00
Dienstleistungskosten der Bank
2,00
Produktkosten (nach Zahlung von Dritten)
3,00
Depotentgelte / Pauschalentgelte / Vermögensverwaltungshonorare
0,00
"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class CostReportTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.ing = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING", identifiers=(AccountIdentifier("depot_number", "ING", "1234567890"),)), None)
        self.comdirect = self.store.save_account(AccountInput(
            "comdirect Depot", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "222333400"),)), None)
        self.stock = self.store.save_instrument(InstrumentInput("Muster AG", "stock", isin="DE000MUSTER5"), None)
        self.etf = self.store.save_instrument(InstrumentInput("MUSTER EUROPA ETF", "ETF"), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _commit(self, name, text):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        self.assertTrue(any(item.kind == "COST_REPORT" and item.review_status == "information" for item in preview.items),
                        [(item.kind, item.review_status, item.missing_fields) for item in preview.items])
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
        return job.import_id

    def test_ing_cost_statement_is_stored_assigned_shown_and_rolled_back(self, _link):
        import_id = self._commit("ing-kostenaufstellung.pdf", ING)
        record, = self.workflow.list_cost_reports(self.ing.account_id)
        self.assertEqual((record.bank, record.period_start, record.period_end, record.depot_match, record.depot_reference),
                         ("ing", date(2025, 1, 1), date(2025, 12, 31), "depot_number", "1234567890"))
        self.assertEqual(record.average_invested.text, "10000")
        self.assertEqual({line.category: line.amount.text for line in record.totals},
                         {"SERVICE": "9", "FOREIGN_EXCHANGE": "0.1", "PRODUCT": "2", "TOTAL": "11.1", "INDUCEMENT": "0.5"})
        stock, world = record.positions
        self.assertEqual((stock.instrument_id, stock.instrument_match), (self.stock.instrument_id, "isin"))
        self.assertEqual((world.instrument_id, world.security_isin), (None, "IE00MUSTER01"))  # unbekannt: nicht angelegt
        only, = self.workflow.list_cost_reports(instrument_id=self.stock.instrument_id)
        self.assertEqual([position.security_isin for position in only.positions], ["DE000MUSTER5"])
        # Reine Information: kein Vorgang, keine Geld- oder Stückbuchung.
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        finally:
            connection.close()
        year, = self.workflow.get_depot_development(self.ing.account_id, date(2026, 6, 30)).years
        self.assertEqual((year.year, year.currency, year.reported_costs.text, year.reported_cost_record_id),
                         (2025, "EUR", "11.1", record.record_id))
        from portman_v10.web.server import create_app
        client = create_app(self.workflow, profile="test-web").test_client()
        depot_html = client.get(f"/accounts/{self.ing.account_id}?as_of=2026-06-30",
                                base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertRegex(depot_html, r'data-cost-source="report"><span class="amount-[a-z]*">11\.1</span> EUR<br><small>laut Kostenausweis')
        instrument_html = client.get(f"/instruments/{self.stock.instrument_id}", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn("Kostenausweise der Banken", instrument_html)
        self.assertIn('<tr data-period="2025">', instrument_html)
        self.assertIn("ing · ING Depot", instrument_html)
        self.assertIn('<td class="amount">4 EUR</td>', instrument_html)
        plan = self.workflow.preview_rollback(RollbackSelection((import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "kosten-zurueck"))
        self.assertEqual(self.workflow.list_cost_reports(), ())
        self.assertEqual(self.workflow.get_depot_development(self.ing.account_id, date(2026, 6, 30)).years, ())

    def test_instrument_created_after_commit_is_assigned_when_reading(self, _link):
        """Prüfbefund K1: ein nach der Übernahme angelegtes Wertpapier erscheint ohne erneuten Import."""
        self._commit("ing-kostenaufstellung.pdf", ING)
        world = self.store.save_instrument(InstrumentInput("Muster World ETF", "ETF", isin="IE00MUSTER01"), None)
        record, = self.workflow.list_cost_reports(self.ing.account_id)
        self.assertEqual([(position.instrument_id, position.instrument_match) for position in record.positions],
                         [(self.stock.instrument_id, "isin"), (world.instrument_id, "isin")])
        only, = self.workflow.list_cost_reports(instrument_id=world.instrument_id)
        position, = only.positions
        self.assertEqual({line.category: line.amount.text for line in position.lines},
                         {"SERVICE": "5", "FOREIGN_EXCHANGE": "0.1", "PRODUCT": "2", "TOTAL": "7.1", "INDUCEMENT": "0.3"})
        from portman_v10.web.server import create_app
        client = create_app(self.workflow, profile="test-web").test_client()
        html = client.get(f"/instruments/{world.instrument_id}", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        self.assertIn("Kostenausweise der Banken", html)
        self.assertIn('<td class="amount">7.1 EUR</td>', html)
        # Gespeichert wird beim Lesen nichts.
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM cost_report_positions WHERE instrument_id IS NULL").fetchone()[0], 1)
        finally:
            connection.close()

    def test_latest_committed_report_wins_for_the_same_depot_year_k2(self, _link):
        """Prüfbefund K2: zwei verschiedene Ausweise desselben Depots und Jahres – es gilt der zuletzt übernommene,
        unabhängig von der Reihenfolge der Kennungen; nach dessen Rücknahme wieder der frühere. Verschiedene Kennungen
        entstehen bei comdirect über zwei Kundennummern derselben Stammnummer."""
        other = (COMDIRECT.replace("111 2223334", "222 2223334")
                 .replace("Zahlung von Dritten 0,00 EUR\n-0,10 %\n2,00", "Zahlung von Dritten 0,00 EUR\n-0,10 %\n3,00")
                 .replace("Gesamtkosten\n-0,30 %\n5,00", "Gesamtkosten\n-0,30 %\n6,00")
                 .replace("MUSTER EUROPA ETF /\n5,00\nDienstleistungskosten der Bank\n2,00",
                          "MUSTER EUROPA ETF /\n6,00\nDienstleistungskosten der Bank\n3,00"))
        self._commit("comdirect-kosten-1.pdf", COMDIRECT)
        self._commit("comdirect-kosten-2.pdf", other)
        records = self.workflow.list_cost_reports(self.comdirect.account_id)
        self.assertEqual(len({record.record_id for record in records}), 2)
        # Der neuere Ausweis bekommt die kleinere Kennung: nach Kennung allein läge er hinten.
        newer, older = sorted(records, key=lambda record: record.record_id)
        # Prüfbefund P6: Es zählt die Übernahme, nicht der Vorschaustart (hier absichtlich umgekehrt).
        self._set_times(older, "2026-02-01T00:00:00+01:00", "2026-01-01T00:00:00+01:00")
        self._set_times(newer, "2026-01-01T00:00:00+01:00", "2026-02-01T00:00:00+01:00")
        total = {record.record_id: next(line.amount.text for line in record.totals if line.category == "TOTAL")
                 for record in records}
        self.assertEqual(sorted(total.values()), ["5", "6"])
        self.assertEqual([record.record_id for record in self.workflow.list_cost_reports(self.comdirect.account_id)],
                         [newer.record_id, older.record_id])
        year, = self.workflow.get_depot_development(self.comdirect.account_id, date(2025, 6, 30)).years
        self.assertEqual((year.reported_costs.text, year.reported_cost_record_id), (total[newer.record_id], newer.record_id))
        plan = self.workflow.preview_rollback(RollbackSelection((newer.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "kosten-neu-zurueck"))
        year, = self.workflow.get_depot_development(self.comdirect.account_id, date(2025, 6, 30)).years
        self.assertEqual((year.reported_costs.text, year.reported_cost_record_id), (total[older.record_id], older.record_id))

    def _set_times(self, record, started, committed):
        """Vorschaustart (``imports.started_at``) und Übernahme (``cost_reports.created_at``) eines Ausweises setzen."""
        connection = self.store.connect()
        try:
            with connection:
                connection.execute("UPDATE imports SET started_at=? WHERE import_id=?", (started, record.import_id))
                connection.execute("UPDATE cost_reports SET created_at=? WHERE record_id=?", (committed, record.record_id))
        finally:
            connection.close()

    def test_latest_commit_wins_across_the_dst_fallback_p6(self, _link):
        """Prüfbefund P6: Beim Wechsel auf Winterzeit (25.10.2026) liegt 02:10+01:00 nach 02:40+02:00, ist als Text aber
        kleiner. Die Übernahmezeitpunkte werden als Zeitpunkte verglichen."""
        self._commit("comdirect-kosten-1.pdf", COMDIRECT)
        self._commit("comdirect-kosten-2.pdf", COMDIRECT.replace("111 2223334", "222 2223334")
                     .replace("Gesamtkosten\n-0,30 %\n5,00", "Gesamtkosten\n-0,30 %\n6,00")
                     .replace("Zahlung von Dritten 0,00 EUR\n-0,10 %\n2,00", "Zahlung von Dritten 0,00 EUR\n-0,10 %\n3,00")
                     .replace("MUSTER EUROPA ETF /\n5,00\nDienstleistungskosten der Bank\n2,00",
                              "MUSTER EUROPA ETF /\n6,00\nDienstleistungskosten der Bank\n3,00"))
        records = self.workflow.list_cost_reports(self.comdirect.account_id)
        total = {record.record_id: next(line.amount.text for line in record.totals if line.category == "TOTAL")
                 for record in records}
        five, six = sorted(records, key=lambda record: total[record.record_id])
        self._set_times(five, "2026-10-25T02:40:00+02:00", "2026-10-25T02:41:00+02:00")  # 00:41 UTC
        self._set_times(six, "2026-10-25T02:10:00+01:00", "2026-10-25T02:11:00+01:00")   # 01:11 UTC, später
        year, = self.workflow.get_depot_development(self.comdirect.account_id, date(2025, 6, 30)).years
        self.assertEqual((year.reported_costs.text, year.reported_cost_record_id), ("6", six.record_id))

    def test_comdirect_report_uses_customer_number_and_name_without_wkn(self, _link):
        self._commit("comdirect-kostenreport.pdf", COMDIRECT)
        record, = self.workflow.list_cost_reports()
        self.assertEqual((record.bank, record.depot_account_id, record.depot_match, record.depot_reference),
                         ("comdirect", self.comdirect.account_id, "customer_number", "1112223334"))
        position, = record.positions
        self.assertEqual((position.security_wkn, position.instrument_id, position.instrument_match),
                         (None, self.etf.instrument_id, "name"))
        self.assertEqual({line.category: line.amount.text for line in position.lines},
                         {"TOTAL": "5", "SERVICE": "2", "PRODUCT": "3"})

    def test_ambiguous_depot_stays_unassigned(self, _link):
        self.store.save_account(AccountInput(
            "comdirect Depot 2", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "222333401"),)), None)
        self._commit("comdirect-kostenreport.pdf", COMDIRECT)
        record, = self.workflow.list_cost_reports()
        self.assertEqual((record.depot_account_id, record.depot_match), (None, None))


if __name__ == "__main__":
    unittest.main()
