#!/usr/bin/env bash
# Im Container als root: richtet HTTPS und Anmeldung für die aktuelle Adresse ein und prüft beides.
# Nach einem Wechsel der IP-Adresse erneut ausführen. Neues Kennwort: portman-adresse --neues-kennwort
set -euo pipefail
ZUGANG=/root/portman-zugang.txt
NAME=$(hostname)
IP=$(ip -4 route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)
[ -n "$IP" ] || { echo "FEHLER: keine IPv4-Adresse gefunden." >&2; exit 1; }
umask 077
cd /
KENNWORT=$(sed -n 's/^Kennwort: //p' "$ZUGANG" 2>/dev/null || true)
if [ -z "$KENNWORT" ] || [ "${1:-}" = --neues-kennwort ]; then KENNWORT=$(openssl rand -hex 12); fi
printf 'Adresse: https://%s/neu/\nBenutzer: portman\nKennwort: %s\n' "$IP" "$KENNWORT" > "$ZUGANG"
HASH=$(caddy hash-password --plaintext "$KENNWORT")

# Portman selbst lauscht nur auf 127.0.0.1 und prüft bei jeder Änderung die Herkunft. Nur die eigene Adresse wird
# dafür umgeschrieben; Anfragen fremder Seiten behalten ihre Herkunft und werden von Portman abgelehnt.
EIGENE="${IP//./[.]}|$NAME|$NAME[.]local|$NAME[.]fritz[.]box"
cat > /etc/caddy/Caddyfile <<CADDY
{
	skip_install_trust
}
https://$IP, https://$NAME, https://$NAME.local, https://$NAME.fritz.box {
	tls internal
	encode gzip
	basicauth {
		portman $HASH
	}
	reverse_proxy 127.0.0.1:8765 {
		header_up Host 127.0.0.1:8765
		header_up Origin "^https://($EIGENE)\$" "http://127.0.0.1:8765"
		header_up Referer "^https://($EIGENE)/" "http://127.0.0.1:8765/"
		header_up -Authorization
	}
}
CADDY
chown root:caddy /etc/caddy/Caddyfile
chmod 640 /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || { echo "FEHLER: Caddy-Einstellungen ungültig." >&2; exit 1; }
systemctl enable -q caddy
systemctl restart caddy

# Selbsttest über die echte Adresse
ARBEIT=$(mktemp -d); trap 'rm -rf "$ARBEIT"' EXIT
printf 'user = "portman:%s"\ninsecure\nsilent\n' "$KENNWORT" > "$ARBEIT/curl"
antwort() { curl -o /dev/null -w '%{http_code}' "$@" || true; }
for _ in $(seq 1 30); do
  [ "$(antwort -ks "https://$IP/health")" = 401 ] && break
  sleep 1
done
pruefe() { if [ "$2" = "$3" ]; then echo "  ok: $1"; else echo "  FEHLER: $1 (Antwort $3 statt $2)" >&2; FEHLER=1; fi; }
FEHLER=0
pruefe "ohne Kennwort gesperrt" 401 "$(antwort -ks "https://$IP/neu/")"
pruefe "mit Kennwort erreichbar" 200 "$(antwort -K "$ARBEIT/curl" -c "$ARBEIT/cookies" "https://$IP/accounts")"
TOKEN=$(curl -K "$ARBEIT/curl" -b "$ARBEIT/cookies" -c "$ARBEIT/cookies" "https://$IP/accounts" | grep -o 'name="_csrf_token" value="[^"]*"' | head -1 | sed 's/.*value="//; s/"$//' || true)
senden() { antwort -K "$ARBEIT/curl" -b "$ARBEIT/cookies" -H "Origin: $1" --data-urlencode "_csrf_token=$TOKEN" -d iban= "https://$IP/bank-codes/lookup"; }
pruefe "Formulare von der eigenen Adresse erlaubt" 200 "$(senden "https://$IP")"
pruefe "Formulare fremder Seiten abgelehnt" 403 "$(senden "https://fremd.example")"
[ "$FEHLER" = 0 ] || exit 1
echo "Portman ist im Heimnetz erreichbar: https://$IP/neu/"
echo "Benutzer und Kennwort stehen in $ZUGANG (nur für root lesbar)."
