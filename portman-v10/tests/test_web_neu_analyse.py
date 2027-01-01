"""Portfolioanalyse (/neu/analyse, Nutzerauftrag 8. Dezember 2026): Gewichtung aus dem Kern, übrige Reiter vorbereitet."""
from datetime import date
from decimal import Decimal
from html import unescape
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, DepotHolding, DepotHoldings, InstrumentInput
from portman_v10.application.portfolio_weights import portfolio_weights
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app


BASE_URL = "http://127.0.0.1:8765"
DAY = date(2026, 3, 31)


def holding(account, instrument, value=None, currency="EUR", **fields):
    return DepotHolding(account, instrument, DAY, DAY, RationalAmount(1), RationalAmount(1), "reported",
                        market_value=ExactValue(value) if value is not None else None,
                        market_value_currency=currency if value is not None else None, **fields)


class PortfolioWeightsTests(unittest.TestCase):
    def test_exact_shares_with_calculated_values_and_unvalued_positions(self):
        items = (holding("d1", "a", "600"), holding("d2", "a", "150"), holding("d1", "b", "250"),
                 holding("d1", "usd", "100", currency="USD"), holding("d1", "none"),
                 DepotHolding("d2", "coin", DAY, None, None, RationalAmount(1), "bookings_only",
                              last_trade_price=RationalAmount(1), last_trade_price_currency="EUR",
                              calculated_market_value=RationalAmount(100, 3)))
        weights = portfolio_weights(items, lambda item: item.instrument_id)
        self.assertEqual([(entry.key, entry.holding_count, entry.calculated_count) for entry in weights.entries],
                         [("a", 2, 0), ("b", 1, 0), ("coin", 1, 1)])
        # 100/3 wird für die Summe auf Cent gerundet (33,33); Anteile exakt.
        self.assertEqual(weights.total, RationalAmount.from_decimal("1033.33"))
        self.assertEqual(weights.entries[0].ratio, RationalAmount(750) / RationalAmount.from_decimal("1033.33"))
        self.assertEqual(sum((entry.ratio for entry in weights.entries), RationalAmount(0)), RationalAmount(1))
        # Fremdwährung und fehlender Kurswert: nicht geschätzt, sondern genannt.
        self.assertEqual(weights.unvalued_instrument_ids, ("usd", "none"))
        by_depot = portfolio_weights(items, lambda item: item.account_id)
        self.assertEqual([entry.key for entry in by_depot.entries], ["d1", "d2"])


class RegionCountryTests(unittest.TestCase):
    def test_explicit_risk_country_has_priority_and_isin_prefix_is_not_used(self):
        from io import BytesIO
        from portman_v10.infrastructure.xray import _enrich_countries

        rows = [{"name": "A", "isin": "US0000000001", "total_weight_pct": 5, "country": "United States"},
                {"name": "B", "isin": "DE0000000002", "total_weight_pct": 10, "country": None},
                {"name": "C", "isin": "US0000000003", "total_weight_pct": 1, "country": None}]
        funds = [{"isin": "IE0000000001", "latest": {"format": "csv", "as_of": "2026-03-30"}}]
        csv_content = b"isin,countryOfRisk\nUS0000000001,United Kingdom\nDE0000000002,Germany\n"
        with patch("portman_v10.infrastructure.xray.urlopen", return_value=BytesIO(csv_content)):
            _enrich_countries(rows, funds, "http://example.test/api/v1", lambda path: {"data": []})
        self.assertEqual([row["country_code"] for row in rows], ["GB", "DE", None])


class NeuAnalysePageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        self.instruments = [self.store.save_instrument(InstrumentInput(f"Fonds {index}", "ETF" if index % 2 else "stock",
                                                                       isin=f"DE00000000{index:02d}"), None)
                            for index in range(1, 11)]
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.items = tuple(holding(self.depot.account_id, item.instrument_id, str(index * 100))
                           for index, item in enumerate(self.instruments, 1))

    def _get(self, url):
        with patch.object(SQLiteStore, "get_depot_holdings",
                          side_effect=lambda as_of, ids=(), **_kw: DepotHoldings(as_of, 3, self.items)):
            response = self.client.get(url, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True))

    def test_weighting_tab_shows_donut_with_eight_slots_and_full_list(self):
        html = self._get("/neu/analyse?date=2026-03-31")
        for text in ("Portfolioanalyse", "Gewichtungsanalyse", "Gewichtung", "Rendite", "Kapital", "Gebühren", "Trades",
                     "Steuern", "Heute", "Nach Wertpapier", "Weitere Gewichtungen", "Kurswährung",
                     "10 Wertpapiere · 2 Anlageklassen · 1 Depot · 1 Kurswährung"):
            self.assertIn(text, html)
        asset = html[html.index('id="an-sec-asset"'):html.index('id="an-further"')]
        # Summe 5.500 €; größter Anteil 1.000/5.500 = 18,18 %; 8 Farbplätze + „Sonstige (2)“.
        self.assertIn("5.500,00\xa0€", asset)
        self.assertIn("Fonds 10: 18,18 %", asset)
        self.assertEqual(asset.count('<path d="'), 9)
        self.assertIn("Sonstige (2): 5,45 %", asset)  # 200 + 100 = 300 / 5.500
        self.assertEqual(asset.count('class="weight-row"'), 10)
        self.assertIn('class="dot slot-other"', asset)
        self.assertLess(asset.index("Fonds 10"), asset.index("Fonds 9<"))
        # Diagramme untereinander (Nutzerwunsch 8. Dezember 2026): Wertpapier oben, darunter eine weitere Gewichtung.
        self.assertLess(html.index('id="an-sec-asset"'), html.index('id="an-further"'))
        self.assertIn("dim=sektor", html)
        self.assertIn('>18,18&nbsp;%</text>'.replace("&nbsp;", " "), asset)  # Beschriftung ab 3 %
        self.assertNotIn('>1,82 %</text>', asset)
        klasse = html[html.index('id="an-sec-klasse"'):]
        self.assertIn("ETF", klasse)
        self.assertIn("Aktien", klasse)

    def test_dashboard_ring_carries_amounts_that_add_up(self):
        html = self._get("/neu?date=2026-03-31")
        ring = html[html.index('<svg class="donut"'):]
        ring = ring[:ring.index("</svg>")]
        amounts = re.findall(r'data-betrag="([0-9.,]+) EUR|data-betrag="([0-9.,]+) €', ring)
        values = [Decimal((a or b).replace(".", "").replace(",", ".")) for a, b in amounts]
        self.assertEqual(len(values), 10)  # V10-490: bis 15 Positionen einzeln, hier kein „Sonstige“
        self.assertEqual(values[0], Decimal("1000"))
        self.assertEqual(values[-1], Decimal("100"))
        self.assertEqual(sum(values), Decimal("5500"))

    def _ring_amounts(self, html, section):
        """Beträge je Anteil eines Rings (V10-439); jeder Anteil trägt auch Prozent und Name für die Mitte."""
        ring = html[html.index(f'id="an-sec-{section}"'):]
        ring = ring[ring.index('<svg class="donut"'):ring.index("</svg>")]
        for marker in ('class="donut-total"', 'class="donut-amount"', 'class="donut-name"', 'class="donut-caption"'):
            self.assertEqual(ring.count(marker), 1, marker)
        parts = re.findall(r'data-anteil="[0-9.,]+ %" data-betrag="([0-9.,]+) €" data-name="[^"]+"', ring)
        self.assertEqual(len(parts), ring.count("<path "))
        return [Decimal(part.replace(".", "").replace(",", ".")) for part in parts]

    def test_every_ring_carries_amounts_that_add_up(self):
        for dim in ("klasse", "depot", "waehrung"):
            with self.subTest(dim=dim):
                self.assertEqual(sum(self._ring_amounts(self._get(f"/neu/analyse?date=2026-03-31&dim={dim}"), dim)), Decimal("5500"))
        amounts = self._ring_amounts(self._get("/neu/analyse?date=2026-03-31"), "asset")
        self.assertEqual((amounts[0], amounts[-1], sum(amounts)), (Decimal("1000"), Decimal("300"), Decimal("5500")))
        rows = [{"name": f"Unternehmen {code}", "isin": f"{code}0000000001", "total_weight_pct": 3, "country_code": code, "sector": "Energy",
                 "country_basis": "Risikoland"} for code in ("US", "DE", "GB", "FR", "CA", "JP", "CH", "NL", "SE", "DK", "NO", "FI", "IT", "ES", "BE", "AT",
                                                            "AU", "NZ", "TW", "KR", "CN", "IN", "SG", "HK", "MX", "BR", "ZA", "IL", "AE", "PL")]
        with patch("portman_v10.infrastructure.xray.combined_positions", return_value={"rows": rows, "data_as_of": "2026-03-30"}):
            for dim in ("sektor", "branche", "region", "land", "groesse"):
                with self.subTest(dim=dim):
                    html = self._get(f"/neu/analyse?date=2026-03-31&dim={dim}&xray=1")
                    self.assertEqual(sum(self._ring_amounts(html, dim)), Decimal("5500"))
            self.assertEqual(sum(self._ring_amounts(html, "asset")), Decimal("5500"))   # X-Ray: 25 Unternehmen und Rest

    def test_ring_script_covers_dashboard_and_analysis(self):
        web = Path(__file__).resolve().parents[1] / "src" / "portman_v10" / "web"
        script = (web / "static" / "js" / "neu.js").read_text(encoding="utf-8")
        self.assertIn("node.closest('svg.donut')", script)
        self.assertNotIn(".db-donut .donut'", script)

    def test_xray_shows_25_combined_positions_and_portfolio_weights(self):
        rows = [{"name": f"Basiswert {number}", "isin": None, "total_weight_pct": 5 - number / 10,
                 "fund_count": 2} for number in range(25)]
        rows[0].update({"funds": [
            {"name": "AriDeka CF", "allocation_pct": 15, "contribution_pct": 3, "as_of": "2026-03-30"},
            {"name": "ETF mit unbekanntem Gewicht", "allocation_pct": 2, "contribution_pct": None},
            {"name": "Nicht gehaltener ETF", "allocation_pct": 0, "contribution_pct": 0}],
            "direct_holding": {"contribution_pct": 2}})
        rows[1]["funds"] = [{"name": "Beispiel-ETF", "allocation_pct": 10, "contribution_pct": 4.9}]
        with patch("portman_v10.infrastructure.xray.combined_positions",
                   return_value={"rows": rows, "data_as_of": "2026-03-30",
                                 "unresolved_funds": [{"name": "Historischer Fonds", "weight_pct": 5}]}) as combined:
            html = self._get("/neu/analyse?date=2026-03-31&dim=xray")
        combined.assert_called_once()
        self.assertEqual(combined.call_args.kwargs["holdings_as_of"], DAY)
        self.assertIn("Historischer Fonds (5,00 %)", html)
        xray = html[html.index('id="an-sec-asset"'):html.index('id="an-further"')]
        self.assertIn('aria-checked="true" id="an-xray"', html)
        self.assertEqual(xray.count('class="weight-row"'), 25)
        self.assertIn("Basiswert 0: 5,00 %", xray)
        self.assertIn("Sonstige / nicht aufgelöst: 5,00 %", xray)
        self.assertEqual(xray.count('<path d="'), 26)
        self.assertIn('class="slot-25"', xray)
        self.assertIn("Basiswert 24", xray)
        self.assertIn("AriDeka CF", xray)
        self.assertIn("Stand 2026-03-30", xray)
        self.assertIn("Direkt 2,00", xray)
        self.assertIn("40,00", xray)
        self.assertIn("60,00", xray)
        self.assertIn("ETF mit unbekanntem Gewicht", xray)
        self.assertNotIn("Nicht gehaltener ETF", xray)
        self.assertIn("unbekannt", xray)
        self.assertIn("Direkt 0,00", xray)

    def _resolved(self):
        stock = self.instruments[1]
        return {"data_as_of": "2026-03-30", "rows": [
            {"name": stock.name, "isin": stock.isin, "total_weight_pct": 40, "sector": "Energy", "country_code": "DE",
             "direct_holding": {"contribution_pct": 10}, "funds": []},
            {"name": "Nur im Fonds", "isin": "US0000000001", "total_weight_pct": 50, "sector": "Utilities", "country_code": "US", "funds": []}]}

    def test_switch_loads_later_and_is_remembered(self):
        with patch("portman_v10.infrastructure.xray.combined_positions", return_value=self._resolved()) as combined:
            html = self._get("/neu/analyse?date=2026-03-31")
            self.assertIn('hx-select="#an-weights"', html)
            combined.assert_not_called()
            loaded = self._get("/neu/analyse?date=2026-03-31&laden=1")
            self.assertNotIn('hx-select="#an-weights"', loaded)
            self.assertIn("Nur im Fonds", loaded)
            self.assertIn("Fonds und ETFs sind in ihre Unternehmen zerlegt", loaded)
            combined.reset_mock()
            off = self._get("/neu/analyse?date=2026-03-31&xray=0")
            self.assertIn('aria-checked="false" id="an-xray"', off)
            again = self._get("/neu/analyse?date=2026-03-31")
            self.assertIn('aria-checked="false" id="an-xray"', again)
            self.assertNotIn('hx-select="#an-weights"', again)
            self.assertIn("Fonds und ETFs zählen als eine Position", again)
            combined.assert_not_called()
            self.assertIn('aria-checked="true" id="an-xray"', self._get("/neu/analyse?date=2026-03-31&xray=1"))

    def test_switched_off_funds_stay_one_group_in_every_weighting(self):
        for dim in ("sektor", "branche", "region", "land", "groesse"):
            with self.subTest(dim), patch("portman_v10.infrastructure.xray.combined_positions", return_value=self._resolved()):
                html = self._get(f"/neu/analyse?date=2026-03-31&dim={dim}&xray=0")
                part = html[html.index(f'id="an-sec-{dim}"'):]
                self.assertIn("Fonds und ETFs: ", part)
                self.assertNotIn("Nur im Fonds", part)
                self.assertNotIn("Nicht aufgelöster Depotanteil", part, "die Anteile ergeben genau 100 %")
                self.assertIn("X-Ray ist aus", html)

    def test_failing_data_server_keeps_the_securities(self):
        with patch("portman_v10.infrastructure.xray.combined_positions", side_effect=OSError("aus")):
            html = self._get("/neu/analyse?date=2026-03-31&laden=1")
        self.assertIn("Fonds konnten nicht aufgelöst werden", html)
        self.assertNotIn('hx-select="#an-weights"', html)
        self.assertIn("Fonds 1", html)

    def test_sector_uses_all_positions_and_lists_companies(self):
        rows = [{"name": f"IT-Unternehmen {index}", "isin": f"DE00000000{index:02d}",
                 "total_weight_pct": 1, "sector": "IT" if index % 2 else "Information Technology"}
                for index in range(30)]
        rows.extend([{"name": "Gesundheitsfirma", "isin": "DE0000000030",
                      "total_weight_pct": 20, "sector": "Health Care"},
                     {"name": "Firma ohne Zuordnung", "isin": "DE0000000031",
                      "total_weight_pct": 5, "sector": None}])
        with patch("portman_v10.infrastructure.xray.combined_positions",
                   return_value={"rows": rows, "data_as_of": "2026-03-30"}) as combined:
            html = self._get("/neu/analyse?date=2026-03-31&dim=sektor")
        self.assertTrue(combined.call_args.kwargs["all_positions"])
        self.assertIn('aria-current="page">Sektor</a>', html)
        sector = html[html.index('id="an-sec-sektor"'):]
        self.assertIn("Informationstechnologie: 30,00 %", sector)
        self.assertIn("Gesundheitswesen: 20,00 %", sector)
        self.assertIn("Nicht zugeordnet: 50,00 %", sector)
        self.assertIn("IT-Unternehmen 29", sector)
        self.assertIn("Firma ohne Zuordnung", sector)
        self.assertIn("Nicht aufgelöster Depotanteil", sector)
        self.assertIn('30 Positionen anzeigen', sector)

    def test_industry_uses_full_portfolio_and_shows_company_weights(self):
        rows = [{"name": f"Softwareunternehmen {number}", "isin": f"DE00000000{number:02d}",
                 "total_weight_pct": 1, "industry_classification": {"industry_group_code": "4510",
                 "classification_system": "GICS"}} for number in range(35)]
        rows.extend([{"name": "Chipunternehmen", "isin": "DE0000000035", "total_weight_pct": 15,
                      "industry_classification": {"industry_group_code": "4530", "classification_system": "GICS"}},
                     {"name": "Unbekanntes Unternehmen", "isin": "DE0000000036", "total_weight_pct": 10}])
        with patch("portman_v10.infrastructure.xray.combined_positions",
                   return_value={"rows": rows, "data_as_of": "2026-03-30"}) as combined:
            html = self._get("/neu/analyse?date=2026-03-31&dim=branche")
        self.assertTrue(combined.call_args.kwargs["all_positions"])
        self.assertTrue(combined.call_args.kwargs["industry_groups"])
        self.assertIn('aria-current="page">Branche</a>', html)
        industry = html[html.index('id="an-sec-branche"'):]
        self.assertIn("Software und Dienstleistungen: 35,00 %", industry)
        self.assertIn("Halbleiter und Halbleiterausrüstung: 15,00 %", industry)
        self.assertIn("Nicht zugeordnet: 50,00 %", industry)
        self.assertIn("Softwareunternehmen 34", industry)
        self.assertIn("Unbekanntes Unternehmen", industry)
        self.assertIn("Nicht aufgelöster Depotanteil", industry)
        self.assertIn("35 Positionen anzeigen", industry)
        self.assertIn("1,0000", industry)
        self.assertIn("GICS", industry)

    def test_region_uses_nested_countries_and_company_weights(self):
        rows = [{"name": f"US-Unternehmen {number}", "isin": f"US00000000{number:02d}",
                 "total_weight_pct": 1, "country": "United States"} for number in range(32)]
        rows.extend([
            {"name": "Deutsches Unternehmen", "isin": "DE0000000032", "total_weight_pct": 20, "country": "Deutschland"},
            {"name": "Japanisches Unternehmen", "isin": "JP0000000033", "total_weight_pct": 5, "country": "JP"},
            {"name": "Mexikanisches Unternehmen", "isin": "MX0000000034", "total_weight_pct": 3, "country": "Mexico"},
            {"name": "Taiwanisches Unternehmen", "isin": "TW0000000035", "total_weight_pct": 4, "country": "Taiwan"},
            {"name": "Britisches Unternehmen", "isin": "IE0000000036", "total_weight_pct": 10, "country_code": "GB"},
            {"name": "Arabisches Unternehmen", "isin": "AE0000000037", "total_weight_pct": 2, "country": "Ver. Arabische Emirate"},
            {"name": "Unternehmen ohne Herkunftsland", "isin": "US0000000038", "total_weight_pct": 4}])
        with patch("portman_v10.infrastructure.xray.combined_positions",
                   return_value={"rows": rows, "data_as_of": "2026-03-30"}) as combined:
            html = self._get("/neu/analyse?date=2026-03-31&dim=region")
        self.assertTrue(combined.call_args.kwargs["all_positions"])
        self.assertTrue(combined.call_args.kwargs["geography"])
        self.assertIn('aria-current="page">Region</a>', html)
        region = html[html.index('id="an-sec-region"'):]
        self.assertIn("Nordamerika: 32,00 %", region)
        self.assertIn("Europa: 30,00 %", region)
        self.assertIn("Japan: 5,00 %", region)
        self.assertIn("Asien-Pazifik ohne Japan: 4,00 %", region)
        self.assertIn("Lateinamerika: 3,00 %", region)
        self.assertIn("Naher Osten und Afrika: 2,00 %", region)
        self.assertIn("Nicht zugeordnet: 24,00 %", region)
        self.assertIn("Vereinigtes Königreich", region)
        self.assertIn("Britisches Unternehmen", region)
        self.assertIn("US-Unternehmen 31", region)
        self.assertIn("Unternehmen ohne Herkunftsland", region)
        self.assertIn("Nicht aufgelöster Depotanteil", region)
        self.assertIn('class="region-country" open', region)
        self.assertIn("10,0000", region)

    def test_country_lists_all_countries_and_limits_ring_to_25(self):
        codes = ("US", "DE", "GB", "FR", "CA", "JP", "CH", "NL", "SE", "DK", "NO", "FI", "IT", "ES",
                 "BE", "AT", "AU", "NZ", "TW", "KR", "CN", "IN", "SG", "HK", "MX", "BR", "ZA", "IL", "AE", "PL")
        rows = [{"name": f"Unternehmen {code}", "isin": f"{code}0000000001", "total_weight_pct": 3,
                 "country_code": code, "country_basis": "Risikoland"} for code in codes]
        rows.extend([{"name": "Weiteres US-Unternehmen", "isin": "US0000000002", "total_weight_pct": 2, "country": "USA"},
                     {"name": "Unbekanntes Unternehmen", "isin": "US0000000003", "total_weight_pct": 3}])
        with patch("portman_v10.infrastructure.xray.combined_positions",
                   return_value={"rows": rows, "data_as_of": "2026-03-30"}) as combined:
            html = self._get("/neu/analyse?date=2026-03-31&dim=land")
        self.assertTrue(combined.call_args.kwargs["all_positions"])
        self.assertTrue(combined.call_args.kwargs["geography"])
        self.assertIn('aria-current="page">Land</a>', html)
        country = html[html.index('id="an-sec-land"'):]
        self.assertEqual(country.count('class="xray-details country-details"'), 31)
        self.assertEqual(country.count('<path d="'), 27)
        self.assertIn("Vereinigte Staaten: 5,00 %", country)
        self.assertIn("Sonstige Länder: 15,00 %", country)
        self.assertIn("Nicht zugeordnet: 8,00 %", country)
        self.assertIn("Unternehmen PL", country)
        self.assertIn("Weiteres US-Unternehmen", country)
        self.assertIn("Unbekanntes Unternehmen", country)
        self.assertIn("Nicht aufgelöster Depotanteil", country)
        self.assertIn("2,0000", country)

    def test_company_size_uses_eur_thresholds_and_stichtag(self):
        values = [("Mega-Unternehmen", "200000000000"), ("Large-Unternehmen", "10000000000"),
                  ("Mid-Unternehmen", "2000000000"), ("Small-Unternehmen", "300000000"),
                  ("Micro-Unternehmen", "299000000")]
        rows = [{"name": name, "isin": f"DE00000000{index:02d}", "total_weight_pct": 10,
                 "market_cap_snapshots": [{"as_of": "2026-03-30", "market_cap_eur": cap, "source": "Test"}]}
                for index, (name, cap) in enumerate(values)]
        rows.append({"name": "Historisches Unternehmen", "isin": "DE0000000006", "total_weight_pct": 5,
                     "market_cap_snapshots": [{"as_of": "2026-03-30", "market_cap_eur": "1000000000", "source": "Test"},
                                              {"as_of": "2026-04-01", "market_cap_eur": "300000000000", "source": "Test"}]})
        rows.append({"name": "Ohne Marktkapitalisierung", "isin": "DE0000000007", "total_weight_pct": 10})
        with patch("portman_v10.infrastructure.xray.combined_positions",
                   return_value={"rows": rows, "data_as_of": "2026-03-30"}) as combined:
            html = self._get("/neu/analyse?date=2026-03-31&dim=groesse")
        self.assertTrue(combined.call_args.kwargs["all_positions"])
        self.assertTrue(combined.call_args.kwargs["market_caps"])
        self.assertEqual(combined.call_args.kwargs["market_cap_as_of"], date(2026, 3, 31))
        self.assertIn('aria-current="page">Unternehmensgröße</a>', html)
        size = html[html.index('id="an-sec-groesse"'):]
        for label in ("Mega Cap", "Large Cap", "Mid Cap", "Micro Cap"):
            self.assertIn(f"{label}: 10,00 %", size)
        self.assertIn("Small Cap: 15,00 %", size)
        self.assertIn("Nicht zugeordnet: 45,00 %", size)
        self.assertEqual(size.count('class="xray-details size-details"'), 6)
        self.assertIn("200,00 Mrd. EUR", size)
        self.assertIn("299,00 Mio. EUR", size)
        self.assertIn("Historisches Unternehmen", size)
        self.assertNotIn("300,00 Mrd. EUR", size)
        self.assertIn("Ohne Marktkapitalisierung", size)
        self.assertIn("unbekannt", size)

    def test_search_filters_list_and_other_tabs_link_existing_pages(self):
        html = self._get("/neu/analyse?date=2026-03-31&q=Fonds%201")
        asset = html[html.index('id="an-sec-asset"'):html.index('id="an-further"')]
        self.assertEqual(asset.count('class="weight-row"'), 2)  # Fonds 1 und Fonds 10
        depot = self._get("/neu/analyse?date=2026-03-31&dim=depot")
        self.assertIn('aria-current="page">Depot</a>', depot)
        self.assertIn("Depot A", depot[depot.index('id="an-sec-depot"'):])
        self.assertNotIn('id="an-sec-klasse"', depot)
        trades = self._get("/neu/analyse?tab=trades&date=2026-03-31")
        self.assertNotIn("Analyse in Vorbereitung", trades)
        self.assertIn("Keine Trades im Jahr 2026", trades)
        taxes = self._get("/neu/analyse?tab=steuern&date=2026-03-31")
        self.assertNotIn("Steuern: Analyse in Vorbereitung", taxes)
        self.assertIn('aria-current="page">Steuern</a>', taxes)
        self.assertIn("Noch kein Steuerbezug angelegt", taxes)
        self.assertIn('href="/neu/steuern?ansicht=einstellungen&jahr=2026"', taxes)


