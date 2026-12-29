-- Baader-Prüfbefund B6 (11. Dezember 2026): Jahressummen laut Bank aus der Erträgnisaufstellung (Summennachweis).
-- Bankwerte je Steuerjahr und Depot, nur angezeigt und mit Portman-Summen abgeglichen – nie summiert, nie gebucht. Nicht
-- gedruckte Zeilen fehlen (unbekannt, nie 0). Ein Eintrag gehört zu genau einem Import; Rücknahme des Imports entfernt ihn.
CREATE TABLE annual_tax_statements (
    record_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    document_id TEXT,
    statement_id TEXT NOT NULL,
    bank TEXT NOT NULL,
    tax_year INTEGER NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    depot_account_id TEXT REFERENCES accounts(account_id) ON DELETE SET NULL,
    depot_reference TEXT,
    currency TEXT NOT NULL,
    values_json TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(import_id, statement_id)
) STRICT;
CREATE INDEX annual_tax_statements_year ON annual_tax_statements(tax_year, bank);
PRAGMA user_version = 68;
