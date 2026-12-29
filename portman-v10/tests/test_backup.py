from dataclasses import replace
from decimal import Decimal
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
from portman_v10.application.dashboard_cash import CashTerms
from portman_v10.infrastructure.dashboard_cash import load_selection, load_terms
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.portfolio_health import load_settings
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

    def test_settings_files_are_restored_and_checked_and_stay_optional(self):
        """V10-364: Kontenauswahl, Konditionen, Zielgewichte und risikofreier Zins gehören zur Sicherung."""
        with tempfile.TemporaryDirectory(prefix="portman-v10-backup-settings-") as temporary:
            root = Path(temporary)
            profile = root / "profile"
            profile.mkdir()
            store = SQLiteStore(profile / "portman.sqlite3")
            store.migrate()
            old = ProfileBackup(store).create(root / "ohne")
            self.assertEqual(list(json.loads((old / "manifest.json").read_text(encoding="utf-8"))["files"]), ["portman.sqlite3"])
            self.assertEqual([path.name for path in ProfileBackup.restore(old, root / "ohne-neu").path.parent.glob("*.json")], [])

            account = store.save_account(AccountInput("Festgeld", "cash", "checking", "Testbank", "EUR"), None)
            workflow = ImportWorkflow(store, profile)
            self.addCleanup(workflow.close)
            terms = CashTerms(Decimal("3.9"), date(2026, 2, 1), date(2027, 1, 31))
            workflow.set_dashboard_cash_account(account.account_id, True)
            workflow.save_cash_terms({account.account_id: terms})
            settings = workflow.save_analysis_settings(replace(workflow.get_analysis_settings(), risk_free=Decimal("1.5")))
            (profile / "fremd.json").write_text("{}", encoding="utf-8")
            bundle = ProfileBackup(store).create(root / "mit")
            self.assertFalse((bundle / "fremd.json").exists())
            folder = ProfileBackup.restore(bundle, root / "mit-neu").path.parent
            self.assertEqual((load_selection(folder), load_terms(folder)), ((account.account_id,), {account.account_id: terms}))
            self.assertEqual(load_settings(folder), settings)

            (bundle / "dashboard-konten.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ApplicationError) as error:
                ProfileBackup.restore(bundle, root / "verändert")
            self.assertEqual(error.exception.code, ErrorCode.STORAGE_ERROR)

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

    def test_cli_backs_up_web_profile_and_never_creates_an_empty_database(self):
        """V10-364: Web und Tray nennen die Datenbank v10.sqlite; das Werkzeug suchte nur portman.sqlite3."""
        with tempfile.TemporaryDirectory(prefix="portman-v10-backup-web-") as temporary:
            root = Path(temporary)
            profile, empty = root / "profile", root / "leer"
            profile.mkdir()
            empty.mkdir()
            SQLiteStore(profile / "v10.sqlite").migrate()
            (profile / "portman.sqlite3").touch()  # Rest eines früheren Fehlversuchs

            def run(*arguments):
                package = Path(__file__).parents[1]
                return subprocess.run([sys.executable, str(package / "scripts" / "profile_backup.py"), *map(str, arguments)], cwd=package,
                                      env={**os.environ, "PYTHONPATH": "src", "PYTHONUTF8": "1"}, capture_output=True, text=True,
                                      encoding="utf-8", check=False)
            created = run("backup", "--profile", profile, "--destination", root / "bundle")
            self.assertEqual(created.returncode, 0, created.stderr)
            restored = run("restore", "--bundle", root / "bundle", "--destination-profile", root / "neu")
            self.assertEqual(restored.returncode, 0, restored.stderr)
            self.assertEqual([path.name for path in (root / "neu").iterdir()], ["v10.sqlite"], "Web und Tray finden das Profil wieder")
            self.assertEqual(run("check", "--profile", root / "neu").returncode, 0)
            missing = run("backup", "--profile", empty, "--destination", root / "nichts")
            self.assertEqual(missing.returncode, 1)
            self.assertIn("keine Datenbank", missing.stderr)
            self.assertNotIn("Traceback", missing.stderr)
            self.assertEqual(list(empty.iterdir()), [])

            manifest_path = root / "bundle" / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest_path.write_text(json.dumps({**manifest, "database_name": "../fremd.sqlite"}), encoding="utf-8")
            with self.assertRaises(ApplicationError):
                ProfileBackup.restore(root / "bundle", root / "fremd")


if __name__ == "__main__":
    unittest.main()