class NeuAnalyseReturnsTests(NeuAnalysePageTests):
    """Reiter Rendite (Nutzerentscheidung 9. Dezember 2026): Werte nur aus get_period_returns, Berechnung im Hintergrund."""

    def _returns(self):
        from portman_v10.application.contracts import PeriodReturn, PortfolioReturns
        jan = PeriodReturn(date(2026, 1, 1), date(2026, 1, 31), RationalAmount(31, 320), "complete", RationalAmount(50))
        feb = PeriodReturn(date(2026, 2, 1), date(2026, 2, 28), RationalAmount(-1, 20), "partial", RationalAmount(-55),
                           covered=1, holding_count=2, coverage=RationalAmount(11, 12))
        mar = PeriodReturn(date(2026, 3, 1), date(2026, 3, 31), None, "unknown", covered=0, holding_count=2)
        quarter = PeriodReturn(date(2026, 1, 1), date(2026, 3, 31), None, "unknown")
        return PortfolioReturns("EUR", (), 3, (jan, feb, mar), (quarter,), (quarter,))

    def _rendite(self, url, runs=1):
        import time
        with patch.object(ImportWorkflow, "get_period_returns", return_value=self._returns()) as returns:
            html = self._get(url)
            deadline = time.monotonic() + 5
            while "Rendite wird berechnet" in html and time.monotonic() < deadline:
                time.sleep(0.02)
                html = self._get(url)
        self.assertEqual(returns.call_count, runs, "ein Hintergrundlauf je Stichtag und Datenstand")
        return html

    def test_returns_tab_starts_in_2015(self):
        """Nutzerauftrag 19.12.2026: Tabelle und Balken erst ab 2015; frühere Perioden des Kerns werden nicht gezeigt."""
        from portman_v10.application.contracts import PeriodReturn, PortfolioReturns
        old_month = PeriodReturn(date(2014, 12, 1), date(2014, 12, 31), RationalAmount(1, 50), "complete")
        old_year = PeriodReturn(date(2014, 1, 1), date(2014, 12, 31), RationalAmount(1, 50), "complete")
        new_month = PeriodReturn(date(2015, 1, 1), date(2015, 1, 31), RationalAmount(1, 100), "complete")
        new_year = PeriodReturn(date(2015, 1, 1), date(2015, 12, 31), RationalAmount(1, 100), "complete")
        returns = PortfolioReturns("EUR", (), 3, (old_month, new_month), (), (old_year, new_year))
        with patch.object(self, "_returns", return_value=returns):
            html = self._rendite("/neu/analyse?tab=rendite&date=2026-03-31")
        table = html[html.index('id="an-return-table"'):html.index('id="an-return-note"')]
        self.assertIn('<th scope="row">2015</th>', table)
        self.assertNotIn("2014", table)
        chart = html[html.index('id="an-return-chart"'):]
        self.assertIn("Jan 15", chart)
        self.assertNotIn("Dez 14", chart)

    def test_returns_tab_shows_heatmap_partial_marker_bars_and_performance_map(self):
        self.items = tuple(holding(self.depot.account_id, item.instrument_id, str(index * 100),
                                   api_day_change_ratio=RationalAmount(index - 5, 100) if index < 10 else None)
                           for index, item in enumerate(self.instruments, 1))
        html = self._rendite("/neu/analyse?tab=rendite&date=2026-03-31")
        table = html[html.index('id="an-return-table"'):html.index('id="an-return-note"')]
        self.assertIn("+9,69\xa0%", table)  # 31/320 = 9,6875 %
        self.assertIn("−5,00\xa0%", table)
        self.assertIn('title="Teilbestand: 1 von 2 Wertpapieren bewertet, rund 92 % des Kapitals', table)
        self.assertIn('aria-label="Teilbestand">*</sup>', table)
        self.assertIn(">–</td>", table, "März und Jahr unbekannt, nie 0")
        self.assertEqual(table.count("<th scope=\"row\">2026</th>"), 1)
        chart = html[html.index('id="an-return-chart"'):]
        self.assertIn("<title>Jan 26: +9,69\xa0%</title>", chart)
        self.assertIn('class="bar-neg is-partial"', chart)
        perf = html[html.index('id="an-perf-map"'):]
        self.assertEqual(perf.count('class="pm-tile'), 10)
        self.assertIn("Fonds 10: – (kein Vortageskurs aus der Kurs-API)", perf)
        self.assertIn("Fonds 9: +4,00\xa0%", perf)
        self.assertIn("1 ohne Vortageskurs (grau)", html)
        self.assertIn('name="return_to" value="rendite"', html)
        quarters = self._rendite("/neu/analyse?tab=rendite&date=2026-03-31&rp=q", runs=0)
        self.assertIn('aria-current="true">Q</a>', quarters)
        self.assertIn('<th scope="col">Q4</th>', quarters)


