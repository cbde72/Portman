# Portman in Claude und ChatGPT nutzen (MCP-Server)

Stand: 28. Dezember 2026. Mit Claude Code/Desktop über das Protokoll geprüft, aber noch nicht in den Programmen selbst eingerichtet. Der Weg zu ChatGPT folgt der OpenAI-Anleitung und ist nicht erprobt.

## Was er kann

Der Assistent beantwortet damit Fragen wie „Wie ist mein Depot gewichtet?“ oder „Welche Dividenden kamen 2026?“ mit den Werten aus Portman.

| Werkzeug | Inhalt |
|---|---|
| `vermoegen` | Gesamtvermögen, Geldbestand, Konten je Bank |
| `depotbestand` | Positionen mit Stückzahl, Kurs, Kurswert, Kaufwert, Gewinn |
| `gewichtung` | Anteile je Wertpapier, Anlageklasse, Depot, Kurswährung |
| `rendite` | TTWROR, IZF, Wertzuwachs, Rendite je Jahr |
| `wertpapier_renditen` | dieselben Kennzahlen je Wertpapier |
| `zahlungen` | Erträge, Dividenden, Zinsen, Gebühren, Steuern je Zeitraum |
| `dividenden` | Dividenden je Jahr und Vorschau |
| `verkaeufe` | realisierte Gewinne eines Jahres |
| `buchungen_suchen` | einzelne Buchungen, **nur mit `--mit-buchungen`** |

## Was geschützt ist

- **Nur lesen:** Die Datenbank wird schreibgeschützt geöffnet. Buchen, Importieren, Löschen und Bankabruf gibt es nicht.
- **Keine Kennungen:** IBAN, Depot-, Karten- und Kundennummern werden nicht ausgegeben; lange Ziffernfolgen in Namen und Texten werden ersetzt.
- **Kein offener Zugang:** Das Programm lauscht an keiner Netzwerkadresse. Claude oder der OpenAI-Tunnel startet es am PC und beendet es wieder.

**Das nimmt man in Kauf:** Was der Assistent abfragt (Beträge, Bestände, Kontonamen), geht an Anthropic bzw. OpenAI. Steht ein eigener Name in einem Kontonamen, geht er mit. Mit `--mit-buchungen` gehen auch Gegenparteien und Verwendungszwecke hinaus; deshalb ist das ausgeschaltet.

## Prüfen

In PowerShell, im Ordner `portman-v10`. Erwartet wird „ok: Datenbank lesbar, 8 Werkzeuge, Buchungssuche aus“:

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

## ChatGPT

ChatGPT startet keine Programme am PC. OpenAI bietet dafür den **Secure MCP Tunnel**: Ein Hilfsprogramm am PC baut die Verbindung nach außen auf; Domain und Portfreigabe sind nicht nötig.

**Zuerst klären:** Die OpenAI-Hilfe nennt eigene MCP-Server nur für **Business, Enterprise und Edu**, und nur in ChatGPT im Web. Ob es mit Plus oder Pro geht, steht dort nicht. Nachsehen: In ChatGPT unter **Plugins → +** muss **Add custom MCP server** erscheinen. Fehlt der Punkt, geht es mit dem Konto nicht.

1. Auf `platform.openai.com/settings/organization/tunnels` einen Tunnel anlegen und dem ChatGPT-Arbeitsbereich zuordnen. Dafür ist ein API-Schlüssel nötig; er gehört nicht in einen Chat und nicht in dieses Projekt.
2. `tunnel-client` von der Tunnelseite oder aus `github.com/openai/tunnel-client` laden.
3. Einrichten (`TUNNEL_ID` und `ORDNER` ersetzen), prüfen, starten:

```
tunnel-client init --sample sample_mcp_stdio_local --profile portman --tunnel-id TUNNEL_ID --mcp-command "ORDNER/.venv/Scripts/python.exe ORDNER/scripts/mcp_server.py --daten ORDNER/data/v10.1"
tunnel-client doctor --profile portman --explain
tunnel-client run --profile portman
```

4. In ChatGPT **Plugins → + → Add custom MCP server → Connection: Tunnel** wählen.

Der Zugriff besteht nur, solange `tunnel-client run` läuft.

## Grenzen

- **Claude im Browser und am Handy** erreichen den PC so nicht. Dafür bräuchte es eine öffentliche Adresse mit eigener Anmeldung (OAuth); das ist nicht gebaut.
- Die Daten sind die des PCs, nicht die des Portman-Servers.
- Meldung „verschiedene Stände“: Portman nach einem Update einmal neu starten; der MCP-Server ändert die Datenbank nie selbst.
- `rendite` rechnet beim ersten Aufruf bis zu etwa 10 Sekunden, wenn Portman das Ergebnis noch nicht berechnet hat.
- Die Antworten sind Auswertungen, keine Anlageberatung.

## Quellen

- [OpenAI: Eigene MCP-Server in ChatGPT](https://help.openai.com/en/articles/12584461-developer-mode-and-mcp-apps-in-chatgpt)
- [OpenAI: Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
- [Claude: Anmeldung bei Konnektoren](https://claude.com/docs/connectors/building/authentication)
