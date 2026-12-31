"""V10-492: Konto einer Steuermitteilung ohne Depotnummer – Nachauswertung, Datenstand und mehrere Depots."""
import re
import unittest
from datetime import date
from unittest.mock import Mock, patch

import test_import_workflow as base
from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, AssignDocument, CommitImport, ExemptionOrderInput, ImportStart, ReleaseDocumentAssignments, TaxSubjectInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.result_store import ResultStore
from portman_v10.infrastructure.tax_notice_depot import refresh_linked_tax_accounts

HEAD = "comdirect\nKundennr. /BLZ Bezeichnung\nMax Muster\nMusterweg 1\n12345 Musterstadt\n----\n1234567\n200 411 33\n"
NOTICE = base.ImportWorkflowTests._TAX_0108_NOTICE.replace("comdirect\nDepotnummer: 123456\n", HEAD)
TAXED = (NOTICE.replace("Kapitalertragsteuer\nEUR 0,00", "Kapitalertragsteuer\nEUR 4,00").replace("abgeführte Steuern\nEUR 0,00", "abgeführte Steuern\nEUR 4,00")
         .replace("Zu Ihren Gunsten nach Steuern:\nEUR 28,55", "Zu Ihren Gunsten nach Steuern:\nEUR 24,55"))
REDEMPTION = (HEAD + "Steuerliche Behandlung: Einlösung vom 27.01.2023\nStk. -0,999 Fonds , WKN / ISIN: 847451 / DE0008474511\n"
              "Zu Ihren Gunsten vor Steuern:\nEUR 0,18\nSteuerbemessungsgrundlage (1)\nEUR 0,18\nKapitalertragsteuer\nEUR -0,05\n"
              "Solidaritätszuschlag\nEUR 0,00\nKirchensteuer\nEUR 0,00\nabgeführte Steuern\nEUR -0,05\nZu Ihren Gunsten nach Steuern:\nEUR 0,13\n"
              "Die Gutschrift erfolgt mit Valuta 03.04.2023 auf Konto EUR mit der IBAN DE00 0000 0000 0000 0000 01")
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

    def _two_depots(self, *incomes, text=NOTICE, active=True, own_subject=False):
        second = self.second = self.store.save_account(AccountInput("comdirect Depot 2", "position", "depot", "comdirect", identifiers=(
            AccountIdentifier("depot_number", "comdirect", "123456701"),)), None).account_id
        if own_subject:
            self.other_subject = self.store.save_tax_subject(TaxSubjectInput("comdirect 2", "Muster 2", (second,), None, no_church_tax=True)).tax_subject_id
        if not active:
            with self.store.transaction() as connection:
                connection.execute("UPDATE accounts SET active=0 WHERE account_id=?", (second,))
        _upload, seed, _preview = self._ready_preview(name="seed.pdf")
        for event_id, first, amount in incomes:
            self._income_with_attribution(event_id, date(2026, 2, 18), self.depot.account_id if first else second, seed.import_id)
            with self.store.transaction() as connection:
                connection.execute("UPDATE positions SET amount_decimal=? WHERE event_id=?", (amount, event_id))
        with patch(f"{__name__}.NOTICE", text):
            return self._import("zwei.pdf").linked_event_ids

    def _owners(self):
        return (self._values("SELECT tax_account_id FROM tax_year_states"), self._values("SELECT depot_account_id FROM loss_offset_statements"),
                self._values("SELECT tax_subject_id FROM tax_consumption_statements"))

    def test_withheld_tax_is_assigned_by_the_net_amount(self):
        for active in (True, False):
            with self.subTest(active=active):
                self.setUp()
                self.assertEqual(self._two_depots(("ertrag-a", True, "24.55"), text=TAXED, active=active), ("ertrag-a",))

    def test_withheld_tax_with_another_amount_stays_open(self):
        self.assertEqual(self._two_depots(("ertrag-a", True, "24.54"), text=TAXED), ())

    def test_linked_income_decides_between_two_tax_subjects(self):
        self.assertEqual(self._two_depots(("ertrag-b", False, "28.55"), own_subject=True), ("ertrag-b",))
        self.assertEqual(self._owners(), ([self.second], [self.second], [self.other_subject]))

    def test_unproven_depot_stays_unknown_until_the_income_arrives(self):
        self.assertEqual(self._two_depots(own_subject=True), ())
        self.assertEqual(self._owners(), ([None], [None], []))
        seed, = self._values("SELECT import_id FROM imports WHERE status='committed' LIMIT 1")
        self._income_with_attribution("ertrag-b", date(2026, 2, 18), self.second, seed)
        with self.store.transaction() as connection:
            connection.execute("UPDATE positions SET amount_decimal='28.55' WHERE event_id='ertrag-b'")
            self.store._auto_assign_tax_notices(connection, ("ertrag-b",), "2026-02-19T00:00:00+01:00")
        self.assertEqual(self._owners(), ([self.second], [self.second], [self.other_subject]))

    def test_redemption_notice_needs_exactly_one_booking(self):
        """Mitteilung zur Einlösung mit Kundennummer: eine passende Buchung genügt, bei zweien bleibt sie offen."""
        for incomes, expected in (([("einl-b", False, "0.13")], ("einl-b",)), ([("einl-a", True, "0.13"), ("einl-b", False, "0.13")], ())):
            with self.subTest(len(incomes)):
                self.setUp()
                second = self.store.save_account(AccountInput("comdirect Depot 2", "position", "depot", "comdirect", identifiers=(
                    AccountIdentifier("depot_number", "comdirect", "123456701"),)), None).account_id
                _upload, seed, _preview = self._ready_preview(name="seed.pdf")
                for event_id, first, amount in incomes:
                    self._income_with_attribution(event_id, date(2023, 4, 3), self.depot.account_id if first else second, seed.import_id)
                    with self.store.transaction() as connection:
                        connection.execute("UPDATE positions SET amount_decimal=? WHERE event_id=?", (amount, event_id))
                        connection.execute("UPDATE events SET kind='REDEMPTION' WHERE event_id=?", (event_id,))
                with patch(f"{__name__}.NOTICE", REDEMPTION):
                    self.assertEqual(self._import("einloesung.pdf").linked_event_ids, expected)

    def test_one_tax_subject_for_all_depots_keeps_the_assignment(self):
        second = self.store.save_account(AccountInput("comdirect Depot 2", "position", "depot", "comdirect", identifiers=(
            AccountIdentifier("depot_number", "comdirect", "123456701"),)), None).account_id
        subject = self.store.get_tax_subject(self.subject)
        self.store.save_tax_subject(TaxSubjectInput(subject.bank_owner_context, subject.owner_label, (*subject.account_ids, second),
                                                    subject.revision, self.subject, no_church_tax=True))
        self._import("gleich.pdf")
        self.assertEqual(self._owners(), ([self.depot.account_id], [self.depot.account_id], [self.subject]))

    def test_customer_number_does_not_prove_one_of_several_depots(self):
        self.assertEqual(self._two_depots(("ertrag-a", True, "7"), ("ertrag-b", False, "28.55")), ("ertrag-b",))

    def test_exact_amount_in_the_only_income_is_enough(self):
        self.assertEqual(self._two_depots(("ertrag-b", False, "28.55")), ("ertrag-b",))

    def test_ambiguous_amount_stays_open(self):
        self.assertEqual(self._two_depots(("ertrag-a", True, "28.55"), ("ertrag-b", False, "28.55")), ())

    # --- V10-496 ----------------------------------------------------------------------------------------------------
    def _income(self, event_id, first, amount="28.55"):
        seed, = self._values("SELECT import_id FROM imports WHERE status='committed' ORDER BY started_at LIMIT 1")
        self._income_with_attribution(event_id, date(2026, 2, 18), self.depot.account_id if first else self.second, seed)
        with self.store.transaction() as connection:
            connection.execute("UPDATE positions SET amount_decimal=? WHERE event_id=?", (amount, event_id))

    def _release(self):
        ids = tuple(self._values("SELECT assignment_id FROM document_assignments WHERE status='assigned' AND kind='information'"))
        revision, = self._values("SELECT data_revision FROM app_state")
        self.store.release_document_assignments(ReleaseDocumentAssignments(revision, ids))

    def test_release_and_new_assignment_move_everything_to_the_other_depot(self):
        self._two_depots(("ertrag-b", False, "28.55"), own_subject=True)
        self._release()
        self.assertEqual(self._owners(), ([None], [None], []))
        self._income("ertrag-a", True)
        assignment, = self._values("SELECT assignment_id FROM document_assignments WHERE status='open' AND kind='information'")
        revision, = self._values("SELECT revision FROM document_assignments WHERE status='open' AND kind='information'")
        self.store.assign_document(AssignDocument(assignment, "ertrag-a", revision))
        self.assertEqual(self._owners(), ([self.depot.account_id], [self.depot.account_id], [self.subject]))

    def test_reparse_moves_old_values_instead_of_doubling_them(self):
        with patch("portman_v10.infrastructure.sqlite_store.settle_customer_items", lambda _connection, items: tuple(items)):
            self._two_depots(("ertrag-b", False, "28.55"), own_subject=True)
        self.assertEqual(self._owners()[2], [self.subject], "Altbestand: falscher Steuerbezug")
        self._reparse()
        self.assertEqual(self._owners(), ([self.second], [self.second], [self.other_subject]))
        revision = self._values("SELECT data_revision FROM app_state")
        self._reparse()
        self.assertEqual(self._values("SELECT data_revision FROM app_state"), revision, "zweiter Lauf ändert nichts")

    def test_depot_without_tax_subject_does_not_hide_the_notice(self):
        self._two_depots(active=False)
        self.assertEqual(self._owners(), ([self.depot.account_id], [self.depot.account_id], [self.subject]))

    def test_depot_found_later_reaches_the_linked_notice(self):
        self._two_depots(own_subject=True)
        self._income("ertrag-b", False)
        with self.store.transaction() as connection:
            connection.execute("UPDATE event_instrument_attributions SET depot_account_id=NULL WHERE event_id='ertrag-b'")
            self.store._auto_assign_tax_notices(connection, ("ertrag-b",), "2026-02-19T00:00:00+01:00")
        self.assertEqual(self._owners(), ([None], [None], []))
        with self.store.transaction() as connection, patch.object(type(self.store), "_attribution_depot", return_value=self.second):
            changed = self.store._refresh_open_instrument_depots(connection)
            self.assertIn("ertrag-b", changed)
            refresh_linked_tax_accounts(self.store, connection, changed, "2026-02-20T00:00:00+01:00")
        self.assertEqual(self._owners(), ([self.second], [self.second], [self.other_subject]))

    def test_same_number_in_another_currency_is_no_match(self):
        connection = Mock()
        connection.execute.return_value.fetchall.return_value = [("28.55", "USD")]
        self.assertFalse(self.store._net_credit_matches(connection, "x", "28.55", "EUR"))
        self.assertTrue(self.store._net_credit_matches(connection, "x", "28.55", "USD"))

    def test_sale_notice_needs_the_exact_net_amount(self):
        """Mitteilung zum Verkauf mit Kundennummer: eine einzelne Buchung mit anderem Betrag ist nicht ihr Ziel."""
        for amount, expected in (("500", ()), ("0.13", ("verkauf",))):
            for kind in ("SELL", "REDEMPTION"):
                with self.subTest(amount=amount, kind=kind):
                    self.setUp()
                    self._second_depot()
                    _upload, seed, _preview = self._ready_preview(name="seed.pdf")
                    self._income_with_attribution("verkauf", date(2023, 4, 3), self.second, seed.import_id)
                    with self.store.transaction() as connection:
                        connection.execute("UPDATE positions SET amount_decimal=? WHERE event_id='verkauf'", (amount,))
                        connection.execute("UPDATE events SET kind=? WHERE event_id='verkauf'", (kind,))
                    with patch(f"{__name__}.NOTICE", REDEMPTION):
                        self.assertEqual(self._import("verkauf.pdf").linked_event_ids, expected)

    def _second_depot(self):
        self.second = self.store.save_account(AccountInput("comdirect Depot 2", "position", "depot", "comdirect", identifiers=(
            AccountIdentifier("depot_number", "comdirect", "123456701"),)), None).account_id


if __name__ == "__main__":
    unittest.main()
