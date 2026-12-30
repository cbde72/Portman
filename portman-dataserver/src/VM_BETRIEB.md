# Portman-Datenserver auf einer Linux-VM

## Weitere Speicherreduzierung (App 1.1.2, 10.12.2026)

Kurs- und einfache Wechselkurszeilen bleiben normale Dictionaries, verwenden unter CPython jedoch geteilte Feldnamenstrukturen. Synthetischer Vergleich: 272 statt 128 Bytes je Kurs-Dictionary vor/nach der Umstellung (ohne Werte). JSON-Roundtrip, unbekannte Zusatzfelder und voneinander unabhängige Änderungen wurden geprüft. Der Yahoo-Ergänzungslauf verwirft OHLCV-Werte schon während des Einlesens der Ausgangshistorie und behält nur die bekannten Handelstage. Ein gemeinsames Lock serialisiert Anbieterprozesse und den zusätzlichen 06-Uhr-Lauf, damit beide weder Speicher noch die Yahoo-Overlaydatei gleichzeitig beanspruchen.

Messstichprobe während des Yahoo-Laufs: gesamter Container rund 300 MiB von 512 MiB (vorher rund 472 MiB bei anderer Abrufphase); Webprozess rund 263 MiB RSS, Prozessspitze rund 268 MiB. Eine anschließende 45-Sekunden-Beobachtung zeigte beim Übergang zu Twelve Data noch 511 MiB. Deshalb wurde zusätzlich die folgende Katalogoptimierung umgesetzt. Die cgroup meldete bei der Untersuchung keine OOM-Ereignisse. Kurs- und TER-Endpunkt lieferten erfolgreiche Antworten. Eine Langzeitgarantie oder ein vollständiger gleichzeitiger Lasttest sämtlicher API-Routen ist daraus nicht ableitbar.

Beim Start mit `--auto-fetch` erzeugt der Webserver atomar `data/fetcher_security_catalog.json` aus den bereits geladenen Stammdaten. Er übergibt den Pfad über `PORTMAN_SECURITY_CATALOG` an die Anbieterprozesse. Diese müssen dadurch die große Yahoo-Ausgangshistorie nicht nochmals decodieren. Direkt gestartete Fetcher ohne diese Variable verwenden weiterhin den bisherigen Ausgangsbestand. Der Yahoo-Tagesabruf behält seinen separaten Zugriff auf die bekannten Handelstage. Originalhistorien, `.env`, Salden und Dokumente werden dadurch nicht ersetzt.

Nach der Katalogumstellung: 45 Sekunden Beobachtung des cgroup-Speichers mit Einsekunden-Abstand, einschließlich Übergang von Yahoo zu Twelve Data. Spitze 406,9 MiB, anschließende Docker-Stats-Stichprobe 294,8 MiB; weiterhin keine OOM-Ereignisse. Das schafft Reserve gegenüber dem 512-MiB-Limit, ersetzt aber keine Langzeitbeobachtung aller Anbieter. Die Syntaxprüfung aller geänderten Python-Dateien bestand. Ruff fand bestehende Probleme außerhalb der Speicheränderung: vier Verwendungen von `LOG` ohne Definition und eine Lambda-Zuweisung (E731).

## Speicheroptimierung vom 10.12.2026 (App 1.1.1)

Der Webserver teilt wiederkehrende Datumszeichenketten über einen auf 32.768 Einträge begrenzten Cache. EODHD-Kurse und Nachrichten werden beim Start und beim Nachladen aus einem einzigen JSON-Ladevorgang gewonnen. Der Vergleich der letzten Kursdaten erzeugt keine zusätzliche Liste sämtlicher Handelstage mehr. Gespeicherte Dateien und Antwortwerte behalten ihr Format.

