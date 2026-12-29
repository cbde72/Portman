# Portman unterwegs ohne VPN öffnen

Stand: 27. Dezember 2026. Der Weg über einen **Cloudflare-Tunnel** ist in `portman-adresse` vorbereitet, aber noch nicht mit einem echten Tunnel erprobt. Die Menünamen stammen aus der Cloudflare-Dokumentation vom selben Tag und können sich ändern.

## So funktioniert es

- Der Portman-Server baut selbst eine Verbindung zu Cloudflare auf. Am Router wird **kein Port** geöffnet.
- Wer die Adresse öffnet, muss sich zuerst bei Cloudflare anmelden (Einmalcode per E-Mail, nur freigegebene Adressen). Erst danach fragt Portman nach Benutzer und Kennwort.
- Die Adresse hat ein öffentlich anerkanntes Zertifikat; die Warnung in Safari entfällt darüber.
- Der Zugang im Heimnetz bleibt unverändert.

**Das nimmt man in Kauf:** Cloudflare entschlüsselt die Verbindung und könnte die Finanzdaten technisch mitlesen. Wer das nicht möchte, nimmt [Tailscale](Tailscale.md); das braucht auch keine eigene Domain. Eine Adresse von DuckDNS reicht für den Tunnel nicht, weil man deren Nameserver nicht umstellen kann.

## 1. Domain kaufen

Am einfachsten direkt bei Cloudflare, weil dann nichts umgestellt werden muss:

1. Konto bei `dash.cloudflare.com` anlegen, E-Mail-Adresse bestätigen, **Zwei-Faktor-Anmeldung einschalten**.
2. **Register domains** öffnen und eine `.com`-Domain suchen. Preis laut Vergleichsseiten im November 2026 rund 11 US-Dollar im Jahr, auch bei der Verlängerung. `.de` und `.eu` verkauft Cloudflare nicht.
3. Der Name sollte nichts verraten: nicht den eigenen Namen, nicht „Portman“, nicht „Depot“. Adressen mit Zertifikat sind öffentlich auffindbar.
4. Kontaktdaten ohne Umlaute eingeben (ue statt ü) und die Bestätigungsmail beantworten, sonst wird die Domain gesperrt.

Eine `.de`-Domain von einem anderen Anbieter geht auch. Dann die Domain bei Cloudflare hinzufügen und beim Anbieter die zwei genannten Nameserver eintragen. Wird die Domain schon für E-Mail benutzt, vorher alle Einträge übernehmen.

Im Folgenden steht `start.example.com` für die eigene Adresse: ein beliebiges Wort vor der gekauften Domain.

## 2. Portman vorbereiten

Im Container (Konsole):

```
portman-aktualisieren
portman-adresse --neues-kennwort --oeffentlich start.example.com
cat /root/portman-zugang.txt
```

- `--neues-kennwort` weglassen, wenn schon ein langes, zufälliges Kennwort gilt. Ein neues Kennwort gilt auch im Heimnetz und für „Zum Server“ am PC.
- Alle Prüfungen müssen „ok“ melden. Von außen ist Portman danach noch nicht erreichbar.

## 3. Zugriffsregel bei Cloudflare (vor dem Tunnel!)

Ohne diese Regel wäre die Adresse für jeden offen. Portman weist solche Aufrufe zusätzlich ab, das ersetzt die Regel aber nicht.

1. **Zero Trust** öffnen, Teamnamen vergeben, kostenlosen Tarif wählen.
2. **Integrations → Identity providers → Add new identity provider → One-time PIN**, falls noch nicht vorhanden.
3. **Access controls → Policies → Add a policy**: Action **Allow**, Include, Auswahl **Emails**, die eigene E-Mail-Adresse. Nicht „Everyone“ und nicht „Login Methods: One-time PIN“ nehmen, das ließe jeden hinein.
4. **Access controls → Applications → Create new application → Self-hosted and private → Add public hostname**: `start` und die Domain wählen, die Regel aus Schritt 3 zuordnen, Session Duration zum Beispiel 24 Stunden, **Create**. Kein Unterpfad: Die Regel muss für die ganze Adresse gelten.

## 4. Tunnel einrichten

1. Im Container das Programm von Cloudflare installieren:

```
mkdir -p --mode=0755 /usr/share/keyrings
curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' > /etc/apt/sources.list.d/cloudflared.list
apt-get update && apt-get install -y cloudflared
```

2. Bei Cloudflare **Networking → Tunnels → Create Tunnel**, Namen vergeben, Debian und 64-bit wählen.
3. Den angezeigten Befehl `cloudflared service install …` im Container ausführen. Die lange Zeichenfolge darin ist geheim: nicht weitergeben und nicht in einen Chat kopieren.
4. Zeigt Cloudflare **Healthy**: Tunnel öffnen, **Routes → Add route → Published application**. Hostname `start` mit der Domain, Service URL:

```
http://127.0.0.1:8766
```

5. Bietet die Route unter **Additional application settings** die Einstellung **Protect with Access** an, einschalten und die Anwendung aus Teil 3 wählen. Dann prüft auch der Tunnel jede Anmeldung.

## 5. Prüfen

1. Handy: WLAN aus, privates Browserfenster, `https://start.example.com/neu/` öffnen. Es muss **zuerst die Anmeldung von Cloudflare** erscheinen. Kommt sofort die Kennwortabfrage oder Portman, den Tunnel ausschalten (unten) und Teil 3 prüfen.
2. Mit einer fremden E-Mail-Adresse versuchen: Es darf kein Zugang möglich sein.
3. Mit der eigenen Adresse anmelden, dann Benutzer `portman` (klein geschrieben) und Kennwort.
4. Eine Einstellung speichern, zum Beispiel die Kontenauswahl im Dashboard.

## Ausschalten und Betrieb

| Aufgabe | Befehl im Container |
|---|---|
| Zugang aus dem Internet sofort trennen | `systemctl disable --now cloudflared` |
| Wieder einschalten | `systemctl enable --now cloudflared` |
| Adresse in Portman sperren | `portman-adresse --oeffentlich aus` |
| Tunnelprogramm aktualisieren | `apt-get update && apt-get install --only-upgrade cloudflared` |
| Protokoll des Tunnels | `journalctl -u cloudflared -n 50` |

- **Handy verloren:** Tunnel trennen, bei Cloudflare die Sitzungen beenden, Kennwort mit `portman-adresse --neues-kennwort` ändern.
- „Zugriff nur nach Anmeldung bei Cloudflare.“ bedeutet: Die Zugriffsregel aus Teil 3 fehlt oder gilt nicht für diese Adresse.
- „Zum Server“ am PC weiter mit der Adresse im Heimnetz benutzen, nicht mit der Internetadresse.
- Wer angemeldet ist, hat volle Rechte, auch für Buchungen und den Bankabruf.

## Quellen

- [Cloudflare: Tunnel einrichten](https://developers.cloudflare.com/tunnel/get-started/)
- [Cloudflare: Eigene Anwendung schützen](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/)
- [Cloudflare: Zugriffsregeln](https://developers.cloudflare.com/cloudflare-one/access-controls/policies/policy-management/)
- [Cloudflare: Einmalcode](https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/one-time-pin/)
- [Cloudflare: Paketquelle](https://pkg.cloudflare.com/index.html)
- [Cloudflare: Domain registrieren](https://developers.cloudflare.com/registrar/get-started/register-domain/)
- [Caddy: Bedingungen für Anfragen](https://caddyserver.com/docs/caddyfile/matchers)
