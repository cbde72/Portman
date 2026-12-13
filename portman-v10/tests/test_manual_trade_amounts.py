"""Fehlende Trade-Beträge manuell nachtragen (Nutzerauftrag 10. Dezember 2026): Regeln, Protokoll, Ändern, Löschen,
Rückgängig, Wirkung in den Trades und Web-Fenster."""
from datetime import date
from html import unescape
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (AccountInput, ApplicationError, ErrorCode, InstrumentInput,
                                               ManualTradeAmountInput)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/neu/analyse"}
DAY = date(2025, 3, 3)


class ManualTradeAmountTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A", None), None).account_id
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank A", "EUR"), None).account_id
        self.fund = self.store.save_instrument(InstrumentInput("Fonds A", "fund", "EUR"), None).instrument_id
        # Sparplankauf ohne Geldbuchung (wie FNZ) und Kauf mit Geldbuchung.
        self.store.save_event(PersistedEventInput(EventInput("plan", "BUY", DAY), (
            PositionInput("plan-q", self.depot, DAY, instrument_id=self.fund, quantity=ExactValue("0.5")),)))
        self.store.save_event(PersistedEventInput(EventInput("paid", "BUY", DAY), (
            PositionInput("paid-q", self.depot, DAY, instrument_id=self.fund, quantity=ExactValue("1")),
            PositionInput("paid-c", self.giro, DAY, "EUR", ExactValue("-100")))))
        self.store.save_event(PersistedEventInput(EventInput("cash", "CASH_BOOKING", DAY), (
            PositionInput("cash-c", self.giro, DAY, "EUR", ExactValue("5")),)))
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)

    def revision(self):
        return self.workflow.list_imports(None, 1).data_revision

    def save(self, amount, note=None, event_id="plan", currency="EUR"):
        return self.workflow.save_manual_trade_amount(ManualTradeAmountInput(event_id, ExactValue(amount), currency, note,
                                                                             self.revision()))

    def history(self):
        return [(item.operation, json.loads(item.before_json) if item.before_json else None,
                 json.loads(item.after_json) if item.after_json else None)
                for item in reversed(self.workflow.list_audit_changes("manual_trade_amount", "plan", None, 50).items)]

    def test_save_change_delete_and_undo_are_logged(self):
        created = self.save("49.9", "laut Abrechnung")
        self.assertEqual((created.amount.text, created.currency, created.note, created.revision), ("49.9", "EUR", "laut Abrechnung", 1))
        changed = self.save("50")
        self.assertEqual((changed.amount.text, changed.note, changed.revision), ("50", None, 2))
        self.assertEqual(self.save("50").revision, 2, "gleicher Stand: keine neue Änderung")
        restored = self.workflow.undo_manual_trade_amount("plan", self.revision())
        self.assertEqual((restored.amount.text, restored.note), ("49.9", "laut Abrechnung"), "Rückgängig: Stand davor")
        self.workflow.delete_manual_trade_amount("plan", self.revision())
        self.assertEqual(self.workflow.list_manual_trade_amounts(), ())
        again = self.workflow.undo_manual_trade_amount("plan", self.revision())
        self.assertEqual(again.amount.text, "49.9", "auch eine Löschung ist rückgängig zu machen")
        operations = [entry[0] for entry in self.history()]
        self.assertEqual(operations, ["create", "update", "update", "delete", "create"])
        changes = list(reversed(self.workflow.list_audit_changes("manual_trade_amount", "plan", None, 50).items))
        self.assertEqual(self.history()[2][2]["undo_of"], changes[1].audit_id, "verweist auf die rückgängig gemachte Änderung")
        self.assertIsNone(self.history()[3][2])

    def test_rules_reject_cash_bookings_other_kinds_bad_values_and_stale_revision(self):
        cases = ((lambda: self.save("10", event_id="paid"), ErrorCode.VALIDATION_ERROR, "bereits eine Geldbuchung"),
                 (lambda: self.save("10", event_id="cash"), ErrorCode.VALIDATION_ERROR, "nur für Käufe"),
                 (lambda: self.save("0"), ErrorCode.VALIDATION_ERROR, "größer als 0"),
                 (lambda: self.save("-5"), ErrorCode.VALIDATION_ERROR, "größer als 0"),
                 (lambda: self.save("5", currency="Euro"), ErrorCode.VALIDATION_ERROR, "Währung"),
                 (lambda: self.save("5", event_id="missing"), ErrorCode.NOT_FOUND, "nicht gefunden"),
                 (lambda: self.workflow.undo_manual_trade_amount("plan", self.revision()), ErrorCode.NOT_FOUND, "Keine Änderung"),
                 (lambda: self.workflow.save_manual_trade_amount(ManualTradeAmountInput(
                     "plan", ExactValue("5"), "EUR", None, self.revision() - 1)), ErrorCode.STALE_REVISION, "geändert"))
        for action, code, text in cases:
            with self.subTest(text=text), self.assertRaises(ApplicationError) as raised:
                action()
            self.assertEqual(raised.exception.code, code)
            self.assertIn(text, raised.exception.message)
        self.assertEqual(self.workflow.list_manual_trade_amounts(), ())

    def test_trade_analysis_counts_manual_amount_as_known_and_marks_it(self):
        before = self.workflow.get_trade_analysis(2025)
        self.assertEqual((before.buys.amount, before.buys.status, before.buys.manual_count), (RationalAmount(100), "incomplete", 0))
        self.save("49.9", "laut Abrechnung")
        after = self.workflow.get_trade_analysis(2025)
        self.assertEqual((after.buys.amount, after.buys.status, after.buys.manual_count),
                         (RationalAmount.from_decimal("149.9"), "complete", 1))
        row = next(item for item in after.trades if item.event_id == "plan")
        self.assertEqual((row.volume, row.manual, row.manual_note), (RationalAmount.from_decimal("49.9"), True, "laut Abrechnung"))
        self.assertEqual(after.months[2].buys.manual_count, 1)

    def test_printed_settlement_counts_until_a_manual_amount_overrides_it(self):
        """12.12.2026: ohne Geldbuchung gilt der gedruckte Abrechnungsbetrag (wie Kapital/Rendite), Nachtrag hat Vorrang."""
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO event_components(component_id,event_id,component_type,component_subtype,"
                               "amount_decimal,currency) VALUES('plan-s','plan','trade_value','settlement_amount','-48.5','EUR')")
        self.assertEqual([(item.event_id, item.amount.text, item.currency) for item in self.workflow.list_printed_trade_amounts()],
                         [("plan", "48.5", "EUR")], "ohne Vorzeichen; Kauf mit Geldbuchung nicht dabei")
        printed = self.workflow.get_trade_analysis(2025)
        self.assertEqual((printed.buys.amount, printed.buys.status), (RationalAmount.from_decimal("148.5"), "complete"))
        row = next(item for item in printed.trades if item.event_id == "plan")
        self.assertEqual((row.volume, row.printed, row.manual), (RationalAmount.from_decimal("48.5"), True, False))
        self.save("49.9")
        row = next(item for item in self.workflow.get_trade_analysis(2025).trades if item.event_id == "plan")
        self.assertEqual((row.volume, row.printed, row.manual), (RationalAmount.from_decimal("49.9"), False, True))

    def test_entry_disappears_with_its_event_and_stays_in_the_log(self):
        self.save("49.9")
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM positions WHERE event_id='plan'")
            connection.execute("DELETE FROM events WHERE event_id='plan'")
        self.assertEqual(self.workflow.list_manual_trade_amounts(), ())
        self.assertEqual([entry[0] for entry in self.history()], ["create"])
        # Prüfbefund 5: Rückgängig ohne Wirkung wird abgelehnt, ohne Protokolleintrag und ohne neue Datenrevision.
        revision = self.revision()
        with self.assertRaises(ApplicationError) as error:
            self.workflow.undo_manual_trade_amount("plan", revision)
        self.assertEqual(error.exception.code, ErrorCode.NOT_FOUND)
        self.assertEqual((self.revision(), [entry[0] for entry in self.history()]), (revision, ["create"]))

    def test_contradicting_printed_amounts_stay_unknown_in_trades_and_bridge(self):
        """Prüfbefund 4: +48,5 und −48,5 gedruckt → Reiter und Kapital/Rendite einheitlich unbekannt."""
        with self.store.transaction() as connection:
            connection.executemany("INSERT INTO event_components(component_id,event_id,component_type,component_subtype,"
                                   "amount_decimal,currency) VALUES(?,'plan','trade_value','settlement_amount',?,'EUR')",
                                   (("plan-a", "48.5"), ("plan-b", "-48.5")))
        self.assertEqual(self.workflow.list_printed_trade_amounts(), ())
        row = next(item for item in self.workflow.get_trade_analysis(2025).trades if item.event_id == "plan")
        self.assertEqual((row.volume, row.printed), (None, False))

    def test_web_dialog_save_and_undo(self):
        client = create_app(self.workflow, profile="test-web").test_client()
        page = client.get("/neu/analyse?tab=trades&date=31.12.2025", base_url=BASE_URL)
        html = unescape(page.get_data(as_text=True))
        self.assertIn('id="nachtragen-dialog"', html)
        link = re.search(r'hx-get="([^"]+)" hx-target="#nachtragen-body" title="unvollständig – fehlende Beträge nachtragen"', html)
        self.assertIsNotNone(link, "Käufe: „unvollständig“ öffnet das Fenster")
        dialog = unescape(client.get(link.group(1).replace("&amp;", "&"), base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("Daten nachtragen", dialog)
        self.assertEqual(dialog.count('class="fill-item"'), 1, "nur der Kauf ohne Geldbuchung")
        fields = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', dialog))
        fields.update(amount="1.049,90", note="laut Abrechnung", action="save")
        response = client.post("/neu/nachtragen/trade-amount", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertEqual(response.status_code, 303)
        self.assertIn("manual_ok=", response.headers["Location"])
        self.assertEqual(self.workflow.list_manual_trade_amounts()[0].amount.text, "1049.9")
        after = unescape(client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("Betrag übernommen und dauerhaft gespeichert.", after)
        self.assertIn("1 manuell ergänzt", after)
        self.assertIn("1.149,90\xa0€", after)
        stale = dict(fields, action="undo")
        response = client.post("/neu/nachtragen/trade-amount", base_url=BASE_URL, headers=HEADERS, data=stale)
        self.assertIn("manual_error=", response.headers["Location"], "alter Datenstand wird abgelehnt")
        dialog = unescape(client.get(link.group(1).replace("&amp;", "&"), base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("Protokoll (1)", dialog)
        self.assertIn("nachher 1.049,90 €", dialog)
        fields = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', dialog), action="undo")
        response = client.post("/neu/nachtragen/trade-amount", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertIn("manual_ok=", response.headers["Location"])
        self.assertEqual(self.workflow.list_manual_trade_amounts(), ())
        invalid = dict(fields, action="save", amount="abc")
        response = client.post("/neu/nachtragen/trade-amount", base_url=BASE_URL, headers=HEADERS, data=invalid)
        self.assertIn("manual_error=", response.headers["Location"])
        foreign = dict(fields, next="https://example.org/")
        response = client.post("/neu/nachtragen/trade-amount", base_url=BASE_URL, headers=HEADERS, data=foreign)
        self.assertTrue(response.headers["Location"].startswith("/neu/analyse"), "nur Rücksprung innerhalb /neu")


    def test_sale_for_depot_fees_is_stored_logged_and_set_in_the_dialog(self):
        """13.12.2026: Bank verkauft Anteile ohne Geldbuchung für VL-Depotgebühren – Art „fee“ am Nachtrag."""
        self.store.save_event(PersistedEventInput(EventInput("vl-fee", "SELL", DAY), (
            PositionInput("vl-fee-q", self.depot, DAY, instrument_id=self.fund, quantity=ExactValue("-0.1")),)))
        with self.assertRaises(ApplicationError) as buy:
            self.workflow.save_manual_trade_amount(ManualTradeAmountInput("plan", ExactValue("10"), "EUR", None,
                                                                          self.revision(), "fee"))
        self.assertEqual(buy.exception.code, ErrorCode.VALIDATION_ERROR, "Gebührenzahlung nur bei Verkäufen")
        with self.assertRaises(ApplicationError) as unknown:
            self.workflow.save_manual_trade_amount(ManualTradeAmountInput("vl-fee", ExactValue("10"), "EUR", None,
                                                                          self.revision(), "gift"))
        self.assertEqual(unknown.exception.code, ErrorCode.VALIDATION_ERROR)
        plain = self.save("10", event_id="vl-fee")
        self.assertIsNone(plain.purpose)
        fee = self.workflow.save_manual_trade_amount(ManualTradeAmountInput("vl-fee", ExactValue("10"), "EUR", None,
                                                                            self.revision(), "fee"))
        self.assertEqual((fee.purpose, fee.revision), ("fee", 2), "nur die Art geändert → eigene Änderung")
        log = [json.loads(item.after_json or "null")
               for item in reversed(self.workflow.list_audit_changes("manual_trade_amount", "vl-fee", None, 10).items)]
        self.assertEqual([state["purpose"] for state in log], [None, "fee"])
        undone = self.workflow.undo_manual_trade_amount("vl-fee", self.revision())
        self.assertIsNone(undone.purpose, "Rückgängig stellt die Art mit her")
        row = next(item for item in self.workflow.get_trade_analysis(2025, ()).trades if item.event_id == "vl-fee")
        self.assertEqual((row.manual, row.manual_purpose), (True, None))

        client = create_app(self.workflow, profile="test-web").test_client()
        dialog = unescape(client.get("/neu/nachtragen/trades?year=2025&event=vl-fee", base_url=BASE_URL).get_data(as_text=True))
        self.assertIn('name="purpose" value="fee"', dialog, "Verkauf: Häkchen Gebührenzahlung")
        self.assertNotIn("checked", dialog)
        fields = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', dialog), amount="10,00", action="save")
        response = client.post("/neu/nachtragen/trade-amount", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertIn("manual_ok=", response.headers["Location"])
        self.assertEqual(self.workflow.list_manual_trade_amounts()[-1].purpose, "fee")
        dialog = unescape(client.get("/neu/nachtragen/trades?year=2025&event=vl-fee", base_url=BASE_URL).get_data(as_text=True))
        self.assertIn(" checked>", dialog)
        self.assertIn("Gebührenzahlung", dialog)
        self.assertIn("(Gebühr)", dialog, "Protokoll zeigt die Art")
        fields.pop("purpose")
        fields["data_revision"] = str(self.revision())
        client.post("/neu/nachtragen/trade-amount", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertIsNone(self.workflow.list_manual_trade_amounts()[-1].purpose, "Häkchen entfernt → gewöhnlicher Verkauf")
        buy = unescape(client.get("/neu/nachtragen/trades?year=2025&event=plan", base_url=BASE_URL).get_data(as_text=True))
        self.assertNotIn('name="purpose"', buy, "kein Häkchen bei Käufen")


    def test_document_with_zero_payment_blocks_manual_amount(self):
        """13.12.2026 (Nutzerbefund): FNZ-Verkauf für VL-Entgelt/Vorabpauschale – Zahlungsbetrag 0, Gebühr belegt.
        Ein Nachtrag zählte zusätzlich (Entnahme bzw. doppelte Gebühr); er wird abgelehnt, ein alter Eintrag gewarnt."""
        self.store.save_event(PersistedEventInput(EventInput("vl-fee", "SELL", DAY), (
            PositionInput("vl-fee-q", self.depot, DAY, instrument_id=self.fund, quantity=ExactValue("-0.1")),)))
        with self.store.transaction() as connection:
            connection.executemany("INSERT INTO event_components(component_id,event_id,component_type,component_subtype,"
                                   "amount_decimal,currency) VALUES(?, 'vl-fee', ?, ?, ?, 'EUR')",
                                   (("vl-s", "trade_value", "settlement_amount", "0"), ("vl-f", "fee", "vl_contract_fee", "10")))
        with self.assertRaises(ApplicationError) as blocked:
            self.save("10", event_id="vl-fee")
        self.assertEqual(blocked.exception.code, ErrorCode.VALIDATION_ERROR)
        self.assertIn("Zahlungsbetrag 0,00", blocked.exception.message)
        row = next(item for item in self.workflow.get_trade_analysis(2025).trades if item.event_id == "vl-fee")
        self.assertEqual((row.volume, row.printed, row.printed_zero, row.manual), (RationalAmount(0), True, True, False))

        client = create_app(self.workflow, profile="test-web").test_client()
        url = "/neu/nachtragen/trades?year=2025&event=vl-fee"
        dialog = unescape(client.get(url, base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("Nichts nachzutragen", dialog)
        self.assertNotIn('name="amount"', dialog, "kein Eingabefeld")
        # Eintrag aus der Zeit vor der Sperre: Warnung und nur Löschen.
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO manual_trade_amounts(event_id,amount_decimal,currency,note,purpose,revision,"
                               "data_revision,updated_at) VALUES('vl-fee','10','EUR',NULL,'fee',1,1,'2026-12-13T00:00:00+00:00')")
        dialog = unescape(client.get(url, base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("zählt zusätzlich und sollte gelöscht werden", dialog)
        self.assertNotIn('name="amount"', dialog)
        fields = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', dialog))
        self.assertEqual(fields.get("action"), "delete")
        response = client.post("/neu/nachtragen/trade-amount", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertIn("manual_ok=", response.headers["Location"])
        self.assertEqual(self.workflow.list_manual_trade_amounts(), ())


if __name__ == "__main__":
    unittest.main()
