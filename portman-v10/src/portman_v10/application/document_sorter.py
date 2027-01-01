"""Vorschau und nicht überschreibende Kopien eines lokalen PDF-Archivs."""
from dataclasses import dataclass, replace
from hashlib import sha256
import os
import errno
from pathlib import Path
import re
from threading import Event
from time import time_ns
from typing import Iterator, Protocol


@dataclass(frozen=True)
class DocumentAssignment:
    bank: str = ""
    document_type: str = ""
    year: str = ""
    note: str = ""

    @property
    def complete(self):
        return bool(self.bank.strip() and self.document_type.strip() and re.fullmatch(r"(?:19|20|21)\d{2}", self.year))


@dataclass(frozen=True)
class SortDocument:
    source: Path
    digest: str
    assignment: DocumentAssignment


@dataclass(frozen=True)
class CopyResult:
    status: str
    target: Path | None
    message: str = ""


@dataclass(frozen=True)
class DuplicateDocument:
    source: Path
    digest: str
    reference: Path
    archived: bool = False


@dataclass(frozen=True)
class ScanResult:
    source: Path
    document: SortDocument | None = None
    error: str = ""
    duplicate: DuplicateDocument | None = None


class DocumentClassifier(Protocol):
    def classify(self, path: Path) -> DocumentAssignment: ...
    def read_text(self, path: Path) -> str: ...


class CopyJournal(Protocol):
    def lookup(self, root: Path, digest: str) -> tuple[Path, ...]: ...
    def record(self, root: Path, digest: str, relative_path: Path) -> None: ...


class SortCancelled(Exception):
    pass


def file_digest(path: Path, cancel: Event | None = None):
    digest = sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024*1024):
            if cancel and cancel.is_set():
                raise SortCancelled()
            digest.update(chunk)
    return digest.hexdigest()


def folder_component(value: str):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value.strip()).rstrip(". ")[:100].rstrip(". ")
    if not value or value in {".", ".."}:
        raise ValueError("Bank und Dokumenttyp benötigen gültige Ordnernamen.")
    if value.split(".",1)[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1,10)), *(f"LPT{i}" for i in range(1,10))}:
        value = "_"+value
    return value


