"""V10-492: Konto einer Steuermitteilung ohne Depotnummer – Nachauswertung, Datenstand und mehrere Depots."""
import re
import unittest
from datetime import date
from unittest.mock import patch

import test_import_workflow as base
from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ExemptionOrderInput, ImportStart, TaxSubjectInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.result_store import ResultStore

HEAD = "comdirect\nKundennr. /BLZ Bezeichnung\nMax Muster\nMusterweg 1\n12345 Musterstadt\n----\n1234567\n200 411 33\n"
NOTICE = base.ImportWorkflowTests._TAX_0108_NOTICE.replace("comdirect\nDepotnummer: 123456\n", HEAD)
OLD_PARSER = patch("portman_parsers.plugins.comdirect.TAX_CUSTOMER", re.compile("(?!x)x"))  # Stand vor 0.71.1: Kundennummer unbeachtet


class TaxNoticeAccountTests(unittest.TestCase):
    _upload = base.ImportWorkflowTests._upload
    _income_with_attribution = base.ImportWorkflowTests._income_with_attribution
    _ready_preview = base.ImportWorkflowTests._ready_preview

    def setUp(self):
        base.ImportWorkflowTests.setUp(self)
        with self.store.transaction() as connection:
            connection.execute("UPDATE account_identifiers SET value='1234567' WHERE account_id=? AND identifier_type='depot_number'",
                               (self.depot.account_id,))
        self.subject = self.store.save_tax_subject(TaxSubjectInput(
            "comdirect", "Muster", (self.depot.account_id, self.cash.account_id), None, no_church_tax=True)).tax_subject_id
        self.store.save_exemption_order(ExemptionOrderInput(self.subject, 2026, date(2026, 1, 1), None, ExactValue("200"), None))

    def _import(self, name):
        upload = self._upload(NOTICE, name)
        job = self.workflow.wait(self.workflow.start_import(ImportStart((upload.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        return self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))

    def _reparse(self):
        self.workflow.start_reparse()
        return dict(self.workflow.wait_reparse(60).counts)

    def _values(self, sql):
        connection = self.store.connect()
        try:
            return [row[0] for row in connection.execute(sql)]
        finally:
            connection.close()

    def test_reparse_assigns_both_tables_and_renews_stored_results(self):
        self.workflow.results = ResultStore(self.root / "rechenstand.sqlite")
        with OLD_PARSER:
            self._import("alt.pdf")
        available = lambda: self.workflow.get_tax_analysis(2026, None).orders[0].available  # noqa: E731
        self.assertIsNone(available())
        revision, = self._values("SELECT data_revision FROM app_state")
        counts = self._reparse()
        self.assertEqual(counts["Jahresstände einem Konto zugeordnet"], 1)
        self.assertEqual(self._values("SELECT tax_account_id FROM tax_year_states"), [self.depot.account_id])
        self.assertEqual(self._values("SELECT depot_account_id FROM loss_offset_statements"), [self.depot.account_id])
        self.assertEqual(str(available().display(2)), "177.42", "gespeichertes Ergebnis gilt nach der Zuordnung nicht mehr")
        after, = self._values("SELECT data_revision FROM app_state")
        self.assertGreater(after, revision)
        counts = self._reparse()
        self.assertNotIn("Jahresstände einem Konto zugeordnet", counts)
        self.assertEqual(self._values("SELECT data_revision FROM app_state"), [after], "zweiter Lauf ändert nichts")

    def test_reparse_keeps_a_known_loss_account(self):
        self._import("neu.pdf")
        other = self.store.save_account(AccountInput("Anderes Depot", "position", "depot", "comdirect"), None).account_id
        with self.store.transaction() as connection:
            connection.execute("UPDATE loss_offset_statements SET depot_account_id=?", (other,))
            connection.execute("UPDATE tax_year_states SET tax_account_id=?", (other,))
        self._reparse()
        self.assertEqual(self._values("SELECT depot_account_id FROM loss_offset_statements"), [other])
        self.assertEqual(self._values("SELECT tax_account_id FROM tax_year_states"), [other])

    def _two_depots(self, *incomes):
        second = self.store.save_account(AccountInput("comdirect Depot 2", "position", "depot", "comdirect", identifiers=(
            AccountIdentifier("depot_number", "comdirect", "123456701"),)), None).account_id
        _upload, seed, _preview = self._ready_preview(name="seed.pdf")
        for event_id, first, amount in incomes:
            self._income_with_attribution(event_id, date(2026, 2, 18), self.depot.account_id if first else second, seed.import_id)
            with self.store.transaction() as connection:
                connection.execute("UPDATE positions SET amount_decimal=? WHERE event_id=?", (amount, event_id))
        return self._import("zwei.pdf").linked_event_ids

    def test_customer_number_does_not_prove_one_of_several_depots(self):
        self.assertEqual(self._two_depots(("ertrag-a", True, "7"), ("ertrag-b", False, "28.55")), ("ertrag-b",))

    def test_exact_amount_in_the_only_income_is_enough(self):
        self.assertEqual(self._two_depots(("ertrag-b", False, "28.55")), ("ertrag-b",))

    def test_ambiguous_amount_stays_open(self):
        self.assertEqual(self._two_depots(("ertrag-a", True, "28.55"), ("ertrag-b", False, "28.55")), ())


if __name__ == "__main__":
    unittest.main()
