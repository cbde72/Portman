from decimal import Decimal
import json
from pathlib import Path

import pytest

from portman_parsers.api import CashStatus, MissingValue, PdfDocument, PdfPage, SnapshotCompleteness
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document


FIXTURES = Path(__file__).resolve().parents[3] / "portman-v09" / "tests" / "fixtures" / "importers" / "ing"


def source(text, identity="ing"):
    return PdfDocument(identity, "a" * 64, (PdfPage(1, text),), identity + ".pdf")


@pytest.mark.parametrize(
    "folder,kind,amount,tax",
    [
        ("verkauf", "SELL", Decimal("99.00"), Decimal(0)),
        ("vorabpauschale", "ADVANCE_TAX", Decimal("-2.63"), Decimal("2.63")),
        ("steuererstattung", "TAX_REFUND", Decimal("2.63"), Decimal("2.63")),
    ],
)
def test_v09_regression_fixtures(folder, kind, amount, tax):
    text = (FIXTURES / folder / "current-v1" / "source.txt").read_text(encoding="utf-8")
    document = source(text)
    registry = default_registry()
    detection = registry.select(document)
    result = registry.parse(document, detection)
    event = result.events[0]
    assert event.kind == kind
    assert event.cash_movements[0].amount == amount
    assert event.cash_movements[0].status is CashStatus.EXPECTED
    assert sum((item.actually_withheld_tax for item in event.tax_events), Decimal()) == tax
    assert result.to_json() == registry.parse(document, detection).to_json()
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]
    assert all(item.excerpt in document.pages[item.page_number - 1].text for item in result.evidence)


def test_trade_tax_is_not_counted_as_fee():
    text = (FIXTURES / "verkauf" / "current-v1" / "source.txt").read_text(encoding="utf-8")
    text = text.replace("Endbetrag zu Ihren Gunsten EUR 99,00", "Kapitalertragsteuer EUR 0,50\nEndbetrag zu Ihren Gunsten EUR 98,50")
    document = source(text)
    result = default_registry().parse(document, default_registry().select(document))
    event = result.events[0]
    assert event.fee_events[0].amount == Decimal("1.00")
    assert event.trades[0].gross_amount == Decimal("100.00")
    assert result.attributes["order_id"] == "123.456"
    assert result.attributes["execution_time"] == "11:22:33"
    assert event.tax_events[0].actually_withheld_tax == Decimal("0.50")


def test_joint_depot_sale_reads_each_proportional_tax_line_4_50():
    """4.50: Gemeinschaftsdepot – je Inhaber „KapSt anteilig …“ und Soli; die Provision bleibt die belegte Provision."""
    text = (FIXTURES / "verkauf" / "current-v1" / "source.txt").read_text(encoding="utf-8")
    text = text.replace("Provision EUR 1,00\nEndbetrag zu Ihren Gunsten EUR 99,00", "\n".join((
        "KapSt anteilig 50,00 % 25,00% EUR 5,00", "Solidaritätszuschlag 5,50 % EUR 0,27",
        "KapSt anteilig 50,00 % 25,00% EUR 5,00", "Solidaritätszuschlag 5,50 % EUR 0,27",
        "Provision EUR 1,00", "Endbetrag zu Ihren Gunsten EUR 88,46")))
    document = source(text, "ing-verkauf-gemeinschaft")
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]
    event = result.events[0]
    assert [fee.amount for fee in event.fee_events] == [Decimal("1.00")]
    assert [(item.kind, item.amount) for tax in event.tax_events for item in tax.components] == [
        ("CAPITAL_GAINS_TAX", Decimal("5.00")), ("CAPITAL_GAINS_TAX", Decimal("5.00")),
        ("SOLIDARITY_SURCHARGE", Decimal("0.27")), ("SOLIDARITY_SURCHARGE", Decimal("0.27"))]
    assert event.tax_events[0].actually_withheld_tax == Decimal("10.54")


def test_unreconciled_advance_tax_is_rejected():
    text = (FIXTURES / "vorabpauschale" / "current-v1" / "source.txt").read_text(encoding="utf-8")
    document = source(text.replace("2,63", "9,99"))
    registry = default_registry()
    with pytest.raises(ValueError, match="Steuerkomponenten"):
        registry.parse(document, registry.select(document))


def test_dividend_preserves_reinvestment_and_tax_details_without_extra_cashflow():
    document = source("""ING-DiBa
Dividendengutschrift
Direkt-Depot Nr.: 1234567890
ISIN (WKN) DE000BASF111 (BASF11)
Wertpapierbezeichnung BASF SE
Nominale 2,00 Stück
Ex-Tag 01.07.2026
Zahltag 03.07.2026
Zins-/Dividendensatz 1,0000 EUR
Brutto EUR 2,00
KapSt-pflichtiger Kapitalertrag 2,00 EUR
Sparer-Pauschbetrag vor Ertrag 100,00 EUR
Sparer-Pauschbetrag nach Ertrag 98,00 EUR
Gesamtbetrag zu Ihren Gunsten EUR 2,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 03.07.2026
Ihren Ertrag haben wir für Sie automatisch wieder angelegt.
""")
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    assert result.events[0].kind == "DIVIDEND"
    assert len(result.events[0].cash_movements) == 1
    assert result.events[0].cash_movements[0].amount == Decimal("2.00")
    assert result.events[0].tax_events[0].taxable_basis == Decimal("2.00")
    assert result.attributes["ex_date"] == "01.07.2026"
    assert result.attributes["allowance_after"] == "98,00"
    assert any(issue.code == "ING_WIEDERANLAGE" for issue in result.issues)


