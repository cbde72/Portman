"""V10-209: Webformular für Ein-/Auslieferungen und Depotüberträge auf der Depotseite."""
from datetime import date
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, InstrumentInput, OpeningBalanceInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL}


class WebDeliveryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput("Depot Alt", "position", "depot", "Bank A"), None)
        self.target = self.store.save_account(AccountInput("Depot Neu", "position", "depot", "Bank B"), None)
        self.fund = self.store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        self.store.record_opening(OpeningBalanceInput("start", self.depot.account_id, date(2025, 12, 31),
                                                      instrument_id=self.fund.instrument_id, quantity=ExactValue("10"),
                                                      acquisition_cost=ExactValue("1000"), cost_currency="EUR"))
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _page(self, account):
        return self.client.get(f"/accounts/{account.account_id}", base_url=BASE_URL).get_data(as_text=True)

    @staticmethod
    def _value(html, name):
        return re.search(rf'name="{name}" value="([^"]*)"', html).group(1)

    def _form(self, account):
        return self.client.get(f"/accounts/{account.account_id}/deliveries/new", base_url=BASE_URL).get_data(as_text=True)

    def _post(self, account, **fields):
        html = self._form(account)
        data = {"_csrf_token": self._value(html, "_csrf_token"), "delivery_id": self._value(html, "delivery_id"),
                "expected_data_revision": self._value(html, "expected_data_revision"),
                "instrument_id": self.fund.instrument_id, **fields}
        return self.client.post(f"/accounts/{account.account_id}/deliveries", base_url=BASE_URL, headers=HEADERS, data=data)

    def test_inbound_with_comma_quantity_and_known_cost_is_listed(self):
        response = self._post(self.depot, kind="inbound", quantity="2,5", effective_date="2026-02-01",
                              acquired_on="2019-03-01", acquisition_cost="250", cost_currency="EUR", note="Depotwechsel")
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        page = self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Lieferung gespeichert.", page)
        self.assertIn("Einlieferung von extern (Zugang)", page)
        self.assertIn("+2.5", page)
        delivery, = self.workflow.list_security_deliveries(self.depot.account_id)
        self.assertEqual((delivery.quantity.text, delivery.cost_basis_status, delivery.note), ("2.5", "known", "Depotwechsel"))

    def test_resubmitting_the_same_form_books_once(self):
        html = self._form(self.depot)
        fields = {"_csrf_token": self._value(html, "_csrf_token"), "delivery_id": self._value(html, "delivery_id"),
                  "expected_data_revision": self._value(html, "expected_data_revision"), "kind": "outbound",
                  "instrument_id": self.fund.instrument_id, "quantity": "1", "effective_date": "2026-02-01"}
        first = self.client.post(f"/accounts/{self.depot.account_id}/deliveries", base_url=BASE_URL, headers=HEADERS, data=fields)
        again = self.client.post(f"/accounts/{self.depot.account_id}/deliveries", base_url=BASE_URL, headers=HEADERS, data=fields)
        self.assertEqual((first.status_code, again.status_code), (303, 303))
        self.assertEqual(len(self.workflow.list_security_deliveries(self.depot.account_id)), 1)

    def test_transfer_appears_on_both_depot_pages(self):
        response = self._post(self.depot, kind="transfer", quantity="4", effective_date="2026-02-01",
                              destination_account_id=self.target.account_id)
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        source, target = self._page(self.depot), self._page(self.target)
        self.assertIn("Depot Neu", self._form(self.depot), "Zieldepot nur auf der Formularseite wählbar")
        self.assertIn("Übertrag in eigenes Depot (Abgang)", source)
        self.assertIn("Depot Neu", source)
        self.assertIn("Übertrag in eigenes Depot (Zugang)", target)
        self.assertIn("Depot Alt", target)

    def test_errors_are_explained_and_store_nothing(self):
        for fields, message, status in (
            ({"kind": "outbound", "quantity": "11", "effective_date": "2026-02-01"}, "übersteigt den bekannten Bestand", 400),
            ({"kind": "", "quantity": "1", "effective_date": "2026-02-01"}, "Art der Lieferung", 400),
            ({"kind": "transfer", "quantity": "1", "effective_date": "2026-02-01"}, "destination_account_id", 400),
            ({"kind": "inbound", "quantity": "1", "effective_date": "2026-02-01", "expected_data_revision": "1"},
             "inzwischen geändert", 409),
        ):
            response = self._post(self.depot, **fields)
            self.assertEqual(response.status_code, status, fields)
            self.assertIn(message, response.get_data(as_text=True))
        self.assertEqual(self.workflow.list_security_deliveries(), ())

    def test_delete_and_stale_delete(self):
        self._post(self.depot, kind="outbound", quantity="3", effective_date="2026-02-01")
        delivery, = self.workflow.list_security_deliveries(self.depot.account_id)
        html = self._page(self.depot)
        token = self._value(html, "_csrf_token")
        url = f"/accounts/{self.depot.account_id}/deliveries/{delivery.delivery_id}/delete"
        stale = self.client.post(url, base_url=BASE_URL, headers=HEADERS, data={"_csrf_token": token, "expected_data_revision": "1"})
        self.assertEqual(stale.status_code, 409)
        done = self.client.post(url, base_url=BASE_URL, headers=HEADERS,
                                data={"_csrf_token": token, "expected_data_revision": self._value(html, "expected_data_revision")})
        self.assertEqual(done.status_code, 303)
        self.assertEqual(self.workflow.list_security_deliveries(), ())
        self.assertIn("Noch keine Lieferungen", self._page(self.depot))

    def test_open_transfer_leg_is_listed_with_reason_and_can_be_paired_again(self):
        """Parserauftrag 4.42: offener Übertragsbeleg im eingeklappten Abschnitt, Paarung erneut anstoßbar."""
        depot = self.store.save_account(AccountInput(
            "Depot Beleg", "position", "depot", "ING", identifiers=(AccountIdentifier("depot_number", "ing", "8000000001"),)), None)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) "
                               "VALUES('leg-import','2026-01-01T00:00:00+00:00','committed',1)")
            connection.execute(
                "INSERT INTO security_transfer_legs(leg_id,import_id,bank,direction,isin,quantity_decimal,transfer_date,"
                "depot_number,reference,created_at) VALUES('leg1','leg-import','ing','inbound','DE0008474511','3',"
                "'2026-02-02','8000000001','A-1','2026-01-01T00:00:00+00:00')")
        html = self._page(depot)
        self.assertIn('id="transfer-legs"', html)
        self.assertNotIn('id="transfer-legs" open', html)
        self.assertIn("1, 1 offen", html)
        self.assertIn("Kein passender Gegenbeleg übernommen", html)
        token = self._value(html, "_csrf_token")
        response = self.client.post(f"/accounts/{depot.account_id}/transfer-legs/pair", base_url=BASE_URL, headers=HEADERS,
                                    data={"_csrf_token": token})
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()


class WebDepotFoldTests(WebDeliveryTests):
    """Nutzerwunsch 19.11.2026: Abschnitte der Depotseite standardmäßig eingeklappt, Geldkonten unverändert."""

    def test_depot_sections_start_collapsed_and_open_on_error(self):
        html = self._page(self.depot)
        for section in ("holdings", "deliveries", "opening", "rename", "delete", "deactivate"):
            self.assertIn(f'<details class="section-fold" id="fold-{section}"><summary>', html, section)
        self.assertNotIn('class="section-fold" id="fold-holdings" open', html)
        self.assertIn('<details class="table-fold" id="depot-positions-fold"><summary>', html, "Einzeltabelle im Bestand zu")
        self.assertIn('<details class="table-fold" id="history-fold"><summary>', html)
        error = self._post(self.depot, kind="outbound", quantity="99", effective_date="2026-02-01")
        self.assertEqual(error.status_code, 400)
        cash = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank A", "EUR"), None)
        self.assertNotIn("<details class=\"section-fold\"", self._page(cash), "Geldkontoseite bleibt aufgeklappt")
