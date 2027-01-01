# Portman auf Proxmox betreiben

Stand: 24. Dezember 2026. Die Skripte liegen in `scripts/lxc/`. Die Installation (`installieren.sh`) lief am 24. Dezember 2026 in einem von Hand angelegten LXC mit Debian 13; Anlage-Skript und Abgleich sind noch nicht auf einem echten Proxmox erprobt.

## Was entsteht

- Ein Debian-Container (LXC) mit 2 Kernen, höchstens 2 GB RAM und 20 GB Festplatte.
- Portman läuft darin als Dienst und startet mit Proxmox. Er lauscht nur innerhalb des Containers.
- Davor steht ein Webserver (Caddy) mit HTTPS und Kennwort. Erreichbar ist Portman damit **im Heimnetz**, auch vom Handy im WLAN. Aus dem Internet nicht, solange der Router keine Portfreigabe hat. Bitte keine einrichten; für unterwegs gibt es den Weg über einen [Cloudflare-Tunnel](Internetzugriff.md).

## Einrichten

`<Proxmox-IP>` und `<Nr>` durch die eigenen Werte ersetzen.

1. **PC:** Portman im Tray beenden. Ab jetzt nichts mehr auf dem PC buchen, sonst fehlt es im Container.
2. **PC, PowerShell im Ordner `portman-v10`:** Datenpaket erstellen. Das Profil wird dabei nur gelesen.

```
.\.venv\Scripts\python.exe scripts\lxc\paket.py packen --profil data\v10.1 --ziel data\umzug
```

3. **PC:** Paket nach Proxmox kopieren. Es enthält alle Finanzdaten, also nur auf den eigenen Server.

```
scp -r data\umzug root@<Proxmox-IP>:/root/portman-umzug
```

4. **Proxmox, Knoten → Shell:** Container anlegen und einrichten (etwa 10 bis 20 Minuten). Vorhandene VMs und Container ändert das Skript nicht.

```
bash /root/portman-umzug/container-erstellen.sh
```

5. **Proxmox:** Adresse, Benutzer und Kennwort anzeigen. Das Kennwort nicht weitergeben.

```
pct exec <Nr> -- cat /root/portman-zugang.txt
```

6. **PC oder Handy:** Die Adresse öffnen. Der Browser warnt einmal, weil das Zertifikat selbst erstellt ist; die Ausnahme bestätigen. Danach anmelden.
7. **Router:** Dem Gerät `portman` immer dieselbe IP-Adresse zuweisen.
8. Wenn alles stimmt: das Paket in `/root/portman-umzug` auf Proxmox und in `data\umzug` auf dem PC löschen.

**Nur an einer Stelle buchen:** PC und Container haben danach getrennte Datenbanken. Entweder Portman auf dem PC nicht mehr benutzen, oder weiter auf dem PC buchen und den Container abgleichen (siehe unten).

Eigene Werte beim Anlegen, zum Beispiel eine feste Adresse:

```
IP=192.0.2.50/24 GATEWAY=192.0.2.1 bash /root/portman-umzug/container-erstellen.sh
```

Möglich sind auch `STORAGE`, `VORLAGEN`, `BRIDGE`, `KERNE`, `RAM`, `SWAP`, `PLATTE` und `NAME`.

## Mit dem PC abgleichen

**Nur für die Ersteinrichtung oder solange ausschließlich am PC gebucht wird.** Sobald auf dem Server gebucht oder importiert wird, dort weiterarbeiten und nichts mehr übertragen.

Wer weiter auf dem PC bucht und den Container nur zum Ansehen nutzt, überträgt den aktuellen Stand in Portman selbst (V10-404):

1. Einmalig im Container `portman-aktualisieren` ausführen, damit der Server den Abgleich kennt. Danach das Tray-Programm auf dem PC neu starten.
2. Auf dem PC links „Zum Server“ öffnen, Adresse und Portman-Kennwort des Servers eingeben und „Stände vergleichen“ wählen. Dabei wird noch nichts übertragen.
3. Die Gegenüberstellung prüfen (Buchungen, Konten und Einstellungen, die nur auf einer Seite stehen oder verschieden sind, lassen sich aufklappen) und „Jetzt zum Server übertragen“ wählen. Der Server prüft die Daten, startet neu und meldet sich mit dem neuen Stand.

