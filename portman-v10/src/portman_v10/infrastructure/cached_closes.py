"""Schlusskurse des lokalen Kurscaches in EUR, umgerechnet auf die Stücke eines Stichtags. Nur lesend, ohne Netzabruf."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from portman_v10.application.optimization_comparison import market_symbol
from portman_v10.domain.rational import RationalAmount

CACHE_NAME = "market_cache.sqlite"


class CachedCloses:
    """Kontextmanager; ohne Cachedatei liefert jede Abfrage None (der Cache würde sonst leer angelegt).

    Der Cache nennt alle Kurse in Stücken seines letzten Tages; ``splits`` rechnet sie auf die Stücke von ``units_on`` um."""

    def __init__(self, folder: Path, splits):
        self._path, self._splits = Path(folder) / CACHE_NAME, splits
        self._cache = self._context = self._db = None
        self._ends: dict[str, date | None] = {}
        self._rates: dict[tuple[date, date], dict] = {}

    def __enter__(self):
        if self._path.exists():
            from portman_v10.infrastructure.market_cache import MarketDataCache
            self._cache = MarketDataCache(self._path)
            self._context = self._cache.connection()
            self._db = self._context.__enter__()
        return self

    def __exit__(self, *failure):
        if self._context is not None:
            self._context.__exit__(*failure)

    def _between(self, instrument, start: date, end: date, units_on: date, newest: bool):
        symbol = market_symbol(instrument) if self._db is not None else None
        if not symbol:
            return None
        if symbol not in self._ends:
            found = self._db.execute("SELECT MAX(day) FROM observations WHERE kind='price' AND instrument=? AND provider='yahoo' "
                                     "AND basis='close'", (symbol,)).fetchone()[0]
            self._ends[symbol] = date.fromisoformat(found) if found else None
        if self._ends[symbol] is None:
            return None
        try:
            rows = self._cache.eur_series(symbol, start, end, basis="close", _db=self._db, _rates=self._rates.setdefault((start, end), {}))
        except ValueError:             # keine gültige Kennung oder mehrere Währungen im Cache
            return None
        row = next((row for row in (reversed(rows) if newest else rows) if row["value"] is not None), None)
        if row is None:
            return None
        value = self._splits.adjust(instrument.instrument_id, RationalAmount.from_decimal(format(row["value"], "f")),
                                    self._ends[symbol], units_on)
        return (date.fromisoformat(row["day"]), value) if value is not None else None

    def adjusted(self, instrument, start: date, end: date) -> list[tuple[date, Decimal]]:
        """Alle Schlusskurse des Zeitraums, um Splits und Ausschüttungen bereinigt (Maßstab des letzten Cachetags)."""
        symbol = market_symbol(instrument) if self._db is not None else None
        if not symbol:
            return []
        try:
            rows = self._cache.eur_series(symbol, start, end, _db=self._db, _rates=self._rates.setdefault((start, end), {}))
        except ValueError:             # keine gültige Kennung oder mehrere Währungen im Cache
            return []
        return [(date.fromisoformat(row["day"]), row["value"]) for row in rows if row["value"] is not None]

    def last(self, instrument, until: date, days: int, units_on: date) -> tuple[date, RationalAmount] | None:
        """Letzter Schlusskurs bis ``until``, höchstens ``days`` Tage davor."""
        return self._between(instrument, until - timedelta(days=days), until, units_on, True)

    def first(self, instrument, since: date, days: int, units_on: date) -> tuple[date, RationalAmount] | None:
        """Erster Schlusskurs ab ``since``, höchstens ``days`` Tage danach."""
        return self._between(instrument, since, since + timedelta(days=days), units_on, False)


__all__ = ["CACHE_NAME", "CachedCloses"]
