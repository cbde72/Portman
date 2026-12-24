import tempfile
import unittest
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

from portman_v10.application.contracts import ApplicationError, ErrorCode
from portman_v10.infrastructure.backup import ProfileBackup
from portman_v10.infrastructure.document_storage import DocumentStorage
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.application.contracts import AccountInput
from portman_v10.domain.values import ExactValue


class ProfileBackupTests(unittest.TestCase):
    def test_backup_restore_keeps_database_and_referenced_document_consistent(self):
        with tempfile.TemporaryDirectory(prefix="portman-v10-backup-") as temporary:
            root = Path(temporary)
            profile = root / "profile"
            profile.mkdir()
            store = SQLiteStore(profile / "portman.sqlite3")
            store.migrate()
            account = store.save_account(AccountInput("Test Giro", "cash", "checking", "Testbank", "EUR"), None)
            store.save_event(PersistedEventInput(
                EventInput("event-1", "CREDIT", date(2026, 11, 8), original_text="synthetic"),
                (PositionInput("position-1", account.account_id, date(2026, 11, 8), "EUR", ExactValue("12.34")),),
            ))
            storage = DocumentStorage(profile, store)
            content = b"synthetic test document"
            digest = sha256(content).hexdigest()
            relative = f"documents/{digest[:2]}/{digest}.pdf"
            path = profile / relative
            path.parent.mkdir(parents=True)
            path.write_bytes(content)
            document, duplicate = store.register_document(
                document_id="doc-1", digest=digest, name="test.pdf", relative_path=relative,
                media_type="application/pdf", imported_at="2026-11-08T12:00:00+01:00",
            )
            self.assertFalse(duplicate)

            bundle = ProfileBackup(store).create(root / "backup")
            restored = ProfileBackup.restore(bundle, root / "restored")
            restored_storage = DocumentStorage(root / "restored", restored)
            self.assertEqual(restored_storage.open(document.document_id).content, content)
            restored_event = restored.load_event("event-1")
            self.assertEqual(restored_event.positions[0].amount, ExactValue("12.34"))
            audit = restored.list_audit_changes(entity_type="account", entity_id=account.account_id)
            self.assertEqual(len(audit.items), 1)
            self.assertEqual(audit.items[0].operation, "create")
            with self.assertRaises(ApplicationError) as error:
                ProfileBackup.restore(bundle, root / "restored")
            self.assertEqual(error.exception.code, ErrorCode.VALIDATION_ERROR)
            storage.cleanup_temporary()

    def test_incomplete_or_tampered_bundle_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="portman-v10-backup-bad-") as temporary:
            root = Path(temporary)
            profile = root / "profile"
            profile.mkdir()
            store = SQLiteStore(profile / "portman.sqlite3")
            store.migrate()
            bundle = ProfileBackup(store).create(root / "backup")
            (bundle / "portman.sqlite3").write_bytes(b"tampered")
            with self.assertRaises(ApplicationError) as error:
                ProfileBackup.restore(bundle, root / "restored")
            self.assertEqual(error.exception.code, ErrorCode.STORAGE_ERROR)

    def test_restore_applies_known_migrations_to_an_older_backup(self):
        with tempfile.TemporaryDirectory(prefix="portman-v10-backup-old-") as temporary:
            root = Path(temporary)
            migrations = root / "old-migrations"
            migrations.mkdir()
            current = Path(__file__).parents[1] / "src" / "portman_v10" / "infrastructure" / "migrations"
            for migration in sorted(current.glob("000[1-8]_*.sql")):
                shutil.copyfile(migration, migrations / migration.name)
            old_store = SQLiteStore(root / "old-profile" / "portman.sqlite3", migrations)
            old_store.path.parent.mkdir()
            old_store.migrate()
            bundle = ProfileBackup(old_store).create(root / "old-backup")
            restored = ProfileBackup.restore(bundle, root / "restored")
            connection = restored.connect()
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],
                                 max(int(path.name[:4]) for path in current.glob("[0-9]*.sql")))
            finally:
                connection.close()

    def test_restore_rejects_newer_schema_even_when_manifest_hash_is_valid(self):
        with tempfile.TemporaryDirectory(prefix="portman-v10-backup-future-") as temporary:
            root = Path(temporary)
            profile = root / "profile"
            profile.mkdir()
            store = SQLiteStore(profile / "portman.sqlite3")
            store.migrate()
            bundle = ProfileBackup(store).create(root / "backup")
            database = bundle / "portman.sqlite3"
            connection = sqlite3.connect(database)
            try:
                connection.execute("PRAGMA user_version=29")
            finally:
                connection.close()
            manifest_path = bundle / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["files"]["portman.sqlite3"] = sha256(database.read_bytes()).hexdigest()
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaises(ApplicationError) as error:
                ProfileBackup.restore(bundle, root / "restored")
            self.assertEqual(error.exception.code, ErrorCode.STORAGE_ERROR)

    def test_restore_rejects_valid_but_modified_database_and_missing_database_hash(self):
        with tempfile.TemporaryDirectory(prefix="portman-v10-backup-dbhash-") as temporary:
            root = Path(temporary)
            profile = root / "profile"
            profile.mkdir()
            store = SQLiteStore(profile / "portman.sqlite3")
            store.migrate()
            original = ProfileBackup(store).create(root / "original")
            modified = root / "modified"
            shutil.copytree(original, modified)
            database = modified / "portman.sqlite3"
            connection = sqlite3.connect(database)
            try:
                connection.execute("UPDATE app_state SET data_revision=data_revision+1 WHERE singleton=1")
                connection.commit()
            finally:
                connection.close()
            with self.assertRaises(ApplicationError) as changed:
                ProfileBackup.restore(modified, root / "restored-modified")
            self.assertEqual(changed.exception.code, ErrorCode.STORAGE_ERROR)

            missing_hash = root / "missing-hash"
            shutil.copytree(original, missing_hash)
            manifest_path = missing_hash / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            del manifest["files"]["portman.sqlite3"]
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaises(ApplicationError) as missing:
                ProfileBackup.restore(missing_hash, root / "restored-missing")
            self.assertEqual(missing.exception.code, ErrorCode.STORAGE_ERROR)

    def test_profile_backup_cli_creates_and_restores_an_isolated_profile(self):
        with tempfile.TemporaryDirectory(prefix="portman-v10-backup-cli-") as temporary:
            root = Path(temporary)
            profile = root / "profile"
            profile.mkdir()
            SQLiteStore(profile / "portman.sqlite3").migrate()
            bundle = root / "bundle"
            restored = root / "restored"
            script = Path(__file__).parents[1] / "scripts" / "profile_backup.py"
            environment = os.environ.copy()
            environment["PYTHONPATH"] = "src"
            created = subprocess.run(
                [sys.executable, str(script), "backup", "--profile", str(profile), "--destination", str(bundle)],
                cwd=Path(__file__).parents[1], env=environment, capture_output=True, text=True, check=False,
            )
            self.assertEqual(created.returncode, 0, created.stderr)
            recovered = subprocess.run(
                [sys.executable, str(script), "restore", "--bundle", str(bundle), "--destination-profile", str(restored)],
                cwd=Path(__file__).parents[1], env=environment, capture_output=True, text=True, check=False,
            )
            self.assertEqual(recovered.returncode, 0, recovered.stderr)
            self.assertTrue((restored / "portman.sqlite3").is_file())


if __name__ == "__main__":
    unittest.main()