def test_buy_is_expected_cash_and_depot_movement():
    text = (FIXTURES / "verkauf" / "current-v1" / "source.txt").read_text(encoding="utf-8")
    text = text.replace("Wertpapierabrechnung Verkauf", "Wertpapierabrechnung Kauf")
    text = text.replace("Endbetrag zu Ihren Gunsten EUR 99,00", "Endbetrag zu Ihren Lasten EUR 101,00")
    document = source(text)
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    event = result.events[0]
    assert event.kind == "BUY"
    assert event.cash_movements[0].amount == Decimal("-101.00")
    assert event.security_movements[0].quantity == Decimal("2.00")
    assert event.fee_events[0].amount == Decimal("1.00")


def test_statement_total_and_count_must_reconcile():
    text = """ING-DiBa
Jahresdepotauszug
Direkt-Depot Nr.: 1234567890
zum 31.12.2026 abgeschlossene Aufstellung
2,00 Stück BASF SE 50,00 EUR 100,00 EUR
ISIN (WKN): DE000BASF111 (BASF11)
Übertrag Kurswert 100,00 EUR
Gesamtkurswert 100,00 EUR
Anzahl Posten: 1
"""
    registry = default_registry()
    document = source(text)
    result = registry.parse(document, registry.select(document))
    assert result.depot_snapshots[0].positions[0].market_value.value == Decimal("100.00")
    wrong = source(text.replace("Gesamtkurswert 100,00", "Gesamtkurswert 101,00"), "wrong")
    with pytest.raises(ValueError, match="Positionssumme"):
        registry.parse(wrong, registry.select(wrong))


def test_dividend_fx_subtotal_mismatch_remains_visible():
    text = """ING-DiBa
Dividendengutschrift
Direkt-Depot Nr.: 1234567890
ISIN (WKN) DE000BASF111 (BASF11)
Wertpapierbezeichnung BASF SE
Nominale 2,00 Stück
Brutto USD 3,00
Zwischensumme USD 3,00
Umg. z. Dev.-Kurs (2,0000)
Gesamtbetrag zu Ihren Gunsten EUR 2,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 03.07.2026
"""
    document = source(text)
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    assert any(issue.code == "ING_FX_ZWISCHENSUMME" for issue in result.issues)
    assert result.events[0].cash_movements[0].amount == Decimal("2.00")


STATEMENT = """ING-DiBa
Jahresdepotauszug
Direkt-Depot Nr.: 1234567890
zum 31.12.2026 abgeschlossene Aufstellung
2,00 Stück BASF SE 50,00 EUR 100,00 EUR
ISIN (WKN): DE000BASF111 (BASF11)
Gesamtkurswert 100,00 EUR
Anzahl Posten: 1
"""


def parse_statement(document):
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    validate_parsed_document(result)
    return result


def test_statement_reconciled_list_is_complete_with_total_and_count_evidence():
    result = parse_statement(source(STATEMENT))
    snapshot = result.depot_snapshots[0]
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    position = snapshot.positions[0]
    assert (position.security_id.value, position.security_wkn.value) == ("DE000BASF111", "BASF11")
    # 4.75: Kurswährung wie gedruckt; Kurswert weiter aus der letzten Betragsspalte.
    assert (position.price.value, position.price_currency.value, position.market_value.value) == (
        Decimal("50.00"), "EUR", Decimal("100.00"))
    usd = parse_statement(source(STATEMENT.replace("50,00 EUR 100,00", "60,00 USD 100,00"), "ing-usd-kurs"))
    assert usd.depot_snapshots[0].positions[0].price_currency.value == "USD"
    assert position.security_wkn.evidence_ids == position.security_id.evidence_ids
    excerpts = {item.evidence_id: item.excerpt for item in result.evidence}
    assert [excerpts[e] for e in snapshot.completeness.evidence_ids] == ["Gesamtkurswert 100,00 EUR", "Anzahl Posten: 1"]
    assert result.events == () and result.issues == ()


def test_statement_without_position_count_is_complete_from_total():
    result = parse_statement(source(STATEMENT.replace("Anzahl Posten: 1\n", "")))
    snapshot = result.depot_snapshots[0]
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    assert len(snapshot.completeness.evidence_ids) == 1


def test_statement_multi_page_carry_is_complete():
    page1 = """ING-DiBa
Jahresdepotauszug
Direkt-Depot Nr.: 1234567890
zum 31.12.2026 abgeschlossene Aufstellung
2,00 Stück BASF SE 50,00 EUR 100,00 EUR
ISIN (WKN): DE000BASF111 (BASF11)
Übertrag Kurswert 100,00 EUR
"""
    page2 = """1,50 Stück SAP SE 100,00 EUR 150,00 EUR
ISIN (WKN): DE0007164600 (716460)
Gesamtkurswert 250,00 EUR
Anzahl Posten: 2
"""
    document = PdfDocument("ing-multi", "b" * 64, (PdfPage(1, page1), PdfPage(2, page2)), "ing-multi.pdf")
    snapshot = parse_statement(document).depot_snapshots[0]
    assert [p.quantity.value for p in snapshot.positions] == [Decimal("2.00"), Decimal("1.50")]
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE


