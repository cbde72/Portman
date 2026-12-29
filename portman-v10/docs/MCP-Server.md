# Portman in Claude und ChatGPT nutzen (MCP-Server)

Stand: 29. Dezember 2026. Mit Claude Code/Desktop über das Protokoll geprüft, aber noch nicht in den Programmen selbst eingerichtet. Der Weg zu ChatGPT über den Portman-Server läuft (Rückmeldung vom 29. Dezember 2026).

## Was er kann

Der Assistent beantwortet damit Fragen wie „Wie ist mein Depot gewichtet?“ oder „Welche Dividenden kamen 2026?“ mit den Werten aus Portman.

| Werkzeug | Inhalt |
|---|---|
| `vermoegen` | Gesamtvermögen, Geldbestand, Konten je Bank |
| `depotbestand` | Positionen mit Stückzahl, Kurs, Kurswert, Kaufwert, Gewinn |
| `gewichtung` | Anteile je Wertpapier, Anlageklasse, Depot, Kurswährung |
| `xray` | Fonds und ETFs in ihre Unternehmen zerlegt; je Unternehmen, Sektor, Branche, Region, Land oder Größe |
| `rendite` | TTWROR, IZF, Wertzuwachs, Rendite je Jahr |
| `wertpapier_renditen` | dieselben Kennzahlen je Wertpapier |
| `zahlungen` | Erträge, Dividenden, Zinsen, Gebühren, Steuern je Zeitraum |
| `dividenden` | Dividenden je Jahr und Vorschau |
| `verkaeufe` | realisierte Gewinne eines Jahres |
| `buchungen_suchen` | einzelne Buchungen, **nur mit `--mit-buchungen`** |

## Was geschützt ist

- **Nur lesen:** Die Datenbank wird schreibgeschützt geöffnet. Buchen, Importieren, Löschen und Bankabruf gibt es nicht.
- **Keine Kennungen:** IBAN, Depot-, Karten- und Kundennummern werden nicht ausgegeben; lange Ziffernfolgen in Namen und Texten werden ersetzt.
- **Kein offener Zugang:** Das Programm lauscht an keiner Netzwerkadresse. Claude (am PC) oder der OpenAI-Tunnel (auf dem Server) startet es und beendet es wieder.

**Das nimmt man in Kauf:** Was der Assistent abfragt (Beträge, Bestände, Kontonamen), geht an Anthropic bzw. OpenAI. Steht ein eigener Name in einem Kontonamen, geht er mit. Mit `--mit-buchungen` gehen auch Gegenparteien und Verwendungszwecke hinaus; deshalb ist das ausgeschaltet.

## Prüfen

In PowerShell, im Ordner `portman-v10`. Erwartet wird „ok: Datenbank lesbar, 9 Werkzeuge, Buchungssuche aus“:

```powershell
.venv\Scripts\python.exe scripts\mcp_server.py --daten data\v10.1 --pruefen
```

## Claude Code

`ORDNER` durch den vollständigen Pfad zu `portman-v10` ersetzen:

```powershell
claude mcp add --scope user portman -- "ORDNER\.venv\Scripts\python.exe" "ORDNER\scripts\mcp_server.py" --daten "ORDNER\data\v10.1"
```

## Claude Desktop

**Einstellungen → Entwickler → Konfiguration bearbeiten**, den Eintrag ergänzen (Pfade mit `/`) und Claude ganz beenden und neu starten:

```json
{
  "mcpServers": {
    "portman": {
      "command": "ORDNER/.venv/Scripts/python.exe",
      "args": ["ORDNER/scripts/mcp_server.py", "--daten", "ORDNER/data/v10.1"]
    }
  }
}
```

Stehen in der Datei schon andere Einträge, nur den Teil `"portman": { … }` einfügen.

## ChatGPT mit dem Portman-Server

