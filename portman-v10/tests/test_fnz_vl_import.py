"""V10-170: FNZ-VL-Depot nach Nutzerentscheidungen vom 16. November 2026 (synthetische Belege, keine echten Depotdaten).

- VL-Kauf (Arbeitgeber überweist direkt an FNZ): nur Stückzugang, keine V10-Geldposition.
- Ausschüttung mit direkter Wiederanlage: ein Ertrag mit Stückzugang, ohne Geldposition.
- Verkauf (Nutzerentscheidung 8. Dezember 2026): nur Stückabgang; die Gutschrift bucht der Konto-flex-Auszug.
"""
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ExecuteRollback, ImportStart, InstrumentInput, RollbackSelection,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

ISIN = "DE0008474511"
DEPOT = "12345678901"
HEAD = f"""FNZ Bank SE
Umsatzabrechnung für Ihr finvesto Depot bei der FNZ Bank
Depot-Nr. {DEPOT}
"""
VL_BUY = f"""Kauf 40,00 EUR mit Kursdatum 25.10.2023 in Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 30001/2023, Buchungsdatum 26.10.2023
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} 0,117702 355,0000 USD 1,0444 39,92 EUR
vermögenswirksame Leistungen
gezahlte Devisenkursmarge 0,18 EUR bei einem Mittelkurs von 1,0480 EUR/USD (im Devisenkurs enthalten)
Zahlungsbetrag aus Überweisung 40,00 EUR
Entgelte Betrag offene Forderung belasteter Betrag
ETF-Transaktionsentgelt 0,08 EUR 0,00 EUR 0,08 EUR
"""
REINVESTED = f"""Fondsertrag (Ausschüttung) mit Bestandsdatum 10.12.2025 in Depotposition {DEPOT}.02
Ref. Nr. 10001/2025, Buchungsdatum 19.12.2025
{ISIN} 5,000 0,3460 USD 1,73 USD
Zahlungsbetrag 1,73 USD
Wiederanlage des Zahlungsbetrags erfolgt in Depotposition {DEPOT}.02 mit Ref. Nr. 10002/2025
Wiederanlage Fondsertrag 1,73 USD mit Kursdatum 22.12.2025 in Depotposition {DEPOT}.02
Ref. Nr. 10002/2025, Buchungsdatum 23.12.2025
Wiederanlage Fondsertrag erfolgt aus Depotposition {DEPOT}.02 mit Ref. Nr. 10001/2025
{ISIN} 0,004193 412,5000 USD 1,73 USD
Zahlungsbetrag 1,73 USD
"""
# 4.79: Ausschüttung mit Steuertabelle und Devisenkurs (USD je EUR), danach Wiederanlage des Zahlungsbetrags.
REINVESTED_TAXED = f"""Fondsertrag (Ausschüttung) mit Bestandsdatum 10.03.2026 in Depotposition {DEPOT}.02
Ref. Nr. 10003/2026, Buchungsdatum 19.03.2026
{ISIN} 5,000 0,5960 USD 2,98 USD
Kapitalertragsteuer Solidaritätszuschlag Kirchensteuer Devisenkurs abzgl. Steuern
0,45 EUR 0,02 EUR 0,00 EUR 1,153077 0,54 USD
Zahlungsbetrag 2,44 USD
Wiederanlage des Zahlungsbetrags erfolgt in Depotposition {DEPOT}.02 mit Ref. Nr. 10004/2026
Wiederanlage Fondsertrag 2,44 USD mit Kursdatum 22.03.2026 in Depotposition {DEPOT}.02
Ref. Nr. 10004/2026, Buchungsdatum 23.03.2026
Wiederanlage Fondsertrag erfolgt aus Depotposition {DEPOT}.02 mit Ref. Nr. 10003/2026
{ISIN} 0,004000 610,0000 USD 2,44 USD
Zahlungsbetrag 2,44 USD
"""
SALE = f"""Verkauf 100,00 EUR mit Kursdatum 02.03.2026 in Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 40001/2026, Buchungsdatum 03.03.2026
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} 0,250000 400,0000 USD 1,0000 100,00 EUR
Zahlungsbetrag 100,00 EUR
"""
SMALL_SALE = f"""Verkauf 40,00 EUR mit Kursdatum 02.03.2026 in Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 40002/2026, Buchungsdatum 03.03.2026
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} 0,100000 400,0000 USD 1,0000 40,00 EUR
Zahlungsbetrag 40,00 EUR
"""
# 4.80: Anteilsverkauf zur Begleichung des VL-Vertragsentgelts (Zahlungsbetrag 0,00).
FEE_SALE = f"""Entgeltbelastung Verkauf 12,00 EUR
mit Kursdatum
05.01.2026
aus Depotposition
{DEPOT}.02
Beispielfonds
Ref. Nr. 40003/2026, Buchungsdatum 06.01.2026
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} -0,030000 400,000000 USD 1,000000 12,00 EUR
Belastete Entgelte abzgl. Entgelte
Summe
12,00 EUR
Zahlungsbetrag 0,00 EUR
Entgelte Betrag offene Forderung belasteter Betrag
VL-Vertragsentgelt inkl. 19 % USt 12,00 EUR 0,00 EUR 12,00 EUR
"""
# 4.81: Anteilsverkauf zur Belastung der Steuer auf die Vorabpauschale (Zahlungsbetrag 0,00).
ADVANCE_SALE = f"""Verkauf wegen Vorabpauschale 2,00 EUR mit Kursdatum 26.01.2026 aus Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 40004/2026, Buchungsdatum 27.01.2026
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} -0,005000 440,000000 USD 1,000000 2,20 EUR
Kapitalertragsteuer Solidaritätszuschlag Kirchensteuer abzgl. Steuern
0,20 EUR 0,00 EUR 0,00 EUR 0,20 EUR
Zahlungsbetrag Verkauf 2,00 EUR
abzgl. Steuereinbehalt 2,00 EUR
Zahlungsbetrag 0,00 EUR
"""
# 4.80: Quartalsdepotauszug mit Kauf und Fondsliquidation vor dem Bestandsabschnitt.
STATEMENT_HEAD = """FNZ Bank SE
Depotauszug für Ihr finvesto Depot bei der FNZ Bank
für den Zeitraum vom 01.01.2024 bis 31.03.2024
"""
STATEMENT_BUY = f"""Kauf 40,00 EUR mit Kursdatum 27.03.2024 in Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 30009/2024, Buchungsdatum 28.03.2024
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} 0,100000 400,000000 USD 1,000000 40,00 EUR
vermögenswirksame Leistungen
Zahlungsbetrag aus Überweisung 40,00 EUR
"""
STATEMENT_SALE = f"""Fondsliquidation Verkauf Gesamtbestand mit Kursdatum 27.03.2024 aus Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 0450000009/27032024, Buchungsdatum 28.03.2024
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} -0,100000 450,000000 USD 1,000000 45,00 EUR
Kapitalertragsteuer Solidaritätszuschlag Kirchensteuer abzgl. Steuern
1,25 EUR 0,06 EUR 0,00 EUR 1,31 EUR
Abwicklung über IBAN Institut Zahlungsbetrag
DE00123456789012345678 Beispielbank 43,69 EUR
"""
STATEMENT_TAIL = f"""Bestand Depotpositionen
Pos. Fonds Anteile Bewertungskurs zum Datum Devisenkurs Bestand
02 {ISIN} 0,100000 400,000000 USD 28.03.2024 1,000000 40,00 EUR
Beispielfonds
Depotgesamtwert 40,00 EUR
Für die im Depot verbuchten und hier ausgewiesenen Fondsanteile besteht ein Schutz.
Depotauszug-Nr. 9
Depot-Nr. {DEPOT}
"""
FLEX_STATEMENT = """FNZ Bank SE
Kontoauszug für Ihr finvesto Konto flex
Kontostand alt:
01.01.2023 10,00 EUR
Buchungstag Belegnummer Valuta Buchungstext/Zahlungsinformation Betrag Währung
02.01.2023 4711 02.01.2023 Überweisung -10,00 EUR
Kontostand neu:
02.01.2023 0,00 EUR
IBAN: DE00 1234 5678 9012 3456 78, BIC: TESTDEMMXXX
"""


