from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import import_pdfs  # noqa: E402

REPORT = ("comdirect\nFinanzreport Nr. 1 per 01.06.2026\nGirokonto DE00000000000000000001\n"
          "01.06.2026 01.06.2026 Habenzinsen +10,00")


class ImportPdfsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "input"
        nested = self.source / "z-2026"
        nested.mkdir(parents=True)
        self.pdf = make_text_pdf(REPORT)
        (self.source / "report.pdf").write_bytes(self.pdf)
        (nested / "same-content.PDF").write_bytes(self.pdf)
        (self.source / "ignored.txt").write_text("kein PDF", encoding="utf-8")

        self.profile = self.root / "profile"
        self.profile.mkdir()
        store = SQLiteStore(self.profile / "v10.sqlite")
        store.migrate()
        store.save_account(AccountInput(
            "Giro", "cash", "checking", "comdirect", "EUR",
            identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),),
        ), None)

    def _run(self, mode):
        log_path = self.root / f"{mode}.log"
        counts = import_pdfs.run_import(self.source, self.profile, mode, log_path)
        return counts, log_path.read_text(encoding="utf-8")

    def test_imports_pdf_logs_success_and_skips_same_content_in_folder(self):
        counts, log = self._run("skip")
        self.assertEqual((counts.scanned, counts.duplicates_in_folder, counts.imported), (2, 1, 1))
        self.assertIn("ERFOLG · report.pdf", log)
        self.assertIn("ÜBERSPRUNGEN · z-2026/same-content.PDF", log)

    def test_existing_import_can_be_skipped_or_fully_replaced(self):
        first, _ = self._run("skip")
        self.assertEqual(first.imported, 1)

        skipped, skip_log = self._run("skip")
        self.assertEqual((skipped.skipped_existing, skipped.imported), (1, 0))
        self.assertIn("bereits in 1 V10-Import(en) enthalten", skip_log)

        replaced, replace_log = self._run("replace")
        self.assertEqual((replaced.replaced, replaced.imported), (1, 1))
        self.assertIn("ERSETZT · report.pdf", replace_log)
        self.assertIn("ERFOLG · report.pdf", replace_log)
        store = SQLiteStore(self.profile / "v10.sqlite")
        imports = store.list_imports().items
        self.assertEqual(len(imports), 1, "der vorige Import ist zurückgenommen und entfernt")
        self.assertEqual(imports[0].import_status, "committed")

    def test_failed_pdf_is_logged_and_next_pdf_still_imports(self):
        (self.source / "report.pdf").unlink()
        (self.source / "00-broken.pdf").write_bytes(b"kein PDF")
        (self.source / "report.pdf").write_bytes(self.pdf)
        counts, log = self._run("skip")
        self.assertEqual((counts.failed, counts.imported), (1, 1))
        self.assertIn("FEHLER · 00-broken.pdf", log)
        self.assertIn("ERFOLG · report.pdf", log)


if __name__ == "__main__":
    unittest.main()
