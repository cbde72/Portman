"""Jahressummen-Abgleich (19.12.2026): Einzelzeilen der Erträgnisaufstellung und Kette der Jahresstände im Steuerjahr.

Synthetische Konten und Beträge; keine echten Depot- oder Kontodaten."""
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.sqlite_store import SQLiteStore


class AnnualTaxReconciliationTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = SQLiteStore(Path(temp.name) / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("Musterdepot", "position", "depot", "musterbank",
                                             identifiers=(AccountIdentifier("depot_number", "musterbank", "111"),)), None)
        connection = self.store.connect()
        try:
            self.depot = connection.execute("SELECT account_id FROM accounts").fetchone()[0]
            with connection:
                connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) "
                                   "VALUES('imp','2026-01-01T00:00:00','committed',1)")
                connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                                   "VALUES('doc','" + "0" * 64 + "','beleg.pdf','beleg.pdf','2026-01-01T00:00:00')")
        finally:
            connection.close()

    def _execute(self, sql, params):
        connection = self.store.connect()
        try:
            with connection:
                connection.execute(sql, params)
        finally:
            connection.close()

    def _next(self):
        self._count = getattr(self, "_count", 0) + 1
        return self._count

    def _itemized(self, reference, kind, day, amount):
        self._execute(
            "INSERT INTO import_contributions(contribution_id,import_id,account_id,document_id,source_kind,target_type,field_name,"
            "action,value_text,created_at,source_evidence_ids_json) VALUES(?,?,?,?,'import','account',?,'set',?,"
            "'2026-01-01T00:00:00','[]')",
            (f"{reference}{kind}{self._next()}", "imp", self.depot, "doc", "itemized_tax_information:" + reference,
             json.dumps({"kind": kind, "date": day, "amount": amount, "instrument_id": None})))

    def _state(self, key, day, before, after):
        values = {}
        for side, (other, tax) in (("before", before), ("after", after)):
            values.update({f"other_balance_{side}": other, f"stock_balance_{side}": "0", f"capital_gains_tax_{side}": tax,
                           f"solidarity_surcharge_{side}": "0", f"church_tax_{side}": "0",
                           f"credited_foreign_tax_{side}": "0"})
        self._execute("INSERT INTO tax_year_states(state_id,import_id,document_id,source_event_key,tax_account_id,tax_year,as_of,"
                      "currency,values_json,evidence_ids_json,created_at) VALUES(?,?,?,?,?,2017,?,'EUR',?,'[]',"
                      "'2026-01-01T00:00:00')", (key, "imp", "doc", key, self.depot, day, json.dumps(values)))

    def test_advance_and_correction_rows_count_once_and_dividends_do_not(self):
        self._itemized("1/1", "ADVANCE", "2017-01-02", "1.50")
        self._itemized("1/1", "ADVANCE", "2017-01-02", "1.50")
        self._itemized("2/1", "CORRECTION", "2017-05-01", "-0.20")
        self._itemized("3/1", "DIVIDEND", "2017-06-01", "9")
        self._itemized("4/1", "ADVANCE", "2018-01-02", "7")
        overview = self.store.get_tax_year_overview(2017, None)
        totals = {(t.component_type, t.subtype): t.amount for t in overview.totals}
        self.assertEqual(totals[("advance_detail", "assessment_basis")].text, "1.5")
        self.assertEqual(totals[("other", "assessment_basis")].text, "-0.2")

    def test_state_chain_separates_documented_changes_from_gaps(self):
        connection = self.store.connect()
        try:
            self._state("a", "2017-02-01", ("0", "0"), ("10", "2"))
            self._state("b", "2017-06-01", ("12", "2"), ("20", "3"))  # 2 ohne eigene Steuermitteilung davor
            gaps = {gap.key: gap for gap in SQLiteStore._tax_state_gaps(connection, 2017, (self.depot,))}
        finally:
            connection.close()
        income = gaps["income"]
        self.assertEqual((income.final, income.documented, income.gaps, income.first_gap_before),
                         (R(20), R(18), 1, date(2017, 6, 1)))
        self.assertEqual((gaps["capital_gains_tax"].final, gaps["capital_gains_tax"].documented), (R(3), R(3)))


if __name__ == "__main__":
    unittest.main()
