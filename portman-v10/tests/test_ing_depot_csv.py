"""V10-183 / Parser 0.16.0 (Auftrag 4.35): ING-Depotübersicht als CSV-Export ist ein übernehmbarer Depotbestand."""
from io import BytesIO
from datetime import date
from dataclasses import replace
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ImportStart, InstrumentInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.server import create_app

HEADER = ("ISIN,Wertpapiername,Stück/Nominale,Einheitskennzeichen,Einstandskurs,Währung,Einstandswert,Währung,Bewertungskurs,"
          "Währung,Zeit,Handelsplatz,Kurswert,Währung,Gewinn/Verlust,Währung,Gewinn/Verlust (%)")
EXPORT = ("﻿Depotübersicht vom 03.11.2026 21:34,,,,,,,,,,,,,,,,\r\n"
          "Kunde,\"Erika Muster\",,,,,,,,,,,,,,,\r\n,,,,,,,,,,,,,,,,\r\nDepotnummer,1234567890,,,,,,,,,,,,,,,\r\n,,,,,,,,,,,,,,,,\r\n"
          f"{HEADER}\r\n"
          "DE000BASF111,BASF SE NA O.N.,2.5,Stück,40.001,EUR,100,EUR,50,EUR,21:29 Uhr,Direkthandel,125,EUR,25,EUR,0.25\r\n"
          ",,,,,Depot-Gesamtwert,100,EUR,,,,,{total},EUR,25,EUR,0.25\r\n")
