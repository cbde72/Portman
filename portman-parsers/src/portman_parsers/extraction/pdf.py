"""Local PDF text extraction using pypdf; OCR deliberately remains optional."""

from hashlib import sha256
import json
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import DependencyError, PdfReadError

from portman_parsers.api import PdfDocument, PdfPage
from portman_parsers.utilities import stable_id
from .preparation import PDFIUM_LOCK, PREPARATION_VERSION, prepare_pdf


class PdfExtractionError(RuntimeError):
    code = "PDF_EXTRACTION_ERROR"


class PasswordProtectedPdfError(PdfExtractionError):
    code = "PDF_PASSWORD_PROTECTED"


class DamagedPdfError(PdfExtractionError):
    code = "PDF_DAMAGED"


class PdfAesUnsupportedError(PdfExtractionError):
    code = "PDF_AES_UNSUPPORTED"


def _decrypt(reader: PdfReader, password: str | None) -> str | None:
    """4.66: übergebenes, sonst leeres Benutzerkennwort (nur Rechtebeschränkung); None, wenn keines öffnet."""
    for candidate in dict.fromkeys(value for value in (password, "") if value is not None):
        if reader.decrypt(candidate):
            return candidate
    return None


def _pdfium_pages(source: Path, password: str) -> list[str]:
    """4.66: Seiten eines AES-verschlüsselten PDFs über PDFium (optionales Extra), ohne neue Abhängigkeit."""
    try:
        import pypdfium2 as pdfium  # optional extra: portman-parsers[pdfium]
    except ImportError as exc:
        raise PdfAesUnsupportedError(
            f"AES-verschlüsseltes PDF benötigt die optionale PDFium-Extraktion (portman-parsers[pdfium]): {source.name}") from exc
    with PDFIUM_LOCK:
        with pdfium.PdfDocument(str(source), password=password or None) as document:
            pages = []
            for index in range(len(document)):
                page = document[index]
                try:
                    textpage = page.get_textpage()
                    try:
                        pages.append(textpage.get_text_range().replace("\r\n", "\n").replace("\r", "\n"))
                    finally:
                        textpage.close()
                finally:
                    page.close()
            return pages


def extract_pdf(path: str | Path, password: str | None = None) -> PdfDocument:
    source = Path(path)
    content = source.read_bytes()
    digest = sha256(content).hexdigest()
    try:
        reader = PdfReader(source, strict=True)
        used_password = None
        if reader.is_encrypted:
            used_password = _decrypt(reader, password)
            if used_password is None:
                raise PasswordProtectedPdfError(f"PDF is password protected: {source.name}")
        primary = "pypdf"
        try:
            raw_pages = []
            for number, page in enumerate(reader.pages, 1):
                raw_pages.append(page.extract_text() or "")
        except DependencyError:
            # pypdf liest AES nur mit „cryptography“; Nutzerentscheidung 4.66: stattdessen PDFium.
            raw_pages, primary = _pdfium_pages(source, used_password or ""), "pdfium"
        # Baader-Wertpapierbelege drucken Pflichtwerte in festen Tabellenspalten.
        # Der normale Textmodus zerlegt diese Spalten in eine falsche Lesereihenfolge.
        baader_layout = primary == "pypdf" and any("Baader Bank" in page and "Depot-Nr.:" in page for page in raw_pages)
        if baader_layout:
            raw_pages = [page.extract_text(extraction_mode="layout") or raw
                         for page, raw in zip(reader.pages, raw_pages)]
        prepared = prepare_pdf(source, raw_pages, digest, source, password=used_password, primary_extractor=primary)
        pages = []
        for page in prepared.pages:
            extraction_method = (f"{page.extractor_id}:{page.quality.lower()}"
                                 if page.normalized_text.strip() else "ocr_required")
            selected_text = ((page.layout_text or page.normalized_text) if baader_layout and page.fallback_used
                             else raw_pages[page.page_number - 1] if baader_layout else page.normalized_text)
            pages.append(PdfPage(page.page_number, selected_text,
                                 f"{source.name}#page={page.page_number}", extraction_method,
                                 1.0 if page.quality == "OK" else 0.65 if page.quality == "SUSPICIOUS" else 0.25))
    except (PasswordProtectedPdfError, PdfAesUnsupportedError):
        raise
    except (PdfReadError, OSError, ValueError) as exc:
        raise DamagedPdfError(f"Unreadable PDF {source.name}: {exc}") from exc
    return PdfDocument(stable_id("document", digest), digest, tuple(pages), source.name,
                       {"path": str(source.resolve()),
                        "ocr_required": str(any(page.extraction_method == "ocr_required" for page in pages)).lower(),
                        "text_preparation_version": PREPARATION_VERSION,
                        "text_extractors": ",".join(dict.fromkeys(page.extraction_method.split(":", 1)[0]
                                                            for page in pages)),
                        "text_quality": (
                            "unreliable" if any(page.extraction_method.endswith(":unreliable") for page in pages)
                            else "suspicious" if any(page.extraction_method.endswith(":suspicious") for page in pages)
                            else "ok" if pages and all(":ok" in page.extraction_method for page in pages)
                            else "no_text"),
                        "text_quality_pages": ",".join(
                            f"{page.number}:{page.extraction_method.split(':')[-1]}" for page in pages),
                        "text_preparation_json": json.dumps(prepared.to_dict(), ensure_ascii=False)})
