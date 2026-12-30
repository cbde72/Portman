# Prüfliste: Einzelheiten

Stand 26. Dezember 2026. Einzelpunkte zu den gebündelten Zeilen in [Offene Punkte](Offene-Punkte.html). Abgehakt wird nur dort. Maßgeblich bleibt [TASKS.md](TASKS.md).

## Server: übertragen, vergleichen, aufräumen, sichern

Punkt `server-abschliessen`

- **Daten zum Server übertragen (V10-404)** (`server-abgleich`, seit 25.12.2026): Im Container `portman-aktualisieren` ausführen, auf dem PC das Tray-Programm neu starten. Dann „Zum Server“ öffnen, Stände vergleichen und übertragen. Danach auf dem Server Datenrevision und Dashboard mit dem PC vergleichen.
- **Übertragung zum Server wiederholen (V10-411)** (`server-abgleich-neustart`, seit 26.12.2026): Im Container `portman-aktualisieren` ausführen, danach am PC noch einmal „Zum Server“ übertragen. Am Ende muss der Server denselben Stand melden.
- **Neues Aktualisierungsskript auf dem Server (V10-410)** (`server-aktualisierung-rueckkehr`, seit 26.12.2026): Im Container einmal `portman-aktualisieren` ausführen, danach `install -m 755 /opt/portman/repo/portman-v10/scripts/lxc/aktualisieren.sh /usr/local/sbin/portman-aktualisieren`. Ab dann erneuert sich das Skript selbst.
- **Server aufräumen (V10-412)** (`server-aufraeumen`, seit 26.12.2026): Im Container `portman-aktualisieren` zweimal nacheinander ausführen; der zweite Lauf richtet den neuen Befehl ein. Erst nach einer gelungenen Übertragung `portman-aufraeumen` starten, die Liste prüfen und mit `ja` bestätigen.
- **Portman auf Proxmox einrichten (V10-383)** (`proxmox-container`, seit 24.12.2026): Läuft seit 24.12.2026 im LXC. Noch zu tun: am Handy anmelden, Dashboard mit dem PC vergleichen, Sicherung in Proxmox einrichten und festlegen, ob künftig am PC oder im Container gebucht wird.

## Haushaltsbuch

Punkt `sicht-haushaltsbuch`

- **Haushaltsbuch einrichten und prüfen (V10-397)** (`haushaltsbuch`, seit 25.12.2026): Nach Tray-Neustart in der bisherigen Oberfläche „Auswertungen“ → „Haushaltsbuch“ öffnen (`/haushalt`): Konten unter „Einstellungen“ speichern, unter „Zuordnen“ die Vorschläge übernehmen und Umbuchungen bestätigen. Danach einen Monat mit dem Kontoauszug vergleichen.
- **Kreditkartenumsätze prüfen** (`miles-more-neues-profil`, seit 26.12.2026): Die 11 Abrechnungen sind im aktuellen Profil. Im Haushaltsbuch neue Kartenumsätze zuordnen; die Daten bei Bedarf zum Server übertragen.

## Dashboard

Punkt `sicht-dashboard`

