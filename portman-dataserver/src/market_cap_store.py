"""Persistente, stichtagsbezogene Marktkapitalisierungen (EUR)."""
from __future__ import annotations

import json
from contextlib import closing
import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

FILE_NAME = "market_capitalizations.sqlite"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS instruments (
    isin TEXT PRIMARY KEY, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    source_id INTEGER PRIMARY KEY, url TEXT NOT NULL, symbol TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '', UNIQUE(url, symbol, name)
);
CREATE TABLE IF NOT EXISTS snapshots (
    isin TEXT NOT NULL, as_of TEXT NOT NULL, market_cap_eur INTEGER NOT NULL,
    market_cap_usd INTEGER, fx_rate TEXT, fx_date TEXT, source_id INTEGER NOT NULL,
    PRIMARY KEY(isin, as_of), FOREIGN KEY(isin) REFERENCES instruments(isin),
    FOREIGN KEY(source_id) REFERENCES sources(source_id)
);
CREATE TABLE IF NOT EXISTS daily_runs (
    as_of TEXT PRIMARY KEY, completed_at TEXT NOT NULL, updated_count INTEGER NOT NULL
);
"""


def connect(path: Path):
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.executescript(_SCHEMA)
    return connection


def save(connection, records, *, completed_day=None):
    """Speichert je ISIN und Datum; Wiederholungen ersetzen nur denselben Tag."""
    with connection:
        count = 0
        for isin, snapshot in records:
            as_of = date.fromisoformat(snapshot["as_of"]).isoformat()
            value = Decimal(str(snapshot["market_cap_eur"]))
            if not value.is_finite() or value <= 0 or value >= Decimal(2)**63:
                raise ValueError(f"Ungültige Marktkapitalisierung für {isin}")
            source = (snapshot["source"], snapshot.get("source_symbol") or "", snapshot.get("source_name") or "")
            connection.execute("INSERT OR IGNORE INTO sources(url,symbol,name) VALUES(?,?,?)", source)
            source_id = connection.execute("SELECT source_id FROM sources WHERE url=? AND symbol=? AND name=?", source).fetchone()[0]
            connection.execute("INSERT INTO instruments(isin,name) VALUES(?,?) ON CONFLICT(isin) DO UPDATE SET name=excluded.name",
                               (isin, snapshot.get("name") or isin))
            usd = snapshot.get("market_cap_usd")
            connection.execute("""INSERT INTO snapshots(isin,as_of,market_cap_eur,market_cap_usd,fx_rate,fx_date,source_id)
                                  VALUES(?,?,?,?,?,?,?) ON CONFLICT(isin,as_of) DO UPDATE SET
                                  market_cap_eur=excluded.market_cap_eur,market_cap_usd=excluded.market_cap_usd,
                                  fx_rate=excluded.fx_rate,fx_date=excluded.fx_date,source_id=excluded.source_id""",
                               (isin, as_of, int(value), int(Decimal(str(usd))) if usd is not None else None,
                                snapshot.get("fx_rate"), snapshot.get("fx_date"), source_id))
            count += 1
        if completed_day:
            connection.execute("INSERT OR REPLACE INTO daily_runs VALUES(?,?,?)",
                               (completed_day, datetime.now(timezone.utc).isoformat(timespec="seconds"), count))
    return count


def migrate_legacy(data_dir: Path):
    """Übernimmt vorhandene JSON-Snapshots bei der ersten Einrichtung."""
    path = data_dir / FILE_NAME
    connection = connect(path)
    try:
        # Eine erfolgreiche Erstübernahme bleibt auch nach Neustarts eindeutig.
        if connection.execute("SELECT 1 FROM snapshots LIMIT 1").fetchone():
            return 0
        source = data_dir / "fundamentals.json"
        if not source.exists():
            return 0
        payload = json.loads(source.read_text(encoding="utf-8"))
        records = ((item["isin"], {**snapshot, "name": snapshot.get("name") or item.get("name") or item["isin"]})
                   for item in payload.get("securities", ()) if item.get("isin")
                   for snapshot in item.get("market_cap_snapshots", ()))
        return save(connection, records)
    finally:
        connection.close()


def latest(path: Path, as_of: str, isin: str | None = None):
    """Liest mit Indexzugriff höchstens einen verfügbaren Snapshot je ISIN."""
    as_of = date.fromisoformat(as_of).isoformat()
    if not path.exists():
        return []
    with closing(sqlite3.connect(path, timeout=30)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute("""SELECT i.isin,i.name,s.as_of,s.market_cap_eur,s.market_cap_usd,s.fx_rate,s.fx_date,
                   src.url AS source,src.symbol AS source_symbol,src.name AS source_name
            FROM instruments i JOIN snapshots s ON s.isin=i.isin AND s.as_of=(
                SELECT MAX(as_of) FROM snapshots WHERE isin=i.isin AND as_of<=?)
            JOIN sources src ON src.source_id=s.source_id
            WHERE (? IS NULL OR i.isin=?) ORDER BY i.isin""", (as_of, isin, isin)).fetchall()
        return [dict(row) for row in rows]


def completed(path: Path, as_of: str):
    if not path.exists():
        return False
    try:
        with closing(sqlite3.connect(path, timeout=30)) as connection:
            return connection.execute("SELECT 1 FROM daily_runs WHERE as_of=?", (as_of,)).fetchone() is not None
    except sqlite3.Error:
        return False


def run_status(path: Path):
    if not path.exists():
        return None
    with closing(sqlite3.connect(path, timeout=30)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute("SELECT * FROM daily_runs ORDER BY as_of DESC LIMIT 1").fetchone()
        return dict(row) if row else None
