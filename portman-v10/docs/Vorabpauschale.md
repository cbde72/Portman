# Vorabpauschale – Rückrechnung und Prognose

Stand 14. Dezember 2026. Konzept und Entscheidungen E1–E4 vom 21. November 2026; Umsetzung V10-216 bis V10-223 und Folgeaufträge in [TASKS.md](TASKS.md) (Abschnitte „Vorabpauschale“, „Prüfung Vorabpauschale … am echten Profil“, „Prüfbefund Baader-Steuerbelege“, „Prüfbefund Steuerbelege comdirect, ING, FNZ, Deka“). Parseraufträge 4.48/4.49/4.81 in [Parserauftrag.md](Parserauftrag.md).

**Ziel:** Für jedes thesaurierende oder teilausschüttende Fondsinvestment je Depot (1) die belegten Vorabpauschalen früherer Jahre nachrechnen und (2) vorhersagen, welche Vorabpauschale am ersten Werktag des Folgejahres zufließt, wie viel davon nach Teilfreistellung steuerpflichtig ist, ob der Freistellungsauftrag der Bank reicht und welche Steuer zu erwarten ist.

## Rechenregel (§ 18 InvStG, § 20 InvStG)

Umgesetzt in `application/advance_tax.py` (reine Rechenregel, exakte Brüche `RationalAmount`; gerundet wird erst in der Anzeige). Je Fonds und Depot, je Anteil gerechnet und mit dem Bestand multipliziert:

1. **Basisertrag** = Rücknahmepreis am Jahresanfang × Basiszins × 0,7. Basiszins 0 oder negativ → keine Vorabpauschale.
2. **Deckel:** höchstens der Mehrbetrag = Preis Jahresende − Preis Jahresanfang + Ausschüttungen im Jahr; bei Wertverlust keine Vorabpauschale.
3. **Vorabpauschale** = gedeckelter Basisertrag − Ausschüttungen im Jahr, mindestens 0.
4. **Zwölftelung:** je vollem Monat vor dem Erwerbsmonat ein Zwölftel weniger. Die Stücke am Jahresende werden nach FIFO den jüngsten Tranchen zugeordnet; nur Tranchen, die am Jahresende bestehen (Split-Tranchen zählen ab Splittag, durch eine Kapitalmaßnahme ersetzte nicht mehr).
5. **Bestand:** Stücke am Jahresende aus dem Bestandsindex; im Jahr Verkauftes löst keine Vorabpauschale aus.
6. **Zufluss** am ersten Werktag des Folgejahres; Rückrechnung: Kalenderjahr = Zuflussjahr − 1.
7. **Teilfreistellung** nach Fondsart (Aktienfonds 30 %, Mischfonds 15 %, Immobilienfonds 60/80 %, sonst 0 %). Steuerpflichtig = Vorabpauschale × (1 − Quote). Es zählt nur eine **bestätigte** Quote (Fondsmerkmal, E3).
8. **Steuer (Prognose):** steuerpflichtiger Betrag bis zum verfügbaren Freistellungsauftrag des Zuflussjahres steuerfrei, darüber KapESt 25 % + Soli 5,5 %. Bei Kirchensteuerpflicht bleibt die erwartete Steuer unbekannt, weil kein Kirchensteuersatz erfasst ist. Ausländische Quellensteuer wird nicht angerechnet (der Topf ist am ersten Werktag leer).

**Fehlend bleibt unbekannt:** Fehlt eine Eingangsgröße, ist die Zeile „unbekannt“ mit Grund, nie 0.

## Eingangsgrößen und ihre Herkunft

| Größe | Quelle in V10 | Besonderheiten |
|---|---|---|
| Stücke am Jahresende, Erwerbsmonate | Bestandsindex, FIFO-Tranchen mit Anschaffungsdatum | Splits: Kurs und Ausschüttungen je Stück vor dem Split werden auf die Stücke am Jahresende umgerechnet; unbekanntes Verhältnis → unbekannt |
| Kurs Jahresanfang / Jahresende | dieselbe Kursermittlung wie Kapital/Rendite (Performance-Brücke): Reportkurse, Abrechnungen, lokaler Kurscache | Fremdwährung mit EZB-Referenzkurs des Kurstags (höchstens 7 Tage zurück). Widersprechen sich Kurse am Stichtag, gilt der eindeutige gedruckte Kurs aus dem letzten Depotauszug dieses Depots (Hinweis „laut Depotauszug dieses Depots“); sonst unbekannt |
| Basiszins | Tabelle je Jahr, gepflegt auf der Steuerseite (Abschnitt „Basiszins der Vorabpauschale“) | im Profil 2023–2026 gepflegt (BMF-Werte); fehlendes Jahr → unbekannt |
| Ausschüttungen im Jahr | Ertragsbuchungen je Wertpapier und Depot, brutto | ohne Bruttokomponente der eindeutige „Ertrag brutto“ der Steuermitteilung; Wiederanlagen ohne Geldbuchung (Deka-Bericht, FNZ) haben keinen belegten Bruttobetrag → unbekannt |
| Teilfreistellungsquote | Fondsmerkmal je Wertpapier (`save_fund_characteristic`), vorgeschlagen aus den Belegen, vom Nutzer bestätigt | im Profil für 29 Fonds bestätigt; ohne Bestätigung bleibt der steuerpflichtige Betrag unbekannt |
| Freistellungsauftrag, Verbrauch | Steuerseite: Aufträge je Steuerjahr und Bank-/Inhaberbezug; Verbrauch = Summe der belegten Einzelverbräuche | ohne Auftrag des Zuflussjahres ist die erwartete Steuer unbekannt |
| Kirchensteuerpflicht | Steuerbezug („Keine Kirchensteuerpflicht“) | Satz nicht erfasst |
| Belegte Vorabpauschalen | Steuermitteilungen (`ADVANCE_TAX`) mit Vorabpauschale vor Teilfreistellung, Satz, Bemessungsgrundlage, genutzter Freistellung | Vergleichswert der Rückrechnung |

