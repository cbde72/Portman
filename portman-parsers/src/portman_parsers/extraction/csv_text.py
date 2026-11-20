"""Bank-CSV-Exporte als einseitiges Textdokument (Parserauftrag 4.35); keine Spaltenlogik hier."""

from hashlib import sha256
from pathlib import Path

from portman_parsers.api import PdfDocument, PdfPage
from portman_parsers.utilities import stable_id

CSV_EXTRACTION_METHOD = "csv_text"


class CsvExtractionError(ValueError):
    code = "CSV_EXTRACTION_ERROR"


def extract_csv(path: str | Path) -> PdfDocument:
    """Liest eine UTF-8-CSV (optional mit BOM) unverändert als Seite 1; Zeilenenden werden zu LF vereinheitlicht."""
    source = Path(path)
    content = source.read_bytes()
    digest = sha256(content).hexdigest()
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CsvExtractionError(f"CSV is not UTF-8 encoded: {source.name}") from exc
    if "\x00" in text:
        raise CsvExtractionError(f"CSV contains binary content: {source.name}")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return PdfDocument(stable_id("document", digest), digest,
                       (PdfPage(1, text, f"{source.name}#csv", CSV_EXTRACTION_METHOD),), source.name,
                       {"source_format": "csv"})
