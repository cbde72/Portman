"""Start: ``python -m portman_v10.mcp --daten ORDNER [--mit-buchungen]``; Claude bzw. der ChatGPT-Tunnel startet das Programm."""
from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import sys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="portman_v10.mcp", description="Nur lesender MCP-Server für Portman")
    parser.add_argument("--daten", default=os.environ.get("PORTMAN_V10_WEB_DATA"), help="Profilordner mit v10.sqlite")
    parser.add_argument("--mit-buchungen", action="store_true", help="Suche in einzelnen Buchungen freigeben (Gegenpartei, Verwendungszweck)")
    parser.add_argument("--pruefen", action="store_true", help="Nur prüfen, ob sich die Daten öffnen lassen; gibt keine Finanzdaten aus")
    options = parser.parse_args(argv)
    # Die Standardausgabe gehört allein dem Protokoll; jede andere Ausgabe ginge sonst als kaputte Nachricht an den Client.
    target, sys.stdout = sys.stdout.buffer, sys.stderr
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if not options.daten:
        print("FEHLER: --daten ORDNER fehlt.", file=sys.stderr)
        return 2
    from portman_v10.infrastructure.read_only import open_read_only
    from portman_v10.mcp.protocol import Server, serve
    from portman_v10.mcp.tools import PortmanTools
    try:
        service = open_read_only(Path(options.daten))
    except Exception as error:
        print(f"FEHLER: {error}", file=sys.stderr)
        return 1
    try:
        tools = PortmanTools(service, with_bookings=options.mit_buchungen).tools()
        if options.pruefen:
            print(f"ok: Datenbank lesbar, {len(tools)} Werkzeuge, Buchungssuche {'an' if options.mit_buchungen else 'aus'}", file=sys.stderr)
            return 0
        serve(Server(tools), sys.stdin.buffer, target)
        return 0
    finally:
        service.close()


if __name__ == "__main__":
    raise SystemExit(main())
