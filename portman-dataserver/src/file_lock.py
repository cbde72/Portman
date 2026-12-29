"""Sperre für Dateien, die Dienst und Server als getrennte Prozesse lesen, ändern und zurückschreiben."""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path

STALE_SECONDS = 60
_pause = time.sleep


@contextmanager
def exclusive(lock: Path):
    lock.parent.mkdir(parents=True, exist_ok=True)
    for _attempt in range(200):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except (FileExistsError, PermissionError):
            try:
                if time.time() - lock.stat().st_mtime > STALE_SECONDS:     # Rest eines abgebrochenen Laufs
                    lock.unlink()
            except OSError:
                pass
            _pause(0.05)
    else:
        raise OSError(f"{lock.name} ist gesperrt.")
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)
