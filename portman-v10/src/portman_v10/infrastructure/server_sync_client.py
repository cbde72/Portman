"""Übertragung des Profils vom PC zum Portman-Server (V10-404).

Gesendet werden nur Dateien, die dem Server fehlen, und von Datenbanken nur die geänderten Blöcke. Das eigene Profil wird nur gelesen. Verbunden wird ausschließlich mit
Adressen im Heimnetz. Das Kennwort liegt nur im Arbeitsspeicher, auf Wunsch zusätzlich im
geschützten Windows-Speicher; dort gilt es nur für die Adresse, mit der es gespeichert wurde."""
from __future__ import annotations

import base64
import http.client
import ipaddress
import json
import logging
import os
import shutil
import socket
import ssl
import tempfile
import time
import zlib
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import urlsplit
from uuid import uuid4

from portman_v10.application.server_sync import (AREAS, BATCH_BYTES, BLOCK_BYTES, DATABASE, GROUPS, MAX_BATCH_SEGMENTS, MAX_ITEMS, RESULTS, SETTINGS, SyncArea,
                                                 SyncComparison, SyncDetails, SyncDifference, SyncError, SyncItem, SyncJob, SyncSide, checked_groups,
                                                 compare_entries, foreign_changes, group_of, is_local)
from portman_v10.infrastructure import server_sync_details, server_sync_profile as profile
from portman_v10.infrastructure.last_change import last_setting
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.infrastructure.windows_credentials import CredentialStoreError, WindowsServerCredentialStore

logger = logging.getLogger("portman_v10.server_sync")
USER = "portman"
PATH = "/neu/server-abgleich/empfang"
JOB_SECONDS = 15 * 60
RESTART_SECONDS = 10 * 60
MAX_ANSWER = 64 * 1024 * 1024
TEMP_PREFIX = "abgleich-arbeit-"


def checked_address(text: str) -> str:
    """„192.0.2.5“ oder „https://portman“ → „https://…“; nur Heimnetz, http nur auf dem eigenen Rechner (Test)."""
    value = text.strip().rstrip("/")
    if not value:
        raise SyncError("Bitte die Adresse des Servers eingeben.")
    try:
        parsed = urlsplit(value if "://" in value else f"https://{value}")
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise SyncError("Die Adresse des Servers ist ungültig.") from None
    if not host or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/neu"):
        raise SyncError("Bitte nur die Adresse des Servers eingeben, zum Beispiel https://192.168.1.50.")
    local = host in {"127.0.0.1", "localhost"}
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        raise SyncError("Die Verbindung zum Server muss verschlüsselt sein (https).")
    return f"{parsed.scheme}://{f'[{host}]' if ':' in host else host}{f':{port}' if port else ''}"


