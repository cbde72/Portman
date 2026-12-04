# Alpha Vantage als fortlaufende Datenquelle

Der Fetcher läuft im VM-Betrieb parallel zum Webserver. Er nutzt nur lokal gesetzte Umgebungsvariablen, speichert Fortschritt im Datenverzeichnis und setzt nach Prozess- oder VM-Neustarts an seinen gespeicherten ISIN-Cursoren fort.

## Abrufumfang

Für die ISIN-Liste werden fortlaufend diese Alpha-Vantage-Endpunkte abgefragt:

- Daily: tägliche OHLCV-Schlusskurse, kostenlos die letzten 100 Handelstage.
- Weekly Adjusted und Monthly Adjusted: vollständige wöchentliche und monatliche OHLCV-Reihen; enthalten Adjusted Close und Ausschüttungsbetrag.
- Dividends: historische und angekündigte Ausschüttungen.
- Splits: historische Aktiensplits.

Die Alpha-Vantage-Dokumentation kennzeichnet Daily-Vollhistorie, Daily Adjusted, Echtzeit-/verzögerte Intraday-Daten und verschiedene Fundamental-/Analyseendpunkte als Premium. Die kostenlosen Weekly-/Monthly-Adjusted- sowie Dividends-/Splits-Endpunkte sind dort ohne Premium-Hinweis aufgeführt. Die tatsächlich verfügbare Abdeckung hängt von Anbietersymbol, Wertpapierart und Börse ab.

## Kostenloses Tageslimit

Alpha Vantage erlaubt mit dem kostenlosen Key 25 API-Aufrufe pro Tag. Der laufende Scheduler verwendet höchstens 23 Aufrufe je Zyklus, wartet mindestens 12 Sekunden zwischen Anfragen und verteilt zehn tägliche Reihen sowie 13 Wochen-/Monats-/Ereignisabfragen. Ein vollständiger erster Bestand aller fünf Datengruppen baut sich daher über mehrere Zyklen auf. Danach werden tägliche Reihen ungefähr alle fünf Zyklen und die übrigen Datengruppen rotierend aktualisiert.

## Schlüssel lokal hinterlegen

Den Schlüssel nicht in eine Projektdatei schreiben. Auf der VM kommt er in die vom Repository ausgeschlossene .env-Datei; Beispiele stehen in [VM_BETRIEB.md](VM_BETRIEB.md). Lokal kann ein einmaliger Abruf im PowerShell-Terminal so gestartet werden:

    $env:ALPHA_VANTAGE_API_KEY = "DEIN_API_KEY"
    python src\alpha_vantage_fetch.py

Für dauerhaften Betrieb mit Docker wird der Dienst über docker compose gestartet; der Container liest den Schlüssel aus .env.

## Symbolzuordnung

Findet die Alpha-Vantage-Suche für eine ISIN kein passendes Symbol, kann es fest zugeordnet werden: `alpha_vantage_symbol_overrides.example.json` nach `data/alpha_vantage_symbol_overrides.json` kopieren und je ISIN das Symbol eintragen (z. B. `EUNL.DEX` für Xetra). Ein anderer Pfad wird über `ALPHA_VANTAGE_SYMBOL_OVERRIDES` gesetzt. Die Datei liegt im nicht versionierten Datenverzeichnis.

## Daten und API

Die Daten liegen in alpha_vantage_prices.json, der Scheduler-Fortschritt in alpha_vantage_scheduler_state.json. Der Webserver lädt neue Datendateien ohne Neustart nach.

- Kurse nach Intervall: /api/prices?isin=ISIN&provider=alpha_vantage&interval=daily|weekly|monthly
- Dividenden und Splits: /api/actions?isin=ISIN&provider=alpha_vantage

Dokumentation: [Alpha Vantage API](https://www.alphavantage.co/documentation/) · [API-Key und Limits](https://www.alphavantage.co/support/).
