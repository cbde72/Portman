#!/usr/bin/env bash
# Im Container als root: holt den aktuellen Stand von main, sichert vorher die Datenbank und startet Portman neu.
# Schlägt ein Schritt fehl, kehrt das Skript zum vorherigen Stand zurück und startet Portman damit wieder.
set -euo pipefail
REPO=/opt/portman/repo
PROFIL=/var/lib/portman/profil
cd /   # der Benutzer portman darf /root nicht lesen
als_portman() { runuser -u portman -- env HOME=/var/lib/portman "$@"; }
# Kurze Aussetzer der Namensauflösung oder des Internets überbrücken: versuche <Anzahl> <Befehl …>, dazwischen 10 Sekunden.
versuche() {
  local anzahl=$1 nummer; shift
  for nummer in $(seq 1 "$anzahl"); do
    if "$@"; then return 0; fi
    [ "$nummer" -lt "$anzahl" ] || return 1
    echo "Netzwerk oder Gegenstelle antwortet nicht, neuer Versuch in 10 Sekunden ($nummer von $((anzahl - 1)))." >&2
    sleep 10
  done
}
# Die Befehle unter /usr/local/sbin sind Kopien: mit dem Programm erneuern.
erneuere_befehle() {
  local paar
  for paar in aktualisieren.sh:portman-aktualisieren daten-einspielen.sh:portman-daten adresse-setzen.sh:portman-adresse aufraeumen.sh:portman-aufraeumen chatgpt.sh:portman-chatgpt tailscale.sh:portman-tailscale; do
    install -m 755 "$REPO/portman-v10/scripts/lxc/${paar%%:*}" "/usr/local/sbin/${paar##*:}" || echo "Hinweis: ${paar##*:} wurde nicht erneuert." >&2
  done
  install -m 644 "$REPO/portman-v10/scripts/lxc/paket.py" "$REPO/portman-v10/scripts/lxc/requirements.txt" /usr/local/lib/portman/ || echo "Hinweis: Hilfsdateien wurden nicht erneuert." >&2
}
installiere_pakete() {
  versuche 3 als_portman /opt/portman/uv/bin/uv pip install -q --python /opt/portman/venv/bin/python -r "$REPO/portman-v10/scripts/lxc/requirements.txt" || return 1
  als_portman /opt/portman/uv/bin/uv pip install -q --python /opt/portman/venv/bin/python --no-deps -e "$REPO/portman-parsers" -e "$REPO/portman-v10" || return 1
}
antwortet() {
  for _ in $(seq 1 60); do
    if curl -fs -o /dev/null http://127.0.0.1:8765/health; then return 0; fi
    sleep 2
  done
  return 1
}
if ! versuche 7 als_portman git -C "$REPO" fetch -q origin main; then
  echo "ABGEBROCHEN: GitHub ist nicht erreichbar. Es wurde nichts geändert, Portman läuft unverändert weiter." >&2
  exit 1
fi
ALT=$(als_portman git -C "$REPO" rev-parse --short HEAD)
NEU=$(als_portman git -C "$REPO" rev-parse --short origin/main)
if [ "$ALT" = "$NEU" ]; then erneuere_befehle; echo "Portman ist aktuell ($ALT)."; exit 0; fi
STEMPEL=$(date +%Y%m%d-%H%M%S)
SICHERUNG=/var/lib/portman/v10-vor-$NEU-$STEMPEL.sqlite
NEU_GESTARTET=""
zurueck() {
  trap - EXIT
  set +e
  echo "FEHLER: Aktualisierung auf $NEU fehlgeschlagen. Portman kehrt zu $ALT zurück." >&2
  if [ -n "$NEU_GESTARTET" ]; then
    # Das neue Programm kann die Datenbank schon umgestellt haben: Stand von vorher einsetzen, den anderen aufheben.
    systemctl stop portman
    ABLAGE=/var/lib/portman/v10-fehlversuch-$NEU-$STEMPEL
    als_portman mkdir -p "$ABLAGE" && als_portman cp -p "$SICHERUNG" "$PROFIL/v10.sqlite.zurueck" \
      && als_portman find "$PROFIL" -maxdepth 1 \( -name v10.sqlite -o -name v10.sqlite-wal -o -name v10.sqlite-shm \) -exec mv -t "$ABLAGE" {} + \
      && als_portman mv "$PROFIL/v10.sqlite.zurueck" "$PROFIL/v10.sqlite" \
      && echo "Datenbank von vorher eingesetzt; der Fehlversuch liegt in $ABLAGE." >&2
  fi
  als_portman git -C "$REPO" reset -q --keep "$ALT"
  installiere_pakete || echo "Hinweis: Die früheren Pakete ließen sich nicht vollständig wiederherstellen." >&2
  systemctl start portman
  if antwortet; then echo "Portman läuft wieder mit $ALT. Protokoll: journalctl -u portman -n 50" >&2
  else echo "Portman antwortet auch mit $ALT nicht. Datenbank von vorher: $SICHERUNG. Protokoll: journalctl -u portman -n 50" >&2; fi
  exit 1
}
trap zurueck EXIT
trap 'exit 1' INT TERM HUP
systemctl stop portman
als_portman /opt/portman/venv/bin/python -c 'import sqlite3,sys; a=sqlite3.connect(sys.argv[1]); b=sqlite3.connect(sys.argv[2]); a.backup(b); b.execute("PRAGMA journal_mode=DELETE"); b.close()' "$PROFIL/v10.sqlite" "$SICHERUNG"
# Folgt main auch nach einem neu aufgesetzten Verlauf; eigene Änderungen im Programmordner führen zum Abbruch statt zu Verlust.
als_portman git -C "$REPO" reset -q --keep origin/main
installiere_pakete
NEU_GESTARTET=ja
systemctl start portman
antwortet
trap - EXIT INT TERM HUP
erneuere_befehle
echo "Aktualisiert: $ALT -> $NEU. Datenbank von vorher: $SICHERUNG"
