#!/usr/bin/env bash
# Im Container als root: verbindet ChatGPT über den OpenAI-Tunnel mit dem nur lesenden MCP-Server von Portman (docs/MCP-Server.md).
# Der Tunnel baut nur Verbindungen nach außen auf; es wird kein Port im Heimnetz oder Internet geöffnet.
# Aufruf: portman-chatgpt             einrichten oder erneuern (Enter behält Tunnel-ID und Schlüssel)
#         portman-chatgpt --status    Zustand zeigen
#         portman-chatgpt --aus       Verbindung beenden; Schlüssel vom Server löschen
set -euo pipefail
VERSION=v0.0.23
SUMME=0283587a666e73943e6c1ecfc650e8b63eafa57aa1bd5a87aa6623d531bc8cbd   # tunnel-client-runtime, linux-amd64, laut OpenAI-Veröffentlichung
QUELLE=https://github.com/openai/tunnel-client/releases/download/$VERSION/tunnel-client-runtime-$VERSION-linux-amd64.zip
PROGRAMM=/opt/portman-chatgpt
ZUGANG=/etc/portman-chatgpt.env
DIENST=/etc/systemd/system/portman-chatgpt.service
MCP="/opt/portman/venv/bin/python /opt/portman/repo/portman-v10/scripts/mcp_server.py --daten /var/lib/portman/profil"
PRUEFADRESSE=127.0.0.1:8770
SELBST=$(readlink -f "$0")
cd /   # der Benutzer portman darf /root nicht lesen
bereit() { curl -fs -o /dev/null "http://$PRUEFADRESSE/readyz"; }

case "${1:-}" in
  "") ;;
  --status)
    if ! systemctl is-active -q portman-chatgpt; then echo "ChatGPT ist nicht verbunden (Dienst läuft nicht)."; exit 1; fi
    if bereit; then echo "Der Tunnel zu ChatGPT ist bereit."; exit 0; fi
    echo "Der Dienst läuft, der Tunnel ist aber nicht bereit. Protokoll: journalctl -u portman-chatgpt -n 30"; exit 1 ;;
  --aus)
    systemctl disable -q --now portman-chatgpt 2>/dev/null || true
    rm -f "$DIENST" "$ZUGANG"
    systemctl daemon-reload
    echo "ChatGPT ist getrennt, der Schlüssel ist vom Server gelöscht. Bitte Tunnel und Schlüssel auch bei OpenAI löschen."; exit 0 ;;
  *) echo "Aufruf: portman-chatgpt [--status|--aus]" >&2; exit 2 ;;
esac

[ "$(uname -m)" = x86_64 ] || { echo "ABGEBROCHEN: Nur für 64-Bit-Prozessoren von Intel und AMD vorbereitet." >&2; exit 1; }
echo "-- Portman prüfen"
# shellcheck disable=SC2086
runuser -u portman -- env HOME=/var/lib/portman PYTHONUTF8=1 $MCP --pruefen

echo "-- Zugang (Anleitung: docs/MCP-Server.md)"
TUNNEL=""; SCHLUESSEL=""
if [ -r "$ZUGANG" ]; then
  TUNNEL=$(sed -n 's/^CONTROL_PLANE_TUNNEL_ID=//p' "$ZUGANG")
  SCHLUESSEL=$(sed -n 's/^CONTROL_PLANE_API_KEY=//p' "$ZUGANG")
fi
read -rp "Tunnel-ID (tunnel_…)${TUNNEL:+, Enter behält die vorhandene}: " eingabe
TUNNEL=${eingabe:-$TUNNEL}
[[ $TUNNEL =~ ^tunnel_([a-z0-9]{4}_)?[a-z0-9]{32}$ ]] || { echo "ABGEBROCHEN: Das ist keine Tunnel-ID. Es wurde nichts geändert." >&2; exit 2; }
read -rsp "API-Schlüssel (sk-…, Eingabe bleibt unsichtbar)${SCHLUESSEL:+, Enter behält den vorhandenen}: " eingabe; echo
SCHLUESSEL=${eingabe:-$SCHLUESSEL}
[[ $SCHLUESSEL =~ ^sk-[A-Za-z0-9_-]{16,}$ ]] || { echo "ABGEBROCHEN: Das ist kein API-Schlüssel. Es wurde nichts geändert." >&2; exit 2; }

echo "-- Tunnelprogramm $VERSION von OpenAI"
if [ "$(cat "$PROGRAMM/version" 2>/dev/null || true)" != "$VERSION" ]; then
  ABLAGE=$(mktemp -d)
  trap 'rm -rf "$ABLAGE"' EXIT
  curl -fsSL --retry 3 -o "$ABLAGE/tunnel.zip" "$QUELLE"
  echo "$SUMME  $ABLAGE/tunnel.zip" | sha256sum -c --quiet - || { echo "ABGEBROCHEN: Prüfsumme stimmt nicht, das Programm wird nicht verwendet." >&2; exit 1; }
  python3 -m zipfile -e "$ABLAGE/tunnel.zip" "$ABLAGE/inhalt"
  install -d -m 755 "$PROGRAMM"
  install -m 755 "$ABLAGE/inhalt/tunnel-client-runtime" "$PROGRAMM/tunnel-client-runtime"
  echo "$VERSION" > "$PROGRAMM/version"
fi

echo "-- Dienst"
NEU=$(umask 077; mktemp "$ZUGANG.XXXXXX")   # nur für root lesbar
printf 'CONTROL_PLANE_TUNNEL_ID=%s\nCONTROL_PLANE_API_KEY=%s\n' "$TUNNEL" "$SCHLUESSEL" > "$NEU"
mv "$NEU" "$ZUGANG"
# PartOf und WantedBy: Der Tunnel hält und startet mit Portman, nutzt also nach Update oder Datenübertragung den neuen Stand.
cat > "$DIENST" <<UNIT
[Unit]
Description=Portman: Tunnel zu ChatGPT (nur lesend)
After=network-online.target portman.service
Wants=network-online.target
PartOf=portman.service

[Service]
User=portman
Group=portman
UMask=0077
Environment=HOME=/var/lib/portman PYTHONUTF8=1 HEALTH_LISTEN_ADDR=$PRUEFADRESSE
Environment="MCP_COMMAND=$MCP"
EnvironmentFile=$ZUGANG
ExecStart=$PROGRAMM/tunnel-client-runtime run
Restart=always
RestartSec=15
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
# SQLite braucht zum Lesen seine Begleitdateien; die Datenbank selbst öffnet der MCP-Server schreibgeschützt.
ReadWritePaths=/var/lib/portman/profil

[Install]
WantedBy=portman.service
UNIT
systemctl daemon-reload
systemctl enable -q portman-chatgpt
systemctl restart portman-chatgpt
[ "$SELBST" = /usr/local/sbin/portman-chatgpt ] || install -m 755 "$SELBST" /usr/local/sbin/portman-chatgpt

echo "-- Verbindung prüfen"
for _ in $(seq 1 30); do
  if bereit; then
    echo "Fertig: Der Tunnel ist bereit. Jetzt in ChatGPT: Plugins, +, Add custom MCP server, Connection: Tunnel."
    exit 0
  fi
  sleep 2
done
journalctl -u portman-chatgpt -n 15 --no-pager >&2 || true
echo "NICHT BEREIT: Meist fehlen dem Schlüssel die Rechte „Tunnels: Read + Use“ (neue Rechte brauchen bis zu 15 Minuten) oder die Tunnel-ID stimmt nicht." >&2
echo "Der Dienst versucht es weiter. Zustand: portman-chatgpt --status, beenden: portman-chatgpt --aus" >&2
exit 1
