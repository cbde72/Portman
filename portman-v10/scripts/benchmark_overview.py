"""Synthetischer Benchmark für den persistenten Bestandsindex bei 100.000 Bewegungen."""
from datetime import date, timedelta
import argparse
import math
import platform
import sqlite3
import os
from pathlib import Path
import tempfile
from time import perf_counter

from portman_v10.application.contracts import AccountInput
from portman_v10.infrastructure.sqlite_store import SQLiteStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--positions", type=int, default=100_000)
    parser.add_argument("--accounts", type=int, default=100)
    args = parser.parse_args()
    if args.positions < 1 or args.accounts < 1 or args.positions % args.accounts:
        parser.error("positions und accounts müssen positiv sein und positions muss durch accounts teilbar sein")
    movement_count = args.positions
    account_count = args.accounts
    movements_per_account = movement_count // account_count
    repetitions = 30
    with tempfile.TemporaryDirectory(prefix="portman-v10-overview-bench-") as temporary:
        database = Path(temporary) / "bench.sqlite3"
        store = SQLiteStore(database)
        store.migrate()
        accounts = tuple(store.save_account(
            AccountInput(f"Synthetisches Giro {index + 1:03d}", "cash", "checking", "Benchmark", "EUR"), None
        ) for index in range(account_count))
        start_date = date(2000, 1, 1)
        connection = store.connect()
        try:
            connection.execute("BEGIN")
            connection.executemany(
                "INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) "
                "VALUES(?, ?, ?, 'synthetic benchmark', 'complete', 1)",
                ((f"event-{index:09d}", "opening_balance" if index < account_count else "CREDIT",
                  (start_date + timedelta(days=index // account_count)).isoformat()) for index in range(movement_count)),
            )
            connection.executemany(
                "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) "
                "VALUES(?,?,?,'EUR','1',?)",
                ((f"position-{index:09d}", f"event-{index:09d}", accounts[index % account_count].account_id,
                  (start_date + timedelta(days=index // account_count)).isoformat()) for index in range(movement_count)),
            )
            connection.executemany(
                "INSERT INTO opening_entries(opening_id,event_id,position_id,opening_kind,effective_date,cost_basis_status) "
                "VALUES(?,?,?,'money',?,'not_applicable')",
                ((f"opening-{account_index:09d}", f"event-{account_index:09d}", f"position-{account_index:09d}",
                  start_date.isoformat()) for account_index in range(account_count)),
            )
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            maintenance_started = perf_counter()
            store._rebuild_balance_index(connection, revision)
            maintenance_ms = (perf_counter() - maintenance_started) * 1000
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

        as_of = start_date + timedelta(days=movements_per_account - 1)
        started = perf_counter()
        cold = store.get_overview(as_of)
        cold_ms = (perf_counter() - started) * 1000
        if len(cold.lines) != account_count or any(line.value is None or line.value.text != str(movements_per_account) for line in cold.lines):
            raise RuntimeError("Stichtagswert stimmt nicht mit den synthetischen Bewegungen überein")
        samples = []
        for _ in range(5):
            store.get_overview(as_of)
        for _ in range(repetitions):
            started = perf_counter()
            store.get_overview(as_of)
            samples.append((perf_counter() - started) * 1000)
        samples.sort()
        p95 = samples[math.ceil(0.95 * len(samples)) - 1]
        late_connection = store.connect()
        try:
            late_day = start_date + timedelta(days=movements_per_account // 2)
            late_revision = revision + 1
            started = perf_counter()
            late_connection.execute("BEGIN IMMEDIATE")
            late_connection.execute("UPDATE app_state SET data_revision=? WHERE singleton=1", (late_revision,))
            late_connection.execute(
                "INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) "
                "VALUES('event-late','CREDIT',?,'synthetic backdated change','complete',1)",
                (late_day.isoformat(),),
            )
            late_connection.execute(
                "INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) "
                "VALUES('position-late','event-late',?,'EUR','1',?)",
                (accounts[0].account_id, late_day.isoformat()),
            )
            store._refresh_balance_index_assets(
                late_connection, {(accounts[0].account_id, "CURRENCY:EUR", "EUR", None)}, late_revision,
            )
            late_connection.commit()
            late_change_ms = (perf_counter() - started) * 1000
        except Exception:
            late_connection.rollback()
            raise
        finally:
            late_connection.close()
        changed_overview = store.get_overview(as_of, (accounts[0].account_id,))
        if not changed_overview.lines or changed_overview.lines[0].value is None or changed_overview.lines[0].value.text != str(movements_per_account + 1):
            raise RuntimeError("Rückdatierte Indexpflege hat den Folgestand nicht korrekt angepasst")
        print(f"Positionen: {movement_count:,}; Konten: {account_count}; Indexpunkte: {movement_count:,}; Stichtag: {as_of}")
        print(f"Vollständiger Indexneuaufbau: {maintenance_ms:.2f} ms")
        print(f"Rückdatierte Änderung mit Indexfortschreibung: {late_change_ms:.2f} ms")
        print(f"Erste Verbindung/Abfrage: {cold_ms:.2f} ms; warm p50: {samples[len(samples) // 2]:.2f} ms; "
              f"warm p95: {p95:.2f} ms; Maximum: {samples[-1]:.2f} ms")
        print(f"System: {platform.platform()}; CPU: {platform.processor() or 'nicht gemeldet'}; logische Kerne: {os.cpu_count()}")
        print(f"Python: {platform.python_version()}; SQLite: {sqlite3.sqlite_version}")
        return 0 if p95 < 50 else 2


if __name__ == "__main__":
    raise SystemExit(main())
