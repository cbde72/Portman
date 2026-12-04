"""Reproduzierbarer synthetischer Benchmark für die erste Buchungs-Suchseite."""
import argparse
import math
import os
import platform
import sqlite3
import tempfile
from time import perf_counter
from pathlib import Path

from portman_v10.application.contracts import AccountInput, Search
from portman_v10.infrastructure.sqlite_store import SQLiteStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--positions", type=int, default=100_000)
    parser.add_argument("--repetitions", type=int, default=30)
    args = parser.parse_args()
    if args.positions < 1 or args.repetitions < 1:
        parser.error("positions und repetitions müssen positiv sein")

    with tempfile.TemporaryDirectory(prefix="portman-v10-search-bench-") as temporary:
        store = SQLiteStore(Path(temporary) / "bench.sqlite3")
        store.migrate()
        account = store.save_account(AccountInput("Synthetisches Giro", "cash", "checking", "Benchmark", "EUR"), None)
        connection = store.connect()
        try:
            connection.execute("BEGIN")
            connection.executemany(
                "INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES(?, 'CREDIT', '2026-06-30', 'synthetic benchmark', 'complete', 1)",
                ((f"event-{index:09d}",) for index in range(args.positions)),
            )
            connection.executemany(
                "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) VALUES(?,?,?,'EUR','1','2026-06-30')",
                ((f"position-{index:09d}", f"event-{index:09d}", account.account_id) for index in range(args.positions)),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

        query = Search(limit=100)
        for _ in range(5):
            store.search_transactions(query)
        samples = []
        for _ in range(args.repetitions):
            started = perf_counter()
            page = store.search_transactions(query)
            samples.append((perf_counter() - started) * 1000)
            if len(page.items) != min(100, args.positions):
                raise RuntimeError("Suchseite enthält unerwartet viele oder zu wenige Einträge")
        samples.sort()
        p95 = samples[math.ceil(0.95 * len(samples)) - 1]
        print(f"Buchungen/Positionen: {args.positions:,}")
        print(f"Konten: 1; Dokumente: 0; Seite: 100; Warmups: 5; Messungen: {args.repetitions}")
        print(f"p50: {samples[len(samples) // 2]:.2f} ms; p95: {p95:.2f} ms; Maximum: {samples[-1]:.2f} ms")
        print(f"System: {platform.platform()}; CPU: {platform.processor() or 'nicht gemeldet'}; logische Kerne: {os.cpu_count()}")
        print(f"Python: {platform.python_version()}; SQLite: {sqlite3.sqlite_version}")
        print("Ziel: p95 <300 ms" if p95 < 300 else "Ziel verfehlt: p95 muss unter 300 ms liegen")
        return 0 if p95 < 300 else 2


if __name__ == "__main__":
    raise SystemExit(main())
