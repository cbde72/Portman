"""Performance 14. November 2026: Der Importjob klassifiziert jeden Kandidaten höchstens zweimal (Zwischenstand + Ende)."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, DocumentUpload, ImportStart, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf


def purchase_text(quantity: str, amount: str, day: str) -> str:
    return f"""comdirect
Wertpapierkauf
Depotnummer: 123456
Stk. {quantity} Fonds DE0008474511
Provision EUR 1,50
Zu Ihren Lasten EUR {amount}
Valuta {day}.07.2026
DE00 0000 0000 0000 0000 01"""


class ImportClassificationCostTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        data_dir = Path(self.temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                             identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.store.save_account(AccountInput("Depot", "position", "depot", "comdirect",
                                             identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)

    def test_each_candidate_is_classified_at_most_twice_per_job(self):
        texts = [purchase_text("0,125", "126,50", "01"), purchase_text("0,250", "251,50", "02"),
                 purchase_text("0,500", "501,50", "03"), purchase_text("1,000", "1001,50", "06")]
        ids = tuple(self.workflow.upload_document(DocumentUpload(f"kauf{index}.pdf", make_text_pdf(text))).document.document_id
                    for index, text in enumerate(texts))
        original = self.workflow._classify_candidates
        classified = []

        def spy(items, import_id=None):
            classified.append(len(tuple(items)))
            return original(items, import_id)

        with patch.object(self.workflow, "_classify_candidates", side_effect=spy):
            job = self.workflow.start_import(ImportStart(ids))
            job = self.workflow.wait(job.job_id, timeout=30)
        self.assertEqual(job.state, "needs_review")
        candidates = len(self.workflow.get_import_preview(job.import_id).items)
        self.assertEqual(candidates, len(texts))
        # Vorher wuchs der Aufwand quadratisch (nach jedem Beleg alle bisherigen Kandidaten erneut).
        self.assertLessEqual(sum(classified), 2 * candidates)


if __name__ == "__main__":
    unittest.main()
