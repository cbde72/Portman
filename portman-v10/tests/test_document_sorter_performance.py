from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from portman_v10.application.document_sorter import DocumentAssignment, DocumentSorter, SortCancelled
from portman_v10.infrastructure.document_classifier import PdfDocumentClassifier
from portman_v10.infrastructure.document_sorter_journal import SqliteCopyJournal
from test_document_sorter import make_pdf


class SorterPerformanceTests(unittest.TestCase):
    def test_equal_contents_are_analyzed_once_and_changes_invalidate_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root/f'{i}.pdf' for i in range(5)]
            for path in paths:
                path.write_bytes(b'gleiche synthetische PDF-Daten')
            classifier = Mock(spec=['classify'])
            classifier.classify.return_value = DocumentAssignment('Testbank','Testtyp','2025')
            sorter = DocumentSorter(classifier)
            result = list(sorter.inspect_many(paths,root/'Bankdokumente'))
            self.assertEqual(len(result),5)
            self.assertTrue(all(item.document and not item.error for item in result))
            classifier.classify.assert_called_once()
            sorter.begin_scan()
            self.assertEqual(len(list(sorter.inspect_many(paths,root/'Bankdokumente'))),5)
            self.assertEqual(classifier.classify.call_count,1)
            paths[0].write_bytes(b'andere synthetische PDF-Daten')
            list(sorter.inspect_many(paths,root/'Bankdokumente'))
            self.assertEqual(classifier.classify.call_count,2)

    def test_journal_is_loaded_once_and_changed_target_is_rechecked(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'beleg.pdf'
            source.write_bytes(b'synthetisch')
            target = root/'Bankdokumente'
            first = DocumentSorter(NS(classify=lambda p:DocumentAssignment('Bank','Typ','2025')),SqliteCopyJournal())
            copied = first.copy(first.inspect(source),target)
            copies = [root/f'kopie{i}.pdf' for i in range(6)]
            for path in copies:
                path.write_bytes(source.read_bytes())
            journal = SqliteCopyJournal()
            classifier = Mock(spec=['classify'])
            classifier.classify.return_value = DocumentAssignment('Bank','Typ','2025')
            second = DocumentSorter(classifier,journal)
            with patch.object(journal,'snapshot',wraps=journal.snapshot) as snapshot, patch.object(journal,'lookup',side_effect=AssertionError('Einzelabfrage')):
                self.assertTrue(all(item.document is None and not item.error for item in second.inspect_many(copies,target)))
                snapshot.assert_called_once()
            classifier.classify.assert_not_called()
            copied.target.write_bytes(b'geaenderte synthetische Kopie')
            self.assertIsNotNone(second.inspect(source,target=target))

    def test_worker_results_are_matched_to_sources_and_changed_sources_are_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root/'a.pdf',root/'b.pdf']
            for i,path in enumerate(paths):
                path.write_bytes(bytes([i])*10)
            def batch(files,cancel):
                paths[0].write_bytes(b'veraendert')
                for path in reversed(files):
                    yield path,DocumentAssignment('Bank',path.stem,'2025')
            sorter = DocumentSorter(NS(classify_many=batch))
            rows = {item.source:item for item in sorter.inspect_many(paths,root/'Archiv')}
            self.assertTrue(rows[paths[0]].error)
            self.assertEqual(rows[paths[1]].document.assignment.document_type,'b')

    def test_change_without_new_size_or_time_is_noticed(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'a.pdf'
            path.write_bytes(b'0'*10)
            sorter = DocumentSorter(NS(classify=lambda _path:None))
            before = sorter._digest(path,None)
            stat = path.stat()
            path.write_bytes(b'1'*10)
            with patch.object(Path,'stat',return_value=stat):
                self.assertNotEqual(sorter._digest(path,None),before)

    def test_digest_of_an_older_file_is_remembered(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'a.pdf'
            path.write_bytes(b'0'*10)
            sorter = DocumentSorter(NS(classify=lambda _path:None))
            with patch('portman_v10.application.document_sorter.time_ns',return_value=path.stat().st_ctime_ns+60_000_000_000):
                sorter._digest(path,None)
            with patch('portman_v10.application.document_sorter.file_digest',side_effect=AssertionError('Erneut gelesen')):
                sorter._digest(path,None)

    def test_cancelled_batch_never_starts_pdf_workers(self):
        cancel = Event()
        cancel.set()
        classifier = PdfDocumentClassifier()
        with patch('concurrent.futures.ProcessPoolExecutor',side_effect=AssertionError('Nicht starten')):
            with self.assertRaises(SortCancelled):
                list(classifier.classify_many([Path('synthetisch.pdf')]*64,cancel))

    def test_changed_representative_does_not_poison_duplicate_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first,duplicate = root/'a.pdf',root/'b.pdf'
            first.write_bytes(b'gleicher Inhalt')
            duplicate.write_bytes(first.read_bytes())
            def batch(paths,cancel):
                first.write_bytes(b'waehrend Analyse veraendert')
                yield first,DocumentAssignment('Falsche Zuordnung','Typ','2025')
            classifier = NS(classify_many=batch,classify=Mock(return_value=DocumentAssignment('Richtig','Typ','2025')))
            sorter = DocumentSorter(classifier)
            rows = list(sorter.inspect_many([first,duplicate],root/'Archiv'))
            self.assertTrue(all(row.error and row.document is None for row in rows))
            self.assertEqual(sorter.inspect(duplicate).assignment.bank,'Richtig')
            classifier.classify.assert_called_once()

    def test_parallel_reader_with_real_synthetic_pdfs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = []
            for i in range(64):
                path = root/f'{i}.pdf'
                year = 2024+i%2
                make_pdf(path,f'comdirect\nFinanzreport Nr. {i+1} per 31.12.{year}\nSynthetische Daten ohne echte Kontoinformationen.')
                paths.append(path)
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=1) as background:
                results = background.submit(lambda:dict(PdfDocumentClassifier().classify_many(paths))).result(timeout=300)
            self.assertEqual(set(results),set(paths))
            for i,path in enumerate(paths):
                self.assertEqual((results[path].bank,results[path].year),('comdirect',str(2024+i%2)))


if __name__ == '__main__':
    unittest.main()
