"""Neue Oberfläche, Seite „Depotbestand“ (/neu/bestand, 1. Dezember 2026): nur Daten aus get_depot_holdings."""
from dataclasses import replace
from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountInput, DepotHolding, DepotHoldings, DepotMetricTotal, DepotReturnTotal, InstrumentIdentifier, InstrumentInput,
    TransactionPage, TransactionSummary,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.neu import de_number, sort_value
from portman_v10.web.server import create_app


BASE_URL = "http://127.0.0.1:8765"
HTMX = {"HX-Request": "true", "HX-Target": "holdings-view"}
PANE = {"HX-Request": "true", "HX-Target": "detail-pane"}


class GermanNumberTests(unittest.TestCase):
    def test_digits_stay_exact_only_separators_change(self):
        self.assertEqual(de_number("1234567.891"), "1.234.567,891")
        self.assertEqual(de_number("350", min_decimals=2), "350,00")
        self.assertEqual(de_number("-1234.5", min_decimals=2), "−1.234,50")
        self.assertEqual(de_number("70.25", signed=True), "+70,25")
        self.assertEqual(de_number("0.00", signed=True), "0,00")
        self.assertEqual(de_number("≈ 99.6667"), "≈ 99,6667")
        self.assertEqual(de_number("1/3"), "1/3")

    def test_unknown_is_not_zero(self):
        self.assertEqual(de_number(None), "–")
        self.assertEqual(de_number("Unbekannt"), "–")

    def test_sort_value_is_canonical_decimal_and_unknown_is_empty(self):
        """Spaltensortierung: Sortierwert ist der kanonische Dezimaltext; unbekannt/Bruch leer (steht am Ende)."""
        self.assertEqual(sort_value("-1234.5"), "-1234.5")
        self.assertEqual(sort_value("≈ 99.6667"), "99.6667")
        self.assertEqual(sort_value("+70.25"), "+70.25")
        for value in (None, "Unbekannt", "1/3", ""):
            self.assertEqual(sort_value(value), "")


class NeuBestandPageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.store = SQLiteStore(self.data_dir / "v10.sqlite")
        self.store.migrate()
        self.depot_a = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        self.depot_b = self.store.save_account(AccountInput("Depot B", "position", "depot", "Bank B"), None)
        old = self.store.save_account(AccountInput("Altdepot", "position", "depot", "Bank C"), None)
        self.depot_old = self.store.deactivate_account(old.account_id, old.revision)
        self.instrument = self.store.save_instrument(InstrumentInput(
            "Indexfonds", "ETF", isin="DE0008474511", wkn="847451",
            identifiers=(InstrumentIdentifier("user", "ticker", "XETR", "ETF1"),)), None)
        self.bond_fund = self.store.save_instrument(InstrumentInput("Rentenfonds", "fund", isin="LU0000000001"), None)
        self.workflow = ImportWorkflow(self.store, self.data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.as_of = date(2026, 3, 31)
        self.items = (
            DepotHolding(self.depot_a.account_id, self.instrument.instrument_id, self.as_of, self.as_of,
                         RationalAmount.from_decimal("3.5"), RationalAmount.from_decimal("3.5"), "reported", "r1",
                         market_value=ExactValue("4200.25"), market_value_currency="EUR",
                         purchase_value=ExactValue("3500"), purchase_value_currency="EUR",
                         gain_loss=ExactValue("700.25"), gain_loss_currency="EUR",
                         entry_price=RationalAmount.from_decimal("1000"), entry_price_currency="EUR",
                         entry_price_source="reported", security_wkn="847451",
                         fifo_cost_basis=RationalAmount(3500), fifo_cost_currency="EUR", fifo_cost_status="known"),
            DepotHolding(self.depot_b.account_id, self.bond_fund.instrument_id, self.as_of, date(2026, 2, 28),
                         RationalAmount.from_decimal("2"), RationalAmount.from_decimal("2"), "calculated", "r2",
                         gain_loss=ExactValue("-40"), gain_loss_currency="EUR",
                         entry_price=RationalAmount.from_decimal("100"), entry_price_currency="EUR",
                         entry_price_source="calculated"),
        )
        self.totals = (
            DepotMetricTotal("market_value", "EUR", ExactValue("4200.25"), "incomplete", 2, 1,
                             (self.instrument.instrument_id,)),
            DepotMetricTotal("gain_loss", "EUR", ExactValue("660.25"), "complete", 2, 0),
            # Ausgewiesene Stückzinsen zeigt die neue Oberfläche nicht (Nutzerentscheidung 2. Dezember 2026).
            DepotMetricTotal("accrued_interest", "EUR", ExactValue("1.25"), "complete", 2, 0),
        )

    def _holdings(self, as_of, account_ids=(), **_kwargs):
        items = tuple(item for item in self.items if not account_ids or item.account_id in account_ids)
        return DepotHoldings(as_of, 4, items, totals=self.totals if not account_ids else (),
                             returns=getattr(self, "returns", ()) if not account_ids else ())

    def _get(self, url, headers=None):
        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=self._holdings) as core:
            response = self.client.get(url, base_url=BASE_URL, headers=headers or {})
        return response, core

    def test_day_gain_in_row_total_and_security_page_unknown_stays_open(self):
        self.items = (replace(self.items[0], api_day_gain=RationalAmount(42), api_day_previous_value=RationalAmount(4200),
                              api_price_date=date(2026, 3, 31), api_previous_price_date=date(2026, 3, 30)), self.items[1])
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        html = unescape(response.get_data(as_text=True))
        total = html.split('id="nb-total-day"')[1].split("</div>")[0]
        for text in ("+42,00", "+1,00", "ohne 1", "gegenüber dem vom 30.03."):
            self.assertIn(text, total)
        cells = [part.split("</td>")[0] for part in html.split('data-label="Zum Vortag"')[1:]]
        self.assertEqual(len(cells), 2)
        self.assertIn("+42,00", cells[0])
        self.assertIn("–", cells[1], "ohne Vergleichskurs unbekannt, nie 0")
        page, _core = self._get(f"/neu/wertpapier/{self.instrument.instrument_id}?date=2026-03-31")
        self.assertIn("+42,00", unescape(page.get_data(as_text=True)).split('id="sec-day"')[1].split("</div>")[0])

    def test_price_development_column_and_remembered_period(self):
        from portman_v10.application.price_development import PriceDevelopment
        key = self.instrument.instrument_id

        def developments(_self, as_of, periods, ids):
            return {item: {months: PriceDevelopment(RationalAmount(months, 48), as_of, date(2025, 3, 31), as_of) if item == key
                           else PriceDevelopment(None, as_of, reason="kein Kurs von damals im Kurscache") for months in periods} for item in ids}

        def page(query=""):
            html = unescape(self._get("/neu/bestand?date=2026-03-31" + query)[0].get_data(as_text=True))
            return html, [part.split("</td>")[0] for part in html.split("data-development=")[1:]]
        with patch("portman_v10.infrastructure.import_workflow.ImportWorkflow.get_price_developments", developments):
            html, cells = page()
            self.assertEqual([cell[:5].split('"')[1] for cell in cells], ["3", "12", "36", "60", "120"] * 2)
            self.assertIn("+6,25", cells[0])
            self.assertIn("+250,00", cells[4])
            self.assertIn("gegenüber 31.03.2025", cells[1])
            self.assertIn("kein Kurs von damals", cells[5])
            self.assertIn("–", cells[5], "ohne Kurs unbekannt, nie 0")
            self.assertIn('colspan="15"', html)
            for label in ("3\u00a0M", "10\u00a0J"):
                self.assertIn(f"{label}</th>", html)
            html, cells = page("&spalten=12,120")
            self.assertEqual(len(cells), 4)
            self.assertIn('colspan="9"', html)
            self.assertNotIn("data-metric=", html)
            self.assertEqual(len(page()[1]), 4, "Auswahl gemerkt")
            html, cells = page("&spalten=0")
            self.assertEqual((len(cells), html.count("data-metric=")), (0, 0))
            html, cells = page("&spalten=7")
            self.assertEqual((len(cells), html.count("data-metric=")), (10, 6), "unbekannte Spalte: alle")

    def test_metric_columns_come_last_and_missing_returns_are_loaded_afterwards(self):
        from portman_v10.application.instrument_returns import InstrumentReturn, InstrumentReturns
        from portman_v10.application.volatility import PriceVolatility
        key, calls = self.instrument.instrument_id, []
        line = InstrumentReturn((key,), True, False, True, "price", date(2024, 1, 31), self.as_of, ttwror=RationalAmount(21, 100),
                                ttwror_annual=RationalAmount(1, 10), irr=RationalAmount(-5, 100))
        volatility = {key: PriceVolatility(RationalAmount(2278, 10000), date(2025, 3, 31), date(2026, 3, 30), 1)}

        def returns(_self, as_of, accounts=(), currency="EUR", *, only_ready=False):
            calls.append((accounts, only_ready))
            return None if only_ready else InstrumentReturns(as_of, currency, accounts, 4, (line,))

        def page(query=""):
            html = unescape(self._get("/neu/bestand?date=2026-03-31" + query)[0].get_data(as_text=True))
            return html, [part.split("</td>")[0] for part in html.split("data-metric=")[1:]]
        with (patch.object(ImportWorkflow, "get_instrument_returns", returns),
              patch.object(ImportWorkflow, "get_volatilities", lambda _self, as_of, ids: volatility)):
            html, cells = page()
            self.assertEqual([cell.split('"')[1] for cell in cells], ["vola", "izf", "ttwror"] * 2)
            self.assertLess(html.index('data-label="Wertentwicklung"'), html.index('data-metric="vola"'))
            self.assertIn("22,78", cells[0])
            self.assertNotIn("+22,78", cells[0], "Schwankung hat kein Vorzeichen")
            self.assertIn("1 Fehlkurs weggelassen", cells[0])
            self.assertIn("–", cells[3], "ohne Kurse unbekannt, nie 0")
            self.assertIn("…", cells[1])
            self.assertIn('id="nb-metrics-load" hx-get="/neu/bestand?date=2026-03-31&step=month&kennzahlen=1"', html)
            html, cells = page(f"&kennzahlen=1&depot={self.depot_a.account_id}")
            self.assertNotIn("nb-metrics-load", html, "kein zweites Nachladen")
            self.assertIn("−5,00", cells[1])
            for text in ("+21,00", "+10,00\u00a0% p.\u00a0a.", "ab 01.2024", "Kurs fehlt oder ist zu alt"):
                self.assertIn(text, cells[2])
            self.assertEqual(calls, [((), True), ((self.depot_a.account_id,), False)])
            page("&spalten=vola")
            self.assertEqual(len(calls), 2, "ausgeblendet: keine Rechnung")

    def test_all_depots_show_positions_and_core_totals_in_german_notation(self):
        response, core = self._get("/neu/bestand?date=2026-03-31")
        self.assertEqual(response.status_code, 200)
        html = unescape(response.get_data(as_text=True))
        self.assertIn("css/neu.css", html)
        self.assertIn('Depotbestand <span class="visually-hidden">am 31. März 2026</span>', html)
        # Ein Kernabruf liefert Positionen und Summen; ohne Reportverlauf und ohne ausgebuchte Positionen.
        self.assertEqual(core.call_count, 1)
        self.assertEqual(core.call_args.args[1], ())
        self.assertIs(core.call_args.kwargs["include_history"], False)
        self.assertIs(core.call_args.kwargs["include_closed"], False)
        table = html[html.index('id="nb-holdings-table"'):html.index("</table>")]
        for label in ("Stücke", "Kaufwert", "Kurswert", "Wertentwicklung"):
            self.assertIn(f'<th scope="col" class="r">{label}</th>', table)
        self.assertNotIn('<th scope="col" class="r">Kaufkurs (Bank)</th>', table)
        self.assertNotIn("Kaufkurs aus Belegen", html)
        # Name öffnet den Detailbereich (ohne JavaScript: Seite mit ?pos=); Wertpapierseite über Kontextmenü/Detailbereich.
        self.assertRegex(table, r'<a class="security-name" href="/neu/bestand\?date=2026-03-31&step=month&pos=[0-9a-f]+" '
                                r'hx-get="/neu/bestand/position\?instrument=[0-9a-f]+&date=2026-03-31&step=month" '
                                r'hx-target="#detail-pane" hx-swap="outerHTML" data-pane-link>Indexfonds</a>')
        self.assertRegex(table, r'data-instrument-url="/neu/wertpapier/[^"]+\?date=2026-03-31"')
        for text in ("847451", "DE0008474511", "ETF1 (XETR)", "3,5", "4.200,25&nbsp;€", "1.000,00&nbsp;€",
                     "+700,25&nbsp;€", "−40,00&nbsp;€", "Depot A", "Depot B"):
            self.assertIn(text.replace("&nbsp;", "\xa0"), table)
        # Fehlender Kurswert bleibt unbekannt, nicht 0; berechneter Bestand ist gekennzeichnet.
        self.assertIn('title="nicht belegt">–', table)
        self.assertNotIn(">0,00\xa0€", table)
        self.assertIn(">berechnet</span>", table)
        # Kennzeichnung steht unter der Stückzahl, nicht in der Wertpapierspalte (Nutzerwunsch 2. Dezember 2026).
        for cell in re.findall(r'<th scope="row" class="sec-cell">.*?</th>', table, re.S):
            self.assertNotIn("berechnet", cell)
        self.assertRegex(table, r'data-label="Stücke"[^>]*>.*?</span>\s*<span class="sub" title="Stand des Reports: [^"]*">berechnet</span>')
        totals = self._kpis(html)
        self.assertIn("4.200,25\xa0€", totals)
        self.assertIn("ohne 1 Position", totals)
        self.assertIn("+660,25\xa0€", totals)
        self.assertNotIn("Stückzinsen", html)  # neue Oberfläche ohne Stückzinsen
        self.assertNotIn("1,25", totals)
        self.assertIn("2 Positionen", totals)
        self.assertIn("2 Depots", totals)

    def test_position_table_is_sortable_with_machine_readable_sort_values(self):
        """Klick auf Spaltenkopf sortiert im Browser; Sortierwerte kommen exakt vom Server, unbekannt bleibt leer."""
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        html = unescape(response.get_data(as_text=True))
        self.assertNotIn("data-no-sort", html, "Positionen sind sortierbar (neu.js)")
        self.assertIn('<script src="/static/js/neu.js" defer></script>', html)
        script = self.client.get("/static/js/neu.js", base_url=BASE_URL)
        self.assertIn("const enhanceTables", script.get_data(as_text=True))
        script.close()
        table = html[html.index('id="nb-holdings-table"'):html.index("</table>")]
        self.assertIn('class="sec-cell" data-sort-value="Indexfonds"', table)
        # Wertentwicklung sortiert nach Prozent: 700,25 ÷ 3.500 = 20,007… %; ohne Kaufwert unbekannt (leer).
        for label, values in (("Stücke", ("3.5", "2")), ("Kurswert", ("4200.25", "")),
                              ("Wertentwicklung", ("20.01", "")), ("Kaufwert", ("3500", ""))):
            found = re.findall(rf'data-label="{re.escape(label)}" data-sort-value="([^"]*)"', table)
            self.assertCountEqual(found, values, label)

    def test_stocks_come_first_with_separator_and_purchase_value_column(self):
        """Nutzerwunsch 2. Dezember 2026: Aktien vor ETF/Sonstigen mit Trennlinie; Spalte Kaufwert aus dem Kern."""
        stock = self.store.save_instrument(InstrumentInput("Zeta AG", "stock", isin="DE0007164600"), None)
        self.items = self.items + (
            DepotHolding(self.depot_a.account_id, stock.instrument_id, self.as_of, self.as_of,
                         RationalAmount.from_decimal("10"), RationalAmount.from_decimal("10"), "reported", "r3",
                         fifo_cost_basis=RationalAmount(2469, 2), fifo_cost_currency="EUR", fifo_cost_status="known"),)
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        table = unescape(response.get_data(as_text=True))
        table = table[table.index('id="nb-holdings-table"'):table.index("</table>")]
        self.assertIn('<th scope="col" class="r">Kaufwert</th>', table)
        # Anwendungsrahmen (4. Dezember 2026): beschriftete Gruppenzeile statt Trennlinie, mit Anzahl.
        rows = []
        for segment in table.split("<tr class=")[1:]:
            kind, group = re.match(r'"(group-row|row)" data-group="(\d)"', segment).groups()
            text = (re.sub(r"<[^>]+>", " ", segment[segment.index(">") + 1:segment.index("</tr>")]).split() if kind == "group-row"
                    else [re.search(r'data-sort-value="([^"]*)"', segment).group(1)])
            rows.append((kind, group, " ".join(text)))
        self.assertEqual(rows, [("group-row", "0", "Aktien 1"), ("row", "0", "Zeta AG"),
                                ("group-row", "1", "ETF, Fonds & Sonstige 2"), ("row", "1", "Indexfonds"), ("row", "1", "Rentenfonds")])
        self.assertIn('data-label="Kaufwert" data-sort-value="1234.5"><span class="num ">1.234,50 €</span>', table)
        self.assertIn('data-label="Kaufwert" data-sort-value="3500">', table)

    def test_gain_loss_tile_shows_percentage_from_core_and_nothing_when_unknown(self):
        """Nutzerwunsch 2. Dezember 2026: neben der Wertentwicklung deren Prozentwert aus DepotHoldings.returns."""
        self.returns = (DepotReturnTotal("EUR", RationalAmount.from_decimal("660.25") / RationalAmount.from_decimal("2300"), 2, 0),)
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        kpis = self._kpis(unescape(response.get_data(as_text=True)))
        self.assertIn('<span class="num tone-positive pill">+28,71 %</span>', kpis)  # 660,25 ÷ 2.300 = 28,706… %
        self.returns = (DepotReturnTotal("EUR", None, 2, 1),)
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        self.assertNotIn("%</span>", self._kpis(unescape(response.get_data(as_text=True))))

    def test_api_price_values_row_and_report_value_stays_in_detail(self):
        """Nutzerentscheidung 8. Dezember 2026: neuerer Kurs-API-Kurs bewertet die Zeile („Kurs-API“, berechnet); der
        Reportwert bleibt im Detailbereich sichtbar. Nur Kernwerte (api_*), keine eigene Rechnung."""
        self.items = (replace(self.items[0], api_price=RationalAmount(1300), api_price_currency="USD",
                              api_price_date=date(2026, 4, 1), api_price_source="kurs-api:yahoo",
                              api_fx_rate=RationalAmount.from_decimal("1.25"),
                              api_market_value=RationalAmount.from_decimal("3640"),
                              fifo_cost_basis=RationalAmount(3510),
                              api_purchase_value=RationalAmount(3500), api_purchase_source="reported",
                              api_gain_loss=RationalAmount(140), api_return_ratio=RationalAmount(140, 3500),
                              api_value_currency="EUR"),)
        response, _core = self._get("/neu/bestand?date=2026-04-02")
        html = unescape(response.get_data(as_text=True))
        table = html[html.index('id="nb-holdings-table"'):html.index("</table>")]
        for text in ("3.640,00\xa0€", "1.300,00\xa0$", ">Kurs-API</span>", "01.04.2026", "+140,00\xa0€", "+4,00\xa0%",
                     "EZB-Kurs 1,25 USD je EUR"):
            self.assertIn(text, table)
        self.assertIn('data-label="Kaufwert" data-sort-value="3510"', table)
        self.assertNotIn(">4.200,25", table)  # Reportwert nur noch im Tooltip und im Detailbereich
        self.assertIn("Kurse abrufen", html)
        instrument_id = self.instrument.instrument_id
        pane, _core = self._get(f"/neu/bestand/position?instrument={instrument_id}&date=2026-04-02", PANE)
        detail = unescape(pane.get_data(as_text=True))
        self.assertIn("Laut Report", detail)
        self.assertIn("4.200,25\xa0€", detail)
        self.assertIn("EZB-Kurs 1,25 USD je EUR", detail)

    def test_fetch_prices_button_posts_with_form_protection(self):
        """„Kurse abrufen“ ruft fetch_api_prices erst auf Klick (POST mit Formularschutz) und meldet das Ergebnis."""
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        token = re.search(r'name="_csrf_token" value="([^"]+)"', response.get_data(as_text=True)).group(1)
        headers = {"Origin": BASE_URL, "Referer": BASE_URL + "/"}
        result = {"saved": 2, "missing": 1, "rates": 1, "without_rate": 0, "api_url": "http://kurs-api.test"}
        with patch.object(ImportWorkflow, "fetch_api_prices", return_value=result) as fetch:
            refused = self.client.post("/neu/bestand/kurse", base_url=BASE_URL, headers=headers, data={"date": "2026-03-31"})
            self.assertEqual(fetch.call_count, 0)
            self.assertGreaterEqual(refused.status_code, 400)
            posted = self.client.post("/neu/bestand/kurse", base_url=BASE_URL, headers=headers,
                                      data={"_csrf_token": token, "date": "2026-03-31", "step": "week",
                                            "depot": self.depot_a.account_id})
        self.assertEqual(posted.status_code, 302)
        self.assertEqual(fetch.call_args.args, (date(2026, 3, 31), (self.depot_a.account_id,)))
        self.assertIn("/neu/bestand?date=2026-03-31&step=week&depot=", posted.headers["Location"])
        page, _core = self._get(posted.headers["Location"])
        self.assertIn("2 Kurse aus der Kurs-API gespeichert, 1 Wertpapiere ohne Kurs.", unescape(page.get_data(as_text=True)))

    @staticmethod
    def _kpis(html):
        """Kennzahlenleiste (Anwendungsrahmen, 4. Dezember 2026)."""
        start = html.index('id="nb-totals"')
        return html[start:html.index("</dl>", start)]

    def _cells(self, html, label):
        table = html[html.index('id="nb-holdings-table"'):html.index("</table>")]
        return re.findall(rf'<td class="r[^"]*" data-label="{re.escape(label)}"[^>]*>(.*?)</td>', table, re.S)

    def test_columns_show_percentage_price_and_entry_price_below_main_values(self):
        """Nutzerauftrag 3. Dezember 2026: Wertentwicklung in % groß, Betrag klein darunter; unter dem Kurswert der Kurs,
        unter dem Kaufwert der Kaufkurs. Werte aus dem Kern, fehlende Werte „–“ statt 0."""
        self.items = (replace(self.items[0], price=ExactValue("1200.0714"), price_currency="EUR"), self.items[1])
        response, _ = self._get(f"/neu/bestand?date=2026-03-31&depot={self.depot_a.account_id}")
        html = unescape(response.get_data(as_text=True))
        (performance,) = self._cells(html, "Wertentwicklung")
        # 700,25 ÷ 3.500 = 20,007… % (Kernregel depot_return_totals), Betrag grau darunter.
        self.assertRegex(performance, r'^<span class="num tone-positive pill">\+20,01\xa0%</span>\s*'
                                      r'<span class="sub"[^>]*><span class="num tone-positive ">\+700,25 €</span></span>')
        (market,) = self._cells(html, "Kurswert")
        self.assertIn('Kurs <span class="num ">1.200,0714 €</span>', market)
        (purchase,) = self._cells(html, "Kaufwert")
        self.assertTrue(purchase.startswith('<span class="num ">3.500,00 €</span>'))
        self.assertIn('Kaufkurs <span class="num ">1.000,00 €</span>', purchase)

        # Depot B: kein Kaufwert, kein Kurs, kein Kurswert -> % und Kurs unbekannt, Betrag bleibt sichtbar.
        response, _ = self._get(f"/neu/bestand?date=2026-03-31&depot={self.depot_b.account_id}")
        html = unescape(response.get_data(as_text=True))
        (performance,) = self._cells(html, "Wertentwicklung")
        self.assertTrue(performance.startswith('<span class="num unknown" title="nicht belegt">–</span>'))
        self.assertIn("−40,00 €", performance)
        self.assertNotIn("%", performance)
        (market,) = self._cells(html, "Kurswert")
        self.assertIn('Kurs <span class="num unknown" title="nicht belegt">–</span>', market)
        (purchase,) = self._cells(html, "Kaufwert")
        self.assertTrue(purchase.startswith('<span class="num unknown" title="nicht belegt">–</span>'))
        self.assertIn('Kaufkurs <span class="num ">100,00 €</span>', purchase)
        self.assertNotIn("0,00 %", html)

    def test_report_without_gain_loss_shows_performance_from_bookings_with_label(self):
        """Wertentwicklung bleibt am Bewertungsstichtag, Kaufwert folgt der fortgeschriebenen Stückzahl."""
        plain = DepotHolding(self.depot_b.account_id, self.bond_fund.instrument_id, self.as_of, self.as_of,
                             RationalAmount.from_decimal("2"), RationalAmount.from_decimal("2.5"), "calculated", "r2",
                             market_value=ExactValue("200"), market_value_currency="EUR",
                             fifo_cost_basis=RationalAmount(190), fifo_cost_currency="EUR", fifo_cost_status="known")
        self.items = (self.items[0], replace(
            plain, calculated_purchase_value=RationalAmount(150), calculated_gain_loss=RationalAmount(50),
            calculated_return_ratio=RationalAmount(1, 3), calculated_value_currency="EUR"))
        response, _ = self._get(f"/neu/bestand?date=2026-03-31&depot={self.depot_b.account_id}")
        html = unescape(response.get_data(as_text=True))
        (performance,) = self._cells(html, "Wertentwicklung")
        self.assertIn('<span class="num tone-positive pill">+33,33\xa0%</span>', performance)
        self.assertIn("+50,00 €", performance)
        self.assertIn(">aus Buchungen</span>", performance)
        (purchase,) = self._cells(html, "Kaufwert")
        self.assertTrue(purchase.startswith('<span class="num ">190,00 €</span>'), purchase)
        self.assertIn("aus Buchungen (FIFO)", purchase)

        self.items = (self.items[0], plain)  # ohne Kernwert: unbekannt, Kaufwert bleibt der FIFO-Einstand
        response, _ = self._get(f"/neu/bestand?date=2026-03-31&depot={self.depot_b.account_id}")
        html = unescape(response.get_data(as_text=True))
        (performance,) = self._cells(html, "Wertentwicklung")
        self.assertTrue(performance.startswith('<span class="num unknown" title="nicht belegt">–</span>'))
        self.assertNotIn("aus Buchungen", performance)
        (purchase,) = self._cells(html, "Kaufwert")
        self.assertTrue(purchase.startswith('<span class="num ">190,00 €</span>'), purchase)
        self.assertIn("aus Buchungen (FIFO)</span>", purchase)

    def test_kaufwert_stays_unknown_when_only_the_older_report_has_a_cost(self):
        self.items = (replace(self.items[0], current_quantity=RationalAmount(4), fifo_cost_basis=None,
                              fifo_cost_currency=None, fifo_cost_status="unknown"),)
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        (purchase,) = self._cells(unescape(response.get_data(as_text=True)), "Kaufwert")
        self.assertTrue(purchase.startswith('<span class="num unknown" title="nicht belegt">–</span>'), purchase)
        self.assertNotIn("3.500,00", purchase)

    def test_position_without_report_is_valued_at_last_trade_price_with_label(self):
        """Nutzerauftrag 8. Dezember 2026: ohne Report Kurswert zum Kurs der letzten Abrechnung (Kernwerte), Kursdatum =
        Handelstag, Wertentwicklung gegen den FIFO-Einstand; Kaufwert bleibt der FIFO-Einstand des Bestands."""
        coin = DepotHolding(self.depot_b.account_id, self.bond_fund.instrument_id, self.as_of, None, None,
                            RationalAmount.from_decimal("0.002"), "bookings_only",
                            fifo_cost_basis=RationalAmount(150), fifo_cost_currency="EUR", fifo_cost_status="known",
                            calculated_purchase_value=RationalAmount(150), calculated_gain_loss=RationalAmount(-50),
                            calculated_return_ratio=RationalAmount(-1, 3), calculated_value_currency="EUR",
                            last_trade_price=RationalAmount(50000), last_trade_price_currency="EUR",
                            last_trade_price_date=date(2026, 3, 2), calculated_market_value=RationalAmount(100))
        self.items = (self.items[0], coin)
        response, _ = self._get(f"/neu/bestand?date=2026-03-31&depot={self.depot_b.account_id}")
        html = unescape(response.get_data(as_text=True))
        (market,) = self._cells(html, "Kurswert")
        self.assertTrue(market.startswith('<span class="num ">100,00\xa0€</span>'), market)
        self.assertIn('Kurs <span class="num ">50.000,00\xa0€</span>', market)
        self.assertIn(">letzte Abrechnung</span>", market)
        (day,) = self._cells(html, "Kursdatum")
        self.assertIn('title="Handelstag der letzten Abrechnung">02.03.2026<', day)
        (performance,) = self._cells(html, "Wertentwicklung")
        self.assertIn('<span class="num tone-negative pill">−33,33\xa0%</span>', performance)
        self.assertIn(">aus Buchungen</span>", performance)
        (purchase,) = self._cells(html, "Kaufwert")
        self.assertTrue(purchase.startswith('<span class="num ">150,00\xa0€</span>'), purchase)
        self.assertIn("aus Buchungen (FIFO)</span>", purchase)
        self.assertNotIn("Stand Report", purchase)

    def test_combined_row_shows_price_only_when_all_depots_report_the_same(self):
        second = DepotHolding(self.depot_b.account_id, self.instrument.instrument_id, self.as_of, self.as_of,
                              RationalAmount.from_decimal("1.5"), RationalAmount.from_decimal("1.5"), "reported", "r3",
                              market_value=ExactValue("1800.75"), market_value_currency="EUR",
                              purchase_value=ExactValue("1650"), purchase_value_currency="EUR",
                              gain_loss=ExactValue("150.75"), gain_loss_currency="EUR",
                              price=ExactValue("1200.5"), price_currency="EUR")
        first = replace(self.items[0], price=ExactValue("1200.5"), price_currency="EUR")
        self.items = (first, second)
        response, _ = self._get("/neu/bestand?date=2026-03-31")
        (market,) = self._cells(unescape(response.get_data(as_text=True)), "Kurswert")
        self.assertIn('Kurs <span class="num ">1.200,50 €</span>', market)
        self.items = (replace(first, price=ExactValue("1199")), second)
        response, _ = self._get("/neu/bestand?date=2026-03-31")
        (market,) = self._cells(unescape(response.get_data(as_text=True)), "Kurswert")
        self.assertIn('Kurs <span class="num unknown" title="nicht belegt">–</span>', market)

    def test_price_date_column_is_second_to_last_and_shows_only_known_report_date(self):
        """Nutzerauftrag 3. Dezember 2026: Spalte „Kursdatum“ vor der Wertentwicklung mit dem Datum des angezeigten
        Kurses laut Report (DepotHolding.price_date). Der Kern liefert keine Kurszeit, also keine Uhrzeit; ohne Kurs
        oder Kursdatum „–“, nichts geraten."""
        self.items = (replace(self.items[0], price=ExactValue("1200.0714"), price_currency="EUR",
                              price_date=date(2026, 3, 30)),
                      replace(self.items[1], price_date=date(2026, 3, 30)))  # Datum ohne Kurs: nicht anzeigen
        response, _ = self._get("/neu/bestand?date=2026-03-31")
        html = unescape(response.get_data(as_text=True))
        table = html[html.index('id="nb-holdings-table"'):html.index("</table>")]
        heads = re.findall(r'<th scope="col"[^>]*>([^<]+)</th>', table)
        self.assertEqual(heads[-5:], ["Kursdatum", "Wertentwicklung", "Vola", "IZF p. a.", "TTWROR"])
        cells = self._cells(html, "Kursdatum")
        self.assertCountEqual(cells, ['<span class="num" title="Kursdatum laut Report">30.03.2026</span>',
                                      '<span class="num unknown" title="nicht belegt">–</span>'])
        self.assertCountEqual(re.findall(r'data-label="Kursdatum" data-sort-value="([^"]*)"', table), ["2026-03-30", ""])
        self.assertNotRegex(table, r"30\.03\.2026 \d{1,2}:\d{2}")

    def _combined_price_cells(self, first, second):
        self.items = (first, second)
        response, _ = self._get("/neu/bestand?date=2026-03-31")
        html = unescape(response.get_data(as_text=True))
        (market,) = self._cells(html, "Kurswert")
        (day,) = self._cells(html, "Kursdatum")
        return market, day

    def test_combined_row_shows_price_with_the_newest_price_date(self):
        """Nutzerentscheidung 3. Dezember 2026: Zusammengefasste Zeile zeigt den Kurs mit dem neuesten Kursdatum; bei
        gleichem Datum und abweichenden Kursen den Kurs des Depots mit mehr Stücken. Quelle im Hinweis, nichts gerechnet."""
        second = DepotHolding(self.depot_b.account_id, self.instrument.instrument_id, self.as_of, self.as_of,
                              RationalAmount.from_decimal("1.5"), RationalAmount.from_decimal("1.5"), "reported", "r3",
                              price=ExactValue("1200.5"), price_currency="EUR", price_date=date(2026, 3, 31))
        first = replace(self.items[0], price=ExactValue("1199"), price_currency="EUR", price_date=date(2026, 3, 30))
        market, day = self._combined_price_cells(first, second)
        self.assertIn('Kurs <span class="num ">1.200,50 €</span>', market)
        self.assertIn(">31.03.2026<", day)
        self.assertIn(f"Kursdatum laut Report, Kurs aus {self.depot_b.name}", day)
        # Gleiches Datum, abweichende Kurse: Depot mit mehr Stücken (erstes Depot 3,5 gegenüber 1,5).
        market, day = self._combined_price_cells(replace(first, price_date=date(2026, 3, 31)), second)
        self.assertIn('Kurs <span class="num ">1.199,00 €</span>', market)
        self.assertIn(f"Kurs aus {self.depot_a.name}", day)
        # Gleicher Kurs und gleiches Datum: kein Depothinweis nötig.
        market, day = self._combined_price_cells(replace(first, price=ExactValue("1200.5"), price_date=date(2026, 3, 31)), second)
        self.assertIn('Kurs <span class="num ">1.200,50 €</span>', market)
        self.assertIn('title="Kursdatum laut Report">31.03.2026<', day)
        # Nur ein Depot nennt einen Kurs: dessen Kurs, mit Quelldepot.
        market, day = self._combined_price_cells(replace(first, price=None, price_currency=None, price_date=None), second)
        self.assertIn('Kurs <span class="num ">1.200,50 €</span>', market)
        self.assertIn(f"Kurs aus {self.depot_b.name}", day)
        # Gleiches Datum, abweichende Kurse und gleiche Stückzahl: keine Wahl möglich, nichts geraten.
        market, day = self._combined_price_cells(
            replace(first, price_date=date(2026, 3, 31), current_quantity=RationalAmount.from_decimal("1.5")), second)
        self.assertIn('Kurs <span class="num unknown" title="nicht belegt">–</span>', market)
        self.assertIn('title="nicht belegt">–', day)

    def test_depot_selector_marks_deactivated_depot_and_filters_core_call(self):
        response, core = self._get(f"/neu/bestand?date=2026-03-31&depot={self.depot_a.account_id}")
        html = unescape(response.get_data(as_text=True))
        self.assertEqual(core.call_args.args[1], (self.depot_a.account_id,))
        self.assertIn('<option value="">Alle Depots</option>', html)
        self.assertIn("Altdepot (deaktiviert)", html)
        self.assertIn(f'<option value="{self.depot_a.account_id}" selected>Depot A</option>', html)
        table = html[html.index('id="nb-holdings-table"'):html.index("</table>")]
        self.assertNotIn("Depot B", table)
        self.assertIn("1 Position<", html)
        for key in ("day", "week", "month", "year"):
            self.assertIn(f'name="step" value="{key}"', html)

    def test_same_security_in_two_depots_is_one_row_for_all_depots_and_separate_per_depot(self):
        """Nutzerwunsch 2. Dezember 2026: „Alle Depots“ fasst ein Wertpapier zusammen; Depotauswahl zeigt nur dessen Teil."""
        self.items = self.items + (
            DepotHolding(self.depot_b.account_id, self.instrument.instrument_id, self.as_of, self.as_of,
                         RationalAmount.from_decimal("1.5"), RationalAmount.from_decimal("1.5"), "reported", "r3",
                         market_value=ExactValue("1800.75"), market_value_currency="EUR",
                         purchase_value=ExactValue("1650"), purchase_value_currency="EUR",
                         gain_loss=ExactValue("150.75"), gain_loss_currency="EUR",
                         entry_price=RationalAmount.from_decimal("1100"), entry_price_currency="EUR",
                         entry_price_source="reported", security_wkn="847451",
                         fifo_cost_basis=RationalAmount(1670), fifo_cost_currency="EUR", fifo_cost_status="known"),)
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        html = unescape(response.get_data(as_text=True))
        table = html[html.index('id="nb-holdings-table"'):html.index("</table>")]
        self.assertEqual(table.count('data-sort-value="Indexfonds"'), 1)
        self.assertIn('<span class="tags"><span class="chip">Depot A</span><span class="chip">Depot B</span></span>', table)
        # 5 Stück, davon 3,5 aus Depot A. Der FIFO-Einstand beider Depots beträgt zusammen 5.170 EUR.
        for text in ('data-label="Stücke" data-sort-value="5"', 'data-sort-value="6001">',
                     'data-label="Kaufwert" data-sort-value="5170">',
                     'data-label="Wertentwicklung" data-sort-value="16.52"'):  # 851 ÷ 5150 = 16,524… %
            self.assertIn(text, table)
        self.assertIn("Kaufkurs <span class=\"num \">1.030,00 €</span>", table)
        self.assertIn("6.001,00\xa0€", table)
        indexfonds = table[table.index('data-sort-value="Indexfonds"'):]
        indexfonds = indexfonds[:indexfonds.index("</tr>")]
        self.assertIn('<span class="sub">Beleg</span>', indexfonds)
        self.assertIn("2 Positionen", html)
        self.assertIn("2 Depots", html)

        response, _core = self._get(f"/neu/bestand?date=2026-03-31&depot={self.depot_b.account_id}")
        table = unescape(response.get_data(as_text=True))
        table = table[table.index('id="nb-holdings-table"'):table.index("</table>")]
        self.assertIn('data-label="Stücke" data-sort-value="1.5"', table)
        self.assertIn("Kaufkurs <span class=\"num \">1.100,00 €</span>", table)
        self.assertNotIn('data-sort-value="5"', table)

    def test_csv_export_lists_selected_securities_with_exact_core_values(self):
        """Nutzerwunsch 7. Dezember 2026: Symbol neben der Legende exportiert die angezeigten Wertpapiere als CSV."""
        self.items = (replace(self.items[0], price=ExactValue("1200.0714"), price_currency="EUR",
                              price_date=self.as_of),) + self.items[1:]
        response, _core = self._get(f"/neu/bestand?date=2026-03-31&step=week&depot={self.depot_a.account_id}")
        html = unescape(response.get_data(as_text=True))
        link = f"/neu/bestand/export.csv?date=2026-03-31&step=week&depot={self.depot_a.account_id}"
        self.assertIn(f'<a class="icon-btn" id="nb-export" href="{link}" download', html)
        self.assertLess(html.index('id="nb-export"'), html.index('<details class="legend">'))

        response, core = self._get(link)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(core.call_args.args[1], (self.depot_a.account_id,))
        self.assertTrue(response.mimetype == "text/csv")
        self.assertIn(f"filename=depotbestand_2026-03-31_{self.depot_a.account_id}.csv",
                      response.headers["Content-Disposition"])
        body = response.get_data().decode("utf-8")
        self.assertTrue(body.startswith("﻿"))
        self.assertEqual(body[1:].split("\r\n"), [
            "ISIN;WKN;Name;Stückzahl;Kaufwert;Währung Kaufwert;Kurs;Währung Kurs;Stück ohne Kaufpreis",
            "DE0008474511;847451;Indexfonds;3.5;3500;EUR;1200.0714;EUR;",
            "",
        ])

        # Alle Depots: jede angezeigte Zeile. Nutzerentscheidung 7. Dezember 2026: fehlende Zahlen (Kaufwert, Kurs,
        # unbekannte Stückzahl) stehen im Export als „0.0“, die Währung bleibt dann leer.
        response, core = self._get("/neu/bestand/export.csv?date=2026-03-31")
        self.assertEqual(core.call_args.args[1], ())
        lines = response.get_data().decode("utf-8")[1:].split("\r\n")
        self.assertEqual(len(lines), 4)
        self.assertIn("LU0000000001;;Rentenfonds;2;0.0;;0.0;;", lines)
        self.items = (self.items[0], replace(self.items[1], current_quantity=None, report_quantity=None, status="unknown"))
        response, _core = self._get("/neu/bestand/export.csv?date=2026-03-31")
        self.assertIn("LU0000000001;;Rentenfonds;0.0;0.0;;0.0;;", response.get_data().decode("utf-8").split("\r\n"))
        self.assertIn("DE0008474511;847451;Indexfonds;3.5;3500;EUR;1200.0714;EUR;", lines)

        response, _core = self._get("/neu/bestand/export.csv?date=2026-03-31&depot=unbekannt")
        self.assertEqual(response.status_code, 400)

    def test_unknown_depot_shows_error_and_all_depots(self):
        response, core = self._get("/neu/bestand?date=2026-03-31&depot=unbekannt")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Das ausgewählte Depot ist nicht verfügbar.", unescape(response.get_data(as_text=True)))
        self.assertEqual(core.call_args.args[1], ())

    def test_step_without_javascript_redirects_to_canonical_url(self):
        response, _ = self._get(f"/neu/bestand?date=2026-03-31&step=week&depot={self.depot_a.account_id}&move=previous")
        self.assertEqual(response.status_code, 302)
        location = response.headers["Location"]
        self.assertTrue(location.startswith("/neu/bestand?"))
        self.assertIn("date=2026-03-24", location)
        self.assertIn("step=week", location)
        self.assertIn(self.depot_a.account_id, location)

    def test_htmx_step_returns_only_content_for_target_date(self):
        response, core = self._get("/neu/bestand?date=2026-03-31&step=year&move=next", HTMX)
        self.assertEqual(response.status_code, 200)
        html = unescape(response.get_data(as_text=True))
        self.assertNotIn("<html", html)
        self.assertIn('id="holdings-view"', html)
        self.assertIn("am 31. März 2027", html)
        self.assertEqual(core.call_args.args[0], date(2027, 3, 31))
        self.assertEqual(response.headers["HX-Push-Url"], "/neu/bestand?date=2027-03-31&step=year")
        self.assertIn("HX-Request", response.headers["Vary"])

    def test_today_button_and_invalid_step_fall_back(self):
        response, core = self._get("/neu/bestand?date=2020-01-01&step=decade&move=today", HTMX)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(core.call_args.args[0], date.today())
        self.assertIn("step=month", response.headers["HX-Push-Url"])

    def test_documented_entry_price_is_not_shown(self):
        self.items = (replace(self.items[0], document_entry_price=RationalAmount(2999, 3),
                              document_entry_price_currency="EUR", entry_price_difference=RationalAmount(1, 3)),
                      self.items[1])
        response, _ = self._get("/neu/bestand?date=2026-03-31")
        html = unescape(response.get_data(as_text=True))
        for text in ("999,6667", "Differenz", "nicht vergleichbar"):
            self.assertNotIn(text, html)

    def test_empty_depot_shows_empty_state(self):
        self.items = ()
        response, _ = self._get(f"/neu/bestand?date=2026-03-31&depot={self.depot_old.account_id}")
        html = unescape(response.get_data(as_text=True))
        self.assertIn('id="nb-empty"', html)
        self.assertIn("Für Altdepot ist am 31. März 2026 kein Bestand bekannt.", html)
        self.assertIn("deaktiviert", html[html.index('class="eyebrow"'):])

    def test_page_shows_branch_commit_and_profile_and_link_to_classic_view(self):
        response, _ = self._get("/neu/bestand?date=2026-03-31&step=week")
        html = unescape(response.get_data(as_text=True))
        self.assertIn('title="Datenbankprofil test-web">test-web<', html)
        self.assertIn('href="/depot-bestand?date=2026-03-31&step=week"', html)
        classic, _ = self._get("/depot-bestand?date=2026-03-31&step=week")
        self.assertIn('href="/neu/bestand?date=2026-03-31&step=week"', unescape(classic.get_data(as_text=True)))