class NeuAnalyseCapitalTests(NeuAnalysePageTests):
    """Reiter Kapital (Nutzerentscheidung 9. Dezember 2026, Variante A): Werte nur aus get_period_returns (capital)."""

    def _get_capital(self, url):
        import time
        from portman_v10.application.contracts import CapitalMonth, PortfolioReturns
        R = RationalAmount
        months = (
            CapitalMonth(date(2025, 12, 1), date(2025, 12, 31), R(1000), R(1000), R(0), R(0), R(0), R(1000)),
            CapitalMonth(date(2026, 1, 1), date(2026, 1, 31), R(1500), R(0), R(0), R(400), R(0), R(1400)),
            CapitalMonth(date(2026, 2, 1), date(2026, 2, 28), None, R(0), R(300), None, R(0), R(1100), 1),
        )
        result = PortfolioReturns("EUR", (), 3, (), (), (), months)
        with patch.object(ImportWorkflow, "get_period_returns", return_value=result):
            html = self._get(url)
            deadline = time.monotonic() + 5
            while "Kapital wird berechnet" in html and time.monotonic() < deadline:
                time.sleep(0.02)
                html = self._get(url)
        return html

    def test_capital_tab_shows_kpis_chart_flows_and_year_table(self):
        html = self._get_capital("/neu/analyse?tab=kapital&date=2026-03-31")
        kpis = html[html.index('id="an-capital-kpis"'):html.index('id="an-capital-chart"')]
        self.assertIn('title="Mindestens eine Position ohne Kurs">–', kpis, "Depotwert unbekannt, nie 0")
        self.assertIn("1.100,00\xa0€", kpis)
        self.assertIn("1 Bewegungen ohne Wert nicht enthalten", kpis)
        chart = html[html.index('id="an-capital-chart"'):html.index('id="an-capital-flows"')]
        self.assertIn("<title>Jan 26: Depotwert 1.500,00 € · Investiert 1.400,00 €</title>", chart)
        self.assertIn('class="cap-value"', chart)
        flows = html[html.index('id="an-capital-flows"'):html.index('id="an-capital-years"')]
        self.assertIn("Jan 26: Zufluss 400,00 €, Abfluss 0,00 €", flows)
        self.assertIn('class="cap-flow is-partial"', flows, "Februar mit Bewegung ohne Wert")
        years = html[html.index('id="an-capital-years"'):html.index('id="an-capital-note"')]
        self.assertLess(years.index(">2026<"), years.index(">2025<"))
        self.assertIn("+1.000,00\xa0€", years, "Netto 2025")
        self.assertNotIn("Kapital: Analyse in Vorbereitung", html)
        yearly = self._get_capital("/neu/analyse?tab=kapital&date=2026-03-31&cp=j")
        self.assertIn('aria-current="true">J</a>', yearly)
        self.assertIn("2025: Zufluss 1.000,00 €, Abfluss 0,00 €", yearly)