- **Gewinn zum Vortag prüfen (V10-407)** (`gewinn-vortag`, seit 26.12.2026): Nach Tray-Neustart im Dashboard „Zum Vortag“ und bei „Top Mover“ den Reiter „Vortag“ ansehen, im Depotbestand die Spalte „Zum Vortag“ mit einem bekannten Wertpapier vergleichen.
- **Cash-Kachel: berechnete Zinsen (V10-373, V10-380)** (`cash-zinsen-berechnet`, seit 24.12.2026): Nach Tray-Neustart im Dashboard unter „Cash“ prüfen: „Zinsen pro Jahr“ = Stand × eingetragener Satz, „Zinsen pro Monat“ = ein Zwölftel davon.
- **Seite bleibt beim Anklicken stehen (V10-374)** (`seite-springt-nicht`, seit 24.12.2026): Im Dashboard und in der Analyse nach unten scrollen, Reiter, Zeitraum oder Depot wählen: Die Seite bleibt an derselben Stelle.
- **Anteil und Betrag in der Ringmitte (V10-377, V10-379)** (`ring-anteil-mitte`, seit 24.12.2026): Im Dashboard mit der Maus über den Ring fahren: Anteil, Betrag und Name stehen in der Mitte, außerhalb wieder der Gesamtwert.
- **Neue Kontenliste mit Zinssatz und Laufzeit (V10-368)** (`kontenliste-zinsen`, seit 24.12.2026): Nach Tray-Neustart Stammdaten → Konten & Depots öffnen, bei einem Festgeld „eintragen“ wählen, speichern und die Angabe im Dashboard unter „Cash“ prüfen.
- **Gewinnaufstellung in der Kachel „Rendite“ (V10-365)** (`gewinnaufstellung-rendite`, seit 24.12.2026): Nach Tray-Neustart im Dashboard Kursgewinn, Realisiert, Dividenden, Gebühren und Steuern je Depot mit den Angaben der Bank vergleichen; dazu „Gewinn seit …“ ausklappen.
- **Zinssatz und Laufzeit je Geldkonto (V10-363)** (`zinssatz-und-laufzeit`, seit 24.12.2026): Nach Tray-Neustart im Dashboard unter „Cash“ über „Zinssatz und Laufzeit eintragen“ ein Festgeld eintragen; Satz, Ende und Resttage prüfen.
- **Vergleich, Max. Drawdown und Sharpe Ratio (V10-356 bis V10-358)** (`vergleich-drawdown-sharpe`, seit 24.12.2026): Im Dashboard unter „Performance“ über „+“ einen Index, ein Wertpapier und ein Depot hinzufügen; Reiter „Max. Drawdown“ und den risikofreien Zins prüfen.
- **Dashboard: Cash-Bestand je Bank** (`dashboard-cash-bank-tooltip`, seit 21.12.2026): Portman im Tray neu starten, `/neu` öffnen, mit der Maus über Cash-Bestand fahren; Bankbeträge prüfen und den Bereich verlassen. Tooltip muss verschwinden.
- **Splitbereinigte Stichtagskurse** (`split-kursfortschreibung`, seit 23.12.2026): Nach Neustart Einjahresansicht im Dashboard und Bestandsbewertung vor und nach einem Split vergleichen. Historischer Belegkurs wird auf die spätere Stückbasis umgerechnet. [Dokumentation](TASKS.md).
- **Dashboard-Zeitraumauswahl** (`dashboard-zeitraumauswahl`, seit 23.12.2026): Unter `/neu` rechts unter Gesamtvermögen verfügbare Zeiträume und Von/Bis-Auswahl prüfen. Wertentwicklung, Performance, Kapitalbasis und Rendite vergleichen. [Dokumentation](TASKS.md).
- **Dashboard-Performance-Auswahl** (`dashboard-performance-auswahl`, seit 23.12.2026): Unter `/neu` in der Performance-Kachel Rendite und TTWROR jeweils mit und ohne Erträge und realisierte Kurserfolge auswählen. Diagramm, Kennzahl und Stichtagsnavigation prüfen. [Dokumentation](TASKS.md).
- **Dashboard-Cash- und Vermögensverlauf** (`dashboard-cash-vermoegensverlauf`, seit 23.12.2026): Unter `/neu` in Wertentwicklung Cash-Bestand und Gesamtvermögen auswählen, Zeitspanne ändern und den letzten Wert mit den Kopfkennzahlen vergleichen. Zudem Allokations- und Top-Mover-Reiter ohne Scrollsprung umschalten. [Dokumentation](TASKS.md).
- **Dashboard-Kompaktübersicht** (`dashboard-kompaktuebersicht`, seit 23.12.2026): Unter `/neu` die Allokation (Portfolios/Anlageklassen), letzten Aktivitäten und Top-Mover (Gewinner/Verlierer) mit Stichtag und Depotauswahl prüfen. [Dokumentation](TASKS.md).
- **Dashboard-Kachel Rendite** (`dashboard-kachel-rendite`, seit 20.12.2026): Nach Neustart über das Tray `/neu` öffnen: Kachel „Rendite“ mit Portfoliowert, Anfangswert, Kapitalfluss, Wertzuwachs, IZF, TTWROR und TTWROR p. a. seit dem genannten Datum sowie Wertzuwachs und TTWROR je Jahr ab 2015. Werte mit den Reitern Kapital und Rendite vergleichen; auch je Depot prüfen. IZF rechnet Kapitalflüsse zur Monatsmitte (Näherung).
- **Rendite bei Kapitalmaßnahmen** (`rendite-kapitalmassnahmen`, seit 20.12.2026): Nach Neustart über das Tray `/neu`: In der Kachel „Rendite“ haben 2017, 2018, 2020 und 2021 jetzt TTWROR und Wertzuwachs; der Zeitraum der Kennzahlen beginnt dadurch früher. Abspaltung, Bezugsrechte, Umtausch und Fusion zählen ohne Kapitalfluss; Umtausch und Fusion gehen wertneutral vom alten ins neue Papier über. Ohne frischen Kurs am Monatsende zählt jetzt der Kurs bis 7 Tage danach (comdirect-Auszüge zum Monatsersten). Deka-Rücknahmepreise bis 2017 sind eingespielt (Quelle `deka:ruecknahmepreis`): 2014–2016 haben jetzt einen TTWROR. Ein- und Auslieferungen ohne Kurs davor zählen mit dem ersten Kurs bis 7 Tage danach (Linde 2016: ING-Depotbewertung). Einlieferungen, die die Stücke zu bereits gezählten Barkäufen ohne Stückzahl liefern (comdirect-Sparpläne 2015), zählen im Reiter Kapital nicht noch einmal als Zufluss.

## Depotbestand und Kurse

Punkt `sicht-bestand`