class _EcbRates:
    """Kein Netz in Tests: EZB-Referenzkurs je (Währung, Stichtag) vorgegeben, sonst nicht verfügbar."""

    def __init__(self, rates=None):
        self.rates, self.requests = rates or {}, []

    def latest_reference_rate(self, currency, on_or_before):
        self.requests.append((currency, on_or_before))
        return self.rates.get((currency, on_or_before))

    def compare(self, *_args):
        from portman_v10.infrastructure.ecb_rates import EcbRateCheck
        return EcbRateCheck("unavailable")


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class FnzVlImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.flex = self.store.save_account(AccountInput(
            "Konto flex", "cash", "settlement", "FNZ Bank", "EUR",
            identifiers=(AccountIdentifier("iban", "fnz bank", "DE00123456789012345678"),)), None)
        self.depot = self.store.save_account(AccountInput(
            "FNZ Depot", "position", "depot", "FNZ Bank", reference_account_id=self.flex.account_id,
            identifiers=(AccountIdentifier("depot_number", "fnz bank", DEPOT),)), None)
        self.fund = self.store.save_instrument(InstrumentInput("Beispielfonds", "fund", isin=ISIN), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)
        self.ecb = self.workflow.parser.ecb_rate_cache = _EcbRates()

    def _preview(self, name, body):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(HEAD + body)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        review = {value.candidate_id: value for value in self.workflow.get_import_review_state(job.import_id).items}
        return job, preview, review

    def _positions(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            return connection.execute(
                "SELECT e.kind,p.account_id,p.currency,p.amount_decimal,p.quantity_decimal,p.effective_date,e.bank_reference,e.reference_context "
                "FROM positions p JOIN events e ON e.event_id=p.event_id ORDER BY e.booking_date,p.account_id").fetchall()
        finally:
            connection.close()

    def _components(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            return sorted(connection.execute("SELECT component_type,component_subtype,amount_decimal FROM event_components").fetchall())
        finally:
            connection.close()

    def _lots(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            return connection.execute(
                "SELECT account_id,original_quantity_decimal,acquired_on,original_cost_decimal,cost_currency,fee_decimal,fee_currency "
                "FROM acquisition_lots ORDER BY acquired_on").fetchall()
        finally:
            connection.close()

    def test_vl_buy_books_only_quantity_with_charged_fee_and_rolls_back(self, _link):
        job, preview, review = self._preview("vl.pdf", VL_BUY)
        (item,) = preview.items
        self.assertEqual(item.kind, "BUY")
        self.assertEqual([m.movement_type for m in item.movements], ["quantity"])
        self.assertEqual(item.movements[0].account_id, self.depot.account_id)
        self.assertEqual(item.missing_fields, ())
        self.assertEqual(review[item.candidate_id].automatic_action, "accept")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vl"))
        # Stücke zählen ab dem Kursdatum (Handelstag 25.10.), nicht ab dem Buchungsdatum 26.10.
        self.assertEqual(self._positions(), [
            ("BUY", self.depot.account_id, None, None, "0.117702", "2023-10-25", "30001/2023", f"{self.depot.account_id}#{ISIN}")])
        # Devisenkursmarge ist im Kurs enthalten: keine Gebühr der Buchung.
        self.assertEqual(self._components(), [("fee", "transaction_fee", "0.08"),
                                              ("trade_value", "price", "355"), ("trade_value", "settlement_amount", "40")])
        # Tranche ohne V10-Geldposition: Einstand = belegter Zahlungsbetrag aus Überweisung, Entgelt aus der Abrechnung.
        self.assertEqual(self._lots(), [(self.depot.account_id, "0.117702", "2023-10-25", "40", "EUR", "0.08", "EUR")])

        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-fnz-vl"))
        self.assertEqual(self._positions(), [])
        self.assertEqual(self._lots(), [])

    def test_reparse_backfills_missing_lots_once_and_rollback_removes_them(self, _link):
        # Stand vor dem 7. Dezember 2026: FNZ-Buchungen ohne Tranche.
        self.ecb.rates[("USD", date(2025, 12, 22))] = (Decimal("1.0816"), date(2025, 12, 22))
        jobs = []
        for name, body in (("vl.pdf", VL_BUY), ("wiederanlage.pdf", REINVESTED)):
            job, preview, _review = self._preview(name, body)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-" + name))
            jobs.append(job)
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            connection.execute("DELETE FROM acquisition_lots")
            connection.commit()
        finally:
            connection.close()
        expected = [(self.depot.account_id, "0.117702", "2023-10-25", "40", "EUR", "0.08", "EUR"),
                    (self.depot.account_id, "0.004193", "2025-12-23", "1.6", "EUR", "0", "EUR")]
        self.workflow.start_reparse()
        run = self.workflow.wait_reparse(30)
        self.assertEqual(run.status, "completed")
        self.assertEqual(dict(run.counts).get("Tranchen nachgetragen"), 2)
        self.assertEqual(self._lots(), expected)
        self.workflow.start_reparse()
        self.assertNotIn("Tranchen nachgetragen", dict(self.workflow.wait_reparse(30).counts))
        self.assertEqual(self._lots(), expected)
        plan = self.workflow.preview_rollback(RollbackSelection((jobs[0].import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-fnz-nachtrag"))
        self.assertEqual(self._lots(), expected[1:])

    def _activities(self):
        page = self.store.list_instrument_activities(self.fund.instrument_id, limit=50)
        return [(a.kind, a.amount.text if a.amount else None, a.currency, a.amount_source, a.fees.text if a.fees else None)
                for a in page.items]

    def test_activities_show_printed_settlement_without_cash_and_reparse_backfills_it(self, _link):
        """Nutzerauftrag 8. Dezember 2026: FNZ-Vorgänge ohne Geldposition zeigen den Zahlungsbetrag „laut Beleg“
        (Kauf belastet, Ertrag schreibt gut, Entgeltverkauf 0,00); die Nachauswertung trägt ihn bei Altbuchungen nach."""
        self.ecb.rates[("USD", date(2025, 12, 22))] = (Decimal("1.0816"), date(2025, 12, 22))
        jobs = []
        for name, body in (("vl.pdf", VL_BUY), ("wiederanlage.pdf", REINVESTED), ("entgelt.pdf", FEE_SALE)):
            job, preview, _review = self._preview(name, body)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-" + name))
            jobs.append(job)
        expected = [("SELL", "0", "EUR", "printed", "12"), ("DIVIDEND", "1.73", "USD", "printed", None),
                    ("BUY", "-40", "EUR", "printed", "0.08")]
        self.assertEqual(self._activities(), expected)
        # Stand vor dem 8. Dezember 2026: Zahlungsbetrag nicht gespeichert.
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            connection.execute("DELETE FROM import_contributions WHERE field_name IN (SELECT 'component:' || component_id "
                               "FROM event_components WHERE component_subtype='settlement_amount')")
            connection.execute("DELETE FROM event_components WHERE component_subtype='settlement_amount'")
            connection.commit()
        finally:
            connection.close()
        self.assertEqual([row[1:4] for row in self._activities()], [(None, None, None)] * 3)
        self.workflow.start_reparse()
        run = self.workflow.wait_reparse(30)
        self.assertEqual(dict(run.counts).get("Zahlungsbeträge laut Beleg ergänzt"), 3, dict(run.counts))
        self.assertEqual(self._activities(), expected)
        self.workflow.start_reparse()
        self.assertNotIn("Zahlungsbeträge laut Beleg ergänzt", dict(self.workflow.wait_reparse(30).counts))
        # Der nachgetragene Betrag gehört zum ursprünglichen Import und verschwindet mit dessen Rücknahme.
        plan = self.workflow.preview_rollback(RollbackSelection((jobs[2].import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-fnz-entgelt"))
        self.assertEqual(self._activities(), expected[1:])
        self.assertEqual([c for c in self._components() if c[1] == "settlement_amount"],
                         [("trade_value", "settlement_amount", "1.73"), ("trade_value", "settlement_amount", "40")])

    def test_balance_history_names_cause_and_basis_of_each_change_day(self, _link):
        """Nutzerauftrag 8. Dezember 2026: Bestandsverlauf nennt je Änderungstag die Vorgänge und die Grundlage – ohne
        früheren Report nur Stückbewegungen, am Reportstichtag der Report, danach „berechnet“."""
        job, preview, _review = self._preview("vl.pdf", VL_BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vl"))
        uploaded = self.workflow.upload_document(DocumentUpload(
            "depotauszug.pdf", make_text_pdf(STATEMENT_HEAD + STATEMENT_BUY + STATEMENT_TAIL)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-depotauszug"))
        job, preview, _review = self._preview("entgelt.pdf", FEE_SALE)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-entgelt"))
        page = self.store.list_balance_history(instrument_id=self.fund.instrument_id)
        causes = [(p.as_of.isoformat(), p.event_kinds, p.report, p.basis) for p in page.items]
        report_day = [c for c in causes if c[2]]
        self.assertEqual(len(report_day), 1)
        self.assertEqual(causes[0], ("2023-10-25", ("BUY",), False, "movements"))
        self.assertIn(("2024-03-27", ("BUY",), False, "movements"), causes)
        self.assertEqual(causes[-1], ("2026-01-05", ("SELL",), False, "calculated"))
        self.assertTrue(all(c[3] == "calculated" for c in causes if c[0] > report_day[0][0]))

    def test_same_reference_in_second_document_is_not_booked_twice(self, _link):
        job, preview, _review = self._preview("vl.pdf", VL_BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vl"))
        _job, again, review = self._preview("vl-kopie.pdf", VL_BUY + "Seite 2\n")
        (item,) = again.items
        self.assertNotEqual(review[item.candidate_id].automatic_action, "accept")
        self.assertTrue(item.conflicts or item.disposition in {"existing", "complement"}, (item.disposition, item.conflicts))

    def test_sale_before_a_split_cannot_be_rolled_back(self, _link):
        """V10-504: Der Split hat nur den Rest nach dem Verkauf umgestellt; ohne den Verkauf stünden dessen Stücke zusätzlich im Depot."""
        from portman_v10.application.contracts import CapitalActionInput
        from portman_v10.domain.values import ExactValue
        jobs = []
        for name, body in (("kauf.pdf", VL_BUY.replace("0,117702", "1,000000").replace("355,0000", "41,6900")),
                           ("verkauf.pdf", SMALL_SALE.replace("0,100000", "0,400000").replace("400,0000", "100,0000"))):
            job, preview, _review = self._preview(name, body)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
            jobs.append(job.import_id)
        self.assertEqual(self.workflow.preview_rollback(RollbackSelection((jobs[1],))).unresolved_dependencies, ())
        self.workflow.apply_capital_action(CapitalActionInput(
            "split", "split", date(2026, 4, 1), self.depot.account_id, self.fund.instrument_id, self.depot.account_id,
            self.fund.instrument_id, ExactValue("0.6"), ExactValue("1.2"), "Split 1:2", self.store.check_integrity().data_revision))
        reason, = self.workflow.preview_rollback(RollbackSelection((jobs[1],))).unresolved_dependencies
        self.assertIn("am 01.04.2026 die Kapitalmaßnahme split", reason)

    def test_distribution_with_reinvestment_is_one_income_with_quantity_and_no_cash(self, _link):
        job, preview, review = self._preview("wiederanlage.pdf", REINVESTED)
        (item,) = preview.items
        self.assertEqual(item.kind, "DIVIDEND")
        self.assertEqual([(m.movement_type, m.amount.text, m.date.isoformat()) for m in item.movements],
                         [("quantity", "0.004193", "2025-12-23")])
        self.assertEqual(review[item.candidate_id].automatic_action, "accept")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-wiederanlage"))
        self.assertEqual([(row[0], row[1], row[2], row[4]) for row in self._positions()],
                         [("DIVIDEND", self.depot.account_id, None, "0.004193")])
        # Wiederangelegte Stücke: Tranche zum Wiederanlagebetrag in Belegwährung (Kurswert = Zahlungsbetrag, kein Entgelt);
        # der Betrag ist kein Ertragsbestandteil, nur der gedruckte Zahlungsbetrag (Anzeige „laut Beleg“, 8.12.2026).
        self.assertEqual(self._lots(), [(self.depot.account_id, "0.004193", "2025-12-23", "1.73", "USD", "0", "USD")])
        # Parser 0.67.1: Der Bruttoertrag der Wertpapierzeile kommt als Steuerdetail „gross_income“ hinzu (Ertrag brutto,
        # Ausschüttung für die Vorabpauschale); unbekannte Detailfelder bleiben leer, nie 0.
        self.assertEqual([row for row in self._components() if row[2] is not None],
                         [("other", "gross_income", "1.73"), ("trade_value", "settlement_amount", "1.73")])

    def test_reinvestment_without_printed_rate_takes_ecb_reference_rate_of_course_date(self, _link):
        # Nutzerentscheidung 7. Dezember 2026: Kursdatum der Wiederanlage 22.12.2025, EZB 1,0816 USD je EUR.
        self.ecb.rates[("USD", date(2025, 12, 22))] = (Decimal("1.0816"), date(2025, 12, 22))
        job, preview, _review = self._preview("wiederanlage.pdf", REINVESTED)
        (item,) = preview.items
        (rate,) = [c for c in item.components if c.category == "exchange_rate"]
        self.assertEqual((rate.kind, rate.amount.text, rate.rate_base_currency, rate.rate_quote_currency, str(rate.rate_as_of), rate.rate_type),
                         ("ecb_reference_rate", "1.0816", "EUR", "USD", "2025-12-22", "ECB_REFERENCE"))
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-wiederanlage-ezb"))
        # 1,73 USD ÷ 1,0816 = 1,5995… → 1,60 EUR.
        self.assertEqual(self._lots(), [(self.depot.account_id, "0.004193", "2025-12-23", "1.6", "EUR", "0", "EUR")])
        # Parser 0.67.1: Der Bruttoertrag der Wertpapierzeile kommt als Steuerdetail „gross_income“ hinzu (Ertrag brutto,
        # Ausschüttung für die Vorabpauschale); unbekannte Detailfelder bleiben leer, nie 0.
        self.assertEqual([row for row in self._components() if row[2] is not None],
                         [("other", "gross_income", "1.73"), ("trade_value", "settlement_amount", "1.73")])

    def test_reinvestment_with_printed_distribution_rate_gets_eur_lot(self, _link):
        job, preview, review = self._preview("wiederanlage-steuer.pdf", REINVESTED_TAXED)
        (item,) = preview.items
        self.assertEqual(review[item.candidate_id].automatic_action, "accept")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-wiederanlage-eur"))
        # 4.79: 2,44 USD ÷ 1,153077 USD/EUR = 2,1161… → 2,12 EUR (kaufmännisch auf Cent); kein Entgelt.
        self.assertEqual(self._lots(), [(self.depot.account_id, "0.004", "2026-03-23", "2.12", "EUR", "0", "EUR")])
        # Gedruckter Kurs geht vor: kein EZB-Abruf.
        self.assertEqual(self.ecb.requests, [])

    def test_one_sided_reinvestment_link_stays_blocked(self, _link):
        broken = REINVESTED.replace(f"Wiederanlage Fondsertrag erfolgt aus Depotposition {DEPOT}.02 mit Ref. Nr. 10001/2025\n", "")
        _job, preview, review = self._preview("einseitig.pdf", broken)
        self.assertEqual(sorted(item.kind for item in preview.items), ["DIVIDEND", "REINVESTMENT"])
        for item in preview.items:
            self.assertEqual(item.review_status, "needs_review")
            self.assertNotIn("accept", review[item.candidate_id].allowed_actions)

    def test_sale_is_only_a_quantity_outflow_without_cash(self, _link):
        """Nutzerentscheidung 8. Dezember 2026: Die Gutschrift bucht der Konto-flex-Auszug, nicht die Abrechnung."""
        job, preview, review = self._preview("verkauf.pdf", SALE)
        (item,) = preview.items
        self.assertEqual([m.movement_type for m in item.movements], ["quantity"])
        self.assertEqual(review[item.candidate_id].automatic_action, "accept")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-verkauf"))
        self.assertEqual([(row[1], row[2], row[3], row[4]) for row in self._positions()],
                         [(self.depot.account_id, None, None, "-0.25")])

    def _sale_allocations(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            return (connection.execute("SELECT quantity_decimal,cost_currency FROM sale_lot_allocations").fetchall(),
                    connection.execute("SELECT status FROM sale_lot_reviews").fetchall())
        finally:
            connection.close()

    def test_sale_consumes_vl_lot_fifo_and_rollback_releases_it(self, _link):
        job, preview, _review = self._preview("vl.pdf", VL_BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vl"))
        job, preview, review = self._preview("verkauf.pdf", SMALL_SALE)
        self.assertEqual(review[preview.items[0].candidate_id].automatic_action, "accept")
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-verkauf"))
        # Erlös = Bruttobetrag 40 EUR der Abrechnung; Einstand anteilig aus der 40-EUR-Tranche.
        self.assertEqual(self._sale_allocations(), ([("0.1", "EUR")], []))
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            proceeds, cost = connection.execute("SELECT proceeds_rational,cost_rational FROM sale_lot_allocations").fetchone()
        finally:
            connection.close()
        from portman_v10.domain.rational import RationalAmount
        self.assertEqual(RationalAmount.from_storage_text(proceeds), RationalAmount.from_decimal("40"))
        self.assertEqual(RationalAmount.from_storage_text(cost),
                         RationalAmount.from_decimal("40") * (RationalAmount.from_decimal("0.1") / RationalAmount.from_decimal("0.117702")))
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-fnz-verkauf"))
        self.assertEqual(self._sale_allocations(), ([], []))

    def test_reparse_allocates_existing_sale_after_backfilled_lots(self, _link):
        # Stand vor dem 7. Dezember 2026: Kauf ohne Tranche, Verkauf ohne FIFO-Zuordnung.
        for name, body in (("verkauf.pdf", SMALL_SALE), ("vl.pdf", VL_BUY)):
            job, preview, _review = self._preview(name, body)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-" + name))
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            for table in ("lot_quantity_consumptions", "sale_lot_allocations", "sale_lot_reviews", "acquisition_lots"):
                connection.execute(f"DELETE FROM {table}")
            connection.commit()
        finally:
            connection.close()
        self.workflow.start_reparse()
        counts = dict(self.workflow.wait_reparse(30).counts)
        self.assertEqual((counts.get("Tranchen nachgetragen"), counts.get("Verkäufe FIFO zugeordnet")), (1, 1))
        self.assertEqual(self._sale_allocations(), ([("0.1", "EUR")], []))
        self.workflow.start_reparse()
        self.assertNotIn("Verkäufe FIFO zugeordnet", dict(self.workflow.wait_reparse(30).counts))
        self.assertEqual(self._sale_allocations(), ([("0.1", "EUR")], []))

    def _allocation_values(self):
        from portman_v10.domain.rational import RationalAmount
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            rows = connection.execute("SELECT quantity_decimal,proceeds_rational,cost_currency FROM sale_lot_allocations").fetchall()
        finally:
            connection.close()
        return [(quantity, RationalAmount.from_storage_text(proceeds), currency) for quantity, proceeds, currency in rows]

    def test_fee_sale_removes_quantity_without_cash_and_uses_gross_as_fifo_proceeds(self, _link):
        """4.80: Anteilsverkauf zur Entgeltbelastung – Stückabgang ohne Geldposition, Entgelt als Bestandteil."""
        from portman_v10.domain.rational import RationalAmount
        job, preview, _review = self._preview("vl.pdf", VL_BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vl"))
        job, preview, review = self._preview("entgelt.pdf", FEE_SALE)
        (item,) = preview.items
        self.assertEqual((item.kind, review[item.candidate_id].automatic_action), ("SELL", "accept"))
        self.assertEqual([m.movement_type for m in item.movements], ["quantity"])
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-entgelt"))
        sale = [row for row in self._positions() if row[6] == "40003/2026"]
        self.assertEqual([(row[1], row[2], row[3], row[4]) for row in sale], [(self.depot.account_id, None, None, "-0.03")])
        self.assertIn(("fee", "vl_contract_fee", "12"), [(c[0], c[1], c[2]) for c in self._components()])
        self.assertEqual(self._allocation_values(), [("0.03", RationalAmount.from_decimal("12"), "EUR")])

    def test_advance_tax_sale_removes_quantity_without_cash_and_keeps_taxes_as_details(self, _link):
        """4.81: Verkauf wegen Vorabpauschale – Stückabgang am Kursdatum ohne Geldposition; Steuern nur als Bestandteil."""
        from portman_v10.domain.rational import RationalAmount
        job, preview, _review = self._preview("vl.pdf", VL_BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vl"))
        job, preview, review = self._preview("vorabpauschale.pdf", ADVANCE_SALE)
        (item,) = preview.items
        self.assertEqual((item.kind, review[item.candidate_id].automatic_action), ("SELL", "accept"))
        self.assertEqual([m.movement_type for m in item.movements], ["quantity"])
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vorabpauschale"))
        sale = [row for row in self._positions() if row[6] == "40004/2026"]
        self.assertEqual([(row[1], row[2], row[3], row[4], row[5]) for row in sale],
                         [(self.depot.account_id, None, None, "-0.005", "2026-01-26")])
        components = [(c[0], c[1], c[2]) for c in self._components()]
        self.assertIn(("tax", "CAPITAL_GAINS_TAX", "0.2"), components)
        self.assertIn(("tax", "TOTAL_WITHHOLDING", "2"), components)
        self.assertEqual(self._allocation_values(), [("0.005", RationalAmount.from_decimal("2.2"), "EUR")])

    def test_new_turnover_of_already_booked_document_is_accepted_and_known_lines_stay_duplicates(self, _link):
        """4.81: Ein übernommener Beleg mit Kauf liefert nach Parser-Update zusätzlich den Vorabpauschale-Verkauf.
        Der Verkauf ist neu übernehmbar, der Kauf bleibt Dublette; eine fremde Verknüpfung sperrt den Beleg weiter."""
        uploaded = self.workflow.upload_document(DocumentUpload("nr.pdf", make_text_pdf(HEAD + ADVANCE_SALE + VL_BUY)))
        document_id = uploaded.document.document_id

        def preview():
            job = self.workflow.wait(self.workflow.start_import(ImportStart((document_id,))).job_id, 30)
            return job, self.workflow.get_import_preview(job.import_id)

        job, first = preview()
        decisions = tuple(ConflictDecision(item.candidate_id, "ignore") for item in first.items if item.kind == "SELL")
        first = self.workflow.resolve_import_items(job.import_id, decisions, first.revision)
        self.workflow.commit_import(CommitImport(job.import_id, first.revision, "nur-kauf"))
        self.assertEqual([row[0] for row in self._positions()], ["BUY"])

        job, second = preview()
        review = {value.candidate_id: value for value in self.workflow.get_import_review_state(job.import_id).items}
        actions = {item.kind: (review[item.candidate_id].automatic_action, review[item.candidate_id].blocker_code)
                   for item in second.items}
        self.assertEqual(actions, {"SELL": ("accept", None), "BUY": ("link", "POSSIBLE_DUPLICATE")})
        self.workflow.commit_import(CommitImport(job.import_id, second.revision, "verkauf-nachtrag"))
        self.assertEqual(sorted(row[0] for row in self._positions()), ["BUY", "SELL"])

        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            with connection:
                connection.execute("UPDATE event_documents SET page_or_entry='alt-format' WHERE page_or_entry LIKE '%' || ? || '%'",
                                   (next(item.candidate_id.split(":")[-1] for item in second.items if item.kind == "SELL"),))
        finally:
            connection.close()
        job, third = preview()
        review = {value.candidate_id: value for value in self.workflow.get_import_review_state(job.import_id).items}
        self.assertEqual({item.kind: review[item.candidate_id].blocker_code for item in third.items},
                         {"SELL": "POSSIBLE_DUPLICATE", "BUY": "POSSIBLE_DUPLICATE"})

    def test_statement_buy_and_liquidation_are_booked_once_without_cash(self, _link):
        """4.80: Umsätze im Quartalsdepotauszug – Kauf mit Tranche, Liquidation als Stückabgang (Gutschrift bucht der
        Konto-flex-Auszug), Erlös für FIFO = Bruttobetrag 45,00; der Bestand bleibt als Report erhalten."""
        from portman_v10.domain.rational import RationalAmount
        job, preview, _review = self._preview("vl.pdf", VL_BUY)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-vl"))
        uploaded = self.workflow.upload_document(DocumentUpload(
            "depotauszug.pdf", make_text_pdf(STATEMENT_HEAD + STATEMENT_BUY + STATEMENT_SALE + STATEMENT_TAIL)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        trades = {item.kind: item for item in preview.items if item.kind in {"BUY", "SELL"}}
        self.assertEqual(set(trades), {"BUY", "SELL"})
        self.assertEqual([m.movement_type for m in trades["SELL"].movements], ["quantity"])
        self.assertNotIn("parserluecke_steuerereignis", {item.kind for item in preview.items})
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-depotauszug"))
        rows = [row for row in self._positions() if row[6] != "30001/2023"]
        self.assertEqual(sorted((row[0], row[4]) for row in rows), [("BUY", "0.1"), ("SELL", "-0.1")])
        self.assertTrue(all(row[1] == self.depot.account_id and row[3] is None for row in rows))
        self.assertEqual(self._lots()[1][1:5], ("0.1", "2024-03-27", "40", "EUR"))
        # FIFO: Der Verkauf verbraucht die ältere VL-Tranche; Erlös = Bruttobetrag 45,00 (Steuern mindern ihn nicht).
        self.assertEqual(self._allocation_values(), [("0.1", RationalAmount.from_decimal("45"), "EUR")])
        connection = sqlite3.connect(self.root / "v10.sqlite")
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM depot_report_snapshots").fetchone()[0], 1)
        finally:
            connection.close()
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-fnz-depotauszug"))
        self.assertEqual([row[6] for row in self._positions()], ["30001/2023"])
        self.assertEqual((len(self._lots()), self._sale_allocations()), (1, ([], [])))

    def test_buy_traded_on_report_day_but_booked_later_counts_after_the_report(self, _link):
        """4.81: Kauf mit Kursdatum = Stichtag, im Depot erst danach gebucht; der Depotauszug enthält ihn nicht.
        Abgleich ohne Abweichung, Bestand am Stichtag = Report + Kauf (berechnet); Nachauswertung trägt den
        Buchungstag bei Altbuchungen nach und baut den Index neu."""
        from portman_v10.domain.rational import RationalAmount

        def statement(start, end, number):
            return (f"FNZ Bank SE\nDepotauszug für Ihr finvesto Depot bei der FNZ Bank\nfür den Zeitraum vom {start} bis {end}\n"
                    "Bestand Depotpositionen\nPos. Fonds Anteile Bewertungskurs zum Datum Devisenkurs Bestand\n"
                    f"02 {ISIN} 0,500000 400,000000 USD {end} 1,000000 200,00 EUR\nBeispielfonds\n"
                    "Depotgesamtwert 200,00 EUR\nFür die im Depot verbuchten und hier ausgewiesenen Fondsanteile besteht ein Schutz.\n"
                    f"Depotauszug-Nr. {number}\nDepot-Nr. {DEPOT}\n")

        def commit(name, text):
            uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
            states = self.workflow.get_import_review_state(job.import_id).items
            self.assertTrue(all(state.resolved for state in states), [(s.candidate_id, s.blocker_code, s.blocker_message) for s in states])
            self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, name))

        late_buy = f"""Kauf 40,00 EUR mit Kursdatum 28.03.2024 in Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. 30010/2024, Buchungsdatum 03.04.2024
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} 0,100000 400,000000 USD 1,000000 40,00 EUR
vermögenswirksame Leistungen
Zahlungsbetrag aus Überweisung 40,00 EUR
"""
        commit("auszug-1.pdf", statement("01.10.2023", "31.12.2023", 1))
        commit("kauf.pdf", HEAD + late_buy)
        commit("auszug-2.pdf", statement("01.01.2024", "28.03.2024", 2))

        def state():
            connection = self.store.connect()
            try:
                booked = [tuple(row) for row in connection.execute(
                    "SELECT effective_date,depot_booked_on FROM positions WHERE quantity_decimal='0.1'")]
            finally:
                connection.close()
            holding = next(item for item in self.workflow.get_depot_holdings(date(2024, 3, 28)).items
                           if item.instrument_id == self.fund.instrument_id)
            index = [(point.as_of, point.value.text) for point in self.workflow.list_balance_history(
                instrument_id=self.fund.instrument_id, limit=10).items]
            return booked, holding, index

        booked, holding, index = state()
        self.assertEqual(booked, [("2024-03-28", "2024-04-03")])
        self.assertEqual((holding.report_quantity, holding.current_quantity, holding.status, holding.report_difference),
                         (RationalAmount.from_decimal("0.5"), RationalAmount.from_decimal("0.6"), "calculated", RationalAmount(0)))
        self.assertIn((date(2024, 3, 28), "0.6"), index)
        self.assertEqual([finding.code for finding in self.workflow.check_integrity().findings
                          if finding.code == "balance_index"], [])

        # Stand vor Parser 0.49.0: Buchungstag unbekannt – der Kauf geht im Report unter (Abweichung 0,1).
        with self.store.transaction() as connection:
            connection.execute("UPDATE positions SET depot_booked_on=NULL")
            SQLiteStore._rebuild_balance_index(connection, SQLiteStore._bump_metadata_revision(connection))
        _booked, holding, _index = state()
        self.assertEqual((holding.current_quantity, holding.report_difference),
                         (RationalAmount.from_decimal("0.5"), RationalAmount.from_decimal("-0.1")))
        self.workflow.start_reparse()
        self.assertEqual(dict(self.workflow.wait_reparse(30).counts).get("Depotbuchungstage ergänzt"), 1)
        booked, holding, _index = state()
        self.assertEqual(booked, [("2024-03-28", "2024-04-03")])
        self.assertEqual((holding.current_quantity, holding.report_difference),
                         (RationalAmount.from_decimal("0.6"), RationalAmount(0)))

    def test_report_without_gain_loss_gets_performance_from_bookings_for_the_report_quantity(self, _link):
        """Nutzerauftrag 8. Dezember 2026: Der FNZ-Depotauszug nennt weder Kaufwert noch G/V. Wertentwicklung aus
        Buchungen = Kurswert laut Report − FIFO-Einstand der Stücke laut Report; ein am Stichtag gehandelter, erst
        danach gebuchter Kauf zählt nicht (Variante A). Der Kaufkurs bleibt beim Einstand des aktuellen Bestands."""
        from portman_v10.domain.rational import RationalAmount

        def statement(start, end, number):
            return (f"FNZ Bank SE\nDepotauszug für Ihr finvesto Depot bei der FNZ Bank\nfür den Zeitraum vom {start} bis {end}\n"
                    "Bestand Depotpositionen\nPos. Fonds Anteile Bewertungskurs zum Datum Devisenkurs Bestand\n"
                    f"02 {ISIN} 0,500000 400,000000 USD {end} 1,000000 200,00 EUR\nBeispielfonds\n"
                    "Depotgesamtwert 200,00 EUR\nFür die im Depot verbuchten und hier ausgewiesenen Fondsanteile besteht ein Schutz.\n"
                    f"Depotauszug-Nr. {number}\nDepot-Nr. {DEPOT}\n")

        def commit(name, text):
            uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
            states = self.workflow.get_import_review_state(job.import_id).items
            self.assertTrue(all(state.resolved for state in states), [(s.candidate_id, s.blocker_code, s.blocker_message) for s in states])
            self.workflow.commit_import(CommitImport(job.import_id, self.workflow.get_import_preview(job.import_id).revision, name))
            return job.import_id

        def buy(amount, day, booked, number, quantity):
            return f"""Kauf {amount} EUR mit Kursdatum {day} in Depotposition {DEPOT}.02
Beispielfonds
Ref. Nr. {number}, Buchungsdatum {booked}
ISIN Anteile Abrechnungskurs Devisenkurs Betrag
{ISIN} {quantity} 300,000000 USD 1,000000 {amount} EUR
vermögenswirksame Leistungen
Zahlungsbetrag aus Überweisung {amount} EUR
"""

        def holding(day):
            return next(item for item in self.workflow.get_depot_holdings(day).items
                        if item.instrument_id == self.fund.instrument_id)

        first_buy = commit("kauf-1.pdf", HEAD + buy("150,00", "14.12.2023", "15.12.2023", "30020/2023", "0,500000"))
        commit("auszug-1.pdf", statement("01.10.2023", "29.12.2023", 1))
        commit("kauf-2.pdf", HEAD + buy("40,00", "28.03.2024", "03.04.2024", "30021/2024", "0,100000"))
        commit("auszug-2.pdf", statement("01.01.2024", "28.03.2024", 2))

        values = lambda item: (item.calculated_purchase_value, item.calculated_gain_loss,  # noqa: E731
                               item.calculated_return_ratio, item.calculated_value_currency)
        expected = (RationalAmount(150), RationalAmount(50), RationalAmount(1, 3), "EUR")
        first = holding(date(2023, 12, 29))
        self.assertEqual((first.gain_loss, first.purchase_value), (None, None))  # Bankwerte bleiben unbekannt
        self.assertEqual(values(first), expected)
        late = holding(date(2024, 3, 28))
        self.assertEqual(values(late), expected)  # 0,5 Stück laut Report, ohne den erst danach gebuchten Kauf
        self.assertEqual((late.fifo_cost_basis, late.current_quantity), (RationalAmount(190), RationalAmount.from_decimal("0.6")))

        # Decken die Tranchen die Reportmenge nicht (Kauf fehlt), bleibt die Wertentwicklung unbekannt statt geschätzt.
        plan = self.workflow.preview_rollback(RollbackSelection((first_buy,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rollback-erster-kauf"))
        self.assertEqual(values(holding(date(2024, 3, 28))), (None, None, None, None))

    def test_sale_without_lots_is_marked_unmatched(self, _link):
        job, preview, _review = self._preview("verkauf.pdf", SALE)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-verkauf"))
        self.assertEqual(self._sale_allocations(), ([], [("unmatched_lots",)]))

    def test_sale_with_flex_statement_books_the_credit_once(self, _link):
        """Verkauf und Konto-flex-Auszug derselben Gutschrift: genau eine Geldbuchung (aus dem Auszug)."""
        job, preview, _review = self._preview("verkauf.pdf", SALE)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-verkauf"))
        credit = FLEX_STATEMENT.replace("01.01.2023 10,00 EUR", "01.03.2026 0,00 EUR").replace(
            "02.01.2023 4711 02.01.2023 Überweisung -10,00 EUR", "03.03.2026 4712 03.03.2026 Gutschrift 100,00 EUR").replace(
            "02.01.2023 0,00 EUR", "03.03.2026 100,00 EUR")
        uploaded = self.workflow.upload_document(DocumentUpload("konto-flex.pdf", make_text_pdf(credit)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "fnz-flex"))
        # Neben dem Eröffnungssaldo (0,00) genau eine Gutschrift über 100 EUR auf dem Konto flex.
        credits = [(row[1], row[3]) for row in self._positions() if row[2] is not None and row[3] != "0"]
        self.assertEqual(credits, [(self.flex.account_id, "100")])

    def test_konto_flex_booked_movement_reaches_v10_preview_with_dates_and_balances(self, _link):
        _job, preview, _review = self._preview("konto-flex.pdf", FLEX_STATEMENT)
        self.assertEqual(len(preview.items), 1)
        item = preview.items[0]
        # 3. Dezember 2026: Auszugszeilen als Geldbuchung, Vorgang im Verwendungszweck.
        self.assertEqual((item.kind, item.purpose), ("CASH_BOOKING", "Überweisung"))
        (movement,) = item.movements
        self.assertEqual((movement.movement_type, movement.amount.text, movement.account_id),
                         ("cash", "-10", self.flex.account_id))
        self.assertEqual(movement.status, "ACTUAL")
        self.assertTrue(movement.status_evidence_ids)
        self.assertEqual(movement.booking_date.isoformat(), "2023-01-02")
        self.assertEqual(movement.value_date.isoformat(), "2023-01-02")
        self.assertTrue(movement.booking_date_evidence_ids)
        self.assertTrue(movement.value_date_evidence_ids)
        self.assertEqual(len(item.balance_checks), 2)
        self.assertEqual([check.reported_amount.text for check in item.balance_checks], ["10", "0"])


if __name__ == "__main__":
    unittest.main()