def test_statement_unrecognized_position_line_keeps_completeness_unknown():
    text = STATEMENT.replace("Gesamtkurswert", "3 Stück UNBEKANNTES LAYOUT ohne Kurs\nGesamtkurswert")
    result = parse_statement(source(text))
    snapshot = result.depot_snapshots[0]
    assert isinstance(snapshot.completeness.value, MissingValue)
    assert [issue.code for issue in result.issues] == ["ING_POSITIONSZEILE_UNERKANNT"]
    excerpts = {item.evidence_id: item.excerpt for item in result.evidence}
    assert excerpts[result.issues[0].evidence_id] == "3 Stück UNBEKANNTES LAYOUT ohne Kurs"


def test_statement_rounding_difference_is_not_complete():
    text = STATEMENT.replace("Gesamtkurswert 100,00", "Gesamtkurswert 100,004")
    snapshot = parse_statement(source(text)).depot_snapshots[0]
    assert isinstance(snapshot.completeness.value, MissingValue)


def test_statement_completeness_is_serialized_with_evidence():
    result = parse_statement(source(STATEMENT))
    payload = json.loads(result.to_json())["depot_snapshots"][0]["completeness"]
    assert payload["value"] == "COMPLETE"
    assert payload["evidence_ids"] == list(result.depot_snapshots[0].completeness.evidence_ids)


def test_fund_distribution_ertragsgutschrift_is_read_like_a_dividend_4_39():
    """4.39: „Ertragsgutschrift“ (Fondsausschüttung, Fremdwährung, Teilfreistellung) wird nicht mehr abgelehnt."""
    text = """ING-DiBa
Ertragsgutschrift
ISIN (WKN) LU0629459743 (A1JA1R)
Wertpapierbezeichnung Muster Welt Fonds
Namens-Anteile (USD) A-dis o.N
Nominale 10,00000 Stück
Ertragsausschüttung per Stück 0,9600 USD
Ex-Tag 13.08.2026
Zahltag 18.08.2026
Brutto USD 9,60
Zwischensumme USD 9,60
Umg. z. Dev.-Kurs (1,176470)
Gesamtbetrag zu Ihren Gunsten EUR 8,16
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 20.08.2026
Keine Fondsausgangsquellensteuer
Direkt-Depot Nr.: 1234567890
Ausschüttung gem § 2 Abs. 11 InvStG 8,16 EUR
abzgl. Teilfreistellungsbetrag 30,00 % 2,45 EUR
KapSt-pflichtiger Kapitalertrag 5,71 EUR
Mit Sparer-Pauschbetrag verrechnet -5,71 EUR
"""
    document = source(text, "ing-ertrag")
    registry = default_registry()
    detection = registry.select(document)
    assert (detection.plugin_id, detection.handler_id) == ("user.ing-wertpapiere", "dividendengutschrift")
    result = registry.parse(document, detection)
    validate_parsed_document(result)
    event = result.events[0]
    assert event.kind == "DIVIDEND"
    assert event.cash_movements[0].amount == Decimal("8.16")
    assert event.cash_movements[0].movement_type.value == "DIVIDEND_CREDIT"
    assert event.security_isin == "LU0629459743"
    assert result.attributes["income_kind"] == "ertragsausschuettung"
    assert (result.attributes["per_share_amount"], result.attributes["per_share_currency"]) == ("0,9600", "USD")
    assert result.attributes["taxable_income"] == "5,71"
    assert not any(issue.code == "ING_FX_ABWEICHUNG" for issue in result.issues)


def test_withheld_capital_gains_tax_lines_are_tax_components_4_39():
    """4.39: „KapSt anteilig …“ je Depotinhaber wird als einbehaltene Steuer gelesen; Fremdwährungsprüfung berücksichtigt sie."""
    text = """ING-DiBa
Ertragsgutschrift
ISIN (WKN) LU0629459743 (A1JA1R)
Wertpapierbezeichnung Muster Welt Fonds
Nominale 1,00000 Stück
Ertragsausschüttung per Stück 0,8300 USD
Brutto USD 0,83
Zwischensumme USD 0,83
Umg. z. Dev.-Kurs (1,026262) EUR 0,81
KapSt anteilig 50,00 % 25,00% EUR 0,07
KapSt anteilig 50,00 % 25,00% EUR 0,07
Gesamtbetrag zu Ihren Gunsten EUR 0,67
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 04.08.2022
Direkt-Depot Nr.: 1234567890
KapSt-pflichtiger Kapitalertrag 0,57 EUR
Bemessungsgrundlage für KapSt anteilig 50,00% 0,29 EUR
"""
    document = source(text, "ing-ertrag-kapst")
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    validate_parsed_document(result)
    components = [(item.kind, item.amount) for tax in result.events[0].tax_events for item in tax.components]
    assert components == [("CAPITAL_GAINS_TAX", Decimal("0.07")), ("CAPITAL_GAINS_TAX", Decimal("0.07"))]
    assert result.events[0].tax_events[0].gross_income == Decimal("0.81"), "4.44: Gesamtbetrag 0,67 + KapSt 2 × 0,07"
    assert not {issue.code for issue in result.issues} & {"ING_FX_ABWEICHUNG", "ING_FX_ZWISCHENSUMME"}


