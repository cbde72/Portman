"""Local PDF text extraction using pypdf; OCR deliberately remains optional."""

from hashlib import sha256
import json
from pathlib import Path
import re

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


_FORM_LINE = re.compile(r"\bZeile\s+\d+(?:\s+oder\s+\d+)?\s+Anlage\s+KAP\b")
_AMOUNT = r"-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}"
_AMOUNT_ONLY = re.compile(_AMOUNT + r"(?:\s+EUR)?")
_AMOUNT_END = re.compile(_AMOUNT + r"\s+EUR\s*$")


def _tax_form_page(text: str) -> bool:
    """P6 (0.66.0): amtliche Steuerbescheinigung der comdirect mit Beträgen in einer eigenen Spalte."""
    return "comdirect" in text and re.search(r"Anlage\s+KAP", text) is not None and "folgende Angaben bescheinigt" in text


def _tax_form_rows(page) -> str:
    """P6 (0.66.0): Zeilen nach pypdf-Textposition (keine neue Abhängigkeit) neu aufbauen.

    Die Beträge stehen rechts und vertikal mittig in ihrem Formularblock, im Lesefluss aber zwischen fremden Zeilen.
    Eine Zeile, die nur aus einem Betrag besteht, wird an die geometrisch nächste Zeile „Zeile n Anlage KAP“ ohne
    eigenen Betrag gehängt, wenn sie höchstens 10 pt entfernt ist, die zweitnächste mindestens 6 pt weiter und kein
    anderer Betrag dieselbe Zeile beansprucht. Alles andere bleibt unverändert an seiner Stelle (keine Zuordnung)."""
    parts = []

    def visit(text, cm, tm, *_):
        if text.strip():
            parts.append((tm[5] * cm[3] + cm[5], tm[4] * cm[0] + cm[4], text.strip()))

    page.extract_text(visitor_text=visit)
    rows: list[list] = []
    for y, x, text in sorted(parts, key=lambda item: (-item[0], item[1])):
        if rows and abs(rows[-1][0] - y) <= 1.5:
            rows[-1][1].append((x, text))
        else:
            rows.append([y, [(x, text)]])
    lines = [(y, " ".join(text for _x, text in sorted(tokens))) for y, tokens in rows]
    forms = [index for index, (_y, text) in enumerate(lines) if _FORM_LINE.search(text) and not _AMOUNT_END.search(text)]
    claims: dict[int, list[int]] = {}
    for index, (y, text) in enumerate(lines):
        if not _AMOUNT_ONLY.fullmatch(text):
            continue
        distances = sorted((abs(lines[form][0] - y), form) for form in forms)
        if distances and distances[0][0] <= 10 and (len(distances) < 2 or distances[1][0] - distances[0][0] >= 6):
            claims.setdefault(distances[0][1], []).append(index)
    attached = {form: amounts[0] for form, amounts in claims.items() if len(amounts) == 1}
    moved = set(attached.values())
    return "\n".join(text + (" " + lines[attached[index]][1] if index in attached else "")
                     for index, (_y, text) in enumerate(lines) if index not in moved)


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
        # P6 (0.66.0): comdirect-Steuerbescheinigung – Beträge per Textposition ihrer Formularzeile zuordnen.
        tax_form_pages = set()
        if primary == "pypdf" and not baader_layout:
            tax_form_pages = {number for number, raw in enumerate(raw_pages, 1) if _tax_form_page(raw)}
            raw_pages = [(_tax_form_rows(page) or raw) if number in tax_form_pages else raw
                         for number, (page, raw) in enumerate(zip(reader.pages, raw_pages), 1)]
        prepared = prepare_pdf(source, raw_pages, digest, source, password=used_password, primary_extractor=primary)
        pages = []
        for page in prepared.pages:
            extraction_method = (f"{page.extractor_id}:{page.quality.lower()}"
                                 if page.normalized_text.strip() else "ocr_required")
            selected_text = ((page.layout_text or page.normalized_text) if baader_layout and page.fallback_used
                             else raw_pages[page.page_number - 1] if baader_layout or page.page_number in tax_form_pages
                             else page.normalized_text)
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
