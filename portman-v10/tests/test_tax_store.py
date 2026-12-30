import hashlib
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path

from portman_v10.application.contracts import (
    ApplicationError, ErrorCode, ExecuteRollback, ExemptionOrderInput, RollbackSelection,
    TaxConsumptionInput, TaxSubjectInput,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.sqlite_store import SQLiteStore


class TaxStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="portman-v10-tax-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = SQLiteStore(self.root / "tax.sqlite")
        self.store.migrate()
        with self.store.transaction() as connection:
            for account_id in ("giro-a", "depot-a", "giro-b"):
                connection.execute(
                    "INSERT INTO accounts(account_id,name,kind,subtype,institution,currency,active,revision) VALUES(?,?, 'cash','checking','Bank A','EUR',1,1)",
                    (account_id, account_id),
                )
            for index in range(1, 5):
                content = f"synthetic tax source {index}".encode()
                connection.execute(
                    "INSERT INTO documents(document_id,sha256,original_name,relative_path,media_type,imported_at) VALUES(?,?,?,?,?,?)",
                    (f"tax-doc-{index}", hashlib.sha256(content).hexdigest(), f"tax-{index}.pdf", f"documents/{index}.pdf", "application/pdf", "2026-01-01T00:00:00+00:00"),
                )

    def _subject(self):
        return self.store.save_tax_subject(TaxSubjectInput("comdirect:owner-a", "Person A", ("giro-a", "depot-a"), None))

    def test_bank_remaining_contradicting_individual_consumption_is_incomplete_fnz_followup(self):
        """FNZ-Folge (11.12.2026): Bankstand „verbleibend“ (Verlustverrechnung) ist „Verfügbar laut Bank“; passt
        Auftrag − Einzelverbräuche bis zu seinem Stichtag nicht dazu, fehlt ein Beleg und das Jahr ist nicht vollständig."""
        import json

        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None))
        for event_id, day, used in (("use-1", date(2026, 3, 1), "100"), ("use-2", date(2026, 8, 1), "50")):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "DIVIDEND", day),
                (PositionInput(f"{event_id}-cash", "giro-a", day, currency="EUR", amount=ExactValue("10")),),
                components=(ComponentInput(f"{event_id}-0", "other", ExactValue(used), "EUR", "exemption_order_used", ()),)))

        def bank_state(record, as_of, remaining):
            with self.store.transaction() as connection:
                connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES(?,?,'committed',1)",
                                   (f"imp-{record}", "2026-01-01T00:00:00+00:00"))
                connection.execute(
                    "INSERT INTO loss_offset_statements(record_id,import_id,document_id,statement_id,bank,source,tax_year,as_of,"
                    "depot_account_id,currency,pots_json,taxes_json,evidence_ids_json,created_at) VALUES(?,?,?,?,'fnz','LOSS_OFFSET',2026,?,"
                    "'depot-a','EUR',?,'[]','[]','2026-01-01T00:00:00+00:00')",
                    (record, f"imp-{record}", "tax-doc-1", record, as_of,
                     json.dumps([{"pot": "EXEMPTION_REMAINING", "before": None, "after": remaining}])))

        bank_state("state-1", "2026-06-30", "900")
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026, date(2026, 12, 31))
        self.assertEqual((summary.bank_available, summary.bank_as_of, summary.completeness),
                         (ExactValue("900"), date(2026, 6, 30), "complete"), "1000 − 100 bis 30.06. = 900 wie laut Bank")
        bank_state("state-2", "2026-09-30", "800")
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026, date(2026, 12, 31))
        self.assertEqual((summary.bank_available, summary.completeness), (ExactValue("800"), "incomplete"),
                         "laut Bank 200 verbraucht, belegt nur 150")
        # V10-453: frei ist der Bankstand abzüglich späterer Verbräuche, nicht der errechnete Rest von 850
        self.assertEqual((summary.free, summary.free_as_of), (ExactValue("800"), date(2026, 9, 30)))

        def use(event_id, day, used):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "DIVIDEND", day),
                (PositionInput(f"{event_id}-cash", "giro-a", day, currency="EUR", amount=ExactValue("10")),),
                components=(ComponentInput(f"{event_id}-0", "other", ExactValue(used) if used else None, "EUR", "exemption_order_used", ()),)))

        def free():
            return self.store.get_tax_summary(subject.tax_subject_id, 2026, date(2026, 12, 31)).free
        use("use-3", date(2026, 10, 1), "300")
        self.assertEqual(free(), ExactValue("500"))
        use("use-4", date(2026, 10, 2), "600")
        self.assertEqual(free(), ExactValue("0"), "nie negativ")
        use("use-5", date(2026, 10, 3), None)
        self.assertIsNone(free(), "ein unbekannter späterer Verbrauch macht den Rest unbekannt")
        bank_state("state-3", "2026-10-31", "20")
        self.assertEqual(free(), ExactValue("20"), "der neuere Bankstand enthält ihn schon")

    def test_manual_loss_pot_opening_persists_and_rejects_stale_revision(self):
        from portman_v10.application.contracts import LossPotOpeningInput
        subject = self._subject()
        with self.store.transaction() as connection:
            revision = connection.execute("SELECT data_revision FROM app_state").fetchone()[0]
        value = LossPotOpeningInput("Bank A", subject.tax_subject_id, "OTHER_LOSSES", 2026,
                                    date(2026, 1, 2), ExactValue("12.34"), "tax-doc-1", 0, revision)
        saved = self.store.save_loss_pot_opening(value)
        self.assertEqual(self.store.list_loss_pot_openings(2026), (saved,))
        self.assertEqual(saved.amount, ExactValue("12.34"))
        with self.assertRaises(ApplicationError) as stale:
            self.store.save_loss_pot_opening(value)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_unknown_gross_placeholder_on_sale_does_not_make_income_incomplete(self):
        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        day = date(2026, 3, 1)
        for event_id, kind, gross in (("sale", "SELL", None), ("income", "DIVIDEND", "10")):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, kind, day),
                (PositionInput(f"{event_id}-cash", "giro-a", day, currency="EUR", amount=ExactValue("9")),),
                components=(ComponentInput(f"{event_id}-gross", "other", ExactValue(gross) if gross else None, "EUR", "gross_income", ()),
                            ComponentInput(f"{event_id}-tax", "tax", ExactValue("1"), "EUR", "CAPITAL_GAINS_TAX", ()))))
        total = next(item for item in self.store.get_tax_year_overview(2026).totals if item.subtype == "gross_income")
        self.assertEqual((total.amount, total.count, total.completeness), (ExactValue("10"), 1, "complete"))
        row = self.store.get_tax_by_instrument(2026).rows[0]
        self.assertEqual(next(item.count for item in row.totals if item.subtype == "gross_income"), 1)

    def test_creditable_foreign_tax_is_derived_from_the_notice_state_c2(self):
        """comdirect C2 (11.12.2026): ohne eigene Zeile aus dem Jahresstand der Mitteilung (Δangerechnet − ΔTopf, Topf negativ
        geführt), als abgeleitet gekennzeichnet; ohne eindeutigen Stand bleibt sie unbekannt."""
        import json

        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        subject = self._subject()
        states = {"tax-doc-1": ("-1.00", "-3.50", "0.00", "0.00"),   # 2,50 neu im Topf
                  "tax-doc-2": ("-3.50", "-1.50", "0.00", "2.75"),   # 2,00 aus dem Topf angerechnet, 0,75 neu angerechnet
                  "tax-doc-3": None}                                  # kein Stand → unbekannt
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('imp-c2','2026-01-01T00:00:00+00:00','committed',1)")
        for index, (document_id, state) in enumerate(states.items(), start=1):
            event_id = f"div-{index}"
            day = date(2026, index, 15)
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "DIVIDEND", day),
                (PositionInput(f"{event_id}-cash", "giro-a", day, currency="EUR", amount=ExactValue("10")),),
                components=(ComponentInput(f"{event_id}-0", "other", None, "EUR", "creditable_foreign_tax", ()),)))
            with self.store.transaction() as connection:
                connection.execute("INSERT INTO event_documents(event_id,document_id,source_role) VALUES(?,?,'primary')", (event_id, document_id))
                if state:
                    keys = ("creditable_foreign_tax_before", "creditable_foreign_tax_after", "credited_foreign_tax_before",
                            "credited_foreign_tax_after")
                    connection.execute(
                        "INSERT INTO tax_year_states(state_id,import_id,document_id,source_event_key,tax_account_id,tax_year,as_of,currency,"
                        "values_json,created_at) VALUES(?, 'imp-c2', ?, 'k', 'giro-a', 2026, ?, 'EUR', ?, '2026-01-01T00:00:00+00:00')",
                        (f"state-{index}", document_id, day.isoformat(), json.dumps(dict(zip(keys, state)))))
        overview = self.store.get_tax_year_overview(2026, subject.tax_subject_id)
        by_event = {notice.event_id: {(value.subtype): value for value in notice.components} for notice in overview.notices}
        self.assertEqual((by_event["div-1"]["creditable_foreign_tax"].amount, by_event["div-1"]["creditable_foreign_tax"].derived),
                         (ExactValue("2.5"), True))
        self.assertEqual(by_event["div-2"]["creditable_foreign_tax"].amount, ExactValue("0.75"))
        self.assertIsNone(by_event["div-3"]["creditable_foreign_tax"].amount)
        total, = [value for value in overview.totals if value.subtype == "creditable_foreign_tax"]
        self.assertEqual((total.amount, total.completeness), (ExactValue("3.25"), "incomplete"))

    def test_used_exemption_despite_zero_order_is_a_check_b5(self):
        """Baader B5 (11.12.2026): ganzjähriger 0-€-Auftrag und ein Beleg mit Verbrauch > 0 → eigener Prüfhinweis."""
        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        subject = self._subject()
        for event_id, used in (("zero-1", "0"), ("zero-2", "4.2")):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "DIVIDEND", date(2026, 3, 1)),
                (PositionInput(f"{event_id}-cash", "giro-a", date(2026, 3, 1), currency="EUR", amount=ExactValue("10")),),
                components=(ComponentInput(f"{event_id}-0", "other", ExactValue(used), "EUR", "exemption_order_used", ()),)))
        self.assertEqual([check for check in self.store.get_tax_year_overview(2026, subject.tax_subject_id).checks
                          if check.kind == "zero_order_used"], [], "ohne Auftrag kein Hinweis")
        self.store.save_exemption_order(ExemptionOrderInput(subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("0"), None))
        check, = [check for check in self.store.get_tax_year_overview(2026, subject.tax_subject_id).checks
                  if check.kind == "zero_order_used"]
        self.assertEqual((check.event_id, check.as_of), ("zero-2", date(2026, 3, 1)))
        self.assertIn("4.2 €", check.message)
        self.assertFalse([check for check in self.store.get_tax_year_overview(2026).checks if check.kind == "zero_order_used"],
                         "nur mit gewähltem Steuerbezug")

    def test_reversed_original_settlement_is_not_counted(self):
        """Baader-Neuabrechnung (12.12.2026): Original und Neuabrechnung sind per Storno verknüpft aufgehoben, nur die
        Endabrechnung zählt – Steuern und Ertrag nicht doppelt."""
        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        subject = self._subject()

        def event(event_id, day, kind, amount, *components):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, kind, day),
                (PositionInput(f"{event_id}-cash", "giro-a", day, currency="EUR", amount=ExactValue(amount)),),
                components=tuple(ComponentInput(f"{event_id}-{index}", kind_, ExactValue(value), "EUR", subtype, ())
                                 for index, (kind_, subtype, value) in enumerate(components))))

        event("orig", date(2026, 2, 16), "DIVIDEND", "0.78", ("tax", "WITHHOLDING_TAX", "0.14"), ("other", "gross_income", "0.92"))
        event("redo", date(2026, 2, 26), "DIVIDEND", "0.54", ("tax", "CAPITAL_GAINS_TAX", "0.23"), ("tax", "WITHHOLDING_TAX", "0.14"),
              ("other", "gross_income", "0.92"))
        event("final", date(2026, 4, 4), "DIVIDEND", "0.68", ("tax", "CAPITAL_GAINS_TAX", "0.09"), ("tax", "WITHHOLDING_TAX", "0.14"),
              ("other", "gross_income", "0.92"))
        event("storno-orig", date(2026, 2, 26), "CASH_BOOKING", "-0.78")
        event("storno-redo", date(2026, 4, 4), "CASH_BOOKING", "-0.54")
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('rev-import','2026-01-01','committed',1)")
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,media_type,imported_at) "
                               "VALUES('rev-doc',?,'storno.pdf','documents/cc/storno.pdf','application/pdf','now')", ("c" * 64,))
            for link, original, cash in (("l1", "orig", "storno-orig"), ("l2", "redo", "storno-redo")):
                connection.execute("INSERT INTO dividend_reversal_links(link_id,import_id,candidate_id,document_id,original_event_id,"
                                   "cash_event_id,source_evidence_ids_json,created_at) VALUES(?, 'rev-import', ?, 'rev-doc', ?, ?, '[]', 'now')",
                                   (link, link, original, cash))
        overview = self.store.get_tax_year_overview(2026, subject.tax_subject_id)
        totals = {(value.component_type, value.subtype): value.amount for value in overview.totals}
        self.assertEqual((totals[("tax", "CAPITAL_GAINS_TAX")], totals[("tax", "WITHHOLDING_TAX")], totals[("other", "gross_income")]),
                         (ExactValue("0.09"), ExactValue("0.14"), ExactValue("0.92")))

    def test_tax_year_overview_sums_exactly_per_subject_and_keeps_missing_values_unknown(self):
        """V10-129: Summen je Steuerjahr und Steuerbezug; fehlende Einzelwerte machen die Summe unvollständig, nie 0."""
        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        subject = self._subject()

        def event(event_id, day, account_id, *components):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "DIVIDEND", day),
                (PositionInput(f"{event_id}-cash", account_id, day, currency="EUR", amount=ExactValue("10")),),
                components=tuple(ComponentInput(f"{event_id}-{index}", kind, amount, "EUR", subtype, ())
                                 for index, (kind, subtype, amount) in enumerate(components))))

        event("tax-a1", date(2026, 3, 1), "giro-a", ("tax", "CAPITAL_GAINS_TAX", ExactValue("3.82")),
              ("tax", "SOLIDARITY_SURCHARGE", ExactValue("0.21")), ("other", "exemption_order_used", None),
              ("gross", "gross_amount", ExactValue("15.29")))
        event("tax-a2", date(2026, 5, 1), "giro-a", ("tax", "CAPITAL_GAINS_TAX", ExactValue("1")),
              ("other", "exemption_order_used", ExactValue("5")))
        event("tax-b", date(2026, 6, 1), "giro-b", ("tax", "CAPITAL_GAINS_TAX", ExactValue("9")))
        event("tax-a-old", date(2025, 12, 31), "giro-a", ("tax", "CAPITAL_GAINS_TAX", ExactValue("7")))
        event("no-tax", date(2026, 7, 1), "giro-a", ("fee", "provision", ExactValue("1")))

        overview = self.store.get_tax_year_overview(2026, subject.tax_subject_id)
        totals = {(value.component_type, value.subtype): value for value in overview.totals}
        self.assertEqual((totals[("tax", "CAPITAL_GAINS_TAX")].amount, totals[("tax", "CAPITAL_GAINS_TAX")].count,
                          totals[("tax", "CAPITAL_GAINS_TAX")].completeness), (ExactValue("4.82"), 2, "complete"))
        self.assertEqual((totals[("other", "exemption_order_used")].amount, totals[("other", "exemption_order_used")].completeness),
                         (ExactValue("5"), "incomplete"), "fehlender Einzelwert wird nicht als 0 gezählt")
        self.assertEqual(totals[("gross", "gross_amount")].amount, ExactValue("15.29"))
        self.assertEqual([value.event_id for value in overview.notices], ["tax-a1", "tax-a2"], "nur Steuerbelege des Bezugs und Jahres")
        # Monatsansicht: Monat des Zuflusses; fehlender Einzelwert bleibt unbekannt (nie 0), Bruttobestandteil „gross“ nicht enthalten.
        months = {entry.month: {(value.component_type, value.subtype): value for value in entry.totals} for entry in overview.months}
        self.assertEqual(sorted(months), [3, 5])
        self.assertEqual((months[3][("tax", "CAPITAL_GAINS_TAX")].amount, months[5][("tax", "CAPITAL_GAINS_TAX")].amount),
                         (ExactValue("3.82"), ExactValue("1")))
        self.assertEqual((months[3][("other", "exemption_order_used")].amount, months[3][("other", "exemption_order_used")].completeness),
                         (None, "unknown"))
        self.assertEqual(months[5][("other", "exemption_order_used")].amount, ExactValue("5"))
        self.assertNotIn(("gross", "gross_amount"), months[3])

        everything = self.store.get_tax_year_overview(2026)
        self.assertEqual({(value.component_type, value.subtype): value.amount for value in everything.totals}[("tax", "CAPITAL_GAINS_TAX")],
                         ExactValue("13.82"))
        limited = self.store.get_tax_year_overview(2026, limit=1)
        self.assertEqual((len(limited.notices), limited.truncated), (1, True))
        self.assertEqual({(value.component_type, value.subtype): value.count for value in limited.totals}[("tax", "CAPITAL_GAINS_TAX")], 3,
                         "Summen laufen über alle Treffer, nicht nur die angezeigten")
        with self.assertRaises(ApplicationError) as missing:
            self.store.get_tax_year_overview(2026, "unknown-subject")
        self.assertEqual(missing.exception.code, ErrorCode.NOT_FOUND)
        with self.assertRaises(ApplicationError):
            self.store.get_tax_year_overview(1800)

    def test_tax_by_instrument_groups_single_multiple_and_without_instrument_exactly(self):
        """V10-230 Stufe 3: Steuern je Wertpapier aus denselben Belegen wie die Jahresübersicht; mehrere Wertpapiere und
        Vorgänge ohne Wertpapier werden nicht aufgeteilt, sondern getrennt ausgewiesen; fehlende Werte bleiben unbekannt."""
        import json
        from portman_v10.application.contracts import InstrumentInput
        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        subject = self._subject()
        fund = self.store.save_instrument(InstrumentInput("Fonds A", "ETF"), None).instrument_id
        share = self.store.save_instrument(InstrumentInput("Aktie B", "stock"), None).instrument_id
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO accounts(account_id,name,kind,subtype,institution,currency,active,revision) "
                               "VALUES('depot-p','depot-p','position','depot','Bank A',NULL,1,1)")

        def event(event_id, day, account_id, instruments, *components):
            positions = (PositionInput(f"{event_id}-cash", account_id, day, currency="EUR", amount=ExactValue("10")),
                         *(PositionInput(f"{event_id}-{item}", "depot-p", day, instrument_id=item, quantity=ExactValue("0"))
                           for item in instruments))
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "DIVIDEND", day), positions,
                components=tuple(ComponentInput(f"{event_id}-{index}", kind, amount, "EUR", subtype, ())
                                 for index, (kind, subtype, amount) in enumerate(components))))

        event("fund-1", date(2026, 3, 1), "giro-a", (fund,), ("tax", "CAPITAL_GAINS_TAX", ExactValue("3.82")),
              ("tax", "SOLIDARITY_SURCHARGE", ExactValue("0.21")))
        event("fund-2", date(2026, 9, 1), "giro-a", (fund,), ("tax", "CAPITAL_GAINS_TAX", ExactValue("1.18")),
              ("tax", "SOLIDARITY_SURCHARGE", None))
        event("share-1", date(2026, 4, 1), "giro-a", (share,), ("tax", "CAPITAL_GAINS_TAX", ExactValue("-2")))
        event("both", date(2026, 5, 1), "giro-a", (fund, share), ("tax", "CAPITAL_GAINS_TAX", ExactValue("4")))
        event("interest", date(2026, 6, 1), "giro-a", (), ("tax", "CAPITAL_GAINS_TAX", ExactValue("0.5")))
        event("other-bank", date(2026, 6, 2), "giro-b", (share,), ("tax", "CAPITAL_GAINS_TAX", ExactValue("9")))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('imp-adv','2027-01-05','committed',1)")
            connection.execute(
                "INSERT INTO instrument_tax_notices(notice_id,import_id,candidate_id,document_id,notice_kind,instrument_id,depot_account_id,"
                "tax_year,accrual_date,components_json,created_at) VALUES('adv-1','imp-adv','c1','tax-doc-1','ADVANCE_TAX',?,'depot-a',2026,"
                "'2026-01-02',?,'2027-01-05')",
                (fund, json.dumps([{"category": "tax", "kind": "CAPITAL_GAINS_TAX", "amount": "6.39", "currency": "EUR"},
                                   {"category": "detail", "kind": "partial_exemption_rate", "amount": "0.3", "currency": None}])))

        result = self.store.get_tax_by_instrument(2026, subject.tax_subject_id)
        rows = {(row.group, row.instrument_id): row for row in result.rows}
        self.assertEqual(list(rows), [("instrument", min(fund, share)), ("instrument", max(fund, share)),
                                      ("multiple", None), ("none", None)])

        def totals(row):
            return {(value.component_type, value.subtype): (value.amount, value.count, value.completeness) for value in row.totals}
        fund_row = rows[("instrument", fund)]
        self.assertEqual((fund_row.notice_count, fund_row.advance_count), (2, 1))
        self.assertEqual(totals(fund_row)[("tax", "CAPITAL_GAINS_TAX")], (ExactValue("5"), 2, "complete"))
        self.assertEqual(totals(fund_row)[("tax", "SOLIDARITY_SURCHARGE")], (ExactValue("0.21"), 2, "incomplete"),
                         "fehlender Soli wird nicht als 0 gezählt")
        self.assertEqual(totals(fund_row)[("advance_tax", "CAPITAL_GAINS_TAX")], (ExactValue("6.39"), 1, "complete"))
        self.assertNotIn(("advance_detail", "partial_exemption_rate"), totals(fund_row), "Quote ist kein Betrag")
        self.assertEqual(totals(rows[("instrument", share)])[("tax", "CAPITAL_GAINS_TAX")][0], ExactValue("-2"), "Erstattung")
        self.assertEqual(totals(rows[("multiple", None)])[("tax", "CAPITAL_GAINS_TAX")][0], ExactValue("4"))
        self.assertEqual(totals(rows[("none", None)])[("tax", "CAPITAL_GAINS_TAX")][0], ExactValue("0.5"))
        # Gegenprobe: Summe aller Zeilen = Jahresübersicht desselben Steuerbezugs (ohne Vorabpauschalen-Steuer).
        overview = self.store.get_tax_year_overview(2026, subject.tax_subject_id)
        expected = {(value.component_type, value.subtype): value.amount for value in overview.totals}[("tax", "CAPITAL_GAINS_TAX")]
        from portman_v10.domain.values import sum_decimal_text
        self.assertEqual(ExactValue(sum_decimal_text([totals(row)[("tax", "CAPITAL_GAINS_TAX")][0].text for row in result.rows])), expected)
        everything = self.store.get_tax_by_instrument(2026)
        self.assertEqual(totals({(row.group, row.instrument_id): row for row in everything.rows}[("instrument", share)])
                         [("tax", "CAPITAL_GAINS_TAX")][0], ExactValue("7"), "ohne Steuerbezug alle Konten: −2 + 9")
        self.assertEqual(self.store.get_tax_by_instrument(2025).rows, ())
        with self.assertRaises(ApplicationError) as missing:
            self.store.get_tax_by_instrument(2026, "unknown-subject")
        self.assertEqual(missing.exception.code, ErrorCode.NOT_FOUND)
        with self.assertRaises(ApplicationError):
            self.store.get_tax_by_instrument(1800)

    def test_subject_without_church_tax_turns_missing_church_tax_into_zero(self):
        """Nutzerentscheidung 20.11.2026: „keine Kirchensteuerpflicht“ am Steuerbezug → fehlende KiSt gilt als 0, nur dort."""
        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        subject = self.store.save_tax_subject(TaxSubjectInput("ing:owner-a", "Person A", ("giro-a",), None, no_church_tax=True))
        self.assertTrue(self.store.get_tax_subject(subject.tax_subject_id).no_church_tax)
        self.assertTrue(self.store.list_tax_subjects().items[0].no_church_tax)

        def event(event_id, account_id, *components):
            day = date(2026, 3, 1)
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "DIVIDEND", day),
                (PositionInput(f"{event_id}-cash", account_id, day, currency="EUR", amount=ExactValue("10")),),
                components=tuple(ComponentInput(f"{event_id}-{index}", kind, amount, "EUR", subtype, ())
                                 for index, (kind, subtype, amount) in enumerate(components))))

        event("kist-none", "giro-a", ("tax", "CAPITAL_GAINS_TAX", ExactValue("0")))
        event("kist-stated", "giro-a", ("tax", "CHURCH_TAX", ExactValue("0.3")))
        event("kist-other-bank", "giro-b", ("tax", "CAPITAL_GAINS_TAX", ExactValue("1")))
        event("kist-no-kapst", "giro-a", ("other", "taxable_amount", ExactValue("10")))
        notices = {item.event_id: {(value.component_type, value.subtype): value.amount for value in item.components}
                   for item in self.store.get_tax_year_overview(2026).notices}
        self.assertEqual(notices["kist-none"][("tax", "CHURCH_TAX")], ExactValue("0"))
        self.assertEqual(notices["kist-stated"][("tax", "CHURCH_TAX")], ExactValue("0.3"), "belegter Wert bleibt")
        self.assertNotIn(("tax", "CHURCH_TAX"), notices["kist-other-bank"], "anderer Bezug: weiter unbekannt")
        self.assertNotIn(("tax", "CHURCH_TAX"), notices["kist-no-kapst"], "Prüfbefund B10: nur neben KapSt")
        derived = {item.event_id: [value.derived for value in item.components if value.subtype == "CHURCH_TAX"]
                   for item in self.store.get_tax_year_overview(2026).notices}
        self.assertEqual((derived["kist-none"], derived["kist-stated"]), ([True], [False]), "abgeleitet gekennzeichnet")
        updated = self.store.save_tax_subject(TaxSubjectInput("ing:owner-a", "Person A", ("giro-a",), subject.revision,
                                                              subject.tax_subject_id, no_church_tax=False))
        self.assertFalse(updated.no_church_tax)
        notices = {item.event_id: {(value.component_type, value.subtype) for value in item.components}
                   for item in self.store.get_tax_year_overview(2026).notices}
        self.assertNotIn(("tax", "CHURCH_TAX"), notices["kist-none"])

    def _bank_state(self, state_id, document, as_of, before, after, cgt=("0", "0")):
        import json
        with self.store.transaction() as connection:
            connection.execute("INSERT OR IGNORE INTO imports(import_id,started_at,status,preview_revision) VALUES('state-import','2026-01-01','committed',1)")
            values = {f"{key}_{side}": "0" for key in ("capital_gains_tax", "solidarity_surcharge", "church_tax", "credited_foreign_tax",
                                                     "stock_balance", "other_balance", "creditable_foreign_tax") for side in ("before", "after")}
            values.update({"exemption_available_before": before, "exemption_available_after": after,
                           "capital_gains_tax_before": cgt[0], "capital_gains_tax_after": cgt[1]})
            connection.execute(
                "INSERT INTO tax_year_states(state_id,import_id,document_id,source_event_key,tax_account_id,tax_year,as_of,currency,values_json,created_at) "
                "VALUES(?, 'state-import', ?, ?, 'depot-a', 2026, ?, 'EUR', ?, ?)",
                (state_id, document, state_id, as_of, json.dumps(values), f"2026-11-13T00:00:0{state_id[-1]}"))

    def test_exemption_from_bank_year_state_and_gap_check(self):
        """V10-148: verfügbar laut Bank (letzte Mitteilung), verbraucht = Auftrag − verfügbar; Lücke zwischen Mitteilungen gemeldet,
        gleicher Tag in ungünstiger Reihenfolge ohne Fehlalarm."""
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None))
        self._bank_state("s1", "tax-doc-1", "2026-02-18", "1000", "980.02")
        # gleicher Tag: s3 vor s2 eingefügt, Kette s2 → s3 schließt trotzdem
        self._bank_state("s3", "tax-doc-3", "2026-03-15", "970.02", "960.02")
        self._bank_state("s2", "tax-doc-2", "2026-03-15", "980.02", "970.02")
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual((summary.available, summary.used, summary.completeness, summary.bank_as_of),
                         (ExactValue("960.02"), ExactValue("39.98"), "complete", date(2026, 3, 15)))
        overview = self.store.get_tax_year_overview(2026, subject.tax_subject_id)
        self.assertEqual((overview.checks, overview.checked_states), ((), 3), "lückenlos, Reihenfolge am selben Tag selbst gefunden")

        self._bank_state("s4", "tax-doc-4", "2026-06-15", "940.02", "930.02")
        checks = self.store.get_tax_year_overview(2026, subject.tax_subject_id).checks
        self.assertEqual([check.kind for check in checks], ["gap"])
        self.assertIn("(Differenz -20)", checks[0].message)
        self.assertEqual(checks[0].document_ids, ("tax-doc-3", "tax-doc-4"))

    def test_changed_exemption_order_is_no_missing_notice(self):
        """V10-486: Rückwirkend geänderter Freistellungsauftrag (Stand zum 2. Januar, gebucht im Dezember) erstattet Steuer.
        Er setzt die Kette fort; ohne ihn bleibt die Lücke, und eine andere Abweichung vom Freibetrag bleibt gemeldet."""
        subject = self._subject()
        self._bank_state("s1", "tax-doc-1", "2026-12-10", "0", "0", cgt=("10", "30"))
        self._bank_state("s2", "tax-doc-2", "2026-12-11", "0", "0", cgt=("15", "20"))
        checks = self.store.get_tax_year_overview(2026, subject.tax_subject_id).checks
        self.assertEqual([check.kind for check in checks], ["gap"])
        self._bank_state("s3", "tax-doc-3", "2026-01-02", "60", "0", cgt=("30", "15"))
        overview = self.store.get_tax_year_overview(2026, subject.tax_subject_id)
        self.assertEqual((overview.checks, overview.checked_states), ((), 3))
        self._bank_state("s4", "tax-doc-4", "2026-12-15", "5", "0", cgt=("20", "25"))
        self.assertEqual([check.kind for check in self.store.get_tax_year_overview(2026, subject.tax_subject_id).checks], ["gap"])

    def test_year_state_without_account_is_assigned_by_a_later_reading(self):
        from types import SimpleNamespace
        from portman_v10.application.contracts import PreviewComponent

        self._bank_state("s1", "tax-doc-1", "2026-12-10", "0", "0")

        def read(account):
            with self.store.transaction() as connection:
                component = PreviewComponent("tax_state", "capital_gains_tax_after", ExactValue("7"), "EUR", "explanatory", False,
                                             "s1", 2026, account, (), date(2026, 12, 10))
                self.store._persist_tax_year_states(connection, (SimpleNamespace(document_id="tax-doc-1", components=(component,)),),
                                                    "state-import", "2026-12-30")
                return tuple(connection.execute("SELECT tax_account_id,values_json FROM tax_year_states").fetchall()[0])

        with self.store.transaction() as connection:
            connection.execute("UPDATE tax_year_states SET tax_account_id=NULL")
        self.assertIsNone(read(None)[0])
        account, values = read("depot-a")
        self.assertEqual(account, "depot-a")
        self.assertNotIn('"7"', values, "gespeicherte Werte bleiben unverändert")
        with self.store.transaction() as connection:
            other = connection.execute("SELECT account_id FROM accounts WHERE account_id<>'depot-a'").fetchone()
        if other:
            self.assertEqual(read(other[0])[0], "depot-a", "ein vorhandenes Konto bleibt")

    def test_foreign_tax_pot_chain_is_checked_like_bank_year_states(self):
        """Banken ohne kumulierte Jahresstände (Baader): Kette des Quellensteuertopfs vor/nach je Mitteilung. Beginn bei null,
        gleicher Tag in ungünstiger Reihenfolge ohne Fehlalarm, fehlende Mitteilung als Lücke mit beiden Belegen."""
        import json

        subject = self._subject()
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('pot-import','2026-01-01','committed',1)")

        def pot(record, document, as_of, before, after):
            with self.store.transaction() as connection:
                connection.execute(
                    "INSERT INTO loss_offset_statements(record_id,import_id,document_id,statement_id,bank,source,tax_year,as_of,"
                    "depot_account_id,currency,pots_json,taxes_json,evidence_ids_json,created_at) VALUES(?,'pot-import',?,?,'bank-a',"
                    "'TAX_NOTICE_STATE',2026,?,'depot-a','EUR',?,'[]','[]',?)",
                    (record, document, record, as_of, json.dumps([{"pot": "CREDITED_FOREIGN_TAX", "before": before, "after": after}]),
                     f"2026-11-13T00:00:0{record[-1]}"))

        pot("p1", "tax-doc-1", "2026-02-09", "0.00", "0.87")
        pot("p3", "tax-doc-3", "2026-03-15", "1.20", "1.50")
        pot("p2", "tax-doc-2", "2026-03-15", "0.87", "1.20")
        overview = self.store.get_tax_year_overview(2026, subject.tax_subject_id)
        self.assertEqual((overview.checks, overview.checked_states), ((), 3))

        pot("p4", "tax-doc-4", "2026-06-15", "1.90", "2.10")
        checks = self.store.get_tax_year_overview(2026, subject.tax_subject_id).checks
        self.assertEqual([check.kind for check in checks], ["gap"])
        self.assertIn("Quellensteuertopf zwischen den Mitteilungen vom 2026-03-15 und 2026-06-15", checks[0].message)
        self.assertIn("(Differenz 0.4)", checks[0].message)
        self.assertEqual(checks[0].document_ids, ("tax-doc-3", "tax-doc-4"))
        other = self.store.save_tax_subject(TaxSubjectInput("bank-b:owner-b", "Person B", ("giro-b",), None))
        self.assertEqual(self.store.get_tax_year_overview(2026, other.tax_subject_id).checked_states, 0, "nur Mitteilungen des Steuerbezugs")

    def test_state_gap_explained_by_interest_closing_without_notice(self):
        """V10-148: Zinsabschluss steht nur im Finanzreport. Entspricht seine Kapitalertragsteuer genau der Veränderung zwischen zwei
        Mitteilungen, ist die Lücke erklärt (Hinweis „Erklärt“, keine Abweichung); ein anderer Steuerbetrag bleibt eine Lücke."""
        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        subject = self._subject()
        self._bank_state("s1", "tax-doc-1", "2026-03-16", "0", "0", cgt=("10", "20"))
        self._bank_state("s2", "tax-doc-2", "2026-04-15", "0", "0", cgt=("25", "30"))

        def closing(event_id, tax):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "CASH_BOOKING", date(2026, 3, 31), original_text="Abschluss Zinsen"),
                (PositionInput(f"{event_id}-cash", "giro-a", date(2026, 3, 31), currency="EUR", amount=ExactValue("12")),),
                components=(ComponentInput(f"{event_id}-tax", "tax", ExactValue(tax), "EUR", "CAPITAL_GAINS_TAX", ()),)))

        closing("closing-other", "4")
        self.assertEqual([check.kind for check in self.store.get_tax_year_overview(2026, subject.tax_subject_id).checks], ["gap"])
        closing("closing-match", "5")
        checks = self.store.get_tax_year_overview(2026, subject.tax_subject_id).checks
        self.assertEqual([(check.kind, check.event_id) for check in checks], [("explained", "closing-match")])

    def test_booking_check_compares_credit_with_gross_minus_withheld(self):
        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        subject = self._subject()
        for event_id, credit in (("credit-ok", "7"), ("credit-off", "6.5")):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "DIVIDEND", date(2026, 7, 1)),
                (PositionInput(f"{event_id}-cash", "giro-a", date(2026, 7, 1), currency="EUR", amount=ExactValue(credit)),),
                components=(ComponentInput(f"{event_id}-gross", "other", ExactValue("8"), "EUR", "gross_income", ()),
                            ComponentInput(f"{event_id}-withheld", "other", ExactValue("1"), "EUR", "actually_withheld_tax", ()),
                            ComponentInput(f"{event_id}-tax", "tax", ExactValue("1"), "EUR", "CAPITAL_GAINS_TAX", ()))))
        checks = self.store.get_tax_year_overview(2026, subject.tax_subject_id).checks
        self.assertEqual([(check.kind, check.event_id) for check in checks], [("booking_mismatch", "credit-off")])

    def test_tax_subjects_keep_owners_separate_and_revision_account_mapping(self):
        first = self._subject()
        second = self.store.save_tax_subject(TaxSubjectInput("comdirect:owner-a", "Person B", ("giro-b",), None))
        self.assertNotEqual(first.tax_subject_id, second.tax_subject_id)
        self.assertEqual(self.store.get_tax_subject(first.tax_subject_id).account_ids, ("depot-a", "giro-a"))
        updated = self.store.save_tax_subject(TaxSubjectInput(
            first.bank_owner_context, first.owner_label, ("giro-a",), first.revision, first.tax_subject_id,
        ))
        self.assertEqual(updated.revision, 2)
        self.assertEqual(updated.account_ids, ("giro-a",))
        with self.assertRaises(ApplicationError) as stale:
            self.store.save_tax_subject(TaxSubjectInput(
                first.bank_owner_context, first.owner_label, ("giro-a",), first.revision, first.tax_subject_id,
            ))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_list_tax_subjects_pages_stably_with_shared_accounts_and_revision(self):
        first = self._subject()
        second = self.store.save_tax_subject(TaxSubjectInput("zbank-b:owner-b", "Person B", ("giro-a", "giro-b"), None))
        page = self.store.list_tax_subjects(limit=1)
        self.assertEqual(page.items[0].tax_subject_id, first.tax_subject_id)
        self.assertEqual(page.items[0].account_ids, ("depot-a", "giro-a"))
        self.assertIsNotNone(page.next_cursor)
        following = self.store.list_tax_subjects(cursor=page.next_cursor, limit=1)
        self.assertEqual(following.items[0].tax_subject_id, second.tax_subject_id)
        self.assertEqual(following.items[0].account_ids, ("giro-a", "giro-b"))
        self.assertEqual(following.data_revision, page.data_revision)
        self.store.save_tax_subject(TaxSubjectInput("bank-c:owner-c", "Person C", ("giro-b",), None))
        with self.assertRaises(ApplicationError) as stale:
            self.store.list_tax_subjects(cursor=page.next_cursor, limit=1)
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_manual_tax_changes_are_audited_and_import_facts_keep_import_origin(self):
        subject = self._subject()
        first_subject_change = self.store.list_audit_changes("tax_subject", subject.tax_subject_id)
        self.assertEqual(first_subject_change.items[0].operation, "create")
        self.assertIn('"owner_label":"Person A"', first_subject_change.items[0].after_json)
        updated_subject = self.store.save_tax_subject(TaxSubjectInput(
            subject.bank_owner_context, "Person A neu", ("giro-a",), subject.revision, subject.tax_subject_id,
        ))
        subject_changes = self.store.list_audit_changes("tax_subject", subject.tax_subject_id)
        self.assertEqual(len(subject_changes.items), 2)
        self.assertEqual(subject_changes.items[0].operation, "update")
        self.assertIn('"owner_label":"Person A"', subject_changes.items[0].before_json)

        order = self.store.save_exemption_order(ExemptionOrderInput(
            updated_subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.store.save_exemption_order(ExemptionOrderInput(
            updated_subject.tax_subject_id, 2026, date(2026, 7, 1), None, ExactValue("750"), order.revision,
        ))
        order_changes = self.store.list_audit_changes("exemption_order", f"{subject.tax_subject_id}:2026")
        self.assertEqual([item.operation for item in order_changes.items], ["update", "create"])
        self.assertIn('"amount":"1000"', order_changes.items[0].before_json)

        manual_fact = TaxConsumptionInput(subject.tax_subject_id, 2026, ExactValue("15"), "individual", date(2026, 4, 1),
                                          "complete", "manual-tax-fact", ("tax-doc-1",))
        self.store.save_tax_consumption(manual_fact)
        self.store.save_tax_consumption(manual_fact)
        manual_changes = self.store.list_audit_changes("tax_consumption")
        self.assertEqual(len(manual_changes.items), 1)
        self.assertEqual(manual_changes.items[0].operation, "create")

        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('audit-tax-import','2026-06-01T00:00:00+00:00','committed',1)")
        imported_fact = TaxConsumptionInput(subject.tax_subject_id, 2026, ExactValue("20"), "individual", date(2026, 5, 1),
                                            "complete", "imported-tax-fact", ("tax-doc-2",), "audit-tax-import")
        self.store.save_tax_consumption(imported_fact)
        self.assertEqual(len(self.store.list_audit_changes("tax_consumption").items), 1)

    def test_negative_individual_consumption_returns_exemption_and_cumulative_stays_non_negative(self):
        """Nutzerentscheidung 14. November 2026: belegte Rückgabe (Verlust aus fiktivem Fondsverkauf) senkt den Verbrauch."""
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(subject.tax_subject_id, 2018, date(2018, 1, 1), None, ExactValue("801"), None))
        self.store.save_tax_consumption(TaxConsumptionInput(subject.tax_subject_id, 2018, ExactValue("-82.47"), "individual", date(2018, 1, 31),
                                                            "complete", "refund-only", ("tax-doc-1",)))
        refund_only = self.store.get_tax_summary(subject.tax_subject_id, 2018)
        self.assertEqual(refund_only.used.text, "-82.47")
        self.assertIsNone(refund_only.available)  # vorheriger Verbrauch fehlt: kein erfundener Restbetrag
        self.assertEqual(refund_only.completeness, "incomplete")
        self.store.save_tax_consumption(TaxConsumptionInput(subject.tax_subject_id, 2018, ExactValue("200"), "individual", date(2018, 1, 15),
                                                            "complete", "earlier-use", ("tax-doc-2",)))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2018)
        self.assertEqual(summary.used.text, "117.53")
        self.assertEqual(summary.available.text, "683.47")
        self.assertEqual(summary.completeness, "complete")
        with self.assertRaises(ValueError):
            TaxConsumptionInput(subject.tax_subject_id, 2018, ExactValue("-1"), "cumulative", date(2018, 2, 1), "complete", "bad", ("tax-doc-1",))

    def test_order_history_is_effective_by_date_and_data_revisioned(self):
        subject = self._subject()
        first = self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        second = self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 7, 1), None, ExactValue("750"), first.revision,
        ))
        june = self.store.get_tax_summary(subject.tax_subject_id, 2026, date(2026, 6, 30))
        december = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual((june.order.amount, june.order.revision), (ExactValue("1000"), 1))
        self.assertEqual((december.order.amount, december.order.revision), (ExactValue("750"), 2))
        self.assertGreater(december.data_revision, june.data_revision - 2)
        self.assertEqual(second.revision, 2)
        with self.assertRaises(ApplicationError) as stale:
            self.store.save_exemption_order(ExemptionOrderInput(
                subject.tax_subject_id, 2026, date(2026, 8, 1), None, ExactValue("500"), first.revision,
            ))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_latest_order_revision_is_readable_after_its_validity_ends(self):
        subject = self._subject()
        first = self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), date(2026, 6, 30), ExactValue("1000"), None,
        ))
        second = self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 7, 1), date(2026, 9, 30), ExactValue("750"), first.revision,
        ))
        revision_before_read = self.store.get_tax_summary(subject.tax_subject_id, 2026).data_revision
        self.assertIsNone(self.store.get_tax_summary(subject.tax_subject_id, 2026).order)
        latest = self.store.get_latest_exemption_order(subject.tax_subject_id, 2026)
        self.assertEqual(latest, second)
        self.assertEqual(self.store.get_tax_summary(subject.tax_subject_id, 2026).data_revision, revision_before_read)
        updated = self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 10, 1), None, ExactValue("500"), latest.revision,
        ))
        self.assertEqual(updated.revision, 3)
        self.assertIsNone(self.store.get_latest_exemption_order(subject.tax_subject_id, 2027))
        with self.assertRaises(ApplicationError) as invalid_year:
            self.store.get_latest_exemption_order(subject.tax_subject_id, 1899)
        self.assertEqual(invalid_year.exception.code, ErrorCode.VALIDATION_ERROR)
        with self.assertRaises(ApplicationError) as missing_subject:
            self.store.get_latest_exemption_order("missing", 2026)
        self.assertEqual(missing_subject.exception.code, ErrorCode.NOT_FOUND)

    def test_summary_combines_individuals_after_cumulative_without_double_counting(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        facts = (
            ("event-a", "individual", "100", date(2026, 3, 1), "tax-doc-1"),
            ("event-b", "individual", "50", date(2026, 5, 1), "tax-doc-2"),
            ("event-b", "individual", "50", date(2026, 5, 1), "tax-doc-3"),
            ("midyear", "cumulative", "120", date(2026, 6, 30), "tax-doc-4"),
            ("event-c", "individual", "20", date(2026, 8, 1), "tax-doc-1"),
        )
        for event_key, meaning, amount, as_of, document_id in facts:
            self.store.save_tax_consumption(TaxConsumptionInput(
                subject.tax_subject_id, 2026, ExactValue(amount), meaning, as_of, "complete",
                event_key, (document_id,),
            ))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual(summary.used, ExactValue("140"))
        self.assertEqual(summary.available, ExactValue("860"))
        self.assertEqual(summary.source_as_of, date(2026, 8, 1))
        self.assertEqual(summary.completeness, "complete")
        self.assertEqual(len(summary.consumptions), 4)

    def test_unknown_or_conflicting_consumption_never_becomes_zero(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.store.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, None, "individual", date(2026, 4, 1), "unknown", "unknown-event", ("tax-doc-1",),
        ))
        unknown = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertIsNone(unknown.used)
        self.assertIsNone(unknown.available)
        self.assertEqual(unknown.completeness, "incomplete")

        for amount, document_id in (("30", "tax-doc-2"), ("40", "tax-doc-3")):
            self.store.save_tax_consumption(TaxConsumptionInput(
                subject.tax_subject_id, 2026, ExactValue(amount), "cumulative", date(2026, 6, 30), "complete",
                "conflicting-bank-snapshot", (document_id,),
            ))
        conflict = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertIsNone(conflict.used)
        self.assertIsNone(conflict.available)
        self.assertEqual(conflict.completeness, "incomplete")

    def test_incomplete_known_consumption_does_not_claim_remaining_allowance(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.store.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, ExactValue("125"), "individual", date(2026, 4, 1), "incomplete",
            "partial-statement", ("tax-doc-1",),
        ))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual(summary.used, ExactValue("125"))
        self.assertIsNone(summary.available)
        self.assertEqual(summary.completeness, "incomplete")

    def test_undated_individual_is_not_added_after_cumulative_baseline(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.store.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, ExactValue("30"), "individual", None, "complete",
            "undated-individual", ("tax-doc-1",),
        ))
        self.store.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, ExactValue("100"), "cumulative", date(2026, 6, 30), "complete",
            "dated-cumulative", ("tax-doc-2",),
        ))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertIsNone(summary.used)
        self.assertIsNone(summary.available)
        self.assertEqual(summary.completeness, "incomplete")

    def test_undated_consumption_is_incomplete_for_an_as_of_summary(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        self.store.save_tax_consumption(TaxConsumptionInput(
            subject.tax_subject_id, 2026, ExactValue("40"), "individual", None, "complete",
            "undated-only", ("tax-doc-1",),
        ))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026, date(2026, 6, 30))
        self.assertIsNone(summary.used)
        self.assertIsNone(summary.available)
        self.assertEqual(summary.completeness, "incomplete")

    def test_different_cumulative_values_at_same_date_do_not_pick_arbitrary_used_amount(self):
        subject = self._subject()
        self.store.save_exemption_order(ExemptionOrderInput(
            subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None,
        ))
        for key, amount, document_id in (("snapshot-a", "100", "tax-doc-1"), ("snapshot-b", "110", "tax-doc-2")):
            self.store.save_tax_consumption(TaxConsumptionInput(
                subject.tax_subject_id, 2026, ExactValue(amount), "cumulative", date(2026, 6, 30), "complete",
                key, (document_id,),
            ))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertIsNone(summary.used)
        self.assertIsNone(summary.available)
        self.assertEqual(summary.completeness, "incomplete")

    def test_rollback_removes_only_the_selected_import_source(self):
        subject = self._subject()
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('tax-import-a','2026-06-01T00:00:00+00:00','committed',1)"
            )
            connection.execute(
                "INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('tax-import-b','2026-06-02T00:00:00+00:00','committed',1)"
            )
        fact = TaxConsumptionInput(subject.tax_subject_id, 2026, ExactValue("12"), "individual", date(2026, 5, 1),
                                   "complete", "shared-tax-event", ("tax-doc-1",))
        self.store.save_tax_consumption(replace(fact, import_id="tax-import-a"))
        self.store.save_tax_consumption(replace(fact, source_document_ids=("tax-doc-2",), import_id="tax-import-b"))
        plan = self.store.preview_rollback(RollbackSelection(("tax-import-a",)))
        self.store.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "tax-rollback-a"))
        summary = self.store.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual(summary.used, ExactValue("12"))
        self.assertEqual(summary.consumptions[0].source_document_ids, ("tax-doc-2",))