class NeuDashboardTests(NeuAnalysePageTests):
    """Dashboard /neu (Nutzerauftrag 9. Dezember 2026): Kopf, Wertentwicklung, Performance nur aus Kernwerten."""

    def test_dashboard_shows_value_invested_bridge_parts_and_cumulative_return_since_last_gap(self):
        import time
        from types import SimpleNamespace
        from portman_v10.application.contracts import CapitalMonth, PeriodReturn, PortfolioReturns
        R = RationalAmount
        capital = (CapitalMonth(date(2026, 1, 1), date(2026, 1, 31), R(5000), R(4000), R(0), R(0), R(0), R(4000)),
                   CapitalMonth(date(2026, 2, 1), date(2026, 2, 28), R(5200), R(0), R(0), R(0), R(0), R(4000)),
                   CapitalMonth(date(2026, 3, 1), date(2026, 3, 31), R(5500), R(500), R(0), R(0), R(0), R(4500)))
        months = (PeriodReturn(date(2026, 1, 1), date(2026, 1, 31), None, "unknown"),
                  PeriodReturn(date(2026, 2, 1), date(2026, 2, 28), R(1, 10), "complete"),
                  PeriodReturn(date(2026, 3, 1), date(2026, 3, 31), R(1, 10), "partial"))
        bridge = SimpleNamespace(categories=(SimpleNamespace(category="capital_gains", amount=R(800), completeness="complete"),
                                             SimpleNamespace(category="earnings", amount=R(120), completeness="complete"),
                                             SimpleNamespace(category="realized_capital_gains", amount=R(-30),
                                                             completeness="incomplete")))
        with patch.object(ImportWorkflow, "get_period_returns",
                          return_value=PortfolioReturns("EUR", (), 3, months, (), (), capital)),                 patch.object(ImportWorkflow, "get_performance_bridge", return_value=bridge) as bridge_call:
            html = self._get("/neu?date=2026-03-31")
            deadline = time.monotonic() + 5
            while "Verlauf wird berechnet" in html and time.monotonic() < deadline:
                time.sleep(0.02)
                html = self._get("/neu?date=2026-03-31")
        self.assertEqual(bridge_call.call_args.args[0], date(2025, 12, 31), "Brücke ab dem Tag vor dem ersten Bestand")
        head = html[html.index('id="db-head"'):html.index('id="db-note"')]
        self.assertIn("Alle Depots", head)
        self.assertIn("10 Positionen", head)
        self.assertIn("5.500,00 €", head, "Summe der zehn Kurswerte")
        self.assertIn("4.500,00 €", head)
        self.assertIn("↑ 22,22 %", head, "1000 ÷ 4500")
        self.assertIn("+800,00 €", head)
        self.assertIn("+120,00 €", head)
        self.assertIn("−30,00 €", head)
        self.assertIn("Unvollständig: Verkauf ohne bewerteten Einstand", head)
        self.assertIn("Rendite seit Feb 26", head, "Januar unbekannt: Kette erst danach")
        self.assertIn("+21,00 %", head, "1,1 × 1,1 − 1")
        self.assertIn("<title>Apr 26: +21,00 %</title>", html)
        self.assertIn("1 Monate nur über die bewerteten Wertpapiere", html)
        self.assertIn("<title>Mär 26: Portfoliowert 5.500,00 € · Zugeführtes Kapital 4.500,00 €</title>", html)
        self.assertIn('href="/neu"', html, "Dashboard in der Navigation")

    def test_dashboard_shows_profile_wide_cash_and_wealth_independent_of_depot_filter(self):
        from portman_v10.application.contracts import Account, BalanceLine, Overview, DepotMetricTotal
        from portman_v10.application.institution_totals import wealth_by_institution
        cash_a = Account("a", "Giro", "cash", "checking", "Bank A", "EUR", None, True, 1)
        cash_b = Account("b", "Tagesgeld", "cash", "savings", "Bank B", "EUR", None, True, 1)
        missing = Account("c", "Unbekannt", "cash", "checking", "Bank C", "EUR", None, True, 1)
        excluded = Account("e", "Ausgeschlossen", "cash", "checking", "Bank A", "EUR", None, True, 1, include_in_total=False)
        depot = Account("d", "Depot", "position", "depot", "Bank A", None, None, True, 1)
        overview = Overview(DAY, 17, (BalanceLine("a", ExactValue("700"), "EUR", None, "complete"),
                                      BalanceLine("b", ExactValue("300"), "EUR", None, "complete"),
                                      BalanceLine("e", ExactValue("999"), "EUR", None, "complete")))
        result = wealth_by_institution((cash_a, cash_b, missing, excluded, depot), overview,
                                       {"d": (DepotMetricTotal("market_value", "EUR", ExactValue("4000"), "complete", 1, 0),)})
        with patch.object(ImportWorkflow, "get_wealth_by_institution", return_value=result) as totals_call:
            html = self._get("/neu?date=2026-03-31&depot=" + self.depot.account_id)
        self.assertEqual([call.args for call in totals_call.call_args_list], [(date(2026, 3, 31),), (date(2026, 2, 28),)])
        self.assertIn('id="db-profile-cash"', html)
        self.assertIn("Cash-Bestand", html)
        self.assertIn("1.000,00\xa0€", html)
        self.assertIn('id="db-profile-wealth"', html)
        self.assertIn("Gesamtvermögen", html)
        self.assertIn("5.000,00\xa0€", html)
        tile = html[html.index('id="db-profile-totals"'):html.index('id="db-profile-cash"')]
        self.assertNotIn("Alle Depots", tile)
        tooltip = html[html.index('id="db-cash-tooltip"'):html.index('id="db-profile-wealth"')]
        self.assertIn('role="tooltip"', tooltip)
        self.assertIn("Bank A", tooltip)
        self.assertIn("700,00", tooltip)
        self.assertIn("Bank B", tooltip)
        self.assertIn("300,00", tooltip)
        self.assertIn("Bank C", tooltip)
        self.assertIn("Unbekannt", tooltip)
        self.assertNotIn("999,00", tooltip)
        self.assertNotIn("4.000,00", tooltip)


