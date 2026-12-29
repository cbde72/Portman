-- Auftrag 4.74 (4. Dezember 2026): Der comdirect-Altreport bis September 2009 druckt den Alten Saldo ohne Datum;
-- Parser bis 0.41.0 setzte dafür den Reportstichtag. Der Eröffnungsbestand lag damit hinter den Buchungen seines
-- Abschnitts, die so aus dem Saldo fielen. Kein neues Schema: Beim Anwenden bestimmt der Speicher die Abschnittssalden
-- je lesbarer Vorschau neu (Vortag der frühesten Abschnittsbuchung), danach Eröffnung und Bestandsindex.
PRAGMA user_version = 63;