def _home_address(host: str, port: int) -> str:
    """Löst den Namen einmal auf; verbunden wird genau mit dieser geprüften Adresse."""
    try:
        found = [item[4][0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    except OSError:
        raise SyncError("Der Server wurde nicht gefunden. Bitte die Adresse prüfen.") from None
    addresses = [ipaddress.ip_address(item.split("%")[0]) for item in found]
    if not addresses or any(not item.is_private or item.is_unspecified or item.is_multicast for item in addresses):
        raise SyncError("Übertragen wird nur an einen Server im eigenen Heimnetz.")
    return found[0]


class ServerConnection:
    def __init__(self, address: str, password: str, certificate: str = ""):
        parsed = urlsplit(address)
        self.host, self.secure = parsed.hostname, parsed.scheme == "https"
        self.port = parsed.port or (443 if self.secure else 80)
        self.origin, self.authority = address, parsed.netloc
        self._login = "Basic " + base64.b64encode(f"{USER}:{password}".encode()).decode("ascii")
        self._cookie, self._token = "", ""
        self._target = _home_address(self.host, self.port)
        if certificate.strip():
            try:
                self._context = ssl.create_default_context(cadata=certificate.strip() + "\n")
            except (ssl.SSLError, ValueError):
                raise SyncError("Das hinterlegte Zertifikat ist ungültig.") from None
        else:
            # Der Server stellt sein Zertifikat selbst aus; ohne hinterlegtes Zertifikat ist nur die Leitung verschlüsselt.
            self._context = ssl.create_default_context()
            self._context.check_hostname, self._context.verify_mode = False, ssl.CERT_NONE

    def _request(self, method: str, path: str, body: bytes | None = None, kind: str = "", timeout: float = 120.0) -> dict:
        connection = http.client.HTTPConnection(self._target, self.port, timeout=timeout)
        try:
            connection.connect()
            if self.secure:
                connection.sock = self._context.wrap_socket(connection.sock, server_hostname=self.host)
            headers = {"Host": self.authority, "Authorization": self._login, "Accept": "application/json", "Origin": self.origin}
            if self._cookie:
                headers["Cookie"] = self._cookie
            if kind:
                headers["Content-Type"] = kind
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            content = response.read(MAX_ANSWER + 1)
            cookies = response.headers.get_all("Set-Cookie") or []
        except ssl.SSLCertVerificationError:
            raise SyncError("Das Zertifikat des Servers passt nicht zum hinterlegten. Es wurde nichts gesendet.") from None
        except (OSError, http.client.HTTPException):
            raise ConnectionError("Der Server antwortet nicht.") from None
        finally:
            connection.close()
        if response.status == 401:
            raise SyncError("Das Kennwort des Servers stimmt nicht.")
        if response.status == 404:
            raise SyncError("Der Server kennt den Abgleich noch nicht. Bitte dort zuerst portman-aktualisieren ausführen.")
        if response.status in (502, 503, 504):
            raise ConnectionError("Der Server startet gerade.")
        try:
            answer = json.loads(content)
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise SyncError("Der Server hat unerwartet geantwortet.")
        if response.status != 200:
            raise SyncError(str(answer.get("fehler") or "Der Server hat den Abgleich abgelehnt.")[:300])
        for cookie in cookies:
            if cookie.startswith("session="):
                self._cookie = cookie.split(";", 1)[0]
        self._token = str(answer.pop("csrf_token", "") or self._token)
        return answer

    def get(self, action: str, timeout: float = 120.0) -> dict:
        return self._request("GET", f"{PATH}/{action}", timeout=timeout)

    def post(self, action: str, fields: dict[str, str], payload: bytes = b"") -> dict:
        boundary = f"portman-{uuid4().hex}"
        lines = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
                 for name, value in {"_csrf_token": self._token, **fields}.items()]
        lines += [f'--{boundary}\r\nContent-Disposition: form-data; name="daten"; filename="daten"\r\n'
                  "Content-Type: application/octet-stream\r\n\r\n".encode(), payload, f"\r\n--{boundary}--\r\n".encode()]
        return self._request("POST", f"{PATH}/{action}", b"".join(lines), f"multipart/form-data; boundary={boundary}", timeout=600.0)


class ServerSyncClient:
    def __init__(self, data_dir: Path, commit: str, code: str = "", credentials=None):
        self.credentials = credentials or WindowsServerCredentialStore(data_dir)
        self.data_dir, self.commit, self.code = data_dir, commit, code
        self.store = SQLiteStore(data_dir / DATABASE)
        self._lock = Lock()
        self._job: SyncJob | None = None
        self._started = 0.0
        self._connection: ServerConnection | None = None
        self._key = ""

    # Einstellungen ------------------------------------------------------------------------------------------------
    def settings(self) -> dict[str, str]:
        try:
            raw = json.loads((self.data_dir / SETTINGS).read_text(encoding="utf-8"))
            return {name: str(raw.get(name) or "") for name in ("adresse", "zertifikat")}
        except (OSError, ValueError, AttributeError):
            return {"adresse": "", "zertifikat": ""}

    @property
    def can_remember(self) -> bool:
        return self.credentials.available

    def _saved_password(self, address: str) -> str:
        try:
            saved = self.credentials.load("server") if self.can_remember else {}
        except CredentialStoreError:
            return ""
        return saved.get("pin", "") if saved.get("address") == address else ""

    def remembers_password(self) -> bool:
        address = self.settings()["adresse"]
        return bool(address and self._saved_password(address))

    def _keep_password(self, address: str, password: str, remember: bool) -> None:
        if not self.can_remember:
            return
        try:
            if remember:
                self.credentials.save("server", {"username": USER, "pin": password, "address": address})
            else:
                self.credentials.delete("server")
        except CredentialStoreError as error:
            raise SyncError(str(error)) from None

    def groups(self) -> frozenset[str]:
        """Zuletzt gewählte Teile; ohne gespeicherte Auswahl alle."""
        try:
            return checked_groups(json.loads((self.data_dir / SETTINGS).read_text(encoding="utf-8"))["auswahl"])
        except (OSError, ValueError, KeyError, TypeError, SyncError):
            return frozenset(GROUPS)

    def _save_settings(self, address: str, certificate: str, groups: frozenset[str]) -> None:
        temporary = self.data_dir / f"{SETTINGS}.tmp"
        temporary.write_text(json.dumps({"adresse": address, "zertifikat": certificate, "auswahl": sorted(groups)}, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.data_dir / SETTINGS)

    # Ablauf -------------------------------------------------------------------------------------------------------
    def job(self, job_id: str | None = None) -> SyncJob | None:
        with self._lock:
            job = self._job
            if job is not None and not job.running and job.phase == "bereit" and time.monotonic() - self._started > JOB_SECONDS:
                job.phase, job.text, self._connection = "fehler", "Der Vergleich ist abgelaufen. Bitte neu vergleichen.", None
            return job if job is None or job_id in (None, job.id) else None

    def compare(self, address: str, password: str, certificate: str = "", remember: bool = False) -> SyncJob:
        """Ohne eingegebenes Kennwort gilt das gemerkte; ``remember=False`` entfernt es aus dem Windows-Speicher."""
        address = checked_address(address)
        password = password or self._saved_password(address)
        if not password:
            raise SyncError("Bitte das Kennwort des Servers eingeben.")
        with self._lock:
            if self._job is not None and self._job.running:
                raise SyncError("Es läuft schon ein Abgleich.")
            job = self._job = SyncJob(uuid4().hex, address, verified=bool(certificate.strip()))
            self._started, self._connection = time.monotonic(), None
        self._save_settings(address, certificate.strip(), self.groups())   # Eingaben bleiben auch nach einem Fehlversuch
        Thread(target=self._guard, args=(job, lambda: self._compare(job, password, certificate.strip(), remember)), name="portman-v10-abgleich", daemon=True).start()
        return job

    def transfer(self, job_id: str, groups=GROUPS) -> SyncJob:
        groups = checked_groups(groups)
        job = self.job(job_id)
        with self._lock:
            if job is None or job.phase != "bereit" or self._connection is None:
                raise SyncError("Bitte die Stände zuerst neu vergleichen.")
            if job.comparison.server_newer:
                raise SyncError("Der Server hat neuere Daten als dieser PC. Die Übertragung ist gesperrt, weil sie dort verloren gingen.")
            if "einstellungen" in groups and job.comparison.settings_newer:
                raise SyncError("Auf dem Server wurden Einstellungen geändert, die dieser PC nicht kennt. Gesperrt ist nur dieser Teil; bitte „Einstellungen“ abwählen.")
            # Die Sperre ist keine Abwahl durch den Nutzer: „Einstellungen“ bleibt für das nächste Mal vorgewählt.
            kept = self.groups() & {"einstellungen"} if job.comparison.settings_newer else frozenset()
            self._save_settings(job.address, self.settings()["zertifikat"], groups | kept)
            job.phase, job.text = "uebertragen", "Kopie der Daten wird erstellt"
        Thread(target=self._guard, args=(job, lambda: self._transfer(job, groups)), name="portman-v10-abgleich", daemon=True).start()
        return job

    def _guard(self, job: SyncJob, work) -> None:
        try:
            work()
        except (SyncError, ConnectionError) as error:
            job.phase, job.text = "fehler", str(error)
        except Exception:
            logger.exception("Server-Abgleich fehlgeschlagen")
            job.phase, job.text = "fehler", "Der Abgleich ist fehlgeschlagen. Einzelheiten stehen im Protokoll."
        finally:
            if job.phase != "bereit":
                self._connection = None

    def _compare(self, job: SyncJob, password: str, certificate: str, remember: bool) -> None:
        connection = ServerConnection(job.address, password, certificate)
        answer = connection.get("status")
        try:
            server, last = SyncSide(**answer["seite"]), answer.get("letzter") or {}
            foreign, supported, key = foreign_changes(answer["aenderungen"], profile.change_rows(self.store)), int(answer["schema"]), str(answer["stand"])
        except (KeyError, TypeError, ValueError):
            raise SyncError("Der Server hat unerwartet geantwortet.") from None
        own = profile.side(self.store, self.commit)
        settings = self._server_settings(answer)
        if own.schema > supported:
            raise SyncError("Das Programm auf dem Server ist älter als deine Daten. Bitte dort zuerst portman-aktualisieren ausführen.")
        self._keep_password(job.address, password, remember)   # erst jetzt steht fest, dass es stimmt
        job.text = "Unterschiede werden zusammengestellt"
        job.comparison = SyncComparison(own, server, foreign, self._sizes(), bool(self.code) and answer.get("rechencode") == self.code,
                                        last.get("phase"), last.get("am"), self._details(connection, answer.get("einzelheiten")), settings)
        self._connection, self._key = connection, key
        job.phase, job.text = "bereit", "Vergleich fertig"

    def _server_settings(self, answer) -> tuple[str, ...] | None:
        """V10-507: nur auf dem Server geänderte Einstellungsdateien, soweit sie von denen des PCs abweichen."""
        found = answer.get("eigene_einstellungen")
        if found is None:
            return None
        own = last_setting(self.data_dir)
        try:
            if found["stempel"] and own and own[0].isoformat() == found["stempel"]:
                return ()   # dieselbe, vom PC übernommene Fassung
            there, here = (answer.get("einzelheiten") or {}).get("einstellungen"), server_sync_details.settings_inventory(self.data_dir)
            return tuple(sorted(str(name) for name in found["dateien"] if there is None or there.get(name) != here.get(name)))
        except (AttributeError, KeyError, TypeError):
            raise SyncError("Der Server hat unerwartet geantwortet.") from None

    def _details(self, connection: ServerConnection, server) -> SyncDetails | None:
        """V10-438: Abweichungen je Bereich; None, wenn das Programm auf dem Server sie noch nicht liefert."""
        if server is None:
            return None
        own = server_sync_details.inventory(self.store)
        try:
            found = {area: compare_entries(own["bereiche"][area], server["bereiche"][area]) for area in AREAS}
            settings = tuple(sorted({name for name, _value in set(own["einstellungen"].items()) ^ set(server["einstellungen"].items())}))
            shown = {area: tuple(keys[:MAX_ITEMS] for keys in groups) for area, groups in found.items()}
            mine = server_sync_details.items(self.store, {area: [*new, *changed] for area, (new, changed, _gone) in shown.items()})
            wanted = {area: [*changed, *gone] for area, (_new, changed, gone) in shown.items() if changed or gone}
            answer = connection.post("einzelheiten", {}, json.dumps(wanted).encode())["eintraege"] if wanted else {}
            theirs = {area: {key: SyncItem(**item) for key, item in entries.items()} for area, entries in answer.items()}
            areas = tuple(SyncArea(
                area, len(own["bereiche"][area]), len(server["bereiche"][area]), *(len(keys) for keys in found[area]),
                tuple(SyncDifference(state, mine[area].get(key), theirs.get(area, {}).get(key))
                      for state, keys in zip(("new", "changed", "gone"), shown[area]) for key in keys)) for area in AREAS)
        except (AttributeError, KeyError, TypeError, ValueError):
            raise SyncError("Der Server hat unerwartet geantwortet.") from None
        missing = found["document"][0]
        return SyncDetails(areas, settings, len(missing), server_sync_details.missing_document_bytes(self.store, missing))

    def _transfer(self, job: SyncJob, groups: frozenset[str]) -> None:
        connection = self._connection
        for rest in self.data_dir.parent.glob(f"{TEMP_PREFIX}*"):   # nur eigene Reste eines abgebrochenen Abgleichs
            shutil.rmtree(rest, ignore_errors=True)
        with tempfile.TemporaryDirectory(dir=self.data_dir.parent, prefix=TEMP_PREFIX, ignore_cleanup_errors=True) as work:
            files = self._files(Path(work), groups, same_program=job.comparison.same_code)
            manifest = {name: [profile.file_hash(path), path.stat().st_size] for name, path in files.items()}
            answer = connection.post("beginn", {"stand": self._key, "auswahl": json.dumps(sorted(groups))}, json.dumps(manifest).encode())
            missing = [name for name in answer.get("fehlt", ()) if name in files]
            sync_id = str(answer.get("id", ""))
            blocks = answer.get("bloecke") or {}
            ranges = [(name, files[name], *part) for name in missing for part in self._changed(files[name], manifest[name][1], blocks.get(name))]
            job.total_bytes, job.text = sum(length for *_, length in ranges), "Geänderte Daten werden übertragen"
            for segments, data in self._batches(ranges):
                connection.post("teil", {"id": sync_id, "teile": json.dumps(segments)}, zlib.compress(data, 1))
                job.done_bytes += len(data)
            connection.post("abschluss", {"id": sync_id})
        job.phase, job.text = "warten", "Der Server prüft die Daten"
        self._wait(job, connection, sync_id)

    def _sizes(self) -> tuple[tuple[str, int], ...]:
        sizes = dict.fromkeys(GROUPS, 0)
        for path in self.data_dir.rglob("*"):
            name = path.relative_to(self.data_dir).as_posix()
            if not is_local(name) and group_of(name) and path.is_file():
                sizes[group_of(name)] += path.stat().st_size
        return tuple(sizes.items())

    def _files(self, work: Path, groups: frozenset[str], *, same_program: bool) -> dict[str, Path]:
        """Name → Quelle. Die Datenbank zuerst, damit jeder darin genannte Beleg danach vorhanden ist."""
        files = {}
        profile.copy_database(self.data_dir / DATABASE, work / DATABASE)
        files[DATABASE] = work / DATABASE
        for path in sorted(path for path in self.data_dir.rglob("*") if path.is_file() and not path.is_symlink()):
            name = path.relative_to(self.data_dir).as_posix()
            # Vorberechnete Ergebnisse gelten nur für denselben Rechencode; sonst rechnet der Server selbst.
            if name == DATABASE or is_local(name) or group_of(name) not in groups or (name == RESULTS and not same_program):
                continue
            if path.suffix == ".sqlite":
                copy = work / f"{len(files)}.sqlite"
                profile.copy_database(path, copy)
                files[name] = copy
            else:
                files[name] = path
        return files

    @staticmethod
    def _changed(path: Path, size: int, known: list[str] | None) -> list[tuple[int, int]]:
        """Zu sendende Abschnitte (Position, Länge); ohne Fassung auf dem Server die ganze Datei."""
        if known is None:
            return [(0, size)]
        parts: list[tuple[int, int]] = []
        for index, value in enumerate(profile.block_hashes(path)):
            if index < len(known) and known[index] == value:
                continue
            offset = index * BLOCK_BYTES
            length = min(BLOCK_BYTES, size - offset)
            if parts and sum(parts[-1]) == offset:
                parts[-1] = (parts[-1][0], parts[-1][1] + length)
            else:
                parts.append((offset, length))
        return parts

    @staticmethod
    def _batches(ranges):
        """Bündelt Abschnitte (Name, Datei, Position, Länge) zu Paketen begrenzter Größe."""
        segments, data = [], bytearray()
        for name, path, offset, length in ranges:
            size = offset + length
            with path.open("rb") as stream:
                stream.seek(offset)
                while offset < size:
                    if len(data) >= BATCH_BYTES or len(segments) >= MAX_BATCH_SEGMENTS:
                        yield segments, bytes(data)
                        segments, data = [], bytearray()
                    block = stream.read(min(BATCH_BYTES - len(data), size - offset))
                    if not block:
                        raise SyncError("Eine Datei hat sich während der Übertragung geändert. Bitte neu beginnen.")
                    segments.append([name, offset, len(block)])
                    data += block
                    offset += len(block)
        if segments:
            yield segments, bytes(data)

    def _wait(self, job: SyncJob, connection: ServerConnection, sync_id: str) -> None:
        end = time.monotonic() + RESTART_SECONDS
        while time.monotonic() < end:
            time.sleep(2)
            try:
                answer = connection.get("fortschritt", timeout=30.0)
            except ConnectionError:
                job.text = "Der Server startet mit den neuen Daten"
                continue
            last = answer.get("letzter") or {}
            if last.get("id") == sync_id and last.get("phase") == "bestaetigt":
                job.phase, job.text = "fertig", "Der Server hat jetzt denselben Stand wie dieser PC."
                return
            if last.get("id") == sync_id and last.get("phase") == "zurueck":
                raise SyncError("Der Server startete mit den neuen Daten nicht und nutzt wieder die bisherigen.")
            if answer.get("id") == sync_id and answer.get("phase") == "fehler":
                raise SyncError(str(answer.get("text"))[:300])
            job.text = str(answer.get("text") or "Der Server startet mit den neuen Daten")[:200]
        raise SyncError("Der Server hat den Abgleich nicht bestätigt. Bitte die Portman-Seite des Servers öffnen und prüfen.")


__all__ = ["ServerConnection", "ServerSyncClient", "checked_address"]