def test_back_page_tax_details_and_zero_tax_when_fully_offset_4_43():
    """4.43: Rückseite – Grundlage und verrechneter Pauschbetrag; voll verrechnet ohne Steuerzeile → KapSt/Soli belegt 0."""
    text = """ING-DiBa
Ertragsgutschrift
ISIN (WKN) LU0629459743 (A1JA1R)
Wertpapierbezeichnung Muster Welt Fonds
Nominale 10,00000 Stück
Ertragsausschüttung per Stück 0,9600 USD
Ex-Tag 13.08.2026
Zahltag 18.08.2026
Brutto USD 9,60
Zwischensumme USD 9,60
Umg. z. Dev.-Kurs (1,176470)
Gesamtbetrag zu Ihren Gunsten EUR 8,16
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 20.08.2026
Direkt-Depot Nr.: 1234567890
KapSt-pflichtiger Kapitalertrag 5,71 EUR
Mit Sparer-Pauschbetrag verrechnet -5,71 EUR
Sparer-Pauschbetrag vor Ertrag 900,00 EUR
Sparer-Pauschbetrag nach Ertrag 894,29 EUR
Anrechenbare ausländische Quellensteuer 1,44 EUR
"""
    document = source(text, "ing-ertrag-rueckseite")
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    validate_parsed_document(result)
    tax, = result.events[0].tax_events
    assert tax.taxable_amount == Decimal("5.71")
    assert tax.exemption_order_used == Decimal("5.71") and tax.exemption_order_used_evidence_ids
    assert [(item.kind, item.amount) for item in tax.components] == [
        ("CAPITAL_GAINS_TAX", Decimal("0")), ("SOLIDARITY_SURCHARGE", Decimal("0"))]
    assert all(item.evidence_ids for item in tax.components)
    assert tax.gross_income == Decimal("8.16"), "4.44: Gesamtbetrag ohne Steuerabzug"
    assert tax.accrual_date.isoformat() == "2026-08-20" and tax.accrual_date_evidence_ids, "Zufluss = Valuta"
    assert tax.creditable_foreign_tax == Decimal("1.44") and tax.creditable_foreign_tax_evidence_ids, "4.47"


def test_partial_offset_or_missing_offset_keeps_tax_unknown_4_43():
    """4.43: nur teilweise verrechnet ohne Steuerzeile → keine erfundene 0; Steuer bleibt unbekannt."""
    text = """ING-DiBa
Dividendengutschrift
ISIN (WKN) DE0007164600 (716460)
Wertpapierbezeichnung Muster AG
Nominale 10 Stück
Dividende pro Stück 1,00 EUR
Brutto EUR 10,00
Gesamtbetrag zu Ihren Gunsten EUR 10,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 20.05.2026
Direkt-Depot Nr.: 1234567890
KapSt-pflichtiger Kapitalertrag 10,00 EUR
Mit Sparer-Pauschbetrag verrechnet -4,00 EUR
"""
    document = source(text, "ing-dividende-teil")
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    validate_parsed_document(result)
    tax, = result.events[0].tax_events
    assert tax.components == ()
    assert (tax.taxable_amount, tax.exemption_order_used) == (Decimal("10.00"), Decimal("4.00"))


def test_zero_tax_when_assessment_basis_fully_covered_by_foreign_tax_pot_0_69_4():
    """0.69.4: Pauschbetrag und Verrechnungstopf ausländischer Quellensteuer decken die Bemessungsgrundlage vollständig;
    ING druckt dann keine Steuerzeile → KapSt/Soli belegt 0 (Fundstelle: Rückseitenzeilen), Bruttoertrag = Gesamtbetrag."""
    text = """ING-DiBa
Dividendengutschrift
ISIN (WKN) DE0007164600 (716460)
Wertpapierbezeichnung Muster AG
Nominale 10 Stück
Dividende pro Stück 3,00 EUR
Brutto EUR 30,00
Gesamtbetrag zu Ihren Gunsten EUR 30,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 22.05.2026
Direkt-Depot Nr.: 1234567890
KapSt-pflichtiger Kapitalertrag 30,00 EUR
Mit Verrechnungstopf ausländ. Quellenst. verrechnet -1,50 EUR
Mit Sparer-Pauschbetrag verrechnet -24,00 EUR
Bemessungsgrundlage für KapSt vor QuSt 6,00 EUR
Auf Kapitalertrag angerechn. ausl. QuSt 6,00 EUR
"""
    document = source(text, "ing-dividende-qust-topf")
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    validate_parsed_document(result)
    tax, = result.events[0].tax_events
    assert [(item.kind, item.amount) for item in tax.components] == [
        ("CAPITAL_GAINS_TAX", Decimal("0")), ("SOLIDARITY_SURCHARGE", Decimal("0"))]
    assert all(len(item.evidence_ids) == 2 for item in tax.components)
    assert tax.gross_income == Decimal("30.00")
    assert (tax.taxable_amount, tax.exemption_order_used) == (Decimal("30.00"), Decimal("24.00"))


def test_foreign_tax_credit_covering_only_part_of_basis_keeps_tax_unknown_0_69_4():
    """0.69.4: angerechnete Quellensteuer kleiner als die Bemessungsgrundlage ohne Steuerzeile → keine erfundene 0."""
    text = """ING-DiBa
Dividendengutschrift
ISIN (WKN) DE0007164600 (716460)
Wertpapierbezeichnung Muster AG
Nominale 10 Stück
Dividende pro Stück 3,00 EUR
Brutto EUR 30,00
Gesamtbetrag zu Ihren Gunsten EUR 30,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 22.05.2026
Direkt-Depot Nr.: 1234567890
KapSt-pflichtiger Kapitalertrag 30,00 EUR
Bemessungsgrundlage für KapSt vor QuSt 30,00 EUR
Auf Kapitalertrag angerechn. ausl. QuSt 6,00 EUR
"""
    document = source(text, "ing-dividende-qust-teil")
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    validate_parsed_document(result)
    tax, = result.events[0].tax_events
    assert tax.components == ()


