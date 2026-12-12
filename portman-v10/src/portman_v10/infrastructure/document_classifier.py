"""PDF-Inhaltszuordnung über den vorhandenen Parser, ohne eigene Bankparser."""
from datetime import date, datetime
import json
import re

from portman_v10.application.document_sorter import DocumentAssignment

_worker_classifier = None


def _initialize_reader():
    global _worker_classifier
    _worker_classifier = PdfDocumentClassifier()


def _read_assignment(path):
    return _worker_classifier.classify(path)


def _year(value):
    value = getattr(value, "value", value)
    if isinstance(value, date):
        return str(value.year)
    if not isinstance(value, str):
        return None
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"):
        try:
            return str(datetime.strptime(value.strip(), pattern).year)
        except ValueError:
            pass
    return None


def document_year(result):
    """Belegte Datumsrollen priorisieren; keine Dateinamen oder Dateisystem-Zeitstempel."""
    date_fields = ("document_date", "statement_date", "report_date", "creation_date", "issue_date")
    values = [_year(result.attributes.get(key)) for key in date_fields]
    for evidence in result.evidence:
        if evidence.field.casefold() in date_fields:
            for hit in re.findall(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})\b", evidence.excerpt):
                values.append(_year(hit))
    years = set(filter(None,values))
    if years:
        return (next(iter(years)), "Jahr aus Dokument-/Berichtsdatum") if len(years) == 1 else ("", "Mehrere Dokumentjahre; bitte zuordnen.")
    # Stichtage aus dem Parser sind verlässlicher als einzelne Buchungen in einem Jahresauszug.
    values = [_year(snapshot.as_of) for snapshot in result.depot_snapshots]
    values += [_year(section.closing_date) for section in result.account_sections]
    years = set(filter(None,values))
    if years:
        return (next(iter(years)), "Jahr aus Berichts-/Auszugsstichtag") if len(years) == 1 else ("", "Mehrere Stichtagsjahre; bitte zuordnen.")
    years = {str(item.tax_year) for item in result.annual_tax_statements}
    tax_year = result.attributes.get("tax_year")
    if isinstance(tax_year, str) and re.fullmatch(r"(?:19|20|21)\d{2}", tax_year):
        years.add(tax_year)
    if years:
        return (next(iter(years)), "Jahr aus Steuerjahr, kein nachgewiesenes Ausstellungsjahr") if len(years) == 1 else ("", "Mehrere Steuerjahre; bitte zuordnen.")
    years = {_year(event.event_date) for event in result.events if _year(event.event_date)}
    if len(years) == 1:
        return next(iter(years)), "Jahr aus Vorgangsdatum; Ausstellungsjahr gegebenenfalls korrigieren."
    return "", "Kein eindeutiges Dokumentjahr; bitte zuordnen."


def clear_document_date_evidence(document, result, year):
    """Nur belegte Datumsfundstellen verwenden; Warnungen anderer Textteile sind keine Datumsfehler."""
    if not year:
        return False
    date_fields = {"document_date", "statement_date", "report_date", "creation_date", "issue_date"}
    candidates = []
    for evidence in result.evidence:
        if evidence.field.casefold() not in date_fields:
            continue
        dates = re.findall(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})\b",evidence.excerpt)
        if any(_year(value) == year for value in dates):
            candidates.append(evidence)
    if not candidates:
        return False
    for evidence in candidates:
        if any(page.number == evidence.page_number and page.extraction_method.endswith(":ok") for page in document.pages):
            return True
    try:
        prepared = json.loads(document.metadata.get("text_preparation_json","{}"))
        pages = prepared.get("pages",[])
        for evidence in candidates:
            excerpt = " ".join(evidence.excerpt.split())
            for page in pages:
                if page.get("page_number") != evidence.page_number:
                    continue
                for block in page.get("blocks",[]):
                    if block.get("quality") == "OK" and excerpt and excerpt in " ".join(block.get("text","").split()):
                        return True
    except (ValueError,TypeError,AttributeError):
        pass
    return False


