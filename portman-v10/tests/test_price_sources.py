"""V10-459: Hinweis, wenn eine Kursquelle seit Tagen nichts mehr liefert. Kein Netzwerk."""
from contextlib import nullcontext
from datetime import date, timedelta
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.price_sources import missed_weekdays, silent_source_hints, unreachable_hints
from portman_v10.application.server_sync import is_local
from portman_v10.infrastructure import price_sources
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
SERVER = "http://kursserver.test:8765"


def answer(**providers):
    return lambda url, timeout: nullcontext(BytesIO(json.dumps({"providers": providers}).encode()))


def down(url, timeout):
    raise OSError("aus")


class RuleTests(unittest.TestCase):
    def test_holidays_and_weekends_stay_quiet(self):
        for last, today in ((date(2026, 4, 2), date(2026, 4, 7)), (date(2026, 12, 23), date(2026, 12, 28)), (date(2026, 12, 25), date(2026, 12, 28))):
            self.assertEqual(silent_source_hints({"yahoo": last}, today), (), last)
        self.assertEqual(missed_weekdays(date(2026, 12, 4), date(2026, 12, 7)), 0)
        self.assertEqual(missed_weekdays(date(2026, 12, 8), date(2026, 12, 7)), 0)

    def test_main_source_is_urgent_others_are_grouped(self):
        today = date(2026, 12, 18)
        self.assertEqual(silent_source_hints({"yahoo": date(2026, 12, 14)}, today), (), "drei Werktage fehlen")
        found = silent_source_hints({"yahoo": date(2026, 12, 11), "ecb": today, "leeway": date(2026, 12, 1), "tiingo": date(2026, 12, 8)}, today)
        self.assertEqual([(hint.subject, hint.urgent, hint.day, hint.days) for hint in found],
                         [("yahoo", True, date(2026, 12, 11), 7), ("weitere", False, date(2026, 12, 1), 17)])
        self.assertEqual(found[1].note, "Leeway (01.12.), Tiingo (08.12.)")

    def test_short_outage_gives_no_hint(self):
        today = date(2026, 12, 18)
        self.assertEqual(unreachable_hints(today - timedelta(days=1), today), ())
        self.assertEqual(unreachable_hints(today - timedelta(days=2), today)[0].days, 2)


class SourceTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder, self.today = Path(temporary.name), date(2026, 12, 18)
        environment = patch.dict(os.environ, {"PORTMAN_V10_DATASERVER_URL": SERVER + "/api/v1/"})
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(price_sources._CACHE.clear)
        price_sources._CACHE.clear()

    def _hints(self, opener, today=None):
        price_sources._CACHE.clear()
        with patch.object(price_sources.fetch_status, "__defaults__", (opener, 3.0)):
            return price_sources.source_hints(self.folder, today or self.today)

    def test_latest_quote_day_counts_not_the_file_time(self):
        entry = {"latest_date": "2026-12-01", "updated_at": "2026-12-18T10:00:00+00:00"}
        self.assertEqual([hint.day for hint in self._hints(answer(yahoo=entry))], [date(2026, 12, 1)])
        self.assertEqual(self._hints(answer(yahoo={**entry, "latest_date": None}, marketstack={"latest_date": None, "updated_at": None}, sec={"updated_at": "2020-01-01"})), (),
                         "älterer Kursserver, nie gefüllte Quelle, Firmendaten")

    def test_outage_is_counted_from_the_last_contact(self):
        self._hints(answer(yahoo={"latest_date": "2026-12-18"}))
        with self.assertRaises(OSError):
            self._hints(down, self.today + timedelta(days=1))
        hint, = self._hints(down, self.today + timedelta(days=3))
        self.assertEqual((hint.subject, hint.urgent, hint.day, hint.days), ("server", True, self.today, 3))
        self.assertEqual(self._hints(answer(yahoo={"latest_date": "2026-12-21"}), self.today + timedelta(days=3)), ())

    def test_never_reached_server_is_reported_after_two_days(self):
        with self.assertRaises(OSError):
            self._hints(down)
        self.assertEqual(self._hints(down, self.today + timedelta(days=2))[0].subject, "server")
        self.assertTrue(is_local(price_sources.CONTACT_NAME))

    def test_unusable_answer_counts_as_outage_and_answer_is_cached(self):
        with self.assertRaises(OSError):
            self._hints(lambda url, timeout: nullcontext(BytesIO(b"<html>")))
        calls = []

        def counted(url, timeout):
            calls.append(url)
            return answer()(url, timeout)
        price_sources._CACHE.clear()
        for _ in range(2):
            self.assertEqual(price_sources.fetch_status(price_sources._url(), counted), ({}, 0))
        self.assertEqual(calls, [SERVER + "/api/v1/status"])

    def test_without_configured_server_nothing_is_fetched(self):
        with patch.dict(os.environ, {"PORTMAN_V10_DATASERVER_URL": ""}):
            self.assertEqual(self._hints(lambda *a, **k: self.fail("Abruf")), ())
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_page_shows_the_hints_and_leads_to_the_course_server(self):
        store = SQLiteStore(self.folder / "v10.sqlite")
        store.migrate()
        workflow = ImportWorkflow(store, self.folder)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        old = (date.today() - timedelta(days=20)).isoformat()
        with patch.object(price_sources.fetch_status, "__defaults__", (answer(yahoo={"latest_date": old}, leeway={"latest_date": old}), 3.0)):
            html = client.get("/neu/analyse?tab=ueberblick", base_url=BASE_URL).get_data(as_text=True)
            count = client.get("/neu/ueberblick/anzahl", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Yahoo Finance: seit 20 Tagen keine neuen Kurse", html)
        self.assertIn("Weitere Kursquellen liefern nichts Neues", html)
        self.assertIn(f'<a class="btn" href="{SERVER}/">Kursserver</a>', html)
        self.assertIn("2 Hinweise, davon 1 dringend", count)


if __name__ == "__main__":
    unittest.main()
