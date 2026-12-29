#!/usr/bin/env bash
# Im Container als root: macht Portman unterwegs über Tailscale erreichbar (docs/Tailscale.md), nur für das eigene Konto.
# Am Router wird kein Port geöffnet; außerhalb des eigenen Tailscale-Netzes bleibt Portman unerreichbar.
# Aufruf: portman-tailscale [NAME]    einrichten oder erneuern; NAME = erstes Wort der Adresse (Vorgabe: start)
#         portman-tailscale --status  Zustand zeigen
#         portman-tailscale --aus     Zugang sperren und Tailscale anhalten; die Anmeldung bleibt gespeichert
set -euo pipefail
PORT=8767
EINSTELLUNG=/etc/default/tailscaled
TUN=/dev/net/tun
SBIN=/usr/local/sbin
ORDNER=$(dirname "$(readlink -f "$0")")
cd /
# Aus dem Programmordner gestartet: dessen Adressskript nehmen, denn die Kopie unter /usr/local/sbin kann älter sein.
ADRESSE=$SBIN/portman-adresse
[ ! -f "$ORDNER/adresse-setzen.sh" ] || ADRESSE="$ORDNER/adresse-setzen.sh"
# Zustand, Adresse und Anmeldung dieses Geräts, je eine Zeile
geraet() {
  tailscale status --json 2>/dev/null | python3 -c '
import json, sys
s = json.load(sys.stdin); g = s.get("Self") or {}
print(s.get("BackendState") or "")
print((g.get("DNSName") or "").rstrip("."))
print(((s.get("User") or {}).get(str(g.get("UserID"))) or {}).get("LoginName") or "")' || true
}

NAME=start
case "${1:-}" in
  "") NAME="" ;;
  --status)
    command -v tailscale >/dev/null || { echo "Tailscale ist nicht installiert."; exit 1; }
    mapfile -t STAND < <(geraet)
    [ "${STAND[0]:-}" = Running ] || { echo "Tailscale ist nicht verbunden (Zustand: ${STAND[0]:-unbekannt})."; exit 1; }
    if tailscale serve status 2>/dev/null | grep -q "127.0.0.1:$PORT"; then echo "Portman ist über Tailscale erreichbar: https://${STAND[1]}/neu/"; exit 0; fi
    echo "Tailscale ist verbunden, Portman ist darüber aber nicht freigegeben. Einrichten: portman-tailscale"; exit 1 ;;
  --aus)
    if command -v tailscale >/dev/null; then
      tailscale serve reset || true
      systemctl disable -q --now tailscaled || true
    fi
    bash "$ADRESSE" --tailscale aus
    echo "Der Zugang über Tailscale ist gesperrt. Wieder einrichten: portman-tailscale"; exit 0 ;;
  -*) echo "Aufruf: portman-tailscale [NAME|--status|--aus]" >&2; exit 2 ;;
  *) NAME=${1,,}
    [[ $NAME =~ ^[a-z0-9]([a-z0-9-]{0,40}[a-z0-9])?$ ]] || { echo "FEHLER: Der Name darf nur Buchstaben, Ziffern und Bindestriche enthalten." >&2; exit 2; } ;;
esac

if ! command -v tailscale >/dev/null; then
  echo "-- Tailscale installieren (Paketquelle des Herstellers)"
  STAND_DEBIAN=$(. /etc/os-release; echo "$VERSION_CODENAME")
  QUELLE=https://pkgs.tailscale.com/stable/debian/$STAND_DEBIAN
  mkdir -p --mode=0755 /usr/share/keyrings
  curl -fsSL --retry 3 "$QUELLE.noarmor.gpg" -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  curl -fsSL --retry 3 "$QUELLE.tailscale-keyring.list" -o /etc/apt/sources.list.d/tailscale.list
  apt-get update -q
  apt-get install -y -q tailscale
fi
# Ohne Netzwerkgerät im Container arbeitet Tailscale im eigenen Prozess; am Proxmox-Host ist nichts zu ändern.
if [ ! -c "$TUN" ] && ! grep -qs 'tun=userspace-networking' "$EINSTELLUNG"; then
  if grep -qs '^FLAGS=' "$EINSTELLUNG"; then sed -i 's/^FLAGS=.*/FLAGS="--tun=userspace-networking"/' "$EINSTELLUNG"
  else echo 'FLAGS="--tun=userspace-networking"' >> "$EINSTELLUNG"; fi
fi
systemctl enable -q tailscaled
systemctl restart tailscaled
for _ in $(seq 1 15); do mapfile -t STAND < <(geraet); [[ ${STAND[0]:-} =~ ^(|NoState|Starting)$ ]] || break; sleep 1; done

echo "-- Anmeldung bei Tailscale"
# Die Namensauflösung des Containers bleibt unverändert (accept-dns).
if [ "${STAND[0]:-}" = Running ]; then tailscale set --accept-dns=false ${NAME:+--hostname="$NAME"}
else
  echo "Die folgende Adresse am PC oder Handy öffnen und mit dem eigenen Konto anmelden. Das Skript wartet so lange."
  tailscale up --reset --accept-dns=false --hostname="${NAME:-start}"
fi
for _ in $(seq 1 15); do mapfile -t STAND < <(geraet); [ "${STAND[0]:-}" != Running ] || [ -z "${STAND[1]:-}" ] || break; sleep 1; done
ADRESSNAME=${STAND[1]:-}; KONTO=${STAND[2]:-}
[ "${STAND[0]:-}" = Running ] && [ -n "$ADRESSNAME" ] && [ -n "$KONTO" ] \
  || { echo "ABGEBROCHEN: Tailscale nennt keine Adresse oder kein Konto. In der Tailscale-Verwaltung unter DNS muss MagicDNS eingeschaltet sein." >&2; exit 1; }

echo "-- Portman vorbereiten"
bash "$ADRESSE" --tailscale "$ADRESSNAME" "$KONTO"   # erst die Sperre für fremde Konten, dann die Freigabe
if [ -f "$ORDNER/adresse-setzen.sh" ]; then
  install -m 755 "$ORDNER/adresse-setzen.sh" "$SBIN/portman-adresse"
  install -m 755 "$ORDNER/tailscale.sh" "$SBIN/portman-tailscale"
fi
echo "-- Freigabe im eigenen Tailscale-Netz"
echo "Bleibt das Skript hier stehen: zustimmen, mit Strg+C abbrechen und portman-tailscale starten."
echo "Fragt Tailscale nach HTTPS-Zertifikaten, die genannte Adresse öffnen und zustimmen. Der Name $ADRESSNAME steht danach in öffentlichen Zertifikatslisten."
tailscale serve --bg --https=443 "http://127.0.0.1:$PORT"
echo "Fertig. Auf dem Handy mit demselben Tailscale-Konto öffnen: https://$ADRESSNAME/neu/"
