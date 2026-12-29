"""Zugangsdaten für Onlinebanken im Windows-Anmeldeinformationsspeicher."""
import ctypes
from ctypes import wintypes
import json
import os
from hashlib import sha256
from pathlib import Path


class CredentialStoreError(ValueError):
    """Fehler beim sicheren Lesen, Speichern oder Entfernen eines Windows-Credentials."""


class _WindowsCredential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
    ]


class WindowsBankCredentialStore:
    """Generische Credentials, verschlüsselt von Windows für den angemeldeten Benutzer.

    Diese Klasse legt Zugangsdaten ausschließlich in der Windows Credential API ab. Sie greift
    nie auf Datenbank, Projektdateien oder Umgebungsvariablen zu.
    """

    can_reveal = True
    PROVIDERS = {
        "ing": ("PortmanV10/Onlinebanking/ING", ("username", "pin", "product_id")),
        "baader": ("PortmanV10/Onlinebanking/Baader", ("username", "pin", "product_id")),
        "renault": ("PortmanV10/Onlinebanking/Renault", ("username", "pin", "product_id")),
        "comdirect": ("PortmanV10/Onlinebanking/comdirect", ("username", "pin", "client_id", "client_secret")),
        "milesandmore": ("PortmanV10/Onlinebanking/MilesAndMore", ("username", "pin", "product_id", "tan_medium")),
        "fnz": ("PortmanV10/Onlinebanking/FNZ", ("username", "pin")),
    }
    _ERROR_NOT_FOUND = 1168
    _CRED_TYPE_GENERIC = 1
    _CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self, profile=None):
        self.scope = sha256(str(Path(profile).resolve()).casefold().encode('utf-8')).hexdigest()[:24] if profile else None

    @property
    def available(self) -> bool:
        return os.name == "nt"

    @classmethod
    def _api(cls):
        if os.name != "nt":
            raise CredentialStoreError("Der Windows-Anmeldeinformationsspeicher ist auf diesem System nicht verfügbar.")
        api = ctypes.WinDLL("advapi32", use_last_error=True)
        api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.POINTER(ctypes.POINTER(_WindowsCredential))]
        api.CredReadW.restype = wintypes.BOOL
        api.CredWriteW.argtypes = [ctypes.POINTER(_WindowsCredential), wintypes.DWORD]
        api.CredWriteW.restype = wintypes.BOOL
        api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        api.CredDeleteW.restype = wintypes.BOOL
        api.CredFree.argtypes = [ctypes.c_void_p]
        api.CredFree.restype = None
        return api

    def _provider(self, provider: str):
        try:
            target,fields = self.PROVIDERS[provider]
            return (target+'/'+self.scope if self.scope else target),fields
        except KeyError:
            raise CredentialStoreError("Diese Bank wird nicht unterstützt.") from None

    def has(self, provider: str) -> bool:
        if not self.available:
            return False
        target, _fields = self._provider(provider)
        api = self._api()
        pointer = ctypes.POINTER(_WindowsCredential)()
        if api.CredReadW(target, self._CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
            api.CredFree(pointer)
            return True
        if ctypes.get_last_error() == self._ERROR_NOT_FOUND:
            return False
        raise CredentialStoreError("Windows konnte den gespeicherten Anmeldedatensatz nicht prüfen.")

    def load(self, provider: str) -> dict[str, str]:
        target, fields = self._provider(provider)
        return self._load_target(target,fields)

    def load_v09(self, provider, directory):
        if not directory or not Path(directory).is_dir():
            raise CredentialStoreError('Bitte das vorhandene V09-Banking-Verzeichnis angeben.')
        _,fields = self._provider(provider)
        bank = {'ing':'ING','baader':'Baader','comdirect':'comdirect','renault':'Renault'}.get(provider)
        if bank is None:
            return {}  # diese Bank gab es in V09 nicht
        scope = sha256(str(Path(directory).resolve()).casefold().encode('utf-8')).hexdigest()[:24]
        old_fields = tuple('user' if field=='username' else field for field in fields)
        values = self._load_target('Portman/'+bank+'/'+scope,old_fields)
        return {('username' if key=='user' else key):value for key,value in values.items()}

    def _load_target(self, target, fields):
        api = self._api()
        pointer = ctypes.POINTER(_WindowsCredential)()
        if not api.CredReadW(target, self._CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
            if ctypes.get_last_error() == self._ERROR_NOT_FOUND:
                return {}
            raise CredentialStoreError("Windows konnte die gespeicherten Zugangsdaten nicht lesen.")
        try:
            raw = ctypes.string_at(pointer.contents.CredentialBlob, pointer.contents.CredentialBlobSize)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict) or set(data) != set(fields) or not all(
                    isinstance(data.get(field), str) and data[field] for field in fields):
                raise ValueError
            return data
        except (ValueError, UnicodeError, TypeError):
            raise CredentialStoreError("Der gespeicherte Anmeldedatensatz ist ungültig. Bitte neu eingeben und speichern.") from None
        finally:
            api.CredFree(pointer)

    def save(self, provider: str, values: dict[str, str]) -> None:
        target, fields = self._provider(provider)
        if not isinstance(values, dict) or set(values) != set(fields) or not all(
                isinstance(values.get(field), str) and values[field] for field in fields):
            raise CredentialStoreError("Bitte alle Zugangsdaten für die ausgewählte Bank vollständig eingeben.")
        raw = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > 2560:
            raise CredentialStoreError("Die Zugangsdaten sind zu lang für den Windows-Anmeldeinformationsspeicher.")
        api = self._api()
        buffer = ctypes.create_string_buffer(raw)
        credential = _WindowsCredential()
        credential.Type = self._CRED_TYPE_GENERIC
        credential.TargetName = target
        credential.Comment = f"Portman V10: {provider} Onlinebanking"
        credential.UserName = values["username"]
        credential.Persist = self._CRED_PERSIST_LOCAL_MACHINE
        credential.CredentialBlobSize = len(raw)
        credential.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
        try:
            if not api.CredWriteW(ctypes.byref(credential), 0):
                raise CredentialStoreError("Windows konnte die Zugangsdaten nicht speichern. Der Onlineabruf wurde nicht gestartet.")
        finally:
            ctypes.memset(buffer, 0, len(raw))

    def delete(self, provider: str) -> None:
        target, _fields = self._provider(provider)
        api = self._api()
        if not api.CredDeleteW(target, self._CRED_TYPE_GENERIC, 0) and ctypes.get_last_error() != self._ERROR_NOT_FOUND:
            raise CredentialStoreError("Windows konnte die gespeicherten Zugangsdaten nicht löschen.")


class WindowsServerCredentialStore(WindowsBankCredentialStore):
    """Kennwort des Portman-Servers (V10-404), zusammen mit der Adresse, für die es gilt."""

    PROVIDERS = {"server": ("PortmanV10/Server", ("username", "pin", "address"))}
