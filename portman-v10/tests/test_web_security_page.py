"""V10-399 bis V10-402: Wertpapierseite, Kursbild, Kursmarken und Analyse-Reiter „Wertpapiere“."""
from datetime import date, timedelta
from decimal import Decimal
from html import unescape
import re
from unittest.mock import patch

from portman_v10.application.price_history import price_history
from portman_v10.application.price_marks import PriceMarks
from portman_v10.web.security_page import price_chart
from portman_v10.web.server import create_app
import test_instrument_returns
from test_web_neu_analyse import BASE_URL


class SecurityPageTests(test_instrument_returns.StoredReturnsTests):
    def setUp(self):
        super().setUp()
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def get(self, path, status=200, **headers):
        response = self.client.get(path, base_url=BASE_URL, headers=headers)
        self.assertEqual(response.status_code, status, path)
        return unescape(response.get_data(as_text=True)).replace("\u00a0", " ")

    def test_page_shows_figures_charts_and_loads_the_price_picture_later(self):
        html = self.get(f"/neu/wertpapier/{self.fund}?date=2026-03-31")
        for text in ("Fonds A", "TTWROR", "−1,00 %", "IZF pro Jahr", "Rendite pro Jahr", "Dividenden pro Jahr", "Kursmarken", "Letzte Buchungen"):
            self.assertIn(text, html)
        self.assertIn(f"/neu/wertpapier/{self.fund}/kurs", html)
        self.assertIn(f'href="/instruments/{self.fund}"', html, "Stammdaten bleiben erreichbar")
        self.get("/neu/wertpapier/unbekannt", 404)

    def test_price_partial_names_averages_and_outages(self):
        closes = [(date.today() - timedelta(days=index), Decimal(100 + index % 7)) for index in range(260)]
        path = f"/neu/wertpapier/{self.fund}/kurs?zeit=1&date=2026-03-31"
        with patch.object(self.workflow, "get_price_history", return_value=price_history(closes)):
            html = self.get(path, **{"HX-Request": "true"})
        self.assertIn("Ø 200 Tage", html)
        self.assertIn("sec-average-200", html)
        with patch.object(self.workflow, "get_price_history", return_value=price_history((), "Datenserver nicht erreichbar")):
            self.assertIn("Datenserver nicht erreichbar", self.get(path, **{"HX-Request": "true"}))
        self.assertEqual(self.client.get(path, base_url=BASE_URL).status_code, 302, "ohne htmx auf die ganze Seite")

    def test_marks_are_saved_checked_and_shown(self):
        page = self.get(f"/neu/wertpapier/{self.fund}")
        token = re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)

        def save(**fields):
            response = self.client.post(f"/neu/wertpapier/{self.fund}/kursmarken", base_url=BASE_URL, headers={"Origin": BASE_URL},
                                        data={"_csrf_token": token, **fields})
            self.assertEqual(response.status_code, 303)
            return response.headers["Location"]
        self.assertIn("manual_ok", save(lower="80", upper="1.250,50", note="prüfen"))
        self.assertEqual(self.workflow.get_price_marks(), {self.fund: PriceMarks(Decimal("80"), Decimal("1250.50"), "prüfen")})
        for fields in ({"lower": "90", "upper": "80"}, {"lower": "abc"}, {"note": "ohne Marke"}):
            self.assertIn("manual_error", save(**fields))
        self.assertEqual(self.workflow.get_price_marks()[self.fund].lower, Decimal("80"), "Fehler ändern nichts")
        self.assertIn("1.250,5", self.get(f"/neu/wertpapier/{self.fund}"))
        save(lower="", upper="")
        self.assertEqual(self.workflow.get_price_marks(), {})

    def test_analysis_tab_lists_securities_with_link(self):
        html = self.get("/neu/analyse?tab=wertpapiere&date=2026-03-31")
        self.assertIn("Rendite je Wertpapier", html)
        self.assertIn(f'href="/neu/wertpapier/{self.fund}?', html)
        self.assertIn("−10,00 €", html)
        self.assertIn("Keine passenden Wertpapiere", self.get("/neu/analyse?tab=wertpapiere&date=2026-03-31&q=gibtesnicht"))

    def test_chart_keeps_the_last_price_and_leaves_far_marks_out(self):
        history = price_history([(date(2020, 1, 1) + timedelta(days=index), Decimal(100 + index % 5)) for index in range(1500)])
        chart = price_chart(history.points, [("lower", "Marke unten", Decimal(99)), ("upper", "Marke oben", Decimal(5000))], [])
        self.assertLessEqual(len(chart["hits"]), 420)
        self.assertIn(f"{history.points[-1].day:%d.%m.%Y}", chart["hits"][-1]["tip"])
        self.assertEqual([level["kind"] for level in chart["levels"]], ["lower"])
        self.assertIsNone(price_chart(history.points[:1], [], []))
