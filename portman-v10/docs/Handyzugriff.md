# Dashboard auf dem Handy ansehen

Stand: 24. Dezember 2026. **Vorschlag, der empfohlene Weg ist noch nicht eingebaut.**

Seit dem Umzug auf den Portman-Server gibt es außerdem einen Weg **ohne VPN und ohne App**: [Internetzugriff über einen Cloudflare-Tunnel](Internetzugriff.md). Mit Tailscale auf dem Server: [Tailscale](Tailscale.md). Das Folgende beschreibt Portman auf dem PC.

## Kurzfassung

Empfohlen wird **Tailscale**: ein privates, verschlüsseltes Netz nur zwischen deinem PC und deinem Handy. Portman bleibt dabei aus dem Internet und aus dem übrigen Heimnetz unerreichbar, und das Handy bekommt eine normale Adresse mit `https`. Dafür braucht V10 eine kleine Erweiterung (siehe „Was in V10 fehlt“).

## Warum es heute nicht geht

- V10 lauscht nur auf `127.0.0.1`, also nur auf dem eigenen PC.
- V10 lehnt jeden anderen Rechnernamen ab (geprüft: Antwort 400).
- V10 hat **keine Anmeldung**. Wer die Seite erreicht, sieht alles. Der Schutz besteht allein darin, dass sie von außen nicht erreichbar ist.

Die Seiten selbst passen schon: Dashboard, Depotbestand, Portfolioanalyse und Dividenden passen in 390 Pixel Breite (geprüft am 24. Dezember 2026).

## Vergleich der Wege

| Weg | Unterwegs nutzbar | Sicherheit | Aufwand | Empfehlung |
|---|---|---|---|---|
| **Tailscale mit „Serve“** | ja | nur eigene, angemeldete Geräte; verschlüsselt | einmal einrichten, kleine Änderung in V10 | **ja** |
| Fernsteuerung des PCs (z. B. Chrome Remote Desktop) | ja | hängt am Google-Konto und einer PIN; voller Zugriff auf den PC | keine Änderung in V10 | als Übergang |
| V10 im Heimnetz freigeben | nur zu Hause | jedes Gerät im WLAN sieht alles, unverschlüsselt, ohne Anmeldung | klein | nein |
| Portfreigabe am Router oder Tailscale „Funnel“ | ja | Finanzdaten offen im Internet, ohne Anmeldung | klein | **auf keinen Fall** |

Die Windows-eigene Remotedesktop-Freigabe scheidet aus: Windows 11 Home kann keine Remotedesktop-Verbindungen annehmen.

## Einrichtung mit Tailscale

Die Schritte 1 bis 3 kannst du schon machen. Schritt 4 zeigt erst nach der Erweiterung in V10 das Dashboard.

1. **PC:** Tailscale von `tailscale.com/download` installieren und anmelden.
2. **Handy:** Die App „Tailscale“ aus dem App Store oder von Google Play installieren und mit **demselben Konto** anmelden. Für dieses Konto die Zwei-Faktor-Anmeldung einschalten.
3. **PC:** In PowerShell den Zugang einschalten. Beim ersten Mal fragt Tailscale nach der Freigabe von HTTPS-Zertifikaten:

```
tailscale serve --bg 8765
```

4. **Handy:** Die angezeigte Adresse mit `/neu/` am Ende öffnen, zum Beispiel `https://<rechner>.<netz>.ts.net/neu/`, und über „Zum Startbildschirm“ ablegen.

Anzeigen und wieder abschalten:

```
tailscale serve status
tailscale serve reset
```

Mit den HTTPS-Zertifikaten steht der Rechnername in öffentlichen Zertifikatslisten. Der Rechner sollte deshalb nicht nach dir oder nach „Portman“ heißen.

## Was in V10 fehlt

- **Ein erlaubter Zusatzname:** Eine Einstellung für genau den einen Tailscale-Namen. Ohne sie bleibt alles wie heute.
- **Nur ansehen:** Über diesen Namen nur Seiten anzeigen, nichts speichern, buchen oder abrufen. Die vorhandene Prüfung lässt Änderungen ohnehin nur vom PC zu.
- **Nur dein Konto:** Tailscale nennt V10 bei „Serve“ das angemeldete Konto. V10 kann alle anderen abweisen.
- **Komprimierte Antworten:** Das Dashboard schrumpft in der Messung von 149 auf 27 KB und lädt unterwegs schneller.

## Voraussetzungen und Grenzen

- Der PC muss eingeschaltet sein, darf nicht schlafen, und Portman muss im Tray laufen.
- Geht das Handy verloren: Gerät in der Tailscale-Verwaltung sofort entfernen.
- Handy mit Bildschirmsperre schützen; der Browser kann Seiten zwischenspeichern.

## Quellen

- [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)
- [Befehl tailscale serve](https://tailscale.com/docs/reference/tailscale-cli/serve)
- [Tailscale Funnel (öffentlich, hier nicht verwenden)](https://tailscale.com/docs/features/tailscale-funnel)
