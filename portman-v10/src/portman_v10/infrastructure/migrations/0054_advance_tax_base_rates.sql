-- V10-218 (Nutzerentscheidung E1 vom 21. November 2026): Basiszins der Vorabpauschale (§ 18 Abs. 4 InvStG) je
-- Kalenderjahr als lokale Tabelle, vom Nutzer nach dem BMF-Schreiben gepflegt. Anteil (0.0253 = 2,53 %); negativ
-- zulässig (keine Vorabpauschale). Fehlendes Jahr = unbekannt. Kein Onlinedienst.
CREATE TABLE advance_tax_base_rates (
    tax_year INTEGER PRIMARY KEY CHECK (tax_year BETWEEN 2018 AND 2100),
    rate_decimal TEXT NOT NULL,
    source TEXT NOT NULL CHECK (length(trim(source)) > 0),
    published_on TEXT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    updated_at TEXT NOT NULL
) STRICT;
PRAGMA user_version = 54;
