"""V10-392: freiwillige Angaben von Hand mit Vorrang vor dem Datenserver."""
import json
import unittest
from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from portman_v10.application.company_size_analysis import size_groups
from portman_v10.application.contracts import AccountInput, ApplicationError, DepotHoldings, InstrumentInput
from portman_v10.application.region_analysis import country_groups
from portman_v10.application.sector_analysis import sector_groups
from portman_v10.application.security_details import SecurityDetails, apply_details
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.security_details import DETAILS_NAME, load_details, save_details
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from test_web_neu_analyse import BASE_URL, holding

ISIN = "DE0000000001"
FULL = SecurityDetails("Alpha", "Energie", "4510", "JP", "Small Cap")


class DetailsTests(unittest.TestCase):
    def test_manual_values_win_and_empty_fields_keep_the_automatic_value(self):
        rows = [{"name": "Alpha", "isin": ISIN, "total_weight_pct": 100, "sector": "Utilities", "country_code": "DE",
                 "market_cap_snapshots": [{"as_of": "2026-01-01", "market_cap_eur": "300000000000", "source": "Test"}]}]
        changed = apply_details(rows, {ISIN: FULL})
        self.assertEqual(rows[0]["sector"], "Utilities", "Eingabe bleibt unverändert (Zwischenspeicher)")
        self.assertEqual([sector_groups(changed)[0].name, sector_groups(changed, dimension="industry")[0].name, country_groups(changed)[0].name,
                          size_groups(changed, date(2026, 3, 1))[0].name], ["Energie", "Software und Dienstleistungen", "Japan", "Small Cap"])
        self.assertEqual(sector_groups(changed)[0].positions[0].classification_source, "von Hand")
        partly = apply_details(rows, {ISIN: SecurityDetails("Alpha", country="FR")})
        self.assertEqual((sector_groups(partly)[0].name, country_groups(partly)[0].name), ("Versorger", "Frankreich"))

    def test_undissolved_funds_and_other_securities_stay_untouched(self):
        rows = [{"name": "Fonds", "isin": ISIN, "is_fund": True}, {"name": "Beta", "isin": "DE0000000002"}, {"name": "Coin", "isin": None}]
        changed = apply_details(rows, {ISIN: FULL, "Beta": FULL, "Coin": FULL})
        self.assertEqual([row.get("sector") for row in changed], [None, None, "Energie"])

    def test_storage_changes_one_entry_and_never_overwrites_a_broken_file(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            save_details(folder, ISIN, FULL)
            save_details(folder, "Coin", SecurityDetails("Coin", sector="Industrie"))
            save_details(folder, ISIN, SecurityDetails("Alpha"))
            self.assertEqual(load_details(folder), {"Coin": SecurityDetails("Coin", sector="Industrie")})
            for key, value in ((ISIN, SecurityDetails("Alpha", sector="Unfug")), ("", FULL)):
                with self.assertRaises(ApplicationError):
                    save_details(folder, key, value)
            (folder / DETAILS_NAME).write_text(json.dumps({"a": {"country": "XX"}, "b": 3, "c": {"size": 5}, "d": {"country": "DE"}}), encoding="utf-8")
            self.assertEqual(set(load_details(folder)), {"d"})
            (folder / DETAILS_NAME).write_text("{kaputt", encoding="utf-8")
            self.assertEqual(load_details(folder), {})
            with self.assertRaises(ApplicationError):
                save_details(folder, ISIN, FULL)
            self.assertEqual((folder / DETAILS_NAME).read_text(encoding="utf-8"), "{kaputt")


class DetailsPageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.store = SQLiteStore(folder / "v10.sqlite")
        self.store.migrate()
        depot = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        self.share, fund = (self.store.save_instrument(InstrumentInput(name, kind, isin=isin), None)
                            for name, kind, isin in (("Aktie Alpha", "stock", ISIN), ("Fonds Beta", "ETF", "DE0000000002")))
        self.items = (holding(depot.account_id, self.share.instrument_id, "300"), holding(depot.account_id, fund.instrument_id, "700"))
        self.workflow = ImportWorkflow(self.store, folder)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _get(self, url):
        rows = [{"name": "Aktie Alpha", "isin": ISIN, "total_weight_pct": 30}, {"name": "Gamma", "isin": "US0000000009", "total_weight_pct": 70}]
        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=lambda as_of, ids=(), **_kw: DepotHoldings(as_of, 3, self.items)), \
                patch("portman_v10.infrastructure.xray.combined_positions", return_value={"rows": rows, "data_as_of": "2026-03-30"}):
            response = self.client.get(url, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True))

    def _save(self, **data):
        self._get("/neu/analyse/angaben")
        with self.client.session_transaction(base_url=BASE_URL) as session:
            token = session["v10_csrf_token"]
        return unescape(self.client.post("/neu/analyse/angaben", data={"_csrf_token": token, **data}, base_url=BASE_URL,
                                         headers={"Origin": BASE_URL}, follow_redirects=True).get_data(as_text=True))

    def test_entry_from_unassigned_to_every_weighting_and_back_to_automatic(self):
        before = self._get("/neu/analyse?date=2026-03-31&dim=sektor")
        self.assertIn(f"/neu/analyse/angaben?wertpapier={ISIN}", before)
        form = self._get(f"/neu/analyse/angaben?wertpapier={ISIN}&dim=sektor")
        self.assertIn("Aktie Alpha</h2>", form)
        self.assertNotIn("Fonds Beta", form)
        self.assertIn("Angaben zu Aktie Alpha gespeichert", self._save(wertpapier=ISIN, name="Aktie Alpha", sector="Energie", country="JP"))
        for switch in ("1", "0"):
            self.assertIn("Energie: 30,00 %", self._get(f"/neu/analyse?date=2026-03-31&dim=sektor&xray={switch}"))
            self.assertIn("Japan: 30,00 %", self._get(f"/neu/analyse?date=2026-03-31&dim=region&xray={switch}"))
        self._save(wertpapier=ISIN, name="Aktie Alpha")
        self.assertEqual(self.workflow.get_security_details(), {})

    def test_company_inside_a_fund_and_invalid_value(self):
        self._save(wertpapier="us0000000009", name="Gamma", size="Mid Cap")
        self.assertIn("Gamma", self._get("/neu/analyse/angaben"))
        self.assertIn("Mid Cap: 70,00 %", self._get("/neu/analyse?date=2026-03-31&dim=groesse"))
        self.assertIn("nicht in der Auswahl", self._save(wertpapier="US0000000009", name="Gamma", size="Riesig"))
        self.assertEqual(self.workflow.get_security_details()["US0000000009"].size, "Mid Cap")
        self.assertGreaterEqual(self.client.post("/neu/analyse/angaben", data={"wertpapier": ISIN}, base_url=BASE_URL,
                                                 headers={"Origin": BASE_URL}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
