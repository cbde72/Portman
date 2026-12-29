"""Importiert PDF-Dateien rekursiv in ein vorhandenes V10-Profil.

Beispiel (PowerShell, aus dem Paket):
    $env:PYTHONPATH = 'src'
    python scripts/import_pdfs.py "C:\\Belege" --profile data/web-test --on-duplicate skip

Jeder Dateiinhalt wird höchstens einmal je Lauf verarbeitet. Bereits übernommene oder
offene V10-Importe werden je nach ``--on-duplicate`` übersprungen oder über die
Anwendungsschnittstelle vollständig zurückgenommen und neu importiert.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import hashlib
import logging
from pathlib import Path
import sys
from uuid import uuid4

PACKAGE_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class ImportCounts:
    scanned: int = 0
    duplicates_in_folder: int = 0
    skipped_existing: int = 0
    replaced: int = 0
    imported: int = 0
    left_for_review: int = 0
    failed: int = 0


def _make_logger(log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.Logger(f"portman_import_pdfs_{id(log_path)}", level=logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pdf_files(root: Path):
    """Ermittelt PDFs rekursiv und deterministisch, ohne Symlink-Verzeichnisse zu verfolgen."""
    paths = (path for path in root.rglob("*") if path.is_file() and not path.is_symlink() and path.suffix.casefold() == ".pdf")
    return sorted(paths, key=lambda path: path.relative_to(root).as_posix().casefold())


def run_import(source: Path, profile: Path, on_duplicate: str, log_path: Path) -> ImportCounts:
    sys.path.insert(0, str(PACKAGE_ROOT / "src"))
    sys.path.insert(0, str(PACKAGE_ROOT / "scripts"))
    from portman_v10.application.contracts import ApplicationError, CommitImport, DocumentUpload, ImportStart
    from portman_v10.infrastructure.import_workflow import ImportWorkflow
    from portman_v10.infrastructure.sqlite_store import SQLiteStore
    from import_run import accept_ready_candidates

    source, profile, log_path = source.resolve(), profile.resolve(), log_path.resolve()
    if not source.is_dir():
        raise ValueError(f"Quellordner nicht gefunden: {source}")
    database = profile / "v10.sqlite"
    if not profile.is_dir() or not database.is_file():
        raise ValueError(f"Kein vorhandenes V10-Profil gefunden (erwartet {database})")

    logger = _make_logger(log_path)
    counts = ImportCounts()
    seen_hashes: dict[str, Path] = {}
    workflow = None
    logger.info("Lauf gestartet · Quelle=%s · Profil=%s · Dubletten=%s", source, profile, on_duplicate)
    try:
        workflow = ImportWorkflow(SQLiteStore(database), profile)
        paths = _pdf_files(source)
        for path in paths:
            relative = path.relative_to(source).as_posix()
            counts.scanned += 1
            try:
                digest = _sha256(path)
                first_path = seen_hashes.get(digest)
                if first_path is not None:
                    counts.duplicates_in_folder += 1
                    logger.info("ÜBERSPRUNGEN · %s · identische Datei wie %s", relative, first_path.relative_to(source).as_posix())
                    continue
                seen_hashes[digest] = path

                content = path.read_bytes()
                upload = workflow.upload_document(DocumentUpload(path.name, content))
                previous = workflow.find_previous_imports((upload.document.document_id,))
                document_id = upload.document.document_id
                if previous and on_duplicate == "skip":
                    counts.skipped_existing += 1
                    logger.info("ÜBERSPRUNGEN · %s · bereits in %d V10-Import(en) enthalten", relative, len(previous))
                    continue
                if previous:
                    data_revision = workflow.list_imports().data_revision
                    overwritten = workflow.overwrite_previous_imports((document_id,), data_revision)
                    document_id = overwritten.document_ids[0]
                    counts.replaced += 1
                    logger.info("ERSETZT · %s · %d bisherigen Import(e) zurückgenommen", relative, len(overwritten.removed_import_ids))

                job = workflow.start_import(ImportStart((document_id,)))
                job = workflow.wait(job.job_id, timeout=900)
                if job.state != "needs_review":
                    counts.failed += 1
                    logger.error("FEHLER · %s · Vorschaujob %s · %s", relative, job.state, job.error_code.value if job.error_code else "ohne Fehlercode")
                    continue

                accepted = accept_ready_candidates(workflow, job.import_id)
                review = workflow.get_import_review_state(job.import_id)
                preview = workflow.get_import_preview(job.import_id)
                if not review.commit_ready:
                    counts.left_for_review += 1
                    open_count = sum(not state.resolved for state in review.items)
                    logger.warning("PRÜFUNG OFFEN · %s · %d Kandidat(en) ungeklärt; %d sichere Annahme(n) gespeichert",
                                   relative, open_count, accepted)
                    continue

                workflow.commit_import(CommitImport(job.import_id, preview.revision, f"folder-pdf-{uuid4().hex}"))
                counts.imported += 1
                logger.info("ERFOLG · %s · Import übernommen · %d Kandidat(en) angenommen", relative, accepted)
            except ApplicationError as error:
                counts.failed += 1
                logger.error("FEHLER · %s · %s: %s", relative, error.code.value, error.message)
            except Exception as error:
                counts.failed += 1
                logger.error("FEHLER · %s · %s: %s", relative, type(error).__name__, error)
        if not paths:
            logger.warning("Keine PDF-Dateien gefunden · %s", source)
        logger.info("Lauf beendet · PDFs=%d · importiert=%d · ersetzt=%d · offen zur Prüfung=%d · übersprungen=%d · Fehler=%d",
                    counts.scanned, counts.imported, counts.replaced, counts.left_for_review,
                    counts.skipped_existing + counts.duplicates_in_folder, counts.failed)
        return counts
    finally:
        if workflow is not None:
            workflow.close()
        for handler in logger.handlers:
            handler.flush()
            handler.close()
        logger.handlers.clear()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Importiert PDFs rekursiv in ein vorhandenes V10-Profil.")
    parser.add_argument("source", type=Path, help="Quellordner; Unterordner werden ebenfalls durchsucht")
    parser.add_argument("--profile", type=Path, required=True, help="V10-Profilordner mit v10.sqlite und Dokumentablage")
    parser.add_argument("--on-duplicate", choices=("skip", "replace"), required=True,
                        help="Aktion für bereits importierte Datei-Inhalte")
    parser.add_argument("--log", type=Path, help="Logdatei (Standard: <Profil>/logs/import-pdfs-Zeitstempel.log)")
    args = parser.parse_args(argv)
    log_path = args.log or args.profile / "logs" / f"import-pdfs-{datetime.now():%Y%m%d-%H%M%S}.log"
    try:
        counts = run_import(args.source, args.profile, args.on_duplicate, log_path)
    except (ValueError, OSError) as error:
        print(f"FEHLER: {error}", file=sys.stderr)
        return 2
    return 1 if counts.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
