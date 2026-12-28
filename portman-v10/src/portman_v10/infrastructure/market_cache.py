"""Dauerhafter Analysecache: explizite Aktualisierung, rein lokale Abfragen.

Keine Buchungswirkung. Preise bleiben nach Quelle, Währung und Bereinigungsart getrennt.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from bisect import bisect_right
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlencode
from http.client import HTTPException
from urllib.request import urlopen


class MarketDataCache:
    def __init__(self, path, api_url=None, opener=urlopen):
        self.path = Path(path)
        base = api_url or os.environ.get("PORTMAN_V10_DATASERVER_URL", "http://gotify:8765")
        self.api_url = base.rstrip("/")
        if not self.api_url.endswith("/api/v1"):
            self.api_url += "/api/v1"
        self.opener = opener
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS observations (
                    kind TEXT NOT NULL, instrument TEXT NOT NULL, provider TEXT NOT NULL,
                    currency TEXT NOT NULL, basis TEXT NOT NULL, day TEXT NOT NULL,
                    value TEXT NOT NULL, fetched_at TEXT NOT NULL,
                    PRIMARY KEY(kind,instrument,provider,currency,basis,day));
                CREATE TABLE IF NOT EXISTS coverage (
                    kind TEXT,instrument TEXT,provider TEXT,start TEXT,end TEXT,
                    PRIMARY KEY(kind,instrument,provider,start,end));
                CREATE TABLE IF NOT EXISTS refreshes (
                    kind TEXT NOT NULL,instrument TEXT NOT NULL,provider TEXT NOT NULL,
                    checked_at TEXT NOT NULL,error TEXT,origin TEXT NOT NULL,
                    PRIMARY KEY(kind,instrument,provider));
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def number(value):
        number = Decimal(str(value))
        if not number.is_finite() or number <= 0:
            raise ValueError("Kurs muss positiv und endlich sein")
        return format(number, "f")

    @staticmethod
    def identifier(value):
        value = value.strip().upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,31}", value):
            raise ValueError("Ungültige ISIN oder Symbolkennung")
        return value

    def _pages(self, endpoint, params):
        rows, metadata, offset, total_expected = [], None, 0, None
        while True:
            query = urlencode({**params, "limit": 5000, "offset": offset})
            with self.opener(f"{self.api_url}/{endpoint}?{query}", timeout=15) as response:
                raw = response.read(8 * 1024 * 1024 + 1)
                if len(raw) > 8 * 1024 * 1024:
                    raise ValueError("API-Antwort zu groß")
                payload = json.loads(raw, parse_float=Decimal)
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise ValueError("Ungültige API-Antwort")
            if endpoint == "prices" and (payload.get("status") != "ok" or payload.get("isin") != params["isin"]):
                raise ValueError("Kursreihe nicht verfügbar oder falsche Kennung")
            if endpoint == "prices" and payload.get("provider") != params["provider"]:
                raise ValueError("Angefragte Kursquelle stimmt nicht mit Antwort überein")
            if endpoint == "fx" and (payload.get("base") != "EUR" or payload.get("provider") != "ecb"):
                raise ValueError("Unbekannte Wechselkursbasis oder Quelle")
            current = tuple(payload.get(key) for key in ("currency", "provider", "symbol"))
            if metadata is not None and current != metadata:
                raise ValueError("Quelle/Währung während des Abrufs geändert")
            metadata = current
            page = payload["data"]
            total = (payload.get("meta") or {}).get("total")
            if not isinstance(total, int) or total < 0 or (total_expected is not None and total != total_expected):
                raise ValueError("Fehlende oder wechselnde Seitennavigation")
            total_expected = total
            rows.extend(page)
            offset += len(page)
            if offset == total:
                return payload, rows
            if not page or offset > total or offset > 100000:
                raise ValueError("Unvollständige Seitennavigation")

    def refresh(self, instrument, start, end, *, provider="yahoo", kind="price", today=None, full=False):
        """Aktualisiert fehlende Historie und die letzten sieben Tage; Fehler erhalten den Altbestand."""
        instrument = self.identifier(instrument)
        if kind not in {"price", "fx"} or start > end:
            raise ValueError("Ungültiger Zeitraum oder Datentyp")
        if not re.fullmatch(r"[a-z0-9_]+", provider):
            raise ValueError("Ungültige Quelle")
        if kind == "fx":
            provider = "ecb"
            if not re.fullmatch(r"[A-Z]{3}", instrument) or instrument == "EUR":
                raise ValueError("Fremdwährung erforderlich")
        end = min(end, (today or date.today()) - timedelta(days=1))
        if start > end:
            raise ValueError("Keine abgeschlossenen Tage im Zeitraum")
        checked = datetime.now(timezone.utc).isoformat()
        # Die Schreibtransaktion schützt auch gegen gleichzeitige Aktualisierer
        # anderer Prozesse. Leser können den vorherigen konsistenten Stand verwenden.
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            intervals = db.execute("SELECT start,end FROM coverage WHERE kind=? AND instrument=? AND provider=? ORDER BY start",
                                   (kind, instrument, provider)).fetchall()
            covered = None
            for lower, upper in intervals:
                if lower <= (start.isoformat() if covered is None else (covered + timedelta(days=1)).isoformat()):
                    covered = max(covered or start, date.fromisoformat(upper))
            fetch_start = start
            if covered is not None and not full:
                fetch_start = max(start, min(end, covered) - timedelta(days=7))
            error, count = None, 0
            try:
                endpoint = "prices" if kind == "price" else "fx"
                params = {"from": fetch_start.isoformat(), "to": end.isoformat()}
                params.update({"isin": instrument, "provider": provider, "interval": "daily"} if kind == "price" else {"currency": instrument})
                payload, rows = self._pages(endpoint, params)
                first = self._rebased_from(db, instrument, provider, rows) if kind == "price" else None
                if first is not None and min(first, start) < fetch_start:
                    # Ausschüttung oder Split: Die ganze gespeicherte Reihe gilt nur noch in der neuen Bereinigung.
                    fetch_start = min(first, start)
                    payload, rows = self._pages(endpoint, params | {"from": fetch_start.isoformat()})
                currency = payload.get("currency") if kind == "price" else instrument
                if not isinstance(currency, str) or not re.fullmatch(r"[A-Za-z]{3}", currency):
                    raise ValueError("Kurswährung fehlt")
                # Ein unbemerkter Wechsel würde zwei inkompatible Reihen erzeugen.
                old = {r[0] for r in db.execute("SELECT DISTINCT currency FROM observations WHERE kind=? AND instrument=? AND provider=?",
                                               (kind, instrument, provider))}
                if old and old != {currency}:
                    raise ValueError("Währung gegenüber dem Cache geändert")
                prepared = {}
                for row in rows:
                    if not isinstance(row, dict):
                        raise ValueError("Ungültige Kurszeile")
                    day = date.fromisoformat(row["date"])
                    if not fetch_start <= day <= end:
                        raise ValueError("Datum außerhalb der Anfrage")
                    if kind == "fx" and row.get("currency") != instrument:
                        raise ValueError("Falsche Wechselkurswährung")
                    fields = (("rate", "per_eur"),) if kind == "fx" else (("close", "close"), ("adjusted_close", "adjusted"))
                    for field, basis in fields:
                        if row.get(field) is None:
                            continue
                        value = self.number(row[field])
                        key = (kind, instrument, provider, currency, basis, day.isoformat())
                        if key in prepared and Decimal(prepared[key]) != Decimal(value):
                            raise ValueError("Widersprüchliche Werte für denselben Tag")
                        prepared[key] = value
                # Ein explizit fehlender korrigierter Wert darf keinen alten Wert vortäuschen.
                for row in rows:
                    for basis in (["per_eur"] if kind == "fx" else ["close", "adjusted"]):
                        db.execute("DELETE FROM observations WHERE kind=? AND instrument=? AND provider=? AND currency=? AND basis=? AND day=?",
                                   (kind, instrument, provider, currency, basis, row["date"]))
                for key, value in prepared.items():
                    db.execute("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(kind,instrument,provider,currency,basis,day) "
                               "DO UPDATE SET value=excluded.value,fetched_at=excluded.fetched_at", (*key, value, checked))
                db.execute("INSERT OR IGNORE INTO coverage VALUES(?,?,?,?,?)",
                           (kind, instrument, provider, fetch_start.isoformat(), end.isoformat()))
                count = len(prepared)
            except (OSError, HTTPException, ValueError, InvalidOperation, KeyError, TypeError) as failure:
                error = str(failure)
            db.execute("INSERT OR REPLACE INTO refreshes VALUES(?,?,?,?,?,?)", (kind, instrument, provider, checked, error, self.api_url))
        return {"instrument": instrument, "provider": provider, "updated": count, "error": error, "checked_at": checked}

    @staticmethod
    def _rebased_from(db, instrument, provider, rows):
        """Erster gespeicherter Tag, wenn sich bereinigte Kurse schon gespeicherter Tage geändert haben, sonst None."""
        for row in rows:
            if not isinstance(row, dict) or row.get("adjusted_close") is None or not isinstance(row.get("date"), str):
                continue
            old = db.execute("SELECT value FROM observations WHERE kind='price' AND instrument=? AND provider=? AND basis='adjusted' AND day=?",
                             (instrument, provider, row["date"])).fetchone()
            if old is not None and abs(Decimal(str(row["adjusted_close"])) - Decimal(old[0])) > Decimal(old[0]) * Decimal("0.00001"):
                return date.fromisoformat(db.execute("SELECT MIN(day) FROM observations WHERE kind='price' AND instrument=? AND provider=?",
                                                     (instrument, provider)).fetchone()[0])
        return None

    def read(self, instrument, start, end, *, provider="yahoo", basis="adjusted", currency=None, kind="price", _db=None):
        """Rein lokal, ohne HTTP. Dezimalwerte bleiben exakt; keine automatische Quellenwahl."""
        instrument = self.identifier(instrument)
        with (self.connection() if _db is None else nullcontext(_db)) as db:
            # V10-436: Mit der Währung der Reihe springt SQLite im Schlüssel direkt zum Zeitraum, statt alle Tage zu lesen.
            series = (kind, instrument, provider)
            lowest, highest = db.execute(
                "SELECT (SELECT MIN(currency) FROM observations WHERE kind=? AND instrument=? AND provider=?),"
                "(SELECT MAX(currency) FROM observations WHERE kind=? AND instrument=? AND provider=?)", (*series, *series)).fetchone()
            single = lowest is not None and lowest == highest
            rows = db.execute("SELECT day,value,currency,fetched_at FROM observations WHERE kind=? AND instrument=? AND provider=? "
                              + ("AND currency=? " if single else "") + "AND basis=? AND day BETWEEN ? AND ? ORDER BY day",
                              (*series, *((lowest,) if single else ()), basis, start.isoformat(), end.isoformat())).fetchall()
        currencies = {row["currency"] for row in rows}
        if len(currencies) > 1:
            raise ValueError("Mehrere Währungen im Cache")
        return tuple({**dict(row), "value": Decimal(row["value"])} for row in rows if currency is None or row["currency"] == currency)

    def eur_series(self, instrument, start, end, *, provider="yahoo", basis="adjusted", _db=None, _rates=None):
        """Nur belegte Werte; EZB-Kurs höchstens sieben Tage alt, niemals aus der Zukunft.
        Wechselkurse werden je Währung einmal gelesen; _rates teilt sie zwischen Reihen desselben Zeitraums."""
        rates_by_currency = {} if _rates is None else _rates
        with (self.connection() if _db is None else nullcontext(_db)) as db:
            if _db is None:
                db.execute("BEGIN")
            rows = self.read(instrument, start, end, provider=provider, basis=basis, _db=db)
            result = []
            for row in rows:
                currency = row["currency"]
                value = row["value"]
                if currency in {"GBp", "GBX"}:
                    currency, value = "GBP", value / Decimal(100)
                rate_date = None
                if currency != "EUR":
                    day = date.fromisoformat(row["day"])
                    if currency not in rates_by_currency:
                        found = self.read(currency, start - timedelta(days=7), end, provider="ecb", basis="per_eur", kind="fx", _db=db)
                        rates_by_currency[currency] = tuple(rate["day"] for rate in found), found
                    rate_days, rates = rates_by_currency[currency]
                    position = bisect_right(rate_days, row["day"]) - 1
                    if position < 0 or rate_days[position] < (day - timedelta(days=7)).isoformat():
                        result.append({**row, "value": None, "currency": "EUR", "fx_date": None})
                        continue
                    rate_date = rate_days[position]
                    value /= rates[position]["value"]
                result.append({**row, "value": value, "currency": "EUR", "fx_date": rate_date})
            return tuple(result)

    def valid_day_counts(self, instruments, start, end, *, provider="yahoo"):
        """Gültige bereinigte EUR-Tage je Reihe, unabhängig von Schnittmengen anderer Wertpapiere."""
        with self.connection() as db:
            db.execute("BEGIN")
            rates = {}
            return {symbol: self._valid_days(db, symbol, start, end, provider, rates) for symbol in dict.fromkeys(instruments)}

    def _valid_days(self, db, symbol, start, end, provider, rates):
        """Zählt dieselben Tage wie ``eur_series``, ohne jeden Kurs einzulesen und umzurechnen."""
        symbol, first, last = self.identifier(symbol), start.isoformat(), end.isoformat()
        counts = {}
        for currency in self._currencies(db, symbol, provider):
            count = db.execute("SELECT COUNT(*) FROM observations WHERE kind='price' AND instrument=? AND provider=? AND currency=? "
                               "AND basis='adjusted' AND day BETWEEN ? AND ?", (symbol, provider, currency, first, last)).fetchone()[0]
            if count:
                counts[currency] = count
        if len(counts) > 1:
            raise ValueError("Mehrere Währungen im Cache")
        if not counts or "EUR" in counts:
            return sum(counts.values())
        stored = currency = next(iter(counts))
        currency = "GBP" if currency in {"GBp", "GBX"} else currency
        if currency not in rates:
            found = self.read(currency, start - timedelta(days=7), end, provider="ecb", basis="per_eur", kind="fx", _db=db)
            # Ein Wechselkurs gilt höchstens sieben Tage; aneinandergrenzende Gültigkeiten werden zu einem Zeitraum.
            spans = []
            for rate in found:
                until = (date.fromisoformat(rate["day"]) + timedelta(days=7)).isoformat()
                if spans and rate["day"] <= spans[-1][1]:
                    spans[-1][1] = until
                else:
                    spans.append([rate["day"], until])
            rates[currency] = spans
        return sum(db.execute("SELECT COUNT(*) FROM observations WHERE kind='price' AND instrument=? AND provider=? AND currency=? "
                              "AND basis='adjusted' AND day BETWEEN ? AND ?",
                              (symbol, provider, stored, max(first, since), min(last, until))).fetchone()[0]
                   for since, until in rates[currency])

    @staticmethod
    def _currencies(db, symbol, provider):
        """Währungen einer Reihe durch Springen im Schlüssel; mit bekannter Währung liest jede Abfrage nur ihren Zeitraum."""
        currency = ""
        while True:
            currency = db.execute("SELECT MIN(currency) FROM observations WHERE kind='price' AND instrument=? AND provider=? AND currency>?",
                                  (symbol, provider, currency)).fetchone()[0]
            if currency is None:
                return
            yield currency

    def first_days(self, instruments, *, provider="yahoo"):
        """Erster gespeicherter bereinigter Kurstag je Reihe; None ohne Kurse."""
        with self.connection() as db:
            return {symbol: min((day for currency in self._currencies(db, symbol, provider) for (day,) in db.execute(
                "SELECT MIN(day) FROM observations WHERE kind='price' AND instrument=? AND provider=? AND currency=? AND basis='adjusted'",
                (symbol, provider, currency)) if day is not None), default=None) for symbol in dict.fromkeys(instruments)}

    def price_matrix(self, instruments, start, end, *, provider="yahoo"):
        """Gemeinsame bereinigte EUR-Kurstage aus einem Snapshot, ohne Auffüllung oder Quellenwechsel."""
        symbols = tuple(dict.fromkeys(self.identifier(value) for value in instruments))
        if not symbols or start > end:
            raise ValueError("Wertpapiere und gültiger Zeitraum erforderlich")
        with self.connection() as db:
            db.execute("BEGIN")
            rates = {}
            series = {symbol: self.eur_series(symbol, start, end, provider=provider, _db=db, _rates=rates) for symbol in symbols}
        valid = {symbol: {row["day"]: row["value"] for row in rows if row["value"] is not None}
                 for symbol, rows in series.items()}
        common = sorted(set.intersection(*(set(rows) for rows in valid.values())))
        return {"instruments": symbols, "provider": provider, "currency": "EUR", "basis": "adjusted",
                "dates": tuple(common), "values": tuple(tuple(valid[symbol][day] for symbol in symbols) for day in common),
                "coverage": {symbol: {"valid_days": len(rows), "omitted_days": len(rows) - len(common),
                                      "missing_fx_days": sum(row["value"] is None for row in series[symbol])}
                             for symbol, rows in valid.items()}}

    def quality(self, instrument, start, end, *, provider="yahoo", today=None):
        rows = self.read(instrument, start, end, provider=provider, basis="close")
        adjusted = self.read(instrument, start, end, provider=provider)
        known = {row["day"] for row in rows}
        weekdays, day = [], start
        while day <= min(end, (today or date.today()) - timedelta(days=1)):
            if day.weekday() < 5 and day.isoformat() not in known:
                weekdays.append(day.isoformat())
            day += timedelta(days=1)
        converted = self.eur_series(instrument, start, end, provider=provider)
        with self.connection() as db:
            status = db.execute("SELECT * FROM refreshes WHERE kind='price' AND instrument=? AND provider=?",
                                (self.identifier(instrument), provider)).fetchone()
        latest = rows[-1]["day"] if rows else None
        return {"instrument": instrument, "provider": provider, "count": len(rows), "first": rows[0]["day"] if rows else None,
                "latest": latest, "stale": latest is None or date.fromisoformat(latest) < end - timedelta(days=4),
                "missing_adjusted_days": sorted(known - {r["day"] for r in adjusted}),
                "unobserved_weekdays": weekdays, "calendar_note": "Werktage ohne Kurs sind Prüfhinweise, keine bestätigten Handelslücken.",
                "missing_fx_days": [r["day"] for r in converted if r["value"] is None],
                "last_refresh": dict(status) if status else None}


def main():
    parser = argparse.ArgumentParser(description="Lokaler V10-Analysecache")
    parser.add_argument("action", choices=["refresh", "check", "export"])
    parser.add_argument("--database", required=True)
    parser.add_argument("--isin", required=True)
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    parser.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    parser.add_argument("--provider", default="yahoo")
    parser.add_argument("--api-url")
    parser.add_argument("--full", action="store_true", help="Gesamten Zeitraum auf Korrekturen prüfen")
    args = parser.parse_args()
    cache = MarketDataCache(args.database, args.api_url)
    if args.action == "refresh":
        result = [cache.refresh(args.isin, args.start, args.end, provider=args.provider, full=args.full)]
        currencies = {r["currency"] for r in cache.read(args.isin, args.start, args.end, provider=args.provider, basis="close")}
        for currency in currencies - {"EUR"}:
            currency = "GBP" if currency in {"GBp", "GBX"} else currency
            result.append(cache.refresh(currency, args.start - timedelta(days=7), args.end, kind="fx"))
    elif args.action == "check":
        result = cache.quality(args.isin, args.start, args.end, provider=args.provider)
    else:
        result = cache.eur_series(args.isin, args.start, args.end, provider=args.provider)
    print(json.dumps(result, ensure_ascii=False, default=str, indent=2))


if __name__ == "__main__":
    main()
