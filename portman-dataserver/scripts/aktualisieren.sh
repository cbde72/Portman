#!/usr/bin/env bash
# Auf dem Kursserver als root: holt den aktuellen Stand von main, baut den Container neu und prüft ihn.
# Schlägt ein Schritt fehl, kehrt das Skript zum vorherigen Programm zurück. Daten, Protokolle und .env bleiben unberührt.
# Einrichtung: VM_BETRIEB.md, „Aktualisieren mit einem Befehl“. Danach heißt der Befehl kursserver-aktualisieren.
set -euo pipefail
BASIS=/opt/portman-dataserver
REPO=$BASIS/repo
ZIEL=$BASIS/src                 # läuft mit data/, logs/ und .env
STAND=$BASIS/stand              # zuletzt erfolgreich gestarteter Programmstand
QUELLE=portman-dataserver/src
NAME=portman-dataserver
umask 022
cd /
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
compose() { (cd "$ZIEL" && docker compose -f compose.yaml "$@"); }
# Fragt im Container selbst nach; beim Start liest der Kursserver erst seine großen Kursdateien ein.
antwortet() {
  for _ in $(seq 1 90); do
    if docker exec "$NAME" python -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8765/api/v1/status", timeout=10).read()' >/dev/null 2>&1; then return 0; fi
    sleep 2
  done
  return 1
}
erneuere_befehl() { install -m 755 "$REPO/portman-dataserver/scripts/aktualisieren.sh" /usr/local/sbin/kursserver-aktualisieren || echo "Hinweis: Der Befehl selbst wurde nicht erneuert." >&2; }

if ! [ -f "$ZIEL/compose.yaml" ] || ! [ -f "$ZIEL/.env" ] || ! [ -d "$ZIEL/data" ]; then
  echo "ABGEBROCHEN: In $ZIEL liegt kein eingerichteter Kursserver (compose.yaml, .env und data/)." >&2; exit 1
fi
if ! versuche 7 git -C "$REPO" fetch -q origin main; then
  echo "ABGEBROCHEN: GitHub ist nicht erreichbar. Es wurde nichts geändert, der Kursserver läuft unverändert weiter." >&2; exit 1
fi
versuche 3 git -C "$REPO" reset -q --hard origin/main
NEU=$(git -C "$REPO" rev-parse "HEAD:$QUELLE")          # Kennung des Programmordners: Änderungen nur an V10 bauen nichts neu
KURZ=$(git -C "$REPO" rev-parse --short HEAD)
ALT=$(cat "$STAND" 2>/dev/null || true)
if [ "$ALT" = "$NEU" ]; then erneuere_befehl; echo "Der Kursserver ist aktuell ($KURZ)."; exit 0; fi

ARBEIT=$(mktemp -d)
VORHER=$BASIS/programm-vorher.tar.gz
DATEIEN_GEAENDERT=""
NEU_GESTARTET=""
zurueck() {
  trap - EXIT
  set +e
  echo "FEHLER: Aktualisierung auf $KURZ fehlgeschlagen." >&2
  if [ -n "$DATEIEN_GEAENDERT" ]; then
    while IFS= read -r -d '' datei; do rm -f -- "$ZIEL/$datei"; done < "$ARBEIT/hinzugekommen"
    tar -C "$ZIEL" -xzf "$VORHER" || echo "Hinweis: Das frühere Programm ließ sich nicht vollständig einsetzen. Es liegt in $VORHER." >&2
  fi
  if [ -n "$NEU_GESTARTET" ]; then compose build -q && compose up -d; fi
  if antwortet; then echo "Der Kursserver läuft wieder mit dem vorherigen Programm." >&2
  else echo "Der Kursserver antwortet nicht. Protokoll: docker logs --tail 50 $NAME" >&2; fi
  rm -rf "$ARBEIT"
  exit 1
}
trap zurueck EXIT
trap 'exit 1' INT TERM HUP

# Nur Dateien aus dem Repository; data/, logs/ und .env stehen dort nicht und werden zur Sicherheit zusätzlich ausgeschlossen.
erlaubt() { case $1 in data/*|logs/*|.env|/*|*..*) return 1 ;; esac; }
: > "$ARBEIT/neu"; : > "$ARBEIT/hinzugekommen"; : > "$ARBEIT/bisher"; : > "$ARBEIT/entfallen"
while IFS= read -r -d '' datei; do
  erlaubt "$datei" || continue
  printf '%s\0' "$datei" >> "$ARBEIT/neu"
  if [ -e "$ZIEL/$datei" ]; then printf '%s\0' "$datei" >> "$ARBEIT/bisher"; else printf '%s\0' "$datei" >> "$ARBEIT/hinzugekommen"; fi
done < <(git -C "$REPO/$QUELLE" ls-files -z)
[ -s "$ARBEIT/neu" ] || { echo "Im Repository fehlen die Programmdateien ($QUELLE)." >&2; exit 1; }
if [ -n "$ALT" ] && git -C "$REPO" cat-file -e "$ALT" 2>/dev/null; then
  while IFS= read -r -d '' datei; do
    if erlaubt "$datei" && [ -e "$ZIEL/$datei" ]; then printf '%s\0' "$datei" | tee -a "$ARBEIT/bisher" >> "$ARBEIT/entfallen"; fi
  done < <(git -C "$REPO" diff -z --name-only --no-renames --diff-filter=D "$ALT" "$NEU")
fi
tar -C "$ZIEL" -czf "$VORHER" --null -T "$ARBEIT/bisher"
ALTES_ABBILD=$(docker inspect -f '{{.Image}}' "$NAME" 2>/dev/null || true)

DATEIEN_GEAENDERT=ja
while IFS= read -r -d '' datei; do install -D -m 644 "$REPO/$QUELLE/$datei" "$ZIEL/$datei"; done < "$ARBEIT/neu"
while IFS= read -r -d '' datei; do rm -f -- "$ZIEL/$datei"; done < "$ARBEIT/entfallen"
echo "Container wird gebaut. Der bisherige läuft solange weiter."
versuche 3 compose build -q
NEU_GESTARTET=ja
compose up -d
echo "Warte auf den Kursserver (er liest zuerst seine Kursdateien ein) …"
antwortet
printf '%s\n' "$NEU" > "$STAND"
trap - EXIT INT TERM HUP
rm -rf "$ARBEIT"
erneuere_befehl
# Das ersetzte Abbild belegt sonst bei jedem Lauf weiteren Platz. Wird es noch gebraucht, lehnt Docker das Löschen ab.
if [ -n "$ALTES_ABBILD" ] && [ "$ALTES_ABBILD" != "$(docker inspect -f '{{.Image}}' "$NAME")" ]; then docker image rm "$ALTES_ABBILD" >/dev/null 2>&1 || true; fi
echo "Kursserver aktualisiert auf $KURZ. Das Programm von vorher liegt in $VORHER."