def _linked(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


# Dateizeiten sind je nach Datenträger nur auf bis zu zwei Sekunden genau (FAT): Eine gerade erst geänderte Datei kann sich bei
# gleicher Größe noch einmal ändern, ohne dass die Zeit es zeigt. Ihre Prüfsumme wird deshalb nicht gemerkt.
SETTLED_AFTER_NS = 3_000_000_000


class DocumentSorter:
    def __init__(self, classifier: DocumentClassifier, journal: CopyJournal | None = None):
        self.classifier = classifier
        self.journal = journal
        self._archive_index = {}
        self._completed_index = {}
        self._journal_snapshots = {}
        self._digest_cache = {}
        self._classification_cache = {}
        self._safe_folders = {}

    def begin_scan(self):
        self._completed_index.clear()
        self._journal_snapshots.clear()
        self._digest_cache.clear()
        self._safe_folders.clear()

    def begin_copy(self):
        self._archive_index.clear()

    def _digest(self,path,cancel):
        if cancel and cancel.is_set():
            raise SortCancelled()
        stat = path.stat()
        stamp = (stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
        cached = self._digest_cache.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        started = time_ns()
        digest = file_digest(path,cancel)
        after = path.stat()
        if stamp != (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns):
            raise ValueError("Datei wurde während der Inhaltsprüfung verändert. Vorschau erneut erstellen.")
        if max(stat.st_mtime_ns,stat.st_ctime_ns)+SETTLED_AFTER_NS < started:
            self._digest_cache[path] = (stamp,digest)
        else:
            self._digest_cache.pop(path,None)
        return digest

    def find_pdfs(self, source: Path, target: Path, recursive=True, cancel: Event | None = None):
        source, target = source.expanduser().resolve(), target.expanduser().resolve()
        if not source.is_dir():
            raise ValueError("Der Quellordner existiert nicht.")
        if source == target or source.is_relative_to(target):
            raise ValueError("Der Quellordner darf nicht im Zielarchiv liegen.")
        def on_error(error):
            raise ValueError("Ein Quell-Unterordner ist nicht lesbar. Zugriffsrechte prüfen.") from error
        for directory, dirs, names in os.walk(source, followlinks=False, onerror=on_error):
            if cancel and cancel.is_set():
                raise SortCancelled()
            base = Path(directory)
            dirs[:] = sorted(name for name in dirs if recursive and not _linked(base/name)
                             and not (base/name).resolve().is_relative_to(target)
                             and not (base/name).is_relative_to(source/"dublikate")
                             and not (base/name).is_relative_to(source/"gelöscht"))
            for name in sorted(names):
                path = base/name
                if path.suffix.casefold() == ".pdf" and not _linked(path) and not path.is_relative_to(target):
                    yield path

    def search_pdfs(self, folder: Path, pattern: str, recursive: bool = True,
                    cancel: Event | None = None) -> Iterator[tuple[Path, str]]:
        """Liefert den Suchstatus jeder PDF im gewählten Ordner."""
        needle = " ".join(pattern.casefold().split())
        if not needle:
            raise ValueError("Bitte ein Suchmuster eingeben.")
        if not folder.is_dir():
            raise ValueError("Der Suchordner existiert nicht.")

        def on_error(error):
            raise ValueError("Ein Suchordner ist nicht lesbar.") from error

        for directory, dirs, names in os.walk(folder, followlinks=False, onerror=on_error):
            if cancel and cancel.is_set():
                raise SortCancelled()
            base = Path(directory)
            dirs[:] = sorted(name for name in dirs if recursive and not _linked(base / name))
            for name in sorted(names):
                if cancel and cancel.is_set():
                    raise SortCancelled()
                path = base / name
                if path.suffix.casefold() != ".pdf" or _linked(path):
                    continue
                try:
                    content = " ".join(self.classifier.read_text(path).casefold().split())
                except (OSError, ValueError):
                    yield path, "error"
                    continue
                yield path, "match" if needle in content else "miss" if content else "no_text"

    def _verified_copy(self, root, relative, digest, cancel):
        if relative.is_absolute() or ".." in relative.parts or len(relative.parts) < 4:
            return False
        candidate = root/relative
        if not candidate.resolve().is_relative_to(root):
            return False
        for i in range(1,len(relative.parts)):
            folder = root.joinpath(*relative.parts[:i])
            try:
                stat = folder.lstat()
            except OSError:
                return False
            stamp = (stat.st_dev,stat.st_ino,stat.st_mtime_ns,stat.st_ctime_ns)
            if self._safe_folders.get(folder) != stamp:
                if _linked(folder):
                    return False
                self._safe_folders[folder] = stamp
        if _linked(candidate):
            return False
        try:
            return candidate.is_file() and self._digest(candidate,cancel) == digest
        except OSError:
            return False

    def _was_copied(self, root, digest, cancel):
        if self.journal:
            try:
                if root not in self._journal_snapshots:
                    snapshot = getattr(self.journal,"snapshot",None)
                    self._journal_snapshots[root] = snapshot(root) if callable(snapshot) else None
                entries = self._journal_snapshots[root]
                remembered = entries.get(digest,()) if entries is not None else self.journal.lookup(root,digest)
            except ValueError:
                self._journal_snapshots[root] = {}
                remembered = ()  # Ein unlesbares Protokoll ersetzt keine Prüfung tatsächlicher Kopien.
            for relative in remembered:
                if self._verified_copy(root,relative,digest,cancel):
                    return root/relative
        # Auch vor Einführung des Protokolls angelegte Kopien berücksichtigen.
        if root not in self._completed_index:
            index = {}
            for directory, dirs, names in os.walk(root,followlinks=False):
                if cancel and cancel.is_set():
                    raise SortCancelled()
                base = Path(directory)
                dirs[:] = [name for name in dirs if not _linked(base/name)]
                for name in names:
                    path = base/name
                    if path.suffix.casefold() != ".pdf" or _linked(path):
                        continue
                    try:
                        index.setdefault(self._digest(path,cancel),[]).append(path.relative_to(root))
                    except OSError:
                        continue
            self._completed_index[root] = index
        return next((root/relative for relative in self._completed_index[root].get(digest,())
                     if self._verified_copy(root,relative,digest,cancel)),None)

    def inspect(self, source: Path, cancel: Event | None = None, *, target: Path | None = None):
        digest = self._digest(source, cancel)
        if target is not None and self._was_copied(target.expanduser().resolve(),digest,cancel):
            return None
        if digest in self._classification_cache:
            assignment = self._classification_cache[digest]
        else:
            try:
                assignment = self.classifier.classify(source)
            except Exception:
                assignment = DocumentAssignment(note="PDF konnte nicht erkannt werden. Bitte prüfen und manuell zuordnen.")
        if self._digest(source, cancel) != digest:
            raise ValueError("Die Quelldatei wurde während der Erkennung verändert. Vorschau erneut erstellen.")
        self._classification_cache[digest] = assignment
        return SortDocument(source, digest, assignment)

    def inspect_many(self,paths,target,cancel=None,progress=None):
        """Inhalte einmal prüfen, identische PDFs einmal analysieren, neue PDFs begrenzt parallel lesen."""
        root = target.expanduser().resolve()
        waiting,first_source = {},{}
        for checked,source in enumerate(paths,1):
            if cancel and cancel.is_set():
                raise SortCancelled()
            try:
                digest = self._digest(source,cancel)
                archived = self._was_copied(root,digest,cancel)
                primary = first_source.setdefault(digest,source)
                duplicate = DuplicateDocument(source,digest,primary) if source != primary else None
                if archived:
                    yield ScanResult(source,duplicate=DuplicateDocument(source,digest,archived,True))
                elif digest in self._classification_cache:
                    yield ScanResult(source,SortDocument(source,digest,self._classification_cache[digest]),duplicate=duplicate)
                else:
                    waiting.setdefault(digest,[]).append(source)
            except (OSError,ValueError) as failure:
                yield ScanResult(source,error=str(failure))
            if progress and checked % 25 == 0:
                progress(checked)
        representatives = {sources[0]:digest for digest,sources in waiting.items()}
        batch = getattr(self.classifier,"classify_many",None)
        if callable(batch):
            assignments = batch(tuple(representatives),cancel)
        else:
            def sequential():
                for path in representatives:
                    try:
                        yield path,self.classifier.classify(path)
                    except Exception:
                        yield path,DocumentAssignment(note="PDF konnte nicht erkannt werden. Bitte prüfen und manuell zuordnen.")
            assignments = sequential()
        for source,assignment in assignments:
            digest = representatives[source]
            try:
                if self._digest(source,cancel) != digest:
                    raise ValueError("Quelldatei während der Erkennung verändert. Erneut einlesen.")
            except (OSError,ValueError) as failure:
                for path in waiting[digest]:
                    yield ScanResult(path,error=str(failure))
                continue
            self._classification_cache[digest] = assignment
            for path in waiting[digest]:
                if cancel and cancel.is_set():
                    raise SortCancelled()
                try:
                    if self._digest(path,cancel) != digest:
                        raise ValueError("Quelldatei während der Erkennung verändert. Erneut einlesen.")
                    duplicate = DuplicateDocument(path,digest,source) if path != source else None
                    yield ScanResult(path,SortDocument(path,digest,assignment),duplicate=duplicate)
                except (OSError,ValueError) as failure:
                    yield ScanResult(path,error=str(failure))

    def _copy_result(self, document, root, destination, status, message):
        if self.journal:
            self.journal.record(root,document.digest,destination.relative_to(root))
        self._journal_snapshots.pop(root,None)
        self._completed_index.pop(root,None)
        return CopyResult(status,destination,message)

    @staticmethod
    def archived_document(duplicate: DuplicateDocument, target: Path):
        parts = duplicate.reference.relative_to(target.expanduser().resolve()).parts
        info = DocumentAssignment(parts[0],parts[1],parts[2],f"Bereits im Archiv vorhanden: {duplicate.reference}")
        return SortDocument(duplicate.source,duplicate.digest,info)

    def move_duplicate(self, duplicate: DuplicateDocument, source_root: Path, cancel: Event | None = None):
        root = source_root.expanduser().resolve()
        reference = duplicate.reference
        if (reference.resolve() == duplicate.source.resolve() or
            any(reference.resolve().is_relative_to(root/name) for name in ("dublikate","gelöscht"))):
            raise ValueError("Eine zweite Kopie muss außerhalb von dublikate und gelöscht erhalten bleiben.")
        if _linked(reference) or not reference.is_file() or file_digest(reference,cancel) != duplicate.digest:
            raise ValueError("Die verbleibende Referenzkopie fehlt oder wurde verändert. Vorschau erneut erstellen.")
        document = SortDocument(duplicate.source,duplicate.digest,DocumentAssignment())
        return self._relocate(document,root,"dublikate",cancel)

    def move_to_deleted(self, document: SortDocument, source_root: Path, cancel: Event | None = None):
        return self._relocate(document,source_root.expanduser().resolve(),"gelöscht",cancel)

    def _relocate(self, document, root, folder_name, cancel):
        source = document.source
        destination_root = root/folder_name
        if _linked(source) or not source.is_file() or not source.resolve().is_relative_to(root):
            raise ValueError("Es kann nur eine reguläre Quelldatei innerhalb des Quellordners verschoben werden.")
        if source.resolve().is_relative_to(destination_root):
            raise ValueError(f"Die Datei liegt bereits im Ordner {folder_name}.")
        if file_digest(source,cancel) != document.digest:
            raise ValueError("Quelldatei seit der Vorschau verändert. Bitte erneut einlesen.")
        relative = source.relative_to(root)
        parent = root
        for component in (Path(folder_name)/relative.parent).parts:
            candidate = parent/component
            if _linked(candidate) or not candidate.resolve().is_relative_to(destination_root):
                raise ValueError("Der Verschiebeordner enthält eine unzulässige Verknüpfung.")
            parent = candidate
        parent.mkdir(parents=True,exist_ok=True)
        for index in range(1,100001):
            if cancel and cancel.is_set():
                raise SortCancelled()
            name = source.name if index == 1 else f"{source.stem} ({index}){source.suffix}"
            destination = parent/name
            try:
                if os.name == "nt":
                    # Windows-rename überschreibt kein vorhandenes Ziel.
                    os.rename(source,destination)
                else:
                    os.link(source,destination)
                    try:
                        source.unlink()
                    except BaseException:
                        destination.unlink()
                        raise
            except FileExistsError:
                continue
            except OSError as failure:
                if failure.errno not in {errno.EXDEV,errno.ENOTSUP,errno.EOPNOTSUPP}:
                    raise
                try:
                    output = destination.open("xb")
                except FileExistsError:
                    continue
                try:
                    with output,source.open("rb") as incoming:
                        while chunk := incoming.read(1024*1024):
                            if cancel and cancel.is_set():
                                raise SortCancelled()
                            output.write(chunk)
                        output.flush()
                        os.fsync(output.fileno())
                    if file_digest(destination,cancel) != document.digest or file_digest(source,cancel) != document.digest:
                        raise ValueError("Inhalt während des Verschiebens verändert. Original bleibt erhalten.")
                    source.unlink()
                except BaseException:
                    destination.unlink(missing_ok=True)
                    raise
            self._digest_cache.pop(source,None)
            self._completed_index.clear()
            return CopyResult("Verschoben",destination,f"Nach {folder_name} verschoben; keine Datei endgültig gelöscht.")
        raise ValueError("Zu viele Namenskonflikte im Verschiebeordner.")

    @staticmethod
    def assign(document: SortDocument, bank: str, document_type: str, year: str):
        assignment = DocumentAssignment(bank.strip(), document_type.strip(), year.strip(), "Manuell zugeordnet")
        if not assignment.complete:
            raise ValueError("Bank, Dokumenttyp und ein vierstelliges Jahr zwischen 1900 und 2199 sind erforderlich.")
        folder_component(bank)
        folder_component(document_type)
        return replace(document, assignment=assignment)

    @staticmethod
    def relative_folder(document: SortDocument):
        info = document.assignment
        if not info.complete:
            raise ValueError("Die Zuordnung ist unvollständig. Bitte Bank, Dokumenttyp und Jahr prüfen.")
        return Path(folder_component(info.bank))/folder_component(info.document_type)/info.year

    def copy(self, document: SortDocument, target: Path, cancel: Event | None = None):
        relative = self.relative_folder(document)
        source = document.source
        if _linked(source) or source.suffix.casefold() != ".pdf":
            raise ValueError("Es werden nur reguläre PDF-Dateien kopiert.")
        if file_digest(source, cancel) != document.digest:
            raise ValueError("Quelldatei seit der Vorschau verändert. Bitte erneut einlesen.")
        root = target.expanduser().resolve()
        parent = root
        for component in relative.parts:
            parent = parent/component
            if _linked(parent) or not parent.resolve().is_relative_to(root):
                raise ValueError("Zielpfad enthält eine Verknüpfung außerhalb der sicheren Ablage.")
        parent.mkdir(parents=True, exist_ok=True)
        if not parent.resolve().is_relative_to(root):
            raise ValueError("Zielpfad liegt außerhalb des Zielarchivs.")
        if parent not in self._archive_index:
            known = self._archive_index[parent] = {}
            for existing in parent.iterdir():
                if existing.is_file() and existing.suffix.casefold() == ".pdf" and not _linked(existing):
                    known[self._digest(existing, cancel)] = existing
        known = self._archive_index[parent]
        duplicate = known.get(document.digest)
        if duplicate and duplicate.is_file() and not _linked(duplicate) and self._digest(duplicate, cancel) == document.digest:
            return self._copy_result(document,root,duplicate,"Bereits vorhanden","Identischer Inhalt; keine neue Kopie erforderlich.")
        # Exklusiv öffnen: niemals vorhandene Dateien ersetzen, auch nicht bei Namenskonflikten.
        for index in range(1,100001):
            if cancel and cancel.is_set():
                raise SortCancelled()
            name = source.name if index == 1 else f"{source.stem} ({index}){source.suffix}"
            destination = parent/name
            try:
                output = destination.open("xb")
            except FileExistsError:
                if not _linked(destination) and destination.is_file() and file_digest(destination, cancel) == document.digest:
                    return self._copy_result(document,root,destination,"Bereits vorhanden","Identischer Inhalt; keine neue Kopie erforderlich.")
                continue
            try:
                with output, source.open("rb") as incoming:
                    digest = sha256()
                    while chunk := incoming.read(1024*1024):
                        if cancel and cancel.is_set():
                            raise SortCancelled()
                        output.write(chunk)
                        digest.update(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if digest.hexdigest() != document.digest or file_digest(destination, cancel) != document.digest:
                    raise ValueError("Inhaltsprüfung fehlgeschlagen. Vorschau erneut erstellen.")
            except BaseException:
                # Ausschließlich die in diesem Aufruf neu angelegte, unvollständige Kopie entfernen.
                destination.unlink(missing_ok=True)
                raise
            known[document.digest] = destination
            return self._copy_result(document,root,destination,"Kopiert","Original erhalten; SHA-256 der Kopie geprüft.")
        raise ValueError("Zu viele Namenskonflikte im Zielordner.")
