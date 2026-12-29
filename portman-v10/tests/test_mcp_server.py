from datetime import date
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, InstrumentInput
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.read_only import open_read_only
from portman_v10.infrastructure.result_store import FILE_NAME, ResultStore
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.mcp.protocol import MAX_LINE, Server, serve
from portman_v10.mcp.tools import MASK, PortmanTools, masked, number, percent

IBAN = "DE89370400440532013000"  # Beispiel-IBAN aus der ISO-Dokumentation
DAY = date(2026, 3, 31)
READ_ONLY_TOOLS = {"vermoegen", "depotbestand", "gewichtung", "xray", "rendite", "wertpapier_renditen", "zahlungen", "dividenden", "verkaeufe"}


class FormatTests(unittest.TestCase):
    def test_unknown_stays_unknown_and_values_are_rounded(self):
        self.assertIsNone(number(None))
        self.assertEqual("33.33", number(RationalAmount(100, 3)))
        self.assertEqual("66.67", percent(RationalAmount(2, 3)))
        self.assertEqual("-0.01", number(RationalAmount(-1, 200)))

    def test_long_numbers_are_masked_but_isin_and_amounts_stay(self):
        for text in (IBAN, "DE89 3704 0044 0532 0130 00", "5555 5555 5555 4444", "Depot 1234567/00", "1234-5678-90"):
            self.assertNotRegex(masked("Konto " + text), r"\d{4}", text)
        self.assertEqual("DE0008474511 Kauf 12,50 EUR 2026", masked("DE0008474511 Kauf 12,50 EUR 2026"))


class ServerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.store = SQLiteStore(self.folder / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput(f"Giro {IBAN}", "cash", "checking", "Bank A", "EUR",
                                                         identifiers=(AccountIdentifier("iban", "standard", IBAN),)), None)
        self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        self.store.save_account(AccountInput("Depot B", "position", "depot", "Bank B"), None)
        self.store.save_instrument(InstrumentInput("Fonds 1", "ETF", isin="DE0000000001"), None)
        ResultStore(self.folder / FILE_NAME)
        self.service = open_read_only(self.folder)
        self.addCleanup(self.service.close)
        self.xray_calls = []

        def xray(weighting, holdings, masters, **options):  # nie den echten Datenserver ansprechen
            self.xray_calls.append((holdings.as_of, options))
            fund = {"name": "Fonds 1", "isin": "DE0000000001", "allocation_pct": 60, "contribution_pct": 12.345, "as_of": "2026-03-30"}
            return {"data_as_of": "2026-03-30", "unresolved_funds": [{"name": "Fonds 2", "weight_pct": 25.0}, {"name": "Fonds 3", "weight_pct": 0}],
                    "rows": [{"name": "Klein AG", "isin": "DE0000000003", "total_weight_pct": 5, "sector": "Energy", "country": "DE", "funds": [],
                              "direct_holding": {"contribution_pct": 5}},
                             {"name": "Gross AG", "isin": "DE0000000002", "total_weight_pct": 22.345, "sector": None, "country": "US", "funds": [fund],
                              "direct_holding": {"contribution_pct": None}},
                             {"name": "Leer AG", "isin": None, "total_weight_pct": 0, "funds": []}]}
        self.service.get_xray_positions = xray

    def server(self, **options):
        return Server(PortmanTools(self.service, today=lambda: DAY, **options).tools())

    def call(self, tool, server=None, **arguments):
        answer = (server or self.server()).handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        result = answer["result"]
        text = result["content"][0]["text"]
        return result["isError"], text if result["isError"] else json.loads(text)

    def digest(self):
        return {path.name: sha256(path.read_bytes()).hexdigest() for path in self.folder.iterdir() if path.suffix == ".sqlite"}

    def test_every_tool_answers_without_changing_the_files(self):
        before = self.digest()
        arguments = {"zahlungen": {"art": "dividenden", "von": "2026-01-01"}, "verkaeufe": {"jahr": 2026}}
        for name in READ_ONLY_TOOLS:
            failed, content = self.call(name, **arguments.get(name, {}))
            self.assertFalse(failed, (name, content))
            self.assertNotIn(IBAN, json.dumps(content))
        self.assertEqual(before, self.digest())
        self.assertFalse((self.folder / "v10.sqlite-journal").exists())

    def test_database_refuses_every_change(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.service.save_account(AccountInput("Neu", "position", "depot", "Bank"), None)
        connection = self.service.store.connect()
        self.addCleanup(connection.close)
        with self.assertRaises(sqlite3.OperationalError):
            connection.execute("DELETE FROM accounts")

    def test_running_import_and_older_schema_are_left_alone(self):
        with sqlite3.connect(self.folder / "v10.sqlite") as connection:
            connection.execute("DELETE FROM schema_migrations WHERE version=(SELECT max(version) FROM schema_migrations)")
        connection.close()
        before = self.digest()
        with self.assertRaisesRegex(RuntimeError, "verschiedene Stände"):
            open_read_only(self.folder)
        self.assertEqual(before, self.digest())

    def test_missing_folder_is_not_created(self):
        with self.assertRaises(FileNotFoundError):
            open_read_only(self.folder / "fehlt")
        self.assertFalse((self.folder / "fehlt").exists())

    def test_bookings_only_after_release(self):
        self.assertEqual(READ_ONLY_TOOLS, set(self.server().tools))
        server = self.server(with_bookings=True)
        self.assertEqual(READ_ONLY_TOOLS | {"buchungen_suchen"}, set(server.tools))
        self.assertEqual((False, {"treffer_insgesamt": 0, "buchungen": []}), self.call("buchungen_suchen", server, text="Miete"))

    def test_all_tools_are_declared_read_only_with_closed_schema(self):
        tools = self.server(with_bookings=True).handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        for tool in tools:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["annotations"]["destructiveHint"])
            self.assertFalse(tool["inputSchema"]["additionalProperties"])

    def test_xray_uses_the_existing_look_through(self):
        _, content = self.call("xray")
        self.assertEqual((2, "2026-03-30"), (content["anzahl"], content["fondslisten_stand"]))
        self.assertEqual([{"fonds": "Fonds 2", "anteil_prozent": "25.00"}], content["nicht_aufgeloeste_fonds"])
        self.assertEqual({"name": "Gross AG", "isin": "DE0000000002", "anteil_prozent": "22.35", "direkt_prozent": None,
                          "ueber_fonds": [{"fonds": "Fonds 1", "anteil_prozent": "12.35", "stand": "2026-03-30"}]}, content["unternehmen"][0])
        self.assertEqual([(DAY, {"all_positions": True, "holdings_as_of": DAY})], self.xray_calls)
        self.assertEqual(1, len(self.call("xray", hoechstens=1)[1]["unternehmen"]))

    def test_xray_groups_keep_the_unresolved_share_visible(self):
        for name, option in (("sektor", None), ("branche", "industry_groups"), ("region", "geography"), ("land", "geography"), ("groesse", "market_caps")):
            failed, content = self.call("xray", nach=name)
            self.assertFalse(failed, content)
            options = self.xray_calls[-1][1]
            self.assertEqual({option} if option else set(), set(options) - {"all_positions", "holdings_as_of", "market_cap_as_of"})
            self.assertEqual(100, round(sum(float(group["anteil_prozent"]) for group in content["gruppen"]), 1), name)
        _, content = self.call("xray", nach="sektor")
        self.assertEqual({"gruppe": "Energie", "anteil_prozent": "5.00", "anzahl": 1,
                          "groesste": [{"name": "Klein AG", "isin": "DE0000000003", "anteil_prozent": "5.00"}]}, content["gruppen"][1])
        self.assertEqual("Nicht aufgelöster Depotanteil", content["gruppen"][0]["groesste"][0]["name"])

    def test_xray_without_data_server_names_the_reason_but_no_address(self):
        self.service.get_xray_positions = lambda *args, **options: (_ for _ in ()).throw(OSError("http://geheim:1"))
        failed, text = self.call("xray")
        self.assertTrue(failed)
        self.assertIn("Datenserver ist nicht erreichbar", text)
        self.assertNotIn("geheim", text)

    def test_wealth_masks_numbers_in_account_names(self):
        _, content = self.call("vermoegen")
        names = [account["name"] for bank in content["banken"] for account in bank["konten"]]
        self.assertIn(f"Giro {MASK}", names)

    def test_unclear_depot_is_an_error_never_all_depots(self):
        self.assertFalse(self.call("depotbestand", depot="depot a")[0])
        for name in ("Depot", "gibt es nicht", ""):
            failed, text = self.call("depotbestand", depot=name)
            self.assertTrue(failed, name)
            self.assertIn("Depot A, Depot B", text)

    def test_wrong_arguments_are_explained(self):
        cases = (("verkaeufe", {}), ("verkaeufe", {"jahr": "2026"}), ("verkaeufe", {"jahr": True}), ("depotbestand", {"stichtag": "31.03.2026"}),
                 ("zahlungen", {"art": "alles", "von": "2026-01-01"}), ("zahlungen", {"art": "zinsen", "von": "2026-05-01", "bis": "2026-01-01"}),
                 ("vermoegen", {"sql": "x"}))
        for name, arguments in cases:
            self.assertTrue(self.call(name, **arguments)[0], (name, arguments))

    def test_internal_errors_do_not_leak_details(self):
        self.service.get_wealth_by_institution = lambda as_of: (_ for _ in ()).throw(RuntimeError("geheim"))
        with self.assertLogs("portman_v10.mcp.protocol", "ERROR") as logs:
            failed, text = self.call("vermoegen")
        self.assertTrue(failed)
        self.assertNotIn("geheim", text + "".join(logs.output))

    def test_protocol(self):
        server = self.server()
        for wanted, expected in (("2025-06-18", "2025-06-18"), ("1999-01-01", "2025-11-25")):
            answer = server.handle({"jsonrpc": "2.0", "id": "a", "method": "initialize", "params": {"protocolVersion": wanted}})
            self.assertEqual(expected, answer["result"]["protocolVersion"])
        self.assertIsNone(server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(-32601, server.handle({"jsonrpc": "2.0", "id": 2, "method": "server/discover"})["error"]["code"])
        self.assertEqual(-32602, server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "loeschen"}})["error"]["code"])
        target = BytesIO()
        serve(server, BytesIO(b"kaputt\n\n" + b"x" * (MAX_LINE + 50) + b"\n[]\n" + b'{"jsonrpc":"2.0","id":3,"method":"ping"}\n'), target)
        answers = [json.loads(line) for line in target.getvalue().splitlines()]
        self.assertEqual([-32700, -32600, -32600], [answer["error"]["code"] for answer in answers[:3]])
        self.assertEqual({"jsonrpc": "2.0", "id": 3, "result": {}}, answers[3])

    def test_program_speaks_only_protocol_on_stdout(self):
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "vermoegen", "arguments": {}}}]
        environment = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        run = subprocess.run([sys.executable, "-m", "portman_v10.mcp", "--daten", str(self.folder)], env=environment, timeout=60,
                             input="".join(json.dumps(line) + "\n" for line in lines).encode(), capture_output=True)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([1, 2], [json.loads(line)["id"] for line in run.stdout.splitlines()])
        self.assertNotIn(b"\r", run.stdout)


if __name__ == "__main__":
    unittest.main()
