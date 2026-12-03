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
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.neu import de_number, sort_value
from portman_v10.web.server import create_app


BASE_URL = "http://127.0.0.1:8765"
HTMX = {"HX-Request": "true", "HX-Target": "holdings-view"}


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
                         entry_price_source="reported", security_wkn="847451"),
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

    def test_all_depots_show_positions_and_core_totals_in_german_notation(self):
        response, core = self._get("/neu/bestand?date=2026-03-31")
        self.assertEqual(response.status_code, 200)
        html = unescape(response.get_data(as_text=True))
        self.assertIn("css/neu.css", html)
        self.assertIn("Depotbestand <span class=\"hero-date\">am 31. März 2026</span>", html)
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
        self.assertRegex(table, r'<a class="security-name" href="/instruments/[^"]+\?date=2026-03-31">Indexfonds</a>')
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
        totals = html[html.index('class="hero card"'):html.index("</section>")]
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
        self.assertIn('id="nb-holdings-table" data-sortable', html)
        self.assertIn("const enhanceTables", html)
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
                         purchase_value=ExactValue("1234.5"), purchase_value_currency="EUR"),)
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        table = unescape(response.get_data(as_text=True))
        table = table[table.index('id="nb-holdings-table"'):table.index("</table>")]
        self.assertIn('<th scope="col" class="r">Kaufwert</th>', table)
        rows = re.findall(r'<tr data-group="(\d)"( class="group-start")?>.*?data-sort-value="([^"]*)"', table, re.S)
        self.assertEqual([(group, start, name) for group, start, name in rows],
                         [("0", "", "Zeta AG"), ("1", ' class="group-start"', "Indexfonds"), ("1", "", "Rentenfonds")])
        self.assertIn('data-label="Kaufwert" data-sort-value="1234.5"><span class="num ">1.234,50 €</span>', table)
        self.assertIn('data-label="Kaufwert" data-sort-value="3500">', table)

    def test_gain_loss_tile_shows_percentage_from_core_and_nothing_when_unknown(self):
        """Nutzerwunsch 2. Dezember 2026: neben der Wertentwicklung deren Prozentwert aus DepotHoldings.returns."""
        self.returns = (DepotReturnTotal("EUR", RationalAmount.from_decimal("660.25") / RationalAmount.from_decimal("2300"), 2, 0),)
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        kpis = unescape(response.get_data(as_text=True))
        kpis = kpis[kpis.index('id="nb-totals"'):kpis.index("</dl>")]
        self.assertIn('<span class="num tone-positive pill">+28,71 %</span>', kpis)  # 660,25 ÷ 2.300 = 28,706… %
        self.returns = (DepotReturnTotal("EUR", None, 2, 1),)
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        kpis = unescape(response.get_data(as_text=True))
        self.assertNotIn("%</span>", kpis[kpis.index('id="nb-totals"'):kpis.index("</dl>")])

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
        self.assertEqual(heads[-2:], ["Kursdatum", "Wertentwicklung"])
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
                         entry_price_source="reported", security_wkn="847451"),)
        response, _core = self._get("/neu/bestand?date=2026-03-31")
        html = unescape(response.get_data(as_text=True))
        table = html[html.index('id="nb-holdings-table"'):html.index("</table>")]
        self.assertEqual(table.count('data-sort-value="Indexfonds"'), 1)
        self.assertIn('<span class="tags"><span class="chip">Depot A</span><span class="chip">Depot B</span></span>', table)
        # 3,5 + 1,5 Stück; Werte summiert; Kaufkurs (1000 × 3,5 + 1100 × 1,5) ÷ 5 = 1030, beide belegt.
        for text in ('data-label="Stücke" data-sort-value="5"', 'data-sort-value="6001">', 'data-sort-value="5150">',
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
        self.assertIn("Datenbankprofil test-web", html)
        self.assertIn('href="/depot-bestand?date=2026-03-31&step=week"', html)
        classic, _ = self._get("/depot-bestand?date=2026-03-31&step=week")
        self.assertIn('href="/neu/bestand?date=2026-03-31&step=week"', unescape(classic.get_data(as_text=True)))


if __name__ == "__main__":
    unittest.main()
