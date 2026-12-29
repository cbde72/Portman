# Portman unterwegs über Tailscale öffnen

Stand: 29. Dezember 2026. Auf dem Portman-Server eingerichtet; der Aufruf von einem Android-Handy klappt. Auf dem iPhone noch nicht erprobt.

## So funktioniert es

- Tailscale verbindet nur deine eigenen Geräte. Am Router wird **kein Port** geöffnet, eine eigene Domain ist nicht nötig.
- Portman bekommt eine Adresse wie `https://start.<dein-netz>.ts.net/neu/` mit anerkanntem Zertifikat. Die Warnung in Safari entfällt darüber.
- Zugelassen ist nur das Tailscale-Konto, mit dem der Server angemeldet ist. Danach fragt Portman wie bisher nach Benutzer und Kennwort.
- Der Zugang im Heimnetz bleibt unverändert.

Anders als beim [Cloudflare-Tunnel](Internetzugriff.md) kann der Anbieter die Seiten nicht mitlesen. Dafür braucht jedes Gerät die Tailscale-App.

## 1. Server einrichten

Vorher bei `tailscale.com` ein Konto anlegen und dafür die Zwei-Faktor-Anmeldung einschalten. Dann im Container (Konsole):

```
portman-aktualisieren
bash /opt/portman/repo/portman-v10/scripts/lxc/tailscale.sh
```

1. Das Skript installiert Tailscale aus der Paketquelle des Herstellers und zeigt eine Adresse. Diese am PC öffnen und anmelden.
2. Fragt Tailscale nach HTTPS-Zertifikaten, die zweite Adresse öffnen und zustimmen. Der Name des Servers und deines Netzes steht danach in öffentlichen Zertifikatslisten. Er lautet deshalb `start` und nicht „Portman“. Eine angebotene Freigabe **Funnel** ausgeschaltet lassen. Läuft das Skript nach der Zustimmung nicht weiter, mit Strg+C abbrechen und `portman-tailscale` starten; die Anmeldung bleibt erhalten. Einen anderen Namen hängt man an den Befehl an, zum Beispiel `… tailscale.sh haus`.
3. Alle Prüfungen müssen „ok“ melden. Am Ende steht die Adresse für das Handy.
4. In der [Tailscale-Verwaltung](https://login.tailscale.com/admin/machines) beim Gerät `start` im Menü **Disable key expiry** wählen. Sonst muss der Server nach 180 Tagen neu angemeldet werden.

## 2. Handy einrichten

### Android

1. App „Tailscale“ aus dem Play Store installieren, mit **demselben Konto** anmelden und die Verbindung einschalten.
2. Damit sie auch nach einem Neustart von selbst besteht: in den Android-Einstellungen die Seite **VPN** suchen, beim Eintrag Tailscale das Zahnrad öffnen und **Durchgehend aktives VPN** einschalten. **Verbindungen ohne VPN blockieren** ausgeschaltet lassen. Die Bezeichnungen unterscheiden sich je nach Hersteller.
3. Die Adresse vom Server öffnen und im Browsermenü zum Startbildschirm hinzufügen.

### iPhone

1. App „Tailscale“ aus dem App Store installieren und mit **demselben Konto** anmelden.
2. In der App auf das Profilbild tippen, **VPN On Demand** öffnen und einschalten.
3. Für WLAN und Mobilfunk **Do Nothing** wählen und die Regel für Namen einschalten, die auf `ts.net` enden (MagicDNS). Dann verbindet sich das iPhone von selbst, sobald du Portman öffnest. Mit **Always** bleibt es dauerhaft verbunden.
4. Die Adresse vom Server öffnen und über „Zum Home-Bildschirm“ ablegen.

Auf dem iPhone kann nur eine VPN-App diese Automatik nutzen. Die Menünamen stammen aus der Dokumentation von Tailscale und können sich ändern.

## 3. Prüfen

1. WLAN am Handy ausschalten und die Adresse öffnen: Portman fragt nach dem Kennwort und erscheint.
2. Eine Einstellung speichern, zum Beispiel die Kontenauswahl im Dashboard.
3. Automatik ausschalten, Tailscale trennen und neu laden: Die Seite darf nicht mehr erreichbar sein.

## Betrieb

| Aufgabe | Befehl im Container |
|---|---|
| Zustand und Adresse zeigen | `portman-tailscale --status` |
| Zugang sperren und Tailscale anhalten | `portman-tailscale --aus` |
| Wieder einrichten | `portman-tailscale` |
| Tailscale aktualisieren | `apt-get update && apt-get install --only-upgrade tailscale` |
| Protokoll | `journalctl -u tailscaled -n 50` |

- **Handy verloren:** Gerät in der Tailscale-Verwaltung entfernen und das Kennwort mit `portman-adresse --neues-kennwort` ändern.
- „Zugriff nur mit dem eigenen Tailscale-Konto.“ bedeutet: Das Gerät ist mit einem anderen Konto angemeldet.
- „Zum Server“ am PC weiter mit der Adresse im Heimnetz benutzen.
- **`tailscale funnel` nicht benutzen:** Das macht eine Adresse öffentlich. Portman weist solche Aufrufe zusätzlich ab.
- Ohne Netzwerkgerät `/dev/net/tun` arbeitet Tailscale im Container im eigenen Prozess; am Proxmox-Host ist nichts zu ändern. Bricht die Verbindung oft ab, das Gerät auf dem Proxmox-Host durchreichen, in `/etc/default/tailscaled` die Zeile auf `FLAGS=""` setzen und den Container neu starten:

```
pct set <Nr> --dev0 /dev/net/tun
```

## Quellen

- [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)
- [Paketquelle](https://pkgs.tailscale.com/stable/)
- [Betrieb ohne Netzwerkgerät](https://tailscale.com/docs/concepts/userspace-networking)
- [Tailscale im LXC-Container](https://tailscale.com/kb/1130/lxc-unprivileged)
- [Ablauf der Anmeldung](https://tailscale.com/docs/features/access-control/key-expiry)
- [VPN On Demand auf dem iPhone](https://tailscale.com/docs/features/client/ios-vpn-on-demand)