class NeuAnalyseFeesTests(NeuAnalysePageTests):
    """Reiter Gebühren (Nutzerauftrag 9. Dezember 2026): Werte nur aus get_fund_costs."""

    def test_fees_tab_shows_table_totals_sold_switch_and_missing_ter(self):
        from portman_v10.application.contracts import FundCostLine, FundCosts
        first, second = self.instruments[0], self.instruments[1]
        costs = FundCosts(DAY, date(2025, 3, 31), "EUR", (), 3, (
            FundCostLine(first.instrument_id, RationalAmount(40816, 100), RationalAmount(27270, 100),
                         RationalAmount(5842, 100), RationalAmount(1673, 10000), RationalAmount(0), RationalAmount(0),
                         ExactValue("0.23"), RationalAmount(63, 100), False),
            FundCostLine(second.instrument_id, RationalAmount(3454, 100), RationalAmount(1133, 100),
                         RationalAmount(-163, 100), RationalAmount(-448, 10000), None, None, None, None, False)),
            RationalAmount(63, 100), RationalAmount(23, 10000), (second.instrument_id,))
        from portman_v10.application.contracts import PaymentRow, PaymentsReport
        periods = tuple(f"2026-{month:02d}" for month in range(1, 4))
        booked = PaymentsReport(date(2026, 1, 1), DAY, "fees", "month", "EUR", (), 3, periods, (
            PaymentRow(first.instrument_id, None, None, (RationalAmount(797, 100), None, None), ("complete", "complete", "complete"),
                       RationalAmount(797, 100), "complete"),
            PaymentRow(None, self.depot.account_id, None, (None, None, RationalAmount(77, 10)), ("complete", "complete", "incomplete"),
                       RationalAmount(77, 10), "incomplete")),
            (RationalAmount(797, 100), None, RationalAmount(77, 10)), ("complete", "complete", "incomplete"),
            RationalAmount(1567, 100), "incomplete", ())
        with patch.object(ImportWorkflow, "get_fund_costs", return_value=costs) as fund_costs,                 patch.object(ImportWorkflow, "get_payments", return_value=booked) as payments:
            html = self._get("/neu/analyse?tab=gebuehren&date=2026-03-31")
            sold = self._get("/neu/analyse?tab=gebuehren&date=2026-03-31&sold=1")
        self.assertEqual([call.args[3] for call in fund_costs.call_args_list], [False, True])
        self.assertEqual(payments.call_args.args[:4], (date(2026, 1, 1), DAY, "fees", "month"))
        booked_html = html[html.index('id="an-fees-booked-title"'):]
        self.assertIn("Gebuchte Gebühren 2026", booked_html)
        self.assertIn('id="an-fees-booked-total">15,67 €</strong><sup', booked_html)
        self.assertIn("Fonds 1</a></td><td class=\"num\">7,97 €", booked_html)
        self.assertIn("Depot A</a></td><td class=\"num\">7,70 €<sup", booked_html)
        self.assertIn("<th scope=\"row\">Februar</th><td class=\"num\">–", booked_html)
        self.assertIn("ETF- und Fonds-Gebühren", html)
        self.assertIn("vom 31.03.2025 bis 31.03.2026", html)
        self.assertIn("0,63\xa0€ gesamt</strong> · 0,23\xa0% durchschnittl. Gebühren", html)
        table = html[html.index('id="an-fees-table"'):html.index('id="an-fees-note"')]
        self.assertLess(table.index("Fonds 1<"), table.index("Fonds 2<"))
        self.assertIn("408,16\xa0€", table)
        self.assertIn("ø 272,70\xa0€", table)
        self.assertIn("+58,42\xa0€", table)
        self.assertIn("↑ 16,73\xa0%", table)
        self.assertIn("−1,63\xa0€", table)
        self.assertIn("↓ 4,48\xa0%", table)
        self.assertIn("0,23\xa0%", table)
        self.assertIn(">TER fehlt</a>", table)
        self.assertIn("1 ohne gepflegte TER, nicht in der Summe.", html)
        self.assertIn('aria-checked="false"', html)
        self.assertIn('aria-checked="true"', sold)
        self.assertNotIn("Gebühren: Analyse in Vorbereitung", html)