- **Nur vom PC zum Server**, zusammengeführt wird nichts. Buchungen, Importe und andere Änderungen, die es nur auf dem Server gibt, sperren die Übertragung. Wurden auf dem Server nur Einstellungen geändert, ist nur dieser Teil gesperrt. Abgerufene Kurse zählen nicht.
- **Nur Geändertes:** Unveränderte Belege werden übersprungen, von den Datenbanken gehen nur geänderte Blöcke über die Leitung.
- Auf dem Server bleiben die zwei letzten Stände als `/var/lib/portman/profil-bis-…` liegen. Startet Portman mit den neuen Daten nicht, nimmt der nächste Start die bisherigen zurück.
- **Auswahl:** Buchungen, Konten und Kurse gehen immer mit. Belege, Einstellungen, Kurscache mit Logos und vorberechnete Auswertungen lassen sich abwählen; davon behält der Server seine eigene Fassung. Ohne Belege fehlen dort die PDFs neuer Buchungen.
- Belegordner-Einstellung und Sicherungen des Servers bleiben immer, wie sie sind.
- Adresse, Zertifikat und Auswahl bleiben gespeichert (`server-abgleich.json`, geht nie zum Server). Das Kennwort merkt sich Portman nur auf Wunsch, im geschützten Windows-Speicher und nur für diese Adresse. Mit hinterlegtem Zertifikat (`cat /var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt`) prüft Portman außerdem, ob wirklich der eigene Server antwortet.

### Ersatzweg über Proxmox

Falls der Weg in Portman nicht geht (PowerShell im Ordner `portman-v10`). Auch dieser Weg bricht ab, wenn es im Container eigene Änderungen gibt; `-Ueberschreiben` würde sie löschen.

```
.\scripts\lxc\abgleichen.ps1 -Proxmox <Proxmox-IP> -Container <Nr>
```

- **Nur vom PC zum Container.** Der Container bekommt eine vollständige Kopie; zusammengeführt wird nichts.
- Wurde im Container seit dem letzten Abgleich gebucht oder ein Beleg übernommen, bricht das Skript ab. Mit `-Ueberschreiben` gehen diese Änderungen im Container verloren.
- Reine Einstellungen (z. B. die Kontenauswahl im Dashboard) erkennt diese Prüfung nicht; es gilt danach der Stand des PCs.
- Startet Portman mit den neuen Daten nicht, werden die bisherigen wieder aktiviert. Die zwei letzten Stände bleiben im Container liegen.
- Für diese Arbeitsweise im Container keinen Belegordner einbinden, sonst entstehen dort eigene Änderungen.

## Belegordner

Portman liest PDFs, die direkt in `/var/lib/portman/belege` liegen, und verändert sie nicht. Das Paket trägt diesen Ordner automatisch ein. Der bisherige Windows-Ordner ist für den Container nicht erreichbar.

- **Einzelne Belege:** im Browser auf der Importseite hineinziehen.
- **Laufend über eine Freigabe (z. B. OMV):** auf dem Proxmox-Host schreibgeschützt einbinden. In `/root/.smb-portman` stehen zwei Zeilen, `username=…` und `password=…`.

```
mkdir -p /mnt/portman-belege
nano /root/.smb-portman
chmod 600 /root/.smb-portman
echo '//<OMV-IP>/<Freigabe> /mnt/portman-belege cifs credentials=/root/.smb-portman,ro,file_mode=0444,dir_mode=0555,_netdev,nofail 0 0' >> /etc/fstab
systemctl daemon-reload
mount /mnt/portman-belege
pct set <Nr> -mp0 /mnt/portman-belege,mp=/var/lib/portman/belege,ro=1
pct reboot <Nr>
```

Läuft OMV als VM auf demselben Proxmox, ist die Freigabe beim Hochfahren noch nicht da. Dann nach einem Neustart von Proxmox einmal `mount /mnt/portman-belege` und `pct reboot <Nr>` ausführen.

