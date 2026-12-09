-- Parser 0.10.8 (Nutzerentscheidung 13. November 2026): Jahresstand laut Steuermitteilung als Referenz der Bank speichern.
-- Kumulierte Bankwerte (vor/nach dem Vorgang) getrennt von Buchungsbestandteilen, damit sie nie aufsummiert werden.
CREATE TABLE tax_year_states (
    state_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,
    source_event_key TEXT NOT NULL,
    tax_account_id TEXT REFERENCES accounts(account_id) ON DELETE SET NULL,
    tax_year INTEGER NOT NULL CHECK (tax_year BETWEEN 1900 AND 2100),
    as_of TEXT CHECK (as_of IS NULL OR length(as_of) = 10),
    currency TEXT NOT NULL,
    values_json TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE (import_id, document_id, source_event_key)
) STRICT;
CREATE INDEX tax_year_states_year ON tax_year_states(tax_year, tax_account_id, as_of);
PRAGMA user_version = 44;
