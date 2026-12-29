"""Bank-CSV-Exporte als einseitiges Textdokument (Parserauftrag 4.35); keine Spaltenlogik hier."""

from hashlib import sha256
from pathlib import Path

from portman_parsers.api import PdfDocument, PdfPage
from portman_parsers.utilities import stable_id

CSV_EXTRACTION_METHOD = "csv_text"


class CsvExtractionError(ValueError):
    code = "CSV_EXTRACTION_ERROR"


def extract_csv(path: str | Path) -> PdfDocument:
    """Liest eine CSV unverändert als Seite 1; Zeilenenden werden zu LF vereinheitlicht.

    UTF-8 (optional mit BOM) hat Vorrang. 4.67: Ist die Datei kein gültiges UTF-8, wird sie als Windows-1252 gelesen
    (aktueller Webbanking-Export der ING); Bytes ohne Zeichen in Windows-1252 bleiben ein Fehler. Die gelesene
    Kodierung steht in den Dokumentmetadaten (``source_encoding``).
    """
    source = Path(path)
    content = source.read_bytes()
    digest = sha256(content).hexdigest()
    try:
        text, encoding = content.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        try:
            text, encoding = content.decode("cp1252"), "cp1252"
        except UnicodeDecodeError as exc:
            raise CsvExtractionError(f"CSV is neither UTF-8 nor Windows-1252 encoded: {source.name}") from exc
    if "\x00" in text:
        raise CsvExtractionError(f"CSV contains binary content: {source.name}")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return PdfDocument(stable_id("document", digest), digest,
                       (PdfPage(1, text, f"{source.name}#csv", CSV_EXTRACTION_METHOD),), source.name,
                       {"source_format": "csv", "source_encoding": encoding})