- **comdirect-Kaufwerte (Altbestand)** (`comdirect-altbestand-kaufwerte`, seit 19.12.2026): Nach Neustart den Bestand des comdirect-Depots öffnen: Alle Positionen zeigen einen Kaufwert. In den Buchungen stehen 10 Eröffnungen zum 01.12.2015 und 9 Einlieferungen „Kauf ohne Beleg“; die vier Fonds-Fusionen sind neu gebucht. Siehe [TASKS.md](TASKS.md#comdirect-altbestand-und-käufe-ohne-beleg-19-dezember-2026).
- **ING-Depot: Steuer, Kaufwerte, Gewinne** (`ing-depot-abgleich`, seit 19.12.2026): Webserver über das Tray neu starten. Unter `/neu/steuern?ansicht=belege` den ING-Steuerbezug für 2022–2025 öffnen: Steuer laut Portman = laut Bank, ohne Prüfhinweis. Den ING-Depotbestand öffnen: Alle Positionen zeigen einen Kaufwert. Die Verkäufe zeigen ein realisiertes Ergebnis. Das neue Konto „ING Sparvertrag …“ ist nach der Rückzahlung bei 0. Die Portfolioanalyse öffnet ohne Fehler. Siehe [TASKS.md, ING-Depot 19.12.2026](TASKS.md).
- **Deka und FNZ: Belege vollständig** (`deka-fnz-belege`, seit 19.12.2026): Webserver neu starten. Im Deka-Depot: Berichte ab 2013, Sparplankäufe 2013/2014, Eröffnung Altbestand zum 31.12.2012, Kaufwert gleich dem Einstand laut Deka-Webseite, Steuerjahre ohne Prüfhinweis. Im FNZ-Depot: Kaufwert vorhanden, zwei Eröffnungen zum 30.09.2021 mit Herkunft „Ausführliche Depotinformationen“, Verkäufe mit Ergebnis, Steuerjahre ohne Prüfhinweis. In `/neu/bestand` zeigen Kaufwerte höchstens zwei Nachkommastellen (z. B. Daimler Truck, Mercedes-Benz). Siehe [TASKS.md, Deka und FNZ 19.12.2026](TASKS.md).
- **Aktuelle Yahoo-Kurse im Depotbestand** (`yahoo-online-depot`, seit 21.12.2026): Portman im Tray neu starten, heutigen Depotbestand öffnen, „Aktuelle Kurse abrufen“ klicken. Kursquelle und Uhrzeit sowie Depotwert und Gewichte prüfen. Einen früheren Stichtag öffnen und Schlusskurse vergleichen.
- **AriDeka-Einstand aus Deka-Webseite** (`arideka-einstand-korrigiert`, seit 21.12.2026): Nach Tray-Neustart in `/neu/bestand` (Deka Depot) AriDeka prüfen: Kaufwert = Gesamtbestand minus Gewinn laut Deka-Webseite, Einstandskurs = Kaufwert ÷ Anteile. G/V weicht nur durch den Kursstand ab. Details TASKS.md, Nachtrag 21.12.2026.
- **Berechnete Kurswerte in „Depots“** (`depots-kurswert-berechnet`, seit 21.12.2026): Nach Tray-Neustart `/depots` öffnen: Depots ohne Finanzreport (z. B. Krypto) zeigen Kurs, Kurswert („berechnet“) und G/V; Kopfzeile und „Summen je Währung“ zählen sie mit („davon N berechnet“). Summen mit `/neu/bestand` vergleichen.
- **Kurswert auf der alten Kontoseite** (`kontoseite-kurswert`, seit 21.12.2026): Nach Tray-Neustart ein Depot unter `/accounts/…` öffnen, „Depotbestand laut Bank und Fortschreibung“ aufklappen: Spalten Kurs (Kursdatum · Quelle) und Kurswert je Position, unten „Kurswert gesamt“. Summe mit „Depotbestand“ in `/neu/bestand` vergleichen (muss gleich sein).
- **Finanzreport als Ersatzwert** (`depot-fifo-report-ersatz`, seit 22.12.2026): Nach Neustart in `/neu/bestand` Kaufwert, Reportdatum und Wertentwicklung der gekennzeichneten Positionen prüfen. [Dokumentation](TASKS.md).

## Portfolioanalyse und Optimierung

Punkt `sicht-analyse`

- **Analyse: neue Kennzahlen und Darstellung (V10-387)** (`analyse-darstellung-kennzahlen`, seit 24.12.2026): Nach Tray-Neustart unter „Portfolioanalyse“ prüfen: Gewichtung (größte Positionen), Ist & Soll → Anlageklassen („Ist-Gewichte eintragen“, Summe), Steuern (unrealisierter Gewinn, Sortierung, Tranchen beim Aufklappen), Rendite (Lesbarkeit).
- **Wertpapierseite und Rendite je Wertpapier prüfen (V10-399, V10-401, V10-402)** (`wertpapierseite`, seit 25.12.2026): Nach Tray-Neustart „Portfolioanalyse → Wertpapiere“ öffnen, ein Wertpapier anklicken: Gewinn, Dividenden und Zeitraum mit den eigenen Unterlagen vergleichen, Kursverlauf „Alles“ und die Durchschnitte ansehen.
- **Kursmarken prüfen (V10-400)** (`kursmarken`, seit 25.12.2026): Auf einer Wertpapierseite eine Kursmarke knapp über dem aktuellen Kurs als untere Grenze speichern: Der Hinweis erscheint unter „Portfolioanalyse → Überblick“ und zählt im Dashboard. Danach die Marke wieder leeren.
- **Analyse: Reiter „Korrelation“ (V10-393)** (`korrelation-alle`, seit 25.12.2026): Nach Tray-Neustart unter „Portfolioanalyse → Korrelation“ zwischen 1 und 3 Jahren wechseln, ein einzelnes Depot wählen und zwei ähnliche Fonds vergleichen.
- **Analyse: eigene Regeln (V10-390)** (`analyse-ist-stand`, seit 24.12.2026): Nach Tray-Neustart unter „Portfolioanalyse → Ist & Soll“ Ziele je Anlageklasse eintragen, dann unter „Eigene Regeln je Wertpapier“ deine Regeln speichern. Einordnung und Begründung mit einem bekannten Wertpapier vergleichen, eine Zeile aufklappen und einen Betrag unter „Betrag verteilen“ eingeben.
- **Rebalancing und Kosten & Steuern (V10-359, V10-360)** (`rebalancing-kosten-steuern`, seit 24.12.2026): In der Portfolioanalyse Zielgewichte eintragen; einen Verkauf simulieren und die geschätzte Steuer mit einer Bankabrechnung vergleichen.
- **Rendite im Split-Monat** (`rendite-reiner-split`, seit 18.12.2026): Nach Neustart des Webservers `/neu/analyse?tab=rendite` mit einem Depot öffnen, in dem ein Aktiensplit gebucht ist: Der Split-Monat ist ohne Sternchen (vollständig) und das Wertpapier fehlt nicht mehr im Teilbestand. Siehe [TASKS.md](TASKS.md#reiner-split-in-der-rendite-18-dezember-2026).
- **Vorabpauschale und Veräußerungsgewinn** (`vorabpauschale-und-veraeusserungsgewinn`, seit 14.12.2026): Umgesetzt (V10-385). Dein Schritt: Nach Tray-Neustart unter „Portfolioanalyse → Steuern“ einen Fonds aufklappen: Spalte „Vorabpauschalen“, Steuer entsprechend niedriger, fehlende Jahre genannt. Unabhängige Prüfung offen. Deka-Wiederanlagen ohne Bruttobetrag bleiben unbekannt.
- **Optimierung: Depotauswahl und Zusatzfunktionen (V10-395)** (`optimierung-depots`, seit 25.12.2026): Nach Tray-Neustart unter „Optimierung“ ein Depot ankreuzen und die Wertpapierliste mit dem Depot vergleichen. Zeitraum ändern, Seite verlassen und wieder öffnen: Die Eingaben müssen erhalten sein. Einmal rechnen und Umschichtungsplan und Praxistest ansehen.
- **Portfoliooptimierung – Übersicht und Erläuterungen** (`optimierung-ergebnisstruktur`, seit 22.12.2026): Portman neu starten, `/neu/optimierung` öffnen und Einzel- sowie Vergleichsrechnung ausführen. Kennzahlen, Zielwerttabelle und aufklappbare Diagrammgruppen prüfen. Siehe [TASKS.md](TASKS.md#übersichtliche-portfoliooptimierung-22122026).

## Gewichtung und X-Ray

Punkt `sicht-gewichtung`

- **Gewichtung: X-Ray (Schalter, V10-391)** (`gewichtung-xray`, seit 20.12.2026): Portman im Tray neu starten und „Portfolioanalyse → Gewichtung“ öffnen. X-Ray aus- und einschalten und die Anteile bei Sektor und Region vergleichen. Bei eingeschaltetem X-Ray die 25 größten Positionen mit der kombinierten Ansicht des Datenservers vergleichen und einzelne Zeilen aufklappen. Fondsbeiträge, Direktbestand, Berichtsstand und 25 Einzelpositionen im Ring prüfen.
- **Gewichtung: Sektor** (`gewichtung-sektor`, seit 20.12.2026): Portman im Tray neu starten und `/neu/analyse?tab=gewichtung&dim=sektor&date=20.12.2026` öffnen. Alle Sektoren einschließlich nicht zugeordneter Werte und die aufklappbaren Unternehmen mit ihren Depotanteilen prüfen.
- **Gewichtung: Branche** (`gewichtung-branche`, seit 20.12.2026): Portman im Tray neu starten, `/neu/analyse?tab=gewichtung&dim=branche&date=20.12.2026` öffnen und einzelne Branchengruppen aufklappen. Unternehmensgewichte, Quellenklassifikation und nicht zugeordnete Anteile prüfen.
- **Gewichtung: Region** (`gewichtung-region`, seit 20.12.2026): Portman im Tray neu starten, `/neu/analyse?tab=gewichtung&dim=region&date=20.12.2026` öffnen. Sieben Gruppen einschließlich nicht zugeordneter Werte prüfen; Region öffnen und Länder, Unternehmen, Gewichtungen und Quellen vergleichen.
- **Gewichtung: Land** (`gewichtung-land`, seit 20.12.2026): Portman im Tray neu starten, `/neu/analyse?tab=gewichtung&dim=land&date=20.12.2026` öffnen. Die 25 größten Länder im Ring sowie sonstige und nicht zugeordnete Anteile prüfen. Länder aufklappen und Einzelpositionen mit Depotgewichten vergleichen.
- **Gewichtung: Unternehmensgröße** (`gewichtung-groesse`, seit 20.12.2026): Portman im Tray neu starten, `/neu/analyse?tab=gewichtung&dim=groesse&date=20.12.2026` öffnen. Größenklassen und aufklappbare Unternehmen mit Marktkapitalisierung, Datenstand und Depotgewicht prüfen. Historische Stichtage 31.12.2015, 30.06.2020 und 31.12.2025 vergleichen; der Datenstand der verfügbaren historischen Jahresendwerte wird an jeder Position ausgewiesen.
- **Gewichtung: historische Fondsbestände** (`historische-fondsbestande`, seit 20.12.2026): Portman im Tray neu starten. X-Ray und weitere Gewichtungen am 31.12.2025 und 31.12.2023 öffnen. Berichtsstände der aufgelösten Fonds und Hinweise zu fehlenden Beständen prüfen.

## Steuern

Punkt `sicht-steuern`

- **Jahressummen laut Portman** (`jahressummen-laut-portman`, seit 20.12.2026): Nach Neustart über das Tray: `/neu/steuern?ansicht=belege` ohne gewählten Steuerbezug, mehrere Jahre durchblättern. Erwartet: jede Bankkarte hat die Spalte „laut Portman“; Jahre ohne Bescheinigung zeigen je Steuerbezug eine Karte „keine Bescheinigung der Bank“ nur mit Portman-Werten; Renault je Kundennummer abgeglichen; Kapitalerträge aus brutto gebuchten Zinsgutschriften abgeleitet (2020, 2021, 2023, 2024 ohne Abweichung; 2022 wegen Steuererstattung „–“, ein Kunde 2025 weicht ab).
- **Jahressummen je Bank und Jahr** (`jahressummen-je-bank-jahr`, seit 19.12.2026): Je Steuerbezug und Jahr: Abschnitt „Jahressummen laut Bank“. Erwartet: Baader, ING, FNZ 2022–2025 ohne Abweichung; comdirect mit Chip „erklärt“ bei Topfänderungen ohne Steuermitteilung; jede „–“-Zeile mit Grund. PR #122.
- **Jahressummen laut Bank** (`jahressummen-laut-bank`, seit 14.12.2026): Renault, Bank of Scotland, pbb und comdirect auf der Seite „Steuern“ unter „Belege & Abgleich“; Kennung „Kundennummer“ in der Kontenmaske.
- **Jahressummen: Zeile 7, 8 und 40 laut Portman** (`jahressummen-zeile-7-8-40-portman`, seit 18.12.2026): Nach Neustart des Webservers `/neu/steuern?ansicht=belege` mit einem Steuerbezug öffnen, „Jahressummen laut Bank“ aufklappen: Kapitalerträge, Aktiengewinne und angerechnete Quellensteuer haben einen Wert „laut Portman“. Siehe [TASKS.md](TASKS.md#jahressummen-laut-bank-zeile-7-8-und-40-laut-portman-18-dezember-2026).
- **Quellensteuertopf im Bankabgleich** (`neu-quellensteuertopf-bankabgleich`, seit 18.12.2026): Nach Neustart des Webservers `/neu/steuern?ansicht=belege` mit einem Steuerbezug ohne Jahresstände öffnen: „Abgleich mit der Bank“ nennt die geprüften Stände des Quellensteuertopfs statt „keine Jahresstände“. Siehe [TASKS.md](TASKS.md#quellensteuertopf-im-abgleich-mit-der-bank-18-dezember-2026).
- **Zeitversatz in der neuen Steueransicht** (`neu-verlusttopf-zeitversatz`, seit 18.12.2026): Nach Neustart des Webservers `/neu/steuern?ansicht=toepfe` mit einem Steuerbezug und einem Jahr mit späterem Steuerausgleich öffnen, unter den Verlusttöpfen „Belegte Bankstände und Abgleichsverlauf“ aufklappen: Die Stichtagsdifferenz steht als „Zeitversatz“ mit Link auf den Ausgleichsbeleg. Siehe [V10-339](TASKS.md#belegter-zeitversatz-bei-der-verlustverrechnung).
- **Verlusttöpfe je Bank** (`steuer-verlusttopf-abgleich`, seit 16.12.2026): Unter „Einstellungen je Geldinstitut“ den Schalter für eine Bank prüfen. Unter „Bankstände“ Quellensteuertopf, 15/10/4-Berechnung und Abgleich mit dem Beleg ansehen; außerdem Tagesfolge bei comdirect und ING, FNZ-Übereinstimmung und Zeitversatzbeleg prüfen. Siehe [TASKS.md](TASKS.md#verrechnungstoepfe-je-geldinstitut-fuehren) sowie [V10-340](TASKS.md#belegfolgen-und-steuerbasen-für-comdirect-ing-und-fnz-15-dezember-2026).
- **Steuermitteilungen ohne Ertragsbuchung** (`comdirect-steuermitteilungen-ohne-ertrag`, seit 19.12.2026): Nach Neustart und Nachauswertung `/neu/steuern?ansicht=belege` mit dem comdirect-Steuerbezug öffnen und „Jahressummen laut Bank“ aufklappen: Ein Jahr mit fiktivem Fondsverkauf stimmt in Zeile 7 und bei KapESt/Soli; ein Jahr mit Storno ohne Ursprungsbeleg zeigt „unbekannt“. Siehe [TASKS.md](TASKS.md#steuermitteilungen-ohne-eigene-ertragsbuchung-19-dezember-2026).
- **ING-Zusatzbelege** (`ing-verlustverrechnung-zusatzbelege`, seit 16.12.2026): Den Zusatzbeleg in der Importübersicht als Information prüfen. Unter `/neu/steuern?ansicht=toepfe&jahr=2022` den allgemeinen ING-Verlusttopf mit der Bankreferenz vergleichen. Siehe [TASKS.md](TASKS.md#ing-zusatzbelege-zur-verlustverrechnung-und-steuerverprobung).
- **Valuta und Topfstände nachtragen** (`verkaufsbelege-verlusttopf-nachauswertung`, seit 15.12.2026): Mit aktualisiertem Parser die Nachauswertung unter „Importe“ starten und bei Baader und ING die Bankstände prüfen. Siehe [TASKS.md](TASKS.md#verlusttopfstände-und-valuta-aus-verkaufsabrechnungen-nachtragen).
- **Deka-Kirchensteuer** (`deka-kirchensteuer`, seit 13.12.2026): Auf der Seite „Steuern“ unter „Belege & Abgleich“.
- **Deka D5** (`deka-d5`, seit 14.12.2026): Ertragsausschüttung/Kauf aus Ertrag auf der Seite „Steuern“ (Deka 2024/2025).
- **Renault-Steuerzeilen** (`renault-steuerzeilen`, seit 14.12.2026): KapESt/Soli in der Steuerübersicht nach der Nachauswertung.
- **P8 comdirect DIV.CASH** (`p8-comdirect-div-cash`, seit 16.12.2026): In der Steuerjahresansicht die getrennten Emittenten-KapESt/Soli prüfen und sicherstellen, dass sie nicht in die comdirect-Jahressummen für KapESt/Soli eingehen. Siehe P8 in [TASKS.md](TASKS.md#bankdokumente-ordnerprufung-14122026).

## Import

Punkt `sicht-import`

- **Neue Seite „Import“ (V10-389)** (`import-seite`, seit 24.12.2026): Nach Tray-Neustart links „Import“ öffnen: einen neuen und einen schon gebuchten Beleg in das Feld ziehen und die Ergebnisse vergleichen, unter „Zu klären“ einen Fall entscheiden, unter „Verlauf“ einen Import suchen.
- **Importseite: Zu prüfen, Verlauf, Nachauswertung** (`importseite-v10-348`, seit 17.12.2026): Auf `/imports?view=imports` einen offenen Import prüfen, „Alle offenen Importe löschen“ und die Bestätigung ansehen; im Verlauf die drei Statusknöpfe verwenden, „Alle übernommenen Importe zurücknehmen“ sowie „Alle inaktiven Importe löschen“ öffnen. Einen gespeicherten Beleg für die Nachauswertung auswählen und über „Nach Ordnern“ einen Originalbeleg öffnen. Siehe [V10-348](TASKS.md#importseite-mit-prufung-verlauf-und-nachauswertung-16-dezember-2026).
- **Baader-Monatsauszüge mit Storno** (`baader-monatsauszuege-storno-v10-349`, seit 17.12.2026): Nach Neustart des Webservers die zwei gesperrten Monatsauszüge (April 2024, September 2025) erneut einlesen und übernehmen; danach dürfen unter „Belege“ keine offenen Baader-Abrechnungen bleiben. Siehe [V10-349](TASKS.md).
- **Depotbestand vor dem ersten Report** (`depotbestand-vor-erstem-report-v10-350`, seit 17.12.2026): Nach Neustart „Bestandsneuaufbau“ ausführen, dann `/depot-bestand?date=2023-09-17`: BYD mit Stückzahl und Kaufkurs; Apple bleibt unbekannt (Kaufabrechnung fehlt). Danach die drei Baader-Stornobelege neu einlesen und je „Storno zuordnen“. Siehe [V10-350](TASKS.md).
- **Automatischer Verzeichnisimport** (`v10-234-ordnerimport`, seit 17.12.2026): Alle genannten Fälle sind jetzt automatisch getestet (V10-386). Dein Schritt: Im Browser mit einem getrennten Testprofil einmal ein kleines Verzeichnis einlesen und das Ablehnungsprotokoll ansehen (V10-234).

## Onlineabruf

Punkt `sicht-onlineabruf`

- **Neue Aufteilung der Seite „Onlineabruf“ (V10-366)** (`onlineabruf-darstellung`, seit 24.12.2026): Nach Tray-Neustart Marktdaten → Onlineabruf öffnen, Bank wechseln, Zugangsdaten aufklappen und beim nächsten Abruf die Ergebnisse ansehen.
- **Onlineabruf mit Startdatum je Konto und Saldoabgleich** (`onlineabruf-saldoabgleich`, seit 24.12.2026): Nach Tray-Neustart ING abrufen („Startdatum je Konto automatisch wählen“ angehakt, gegebenenfalls TAN). Erwartet: fehlende Umsätze der Extra-Konten werden nachgeholt; stimmt ein Saldo danach nicht, erscheint eine Warnung mit der Differenz.
- **Online-Depotbestand erneut übernehmen (V10-369)** (`online-depotbestand-nullen`, seit 24.12.2026): Nach Tray-Neustart den Onlineabruf wiederholen und den Depotbestand übernehmen; die Meldung „Unerwarteter Fehler“ darf nicht mehr erscheinen.
- **Bankzugang auf dem Server speichern (V10-406)** (`server-bankzugang`, seit 25.12.2026): Auf dem Server im Onlineabruf einen Zugang speichern, Portman neu starten und prüfen, dass er noch hinterlegt ist und der Abruf ohne erneute PIN-Eingabe startet.

## Oberfläche und Navigation

Punkt `sicht-oberflaeche`

- **Einheitliche Darstellung unter /neu** (`neu-einheitliche-darstellung`, seit 23.12.2026): Nach Neustart Schriftgröße, Dichte, Navigation und Farbschema unter `/neu/einstellungen` ändern; auf Depot, Analyse und Hintergrundseite prüfen. Im Dashboard den Zeitraumwähler mit „Seit Kauf“ in der obersten Filterzeile prüfen; er muss ohne eigenen Scrollbalken über die Dashboard-Kacheln aufklappen. Im Depotbestand bei breitem und schmalem Fenster kompakte Such- und Kursabrufknöpfe sowie Umbruch ohne horizontalen Scrollbalken prüfen. Siehe TASKS.md, „Einheitliche Oberflächenbasis und Darstellungseinstellungen“.
- **Bankenseite wieder im neuen Layout** (`banken-layout-reparatur`, seit 21.12.2026): Portman im Tray neu starten, Banken in der Seitennavigation öffnen und Bankzeilen sowie Stichtagsnavigation prüfen.
- **Bisherige Oberfläche kompakter** (`klassische-navigation-kompakt`, seit 22.12.2026): Portman im Tray neu starten und `/` öffnen. Acht Hauptbereiche, die Reiter, den Stichtagswechsel und die einklappbaren Kontostände prüfen.
- **Übersicht: Konten ohne erfassten Stand** (`uebersicht-konten-ohne-stand`, seit 21.12.2026): Portman im Tray neu starten und `/overview` öffnen. Aktive Konten ohne gespeicherten Stand müssen mit Bankname und „Unbekannt“ sichtbar sein. Deaktivierte Konten sind ausgeblendet.
- **Sortierbare Listen prüfen (V10-409)** (`listen-sortieren`, seit 26.12.2026): Nach Tray-Neustart in Dashboard, Banken und Portfolioanalyse auf Spaltenköpfe klicken: erst aufsteigend, dann absteigend, beim dritten Klick wieder die ursprüngliche Reihenfolge.
- **Dokumentation: Links und Aufgabenliste (V10-381, V10-382)** (`doku-links-sortierung`, seit 24.12.2026): Nach Tray-Neustart unter Dokumentation „Dataserver-Kursabruf“ öffnen und die Links anklicken. `TASKS.md` zeigt Offenes nach Datum, Abgeschlossenes darunter.

## Vorberechnung im Hintergrund

Punkt `sicht-vorberechnung`

- **Dashboard und Analyse ohne Neuberechnung** (`dashboard-analyse-rechenstand`, seit 20.12.2026): Gewichtung, Vermögen je Bank, Performance-Map und Buchungszähler liegen seit 20.12.2026 im Rechenstand und werden im Hintergrund vorberechnet. Nach Neustart über das Tray und abgeschlossener Vorberechnung `/neu` und alle Reiter unter `/neu/analyse` zweimal öffnen: Der zweite Aufruf erscheint ohne spürbare Wartezeit; nach „Kurse abrufen“ oder einem Import wird einmal neu gerechnet.
- **Selektive Vorberechnung** (`selektive-vorberechnung`, seit 22.12.2026): Portman im Tray neu starten. Nach dem ersten vollständigen Lauf einen Kursabruf und eine Buchungsänderung ausführen; unter `/neu/hintergrund` die neu berechneten und übernommenen Ergebnisse prüfen. Siehe [Messung](TASKS.md#selektive-vorberechnung-nach-betroffenen-ansichten-und-depots-22122026).
- **Historische Vorberechnung und Einzeldauer** (`historische-vorberechnung`, seit 22.12.2026): Portman im Tray neu starten. Unter `/neu/hintergrund` historische Fortschrittsanzeige und aufgeklappte Einzeldetails eines neuen Rechenlaufs prüfen. Historische Monatsenden werden im Leerlauf vorbereitet; Pause und Fortsetzen testen.

## Import, Buchungen und Dubletten

Punkt `paket-import-dubletten`

- **Vereinfachter Import (V10-389)** (`pruefung-v10-389`, seit 24.12.2026): Neu eingelesene Vorschauen mit übernommenen Entscheidungen (`import_renewal.py`), Sammelentscheidungen (`web/easy_import.py`) und den gefilterten Saldenkettenabgleich (`import_workflow.py`) unabhängig prüfen.
- **Vorhandene Buchungen automatisch ignorieren (V10-355)** (`pruefung-dublette-automatisch-ignorieren`, seit 24.12.2026): Dublettenregel, mehrere gleiche Zeilen je Beleg, Teilübernahme beim Onlineabruf und Rücknahme unabhängig prüfen.
- **Ertragsbeleg erneut verknüpft (V10-352)** (`pruefung-dividende-doppelt`, seit 24.12.2026): Datumsangleichung, Konfliktfall, Rücknahme und Bestandsindex unabhängig prüfen.
- **Manuelle Geldbuchung (V10-351)** (`pruefung-manuelle-geldbuchung`, seit 21.12.2026): Buchungslogik, Wiederholungsschutz, Rücknahme und Bestandsindex unabhängig prüfen.
- **PR #94** (`pr-94`, seit 13.12.2026): Deka-Belege und Dokument-Sortierer.
- **PR #95** (`pr-95`, seit 13.12.2026): Kein Nachtrag bei Zahlungsbetrag 0.
- **Deka-Sparplankäufe im Kern (D6)** (`pruefung-deka-sparplan-kern`, seit 19.12.2026): Käufe aus dem Deka-Jahresbericht ohne Geldposition, Einstand = gedruckter Betrag, Dublettenschutz über Depot/Fonds/Stück/Tag. Unabhängig prüfen: Buchungslogik, Dubletten, Rücknahme, Bestandsindex.
- **PR #106 / #107** (`pr-106-107`, seit 14.12.2026): comdirect-Jahressummen, Fusionsspitze, Deka-Sparplan; Bank of Scotland und pbb direkt (Buchungslogik, Festgeld-Umbuchung).
- **PR #108** (`pr-108`, seit 14.12.2026): Miles & More Kreditkarte.
- **V10-349 Storno-Gegenbuchung** (`v10-349-storno-gegenbuchung`, seit 17.12.2026): Ausnahme vom Referenzwiderspruch für Auszugsbuchungen mit Gegenbetrag an anderem Tag (Dublettenlogik). Siehe [V10-349](TASKS.md).

## Bestand und Rendite

Punkt `paket-bestand-rendite`

- **Prüfung vom 30.12.2026 (V10-473)**: Vier hohe und acht mittlere Befunde sind korrigiert. Offen ist die unabhängige Nachprüfung der Korrekturen: Migration 0078 (Trigger, Neuaufbau), `_outflows_shown_earlier` und Reportende im Index, `sale_consumption`, Sperre der Eröffnung, `_first_report_inflows`, Kapitalbasis kurzer Monate. Ungeprüft: Bezugsrechte im Einzelnen, Prozentnotierungen, Kurszwischenspeicher.

- **Rendite bei Kapitalmaßnahmen** (`pruefung-rendite-kapitalmassnahmen`, seit 20.12.2026): Monatsrendite: Umtausch/Fusion/Abspaltung als wertneutrale Einheit, Bezugsrechte ohne Gewicht, neu gekaufte Papiere ohne Endwert mit dem Kaufbetrag gewichtet, Lieferung zu Barkäufen ohne zweiten Zufluss, Übernahme unveränderter Monate nach protokollierten Änderungen (Kursabstand 8 Tage; unprotokollierte Revision oder entfernter Vorgang → volle Rechnung), gemeinsam genutzte Vorgänge und Depotbestände je Zeitraum für Fondsgebühren und Brücke über alle Depotauswahlen (Vorgangsbündel einmal je Datenstand für alle Vorgänge, je Zeitraum nur die Kennungen), Abspaltungsart `capital_spin_off`, Monatswert ohne frischen Kurs mit dem Kurs bis 7 Tage nach Monatsende (`performance_bridge.py`, `domain/performance.py`).
- **V10-350 Anker erster Report** (`v10-350-anker-erster-report`, seit 17.12.2026): Bestandsindex vor dem ersten Report aus Buchungen, wenn sie den Report genau ergeben. Siehe [V10-350](TASKS.md).
- **Reiner Split in der Rendite** (`rendite-reiner-split-pruefung`, seit 18.12.2026): FIFO skaliert bei einem reinen Split die Lots; Mengenabgleich zählt die Stückänderung mit (`performance_bridge.py`, `domain/performance.py`). Unabhängigen Blick auf Abgrenzung zu Abspaltung/Umtausch und auf die FIFO-Basis.
- **EUR-Umrechnung der Belegkurse** (`pruefung-belegkurs-eur-umrechnung`, seit 20.12.2026): Depotauszugs- und Abrechnungskurse in Fremdwährung werden mit dem gespeicherten EZB-Kurs (höchstens sieben Tage alt) in EUR bewertet (`SQLiteStore._quote_in_euro`); „Kurse abrufen“ holt fehlende Kurse über `/api/v1/fx`. Wirkt auf Bestand, Rendite und Dashboard. Unabhängig prüfen: Umrechnungsrichtung, Vorrang vor dem EUR-Kurswert des Auszugs, Folgen für Kaufwert und G/V.
- **Historische Depotberichte als Anker** (`pruefung-historische-depotberichte`, seit 20.12.2026): 55 CSV-Depotberichte (ING 2015–2020, comdirect 28.12.2015) über den normalen Import übernommen; sie setzen neue Anker im Bestandsindex, u. a. für die geschätzten „Kauf ohne Beleg“-Einlieferungen und die comdirect-Sparplanlastschriften ohne Stückzahl (Dez. 2015). Unabhängig prüfen: Bestandsindex, Abgleich mit den Einlieferungen, Folgen für Rendite.

## Steuern

Punkt `paket-steuern`

- **Steuermitteilungen ohne Ertragsbuchung** (`pruefung-steuermitteilungen-ohne-ertrag`, seit 19.12.2026): Migrationen 0076/0077 und Zählung in den Steuersummen (Storno-Zuordnung, Dubletten, Vorabpauschalen-Filter, Depotregel der Steuerkorrektur) unabhängig prüfen.
- **PR #104** (`pr-104`, seit 14.12.2026): Korrekturen M1–M4/N2 selbst (unabhängiger Blick auf die Korrektur).
- **PR #109** (`pr-109`, seit 14.12.2026): FNZ-Bruttoertrag als gross_income.
- **PR #121** (`pr-121`, seit 19.12.2026): Steuer 0 aus belegter Deckung (Parser 0.70.0), BoS-Zinssteuer bei halbem Cent, Währungskorrektur in der Nachauswertung (`_reparse_add_tax_components`), FNZ-Kurs vom Beleg (`_convert_with_printed_rate`, Parser 0.70.1/0.70.2), Abfragepläne Steuer-Reiter. Unabhängig prüfen: Rundungsregel, Schutz manueller Änderungen, Umrechnungsrichtung.
- **PR #122** (`pr-122`, seit 19.12.2026): Jahressummen-Abgleich: Storno-Regel ohne erfasste Ursprungsmitteilung, Kette der Topfstände („erklärt“), Aktiengewinne bei Bescheinigungen je Kunde, FNZ-Fondsliquidation (Parser 0.70.3).

## Datenkorrekturen ING und FNZ

Punkt `paket-datenkorrekturen`

- **ING-Datenkorrektur über interne Funktionen** (`pruefung-ing-datenkorrektur`, seit 19.12.2026): Belegte Kapitalmaßnahmen wurden herausgenommen und neu gebucht. Verkäufe wurden FIFO neu zugeordnet, ein Tranchen-Einstand per SQL gesetzt und Sparvertragsbuchungen über `save_event` angelegt. Unabhängig prüfen, ob Index, Revision und Rücknahme dabei konsistent bleiben, und ob dafür eine Anwendungsfunktion fehlt.
- **FNZ-Datenkorrektur über interne Funktionen** (`pruefung-fnz-datenkorrektur`, seit 19.12.2026): Eröffnungen aus der Umsatzliste eines Informationsbelegs, Einstand von Wiederanlage-Tranchen per SQL auf EUR und FIFO-Neuzuordnung der Verkäufe (Erlös = Abrechnung + einbehaltene Steuer). Unabhängig prüfen: Revision, Bestandsindex, Rücknahme, und ob die Erlösregel in den Kern gehört.

## Analyse und Technik

Punkt `paket-analyse-technik`

- **Umschichtungsplan und Praxistest (V10-395)** (`pruefung-v10-395`, seit 25.12.2026): `trade_plan` in `application/optimization_comparison.py` und `infrastructure/optimization_practice.py` unabhängig prüfen.
- **Korrelation und Kennzahlen (V10-393, V10-394)** (`pruefung-v10-393`, seit 25.12.2026): Paarweise Korrelation in `application/portfolio_health.py` und die Herleitung in `portman-dataserver/src/key_figures_scheduler.py` unabhängig prüfen.
- **Ist-Stand nach eigenen Regeln (V10-390)** (`pruefung-v10-390`, seit 24.12.2026): Einordnung, Verkauf bis zur Grenze, Fondsüberschneidung und Verteilung neuen Geldes in `application/portfolio_check.py` unabhängig prüfen.
- **Rechencode-Kennung (V10-376)** (`pruefung-v10-376`, seit 24.12.2026): Unabhängig prüfen, dass jede Änderung an Rechencode die gespeicherten Ergebnisse verwirft: `infrastructure/code_fingerprint.py`, `tests/test_code_fingerprint.py`.
- **Offene FIFO-Tranchen und Verkaufssimulation (V10-360)** (`pruefung-fifo-tranchen-lesen`, seit 24.12.2026): Aufteilung in `realized_gains.py`, offene Tranchen und Steuerschätzung unabhängig prüfen.
- **PR #93** (`pr-93`, seit 13.12.2026): Verkauf zur Gebührenzahlung (Migration 0069).
- **PR #96** (`pr-96`, seit 13.12.2026): Vorberechnung im Hintergrund (`rechenstand.sqlite`).
- **PR #99** (`pr-99`, seit 13.12.2026): Kategorie-Suchmuster (Migration 0070).
