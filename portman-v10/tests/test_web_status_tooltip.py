from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, TransactionDetail, TransactionPage, TransactionSummary
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from portman_v10.web.transactions import completeness_hint

BASE_URL = "http://127.0.0.1:8765"
NO_ACCOUNT = "eindeutige V10-Kontozuordnung"
EXPECTED_ONLY = "Geldbewegung ist nur erwartet, noch nicht tatsächlich gebucht"
NO_REFERENCE = "Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden"


def with_fields(summary, **extra):
    """TransactionSummary mit den künftigen V10-72-Feldern nachstellen (Kern liefert sie noch nicht)."""
    return SimpleNamespace(**{**{name: getattr(summary, name) for name in summary.__dataclass_fields__}, **extra})


class WebStatusTooltipTests(unittest.TestCase):
    """V10-72 vorbereitet: Tooltip und Detailliste nur aus completeness_reasons/notices; ohne Kernfeld kein Raten."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        self.giro = store.save_account(AccountInput("Giro", "cash", "checking", "Bank", "EUR"), None)
        workflow = ImportWorkflow(store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()
        self.base = TransactionSummary("evt-1", date(2026, 7, 1), "CASH_BOOKING", "Lastschrift", (self.giro.account_id,),
                                       amount=ExactValue("-50"), currency="EUR", completeness="incomplete")

    def _get(self, path):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200, path)
        return unescape(response.get_data(as_text=True))

    def _list(self, summary):
        with patch.object(SQLiteStore, "search_transactions", lambda _store, _query: TransactionPage((summary,), None, 1)):
            html = self._get("/transactions")
        start = html.index('id="transaction-list"')
        return html[start:html.index("</table>", start)]

    def _detail(self, summary):
        with patch.object(SQLiteStore, "get_transaction", return_value=TransactionDetail(summary, (), (), (), 1)):
            return self._get("/transactions/evt-1")

    def test_reasons_appear_line_by_line_with_remedy_in_tooltip_and_detail(self):
        summary = with_fields(self.base, completeness_reasons=(NO_ACCOUNT, EXPECTED_ONLY), notices=())
        table = self._list(summary)
        title = table[table.index('title="') + 7:table.index('" tabindex')]
        lines = title.split("\n")
        self.assertEqual(lines[0], "Unvollständig:")
        self.assertTrue(lines[1].startswith(f"• {NO_ACCOUNT} → Konto bzw. Depot mit der Kennung"))
        self.assertTrue(lines[2].startswith(f"• {EXPECTED_ONLY} → Die Geldbewegung ist nur angekündigt"))
        self.assertIn("unvollständig ⓘ", table)

        detail = self._detail(summary)
        reasons = detail[detail.index('id="completeness-reasons"'):detail.index("</ul>", detail.index('id="completeness-reasons"'))]
        self.assertIn(f"<strong>{NO_ACCOUNT}</strong><br>Konto bzw. Depot", reasons)
        self.assertIn("Kontoauszug oder Finanzreport mit der tatsächlichen Buchung", reasons)

    def test_missing_bank_reference_is_shown_as_notice_on_complete_booking(self):
        summary = with_fields(self.base, completeness="complete", completeness_reasons=(), notices=(NO_REFERENCE,))
        table = self._list(summary)
        self.assertIn("Vollständig. Hinweise:\n• Bankreferenz fehlt", table)
        self.assertIn("Keine Aktion nötig", table)
        detail = self._detail(summary)
        self.assertIn('id="completeness-notices"', detail)
        self.assertNotIn('id="completeness-reasons"', detail)

    def test_without_core_field_status_is_explained_but_no_reason_is_invented(self):
        table = self._list(self.base)
        self.assertIn('title="Unvollständig: Die Gründe liefert der Datenkern noch nicht (V10-72)."', table)
        self.assertNotIn("ⓘ", table)
        detail = self._detail(self.base)
        self.assertIn('id="completeness-unknown"', detail)
        complete = self._list(TransactionSummary("evt-2", date(2026, 7, 2), "CASH_BOOKING", "Gutschrift", (self.giro.account_id,),
                                                 amount=ExactValue("5"), currency="EUR"))
        self.assertIn('title="Vollständig: alle für die Buchung nötigen Angaben sind belegt."', complete)

    def test_unknown_reason_gets_generic_remedy(self):
        self.assertIn("als Zweitbeleg importieren", completeness_hint("Neuer, unbekannter Grund"))
        self.assertIn("Keine Aktion nötig", completeness_hint(NO_REFERENCE))


if __name__ == "__main__":
    unittest.main()
