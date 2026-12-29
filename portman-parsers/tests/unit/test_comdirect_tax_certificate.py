"""P6 (0.66.0): comdirect-Steuerbescheinigung – Beträge per Textposition ihrer Formularzeile zuordnen.

Synthetische PDFs mit festen Koordinaten wie im Original: Bezeichnungen links, Beträge rechts in eigener Spalte und
vertikal mittig im Formularblock (im Lesefluss zwischen fremden Zeilen). Keine echten Beträge, Namen oder Nummern."""

from decimal import Decimal
from pathlib import Path

from portman_parsers.extraction import extract_pdf
from portman_parsers.registry import default_registry


def positioned_pdf(items) -> bytes:
    """PDF mit Textstücken an absoluten Positionen: ``items`` = [(x, y, text), …]."""
    commands = []
    for x, y, text in items:
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"BT /F1 8 Tf 1 0 0 1 {x} {y} Tm ({safe}) Tj ET")
    stream = "\n".join(commands).encode("cp1252")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(output)


HEAD = [
    (62, 777, "Kundennummer"), (182, 777, "Bezeichnung"), (68, 760, "123 4567890"), (124, 760, "Erika Musterfrau"),
    (425, 700, "comdirect"), (242, 617, "Steuerbescheinigung"), (56, 607, "Datum: 01.03.2025"),
    (56, 516, "werden für das Kalenderjahr 2024 folgende Angaben bescheinigt:"),
]
# Betragsspalte x=442; Abstände wie im Original (Betrag 5 pt unter bzw. 4 pt über seiner Formularzeile).
BODY = [
    (62, 497, "Höhe der Kapitalerträge"), (62, 490, "Zeile 7 Anlage KAP"), (442, 485, "1.000,00 EUR"),
    (62, 483, "nach Berücksichtigung der teilweisen Steuerfreistellung"),
    (62, 463, "davon: Gewinn aus Aktienveräußerungen"), (442, 460, "200,00 EUR"), (62, 456, "Zeile 8 Anlage KAP"),
    (62, 353, "Höhe des in Anspruch genommenen Sparer-Pauschbetrages"), (442, 347, "100,00 EUR"),
    (62, 344, "Zeile 16 oder 17 Anlage KAP"),
    (62, 333, "Kapitalertragsteuer Zeile 37 Anlage KAP"), (442, 333, "225,00 EUR"),
    (62, 322, "Solidaritätszuschlag Zeile 38 Anlage KAP"), (442, 322, "12,37 EUR"),
    (62, 311, "Kirchensteuer zur Kapitalertragsteuer Zeile 39 Anlage KAP"),
    (62, 303, "kirchensteuererhebende Religionsgemeinschaft"), (442, 303, "0,00 EUR"),
    (62, 285, "Kirchensteuer zur Kapitalertragsteuer Zeile 39 Anlage KAP"), (442, 278, "0,00 EUR"),
    (62, 260, "Summe der angerechneten ausländischen Steuer Zeile 40 Anlage KAP"), (442, 259, "3,00 EUR"),
]


def parse(tmp_path: Path, items):
    path = tmp_path / "steuerbescheinigung.pdf"
    path.write_bytes(positioned_pdf(items))
    registry = default_registry()
    document = extract_pdf(path)
    detection = registry.select(document)
    assert (detection.plugin_id, detection.handler_id)[1] == "jahressteuerbescheinigung"
    return registry.parse(document, detection)


def test_amounts_are_assigned_to_their_form_line_by_position(tmp_path):
    result = parse(tmp_path, HEAD + BODY)
    statement, = result.annual_tax_statements
    assert (statement.bank_id, statement.tax_year, statement.customer_number) == ("comdirect", 2024, "1234567890")
    values = {value.key: (value.amount, value.form_line) for value in statement.values}
    assert values == {
        "income_after_loss_offset": (Decimal("1000.00"), 7), "stock_gains_reported": (Decimal("200.00"), 8),
        "exemption_used": (Decimal("100.00"), 16), "capital_gains_tax": (Decimal("225.00"), 37),
        "solidarity_surcharge": (Decimal("12.37"), 38), "church_tax": (Decimal("0.00"), 39),
        "credited_foreign_tax": (Decimal("3.00"), 40)}
    assert "COMDIRECT_ANNUAL_TAX_VALUES_NOT_PARSED" not in {issue.code for issue in result.issues}


def test_amount_between_two_form_lines_stays_unknown(tmp_path):
    """Liegt ein Betrag gleich weit zwischen zwei Formularzeilen, wird er keiner zugeordnet (nie geraten)."""
    body = [item for item in BODY if item[2] != "1.000,00 EUR"] + [(442, 473, "1.000,00 EUR")]
    values = {value.key for value in parse(tmp_path, HEAD + body).annual_tax_statements[0].values}
    assert "income_after_loss_offset" not in values
    assert "stock_gains_reported" in values


def test_two_church_tax_fields_with_amount_are_not_summed(tmp_path):
    body = [item if item[2] != "0,00 EUR" or item[1] != 303 else (442, 303, "5,00 EUR") for item in BODY]
    body = [item if item[2] != "0,00 EUR" else (442, 278, "4,00 EUR") for item in body]
    values = {value.key for value in parse(tmp_path, HEAD + body).annual_tax_statements[0].values}
    assert "church_tax" not in values


def test_certificate_without_readable_amounts_keeps_warning(tmp_path):
    body = [item for item in BODY if not item[2].endswith("EUR")]
    result = parse(tmp_path, HEAD + body)
    assert not result.annual_tax_statements
    assert "COMDIRECT_ANNUAL_TAX_VALUES_NOT_PARSED" in {issue.code for issue in result.issues}
