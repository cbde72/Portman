import errno
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from portman_v10.application.document_sorter import DocumentAssignment, DocumentSorter, DuplicateDocument, SortCancelled


class SorterMoveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.sorter = DocumentSorter(NS(classify=lambda path:DocumentAssignment('Bank','Typ','2025')))
        self.target = self.root/'Bankdokumente'

    def document(self,name,data=b'synthetischer Inhalt'):
        path = self.root/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(data)
        return self.sorter.inspect(path)

    def test_only_identical_contents_are_marked_and_first_source_remains(self):
        first = self.document('a.pdf')
        self.document('b.pdf')
        self.document('unterordner/a.pdf',b'anderer Inhalt trotz gleichem Namen')
        rows = list(self.sorter.inspect_many(self.sorter.find_pdfs(self.root,self.target),self.target))
        duplicates = [row.duplicate for row in rows if row.duplicate]
        self.assertEqual(len(duplicates),1)
        self.assertEqual(duplicates[0].reference,first.source)
        moved = self.sorter.move_duplicate(duplicates[0],self.root)
        self.assertEqual(moved.target,self.root/'dublikate'/'b.pdf')
        self.assertTrue(first.source.exists())
        self.assertEqual(moved.target.read_bytes(),first.source.read_bytes())

    def test_archive_reference_allows_moving_original_without_reparsing(self):
        document = self.document('bericht.pdf')
        archive = self.sorter.copy(document,self.target)
        restarted = DocumentSorter(NS(classify=lambda path:(_ for _ in ()).throw(AssertionError('Nicht parsen'))))
        row = next(restarted.inspect_many([document.source],self.target))
        self.assertIsNone(row.document)
        self.assertTrue(row.duplicate.archived)
        self.assertEqual(restarted.archived_document(row.duplicate,self.target).assignment.year,'2025')
        moved = restarted.move_duplicate(row.duplicate,self.root)
        self.assertTrue(moved.target.exists())
        self.assertTrue(archive.target.exists())
        self.assertFalse(document.source.exists())

    def test_moves_keep_subfolders_and_never_overwrite_existing_files(self):
        first = self.document('original.pdf')
        duplicate = self.document('unterordner/beleg.pdf')
        old = self.root/'dublikate'/'unterordner'/'beleg.pdf'
        old.parent.mkdir(parents=True)
        old.write_bytes(b'alter Inhalt darf bleiben')
        result = self.sorter.move_duplicate(DuplicateDocument(duplicate.source,duplicate.digest,first.source),self.root)
        self.assertEqual(result.target.name,'beleg (2).pdf')
        self.assertEqual(old.read_bytes(),b'alter Inhalt darf bleiben')
        self.assertEqual(result.target.read_bytes(),b'synthetischer Inhalt')

    def test_reference_must_exist_unchanged_outside_both_excluded_folders(self):
        first = self.document('a.pdf')
        duplicate = self.document('b.pdf')
        for reference in (self.root/'fehlt.pdf',duplicate.source):
            with self.subTest(reference=reference), self.assertRaises(ValueError):
                self.sorter.move_duplicate(DuplicateDocument(duplicate.source,duplicate.digest,reference),self.root)
        first.source.write_bytes(b'kein Duplikat mehr')
        with self.assertRaises(ValueError):
            self.sorter.move_duplicate(DuplicateDocument(duplicate.source,duplicate.digest,first.source),self.root)
        inside = self.document('gelöscht/alt.pdf')
        with self.assertRaisesRegex(ValueError,'außerhalb'):
            self.sorter.move_duplicate(DuplicateDocument(duplicate.source,duplicate.digest,inside.source),self.root)
        self.assertTrue(duplicate.source.exists())

    def test_delete_is_a_move_and_new_instance_ignores_both_folders(self):
        document = self.document('z.pdf')
        self.document('bleibt.pdf',b'anderer Inhalt')
        self.document('dublikate/alt.pdf')
        result = self.sorter.move_to_deleted(document,self.root)
        self.assertEqual(result.target,self.root/'gelöscht'/'z.pdf')
        self.assertFalse(document.source.exists())
        self.assertTrue(result.target.exists())
        restarted = DocumentSorter(NS(classify=lambda path:None))
        self.assertEqual([path.name for path in restarted.find_pdfs(self.root,self.target)],['bleibt.pdf'])

    def test_source_changes_cancellation_and_target_links_preserve_source(self):
        document = self.document('test.pdf')
        cancel = Event()
        cancel.set()
        with self.assertRaises(SortCancelled):
            self.sorter.move_to_deleted(document,self.root,cancel)
        with patch('portman_v10.application.document_sorter._linked',side_effect=lambda path:path == self.root/'gelöscht'):
            with self.assertRaises(ValueError):
                self.sorter.move_to_deleted(document,self.root)
        document.source.write_bytes(b'geaendert')
        with self.assertRaisesRegex(ValueError,'verändert'):
            self.sorter.move_to_deleted(document,self.root)
        self.assertEqual(document.source.read_bytes(),b'geaendert')

    def test_cross_device_fallback_preserves_bytes_and_rolls_back_new_partial_only(self):
        document = self.document('alt.pdf')
        operation = 'os.rename' if os.name == 'nt' else 'os.link'
        with patch('portman_v10.application.document_sorter.'+operation,side_effect=OSError(errno.EXDEV,'synthetischer Gerätewechsel')):
            result = self.sorter.move_to_deleted(document,self.root)
        self.assertEqual(result.target.read_bytes(),b'synthetischer Inhalt')
        self.assertFalse(document.source.exists())
        second = self.document('neu.pdf')
        with patch('portman_v10.application.document_sorter.'+operation,side_effect=OSError(errno.EXDEV,'synthetischer Gerätewechsel')), \
             patch('portman_v10.application.document_sorter.os.fsync',side_effect=OSError('synthetischer Schreibfehler')):
            with self.assertRaises(OSError):
                self.sorter.move_to_deleted(second,self.root)
        self.assertTrue(second.source.exists())
        self.assertFalse((self.root/'gelöscht'/'neu.pdf').exists())
        self.assertTrue(result.target.exists())


if __name__ == '__main__':
    unittest.main()
