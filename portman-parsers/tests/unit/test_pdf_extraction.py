import pytest
from pypdf import PdfWriter

from portman_parsers.extraction import DamagedPdfError, PasswordProtectedPdfError, extract_pdf


def simple_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 11 Tf 40 750 Td ({escaped}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data = bytearray(b"%PDF-1.4\n"); offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data)); data.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data); data.extend(f"xref\n0 {len(objects)+1}\n".encode()); data.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]: data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer << /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


def test_extracts_text_hash_and_page_reference(tmp_path):
    path = tmp_path / "statement.pdf"; path.write_bytes(simple_pdf("Bank of Scotland"))
    result = extract_pdf(path)
    assert "Bank of Scotland" in result.pages[0].text
    assert len(result.source_hash) == 64
    assert result.pages[0].source_ref == "statement.pdf#page=1"
    assert result.metadata["ocr_required"] == "false"


def test_pdf_without_text_layer_is_marked_for_ocr(tmp_path):
    path = tmp_path / "blank.pdf"; writer = PdfWriter(); writer.add_blank_page(100, 100)
    with path.open("wb") as handle: writer.write(handle)
    result = extract_pdf(path)
    assert result.pages[0].extraction_method == "ocr_required"


def test_damaged_pdf_is_controlled_error(tmp_path):
    path = tmp_path / "broken.pdf"; path.write_bytes(b"not a pdf")
    with pytest.raises(DamagedPdfError): extract_pdf(path)


def test_password_protected_pdf_is_controlled_error(tmp_path):
    path = tmp_path / "secret.pdf"; writer = PdfWriter(); writer.add_blank_page(100, 100); writer.encrypt("secret")
    with path.open("wb") as handle: writer.write(handle)
    with pytest.raises(PasswordProtectedPdfError): extract_pdf(path)
    assert extract_pdf(path, "secret").pages


def _encrypted(tmp_path, name, user, owner):
    source = tmp_path / f"{name}-plain.pdf"; source.write_bytes(simple_pdf("Kontoauszug Beispielbank"))
    from pypdf import PdfReader
    writer = PdfWriter(clone_from=PdfReader(source)); writer.encrypt(user, owner, algorithm="RC4-128")
    path = tmp_path / f"{name}.pdf"
    with path.open("wb") as handle: writer.write(handle)
    return path


def test_rights_only_encryption_with_empty_user_password_is_read_without_password(tmp_path):
    path = _encrypted(tmp_path, "rights", "", "owner-only")
    assert "Kontoauszug Beispielbank" in extract_pdf(path).pages[0].text
    assert "Kontoauszug Beispielbank" in extract_pdf(path, "falsch").pages[0].text


def test_real_user_password_still_required(tmp_path):
    path = _encrypted(tmp_path, "locked", "geheim", "owner")
    with pytest.raises(PasswordProtectedPdfError): extract_pdf(path)
    with pytest.raises(PasswordProtectedPdfError): extract_pdf(path, "falsch")
    assert "Kontoauszug Beispielbank" in extract_pdf(path, "geheim").pages[0].text


def _force_aes_dependency_error(monkeypatch):
    from pypdf import PageObject
    from pypdf.errors import DependencyError

    def fail(self, *args, **kwargs):
        raise DependencyError("cryptography>=3.1 is required for AES algorithm")
    monkeypatch.setattr(PageObject, "extract_text", fail)


def test_aes_pages_are_read_via_pdfium(tmp_path, monkeypatch):
    pytest.importorskip("pypdfium2")
    path = _encrypted(tmp_path, "aes", "", "owner-only")
    _force_aes_dependency_error(monkeypatch)
    result = extract_pdf(path)
    assert "Kontoauszug Beispielbank" in result.pages[0].text
    assert result.metadata["text_extractors"] == "pdfium"


def test_aes_without_pdfium_is_controlled_error(tmp_path, monkeypatch):
    import sys
    from portman_parsers.extraction import PdfAesUnsupportedError
    path = _encrypted(tmp_path, "aes-missing", "", "owner-only")
    _force_aes_dependency_error(monkeypatch)
    monkeypatch.setitem(sys.modules, "pypdfium2", None)
    with pytest.raises(PdfAesUnsupportedError): extract_pdf(path)
