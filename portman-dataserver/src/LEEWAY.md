# Leeway

Der Schlüssel wird ausschließlich als `LEEWAY_API_KEY` in der ignorierten `.env` gespeichert. Leeway übermittelt das Token laut OpenAPI in der Abfrage als `apitoken`; der Fetcher gibt Request-URLs und damit das Token nie ins Log aus.

`leeway_scheduler.py` verarbeitet die ISIN-Liste in kleinen Schritten und berücksichtigt das kostenlose Tageskontingent von 50 Request Units. Je Wertpapier werden die Leeway-Notierung über die ISIN aufgelöst, tägliche historische OHLCV-Kurse sowie Dividenden und Splits abgerufen. Kurs- und Kapitalmaßnahmenzeilen werden anhand des Datums zusammengeführt; Abrufmarker verhindern unnötige Wiederholungen und die Kursabfrage überlappt den letzten Zeitraum für Korrekturen. Der Prozess setzt am gespeicherten Cursor fort.

Leeway-Preise und Maßnahmen sind unter `/api/securities?provider=leeway`, `/api/prices?isin=…&provider=leeway` und `/api/actions?isin=…&provider=leeway` verfügbar. Der Scheduler führt täglich einen Durchlauf aus, wenn der Server mit `--auto-fetch` gestartet wurde. Kostenpflichtige Pakete können andere Kontingente und Nutzungsrechte haben; der Fetcher ist auf das kostenlose Testkontingent begrenzt. Der zuletzt geprüfte Schlüssel wurde von Leeway mit HTTP 401 „Apitoken is not valid“ abgewiesen. Der Scheduler pausiert bei diesem Schlüssel, bis ein anderer API-Schlüssel eingetragen wird; deshalb liegen von Leeway keine Kursdaten vor.

Referenzen: [Leeway Data API](https://leeway.tech/en/api-doc/intraday), [OpenAPI-Spezifikation](https://api.leeway.tech/swagger_output.json), [Pakete und Limits](https://leeway.tech/en/pricing).
