#!/usr/bin/env bash
# Im Container als root: portman-aufraeumen [--ja]
# Zeigt alte Kopien von Profil und Datenbank mit Größe und löscht sie nach Rückfrage. Das laufende Profil, der letzte
# frühere Stand und die letzte Datenbanksicherung bleiben immer. Ohne Konsole wird nur angezeigt, außer mit --ja.
set -euo pipefail
export LC_ALL=C.UTF-8
BASIS=/var/lib/portman
JA=""
case "${1:-}" in
  "") ;;
  --ja) JA=ja ;;
  *) echo "Aufruf: portman-aufraeumen [--ja]" >&2; exit 2 ;;
esac
# Ein laufender oder nicht bestätigter Abgleich kann eine ältere Kopie noch brauchen; ebenso ein Portman, das nicht antwortet.
if grep -qE '"phase": *"(bereit|wechsel|eingesetzt)"' "$BASIS/abgleich/stand.json" 2>/dev/null; then
  echo "ABGEBROCHEN: Ein Abgleich vom PC ist noch nicht abgeschlossen. Es wurde nichts gelöscht." >&2; exit 3
fi
if ! curl -fs -m 20 -o /dev/null http://127.0.0.1:8765/health; then
  echo "ABGEBROCHEN: Portman antwortet nicht; die alten Kopien werden vielleicht noch gebraucht. Es wurde nichts gelöscht." >&2; exit 3
fi
suche() { find "$BASIS" -maxdepth 1 -type "$1" -name "$2" "${@:3}"; }   # nur echte Ordner bzw. Dateien, keine Verweise
# Nach der Zeit am Namensende ordnen, nicht nach dem Commit davor. Anders benannte Ordner und Dateien fasst das Skript nie an.
nach_zeit() { sed -nE 's/^(.*-([0-9]{8}-[0-9]{6})(\.sqlite)?)$/\2 \1/p' | sort | cut -d' ' -f2-; }
mapfile -t STAENDE < <(suche d 'profil-bis-*' | nach_zeit)
mapfile -t SICHERUNGEN < <(suche f 'v10-vor-*.sqlite' | nach_zeit)
mapfile -t REST < <({ suche d 'profil-fehlerhaft-*'; suche d 'v10-fehlversuch-*'; } | nach_zeit; suche d 'neu-??????' -mmin +1440)
BLEIBT=("$BASIS/profil" "${STAENDE[@]: -1}" "${SICHERUNGEN[@]: -1}")
WEG=("${STAENDE[@]:0:${#STAENDE[@]}>0?${#STAENDE[@]}-1:0}" "${SICHERUNGEN[@]:0:${#SICHERUNGEN[@]}>0?${#SICHERUNGEN[@]}-1:0}" "${REST[@]}")
# Belege liegen als Verweise in mehreren Kopien. In einem Aufruf zählt du sie nur beim ersten Vorkommen, hier beim Behaltenen.
echo "Bleibt:"
du -sm -- "${BLEIBT[@]}" | awk '{printf "  %6d MB  %s\n", $1, $2}'
if [ "${#WEG[@]}" = 0 ]; then echo "Es gibt nichts aufzuräumen."; df -h "$BASIS"; exit 0; fi
echo "Kann weg:"
du -sm -- "${BLEIBT[@]}" "${WEG[@]}" | tail -n "${#WEG[@]}" | awk '{summe += $1; printf "  %6d MB  %s\n", $1, $2} END {printf "  zusammen rund %d MB\n", summe}'
if [ -z "$JA" ]; then
  if [ ! -t 0 ]; then echo "Nur angezeigt. Zum Löschen: portman-aufraeumen --ja"; exit 0; fi
  read -r -p "Diese Kopien endgültig löschen? (ja/nein) " ANTWORT || ANTWORT=nein
  if [ "$ANTWORT" != ja ]; then echo "Es wurde nichts gelöscht."; exit 0; fi
fi
rm -rf --one-file-system -- "${WEG[@]}"
echo "Aufgeräumt."
df -h "$BASIS"
