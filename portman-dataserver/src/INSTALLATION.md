# Installation des Portman-Datenservers

Diese Anleitung richtet den Server auf der Linux-VM ein. Er läuft als Docker-Container, speichert Daten persistent in `src/data/` und startet konfigurierte Hintergrundabrufe automatisch.

## 1. Voraussetzungen

- Debian 12/13 oder Debian-basierte Linux-VM mit `apt`
- Architektur prüfen: `dpkg --print-architecture` (für diese Anleitung `amd64`)
- Netzwerkzugriff für Docker-Images und Datenabrufe
- Zugriff per SSH/WinSCP

Auf der VM zuerst die Distribution prüfen:

```bash
cat /etc/os-release
uname -m
```

## 2. Docker und Compose installieren

Als `root` können die Befehle ohne `sudo` ausgeführt werden. Für ein Benutzerkonto kann `sudo` mit `apt install sudo` installiert und der Benutzer der Gruppe `sudo` hinzugefügt werden.

```bash
apt update
apt install ca-certificates curl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: ${VERSION_CODENAME}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
apt update
apt install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker
docker run --rm hello-world
docker compose version
```

Docker dokumentiert die Installation über sein offizielles Debian-Repository und das Compose-Plugin in der [Docker Debian-Anleitung](https://docs.docker.com/engine/install/debian/) und der [Compose-Anleitung](https://docs.docker.com/compose/install/linux/). Bei Debian-Derivaten den passenden Debian-Codenamen der Basis verwenden.

## 3. Dateien auf die VM kopieren

1. Zielordner anlegen: `mkdir -p /opt/portman-dataserver`
2. Mit WinSCP das Archiv `portman-dataserver-vm.tar.gz` nach `/opt/portman-dataserver/` kopieren.
3. Archiv entpacken und ins Projekt wechseln:

   ```bash
   cd /opt/portman-dataserver
   tar -xzf portman-dataserver-vm.tar.gz
   cd /opt/portman-dataserver/src
   ```

Das Installationsarchiv enthält Programmdateien, Weboberfläche und den mitgelieferten lokalen Datenbestand, aber keine API-Schlüssel. Bei einem späteren Codeupdate `.env` und `data/` auf der VM erhalten und nur Programmdateien aktualisieren.

## 4. API-Schlüssel konfigurieren

```bash
cp .env.example .env
nano .env
chmod 600 .env
```

Variablen in `.env`:

```dotenv
ALPHA_VANTAGE_API_KEY=
EODHD_API_KEY=
LEEWAY_API_KEY=
SIFTING_API_KEY=
FINNHUB_API_KEY=
NASDAQ_DATA_LINK_API_KEY=
DIVVYDIARY_ICAL_URL=
GOTIFY_URL=http://<server-ip>:8085
GOTIFY_APP_TOKEN=
TIINGO_API_KEY=
TWELVE_DATA_API_KEY=
FMP_API_KEY=
MARKETSTACK_API_KEY=
SEC_USER_AGENT=Portman-Datenserver admin@example.com
```

Trage nur die tatsächlich verwendeten Schlüssel ein. `DIVVYDIARY_ICAL_URL` ist optional; alternativ einen iCalendar-Export als `data/divvydiary_calendar.ics` ablegen. Nasdaq Data Link benötigt außerdem Dataset-Zuordnungen in `data/nasdaq_dataset_map.json`. Die Schlüssel werden weder ins Image noch ins Installationsarchiv übernommen.

## Factsheets der ETFs

Der lokale Export liegt unter `../export/`. Im Projektverzeichnis ausführen:

```bash
python factsheet_fetch.py
```

Der Abruf legt verfügbare Factsheets in `data/factsheets/` und KIDs in `data/kids/` ab. Der jeweilige Status steht in `data/etf_factsheets.json` und `data/etf_kids.json`. Die API listet die Dokumente unter `GET /api/v1/factsheets` und `GET /api/v1/kids`; PDFs sind unter `/api/v1/factsheets/{ISIN}.pdf` beziehungsweise `/api/v1/kids/{ISIN}.pdf` verfügbar. Verfügbarkeit und Aktualität hängen vom Fondsanbieter ab; nicht gefundene Dokumente werden als nicht verfügbar vermerkt.

## 5. Start und Zugriff

Der Container läuft ohne Root-Rechte (UID 10001). Docker braucht Schreibzugriff auf das persistente Datenverzeichnis:

```bash
mkdir -p data logs
chown -R 10001:10001 data logs
docker compose -f compose.yaml up -d --build
docker compose -f compose.yaml ps
docker compose -f compose.yaml logs -f --tail=100
```

Statusmeldungen stehen zusätzlich persistent in `logs/portman-dataserver.log` (Rotation: fünf Sicherungen zu je 5 MB). Mit `GOTIFY_APP_TOKEN` werden Serverstart, erfolgreiche/fehlgeschlagene Fetcher-Zyklen und fehlende Zugangsdaten an Gotify gesendet. Ohne Token läuft der Server weiter und protokolliert den deaktivierten Push.

Die Kursansicht ist unter `http://<server-ip>:8765/` erreichbar. Die kompakte Kursübersicht mit Kacheln und Abrufkontrolle liegt unter `http://<server-ip>:8765/kurse`. Sie zeigt gespeicherte Yahoo-Notierungen und wird während eines Abrufs automatisch aktualisiert. Online-Dokumentation: `/howto` und `/api/v1/docs`. Die API ist unter `/api/v1/` erreichbar; Details und Beispiele stehen in [API.md](API.md).

### Stündliche Yahoo-Kurse

Beim Start mit `--auto-fetch` beginnt ein eigener Hintergrundlauf für die aktuellen Yahoo-Notierungen. Er fragt die Wertpapiere nacheinander ab und wartet 0,35 Sekunden zwischen den Symbolen. Nach dem Start wiederholt er den Lauf jeweils eine Stunde nach dessen Ende. Das hält die Anfragefolge kontrolliert; Yahoo kann Kurse verzögert bereitstellen.

Jede erfolgreiche Notierung wird an `data/yahoo_hourly_quote_history.json` angehängt. Gespeichert werden ISIN, Symbol, Preis, Währung, Kursdatum, genauer UTC-Zeitpunkt und Quelle. Ein bereits gespeicherter Zeitstempel wird nicht doppelt angelegt. Die bisherige letzte Notierung bleibt außerdem in `data/yahoo_live_quotes.json`, die von bestehenden Kursabfragen verwendet wird. Historieneinträge werden nicht automatisch gelöscht.

Fehler je Wertpapier bleiben in derselben Historiedatei unter `status` stehen und werden beim nächsten stündlichen Lauf erneut versucht. Ein Abruf ohne Symbol wird ebenfalls als Fehlerstatus geführt. Der laufende Abruf nutzt denselben Lock wie der manuelle Abruf, daher können beide nicht gleichzeitig Yahoo-Symbole abfragen. Die Seite `/kurse` zeigt den Fortschritt, die Erfolgs- und Fehlerzahlen, den letzten Abrufzeitpunkt und den geplanten nächsten Lauf. Mit **Kurse jetzt abrufen** lässt sich derselbe Abruf manuell starten.

Der Abruf ergänzt die historische Reihe mit den von Yahoo gelieferten tatsächlichen Notierungszeitpunkten; er erzeugt keine künstlichen Stundenkerzen, wenn der Markt geschlossen ist oder Yahoo keinen neuen Kurs liefert. Prozentänderungen auf den Kacheln vergleichen den letzten Kurs mit dem vorherigen gespeicherten Abruf.

Der Docker-Port wird auf den Netzwerkschnittstellen der VM veröffentlicht. Beschränke ihn auf das Heimnetz. Docker weist darauf hin, dass veröffentlichte Ports Firewallregeln von `ufw`/`firewalld` umgehen können; prüfe daher auch die Proxmox- und VM-Firewallregeln. Den Port nicht ins öffentliche Internet weiterleiten.

## 6. API-Beispiele

```bash
curl "http://<server-ip>:8765/api/v1/providers"
curl "http://<server-ip>:8765/api/v1/securities?provider=sifting"
curl "http://<server-ip>:8765/api/v1/prices?isin=US0378331005&provider=sifting&from=2025-01-01"
curl "http://<server-ip>:8765/api/v1/data?provider=eodhd&isin=US0378331005&dataset=all"
curl "http://<server-ip>:8765/api/v1/data?provider=all"
```

`provider=all` kann eine umfangreiche Antwort zurückgeben. Für normale Integrationen einzelne Anbieter, ISINs und Datensätze mit `limit`/`offset` auswählen. Die API gibt den lokal gespeicherten Stand zurück und startet keine externen Provideraufrufe.

## 7. Betrieb und Updates

```bash
docker compose -f compose.yaml logs -f
docker compose -f compose.yaml restart
docker compose -f compose.yaml down
docker compose -f compose.yaml up -d --build
```

`down` beendet den Container; die Kursdaten bleiben in `data/`. Docker Compose startet den Container nach VM-Neustarts dank `restart: unless-stopped` erneut.

## Lokaler Start unter Windows

Mit Docker Desktop in `src/` eine `.env` aus `.env.example` anlegen und dort starten:

```powershell
docker compose up -d --build
```

Danach ist der Server unter `http://127.0.0.1:8765/` und die API unter `http://127.0.0.1:8765/api/v1/` erreichbar.
