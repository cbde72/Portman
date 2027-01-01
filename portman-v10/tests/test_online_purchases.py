"""V10-474: Käufe aus dem Baader-Onlineabruf und Zugänge, die erst der Depotbestand nennt (synthetische Daten)."""
from datetime import date
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountInput, ApplicationError, AssignDocument, CashFlowClassificationInput, CommitImport, ConflictDecision, ExecuteRollback, InstrumentIdentifier, InstrumentInput, ReleaseDocumentAssignments, RollbackSelection,
    OpeningBalanceInput, SecurityDeliveryInput,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.online_banking_models import Balance, BankTransaction, ImportBatch, Position, Snapshot
from portman_v10.infrastructure.online_jobs import source_key
from portman_v10.infrastructure.online_purchases import purchase_of
from portman_v10.web.server import create_app
from test_baader_crypto import NOTE
from test_baader_statement import STATEMENT, STATEMENT_WITH_QUANTITY, TRADE
from test_online_banking import finished
import test_baader_statement

VALUES = dict(provider="baader", fints_username="synthetic-user", fints_pin="synthetic-pin", product_id="synthetic-product",
              history_start="2026-01-01")
KONTO, DEPOT = "ZERO Konto Test", "ZERO Depot Test"
ISIN = "DE000BASF111"
KAUF = f"BASF SE NA O.N. ISIN {ISIN} STK 0,608"
SETTLEMENT = TRADE.replace("STK 2  BASF SE  EUR 60,00", "STK 0,608  BASF SE  EUR 197,3684")

SALE = (SETTLEMENT.replace("Wertpapierabrechnung: Kauf", "Wertpapierabrechnung: Verkauf").replace("Zu Lasten", "Zu Gunsten").replace("55555", "77777"))


def cash(key, amount, purpose, day="2026-06-02", value_date="2026-06-04"):
    return BankTransaction(KONTO, key, day, "BANK_BOOKING", amount, "EUR", value_date=value_date, purpose=purpose, raw_text="\n" + purpose)