## Belege je Bank (Parser 0.63)

| Bank | Was der Parser liefert | Hinweise |
|---|---|---|
| comdirect | Vorabpauschalen-Mitteilung: vor Teilfreistellung, Bemessungsgrundlage, Satz, steuerpflichtig, Freistellungsverbrauch | vollständig |
| ING | Vorabpauschale vor Teilfreistellung, Satz, Grundlage und verrechneter Sparer-Pauschbetrag; älteres Format „§ 18 InvStG EUR x“ und Korrekturmitteilungen mit Minus | Bemessungsgrundlage nicht gedruckt (Nullableitung über den steuerpflichtigen Betrag) |
| Baader (auch finanzen.net zero) | Zeilen „Vorabpauschale … vor/nach Teilfreistellung ab ‹Monat›“ je Fondsart, Bemessungsgrundlage brutto/netto, Steuern je Art | Mitteilung ohne Geldbewegung gilt als Steuerinformation |
| FNZ | Vorabpauschalen-Mitteilung mit Tabelle „Freistellungsgründe“ (Jahresstand vor/nach); Jahreswert je Depotposition aus der Steuerbescheinigung; **„Verkauf wegen Vorabpauschale“** in der Umsatzabrechnung | Der Verkauf ist ein Stückabgang ohne Geldbuchung: Zahlungsbetrag 0, Erlös = einbehaltene Steuer (Steuer auf die Vorabpauschale plus KapESt auf den Verkauf). Kapital/Rendite zählen ihn als Steuer, nicht als Entnahme; ein manueller Betrag ist dafür gesperrt |
| Deka | Jahressummen laut Steuerbescheinigung (Jahresdepotauszug bzw. Anschreiben) inkl. Kirchensteuer | keine eigene Vorabpauschalen-Mitteilung; bei ausschüttenden Deka-Fonds mit Wiederanlage bleibt die Vorabpauschale unbekannt (kein Bruttobetrag) |

## Anzeige

- **Bisherige Oberfläche, Seite „Steuern“ (`/tax`):**
  - je Steuerbezug und Monat die belegten Vorabpauschalen mit Zufluss, Depot, Vorabpauschale, Bemessungsgrundlage vor Verlustverrechnung, genutztem Freistellungsauftrag und steuerpflichtigem Rest;
  - Abschnitt „Vorabpauschale“ mit **Prognose** des laufenden Jahres (Fonds, Stück gewichtet, Kurs 1.1., letzter Kurs, Teilfreistellung, Obergrenze, Schätzung, steuerpflichtig, Hinweise; je Steuerbezug steuerpflichtig Obergrenze/Schätzung, Freistellung verfügbar, Steuer Obergrenze/Schätzung, Belastung über welches Konto) und **Rückrechnung** belegter Vorabpauschalen (Jahr, Kurs 1.1. und 31.12., Basiszins, berechnet, laut Beleg, Differenz);
  - Abschnitt „Basiszins der Vorabpauschale“ zum Pflegen der Jahreswerte.
- **Neue Oberfläche, Portfolioanalyse → Reiter „Steuern“:** Kachel „Steuer auf Vorabpauschalen“, Spalte „KapESt Vorabp.“ in „Steuern nach Monaten“, Aufteilung nach Steuerart (KapESt/Soli/KiSt auf Vorabpauschale), Spalte „Steuer auf Vorabpauschale“ je Wertpapier und die Prognose je Bank (steuerpflichtig geschätzt, Freistellung frei, erwartete Steuer, Abbuchung von).
- Die Hintergrundanwendung rechnet die Prognose vor und legt sie in `rechenstand.sqlite` ab ([Hintergrunddienst.md](Hintergrunddienst.md)); bei geänderten Daten oder Kursen wird neu gerechnet.

**Obergrenze** = Basisertrag ohne Deckel und ohne künftige Ausschüttungen (Vorsichtsgröße für den Freistellungsauftrag). **Schätzung** = mit Deckel aus dem letzten bekannten Kurs (Kursdatum sichtbar), „berechnet, nicht belegt“.

## Ergebnis am echten Profil (11./12. Dezember 2026)

Die Rückrechnung trifft fast alle berechenbaren Belege bis auf Rundung oder mit weniger als 2 € Abweichung. Ursache ist der Kurs: Die Bank rechnet mit dem Rücknahmepreis der Fondsgesellschaft, V10 mit dem Börsen- bzw. Reportkurs. Greift der Deckel, schlagen kleine Kursunterschiede voll durch. Statusgrenzen: stimmt ≤ 0,01 €, Rundung ≤ 0,10 €, sonst Abweichung.

## Offen

- Kirchensteuersatz je Steuerbezug ist nicht erfasst → erwartete Steuer bei Kirchensteuerpflicht unbekannt.
- Freistellungsaufträge des Folgejahres (2027) müssen erfasst sein, sonst bleibt die erwartete Steuer unbekannt.
- Wiederanlagen ohne belegten Bruttobetrag (Deka, FNZ) → Vorabpauschale dieser Fonds unbekannt.
- Gezahlte Vorabpauschalen mindern einen späteren Veräußerungsgewinn; die Verkaufssimulation unter „Kosten & Steuern“ zieht belegte Beträge je Tranche ab (V10-385). Jahre ohne Beleg werden genannt.
- Nicht Teil: Einkommensteuererklärung, Günstigerprüfung, Verlusttöpfe über die belegten Werte hinaus.
