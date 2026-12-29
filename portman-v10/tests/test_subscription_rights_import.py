"""Parserauftrag 4.53: ING-Bezugsrechte aus Kapitalerhöhung – Einbuchung und wertlose Ausbuchung als Stückbewegung.

Synthetische Belege; keine echten Depot- oder Kontonummern.
"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ImportStart,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ISIN = "DE0007164600"
RIGHTS_IN = """Wertpapier Eingang
nachstehende Wertpapiere haben wir Ihrem Depot gutgeschrieben:
Nominale / Stück Wertpapier-Informationen Schlusstag Auftragsnummer
30,00 Stück 26.06.2026 0012345678Muster AG
Inhaber-Bezugsrechte
ISIN (WKN): DE0007164600 (716400)
Fälligkeit: 10.07.2026
Girosammelverwahrung
Wir haben Ihnen Bezugsrechte für die laufende Kapitalerhöhung
eingebucht.
Direkt-Depot Nr.: 8000000001
Datum: 30.06.2026
ING-DiBa AG
"""
RIGHTS_OUT = RIGHTS_IN.replace("Wertpapier Eingang", "Wertpapier Ausgang").replace("26.06.2026 0012345678", "17.07.2026 0012345679").replace(
    "Wir haben Ihnen Bezugsrechte für die laufende Kapitalerhöhung\neingebucht.",
    "Für Ihre nicht ausgeübten Bezugsrechte wurde kein Erlös gezahlt. Wir\nhaben Ihren Bestand deshalb wertlos ausgebucht.")
SPLIT_NOTICE = RIGHTS_IN.replace("Inhaber-Bezugsrechte", "Inhaber-Aktien o.N.").replace(
    "Wir haben Ihnen Bezugsrechte für die laufende Kapitalerhöhung\neingebucht.", "Die Gesellschaft hat einen Aktiensplit durchgeführt.")


class SubscriptionRightsImportTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput(
            "ING Depot", "position", "depot", "ING", identifiers=(AccountIdentifier("depot_number", "ing", "8000000001"),)), None)
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _import(self, text, name, request_id):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        item, = preview.items
        if item.conflicts or item.review_status not in {"complete_candidate", "information"}:
            return item, None
        if item.review_status == "complete_candidate":
            self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision),
                                              preview.revision)
            preview = self.workflow.get_import_preview(job.import_id)
        return item, self.workflow.commit_import(CommitImport(job.import_id, preview.revision, request_id))

    def _rows(self, sql, *args):
        connection = self.store.connect()
        try:
            return [tuple(row) for row in connection.execute(sql, args)]
        finally:
            connection.close()

    def test_rights_are_booked_in_and_out_without_lot_or_sale(self):
        item, report = self._import(RIGHTS_IN, "rights-in.pdf", "rights-in")
        self.assertEqual((item.kind, item.review_status, item.instrument_resolution), ("RIGHTS_ALLOCATION", "complete_candidate", "will_create"))
        self.assertEqual(len(report.created_event_ids), 1)
        self.assertEqual(len(report.created_instrument_ids), 1)
        instrument = report.created_instrument_ids[0]

        item, report = self._import(RIGHTS_OUT, "rights-out.pdf", "rights-out")
        self.assertEqual((item.kind, item.review_status), ("RIGHTS_EXPIRY", "complete_candidate"))
        self.assertEqual(len(report.created_event_ids), 1)

        self.assertEqual(self._rows("SELECT e.kind,e.booking_date,e.bank_reference,p.account_id,p.instrument_id,p.quantity_decimal,p.amount_decimal "
                                    "FROM events e JOIN positions p ON p.event_id=e.event_id ORDER BY e.booking_date"),
                         [("RIGHTS_ALLOCATION", "2026-06-26", "0012345678", self.depot.account_id, instrument, "30", None),
                          ("RIGHTS_EXPIRY", "2026-07-17", "0012345679", self.depot.account_id, instrument, "-30", None)])
        # Keine belegten Anschaffungskosten und kein Erlös: keine Tranche, keine Verkaufszuordnung, kein Geld.
        self.assertEqual(self._rows("SELECT count(*) FROM acquisition_lots")[0][0], 0)
        self.assertEqual(self._rows("SELECT count(*) FROM sale_lot_allocations")[0][0], 0)
        self.assertEqual(self._rows("SELECT count(*) FROM positions WHERE instrument_id IS NULL")[0][0], 0)

    def test_repeated_import_is_a_duplicate_and_other_notice_stays_information(self):
        self._import(RIGHTS_IN, "rights-in.pdf", "rights-in")
        item, report = self._import(RIGHTS_IN.replace("Datum: 30.06.2026", "Datum: 01.07.2026"), "rights-in-copy.pdf", "rights-in-copy")
        self.assertEqual([conflict.code.value for conflict in item.conflicts], ["POSSIBLE_DUPLICATE"])
        self.assertIsNone(report)
        self.assertEqual(self._rows("SELECT count(*) FROM events")[0][0], 1)

        item, _report = self._import(SPLIT_NOTICE.replace("0012345678", "0012345670"), "split.pdf", "split")
        self.assertEqual(item.review_status, "information")
        self.assertEqual(self._rows("SELECT count(*) FROM instruments")[0][0], 1)


if __name__ == "__main__":
    unittest.main()
