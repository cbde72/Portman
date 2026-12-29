# Aufgabe: Lokaler Finanzdatenserver für Aktien und ETFs

## Ziel
Einen Server entwickeln, der Kurs- und Wertpapierdaten aus Onlinequellen abruft, lokal speichert und im Heimnetz bereitstellt. Die zu versorgenden Aktien und ETFs werden über CSV-Dateien vorgegeben. Fact-Sheet-Import soll später ergänzt werden können.

## Aufgaben

1. **Arbeitsumgebung und Bestand aufnehmen**
   - Vorhandenes Repository, Laufzeit, Konfiguration und Projektvorgaben prüfen.
   - Zielbetrieb und Bereitstellung im lokalen Netzwerk festlegen.

2. **Wertpapier-Stammliste per CSV importieren**
   - CSV mit mindestens ISIN, WKN und Name einlesen.
   - Trennzeichen, Zeichensatz, Dezimal-/Datumsformate robust behandeln.
   - Datensätze validieren und Dubletten oder fehlerhafte Zeilen nachvollziehbar melden.
   - Wertpapiere um Börsenplatz, Ticker/Anbietersymbol, Währung und Instrumententyp ergänzen, soweit erforderlich.

3. **Datenquellen recherchieren und auswählen**
   - Portfolio-Performance-Quellen berücksichtigen: integrierter Kurslieferant, Yahoo Finance, Alpha Vantage, EOD Historical Data, Finnhub, Leeway, Twelve Data und weitere dort aufgeführte Optionen.
   - Zusätzliche kostenlose oder begrenzt kostenlose Quellen prüfen, z. B. Stooq und geeignete offizielle Börsen-/Fondsquellen.
   - Je Quelle Märkte, Aktien-/ETF-Abdeckung, aktuelle und historische Kurse, Dividenden/Kapitalmaßnahmen, Aktualität, Abruflimits, Registrierung, Nutzungsbedingungen und technische Stabilität dokumentieren.
   - Primär- und Ersatzquellen samt Grenzen festlegen; keine kostenlose Echtzeitabdeckung voraussetzen.

4. **Onlineabruf und lokale Speicherung**
   - Datenquellen über austauschbare Adapter anbinden.
   - Abrufe takten, Limits beachten, Fehler protokollieren und Wiederholungen begrenzen.
   - Kurszeit, Abrufzeit, Anbieter, Währung und Bereinigungsart speichern.
   - Historische Kurse und aktuelle bzw. zeitverzögerte Kurse klar unterscheiden.

5. **Dividenden und weitere Ereignisse**
   - Dividenden/Ausschüttungen mit Betrag, Währung und relevanten Datumsfeldern erfassen, sofern die Quelle sie liefert.
   - Quellenabdeckung und fehlende Werte sichtbar machen.
   - Datenmodell für spätere Kapitalmaßnahmen und zusätzliche Wertpapierstammdaten erweiterbar halten.

6. **Weitere CSV-Daten importieren**
   - CSV-Import für historische Kurse und weitere definierte Datentypen vorsehen.
   - Spaltenzuordnung, Validierung, Dublettenbehandlung und Herkunft der importierten Daten dokumentieren.
   - Wiederholte Importe ohne unbeabsichtigte Duplikate ermöglichen.

7. **Lokale Bereitstellung**
   - Eine dokumentierte Schnittstelle für den Zugriff im Heimnetz bereitstellen.
   - Abfragen für Wertpapierliste, Kursverlauf, letzte verfügbare Kurse und Dividenden vorsehen.
   - Zugriff, Konfiguration und Status der letzten Aktualisierung verständlich machen.

8. **Fact Sheets als spätere Erweiterung vorbereiten**
   - Datenmodell und Importgrenzen so gestalten, dass Fact-Sheet-Daten später ergänzt und separat als solche gekennzeichnet werden können.
   - Fact-Sheet-Parsing und konkrete Felder sind nicht Teil des ersten Umsetzungsschritts.

9. **Dokumentation und Abnahme**
   - Installation, Konfiguration, CSV-Formate, Quellenlimits, Aktualisierung und lokale API dokumentieren.
   - Mit einer vom Nutzer gelieferten Wertpapier-CSV und ausgewählten Quellen die vereinbarten Funktionen prüfen.

## Voraussetzungen / offene Eingaben
- CSV mit ISIN, WKN und Name (noch bereitzustellen).
- Zielplattform und gewünschte Betriebsart (z. B. Docker oder direkt installierter Dienst), falls nicht aus dem vorhandenen Projekt ersichtlich.
- Gewünschte lokale Clients bzw. Schnittstellenformate, falls bereits festgelegt.