def test_advance_tax_without_charge_is_tax_information_without_cash_4_40():
    """4.40: Vorabpauschale „zu Ihren Gunsten EUR 0,00“, Satz „per Stück … EUR“, ohne Valuta → Steuerinformation ohne Geld."""
    text = """ING-DiBa
Vorabpauschale
ISIN (WKN) IE00BP3QZ825 (A12ATF)
Wertpapierbezeichnung Muster Welt Momentum
Nominale 12,34567 Stück
Vorabpauschale per Stück 0,12345678 EUR
Vorabpauschale mit Teilfreist. per St. 0,08641975 EUR
Ex-Tag 02.01.2026
Zahltag 02.01.2026
Gesamtbetrag zu Ihren Gunsten EUR 0,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Direkt-Depot Nr.: 1234567890
Vorabpauschale gem. § 18 InvStG 1,52 EUR
abzgl. Teilfreistellungsbetrag 30,00 % 0,46 EUR
KapSt-pflichtiger Kapitalertrag 1,06 EUR
Mit Sparer-Pauschbetrag verrechnet -1,06 EUR
"""
    document = source(text, "ing-vap-null")
    registry = default_registry()
    detection = registry.select(document)
    assert (detection.plugin_id, detection.handler_id) == ("user.ing-wertpapiere", "vorabpauschale")
    result = registry.parse(document, detection)
    validate_parsed_document(result)
    event = result.events[0]
    assert event.kind == "ADVANCE_TAX" and event.cash_movements == ()
    assert event.event_date.isoformat() == "2026-01-02"
    assert event.tax_events[0].taxable_basis == Decimal("1.06")
    tax = event.tax_events[0]
    assert (tax.exemption_order_used, tax.taxable_amount, tax.tax_year) == (Decimal("1.06"), Decimal("1.06"), 2026), "4.46"
    assert tax.exemption_order_used_evidence_ids and tax.accrual_date.isoformat() == "2026-01-02"
    assert result.attributes["per_unit"] == "0,12345678"


def test_negative_advance_tax_correction_keeps_sign_4_40():
    """4.40: Korrekturmitteilung mit negativer Vorabpauschale; der steuerpflichtige Ertrag bleibt negativ."""
    text = """ING-DiBa
Vorabpauschale
ISIN (WKN) IE00BP3QZ825 (A12ATF)
Wertpapierbezeichnung Muster Welt Momentum
Nominale 12,34567 Stück
Vorabpauschale per Stück 0,12345678 EUR
Ex-Tag 02.01.2026
Zahltag 02.01.2026
Gesamtbetrag zu Ihren Gunsten EUR 0,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Direkt-Depot Nr.: 1234567890
Vorabpauschale gem. § 18 InvStG -1,52 EUR
KapSt-pflichtiger Kapitalertrag -1,06 EUR
Mit Sparer-Pauschbetrag verrechnet 1,06 EUR
"""
    document = source(text, "ing-vap-negativ")
    registry = default_registry()
    detection = registry.select(document)
    result = registry.parse(document, detection)
    validate_parsed_document(result)
    event = result.events[0]
    assert event.kind == "ADVANCE_TAX" and event.cash_movements == ()
    assert event.tax_events[0].taxable_basis == Decimal("-1.06")
    assert event.tax_events[0].exemption_order_used == Decimal("-1.06"), "4.46: Korrektur gibt Pauschbetrag zurück"


def test_zero_advance_tax_has_zero_exemption_usage_4_46():
    """4.46: Vorabpauschale 0,00 ohne Verrechnungszeile → Freistellungsverbrauch belegt 0 (nicht unbekannt)."""
    text = """ING-DiBa
Vorabpauschale
ISIN (WKN) IE00BP3QZ825 (A12ATF)
Wertpapierbezeichnung Muster Welt Momentum
Nominale 12,34567 Stück
Zahltag 02.01.2026
Vorabpauschale gem. § 18 InvStG EUR 0,00
KapSt-pflichtiger Kapitalertrag EUR 0,00
Gesamtbetrag zu Ihren Gunsten EUR 0,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Direkt-Depot Nr.: 1234567890
Der ermittelte Wert für die Vorabpauschale beträgt 0,00 EUR. Es erfolgt daher keine Steuerbelastung.
"""
    document = source(text, "ing-vap-null-wert")
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    validate_parsed_document(result)
    tax = result.events[0].tax_events[0]
    assert tax.exemption_order_used == Decimal("0") and tax.exemption_order_used_evidence_ids


def test_interim_depot_statement_per_date_is_a_snapshot_4_41():
    """4.41: „Depotauszug per TT.MM.JJJJ“ wird wie der Jahresdepotauszug als Depotbestand gelesen."""
    text = STATEMENT.replace("Jahresdepotauszug", "Depotauszug per 30.06.2026").replace("zum 31.12.2026 abgeschlossene Aufstellung\n", "")
    result = parse_statement(source(text, "ing-depotauszug"))
    snapshot, = result.depot_snapshots
    assert snapshot.as_of.value.isoformat() == "2026-06-30"
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    unrecognized = text.replace("Gesamtkurswert", "1,00 Stück Muster AG ohne erkennbares Layout\nISIN (WKN): DE0007164600 (716460)\n"
                                "Gesamtkurswert").replace("Anzahl Posten: 1", "Anzahl Posten: 2")
    unknown = parse_statement(source(unrecognized, "ing-depotauszug-lucke"))
    assert unknown.depot_snapshots[0].completeness.value is not SnapshotCompleteness.COMPLETE
    assert any(issue.code == "ING_POSITIONSZEILE_UNERKANNT" for issue in unknown.issues)


