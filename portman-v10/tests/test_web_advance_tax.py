"""V10-221: Steuerseite zeigt Rückrechnung und Prognose der Vorabpauschale nur aus dem Kern."""
from datetime import date
import unittest

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.web.server import create_app
from test_advance_tax import AdvanceTaxFixture

BASE = "http://127.0.0.1:8765"


class WebAdvanceTaxTest(AdvanceTaxFixture):
    def _client(self):
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        return create_app(workflow, profile="test-web").test_client()

    def test_recalculation_table_shows_match_and_inputs(self):
        self._prepare()
        page = self._client().get("/tax?year=2026", base_url=BASE).get_data(as_text=True)
        self.assertIn('id="advance-tax-check-list"', page)
        self.assertIn("stimmt", page)
        self.assertIn("23.61 EUR", page)
        self.assertIn("2,53 %", page)
        self.assertIn("14.0000 (13.3333)", page)

    def test_deviation_shows_bank_price_and_missing_inputs_show_reasons(self):
        self._prepare("25,00", "17,50")
        page = self._client().get("/tax?year=2026", base_url=BASE).get_data(as_text=True)
        self.assertIn('<span class="badge badge-danger">Abweichung</span>', page, "vorhandene Abzeichenfarbe")
        self.assertIn("Bank rechnet mit Kurs 1.1. 105.8724", page)

    def test_unknown_inputs_and_forecast_section_for_current_year(self):
        self._prepare(base_rate=False, confirm=False)
        client = self._client()
        page = client.get("/tax?year=2026", base_url=BASE).get_data(as_text=True)
        self.assertIn("Basiszins 2025 nicht gepflegt", page)
        self.assertIn("Teilfreistellungsquote nicht bestätigt", page)
        current = client.get(f"/tax?year={date.today().year}", base_url=BASE).get_data(as_text=True)
        self.assertIn('id="advance-tax-forecast"', current)
        self.assertIn("berechnet", current)


if __name__ == "__main__":
    unittest.main()
