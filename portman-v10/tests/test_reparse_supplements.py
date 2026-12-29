"""Nachauswertung nach Parser-Update: fehlende Steuerbeträge ergänzen; bisher abgelehnte Belege erneut einlesen."""
from datetime import date
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, ApplicationError, DocumentUpload, ExecuteRollback, ImportStart, PreviewComponent, PreviewDate, PreviewItem, RollbackSelection,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"


def tax(amount):
    return PreviewComponent("tax", "CAPITAL_GAINS_TAX", ExactValue(amount), "EUR", "explanatory")


class ReparseSupplementTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank", "EUR"), None)
        self.store.save_event(PersistedEventInput(EventInput("div", "DIVIDEND", date(2022, 8, 4)), (
            PositionInput("div-cash", giro.account_id, date(2022, 8, 4), "EUR", ExactValue("0.67")),)))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('imp','2022-08-05T00:00:00+00:00','committed',1)")
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('doc',?,'ertrag.pdf','ertrag.pdf','2022-08-05T00:00:00+00:00')", ("c" * 64,))
            connection.execute("INSERT INTO import_documents(import_id,document_id) VALUES('imp','doc')")
            connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,value_text,created_at) "
                               "VALUES('ev','imp','div','doc','import','event','evidence','link','[\"cand-1\"]','2022-08-05T00:00:00+00:00')")

    def test_targeted_reparse_runs_only_selected_committed_documents(self):
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        second = workflow.upload_document(DocumentUpload("zweiter.pdf", make_text_pdf("Zweiter Beleg"))).document
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('imp-2','2022-08-06T00:00:00+00:00','committed',1)")
            connection.execute("INSERT INTO import_documents(import_id,document_id) VALUES('imp-2',?)", (second.document_id,))
        candidates = workflow.list_reparse_documents()
        self.assertEqual({item["document_id"] for item in candidates}, {"doc", second.document_id})
        captured = []
        with patch.object(workflow, "_run_reparse", side_effect=lambda run_id, docs: captured.extend(docs)):
            workflow.start_reparse((second.document_id,))
            workflow.wait_reparse(10)
        self.assertEqual(captured, [("imp-2", second.document_id)])
        with self.assertRaises(ApplicationError):
            workflow.start_reparse(("missing",))

    def test_reparse_list_names_the_latest_committed_import_of_each_document(self):
        with self.store.transaction() as connection:
            for import_id, day, status in (("neu", "2022-09-01", "committed"), ("alt", "2022-07-01", "committed"),
                                           ("zurueck", "2022-10-01", "rolled_back")):
                connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES(?,?,?,1)",
                                   (import_id, f"{day}T00:00:00+00:00", status))
                connection.execute("INSERT INTO import_documents(import_id,document_id) VALUES(?,'doc')", (import_id,))
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('weg',?,'weg.pdf','weg.pdf','2022-08-05T00:00:00+00:00')", ("d" * 64,))
            connection.execute("INSERT INTO import_documents(import_id,document_id) VALUES('zurueck','weg')")
        self.assertEqual(self.store.reparse_documents(), (("neu", "doc"),))
        self.assertEqual(self.store.reparse_document_names(), {"doc": "ertrag.pdf"})

    def _item(self, *components):
        return PreviewItem("cand-1", "DIVIDEND", "complement", (), (), (), (), None, components=components)

    def test_ing_addendum_enriches_existing_dividend_without_another_booking(self):
        cash = self.store.save_account(AccountInput("Abrechnungskonto", "cash", "settlement", "ING", "EUR"), None)
        self.store.save_account(AccountInput("Depot", "position", "depot", "ING", reference_account_id=cash.account_id,
                                             identifiers=(AccountIdentifier("depot_number", "ing", "1234567890"),)), None)
        booked = date(2022, 8, 4)
        self.store.save_event(PersistedEventInput(EventInput("ing-div", "DIVIDEND", booked), (
            PositionInput("ing-div-cash", cash.account_id, booked, "EUR", ExactValue("6.17")),)))
        with self.store.transaction() as connection:
            connection.execute("UPDATE events SET original_text='Dividende WKN A00001' WHERE event_id='ing-div'")
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) "
                               "VALUES('ing-imp','2022-12-30T00:00:00+00:00','committed',1)")
        doc = self.root / "zusatzbeleg.pdf"
        doc.write_bytes(make_text_pdf(
            "ING-DiBa\nVerlustverrechnung / Steuerverprobung\nZusatzbeleg\n"
            "Verlustverrechnung vom: 30.12.2022 / 1\nVerrechnungstopfjahr 2022\n"
            "Gewinn Aktien Verlust Aktien\nErtrag Allgemein Verlust Allgemein\n"
            "Inländ. Dividende 0,00 0,00\nWKN A00001 7,35 0,00\n"
            "Buchungsdatum 04.08.2022 0,00\nDepotnummer 1234567890 0,00 0,00"
        ))
        result, items, issues = PortmanParserAdapter(self.store).parse_path("doc", str(doc), doc.name)
        self.assertEqual((result.status, result.handler_id, issues), ("information", "verlustverrechnung_zusatzbeleg", ()))
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].movements)
        counts = self.store.enrich_document_from_reparse("ing-imp", "doc", items)
        self.assertEqual(counts["Steuerbasen aus Einzelaufstellung ergänzt"], 1)
        self.assertFalse(self.store.enrich_document_from_reparse("ing-imp", "doc", items))
        with self.store.transaction() as connection:
            row, = connection.execute("SELECT amount_decimal,source_evidence_ids_json FROM event_components "
                                      "WHERE event_id='ing-div' AND component_subtype='assessment_basis'").fetchall()
            self.assertEqual(row[0], "7.35")
            self.assertTrue(set(json.loads(row[1])) <= {ev.evidence_id for ev in items[0].source_evidence})
            saved, = connection.execute("SELECT amount_decimal FROM positions WHERE event_id='ing-div'").fetchall()
            self.assertEqual(saved[0], "6.17")
        plan = self.store.preview_rollback(RollbackSelection(("ing-imp",)))
        self.store.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "ing-test-rollback"))
        with self.store.transaction() as connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM event_components WHERE event_id='ing-div'").fetchone())
            self.assertEqual(connection.execute("SELECT amount_decimal FROM positions WHERE event_id='ing-div'").fetchone()[0], "6.17")

    def test_fnz_itemized_row_with_full_exemption_sets_zero_tax_only_once_0_70_0(self):
        """Parser 0.70.0: FNZ-Einzelzeile mit vollständiger Deckung → KapSt/Soli 0 am Vorgang (Referenz ohne führende Null),
        nicht bei vorhandenen Steuern; Rücknahme entfernt die Bestandteile wieder."""
        from portman_v10.application.contracts import InstrumentInput
        from portman_v10.infrastructure.loss_pot_activity import ITEMIZED_TAX_BASES
        depot = self.store.save_account(AccountInput("Depot", "position", "depot", "FNZ"), None)
        fund = self.store.save_instrument(InstrumentInput("Beispiel-Fonds", "fund", isin="IE0000000001"), None)
        day = date(2022, 3, 29)
        for event_id, reference in (("fnz-div", "400000001/25032022"), ("fnz-div-taxed", "400000002/25032022")):
            self.store.save_event(PersistedEventInput(EventInput(event_id, "DIVIDEND", day), (
                PositionInput(event_id + "-pos", depot.account_id, day, instrument_id=fund.instrument_id, quantity=ExactValue("0.01")),)))
            with self.store.transaction() as connection:
                connection.execute("UPDATE events SET bank_reference=? WHERE event_id=?", (reference, event_id))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype) "
                               "VALUES('given','fnz-div-taxed','tax','0.05','EUR','CAPITAL_GAINS_TAX')")
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) "
                               "VALUES('fnz-imp','2023-04-16T00:00:00+00:00','committed',1)")

        def row(reference, **extra):
            return {"kind": "DIVIDEND", "reference": reference, "date": "2022-03-25", "isin": "IE0000000001",
                    "amount": "0.22", "evidence_ids": ["ev-basis"], **extra}

        payload = json.dumps({"depot": depot.account_id, "rows": [
            row("0400000001/25032022", zero_tax_evidence_ids=["ev-exempt"]),
            row("0400000002/25032022", zero_tax_evidence_ids=["ev-exempt-2"])]})
        item = PreviewItem("ea", "LOSS_OFFSET", "unclassified", (), (), (), (), None,
                           references=((ITEMIZED_TAX_BASES, payload),), document_id="doc")
        counts = self.store.enrich_document_from_reparse("fnz-imp", "doc", (item,))
        self.assertEqual(counts["Steuerbasen aus Einzelaufstellung ergänzt"], 2)
        self.assertFalse(self.store.enrich_document_from_reparse("fnz-imp", "doc", (item,)))

        def taxes(event_id):
            return sorted(self._query("SELECT component_subtype,amount_decimal,source_evidence_ids_json FROM event_components "
                                      "WHERE event_id=? AND component_type='tax'", event_id))

        self.assertEqual(taxes("fnz-div"), [("CAPITAL_GAINS_TAX", "0", '["ev-exempt"]'), ("SOLIDARITY_SURCHARGE", "0", '["ev-exempt"]')])
        self.assertEqual(taxes("fnz-div-taxed"), [("CAPITAL_GAINS_TAX", "0.05", "[]")])
        plan = self.store.preview_rollback(RollbackSelection(("fnz-imp",)))
        self.store.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "fnz-test-rollback"))
        self.assertEqual(taxes("fnz-div"), [])
        self.assertEqual(taxes("fnz-div-taxed"), [("CAPITAL_GAINS_TAX", "0.05", "[]")])

    def _query(self, sql, *args):
        connection = self.store.connect()
        try:
            return [tuple(row) for row in connection.execute(sql, args)]
        finally:
            connection.close()

    def test_reparse_replaces_imported_tax_in_other_currency_with_printed_eur_0_70_1(self):
        """Parser 0.70.1: FNZ-Steuer stand in die Fondswährung umgerechnet; die Nachauswertung ersetzt genau einen importierten
        Wert anderer Währung durch den gedruckten EUR-Wert. Manuell geänderte Werte bleiben unverändert."""
        with self.store.transaction() as connection:
            for component_id, kind, amount in (("kapst-usd", "CAPITAL_GAINS_TAX", "0.45"), ("soli-usd", "SOLIDARITY_SURCHARGE", "0.02")):
                connection.execute("INSERT INTO event_components(component_id,event_id,component_type,amount_decimal,currency,component_subtype) "
                                   "VALUES(?,'div','tax',?,'USD',?)", (component_id, amount, kind))
                connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,"
                                   "field_name,action,value_text,created_at) VALUES(?,'imp','div','doc','import','event',?,'create',?,"
                                   "'2022-08-05T00:00:00+00:00')", ("c-" + component_id, "component:" + component_id, amount + "|USD"))
            connection.execute("INSERT INTO manual_change_log(data_revision,actor_id,device_id,entity_type,entity_id,operation,before_json,after_json) "
                               "VALUES(1,'nutzer','geraet','event_component','soli-usd','update','{}','{}')")
        item = self._item(PreviewComponent("tax", "CAPITAL_GAINS_TAX", ExactValue("0.39"), "EUR", "explanatory"),
                          PreviewComponent("tax", "SOLIDARITY_SURCHARGE", ExactValue("0.02"), "EUR", "explanatory"))
        counts = self.store.enrich_document_from_reparse("imp", "doc", (item,))
        self.assertEqual(counts.get("Steuerwährung laut Beleg korrigiert"), 1)
        self.assertEqual(sorted(self._query("SELECT component_subtype,amount_decimal,currency FROM event_components WHERE event_id='div'")),
                         [("CAPITAL_GAINS_TAX", "0.39", "EUR"), ("SOLIDARITY_SURCHARGE", "0.02", "USD")])
        self.assertFalse(self.store.enrich_document_from_reparse("imp", "doc", (item,)).get("Steuerwährung laut Beleg korrigiert"))

    def test_reparse_fills_only_missing_sale_date_and_stock_pot(self):
        day = date(2022, 8, 4)
        self.store.save_event(PersistedEventInput(EventInput("sale", "SELL", day), ()))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO event_documents(event_id,document_id,page_or_entry,source_role) "
                               "VALUES('sale','doc','sale-entry','primary')")

        def statement(*pots):
            payload = json.dumps({"statement_id": "bank-state", "bank": "ing", "tax_year": 2022,
                                  "as_of": day.isoformat(), "source": "TAX_NOTICE_STATE", "pots": pots})
            return PreviewItem("bank-state", "LOSS_OFFSET", "unclassified", (), (), (), (), None,
                               references=(("loss_offset_json", payload),), document_id="doc")

        def sale(value_date):
            return PreviewItem("sale-entry", "SELL", "complement", (), (), (), (), None,
                               dates=(PreviewDate(value_date, "value_date"),), document_id="doc")

        allowance = {"pot": "EXEMPTION_REMAINING", "after": "12"}
        stock = {"pot": "STOCK_LOSSES", "before": "0", "after": "5"}
        self.store.enrich_document_from_reparse("imp", "doc", (statement(allowance),))
        value_date = date(2022, 8, 8)
        update = (sale(value_date), statement({**allowance, "after": "99"}, stock))
        counts = self.store.enrich_document_from_reparse("imp", "doc", update)
        self.assertEqual(counts.get("Valuta von Wertpapierabrechnungen ergänzt"), 1)
        self.assertEqual(counts.get("Bankstand Verlustverrechnung nachgetragen"), 1)
        state, = self.store.list_loss_offsets(2022)
        self.assertEqual({pot.pot: pot.after.text for pot in state.pots}, {"EXEMPTION_REMAINING": "12", "STOCK_LOSSES": "5"})
        self.assertFalse(self.store.enrich_document_from_reparse("imp", "doc", update))
        counts = self.store.enrich_document_from_reparse("imp", "doc", (sale(date(2022, 8, 9)),))
        self.assertEqual(counts.get("abweichende bekannte Valuta (unverändert)"), 1)
        with self.store.transaction() as connection:
            self.assertEqual(connection.execute("SELECT value_date FROM events WHERE event_id='sale'").fetchone()[0], "2022-08-08")

    def _taxes(self):
        connection = self.store.connect()
        try:
            return sorted(row[0] for row in connection.execute(
                "SELECT amount_decimal FROM event_components WHERE event_id='div' AND component_type='tax'"))
        finally:
            connection.close()

    def test_missing_tax_amounts_are_added_once_and_known_values_stay(self):
        counts = self.store.enrich_document_from_reparse("imp", "doc", (self._item(tax("0.07"), tax("0.07")),))
        self.assertEqual(counts.get("Steuerbeträge ergänzt"), 2, counts)
        self.assertEqual(self._taxes(), ["0.07", "0.07"], "KapSt je Depotinhaber")
        again = self.store.enrich_document_from_reparse("imp", "doc", (self._item(tax("0.07"), tax("0.07")),))
        self.assertNotIn("Steuerbeträge ergänzt", again)
        self.assertNotIn("abweichende bekannte Steuerbeträge (unverändert)", again)
        differing = self.store.enrich_document_from_reparse("imp", "doc", (self._item(tax("0.10")),))
        self.assertEqual(differing.get("abweichende bekannte Steuerbeträge (unverändert)"), 1)
        self.assertEqual(self._taxes(), ["0.07", "0.07"], "vorhandene Werte bleiben")
        connection = self.store.connect()
        try:
            origins = connection.execute("SELECT count(*) FROM import_contributions WHERE import_id='imp' AND field_name LIKE 'component:%' "
                                         "AND action='create'").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(origins, 2, "Herkunft = ursprünglicher Import, damit die Rücknahme sie entfernt")

    def test_unsupported_documents_are_listed_counted_and_can_be_reimported(self):
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        upload = workflow.upload_document(DocumentUpload("unbekannt.pdf", make_text_pdf("Irgendein Schreiben ohne bekannte Belegart")))
        job = workflow.wait(workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 30)
        with self.store.transaction() as connection:
            connection.execute("UPDATE imports SET status='committed' WHERE import_id=?", (job.import_id,))
        listed = workflow.list_unsupported_documents()
        self.assertEqual([item.document_id for item in listed], [upload.document.document_id])
        self.assertEqual(workflow.count_unsupported_documents(), 1, "Zähler ohne Metadaten je Beleg, gleiche Auswahl")
        self.assertEqual(listed, (upload.document,))
        self.assertTrue(workflow.list_reprocessing_documents().documents[0].source_available)
        workflow.start_reparse()
        run = workflow.wait_reparse(60)
        self.assertNotIn("bisher abgelehnt, jetzt erkannt (erneut einlesen)", dict(run.counts), "weiterhin unbekannt")
        client = create_app(workflow, profile="test-web").test_client()
        page = client.get("/imports?view=imports&tab=reparse", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("1 gespeicherter Beleg wurde bisher als „nicht unterstützt“ abgelehnt", page)
        self.assertIn('name="document_id"', page, "Nachauswertung verlangt eine explizite Belegauswahl")
        token = re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)
        previous_run = workflow.get_latest_reparse().run_id
        empty = client.post("/imports/reparse", base_url=BASE_URL, headers={"Origin": BASE_URL},
                            data={"_csrf_token": token})
        self.assertEqual(empty.status_code, 303)
        self.assertEqual(workflow.get_latest_reparse().run_id, previous_run, "leere Auswahl darf keinen neuen Gesamtlauf starten")
        response = client.post("/imports/reimport-unsupported", base_url=BASE_URL, headers={"Origin": BASE_URL},
                               data={"_csrf_token": token})
        self.assertEqual(response.status_code, 303)
        self.assertIn("/jobs/", response.headers["Location"])

    def test_missing_file_does_not_block_the_reparse_page(self):
        """V10-436: zuvor beantwortete die Seite eine einzige fehlende oder veränderte Belegdatei mit Fehler 500."""
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        upload = workflow.upload_document(DocumentUpload("fehlt.pdf", make_text_pdf("Schreiben ohne bekannte Belegart")))
        job = workflow.wait(workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 30)
        with self.store.transaction() as connection:
            connection.execute("UPDATE imports SET status='committed' WHERE import_id=?", (job.import_id,))
        workflow.storage.internal_path(upload.document.document_id)[1].unlink()
        self.assertEqual([item.name for item in workflow.list_unsupported_documents()], ["fehlt.pdf"])
        self.assertFalse(workflow.list_reprocessing_documents().documents[0].source_available)
        client = create_app(workflow, profile="test-web").test_client()
        page = client.get("/imports?view=imports&tab=reparse", base_url=BASE_URL)
        self.assertEqual(page.status_code, 200)
        self.assertIn("fehlt.pdf", page.get_data(as_text=True))

    def test_document_recognized_only_in_a_discarded_preview_is_offered_again(self):
        """Nutzerbefund 20.11.2026: verworfene Vorschau darf abgelehnte Belege nicht dauerhaft ausblenden."""
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        upload = workflow.upload_document(DocumentUpload("spaeter-erkannt.pdf", make_text_pdf("Schreiben ohne bekannte Belegart")))
        job = workflow.wait(workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 30)
        with self.store.transaction() as connection:
            connection.execute("UPDATE imports SET status='committed' WHERE import_id=?", (job.import_id,))
        later = workflow.wait(workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 30)
        with self.store.transaction() as connection:  # wie nach einem Parser-Update: jetzt erkannt
            connection.execute("UPDATE import_job_documents SET status='information' WHERE job_id=?", (later.job_id,))
        self.assertEqual(workflow.list_unsupported_documents(), (), "offene Vorschau zählt als erkannt")
        self.assertEqual(workflow.count_unsupported_documents(), 0)
        with self.store.transaction() as connection:
            connection.execute("UPDATE imports SET status='cancelled' WHERE import_id=?", (later.import_id,))
        self.assertEqual([item.document_id for item in workflow.list_unsupported_documents()], [upload.document.document_id])


if __name__ == "__main__":
    unittest.main()