MISSING_PRICE = "30 Stück Muster AG Kurs fehlt\nInhaber-Bezugsrechte\nISIN (WKN): DE0007164600 (716460)\nLetzte Fälligkeit: 10.07.2026\n"


def test_statement_position_without_price_is_counted_with_unknown_value_4_52():
    """4.52: „Kurs fehlt“ – Stückzahl belegt, Kurs/Kurswert unbekannt; vollständig über Summe und Postenanzahl."""
    text = STATEMENT.replace("Gesamtkurswert", MISSING_PRICE + "Gesamtkurswert").replace("Anzahl Posten: 1", "Anzahl Posten: 2")
    result = parse_statement(source(text, "ing-kurs-fehlt"))
    snapshot, = result.depot_snapshots
    assert snapshot.completeness.value == SnapshotCompleteness.COMPLETE
    assert not result.issues
    rights = next(p for p in snapshot.positions if p.security_id.value == "DE0007164600")
    assert rights.quantity.value == Decimal("30")
    assert rights.security_name.value == "Muster AG"
    assert all(isinstance(item.value, MissingValue) for item in (rights.market_value, rights.price, rights.currency, rights.price_date))
    excerpts = {item.evidence_id: item.excerpt for item in result.evidence}
    assert excerpts[rights.quantity.evidence_ids[0]] == "30 Stück Muster AG Kurs fehlt"
    # Ohne Postenanzahl bleibt die Liste unbelegt; eine abweichende Anzahl wird wie bisher abgelehnt.
    snapshot = parse_statement(source(text.replace("Anzahl Posten: 2\n", ""), "ing-kurs-fehlt-ohne-anzahl")).depot_snapshots[0]
    assert snapshot.completeness.value is not SnapshotCompleteness.COMPLETE
    with pytest.raises(ValueError):
        parse_statement(source(text.replace("Anzahl Posten: 2", "Anzahl Posten: 3"), "ing-kurs-fehlt-anzahl"))


def parse_ing(text, identity):
    document = source(text, identity)
    registry = default_registry()
    result = registry.parse(document, registry.select(document))
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value == "ERROR"]
    assert all(item.excerpt in document.pages[item.page_number - 1].text for item in result.evidence)
    return result


JOINT_DIVIDEND = """ING-DiBa
Dividendengutschrift
ISIN (WKN) DE000BASF111 (BASF11)
Wertpapierbezeichnung BASF SE
Nominale 10,00 Stück
Zahltag 03.07.2026
Brutto EUR 20,00
KapSt anteilig 50,00 % 25,00% EUR 1,00
Solidaritätszuschlag 5,50% EUR 0,05
KapSt anteilig 50,00 % 25,00% EUR 1,00
Solidaritätszuschlag 5,50 % EUR 0,05
Gesamtbetrag zu Ihren Gunsten EUR 17,90
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 03.07.2026
Direkt-Depot Nr.: 1234567890
KapSt-pflichtiger Kapitalertrag 20,00 EUR
Bemessungsgrundlage für KapSt 8,00 EUR
Bemessungsgrundlage für KapSt anteilig 50,00% 4,00 EUR
Bemessungsgrundlage für KapSt anteilig 50,00% 4,00 EUR
Sparer-Pauschbetrag vor Ertrag 12,00 EUR
Sparer-Pauschbetrag nach Ertrag 0,00 EUR
"""


def test_joint_depot_allowance_used_from_before_and_after_state_ing_i1():
    """ING I1: ohne Zeile „Mit Sparer-Pauschbetrag verrechnet“ ist der Verbrauch = Stand vor − nach Ertrag (beide Fundstellen)."""
    result = parse_ing(JOINT_DIVIDEND, "ing-i1")
    tax, = result.events[0].tax_events
    assert tax.exemption_order_used == Decimal("12.00")
    assert len(tax.exemption_order_used_evidence_ids) == 2
    state, = result.loss_offsets
    assert (state.pots[0].before, state.pots[0].after) == (Decimal("12.00"), Decimal("0.00"))


def test_allowance_state_only_once_or_missing_stays_unknown_ing_i1():
    """ING I1: fehlt ein Stand (oder ist er doppelt gedruckt), bleibt der Verbrauch unbekannt – nie 0."""
    missing = parse_ing(JOINT_DIVIDEND.replace("Sparer-Pauschbetrag nach Ertrag 0,00 EUR\n", ""), "ing-i1-fehlt")
    assert missing.events[0].tax_events[0].exemption_order_used is MissingValue.UNKNOWN
    twice = parse_ing(JOINT_DIVIDEND + "Sparer-Pauschbetrag vor Ertrag 15,00 EUR\n", "ing-i1-doppelt")
    assert twice.events[0].tax_events[0].exemption_order_used is MissingValue.UNKNOWN


def sale_text(extra, total="99,00", taxes=""):
    text = (FIXTURES / "verkauf" / "current-v1" / "source.txt").read_text(encoding="utf-8")
    text = text.replace("Endbetrag zu Ihren Gunsten EUR 99,00", taxes + "Endbetrag zu Ihren Gunsten EUR " + total)
    return text + extra


