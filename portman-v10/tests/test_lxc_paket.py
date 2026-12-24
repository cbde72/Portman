"""Umzugspaket für den Container (scripts/lxc/paket.py) und Formularschutz hinter dem Webserver davor."""
import contextlib
import hashlib
import importlib.util
import io
import json
import re
import sqlite3
import subprocess
import tarfile
import unittest
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory

LXC = Path(__file__).resolve().parents[1] / "scripts" / "lxc"
spec = importlib.util.spec_from_file_location("lxc_paket", LXC / "paket.py")
paket = importlib.util.module_from_spec(spec)
spec.loader.exec_module(paket)


class PackageTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.profile = self.root / "profil"
        (self.profile / "documents" / "00").mkdir(parents=True)
        (self.profile / "backups").mkdir()
        content = b"%PDF-Testbeleg"
        (self.profile / "documents" / "00" / "a.pdf").write_bytes(content)
        (self.profile / "backups" / "alt.sqlite").write_bytes(b"alt")
        (self.profile / "v10.vor-test.sqlite").write_bytes(b"alt")
        (self.profile / "hintergrund.json").write_text(json.dumps({"belegordner": ["C:\\Belege"], "kurse": True}), encoding="utf-8")
        self.connection = sqlite3.connect(self.profile / "v10.sqlite")
        self.addCleanup(self.connection.close)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("CREATE TABLE documents(relative_path TEXT, sha256 TEXT)")
        self.connection.execute("INSERT INTO documents VALUES('documents/00/a.pdf',?)", (hashlib.sha256(content).hexdigest(),))
        self.connection.commit()  # liegt noch im WAL: eine reine Dateikopie verlöre die Zeile

    def pack(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as errors:
            code = paket.main(["packen", "--profil", str(self.profile), "--ziel", str(self.root / "ziel")])
        return code, errors.getvalue()

    def unpack(self):
        with tarfile.open(self.root / "ziel" / paket.ARCHIVE) as archive:
            archive.extractall(self.root / "neu", filter="data")
        return self.root / "neu" / "profil"

    def test_package_is_complete_consistent_and_leaves_the_profile_alone(self):
        before = {path.name for path in self.profile.rglob("*")}
        self.assertEqual(self.pack()[0], 0)
        folder = self.unpack()
        self.assertEqual({path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()},
                         {"v10.sqlite", "documents/00/a.pdf", "hintergrund.json", "umzug.json"})
        copy = sqlite3.connect(folder / "v10.sqlite")
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("SELECT count(*) FROM documents").fetchone(), (1,))
        self.assertEqual(json.loads((folder / "hintergrund.json").read_text(encoding="utf-8")), {"belegordner": ["/var/lib/portman/belege"], "kurse": True})
        self.assertIn("C:\\\\Belege", (self.profile / "hintergrund.json").read_text(encoding="utf-8"))
        self.assertEqual({path.name for path in self.profile.rglob("*")}, before)
        target = self.root / "ziel"
        self.assertEqual({path.name for path in target.iterdir()}, {paket.ARCHIVE, paket.ARCHIVE + ".sha256", *paket.SETUP_FILES})
        for name in paket.SETUP_FILES:
            self.assertNotIn(b"\r", (target / name).read_bytes(), name)

    def test_revision_is_read_from_the_profile(self):
        self.connection.execute("CREATE TABLE app_state(singleton INTEGER, data_revision INTEGER)")
        self.connection.execute("INSERT INTO app_state VALUES(1,42)")
        self.connection.commit()
        self.assertEqual(paket.revision(self.profile), 42)

    def test_check_finds_changed_and_missing_files(self):
        self.pack()
        folder = self.unpack()
        self.assertEqual(paket.check(folder), [])
        (folder / "documents" / "00" / "a.pdf").write_bytes(b"anders")
        self.assertIn("verändert: documents/00/a.pdf", paket.check(folder))
        (folder / "documents" / "00" / "a.pdf").unlink()
        self.assertIn("fehlt: documents/00/a.pdf", paket.check(folder))

    def test_package_is_refused_when_a_document_is_missing(self):
        (self.profile / "documents" / "00" / "a.pdf").unlink()
        code, errors = self.pack()
        self.assertEqual(code, 1)
        self.assertIn("Beleg fehlt oder weicht ab", errors)
        self.assertFalse((self.root / "ziel" / paket.ARCHIVE).exists())


class SetupScriptTests(unittest.TestCase):
    def test_origin_rewrite_accepts_only_the_own_address(self):
        """Nachbau der Regel aus adresse-setzen.sh: fremde und ähnlich aussehende Herkunft bleibt unverändert."""
        script = (LXC / "adresse-setzen.sh").read_text(encoding="utf-8")
        own = re.search(r'^EIGENE="(.*)"$', script, re.M)[1].replace("${IP//./[.]}", "192[.]0[.]2[.]5").replace("$NAME", "portman")
        rule = re.search(r'header_up Origin "(.*?)" "', script)[1].replace("$EIGENE", own).replace("\\$", "$")

        def rewritten(origin):
            return re.sub(rule, "http://127.0.0.1:8765", origin)
        for origin in ("https://192.0.2.5", "https://portman", "https://portman.fritz.box"):
            self.assertEqual(rewritten(origin), "http://127.0.0.1:8765")
        for origin in ("https://fremd.example", "http://192.0.2.5", "https://192.0.2.50", "https://portman.fremd.example", "https://192x0.2.5", "null"):
            self.assertEqual(rewritten(origin), origin)

    @unittest.skipUnless(which("bash"), "bash fehlt")
    def test_shell_scripts_have_valid_syntax(self):
        for script in sorted(LXC.glob("*.sh")):
            result = subprocess.run(["bash", "-n"], input=script.read_bytes().replace(b"\r\n", b"\n"), capture_output=True)
            self.assertEqual(result.returncode, 0, (script.name, result.stderr))


if __name__ == "__main__":
    unittest.main()
