#!/usr/bin/env bash
# Auf dem Proxmox-Host als root: legt den Container für Portman V10 an und richtet ihn mit den Daten ein.
# Ändert keine vorhandenen Container oder VMs. Vorgaben lassen sich beim Aufruf setzen, z. B.
#   IP=192.168.1.50/24 GATEWAY=192.168.1.1 bash container-erstellen.sh
set -euo pipefail
cd "$(dirname "$0")"

STORAGE=${STORAGE:-local-lvm}      # Speicher für die Festplatte des Containers
VORLAGEN=${VORLAGEN:-local}        # Speicher für die Debian-Vorlage
BRIDGE=${BRIDGE:-vmbr0}
IP=${IP:-dhcp}
GATEWAY=${GATEWAY:-}
KERNE=${KERNE:-2}
RAM=${RAM:-2048}
SWAP=${SWAP:-512}
PLATTE=${PLATTE:-20}
NAME=${NAME:-portman}

fehler() { echo "FEHLER: $*" >&2; exit 1; }
command -v pct >/dev/null || fehler "Dieses Skript läuft nur auf dem Proxmox-Host."
[ "$(id -u)" = 0 ] || fehler "Bitte als root ausführen."
for datei in portman-profil.tar.gz portman-profil.tar.gz.sha256 installieren.sh adresse-setzen.sh daten-einspielen.sh aktualisieren.sh aufraeumen.sh requirements.txt paket.py; do
  [ -f "$datei" ] || fehler "$datei fehlt neben diesem Skript."
done
sha256sum -c --quiet portman-profil.tar.gz.sha256 || fehler "Das Datenpaket ist unvollständig übertragen. Bitte erneut kopieren."
if pct list | awk 'NR>1 {print $NF}' | grep -qx "$NAME"; then
  fehler "Ein Container namens $NAME besteht bereits. Es wurde nichts geändert."
fi

NETZ="name=eth0,bridge=$BRIDGE,ip=$IP"
[ -z "$GATEWAY" ] || NETZ="$NETZ,gw=$GATEWAY"

echo "== Debian-Vorlage suchen"
pveam update >/dev/null || echo "Hinweis: Vorlagenliste nicht aktualisiert."
ID=$(pvesh get /cluster/nextid)
angelegt=""
for version in 13 12; do   # ältere Proxmox-Stände kennen Debian 13 noch nicht
  vorlage=$(pveam available --section system | awk -v muster="^debian-$version-standard" '$2 ~ muster {print $2}' | sort -V | tail -1)
  [ -n "$vorlage" ] || continue
  if ! pveam list "$VORLAGEN" | grep -q "$vorlage"; then
    pveam download "$VORLAGEN" "$vorlage" || continue
  fi
  echo "== Container $ID anlegen ($vorlage)"
  if pct create "$ID" "$VORLAGEN:vztmpl/$vorlage" --hostname "$NAME" --unprivileged 1 --features nesting=1 \
      --cores "$KERNE" --memory "$RAM" --swap "$SWAP" --rootfs "$STORAGE:$PLATTE" --net0 "$NETZ" \
      --onboot 1 --timezone host --description "Portman V10"; then
    angelegt=ja
    break
  fi
  if pct status "$ID" >/dev/null 2>&1; then fehler "Container $ID wurde nur teilweise angelegt. Bitte in Proxmox prüfen."; fi
done
[ -n "$angelegt" ] || fehler "Der Container konnte nicht angelegt werden."

pct start "$ID"
echo "== Auf das Netzwerk warten"
for versuch in $(seq 1 60); do
  if pct exec "$ID" -- getent hosts deb.debian.org >/dev/null 2>&1; then break; fi
  [ "$versuch" -lt 60 ] || fehler "Container $ID hat kein Internet. Netzwerk prüfen, danach: siehe Anleitung, Abschnitt „Installation fortsetzen“."
  sleep 2
done

echo "== Dateien übertragen"
pct exec "$ID" -- mkdir -p /root/portman-setup
for datei in portman-profil.tar.gz portman-profil.tar.gz.sha256 installieren.sh adresse-setzen.sh daten-einspielen.sh aktualisieren.sh aufraeumen.sh requirements.txt paket.py; do
  pct push "$ID" "$datei" "/root/portman-setup/$datei"
done

echo "== Portman einrichten (einige Minuten)"
pct exec "$ID" -- bash /root/portman-setup/installieren.sh
echo
echo "Fertig. Container-Nummer: $ID"
echo "Benutzer und Kennwort anzeigen:  pct exec $ID -- cat /root/portman-zugang.txt"