def test_sale_with_allowance_offset_reads_tax_details_ing_i2():
    """ING I2: Verkauf mit Gewinn – steuerpflichtiger Ertrag, verrechneter Pauschbetrag, angerechnete QuSt, Topfstände."""
    result = parse_ing(sale_text(
        "Veräußerungsgewinn nach Differenzmethode 60,00 EUR\n"
        "KapSt-pflichtiger Kapitalertrag 60,00 EUR\n"
        "Mit Sparer-Pauschbetrag verrechnet 20,00 EUR\n"
        "Mit Verrechnungstopf ausländ. Quellensteuer verrechnet -2,00 EUR\n"
        "Auf Kapitalertrag angerechn. ausl. QuSt -2,00 EUR\n"
        "Bemessungsgrundlage für KapSt 40,00 EUR\n"
        "Verrechnungstopf ausländ. Quellensteuer vor Geschäft 2,00 EUR\n"
        "Verrechnungstopf ausländ. Quellensteuer nach Geschäft 0,00 EUR\n"
        "Verrechnungstopf Aktien vor Geschäft 30,00 EUR\n"
        "Verrechnungstopf Aktien nach Geschäft 12,00 EUR\n"
        "Sparer-Pauschbetrag nach Geschäft 0,00 EUR\n",
        total="90,47", taxes="Kapitalertragsteuer 25,00 % EUR 8,00\nSolidaritätszuschlag 5,50 % EUR 0,53\n"), "ing-i2")
    tax, = result.events[0].tax_events
    assert (tax.taxable_amount, tax.exemption_order_used, tax.creditable_foreign_tax) == (
        Decimal("60.00"), Decimal("20.00"), Decimal("2.00"))
    assert tax.exemption_order_used_evidence_ids and tax.creditable_foreign_tax_evidence_ids
    state, = result.loss_offsets
    pots = {pot.pot.value: (pot.before, pot.after) for pot in state.pots}
    assert pots["EXEMPTION_REMAINING"] == (MissingValue.UNKNOWN, Decimal("0.00"))
    assert pots["FOREIGN_TAX"] == (Decimal("2.00"), Decimal("0.00"))
    assert pots["STOCK_LOSSES"] == (Decimal("30.00"), Decimal("12.00"))
    assert state.value_date == result.events[0].trades[0].value_date
    with_stock_offset = parse_ing(sale_text(
        "Veräußerungsgewinn nach Differenzmethode 60,00 EUR\n"
        "Mit Verrechnungstopf Aktien verrechnet -20,00 EUR\n"
        "KapSt-pflichtiger Kapitalertrag 40,00 EUR\n"), "ing-stock-gain")
    booked, = with_stock_offset.events[0].tax_events
    assert booked.assessment_basis == Decimal("60.00")
    assert booked.taxable_amount == Decimal("40.00")
    assert booked.assessment_basis_evidence_ids


def test_sale_gain_without_tax_is_tax_information_and_loss_has_none_ing_i2():
    """ING I2: Gewinn ohne Steuerzeile → Steuerinformation, Verbrauch ohne Verrechnungszeile unbekannt; Verlust → kein Steuerereignis."""
    gain = parse_ing(sale_text("KapSt-pflichtiger Kapitalertrag 5,00 EUR\nSparer-Pauschbetrag nach Geschäft 95,00 EUR\n"), "ing-i2-gewinn")
    tax, = gain.events[0].tax_events
    assert tax.kind == "INCOME_TAX_STATUS" and tax.taxable_amount == Decimal("5.00")
    assert tax.exemption_order_used is MissingValue.UNKNOWN
    loss = parse_ing(sale_text("Veräußerungsverlust nach Differenzmethode -5,00 EUR\nSparer-Pauschbetrag nach Geschäft 95,00 EUR\n"), "ing-i2-verlust")
    assert loss.events[0].tax_events == ()


def test_sale_loss_or_fully_offset_gain_without_tax_line_has_zero_tax_0_70_0():
    """0.70.0: Verlust, der in den Aktientopf geht, bzw. Gewinn, den Verlusttopf und Pauschbetrag vollständig decken,
    ohne Steuerzeile → KapSt/Soli belegt 0 (Fundstellen: Verlust- bzw. Ertrags- und Verrechnungszeilen)."""
    loss = parse_ing(sale_text("Veräußerungsverlust nach Differenzmethode -5,00 EUR\n"
                               "Mit Verrechnungstopf Aktien verrechnet 5,00 EUR\n"
                               "Verrechnungstopf Aktien vor Geschäft 0,00 EUR\nVerrechnungstopf Aktien nach Geschäft 5,00 EUR\n"), "ing-070-verlust")
    gain = parse_ing(sale_text("Veräußerungsgewinn nach Differenzmethode 8,00 EUR\n"
                               "KapSt-pflichtiger Kapitalertrag 8,00 EUR\n"
                               "Mit Verrechnungstopf Aktien verrechnet -6,00 EUR\n"
                               "Mit Sparer-Pauschbetrag verrechnet 2,00 EUR\n"), "ing-070-gewinn")
    for result, evidence in ((loss, 1), (gain, 3)):
        validate_parsed_document(result)
        tax, = result.events[0].tax_events
        assert [(item.kind, item.amount) for item in tax.components] == [
            ("CAPITAL_GAINS_TAX", Decimal("0")), ("SOLIDARITY_SURCHARGE", Decimal("0"))]
        assert all(len(item.evidence_ids) == evidence for item in tax.components)


