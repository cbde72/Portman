#!/usr/bin/env bash
# Im Container als root: richtet HTTPS und Anmeldung für die aktuelle Adresse ein und prüft beides.
# Nach einem Wechsel der IP-Adresse erneut ausführen.
#   portman-adresse --neues-kennwort       neues, zufälliges Kennwort
#   portman-adresse --oeffentlich NAME     zusätzlich NAME über einen Cloudflare-Tunnel erlauben (docs/Internetzugriff.md)
#   portman-adresse --oeffentlich aus      diesen Zugang wieder sperren
#   portman-adresse --tailscale NAME KONTO  zusätzlich NAME über Tailscale erlauben, nur für dieses Konto; ruft portman-tailscale auf
#   portman-adresse --tailscale aus         diesen Zugang wieder sperren
set -euo pipefail
ZUGANG=/root/portman-zugang.txt
MERKER=/root/portman-oeffentlich.txt
CADDYFILE=/etc/caddy/Caddyfile
TUNNELPORT=8766
TAILMERKER=/root/portman-tailscale.txt
TAILPORT=8767
OEFFENTLICH=$(cat "$MERKER" 2>/dev/null || true)
TAILNAME=""; TAILKONTO=""
if [ -r "$TAILMERKER" ]; then read -r TAILNAME TAILKONTO < "$TAILMERKER" || true; fi
NEUES_KENNWORT=""
while [ $# -gt 0 ]; do
  case $1 in
    --neues-kennwort) NEUES_KENNWORT=ja ;;
    --oeffentlich)
      [ $# -ge 2 ] || { echo "FEHLER: Nach --oeffentlich fehlt die Adresse, zum Beispiel start.example.com, oder „aus“." >&2; exit 2; }
      OEFFENTLICH=${2,,}; [ "$OEFFENTLICH" != aus ] || OEFFENTLICH=""
      shift ;;
    --tailscale)
      if [ "${2:-}" = aus ]; then TAILNAME=""; TAILKONTO=""; shift
      else
        [ $# -ge 3 ] || { echo "FEHLER: Nach --tailscale fehlen Name und Konto oder „aus“." >&2; exit 2; }
        TAILNAME=${2,,}; TAILKONTO=$3; shift 2
        [[ $TAILNAME =~ ^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+ts\.net$ ]] || { echo "FEHLER: Der Tailscale-Name endet auf .ts.net." >&2; exit 2; }
        [[ $TAILKONTO =~ ^[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+$ ]] || { echo "FEHLER: Das Tailscale-Konto ist keine Anmeldeadresse." >&2; exit 2; }
      fi ;;
    *) echo "FEHLER: Unbekannte Angabe: $1" >&2; exit 2 ;;
  esac
  shift
done
if [ -n "$OEFFENTLICH" ] && ! [[ $OEFFENTLICH =~ ^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$ ]]; then
  echo "FEHLER: Bitte nur den Namen angeben, ohne https:// und ohne /neu/, zum Beispiel start.example.com." >&2; exit 2
fi
NAME=$(hostname)
IP=$(ip -4 route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)
[ -n "$IP" ] || { echo "FEHLER: keine IPv4-Adresse gefunden." >&2; exit 1; }
umask 077
cd /
ARBEIT=$(mktemp -d); trap 'rm -rf "$ARBEIT"' EXIT
KENNWORT=$(sed -n 's/^Kennwort: //p' "$ZUGANG" 2>/dev/null || true)
if [ -z "$KENNWORT" ] || [ -n "$NEUES_KENNWORT" ]; then KENNWORT=$(openssl rand -hex 12); fi
HASH=$(caddy hash-password --plaintext "$KENNWORT")

# Portman selbst lauscht nur auf 127.0.0.1 und prüft bei jeder Änderung die Herkunft. Nur die eigene Adresse wird
# dafür umgeschrieben; Anfragen fremder Seiten behalten ihre Herkunft und werden von Portman abgelehnt.
EIGENE="${IP//./[.]}|$NAME|$NAME[.]local|$NAME[.]fritz[.]box"
cat > "$ARBEIT/Caddyfile" <<CADDY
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
# Zugang aus dem Internet: nur für den Tunnel im selben Container erreichbar. Ohne Anmeldung bei Cloudflare fehlt deren
# Kennzeichen; dann wird abgewiesen, noch vor dem Kennwort. Das fängt eine vergessene Zugriffsregel ab.
if [ -n "$OEFFENTLICH" ]; then
  FREI="${OEFFENTLICH//./[.]}"
  cat >> "$ARBEIT/Caddyfile" <<CADDY
http://$OEFFENTLICH:$TUNNELPORT {
	bind 127.0.0.1
	encode gzip
	@ohne_cloudflare header !Cf-Access-Jwt-Assertion
	route {
		respond @ohne_cloudflare "Zugriff nur nach Anmeldung bei Cloudflare." 403
		basicauth {
			portman $HASH
		}
		reverse_proxy 127.0.0.1:8765 {
			header_up Host 127.0.0.1:8765
			header_up Origin "^https://$FREI\$" "http://127.0.0.1:8765"
			header_up Referer "^https://$FREI/" "http://127.0.0.1:8765/"
			header_up -Authorization
			header_up -Cf-Access-Jwt-Assertion
		}
	}
}
CADDY
fi
# Zugang über Tailscale: nur für „tailscale serve“ im selben Container erreichbar. Tailscale nennt das angemeldete Konto und
# entfernt mitgeschickte Angaben dieses Namens. Andere Konten, geteilte Geräte und ein öffentlicher Zugang (Funnel) scheitern hier.
if [ -n "$TAILNAME" ]; then
  FREI="${TAILNAME//./[.]}"
  cat >> "$ARBEIT/Caddyfile" <<CADDY
