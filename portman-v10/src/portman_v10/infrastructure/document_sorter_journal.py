"""Dauerhafte Inhaltskennungen abgeschlossener Kopien, getrennt von der Kontodatenbank."""
from contextlib import closing
from pathlib import Path
import sqlite3


class SqliteCopyJournal:
    filename = ".portman-sortierer.sqlite"

    def _path(self, root: Path):
        path = root/self.filename
        if path.is_symlink() or (hasattr(path,"is_junction") and path.is_junction()):
            raise ValueError("Das Kopierprotokoll darf keine Verknüpfung sein.")
        return path

    def lookup(self, root: Path, digest: str):
        path = self._path(root)
        if not path.exists():
            return ()
        try:
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5)) as connection:
                return tuple(Path(row[0]) for row in connection.execute("SELECT relative_path FROM completed_copies WHERE digest=? ORDER BY relative_path",(digest,)))
        except sqlite3.Error as failure:
            raise ValueError("Das Kopierprotokoll ist nicht lesbar. Zielarchiv und Zugriffsrechte prüfen.") from failure

    def snapshot(self, root: Path):
        path = self._path(root)
        if not path.exists():
            return {}
        try:
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5)) as connection:
                result = {}
                for digest,relative in connection.execute("SELECT digest,relative_path FROM completed_copies"):
                    result.setdefault(digest,[]).append(Path(relative))
                return result
        except sqlite3.Error as failure:
            raise ValueError("Das Kopierprotokoll ist nicht lesbar.") from failure

    def record(self, root: Path, digest: str, relative_path: Path):
        path = self._path(root)
        try:
            with closing(sqlite3.connect(path,timeout=5)) as connection, connection:
                connection.execute("CREATE TABLE IF NOT EXISTS completed_copies (digest TEXT NOT NULL, relative_path TEXT NOT NULL, PRIMARY KEY(digest,relative_path))")
                connection.execute("INSERT OR IGNORE INTO completed_copies(digest,relative_path) VALUES (?,?)",(digest,relative_path.as_posix()))
        except sqlite3.Error as failure:
            raise ValueError("PDF-Kopie vorhanden, aber das Kopierprotokoll konnte nicht gespeichert werden. Zugriffsrechte prüfen.") from failure