## Stattdessen eine VM

Eine VM belegt den RAM eher dauerhaft und braucht eine eigene Debian-Installation. Werte: Debian 13, 2 Kerne vom Typ `host`, 2048 MB RAM, 20 GB, VirtIO-Netzwerk an `vmbr0`. Danach das Paket in die VM kopieren und dort als root ausführen:

```
bash /root/portman-umzug/installieren.sh
```

Eine Freigabe bindet man in der VM direkt nach `/var/lib/portman/belege` ein.

## Betrieb

| Aufgabe | Befehl auf dem Proxmox-Host |
|---|---|
| Neue Portman-Version holen (sichert vorher die Datenbank; kehrt bei einem Fehler zum alten Stand zurück) | `pct exec <Nr> -- portman-aktualisieren` |
| Einmalig nach V10-410: neues Aktualisierungsskript übernehmen (im Container, nach `portman-aktualisieren`) | `install -m 755 /opt/portman/repo/portman-v10/scripts/lxc/aktualisieren.sh /usr/local/sbin/portman-aktualisieren` |
| Alte Kopien von Profil und Datenbank anzeigen und nach Rückfrage löschen | `pct exec <Nr> -- portman-aufraeumen` |
| Nach geänderter IP-Adresse | `pct exec <Nr> -- portman-adresse` |
| Neues Kennwort | `pct exec <Nr> -- portman-adresse --neues-kennwort` |
| Adresse für den [Zugriff aus dem Internet](Internetzugriff.md) erlauben, mit `aus` wieder sperren | `pct exec <Nr> -- portman-adresse --oeffentlich start.example.com` |
| Zugriff unterwegs über [Tailscale](Tailscale.md) einrichten, mit `--aus` wieder sperren | `pct exec <Nr> -- portman-tailscale` |
| Protokoll ansehen | `pct exec <Nr> -- journalctl -u portman -n 50` |
| Installation nach einem Abbruch fortsetzen | `pct exec <Nr> -- bash /root/portman-setup/installieren.sh` |

`portman-aktualisieren` überbrückt kurze Netzaussetzer: Es versucht rund eine Minute lang erneut, GitHub zu erreichen. Klappt es nicht, bleibt alles unverändert und Portman läuft weiter. Bei jedem Lauf erneuert es auch die Befehle selbst, auch wenn Portman schon aktuell ist.

`portman-aufraeumen` löscht ältere Stände (`profil-bis-…`), nicht gestartete Übertragungen (`profil-fehlerhaft-…`), ältere Datenbanksicherungen (`v10-vor-…`) und Reste von Fehlversuchen in `/var/lib/portman`. Das laufende Profil, der letzte frühere Stand und die letzte Sicherung bleiben immer. Das Löschen ist endgültig. Antwortet Portman nicht oder ist ein Abgleich noch nicht abgeschlossen, löscht es nichts. Ohne Konsole zeigt es nur an, mit `--ja` löscht es ohne Rückfrage.

Neue Versionen kommen aus dem Zweig `main` auf GitHub. Nicht übernommene Änderungen vom PC sind dort nicht enthalten.

**Sicherung:** Den Container in Proxmox unter „Rechenzentrum → Backup“ aufnehmen. Alte Sicherungen vom PC sind nicht im Paket.

## Grenzen

- Bankzugänge lassen sich im Onlineabruf auch auf dem Server speichern (`/var/lib/portman/zugangsdaten`, Rechte 0600, nur für den Portman-Dienst). Die Datei ist nicht verschlüsselt und steckt damit auch in Proxmox-Sicherungen des Containers. Portman-Sicherung und Server-Abgleich enthalten sie nicht; die Zugänge des PCs werden nicht übertragen und sind einmal auf dem Server einzugeben. Gespeicherte PINs zeigt der Server nicht an. TANs werden nie gespeichert.
- Historische Ansichten rechnet der Container nach dem Umzug eventuell neu. Auf einem Celeron N4505 dauert das geschätzt mehrere Stunden im Hintergrund.
- Es gibt ein gemeinsames Kennwort und volle Schreibrechte für jeden, der es kennt.
