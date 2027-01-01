"""Umzugspaket für den Container (scripts/lxc/paket.py) und Formularschutz hinter dem Webserver davor."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory

LXC = Path(__file__).resolve().parents[1] / "scripts" / "lxc"
# Baut Repository, Datenbank und Dienst als Dateien nach und führt aktualisieren.sh mit umgelenkten Pfaden aus.
UPDATE_PROBE = r"""
set -eu
FALL=$1; W=$PWD; export FALL W
mkdir -p stub daten/profil programm/uv/bin programm/venv/bin sbin lib quelle/portman-v10/scripts/lxc
git init -q -b main quelle
g() { git -C quelle -c user.name=t -c user.email=t@example.invalid -c core.autocrlf=false "$@"; }
for f in aktualisieren.sh daten-einspielen.sh adresse-setzen.sh aufraeumen.sh chatgpt.sh tailscale.sh paket.py requirements.txt; do echo "$f" > "quelle/portman-v10/scripts/lxc/$f"; done
echo alt > quelle/stand; g add -A; g commit -qm alt
git -c core.autocrlf=false clone -q "$W/quelle" programm/repo
echo neu > quelle/stand; g add -A; g commit -qm neu
echo vorher > daten/profil/v10.sqlite
cat > stub/runuser <<'X'
#!/bin/bash
while [ "$1" != env ]; do shift; done
shift; shift
if [ "$4" = fetch ] && [ "$FALL" != gut ]; then   # netz: zwei Aussetzer, dann klappt es; offline: nie
  echo x >> "$W/abrufe"
  if [ "$FALL" = offline ] || { [ "$FALL" = netz ] && [ "$(wc -l < "$W/abrufe")" -le 2 ]; }; then echo "Could not resolve host" >&2; exit 128; fi