class PurchaseTextTests(unittest.TestCase):
    def test_only_unambiguous_purchases_are_recognized(self):
        def read(text, amount="-25.00", value_date="2026-06-04"):
            return purchase_of(text, amount, "EUR", "2026-06-02", value_date)
        self.assertEqual(read(KAUF), ("security", ISIN, "0.608"))
        self.assertEqual(read(f"MUSTER INC.A DL-,0001 ISIN{ISIN} STK 1.250,5"), ("security", ISIN, "1250.5"))
        self.assertEqual(read("KRY 000000012345 Muster Coin STK 0,00050000 Kurs EUR 50.000,000"), ("crypto", "Muster Coin", "0.0005"))
        self.assertIsNone(read(KAUF, "25.00"), "Gutschrift")
        self.assertIsNone(read(KAUF + " 12345678", value_date="2026-06-01"), "Dividende oder Storno mit Vorgangsnummer")
        self.assertIsNone(read(KAUF, value_date="2026-06-01"), "Valuta vor dem Buchungstag")
        self.assertIsNone(read(KAUF, value_date=None))
        self.assertIsNone(read("KRY 000000012345 Muster Coin STK 0,00050000 Kurs EUR 60.000,000"), "Stück × Kurs passt nicht")
        self.assertIsNone(read(KAUF.replace("0,608", "0.608")), "Punkt als Dezimalzeichen ist nicht lesbar")
        self.assertIsNone(read(KAUF.replace("0,608", "1.25")))
        self.assertEqual(read(KAUF.replace("0,608", "1.250")), ("security", ISIN, "1250"))
        self.assertIsNone(read("Einzug Sparplan mit ISIN " + ISIN))


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class OnlinePurchaseTests(unittest.TestCase):
    setUp = test_baader_statement.BaaderStatementTest.setUp
    _import = test_baader_statement.BaaderStatementTest._import
    _query = test_baader_statement.BaaderStatementTest._query
    _lots = test_baader_statement.BaaderStatementTest._lots

    def _fetch(self, transactions=(), quantities=None, day="2026-06-30", balance=None):
        batches, targets = [], {}
        if transactions:
            batches.append(ImportBatch("konto.bank", "konto", source_sheet="Online Baader", account_names=[KONTO], transactions=list(transactions)))
            targets[source_key("baader", KONTO)] = self.cash.account_id
            if balance is not None:
                batches[0].balances = [Balance(day[:7], "Liquidität", KONTO, balance, f"Online Baader · {day}", 0)]
        if quantities is not None:
            positions = [Position(isin, name, isin=isin, quantity=quantity, value="100") for isin, (name, quantity) in quantities.items()]
            batches.append(ImportBatch("depot.bank", "depot" + day, source_sheet="Online Baader", account_names=[DEPOT],
                                       snapshots=[Snapshot(DEPOT, day[:7], day, "Online Baader", positions)]))
            targets[source_key("baader", DEPOT)] = self.depot.account_id
        jobs, _ = self.workflow._online_runtime()
        with patch("portman_v10.infrastructure.online_jobs.fetch_provider", return_value=batches):
            identity = jobs.start("owner", VALUES)
            self.assertEqual(finished(jobs, identity)["state"], "completed")
        job = self.workflow.wait(self.workflow.start_online_import("owner", identity, targets).job_id, 10)
        self.fetched = identity
        return self.workflow.automatically_commit_online_import(job)[0]

    def _commit(self, name, text):
        job, preview, review = self._import(name, text)
        for state in review.items:
            if state.automatic_action is None:  # wie die Bestätigung „Zuordnen“ auf der Importseite
                item = next(value for value in preview.items if value.candidate_id == state.candidate_id)
                target, = {value.related_event_id for value in item.conflicts if value.related_event_id}
                preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(
                    item.candidate_id, "link", target_id=target, candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, job.import_id))
        return job

    def _rollback(self, *import_ids):
        plan = self.workflow.preview_rollback(RollbackSelection(import_ids))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "zurück-" + import_ids[0]))

    def _purchases(self):
        return self._query("SELECT q.account_id,q.quantity_decimal,q.effective_date,p.amount_decimal FROM events e "
                           "JOIN positions q ON q.event_id=e.event_id AND q.instrument_id IS NOT NULL "
                           "JOIN positions p ON p.event_id=e.event_id AND p.currency IS NOT NULL WHERE e.kind='BUY'")

    def _tile(self, day="2026-06-30"):
        html = create_app(self.workflow, profile="test-web").test_client().get(
            f"/neu/?date={day}", base_url="http://127.0.0.1:8765").get_data(as_text=True)
        return html[html.index('id="db-activities"'):html.index('id="db-movers"')]

    def test_purchase_is_booked_and_settlement_completes_it(self, _link):
        fetched = self._fetch([cash("kauf", "-120.00", KAUF), cash("einlage", "250.00", "Max Muster")])
        self.assertEqual(self._purchases(), [(self.depot.account_id, "0.608", "2026-06-02", "-120")])
        self.assertEqual(self._lots(), [("0.608", None, None, None, None)], "Einstand bleibt bis zur Abrechnung offen")
        activity, = self.workflow.list_depot_activities(self.depot.account_id).items
        self.assertEqual((activity.kind, activity.instrument_id), ("BUY", self.instrument.instrument_id))
        settled = self._commit("abrechnung.pdf", SETTLEMENT)
        self.assertEqual(len(self._purchases()), 1)
        self.assertEqual(self._lots(), [("0.608", "120", "EUR", "0", "EUR")])
        self._rollback(settled.import_id)
        self.assertEqual(self._lots(), [("0.608", None, None, None, None)])
        self._rollback(fetched.import_id)
        self.assertEqual((self._purchases(), self._lots(), self._query("SELECT 1 FROM events WHERE kind='CASH_BOOKING'")), ([], [], []))
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_statement_and_online_fetch_are_one_purchase_in_either_order(self, _link):
        for statement_first in (False, True):
            with self.subTest(statement_first=statement_first):
                steps = [lambda: self._fetch([cash("kauf", "-120.00", KAUF), cash("einlage", "250.00", "Max Muster", "2026-06-01", "2026-06-01")]),
                         lambda: self._commit("auszug.pdf", STATEMENT_WITH_QUANTITY + "\n" * statement_first)]
                jobs = [step() for step in (steps[::-1] if statement_first else steps)]
                self.assertEqual(self._purchases(), [(self.depot.account_id, "0.608", "2026-06-02", "-120")])
                self.assertEqual(len(self._lots()), 1)
                self.assertEqual(self._query("SELECT count(*) FROM positions WHERE amount_decimal='-120'"), [(1,)])
                self._rollback(*(job.import_id for job in jobs))
                self.assertEqual(self._purchases(), [])

    def test_remaining_statement_keeps_the_cash_booking_a_purchase(self, _link):
        """V10-507: Nach Rücknahme des Abrufs belegt der Auszug auch die Buchungsart „Wertpapierkauf“."""
        fetched = self._fetch([cash("kauf", "-120.00", KAUF), cash("einlage", "250.00", "Max Muster", "2026-06-01", "2026-06-01")])
        statement = self._commit("auszug.pdf", STATEMENT_WITH_QUANTITY)

        def kinds():
            return self._query("SELECT t.movement_type,t.import_id FROM position_cash_types t JOIN positions p USING(position_id) "
                               "WHERE p.amount_decimal='-120'")
        self.assertEqual(kinds(), [("SECURITY_BUY", fetched.import_id)])
        self._rollback(fetched.import_id)
        self.assertEqual(kinds(), [("SECURITY_BUY", statement.import_id)])
        self.assertEqual(self._query("SELECT DISTINCT import_id,depot_account_id FROM event_instrument_attributions"),
                         [(statement.import_id, self.depot.account_id)])
        self._rollback(statement.import_id)
        self.assertEqual(kinds(), [])

    def test_crypto_purchase_has_cost_and_accepts_the_settlement(self, _link):
        crypto = self.store.save_account(AccountInput("Krypto", "position", "crypto", "Baader Bank",
                                                      reference_account_id=self.cash.account_id), None)
        self.store.save_instrument(InstrumentInput("Muster Coin", "crypto", identifiers=(
            InstrumentIdentifier("instrument", "ticker", "standard", "MCN"),)), None)
        text = "KRY 000000012345 Muster Coin STK 0,00050000 Kurs EUR 50.000,000"
        self._fetch([cash("coin", "-25.00", text, "2026-06-04", "2026-06-04"), cash("kauf", "-120.00", KAUF)])
        self.assertEqual(sorted(self._purchases()), sorted([(crypto.account_id, "0.0005", "2026-06-04", "-25"),
                                                            (self.depot.account_id, "0.608", "2026-06-02", "-120")]))
        cost = "SELECT original_cost_decimal,fee_decimal FROM acquisition_lots WHERE account_id=?"
        self.assertEqual(self._query(cost, crypto.account_id), [("25", "0")])
        self._commit("krypto.pdf", NOTE)
        self.assertEqual(len(self._purchases()), 2)
        self.assertEqual(self._query(cost, crypto.account_id), [("25", "0")])

    def test_new_security_is_booked_once_the_depot_report_names_it(self, _link):
        isin = "US0378331005"
        job = self._fetch([cash("neu", "-50.00", f"MUSTER INC. ISIN {isin} STK 0,25")],
                          {ISIN: ("BASF SE", "1"), isin: ("Muster Inc.", "0.25")})
        self.assertEqual(self._purchases(), [], "unbekanntes Papier: der Depotbestand wartet auf die Bestätigung")
        preview = self.workflow.get_import_preview(job.import_id)
        item, = preview.items
        preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(
            item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "bestand"))
        self.assertEqual([row[1] for row in self._purchases()], ["0.25"])

    def test_purchase_of_an_earlier_fetch_is_completed_by_the_next_one(self, _link):
        with patch("portman_v10.infrastructure.online_purchases.book_online_purchases", return_value=set()):
            self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual(self._purchases(), [])
        for day in ("2026-06-29", "2026-06-30"):
            self._fetch([cash("kauf", "-120.00", KAUF)], {ISIN: ("BASF SE", "0.608")}, day)
            self.assertEqual(self._purchases(), [(self.depot.account_id, "0.608", "2026-06-02", "-120")])

    def test_shares_already_delivered_by_hand_are_not_counted_twice(self, _link):
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.record_security_delivery(SecurityDeliveryInput("lieferung", "inbound", self.depot.account_id, self.instrument.instrument_id,
                                                                     ExactValue("0.608"), date(2026, 6, 3), revision))
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual(self._purchases(), [])

    def test_stock_increase_without_booking_is_shown_until_the_booking_arrives(self, _link):
        self._fetch(quantities={ISIN: ("BASF SE", "1")}, day="2026-05-29")
        self.assertNotIn("laut Bank", self._tile("2026-05-31"), "Erster Bestand ohne Vergleich")
        self._fetch(quantities={ISIN: ("BASF SE", "1.608")}, day="2026-06-03")
        self._fetch(quantities={ISIN: ("BASF SE", "1.608")}, day="2026-06-04")
        change, = self.workflow.list_unbooked_stock_changes(self.depot.account_id, date(2026, 6, 30))
        self.assertEqual((change.instrument_id, change.as_of, change.quantity.text), (self.instrument.instrument_id, date(2026, 6, 3), "0.608"))
        tile = self._tile()
        self.assertIn("Zugang laut Bank", tile)
        self.assertIn("+0,608&nbsp;Stück", tile)
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual(self.workflow.list_unbooked_stock_changes(self.depot.account_id, date(2026, 6, 30)), ())
        tile = self._tile()
        self.assertNotIn("laut Bank", tile)
        self.assertIn("Kauf", tile)

    def test_report_lagging_behind_a_booked_purchase_is_no_outflow(self, _link):
        self._fetch(quantities={ISIN: ("BASF SE", "1")}, day="2026-06-01")
        self._fetch([cash("kauf", "-120.00", KAUF)], {ISIN: ("BASF SE", "1")}, "2026-06-03")
        self.assertEqual(self.workflow.list_unbooked_stock_changes(self.depot.account_id, date(2026, 6, 3)), ())
        self._fetch(quantities={ISIN: ("BASF SE", "0.5")}, day="2026-06-20")
        change, = self.workflow.list_unbooked_stock_changes(self.depot.account_id, date(2026, 6, 20))
        self.assertEqual(change.quantity.text, "-1.108")
        self.assertIn("Abgang laut Bank", self._tile("2026-06-20"))

    def _earlier_purchase(self):
        """Erster, vollständig gebuchter Kauf (0,5 Stück zu 90 EUR) und Depotbestand davor, mit und nach dem zweiten."""
        self._fetch([cash("erster", "-90.00", KAUF.replace("0,608", "0,5"), "2026-05-04", "2026-05-06")])
        self._commit("erster.pdf", TRADE.replace("STK 2  BASF SE  EUR 60,00", "STK 0,5  BASF SE  EUR 180,00").replace("120,00", "90,00")
                     .replace("04.06.2026", "06.05.2026").replace("02.06.2026", "04.05.2026").replace("55555", "44444"))
        self._fetch(quantities={ISIN: ("BASF SE", "0.5")}, day="2026-05-29")
        self._fetch(quantities={ISIN: ("BASF SE", "1.108")}, day="2026-06-03")

    def _holding(self, day):
        item, = self.workflow.get_depot_holdings(date.fromisoformat(day), (self.depot.account_id,)).items
        cost = item.fifo_cost_basis
        return item.current_quantity.display(3), cost.display(2) if cost is not None else None, item.pending_in_cost

    def _page(self, url):
        return create_app(self.workflow, profile="test-web").test_client().get(
            url, base_url="http://127.0.0.1:8765").get_data(as_text=True)

    def test_waiting_settlement_shows_purchase_and_cost_before_the_booking(self, _link):
        self._earlier_purchase()
        self.assertEqual(self._holding("2026-06-30"), ("1.108", None, False), "ohne Abrechnung bleibt der Einstand offen")
        self.assertIn("Zugang laut Bank", self._tile())
        settled = self._commit("abrechnung.pdf", SETTLEMENT)
        self.assertEqual(len(self._purchases()), 1, "die Abrechnung allein bucht nichts")
        pending, = self.workflow.list_pending_purchases(self.depot.account_id, date(2026, 6, 30))
        self.assertEqual((pending.trade_date, pending.quantity.text, pending.amount.text, pending.cost.text, pending.fee.text),
                         (date(2026, 6, 2), "0.608", "-120", "120", "0"))
        self.assertEqual(self.workflow.list_pending_purchases(self.depot.account_id, date(2026, 6, 1)), ())
        self.assertEqual(self._holding("2026-06-30"), ("1.108", "210.00", True))
        self.assertEqual(self._holding("2026-05-30"), ("0.500", "90.00", False), "vor dem Kauf unverändert")
        tile = self._tile()
        self.assertNotIn("laut Bank", tile)
        self.assertEqual(tile.count("Kauf laut Abrechnung"), 1)
        self.assertIn("120,00", tile)
        page = self._page("/neu/bestand?date=2026-06-30")
        self.assertIn("Buchungen + Abrechnung", page)
        self.assertNotIn("noch nicht gebucht</span>", page)
        self.assertIn("im Bestand und Kaufwert enthalten", self._page(
            f"/neu/bestand?date=2026-06-30&pos={self.instrument.instrument_id}"))
        self._rollback(settled.import_id)
        self.assertEqual(self._holding("2026-06-30"), ("1.108", None, False))
        self._commit("abrechnung.pdf", SETTLEMENT)
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual(self._holding("2026-06-30"), ("1.108", "210.00", False), "nach der Buchung derselbe Einstand, nur einmal")
        self.assertEqual(self.workflow.list_pending_purchases(self.depot.account_id, date(2026, 6, 30)), ())
        self.assertNotIn("laut Abrechnung", self._tile())

    def test_bank_balance_already_reduced_by_the_announced_purchase_is_explained(self, _link):
        def check():
            return self.workflow.online_status("owner", self.fetched)["result"]["balance_checks"][0]
        self.store.record_opening(OpeningBalanceInput("eröffnung", self.cash.account_id, date(2026, 5, 31), "EUR", ExactValue("1000")))
        deposit = cash("einlage", "10.00", "Max Muster", "2026-06-01", "2026-06-01")
        self._fetch([deposit], day="2026-06-03", balance="990")
        self.assertEqual((check()["state"], check()["difference"]), ("different", "120,00 €"), "ohne Abrechnung nicht erklärt")
        self._commit("abrechnung.pdf", SETTLEMENT)
        self._fetch([deposit], day="2026-06-04", balance="990")
        self.assertEqual((check()["state"], check()["difference"]), ("explained", "120,00 €"))
        self.assertIn("einen angekündigten Kauf", check()["message"])
        self.assertEqual(self.workflow.confirm_online_balances("owner", self.fetched), [])
        self.assertEqual(self.store.online_cash_balance(self.cash.account_id, "EUR", date(2026, 6, 4)), "1110", "keine Buchung")
        self._fetch([deposit], day="2026-06-05", balance="989.99")
        self.assertEqual(check()["state"], "different", "ein Cent daneben ist nicht erklärt")
        self._fetch([deposit, cash("kauf", "-120.00", KAUF)], day="2026-06-08", balance="990")
        self.assertEqual(check()["state"], "ok")

    def test_waiting_settlement_not_yet_in_the_depot_report_is_only_noted(self, _link):
        self._earlier_purchase()
        self._fetch(quantities={ISIN: ("BASF SE", "0.5")}, day="2026-06-04")
        self._commit("abrechnung.pdf", SETTLEMENT)
        self.assertEqual(self._holding("2026-06-30"), ("0.500", "90.00", False))
        self.assertIn("+ 0,608 noch nicht gebucht", self._page("/neu/bestand?date=2026-06-30"))

    def test_equal_old_shares_do_not_take_the_cost_of_the_new_settlement(self, _link):
        """V10-478: Gleich viele alte Stücke ohne Einstand, der neue Kauf fehlt im Bankbestand noch."""
        self._fetch([cash("alt", "-100.00", KAUF, "2026-05-04", "2026-05-06")])
        self._fetch(quantities={ISIN: ("BASF SE", "0.608")}, day="2026-05-29")
        self._fetch(quantities={ISIN: ("BASF SE", "0.608")}, day="2026-06-04")
        self._commit("abrechnung.pdf", SETTLEMENT)
        self.assertEqual(self._holding("2026-06-30"), ("0.608", None, False))
        self.assertNotIn("Buchungen + Abrechnung", self._page("/neu/bestand?date=2026-06-30"))

    def test_announced_purchase_explains_the_balance_only_for_some_days(self, _link):
        self.store.record_opening(OpeningBalanceInput("eröffnung", self.cash.account_id, date(2026, 5, 31), "EUR", ExactValue("1000")))
        self._commit("abrechnung.pdf", SETTLEMENT)
        deposit = cash("einlage", "10.00", "Max Muster", "2026-06-01", "2026-06-01")
        for day, state in (("2026-06-14", "explained"), ("2026-06-15", "different"), ("2026-12-20", "different")):
            self._fetch([deposit], day=day, balance="990")
            check = self.workflow.online_status("owner", self.fetched)["result"]["balance_checks"][0]
            self.assertEqual(check["state"], state, day)
        self.assertIn("Zu einer älteren Kaufabrechnung fehlt der Umsatz der Bank (erwartet ab 04.06.2026)", check["message"])

    def test_first_report_of_the_window_may_lag_or_lead_a_booking(self, _link):
        for first, second in (("1", "1.608"), ("1.608", "1.608")):
            with self.subTest(first=first):
                jobs = [self._fetch(quantities={ISIN: ("BASF SE", "1")}, day="2026-05-20")]
                jobs.append(self._fetch([cash("kauf", "-120.00", KAUF)], {ISIN: ("BASF SE", first)}, "2026-06-02" if first == "1" else "2026-06-01"))
                jobs.append(self._fetch(quantities={ISIN: ("BASF SE", second)}, day="2026-06-03"))
                for day in (date(2026, 6, 3), date(2026, 6, 30), date(2026, 7, 16), date(2026, 7, 18)):
                    self.assertEqual(self.workflow.list_unbooked_stock_changes(self.depot.account_id, day), (), day)
                jobs.append(self._fetch(quantities={ISIN: ("BASF SE", "2")}, day="2026-07-15"))
                change, = self.workflow.list_unbooked_stock_changes(self.depot.account_id, date(2026, 7, 17))
                self.assertEqual(change.quantity.text, "0.392", "echter Zugang bleibt sichtbar")
                self._rollback(*(job.import_id for job in jobs))

    def test_old_open_settlement_does_not_hide_a_new_inflow(self, _link):
        self._commit("abrechnung.pdf", SETTLEMENT)
        self._fetch(quantities={ISIN: ("BASF SE", "1")}, day="2026-10-01")
        self._fetch(quantities={ISIN: ("BASF SE", "1.608")}, day="2026-10-10")
        change, = self.workflow.list_unbooked_stock_changes(self.depot.account_id, date(2026, 10, 12))
        self.assertEqual(change.quantity.text, "0.608")

    def test_one_delivery_covers_one_purchase_and_an_opening_none_after_it(self, _link):
        self.store.record_opening(OpeningBalanceInput("eröffnung", self.depot.account_id, date(2026, 5, 31), instrument_id=self.instrument.instrument_id,
                                                      quantity=ExactValue("0.608"), acquired_on=date(2025, 1, 1)))
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.record_security_delivery(SecurityDeliveryInput("lieferung", "inbound", self.depot.account_id, self.instrument.instrument_id,
                                                                     ExactValue("0.608"), date(2026, 6, 3), revision))
        self._fetch([cash("kauf", "-120.00", KAUF), cash("zweiter", "-121.00", KAUF, "2026-06-09", "2026-06-11")])
        self.assertEqual([(row[2], row[3]) for row in self._purchases()], [("2026-06-09", "-121")])

    def _second_settlement(self, quantity="0,608", amount="121,00", price="199,0132"):
        return self._commit("zweite.pdf", SETTLEMENT.replace("55555", "66666").replace("04.06.2026", "11.06.2026").replace("02.06.2026", "09.06.2026")
                            .replace("120,00", amount).replace("0,608", quantity).replace("197,3684", price))

    def _deliver(self, kind, quantity, day):
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.record_security_delivery(SecurityDeliveryInput(kind + day.isoformat(), kind, self.depot.account_id,
                                                                     self.instrument.instrument_id, ExactValue(quantity), day, revision))

    def test_rollback_of_the_settlement_keeps_the_online_purchase(self, _link):
        """V10-480 N1: Reihenfolge Abrechnung, dann Abruf."""
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        settled = self._commit("abrechnung.pdf", SETTLEMENT)
        fetched = self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual(self._lots(), [("0.608", "120", "EUR", "0", "EUR")])
        self._rollback(settled.import_id)
        self.assertEqual(self._purchases(), [(self.depot.account_id, "0.608", "2026-06-02", "-120")])
        self.assertEqual(self._lots(), [("0.608", None, None, None, None)])
        self.assertEqual(self._holding("2026-06-30")[0], "0.608")
        self._rollback(fetched.import_id)
        self.assertEqual((self._purchases(), self._lots()), ([], []))
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_rollback_with_manual_category_keeps_a_consistent_purchase(self, _link):
        fetched = self._fetch([cash("kauf", "-120.00", KAUF)])
        (event_id,), = self._query("SELECT event_id FROM events WHERE kind='BUY'")
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "expense", revision))
        self._rollback(fetched.import_id)
        self.assertEqual(self._purchases(), [(self.depot.account_id, "0.608", "2026-06-02", "-120")])
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual((len(self._purchases()), len(self._lots())), (1, 1))

    def _orphaned_purchase(self):
        """Kauf, der nach der Rücknahme seines Abrufs wegen einer Einordnung von Hand stehen bleibt."""
        fetched = self._fetch([cash("kauf", "-120.00", KAUF)])
        (event_id,), = self._query("SELECT event_id FROM events WHERE kind='BUY'")
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "expense", revision))
        self._rollback(fetched.import_id)
        return event_id

    def test_new_fetch_supports_a_purchase_left_without_evidence(self, _link):
        """V10-496: Der neue Abruf belegt Geld und Stücke; ein Storno danach nimmt die Stücke heraus."""
        event_id = self._orphaned_purchase()
        self.assertEqual(self._query("SELECT count(*) FROM event_documents WHERE event_id=?", event_id)[0][0], 0)
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual(self._query("SELECT count(*) FROM event_documents WHERE event_id=?", event_id)[0][0], 1)
        self.assertEqual((len(self._purchases()), len(self._lots())), (1, 1))
        self._fetch([cash("kauf", "-120.00", KAUF), cash("storno", "120.00", KAUF, "2026-06-03", "2026-06-04")])
        self.assertEqual((self._purchases(), self._lots()), ([], []))
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_statement_confirms_a_purchase_left_without_evidence(self, _link):
        """V10-504: Auch der Kontoauszug darf einen solchen Kauf wieder belegen."""
        self._orphaned_purchase()
        job, preview, _review = self._import("auszug.pdf", STATEMENT_WITH_QUANTITY)
        item = next(item for item in preview.items if item.conflicts)
        target = next(conflict.related_event_id for conflict in item.conflicts if conflict.related_event_id)
        preview = self.workflow.resolve_import_item(job.import_id, ConflictDecision(
            item.candidate_id, "link", target_id=target, candidate_revision=item.revision), preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "auszug"))
        self.assertEqual((len(self._purchases()), len(self._lots())), (1, 1))
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_repeated_rollback_leaves_no_stale_evidence(self, _link):
        """V10-496: Die Herkunftsmarke eines zurückgenommenen Abrufs hält keinen Beleglink am Leben."""
        event_id = self._orphaned_purchase()
        for _round in range(2):
            fetched = self._fetch([cash("kauf", "-120.00", KAUF)])
            self.assertEqual(self._query("SELECT count(*) FROM event_documents WHERE event_id=?", event_id)[0][0], 1)
            self._rollback(fetched.import_id)
            self.assertEqual(self._query("SELECT count(*) FROM event_documents WHERE event_id=?", event_id)[0][0], 0)
            self.assertEqual(len(self._purchases()), 1)

    def test_second_equal_purchase_within_ten_days_is_pending(self, _link):
        self._commit("abrechnung.pdf", SETTLEMENT)
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        self._fetch([cash("kauf", "-120.00", KAUF)], {ISIN: ("BASF SE", "0.608")}, "2026-06-03")
        self._second_settlement()
        self._fetch([cash("kauf", "-120.00", KAUF)], {ISIN: ("BASF SE", "1.216")}, "2026-06-10", balance="-141")
        pending, = self.workflow.list_pending_purchases(self.depot.account_id, date(2026, 6, 10))
        self.assertEqual(pending.amount.text, "-121")
        self.assertEqual(self._holding("2026-06-10"), ("1.216", "241.00", True))
        self.assertEqual(self.workflow.online_status("owner", self.fetched)["result"]["balance_checks"][0]["state"], "explained")
        self.assertNotIn("laut Bank", self._tile("2026-06-10"))

    def test_only_one_of_two_open_settlements_is_in_the_bank_stock(self, _link):
        self._earlier_purchase()
        self._commit("abrechnung.pdf", SETTLEMENT)
        self._second_settlement("0,4", "80,00", "200,00")
        self.assertEqual(self._holding("2026-06-10"), ("1.108", "210.00", True))
        item, = self.workflow.get_depot_holdings(date(2026, 6, 10), (self.depot.account_id,)).items
        self.assertEqual([(value.quantity.text, value.included) for value in item.pending_purchases], [("0.608", True), ("0.4", False)])
        self.assertIn("+ 0,4 noch nicht gebucht", self._page("/neu/bestand?date=2026-06-10"))

    def test_cancelled_purchase_and_cancelled_sale_leave_no_shares(self, _link):
        first = self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual(len(self._purchases()), 1)
        storno = self._fetch([cash("kauf", "-120.00", KAUF), cash("storno", "120.00", KAUF, "2026-06-03", "2026-06-04")])
        self.assertEqual((self._purchases(), self._lots()), ([], []))
        self.assertEqual(self.workflow.check_integrity().findings, ())
        self._rollback(storno.import_id)
        self.assertEqual(len(self._purchases()), 1, "ohne Storno gilt der Kauf wieder")
        self._rollback(first.import_id)
        self._fetch([cash("verkauf", "120.00", KAUF, "2026-06-01", "2026-06-03"), cash("storno", "-120.00", KAUF, "2026-06-02", "2026-06-02"),
                     cash("neu", "-120.00", KAUF, "2026-06-08", "2026-06-10")])
        self.assertEqual([row[2] for row in self._purchases()], ["2026-06-08"], "eine Gutschrift hebt nur eine Belastung auf")

    def test_settlement_of_shares_delivered_by_hand_waits_instead_of_doubling(self, _link):
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        self._deliver("inbound", "0.608", date(2026, 6, 3))
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self._commit("abrechnung.pdf", SETTLEMENT)
        self.assertEqual(self._holding("2026-06-30")[0], "0.608")
        (assignment, revision, status), = self._query("SELECT assignment_id,revision,status FROM document_assignments")
        self.assertEqual(status, "open")
        (event_id,), = self._query("SELECT event_id FROM events WHERE kind='CASH_BOOKING'")
        with self.assertRaisesRegex(ApplicationError, "Einlieferung vom 03.06.2026"):
            self.workflow.assign_document(AssignDocument(assignment, event_id, revision))
        self.assertIn('name="separate_purchase"', self._page("/assignments"))
        self.workflow.assign_document(AssignDocument(assignment, event_id, revision, separate_purchase=True))
        self.assertEqual(self._holding("2026-06-30")[0], "1.216", "eigener Kauf neben einer echten Einlieferung")

    def test_one_delivery_by_hand_holds_back_only_the_nearest_purchase(self, _link):
        """V10-481: Auszug ohne Stückzahl, zwei Käufe, eine Einlieferung; die Reihenfolge der Abrechnungen ist gleich."""
        two = STATEMENT.replace("Kontostand in EUR am 30.06.2026\n230,00", "09.06.2026\n11.06.2026\nKauf\n121,00\n-\nBASF SE NA O.N.\nISIN DE000BASF111\n"
                                "Vorgangs-Nr.: WWUM 00000099999\nKontostand in EUR am 30.06.2026\n109,00")
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        self._deliver("inbound", "0.608", date(2026, 6, 3))
        self._commit("auszug.pdf", two)
        self._commit("abrechnung.pdf", SETTLEMENT)
        self._second_settlement()
        self.assertEqual(self._query("SELECT status,match_amount FROM document_assignments ORDER BY match_amount"), [("open", "-120"), ("assigned", "-121")])
        self.assertEqual(self._status()[0], Decimal("1.216"))

    def test_second_copy_of_a_settlement_is_no_other_purchase(self, _link):
        """V10-483: Einlieferung, Abruf und zwei Fassungen derselben Abrechnung ergeben die Stücke nur einmal."""
        for order in ("DFST", "DSFT", "SDFT"):
            with self.subTest(order):
                self.setUp()
                for step in order:
                    {"D": lambda: self._deliver("inbound", "0.608", date(2026, 6, 3)), "F": lambda: self._fetch([cash("kauf", "-120.00", KAUF)]),
                     "S": lambda: self._commit("s.pdf", SETTLEMENT), "T": lambda: self._commit("t.pdf", SETTLEMENT + "\n")}[step]()
                self.assertEqual(self._status()[0], Decimal("0.608"))
                self.workflow.refresh_document_assignments()
                self.assertEqual(self._status()[0], Decimal("0.608"))

    def test_fetch_and_settlements_give_the_delivery_to_the_same_purchase(self, _link):
        """V10-483: zwei Käufe, eine Einlieferung nahe dem zweiten; in jeder Reihenfolge zwei Zugänge."""
        for order in ("DTFS", "TDFS", "DFST", "STDF"):
            with self.subTest(order):
                self.setUp()
                for step in order:
                    {"D": lambda: self._deliver("inbound", "0.608", date(2026, 6, 8)),
                     "F": lambda: self._fetch([cash("kauf", "-120.00", KAUF), cash("zweiter", "-121.00", KAUF, "2026-06-09", "2026-06-11")]),
                     "S": lambda: self._commit("s.pdf", SETTLEMENT), "T": self._second_settlement}[step]()
                self.assertEqual(self._status()[0], Decimal("1.216"))
                self.assertEqual([row[3] for row in self._purchases()], ["-120"], "die Einlieferung gilt als der nähere Kauf")
                self.assertEqual(self._query("SELECT e.purpose IS NOT NULL FROM events e JOIN event_completeness_items i ON i.event_id=e.event_id "
                                             "WHERE i.item_text LIKE 'Stücke schon eingeliefert%'"), [(1,)], "wartender Kauf trägt einen Hinweis")
                self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_delivery_of_an_already_booked_purchase_needs_a_confirmation(self, _link):
        self._fetch([cash("kauf", "-120.00", KAUF)])
        with self.assertRaisesRegex(ApplicationError, "schon als Kauf vom 02.06.2026 gebucht"):
            self._deliver("inbound", "0.608", date(2026, 6, 3))
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.record_security_delivery(SecurityDeliveryInput("eigen", "inbound", self.depot.account_id, self.instrument.instrument_id,
                                                                     ExactValue("0.608"), date(2026, 6, 3), revision, separate_from_purchase=True))
        self.assertEqual(self._status()[0], Decimal("1.216"))

    def test_settlement_after_the_sale_still_completes_cost_and_result(self, _link):
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self._fetch([cash("verkauf", "120.00", KAUF, "2026-06-05", "2026-06-09")])
        sale = self._commit("verkauf.pdf", SALE.replace("02.06.2026", "05.06.2026").replace("04.06.2026", "09.06.2026"))
        self.assertEqual(self._query("SELECT cost_rational,realized_result_rational FROM sale_lot_allocations"), [(None, None)])
        settled = self._commit("abrechnung.pdf", SETTLEMENT)
        self.assertEqual(self._lots(), [("0.608", "120", "EUR", "0", "EUR")])
        (cost, result, currency, fee), = self._query("SELECT cost_rational,realized_result_rational,cost_currency,fee_rational FROM sale_lot_allocations")
        zero = RationalAmount(0).to_storage_text()
        self.assertEqual((cost, result, currency, fee), (RationalAmount(120).to_storage_text(), zero, "EUR", zero))
        self.assertEqual(self._query("SELECT count(*) FROM sale_lot_reviews"), [(0,)])
        self.assertEqual(self.workflow.check_integrity().findings, ())
        self._rollback(sale.import_id)
        self._rollback(settled.import_id)
        self.assertEqual(self._status()[0], Decimal(0), "ohne Belege hebt die Gutschrift den Kauf wieder auf")
        self.assertEqual(self.workflow.check_integrity().findings, ())

    _SALE_LATER = SALE.replace("02.06.2026", "05.06.2026").replace("04.06.2026", "09.06.2026")

    def _own_addition(self, day=date(2026, 6, 3)):
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.record_security_delivery(SecurityDeliveryInput("eigen", "inbound", self.depot.account_id, self.instrument.instrument_id,
                                                                     ExactValue("0.608"), day, revision, separate_from_purchase=True))

    def _notices(self, prefix):
        return [row[0] for row in self._query("SELECT item_text FROM event_completeness_items WHERE item_kind='notice'") if row[0].startswith(prefix)]

    def _import_together(self, *documents):
        ids = tuple(self.workflow.upload_document(test_baader_statement.DocumentUpload(name, test_baader_statement.make_text_pdf(text)))
                    .document.document_id for name, text in documents)
        job = self.workflow.wait(self.workflow.start_import(test_baader_statement.ImportStart(ids)).job_id, 30)
        preview = self.workflow.get_import_preview(job.import_id)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, job.import_id))
        return job

    def test_purchase_and_sale_settlement_are_rolled_back_together(self, _link):
        """V10-492: ein Import mit beiden Abrechnungen oder zwei Importe zusammen, in beiden Reihenfolgen."""
        documents = [("v.pdf", self._SALE_LATER), ("a.pdf", SETTLEMENT)]
        for together in (True, False):
            for order in (documents, documents[::-1]):
                with self.subTest(together=together, first=order[0][0]):
                    self.setUp()
                    self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
                    fetched = [self._fetch([cash("kauf", "-120.00", KAUF)]),
                               self._fetch([cash("verkauf", "120.00", KAUF, "2026-06-05", "2026-06-09")])]
                    jobs = [self._import_together(*order)] if together else [self._commit(*value) for value in order]
                    self.assertEqual(self._query("SELECT quantity_decimal,cost_currency FROM sale_lot_allocations"), [("0.608", "EUR")])
                    self._rollback(*(job.import_id for job in jobs))
                    self.assertEqual(self._query("SELECT count(*) FROM sale_lot_allocations"), [(0,)])
                    self.assertEqual((self._lots(), self._status()), ([], (Decimal(0), 0)), "ohne Belege hebt die Gutschrift den Kauf auf")
                    self.assertEqual(self.workflow.check_integrity().findings, ())
                    self._rollback(*(job.import_id for job in fetched))
                    self.assertEqual(self._query("SELECT DISTINCT kind FROM events"), [("opening_balance",)])

    def test_everything_is_rolled_back_together_but_a_remaining_sale_still_blocks(self, _link):
        fetched = [self._fetch([cash("kauf", "-120.00", KAUF)]), self._fetch([cash("verkauf", "120.00", KAUF, "2026-06-05", "2026-06-09")])]
        settled, sale = self._commit("a.pdf", SETTLEMENT), self._commit("v.pdf", self._SALE_LATER)
        for selection in ((settled,), (settled, fetched[0])):
            with self.assertRaisesRegex(ApplicationError, "Verkauf"):
                self._rollback(*(job.import_id for job in selection))
        self.assertEqual(self._lots(), [("0.608", "120", "EUR", "0", "EUR")])
        self._rollback(*(job.import_id for job in (settled, sale, *fetched)))
        self.assertEqual(self._query("SELECT (SELECT count(*) FROM events WHERE kind<>'opening_balance'),(SELECT count(*) FROM acquisition_lots),(SELECT count(*) FROM sale_lot_allocations)"),
                         [(0, 0, 0)])
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_statement_does_not_double_shares_delivered_by_hand(self, _link):
        """V10-492: Einlieferung, Auszug mit Stückzahl, Abruf und Abrechnung in jeder Reihenfolge nach der Einlieferung."""
        for order in ("U", "UF", "FU", "UFS", "SFU", "SU"):
            with self.subTest(order):
                self.setUp()
                self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
                self._deliver("inbound", "0.608", date(2026, 6, 3))
                for step in order:
                    {"U": lambda: self._commit("auszug.pdf", STATEMENT_WITH_QUANTITY), "S": lambda: self._commit("s.pdf", SETTLEMENT),
                     "F": lambda: self._fetch([cash("kauf", "-120.00", KAUF), cash("einlage", "250.00", "Max Muster", "2026-06-01", "2026-06-01")]),
                     }[step]()
                self.assertEqual((self._status()[0], self._purchases()), (Decimal("0.608"), []))
                self.assertEqual(len(self._notices("Stücke schon eingeliefert")), 1)
                delivery, = self.workflow.list_security_deliveries(self.depot.account_id)
                revision, = self._query("SELECT data_revision FROM app_state")[0]
                self.workflow.delete_security_delivery(delivery.delivery_id, revision)
                self.assertEqual((self._status()[0], len(self._purchases())), (Decimal("0.608"), 1), "ohne Einlieferung gilt der Kauf laut Auszug")
                self.assertEqual(self._notices("Stücke schon eingeliefert"), [])
                self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_held_statement_purchase_leaves_with_its_import(self, _link):
        self._deliver("inbound", "0.608", date(2026, 6, 3))
        statement = self._commit("auszug.pdf", STATEMENT_WITH_QUANTITY)
        self._rollback(statement.import_id)
        self.assertEqual(self._query("SELECT kind FROM events WHERE kind<>'opening_balance'"), [("DELIVERY_INBOUND",)])
        self.assertEqual(self._query("SELECT count(*) FROM import_contributions WHERE field_name='held_purchase'"), [(0,)])

    def test_own_addition_never_stands_for_a_purchase_again(self, _link):
        second = cash("zweiter", "-121.00", KAUF, "2026-06-09", "2026-06-11")
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        fetched = self._fetch([cash("kauf", "-120.00", KAUF)])
        self._own_addition()
        self._rollback(fetched.import_id)
        self.assertEqual(self._status()[0], Decimal("0.608"))
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual(self._status()[0], Decimal("1.216"), "erneuter Abruf nach Rücknahme")
        self._fetch([second])
        self.assertEqual(self._status()[0], Decimal("1.824"), "weiterer gleicher Kauf")
        self._second_settlement()
        self.assertEqual(self._status()[0], Decimal("1.824"))
        self.assertEqual(self._notices("Stücke schon eingeliefert"), [])

    def test_own_purchase_decision_also_holds_for_the_next_purchase(self, _link):
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        self._deliver("inbound", "0.608", date(2026, 6, 3))
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self._commit("abrechnung.pdf", SETTLEMENT)
        (assignment, revision), = self._query("SELECT assignment_id,revision FROM document_assignments")
        (event_id,), = self._query("SELECT event_id FROM events WHERE kind='CASH_BOOKING'")
        self.workflow.assign_document(AssignDocument(assignment, event_id, revision, separate_purchase=True))
        self.assertEqual(self._status()[0], Decimal("1.216"))
        self._fetch([cash("zweiter", "-121.00", KAUF, "2026-06-09", "2026-06-11")])
        self.assertEqual(self._status()[0], Decimal("1.824"))

    def test_cancellation_of_a_purchase_waiting_for_its_delivery_is_pointed_out(self, _link):
        for end in ("Auslieferung", "Löschen"):
            with self.subTest(end):
                self.setUp()
                self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
                self._deliver("inbound", "0.608", date(2026, 6, 3))
                self._fetch([cash("kauf", "-120.00", KAUF)])
                self._fetch([cash("storno", "120.00", KAUF, "2026-06-04", "2026-06-04")])
                notice, = self._notices("Mögliches Storno")
                self.assertIn("Einlieferung vom 03.06.2026 von Hand löschen", notice)
                self.assertEqual(len(self.workflow.confirm_online_balances("owner", self.fetched)), 1)
                if end == "Löschen":
                    delivery, = self.workflow.list_security_deliveries(self.depot.account_id)
                    revision, = self._query("SELECT data_revision FROM app_state")[0]
                    self.workflow.delete_security_delivery(delivery.delivery_id, revision)
                else:
                    self._deliver("outbound", "0.608", date(2026, 6, 4))
                self.assertEqual((self._status()[0], self._notices("Mögliches Storno")), (Decimal(0), []))

    def test_delivery_of_another_purchase_gives_no_cancellation_notice(self, _link):
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        self._deliver("inbound", "0.608", date(2026, 6, 3))
        self._fetch([cash("kauf", "-120.00", KAUF), cash("storno", "120.00", KAUF, "2026-06-04", "2026-06-04"),
                     cash("zweiter", "-121.00", KAUF, "2026-06-09", "2026-06-11")])
        self.assertEqual((self._status()[0], self._notices("Mögliches Storno")), (Decimal("0.608"), []), "die Einlieferung gilt als zweiter Kauf")

    def test_later_outbound_delivery_does_not_end_the_cancellation_notice(self, _link):
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self._commit("abrechnung.pdf", SETTLEMENT)
        self._fetch([cash("storno", "120.00", KAUF, "2026-06-03", "2026-06-03")])
        self._fetch([cash("zweiter", "-121.00", KAUF, "2026-06-09", "2026-06-11")])
        self._deliver("outbound", "0.608", date(2026, 6, 25))
        self.assertEqual(len(self._notices("Mögliches Storno")), 1)

    def test_cancellation_notice_ends_with_the_recorded_outbound_delivery(self, _link):
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self._commit("abrechnung.pdf", SETTLEMENT)
        self._fetch([cash("storno", "120.00", KAUF, "2026-06-03", "2026-06-03")])
        self.assertEqual(self._status(), (Decimal("0.608"), 1))
        self._deliver("outbound", "0.608", date(2026, 6, 4))
        self.assertEqual(self._status(), (Decimal(0), 0))
        self.assertEqual(self.workflow.confirm_online_balances("owner", self.fetched), [])

    def test_all_assignments_are_released_in_one_run(self, _link):
        self._commit("abrechnung.pdf", SETTLEMENT)
        self._fetch([cash("kauf", "-120.00", KAUF), cash("einlage", "250.00", "Max Muster", "2026-06-01", "2026-06-01")])
        self._commit("auszug.pdf", STATEMENT_WITH_QUANTITY)
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        released = self.workflow.release_document_assignments(ReleaseDocumentAssignments(revision, (), True))
        self.assertEqual((len(released.released_assignment_ids), released.retained), (3, ()))
        self.assertEqual(self._query("SELECT DISTINCT status FROM document_assignments"), [("open",)])

    def _status(self):
        shares = [Decimal(row[0]) for row in self._query("SELECT quantity_decimal FROM positions WHERE account_id=? AND quantity_decimal IS NOT NULL",
                                                         self.depot.account_id)]
        return sum(shares, Decimal(0)), self._query("SELECT count(*) FROM event_completeness_items WHERE item_text LIKE 'Mögliches Storno%'")[0][0]

    def test_sale_for_the_same_amount_is_no_cancellation(self, _link):
        self._fetch(quantities={ISIN: ("BASF SE", "1")}, day="2026-05-29")
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self._fetch([cash("verkauf", "120.00", KAUF, "2026-06-05", "2026-06-09")])
        self.assertEqual(self._holding("2026-06-30")[0], "1.000", "ohne Verkaufsbeleg gleicht sich beides aus")
        sale = self._commit("verkauf.pdf", SALE.replace("02.06.2026", "05.06.2026").replace("04.06.2026", "09.06.2026"))
        self.assertEqual(self._holding("2026-06-30")[0], "1.000")
        self.assertEqual(len(self._purchases()), 1)
        self.assertEqual(self._query("SELECT quantity_decimal FROM sale_lot_allocations"), [("0.608",)], "der Verkauf verbraucht die Tranche")
        self._fetch([cash("rueckkauf", "-120.00", KAUF, "2026-06-12", "2026-06-16")])
        self.assertEqual(self._holding("2026-06-30")[0], "1.608", "Rückkauf zum gleichen Betrag zählt")
        self._rollback(sale.import_id)
        self.assertEqual(self._holding("2026-06-30")[0], "1.608", "ohne Verkaufsbeleg hebt die Gutschrift wieder einen Kauf auf")
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_cancellation_of_a_documented_purchase_is_pointed_out(self, _link):
        kauf, storno = cash("kauf", "-120.00", KAUF), cash("storno", "120.00", KAUF, "2026-06-03", "2026-06-03")
        self._fetch([kauf])
        settled = self._commit("abrechnung.pdf", SETTLEMENT)
        self.assertEqual(self._status(), (Decimal("0.608"), 0))
        cancelled = self._fetch([storno])
        self.assertEqual(self._status(), (Decimal("0.608"), 1))
        warning, = self.workflow.confirm_online_balances("owner", self.fetched)
        self.assertIn("möglicherweise storniert", warning)
        self._rollback(settled.import_id)
        self.assertEqual(self._status(), (Decimal(0), 0), "ohne Beleg wirkt das Storno")
        self._commit("abrechnung-2.pdf", SETTLEMENT + "\n")
        self.assertEqual(self._status(), (Decimal("0.608"), 1), "Beleg nach dem Storno: nie still")
        self._rollback(cancelled.import_id)
        self.assertEqual(self._status(), (Decimal("0.608"), 0))

    def test_statement_keeps_the_shares_when_fetch_and_settlement_are_rolled_back(self, _link):
        fetched = self._fetch([cash("kauf", "-120.00", KAUF)])
        settled = self._commit("abrechnung.pdf", SETTLEMENT)
        statement = self._commit("auszug.pdf", STATEMENT_WITH_QUANTITY)
        self._rollback(fetched.import_id, settled.import_id)
        self.assertEqual(self._purchases(), [(self.depot.account_id, "0.608", "2026-06-02", "-120")])
        self._rollback(statement.import_id)
        self.assertEqual((self._purchases(), self._lots()), ([], []))
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_statement_keeps_the_shares_but_not_the_cost_of_a_rolled_back_settlement(self, _link):
        """V10-481: Abrechnung, Abruf, Auszug; die Abrechnung hat Stücke und Einstand angelegt."""
        settled = self._commit("abrechnung.pdf", SETTLEMENT)
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self._commit("auszug.pdf", STATEMENT_WITH_QUANTITY)
        self._rollback(settled.import_id)
        self.assertEqual(self._lots(), [("0.608", None, None, None, None)])
        self._commit("abrechnung-2.pdf", SETTLEMENT + "\n")
        self.assertEqual((len(self._purchases()), self._lots()), (1, [("0.608", "120", "EUR", "0", "EUR")]))
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_online_purchase_returns_when_settlement_and_then_statement_are_rolled_back(self, _link):
        settled = self._commit("abrechnung.pdf", SETTLEMENT)
        self._fetch([cash("kauf", "-120.00", KAUF)])
        statement = self._commit("auszug.pdf", STATEMENT_WITH_QUANTITY)
        self._rollback(settled.import_id)
        self._rollback(statement.import_id)
        self.assertEqual(self._purchases(), [(self.depot.account_id, "0.608", "2026-06-02", "-120")])
        self.assertEqual(self._lots(), [("0.608", None, None, None, None)])
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_small_part_without_cost_keeps_the_performance_of_the_documented_shares(self, _link):
        """V10-482: Bank meldet eine neue Rate vor deren Abrechnung (wie beim FNZ-Onlineabruf)."""
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        self._commit("kauf.pdf", TRADE)  # 2 Stück zu 120 EUR
        self._fetch([cash("kauf", "-120.00", KAUF.replace("0,608", "2"))])

        def value(day, quantity):
            self._fetch(quantities={ISIN: ("BASF SE", quantity)}, day=day)  # Kurswert laut Bank immer 100 EUR
            view = self.workflow.get_depot_holdings(date.fromisoformat(day), (self.depot.account_id,), include_history=False)
            return view, view.items[0].valuation
        _view, full = value("2026-06-10", "2")
        self.assertEqual((full.purchase_source, full.gain_loss.display(2), full.uncovered_quantity), ("fifo", "-20.00", None))
        view, part = value("2026-06-20", "2.2")
        self.assertEqual((part.purchase_source, part.uncovered_quantity.display(3), part.market_value.display(2)), ("partial", "0.200", "100.00"))
        self.assertEqual((part.purchase_value.display(2), part.gain_loss.display(2)), ("120.00", "-29.09"), "2 von 2,2 Stück")
        self.assertEqual(part.return_ratio, part.gain_loss / part.purchase_value)
        self.assertIsNone(view.items[0].fifo_cost_basis, "Einstand des ganzen Bestands bleibt unbekannt")
        ratio, = {item.ratio.display(4) for item in view.returns_with_calculated}
        self.assertEqual(ratio, part.return_ratio.display(4))
        page = self._page("/neu/bestand?date=2026-06-20")
        self.assertIn("0,2 Stück ohne Kaufpreis", page)
        self.assertIn("nur belegte Stücke", page)
        self.assertIn("Für einzelne Stücke fehlt noch der Kaufpreis", self._page("/neu/?date=2026-06-20"))
        # V10-483: auch Wertpapierseite, alte Bestandsseite und CSV nennen die fehlenden Stücke.
        for url in (f"/neu/wertpapier/{self.instrument.instrument_id}?date=2026-06-20", "/depot-bestand?date=2026-06-20", "/depots?date=2026-06-20"):
            self.assertIn("0,2 Stück ohne Kaufpreis", self._page(url), url)
        self.assertRegex(self._page("/neu/bestand/export.csv?date=2026-06-20"), r"EUR;0\.2\s")
        _view, split = value("2026-06-25", "4")
        self.assertEqual((split.purchase_value, split.gain_loss, split.uncovered_quantity), (None, None, None), "z. B. nicht gebuchter Split")
        _view, less = value("2026-06-28", "1.9")
        self.assertEqual((less.purchase_value, less.uncovered_quantity), (None, None), "fehlender Verkauf ist kein fehlender Kaufpreis")

    def test_released_settlement_and_deleted_delivery_bring_the_online_purchase_back(self, _link):
        self._commit("abrechnung.pdf", SETTLEMENT)
        self._fetch([cash("kauf", "-120.00", KAUF)])
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.release_document_assignments(ReleaseDocumentAssignments(revision, (), True))
        self.assertEqual(self._lots(), [("0.608", None, None, None, None)])
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_deleted_delivery_by_hand_brings_the_online_purchase_back(self, _link):
        self._deliver("inbound", "0.608", date(2026, 6, 3))
        self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual(self._purchases(), [])
        delivery, = self.workflow.list_security_deliveries(self.depot.account_id)
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.delete_security_delivery(delivery.delivery_id, revision)
        self.assertEqual(len(self._purchases()), 1)
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_manual_category_keeps_the_shares_in_either_order_of_rollback(self, _link):
        settled = self._commit("abrechnung.pdf", SETTLEMENT)
        fetched = self._fetch([cash("kauf", "-120.00", KAUF)])
        (event_id,), = self._query("SELECT event_id FROM events WHERE kind='BUY'")
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "expense", revision))
        self._rollback(fetched.import_id)
        self._rollback(settled.import_id)
        self.assertEqual(self._purchases(), [(self.depot.account_id, "0.608", "2026-06-02", "-120")])
        self.assertEqual(self._lots(), [("0.608", None, None, None, None)], "Einstand gehört zur zurückgenommenen Abrechnung")
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def _classified_and_rolled_back(self):
        """V10-493: Wartender Kauf, von Hand eingeordnet; die Rücknahme des Abrufs lässt nur die Geldbuchung stehen."""
        self._deliver("inbound", "0.608", date(2026, 6, 3))
        fetched = self._fetch([cash("kauf", "-120.00", KAUF)])
        (event_id,), = self._query("SELECT e.event_id FROM events e JOIN positions p USING(event_id) WHERE p.amount_decimal='-120'")
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "expense", revision))
        self._rollback(fetched.import_id)
        self.assertEqual(self._notices("Stücke schon eingeliefert"), [])
        return event_id

    def _delete_delivery(self):
        delivery, = self.workflow.list_security_deliveries(self.depot.account_id)
        revision, = self._query("SELECT data_revision FROM app_state")[0]
        self.workflow.delete_security_delivery(delivery.delivery_id, revision)

    def test_fetching_again_restores_the_waiting_purchase(self, _link):
        event_id = self._classified_and_rolled_back()
        again = self._fetch([cash("kauf", "-120.00", KAUF)])
        self.assertEqual(self._query("SELECT count(*) FROM positions WHERE amount_decimal='-120'"), [(1,)])
        self.assertEqual(len(self._notices("Stücke schon eingeliefert")), 1)
        self.assertEqual(self._purchases(), [])
        self._delete_delivery()
        self.assertEqual(self._purchases(), [(self.depot.account_id, "0.608", "2026-06-02", "-120")])
        self.assertEqual(self._query("SELECT event_id FROM events WHERE kind='BUY'"), [(event_id,)])
        self.assertEqual(self.workflow.check_integrity().findings, ())
        self._rollback(again.import_id)
        self.assertEqual(len(self._purchases()), 1, "die Einordnung von Hand hält Vorgang und Stücke wie bisher")
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_fetching_twice_again_books_the_shares_once(self, _link):
        self._classified_and_rolled_back()
        for _ in range(2):
            self._fetch([cash("kauf", "-120.00", KAUF)])
        self._delete_delivery()
        self.assertEqual(self._status()[0], Decimal("0.608"))
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_another_line_does_not_take_over_the_remaining_booking(self, _link):
        self._classified_and_rolled_back()
        job = self._fetch([cash("anderer", "-120.00", KAUF)])
        self.assertEqual(self._query("SELECT count(*) FROM import_contributions WHERE import_id=?", job.import_id), [(0,)])
        self.assertEqual(self._notices("Stücke schon eingeliefert"), [])

    def test_settlement_after_a_partial_delivery_still_completes_the_cost(self, _link):
        self._fetch(quantities={ISIN: ("BASF SE", "0")}, day="2026-05-29")
        fetched = self._fetch([cash("kauf", "-120.00", KAUF)])
        self._deliver("outbound", "0.304", date(2026, 6, 5))
        settled = self._commit("abrechnung.pdf", SETTLEMENT)
        self.assertEqual(self._lots(), [("0.608", "120", "EUR", "0", "EUR")])
        self.assertEqual(self._holding("2026-06-30")[:2], ("0.304", "60.00"))
        self._rollback(settled.import_id)
        self.assertEqual(self._lots(), [("0.608", None, None, None, None)])
        plan = self.workflow.preview_rollback(RollbackSelection((fetched.import_id,)))
        self.assertIn("Auslieferung", " ".join(plan.unresolved_dependencies))

    def test_dates_at_the_calendar_limits_do_not_fail(self, _link):
        for day in (date(1, 1, 15), date(9999, 12, 31)):
            self.assertEqual(self.workflow.list_unbooked_stock_changes(self.depot.account_id, day), ())
            self.assertEqual(self.workflow.list_pending_purchases(self.depot.account_id, day), ())
        client = create_app(self.workflow, profile="test-web").test_client()
        for day in ("0001-01-15", "1899-12-31", "9999-12-31"):
            self.assertEqual(client.get(f"/neu/?date={day}", base_url="http://127.0.0.1:8765").status_code, 200, day)

    def test_other_unexplained_stock_keeps_the_cost_open(self, _link):
        self._earlier_purchase()
        self._fetch(quantities={ISIN: ("BASF SE", "2")}, day="2026-06-04")
        self._commit("abrechnung.pdf", SETTLEMENT)
        self.assertEqual(self._holding("2026-06-30"), ("2.000", None, False))
        self.assertIn("Zugang laut Bank", self._tile())


if __name__ == "__main__":
    unittest.main()