class NeuAnalyseTaxTests(NeuAnalysePageTests):
    """Seite „Steuern“ (V10-427) und Analyse-Reiter Steuern: nur Anzeige aus Kern-DTOs."""

    def _tax(self, url):
        from portman_v10.application.contracts import (
            AdvanceTaxForecast, AdvanceTaxForecastSubject, ExemptionOrder, TaxCheck, TaxComponentTotal, TaxComponentValue,
            TaxMonthTotal, TaxNoticeEntry, TaxSubjectInput, TaxSummary, TaxYearOverview,
        )
        year = date.today().year
        subject = self.workflow.save_tax_subject(TaxSubjectInput("Bank A", "Inhaber 1", (self.depot.account_id,), None))
        self.subject_id = subject.tax_subject_id

        def total(ctype, subtype, amount, count=1, completeness="complete", currency="EUR"):
            return TaxComponentTotal(ctype, subtype, currency, ExactValue(amount) if amount is not None else None, count, completeness)
        totals = (total("tax", "CAPITAL_GAINS_TAX", "100"), total("tax", "SOLIDARITY_SURCHARGE", "5.5", 2, "incomplete"),
                  total("tax", "CHURCH_TAX", "0"), total("other", "gross_income", "400"),
                  total("other", "creditable_foreign_tax", "15"), total("advance_tax", "CAPITAL_GAINS_TAX", "12.5"),
                  total("tax", "WITHHOLDING_TAX", "3", currency="USD"))
        months = (TaxMonthTotal(3, (total("tax", "CAPITAL_GAINS_TAX", "120"), total("tax", "SOLIDARITY_SURCHARGE", "5.5"),
                                    total("tax", "CHURCH_TAX", "0"), total("other", "gross_income", "400"))),
                  TaxMonthTotal(5, (total("tax", "CAPITAL_GAINS_TAX", "-20"),
                                    total("tax", "SOLIDARITY_SURCHARGE", None, 1, "unknown"))))
        notice = TaxNoticeEntry("ev-1", date(year, 3, 15), "DIVIDEND", "Dividende", (self.instruments[0].instrument_id,),
                                (self.depot.account_id,), (), (
                                    TaxComponentValue("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("120")),
                                    TaxComponentValue("tax", "CHURCH_TAX", "EUR", ExactValue("0"), derived=True)))
        overview = TaxYearOverview(year, None, totals, (notice,), (), False, 7,
                                   checks=(TaxCheck("gap", date(year, 4, 1), "Jahresstand ohne passenden Beleg"),), checked_states=2,
                                   months=months)
        summary = TaxSummary(self.subject_id, year, ExemptionOrder(self.subject_id, year, date(year, 1, 1), None, ExactValue("1000"), 1),
                             (), ExactValue("400"), ExactValue("600"), date(year, 3, 15), "complete", 7,
                             bank_available=ExactValue("580"), bank_as_of=date(year, 4, 1))
        forecast = AdvanceTaxForecast(year, year + 1, date(year, 6, 30), (), (AdvanceTaxForecastSubject(
            self.subject_id, "Bank A · Inhaber 1", (self.depot.account_id,), RationalAmount(800), RationalAmount(700),
            ExactValue("600"), RationalAmount(5275, 100), RationalAmount(2638, 100), RationalAmount(25),
            RationalAmount(11, 8), RationalAmount(0), (self.depot.account_id,),
            ("Kurs geschätzt",)),), 7)
        from portman_v10.application.contracts import TaxByInstrument, TaxInstrumentRow
        first, second = self.instruments[0].instrument_id, self.instruments[1].instrument_id
        by_instrument = TaxByInstrument(year, None, (
            TaxInstrumentRow("instrument", first, (total("tax", "CAPITAL_GAINS_TAX", "20"),), 1, 0),
            TaxInstrumentRow("instrument", second, (total("tax", "CAPITAL_GAINS_TAX", "80"), total("tax", "SOLIDARITY_SURCHARGE", "4.4"),
                                                    total("advance_tax", "CAPITAL_GAINS_TAX", "12.5")), 2, 1),
            TaxInstrumentRow("none", None, (total("tax", "CAPITAL_GAINS_TAX", "0.5"),), 1, 0)), 7)
        with patch.object(ImportWorkflow, "get_tax_year_overview", return_value=overview) as getter, \
                patch.object(ImportWorkflow, "get_tax_summary", return_value=summary), \
                patch.object(ImportWorkflow, "get_tax_by_instrument", return_value=by_instrument), \
                patch.object(ImportWorkflow, "forecast_advance_tax", return_value=forecast):
            html = self._get(url.format(year=year))
        return html, getter, year

    def test_tax_page_shows_kpis_exemption_months_kinds_forecast_and_checks(self):
        html, getter, year = self._tax("/neu/steuern?jahr={year}")
        # Erster Aufruf = Übersicht; der Kern fragt danach je Steuerbezug weitere Jahresübersichten ab.
        self.assertEqual(getter.call_args_list[0].args, (year, None))
        kpis = html[html.index('id="an-tax-kpis"'):html.index('id="an-tax-orders-title"')]
        # 100 + 5,50 + 0; Soli unvollständig → Stern; Vorabpauschale getrennt, nicht hinzugezählt.
        self.assertIn("105,50\xa0€", kpis)
        self.assertIn("<sup", kpis)
        self.assertIn("400,00\xa0€", kpis)
        self.assertIn("von 1.000,00\xa0€", kpis)
        self.assertIn("15,00\xa0€", kpis)
        self.assertIn("12,50\xa0€", kpis)
        self.assertIn("Werte in USD nicht enthalten", html)
        self.assertIn("1 offener Hinweis im Abgleich mit der Bank", html[html.index('id="tax-points"'):])
        self.assertIn("600,00\xa0€ frei", html[html.index('id="an-tax-orders-short"'):])
        pots = self._tax("/neu/steuern?ansicht=toepfe&jahr={year}")[0]
        self.assertIn('id="an-tax-pots"', pots)
        self.assertIn("Belegter Bankstand", pots)
        html = self._tax("/neu/steuern?ansicht=freistellung&jahr={year}")[0]
        orders = html[html.index('id="an-tax-orders"'):]
        self.assertIn("Bank A", orders)
        self.assertIn("400,00\xa0€ / 1.000,00\xa0€", orders)
        self.assertIn("frei 600,00\xa0€ · 40\xa0% verbraucht", orders)
        self.assertIn('style="width: 40.00%"', orders)
        self.assertIn("laut Bank frei 580,00\xa0€", orders)
        self.assertIn("weicht ab", orders)
        html = self._tax("/neu/steuern?ansicht=belege&jahr={year}")[0]
        chart = html[html.index('id="an-tax-chart"'):html.index('id="an-tax-months"')]
        # Seit 11.12.2026 (1f489ad): Balken enthält KiSt, die Beschriftung nennt nur KapESt und Soli.
        self.assertIn("<title>Mär: KapESt 120,00 € · Soli 5,50 €</title>", chart)
        self.assertIn('class="tax-refund is-partial"', chart, "Mai: Erstattung, Soli unbekannt")
        self.assertIn("Mai: KapESt −20,00 € · Soli unbekannt (unvollständig)", chart)
        self.assertEqual(chart.count("<rect "), 2)
        table = html[html.index('id="an-tax-months"'):html.index('id="an-tax-kinds"')]
        self.assertLess(table.index(">März<"), table.index(">Mai<"))
        self.assertIn("1 Steuermitteilung", table)
        self.assertIn('href="/transactions/ev-1"', table)
        self.assertIn("Fonds 1 · Bank A", table, "Steuermitteilung nennt das Bankinstitut (20.12.2026)")
        # Seit 1f489ad: KiSt je Mitteilung nicht mehr einzeln gezeigt, daher auch kein Hinweis „abgeleitet“ zur KiSt.
        self.assertNotIn("abgeleitet", table)
        kinds = html[html.index('id="an-tax-kinds"'):html.index('id="an-tax-instruments-title"')]
        for label in ("Kapitalertragsteuer", "Solidaritätszuschlag", "Kirchensteuer", "Kapitalertragsteuer auf Vorabpauschale",
                      "Anrechenbare ausländische Quellensteuer"):
            self.assertIn(label, kinds)
        self.assertNotIn("Ausländische Quellensteuer<", kinds, "nur USD belegt, nicht umgerechnet")
        instruments = html[html.index('id="an-tax-instruments"'):html.index('id="an-tax-instruments-note"')]
        # Größte Steuer zuerst (Fonds 2: 80 + 4,40), Zeile „Ohne Wertpapier“ am Ende.
        self.assertLess(instruments.index("Fonds 2<"), instruments.index("Fonds 1<"))
        self.assertLess(instruments.index("Fonds 1<"), instruments.index("Ohne Wertpapier"))
        self.assertIn("84,40\xa0€", instruments)
        self.assertIn("12,50\xa0€", instruments)
        self.assertIn("0,50\xa0€", instruments)
        self.assertIn(f'href="/neu/wertpapier/{self.instruments[1].instrument_id}"', instruments)
        advance = self._tax("/neu/steuern?ansicht=vorab&jahr={year}")[0]
        forecast = advance[advance.index('id="an-tax-forecast"'):advance.index('id="advance-tax-checks"')]
        self.assertIn(f"Prognose für Januar {year + 1}", advance)
        self.assertIn("700,00\xa0€", forecast)
        self.assertIn("höchstens 800,00\xa0€", forecast)
        self.assertIn("26,38\xa0€", forecast)
        self.assertRegex(forecast, r"KapESt 25,00\xa0€ · Soli (≈ )?1,38\xa0€", "erwartete Steuer nach Steuerart")
        self.assertIn("Depot A", forecast)
        self.assertIn("Kurs geschätzt", forecast)
        checks = html[html.index('id="an-tax-checks-title"'):html.index('id="an-tax-note"')]
        self.assertIn("2 Stände laut Bank geprüft (Jahresstände und Quellensteuertopf) · 1 Hinweis offen", checks)
        self.assertIn("Jahresstand ohne passenden Beleg", checks)
        self.assertIn('id="tax-subject"', html)
        self.assertIn(f"‹ {year - 1}", html)

    def test_analysis_tab_is_a_short_overview_with_preview(self):
        """V10-427: Reiter Steuern zeigt Übersicht und Vorschau; Tabellen und Eingaben stehen auf der Seite „Steuern“."""
        html, _getter, year = self._tax("/neu/analyse?tab=steuern&date={year}-06-30")
        self.assertIn("105,50\xa0€", html[html.index('id="an-tax-kpis"'):])
        self.assertIn('id="an-tax-orders-short"', html)
        self.assertIn('id="an-tax-preview-kpis"', html)
        self.assertIn('id="an-forecast-taxes"', html)
        self.assertIn(f'id="an-tax-page" href="/neu/steuern?jahr={year}"', html)
        for detail in ('id="an-tax-months"', 'id="an-tax-kinds"', 'id="an-tax-checks"', 'id="an-tax-untaxed"', "exemption-order-form"):
            self.assertNotIn(detail, html)
        filtered = self._get(f"/neu/analyse?tab=steuern&date={year}-06-30&depot={self.depot.account_id}")
        self.assertIn("Steuerbezug Bank A · Inhaber 1, zu dem das gewählte Depot gehört.", filtered)
        income = self._get(f"/neu/analyse?tab=vorschau&date={year}-06-30")
        self.assertIn('id="an-forecast-months"', income)
        self.assertNotIn('id="an-forecast-taxes"', income)

    def test_tax_page_filters_by_tax_subject(self):
        html, getter, year = self._tax("/neu/steuern?ansicht=belege&jahr={year}&subject=unbekannt")
        self.assertEqual(getter.call_args_list[0].args, (year, None), "unbekannter Steuerbezug → alle Banken")
        with patch.object(ImportWorkflow, "get_tax_year_overview", wraps=self.workflow.get_tax_year_overview) as getter:
            filtered = self._get(f"/neu/steuern?ansicht=belege&jahr={year}&subject={self.subject_id}")
        self.assertEqual(getter.call_args_list[0].args, (year, self.subject_id))
        self.assertIn(f'value="{self.subject_id}" selected', filtered)

    def test_tax_page_shows_portman_only_sums_without_bank_certificate(self):
        """Jahressummen je Bank und Jahr (20.12.2026): ohne Bescheinigung nur die selbst berechnete Spalte „Portman“."""
        html, _getter, year = self._tax("/neu/steuern?ansicht=belege&jahr={year}")
        section = html[html.index('id="an-tax-banksums-section"'):]
        section = section[:section.index("</details>")]
        self.assertIn("Jahressummen laut Bank und Portman", section)
        card = section[section.index('<div class="card tax-banksums">'):]
        self.assertIn("<strong>Bank A</strong>", card)
        self.assertIn("<span>Inhaber 1</span>", card)
        self.assertIn("keine Bescheinigung der Bank", card)
        self.assertIn('<th class="num">Portman</th>', card)
        self.assertNotIn('<th class="num">Bank</th>', card)
        kapest = card[card.index("<td>Kapitalertragsteuer"):]
        self.assertIn("112,50", kapest[:kapest.index("</tr>")], "Abrechnungen und Vorabpauschalen")

    def test_tax_page_marks_loss_pot_timing_offset_with_adjustment_document(self):
        """V10-339 in /neu: Verlust am Stichtag, Verrechnung erst durch den späteren Steuerausgleich der Bank."""
        from portman_v10.application.loss_pot_reconciliation import LossPotComparison, LossPotReview, LossPotTimingAdjustment

        year = date.today().year
        sale, adjustment = date(year, 3, 31), date(year, 4, 1)
        review = LossPotReview(
            "Bank A", "Inhaber 1", "STOCK_LOSSES", adjustment, RationalAmount(100), RationalAmount(40), 2, 0,
            ExactValue("0"), "doc-ausgleich", RationalAmount(0), RationalAmount(0), RationalAmount(0), "",
            comparisons=(
                LossPotComparison(sale, ExactValue("40"), RationalAmount(0), RationalAmount(-40), "doc-verkauf", "",
                                  LossPotTimingAdjustment(adjustment, "doc-ausgleich", "TAX_ADJUSTMENT"), ExactValue("0")),
                LossPotComparison(adjustment, ExactValue("0"), RationalAmount(0), RationalAmount(0), "doc-ausgleich", "",
                                  before=ExactValue("40"), evidence_status="Bankausgleich belegt"),
            ))
        with patch("portman_v10.application.loss_pot_reconciliation.review_loss_pot_history", return_value=(review,)):
            html, _getter, year = self._tax("/neu/steuern?ansicht=toepfe&jahr={year}")
        history = html[html.index("Belegte Bankstände und Abgleichsverlauf"):html.index("</details>", html.index("Belegte Bankstände"))]
        self.assertIn("Abgleichsverlauf · 1 Zeitversatz</summary>", history)
        offset_row = history[history.index(f"<td>31. März {year}</td>"):history.index(f"<td>1. April {year}</td>")]
        self.assertIn("<strong>Zeitversatz</strong> (−40,00", offset_row, "ursprüngliche Differenz bleibt sichtbar")
        self.assertIn(f'ausgeglichen durch <a href="/documents/doc-ausgleich">Steuerausgleich vom 1. April {year}</a>', offset_row)
        self.assertIn('<a href="/documents/doc-verkauf">Beleg</a>', offset_row)
        settled_row = history[history.index(f"<td>1. April {year}</td>"):]
        self.assertNotIn("Zeitversatz", settled_row)
        self.assertIn("Bankausgleich belegt", settled_row)


if __name__ == "__main__":
    unittest.main()


class NeuAnalyseTradesTests(NeuAnalysePageTests):
    """Reiter Trades (10. Dezember 2026): nur Anzeige aus get_trade_analysis."""

    def test_trades_tab_shows_kpis_months_instruments_and_list(self):
        from portman_v10.application.contracts import TradeAmount, TradeAnalysis, TradeInstrumentRow, TradeMonth, TradeRow
        first, second = self.instruments[0].instrument_id, self.instruments[1].instrument_id
        none = TradeAmount(None, None, 0)
        months = tuple(TradeMonth(month, TradeAmount(RationalAmount(1005, 10), "incomplete", 2) if month == 1 else none,
                                  TradeAmount(RationalAmount(250), "complete", 1) if month == 3 else none)
                       for month in range(1, 13))
        analysis = TradeAnalysis(
            2026, (), 5, TradeAmount(RationalAmount(1005, 10), "incomplete", 2), TradeAmount(RationalAmount(250), "complete", 1),
            TradeAmount(None, "unknown", 1), None, None, months,
            (TradeInstrumentRow(first, TradeAmount(RationalAmount(1005, 10), "incomplete", 2), none, none),
             TradeInstrumentRow(second, none, TradeAmount(RationalAmount(250), "complete", 1), TradeAmount(None, "unknown", 1))),
            (TradeRow("s1", date(2026, 3, 2), "SELL", self.depot.account_id, second, RationalAmount(5, 2), RationalAmount(250),
                      "EUR", None, "unknown", "Kaufposten fehlt"),
             TradeRow("b2", date(2026, 1, 20), "BUY", self.depot.account_id, first, RationalAmount(1, 4), None, None),
             TradeRow("b1", date(2026, 1, 5), "BUY", self.depot.account_id, first, RationalAmount(1), RationalAmount(1005, 10), "EUR")),
            ("USD",), (2026, 2025))
        with patch.object(ImportWorkflow, "get_trade_analysis", return_value=analysis) as getter:
            html = self._get("/neu/analyse?tab=trades&date=2026-03-31")
            found = self._get("/neu/analyse?tab=trades&date=2026-03-31&q=Fonds%202")
        self.assertEqual(getter.call_args.args, (2026, ()))
        kpis = html[html.index('id="an-trades-kpis"'):html.index('id="an-trades-currencies"')]
        self.assertIn("100,50 €</span> <button", kpis)
        self.assertIn('title="unvollständig – fehlende Beträge nachtragen"', kpis)
        self.assertIn(">unvollständig</button>", kpis, "Kennzahl: „unvollständig“ öffnet das Fenster zum Nachtragen")
        self.assertIn("250,00 €", kpis)
        self.assertIn("Realisiertes Ergebnis</dt><dd><span title=\"Betrag in den Belegen nicht ausgewiesen\">unbekannt", kpis)
        self.assertIn("Trades in USD nicht in den Summen", html)
        self.assertEqual(html[html.index('id="an-trades-months"'):].split("</table>")[0].count("<tr"), 13)
        instruments = html[html.index('id="an-trades-instruments"'):html.index('id="an-trades-list-title"')]
        self.assertLess(instruments.index("Fonds 1<"), instruments.index("Fonds 2<"))
        self.assertIn("2 Käufe", instruments)
        trades = html[html.index('id="an-trades-list"'):html.index('id="an-trades-note"')]
        self.assertLess(trades.index("02.03.2026"), trades.index("05.01.2026"))
        self.assertIn("2,5</td>", trades)
        self.assertIn('title="Betrag nicht als Geldbuchung erfasst – nachtragen" aria-label="Betrag nicht als Geldbuchung erfasst – nachtragen">unbekannt</button>', trades)
        self.assertIn("event=b2", trades, "der Kauf ohne Betrag öffnet sein Fenster zum Nachtragen")
        self.assertIn('title="Kaufposten fehlt">unbekannt', trades)
        self.assertIn('href="/realized-gains?year=2026"', html)
        found_list = found[found.index('id="an-trades-list"'):found.index('id="an-trades-note"')]
        self.assertEqual(found_list.count("<tr"), 2, "Suche: Kopfzeile und der Verkauf von Fonds 2")
