from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from portman_v10.application.document_sorter import DocumentAssignment, DocumentSorter
from portman_v10.infrastructure.document_sorter_journal import SqliteCopyJournal


class CopyJournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root/"original.pdf"
        self.source.write_bytes(b"synthetisches Original")
        self.target = self.root/"Bankdokumente"
        self.info = DocumentAssignment("Testbank","Finanzreport","2025")
        self.first = DocumentSorter(NS(classify=lambda path:self.info),SqliteCopyJournal())

    def copied(self):
        document = self.first.inspect(self.source)
        return document,self.first.copy(document,self.target)

    def restarted(self):
        classifier = Mock()
        classifier.classify.return_value = self.info
        return DocumentSorter(classifier,SqliteCopyJournal()),classifier

    def test_new_program_instance_skips_verified_copy_without_parsing(self):
        document,result = self.copied()
        self.assertTrue((self.target/SqliteCopyJournal.filename).exists())
        second,classifier = self.restarted()
        self.assertIsNone(second.inspect(self.source,target=self.target))
        classifier.classify.assert_not_called()
        self.assertEqual(SqliteCopyJournal().lookup(self.target,document.digest),(result.target.relative_to(self.target),))
        renamed = self.root/"anderer_name.pdf"
        renamed.write_bytes(self.source.read_bytes())
        self.assertIsNone(second.inspect(renamed,target=self.target))
        classifier.classify.assert_not_called()

    def test_missing_target_is_offered_again_and_can_be_recreated(self):
        document,result = self.copied()
        result.target.unlink()  # Ausschließlich die synthetische Testkopie.
        second,classifier = self.restarted()
        pending = second.inspect(self.source,target=self.target)
        self.assertIsNotNone(pending)
        classifier.classify.assert_called_once()
        self.assertEqual(second.copy(pending,self.target).target.read_bytes(),self.source.read_bytes())

    def test_modified_source_and_target_are_not_hidden(self):
        document,result = self.copied()
        result.target.write_bytes(b"synthetisch geaenderte Zielkopie")
        second,classifier = self.restarted()
        pending = second.inspect(self.source,target=self.target)
        self.assertIsNotNone(pending)
        replacement = second.copy(pending,self.target)
        self.assertEqual(replacement.target.name,"original (2).pdf")
        self.assertEqual(result.target.read_bytes(),b"synthetisch geaenderte Zielkopie")
        self.source.write_bytes(b"neue Fassung des Originals")
        third,classifier = self.restarted()
        self.assertIsNotNone(third.inspect(self.source,target=self.target))
        classifier.classify.assert_called_once()

    def test_legacy_copy_and_renamed_destination_are_found_by_content(self):
        legacy = DocumentSorter(NS(classify=lambda path:self.info))
        result = legacy.copy(legacy.inspect(self.source),self.target)
        self.assertFalse((self.target/SqliteCopyJournal.filename).exists())
        second,classifier = self.restarted()
        self.assertIsNone(second.inspect(self.source,target=self.target))
        classifier.classify.assert_not_called()
        self.assertFalse((self.target/SqliteCopyJournal.filename).exists(),"Vorschau bleibt lesend.")
        result.target.rename(result.target.with_name("umbenannt.pdf"))
        third,classifier = self.restarted()
        self.assertIsNone(third.inspect(self.source,target=self.target))
        classifier.classify.assert_not_called()

    def test_preview_and_failed_copy_do_not_record_completion(self):
        document = self.first.inspect(self.source,target=self.target)
        self.assertFalse(self.target.exists())
        with patch("portman_v10.application.document_sorter.os.fsync",side_effect=OSError("synthetischer Schreibfehler")):
            with self.assertRaises(OSError):
                self.first.copy(document,self.target)
        self.assertFalse((self.target/SqliteCopyJournal.filename).exists())
        second,classifier = self.restarted()
        self.assertIsNotNone(second.inspect(self.source,target=self.target))
        classifier.classify.assert_called_once()

    def test_state_is_scoped_to_archive_and_unsafe_journal_paths_are_ignored(self):
        document,result = self.copied()
        second,classifier = self.restarted()
        self.assertIsNotNone(second.inspect(self.source,target=self.root/"AnderesArchiv"))
        malicious = NS(lookup=lambda *args:(Path("../original.pdf"),),record=lambda *args:None)
        other = self.root/"LeeresArchiv"
        other.mkdir()
        sorter = DocumentSorter(classifier,malicious)
        self.assertIsNotNone(sorter.inspect(self.source,target=other))
        self.assertEqual(self.source.read_bytes(),b"synthetisches Original")

    def test_unreadable_journal_falls_back_to_real_verified_archive(self):
        self.copied()
        journal = self.target/SqliteCopyJournal.filename
        journal.write_bytes(b"synthetisch defektes Protokoll")
        second,classifier = self.restarted()
        self.assertIsNone(second.inspect(self.source,target=self.target))
        classifier.classify.assert_not_called()
        self.assertEqual(journal.read_bytes(),b"synthetisch defektes Protokoll")


if __name__ == "__main__":
    unittest.main()