fi
exec "$@"
X
cat > stub/systemctl <<'X'
#!/bin/bash
echo "$1" >> "$W/dienst.log"
if [ "$1" = start ] && [ "$(cat "$W/programm/repo/stand")" = neu ]; then echo umgestellt > "$W/daten/profil/v10.sqlite"; fi
exit 0
X
cat > stub/curl <<'X'
#!/bin/bash
[ "$FALL" != start ] || [ "$(cat "$W/programm/repo/stand")" = alt ]
X
printf '#!/bin/bash\nexit 0\n' > stub/sleep
cat > programm/uv/bin/uv <<'X'
#!/bin/bash
[ "$FALL" != pakete ] || [ "$(cat "$W/programm/repo/stand")" = alt ]
X
cat > programm/venv/bin/python <<'X'
#!/bin/bash
cp "$3" "$4"
X
chmod +x stub/* programm/uv/bin/uv programm/venv/bin/python
tr -d '\r' < "SKRIPT" | sed "s#/opt/portman#$W/programm#g; s#/var/lib/portman#$W/daten#g; s#/usr/local/sbin#$W/sbin#g; s#/usr/local/lib/portman#$W/lib#g" > lauf.sh
code=0; PATH="$W/stub:$PATH" bash lauf.sh || code=$?
if [ "$FALL" = netz ]; then rm sbin/*; PATH="$W/stub:$PATH" bash lauf.sh; fi   # schon aktuell: Befehle trotzdem erneuern
cat programm/repo/stand > stand
exit $code
"""
# Profil, Stände und Sicherungen als kleine Dateien; aufraeumen.sh läuft mit umgelenkten Pfaden.
CLEAN_PROBE = r"""
set -eu
W=$PWD; export GESUND=$1; shift
mkdir -p stub
printf '#!/bin/bash\n[ "$GESUND" = ja ]\n' > stub/curl; chmod +x stub/curl
tr -d '\r' < "SKRIPT" | sed "s#/var/lib/portman#$W/daten#g" > lauf.sh
PATH="$W/stub:$PATH" bash lauf.sh "$@" < /dev/null
"""
# adresse-setzen.sh mit umgelenkten Pfaden; der Webserver wird durch seine Antworten nachgestellt.
ADDRESS_PROBE = r"""
set -eu
W=$PWD; export W GUELTIG=$1; shift
mkdir -p stub root caddy
cat > stub/caddy <<'X'
#!/bin/bash
[ "$1" != hash-password ] || { echo "HASH-$3"; exit 0; }
[ "$GUELTIG" = ja ]
X
cat > stub/curl <<'X'
#!/bin/bash
A="$*"; ziel=${!#}; code=200; eigene="Origin: https://192.0.2.5"
case $ziel in http://*:8766/*) eigene="Origin: https://start.example.com"
  if [[ $A = *:8766:192.0.2.5* ]]; then printf 000; exit 7; fi
  [[ $A = *Cf-Access-Jwt-Assertion:* ]] || code=403 ;;
  http://192.0.2.5:8767/*) printf 000; exit 7 ;;
  http://127.0.0.1:8767/*) eigene="Origin: https://start.netz.ts.net"
  [[ $A = *"Tailscale-User-Login: ich@example.com"* ]] || code=403 ;;
esac
if [ $code = 200 ] && [[ $A != *-K* ]]; then code=401; fi
if [ $code = 200 ] && [[ $A = *Origin:* ]] && [[ $A != *"$eigene -"* ]]; then code=403; fi
if [[ $A = *http_code* ]]; then printf $code; else echo '<input name="_csrf_token" value="t">'; fi
X
printf '#!/bin/bash\necho "1.1.1.1 via 192.0.2.1 dev eth0 src 192.0.2.5 uid 0"\n' > stub/ip
printf '#!/bin/bash\necho portman\n' > stub/hostname
printf '#!/bin/bash\necho 0123456789abcdef01234567\n' > stub/openssl
printf '#!/bin/bash\nexit 0\n' | tee stub/chown stub/systemctl > stub/sleep
chmod +x stub/*
tr -d '\r' < "SKRIPT" | sed "s#/root/#$W/root/#g; s#/etc/caddy/#$W/caddy/#g" > lauf.sh
PATH="$W/stub:$PATH" bash lauf.sh "$@"
"""
# chatgpt.sh mit umgelenkten Pfaden; Herunterladen, Dienst und Bereitschaft werden nachgestellt.
CHATGPT_PROBE = r"""
set -eu
W=$PWD; export W FALL=$1; shift
mkdir -p stub etc sbin opt
printf '#!/bin/bash\necho x86_64\n' > stub/uname
printf '#!/bin/bash\nexit 0\n' | tee stub/runuser stub/sleep > stub/journalctl
printf '#!/bin/bash\necho "$*" >> "$W/dienst.log"\n' > stub/systemctl
cat > stub/curl <<'X'
#!/bin/bash
case "$*" in *readyz*) [ "$FALL" != gesperrt ] ;; *) cp "$W/tunnel.zip" "$5" ;; esac
X
cat > stub/python3 <<'X'
#!/bin/bash
mkdir -p "$5"; cp "$W/tunnel.zip" "$5/tunnel-client-runtime"
X
chmod +x stub/*
echo programm > tunnel.zip
SUMME=$(sha256sum tunnel.zip | cut -d' ' -f1); [ "$FALL" != falsch ] || SUMME=${SUMME//[0-9]/0}
tr -d '\r' < "SKRIPT" | sed "s#^SUMME=[0-9a-f]*#SUMME=$SUMME#; s#=/opt/portman-chatgpt#=$W/opt/pc#; s#=/etc/#=$W/etc/#; s#/usr/local/sbin#$W/sbin#g" > lauf.sh
PATH="$W/stub:$PATH" bash lauf.sh "$@"
"""
# tailscale.sh mit umgelenkten Pfaden; Paketquelle, Tailscale und Dienst werden nachgestellt. FALL ohne: kein Konto gemeldet.
TAILSCALE_PROBE = r"""
set -eu
W=$PWD; export W FALL=$1; shift
mkdir -p stub etc/default sbin keyrings sources skripte
echo 'VERSION_CODENAME=trixie' > etc/os-release
cat > stub/apt-get <<'X'
#!/bin/bash
[ "$1" = install ] || exit 0
printf 'PORT="41641"\nFLAGS=""\n' > "$W/etc/default/tailscaled"; cp "$W/programm" "$W/stub/tailscale"
X
cat > programm <<'X'
#!/bin/bash
echo "tailscale $*" >> "$W/ablauf.log"
case "$1 ${2:-}" in
  "status --json") [ -f "$W/an" ] && Z=Running || Z=NeedsLogin
    K='"7":{"LoginName":"ich@example.com"}'; [ "$FALL" != ohne ] || K=""
    echo "{\"BackendState\":\"$Z\",\"Self\":{\"DNSName\":\"start.netz.ts.net.\",\"UserID\":7},\"User\":{$K}}" ;;
  "up --reset") touch "$W/an" ;;
  "serve --bg") touch "$W/frei" ;;
  "serve reset") rm -f "$W/frei" ;;
  "serve status") [ ! -f "$W/frei" ] || echo "|-- / proxy http://127.0.0.1:8767" ;;
esac
X
printf '#!/bin/bash\necho "adresse $*" >> "$W/ablauf.log"\n' > skripte/adresse-setzen.sh
printf '#!/bin/bash\necho "curl $*" >> "$W/ablauf.log"\n' > stub/curl
printf '#!/bin/bash\necho "dienst $*" >> "$W/ablauf.log"\n' > stub/systemctl
printf '#!/bin/bash\nexit 0\n' > stub/sleep
printf '#!/bin/bash\n"%s" "$@" | tr -d "\\r"\n' "$PYTHON" > stub/python3
chmod +x programm stub/*
tr -d '\r' < "SKRIPT" | sed "s#=/etc/#=$W/etc/#; s#\. /etc/os-release#. $W/etc/os-release#; s#=/dev/net/tun#=$W/tun#; s#=/usr/local/sbin#=$W/sbin#; s#/usr/share/keyrings#$W/keyrings#g; s#/etc/apt/sources.list.d#$W/sources#g" > skripte/tailscale.sh
PATH="$W/stub:$PATH" bash skripte/tailscale.sh "$@"
"""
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
    def test_public_address_is_optional_remembered_and_guarded(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "probe.sh").write_text(ADDRESS_PROBE.replace("SKRIPT", (LXC / "adresse-setzen.sh").as_posix()), encoding="utf-8", newline="\n")

            def run(*arguments, valid="ja"):
                result = subprocess.run(["bash", "probe.sh", valid, *arguments], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=300)
                return result, (root / "caddy" / "Caddyfile").read_text(encoding="utf-8")

            result, home = run()
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            self.assertNotIn("8766", home)                       # ohne Auftrag kein Zugang aus dem Internet
            result, public = run("--oeffentlich", "Start.Example.com")
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            self.assertTrue(public.startswith(home))             # der Zugang im Heimnetz bleibt unverändert
            block = public[len(home):]
            self.assertTrue(block.startswith("http://start.example.com:8766 {\n\tbind 127.0.0.1\n"), block)
            self.assertLess(block.index("respond @ohne_cloudflare"), block.index("basicauth"))
            self.assertLess(block.index("basicauth"), block.index("reverse_proxy"))
            rule = re.search(r'header_up Origin "(.*?)" "', block)[1]
            self.assertTrue(re.fullmatch(rule, "https://start.example.com"))
            for origin in ("https://192.0.2.5", "http://start.example.com", "https://startxexample.com", "https://start.example.com.fremd.example"):
                self.assertIsNone(re.search(rule, origin), origin)
            self.assertIn("Internet: https://start.example.com/neu/", (root / "root" / "portman-zugang.txt").read_text(encoding="utf-8"))
            self.assertEqual(run()[1], public)                   # spätere Läufe behalten die Adresse
            for wrong in (["--oeffentlich", "https://start.example.com/neu/"], ["--oeffentlich", "a.de {"], ["--oeffentlich"], ["--unbekannt"]):
                result, unchanged = run(*wrong)
                self.assertEqual((result.returncode, unchanged), (2, public), wrong)
            result, unchanged = run("--oeffentlich", "neu.example.com", "--neues-kennwort", valid="nein")
            self.assertEqual((result.returncode, unchanged), (1, public))
            self.assertEqual((root / "root" / "portman-oeffentlich.txt").read_text(encoding="utf-8").strip(), "start.example.com")
            result, closed = run("--oeffentlich", "aus")
            self.assertEqual((result.returncode, closed), (0, home), result.stderr)
            self.assertFalse((root / "root" / "portman-oeffentlich.txt").exists())

    @unittest.skipUnless(which("bash"), "bash fehlt")
    def test_tailscale_address_accepts_only_the_own_account(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "probe.sh").write_text(ADDRESS_PROBE.replace("SKRIPT", (LXC / "adresse-setzen.sh").as_posix()), encoding="utf-8", newline="\n")

            def run(*arguments):
                result = subprocess.run(["bash", "probe.sh", "ja", *arguments], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=300)
                return result, (root / "caddy" / "Caddyfile").read_text(encoding="utf-8")
            home = run()[1]
            self.assertNotIn("8767", home)
            result, own = run("--tailscale", "start.netz.ts.net", "ich@example.com")
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            self.assertTrue(own.startswith(home))
            block = own[len(home):]
            self.assertTrue(block.startswith('http://:8767 {\n\tbind 127.0.0.1\n'), block)
            self.assertIn('@fremdes_konto not header Tailscale-User-Login "ich@example.com"\n', block)
            self.assertLess(block.index("respond @fremdes_konto"), block.index("basicauth"))
            self.assertLess(block.index("basicauth"), block.index("reverse_proxy"))
            rule = re.search(r'header_up Origin "(.*?)" "', block)[1]
            self.assertTrue(re.fullmatch(rule, "https://start.netz.ts.net"))
            for origin in ("https://start.netz.ts.net.fremd.example", "https://andere.netz.ts.net", "http://start.netz.ts.net"):
                self.assertIsNone(re.search(rule, origin), origin)
            self.assertEqual(run()[1], own, "spätere Läufe behalten den Zugang")
            for wrong in (["start.example.com", "ich@example.com"], ["start.netz.ts.net", "*"], ["start.netz.ts.net", '*@x" {'], ["start.netz.ts.net"]):
                result, unchanged = run("--tailscale", *wrong)
                self.assertEqual((result.returncode, unchanged), (2, own), wrong)
            both = run("--oeffentlich", "start.example.com")[1]
            self.assertIn("8766", both)
            self.assertIn("8767", both)
            self.assertNotIn("8767", run("--tailscale", "aus")[1])
            self.assertEqual(run("--oeffentlich", "aus")[1], home)

    @unittest.skipUnless(which("bash"), "bash fehlt")
    def test_tailscale_setup_locks_first_and_shares_afterwards(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "probe.sh").write_text(TAILSCALE_PROBE.replace("SKRIPT", (LXC / "tailscale.sh").as_posix()), encoding="utf-8", newline="\n")

            def run(fall, *arguments):
                (root / "ablauf.log").write_text("", encoding="utf-8")
                result = subprocess.run(["bash", "probe.sh", fall, *arguments], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=300,
                                        env={**os.environ, "PYTHON": Path(sys.executable).as_posix()})
                return result, (root / "ablauf.log").read_text(encoding="utf-8")
            self.assertEqual(run("gut", "Zwei Worte")[0].returncode, 2)
            self.assertEqual(run("gut", "--status")[0].returncode, 1)
            result, log = run("ohne")
            self.assertEqual((result.returncode, "adresse" in log, "serve" in log), (1, False, False), "ohne bekanntes Konto keine Freigabe")
            (root / "an").unlink()
            result, log = run("gut", "Start")
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            self.assertIn("tailscale up --reset --accept-dns=false --hostname=start\n", log)
            lock, share = "adresse --tailscale start.netz.ts.net ich@example.com\n", "tailscale serve --bg --https=443 http://127.0.0.1:8767\n"
            self.assertLess(log.index(lock), log.index(share))
            self.assertNotIn("funnel", log)
            self.assertEqual((root / "etc" / "default" / "tailscaled").read_text(encoding="utf-8"), 'PORT="41641"\nFLAGS="--tun=userspace-networking"\n')
            self.assertTrue((root / "sbin" / "portman-tailscale").exists() and (root / "sbin" / "portman-adresse").exists())
            self.assertIn("https://start.netz.ts.net/neu/", run("gut", "--status")[0].stdout)
            result, log = run("gut")
            self.assertEqual((result.returncode, "tailscale up" in log), (0, False), "schon angemeldet")
            result, log = run("gut", "--aus")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("tailscale serve reset\n", log)
            self.assertIn("adresse --tailscale aus\n", log)
            self.assertEqual(run("gut", "--status")[0].returncode, 1)

    @unittest.skipUnless(which("bash"), "bash fehlt")
    def test_chatgpt_tunnel_checks_download_and_keeps_the_key_private(self):
        tunnel, key = "tunnel_" + "a1" * 16, "sk-" + "testwert" * 4
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "probe.sh").write_text(CHATGPT_PROBE.replace("SKRIPT", (LXC / "chatgpt.sh").as_posix()), encoding="utf-8", newline="\n")
            access, unit = root / "etc" / "portman-chatgpt.env", root / "etc" / "systemd" / "system" / "portman-chatgpt.service"
            unit.parent.mkdir(parents=True)

            def run(fall, answers, *arguments):
                result = subprocess.run(["bash", "probe.sh", fall, *arguments], cwd=root, input=answers.encode(), capture_output=True, timeout=300)
                result.stdout, result.stderr = result.stdout.decode("utf-8", "replace"), result.stderr.decode("utf-8", "replace")
                self.assertNotIn(key, result.stdout + result.stderr)
                return result
            for wrong in (f"kein-tunnel\n{key}\n", f"{tunnel}\nkein-schluessel\n"):
                self.assertEqual(run("gut", wrong).returncode, 2)
            self.assertEqual(run("falsch", f"{tunnel}\n{key}\n").returncode, 1)
            self.assertFalse(access.exists() or unit.exists() or (root / "opt" / "pc").exists(), "Abbruch ändert nichts")
            result = run("gut", f"{tunnel}\n{key}\n")
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            written = access.read_text(encoding="utf-8")
            self.assertEqual(written, f"CONTROL_PLANE_TUNNEL_ID={tunnel}\nCONTROL_PLANE_API_KEY={key}\n")
            service = unit.read_text(encoding="utf-8")
            self.assertNotIn(key, service)
            self.assertNotIn("--mit-buchungen", service)
            self.assertIn("User=portman\n", service)
            self.assertTrue((root / "sbin" / "portman-chatgpt").exists())
            self.assertEqual(run("gut", "\n\n").returncode, 0)          # Enter behält beides
            self.assertEqual(access.read_text(encoding="utf-8"), written)
            blocked = run("gesperrt", "\n\n")
            self.assertEqual(blocked.returncode, 1)
            self.assertIn("Tunnels: Read + Use", blocked.stderr)
            self.assertEqual(run("gut", "", "--aus").returncode, 0)
            self.assertFalse(access.exists() or unit.exists())

    @unittest.skipUnless(which("bash"), "bash fehlt")
    def test_shell_scripts_have_valid_syntax(self):
        for script in sorted(LXC.glob("*.sh")):
            result = subprocess.run(["bash", "-n"], input=script.read_bytes().replace(b"\r\n", b"\n"), capture_output=True)
            self.assertEqual(result.returncode, 0, (script.name, result.stderr))

    @unittest.skipUnless(which("bash") and which("git"), "bash oder git fehlt")
    def test_failed_update_returns_to_the_previous_version(self):
        """Der Ablauf von aktualisieren.sh mit nachgestellten Diensten: gelungen, Pakete fehlerhaft, Start fehlerhaft."""
        for fall in ("gut", "pakete", "start"):
            with self.subTest(fall), TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                (root / "probe.sh").write_text(UPDATE_PROBE.replace("SKRIPT", (LXC / "aktualisieren.sh").as_posix()), encoding="utf-8", newline="\n")
                result = subprocess.run(["bash", "probe.sh", fall], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=300)
                log = (root / "dienst.log").read_text(encoding="utf-8").split()
                self.assertEqual(log[-1], "start", (result.stdout, result.stderr))
                database = (root / "daten" / "profil" / "v10.sqlite").read_text(encoding="utf-8").strip()
                self.assertEqual((root / "stand").read_text(encoding="utf-8").strip(), "neu" if fall == "gut" else "alt", result.stderr)
                self.assertEqual(result.returncode, 0 if fall == "gut" else 1, (result.stdout, result.stderr))
                self.assertEqual(database, "umgestellt" if fall == "gut" else "vorher")
                failed = list((root / "daten").glob("v10-fehlversuch-*/v10.sqlite"))
                self.assertEqual([path.read_text(encoding="utf-8").strip() for path in failed], ["umgestellt"] if fall == "start" else [])
                self.assertEqual((root / "sbin" / "portman-aktualisieren").exists(), fall == "gut")
                if fall != "gut":
                    self.assertIn("Portman läuft wieder", result.stderr)


    @unittest.skipUnless(which("bash") and which("git"), "bash oder git fehlt")
    def test_update_survives_a_short_network_failure(self):
        for fall in ("netz", "offline"):
            with self.subTest(fall), TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                (root / "probe.sh").write_text(UPDATE_PROBE.replace("SKRIPT", (LXC / "aktualisieren.sh").as_posix()), encoding="utf-8", newline="\n")
                result = subprocess.run(["bash", "probe.sh", fall], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=300)
                self.assertEqual(result.returncode, 0 if fall == "netz" else 1, (result.stdout, result.stderr))
                self.assertEqual((root / "stand").read_text(encoding="utf-8").strip(), "neu" if fall == "netz" else "alt")
                if fall == "netz":
                    self.assertIn("Portman ist aktuell", result.stdout)
                    self.assertTrue((root / "sbin" / "portman-aufraeumen").exists())
                else:
                    self.assertIn("Es wurde nichts geändert", result.stderr)
                    self.assertFalse((root / "dienst.log").exists(), "Portman darf nicht angehalten werden")

    @unittest.skipUnless(which("bash"), "bash fehlt")
    def test_cleanup_removes_only_old_copies(self):
        keep = {"profil", "abgleich", "belege", "profil-bis-20260103-000000", "profil-bis-eigene", "v10-vor-aaa-20260105-000000.sqlite", "neu-frisch"}
        old = {"profil-bis-20260101-000000", "profil-bis-20260102-000000", "profil-fehlerhaft-20260104-000000", "v10-fehlversuch-abc-20260104-000000",
               "v10-vor-fff-20260101-000000.sqlite"}

        def run(phase="bestaetigt", healthy="ja", *arguments):
            with TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                (root / "daten").mkdir()
                for name in keep | old:
                    path = root / "daten" / name
                    if name.endswith(".sqlite"):
                        path.write_bytes(b"x")
                    else:
                        path.mkdir(parents=True)
                        (path / "inhalt").write_bytes(b"x")
                (root / "daten" / "abgleich" / "stand.json").write_text(json.dumps({"phase": phase}), encoding="utf-8")
                (root / "probe.sh").write_text(CLEAN_PROBE.replace("SKRIPT", (LXC / "aufraeumen.sh").as_posix()), encoding="utf-8", newline="\n")
                result = subprocess.run(["bash", "probe.sh", healthy, *arguments], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=300)
                return result, {path.name for path in (root / "daten").iterdir()}

        result, left = run("bestaetigt", "ja", "--ja")
        self.assertEqual((result.returncode, left), (0, keep), (result.stdout, result.stderr))
        result, left = run()                          # ohne Konsole und ohne --ja nur anzeigen
        self.assertEqual((result.returncode, left), (0, keep | old), result.stderr)
        for name in old:
            self.assertIn(name, result.stdout.split("Kann weg:")[1])
        for phase, healthy in (("eingesetzt", "ja"), ("bereit", "ja"), ("bestaetigt", "nein")):
            result, left = run(phase, healthy, "--ja")
            self.assertEqual((result.returncode, left), (3, keep | old), (phase, healthy, result.stderr))


if __name__ == "__main__":
    unittest.main()