http://:$TAILPORT {
	bind 127.0.0.1
	encode gzip
	@fremdes_konto not header Tailscale-User-Login "$TAILKONTO"
	route {
		respond @fremdes_konto "Zugriff nur mit dem eigenen Tailscale-Konto." 403
		basicauth {
			portman $HASH
		}
		reverse_proxy 127.0.0.1:8765 {
			header_up Host 127.0.0.1:8765
			header_up Origin "^https://$FREI\$" "http://127.0.0.1:8765"
			header_up Referer "^https://$FREI/" "http://127.0.0.1:8765/"
			header_up -Authorization
			header_up -Tailscale-User-Login
			header_up -Tailscale-User-Name
			header_up -Tailscale-User-Profile-Pic
		}
	}
}
CADDY
fi
# Erst prüfen, dann einsetzen: Bei einem Fehler gelten die bisherigen Einstellungen weiter.
caddy validate --config "$ARBEIT/Caddyfile" --adapter caddyfile >/dev/null 2>&1 || { echo "FEHLER: Caddy-Einstellungen ungültig. Es wurde nichts geändert." >&2; exit 1; }
{
  printf 'Adresse: https://%s/neu/\n' "$IP"
  [ -z "$OEFFENTLICH" ] || printf 'Internet: https://%s/neu/\n' "$OEFFENTLICH"
  [ -z "$TAILNAME" ] || printf 'Tailscale: https://%s/neu/\n' "$TAILNAME"
  printf 'Benutzer: portman\nKennwort: %s\n' "$KENNWORT"
} > "$ZUGANG"
if [ -n "$OEFFENTLICH" ]; then printf '%s\n' "$OEFFENTLICH" > "$MERKER"; else rm -f "$MERKER"; fi
if [ -n "$TAILNAME" ]; then printf '%s %s\n' "$TAILNAME" "$TAILKONTO" > "$TAILMERKER"; else rm -f "$TAILMERKER"; fi
cat "$ARBEIT/Caddyfile" > "$CADDYFILE"
chown root:caddy "$CADDYFILE"
chmod 640 "$CADDYFILE"
systemctl enable -q caddy
systemctl restart caddy