BASE_URL = "http://127.0.0.1:8765"


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class IngDepotCsvTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING",
            identifiers=(AccountIdentifier("depot_number", "ING", "1234567890"),)), None)
        self.store.save_instrument(InstrumentInput("BASF SE", "stock", isin="DE000BASF111"), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _preview(self, content, name="depotuebersicht.csv"):
        uploaded = self.workflow.upload_document(DocumentUpload(name, content))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        return uploaded, job, self.workflow.get_import_preview(job.import_id)

    def test_complete_export_is_committed_as_report_snapshot_with_values(self, _link):
        uploaded, job, preview = self._preview(EXPORT.format(total="125").encode("utf-8"))
        self.assertEqual(uploaded.document.media_type, "text/csv")
        item = next(value for value in preview.items if value.report_snapshot is not None)
        self.assertEqual(item.handler_id, "depotuebersicht")
        self.assertEqual(item.report_snapshot.depot_account_id, self.depot.account_id)
        self.assertTrue(item.report_snapshot.complete, item.missing_fields)
        position = item.report_snapshot.positions[0]
        self.assertEqual((position.quantity.text, position.market_value.text, position.purchase_value.text), ("2.5", "125", "100"))
        self.assertEqual((position.entry_price, position.entry_price_currency, position.price_currency),
                         (ExactValue("40.001"), "EUR", "EUR"))
        self.assertIn("entry_price", {evidence.field_name for evidence in position.financial_evidence})
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        committed = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-csv-commit"))
        self.assertEqual(len(committed.report_snapshot_ids), 1)
        holding = self.workflow.get_depot_holdings(date(2026, 11, 3), (self.depot.account_id,)).items[0]
        self.assertEqual((holding.entry_price, holding.entry_price_currency, holding.entry_price_source),
                         (RationalAmount(40001, 1000), "EUR", "reported"))
        connection = self.store.connect()
        try:
            stored = connection.execute("SELECT entry_price_decimal,entry_price_currency,price_currency FROM depot_report_positions").fetchone()
            self.assertEqual(tuple(stored), ("40.001", "EUR", "EUR"))
        finally:
            connection.close()

    def test_floating_point_rest_is_cleaned_by_parser_shown_as_info_and_does_not_block_automatic_commit(self, _link):
        """Parserauftrag 4.63: Exportwert 2.5000000000000004 ist 2.5; der Hinweis bleibt sichtbar, sperrt aber nicht."""
        content = EXPORT.format(total="125").replace(",2.5,Stück,", ",2.5000000000000004,Stück,").encode("utf-8")
        _uploaded, job, preview = self._preview(content)
        item = next(value for value in preview.items if value.report_snapshot is not None)
        self.assertEqual(item.report_snapshot.positions[0].quantity.text, "2.5")
        self.assertEqual([(value.code, value.severity) for value in item.warnings],
                         [("ING_CSV_GLEITKOMMAREST_BEREINIGT", "INFO")])
        self.assertEqual(item.review_status, "complete_candidate")
        self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-csv-float-rest"))
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("SELECT quantity_decimal FROM depot_report_positions").fetchone()[0], "2.5")
        finally:
            connection.close()

    def test_total_mismatch_blocks_snapshot(self, _link):
        _uploaded, job, preview = self._preview(EXPORT.format(total="126").encode("utf-8"))
        item = next(value for value in preview.items if value.report_snapshot is not None)
        self.assertFalse(item.report_snapshot.complete)
        self.assertIn("DEPOT_LIST_COMPLETENESS_UNKNOWN", item.missing_codes)
        self.assertFalse(self.workflow.get_import_review_state(job.import_id).commit_ready)

    def test_shifted_columns_are_read_over_isin_and_unit_without_name(self, _link):
        # Parser 0.51.0 (Auftrag 4.83): verschobene Spalten über ISIN und Einheit gelesen; Name unbekannt, Hinweis sichtbar.
        broken = EXPORT.format(total="125").replace("Depotübersicht vom 03.11.2026 21:34,", "Depotbewertung,vom,03.11.2026,21:34,")
        _uploaded, job, preview = self._preview(broken.encode("utf-8"))
        snapshots = [value.report_snapshot for value in preview.items if value.report_snapshot is not None]
        self.assertEqual(len(snapshots), 1)
        self.assertTrue(snapshots[0].complete)
        self.assertEqual(snapshots[0].as_of, date(2026, 11, 3))
        position = snapshots[0].positions[0]
        self.assertEqual((position.security_id, position.security_name, position.quantity.text, position.market_value.text),
                         ("DE000BASF111", None, "2.5", "125"))
        result = self.workflow.get_import_document_results(job.job_id)[0]
        self.assertTrue(any("Tabellenkalkulation" in message for message in result.warning_messages), result.warning_messages)

    def test_current_semicolon_export_in_windows_1252_is_committed_with_german_numbers(self, _link):
        # Parser 0.37.0 (Auftrag 4.67): aktueller Webbanking-Export ohne Umwandlung übernehmbar.
        text = ("Depotübersicht vom 03.12.2026 09:50\r\nKunde;Erika Muster\r\n\r\nDepotnummer;1234567890\r\n\r\n"
                f"{HEADER.replace(',', ';')}\r\n"
                "DE000BASF111;BASF SE NA O.N.;2,5;Stück;40,001;EUR;100,00;EUR;1.050,00;EUR;09:50 Uhr;Direkthandel;"
                "2.625,00;EUR;2.525,00;EUR;2525,00%\r\n"
                "\"\";;;;;Depot-Gesamtwert;100,00;EUR;;;;;2.625,00;EUR;2.525,00;EUR;2525,00%\r\n")
        _uploaded, job, preview = self._preview(text.encode("cp1252"))
        item = next(value for value in preview.items if value.report_snapshot is not None)
        self.assertTrue(item.report_snapshot.complete, item.missing_fields)
        position = item.report_snapshot.positions[0]
        self.assertEqual((position.quantity.text, position.market_value.text, position.purchase_value.text, position.price.text),
                         ("2.5", "2625", "100", "1050"))
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "ing-semikolon"))
        self.assertEqual(len(report.report_snapshot_ids), 1)

    def test_csv_with_bytes_undefined_in_windows_1252_is_reported_as_invalid_document(self, _link):
        _uploaded, job, _preview = self._preview(EXPORT.format(total="125").lstrip("﻿").encode("cp1252") + b"\x81")
        result = self.workflow.get_import_document_results(job.job_id)[0]
        self.assertEqual((result.status, result.error_code.value), ("failed", "INVALID_DOCUMENT"))

    def test_position_missing_in_newer_complete_report_is_zero_and_not_carried_forward(self, _link):
        """V10-182: ältere Reportwerte einer Position, die der neuere vollständige Report nicht mehr enthält, zählen nicht."""
        from datetime import date
        self.store.save_instrument(InstrumentInput("SAP SE", "stock", isin="DE0007164600"), None)
        sap = "DE0007164600,SAP SE O.N.,1.5,Stück,80,EUR,120,EUR,100,EUR,21:29 Uhr,Direkthandel,150,EUR,30,EUR,0.25\r\n"
        older = (EXPORT.replace("03.11.2026", "01.10.2026").replace(",,,,,Depot-Gesamtwert,100,", sap + ",,,,,Depot-Gesamtwert,220,")
                 .format(total="275"))
        for content in (older, EXPORT.format(total="125")):
            _uploaded, job, preview = self._preview(content.encode("utf-8"), name=f"depot-{len(content)}.csv")
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "v10-182-" + job.import_id))
        between = self.workflow.get_depot_holdings(date(2026, 10, 15), (self.depot.account_id,))
        self.assertEqual(next(item for item in between.totals if item.metric == "market_value").amount.text, "275")
        holdings = self.workflow.get_depot_holdings(date(2026, 11, 18), (self.depot.account_id,))
        market = next(item for item in holdings.totals if item.metric == "market_value")
        self.assertEqual((market.amount.text, market.completeness), ("125", "complete"))
        sap_id = self.store.match_instrument_identifier("ISIN", "standard", "DE0007164600")[0]
        closed = [item for item in holdings.items if item.instrument_id == sap_id]
        self.assertEqual(len(closed), 1, "Buchungen zeigen noch Bestand – Abweichung zum Report bleibt sichtbar")
        self.assertEqual((closed[0].report_as_of, closed[0].report_quantity.numerator, closed[0].market_value.text,
                          closed[0].current_quantity.to_storage_text()), (date(2026, 11, 3), 0, "0", "0/1"),
                         "V10-473: ab dem Reporttag 0 Stück")
        self.store.save_event(PersistedEventInput(
            EventInput("v10-182-sale", "SELL", date(2026, 10, 20)),
            (PositionInput("v10-182-sale-position", self.depot.account_id, date(2026, 10, 20),
                           instrument_id=sap_id, quantity=ExactValue("-1.5")),)))
        after_sale = self.workflow.get_depot_holdings(date(2026, 11, 18), (self.depot.account_id,))
        self.assertNotIn(sap_id, [item.instrument_id for item in after_sale.items], "laut Report und Buchungen 0 → keine Zeile")
        self.assertEqual(next(item for item in after_sale.totals if item.metric == "market_value").amount.text, "125")

    def test_same_day_pdf_report_sets_quantity_and_csv_export_supplies_entry_price(self, _link):
        """Nutzerentscheidung 28. November 2026: Am selben Stichtag bestimmt der Report vom Tagesende (PDF) die
        Stückzahl; der CSV-Export (im Tagesverlauf gezogen) liefert den Einstand, mit seiner eigenen Stückzahl als Bezug."""
        from synthetic_pdf import make_text_pdf
        statement = ("ING-DiBa\nDepotauszug per 03.11.2026\nDirekt-Depot Nr.: 1234567890\n"
                     "3 Stück BASF SE NA O.N. 50,00 EUR 150,00 EUR\nISIN (WKN): DE000BASF111 (BASF11)\n"
                     "Gesamtkurswert 150,00 EUR\nAnzahl Posten: 1\n")
        csv_upload = None
        for name, content in (("depotauszug.pdf", make_text_pdf(statement)), ("depotuebersicht.csv", EXPORT.format(total="125").encode("utf-8"))):
            uploaded, job, preview = self._preview(content, name=name)
            for item in preview.items:
                state = next(value for value in self.workflow.get_import_review_state(job.import_id).items
                             if value.candidate_id == item.candidate_id)
                if state.decision is None and not state.resolved and "accept" in state.allowed_actions:
                    preview = self.workflow.resolve_import_item(
                        job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
            self.assertTrue(self.workflow.get_import_review_state(job.import_id).commit_ready, name)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "same-day-" + name))
            csv_upload = uploaded if name.endswith(".csv") else csv_upload
        holding = self.workflow.get_depot_holdings(date(2026, 11, 3), (self.depot.account_id,)).items[0]
        self.assertEqual((holding.status, holding.report_quantity, holding.current_quantity),
                         ("reported", RationalAmount(3), RationalAmount(3)))
        self.assertEqual((holding.entry_price, holding.entry_price_source, holding.entry_basis_quantity, holding.entry_document_id),
                         (RationalAmount(40001, 1000), "reported", RationalAmount(5, 2), csv_upload.document.document_id))
        later = self.workflow.get_depot_holdings(date(2026, 11, 10), (self.depot.account_id,)).items[0]
        self.assertEqual((later.status, later.current_quantity), ("calculated", RationalAmount(3)),
                         "kein „unbekannt“ nach dem Stichtag: der Tagesend-Report trägt den Bestand weiter")
        page = create_app(self.workflow, profile="test-web").test_client().get(
            f"/depot-bestand?date=2026-11-03&depot={self.depot.account_id}", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Stand CSV-Export, 2.5 Stück", page)  # Format wie die Stückspalte
        self.assertIn(f"/documents/{csv_upload.document.document_id}", page)

    def test_pdf_statement_without_entry_price_takes_it_from_previous_csv_export_with_same_quantity(self, _link):
        """Nutzerentscheidung 1. Dezember 2026: Der ING-Depotauszug (PDF) nennt keinen Einstand. Hat der letzte
        CSV-Export davor dieselbe Stückzahl und gibt es dazwischen keine Stückbuchung, gilt dessen Einstand."""
        from synthetic_pdf import make_text_pdf
        statement = ("ING-DiBa\nDepotauszug per 03.11.2026\nDirekt-Depot Nr.: 1234567890\n"
                     "{quantity} Stück BASF SE NA O.N. 50,00 EUR {value} EUR\nISIN (WKN): DE000BASF111 (BASF11)\n"
                     "Gesamtkurswert {value} EUR\nAnzahl Posten: 1\n")
        csv_upload = self._commit_accepted("depotuebersicht.csv", EXPORT.replace("03.11.2026", "01.10.2026").format(total="125").encode("utf-8"))
        self._commit_accepted("depotauszug.pdf", make_text_pdf(statement.format(quantity="2,5", value="125,00")))
        holding = self.workflow.get_depot_holdings(date(2026, 11, 3), (self.depot.account_id,)).items[0]
        self.assertEqual((holding.report_as_of, holding.purchase_value), (date(2026, 11, 3), None), "PDF ohne Einstand ist der Report")
        self.assertEqual((holding.entry_price, holding.entry_price_currency, holding.entry_price_source, holding.entry_basis_quantity,
                          holding.entry_document_id, holding.entry_basis_date),
                         (RationalAmount(40001, 1000), "EUR", "reported", RationalAmount(5, 2), csv_upload.document.document_id,
                          date(2026, 10, 1)))
        page = create_app(self.workflow, profile="test-web").test_client().get(
            f"/neu/bestand?date=2026-11-03&depot={self.depot.account_id}", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("laut CSV-Export vom 01.10.2026", page)
        self.assertIn(f"/documents/{csv_upload.document.document_id}", page)

        # Stückbuchung zwischen Export und Auszug: Einstand des Exports gilt nicht mehr, auch wenn sie sich aufhebt.
        basf = self.store.match_instrument_identifier("ISIN", "standard", "DE000BASF111")[0]
        for event_id, quantity in (("between-buy", "1"), ("between-sell", "-1")):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "BUY" if quantity == "1" else "SELL", date(2026, 10, 20)),
                (PositionInput(event_id + "-position", self.depot.account_id, date(2026, 10, 20),
                               instrument_id=basf, quantity=ExactValue(quantity)),)))
        moved = self.workflow.get_depot_holdings(date(2026, 11, 3), (self.depot.account_id,)).items[0]
        self.assertEqual((moved.entry_price, moved.entry_basis_date), (None, None))

    def test_previous_csv_export_with_other_quantity_supplies_no_entry_price(self, _link):
        from synthetic_pdf import make_text_pdf
        statement = ("ING-DiBa\nDepotauszug per 03.11.2026\nDirekt-Depot Nr.: 1234567890\n"
                     "3 Stück BASF SE NA O.N. 50,00 EUR 150,00 EUR\nISIN (WKN): DE000BASF111 (BASF11)\n"
                     "Gesamtkurswert 150,00 EUR\nAnzahl Posten: 1\n")
        self._commit_accepted("depotuebersicht.csv", EXPORT.replace("03.11.2026", "01.10.2026").format(total="125").encode("utf-8"))
        self._commit_accepted("depotauszug.pdf", make_text_pdf(statement))
        holding = self.workflow.get_depot_holdings(date(2026, 11, 3), (self.depot.account_id,)).items[0]
        self.assertEqual((holding.report_quantity, holding.entry_price, holding.entry_basis_date), (RationalAmount(3), None, None))

    def _commit_accepted(self, name, content):
        _uploaded, job, preview = self._preview(content, name=name)
        for item in preview.items:
            state = next(value for value in self.workflow.get_import_review_state(job.import_id).items
                         if value.candidate_id == item.candidate_id)
            if state.decision is None and not state.resolved and "accept" in state.allowed_actions:
                preview = self.workflow.resolve_import_item(
                    job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "commit-" + name))
        return _uploaded

    def test_export_before_same_day_bookings_counts_as_matching_and_keeps_the_day_movement(self, _link):
        """Nutzerentscheidung 28. November 2026: Zeigt ein CSV-Export genau den erwarteten Bestand ohne die Bewegungen
        des Stichtags, ist er der Stand vor den Tagesbuchungen – keine Abweichung, und der nächste Report vergleicht
        gegen den Bestand einschließlich dieser Bewegungen."""
        basf = self.store.match_instrument_identifier("ISIN", "standard", "DE000BASF111")[0]
        three = EXPORT.replace("BASF SE NA O.N.,2.5,", "BASF SE NA O.N.,3,")
        self._commit_accepted("oktober.csv", EXPORT.replace("03.11.2026", "01.10.2026").format(total="125").encode("utf-8"))
        self.store.save_event(PersistedEventInput(
            EventInput("sparplan-november", "BUY", date(2026, 11, 3)),
            (PositionInput("sparplan-november-position", self.depot.account_id, date(2026, 11, 3),
                           instrument_id=basf, quantity=ExactValue("0.5")),)))
        self._commit_accepted("november.csv", EXPORT.format(total="125").encode("utf-8"))  # 2,5 Stück: vor dem Kauf gezogen
        self._commit_accepted("dezember.csv", three.replace("03.11.2026", "01.12.2026").format(total="125").encode("utf-8"))
        november = self.workflow.get_depot_holdings(date(2026, 11, 3), (self.depot.account_id,)).items[0]
        self.assertEqual((november.report_quantity, november.expected_from_previous_report, november.report_difference,
                          november.current_quantity), (RationalAmount(5, 2), RationalAmount(5, 2), RationalAmount(0), RationalAmount(3)))
        december = self.workflow.get_depot_holdings(date(2026, 12, 1), (self.depot.account_id,)).items[0]
        self.assertEqual((december.expected_from_previous_report, december.report_difference), (RationalAmount(3), RationalAmount(0)))

    def test_export_before_day_bookings_matches_even_when_an_end_of_day_report_exists_the_same_day(self, _link):
        """Gruppe 2 der comdirect-Abweichungen (29. November 2026): Report vom Tagesende, CSV-Export und Sparplankauf am
        selben Tag. Der Report enthält den Kauf, der Export noch nicht – der Export wird gegen den Stand vor den
        Tagesbuchungen abgeglichen, der Report gegen den Stand danach; keiner von beiden ist eine Abweichung."""
        from synthetic_pdf import make_text_pdf
        basf = self.store.match_instrument_identifier("ISIN", "standard", "DE000BASF111")[0]
        self._commit_accepted("oktober.csv", EXPORT.replace("03.11.2026", "01.10.2026").format(total="125").encode("utf-8"))
        self.store.save_event(PersistedEventInput(
            EventInput("sparplan-november", "BUY", date(2026, 11, 3)),
            (PositionInput("sparplan-november-position", self.depot.account_id, date(2026, 11, 3),
                           instrument_id=basf, quantity=ExactValue("0.5")),)))
        statement = ("ING-DiBa\nDepotauszug per 03.11.2026\nDirekt-Depot Nr.: 1234567890\n"
                     "3 Stück BASF SE NA O.N. 50,00 EUR 150,00 EUR\nISIN (WKN): DE000BASF111 (BASF11)\n"
                     "Gesamtkurswert 150,00 EUR\nAnzahl Posten: 1\n")
        self._commit_accepted("depotauszug.pdf", make_text_pdf(statement))
        self._commit_accepted("november.csv", EXPORT.format(total="125").encode("utf-8"))  # 2,5 Stück: vor dem Kauf gezogen
        connection = self.store.connect()
        try:
            rows = dict(connection.execute(
                "SELECT d.media_type,r.expected_quantity_decimal FROM depot_report_reconciliations r "
                "JOIN depot_report_snapshots s ON s.report_id=r.report_id JOIN documents d ON d.document_id=s.document_id "
                "WHERE s.as_of='2026-11-03'").fetchall())
        finally:
            connection.close()
        self.assertEqual(rows, {"application/pdf": "3", "text/csv": "2.5"})
        november = self.workflow.get_depot_holdings(date(2026, 11, 3), (self.depot.account_id,)).items[0]
        self.assertEqual((november.report_quantity, november.report_difference), (RationalAmount(3), RationalAmount(0)))

    def test_reimport_with_reordered_positions_enriches_prices_by_parser_position_id(self, _link):
        self.store.save_instrument(InstrumentInput("SAP SE", "stock", isin="DE0007164600"), None)
        lines = EXPORT.format(total="275").splitlines()
        total_index = next(index for index, line in enumerate(lines) if line.startswith(",,,,,Depot-Gesamtwert,"))
        lines.insert(total_index, "DE0007164600,SAP SE,1,Stück,120,EUR,120,EUR,150,EUR,21:29 Uhr,Direkthandel,150,EUR,30,EUR,0.2")
        lines[total_index + 1] = lines[total_index + 1].replace(",100,EUR", ",220,EUR").replace(",25,EUR,0.25", ",55,EUR,0.2")
        content = ("\r\n".join(lines) + "\r\n").encode("utf-8")
        first_upload, first_job, first_preview = self._preview(content, "reordered.csv")
        self.workflow.commit_import(CommitImport(first_job.import_id, first_preview.revision, "reorder-first"))
        connection = self.store.connect()
        try:
            connection.execute("UPDATE depot_report_positions SET price_decimal=NULL,price_date=NULL,price_currency=NULL")
            connection.commit()
        finally:
            connection.close()

        second_upload, second_job, second_preview = self._preview(content, "reordered.csv")
        self.assertEqual(first_upload.document.document_id, second_upload.document.document_id)
        report_item = next(item for item in second_preview.items if item.report_snapshot is not None)
        reordered = replace(report_item, report_snapshot=replace(
            report_item.report_snapshot, positions=tuple(reversed(report_item.report_snapshot.positions))))
        updated_preview = replace(second_preview, items=tuple(
            reordered if item.candidate_id == report_item.candidate_id else item for item in second_preview.items))
        from portman_v10.infrastructure.preview_codec import encode_preview
        self.store.replace_import_preview_items(second_job.import_id, second_preview.revision, encode_preview(updated_preview))
        second_preview = self.workflow.get_import_preview(second_job.import_id)
        self.workflow.commit_import(CommitImport(second_job.import_id, second_preview.revision, "reorder-second"))

        holdings = self.workflow.get_depot_holdings(date(2026, 11, 3), (self.depot.account_id,)).items
        basf_id = self.store.match_instrument_identifier("ISIN", "standard", "DE000BASF111")[0]
        sap_id = self.store.match_instrument_identifier("ISIN", "standard", "DE0007164600")[0]
        by_id = {holding.instrument_id: holding.price.text for holding in holdings}
        self.assertEqual((by_id[basf_id], by_id[sap_id]), ("50", "150"))

    def test_web_accepts_csv_upload_and_shows_original_as_text(self, _link):
        client = create_app(self.workflow, profile="test-web").test_client()
        token = re.search(r'name="_csrf_token" value="([^"]+)"', client.get("/", base_url=BASE_URL).get_data(as_text=True)).group(1)
        response = client.post("/imports", base_url=BASE_URL, headers={"Origin": BASE_URL}, content_type="multipart/form-data",
                               data={"_csrf_token": token, "pdf": (BytesIO(EXPORT.format(total="125").encode("utf-8")), "depot.csv")})
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        job = self.workflow.wait(response.headers["Location"].rsplit("/", 1)[-1], 10)
        document_id = self.workflow.get_import_document_results(job.job_id)[0].document_id
        original = client.get(f"/documents/{document_id}", base_url=BASE_URL)
        self.assertEqual(original.mimetype, "text/plain")
        self.assertIn("Depotnummer,1234567890", original.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
