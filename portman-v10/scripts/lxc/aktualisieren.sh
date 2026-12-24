#!/usr/bin/env bash
# Im Container als root: holt den aktuellen Stand von main, sichert vorher die Datenbank und startet Portman neu.
set -euo pipefail
REPO=/opt/portman/repo
cd /   # der Benutzer portman darf /root nicht lesen
als_portman() { runuser -u portman -- env HOME=/var/lib/portman "$@"; }
als_portman git -C "$REPO" fetch -q origin main
ALT=$(als_portman git -C "$REPO" rev-parse --short HEAD)
NEU=$(als_portman git -C "$REPO" rev-parse --short origin/main)
if [ "$ALT" = "$NEU" ]; then echo "Portman ist aktuell ($ALT)."; exit 0; fi
SICHERUNG=/var/lib/portman/v10-vor-$NEU-$(date +%Y%m%d-%H%M%S).sqlite
systemctl stop portman
als_portman /opt/portman/venv/bin/python -c 'import sqlite3,sys; a=sqlite3.connect(sys.argv[1]); b=sqlite3.connect(sys.argv[2]); a.backup(b); b.close()' /var/lib/portman/profil/v10.sqlite "$SICHERUNG"
als_portman git -C "$REPO" merge -q --ff-only origin/main
als_portman /opt/portman/uv/bin/uv pip install -q --python /opt/portman/venv/bin/python -r "$REPO/portman-v10/scripts/lxc/requirements.txt"
als_portman /opt/portman/uv/bin/uv pip install -q --python /opt/portman/venv/bin/python --no-deps -e "$REPO/portman-parsers" -e "$REPO/portman-v10"
systemctl start portman
for _ in $(seq 1 60); do
  if curl -fs -o /dev/null http://127.0.0.1:8765/health; then echo "Aktualisiert: $ALT -> $NEU. Datenbank von vorher: $SICHERUNG"; exit 0; fi
  sleep 2
done
echo "FEHLER: Portman antwortet nicht. Datenbank von vorher: $SICHERUNG. Protokoll: journalctl -u portman -n 50" >&2
exit 1
