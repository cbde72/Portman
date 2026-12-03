from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from datetime import datetime

from portman_parsers.api import PdfDocument, PdfPage
from portman_v10.application.contracts import ImportDocumentResult, ImportJob, ImportPreview
from portman_v10.infrastructure.parser_adapter import PortmanParserAdapter
from portman_v10.infrastructure.preview_codec import decode_preview, encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore


class PbbParserHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = SQLiteStore(self.root / "handoff.sqlite")
        self.store.migrate()
        self.adapter = PortmanParserAdapter(self.store)

    def _parse(self, text):
        document = PdfDocument("pbb-handoff", "a" * 64,
                               (PdfPage(1, text, "synthetic#1"),), "synthetic.pdf")
        with patch("portman_v10.infrastructure.parser_adapter.extract_pdf", return_value=document):
            return self.adapter.parse_path("pbb-handoff", str(self.root / "synthetic.pdf"), "synthetic.pdf")

    def test_pbb_statement_cash_and_balances_reach_preview_and_roundtrip(self):
        text = """pbb direkt
Kontoauszug Nr.: 001/2025
Kontonummer: 1234567890 dazugeh. IBAN: DE89370400440532013000
Kontenart: Tagesgeldkonto
Alter Saldo vom 31.12.2024 in EUR 100,00+
02.01. 02.01. Zinsabschluss 01.10.2024 - 31.12.2024 0,12+
Neuer Saldo 31.12.2025 Nr. 001/2025 Währung EUR 100,12+
"""
        document, items, _warnings = self._parse(text)
        self.assertEqual(document.status, "needs_review")
        self.assertEqual(len(items), 1)
        item = items[0]
        # 3. Dezember 2026: Auszugszeilen als Geldbuchung, Vorgang im Verwendungszweck; Richtung bleibt Zinsgutschrift.
        self.assertEqual(item.kind, "CASH_BOOKING")
        self.assertTrue(item.purpose.startswith("Zinsabschluss"))
        self.assertEqual(item.movements[0].amount.text, "0.12")
        self.assertEqual(item.movements[0].direction, "INTEREST_CREDIT")
        self.assertEqual(item.movements[0].status, "ACTUAL")
        self.assertTrue(item.movements[0].status_evidence_ids)
        self.assertEqual(item.movements[0].booking_date.isoformat(), "2025-01-02")
        self.assertEqual(item.movements[0].value_date.isoformat(), "2025-01-02")
        self.assertEqual(len(item.balance_checks), 2)
        self.assertTrue(all(check.reported_amount for check in item.balance_checks))
        restored = decode_preview(encode_preview(ImportPreview("pbb-import", 1, 0, items, (document,))))
        self.assertEqual(restored.items[0].movements[0].amount.text, "0.12")
        self.assertEqual(restored.items[0].movements[0].status_evidence_ids,
                         item.movements[0].status_evidence_ids)
        self.assertEqual(restored.items[0].movements[0].booking_date, item.movements[0].booking_date)
        self.assertEqual(restored.items[0].movements[0].value_date_evidence_ids,
                         item.movements[0].value_date_evidence_ids)
        self.assertEqual([check.reported_amount.text for check in restored.items[0].balance_checks], ["100", "100.12"])

        documents_root = self.root / "documents"
        documents_root.mkdir(exist_ok=True)
        (documents_root / "synthetic.pdf").write_bytes(b"synthetic test PDF")
        self.store.register_document(document_id="pbb-handoff", digest="a" * 64,
                                     name="synthetic.pdf", relative_path="documents/synthetic.pdf",
                                     media_type="application/pdf", imported_at=datetime.now().astimezone().isoformat())
        queued = ImportJob("pbb-job", "pbb-sqlite", "queued", 0, 1, document_count=1)
        self.store.create_import_job(queued, ("pbb-handoff",), None, "0.35.2", "0.17", "1.23.0")
        parsed_job = ImportJob("pbb-job", "pbb-sqlite", "needs_review", 100, 2,
                               document_count=1, completed_documents=1)
        result = ImportDocumentResult("pbb-handoff", "synthetic.pdf", "needs_review",
                                      "Kontoauszug", document.plugin_id, document.plugin_version,
                                      document.handler_id, document.parser_schema_version,
                                      parser_package_version=document.parser_package_version,
                                      parser_api_version=document.parser_api_version)
        self.store.save_import_progress(parsed_job, (result,), encode_preview(restored), data_revision=1)
        stored = decode_preview(self.store.load_import_preview_json("pbb-sqlite"))
        self.assertEqual(stored.items[0].movements[0].status_evidence_ids,
                         item.movements[0].status_evidence_ids)
        self.assertEqual(stored.items[0].movements[0].booking_date, item.movements[0].booking_date)
        self.assertEqual(stored.items[0].movements[0].value_date_evidence_ids,
                         item.movements[0].value_date_evidence_ids)

    def test_pbb_tax_component_amount_and_evidence_reach_preview(self):
        document, items, _warnings = self._parse("""pbb direkt
Garching, 31.12.2024
Steueroptimierung zum Jahresende 2024
Erstattung in Höhe von 68,55 EUR
Kapitalertragsteuer 64,27 EUR
Solidaritätszuschlag 3,53 EUR
Kirchensteuer 0,75 EUR
Transaktions-Nr. 123456
""")
        self.assertEqual(len(items), 1)
        item = items[0]
        values = {component.kind: component for component in item.components}
        self.assertEqual(values["CAPITAL_GAINS_TAX_REFUND"].amount.text, "64.27")
        self.assertTrue(values["CAPITAL_GAINS_TAX_REFUND"].source_evidence_ids)
        evidence_ids = {evidence.evidence_id for evidence in item.source_evidence}
        self.assertTrue(set(values["CAPITAL_GAINS_TAX_REFUND"].source_evidence_ids) <= evidence_ids)
        self.assertIn(("bank_reference", "123456"), item.references)
        self.assertFalse(item.movements)
        restored = decode_preview(encode_preview(ImportPreview("pbb-tax", 1, 0, items, (document,))))
        restored_component = next(component for component in restored.items[0].components
                                  if component.kind == "CAPITAL_GAINS_TAX_REFUND")
        self.assertEqual(restored_component.source_evidence_ids,
                         values["CAPITAL_GAINS_TAX_REFUND"].source_evidence_ids)

    def test_fnz_advance_tax_keeps_year_isin_amount_and_evidence(self):
        document, items, _warnings = self._parse("""FNZ Bank
Depot-Nr. 99129663176
Steuerbescheinigung 2025
Vorabpauschale in Depotposition 99129663176.02
IE0032077012 - Invesco Nasdaq ETF
Ref. Nr. 0400139766/22012025, Buchungsdatum 22.01.2025 EUR
Ertrag KESt SolZ KiSt VVT Ausl. QueSt Betrag
12,96Vorabpauschale
Summe Bruttoertrag 12,96
""")
        self.assertEqual(document.handler_id, "vorabpauschale")
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.kind, "information")
        self.assertIn(("security_isin", "IE0032077012"), item.references)
        self.assertIn(("tax_security_isin", "IE0032077012"), item.references)
        detail = next(component for component in item.components
                      if component.category == "tax_detail" and component.kind == "advance_before_partial_exemption")
        self.assertEqual((detail.amount.text, detail.tax_year), ("12.96", 2025))
        self.assertTrue(detail.source_evidence_ids)
        self.assertTrue(all(evidence_id in {e.evidence_id for e in item.source_evidence}
                            for evidence_id in detail.source_evidence_ids))


if __name__ == "__main__":
    unittest.main()
