# Lokale Portman-API

Die API ist eine read-only REST-Schnittstelle. Sie gibt ausschließlich lokal gespeicherte Daten zurück; eine Abfrage startet keinen externen Abruf. Basis ist `http://<server>:8765/api/v1`. JSON ist das Standardformat. Die Schnittstelle braucht keine API-Authentifizierung und sollte nur im vertrauenswürdigen Heimnetz erreichbar sein.

## Einstieg

- `GET /api/v1` – Einstiegspunkte und Versionsnummer
- `GET /api/v1/docs` – Online-Dokumentation
- `GET /api/v1/openapi.json` – OpenAPI 3.1 Beschreibung
- `GET /api/v1/status` – lokale Datenmengen, Zeitstempel und Dateigrößen
- `GET /api/v1/providers` – Anbieter und vorhandene Datentypen

## Datenabfragen

| Route | Zweck |
|---|---|
| `GET /api/v1/securities?provider=eodhd&q=amazon&limit=100&offset=0` | ISIN-Liste, Status, Symbol und Kursanzahl |
| `GET /api/v1/security/US0231351067?provider=sifting` | Gesamter Datensatz einer ISIN bei einem Anbieter |
| `GET /api/v1/prices?isin=US0231351067&provider=sifting&from=2020-01-01&to=2025-12-31` | OHLCV-Kurse mit Datum und optionalem Wochen-/Monatsintervall |
| `GET /api/v1/data?provider=eodhd&isin=US0231351067&dataset=all` | Alle lokal gespeicherten EODHD-Felder für eine ISIN |
| `GET /api/v1/data?provider=eodhd&dataset=news&limit=100` | EODHD-Nachrichten, optional auf `isin` filterbar |
| `GET /api/v1/data?provider=eodhd&isin=US0231351067&dataset=sentiment` | EODHD-Sentiment |
| `GET /api/v1/data?provider=eodhd&isin=US0231351067&dataset=news_word_weights` | News-Wortgewichte |
| `GET /api/v1/data?provider=eodhd&isin=US0231351067&dataset=actions` | Dividenden und Splits |
| `GET /api/v1/data?provider=finnhub&isin=US0231351067&dataset=live` | Letzte gespeicherte Notierung |
| `GET /api/v1/fx?currency=USD&from=2025-01-01` | EZB-Kurse (Einheiten Fremdwährung je EUR) |
| `GET /api/v1/dividends?from=2025-01-01` | DivvyDiary-iCalendar-Ereignisse |
| `GET /api/v1/data?provider=all` | Alle gespeicherten Daten aller Anbieter, einschließlich EZB und DivvyDiary |

Bei Listen liefern `limit` (Standard 1000, maximal 5000) und `offset` (Standard 0) Seiten. `from` und `to` sind inklusive und verwenden `YYYY-MM-DD`. Wenn du alle Felder eines Wertpapiers brauchst, verwende `dataset=all`; bei großen Beständen besser einzelne ISINs und Datensätze abfragen.

Unterstützte `provider`-Werte: `yahoo`, `alpha_vantage`, `eodhd`, `leeway`, `finnhub`, `sifting`, `quandl`, `ecb`, `divvydiary` und `all`. Fehlende oder nicht freigeschaltete Anbieterdaten werden nicht ergänzt; `status` und `dataset_errors` zeigen den gespeicherten Abrufzustand.

## Beispiele

```bash
curl "http://<server-ip>:8765/api/v1/providers"
curl "http://<server-ip>:8765/api/v1/prices?isin=US0231351067&provider=sifting&from=2025-01-01"
curl "http://<server-ip>:8765/api/v1/data?provider=eodhd&isin=US0231351067&dataset=all"
```

```python
import requests

base = "http://<server-ip>:8765/api/v1"
response = requests.get(
    f"{base}/prices",
    params={"isin": "US0231351067", "provider": "sifting", "from": "2025-01-01"},
    timeout=30,
)
response.raise_for_status()
prices = response.json()["data"]
```

Die älteren Routen unter `/api/` bleiben für bestehende Clients verfügbar. Neue Integrationen sollten `/api/v1/` verwenden.