class NeuAppShellTests(NeuBestandPageTests):
    """Anwendungsrahmen und Detailbereich (Nutzerauftrag 4. Dezember 2026). Erbt die Testdaten; die geerbten Tests
    laufen hier nicht ein zweites Mal."""

    def run(self, result=None):  # nur die eigenen Tests dieser Klasse
        if not self._testMethodName.startswith("test_shell_"):
            return result
        return super().run(result)

    def _bookings(self, search):
        if search.instrument_ids:  # ohne Wertpapier: Buchungszähler der Navigation
            self.searches.append(search)
        return TransactionPage(self.bookings, None, 7)

    def _get(self, url, headers=None):
        self.searches = getattr(self, "searches", [])
        self.bookings = getattr(self, "bookings", ())
        with patch.object(ImportWorkflow, "search_transactions", side_effect=self._bookings):
            return super()._get(url, headers)

    def test_shell_sidebar_lists_only_new_pages_and_switches_to_matching_classic_page(self):
        response, _ = self._get("/neu/bestand?date=2026-03-31")
        html = unescape(response.get_data(as_text=True))
        rail = html[html.index('<nav class="rail"'):html.index("</nav>")]
        self.assertRegex(rail, r'<a class="nav-item" href="/neu/bestand" aria-current="page" title="Depotbestand">')
        # Getrennte Oberflächen (14. Dezember 2026): keine Seiten der bisherigen Oberfläche mehr in der Leiste.
        for label in ("Übersicht", "Buchungen", "Importe", "Wertpapiere", "Doku", "Bestände"):
            self.assertNotIn(f">{label}<", rail)
        self.assertIn('href="/neu/steuern"', rail)  # V10-427: eigene Seite der neuen Oberfläche
        self.assertNotIn("data-classic", rail)
        switch = re.search(r'<a class="nav-item ui-switch" id="ui-switch" href="([^"]+)" target="_blank" rel="noopener"', rail)
        self.assertTrue(switch.group(1).startswith("/depot-bestand?date=2026-03-31"), switch.group(1))  # passende Gegenseite „Bestände“
        self.assertIn('<script src="/static/js/neu.js" defer></script>', html)
        self.assertNotRegex(html, r"<script(?! (nonce|src))")  # Inline-Skript nur mit Nonce
        self.assertIn('id="data-revision" title="Datenrevision">Rev. 4<', html)

    def test_shell_german_date_input_is_accepted(self):
        for text in ("31.03.2026", "31.3.26"):
            response, core = self._get(f"/neu/bestand?date={text}")
            self.assertEqual(core.call_args.args[0], date(2026, 3, 31), text)
            self.assertIn('name="date" value="31.03.2026"', unescape(response.get_data(as_text=True)))
        response, core = self._get("/neu/bestand?date=31.02.2026")
        self.assertEqual(core.call_args.args[0], date.today())
        self.assertIn("Ungültiges Datum", unescape(response.get_data(as_text=True)))

    def test_shell_detail_pane_shows_core_values_report_origin_and_quantity_bookings(self):
        instrument_id = self.items[1].instrument_id  # Rentenfonds: Report 28.02., danach berechnet
        self.bookings = (
            TransactionSummary("e1", date(2026, 3, 10), "BUY", "Kauf", (self.depot_b.account_id,), (instrument_id,),
                               quantity=ExactValue("0.5"), quantity_instrument_id=instrument_id),
            TransactionSummary("e2", date(2026, 3, 12), "DIVIDEND", "Ertrag", (self.depot_b.account_id,), (instrument_id,)),
        )
        response, _ = self._get(f"/neu/bestand/position?instrument={instrument_id}&date=2026-03-31&step=week", PANE)
        self.assertEqual(response.status_code, 200)
        html = unescape(response.get_data(as_text=True))
        self.assertTrue(html.lstrip().startswith("<aside id=\"detail-pane\" class=\"pane is-open\""))
        self.assertNotIn("<html", html)
        self.assertEqual(response.headers["HX-Push-Url"], f"/neu/bestand?date=2026-03-31&step=week&pos={instrument_id}")
        self.assertIn("<h2>Rentenfonds</h2>", html)
        self.assertIn("Bestand am 31.03.2026", html)
        self.assertIn('<dd class="note">berechnet</dd>', html)
        self.assertIn("Finanzreport 28.02.2026", html)
        self.assertIn("Kaufkurs aus Kaufwert und Stücken berechnet", html)
        # Kaufwert und Kurswert fehlen im Kern: unbekannt, nicht 0.
        self.assertNotIn("0,00\xa0€", html.replace("−40,00\xa0€", "").replace("100,00\xa0€", ""))
        # Nur Stückbuchungen nach dem Reportstichtag bis zum Stichtag, exakt und mit Vorzeichen.
        (search,) = self.searches
        self.assertEqual((search.account_ids, search.instrument_ids), ((self.depot_b.account_id,), (instrument_id,)))
        self.assertEqual((search.date_from, search.date_to), (date(2026, 3, 1), date(2026, 3, 31)))
        moves = html[html.index('id="pane-moves"'):html.index('id="pane-chart"')]
        self.assertIn("10.03.2026", moves)
        self.assertIn("+0,5 Stk", moves)
        self.assertNotIn("12.03.2026", moves)
        self.assertIn('href="/transactions/e1"', moves)
        self.assertIn("Weniger als zwei Kurse in Reports belegt.", html)
        # Belegvergleich bleibt auch im Detailbereich ausgeblendet (Nutzerentscheidung 3. Dezember 2026).
        self.assertNotIn("Kaufkurs aus Belegen", html)

    def test_shell_detail_pane_without_movements_on_report_day_and_per_depot_split(self):
        second = DepotHolding(self.depot_b.account_id, self.instrument.instrument_id, self.as_of, self.as_of,
                              RationalAmount.from_decimal("1.5"), RationalAmount.from_decimal("1.5"), "reported", "r3",
                              market_value=ExactValue("1800.75"), market_value_currency="EUR")
        self.items = (self.items[0], second)
        response, _ = self._get(f"/neu/bestand/position?instrument={self.instrument.instrument_id}&date=2026-03-31", PANE)
        html = unescape(response.get_data(as_text=True))
        self.assertEqual(self.searches, [])  # Stichtag = Reportstichtag: keine späteren Stückbuchungen
        self.assertIn("Keine Stückbuchungen zwischen Report und Stichtag.", html)
        depots = html[html.index('id="pane-depots"'):html.index('id="pane-moves"')]
        self.assertIn("Depot A</th><td class=\"r\"><span class=\"num\">3,5</span> Stk", depots)
        self.assertIn("Depot B</th><td class=\"r\"><span class=\"num\">1,5</span> Stk", depots)
        self.assertIn("1.800,75\xa0€", depots)
        self.assertIn('<span class="num">5</span>', html)  # zusammengefasst aus dem Kern

    def test_shell_detail_link_without_htmx_and_unknown_position(self):
        instrument_id = self.instrument.instrument_id
        response, _ = self._get(f"/neu/bestand/position?instrument={instrument_id}&date=2026-03-31")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], f"/neu/bestand?date=2026-03-31&step=month&pos={instrument_id}")
        response, _ = self._get("/neu/bestand/position?instrument=unbekannt&date=2026-03-31", PANE)
        html = unescape(response.get_data(as_text=True))
        self.assertIn("Diese Position ist am Stichtag nicht im Bestand.", html)
        self.assertEqual(response.headers["HX-Push-Url"], "/neu/bestand?date=2026-03-31&step=month")

    def test_shell_page_with_pos_opens_pane_and_keeps_it_when_paging(self):
        instrument_id = self.instrument.instrument_id
        response, _ = self._get(f"/neu/bestand?date=2026-03-31&pos={instrument_id}")
        html = unescape(response.get_data(as_text=True))
        self.assertIn('<aside id="detail-pane" class="pane is-open"', html)
        self.assertIn(f'<input type="hidden" name="pos" value="{instrument_id}">', html)
        self.assertIn('<div class="work has-pane">', html)
        self.assertRegex(html, rf'<tr class="row" data-group="1" data-id="{instrument_id}" tabindex="-1" aria-selected="true"')
        self.assertIn('href="/neu/bestand?date=2026-03-31&step=month" data-pane-close', html)
        # Blättern ohne JavaScript behält die Position; mit htmx steht sie in der Adresszeile.
        response, _ = self._get(f"/neu/bestand?date=2026-03-31&move=next&pos={instrument_id}")
        self.assertEqual(response.headers["Location"], f"/neu/bestand?date=2026-04-30&step=month&pos={instrument_id}")
        response, _ = self._get(f"/neu/bestand?date=2026-03-31&move=next&pos={instrument_id}", HTMX)
        self.assertEqual(response.headers["HX-Push-Url"], f"/neu/bestand?date=2026-04-30&step=month&pos={instrument_id}")
        # Position nicht im Bestand: Bereich bleibt zu, Adresse ohne pos.
        response, _ = self._get("/neu/bestand?date=2026-03-31&move=next&pos=unbekannt", HTMX)
        self.assertEqual(response.headers["HX-Push-Url"], "/neu/bestand?date=2026-04-30&step=month")
        self.assertIn('<aside id="detail-pane" class="pane"', unescape(response.get_data(as_text=True)))


if __name__ == "__main__":
    unittest.main()