ChatGPT läuft bei OpenAI und startet keine Programme auf dem Server. OpenAI bietet dafür den **Secure MCP Tunnel**: Ein Hilfsprogramm auf dem Portman-Server baut die Verbindung nach außen auf. Domain und Portfreigabe sind nicht nötig.

**Voraussetzung:** In ChatGPT im Browser erscheint unter **Plugins → +** der Punkt **Add custom MCP server**. Die OpenAI-Hilfe nennt ihn für Business, Enterprise und Edu.

1. **Tunnel anlegen:** Auf `platform.openai.com/settings/organization/tunnels` einen Tunnel erstellen und dem eigenen ChatGPT-Arbeitsbereich zuordnen. Die Tunnel-ID beginnt mit `tunnel_`.
2. **Schlüssel anlegen:** Auf `platform.openai.com/settings/organization/api-keys` einen eigenen Schlüssel nur für diesen Tunnel erstellen, Rechte **Tunnels: Read + Use**. Er gehört nur auf den Server, nicht in einen Chat und nicht in dieses Projekt.
3. **Server einrichten**, in der Konsole des Containers als root. Das Skript fragt nach Tunnel-ID und Schlüssel; die Eingabe des Schlüssels bleibt unsichtbar:

```
portman-aktualisieren
bash /opt/portman/repo/portman-v10/scripts/lxc/chatgpt.sh
```

4. **In ChatGPT verbinden:** **Plugins → + → Add custom MCP server**, Name „Portman“, **Connection: Tunnel**, den Tunnel wählen, Hinweis bestätigen und **Create as a plugin**. Danach das Plugin installieren, einen neuen Chat öffnen und mit `@` Portman auswählen.

Das Skript lädt das Tunnelprogramm in einer festen Version von OpenAI und verwendet es nur bei richtiger Prüfsumme. Der Schlüssel liegt in `/etc/portman-chatgpt.env`, lesbar nur für root. Der Dienst läuft als Benutzer `portman`; die Buchungssuche ist aus. Er hält und startet zusammen mit Portman.

| Befehl | Wirkung |
|---|---|
| `portman-chatgpt --status` | zeigt, ob der Tunnel bereit ist |
| `portman-chatgpt` | Tunnel-ID oder Schlüssel ändern |
| `portman-chatgpt --aus` | trennt ChatGPT und löscht den Schlüssel vom Server |

Stand der Prüfung: Der MCP-Server liest auf dem Portman-Server die Datenbank. Das Skript ist mit nachgestelltem Dienst getestet, die echte Verbindung zu ChatGPT samt X-Ray hat der Nutzer am 29. Dezember 2026 bestätigt.

## Grenzen

- **Claude im Browser und am Handy** erreichen den PC so nicht. Dafür bräuchte es eine öffentliche Adresse mit eigener Anmeldung (OAuth); das ist nicht gebaut.
- Claude am PC liest die Daten des PCs, ChatGPT über den Tunnel die des Portman-Servers.
- Meldung „verschiedene Stände“: Portman nach einem Update einmal neu starten; der MCP-Server ändert die Datenbank nie selbst.
- `rendite` rechnet beim ersten Aufruf bis zu etwa 10 Sekunden, wenn Portman das Ergebnis noch nicht berechnet hat.
- `xray` braucht den Datenserver im Heimnetz und beim ersten Aufruf einige Sekunden. Fonds ohne Positionsliste nennt die Antwort als nicht aufgelöst.
- Kaufwert (`depotbestand`) und investiertes Kapital (`rendite`) sind verschiedene Größen: Einstand der gehaltenen Stücke gegen alle Zu- und Abflüsse seit Beginn. Auch die beiden Gewinne sind deshalb nicht gleich.
- Die Antworten sind Auswertungen, keine Anlageberatung.

## Quellen

- [OpenAI: Eigene MCP-Server in ChatGPT](https://help.openai.com/en/articles/12584461-developer-mode-and-mcp-apps-in-chatgpt)
- [OpenAI: Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
- [Claude: Anmeldung bei Konnektoren](https://claude.com/docs/connectors/building/authentication)
