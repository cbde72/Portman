# EODHD

Der EODHD-Fetcher verwendet die ISIN-Liste aus `data/yahoo_initial_prices.json`, sucht je ISIN einen passenden EODHD-Ticker und lädt die für diese Wertpapiere verfügbaren kostenlosen Daten. Er speichert sie in `data/eodhd_prices.json`.

- tägliche OHLCV-Kurse mit bereinigtem Schlusskurs;
- Dividenden und Splits;
- die jeweils jüngste verzögerte Notierung als überschriebenen Snapshot;
- Finanznachrichten, pro Artikel nur einmal gespeichert und den betroffenen ISINs zugeordnet;
- tägliche Sentimentwerte und gewichtete Nachrichtenbegriffe in getrennten Zeitfenstern.

## Kostenloser Tarif

- höchstens 20 API-Aufrufe (API Calls) pro Tag; der Fetcher liest das aktuelle Tagesbudget über den kostenfreien Nutzungsendpunkt und bleibt darunter;
- tägliche Kurshistorie, Dividenden und Splits jeweils bis zu einem Jahr;
- die Symbollösung per ISIN und EOD-/Aktions-/Live-Aufrufe benötigen je eine Einheit;
- News, Sentiment und Nachrichten-Wortgewichte kosten laut Anbieter je zehn API Calls pro Wertpapier und Abruf.

Die Datensätze werden über die verfügbaren täglichen Einheiten rotiert. Beim Aufbau des Symbolbestands benötigt eine ISIN zusätzlich einen Suchaufruf. Der komplette Bestand baut sich deshalb über viele Tageszyklen auf.

Der Fetcher fragt für historische Reihen jeweils nur den Zeitraum nach dem gespeicherten `checked_through`-Datum ab und fügt Datensätze nach Datum zusammen. Für Nachrichten dient die Artikel-ID als Dublettenschlüssel. Die Live-Notierung wird als einzelner, aktueller Snapshot ersetzt statt angehängt. Der Fortschritt liegt in `data/eodhd_scheduler_state.json` und den `checked_through`-Werten je Wertpapier.

EODHD-Abdeckung und Symbolzuordnung hängen vom gelisteten Markt ab. Nicht eindeutig gefundene ISINs werden als `symbol_not_found` gespeichert und nicht automatisch erneut gesucht.

Fundamentaldaten, Intraday-Historie und technische Indikatoren sind im kostenlosen Tarif nicht enthalten. Die Nutzeroberfläche zeigt Kursreihen; Nachrichten, Sentiment, Live-Snapshot und Wortgewichte sind über die API-Endpunkte abrufbar.

## API-Schlüssel

Den Schlüssel außerhalb des Repositorys als `EODHD_API_KEY` setzen. Für Docker in `.env`:

    EODHD_API_KEY=DEIN_EODHD_API_KEY

Der Fetcher wird mit `python eodhd_scheduler.py` einmal ausgeführt. Der Server startet ihn mit `--auto-fetch` täglich im Hintergrund, sofern `EODHD_API_KEY` gesetzt ist.

## Oberfläche und API

EODHD ist in der Anbieterauswahl verfügbar. Die Wochen- und Monatsansicht wird aus den gespeicherten Tageskursen aggregiert. Dividenden und Splits stehen über die API bereit:

    /api/securities?provider=eodhd
    /api/prices?isin=IE00B4L5Y983&provider=eodhd&interval=daily
    /api/actions?isin=IE00B4L5Y983&provider=eodhd
    /api/live?isin=IE00B4L5Y983&provider=eodhd
    /api/sentiment?isin=IE00B4L5Y983&provider=eodhd
    /api/news?isin=IE00B4L5Y983&provider=eodhd
    /api/news-word-weights?isin=IE00B4L5Y983&provider=eodhd

Die EODHD-Dokumentation beschreibt den [EOD-Endpunkt](https://eodhd.com/financial-apis/api-for-historical-data-and-volumes/), [Dividenden und Splits](https://eodhd.com/financial-apis/api-splits-dividends), [verzögerte Notierungen](https://eodhd.com/financial-apis/live-ohlcv-stocks-api), [News und Sentiment](https://eodhd.com/financial-apis/stock-market-financial-news-api) sowie die [Suche nach Symbolen oder ISIN](https://eodhd.com/financial-apis/search-api-for-stocks-etfs-mutual-funds). Die [Free-Tariflimits](https://eodhd.com/financial-apis/api-limits) können sich ändern.