Stichproben auf der VM: Webprozess-RSS vor/nach Neustart 380.144/315.920 KiB (rund 17 % weniger); Airbus-Tageskursantwort 33/23 ms. Die bisherige Prozessspitze lag bei 492.048 KiB, die neue Beobachtung bei 315.920 KiB; wegen unterschiedlicher Beobachtungsdauer ist das kein belastbarer Spitzenvergleich. Der gesamte Container lag bei 459/453 MiB von 512 MiB. Fetcher, Dateicaches und unterschiedlich fortgeschrittene Abrufrunden beeinflussen diesen Wert. Es wurde kein kontrollierter Lasttest ausgeführt. Syntax und Datenerhalt der Ladehelfer wurden mit synthetischen Daten geprüft; Tageskurs- und TER-Endpunkt antworteten nach dem Update erfolgreich.

Der Container startet den Webserver und fortlaufende Alpha-Vantage- und EODHD-Fetcher. Kursdaten und Fetcher-Cursor liegen in einem persistenten Verzeichnis. Ein Neustart der VM setzt die Abrufe dort fort.

Die Fetcher bauen zuerst die vom jeweiligen Anbieter und Tarif gelieferte Historie auf und setzen bei begrenzten Tageskontingenten am gespeicherten Cursor fort. Danach holen sie neue Daten ab dem zuletzt gespeicherten Datum nach; die vorhandenen Kurszeilen bleiben erhalten. Yahoo Finance ergänzt seine täglichen Kurse inkrementell in `data/yahoo_daily_updates.json`; die große Ausgangsdatei `yahoo_initial_prices.json` bleibt unverändert. Yahoo Finance einschließlich Bitcoin (BTC-USD und BTC-EUR; die letzten Tage werden bei jedem Lauf neu geschrieben) wird alle zwei Stunden aktualisiert. Twelve Data speichert zusätzlich 1-Stunden-Kerzen und aktualisiert sie alle zwei Stunden; CoinGecko läuft alle vier Stunden, die übrigen Anbieter täglich. Twelve Data Basic erlaubt 8 API-Credits pro Minute und maximal 800 pro Tag. Bei etwa 50 Wertpapieren ergeben 12 stündliche Abrufe plus tägliche Kerzen und der Bitcoin-Livekurs höchstens rund 662 API-Aufrufe pro Tag. Alle Twelve-Data-Anfragen sind mindestens 7,6 Sekunden auseinander. CoinGecko Demo erlaubt 10.000 Aufrufe monatlich; sechs Läufe mit jeweils zwei Aufrufen entsprechen etwa 360 Aufrufen pro Monat. Alpha Vantage und EODHD bleiben beim Tageslauf, damit ihre begrenzten Tageskontingente nicht überschritten werden. Quellen: [Twelve Data Basic](https://twelvedata.com/pricing), [CoinGecko API-Pläne](https://www.coingecko.com/en/api/pricing), [Alpha Vantage Free](https://www.alphavantage.co/support/api-key/), [EODHD API-Limits](https://eodhd.com/help/limits). Wegen Kontingenten und rotierenden Wertpapierlisten werden nicht zwingend alle Wertpapiere exakt um Mitternacht aktualisiert. Die abrufbare Historientiefe ist anbieterabhängig (zum Beispiel Alpha Vantage Free: 100 tägliche Handelstage; EODHD Free: bis zu ein Jahr).

Die Fetcher laufen absichtlich nacheinander, weil die VM nur 512 MiB RAM hat. Statuslogs: `logs/portman-dataserver.log` sowie `docker compose logs -f --tail=100`. Der Yahoo-Lauf protokolliert je ISIN neue Kurstage oder den unveränderten letzten Stand und sendet zum Abschluss eine Gotify-Zusammenfassung mit neuen Kursen, aktualisierten Wertpapieren und Fehlerzahl. Auch die anderen Anbieter senden nach einem erfolgreichen Lauf eine eigene Gotify-Meldung mit ihrer Ergebniszeile, etwa API-Aufrufen, geprüften Datensätzen oder ergänzten Wechselkursen. Mit `GOTIFY_APP_TOKEN` sendet der Server außerdem Start-, Fetcher-Ergebnis- und Konfigurationsmeldungen an die in `GOTIFY_URL` gesetzte Gotify-Instanz. Der Gotify-App-Token wird nur in der ignorierten `.env` hinterlegt.

Neuinstallation: [INSTALLATION.md](INSTALLATION.md). Die read-only Schnittstelle ist unter `/api/v1/` erreichbar; Referenz: [API.md](API.md), Online-Dokumentation: `/api/v1/docs`, OpenAPI-Spezifikation: `/api/v1/openapi.json`.

## Welche Alpha-Vantage-Daten der Fetcher lädt

Für jedes Wertpapier wird fortlaufend Folgendes angefordert:

- tägliche OHLCV-Kurse: mit dem kostenlosen Tarif die letzten 100 Handelstage;
- wöchentliche und monatliche OHLCV-Historie mit Adjusted Close und Ausschüttungsbetrag;
- Dividenden und Aktiensplits, soweit Alpha Vantage sie für das Symbol liefert.

Die aktuelle Planung nutzt höchstens 23 API-Aufrufe pro 24-Stunden-Zyklus und wartet 12 Sekunden zwischen Aufrufen. Sie verteilt bis zu 17 tägliche Reihen und die übrigen Datensätze je Zyklus, damit das kostenlose Limit von 25 nicht vollständig ausgeschöpft wird. Der Tagesabruf rotiert über alle ISINs; die übrigen Datensätze rotieren ebenfalls. Dadurch wird der anfängliche Bestand über mehrere Tage aufgebaut und danach fortlaufend erneuert.

## EODHD

EODHD lädt tägliche OHLCV-Kurse samt bereinigtem Schlusskurs, Dividenden, Splits, verzögerte Notierungen, News, Sentiment und Nachrichten-Wortgewichte. Der kostenlose Tarif ist auf 20 API-Aufrufe pro Tag und ein Jahr Historie bei EOD-/Aktionsdaten begrenzt. News-, Sentiment- und Wortgewichte kosten je zehn API-Aufrufe pro Wertpapier und Abruf. Der Fetcher liest das Tagesbudget aus dem EODHD-Nutzungsendpunkt, rotiert die Datensätze und ruft gespeicherte Zeiträume nicht erneut ab. Siehe [EODHD.md](EODHD.md).

Die vollständige tägliche Historie und tägliche Adjusted-Close-Daten sind Premium-Funktionen. Die wöchentlichen und monatlichen Adjusted-Reihen liefern laut Anbieter bis zu 25+ Jahre; Dividenden und Splits haben separate Endpunkte. Ob ein bestimmtes Wertpapier verfügbar ist, hängt von der Alpha-Vantage-Symbolabdeckung und Börsenrechten ab.

Siehe [Alpha-Vantage-Dokumentation](https://www.alphavantage.co/documentation/) für [Daily](https://www.alphavantage.co/documentation/#daily), [Weekly Adjusted](https://www.alphavantage.co/documentation/#weekly-adjusted), [Monthly Adjusted](https://www.alphavantage.co/documentation/#monthly-adjusted), [Dividends](https://www.alphavantage.co/documentation/#dividends) und [Splits](https://www.alphavantage.co/documentation/#splits). Das kostenlose Kontingent ist laut [Support-Seite](https://www.alphavantage.co/support/) auf 25 API-Aufrufe pro Tag begrenzt.

## Auf die VM kopieren

Voraussetzung ist eine Linux-VM mit Docker Engine und Docker Compose. Kopiere den Inhalt dieses Ordners nach /opt/portman-dataserver/src. Lege daneben die Laufzeitdaten an:

    /opt/portman-dataserver/src/data/yahoo_initial_prices.json
    /opt/portman-dataserver/src/data/alpha_vantage_prices.json   (optional, vorhandener Bestand)
    /opt/portman-dataserver/src/data/alpha_vantage_scheduler_state.json   (optional)

Die Yahoo-Datei ist der Ausgangsbestand mit der ISIN-Liste. Die beiden Alpha-Dateien kannst du mitkopieren, wenn die bisher abgerufenen Kurse und der Fortschritt erhalten bleiben sollen. Depotnamen sind nicht in den Kursdateien enthalten.

Der Container läuft ohne Root-Rechte mit UID 10001. Erlaube diesem Konto den Schreibzugriff auf das persistente Datenverzeichnis:

    chown -R 10001:10001 /opt/portman-dataserver/src/data

## Früher gehaltene Wertpapiere ergänzen

Die ISIN-Liste stammt aus dem Depotexport; bereits verkaufte Wertpapiere fehlen darin, Portman braucht ihre Kursverläufe aber für die Rendite der Haltezeit. `yahoo_add_securities.py` hängt sie an `yahoo_initial_prices.json` an (je Wertpapier `--add ISIN SYMBOL NAME`). Ohne `--apply` wird nur abgerufen und angezeigt; mit `--apply` entsteht vorher eine Sicherung `yahoo_initial_prices.vor-ergaenzung-<Zeit>.json`. Vorhandene ISINs bleiben unverändert. Der Server liest die Ausgangsdatei nur beim Start; den Container deshalb danach neu starten. Den Lauf bei gestopptem Container ausführen, weil die Kursdatei vollständig in den Speicher geladen wird und die VM nur 512 MiB hat:

    cd /opt/portman-dataserver/src
    docker compose build          # das Skript liegt im Image, nicht im Datenvolume
    docker compose stop
    docker compose run --rm portman-dataserver python yahoo_add_securities.py --add ISIN SYMBOL "NAME"
    docker compose run --rm portman-dataserver python yahoo_add_securities.py --add ISIN SYMBOL "NAME" --apply
    docker compose up -d

Danach führt der Yahoo-Tagesabruf die neuen Wertpapiere wie die übrigen fort.

## API-Schlüssel auf der VM hinterlegen

Erzeuge auf der VM in /opt/portman-dataserver/src/.env eine Datei mit dem neu erstellten Alpha-Vantage-Schlüssel:

    ALPHA_VANTAGE_API_KEY=DEIN_NEUER_API_KEY
    EODHD_API_KEY=DEIN_EODHD_API_KEY
    LEEWAY_API_KEY=DEIN_LEEWAY_API_KEY
    SIFTING_API_KEY=DEIN_SIFTING_API_KEY
    FINNHUB_API_KEY=DEIN_FINNHUB_API_KEY
    NASDAQ_DATA_LINK_API_KEY=DEIN_NASDAQ_DATA_LINK_API_KEY
    DIVVYDIARY_ICAL_URL=DEIN_ICAL_FEED

Setze restriktive Dateirechte:

    chmod 600 /opt/portman-dataserver/src/.env

Den Schlüssel nicht in das Image, Compose-Manifest oder Repository schreiben.

## Update vom 25.12.2026: Depotbestand und Abrufschleifen

- Der Datenserver speichert keine Stückzahlen und Werte mehr. Portman schickt den Bestand mit der einzelnen X-Ray-Anfrage mit. Beim ersten Start wird die alte Datei `data/depotstand.json` auf die Wertpapierliste `data/depot_securities.json` (Kennung, Name, zuletzt gesehen; 90 Tage) verkürzt und gelöscht.
- **Reihenfolge:** zuerst Portman V10 auf PC und Portman-Server aktualisieren, danach den Datenserver. Ein älteres Portman zeigt sonst bei der X-Ray-Analyse einen Fehler; ein neues Portman arbeitet auch mit dem alten Datenserver.
- Ein unerwarteter Fehler beendet die Hintergrundabrufe nicht mehr. Ein einzelner Anbieterabruf wird nach drei Stunden abgebrochen, danach folgt der nächste Anbieter.

## Aktualisieren mit einem Befehl

Nach der einmaligen Einrichtung genügt auf dem Kursserver als `root`:

    kursserver-aktualisieren

Der Befehl holt den Stand von `main` mit einem eigenen Leseschlüssel von GitHub, baut den Container neu, startet ihn und wartet, bis der Kursserver antwortet. WinSCP und ein Kennwort für die Übertragung sind dafür nicht nötig.

- Geändert werden nur Programmdateien aus dem Repository. `.env`, `data/`, `logs/` und eigene Dateien bleiben unberührt. Von Hand geänderte Programmdateien, auch `compose.yaml`, werden ersetzt.
- Während des Bauens läuft der bisherige Container weiter. Schlägt ein Schritt fehl, setzt der Befehl das vorherige Programm wieder ein (`/opt/portman-dataserver/programm-vorher.tar.gz`).
- Bei Netzaussetzern versucht er es rund eine Minute lang erneut. Ohne GitHub ändert sich nichts.
- Hat sich nur Portman V10 geändert, wird nichts neu gebaut.

**Einmalig einrichten** (als `root` auf dem Kursserver):

    apt-get install -y git openssh-client
    install -d -m 700 /root/.ssh
    echo 'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl' >> /root/.ssh/known_hosts
    ssh-keygen -q -t ed25519 -N '' -C portman-kursserver -f /root/.ssh/portman_github
    cat /root/.ssh/portman_github.pub

Die angezeigte Zeile bei GitHub im Repository unter „Settings → Deploy keys“ eintragen, **ohne** Schreibrecht. Die Datei `portman_github` ohne `.pub` bleibt geheim auf dem Kursserver. Danach:

    git clone --filter=blob:none --sparse -c core.sshCommand="ssh -i /root/.ssh/portman_github -o IdentitiesOnly=yes" git@github.com:cbde72/Portman.git /opt/portman-dataserver/repo
    git -C /opt/portman-dataserver/repo sparse-checkout set portman-dataserver
    bash /opt/portman-dataserver/repo/portman-dataserver/scripts/aktualisieren.sh

## Tägliche Sicherung (29.12.2026)

Der Kursserver sichert einmal am Tag seine Kurs- und Zustandsdateien nach `data/sicherungen/kurse-JJJJ-MM-TT.tar.gz`. Er behält sieben Tage und dazu je Woche den neuesten Stand der letzten vier Wochen. Ist die neue Sicherung deutlich kleiner als die vorige, löscht er keine alte. Große Bestandslisten und Factsheets sind nicht enthalten. Die Seite „Prüfung“ zeigt die Sicherungen und bietet sie zum Herunterladen an.

Die Sicherung liegt auf derselben Festplatte. Gegen einen Defekt hilft nur eine Kopie an anderer Stelle, zum Beispiel die Sicherung der VM in Proxmox.

Zurückspielen (als `root`, im Ordner mit `compose.yaml`):

    docker compose stop
    tar -xzf data/sicherungen/kurse-JJJJ-MM-TT.tar.gz -C data
    docker compose start

## Neue Wertpapiere automatisch (29.12.2026)

Fragt Portman nach einer unbekannten ISIN oder steht sie in einem übermittelten Depotstand, sucht der Kursserver sie alle zwei Stunden bei Yahoo und nimmt sie mit ihrer Kurshistorie auf, höchstens zehn je Lauf. Ohne Treffer versucht er es nach 30 Tagen erneut. ISINs, die nie aufgenommen werden sollen, stehen in `portfolio_config.json` als Liste unter `auto_add_exclude`.

Für wikifolio-Zertifikate von Lang & Schwarz (ISIN beginnt mit `DE000LS9`) holt und liefert der Kursserver keine Kurse: Die Anbieter kennen sie nicht und nennen stattdessen die Aktie des Emittenten. Weitere Papiere mit falscher Zuordnung lassen sich unter `price_exclude` eintragen; bereits gespeicherte Kurse werden dann nicht mehr ausgegeben.

Positionslisten von ETFs holt der Kursserver direkt bei iShares, Amundi, Invesco, DWS und SPDR, sonst bei Rebalix. Erneuert werden alle bereits geladenen und angefragten Fonds, auch wenn `portfolio_config.json` fehlt. Swap-ETFs, zu denen der Anbieter nur den Sicherheitenkorb zeigt, bleiben ohne Liste.

## Start und Zugriff

    cd /opt/portman-dataserver/src
    docker compose -f compose.yaml up -d --build

Status und Fetcher-Protokoll:

    docker compose -f compose.yaml ps
    docker compose -f compose.yaml logs -f

Die Weboberfläche ist unter http://<VM-IP>:8765 erreichbar. Der Container veröffentlicht den Port auf allen Netzwerkschnittstellen der VM; er sollte nur im Heimnetz freigegeben und nicht ins öffentliche Internet weitergeleitet werden.

Die Oberfläche kann Yahoo Finance, Alpha Vantage, EODHD, Leeway, Finnhub, SiftingIO, Quandl/Nasdaq Data Link und Twelve Data sowie Tages-, Stunden-, Wochen- oder Monatskurse auswählen. Stundenkurse gibt es bei Twelve Data. Der EZB-Hintergrundabruf speichert tägliche Referenzkurse seit 1999. Das Online-Howto liegt unter `/howto`, der DivvyDiary-Kalender unter `/dividends`. Die lokale API stellt außerdem bereit:

- /api/securities?provider=yahoo
- /api/securities?provider=alpha_vantage
- /api/securities?provider=eodhd
- /api/securities?provider=leeway
- /api/securities?provider=finnhub
- /api/securities?provider=sifting
- /api/securities?provider=quandl
- /api/fx?currency=USD   (tägliche EZB-Referenzkurse, EUR als Basis)
- /api/dividends?provider=divvydiary
- /api/v1/dividends/outlook?isin=…   (DivvyDiary-Wertpapierseiten, Abruf „DivvyDiary Wertpapierseiten“ einmal täglich für die
  ISINs der Wertpapierliste, 3 s Abstand je Seite; Datei `data/divvydiary_symbols.json`; Portman V10 nutzt die bestätigten
  Termine für die Dividendenschätzung)
- /api/prices?isin=US0378331005&provider=alpha_vantage&interval=weekly
- /api/prices?isin=US0378331005&provider=eodhd&interval=daily
- /api/prices?isin=US0378331005&provider=leeway&interval=daily
- /api/actions?isin=US0378331005&provider=eodhd
- /api/live?isin=US0378331005&provider=eodhd
- /api/sentiment?isin=US0378331005&provider=eodhd
- /api/news?isin=US0378331005&provider=eodhd
- /api/news-word-weights?isin=US0378331005&provider=eodhd
- /api/actions?isin=US0378331005&provider=alpha_vantage

Der lokale Standardstart bleibt ohne Fetcher. Für einen VM-Start außerhalb von Docker kann der tägliche Abruf mit python src/server.py --host 0.0.0.0 --port 8765 --auto-fetch aktiviert werden; ALPHA_VANTAGE_API_KEY und PORTMAN_DATA_DIR müssen in der Prozessumgebung gesetzt sein.


## Tägliche Marktkapitalisierungen (20.12.2026)

Der Datenserver prüft im bestehenden sequenziellen Anbieterabruf alle zwei Stunden, ob für den Berliner Kalendertag bereits ein erfolgreicher Snapshot vorliegt. Der erste fällige Lauf aktualisiert alle bisher zugeordneten Wertpapiere und neue identifizierbare Fondspositionen. Die öffentliche globale Unternehmensliste wird einmal je Lauf geladen; bestehende Einzelprofilquellen werden ebenfalls aktualisiert. Fremdwährungen werden mit dem jüngsten verfügbaren EZB-USD/EUR-Kurs umgerechnet. Fehlgeschlagene oder nicht verfügbare Einzelwerte behalten ihren letzten vorhandenen Snapshot; es wird kein künstlicher neuer Wert gespeichert. Nach einem Gesamtfehler wird der Lauf bei der nächsten Prüfung wieder versucht.

Historie: `data/market_capitalizations.sqlite` im persistenten Docker-Volume. Je ISIN und Datum ein Datensatz, wiederholbare Aktualisierung desselben Tages und indexgestützte Stichtagsabfragen. Einmalige Migration: `docker compose exec portman-dataserver python market_cap_scheduler.py --migrate-only`. Manueller Tageslauf bei Bedarf: `docker compose exec portman-dataserver python market_cap_scheduler.py --force` (außerhalb laufender Anbieterabrufe).

## Historische Jahresendwerte (20.12.2026)

`docker exec portman-dataserver python market_cap_backfill.py` ergänzt eindeutig zugeordnete Jahresendwerte 2014–2025. Mit `--dry-run` lässt sich der Import ohne Speicherung prüfen. Das feste Archiv ist im Importskript verlinkt; Umrechnung mit dem zum historischen Jahresende verfügbaren EZB-Kurs. Vorhandene Stichtagswerte werden übersprungen; der automatische Tagesabruf bleibt bestehen.
