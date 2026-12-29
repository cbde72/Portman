"""Zugangsdaten für Onlinebanken auf dem Portman-Server (V10-406).

Linux bietet einem Dienst keinen Windows-Anmeldeinformationsspeicher. Die Datei liegt neben dem Profil, also weder in der
Datenbank noch in der Portman-Sicherung oder im Server-Abgleich, und ist nur für den Dienstbenutzer lesbar. Sie ist nicht
verschlüsselt: Ein Schlüssel müsste auf demselben Server liegen und schützte nicht vor dessen Verwalter."""
from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Lock

from .windows_credentials import CredentialStoreError, WindowsBankCredentialStore

FOLDER = "zugangsdaten"
FILE_NAME = "onlinebanking.json"


class FileBankCredentialStore:
    available = True
    can_reveal = False   # die Seite ist im Heimnetz erreichbar: gespeicherte PINs verlassen den Server nie

    def __init__(self, profile: str | Path):
        self.path = Path(profile).resolve().parent / FOLDER / FILE_NAME
        self._lock = Lock()

    @staticmethod
    def _fields(provider: str) -> tuple[str, ...]:
        try:
            return WindowsBankCredentialStore.PROVIDERS[provider][1]
        except KeyError:
            raise CredentialStoreError("Diese Bank wird nicht unterstützt.") from None

    @staticmethod
    def _valid(values, fields) -> bool:
        return isinstance(values, dict) and set(values) == set(fields) and all(isinstance(value, str) and value for value in values.values())

    def _read(self) -> dict:
        try:
            with self.path.open("rb") as stream:
                if os.name != "nt" and os.fstat(stream.fileno()).st_mode & 0o077:
                    raise CredentialStoreError("Die gespeicherten Zugangsdaten sind für andere Benutzer lesbar und werden nicht verwendet.")
                data = json.loads(stream.read().decode("utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            raise CredentialStoreError("Die gespeicherten Zugangsdaten sind nicht lesbar.") from None
        if not isinstance(data, dict):
            raise CredentialStoreError("Die gespeicherten Zugangsdaten sind nicht lesbar.")
        return data

    def _write(self, data: dict) -> None:
        temporary = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            temporary.unlink(missing_ok=True)
            with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except OSError:
            temporary.unlink(missing_ok=True)
            raise CredentialStoreError("Die Zugangsdaten konnten auf dem Server nicht gespeichert werden.") from None

    def has(self, provider: str) -> bool:
        self._fields(provider)
        return provider in self._read()

    def load(self, provider: str) -> dict[str, str]:
        fields, values = self._fields(provider), self._read().get(provider)
        if values is None:
            return {}
        if not self._valid(values, fields):
            raise CredentialStoreError("Der gespeicherte Anmeldedatensatz ist ungültig. Bitte neu eingeben und speichern.")
        return dict(values)

    def save(self, provider: str, values: dict[str, str]) -> None:
        if not self._valid(values, self._fields(provider)):
            raise CredentialStoreError("Bitte alle Zugangsdaten für die ausgewählte Bank vollständig eingeben.")
        with self._lock:
            self._write(self._read() | {provider: dict(values)})

    def delete(self, provider: str) -> None:
        self._fields(provider)
        with self._lock:
            data = self._read()
            if data.pop(provider, None) is not None:
                self._write(data)

    def load_v09(self, _provider, _directory):
        raise CredentialStoreError("Vorhandene Bankzugänge lassen sich nur unter Windows übernehmen.")


__all__ = ["FileBankCredentialStore"]
