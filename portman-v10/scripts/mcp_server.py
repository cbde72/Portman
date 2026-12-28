"""Startet den nur lesenden MCP-Server aus dem Projektordner, unabhängig vom aktuellen Verzeichnis (docs/MCP-Server.md)."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from portman_v10.mcp.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:] or ["--daten", str(ROOT / "data" / "v10.1")]))
