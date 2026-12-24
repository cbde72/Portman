"""V10-376: Gespeicherte Ergebnisse verfallen bei geändertem Rechencode und nur dann."""
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import inspect
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import portman_v10
from portman_v10.application.contracts import AccountInput, InstrumentInput, MarketPriceInput, OpeningBalanceInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure import result_store
from portman_v10.infrastructure.code_fingerprint import calculation_digest, reachable_units, source_files
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.result_store import ResultStore, code_version
from portman_v10.infrastructure.sqlite_store import SQLiteStore

ROOT = Path(portman_v10.__file__).resolve().parent


@contextmanager
def executed_calculation_code(workflow):
    """Alle Funktionen des Pakets, die innerhalb einer mit _stored gespeicherten Rechnung laufen: {(Modul, Zeile, Name)}."""
    found = set()
    monitoring, tool = sys.monitoring, 4
    prefix = str(ROOT)

    def start(code, _offset):
        # Modul- und Klassenrümpfe laufen beim (späten) Import, nicht als Teil der Rechnung.
        if not code.co_filename.startswith(prefix) or not code.co_flags & inspect.CO_OPTIMIZED:
            return monitoring.DISABLE
        if not getattr(workflow._result_local, "depth", 0):
            return None
        found.add((Path(code.co_filename).relative_to(ROOT).as_posix(), code.co_firstlineno, code.co_qualname))
        return monitoring.DISABLE
    monitoring.use_tool_id(tool, "rechencode")
    monitoring.register_callback(tool, monitoring.events.PY_START, start)
    monitoring.set_events(tool, monitoring.events.PY_START)
    monitoring.restart_events()
    try:
        yield found
    finally:
        monitoring.set_events(tool, 0)
        monitoring.register_callback(tool, monitoring.events.PY_START, None)
        monitoring.free_tool_id(tool)


def missing_code(found) -> list:
    spans: dict = {}
    for unit in reachable_units(source_files(ROOT)):
        spans.setdefault(unit.module, []).append((unit.first, unit.last))
        for node in unit.nodes:  # Klassenrumpf: Sondermethoden liegen zwischen anderen Methoden
            spans[unit.module].append((getattr(node, "lineno", 0), getattr(node, "end_lineno", None) or 0))
    # Die Ablage speichert Ergebnisse nur; Annotationen wertet Python 3.14 erst bei Bedarf aus.
    found = {item for item in found if item[0] != "infrastructure/result_store.py" and not item[2].endswith("__annotate__")}
    return sorted(item for item in found if not any(first <= item[1] <= last for first, last in spans.get(item[0], ())))


class CodeFingerprintTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.files = dict(source_files(ROOT))
        cls.digest = calculation_digest(cls.files.items())

    def _changed(self, module, old, new):
        source = self.files[module].decode("utf-8")
        self.assertIn(old, source)
        return calculation_digest((self.files | {module: source.replace(old, new, 1).encode("utf-8")}).items()) != self.digest

    def test_comments_and_code_beside_the_calculation_keep_results(self):
        self.assertFalse(self._changed("domain/performance.py", "ZERO = Rat", "# Notiz\nZERO = Rat"))
        self.assertFalse(self._changed("infrastructure/online_import.py", "FORMAT = ", "NEU = 1\nFORMAT = "))
        self.assertFalse(self._changed("infrastructure/background.py", "USER_PAUSE_SECONDS = 30.0", "USER_PAUSE_SECONDS = 31.0"))
        self.assertFalse(self._changed("application/dashboard_cash.py", "RationalAmount(365)", "RationalAmount(360)"),
                         "die Cash-Kachel wird nicht gespeichert")

    def test_calculation_code_invalidates_results(self):
        self.assertTrue(self._changed("domain/rational.py", "def __add__", "def __radd__"))
        self.assertTrue(self._changed("infrastructure/performance_bridge.py", "maxsize=1 << 16", "maxsize=1 << 15"))
        self.assertTrue(self._changed("infrastructure/import_workflow.py", 'return self._stored("renditen"', 'return self._stored("renditen2"'))
        self.assertTrue(self._changed("infrastructure/result_dependencies.py", "timedelta(days=8)", "timedelta(days=7)"))

    def test_fingerprint_is_kept_and_falls_back_to_all_files(self):
        with TemporaryDirectory() as folder:
            store = ResultStore(Path(folder) / "rechenstand.sqlite")
            with patch.dict(result_store._fingerprints, clear=True):
                self.assertEqual(code_version(store), self.digest)
            with patch.dict(result_store._fingerprints, clear=True), \
                    patch.object(result_store, "calculation_digest", side_effect=AssertionError("nicht erneut auswerten")):
                self.assertEqual(code_version(store), self.digest)
            with patch.dict(result_store._fingerprints, clear=True), self.assertLogs(result_store.logger, "ERROR"), \
                    patch.object(result_store, "calculation_digest", side_effect=SyntaxError):
                self.assertEqual(code_version(), result_store.raw_digest(self.files.items()))

    def test_every_executed_function_is_part_of_the_fingerprint(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        store = SQLiteStore(root / "v10.sqlite")
        store.migrate()
        today = date.today()
        month = today.replace(day=1) - timedelta(days=1)
        depot = store.save_account(AccountInput("Depot", "position", "depot", "Bank"), None)
        instrument = store.save_instrument(InstrumentInput("Fonds", "fund"), None)
        store.record_opening(OpeningBalanceInput("opening", depot.account_id, (month - timedelta(days=400)).replace(day=1),
                                                 instrument_id=instrument.instrument_id, quantity=ExactValue("2")))
        for days in (400, 200, 32, 0):
            store.save_market_price(MarketPriceInput(instrument.instrument_id, month - timedelta(days=days), ExactValue("10"), "EUR",
                                                     "kurs-api:test", datetime.now().astimezone().isoformat(), "complete"))
        workflow = ImportWorkflow(store, root, result_store=ResultStore(root / "rechenstand.sqlite"))
        self.addCleanup(workflow.close)
        with executed_calculation_code(workflow) as found:
            workflow.precompute_views(today)
            workflow.precompute_historical_views(date(month.year - 1, 12, 31))
        self.assertGreater(len(found), 100)
        self.assertEqual(missing_code(found), [])


if __name__ == "__main__":
    unittest.main()
