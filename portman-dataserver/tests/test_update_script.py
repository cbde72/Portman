"""scripts/aktualisieren.sh mit nachgestelltem Docker: nur Programmdateien ändern sich, ein Fehler führt zum alten Stand zurück."""
import subprocess
import unittest
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "aktualisieren.sh"
# Quelle mit altem und neuem Stand, eingerichteter Kursserver und Docker als kleines Skript.
PROBE = r"""
set -eu
FALL=$1; W=$PWD; export FALL W
mkdir -p stub sbin quelle/portman-dataserver/src/web quelle/portman-dataserver/scripts server/src/data server/src/logs
git init -q -b main quelle
g() { git -C quelle -c user.name=t -c user.email=t@example.invalid -c core.autocrlf=false "$@"; }
P=quelle/portman-dataserver
echo alt > $P/src/server.py; echo alt > $P/src/entfaellt.py; echo bau > $P/src/compose.yaml; echo skript > $P/scripts/aktualisieren.sh
g add -A; g commit -qm alt; ALT=$(g rev-parse HEAD:portman-dataserver/src)
git -c core.autocrlf=false clone -q "$W/quelle" server/repo
cp $P/src/*.* server/src/
echo geheim > server/src/.env; echo kurse > server/src/data/kurse.json; echo eigen > server/src/eigen.json
[ "$FALL" = erstmals ] || echo "$ALT" > server/stand
if [ "$FALL" = nur_v10 ]; then echo x > quelle/v10.txt
else echo neu > $P/src/server.py; echo neu > $P/src/web/neu.html; rm $P/src/entfaellt.py; fi
g add -A; g commit -qm neu
echo alt > laeuft
cat > stub/docker <<'X'
#!/bin/bash
stand=$(cat "$W/server/src/server.py")
echo "$*" >> "$W/docker.log"
case "$*" in
  compose*build*) if [ "$FALL" = bau ] && [ "$stand" = neu ]; then exit 1; fi ;;
  compose*up*) echo "$stand" > "$W/laeuft" ;;
  exec*) if [ "$FALL" = start ] && [ "$(cat "$W/laeuft")" = neu ]; then exit 1; fi ;;
  inspect*) echo "abbild-$(cat "$W/laeuft")" ;;
esac
X
printf '#!/bin/bash\nexit 0\n' > stub/sleep
chmod +x stub/*
[ "$FALL" != offline ] || mv quelle weg
tr -d '\r' < "SKRIPT" | sed "s#/opt/portman-dataserver#$W/server#g; s#/usr/local/sbin#$W/sbin#g; s#seq 1 90#seq 1 3#" > lauf.sh
code=0; PATH="$W/stub:$PATH" bash lauf.sh || code=$?
if [ "$FALL" = gut ]; then PATH="$W/stub:$PATH" bash lauf.sh; fi
exit $code
"""


@unittest.skipUnless(which("bash") and which("git"), "bash oder git fehlt")
class UpdateScriptTests(unittest.TestCase):
    def run_case(self, case):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        (root / "probe.sh").write_text(PROBE.replace("SKRIPT", SCRIPT.as_posix()), encoding="utf-8", newline="\n")
        result = subprocess.run(["bash", "probe.sh", case], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=100)
        source = root / "server" / "src"
        files = {path.relative_to(source).as_posix(): path.read_text(encoding="utf-8").strip() for path in source.rglob("*") if path.is_file()}
        for name, content in ((".env", "geheim"), ("data/kurse.json", "kurse"), ("eigen.json", "eigen")):
            self.assertEqual(files.pop(name), content, case)     # Zugänge, Daten und eigene Dateien nie anfassen
        log = (root / "docker.log").read_text(encoding="utf-8") if (root / "docker.log").exists() else ""
        return result, files, (root / "laeuft").read_text(encoding="utf-8").strip(), log, root

    def test_update_replaces_only_program_files(self):
        result, files, running, log, root = self.run_case("gut")
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(files, {"server.py": "neu", "web/neu.html": "neu", "compose.yaml": "bau"})
        self.assertEqual(running, "neu")
        self.assertLess(log.index("build"), log.index("up -d"))
        self.assertIn("image rm abbild-alt", log)
        self.assertIn("Der Kursserver ist aktuell", result.stdout)          # zweiter Lauf baut nichts neu
        self.assertEqual(log.count("up -d"), 1)
        self.assertTrue((root / "sbin" / "kursserver-aktualisieren").exists())

    def test_first_run_without_remembered_state(self):
        result, files, running, _, _ = self.run_case("erstmals")
        self.assertEqual((result.returncode, running), (0, "neu"), (result.stdout, result.stderr))
        self.assertEqual(files["server.py"], "neu")
        self.assertIn("entfaellt.py", files)                                 # ohne Vergleichsstand wird nichts gelöscht

    def test_failure_restores_the_previous_program(self):
        old = {"server.py": "alt", "entfaellt.py": "alt", "compose.yaml": "bau"}
        for case in ("bau", "start"):
            with self.subTest(case):
                result, files, running, log, root = self.run_case(case)
                self.assertEqual((result.returncode, running), (1, "alt"), (result.stdout, result.stderr))
                self.assertEqual(files, old)
                self.assertEqual(log.count("up -d"), 0 if case == "bau" else 2)   # Baufehler: der alte Container läuft durch
                self.assertNotIn("image rm", log)
                self.assertIn("läuft wieder mit dem vorherigen Programm", result.stderr)
                self.assertFalse((root / "sbin" / "kursserver-aktualisieren").exists())

    def test_nothing_happens_offline_or_without_changes(self):
        result, files, running, log, _ = self.run_case("offline")
        self.assertEqual((result.returncode, running, log), (1, "alt", ""), result.stderr)
        self.assertEqual(files["server.py"], "alt")
        self.assertIn("Es wurde nichts geändert", result.stderr)
        result, _, running, log, _ = self.run_case("nur_v10")
        self.assertEqual((result.returncode, running, log), (0, "alt", ""), result.stderr)


if __name__ == "__main__":
    unittest.main()
