"""Misst den warmen Report-/Indexlesepfad mit synthetischen Depotdaten."""
from datetime import date, timedelta
import argparse
import hashlib
import math
import os
import platform
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from portman_v10.application.contracts import AccountInput, InstrumentInput
from portman_v10.infrastructure.sqlite_store import SQLiteStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--positions", type=int, default=100)
    parser.add_argument("--index-points", type=int, default=100_000)
    parser.add_argument("--repetitions", type=int, default=30)
    args = parser.parse_args()
    if min(args.positions, args.index_points, args.repetitions) < 1 or args.index_points % args.positions:
        parser.error("Werte müssen positiv sein; index-points muss durch positions teilbar sein")

    points_per_instrument = args.index_points // args.positions
    start_date = date(2023, 1, 1)
    report_date = start_date + timedelta(days=points_per_instrument - 1)
    current_quantity = str(10 + (points_per_instrument - 1) // 100)
    expected_quantity = str(int(current_quantity) - 1)

    with TemporaryDirectory(prefix="portman-v10-depot-bench-") as temporary:
        store = SQLiteStore(Path(temporary) / "benchmark.sqlite3")
        store.migrate()
        depot = store.save_account(AccountInput("Synthetisches Depot", "position", "depot", "Benchmark"), None)
        instruments = tuple(
            store.save_instrument(InstrumentInput(f"Synthetisches Papier {index:03d}", "security"), None)
            for index in range(args.positions)
        )
        connection = store.connect()
        try:
            connection.execute("BEGIN")
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            document_id = "synthetic-benchmark-document"
            report_id = "synthetic-benchmark-report"
            connection.execute(
                "INSERT INTO documents(document_id,sha256,original_name,relative_path,media_type,imported_at) "
                "VALUES(?,?,?,?,?,?)",
                (document_id, hashlib.sha256(b"synthetic benchmark").hexdigest(), "synthetic.pdf",
                 "documents/synthetic.pdf", "application/pdf", "2026-01-01T00:00:00+00:00"),
            )
            connection.execute(
                "INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,depot_number,as_of,complete) "
                "VALUES(?,?,?,?,?,?,0)",
                (report_id, "synthetic-benchmark-snapshot", document_id, depot.account_id, "synthetic",
                 report_date.isoformat()),
            )
            connection.executemany(
                "INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,security_id,security_name,quantity_decimal,evidence_ids_json) "
                "VALUES(?,?,?,?,?,?,?)",
                ((report_id, instrument.instrument_id, f"position-{index}", None, instrument.name,
                  current_quantity, "[]") for index, instrument in enumerate(instruments)),
            )
            connection.execute(
                "INSERT INTO depot_report_reconciliations(report_id,expected_quantity_decimal,data_revision) VALUES(?,?,?)",
                (report_id, expected_quantity, revision),
            )
            points = (
                (depot.account_id, f"INSTRUMENT:{instrument.instrument_id}", None, instrument.instrument_id,
                 (start_date + timedelta(days=day)).isoformat(), str(10 + day // 100), None, "complete", revision)
                for instrument in instruments for day in range(points_per_instrument)
            )
            connection.executemany(
                "INSERT INTO balance_index(account_id,asset_key,currency,instrument_id,as_of,value_decimal,value_rational,completeness,data_revision) "
                "VALUES(?,?,?,?,?,?,?,?,?)", points,
            )
            connection.commit()
        finally:
            connection.close()

        store.get_depot_holdings(report_date, (depot.account_id,))  # Warmup
        samples = []
        for _ in range(args.repetitions):
            started = perf_counter()
            result = store.get_depot_holdings(report_date, (depot.account_id,))
            samples.append((perf_counter() - started) * 1000)
        ordered = sorted(samples)
        p95 = ordered[math.ceil(0.95 * len(ordered)) - 1]
        print(f"System: {platform.platform()} | CPU: {platform.processor()} ({os.cpu_count()} logische Kerne)")
        print(f"Python: {sys.version.split()[0]} | SQLite: {sqlite3.sqlite_version}")
        print(f"Daten: {args.positions} Depotpositionen, {args.index_points:,} Indexpunkte, synthetisch")
        print(f"get_depot_holdings warm: p95 {p95:.2f} ms, Median {ordered[len(ordered) // 2]:.2f} ms, "
              f"{args.repetitions} Wiederholungen, {len(result.items)} Positionen geliefert")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
