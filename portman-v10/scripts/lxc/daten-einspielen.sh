#!/usr/bin/env bash
# Im Container als root: portman-daten PAKET [--ueberschreiben]
# Prüft das Datenpaket und tauscht es gegen das bisherige Profil. Wurde im Container seit dem letzten Einspielen etwas
# geändert, bricht das Skript ab, außer mit --ueberschreiben. Die zwei letzten Profile bleiben als Kopie erhalten.
set -euo pipefail
PAKET=$(readlink -f "${1:?Aufruf: portman-daten portman-profil.tar.gz [--ueberschreiben]}")
BASIS=/var/lib/portman
ZIEL=$BASIS/profil
MERKER=$BASIS/letzter-abgleich   # Datenrevision direkt nach dem letzten Einspielen
paket() { /opt/portman/venv/bin/python /usr/local/lib/portman/paket.py "$@"; }
antwortet() {
  for _ in $(seq 1 60); do
    if curl -fs -o /dev/null http://127.0.0.1:8765/health; then return 0; fi
    sleep 2
  done
  return 1
}
(cd "$(dirname "$PAKET")" && sha256sum -c --quiet "$(basename "$PAKET").sha256")
NEU=$(mktemp -d "$BASIS/neu-XXXXXX")
trap 'rm -rf "$NEU"' EXIT
tar -xzf "$PAKET" -C "$NEU" --no-same-owner
paket pruefen "$NEU/profil"
rm "$NEU/profil/umzug.json"
chown -R portman:portman "$NEU/profil"
chmod -R u=rwX,go= "$NEU/profil"

systemctl stop portman
ALT=""
if [ -d "$ZIEL" ]; then
  if [ "${2:-}" != --ueberschreiben ] && [ "$(paket revision "$ZIEL")" != "$(cat "$MERKER" 2>/dev/null || true)" ]; then
    systemctl start portman
    echo "ABGEBROCHEN: Im Container wurde seit dem letzten Abgleich etwas geändert. Es wurde nichts überschrieben." >&2
    exit 3
  fi
  ALT=$BASIS/profil-bis-$(date +%Y%m%d-%H%M%S)
  mv "$ZIEL" "$ALT"
fi
mv "$NEU/profil" "$ZIEL"
systemctl start portman
if ! antwortet; then
  echo "FEHLER: Portman startet mit den neuen Daten nicht. Protokoll: journalctl -u portman -n 50" >&2
  if [ -n "$ALT" ]; then
    systemctl stop portman
    mv "$ZIEL" "$BASIS/profil-fehlerhaft-$(date +%Y%m%d-%H%M%S)"
    mv "$ALT" "$ZIEL"
    systemctl start portman
    echo "Die bisherigen Daten sind wieder aktiv." >&2
  fi
  exit 1
fi
paket revision "$ZIEL" > "$MERKER"
echo "Portman läuft mit den neuen Daten."
# Nur eigene ältere Kopien entfernen, sonst läuft die Festplatte voll.
find "$BASIS" -maxdepth 1 -type d -name 'profil-bis-*' | sort | head -n -2 | while read -r kopie; do rm -rf "$kopie"; done
