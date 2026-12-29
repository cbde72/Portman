import ast
from pathlib import Path
import unittest

WEB = Path(__file__).resolve().parents[1] / "src" / "portman_v10" / "web"
# Kompositionswurzel: nur main() in server.py baut Store und Workflow zusammen.
ALLOWED_INFRASTRUCTURE = {("server.py", "portman_v10.infrastructure.import_workflow"),
                          ("server.py", "portman_v10.infrastructure.sqlite_store"),
                          ("server.py", "portman_v10.infrastructure.openfigi"),
                          ("server.py", "portman_v10.infrastructure.result_store")}


class WebArchitectureTests(unittest.TestCase):
    """V10-101: Web-GUI nur über die Anwendungsschnittstelle – kein workflow.store, keine Infrastruktur-/Parserimporte."""

    def _modules(self):
        for path in sorted(WEB.glob("*.py")):
            yield path.name, ast.parse(path.read_text(encoding="utf-8"))

    def test_no_store_attribute_access(self):
        for name, tree in self._modules():
            hits = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "store"]
            self.assertEqual(hits, [], f"{name}: Zugriff auf .store in Zeilen {hits}")

    def test_no_infrastructure_or_parser_imports_outside_composition_root(self):
        for name, tree in self._modules():
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    module = node.module
                elif isinstance(node, ast.Import):
                    module = node.names[0].name
                else:
                    continue
                if module.startswith("portman_parsers"):
                    self.fail(f"{name}: Parserimport {module}")
                if module.startswith("portman_v10.infrastructure") and (name, module) not in ALLOWED_INFRASTRUCTURE:
                    self.fail(f"{name}: Infrastrukturimport {module}")


if __name__ == "__main__":
    unittest.main()
