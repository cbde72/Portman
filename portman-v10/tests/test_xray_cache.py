"""Zwischenspeicher der Datenserver-Durchschau (Leistung „Weitere Gewichtungen“)."""
import json
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure import xray


def _inputs():
    group = SimpleNamespace(key="i1", amount=RationalAmount(1000), ratio=RationalAmount(1))
    weighting = SimpleNamespace(dimensions=(SimpleNamespace(groups=(group,)),), currency="EUR")
    holdings = SimpleNamespace(combined=(SimpleNamespace(instrument_id="i1", current_quantity=RationalAmount(10)),))
    masters = {"i1": SimpleNamespace(isin="IE000TEST001", name="Test-ETF", asset_type="ETF", identifiers=())}
    return weighting, holdings, masters


class FakeServer:
    """Datenserver mit 3 Positionen in Seiten zu 2 Zeilen; zählt die Abrufe je Pfad."""

    def __init__(self):
        self.calls = []
        self.bodies = []
        self.modern = False
        self.catalog_as_of = "2026-12-01"
        self.rows = [{"isin": f"US000000000{index}", "name": f"Firma {index}", "total_weight_pct": 10.0,
                      "sector": "Information Technology", "funds": []} for index in range(3)]

    def __call__(self, request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else request
        parsed = urlparse(url)
        path = parsed.path.removeprefix("/api/v1")
        self.calls.append(path)
        if path == "/holdings":
            body = {"data": [{"isin": "IE000TEST001", "latest": {"as_of": self.catalog_as_of, "format": "json"}}]}
            if self.modern:
                body["depot_in_request"] = True
        elif path == "/depotstand":
            body = {"ok": True}
        elif path == "/holdings/combined":
            if self.modern:
                sent = json.loads(request.data)
                self.bodies.append(sent)
                offset = int(sent["offset"])
            else:
                offset = int(parse_qs(parsed.query).get("offset", ["0"])[0])
            body = {"rows": [dict(row) for row in self.rows[offset:offset + 2]], "total": len(self.rows)}
        else:
            raise AssertionError(f"unerwarteter Abruf {url}")
        return BytesIO(json.dumps(body).encode("utf-8"))


class XrayCacheTest(unittest.TestCase):
    def setUp(self):
        xray.clear_cache()
        self.addCleanup(xray.clear_cache)
        self.server = FakeServer()
        patcher = patch("portman_v10.infrastructure.xray.urlopen", side_effect=self.server)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_second_tab_reuses_the_complete_list(self):
        first = xray.combined_positions(*_inputs(), all_positions=True)
        second = xray.combined_positions(*_inputs(), all_positions=True)

        self.assertEqual(len(first["rows"]), 3)
        self.assertEqual(second["rows"], first["rows"])
        self.assertEqual(self.server.calls.count("/holdings/combined"), 2)  # zwei Seiten, nur beim ersten Aufruf
        self.assertEqual(self.server.calls.count("/depotstand"), 1)
        self.assertEqual(self.server.calls.count("/holdings"), 2)  # Katalog prüft jeden Aufruf

    def test_current_server_receives_the_depot_with_each_request_only(self):
        self.server.modern = True

        result = xray.combined_positions(*_inputs(), all_positions=True)

        self.assertEqual(len(result["rows"]), 3)
        self.assertNotIn("/depotstand", self.server.calls)
        self.assertEqual([body["offset"] for body in self.server.bodies], [0, 2])
        self.assertEqual(self.server.bodies[0]["allocation"], ["IE000TEST001:100.000000000000"])
        self.assertEqual(self.server.bodies[0]["rows"][0]["quantity"], "10.000000000000")

    def test_new_catalog_state_loads_the_list_again(self):
        xray.combined_positions(*_inputs(), all_positions=True)
        self.server.catalog_as_of = "2026-12-15"
        self.server.rows = self.server.rows[:1]

        result = xray.combined_positions(*_inputs(), all_positions=True)

        self.assertEqual(len(result["rows"]), 1)
        self.assertEqual(self.server.calls.count("/depotstand"), 2)

    def test_enrichment_does_not_change_the_cached_rows(self):
        first = xray.combined_positions(*_inputs(), all_positions=True)
        first["rows"][0]["sector"] = "verändert"

        second = xray.combined_positions(*_inputs(), all_positions=True)

        self.assertEqual(second["rows"][0]["sector"], "Informationstechnologie")

    def test_other_depot_state_is_a_different_cache_entry(self):
        xray.combined_positions(*_inputs(), all_positions=True)
        weighting, holdings, masters = _inputs()
        holdings = SimpleNamespace(combined=(SimpleNamespace(instrument_id="i1", current_quantity=RationalAmount(20)),))

        xray.combined_positions(weighting, holdings, masters, all_positions=True)

        self.assertEqual(self.server.calls.count("/depotstand"), 2)


if __name__ == "__main__":
    unittest.main()
