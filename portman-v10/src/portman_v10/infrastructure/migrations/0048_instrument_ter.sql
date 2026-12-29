-- V10-180 (Nutzerentscheidung 18. November 2026): laufende Fondskosten (TER) je Wertpapier als gepflegter Satz in
-- Prozent p. a. Grundlage einer gekennzeichneten Schätzung in der Depotentwicklung; keine Buchung, kein Beleg.
-- Fehlend = unbekannt (NULL), nie 0. Belegte Produktkosten (Ex-post-Kostenausweis) folgen als eigener Auftrag.
ALTER TABLE instruments ADD COLUMN ter_percent_decimal TEXT
    CHECK (ter_percent_decimal IS NULL OR (portman_is_decimal(ter_percent_decimal) = 1
                                          AND substr(ter_percent_decimal, 1, 1) <> '-'));
PRAGMA user_version = 48;
