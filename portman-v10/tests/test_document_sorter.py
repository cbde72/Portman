from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from portman_v10.application.document_sorter import DocumentAssignment, DocumentSorter, SortCancelled, SortDocument, file_digest, folder_component
from portman_v10.infrastructure.document_classifier import PdfDocumentClassifier, document_year


def make_pdf(path, text):
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=595,height=842)
    font = DictionaryObject({NameObject("/Type"):NameObject("/Font"),NameObject("/Subtype"):NameObject("/Type1"),NameObject("/BaseFont"):NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"):DictionaryObject({NameObject("/F1"):writer._add_object(font)})})
    stream = DecodedStreamObject()
    commands = ["BT /F1 12 Tf 50 780 Td 16 TL"]
    for line in text.splitlines():
        escaped = line.replace("\\","\\\\").replace("(","\\(").replace(")","\\)")
        commands.append(f"({escaped}) Tj T*")
    commands.append("ET")
    stream.set_data("\n".join(commands).encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    page[NameObject("/MediaBox")] = ArrayObject(page.mediabox)
    with path.open("wb") as handle:
        writer.write(handle)


class DocumentSorterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name)/"history"
        self.source.mkdir()
        self.target = self.source/"Bankdokumente"
        self.assignment = DocumentAssignment("Testbank","Kontoauszug","2025","Testzuordnung")
        self.sorter = DocumentSorter(NS(classify=lambda path:self.assignment))

    def document(self, name="beleg.pdf", content=b"synthetisch"):
        source = self.source/name
        source.parent.mkdir(parents=True,exist_ok=True)
        source.write_bytes(content)
        return self.sorter.inspect(source)

    def test_scan_is_read_only_recursive_and_excludes_archive(self):
        self.document()
        self.document("unterordner/zweiter.PDF")
        self.document("Bankdokumente/alt.pdf")
        (self.source/"text.txt").write_text("bleibt erhalten")
        found = list(self.sorter.find_pdfs(self.source,self.target))
        self.assertEqual({path.name for path in found},{"beleg.pdf","zweiter.PDF"})
        self.assertEqual([path.name for path in self.sorter.find_pdfs(self.source,self.target,False)],["beleg.pdf"])
        self.assertEqual({path.name for path in self.source.rglob("*") if path.is_file()},
                         {"beleg.pdf","zweiter.PDF","alt.pdf","text.txt"})
        with self.assertRaisesRegex(ValueError,"Quellordner"):
            list(self.sorter.find_pdfs(self.target,self.target))

    def test_copy_preserves_original_and_old_files_and_checks_identical_content(self):
        document = self.document()
        original_time = document.source.stat().st_mtime_ns
        result = self.sorter.copy(document,self.target)
        expected = self.target/"Testbank"/"Kontoauszug"/"2025"/"beleg.pdf"
        self.assertEqual(result.target,expected)
        self.assertEqual(expected.read_bytes(),b"synthetisch")
        self.assertEqual(document.source.read_bytes(),b"synthetisch")
        self.assertEqual(document.source.stat().st_mtime_ns,original_time)
        old_time = expected.stat().st_mtime_ns
        self.assertEqual(self.sorter.copy(document,self.target).status,"Bereits vorhanden")
        self.assertEqual(expected.stat().st_mtime_ns,old_time)
        renamed = self.document("anderer_name.pdf")
        self.assertEqual(self.sorter.copy(renamed,self.target).status,"Bereits vorhanden")
        self.assertEqual(len(list(expected.parent.glob("*.pdf"))),1)

    def test_name_conflict_creates_numbered_copy_without_overwriting(self):
        document = self.document(content=b"neu")
        folder = self.target/"Testbank"/"Kontoauszug"/"2025"
        folder.mkdir(parents=True)
        (folder/"beleg.pdf").write_bytes(b"alt")
        result = self.sorter.copy(document,self.target)
        self.assertEqual(result.target.name,"beleg (2).pdf")
        self.assertEqual((folder/"beleg.pdf").read_bytes(),b"alt")
        self.assertEqual(result.target.read_bytes(),b"neu")
        self.sorter.begin_copy()
        self.assertEqual(self.sorter.copy(document,self.target).status,"Bereits vorhanden")

    def test_changed_source_is_rejected_and_incomplete_assignment_is_not_copied(self):
        document = self.document()
        document.source.write_bytes(b"nachtraeglich geaendert")
        with self.assertRaisesRegex(ValueError,"verändert"):
            self.sorter.copy(document,self.target)
        self.assertFalse(self.target.exists())
        incomplete = SortDocument(document.source,file_digest(document.source),DocumentAssignment())
        with self.assertRaisesRegex(ValueError,"unvollständig"):
            self.sorter.copy(incomplete,self.target)
        corrected = self.sorter.assign(incomplete,"Neue Bank","Finanzreport","2024")
        self.assertEqual(self.sorter.copy(corrected,self.target).status,"Kopiert")

    def test_cancelled_and_failed_copy_never_remove_existing_files(self):
        document = self.document()
        cancel = Event()
        cancel.set()
        with self.assertRaises(SortCancelled):
            self.sorter.copy(document,self.target,cancel)
        self.assertTrue(document.source.exists())
        with patch("portman_v10.application.document_sorter.os.fsync",side_effect=OSError("synthetischer Schreibfehler")):
            with self.assertRaises(OSError):
                self.sorter.copy(document,self.target)
        self.assertEqual(list(self.target.rglob("*.pdf")),[])
        self.assertEqual(document.source.read_bytes(),b"synthetisch")

    def test_folder_names_cannot_escape_and_year_is_validated(self):
        document = self.document()
        for year in ("", "2025/../2026", "../2025", "202", "0000"):
            with self.subTest(year=year), self.assertRaises(ValueError):
                self.sorter.assign(document,"Bank","Typ",year)
        self.assertEqual(folder_component("FNZ / Finvesto"),"FNZ _ Finvesto")
        self.assertEqual(folder_component("CON"),"_CON")
        with self.assertRaises(ValueError):
            folder_component("..")
        corrected = self.sorter.assign(document,"../Bank","Test:Typ","2025")
        result = self.sorter.copy(corrected,self.target)
        self.assertTrue(result.target.resolve().is_relative_to(self.target.resolve()))

    def test_linked_source_or_archive_directory_is_not_followed(self):
        document = self.document()
        link = self.source/"verknuepft.pdf"
        try:
            link.symlink_to(document.source)
        except OSError:
            self.skipTest("Symlinks benötigen auf diesem Windows-System besondere Rechte.")
        self.assertNotIn(link,list(self.sorter.find_pdfs(self.source,self.target)))
        external = Path(self.tmp.name)/"anderes_verzeichnis"
        external.mkdir()
        self.target.mkdir()
        (self.target/"Testbank").symlink_to(external,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,"Verknüpfung"):
            self.sorter.copy(document,self.target)
        self.assertEqual(list(external.iterdir()),[])

    def test_detected_target_link_is_rejected_before_copying(self):
        document = self.document()
        with patch("portman_v10.application.document_sorter._linked",side_effect=lambda path:path == self.target/"Testbank"):
            with self.assertRaisesRegex(ValueError,"Verknüpfung"):
                self.sorter.copy(document,self.target)
        self.assertFalse(self.target.exists())
        self.assertTrue(document.source.exists())

    def test_document_year_prefers_parser_document_date_and_marks_conflicts(self):
        def result(**kwargs):
            return NS(attributes={},evidence=(),depot_snapshots=(),account_sections=(),annual_tax_statements=(),events=(),**kwargs)
        data = result()
        data.attributes = {"document_date":"04.01.2026","tax_year":"2025"}
        data.events = (NS(event_date=date(2025,12,31)),)
        self.assertEqual(document_year(data)[0],"2026")
        data.attributes["statement_date"] = "2025-12-31"
        self.assertEqual(document_year(data)[0],"")
        data.attributes = {}
        data.events = ()
        data.evidence = (NS(field="document_date",excerpt="Ausgestellt am 05.01.2026"),)
        self.assertEqual(document_year(data)[0],"2026")
        data.evidence = ()
        data.annual_tax_statements = (NS(tax_year=2025),)
        self.assertEqual(document_year(data)[0],"2025")
        self.assertIn("Steuerjahr",document_year(data)[1])

    def test_real_pdf_text_extraction_unknown_and_encrypted_documents(self):
        classifier = PdfDocumentClassifier()
        source = self.source/"irrefuehrender_name_1999.pdf"
        make_pdf(source,"Synthetisches Testdokument\nDatum 12.12.2025\nKeine Bank")
        document = classifier.extract_pdf(source)
        self.assertIn("12.12.2025",document.text)
        self.assertFalse(classifier.classify(source).complete)
        from pypdf import PdfReader, PdfWriter
        writer = PdfWriter()
        writer.append(PdfReader(source))
        writer.encrypt("nur-test")
        encrypted = self.source/"verschluesselt.pdf"
        writer.write(encrypted)
        self.assertIn("kennwortgeschützt",classifier.classify(encrypted).note)
        self.assertEqual(classifier.classify(source).year,"")

    def test_real_bank_pdf_is_classified_from_content_and_copied(self):
        source = self.source/"name_sagt_nichts_1999.pdf"
        make_pdf(source,"comdirect\nFinanzreport Nr. 1 per 31.12.2025\nSynthetisches Testdokument, keine echten Kontodaten.")
        sorter = DocumentSorter(PdfDocumentClassifier())
        document = sorter.inspect(source)
        self.assertEqual((document.assignment.bank,document.assignment.document_type,document.assignment.year),
                         ("comdirect","Finanzreport","2025"))
        result = sorter.copy(document,self.target)
        self.assertEqual(result.target.parent,self.target/"comdirect"/"Finanzreport"/"2025")
        self.assertEqual(result.target.read_bytes(),source.read_bytes())

    def test_cancellation_after_writing_removes_only_new_incomplete_copy(self):
        document = self.document()
        folder = self.target/"Testbank"/"Kontoauszug"/"2025"
        folder.mkdir(parents=True)
        old = folder/"beleg.pdf"
        old.write_bytes(b"alte Datei")
        cancel = Event()
        with patch("portman_v10.application.document_sorter.os.fsync",side_effect=lambda fd:cancel.set()):
            with self.assertRaises(SortCancelled):
                self.sorter.copy(document,self.target,cancel)
        self.assertEqual([path.name for path in folder.iterdir()],["beleg.pdf"])
        self.assertEqual(old.read_bytes(),b"alte Datei")
        self.assertEqual(document.source.read_bytes(),b"synthetisch")

    def test_classifier_uses_parser_metadata_and_dates_without_filename_guessing(self):
        classifier = PdfDocumentClassifier()
        from portman_parsers.api import PdfDocument, PdfPage
        metadata = NS(group="Testbank",handlers=(NS(handler_id="kontoauszug",document_type="Testbank Kontoauszug"),))
        detection = NS(plugin_id="test",handler_id="kontoauszug")
        parsed = NS(attributes={"report_date":"31.12.2025"},evidence=(),depot_snapshots=(),account_sections=(),annual_tax_statements=(),events=())
        fake_registry = NS(select=lambda document:detection,plugin=lambda key:NS(metadata=metadata),parse=lambda *args:parsed)
        document = PdfDocument("synthetic","hash",(PdfPage(1,"Datum 31.12.2025"),))
        classifier.registry = fake_registry
        classifier.extract_pdf = lambda path:document
        result = classifier.classify(Path("falscher_name_1999.pdf"))
        self.assertEqual((result.bank,result.document_type,result.year),("Testbank","Kontoauszug","2025"))
        from dataclasses import replace
        classifier.extract_pdf = lambda path:replace(document,metadata={"text_quality":"unreliable"})
        self.assertFalse(classifier.classify(Path("test.pdf")).complete)

    def test_quality_warning_does_not_discard_clean_parser_date_block(self):
        import json
        from portman_parsers.api import PdfDocument, PdfPage
        classifier = PdfDocumentClassifier()
        metadata = NS(group="Testbank",handlers=(NS(handler_id="bericht",document_type="Testbank Quartalsbericht"),))
        detection = NS(plugin_id="test",handler_id="bericht")
        evidence = NS(field="report_date",page_number=3,excerpt="Quartalsbericht zum 31.03.2023")
        parsed = NS(attributes={},evidence=(evidence,),depot_snapshots=(),account_sections=(),annual_tax_statements=(),events=())
        classifier.registry = NS(select=lambda doc:detection,plugin=lambda key:NS(metadata=metadata),parse=lambda *args:parsed)
        block = {"quality":"OK","text":"Testbank\nQuartalsbericht zum 31.03.2023\nSynthetische Daten"}
        prepared = {"pages":[{"page_number":3,"blocks":[block]}]}
        doc = PdfDocument("synthetic","hash",(PdfPage(3,evidence.excerpt,extraction_method="pdfium:suspicious"),),
                          metadata={"text_quality":"suspicious","text_preparation_json":json.dumps(prepared)})
        classifier.extract_pdf = lambda path:doc
        result = classifier.classify(Path("beliebiger_name_1999.pdf"))
        self.assertEqual(result.year,"2023")
        self.assertTrue(result.complete)
        self.assertIn("Datumsfundstelle geprüft",result.note)
        # Derselbe Warnstatus ohne zuverlässige Fundstelle bleibt manuell prüfpflichtig.
        from dataclasses import replace
        for invalid in ({"pages":[{"page_number":3,"blocks":[{**block,"quality":"SUSPICIOUS"}]}]},
                        {"pages":[{"page_number":2,"blocks":[block]}]},
                        {"pages":[{"page_number":3,"blocks":[{"quality":"OK","text":"Andere Stelle 31.03.2023"}]}]}):
            classifier.extract_pdf = lambda path,payload=invalid:replace(doc,metadata={"text_quality":"suspicious","text_preparation_json":json.dumps(payload)})
            self.assertFalse(classifier.classify(Path("test.pdf")).complete)

    def test_clean_date_page_survives_warning_on_other_pages(self):
        from portman_parsers.api import PdfDocument, PdfPage
        from portman_v10.infrastructure.document_classifier import clear_document_date_evidence
        evidence = NS(field="report_date",page_number=1,excerpt="Bericht zum 31.03.2023")
        doc = PdfDocument("synthetic","hash",(PdfPage(1,evidence.excerpt,extraction_method="pypdf:ok"),
                                               PdfPage(2,"unsicherer Text",extraction_method="pdfium:unreliable")))
        self.assertTrue(clear_document_date_evidence(doc,NS(evidence=(evidence,)),"2023"))
        self.assertFalse(clear_document_date_evidence(doc,NS(evidence=(evidence,)),"2022"))


if __name__ == "__main__":
    unittest.main()