# Selbsttest über die echte Adresse
printf 'user = "portman:%s"\ninsecure\nsilent\n' "$KENNWORT" > "$ARBEIT/curl"
antwort() { curl -o /dev/null -w '%{http_code}' "$@" || true; }
for _ in $(seq 1 30); do
  [ "$(antwort -ks "https://$IP/health")" = 401 ] && break
  sleep 1
done
pruefe() { if [ "$2" = "$3" ]; then echo "  ok: $1"; else echo "  FEHLER: $1 (Antwort $3 statt $2)" >&2; FEHLER=1; fi; }
# pruefe_formulare <Basisadresse> <Herkunft> [weitere Angaben für curl]
pruefe_formulare() {
  local basis=$1 herkunft=$2 token; shift 2
  rm -f "$ARBEIT/cookies"
  pruefe "mit Kennwort erreichbar" 200 "$(antwort -K "$ARBEIT/curl" "$@" -c "$ARBEIT/cookies" "$basis/accounts")"
  token=$(curl -K "$ARBEIT/curl" "$@" -b "$ARBEIT/cookies" -c "$ARBEIT/cookies" "$basis/accounts" | grep -o 'name="_csrf_token" value="[^"]*"' | head -1 | sed 's/.*value="//; s/"$//' || true)
  senden() { antwort -K "$ARBEIT/curl" "${@:2}" -b "$ARBEIT/cookies" -H "Origin: $1" --data-urlencode "_csrf_token=$token" -d iban= "$basis/bank-codes/lookup"; }
  pruefe "Formulare von der eigenen Adresse erlaubt" 200 "$(senden "$herkunft" "$@")"
  pruefe "Formulare fremder Seiten abgelehnt" 403 "$(senden "https://fremd.example" "$@")"
}
FEHLER=0
echo "Heimnetz:"
pruefe "ohne Kennwort gesperrt" 401 "$(antwort -ks "https://$IP/neu/")"
pruefe_formulare "https://$IP" "https://$IP"
if [ -n "$OEFFENTLICH" ]; then
  # Der Weg, den der Tunnel im Container nimmt. Die Anmeldung bei Cloudflare selbst lässt sich hier nicht prüfen.
  echo "Internet (Weg vom Tunnel zu Portman):"
  INTERN="http://$OEFFENTLICH:$TUNNELPORT"
  TUNNEL=(--resolve "$OEFFENTLICH:$TUNNELPORT:127.0.0.1")
  CLOUDFLARE=(-H "Cf-Access-Jwt-Assertion: selbsttest")
  pruefe "ohne Anmeldung bei Cloudflare gesperrt" 403 "$(antwort -K "$ARBEIT/curl" "${TUNNEL[@]}" "$INTERN/neu/")"
  pruefe "ohne Kennwort gesperrt" 401 "$(antwort -s "${TUNNEL[@]}" "${CLOUDFLARE[@]}" "$INTERN/neu/")"
  pruefe_formulare "$INTERN" "https://$OEFFENTLICH" "${TUNNEL[@]}" "${CLOUDFLARE[@]}"
  pruefe "aus dem Heimnetz nicht direkt erreichbar" 000 "$(antwort -s --connect-timeout 3 --resolve "$OEFFENTLICH:$TUNNELPORT:$IP" "$INTERN/neu/")"
fi
if [ -n "$TAILNAME" ]; then
  echo "Tailscale (Weg von Tailscale zu Portman):"
  INTERN="http://127.0.0.1:$TAILPORT"
  pruefe "ohne Tailscale-Konto gesperrt" 403 "$(antwort -K "$ARBEIT/curl" "$INTERN/neu/")"
  pruefe "fremdes Tailscale-Konto gesperrt" 403 "$(antwort -K "$ARBEIT/curl" -H "Tailscale-User-Login: fremd@example.invalid" "$INTERN/neu/")"
  pruefe "ohne Kennwort gesperrt" 401 "$(antwort -s -H "Tailscale-User-Login: $TAILKONTO" "$INTERN/neu/")"
  pruefe_formulare "$INTERN" "https://$TAILNAME" -H "Tailscale-User-Login: $TAILKONTO"
  pruefe "aus dem Heimnetz nicht direkt erreichbar" 000 "$(antwort -s --connect-timeout 3 "http://$IP:$TAILPORT/neu/")"
fi
[ "$FEHLER" = 0 ] || exit 1
echo "Portman ist im Heimnetz erreichbar: https://$IP/neu/"
if [ -n "$OEFFENTLICH" ]; then
  echo "Bereit für den Cloudflare-Tunnel: $OEFFENTLICH auf http://127.0.0.1:$TUNNELPORT"
  [ "${#KENNWORT}" -ge 12 ] || echo "HINWEIS: Das Kennwort ist kurz. Für den Zugriff aus dem Internet besser: portman-adresse --neues-kennwort"
fi
echo "Benutzer und Kennwort stehen in $ZUGANG (nur für root lesbar)."