class PdfDocumentClassifier:
    def __init__(self):
        try:
            from portman_parsers.registry import default_registry
            from portman_parsers.extraction import extract_pdf
        except ImportError as failure:
            raise RuntimeError("Das Paket portman-parsers und seine PDF-Abhängigkeiten fehlen in der V10-Umgebung.") from failure
        self.registry = default_registry()
        self.extract_pdf = extract_pdf

    def classify_many(self, paths, cancel=None):
        """Begrenzte Prozessparallelität: PDFium-Zustand bleibt je Prozess getrennt."""
        import os
        from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
        from multiprocessing import get_context
        from portman_v10.application.document_sorter import SortCancelled

        if cancel and cancel.is_set():
            raise SortCancelled()
        workers = min(4,os.cpu_count() or 1)
        if len(paths) < 64 or workers == 1:
            for path in paths:
                if cancel and cancel.is_set():
                    raise SortCancelled()
                try:
                    assignment = self.classify(path)
                except Exception:
                    assignment = DocumentAssignment(note="PDF konnte nicht erkannt werden. Bitte prüfen und manuell zuordnen.")
                yield path,assignment
            return
        pool = ProcessPoolExecutor(max_workers=workers,mp_context=get_context("spawn"),initializer=_initialize_reader)
        pending,iterator = {},iter(paths)
        try:
            def submit():
                for path in iterator:
                    pending[pool.submit(_read_assignment,path)] = path
                    return True
                return False
            for _ in range(workers):
                if not submit():
                    break
            while pending:
                if cancel and cancel.is_set():
                    raise SortCancelled()
                completed,_ = wait(pending,timeout=.1,return_when=FIRST_COMPLETED)
                for future in completed:
                    path = pending.pop(future)
                    try:
                        assignment = future.result()
                    except Exception:
                        assignment = DocumentAssignment(note="PDF konnte nicht erkannt werden. Bitte prüfen und manuell zuordnen.")
                    yield path,assignment
                    submit()
        finally:
            # Bereits laufende PDF-Lesevorgänge beenden sauber; nicht gestartete Aufgaben entfallen.
            pool.shutdown(wait=True,cancel_futures=True)

    def classify(self, path):
        from portman_parsers.registry import AmbiguousDetectionError
        from portman_parsers.extraction import PasswordProtectedPdfError, PdfExtractionError

        try:
            document = self.extract_pdf(path)
        except PasswordProtectedPdfError:
            return DocumentAssignment(note="PDF ist kennwortgeschützt. Öffnen und manuell zuordnen.")
        except PdfExtractionError:
            return DocumentAssignment(note="PDF konnte nicht gelesen werden. Bitte prüfen.")
        if not document.text.strip():
            return DocumentAssignment(note="Keine lesbare Textebene (Scan). OCR ist nicht enthalten; manuell zuordnen.")
        try:
            detection = self.registry.select(document)
        except AmbiguousDetectionError:
            return DocumentAssignment(note="Mehrdeutige Bank-/Dokumenterkennung. Bitte manuell zuordnen.")
        if detection is None:
            return DocumentAssignment(note="Bank oder Dokumenttyp wird vom vorhandenen Parser nicht erkannt.")
        metadata = self.registry.plugin(detection.plugin_id).metadata
        handler = next(item for item in metadata.handlers if item.handler_id == detection.handler_id)
        bank = metadata.group
        document_type = handler.document_type.removeprefix("PP ")
        if document_type.casefold().startswith(bank.casefold()+" "):
            document_type = document_type[len(bank)+1:]
        result = None
        try:
            result = self.registry.parse(document, detection)
            year, note = document_year(result)
        except Exception:
            year, note = "", "Bank und Typ erkannt, Dokumentjahr nicht lesbar. Bitte ergänzen."
        if document.metadata.get("ocr_required") == "true" or document.metadata.get("text_quality") in {"unreliable", "suspicious"}:
            if result is not None and clear_document_date_evidence(document,result,year):
                note += "; Datumsfundstelle geprüft, weitere Textwarnungen im Dokument."
            else:
                year, note = "", "Textebene teilweise unlesbar oder unsicher. Jahr vor dem Kopieren prüfen und ergänzen."
        return DocumentAssignment(bank, document_type, year, note)