def test_sale_gain_partly_offset_or_loss_without_pot_line_keeps_tax_unknown_0_70_0():
    """0.70.0: Gewinn nur teilweise gedeckt bzw. Verlust ohne Verrechnungszeile → keine erfundene 0."""
    partial = parse_ing(sale_text("KapSt-pflichtiger Kapitalertrag 8,00 EUR\nMit Verrechnungstopf Aktien verrechnet -6,00 EUR\n"), "ing-070-teil")
    assert all(not tax.components for tax in partial.events[0].tax_events)
    loss = parse_ing(sale_text("Veräußerungsverlust nach Differenzmethode -5,00 EUR\n"), "ing-070-ohne-topf")
    assert loss.events[0].tax_events == ()


def test_tax_exempt_credit_has_zero_tax_0_70_0():
    """0.70.0: „Die Gutschrift erfolgt steuerfrei“ ohne Steuerzeile → KapSt/Soli belegt 0, Brutto = Gesamtbetrag."""
    text = """ING-DiBa
Ertragsgutschrift
ISIN (WKN) DE0007164600 (716460)
Wertpapierbezeichnung Muster AG
Nominale 10,00 Stück
Zins-/Dividendensatz 0,10 EUR
Zahltag 07.09.2026
Brutto EUR 1,00
Gesamtbetrag zu Ihren Gunsten EUR 1,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 07.09.2026
Kapitalertrag i.S.d. §20 ESTG tarifbesteuert
Die Barabfindung wurde verzinst. Die Gutschrift erfolgt
steuerfrei, muss aber in Ihrer ESt-Erklärung angegeben werden.
Direkt-Depot Nr.: 1234567890
"""
    result = parse_ing(text, "ing-070-steuerfrei")
    validate_parsed_document(result)
    tax, = result.events[0].tax_events
    assert [(item.kind, item.amount) for item in tax.components] == [
        ("CAPITAL_GAINS_TAX", Decimal("0")), ("SOLIDARITY_SURCHARGE", Decimal("0"))]
    assert tax.gross_income == Decimal("1.00")
    plain = parse_ing(text.replace("Die Gutschrift erfolgt\nsteuerfrei, muss", "Die Gutschrift muss"), "ing-070-ohne-hinweis")
    assert all(not tax.components for tax in plain.events[0].tax_events)


def test_fund_distribution_partial_exemption_rate_ing_i3():
    """ING I3: „abzgl. Teilfreistellungsbetrag 30,00 %“ einer Fondsausschüttung ergibt den Teilfreistellungssatz."""
    text = """ING-DiBa
Ertragsgutschrift
ISIN (WKN) LU0629459743 (A1JA1R)
Wertpapierbezeichnung Muster Welt Fonds
Nominale 10,00000 Stück
Ertragsausschüttung per Stück 0,8160 EUR
Zahltag 18.08.2026
Brutto EUR 8,16
Gesamtbetrag zu Ihren Gunsten EUR 8,16
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Valuta 20.08.2026
Direkt-Depot Nr.: 1234567890
Ausschüttung gem § 2 Abs. 11 InvStG 8,16 EUR
abzgl. Teilfreistellungsbetrag 30,00 % 2,45 EUR
KapSt-pflichtiger Kapitalertrag 5,71 EUR
Mit Sparer-Pauschbetrag verrechnet -5,71 EUR
"""
    tax, = parse_ing(text, "ing-i3").events[0].tax_events
    assert tax.partial_exemption_rate == Decimal("0.3")
    without = parse_ing(text.replace("abzgl. Teilfreistellungsbetrag 30,00 % 2,45 EUR\n", ""), "ing-i3-ohne")
    assert without.events[0].tax_events[0].partial_exemption_rate is MissingValue.UNKNOWN


ADVANCE_OLD = """ING-DiBa
Vorabpauschale
ISIN (WKN) IE00BP3QZ825 (A12ATF)
Wertpapierbezeichnung Muster Welt Momentum
Nominale 12,34567 Stück
Ex-Tag 02.01.2026
Zahltag 02.01.2026
Gesamtbetrag zu Ihren Gunsten EUR 0,00
Abrechnungs-IBAN DE11 1111 1111 1111 1111 11
Direkt-Depot Nr.: 1234567890
Vorabpauschale gem. § 18 InvStG EUR {advance}
abzgl. Teilfreistellungsbetrag 30,00 % EUR {partial}
KapSt-pflichtiger Kapitalertrag EUR {taxable}
Mit Sparer-Pauschbetrag verrechnet {offset} EUR
"""


def test_older_advance_tax_format_currency_before_amount_ing_i4():
    """ING I4: „Vorabpauschale gem. § 18 InvStG EUR x“ – Vorabpauschale vor Teilfreistellung und Satz werden gelesen."""
    tax, = parse_ing(ADVANCE_OLD.format(advance="1,52", partial="0,46", taxable="1,06", offset="-1,06"), "ing-i4").events[0].tax_events
    assert (tax.advance_before_partial_exemption, tax.partial_exemption_rate) == (Decimal("1.52"), Decimal("0.3"))
    assert tax.exemption_order_used == Decimal("1.06")


def test_older_advance_tax_correction_keeps_negative_sign_ing_i4():
    """ING I4: Korrekturmitteilung im älteren Format – negative Vorabpauschale bleibt negativ, Pauschbetrag wird zurückgegeben."""
    tax, = parse_ing(ADVANCE_OLD.format(advance="-1,52", partial="-0,46", taxable="-1,06", offset="1,06"), "ing-i4-korr").events[0].tax_events
    assert (tax.advance_before_partial_exemption, tax.taxable_amount, tax.exemption_order_used) == (
        Decimal("-1.52"), Decimal("-1.06"), Decimal("-1.06"))
